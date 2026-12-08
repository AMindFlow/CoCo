"""M15 (Beta 12) cross-family review hardening regression suite.

Covers all P2/P3 defects identified during bidirectional cross-family reviews
of commit `5135ef5d6969e9c61156f8fe41fe76ab4545d58e`:
1. `controller/command_contracts.py` & `mcp_facade.py`:
   - `validate_command_payload` enforces `meta["enum"]` on `review.record_visual`.
   - `delivery_review_record_visual` surfaces `["PASS", "NEEDS_POLISH"]` enum in FastMCP schema.
2. `controller/intent.py`:
   - Multi-oracle `visual_review_required` falls through when `verification["oracle_id"]`
     lacks `design_brief` but another active task's bound frozen oracle defines `design_brief`.
3. `controller/core.py`:
   - `review.record_visual` rejects `verdict="PASS"` on a `FAILED` verification (`STATE_CONFLICT`)
     while allowing `verdict="NEEDS_POLISH"`.
4. `controller/context.py`:
   - `_retry_context` degrades gracefully (`screenshots=[]`, `screenshots_unavailable=True`)
     when a historical screenshot file is missing on disk, and `_fit_retry_context` trims
     verbose `ui_probe_feedback` within tight context budget.
5. `controller/local_verification.py`:
   - `_persist_probe_screenshots` blocks intermediate directory symlinks inside the probe
     output directory and handles malformed non-string `screenshot_path` cleanly.
6. `controller/ui_probe.py`:
   - Mobile `V2_VISUAL_DOM_ORDER` triggers even on 1..2 control forms; does NOT false-fire
     on same-row (`grid-row: 1`) side-by-side items.
   - `V3_COLUMN_IMBALANCE` does NOT false-fire when another sibling card occupies the space
     beneath the shorter column.
   - `V4_CRAMPED_SCROLL_CLIP` catches `overflow-y: hidden` clipped preview `<div>` containers.
   - `V5_REDUNDANT_CHOICE_AFFORDANCE` skips custom `appearance: none` inputs inside bordered labels.
"""

import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

import pytest

from controller import context as ctx_mod
from controller import intent, local_verification, ui_probe
from controller.command_contracts import validate_command_payload
from controller.errors import DeliveryError
import mcp_facade
from test_controller_contract import ControllerFixture, task
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    _MultiNodeDelivery,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import NODE_CORE_ONLY_TEST
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    CLEAN_WORKBENCH_HTML,
    _make_png_with_ancillary_text,
    _sample_design_brief,
)


# ---------------------------------------------------------------------------
# 1. command_contracts.py enum enforcement & MCP schema enum
# ---------------------------------------------------------------------------


def test_command_contract_enforces_enum_and_mcp_exposes_verdict_enum():
    with pytest.raises(DeliveryError) as exc_info:
        validate_command_payload(
            "review.record_visual",
            {
                "scope_id": "demo",
                "request_id": "req-1",
                "verification_id": "v" * 64,
                "verdict": "MAYBE",
                "summary": "Invalid verdict enum",
            },
        )
    assert exc_info.value.code == "INPUT_INVALID"
    assert exc_info.value.details.get("field_path") == "/verdict"

    tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
    verdict_schema = tools["delivery_review_record_visual"].inputSchema["properties"]["verdict"]
    assert verdict_schema.get("enum") == ["PASS", "NEEDS_POLISH"], verdict_schema


# ---------------------------------------------------------------------------
# 2. intent.py multi-oracle visual_review_required fallthrough
# ---------------------------------------------------------------------------


def test_visual_review_required_checks_bound_oracles_when_verification_oracle_lacks_design_brief():
    ver = {
        "oracle_id": "oracle-core",
        "ui_probe_result": {
            "artifacts": {"screenshots": [{"viewport": "1440x900", "rel_path": "artifacts/ui-probe/" + "a" * 64 + ".png", "sha256": "a" * 64, "bytes": 100}]}
        },
    }
    project = {"effective_specs_digest": "sha256:specs"}
    active_tasks = [
        {"task_id": "dev-core", "oracle_ref": "oracle-core"},
        {"task_id": "dev-ui", "oracle_ref": "oracle-ui"},
    ]
    oracles = [
        {"oracle_id": "oracle-core", "state": "frozen", "effective_specs_digest": "sha256:specs"},
        {
            "oracle_id": "oracle-ui",
            "state": "frozen",
            "effective_specs_digest": "sha256:specs",
            "design_brief": _sample_design_brief(),
        },
    ]
    assert intent.visual_review_required(ver, project, active_tasks, oracles) is True


