"""Independent Test Oracle for CoCo M13 (Beta 10): COCO-BETA-R44 through COCO-BETA-R47.

EXPECTED_RED against baseline `664d70bcdcb4d33e2af7c9908539700cda0c26be` (except
backward-compatibility assertions that naturally pass). Derived strictly from
`docs/specs/spike/autonomous-wave-and-aesthetic-gate.md` and public command,
MCP, CLI, and adapter contracts.

Uses real Controller SQLite stores, real Git repositories and worktrees, real
`LocalDelivery` daemons, real Node 22+ `node --test` isolated verifications,
real local mock `codex` subprocesses, and real macOS Swift WebKit
`coco-ui-probe` offscreen rendering. No production code, docs, or existing
tests are modified.

Covers:
1. COCO-BETA-R44 (`wave.advance` & `delivery_wave_advance`):
   - Contract discovery (`command.list` + `command.contract`), input bounds,
     `mcp_facade.delivery_wave_advance` signature/tool registration,
     non-delegated Leader/operator permissions, and exact M3 R8 `project.wait`
     / `WAIT_FOR_TASKS` (`timeout_seconds == 600`) backward compatibility.
   - Real `LocalDelivery` daemon end-to-end `wave.advance`: dispatches
     staggered gated CLI workers, waits for full `wave_terminal`, automatically
     runs `verification.local` (`auto_verify=True`), closes all tasks to `DONE`,
     returns compact `{scope_id, dispatch, wait, verification, brief}`, replays
     idempotently on identical `request_id` without re-dispatching, and rejects
     conflicting payload with `STATE_CONFLICT`.
   - `wave.advance` edge modes: `auto_verify=False`, analysis-only wave
     (`verification is None`), in-flight wave with zero `READY` tasks skipping
     dispatch (`dispatched_count == 0`), and idle-to-verify wave.
2. COCO-BETA-R45 (`suspect_develop_task_ids`, `escalate_effort`, `reopen_completed_local`):
   - Multi-Develop `verification.local` where `dev-server` raises an error
     referencing `src/server/...` persists `suspect_develop_task_ids == ["dev-server"]`,
     surfaces it in `project.brief` `verified_evidence.local_verifications`, and
     scopes `RETRY_FAILED_VERIFICATION` to `dev-server` only (not `dev-core` / `dev-ui`).
   - `task.retry(..., escalate_effort=True)` escalates `medium -> high -> xhigh -> ultra`
     (capping at `ultra`, defaulting to `high` if unset), persists
     `escalated_from` / `escalated_to` in events and `retry_context`, and is
     honored by `resources.candidates`.
   - `task.retry(..., reopen_completed_local=True, reason=...)` reopens a
     `DONE (local)` `develop/change` task in-place to `READY`, preserves
     `oracle_ref` / `workspace` / `worktree_base_commit`, clears completion
     fields, injects `retry_context` (`reopen_completed_local=True`), supports
     in-place fix -> `verification.local` `PASSED` -> `candidate.freeze_local`,
     and rejects non-`DONE(local)` or non-`develop/change` tasks with `STATE_CONFLICT`.
3. COCO-BETA-R46 (`verification.local` opt-in `ui_probe`, `baseline_content`, read-only `analysis` & `coco-workpacks`):
   - `verification.local` opt-in `ui_probe` contract, `INPUT_INVALID` path/option
     rejections (`../escape.html`, `/abs/index.html`, NUL, invalid viewports),
     and zero non-UI overhead when omitted.
   - `verification.local` with `ui_probe`: fails with `VERIFICATION_UI_PROBE_FAILED`
     and `suspect_develop_task_ids == ["dev-ui"]` on `0x0` button and horizontal
     overflow while leaving `dev-ui` in `OUTPUT_READY` for direct `task.retry`,
     and passes on clean HTML/CSS persisting `ui_probe_result` (`audit_passed=True`).
   - `task.context` injects redacted, bounded (<= 16 KiB) `inputs["baseline_content"]`
     from `baseline_ref` (scrubbing secrets), and `_build_prompt` renders
     `Confirmed Baseline Requirements:` strictly before `Reviewed Oracle:`.
   - `adapters.cli_harnesses` enforces `--sandbox read-only` for `codex_exec`
     tasks with `kind == "analysis"` and `owned_paths == []` (keeping
     `workspace-write` for `change` / `verification`), replaces write-worktree
     hygiene with read-only instructions for analysis tasks, and injects the
     `coco-workpacks` v1 schema contract for `(role, kind) == ("test", "analysis")`.
4. COCO-BETA-R47 (Beta 10 skills & contract anchor preservation):
   - `skills/SKILL.md` and `skills/roles/leader.md` document `wave.advance`,
     `suspect_develop_task_ids`, `escalate_effort`, `reopen_completed_local`,
     and `ui_probe`, preserve ALL M6/M7/M10/M11/M12 anchors, and contain zero
     project-specific overfitting terms (`Reconcile`, `oMLX`, `Arena`, `chatbox`).
"""

import asyncio
from copy import deepcopy
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
import time

import pytest

import adapters.cli_harnesses as cli_harnesses
from cli.client import request as ipc_request
from controller.command_contracts import validate_command_payload
from controller.core import Caller
from controller.errors import DeliveryError
from controller.storage import canonical
import mcp_facade
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    M3_R8_WAIT_OPTIONAL_FIELDS,
    NODE_CORE_GOOD,
    NODE_CORE_STUB,
    NODE_SERVER_GOOD,
    NODE_SERVER_STUB,
    NODE_THREE_WAY_TEST,
    NODE_TWO_WAY_TEST,
    NODE_UI_GOOD,
    NODE_UI_STUB,
    _MultiNodeDelivery,
    _action_codes,
    _find_action,
    _parse_cli_action,
)
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent

NODE_SERVER_THROWING = (
    'import { computeTotal } from "../core/calc.mjs";\n\n'
    "export function handleQuote(items) {\n"
    "  const subtotal = computeTotal(items);\n"
    '  throw new TypeError(`Invalid quote payload in src/server/router.mjs (subtotal=${subtotal})`);\n'
    "}\n"
)

NODE_SERVER_REFINED = (
    'import { computeTotal } from "../core/calc.mjs";\n\n'
    "export function handleQuote(items) {\n"
    "  const subtotal = computeTotal(items);\n"
    "  // Refined post-review metadata guard while keeping exact public contract\n"
    "  return { status: 200, subtotal, count: items.length };\n"
    "}\n"
)

NODE_CORE_ONLY_TEST = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { computeTotal } from "../src/core/calc.mjs";\n\n'
    'test("core computes weighted total", () => {\n'
    "  assert.equal(computeTotal([{ price: 10, qty: 2 }]), 20);\n"
    "});\n"
)

NODE_CORE_UI_TEST = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { computeTotal } from "../src/core/calc.mjs";\n'
    'import { renderSummary } from "../public/view.mjs";\n\n'
    'test("core computes weighted item total", () => {\n'
    "  assert.equal(computeTotal([{ price: 12, qty: 2 }, { price: 5, qty: 3 }]), 39);\n"
    "});\n\n"
    'test("ui renders summary cleanly", () => {\n'
    '  assert.equal(renderSummary({ count: 2, subtotal: 39 }), "Items: 2 | Total: $39");\n'
    "});\n"
)

CLEAN_UI_CSS = (
    ":root {\n"
    "  --bg-surface: #f8fafc;\n"
    "  --text-primary: #0f172a;\n"
    "  --accent: #2563eb;\n"
    "}\n"
    "html, body {\n"
    "  margin: 0; padding: 0;\n"
    "  background-color: var(--bg-surface);\n"
    "  color: var(--text-primary);\n"
    "  font-family: -apple-system, BlinkMacSystemFont, sans-serif;\n"
    "}\n"
    "header, nav, main, footer { display: block; padding: 12px 16px; }\n"
    "button, a.cta {\n"
    "  display: inline-flex; align-items: center; justify-content: center;\n"
    "  min-width: 48px; min-height: 44px; padding: 10px 16px;\n"
    "  background: var(--accent); color: #ffffff; border: 0; border-radius: 6px;\n"
    "  text-decoration: none;\n"
    "}\n"
)

CLEAN_UI_HTML = (
    "<!doctype html>\n"
    "<html lang='en'><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
    "<title>CoCo M13 Clean UI</title>"
    "<link rel='stylesheet' href='styles.css'></head>\n"
    "<body>\n"
    "  <header><h1>Summary Workspace</h1></header>\n"
    "  <nav><a class='cta' href='#main'>Overview</a></nav>\n"
    "  <main id='main'>\n"
    "    <p>High-contrast readable body copy without horizontal overflow.</p>\n"
    "    <button id='primary-btn' type='button'>Recalculate</button>\n"
    "  </main>\n"
    "  <footer><p>Status ready</p></footer>\n"
    "</body></html>\n"
)

ZERO_BTN_UI_HTML = (
    "<!doctype html>\n"
    "<html lang='en'><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
    "<title>Zero Size Button Defect</title>"
    "<link rel='stylesheet' href='styles.css'>"
    "<style>"
    "#ghost-btn{display:inline-block;width:0;height:0;min-width:0;min-height:0;"
    "padding:0;margin:0;border:0;overflow:hidden;font-size:0;line-height:0;"
    "appearance:none;-webkit-appearance:none;}"
    "</style></head>\n"
    "<body><main><h1>Defect View</h1><button id='ghost-btn' type='button'></button></main></body></html>\n"
)

OVERFLOW_UI_HTML = (
    "<!doctype html>\n"
    "<html lang='en'><head><meta charset='utf-8'>"
    "<meta name='viewport' content='width=device-width, initial-scale=1'>"
    "<title>Overflow Defect</title>"
    "<link rel='stylesheet' href='styles.css'>"
    "<style>.wide-strip{width:2400px;height:40px;background:#cbd5e1;}</style></head>\n"
    "<body><main><h1>Overflow View</h1><div class='wide-strip'>Wide content</div>"
    "<button id='ok-btn' type='button'>Action</button></main></body></html>\n"
)


# ---------------------------------------------------------------------------
# Shared local test helpers (independent of production internals)
# ---------------------------------------------------------------------------


def _make_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o700)
    return path


