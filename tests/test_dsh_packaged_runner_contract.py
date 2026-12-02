"""The installed absolute Runner entry must work outside the source checkout."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def build_local_wheel(source, wheelhouse):
    wheelhouse.mkdir()
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-index", "--no-build-isolation", "--no-deps",
         "--wheel-dir", str(wheelhouse), str(source)],
        cwd=wheelhouse.parent,
        check=True,
    )
    wheel, = wheelhouse.glob("*.whl")
    return wheel


def install_local_wheel(wheel, runtime):
    environment = runtime / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(environment)], check=True)
    runner_python = environment / "bin" / "python"
    subprocess.run([str(runner_python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)], check=True)
    site_packages = Path(subprocess.run(
        [str(runner_python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip())
    dependency_site = Path(subprocess.run(
        [sys.executable, "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip())
    assert dependency_site.resolve() != site_packages.resolve()
    (site_packages / "coco-test-dependencies.pth").write_text(str(dependency_site.resolve()), encoding="utf-8")
    runner = site_packages / "controller" / "runner.py"
    assert runner.is_file()
    assert runner.resolve().is_relative_to(site_packages.resolve())
    runtime_env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
                   if key in os.environ}
    imported_daemon = subprocess.run(
        [str(runner_python), "-c", "import controller.daemon; print(controller.daemon.__file__)"],
        cwd=runtime, env=runtime_env, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert Path(imported_daemon).resolve().is_relative_to(site_packages.resolve()), imported_daemon
    return {"python": runner_python, "runner": runner, "site_packages": site_packages,
            "deliveryctl": environment / "bin" / "deliveryctl", "runtime": runtime}


@pytest.fixture(scope="session")
def installed_runner(tmp_path_factory):
    source = Path(__file__).resolve().parents[1]
    runtime = tmp_path_factory.mktemp("dsh-runner-wheel")
    return install_local_wheel(build_local_wheel(source, runtime / "wheelhouse"), runtime)


def test_installed_absolute_runner_executes_pinned_dsh_outside_checkout(installed_runner, tmp_path):
    source = Path(__file__).resolve().parents[1]
    external_cwd = tmp_path / "external-workspace"
    external_cwd.mkdir()
    assert not external_cwd.is_relative_to(source)

    attempt = tmp_path / "spool" / "attempt-fixture"
    attempt.mkdir(parents=True)
    context = b'{"task_id":"fixture-task","context":"frozen"}'
    (attempt / "context.json").write_bytes(context)
    trace = tmp_path / "dsh-argv.json"
    dsh = tmp_path / "dsh"
    dsh.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['COCO_DSH_TRACE']).write_text(json.dumps(sys.argv[1:]))\n"
        "context = Path(os.environ['COCO_CONTEXT_PATH']).read_bytes()\n"
        "assert json.loads(context)['task_id'] == 'fixture-task'\n"
        "Path(os.environ['COCO_RESULT_PATH']).write_text(json.dumps({\n"
        "    'schema_version': 1, 'outcome': 'OUTPUT_READY', 'outputs': []\n"
        "}))\n"
        "print(json.dumps({'type':'session','sessionId':'fixture-session'}))\n"
        "print(json.dumps({'type':'final','sessionId':'fixture-session','reason':{'kind':'completed'}}))\n",
        encoding="utf-8",
    )
    dsh.chmod(0o755)
    task_argv = [str(dsh), "--profile", "headless", "--json", "fixture-task"]
    (attempt / "plan.json").write_text(json.dumps({
        "attempt_id": attempt.name,
        "argv": task_argv,
        "context_ref": hashlib.sha256(context).hexdigest(),
        "context_placeholder": None,
        "cwd": str(external_cwd),
        "wall_seconds": 10,
        "log_limit": 4096,
        "terminal_protocol": "dsh_headless_0.2.2-rc.5",
    }), encoding="utf-8")

    child_env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
                 if key in os.environ}
    child_env["COCO_DSH_TRACE"] = str(trace)
    child_env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [str(installed_runner["python"]), str(installed_runner["runner"]), str(attempt)],
        cwd=external_cwd,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "PYTHONPATH" not in child_env
    assert Path(installed_runner["runner"]).is_relative_to(installed_runner["site_packages"])
    observed = json.loads(trace.read_text(encoding="utf-8"))
    assert observed[:3] == ["--profile", "headless", "--json"]
    if sys.platform == "linux":
        assert observed[3] == "--add-dir"
        exchange = Path(observed[4])
        assert exchange.parent == attempt
        assert exchange.name.startswith("dsh-exchange-")
        assert observed[5:] == ["fixture-task"]
        assert not exchange.exists()
    else:
        assert observed[3:] == ["fixture-task"]

    receipt = json.loads((attempt / "receipt.json").read_text(encoding="utf-8"))
    exit_record = json.loads((attempt / "exit.json").read_text(encoding="utf-8"))
    assert receipt["attempt_id"] == attempt.name
    assert exit_record["exit_code"] == 0
    assert exit_record["terminal_confirmed"] is True
    if sys.platform == "linux":
        assert exit_record["attempt_id"] == attempt.name
        assert exit_record["terminal_proof"] == "linux_subreaper"
    assert json.loads((attempt / "result.json").read_text(encoding="utf-8")) == {
        "schema_version": 1, "outcome": "OUTPUT_READY", "outputs": []
    }
