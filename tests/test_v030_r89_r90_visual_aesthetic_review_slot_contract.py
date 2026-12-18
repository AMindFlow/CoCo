"""Independent Test Oracle for CoCo v0.3.0 WP3 (Issue #4): COCO-BETA-R89 & COCO-BETA-R90.

Derived strictly from `docs/specs/spike/visual-aesthetic-review-slot.md` and public
controller, daemon, resource, recovery, stage, MCP facade, and console static contracts.

EXPECTED_RED before WP3 implementation. Uses real Controller SQLite stores, real Git
workspaces, real isolated `verification.local` runs with persisted sanitized PNG
screenshots, real Runner & Daemon execution (`LocalDelivery`) with `PATH`-resolved
fake `agy`/`codex` executables, real encrypted `handoff.export` -> `handoff.import`
round-trips, and real `node --check` + DOM/CSP static checks on `controller/console_static/`.

No production files, docs, or existing test files are modified.

AC Coverage Map:
1. COCO-BETA-R89.1 (`controller/resources.py`, `controller/resource_ops.py`):
   - `resources.infer_model_family(model, harness=None)` maps `claude`/`opus`/`sonnet`/`haiku`
     -> `"claude"`, `gemini`/agy hydrogen aliases -> `"gemini"`, `gpt`/`o1`/`o3`/`o4`/`codex`
     -> `"gpt"`, `deepseek` -> `"deepseek"`, `qwen` -> `"qwen"`, unknown -> `"other"`.
   - `resources.json` accepts optional `"visual_review"` role with `schemaVersion = 1`
     while preserving `READER_VERSIONS == ("legacy-v0", 1)` and legacy configs without
     `"visual_review"`.
   - `resources.overview` and `resources.candidates(role="visual_review")` surface
     `"model_family"` while preserving nested `entry` intact.
2. COCO-BETA-R89.2 (`controller/command_contracts.py`, `mcp_facade.py`, `controller/core.py`,
   `controller/daemon.py`):
   - `review.evaluate_visual` registered in `COMMAND_CONTRACTS` (`category="verification"`,
     `scope_kind="project"`, `reject_unknown=True`, valid `example_payload`) and response
     key registry (`_RESULT_KEYS` / `_OBJECT_KEYS`), plus `mcp_facade.delivery_review_evaluate_visual`.
   - Non-leader / delegated / cross-project / authority callers fail closed with
     `PERMISSION_REQUIRED`; invalid inputs fail with `INPUT_INVALID`.
   - Graceful degradation: unconfigured `"visual_review"` -> `RESOURCE_ROLE_UNCONFIGURED`
     (recoverable guidance mentions `review.record_visual`, never falls back to `review`/`develop`);
     configured but unavailable -> `RESOURCE_UNAVAILABLE`.
   - Author/reviewer provenance & heterogeneous preference: when Develop ran on `gpt-6.2-sol`
     (`gpt`) and `"visual_review"` lists `gpt` first and available `claude-opus-5-5-high`
     (`claude`) second, `review.evaluate_visual` prefers `claude-opus-5-5-high` unless
     overridden by `ordered_option_ids`. When only same-family (`gpt`) exists,
     `policy.require_heterogeneous_visual_review=True` + `allow_same_family=False` rejects
     with `RESOURCE_FAMILY_CONFLICT`, whereas `allow_same_family=True` (or policy `False`)
     executes with `same_family_warning=True`.
3. COCO-BETA-R89.3 (`LocalDelivery` E2E):
   - Real UI project with frozen Oracle `design_brief` + `ui_locale`, user `baseline` +
     `design_profile` + `design_guidance`, Develop commit with source sentinel
     (`SECRET-DEVELOP-SOURCE-CODE-DO-NOT-PASS`), Develop attempt summary sentinel
     (`SECRET-ATTEMPT-SUMMARY-DO-NOT-PASS`), Test source sentinel
     (`SECRET-TEST-SOURCE-CODE-DO-NOT-PASS`), and persisted sanitized PNG screenshots.
   - Fake `agy` (`agy_exec`) on `PATH` verifies strict read-only flags (`--mode plan --sandbox`,
     `--add-dir` to private spool snapshot containing exact PNG bytes, zero
     `--dangerously-skip-permissions`, zero leaked `COCO_TOKEN`/`ANTIGRAVITY_CSRF_TOKEN`/
     `OPENAI_API_KEY`), strict prompt isolation (includes screenshots, Oracle `design_brief`/
     `ui_locale`, baseline/`design_profile`/`design_guidance`, `ui_probe` telemetry; excludes
     all three forbidden sentinels), strict dual-axis JSON parsing (valid fenced `PASS`,
     contradictory `PASS`+`aesthetics_passed=False`/`ergonomics_passed=False` -> `RESULT_INVALID`,
     malformed non-JSON / invalid verdict -> `RESULT_INVALID`, `NEEDS_POLISH` with empty
     `findings=[]` synthesizes non-empty `findings` and still blocks `candidate.freeze_local`),
     and portable `evidence_ref` passing `recovery._portable_object` with zero `_UNPORTABLE`
     keys or machine paths.
4. COCO-BETA-R90.1 (`controller/core.py`, `controller/project_policy.py`,
   `controller/recovery.py`, `controller/stages.py`):
   - `review.record_visual` optional `reviewer_model`/`reviewer_harness`/`reviewer_effort`,
     recording `review_source="leader_manual"`, `independent_readonly=False`, `reviewer_family`,
     `author_models`, `author_families` (100% compatible when omitted).
   - `policy={"require_independent_visual_review": True}` makes `candidate.freeze_local`
     reject `leader_manual` `PASS` with `CANDIDATE_PHASE_INCOMPLETE` and accept
     `managed_slot` (`independent_readonly=True`) `PASS`; default `policy={}` preserves
     `leader_manual` `PASS` compatibility.
   - `"visual_review"` and `"local_candidate"` in both `recovery._PORTABLE_KINDS` and
     `stages._HISTORICAL_KINDS`; real encrypted `handoff.export` -> `handoff.import`
     preserves both records and `evidence_ref` with zero machine paths or secrets.
5. COCO-BETA-R90.2 (`controller/intent.py`, `controller/console_static/`):
   - `project.brief["visual_review_summary"]` preserves legacy keys and adds
     `slot_configured`, `slot_available`, `configured_candidates`, `latest_review_source`,
     `independent_readonly`, `reviewer_provenance`, `author_provenance`;
     `details["visual_reviews"]` lists active-run reviews.
   - Pending visual review emits `EVALUATE_VISUAL_REVIEW` (`review.evaluate_visual`) when
     `slot_available=True` and preserves `RECORD_VISUAL_REVIEW` when `slot_available=False`.
   - `controller/console_static/{index.html,app.js,styles.css}` passes `node --check`,
     adds `'visual_review'` to `#rp-role`, documents `EVALUATE_VISUAL_REVIEW` &
     `RECORD_VISUAL_REVIEW` in `NEXT_ACTION_NOTES`, renders 「独立视觉审美复核」 UI card
     and `?demo=1` sample data, preserves `normOption` nested `entry` unpacking, and obeys
     strict CSP invariants.
"""

from __future__ import annotations

import asyncio
from base64 import b64decode
from copy import deepcopy
import hashlib
import inspect
from itertools import count
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import zlib

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from cli.client import request as ipc_request
import controller.command_contracts as command_contracts
from controller.core import Caller, Controller
from controller.errors import DeliveryError
import controller.local_verification as local_verification
import controller.project_policy as project_policy
import controller.recovery as recovery
import controller.resources as resources
import controller.stages as stages
import controller.ui_probe as ui_probe
import mcp_facade
from test_controller_contract import task
from test_m1_r1_home_and_launch_recovery_contract import InProcessDelivery, _resources
from test_m2_r4_local_verification_contract import commit_files, git
from test_m5_r14_console_integration_contract import (
    _extract_js_function,
    _scan_balanced,
    _strip_js_comments,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    _make_executable,
    _read_jsonl,
)
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE_STATIC = REPO_ROOT / "controller" / "console_static"
HANDOFF_HEADER = b"CoCoProjectExport\x01"

SECRET_DEV_SOURCE_SENTINEL = "SECRET-DEVELOP-SOURCE-CODE-DO-NOT-PASS"
SECRET_ATTEMPT_SUMMARY_SENTINEL = "SECRET-ATTEMPT-SUMMARY-DO-NOT-PASS"
SECRET_TEST_SOURCE_SENTINEL = "SECRET-TEST-SOURCE-CODE-DO-NOT-PASS"

BASELINE_REQ_SENTINEL = "BASELINE-REQ-MARKER: Keep primary workbench actions balanced above the fold"
DESIGN_GUIDANCE_SENTINEL = "GUIDANCE-MARKER: Crisp 1px borders and restrained neutral surface hierarchy"
ERGONOMICS_SIGNAL_SENTINEL = "ERGONOMICS-SIGNAL-MARKER: Advisory desktop column rhythm notice"


# ---------------------------------------------------------------------------
# Independent Test Helpers
# ---------------------------------------------------------------------------


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_solid_png(r: int, g: int, b: int, *, ancillary_note: str | None = None) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes([0, r, g, b]))
    parts = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    if ancillary_note:
        parts.append(_png_chunk(b"tEXt", f"Comment\x00{ancillary_note}".encode("utf-8")))
    parts.extend([_png_chunk(b"IDAT", idat), _png_chunk(b"IEND", b"")])
    return b"".join(parts)


def _sample_design_brief(*, ui_locale: str = "zh-CN") -> dict:
    return {
        "layout_archetype": "workbench",
        "design_system_basis": "DESIGN-BASIS-MARKER: GitHub Primer neutral surface hierarchy with WCAG 2.2 AA contrast",
        "exemplars": [
            {
                "name": "Linear",
                "borrow": "EXEMPLAR-MARKER: Restrained single-accent hierarchy and crisp 1px hairlines",
                "adapt_or_reject": "Keep focused single-screen workbench without multi-level sidebar chrome",
            }
        ],
        "responsive_rule": "RESPONSIVE-MARKER: Stack input pane above output pane below 768px with >=44px tap targets",
        "anti_patterns": [
            "ANTIPATTERN-MARKER: Never nest 4 or more visible bordered containers",
        ],
        "ui_locale": ui_locale,
    }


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


def _ipc(home: Path, command: str, payload: dict, *, token: str | None = None) -> dict:
    return asyncio.run(ipc_request(command, payload, home=home, token=token))


def _action_codes(brief: dict) -> list[str]:
    actions = brief.get("next_actions") or []
    return [item["code"] for item in actions if isinstance(item, dict) and "code" in item]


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


def _install_fake_ui_probe(monkeypatch) -> dict[str, bytes]:
    """Patch `controller.ui_probe.run_probe` so `verification.local` persists real sanitized PNGs cross-platform."""
    raw_by_vp = {
        "1440x900": _make_solid_png(24, 60, 48, ancillary_note="strip-desktop-meta"),
        "390x844": _make_solid_png(64, 96, 32, ancillary_note="strip-mobile-meta"),
    }
    clean_by_vp = {
        "1440x900": _make_solid_png(24, 60, 48),
        "390x844": _make_solid_png(64, 96, 32),
    }

    def fake_run_probe(argv: list[str]) -> tuple[int, dict]:
        out_arg = argv[argv.index("--out") + 1]
        vp_arg = argv[argv.index("--viewports") + 1]
        viewports = ui_probe._parse_viewports(vp_arg)
        entries = []
        for w, h in viewports:
            label = f"{w}x{h}"
            vp_out = ui_probe._resolve_viewport_out_path(Path(out_arg), w, h, multi=len(viewports) > 1)
            assert vp_out is not None
            vp_out.parent.mkdir(parents=True, exist_ok=True)
            vp_out.write_bytes(raw_by_vp.get(label, _make_solid_png(10, 20, 30)))
            entries.append({
                "ok": True,
                "viewport": {"width": w, "height": h},
                "screenshot_path": str(vp_out.resolve()),
                "console_errors": [],
                "page_errors": [],
                "dom_metrics": {
                    "title": "Balanced Workbench",
                    "root_text_len": 120,
                    "scroll_width": w,
                    "client_width": w,
                    "horizontal_overflow": False,
                    "interactive_count": 4,
                },
                "eval_result": None,
                "audit": {
                    "zero_size_interactive_count": 0,
                    "small_tap_target_count": 0,
                    "css_custom_property_count": 6,
                    "body_contrast_ok": True,
                    "ergonomics": {
                        "applicable": True,
                        "reason": "workbench",
                        "primary_cta": {"found": True, "selector": "button#run-btn"},
                        "signals": [ERGONOMICS_SIGNAL_SENTINEL] if w >= 1200 else [],
                        "visual_telemetry": {
                            "cta_fold_overflow_px": 0,
                            "column_bottom_gap_px": 12,
                            "max_border_nesting": 2,
                            "distinct_font_sizes": 4,
                            "mobile_visual_dom_inverted": False,
                        },
                    },
                    "ergonomics_warnings": [ERGONOMICS_SIGNAL_SENTINEL] if w >= 1200 else [],
                },
                "audit_passed": True,
                "audit_issues": [],
            })
        return 0, {
            "ok": True,
            "engine": "fixture-webkit",
            "target": "public/index.html",
            "viewports": entries,
            "audit_passed": True,
            "audit_issues": [],
            "ergonomics_warnings": [ERGONOMICS_SIGNAL_SENTINEL],
        }

    monkeypatch.setattr(ui_probe, "run_probe", fake_run_probe)
    return clean_by_vp


def _init_git_workspace(root: Path) -> tuple[Path, str]:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "--initial-branch=main")
    commit = commit_files(root, {"README.md": "# WP3 UI fixture\n"})
    return root, commit