def _sandbox_flag_value(argv: list[str]) -> str | None:
    if "--sandbox" not in argv:
        return None
    idx = argv.index("--sandbox")
    assert idx + 1 < len(argv), argv
    return argv[idx + 1]


def _extract_command_payload_strings(markdown_text: str, command_name: str) -> list[str]:
    unfolded = re.sub(r"\\\r?\n\s*", " ", markdown_text)
    pattern = re.compile(
        rf"\b{re.escape(command_name)}\b[^\n]*?--payload\s+(?:'([^']+)'|\"([^\"]+)\")"
    )
    return [m.group(1) if m.group(1) is not None else m.group(2) for m in pattern.finditer(unfolded)]


def _write_five_tier_pool(harness: ControllerFixture, *, max_concurrent: int = 4) -> None:
    entries = [
        {"model": "tier-ultra", "effort": "ultra", "harness": "native"},
        {"model": "tier-xhigh", "effort": "xhigh", "harness": "native"},
        {"model": "tier-high", "effort": "high", "harness": "native"},
        {"model": "tier-medium", "effort": "medium", "harness": "native"},
        {"model": "tier-low", "effort": "low", "harness": "native"},
    ]
    config = {
        "schemaVersion": 1,
        "groups": {
            "g": {
                "maxConcurrent": max_concurrent,
                "pool": {"test": entries, "develop": entries},
            }
        },
    }
    harness.resource_source.write_text(json.dumps(config), encoding="utf-8")
    harness.query("resources.reload", "authority", caller=harness.operator)


def _fail_task_attempt(p: _MultiNodeDelivery, task_id: str) -> dict:
    """Dispatch a task and terminate its attempt as FAILED so `task.retry` is eligible."""
    reserved = p.dispatch(task_id)
    begun = p.write(
        "subagent.begin",
        attempt_id=reserved["attempt_id"],
        expected_revision=reserved["revision"],
        ticket=reserved["ticket"],
        plan_digest=reserved["plan_digest"],
    )
    running = p.write(
        "subagent.bind",
        attempt_id=begun["attempt_id"],
        expected_revision=begun["revision"],
        handle=f"m13-fail:{task_id}:{begun['attempt_id']}",
    )
    rec = p.get(task_id)
    p.write(
        "task.submit_result",
        attempt_id=running["attempt_id"],
        expected_revision=rec["task_revision"],
        execution_ended=True,
        exit_code=0,
        manifest={"invalid": True},
    )
    ended = p.read("subagent.status", attempt_id=running["attempt_id"])
    assert ended["state"] == "FAILED" and ended["terminal_confirmed"] is True, ended
    assert p.get(task_id)["state"] == "BLOCKED"
    return ended


def _make_wave_mock_codex(
    bin_path: Path,
    log_path: Path,
    *,
    started_dir: Path,
    gates_dir: Path,
    files_by_task: dict[str, dict[str, str]],
    gated_tasks: set[str],
    analysis_text: str = "# Architect Blueprint\n\nRead-only analysis completed cleanly.\n",
) -> Path:
    """Create a deterministic local mock `codex` binary that supports gated multi-worker waves."""
    return _make_executable(
        bin_path,
        f"""
import json, os, subprocess, sys, time
from pathlib import Path

args = sys.argv[1:]
if args == ['--version']:
    print('codex-cli 0.174.0')
    raise SystemExit(0)
if args in (['--help'], ['exec', '--help']):
    print('exec --json --sandbox -C -m')
    raise SystemExit(0)

cwd = os.getcwd()
if '-C' in args:
    cwd = args[args.index('-C') + 1]
    os.chdir(cwd)

branch = ''
try:
    branch = subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip()
except Exception:
    branch = ''

sandbox_mode = None
if '--sandbox' in args and args.index('--sandbox') + 1 < len(args):
    sandbox_mode = args[args.index('--sandbox') + 1]

prompt_text = args[-1] if args else ''

log_file = Path({str(log_path)!r})
log_file.parent.mkdir(parents=True, exist_ok=True)
with log_file.open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({{
        'argv': args,
        'branch': branch,
        'sandbox': sandbox_mode,
        'prompt': prompt_text,
    }}) + '\\n')

files_map = {json.dumps(files_by_task)}
gated = set({json.dumps(sorted(gated_tasks))})
matched_task = None
for task_key in sorted(files_map, key=len, reverse=True):
    if task_key in branch:
        matched_task = task_key
        break

if matched_task is not None:
    started = Path({str(started_dir)!r}) / f'started-{{matched_task}}.flag'
    started.parent.mkdir(parents=True, exist_ok=True)
    started.write_text(branch + '\\n', encoding='utf-8')
    if matched_task in gated:
        gate = Path({str(gates_dir)!r}) / f'gate-{{matched_task}}.flag'
        deadline = time.monotonic() + 20.0
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
    for rel, content in files_map[matched_task].items():
        target = Path(cwd) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
    print(json.dumps({{'type': 'thread.started', 'thread_id': f'm13-{{matched_task}}'}}), flush=True)
    print(json.dumps({{'type': 'turn.completed'}}), flush=True)
else:
    # Read-only analysis task: emit text output without touching files on disk.
    print(json.dumps({{'type': 'thread.started', 'thread_id': 'm13-analysis'}}), flush=True)
    print(json.dumps({{
        'type': 'item.completed',
        'item': {{'type': 'agent_message', 'text': {analysis_text!r}}},
    }}), flush=True)
    print(json.dumps({{'type': 'turn.completed'}}), flush=True)
""",
    )


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# =============================================================================
# COCO-BETA-R44: Single-call composite wave advancement (`wave.advance`)
# =============================================================================


