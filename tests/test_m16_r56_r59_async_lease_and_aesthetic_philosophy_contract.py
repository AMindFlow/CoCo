"""Independent Test Oracle for CoCo M16 (Beta 13): COCO-BETA-R56 through COCO-BETA-R59.

Derived strictly from `docs/specs/spike/async-lease-and-aesthetic-philosophy.md`
and pinned public command, MCP facade, adapter, architect, and mock-check contracts.

Uses real Controller SQLite stores, real Git repositories and worktrees, real
`LocalDelivery` daemons, real Node 22+ `node --test` isolated verifications,
real local mock CLI harness binaries, and offline socketless UI mock checks.
No production code, docs, skills, or existing tests are modified.

Covers:
1. COCO-BETA-R56 (`controller/design_references.py`, `controller/architect.py`,
   `controller/core.py`, `controller/command_contracts.py`, `controller/context.py`):
   - `DESIGN_CATALOGUE_VERSION == 1`, `DESIGN_PHILOSOPHY_VERSION == 1`,
     `DESIGN_PHILOSOPHY_PROFILES`, `DESIGN_PHILOSOPHY_GUIDANCE`, removal of
     hardcoded `"Linear"` / `"Vercel"` cold-gray SaaS bias from `workbench`,
     all 5 profiles + custom `design_guidance` in `render_design_catalogue_summary`,
     and `ValueError` on invalid `design_profile`.
   - `project.register` `policy.design_profile` / `policy.design_guidance` and
     `baseline.confirm` validation, persistence, propagation into `task.context`,
     and rendering into `_build_prompt` for `t-oracle` and `develop` in `quality` mode.
   - `coco-workpacks` v1 optional `requirement_coverage` validation (rejecting
     dangling `behavior_ids` / `verification_ids`), persistence via
     `oracle.apply_decomposition`, and surfacing in `project.brief(include_details=True)`
     and `task.context`.
   - `review.record_visual` optional `ergonomics_passed` / `aesthetics_passed`
     dual-axis validation and persistence.
2. COCO-BETA-R57 (`adapters/wakeup_harnesses.py`, `controller/core.py`,
   `controller/intent.py`, `controller/daemon.py`, `controller/command_contracts.py`,
   `cli/main.py`, `mcp_facade.py`):
   - Command contracts and MCP facade exposure for `wave.acquire`, `lease.release`,
     `lease.renew`, `wave.collect_and_verify`, `wave.start`, `wave.status`.
   - Partial-quota semaphore leasing (4 ready tasks vs `maxConcurrent: 3` ->
     3 granted / 1 deferred `CAPACITY_LIMITED`, `0600` role-isolated prompt files
     with zero sibling worktree path leakage, `fork_turns == "none"`), early
     partial `lease.release` on failure + immediate acquire of deferred 4th task
     + `task.retry`, fail-closed owned-path & main-repo cleanliness enforcement
     on `lease.release(SUCCEEDED)`, and `wave.collect_and_verify`.
   - Cross-family `cli_sandbox` auto routing sharing the same `maxConcurrent`
     semaphore pool, `lease.renew` TTL extension, and automatic reclamation of
     expired leases without deadlock.
   - `adapters.wakeup_harnesses` registry (`codex`, `agy`, `file_signal`, custom),
     argv/stdin/URL/ID security validation & zero CSRF persistence, plus real
     daemon E2E `wave.start` -> background workers + verification -> single
     idempotent `file_signal` wakeup -> `wave.status`.
3. COCO-BETA-R58 (Five real state-machine frictions):
   - `T#44–48`: auditable `oracle.apply_decomposition(amendment_reason=...)`
     (`author_content_ref`, `amended_workpacks_ref`, `amendment_reason`,
     `amended_by`, `oracle.amended` event; rejects missing `amendment_reason`)
     and `task.retry` on pre-freeze `OUTPUT_READY` `analysis` (`t-oracle`).
   - `T#114`: direct in-place `task.retry` on `OUTPUT_READY` `independent_test`
     after failed combined `verification.local` (preserving worktree + attaching
     `retry_local_verification_id`).
   - `T#127`: smooth `task.retry` on `OUTPUT_READY` failed-verification Develop
     task with `reopen_completed_local=True`, and auto-reopen on `DONE/local`
     Develop task with `NEEDS_POLISH` visual review when `reopen_completed_local`
     is omitted.
   - `T#38`: `subagent.status` resolving current attempt from `task_id` alone.
   - `T#149`: `verification.materialize_local` omitting `output_dir` into
     `<COCO_HOME>/deliveries/<...>` and hinting `deliveries/` on illegal
     `COCO_HOME` subdirectories.
4. COCO-BETA-R59 (`controller/ui_mock_preview.py`, `pyproject.toml`,
   `adapters/cli_harnesses.py`, `skills/*`, `README.md`):
   - `pyproject.toml` `coco-ui-mock-preview = "controller.ui_mock_preview:main"`.
   - `controller.ui_mock_preview.run_mock_preview` ephemeral loopback `127.0.0.1:0`
     static + declarative JSON `mock_routes` server + real `coco-ui-probe` dual-viewport
     rendering with sanitized PNG screenshots, runtime JS failure detection, and
     path-traversal / escaping-symlink rejection.
   - Seatbelt-safe file bridge (`PreviewBridge` + `COCO_PREVIEW_BRIDGE_DIR`) end-to-end
     CLI execution returning real sanitized PNGs and rejecting escaping paths safely.
   - `_build_prompt`, `skills/*`, and `README.md` M16 alignment (`coco-ui-mock-preview`)
     with zero forbidden demo-specific terms (including `"Release Inspector"`).
"""

import asyncio
from copy import deepcopy
import hashlib
import importlib
import inspect
from itertools import count
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tomllib

import pytest

import adapters.cli_harnesses as cli_harnesses
from cli.client import request as ipc_request
import controller.architect as architect
from controller.errors import DeliveryError
import controller.ui_probe as ui_probe
import mcp_facade
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import INVOCATION, commit_files, git
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    NODE_CORE_STUB,
    NODE_SERVER_GOOD,
    NODE_SERVER_STUB,
    NODE_THREE_WAY_TEST,
    NODE_TWO_WAY_TEST,
    NODE_UI_GOOD,
    NODE_UI_STUB,
    _MultiNodeDelivery,
    _render_workpacks_markdown,
    _sample_workpacks_payload,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    NODE_CORE_ONLY_TEST,
    _make_executable,
    _make_wave_mock_codex,
    _read_jsonl,
)
from test_m14_r48_r51_world_knowledge_design_and_pruned_qa_contract import (
    _sample_design_decisions,
    _sample_verification_plan,
)
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    CLEAN_WORKBENCH_HTML,
    EXPECTED_ARCHETYPES,
    FORBIDDEN_DEMO_TERMS as M15_FORBIDDEN_DEMO_TERMS,
    _complete_dispatched_git,
    _make_png_with_ancillary_text,
    _parse_and_verify_png_chunks,
    _sample_design_brief,
)
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent

EXPECTED_DESIGN_PROFILES = (
    "auto",
    "tactile_glass",
    "editorial_craft",
    "neutral_utility",
    "none",
)

FORBIDDEN_DEMO_TERMS = (
    *M15_FORBIDDEN_DEMO_TERMS,
    "Release Inspector",
)

NODE_BROKEN_CORE_TEST = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { computeTotal } from "../src/core/calc.mjs";\n\n'
    'test("core computes weighted total", () => {\n'
    "  assert.equal(computeTotal([{ price: 10, qty: 2 }]), 9999);\n"
    "});\n"
)


# ---------------------------------------------------------------------------
# Independent M16 test helpers (zero reliance on unpinned production internals)
# ---------------------------------------------------------------------------


def _sample_requirement_coverage() -> list[dict]:
    return [
        {
            "requirement": "Pre-fill representative inputs and expose primary action above fold",
            "entry_point": "public/index.html#calc-form",
            "behavior_ids": ["dd-zero-friction-defaults", "dd-cta-end-of-flow"],
            "verification_ids": ["vp-ui-ergonomics"],
        },
        {
            "requirement": "Compute exact weighted totals through core module and HTTP API",
            "entry_point": "src/server/router.mjs#handleQuote",
            "behavior_ids": ["dd-zero-friction-defaults"],
            "verification_ids": ["vp-core-totals", "vp-api-composition"],
        },
    ]


def _install_mock_ui_probe(
    monkeypatch,
    *,
    audit_passed: bool = True,
    audit_issues: list[str] | None = None,
) -> None:
    png_bytes = _make_png_with_ancillary_text("m16-mock-png-sentinel")
    issues = list(audit_issues or ([] if audit_passed else ["[1440x900] H5_RENDER_LEAK: undefined text"]))

    def fake_run_probe(argv: list[str]) -> tuple[int, dict]:
        out_arg = argv[argv.index("--out") + 1]
        vp_arg = argv[argv.index("--viewports") + 1]
        viewports = ui_probe._parse_viewports(vp_arg)
        entries = []
        for width, height in viewports:
            vp_out = ui_probe._resolve_viewport_out_path(Path(out_arg), width, height, multi=True)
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
                    "title": "M16 Mock",
                    "root_text_len": 48,
                    "scroll_width": width,
                    "client_width": width,
                    "horizontal_overflow": False,
                    "interactive_count": 3,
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
                            "max_border_nesting": 2,
                            "distinct_font_sizes": 3,
                            "mobile_visual_dom_inverted": False,
                        },
                    },
                    "ergonomics_warnings": [],
                },
                "audit_passed": audit_passed,
                "audit_issues": list(issues),
            })
        return 0, {
            "ok": True,
            "engine": "mock-webkit",
            "target": "public/index.html",
            "viewports": entries,
            "audit_passed": audit_passed,
            "audit_issues": list(issues),
            "ergonomics_warnings": [],
        }

    monkeypatch.setattr(ui_probe, "run_probe", fake_run_probe)


