"""Independent Test Oracle for CoCo M19.1 (Beta 16.1): COCO-BETA-R74.

Derived strictly from `docs/specs/spike/desktop-wakeup-stream-and-hci-craft.md`
(`COCO-BETA-R74`) and public wakeup adapter and daemon contracts.

Uses real cross-process `fcntl.flock(LOCK_EX)` locks, real local mock CLI
binaries, the real un-monkeypatched `2.5s` detach boundary, and a real
in-process `Daemon` backed by SQLite `Store`. No production source files or
existing test files are modified.

Covers every requirement in `COCO-BETA-R74`:
  (a) `delivery_mode="auto"` (explicit or omitted default) with `remote`
      (`unix://...` and `ws://...`) routes `queue_first` directly to synchronous
      `codex queue --remote ... --thread <id> --message=<msg> --resume` (never
      passing `-m`/`--model`/`model_reasoning_effort`/`--json`), returning
      `delivered=True, status="DELIVERED", delivery_mode="queue",
      strategy="queue_first"`.
  (b) `delivery_mode="auto"` without `remote` probes `_has_active_writer_lock`:
      routes `queue_first` when a real `flock(LOCK_EX)` is held on
      `$CODEX_HOME/thread-writer-locks/<session_id>.lock` (or default
      `~/.codex`), and does NOT route `queue_first` when the lock file exists
      unlocked, is missing, is a symlink, resides under a symlinked
      `thread-writer-locks` dir, uses traversal/NUL inputs, or is owned by a
      different UID.
  (c) `delivery_mode="auto"` with `remote` (or active writer lock) when
      priority `codex queue` fails falls back to `codex exec resume`, and if
      `exec resume` hits `ACTIVE_WRITER_CONFLICT`, falls back directly to
      `codex exec fork --skip-git-repo-check` (without `--remote`) WITHOUT
      calling `codex queue` a second time; pure headless `auto` (no `remote`,
      no lock) preserves 3-tier `exec resume -> queue -> fork`; `resume` mode
      always skips `codex queue`.
  (d) Synchronous `codex queue` (`detach=False`) taking `> 2.5s` (`2.85s`) is
      NOT killed at `2.5s` and returns `DELIVERED` for both `delivery_mode=
      "queue"` and `auto` (`queue_first`).
  (e) Post-detach late `ACTIVE_WRITER_CONFLICT` recovery after crossing the real
      `2.5s` detach boundary:
      - `delivery_mode="auto"` (no `remote`, no lock): dispatches `codex queue
        --resume` and invokes `on_update` with `delivered=True, status=
        "DELIVERED", delivery_mode="queue", fallback="queue",
        fallback_reason="ACTIVE_WRITER_CONFLICT", late_recovery=True` (and
        falls back to `exec fork` if `queue` fails);
      - `delivery_mode="resume"`: skips `codex queue`, runs `codex exec fork
        --skip-git-repo-check` without `--remote`, and reports `fallback="fork",
        late_recovery=True`;
      - `delivery_mode="auto"` with `remote` after priority `queue` already
        failed: skips a second `codex queue`, runs `exec fork`, and reports
        `fallback="fork", late_recovery=True`;
      - failed late recovery terminates cleanly without infinite recursion;
      - clean detached exit `0` finishes silently without invoking `on_update`.
  (f) Post-detach non-recoverable late failure after crossing the real `2.5s`
      detach boundary reports `delivered=False, status="FAILED", detached=True,
      pid=<pid>, exit_code=<nonzero>, reason=<classified>, late_failure=True`
      and leaks ZERO raw stderr, secrets, or `error_excerpt` (for both `codex`
      and `agy`, including outputs exceeding `_WAKEUP_OUTPUT_READ_CAP`).
  (g) End-to-end `controller/daemon.py` `_run_wave_job` integration: updates
      persisted `wave_job.wakeup_receipt` in SQLite (and `wave.status` +
      `_event_cond` notification) on late failure and late recovery, guards
      against overwriting when persisted `wakeup_receipt` no longer matches the
      detached `pid` or when `daemon.stopping` is True, and keeps
      `dispatch_wakeup` backward-compatible when `on_update` is omitted.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import contextlib
import inspect
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import pytest

import adapters.wakeup_harnesses as wakeup_harnesses
from controller.core import Caller
from controller.daemon import Daemon
from test_controller_contract import task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    _make_executable,
    _read_jsonl,
)
from test_m18_r64_r68_desktop_wakeup_stream_and_hci_craft_contract import _assert_queue_argv


# ---------------------------------------------------------------------------
# Independent M19.1 helpers (zero reliance on unpinned production internals)
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _hold_writer_lock(lock_path: Path):
    """Hold a real cross-process `fcntl.flock(LOCK_EX)` on `lock_path`."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import fcntl, sys\n"
                "f = open(sys.argv[1], 'a+b')\n"
                "fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                "print('LOCKED', flush=True)\n"
                "sys.stdin.read()\n"
            ),
            str(lock_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        ready = holder.stdout.readline().strip()
        err = holder.stderr.read() if ready != "LOCKED" and holder.stderr is not None else ""
        assert ready == "LOCKED", f"Failed to hold flock on {lock_path}: {err!r}"
        yield lock_path
    finally:
        if holder.stdin is not None:
            with contextlib.suppress(OSError):
                holder.stdin.close()
        try:
            holder.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait(timeout=3.0)
        for stream in (holder.stdout, holder.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()


def _kill_pid(pid: int | None) -> None:
    if isinstance(pid, int) and pid > 0:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)


def _assert_queue_argv_strict(
    argv: list[str],
    *,
    session_id: str,
    message: str,
    expected_remote: str | None,
) -> None:
    _assert_queue_argv(argv, session_id=session_id, message=message, expected_remote=expected_remote)
    assert "--json" not in argv, f"Forbidden --json flag in queue argv={argv!r}"


def _write_scenario_mock_codex(
    bin_path: Path,
    *,
    logs_dir: Path,
    gates_dir: Path,
    markers_dir: Path,
    scenarios: dict[str, dict],
) -> Path:
    """Create a multi-session mock `codex` binary keyed by `session_id`.

    Each scenario entry maps subcommands (`queue`, `resume`, `fork`) to a dict:
      - `gate`: optional gate filename under `gates_dir` to wait for before finishing
      - `sleep`: optional float seconds to sleep
      - `stderr`: optional stderr text to write before exiting
      - `exit`: integer exit code (default 0)
      - `marker`: optional filename under `markers_dir` written just before exit
    """
    logs_dir.mkdir(parents=True, exist_ok=True)
    gates_dir.mkdir(parents=True, exist_ok=True)
    markers_dir.mkdir(parents=True, exist_ok=True)
    return _make_executable(
        bin_path,
        f"""
import json, os, sys, time
from pathlib import Path

argv = sys.argv[1:]
cmd = 'other'
if argv[:1] == ['queue']:
    cmd = 'queue'
elif argv[:2] == ['exec', 'resume']:
    cmd = 'resume'
elif argv[:2] == ['exec', 'fork']:
    cmd = 'fork'

stdin_text = sys.stdin.read() if cmd in ('resume', 'fork') else ''

sid = None
if '--thread' in argv and argv.index('--thread') + 1 < len(argv):
    sid = argv[argv.index('--thread') + 1]
elif len(argv) >= 2 and argv[-1] == '-':
    sid = argv[-2]
else:
    for token in argv:
        if token.startswith('sess-'):
            sid = token
            break

log_file = Path({str(logs_dir)!r}) / f'{{sid or "unknown"}}.jsonl'
with log_file.open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'cmd': cmd, 'argv': argv, 'stdin': stdin_text, 'pid': os.getpid()}}) + '\\n')

scenarios = {json.dumps(scenarios)}
spec = scenarios.get(sid, {{}}).get(cmd, {{'exit': 98, 'stderr': f'unexpected {{cmd}} for {{sid}}\\n'}})

gate_name = spec.get('gate')
if gate_name:
    gate = Path({str(gates_dir)!r}) / gate_name
    deadline = time.monotonic() + 15.0
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.02)

sleep_sec = spec.get('sleep')
if sleep_sec:
    time.sleep(float(sleep_sec))

stderr_text = spec.get('stderr')
if stderr_text:
    sys.stderr.write(stderr_text)
    sys.stderr.flush()

marker_name = spec.get('marker')
if marker_name:
    (Path({str(markers_dir)!r}) / marker_name).write_text(str(os.getpid()), encoding='utf-8')

raise SystemExit(int(spec.get('exit', 0)))
""",
    )


def _setup_daemon_project(daemon: Daemon, repo: Path, scope: str) -> Caller:
    """Register a local project in EXECUTING state with zero immediately-ready tasks.

    With a single `develop/change` task and no pinned Test Oracle, `wave.start(...,
    auto_verify=False)` schedules a real `_run_wave_job` that transitions straight
    to `COMPLETED` and invokes `dispatch_wakeup` with `Daemon`'s `on_update` hook.
    """
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "--initial-branch=main")
    commit_files(repo, {"README.md": "coco m19.1 r74 fixture\n"})

    operator = Caller("operator", "operator")
    leader = Caller(f"leader-{scope}", "leader", scope)
    daemon.core.execute(
        "project.register",
        {
            "scope_id": scope,
            "request_id": f"reg-{scope}",
            "expected_absent": True,
            "repository_id": f"local-{scope}",
            "name": f"M19.1 {scope}",
            "target_branch": "main",
            "workspace": str(repo),
            "policy": {},
        },
        operator,
    )
    daemon.core.execute(
        "baseline.confirm",
        {
            "scope_id": scope,
            "request_id": f"base-{scope}",
            "expected_revision": 0,
            "baseline": {"requirements": ["Verify late wakeup receipt updates"]},
            "raw_message": "Confirm M19.1 daemon wakeup baseline.",
            "actor_id": "owner",
        },
        operator,
    )
    baseline_ref = daemon.core.execute("project.status", {"scope_id": scope}, leader)["project"]["baseline_ref"]
    daemon.core.execute(
        "plan.commit",
        {
            "scope_id": scope,
            "request_id": f"plan-{scope}",
            "expected_revision": 0,
            "baseline_ref": baseline_ref,
            "tasks": [
                task("dev-a", owned_paths=["src"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        },
        leader,
    )
    daemon.core.execute(
        "run.start",
        {"scope_id": scope, "request_id": f"run-{scope}", "expected_revision": 0},
        leader,
    )
    return leader


# =============================================================================
# (a) `delivery_mode="auto"` with `remote` (`unix://` and `ws://`) -> `queue_first`
# =============================================================================


def test_r74_auto_with_remote_routes_queue_first_for_unix_and_ws(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    empty_codex_home = tmp_path.resolve() / "empty-codex-home"
    empty_codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(empty_codex_home))

    mock_bin = tmp_path / "queue-first-bin"
    call_log = tmp_path / "queue-first.jsonl"
    _make_executable(
        mock_bin / "codex",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
with Path({str(call_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv}}) + '\\n')
if argv[:1] == ['queue']:
    print('QUEUE_FIRST_OK')
    raise SystemExit(0)
sys.stderr.write(f'UNEXPECTED_NON_QUEUE_CALL: {{argv!r}}\\n')
raise SystemExit(99)
""",
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{orig_path}")

    payload = {"wave_job_id": "wj-r74-a", "status": "COMPLETED"}
    cases = [
        (
            "sess-r74-unix",
            {
                "harness": "codex",
                "session_id": "sess-r74-unix",
                "delivery_mode": "auto",
                "remote": "unix:///tmp/coco-r74-control.sock",
                "model": "gpt-6.2-sol",
                "reasoning_effort": "ultra",
                "json": True,
            },
            "Wave finished via unix socket remote.",
        ),
        (
            "sess-r74-ws-default",
            {
                "harness": "codex",
                "session_id": "sess-r74-ws-default",
                # Omitted delivery_mode defaults to "auto".
                "remote": "ws://127.0.0.1:9274",
                "model": "gpt-6-astra",
                "reasoning_effort": "high",
                "json": True,
            },
            "Wave finished via loopback ws remote.",
        ),
        (
            "sess-r74-ws-localhost",
            {
                "harness": "codex",
                "session_id": "sess-r74-ws-localhost",
                "delivery_mode": "auto",
                "remote": "ws://localhost:9275",
            },
            "Wave finished via localhost ws remote.",
        ),
    ]

    for sid, callback, message in cases:
        receipt = wakeup_harnesses.dispatch_wakeup(callback, message, payload=payload)
        assert receipt["harness"] == "codex", (sid, receipt)
        assert receipt["delivered"] is True, (sid, receipt)
        assert receipt["status"] == "DELIVERED", (sid, receipt)
        assert receipt.get("delivery_mode") == "queue", (sid, receipt)
        assert receipt.get("strategy") == "queue_first", (sid, receipt)
        assert not receipt.get("detached"), (sid, receipt)
        assert "fallback" not in receipt, (sid, receipt)

    calls = _read_jsonl(call_log)
    assert len(calls) == len(cases), f"Expected exactly 1 queue call per invocation, got {calls!r}"
    for call, (sid, callback, message) in zip(calls, cases, strict=True):
        _assert_queue_argv_strict(
            call["argv"],
            session_id=sid,
            message=message,
            expected_remote=callback["remote"],
        )


# =============================================================================
# (b) `delivery_mode="auto"` without `remote` + `_has_active_writer_lock`
# =============================================================================


def test_r74_auto_without_remote_active_writer_lock_probe_and_security(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    base_dir = tmp_path.resolve()
    codex_home = base_dir / "codex-home"
    locks_dir = codex_home / "thread-writer-locks"
    locks_dir.mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    probe = getattr(wakeup_harnesses, "_has_active_writer_lock", None)
    assert callable(probe), "adapters.wakeup_harnesses must expose _has_active_writer_lock(session_id)"

    sess_locked = "sess-r74-locked"
    sess_unlocked = "sess-r74-unlocked"
    sess_missing = "sess-r74-missing"
    sess_symlink_file = "sess-r74-symfile"
    sess_symlink_dir = "sess-r74-symdir"

    # 1) Direct `_has_active_writer_lock` behavior & security invariants.
    assert probe(sess_missing) is False

    unlocked_file = locks_dir / f"{sess_unlocked}.lock"
    unlocked_file.write_text("", encoding="utf-8")
    assert probe(sess_unlocked) is False

    locked_file = locks_dir / f"{sess_locked}.lock"
    with _hold_writer_lock(locked_file):
        assert probe(sess_locked) is True

        # Non-current UID ownership must be rejected safely.
        real_uid = os.getuid()
        with monkeypatch.context() as mp:
            mp.setattr(os, "getuid", lambda: real_uid + 99999)
            mp.setattr(os, "geteuid", lambda: real_uid + 99999)
            assert probe(sess_locked) is False

        # Traversal CODEX_HOME must be rejected even when target is locked.
        with monkeypatch.context() as mp:
            mp.setenv("CODEX_HOME", f"{codex_home}/../{codex_home.name}")
            assert probe(sess_locked) is False

        # Invalid/traversal/NUL session IDs must return False safely.
        for bad_sid in ("", "../escape", "a/b", f"{sess_locked}\x00extra", ".."):
            assert probe(bad_sid) is False, bad_sid

        # Symlinked lock file pointing to an actively locked file must return False.
        symlink_lock = locks_dir / f"{sess_symlink_file}.lock"
        symlink_lock.symlink_to(locked_file)
        assert probe(sess_symlink_file) is False

        # Symlinked `thread-writer-locks` directory pointing to an actively locked dir must return False.
        sym_dir_home = base_dir / "sym-dir-codex-home"
        sym_dir_home.mkdir()
        (sym_dir_home / "thread-writer-locks").symlink_to(locks_dir)
        with monkeypatch.context() as mp:
            mp.setenv("CODEX_HOME", str(sym_dir_home))
            assert probe(sess_locked) is False

    # After lock release, the file still exists on disk without an active flock -> False.
    assert locked_file.is_file()
    assert probe(sess_locked) is False

    # 2) End-to-end `dispatch_wakeup` routing WITHOUT `remote`.
    mock_bin = tmp_path / "lock-routing-bin"
    call_log = tmp_path / "lock-routing.jsonl"
    _make_executable(
        mock_bin / "codex",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
stdin_text = sys.stdin.read() if argv[:2] == ['exec', 'resume'] else ''
with Path({str(call_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv, 'stdin': stdin_text}}) + '\\n')
raise SystemExit(0)
""",
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{orig_path}")
    payload = {"wave_job_id": "wj-r74-b", "status": "COMPLETED"}
    message = "Resume wave after active writer lock probe."

    # 2a) Active flock(LOCK_EX) without `remote` -> routes `queue_first`.
    with _hold_writer_lock(locked_file):
        r_locked = wakeup_harnesses.dispatch_wakeup(
            {
                "harness": "codex",
                "session_id": sess_locked,
                "delivery_mode": "auto",
                "model": "gpt-6.2-sol",
                "reasoning_effort": "ultra",
            },
            message,
            payload=payload,
        )
        assert r_locked["harness"] == "codex", r_locked
        assert r_locked["delivered"] is True and r_locked["status"] == "DELIVERED", r_locked
        assert r_locked.get("delivery_mode") == "queue", r_locked
        assert r_locked.get("strategy") == "queue_first", r_locked
        assert not r_locked.get("detached"), r_locked

        # 2b) Symlinked lock file pointing to actively locked file -> does NOT route `queue_first` (routes `exec resume`).
        r_sym_file = wakeup_harnesses.dispatch_wakeup(
            {"harness": "codex", "session_id": sess_symlink_file, "delivery_mode": "auto"},
            message,
            payload=payload,
        )
        assert r_sym_file["delivered"] is True and r_sym_file["status"] == "DELIVERED", r_sym_file
        assert r_sym_file.get("strategy") != "queue_first", r_sym_file
        assert r_sym_file.get("delivery_mode") != "queue", r_sym_file

        # 2c) Symlinked `thread-writer-locks` directory -> does NOT route `queue_first` (routes `exec resume`).
        with monkeypatch.context() as mp:
            mp.setenv("CODEX_HOME", str(sym_dir_home))
            r_sym_dir = wakeup_harnesses.dispatch_wakeup(
                {"harness": "codex", "session_id": sess_locked, "delivery_mode": "auto"},
                message,
                payload=payload,
            )
            assert r_sym_dir["delivered"] is True and r_sym_dir["status"] == "DELIVERED", r_sym_dir
            assert r_sym_dir.get("strategy") != "queue_first", r_sym_dir

    # 2d) Lock file exists WITHOUT an active flock -> routes `exec resume` first.
    r_unlocked = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": sess_unlocked, "delivery_mode": "auto"},
        message,
        payload=payload,
    )
    assert r_unlocked["delivered"] is True and r_unlocked["status"] == "DELIVERED", r_unlocked
    assert r_unlocked.get("strategy") != "queue_first", r_unlocked
    assert r_unlocked.get("delivery_mode") != "queue", r_unlocked

    # 2e) Default `~/.codex` when `CODEX_HOME` is unset -> routes `queue_first`.
    default_home = base_dir / "fake-user-home"
    default_lock = default_home / ".codex" / "thread-writer-locks" / f"{sess_symlink_dir}.lock"
    with _hold_writer_lock(default_lock):
        with monkeypatch.context() as mp:
            mp.delenv("CODEX_HOME", raising=False)
            mp.setenv("HOME", str(default_home))
            assert probe(sess_symlink_dir) is True
            r_default_home = wakeup_harnesses.dispatch_wakeup(
                {"harness": "codex", "session_id": sess_symlink_dir},
                message,
                payload=payload,
            )
            assert r_default_home["delivered"] is True and r_default_home["status"] == "DELIVERED", r_default_home
            assert r_default_home.get("delivery_mode") == "queue", r_default_home
            assert r_default_home.get("strategy") == "queue_first", r_default_home

    calls = _read_jsonl(call_log)
    assert len(calls) == 5, calls
    _assert_queue_argv_strict(calls[0]["argv"], session_id=sess_locked, message=message, expected_remote=None)
    assert calls[1]["argv"][:2] == ["exec", "resume"], calls[1]
    assert calls[2]["argv"][:2] == ["exec", "resume"], calls[2]
    assert calls[3]["argv"][:2] == ["exec", "resume"], calls[3]
    _assert_queue_argv_strict(calls[4]["argv"], session_id=sess_symlink_dir, message=message, expected_remote=None)


# =============================================================================
# (c) Priority `codex queue` failure fallback (no duplicate queue) & mode bounds
# =============================================================================


def test_r74_queue_first_fallback_chain_headless_auto_and_resume_mode(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    codex_home = tmp_path.resolve() / "codex-home"
    (codex_home / "thread-writer-locks").mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))

    sleep_delays: list[float] = []
    real_time = wakeup_harnesses.time

    class _WakeupTimeProxy:
        def __getattr__(self, name):
            return getattr(real_time, name)

        def sleep(self, sec):
            sleep_delays.append(sec)

    monkeypatch.setattr(wakeup_harnesses, "time", _WakeupTimeProxy())

    logs_dir = tmp_path / "logs"
    gates_dir = tmp_path / "gates"
    markers_dir = tmp_path / "markers"
    remote_addr = "ws://127.0.0.1:9276"
    message = "Wave verification completed; resume leader."
    payload = {"wave_job_id": "wj-r74-c", "status": "COMPLETED"}

    s_qfail_resume_ok = "sess-c-qfail-resume-ok"
    s_qfail_fork = "sess-c-qfail-fork"
    s_lock_qfail_fork = "sess-c-lock-qfail-fork"
    s_headless_queue = "sess-c-headless-queue"
    s_headless_fork = "sess-c-headless-fork"
    s_resume_mode = "sess-c-resume-mode"

    mock_bin = tmp_path / "fallback-bin"
    _write_scenario_mock_codex(
        mock_bin / "codex",
        logs_dir=logs_dir,
        gates_dir=gates_dir,
        markers_dir=markers_dir,
        scenarios={
            s_qfail_resume_ok: {
                "queue": {"exit": 2, "stderr": "queue channel down SECRET_C1\n"},
                "resume": {"exit": 0},
            },
            s_qfail_fork: {
                "queue": {"exit": 2, "stderr": "queue channel down SECRET_C2\n"},
                "resume": {"exit": 1, "stderr": f"Error: thread {s_qfail_fork} already has an active writer\n"},
                "fork": {"exit": 0},
            },
            s_lock_qfail_fork: {
                "queue": {"exit": 2, "stderr": "queue unavailable\n"},
                "resume": {"exit": 1, "stderr": f"Error: thread {s_lock_qfail_fork} already has an active writer\n"},
                "fork": {"exit": 0},
            },
            s_headless_queue: {
                "resume": {"exit": 1, "stderr": f"Error: thread {s_headless_queue} already has an active writer\n"},
                "queue": {"exit": 0},
            },
            s_headless_fork: {
                "resume": {"exit": 1, "stderr": f"Error: thread {s_headless_fork} already has an active writer\n"},
                "queue": {"exit": 2, "stderr": "queue failed\n"},
                "fork": {"exit": 0},
            },
            s_resume_mode: {
                "resume": {"exit": 1, "stderr": f"Error: thread {s_resume_mode} already has an active writer\n"},
                "queue": {"exit": 99, "stderr": "MUST_NOT_CALL_QUEUE\n"},
                "fork": {"exit": 0},
            },
        },
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{orig_path}")

    # 1) `auto` + `remote`: priority `queue` fails -> falls back to `exec resume` (succeeds).
    r1 = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": s_qfail_resume_ok,
            "delivery_mode": "auto",
            "remote": remote_addr,
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
            "json": True,
        },
        message,
        payload=payload,
    )
    assert r1["delivered"] is True and r1["status"] == "DELIVERED", r1
    assert r1.get("strategy") != "queue_first" and r1.get("delivery_mode") != "queue", r1
    assert "SECRET_C1" not in json.dumps(r1)
    c1 = _read_jsonl(logs_dir / f"{s_qfail_resume_ok}.jsonl")
    assert [c["cmd"] for c in c1] == ["queue", "resume"], c1
    _assert_queue_argv_strict(c1[0]["argv"], session_id=s_qfail_resume_ok, message=message, expected_remote=remote_addr)
    assert "--remote" in c1[1]["argv"] and c1[1]["argv"][c1[1]["argv"].index("--remote") + 1] == remote_addr
    assert "-m" in c1[1]["argv"] and c1[1]["argv"][c1[1]["argv"].index("-m") + 1] == "gpt-6.2-sol"
    assert 'model_reasoning_effort="ultra"' in c1[1]["argv"]
    assert "--json" in c1[1]["argv"]
    assert c1[1]["stdin"] == message

    # 2) `auto` + `remote`: priority `queue` fails -> `exec resume` hits ACTIVE_WRITER_CONFLICT
    #    (1 short retry) -> falls back DIRECTLY to `exec fork --skip-git-repo-check` (no `--remote`)
    #    WITHOUT calling `codex queue` a second time.
    sleep_delays.clear()
    r2 = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": s_qfail_fork,
            "delivery_mode": "auto",
            "remote": remote_addr,
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
            "json": True,
        },
        message,
        payload=payload,
    )
    assert r2["delivered"] is True and r2["status"] == "DELIVERED", r2
    assert r2.get("fallback") == "fork", r2
    assert r2.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", r2
    assert "SECRET_C2" not in json.dumps(r2)
    c2 = _read_jsonl(logs_dir / f"{s_qfail_fork}.jsonl")
    assert [c["cmd"] for c in c2] == ["queue", "resume", "resume", "fork"], (
        f"Expected [queue, resume, resume, fork] with NO duplicate queue call, got {c2!r}"
    )
    assert len(sleep_delays) == 1, sleep_delays
    fork_argv = c2[3]["argv"]
    assert fork_argv[:3] == ["exec", "fork", "--skip-git-repo-check"], fork_argv
    assert "--remote" not in fork_argv, fork_argv
    assert "-m" in fork_argv and fork_argv[fork_argv.index("-m") + 1] == "gpt-6.2-sol", fork_argv
    assert 'model_reasoning_effort="ultra"' in fork_argv, fork_argv
    assert "--json" in fork_argv, fork_argv
    assert c2[3]["stdin"] == message

    # 3) `auto` WITHOUT `remote` WITH real `flock(LOCK_EX)`: priority `queue` fails ->
    #    `exec resume` hits ACTIVE_WRITER_CONFLICT -> `exec fork` directly WITHOUT 2nd `queue`.
    sleep_delays.clear()
    with _hold_writer_lock(codex_home / "thread-writer-locks" / f"{s_lock_qfail_fork}.lock"):
        r3 = wakeup_harnesses.dispatch_wakeup(
            {"harness": "codex", "session_id": s_lock_qfail_fork, "delivery_mode": "auto"},
            message,
            payload=payload,
        )
    assert r3["delivered"] is True and r3["status"] == "DELIVERED", r3
    assert r3.get("fallback") == "fork" and r3.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", r3
    c3 = _read_jsonl(logs_dir / f"{s_lock_qfail_fork}.jsonl")
    assert [c["cmd"] for c in c3] == ["queue", "resume", "resume", "fork"], c3

    # 4) Headless `auto` (no `remote`, no writer lock) preserves 3-tier `resume -> queue -> fork`.
    sleep_delays.clear()
    r4 = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": s_headless_queue, "delivery_mode": "auto"},
        message,
        payload=payload,
    )
    assert r4["delivered"] is True and r4["status"] == "DELIVERED", r4
    assert r4.get("delivery_mode") == "queue", r4
    assert r4.get("fallback") == "queue" and r4.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", r4
    c4 = _read_jsonl(logs_dir / f"{s_headless_queue}.jsonl")
    assert [c["cmd"] for c in c4] == ["resume", "resume", "queue"], c4
    _assert_queue_argv_strict(c4[2]["argv"], session_id=s_headless_queue, message=message, expected_remote=None)

    sleep_delays.clear()
    r5 = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": s_headless_fork, "delivery_mode": "auto"},
        message,
        payload=payload,
    )
    assert r5["delivered"] is True and r5["status"] == "DELIVERED", r5
    assert r5.get("fallback") == "fork" and r5.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", r5
    c5 = _read_jsonl(logs_dir / f"{s_headless_fork}.jsonl")
    assert [c["cmd"] for c in c5] == ["resume", "resume", "queue", "fork"], c5

    # 5) `delivery_mode="resume"` ALWAYS skips `codex queue`, even with BOTH `remote` and active lock.
    sleep_delays.clear()
    with _hold_writer_lock(codex_home / "thread-writer-locks" / f"{s_resume_mode}.lock"):
        r6 = wakeup_harnesses.dispatch_wakeup(
            {
                "harness": "codex",
                "session_id": s_resume_mode,
                "delivery_mode": "resume",
                "remote": remote_addr,
                "model": "gpt-6.2-sol",
            },
            message,
            payload=payload,
        )
    assert r6["delivered"] is True and r6["status"] == "DELIVERED", r6
    assert r6.get("fallback") == "fork" and r6.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", r6
    c6 = _read_jsonl(logs_dir / f"{s_resume_mode}.jsonl")
    assert [c["cmd"] for c in c6] == ["resume", "resume", "fork"], c6
    assert "--remote" not in c6[2]["argv"], c6[2]["argv"]