def test_r44_wave_advance_contract_mcp_registration_permissions_and_wait_compat(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-r44-contract")

        # 1) `command.list` (full, names_only, and category='wave') exposes `wave.advance`.
        full_cmds = p.call("command.list", {"scope_id": "authority"})
        assert "wave.advance" in {entry["command"] for entry in full_cmds["commands"]}, full_cmds
        names_only = p.call("command.list", {"scope_id": "authority", "names_only": True})
        assert "wave.advance" in names_only["commands"], names_only
        wave_cmds = p.call("command.list", {"scope_id": "authority", "category": "wave", "names_only": True})
        assert "wave.advance" in wave_cmds["commands"], wave_cmds

        # 2) `command.contract` exposes required/optional fields and types accurately.
        contract = p.call("command.contract", {"scope_id": "authority", "command": "wave.advance"})
        assert set(contract["required_fields"]) == {"scope_id", "request_id", "config_groups"}, contract
        expected_optional = {
            "run_id",
            "task_ids",
            "base_commit",
            "max_tasks",
            "constraints",
            "max_attempts_per_candidate",
            "max_total_attempts",
            "timeout_seconds",
            "auto_verify",
            "test_runner",
            "python_executable",
            "node_executable",
            "ui_probe",
            "compact",
        }
        assert expected_optional <= set(contract["optional_fields"]), contract
        fields = contract["fields"]
        assert fields["config_groups"]["type"] == "array", fields
        assert fields["timeout_seconds"]["type"] == "number", fields
        assert fields["auto_verify"]["type"] == "boolean", fields
        assert fields["test_runner"]["type"] == "string", fields
        assert fields["ui_probe"]["type"] == "object", fields
        assert fields["compact"]["type"] == "boolean", fields
        assert contract["reject_unknown"] is True, contract

        # Reject unknown fields and out-of-range `timeout_seconds` with INPUT_INVALID.
        with pytest.raises(DeliveryError) as unknown_err:
            validate_command_payload(
                "wave.advance",
                {
                    "scope_id": p.scope,
                    "request_id": "bad-unknown",
                    "config_groups": ["g"],
                    "nonexistent_flag": True,
                },
            )
        assert unknown_err.value.code == "INPUT_INVALID", unknown_err.value.as_dict()

        for bad_timeout in (-1, 1801):
            with pytest.raises(DeliveryError) as timeout_err:
                p.write("wave.advance", config_groups=["g"], timeout_seconds=bad_timeout)
            assert timeout_err.value.code == "INPUT_INVALID", (bad_timeout, timeout_err.value.as_dict())

        # 3) Non-delegated Leader / operator permission gate.
        for bad_caller in (
            Caller("worker-dev", "develop", p.scope, task_id="dev-core", delegated=False),
            Caller("delegated-leader", "leader", p.scope, task_id="dev-core", delegated=True),
        ):
            with pytest.raises(DeliveryError) as perm_err:
                p.write("wave.advance", caller=bad_caller, config_groups=["g"], timeout_seconds=0)
            assert perm_err.value.code == "PERMISSION_REQUIRED", (bad_caller, perm_err.value.as_dict())

        # 4) `mcp_facade.delivery_wave_advance` signature and FastMCP tool registration.
        assert hasattr(mcp_facade, "delivery_wave_advance"), "mcp_facade must expose delivery_wave_advance"
        sig = inspect.signature(mcp_facade.delivery_wave_advance)
        for param_name in (
            "project_id",
            "request_id",
            "config_groups",
            "timeout_seconds",
            "auto_verify",
            "test_runner",
            "ui_probe",
            "compact",
        ):
            assert param_name in sig.parameters, (param_name, sig)
        assert sig.parameters["timeout_seconds"].default in (900, 900.0), sig
        assert sig.parameters["auto_verify"].default is True, sig
        assert sig.parameters["compact"].default is True, sig

        tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
        assert "delivery_wave_advance" in tools, list(tools)
        wave_props = tools["delivery_wave_advance"].inputSchema["properties"]
        for prop in ("project_id", "request_id", "config_groups", "timeout_seconds", "auto_verify", "ui_probe", "compact"):
            assert prop in wave_props, (prop, wave_props)

        # 5) Backward compatibility: exact M3 R8 `project.wait` optional_fields set and `WAIT_FOR_TASKS` timeout=600.
        wait_contract = p.call("command.contract", {"scope_id": "authority", "command": "project.wait"})
        assert set(wait_contract["required_fields"]) == {"scope_id"}, wait_contract
        assert set(wait_contract["optional_fields"]) == M3_R8_WAIT_OPTIONAL_FIELDS, wait_contract

        p.dispatch("t-test")
        brief_inflight = p.read("project.brief")
        _, wait_cmd, wait_payload = _find_action(brief_inflight, "WAIT_FOR_TASKS")
        assert wait_cmd == "project.wait", (wait_cmd, wait_payload)
        assert wait_payload["timeout_seconds"] == 600, wait_payload
    finally:
        harness.controller.close()


def test_r44_wave_advance_daemon_staggered_dispatch_wait_auto_verify_and_idempotency(tmp_path, monkeypatch):
    mock_bin = tmp_path / "mock-bin"
    log_path = tmp_path / "codex-log.jsonl"
    started_dir = tmp_path / "started"
    gates_dir = tmp_path / "gates"
    gates_dir.mkdir()

    _make_wave_mock_codex(
        mock_bin / "codex",
        log_path,
        started_dir=started_dir,
        gates_dir=gates_dir,
        files_by_task={
            "t-test": {"tests/app.test.mjs": NODE_TWO_WAY_TEST},
            "dev-core": {"src/core/calc.mjs": NODE_CORE_GOOD},
            "dev-server": {"src/server/router.mjs": NODE_SERVER_GOOD},
        },
        gated_tasks={"dev-core", "dev-server"},
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps({
            "schemaVersion": 1,
            "groups": {
                "local": {
                    "maxConcurrent": 4,
                    "pool": {
                        "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                        "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                    },
                }
            },
        }),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-m13-wave-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            base = commit_files(
                repo,
                {
                    "package.json": json.dumps({"name": "coco-m13-wave", "version": "1.0.0", "type": "module"}) + "\n",
                    "src/core/calc.mjs": NODE_CORE_STUB,
                    "src/server/router.mjs": NODE_SERVER_STUB,
                },
            )
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-codex",
                observation={"signal": "HOST_EXPOSED", "source": "m13-wave", "harness": "codex_exec"},
            )
            daemon.cli(
                "project.register",
                scope_id="wave-e2e",
                request_id="reg-1",
                expected_absent=True,
                repository_id="local-wave-e2e",
                name="M13 Wave Advance E2E",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="wave-e2e",
                request_id="base-1",
                expected_revision=0,
                baseline={"requirements": ["Compute totals and quote responses"]},
                raw_message="Approve wave baseline.",
                actor_id="owner",
            )
            baseline_ref = daemon.cli("project.status", scope_id="wave-e2e")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="wave-e2e",
                request_id="plan-1",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=[
                    task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                    task("dev-server", owned_paths=["src/server"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="wave-e2e", request_id="start-1", expected_revision=0)

            # Produce independent Test Oracle first, then freeze `oracle-v1` so both Develop tasks are READY.
            disp_test = daemon.cli(
                "task.dispatch",
                scope_id="wave-e2e",
                request_id="disp-test",
                task_id="t-test",
                expected_revision=1,
                config_groups=["local"],
                workspace_prepare={"branch": "coco/t-test", "base_commit": base},
            )["result"]
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                st = daemon.cli("subagent.status", scope_id="wave-e2e", attempt_id=disp_test["attempt_id"])
                if st["state"] == "SUCCEEDED" and st.get("terminal_confirmed") is True:
                    break
                time.sleep(0.05)
            t_test_rec = daemon.cli("task.get", scope_id="wave-e2e", task_id="t-test")
            assert t_test_rec["state"] == "OUTPUT_READY", t_test_rec
            manifest = json.loads(
                daemon.cli("object.get", scope_id="wave-e2e", object_ref=t_test_rec["output_manifest_ref"])["content"]
            )
            review_ref = daemon.cli(
                "object.put", scope_id="wave-e2e", request_id="rev-1", content="Leader reviewed node test oracle."
            )["result"]["object_ref"]
            daemon.cli(
                "oracle.register",
                scope_id="wave-e2e",
                request_id="reg-oracle",
                task_id="t-test",
                expected_revision=t_test_rec["task_revision"],
                author_attempt_id=t_test_rec["current_attempt_id"],
                content_ref=manifest["outputs"][0]["ref"],
                review_ref=review_ref,
                oracle_id="oracle-v1",
                target_task_ids=["dev-core", "dev-server"],
            )

            wave_payload = {
                "scope_id": "wave-e2e",
                "request_id": "wave-adv-1",
                "config_groups": ["local"],
                "timeout_seconds": 30,
                "auto_verify": True,
                "compact": True,
            }
            started_core = started_dir / "started-dev-core.flag"
            started_server = started_dir / "started-dev-server.flag"
            gate_core = gates_dir / "gate-dev-core.flag"
            gate_server = gates_dir / "gate-dev-server.flag"

            async def exercise_wave():
                pending = asyncio.create_task(ipc_request("wave.advance", deepcopy(wave_payload), home=daemon.home))
                try:
                    # Wait for BOTH staggered CLI workers to launch in parallel.
                    launch_deadline = time.monotonic() + 12.0
                    while time.monotonic() < launch_deadline:
                        if started_core.exists() and started_server.exists():
                            break
                        if pending.done():
                            break
                        await asyncio.sleep(0.05)
                    assert started_core.exists() and started_server.exists(), (
                        "wave.advance must dispatch both READY Develop tasks concurrently"
                    )
                    assert not pending.done(), "wave.advance returned before workers finished"

                    # Release ONLY `dev-core` and confirm it finishes while `wave.advance` stays blocked on `dev-server`.
                    gate_core.write_text("go\n", encoding="utf-8")
                    core_deadline = time.monotonic() + 10.0
                    while time.monotonic() < core_deadline:
                        core_rec = await ipc_request(
                            "task.get", {"scope_id": "wave-e2e", "task_id": "dev-core"}, home=daemon.home
                        )
                        if core_rec["state"] == "OUTPUT_READY":
                            break
                        await asyncio.sleep(0.05)
                    assert core_rec["state"] == "OUTPUT_READY", core_rec

                    await asyncio.sleep(0.35)
                    assert not pending.done(), (
                        "wave.advance returned prematurely after 1 of 2 workers finished instead of waiting for wave_terminal"
                    )

                    # Release `dev-server` -> full wave finishes + automatic verification.local closes all tasks!
                    gate_server.write_text("go\n", encoding="utf-8")
                    return await asyncio.wait_for(pending, timeout=20.0)
                finally:
                    gate_core.write_text("cleanup\n", encoding="utf-8")
                    gate_server.write_text("cleanup\n", encoding="utf-8")
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

            raw = asyncio.run(exercise_wave())
            assert raw.get("accepted") is True and isinstance(raw.get("result"), dict), raw
            res = raw["result"]
            assert {"scope_id", "dispatch", "wait", "verification", "brief"} <= set(res.keys()), res
            assert res["scope_id"] == "wave-e2e", res

            # Stage A: 2 parallel tasks dispatched.
            dispatch = res["dispatch"]
            assert dispatch["dispatched_count"] == 2, dispatch
            assert {item["task_id"] for item in dispatch["dispatched"]} == {"dev-core", "dev-server"}, dispatch

            # Stage B: full wave_terminal reached without timeout.
            wait = res["wait"]
            assert wait["idle"] is True and wait["timed_out"] is False and wait["matched"] is True, wait

            # Stage C: automatic `verification.local` ran `node_test`, passed, and closed all 3 tasks.
            verification = res["verification"]
            assert isinstance(verification, dict), res
            assert verification["status"] == "PASSED", verification
            assert verification["delivery_outcome"] == "completed_local", verification
            assert verification.get("test_runner") == "node_test", verification
            assert set(verification["closed_task_ids"]) == {"t-test", "dev-core", "dev-server"}, verification

            # Stage D: compact brief returned with all tasks DONE (`local`).
            brief = res["brief"]
            assert isinstance(brief, dict), res
            assert brief["project_summary"]["local_delivery_complete"] is True, brief["project_summary"]
            assert "FREEZE_LOCAL_CANDIDATE" in _action_codes(brief), brief["next_actions"]
            local_vers = brief["verified_evidence"]["local_verifications"]
            assert local_vers and not local_vers[0].get("stdout_excerpt"), local_vers
            for tid in ("t-test", "dev-core", "dev-server"):
                rec = daemon.cli("task.get", scope_id="wave-e2e", task_id=tid)
                assert rec["state"] == "DONE" and rec["completion_tier"] == "local", (tid, rec)

            # Idempotent replay with identical `request_id` returns identical result WITHOUT re-dispatching.
            invocations_before = len(_read_jsonl(log_path))
            replay = asyncio.run(ipc_request("wave.advance", deepcopy(wave_payload), home=daemon.home))
            assert replay.get("accepted") is True and replay["result"] == res, replay
            assert len(_read_jsonl(log_path)) == invocations_before, "Idempotent replay must not re-dispatch workers"

            # Conflicting payload with identical `request_id` fails closed with `STATE_CONFLICT`.
            with pytest.raises(DeliveryError) as conflict_err:
                asyncio.run(
                    ipc_request("wave.advance", deepcopy(wave_payload) | {"auto_verify": False}, home=daemon.home)
                )
            assert conflict_err.value.code == "STATE_CONFLICT", conflict_err.value.as_dict()
        finally:
            daemon.close()


def test_r44_wave_advance_auto_verify_false_analysis_wave_and_inflight_skip_dispatch(tmp_path, monkeypatch):
    mock_bin = tmp_path / "mock-bin"
    log_path = tmp_path / "codex-log.jsonl"
    started_dir = tmp_path / "started"
    gates_dir = tmp_path / "gates"
    gates_dir.mkdir()

    _make_wave_mock_codex(
        mock_bin / "codex",
        log_path,
        started_dir=started_dir,
        gates_dir=gates_dir,
        files_by_task={
            "t-test": {"tests/app.test.mjs": NODE_CORE_ONLY_TEST},
            "dev-core": {"src/core/calc.mjs": NODE_CORE_GOOD},
        },
        gated_tasks={"dev-core"},
        analysis_text="# Read-only Analysis Blueprint\n\nComplete architectural notes.\n",
    )
    monkeypatch.setenv("PATH", f"{mock_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps({
            "schemaVersion": 1,
            "groups": {
                "local": {
                    "maxConcurrent": 4,
                    "pool": {
                        "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                        "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                    },
                }
            },
        }),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-m13-edge-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-codex",
                observation={"signal": "HOST_EXPOSED", "source": "m13-edge", "harness": "codex_exec"},
            )

            # --- Case A: Analysis-only wave (`auto_verify=True` still returns `verification=None`) ---
            repo_a = tmp_path / "repo-analysis"
            repo_a.mkdir()
            git(repo_a, "init", "--initial-branch=main")
            commit_files(repo_a, {"README.md": "# Analysis Wave Fixture\n"})
            daemon.cli(
                "project.register",
                scope_id="wave-analysis",
                request_id="reg-a",
                expected_absent=True,
                repository_id="local-wave-analysis",
                name="Analysis Wave",
                target_branch="main",
                workspace=str(repo_a),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="wave-analysis",
                request_id="base-a",
                expected_revision=0,
                baseline={"requirements": ["Provide a deterministic calculation CLI and clean summary output"]},
                raw_message="Approve analysis baseline.",
                actor_id="owner",
            )
            base_ref_a = daemon.cli("project.status", scope_id="wave-analysis")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="wave-analysis",
                request_id="plan-a",
                expected_revision=0,
                baseline_ref=base_ref_a,
                tasks=[
                    task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="wave-analysis", request_id="start-a", expected_revision=0)

            res_a = asyncio.run(
                ipc_request(
                    "wave.advance",
                    {
                        "scope_id": "wave-analysis",
                        "request_id": "adv-analysis-1",
                        "config_groups": ["local"],
                        "timeout_seconds": 20,
                        "auto_verify": True,
                    },
                    home=daemon.home,
                )
            )["result"]
            assert res_a["dispatch"]["dispatched_count"] == 1, res_a
            assert res_a["wait"]["idle"] is True and res_a["wait"]["timed_out"] is False, res_a
            assert res_a["verification"] is None, res_a
            assert daemon.cli("task.get", scope_id="wave-analysis", task_id="t-oracle")["state"] == "OUTPUT_READY"

            # End-to-end R46 check on the live `t-oracle` analysis invocation.
            oracle_logs = [entry for entry in _read_jsonl(log_path) if entry["branch"] == "main"]
            assert oracle_logs, _read_jsonl(log_path)
            assert oracle_logs[-1]["sandbox"] == "read-only", oracle_logs[-1]
            assert "Confirmed Baseline Requirements:" in oracle_logs[-1]["prompt"], oracle_logs[-1]
            assert "coco-workpacks" in oracle_logs[-1]["prompt"], oracle_logs[-1]

            # --- Case B: In-flight task with 0 READY tasks skips dispatch; `auto_verify=False` skips verify ---
            repo_b = tmp_path / "repo-inflight"
            repo_b.mkdir()
            git(repo_b, "init", "--initial-branch=main")
            base_b = commit_files(
                repo_b,
                {
                    "package.json": json.dumps({"name": "coco-m13-inflight", "version": "1.0.0", "type": "module"}) + "\n",
                    "src/core/calc.mjs": NODE_CORE_STUB,
                },
            )
            daemon.cli(
                "project.register",
                scope_id="wave-inflight",
                request_id="reg-b",
                expected_absent=True,
                repository_id="local-wave-inflight",
                name="Inflight Skip Dispatch Wave",
                target_branch="main",
                workspace=str(repo_b),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="wave-inflight",
                request_id="base-b",
                expected_revision=0,
                baseline={"requirements": ["Compute weighted totals"]},
                raw_message="Approve inflight baseline.",
                actor_id="owner",
            )
            base_ref_b = daemon.cli("project.status", scope_id="wave-inflight")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="wave-inflight",
                request_id="plan-b",
                expected_revision=0,
                baseline_ref=base_ref_b,
                tasks=[
                    task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="wave-inflight", request_id="start-b", expected_revision=0)

            disp_test = daemon.cli(
                "task.dispatch",
                scope_id="wave-inflight",
                request_id="disp-b-test",
                task_id="t-test",
                expected_revision=1,
                config_groups=["local"],
                workspace_prepare={"branch": "coco/t-test", "base_commit": base_b},
            )["result"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                st = daemon.cli("subagent.status", scope_id="wave-inflight", attempt_id=disp_test["attempt_id"])
                if st["state"] == "SUCCEEDED" and st.get("terminal_confirmed") is True:
                    break
                time.sleep(0.05)
            t_test_b = daemon.cli("task.get", scope_id="wave-inflight", task_id="t-test")
            manifest_b = json.loads(
                daemon.cli("object.get", scope_id="wave-inflight", object_ref=t_test_b["output_manifest_ref"])["content"]
            )
            review_b = daemon.cli(
                "object.put", scope_id="wave-inflight", request_id="rev-b", content="Reviewed."
            )["result"]["object_ref"]
            daemon.cli(
                "oracle.register",
                scope_id="wave-inflight",
                request_id="oracle-b",
                task_id="t-test",
                expected_revision=t_test_b["task_revision"],
                author_attempt_id=t_test_b["current_attempt_id"],
                content_ref=manifest_b["outputs"][0]["ref"],
                review_ref=review_b,
                oracle_id="oracle-b",
                target_task_ids=["dev-core"],
            )

            # Manually dispatch `dev-core` first so 0 READY tasks remain and 1 attempt is already in-flight.
            started_core = started_dir / "started-dev-core.flag"
            gate_core = gates_dir / "gate-dev-core.flag"
            daemon.cli(
                "task.dispatch",
                scope_id="wave-inflight",
                request_id="disp-b-core",
                task_id="dev-core",
                expected_revision=daemon.cli("task.get", scope_id="wave-inflight", task_id="dev-core")["task_revision"],
                config_groups=["local"],
                workspace_prepare={"branch": "coco/dev-core", "base_commit": base_b},
            )
            launch_deadline = time.monotonic() + 10.0
            while time.monotonic() < launch_deadline and not started_core.exists():
                time.sleep(0.04)
            assert started_core.exists(), "Expected dev-core worker to be running before wave.advance"

            async def wait_inflight():
                pending = asyncio.create_task(
                    ipc_request(
                        "wave.advance",
                        {
                            "scope_id": "wave-inflight",
                            "request_id": "adv-inflight-1",
                            "config_groups": ["local"],
                            "timeout_seconds": 20,
                            "auto_verify": False,
                        },
                        home=daemon.home,
                    )
                )
                try:
                    await asyncio.sleep(0.25)
                    assert not pending.done(), "wave.advance should wait for already in-flight attempt"
                    gate_core.write_text("go\n", encoding="utf-8")
                    return await asyncio.wait_for(pending, timeout=15.0)
                finally:
                    gate_core.write_text("cleanup\n", encoding="utf-8")
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

            res_b = asyncio.run(wait_inflight())["result"]
            assert res_b["dispatch"]["dispatched"] == [], res_b["dispatch"]
            assert res_b["dispatch"]["skipped"] == [], res_b["dispatch"]
            assert res_b["dispatch"]["dispatched_count"] == 0, res_b["dispatch"]
            assert isinstance(res_b["dispatch"]["latest_cursor"], int), res_b["dispatch"]
            assert res_b["wait"]["idle"] is True and res_b["wait"]["timed_out"] is False, res_b["wait"]
            assert res_b["verification"] is None, "auto_verify=False must skip automatic verification.local"
            assert "VERIFY_LOCAL" in _action_codes(res_b["brief"]), res_b["brief"]["next_actions"]
            assert daemon.cli("task.get", scope_id="wave-inflight", task_id="dev-core")["state"] == "OUTPUT_READY"

            # --- Case C: Zero READY + zero in-flight with `auto_verify=True` proceeds straight to verification ---
            res_c = asyncio.run(
                ipc_request(
                    "wave.advance",
                    {
                        "scope_id": "wave-inflight",
                        "request_id": "adv-verify-only-1",
                        "config_groups": ["local"],
                        "timeout_seconds": 15,
                        "auto_verify": True,
                    },
                    home=daemon.home,
                )
            )["result"]
            assert res_c["dispatch"]["dispatched_count"] == 0, res_c["dispatch"]
            assert res_c["wait"]["idle"] is True and res_c["wait"]["timed_out"] is False, res_c["wait"]
            assert isinstance(res_c["verification"], dict) and res_c["verification"]["status"] == "PASSED", res_c
            assert daemon.cli("task.get", scope_id="wave-inflight", task_id="dev-core")["state"] == "DONE"
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R45: Fault attribution, stepped effort escalation, local reopen
# =============================================================================


def test_r45_multi_develop_verification_attributes_suspect_module_and_scopes_brief_retry(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-r45-attrib")
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_THREE_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server", "dev-ui"])

        # Only `dev-server` fails with an exception & Node stack trace referencing `src/server/router.mjs`.
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_THROWING})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        failed = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server", "dev-ui"],
            wall_seconds=30,
        )
        assert failed["status"] == "FAILED", failed
        assert failed["failure_class"] == "VERIFICATION_TESTS_FAILED", failed
        assert failed.get("suspect_develop_task_ids") == ["dev-server"], failed

        # Both full and compact `project.brief` surface `suspect_develop_task_ids` and scope retry recommendations.
        for compact_flag in (False, True):
            brief = p.read("project.brief", compact=compact_flag)
            local_vers = (brief.get("verified_evidence") or {}).get("local_verifications") or []
            matched_ver = [entry for entry in local_vers if entry.get("verification_id") == failed["verification_id"]]
            assert matched_ver, local_vers
            assert matched_ver[0].get("suspect_develop_task_ids") == ["dev-server"], matched_ver[0]

            actions = brief.get("next_actions") or []
            retry_actions = [entry for entry in actions if entry.get("code") == "RETRY_FAILED_VERIFICATION"]
            assert retry_actions, actions
            assert actions[0]["code"] == "RETRY_FAILED_VERIFICATION", actions
            targeted_ids = []
            for action in retry_actions:
                cmd_name, payload = _parse_cli_action(action["command"])
                assert cmd_name == "task.retry", action
                targeted_ids.append(payload["task_id"])
            assert targeted_ids == ["dev-server"], (
                f"Expected RETRY_FAILED_VERIFICATION exclusively for suspected 'dev-server', got: {targeted_ids!r}"
            )
            assert "dev-core" not in targeted_ids and "dev-ui" not in targeted_ids

        # Unattributable failure (no Develop owned path in output) persists empty list `[]`.
        root_unattrib = tmp_path / "unattrib"
        root_unattrib.mkdir()
        harness2 = ControllerFixture(root_unattrib)
        try:
            p2 = _MultiNodeDelivery(
                harness2,
                tmp_path / "repo-unattrib",
                scope="m13-r45-unattrib",
                tasks=[
                    task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                    task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            p2.produce_git(
                "t-test",
                {
                    "tests/opaque.test.mjs": (
                        'import test from "node:test";\n'
                        'import assert from "node:assert/strict";\n'
                        'test("opaque assertion failure", () => { assert.equal(1, 2); });\n'
                    )
                },
            )
            p2.register_oracle("t-test", oracle_id="oracle-u", target_task_ids=["dev-core", "dev-ui"])
            p2.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
            p2.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})
            unattrib_fail = p2.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_ids=["dev-core", "dev-ui"],
                wall_seconds=30,
            )
            assert unattrib_fail["status"] == "FAILED", unattrib_fail
            assert unattrib_fail.get("suspect_develop_task_ids") == [], unattrib_fail
        finally:
            harness2.controller.close()
    finally:
        harness.controller.close()


