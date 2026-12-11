"""Independent Test Oracle for CoCo M14 (Beta 11): COCO-BETA-R48 through COCO-BETA-R51.

EXPECTED_RED against frozen spec baseline `772a1d80d6361680db9bbcd204f2795ba6b09386`.
Derived strictly from `docs/specs/spike/world-knowledge-design-and-pruned-qa.md`
and public command, CLI, adapter, and UI probe contracts.

Uses real Controller SQLite stores, real Git repositories and worktrees, real
`LocalDelivery` daemons, real Node 22+ `node --test` isolated verifications,
real local Python stdlib `http.server` subprocesses, and real macOS Swift WebKit
`coco-ui-probe` offscreen rendering. No production files, docs, skills, or
existing tests are modified.

Covers:
1. COCO-BETA-R48 (`delivery_mode`, `design_decisions` & `verification_plan`):
   - `delivery_mode` defaults to `"quality"`, supports `"prototype"` via
     `project.register` `policy.delivery_mode` and `baseline.confirm` override
     without mutating frozen baseline object bytes, propagates to
     `project.status`, `project.brief`, and `task.context`, and rejects invalid
     values with `INPUT_INVALID`.
   - `extract_and_validate_workpacks`, `oracle.register`, and
     `oracle.apply_decomposition` validate optional `design_decisions` and
     `verification_plan`, enforce the Manhole-Cover rule (every adopted
     `design_decisions[i].id` covered by at least one `verification_plan` item),
     persist them on the frozen Oracle, and inject `oracle_design_decisions` and
     `oracle_verification_plan` into Develop & Test `task.context`.
2. COCO-BETA-R49 (World-knowledge craftsmanship prompts, role/mode rendering,
   anti-over-testing pruning, skills/README alignment & anti-overfitting):
   - `adapters.cli_harnesses._build_prompt` renders `Delivery Mode:`,
     `Adopted Design Decisions:`, `Verification Plan`, and mode/role-aware
     guidance across `(test, analysis)`, `(test, verification)`, and
     `(develop, change)`; `coco-architect decompose` supports `--mode quality|prototype`.
   - `skills/*` and `README.md` document M14 capabilities, preserve all M6-M13
     anchors, and contain zero project-specific overfitting terms.
3. COCO-BETA-R50 (Managed live-server `ui_probe.server` & objective HCI ergonomics audit):
   - Strict `ui_probe` input validation (`html` XOR `server`, argv/path/timeout/env
     guardrails, sensitive env key rejection, `strict_ergonomics` boolean).
   - Live stdlib `http.server` E2E execution via `verification.local` with host
     secret stripping, clean pass, failure/timeout handling, and zero orphan
     server processes (`os.kill(pid, 0)` raises `ProcessLookupError`).
   - Objective HCI ergonomics audit in `coco-ui-probe --audit`: clean interactive
     form passes, `H5_RENDER_LEAK` and `H2_OCCLUDED_CTA` deterministically hard-fail,
     anti-ergonomic scroll-back/blank-canvas/disabled-no-reason/unnamed-control
     page emits structured signals & warnings and fails under `--strict-ergonomics`
     / `ui_probe.strict_ergonomics=True`, and minimal pages stay exempt.
4. COCO-BETA-R51 (LPT critical-path priority dispatch & `wave.advance` stage timings):
   - `task.batch_dispatch` prioritizes heavier effort tiers (`ultra > high > medium > low`)
     and `develop/change` over lighter same-tier tasks.
   - `wave.advance` returns non-negative integer stage timings
     (`dispatch_ms`, `wait_ms`, `verify_ms`, `total_ms`), preserves them on
     idempotent replay, and surfaces `delivery_mode` in `project.brief`.
"""

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import pytest

import adapters.cli_harnesses as cli_harnesses
from cli.client import request as ipc_request
import controller.architect as architect
from controller.errors import DeliveryError
import controller.ui_probe as ui_probe
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    NODE_CORE_STUB,
    NODE_UI_GOOD,
    _MultiNodeDelivery,
    _render_workpacks_markdown,
    _sample_workpacks_payload,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    CLEAN_UI_CSS,
    CLEAN_UI_HTML,
    NODE_CORE_ONLY_TEST,
    NODE_CORE_UI_TEST,
    _extract_command_payload_strings,
    _make_executable,
    _make_wave_mock_codex,
    _read_jsonl,
    _write_five_tier_pool,
)
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Reusable M14 test fixtures & helpers (independent of production internals)
# ---------------------------------------------------------------------------


def _sample_design_decisions() -> list[dict]:
    return [
        {
            "id": "dd-zero-friction-defaults",
            "topic": "first_run_ergonomics",
            "decision": "Pre-fill representative valid sample inputs so first-time users can inspect a live calculation immediately.",
            "rationale": "Eliminates blank-canvas friction while keeping every field editable.",
            "satisfies_constraints": ["REQ-UI-01"],
            "reference": "Nielsen Norman Group — Recognition over Recall & Smart Defaults",
        },
        {
            "id": "dd-cta-end-of-flow",
            "topic": "action_placement",
            "decision": "Place the single filled primary CTA at the bottom of the input form within the initial desktop viewport.",
            "rationale": "Avoids scroll-back friction and establishes clear visual focus.",
            "satisfies_constraints": ["REQ-UI-02"],
        },
    ]


def _sample_verification_plan() -> list[dict]:
    return [
        {
            "id": "vp-core-totals",
            "outcome": "Weighted totals compute accurately across representative positive, zero, and decimal item sets.",
            "covers": ["REQ-CORE-01"],
            "layer": "unit",
            "prunes_redundant": "Prunes separate per-digit arithmetic micro-tests via one table-driven suite.",
        },
        {
            "id": "vp-api-composition",
            "outcome": "HTTP endpoint serves healthy status and composed summary payload.",
            "covers": ["REQ-API-01"],
            "layer": "integration",
        },
        {
            "id": "vp-ui-ergonomics",
            "outcome": "Interactive form renders pre-filled defaults and unoccluded bottom primary CTA cleanly across desktop and mobile.",
            "covers": ["dd-zero-friction-defaults", "dd-cta-end-of-flow", "REQ-UI-01"],
            "layer": "browser",
            "prunes_redundant": "Prunes duplicate static-markup text checks already verified by live WebKit render audit.",
        },
        {
            "id": "vp-owner-review",
            "outcome": "Human owner confirms visual polish and responsive spacing.",
            "covers": ["REQ-UI-02"],
            "layer": "manual",
        },
    ]


CLEAN_INTERACTIVE_FORM_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Workspace Estimator</title>
  <style>
    :root {
      --bg-page: #f8fafc;
      --bg-card: #ffffff;
      --text-main: #0f172a;
      --text-muted: #475569;
      --accent: #1d4ed8;
      --border: #cbd5e1;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0;
      background: var(--bg-page);
      color: var(--text-main);
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
      font-size: 16px;
      line-height: 1.5;
    }
    main {
      max-width: 680px;
      margin: 24px auto;
      padding: 24px;
      background: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: 12px;
    }
    h1 { margin: 0 0 8px 0; font-size: 24px; }
    p.lead { margin: 0 0 20px 0; color: var(--text-muted); }
    .field { margin-bottom: 14px; }
    label { display: block; font-weight: 600; margin-bottom: 6px; }
    input[type="text"] {
      width: 100%;
      min-height: 38px;
      padding: 8px 12px;
      border: 1px solid var(--border);
      border-radius: 8px;
      background: #ffffff;
      color: var(--text-main);
      font-size: 15px;
    }
    .actions { margin-top: 20px; display: flex; align-items: center; gap: 12px; }
    button#submit-btn {
      min-width: 140px;
      min-height: 44px;
      padding: 10px 22px;
      background: var(--accent);
      color: #ffffff;
      border: 0;
      border-radius: 8px;
      font-size: 15px;
      font-weight: 600;
      cursor: pointer;
    }
  </style>
</head>
<body>
  <main>
    <h1>Workspace Estimator</h1>
    <p class="lead">Review pre-filled sample inputs and compute totals locally in one click.</p>
    <form id="estimator-form">
      <div class="field">
        <label for="f-item">Item Label</label>
        <input id="f-item" type="text" value="Standard Compute Pack" placeholder="Enter item label">
      </div>
      <div class="field">
        <label for="f-qty">Quantity</label>
        <input id="f-qty" type="text" value="4" placeholder="Enter quantity">
      </div>
      <div class="field">
        <label for="f-unit">Unit Cost</label>
        <input id="f-unit" type="text" value="25.00" placeholder="Enter unit cost">
      </div>
      <div class="field">
        <label for="f-note">Reference Note</label>
        <input id="f-note" type="text" value="Quarterly baseline check" placeholder="Optional note">
      </div>
      <div class="actions">
        <button id="submit-btn" type="button">Calculate Estimate</button>
      </div>
    </form>
  </main>