def _setup_four_ready_local_tasks(
    tmp_path: Path,
    *,
    scope: str,
    max_concurrent: int = 3,
    harness_name: str = "codex",
) -> tuple[ControllerFixture, _MultiNodeDelivery]:
    """Create a real ControllerFixture with 4 READY parallel tasks (independent_test + 3 develop)."""
    ctrl_dir = tmp_path / f"ctrl-{scope}"
    ctrl_dir.mkdir(parents=True, exist_ok=True)
    harness = ControllerFixture(ctrl_dir)
    pool_entries = [
        {"model": "gpt-6-astra", "effort": "high", "harness": harness_name},
        {"model": "gpt-6-astra", "effort": "medium", "harness": harness_name},
    ]
    config = {
        "schemaVersion": 1,
        "groups": {
            "local": {
                "maxConcurrent": max_concurrent,
                "pool": {"test": pool_entries, "develop": pool_entries},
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
    # Restore our `local` resource pool after `_MultiNodeDelivery.__init__` resets resources to `g`.
    harness.resource_source.write_text(json.dumps(config), encoding="utf-8")
    harness.query("resources.reload", "authority", caller=harness.operator)
    p.write(
        "resources.observe",
        scope_id="authority",
        observation={"signal": "HOST_EXPOSED", "source": "m16-lease-fixture", "harness": harness_name},
    )

    # Produce 4 parallel workpacks via t-oracle (`independent_test` + 3 `develop` tasks).
    wp = _sample_workpacks_payload()
    wp["tasks"][0]["task_id"] = "independent_test"
    wp["tasks"][1]["task_id"] = "dev-core"
    wp["tasks"][2]["task_id"] = "dev-server"
    wp["tasks"][3]["task_id"] = "dev-ui"
    # Give `independent_test`, `dev-core`, `dev-server` high effort and `dev-ui` medium effort
    # so LPT deterministically grants `independent_test` + 2 develop tasks first and defers `dev-ui`.
    wp["tasks"][0]["resource_policy"] = {"constraints": {"effort": "high"}}
    wp["tasks"][1]["resource_policy"] = {"constraints": {"effort": "high"}}
    wp["tasks"][2]["resource_policy"] = {"constraints": {"effort": "high"}}
    wp["tasks"][3]["resource_policy"] = {"constraints": {"effort": "medium"}}

    obj_ref = p.object(_render_workpacks_markdown(wp))
    t_oracle = p.get("t-oracle")
    reserved = p.write(
        "task.dispatch",
        task_id="t-oracle",
        expected_revision=t_oracle["task_revision"],
        config_groups=["local"],
        invocation=INVOCATION,
    )["attempt"]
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
        handle=f"m16-oracle:{begun['attempt_id']}",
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
            "outputs": [{"kind": "object", "ref": obj_ref}],
        },
    )
    review_ref = p.object("Leader approved 4-way parallel M16 workpacks.")
    p.write(
        "oracle.apply_decomposition",
        task_id="t-oracle",
        expected_revision=t_oracle["task_revision"],
        author_attempt_id=running["attempt_id"],
        oracle_id="oracle-v1",
        content_ref=obj_ref,
        review_ref=review_ref,
        actor_id="owner",
        raw_message="Approve M16 4-task parallel wave.",
    )
    for tid in ("independent_test", "dev-core", "dev-server", "dev-ui"):
        assert p.get(tid)["state"] == "READY", tid
    return harness, p


def _expire_lease_in_store(store, scope: str, *, attempt_id: str, lease_id: str) -> int:
    """Force an active lease's expiry timestamp into the past across store records."""
    past_epoch = time.time() - 120.0
    past_iso = "2000-01-01T00:00:00+00:00"
    updated = 0

    def _mutate(obj) -> bool:
        changed = False
        if isinstance(obj, dict):
            for key, val in list(obj.items()):
                if key in {"lease_expires_at", "expires_at"} and val is not None:
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        obj[key] = past_epoch
                        changed = True
                    elif isinstance(val, str):
                        obj[key] = past_iso
                        changed = True
                elif isinstance(val, (dict, list)):
                    if _mutate(val):
                        changed = True
        elif isinstance(obj, list):
            for item in obj:
                if _mutate(item):
                    changed = True
        return changed

    rows = list(store.db.execute("SELECT kind, id, revision, data FROM records WHERE scope=?", (scope,)))
    for row in rows:
        raw = row["data"]
        if attempt_id not in raw and lease_id not in raw:
            continue
        parsed = json.loads(raw)
        if _mutate(parsed):
            store.db.execute(
                "UPDATE records SET data=? WHERE scope=? AND kind=? AND id=?",
                (json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False), scope, row["kind"], row["id"]),
            )
            updated += 1
    return updated


