"""Independent Test Oracle for CoCo v0.3.0 WP2 (Issue #5): COCO-BETA-R87 & COCO-BETA-R88.

Derived strictly from `docs/specs/spike/managed-harness-dispatch.md` and public
controller, daemon, adapter, CLI, and MCP facade contracts.

EXPECTED_RED before WP2 implementation. Uses real Controller SQLite stores, real
Git workspaces, real Runner & Daemon execution (`LocalDelivery`), real `PATH`-
resolved fake `codex`/`agy`/`dsh` executables, and real loopback HTTP/file_signal
callbacks (zero external network or paid LLM calls).

No production files, docs, or existing test files are modified.

AC Coverage Map:
1. COCO-BETA-R87.1 (`controller/command_contracts.py`, `controller/core.py`,
   `cli/main.py`, `mcp_facade.py`):
   - `harness.dispatch` and `harness.status` registered in `COMMAND_CONTRACTS`
     (`category="execution"`, `scope_kind="project"`, `reject_unknown=True`,
     valid `example_payload`, `domain_validated=True`) and `_OBJECT_KEYS` /
     `_RESULT_KEYS`.
   - `mcp_facade.delivery_harness_dispatch` and `mcp_facade.delivery_harness_status`
     exposed as registered async tools, forwarding payloads and auto-resolving
     `callback` via `resolve_wakeup_callback` inside `asyncio.to_thread`;
     `cli/main.py` resolves `callback` identically without leaking secrets.
   - Non-leader, delegated, cross-project, and authority-scope callers rejected
     with `PERMISSION_REQUIRED`.
   - Frozen `COMMAND_CONTRACTS["task.dispatch"]` and `["project.wait"]` top-level
     `required_fields` and `optional_fields` sets preserved intact.
2. COCO-BETA-R87.2 (`controller/core.py`, `controller/command_contracts.py`):
   - Strict whitelist rejection (`INPUT_INVALID`) for raw/unknown fields
     (`argv`, `flags`, `raw_command`, `binary`, `env`, unknown keys),
     `sandbox_mode="workspace_write"` on all auxiliary purposes (`cross_review`/`visual_review`/`analysis`),
     leading-`-` or control-char injection in `constraints`, `attachment_relpaths`
     traversal/absolute/symlink escape/non-regular/count overflow, `cwd_relpath`
     traversal/absolute/symlink escape/non-directory, invalid/missing `input_refs`,
     and unconfigured/unavailable resource pools.
3. COCO-BETA-R87.3 (`controller/core.py`, `controller/daemon.py`,
   `controller/resource_ops.py`, `controller/intent.py`, `controller/stages.py`,
   `controller/recovery.py`):
   - Real `LocalDelivery` E2E with fake `codex` via `PATH` (no raw `binary` in
     payload): `wait=True` through real Runner spool (`heartbeat.json`,
     `progress.json`, `adapter-outcome.json`), scrubbed `output_excerpt`
     (`<= 1200` chars), zero secret leaks in child env or outputs, portable
     `output_ref` passing `recovery._portable_object` with zero `_UNPORTABLE`
     keys or machine paths, valid `cwd_relpath`, idempotent replay, and `FAILED`
     spool outcome + slot release.
   - `auxiliary=True` attempt (`task_id=None`, `dispatch_id=<id>`) counted
     against `maxConcurrent`/`hostReserve` (`available_for_admission == 0` while
     active, concurrent `task.dispatch` queues, concurrent `harness.dispatch`
     queues or is capacity-gated with max concurrency `<= 1`), zero pollution of
     `project.brief["tasks"]`, clean `wave.start` coexistence, `wait=False` live
     progress + `file_signal` wakeup (`DELIVERED` vs `notify_on="none"` `SKIPPED`).
   - `"harness_dispatch"` in `stages._HISTORICAL_KINDS` and excluded from
     `recovery._PORTABLE_KINDS`.
4. COCO-BETA-R88.1 (`adapters/cli_harnesses.py`):
   - Fail-closed rejection of leading `"-"` / NUL / newline in `model`/`effort`
     (`resolve_cli_invocation` and `build_managed_invocation_args` when exposed).
   - Real Runner E2E for `codex_exec`, `agy_exec`, and `dsh_headless` with
     read-only PNG attachment and stored `input_refs`: exact native read-only
     flags (`-s`/`--sandbox read-only` + `-i`/`--image <path>`,
     `--mode plan --sandbox --add-dir <parent>`, `--permission-mode read-only
     --approval-policy never --add-dir <parent>`), zero write/skip-permission
     flags, and automatic prompt injection of `input_refs` + attachment relpath.
   - Default role fallback (`visual_review` -> `review`, `cross_review`/`analysis`
     -> `review` -> `test`).
5. COCO-BETA-R88.2 (`controller/intent.py`):
   - `task.dispatch` rejects raw `argv` without `adapter`, unknown `invocation`
     keys, and unknown `adapter` with `LAUNCH_PLAN_INVALID` by default.
   - Explicit `policy={"allow_raw_cli_invocation": True}` permits raw `argv` in
     `task.dispatch`, while low-level `subagent.reserve` raw `argv` remains
     compatible without policy opt-in.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import inspect
from itertools import count
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time

import pytest

import adapters.cli_harnesses as cli_harnesses
import adapters.wakeup_harnesses as wakeup_harnesses
from cli.client import request as ipc_request
import cli.main as cli_main
import controller.command_contracts as command_contracts
from controller.core import Caller, Controller
from controller.errors import DeliveryError
import controller.recovery as recovery
import controller.stages as stages
from controller.storage import digest
import mcp_facade
from test_controller_contract import task
from test_m1_r1_home_and_launch_recovery_contract import InProcessDelivery, _resources
from test_m2_r4_local_verification_contract import commit_files, git
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    _make_executable,
    _read_jsonl,
)
from test_m22_r83_r86_multi_harness_wakeup_and_ergonomics_contract import (
    _start_connect_http_server,
)
from test_transport_contract import LocalDelivery


POLL_DEADLINE_SECONDS = 35.0
TERMINAL_DISPATCH_STATES = {"SUCCEEDED", "FAILED", "CANCELLED"}

# Valid 1x1 transparent PNG (67 bytes) for real read-only image attachment tests.
TINY_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00"
    b"\x00\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


# ---------------------------------------------------------------------------
# Independent Test Helpers
# ---------------------------------------------------------------------------


def _init_git_workspace(root: Path, extra_files: dict[str, str] | None = None) -> tuple[Path, str]:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "--initial-branch=main")
    files = {"README.md": "# WP2 fixture\n", "subproj/info.txt": "subproject\n"}
    if extra_files:
        files.update(extra_files)
    commit = commit_files(root, files)
    return root, commit


def _setup_controller_project(
    tmp_path: Path,
    *,
    scope: str = "wp2-demo",
    groups: dict | None = None,
    observe_harnesses: tuple[str, ...] = ("codex",),
    policy: dict | None = None,
) -> tuple[Controller, Path, Path, str, Caller, Caller]:
    repo, base_commit = _init_git_workspace(tmp_path / f"repo-{scope}")
    res_file = tmp_path / f"resources-{scope}.json"
    if groups is None:
        groups = {
            "local": {
                "maxConcurrent": 2,
                "pool": {
                    "review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                    "visual_review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                    "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                    "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                },
            }
        }
    res_file.write_text(json.dumps({"schemaVersion": 1, "groups": groups}), encoding="utf-8")
    home = tmp_path / f"home-{scope}"
    home.mkdir(mode=0o700)
    core = Controller(home, res_file)
    operator = Caller("operator", "operator")
    leader = Caller(f"leader-{scope}", "leader", scope)
    for idx, harness in enumerate(observe_harnesses, start=1):
        core.execute(
            "resources.observe",
            {
                "scope_id": "authority",
                "request_id": f"obs-{scope}-{harness}-{idx}",
                "observation": {"signal": "HOST_EXPOSED", "source": "v030-fixture", "harness": harness},
            },
            operator,
        )
    core.execute(
        "project.register",
        {
            "scope_id": scope,
            "request_id": f"reg-{scope}",
            "expected_absent": True,
            "repository_id": f"local-{scope}",
            "name": f"WP2 {scope}",
            "target_branch": "main",
            "workspace": str(repo),
            "policy": dict(policy or {}),
        },
        operator,
    )
    core.execute(
        "baseline.confirm",
        {
            "scope_id": scope,
            "request_id": f"base-{scope}",
            "expected_revision": 0,
            "baseline": {"requirements": ["Managed external harness dispatch."]},
            "raw_message": "Confirm WP2 fixture baseline.",
            "actor_id": "owner",
        },
        operator,
    )
    bref = core.execute("project.status", {"scope_id": scope}, leader)["project"]["baseline_ref"]
    core.execute(
        "plan.commit",
        {
            "scope_id": scope,
            "request_id": f"plan-{scope}",
            "expected_revision": 0,
            "baseline_ref": bref,
            "tasks": [
                task("work", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            ],
        },
        leader,
    )
    core.execute(
        "run.start",
        {"scope_id": scope, "request_id": f"run-{scope}", "expected_revision": 0},
        leader,
    )
    return core, home, repo, base_commit, operator, leader


def _register_daemon_project(
    daemon: LocalDelivery,
    repo: Path,
    *,
    scope: str,
    observe_harnesses: tuple[str, ...] = ("codex",),
    policy: dict | None = None,
) -> None:
    for idx, harness in enumerate(observe_harnesses, start=1):
        daemon.cli(
            "resources.observe",
            scope_id="authority",
            request_id=f"obs-{scope}-{harness}-{idx}",
            observation={"signal": "HOST_EXPOSED", "source": "v030-daemon-fixture", "harness": harness},
        )
    daemon.cli(
        "project.register",
        scope_id=scope,
        request_id=f"reg-{scope}",
        expected_absent=True,
        repository_id=f"local-{scope}",
        name=f"WP2 {scope}",
        target_branch="main",
        workspace=str(repo),
        policy=dict(policy or {}),
    )
    daemon.cli(
        "baseline.confirm",
        scope_id=scope,
        request_id=f"base-{scope}",
        expected_revision=0,
        baseline={"requirements": [f"WP2 daemon fixture {scope}"]},
        raw_message="Approve WP2 daemon baseline.",
        actor_id="owner",
    )
    bref = daemon.cli("project.status", scope_id=scope)["project"]["baseline_ref"]
    daemon.cli(
        "plan.commit",
        scope_id=scope,
        request_id=f"plan-{scope}",
        expected_revision=0,
        baseline_ref=bref,
        tasks=[
            task("work", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
        ],
    )
    daemon.cli("run.start", scope_id=scope, request_id=f"run-{scope}", expected_revision=0)


def _ipc(home: Path, command: str, payload: dict) -> dict:
    return asyncio.run(ipc_request(command, payload, home=home))


def _poll_harness_status(
    home: Path,
    scope: str,
    dispatch_id: str,
    predicate,
    *,
    timeout: float = POLL_DEADLINE_SECONDS,
) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = _ipc(home, "harness.status", {"scope_id": scope, "dispatch_id": dispatch_id})
        if predicate(last):
            return last
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for harness.status({dispatch_id}); last={last!r}")


def _flag_values(argv: list[str], names: tuple[str, ...]) -> list[str]:
    values: list[str] = []
    for idx, token in enumerate(argv):
        if token in names and idx + 1 < len(argv):
            values.append(argv[idx + 1])
            continue
        for name in names:
            if name.startswith("--") and token.startswith(name + "="):
                values.append(token.split("=", 1)[1])
    return values


def _assert_no_unportable_keys_or_machine_paths(value: object, *, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            assert isinstance(key, str), (path, key)
            norm = recovery._key_name(key)
            assert norm not in recovery._UNPORTABLE, f"Unportable key {key!r} at {path}"
            _assert_no_unportable_keys_or_machine_paths(child, path=f"{path}.{key}")
    elif isinstance(value, list):
        for idx, child in enumerate(value):
            _assert_no_unportable_keys_or_machine_paths(child, path=f"{path}[{idx}]")
    elif isinstance(value, str):
        assert not recovery._machine_path(value), f"Machine path value {value!r} at {path}"


def _write_fake_codex_binary(
    bin_dir: Path,
    *,
    log_path: Path,
    scenario_path: Path,
    concurrency_log: Path | None = None,
) -> Path:
    return _make_executable(
        bin_dir / "codex",
        f"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.175.0")
    raise SystemExit(0)
if args in (["--help"], ["exec", "--help"]):
    print("exec --json --sandbox -s -i -C -m --add-dir")
    raise SystemExit(0)

cfg = json.loads(Path({str(scenario_path)!r}).read_text(encoding="utf-8"))
cwd_actual = os.getcwd()
cd_arg = args[args.index("-C") + 1] if "-C" in args and args.index("-C") + 1 < len(args) else None
stdin_text = sys.stdin.read() if args and args[-1] == "-" else ""
with Path({str(log_path)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{
        "argv": [sys.argv[0], *args],
        "cwd": cwd_actual,
        "cd_arg": cd_arg,
        "stdin": stdin_text,
        "env": dict(os.environ),
    }}) + "\\n")

conc_path_str = {str(concurrency_log) if concurrency_log is not None else ""!r}
tag = cfg.get("tag", "run")
if conc_path_str:
    with Path(conc_path_str).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({{"event": "enter", "tag": tag, "pid": os.getpid(), "at": time.time()}}) + "\\n")

try:
    thread_id = cfg.get("thread_id", "thr-v030-codex-01")
    print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}), flush=True)
    print(json.dumps({{"type": "turn.started"}}), flush=True)
    print(json.dumps({{"type": "item.started", "item": {{"type": "agent_message"}}}}), flush=True)

    started_marker = cfg.get("started_marker")
    if started_marker:
        Path(started_marker).write_text("started", encoding="utf-8")

    gate_file = cfg.get("gate_file")
    if gate_file:
        deadline = time.monotonic() + 25.0
        while not Path(gate_file).exists() and time.monotonic() < deadline:
            time.sleep(0.05)

    delay = float(cfg.get("delay_seconds", 0.0))
    if delay > 0:
        time.sleep(delay)

    if cfg.get("fail"):
        err_msg = cfg.get("error_message", "synthetic codex failure")
        print(json.dumps({{"type": "turn.failed", "error": {{"code": "EXEC_ERR", "message": err_msg}}}}), flush=True)
        sys.stderr.write(err_msg + "\\n")
        sys.stderr.flush()
        raise SystemExit(1)

    text = cfg.get("response_text", "Cross-review PASS: clean implementation.")
    print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": text}}}}), flush=True)
    print(json.dumps({{"type": "turn.completed"}}), flush=True)
finally:
    if conc_path_str:
        with Path(conc_path_str).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({{"event": "exit", "tag": tag, "pid": os.getpid(), "at": time.time()}}) + "\\n")
raise SystemExit(0)
""",
    )