</body>
</html>
"""

RENDER_LEAK_HTML = CLEAN_INTERACTIVE_FORM_HTML.replace(
    "</form>",
    "</form>\n    <p id='leak-summary'>Computed subtotal: undefined (payload: [object Object])</p>",
)

OCCLUDED_CTA_HTML = CLEAN_INTERACTIVE_FORM_HTML.replace(
    "</body>",
    (
        "  <div id='blocking-overlay' style='position:fixed;inset:0;background:rgba(15,23,42,0.92);"
        "z-index:9999;pointer-events:auto;display:flex;align-items:center;justify-content:center;"
        "color:#ffffff;font-size:18px;font-weight:600;'>Blocking Overlay Banner</div>\n"
        "</body>"
    ),
)

ANTI_ERGONOMIC_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Anti-Ergonomic Form</title>
  <style>
    :root {
      --bg-page: #f8fafc;
      --text-main: #0f172a;
      --accent: #2563eb;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0;
      background: var(--bg-page);
      color: var(--text-main);
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    }
    header { padding: 16px 24px; background: #ffffff; border-bottom: 1px solid #cbd5e1; }
    button#top-cta, button#top-cta:disabled {
      min-width: 140px;
      min-height: 44px;
      padding: 10px 24px;
      background: var(--accent);
      color: #ffffff;
      border: 0;
      border-radius: 8px;
      font-size: 15px;
      font-weight: 600;
      opacity: 0.95;
    }
    main { max-width: 720px; padding: 24px; }
    textarea {
      display: block;
      width: 100%;
      height: 280px;
      margin: 24px 0;
      padding: 10px;
      border: 1px solid #94a3b8;
      background: #ffffff;
      color: var(--text-main);
    }
  </style>
</head>
<body>
  <header>
    <button id="top-cta" type="button" disabled>Submit All Inputs</button>
  </header>
  <main>
    <h1>Long Blank Form</h1>
    <textarea id="ta-1"></textarea>
    <textarea id="ta-2"></textarea>
    <textarea id="ta-3"></textarea>
    <textarea id="ta-4"></textarea>
  </main>
</body>
</html>
"""

LIVE_HTTP_SERVER_PY = '''import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import socketserver


class _FastHTTPServer(HTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CoCo Managed Server UI</title>
  <style>
    :root {
      --bg: #f8fafc;
      --fg: #0f172a;
      --accent: #1d4ed8;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0; padding: 0;
      background: var(--bg);
      color: var(--fg);
      font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    }
    main { max-width: 640px; margin: 20px auto; padding: 20px; background: #ffffff; border-radius: 10px; }
    .field { margin-bottom: 12px; }
    label { display: block; font-weight: 600; margin-bottom: 4px; }
    input { width: 100%; min-height: 36px; padding: 8px; border: 1px solid #cbd5e1; border-radius: 6px; }
    button {
      margin-top: 12px; min-height: 44px; padding: 10px 20px;
      background: var(--accent); color: #ffffff; border: 0; border-radius: 8px; font-weight: 600;
    }
  </style>
</head>
<body data-pid="__PID__" data-env-clean="__ENV_CLEAN__" data-custom-tag="__CUSTOM_TAG__">
  <main>
    <h1>Managed Local Server</h1>
    <p>Live HTTP response rendered cleanly across desktop and mobile viewports.</p>
    <form>
      <div class="field"><label for="a">Alpha</label><input id="a" type="text" value="10"></div>
      <div class="field"><label for="b">Beta</label><input id="b" type="text" value="20"></div>
      <div class="field"><label for="c">Gamma</label><input id="c" type="text" value="30"></div>
      <button id="run-btn" type="button">Run Check</button>
    </form>
  </main>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path == "/api/health":
            body = json.dumps({"status": "ok"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/":
            leaked = bool(os.environ.get("OPENAI_API_KEY") or os.environ.get("COCO_TOKEN"))
            tag = html.escape(os.environ.get("COCO_M14_TAG", ""))
            rendered = (
                HTML_TEMPLATE
                .replace("__PID__", str(os.getpid()))
                .replace("__ENV_CLEAN__", "0" if leaked else "1")
                .replace("__CUSTOM_TAG__", tag)
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(rendered)))
            self.end_headers()
            self.wfile.write(rendered)
            return
        self.send_response(404)
        self.end_headers()


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ["PORT"])
    _FastHTTPServer((host, port), Handler).serve_forever()
'''

HANGING_503_SERVER_PY = """from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import socketserver


class _FastHTTPServer(HTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        self.send_response(503)
        self.end_headers()
        self.wfile.write(b"not ready")


if __name__ == "__main__":
    pid_file = os.environ.get("COCO_TEST_PID_FILE")
    if pid_file:
        Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ["PORT"])
    _FastHTTPServer((host, port), Handler).serve_forever()
"""

CRASHING_SERVER_PY = """import sys
sys.stderr.write("intentional server startup crash in public/server.py\\n")
raise SystemExit(1)
"""


def _extract_eval_result(probe_result: dict) -> str | None:
    if isinstance(probe_result.get("eval_result"), str):
        return probe_result["eval_result"]
    for vp in probe_result.get("viewports") or []:
        if isinstance(vp, dict) and isinstance(vp.get("eval_result"), str):
            return vp["eval_result"]
    return None