# =============================================================================
# (d) Synchronous `codex queue` (`detach=False`) > 2.5s is NOT killed
# =============================================================================


def test_r74_sync_queue_exceeding_2_5s_detach_window_succeeds_not_killed(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    empty_codex_home = tmp_path.resolve() / "empty-codex-home"
    empty_codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(empty_codex_home))

    logs_dir = tmp_path / "logs"
    gates_dir = tmp_path / "gates"
    markers_dir = tmp_path / "markers"
    s_explicit_queue = "sess-d-explicit-queue"
    s_auto_queue_first = "sess-d-auto-queue-first"

    mock_bin = tmp_path / "slow-queue-bin"
    _write_scenario_mock_codex(
        mock_bin / "codex",
        logs_dir=logs_dir,
        gates_dir=gates_dir,
        markers_dir=markers_dir,
        scenarios={
            s_explicit_queue: {
                "queue": {"sleep": 2.85, "marker": "done-explicit.txt", "exit": 0},
            },
            s_auto_queue_first: {
                "queue": {"sleep": 2.85, "marker": "done-auto.txt", "exit": 0},
            },
        },
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{orig_path}")

    payload = {"wave_job_id": "wj-r74-d", "status": "COMPLETED"}

    def _run_case(callback: dict, msg: str) -> tuple[float, dict]:
        t0 = time.monotonic()
        receipt = wakeup_harnesses.dispatch_wakeup(callback, msg, payload=payload)
        return time.monotonic() - t0, receipt

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_explicit = pool.submit(
            _run_case,
            {
                "harness": "codex",
                "session_id": s_explicit_queue,
                "delivery_mode": "queue",
                "remote": "ws://127.0.0.1:9281",
            },
            "Slow explicit queue delivery.",
        )
        f_auto = pool.submit(
            _run_case,
            {
                "harness": "codex",
                "session_id": s_auto_queue_first,
                "delivery_mode": "auto",
                "remote": "unix:///tmp/coco-r74-slow.sock",
            },
            "Slow auto queue-first delivery.",
        )
        elapsed_explicit, r_explicit = f_explicit.result(timeout=12.0)
        elapsed_auto, r_auto = f_auto.result(timeout=12.0)

    assert elapsed_explicit >= 2.7, f"Explicit queue returned too early ({elapsed_explicit:.2f}s): {r_explicit}"
    assert (markers_dir / "done-explicit.txt").is_file(), "Explicit queue child was killed before completing"
    assert r_explicit["harness"] == "codex", r_explicit
    assert r_explicit["delivered"] is True and r_explicit["status"] == "DELIVERED", r_explicit
    assert r_explicit.get("delivery_mode") == "queue", r_explicit
    assert not r_explicit.get("detached"), r_explicit

    assert elapsed_auto >= 2.7, f"Auto queue-first returned too early ({elapsed_auto:.2f}s): {r_auto}"
    assert (markers_dir / "done-auto.txt").is_file(), "Auto queue-first child was killed before completing"
    assert r_auto["harness"] == "codex", r_auto
    assert r_auto["delivered"] is True and r_auto["status"] == "DELIVERED", r_auto
    assert r_auto.get("delivery_mode") == "queue", r_auto
    assert r_auto.get("strategy") == "queue_first", r_auto
    assert not r_auto.get("detached"), r_auto


# =============================================================================
# (e) Post-detach late `ACTIVE_WRITER_CONFLICT` recovery & monitor bounds
# =============================================================================


def test_r74_post_detach_late_active_writer_recovery_and_monitor_bounds(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    empty_codex_home = tmp_path.resolve() / "empty-codex-home"
    empty_codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(empty_codex_home))

    logs_dir = tmp_path / "logs"
    gates_dir = tmp_path / "gates"
    markers_dir = tmp_path / "markers"

    s_auto_q = "sess-e1-auto-queue"
    s_auto_qf = "sess-e2-auto-qfail-fork"
    s_resume_f = "sess-e3-resume-fork"
    s_remote_qf = "sess-e4-remote-qfail-late"
    s_no_rec = "sess-e5-no-recurse"
    s_clean = "sess-e6-clean-exit"

    mock_bin = tmp_path / "late-recovery-bin"
    _write_scenario_mock_codex(
        mock_bin / "codex",
        logs_dir=logs_dir,
        gates_dir=gates_dir,
        markers_dir=markers_dir,
        scenarios={
            s_auto_q: {
                "resume": {
                    "gate": f"{s_auto_q}.go",
                    "stderr": f"Error: thread {s_auto_q} already has an active writer (SECRET_E1_TOKEN)\n",
                    "exit": 1,
                },
                "queue": {"exit": 0},
            },
            s_auto_qf: {
                "resume": {
                    "gate": f"{s_auto_qf}.go",
                    "stderr": f"Error: thread {s_auto_qf} already has an active writer (SECRET_E2_RESUME)\n",
                    "exit": 1,
                },
                "queue": {"exit": 2, "stderr": "queue channel failed SECRET_E2_QUEUE\n"},
                "fork": {"exit": 0},
            },
            s_resume_f: {
                "resume": {
                    "gate": f"{s_resume_f}.go",
                    "stderr": f"Error: thread {s_resume_f} already has an active writer (SECRET_E3_RESUME)\n",
                    "exit": 1,
                },
                "queue": {"exit": 99, "stderr": "RESUME_MODE_MUST_SKIP_QUEUE\n"},
                "fork": {"exit": 0},
            },
            s_remote_qf: {
                "queue": {"exit": 2, "stderr": "priority queue failed SECRET_E4_QUEUE\n"},
                "resume": {
                    "gate": f"{s_remote_qf}.go",
                    "stderr": f"Error: thread {s_remote_qf} already has an active writer (SECRET_E4_RESUME)\n",
                    "exit": 1,
                },
                "fork": {"exit": 0},
            },
            s_no_rec: {
                "resume": {
                    "gate": f"{s_no_rec}.go",
                    "stderr": f"Error: thread {s_no_rec} already has an active writer (SECRET_E5_RESUME)\n",
                    "exit": 1,
                },
                "fork": {
                    "stderr": f"Error: thread {s_no_rec} already has an active writer (SECRET_E5_FORK)\n",
                    "exit": 1,
                },
            },
            s_clean: {
                "resume": {
                    "gate": f"{s_clean}.go",
                    "marker": f"{s_clean}.done",
                    "exit": 0,
                },
            },
        },
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{orig_path}")

    payload = {"wave_job_id": "wj-r74-e", "status": "COMPLETED"}
    message = "Wave finished; deliver post-detach notification."

    configs = {
        s_auto_q: {
            "harness": "codex",
            "session_id": s_auto_q,
            "delivery_mode": "auto",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "high",
        },
        s_auto_qf: {
            "harness": "codex",
            "session_id": s_auto_qf,
            "delivery_mode": "auto",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
        },
        s_resume_f: {
            "harness": "codex",
            "session_id": s_resume_f,
            "delivery_mode": "resume",
            "remote": "ws://127.0.0.1:9283",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "high",
        },
        s_remote_qf: {
            "harness": "codex",
            "session_id": s_remote_qf,
            "delivery_mode": "auto",
            "remote": "unix:///tmp/coco-r74-e4.sock",
            "model": "gpt-6.2-sol",
        },
        s_no_rec: {
            "harness": "codex",
            "session_id": s_no_rec,
            "delivery_mode": "resume",
        },
        s_clean: {
            "harness": "codex",
            "session_id": s_clean,
            "delivery_mode": "auto",
        },
    }

    updates: dict[str, list[dict]] = {sid: [] for sid in configs}
    events: dict[str, threading.Event] = {sid: threading.Event() for sid in configs}
    initial_receipts: dict[str, dict] = {}
    elapsed_by_sid: dict[str, float] = {}

    def _make_callback(sid: str):
        def _on_update(receipt: dict) -> None:
            updates[sid].append(receipt)
            events[sid].set()

        return _on_update

    def _dispatch_one(sid: str) -> tuple[str, float, dict]:
        t0 = time.monotonic()
        rec = wakeup_harnesses.dispatch_wakeup(
            configs[sid],
            message,
            payload=payload,
            on_update=_make_callback(sid),
        )
        return sid, time.monotonic() - t0, rec

    try:
        # Step 1: All 6 gated `exec resume` subprocesses cross the REAL 2.5s detach boundary in parallel.
        with ThreadPoolExecutor(max_workers=len(configs)) as pool:
            futs = [pool.submit(_dispatch_one, sid) for sid in configs]
            for fut in futs:
                sid, dt, rec = fut.result(timeout=10.0)
                elapsed_by_sid[sid] = dt
                initial_receipts[sid] = rec

        for sid, rec in initial_receipts.items():
            assert elapsed_by_sid[sid] >= 2.3, f"{sid} did not cross real 2.5s detach window ({elapsed_by_sid[sid]:.2f}s)"
            assert rec["harness"] == "codex", (sid, rec)
            assert rec["delivered"] is True and rec["status"] == "DELIVERED", (sid, rec)
            assert rec.get("detached") is True and isinstance(rec.get("pid"), int), (sid, rec)
            assert updates[sid] == [], f"{sid} fired on_update prematurely before child exited: {updates[sid]}"

        # Step 2: Release all gates strictly AFTER `dispatch_wakeup` returned (verifying ExitStack handoff).
        for sid in configs:
            (gates_dir / f"{sid}.go").write_text("go\n", encoding="utf-8")

        # Wait for the 5 scenarios expected to trigger `on_update`.
        for sid in (s_auto_q, s_auto_qf, s_resume_f, s_remote_qf, s_no_rec):
            assert events[sid].wait(timeout=6.0), f"Timed out waiting for on_update on {sid}"

        # Wait for the clean exit scenario to finish and verify silent completion.
        clean_done = markers_dir / f"{s_clean}.done"
        deadline = time.monotonic() + 5.0
        while not clean_done.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        assert clean_done.is_file(), "Clean detached child did not finish"
        time.sleep(0.35)
        assert updates[s_clean] == [], f"Clean exit 0 must not invoke on_update, got {updates[s_clean]!r}"

        # (e1) `auto` (no remote, no lock) -> late recovery via `codex queue --resume`.
        assert len(updates[s_auto_q]) == 1, updates[s_auto_q]
        u1 = updates[s_auto_q][0]
        assert u1["harness"] == "codex", u1
        assert u1["delivered"] is True and u1["status"] == "DELIVERED", u1
        assert u1.get("delivery_mode") == "queue", u1
        assert u1.get("fallback") == "queue", u1
        assert u1.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", u1
        assert u1.get("late_recovery") is True, u1
        assert "error_excerpt" not in u1 and "SECRET_E1_TOKEN" not in json.dumps(u1), u1
        l1 = _read_jsonl(logs_dir / f"{s_auto_q}.jsonl")
        assert [c["cmd"] for c in l1] == ["resume", "queue"], l1
        _assert_queue_argv_strict(l1[1]["argv"], session_id=s_auto_q, message=message, expected_remote=None)

        # (e2) `auto` -> late `queue` fails -> falls back to `exec fork --skip-git-repo-check`.
        assert len(updates[s_auto_qf]) == 1, updates[s_auto_qf]
        u2 = updates[s_auto_qf][0]
        assert u2["harness"] == "codex", u2
        assert u2["delivered"] is True and u2["status"] == "DELIVERED", u2
        assert u2.get("fallback") == "fork", u2
        assert u2.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", u2
        assert u2.get("late_recovery") is True, u2
        assert "error_excerpt" not in u2 and "SECRET_E2" not in json.dumps(u2), u2
        l2 = _read_jsonl(logs_dir / f"{s_auto_qf}.jsonl")
        assert [c["cmd"] for c in l2] == ["resume", "queue", "fork"], l2
        assert l2[2]["argv"][:3] == ["exec", "fork", "--skip-git-repo-check"], l2[2]["argv"]
        assert "--remote" not in l2[2]["argv"], l2[2]["argv"]
        assert "-m" in l2[2]["argv"] and l2[2]["argv"][l2[2]["argv"].index("-m") + 1] == "gpt-6.2-sol"
        assert 'model_reasoning_effort="ultra"' in l2[2]["argv"]
        assert l2[2]["stdin"] == message

        # (e3) `delivery_mode="resume"` -> skips `codex queue`, runs `exec fork --skip-git-repo-check`.
        assert len(updates[s_resume_f]) == 1, updates[s_resume_f]
        u3 = updates[s_resume_f][0]
        assert u3["harness"] == "codex", u3
        assert u3["delivered"] is True and u3["status"] == "DELIVERED", u3
        assert u3.get("fallback") == "fork", u3
        assert u3.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", u3
        assert u3.get("late_recovery") is True, u3
        assert "error_excerpt" not in u3 and "SECRET_E3" not in json.dumps(u3), u3
        l3 = _read_jsonl(logs_dir / f"{s_resume_f}.jsonl")
        assert [c["cmd"] for c in l3] == ["resume", "fork"], l3
        assert l3[1]["argv"][:3] == ["exec", "fork", "--skip-git-repo-check"], l3[1]["argv"]
        assert "--remote" not in l3[1]["argv"], l3[1]["argv"]
        assert l3[1]["stdin"] == message

        # (e4) `auto` + `remote` after priority `queue` failed -> post-detach conflict MUST NOT repeat `queue`.
        assert len(updates[s_remote_qf]) == 1, updates[s_remote_qf]
        u4 = updates[s_remote_qf][0]
        assert u4["harness"] == "codex", u4
        assert u4["delivered"] is True and u4["status"] == "DELIVERED", u4
        assert u4.get("fallback") == "fork", u4
        assert u4.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", u4
        assert u4.get("late_recovery") is True, u4
        assert "error_excerpt" not in u4 and "SECRET_E4" not in json.dumps(u4), u4
        l4 = _read_jsonl(logs_dir / f"{s_remote_qf}.jsonl")
        assert [c["cmd"] for c in l4] == ["queue", "resume", "fork"], (
            f"Priority queue already failed; post-detach recovery must skip 2nd queue call, got {l4!r}"
        )
        assert "--remote" not in l4[2]["argv"], l4[2]["argv"]

        # (e5) Late recovery itself fails -> reports `late_failure=True` with NO infinite recursion.
        assert len(updates[s_no_rec]) == 1, updates[s_no_rec]
        u5 = updates[s_no_rec][0]
        assert u5["harness"] == "codex", u5
        assert u5["delivered"] is False and u5["status"] == "FAILED", u5
        assert u5.get("detached") is True, u5
        assert u5.get("pid") == initial_receipts[s_no_rec]["pid"], u5
        assert u5.get("late_failure") is True, u5
        assert u5.get("reason") in {"ACTIVE_WRITER_CONFLICT", "WAKEUP_EXIT_NONZERO", "WAKEUP_EXEC_FAILED"}, u5
        assert "error_excerpt" not in u5 and "SECRET_E5" not in json.dumps(u5), u5
        l5 = _read_jsonl(logs_dir / f"{s_no_rec}.jsonl")
        assert [c["cmd"] for c in l5] == ["resume", "fork"], f"Expected single fork without recursion, got {l5!r}"
    finally:
        for sid in configs:
            with contextlib.suppress(OSError):
                (gates_dir / f"{sid}.go").write_text("cleanup\n", encoding="utf-8")
            _kill_pid(initial_receipts.get(sid, {}).get("pid"))


# =============================================================================
# (f) Post-detach non-recoverable late failure & zero stderr/secret leakage
# =============================================================================


def test_r74_post_detach_nonrecoverable_late_failure_zero_secret_leak(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    empty_codex_home = tmp_path.resolve() / "empty-codex-home"
    empty_codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(empty_codex_home))

    codex_secret_head = "Authorization: Bearer sk-r74-codex-head-secret-9988"
    codex_secret_tail = "PRIVATE_KEY_TAIL_R74_SECRET_7766"
    agy_secret = "AGY_BEARER_TOKEN_R74_SECRET_5544"

    mock_bin = tmp_path / "late-fail-bin"
    _make_executable(
        mock_bin / "codex",
        f"""
import sys, time
_ = sys.stdin.read()
time.sleep(2.9)
sys.stderr.write({codex_secret_head!r} + '\\n' + ('Z' * 80_000) + '\\n' + {codex_secret_tail!r} + '\\n')
sys.stderr.flush()
raise SystemExit(7)
""",
    )
    _make_executable(
        mock_bin / "agy",
        f"""
import sys, time
time.sleep(2.9)
sys.stderr.write('Error: conversation conv-r74-busy is already running: ' + {agy_secret!r} + '\\n')
sys.stderr.flush()
raise SystemExit(3)
""",
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{orig_path}")

    payload = {"wave_job_id": "wj-r74-f", "status": "COMPLETED"}
    codex_updates: list[dict] = []
    agy_updates: list[dict] = []
    codex_done = threading.Event()
    agy_done = threading.Event()

    def _on_codex(rec: dict) -> None:
        codex_updates.append(rec)
        codex_done.set()

    def _on_agy(rec: dict) -> None:
        agy_updates.append(rec)
        agy_done.set()

    codex_initial: dict = {}
    agy_initial: dict = {}
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_codex = pool.submit(
                wakeup_harnesses.dispatch_wakeup,
                {"harness": "codex", "session_id": "sess-f-codex-late-fail", "delivery_mode": "auto"},
                "Notify codex leader.",
                payload=payload,
                on_update=_on_codex,
            )
            f_agy = pool.submit(
                wakeup_harnesses.dispatch_wakeup,
                {"harness": "agy", "conversation_id": "conv-r74-busy"},
                "Notify agy leader.",
                payload=payload,
                on_update=_on_agy,
            )
            codex_initial = f_codex.result(timeout=8.0)
            agy_initial = f_agy.result(timeout=8.0)

        assert codex_initial["harness"] == "codex" and codex_initial.get("detached") is True, codex_initial
        assert isinstance(codex_initial.get("pid"), int), codex_initial
        assert agy_initial["harness"] == "agy" and agy_initial.get("detached") is True, agy_initial
        assert isinstance(agy_initial.get("pid"), int), agy_initial

        assert codex_done.wait(timeout=5.0), "Timed out waiting for codex late_failure on_update"
        assert agy_done.wait(timeout=5.0), "Timed out waiting for agy late_failure on_update"

        assert len(codex_updates) == 1, codex_updates
        uc = codex_updates[0]
        assert uc["harness"] == "codex", uc
        assert uc["delivered"] is False and uc["status"] == "FAILED", uc
        assert uc.get("detached") is True, uc
        assert uc.get("pid") == codex_initial["pid"], uc
        assert uc.get("exit_code") == 7, uc
        assert uc.get("reason") == "WAKEUP_EXIT_NONZERO", uc
        assert uc.get("late_failure") is True, uc
        assert "error_excerpt" not in uc, uc
        uc_blob = json.dumps(uc)
        assert codex_secret_head not in uc_blob and codex_secret_tail not in uc_blob, uc
        assert "sk-r74-codex" not in uc_blob and "Authorization" not in uc_blob, uc

        assert len(agy_updates) == 1, agy_updates
        ua = agy_updates[0]
        assert ua["harness"] == "agy", ua
        assert ua["delivered"] is False and ua["status"] == "FAILED", ua
        assert ua.get("detached") is True, ua
        assert ua.get("pid") == agy_initial["pid"], ua
        assert ua.get("exit_code") == 3, ua
        assert ua.get("reason") == "SESSION_BUSY", ua
        assert ua.get("late_failure") is True, ua
        assert "error_excerpt" not in ua, ua
        assert agy_secret not in json.dumps(ua), ua
    finally:
        _kill_pid(codex_initial.get("pid"))
        _kill_pid(agy_initial.get("pid"))


# =============================================================================
# (g) End-to-end `controller/daemon.py` integration & `on_update` compatibility
# =============================================================================


def test_r74_daemon_wave_job_late_receipt_update_pid_guard_and_compat(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    empty_codex_home = tmp_path.resolve() / "empty-codex-home"
    empty_codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(empty_codex_home))

    # 1) Public signature & backward compatibility when `on_update` is omitted.
    sig = inspect.signature(wakeup_harnesses.dispatch_wakeup)
    assert "on_update" in sig.parameters, sig
    assert sig.parameters["on_update"].kind is inspect.Parameter.KEYWORD_ONLY, sig
    assert sig.parameters["on_update"].default is None, sig

    sig_path = tmp_path / "compat-signal.json"
    file_rec = wakeup_harnesses.dispatch_wakeup(
        {"harness": "file_signal", "signal_path": str(sig_path)},
        "Backward compatible file_signal wakeup.",
        payload={"wave_job_id": "wj-compat", "status": "COMPLETED"},
    )
    assert file_rec == {"harness": "file_signal", "delivered": True, "status": "DELIVERED"}
    assert sig_path.is_file()

    # 2) End-to-end `Daemon._run_wave_job` late receipt updates, `_notify_events`,
    #    stale-PID guard, non-detached guard, and `daemon.stopping` guard.
    logs_dir = tmp_path / "daemon-logs"
    gates_dir = tmp_path / "daemon-gates"
    markers_dir = tmp_path / "daemon-markers"

    s_compat_detach = "sess-g0-compat-detach"
    s_fail = "sess-g1-daemon-fail"
    s_recover = "sess-g2-daemon-recover"
    s_stale_pid = "sess-g3-stale-pid"
    s_stale_sync = "sess-g4-stale-non-detached"
    s_stopping = "sess-g5-stopping-guard"

    mock_bin = tmp_path / "daemon-codex-bin"
    _write_scenario_mock_codex(
        mock_bin / "codex",
        logs_dir=logs_dir,
        gates_dir=gates_dir,
        markers_dir=markers_dir,
        scenarios={
            s_compat_detach: {
                "resume": {
                    "gate": f"{s_compat_detach}.go",
                    "stderr": "compat detached failure\n",
                    "marker": f"{s_compat_detach}.exited",
                    "exit": 5,
                },
            },
            s_fail: {
                "resume": {
                    "gate": f"{s_fail}.go",
                    "stderr": "fatal error DAEMON_SECRET_R74_FAIL_TOKEN\n",
                    "marker": f"{s_fail}.exited",
                    "exit": 9,
                },
            },
            s_recover: {
                "resume": {
                    "gate": f"{s_recover}.go",
                    "stderr": f"Error: thread {s_recover} already has an active writer (DAEMON_SECRET_R74_REC)\n",
                    "marker": f"{s_recover}.exited",
                    "exit": 1,
                },
                "queue": {"exit": 0},
            },
            s_stale_pid: {
                "resume": {
                    "gate": f"{s_stale_pid}.go",
                    "stderr": "late failure after pid changed\n",
                    "marker": f"{s_stale_pid}.exited",
                    "exit": 5,
                },
            },
            s_stale_sync: {
                "resume": {
                    "gate": f"{s_stale_sync}.go",
                    "stderr": "late failure after receipt became non-detached\n",
                    "marker": f"{s_stale_sync}.exited",
                    "exit": 4,
                },
            },
            s_stopping: {
                "resume": {
                    "gate": f"{s_stopping}.go",
                    "stderr": "late failure after daemon stopping\n",
                    "marker": f"{s_stopping}.exited",
                    "exit": 6,
                },
            },
        },
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{orig_path}")

    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "g": {
                        "maxConcurrent": 2,
                        "pool": {
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                            "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    daemon_home = tmp_path / "daemon-home"
    daemon_home.mkdir(mode=0o700)

    thread_errors: list[BaseException] = []
    orig_excepthook = threading.excepthook

    def _capture_thread_exc(args) -> None:
        thread_errors.append(args.exc_value)
        orig_excepthook(args)

    monkeypatch.setattr(threading, "excepthook", _capture_thread_exc)

    detached_pids: list[int] = []

    async def _run_daemon_scenarios() -> None:
        daemon = Daemon(daemon_home, resources)
        try:
            scope = "m19-1-r74-daemon"
            leader = _setup_daemon_project(daemon, tmp_path / "repo", scope)

            # Start 5 wave_jobs AND 1 detached `dispatch_wakeup(..., on_update omitted)` concurrently
            # so all 6 cross the real 2.5s detach boundary in parallel (~2.6s total).
            job_specs = [
                ("fail", s_fail),
                ("recover", s_recover),
                ("stale_pid", s_stale_pid),
                ("stale_sync", s_stale_sync),
                ("stopping", s_stopping),
            ]
            job_ids: dict[str, str] = {}
            for label, sid in job_specs:
                res = daemon.wave_start(
                    {
                        "scope_id": scope,
                        "request_id": f"ws-r74-{label}",
                        "config_groups": ["g"],
                        "auto_verify": False,
                        "callback": {"harness": "codex", "session_id": sid},
                    },
                    leader,
                )
                job_ids[label] = res["result"]["wave_job_id"]

            compat_task = asyncio.create_task(
                asyncio.to_thread(
                    wakeup_harnesses.dispatch_wakeup,
                    {"harness": "codex", "session_id": s_compat_detach},
                    "Detached compat wakeup without on_update.",
                    payload={"wave_job_id": "wj-compat-detach", "status": "COMPLETED"},
                )
            )

            # Wait for all 5 wave_jobs to finish `_run_wave_job` with `detached=True`.
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                views = {
                    label: daemon.core.execute(
                        "wave.status", {"scope_id": scope, "wave_job_id": jid}, leader
                    )
                    for label, jid in job_ids.items()
                }
                if all(
                    v["status"] == "COMPLETED"
                    and isinstance(v.get("wakeup_receipt"), dict)
                    and v["wakeup_receipt"].get("detached") is True
                    and isinstance(v["wakeup_receipt"].get("pid"), int)
                    for v in views.values()
                ):
                    break
                await asyncio.sleep(0.05)
            else:
                pytest.fail(f"wave_jobs did not reach COMPLETED + detached=True in time: {views!r}")

            if daemon.inflight:
                await asyncio.wait_for(asyncio.gather(*list(daemon.inflight)), timeout=3.0)

            compat_receipt = await asyncio.wait_for(compat_task, timeout=4.0)
            assert compat_receipt["delivered"] is True and compat_receipt.get("detached") is True, compat_receipt
            detached_pids.append(compat_receipt["pid"])

            initial_pids = {label: views[label]["wakeup_receipt"]["pid"] for label in job_ids}
            detached_pids.extend(initial_pids.values())

            # Release backward-compat detached process (with on_update=None) -> must exit cleanly with no thread crash.
            (gates_dir / f"{s_compat_detach}.go").write_text("go\n", encoding="utf-8")

            async def _wait_for_cond_notify(release_fn) -> None:
                armed = asyncio.Event()
                notified = asyncio.Event()

                async def _waiter() -> None:
                    async with daemon._event_cond:
                        armed.set()
                        await daemon._event_cond.wait()
                        notified.set()

                waiter_task = asyncio.create_task(_waiter())
                await armed.wait()
                release_fn()
                await asyncio.wait_for(waiter_task, timeout=5.5)
                assert notified.is_set()

            # (g1) Detached late failure updates SQLite `wave_job.wakeup_receipt` + `wave.status` + `_notify_events()`.
            await _wait_for_cond_notify(lambda: (gates_dir / f"{s_fail}.go").write_text("go\n", encoding="utf-8"))

            fail_deadline = time.monotonic() + 5.0
            fail_rec = None
            while time.monotonic() < fail_deadline:
                stored = daemon.core.store.get(scope, "wave_job", job_ids["fail"])
                if (stored.get("wakeup_receipt") or {}).get("late_failure") is True:
                    fail_rec = stored
                    break
                await asyncio.sleep(0.03)
            assert fail_rec is not None, daemon.core.store.get(scope, "wave_job", job_ids["fail"])
            assert fail_rec["status"] == "COMPLETED", fail_rec
            fr = fail_rec["wakeup_receipt"]
            assert fr["harness"] == "codex", fr
            assert fr["delivered"] is False and fr["status"] == "FAILED", fr
            assert fr.get("detached") is True and fr.get("pid") == initial_pids["fail"], fr
            assert fr.get("exit_code") == 9 and fr.get("reason") == "WAKEUP_EXIT_NONZERO", fr
            assert fr.get("late_failure") is True, fr
            assert "error_excerpt" not in fr and "DAEMON_SECRET_R74_FAIL_TOKEN" not in json.dumps(fr), fr
            fail_status = daemon.core.execute("wave.status", {"scope_id": scope, "wave_job_id": job_ids["fail"]}, leader)
            assert fail_status["wakeup_receipt"] == fr, fail_status

            # (g2) Detached late recovery updates SQLite `wave_job.wakeup_receipt` + `wave.status` + `_notify_events()`.
            await _wait_for_cond_notify(lambda: (gates_dir / f"{s_recover}.go").write_text("go\n", encoding="utf-8"))

            rec_deadline = time.monotonic() + 5.0
            rec_job = None
            while time.monotonic() < rec_deadline:
                stored = daemon.core.store.get(scope, "wave_job", job_ids["recover"])
                if (stored.get("wakeup_receipt") or {}).get("late_recovery") is True:
                    rec_job = stored
                    break
                await asyncio.sleep(0.03)
            assert rec_job is not None, daemon.core.store.get(scope, "wave_job", job_ids["recover"])
            assert rec_job["status"] == "COMPLETED", rec_job
            rr = rec_job["wakeup_receipt"]
            assert rr["harness"] == "codex", rr
            assert rr["delivered"] is True and rr["status"] == "DELIVERED", rr
            assert rr.get("delivery_mode") == "queue", rr
            assert rr.get("fallback") == "queue" and rr.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", rr
            assert rr.get("late_recovery") is True, rr
            assert "error_excerpt" not in rr and "DAEMON_SECRET_R74_REC" not in json.dumps(rr), rr
            rec_status = daemon.core.execute("wave.status", {"scope_id": scope, "wave_job_id": job_ids["recover"]}, leader)
            assert rec_status["wakeup_receipt"] == rr, rec_status

            # (g3) Stale-PID guard & non-detached guard: modifying persisted `wakeup_receipt` before
            #      the detached process exits prevents the monitor's `on_update` from overwriting it.
            sentinel_diff_pid = {
                "harness": "codex",
                "delivered": True,
                "status": "DELIVERED",
                "detached": True,
                "pid": initial_pids["stale_pid"] + 99999,
            }
            rec_stale_pid = daemon.core.store.get(scope, "wave_job", job_ids["stale_pid"])
            daemon.core.save(scope, "wave_job", job_ids["stale_pid"], {**rec_stale_pid, "wakeup_receipt": sentinel_diff_pid})

            sentinel_non_detached = {
                "harness": "codex",
                "delivered": True,
                "status": "DELIVERED",
                "delivery_mode": "queue",
                "strategy": "queue_first",
            }
            rec_stale_sync = daemon.core.store.get(scope, "wave_job", job_ids["stale_sync"])
            daemon.core.save(scope, "wave_job", job_ids["stale_sync"], {**rec_stale_sync, "wakeup_receipt": sentinel_non_detached})

            (gates_dir / f"{s_stale_pid}.go").write_text("go\n", encoding="utf-8")
            (gates_dir / f"{s_stale_sync}.go").write_text("go\n", encoding="utf-8")

            for marker_name in (f"{s_stale_pid}.exited", f"{s_stale_sync}.exited", f"{s_compat_detach}.exited"):
                marker = markers_dir / marker_name
                m_deadline = time.monotonic() + 5.0
                while not marker.exists() and time.monotonic() < m_deadline:
                    await asyncio.sleep(0.03)
                assert marker.is_file(), f"Mock child did not exit: {marker_name}"

            await asyncio.sleep(0.45)
            assert daemon.core.store.get(scope, "wave_job", job_ids["stale_pid"])["wakeup_receipt"] == sentinel_diff_pid
            assert daemon.core.store.get(scope, "wave_job", job_ids["stale_sync"])["wakeup_receipt"] == sentinel_non_detached

            # (g4) `daemon.stopping` guard: once stopping is True, late updates must not overwrite SQLite.
            stopping_before = daemon.core.store.get(scope, "wave_job", job_ids["stopping"])["wakeup_receipt"]
            daemon.stopping = True
            (gates_dir / f"{s_stopping}.go").write_text("go\n", encoding="utf-8")
            stop_marker = markers_dir / f"{s_stopping}.exited"
            s_deadline = time.monotonic() + 5.0
            while not stop_marker.exists() and time.monotonic() < s_deadline:
                await asyncio.sleep(0.03)
            assert stop_marker.is_file(), "Stopping-guard mock child did not exit"
            await asyncio.sleep(0.45)
            assert daemon.core.store.get(scope, "wave_job", job_ids["stopping"])["wakeup_receipt"] == stopping_before
        finally:
            for sid in (s_compat_detach, s_fail, s_recover, s_stale_pid, s_stale_sync, s_stopping):
                with contextlib.suppress(OSError):
                    (gates_dir / f"{sid}.go").write_text("cleanup\n", encoding="utf-8")
            for pid in detached_pids:
                _kill_pid(pid)
            daemon.core.close()
            daemon.lock.close()

    asyncio.run(_run_daemon_scenarios())
    assert thread_errors == [], f"Unexpected background thread exception(s): {thread_errors!r}"
