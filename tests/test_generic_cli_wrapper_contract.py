"""Exercise the documented generic CLI wrapper through an installed daemon."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

from test_dsh_packaged_runner_contract import installed_runner
from test_execution_contract import ExecutionProject, start_arguments
from test_transport_contract import LocalDelivery


@pytest.fixture(scope="session")
def installed_runtime(installed_runner):
    child_env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
                 if key in os.environ}
    return {"python": installed_runner["python"], "deliveryctl": installed_runner["deliveryctl"],
            "env": child_env, "runtime": installed_runner["runtime"]}


class InstalledLocalDelivery(LocalDelivery):
    def __init__(self, home, workspace, resources, runtime):
        super().__init__(home, workspace, resources)
        self.runtime = runtime

    def start(self):
        with self.log.open("ab") as log:
            self.daemon = subprocess.Popen(
                [str(self.runtime["python"]), "-m", "controller.daemon", "--home", str(self.home),
                 "--resources", str(self.resources)],
                cwd=self.runtime["runtime"], env=self.runtime["env"],
                stdout=subprocess.DEVNULL, stderr=log,
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.daemon.poll() is None:
            if self.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
                return
            time.sleep(0.025)
        pytest.fail(f"packaged daemon did not become reachable: {self.log.read_text()}")

    def cli_process(self, command, payload):
        env = self.runtime["env"].copy()
        env.pop("COCO_TOKEN", None)
        return subprocess.run(
            [str(self.runtime["deliveryctl"]), "--home", str(self.home), command,
             "--payload", json.dumps(payload)],
            cwd=self.runtime["runtime"], env=env, capture_output=True, text=True, timeout=5, check=False,
        )


@pytest.fixture
def packaged_delivery(tmp_path, installed_runtime):
    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({
        "g": {"maxConcurrent": 1, "pool": {"test": [
            {"model": "fixture-a", "effort": "high", "harness": "fixture"},
            {"model": "fixture-b", "effort": "high", "harness": "fixture"},
        ]}},
    }), encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="cc-generic-cli-") as directory:
        daemon = InstalledLocalDelivery(Path(directory), tmp_path, resources, installed_runtime)
        try:
            daemon.start()
            yield daemon
        finally:
            daemon.close()


@pytest.fixture
def external_wrapper(tmp_path):
    source = Path(__file__).resolve().parents[1]
    example = source / "examples" / "cli-worker" / "worker.py"
    assert example.is_file()
    destination = tmp_path / "external-wrapper" / "worker.py"
    destination.parent.mkdir()
    shutil.copyfile(example, destination)
    assert not destination.is_relative_to(source)
    return destination


def make_project_and_chain(daemon, *, include_fallback):
    project = ExecutionProject(daemon, daemon.workspace)
    candidates = project.read("resources.candidates", role="test", config_groups=["g"])["candidates"]
    options = candidates if include_fallback else candidates[:1]
    chain = project.write(
        "subagent.plan_chain", task_id="work", expected_revision=1, config_groups=["g"],
        ordered_option_ids=[item["option_id"] for item in options],
        selection_reason="Run the approved generic CLI wrapper.",
    )["chain_id"]
    return project, chain, options[0]["entry"]


def wrapper_argv(wrapper, installed_runtime, third_cli):
    return [sys.executable, str(wrapper), "--deliveryctl", str(installed_runtime["deliveryctl"]),
            "--", *third_cli]


def test_installed_wrapper_saves_real_cli_stdout_and_releases_slot(packaged_delivery, external_wrapper,
                                                                    installed_runtime):
    daemon = packaged_delivery
    project, chain, option = make_project_and_chain(daemon, include_fallback=False)
    invocation = {"mode": "cli", "argv": wrapper_argv(external_wrapper, installed_runtime, ["tr", "a-z", "A-Z"]),
                  "cwd": str(daemon.workspace), "harness_family": "generic-cli-fixture"}
    attempt = project.write("subagent.reserve", **project.reservation(chain, invocation) |
                            {"requested_model": option["model"], "requested_effort": option["effort"]})
    project.write("subagent.start", **start_arguments(attempt))
    terminal = project.wait_for_attempt(attempt["attempt_id"], {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"})

    assert terminal["state"] == "SUCCEEDED", terminal
    assert terminal["terminal_confirmed"] is True
    assert terminal["exit_code"] == 0
    task = project.read("task.get", task_id="work")
    assert task["state"] == "OUTPUT_READY"
    output_manifest = json.loads(project.read("object.get", object_ref=task["output_manifest_ref"])["content"])
    [output] = output_manifest["outputs"]
    assert project.read("object.get", object_ref=output["ref"])["content"] == "INSPECT THE FIXTURE."
    capacity = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
    assert capacity["available_for_admission"] == 1


def test_installed_wrapper_nonzero_cli_does_not_output_or_fallback(packaged_delivery, external_wrapper,
                                                                    installed_runtime):
    daemon = packaged_delivery
    project, chain, option = make_project_and_chain(daemon, include_fallback=True)
    invocation = {
        "mode": "cli",
        "argv": wrapper_argv(external_wrapper, installed_runtime,
                             [sys.executable, "-c", "import os, sys; print('fixture error', file=sys.stderr); "
                              "sys.exit(9 if any(key.startswith('COCO_') for key in os.environ) else 7)"]),
        "cwd": str(daemon.workspace), "harness_family": "generic-cli-fixture",
    }
    attempt = project.write("subagent.reserve", **project.reservation(chain, invocation) |
                            {"requested_model": option["model"], "requested_effort": option["effort"]})
    project.write("subagent.start", **start_arguments(attempt))
    terminal = project.wait_for_attempt(attempt["attempt_id"], {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"})

    assert terminal["state"] == "FAILED", terminal
    assert terminal["failure_class"] == "EXECUTION_FAILED"
    assert terminal["terminal_confirmed"] is True
    assert terminal["exit_code"] == 7
    task = project.read("task.get", task_id="work")
    assert task["state"] == "BLOCKED"
    assert "output_manifest_ref" not in task
    project.reject("subagent.next_fallback", "FALLBACK_NOT_ALLOWED", attempt_id=attempt["attempt_id"],
                   expected_revision=terminal["revision"])
    current = project.read("task.get", task_id="work")
    assert current["current_attempt_id"] == attempt["attempt_id"]
    capacity = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
    assert capacity["available_for_admission"] == 1