def _write_fake_agy_binary(bin_dir: Path, *, log_path: Path, response_text: str) -> Path:
    return _make_executable(
        bin_dir / "agy",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("1.5.24")
    raise SystemExit(0)

with Path({str(log_path)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{
        "argv": [sys.argv[0], *args],
        "cwd": os.getcwd(),
        "env": dict(os.environ),
    }}) + "\\n")

conv = "agy-v030-aux-01"
print(json.dumps({{"event": "init", "conversation_id": conv}}), flush=True)
print(json.dumps({{
    "event": "step_update",
    "conversation_id": conv,
    "step_index": 1,
    "step_type": "agent_response",
    "step_state": "RUNNING",
}}), flush=True)
print(json.dumps({{
    "event": "result",
    "conversation_id": conv,
    "result": {{
        "status": "SUCCESS",
        "conversation_id": conv,
        "response": {response_text!r},
    }},
}}), flush=True)
raise SystemExit(0)
""",
    )


def _write_fake_dsh_binary(bin_dir: Path, *, log_path: Path, response_text: str) -> Path:
    return _make_executable(
        bin_dir / "dsh",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("dsh 0.2.2-rc.5")
    raise SystemExit(0)
if args == ["--help"]:
    print("dsh --profile headless --json --permission-mode --approval-policy --add-dir")
    raise SystemExit(0)

with Path({str(log_path)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{
        "argv": [sys.argv[0], *args],
        "cwd": os.getcwd(),
        "env": dict(os.environ),
    }}) + "\\n")

sid = "dsh-v030-aux-01"
print(json.dumps({{"type": "session", "sessionId": sid}}), flush=True)
print(json.dumps({{"type": "thinking", "sessionId": sid}}), flush=True)
print(json.dumps({{"type": "text", "sessionId": sid, "text": "DSH_PRE_TOOL_COMMENTARY_EXCLUDED"}}), flush=True)
print(json.dumps({{"type": "tool_call", "sessionId": sid}}), flush=True)
print(json.dumps({{"type": "tool_result", "sessionId": sid}}), flush=True)
_resp = {response_text!r}
print(json.dumps({{"type": "text", "sessionId": sid, "text": _resp[:8]}}), flush=True)
print(json.dumps({{"type": "text", "sessionId": sid, "text": _resp[8:]}}), flush=True)
print(json.dumps({{"type": "final", "sessionId": sid, "reason": {{"kind": "completed"}}}}), flush=True)
raise SystemExit(0)
""",
    )


# =============================================================================
# COCO-BETA-R87.1: Command Registration, CLI/MCP Parity, Auth & Frozen Invariants
# =============================================================================


def test_r87_1_command_contracts_mcp_cli_parity_and_frozen_invariants(tmp_path, monkeypatch):
    """Verify `harness.dispatch`/`harness.status` contracts, MCP/CLI parity + callback resolution, and frozen M3 R8 sets."""
    # 1) Frozen M3 R8 `task.dispatch` and `project.wait` top-level field sets MUST NOT change.
    assert set(command_contracts.COMMAND_CONTRACTS["task.dispatch"]["required_fields"]) == {
        "scope_id", "request_id", "task_id", "expected_revision", "config_groups",
    }
    assert set(command_contracts.COMMAND_CONTRACTS["task.dispatch"]["optional_fields"]) == {
        "run_id", "workspace_prepare", "ordered_option_ids", "constraints", "allow_cross_group",
        "selection_reason", "max_attempts_per_candidate", "max_total_attempts", "invocation",
    }
    assert set(command_contracts.COMMAND_CONTRACTS["project.wait"]["required_fields"]) == {"scope_id"}
    assert set(command_contracts.COMMAND_CONTRACTS["project.wait"]["optional_fields"]) == {
        "after_cursor", "session_id", "timeout_seconds", "limit", "event_types", "task_ids",
        "attempt_ids", "include_authority", "ack_consumed", "wait_for", "wave_job_id",
        "verification_id", "include_brief",
    }

    # 2) `harness.dispatch` and `harness.status` registered in `COMMAND_CONTRACTS`, `_RESULT_KEYS`, `_OBJECT_KEYS`.
    for cmd_name in ("harness.dispatch", "harness.status"):
        assert cmd_name in command_contracts.COMMAND_CONTRACTS, f"Missing contract for {cmd_name}"
        contract = command_contracts.COMMAND_CONTRACTS[cmd_name]
        assert contract["category"] == "execution", (cmd_name, contract)
        assert contract["scope_kind"] == "project", (cmd_name, contract)
        assert contract["reject_unknown"] is True, (cmd_name, contract)
        assert isinstance(contract["summary"], str) and contract["summary"].strip(), (cmd_name, contract)
        assert isinstance(contract["example_payload"], dict) and contract["example_payload"], (cmd_name, contract)
        for req_field in contract["required_fields"]:
            assert req_field in contract["example_payload"], (cmd_name, req_field, contract["example_payload"])

    dispatch_contract = command_contracts.COMMAND_CONTRACTS["harness.dispatch"]
    assert set(dispatch_contract["required_fields"]) == {
        "scope_id", "request_id", "purpose", "config_groups", "prompt",
    }
    expected_dispatch_optional = {
        "run_id", "role", "sandbox_mode", "constraints", "ordered_option_ids",
        "input_refs", "verification_id", "attachment_relpaths", "cwd_relpath",
        "timeout_seconds", "wait", "callback", "notify_on",
    }
    assert expected_dispatch_optional <= set(dispatch_contract["optional_fields"]), dispatch_contract["optional_fields"]
    for forbidden_raw in ("argv", "flags", "raw_command", "binary", "env"):
        assert forbidden_raw not in dispatch_contract["fields"], (forbidden_raw, dispatch_contract["fields"])
    assert dispatch_contract["fields"]["notify_on"].get("enum") == [
        "wave_terminal", "any_terminal", "failed_only", "none",
    ], dispatch_contract["fields"]["notify_on"]

    status_contract = command_contracts.COMMAND_CONTRACTS["harness.status"]
    assert set(status_contract["required_fields"]) == {"scope_id", "dispatch_id"}

    assert "harness.dispatch" in command_contracts._RESULT_KEYS, command_contracts._RESULT_KEYS
    assert "harness.status" in command_contracts._OBJECT_KEYS, command_contracts._OBJECT_KEYS

    # Verify via real `command.list` and `command.contract` queries.
    home = tmp_path / "r87-contract-home"
    home.mkdir(mode=0o700)
    service = InProcessDelivery(home, tmp_path, _resources(tmp_path / "r87-res.json"))
    try:
        listed = service.cli("command.list", scope_id="authority", category="execution", names_only=True)
        assert {"harness.dispatch", "harness.status"} <= set(listed["commands"]), listed
        inspected_dispatch = service.cli("command.contract", scope_id="authority", command="harness.dispatch")
        assert inspected_dispatch["response_shape"]["envelope"] == "envelope_result", inspected_dispatch
        assert "dispatch_id" in inspected_dispatch["response_shape"].get("result_keys", []), inspected_dispatch
        inspected_status = service.cli("command.contract", scope_id="authority", command="harness.status")
        assert inspected_status["response_shape"]["envelope"] == "top_level_object", inspected_status
        assert {
            "dispatch_id", "status", "purpose", "sandbox_mode", "attempt_id",
            "selected_option", "output_ref", "output_excerpt", "error", "wakeup_receipt",
        } <= set(inspected_status["response_shape"]["top_level_keys"]), inspected_status
    finally:
        service.close()

    # 3) MCP facade parity + `asyncio.to_thread` callback auto-resolution + CLI parity.
    for tool_name in ("delivery_harness_dispatch", "delivery_harness_status"):
        fn = getattr(mcp_facade, tool_name, None)
        assert callable(fn) and inspect.iscoroutinefunction(fn), f"Missing async MCP tool {tool_name}"
    registered_tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
    assert {"delivery_harness_dispatch", "delivery_harness_status"} <= set(registered_tools), registered_tools.keys()
    dispatch_props = set(registered_tools["delivery_harness_dispatch"].inputSchema["properties"])
    assert {
        "project_id", "request_id", "purpose", "config_groups", "prompt",
        "sandbox_mode", "constraints", "input_refs", "attachment_relpaths",
        "cwd_relpath", "timeout_seconds", "wait", "callback", "notify_on",
    } <= dispatch_props, dispatch_props

    csrf_secret = "v030-agy-csrf-secret-must-never-leak-77"
    ls_server, ls_port, _ = _start_connect_http_server(
        conversations=[{"id": "agy-v030-auto-conv-01", "state": {"runState": "RUN_STATE_IDLE"}}],
        expected_csrf=csrf_secret,
    )
    try:
        monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
        monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", f"127.0.0.1:{ls_port}")
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", csrf_secret)
        monkeypatch.setenv("DSH_SESSION_ID", "dsh-v030-auto-sess-02")

        # 3a) `cli/main.py` resolves `callback` on `harness.dispatch` without leaking CSRF secret.
        cli_captured: list[tuple[str, dict]] = []

        async def fake_cli_request(command, payload, home=None):
            cli_captured.append((command, deepcopy(payload)))
            return {"accepted": True, "result": {"dispatch_id": "disp-cli-1", "status": "RUNNING"}}

        fake_home = tmp_path / "fake-cli-home"
        fake_home.mkdir(mode=0o700)
        (fake_home / "delivery.sock").write_text("", encoding="utf-8")
        monkeypatch.setattr(cli_main, "request", fake_cli_request)
        cli_payload = {
            "scope_id": "demo",
            "request_id": "cli-hd-1",
            "purpose": "cross_review",
            "config_groups": ["local"],
            "prompt": "Review diff.",
            "wait": False,
            "callback": {"harness": "agy", "conversation_id": "auto"},
        }
        monkeypatch.setattr(
            sys,
            "argv",
            ["deliveryctl", "--home", str(fake_home), "harness.dispatch", "--payload", json.dumps(cli_payload)],
        )
        cli_main.main()
        assert cli_captured and cli_captured[-1][0] == "harness.dispatch", cli_captured
        assert cli_captured[-1][1]["callback"]["conversation_id"] == "agy-v030-auto-conv-01", cli_captured[-1]
        assert csrf_secret not in json.dumps(cli_captured[-1][1], default=str), cli_captured[-1]

        # 3b) `mcp_facade.py` resolves `callback` off the event loop (`asyncio.to_thread`) & forwards both tools.
        mcp_captured: list[tuple[str, dict]] = []
        resolver_threads: list[int] = []
        real_resolver = wakeup_harnesses.resolve_wakeup_callback

        def spy_resolver(callback, *args, **kwargs):
            resolver_threads.append(threading.get_ident())
            return real_resolver(callback, *args, **kwargs)

        async def fake_mcp_request(command, payload, home=None, token=None):
            mcp_captured.append((command, deepcopy(payload)))
            if command == "harness.status":
                return {"dispatch_id": payload["dispatch_id"], "status": "SUCCEEDED"}
            return {"accepted": True, "result": {"dispatch_id": "disp-mcp-1", "status": "RUNNING"}}

        monkeypatch.setenv("COCO_TOKEN", "tok-v030-mcp-test")
        monkeypatch.setattr(mcp_facade, "request", fake_mcp_request)
        monkeypatch.setattr(wakeup_harnesses, "resolve_wakeup_callback", spy_resolver)

        async def _exercise_mcp() -> int:
            loop_tid = threading.get_ident()
            await mcp_facade.delivery_harness_dispatch(
                project_id="demo",
                request_id="mcp-hd-1",
                purpose="cross_review",
                config_groups=["local"],
                prompt="Review via MCP.",
                wait=False,
                callback={"harness": "dsh", "session_id": "auto"},
            )
            await mcp_facade.delivery_harness_dispatch(
                project_id="demo",
                request_id="mcp-hd-2",
                purpose="visual_review",
                config_groups=["local"],
                prompt="Inspect screenshots via MCP.",
                wait=False,
                callback={"harness": "agy", "conversation_id": "auto"},
            )
            status_resp = await mcp_facade.delivery_harness_status(project_id="demo", dispatch_id="disp-mcp-1")
            assert status_resp["dispatch_id"] == "disp-mcp-1", status_resp
            return loop_tid

        loop_thread_id = asyncio.run(_exercise_mcp())
        assert len(mcp_captured) == 3, mcp_captured
        assert mcp_captured[0][0] == "harness.dispatch"
        assert mcp_captured[0][1]["scope_id"] == "demo"
        assert mcp_captured[0][1]["callback"]["session_id"] == "dsh-v030-auto-sess-02", mcp_captured[0]
        assert mcp_captured[1][0] == "harness.dispatch"
        assert mcp_captured[1][1]["callback"]["conversation_id"] == "agy-v030-auto-conv-01", mcp_captured[1]
        assert csrf_secret not in json.dumps(mcp_captured[1][1], default=str), mcp_captured[1]
        assert mcp_captured[2] == ("harness.status", {"scope_id": "demo", "dispatch_id": "disp-mcp-1"})
        assert len(resolver_threads) == 2 and all(tid != loop_thread_id for tid in resolver_threads), (
            f"Expected MCP callback resolution via asyncio.to_thread (loop_tid={loop_thread_id}, got={resolver_threads})"
        )
    finally:
        ls_server.shutdown()
        ls_server.server_close()


