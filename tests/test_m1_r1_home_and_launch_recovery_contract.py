"""Independent COCO-BETA-R1 oracle: private home and four durable crash windows.

Only crash setup writes stored records/spool evidence. Assertions use public
commands, filesystem evidence and observable admission counts. No runner or
transport is replaced with a mock.
"""

import asyncio
from contextlib import contextmanager
import json
import os
import stat
import subprocess
import sys
import time

import pytest

from controller import macos_runner
from controller.core import Caller
from controller.runner import write_json
from controller.daemon import Daemon, DeliveryError
from controller.doctor import run_doctor
from controller.storage import Store
from test_execution_contract import ExecutionProject, start_arguments


OPERATOR = Caller("r1-operator", "operator")
DISPATCH_MARKERS = ("macos-launch.json", "runner-dispatch.json", "receipt.json", "child.json")
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"}


def _resources(path):
    path.write_text(json.dumps({"g": {"maxConcurrent": 1, "pool": {
        "test": [{"model": "fixture", "effort": "high", "harness": "fixture"}],
    }}}))
    return path


class InProcessDelivery:
    """Use the same project fixture against the actual transactional command API."""

    def __init__(self, home, workspace, resources):
        self.home, self.workspace, self.resources = home, workspace, resources
        self.daemon = Daemon(home, resources)

    def cli(self, command, /, **payload):
        return self.daemon.core.execute(command, payload, OPERATOR)

    def close(self):
        self.daemon.core.close()
        self.daemon.lock.close()

    def restart(self):
        self.close()
        self.daemon = Daemon(self.home, self.resources)


