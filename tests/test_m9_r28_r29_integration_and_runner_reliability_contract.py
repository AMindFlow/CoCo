"""Independent M9 Track A oracle, baseline 842d9f9; expected red before R28/R29.

R28 uses real Git and seeded accepted records (not a claim that verification ran).
R29 uses real children and storage; only Darwin kernel/launchd evidence is simulated.
Authoring validation is py_compile only, as requested by the workpack owner.
"""

import asyncio
import errno
import json
import os
from pathlib import Path
import plistlib
import shlex
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

from controller import daemon as daemon_module, intent, macos_runner, runner
from test_controller_contract import ControllerFixture, task
from test_execution_contract import ExecutionProject, start_arguments
from test_m1_r1_home_and_launch_recovery_contract import InProcessDelivery, _reserve, _resources
from test_m2_r4_local_verification_contract import commit_files, git


SCOPE = "m9-track-a"
SECRET = "supersecret123"
FINAL_CORE = "def core():\n    return 4\n"


@pytest.fixture
def harness(tmp_path):
    h = ControllerFixture(tmp_path)
    try:
        yield h
    finally:
        h.controller.close()


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "M9 Oracle")
    git(repo, "config", "user.email", "m9@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "core.hooksPath", os.devnull)
    base = commit_files(repo, {"README.md": "M9 integration contract\n"})
    return repo, base


def _branch_commit(repo, branch, base, files):
    git(repo, "checkout", "-b", branch, base)
    return commit_files(repo, files)


def _register(h, repo, tasks):
    h.write("project.register", SCOPE, caller=h.operator, expected_absent=True,
            repository_id="m9-local", name="M9", target_branch="main", workspace=str(repo), policy={})
    baseline = h.confirm_baseline(SCOPE)
    h.write("plan.commit", SCOPE, expected_revision=0, baseline_ref=baseline, tasks=tasks)
    h.write("run.start", SCOPE, expected_revision=0)


def _accepted(h, task_id, base, commit, revision=1):
    store = h.controller.store
    row = store.get(SCOPE, "task", task_id)
    row.update(state="DONE", completion_tier="local", worktree_base_commit=base,
               verified_git_commits=[commit], task_revision=revision)
    store.put(SCOPE, "task", task_id, row, row["revision"])


def _verification(h, vid, base, test_id, test_commit, develop_commit, tree, created):
    record = dict(verification_id=vid, status="PASSED", created_at=created,
                  base_commit=base, test_task_id=test_id, develop_task_id="dev-core",
                  test_commit=test_commit, develop_commit=develop_commit, combined_tree=tree)
    h.controller.store.put(SCOPE, "local_verification", vid, record, None)
    return record


def _summary(h):
    return h.query("project.brief", SCOPE)["local_delivery_summary"]


def _apply_commands(repo, commands):
    assert commands, "Unintegrated accepted changes need executable commands"
    for command in commands:
        # Execute the exact published shell text, without repairing/reordering it.
        result = subprocess.run(command, shell=True, cwd=repo, capture_output=True,
                                text=True, timeout=15)
        assert result.returncode == 0, (command, result.stdout, result.stderr)
        assert not git(repo, "ls-files", "--unmerged"), command
        assert not (repo / ".git" / "CHERRY_PICK_HEAD").exists(), command
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("round_one_integrated", [False, True], ids=["round5-unintegrated", "partially-integrated"])
def test_r28_cross_round_multi_retry_commands_match_latest_tree(harness, tmp_path, round_one_integrated):
    repo, base = _repo(tmp_path)
    t1 = _branch_commit(repo, "test-r1", base,
                        {"tests/test_core.py": "from pkg.core import core\ndef test_core(): assert core() > 0\n"})
    d1 = _branch_commit(repo, "dev-core", base, {"pkg/core.py": "def core():\n    return -1\n"})
    d2 = commit_files(repo, {"pkg/core.py": "def core():\n    return 1\n"})
    git(repo, "checkout", "-b", "oracle-r1", base)
    git(repo, "cherry-pick", t1, d1, d2)
    tree1 = git(repo, "rev-parse", "HEAD^{tree}")
    git(repo, "checkout", "main")
    _register(harness, repo, [
        task("test-r1") | {"kind": "verification", "deliver_to": "local"},
        task("test-r2") | {"kind": "verification", "deliver_to": "local"},
        task("dev-core") | {"role": "develop", "kind": "change", "deliver_to": "local"},
    ])
    _accepted(harness, "test-r1", base, t1)
    _accepted(harness, "dev-core", base, d2)
    _verification(harness, "vid1", base, "test-r1", t1, d2, tree1, 1)
    assert _summary(harness)["integrated_into_target_branch"] is False
    if round_one_integrated:
        git(repo, "cherry-pick", t1, d1, d2)
    else:
        assert git(repo, "rev-parse", "main") == base

    # Patched/re-dispatched dev task retains its identity, but now bases at d2.
    git(repo, "checkout", "dev-core")
    d3 = commit_files(repo, {"pkg/core.py": "def core():\n    return 3\n"})
    d4 = commit_files(repo, {"pkg/core.py": FINAL_CORE})
    t2 = _branch_commit(repo, "test-r2", d2,
                        {"tests/test_r2.py": "from pkg.core import core\ndef test_r2(): assert core() == 4\n"})
    git(repo, "checkout", "-b", "oracle-r2", "oracle-r1")
    git(repo, "cherry-pick", t2, d3, d4)
    tree2 = git(repo, "rev-parse", "HEAD^{tree}")
    git(repo, "checkout", "main")
    _accepted(harness, "dev-core", d2, d4, revision=2)
    _accepted(harness, "test-r2", d2, t2)
    vid2 = _verification(harness, "vid2", d2, "test-r2", t2, d4, tree2, 2)
    before = _summary(harness)
    assert before["integrated_into_target_branch"] is False
    assert before["latest_passed_verification_id"] == "vid2"
    old_count = int(git(repo, "rev-list", "--count", "main"))
    _apply_commands(repo, before["recommended_integration_commands"])
    # Counts forbid hidden replay, empty commits, or squash-based substitutes.
    assert int(git(repo, "rev-list", "--count", "main")) - old_count == (3 if round_one_integrated else 6)
    assert git(repo, "rev-parse", "main^{tree}") == vid2["combined_tree"]
    assert (repo / "pkg/core.py").read_text() == FINAL_CORE
    assert (repo / "tests/test_core.py").is_file()
    assert (repo / "tests/test_r2.py").is_file()
    after = _summary(harness)
    assert after["integrated_into_target_branch"] is True
    assert after["recommended_integration_commands"] == []


@pytest.mark.parametrize("shape", ["chain", "shared-prefix", "prerequisite-order"])
def test_r28_dag_prerequisites_apply_once_in_order(harness, tmp_path, shape):
    repo, base = _repo(tmp_path)
    a = _branch_commit(repo, "a", base, {"pkg/core.py": "value = 1\n"})
    c = _branch_commit(repo, "c", a, {"pkg/core.py": "value = 2\n"})
    d = _branch_commit(repo, "d", a, {"d.txt": "D\n"})
    git(repo, "checkout", "-b", "expected", base)
    git(repo, "cherry-pick", a, c)
    if shape != "chain":
        git(repo, "cherry-pick", d)
    expected_tree = git(repo, "rev-parse", "HEAD^{tree}")
    git(repo, "checkout", "main")
    entries = {
        "chain": [(base, a), (a, c)],
        "shared-prefix": [(base, c), (base, d)],
        "prerequisite-order": [(base, a), (a, c), (base, d)],
    }[shape]
    _register(harness, repo, [task(f"dev-{i}") | {"role": "develop", "kind": "change"}
                              for i in range(len(entries))])
    for i, (start, tip) in enumerate(entries):
        _accepted(harness, f"dev-{i}", start, tip)
    _apply_commands(repo, _summary(harness)["recommended_integration_commands"])
    assert git(repo, "rev-parse", "main^{tree}") == expected_tree
    assert int(git(repo, "rev-list", "--count", f"{base}..main")) == (2 if shape == "chain" else 3)
    assert _summary(harness)["recommended_integration_commands"] == []


def test_r28_integrated_fast_path_does_not_enumerate_commands(harness, tmp_path, monkeypatch):
    repo, base = _repo(tmp_path)
    tip = commit_files(repo, {"a.txt": "accepted\n"})
    _register(harness, repo, [task("a")])
    _accepted(harness, "a", base, tip)
    original = intent._git_readonly
    enumeration = []

    def observe(workspace, *args):
        if args[0] in {"cherry", "rev-list"}:
            enumeration.append(args)
        return original(workspace, *args)

    monkeypatch.setattr(intent, "_git_readonly", observe)
    summary = _summary(harness)
    assert summary["integrated_into_target_branch"] is True
    assert summary["recommended_integration_commands"] == []
    assert enumeration == []


@pytest.mark.parametrize("target", ["missing-target", "main"])
def test_r28_unresolvable_target_falls_back_to_task_range(harness, tmp_path, target):
    repo, base = _repo(tmp_path)
    _branch_commit(repo, "dev", base, {"a.txt": "first\n"})
    tip = commit_files(repo, {"a.txt": "second\n"})
    git(repo, "checkout", "main")
    _register(harness, repo, [task("a")])
    _accepted(harness, "a", base, tip)
    project = harness.controller.project(SCOPE)
    project["target_branch"] = target
    if target == "main":
        # An unavailable workspace also makes the target unresolvable; do not
        # invent a fallback for an invalid repository. Exercise missing ref only.
        git(repo, "branch", "-m", "main", "landing")
    harness.controller.store.put(SCOPE, "project", SCOPE, project, project["revision"])
    summary = _summary(harness)
    assert summary["target_branch_head"] is None
    _apply_commands(repo, summary["recommended_integration_commands"])
    assert (repo / "a.txt").read_text() == "second\n"


@pytest.fixture
def posix_runner(monkeypatch):
    # Select the Darwin/POSIX branch without mutating sys.platform globally or
    # invoking Linux subreaper machinery in the pytest process.
    monkeypatch.setattr(runner, "sys", SimpleNamespace(platform="darwin"))


def _runner_folder(tmp_path, name="attempt", *, ending="success", grandchildren=False):
    folder = tmp_path / name
    folder.mkdir(mode=0o700)
    manifest = {"schema_version": 1, "outcome": "OUTPUT_READY", "outputs": []}
    script = (
        "import json, os, subprocess, sys, time\nfrom pathlib import Path\n"
        "out = Path(os.environ['COCO_RESULT_PATH'])\n"
    )
    if grandchildren:
        script += "subprocess.Popen([sys.executable, '-c', 'pass']).wait(timeout=3)\n"
    if ending == "cancel":
        script += "out.with_name('cancel').touch()\ntime.sleep(0.35)\n"
    elif ending == "timeout":
        script += "time.sleep(0.15)\n"
    script += f"out.write_text(json.dumps({manifest!r}))\n"
    runner.write_json(folder / "plan.json", dict(attempt_id=name, argv=[sys.executable, "-c", script],
                      cwd=str(tmp_path), wall_seconds=0 if ending == "timeout" else 5, log_limit=4096))
    return folder, manifest


def _eperm(monkeypatch):
    calls = []

    def denied(pid, sig):
        calls.append((pid, sig))
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(runner.os, "killpg", denied)
    return calls


@pytest.mark.parametrize("ending,failure", [("success", None), ("timeout", "EXECUTION_TIMEOUT"), ("cancel", "CANCELLED")])
def test_r29_killpg_eperm_preserves_result_and_exit_receipt(tmp_path, monkeypatch, posix_runner, ending, failure):
    folder, manifest = _runner_folder(tmp_path, ending=ending)
    calls = _eperm(monkeypatch)
    asyncio.run(asyncio.wait_for(runner.run(folder, launchd=False), timeout=8))
    receipt = json.loads((folder / "exit.json").read_text())
    assert receipt.get("failure_class") == failure
    assert receipt["exit_code"] == 0
    assert json.loads((folder / "result.json").read_text()) == manifest
    assert any(sig == (signal.SIGKILL if ending == "success" else signal.SIGTERM) for _, sig in calls)


def test_r29_macos_prepare_routes_wrapper_stderr_to_private_spool(tmp_path, monkeypatch):
    folder = tmp_path / "attempt"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(macos_runner, "_resource_coalition", lambda pid: 123)
    monkeypatch.setattr(macos_runner, "boot_session", lambda: "fixture-boot")
    macos_runner.prepare(folder, [sys.executable, "runner.py", str(folder)], runner.write_json,
                         controller_binding={"attempt_id": folder.name})
    plist = plistlib.loads((folder / "macos-job.plist").read_bytes())
    assert plist["StandardErrorPath"] == str(folder / "runner-stderr.log")
    assert folder.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("stage", ["drain_logs", "record_exit"])
def test_r29_unexpected_wrapper_error_writes_redacted_staged_fault(tmp_path, monkeypatch, posix_runner, stage):
    folder, _ = _runner_folder(tmp_path)
    monkeypatch.setenv("COCO_TOKEN", SECRET)
    original_write = runner.write_json

    async def broken_drain(*args, **kwargs):
        raise RuntimeError(f"drain exploded COCO_TOKEN={SECRET}")

    def broken_record(path, value, **kwargs):
        if path.name == "exit.json":
            raise RuntimeError(f"receipt exploded COCO_TOKEN={SECRET}")
        return original_write(path, value, **kwargs)

    monkeypatch.setattr(runner, "drain" if stage == "drain_logs" else "write_json",
                        broken_drain if stage == "drain_logs" else broken_record)
    try:
        asyncio.run(asyncio.wait_for(runner.run(folder, launchd=False), timeout=8))
    except RuntimeError:
        pass  # Re-raising is allowed, but losing the fault record is not.
    fault = json.loads((folder / "runner-fault.json").read_text())
    assert fault["attempt_id"] == folder.name
    assert fault["stage"] == stage
    assert fault["error_type"] == "RuntimeError"
    assert "exploded" in fault["error"]
    assert SECRET not in json.dumps(fault)
    assert "REDACTED" in fault["error"]


@pytest.fixture
def lost_project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    delivery = InProcessDelivery(home, tmp_path, _resources(tmp_path / "resources.json"))
    try:
        project = ExecutionProject(delivery, tmp_path)
        held = _reserve(project, retry_budget=3)
        started = project.write("subagent.start", **start_arguments(held))
        folder = home / "spool" / held["attempt_id"]
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ("receipt.json", macos_runner.INTENT, macos_runner.SCOPE):
            runner.write_json(folder / name, {"attempt_id": held["attempt_id"]})
        runner.write_json(folder / "result.json", {"schema_version": 1, "outcome": "OUTPUT_READY", "outputs": []})
        monkeypatch.setattr(daemon_module, "sys", SimpleNamespace(platform="darwin"))
        monkeypatch.setattr(macos_runner, "recovery_intent", lambda *args: ({"bound": True}, {}, {}))

        def empty_coalition(folder, exit_info, write_json, **kwargs):
            assert exit_info is None
            proof = {"attempt_id": held["attempt_id"], "terminal_confirmed": True,
                     "terminal_proof": "darwin_coalition_empty"}
            write_json(folder / macos_runner.MISSING_EXIT_PROOF, proof)
            return proof

        monkeypatch.setattr(macos_runner, "confirm_exit", empty_coalition)
        yield project, delivery.daemon, folder, started
    finally:
        delivery.close()


def _lost(lost_project):
    project, daemon, folder, started = lost_project
    attempt = project.read("subagent.status", attempt_id=started["attempt_id"])
    asyncio.run(daemon.reconcile_attempt("alpha", attempt))
    status = project.read("subagent.status", attempt_id=started["attempt_id"])
    assert status["state"] == "LOST", status
    assert status["terminal_confirmed"] is True
    assert status.get("error", "").strip(), status
    ref = status.get("diagnostic_ref")
    assert isinstance(ref, str) and len(ref) == 64, status
    diagnostic = project.read("object.get", object_ref=ref)["content"]
    assert diagnostic.strip()
    assert SECRET not in diagnostic
    assert SECRET not in json.dumps(status)
    return status, diagnostic


@pytest.mark.parametrize("source", ["fault", "stderr", "both"])
def test_r29_missing_receipt_lost_exposes_diagnostic_and_executable_retry(lost_project, source):
    project, _, folder, started = lost_project
    if source in {"fault", "both"}:
        runner.write_json(folder / "runner-fault.json", dict(attempt_id=started["attempt_id"],
                          stage="killpg_cleanup", error_type="PermissionError",
                          error=f"Operation not permitted COCO_TOKEN={SECRET}"))
    if source in {"stderr", "both"}:
        (folder / "runner-stderr.log").write_text(
            f"Traceback (most recent call last):\nkillpg_cleanup: PermissionError: COCO_TOKEN={SECRET}\n")
    status, diagnostic = _lost(lost_project)
    assert "killpg_cleanup" in status["error"]
    assert "PermissionError" in diagnostic
    assert "result" in diagnostic.lower(), "Diagnostic must record presence of result.json"
    brief = project.read("project.brief")
    actions = [a for a in brief["next_actions"] if a["code"] == "RETRY_BLOCKED_TASK"]
    assert len(actions) == 1
    assert "killpg_cleanup" in json.dumps(actions[0])
    assert SECRET not in json.dumps(brief)
    argv = shlex.split(actions[0]["command"])
    assert argv[:3] == ["deliveryctl", "task.retry", "--payload"]
    payload = json.loads(argv[3])
    assert payload["task_id"] == "work"
    reply = project.daemon.cli("task.retry", **payload)
    assert reply["result"], reply
    assert project.read("task.get", task_id="work")["state"] != "BLOCKED"


@pytest.mark.parametrize("name", ["runner-fault.json", "runner-stderr.log"])
def test_r29_missing_receipt_diagnostics_never_follow_symlinks(lost_project, tmp_path, monkeypatch, name):
    _, _, folder, _ = lost_project
    outside = tmp_path / "host-secret"
    marker = "HOST_FILE_MUST_NOT_BE_READ"
    outside.write_text(json.dumps({"stage": marker, "error": marker}))
    (folder / name).symlink_to(outside)
    # Observe the actual open boundary, rejecting reads without O_NOFOLLOW even
    # when the returned data would later be discarded or redacted.
    original_open = os.open
    observed = []

    def guarded_open(path, flags, *args, **kwargs):
        if not isinstance(path, int) and Path(path).name == name:
            observed.append(flags)
            assert flags & os.O_NOFOLLOW, "Spool diagnostic opens must refuse symlinks"
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded_open)
    status, diagnostic = _lost(lost_project)
    assert marker not in diagnostic
    assert marker not in status["error"]
    assert outside.read_text() == json.dumps({"stage": marker, "error": marker})
    # lstat rejection before open is also safe, hence no required open count.