def test_r87_1_authorization_rejects_non_leader_and_delegated_callers(tmp_path):
    """Verify non-leader, delegated worker, cross-project, and authority callers fail closed with `PERMISSION_REQUIRED`."""
    core, _, _, _, operator, _ = _setup_controller_project(tmp_path, scope="auth-proj")
    try:
        base_dispatch = {
            "scope_id": "auth-proj",
            "request_id": "auth-hd-1",
            "purpose": "cross_review",
            "config_groups": ["local"],
            "prompt": "Unauthorized dispatch attempt.",
            "wait": False,
        }
        base_status = {"scope_id": "auth-proj", "dispatch_id": "nonexistent-disp"}

        unauthorized_callers = [
            Caller("worker-dev", "develop", "auth-proj", task_id="work", delegated=True),
            Caller("worker-test", "test", "auth-proj", task_id="work", delegated=False),
            Caller("worker-integrate", "integrate", "auth-proj", delegated=False),
            Caller("delegated-leader", "leader", "auth-proj", task_id="work", delegated=True),
            Caller("other-leader", "leader", "other-proj", delegated=False),
        ]
        for idx, caller in enumerate(unauthorized_callers, start=1):
            with pytest.raises(DeliveryError) as err_disp:
                core.execute("harness.dispatch", {**base_dispatch, "request_id": f"auth-hd-{idx}"}, caller)
            assert err_disp.value.code == "PERMISSION_REQUIRED", (caller, err_disp.value.as_dict())

            with pytest.raises(DeliveryError) as err_stat:
                core.execute("harness.status", base_status, caller)
            assert err_stat.value.code == "PERMISSION_REQUIRED", (caller, err_stat.value.as_dict())

        # Authority scope is forbidden for project-scoped `harness.dispatch` / `harness.status`.
        with pytest.raises(DeliveryError) as err_auth_disp:
            core.execute(
                "harness.dispatch",
                {**base_dispatch, "scope_id": "authority", "request_id": "auth-scope-disp"},
                operator,
            )
        assert err_auth_disp.value.code == "PERMISSION_REQUIRED", err_auth_disp.value.as_dict()

        with pytest.raises(DeliveryError) as err_auth_stat:
            core.execute("harness.status", {"scope_id": "authority", "dispatch_id": "disp-1"}, operator)
        assert err_auth_stat.value.code == "PERMISSION_REQUIRED", err_auth_stat.value.as_dict()
    finally:
        core.close()


# =============================================================================
# COCO-BETA-R87.2: Strict Whitelist Validation & Injection Rejection
# =============================================================================


def test_r87_2_strict_whitelist_validation_and_injection_rejection(tmp_path):
    """Verify fail-closed `INPUT_INVALID` rejection of raw CLI fields, sandbox escalation, flag injection, path escapes & bad refs."""
    core, home, repo, _, operator, leader = _setup_controller_project(tmp_path, scope="val-proj")
    reqs = count(1)

    def _base(**overrides) -> dict:
        payload = {
            "scope_id": "val-proj",
            "request_id": f"val-req-{next(reqs)}",
            "purpose": "cross_review",
            "config_groups": ["local"],
            "prompt": "Validate strict whitelist.",
            "wait": False,
        }
        payload.update(overrides)
        return payload

    try:
        # Prepare workspace fixtures + external target outside workspace.
        outside_dir = tmp_path / "outside-secret-dir"
        outside_dir.mkdir()
        outside_file = outside_dir / "escape.png"
        outside_file.write_bytes(TINY_PNG_BYTES)

        shots_dir = repo / "shots"
        shots_dir.mkdir(parents=True, exist_ok=True)
        for i in range(17):
            (shots_dir / f"shot-{i}.png").write_bytes(TINY_PNG_BYTES)

        # Symlinks escaping workspace and `artifacts/ui-probe/`.
        (repo / "sym-escape.png").symlink_to(outside_file)
        (repo / "sym-dir").symlink_to(outside_dir)
        ws_probe_dir = repo / "artifacts" / "ui-probe"
        ws_probe_dir.mkdir(parents=True, exist_ok=True)
        (ws_probe_dir / "escape-probe.png").symlink_to(outside_file)
        home_probe_dir = home / "projects" / digest("val-proj") / "artifacts" / "ui-probe"
        home_probe_dir.mkdir(parents=True, exist_ok=True)
        (home_probe_dir / "home-escape-probe.png").symlink_to(outside_file)

        # Store an object in a DIFFERENT project to verify cross-project `input_refs` isolation.
        other_repo, _ = _init_git_workspace(tmp_path / "repo-other-proj")
        core.execute(
            "project.register",
            {
                "scope_id": "other-proj",
                "request_id": "reg-other-proj",
                "expected_absent": True,
                "repository_id": "local-other-proj",
                "name": "Other Proj",
                "target_branch": "main",
                "workspace": str(other_repo),
                "policy": {},
            },
            operator,
        )
        other_obj_ref = core.execute(
            "object.put",
            {"scope_id": "other-proj", "request_id": "put-other-1", "content": "secret from other project"},
            operator,
        )["result"]["object_ref"]

        # 1) Raw / unknown fields MUST be rejected with `INPUT_INVALID`.
        raw_field_cases = [
            {"argv": ["sh", "-c", "id"]},
            {"flags": ["--dangerously-skip-permissions"]},
            {"raw_command": "codex exec --dangerously-bypass-approvals-and-sandbox"},
            {"binary": "/bin/sh"},
            {"env": {"LD_PRELOAD": "/tmp/evil.so"}},
            {"unknown_custom_field": "rejected"},
        ]
        for bad_fields in raw_field_cases:
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(**bad_fields), leader)
            assert err.value.code == "INPUT_INVALID", (bad_fields, err.value.as_dict())

        # 2) `sandbox_mode="workspace_write"` forbidden for ALL auxiliary purposes (including `analysis`).
        for ro_purpose in ("cross_review", "visual_review", "analysis"):
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(purpose=ro_purpose, sandbox_mode="workspace_write"), leader)
            assert err.value.code == "INPUT_INVALID", (ro_purpose, err.value.as_dict())

        # 3) Invalid `purpose`, `sandbox_mode`, `prompt`, `timeout_seconds`, `config_groups`.
        basic_invalid_cases = [
            {"purpose": "shell_exec"},
            {"purpose": ""},
            {"sandbox_mode": "danger_full_access"},
            {"prompt": ""},
            {"prompt": "   "},
            {"prompt": "x" * 131073},
            {"timeout_seconds": 5},
            {"timeout_seconds": 3601},
            {"timeout_seconds": True},
            {"config_groups": []},
            {"role": "operator"},
        ]
        for bad_case in basic_invalid_cases:
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(**bad_case), leader)
            assert err.value.code == "INPUT_INVALID", (bad_case, err.value.as_dict())

        # 4) `constraints` injection & disallowed keys MUST be rejected with `INPUT_INVALID`.
        bad_constraints_cases = [
            {"binary": "/bin/sh"},
            {"extra_key": "value"},
            {"model": "--dangerously-skip-permissions"},
            {"model": ["-m", "gpt-6-astra"]},
            {"effort": "-x"},
            {"effort": ["--full-auto"]},
            {"harness": "--sandbox"},
            {"model": "gpt-6-astra\n--evil"},
            {"effort": "medium\x00bad"},
        ]
        for bad_constraints in bad_constraints_cases:
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(constraints=bad_constraints), leader)
            assert err.value.code == "INPUT_INVALID", (bad_constraints, err.value.as_dict())

        # 5) `attachment_relpaths` traversal, absolute path, symlink escape, non-regular file & >16 limit.
        bad_attachment_cases = [
            ["../outside-secret-dir/escape.png"],
            ["shots/../../outside-secret-dir/escape.png"],
            ["/etc/passwd"],
            [str(outside_file)],
            ["sym-escape.png"],
            ["sym-dir/escape.png"],
            ["artifacts/ui-probe/escape-probe.png"],
            ["artifacts/ui-probe/home-escape-probe.png"],
            ["shots"],  # directory, not regular file
            ["shots/does-not-exist.png"],
            [f"shots/shot-{i}.png" for i in range(17)],  # > 16 attachments
        ]
        for bad_attachments in bad_attachment_cases:
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(attachment_relpaths=bad_attachments), leader)
            assert err.value.code == "INPUT_INVALID", (bad_attachments, err.value.as_dict())

        # 6) `cwd_relpath` traversal, absolute path, symlink escape, non-directory.
        bad_cwd_cases = [
            "../",
            "subproj/../../outside-secret-dir",
            "/tmp",
            str(outside_dir),
            "sym-dir",
            "README.md",  # regular file, not directory
            "missing-dir",
        ]
        for bad_cwd in bad_cwd_cases:
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(cwd_relpath=bad_cwd), leader)
            assert err.value.code == "INPUT_INVALID", (bad_cwd, err.value.as_dict())

        # 7) `input_refs`: non-hex / uppercase / wrong-length / >16 -> `INPUT_INVALID`;
        #    missing from current project store -> `INPUT_INVALID` or `NOT_FOUND`.
        valid_ref = core.execute(
            "object.put",
            {"scope_id": "val-proj", "request_id": "put-valid-ref", "content": "valid context"},
            leader,
        )["result"]["object_ref"]
        for bad_refs in (
            ["not-a-hex-digest"],
            ["A" * 64],
            ["deadbeef"],
            [valid_ref] * 17,
        ):
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(input_refs=bad_refs), leader)
            assert err.value.code == "INPUT_INVALID", (bad_refs, err.value.as_dict())

        for missing_ref in ("0" * 64, other_obj_ref):
            with pytest.raises(DeliveryError) as err:
                core.execute("harness.dispatch", _base(input_refs=[missing_ref]), leader)
            assert err.value.code in {"INPUT_INVALID", "NOT_FOUND"}, (missing_ref, err.value.as_dict())

        # Zero attempts or harness_dispatch records may exist after all rejections.
        assert core.store.find("val-proj", "attempt") == []
        assert core.store.find("val-proj", "harness_dispatch") == []
    finally:
        core.close()

    # 8) Unconfigured `visual_review` + `review` roles fail closed with `RESOURCE_ROLE_UNCONFIGURED` or `RESOURCE_UNAVAILABLE`.
    core2, _, _, _, _, leader2 = _setup_controller_project(
        tmp_path,
        scope="no-vr-proj",
        groups={
            "local": {
                "maxConcurrent": 2,
                "pool": {
                    "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                    "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                },
            }
        },
        observe_harnesses=("codex",),
    )
    try:
        with pytest.raises(DeliveryError) as err_vr:
            core2.execute(
                "harness.dispatch",
                {
                    "scope_id": "no-vr-proj",
                    "request_id": "vr-unconfigured-1",
                    "purpose": "visual_review",
                    "config_groups": ["local"],
                    "prompt": "Inspect desktop UI.",
                    "wait": False,
                },
                leader2,
            )
        assert err_vr.value.code in {"RESOURCE_ROLE_UNCONFIGURED", "RESOURCE_UNAVAILABLE"}, err_vr.value.as_dict()
        assert core2.store.find("no-vr-proj", "attempt") == []
    finally:
        core2.close()


# =============================================================================
# COCO-BETA-R87.3: Runner Spool E2E, Portable Evidence, Auxiliary Concurrency & Wakeup
# =============================================================================