@pytest.fixture
def delivery(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    service = InProcessDelivery(home, tmp_path, _resources(tmp_path / "resources.json"))
    try:
        yield service
    finally:
        service.close()


@pytest.fixture
def project(delivery):
    return ExecutionProject(delivery, delivery.workspace)


def _capacity(project, available, unknown):
    group = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
    assert group["available_for_admission"] == available, group
    assert group["unknown_active"] == unknown, group


def _invocation(workspace, mode="cli"):
    if mode == "native":
        return {"mode": mode, "tool": "spawn", "arguments": {}, "harness_family": "fixture"}
    return {"mode": "cli", "harness_family": "fixture", "cwd": str(workspace),
            "argv": [sys.executable, "-c",
                     "from pathlib import Path; p=Path('r1-worker-starts'); "
                     "f=p.open('a'); f.write('started\\n'); f.close()"]}


def _reserve(project, mode="cli", retry_budget=2):
    candidates = project.read("resources.candidates", role="test", config_groups=["g"])
    chain = project.write("subagent.plan_chain", task_id="work", expected_revision=1,
                          config_groups=["g"], ordered_option_ids=[candidates["candidates"][0]["option_id"]],
                          selection_reason="R1 crash-window oracle", max_total_attempts=retry_budget,
                          max_attempts_per_candidate=retry_budget)
    return project.write("subagent.reserve", **project.reservation(
        chain["chain_id"], _invocation(project.daemon.workspace, mode)))


def _status(project, attempt):
    return project.read("subagent.status", attempt_id=attempt["attempt_id"])


def _reconcile(project, attempt):
    daemon = project.daemon.daemon
    asyncio.run(daemon.reconcile_attempt("alpha", _status(project, attempt)))
    return _status(project, attempt)


def _wait_terminal(project, attempt):
    deadline = time.monotonic() + 15
    while True:
        current = _reconcile(project, attempt)
        if current["state"] in TERMINAL:
            return current
        assert time.monotonic() < deadline, current
        time.sleep(.025)


def _home_error(error, *, mode="0755"):
    assert error.code == "HOME_NOT_PRIVATE"
    assert error.details["actual_mode"] == mode
    assert error.details["expected_mode"] == "0700"
    assert "chmod 0700" in error.details["recoverable_action"]


@pytest.mark.parametrize("symlink", [False, True], ids=["directory", "symlink"])
def test_daemon_rejects_nonprivate_home_without_chmod(tmp_path, symlink):
    target = tmp_path / "target"
    target.mkdir(mode=0o755)
    target.chmod(0o755)
    home = tmp_path / "home" if symlink else target
    if symlink:
        home.symlink_to(target, target_is_directory=True)
    try:
        with pytest.raises(DeliveryError) as rejected:
            daemon = Daemon(home)
            # Clean up even when the baseline incorrectly accepts the directory.
            daemon.core.close()
            daemon.lock.close()
        _home_error(rejected.value)
    finally:
        assert stat.S_IMODE(target.stat().st_mode) == 0o755
        assert not symlink or home.is_symlink()


def test_daemon_rejects_symlink_even_when_target_is_private(tmp_path):
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    home = tmp_path / "home"
    home.symlink_to(target, target_is_directory=True)
    with pytest.raises(DeliveryError) as rejected:
        daemon = Daemon(home)
        daemon.core.close()
        daemon.lock.close()
    assert rejected.value.code == "HOME_NOT_PRIVATE"
    assert stat.S_IMODE(target.stat().st_mode) == 0o700


@pytest.mark.parametrize("mode", [0o755, 0o700], ids=["blocked", "verified"])
def test_doctor_reports_home_authority_and_continues_checks(tmp_path, mode):
    home = tmp_path / "home"
    home.mkdir(mode=mode)
    home.chmod(mode)
    secret_name = "private-customer-filename-must-not-appear"
    (home / secret_name).write_text("private")
    report = run_doctor(home, "authority", None, None, verify_github=False)
    assert stat.S_IMODE(home.stat().st_mode) == mode
    assert secret_name not in json.dumps(report)
    checks = {check["check_id"]: check for check in report["checks"]}
    assert any(name.startswith("resources.") for name in checks)
    assert any(name.startswith("github.") for name in checks)
    check = checks["authority.home"]
    assert check["actual_mode"] == f"{mode:04o}"
    assert check["expected_mode"] == "0700"
    assert check["status"] == ("VERIFIED" if mode == 0o700 else "BLOCKED")
    if mode == 0o755:
        assert check["reason"] == "HOME_NOT_PRIVATE"
        assert check["actor"] == "local_operator"
        assert "chmod 0700" in check["action"]
        assert check["verify"]


@pytest.mark.parametrize("command", ["subagent.reserve", "subagent.begin", "subagent.start"])
def test_window1_formal_dispatch_rejects_home_without_new_attempt_or_capacity(project, command):
    mode = "native" if command == "subagent.begin" else "cli"
    if command == "subagent.reserve":
        payload = project.reservation(project.chain(), _invocation(project.daemon.workspace))
    else:
        held = _reserve(project, mode)
        payload = start_arguments(held)
    before = project.read("project.status")["attempts"]
    available_before = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
    if command == "subagent.reserve":
        assert before == []
        _capacity(project, 1, 0)
    project.daemon.home.chmod(0o755)
    try:
        with pytest.raises(DeliveryError) as rejected:
            project.write(command, **payload)
        _home_error(rejected.value)
        assert project.read("project.status")["attempts"] == before
        assert all(a["state"] in {"RESERVED", "QUEUED"} for a in before)
        assert not list((project.daemon.home / "spool").glob("*/receipt.json"))
        after = project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]
        assert after == available_before
        assert stat.S_IMODE(project.daemon.home.stat().st_mode) == 0o755
    finally:
        project.daemon.home.chmod(0o700)


@pytest.mark.parametrize("interruption", ["permissions", "cancel", "cancel_empty_logs"])
def test_window2_pre_dispatch_failure_releases_once_and_allows_retry(project, interruption):
    held = _reserve(project)
    started = project.write("subagent.start", **start_arguments(held))
    folder = project.daemon.home / "spool" / held["attempt_id"]
    assert not any((folder / name).exists() for name in DISPATCH_MARKERS)
    if interruption == "permissions":
        project.daemon.home.chmod(0o755)
        try:
            try:
                asyncio.run(project.daemon.daemon.launch_attempt(started))
            except DeliveryError as error:
                assert error.code == "HOME_NOT_PRIVATE"
            ended = _reconcile(project, held)
            assert ended["state"] in TERMINAL, ended
            assert ended["terminal_confirmed"] is True
        finally:
            project.daemon.home.chmod(0o700)
    else:
        if interruption == "cancel_empty_logs":
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "stdout.log").touch()
            (folder / "stderr.log").touch()
        project.write("subagent.cancel", attempt_id=held["attempt_id"], expected_revision=started["revision"])
        ended = _reconcile(project, held)
    assert ended["state"] in TERMINAL and ended["terminal_confirmed"] is True, ended
    proof = json.loads((folder / "exit.json").read_text())
    assert proof["terminal_confirmed"] is True and proof["terminal_proof"] == "not_started"
    assert not any((folder / name).exists() for name in DISPATCH_MARKERS)
    assert not (project.daemon.workspace / "r1-worker-starts").exists()
    _capacity(project, 1, 0)
    project.daemon.restart()
    assert _status(project, held)["terminal_confirmed"] is True
    _capacity(project, 1, 0)
    task = project.read("task.get", task_id="work")
    project.write("task.retry", task_id="work", expected_revision=task["revision"], reason="Retry after proven non-start")
    replacement = project.write("subagent.reserve", **project.reservation(
        held["chain_id"], held["invocation"], revision=task["task_revision"]))
    asyncio.run(project.daemon.daemon.start(project.payload(**start_arguments(replacement)), OPERATOR))
    assert _wait_terminal(project, replacement)["terminal_confirmed"] is True
    assert (project.daemon.workspace / "r1-worker-starts").read_text().splitlines() == ["started"]
    _capacity(project, 1, 0)


