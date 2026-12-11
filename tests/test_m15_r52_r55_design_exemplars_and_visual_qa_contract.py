"""Independent Test Oracle for CoCo M15 (Beta 12): COCO-BETA-R52 through COCO-BETA-R55.

Derived strictly from `docs/specs/spike/design-exemplars-and-visual-qa.md` and
public command, MCP facade, adapter, architect, and UI probe contracts.

Uses real Controller SQLite stores, real Git repositories and worktrees, real
Node 22+ `node --test` isolated verifications, real local Python stdlib
`http.server` subprocesses, and real macOS Swift WebKit `coco-ui-probe`
offscreen rendering. No production files, docs, skills, or existing tests are
modified.

Covers:
1. COCO-BETA-R52 (`controller/design_references.py`, `design_brief`, `design_decisions[].kind`):
   - `DESIGN_CATALOGUE_VERSION == 1`, all 8 domain-agnostic `LAYOUT_ARCHETYPES`,
     `DESIGN_REFERENCE_CATALOGUE` with named exemplars, and concise domain-agnostic
     `render_design_catalogue_summary()`.
   - Strict `design_brief` and `design_decisions[].kind` (`"behavior"` vs `"craft"`)
     validation in `extract_and_validate_workpacks`, `oracle.register`, `oracle.draft`,
     and `oracle.apply_decomposition`, including Behavior vs Craft Manhole-Cover
     layering, frozen Oracle persistence, `project.brief(include_details=True)`
     surfacing, and `inputs["oracle_design_brief"]` injection into `task.context`.
2. COCO-BETA-R53 (Persisted sanitized PNG screenshots, `verification.screenshots`,
   `review.record_visual`, `candidate.freeze_local` visual gate, `retry_context.ui_probe_feedback`):
   - Ancillary PNG text chunk (`tEXt`/`iTXt`/`zTXt`) stripping, `0600` file / `0700`
     directory permissions inside `COCO_HOME`, SHA-256 verification, and zero
     `COCO_HOME`/temp/`screenshot_path` leaks in verification receipts.
   - `command.contract` and `mcp_facade` exposure (`delivery_verification_screenshots`,
     `delivery_review_record_visual`).
   - Real live-server E2E visual QA loop: persisted screenshots on both `PASSED` and
     `FAILED` runs, `RECORD_VISUAL_REVIEW` next action, `candidate.freeze_local`
     blocking before review / on `NEEDS_POLISH` / on stale `PASS` from an older
     `verification_id` + `combined_tree`, `reopen_completed_local=True` and failed
     `ui_probe` retry `retry_context["ui_probe_feedback"]` delivery, fresh `PASS`
     unblocking, and 100% backward compatibility without `design_brief`.
3. COCO-BETA-R54 (`controller/ui_probe.py` visual telemetry `V1`–`V6`):
   - Static check: `_COLLECT_METRICS_JS` has zero raw backslashes and passes
     `node --check`.
   - Real WebKit tests: mobile `V2_VISUAL_DOM_ORDER` (`grid-row: 1` and `order: -1`)
     triggers blocking failure under `--strict-ergonomics`; desktop `V1`/`V3`/`V4`/
     `V5`/`V6` emit advisory signals, `ergonomics_warnings`, and `visual_telemetry`
     without false blocking; clean balanced workbench passes both `1440x900` and
     `390x844` under `--strict-ergonomics` with zero `V1`–`V6` signals.
4. COCO-BETA-R55 (Exemplar-driven prompts, anti-handcuff boundary, `skills/*` & `README.md`):
   - `adapters.cli_harnesses._build_prompt` renders `Oracle Design Brief:` and
     `Retry Visual Feedback:`, injects design-reference catalogue + anti-handcuff
     boundary for `(test, analysis, quality)`, and steers UI `(develop, change, quality)`
     away from fighting sandbox loopback Playwright.
   - `controller.architect.build_architect_prompt` injects the design reference
     catalogue and `design_brief` guidance in `quality` mode.
   - `skills/SKILL.md`, `skills/roles/{leader,test,develop,integrate}.md`, and
     `README.md` cover M15 commands and low-wait outer discipline with zero
     demo-specific overfitting terms.
"""

import asyncio
from copy import deepcopy
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import zlib

import pytest

import adapters.cli_harnesses as cli_harnesses
import controller.architect as architect
from controller.errors import DeliveryError
import controller.ui_probe as ui_probe
import mcp_facade
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    _MultiNodeDelivery,
    _action_codes,
    _render_workpacks_markdown,
    _sample_workpacks_payload,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    NODE_CORE_ONLY_TEST,
)
from test_m14_r48_r51_world_knowledge_design_and_pruned_qa_contract import (
    LIVE_HTTP_SERVER_PY,
    _sample_design_decisions,
    _sample_verification_plan,
)


REPO_ROOT = Path(__file__).resolve().parent.parent

EXPECTED_ARCHETYPES = frozenset({
    "workbench",
    "master_detail",
    "data_table",
    "conversational",
    "canvas_inspector",
    "wizard_flow",
    "dashboard_grid",
    "settings_form",
})

V_SIGNAL_IDS = frozenset({
    "V1_CTA_BELOW_FOLD",
    "V2_VISUAL_DOM_ORDER",
    "V3_COLUMN_IMBALANCE",
    "V4_CRAMPED_SCROLL_CLIP",
    "V5_REDUNDANT_CHOICE_AFFORDANCE",
    "V6_BORDER_NESTING",
})

ADVISORY_V_SIGNAL_IDS = frozenset({
    "V1_CTA_BELOW_FOLD",
    "V3_COLUMN_IMBALANCE",
    "V4_CRAMPED_SCROLL_CLIP",
    "V5_REDUNDANT_CHOICE_AFFORDANCE",
    "V6_BORDER_NESTING",
})

FORBIDDEN_DEMO_TERMS = (
    "PromptLab",
    "Reconcile Lite",
    "AI Chatbox",
    "chatbox",
    "oMLX",
)


# ---------------------------------------------------------------------------
# Independent M15 fixtures & helpers (zero production internal dependencies)
# ---------------------------------------------------------------------------


def _sample_design_brief(*, include_tokens: bool = True) -> dict:
    brief: dict = {
        "layout_archetype": "workbench",
        "design_system_basis": "GitHub Primer + Refactoring UI neutral surface hierarchy with WCAG 2.2 AA contrast",
        "exemplars": [
            {
                "name": "Linear",
                "borrow": "Restrained single-accent hierarchy, crisp 1px hairlines, and 4px spacing rhythm",
                "adapt_or_reject": "Reject multi-level sidebar chrome because this local tool fits a focused single-screen workbench",
            },
            {
                "name": "Vercel",
                "borrow": "High-contrast 3-level type scale and clean monospace code surface separation",
                "adapt_or_reject": "Keep primary inputs and primary CTA balanced above the desktop fold without marketing hero padding",
            },
        ],
        "responsive_rule": "Stack input pane above output pane in matching DOM and visual order below 768px with >=44px tap targets",
        "anti_patterns": [
            "Never hoist an empty result preview above primary inputs on mobile viewports",
            "Avoid nesting 4 or more visible bordered containers",
            "Avoid rendering visible native radio circles inside bordered choice chips",
        ],
    }
    if include_tokens:
        brief["tokens"] = {
            "spacing_grid": "4px base rhythm (8/12/16/24px steps)",
            "type_scale": "24px title / 16px section / 14px body / 12px meta",
            "control_height": "40px inputs and selects, 44px primary CTA",
            "palette_roles": "neutral slate surfaces, single cobalt primary accent, semantic status tints",
            "border_depth": "max 2 visible bordered container levels",
            "radius_scale": "6px controls, 10px panels",
        }
    return brief


def _craft_decision(decision_id: str = "dd-craft-surface-rhythm") -> dict:
    return {
        "id": decision_id,
        "topic": "visual_craft",
        "kind": "craft",
        "decision": "Keep primary panels balanced with <=2 border levels and clear monospace output contrast.",
        "rationale": "Reduces visual clutter while preserving readable scan hierarchy.",
        "satisfies_constraints": ["REQ-UI-02"],
        "reference": "Refactoring UI — Visual Hierarchy & Container Restraint",
    }