def _invoke_dispatch_wakeup(wakeup_mod, callback: dict, *, message: str, payload: dict):
    """Invoke `dispatch_wakeup` cleanly using its declared public signature."""
    fn = wakeup_mod.dispatch_wakeup
    params = list(inspect.signature(fn).parameters.values())
    positional = [
        param for param in params
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    kw_names = {param.name for param in params}
    if positional and positional[0].name in {"harness", "name", "adapter", "adapter_name"}:
        args = [callback["harness"]]
        if len(positional) >= 2:
            args.append(callback)
        if len(positional) >= 3:
            third = positional[2]
            args.append(message if third.name in {"message", "prompt", "text"} or third.annotation is str else payload)
        kwargs = {}
        if "message" in kw_names and len(positional) < 3:
            kwargs["message"] = message
        if "payload" in kw_names and len(positional) < 3:
            kwargs["payload"] = payload
        return fn(*args, **kwargs)

    args = [callback]
    if len(positional) >= 2:
        second = positional[1]
        if second.name in {"message", "prompt", "text"} or second.annotation is str:
            args.append(message)
        else:
            args.append(payload)
    kwargs = {}
    if len(positional) < 2:
        if "message" in kw_names:
            kwargs["message"] = message
        elif "payload" in kw_names:
            kwargs["payload"] = payload
        elif "event" in kw_names:
            kwargs["event"] = payload
    elif len(positional) >= 2 and positional[1].name in {"message", "prompt", "text"}:
        for extra_key in ("payload", "event", "metadata", "context"):
            if extra_key in kw_names:
                kwargs[extra_key] = payload
                break
    return fn(*args, **kwargs)


def _call_lease_renew(harness: ControllerFixture, p: _MultiNodeDelivery, entry: dict, *, ttl_seconds: int = 1200) -> dict:
    """Call `lease.renew` using the exact identifier/TTL field names declared by `command.contract`."""
    contract = harness.query("command.contract", "authority", command="lease.renew")
    allowed = set(contract["required_fields"]) | set(contract["optional_fields"])
    payload: dict = {}
    if "lease_id" in allowed:
        payload["lease_id"] = entry["lease_id"]
    if "attempt_id" in allowed:
        payload["attempt_id"] = entry["attempt_id"]
    if "lease_ttl_seconds" in allowed:
        payload["lease_ttl_seconds"] = ttl_seconds
    elif "ttl_seconds" in allowed:
        payload["ttl_seconds"] = ttl_seconds
    elif "extend_seconds" in allowed:
        payload["extend_seconds"] = ttl_seconds
    assert payload, f"lease.renew contract lacks expected identifier/TTL fields: {contract}"
    return p.write("lease.renew", **payload)


# =============================================================================
# COCO-BETA-R56: Debiased configurable design philosophy, requirement_coverage
#                & dual-axis visual review gate
# =============================================================================


def test_r56_design_philosophy_profiles_remove_saas_bias_and_support_custom_guidance():
    design_references = importlib.import_module("controller.design_references")

    assert getattr(design_references, "DESIGN_CATALOGUE_VERSION", None) == 1
    assert getattr(design_references, "DESIGN_PHILOSOPHY_VERSION", None) == 1
    profiles = getattr(design_references, "DESIGN_PHILOSOPHY_PROFILES", None)
    assert tuple(profiles) == EXPECTED_DESIGN_PROFILES, profiles

    guidance_map = getattr(design_references, "DESIGN_PHILOSOPHY_GUIDANCE", None)
    assert isinstance(guidance_map, dict), guidance_map
    assert set(guidance_map.keys()) == set(EXPECTED_DESIGN_PROFILES), guidance_map

    # Workbench archetype removes hardcoded Linear/Vercel cold-gray SaaS bias.
    catalogue = design_references.DESIGN_REFERENCE_CATALOGUE
    assert set(catalogue.keys()) == EXPECTED_ARCHETYPES
    workbench_text = json.dumps(catalogue["workbench"], ensure_ascii=False)
    assert "Linear" not in workbench_text, workbench_text
    assert "Vercel" not in workbench_text, workbench_text

    # `render_design_catalogue_summary(design_profile=..., design_guidance=...)` supports all 5 profiles.
    render_fn = design_references.render_design_catalogue_summary
    sig = inspect.signature(render_fn)
    assert {"design_profile", "design_guidance"} <= set(sig.parameters), sig

    auto_summary = render_fn(design_profile="auto")
    assert render_fn() == auto_summary
    assert re.search(r"(?i)(tactile|physical|translucen|material|depth|layered|light)", auto_summary), auto_summary
    assert not re.search(
        r"(?i)(?<!never\s)(?<!not\s)\b(?:avoid|forbid|ban|prohibit|disallow)\s+(?:all\s+)?(?:gradients?|branded\s+headers?)\b",
        auto_summary,
    ), auto_summary
    assert not re.search(r"(?i)\b(?:never\s+use|no)\s+(?:gradients?|branded\s+headers?)\b", auto_summary), auto_summary

    glass_summary = render_fn(design_profile="tactile_glass")
    assert re.search(r"(?i)liquid\s+glass", glass_summary), glass_summary
    assert re.search(r"(?i)(tactile|physical)", glass_summary), glass_summary
    assert re.search(r"(?i)(translucen|depth|glass)", glass_summary), glass_summary
    assert re.search(r"(?i)(specular|highlight|shadow|light|fluid)", glass_summary), glass_summary

    editorial_summary = render_fn(design_profile="editorial_craft")
    utility_summary = render_fn(design_profile="neutral_utility")
    none_summary = render_fn(design_profile="none")

    for label, text in (
        ("auto", auto_summary),
        ("tactile_glass", glass_summary),
        ("editorial_craft", editorial_summary),
        ("neutral_utility", utility_summary),
        ("none", none_summary),
    ):
        for archetype in EXPECTED_ARCHETYPES:
            assert archetype in text, (label, archetype)
        for forbidden in FORBIDDEN_DEMO_TERMS:
            assert not re.search(re.escape(forbidden), text, re.IGNORECASE), (label, forbidden)

    # `none` omits built-in aesthetic philosophy guidance while preserving neutral archetypes.
    assert not re.search(r"(?i)liquid\s+glass", none_summary), none_summary
    assert len(none_summary) < len(auto_summary) and len(none_summary) < len(glass_summary), (
        len(none_summary),
        len(auto_summary),
        len(glass_summary),
    )
    assert len({auto_summary, glass_summary, editorial_summary, utility_summary, none_summary}) == 5

    # Custom `design_guidance` is injected verbatim.
    custom_text = "Custom brutalist mono craft"
    custom_summary = render_fn(design_profile="auto", design_guidance=custom_text)
    assert custom_text in custom_summary, custom_summary
    custom_on_none = render_fn(design_profile="none", design_guidance=custom_text)
    assert custom_text in custom_on_none, custom_on_none

    # Invalid `design_profile` raises `ValueError`.
    for bad_profile in ("cyberpunk_neon", "", "   ", 123):
        with pytest.raises(ValueError):
            render_fn(design_profile=bad_profile)


def test_r56_project_design_profile_persistence_context_prompt_and_requirement_coverage(tmp_path):
    custom_guidance = "Custom brutalist mono craft"
    decisions = _sample_design_decisions()
    plan = _sample_verification_plan()
    req_coverage = _sample_requirement_coverage()

    # 1) `coco-workpacks` v1 `requirement_coverage` validation (valid, omitted, and negative cases).
    base_wp = _sample_workpacks_payload()
    base_wp["design_decisions"] = deepcopy(decisions)
    base_wp["verification_plan"] = deepcopy(plan)
    assert "requirement_coverage" not in architect.extract_and_validate_workpacks(base_wp)

    with_cov = deepcopy(base_wp)
    with_cov["requirement_coverage"] = deepcopy(req_coverage)
    validated_dict = architect.extract_and_validate_workpacks(with_cov)
    assert validated_dict.get("requirement_coverage") == req_coverage, validated_dict
    validated_md = architect.extract_and_validate_workpacks(_render_workpacks_markdown(with_cov))
    assert validated_md.get("requirement_coverage") == req_coverage, validated_md

    def _mutated_cov(mutate):
        candidate = deepcopy(with_cov)
        mutate(candidate["requirement_coverage"])
        return candidate

    bad_cov_cases = [
        ("dangling_behavior_id", _mutated_cov(lambda rows: rows[0]["behavior_ids"].append("dd-nonexistent"))),
        ("dangling_verification_id", _mutated_cov(lambda rows: rows[0]["verification_ids"].append("vp-nonexistent"))),
        ("blank_requirement", _mutated_cov(lambda rows: rows[0].__setitem__("requirement", "   "))),
        ("blank_entry_point", _mutated_cov(lambda rows: rows[0].__setitem__("entry_point", ""))),
        ("empty_behavior_ids", _mutated_cov(lambda rows: rows[0].__setitem__("behavior_ids", []))),
        ("empty_verification_ids", _mutated_cov(lambda rows: rows[0].__setitem__("verification_ids", []))),
        ("unknown_key", _mutated_cov(lambda rows: rows[0].__setitem__("extra_field", "invalid"))),
    ]
    for label, bad_payload in bad_cov_cases:
        with pytest.raises(DeliveryError) as exc_info:
            architect.extract_and_validate_workpacks(bad_payload)
        assert exc_info.value.code == "INPUT_INVALID", (label, exc_info.value.as_dict())

    # 2) `project.register` + `baseline.confirm` reject invalid `design_profile` with `INPUT_INVALID`.
    ctrl_dir = tmp_path / "ctrl-r56"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        repo = tmp_path / "repo-r56"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        commit_files(
            repo,
            {
                "package.json": json.dumps({"name": "coco-m16-r56", "version": "1.0.0", "type": "module"}) + "\n",
                "src/core/calc.mjs": NODE_CORE_STUB,
                "src/server/router.mjs": NODE_SERVER_STUB,
                "public/view.mjs": NODE_UI_STUB,
            },
        )
        pool_entries = [
            {"model": "tier-high", "effort": "high", "harness": "native"},
            {"model": "tier-medium", "effort": "medium", "harness": "native"},
        ]
        harness.resource_source.write_text(
            json.dumps({"g": {"maxConcurrent": 4, "pool": {"test": pool_entries, "develop": pool_entries}}}),
            encoding="utf-8",
        )
        harness.query("resources.reload", "authority", caller=harness.operator)
        harness.observe_native()

        with pytest.raises(DeliveryError) as bad_reg:
            harness.write(
                "project.register",
                "bad-prof-proj",
                caller=harness.operator,
                expected_absent=True,
                repository_id="local-bad-prof",
                name="Invalid Design Profile Project",
                target_branch="main",
                workspace=str(repo),
                policy={"design_profile": "invalid_style"},
            )
        assert bad_reg.value.code == "INPUT_INVALID", bad_reg.value.as_dict()

        # Register valid project with `tactile_glass` + custom `design_guidance`.
        harness.write(
            "project.register",
            "m16-r56",
            caller=harness.operator,
            expected_absent=True,
            repository_id="local-m16-r56",
            name="M16 Design Philosophy Project",
            target_branch="main",
            workspace=str(repo),
            policy={
                "delivery_mode": "quality",
                "design_profile": "tactile_glass",
                "design_guidance": custom_guidance,
            },
        )

        # `baseline.confirm` also rejects invalid `design_profile` with `INPUT_INVALID`.
        with pytest.raises(DeliveryError) as bad_base:
            harness.write(
                "baseline.confirm",
                "m16-r56",
                expected_revision=0,
                baseline={"requirements": ["Build tactile workbench"]},
                raw_message="Reject invalid baseline design profile.",
                actor_id="owner",
                design_profile="nonexistent_profile",
            )
        assert bad_base.value.code == "INPUT_INVALID", bad_base.value.as_dict()

        harness.write(
            "baseline.confirm",
            "m16-r56",
            expected_revision=0,
            baseline={"requirements": ["Build tactile workbench with full requirement coverage"]},
            raw_message="Approve M16 baseline.",
            actor_id="owner",
        )
        status = harness.query("project.status", "m16-r56")
        proj = status["project"]
        assert (proj.get("design_profile") or (proj.get("policy") or {}).get("design_profile")) == "tactile_glass", proj
        assert (proj.get("design_guidance") or (proj.get("policy") or {}).get("design_guidance")) == custom_guidance, proj

        harness.write(
            "plan.commit",
            "m16-r56",
            expected_revision=0,
            baseline_ref=proj["baseline_ref"],
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            ],
        )
        harness.write("run.start", "m16-r56", expected_revision=0)

        # Dispatch `t-oracle` -> `task.context` reflects `design_profile` & `design_guidance`,
        # and `_build_prompt` renders them in `quality` mode.
        t_oracle = harness.query("task.get", "m16-r56", task_id="t-oracle")
        oracle_att = harness.write(
            "task.dispatch",
            "m16-r56",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            config_groups=["g"],
            invocation=INVOCATION,
        )["result"]["attempt"]
        oracle_ctx = harness.query("task.context", "m16-r56", task_id="t-oracle", attempt_id=oracle_att["attempt_id"])
        assert oracle_ctx["inputs"].get("design_profile") == "tactile_glass", oracle_ctx["inputs"]
        assert oracle_ctx["inputs"].get("design_guidance") == custom_guidance, oracle_ctx["inputs"]

        oracle_prompt = cli_harnesses._build_prompt(oracle_ctx, None)
        assert custom_guidance in oracle_prompt, oracle_prompt
        assert re.search(r"(?i)(liquid\s+glass|tactile_glass|tactile)", oracle_prompt), oracle_prompt

        # Complete `t-oracle` with `requirement_coverage` and freeze via `oracle.apply_decomposition`.
        wp_obj_ref = harness.write("object.put", "m16-r56", content=_render_workpacks_markdown(with_cov))["result"][
            "object_ref"
        ]
        begun = harness.write(
            "subagent.begin",
            "m16-r56",
            attempt_id=oracle_att["attempt_id"],
            expected_revision=oracle_att["revision"],
            ticket=oracle_att["ticket"],
            plan_digest=oracle_att["plan_digest"],
        )["result"]
        running = harness.write(
            "subagent.bind",
            "m16-r56",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m16-r56:{begun['attempt_id']}",
        )["result"]
        t_oracle = harness.query("task.get", "m16-r56", task_id="t-oracle")
        harness.write(
            "task.submit_result",
            "m16-r56",
            attempt_id=running["attempt_id"],
            expected_revision=t_oracle["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": "m16-r56",
                "task_id": "t-oracle",
                "task_revision": t_oracle["task_revision"],
                "task_brief_digest": t_oracle["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": proj["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": wp_obj_ref}],
            },
        )
        review_ref = harness.write("object.put", "m16-r56", content="Reviewed R56 oracle.")["result"]["object_ref"]
        harness.write(
            "oracle.apply_decomposition",
            "m16-r56",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            author_attempt_id=running["attempt_id"],
            oracle_id="oracle-v1",
            content_ref=wp_obj_ref,
            review_ref=review_ref,
            actor_id="owner",
            raw_message="Approve decomposed workpacks with requirement_coverage.",
        )

        details = harness.query("project.brief", "m16-r56", include_details=True)["details"]
        oracles = {row["oracle_id"]: row for row in details["oracles"]}
        assert oracles["oracle-v1"].get("requirement_coverage") == req_coverage, oracles["oracle-v1"]

        # Dispatch `t-dev-ui` -> `task.context` includes `design_profile`, `design_guidance`,
        # and `requirement_coverage`; `_build_prompt` renders `design_profile` & `design_guidance`.
        dev_ui = harness.query("task.get", "m16-r56", task_id="t-dev-ui")
        base_sha = git(repo, "rev-parse", "HEAD")
        dev_att = harness.write(
            "task.dispatch",
            "m16-r56",
            task_id="t-dev-ui",
            expected_revision=dev_ui["task_revision"],
            config_groups=["g"],
            invocation=INVOCATION,
            workspace_prepare={"branch": "coco/t-dev-ui", "base_commit": base_sha},
        )["result"]["attempt"]
        dev_ctx = harness.query("task.context", "m16-r56", task_id="t-dev-ui", attempt_id=dev_att["attempt_id"])
        dev_inputs = dev_ctx["inputs"]
        assert dev_inputs.get("design_profile") == "tactile_glass", dev_inputs
        assert dev_inputs.get("design_guidance") == custom_guidance, dev_inputs
        assert (
            dev_inputs.get("oracle_requirement_coverage") or dev_inputs.get("requirement_coverage")
        ) == req_coverage, dev_inputs

        dev_prompt = cli_harnesses._build_prompt(dev_ctx, "# Frozen Oracle\nAll contracts frozen.")
        assert custom_guidance in dev_prompt, dev_prompt
        assert re.search(r"(?i)(liquid\s+glass|tactile_glass|tactile)", dev_prompt), dev_prompt
    finally:
        harness.controller.close()


def test_r56_review_record_visual_dual_axis_ergonomics_and_aesthetics_gate(tmp_path, monkeypatch):
    _install_mock_ui_probe(monkeypatch, audit_passed=True)
    ctrl_dir = tmp_path / "ctrl-r56-visual"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        contract = harness.query("command.contract", "authority", command="review.record_visual")
        assert {"ergonomics_passed", "aesthetics_passed"} <= set(contract["optional_fields"]), contract
        assert contract["fields"]["ergonomics_passed"]["type"] == "boolean", contract["fields"]
        assert contract["fields"]["aesthetics_passed"]["type"] == "boolean", contract["fields"]

        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r56-visual",
            scope="m16-r56-visual",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/index.html": CLEAN_WORKBENCH_HTML})

        ver = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe={"html": "public/index.html", "viewports": ["1440x900", "390x844"], "audit": True},
            wall_seconds=30,
        )
        assert ver["status"] == "PASSED", ver
        vid = ver["verification_id"]

        # Rejects `verdict="PASS"` when either `aesthetics_passed=False` or `ergonomics_passed=False`.
        for kwargs in (
            {"ergonomics_passed": True, "aesthetics_passed": False},
            {"ergonomics_passed": False, "aesthetics_passed": True},
            {"ergonomics_passed": False, "aesthetics_passed": False},
        ):
            with pytest.raises(DeliveryError) as err:
                p.write(
                    "review.record_visual",
                    verification_id=vid,
                    verdict="PASS",
                    summary="Attempt contradictory PASS.",
                    **kwargs,
                )
            assert err.value.code == "INPUT_INVALID", (kwargs, err.value.as_dict())

        # Accepts `NEEDS_POLISH` with `ergonomics_passed=True, aesthetics_passed=False` and persists both flags.
        polish = p.write(
            "review.record_visual",
            verification_id=vid,
            verdict="NEEDS_POLISH",
            summary="Ergonomics pass, visual craft needs polish.",
            findings=["Elevate surface depth and focal hierarchy."],
            ergonomics_passed=True,
            aesthetics_passed=False,
        )
        assert polish["verdict"] == "NEEDS_POLISH", polish
        assert polish.get("ergonomics_passed") is True, polish
        assert polish.get("aesthetics_passed") is False, polish

        # Accepts `PASS` with both flags True and persists them cleanly.
        passed = p.write(
            "review.record_visual",
            verification_id=vid,
            verdict="PASS",
            summary="Both ergonomics and visual craft verified.",
            ergonomics_passed=True,
            aesthetics_passed=True,
        )
        assert passed["verdict"] == "PASS", passed
        assert passed.get("ergonomics_passed") is True, passed
        assert passed.get("aesthetics_passed") is True, passed
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R57: Partial-quota semaphore leases & extensible async wave wakeup
# =============================================================================