def _assert_process_dead(pid: int, *, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            pytest.fail(f"Process {pid} still appears alive (PermissionError)")
        time.sleep(0.05)
    pytest.fail(f"Orphan server process {pid} is still alive after probe exit")


def _register_and_confirm(
    harness: ControllerFixture,
    repo: Path,
    *,
    scope: str,
    policy: dict,
    baseline: dict,
    confirm_extra: dict | None = None,
) -> tuple[dict, dict, dict]:
    """Register project, confirm baseline, commit single analysis task, start & dispatch it."""
    harness.write(
        "project.register",
        scope,
        caller=harness.operator,
        expected_absent=True,
        repository_id=f"local-{scope}",
        name=f"M14 {scope}",
        target_branch="main",
        workspace=str(repo),
        policy=policy,
    )
    confirm_payload = {
        "expected_revision": 0,
        "baseline": baseline,
        "raw_message": f"Approve baseline for {scope}.",
        "actor_id": "owner",
        **(confirm_extra or {}),
    }
    harness.write("baseline.confirm", scope, **confirm_payload)
    status = harness.query("project.status", scope)
    brief = harness.query("project.brief", scope)
    baseline_ref = status["project"]["baseline_ref"]
    harness.write(
        "plan.commit",
        scope,
        expected_revision=0,
        baseline_ref=baseline_ref,
        tasks=[task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"}],
    )
    harness.write("run.start", scope, expected_revision=0)
    att = harness.write(
        "task.dispatch",
        scope,
        task_id="t-oracle",
        expected_revision=1,
        config_groups=["g"],
        invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
    )["result"]["attempt"]
    ctx = harness.query("task.context", scope, task_id="t-oracle", attempt_id=att["attempt_id"])
    return status, brief, ctx


# =============================================================================
# COCO-BETA-R48: delivery_mode + Manhole-Cover design_decisions & verification_plan
# =============================================================================


def test_r48_delivery_mode_resolution_persistence_propagation_and_validation(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        harness.observe_native()
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        commit_files(repo, {"README.md": "# M14 Delivery Mode Fixture\n"})

        # 1) `command.contract` exposes optional string `delivery_mode` on `baseline.confirm`.
        confirm_contract = harness.query("command.contract", "authority", command="baseline.confirm")
        assert "delivery_mode" in confirm_contract["optional_fields"], confirm_contract
        assert confirm_contract["fields"]["delivery_mode"]["type"] == "string", confirm_contract["fields"]

        shared_baseline = {"requirements": ["REQ-M14-1: Deliver reliable local calculation tool."]}

        # 2) Default project (no policy delivery_mode, no confirm override) -> `"quality"` everywhere.
        st_def, br_def, ctx_def = _register_and_confirm(
            harness, repo, scope="m14-mode-default", policy={}, baseline=shared_baseline
        )
        assert st_def["project"].get("delivery_mode") == "quality", st_def["project"]
        assert br_def["project_summary"].get("delivery_mode") == "quality", br_def["project_summary"]
        assert (ctx_def.get("inputs") or {}).get("delivery_mode") == "quality", ctx_def.get("inputs")
        default_baseline_ref = st_def["project"]["baseline_ref"]
        default_baseline_bytes = harness.query(
            "object.get", "m14-mode-default", object_ref=default_baseline_ref
        )["content"]

        # 3) `project.register` `policy={"delivery_mode": "prototype"}` persists `"prototype"`.
        st_pol, br_pol, ctx_pol = _register_and_confirm(
            harness,
            repo,
            scope="m14-mode-policy-proto",
            policy={"delivery_mode": "prototype"},
            baseline=shared_baseline,
        )
        assert st_pol["project"].get("delivery_mode") == "prototype", st_pol["project"]
        assert br_pol["project_summary"].get("delivery_mode") == "prototype", br_pol["project_summary"]
        assert (ctx_pol.get("inputs") or {}).get("delivery_mode") == "prototype", ctx_pol.get("inputs")

        # 4) `baseline.confirm(..., delivery_mode="quality")` overrides policy `"prototype"`
        #    WITHOUT altering frozen baseline object bytes.
        st_ovq, br_ovq, ctx_ovq = _register_and_confirm(
            harness,
            repo,
            scope="m14-mode-override-quality",
            policy={"delivery_mode": "prototype"},
            baseline=shared_baseline,
            confirm_extra={"delivery_mode": "quality"},
        )
        assert st_ovq["project"].get("delivery_mode") == "quality", st_ovq["project"]
        assert br_ovq["project_summary"].get("delivery_mode") == "quality", br_ovq["project_summary"]
        assert (ctx_ovq.get("inputs") or {}).get("delivery_mode") == "quality", ctx_ovq.get("inputs")
        assert st_ovq["project"]["baseline_ref"] == default_baseline_ref, (
            "baseline.confirm delivery_mode must NOT alter frozen baseline object bytes/digest"
        )
        ovq_baseline_bytes = harness.query(
            "object.get", "m14-mode-override-quality", object_ref=st_ovq["project"]["baseline_ref"]
        )["content"]
        assert ovq_baseline_bytes == default_baseline_bytes

        # 5) Default policy + `baseline.confirm(..., delivery_mode="prototype")` -> `"prototype"`.
        st_ovp, br_ovp, ctx_ovp = _register_and_confirm(
            harness,
            repo,
            scope="m14-mode-override-proto",
            policy={},
            baseline=shared_baseline,
            confirm_extra={"delivery_mode": "prototype"},
        )
        assert st_ovp["project"].get("delivery_mode") == "prototype", st_ovp["project"]
        assert br_ovp["project_summary"].get("delivery_mode") == "prototype", br_ovp["project_summary"]
        assert (ctx_ovp.get("inputs") or {}).get("delivery_mode") == "prototype", ctx_ovp.get("inputs")
        assert st_ovp["project"]["baseline_ref"] == default_baseline_ref

        # 6) Invalid `delivery_mode` on `project.register` -> INPUT_INVALID at `/policy/delivery_mode`.
        for idx, bad_val in enumerate(("fast", "", "QUALITY", 123, True, None)):
            with pytest.raises(DeliveryError) as reg_err:
                harness.write(
                    "project.register",
                    f"m14-bad-reg-{idx}",
                    caller=harness.operator,
                    expected_absent=True,
                    repository_id=f"local-bad-reg-{idx}",
                    name="Bad Mode Register",
                    target_branch="main",
                    workspace=str(repo),
                    policy={"delivery_mode": bad_val},
                )
            assert reg_err.value.code == "INPUT_INVALID", (bad_val, reg_err.value.as_dict())
            assert reg_err.value.details.get("field_path") == "/policy/delivery_mode", (
                bad_val,
                reg_err.value.as_dict(),
            )

        # 7) Invalid `delivery_mode` on `baseline.confirm` -> INPUT_INVALID at `/delivery_mode`.
        harness.write(
            "project.register",
            "m14-bad-confirm",
            caller=harness.operator,
            expected_absent=True,
            repository_id="local-bad-confirm",
            name="Bad Mode Confirm",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        for bad_val in ("fast", "", "PROTOTYPE", 123, True):
            with pytest.raises(DeliveryError) as conf_err:
                harness.write(
                    "baseline.confirm",
                    "m14-bad-confirm",
                    expected_revision=0,
                    baseline=shared_baseline,
                    raw_message="Attempt invalid delivery_mode.",
                    actor_id="owner",
                    delivery_mode=bad_val,
                )
            assert conf_err.value.code == "INPUT_INVALID", (bad_val, conf_err.value.as_dict())
            assert conf_err.value.details.get("field_path") == "/delivery_mode", (
                bad_val,
                conf_err.value.as_dict(),
            )
    finally:
        harness.controller.close()


def test_r48_architect_design_decisions_and_verification_plan_manhole_validation():
    # 1) Backward compatibility: omitting `design_decisions` and `verification_plan` remains valid.
    legacy = _sample_workpacks_payload()
    validated_legacy = architect.extract_and_validate_workpacks(legacy)
    assert validated_legacy["intent_decisions"] == legacy["intent_decisions"]
    assert len(validated_legacy["tasks"]) == 4

    # 2) Valid `design_decisions` + `verification_plan` covering every design decision ID
    #    accepted from both dict and fenced `coco-workpacks` Markdown.
    enriched = deepcopy(legacy)
    enriched["design_decisions"] = _sample_design_decisions()
    enriched["verification_plan"] = _sample_verification_plan()

    validated_dict = architect.extract_and_validate_workpacks(enriched)
    assert validated_dict.get("design_decisions") == enriched["design_decisions"], validated_dict
    assert validated_dict.get("verification_plan") == enriched["verification_plan"], validated_dict

    validated_md = architect.extract_and_validate_workpacks(_render_workpacks_markdown(enriched))
    assert validated_md.get("design_decisions") == enriched["design_decisions"], validated_md
    assert validated_md.get("verification_plan") == enriched["verification_plan"], validated_md

    # 3) Negative contract checks + Manhole-Cover coverage rule (`INPUT_INVALID`).
    def _case(mutate):
        candidate = deepcopy(enriched)
        mutate(candidate)
        return candidate

    bad_cases = [
        (
            "duplicate_design_id",
            _case(lambda d: d["design_decisions"].append(deepcopy(d["design_decisions"][0]))),
        ),
        (
            "duplicate_verification_id",
            _case(lambda d: d["verification_plan"].append(deepcopy(d["verification_plan"][0]))),
        ),
        (
            "blank_rationale",
            _case(lambda d: d["design_decisions"][0].__setitem__("rationale", "   ")),
        ),
        (
            "missing_rationale",
            _case(lambda d: d["design_decisions"][0].pop("rationale")),
        ),
        (
            "blank_outcome",
            _case(lambda d: d["verification_plan"][0].__setitem__("outcome", "")),
        ),
        (
            "missing_outcome",
            _case(lambda d: d["verification_plan"][0].pop("outcome")),
        ),
        (
            "empty_satisfies_constraints",
            _case(lambda d: d["design_decisions"][0].__setitem__("satisfies_constraints", [])),
        ),
        (
            "empty_covers",
            _case(lambda d: d["verification_plan"][0].__setitem__("covers", [])),
        ),
        (
            "invalid_layer",
            _case(lambda d: d["verification_plan"][0].__setitem__("layer", "e2e")),
        ),
        (
            "unknown_design_key",
            _case(lambda d: d["design_decisions"][0].__setitem__("extra_field", "nope")),
        ),
        (
            "unknown_verification_key",
            _case(lambda d: d["verification_plan"][0].__setitem__("extra_field", "nope")),
        ),
        (
            "manhole_uncovered_design_decision",
            _case(
                lambda d: d["design_decisions"].append({
                    "id": "dd-uncovered-orphan",
                    "topic": "spacing",
                    "decision": "Maintain 16px grid rhythm.",
                    "rationale": "Improves scanability.",
                    "satisfies_constraints": ["REQ-UI-03"],
                })
            ),
        ),
    ]
    for label, bad_payload in bad_cases:
        with pytest.raises(DeliveryError) as exc_info:
            architect.extract_and_validate_workpacks(bad_payload)
        assert exc_info.value.code == "INPUT_INVALID", (label, exc_info.value.as_dict())
        assert "/design_decisions" not in (exc_info.value.details.get("unknown_fields") or []), (
            label,
            exc_info.value.as_dict(),
        )
        assert "/verification_plan" not in (exc_info.value.details.get("unknown_fields") or []), (
            label,
            exc_info.value.as_dict(),
        )


def test_r48_oracle_register_and_apply_decomposition_persist_and_inject_context(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        # 1) Command contracts expose optional `design_decisions` and `verification_plan`.
        for cmd_name in ("oracle.register", "oracle.draft", "oracle.apply_decomposition"):
            contract = harness.query("command.contract", "authority", command=cmd_name)
            assert {"design_decisions", "verification_plan"} <= set(contract["optional_fields"]), (
                cmd_name,
                contract,
            )

        decisions = _sample_design_decisions()
        plan = _sample_verification_plan()

        # 2) Direct `oracle.register` path: Manhole-Cover rejection + persistence + Develop & Test context injection.
        p_direct = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-direct",
            scope="m14-r48-direct",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        content_ref, _ = p_direct.produce_object("t-oracle", "# Oracle Spec\n\nWeighted totals and UI defaults.\n")
        author = p_direct.get("t-oracle")
        review_ref = p_direct.object("Leader reviewed direct oracle.")

        # Uncovered design decision rejected by `oracle.register` with `INPUT_INVALID`.
        uncovered_decisions = deepcopy(decisions) + [
            {
                "id": "dd-unverified",
                "topic": "empty_state",
                "decision": "Show preview skeleton in empty state.",
                "rationale": "Clarifies expected output format.",
                "satisfies_constraints": ["REQ-UI-04"],
            }
        ]
        with pytest.raises(DeliveryError) as uncovered_err:
            p_direct.write(
                "oracle.register",
                task_id="t-oracle",
                expected_revision=author["task_revision"],
                author_attempt_id=author["current_attempt_id"],
                content_ref=content_ref,
                review_ref=review_ref,
                oracle_id="oracle-bad",
                target_task_ids=["t-test", "dev-core"],
                design_decisions=uncovered_decisions,
                verification_plan=plan,
            )
        assert uncovered_err.value.code == "INPUT_INVALID", uncovered_err.value.as_dict()

        # Valid covered registration persists on frozen oracle and injects into BOTH `t-test` and `dev-core`.
        p_direct.write(
            "oracle.register",
            task_id="t-oracle",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id="oracle-v1",
            target_task_ids=["t-test", "dev-core"],
            design_decisions=decisions,
            verification_plan=plan,
        )
        details = p_direct.read("project.brief", include_details=True)["details"]
        oracles = {row["oracle_id"]: row for row in details["oracles"]}
        assert oracles["oracle-v1"].get("design_decisions") == decisions, oracles["oracle-v1"]
        assert oracles["oracle-v1"].get("verification_plan") == plan, oracles["oracle-v1"]

        for tid in ("t-test", "dev-core"):
            att = p_direct.dispatch(tid)
            ctx = p_direct.read("task.context", task_id=tid, attempt_id=att["attempt_id"])
            inputs = ctx.get("inputs") or {}
            assert inputs.get("oracle_design_decisions") == decisions, (tid, inputs)
            assert inputs.get("oracle_verification_plan") == plan, (tid, inputs)

        # 3) `oracle.apply_decomposition` path: auto-extracts from embedded `coco-workpacks`,
        #    rejects Manhole-Cover violation atomically, and injects into decomposed child tasks.
        ctrl_decomp = tmp_path / "ctrl-decomp"
        ctrl_decomp.mkdir()
        harness2 = ControllerFixture(ctrl_decomp)
        try:
            p_decomp = _MultiNodeDelivery(
                harness2,
                tmp_path / "repo-decomp",
                scope="m14-r48-decomp",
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
            wp["design_decisions"] = decisions
            wp["verification_plan"] = plan
            decomp_content_ref, _ = p_decomp.produce_object("t-oracle", _render_workpacks_markdown(wp))
            decomp_author = p_decomp.get("t-oracle")
            decomp_review_ref = p_decomp.object("Leader reviewed decomposed workpacks.")

            # Explicit bad workpacks with uncovered design decision must fail closed with zero partial mutation.
            bad_wp = deepcopy(wp)
            bad_wp["design_decisions"].append({
                "id": "dd-missing-test",
                "topic": "density",
                "decision": "Keep forms compact.",
                "rationale": "Reduces vertical scrolling.",
                "satisfies_constraints": ["REQ-UI-05"],
            })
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
                    raw_message="Reject uncovered design decision.",
                    workpacks=bad_wp,
                )
            assert bad_decomp_err.value.code == "INPUT_INVALID", bad_decomp_err.value.as_dict()
            assert p_decomp.get("t-oracle")["state"] == "OUTPUT_READY"
            assert len(p_decomp.read("project.status")["tasks"]) == 1

            # Omitting `design_decisions` / `verification_plan` from payload auto-extracts from `coco-workpacks`.
            p_decomp.write(
                "oracle.apply_decomposition",
                task_id="t-oracle",
                expected_revision=decomp_author["task_revision"],
                author_attempt_id=decomp_author["current_attempt_id"],
                oracle_id="oracle-v1",
                content_ref=decomp_content_ref,
                review_ref=decomp_review_ref,
                actor_id="owner",
                raw_message="Approve decomposed workpacks with design decisions.",
            )
            decomp_oracles = {
                row["oracle_id"]: row
                for row in p_decomp.read("project.brief", include_details=True)["details"]["oracles"]
            }
            assert decomp_oracles["oracle-v1"].get("design_decisions") == decisions, decomp_oracles["oracle-v1"]
            assert decomp_oracles["oracle-v1"].get("verification_plan") == plan, decomp_oracles["oracle-v1"]

            for child_tid in ("t-test", "t-dev-core"):
                child_att = p_decomp.dispatch(child_tid)
                child_ctx = p_decomp.read("task.context", task_id=child_tid, attempt_id=child_att["attempt_id"])
                child_inputs = child_ctx.get("inputs") or {}
                assert child_inputs.get("oracle_design_decisions") == decisions, (child_tid, child_inputs)
                assert child_inputs.get("oracle_verification_plan") == plan, (child_tid, child_inputs)
        finally:
            harness2.controller.close()
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R49: World-knowledge prompts, pruning, CLI --mode, skills & README
# =============================================================================


def test_r49_build_prompt_mode_role_aware_rendering_and_architect_mode_cli(tmp_path):
    decisions = _sample_design_decisions()
    plan = _sample_verification_plan()
    oracle_body = "# Reviewed Oracle\n\nAll weighted totals and HTTP endpoints follow exact contracts."

    def _ctx(
        *,
        task_id: str,
        role: str,
        kind: str,
        owned_paths: list[str],
        delivery_mode: str,
        include_oracle_plans: bool = False,
    ) -> dict:
        inputs = {
            "baseline_ref": "a" * 64,
            "baseline_content": "Build an interactive local calculator web app with HTTP API.",
            "delivery_mode": delivery_mode,
        }
        if include_oracle_plans:
            inputs["oracle_design_decisions"] = decisions
            inputs["oracle_verification_plan"] = plan
        return {
            "schema_version": 1,
            "project_id": "m14-prompt",
            "run_id": "run-1",
            "task_id": task_id,
            "task_revision": 1,
            "task_brief_digest": "b" * 64,
            "attempt_id": f"att-{task_id}-{delivery_mode}",
            "authority_epoch": 1,
            "goal": f"Execute {task_id}",
            "role": role,
            "workspace": str(tmp_path),
            "owned_paths": owned_paths,
            "inputs": inputs,
            "task_brief": {"kind": kind, "deliver_to": "local"},
        }

    # 1) Section order & structured rendering (`Confirmed Baseline Requirements:` -> `Delivery Mode:`
    #    -> `Adopted Design Decisions:` & `Verification Plan` -> `Reviewed Oracle:`).
    dev_q_prompt = cli_harnesses._build_prompt(
        _ctx(
            task_id="t-dev-ui",
            role="develop",
            kind="change",
            owned_paths=["public"],
            delivery_mode="quality",
            include_oracle_plans=True,
        ),
        oracle_body,
    )
    assert "Confirmed Baseline Requirements:" in dev_q_prompt
    assert "Delivery Mode: quality" in dev_q_prompt
    assert "Adopted Design Decisions:" in dev_q_prompt
    assert "Verification Plan" in dev_q_prompt
    assert "Reviewed Oracle:" in dev_q_prompt
    idx_base = dev_q_prompt.index("Confirmed Baseline Requirements:")
    idx_mode = dev_q_prompt.index("Delivery Mode: quality")
    idx_dd = dev_q_prompt.index("Adopted Design Decisions:")
    idx_vp = dev_q_prompt.index("Verification Plan")
    idx_oracle = dev_q_prompt.index("Reviewed Oracle:")
    assert idx_base < idx_mode < idx_dd < idx_oracle, (idx_base, idx_mode, idx_dd, idx_oracle)
    assert idx_mode < idx_vp < idx_oracle, (idx_mode, idx_vp, idx_oracle)
    # Content of design decisions and verification plan rendered cleanly.
    assert "dd-zero-friction-defaults" in dev_q_prompt and "vp-ui-ergonomics" in dev_q_prompt

    # Omitting design_decisions / verification_plan omits those headers cleanly.
    dev_plain = cli_harnesses._build_prompt(
        _ctx(
            task_id="t-dev-core",
            role="develop",
            kind="change",
            owned_paths=["src/core"],
            delivery_mode="prototype",
            include_oracle_plans=False,
        ),
        oracle_body,
    )
    assert "Delivery Mode: prototype" in dev_plain
    assert "Adopted Design Decisions:" not in dev_plain
    assert "Verification Plan (Pruned & Traceable):" not in dev_plain

    # 2) `(test, analysis)` in `quality` mode: world-knowledge, `design_decisions`, `verification_plan`,
    #    HCI ergonomics (zero-friction defaults, no scroll-back / CTA at end of flow, live `ui_probe.server`),
    #    and active test-pruning discipline.
    oracle_q = cli_harnesses._build_prompt(
        _ctx(task_id="t-oracle", role="test", kind="analysis", owned_paths=[], delivery_mode="quality"),
        None,
    )
    assert "Delivery Mode: quality" in oracle_q, oracle_q
    assert "design_decisions" in oracle_q and "verification_plan" in oracle_q, oracle_q
    assert re.search(r"(?i)(default|sample|preset|zero[- ]friction)", oracle_q), oracle_q
    assert re.search(r"(?i)(scroll[- ]?back|end of|input path|sticky)", oracle_q), oracle_q
    assert "ui_probe.server" in oracle_q or re.search(r"(?i)file://.*downgrade|live.*server", oracle_q), oracle_q
    assert re.search(r"(?i)(table[- ]driven|parametr|prune|pruning|redundant)", oracle_q), oracle_q

    # 3) `(test, analysis)` in `prototype` mode: minimal spec-compliant choices, no extra unrequested design constraints.
    oracle_p = cli_harnesses._build_prompt(
        _ctx(task_id="t-oracle", role="test", kind="analysis", owned_paths=[], delivery_mode="prototype"),
        None,
    )
    assert "Delivery Mode: prototype" in oracle_p, oracle_p
    assert re.search(r"(?i)(minimal|lean|simplest|explicit)", oracle_p), oracle_p
    assert oracle_p != oracle_q

    # 4) `(test, verification)` (`t-test`): anti-over-testing / table-driven pruning + Verification Plan traceability.
    test_q = cli_harnesses._build_prompt(
        _ctx(
            task_id="t-test",
            role="test",
            kind="verification",
            owned_paths=["tests"],
            delivery_mode="quality",
            include_oracle_plans=True,
        ),
        oracle_body,
    )
    assert re.search(r"(?i)(table[- ]driven|parametr|prune|pruning|over[- ]?test|redundant)", test_q), test_q
    assert re.search(r"(?i)(verification[_ ]plan|1:1|traceab)", test_q), test_q

    # 5) `(develop, change)` craftsmanship in `quality` vs lean spec compliance in `prototype`.
    assert re.search(r"(?i)(adopted design decisions|design[_ ]decisions|ergonomic|scroll[- ]?back|zero[- ]friction|craft)", dev_q_prompt), (
        dev_q_prompt
    )
    assert re.search(r"(?i)(prototype|minimal|lean|direct|concise)", dev_plain), dev_plain

    # 6) `coco-architect decompose` CLI `--mode quality|prototype` + invalid `--mode` rejection.
    wp = _sample_workpacks_payload()
    wp["design_decisions"] = decisions
    wp["verification_plan"] = plan
    log_path = tmp_path / "architect-prompts.jsonl"
    mock_codex = _make_executable(
        tmp_path / "mock-codex-arch",
        f"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
with Path({str(log_path)!r}).open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({{'prompt': args[-1] if args else ''}}) + '\\n')
print({json.dumps(_render_workpacks_markdown(wp))})
""",
    )
    workspace = tmp_path / "arch-ws"
    workspace.mkdir()

    for mode_val in ("quality", "prototype"):
        out_file = tmp_path / f"blueprint-{mode_val}.json"
        rc = architect.main([
            "decompose",
            "--brief",
            "Build a small calculator web service with unit and UI checks.",
            "--workspace",
            str(workspace),
            "--binary",
            str(mock_codex),
            "--mode",
            mode_val,
            "--out",
            str(out_file),
        ])
        assert rc == 0, (mode_val, rc)
        assert out_file.is_file(), out_file

    logged = _read_jsonl(log_path)
    assert len(logged) == 2, logged
    arch_q_prompt, arch_p_prompt = logged[0]["prompt"], logged[1]["prompt"]
    assert "design_decisions" in arch_q_prompt and "verification_plan" in arch_q_prompt, arch_q_prompt
    assert re.search(r"(?i)(quality|hci|ergonomic|prune|pruning)", arch_q_prompt), arch_q_prompt
    assert re.search(r"(?i)(prototype|minimal|explicit)", arch_p_prompt), arch_p_prompt
    assert arch_q_prompt != arch_p_prompt

    # Invalid `--mode` fails with non-zero status and `INPUT_INVALID`.
    bad_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "controller.architect",
            "decompose",
            "--brief",
            "demo",
            "--workspace",
            str(workspace),
            "--binary",
            str(mock_codex),
            "--mode",
            "fast",
            "--out",
            str(tmp_path / "bad-bp.json"),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert bad_proc.returncode != 0, (bad_proc.stdout, bad_proc.stderr)
    err_json = json.loads(bad_proc.stdout.strip())
    assert err_json.get("code") == "INPUT_INVALID", err_json


def test_r49_skills_and_readme_m14_alignment_anchors_and_zero_overfitting():
    skills_dir = REPO_ROOT / "skills"
    skill_md = (skills_dir / "SKILL.md").read_text(encoding="utf-8")
    leader_md = (skills_dir / "roles" / "leader.md").read_text(encoding="utf-8")
    test_md = (skills_dir / "roles" / "test.md").read_text(encoding="utf-8")
    develop_md = (skills_dir / "roles" / "develop.md").read_text(encoding="utf-8")
    integrate_md = (skills_dir / "roles" / "integrate.md").read_text(encoding="utf-8")
    common_md = (skills_dir / "common.md").read_text(encoding="utf-8")
    readme_md = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    # 1) M14 capabilities documented across skills and README.
    for name, content in (
        ("skills/SKILL.md", skill_md),
        ("skills/roles/leader.md", leader_md),
        ("README.md", readme_md),
    ):
        for token in ("delivery_mode", "quality", "prototype", "design_decisions", "verification_plan"):
            assert token in content, f"Expected M14 token {token!r} in {name}"
        assert "ui_probe.server" in content or ("ui_probe" in content and "server" in content), (
            f"Expected managed ui_probe.server guidance in {name}"
        )

    assert "design_decisions" in test_md and "verification_plan" in test_md
    assert re.search(r"(?i)(prune|pruning|剪枝|过度测试|表驱动|参数化)", test_md), (
        "Expected anti-over-testing / test-pruning guidance in skills/roles/test.md"
    )
    assert re.search(r"(?i)(prune|pruning|剪枝|过度测试)", skill_md), (
        "Expected test-pruning guidance in skills/SKILL.md"
    )
    assert "design_decisions" in develop_md or "Adopted Design Decisions" in develop_md
    assert "ui_probe.server" in develop_md or ("ui_probe" in develop_md and "server" in develop_md)

    # 2) Preserve ALL M6–M13 contract anchors in `skills/SKILL.md` and `skills/roles/leader.md`.
    m6_m13_shared_anchors = (
        "wave.advance",
        "suspect_develop_task_ids",
        "escalate_effort",
        "reopen_completed_local",
        "oracle.apply_decomposition",
        "task.batch_dispatch",
        "wave_terminal",
        "candidate.freeze_local",
        "--compact",
        "names_only",
    )
    for token in m6_m13_shared_anchors:
        assert token in skill_md, f"M6-M13 anchor {token!r} missing from skills/SKILL.md"
        assert token in leader_md, f"M6-M13 anchor {token!r} missing from skills/roles/leader.md"

    for token in (
        "python_executable",
        "$COCO_HOME/tmp",
        "task_revision",
        "oracle.bind",
        "coco-ui-probe",
        "task.complete",
        "change.propose",
        "decision.submit",
        "change.apply",
    ):
        assert token in skill_md, f"M6-M13 anchor {token!r} missing from skills/SKILL.md"

    assert _extract_command_payload_strings(skill_md, "daemon.stop"), "daemon.stop anchor missing in SKILL.md"
    assert "intent_decisions" in test_md and "acceptance_checks" in test_md
    assert "## 本地 MCP 接入（3 步）" in common_md

    # Starter resources.json heredoc keeps `gpt-6-astra` `medium` as first entry for test & develop.
    heredoc = re.search(
        r'cat\s*>\s*"\$COCO_HOME/resources\.json"\s*<<\'EOF\'\s*(\{.*?\})\s*EOF',
        skill_md,
        re.DOTALL,
    )
    assert heredoc is not None, "Starter resources.json heredoc missing from skills/SKILL.md"
    cfg = json.loads(heredoc.group(1))
    local_grp = (cfg.get("groups") or {}).get("local") or {}
    assert local_grp.get("maxConcurrent", 0) >= 4, cfg
    for role in ("test", "develop"):
        entries = (local_grp.get("pool") or {}).get(role) or []
        assert entries, (role, local_grp)
        assert entries[0] == {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}, (
            role,
            entries[0],
        )

    # 3) Strictly ZERO project-specific overfitting terms across shipped skills and README.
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
        for forbidden in ("oMLX", "PromptLab", "chatbox"):
            assert not re.search(rf"\b{forbidden}\b", content, re.IGNORECASE), (
                f"Overfitting term {forbidden!r} found in {rel_path}"
            )


# =============================================================================
# COCO-BETA-R50: Managed live-server ui_probe.server & HCI ergonomics audit
# =============================================================================


def test_r50_ui_probe_server_validation_and_security_guardrails(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m14-r50-val", tasks=tasks)
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_UI_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        bad_probes = [
            ("both_html_and_server", {"html": "public/index.html", "server": {"argv": [sys.executable, "s.py"]}}),
            ("neither_html_nor_server", {}),
            ("neither_with_audit", {"audit": True}),
            ("server_not_object", {"server": "python server.py"}),
            ("argv_empty", {"server": {"argv": []}}),
            ("argv_not_list", {"server": {"argv": "python server.py"}}),
            ("argv_blank_first", {"server": {"argv": ["   ", "server.py"]}}),
            ("argv_non_string", {"server": {"argv": [sys.executable, 123]}}),
            ("argv_nul", {"server": {"argv": [sys.executable, "pub\x00.py"]}}),
            ("ready_path_no_slash", {"server": {"argv": [sys.executable, "s.py"], "ready_path": "api/health"}}),
            ("ready_path_traversal", {"server": {"argv": [sys.executable, "s.py"], "ready_path": "/api/../secret"}}),
            ("ready_path_crlf", {"server": {"argv": [sys.executable, "s.py"], "ready_path": "/health\r\n"}}),
            ("path_no_slash", {"server": {"argv": [sys.executable, "s.py"], "path": "index.html"}}),
            ("path_traversal", {"server": {"argv": [sys.executable, "s.py"], "path": "/../etc/passwd"}}),
            ("path_nul", {"server": {"argv": [sys.executable, "s.py"], "path": "/\x00"}}),
            ("timeout_zero", {"server": {"argv": [sys.executable, "s.py"], "startup_timeout_seconds": 0}}),
            ("timeout_over_60", {"server": {"argv": [sys.executable, "s.py"], "startup_timeout_seconds": 61}}),
            ("timeout_bool", {"server": {"argv": [sys.executable, "s.py"], "startup_timeout_seconds": True}}),
            ("port_env_invalid", {"server": {"argv": [sys.executable, "s.py"], "port_env": "123PORT"}}),
            ("host_env_invalid", {"server": {"argv": [sys.executable, "s.py"], "host_env": "BAD-HOST"}}),
            ("env_api_key", {"server": {"argv": [sys.executable, "s.py"], "env": {"MY_API_KEY": "x"}}}),
            ("env_secret", {"server": {"argv": [sys.executable, "s.py"], "env": {"APP_SECRET": "x"}}}),
            ("env_token", {"server": {"argv": [sys.executable, "s.py"], "env": {"AUTH_TOKEN": "x"}}}),
            ("env_password", {"server": {"argv": [sys.executable, "s.py"], "env": {"DB_PASSWORD": "x"}}}),
            ("env_non_string_val", {"server": {"argv": [sys.executable, "s.py"], "env": {"MODE": 1}}}),
            ("server_unknown_key", {"server": {"argv": [sys.executable, "s.py"], "bogus_opt": True}}),
            ("strict_ergonomics_non_bool", {"html": "public/index.html", "strict_ergonomics": "yes"}),
        ]

        for label, bad_probe in bad_probes:
            with pytest.raises(DeliveryError) as exc_info:
                p.write(
                    "verification.local",
                    test_task_id="t-test",
                    develop_task_ids=["dev-core", "dev-ui"],
                    ui_probe=bad_probe,
                    wall_seconds=30,
                )
            assert exc_info.value.code == "INPUT_INVALID", (label, bad_probe, exc_info.value.as_dict())
            unknown = exc_info.value.details.get("unknown_fields") or []
            assert "/ui_probe/server" not in unknown, (label, exc_info.value.as_dict())
            assert "/ui_probe/strict_ergonomics" not in unknown, (label, exc_info.value.as_dict())
    finally:
        harness.controller.close()


def test_r50_ui_probe_server_live_e2e_secret_stripping_and_zero_orphan_cleanup(tmp_path, monkeypatch):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    monkeypatch.setenv("OPENAI_API_KEY", "sk-m14-host-secret-must-be-stripped")
    monkeypatch.setenv("COCO_TOKEN", "tok-m14-host-secret-must-be-stripped")

    harness = ControllerFixture(tmp_path)
    try:
        # 1) Happy path: real managed stdlib `http.server` passes dual-viewport WebKit audit,
        #    strips host secrets, passes non-sensitive custom env, closes tasks, and leaves 0 live process.
        tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo-ok", scope="m14-r50-srv-ok", tasks=tasks)
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/server.py": LIVE_HTTP_SERVER_PY})

        passed = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe={
                "server": {
                    "argv": [sys.executable, "public/server.py"],
                    "ready_path": "/api/health",
                    "path": "/",
                    "startup_timeout_seconds": 15,
                    "env": {"COCO_M14_TAG": "isolated-ok"},
                },
                "viewports": ["1440x900", "390x844"],
                "audit": True,
                "eval_js": (
                    "JSON.stringify({pid: Number(document.body.dataset.pid), "
                    "clean: document.body.dataset.envClean, tag: document.body.dataset.customTag})"
                ),
            },
            wall_seconds=60,
        )
        assert passed["status"] == "PASSED", passed
        assert passed["delivery_outcome"] == "completed_local", passed
        probe = passed.get("ui_probe_result")
        assert isinstance(probe, dict), passed
        assert probe.get("ok") is True, probe
        assert probe.get("audit_passed") is True, probe
        assert probe.get("audit_issues") == [], probe

        raw_eval = _extract_eval_result(probe)
        assert raw_eval is not None, probe
        observed = json.loads(raw_eval)
        assert observed["clean"] == "1", f"Host secrets leaked into managed server env: {observed}"
        assert observed["tag"] == "isolated-ok", observed
        assert isinstance(observed["pid"], int) and observed["pid"] > 0, observed
        _assert_process_dead(observed["pid"])

        assert set(passed["closed_task_ids"]) == {"t-test", "dev-core", "dev-ui"}, passed
        for tid in ("t-test", "dev-core", "dev-ui"):
            assert p.get(tid)["state"] == "DONE", (tid, p.get(tid))

        # 2) Failure paths: crashing server & hanging-503 timeout both fail with
        #    `VERIFICATION_UI_PROBE_FAILED` and leave zero orphan processes.
        ctrl_fail = tmp_path / "ctrl-fail"
        ctrl_fail.mkdir()
        harness2 = ControllerFixture(ctrl_fail)
        try:
            p_fail = _MultiNodeDelivery(
                harness2,
                tmp_path / "repo-fail",
                scope="m14-r50-srv-fail",
                tasks=[
                    task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                    task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            p_fail.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
            p_fail.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
            p_fail.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
            p_fail.produce_git(
                "dev-ui",
                {
                    "public/crash_server.py": CRASHING_SERVER_PY,
                    "public/hang_server.py": HANGING_503_SERVER_PY,
                },
            )

            crash_res = p_fail.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_ids=["dev-core", "dev-ui"],
                test_runner="node_test",
                ui_probe={
                    "server": {
                        "argv": [sys.executable, "public/crash_server.py"],
                        "ready_path": "/api/health",
                        "path": "/",
                        "startup_timeout_seconds": 5,
                    },
                    "viewports": ["1440x900"],
                    "audit": True,
                },
                wall_seconds=30,
            )
            assert crash_res["status"] == "FAILED", crash_res
            assert crash_res["failure_class"] == "VERIFICATION_UI_PROBE_FAILED", crash_res
            assert crash_res["closed_task_ids"] == [], crash_res
            assert "dev-ui" in (crash_res.get("suspect_develop_task_ids") or []), crash_res

            hang_pid_file = tmp_path / "hang-server.pid"
            hang_res = p_fail.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_ids=["dev-core", "dev-ui"],
                test_runner="node_test",
                ui_probe={
                    "server": {
                        "argv": [sys.executable, "public/hang_server.py"],
                        "ready_path": "/api/health",
                        "path": "/",
                        "startup_timeout_seconds": 1.5,
                        "env": {"COCO_TEST_PID_FILE": str(hang_pid_file)},
                    },
                    "viewports": ["1440x900"],
                    "audit": True,
                },
                wall_seconds=30,
            )
            assert hang_res["status"] == "FAILED", hang_res
            assert hang_res["failure_class"] == "VERIFICATION_UI_PROBE_FAILED", hang_res
            assert hang_res["closed_task_ids"] == [], hang_res
            assert hang_pid_file.is_file(), "Hanging 503 server never started"
            hang_pid = int(hang_pid_file.read_text(encoding="utf-8").strip())
            _assert_process_dead(hang_pid)
        finally:
            harness2.controller.close()
    finally:
        harness.controller.close()


def test_r50_ui_probe_ergonomics_audit_clean_hard_leak_antipatterns_and_minimal_exemption(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    # 1) Clean well-structured interactive form passes even under `--strict-ergonomics`.
    clean_file = tmp_path / "clean-form.html"
    clean_file.write_text(CLEAN_INTERACTIVE_FORM_HTML, encoding="utf-8")
    rc_clean, res_clean = ui_probe.run_probe([
        "--html",
        str(clean_file),
        "--viewport",
        "1440x900",
        "--audit",
        "--strict-ergonomics",
    ])
    assert rc_clean == 0 and res_clean["ok"] is True, res_clean
    assert res_clean["audit_passed"] is True, res_clean
    assert res_clean["audit_issues"] == [], res_clean
    clean_erg = (res_clean.get("audit") or {}).get("ergonomics")
    assert isinstance(clean_erg, dict), res_clean.get("audit")
    assert clean_erg.get("applicable") is True, clean_erg
    assert isinstance(clean_erg.get("primary_cta"), dict), clean_erg
    clean_signal_ids = {s["id"] for s in (clean_erg.get("signals") or [])}
    assert not (
        clean_signal_ids
        & {"H5_RENDER_LEAK", "H2_OCCLUDED_CTA", "A1_SCROLL_BACK", "A8_BLANK_CANVAS", "A9_DISABLED_NO_REASON"}
    ), clean_erg

    # 2) Visible `undefined` / `[object Object]` render leak -> deterministic HARD fail (without `--strict-ergonomics`).
    leak_file = tmp_path / "render-leak.html"
    leak_file.write_text(RENDER_LEAK_HTML, encoding="utf-8")
    rc_leak, res_leak = ui_probe.run_probe([
        "--html",
        str(leak_file),
        "--viewport",
        "1440x900",
        "--audit",
    ])
    assert rc_leak == 0 and res_leak["ok"] is True, res_leak
    assert res_leak["audit_passed"] is False, res_leak
    leak_erg = (res_leak.get("audit") or {}).get("ergonomics") or {}
    leak_ids = {s["id"] for s in (leak_erg.get("signals") or [])}
    assert "H5_RENDER_LEAK" in leak_ids, leak_erg
    assert any("H5_RENDER_LEAK" in issue for issue in (res_leak.get("audit_issues") or [])), res_leak

    # 3) Anti-ergonomic page (top disabled CTA + 4 blank unlabeled textareas extending below fold):
    #    - Default `--audit` emits structured signals & `ergonomics_warnings`.
    #    - `--strict-ergonomics` upgrades ergonomics defects to blocking `audit_passed=False`.
    anti_file = tmp_path / "anti-ergonomic.html"
    anti_file.write_text(ANTI_ERGONOMIC_HTML, encoding="utf-8")
    rc_warn, res_warn = ui_probe.run_probe([
        "--html",
        str(anti_file),
        "--viewport",
        "1440x900",
        "--audit",
    ])
    assert rc_warn == 0 and res_warn["ok"] is True, res_warn
    anti_audit = res_warn.get("audit") or {}
    anti_erg = anti_audit.get("ergonomics") or {}
    assert anti_erg.get("applicable") is True, anti_erg
    signals = anti_erg.get("signals") or []
    assert signals, anti_erg
    for sig in signals:
        assert {"id", "severity", "message", "evidence_selector"} <= set(sig.keys()), sig
    anti_ids = {s["id"] for s in signals}
    assert "A1_SCROLL_BACK" in anti_ids, anti_erg
    assert "A8_BLANK_CANVAS" in anti_ids, anti_erg
    assert "A9_DISABLED_NO_REASON" in anti_ids or "H4_UNNAMED_CONTROL" in anti_ids, anti_erg
    warnings = anti_audit.get("ergonomics_warnings")
    assert isinstance(warnings, list) and len(warnings) >= 2, anti_audit

    rc_strict, res_strict = ui_probe.run_probe([
        "--html",
        str(anti_file),
        "--viewport",
        "1440x900",
        "--audit",
        "--strict-ergonomics",
    ])
    assert rc_strict == 0 and res_strict["ok"] is True, res_strict
    assert res_strict["audit_passed"] is False, res_strict
    assert any(
        ("A1_SCROLL_BACK" in issue or "A8_BLANK_CANVAS" in issue)
        for issue in (res_strict.get("audit_issues") or [])
    ), res_strict

    # 4) Minimal simple page (<3 form controls, single region) -> `applicable is False` (zero false positives).
    (tmp_path / "styles.css").write_text(CLEAN_UI_CSS, encoding="utf-8")
    minimal_file = tmp_path / "minimal.html"
    minimal_file.write_text(CLEAN_UI_HTML, encoding="utf-8")
    rc_min, res_min = ui_probe.run_probe([
        "--html",
        str(minimal_file),
        "--inline-assets",
        "--viewport",
        "1440x900",
        "--audit",
        "--strict-ergonomics",
    ])
    assert rc_min == 0 and res_min["ok"] is True, res_min
    assert res_min["audit_passed"] is True, res_min
    min_audit = res_min.get("audit") or {}
    min_erg = min_audit.get("ergonomics") or {}
    assert min_erg.get("applicable") is False, min_erg
    assert not (min_audit.get("ergonomics_warnings") or []), min_audit


def test_r50_ui_probe_occluded_cta_hard_defect_and_strict_ergonomics_local_gate(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    # 1) Occluded primary CTA -> deterministic HARD fail (`H2_OCCLUDED_CTA`) even without `--strict-ergonomics`.
    occluded_file = tmp_path / "occluded.html"
    occluded_file.write_text(OCCLUDED_CTA_HTML, encoding="utf-8")
    rc_occ, res_occ = ui_probe.run_probe([
        "--html",
        str(occluded_file),
        "--viewport",
        "1440x900",
        "--audit",
    ])
    assert rc_occ == 0 and res_occ["ok"] is True, res_occ
    assert res_occ["audit_passed"] is False, res_occ
    occ_ids = {s["id"] for s in (((res_occ.get("audit") or {}).get("ergonomics") or {}).get("signals") or [])}
    assert "H2_OCCLUDED_CTA" in occ_ids, res_occ.get("audit")
    assert any("H2_OCCLUDED_CTA" in issue for issue in (res_occ.get("audit_issues") or [])), res_occ

    # 2) `ui_probe.strict_ergonomics=True` wired through `verification.local` blocks anti-ergonomic UI,
    #    while `strict_ergonomics=False` allows pass with ergonomics warnings preserved.
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo-strict", scope="m14-r50-strict", tasks=tasks)
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_UI_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD, "public/index.html": ANTI_ERGONOMIC_HTML})

        blocked = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            ui_probe={
                "html": "public/index.html",
                "viewports": ["1440x900"],
                "audit": True,
                "strict_ergonomics": True,
            },
            wall_seconds=60,
        )
        assert blocked["status"] == "FAILED", blocked
        assert blocked["failure_class"] == "VERIFICATION_UI_PROBE_FAILED", blocked
        assert blocked.get("suspect_develop_task_ids") == ["dev-ui"], blocked
        assert (blocked.get("ui_probe_result") or {}).get("audit_passed") is False, blocked

        warn_only = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            ui_probe={
                "html": "public/index.html",
                "viewports": ["1440x900"],
                "audit": True,
                "strict_ergonomics": False,
            },
            wall_seconds=60,
        )
        assert warn_only["status"] == "PASSED", warn_only
        assert (warn_only.get("ui_probe_result") or {}).get("audit_passed") is True, warn_only
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R51: LPT critical-path dispatch & wave.advance stage timing telemetry
# =============================================================================


def test_r51_batch_dispatch_lpt_critical_path_priority_ordering(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        # 1) Effort-tier LPT ordering: commit tasks in ascending effort order (low -> med -> high -> ultra)
        #    and verify `max_tasks=2` dispatches `dev-ultra` and `dev-high` FIRST!
        tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-low", owned_paths=["src/low"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "low"}},
            },
            task("dev-med", owned_paths=["src/med"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "medium"}},
            },
            task("dev-high", owned_paths=["src/high"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
            task("dev-ultra", owned_paths=["src/ultra"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "ultra"}},
            },
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo-lpt", scope="m14-r51-lpt", tasks=tasks, max_concurrent=4)
        _write_five_tier_pool(harness, max_concurrent=4)

        # Register reviewed frozen Oracle targeting all 4 Develop tasks BEFORE batch_dispatch!
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p.register_oracle(
            "t-test",
            oracle_id="oracle-lpt",
            target_task_ids=["dev-low", "dev-med", "dev-high", "dev-ultra"],
        )

        wave1 = p.write("task.batch_dispatch", config_groups=["g"], max_tasks=2)
        assert wave1["dispatched_count"] == 2, wave1
        assert [item["task_id"] for item in wave1["dispatched"]] == ["dev-ultra", "dev-high"], wave1

        wave2 = p.write("task.batch_dispatch", config_groups=["g"], max_tasks=2)
        assert wave2["dispatched_count"] == 2, wave2
        assert [item["task_id"] for item in wave2["dispatched"]] == ["dev-med", "dev-low"], wave2

        # 2) Same-effort tie-breaker: `develop/change` prioritized ahead of lighter `develop/analysis`
        #    even when the analysis task appears earlier in plan order.
        tie_tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-notes", owned_paths=[])
            | {
                "role": "develop",
                "kind": "analysis",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
            task("dev-impl", owned_paths=["src/core"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
        ]
        ctrl_tie = tmp_path / "ctrl-tie"
        ctrl_tie.mkdir()
        harness2 = ControllerFixture(ctrl_tie)
        try:
            p_tie = _MultiNodeDelivery(
                harness2, tmp_path / "repo-tie", scope="m14-r51-tie", tasks=tie_tasks, max_concurrent=4
            )
            _write_five_tier_pool(harness2, max_concurrent=4)
            p_tie.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
            p_tie.register_oracle("t-test", oracle_id="oracle-tie", target_task_ids=["dev-impl"])

            tie_dispatch = p_tie.write("task.batch_dispatch", config_groups=["g"], max_tasks=1)
            assert tie_dispatch["dispatched_count"] == 1, tie_dispatch
            assert [item["task_id"] for item in tie_dispatch["dispatched"]] == ["dev-impl"], tie_dispatch
        finally:
            harness2.controller.close()
    finally:
        harness.controller.close()


def test_r51_wave_advance_stage_timing_telemetry_idempotency_and_brief_delivery_mode(tmp_path, monkeypatch):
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
        gated_tasks=set(),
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

    with TemporaryDirectory(prefix="cc-m14-timings-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            base = commit_files(
                repo,
                {
                    "package.json": json.dumps({"name": "coco-m14-timings", "version": "1.0.0", "type": "module"}) + "\n",
                    "src/core/calc.mjs": NODE_CORE_STUB,
                },
            )
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-codex",
                observation={"signal": "HOST_EXPOSED", "source": "m14-timings", "harness": "codex_exec"},
            )
            daemon.cli(
                "project.register",
                scope_id="wave-m14",
                request_id="reg-1",
                expected_absent=True,
                repository_id="local-wave-m14",
                name="M14 Wave Timings E2E",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="wave-m14",
                request_id="base-1",
                expected_revision=0,
                baseline={"requirements": ["Compute weighted totals accurately."]},
                raw_message="Approve prototype baseline.",
                actor_id="owner",
                delivery_mode="prototype",
            )
            baseline_ref = daemon.cli("project.status", scope_id="wave-m14")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="wave-m14",
                request_id="plan-1",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=[
                    task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="wave-m14", request_id="start-1", expected_revision=0)

            # Produce independent Test Oracle and freeze `oracle-v1` targeting `dev-core` BEFORE `wave.advance`.
            disp_test = daemon.cli(
                "task.dispatch",
                scope_id="wave-m14",
                request_id="disp-test",
                task_id="t-test",
                expected_revision=1,
                config_groups=["local"],
                workspace_prepare={"branch": "coco/t-test", "base_commit": base},
            )["result"]
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                st = daemon.cli("subagent.status", scope_id="wave-m14", attempt_id=disp_test["attempt_id"])
                if st["state"] == "SUCCEEDED" and st.get("terminal_confirmed") is True:
                    break
                time.sleep(0.05)
            t_test_rec = daemon.cli("task.get", scope_id="wave-m14", task_id="t-test")
            assert t_test_rec["state"] == "OUTPUT_READY", t_test_rec
            manifest = json.loads(
                daemon.cli("object.get", scope_id="wave-m14", object_ref=t_test_rec["output_manifest_ref"])["content"]
            )
            review_ref = daemon.cli(
                "object.put", scope_id="wave-m14", request_id="rev-1", content="Leader reviewed oracle."
            )["result"]["object_ref"]
            daemon.cli(
                "oracle.register",
                scope_id="wave-m14",
                request_id="reg-oracle",
                task_id="t-test",
                expected_revision=t_test_rec["task_revision"],
                author_attempt_id=t_test_rec["current_attempt_id"],
                content_ref=manifest["outputs"][0]["ref"],
                review_ref=review_ref,
                oracle_id="oracle-v1",
                target_task_ids=["dev-core"],
            )

            wave_payload = {
                "scope_id": "wave-m14",
                "request_id": "m14-wave-timings-1",
                "config_groups": ["local"],
                "timeout_seconds": 30,
                "auto_verify": True,
                "compact": True,
            }
            raw = asyncio.run(ipc_request("wave.advance", deepcopy(wave_payload), home=daemon.home))
            assert raw.get("accepted") is True and isinstance(raw.get("result"), dict), raw
            res = raw["result"]
            assert (res.get("verification") or {}).get("status") == "PASSED", res

            # 1) Stage timing telemetry: non-negative ints for all 4 keys.
            timings = res.get("timings")
            assert isinstance(timings, dict), res
            for key in ("dispatch_ms", "wait_ms", "verify_ms", "total_ms"):
                assert key in timings, timings
                assert type(timings[key]) is int and timings[key] >= 0, (key, timings)
            assert timings["total_ms"] >= timings["dispatch_ms"], timings

            # 2) `project.brief` surfaces resolved `delivery_mode` inside `project_summary`.
            assert res["brief"]["project_summary"].get("delivery_mode") == "prototype", res["brief"]["project_summary"]
            standalone_brief = daemon.cli("project.brief", scope_id="wave-m14")
            assert standalone_brief["project_summary"].get("delivery_mode") == "prototype", (
                standalone_brief["project_summary"]
            )

            # 3) Idempotent replay preserves exact `timings` and result without re-dispatching.
            invocations_before = len(_read_jsonl(log_path))
            replay = asyncio.run(ipc_request("wave.advance", deepcopy(wave_payload), home=daemon.home))
            assert replay.get("accepted") is True and replay["result"] == res, replay
            assert replay["result"]["timings"] == timings, replay
            assert len(_read_jsonl(log_path)) == invocations_before
        finally:
            daemon.close()