def test_r45_task_retry_escalate_effort_ladder_events_context_and_candidates(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-default", owned_paths=["src/core"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "medium"}},
            },
            task("dev-ladder", owned_paths=["src/server"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "medium"}},
            },
            task("dev-unset", owned_paths=["public"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
            },
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-r45-escalate", tasks=tasks)
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-r45-esc", target_task_ids=["dev-default", "dev-ladder", "dev-unset"])
        _write_five_tier_pool(harness, max_concurrent=4)

        # 1) `command.contract` for `task.retry` exposes `escalate_effort` & `reopen_completed_local` booleans.
        retry_contract = p.call("command.contract", {"scope_id": "authority", "command": "task.retry"})
        assert {"escalate_effort", "reopen_completed_local"} <= set(retry_contract["optional_fields"]), retry_contract
        assert retry_contract["fields"]["escalate_effort"]["type"] == "boolean", retry_contract["fields"]
        assert retry_contract["fields"]["reopen_completed_local"]["type"] == "boolean", retry_contract["fields"]

        # 2) Default `escalate_effort=False` leaves existing effort constraint unchanged.
        _fail_task_attempt(p, "dev-default")
        rec_def = p.get("dev-default")
        p.write(
            "task.retry",
            task_id="dev-default",
            expected_revision=rec_def["revision"],
            reason="Retry without escalation",
        )
        eff_def = ((p.get("dev-default").get("resource_policy") or {}).get("constraints") or {}).get("effort")
        assert eff_def in ("medium", ["medium"]), p.get("dev-default")
        cands_def = p.read("resources.candidates", role="develop", config_groups=["g"], task_id="dev-default")
        assert [c["entry"]["effort"] for c in cands_def["candidates"]] == ["medium"], cands_def

        # 3) Full escalation ladder: medium -> high -> xhigh -> ultra -> ultra (cap).
        _fail_task_attempt(p, "dev-ladder")
        ladder = [
            ("medium", "high"),
            ("high", "xhigh"),
            ("xhigh", "ultra"),
            ("ultra", "ultra"),
        ]
        for idx, (expected_from, expected_to) in enumerate(ladder):
            cursor_before = p.read("events.read", cursor=0, limit=500)[-1]["seq"]
            rec_before = p.get("dev-ladder")
            assert rec_before["state"] == "BLOCKED", rec_before
            retried = p.write(
                "task.retry",
                task_id="dev-ladder",
                expected_revision=rec_before["revision"],
                reason=f"Escalate effort from {expected_from} to {expected_to}",
                escalate_effort=True,
            )
            eff_after = ((retried.get("resource_policy") or {}).get("constraints") or {}).get("effort")
            assert eff_after in (expected_to, [expected_to]), (expected_from, expected_to, retried)

            # `resources.candidates` honors escalated effort immediately.
            cands = p.read("resources.candidates", role="develop", config_groups=["g"], task_id="dev-ladder")
            assert [c["entry"]["effort"] for c in cands["candidates"]] == [expected_to], (expected_to, cands)

            # Durable retry event records `escalated_from` and `escalated_to`.
            new_events = p.read("events.read", cursor=cursor_before, limit=100)
            esc_events = [
                e for e in new_events
                if isinstance(e.get("data"), dict)
                and e["data"].get("task_id") == "dev-ladder"
                and "escalated_to" in e["data"]
            ]
            assert esc_events, (expected_from, expected_to, new_events)
            assert esc_events[-1]["data"].get("escalated_from") == expected_from, esc_events[-1]
            assert esc_events[-1]["data"].get("escalated_to") == expected_to, esc_events[-1]

            # Next dispatched attempt's frozen `task.context` carries `escalated_from` / `escalated_to`.
            next_attempt = p.dispatch("dev-ladder")
            ctx = p.read("task.context", task_id="dev-ladder", attempt_id=next_attempt["attempt_id"])
            rc = ctx.get("retry_context") or {}
            assert rc.get("escalated_from") == expected_from, (expected_from, expected_to, rc)
            assert rc.get("escalated_to") == expected_to, (expected_from, expected_to, rc)

            # Fail this attempt cleanly so the next ladder step starts in `BLOCKED` without extraneous retries.
            if idx + 1 < len(ladder):
                begun = p.write(
                    "subagent.begin",
                    attempt_id=next_attempt["attempt_id"],
                    expected_revision=next_attempt["revision"],
                    ticket=next_attempt["ticket"],
                    plan_digest=next_attempt["plan_digest"],
                )
                running = p.write(
                    "subagent.bind",
                    attempt_id=begun["attempt_id"],
                    expected_revision=begun["revision"],
                    handle=f"m13-ladder:{expected_to}:{begun['attempt_id']}",
                )
                p.write(
                    "task.submit_result",
                    attempt_id=running["attempt_id"],
                    expected_revision=p.get("dev-ladder")["task_revision"],
                    execution_ended=True,
                    exit_code=0,
                    manifest={"invalid": True},
                )

        # 4) Unset effort baseline (no task constraint AND unset prior attempt `requested_effort`) defaults to `"high"`.
        unset_attempt = _fail_task_attempt(p, "dev-unset")
        stored_att = harness.controller.store.get(p.scope, "attempt", unset_attempt["attempt_id"])
        patched_att = {k: v for k, v in stored_att.items() if k != "requested_effort"}
        harness.controller.store.put(p.scope, "attempt", unset_attempt["attempt_id"], patched_att, stored_att["revision"])

        rec_unset = p.get("dev-unset")
        retried_unset = p.write(
            "task.retry",
            task_id="dev-unset",
            expected_revision=rec_unset["revision"],
            reason="Escalate from unset baseline",
            escalate_effort=True,
        )
        eff_unset = ((retried_unset.get("resource_policy") or {}).get("constraints") or {}).get("effort")
        assert eff_unset in ("high", ["high"]), retried_unset
        cands_unset = p.read("resources.candidates", role="develop", config_groups=["g"], task_id="dev-unset")
        assert [c["entry"]["effort"] for c in cands_unset["candidates"]] == ["high"], cands_unset
        disp_unset = p.dispatch("dev-unset")
        ctx_unset = p.read("task.context", task_id="dev-unset", attempt_id=disp_unset["attempt_id"])
        rc_unset = ctx_unset.get("retry_context") or {}
        assert rc_unset.get("escalated_to") == "high", rc_unset
        assert "escalated_from" in rc_unset and rc_unset["escalated_from"] in (None, "", "unset"), rc_unset
    finally:
        harness.controller.close()


def test_r45_task_retry_reopen_completed_local_inplace_fix_reverify_freeze_and_rejections(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-server", owned_paths=["src/server"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-notes", owned_paths=[])
            | {"role": "develop", "kind": "analysis", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-r45-reopen", tasks=tasks)

        # Reject `reopen_completed_local=True` on a non-DONE (`READY`) `develop/change` task -> STATE_CONFLICT.
        ready_srv = p.get("dev-server")
        assert ready_srv["state"] == "READY"
        with pytest.raises(DeliveryError) as ready_err:
            p.write(
                "task.retry",
                task_id="dev-server",
                expected_revision=ready_srv["revision"],
                reason="Cannot reopen READY task",
                reopen_completed_local=True,
            )
        assert ready_err.value.code == "STATE_CONFLICT", ready_err.value.as_dict()

        # Produce & complete all tasks to `DONE (completion_tier="local")`.
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_TWO_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_GOOD})

        # Also reject `reopen_completed_local=True` on `OUTPUT_READY` (not yet DONE) -> STATE_CONFLICT.
        out_srv = p.get("dev-server")
        assert out_srv["state"] == "OUTPUT_READY"
        with pytest.raises(DeliveryError) as out_err:
            p.write(
                "task.retry",
                task_id="dev-server",
                expected_revision=out_srv["revision"],
                reason="Cannot reopen OUTPUT_READY task",
                reopen_completed_local=True,
            )
        assert out_err.value.code == "STATE_CONFLICT", out_err.value.as_dict()

        first_ver = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server"],
            wall_seconds=30,
        )
        assert first_ver["status"] == "PASSED" and first_ver["delivery_outcome"] == "completed_local", first_ver

        # Complete `dev-notes` (`develop/analysis`) via `task.complete` so it is `DONE (local)`.
        p.produce_object("dev-notes", "# Local Analysis Notes\n")
        notes_review = p.object("Reviewed analysis notes.")
        p.write(
            "task.complete",
            task_id="dev-notes",
            expected_revision=p.get("dev-notes")["revision"],
            review_ref=notes_review,
        )
        assert p.get("dev-notes")["state"] == "DONE"

        # Negative rejections on DONE (local) tasks:
        # (a) Default `reopen_completed_local=False` on DONE `develop/change` -> STATE_CONFLICT.
        with pytest.raises(DeliveryError) as default_done_err:
            p.write(
                "task.retry",
                task_id="dev-server",
                expected_revision=p.get("dev-server")["revision"],
                reason="Missing reopen flag",
            )
        assert default_done_err.value.code == "STATE_CONFLICT", default_done_err.value.as_dict()

        # (b) Default `reopen_completed_local=False` on DONE `test/verification` -> STATE_CONFLICT.
        # (M20 COCO-BETA-R78 explicitly supersedes the M13 ban on `reopen_completed_local=True` for local DONE test/verification.)
        with pytest.raises(DeliveryError) as test_reopen_err:
            p.write(
                "task.retry",
                task_id="t-test",
                expected_revision=p.get("t-test")["revision"],
                reason="Missing reopen flag on DONE test task",
            )
        assert test_reopen_err.value.code == "STATE_CONFLICT", test_reopen_err.value.as_dict()

        # (c) `reopen_completed_local=True` on DONE `develop/analysis` -> STATE_CONFLICT.
        with pytest.raises(DeliveryError) as analysis_reopen_err:
            p.write(
                "task.retry",
                task_id="dev-notes",
                expected_revision=p.get("dev-notes")["revision"],
                reason="Attempt reopen analysis task",
                reopen_completed_local=True,
            )
        assert analysis_reopen_err.value.code == "STATE_CONFLICT", analysis_reopen_err.value.as_dict()

        # Positive path: reopen `DONE (local)` `dev-server` in-place -> fix in same worktree -> reverify -> freeze!
        before = p.get("dev-server")
        assert before["state"] == "DONE" and before["completion_tier"] == "local", before
        assert before["oracle_ref"] == "oracle-v1" and before["workspace"] and before["worktree_base_commit"]

        reopen_reason = "Refine quote router comment and guard after post-delivery review"
        reopened = p.write(
            "task.retry",
            task_id="dev-server",
            expected_revision=before["revision"],
            reason=reopen_reason,
            reopen_completed_local=True,
        )
        assert reopened["state"] == "READY", reopened
        assert reopened["oracle_ref"] == before["oracle_ref"], reopened
        assert reopened["workspace"] == before["workspace"], reopened
        assert reopened["worktree_base_commit"] == before["worktree_base_commit"], reopened
        for cleared_field in ("verified_output_ref", "delivery_outcome", "completion_tier", "completion_review_ref"):
            assert not reopened.get(cleared_field), (cleared_field, reopened)

        # Dispatch in-place (reuses preserved workspace without new `workspace_prepare`), inspect frozen `task.context`.
        attempt = p.dispatch("dev-server")
        ctx = p.read("task.context", task_id="dev-server", attempt_id=attempt["attempt_id"])
        rc = ctx.get("retry_context") or {}
        assert rc.get("reopen_completed_local") is True, rc
        assert rc.get("retry_reason") == reopen_reason, rc
        assert (ctx.get("inputs") or {}).get("oracle_id") == "oracle-v1", ctx

        # Commit fix inside the SAME preserved worktree and submit result.
        begun = p.write(
            "subagent.begin",
            attempt_id=attempt["attempt_id"],
            expected_revision=attempt["revision"],
            ticket=attempt["ticket"],
            plan_digest=attempt["plan_digest"],
        )
        running = p.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m13-reopen:{begun['attempt_id']}",
        )
        srv_rec = p.get("dev-server")
        assert srv_rec["workspace"] == before["workspace"]
        fix_sha = commit_files(Path(srv_rec["workspace"]), {"src/server/router.mjs": NODE_SERVER_REFINED})
        p.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=srv_rec["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": p.scope,
                "task_id": "dev-server",
                "task_revision": srv_rec["task_revision"],
                "task_brief_digest": srv_rec["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": p.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "git_commit", "ref": fix_sha}],
            },
        )

        reverified = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server"],
            wall_seconds=30,
        )
        assert reverified["status"] == "PASSED", reverified
        assert reverified["delivery_outcome"] == "completed_local", reverified
        assert reverified["combined_tree"] != first_ver["combined_tree"], reverified
        assert reverified["closed_task_ids"] == ["dev-server"], reverified
        assert p.get("dev-server")["state"] == "DONE" and p.get("dev-server")["completion_tier"] == "local"

        frozen = p.write(
            "candidate.freeze_local",
            candidate_id="cand-reopen-v1",
            verification_id=reverified["verification_id"],
            notes="Frozen after in-place local reopen and re-verification",
        )
        assert frozen["candidate_id"] == "cand-reopen-v1", frozen
        assert frozen["verification_id"] == reverified["verification_id"], frozen
        assert frozen["combined_tree"] == reverified["combined_tree"], frozen
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R46: `ui_probe` gate, `baseline_content`, read-only `analysis`
# =============================================================================