def test_r57_command_contracts_and_mcp_facade_expose_lease_and_async_wave_apis(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r57-contracts"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        names = set(harness.query("command.list", "authority", caller=harness.operator, names_only=True)["commands"])
        expected_commands = (
            "wave.acquire",
            "lease.release",
            "lease.renew",
            "wave.collect_and_verify",
            "wave.start",
            "wave.status",
        )
        for cmd in expected_commands:
            assert cmd in names, f"Missing M16 command {cmd!r} in command.list"
            contract = harness.query("command.contract", "authority", caller=harness.operator, command=cmd)
            assert "scope_id" in contract["required_fields"], (cmd, contract)
            assert contract["reject_unknown"] is True, (cmd, contract)

        expected_mcp = (
            "delivery_wave_acquire",
            "delivery_lease_release",
            "delivery_lease_renew",
            "delivery_wave_collect_and_verify",
            "delivery_wave_start",
            "delivery_wave_status",
        )
        tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
        for tool_name in expected_mcp:
            fn = getattr(mcp_facade, tool_name, None)
            assert callable(fn) and inspect.iscoroutinefunction(fn), f"Missing async mcp_facade.{tool_name}"
            assert tool_name in tools, f"Tool {tool_name!r} not registered on FastMCP server"
    finally:
        harness.controller.close()


def test_r57_partial_quota_semaphore_acquire_early_release_retry_owned_paths_and_collect_verify(tmp_path):
    harness, p = _setup_four_ready_local_tasks(
        tmp_path, scope="m16-lease-quota", max_concurrent=3, harness_name="codex"
    )
    try:
        # 1) 4 ready tasks vs `maxConcurrent: 3` -> grants 3, defers 1 (`CAPACITY_LIMITED`).
        raw_acq1 = p.call(
            "wave.acquire",
            {
                "scope_id": p.scope,
                "request_id": "acq-1",
                "config_groups": ["local"],
                "caller_harness": "codex",
                "execution_mode": "auto",
                "lease_ttl_seconds": 600,
            },
        )
        assert raw_acq1["accepted"] is True, raw_acq1
        acq1 = raw_acq1["result"]
        assert acq1["quota"] == {"requested": 4, "granted": 3, "deferred": 1, "remaining_slots": 0}, acq1
        granted1 = acq1["granted"]
        deferred1 = acq1["deferred"]
        assert len(granted1) == 3 and len(deferred1) == 1, acq1
        assert deferred1[0]["reason"] == "CAPACITY_LIMITED", deferred1[0]
        deferred_tid = deferred1[0]["task_id"]

        by_task: dict[str, dict] = {}
        worktrees: dict[str, Path] = {}
        prompts: dict[str, str] = {}
        for entry in granted1:
            tid = entry["task_id"]
            by_task[tid] = entry
            assert entry["execution_mode"] == "native_lease", entry
            assert isinstance(entry.get("lease_id"), str) and entry["lease_id"].strip(), entry
            assert isinstance(entry.get("attempt_id"), str) and entry["attempt_id"].strip(), entry
            wt = Path(entry["worktree"]).resolve()
            assert wt.is_dir() and wt != p.repo.resolve(), (tid, wt)
            worktrees[tid] = wt
            prompt_path = Path(entry["launch_prompt_path"])
            assert prompt_path.is_file(), (tid, prompt_path)
            mode = stat.S_IMODE(os.lstat(prompt_path).st_mode)
            assert mode == 0o600, f"Expected 0600 launch_prompt_path perms for {tid}, got {oct(mode)}"
            prompts[tid] = prompt_path.read_text(encoding="utf-8")
            hint = entry.get("native_launch_hint")
            assert isinstance(hint, dict) and hint.get("fork_turns") == "none", (tid, hint)

        assert len(set(worktrees.values())) == 3, worktrees

        # Role isolation: `independent_test` prompt contains ZERO sibling develop worktree paths,
        # and every develop prompt contains ZERO sibling test/develop worktree paths.
        assert "independent_test" in by_task, by_task
        test_wt_str = str(worktrees["independent_test"])
        for dev_tid in [tid for tid in by_task if tid != "independent_test"]:
            dev_wt_str = str(worktrees[dev_tid])
            assert dev_wt_str not in prompts["independent_test"], (
                f"Develop worktree {dev_wt_str!r} leaked into independent_test prompt"
            )
            assert test_wt_str not in prompts[dev_tid], (
                f"Test worktree {test_wt_str!r} leaked into {dev_tid} prompt"
            )

        # 2) Early partial release of 1 FAILED develop task while the other 2 leases remain active.
        failed_tid = next(tid for tid in by_task if tid != "independent_test")
        failed_entry = by_task.pop(failed_tid)
        rel_fail = p.write(
            "lease.release",
            releases=[
                {
                    "attempt_id": failed_entry["attempt_id"],
                    "outcome": "FAILED",
                    "summary": "Simulated failure",
                }
            ],
        )
        assert rel_fail["available_slots"] >= 1, rel_fail

        # Immediate second `wave.acquire` grants the deferred 4th task (1 granted, 0 deferred).
        acq2 = p.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        assert acq2["quota"]["granted"] == 1 and acq2["quota"]["deferred"] == 0, acq2
        assert len(acq2["granted"]) == 1 and acq2["granted"][0]["task_id"] == deferred_tid, acq2
        by_task[deferred_tid] = acq2["granted"][0]

        # Failed task can be retried cleanly (`task.retry`) to return to READY.
        failed_rec = p.get(failed_tid)
        retried = p.write(
            "task.retry",
            task_id=failed_tid,
            expected_revision=failed_rec["revision"],
            reason="Retry failed native_lease worker cleanly.",
        )
        assert retried["state"] == "READY", retried

        # 3) Write clean in-scope files for `independent_test`, `dev-core` (or surviving dev), and `deferred_tid`.
        files_for_task = {
            "independent_test": {"tests/app.test.mjs": NODE_THREE_WAY_TEST},
            "dev-core": {"src/core/calc.mjs": NODE_CORE_GOOD},
            "dev-server": {"src/server/router.mjs": NODE_SERVER_GOOD},
            "dev-ui": {"public/view.mjs": NODE_UI_GOOD},
        }
        # First test fail-closed rejection when main repo is dirty on `lease.release(SUCCEEDED)`.
        check_dirty_tid = deferred_tid
        dirty_wt = Path(by_task[check_dirty_tid]["worktree"])
        for rel_path, content in files_for_task[check_dirty_tid].items():
            target = dirty_wt / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        dirty_main_file = p.repo / "main-repo-dirty-sentinel.txt"
        dirty_main_file.write_text("uncommitted main repo change\n", encoding="utf-8")
        try:
            dirty_rejected = False
            try:
                p.write(
                    "lease.release",
                    releases=[{"attempt_id": by_task[check_dirty_tid]["attempt_id"], "outcome": "SUCCEEDED"}],
                )
            except DeliveryError:
                dirty_rejected = True
            if not dirty_rejected:
                assert p.get(check_dirty_tid)["state"] != "OUTPUT_READY", (
                    "Dirty main repo must fail-closed and never transition task to OUTPUT_READY"
                )
                assert p.read("subagent.status", attempt_id=by_task[check_dirty_tid]["attempt_id"])["state"] != "SUCCEEDED"
        finally:
            dirty_main_file.unlink(missing_ok=True)

        # If dirty check closed the attempt as FAILED, retry & re-acquire `check_dirty_tid` after freeing a slot.
        for tid in [t for t in list(by_task) if t != check_dirty_tid]:
            wt = Path(by_task[tid]["worktree"])
            for rel_path, content in files_for_task[tid].items():
                target = wt / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            p.write(
                "lease.release",
                releases=[{"attempt_id": by_task[tid]["attempt_id"], "outcome": "SUCCEEDED"}],
            )
            assert p.get(tid)["state"] == "OUTPUT_READY", (tid, p.get(tid))

        if p.get(check_dirty_tid)["state"] == "BLOCKED":
            p.write(
                "task.retry",
                task_id=check_dirty_tid,
                expected_revision=p.get(check_dirty_tid)["revision"],
                reason="Re-run after cleaning main repo.",
            )
            re_acq = p.write(
                "wave.acquire",
                config_groups=["local"],
                task_ids=[check_dirty_tid],
                caller_harness="codex",
                execution_mode="auto",
                lease_ttl_seconds=600,
            )
            by_task[check_dirty_tid] = re_acq["granted"][0]
            wt = Path(by_task[check_dirty_tid]["worktree"])
            for rel_path, content in files_for_task[check_dirty_tid].items():
                target = wt / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
        p.write(
            "lease.release",
            releases=[{"attempt_id": by_task[check_dirty_tid]["attempt_id"], "outcome": "SUCCEEDED"}],
        )
        assert p.get(check_dirty_tid)["state"] == "OUTPUT_READY", p.get(check_dirty_tid)

        # 4) Acquire retried `failed_tid` and verify owned_paths violation is rejected fail-closed.
        acq_retry = p.write(
            "wave.acquire",
            config_groups=["local"],
            task_ids=[failed_tid],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        assert len(acq_retry["granted"]) == 1, acq_retry
        retry_entry = acq_retry["granted"][0]
        retry_wt = Path(retry_entry["worktree"])
        out_of_scope = retry_wt / "outside-scope-sentinel.txt"
        out_of_scope.write_text("unauthorized edit outside owned_paths\n", encoding="utf-8")
        for rel_path, content in files_for_task[failed_tid].items():
            target = retry_wt / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        try:
            scope_rejected = False
            try:
                p.write(
                    "lease.release",
                    releases=[{"attempt_id": retry_entry["attempt_id"], "outcome": "SUCCEEDED"}],
                )
            except DeliveryError:
                scope_rejected = True
            if not scope_rejected:
                assert p.get(failed_tid)["state"] != "OUTPUT_READY", (
                    "Out-of-scope edit must fail-closed and never transition task to OUTPUT_READY"
                )
                assert p.read("subagent.status", attempt_id=retry_entry["attempt_id"])["state"] != "SUCCEEDED"
        finally:
            out_of_scope.unlink(missing_ok=True)

        # Clean up and complete strictly inside owned_paths.
        if p.get(failed_tid)["state"] == "BLOCKED":
            p.write(
                "task.retry",
                task_id=failed_tid,
                expected_revision=p.get(failed_tid)["revision"],
                reason="Re-run cleanly within owned_paths.",
            )
            re_retry = p.write(
                "wave.acquire",
                config_groups=["local"],
                task_ids=[failed_tid],
                caller_harness="codex",
                execution_mode="auto",
                lease_ttl_seconds=600,
            )
            retry_entry = re_retry["granted"][0]
            retry_wt = Path(retry_entry["worktree"])
            for rel_path, content in files_for_task[failed_tid].items():
                target = retry_wt / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
        p.write(
            "lease.release",
            releases=[{"attempt_id": retry_entry["attempt_id"], "outcome": "SUCCEEDED"}],
        )
        assert p.get(failed_tid)["state"] == "OUTPUT_READY", p.get(failed_tid)

        # 5) `wave.collect_and_verify` runs combined `verification.local` -> PASSED + brief!
        cv_contract = harness.query("command.contract", "authority", command="wave.collect_and_verify")
        cv_kwargs = {}
        if "test_runner" in cv_contract["optional_fields"]:
            cv_kwargs["test_runner"] = "node_test"
        collected = p.write("wave.collect_and_verify", **cv_kwargs)
        assert isinstance(collected.get("verification"), dict), collected
        assert collected["verification"]["status"] == "PASSED", collected["verification"]
        assert isinstance(collected.get("brief"), dict), collected
    finally:
        harness.controller.close()


def test_r57_cross_family_cli_sandbox_routing_shared_pool_and_lease_renew_expiration(tmp_path):
    harness, p = _setup_four_ready_local_tasks(
        tmp_path, scope="m16-lease-cross", max_concurrent=2, harness_name="codex"
    )
    try:
        # Invalid `lease_ttl_seconds` bounds rejected with `INPUT_INVALID`.
        for bad_ttl in (5, 7201):
            with pytest.raises(DeliveryError) as ttl_err:
                p.write(
                    "wave.acquire",
                    config_groups=["local"],
                    caller_harness="codex",
                    execution_mode="auto",
                    lease_ttl_seconds=bad_ttl,
                )
            assert ttl_err.value.code == "INPUT_INVALID", (bad_ttl, ttl_err.value.as_dict())

        # 1) Cross-family routing: `caller_harness="agy"` vs pool `harness="codex"` -> `cli_sandbox`.
        cross = p.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="agy",
            execution_mode="auto",
            max_grants=1,
            lease_ttl_seconds=300,
        )
        assert len(cross["granted"]) == 1, cross
        assert cross["granted"][0]["execution_mode"] == "cli_sandbox", cross["granted"][0]

        # 2) Same-family acquire shares the EXACT same `maxConcurrent=2` pool -> only 1 slot left!
        same = p.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=300,
        )
        assert len(same["granted"]) == 1, same
        assert same["granted"][0]["execution_mode"] == "native_lease", same["granted"][0]
        assert len(same["deferred"]) == 2, same
        assert same["quota"]["remaining_slots"] == 0, same["quota"]

        # 3) `lease.renew` extends `lease_expires_at`.
        native_lease = same["granted"][0]
        old_exp = native_lease.get("lease_expires_at")
        assert old_exp is not None, native_lease
        renewed = _call_lease_renew(harness, p, native_lease, ttl_seconds=1800)
        new_exp = renewed.get("lease_expires_at")
        assert new_exp is not None and new_exp > old_exp, (old_exp, new_exp, renewed)

        # 4) Expiring the active native lease in store -> next `wave.acquire` automatically reclaims
        #    the expired slot so the semaphore never deadlocks!
        touched = _expire_lease_in_store(
            harness.controller.store,
            p.scope,
            attempt_id=native_lease["attempt_id"],
            lease_id=native_lease["lease_id"],
        )
        assert touched >= 1, "Expected lease_expires_at persisted in store"

        reclaimed = p.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="cli_sandbox",
            max_grants=1,
            lease_ttl_seconds=300,
        )
        assert len(reclaimed["granted"]) == 1, reclaimed
        # Explicit `execution_mode="cli_sandbox"` also routes to `cli_sandbox` even for same-family caller.
        assert reclaimed["granted"][0]["execution_mode"] == "cli_sandbox", reclaimed["granted"][0]
    finally:
        harness.controller.close()