def _behavior_decision(
    decision_id: str = "dd-behavior-validation",
    *,
    include_kind: bool = True,
) -> dict:
    entry: dict = {
        "id": decision_id,
        "topic": "input_contract",
        "decision": "Reject negative numeric inputs with an inline validation message.",
        "rationale": "Preserves domain invariants before invoking computation.",
        "satisfies_constraints": ["REQ-CORE-02"],
    }
    if include_kind:
        entry["kind"] = "behavior"
    return entry


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_png_with_ancillary_text(secret_marker: str) -> bytes:
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\x20\x40\x60")
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"tEXt", f"Comment\x00{secret_marker}".encode("utf-8"))
        + _png_chunk(b"iTXt", f"Description\x00\x00\x00\x00\x00{secret_marker}".encode("utf-8"))
        + _png_chunk(b"zTXt", b"Software\x00\x00" + zlib.compress(secret_marker.encode("utf-8")))
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _parse_and_verify_png_chunks(raw: bytes) -> list[tuple[bytes, bytes]]:
    assert raw.startswith(b"\x89PNG\r\n\x1a\n"), "File lacks valid PNG magic header"
    pos = 8
    chunks: list[tuple[bytes, bytes]] = []
    while pos < len(raw):
        assert pos + 12 <= len(raw), f"Truncated PNG chunk header at byte {pos}"
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        chunk_type = raw[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        assert data_end + 4 <= len(raw), f"Truncated PNG chunk body for {chunk_type!r}"
        data = raw[data_start:data_end]
        expected_crc = struct.unpack(">I", raw[data_end : data_end + 4])[0]
        actual_crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        assert actual_crc == expected_crc, f"PNG CRC mismatch for chunk {chunk_type!r}"
        chunks.append((chunk_type, data))
        pos = data_end + 4
        if chunk_type == b"IEND":
            break
    assert pos == len(raw), "Unexpected trailing bytes after PNG IEND chunk"
    assert chunks and chunks[0][0] == b"IHDR" and chunks[-1][0] == b"IEND", [c[0] for c in chunks]
    return chunks


def _assert_sanitized_persisted_png(
    png_path: Path,
    *,
    coco_home: Path,
    expected_sha256: str,
    expected_bytes: int,
    forbidden_bytes: bytes | None = None,
) -> bytes:
    resolved_home = coco_home.resolve()
    assert png_path.is_absolute(), png_path
    assert os.path.lexists(png_path), f"Persisted PNG does not exist: {png_path}"
    st = os.lstat(png_path)
    assert stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode), png_path
    assert stat.S_IMODE(st.st_mode) == 0o600, f"Expected 0600 perms on {png_path}, got {oct(stat.S_IMODE(st.st_mode))}"
    parent_st = os.lstat(png_path.parent)
    assert stat.S_IMODE(parent_st.st_mode) == 0o700, (
        f"Expected 0700 perms on {png_path.parent}, got {oct(stat.S_IMODE(parent_st.st_mode))}"
    )
    assert png_path.resolve().is_relative_to(resolved_home), (png_path, resolved_home)

    raw = png_path.read_bytes()
    assert len(raw) == expected_bytes, (len(raw), expected_bytes)
    assert hashlib.sha256(raw).hexdigest() == expected_sha256
    chunks = _parse_and_verify_png_chunks(raw)
    chunk_types = {ctype for ctype, _ in chunks}
    assert not (chunk_types & {b"tEXt", b"iTXt", b"zTXt"}), (
        f"Ancillary PNG text chunks must be stripped, found: {sorted(chunk_types)}"
    )
    if forbidden_bytes is not None:
        assert forbidden_bytes not in raw, f"Forbidden metadata bytes leaked into sanitized PNG: {forbidden_bytes!r}"
    return raw


def _collect_dict_keys(obj) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys.update(_collect_dict_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_dict_keys(item))
    return keys


def _assert_receipt_has_no_host_path_or_raw_screenshot_leaks(
    probe_result: dict,
    *,
    coco_home: Path,
    tmp_path: Path,
) -> list[dict]:
    assert isinstance(probe_result, dict), probe_result
    assert "screenshot_path" not in _collect_dict_keys(probe_result), (
        f"Raw screenshot_path key must be stripped from ui_probe_result: {probe_result!r}"
    )
    serialized = json.dumps(probe_result, ensure_ascii=False)
    for forbidden in (str(coco_home), str(coco_home.resolve()), str(tmp_path), str(tmp_path.resolve())):
        assert forbidden not in serialized, f"Host path {forbidden!r} leaked into ui_probe_result receipt"

    artifacts = probe_result.get("artifacts")
    assert isinstance(artifacts, dict), f"Missing ui_probe_result['artifacts']: {probe_result!r}"
    screenshots = artifacts.get("screenshots")
    assert isinstance(screenshots, list) and len(screenshots) >= 1, artifacts
    for entry in screenshots:
        assert isinstance(entry, dict), entry
        assert {"viewport", "rel_path", "sha256", "bytes"} <= set(entry.keys()), entry
        assert isinstance(entry["rel_path"], str) and not entry["rel_path"].startswith("/"), entry
        assert entry["rel_path"] == f"artifacts/ui-probe/{entry['sha256']}.png", entry
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), entry
        assert isinstance(entry["bytes"], int) and entry["bytes"] > 0, entry
        assert "path" not in entry, f"Receipt screenshot entry must stay relative, not expose absolute path: {entry}"
    return screenshots


def _complete_dispatched_git(p: _MultiNodeDelivery, task_id: str, reserved: dict, files: dict[str, str]) -> str:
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
        handle=f"m15-node:{task_id}:{begun['attempt_id']}",
    )
    record = p.get(task_id)
    sha = commit_files(Path(record["workspace"]), files)
    p.write(
        "task.submit_result",
        attempt_id=running["attempt_id"],
        expected_revision=record["task_revision"],
        execution_ended=True,
        exit_code=0,
        manifest={
            "schema_version": 1,
            "project_id": p.scope,
            "task_id": task_id,
            "task_revision": record["task_revision"],
            "task_brief_digest": record["brief_digest"],
            "attempt_id": running["attempt_id"],
            "authority_epoch": p.read("project.status")["project"]["epoch"],
            "outcome": "OUTPUT_READY",
            "outputs": [{"kind": "git_commit", "ref": sha}],
        },
    )
    ended = p.read("subagent.status", attempt_id=running["attempt_id"])
    assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True, ended
    return sha


def _extract_feedback_findings(feedback: dict) -> list[str]:
    direct = feedback.get("findings")
    if isinstance(direct, list):
        return [str(item) for item in direct]
    vr = feedback.get("visual_review")
    if isinstance(vr, dict) and isinstance(vr.get("findings"), list):
        return [str(item) for item in vr["findings"]]
    alt = feedback.get("visual_review_findings")
    if isinstance(alt, list):
        return [str(item) for item in alt]
    return []


# --- Real WebKit HTML fixtures for COCO-BETA-R54 ---

MOBILE_GRID_HOIST_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Mobile Reordered Grid</title>
  <style>
    :root {
      --bg: #f8fafc;
      --surface: #ffffff;
      --fg: #0f172a;
      --border: #cbd5e1;
      --accent: #1d4ed8;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0;
      background: var(--bg);
      color: var(--fg);
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 15px;
      line-height: 1.45;
    }
    main.workspace {
      display: grid;
      grid-template-columns: 1fr;
      gap: 14px;
      padding: 16px;
      width: 100%;
    }
    section {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
    }
    h1 { margin: 0 0 8px 0; font-size: 20px; }
    h2 { margin: 0 0 4px 0; font-size: 16px; }
    p { margin: 0; font-size: 14px; }
    .field { margin-bottom: 10px; }
    label { display: block; font-weight: 600; margin-bottom: 4px; }
    input[type="text"] {
      width: 100%;
      height: 40px;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 6px;
      font-size: 14px;
    }
    button#submit-btn {
      margin-top: 8px;
      width: 100%;
      height: 44px;
      background: var(--accent);
      color: #ffffff;
      border: 0;
      border-radius: 8px;
      font-size: 15px;
      font-weight: 600;
    }
    @media (max-width: 640px) {
      #result-preview { grid-row: 1; }
      #input-panel { grid-row: 2; }
    }
  </style>
</head>
<body>
  <main class="workspace">
    <section id="input-panel">
      <h1>Calculation Input</h1>
      <form id="calc-form">
        <div class="field"><label for="f-a">Label</label><input id="f-a" type="text" value="Baseline Batch"></div>
        <div class="field"><label for="f-b">Count</label><input id="f-b" type="text" value="12"></div>
        <div class="field"><label for="f-c">Rate</label><input id="f-c" type="text" value="18.50"></div>
        <button id="submit-btn" type="button" data-coco-primary="true">Compute Total</button>
      </form>
    </section>
    <section id="result-preview">
      <h2>Result Preview</h2>
      <p>No output yet.</p>
    </section>
  </main>
