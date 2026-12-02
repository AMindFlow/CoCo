"""D.8 process and Git worktree checks through the installed CLI and daemon."""

import json
import os
import subprocess
import sys
import time
from itertools import count
from pathlib import Path

import pytest

from test_controller_contract import task
from test_handoff_contract import handoff_job as await_job
from test_transport_contract import local_delivery, register_project


class ExecutionProject:
    def __init__(self, daemon, workspace, *, kind="analysis", wall_seconds=None):
        self.daemon = daemon
        self.requests = count(1)
        self.write(
            "project.register", expected_absent=True, repository_id="fixture-repo", name="execution-fixture",
            target_branch="main", workspace=str(workspace), policy={},
        )
        self.write(
            "baseline.confirm", expected_revision=0, baseline={"requirements": ["Fixture scope"]},
            raw_message="Approve this fixture.", actor_id="fixture-user",
        )
        project = self.read("project.status")["project"]
        work = task("work") | {"kind": kind, "owned_paths": ["artifact.txt"]}
        if wall_seconds is not None:
            work["max_execution_wall_seconds"] = wall_seconds
        self.write(
            "plan.commit", expected_revision=0, baseline_ref=project["baseline_ref"],
            tasks=[work],
        )
        self.write("run.start", expected_revision=0)
        daemon.cli(
            "resources.observe", scope_id="authority", request_id="observe-local-execution",
            observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"},
        )

    def payload(self, **data):
        return {"scope_id": "alpha", "request_id": f"execution-fixture-{next(self.requests)}", **data}

    def write(self, command, **data):
        return self.daemon.cli(command, **self.payload(**data))["result"]

    def read(self, command, **data):
        return self.daemon.cli(command, scope_id="alpha", **data)

    def reject(self, command, code, **data):
        reply = self.daemon.cli_process(command, self.payload(**data))
        assert reply.returncode != 0
        assert json.loads(reply.stderr)["error"]["code"] == code

    def chain(self, revision=1):
        available = self.read("resources.candidates", role="test", config_groups=["g"])
        return self.write(
            "subagent.plan_chain", task_id="work", expected_revision=revision, config_groups=["g"],
            ordered_option_ids=[available["candidates"][0]["option_id"]], selection_reason="Use the fixture worker.",
        )["chain_id"]

    def reservation(self, chain_id, invocation, *, revision=1):
        return {
            "task_id": "work", "expected_revision": revision, "chain_id": chain_id, "invocation": invocation,
            "requested_model": "fixture", "requested_effort": "high",
        }

    def prepare(self, commit):
        queued = await_job(
            self.daemon, "workspace.prepare", **self.payload(
                task_id="work", expected_revision=1, branch="feature/work", base_commit=commit,
            ),
        )
        assert queued["status"] == "SUCCEEDED", queued
        return queued["result"]

    def wait_for_attempt(self, attempt_id, states):
        deadline = time.monotonic() + 10
        while True:
            observed = self.read("subagent.status", attempt_id=attempt_id)
            if observed["state"] in states:
                return observed
            assert time.monotonic() < deadline, observed
            time.sleep(0.025)


def start_arguments(attempt):
    return {
        "attempt_id": attempt["attempt_id"], "expected_revision": attempt["revision"],
        "ticket": attempt["ticket"], "plan_digest": attempt["plan_digest"],
    }


def git(workspace, *args):
    return subprocess.run(
        ["git", "-C", str(workspace), "-c", "user.name=CoCo Fixture", "-c", "user.email=fixture@example.test", *args],
        check=True, capture_output=True, text=True, timeout=10,
    ).stdout.strip()


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "repository"
    root.mkdir()
    git(root, "init", "--initial-branch=main")
    (root / "artifact.txt").write_text("Original file.\n", encoding="utf-8")
    git(root, "add", "artifact.txt")
    git(root, "commit", "-m", "Create fixture")
    return root, git(root, "rev-parse", "HEAD")


@pytest.mark.parametrize(("kind", "mode"), [("change", "native"), ("document", "cli")])
def test_writing_task_without_worktree_cannot_start(local_delivery, checkout, kind, mode):
    repo, _ = checkout
    project = ExecutionProject(local_delivery, repo, kind=kind)
    if mode == "native":
        command = "subagent.begin"
        invocation = {"mode": mode, "tool": "spawn", "arguments": {}, "harness_family": "fixture"}
    else:
        command = "subagent.start"
        invocation = {"mode": mode, "argv": [sys.executable, "-c", "pass"], "harness_family": "fixture"}
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))

    project.reject(command, "WORKSPACE_REQUIRED", **start_arguments(held))

    assert project.read("subagent.status", attempt_id=held["attempt_id"])["state"] == "RESERVED"
    assert git(repo, "status", "--porcelain") == ""


