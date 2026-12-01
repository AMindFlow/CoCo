"""FR-016 process lifetime checks for the native macOS Runner."""

import json
import os
import plistlib
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import uuid

import pytest

from test_execution_contract import ExecutionProject, start_arguments
from test_controller_contract import task
from test_transport_contract import LocalDelivery


pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS native process-group behavior")


@pytest.fixture(scope="session")
def packaged_runtime(tmp_path_factory):
    project_root = Path(__file__).resolve().parents[1]
    runtime = tmp_path_factory.mktemp("coco-macos-wheel")
    wheelhouse = runtime / "wheelhouse"
    wheelhouse.mkdir()
    base_python = Path(sys.base_prefix) / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
    pip_python = next((candidate for candidate in (Path(sys.executable), base_python)
                       if subprocess.run([str(candidate), "-m", "pip", "--version"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         check=False).returncode == 0), None)
    assert pip_python is not None, "An installed Python pip is required to build the packaged daemon fixture"
    subprocess.run([str(pip_python), "-m", "pip", "wheel", "--no-deps", "--wheel-dir",
                    str(wheelhouse), str(project_root)], cwd=project_root, check=True)
    wheel, = wheelhouse.glob("*.whl")
    environment = runtime / "venv"
    subprocess.run([str(pip_python), "-m", "venv", str(environment)], check=True)
    python = environment / "bin" / "python"
    subprocess.run([str(python), "-m", "pip", "install", "--no-deps", str(wheel)], check=True)
    package_site = subprocess.run([str(python), "-c",
                                   "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                                  capture_output=True, text=True, check=True).stdout.strip()
    dependency_site = subprocess.run([sys.executable, "-c",
                                      "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                                     capture_output=True, text=True, check=True).stdout.strip()
    child_env = os.environ.copy()
    child_env["PYTHONPATH"] = os.pathsep.join((package_site, dependency_site))
    packaged_module = subprocess.run(
        [str(python), "-c", "import controller.daemon; print(controller.daemon.__file__)"],
        cwd=runtime, env=child_env, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert Path(packaged_module).is_relative_to(Path(package_site)), packaged_module
    return {"python": python, "env": child_env}


class PackagedLocalDelivery(LocalDelivery):
    def __init__(self, home, workspace, resources, runtime):
        super().__init__(home, workspace, resources)
        self.runner_python = runtime["python"]
        self.runner_env = runtime["env"]

    def start(self):
        with self.log.open("ab") as log:
            self.daemon = subprocess.Popen(
                [str(self.runner_python), "-m", "controller.daemon", "--home", str(self.home),
                 "--resources", str(self.resources)],
                cwd=self.home.parent, env=self.runner_env,
                stdout=subprocess.DEVNULL, stderr=log,
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.daemon.poll() is None:
            if self.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
                return
            time.sleep(0.025)
        pytest.fail(f"packaged daemon did not become reachable: {self.log.read_text()}")

    def cli_process(self, command, payload):
        env = self.runner_env.copy()
        env.pop("COCO_TOKEN", None)
        return subprocess.run(
            [str(self.runner_python.with_name("deliveryctl")), "--home", str(self.home),
             command, "--payload", json.dumps(payload)],
            capture_output=True, text=True, timeout=5, check=False, env=env,
        )


@pytest.fixture
def local_delivery(tmp_path, packaged_runtime):
    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({
        "g": {"maxConcurrent": 1,
              "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}},
        "g-beta": {"maxConcurrent": 1,
                    "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}},
    }), encoding="utf-8")
    with TemporaryDirectory(prefix="cc-macos-") as directory:
        daemon = PackagedLocalDelivery(Path(directory), tmp_path, resources, packaged_runtime)
        daemon.start()
        try:
            yield daemon
        finally:
            (tmp_path / "release-worker").touch()
            daemon.close()


def restart_packaged_daemon(daemon):
    with daemon.log.open("ab") as log:
        daemon.daemon = subprocess.Popen(
            [str(daemon.runner_python), "-m", "controller.daemon", "--home", str(daemon.home),
             "--resources", str(daemon.resources)],
            cwd=daemon.home.parent, env=daemon.runner_env,
            stdout=subprocess.DEVNULL, stderr=log,
        )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and daemon.daemon.poll() is None:
        if daemon.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
            return
        time.sleep(0.025)
    pytest.fail(f"packaged daemon did not restart: {daemon.log.read_text()}")


def cleanup_launchd_attempt(daemon, attempt_id):
    folder = daemon.home / "spool" / attempt_id
    intent_path = folder / "macos-launch.json"
    if not intent_path.exists():
        return
    intent = json.loads(intent_path.read_text(encoding="utf-8"))
    assert intent["attempt_id"] == attempt_id
    assert intent["label"] == "org.coco.runner." + attempt_id
    assert intent["target"] == f"gui/{os.geteuid()}/{intent['label']}"
    printed = subprocess.run(["/bin/launchctl", "print", intent["target"]],
                             capture_output=True, text=True, check=False)
    if printed.returncode == 0:
        removed = subprocess.run(["/bin/launchctl", "bootout", intent["target"]],
                                 capture_output=True, text=True, check=False)
        assert removed.returncode == 0, removed.stderr


def prepare_beta_project(daemon, workspace):
    daemon.cli("project.register", scope_id="beta", request_id="register-beta", expected_absent=True,
               name="second fixture project", repository_id="fixture-repo-beta", target_branch="main",
               workspace=str(workspace), policy={})
    daemon.cli("baseline.confirm", scope_id="beta", request_id="baseline-beta",
               expected_revision=0, baseline={"requirements": ["second project fixture"]},
               raw_message="Approve second fixture project.", actor_id="fixture-user")
    project = daemon.cli("project.status", scope_id="beta")["project"]
    daemon.cli("plan.commit", scope_id="beta", request_id="plan-beta", expected_revision=0,
               baseline_ref=project["baseline_ref"], tasks=[task("work")])
    daemon.cli("run.start", scope_id="beta", request_id="run-beta", expected_revision=0)


def reserve_beta_attempt(daemon, invocation):
    candidates = daemon.cli("resources.candidates", scope_id="beta", role="test", config_groups=["g-beta"])
    chain = daemon.cli("subagent.plan_chain", scope_id="beta", request_id="chain-beta", task_id="work",
                       expected_revision=1, config_groups=["g-beta"],
                       ordered_option_ids=[candidates["candidates"][0]["option_id"]],
                       selection_reason="Keep the second project on its own group.")["result"]
    return daemon.cli("subagent.reserve", scope_id="beta", request_id="reserve-beta", task_id="work",
                      expected_revision=1, chain_id=chain["chain_id"], invocation=invocation,
                      requested_model="fixture", requested_effort="high")["result"]


def process_identity(pid):
    started = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True, check=False,
    ).stdout.strip()
    command = subprocess.run(
        ["ps", "-ww", "-p", str(pid), "-o", "args="], capture_output=True, text=True, check=False,
    ).stdout.strip()
    return (started, command) if started and command else None


def owned_process_matches(pid, token, started):
    current = process_identity(pid)
    return current is not None and current[0] == started and token in current[1]


def wait_for_file(path, timeout=5):
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"Timed out waiting for {path.name}"
        time.sleep(0.02)
    return path.read_text(encoding="utf-8")


def stop_owned_process(pid, token, started):
    if not owned_process_matches(pid, token, started):
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline and owned_process_matches(pid, token, started):
        time.sleep(0.02)
    if owned_process_matches(pid, token, started):
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and owned_process_matches(pid, token, started):
            time.sleep(0.02)
    assert not owned_process_matches(pid, token, started), "Owned fixture process survived cleanup"


def test_detached_writer_keeps_attempt_and_capacity_unconfirmed(local_delivery, tmp_path):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    output_ref = project.write("object.put", content="Detached writer fixture result.")["object_ref"]
    parent_token = "coco-parent-" + uuid.uuid4().hex
    child_token = "coco-detached-" + uuid.uuid4().hex
    child_record_path = tmp_path / "detached-child.json"
    release_parent = tmp_path / "release-parent"
    marker = daemon.workspace / "detached-writer.log"
    child_script = """
import json, os, sys, time
from pathlib import Path

token, record_path, marker_path = sys.argv[1:]
record = {"pid": os.getpid(), "token": token, "session_id": os.getsid(0)}
Path(record_path).write_text(json.dumps(record), encoding="utf-8")
counter = 0
while True:
    with Path(marker_path).open("a", encoding="utf-8") as stream:
        stream.write(f"{counter}\\n")
    counter += 1
    time.sleep(0.05)
"""
    worker = """
import json, os, subprocess, sys, time
from pathlib import Path

parent_token, child_token, child_script, record_path, marker_path, release_path, output_ref = sys.argv[1:]
child = subprocess.Popen([sys.executable, "-c", child_script, child_token, record_path, marker_path],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
deadline = time.monotonic() + 5
while not Path(record_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("detached child did not start")
    time.sleep(0.01)
record = json.loads(Path(record_path).read_text(encoding="utf-8"))
if record["pid"] != child.pid or record["session_id"] != child.pid:
    raise RuntimeError("child did not enter its own process session")
Path("parent-started.json").write_text(json.dumps({"pid": os.getpid(), "token": parent_token}),
                                       encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(release_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("test did not release the parent process")
    time.sleep(0.01)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
context.update({"schema_version": 1, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": output_ref}]})
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context), encoding="utf-8")
"""
    invocation = {
        "mode": "cli", "argv": [sys.executable, "-c", worker, parent_token, child_token, child_script,
                                   str(child_record_path), str(marker), str(release_parent), output_ref],
        "cwd": str(daemon.workspace), "harness_family": "fixture",
    }
    chain = project.chain()
    held = project.write("subagent.reserve", **project.reservation(chain, invocation))
    project.write("subagent.start", **start_arguments(held))
    child_identity = None
    parent_identity = None
    parent_data = None
    try:
        child_data = json.loads(wait_for_file(child_record_path))
        child_identity = process_identity(child_data["pid"])
        assert child_identity is not None and child_token in child_identity[1]
        assert child_data["session_id"] == child_data["pid"]
        parent_data = json.loads(wait_for_file(daemon.workspace / "parent-started.json"))
        parent_identity = process_identity(parent_data["pid"])
        assert parent_identity is not None and parent_token in parent_identity[1]
        assert child_identity[0] != "" and parent_identity[0] != ""
        before = marker.read_bytes()
        time.sleep(0.15)
        assert marker.read_bytes() != before
        running = project.read("subagent.status", attempt_id=held["attempt_id"])
        assert running["state"] == "RUNNING"
        capacity = project.read("resources.candidates", role="test", config_groups=["g"])
        assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 0

        project.write("subagent.cancel", attempt_id=held["attempt_id"],
                      expected_revision=running["revision"])
        deadline = time.monotonic() + 5
        while owned_process_matches(parent_data["pid"], parent_token, parent_identity[0]):
            assert time.monotonic() < deadline, "host command did not exit after release"
            time.sleep(0.02)

        exit_path = daemon.home / "spool" / held["attempt_id"] / "exit.json"
        deadline = time.monotonic() + 5
        while not exit_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        exit_record = json.loads(exit_path.read_text(encoding="utf-8")) if exit_path.exists() else None
        observed = project.read("subagent.status", attempt_id=held["attempt_id"])
        child_alive = owned_process_matches(child_data["pid"], child_token, child_identity[0])
        if child_alive:
            marker_before = marker.read_bytes()
            time.sleep(0.15)
            assert marker.read_bytes() != marker_before
            capacity = project.read("resources.candidates", role="test", config_groups=["g"])
            group = capacity["capacity_by_group"]["g"]
            project.reject("subagent.reserve", "STATE_CONFLICT",
                           **project.reservation(chain, invocation))
            assert held["config_group"] == "g"
            assert held["option_id"] == observed.get("option_id")
            assert group["maxConcurrent"] == 1
            assert (observed.get("terminal_confirmed") is not True
                    and (exit_record is None or exit_record.get("terminal_confirmed") is not True)
                    and group["available_for_admission"] == 0), json.dumps({
                        "attempt": {key: observed.get(key) for key in
                                    ("attempt_id", "task_id", "state", "revision", "terminal_confirmed",
                                     "option_id", "config_group")},
                        "runner_exit": exit_record,
                        "reserved_option": {key: held.get(key) for key in ("option_id", "config_group", "state")},
                        "group_capacity": group,
                    }, sort_keys=True)
            assert owned_process_matches(child_data["pid"], child_token, child_identity[0])
            unresolved = project.wait_for_attempt(held["attempt_id"], {"SUSPECT"})
            assert unresolved.get("terminal_confirmed") is not True, unresolved
            daemon.close()
            restart_packaged_daemon(daemon)
            after_restart = project.read("subagent.status", attempt_id=held["attempt_id"])
            assert after_restart["state"] == "SUSPECT"
            assert after_restart.get("terminal_confirmed") is not True, after_restart
            marker_before = marker.read_bytes()
            time.sleep(0.15)
            assert marker.read_bytes() != marker_before
            capacity = project.read("resources.candidates", role="test", config_groups=["g"])
            assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 0
        else:
            capacity = project.read("resources.candidates", role="test", config_groups=["g"])
            if observed.get("terminal_confirmed") is True:
                assert exit_record is not None and exit_record.get("terminal_confirmed") is True, exit_record
                assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 1
            else:
                assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 0
                project.reject("subagent.reserve", "STATE_CONFLICT",
                               **project.reservation(chain, invocation))
    finally:
        release_parent.touch()
        if parent_data is not None and parent_identity is not None:
            stop_owned_process(parent_data["pid"], parent_token, parent_identity[0])
        if child_identity is not None:
            stop_owned_process(child_data["pid"], child_token, child_identity[0])


def test_normal_host_process_exit_releases_capacity_only_after_pid_is_gone(local_delivery, tmp_path):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    output_ref = project.write("object.put", content="Normal completion fixture result.")["object_ref"]
    token = "coco-normal-" + uuid.uuid4().hex
    started_path = tmp_path / "normal-process.json"
    token_path = tmp_path / "worker-token.txt"
    release_process = tmp_path / "release-normal-process"
    worker = """
import json, os, sys, time
from pathlib import Path

token, started_path, token_path, release_path, output_ref = sys.argv[1:]
Path(started_path).write_text(json.dumps({"pid": os.getpid(), "token": token}), encoding="utf-8")
Path(token_path).write_text(os.environ.get("COCO_TOKEN", ""), encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(release_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("test did not release the normal process")
    time.sleep(0.01)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
context.update({"schema_version": 1, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": output_ref}]})
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context), encoding="utf-8")
"""
    invocation = {
        "mode": "cli", "argv": [sys.executable, "-c", worker, token, str(started_path), str(token_path),
                                   str(release_process), output_ref],
        "cwd": str(daemon.workspace), "harness_family": "fixture",
    }
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    project.write("subagent.start", **start_arguments(held))
    identity = None
    started = None
    try:
        started = json.loads(wait_for_file(started_path))
        identity = process_identity(started["pid"])
        assert identity is not None and token in identity[1]
        assert project.wait_for_attempt(held["attempt_id"], {"RUNNING"})["state"] == "RUNNING"
        credential = token_path.read_text(encoding="utf-8")
        assert credential
        attempt_folder = daemon.home / "spool" / held["attempt_id"]
        launch_path = attempt_folder / "macos-job.plist"
        launch_arguments = plistlib.loads(launch_path.read_bytes())["ProgramArguments"]
        assert credential not in json.dumps(launch_arguments)
        assert credential not in identity[1]
        release_process.touch()
        terminal = project.wait_for_attempt(held["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})
    finally:
        release_process.touch()
        if started is not None and identity is not None:
            stop_owned_process(started["pid"], token, identity[0])

    assert terminal["state"] == "SUCCEEDED", terminal
    assert terminal.get("terminal_confirmed") is True, terminal
    assert not owned_process_matches(started["pid"], token, identity[0])
    exit_record = json.loads((daemon.home / "spool" / held["attempt_id"] / "exit.json").read_text())
    assert exit_record["exit_code"] == 0 and exit_record["terminal_confirmed"] is True
    assert exit_record["terminal_proof"] == "darwin_coalition_empty"
    assert exit_record["macos_scope"]["attempt_id"] == held["attempt_id"]
    for name in ("stdout.log", "stderr.log", "exit.json", "macos-launch.json", "macos-scope.json"):
        content = (daemon.home / "spool" / held["attempt_id"] / name).read_bytes()
        assert credential.encode() not in content, name
    capacity = project.read("resources.candidates", role="test", config_groups=["g"])
    assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 1


@pytest.mark.parametrize("damage", ["legacy_posix", "wrong_boot", "missing_coalition"])
def test_macos_attempt_rejects_unbound_or_legacy_exit_evidence(local_delivery, tmp_path, damage):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    output_ref = project.write("object.put", content="Untrusted exit evidence fixture.")["object_ref"]
    token = "coco-evidence-" + uuid.uuid4().hex
    started_path = tmp_path / "evidence-process.json"
    release_process = tmp_path / "release-evidence-process"
    worker = """
import json, os, sys, time
from pathlib import Path

token, started_path, release_path, output_ref = sys.argv[1:]
Path(started_path).write_text(json.dumps({"pid": os.getpid(), "token": token}), encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(release_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("test did not release the evidence process")
    time.sleep(0.01)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
context.update({"schema_version": 1, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": output_ref}]})
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context), encoding="utf-8")
"""
    invocation = {
        "mode": "cli", "argv": [sys.executable, "-c", worker, token, str(started_path),
                                   str(release_process), output_ref],
        "cwd": str(daemon.workspace), "harness_family": "fixture",
    }
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    project.write("subagent.start", **start_arguments(held))
    started = None
    identity = None
    try:
        started = json.loads(wait_for_file(started_path))
        identity = process_identity(started["pid"])
        assert identity is not None and token in identity[1]
        attempt_folder = daemon.home / "spool" / held["attempt_id"]
        scope_path = attempt_folder / "macos-scope.json"
        deadline = time.monotonic() + 5
        while not scope_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert scope_path.exists(), "launchd wrapper did not persist its coalition binding"
        scope = json.loads(scope_path.read_text(encoding="utf-8"))

        if damage == "wrong_boot":
            scope["boot_session"] = "wrong-boot-session"
            scope_path.write_text(json.dumps(scope), encoding="utf-8")
        elif damage == "missing_coalition":
            scope.pop("resource_coalition_id")
            scope_path.write_text(json.dumps(scope), encoding="utf-8")
        else:
            (attempt_folder / "exit.json").write_text(json.dumps({
                "attempt_id": held["attempt_id"], "exit_code": 0, "terminal_confirmed": True,
            }), encoding="utf-8")

        if damage != "legacy_posix":
            release_process.touch()
        observed = project.wait_for_attempt(held["attempt_id"], {"SUSPECT"})
        assert observed.get("terminal_confirmed") is not True, observed
        capacity = project.read("resources.candidates", role="test", config_groups=["g"])
        group = capacity["capacity_by_group"]["g"]
        assert group["maxConcurrent"] == 1
        assert group["available_for_admission"] == 0, group
    finally:
        release_process.touch()
        if started is not None and identity is not None:
            stop_owned_process(started["pid"], token, identity[0])


def test_same_uid_projects_keep_launchd_attempts_and_capacity_isolated(local_delivery, tmp_path):
    daemon = local_delivery
    alpha = ExecutionProject(daemon, daemon.workspace)
    alpha_output = alpha.write("object.put", content="First project output.")["object_ref"]
    prepare_beta_project(daemon, daemon.workspace)
    beta_output = daemon.cli("object.put", scope_id="beta", request_id="object-beta",
                             content="Second project output.")["result"]["object_ref"]
    token_alpha = "coco-alpha-" + uuid.uuid4().hex
    token_beta = "coco-beta-" + uuid.uuid4().hex
    started_alpha = tmp_path / "alpha-process.json"
    started_beta = tmp_path / "beta-process.json"
    release_alpha = tmp_path / "release-alpha"
    release_beta = tmp_path / "release-beta"
    worker = """
import json, os, sys, time
from pathlib import Path

token, started_path, release_path, output_ref = sys.argv[1:]
Path(started_path).write_text(json.dumps({"pid": os.getpid(), "token": token}), encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(release_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("test did not release the project worker")
    time.sleep(0.01)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
context.update({"schema_version": 1, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": output_ref}]})
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context), encoding="utf-8")
"""
    invocation_alpha = {"mode": "cli", "argv": [sys.executable, "-c", worker, token_alpha,
                                                    str(started_alpha), str(release_alpha), alpha_output],
                        "cwd": str(daemon.workspace), "harness_family": "fixture"}
    invocation_beta = {"mode": "cli", "argv": [sys.executable, "-c", worker, token_beta,
                                                   str(started_beta), str(release_beta), beta_output],
                       "cwd": str(daemon.workspace), "harness_family": "fixture"}
    held_alpha = alpha.write("subagent.reserve", **alpha.reservation(alpha.chain(), invocation_alpha))
    held_beta = reserve_beta_attempt(daemon, invocation_beta)
    alpha.write("subagent.start", **start_arguments(held_alpha))
    daemon.cli("subagent.start", scope_id="beta", request_id="start-beta", **start_arguments(held_beta))
    started_records = []
    try:
        started_records = [json.loads(wait_for_file(started_alpha)), json.loads(wait_for_file(started_beta))]
        identities = [process_identity(record["pid"]) for record in started_records]
        assert all(identity is not None for identity in identities)
        assert token_alpha in identities[0][1] and token_beta in identities[1][1]
        folders = [daemon.home / "spool" / held["attempt_id"] for held in (held_alpha, held_beta)]
        launches = [json.loads((folder / "macos-launch.json").read_text()) for folder in folders]
        scopes = [json.loads((folder / "macos-scope.json").read_text()) for folder in folders]
        assert launches[0]["attempt_id"] == held_alpha["attempt_id"]
        assert launches[1]["attempt_id"] == held_beta["attempt_id"]
        assert launches[0]["label"] != launches[1]["label"]
        assert scopes[0]["resource_coalition_id"] != scopes[1]["resource_coalition_id"]
        assert scopes[0]["target"].startswith(f"gui/{os.geteuid()}/")
        assert scopes[1]["target"].startswith(f"gui/{os.geteuid()}/")

        release_alpha.touch()
        alpha_terminal = alpha.wait_for_attempt(held_alpha["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})
        assert alpha_terminal["state"] == "SUCCEEDED", alpha_terminal
        alpha_capacity = alpha.read("resources.candidates", role="test", config_groups=["g"])
        beta_status = daemon.cli("subagent.status", scope_id="beta", attempt_id=held_beta["attempt_id"])
        beta_capacity = daemon.cli("resources.candidates", scope_id="beta", role="test", config_groups=["g-beta"])
        assert alpha_capacity["capacity_by_group"]["g"]["available_for_admission"] == 1
        assert beta_status["state"] == "RUNNING" and beta_status.get("terminal_confirmed") is not True
        assert beta_capacity["capacity_by_group"]["g-beta"]["available_for_admission"] == 0

        release_beta.touch()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            beta_status = daemon.cli("subagent.status", scope_id="beta", attempt_id=held_beta["attempt_id"])
            if beta_status["state"] in {"SUCCEEDED", "FAILED", "SUSPECT"}:
                break
            time.sleep(0.025)
        assert beta_status["state"] == "SUCCEEDED", beta_status
        beta_capacity = daemon.cli("resources.candidates", scope_id="beta", role="test", config_groups=["g-beta"])
        assert beta_capacity["capacity_by_group"]["g-beta"]["available_for_admission"] == 1
    finally:
        release_alpha.touch()
        release_beta.touch()
        for token, record in zip((token_alpha, token_beta), started_records):
            identity = process_identity(record["pid"])
            if identity is not None:
                stop_owned_process(record["pid"], token, identity[0])


def test_lost_launch_reply_restart_and_replay_do_not_launch_a_second_worker(local_delivery, tmp_path):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    marker = tmp_path / "worker-started-after-lost-reply"
    worker = "from pathlib import Path; Path(" + repr(str(marker)) + ").touch()"
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", worker],
                  "cwd": str(daemon.workspace), "harness_family": "fixture"}
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    start_payload = {"scope_id": "alpha", "request_id": "launch-lost-reply",
                     **start_arguments(held)}
    daemon.close()
    fault = """
import os
import controller.macos_runner as runner

original = runner._launchctl
def crash_after_bootstrap(*args, **kwargs):
    result = original(*args, **kwargs)
    if args and args[0] == "bootstrap":
        os._exit(73)
    return result
runner._launchctl = crash_after_bootstrap
from controller.daemon import main
main()
"""
    with daemon.log.open("ab") as log:
        daemon.daemon = subprocess.Popen(
            [str(daemon.runner_python), "-c", fault, "--home", str(daemon.home),
             "--resources", str(daemon.resources)],
            cwd=daemon.home.parent, env=daemon.runner_env,
            stdout=subprocess.DEVNULL, stderr=log,
        )
    attempt_folder = daemon.home / "spool" / held["attempt_id"]
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and daemon.daemon.poll() is None:
            if daemon.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
                break
            time.sleep(0.025)
        reply_lost = daemon.cli_process("subagent.start", start_payload)
        assert reply_lost.returncode != 0
        assert daemon.daemon.wait(timeout=5) == 73
        intent_path = attempt_folder / "macos-launch.json"
        deadline = time.monotonic() + 8
        while not intent_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert intent_path.exists(), "launch intent must persist before launchd bootstrap"
        original_intent = intent_path.read_bytes()

        restart_packaged_daemon(daemon)
        scope_path = attempt_folder / "macos-scope.json"
        deadline = time.monotonic() + 8
        while not scope_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        observed = project.read("subagent.status", attempt_id=held["attempt_id"])
        assert observed["attempt_id"] == held["attempt_id"]
        assert observed.get("terminal_confirmed") is not True or observed["state"] in {"FAILED", "CANCELLED"}
        replay = daemon.cli("subagent.start", **start_payload)
        assert replay["result"]["attempt_id"] == held["attempt_id"]
        assert intent_path.read_bytes() == original_intent
        assert not marker.exists(), "worker must not start after the bootstrap reply was lost"
        assert not (attempt_folder / "child.json").exists()
        current = project.read("subagent.status", attempt_id=held["attempt_id"])
        assert current["attempt_id"] == held["attempt_id"]
        if current["state"] in {"STARTING", "RUNNING", "CANCEL_REQUESTED", "SUSPECT"}:
            capacity = project.read("resources.candidates", role="test", config_groups=["g"])
            assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 0
    finally:
        cleanup_launchd_attempt(daemon, held["attempt_id"])