def test_r46_verification_local_ui_probe_contract_validation_and_non_ui_zero_overhead(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-ui", owned_paths=["public"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-r46-uiprobe-val", tasks=tasks)

        # 1) `command.contract` for `verification.local` exposes optional object `ui_probe`.
        contract = p.call("command.contract", {"scope_id": "authority", "command": "verification.local"})
        assert "ui_probe" in contract["optional_fields"], contract
        assert contract["fields"]["ui_probe"]["type"] == "object", contract["fields"]

        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_UI_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        # 2) Invalid `ui_probe` paths & option shapes fail closed with `INPUT_INVALID` (not unknown field!).
        bad_probes = [
            {},
            {"html": ""},
            {"html": "   "},
            {"html": "../escape.html"},
            {"html": "/abs/index.html"},
            {"html": "public/sub/../../escape.html"},
            {"html": "public/index\x00.html"},
            {"html": "public/index.html", "viewports": ["not-a-viewport"]},
            {"html": "public/index.html", "audit": "yes"},
            {"html": "public/index.html", "inline_assets": "yes"},
        ]
        for bad_probe in bad_probes:
            with pytest.raises(DeliveryError) as exc_info:
                p.write(
                    "verification.local",
                    test_task_id="t-test",
                    develop_task_ids=["dev-core", "dev-ui"],
                    ui_probe=bad_probe,
                    wall_seconds=30,
                )
            assert exc_info.value.code == "INPUT_INVALID", (bad_probe, exc_info.value.as_dict())
            assert "/ui_probe" not in (exc_info.value.details.get("unknown_fields") or []), (
                bad_probe,
                exc_info.value.as_dict(),
            )

        # 3) Non-UI control: omitting `ui_probe` runs pure unit verification with zero `ui_probe_result`.
        non_ui_res = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            wall_seconds=30,
        )
        assert non_ui_res["status"] == "PASSED", non_ui_res
        assert non_ui_res.get("ui_probe_result") is None, non_ui_res
    finally:
        harness.controller.close()