def test_prepared_checkout_changes_plan_revision_and_isolates_real_cli_writes(local_delivery, checkout):
    repo, base_commit = checkout
    project = ExecutionProject(local_delivery, repo, kind="document")
    old_chain = project.chain()
    prepared = project.prepare(base_commit)
    revision = prepared["task_revision"]
    workspace = Path(prepared["workspace"])
    assert revision == 2
    assert workspace != repo
    assert git(workspace, "rev-parse", "HEAD") == base_commit
    assert git(workspace, "branch", "--show-current") == "feature/work"

    output = project.write("object.put", content="Documentation fixture output.")["object_ref"]
    worker = """
import json
import os
import sys
from pathlib import Path

Path("artifact.txt").write_text("Written inside the task checkout.\\n", encoding="utf-8")
manifest = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text())
manifest["schema_version"] = 1
manifest["outcome"] = "OUTPUT_READY"
manifest["outputs"] = [{"kind": "object", "ref": sys.argv[1]}]
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(manifest))
"""
    invocation = {
        "mode": "cli", "argv": [sys.executable, "-c", worker, output],
        "cwd": str(repo), "harness_family": "fixture",
    }
    project.reject("subagent.reserve", "STATE_CONFLICT", **project.reservation(old_chain, invocation, revision=revision))
    chain = project.chain(revision)
    held = project.write("subagent.reserve", **project.reservation(chain, invocation, revision=revision))
    assert Path(held["workspace"]) == workspace
    project.write("subagent.start", **start_arguments(held))
    done = project.wait_for_attempt(held["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})

    assert done["state"] == "SUCCEEDED"
    assert (workspace / "artifact.txt").read_text() == "Written inside the task checkout.\n"
    assert (repo / "artifact.txt").read_text() == "Original file.\n"
    assert git(repo, "rev-parse", "HEAD") == base_commit
    assert git(repo, "status", "--porcelain") == ""


def test_replacing_task_branch_head_before_begin_invalidates_ticket(local_delivery, checkout):
    repo, base_commit = checkout
    project = ExecutionProject(local_delivery, repo, kind="change")
    prepared = project.prepare(base_commit)
    workspace = Path(prepared["workspace"])
    revision = prepared["task_revision"]
    invocation = {"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}
    held = project.write("subagent.reserve", **project.reservation(project.chain(revision), invocation, revision=revision))

    git(workspace, "commit", "--allow-empty", "-m", "Advance task branch before execution")
    assert git(workspace, "rev-parse", "HEAD") != base_commit
    project.reject("subagent.begin", "WORKSPACE_HEAD_CHANGED", **start_arguments(held))
    assert project.read("subagent.status", attempt_id=held["attempt_id"])["state"] == "RESERVED"
    assert git(repo, "rev-parse", "HEAD") == base_commit


def start_daemon_with_fault(daemon, script, *fixture_arguments):
    with daemon.log.open("ab") as log:
        daemon.daemon = subprocess.Popen(
            [
                sys.executable, "-c", script, *fixture_arguments, "--home", str(daemon.home),
                "--resources", str(daemon.resources),
            ],
            stdout=subprocess.DEVNULL,
            stderr=log,
        )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and daemon.daemon.poll() is None:
        if daemon.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
            return
        time.sleep(0.025)
    pytest.fail(f"fault fixture daemon did not become reachable: {daemon.log.read_text()}")


def test_cancel_after_crash_in_start_intent_window_proves_cli_never_spawned(local_delivery):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    invocation = {
        "mode": "cli",
        "argv": [sys.executable, "-c", "from pathlib import Path; Path('unexpected-worker').touch()"],
        "harness_family": "fixture",
    }
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    start = project.payload(**start_arguments(held))
    attempt_id = held["attempt_id"]
    folder = daemon.home / "spool" / attempt_id
    daemon.close()
    start_daemon_with_fault(daemon, """
import os
from controller.daemon import Daemon, main

async def crash_before_spool(self, attempt):
    os._exit(73)

Daemon.launch_attempt = crash_before_spool
main()
""")

    interrupted_start = daemon.cli_process("subagent.start", start)
    assert interrupted_start.returncode != 0
    assert daemon.daemon.wait(timeout=5) == 73
    assert not folder.exists()

    reconcile_gate = daemon.workspace / "resume-reconciliation"
    start_daemon_with_fault(daemon, """
import asyncio
import sys
from pathlib import Path
from controller.daemon import Daemon, main

gate = Path(sys.argv.pop(1))
original = Daemon.reconcile

async def wait_for_cancel(self):
    while not gate.exists():
        await asyncio.sleep(0.02)
    await original(self)

Daemon.reconcile = wait_for_cancel
main()
""", str(reconcile_gate))
    uncertain = project.read("subagent.status", attempt_id=attempt_id)
    assert uncertain["state"] == "STARTING"
    capacity = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
    assert capacity["available_for_admission"] == 0
    project.write("subagent.cancel", attempt_id=attempt_id, expected_revision=uncertain["revision"])
    reconcile_gate.touch()

    ended = project.wait_for_attempt(attempt_id, {"CANCELLED", "SUSPECT", "FAILED"})
    assert ended["state"] == "CANCELLED"
    assert daemon.cli("subagent.start", **start)["accepted"] is True
    assert project.read("subagent.status", attempt_id=attempt_id)["state"] == "CANCELLED"
    after = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
    assert after["available_for_admission"] == 1
    assert not (folder / "receipt.json").exists()
    assert not (daemon.workspace / "unexpected-worker").exists()


def test_running_cli_cancel_terminates_child_process_group_before_releasing_capacity(local_delivery):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    register_project(daemon, "beta")
    descendant = """
import os
import signal
import time
from pathlib import Path

def stop(signum, frame):
    Path("descendant-saw-cancel").touch()
    while not Path("release-descendant").exists():
        time.sleep(.01)
    Path("descendant-stopped").touch()
    raise SystemExit(0)

signal.signal(signal.SIGTERM, stop)
Path("descendant-pid.tmp").write_text(str(os.getpid()))
Path("descendant-pid.tmp").rename("descendant-running")
time.sleep(20)
"""
    worker = """
import subprocess
import signal
import sys
from pathlib import Path

signal.signal(signal.SIGTERM, lambda signum, frame: None)
child = subprocess.Popen([sys.executable, "-c", sys.argv[1]])
child.wait(timeout=21)
Path("parent-reaped-descendant").touch()
"""
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", worker, descendant], "harness_family": "fixture"}
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    attempt_id = held["attempt_id"]
    project.write("subagent.start", **start_arguments(held))
    running = project.wait_for_attempt(attempt_id, {"RUNNING"})
    ready = daemon.workspace / "descendant-running"
    deadline = time.monotonic() + 5
    while not ready.exists():
        assert time.monotonic() < deadline, "descendant never confirmed readiness"
        time.sleep(0.025)

    try:
        cancelled = project.write("subagent.cancel", attempt_id=attempt_id, expected_revision=running["revision"])
        assert cancelled["state"] == "CANCEL_REQUESTED" and cancelled.get("terminal_confirmed") is not True
        signalled = daemon.workspace / "descendant-saw-cancel"
        deadline = time.monotonic() + 5
        while not signalled.exists():
            assert time.monotonic() < deadline, "descendant did not acknowledge cancellation"
            time.sleep(.01)
        pid = int(ready.read_text(encoding="utf-8"))
        os.kill(pid, 0)
        received = daemon.cli("object.put", scope_id="beta", request_id="write-during-process-exit",
                              content="The other project can write while cancellation waits for exit.")
        assert received["accepted"] is True
        os.kill(pid, 0)
        assert not (daemon.workspace / "descendant-stopped").exists()
        pending = project.read("subagent.status", attempt_id=attempt_id)
        assert pending.get("terminal_confirmed") is not True
    finally:
        (daemon.workspace / "release-descendant").touch()
    # macOS may briefly report SUSPECT while the just-exited coalition settles.
    terminal = project.wait_for_attempt(attempt_id, {"CANCELLED", "FAILED", "LOST", "SUCCEEDED"})
    assert terminal["state"] == "CANCELLED" and terminal["terminal_confirmed"] is True, terminal
    if sys.platform == "darwin":
        folder = daemon.home / "spool" / attempt_id
        proof = json.loads((folder / "exit.json").read_text(encoding="utf-8"))
        scope = json.loads((folder / "macos-scope.json").read_text(encoding="utf-8"))
        assert proof["attempt_id"] == attempt_id and proof["macos_scope"] == scope
        assert proof["terminal_proof"] == "darwin_coalition_empty" and proof["terminal_confirmed"] is True
        assert 0 < proof["tasks_started"] == proof["tasks_exited"]
    assert (daemon.workspace / "descendant-stopped").exists()
    assert (daemon.workspace / "parent-reaped-descendant").exists()
    events = daemon.cli("events.read", scope_id="beta", cursor=received["events_cursor"] - 1)
    assert any(event["seq"] == received["events_cursor"] and event["kind"] == "object.put" for event in events)
    capacity = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
    assert capacity["available_for_admission"] == 1