def test_r87_3_wait_true_runner_spool_portable_evidence_secret_scrubbing_and_failure(tmp_path, monkeypatch):
    """Real `LocalDelivery` E2E for `wait=True`, Runner spool artifacts, secret scrubbing, portable evidence & failure path."""
    assert "harness_dispatch" in stages._HISTORICAL_KINDS, stages._HISTORICAL_KINDS
    assert "harness_dispatch" not in recovery._PORTABLE_KINDS, recovery._PORTABLE_KINDS

    bin_dir = tmp_path / "bin-r87-3"
    codex_log = tmp_path / "codex-r87-3.jsonl"
    scenario_file = tmp_path / "codex-r87-3-scenario.json"
    _write_fake_codex_binary(bin_dir, log_path=codex_log, scenario_path=scenario_file)

    csrf_secret = "v030-csrf-secret-value-998877"
    openai_secret = "sk-proj-v030OpenAiSecretKey1234567890"
    gh_secret = "ghp_v030GitHubSecretToken1234567890abcd"
    coco_tok_literal = "v030-coco-inline-secret-value-554433"
    opaque_secret = "opaque-value-998877-must-redact"

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", csrf_secret)
    monkeypatch.setenv("OPENAI_API_KEY", openai_secret)
    monkeypatch.setenv("CUSTOM_OPAQUE_SECRET", opaque_secret)

    repo, _ = _init_git_workspace(tmp_path / "repo-r87-3")
    res_file = tmp_path / "res-r87-3.json"
    res_file.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "local": {
                        "maxConcurrent": 2,
                        "pool": {
                            "review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-v030-r87-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), repo, res_file)
        try:
            daemon.start()
            scope = "r87-spool"
            _register_daemon_project(daemon, repo, scope=scope, observe_harnesses=("codex",))

            # 1) `wait=True` with long secret- & path-tainted output + normal prose + valid `cwd_relpath="subproj"`
            path_sentinels = (
                "/etc/passwd",
                "/secrets",
                "/Users/alice/secret.txt",
                "~/private.txt",
                "file:///tmp/leak.txt",
                "file:private.txt",
                r"C:\Users\bob\secret.txt",
            )
            prose_sentinels = ("PASS / FAIL", "P0 / P1", "</div>", "https://example.com/a/b")
            long_response = (
                "Cross-review VERDICT: PASS. "
                "Prose check: PASS / FAIL and P0 / P1 with </div> and https://example.com/a/b. "
                + ("Details: verified invariants cleanly. " * 45)
                + f" Found at /secrets and Read file:private.txt path:/Users/alice/secret.txt /etc/passwd ~/private.txt file:///tmp/leak.txt C:\\Users\\bob\\secret.txt"
                + f" Observed value: {opaque_secret}"
                + f" leaked COCO_TOKEN={coco_tok_literal}"
                + f" ANTIGRAVITY_CSRF_TOKEN={csrf_secret}"
                + f" OPENAI_API_KEY={openai_secret}"
                + f" gh={gh_secret}"
            )
            assert len(long_response) > 1500
            scenario_file.write_text(
                json.dumps(
                    {
                        "thread_id": "thr-r87-spool-01",
                        "delay_seconds": 1.1,
                        "response_text": long_response,
                    }
                ),
                encoding="utf-8",
            )

            dispatch_payload = {
                "scope_id": scope,
                "request_id": "hd-sync-1",
                "purpose": "cross_review",
                "config_groups": ["local"],
                "prompt": "Perform cross-model read-only review.",
                "cwd_relpath": "subproj",
                "timeout_seconds": 60,
                "wait": True,
            }
            resp = _ipc(daemon.home, "harness.dispatch", dispatch_payload)
            assert resp.get("accepted") is True, resp
            view = resp["result"]
            assert view["status"] == "SUCCEEDED", view
            assert view["purpose"] == "cross_review", view
            assert view["sandbox_mode"] == "read_only", view
            assert view["dispatch_id"] and view["attempt_id"], view
            assert view.get("error") is None, view
            selected = view["selected_option"]
            assert selected["config_group"] == "local", selected
            assert selected["model"] == "gpt-6-astra", selected
            assert selected["effort"] == "medium", selected
            assert selected["harness"] == "codex", selected
            assert selected.get("option_id"), selected

            # Verify child ran via real Runner spool with scrubbed env and exact `cwd_relpath`.
            spool_dir = daemon.home / "spool" / view["attempt_id"]
            assert spool_dir.is_dir(), f"Missing real Runner spool dir: {spool_dir}"
            assert (spool_dir / "plan.json").is_file(), list(spool_dir.iterdir())
            assert (spool_dir / "context.json").is_file(), list(spool_dir.iterdir())
            assert (spool_dir / "heartbeat.json").is_file(), list(spool_dir.iterdir())
            assert (spool_dir / "progress.json").is_file(), list(spool_dir.iterdir())
            assert (spool_dir / "exit.json").is_file(), list(spool_dir.iterdir())

            invocations = _read_jsonl(codex_log)
            assert len(invocations) == 1, invocations
            child_env = invocations[0]["env"]
            for forbidden_env in ("COCO_TOKEN", "ANTIGRAVITY_CSRF_TOKEN", "OPENAI_API_KEY", "COCO_RUNNER_REDACTIONS"):
                assert forbidden_env not in child_env, (forbidden_env, child_env)
            for spool_file in spool_dir.iterdir():
                if spool_file.is_file():
                    spool_text = spool_file.read_text(encoding="utf-8", errors="replace")
                    for secret in (csrf_secret, openai_secret, gh_secret, opaque_secret):
                        assert secret not in spool_text and secret.encode().hex() not in spool_text, (spool_file.name, secret)
            effective_cwd = invocations[0].get("cd_arg") or invocations[0]["cwd"]
            assert Path(effective_cwd).resolve() == (repo / "subproj").resolve(), invocations[0]

            # Verify `output_excerpt` length cap & secret scrubbing.
            excerpt = view["output_excerpt"]
            assert isinstance(excerpt, str) and 0 < len(excerpt) <= 1200, (len(str(excerpt)), excerpt)
            assert "Cross-review VERDICT: PASS." in excerpt, excerpt
            for secret in (csrf_secret, openai_secret, gh_secret, coco_tok_literal, opaque_secret):
                assert secret not in excerpt, f"Secret leaked into output_excerpt: {secret}"

            # Verify `output_ref` object is portable evidence with zero `_UNPORTABLE` keys or machine paths.
            output_ref = view["output_ref"]
            assert recovery._sha(output_ref), output_ref
            stored = _ipc(daemon.home, "object.get", {"scope_id": scope, "object_ref": output_ref})
            raw_content = stored["content"]
            for secret in (csrf_secret, openai_secret, gh_secret, coco_tok_literal, opaque_secret):
                assert secret not in raw_content, f"Secret leaked into output_ref object: {secret}"
            assert "Cross-review VERDICT: PASS." in raw_content, raw_content
            for prose in prose_sentinels:
                assert prose in raw_content, f"Normal prose corrupted by path scrubber: {prose} not in {raw_content}"
            for sentinel_path in path_sentinels:
                assert sentinel_path not in raw_content, f"Machine path leaked into output_ref: {sentinel_path}"
                assert sentinel_path not in excerpt, f"Machine path leaked into output_excerpt: {sentinel_path}"
            assert recovery._portable_object([scope], raw_content.encode("utf-8"), "evidence") is True, raw_content
            parsed_evidence = json.loads(raw_content)
            assert isinstance(parsed_evidence, dict), parsed_evidence
            _assert_no_unportable_keys_or_machine_paths(parsed_evidence)

            # Verify idempotent replay returns identical `dispatch_id` without spawning a second child.
            replay = _ipc(daemon.home, "harness.dispatch", dispatch_payload)
            assert replay["result"]["dispatch_id"] == view["dispatch_id"], (replay, view)
            assert len(_read_jsonl(codex_log)) == 1, "Idempotent replay must not re-spawn child process"

            # Reusing same `request_id` with different payload MUST fail with `STATE_CONFLICT`.
            with pytest.raises(DeliveryError) as err_conflict:
                _ipc(daemon.home, "harness.dispatch", {**dispatch_payload, "prompt": "Mutated prompt!"})
            assert err_conflict.value.code == "STATE_CONFLICT", err_conflict.value.as_dict()

            # Verify `_progress_at` filters opaque host `*_SECRET` from live_progress even mid-flight.
            from controller.core import _attempt_live_progress

            secret_prog_spool = daemon.home / "spool" / "att-live-secret-check"
            secret_prog_spool.mkdir(parents=True, mode=0o700)
            (secret_prog_spool / "progress.json").write_text(
                json.dumps(
                    {
                        "adapter": "codex_exec",
                        "conversation_id": f"conv-{opaque_secret}",
                        "step_type": "turn.started",
                        "step_state": "RUNNING",
                        "step_index": 1,
                    }
                ),
                encoding="utf-8",
            )
            live_prog = _attempt_live_progress(daemon.home, "att-live-secret-check")
            assert live_prog is not None and "conversation_id" not in live_prog, live_prog

            # Verify `harness.status` matches terminal `wait=True` result.
            queried = _ipc(daemon.home, "harness.status", {"scope_id": scope, "dispatch_id": view["dispatch_id"]})
            assert queried["status"] == "SUCCEEDED", queried
            assert queried["output_ref"] == output_ref, queried
            assert queried["output_excerpt"] == excerpt, queried

            # 2) Failing `harness.dispatch` (`wait=True`) writes `adapter-outcome.json`, reports `FAILED` & releases slot.
            scenario_file.write_text(
                json.dumps(
                    {
                        "thread_id": "thr-r87-fail-02",
                        "fail": True,
                        "error_message": f"synthetic failure with OPENAI_API_KEY={openai_secret}",
                    }
                ),
                encoding="utf-8",
            )
            fail_resp = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "hd-sync-fail-1",
                    "purpose": "analysis",
                    "config_groups": ["local"],
                    "prompt": "Trigger failing dispatch.",
                    "timeout_seconds": 60,
                    "wait": True,
                },
            )
            fail_view = fail_resp["result"]
            assert fail_view["status"] == "FAILED", fail_view
            assert fail_view.get("error"), fail_view
            assert openai_secret not in json.dumps(fail_view, default=str), fail_view
            fail_spool = daemon.home / "spool" / fail_view["attempt_id"]
            assert (fail_spool / "adapter-outcome.json").is_file(), list(fail_spool.iterdir())
            cap_after_fail = _ipc(
                daemon.home,
                "resources.candidates",
                {"scope_id": scope, "role": "review", "config_groups": ["local"]},
            )["capacity_by_group"]["local"]
            assert cap_after_fail["available_for_admission"] == 2, cap_after_fail
        finally:
            daemon.close()


