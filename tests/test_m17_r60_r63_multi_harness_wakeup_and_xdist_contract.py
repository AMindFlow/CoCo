"""Independent Test Oracle for CoCo M17 (Beta 14): COCO-BETA-R60 through COCO-BETA-R63.

Derived strictly from `docs/specs/spike/multi-harness-wakeup-and-xdist.md`
and existing public adapter, controller, CLI, resource, and verification contracts.

Uses real Controller SQLite stores, real Git repositories and worktrees, real
isolated `verification.local` subprocesses, real local mock CLI harness binaries,
real Unix domain sockets, and real `PreviewBridge` instances.
No production files, docs, skills, or existing tests are modified.

Covers:
1. COCO-BETA-R60 (`adapters/cli_harnesses.py`, `adapters/wakeup_harnesses.py`,
   `controller/resources.py`, `controller/intent.py`, `cli/main.py`):
   - First-class `agy_exec` adapter registration and version-only `probe_harness`
     (`["--version"]` strictly, never `--help`, `1.5.24` -> verified,
     `1.2.3` -> unverified_version).
   - `resolve_cli_invocation` and `_run_agy_exec` / `adapters.cli_harnesses.main`:
     model alias normalization (`"hydrogen"`, `"agy-hydrogen"` -> `"gemini-4-hydrogen"`),
     effort normalization (`"ultra"` -> `"xhigh"`), strict flag ordering before
     `-p <prompt>`, `--mode plan --sandbox` for read-only analysis,
     `--dangerously-skip-permissions --sandbox` for writable worktrees,
     `{"status": "SUCCESS", "response": "..."}` parsing into `result_path`,
     non-zero / error classification into `adapter-outcome.json`, and
     `PreviewBridge` mounting for UI develop tasks vs skipping for pure backend.
   - `ResourceManager.candidates` harness alias equivalence (`agy` <-> `agy_exec`,
     `codex` <-> `codex_exec`, `dsh` <-> `dsh_headless`, `stdio` <-> `stdio_file`)
     and model-family constraint matching (`gemini-4-hydrogen` / `hydrogen` vs
     suffixed IDs, exact suffix isolation).
   - Cross-family `wave.acquire` routing (`caller_harness="codex"` with mixed
     `codex_exec` + `agy_exec` pool -> `native_lease` vs `cli_sandbox` with
     `adapter == "agy_exec"`, plus `caller_harness="agy"` -> `native_lease`).
   - Detached non-blocking async wakeup (`_SessionWakeup`): fast exit 0,
     slow 4.0s child detaching without SIGPIPE or kill and completing after detach,
     busy retry (`"thread is already running"`), and `cli/main.py` `remote: "auto"`
     / omitted `remote` resolution from `CODEX_REMOTE` and live Unix control socket
     while `dispatch_wakeup` itself never injects `--remote` when omitted.
2. COCO-BETA-R61 (`controller/local_verification.py`, `controller/core.py`,
   `controller/command_contracts.py`):
   - `verification.local` Playwright browser cache passthrough while keeping
     `HOME` strictly isolated to scratch directory.
   - `ui_probe.wait_ms` integer `0..15000` validation (`INPUT_INVALID` with
     `field_path == "/ui_probe/wait_ms"`) and `["--wait-ms", str(wait_ms)]`
     forwarding to `run_probe`.
   - 1-step `lease.release` with `analysis_content` / `object_ref` on
     `native_lease` `t-oracle` -> `OUTPUT_READY` + `output_object_ref` + immediate
     `oracle.apply_decomposition`, plus `INPUT_INVALID` rejections for mutual
     exclusion, non-SUCCEEDED outcomes, and `change`/`verification` tasks.
3. COCO-BETA-R62 (`adapters/cli_harnesses.py`, `skills/SKILL.md`,
   `skills/roles/leader.md`, `README.md`):
   - `_is_pure_backend_develop_task` & progressive `_build_prompt` disclosure
     (pure-backend tasks omit `coco-ui-mock-preview` / `390x844`, skip
     `PreviewBridge`, and inject concise backend craftsmanship guidance; UI tasks
     retain `coco-ui-mock-preview`, `Oracle Design Brief`,
     `docs/.agent/conventions/frontend.md`, and baseline-scoped viewports).
   - `skills/SKILL.md`, `skills/roles/leader.md`, and `README.md` M17 coverage
     (`agy_exec`, `wave.start`, `analysis_content`, `wait_ms`), prior anchors,
     compaction budget (`skills/SKILL.md` + `skills/roles/leader.md` <= 22,000 bytes),
     and strictly zero demo-specific overfitting terms.
4. COCO-BETA-R63 (`pyproject.toml`, `requirements.lock`):
   - Exact version pins for `pytest-xdist==3.8.0` and `execnet==2.1.2`.
"""

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import sys
from tempfile import TemporaryDirectory
import time
import tomllib

import pytest

import adapters.cli_harnesses as cli_harnesses
import adapters.wakeup_harnesses as wakeup_harnesses
import cli.main as cli_main
from controller.errors import DeliveryError
from controller.resources import ResourceManager
import controller.ui_probe as ui_probe
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    NODE_CORE_STUB,
    NODE_SERVER_STUB,
    NODE_UI_STUB,
    _MultiNodeDelivery,
    _render_workpacks_markdown,
    _sample_workpacks_payload,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    NODE_CORE_ONLY_TEST,
    _make_executable,
    _read_jsonl,
)
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    CLEAN_WORKBENCH_HTML,
    FORBIDDEN_DEMO_TERMS as M15_FORBIDDEN_DEMO_TERMS,
    _make_png_with_ancillary_text,
    _sample_design_brief,
)


REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_DEMO_TERMS = (
    *M15_FORBIDDEN_DEMO_TERMS,
    "Release Inspector",
    "ResourceHub",
)


# ---------------------------------------------------------------------------
# Independent M17 test helpers (no reliance on unpinned production internals)
# ---------------------------------------------------------------------------


@contextmanager
def _short_socket_dir():
    """Allocate a short temporary directory so macOS AF_UNIX sun_path stays < 104 bytes."""
    base = "/tmp" if Path("/tmp").is_dir() and os.access("/tmp", os.W_OK) else None
    with TemporaryDirectory(prefix="cc17-", dir=base) as raw_dir:
        yield Path(raw_dir)


def _block_network(monkeypatch) -> list:
    calls: list = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Probe attempted unexpected network access")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    return calls