def test_r57_wakeup_adapters_validation_and_daemon_async_wave_start_status_e2e(tmp_path, monkeypatch):
    wakeup = importlib.import_module("adapters.wakeup_harnesses")
    for symbol in (
        "WakeupAdapter",
        "register_wakeup_adapter",
        "get_wakeup_adapter",
        "list_wakeup_adapters",
        "dispatch_wakeup",
    ):
        assert hasattr(wakeup, symbol), f"adapters.wakeup_harnesses missing {symbol!r}"

    builtins = set(wakeup.list_wakeup_adapters())
    assert {"codex", "agy", "file_signal"} <= builtins, builtins
    for builtin_name in ("codex", "agy", "file_signal"):
        assert wakeup.get_wakeup_adapter(builtin_name) is not None, builtin_name

    orig_path = os.environ.get("PATH", "")

    # 1) Mock `codex` and `agy` CLI binaries in PATH to verify exact argv, stdin delivery, and validation.
    mock_cli_dir = tmp_path / "wakeup-bin"
    codex_log = tmp_path / "codex-wakeup.jsonl"
    agy_log = tmp_path / "agy-wakeup.jsonl"
    _make_executable(
        mock_cli_dir / "codex",
        f"""
import json, sys
from pathlib import Path
stdin_data = sys.stdin.read()
with Path({str(codex_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv, 'stdin': stdin_data}}) + '\\n')
print(json.dumps({{'type': 'turn.completed'}}))
""",
    )
    _make_executable(
        mock_cli_dir / "agy",
        f"""
import json, sys
from pathlib import Path
with Path({str(agy_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv}}) + '\\n')
print(json.dumps({{'ok': True}}))
""",
    )
    monkeypatch.setenv("PATH", f"{mock_cli_dir}{os.pathsep}{orig_path}")

    sample_event = {
        "wave_job_id": "wj-unit-1",
        "scope_id": "demo-wave",
        "status": "COMPLETED",
        "message": "Wave wj-unit-1 completed with PASSED verification.",
    }

    # Valid `codex` wakeup: `codex exec resume ... <session_id> -` with stdin delivery.
    valid_session = "0195a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
    _invoke_dispatch_wakeup(
        wakeup,
        {"harness": "codex", "session_id": valid_session},
        message=sample_event["message"],
        payload=sample_event,
    )
    codex_calls = _read_jsonl(codex_log)
    assert len(codex_calls) == 1, codex_calls
    argv0 = codex_calls[0]["argv"]
    assert Path(argv0[0]).name == "codex" and argv0[1:3] == ["exec", "resume"], argv0
    assert valid_session in argv0 and argv0[-1] == "-", argv0
    assert sample_event["message"] in codex_calls[0]["stdin"], codex_calls[0]

    # Safe loopback `ws://127.0.0.1:...` and `unix://...` remotes are accepted.
    _invoke_dispatch_wakeup(
        wakeup,
        {"harness": "codex", "session_id": valid_session, "remote": "ws://127.0.0.1:8765"},
        message=sample_event["message"],
        payload=sample_event,
    )
    with TemporaryDirectory(prefix="cc-wk-") as sock_dir:
        sock_path = Path(sock_dir) / "codex.sock"
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            srv.bind(str(sock_path))
            _invoke_dispatch_wakeup(
                wakeup,
                {"harness": "codex", "session_id": valid_session, "remote": f"unix://{sock_path}"},
                message=sample_event["message"],
                payload=sample_event,
            )
        finally:
            srv.close()
    codex_calls = _read_jsonl(codex_log)
    assert len(codex_calls) == 3, codex_calls
    assert "--remote" in codex_calls[1]["argv"] and "ws://127.0.0.1:8765" in codex_calls[1]["argv"]
    assert "--remote" in codex_calls[2]["argv"] and any(a.startswith("unix://") for a in codex_calls[2]["argv"])

    # Rejects external non-loopback `http://`/`ws://` remotes and shell metacharacters / invalid `session_id`.
    for bad_codex_cb in (
        {"harness": "codex", "session_id": valid_session, "remote": "ws://evil.example.com:8765"},
        {"harness": "codex", "session_id": valid_session, "remote": "http://10.0.0.5:8080"},
        {"harness": "codex", "session_id": valid_session, "remote": "https://remote.invalid/api"},
        {"harness": "codex", "session_id": "bad;rm -rf /"},
        {"harness": "codex", "session_id": "$(id)"},
        {"harness": "codex", "session_id": ""},
    ):
        with pytest.raises(DeliveryError) as bad_err:
            _invoke_dispatch_wakeup(
                wakeup, bad_codex_cb, message=sample_event["message"], payload=sample_event
            )
        assert bad_err.value.code == "INPUT_INVALID", (bad_codex_cb, bad_err.value.as_dict())
    assert len(_read_jsonl(codex_log)) == 3, "Rejected codex callbacks must not spawn subprocesses"

    # Valid `agy` wakeup: `agy --resume <conversation_id> --output-format json -p <message>`, zero CSRF leak.
    csrf_secret = "secret-agy-csrf-token-never-persist-999"
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", csrf_secret)
    conv_id = "51e4c859-03f7-4fd4-9afe-97fad58aca59"
    agy_receipt = _invoke_dispatch_wakeup(
        wakeup,
        {"harness": "agy", "conversation_id": conv_id},
        message=sample_event["message"],
        payload=sample_event,
    )
    agy_calls = _read_jsonl(agy_log)
    assert len(agy_calls) == 1, agy_calls
    agy_argv = agy_calls[0]["argv"]
    assert Path(agy_argv[0]).name == "agy", agy_argv
    assert agy_argv[1:6] == ["--resume", conv_id, "--output-format", "json", "-p"], agy_argv
    assert len(agy_argv) == 7 and sample_event["message"] in agy_argv[6], agy_argv
    assert csrf_secret not in json.dumps(agy_receipt, ensure_ascii=False, default=str)

    for bad_conv in ("bad; id", "../escape", "$(whoami)", ""):
        with pytest.raises(DeliveryError) as bad_agy:
            _invoke_dispatch_wakeup(
                wakeup,
                {"harness": "agy", "conversation_id": bad_conv},
                message=sample_event["message"],
                payload=sample_event,
            )
        assert bad_agy.value.code == "INPUT_INVALID", (bad_conv, bad_agy.value.as_dict())

    # 2) End-to-end real Daemon async `wave.start` + `file_signal` wakeup + `wave.status`.
    mock_worker_bin = tmp_path / "worker-bin"
    worker_log = tmp_path / "worker-codex.jsonl"
    started_dir = tmp_path / "started"
    gates_dir = tmp_path / "gates"
    gates_dir.mkdir()
    _make_wave_mock_codex(
        mock_worker_bin / "codex",
        worker_log,
        started_dir=started_dir,
        gates_dir=gates_dir,
        files_by_task={
            "t-test": {"tests/app.test.mjs": NODE_TWO_WAY_TEST},
            "dev-core": {"src/core/calc.mjs": NODE_CORE_GOOD},
            "dev-server": {"src/server/router.mjs": NODE_SERVER_GOOD},
        },
        gated_tasks={"dev-core", "dev-server"},
    )
    monkeypatch.setenv("PATH", f"{mock_worker_bin}{os.pathsep}{orig_path}")

    resources = tmp_path / "async-resources.json"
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

    sig_file = tmp_path / "wave-wakeup-signal.json"
    with TemporaryDirectory(prefix="cc-m16-async-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo-async"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            base = commit_files(
                repo,
                {
                    "package.json": json.dumps({"name": "coco-m16-async", "version": "1.0.0", "type": "module"}) + "\n",
                    "src/core/calc.mjs": NODE_CORE_STUB,
                    "src/server/router.mjs": NODE_SERVER_STUB,
                },
            )
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-codex",
                observation={"signal": "HOST_EXPOSED", "source": "m16-async", "harness": "codex_exec"},
            )
            daemon.cli(
                "project.register",
                scope_id="wave-async",
                request_id="reg-1",
                expected_absent=True,
                repository_id="local-wave-async",
                name="M16 Async Wave E2E",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="wave-async",
                request_id="base-1",
                expected_revision=0,
                baseline={"requirements": ["Async wave completion and wakeup"]},
                raw_message="Approve async wave baseline.",
                actor_id="owner",
            )
            baseline_ref = daemon.cli("project.status", scope_id="wave-async")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="wave-async",
                request_id="plan-1",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=[
                    task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                    task("dev-server", owned_paths=["src/server"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="wave-async", request_id="start-1", expected_revision=0)

            # Produce independent Test Oracle first so both Develop tasks are READY.
            disp_test = daemon.cli(
                "task.dispatch",
                scope_id="wave-async",
                request_id="disp-test",
                task_id="t-test",
                expected_revision=1,
                config_groups=["local"],
                workspace_prepare={"branch": "coco/t-test", "base_commit": base},
            )["result"]
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                st = daemon.cli("subagent.status", scope_id="wave-async", attempt_id=disp_test["attempt_id"])
                if st["state"] == "SUCCEEDED" and st.get("terminal_confirmed") is True:
                    break
                time.sleep(0.05)
            t_test_rec = daemon.cli("task.get", scope_id="wave-async", task_id="t-test")
            manifest = json.loads(
                daemon.cli("object.get", scope_id="wave-async", object_ref=t_test_rec["output_manifest_ref"])["content"]
            )
            review_ref = daemon.cli(
                "object.put", scope_id="wave-async", request_id="rev-1", content="Leader reviewed oracle."
            )["result"]["object_ref"]
            daemon.cli(
                "oracle.register",
                scope_id="wave-async",
                request_id="reg-oracle",
                task_id="t-test",
                expected_revision=t_test_rec["task_revision"],
                author_attempt_id=t_test_rec["current_attempt_id"],
                content_ref=manifest["outputs"][0]["ref"],
                review_ref=review_ref,
                oracle_id="oracle-v1",
                target_task_ids=["dev-core", "dev-server"],
            )

            # `wave.start` returns IMMEDIATELY while gated workers are still running.
            start_payload = {
                "scope_id": "wave-async",
                "request_id": "wave-start-1",
                "config_groups": ["local"],
                "auto_verify": True,
                "callback": {"harness": "file_signal", "signal_path": str(sig_file)},
            }
            t0 = time.monotonic()
            started = asyncio.run(ipc_request("wave.start", deepcopy(start_payload), home=daemon.home))
            elapsed = time.monotonic() - t0
            assert elapsed < 5.0, f"wave.start blocked instead of returning immediately ({elapsed:.2f}s)"
            assert started.get("accepted") is True and isinstance(started.get("result"), dict), started
            start_res = started["result"]
            wave_job_id = start_res["wave_job_id"]
            assert isinstance(wave_job_id, str) and wave_job_id.strip(), start_res
            assert start_res["status"] in {"RUNNING", "COMPLETED"}, start_res

            started_core = started_dir / "started-dev-core.flag"
            started_server = started_dir / "started-dev-server.flag"
            gate_core = gates_dir / "gate-dev-core.flag"
            gate_server = gates_dir / "gate-dev-server.flag"
            try:
                wait_launch = time.monotonic() + 12.0
                while time.monotonic() < wait_launch and not (started_core.exists() and started_server.exists()):
                    time.sleep(0.05)
                assert started_core.exists() and started_server.exists(), "Workers did not start asynchronously"
                assert not sig_file.exists(), "Wakeup signal fired prematurely before wave completion"

                gate_core.write_text("go\n", encoding="utf-8")
                gate_server.write_text("go\n", encoding="utf-8")

                done_deadline = time.monotonic() + 25.0
                final_status = None
                while time.monotonic() < done_deadline:
                    st = daemon.cli("wave.status", scope_id="wave-async", wave_job_id=wave_job_id)
                    if st.get("status") == "COMPLETED" and sig_file.exists():
                        final_status = st
                        break
                    time.sleep(0.1)
                assert final_status is not None, daemon.cli(
                    "wave.status", scope_id="wave-async", wave_job_id=wave_job_id
                )
                assert final_status["status"] == "COMPLETED", final_status
                assert final_status.get("verification_status") == "PASSED", final_status
                receipt = final_status.get("wakeup_receipt")
                assert isinstance(receipt, dict) and receipt.get("delivered") is True, final_status

                # Structured wakeup JSON written ONCE (idempotent across status queries and replay).
                sig_raw = sig_file.read_text(encoding="utf-8")
                sig_json = json.loads(sig_raw)
                assert isinstance(sig_json, dict) and sig_json.get("wave_job_id") == wave_job_id, sig_json
                sig_mtime_ns = sig_file.stat().st_mtime_ns

                time.sleep(0.3)
                replay = asyncio.run(ipc_request("wave.start", deepcopy(start_payload), home=daemon.home))
                assert replay["result"]["wave_job_id"] == wave_job_id, replay
                daemon.cli("wave.status", scope_id="wave-async", wave_job_id=wave_job_id)
                assert sig_file.stat().st_mtime_ns == sig_mtime_ns, "Wakeup signal file was rewritten (duplicate fire)"
                assert sig_file.read_text(encoding="utf-8") == sig_raw
            finally:
                gate_core.write_text("cleanup\n", encoding="utf-8")
                gate_server.write_text("cleanup\n", encoding="utf-8")
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R58: Five real state-machine & contract frictions eliminated
# =============================================================================


def test_r58_t44_t48_auditable_oracle_amendment_and_analysis_task_retry(tmp_path):
    # 1) `oracle.apply_decomposition` amendment requires `amendment_reason` and preserves provenance.
    ctrl1 = tmp_path / "ctrl-t44-amend"
    ctrl1.mkdir()
    harness1 = ControllerFixture(ctrl1)
    try:
        p = _MultiNodeDelivery(
            harness1,
            tmp_path / "repo-t44-amend",
            scope="m16-t44-amend",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            ],
            max_concurrent=4,
            tiered_pool=True,
        )
        orig_wp = _sample_workpacks_payload()
        orig_ref, _ = p.produce_object("t-oracle", _render_workpacks_markdown(orig_wp))
        author = p.get("t-oracle")
        review_ref = p.object("Leader reviewed oracle before amendment.")

        amended_wp = deepcopy(orig_wp)
        amended_wp["acceptance_checks"].append("Leaderboard renders sorted descending by score")
        amended_wp["tasks"][1]["goal"] = "Implement core calculation and deterministic descending ranking in src/core"

        # Modified `workpacks` WITHOUT `amendment_reason` MUST still raise `INPUT_INVALID`.
        with pytest.raises(DeliveryError) as no_reason_err:
            p.write(
                "oracle.apply_decomposition",
                task_id="t-oracle",
                expected_revision=author["task_revision"],
                author_attempt_id=author["current_attempt_id"],
                oracle_id="oracle-v1",
                content_ref=orig_ref,
                review_ref=review_ref,
                actor_id="owner",
                raw_message="Try silent amendment without reason.",
                workpacks=amended_wp,
            )
        assert no_reason_err.value.code == "INPUT_INVALID", no_reason_err.value.as_dict()
        assert p.get("t-oracle")["state"] == "OUTPUT_READY"
        assert len(p.read("project.status")["tasks"]) == 1

        # Modified `workpacks` WITH non-empty `amendment_reason` succeeds and records immutable provenance.
        reason_text = "Add explicit descending sort acceptance check missing from initial draft."
        frozen = p.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            oracle_id="oracle-v1",
            content_ref=orig_ref,
            review_ref=review_ref,
            actor_id="owner",
            raw_message="Approve audited amended workpacks.",
            workpacks=amended_wp,
            amendment_reason=reason_text,
        )
        assert frozen["state"] == "frozen", frozen
        assert frozen.get("author_content_ref") == orig_ref, frozen
        assert isinstance(frozen.get("amended_workpacks_ref"), str) and frozen["amended_workpacks_ref"].strip(), frozen
        assert frozen.get("amendment_reason") == reason_text, frozen
        assert isinstance(frozen.get("amended_by"), str) and frozen["amended_by"].strip(), frozen
        # Amended object is persisted and retrievable via `object.get`.
        amended_obj = p.read("object.get", object_ref=frozen["amended_workpacks_ref"])["content"]
        assert "descending ranking" in amended_obj, amended_obj
        assert "descending ranking" in p.get("t-dev-core")["goal"]

        events = p.read("events.read", cursor=0, limit=200)
        assert any(ev.get("kind") == "oracle.amended" for ev in events), events
    finally:
        harness1.controller.close()

    # 2) `task.retry` on pre-freeze `OUTPUT_READY` `analysis` (`t-oracle`) transitions back to `READY`.
    ctrl2 = tmp_path / "ctrl-t44-retry"
    ctrl2.mkdir()
    harness2 = ControllerFixture(ctrl2)
    try:
        p2 = _MultiNodeDelivery(
            harness2,
            tmp_path / "repo-t44-retry",
            scope="m16-t44-retry",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            ],
        )
        p2.produce_object("t-oracle", "# Initial draft missing requirement_coverage\n")
        rec = p2.get("t-oracle")
        assert rec["state"] == "OUTPUT_READY"

        retried = p2.write(
            "task.retry",
            task_id="t-oracle",
            expected_revision=rec["revision"],
            reason="Re-run architect analysis to add missing requirement coverage.",
        )
        assert retried["state"] == "READY", retried
        assert "requirement coverage" in retried.get("retry_reason", "")
    finally:
        harness2.controller.close()