def test_r87_3_auxiliary_concurrency_accounting_wait_false_wakeup_and_no_dag_pollution(tmp_path, monkeypatch):
    """Verify `auxiliary=True` quota accounting (`maxConcurrent`/`hostReserve`), `wait=False` + wakeup, and zero DAG pollution."""
    bin_dir = tmp_path / "bin-r87-conc"
    codex_log = tmp_path / "codex-r87-conc.jsonl"
    conc_log = tmp_path / "codex-r87-concurrency.jsonl"
    scenario_file = tmp_path / "codex-r87-conc-scenario.json"
    started_marker = tmp_path / "slow-aux.started"
    gate_file = tmp_path / "slow-aux.release"
    _write_fake_codex_binary(
        bin_dir,
        log_path=codex_log,
        scenario_path=scenario_file,
        concurrency_log=conc_log,
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    repo, _ = _init_git_workspace(tmp_path / "repo-r87-conc")
    res_file = tmp_path / "res-r87-conc.json"
    # maxConcurrent=2 with hostReserve=1 => effective_cap=1 (tests both fields!).
    res_file.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "local": {
                        "maxConcurrent": 2,
                        "hostReserve": 1,
                        "pool": {
                            "review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-v030-conc-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), repo, res_file)
        try:
            daemon.start()
            scope = "r87-conc"
            _register_daemon_project(daemon, repo, scope=scope, observe_harnesses=("codex",))

            brief_before = _ipc(daemon.home, "project.brief", {"scope_id": scope})
            task_ids_before = [item["task_id"] for item in brief_before["tasks"]]
            assert task_ids_before == ["work"], brief_before

            scenario_file.write_text(
                json.dumps(
                    {
                        "tag": "aux-1",
                        "thread_id": "thr-r87-slow-01",
                        "started_marker": str(started_marker),
                        "gate_file": str(gate_file),
                        "response_text": "Async review complete.",
                    }
                ),
                encoding="utf-8",
            )

            sig_1 = tmp_path / "sig-aux-1.json"
            t0 = time.monotonic()
            resp1 = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "hd-async-1",
                    "purpose": "cross_review",
                    "config_groups": ["local"],
                    "prompt": "Slow async cross review.",
                    "wait": False,
                    "callback": {"harness": "file_signal", "signal_path": str(sig_1)},
                    "notify_on": "wave_terminal",
                },
            )
            assert time.monotonic() - t0 < 5.0, "wait=False must return immediately without blocking on completion"
            view1 = resp1["result"]
            disp1_id = view1["dispatch_id"]
            att1_id = view1["attempt_id"]
            assert view1["status"] in {"RUNNING", "STARTING", "QUEUED"}, view1
            assert view1["selected_option"]["config_group"] == "local", view1

            # Wait until fake `codex` process is genuinely executing inside Runner.
            deadline = time.monotonic() + POLL_DEADLINE_SECONDS
            while not started_marker.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert started_marker.exists(), "Slow auxiliary harness did not start in time"

            # Wait for daemon reconcile to observe `RUNNING` + live_progress from `progress.json`.
            live_view = _poll_harness_status(
                daemon.home,
                scope,
                disp1_id,
                lambda v: v.get("status") == "RUNNING" and isinstance(v.get("live_progress"), dict),
            )
            assert live_view["live_progress"].get("adapter") == "codex_exec", live_view
            assert live_view["live_progress"].get("conversation_id") == "thr-r87-slow-01", live_view

            # Verify live Runner spool artifacts (`heartbeat.json` + `progress.json`) while active.
            aux_spool = daemon.home / "spool" / att1_id
            hb_deadline = time.monotonic() + 5.0
            while not (aux_spool / "heartbeat.json").is_file() and time.monotonic() < hb_deadline:
                time.sleep(0.05)
            assert (aux_spool / "heartbeat.json").is_file(), list(aux_spool.iterdir())
            assert (aux_spool / "progress.json").is_file(), list(aux_spool.iterdir())

            # Verify real attempt metadata (`auxiliary=True`, `dispatch_id`, `task_id=None`).
            proj_status = _ipc(daemon.home, "project.status", {"scope_id": scope})
            aux_attempt = next((a for a in proj_status["attempts"] if a["attempt_id"] == att1_id), None)
            assert aux_attempt is not None, proj_status["attempts"]
            assert aux_attempt.get("auxiliary") is True, aux_attempt
            assert aux_attempt.get("dispatch_id") == disp1_id, aux_attempt
            assert aux_attempt.get("task_id") is None, aux_attempt

            # Verify unified resource pool counts the auxiliary attempt against `effective_cap == 1`.
            cand_cap = _ipc(
                daemon.home,
                "resources.candidates",
                {"scope_id": scope, "role": "test", "config_groups": ["local"]},
            )["capacity_by_group"]["local"]
            assert cand_cap["effective_cap"] == 1, cand_cap
            assert cand_cap["available_for_admission"] == 0, cand_cap

            overview = _ipc(daemon.home, "resources.overview", {"scope_id": "authority"})
            assert overview["groups"]["local"]["effective_cap"] == 1, overview["groups"]["local"]
            assert overview["groups"]["local"]["available_for_admission"] == 0, overview["groups"]["local"]

            # Verify `project.brief["tasks"]` is completely unpolluted while auxiliary attempt is active.
            brief_mid = _ipc(daemon.home, "project.brief", {"scope_id": scope})
            assert [item["task_id"] for item in brief_mid["tasks"]] == task_ids_before, brief_mid["tasks"]
            assert brief_mid["tasks"][0]["state"] == "READY", brief_mid["tasks"]

            # While slot is occupied, a task `task.dispatch` MUST queue (`QUEUED`), NOT admit concurrently!
            queued_task_disp = _ipc(
                daemon.home,
                "task.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "td-while-aux-running",
                    "task_id": "work",
                    "expected_revision": 1,
                    "config_groups": ["local"],
                },
            )["result"]
            assert queued_task_disp["dispatch_state"] == "QUEUED", queued_task_disp
            assert queued_task_disp["attempt"]["state"] == "QUEUED", queued_task_disp
            # Cancel queued task attempt so `"work"` returns to READY for the wave coexistence check later.
            _ipc(
                daemon.home,
                "subagent.cancel",
                {
                    "scope_id": scope,
                    "request_id": "cancel-queued-work",
                    "attempt_id": queued_task_disp["attempt_id"],
                    "expected_revision": queued_task_disp["attempt"]["revision"],
                },
            )

            # A concurrent second `harness.dispatch` (`wait=False`, `notify_on="none"`) MUST either queue
            # without starting concurrently OR fail with capacity exhaustion.
            sig_2 = tmp_path / "sig-aux-2.json"
            disp2_id: str | None = None
            try:
                resp2 = _ipc(
                    daemon.home,
                    "harness.dispatch",
                    {
                        "scope_id": scope,
                        "request_id": "hd-async-2",
                        "purpose": "analysis",
                        "config_groups": ["local"],
                        "prompt": "Second dispatch while slot full.",
                        "wait": False,
                        "callback": {"harness": "file_signal", "signal_path": str(sig_2)},
                        "notify_on": "none",
                    },
                )
            except DeliveryError as cap_err:
                assert cap_err.code in {
                    "RESOURCE_CAPACITY_FULL", "SLOT_UNAVAILABLE", "RESOURCE_UNAVAILABLE",
                }, cap_err.as_dict()
            else:
                disp2_id = resp2["result"]["dispatch_id"]
                assert resp2["result"]["status"] == "QUEUED", resp2["result"]
                time.sleep(0.35)
                events_while_locked = _read_jsonl(conc_log)
                assert sum(1 for e in events_while_locked if e["event"] == "enter") == 1, events_while_locked
                assert sum(1 for e in events_while_locked if e["event"] == "exit") == 0, events_while_locked

            # Release gate so auxiliary dispatch #1 completes and fires `file_signal` wakeup.
            gate_file.write_text("release", encoding="utf-8")
            done1 = _poll_harness_status(
                daemon.home,
                scope,
                disp1_id,
                lambda v: v.get("status") in TERMINAL_DISPATCH_STATES
                and isinstance(v.get("wakeup_receipt"), dict)
                and v["wakeup_receipt"].get("status") not in {None, "DISPATCHING"},
            )
            assert done1["status"] == "SUCCEEDED", done1
            assert recovery._sha(done1.get("output_ref")), done1
            assert "Async review complete." in (done1.get("output_excerpt") or ""), done1
            assert done1["wakeup_receipt"]["status"] == "DELIVERED", done1
            assert done1["wakeup_receipt"]["delivered"] is True, done1
            assert sig_1.is_file(), "file_signal callback must be written on terminal SUCCEEDED"
            sig_1_payload = json.loads(sig_1.read_text(encoding="utf-8"))
            assert disp1_id in json.dumps(sig_1_payload, ensure_ascii=False), sig_1_payload

            # Verify `notify_on="none"` skips callback (`SKIPPED`, zero signal file).
            if disp2_id is None:
                scenario_file.write_text(
                    json.dumps(
                        {
                            "tag": "aux-2",
                            "thread_id": "thr-r87-none-02",
                            "response_text": "Notify-none analysis complete.",
                        }
                    ),
                    encoding="utf-8",
                )
                resp2_after = _ipc(
                    daemon.home,
                    "harness.dispatch",
                    {
                        "scope_id": scope,
                        "request_id": "hd-async-2-after",
                        "purpose": "analysis",
                        "config_groups": ["local"],
                        "prompt": "Run notify_on=none dispatch.",
                        "wait": False,
                        "callback": {"harness": "file_signal", "signal_path": str(sig_2)},
                        "notify_on": "none",
                    },
                )
                disp2_id = resp2_after["result"]["dispatch_id"]

            done2 = _poll_harness_status(
                daemon.home,
                scope,
                disp2_id,
                lambda v: v.get("status") in TERMINAL_DISPATCH_STATES
                and isinstance(v.get("wakeup_receipt"), dict)
                and v["wakeup_receipt"].get("status") not in {None, "DISPATCHING"},
            )
            assert done2["status"] == "SUCCEEDED", done2
            assert done2["wakeup_receipt"]["status"] == "SKIPPED", done2
            assert done2["wakeup_receipt"]["delivered"] is False, done2
            assert not sig_2.exists(), "notify_on='none' must never invoke callback"

            # Verify strict mutual exclusion in concurrency trace (max active processes == 1).
            active = 0
            peak = 0
            for item in _read_jsonl(conc_log):
                active += 1 if item["event"] == "enter" else -1
                peak = max(peak, active)
            assert peak == 1, _read_jsonl(conc_log)

            # Verify slot released, `project.brief["tasks"]` unpolluted, and `wave.start` works cleanly
            # with historical `auxiliary=True` (`task_id=None`) attempts in SQLite.
            cap_end = _ipc(
                daemon.home,
                "resources.candidates",
                {"scope_id": scope, "role": "test", "config_groups": ["local"]},
            )["capacity_by_group"]["local"]
            assert cap_end["available_for_admission"] == 1, cap_end

            brief_after = _ipc(daemon.home, "project.brief", {"scope_id": scope})
            assert [item["task_id"] for item in brief_after["tasks"]] == task_ids_before, brief_after["tasks"]
            assert brief_after["tasks"][0]["state"] == "READY", brief_after["tasks"]

            scenario_file.write_text(
                json.dumps({"tag": "wave-work", "thread_id": "thr-wave-01", "response_text": "Wave work done."}),
                encoding="utf-8",
            )
            wave = _ipc(
                daemon.home,
                "wave.start",
                {
                    "scope_id": scope,
                    "request_id": "ws-after-aux",
                    "config_groups": ["local"],
                    "task_ids": ["work"],
                    "auto_verify": False,
                },
            )["result"]
            wave_deadline = time.monotonic() + POLL_DEADLINE_SECONDS
            wave_done = None
            while time.monotonic() < wave_deadline:
                wstatus = _ipc(daemon.home, "wave.status", {"scope_id": scope, "wave_job_id": wave["wave_job_id"]})
                if wstatus["status"] in {"COMPLETED", "FAILED"}:
                    wave_done = wstatus
                    break
                time.sleep(0.05)
            assert wave_done is not None and wave_done["status"] == "COMPLETED", wave_done
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R88.1: Safe Adapter Flag Synthesis & Read-Only Attachments
# =============================================================================