def test_r29_twenty_real_child_grandchild_cycles_have_no_missing_receipts(tmp_path, monkeypatch, posix_runner):
    receipts = []
    real_killpg = os.killpg
    for iteration in range(20):
        folder, manifest = _runner_folder(tmp_path, f"attempt-{iteration:02d}", grandchildren=True)
        with monkeypatch.context() as patch:
            calls = _eperm(patch) if iteration % 2 else None
            if calls is None:
                patch.setattr(runner.os, "killpg", real_killpg)
            asyncio.run(asyncio.wait_for(runner.run(folder, launchd=False), timeout=8))
            receipt = json.loads((folder / "exit.json").read_text())
            assert receipt["exit_code"] == 0, (iteration, receipt)
            assert not receipt.get("failure_class"), (iteration, receipt)
            assert json.loads((folder / "result.json").read_text()) == manifest
            assert not (folder / "runner-fault.json").exists()
            if calls is not None:
                assert calls, "EPERM injection must reach real cleanup"
            receipts.append(receipt)
    assert len(receipts) == 20
    assert len(list(tmp_path.glob("attempt-*/exit.json"))) == 20


@pytest.mark.parametrize("ending,failure", [("timeout", "EXECUTION_TIMEOUT"), ("cancel", "CANCELLED")])
def test_r29_hardening_runaway_child_terminates_via_direct_signal_when_killpg_raises_eperm(
    tmp_path, monkeypatch, posix_runner, ending, failure
):
    folder = tmp_path / f"runaway-{ending}"
    folder.mkdir(mode=0o700)
    script = "import os, time\nfrom pathlib import Path\n"
    if ending == "cancel":
        script += "Path(os.environ['COCO_RESULT_PATH']).with_name('cancel').touch()\n"
    script += "time.sleep(60)\n"
    runner.write_json(
        folder / "plan.json",
        dict(
            attempt_id=folder.name,
            argv=[sys.executable, "-c", script],
            cwd=str(tmp_path),
            wall_seconds=0.1 if ending == "timeout" else 10,
            log_limit=4096,
        ),
    )
    calls = _eperm(monkeypatch)
    asyncio.run(asyncio.wait_for(runner.run(folder, launchd=False), timeout=8))
    receipt = json.loads((folder / "exit.json").read_text())
    assert receipt.get("failure_class") == failure, receipt
    assert receipt["exit_code"] == -signal.SIGKILL, receipt
    assert any(sig == signal.SIGKILL for _, sig in calls)