def test_r46_verification_local_ui_probe_clean_pass_defect_fail_attribution_and_retry_recovery(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-ui", owned_paths=["public"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-r46-uiprobe-live", tasks=tasks)
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_UI_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})

        probe_cfg = {
            "html": "public/index.html",
            "inline_assets": True,
            "viewports": ["1440x900", "390x844"],
            "audit": True,
        }

        # 1) Defect A: `0x0` interactive button (unit tests PASS, ui_probe FAILS -> VERIFICATION_UI_PROBE_FAILED).
        p.produce_git(
            "dev-ui",
            {
                "public/view.mjs": NODE_UI_GOOD,
                "public/styles.css": CLEAN_UI_CSS,
                "public/index.html": ZERO_BTN_UI_HTML,
            },
        )
        fail_zero = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert fail_zero["status"] == "FAILED", fail_zero
        assert fail_zero["failure_class"] == "VERIFICATION_UI_PROBE_FAILED", fail_zero
        assert fail_zero["closed_task_ids"] == [], fail_zero
        assert fail_zero.get("suspect_develop_task_ids") == ["dev-ui"], fail_zero
        zero_probe = fail_zero.get("ui_probe_result")
        assert isinstance(zero_probe, dict), fail_zero
        assert zero_probe.get("audit_passed") is False, zero_probe
        assert isinstance(zero_probe.get("audit_issues"), list) and len(zero_probe["audit_issues"]) >= 1, zero_probe

        # Tasks stay `OUTPUT_READY` so `dev-ui` can be directly retried; `project.brief` targets ONLY `dev-ui`.
        for tid in ("t-test", "dev-core", "dev-ui"):
            assert p.get(tid)["state"] == "OUTPUT_READY", (tid, p.get(tid))
        brief_fail = p.read("project.brief")
        retry_actions = [a for a in (brief_fail.get("next_actions") or []) if a.get("code") == "RETRY_FAILED_VERIFICATION"]
        assert retry_actions, brief_fail["next_actions"]
        retry_targets = [_parse_cli_action(a["command"])[1]["task_id"] for a in retry_actions]
        assert retry_targets == ["dev-ui"], retry_targets

        # Retry `dev-ui` directly and confirm `retry_context.failed_verification` carries `VERIFICATION_UI_PROBE_FAILED`.
        p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=p.get("dev-ui")["revision"],
            reason="Fix 0x0 button defect reported by ui_probe",
        )
        assert p.get("dev-ui")["state"] == "READY"
        att_overflow = p.dispatch("dev-ui")
        ctx_overflow = p.read("task.context", task_id="dev-ui", attempt_id=att_overflow["attempt_id"])
        fv = (ctx_overflow.get("retry_context") or {}).get("failed_verification") or {}
        assert fv.get("failure_class") == "VERIFICATION_UI_PROBE_FAILED", ctx_overflow

        # 2) Defect B: horizontal overflow on mobile/desktop -> also fails with VERIFICATION_UI_PROBE_FAILED.
        begun = p.write(
            "subagent.begin",
            attempt_id=att_overflow["attempt_id"],
            expected_revision=att_overflow["revision"],
            ticket=att_overflow["ticket"],
            plan_digest=att_overflow["plan_digest"],
        )
        running = p.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m13-uiprobe-overflow:{begun['attempt_id']}",
        )
        ui_rec = p.get("dev-ui")
        overflow_sha = commit_files(Path(ui_rec["workspace"]), {"public/index.html": OVERFLOW_UI_HTML})
        p.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=ui_rec["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": p.scope,
                "task_id": "dev-ui",
                "task_revision": ui_rec["task_revision"],
                "task_brief_digest": ui_rec["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": p.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "git_commit", "ref": overflow_sha}],
            },
        )
        fail_overflow = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert fail_overflow["status"] == "FAILED", fail_overflow
        assert fail_overflow["failure_class"] == "VERIFICATION_UI_PROBE_FAILED", fail_overflow
        assert fail_overflow.get("suspect_develop_task_ids") == ["dev-ui"], fail_overflow
        assert (fail_overflow.get("ui_probe_result") or {}).get("audit_passed") is False, fail_overflow
        assert p.get("dev-ui")["state"] == "OUTPUT_READY"

        # 3) Clean HTML/CSS fix -> `verification.local` PASSES, persists `ui_probe_result`, closes all tasks.
        p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=p.get("dev-ui")["revision"],
            reason="Replace overflow strip with responsive clean UI layout",
        )
        p.produce_git("dev-ui", {"public/index.html": CLEAN_UI_HTML, "public/styles.css": CLEAN_UI_CSS})
        passed = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert passed["status"] == "PASSED", passed
        assert passed["delivery_outcome"] == "completed_local", passed
        clean_probe = passed.get("ui_probe_result")
        assert isinstance(clean_probe, dict), passed
        assert clean_probe.get("ok") is True, clean_probe
        assert clean_probe.get("audit_passed") is True, clean_probe
        assert clean_probe.get("audit_issues") == [], clean_probe
        assert set(passed["closed_task_ids"]) == {"t-test", "dev-core", "dev-ui"}, passed
        for tid in ("t-test", "dev-core", "dev-ui"):
            assert p.get(tid)["state"] == "DONE", (tid, p.get(tid))
    finally:
        harness.controller.close()