def test_r88_1_safe_adapter_flag_synthesis_and_readonly_attachments_e2e(tmp_path, monkeypatch):
    """Verify fail-closed flag injection rejection & real Runner read-only attachment flags across codex/agy/dsh."""
    # 1) Direct fail-closed rejection of leading `-` / NUL / newline in `model`/`effort` on `resolve_cli_invocation`.
    for adapter in ("codex_exec", "codex_app_server", "agy_exec", "dsh_headless"):
        for bad_model, bad_effort in (
            ("--dangerously-skip-permissions", "medium"),
            ("-s", "medium"),
            ("gpt-6-astra\n--evil", "medium"),
            ("gpt-6-astra\x00", "medium"),
            ("gpt-6-astra", "-x"),
            ("gpt-6-astra", "--sandbox"),
            ("gpt-6-astra", "high\n--bad"),
            ("gpt-6-astra", "high\x00"),
        ):
            with pytest.raises(DeliveryError) as err:
                cli_harnesses.resolve_cli_invocation(
                    {"mode": "cli", "adapter": adapter},
                    requested_model=bad_model,
                    requested_effort=bad_effort,
                )
            assert err.value.code in {"INPUT_INVALID", "LAUNCH_PLAN_INVALID"}, (
                adapter, bad_model, bad_effort, err.value.as_dict(),
            )

    # If `build_managed_invocation_args` is exposed, also exercise its fail-closed flag-injection guard directly.
    builder = getattr(cli_harnesses, "build_managed_invocation_args", None)
    if callable(builder):
        sig = inspect.signature(builder)
        sample_workspace = str(tmp_path)
        sample_png = tmp_path / "helper-shot.png"
        sample_png.write_bytes(TINY_PNG_BYTES)
        for bad_kwargs in (
            {"model": "--dangerously-skip-permissions", "effort": "medium"},
            {"model": "gpt-6-astra", "effort": "-x"},
            {"model": "gpt\n--evil", "effort": "medium"},
        ):
            call_kwargs: dict[str, object] = {}
            for pname in sig.parameters:
                if pname == "adapter":
                    call_kwargs[pname] = "codex_exec"
                elif pname == "binary":
                    call_kwargs[pname] = "codex"
                elif pname == "model":
                    call_kwargs[pname] = bad_kwargs["model"]
                elif pname == "effort":
                    call_kwargs[pname] = bad_kwargs["effort"]
                elif pname == "workspace":
                    call_kwargs[pname] = sample_workspace
                elif pname == "prompt":
                    call_kwargs[pname] = "Inspect shot."
                elif pname == "sandbox_mode":
                    call_kwargs[pname] = "read_only"
                elif pname == "readonly":
                    call_kwargs[pname] = True
                elif pname in {"attachments", "attachment_paths"}:
                    call_kwargs[pname] = [str(sample_png)]
            with pytest.raises((DeliveryError, ValueError)):
                builder(**call_kwargs)
        valid_kwargs = {
            "adapter": "codex_exec",
            "binary": "codex",
            "model": "gpt-6-astra",
            "effort": "medium",
            "workspace": sample_workspace,
            "prompt": "Inspect shot.",
            "sandbox_mode": "read_only",
            "attachment_paths": [str(sample_png)],
        }
        valid_args = builder(**{k: v for k, v in valid_kwargs.items() if k in sig.parameters})
        assert "--skip-git-repo-check" in valid_args, valid_args
        write_kwargs = {**valid_kwargs, "sandbox_mode": "workspace_write"}
        with pytest.raises((DeliveryError, ValueError)):
            builder(**{k: v for k, v in write_kwargs.items() if k in sig.parameters})
        assert cli_harnesses._select_final_codex_message([("commentary", "only commentary")]) is None

        # Verify app-server anonymous-to-identified commentary reconciliation & pre-tool commentary drop.
        anon_to_id = cli_harnesses._AppServerMessageCollector()
        anon_to_id.observe("item/agentMessage/delta", {"delta": "Inspecting..."})
        anon_to_id.observe(
            "item/completed",
            {"item": {"id": "m1", "type": "agentMessage", "phase": "commentary", "text": ""}},
        )
        assert anon_to_id.final_text() is None

        pre_tool_only = cli_harnesses._AppServerMessageCollector()
        pre_tool_only.observe("item/agentMessage/delta", {"delta": "Checking workspace..."})
        pre_tool_only.observe("item/started", {"item": {"id": "cmd-1", "type": "commandExecution"}})
        pre_tool_only.observe("item/completed", {"item": {"id": "cmd-1", "type": "commandExecution"}})
        assert pre_tool_only.final_text() is None

        # Verify start-time phase is preserved across unphased completion (both identified and anonymous).
        started_phase = cli_harnesses._AppServerMessageCollector()
        started_phase.observe("item/started", {"item": {"id": "m-start", "type": "agent_message", "phase": "commentary"}})
        started_phase.observe("item/completed", {"item": {"id": "m-start", "type": "agent_message", "text": "Inspecting"}})
        assert started_phase.final_text() is None

        anon_started_phase = cli_harnesses._AppServerMessageCollector()
        anon_started_phase.observe("item/started", {"item": {"type": "agent_message", "phase": "commentary"}})
        anon_started_phase.observe("item/completed", {"item": {"type": "agent_message", "text": "Inspecting"}})
        assert anon_started_phase.final_text() is None

        # Verify anonymous delta superseded by an identified start never leaks commentary or pollutes final_answer.
        anon_then_id_commentary = cli_harnesses._AppServerMessageCollector()
        anon_then_id_commentary.observe("item/agentMessage/delta", {"delta": "Inspecting"})
        anon_then_id_commentary.observe("item/started", {"item": {"id": "m-next", "type": "agentMessage", "phase": "commentary"}})
        anon_then_id_commentary.observe("item/completed", {"item": {"id": "m-next", "type": "agentMessage", "text": ""}})
        assert anon_then_id_commentary.final_text() is None

        anon_then_id_final = cli_harnesses._AppServerMessageCollector()
        anon_then_id_final.observe("item/agentMessage/delta", {"delta": "Inspecting"})
        anon_then_id_final.observe("item/started", {"item": {"id": "m-final", "type": "agentMessage", "phase": "final_answer"}})
        anon_then_id_final.observe("item/agentMessage/delta", {"itemId": "m-final", "delta": '{"verdict":"PASS"}'})
        anon_then_id_final.observe("item/completed", {"item": {"id": "m-final", "type": "agentMessage", "text": ""}})
        assert anon_then_id_final.final_text() == '{"verdict":"PASS"}'

        # Verify DSH pre-tool commentary is discarded when no post-tool answer follows.
        dsh_commentary_only = "\n".join(
            json.dumps(ev)
            for ev in (
                {"type": "session", "sessionId": "dsh-s1"},
                {"type": "text", "sessionId": "dsh-s1", "text": "pre-tool commentary"},
                {"type": "tool_call", "sessionId": "dsh-s1"},
                {"type": "tool_result", "sessionId": "dsh-s1"},
                {"type": "text", "sessionId": "dsh-s1", "text": "   \n"},
                {"type": "final", "sessionId": "dsh-s1", "reason": {"kind": "completed"}},
            )
        ) + "\n"
        _, _, dsh_none_text = cli_harnesses._parse_dsh_headless_stream(dsh_commentary_only)
        assert dsh_none_text is None
        dsh_post_tool = "\n".join(
            json.dumps(ev)
            for ev in (
                {"type": "session", "sessionId": "dsh-s2"},
                {"type": "text", "sessionId": "dsh-s2", "text": "pre-tool commentary"},
                {"type": "tool_call", "sessionId": "dsh-s2"},
                {"type": "tool_result", "sessionId": "dsh-s2"},
                {"type": "text", "sessionId": "dsh-s2", "text": "post "},
                {"type": "text", "sessionId": "dsh-s2", "text": "answer"},
                {"type": "final", "sessionId": "dsh-s2", "reason": {"kind": "completed"}},
            )
        ) + "\n"
        _, _, dsh_final_text = cli_harnesses._parse_dsh_headless_stream(dsh_post_tool)
        assert dsh_final_text == "post answer", dsh_final_text

    # 2) Real `LocalDelivery` Runner E2E across `codex_exec`, `agy_exec`, and `dsh_headless`
    #    with real PNG attachment (`shots/desktop.png`), stored `input_refs`, and default role fallback!
    bin_dir = tmp_path / "bin-r88-1"
    codex_log = tmp_path / "r88-codex.jsonl"
    codex_scenario = tmp_path / "r88-codex-scenario.json"
    agy_log = tmp_path / "r88-agy.jsonl"
    dsh_log = tmp_path / "r88-dsh.jsonl"

    _write_fake_codex_binary(bin_dir, log_path=codex_log, scenario_path=codex_scenario)
    _write_fake_agy_binary(bin_dir, log_path=agy_log, response_text="AGY visual review PASS.")
    _write_fake_dsh_binary(bin_dir, log_path=dsh_log, response_text="DSH cross review PASS.")
    codex_scenario.write_text(
        json.dumps({"thread_id": "thr-r88-codex-01", "response_text": "CODEX visual review PASS."}),
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    repo, _ = _init_git_workspace(tmp_path / "repo-r88-1")
    png_rel = "shots/desktop.png"
    png_path = repo / png_rel
    png_path.parent.mkdir(parents=True, exist_ok=True)
    png_path.write_bytes(TINY_PNG_BYTES)

    res_file = tmp_path / "res-r88-1.json"
    res_file.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    # Group `codex-vr` has `visual_review` configured directly.
                    "codex-vr": {
                        "maxConcurrent": 2,
                        "pool": {
                            "visual_review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                        },
                    },
                    # Group `agy-fb` has ONLY `review` (no `visual_review`) -> exercises `visual_review` -> `review` fallback!
                    "agy-fb": {
                        "maxConcurrent": 2,
                        "pool": {
                            "review": [{"model": "gemini-4-neon", "effort": "high", "harness": "agy"}],
                        },
                    },
                    # Group `dsh-fb` has ONLY `test` (no `review`) -> exercises `cross_review` -> `test` fallback!
                    "dsh-fb": {
                        "maxConcurrent": 2,
                        "pool": {
                            "test": [{"model": "dsh-reviewer", "effort": "medium", "harness": "dsh"}],
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-v030-r88-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), repo, res_file)
        try:
            daemon.start()
            scope = "r88-adapters"
            _register_daemon_project(daemon, repo, scope=scope, observe_harnesses=("codex", "agy", "dsh"))

            sentinel_text = "INPUT-REF-SENTINEL-R88-CHECKLIST-42"
            input_ref = _ipc(
                daemon.home,
                "object.put",
                {"scope_id": scope, "request_id": "put-r88-input", "content": sentinel_text},
            )["result"]["object_ref"]

            # 2a) `codex_exec` with read-only image attachment & `input_refs`.
            codex_res = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "r88-codex-1",
                    "purpose": "visual_review",
                    "config_groups": ["codex-vr"],
                    "prompt": "Inspect desktop screenshot for layout issues.",
                    "input_refs": [input_ref],
                    "attachment_relpaths": [png_rel],
                    "wait": True,
                },
            )["result"]
            assert codex_res["status"] == "SUCCEEDED", codex_res
            codex_calls = _read_jsonl(codex_log)
            assert len(codex_calls) == 1, codex_calls
            c_argv = codex_calls[0]["argv"]
            assert "exec" in c_argv, c_argv
            assert "--skip-git-repo-check" in c_argv, c_argv
            c_sandboxes = _flag_values(c_argv, ("-s", "--sandbox"))
            assert c_sandboxes == ["read-only"], c_argv
            assert "workspace-write" not in c_argv and "danger-full-access" not in c_argv, c_argv
            assert "--dangerously-bypass-approvals-and-sandbox" not in c_argv, c_argv
            c_images = _flag_values(c_argv, ("-i", "--image"))
            staged_root = (daemon.home / "spool" / codex_res["attempt_id"] / "attachments").resolve()
            assert len(c_images) == 1, (c_images, c_argv)
            staged_img = Path(c_images[0]).resolve()
            assert staged_img.is_relative_to(staged_root), (staged_img, staged_root)
            assert staged_img.read_bytes() == TINY_PNG_BYTES
            c_prompt = codex_calls[0]["stdin"] if c_argv[-1] == "-" else c_argv[-1]
            assert sentinel_text in c_prompt and png_rel in c_prompt, c_prompt

            # 2b) `agy_exec` with read-only image attachment & `visual_review` -> `review` role fallback.
            agy_res = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "r88-agy-1",
                    "purpose": "visual_review",
                    "config_groups": ["agy-fb"],
                    "prompt": "Inspect desktop screenshot with agy.",
                    "input_refs": [input_ref],
                    "attachment_relpaths": [png_rel],
                    "wait": True,
                },
            )["result"]
            assert agy_res["status"] == "SUCCEEDED", agy_res
            agy_calls = _read_jsonl(agy_log)
            assert len(agy_calls) == 1, agy_calls
            a_argv = agy_calls[0]["argv"]
            assert _flag_values(a_argv, ("--mode",)) == ["plan"], a_argv
            assert "--sandbox" in a_argv, a_argv
            assert "--dangerously-skip-permissions" not in a_argv, a_argv
            a_add_dirs = _flag_values(a_argv, ("--add-dir",))
            agy_staged_root = (daemon.home / "spool" / agy_res["attempt_id"] / "attachments").resolve()
            assert any(Path(d).resolve() == agy_staged_root for d in a_add_dirs), (a_add_dirs, agy_staged_root)
            a_prompts = _flag_values(a_argv, ("-p", "--prompt"))
            assert a_prompts and sentinel_text in a_prompts[-1] and png_rel in a_prompts[-1], a_argv

            # 2c) `dsh_headless` with read-only attachment & `cross_review` -> `test` role fallback.
            dsh_res = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "r88-dsh-1",
                    "purpose": "cross_review",
                    "config_groups": ["dsh-fb"],
                    "prompt": "Review screenshot and checklist with dsh.",
                    "input_refs": [input_ref],
                    "attachment_relpaths": [png_rel],
                    "wait": True,
                },
            )["result"]
            assert dsh_res["status"] == "SUCCEEDED", dsh_res
            assert "DSH cross review PASS." in dsh_res["output_excerpt"], dsh_res
            assert "DSH_PRE_TOOL_COMMENTARY_EXCLUDED" not in dsh_res["output_excerpt"], dsh_res
            dsh_calls = _read_jsonl(dsh_log)
            assert len(dsh_calls) == 1, dsh_calls
            d_argv = dsh_calls[0]["argv"]
            assert _flag_values(d_argv, ("--profile",)) == ["headless"], d_argv
            assert "--json" in d_argv, d_argv
            assert _flag_values(d_argv, ("--permission-mode",)) == ["read-only"], d_argv
            assert _flag_values(d_argv, ("--approval-policy",)) == ["never"], d_argv
            assert "workspace-write" not in d_argv, d_argv
            d_add_dirs = _flag_values(d_argv, ("--add-dir",))
            dsh_staged_root = (daemon.home / "spool" / dsh_res["attempt_id"] / "attachments").resolve()
            assert any(Path(d).resolve() == dsh_staged_root for d in d_add_dirs), (d_add_dirs, dsh_staged_root)
            d_prompt = d_argv[-1]
            assert sentinel_text in d_prompt and png_rel in d_prompt, d_prompt
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R88.2: `task.dispatch` `invocation` Allowlist Hardening & Opt-In
# =============================================================================