def test_r58_t114_independent_test_failed_fixture_direct_inplace_retry(tmp_path):
    ctrl_dir = tmp_path / "ctrl-t114"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-t114",
            scope="m16-t114",
            tasks=[
                task("independent_test", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_git("independent_test", {"tests/app.test.mjs": NODE_BROKEN_CORE_TEST})
        p.register_oracle("independent_test", oracle_id="oracle-v1", target_task_ids=["dev-core"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})

        failed = p.write(
            "verification.local",
            test_task_id="independent_test",
            develop_task_id="dev-core",
            test_runner="node_test",
            wall_seconds=30,
        )
        assert failed["status"] == "FAILED", failed
        test_before = p.get("independent_test")
        assert test_before["state"] == "OUTPUT_READY"
        orig_worktree = test_before["workspace"]
        orig_base = test_before["worktree_base_commit"]

        # Direct in-place retry of `independent_test` succeeds with ZERO `STATE_CONFLICT`.
        retried = p.write(
            "task.retry",
            task_id="independent_test",
            expected_revision=test_before["revision"],
            reason="Fix broken expected value in independent_test fixture.",
        )
        assert retried["state"] == "READY", retried
        assert retried["workspace"] == orig_worktree, retried
        assert retried["worktree_base_commit"] == orig_base, retried
        assert retried.get("retry_local_verification_id") == failed["verification_id"], retried

        # Re-dispatch in preserved worktree, fix test fixture, and pass verification!
        retry_att = p.dispatch("independent_test")
        _complete_dispatched_git(p, "independent_test", retry_att, {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        passed = p.write(
            "verification.local",
            test_task_id="independent_test",
            develop_task_id="dev-core",
            test_runner="node_test",
            wall_seconds=30,
        )
        assert passed["status"] == "PASSED", passed
    finally:
        harness.controller.close()


def test_r58_t127_unified_reopen_completed_local_and_needs_polish_auto_reopen(tmp_path, monkeypatch):
    ctrl_dir = tmp_path / "ctrl-t127"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-t127",
            scope="m16-t127",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        author = p.get("t-test")
        p.write(
            "oracle.register",
            task_id="t-test",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=p.outputs("t-test")[0]["ref"],
            review_ref=p.object("Leader reviewed T#127 oracle."),
            oracle_id="oracle-v1",
            target_task_ids=["dev-core", "dev-ui"],
            design_brief=_sample_design_brief(include_tokens=True),
        )
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/index.html": CLEAN_WORKBENCH_HTML})

        # 1) `OUTPUT_READY` after failed `ui_probe` + explicit `reopen_completed_local=True` -> succeeds!
        _install_mock_ui_probe(monkeypatch, audit_passed=False, audit_issues=["[1440x900] H5_RENDER_LEAK"])
        v_fail = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe={"html": "public/index.html", "viewports": ["1440x900", "390x844"], "audit": True},
            wall_seconds=30,
        )
        assert v_fail["status"] == "FAILED", v_fail
        ui_failed_rec = p.get("dev-ui")
        assert ui_failed_rec["state"] == "OUTPUT_READY"

        retried_fail = p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=ui_failed_rec["revision"],
            reason="Fix failed ui_probe audit cleanly.",
            reopen_completed_local=True,
        )
        assert retried_fail["state"] == "READY", retried_fail

        # 2) Fix `dev-ui` -> `PASSED` (`DONE/local`) -> record `NEEDS_POLISH` ->
        #    `task.retry` OMITTING `reopen_completed_local` auto-reopens cleanly!
        fix_att = p.dispatch("dev-ui")
        _complete_dispatched_git(
            p,
            "dev-ui",
            fix_att,
            {"public/index.html": CLEAN_WORKBENCH_HTML.replace("Balanced Workbench", "Balanced Workbench v2")},
        )
        _install_mock_ui_probe(monkeypatch, audit_passed=True)
        v_pass = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe={"html": "public/index.html", "viewports": ["1440x900", "390x844"], "audit": True},
            wall_seconds=30,
        )
        assert v_pass["status"] == "PASSED", v_pass
        ui_done = p.get("dev-ui")
        assert ui_done["state"] == "DONE" and ui_done.get("completion_tier") == "local", ui_done

        p.write(
            "review.record_visual",
            verification_id=v_pass["verification_id"],
            verdict="NEEDS_POLISH",
            summary="Surface hierarchy needs one visual refinement.",
            findings=["Strengthen primary button contrast and vertical rhythm."],
        )

        # Omit `reopen_completed_local` completely -> auto-reopens `DONE/local` task smoothly!
        auto_reopened = p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=ui_done["revision"],
            reason="Apply NEEDS_POLISH feedback.",
        )
        assert auto_reopened["state"] == "READY", auto_reopened
        assert auto_reopened.get("reopen_completed_local") is True, auto_reopened
    finally:
        harness.controller.close()


