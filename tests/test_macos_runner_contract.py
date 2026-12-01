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
from test_transport_contract import LocalDelivery


pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS native process-group behavior")


@pytest.fixture
def local_delivery(tmp_path):
    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({
        "g": {"maxConcurrent": 1,
              "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}},
    }), encoding="utf-8")
    with TemporaryDirectory(prefix="cc-macos-") as directory:
        daemon = LocalDelivery(Path(directory), tmp_path, resources)
        with daemon.log.open("ab") as log:
            daemon.daemon = subprocess.Popen(
                [sys.executable, "-m", "controller.daemon", "--home", str(daemon.home),
                 "--resources", str(daemon.resources)],
                cwd=tmp_path.parent, stdout=subprocess.DEVNULL, stderr=log,
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and daemon.daemon.poll() is None:
            if daemon.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
                break
            time.sleep(0.025)
        else:
            pytest.fail(f"packaged daemon did not become reachable: {daemon.log.read_text()}")
        try:
            yield daemon
        finally:
            (tmp_path / "release-worker").touch()
            daemon.close()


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

        release_parent.touch()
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