def _crash_record(project, legacy=False):
    held = _reserve(project)
    started = project.write("subagent.start", **start_arguments(held))
    folder = project.daemon.home / "spool" / held["attempt_id"]
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if legacy:
        # Persist a legacy unresolved record, without inventing exit evidence.
        store = project.daemon.daemon.core.store
        store.put("alpha", "attempt", held["attempt_id"], {**started, "state": "SUSPECT"}, started["revision"])
    else:
        marker = "macos-launch.json" if sys.platform == "darwin" else "runner-dispatch.json"
        intent = {"attempt_id": held["attempt_id"], "dispatched_at": time.time()}
        if sys.platform == "darwin":
            label = "org.coco.runner." + held["attempt_id"]
            intent.update(boot_session=macos_runner.boot_session(), label=label,
                          target=f"gui/{os.geteuid()}/{label}")
        (folder / marker).write_text(json.dumps(intent))
        (folder / "stdout.log").touch()
        (folder / "stderr.log").touch()
    project.daemon.restart()
    _reconcile(project, held)
    return held, folder


def test_window3_dispatch_marker_without_receipt_keeps_slot_and_exposes_diagnostics(project):
    held, folder = _crash_record(project)
    current = _status(project, held)
    assert current["state"] == "SUSPECT" and current.get("terminal_confirmed") is not True, current
    assert not any((folder / name).exists() for name in ("receipt.json", "macos-scope.json", "exit.json"))
    assert (folder / "stdout.log").read_bytes() == (folder / "stderr.log").read_bytes() == b""
    _capacity(project, 0, 1)
    diagnostics = current["suspect_diagnostics"]
    assert diagnostics["outcome_class"] == "UNKNOWN_POSSIBLE_START"
    assert all(diagnostics[key] for key in ("missing_evidence", "remediation_action", "recheck_condition"))
    with pytest.raises(DeliveryError):
        project.write("subagent.reserve", **project.reservation(held["chain_id"], held["invocation"]))
    assert len(project.read("project.status")["attempts"]) == 1
    assert not (project.daemon.workspace / "r1-worker-starts").exists()
    _capacity(project, 0, 1)


def _resolution(project, held, resolution="confirmed_not_started"):
    evidence = project.write("object.put", content="Operator isolated the fixture launch scope; no live writers remain.")
    return project.payload(attempt_id=held["attempt_id"], expected_revision=_status(project, held)["revision"],
                           isolation_attestation="Launch scope isolated; no writer can resume.",
                           resolution=resolution, evidence_ref=evidence["object_ref"])


@pytest.mark.parametrize("legacy", [False, True], ids=["dispatch", "legacy"])
@pytest.mark.parametrize("role", ["leader", "develop"])
def test_suspect_resolution_requires_operator(project, legacy, role):
    held, _ = _crash_record(project, legacy)
    payload = _resolution(project, held)
    caller = Caller("r1-nonoperator", role, "alpha", "work", run_id=held.get("run_id"))
    with pytest.raises(DeliveryError) as rejected:
        project.daemon.daemon.core.execute("subagent.reconcile_suspect", payload, caller)
    assert rejected.value.code == "PERMISSION_REQUIRED"
    assert _status(project, held).get("terminal_confirmed") is not True
    _capacity(project, 0, 1)