# ---------------------------------------------------------------------------
# 3 & 4. core.py review PASS on FAILED rejected + context.py missing screenshot & budget trim
# ---------------------------------------------------------------------------


def test_visual_pass_rejected_on_failed_verification_and_retry_survives_missing_screenshot(tmp_path, monkeypatch):
    raw_png = _make_png_with_ancillary_text("clean")

    def fake_fail_probe(argv: list[str]) -> tuple[int, dict]:
        out_arg = argv[argv.index("--out") + 1]
        vp_out = ui_probe._resolve_viewport_out_path(Path(out_arg), 1440, 900, multi=True)
        assert vp_out is not None
        vp_out.parent.mkdir(parents=True, exist_ok=True)
        vp_out.write_bytes(raw_png)
        return 0, {
            "ok": True,
            "engine": "mock-webkit",
            "target": "public/index.html",
            "viewports": [{
                "ok": True,
                "viewport": {"width": 1440, "height": 900},
                "screenshot_path": str(vp_out.resolve()),
                "console_errors": [],
                "page_errors": [],
                "dom_metrics": {"horizontal_overflow": False, "root_text_len": 40, "scroll_width": 1440, "client_width": 1440, "interactive_count": 3},
                "audit": {
                    "zero_size_interactive_count": 0,
                    "body_contrast_ok": True,
                    "ergonomics": {"applicable": True, "signals": [], "visual_telemetry": {}},
                    "ergonomics_warnings": [f"warn-{i}: " + "x" * 200 for i in range(12)],
                },
                "audit_passed": False,
                "audit_issues": [f"[1440x900] H5_RENDER_LEAK #{i}: " + "y" * 200 for i in range(12)],
            }],
            "audit_passed": False,
            "audit_issues": [f"[1440x900] H5_RENDER_LEAK #{i}: " + "y" * 200 for i in range(12)],
            "ergonomics_warnings": [f"warn-{i}: " + "x" * 200 for i in range(12)],
        }

    monkeypatch.setattr(ui_probe, "run_probe", fake_fail_probe)

    ctrl = tmp_path / "ctrl"
    ctrl.mkdir()
    harness = ControllerFixture(ctrl)
    try:
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo",
            scope="m15-hard-core",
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

        v_fail = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe={"html": "public/index.html", "viewports": ["1440x900"], "audit": True},
            wall_seconds=30,
        )
        assert v_fail["status"] == "FAILED"

        # Recording PASS on a FAILED verification must fail with STATE_CONFLICT.
        with pytest.raises(DeliveryError) as pass_err:
            p.write(
                "review.record_visual",
                verification_id=v_fail["verification_id"],
                verdict="PASS",
                summary="Should not approve failed verification",
            )
        assert pass_err.value.code == "STATE_CONFLICT"

        # Recording NEEDS_POLISH on a FAILED verification is allowed.
        vr = p.write(
            "review.record_visual",
            verification_id=v_fail["verification_id"],
            verdict="NEEDS_POLISH",
            summary="Fix leak on failed run",
            findings=[f"finding-{i}: " + "z" * 200 for i in range(10)],
        )
        assert vr["verdict"] == "NEEDS_POLISH"

        # Delete the persisted screenshot on disk and verify retry dispatch STILL succeeds gracefully!
        shots_resp = p.read("verification.screenshots", verification_id=v_fail["verification_id"])
        os.unlink(shots_resp["screenshots"][0]["path"])

        dev_ui_rec = p.get("dev-ui")
        p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=dev_ui_rec["revision"],
            reason="Fix render leak after screenshot pruning",
        )
        att = p.dispatch("dev-ui")
        ctx = p.read("task.context", task_id="dev-ui", attempt_id=att["attempt_id"])
        fb = ctx["retry_context"]["ui_probe_feedback"]
        assert fb["screenshots"] == []
        assert fb["screenshots_unavailable"] is True
        assert len(fb["audit_issues"]) <= 16

        # Also verify `_fit_retry_context` trims verbose `ui_probe_feedback` within tight budget.
        tight_ctx = {
            "retry_context": {
                "retry_reason": "r" * 400,
                "ui_probe_feedback": {
                    "verification_id": "v" * 64,
                    "audit_passed": False,
                    "audit_issues": [f"issue-{i}-" + "a" * 200 for i in range(12)],
                    "ergonomics_warnings": [f"warn-{i}-" + "b" * 200 for i in range(12)],
                    "findings": [f"find-{i}-" + "c" * 200 for i in range(10)],
                    "visual_telemetry": {"cta_fold_overflow_px": 40, "column_bottom_gap_px": 400},
                    "screenshots": [],
                },
            }
        }
        ctx_mod._fit_retry_context(tight_ctx, 900)
        assert len(json.dumps(tight_ctx)) <= 950
        assert len(tight_ctx["retry_context"]["ui_probe_feedback"]["audit_issues"]) == 1
    finally:
        harness.controller.close()