def _make_agy_probe_binary(directory: Path, name: str, version: str) -> tuple[Path, Path]:
    log = directory / f"{name}-{version}-probe.jsonl"
    binary = _make_executable(
        directory / name,
        f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
with Path({str(log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps(args) + '\\n')
if args == ['--version']:
    print({f'agy {version}'!r})
    raise SystemExit(0)
raise SystemExit(f'Forbidden agy probe invocation: {{args!r}}')
""",
    )
    return binary, log


def _init_git_worktree(path: Path, files: dict[str, str]) -> str:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "--initial-branch=main")
    return commit_files(path, files)


def _sample_context(
    *,
    workspace: Path,
    task_id: str,
    attempt_id: str,
    role: str,
    kind: str,
    owned_paths: list[str],
    goal: str = "Execute M17 contract task",
    delivery_mode: str = "quality",
    extra_inputs: dict | None = None,
    retry_context: dict | None = None,
) -> dict:
    inputs = {
        "baseline_ref": "a" * 64,
        "baseline_content": "Deliver clean, verified backend and frontend components.",
        "delivery_mode": delivery_mode,
    }
    if extra_inputs:
        inputs.update(extra_inputs)
    ctx = {
        "schema_version": 1,
        "project_id": "m17-contract",
        "run_id": "run-m17",
        "task_id": task_id,
        "attempt_id": attempt_id,
        "task_revision": 1,
        "task_brief_digest": "b" * 64,
        "authority_epoch": 1,
        "workspace": str(workspace),
        "role": role,
        "owned_paths": owned_paths,
        "goal": goal,
        "task_brief": {"kind": kind, "deliver_to": "local"},
        "inputs": inputs,
    }
    if retry_context is not None:
        ctx["retry_context"] = retry_context
    return ctx


def _install_capturing_mock_ui_probe(monkeypatch) -> list[list[str]]:
    captured_argvs: list[list[str]] = []
    png_bytes = _make_png_with_ancillary_text("m17-mock-png")

    def fake_run_probe(argv: list[str]) -> tuple[int, dict]:
        captured_argvs.append(list(argv))
        out_arg = argv[argv.index("--out") + 1]
        vp_arg = argv[argv.index("--viewports") + 1]
        viewports = ui_probe._parse_viewports(vp_arg)
        entries = []
        for width, height in viewports:
            vp_out = ui_probe._resolve_viewport_out_path(Path(out_arg), width, height, multi=len(viewports) > 1)
            assert vp_out is not None
            vp_out.parent.mkdir(parents=True, exist_ok=True)
            vp_out.write_bytes(png_bytes)
            entries.append({
                "ok": True,
                "viewport": {"width": width, "height": height},
                "screenshot_path": str(vp_out.resolve()),
                "console_errors": [],
                "page_errors": [],
                "dom_metrics": {
                    "title": "M17 Mock",
                    "root_text_len": 42,
                    "scroll_width": width,
                    "client_width": width,
                    "horizontal_overflow": False,
                    "interactive_count": 2,
                },
                "eval_result": None,
                "audit": {
                    "zero_size_interactive_count": 0,
                    "small_tap_target_count": 0,
                    "css_custom_property_count": 4,
                    "body_contrast_ok": True,
                    "ergonomics": {
                        "applicable": True,
                        "reason": "mock",
                        "primary_cta": {"found": True, "selector": "button#run-wb-btn"},
                        "signals": [],
                        "visual_telemetry": {
                            "cta_fold_overflow_px": 0,
                            "column_bottom_gap_px": 0,
                            "max_border_nesting": 1,
                            "distinct_font_sizes": 3,
                            "mobile_visual_dom_inverted": False,
                        },
                    },
                    "ergonomics_warnings": [],
                },
                "audit_passed": True,
                "audit_issues": [],
            })
        return 0, {
            "ok": True,
            "engine": "mock-webkit",
            "target": "public/index.html",
            "viewports": entries,
            "audit_passed": True,
            "audit_issues": [],
            "ergonomics_warnings": [],
        }

    monkeypatch.setattr(ui_probe, "run_probe", fake_run_probe)
    return captured_argvs


def _setup_oracle_project(
    tmp_path: Path,
    *,
    scope: str,
    pool: dict[str, list[dict]],
    observe_harnesses: tuple[str, ...],
    max_concurrent: int = 4,
) -> tuple[ControllerFixture, _MultiNodeDelivery]:
    ctrl_dir = tmp_path / f"ctrl-{scope}"
    ctrl_dir.mkdir(parents=True, exist_ok=True)
    harness = ControllerFixture(ctrl_dir)
    config = {
        "schemaVersion": 1,
        "groups": {
            "local": {
                "maxConcurrent": max_concurrent,
                "pool": pool,
            }
        },
    }
    harness.resource_source.write_text(json.dumps(config), encoding="utf-8")
    harness.query("resources.reload", "authority", caller=harness.operator)

    p = _MultiNodeDelivery(
        harness,
        tmp_path / f"repo-{scope}",
        scope=scope,
        tasks=[
            task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
        ],
    )
    # Restore our `local` resource pool after `_MultiNodeDelivery.__init__` configures `g`.
    harness.resource_source.write_text(json.dumps(config), encoding="utf-8")
    harness.query("resources.reload", "authority", caller=harness.operator)
    for h_name in observe_harnesses:
        p.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": f"m17-fixture-{h_name}", "harness": h_name},
        )
    return harness, p


# =============================================================================
# COCO-BETA-R60: First-class `agy_exec` adapter, alias/model-family matching,
#                cross-family `wave.acquire`, detached wakeup & `remote: "auto"`
# =============================================================================


def test_r60_agy_exec_registration_and_probe_harness_version_only(tmp_path, monkeypatch):
    net_calls = _block_network(monkeypatch)

    assert "agy_exec" in cli_harnesses.ADAPTERS, cli_harnesses.ADAPTERS
    assert cli_harnesses._ADAPTER_BY_HARNESS.get("agy") == "agy_exec", cli_harnesses._ADAPTER_BY_HARNESS
    assert cli_harnesses._ADAPTER_BY_HARNESS.get("agy_exec") == "agy_exec", cli_harnesses._ADAPTER_BY_HARNESS
    assert cli_harnesses._DEFAULT_FAMILY_BY_ADAPTER.get("agy_exec") == "agy", cli_harnesses._DEFAULT_FAMILY_BY_ADAPTER
    assert cli_harnesses._DEFAULT_BINARY_BY_ADAPTER.get("agy_exec") == "agy", cli_harnesses._DEFAULT_BINARY_BY_ADAPTER

    # Verified 1.5.24 binary via both `probe_harness("agy")` and `probe_harness("agy_exec")`.
    verified_bin, verified_log = _make_agy_probe_binary(tmp_path / "verified", "agy", "1.5.24")
    for harness_arg in ("agy", "agy_exec"):
        res = cli_harnesses.probe_harness(harness_arg, binary=str(verified_bin))
        assert res["found"] is True, (harness_arg, res)
        assert res["installed"] is True, (harness_arg, res)
        assert res["adapter"] == "agy_exec", (harness_arg, res)
        assert res["family"] == "agy", (harness_arg, res)
        assert res["version"] == "1.5.24", (harness_arg, res)
        assert res["version_status"] == "verified", (harness_arg, res)
        assert res["allowed_deliver_to"] == ["local", "pr", "release"], (harness_arg, res)
        assert res["missing_receipts"] == [], (harness_arg, res)

    verified_invocations = [json.loads(line) for line in verified_log.read_text(encoding="utf-8").splitlines()]
    assert len(verified_invocations) == 2, verified_invocations
    assert all(args == ["--version"] for args in verified_invocations), (
        f"probe_harness must invoke ONLY ['--version'] for agy/agy_exec, never --help: {verified_invocations}"
    )

    # Unverified 1.2.3 binary via both `probe_harness("agy")` and `probe_harness("agy_exec")`.
    old_bin, old_log = _make_agy_probe_binary(tmp_path / "unverified", "agy", "1.2.3")
    for harness_arg in ("agy", "agy_exec"):
        res = cli_harnesses.probe_harness(harness_arg, binary=str(old_bin))
        assert res["found"] is True, (harness_arg, res)
        assert res["installed"] is True, (harness_arg, res)
        assert res["adapter"] == "agy_exec", (harness_arg, res)
        assert res["family"] == "agy", (harness_arg, res)
        assert res["version"] == "1.2.3", (harness_arg, res)
        assert res["version_status"] == "unverified_version", (harness_arg, res)
        assert res["allowed_deliver_to"] == ["local"], (harness_arg, res)

    old_invocations = [json.loads(line) for line in old_log.read_text(encoding="utf-8").splitlines()]
    assert len(old_invocations) == 2, old_invocations
    assert all(args == ["--version"] for args in old_invocations), old_invocations

    # Missing binary fails closed with zero delivery authority.
    missing = cli_harnesses.probe_harness("agy_exec", binary=str(tmp_path / "missing-agy"))
    assert missing["found"] is False, missing
    assert missing["installed"] is False, missing
    assert missing["version_status"] == "missing", missing
    assert missing["allowed_deliver_to"] == [], missing
    assert net_calls == []


def test_r60_agy_exec_invocation_normalization_flag_order_json_outputs_and_preview_bridge(tmp_path, monkeypatch):
    assert callable(getattr(cli_harnesses, "_run_agy_exec", None)), (
        "adapters.cli_harnesses must define _run_agy_exec"
    )

    stored_objects: dict[str, str] = {}

    def fake_put_object(context: dict, content: str) -> str:
        ref = hashlib.sha256(content.encode("utf-8")).hexdigest()
        stored_objects[ref] = content
        return ref

    monkeypatch.setattr(cli_harnesses, "_put_object", fake_put_object)
    monkeypatch.setattr(cli_harnesses, "_fetch_oracle", lambda _ctx: None)
    monkeypatch.setenv("COCO_TOKEN", "secret-token-must-never-leak-to-agy")

    def _run_driver(
        *,
        mock_agy: Path,
        context: dict,
        requested_model: str,
        requested_effort: str,
        case_dir: Path,
    ) -> tuple[int, dict, Path, Path]:
        resolved = cli_harnesses.resolve_cli_invocation(
            {"mode": "cli", "adapter": "agy_exec", "binary": str(mock_agy), "harness_family": "agy"},
            requested_model=requested_model,
            requested_effort=requested_effort,
        )
        argv = resolved["argv"]
        assert argv[0] == sys.executable, argv
        assert Path(argv[1]).resolve() == Path(cli_harnesses.__file__).resolve(), argv
        assert "run" in argv and "--adapter" in argv and "agy_exec" in argv, argv

        case_dir.mkdir(parents=True, exist_ok=True)
        ctx_path = case_dir / "context.json"
        res_path = case_dir / "result.json"
        outcome_path = case_dir / "adapter-outcome.json"
        ctx_path.write_text(json.dumps(context), encoding="utf-8")
        monkeypatch.setenv("COCO_CONTEXT_PATH", str(ctx_path))
        monkeypatch.setenv("COCO_RESULT_PATH", str(res_path))
        rc = cli_harnesses.main(argv[2:])
        return rc, resolved, res_path, outcome_path

    # 1) Read-only analysis (`t-oracle`, owned_paths=[]):
    #    "hydrogen" -> "gemini-4-hydrogen", "ultra" -> "xhigh", `--mode plan --sandbox`,
    #    strict flag ordering before `-p <prompt>`, JSON response stored as object output.
    ro_ws = tmp_path / "ws-readonly"
    ro_ws.mkdir()
    ro_log = tmp_path / "agy-ro.jsonl"
    ro_text = "# Frozen Architecture Analysis\nAll workpacks ready."
    mock_ro = _make_executable(
        tmp_path / "bin-ro" / "agy",
        f"""
import json, os, sys
from pathlib import Path
with Path({str(ro_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{
        'argv': sys.argv[1:],
        'has_coco_token': 'COCO_TOKEN' in os.environ,
        'preview_bridge_dir': os.environ.get('COCO_PREVIEW_BRIDGE_DIR'),
    }}) + '\\n')
print(json.dumps({{'status': 'SUCCESS', 'response': {ro_text!r}}}))
""",
    )
    ro_ctx = _sample_context(
        workspace=ro_ws,
        task_id="t-oracle",
        attempt_id="att-ro-1",
        role="test",
        kind="analysis",
        owned_paths=[],
    )
    rc_ro, _, res_ro, out_ro = _run_driver(
        mock_agy=mock_ro,
        context=ro_ctx,
        requested_model="hydrogen",
        requested_effort="ultra",
        case_dir=tmp_path / "case-ro",
    )
    assert rc_ro == 0, out_ro.read_text(encoding="utf-8") if out_ro.exists() else "no outcome"
    assert res_ro.is_file() and not out_ro.exists()
    ro_calls = _read_jsonl(ro_log)
    assert len(ro_calls) == 1, ro_calls
    assert ro_calls[0]["has_coco_token"] is False
    assert ro_calls[0]["preview_bridge_dir"] is None
    ro_args = ro_calls[0]["argv"]
    assert "-p" in ro_args, ro_args
    p_idx = ro_args.index("-p")
    assert p_idx == len(ro_args) - 2 and ro_args[p_idx + 1].strip(), (
        f"All flags must precede '-p <prompt>', got: {ro_args}"
    )
    flags_before_p = ro_args[:p_idx]
    assert flags_before_p[flags_before_p.index("--model") + 1] == "gemini-4-hydrogen", ro_args
    assert flags_before_p[flags_before_p.index("--effort") + 1] == "xhigh", ro_args
    assert flags_before_p[flags_before_p.index("--output-format") + 1] == "stream-json", ro_args
    assert "--disable-slash-commands" in flags_before_p, ro_args
    assert flags_before_p[flags_before_p.index("--mode") + 1] == "plan", ro_args
    assert "--sandbox" in flags_before_p, ro_args
    assert "--dangerously-skip-permissions" not in flags_before_p, ro_args
    assert "--add-dir" not in flags_before_p, ro_args

    ro_manifest = json.loads(res_ro.read_text(encoding="utf-8"))
    assert ro_manifest["outcome"] == "OUTPUT_READY", ro_manifest
    assert len(ro_manifest["outputs"]) == 1 and ro_manifest["outputs"][0]["kind"] == "object", ro_manifest
    assert stored_objects[ro_manifest["outputs"][0]["ref"]] == ro_text

    # 2) Writable UI develop change task (`owned_paths=["public"]`):
    #    "agy-hydrogen" -> "gemini-4-hydrogen", `--dangerously-skip-permissions --sandbox`,
    #    mounts `PreviewBridge` (`--add-dir <bridge_dir>` + `COCO_PREVIEW_BRIDGE_DIR`),
    #    detects Git worktree changes into `result_path`.
    ui_ws = tmp_path / "ws-ui"
    _init_git_worktree(ui_ws, {"public/index.html": "<!doctype html><title>Old</title>\n"})
    ui_log = tmp_path / "agy-ui.jsonl"
    mock_ui = _make_executable(
        tmp_path / "bin-ui" / "agy",
        f"""
import json, os, sys
from pathlib import Path
bridge_env = os.environ.get('COCO_PREVIEW_BRIDGE_DIR')
with Path({str(ui_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{
        'argv': sys.argv[1:],
        'preview_bridge_dir': bridge_env,
        'bridge_exists': bool(bridge_env and Path(bridge_env).is_dir()),
        'has_coco_token': 'COCO_TOKEN' in os.environ,
    }}) + '\\n')
Path('public/index.html').write_text('<!doctype html><title>New UI</title>\\n', encoding='utf-8')
print(json.dumps({{'status': 'SUCCESS', 'response': 'Updated public/index.html'}}))
""",
    )
    ui_ctx = _sample_context(
        workspace=ui_ws,
        task_id="dev-ui",
        attempt_id="att-ui-1",
        role="develop",
        kind="change",
        owned_paths=["public"],
    )
    rc_ui, _, res_ui, out_ui = _run_driver(
        mock_agy=mock_ui,
        context=ui_ctx,
        requested_model="agy-hydrogen",
        requested_effort="high",
        case_dir=tmp_path / "case-ui",
    )
    assert rc_ui == 0, out_ui.read_text(encoding="utf-8") if out_ui.exists() else "no outcome"
    assert res_ui.is_file() and not out_ui.exists()
    ui_calls = _read_jsonl(ui_log)
    assert len(ui_calls) == 1, ui_calls
    assert ui_calls[0]["has_coco_token"] is False
    assert ui_calls[0]["bridge_exists"] is True, ui_calls[0]
    ui_args = ui_calls[0]["argv"]
    ui_p_idx = ui_args.index("-p")
    assert ui_p_idx == len(ui_args) - 2 and ui_args[ui_p_idx + 1].strip(), ui_args
    ui_flags = ui_args[:ui_p_idx]
    assert ui_flags[ui_flags.index("--model") + 1] == "gemini-4-hydrogen", ui_args
    assert ui_flags[ui_flags.index("--effort") + 1] == "high", ui_args
    assert ui_flags[ui_flags.index("--output-format") + 1] == "stream-json", ui_args
    assert "--disable-slash-commands" in ui_flags, ui_args
    assert "--dangerously-skip-permissions" in ui_flags, ui_args
    assert "--sandbox" in ui_flags, ui_args
    assert "--mode" not in ui_flags, ui_args
    assert "--add-dir" in ui_flags, ui_args
    add_dir_val = ui_flags[ui_flags.index("--add-dir") + 1]
    assert add_dir_val == ui_calls[0]["preview_bridge_dir"], (add_dir_val, ui_calls[0])

    ui_manifest = json.loads(res_ui.read_text(encoding="utf-8"))
    assert ui_manifest["outcome"] == "OUTPUT_READY", ui_manifest
    assert ui_manifest["outputs"] == [{"kind": "worktree_changes", "ref": "worktree"}], ui_manifest

    # 3) Writable pure-backend develop change task (`owned_paths=["server"]`):
    #    Skips `PreviewBridge` (`--add-dir` and `COCO_PREVIEW_BRIDGE_DIR` absent).
    be_ws = tmp_path / "ws-backend"
    _init_git_worktree(be_ws, {"server/app.mjs": "export const v = 1;\n"})
    be_log = tmp_path / "agy-be.jsonl"
    mock_be = _make_executable(
        tmp_path / "bin-be" / "agy",
        f"""
import json, os, sys
from pathlib import Path
with Path({str(be_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{
        'argv': sys.argv[1:],
        'preview_bridge_dir': os.environ.get('COCO_PREVIEW_BRIDGE_DIR'),
    }}) + '\\n')
Path('server/app.mjs').write_text('export const v = 2;\\n', encoding='utf-8')
print(json.dumps({{'status': 'SUCCESS', 'response': 'Updated server/app.mjs'}}))
""",
    )
    be_ctx = _sample_context(
        workspace=be_ws,
        task_id="dev-server",
        attempt_id="att-be-1",
        role="develop",
        kind="change",
        owned_paths=["server"],
    )
    rc_be, _, res_be, out_be = _run_driver(
        mock_agy=mock_be,
        context=be_ctx,
        requested_model="gemini-4-hydrogen",
        requested_effort="medium",
        case_dir=tmp_path / "case-be",
    )
    assert rc_be == 0, out_be.read_text(encoding="utf-8") if out_be.exists() else "no outcome"
    be_calls = _read_jsonl(be_log)
    assert len(be_calls) == 1, be_calls
    assert be_calls[0]["preview_bridge_dir"] is None, be_calls[0]
    assert "--add-dir" not in be_calls[0]["argv"], be_calls[0]["argv"]
    assert "--dangerously-skip-permissions" in be_calls[0]["argv"], be_calls[0]["argv"]
    assert json.loads(res_be.read_text(encoding="utf-8"))["outputs"] == [
        {"kind": "worktree_changes", "ref": "worktree"}
    ]

    # 4) Failure classification into `adapter-outcome.json`:
    #    (a) Non-zero exit with 429 rate-limit -> RESOURCE_TRANSIENT
    mock_rate = _make_executable(
        tmp_path / "bin-rate" / "agy",
        "import sys\nsys.stderr.write('429 Too Many Requests: rate limit exceeded\\n')\nraise SystemExit(1)\n",
    )
    rc_rate, _, res_rate, out_rate = _run_driver(
        mock_agy=mock_rate,
        context=ro_ctx,
        requested_model="hydrogen",
        requested_effort="high",
        case_dir=tmp_path / "case-rate",
    )
    assert rc_rate != 0 and not res_rate.exists() and out_rate.is_file()
    assert json.loads(out_rate.read_text(encoding="utf-8"))["failure_class"] == "RESOURCE_TRANSIENT"

    #    (b) Exit 0 with JSON error status (401 auth failure) -> RESOURCE_AUTH
    mock_auth = _make_executable(
        tmp_path / "bin-auth" / "agy",
        "import json\nprint(json.dumps({'status': 'ERROR', 'error': {'code': 'UNAUTHORIZED', 'message': '401 login required'}}))\n",
    )
    rc_auth, _, res_auth, out_auth = _run_driver(
        mock_agy=mock_auth,
        context=ro_ctx,
        requested_model="hydrogen",
        requested_effort="high",
        case_dir=tmp_path / "case-auth",
    )
    assert rc_auth != 0 and not res_auth.exists() and out_auth.is_file()
    assert json.loads(out_auth.read_text(encoding="utf-8"))["failure_class"] == "RESOURCE_AUTH"

    #    (c) Exit 0 with non-JSON / non-SUCCESS stdout -> RESULT_INVALID
    mock_bad_json = _make_executable(
        tmp_path / "bin-bad-json" / "agy",
        "print('not valid json output')\n",
    )
    rc_bad, _, res_bad, out_bad = _run_driver(
        mock_agy=mock_bad_json,
        context=ro_ctx,
        requested_model="hydrogen",
        requested_effort="high",
        case_dir=tmp_path / "case-bad-json",
    )
    assert rc_bad != 0 and not res_bad.exists() and out_bad.is_file()
    assert json.loads(out_bad.read_text(encoding="utf-8"))["failure_class"] == "RESULT_INVALID"


def test_r60_resource_candidates_harness_aliases_and_model_family_matching(tmp_path):
    source = tmp_path / "resources.json"
    config = {
        "schemaVersion": 1,
        "groups": {
            "exec_names": {
                "maxConcurrent": 4,
                "pool": {
                    "develop": [
                        {"model": "gemini-4-hydrogen-high", "effort": "high", "harness": "agy_exec"},
                        {"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"},
                        {"model": "gemini-4-hydrogen-low", "effort": "low", "harness": "agy_exec"},
                        {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
                        {"model": "dsh-core", "effort": "medium", "harness": "dsh_headless"},
                        {"model": "stdio-core", "effort": "low", "harness": "stdio_file"},
                    ],
                },
            },
            "short_names": {
                "maxConcurrent": 4,
                "pool": {
                    "develop": [
                        {"model": "gemini-4-hydrogen", "effort": "high", "harness": "agy"},
                        {"model": "gemini-4-hydrogen-low", "effort": "low", "harness": "agy"},
                        {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex"},
                        {"model": "dsh-core", "effort": "medium", "harness": "dsh"},
                        {"model": "stdio-core", "effort": "low", "harness": "stdio"},
                    ],
                },
            },
        },
    }
    source.write_text(json.dumps(config), encoding="utf-8")
    rm = ResourceManager(source)
    assert rm.reload()["loaded"] is True
    for h_name in ("agy_exec", "codex_exec", "dsh_headless", "stdio_file", "agy", "codex", "dsh", "stdio"):
        rm.observe_host(source=f"m17-obs-{h_name}", harness=h_name)

    def _matched_models(group: str, constraints: dict) -> set[str]:
        res = rm.candidates("develop", [group], constraints=constraints)
        return {item["entry"]["model"] for item in res["candidates"]}

    def _matched_harnesses(group: str, constraints: dict) -> set[str]:
        res = rm.candidates("develop", [group], constraints=constraints)
        return {item["entry"]["harness"] for item in res["candidates"]}

    # 1) Harness alias equivalence (bidirectional).
    assert _matched_harnesses("exec_names", {"harness": "agy"}) == {"agy_exec"}
    assert _matched_harnesses("short_names", {"harness": "agy_exec"}) == {"agy"}
    assert _matched_harnesses("exec_names", {"harness": "codex"}) == {"codex_exec"}
    assert _matched_harnesses("short_names", {"harness": "codex_exec"}) == {"codex"}
    assert _matched_harnesses("exec_names", {"harness": "dsh"}) == {"dsh_headless"}
    assert _matched_harnesses("short_names", {"harness": "dsh_headless"}) == {"dsh"}
    assert _matched_harnesses("exec_names", {"harness": "stdio"}) == {"stdio_file"}
    assert _matched_harnesses("short_names", {"harness": "stdio_file"}) == {"stdio"}

    # 2) Model-family matching for base name & shorthand vs explicit effort suffix.
    all_hydrogen_suffixed = {"gemini-4-hydrogen-high", "gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-low"}
    assert _matched_models("exec_names", {"model": "gemini-4-hydrogen"}) == all_hydrogen_suffixed
    assert _matched_models("exec_names", {"model": "hydrogen"}) == all_hydrogen_suffixed
    assert _matched_models("exec_names", {"model": "agy-hydrogen"}) == all_hydrogen_suffixed

    # Explicit suffixed constraint matches ONLY matching suffix (never `-low` or `-xhigh`),
    # and may also match the unsuffixed base entry `"gemini-4-hydrogen"`.
    assert _matched_models("exec_names", {"model": "gemini-4-hydrogen-high"}) == {"gemini-4-hydrogen-high"}
    assert "gemini-4-hydrogen-low" not in _matched_models("exec_names", {"model": "gemini-4-hydrogen-high"})
    assert _matched_models("short_names", {"model": "gemini-4-hydrogen-high"}) == {"gemini-4-hydrogen"}


def test_r60_wave_acquire_cross_family_codex_and_agy_exec_routing(tmp_path):
    mixed_entries = [
        {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
        {"model": "gemini-4-hydrogen-high", "effort": "high", "harness": "agy_exec"},
    ]
    harness, p = _setup_oracle_project(
        tmp_path,
        scope="m17-r60-routing",
        pool={"test": mixed_entries, "develop": mixed_entries},
        observe_harnesses=("codex_exec", "agy_exec"),
        max_concurrent=4,
    )
    try:
        # Produce and freeze decomposition with codex-constrained backend + test and agy-constrained frontend.
        wp = {
            "schema_version": 1,
            "intent_decisions": [
                {"topic": "routing", "decision": "Route backend to codex and UI to agy.", "source": "user_explicit"}
            ],
            "acceptance_checks": [
                "Backend core compiles cleanly",
                "Frontend UI renders cleanly",
            ],
            "tasks": [
                {
                    "task_id": "independent_test",
                    "role": "test",
                    "kind": "verification",
                    "deliver_to": "local",
                    "goal": "Author independent verification suite.",
                    "dependencies": [],
                    "owned_paths": ["tests"],
                    "resource_policy": {"constraints": {"harness": "codex"}},
                },
                {
                    "task_id": "dev-backend",
                    "role": "develop",
                    "kind": "change",
                    "deliver_to": "local",
                    "goal": "Implement core backend module.",
                    "dependencies": [],
                    "owned_paths": ["src/core"],
                    "resource_policy": {"constraints": {"harness": "codex"}},
                },
                {
                    "task_id": "dev-frontend",
                    "role": "develop",
                    "kind": "change",
                    "deliver_to": "local",
                    "goal": "Implement frontend UI module.",
                    "dependencies": [],
                    "owned_paths": ["public"],
                    "resource_policy": {"constraints": {"harness": "agy", "model": "gemini-4-hydrogen"}},
                },
            ],
        }
        wp_ref = p.object(_render_workpacks_markdown(wp))
        t_oracle = p.get("t-oracle")
        att = p.write(
            "task.dispatch",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            config_groups=["local"],
            invocation={"mode": "native", "tool": "spawn_agent", "arguments": {"task_id": "t-oracle"}, "harness_family": "codex"},
        )["attempt"]
        begun = p.write(
            "subagent.begin",
            attempt_id=att["attempt_id"],
            expected_revision=att["revision"],
            ticket=att["ticket"],
            plan_digest=att["plan_digest"],
        )
        running = p.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle="m17-r60-oracle",
        )
        t_oracle = p.get("t-oracle")
        p.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=t_oracle["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": p.scope,
                "task_id": "t-oracle",
                "task_revision": t_oracle["task_revision"],
                "task_brief_digest": t_oracle["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": p.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": wp_ref}],
            },
        )
        p.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            author_attempt_id=running["attempt_id"],
            oracle_id="oracle-v1",
            content_ref=wp_ref,
            review_ref=p.object("Reviewed M17 routing workpacks."),
            actor_id="owner",
            raw_message="Approve M17 cross-family routing wave.",
        )

        # Caller is Codex: codex-constrained tasks get `native_lease`,
        # agy-constrained frontend task gets `cli_sandbox` backed by `adapter == "agy_exec"`.
        acq = p.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        assert acq["quota"]["granted"] == 3 and acq["quota"]["deferred"] == 0, acq
        by_task = {entry["task_id"]: entry for entry in acq["granted"]}
        assert by_task["dev-backend"]["execution_mode"] == "native_lease", by_task["dev-backend"]
        assert by_task["independent_test"]["execution_mode"] == "native_lease", by_task["independent_test"]
        assert by_task["dev-frontend"]["execution_mode"] == "cli_sandbox", by_task["dev-frontend"]

        fe_attempt = p.read("subagent.status", attempt_id=by_task["dev-frontend"]["attempt_id"])
        assert fe_attempt["invocation"]["mode"] == "cli", fe_attempt
        assert fe_attempt["invocation"]["adapter"] == "agy_exec", fe_attempt
        assert fe_attempt["invocation"].get("harness_family") == "agy", fe_attempt

        # Reverse direction: cancel & retry `dev-frontend`, then acquire with `caller_harness="agy"`
        # -> `_lease_family` maps `"agy_exec"` to `"agy"` and grants `native_lease`.
        p.write(
            "lease.release",
            releases=[{"attempt_id": by_task["dev-frontend"]["attempt_id"], "outcome": "CANCELLED"}],
        )
        p.write(
            "task.retry",
            task_id="dev-frontend",
            expected_revision=p.get("dev-frontend")["revision"],
            reason="Test agy caller native_lease matching.",
        )
        acq_agy = p.write(
            "wave.acquire",
            config_groups=["local"],
            task_ids=["dev-frontend"],
            caller_harness="agy",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        assert len(acq_agy["granted"]) == 1, acq_agy
        assert acq_agy["granted"][0]["execution_mode"] == "native_lease", acq_agy["granted"][0]
    finally:
        harness.controller.close()


def test_r60_detached_async_wakeup_busy_retry_and_cli_remote_auto(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    valid_session = "0195a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
    sample_payload = {"wave_job_id": "wj-m17-1", "scope_id": "demo", "status": "COMPLETED"}

    # 1) Fast mock CLI (<0.1s) -> returns DELIVERED immediately, and `dispatch_wakeup`
    #    does NOT inject `--remote` when omitted even if `CODEX_REMOTE` is present in env.
    fast_bin = tmp_path / "fast-bin"
    fast_log = tmp_path / "fast-codex.jsonl"
    _make_executable(
        fast_bin / "codex",
        f"""
import json, sys
from pathlib import Path
data = sys.stdin.read()
with Path({str(fast_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:], 'stdin': data}}) + '\\n')
print(json.dumps({{'type': 'turn.completed'}}))
""",
    )
    monkeypatch.setenv("PATH", f"{fast_bin}{os.pathsep}{orig_path}")
    monkeypatch.setenv("CODEX_REMOTE", "ws://127.0.0.1:9999")

    fast_receipt = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": valid_session},
        "Wave completed fast.",
        payload=sample_payload,
    )
    assert fast_receipt["delivered"] is True, fast_receipt
    assert fast_receipt["status"] == "DELIVERED", fast_receipt
    assert not fast_receipt.get("detached"), fast_receipt
    fast_calls = _read_jsonl(fast_log)
    assert len(fast_calls) == 1, fast_calls
    assert "--remote" not in fast_calls[0]["argv"], (
        f"adapters.wakeup_harnesses must stay pure and not inject --remote when omitted: {fast_calls[0]['argv']}"
    )

    # 2) Slow mock CLI (sleeps 4.0s, writes stdout/stderr AFTER parent detaches, then writes marker):
    #    `dispatch_wakeup` returns within ~3.5s with `detached=True`, child is NOT killed & survives stdout/stderr writes.
    slow_bin = tmp_path / "slow-bin"
    slow_marker = tmp_path / "slow-child-completed.json"
    slow_pid_file = tmp_path / "slow-child.pid"
    _make_executable(
        slow_bin / "codex",
        f"""
import json, os, sys, time
from pathlib import Path
_ = sys.stdin.read()
Path({str(slow_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')
time.sleep(4.0)
sys.stdout.write('post-detach stdout payload\\n')
sys.stdout.flush()
sys.stderr.write('post-detach stderr payload\\n')
sys.stderr.flush()
Path({str(slow_marker)!r}).write_text(json.dumps({{'completed': True, 'pid': os.getpid()}}), encoding='utf-8')
""",
    )
    monkeypatch.setenv("PATH", f"{slow_bin}{os.pathsep}{orig_path}")

    child_pid: int | None = None
    try:
        t0 = time.monotonic()
        slow_receipt = wakeup_harnesses.dispatch_wakeup(
            {"harness": "codex", "session_id": valid_session},
            "Wave completed slow turn.",
            payload=sample_payload,
        )
        elapsed = time.monotonic() - t0
        assert elapsed < 3.6, f"Expected detached wakeup to return within ~2.5-3.5s, took {elapsed:.2f}s"
        assert slow_receipt.get("delivered") is True, slow_receipt
        assert slow_receipt.get("status") == "DELIVERED", slow_receipt
        assert slow_receipt.get("detached") is True, slow_receipt
        child_pid = slow_receipt.get("pid")
        assert isinstance(child_pid, int) and child_pid > 0, slow_receipt
        assert not slow_marker.exists(), "Detached wakeup returned after child finished instead of detaching"

        # Wait for detached child to finish its 4.0s turn cleanly (proving it wasn't killed and hit no SIGPIPE).
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and not slow_marker.exists():
            time.sleep(0.1)
        assert slow_marker.is_file(), "Detached wakeup child was killed or died (e.g. SIGPIPE) before completing"
        marker_data = json.loads(slow_marker.read_text(encoding="utf-8"))
        assert marker_data.get("completed") is True and marker_data.get("pid") == child_pid, marker_data
    finally:
        pid_to_clean = child_pid
        if pid_to_clean is None and slow_pid_file.is_file():
            try:
                pid_to_clean = int(slow_pid_file.read_text(encoding="utf-8").strip())
            except ValueError:
                pid_to_clean = None
        if pid_to_clean:
            try:
                os.kill(pid_to_clean, 0)
            except OSError:
                pass
            else:
                try:
                    os.kill(pid_to_clean, signal.SIGTERM)
                except OSError:
                    pass

    # 3) Busy retry: attempt 1 fails with "thread is already running", attempt 2 succeeds.
    busy_bin = tmp_path / "busy-bin"
    busy_counter = tmp_path / "busy-counter.txt"
    _make_executable(
        busy_bin / "codex",
        f"""
import json, sys
from pathlib import Path
_ = sys.stdin.read()
counter = Path({str(busy_counter)!r})
attempt = int(counter.read_text(encoding='utf-8')) + 1 if counter.exists() else 1
counter.write_text(str(attempt), encoding='utf-8')
if attempt == 1:
    sys.stderr.write('Error: thread is already running an active turn\\n')
    raise SystemExit(1)
print(json.dumps({{'type': 'turn.completed', 'attempt': attempt}}))
""",
    )
    monkeypatch.setenv("PATH", f"{busy_bin}{os.pathsep}{orig_path}")
    busy_receipt = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": valid_session},
        "Retry busy wakeup.",
        payload=sample_payload,
    )
    assert busy_receipt["delivered"] is True and busy_receipt["status"] == "DELIVERED", busy_receipt
    assert int(busy_counter.read_text(encoding="utf-8")) == 2

    # Non-busy failure fails immediately without retrying.
    fail_bin = tmp_path / "fail-bin"
    fail_counter = tmp_path / "fail-counter.txt"
    _make_executable(
        fail_bin / "codex",
        f"""
import sys
from pathlib import Path
_ = sys.stdin.read()
counter = Path({str(fail_counter)!r})
attempt = int(counter.read_text(encoding='utf-8')) + 1 if counter.exists() else 1
counter.write_text(str(attempt), encoding='utf-8')
sys.stderr.write('Error: fatal unknown flag\\n')
raise SystemExit(2)
""",
    )
    monkeypatch.setenv("PATH", f"{fail_bin}{os.pathsep}{orig_path}")
    fail_receipt = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": valid_session},
        "Should fail fast.",
        payload=sample_payload,
    )
    assert fail_receipt["delivered"] is False and fail_receipt["status"] == "FAILED", fail_receipt
    assert int(fail_counter.read_text(encoding="utf-8")) == 1

    # 4) `cli/main.py` callback pre-resolution (`CODEX_THREAD_ID`, `CODEX_REMOTE`, live Unix control socket).
    fake_home = tmp_path / "cli-home"
    fake_home.mkdir(mode=0o700)
    (fake_home / "delivery.sock").write_text("", encoding="utf-8")

    captured_requests: list[tuple[str, dict]] = []

    async def fake_cli_request(command: str, payload: dict, *, home: Path):
        captured_requests.append((command, deepcopy(payload)))
        return {"accepted": True, "result": {"wave_job_id": "wj-cli", "status": "RUNNING"}}

    monkeypatch.setattr(cli_main, "request", fake_cli_request)
    monkeypatch.setenv("CODEX_THREAD_ID", valid_session)

    def _run_cli(command: str, payload: dict) -> dict:
        captured_requests.clear()
        monkeypatch.setattr(
            sys,
            "argv",
            ["deliveryctl", "--home", str(fake_home), command, "--payload", json.dumps(payload)],
        )
        cli_main.main()
        assert len(captured_requests) == 1, captured_requests
        assert captured_requests[0][0] == command
        return captured_requests[0][1]

    # (a) `remote: "auto"` prefers explicit `CODEX_REMOTE`.
    monkeypatch.setenv("CODEX_REMOTE", "ws://127.0.0.1:9123")
    sent_env = _run_cli(
        "wave.start",
        {
            "scope_id": "demo",
            "request_id": "ws-1",
            "config_groups": ["local"],
            "callback": {"harness": "codex", "session_id": "auto", "remote": "auto"},
        },
    )
    assert sent_env["callback"]["session_id"] == valid_session, sent_env
    assert sent_env["callback"]["remote"] == "ws://127.0.0.1:9123", sent_env

    # (b) With `CODEX_REMOTE` unset, live `$CODEX_HOME/app-server-control/app-server-control.sock`
    #     resolves into `unix://...` for BOTH explicit `remote: "auto"` and omitted `remote` with `session_id: "auto"`.
    monkeypatch.delenv("CODEX_REMOTE", raising=False)
    with _short_socket_dir() as codex_home:
        sock_dir = codex_home / "app-server-control"
        sock_dir.mkdir(parents=True)
        sock_path = sock_dir / "app-server-control.sock"
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            srv.bind(str(sock_path))
            srv.listen(1)
            monkeypatch.setenv("CODEX_HOME", str(codex_home))

            sent_auto = _run_cli(
                "wave.start",
                {
                    "scope_id": "demo",
                    "request_id": "ws-2",
                    "config_groups": ["local"],
                    "callback": {"harness": "codex", "session_id": "auto", "remote": "auto"},
                },
            )
            assert sent_auto["callback"]["session_id"] == valid_session, sent_auto
            auto_remote = sent_auto["callback"].get("remote", "")
            assert auto_remote.startswith("unix:///"), sent_auto
            assert Path(auto_remote.removeprefix("unix://")).resolve() == sock_path.resolve(), sent_auto

            # Omitted `remote` when `session_id == "auto"` also auto-probes live control socket (test on `wave.advance`).
            sent_omitted = _run_cli(
                "wave.advance",
                {
                    "scope_id": "demo",
                    "request_id": "wa-1",
                    "config_groups": ["local"],
                    "async_mode": True,
                    "callback": {"harness": "codex", "session_id": "auto"},
                },
            )
            assert sent_omitted["callback"]["session_id"] == valid_session, sent_omitted
            omitted_remote = sent_omitted["callback"].get("remote", "")
            assert omitted_remote.startswith("unix:///"), sent_omitted
            assert Path(omitted_remote.removeprefix("unix://")).resolve() == sock_path.resolve(), sent_omitted
        finally:
            srv.close()

    # (c) Dead/stale regular file at socket path is NOT treated as a live socket when `remote` is omitted.
    with _short_socket_dir() as stale_codex_home:
        stale_dir = stale_codex_home / "app-server-control"
        stale_dir.mkdir(parents=True)
        (stale_dir / "app-server-control.sock").write_text("not a live socket", encoding="utf-8")
        monkeypatch.setenv("CODEX_HOME", str(stale_codex_home))
        sent_stale = _run_cli(
            "wave.start",
            {
                "scope_id": "demo",
                "request_id": "ws-3",
                "config_groups": ["local"],
                "callback": {"harness": "codex", "session_id": "auto"},
            },
        )
        assert sent_stale["callback"]["session_id"] == valid_session, sent_stale
        assert "remote" not in sent_stale["callback"], sent_stale


# =============================================================================
# COCO-BETA-R61: Zeroing 3 A/B #7 micro-frictions
# =============================================================================


def test_r61_local_verification_playwright_cache_passthrough_preserves_isolated_home(tmp_path, monkeypatch):
    def _run_case(
        *,
        scope: str,
        host_home: Path,
        pw_env: str | None,
        expected_cache: Path | None,
    ) -> None:
        ctrl_dir = tmp_path / f"ctrl-{scope}"
        ctrl_dir.mkdir(parents=True, exist_ok=True)
        harness = ControllerFixture(ctrl_dir)
        try:
            p = _MultiNodeDelivery(
                harness,
                tmp_path / f"repo-{scope}",
                scope=scope,
                tasks=[
                    task("t-test", owned_paths=["tests"])
                    | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"])
                    | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            if expected_cache is not None:
                test_source = (
                    "import os\n"
                    "from pathlib import Path\n\n"
                    "def test_playwright_cache_and_isolated_home():\n"
                    f"    host_home = Path({str(host_home)!r}).resolve()\n"
                    f"    expected_cache = Path({str(expected_cache)!r}).resolve()\n"
                    "    actual_home = Path(os.environ['HOME']).resolve()\n"
                    "    assert actual_home != host_home, (actual_home, host_home)\n"
                    "    assert not actual_home.is_relative_to(host_home), (actual_home, host_home)\n"
                    "    (actual_home / 'scratch-write-check.txt').write_text('isolated', encoding='utf-8')\n"
                    "    pw_path = os.environ.get('PLAYWRIGHT_BROWSERS_PATH')\n"
                    "    assert pw_path, 'PLAYWRIGHT_BROWSERS_PATH was not passed through'\n"
                    "    assert Path(pw_path).resolve() == expected_cache, (pw_path, expected_cache)\n"
                    "    assert (Path(pw_path) / 'chromium-sentinel' / 'ready.txt').is_file()\n"
                )
            else:
                test_source = (
                    "import os\n"
                    "from pathlib import Path\n\n"
                    "def test_absent_playwright_cache_not_injected():\n"
                    f"    host_home = Path({str(host_home)!r}).resolve()\n"
                    "    actual_home = Path(os.environ['HOME']).resolve()\n"
                    "    assert actual_home != host_home\n"
                    "    assert 'PLAYWRIGHT_BROWSERS_PATH' not in os.environ, os.environ.get('PLAYWRIGHT_BROWSERS_PATH')\n"
                )
            p.produce_git("t-test", {"tests/test_pw_env.py": test_source})
            p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core"])
            p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})

            monkeypatch.setenv("HOME", str(host_home))
            if pw_env is None:
                monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
            else:
                monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", pw_env)

            ver = p.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_id="dev-core",
                test_runner="pytest",
                wall_seconds=30,
            )
            assert ver["status"] == "PASSED", (scope, ver.get("failure_class"), ver.get("stdout"), ver.get("stderr"))
            assert ver["tree_mutated"] is False
            assert not (host_home / "scratch-write-check.txt").exists(), "Host HOME was mutated!"
        finally:
            harness.controller.close()

    # 1) Default host Playwright cache (`~/Library/Caches/ms-playwright` on macOS, `~/.cache/ms-playwright` on Linux).
    host_home_default = tmp_path / "fake-host-home-default"
    rel_cache = Path("Library/Caches/ms-playwright") if sys.platform == "darwin" else Path(".cache/ms-playwright")
    default_cache = host_home_default / rel_cache
    (default_cache / "chromium-sentinel").mkdir(parents=True)
    (default_cache / "chromium-sentinel" / "ready.txt").write_text("ok\n", encoding="utf-8")
    _run_case(
        scope="m17-pw-default",
        host_home=host_home_default,
        pw_env=None,
        expected_cache=default_cache,
    )

    # 2) Explicit `PLAYWRIGHT_BROWSERS_PATH` takes precedence over host default cache.
    explicit_cache = tmp_path / "explicit-ms-playwright"
    (explicit_cache / "chromium-sentinel").mkdir(parents=True)
    (explicit_cache / "chromium-sentinel" / "ready.txt").write_text("ok\n", encoding="utf-8")
    _run_case(
        scope="m17-pw-explicit",
        host_home=host_home_default,
        pw_env=str(explicit_cache),
        expected_cache=explicit_cache,
    )

    # 3) Non-existent cache directory is NOT passed through.
    empty_host_home = tmp_path / "fake-host-home-empty"
    empty_host_home.mkdir(parents=True)
    _run_case(
        scope="m17-pw-absent",
        host_home=empty_host_home,
        pw_env=str(tmp_path / "nonexistent-pw-cache"),
        expected_cache=None,
    )


def test_r61_ui_probe_wait_ms_validation_and_forwarding(tmp_path, monkeypatch):
    captured = _install_capturing_mock_ui_probe(monkeypatch)
    ctrl_dir = tmp_path / "ctrl-r61-waitms"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r61-waitms",
            scope="m17-r61-waitms",
            tasks=[
                task("t-test", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/index.html": CLEAN_WORKBENCH_HTML})

        # Reject invalid wait_ms values with INPUT_INVALID and exact field_path `/ui_probe/wait_ms`.
        for bad_wait in (True, False, -1, 15001, "500", 250.5):
            with pytest.raises(DeliveryError) as exc_info:
                p.write(
                    "verification.local",
                    test_task_id="t-test",
                    develop_task_ids=["dev-core", "dev-ui"],
                    test_runner="node_test",
                    ui_probe={"html": "public/index.html", "viewports": ["1440x900"], "wait_ms": bad_wait},
                    wall_seconds=30,
                )
            assert exc_info.value.code == "INPUT_INVALID", (bad_wait, exc_info.value.as_dict())
            assert exc_info.value.details.get("field_path") == "/ui_probe/wait_ms", (
                bad_wait,
                exc_info.value.as_dict(),
            )
        assert captured == [], "Invalid ui_probe.wait_ms must be rejected before invoking run_probe"

        # Valid wait_ms values (0, 1500, 15000) forward `["--wait-ms", str(wait_ms)]` to `run_probe`.
        # Use an isolated ControllerFixture per sub-case so request_ids and task closures never collide.
        for idx, wait_ms in enumerate((0, 1500, 15000)):
            captured.clear()
            sub_scope = f"m17-waitms-ok-{idx}"
            sub_ctrl_dir = tmp_path / f"ctrl-waitms-{idx}"
            sub_ctrl_dir.mkdir()
            sub_harness = ControllerFixture(sub_ctrl_dir)
            try:
                sub = _MultiNodeDelivery(
                    sub_harness,
                    tmp_path / f"repo-waitms-{idx}",
                    scope=sub_scope,
                    tasks=[
                        task("t-test", owned_paths=["tests"])
                        | {"role": "test", "kind": "verification", "deliver_to": "local"},
                        task("dev-core", owned_paths=["src/core"])
                        | {"role": "develop", "kind": "change", "deliver_to": "local"},
                        task("dev-ui", owned_paths=["public"])
                        | {"role": "develop", "kind": "change", "deliver_to": "local"},
                    ],
                )
                sub.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
                sub.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
                sub.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
                sub.produce_git("dev-ui", {"public/index.html": CLEAN_WORKBENCH_HTML})

                ver = sub.write(
                    "verification.local",
                    test_task_id="t-test",
                    develop_task_ids=["dev-core", "dev-ui"],
                    test_runner="node_test",
                    ui_probe={"html": "public/index.html", "viewports": ["1440x900"], "wait_ms": wait_ms},
                    wall_seconds=30,
                )
                assert ver["status"] == "PASSED", (wait_ms, ver)
                assert len(captured) == 1, captured
                argv = captured[0]
                assert "--wait-ms" in argv, (wait_ms, argv)
                assert argv[argv.index("--wait-ms") + 1] == str(wait_ms), (wait_ms, argv)
            finally:
                sub_harness.controller.close()

        # Omitted wait_ms does not pass `--wait-ms`.
        captured.clear()
        ver_default = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe={"html": "public/index.html", "viewports": ["1440x900"]},
            wall_seconds=30,
        )
        assert ver_default["status"] == "PASSED", ver_default
        assert len(captured) == 1 and "--wait-ms" not in captured[0], captured
    finally:
        harness.controller.close()


def test_r61_lease_release_single_step_analysis_content_and_object_ref(tmp_path):
    codex_entries = [{"model": "gpt-6-astra", "effort": "high", "harness": "codex"}]
    harness, p = _setup_oracle_project(
        tmp_path,
        scope="m17-r61-analysis",
        pool={"test": codex_entries, "develop": codex_entries},
        observe_harnesses=("codex",),
        max_concurrent=2,
    )
    try:
        # 1) `command.contract` advertises `analysis_content` and `object_ref` on `lease.release` items.
        contract = harness.query("command.contract", "authority", command="lease.release")
        item_schema = contract["fields"]["releases"]["item_schema"]
        assert {"analysis_content", "object_ref"} <= set(item_schema["optional_fields"]), item_schema

        # 2) Acquire `native_lease` on `t-oracle` (`kind="analysis"`).
        acq = p.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        assert acq["quota"]["granted"] == 1 and acq["quota"]["remaining_slots"] == 1, acq
        oracle_grant = acq["granted"][0]
        assert oracle_grant["task_id"] == "t-oracle"
        assert oracle_grant["execution_mode"] == "native_lease"
        oracle_aid = oracle_grant["attempt_id"]

        wp = _sample_workpacks_payload()
        wp_md = _render_workpacks_markdown(wp)
        existing_ref = p.object(wp_md)

        # 3) Negative validation on `t-oracle`: mutual exclusion, blank content, non-SUCCEEDED outcome.
        invalid_releases = [
            {
                "attempt_id": oracle_aid,
                "outcome": "SUCCEEDED",
                "analysis_content": wp_md,
                "object_ref": existing_ref,
            },
            {
                "attempt_id": oracle_aid,
                "outcome": "SUCCEEDED",
                "analysis_content": "",
            },
            {
                "attempt_id": oracle_aid,
                "outcome": "SUCCEEDED",
                "analysis_content": "   \n  ",
            },
            {
                "attempt_id": oracle_aid,
                "outcome": "FAILED",
                "analysis_content": wp_md,
            },
            {
                "attempt_id": oracle_aid,
                "outcome": "CANCELLED",
                "object_ref": existing_ref,
            },
        ]
        for bad_item in invalid_releases:
            with pytest.raises(DeliveryError) as bad_err:
                p.write("lease.release", releases=[bad_item])
            assert bad_err.value.code == "INPUT_INVALID", (bad_item, bad_err.value.as_dict())

        # Attempt must remain active after rejected `INPUT_INVALID` calls.
        assert p.get("t-oracle")["state"] == "ACTIVE"

        # 4) Single-step `lease.release` with `analysis_content` stores object, adopts task to
        #    `OUTPUT_READY`, releases slot, returns `output_object_ref`, and enables `oracle.apply_decomposition`.
        rel = p.write(
            "lease.release",
            releases=[
                {
                    "attempt_id": oracle_aid,
                    "outcome": "SUCCEEDED",
                    "analysis_content": wp_md,
                    "summary": "Single-step oracle analysis release",
                }
            ],
        )
        assert rel["available_slots"] == 2, rel
        assert len(rel["released"]) == 1, rel
        rel_entry = rel["released"][0]
        assert rel_entry["attempt_id"] == oracle_aid
        assert rel_entry["outcome"] == "SUCCEEDED"
        out_ref = rel_entry.get("output_object_ref")
        assert isinstance(out_ref, str) and out_ref.strip(), rel_entry
        assert p.read("object.get", object_ref=out_ref)["content"] == wp_md

        t_oracle = p.get("t-oracle")
        assert t_oracle["state"] == "OUTPUT_READY", t_oracle
        att_status = p.read("subagent.status", attempt_id=oracle_aid)
        assert att_status["state"] == "SUCCEEDED" and att_status.get("terminal_confirmed") is True, att_status

        frozen = p.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            author_attempt_id=oracle_aid,
            oracle_id="oracle-v1",
            content_ref=out_ref,
            review_ref=p.object("Leader approved single-step oracle."),
            actor_id="owner",
            raw_message="Approve M17 1-step analysis release decomposition.",
        )
        assert frozen["state"] == "frozen", frozen
        assert p.get("t-test")["state"] == "READY"
        assert p.get("t-dev-core")["state"] == "READY"

        # 5) Rejects `analysis_content` and `object_ref` on `change` and `verification` tasks (`INPUT_INVALID`).
        acq_code = p.write(
            "wave.acquire",
            config_groups=["local"],
            task_ids=["t-test", "t-dev-core"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        code_by_task = {row["task_id"]: row["attempt_id"] for row in acq_code["granted"]}
        for bad_code_release in (
            {"attempt_id": code_by_task["t-dev-core"], "outcome": "SUCCEEDED", "analysis_content": "invalid on change"},
            {"attempt_id": code_by_task["t-dev-core"], "outcome": "SUCCEEDED", "object_ref": out_ref},
            {"attempt_id": code_by_task["t-test"], "outcome": "SUCCEEDED", "analysis_content": "invalid on verify"},
            {"attempt_id": code_by_task["t-test"], "outcome": "SUCCEEDED", "object_ref": out_ref},
        ):
            with pytest.raises(DeliveryError) as code_err:
                p.write("lease.release", releases=[bad_code_release])
            assert code_err.value.code == "INPUT_INVALID", (bad_code_release, code_err.value.as_dict())
    finally:
        harness.controller.close()

    # 6) Single-step `lease.release` with pre-stored `object_ref` on `native_lease` `t-oracle`.
    harness2, p2 = _setup_oracle_project(
        tmp_path,
        scope="m17-r61-objref",
        pool={"test": codex_entries, "develop": codex_entries},
        observe_harnesses=("codex",),
        max_concurrent=2,
    )
    try:
        wp2_md = _render_workpacks_markdown(_sample_workpacks_payload())
        pre_ref = p2.object(wp2_md)
        acq2 = p2.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        aid2 = acq2["granted"][0]["attempt_id"]
        rel2 = p2.write(
            "lease.release",
            releases=[{"attempt_id": aid2, "outcome": "SUCCEEDED", "object_ref": pre_ref}],
        )
        assert rel2["available_slots"] == 2, rel2
        assert rel2["released"][0].get("output_object_ref") == pre_ref, rel2
        t_oracle2 = p2.get("t-oracle")
        assert t_oracle2["state"] == "OUTPUT_READY", t_oracle2

        frozen2 = p2.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=t_oracle2["task_revision"],
            author_attempt_id=aid2,
            oracle_id="oracle-v1",
            content_ref=pre_ref,
            review_ref=p2.object("Approved object_ref release."),
            actor_id="owner",
            raw_message="Approve M17 object_ref release decomposition.",
        )
        assert frozen2["state"] == "frozen", frozen2
    finally:
        harness2.controller.close()


# =============================================================================
# COCO-BETA-R62: Pure-backend progressive disclosure & skill compaction
# =============================================================================


def test_r62_pure_backend_detection_progressive_prompt_and_preview_bridge_skip(tmp_path, monkeypatch):
    detector = getattr(cli_harnesses, "_is_pure_backend_develop_task", None)
    assert callable(detector), "adapters.cli_harnesses must define _is_pure_backend_develop_task"

    # 1) `_is_pure_backend_develop_task` classification matrix.
    for backend_paths in (
        ["server"],
        ["src/core", "db"],
        ["backend/api", "lib/storage"],
        ["cli/main.py", "engine/calc.py"],
        ["migrations", "services"],
    ):
        ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-be",
            attempt_id="att-be",
            role="develop",
            kind="change",
            owned_paths=backend_paths,
        )
        assert detector(ctx) is True, f"Expected pure backend True for {backend_paths}"

    for non_backend_case in (
        {"role": "develop", "kind": "change", "owned_paths": ["public"]},
        {"role": "develop", "kind": "change", "owned_paths": ["src/core", "public/app.js"]},
        {"role": "develop", "kind": "change", "owned_paths": ["server", "templates/index.html"]},
        {"role": "develop", "kind": "change", "owned_paths": ["server/view.tsx"]},
        {"role": "develop", "kind": "change", "owned_paths": ["frontend"]},
        {"role": "develop", "kind": "change", "owned_paths": ["components/Button.vue"]},
        {"role": "develop", "kind": "change", "owned_paths": []},
        {
            "role": "develop",
            "kind": "change",
            "owned_paths": ["server"],
            "retry_context": {"ui_probe_feedback": {"audit_passed": False, "audit_issues": ["overflow"]}},
        },
        {"role": "test", "kind": "verification", "owned_paths": ["server"]},
    ):
        ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-non-be",
            attempt_id="att-non-be",
            **non_backend_case,
        )
        assert detector(ctx) is False, f"Expected pure backend False for {non_backend_case}"

    # 2) Pure-backend `_build_prompt` omits Web UI / `coco-ui-mock-preview` / `390x844`
    #    and injects concise backend craftsmanship guidance.
    for backend_paths in (["server"], ["src/core", "db"]):
        be_ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-be",
            attempt_id="att-be",
            role="develop",
            kind="change",
            owned_paths=backend_paths,
            delivery_mode="quality",
        )
        be_prompt = cli_harnesses._build_prompt(be_ctx, "# Frozen Oracle\nBackend API contract.")
        assert "coco-ui-mock-preview" not in be_prompt, be_prompt
        assert "390x844" not in be_prompt, be_prompt
        assert "1440x900" not in be_prompt, be_prompt
        assert re.search(r"(?i)(backend|server|service|invariant|persistence|concurren|contract)", be_prompt), be_prompt

    # 3) Frontend UI `_build_prompt` preserves `coco-ui-mock-preview` & `Oracle Design Brief`,
    #    and adds `docs/.agent/conventions/frontend.md` + baseline-scoped viewport guidance.
    ui_ctx = _sample_context(
        workspace=tmp_path,
        task_id="dev-ui",
        attempt_id="att-ui",
        role="develop",
        kind="change",
        owned_paths=["public"],
        delivery_mode="quality",
        extra_inputs={"oracle_design_brief": _sample_design_brief(include_tokens=True)},
    )
    ui_prompt = cli_harnesses._build_prompt(ui_ctx, "# Frozen Oracle\nUI and API contracts.")
    assert "coco-ui-mock-preview" in ui_prompt, ui_prompt
    assert "Oracle Design Brief" in ui_prompt, ui_prompt
    assert "docs/.agent/conventions/frontend.md" in ui_prompt, ui_prompt
    assert re.search(r"(?i)viewports?", ui_prompt), ui_prompt
    assert re.search(
        r"(?is)(?:baseline|基线).{0,200}(?:viewports?|desktop|mobile|视口)|(?:viewports?|视口).{0,200}(?:baseline|基线|desktop|mobile)",
        ui_prompt,
    ), ui_prompt

    # 4) Pure-backend `codex_exec` develop task skips `PreviewBridge` (`--add-dir` & `COCO_PREVIEW_BRIDGE_DIR` absent).
    codex_ws = tmp_path / "ws-codex-be"
    _init_git_worktree(codex_ws, {"server/index.mjs": "export const ok = false;\n"})
    codex_log = tmp_path / "codex-be.jsonl"
    mock_codex = _make_executable(
        tmp_path / "bin-codex-be" / "codex",
        f"""
import json, os, sys
from pathlib import Path
with Path({str(codex_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{
        'argv': sys.argv[1:],
        'preview_bridge_dir': os.environ.get('COCO_PREVIEW_BRIDGE_DIR'),
    }}) + '\\n')
Path('server/index.mjs').write_text('export const ok = true;\\n', encoding='utf-8')
print(json.dumps({{'type': 'turn.completed'}}))
""",
    )
    monkeypatch.setattr(cli_harnesses, "_fetch_oracle", lambda _ctx: None)
    be_codex_ctx = _sample_context(
        workspace=codex_ws,
        task_id="dev-server",
        attempt_id="att-codex-be",
        role="develop",
        kind="change",
        owned_paths=["server"],
    )
    case_dir = tmp_path / "case-codex-be"
    case_dir.mkdir()
    ctx_path = case_dir / "context.json"
    res_path = case_dir / "result.json"
    ctx_path.write_text(json.dumps(be_codex_ctx), encoding="utf-8")
    monkeypatch.setenv("COCO_CONTEXT_PATH", str(ctx_path))
    monkeypatch.setenv("COCO_RESULT_PATH", str(res_path))
    resolved_codex = cli_harnesses.resolve_cli_invocation(
        {"mode": "cli", "adapter": "codex_exec", "binary": str(mock_codex), "harness_family": "codex"},
        requested_model="gpt-6.2-sol",
        requested_effort="high",
    )
    rc = cli_harnesses.main(resolved_codex["argv"][2:])
    assert rc == 0
    codex_calls = _read_jsonl(codex_log)
    assert len(codex_calls) == 1, codex_calls
    assert codex_calls[0]["preview_bridge_dir"] is None, codex_calls[0]
    assert "--add-dir" not in codex_calls[0]["argv"], codex_calls[0]["argv"]


def test_r62_skills_compaction_m17_alignment_and_zero_overfitting():
    skills_dir = REPO_ROOT / "skills"
    skill_path = skills_dir / "SKILL.md"
    leader_path = skills_dir / "roles" / "leader.md"
    readme_path = REPO_ROOT / "README.md"

    skill_bytes = len(skill_path.read_bytes())
    leader_bytes = len(leader_path.read_bytes())
    combined_bytes = skill_bytes + leader_bytes
    assert combined_bytes <= 22_000, (
        f"Expected compacted skills/SKILL.md ({skill_bytes} B) + skills/roles/leader.md ({leader_bytes} B) "
        f"= {combined_bytes} B to be <= 22,000 B"
    )

    skill_md = skill_path.read_text(encoding="utf-8")
    leader_md = leader_path.read_text(encoding="utf-8")
    test_md = (skills_dir / "roles" / "test.md").read_text(encoding="utf-8")
    develop_md = (skills_dir / "roles" / "develop.md").read_text(encoding="utf-8")
    integrate_md = (skills_dir / "roles" / "integrate.md").read_text(encoding="utf-8")
    common_md = (skills_dir / "common.md").read_text(encoding="utf-8")
    readme_md = readme_path.read_text(encoding="utf-8")

    # M17 core capabilities across SKILL.md, leader.md, and README.md.
    for name, content in (
        ("skills/SKILL.md", skill_md),
        ("skills/roles/leader.md", leader_md),
        ("README.md", readme_md),
    ):
        for token in ("agy_exec", "wave.start", "analysis_content", "wait_ms"):
            assert token in content, f"Expected M17 token {token!r} in {name}"

    # Preserve critical M11-M16 anchors after compaction.
    for name, content in (("skills/SKILL.md", skill_md), ("skills/roles/leader.md", leader_md)):
        for anchor in (
            "wave.acquire",
            "lease.release",
            "wave.advance",
            "amendment_reason",
            "delivery_mode",
            "design_profile",
            "design_brief",
            "coco-ui-mock-preview",
            "verification.screenshots",
            "review.record_visual",
            "candidate.freeze_local",
            "AGENTS.md",
        ):
            assert anchor in content, f"Prior anchor {anchor!r} lost during compaction in {name}"

    # Zero demo-specific overfitting terms across ALL skills and README.
    docs = {
        "skills/SKILL.md": skill_md,
        "skills/roles/leader.md": leader_md,
        "skills/roles/test.md": test_md,
        "skills/roles/develop.md": develop_md,
        "skills/roles/integrate.md": integrate_md,
        "skills/common.md": common_md,
        "README.md": readme_md,
    }
    for rel_path, content in docs.items():
        assert not re.search(r"\bReconcile\b", content), f"Overfitting term 'Reconcile' found in {rel_path}"
        assert not re.search(r"\bCSV\b", content), f"Overfitting term 'CSV' found in {rel_path}"
        for forbidden in FORBIDDEN_DEMO_TERMS:
            assert not re.search(re.escape(forbidden), content, re.IGNORECASE), (
                f"Overfitting term {forbidden!r} found in {rel_path}"
            )


# =============================================================================
# COCO-BETA-R63: `pytest-xdist` parallel full-regression dependency lock
# =============================================================================


def test_r63_pytest_xdist_and_execnet_pinned_in_pyproject_and_lock():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    test_deps = pyproject["project"]["optional-dependencies"]["test"]
    assert "pytest-xdist==3.8.0" in test_deps, test_deps

    lock_lines = {
        line.strip()
        for line in (REPO_ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "pytest-xdist==3.8.0" in lock_lines, sorted(lock_lines)
    assert "execnet==2.1.2" in lock_lines, sorted(lock_lines)