@pytest.mark.parametrize("legacy", [False, True], ids=["dispatch", "legacy"])
@pytest.mark.parametrize("evidence", [None, "not-a-stored-object", "0" * 64], ids=["missing", "invalid", "absent"])
def test_suspect_resolution_requires_stored_evidence(project, legacy, evidence):
    held, _ = _crash_record(project, legacy)
    payload = _resolution(project, held)
    if evidence is None:
        payload.pop("evidence_ref")
    else:
        payload["evidence_ref"] = evidence
    with pytest.raises(DeliveryError) as rejected:
        project.daemon.daemon.core.execute("subagent.reconcile_suspect", payload, OPERATOR)
    assert rejected.value.code in {"INPUT_INVALID", "RECOVERY_INCOMPLETE", "NOT_FOUND", "EVIDENCE_STALE"}
    assert _status(project, held).get("terminal_confirmed") is not True
    _capacity(project, 0, 1)


@contextmanager
def _other_process_lock(folder):
    # A genuine other process owns flock; stdin EOF releases it even on failure.
    script = """
import fcntl, sys
with open(sys.argv[1], 'a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    print('locked', flush=True)
    sys.stdin.read()
"""
    process = subprocess.Popen([sys.executable, "-c", script, str(folder / "launch.lock")],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "locked"
        yield
    finally:
        process.communicate(timeout=5)
        assert process.returncode == 0


@pytest.mark.parametrize("legacy", [False, True], ids=["dispatch", "legacy"])
def test_suspect_resolution_rejects_active_launch_lock(project, legacy):
    held, folder = _crash_record(project, legacy)
    payload = _resolution(project, held)
    with _other_process_lock(folder):
        with pytest.raises(DeliveryError) as rejected:
            project.daemon.daemon.core.execute("subagent.reconcile_suspect", payload, OPERATOR)
        assert rejected.value.code == "OPERATION_UNKNOWN"
        assert _status(project, held).get("terminal_confirmed") is not True
        _capacity(project, 0, 1)


@pytest.mark.parametrize("legacy", [False, True], ids=["dispatch", "legacy"])
@pytest.mark.parametrize("resolution", ["confirmed_not_started", "confirmed_terminated"])
def test_operator_evidence_resolves_suspect_once_with_audit(project, legacy, resolution):
    held, _ = _crash_record(project, legacy)
    payload = _resolution(project, held, resolution)
    response = project.daemon.daemon.core.execute("subagent.reconcile_suspect", payload, OPERATOR)
    assert response["result"]["terminal_confirmed"] is True
    assert _status(project, held)["state"] in TERMINAL
    _capacity(project, 1, 0)
    assert project.daemon.daemon.core.execute("subagent.reconcile_suspect", payload, OPERATOR) == response
    project.daemon.restart()
    assert project.daemon.daemon.core.execute("subagent.reconcile_suspect", payload, OPERATOR) == response
    events = project.read("events.read", cursor=0)
    resolved = [event for event in events if event["kind"] == "subagent.suspect_resolved"]
    assert len(resolved) == 1, resolved
    assert held["attempt_id"] in json.dumps(resolved[0])
    assert payload["evidence_ref"] in json.dumps(resolved[0])
    _capacity(project, 1, 0)


def test_missing_home_created_0700_under_umask_and_real_dispatch_succeeds(tmp_path):
    home = tmp_path / "home"
    resources = _resources(tmp_path / "resources.json")
    previous = os.umask(0o022)
    try:
        service = InProcessDelivery(home, tmp_path, resources)
    finally:
        os.umask(previous)
    try:
        assert stat.S_IMODE(home.stat().st_mode) == 0o700
        project = ExecutionProject(service, tmp_path)
        output = project.write("object.put", content="Real runner result.")["object_ref"]
        invocation = _invocation(tmp_path)
        invocation["argv"] = [sys.executable, "-c", """
import json, os, sys
from pathlib import Path
Path('r1-worker-starts').write_text('started\\n')
manifest = json.loads(Path(os.environ['COCO_CONTEXT_PATH']).read_text())
manifest.update(schema_version=1, outcome='OUTPUT_READY', outputs=[{'kind': 'object', 'ref': sys.argv[1]}])
Path(os.environ['COCO_RESULT_PATH']).write_text(json.dumps(manifest))
""", output]
        held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
        asyncio.run(service.daemon.start(project.payload(**start_arguments(held)), OPERATOR))
        ended = _wait_terminal(project, held)
        assert ended["terminal_confirmed"] is True and ended["exit_code"] == 0
        assert (tmp_path / "r1-worker-starts").read_text().splitlines() == ["started"]
        assert ended["state"] == "SUCCEEDED", ended
        _capacity(project, 1, 0)
    finally:
        service.close()


def test_window4_durable_terminal_receipt_recovers_after_daemon_restart(project):
    held = _reserve(project)
    asyncio.run(project.daemon.daemon.start(project.payload(**start_arguments(held)), OPERATOR))
    # No reconciliation runs in this fixture: SQLite still says STARTING while
    # the real independent runner persists terminal evidence.
    home, resources = project.daemon.home, project.daemon.resources
    project.daemon.close()
    try:
        exit_path = home / "spool" / held["attempt_id"] / "exit.json"
        deadline = time.monotonic() + 15
        while not exit_path.exists():
            assert time.monotonic() < deadline, "real runner did not persist exit.json"
            time.sleep(.025)
        if sys.platform == "darwin":
            # Persist real kernel coalition proof without SQLite accounting.
            # This reproduces the cut after proof publication, before commit.
            folder = exit_path.parent
            intent = json.loads((folder / "macos-launch.json").read_text())
            context = macos_runner.recovery_intent(folder, intent.get("controller_binding"))
            while json.loads(exit_path.read_text()).get("terminal_confirmed") is not True:
                assert time.monotonic() < deadline, "coalition did not become empty"
                macos_runner.confirm_exit(folder, json.loads(exit_path.read_text()), write_json,
                                          intent_context=context)
                time.sleep(.025)
        store = Store(home)
        try:
            assert store.get("alpha", "attempt", held["attempt_id"])["state"] == "STARTING"
        finally:
            store.close()
    finally:
        project.daemon.daemon = Daemon(home, resources)
    proof = json.loads(exit_path.read_text())
    assert proof["terminal_confirmed"] is True
    assert _status(project, held)["state"] == "STARTING"
    ended = _wait_terminal(project, held)
    assert ended["terminal_confirmed"] is True
    _capacity(project, 1, 0)
    cancel = project.payload(attempt_id=held["attempt_id"], expected_revision=ended["revision"])
    for _ in range(2):
        try:
            project.daemon.daemon.core.execute("subagent.cancel", cancel, OPERATOR)
        except DeliveryError as error:
            assert error.code == "STATE_CONFLICT"
        _capacity(project, 1, 0)
    # Re-deliver the same durable runner report through recovery after restart.
    project.daemon.restart()
    assert _reconcile(project, held) == ended
    assert json.loads(exit_path.read_text()) == proof
    assert (project.daemon.workspace / "r1-worker-starts").read_text().splitlines() == ["started"]
    _capacity(project, 1, 0)


def test_preexisting_result_json_quarantines_non_dsh_launch_without_accepting_manifest(project):
    held = _reserve(project)
    output_ref = project.write("object.put", content="preexisting forged output")["object_ref"]
    context = json.loads(project.read("object.get", object_ref=held["context_ref"])["content"])
    forged_manifest = {
        "schema_version": 1,
        "project_id": context["project_id"],
        "task_id": context["task_id"],
        "attempt_id": context["attempt_id"],
        "task_revision": context["task_revision"],
        "task_brief_digest": context["task_brief_digest"],
        "authority_epoch": context["authority_epoch"],
        "outcome": "OUTPUT_READY",
        "outputs": [{"kind": "object", "ref": output_ref}],
    }
    forged_bytes = (json.dumps(forged_manifest, sort_keys=True) + "\n").encode("utf-8")
    folder = project.daemon.home / "spool" / held["attempt_id"]
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    (folder / "result.json").write_bytes(forged_bytes)

    asyncio.run(project.daemon.daemon.start(project.payload(**start_arguments(held)), OPERATOR))
    observed = _reconcile(project, held)
    assert observed["state"] == "SUSPECT", observed
    assert "result.json" in (observed.get("reconciliation_error") or ""), observed
    assert observed.get("terminal_confirmed") is not True
    assert not any((folder / name).exists() for name in DISPATCH_MARKERS)
    assert not (project.daemon.workspace / "r1-worker-starts").exists()
    assert (folder / "result.json").read_bytes() == forged_bytes
    assert project.read("task.get", task_id="work")["state"] != "OUTPUT_READY"