def test_r46_task_context_baseline_content_redacted_bounded_and_rendered_before_oracle(tmp_path):
    secret_a = "sk-live-baseline-secret-9876543210"
    secret_b = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    req_marker = "REQ-M13-ALPHA: Compute itemized totals accurately with accessible two-viewport UI"

    harness = ControllerFixture(tmp_path)
    try:
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        base = commit_files(repo, {"README.md": "# Baseline Injection Fixture\n"})

        harness.write(
            "project.register",
            "m13-base",
            caller=harness.operator,
            expected_absent=True,
            repository_id="local-m13-base",
            name="Baseline Injection Test",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        harness.write(
            "baseline.confirm",
            "m13-base",
            expected_revision=0,
            baseline={
                "requirements": [
                    req_marker,
                    f'API_KEY="{secret_a}"',
                    f"TOKEN={secret_b}",
                ]
            },
            raw_message="Approve baseline with embedded test secret tokens.",
            actor_id="owner",
        )
        baseline_ref = harness.query("project.status", "m13-base")["project"]["baseline_ref"]
        harness.write(
            "plan.commit",
            "m13-base",
            expected_revision=0,
            baseline_ref=baseline_ref,
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("dev-core", owned_paths=["src"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        harness.write("run.start", "m13-base", expected_revision=0)
        harness.observe_native()

        # Dispatch `t-oracle` (`kind="analysis"`) and verify redacted `inputs["baseline_content"]`.
        oracle_att = harness.write(
            "task.dispatch",
            "m13-base",
            task_id="t-oracle",
            expected_revision=1,
            config_groups=["g"],
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]["attempt"]
        oracle_ctx = harness.query("task.context", "m13-base", task_id="t-oracle", attempt_id=oracle_att["attempt_id"])
        bc_oracle = (oracle_ctx.get("inputs") or {}).get("baseline_content")
        assert isinstance(bc_oracle, str) and bc_oracle.strip(), oracle_ctx.get("inputs")
        assert req_marker in bc_oracle, bc_oracle
        assert len(bc_oracle.encode("utf-8")) <= 16384, len(bc_oracle.encode("utf-8"))
        assert secret_a not in bc_oracle and secret_b not in bc_oracle, bc_oracle
        assert secret_a not in canonical(oracle_ctx) and secret_b not in canonical(oracle_ctx)

        # `_build_prompt` renders `Confirmed Baseline Requirements:` even when `oracle_text is None`.
        oracle_prompt = cli_harnesses._build_prompt(oracle_ctx, None)
        assert "Confirmed Baseline Requirements:" in oracle_prompt, oracle_prompt
        assert req_marker in oracle_prompt, oracle_prompt
        assert secret_a not in oracle_prompt and secret_b not in oracle_prompt

        # Complete `t-oracle` and bind a reviewed Oracle so `dev-core` satisfies the Oracle-before-Develop invariant.
        oracle_body = "# Reviewed Oracle\n\nAll totals must match exact weighted sums.\n"
        oracle_content_ref = harness.write("object.put", "m13-base", content=oracle_body)["result"]["object_ref"]
        oracle_review_ref = harness.write("object.put", "m13-base", content="Reviewed.")["result"]["object_ref"]
        begun_o = harness.write(
            "subagent.begin",
            "m13-base",
            attempt_id=oracle_att["attempt_id"],
            expected_revision=oracle_att["revision"],
            ticket=oracle_att["ticket"],
            plan_digest=oracle_att["plan_digest"],
        )["result"]
        running_o = harness.write(
            "subagent.bind",
            "m13-base",
            attempt_id=begun_o["attempt_id"],
            expected_revision=begun_o["revision"],
            handle=f"m13-base:{begun_o['attempt_id']}",
        )["result"]
        rec_o = harness.query("task.get", "m13-base", task_id="t-oracle")
        harness.write(
            "task.submit_result",
            "m13-base",
            attempt_id=running_o["attempt_id"],
            expected_revision=rec_o["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": "m13-base",
                "task_id": "t-oracle",
                "task_revision": rec_o["task_revision"],
                "task_brief_digest": rec_o["brief_digest"],
                "attempt_id": running_o["attempt_id"],
                "authority_epoch": harness.query("project.status", "m13-base")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": oracle_content_ref}],
            },
        )
        harness.write(
            "oracle.register",
            "m13-base",
            task_id="t-oracle",
            expected_revision=harness.query("task.get", "m13-base", task_id="t-oracle")["task_revision"],
            author_attempt_id=running_o["attempt_id"],
            content_ref=oracle_content_ref,
            review_ref=oracle_review_ref,
            oracle_id="oracle-base-1",
            target_task_ids=["dev-core"],
        )

        # Dispatch `dev-core` (`kind="change"`) and verify ordering: `Confirmed Baseline Requirements:` < `Reviewed Oracle:`.
        dev_att = harness.write(
            "task.dispatch",
            "m13-base",
            task_id="dev-core",
            expected_revision=harness.query("task.get", "m13-base", task_id="dev-core")["task_revision"],
            config_groups=["g"],
            workspace_prepare={"branch": "coco/dev-core", "base_commit": base},
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]["attempt"]
        dev_ctx = harness.query("task.context", "m13-base", task_id="dev-core", attempt_id=dev_att["attempt_id"])
        bc_dev = (dev_ctx.get("inputs") or {}).get("baseline_content")
        assert isinstance(bc_dev, str) and req_marker in bc_dev, dev_ctx.get("inputs")
        assert secret_a not in bc_dev and secret_b not in bc_dev

        dev_prompt = cli_harnesses._build_prompt(dev_ctx, oracle_body)
        assert "Confirmed Baseline Requirements:" in dev_prompt, dev_prompt
        assert "Reviewed Oracle:" in dev_prompt, dev_prompt
        assert dev_prompt.index("Confirmed Baseline Requirements:") < dev_prompt.index("Reviewed Oracle:"), dev_prompt
        assert req_marker in dev_prompt and oracle_body.strip() in dev_prompt
        assert secret_a not in dev_prompt and secret_b not in dev_prompt

        # Large baseline (> 24 KiB) is bounded cleanly to <= 16 KiB without blowing context budget.
        repo_big = tmp_path / "repo-big"
        repo_big.mkdir()
        git(repo_big, "init", "--initial-branch=main")
        commit_files(repo_big, {"README.md": "# Large Baseline Fixture\n"})
        harness.write(
            "project.register",
            "m13-big",
            caller=harness.operator,
            expected_absent=True,
            repository_id="local-m13-big",
            name="Bounded Baseline Test",
            target_branch="main",
            workspace=str(repo_big),
            policy={},
        )
        large_reqs = [f"REQ-{i:04d}: " + ("deterministic-spec-detail " * 8) for i in range(140)]
        assert len(json.dumps(large_reqs).encode("utf-8")) > 24576
        harness.write(
            "baseline.confirm",
            "m13-big",
            expected_revision=0,
            baseline={"requirements": large_reqs},
            raw_message="Approve large baseline.",
            actor_id="owner",
        )
        big_ref = harness.query("project.status", "m13-big")["project"]["baseline_ref"]
        harness.write(
            "plan.commit",
            "m13-big",
            expected_revision=0,
            baseline_ref=big_ref,
            tasks=[task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"}],
        )
        harness.write("run.start", "m13-big", expected_revision=0)
        big_att = harness.write(
            "task.dispatch",
            "m13-big",
            task_id="t-oracle",
            expected_revision=1,
            config_groups=["g"],
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]["attempt"]
        big_ctx = harness.query("task.context", "m13-big", task_id="t-oracle", attempt_id=big_att["attempt_id"])
        big_bc = (big_ctx.get("inputs") or {}).get("baseline_content")
        assert isinstance(big_bc, str) and "REQ-0000:" in big_bc, big_ctx.get("inputs")
        assert len(big_bc.encode("utf-8")) <= 16384, len(big_bc.encode("utf-8"))
    finally:
        harness.controller.close()


def test_r46_codex_exec_analysis_readonly_sandbox_and_coco_workpacks_prompt_contract(tmp_path, monkeypatch):
    log_path = tmp_path / "codex-sandbox-log.jsonl"
    repo = tmp_path / "workspace"
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    commit_files(repo, {"README.md": "sandbox check\n", "src/core/calc.mjs": NODE_CORE_STUB})

    mock_codex = _make_executable(
        tmp_path / "mock-codex",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path({str(log_path)!r}).open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({{'argv': args}}) + '\\n')

sandbox = args[args.index('--sandbox') + 1] if '--sandbox' in args else None
cwd = Path(args[args.index('-C') + 1]) if '-C' in args else Path(os.getcwd())
if sandbox == 'workspace-write':
    marker = cwd / 'src' / 'core' / 'touched.txt'
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('updated\\n', encoding='utf-8')

print(json.dumps({{'type': 'thread.started', 'thread_id': 'm13-sb'}}), flush=True)
print(json.dumps({{
    'type': 'item.completed',
    'item': {{'type': 'agent_message', 'text': '# Analysis Output\\n\\nComplete.'}},
}}), flush=True)
print(json.dumps({{'type': 'turn.completed'}}), flush=True)
""",
    )
    monkeypatch.setattr(cli_harnesses, "_put_object", lambda context, content: "a" * 64)

    def make_context(*, task_id: str, role: str, kind: str, owned_paths: list[str]) -> dict:
        return {
            "schema_version": 1,
            "project_id": "m13-sandbox",
            "run_id": "run-1",
            "task_id": task_id,
            "task_revision": 1,
            "task_brief_digest": "b" * 64,
            "attempt_id": f"att-{task_id}",
            "authority_epoch": 1,
            "goal": f"Execute {task_id} cleanly",
            "role": role,
            "workspace": str(repo),
            "owned_paths": owned_paths,
            "inputs": {
                "baseline_ref": "c" * 64,
                "baseline_content": "Build a modular tool with optional Web UI dashboard (desktop + mobile).",
            },
            "task_brief": {"kind": kind, "deliver_to": "local"},
        }

    cases = [
        ("t-oracle", "test", "analysis", [], "read-only"),
        ("dev-analysis", "develop", "analysis", [], "read-only"),
        ("dev-core", "develop", "change", ["src/core"], "workspace-write"),
        ("t-test", "test", "verification", ["tests"], "workspace-write"),
    ]
    recorded_prompts: dict[str, str] = {}
    for task_id, role, kind, owned_paths, expected_sandbox in cases:
        ctx = make_context(task_id=task_id, role=role, kind=kind, owned_paths=owned_paths)
        ctx_file = tmp_path / f"ctx-{task_id}.json"
        res_file = tmp_path / f"res-{task_id}.json"
        ctx_file.write_text(json.dumps(ctx), encoding="utf-8")
        monkeypatch.setenv("COCO_CONTEXT_PATH", str(ctx_file))
        monkeypatch.setenv("COCO_RESULT_PATH", str(res_file))

        rc = cli_harnesses.main(
            ["run", "--adapter", "codex_exec", "--binary", str(mock_codex), "--effort", "high"]
        )
        assert rc == 0, (task_id, rc)
        entries = _read_jsonl(log_path)
        argv = entries[-1]["argv"]
        assert _sandbox_flag_value(argv) == expected_sandbox, (task_id, role, kind, owned_paths, argv)
        recorded_prompts[task_id] = argv[-1]

        # Clean untracked marker before next case so git worktree stays pristine for analysis checks.
        touched = repo / "src" / "core" / "touched.txt"
        if touched.exists():
            touched.unlink()

    # 1) `(test, analysis, owned_paths=[])`: read-only analysis instructions + `coco-workpacks` v1 schema contract.
    oracle_prompt = recorded_prompts["t-oracle"]
    assert "CoCo's Runner will automatically commit" not in oracle_prompt, oracle_prompt
    assert "leave clean tracked or untracked edits within your owned paths" not in oracle_prompt, oracle_prompt
    assert re.search(
        r"(?i)read[-\s]?only|do not (?:write|modify|edit|create)|without modifying|no file writes",
        oracle_prompt,
    ), oracle_prompt
    for token in ("coco-workpacks", "intent_decisions", "acceptance_checks", "tasks", "owned_paths"):
        assert token in oracle_prompt, (token, oracle_prompt)
    assert re.search(r"(?i)resource_policy|effort", oracle_prompt), oracle_prompt
    assert re.search(r"(?i)disjoint|non-overlapping|不相交", oracle_prompt), oracle_prompt
    assert re.search(r"(?i)1440|390|viewport|responsive|hierarchy|token|visual|ui", oracle_prompt), oracle_prompt

    # 2) `(develop, analysis, owned_paths=[])`: read-only instructions WITHOUT `coco-workpacks` schema.
    dev_analysis_prompt = recorded_prompts["dev-analysis"]
    assert "CoCo's Runner will automatically commit" not in dev_analysis_prompt, dev_analysis_prompt
    assert re.search(
        r"(?i)read[-\s]?only|do not (?:write|modify|edit|create)|without modifying|no file writes",
        dev_analysis_prompt,
    ), dev_analysis_prompt
    assert "coco-workpacks" not in dev_analysis_prompt, dev_analysis_prompt

    # 3) `(develop, change)` & `(test, verification)`: preserve write-worktree hygiene, no `coco-workpacks`.
    for write_task_id in ("dev-core", "t-test"):
        write_prompt = recorded_prompts[write_task_id]
        assert "CoCo's Runner will automatically commit" in write_prompt, (write_task_id, write_prompt)
        assert "coco-workpacks" not in write_prompt, (write_task_id, write_prompt)


# =============================================================================
# COCO-BETA-R47: Beta 10 skills alignment, anchor preservation & generality
# =============================================================================


def test_r47_skills_document_beta10_preserve_all_anchors_and_contain_zero_overfitting():
    skills_dir = REPO_ROOT / "skills"
    skill_md = (skills_dir / "SKILL.md").read_text(encoding="utf-8")
    leader_md = (skills_dir / "roles" / "leader.md").read_text(encoding="utf-8")
    common_md = (skills_dir / "common.md").read_text(encoding="utf-8")
    test_md = (skills_dir / "roles" / "test.md").read_text(encoding="utf-8")
    develop_md = (skills_dir / "roles" / "develop.md").read_text(encoding="utf-8")
    integrate_md = (skills_dir / "roles" / "integrate.md").read_text(encoding="utf-8")

    # 1) New M13 (Beta 10) capabilities documented in BOTH `skills/SKILL.md` and `skills/roles/leader.md`.
    m13_tokens = (
        "wave.advance",
        "suspect_develop_task_ids",
        "escalate_effort",
        "reopen_completed_local",
        "ui_probe",
    )
    for token in m13_tokens:
        assert token in skill_md, f"Expected {token!r} documented in skills/SKILL.md"
        assert token in leader_md, f"Expected {token!r} documented in skills/roles/leader.md"

    # 2) Preserve M6 anchors (`daemon.stop`, `oracle.register` revision, `python_executable`/`pytest`,
    #    `resources.json` heredoc starter config, CLI `scope_id` vs MCP `project_id`).
    for rel_name, text in (("SKILL.md", skill_md), ("roles/leader.md", leader_md)):
        stop_payloads = _extract_command_payload_strings(text, "daemon.stop")
        assert stop_payloads, f"Expected daemon.stop --payload in skills/{rel_name}"
        for raw in stop_payloads:
            parsed = json.loads(raw)
            validate_command_payload("daemon.stop", parsed)
            assert "request_id" not in parsed and parsed.get("scope_id") == "authority", (rel_name, parsed)

    oracle_reg_payloads = _extract_command_payload_strings(skill_md, "oracle.register")
    assert oracle_reg_payloads, "Expected oracle.register --payload anchor in skills/SKILL.md"
    for raw in oracle_reg_payloads:
        assert not re.search(r'"expected_revision"\s*:\s*1\b', raw), raw
    assert "task_revision" in skill_md and ("task.get" in skill_md or "project.brief" in skill_md)
    assert "python_executable" in skill_md and "pytest" in skill_md
    assert "scope_id" in skill_md and "project_id" in skill_md and re.search(r"(?i)\bmcp\b", skill_md)

    heredoc = re.search(
        r'cat\s*>\s*"\$COCO_HOME/resources\.json"\s*<<\'EOF\'\s*(\{.*?\})\s*EOF',
        skill_md,
        re.DOTALL,
    )
    assert heredoc is not None, "Expected starter resources.json heredoc in skills/SKILL.md"
    cfg = json.loads(heredoc.group(1))
    assert cfg.get("schemaVersion") == 1, cfg
    groups = cfg.get("groups") or {}
    assert "local" in groups and "default" not in groups, groups
    assert groups["local"].get("maxConcurrent", 0) >= 4, groups["local"]
    for role in ("test", "develop"):
        entries = (groups["local"].get("pool") or {}).get(role) or []
        assert entries, (role, groups["local"])
        assert entries[0].get("model") == "gpt-6-astra" and entries[0].get("effort") == "medium", (role, entries[0])
        for entry in entries:
            assert entry.get("harness") == "codex_exec", (role, entry)
    assert not re.search(r'"harness"\s*:\s*"codex"', skill_md)
    config_groups = re.findall(r'"config_groups"\s*:\s*(\[[^\]]+\])', skill_md)
    assert config_groups, "Expected config_groups examples in skills/SKILL.md"
    for raw in config_groups:
        assert json.loads(raw) == ["local"], raw

    # 3) Preserve M7 / M10 / M11 / M12 anchors.
    for token in ("task.complete", "change.propose", "decision.submit", "change.apply"):
        assert token in skill_md, f"M7 anchor {token!r} missing from skills/SKILL.md"

    assert "## 本地 MCP 接入（3 步）" in common_md
    assert "initialize" in common_md and "AUTH_REQUIRED" in common_md

    for token in ("local", "codex_exec", "wait_for", "include_brief", "node_test", "oracle.bind", "coco-ui-probe"):
        assert token in skill_md, f"M10/M11 anchor {token!r} missing from skills/SKILL.md"
    assert "intent_decisions" in test_md and "acceptance_checks" in test_md
    assert "coco-ui-probe" in develop_md

    for token in (
        "oracle.apply_decomposition",
        "task.batch_dispatch",
        "wave_terminal",
        "develop_task_ids",
        "candidate.freeze_local",
        "--compact",
        "--audit",
    ):
        assert token in skill_md, f"M12 anchor {token!r} missing from skills/SKILL.md"
        assert token in leader_md, f"M12 anchor {token!r} missing from skills/roles/leader.md"

    # 4) Strictly zero project-specific overfitting terms across shipped skills.
    all_skills = {
        "skills/SKILL.md": skill_md,
        "skills/roles/leader.md": leader_md,
        "skills/common.md": common_md,
        "skills/roles/test.md": test_md,
        "skills/roles/develop.md": develop_md,
        "skills/roles/integrate.md": integrate_md,
    }
    for rel_path, content in all_skills.items():
        assert not re.search(r"\bReconcile\b", content), f"Overfitting term 'Reconcile' found in {rel_path}"
        for forbidden in ("oMLX", "Arena", "chatbox"):
            assert not re.search(rf"\b{forbidden}\b", content, re.IGNORECASE), (
                f"Overfitting term {forbidden!r} found in {rel_path}"
            )