def test_r88_2_task_dispatch_invocation_allowlist_and_opt_in_compatibility(tmp_path):
    """Verify `task.dispatch` CLI `invocation` allowlist default rejection, policy opt-in, and `subagent.reserve` compatibility."""
    # 1) Default project (`policy={}`): reject raw `argv`, unknown keys, and unknown adapters with `LAUNCH_PLAN_INVALID`.
    core, _, _, _, _, leader = _setup_controller_project(tmp_path, scope="inv-default", policy={})
    try:
        bad_invocations = [
            {"mode": "cli", "argv": ["echo", "hi"]},
            {"mode": "cli", "adapter": "codex_exec", "extra_flags": ["--yolo"]},
            {"mode": "cli", "adapter": "codex_exec", "raw_command": "id"},
            {"mode": "cli", "adapter": "codex_exec", "command": ["echo", "no"]},
            {"mode": "cli", "adapter": "stdio_file", "harness_family": "stdio", "command": [sys.executable, "-c", "pass"]},
            {"mode": "cli", "adapter": "codex_exec", "argv": ["codex", "exec"]},
            {"mode": "cli", "adapter": "codex_exec", "binary": sys.executable, "harness_family": "codex"},
            {"mode": "cli", "adapter": "nonexistent_adapter"},
        ]
        for idx, bad_inv in enumerate(bad_invocations, start=1):
            with pytest.raises(DeliveryError) as err:
                core.execute(
                    "task.dispatch",
                    {
                        "scope_id": "inv-default",
                        "request_id": f"td-bad-{idx}",
                        "task_id": "work",
                        "expected_revision": 1,
                        "config_groups": ["local"],
                        "invocation": bad_inv,
                    },
                    leader,
                )
            assert err.value.code == "LAUNCH_PLAN_INVALID", (bad_inv, err.value.as_dict())

        assert core.store.find("inv-default", "attempt") == []
        assert core.store.find("inv-default", "chain") == []

        # Low-level `subagent.reserve` with raw `argv` MUST continue to work without policy opt-in.
        cands = core.execute(
            "resources.candidates",
            {"scope_id": "inv-default", "role": "test", "config_groups": ["local"]},
            leader,
        )["candidates"]
        opt = cands[0]
        chain = core.execute(
            "subagent.plan_chain",
            {
                "scope_id": "inv-default",
                "request_id": "chain-raw-reserve",
                "task_id": "work",
                "expected_revision": 1,
                "config_groups": ["local"],
                "ordered_option_ids": [opt["option_id"]],
                "selection_reason": "Verify low-level subagent.reserve raw argv compatibility.",
            },
            leader,
        )["result"]
        raw_argv = [sys.executable, "-c", "print('low-level reserve ok')"]
        reserved = core.execute(
            "subagent.reserve",
            {
                "scope_id": "inv-default",
                "request_id": "reserve-raw-argv",
                "task_id": "work",
                "expected_revision": 1,
                "chain_id": chain["chain_id"],
                "invocation": {"mode": "cli", "argv": raw_argv, "harness_family": "codex"},
                "requested_model": opt["entry"]["model"],
                "requested_effort": opt["entry"]["effort"],
            },
            leader,
        )["result"]
        assert reserved["state"] == "RESERVED", reserved
        assert reserved["invocation"]["argv"] == raw_argv, reserved
    finally:
        core.close()

    # 2) Valid managed adapter in `task.dispatch` continues to succeed on default `policy={}`.
    core_ok, _, _, _, _, leader_ok = _setup_controller_project(tmp_path, scope="inv-managed", policy={})
    try:
        managed_disp = core_ok.execute(
            "task.dispatch",
            {
                "scope_id": "inv-managed",
                "request_id": "td-managed-ok",
                "task_id": "work",
                "expected_revision": 1,
                "config_groups": ["local"],
                "invocation": {"mode": "cli", "adapter": "codex_exec", "harness_family": "codex"},
            },
            leader_ok,
        )["result"]
        assert managed_disp["dispatch_state"] == "STARTING", managed_disp
        assert managed_disp["attempt"]["invocation"]["adapter"] == "codex_exec", managed_disp
    finally:
        core_ok.close()

    # 3) Explicit opt-in `policy={"allow_raw_cli_invocation": True}` permits raw `argv` in `task.dispatch`.
    core_optin, _, _, _, _, leader_optin = _setup_controller_project(
        tmp_path,
        scope="inv-optin",
        policy={"allow_raw_cli_invocation": True},
    )
    try:
        optin_argv = [sys.executable, "-c", "print('opt-in raw cli ok')"]
        optin_disp = core_optin.execute(
            "task.dispatch",
            {
                "scope_id": "inv-optin",
                "request_id": "td-optin-raw",
                "task_id": "work",
                "expected_revision": 1,
                "config_groups": ["local"],
                "invocation": {"mode": "cli", "argv": optin_argv, "harness_family": "codex"},
            },
            leader_optin,
        )["result"]
        assert optin_disp["dispatch_state"] == "STARTING", optin_disp
        assert optin_disp["attempt"]["invocation"]["argv"] == optin_argv, optin_disp
    finally:
        core_optin.close()

    # 4) Frozen M3 exception: `operator` with `adapter="stdio_file", harness_family="stdio", command=[...]` is permitted
    #    on default `policy={}`, while `operator` with `command` on `codex_exec` is still rejected.
    core_op, _, _, _, operator_op, _ = _setup_controller_project(
        tmp_path,
        scope="inv-stdio-op",
        policy={},
        groups={
            "local": {
                "maxConcurrent": 2,
                "pool": {
                    "test": [{"model": "stdio-model", "effort": "medium", "harness": "stdio"}],
                },
            }
        },
        observe_harnesses=("stdio",),
    )
    try:
        with pytest.raises(DeliveryError) as err_op_bad:
            core_op.execute(
                "task.dispatch",
                {
                    "scope_id": "inv-stdio-op",
                    "request_id": "td-op-codex-cmd",
                    "task_id": "work",
                    "expected_revision": 1,
                    "config_groups": ["local"],
                    "invocation": {"mode": "cli", "adapter": "codex_exec", "command": [sys.executable, "-c", "pass"]},
                },
                operator_op,
            )
        assert err_op_bad.value.code == "LAUNCH_PLAN_INVALID", err_op_bad.value.as_dict()
        stdio_disp = core_op.execute(
            "task.dispatch",
            {
                "scope_id": "inv-stdio-op",
                "request_id": "td-op-stdio-ok",
                "task_id": "work",
                "expected_revision": 1,
                "config_groups": ["local"],
                "invocation": {
                    "mode": "cli",
                    "adapter": "stdio_file",
                    "harness_family": "stdio",
                    "command": [sys.executable, "-c", "pass"],
                },
            },
            operator_op,
        )["result"]
        assert stdio_disp["dispatch_state"] == "STARTING", stdio_disp
        assert stdio_disp["attempt"]["invocation"]["adapter"] == "stdio_file", stdio_disp
    finally:
        core_op.close()


    # 5) Local non-delegated `operator` may pass an existing executable absolute `binary` path for a managed adapter
    #    (preserving frozen M8/M11 CLI tests while keeping `leader`/delegated callers blocked).
    core_bin, _, _, _, operator_bin, _ = _setup_controller_project(tmp_path, scope="inv-op-binary", policy={})
    try:
        op_bin_disp = core_bin.execute(
            "task.dispatch",
            {
                "scope_id": "inv-op-binary",
                "request_id": "td-op-binary-ok",
                "task_id": "work",
                "expected_revision": 1,
                "config_groups": ["local"],
                "invocation": {
                    "mode": "cli",
                    "adapter": "codex_exec",
                    "binary": sys.executable,
                    "harness_family": "codex",
                },
            },
            operator_bin,
        )["result"]
        assert op_bin_disp["dispatch_state"] == "STARTING", op_bin_disp
        assert op_bin_disp["attempt"]["invocation"]["binary"] == sys.executable, op_bin_disp
    finally:
        core_bin.close()


def test_r87_r88_codex_app_server_auxiliary_toctou_timeout_and_verification_isolation(tmp_path, monkeypatch):
    """Cover `codex_app_server` auxiliary JSON-RPC, attachment TOCTOU staging, real timeout, and verification isolation."""
    repo = tmp_path / "repo-extra"
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    commit_files(
        repo,
        {
            "package.json": json.dumps({"name": "extra", "version": "1.0.0", "type": "module"}) + "\n",
            "src/app.mjs": "export const value = 1;\n",
            "tests/app.test.mjs": "import test from 'node:test'; import assert from 'node:assert/strict'; import { value } from '../src/app.mjs'; test('ok', () => assert.equal(value, 1));\n",
        },
    )
    shot_rel = "shots/ui.png"
    shot_path = repo / shot_rel
    shot_path.parent.mkdir(parents=True, exist_ok=True)
    shot_path.write_bytes(TINY_PNG_BYTES)
    outside_secret = tmp_path / "outside-secret.txt"
    outside_secret.write_text("OUTSIDE-TOCTOU-SECRET-DO-NOT-READ", encoding="utf-8")

    bin_dir = tmp_path / "bin-extra"
    rpc_log = tmp_path / "app-server-aux.jsonl"
    block_pid_file = tmp_path / "blocking-child.pid"
    swap_gate_ready = tmp_path / "swap-ready.flag"
    swap_gate_go = tmp_path / "swap-go.flag"
    mode_file = tmp_path / "extra-mode.json"

    _make_executable(
        bin_dir / "codex",
        f"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.175.0")
    raise SystemExit(0)
if args in (["--help"], ["exec", "--help"]):
    print("exec --json --sandbox -C -m -i")
    raise SystemExit(0)

cfg = json.loads(Path({str(mode_file)!r}).read_text(encoding="utf-8"))
mode = cfg["mode"]
if mode == "block":
    Path({str(block_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
    time.sleep(60)
    raise SystemExit(0)

if mode == "toctou_read":
    img_path = args[args.index("-i") + 1]
    Path({str(swap_gate_ready)!r}).write_text("ready", encoding="utf-8")
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and not Path({str(swap_gate_go)!r}).exists():
        time.sleep(0.02)
    raw = Path(img_path).read_bytes()
    text = f"READ_BYTES_LEN={{len(raw)}} HAS_PNG={{raw[:4] == bytes([137, 80, 78, 71])}} HAS_SECRET={{b'OUTSIDE-TOCTOU-SECRET' in raw}}"
    print(json.dumps({{"type": "thread.started", "thread_id": "thr-toctou"}}), flush=True)
    print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": text}}}}), flush=True)
    print(json.dumps({{"type": "turn.completed"}}), flush=True)
    raise SystemExit(0)

assert "app-server" in args and "--stdio" in args, args
log_path = Path({str(rpc_log)!r})
for raw_line in sys.stdin:
    line = raw_line.strip()
    if not line:
        continue
    msg = json.loads(line)
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({{"msg": msg, "env_keys": sorted(os.environ.keys())}}) + "\\n")
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"userAgent": "mock/0.175"}}}}), flush=True)
    elif method == "initialized":
        continue
    elif method == "thread/start":
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"thread": {{"id": "thr-aux-cas-1"}}}}}}), flush=True)
    elif method == "turn/start":
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"turn": {{"id": "turn-aux-1", "status": "inProgress"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/completed", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"id": "msg-id-1", "type": "agentMessage", "phase": "commentary", "text": "IDENTIFIED_COMMENTARY_EXCLUDED"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "delta": "ANON_PRE_TOOL_DELTA"}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/started", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"id": "cmd-1", "type": "commandExecution"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/completed", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"id": "cmd-1", "type": "commandExecution"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/started", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"type": "agentMessage", "phase": "commentary"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "delta": "INTERMEDIATE_APP_SERVER_COMMENTARY"}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/completed", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"type": "agentMessage", "text": ""}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/completed", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"type": "agentMessage", "text": "UNPHASED_INTERMEDIATE_NOTE"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/started", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"type": "agentMessage", "phase": "final_answer"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "delta": "App-server auxiliary "}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/agentMessage/delta", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "delta": "verdict PASS / OK"}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/completed", "params": {{"threadId": "thr-aux-cas-1", "turnId": "turn-aux-1", "item": {{"type": "agentMessage"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "turn/completed", "params": {{"threadId": "thr-aux-cas-1", "turn": {{"id": "turn-aux-1", "status": "completed"}}}}}}), flush=True)
        break