def test_r58_t38_subagent_status_default_attempt_and_t149_materialize_local_default_dir(tmp_path):
    ctrl_dir = tmp_path / "ctrl-t38-t149"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        # T#38 contract: `attempt_id` optional, `task_id` optional on `subagent.status`.
        sub_contract = harness.query("command.contract", "authority", command="subagent.status")
        assert "attempt_id" not in sub_contract["required_fields"], sub_contract
        assert {"attempt_id", "task_id"} <= set(sub_contract["optional_fields"]), sub_contract

        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-t38-t149",
            scope="m16-t38-t149",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )

        # Task with no attempt yet -> `NOT_FOUND`.
        with pytest.raises(DeliveryError) as no_att_err:
            p.read("subagent.status", task_id="dev-core")
        assert no_att_err.value.code == "NOT_FOUND", no_att_err.value.as_dict()

        # Dispatch `t-test` -> `subagent.status` with ONLY `scope_id` + `task_id` resolves current attempt!
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        expected_aid = p.get("t-test")["current_attempt_id"]
        by_task_status = p.read("subagent.status", task_id="t-test")
        by_attempt_status = p.read("subagent.status", attempt_id=expected_aid)
        assert by_task_status["attempt_id"] == expected_aid, by_task_status
        assert by_task_status == by_attempt_status

        # Complete `dev-core` + `verification.local` -> test T#149 `verification.materialize_local`.
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        ver = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_id="dev-core",
            test_runner="node_test",
            wall_seconds=30,
        )
        assert ver["status"] == "PASSED", ver

        # Omitting `output_dir` materializes cleanly into `<COCO_HOME>/deliveries/<...>`.
        mat = p.read("verification.materialize_local")
        out_dir = Path(mat["output_dir"]).resolve()
        deliveries_root = (harness.state_dir / "deliveries").resolve()
        assert out_dir.is_dir() and out_dir.is_relative_to(deliveries_root) and out_dir != deliveries_root, (
            out_dir,
            deliveries_root,
        )
        assert (out_dir / "src" / "core" / "calc.mjs").read_text(encoding="utf-8") == NODE_CORE_GOOD
        assert (out_dir / "tests" / "app.test.mjs").read_text(encoding="utf-8") == NODE_CORE_ONLY_TEST

        # Illegal `COCO_HOME` subdirectory returns `WORKSPACE_CONFLICT` with `recoverable_action` hinting `deliveries/`.
        bad_dir = str((harness.state_dir / "not-deliveries" / "out").resolve())
        with pytest.raises(DeliveryError) as bad_mat_err:
            p.read("verification.materialize_local", output_dir=bad_dir)
        assert bad_mat_err.value.code == "WORKSPACE_CONFLICT", bad_mat_err.value.as_dict()
        rec_action = str(bad_mat_err.value.details.get("recoverable_action") or "")
        assert "deliveries" in rec_action, bad_mat_err.value.as_dict()
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R59: Managed real-browser `coco-ui-mock-preview`, file bridge,
#                prompt guidance & skills/README
# =============================================================================


def _assert_valid_sanitized_png_entry(entry: dict) -> None:
    assert {"viewport", "path", "sha256", "bytes"} <= set(entry.keys()), entry
    png_path = Path(entry["path"])
    assert png_path.is_file(), entry
    raw = png_path.read_bytes()
    assert len(raw) == entry["bytes"] and entry["bytes"] > 0, (len(raw), entry)
    assert hashlib.sha256(raw).hexdigest() == entry["sha256"], entry
    chunks = _parse_and_verify_png_chunks(raw)
    chunk_types = {ctype for ctype, _ in chunks}
    assert not (chunk_types & {b"tEXt", b"iTXt", b"zTXt"}), f"Ancillary PNG text chunks not stripped: {chunk_types}"