# ---------------------------------------------------------------------------
# 5. local_verification.py intermediate symlink & malformed path rejection
# ---------------------------------------------------------------------------


def test_persist_probe_screenshots_rejects_intermediate_symlink_and_non_string(tmp_path):
    out = tmp_path / "probe-out"
    real_dir = out / "real"
    real_dir.mkdir(parents=True)
    png = _make_png_with_ancillary_text("ok")
    (real_dir / "shot.png").write_bytes(png)
    os.symlink(real_dir, out / "linkdir")

    home = tmp_path / "home"
    home.mkdir()
    os.chmod(home, 0o700)

    res_sym = {
        "ok": True,
        "viewports": [{"viewport": {"width": 1440, "height": 900}, "screenshot_path": str(out / "linkdir" / "shot.png")}],
    }
    shots_sym = local_verification._persist_probe_screenshots(res_sym, out, home, "scope-sym")
    assert shots_sym == []
    assert res_sym["ok"] is False

    res_bad = {
        "ok": True,
        "viewports": [{"viewport": {"width": 1440, "height": 900}, "screenshot_path": 12345}],
    }
    shots_bad = local_verification._persist_probe_screenshots(res_bad, out, home, "scope-bad")
    assert shots_bad == []
    assert res_bad["ok"] is False

    fifo_path = out / "named-pipe.png"
    os.mkfifo(fifo_path)
    res_fifo = {
        "ok": True,
        "viewports": [{"viewport": {"width": 1440, "height": 900}, "screenshot_path": str(fifo_path)}],
    }
    shots_fifo = local_verification._persist_probe_screenshots(res_fifo, out, home, "scope-fifo")
    assert shots_fifo == []
    assert res_fifo["ok"] is False


# ---------------------------------------------------------------------------
# 6. ui_probe.py V2..V5 edge-case precision on live macOS WebKit
# ---------------------------------------------------------------------------


