"""FR-016 coverage for Linux Runner process lifetimes and admission."""

import json
import os
from pathlib import Path
import signal
import sys
import time

import pytest

from test_execution_contract import ExecutionProject, start_arguments
from test_transport_contract import local_delivery


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux subreaper behavior requires a Linux process namespace")

LEAF = r"""
import json
import os
from pathlib import Path
import sys
import time

def start_time():
    return Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]

print("worker stdout remains open", flush=True)
print("worker stderr remains open", file=sys.stderr, flush=True)
Path("leaf.tmp").write_text(json.dumps({"pid": os.getpid(), "start_ticks": start_time(), "sid": os.getsid(0)}))
os.replace("leaf.tmp", "leaf.json")
deadline = time.monotonic() + 20
while time.monotonic() < deadline:
    with Path("worker-live").open("a") as stream:
        stream.write("heartbeat\n")
    time.sleep(0.09)
"""

INTERMEDIATE = """
import subprocess
import sys

output = None if sys.argv[2] == "hold-pipes" else subprocess.DEVNULL
subprocess.Popen([sys.executable, "-c", sys.argv[1]], stdin=subprocess.DEVNULL,
                stdout=output, stderr=output, start_new_session=True)
"""

ROOT = """
from pathlib import Path
import subprocess
import sys
import time

subprocess.run([sys.executable, "-c", sys.argv[1], sys.argv[2], sys.argv[3]], check=True)
deadline = time.monotonic() + 20
while time.monotonic() < deadline and not Path("finish-root").exists():
    time.sleep(0.03)
sys.exit(7)
"""


def identity(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except FileNotFoundError:
        return None


def await_file(path):
    deadline = time.monotonic() + 5
    while not path.is_file():
        assert time.monotonic() < deadline, f"Runner did not create {path.name}"
        time.sleep(0.025)
    return json.loads(path.read_text())


def stop_if_current(pid, start_ticks):
    if start_ticks is not None and identity(pid) == start_ticks:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def launch(project, streams, request_id):
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", ROOT, INTERMEDIATE, LEAF, streams],
                  "harness_family": "fixture"}
    attempt = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    payload = {"scope_id": "alpha", "request_id": request_id, **start_arguments(attempt)}
    receipt = project.daemon.cli("subagent.start", **payload)
    spool = project.daemon.home / "spool" / attempt["attempt_id"]
    return attempt, payload, receipt, spool


@pytest.mark.parametrize(("ending", "streams", "state"), [
    ("natural", "hold-pipes", "FAILED"),
    ("cancel", "no-pipes", "CANCELLED"),
    ("timeout", "hold-pipes", "FAILED"),
])
def test_known_terminal_attempt_reaps_session_descendants(local_delivery, ending, streams, state):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace, wall_seconds=2 if ending == "timeout" else None)
    attempt, _, _, spool = launch(project, streams, "launch-tree")
    leaf = await_file(daemon.workspace / "leaf.json")
    try:
        assert leaf["sid"] == leaf["pid"] and identity(leaf["pid"]) == leaf["start_ticks"]
        if ending == "natural":
            (daemon.workspace / "finish-root").touch()
        if ending == "cancel":
            running = project.wait_for_attempt(attempt["attempt_id"], {"RUNNING"})
            outcome = project.write("subagent.cancel", attempt_id=attempt["attempt_id"],
                                    expected_revision=running["revision"])
            assert outcome["state"] == "CANCEL_REQUESTED"

        terminal = project.wait_for_attempt(attempt["attempt_id"], {state})
        assert terminal["terminal_confirmed"]
        if ending == "natural":
            assert terminal["exit_code"] == 7
        if ending == "timeout":
            assert terminal["failure_class"] == "EXECUTION_TIMEOUT"
        result = await_file(spool / "exit.json")
        assert (result["attempt_id"], result["terminal_proof"], result["terminal_confirmed"]) == (
            attempt["attempt_id"], "linux_subreaper", True,
        )
        assert identity(leaf["pid"]) != leaf["start_ticks"]
        marker = daemon.workspace / "worker-live"
        last_write = marker.read_bytes()
        time.sleep(0.22)
        assert marker.read_bytes() == last_write
        if streams == "hold-pipes":
            assert (spool / "stdout.log").read_text() == "worker stdout remains open\n"
            assert (spool / "stderr.log").read_text() == "worker stderr remains open\n"
        capacity = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
        assert capacity["available_for_admission"] == 1
    finally:
        (daemon.workspace / "finish-root").touch()
        stop_if_current(leaf["pid"], leaf["start_ticks"])


def test_lost_wrapper_keeps_admission_closed_after_daemon_restart(local_delivery):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    attempt, payload, original, spool = launch(project, "no-pipes", "launch-before-wrapper-loss")
    leaf = await_file(daemon.workspace / "leaf.json")
    wrapper = await_file(spool / "receipt.json")["wrapper_pid"]
    child = await_file(spool / "child.json")["child_pid"]
    child_start = identity(child)
    wrapper_start = identity(wrapper)
    try:
        assert wrapper_start is not None and identity(leaf["pid"]) == leaf["start_ticks"]
        project.wait_for_attempt(attempt["attempt_id"], {"RUNNING"})
        daemon.close()
        stop_if_current(wrapper, wrapper_start)
        daemon.start()
        failure = project.wait_for_attempt(attempt["attempt_id"], {"SUSPECT"})
        assert not failure.get("terminal_confirmed") and not (spool / "exit.json").exists()
        assert identity(leaf["pid"]) == leaf["start_ticks"]
        capacity = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
        assert capacity["available_for_admission"] == 0
        assert daemon.cli("subagent.start", **payload) == original
        status = project.read("project.status")
        assert [record["attempt_id"] for record in status["attempts"]] == [attempt["attempt_id"]]
        assert await_file(daemon.workspace / "leaf.json") == leaf
    finally:
        stop_if_current(child, child_start)
        stop_if_current(leaf["pid"], leaf["start_ticks"])