def test_r59_ui_mock_preview_direct_real_browser_and_file_bridge_e2e(tmp_path):
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = pyproject["project"]["scripts"]
    assert scripts.get("coco-ui-mock-preview") == "controller.ui_mock_preview:main", scripts

    ui_mock_preview = importlib.import_module("controller.ui_mock_preview")
    run_mock_preview = getattr(ui_mock_preview, "run_mock_preview", None)
    PreviewBridge = getattr(ui_mock_preview, "PreviewBridge", None)
    assert callable(run_mock_preview), "controller.ui_mock_preview must expose run_mock_preview"
    assert PreviewBridge is not None, "controller.ui_mock_preview must expose PreviewBridge"

    sig = inspect.signature(run_mock_preview)
    assert {
        "workspace_root",
        "entry",
        "mock_routes",
        "viewports",
        "audit",
        "strict_ergonomics",
        "eval_js",
        "out_dir",
        "timeout_seconds",
    } <= set(sig.parameters), sig

    # Prepare real ESM workspace + declarative mock routes + outside escape targets.
    ws = tmp_path / "preview-ws"
    pub = ws / "public"
    pub.mkdir(parents=True)
    outside_html = tmp_path / "outside-secret.html"
    outside_html.write_text("<!doctype html><html><body><h1>SECRET OUTSIDE</h1></body></html>\n", encoding="utf-8")
    escape_link = pub / "escape.html"
    os.symlink(outside_html, escape_link)

    (pub / "app.mjs").write_text(
        "(async () => {\n"
        "  const list = document.getElementById('mock-items-list');\n"
        "  const resp = await fetch('/api/mock-items');\n"
        "  if (!resp.ok) { throw new Error('mock fetch failed: ' + resp.status); }\n"
        "  const data = await resp.json();\n"
        "  const items = Array.isArray(data.items) ? data.items : (data.body && Array.isArray(data.body.items) ? data.body.items : []);\n"
        "  list.innerHTML = items.map((item) => `<li>${item.label} (${item.score})</li>`).join('');\n"
        "})();\n",
        encoding="utf-8",
    )
    clean_esm_html = CLEAN_WORKBENCH_HTML.replace(
        "<pre id=\"result-pre\">",
        "<ul id=\"mock-items-list\"></ul>\n      <pre id=\"result-pre\">",
    ).replace(
        "</body>",
        "  <script type=\"module\" src=\"app.mjs\"></script>\n</body>",
    )
    (pub / "index.html").write_text(clean_esm_html, encoding="utf-8")
    (pub / "broken.html").write_text(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Broken Preview</title></head>"
        "<body><main><h1>Broken</h1><script>throw new Error('Mock preview runtime failure');</script></main></body></html>\n",
        encoding="utf-8",
    )

    mock_routes = {
        "GET /api/mock-items": {
            "status": 200,
            "body": {
                "items": [
                    {"id": "m-1", "label": "Alpha Metric", "score": 98},
                    {"id": "m-2", "label": "Beta Metric", "score": 84},
                ]
            },
        }
    }
    eval_items_js = "Array.from(document.querySelectorAll('#mock-items-list li')).map(function(el){return el.textContent.trim();})"

    # 1) Direct mode rejects path traversal and escaping symlinks before browser launch.
    for bad_entry in ("../outside-secret.html", "public/escape.html"):
        with pytest.raises((DeliveryError, ValueError)) as exc_info:
            run_mock_preview(ws, bad_entry, mock_routes=mock_routes, out_dir=tmp_path / "out-bad-path")
        if isinstance(exc_info.value, DeliveryError):
            assert exc_info.value.code == "INPUT_INVALID", (bad_entry, exc_info.value.as_dict())

    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe real-browser mock preview")

    # 2) Direct mode E2E: real ephemeral loopback server + declarative `mock_routes` + real `coco-ui-probe`.
    direct_out = tmp_path / "direct-out"
    direct_res = run_mock_preview(
        ws,
        "public/index.html",
        mock_routes=mock_routes,
        viewports=("1440x900", "390x844"),
        audit=True,
        strict_ergonomics=True,
        eval_js=eval_items_js,
        out_dir=direct_out,
        timeout_seconds=30.0,
    )
    assert isinstance(direct_res, dict) and direct_res.get("passed") is True, direct_res
    assert direct_res.get("audit_issues") == [], direct_res
    assert direct_res.get("console_errors") == [], direct_res
    assert isinstance(direct_res.get("ergonomics_warnings"), list), direct_res
    assert isinstance(direct_res.get("visual_telemetry"), dict), direct_res
    eval_serialized = json.dumps(direct_res.get("eval_result"), ensure_ascii=False)
    assert "Alpha Metric (98)" in eval_serialized and "Beta Metric (84)" in eval_serialized, direct_res

    direct_shots = direct_res.get("screenshots")
    assert isinstance(direct_shots, list) and len(direct_shots) == 2, direct_res
    assert {s["viewport"] for s in direct_shots} == {"1440x900", "390x844"}, direct_shots
    for shot in direct_shots:
        _assert_valid_sanitized_png_entry(shot)

    # 3) Direct mode catches runtime JS errors cleanly (`passed=False`).
    broken_res = run_mock_preview(
        ws,
        "public/broken.html",
        viewports=("1440x900",),
        audit=True,
        strict_ergonomics=True,
        out_dir=tmp_path / "broken-out",
        timeout_seconds=30.0,
    )
    assert isinstance(broken_res, dict) and broken_res.get("passed") is False, broken_res
    assert broken_res.get("console_errors") or broken_res.get("audit_issues"), broken_res

    # 4) Managed Seatbelt-safe File Bridge (`PreviewBridge` + `COCO_PREVIEW_BRIDGE_DIR`) E2E.
    routes_file = ws / "mock-routes.json"
    routes_file.write_text(json.dumps(mock_routes), encoding="utf-8")
    bridge_dir = tmp_path / "preview-bridge"

    cli_env = os.environ.copy()
    existing_pp = cli_env.get("PYTHONPATH", "")
    cli_env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)
    cli_env["PYTHONDONTWRITEBYTECODE"] = "1"
    cli_env["COCO_PREVIEW_BRIDGE_DIR"] = str(bridge_dir)

    with PreviewBridge(ws, bridge_dir, max_requests=12):
        # Clean preview through file bridge returns real sanitized dual-viewport PNGs + rendered mock data.
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "controller.ui_mock_preview",
                "--entry",
                "public/index.html",
                "--mock-routes",
                "mock-routes.json",
                "--viewports",
                "1440x900,390x844",
                "--audit",
                "--strict-ergonomics",
                "--eval-js",
                eval_items_js,
            ],
            cwd=str(ws),
            env=cli_env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        assert proc.returncode == 0, f"Bridge preview failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        bridge_res = json.loads(proc.stdout)
        assert bridge_res.get("passed") is True, bridge_res
        bridge_eval_text = json.dumps(bridge_res.get("eval_result"), ensure_ascii=False)
        assert "Alpha Metric (98)" in bridge_eval_text and "Beta Metric (84)" in bridge_eval_text, bridge_res
        bridge_shots = bridge_res.get("screenshots")
        assert isinstance(bridge_shots, list) and len(bridge_shots) == 2, bridge_res
        assert {s["viewport"] for s in bridge_shots} == {"1440x900", "390x844"}, bridge_shots
        for shot in bridge_shots:
            _assert_valid_sanitized_png_entry(shot)
            assert Path(shot["path"]).resolve().is_relative_to(bridge_dir.resolve()), shot

        # Escaping traversal & symlink requests through file bridge are rejected safely.
        for bad_bridge_entry in ("../outside-secret.html", "public/escape.html"):
            bad_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "controller.ui_mock_preview",
                    "--entry",
                    bad_bridge_entry,
                ],
                cwd=str(ws),
                env=cli_env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            combined_out = (bad_proc.stdout or "") + "\n" + (bad_proc.stderr or "")
            assert "SECRET OUTSIDE" not in combined_out
            if bad_proc.returncode == 0:
                parsed_bad = json.loads(bad_proc.stdout)
                assert parsed_bad.get("passed") is False, (bad_bridge_entry, parsed_bad)
            else:
                assert bad_proc.returncode != 0


def test_r59_prompts_skills_and_readme_m16_alignment_and_zero_overfitting(tmp_path):
    # 1) `adapters.cli_harnesses._build_prompt` injects `design_profile`/`design_guidance`,
    #    `requirement_coverage` guidance for `(test, analysis, quality)`, and real-browser
    #    `coco-ui-mock-preview` + mock-data self-test guidance for `(develop, change, quality)`.
    base_ctx = {
        "schema_version": 1,
        "project_id": "m16-prompt",
        "run_id": "run-1",
        "task_revision": 1,
        "task_brief_digest": "b" * 64,
        "authority_epoch": 1,
        "workspace": str(tmp_path),
        "inputs": {
            "baseline_ref": "a" * 64,
            "baseline_content": "Build an interactive local workbench web app with live HTTP API.",
            "delivery_mode": "quality",
            "design_profile": "tactile_glass",
            "design_guidance": "Custom tactile translucent studio aesthetic",
        },
    }

    oracle_prompt = cli_harnesses._build_prompt(
        {
            **base_ctx,
            "task_id": "t-oracle",
            "attempt_id": "att-oracle",
            "goal": "Produce architecture blueprint and workpacks",
            "role": "test",
            "owned_paths": [],
            "task_brief": {"kind": "analysis", "deliver_to": "local"},
        },
        None,
    )
    assert "Custom tactile translucent studio aesthetic" in oracle_prompt, oracle_prompt
    assert re.search(r"(?i)(liquid\s+glass|tactile_glass|tactile)", oracle_prompt), oracle_prompt
    assert "requirement_coverage" in oracle_prompt, oracle_prompt

    dev_prompt = cli_harnesses._build_prompt(
        {
            **base_ctx,
            "task_id": "dev-ui",
            "attempt_id": "att-ui",
            "goal": "Implement interactive Web UI",
            "role": "develop",
            "owned_paths": ["public"],
            "task_brief": {"kind": "change", "deliver_to": "local"},
        },
        "# Frozen Oracle\nAPI and UI contracts frozen.",
    )
    assert "coco-ui-mock-preview" in dev_prompt, dev_prompt
    assert re.search(r"(?i)(mock[- ]?(?:data|routes)|browser|浏览器)", dev_prompt), dev_prompt
    assert "Custom tactile translucent studio aesthetic" in dev_prompt, dev_prompt

    # 2) `skills/SKILL.md`, `skills/roles/{leader,test,develop,integrate}.md`, and `README.md`.
    skills_dir = REPO_ROOT / "skills"
    skill_md = (skills_dir / "SKILL.md").read_text(encoding="utf-8")
    leader_md = (skills_dir / "roles" / "leader.md").read_text(encoding="utf-8")
    test_md = (skills_dir / "roles" / "test.md").read_text(encoding="utf-8")
    develop_md = (skills_dir / "roles" / "develop.md").read_text(encoding="utf-8")
    integrate_md = (skills_dir / "roles" / "integrate.md").read_text(encoding="utf-8")
    common_md = (skills_dir / "common.md").read_text(encoding="utf-8")
    readme_md = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    # Core M16 tokens across SKILL.md, leader.md, and README.md.
    for name, content in (
        ("skills/SKILL.md", skill_md),
        ("skills/roles/leader.md", leader_md),
        ("README.md", readme_md),
    ):
        for token in (
            "wave.acquire",
            "lease.release",
            "wave.start",
            "amendment_reason",
            "design_profile",
            "coco-ui-mock-preview",
        ):
            assert token in content, f"Expected M16 token {token!r} in {name}"

    # Prohibition against dumping oracle overrides/constraints into target repo root `AGENTS.md`.
    for name, content in (("skills/SKILL.md", skill_md), ("skills/roles/leader.md", leader_md)):
        assert "AGENTS.md" in content and re.search(
            r"(?i)(严禁|禁止|不得|never|do\s+not|forbid)[^\n]*AGENTS\.md|AGENTS\.md[^\n]*(严禁|禁止|不得|never|do\s+not|forbid)",
            content,
        ), f"Expected explicit prohibition against dumping oracle overrides into root AGENTS.md in {name}"

    # Role-specific M16 guidance.
    assert "requirement_coverage" in test_md or "design_profile" in test_md, (
        "Expected M16 guidance (`requirement_coverage` / `design_profile`) in skills/roles/test.md"
    )
    assert "coco-ui-mock-preview" in develop_md, "Expected coco-ui-mock-preview guidance in skills/roles/develop.md"

    # Preserve critical prior anchors.
    for token in (
        "wave.advance",
        "delivery_mode",
        "design_brief",
        "verification.screenshots",
        "review.record_visual",
        "candidate.freeze_local",
    ):
        assert token in skill_md, f"Anchor {token!r} missing from skills/SKILL.md"
        assert token in leader_md, f"Anchor {token!r} missing from skills/roles/leader.md"

    # Strictly ZERO forbidden demo-specific overfitting terms across ALL skills and README.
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