def test_r29_hardening_missing_receipt_scrubs_bare_secrets_rejects_hardlinks_and_tails_large_stderr(
    lost_project, tmp_path
):
    _, _, folder, _ = lost_project
    bare_ghp = "ghp_1234567890ABCDEF1234567890"
    bare_sk = "sk-proj-ABCDEF1234567890abcdef"
    # 1) Hard-linked runner-fault.json must be refused (`st_nlink != 1`).
    outside = tmp_path / "hardlink-secret.json"
    outside.write_text(json.dumps({"stage": "HARDLINK_SHOULD_NOT_BE_READ", "error": "secret"}))
    os.link(outside, folder / "runner-fault.json")
    # 2) > 64 KiB runner-stderr.log must drop the cut partial first line (so `password=SECRET`
    # straddling the 64 KiB boundary cannot leak SECRET), preserve complete tail lines, and scrub bare secrets.
    split_secret = "SPLIT_BOUNDARY_PASSWORD_VALUE_999"
    tail_line = f"FATAL_TAIL_MARKER bare={bare_ghp} key={bare_sk}\n"
    pad_after_split = 65536 - len(f"{split_secret}\n") - len(tail_line)
    suffix = f"{split_secret}\n" + ("B" * (pad_after_split - 1) + "\n") + tail_line
    assert len(suffix.encode("utf-8")) == 65536
    padding = ("A" * 4096) + "password="
    # Place `password=` strictly before the 64 KiB tail cut and `split_secret` at byte 0 of the tail.
    (folder / "runner-stderr.log").write_text(padding + suffix, encoding="utf-8")

    status, diagnostic = _lost(lost_project)
    assert "HARDLINK_SHOULD_NOT_BE_READ" not in diagnostic
    assert "HARDLINK_SHOULD_NOT_BE_READ" not in status["error"]
    assert split_secret not in diagnostic and split_secret not in status["error"]
    assert "FATAL_TAIL_MARKER" in diagnostic, diagnostic
    assert "FATAL_TAIL_MARKER" in status["error"], status
    assert bare_ghp not in diagnostic and bare_ghp not in status["error"]
    assert bare_sk not in diagnostic and bare_sk not in status["error"]