raise SystemExit(0)
""",
    )

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-extra-secret-must-not-leak-999")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "csrf-extra-secret-must-not-leak-999")
    res_file = tmp_path / "extra-resources.json"
    res_file.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "cas": {
                        "maxConcurrent": 1,
                        "pool": {
                            "review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_app_server"}],
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_app_server"}],
                        },
                    },
                    "exec": {
                        "maxConcurrent": 1,
                        "pool": {
                            "review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-v030-extra-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), repo, res_file)
        try:
            daemon.start()
            scope = "extra-aux"
            _register_daemon_project(daemon, repo, scope=scope, observe_harnesses=("codex_app_server", "codex_exec"))

            # 1) `codex_app_server` auxiliary dispatch via JSON-RPC with staged image attachment
            mode_file.write_text(json.dumps({"mode": "app_server"}), encoding="utf-8")
            cas_res = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "aux-cas-1",
                    "purpose": "visual_review",
                    "config_groups": ["cas"],
                    "prompt": "Review screenshot over app-server.",
                    "attachment_relpaths": [shot_rel],
                    "wait": True,
                },
            )["result"]
            assert cas_res["status"] == "SUCCEEDED", cas_res
            assert "App-server auxiliary verdict PASS / OK" in cas_res["output_excerpt"], cas_res
            for excluded in (
                "IDENTIFIED_COMMENTARY_EXCLUDED",
                "ANON_PRE_TOOL_DELTA",
                "INTERMEDIATE_APP_SERVER_COMMENTARY",
                "UNPHASED_INTERMEDIATE_NOTE",
            ):
                assert excluded not in cas_res["output_excerpt"], (excluded, cas_res)
            rpc_entries = _read_jsonl(rpc_log)
            for entry in rpc_entries:
                for forbidden in ("COCO_TOKEN", "OPENAI_API_KEY", "ANTIGRAVITY_CSRF_TOKEN", "COCO_RUNNER_REDACTIONS"):
                    assert forbidden not in entry["env_keys"], entry
            ts_req = next(e["msg"] for e in rpc_entries if e["msg"].get("method") == "thread/start")
            assert ts_req["params"]["sandbox"] == "read-only", ts_req
            assert ts_req["params"]["approvalPolicy"] == "never", ts_req
            turn_req = next(e["msg"] for e in rpc_entries if e["msg"].get("method") == "turn/start")
            img_inputs = [item for item in turn_req["params"]["input"] if item.get("type") == "localImage"]
            assert len(img_inputs) == 1, turn_req
            cas_staged_root = (daemon.home / "spool" / cas_res["attempt_id"] / "attachments").resolve()
            assert Path(img_inputs[0]["path"]).resolve().is_relative_to(cas_staged_root), img_inputs
            stored_cas = _ipc(daemon.home, "object.get", {"scope_id": scope, "object_ref": cas_res["output_ref"]})
            assert recovery._portable_object([scope], stored_cas["content"].encode("utf-8"), "evidence") is True
            for excluded in (
                "IDENTIFIED_COMMENTARY_EXCLUDED",
                "ANON_PRE_TOOL_DELTA",
                "INTERMEDIATE_APP_SERVER_COMMENTARY",
                "UNPHASED_INTERMEDIATE_NOTE",
            ):
                assert excluded not in stored_cas["content"], (excluded, stored_cas)

            # 2) Post-staging symlink swap TOCTOU: child consumes immutable staged snapshot, NEVER outside secret!
            mode_file.write_text(json.dumps({"mode": "toctou_read"}), encoding="utf-8")
            toctou_async = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "aux-toctou-1",
                    "purpose": "visual_review",
                    "config_groups": ["exec"],
                    "prompt": "Read staged screenshot.",
                    "attachment_relpaths": [shot_rel],
                    "wait": False,
                },
            )["result"]
            deadline = time.monotonic() + POLL_DEADLINE_SECONDS
            while time.monotonic() < deadline and not swap_gate_ready.exists():
                time.sleep(0.02)
            assert swap_gate_ready.exists(), "Child did not reach TOCTOU swap gate"
            shot_path.unlink()
            shot_path.symlink_to(outside_secret)
            swap_gate_go.write_text("go", encoding="utf-8")
            deadline = time.monotonic() + POLL_DEADLINE_SECONDS
            while time.monotonic() < deadline:
                st = _ipc(daemon.home, "harness.status", {"scope_id": scope, "dispatch_id": toctou_async["dispatch_id"]})
                if st["status"] in TERMINAL_DISPATCH_STATES:
                    break
                time.sleep(0.05)
            assert st["status"] == "SUCCEEDED", st
            assert "HAS_PNG=True" in st["output_excerpt"] and "HAS_SECRET=False" in st["output_excerpt"], st
            shot_path.unlink()
            shot_path.write_bytes(TINY_PNG_BYTES)

            # 3) Real blocking-child `wait=True` timeout returns confirmed terminal FAILED (`EXECUTION_TIMEOUT`), kills child, frees slot
            mode_file.write_text(json.dumps({"mode": "block"}), encoding="utf-8")
            timed_out = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "aux-timeout-1",
                    "purpose": "cross_review",
                    "config_groups": ["exec"],
                    "prompt": "Block past timeout.",
                    "timeout_seconds": 10,
                    "wait": True,
                },
            )["result"]
            assert timed_out["status"] == "FAILED", timed_out
            assert timed_out.get("error") == "EXECUTION_TIMEOUT", timed_out
            if block_pid_file.exists():
                blocked_pid = int(block_pid_file.read_text(encoding="utf-8").strip())
                with pytest.raises(ProcessLookupError):
                    os.kill(blocked_pid, 0)
            cands_after = _ipc(daemon.home, "resources.candidates", {"scope_id": scope, "role": "review", "config_groups": ["exec"]})
            assert cands_after["capacity_by_group"]["exec"]["available_for_admission"] == 1, cands_after

            # 4) Auxiliary isolation from `verification.local` & `candidate.freeze_local`:
            #    auxiliary success CANNOT satisfy missing task evidence.
            with pytest.raises(DeliveryError) as err_verif:
                _ipc(
                    daemon.home,
                    "verification.local",
                    {
                        "scope_id": scope,
                        "request_id": "verif-missing-output",
                        "test_task_id": "work",
                        "develop_task_ids": ["work"],
                        "test_runner": "node_test",
                    },
                )
            assert err_verif.value.code == "DEPENDENCY_UNSATISFIED", err_verif.value.as_dict()
            with pytest.raises(DeliveryError) as err_freeze:
                _ipc(
                    daemon.home,
                    "candidate.freeze_local",
                    {"scope_id": scope, "request_id": "freeze-no-verif", "candidate_id": "cand-should-fail"},
                )
            assert err_freeze.value.code in {"CANDIDATE_PHASE_INCOMPLETE", "STATE_CONFLICT", "NOT_FOUND"}, err_freeze.value.as_dict()

            # 5) Pre-staging TOCTOU failure: if attachment is replaced by symlink before Runner stages it,
            #    Runner catches `DeliveryError`, writes `exit.json` (`CONTEXT_INPUT_INVALID`), and never leaves SUSPECT.
            from controller import runner as runner_mod
            from controller.storage import canonical as store_canonical

            pre_spool = tmp_path / "pre-toctou-home" / "spool" / "att-pre-toctou"
            pre_spool.mkdir(parents=True, mode=0o700)
            pre_ctx = {
                "auxiliary": True,
                "sandbox_mode": "read_only",
                "workspace": str(repo.resolve()),
                "prompt": "pre-staging toctou check",
                "attachment_paths": [str(shot_path.resolve())],
            }
            pre_ctx_bytes = store_canonical(pre_ctx).encode("utf-8")
            (pre_spool / "context.json").write_bytes(pre_ctx_bytes)
            (pre_spool / "plan.json").write_text(
                json.dumps(
                    {
                        "attempt_id": "att-pre-toctou",
                        "argv": [sys.executable, "-c", "print('should not run')"],
                        "context_ref": digest(pre_ctx),
                        "context_placeholder": None,
                        "cwd": str(repo.resolve()),
                        "wall_seconds": 30,
                        "log_limit": 65536,
                        "auxiliary": True,
                        "project_id": scope,
                        "workspace_root": str(repo),
                        "cwd_relpath": ".",
                        "attachment_relpaths": [shot_rel],
                        "deadline": time.time() + 30,
                    }
                ),
                encoding="utf-8",
            )
            shot_path.unlink()
            shot_path.symlink_to(outside_secret)
            try:
                asyncio.run(runner_mod.run(pre_spool))
            finally:
                shot_path.unlink()
                shot_path.write_bytes(TINY_PNG_BYTES)
            pre_exit = json.loads((pre_spool / "exit.json").read_text(encoding="utf-8"))
            assert pre_exit["failure_class"] == "CONTEXT_INPUT_INVALID", pre_exit
            assert pre_exit["terminal_confirmed"] is True and pre_exit["terminal_proof"] == runner_mod.PROOF_NOT_STARTED, pre_exit
        finally:
            daemon.close()

    # 6) Positive isolation: valid `t-test` + `t-dev` local verification & `candidate.freeze_local` succeed cleanly
    #    in a project that also has historical `auxiliary=True` attempts.
    from test_m22_r83_r86_multi_harness_wakeup_and_ergonomics_contract import (
        _complete_native_lease_task,
        _setup_local_node_project_controller,
    )

    iso_core, iso_repo, iso_base, _, iso_leader = _setup_local_node_project_controller(
        tmp_path / "iso-verif", scope="iso-verif", harness_name="codex", max_concurrent=2
    )
    try:
        iso_reqs = count(1)
        # Seed a completed auxiliary attempt + harness_dispatch in the same project scope & run.
        iso_disp = iso_core.execute(
            "harness.dispatch",
            {
                "scope_id": "iso-verif",
                "request_id": f"iso-hd-{next(iso_reqs)}",
                "purpose": "cross_review",
                "config_groups": ["local"],
                "prompt": "Auxiliary review record before task verification.",
                "wait": False,
            },
            iso_leader,
        )["result"]
        from controller import harness_dispatch as hd_mod

        aux_att = iso_core.attempt("iso-verif", iso_disp["attempt_id"])
        hd_mod.finish(iso_core, "iso-verif", aux_att, status="SUCCEEDED", output="Auxiliary done.")

        # Complete oracle, t-test, t-dev, then run real `verification.local` and `candidate.freeze_local`.
        t_o = _complete_native_lease_task(iso_core, "iso-verif", iso_leader, iso_reqs, task_id="t-oracle", analysis_output="Oracle ready.")
        man = json.loads(iso_core.execute("object.get", {"scope_id": "iso-verif", "object_ref": t_o["output_manifest_ref"]}, iso_leader)["content"])
        rref = iso_core.execute("object.put", {"scope_id": "iso-verif", "request_id": f"rev-{next(iso_reqs)}", "content": "Approved."}, iso_leader)["result"]["object_ref"]
        iso_core.execute(
            "oracle.register",
            {
                "scope_id": "iso-verif",
                "request_id": f"oreg-{next(iso_reqs)}",
                "task_id": "t-oracle",
                "expected_revision": t_o["task_revision"],
                "author_attempt_id": t_o["current_attempt_id"],
                "content_ref": man["outputs"][0]["ref"],
                "review_ref": rref,
                "oracle_id": "oracle-iso-1",
                "target_task_ids": ["t-test", "t-dev-be", "t-dev-ui"],
            },
            iso_leader,
        )
        t_o = iso_core.execute("task.get", {"scope_id": "iso-verif", "task_id": "t-oracle"}, iso_leader)
        iso_core.execute(
            "task.complete",
            {
                "scope_id": "iso-verif",
                "request_id": f"comp-o-{next(iso_reqs)}",
                "task_id": "t-oracle",
                "expected_revision": t_o["revision"],
                "review_ref": rref,
            },
            iso_leader,
        )
        _complete_native_lease_task(
            iso_core,
            "iso-verif",
            iso_leader,
            iso_reqs,
            task_id="t-test",
            files={"tests/app.test.mjs": "import test from 'node:test'; import assert from 'node:assert/strict'; import { formatCurrency } from '../src/server/api.mjs'; import { renderBanner } from '../public/app.mjs'; test('ok', () => { assert.equal(formatCurrency(), 'ok'); assert.equal(renderBanner(), 'ok'); });\n"},
            base_commit=iso_base,
        )
        _complete_native_lease_task(
            iso_core,
            "iso-verif",
            iso_leader,
            iso_reqs,
            task_id="t-dev-be",
            files={"src/server/api.mjs": "export function formatCurrency() { return 'ok'; }\n"},
            base_commit=iso_base,
        )
        _complete_native_lease_task(
            iso_core,
            "iso-verif",
            iso_leader,
            iso_reqs,
            task_id="t-dev-ui",
            files={"public/app.mjs": "export function renderBanner() { return 'ok'; }\n"},
            base_commit=iso_base,
        )
        verif_ok = iso_core.execute(
            "verification.local",
            {
                "scope_id": "iso-verif",
                "request_id": f"verif-iso-{next(iso_reqs)}",
                "test_task_id": "t-test",
                "develop_task_ids": ["t-dev-be", "t-dev-ui"],
                "test_runner": "node_test",
            },
            iso_leader,
        )["result"]
        assert verif_ok["status"] == "PASSED", verif_ok
        frozen_ok = iso_core.execute(
            "candidate.freeze_local",
            {
                "scope_id": "iso-verif",
                "request_id": f"freeze-iso-{next(iso_reqs)}",
                "candidate_id": "cand-iso-1",
                "verification_id": verif_ok["verification_id"],
            },
            iso_leader,
        )["result"]
        assert frozen_ok["candidate_id"] == "cand-iso-1", frozen_ok
        assert frozen_ok["verification_id"] == verif_ok["verification_id"], frozen_ok
    finally:
        iso_core.close()


def test_r87_detached_harness_wakeup_persists_late_failure(tmp_path, monkeypatch):
    """Verify detached harness wakeup (>2.5s) persists late nonzero exit to `harness.status.wakeup_receipt`."""
    repo = tmp_path / "repo-late-wakeup"
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    commit_files(repo, {"README.md": "# Late wakeup fixture\n"})

    mock_bin = tmp_path / "mock-bin"
    mock_bin.mkdir()
    codex_log = tmp_path / "codex-late-wakeup.jsonl"
    scenario_file = tmp_path / "codex-late-wakeup-scenario.json"
    scenario_file.write_text(
        json.dumps({"thread_id": "thr-late-1", "response_text": "Dispatch done before slow wakeup."}),
        encoding="utf-8",
    )
    _write_fake_codex_binary(mock_bin, log_path=codex_log, scenario_path=scenario_file)

    # Fake `dsh` wakeup CLI runs >2.5s so `_SessionWakeup._run` detaches with initial DELIVERED,
    # then exits nonzero so the background watcher fires `on_update` with a late failure receipt.
    dsh_wakeup_script = (
        f"#!{sys.executable}\n"
        "import sys, time\n"
        "if '--version' in sys.argv:\n"
        "    print('dsh 0.2.2-rc.5')\n"
        "    raise SystemExit(0)\n"
        "if '--help' in sys.argv:\n"
        "    print('dsh --profile headless --json --session-id')\n"
        "    raise SystemExit(0)\n"
        "time.sleep(3.2)\n"
        "sys.stderr.write('simulated late wakeup exit failure\\n')\n"
        "raise SystemExit(7)\n"
    )
    _make_executable(mock_bin / "dsh", dsh_wakeup_script)
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    res_file = tmp_path / "resources-late-wakeup.json"
    res_file.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "local": {
                        "maxConcurrent": 2,
                        "pool": {
                            "review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-v030-latewk-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), repo, res_file)
        try:
            daemon.start()
            scope = "r87-late-wk"
            _register_daemon_project(daemon, repo, scope=scope, observe_harnesses=("codex",))
            resp = _ipc(
                daemon.home,
                "harness.dispatch",
                {
                    "scope_id": scope,
                    "request_id": "hd-late-wakeup-1",
                    "purpose": "cross_review",
                    "config_groups": ["local"],
                    "prompt": "Trigger slow detached dsh wakeup that fails after 3.2s.",
                    "wait": False,
                    "callback": {"harness": "dsh", "session_id": "dsh-late-fail-01"},
                    "notify_on": "wave_terminal",
                },
            )
            dispatch_id = resp["result"]["dispatch_id"]
            # First observe detached initial receipt (`DELIVERED`, `detached=True`) or direct late failure.
            late_view = _poll_harness_status(
                daemon.home,
                scope,
                dispatch_id,
                lambda v: v.get("status") == "SUCCEEDED"
                and isinstance(v.get("wakeup_receipt"), dict)
                and v["wakeup_receipt"].get("status") == "FAILED"
                and v["wakeup_receipt"].get("late_failure") is True,
                timeout=20.0,
            )
            receipt = late_view["wakeup_receipt"]
            assert receipt["delivered"] is False, receipt
            assert receipt["status"] == "FAILED", receipt
            assert receipt["late_failure"] is True, receipt
            assert receipt.get("exit_code") == 7, receipt
        finally:
            daemon.close()