def _default_pool_groups(*, visual_review: list[dict] | None = None, include_visual_role: bool = True) -> dict:
    pool: dict[str, list[dict]] = {
        "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
        "develop": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex"}],
        "review": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
    }
    if include_visual_role:
        pool["visual_review"] = (
            deepcopy(visual_review)
            if visual_review is not None
            else [{"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"}]
        )
    return {
        "local": {
            "maxConcurrent": 2,
            "pool": pool,
        }
    }


def _build_ui_verified_project(
    home: Path,
    repo_root: Path,
    res_file: Path,
    *,
    scope: str,
    groups: dict | None = None,
    observe_harnesses: tuple[str, ...] = ("codex", "agy"),
    policy: dict | None = None,
    ui_locale: str = "zh-CN",
) -> dict:
    """Create a real verified UI project in `home` with frozen Oracle `design_brief` and persisted PNG screenshots.

    Leaves `home` cleanly closed so callers can either re-open `Controller(home, res_file)`
    or launch a real `LocalDelivery(home, repo, res_file)` daemon against the exact same state.
    """
    repo, base_commit = _init_git_workspace(repo_root)
    if groups is None:
        groups = _default_pool_groups()
    res_file.write_text(json.dumps({"schemaVersion": 1, "groups": groups}, indent=2), encoding="utf-8")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)

    reqs = count(1)
    core = Controller(home, res_file)
    operator = Caller("operator", "operator")
    leader = Caller(f"leader-{scope}", "leader", scope)
    try:
        for harness in observe_harnesses:
            core.execute(
                "resources.observe",
                {
                    "scope_id": "authority",
                    "request_id": f"obs-{scope}-{harness}-{next(reqs)}",
                    "observation": {"signal": "HOST_EXPOSED", "source": "v030-wp3-fixture", "harness": harness},
                },
                operator,
            )
            core.execute(
                "harness.observe",
                {
                    "scope_id": "authority",
                    "request_id": f"hobs-{scope}-{harness}-{next(reqs)}",
                    "harness": harness,
                    "family": harness,
                    "source": "v030-wp3-fixture",
                    "version": "1.5.24" if harness == "agy" else "0.175.0",
                    "expected_revision": 0,
                },
                operator,
            )

        core.execute(
            "project.register",
            {
                "scope_id": scope,
                "request_id": f"reg-{scope}-{next(reqs)}",
                "expected_absent": True,
                "repository_id": f"local-{scope}",
                "name": f"WP3 UI {scope}",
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
                "request_id": f"base-{scope}-{next(reqs)}",
                "expected_revision": 0,
                "baseline": {"requirements": [BASELINE_REQ_SENTINEL]},
                "design_profile": "editorial_craft",
                "design_guidance": DESIGN_GUIDANCE_SENTINEL,
                "raw_message": "Approve WP3 UI fixture baseline.",
                "actor_id": "owner",
            },
            operator,
        )
        project = core.execute("project.status", {"scope_id": scope}, leader)["project"]
        core.execute(
            "plan.commit",
            {
                "scope_id": scope,
                "request_id": f"plan-{scope}-{next(reqs)}",
                "expected_revision": 0,
                "baseline_ref": project["baseline_ref"],
                "tasks": [
                    task("t-test", owned_paths=["tests"])
                    | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-ui", owned_paths=["public"])
                    | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            },
            leader,
        )
        core.execute(
            "run.start",
            {"scope_id": scope, "request_id": f"run-{scope}-{next(reqs)}", "expected_revision": 0},
            leader,
        )

        def _complete_git_task(task_id: str, role: str, files: dict[str, str], *, summary_text: str) -> tuple[dict, str]:
            trec = core.execute("task.get", {"scope_id": scope, "task_id": task_id}, leader)
            core.execute(
                "workspace.prepare",
                {
                    "scope_id": scope,
                    "request_id": f"wp-{task_id}-{next(reqs)}",
                    "task_id": task_id,
                    "expected_revision": trec["task_revision"],
                    "branch": f"coco/{task_id}",
                    "base_commit": base_commit,
                },
                leader,
            )
            trec = core.execute("task.get", {"scope_id": scope, "task_id": task_id}, leader)
            cands = core.execute(
                "resources.candidates",
                {"scope_id": scope, "role": role, "config_groups": ["local"]},
                leader,
            )["candidates"]
            assert cands, f"No available candidates for role={role}"
            opt = cands[0]
            chain = core.execute(
                "subagent.plan_chain",
                {
                    "scope_id": scope,
                    "request_id": f"chain-{task_id}-{next(reqs)}",
                    "task_id": task_id,
                    "expected_revision": trec["task_revision"],
                    "config_groups": ["local"],
                    "ordered_option_ids": [opt["option_id"]],
                    "selection_reason": f"WP3 fixture {task_id}",
                },
                leader,
            )["result"]
            reserved = core.execute(
                "subagent.reserve",
                {
                    "scope_id": scope,
                    "request_id": f"res-{task_id}-{next(reqs)}",
                    "task_id": task_id,
                    "expected_revision": trec["task_revision"],
                    "chain_id": chain["chain_id"],
                    "requested_model": opt["entry"]["model"],
                    "requested_effort": opt["entry"]["effort"],
                    "invocation": {
                        "mode": "native",
                        "tool": "invoke_subagent",
                        "arguments": {"task_id": task_id},
                        "harness_family": opt["entry"]["harness"],
                    },
                },
                leader,
            )["result"]
            begun = core.execute(
                "subagent.begin",
                {
                    "scope_id": scope,
                    "request_id": f"beg-{task_id}-{next(reqs)}",
                    "attempt_id": reserved["attempt_id"],
                    "expected_revision": reserved["revision"],
                    "ticket": reserved["ticket"],
                    "plan_digest": reserved["plan_digest"],
                },
                leader,
            )["result"]
            bound = core.execute(
                "subagent.bind",
                {
                    "scope_id": scope,
                    "request_id": f"bind-{task_id}-{next(reqs)}",
                    "attempt_id": begun["attempt_id"],
                    "expected_revision": begun["revision"],
                    "handle": f"wp3:{task_id}:{begun['attempt_id']}",
                },
                leader,
            )["result"]
            trec = core.execute("task.get", {"scope_id": scope, "task_id": task_id}, leader)
            commit_sha = commit_files(Path(trec["workspace"]), files)
            epoch = core.execute("project.status", {"scope_id": scope}, leader)["project"]["epoch"]
            core.execute(
                "task.submit_result",
                {
                    "scope_id": scope,
                    "request_id": f"sub-{task_id}-{next(reqs)}",
                    "attempt_id": bound["attempt_id"],
                    "expected_revision": trec["task_revision"],
                    "execution_ended": True,
                    "exit_code": 0,
                    "manifest": {
                        "schema_version": 1,
                        "project_id": scope,
                        "task_id": task_id,
                        "task_revision": trec["task_revision"],
                        "task_brief_digest": trec["brief_digest"],
                        "attempt_id": bound["attempt_id"],
                        "authority_epoch": epoch,
                        "outcome": "OUTPUT_READY",
                        "summary": summary_text,
                        "outputs": [{"kind": "git_commit", "ref": commit_sha}],
                    },
                },
                leader,
            )
            return bound, commit_sha

        test_code = (
            f"# {SECRET_TEST_SOURCE_SENTINEL}\n"
            "from pathlib import Path\n\n"
            "def test_ui_page_present():\n"
            '    html = Path("public/index.html").read_text(encoding="utf-8")\n'
            '    assert "Balanced Workbench" in html\n'
        )
        test_attempt, test_sha = _complete_git_task(
            "t-test",
            "test",
            {"tests/test_ui.py": test_code},
            summary_text="Independent UI test suite authored.",
        )

        test_rec = core.execute("task.get", {"scope_id": scope, "task_id": "t-test"}, leader)
        test_manifest = json.loads(
            core.execute(
                "object.get",
                {"scope_id": scope, "object_ref": test_rec["output_manifest_ref"]},
                leader,
            )["content"]
        )
        oracle_content_ref = test_manifest["outputs"][0]["ref"]
        review_ref = core.execute(
            "object.put",
            {
                "scope_id": scope,
                "request_id": f"rev-oracle-{next(reqs)}",
                "content": "Leader reviewed WP3 UI Oracle with design_brief.",
            },
            leader,
        )["result"]["object_ref"]
        design_brief = _sample_design_brief(ui_locale=ui_locale)
        core.execute(
            "oracle.register",
            {
                "scope_id": scope,
                "request_id": f"ora-{scope}-{next(reqs)}",
                "task_id": "t-test",
                "expected_revision": test_rec["task_revision"],
                "author_attempt_id": test_attempt["attempt_id"],
                "content_ref": oracle_content_ref,
                "review_ref": review_ref,
                "oracle_id": "oracle-ui-v1",
                "target_task_ids": ["dev-ui"],
                "design_brief": design_brief,
            },
            leader,
        )

        ui_html = (
            "<!doctype html>\n"
            '<html lang="zh-CN">\n'
            "<head><meta charset=\"utf-8\"><title>Balanced Workbench</title></head>\n"
            "<body>\n"
            f"  <!-- {SECRET_DEV_SOURCE_SENTINEL} -->\n"
            '  <main><h1>Balanced Workbench</h1><button id="run-btn" type="button">运行</button></main>\n'
            "</body>\n"
            "</html>\n"
        )
        dev_attempt, dev_sha = _complete_git_task(
            "dev-ui",
            "develop",
            {"public/index.html": ui_html},
            summary_text=SECRET_ATTEMPT_SUMMARY_SENTINEL,
        )

        verification = core.execute(
            "verification.local",
            {
                "scope_id": scope,
                "request_id": f"ver-{scope}-{next(reqs)}",
                "test_task_id": "t-test",
                "develop_task_id": "dev-ui",
                "test_runner": "pytest",
                "ui_probe": {
                    "html": "public/index.html",
                    "viewports": ["1440x900", "390x844"],
                    "audit": True,
                },
                "wall_seconds": 60,
            },
            leader,
        )["result"]
        assert verification["status"] == "PASSED", verification
        shots = core.execute(
            "verification.screenshots",
            {"scope_id": scope, "verification_id": verification["verification_id"]},
            leader,
        )
        assert len(shots["screenshots"]) == 2, shots

        return {
            "scope": scope,
            "repo": repo,
            "base_commit": base_commit,
            "test_sha": test_sha,
            "dev_sha": dev_sha,
            "dev_attempt_id": dev_attempt["attempt_id"],
            "verification": verification,
            "screenshots": shots["screenshots"],
            "design_brief": design_brief,
        }
    finally:
        core.close()


def _write_fake_agy_binary(bin_dir: Path, *, log_path: Path, scenario_path: Path) -> Path:
    return _make_executable(
        bin_dir / "agy",
        f"""
import hashlib, json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("1.5.24")
    raise SystemExit(0)

cfg = json.loads(Path({str(scenario_path)!r}).read_text(encoding="utf-8"))

add_dirs = []
for idx, tok in enumerate(args):
    if tok == "--add-dir" and idx + 1 < len(args):
        add_dirs.append(args[idx + 1])
    elif tok.startswith("--add-dir="):
        add_dirs.append(tok.split("=", 1)[1])

staged_files = {{}}
for d in add_dirs:
    dp = Path(d)
    if dp.is_dir():
        for child in sorted(dp.iterdir()):
            if child.is_file():
                raw = child.read_bytes()
                staged_files[child.name] = {{
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "bytes": len(raw),
                    "dir": str(dp.resolve()),
                }}

with Path({str(log_path)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{
        "argv": [sys.argv[0], *args],
        "cwd": os.getcwd(),
        "env": dict(os.environ),
        "staged_files": staged_files,
    }}) + "\\n")

if cfg.get("fail"):
    sys.stderr.write(cfg.get("error_message", "synthetic agy failure") + "\\n")
    sys.stderr.flush()
    raise SystemExit(1)

conv = cfg.get("conversation_id", "agy-v030-vr-01")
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
        "response": cfg["response_text"],
    }},
}}), flush=True)
raise SystemExit(0)
""",
    )


def _write_fake_codex_binary(bin_dir: Path, *, log_path: Path, scenario_path: Path) -> Path:
    return _make_executable(
        bin_dir / "codex",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.175.0")
    raise SystemExit(0)
if args in (["--help"], ["exec", "--help"]):
    print("exec --skip-git-repo-check --json --sandbox -s -i -C -m --add-dir")
    raise SystemExit(0)

if args and args[0] == "exec":
    workdir = Path(args[args.index("-C") + 1] if "-C" in args else os.getcwd()).resolve()
    if "--skip-git-repo-check" not in args and not any((p / ".git").exists() for p in (workdir, *workdir.parents)):
        print("Not inside a trusted directory and --skip-git-repo-check was not specified", file=sys.stderr)
        raise SystemExit(1)

cfg = json.loads(Path({str(scenario_path)!r}).read_text(encoding="utf-8"))
stdin_text = sys.stdin.read() if args and args[-1] == "-" else ""
with Path({str(log_path)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{
        "argv": [sys.argv[0], *args],
        "cwd": os.getcwd(),
        "stdin": stdin_text,
        "env": dict(os.environ),
    }}) + "\\n")

thread_id = cfg.get("thread_id", "thr-v030-vr-codex-01")
print(json.dumps({{"type": "thread.started", "thread_id": thread_id}}), flush=True)
print(json.dumps({{"type": "turn.started"}}), flush=True)
print(json.dumps({{"type": "item.started", "item": {{"id": "msg-pre-1", "type": "agent_message"}}}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"id": "msg-pre-1", "type": "agent_message", "text": "Inspecting staged screenshots before emitting dual-axis JSON..."}}}}), flush=True)
print(json.dumps({{"type": "item.started", "item": {{"id": "msg-final-1", "type": "agent_message"}}}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"id": "msg-final-1", "type": "agent_message", "text": cfg["response_text"]}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
raise SystemExit(0)
""",
    )


def _handoff_job(daemon: LocalDelivery, command: str, **payload) -> dict:
    submitted = daemon.cli(command, **payload)
    job_id = submitted["job_id"]
    scope_id = payload["scope_id"]
    deadline = time.monotonic() + 20.0
    last = None
    while time.monotonic() < deadline:
        last = daemon.cli("job.status", scope_id=scope_id, job_id=job_id)
        if last["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {command} job {job_id}: last={last!r}")


def _decrypt_bundle(bundle: Path, key_file: Path) -> dict:
    raw = bundle.read_bytes()
    assert raw.startswith(HANDOFF_HEADER), "Encrypted bundle missing CoCo header"
    nonce = raw[len(HANDOFF_HEADER) : len(HANDOFF_HEADER) + 12]
    ciphertext = raw[len(HANDOFF_HEADER) + 12 :]
    plaintext = AESGCM(key_file.read_bytes()).decrypt(nonce, ciphertext, HANDOFF_HEADER)
    return json.loads(plaintext)


def _fenced_visual_json(
    *,
    verdict: str,
    ergonomics_passed: bool,
    aesthetics_passed: bool,
    summary: str,
    findings: list[str],
) -> str:
    payload = {
        "verdict": verdict,
        "ergonomics_passed": ergonomics_passed,
        "aesthetics_passed": aesthetics_passed,
        "summary": summary,
        "findings": findings,
    }
    return f"```json\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n```"


# =============================================================================
# COCO-BETA-R89.1: Optional `visual_review` Role & `infer_model_family`
# =============================================================================


def test_r89_1_infer_model_family_all_families_and_aliases():
    """Verify `resources.infer_model_family(model, harness)` across all canonical families and aliases."""
    infer = getattr(resources, "infer_model_family", None)
    assert callable(infer), "controller.resources must expose infer_model_family(model, harness=None)"

    cases = [
        # Claude family (including Claude hosted via `agy` / `agy_exec` — model MUST win over harness!)
        ("claude-opus-5-5-high", "agy", "claude"),
        ("claude-opus-5-5-high", "agy_exec", "claude"),
        ("claude-3-7-sonnet", None, "claude"),
        ("Claude-Sonnet-4", "agy", "claude"),
        ("Claude Opus 5.5", "agy", "claude"),
        ("opus-4.5", None, "claude"),
        ("sonnet-4", None, "claude"),
        ("haiku-3.5", None, "claude"),
        # Gemini family & agy hydrogen aliases
        ("gemini-4-neon", "agy", "gemini"),
        ("gemini-4-carbon-high", None, "gemini"),
        ("Gemini-2.5-Pro", "agy", "gemini"),
        ("gemini2.5", "agy", "gemini"),
        ("hydrogen", "agy", "gemini"),
        ("hydrogen-high", "agy", "gemini"),
        ("agy/hydrogen", "agy", "gemini"),
        ("hydrogen", "agy_exec", "gemini"),
        ("agy-hydrogen", "agy", "gemini"),
        ("agy-hydrogen", None, "gemini"),
        # GPT / OpenAI reasoning & Codex family
        ("gpt-6.2-sol", "codex", "gpt"),
        ("gpt-6-astra", "codex", "gpt"),
        ("GPT 6", "codex", "gpt"),
        ("gpt4o", None, "gpt"),
        ("gpt-4o", None, "gpt"),
        ("o1-pro", None, "gpt"),
        ("o3-mini", None, "gpt"),
        ("o4-mini", None, "gpt"),
        ("codex-mini", "codex", "gpt"),
        # DeepSeek & Qwen
        ("deepseek-r1", "dsh", "deepseek"),
        ("DeepSeek-V3", None, "deepseek"),
        ("qwen3-32b", "dsh", "qwen"),
        ("Qwen-2.5-Coder", None, "qwen"),
        # Unknown / empty / None
        ("llama-3.3-70b", "dsh", "other"),
        ("mistral-large", None, "other"),
        ("", None, "other"),
        (None, None, "other"),
    ]
    for model, harness, expected in cases:
        actual = infer(model, harness) if harness is not None else infer(model)
        assert actual == expected, f"infer_model_family({model!r}, {harness!r}) -> {actual!r}, expected {expected!r}"


def test_r89_1_optional_visual_review_role_schema_compat_and_model_family_views(tmp_path):
    """Verify optional `visual_review` role, `schemaVersion=1` & legacy compatibility, and `model_family` surfacing."""
    assert resources.READER_VERSIONS == ("legacy-v0", 1), resources.READER_VERSIONS

    # 1) schemaVersion=1 WITH optional `visual_review` role validates cleanly with zero diagnostics.
    vr_res = tmp_path / "resources-v1-vr.json"
    vr_groups = {
        "local": {
            "maxConcurrent": 2,
            "pool": {
                "develop": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex"}],
                "test": [{"model": "gemini-4-neon", "effort": "xhigh", "harness": "agy"}],
                "visual_review": [
                    {"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"},
                    {"model": "gpt-6-astra", "effort": "medium", "harness": "codex"},
                    {"model": "qwen3-32b", "effort": "medium", "harness": "dsh"},
                ],
            },
        }
    }
    vr_res.write_text(json.dumps({"schemaVersion": 1, "groups": vr_groups}), encoding="utf-8")
    schema_report = resources.inspect_schema(vr_res)
    assert schema_report["valid"] is True, schema_report
    assert schema_report["source_schema"] == 1, schema_report
    assert schema_report["diagnostics"] == [], schema_report

    # 2) Legacy v1 and legacy-v0 configs WITHOUT `visual_review` stay 100% compatible.
    v1_no_vr = tmp_path / "resources-v1-no-vr.json"
    v1_no_vr.write_text(
        json.dumps({"schemaVersion": 1, "groups": _default_pool_groups(include_visual_role=False)}),
        encoding="utf-8",
    )
    assert resources.inspect_schema(v1_no_vr)["valid"] is True
    assert resources.inspect_schema(v1_no_vr)["diagnostics"] == []

    v0_no_vr = tmp_path / "resources-v0-no-vr.json"
    v0_no_vr.write_text(
        json.dumps(_default_pool_groups(include_visual_role=False)),
        encoding="utf-8",
    )
    v0_report = resources.inspect_schema(v0_no_vr)
    assert v0_report["valid"] is True and v0_report["source_schema"] == "legacy-v0", v0_report
    assert v0_report["diagnostics"] == [], v0_report

    # 3) `resources.overview` & `resources.candidates(role="visual_review")` surface `model_family` + keep nested `entry`.
    home = tmp_path / "home-r89-1"
    home.mkdir(mode=0o700)
    core = Controller(home, vr_res)
    operator = Caller("operator", "operator")
    try:
        # Observe `agy` and `codex`, leaving `dsh` unobserved so we also check `diagnose` excluded items.
        for idx, harness in enumerate(("agy", "codex"), start=1):
            core.execute(
                "resources.observe",
                {
                    "scope_id": "authority",
                    "request_id": f"obs-r89-1-{idx}",
                    "observation": {"signal": "HOST_EXPOSED", "source": "r89-1", "harness": harness},
                },
                operator,
            )

        overview = core.execute("resources.overview", {"scope_id": "authority"}, operator)
        assert overview["loaded"] is True and overview["source_schema"] == 1, overview
        expected_family_by_model = {
            "gpt-6.2-sol": "gpt",
            "gemini-4-neon": "gemini",
            "claude-opus-5-5-high": "claude",
            "gpt-6-astra": "gpt",
            "qwen3-32b": "qwen",
        }
        seen_vr_models = set()
        for opt in overview["options"]:
            assert isinstance(opt.get("entry"), dict), f"Nested `entry` must stay intact: {opt}"
            assert {"model", "effort", "harness"} <= set(opt["entry"].keys()), opt
            model = opt["entry"]["model"]
            assert opt.get("model_family") == expected_family_by_model[model], (
                f"overview option missing/wrong model_family: {opt}"
            )
            if opt["role"] == "visual_review":
                seen_vr_models.add(model)
        assert seen_vr_models == {"claude-opus-5-5-high", "gpt-6-astra", "qwen3-32b"}, seen_vr_models

        cand_resp = core.execute(
            "resources.candidates",
            {"scope_id": "authority", "role": "visual_review", "config_groups": ["local"]},
            operator,
        )
        cands = cand_resp["candidates"]
        assert len(cands) == 2, cand_resp
        for cand in cands:
            assert isinstance(cand.get("entry"), dict), cand
            assert {"model", "effort", "harness"} <= set(cand["entry"].keys()), cand
            assert cand.get("model_family") == expected_family_by_model[cand["entry"]["model"]], cand
        assert [c["model_family"] for c in cands] == ["claude", "gpt"], cands

        diag_resp = core.execute(
            "resources.diagnose",
            {"scope_id": "authority", "role": "visual_review", "config_groups": ["local"]},
            operator,
        )
        excluded = diag_resp.get("excluded_candidates") or []
        assert len(excluded) == 1 and excluded[0]["entry"]["model"] == "qwen3-32b", diag_resp
        assert excluded[0].get("model_family") == "qwen", excluded[0]
    finally:
        core.close()


# =============================================================================
# COCO-BETA-R89.2: Contract Registration, MCP Parity, Auth, Degradation & Family Routing
# =============================================================================


def test_r89_2_command_contract_mcp_parity_and_authorization(tmp_path, monkeypatch):
    """Verify `review.evaluate_visual` contract registration, MCP tool parity, input validation & auth rejection."""
    # 1) Command contract registration & validation.
    assert "review.evaluate_visual" in command_contracts.COMMAND_CONTRACTS, "Missing contract for review.evaluate_visual"
    contract = command_contracts.COMMAND_CONTRACTS["review.evaluate_visual"]
    assert contract["category"] == "verification", contract
    assert contract["scope_kind"] == "project", contract
    assert contract["reject_unknown"] is True, contract
    assert set(contract["required_fields"]) == {"scope_id", "request_id", "config_groups"}, contract
    expected_optional = {
        "run_id",
        "verification_id",
        "constraints",
        "ordered_option_ids",
        "allow_same_family",
        "timeout_seconds",
    }
    assert expected_optional <= set(contract["optional_fields"]), contract["optional_fields"]
    example = contract["example_payload"]
    assert isinstance(example, dict) and example, contract
    for req_field in contract["required_fields"]:
        assert req_field in example, (req_field, example)
    # Example payload must pass contract validator cleanly.
    command_contracts.validate_command_payload("review.evaluate_visual", deepcopy(example))

    assert (
        "review.evaluate_visual" in command_contracts._RESULT_KEYS
        or "review.evaluate_visual" in command_contracts._OBJECT_KEYS
    ), "review.evaluate_visual must be registered in _RESULT_KEYS or _OBJECT_KEYS"

    # Verify via `command.list` and `command.contract`.
    home_contract = tmp_path / "home-contract"
    home_contract.mkdir(mode=0o700)
    service = InProcessDelivery(home_contract, tmp_path, _resources(tmp_path / "contract-res.json"))
    try:
        listed = service.cli("command.list", scope_id="authority", category="verification", names_only=True)
        assert "review.evaluate_visual" in listed["commands"], listed
        inspected = service.cli("command.contract", scope_id="authority", command="review.evaluate_visual")
        shape = inspected["response_shape"]
        declared_keys = set(shape.get("result_keys") or shape.get("top_level_keys") or [])
        assert {"review_id", "verification_id", "verdict", "review_source", "evidence_ref"} <= declared_keys, shape
    finally:
        service.close()

    # 2) MCP facade tool registration & argument forwarding.
    fn = getattr(mcp_facade, "delivery_review_evaluate_visual", None)
    assert callable(fn) and inspect.iscoroutinefunction(fn), "Missing async MCP tool delivery_review_evaluate_visual"
    registered_tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
    assert "delivery_review_evaluate_visual" in registered_tools, list(registered_tools)
    props = set(registered_tools["delivery_review_evaluate_visual"].inputSchema["properties"])
    assert {
        "project_id",
        "request_id",
        "config_groups",
        "run_id",
        "verification_id",
        "constraints",
        "ordered_option_ids",
        "allow_same_family",
        "timeout_seconds",
    } <= props, props

    captured: list[tuple[str, dict]] = []

    async def fake_mcp_request(command, payload, home=None, token=None):
        captured.append((command, deepcopy(payload)))
        return {"accepted": True, "result": {"review_id": "vr-mcp-1", "verdict": "PASS"}}

    monkeypatch.setenv("COCO_TOKEN", "tok-v030-wp3-mcp")
    monkeypatch.setattr(mcp_facade, "request", fake_mcp_request)
    mcp_resp = asyncio.run(
        mcp_facade.delivery_review_evaluate_visual(
            project_id="demo",
            request_id="mcp-vr-1",
            config_groups=["local"],
            verification_id="a" * 64,
            allow_same_family=True,
            timeout_seconds=120,
        )
    )
    assert mcp_resp["result"]["review_id"] == "vr-mcp-1", mcp_resp
    assert len(captured) == 1 and captured[0][0] == "review.evaluate_visual", captured
    assert captured[0][1]["scope_id"] == "demo", captured[0]
    assert captured[0][1]["request_id"] == "mcp-vr-1", captured[0]
    assert captured[0][1]["config_groups"] == ["local"], captured[0]
    assert captured[0][1]["verification_id"] == "a" * 64, captured[0]
    assert captured[0][1]["allow_same_family"] is True, captured[0]
    assert captured[0][1]["timeout_seconds"] == 120, captured[0]
    monkeypatch.delenv("COCO_TOKEN", raising=False)

    # 3) Real `LocalDelivery` authorization (`PERMISSION_REQUIRED`) & input validation (`INPUT_INVALID`).
    _install_fake_ui_probe(monkeypatch)
    with TemporaryDirectory(prefix="cc-v030-r89-auth-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r89-auth.json"
        info = _build_ui_verified_project(home, tmp_path / "repo-r89-auth", res_file, scope="vr-auth")
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            # Register non-leader, delegated, and cross-project credentials directly in connections.json.
            creds_path = daemon.home / "connections.json"
            creds = json.loads(creds_path.read_text(encoding="utf-8"))
            unauthorized_tokens = {
                "tok-dev-worker": {"identity": "dev-worker", "role": "develop", "project_id": "vr-auth", "task_id": "dev-ui", "delegated": True},
                "tok-test-worker": {"identity": "test-worker", "role": "test", "project_id": "vr-auth", "task_id": "t-test", "delegated": False},
                "tok-integrate": {"identity": "integrator", "role": "integrate", "project_id": "vr-auth", "delegated": False},
                "tok-delegated-leader": {"identity": "del-leader", "role": "leader", "project_id": "vr-auth", "task_id": "dev-ui", "delegated": True},
                "tok-other-leader": {"identity": "other-leader", "role": "leader", "project_id": "other-proj", "delegated": False},
            }
            creds.update(unauthorized_tokens)
            creds_path.write_text(json.dumps(creds), encoding="utf-8")
            os.chmod(creds_path, 0o600)

            for idx, (tok, meta) in enumerate(unauthorized_tokens.items(), start=1):
                with pytest.raises(DeliveryError) as err:
                    _ipc(
                        daemon.home,
                        "review.evaluate_visual",
                        {
                            "scope_id": "vr-auth",
                            "request_id": f"unauth-{idx}",
                            "config_groups": ["local"],
                        },
                        token=tok,
                    )
                assert err.value.code == "PERMISSION_REQUIRED", (meta, err.value.as_dict())

            # Authority scope MUST fail closed with `PERMISSION_REQUIRED`.
            with pytest.raises(DeliveryError) as err_auth:
                _ipc(
                    daemon.home,
                    "review.evaluate_visual",
                    {
                        "scope_id": "authority",
                        "request_id": "unauth-authority",
                        "config_groups": ["local"],
                    },
                )
            assert err_auth.value.code == "PERMISSION_REQUIRED", err_auth.value.as_dict()

            # Invalid payloads rejected with `INPUT_INVALID`.
            invalid_cases = [
                {"config_groups": [], "request_id": "bad-empty-groups"},
                {"config_groups": ["local"], "timeout_seconds": 9, "request_id": "bad-timeout-low"},
                {"config_groups": ["local"], "timeout_seconds": 3601, "request_id": "bad-timeout-high"},
                {"config_groups": ["local"], "allow_same_family": "yes", "request_id": "bad-bool"},
                {"config_groups": ["local"], "unknown_field": 1, "request_id": "bad-unknown"},
                {"config_groups": ["local"], "argv": ["sh", "-c", "id"], "request_id": "bad-raw-argv"},
            ]
            for bad in invalid_cases:
                with pytest.raises(DeliveryError) as err_in:
                    _ipc(daemon.home, "review.evaluate_visual", {"scope_id": "vr-auth", **bad})
                assert err_in.value.code == "INPUT_INVALID", (bad, err_in.value.as_dict())
        finally:
            daemon.close()


def test_r89_2_graceful_degradation_unconfigured_and_unavailable(tmp_path, monkeypatch):
    """Verify `RESOURCE_ROLE_UNCONFIGURED` (mentions `review.record_visual`) and `RESOURCE_UNAVAILABLE` without fallback."""
    _install_fake_ui_probe(monkeypatch)

    # Case A: `"visual_review"` role NOT configured (even though `"review"` and `"develop"` ARE configured & observed).
    with TemporaryDirectory(prefix="cc-v030-r89-unconf-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r89-unconf.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r89-unconf",
            res_file,
            scope="vr-unconf",
            groups=_default_pool_groups(include_visual_role=False),
            observe_harnesses=("codex",),
        )
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            with pytest.raises(DeliveryError) as err_unconf:
                _ipc(
                    daemon.home,
                    "review.evaluate_visual",
                    {
                        "scope_id": "vr-unconf",
                        "request_id": "eval-unconf-1",
                        "config_groups": ["local"],
                    },
                )
            assert err_unconf.value.code == "RESOURCE_ROLE_UNCONFIGURED", err_unconf.value.as_dict()
            serialized = json.dumps(err_unconf.value.as_dict(), ensure_ascii=False)
            assert "review.record_visual" in serialized, (
                f"RESOURCE_ROLE_UNCONFIGURED must guide caller to review.record_visual: {err_unconf.value.as_dict()}"
            )
        finally:
            daemon.close()

    # Case B: `"visual_review"` role IS configured, but its harness (`agy`) is NOT observed -> `RESOURCE_UNAVAILABLE`.
    with TemporaryDirectory(prefix="cc-v030-r89-unavail-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r89-unavail.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r89-unavail",
            res_file,
            scope="vr-unavail",
            groups=_default_pool_groups(
                visual_review=[{"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"}],
            ),
            observe_harnesses=("codex",),  # `agy` deliberately unobserved!
        )
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            with pytest.raises(DeliveryError) as err_unavail:
                _ipc(
                    daemon.home,
                    "review.evaluate_visual",
                    {
                        "scope_id": "vr-unavail",
                        "request_id": "eval-unavail-1",
                        "config_groups": ["local"],
                    },
                )
            assert err_unavail.value.code == "RESOURCE_UNAVAILABLE", err_unavail.value.as_dict()
            details = err_unavail.value.details
            assert isinstance(details, dict) and details.get("recoverable_action"), err_unavail.value.as_dict()
        finally:
            daemon.close()


def test_r89_2_heterogeneous_preference_override_and_same_family_policy(tmp_path, monkeypatch):
    """Verify automatic heterogeneous candidate preference, explicit `ordered_option_ids` override, and same-family policy."""
    _install_fake_ui_probe(monkeypatch)

    bin_dir = tmp_path / "bin-r89-hetero"
    agy_log = tmp_path / "agy-hetero.jsonl"
    agy_scenario = tmp_path / "agy-hetero-scenario.json"
    codex_log = tmp_path / "codex-hetero.jsonl"
    codex_scenario = tmp_path / "codex-hetero-scenario.json"
    _write_fake_agy_binary(bin_dir, log_path=agy_log, scenario_path=agy_scenario)
    _write_fake_codex_binary(bin_dir, log_path=codex_log, scenario_path=codex_scenario)

    pass_json = _fenced_visual_json(
        verdict="PASS",
        ergonomics_passed=True,
        aesthetics_passed=True,
        summary="Clean heterogeneous visual hierarchy across desktop and mobile.",
        findings=[],
    )
    agy_scenario.write_text(json.dumps({"response_text": pass_json}), encoding="utf-8")
    codex_scenario.write_text(json.dumps({"response_text": pass_json}), encoding="utf-8")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    # Part 1: Same-family (`gpt`) listed FIRST in `visual_review`, heterogeneous (`claude`) listed SECOND.
    mixed_groups = _default_pool_groups(
        visual_review=[
            {"model": "gpt-6-astra", "effort": "medium", "harness": "codex"},
            {"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"},
        ]
    )
    with TemporaryDirectory(prefix="cc-v030-r89-het-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r89-het.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r89-het",
            res_file,
            scope="vr-het",
            groups=mixed_groups,
            observe_harnesses=("codex", "agy"),
            policy={},
        )
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            cands = _ipc(
                daemon.home,
                "resources.candidates",
                {"scope_id": "vr-het", "role": "visual_review", "config_groups": ["local"]},
            )["candidates"]
            assert [c["entry"]["model"] for c in cands] == ["gpt-6-astra", "claude-opus-5-5-high"], cands
            gpt_opt_id = cands[0]["option_id"]
            claude_opt_id = cands[1]["option_id"]

            # 1a) Default selection automatically prefers heterogeneous `claude-opus-5-5-high` over first-listed `gpt`.
            res_auto = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-het",
                    "request_id": "eval-auto-het",
                    "config_groups": ["local"],
                },
            )
            assert res_auto.get("accepted") is True, res_auto
            vr_auto = res_auto["result"]
            assert vr_auto["verdict"] == "PASS", vr_auto
            assert vr_auto["reviewer_model"] == "claude-opus-5-5-high", vr_auto
            assert vr_auto["reviewer_family"] == "claude", vr_auto
            assert vr_auto["option_id"] == claude_opt_id, vr_auto
            assert vr_auto["author_models"] == ["gpt-6.2-sol"], vr_auto
            assert vr_auto["author_families"] == ["gpt"], vr_auto
            assert vr_auto["same_family_warning"] is False, vr_auto
            assert len(_read_jsonl(agy_log)) == 1, "Expected agy to run for heterogeneous preference"
            assert not codex_log.exists(), "Same-family codex must NOT run when heterogeneous claude is available"

            # 1b) Explicit `ordered_option_ids=[gpt_opt_id]` overrides automatic heterogeneous preference.
            res_override = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-het",
                    "request_id": "eval-override-gpt",
                    "config_groups": ["local"],
                    "ordered_option_ids": [gpt_opt_id],
                },
            )
            vr_override = res_override["result"]
            assert vr_override["reviewer_model"] == "gpt-6-astra", vr_override
            assert vr_override["reviewer_family"] == "gpt", vr_override
            assert vr_override["option_id"] == gpt_opt_id, vr_override
            assert vr_override["author_families"] == ["gpt"], vr_override
            assert vr_override["same_family_warning"] is True, vr_override
            assert len(_read_jsonl(codex_log)) == 1, "Explicit ordered_option_ids must invoke codex"
            assert len(_read_jsonl(agy_log)) == 1, "agy must not be called on explicit gpt override"
        finally:
            daemon.close()

    # Part 2: ONLY same-family (`gpt`) candidate in `visual_review`.
    same_family_groups = _default_pool_groups(
        visual_review=[{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}]
    )

    # 2a) `policy.require_heterogeneous_visual_review=True`: rejects without `allow_same_family`, allows with True.
    with TemporaryDirectory(prefix="cc-v030-r89-same-strict-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r89-same-strict.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r89-same-strict",
            res_file,
            scope="vr-same-strict",
            groups=same_family_groups,
            observe_harnesses=("codex",),
            policy={"require_heterogeneous_visual_review": True},
        )
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            codex_before = len(_read_jsonl(codex_log)) if codex_log.exists() else 0
            with pytest.raises(DeliveryError) as err_conflict:
                _ipc(
                    daemon.home,
                    "review.evaluate_visual",
                    {
                        "scope_id": "vr-same-strict",
                        "request_id": "eval-same-reject",
                        "config_groups": ["local"],
                        "allow_same_family": False,
                    },
                )
            assert err_conflict.value.code == "RESOURCE_FAMILY_CONFLICT", err_conflict.value.as_dict()
            codex_after_reject = len(_read_jsonl(codex_log)) if codex_log.exists() else 0
            assert codex_after_reject == codex_before, "Conflict rejection must not spawn child process"

            res_allowed = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-same-strict",
                    "request_id": "eval-same-allow",
                    "config_groups": ["local"],
                    "allow_same_family": True,
                },
            )
            vr_allowed = res_allowed["result"]
            assert vr_allowed["reviewer_family"] == "gpt", vr_allowed
            assert vr_allowed["author_families"] == ["gpt"], vr_allowed
            assert vr_allowed["same_family_warning"] is True, vr_allowed
            assert len(_read_jsonl(codex_log)) == codex_before + 1
        finally:
            daemon.close()

    # 2b) Default `policy={}` (`require_heterogeneous_visual_review=False`): executes with `same_family_warning=True`.
    with TemporaryDirectory(prefix="cc-v030-r89-same-default-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r89-same-default.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r89-same-default",
            res_file,
            scope="vr-same-default",
            groups=same_family_groups,
            observe_harnesses=("codex",),
            policy={},
        )
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            res_default = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-same-default",
                    "request_id": "eval-same-default",
                    "config_groups": ["local"],
                },
            )
            vr_default = res_default["result"]
            assert vr_default["reviewer_family"] == "gpt", vr_default
            assert vr_default["same_family_warning"] is True, vr_default
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R89.3: Strict Context Isolation, Runner Execution & Dual-Axis JSON
# =============================================================================


def test_r89_3_strict_context_isolation_readonly_runner_and_dual_axis_json_parsing(tmp_path, monkeypatch):
    """Real `LocalDelivery` E2E: strict read-only `agy_exec` flags, zero code/summary leakage, JSON parsing & portable evidence."""
    clean_pngs = _install_fake_ui_probe(monkeypatch)

    bin_dir = tmp_path / "bin-r89-3"
    agy_log = tmp_path / "agy-r89-3.jsonl"
    agy_scenario = tmp_path / "agy-r89-3-scenario.json"
    _write_fake_agy_binary(bin_dir, log_path=agy_log, scenario_path=agy_scenario)

    csrf_secret = "v030-wp3-csrf-secret-991122"
    openai_secret = "sk-proj-v030Wp3OpenAiSecretKey9876543210"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", csrf_secret)
    monkeypatch.setenv("OPENAI_API_KEY", openai_secret)

    with TemporaryDirectory(prefix="cc-v030-r89-3-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r89-3.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r89-3",
            res_file,
            scope="vr-iso",
            groups=_default_pool_groups(
                visual_review=[{"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"}],
            ),
            observe_harnesses=("codex", "agy"),
            policy={},
            ui_locale="zh-CN",
        )
        verification = info["verification"]
        expected_binding = local_verification.visual_review_binding(verification)
        expected_shot_shas = {s["sha256"] for s in info["screenshots"]}
        assert expected_shot_shas == {hashlib.sha256(b).hexdigest() for b in clean_pngs.values()}

        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()

            # 1) Contradictory JSON (`verdict="PASS"` with `aesthetics_passed=False` or `ergonomics_passed=False`),
            #    malformed non-JSON, and invalid verdict MUST be rejected with `RESULT_INVALID` and persist ZERO records.
            bad_outputs = [
                (
                    "contradict-aesthetics",
                    _fenced_visual_json(
                        verdict="PASS",
                        ergonomics_passed=True,
                        aesthetics_passed=False,
                        summary="Visual hierarchy is muddy.",
                        findings=["Weak contrast on secondary controls"],
                    ),
                ),
                (
                    "contradict-ergonomics",
                    _fenced_visual_json(
                        verdict="PASS",
                        ergonomics_passed=False,
                        aesthetics_passed=True,
                        summary="Primary button overflows viewport.",
                        findings=["CTA clipped on 390x844"],
                    ),
                ),
                (
                    "malformed-non-json",
                    "Everything looks super clean! Verdict: PASS.",
                ),
                (
                    "invalid-verdict-enum",
                    json.dumps({
                        "verdict": "APPROVED",
                        "ergonomics_passed": True,
                        "aesthetics_passed": True,
                        "summary": "Approved",
                        "findings": [],
                    }),
                ),
            ]
            for tag, raw_response in bad_outputs:
                agy_scenario.write_text(json.dumps({"response_text": raw_response}), encoding="utf-8")
                with pytest.raises(DeliveryError) as err_invalid:
                    _ipc(
                        daemon.home,
                        "review.evaluate_visual",
                        {
                            "scope_id": "vr-iso",
                            "request_id": f"eval-{tag}",
                            "config_groups": ["local"],
                            # Omit verification_id to also exercise auto-selection of latest PASSED verification!
                        },
                    )
                assert err_invalid.value.code == "RESULT_INVALID", (tag, err_invalid.value.as_dict())

            brief_after_bad = _ipc(daemon.home, "project.brief", {"scope_id": "vr-iso", "include_details": True})
            assert brief_after_bad["visual_review_summary"]["current_verification_approved"] is False, brief_after_bad
            assert brief_after_bad["visual_review_summary"]["latest_review"] is None, brief_after_bad
            assert (brief_after_bad.get("details") or {}).get("visual_reviews") == [], brief_after_bad

            # 2) `verdict="NEEDS_POLISH"` with empty `findings=[]` synthesizes non-empty `findings` from `summary`
            #    and STILL blocks `candidate.freeze_local`.
            polish_summary = "Card spacing on 390x844 feels cramped around the primary action."
            agy_scenario.write_text(
                json.dumps({
                    "response_text": _fenced_visual_json(
                        verdict="NEEDS_POLISH",
                        ergonomics_passed=True,
                        aesthetics_passed=False,
                        summary=polish_summary,
                        findings=[],
                    )
                }),
                encoding="utf-8",
            )
            polish_resp = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-iso",
                    "request_id": "eval-needs-polish",
                    "config_groups": ["local"],
                },
            )
            assert polish_resp.get("accepted") is True, polish_resp
            vr_polish = polish_resp["result"]
            assert vr_polish["verdict"] == "NEEDS_POLISH", vr_polish
            assert vr_polish["ergonomics_passed"] is True, vr_polish
            assert vr_polish["aesthetics_passed"] is False, vr_polish
            assert isinstance(vr_polish.get("findings"), list) and len(vr_polish["findings"]) >= 1, vr_polish
            assert any(polish_summary in item for item in vr_polish["findings"]), vr_polish
            assert vr_polish["review_source"] == "managed_slot", vr_polish
            assert vr_polish["independent_readonly"] is True, vr_polish

            with pytest.raises(DeliveryError) as freeze_blocked:
                _ipc(
                    daemon.home,
                    "candidate.freeze_local",
                    {
                        "scope_id": "vr-iso",
                        "request_id": "freeze-after-polish",
                        "candidate_id": "cand-blocked-polish",
                        "verification_id": verification["verification_id"],
                    },
                )
            assert freeze_blocked.value.code == "CANDIDATE_PHASE_INCOMPLETE", freeze_blocked.value.as_dict()

            # 3) Valid fenced JSON `PASS` persists full provenance + portable `evidence_ref` + passes strict isolation checks.
            pass_summary = "Desktop 1440x900 and mobile 390x844 satisfy workbench hierarchy, zh-CN locale, and contrast."
            agy_scenario.write_text(
                json.dumps({
                    "response_text": _fenced_visual_json(
                        verdict="PASS",
                        ergonomics_passed=True,
                        aesthetics_passed=True,
                        summary=pass_summary,
                        findings=[],
                    )
                }),
                encoding="utf-8",
            )
            pass_resp = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-iso",
                    "request_id": "eval-pass-1",
                    "config_groups": ["local"],
                    "verification_id": verification["verification_id"],
                },
            )
            assert pass_resp.get("accepted") is True, pass_resp
            vr_pass = pass_resp["result"]

            # 3a) Verify persisted visual_review binding & provenance fields.
            for key, expected_val in expected_binding.items():
                assert vr_pass.get(key) == expected_val, (key, vr_pass, expected_binding)
            assert vr_pass["verdict"] == "PASS", vr_pass
            assert vr_pass["ergonomics_passed"] is True, vr_pass
            assert vr_pass["aesthetics_passed"] is True, vr_pass
            assert vr_pass["summary"] == pass_summary, vr_pass
            assert vr_pass["findings"] == [], vr_pass
            assert vr_pass["review_source"] == "managed_slot", vr_pass
            assert vr_pass["independent_readonly"] is True, vr_pass
            assert isinstance(vr_pass.get("reviewer_id"), str) and vr_pass["reviewer_id"].strip(), vr_pass
            assert vr_pass["reviewer_model"] == "claude-opus-5-5-high", vr_pass
            assert vr_pass["reviewer_family"] == "claude", vr_pass
            assert vr_pass["reviewer_harness"] in {"agy", "agy_exec"}, vr_pass
            assert vr_pass["reviewer_effort"] == "high", vr_pass
            assert isinstance(vr_pass.get("option_id"), str) and vr_pass["option_id"].strip(), vr_pass
            assert isinstance(vr_pass.get("attempt_id"), str) and vr_pass["attempt_id"].strip(), vr_pass
            assert isinstance(vr_pass.get("dispatch_id"), str) and vr_pass["dispatch_id"].strip(), vr_pass
            assert vr_pass["author_models"] == ["gpt-6.2-sol"], vr_pass
            assert vr_pass["author_families"] == ["gpt"], vr_pass
            assert vr_pass["same_family_warning"] is False, vr_pass

            # 3b) Verify portable `evidence_ref` object (passes `recovery._portable_object`, zero _UNPORTABLE/machine paths/secrets).
            evidence_ref = vr_pass.get("evidence_ref")
            assert recovery._sha(evidence_ref), vr_pass
            stored_evidence = _ipc(
                daemon.home,
                "object.get",
                {"scope_id": "vr-iso", "object_ref": evidence_ref},
            )["content"]
            for secret in (csrf_secret, openai_secret):
                assert secret not in stored_evidence, f"Secret leaked into visual evidence: {secret}"
            assert str(daemon.home) not in stored_evidence and str(info["repo"]) not in stored_evidence
            assert recovery._portable_object(["vr-iso"], stored_evidence.encode("utf-8"), "evidence") is True, stored_evidence
            parsed_evidence = json.loads(stored_evidence)
            assert isinstance(parsed_evidence, dict), parsed_evidence
            _assert_no_unportable_keys_or_machine_paths(parsed_evidence)

            # 3c) Verify strict read-only `agy_exec` child invocation, immutable spool snapshot & scrubbed env.
            agy_calls = _read_jsonl(agy_log)
            assert len(agy_calls) == 6, f"Expected 6 fake agy invocations (4 bad + 1 polish + 1 pass), got {len(agy_calls)}"
            last_call = agy_calls[-1]
            argv = last_call["argv"]
            assert _flag_values(argv, ("--mode",)) == ["plan"], argv
            assert "--sandbox" in argv, argv
            assert "--dangerously-skip-permissions" not in argv, argv

            add_dirs = _flag_values(argv, ("--add-dir",))
            attempt_spool = (daemon.home / "spool" / vr_pass["attempt_id"]).resolve()
            assert any(Path(d).resolve().is_relative_to(attempt_spool) for d in add_dirs), (add_dirs, attempt_spool)
            staged_files = last_call["staged_files"]
            staged_shas = {meta["sha256"] for meta in staged_files.values()}
            assert expected_shot_shas <= staged_shas, (
                f"Immutable spool snapshot missing exact sanitized PNG bytes: expected={expected_shot_shas}, got={staged_files}"
            )

            child_env = last_call["env"]
            for forbidden_env in ("COCO_TOKEN", "ANTIGRAVITY_CSRF_TOKEN", "OPENAI_API_KEY", "COCO_RUNNER_REDACTIONS"):
                assert forbidden_env not in child_env, (forbidden_env, child_env)

            # 3d) Verify strict context isolation in captured prompt AND spool `context.json`.
            prompts = _flag_values(argv, ("-p", "--prompt"))
            assert prompts, f"Missing -p/--prompt argument in agy invocation: {argv}"
            prompt_text = prompts[-1]

            # Required 4 input categories MUST appear:
            for shot in info["screenshots"]:
                assert shot["rel_path"] in prompt_text, (shot["rel_path"], prompt_text)
            for required_marker in (
                "workbench",
                "DESIGN-BASIS-MARKER",
                "EXEMPLAR-MARKER",
                "RESPONSIVE-MARKER",
                "ANTIPATTERN-MARKER",
                "zh-CN",
                BASELINE_REQ_SENTINEL,
                "editorial_craft",
                DESIGN_GUIDANCE_SENTINEL,
                "1440x900",
                "390x844",
            ):
                assert required_marker in prompt_text, f"Prompt missing required design/probe input {required_marker!r}:\n{prompt_text}"
            assert (
                "audit_passed" in prompt_text
                or "audit passed" in prompt_text.lower()
            ), f"Prompt missing ui_probe audit_passed telemetry:\n{prompt_text}"
            assert (
                ERGONOMICS_SIGNAL_SENTINEL in prompt_text
                or "max_border_nesting" in prompt_text
                or "ergonomics" in prompt_text
            ), f"Prompt missing ui_probe ergonomics telemetry:\n{prompt_text}"

            # Forbidden Develop source, attempt summary, and Test source sentinels MUST NEVER appear!
            for forbidden in (
                SECRET_DEV_SOURCE_SENTINEL,
                SECRET_ATTEMPT_SUMMARY_SENTINEL,
                SECRET_TEST_SOURCE_SENTINEL,
            ):
                assert forbidden not in prompt_text, f"Context isolation violation: {forbidden!r} leaked into prompt!"

            ctx_file = attempt_spool / "context.json"
            assert ctx_file.is_file(), list(attempt_spool.iterdir())
            ctx_raw = ctx_file.read_text(encoding="utf-8")
            for forbidden in (
                SECRET_DEV_SOURCE_SENTINEL,
                SECRET_ATTEMPT_SUMMARY_SENTINEL,
                SECRET_TEST_SOURCE_SENTINEL,
            ):
                assert forbidden not in ctx_raw, f"Context isolation violation: {forbidden!r} leaked into spool context.json!"

            # 4) Unit invariants on `visual_review.parse_output` and baseline-first `design_profile`/`design_guidance`.
            from controller import visual_review as vr_mod

            # 4a) Whitespace-only findings are stripped and synthesized from `summary` on `NEEDS_POLISH`.
            blank_findings_out = vr_mod.parse_output(
                _fenced_visual_json(
                    verdict="NEEDS_POLISH",
                    ergonomics_passed=True,
                    aesthetics_passed=False,
                    summary="Increase breathing room around action bar.",
                    findings=["   ", "\t\n"],
                ),
                (),
            )
            assert blank_findings_out["findings"] == ["Increase breathing room around action bar."], blank_findings_out

            # 4b) Summary that becomes blank AFTER sanitization raises `RESULT_INVALID`.
            from controller import harness_dispatch as hd_mod

            with monkeypatch.context() as mp:
                mp.setattr(hd_mod, "portable_text", lambda _text, _sensitive: "   ")
                with pytest.raises(DeliveryError) as blank_summary_err:
                    vr_mod.parse_output(
                        json.dumps(
                            {
                                "verdict": "PASS",
                                "ergonomics_passed": True,
                                "aesthetics_passed": True,
                                "summary": "Initially non-blank summary emptied by sanitization.",
                                "findings": [],
                            }
                        ),
                        (),
                    )
                assert blank_summary_err.value.code == "RESULT_INVALID", blank_summary_err.value.as_dict()

            # 4c) Baseline-level `design_profile`/`design_guidance` takes precedence over `project["policy"]`.
            class _StubStore:
                def get(self, _scope, _kind, _oid):
                    return {}

                def object_get(self, _scope, _ref):
                    return json.dumps(
                        {
                            "requirements": "Baseline override requirement",
                            "design_profile": "tactile_glass",
                            "design_guidance": "BASELINE-GUIDANCE-OVERRIDE-SENTINEL",
                        }
                    ).encode("utf-8")

            override_prompt = vr_mod._prompt(
                _StubStore(),
                "vr-iso",
                {"policy": {"design_profile": "neutral_utility", "design_guidance": "POLICY-FALLBACK-SENTINEL"}},
                {**verification, "baseline_ref": "a" * 64},
                info["screenshots"],
            )
            assert "tactile_glass" in override_prompt, override_prompt
            assert "BASELINE-GUIDANCE-OVERRIDE-SENTINEL" in override_prompt, override_prompt
            assert "POLICY-FALLBACK-SENTINEL" not in override_prompt, override_prompt

            # Event emitted in durable ledger.
            events = _ipc(daemon.home, "events.read", {"scope_id": "vr-iso", "cursor": 0, "limit": 200})
            assert any(ev.get("kind") == "review.visual_recorded" for ev in events), events
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R90.1: Manual Provenance, Independent Policy Gate & Handoff Portability
# =============================================================================


def test_r90_1_manual_record_visual_provenance_and_independent_policy_gate(tmp_path, monkeypatch):
    """Verify `review.record_visual` optional provenance, `policy.require_independent_visual_review` gate & backward compat."""
    _install_fake_ui_probe(monkeypatch)

    # 1) Contract & project policy registration.
    rv_contract = command_contracts.COMMAND_CONTRACTS["review.record_visual"]
    assert {"reviewer_model", "reviewer_harness", "reviewer_effort"} <= set(rv_contract["optional_fields"]), rv_contract
    assert {"require_independent_visual_review", "require_heterogeneous_visual_review"} <= set(
        project_policy._FIELDS
    ), project_policy._FIELDS

    bin_dir = tmp_path / "bin-r90-1"
    agy_log = tmp_path / "agy-r90-1.jsonl"
    agy_scenario = tmp_path / "agy-r90-1-scenario.json"
    _write_fake_agy_binary(bin_dir, log_path=agy_log, scenario_path=agy_scenario)
    agy_scenario.write_text(
        json.dumps({
            "response_text": _fenced_visual_json(
                verdict="PASS",
                ergonomics_passed=True,
                aesthetics_passed=True,
                summary="Independent read-only visual slot passed both axes.",
                findings=[],
            )
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    # 2) Project A with `policy={"require_independent_visual_review": True}`:
    #    - `leader_manual` PASS is rejected by `candidate.freeze_local` (`CANDIDATE_PHASE_INCOMPLETE`);
    #    - `managed_slot` (`independent_readonly=True`) PASS unblocks `candidate.freeze_local`!
    with TemporaryDirectory(prefix="cc-v030-r90-indep-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r90-indep.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r90-indep",
            res_file,
            scope="vr-indep",
            groups=_default_pool_groups(
                visual_review=[{"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"}],
            ),
            observe_harnesses=("codex", "agy"),
            policy={"require_independent_visual_review": True},
        )
        vid = info["verification"]["verification_id"]
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            manual_resp = _ipc(
                daemon.home,
                "review.record_visual",
                {
                    "scope_id": "vr-indep",
                    "request_id": "manual-pass-with-prov",
                    "verification_id": vid,
                    "verdict": "PASS",
                    "summary": "Leader manually checked screenshots.",
                    "ergonomics_passed": True,
                    "aesthetics_passed": True,
                    "reviewer_id": "leader-main",
                    "reviewer_model": "gemini-4-carbon",
                    "reviewer_harness": "agy",
                    "reviewer_effort": "high",
                },
            )
            manual_vr = manual_resp["result"]
            assert manual_vr["review_source"] == "leader_manual", manual_vr
            assert manual_vr["independent_readonly"] is False, manual_vr
            assert manual_vr["reviewer_model"] == "gemini-4-carbon", manual_vr
            assert manual_vr["reviewer_harness"] == "agy", manual_vr
            assert manual_vr["reviewer_effort"] == "high", manual_vr
            assert manual_vr["reviewer_family"] == "gemini", manual_vr
            assert manual_vr["author_models"] == ["gpt-6.2-sol"], manual_vr
            assert manual_vr["author_families"] == ["gpt"], manual_vr

            # `require_independent_visual_review=True` MUST block freezing with only a `leader_manual` PASS!
            with pytest.raises(DeliveryError) as err_manual_blocked:
                _ipc(
                    daemon.home,
                    "candidate.freeze_local",
                    {
                        "scope_id": "vr-indep",
                        "request_id": "freeze-manual-blocked",
                        "candidate_id": "cand-manual-rejected",
                        "verification_id": vid,
                    },
                )
            assert err_manual_blocked.value.code == "CANDIDATE_PHASE_INCOMPLETE", err_manual_blocked.value.as_dict()

            # Once `review.evaluate_visual` records a `managed_slot` (`independent_readonly=True`) PASS, freeze succeeds!
            managed_vr = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-indep",
                    "request_id": "eval-indep-pass",
                    "config_groups": ["local"],
                    "verification_id": vid,
                },
            )["result"]
            assert managed_vr["review_source"] == "managed_slot" and managed_vr["independent_readonly"] is True, managed_vr

            frozen = _ipc(
                daemon.home,
                "candidate.freeze_local",
                {
                    "scope_id": "vr-indep",
                    "request_id": "freeze-after-managed",
                    "candidate_id": "cand-indep-ok",
                    "verification_id": vid,
                },
            )["result"]
            assert frozen["candidate_id"] == "cand-indep-ok" and frozen["verification_id"] == vid, frozen
        finally:
            daemon.close()

    # 3) Project B with default `policy={}`: omitting optional provenance fields in `review.record_visual`
    #    stays 100% compatible and unblocks `candidate.freeze_local`.
    with TemporaryDirectory(prefix="cc-v030-r90-compat-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r90-compat.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r90-compat",
            res_file,
            scope="vr-compat",
            groups=_default_pool_groups(include_visual_role=False),
            observe_harnesses=("codex",),
            policy={},
        )
        vid = info["verification"]["verification_id"]
        core = Controller(home, res_file)
        leader = Caller("leader-vr-compat", "leader", "vr-compat")
        try:
            manual_compat = core.execute(
                "review.record_visual",
                {
                    "scope_id": "vr-compat",
                    "request_id": "manual-pass-minimal",
                    "verification_id": vid,
                    "verdict": "PASS",
                    "summary": "Legacy call without optional provenance fields.",
                },
                leader,
            )["result"]
            assert manual_compat["review_source"] == "leader_manual", manual_compat
            assert manual_compat["independent_readonly"] is False, manual_compat
            assert manual_compat.get("reviewer_family") is None, manual_compat
            assert manual_compat["author_models"] == ["gpt-6.2-sol"], manual_compat
            assert manual_compat["author_families"] == ["gpt"], manual_compat

            frozen_compat = core.execute(
                "candidate.freeze_local",
                {
                    "scope_id": "vr-compat",
                    "request_id": "freeze-compat-ok",
                    "candidate_id": "cand-compat-ok",
                    "verification_id": vid,
                },
                leader,
            )["result"]
            assert frozen_compat["candidate_id"] == "cand-compat-ok", frozen_compat
        finally:
            core.close()


def test_r90_1_portable_handoff_and_stage_history_preserve_visual_review_and_local_candidate(tmp_path, monkeypatch):
    """Verify `visual_review` & `local_candidate` in `_PORTABLE_KINDS`/`_HISTORICAL_KINDS` and real encrypted export/import."""
    assert {"visual_review", "local_candidate"} <= recovery._PORTABLE_KINDS, recovery._PORTABLE_KINDS
    assert {"visual_review", "local_candidate"} <= stages._HISTORICAL_KINDS, stages._HISTORICAL_KINDS

    _install_fake_ui_probe(monkeypatch)
    bin_dir = tmp_path / "bin-r90-handoff"
    agy_log = tmp_path / "agy-r90-handoff.jsonl"
    agy_scenario = tmp_path / "agy-r90-handoff-scenario.json"
    _write_fake_agy_binary(bin_dir, log_path=agy_log, scenario_path=agy_scenario)
    agy_scenario.write_text(
        json.dumps({
            "response_text": _fenced_visual_json(
                verdict="PASS",
                ergonomics_passed=True,
                aesthetics_passed=True,
                summary="Portable visual aesthetic verification passed cleanly.",
                findings=[],
            )
        }),
        encoding="utf-8",
    )
    csrf_secret = "v030-handoff-csrf-secret-5566"
    openai_secret = "sk-proj-v030HandoffSecretKey1122334455"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", csrf_secret)
    monkeypatch.setenv("OPENAI_API_KEY", openai_secret)

    source_ws = tmp_path / "handoff-src-ws"
    target_ws = tmp_path / "handoff-dst-ws"
    source_ws.mkdir()
    target_ws.mkdir()

    with TemporaryDirectory(prefix="cc-v030-hsrc-") as src_home_dir, TemporaryDirectory(prefix="cc-v030-hdst-") as dst_home_dir:
        src_home = Path(src_home_dir)
        dst_home = Path(dst_home_dir)
        src_res = source_ws / "resources.json"
        dst_res = target_ws / "resources.json"
        dst_res.write_text(json.dumps({"schemaVersion": 1, "groups": _default_pool_groups()}), encoding="utf-8")

        info = _build_ui_verified_project(
            src_home,
            source_ws / "repo",
            src_res,
            scope="vr-portable",
            groups=_default_pool_groups(
                visual_review=[{"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"}],
            ),
            observe_harnesses=("codex", "agy"),
            policy={"require_independent_visual_review": True},
        )
        vid = info["verification"]["verification_id"]

        source = LocalDelivery(src_home, info["repo"], src_res)
        target = LocalDelivery(dst_home, target_ws, dst_res)
        try:
            source.start()
            target.start()

            vr = _ipc(
                source.home,
                "review.evaluate_visual",
                {
                    "scope_id": "vr-portable",
                    "request_id": "portable-vr-pass",
                    "config_groups": ["local"],
                    "verification_id": vid,
                },
            )["result"]
            assert vr["verdict"] == "PASS" and vr["review_source"] == "managed_slot", vr
            evidence_ref = vr["evidence_ref"]

            frozen = _ipc(
                source.home,
                "candidate.freeze_local",
                {
                    "scope_id": "vr-portable",
                    "request_id": "portable-freeze",
                    "candidate_id": "cand-portable-v1",
                    "verification_id": vid,
                    "notes": "Portable UI candidate after independent visual review.",
                },
            )["result"]
            assert frozen["candidate_id"] == "cand-portable-v1", frozen

            # Export encrypted handoff bundle.
            key_file = source_ws / "handoff.key"
            keygen = _handoff_job(
                source,
                "handoff.keygen",
                scope_id="authority",
                request_id="portable-keygen",
                key_file=str(key_file),
            )
            assert keygen["status"] == "SUCCEEDED", keygen

            proj_rev = source.cli("project.status", scope_id="vr-portable")["project"]["revision"]
            source.cli(
                "checkpoint.create",
                scope_id="vr-portable",
                request_id="portable-cp",
                expected_revision=proj_rev,
            )
            proj_rev = source.cli("project.status", scope_id="vr-portable")["project"]["revision"]
            bundle_file = source_ws / "vr-portable.coco"
            exp_job = _handoff_job(
                source,
                "handoff.export",
                scope_id="vr-portable",
                request_id="portable-export",
                expected_revision=proj_rev,
                destination=str(bundle_file),
                key_file=str(key_file),
            )
            assert exp_job["status"] == "SUCCEEDED", exp_job

            # Inspect decrypted snapshot for exact record/object preservation and zero leaks.
            snapshot = _decrypt_bundle(bundle_file, key_file)
            record_kinds = {row["kind"] for row in snapshot["records"]}
            assert {"visual_review", "local_candidate"} <= record_kinds, record_kinds

            exported_vrs = [row["data"] for row in snapshot["records"] if row["kind"] == "visual_review"]
            assert len(exported_vrs) == 1, exported_vrs
            assert exported_vrs[0]["review_id"] == vr["review_id"], exported_vrs[0]
            assert exported_vrs[0]["review_source"] == "managed_slot", exported_vrs[0]
            assert exported_vrs[0]["independent_readonly"] is True, exported_vrs[0]
            assert exported_vrs[0]["reviewer_model"] == "claude-opus-5-5-high", exported_vrs[0]
            assert exported_vrs[0]["reviewer_family"] == "claude", exported_vrs[0]
            assert exported_vrs[0]["author_models"] == ["gpt-6.2-sol"], exported_vrs[0]
            assert exported_vrs[0]["author_families"] == ["gpt"], exported_vrs[0]
            assert exported_vrs[0]["evidence_ref"] == evidence_ref, exported_vrs[0]

            exported_cands = [row["data"] for row in snapshot["records"] if row["kind"] == "local_candidate"]
            assert len(exported_cands) == 1 and exported_cands[0]["candidate_id"] == "cand-portable-v1", exported_cands

            assert evidence_ref in snapshot["objects"], (
                f"visual_review evidence_ref {evidence_ref} missing from exported objects"
            )
            assert not any(
                item.get("ref") == evidence_ref for item in snapshot.get("missing_inputs", [])
            ), snapshot.get("missing_inputs")

            source_tokens = list(json.loads((source.home / "connections.json").read_text(encoding="utf-8")))
            cleartext = json.dumps(snapshot, ensure_ascii=False).encode("utf-8") + b"".join(
                b64decode(obj["data"]) for obj in snapshot["objects"].values()
            )
            for forbidden in (
                str(info["repo"]).encode("utf-8"),
                str(source.home).encode("utf-8"),
                csrf_secret.encode("utf-8"),
                openai_secret.encode("utf-8"),
                key_file.read_bytes(),
                *(tok.encode("utf-8") for tok in source_tokens),
            ):
                assert forbidden not in cleartext, f"Sensitive/machine data leaked into handoff bundle: {forbidden!r}"

            # Transfer bundle + key to target machine and import into new namespace.
            received_dir = target_ws / "private"
            received_dir.mkdir(mode=0o700, exist_ok=True)
            received_bundle = target_ws / "incoming.coco"
            received_key = received_dir / "incoming.key"
            shutil.copy(bundle_file, received_bundle)
            shutil.copy(key_file, received_key)
            os.chmod(received_bundle, 0o600)
            os.chmod(received_key, 0o600)

            imp_job = _handoff_job(
                target,
                "handoff.import",
                scope_id="authority",
                request_id="portable-import",
                expected_absent=True,
                key_file=str(received_key),
                source=str(received_bundle),
                target_project_id="restored-visual",
            )
            assert imp_job["status"] == "SUCCEEDED", imp_job

            # Verify imported project preserves visual_review, evidence_ref, and local_candidate cleanly.
            imported_brief = target.cli("project.brief", scope_id="restored-visual", include_details=True)
            imp_vrs = imported_brief["visual_review_summary"]
            assert imp_vrs["latest_review"] is not None, imp_vrs
            assert imp_vrs["latest_review"]["review_id"] == vr["review_id"], imp_vrs
            assert imp_vrs["latest_review"]["review_source"] == "managed_slot", imp_vrs
            assert imp_vrs["latest_review"]["independent_readonly"] is True, imp_vrs
            assert imp_vrs["latest_review"]["evidence_ref"] == evidence_ref, imp_vrs

            imp_detail_vrs = (imported_brief.get("details") or {}).get("visual_reviews") or []
            assert len(imp_detail_vrs) == 1 and imp_detail_vrs[0]["review_id"] == vr["review_id"], imp_detail_vrs

            imp_cands = imported_brief.get("local_candidates") or []
            assert any(c.get("candidate_id") == "cand-portable-v1" for c in imp_cands), imp_cands

            imp_ev = target.cli("object.get", scope_id="restored-visual", object_ref=evidence_ref)["content"]
            assert recovery._portable_object(["restored-visual"], imp_ev.encode("utf-8"), "evidence") is True
            _assert_no_unportable_keys_or_machine_paths(json.loads(imp_ev))
        finally:
            source.close()
            target.close()


# =============================================================================
# COCO-BETA-R90.2: `project.brief["visual_review_summary"]` & `coco-console` UI
# =============================================================================


def test_r90_2_project_brief_visual_review_summary_details_and_next_actions(tmp_path, monkeypatch):
    """Verify `project.brief["visual_review_summary"]` fields, `details["visual_reviews"]`, and `next_actions` branching."""
    _install_fake_ui_probe(monkeypatch)
    required_summary_keys = {
        "required",
        "verification_id",
        "latest_review",
        "current_verification_approved",
        "slot_configured",
        "slot_available",
        "configured_candidates",
        "latest_review_source",
        "independent_readonly",
        "reviewer_provenance",
        "author_provenance",
    }

    # 1) Slot unconfigured -> `slot_configured=False`, `slot_available=False`, `RECORD_VISUAL_REVIEW`.
    with TemporaryDirectory(prefix="cc-v030-r90-b1-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r90-b1.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r90-b1",
            res_file,
            scope="brief-unconf",
            groups=_default_pool_groups(include_visual_role=False),
            observe_harnesses=("codex",),
        )
        core = Controller(home, res_file)
        leader = Caller("leader-brief-unconf", "leader", "brief-unconf")
        try:
            brief = core.execute("project.brief", {"scope_id": "brief-unconf", "include_details": True}, leader)
            vrs = brief["visual_review_summary"]
            assert required_summary_keys <= set(vrs.keys()), vrs
            assert vrs["required"] is True, vrs
            assert vrs["verification_id"] == info["verification"]["verification_id"], vrs
            assert vrs["latest_review"] is None, vrs
            assert vrs["current_verification_approved"] is False, vrs
            assert vrs["slot_configured"] is False, vrs
            assert vrs["slot_available"] is False, vrs
            assert vrs["configured_candidates"] == [], vrs
            assert vrs["latest_review_source"] is None, vrs
            assert "RECORD_VISUAL_REVIEW" in _action_codes(brief), brief["next_actions"]
            assert "EVALUATE_VISUAL_REVIEW" not in _action_codes(brief), brief["next_actions"]
            assert brief["details"]["visual_reviews"] == [], brief["details"]
        finally:
            core.close()

    # 2) Slot configured but unobserved -> `slot_configured=True`, `slot_available=False`, `RECORD_VISUAL_REVIEW`.
    with TemporaryDirectory(prefix="cc-v030-r90-b2-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r90-b2.json"
        _build_ui_verified_project(
            home,
            tmp_path / "repo-r90-b2",
            res_file,
            scope="brief-unavail",
            groups=_default_pool_groups(
                visual_review=[{"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"}],
            ),
            observe_harnesses=("codex",),  # `agy` unobserved
        )
        core = Controller(home, res_file)
        leader = Caller("leader-brief-unavail", "leader", "brief-unavail")
        try:
            brief = core.execute("project.brief", {"scope_id": "brief-unavail"}, leader)
            vrs = brief["visual_review_summary"]
            assert required_summary_keys <= set(vrs.keys()), vrs
            assert vrs["slot_configured"] is True, vrs
            assert vrs["slot_available"] is False, vrs
            cands = vrs["configured_candidates"]
            assert len(cands) == 1, cands
            assert {"option_id", "model", "effort", "harness", "model_family", "available"} <= set(cands[0].keys()), cands[0]
            assert cands[0]["model"] == "claude-opus-5-5-high", cands[0]
            assert cands[0]["model_family"] == "claude", cands[0]
            assert cands[0]["available"] is False, cands[0]
            assert "RECORD_VISUAL_REVIEW" in _action_codes(brief), brief["next_actions"]
            assert "EVALUATE_VISUAL_REVIEW" not in _action_codes(brief), brief["next_actions"]
        finally:
            core.close()

    # 3) Slot configured & available -> `EVALUATE_VISUAL_REVIEW` (`review.evaluate_visual`) before review,
    #    then provenance + `details["visual_reviews"]` + `FREEZE_LOCAL_CANDIDATE` after `managed_slot` PASS.
    bin_dir = tmp_path / "bin-r90-b3"
    agy_log = tmp_path / "agy-r90-b3.jsonl"
    agy_scenario = tmp_path / "agy-r90-b3-scenario.json"
    _write_fake_agy_binary(bin_dir, log_path=agy_log, scenario_path=agy_scenario)
    agy_scenario.write_text(
        json.dumps({
            "response_text": _fenced_visual_json(
                verdict="PASS",
                ergonomics_passed=True,
                aesthetics_passed=True,
                summary="Both desktop and mobile passed independent visual review.",
                findings=[],
            )
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    with TemporaryDirectory(prefix="cc-v030-r90-b3-") as home_dir:
        home = Path(home_dir)
        res_file = tmp_path / "res-r90-b3.json"
        info = _build_ui_verified_project(
            home,
            tmp_path / "repo-r90-b3",
            res_file,
            scope="brief-avail",
            groups=_default_pool_groups(
                visual_review=[{"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"}],
            ),
            observe_harnesses=("codex", "agy"),
        )
        daemon = LocalDelivery(home, info["repo"], res_file)
        try:
            daemon.start()
            pre_brief = _ipc(daemon.home, "project.brief", {"scope_id": "brief-avail", "include_details": True})
            pre_vrs = pre_brief["visual_review_summary"]
            assert required_summary_keys <= set(pre_vrs.keys()), pre_vrs
            assert pre_vrs["slot_configured"] is True, pre_vrs
            assert pre_vrs["slot_available"] is True, pre_vrs
            assert len(pre_vrs["configured_candidates"]) == 1, pre_vrs
            cand0 = pre_vrs["configured_candidates"][0]
            assert {"option_id", "model", "effort", "harness", "model_family", "available"} <= set(cand0.keys()), cand0
            assert cand0["model"] == "claude-opus-5-5-high" and cand0["model_family"] == "claude" and cand0["available"] is True

            eval_actions = [a for a in pre_brief["next_actions"] if a.get("code") == "EVALUATE_VISUAL_REVIEW"]
            assert eval_actions, f"Expected EVALUATE_VISUAL_REVIEW when slot_available=True: {pre_brief['next_actions']}"
            assert "review.evaluate_visual" in eval_actions[0]["command"], eval_actions[0]

            vr = _ipc(
                daemon.home,
                "review.evaluate_visual",
                {
                    "scope_id": "brief-avail",
                    "request_id": "brief-avail-eval",
                    "config_groups": ["local"],
                },
            )["result"]

            post_brief = _ipc(daemon.home, "project.brief", {"scope_id": "brief-avail", "include_details": True})
            post_vrs = post_brief["visual_review_summary"]
            assert post_vrs["current_verification_approved"] is True, post_vrs
            assert post_vrs["latest_review_source"] == "managed_slot", post_vrs
            assert post_vrs["independent_readonly"] is True, post_vrs
            assert isinstance(post_vrs["reviewer_provenance"], dict), post_vrs
            assert "claude-opus-5-5-high" in json.dumps(post_vrs["reviewer_provenance"], ensure_ascii=False), post_vrs
            assert "claude" in json.dumps(post_vrs["reviewer_provenance"], ensure_ascii=False), post_vrs
            assert isinstance(post_vrs["author_provenance"], dict), post_vrs
            assert "gpt-6.2-sol" in json.dumps(post_vrs["author_provenance"], ensure_ascii=False), post_vrs
            assert "gpt" in json.dumps(post_vrs["author_provenance"], ensure_ascii=False), post_vrs

            detail_vrs = (post_brief.get("details") or {}).get("visual_reviews")
            assert isinstance(detail_vrs, list) and len(detail_vrs) == 1, post_brief.get("details")
            assert detail_vrs[0]["review_id"] == vr["review_id"], detail_vrs[0]
            assert "EVALUATE_VISUAL_REVIEW" not in _action_codes(post_brief), post_brief["next_actions"]
            assert "RECORD_VISUAL_REVIEW" not in _action_codes(post_brief), post_brief["next_actions"]
            assert "FREEZE_LOCAL_CANDIDATE" in _action_codes(post_brief), post_brief["next_actions"]
        finally:
            daemon.close()


def test_r90_2_console_static_visual_review_ui_demo_and_strict_csp():
    """Verify `coco-console` static UI card, `#rp-role`, `NEXT_ACTION_NOTES`, `?demo=1` data, `normOption`, and strict CSP."""
    index_path = CONSOLE_STATIC / "index.html"
    app_js_path = CONSOLE_STATIC / "app.js"
    styles_path = CONSOLE_STATIC / "styles.css"

    index_html = index_path.read_text(encoding="utf-8")
    app_js = app_js_path.read_text(encoding="utf-8")
    styles_css = styles_path.read_text(encoding="utf-8")
    clean_js = _strip_js_comments(app_js)

    # 1) JS syntax check via `node --check`.
    node = shutil.which("node")
    if node:
        syntax = subprocess.run([node, "--check", str(app_js_path)], capture_output=True, text=True, timeout=10)
        assert syntax.returncode == 0, f"app.js syntax error:\n{syntax.stderr}"

    # 2) `#rp-role` includes `'visual_review'`.
    _, route_form_body = _extract_js_function(clean_js, "renderRouteForm")
    assert re.search(r"""['"]visual_review['"]""", route_form_body), (
        f"renderRouteForm must include 'visual_review' role option:\n{route_form_body}"
    )

    # 3) `NEXT_ACTION_NOTES` includes `EVALUATE_VISUAL_REVIEW` and `RECORD_VISUAL_REVIEW` with Chinese guidance.
    notes_match = re.search(r"\bconst\s+NEXT_ACTION_NOTES\s*=\s*\{", clean_js)
    assert notes_match is not None, "Could not locate NEXT_ACTION_NOTES in app.js"
    notes_end = _scan_balanced(clean_js, notes_match.end() - 1, "{", "}")
    notes_block = clean_js[notes_match.start() : notes_end]
    for code in ("EVALUATE_VISUAL_REVIEW", "RECORD_VISUAL_REVIEW"):
        entry_match = re.search(rf"(?<![A-Z0-9_])(['\"]?){code}\1\s*:\s*(['\"`])(.+?)\2", notes_block, re.DOTALL)
        assert entry_match is not None, f"NEXT_ACTION_NOTES missing `{code}`:\n{notes_block}"
        assert re.search(r"[\u4e00-\u9fff]{2,}", entry_match.group(3)), (
            f"NEXT_ACTION_NOTES[{code}] must provide readable Chinese guidance: {entry_match.group(3)!r}"
        )

    # 4) 「独立视觉审美复核」 UI card & rendering fields.
    assert "独立视觉审美复核" in (index_html + "\n" + clean_js), (
        "Console UI must render the 「独立视觉审美复核」 card"
    )
    for token in (
        "visual_review_summary",
        "reviewer_provenance",
        "author_provenance",
        "ergonomics_passed",
        "aesthetics_passed",
        "findings",
        "configured_candidates",
        "model_family",
        "NEEDS_POLISH",
        "PASS",
    ):
        assert token in clean_js, f"app.js missing visual review UI rendering reference `{token}`"

    # 5) `?demo=1` offline preview (`Demo` block) provides realistic `visual_review_summary` sample data.
    demo_match = re.search(r"\bconst\s+Demo\s*=\s*\(\s*\(\s*\)\s*=>\s*\{", clean_js)
    assert demo_match is not None, "Could not locate Demo IIFE in app.js"
    demo_end = _scan_balanced(clean_js, demo_match.end() - 1, "{", "}")
    demo_block = clean_js[demo_match.start() : demo_end]
    assert "visual_review_summary" in demo_block, "Demo preview must include visual_review_summary"
    for demo_key in (
        "slot_configured",
        "slot_available",
        "configured_candidates",
        "reviewer_provenance",
        "author_provenance",
        "ergonomics_passed",
        "aesthetics_passed",
        "findings",
    ):
        assert demo_key in demo_block, f"Demo visual_review_summary missing `{demo_key}`"

    # 6) Strict CSP invariants across index.html, styles.css, and app.js.
    for name, content in (("index.html", index_html), ("styles.css", styles_css), ("app.js", app_js)):
        assert content.strip(), f"{name} must not be empty"
        assert "COCO_TOKEN" not in content, f"{name} must never expose COCO_TOKEN"

    for script_match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", index_html, re.IGNORECASE | re.DOTALL):
        attrs, inner = script_match.group(1), script_match.group(2)
        assert re.search(r"\bsrc\s*=", attrs, re.IGNORECASE), f"Inline <script> forbidden: {script_match.group(0)}"
        assert not inner.strip(), f"Non-empty inline <script> body forbidden: {inner}"
    assert not re.search(r"<style\b", index_html, re.IGNORECASE), "Inline <style> forbidden in index.html"
    assert not re.search(r"\bstyle\s*=", index_html, re.IGNORECASE), "Inline style= forbidden in index.html"
    assert not re.search(r"\bon[a-z]+\s*=", index_html, re.IGNORECASE), "Inline on*= handler forbidden in index.html"

    assert not re.search(r"<script\b|<style\b", clean_js, re.IGNORECASE), "Inline script/style markup forbidden in app.js"
    assert not re.search(r"""\bstyle\s*=\s*['"]""", clean_js, re.IGNORECASE), "Inline style= attribute forbidden in app.js"
    assert not re.search(r"""\bsetAttribute\s*\(\s*['"]style['"]""", clean_js, re.IGNORECASE), (
        "setAttribute('style', ...) forbidden under strict CSP"
    )
    assert not re.search(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b", clean_js), (
        "innerHTML/outerHTML/insertAdjacentHTML forbidden in app.js"
    )

    # 7) `normOption` preserves nested `entry` unpacking (verified statically and via `node` when available).
    norm_decl, norm_body = _extract_js_function(clean_js, "normOption")
    assert re.search(r"\.entry\b|\['entry'\]|\[\"entry\"\]", norm_decl), f"normOption must unpack entry:\n{norm_decl}"
    for field in ("model", "effort", "harness"):
        assert re.search(rf"\bentry\s*\??\.\s*{field}\b", norm_body), f"normOption missing entry.{field}:\n{norm_body}"

    if node:
        sample_option = {
            "option_id": "opt-vr-claude",
            "config_group": "local",
            "role": "visual_review",
            "model_family": "claude",
            "entry": {"model": "claude-opus-5-5-high", "effort": "high", "harness": "agy"},
            "enabled": True,
            "available": True,
            "availability": "EXPECTED_AVAILABLE",
            "basis": "HOST_EXPOSED",
        }
        runner = (
            "const fs = require('fs');\n"
            "const input = JSON.parse(fs.readFileSync(0, 'utf8'));\n"
            f"{norm_decl}\n"
            "const out = normOption(input);\n"
            "process.stdout.write(JSON.stringify(out));\n"
        )
        proc = subprocess.run(
            [node, "-e", runner],
            input=json.dumps(sample_option),
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert proc.returncode == 0, proc.stderr
        normalized = json.loads(proc.stdout)
        assert normalized["model"] == "claude-opus-5-5-high", normalized
        assert normalized["effort"] == "high", normalized
        assert normalized["harness"] == "agy", normalized
        assert "visual_review" in normalized["roles"], normalized

        # 8) Behavioral DOM execution of `app.js` in Node VM:
        #    - `renderBrief` MUST invoke `renderVisualReview` and render `#vr-card` DOM nodes
        #      (ready slot, unavailable neutral state, PASS/NEEDS_POLISH dual axes, provenance, findings, project switch);
        #    - `renderRoute` for `visual_review` MUST keep `#dp-box` hidden and direct users to `review.evaluate_visual`;
        #    - `Demo` `visualSlot` MUST respect `available_for_admission === 0`.
        dom_probe = r"""
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const src = fs.readFileSync(process.argv[2], 'utf8');

class FakeEl {
  constructor(tag) {
    this.tagName = String(tag || 'div').toUpperCase();
    this.children = [];
    this.attrs = {};
    this.listeners = {};
    this.className = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.dataset = {};
    this._text = '';
  }
  get textContent() {
    if (!this.children.length) return this._text;
    return this._text + this.children.map((c) => c.textContent).join(' ');
  }
  set textContent(v) { this._text = String(v == null ? '' : v); this.children = []; }
  setAttribute(k, v) {
    if (k === 'style') throw new Error('CSP violation: setAttribute(style)');
    this.attrs[k] = String(v);
    if (k === 'class') this.className = String(v);
    if (k === 'id') byId.set(String(v), this);
  }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(c) { this.children.push(c); return c; }
  append(...nodes) { for (const n of nodes) { if (n != null) this.children.push(typeof n === 'object' ? n : doc.createTextNode(n)); } }
  replaceChildren(...nodes) { this._text = ''; this.children = []; this.append(...nodes); }
  get classList() {
    const el = this;
    return {
      toggle(cls, force) { const s = new Set(el.className.split(/\s+/).filter(Boolean)); if (force === undefined ? !s.has(cls) : force) s.add(cls); else s.delete(cls); el.className = [...s].join(' '); },
      add(...cs) { cs.forEach((c) => this.toggle(c, true)); },
      remove(...cs) { cs.forEach((c) => this.toggle(c, false)); },
      contains(c) { return el.className.split(/\s+/).includes(c); },
    };
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  focus() {}
  select() {}
}

const byId = new Map();
for (const m of html.matchAll(/\bid="([^"]+)"/g)) {
  const el = new FakeEl('div');
  el.id = m[1];
  byId.set(m[1], el);
}
const doc = {
  getElementById: (id) => byId.get(id) || null,
  createElement: (tag) => new FakeEl(tag),
  createTextNode: (t) => { const n = new FakeEl('#text'); n._text = String(t); return n; },
  querySelector: () => new FakeEl('div'),
  querySelectorAll: () => [],
  addEventListener: () => {},
  activeElement: null,
};
const ctx = {
  console, URL, URLSearchParams, Set, Map, Date, Math, JSON, Object, Array, Number, String, Boolean, RegExp, Promise, Error,
  Node: FakeEl,
  setTimeout: (fn, ms) => 0,
  clearTimeout: () => {},
  document: doc,
  window: null,
  location: { origin: 'http://127.0.0.1:8787', search: '?demo=1', hash: '', href: 'http://127.0.0.1:8787/?demo=1' },
  history: { replaceState: () => {} },
  navigator: { clipboard: { writeText: async () => {} } },
  fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
};
ctx.window = ctx;
ctx.addEventListener = () => {};
ctx.isSecureContext = true;

// Expose internal helpers from IIFE for behavioral assertions without modifying app.js.
const instrumented = src.replace(/\}\)\(\);\s*$/, 'window.__TEST__ = { state, renderBrief, renderRoute, Demo }; })();');
vm.createContext(ctx);
vm.runInContext(instrumented, ctx);
const T = ctx.__TEST__;

// 1) Ready slot + NEEDS_POLISH dual axes + provenance + findings via `renderBrief`
T.state.projectId = 'p1';
T.state.brief = {
  project_summary: { project_id: 'p1', name: 'Demo', state: 'EXECUTING', control_status: 'RUNNING', target_branch: 'main', run_id: 'r1' },
  tasks: [], next_actions: [], evidence_gaps: [], pending_decisions: [],
  visual_review_summary: {
    required: true, verification_id: 'v-1', current_verification_approved: false,
    slot_configured: true, slot_available: true,
    configured_candidates: [{ option_id: 'opt-c', model: 'claude-opus-5-5-high', effort: 'high', harness: 'agy', model_family: 'claude', available: true }],
    latest_review_source: 'managed_slot', independent_readonly: true,
    reviewer_provenance: { reviewer_model: 'claude-opus-5-5-high', reviewer_family: 'claude', reviewer_harness: 'agy', reviewer_effort: 'high', same_family_warning: false },
    author_provenance: { author_models: ['gpt-6.2-sol'], author_families: ['gpt'] },
    latest_review: {
      review_id: 'vr-1', verdict: 'NEEDS_POLISH', ergonomics_passed: true, aesthetics_passed: false,
      summary: 'Heading rhythm needs refinement.', findings: ['Increase card vertical spacing.'],
      review_source: 'managed_slot', independent_readonly: true,
    },
  },
  details: { visual_reviews: [] },
};
const vrSnapshot = () => ['vr-required', 'vr-approval', 'vr-slot', 'vr-latest', 'vr-history']
  .map((id) => (doc.getElementById(id) ? doc.getElementById(id).textContent : '')).join(' | ');
T.renderBrief();
const vrCard = doc.getElementById('vr-card');
const vrSlotText = doc.getElementById('vr-slot').textContent;
const vrLatestText = doc.getElementById('vr-latest').textContent;
if (vrCard.hidden) throw new Error('#vr-card stayed hidden on active visual_review_summary');
if (!vrSlotText.includes('已就绪')) throw new Error('Expected 已就绪 in #vr-slot, got: ' + vrSlotText);
for (const expected of ['NEEDS_POLISH', '人体工学 通过', '视觉审美 未通过', 'gpt-6.2-sol', 'claude-opus-5-5-high', '异家交叉复核', 'author_provenance', 'reviewer_provenance', 'Increase card vertical spacing.']) {
  if (!vrLatestText.includes(expected)) throw new Error('Missing expected rendered text in #vr-latest: ' + expected + ' in: ' + vrLatestText);
}

// 1b) `PASS` dual-axis approval renders both axes passed and approval badge
T.state.brief.visual_review_summary.current_verification_approved = true;
T.state.brief.visual_review_summary.latest_review = {
  review_id: 'vr-2', verdict: 'PASS', ergonomics_passed: true, aesthetics_passed: true,
  summary: 'Both axes approved after polish.', findings: [],
  review_source: 'managed_slot', independent_readonly: true,
};
T.renderBrief();
const passLatestText = doc.getElementById('vr-latest').textContent;
const passApprovalText = doc.getElementById('vr-approval').textContent;
if (!passApprovalText.includes('当前验证已获视觉 PASS')) throw new Error('Expected approval badge in #vr-approval, got: ' + passApprovalText);
for (const expected of ['PASS', '人体工学 通过', '视觉审美 通过', 'Both axes approved after polish.']) {
  if (!passLatestText.includes(expected)) throw new Error('Missing expected PASS text in #vr-latest: ' + expected + ' in: ' + passLatestText);
}

// 2) Configured-but-unavailable slot uses neutral state (never blindly blames 未探活)
T.state.brief.visual_review_summary = {
  required: true, verification_id: 'v-2', current_verification_approved: false,
  slot_configured: true, slot_available: false,
  configured_candidates: [{ option_id: 'opt-c', model: 'claude-opus-5-5-high', effort: 'high', harness: 'agy', model_family: 'claude', available: false }],
  latest_review: null, latest_review_source: null, independent_readonly: null, reviewer_provenance: null, author_provenance: null,
};
T.renderBrief();
const unavailText = vrSnapshot();
if (unavailText.includes('已配置未探活')) throw new Error('Unavailable slot still blindly diagnosed as 已配置未探活');
if (!unavailText.includes('已配置暂不可用')) throw new Error('Expected neutral unavailable label 已配置暂不可用 in: ' + unavailText);

// 3) Project switch to no-visual-review project clears prior findings cleanly
T.state.brief.visual_review_summary = {
  required: false, verification_id: null, current_verification_approved: false,
  slot_configured: false, slot_available: false, configured_candidates: [],
  latest_review: null, latest_review_source: null, independent_readonly: null, reviewer_provenance: null, author_provenance: null,
};
T.renderBrief();
if (vrSnapshot().includes('Increase card vertical spacing.') || vrSnapshot().includes('Both axes approved after polish.')) {
  throw new Error('Stale findings leaked after project switch');
}

// 4) `renderRoute` using real `{ request, result }` shape hides `#dp-box` for `visual_review` and shows it for `develop`
T.state.route = {
  request: { project_id: 'p1', role: 'develop', config_groups: ['local'] },
  result: { candidates: [{ option_id: 'opt-d', config_group: 'local', role: 'develop', model_family: 'gpt', entry: { model: 'gpt-6.2-sol', effort: 'high', harness: 'codex' }, enabled: true, available: true }], excluded: [] },
};
T.renderRoute();
if (doc.getElementById('dp-box').hidden) throw new Error('#dp-box should be visible for develop preview');
T.state.route = {
  request: { project_id: 'p1', role: 'visual_review', config_groups: ['local'] },
  result: { candidates: [{ option_id: 'opt-c', config_group: 'local', role: 'visual_review', model_family: 'claude', entry: { model: 'claude-opus-5-5-high', effort: 'high', harness: 'agy' }, enabled: true, available: true }], excluded: [] },
};
T.renderRoute();
if (!doc.getElementById('dp-box').hidden) throw new Error('#dp-box must stay hidden for visual_review preview');
if (!doc.getElementById('rp-result').textContent.includes('review.evaluate_visual')) throw new Error('Expected review.evaluate_visual guidance in #rp-result');

// 5) Demo `visualSlot` respects admission capacity (`available_for_admission === 0` -> `slot_available === false`)
const demoStart = src.indexOf('const Demo =');
const demoRet = src.indexOf('return { handle, externalEdit };', demoStart);
const demoEnd = src.indexOf('})();', demoRet) + '})();'.length;
const demoSrc = src.slice(demoStart, demoEnd)
  .replace('return { handle, externalEdit };', 'd.groups["gemini-sub"].maxConcurrent = 2; return { handle, externalEdit };');
const dCtx = { DEMO: true, location: { origin: 'http://localhost' }, URL, ACTIVE_STATES: new Set(['RUNNING', 'STARTING', 'RESERVED']), setTimeout: (fn, ms) => { if (ms > 0) fn(); }, console };
vm.createContext(dCtx);
const demoPromise = vm.runInContext(demoSrc + '\nDemo.handle("GET", "/api/snapshot?project_id=coco-m3");', dCtx);
demoPromise.then((s) => {
  if (s.overview.groups["gemini-sub"].available_for_admission !== 0) {
    throw new Error("Expected saturated demo group capacity 0, got " + s.overview.groups["gemini-sub"].available_for_admission);
  }
  if (s.brief.visual_review_summary.slot_available !== false) {
    throw new Error("Demo slot_available ignored zero capacity");
  }
  process.stdout.write('DOM_BEHAVIOR_OK');
}).catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        dom_proc = subprocess.run(
            [node, "-e", dom_probe, str(index_path), str(app_js_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert dom_proc.returncode == 0 and "DOM_BEHAVIOR_OK" in dom_proc.stdout, (dom_proc.stdout, dom_proc.stderr)