def test_ui_probe_v2_v3_v4_v5_hardening_edge_cases(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    # (a) 1-input mobile form with order:-1 preview hoisting STILL triggers V2_VISUAL_DOM_ORDER.
    small_mobile = tmp_path / "small-mobile.html"
    small_mobile.write_text(
        """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{margin:0;color:#111;background:#fff;font-family:sans-serif;} main{display:flex;flex-direction:column;gap:12px;padding:16px;}
#res{order:-1;border:1px solid #ccc;padding:12px;} #inp{order:1;border:1px solid #ccc;padding:12px;}
input{width:100%;height:40px;} button{height:44px;background:#1d4ed8;color:#fff;border:0;width:100%;}</style></head>
<body><main><section id="inp"><form><label for="q">Query</label><input id="q" value="hello"><button type="submit">Go</button></form></section>
<section id="res"><h2>Output</h2><p>Waiting...</p></section></main></body></html>""",
        encoding="utf-8",
    )
    rc_sm, res_sm = ui_probe.run_probe([
        "--html", str(small_mobile), "--viewport", "390x844", "--audit", "--strict-ergonomics",
    ])
    assert rc_sm == 0 and res_sm["audit_passed"] is False, res_sm
    assert "V2_VISUAL_DOM_ORDER" in {s["id"] for s in res_sm["audit"]["ergonomics"]["signals"]}

    # (b) Same-row grid-row:1 side-by-side items on mobile do NOT false-fire V2_VISUAL_DOM_ORDER.
    same_row = tmp_path / "same-row.html"
    same_row.write_text(
        """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{margin:0;color:#111;background:#fff;font-family:sans-serif;} main{display:grid;grid-template-columns:1fr 1fr;gap:8px;padding:12px;}
#inp{grid-row:1;margin-top:32px;} #side{grid-row:1;} input{width:100%;height:38px;} button{height:40px;background:#1d4ed8;color:#fff;border:0;width:100%;}</style></head>
<body><main><section id="inp"><form><label for="a">A</label><input id="a" value="1"><button type="submit">Go</button></form></section>
<aside id="side"><p>Note beside form</p></aside></main></body></html>""",
        encoding="utf-8",
    )
    rc_sr, res_sr = ui_probe.run_probe([
        "--html", str(same_row), "--viewport", "390x844", "--audit", "--strict-ergonomics",
    ])
    assert rc_sr == 0, res_sr
    assert "V2_VISUAL_DOM_ORDER" not in {s["id"] for s in res_sr["audit"]["ergonomics"]["signals"]}

    # (c) Desktop hidden-overflow preview div (<1.8 lines) triggers V4; custom appearance:none checkbox
    #     inside bordered label does NOT trigger V5; occupied space below short card does NOT trigger V3.
    combo = tmp_path / "combo-desktop.html"
    combo.write_text(
        """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{margin:0;color:#111;background:#fff;font-family:sans-serif;padding:16px;}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;align-items:start;}
.tall{grid-row:span 2;border:1px solid #ccc;padding:16px;min-height:600px;}
.card{border:1px solid #ccc;padding:16px;min-height:140px;}
.clip-div{max-height:28px;line-height:22px;overflow-y:hidden;padding:2px 6px;}
label.chip{display:inline-flex;align-items:center;gap:6px;border:1px solid #94a3b8;border-radius:999px;padding:8px 14px;min-height:36px;}
label.chip input{appearance:none;-webkit-appearance:none;width:12px;height:12px;border:1px solid #1d4ed8;border-radius:50%;}
input[type=text]{height:38px;width:100%;} button{height:40px;padding:8px 16px;background:#1d4ed8;color:#fff;border:0;}</style></head>
<body><main><div class="grid">
  <section class="tall"><form>
    <label for="f1">F1</label><input id="f1" type="text" value="a">
    <label for="f2">F2</label><input id="f2" type="text" value="b">
    <label for="f3">F3</label><input id="f3" type="text" value="c">
    <label class="chip"><input type="checkbox" checked> Custom Toggle</label>
    <div class="clip-div">Line 1<br>Line 2<br>Line 3<br>Line 4</div>
    <button type="submit" data-coco-primary="true">Run</button>
  </form></section>
  <section class="card"><h2>Top Right</h2><p>Card one occupies top right.</p></section>
  <section class="card"><h2>Bottom Right</h2><p>Card two occupies space underneath top right.</p></section>
</div></main></body></html>""",
        encoding="utf-8",
    )
    rc_c, res_c = ui_probe.run_probe([
        "--html", str(combo), "--viewport", "1440x900", "--audit", "--strict-ergonomics",
    ])
    assert rc_c == 0 and res_c["audit_passed"] is True, res_c
    c_sigs = {s["id"] for s in res_c["audit"]["ergonomics"]["signals"]}
    assert "V4_CRAMPED_SCROLL_CLIP" in c_sigs, c_sigs
    assert "V5_REDUNDANT_CHOICE_AFFORDANCE" not in c_sigs, c_sigs
    assert "V3_COLUMN_IMBALANCE" not in c_sigs, c_sigs