</body>
</html>
"""

MOBILE_FLEX_ORDER_HTML = MOBILE_GRID_HOIST_HTML.replace(
    "display: grid;\n      grid-template-columns: 1fr;",
    "display: flex;\n      flex-direction: column;",
).replace(
    "#result-preview { grid-row: 1; }\n      #input-panel { grid-row: 2; }",
    "#result-preview { order: -1; }\n      #input-panel { order: 1; }",
)

DESKTOP_VISUAL_DEFECTS_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Desktop Visual Telemetry Fixture</title>
  <style>
    :root {
      --bg: #f8fafc;
      --surface: #ffffff;
      --fg: #0f172a;
      --muted: #475569;
      --border: #cbd5e1;
      --accent: #1d4ed8;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0;
      background: var(--bg);
      color: var(--fg);
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 15px;
      line-height: 1.5;
    }
    main {
      max-width: 1320px;
      margin: 16px auto;
      padding: 0 20px 32px;
    }
    .columns {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 24px;
      align-items: start;
    }
    section#left-col, aside#right-col {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 20px;
    }
    h1 { margin: 0 0 8px 0; font-size: 28px; }
    h2 { margin: 0 0 10px 0; font-size: 20px; }
    p.lead { margin: 0 0 16px 0; color: var(--muted); font-size: 15px; }
    .field { margin-bottom: 42px; }
    label.field-label { display: block; font-weight: 600; margin-bottom: 6px; font-size: 14px; }
    input[type="text"] {
      width: 100%;
      height: 40px;
      padding: 8px 12px;
      border: 1px solid var(--border);
      border-radius: 6px;
      font-size: 14px;
    }
    .choice-row {
      display: flex;
      gap: 12px;
      margin: 16px 0 24px;
    }
    label.choice-chip {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      min-height: 36px;
      padding: 8px 14px;
      border: 1px solid #94a3b8;
      border-radius: 999px;
      background: #ffffff;
      font-size: 14px;
    }
    pre#cramped-preview {
      max-height: 36px;
      overflow-y: auto;
      line-height: 24px;
      font-size: 13px;
      padding: 6px 10px;
      margin: 16px 0 24px;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: #f1f5f9;
      font-family: ui-monospace, SFMono-Regular, monospace;
    }
    .nest-box {
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 10px;
      margin: 8px 0;
      background: #ffffff;
    }
    small.meta { font-size: 12px; color: var(--muted); }
    button#apply-btn {
      margin-top: 28px;
      min-width: 180px;
      height: 44px;
      padding: 10px 24px;
      background: var(--accent);
      color: #ffffff;
      border: 0;
      border-radius: 8px;
      font-size: 15px;
      font-weight: 600;
    }
  </style>
</head>
<body>
  <main>
    <div class="columns">
      <section id="left-col">
        <h1>Workspace Parameters</h1>
        <p class="lead">Review pre-filled entries, inspect the compact log preview, and submit changes.</p>
        <form id="param-form">
          <div class="field"><label class="field-label" for="p1">Primary Name</label><input id="p1" type="text" value="Batch Alpha"></div>
          <div class="field"><label class="field-label" for="p2">Secondary Label</label><input id="p2" type="text" value="Region West"></div>
          <div class="field"><label class="field-label" for="p3">Weight Factor</label><input id="p3" type="text" value="1.25"></div>
          <div class="choice-row">
            <label class="choice-chip"><input type="radio" name="run_mode" value="standard" checked><span>Standard</span></label>
            <label class="choice-chip"><input type="radio" name="run_mode" value="detailed"><span>Detailed</span></label>
          </div>
          <pre id="cramped-preview">line 01: initializing dataset
line 02: validating record schema
line 03: applying numeric weights
line 04: verifying subtotal invariant
line 05: formatting output payload
line 06: ready for review</pre>
          <div class="nest-box">
            <div class="nest-box">
              <div class="nest-box">
                <div class="nest-box">
                  <small class="meta">Deeply nested bordered container used to test visual nesting telemetry.</small>
                </div>
              </div>
            </div>
          </div>
          <div class="field"><label class="field-label" for="p4">Audit Reference</label><input id="p4" type="text" value="REF-2026-01"></div>
          <div class="field"><label class="field-label" for="p5">Owner Note</label><input id="p5" type="text" value="Verified baseline defaults"></div>
          <button id="apply-btn" type="button" data-coco-primary="true">Apply Configuration</button>
        </form>
      </section>
      <aside id="right-col">
        <h2>Status Summary</h2>
        <p>Compact overview card displaying current workspace readiness and baseline metadata.</p>
        <p>All default values are loaded and validated for immediate inspection.</p>
      </aside>
    </div>
  </main>
</body>
</html>
"""

CLEAN_WORKBENCH_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Balanced Workbench</title>
  <style>
    :root {
      --bg: #f8fafc;
      --surface: #ffffff;
      --fg: #0f172a;
      --muted: #475569;
      --border: #cbd5e1;
      --accent: #1d4ed8;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0;
      background: var(--bg);
      color: var(--fg);
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 15px;
      line-height: 1.5;
    }
    header {
      max-width: 1280px;
      margin: 0 auto;
      padding: 18px 20px 8px;
    }
    header h1 { margin: 0 0 4px 0; font-size: 24px; }
    header p { margin: 0; color: var(--muted); font-size: 14px; }
    main {
      max-width: 1280px;
      margin: 0 auto;
      padding: 12px 20px 28px;
    }
    .wb-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 20px;
      align-items: stretch;
    }
    section.pane {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 18px;
      display: flex;
      flex-direction: column;
    }
    section.pane h2 { margin: 0 0 12px 0; font-size: 16px; }
    .field { margin-bottom: 12px; }
    label { display: block; font-weight: 600; margin-bottom: 6px; font-size: 14px; }
    textarea {
      width: 100%;
      height: 196px;
      padding: 10px 12px;
      border: 1px solid var(--border);
      border-radius: 6px;
      font-family: ui-monospace, SFMono-Regular, monospace;
      font-size: 13px;
      line-height: 22px;
      resize: vertical;
    }
    input[type="text"], select {
      width: 100%;
      height: 40px;
      padding: 8px 12px;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: #ffffff;
      color: var(--fg);
      font-size: 14px;
      appearance: none;
      -webkit-appearance: none;
    }
    .seg-group {
      display: flex;
      gap: 8px;
      margin-bottom: 14px;
    }
    button.seg-btn {
      flex: 1;
      height: 38px;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: #f1f5f9;
      color: var(--fg);
      font-size: 14px;
      font-weight: 500;
    }
    .cta-row {
      margin-top: auto;
      padding-top: 8px;
    }
    button#run-wb-btn {
      width: 100%;
      height: 44px;
      background: var(--accent);
      color: #ffffff;
      border: 0;
      border-radius: 8px;
      font-size: 15px;
      font-weight: 600;
    }
    section#results-pane {
      margin-top: 20px;
    }
    pre#result-pre {
      margin: 10px 0 0;
      max-height: 220px;
      overflow-y: auto;
      padding: 12px;
      border-radius: 6px;
      background: #f1f5f9;
      font-family: ui-monospace, SFMono-Regular, monospace;
      font-size: 13px;
      line-height: 22px;
    }
    @media (max-width: 640px) {
      .wb-grid {
        grid-template-columns: 1fr;
      }
    }
  </style>
</head>
<body>
  <header>
    <h1>Balanced Workbench</h1>
    <p>Edit pre-filled structured input, adjust execution options, and inspect immediate formatted output.</p>
  </header>
  <main>
    <form id="wb-form">
      <div class="wb-grid">
        <section id="editor-pane" class="pane">
          <h2>Source Input</h2>
          <div class="field">
            <label for="source-editor">Structured Payload</label>
            <textarea id="source-editor">item: alpha
quantity: 4
unit_price: 25.00</textarea>
          </div>
        </section>
        <section id="controls-pane" class="pane">
          <h2>Configuration</h2>
          <div class="field">
            <label for="profile-name">Profile Label</label>
            <input id="profile-name" type="text" value="Standard Local Run">
          </div>
          <div class="field">
            <label for="format-select">Output Format</label>
            <select id="format-select">
              <option value="summary" selected>Summary Table</option>
              <option value="json">JSON Document</option>
            </select>
          </div>
          <div class="seg-group" role="group" aria-label="Precision Mode">
            <button class="seg-btn" type="button" aria-pressed="true">Exact</button>
            <button class="seg-btn" type="button" aria-pressed="false">Rounded</button>
          </div>
          <div class="cta-row">
            <button id="run-wb-btn" type="button" data-coco-primary="true">Run Workbench</button>
          </div>
        </section>
      </div>
    </form>
    <section id="results-pane" class="pane">
      <h2>Results</h2>
      <p>Full-width live output panel rendered cleanly beneath the balanced two-column workbench controls.</p>
      <pre id="result-pre">status: ok
items: 1
subtotal: 100.00</pre>
    </section>
  </main>
</body>
</html>
"""


# =============================================================================
# COCO-BETA-R52: Named design reference catalogue, design_brief & kind layering
# =============================================================================


def test_r52_design_reference_catalogue_archetypes_exemplars_and_domain_agnostic_summary():
    design_references = importlib.import_module("controller.design_references")

    assert getattr(design_references, "DESIGN_CATALOGUE_VERSION", None) == 1
    archetypes = getattr(design_references, "LAYOUT_ARCHETYPES", None)
    assert archetypes is not None
    assert len(archetypes) == 8 and set(archetypes) == EXPECTED_ARCHETYPES, archetypes

    catalogue = getattr(design_references, "DESIGN_REFERENCE_CATALOGUE", None)
    assert isinstance(catalogue, dict), catalogue
    assert set(catalogue.keys()) == EXPECTED_ARCHETYPES, set(catalogue.keys())

    serialized_cat = json.dumps(catalogue, ensure_ascii=False)
    for archetype in EXPECTED_ARCHETYPES:
        entry = catalogue[archetype]
        assert isinstance(entry, dict) and entry, (archetype, entry)
        entry_text = json.dumps(entry, ensure_ascii=False)
        assert len(entry_text) >= 60, (archetype, entry)

    # Catalogue references established named design systems / mature products.
    named_hits = [
        name
        for name in (
            "Linear",
            "Vercel",
            "Stripe",
            "Notion",
            "Figma",
            "VS Code",
            "Raycast",
            "Airtable",
            "ChatGPT",
            "Apple HIG",
            "Material 3",
            "GitHub Primer",
            "Shopify Polaris",
            "Refactoring UI",
            "WCAG 2.2",
        )
        if name in serialized_cat
    ]
    assert len(named_hits) >= 8, f"Expected broad named exemplar coverage in catalogue, got: {named_hits}"

    render_fn = getattr(design_references, "render_design_catalogue_summary", None)
    assert callable(render_fn)
    summary = render_fn()
    assert isinstance(summary, str) and 200 <= len(summary) <= 12000, len(summary) if isinstance(summary, str) else summary
    for archetype in EXPECTED_ARCHETYPES:
        assert archetype in summary, f"Archetype {archetype!r} missing from render_design_catalogue_summary()"
    summary_hits = [name for name in ("Linear", "Vercel", "Stripe", "Figma", "VS Code", "Notion", "WCAG", "Apple HIG") if name in summary]
    assert len(summary_hits) >= 4, f"Expected named exemplars in catalogue summary, got: {summary_hits}"

    # Strictly 100% domain-agnostic (zero demo-specific names).
    for label, text in (("catalogue", serialized_cat), ("summary", summary)):
        assert not re.search(r"\bReconcile\b", text), f"Demo name 'Reconcile' leaked into {label}"
        assert not re.search(r"\bCSV\b", text), f"Demo term 'CSV' leaked into {label}"
        for forbidden in FORBIDDEN_DEMO_TERMS:
            assert not re.search(re.escape(forbidden), text, re.IGNORECASE), (
                f"Demo term {forbidden!r} leaked into {label}"
            )


def test_r52_workpacks_design_brief_and_decision_kind_layering_validation():
    base_wp = _sample_workpacks_payload()
    base_wp["design_decisions"] = _sample_design_decisions()
    base_wp["verification_plan"] = _sample_verification_plan()

    # 1) Valid `design_brief` + uncovered `"craft"` decision passes (dict AND fenced Markdown).
    enriched = deepcopy(base_wp)
    enriched["design_brief"] = _sample_design_brief(include_tokens=True)
    enriched["design_decisions"].append(_craft_decision())

    validated_dict = architect.extract_and_validate_workpacks(enriched)
    assert validated_dict.get("design_brief") == enriched["design_brief"], validated_dict
    assert any(d["id"] == "dd-craft-surface-rhythm" and d.get("kind") == "craft" for d in validated_dict["design_decisions"])

    validated_md = architect.extract_and_validate_workpacks(_render_workpacks_markdown(enriched))
    assert validated_md.get("design_brief") == enriched["design_brief"], validated_md

    # Optional `tokens` omitted is also valid.
    no_tokens = deepcopy(enriched)
    no_tokens["design_brief"] = _sample_design_brief(include_tokens=False)
    validated_no_tokens = architect.extract_and_validate_workpacks(no_tokens)
    assert validated_no_tokens.get("design_brief") == no_tokens["design_brief"]

    # Covered `"craft"` decision without `design_brief` is valid.
    covered_craft = deepcopy(base_wp)
    covered_craft["design_decisions"].append(_craft_decision())
    covered_craft["verification_plan"][2]["covers"].append("dd-craft-surface-rhythm")
    validated_covered_craft = architect.extract_and_validate_workpacks(covered_craft)
    assert any(d["id"] == "dd-craft-surface-rhythm" for d in validated_covered_craft["design_decisions"])

    # 2) Behavior vs Craft Manhole-Cover negative checks:
    def _case(mutate):
        candidate = deepcopy(enriched)
        mutate(candidate)
        return candidate

    bad_cases = [
        # Uncovered `"behavior"` (explicit) MUST fail even when `design_brief` is present.
        (
            "uncovered_explicit_behavior_with_design_brief",
            _case(lambda d: d["design_decisions"].append(_behavior_decision("dd-uncovered-beh-explicit", include_kind=True))),
        ),
        # Uncovered default (`kind` omitted -> `"behavior"`) MUST fail even when `design_brief` is present.
        (
            "uncovered_default_behavior_with_design_brief",
            _case(lambda d: d["design_decisions"].append(_behavior_decision("dd-uncovered-beh-default", include_kind=False))),
        ),
        # Uncovered `"craft"` MUST fail when `design_brief` is absent!
        (
            "uncovered_craft_without_design_brief",
            _case(lambda d: d.pop("design_brief")),
        ),
        # Invalid `design_decisions[].kind` values.
        (
            "invalid_decision_kind_str",
            _case(lambda d: d["design_decisions"][0].__setitem__("kind", "visual")),
        ),
        (
            "invalid_decision_kind_int",
            _case(lambda d: d["design_decisions"][0].__setitem__("kind", 42)),
        ),
        # Invalid `design_brief` schema fields.
        (
            "invalid_layout_archetype",
            _case(lambda d: d["design_brief"].__setitem__("layout_archetype", "marketing_hero")),
        ),
        (
            "blank_design_system_basis",
            _case(lambda d: d["design_brief"].__setitem__("design_system_basis", "   ")),
        ),
        (
            "empty_exemplars",
            _case(lambda d: d["design_brief"].__setitem__("exemplars", [])),
        ),
        (
            "too_many_exemplars",
            _case(
                lambda d: d["design_brief"].__setitem__(
                    "exemplars",
                    [
                        {"name": f"Ex{i}", "borrow": "Grid discipline", "adapt_or_reject": "Trim extra chrome"}
                        for i in range(5)
                    ],
                )
            ),
        ),
        (
            "exemplar_missing_name",
            _case(lambda d: d["design_brief"]["exemplars"][0].pop("name")),
        ),
        (
            "exemplar_missing_borrow",
            _case(lambda d: d["design_brief"]["exemplars"][0].pop("borrow")),
        ),
        (
            "exemplar_missing_adapt_or_reject",
            _case(lambda d: d["design_brief"]["exemplars"][0].pop("adapt_or_reject")),
        ),
        (
            "exemplar_blank_borrow",
            _case(lambda d: d["design_brief"]["exemplars"][0].__setitem__("borrow", "  ")),
        ),
        (
            "exemplar_unknown_key",
            _case(lambda d: d["design_brief"]["exemplars"][0].__setitem__("url", "https://example.invalid")),
        ),
        (
            "blank_responsive_rule",
            _case(lambda d: d["design_brief"].__setitem__("responsive_rule", "")),
        ),
        (
            "empty_anti_patterns",
            _case(lambda d: d["design_brief"].__setitem__("anti_patterns", [])),
        ),
        (
            "too_many_anti_patterns",
            _case(lambda d: d["design_brief"].__setitem__("anti_patterns", [f"Avoid pattern {i}" for i in range(9)])),
        ),
        (
            "unknown_token_key",
            _case(lambda d: d["design_brief"]["tokens"].__setitem__("shadow_blur", "8px")),
        ),
        (
            "blank_token_value",
            _case(lambda d: d["design_brief"]["tokens"].__setitem__("spacing_grid", "   ")),
        ),
        (
            "unknown_design_brief_top_key",
            _case(lambda d: d["design_brief"].__setitem__("extra_section", "nope")),
        ),
    ]

    for label, bad_payload in bad_cases:
        with pytest.raises(DeliveryError) as exc_info:
            architect.extract_and_validate_workpacks(bad_payload)
        assert exc_info.value.code == "INPUT_INVALID", (label, exc_info.value.as_dict())
        assert "/design_brief" not in (exc_info.value.details.get("unknown_fields") or []), (
            label,
            exc_info.value.as_dict(),
        )


def test_r52_oracle_register_and_apply_decomposition_persist_design_brief_and_inject_context(tmp_path):
    brief = _sample_design_brief(include_tokens=True)
    decisions_with_craft = _sample_design_decisions() + [_craft_decision()]
    plan = _sample_verification_plan()

    # 1) Direct `oracle.register` + command contracts in isolated ControllerFixture #1.
    ctrl_direct = tmp_path / "ctrl-direct"
    ctrl_direct.mkdir()
    harness1 = ControllerFixture(ctrl_direct)
    try:
        for cmd_name in ("oracle.register", "oracle.draft", "oracle.apply_decomposition"):
            contract = harness1.query("command.contract", "authority", command=cmd_name)
            assert "design_brief" in contract["optional_fields"], (cmd_name, contract)
            assert contract["fields"]["design_brief"]["type"] == "object", (cmd_name, contract["fields"])

        p_direct = _MultiNodeDelivery(
            harness1,
            tmp_path / "repo-direct",
            scope="m15-r52-direct",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        content_ref, _ = p_direct.produce_object("t-oracle", "# Oracle Spec\n\nWorkbench totals and layout brief.\n")
        author = p_direct.get("t-oracle")
        review_ref = p_direct.object("Leader reviewed M15 direct oracle.")

        # Uncovered `"craft"` without `design_brief` -> INPUT_INVALID.
        with pytest.raises(DeliveryError) as no_brief_err:
            p_direct.write(
                "oracle.register",
                task_id="t-oracle",
                expected_revision=author["task_revision"],
                author_attempt_id=author["current_attempt_id"],
                content_ref=content_ref,
                review_ref=review_ref,
                oracle_id="oracle-no-brief",
                target_task_ids=["t-test", "dev-core"],
                design_decisions=decisions_with_craft,
                verification_plan=plan,
            )
        assert no_brief_err.value.code == "INPUT_INVALID", no_brief_err.value.as_dict()

        # Uncovered `"behavior"` even WITH `design_brief` -> INPUT_INVALID.
        with pytest.raises(DeliveryError) as uncovered_beh_err:
            p_direct.write(
                "oracle.register",
                task_id="t-oracle",
                expected_revision=author["task_revision"],
                author_attempt_id=author["current_attempt_id"],
                content_ref=content_ref,
                review_ref=review_ref,
                oracle_id="oracle-bad-beh",
                target_task_ids=["t-test", "dev-core"],
                design_brief=brief,
                design_decisions=decisions_with_craft + [_behavior_decision("dd-uncovered-beh")],
                verification_plan=plan,
            )
        assert uncovered_beh_err.value.code == "INPUT_INVALID", uncovered_beh_err.value.as_dict()

        # Valid `design_brief` + uncovered `"craft"` succeeds, persists on frozen Oracle,
        # surfaces in `project.brief(include_details=True)`, and injects into `task.context`.
        p_direct.write(
            "oracle.register",
            task_id="t-oracle",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id="oracle-v1",
            target_task_ids=["t-test", "dev-core"],
            design_brief=brief,
            design_decisions=decisions_with_craft,
            verification_plan=plan,
        )
        details = p_direct.read("project.brief", include_details=True)["details"]
        oracles = {row["oracle_id"]: row for row in details["oracles"]}
        assert oracles["oracle-v1"].get("design_brief") == brief, oracles["oracle-v1"]

        for tid in ("t-test", "dev-core"):
            att = p_direct.dispatch(tid)
            ctx = p_direct.read("task.context", task_id=tid, attempt_id=att["attempt_id"])
            assert (ctx.get("inputs") or {}).get("oracle_design_brief") == brief, (tid, ctx.get("inputs"))
    finally:
        harness1.controller.close()

    # 2) `oracle.apply_decomposition` auto-extraction & atomic rejection in isolated ControllerFixture #2.
    ctrl_decomp = tmp_path / "ctrl-decomp"
    ctrl_decomp.mkdir()
    harness2 = ControllerFixture(ctrl_decomp)
    try:
        p_decomp = _MultiNodeDelivery(
            harness2,
            tmp_path / "repo-decomp",
            scope="m15-r52-decomp",
            tasks=[
                task("t-oracle", owned_paths=[])
                | {
                    "role": "test",
                    "kind": "analysis",
                    "deliver_to": "local",
                    "resource_policy": {"constraints": {"effort": "ultra"}},
                }
            ],
            max_concurrent=4,
            tiered_pool=True,
        )
        wp = _sample_workpacks_payload()
        wp["design_brief"] = brief
        wp["design_decisions"] = decisions_with_craft
        wp["verification_plan"] = plan
        decomp_content_ref, _ = p_decomp.produce_object("t-oracle", _render_workpacks_markdown(wp))
        decomp_author = p_decomp.get("t-oracle")
        decomp_review_ref = p_decomp.object("Leader reviewed M15 decomposed workpacks.")

        # Explicit invalid `design_brief` in workpacks fails atomically with zero partial mutation.
        bad_wp = deepcopy(wp)
        bad_wp["design_brief"]["layout_archetype"] = "unsupported_grid"
        with pytest.raises(DeliveryError) as bad_decomp_err:
            p_decomp.write(
                "oracle.apply_decomposition",
                task_id="t-oracle",
                expected_revision=decomp_author["task_revision"],
                author_attempt_id=decomp_author["current_attempt_id"],
                oracle_id="oracle-v1",
                content_ref=decomp_content_ref,
                review_ref=decomp_review_ref,
                actor_id="owner",
                raw_message="Reject invalid design_brief.",
                workpacks=bad_wp,
            )
        assert bad_decomp_err.value.code == "INPUT_INVALID", bad_decomp_err.value.as_dict()
        assert p_decomp.get("t-oracle")["state"] == "OUTPUT_READY"
        assert len(p_decomp.read("project.status")["tasks"]) == 1

        # Omitting `design_brief` from payload auto-extracts from `coco-workpacks`.
        p_decomp.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=decomp_author["task_revision"],
            author_attempt_id=decomp_author["current_attempt_id"],
            oracle_id="oracle-v1",
            content_ref=decomp_content_ref,
            review_ref=decomp_review_ref,
            actor_id="owner",
            raw_message="Approve decomposed workpacks with design_brief.",
        )
        decomp_oracles = {
            row["oracle_id"]: row
            for row in p_decomp.read("project.brief", include_details=True)["details"]["oracles"]
        }
        assert decomp_oracles["oracle-v1"].get("design_brief") == brief, decomp_oracles["oracle-v1"]

        for child_tid in ("t-test", "t-dev-ui"):
            child_att = p_decomp.dispatch(child_tid)
            child_ctx = p_decomp.read("task.context", task_id=child_tid, attempt_id=child_att["attempt_id"])
            assert (child_ctx.get("inputs") or {}).get("oracle_design_brief") == brief, (
                child_tid,
                child_ctx.get("inputs"),
            )
    finally:
        harness2.controller.close()


# =============================================================================
# COCO-BETA-R53: Persisted sanitized PNGs, screenshots/visual review & freeze gate
# =============================================================================


def test_r53_ui_probe_screenshot_sanitization_contracts_and_mcp_facade_exposure(tmp_path, monkeypatch):
    secret_marker = f"COCO-LEAK-SENTINEL-{tmp_path}"
    raw_dirty_png = _make_png_with_ancillary_text(secret_marker)
    raw_dirty_sha = hashlib.sha256(raw_dirty_png).hexdigest()

    def fake_run_probe(argv: list[str]) -> tuple[int, dict]:
        out_arg = argv[argv.index("--out") + 1]
        vp_arg = argv[argv.index("--viewports") + 1]
        viewports = ui_probe._parse_viewports(vp_arg)
        entries = []
        for w, h in viewports:
            vp_out = ui_probe._resolve_viewport_out_path(Path(out_arg), w, h, multi=True)
            assert vp_out is not None
            vp_out.parent.mkdir(parents=True, exist_ok=True)
            vp_out.write_bytes(raw_dirty_png)
            entries.append({
                "ok": True,
                "viewport": {"width": w, "height": h},
                "screenshot_path": str(vp_out.resolve()),
                "console_errors": [],
                "page_errors": [],
                "dom_metrics": {"title": "Mock", "root_text_len": 40, "scroll_width": w, "client_width": w, "horizontal_overflow": False, "interactive_count": 4},
                "eval_result": None,
                "audit": {
                    "zero_size_interactive_count": 0,
                    "small_tap_target_count": 0,
                    "css_custom_property_count": 4,
                    "body_contrast_ok": True,
                    "ergonomics": {
                        "applicable": True,
                        "reason": "mock",
                        "primary_cta": {"found": True, "selector": "button#run"},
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

    ctrl_dir = tmp_path / "ctrl-sanitize"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        # 1) Command contracts + MCP facade tool signatures & registration.
        shots_contract = harness.query("command.contract", "authority", command="verification.screenshots")
        assert "scope_id" in shots_contract["required_fields"], shots_contract
        assert "verification_id" in shots_contract["optional_fields"], shots_contract
        assert shots_contract["reject_unknown"] is True, shots_contract

        visual_contract = harness.query("command.contract", "authority", command="review.record_visual")
        assert {"scope_id", "request_id", "verification_id", "verdict", "summary"} <= set(
            visual_contract["required_fields"]
        ), visual_contract
        assert {"findings", "reviewer_id"} <= set(visual_contract["optional_fields"]), visual_contract
        assert visual_contract["reject_unknown"] is True, visual_contract

        assert hasattr(mcp_facade, "delivery_verification_screenshots")
        assert inspect.iscoroutinefunction(mcp_facade.delivery_verification_screenshots)
        shots_sig = inspect.signature(mcp_facade.delivery_verification_screenshots)
        assert {"project_id", "verification_id"} <= set(shots_sig.parameters), shots_sig

        assert hasattr(mcp_facade, "delivery_review_record_visual")
        assert inspect.iscoroutinefunction(mcp_facade.delivery_review_record_visual)
        visual_sig = inspect.signature(mcp_facade.delivery_review_record_visual)
        assert {"project_id", "request_id", "verification_id", "verdict", "summary", "findings", "reviewer_id"} <= set(
            visual_sig.parameters
        ), visual_sig

        tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
        assert "delivery_verification_screenshots" in tools, list(tools)
        assert "delivery_review_record_visual" in tools, list(tools)

        # 2) Run `verification.local` with mocked PNG containing tEXt/iTXt/zTXt chunks.
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-sanitize",
            scope="m15-r53-sanitize",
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
        receipt_shots = _assert_receipt_has_no_host_path_or_raw_screenshot_leaks(
            ver["ui_probe_result"], coco_home=harness.state_dir, tmp_path=tmp_path
        )
        assert [s["viewport"] for s in receipt_shots] == ["1440x900", "390x844"], receipt_shots

        # 3) `verification.screenshots` resolves existing 0600 PNGs with ALL text chunks stripped.
        shots_resp = p.read("verification.screenshots")
        assert shots_resp.get("verification_id") == ver["verification_id"], shots_resp
        assert isinstance(shots_resp.get("ui_probe_summary"), dict), shots_resp
        assert shots_resp["ui_probe_summary"].get("audit_passed") is True, shots_resp["ui_probe_summary"]
        resolved_shots = shots_resp.get("screenshots")
        assert isinstance(resolved_shots, list) and len(resolved_shots) == 2, shots_resp
        for rec_entry, abs_entry in zip(receipt_shots, resolved_shots, strict=True):
            assert abs_entry["viewport"] == rec_entry["viewport"]
            assert abs_entry["sha256"] == rec_entry["sha256"]
            assert abs_entry["bytes"] == rec_entry["bytes"]
            assert abs_entry["rel_path"] == rec_entry["rel_path"]
            # Sanitized bytes differ from raw dirty PNG (text chunks actually stripped!).
            assert abs_entry["sha256"] != raw_dirty_sha
            _assert_sanitized_persisted_png(
                Path(abs_entry["path"]),
                coco_home=harness.state_dir,
                expected_sha256=abs_entry["sha256"],
                expected_bytes=abs_entry["bytes"],
                forbidden_bytes=secret_marker.encode("utf-8"),
            )
    finally:
        harness.controller.close()


def test_r53_live_server_visual_qa_gate_reopen_polish_staleness_and_backward_compat(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    design_brief = _sample_design_brief(include_tokens=True)
    probe_cfg = {
        "server": {
            "argv": [sys.executable, "public/server.py"],
            "ready_path": "/api/health",
            "path": "/",
            "startup_timeout_seconds": 15,
        },
        "viewports": ["1440x900", "390x844"],
        "audit": True,
    }

    # --- Flow A: Project WITH `design_brief` (passing screenshots -> visual gate -> NEEDS_POLISH
    #             reopen -> stale PASS rejection -> fresh PASS unblock) ---
    ctrl_a = tmp_path / "ctrl-flow-a"
    ctrl_a.mkdir()
    harness_a = ControllerFixture(ctrl_a)
    try:
        p = _MultiNodeDelivery(
            harness_a,
            tmp_path / "repo-flow-a",
            scope="m15-r53-flow-a",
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
            review_ref=p.object("Leader reviewed Flow A oracle with design_brief."),
            oracle_id="oracle-v1",
            target_task_ids=["dev-core", "dev-ui"],
            design_brief=design_brief,
        )
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/server.py": LIVE_HTTP_SERVER_PY})

        # 1) Passing live-server `verification.local` persists sanitized PNG screenshots without leaks.
        v1 = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert v1["status"] == "PASSED", v1
        v1_id = v1["verification_id"]
        v1_receipt_shots = _assert_receipt_has_no_host_path_or_raw_screenshot_leaks(
            v1["ui_probe_result"], coco_home=harness_a.state_dir, tmp_path=tmp_path
        )
        assert [s["viewport"] for s in v1_receipt_shots] == ["1440x900", "390x844"]

        v1_shots = p.read("verification.screenshots")
        assert v1_shots["verification_id"] == v1_id, v1_shots
        assert isinstance(v1_shots.get("ui_probe_summary"), dict), v1_shots
        assert v1_shots["ui_probe_summary"].get("audit_passed") is True
        v1_paths = {}
        for rec_s, abs_s in zip(v1_receipt_shots, v1_shots["screenshots"], strict=True):
            assert abs_s["sha256"] == rec_s["sha256"] and abs_s["bytes"] == rec_s["bytes"]
            _assert_sanitized_persisted_png(
                Path(abs_s["path"]),
                coco_home=harness_a.state_dir,
                expected_sha256=abs_s["sha256"],
                expected_bytes=abs_s["bytes"],
            )
            v1_paths[abs_s["viewport"]] = abs_s["path"]

        # 2) BEFORE `review.record_visual`: `project.brief` recommends `RECORD_VISUAL_REVIEW`
        #    and `candidate.freeze_local` fails with `CANDIDATE_PHASE_INCOMPLETE`.
        brief_pre = p.read("project.brief")
        assert "RECORD_VISUAL_REVIEW" in _action_codes(brief_pre), brief_pre.get("next_actions")
        assert isinstance(brief_pre.get("visual_review_summary"), dict), brief_pre
        with pytest.raises(DeliveryError) as pre_freeze_err:
            p.write("candidate.freeze_local", candidate_id="cand-unreviewed", verification_id=v1_id)
        assert pre_freeze_err.value.code == "CANDIDATE_PHASE_INCOMPLETE", pre_freeze_err.value.as_dict()

        # 3) `review.record_visual(verdict="NEEDS_POLISH", findings=[...])` emits event and STILL blocks freeze.
        polish_finding = "Tighten top card spacing so primary controls align cleanly on 1440x900."
        vr_polish = p.write(
            "review.record_visual",
            verification_id=v1_id,
            verdict="NEEDS_POLISH",
            summary="Desktop spacing needs one bounded visual polish pass.",
            findings=[polish_finding],
            reviewer_id="leader-visual",
        )
        assert vr_polish.get("verdict") == "NEEDS_POLISH", vr_polish
        events = p.read("events.read", cursor=0, limit=200)
        assert any(ev.get("kind") == "review.visual_recorded" for ev in events), events

        with pytest.raises(DeliveryError) as polish_freeze_err:
            p.write("candidate.freeze_local", candidate_id="cand-needs-polish", verification_id=v1_id)
        assert polish_freeze_err.value.code == "CANDIDATE_PHASE_INCOMPLETE", polish_freeze_err.value.as_dict()

        # 4) `task.retry(..., reopen_completed_local=True)` preserves v1 screenshots + NEEDS_POLISH findings
        #    inside `task.context` -> `retry_context["ui_probe_feedback"]`!
        dev_ui_rec = p.get("dev-ui")
        p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=dev_ui_rec["revision"],
            reason="Apply visual polish from leader screenshot review.",
            reopen_completed_local=True,
        )
        reopen_attempt = p.dispatch("dev-ui")
        reopen_ctx = p.read("task.context", task_id="dev-ui", attempt_id=reopen_attempt["attempt_id"])
        retry_ctx = reopen_ctx.get("retry_context") or {}
        feedback = retry_ctx.get("ui_probe_feedback")
        assert isinstance(feedback, dict), f"Missing retry_context.ui_probe_feedback on reopen: {retry_ctx!r}"
        fb_shots = feedback.get("screenshots") or []
        assert len(fb_shots) == 2, feedback
        assert {s["viewport"]: s["path"] for s in fb_shots} == v1_paths, (fb_shots, v1_paths)
        assert polish_finding in _extract_feedback_findings(feedback), feedback

        # 5) Commit polished server -> v2 (`PASSED`, new verification_id & combined_tree) -> record `PASS` on v2.
        polished_server_v2 = LIVE_HTTP_SERVER_PY.replace("Managed Local Server", "Managed Local Server Polished")
        _complete_dispatched_git(p, "dev-ui", reopen_attempt, {"public/server.py": polished_server_v2})
        v2 = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert v2["status"] == "PASSED" and v2["verification_id"] != v1_id, v2
        assert v2["combined_tree"] != v1["combined_tree"]
        v2_id = v2["verification_id"]
        p.write(
            "review.record_visual",
            verification_id=v2_id,
            verdict="PASS",
            summary="Visual alignment looks clean on v2.",
            reviewer_id="leader-visual",
        )

        # 6) Reopen again -> v3 (`PASSED`, new verification_id & combined_tree).
        #    Older `PASS` bound to v2 MUST NOT allow freezing v3!
        dev_ui_v2 = p.get("dev-ui")
        p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=dev_ui_v2["revision"],
            reason="Refine heading typography for final pass.",
            reopen_completed_local=True,
        )
        v3_attempt = p.dispatch("dev-ui")
        polished_server_v3 = LIVE_HTTP_SERVER_PY.replace("Managed Local Server", "Managed Local Server Final")
        _complete_dispatched_git(p, "dev-ui", v3_attempt, {"public/server.py": polished_server_v3})
        v3 = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert v3["status"] == "PASSED" and v3["verification_id"] != v2_id, v3
        assert v3["combined_tree"] != v2["combined_tree"]
        v3_id = v3["verification_id"]

        with pytest.raises(DeliveryError) as stale_freeze_err:
            p.write("candidate.freeze_local", candidate_id="cand-stale-review", verification_id=v3_id)
        assert stale_freeze_err.value.code in {"EVIDENCE_STALE", "CANDIDATE_PHASE_INCOMPLETE"}, (
            stale_freeze_err.value.as_dict()
        )

        # 7) Recording `PASS` on CURRENT `v3_id` unblocks `candidate.freeze_local` cleanly!
        p.write(
            "review.record_visual",
            verification_id=v3_id,
            verdict="PASS",
            summary="Inspected final desktop and mobile screenshots; layout and contrast verified.",
            reviewer_id="leader-visual",
        )
        frozen = p.write("candidate.freeze_local", candidate_id="cand-v3-pass", verification_id=v3_id)
        assert frozen["candidate_id"] == "cand-v3-pass" and frozen["verification_id"] == v3_id, frozen
        brief_post = p.read("project.brief")
        assert "RECORD_VISUAL_REVIEW" not in _action_codes(brief_post), brief_post.get("next_actions")
    finally:
        harness_a.controller.close()

    # --- Flow B: Project WITHOUT `design_brief` -> 100% backward compatibility ---
    ctrl_b = tmp_path / "ctrl-flow-b"
    ctrl_b.mkdir()
    harness_b = ControllerFixture(ctrl_b)
    try:
        p_legacy = _MultiNodeDelivery(
            harness_b,
            tmp_path / "repo-flow-b",
            scope="m15-r53-legacy",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p_legacy.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p_legacy.register_oracle("t-test", oracle_id="oracle-legacy", target_task_ids=["dev-core", "dev-ui"])
        p_legacy.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p_legacy.produce_git("dev-ui", {"public/server.py": LIVE_HTTP_SERVER_PY})

        v_legacy = p_legacy.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert v_legacy["status"] == "PASSED", v_legacy
        frozen_legacy = p_legacy.write(
            "candidate.freeze_local",
            candidate_id="cand-legacy-ok",
            verification_id=v_legacy["verification_id"],
        )
        assert frozen_legacy["candidate_id"] == "cand-legacy-ok", frozen_legacy
    finally:
        harness_b.controller.close()

    # --- Flow C: FAILED `ui_probe` verification persists screenshots AND injects `ui_probe_feedback` on retry ---
    ctrl_c = tmp_path / "ctrl-flow-c"
    ctrl_c.mkdir()
    harness_c = ControllerFixture(ctrl_c)
    try:
        p_fail = _MultiNodeDelivery(
            harness_c,
            tmp_path / "repo-flow-c",
            scope="m15-r53-fail",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p_fail.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p_fail.register_oracle("t-test", oracle_id="oracle-fail", target_task_ids=["dev-core", "dev-ui"])
        p_fail.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        leaking_server_py = LIVE_HTTP_SERVER_PY.replace(
            "</form>",
            "</form><p id='leak-out'>Subtotal: undefined ([object Object])</p>",
        )
        p_fail.produce_git("dev-ui", {"public/server.py": leaking_server_py})

        v_fail = p_fail.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe=probe_cfg,
            wall_seconds=60,
        )
        assert v_fail["status"] == "FAILED", v_fail
        assert v_fail["failure_class"] == "VERIFICATION_UI_PROBE_FAILED", v_fail
        fail_receipt_shots = _assert_receipt_has_no_host_path_or_raw_screenshot_leaks(
            v_fail["ui_probe_result"], coco_home=harness_c.state_dir, tmp_path=tmp_path
        )
        assert [s["viewport"] for s in fail_receipt_shots] == ["1440x900", "390x844"]

        fail_shots = p_fail.read("verification.screenshots", verification_id=v_fail["verification_id"])
        assert fail_shots["verification_id"] == v_fail["verification_id"], fail_shots
        assert fail_shots["ui_probe_summary"].get("audit_passed") is False, fail_shots["ui_probe_summary"]
        assert any("H5_RENDER_LEAK" in issue for issue in (fail_shots["ui_probe_summary"].get("audit_issues") or [])), (
            fail_shots["ui_probe_summary"]
        )
        fail_paths = {}
        for rec_s, abs_s in zip(fail_receipt_shots, fail_shots["screenshots"], strict=True):
            _assert_sanitized_persisted_png(
                Path(abs_s["path"]),
                coco_home=harness_c.state_dir,
                expected_sha256=rec_s["sha256"],
                expected_bytes=rec_s["bytes"],
            )
            fail_paths[abs_s["viewport"]] = abs_s["path"]

        dev_ui_fail = p_fail.get("dev-ui")
        p_fail.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=dev_ui_fail["revision"],
            reason="Fix H5_RENDER_LEAK shown in failed ui_probe screenshots.",
        )
        retry_att = p_fail.dispatch("dev-ui")
        retry_ctx = p_fail.read("task.context", task_id="dev-ui", attempt_id=retry_att["attempt_id"]).get(
            "retry_context"
        ) or {}
        fail_fb = retry_ctx.get("ui_probe_feedback")
        assert isinstance(fail_fb, dict), f"Missing retry_context.ui_probe_feedback after failed ui_probe: {retry_ctx!r}"
        assert {s["viewport"]: s["path"] for s in (fail_fb.get("screenshots") or [])} == fail_paths, fail_fb
        assert any("H5_RENDER_LEAK" in issue for issue in (fail_fb.get("audit_issues") or [])), fail_fb
    finally:
        harness_c.controller.close()


# =============================================================================
# COCO-BETA-R54: Objective visual layout telemetry (V1–V6) & JS hygiene
# =============================================================================


def test_r54_collect_metrics_js_zero_raw_backslashes_and_node_syntax_check(tmp_path):
    js_source = ui_probe._COLLECT_METRICS_JS
    assert "\\" not in js_source, "_COLLECT_METRICS_JS must contain zero raw backslashes (embedded in Swift raw string)"
    for token in (
        "visual_telemetry",
        "V1_CTA_BELOW_FOLD",
        "V2_VISUAL_DOM_ORDER",
        "V3_COLUMN_IMBALANCE",
        "V4_CRAMPED_SCROLL_CLIP",
        "V5_REDUNDANT_CHOICE_AFFORDANCE",
        "V6_BORDER_NESTING",
    ):
        assert token in js_source, f"Expected M15 visual telemetry token {token!r} in _COLLECT_METRICS_JS"

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary required to run `node --check` on _COLLECT_METRICS_JS")
    js_file = tmp_path / "collect_metrics.js"
    js_file.write_text(js_source, encoding="utf-8")
    proc = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, timeout=15, check=False)
    assert proc.returncode == 0, f"`node --check` failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_r54_ui_probe_mobile_v2_visual_dom_order_blocks_strict_ergonomics(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    for label, html_doc in (
        ("grid_row_hoist", MOBILE_GRID_HOIST_HTML),
        ("flex_order_hoist", MOBILE_FLEX_ORDER_HTML),
    ):
        html_file = tmp_path / f"mobile-{label}.html"
        html_file.write_text(html_doc, encoding="utf-8")
        rc, res = ui_probe.run_probe([
            "--html",
            str(html_file),
            "--viewport",
            "390x844",
            "--audit",
            "--strict-ergonomics",
        ])
        assert rc == 0 and res["ok"] is True, (label, res)
        erg = (res.get("audit") or {}).get("ergonomics") or {}
        assert erg.get("applicable") is True, (label, erg)
        sig_ids = {s["id"] for s in (erg.get("signals") or [])}
        assert "V2_VISUAL_DOM_ORDER" in sig_ids, (label, erg)
        telemetry = erg.get("visual_telemetry")
        assert isinstance(telemetry, dict), (label, erg)
        assert telemetry.get("mobile_visual_dom_inverted") is True, (label, telemetry)
        assert res["audit_passed"] is False, (label, res)
        assert any("V2_VISUAL_DOM_ORDER" in issue for issue in (res.get("audit_issues") or [])), (label, res)


def test_r54_ui_probe_desktop_v1_v3_v4_v5_v6_advisory_telemetry_and_clean_workbench_pass(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    # 1) Desktop (`1440x900`) fixture hits ALL 5 advisory visual signals (`V1`, `V3`, `V4`, `V5`, `V6`)
    #    and populates `visual_telemetry`, while advisory signals alone do NOT cause false blocking.
    defect_file = tmp_path / "desktop-visual-defects.html"
    defect_file.write_text(DESKTOP_VISUAL_DEFECTS_HTML, encoding="utf-8")
    rc_def, res_def = ui_probe.run_probe([
        "--html",
        str(defect_file),
        "--viewport",
        "1440x900",
        "--audit",
        "--strict-ergonomics",
    ])
    assert rc_def == 0 and res_def["ok"] is True, res_def
    audit_def = res_def.get("audit") or {}
    erg_def = audit_def.get("ergonomics") or {}
    assert erg_def.get("applicable") is True, erg_def

    signals_by_id = {s["id"]: s for s in (erg_def.get("signals") or []) if isinstance(s, dict) and s.get("id")}
    missing_v = ADVISORY_V_SIGNAL_IDS - set(signals_by_id)
    assert not missing_v, f"Missing advisory visual signals {sorted(missing_v)}; got: {sorted(signals_by_id)}"
    for vid in ADVISORY_V_SIGNAL_IDS:
        sig = signals_by_id[vid]
        assert sig.get("severity") == "advisory", (vid, sig)
        assert isinstance(sig.get("message"), str) and sig["message"].strip(), (vid, sig)
        assert isinstance(sig.get("evidence_selector"), str) and sig["evidence_selector"].strip(), (vid, sig)

    warnings = audit_def.get("ergonomics_warnings") or []
    for vid in ADVISORY_V_SIGNAL_IDS:
        assert any(vid in w for w in warnings), (vid, warnings)

    telemetry = erg_def.get("visual_telemetry")
    assert isinstance(telemetry, dict), erg_def
    for key in (
        "cta_fold_overflow_px",
        "column_bottom_gap_px",
        "max_border_nesting",
        "distinct_font_sizes",
        "mobile_visual_dom_inverted",
    ):
        assert key in telemetry, (key, telemetry)
    assert telemetry["cta_fold_overflow_px"] > 4, telemetry
    assert telemetry["column_bottom_gap_px"] > 315, telemetry
    assert telemetry["max_border_nesting"] >= 4, telemetry
    assert isinstance(telemetry["distinct_font_sizes"], int) and telemetry["distinct_font_sizes"] >= 2, telemetry
    assert telemetry["mobile_visual_dom_inverted"] is False, telemetry

    # Advisory V1/V3/V4/V5/V6 signals alone do NOT trigger false blocking under `--strict-ergonomics`.
    assert res_def["audit_passed"] is True, res_def
    assert res_def["audit_issues"] == [], res_def

    # 2) Clean balanced workbench passes BOTH `1440x900` and `390x844` under `--strict-ergonomics`
    #    with ZERO `V1`–`V6` signals.
    clean_file = tmp_path / "clean-workbench.html"
    clean_file.write_text(CLEAN_WORKBENCH_HTML, encoding="utf-8")
    rc_ok, res_ok = ui_probe.run_probe([
        "--html",
        str(clean_file),
        "--viewports",
        "1440x900,390x844",
        "--audit",
        "--strict-ergonomics",
    ])
    assert rc_ok == 0 and res_ok["ok"] is True, res_ok
    assert res_ok["audit_passed"] is True, res_ok
    assert res_ok["audit_issues"] == [], res_ok

    viewports = res_ok.get("viewports") or []
    assert len(viewports) == 2, res_ok
    for vp in viewports:
        vp_erg = (vp.get("audit") or {}).get("ergonomics") or {}
        assert vp_erg.get("applicable") is True, vp_erg
        vp_sig_ids = {s["id"] for s in (vp_erg.get("signals") or []) if isinstance(s, dict)}
        assert not (vp_sig_ids & V_SIGNAL_IDS), (vp.get("viewport"), vp_erg)
        vp_tel = vp_erg.get("visual_telemetry")
        assert isinstance(vp_tel, dict), (vp.get("viewport"), vp_erg)
        assert vp_tel.get("mobile_visual_dom_inverted") is False, (vp.get("viewport"), vp_tel)
        assert (vp_tel.get("max_border_nesting") or 0) < 4, (vp.get("viewport"), vp_tel)


# =============================================================================
# COCO-BETA-R55: Exemplar-driven prompts, anti-handcuff boundary, skills & README
# =============================================================================


def test_r55_exemplar_prompts_anti_handcuff_boundary_and_architect_catalogue_injection(tmp_path):
    design_brief = _sample_design_brief(include_tokens=True)
    oracle_body = "# Reviewed Oracle\n\nAll behavioral contracts and API schemas are frozen."

    def _ctx(
        *,
        task_id: str,
        role: str,
        kind: str,
        owned_paths: list[str],
        delivery_mode: str = "quality",
        include_design_brief: bool = False,
        retry_context: dict | None = None,
    ) -> dict:
        inputs: dict = {
            "baseline_ref": "a" * 64,
            "baseline_content": "Build an interactive local workbench web app with live HTTP API.",
            "delivery_mode": delivery_mode,
        }
        if include_design_brief:
            inputs["oracle_design_brief"] = design_brief
        ctx: dict = {
            "schema_version": 1,
            "project_id": "m15-prompt",
            "run_id": "run-1",
            "task_id": task_id,
            "task_revision": 1,
            "task_brief_digest": "b" * 64,
            "attempt_id": f"att-{task_id}",
            "authority_epoch": 1,
            "goal": f"Execute {task_id}",
            "role": role,
            "workspace": str(tmp_path),
            "owned_paths": owned_paths,
            "inputs": inputs,
            "task_brief": {"kind": kind, "deliver_to": "local"},
        }
        if retry_context is not None:
            ctx["retry_context"] = retry_context
        return ctx

    # 1) `Oracle Design Brief:` renders between `Confirmed Baseline Requirements:` and `Reviewed Oracle:`.
    shot_desktop = str(tmp_path / "artifacts" / "ui-probe" / ("1" * 64 + ".png"))
    shot_mobile = str(tmp_path / "artifacts" / "ui-probe" / ("2" * 64 + ".png"))
    retry_finding = "Align primary CTA inside the 900px desktop fold and remove native radio rings from chips."
    retry_issue = "[390x844] V2_VISUAL_DOM_ORDER: Empty result preview hoisted above form"
    dev_retry_prompt = cli_harnesses._build_prompt(
        _ctx(
            task_id="t-dev-ui",
            role="develop",
            kind="change",
            owned_paths=["public"],
            delivery_mode="quality",
            include_design_brief=True,
            retry_context={
                "retry_reason": "Polish layout based on visual review.",
                "prior_attempt_id": "att-prev",
                "reopen_completed_local": True,
                "ui_probe_feedback": {
                    "verification_id": "v" * 64,
                    "audit_passed": False,
                    "audit_issues": [retry_issue],
                    "ergonomics_warnings": ["[1440x900] V1_CTA_BELOW_FOLD: CTA overflows by 48px"],
                    "visual_telemetry": {"cta_fold_overflow_px": 48},
                    "findings": [retry_finding],
                    "screenshots": [
                        {"viewport": "1440x900", "path": shot_desktop, "rel_path": "artifacts/ui-probe/" + "1" * 64 + ".png", "sha256": "1" * 64, "bytes": 4096},
                        {"viewport": "390x844", "path": shot_mobile, "rel_path": "artifacts/ui-probe/" + "2" * 64 + ".png", "sha256": "2" * 64, "bytes": 3072},
                    ],
                },
            },
        ),
        oracle_body,
    )
    assert "Confirmed Baseline Requirements:" in dev_retry_prompt
    assert "Oracle Design Brief:" in dev_retry_prompt, dev_retry_prompt
    assert "Reviewed Oracle:" in dev_retry_prompt
    idx_base = dev_retry_prompt.index("Confirmed Baseline Requirements:")
    idx_brief = dev_retry_prompt.index("Oracle Design Brief:")
    idx_oracle = dev_retry_prompt.index("Reviewed Oracle:")
    assert idx_base < idx_brief < idx_oracle, (idx_base, idx_brief, idx_oracle)

    for expected_piece in (
        "workbench",
        "Linear",
        "Vercel",
        design_brief["responsive_rule"],
        design_brief["anti_patterns"][0],
    ):
        assert expected_piece in dev_retry_prompt, (expected_piece, dev_retry_prompt)

    # 2) `Retry Visual Feedback:` renders persisted screenshot paths + findings + audit issues on UI retry.
    assert "Retry Visual Feedback:" in dev_retry_prompt, dev_retry_prompt
    assert shot_desktop in dev_retry_prompt and shot_mobile in dev_retry_prompt, dev_retry_prompt
    assert retry_finding in dev_retry_prompt, dev_retry_prompt
    assert retry_issue in dev_retry_prompt, dev_retry_prompt

    # UI `(develop, change, quality)` warns not to waste calls fighting sandbox loopback Playwright.
    assert re.search(r"(?i)playwright", dev_retry_prompt), dev_retry_prompt
    assert "ui_probe.server" in dev_retry_prompt, dev_retry_prompt

    # Omitting `oracle_design_brief` and `ui_probe_feedback` omits those sections cleanly.
    plain_prompt = cli_harnesses._build_prompt(
        _ctx(task_id="t-dev-core", role="develop", kind="change", owned_paths=["src/core"], delivery_mode="prototype"),
        oracle_body,
    )
    assert "Oracle Design Brief:" not in plain_prompt
    assert "Retry Visual Feedback:" not in plain_prompt

    # 3) `(test, analysis, quality)` injects design-reference catalogue summary + anti-handcuff boundary.
    oracle_q = cli_harnesses._build_prompt(
        _ctx(task_id="t-oracle", role="test", kind="analysis", owned_paths=[], delivery_mode="quality"),
        None,
    )
    assert "design_brief" in oracle_q and "layout_archetype" in oracle_q, oracle_q
    for archetype in ("workbench", "master_detail", "data_table"):
        assert archetype in oracle_q, (archetype, oracle_q)
    assert any(ex in oracle_q for ex in ("Linear", "Vercel", "Stripe", "Figma", "VS Code")), oracle_q
    assert '"craft"' in oracle_q or "craft" in oracle_q, oracle_q
    assert re.search(r"(?i)(do not|never|avoid|forbid).*(freeze|lock|handcuff|hardcode|brittle).*(layout|styling|visual|micro|sidebar|arrangement|control)", oracle_q), (
        f"Expected explicit anti-handcuff boundary in (test, analysis, quality) prompt:\n{oracle_q}"
    )

    # 4) `controller.architect.build_architect_prompt` includes catalogue & `design_brief` in `quality` mode.
    arch_q = architect.build_architect_prompt("Build a local interactive calculator workbench.", delivery_mode="quality")
    arch_p = architect.build_architect_prompt("Build a local interactive calculator workbench.", delivery_mode="prototype")
    assert "design_brief" in arch_q and "layout_archetype" in arch_q, arch_q
    for archetype in ("workbench", "master_detail", "settings_form"):
        assert archetype in arch_q, (archetype, arch_q)
    assert any(ex in arch_q for ex in ("Linear", "Vercel", "Stripe", "Figma", "VS Code")), arch_q
    assert arch_q != arch_p


def test_r55_skills_and_readme_m15_visual_qa_loop_low_wait_discipline_and_zero_overfitting():
    skills_dir = REPO_ROOT / "skills"
    skill_md = (skills_dir / "SKILL.md").read_text(encoding="utf-8")
    leader_md = (skills_dir / "roles" / "leader.md").read_text(encoding="utf-8")
    test_md = (skills_dir / "roles" / "test.md").read_text(encoding="utf-8")
    develop_md = (skills_dir / "roles" / "develop.md").read_text(encoding="utf-8")
    integrate_md = (skills_dir / "roles" / "integrate.md").read_text(encoding="utf-8")
    common_md = (skills_dir / "common.md").read_text(encoding="utf-8")
    readme_md = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    # 1) M15 core command & workflow tokens across SKILL.md, leader.md, and README.md.
    for name, content in (
        ("skills/SKILL.md", skill_md),
        ("skills/roles/leader.md", leader_md),
        ("README.md", readme_md),
    ):
        for token in ("design_brief", "verification.screenshots", "review.record_visual"):
            assert token in content, f"Expected M15 token {token!r} in {name}"

    # 2) Low-wait / zero-waste outer discipline in SKILL.md and leader.md.
    for name, content in (("skills/SKILL.md", skill_md), ("skills/roles/leader.md", leader_md)):
        assert re.search(r"(?i)(1\s*[s秒]|微等待|轮询|micro[- ]?wait|polling)", content), (
            f"Expected low-wait outer discipline (no 1s polling) in {name}"
        )
        assert re.search(r"(?i)(重复|手工|手动|redundant|manual).*coco-ui-probe|coco-ui-probe.*(重复|手工|手动|redundant)", content), (
            f"Expected prohibition against redundant manual coco-ui-probe after wave.advance in {name}"
        )

    # 3) Role-specific M15 guidance in test.md and develop.md.
    assert "design_brief" in test_md, "Expected design_brief guidance in skills/roles/test.md"
    assert "craft" in test_md and "behavior" in test_md, (
        "Expected behavior vs craft decision layering in skills/roles/test.md"
    )
    assert "design_brief" in develop_md, "Expected design_brief guidance in skills/roles/develop.md"
    assert re.search(r"(?i)(playwright|Retry Visual Feedback|verification\.screenshots|截图)", develop_md), (
        "Expected visual feedback / no sandbox Playwright guidance in skills/roles/develop.md"
    )

    # 4) Preserve critical M6–M14 anchors.
    for token in ("wave.advance", "delivery_mode", "design_decisions", "verification_plan", "candidate.freeze_local"):
        assert token in skill_md, f"Anchor {token!r} missing from skills/SKILL.md"
        assert token in leader_md, f"Anchor {token!r} missing from skills/roles/leader.md"

    # 5) Strictly ZERO demo-specific overfitting terms across ALL skills and README.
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
