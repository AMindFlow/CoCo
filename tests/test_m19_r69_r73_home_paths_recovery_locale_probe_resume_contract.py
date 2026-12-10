"""Independent Test Oracle for CoCo M19 (Beta 16): COCO-BETA-R69 through COCO-BETA-R73.

Derived strictly from `docs/specs/spike/home-paths-recovery-locale-and-resume.md`
and public home-security, controller, command-contract, console HTTP/static UI,
architect, UI probe, local verification, and CLI harness contracts.

Uses real Controller SQLite stores, real local `deliveryd` + `ConsoleServer`
loopback HTTP sessions, real temporary Git repositories and worktrees, real
local Python stdlib HTTP ESM servers, real macOS Swift WebKit `coco-ui-probe`
offscreen rendering, and real local mock `agy` CLI binaries.
No production code, docs, skills, or existing tests are modified.

Covers:
1. COCO-BETA-R69 (`controller/home_security.py`, `controller/core.py`,
   `controller/command_contracts.py`, `controller/console_server.py`,
   `controller/console_static/*`):
   - `inspect_home_path_policy` / `require_private_home` / `ensure_private_home`
     on simulated macOS (`platform_name="darwin"`, custom `user_home`, isolated
     `COCO_ALLOWED_PATHS_FILE`): blocks `~/Documents/sub/coco-home` (and Desktop/
     Downloads) with `HOME_TCC_RESTRICTED` (`tcc_root`, `recommended_paths`,
     `allowed_paths_file`, `recoverable_action`).
   - `home.paths.get` and `home.paths.update` (`scope_id="authority"`): persists
     `{"schema_version": 1, "allowed_paths": [...]}` (`0600` file, `0700` parent),
     unblocks `user_home/Documents/sub/coco-home` (`allowed_by_user_policy=True`),
     restores `HOME_TCC_RESTRICTED` on `action="remove"`, normalizes/deduplicates
     on `action="set"`, and rejects invalid paths (`relative/path`, `/tmp/../etc`,
     symlink, `/`, `$HOME`, NUL/control chars, blank, regular file) with
     `INPUT_INVALID` + `field_path`.
   - `ConsoleServer` loopback HTTP `GET /api/home-paths` and `POST /api/home-paths`
     with cookie + Origin auth, `403` on unauthenticated/cross-origin calls, and
     Chinese path-management UI hooks in `index.html` + `app.js` wired to
     `/api/home-paths` with zero CSP violations.
2. COCO-BETA-R70 (`controller/core.py`, `controller/workspaces.py`,
   `controller/command_contracts.py`):
   - `task.retry(fresh_workspace=True)` on `LOST` and `FAILED` tasks whose bound
     worktree was removed clears `workspace`/`worktree_branch`/`worktree_base_commit`
     while preserving `oracle_ref`, and allows subsequent `workspace.prepare`
     cleanly without `STATE_CONFLICT`.
   - `oracle.bind` and task CAS revision mismatches return `STATE_CONFLICT` with
     structured `details["current_revision"]` and `details["expected_revision"]`.
   - `wave.start(auto_verify=True)` fails closed with `ORACLE_MISMATCH`
     (`expected_oracle_id`, `mismatched_task_ids`) when a pending or watched
     `cli_sandbox` Develop task's `oracle_ref` differs from the `test` task's
     `oracle_ref`, while `auto_verify=False` is unaffected.
3. COCO-BETA-R71 (`controller/architect.py`, `adapters/cli_harnesses.py`,
   `controller/intent.py`):
   - `validate_design_brief` and `extract_and_validate_workpacks` accept valid
     `ui_locale` (`"zh-CN"`, `"en-US"`, `"ja-JP"`, `"auto"`) and reject invalid
     values (`"bad locale!"`, `""`, non-strings, etc.) with `INPUT_INVALID` +
     `field_path`.
   - `_build_prompt` renders `UI Locale: zh-CN` inside `Oracle Design Brief` and
     includes user-language fidelity instructions for `t-oracle` and UI `develop`.
   - `_is_pure_backend_develop_task` classifies `["server", "public/core.mjs"]`
     (and shared non-view pure-logic modules) as pure backend (`True`) and omits
     `Oracle Design Brief`, while keeping `["public/index.html", "public/app.mjs"]`
     and `["public/styles.css"]` as UI (`False`).
   - Explicit boundary regression: `controller/intent.py` still passes
     `max_chars=8000` untouched.
4. COCO-BETA-R72 (`controller/ui_probe.py`, `controller/local_verification.py`):
   - Real loopback HTTP server with HTML + `<script type="module">` SPA whose
     `Templates` button binds its click listener asynchronously in an imported ES
     module: `coco-ui-probe --url ... --click-text Templates --wait-ms 300 --audit`
     switches the active view, reflects switched DOM text, and returns
     `click_text_matched: True`; `--click-text NonExistentTab` returns
     `click_text_matched: False`; `local_verification._run_ui_probe` exposes
     `click_text` + `click_text_matched` and surfaces a diagnostic on mismatch.
   - Mobile `390x844` multi-control form (`>= 4` visible controls, primary submit
     CTA naturally below the fold and unobstructed) does NOT emit `A4_FOCAL_COUNT`
     and sets `visual_telemetry.mobile_below_fold_form_cta = True`, while desktop
     (`1440x900`) and mobile `> 3` above-fold focal buttons still emit
     `A4_FOCAL_COUNT`.
5. COCO-BETA-R73 (`controller/core.py`, `controller/context.py`,
   `adapters/cli_harnesses.py`, `skills/SKILL.md`, `skills/roles/leader.md`,
   `README.md`):
   - `task.retry(fresh_workspace=False)` on an `agy_exec` task with valid regular
     `spool/<prev_attempt_id>/progress.json` populates
     `context["retry_context"]["resume_conversation_id"]`; symlinked
     `progress.json` or `fresh_workspace=True` leaves `resume_conversation_id`
     unset.
   - `_run_agy_exec` passes `--resume <conversation_id>` before `-p <prompt>` and
     automatically falls back to a fresh session without `--resume` when the
     resumed invocation exits non-zero or emits non-JSON output.
   - `skills/SKILL.md` + `skills/roles/leader.md` combined size `<= 22,000` bytes,
     cover parallel hybrid `wave.acquire` + native `spawn_agent` overlap, macOS
     TCC `COCO_HOME` path safety / `home.paths.update`, and `ui_locale` fidelity,
     with strictly zero demo overfitting terms (`TriageDesk`, `PromptLab`,
     `ResourceHub`, `Release Inspector`, etc.).
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import socketserver
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
import threading
import time

import pytest

import adapters.cli_harnesses as cli_harnesses
import controller.architect as architect
from controller.command_contracts import COMMAND_CONTRACTS
from controller.core import Caller
from controller.errors import DeliveryError
import controller.home_security as home_security
import controller.local_verification as local_verification
import controller.ui_probe as ui_probe
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m5_r14_console_integration_contract import (
    CONSOLE_STATIC,
    _assert_secret_free,
    _launch_console,
    _strip_js_comments,
)
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    _MultiNodeDelivery,
    _sample_workpacks_payload,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    _make_executable,
    _read_jsonl,
)
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    FORBIDDEN_DEMO_TERMS as M15_FORBIDDEN_DEMO_TERMS,
    _make_png_with_ancillary_text,
    _sample_design_brief,
)
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_DEMO_TERMS = (
    *M15_FORBIDDEN_DEMO_TERMS,
    "Release Inspector",
    "ResourceHub",
    "TriageDesk",
)


# ---------------------------------------------------------------------------
# Independent M19 helpers (zero reliance on unpinned production internals)
# ---------------------------------------------------------------------------


@contextmanager
def _short_tmp_dir(prefix: str = "cc19-"):
    """Keep daemon AF_UNIX socket paths short (< 104 B on macOS) and outside TCC dirs."""
    base = "/tmp" if Path("/tmp").is_dir() and os.access("/tmp", os.W_OK) else None
    with TemporaryDirectory(prefix=prefix, dir=base) as raw_dir:
        yield Path(raw_dir).resolve()


def _unwrap_result(payload: dict) -> dict:
    assert isinstance(payload, dict), payload
    if isinstance(payload.get("result"), dict):
        return payload["result"]
    return payload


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
    goal: str = "Execute M19 contract task",
    delivery_mode: str = "quality",
    extra_inputs: dict | None = None,
    retry_context: dict | None = None,
) -> dict:
    inputs: dict = {
        "baseline_ref": "a" * 64,
        "baseline_content": "请交付中文界面与稳定后端接口。",
        "delivery_mode": delivery_mode,
    }
    if extra_inputs:
        inputs.update(extra_inputs)
    ctx: dict = {
        "schema_version": 1,
        "project_id": "m19-contract",
        "run_id": "run-m19",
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


def _run_cli_driver(
    monkeypatch,
    *,
    adapter: str,
    binary: Path,
    context: dict,
    requested_model: str,
    requested_effort: str,
    case_dir: Path,
) -> tuple[int, Path, Path]:
    resolved = cli_harnesses.resolve_cli_invocation(
        {
            "mode": "cli",
            "adapter": adapter,
            "binary": str(binary),
            "harness_family": "agy" if adapter == "agy_exec" else "codex",
        },
        requested_model=requested_model,
        requested_effort=requested_effort,
    )
    argv = resolved["argv"]
    case_dir.mkdir(parents=True, exist_ok=True)
    ctx_path = case_dir / "context.json"
    res_path = case_dir / "result.json"
    outcome_path = case_dir / "adapter-outcome.json"
    ctx_path.write_text(json.dumps(context), encoding="utf-8")
    monkeypatch.setenv("COCO_CONTEXT_PATH", str(ctx_path))
    monkeypatch.setenv("COCO_RESULT_PATH", str(res_path))
    rc = cli_harnesses.main(argv[2:])
    return rc, res_path, outcome_path


def _complete_analysis_and_register_oracle(
    project: _MultiNodeDelivery,
    *,
    analysis_task_id: str,
    oracle_id: str,
    content: str,
    target_task_ids: list[str] | None = None,
) -> dict:
    """Run a real native_lease analysis task, release output, register frozen Oracle, and complete task."""
    acq = project.write(
        "wave.acquire",
        config_groups=["g"],
        task_ids=[analysis_task_id],
        caller_harness="codex",
        execution_mode="auto",
        lease_ttl_seconds=600,
    )
    assert len(acq["granted"]) == 1, acq
    grant = acq["granted"][0]
    aid = grant["attempt_id"]
    rel = project.write(
        "lease.release",
        releases=[
            {
                "attempt_id": aid,
                "outcome": "SUCCEEDED",
                "analysis_content": content,
                "summary": f"Completed {analysis_task_id}",
            }
        ],
    )
    out_ref = rel["released"][0]["output_object_ref"]
    t_rec = project.get(analysis_task_id)
    review_ref = project.object(f"Leader accepted {oracle_id}.")
    reg_payload: dict = {
        "task_id": analysis_task_id,
        "expected_revision": t_rec["task_revision"],
        "author_attempt_id": aid,
        "oracle_id": oracle_id,
        "content_ref": out_ref,
        "review_ref": review_ref,
    }
    if target_task_ids:
        reg_payload["target_task_ids"] = list(target_task_ids)
    oracle = project.write("oracle.register", **reg_payload)
    t_after = project.get(analysis_task_id)
    project.write(
        "task.complete",
        task_id=analysis_task_id,
        expected_revision=t_after["revision"],
        review_ref=review_ref,
    )
    return oracle


@contextmanager
def _esm_spa_server(*, boot_delay_sec: float = 0.05):
    """Real loopback HTTP server serving an HTML + `<script type='module'>` SPA.

    The `Templates` tab button exists in the initial DOM, but its click listener
    is attached asynchronously inside an imported ES module (`/tabs.mjs`) after
    awaiting `/api/boot` (delayed by `boot_delay_sec`). This reproduces the
    exact timing window where synchronous clicking inside `didFinishLoadFor`
    fires before ES module handlers are bound.
    """
    index_html = textwrap.dedent(
        """\
        <!doctype html>
        <html lang="en">
        <head>
          <meta charset="utf-8">
          <title>Overview View</title>
          <style>
            :root {
              --bg: #f8fafc;
              --surface: #ffffff;
              --fg: #0f172a;
              --accent: #2563eb;
              --border: #cbd5e1;
            }
            * { box-sizing: border-box; }
            body {
              margin: 0;
              padding: 20px;
              background: var(--bg);
              color: var(--fg);
              font-family: -apple-system, BlinkMacSystemFont, sans-serif;
              font-size: 15px;
              line-height: 1.5;
            }
            nav {
              display: flex;
              gap: 12px;
              margin-bottom: 20px;
            }
            nav button {
              min-height: 44px;
              padding: 0 18px;
              border-radius: 8px;
              border: 1px solid var(--border);
              background: var(--surface);
              color: var(--fg);
              font-weight: 600;
              cursor: pointer;
            }
            nav button.active {
              background: var(--accent);
              border-color: var(--accent);
              color: #ffffff;
            }
            main {
              padding: 20px;
              border-radius: 10px;
              border: 1px solid var(--border);
              background: var(--surface);
            }
          </style>
        </head>
        <body>
          <header>
            <nav aria-label="Workspace Tabs">
              <button type="button" id="tab-overview" class="active">Overview</button>
              <button type="button" id="tab-templates">Templates</button>
            </nav>
          </header>
          <main id="view">
            <h1>Overview Workspace</h1>
            <p>Initial overview panel is active before tab switch.</p>
          </main>
          <script type="module" src="/app.mjs"></script>
        </body>
        </html>
        """
    ).encode("utf-8")

    app_mjs = b"import { mountTabs } from '/tabs.mjs';\nmountTabs();\n"
    tabs_mjs = textwrap.dedent(
        """\
        export async function mountTabs() {
          const resp = await fetch('/api/boot');
          await resp.json();
          const overviewBtn = document.getElementById('tab-overview');
          const templatesBtn = document.getElementById('tab-templates');
          const view = document.getElementById('view');
          templatesBtn.addEventListener('click', () => {
            overviewBtn.classList.remove('active');
            templatesBtn.classList.add('active');
            document.title = 'Templates View';
            view.innerHTML = '<h1>Templates Catalog</h1><p>Switched cleanly via imported ES module listener.</p>';
          });
        }
        """
    ).encode("utf-8")
    boot_json = b'{"ready":true}'

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body, ctype = index_html, "text/html; charset=utf-8"
            elif path == "/app.mjs":
                body, ctype = app_mjs, "application/javascript; charset=utf-8"
            elif path == "/tabs.mjs":
                body, ctype = tabs_mjs, "application/javascript; charset=utf-8"
            elif path == "/api/boot":
                time.sleep(boot_delay_sec)
                body, ctype = boot_json, "application/json; charset=utf-8"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    class _FastThreadingHTTPServer(http.server.ThreadingHTTPServer):
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = _FastThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


MOBILE_LONG_FORM_BELOW_FOLD_CTA_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Multi-Field Intake Form</title>
      <style>
        :root {
          --bg: #f8fafc;
          --surface: #ffffff;
          --fg: #0f172a;
          --muted: #475569;
          --border: #cbd5e1;
          --accent: #2563eb;
        }
        * { box-sizing: border-box; }
        body {
          margin: 0;
          padding: 20px 16px 40px;
          background: var(--bg);
          color: var(--fg);
          font-family: -apple-system, BlinkMacSystemFont, sans-serif;
          font-size: 15px;
          line-height: 1.5;
        }
        main {
          max-width: 640px;
          margin: 0 auto;
        }
        form {
          padding: 20px;
          background: var(--surface);
          border: 1px solid var(--border);
          border-radius: 10px;
          display: flex;
          flex-direction: column;
          gap: 24px;
        }
        .field {
          display: flex;
          flex-direction: column;
          gap: 8px;
          min-height: 150px;
        }
        label {
          font-weight: 600;
        }
        input, select, textarea {
          width: 100%;
          min-height: 44px;
          padding: 10px 12px;
          border: 1px solid var(--border);
          border-radius: 8px;
          background: var(--surface);
          color: var(--fg);
          font-size: 15px;
        }
        textarea {
          min-height: 130px;
        }
        button.primary-submit {
          align-self: flex-start;
          min-height: 46px;
          min-width: 160px;
          padding: 0 22px;
          border: none;
          border-radius: 8px;
          background: var(--accent);
          color: #ffffff;
          font-size: 15px;
          font-weight: 600;
        }
      </style>
    </head>
    <body>
      <main>
        <h1>Submit Configuration Request</h1>
        <form id="intake-form">
          <div class="field">
            <label for="f-name">Project Name</label>
            <input id="f-name" type="text" value="Core Runtime Service">
          </div>
          <div class="field">
            <label for="f-owner">Responsible Owner</label>
            <input id="f-owner" type="text" value="Platform Engineering">
          </div>
          <div class="field">
            <label for="f-region">Target Environment</label>
            <select id="f-region">
              <option value="local">Local Sandbox</option>
              <option value="staging">Staging Cluster</option>
            </select>
          </div>
          <div class="field">
            <label for="f-window">Maintenance Window</label>
            <input id="f-window" type="text" value="Saturday 02:00 UTC">
          </div>
          <div class="field">
            <label for="f-notes">Operational Notes</label>
            <textarea id="f-notes">Verify backup retention, health checks, and rollback triggers prior to cutover.</textarea>
          </div>
          <button id="submit-btn" type="submit" class="primary-submit">Submit Request</button>
        </form>
      </main>
    </body>
    </html>
    """
)


MOBILE_TOO_MANY_FOCAL_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Too Many Above-Fold Focal CTAs</title>
      <style>
        :root {
          --bg: #f8fafc;
          --fg: #0f172a;
        }
        * { box-sizing: border-box; }
        body {
          margin: 0;
          padding: 16px;
          background: var(--bg);
          color: var(--fg);
          font-family: -apple-system, BlinkMacSystemFont, sans-serif;
        }
        .actions {
          display: flex;
          flex-direction: column;
          gap: 10px;
        }
        button {
          min-height: 44px;
          padding: 0 16px;
          border: none;
          border-radius: 8px;
          color: #ffffff;
          font-weight: 600;
        }
      </style>
    </head>
    <body>
      <main>
        <h1>Action Overload</h1>
        <div class="actions">
          <button type="button" style="background:#2563eb">Primary Alpha</button>
          <button type="button" style="background:#16a34a">Primary Beta</button>
          <button type="button" style="background:#dc2626">Primary Gamma</button>
          <button type="button" style="background:#9333ea">Primary Delta</button>
        </div>
      </main>
    </body>
    </html>
    """
)


# =============================================================================
# COCO-BETA-R69: `COCO_HOME` TCC Guard + User Allowed Paths + Console UI/API
# =============================================================================


def test_r69_tcc_guard_policy_commands_and_strict_path_validation(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    user_home = root / "fake-home"
    docs_sub = user_home / "Documents" / "sub"
    coco_home = docs_sub / "coco-home"
    coco_home.mkdir(parents=True, mode=0o700)
    os.chmod(coco_home, 0o700)

    desktop_home = user_home / "Desktop" / "coco-desk"
    downloads_home = user_home / "Downloads" / "coco-dl"
    new_uncreated_home = docs_sub / "uncreated-home"

    policy_file = root / "policy-cfg" / "allowed-paths.json"
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("COCO_ALLOWED_PATHS_FILE", str(policy_file))
    monkeypatch.setattr(sys, "platform", "darwin")

    # 1) Public `inspect_home_path_policy` contract on simulated macOS vs Linux.
    inspect_policy = getattr(home_security, "inspect_home_path_policy", None)
    assert callable(inspect_policy), "controller.home_security must define inspect_home_path_policy"

    tcc_report = inspect_policy(
        coco_home,
        platform_name="darwin",
        user_home=user_home,
        policy_file=policy_file,
    )
    assert isinstance(tcc_report, dict), tcc_report
    assert tcc_report.get("tcc_restricted") is True, tcc_report
    assert tcc_report.get("allowed_by_user_policy") is False, tcc_report
    assert str(user_home / "Documents") in str(tcc_report.get("tcc_root") or ""), tcc_report
    assert isinstance(tcc_report.get("recommended_paths"), list) and tcc_report["recommended_paths"], tcc_report
    assert isinstance(tcc_report.get("recoverable_action"), str) and tcc_report["recoverable_action"].strip(), tcc_report

    for other_tcc, root_name in ((desktop_home, "Desktop"), (downloads_home, "Downloads")):
        other_rep = inspect_policy(
            other_tcc,
            platform_name="darwin",
            user_home=user_home,
            policy_file=policy_file,
        )
        assert other_rep.get("tcc_restricted") is True, (root_name, other_rep)
        assert root_name in str(other_rep.get("tcc_root") or ""), (root_name, other_rep)

    linux_rep = inspect_policy(
        coco_home,
        platform_name="linux",
        user_home=user_home,
        policy_file=policy_file,
    )
    assert linux_rep.get("tcc_restricted") is False, linux_rep

    # 2) `require_private_home` & `ensure_private_home` fail closed with `HOME_TCC_RESTRICTED`.
    with pytest.raises(DeliveryError) as req_err:
        home_security.require_private_home(coco_home)
    assert req_err.value.code == "HOME_TCC_RESTRICTED", req_err.value.as_dict()
    for detail_key in ("tcc_root", "recommended_paths", "allowed_paths_file", "recoverable_action"):
        assert req_err.value.details.get(detail_key), (detail_key, req_err.value.details)
    assert str(user_home / "Documents") in str(req_err.value.details["tcc_root"])

    with pytest.raises(DeliveryError) as ens_err:
        home_security.ensure_private_home(new_uncreated_home)
    assert ens_err.value.code == "HOME_TCC_RESTRICTED", ens_err.value.as_dict()
    assert not new_uncreated_home.exists(), "ensure_private_home must reject TCC path before creating directory"

    # 3) Control command contracts registered under authority scope.
    assert "home.paths.get" in COMMAND_CONTRACTS
    assert "home.paths.update" in COMMAND_CONTRACTS
    assert COMMAND_CONTRACTS["home.paths.get"].get("scope_kind") == "authority"
    assert COMMAND_CONTRACTS["home.paths.update"].get("scope_kind") == "authority"

    # 4) `home.paths.get` & `home.paths.update` via real Controller.
    ctrl_dir = root / "ctrl-r69"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        initial = harness.query("home.paths.get", "authority", caller=harness.operator)
        for key in (
            "current_home",
            "tcc_restricted",
            "allowed_by_user_policy",
            "tcc_protected_roots",
            "allowed_paths",
            "recommended_paths",
            "policy_path",
        ):
            assert key in initial, (key, initial)
        assert initial["allowed_paths"] == [], initial
        assert Path(initial["policy_path"]).resolve() == policy_file.resolve(), initial

        # Add `user_home/Documents/sub` -> persists `schema_version: 1`, `0600` file, `0700` parent.
        added = harness.write(
            "home.paths.update",
            "authority",
            caller=harness.operator,
            request_id="r69-add-sub",
            action="add",
            path=str(docs_sub),
        )
        assert added["accepted"] is True, added
        assert str(docs_sub) in added["result"]["allowed_paths"], added

        assert policy_file.is_file(), "Allowed paths policy file was not created"
        assert stat.S_IMODE(policy_file.stat().st_mode) == 0o600, oct(policy_file.stat().st_mode)
        assert stat.S_IMODE(policy_file.parent.stat().st_mode) == 0o700, oct(policy_file.parent.stat().st_mode)
        persisted = json.loads(policy_file.read_text(encoding="utf-8"))
        assert persisted == {"schema_version": 1, "allowed_paths": [str(docs_sub)]}, persisted

        # `user_home/Documents/sub/coco-home` is now allowed by user policy.
        allowed_rep = inspect_policy(
            coco_home,
            platform_name="darwin",
            user_home=user_home,
            policy_file=policy_file,
        )
        assert allowed_rep.get("allowed_by_user_policy") is True, allowed_rep
        home_security.require_private_home(coco_home)
        priv_rep = home_security.inspect_private_home(coco_home)
        assert priv_rep["valid"] is True, priv_rep

        # `action="set"` normalizes and deduplicates paths cleanly.
        set_res = harness.write(
            "home.paths.update",
            "authority",
            caller=harness.operator,
            request_id="r69-set-dedup",
            action="set",
            paths=[str(docs_sub) + "/", str(docs_sub)],
        )
        assert set_res["result"]["allowed_paths"] == [str(docs_sub)], set_res

        # `action="remove"` removes `docs_sub` and restores `HOME_TCC_RESTRICTED`.
        removed = harness.write(
            "home.paths.update",
            "authority",
            caller=harness.operator,
            request_id="r69-remove-sub",
            action="remove",
            path=str(docs_sub),
        )
        assert removed["result"]["allowed_paths"] == [], removed
        assert json.loads(policy_file.read_text(encoding="utf-8")) == {
            "schema_version": 1,
            "allowed_paths": [],
        }

        after_remove_rep = inspect_policy(
            coco_home,
            platform_name="darwin",
            user_home=user_home,
            policy_file=policy_file,
        )
        assert after_remove_rep.get("tcc_restricted") is True, after_remove_rep
        assert after_remove_rep.get("allowed_by_user_policy") is False, after_remove_rep
        with pytest.raises(DeliveryError) as restored_err:
            home_security.require_private_home(coco_home)
        assert restored_err.value.code == "HOME_TCC_RESTRICTED", restored_err.value.as_dict()

        # 5) Strict path validation rejects all unsafe inputs with `INPUT_INVALID` + `field_path`.
        symlink_dir = user_home / "Documents" / "symlink-sub"
        symlink_dir.symlink_to(docs_sub, target_is_directory=True)
        regular_file = user_home / "Documents" / "not-a-dir.txt"
        regular_file.write_text("file\n", encoding="utf-8")

        invalid_paths = [
            "relative/path",
            "/tmp/../etc",
            str(symlink_dir),
            "/",
            str(user_home),
            "",
            "   ",
            "/tmp/bad\x00path",
            "/tmp/bad\npath",
            str(regular_file),
        ]
        for idx, bad_path in enumerate(invalid_paths):
            with pytest.raises(DeliveryError) as bad_err:
                harness.write(
                    "home.paths.update",
                    "authority",
                    caller=harness.operator,
                    request_id=f"r69-bad-path-{idx}",
                    action="add",
                    path=bad_path,
                )
            assert bad_err.value.code == "INPUT_INVALID", (bad_path, bad_err.value.as_dict())
            fp = bad_err.value.details.get("field_path")
            assert isinstance(fp, str) and fp.strip(), (bad_path, bad_err.value.details)
    finally:
        harness.controller.close()


def test_r69_console_home_paths_http_api_auth_and_static_ui_csp(monkeypatch):
    with _short_tmp_dir("cc19-con-") as root:
        fake_home = root / "u"
        extra_dir = fake_home / "Documents" / "allowed-work"
        extra_dir.mkdir(parents=True, mode=0o700)
        policy_file = root / "cfg" / "allowed-paths.json"

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("COCO_ALLOWED_PATHS_FILE", str(policy_file))

        ctrl_root = root / "c"
        ctrl_root.mkdir()
        fixture = ControllerFixture(ctrl_root)
        daemon = None
        client = None
        try:
            fixture.observe_native()
            fixture.controller.close()

            daemon = LocalDelivery(fixture.state_dir, root, fixture.resource_source)
            daemon.start()
            client = _launch_console(daemon, fixture.state_dir)

            # 1) Unauthenticated requests MUST fail with 403 AUTH_REQUIRED.
            st_unauth_get, _, body_unauth_get = client.request("GET", "/api/home-paths", authenticated=False)
            assert st_unauth_get == 403, (st_unauth_get, body_unauth_get)
            assert json.loads(body_unauth_get).get("code") == "AUTH_REQUIRED"

            st_unauth_post, _, body_unauth_post = client.request(
                "POST",
                "/api/home-paths",
                {"request_id": "unauth-1", "action": "add", "path": str(extra_dir)},
                authenticated=False,
            )
            assert st_unauth_post == 403, (st_unauth_post, body_unauth_post)
            assert json.loads(body_unauth_post).get("code") == "AUTH_REQUIRED"

            # 2) Cross-origin POST MUST fail with 403 CONSOLE_ORIGIN_FORBIDDEN.
            st_xorig, _, body_xorig = client.request(
                "POST",
                "/api/home-paths",
                {"request_id": "xorig-1", "action": "add", "path": str(extra_dir)},
                headers={"Origin": "http://evil.example"},
            )
            assert st_xorig == 403, (st_xorig, body_xorig)
            assert json.loads(body_xorig).get("code") == "CONSOLE_ORIGIN_FORBIDDEN"

            # 3) Authenticated GET /api/home-paths returns full policy state.
            st_get, _, body_get = client.request("GET", "/api/home-paths")
            assert st_get == 200, (st_get, body_get)
            _assert_secret_free(body_get, client.secrets + [client.ticket])
            initial_state = json.loads(body_get)
            for key in (
                "current_home",
                "tcc_restricted",
                "allowed_by_user_policy",
                "tcc_protected_roots",
                "allowed_paths",
                "recommended_paths",
                "policy_path",
            ):
                assert key in initial_state, (key, initial_state)
            assert initial_state["allowed_paths"] == [], initial_state

            # 4) Authenticated POST /api/home-paths add -> persisted & visible on GET.
            st_add, _, body_add = client.request(
                "POST",
                "/api/home-paths",
                {"request_id": "console-add-1", "action": "add", "path": str(extra_dir)},
            )
            assert st_add == 200, (st_add, body_add)
            _assert_secret_free(body_add, client.secrets + [client.ticket])
            add_res = _unwrap_result(json.loads(body_add))
            assert str(extra_dir) in (add_res.get("allowed_paths") or []), add_res

            st_get2, _, body_get2 = client.request("GET", "/api/home-paths")
            assert st_get2 == 200, body_get2
            assert str(extra_dir) in json.loads(body_get2)["allowed_paths"]

            # 5) Authenticated POST /api/home-paths invalid path -> 400 INPUT_INVALID + field_path.
            st_bad, _, body_bad = client.request(
                "POST",
                "/api/home-paths",
                {"request_id": "console-bad-1", "action": "add", "path": "relative/not-allowed"},
            )
            assert st_bad == 400, (st_bad, body_bad)
            bad_obj = json.loads(body_bad)
            assert bad_obj.get("code") == "INPUT_INVALID", bad_obj
            assert isinstance(bad_obj.get("field_path"), str) and bad_obj["field_path"].strip(), bad_obj

            # 6) Authenticated POST /api/home-paths remove -> removed & persisted.
            st_rem, _, body_rem = client.request(
                "POST",
                "/api/home-paths",
                {"request_id": "console-rem-1", "action": "remove", "path": str(extra_dir)},
            )
            assert st_rem == 200, (st_rem, body_rem)
            st_get3, _, body_get3 = client.request("GET", "/api/home-paths")
            assert st_get3 == 200, body_get3
            assert json.loads(body_get3)["allowed_paths"] == []

            # 7) Root HTML still served with strict CSP header.
            st_root, raw_headers, html_body = client.raw_request("GET", "/")
            hdrs = {k.lower(): v for k, v in raw_headers}
            assert st_root == 200 and hdrs["content-type"].startswith("text/html")
            csp = hdrs["content-security-policy"]
            assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp and "'unsafe-eval'" not in csp
            _assert_secret_free(html_body, client.secrets + [client.ticket])
        finally:
            if client is not None:
                client.stop()
                client.process.stdout.close()
            if daemon is not None:
                daemon.close()
            try:
                fixture.controller.close()
            except Exception:
                pass

    # 8) Static UI contract (`index.html`, `app.js`, `styles.css`): Chinese path-management UI + strict CSP.
    index_html = (CONSOLE_STATIC / "index.html").read_text(encoding="utf-8")
    app_js = (CONSOLE_STATIC / "app.js").read_text(encoding="utf-8")
    styles_css = (CONSOLE_STATIC / "styles.css").read_text(encoding="utf-8")
    clean_js = _strip_js_comments(app_js)

    assert "额外可用路径" in index_html, "index.html must include Chinese path-management UI (`额外可用路径`)"
    assert "COCO_HOME" in index_html, "index.html must surface current COCO_HOME path safety context"
    assert re.search(r"<input\b", index_html, re.IGNORECASE), "index.html must include input controls"

    assert "/api/home-paths" in clean_js, "app.js must wire path-management UI to `/api/home-paths`"
    assert "allowed_paths" in clean_js, "app.js must consume `allowed_paths`"
    assert re.search(r"\b(?:recommended_paths|tcc_restricted|tcc_protected_roots)\b", clean_js), (
        "app.js must surface TCC safety status or recommended safe paths"
    )
    assert re.search(r"""['"]add['"]""", clean_js) and re.search(r"""['"]remove['"]""", clean_js), (
        "app.js must support interactive add/remove actions against /api/home-paths"
    )

    # Zero strict-CSP violations across index.html, styles.css, and app.js.
    for name, content in (("index.html", index_html), ("styles.css", styles_css), ("app.js", app_js)):
        assert content.strip(), name
        assert "COCO_TOKEN" not in content, f"{name} must never expose COCO_TOKEN"
    for script_match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", index_html, re.IGNORECASE | re.DOTALL):
        attrs, inner = script_match.group(1), script_match.group(2)
        assert re.search(r"\bsrc\s*=", attrs, re.IGNORECASE), f"Inline <script> forbidden: {script_match.group(0)}"
        assert not inner.strip(), f"Non-empty inline <script> forbidden: {inner}"
    assert not re.search(r"<style\b", index_html, re.IGNORECASE), "Inline <style> forbidden in index.html"
    assert not re.search(r"\bstyle\s*=", index_html, re.IGNORECASE), "Inline style= attribute forbidden in index.html"
    assert not re.search(r"\bon[a-z]+\s*=", index_html, re.IGNORECASE), "Inline event handler forbidden in index.html"
    assert not re.search(r"<script\b|<style\b", clean_js, re.IGNORECASE), "Inline script/style forbidden in app.js"
    assert not re.search(r"""\bstyle\s*=\s*['"]""", clean_js, re.IGNORECASE), "Inline style= forbidden in app.js"
    assert not re.search(r"""\bsetAttribute\s*\(\s*['"]style['"]""", clean_js, re.IGNORECASE)
    assert not re.search(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b", clean_js)

    if node := shutil.which("node"):
        chk = subprocess.run([node, "--check", str(CONSOLE_STATIC / "app.js")], capture_output=True, text=True, timeout=10)
        assert chk.returncode == 0, f"app.js syntax error:\n{chk.stderr}"


# =============================================================================
# COCO-BETA-R70: `fresh_workspace`, `STATE_CONFLICT` Revision Hint, `ORACLE_MISMATCH`
# =============================================================================


def test_r70_task_retry_fresh_workspace_clears_binding_preserves_oracle_and_allows_reprepare(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r70-fresh"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [{"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"}],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r70-fresh",
            scope="m19-r70-fresh",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 4, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        for h_name in ("codex_exec", "agy_exec"):
            p.write(
                "resources.observe",
                scope_id="authority",
                observation={"signal": "HOST_EXPOSED", "source": "m19-r70", "harness": h_name},
            )

        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle",
            oracle_id="oracle-r70",
            content="# Frozen R70 Oracle\nVerify fresh_workspace recovery.",
            target_task_ids=["t-test", "dev-core", "dev-ui"],
        )
        assert p.get("dev-ui")["oracle_ref"] == "oracle-r70"
        assert p.get("dev-core")["oracle_ref"] == "oracle-r70"

        runner_caller = Caller("controller-runner", "operator")

        # 1) LOST attempt on `dev-ui` whose worktree directory was deleted on disk.
        ui_before = p.get("dev-ui")
        disp_ui = p.write(
            "task.dispatch",
            task_id="dev-ui",
            expected_revision=ui_before["task_revision"],
            config_groups=["g"],
            workspace_prepare={"branch": "coco/dev-ui", "base_commit": p.base},
            invocation={"mode": "cli", "adapter": "agy_exec", "harness_family": "agy"},
        )
        ui_att = disp_ui["attempt"]
        old_ui_ws = Path(disp_ui["workspace"])
        assert old_ui_ws.is_dir()

        p.write(
            "subagent.confirm_exit",
            caller=runner_caller,
            attempt_id=ui_att["attempt_id"],
            expected_revision=ui_att["revision"],
            evidence_ref=p.object("runner observed lost process without receipt"),
            receipt_missing=True,
        )
        assert p.read("subagent.status", attempt_id=ui_att["attempt_id"])["state"] == "LOST"
        ui_blocked = p.get("dev-ui")
        assert ui_blocked["state"] == "BLOCKED"

        # Physically remove the bound worktree directory and prune Git metadata.
        shutil.rmtree(old_ui_ws)
        git(p.repo, "worktree", "prune")
        assert not old_ui_ws.exists()

        # Retry with `fresh_workspace=True`: clears workspace binding while preserving `oracle_ref`.
        retried_ui = p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=ui_blocked["revision"],
            reason="Recover lost task into a fresh isolated worktree",
            fresh_workspace=True,
        )
        assert retried_ui["state"] == "READY", retried_ui
        assert not retried_ui.get("workspace"), retried_ui
        assert not retried_ui.get("worktree_branch"), retried_ui
        assert not retried_ui.get("worktree_base_commit"), retried_ui
        assert retried_ui.get("oracle_ref") == "oracle-r70", retried_ui

        # Subsequent `workspace.prepare` MUST succeed cleanly without `STATE_CONFLICT`.
        prepared_ui = p.write(
            "workspace.prepare",
            task_id="dev-ui",
            expected_revision=retried_ui["task_revision"],
            branch="coco/dev-ui-fresh",
            base_commit=p.base,
        )
        assert Path(prepared_ui["workspace"]).is_dir(), prepared_ui
        assert prepared_ui["worktree_branch"] == "refs/heads/coco/dev-ui-fresh", prepared_ui
        assert prepared_ui["worktree_base_commit"] == p.base, prepared_ui
        assert prepared_ui.get("oracle_ref") == "oracle-r70", prepared_ui

        # 2) FAILED attempt on `dev-core` whose worktree was removed -> rejects invalid type,
        #    then `fresh_workspace=True` clears binding, preserves `oracle_ref`, and allows clean `workspace.prepare`.
        core_before = p.get("dev-core")
        disp_core = p.write(
            "task.dispatch",
            task_id="dev-core",
            expected_revision=core_before["task_revision"],
            config_groups=["g"],
            workspace_prepare={"branch": "coco/dev-core", "base_commit": p.base},
            invocation={"mode": "cli", "adapter": "agy_exec", "harness_family": "agy"},
        )
        core_att = disp_core["attempt"]
        old_core_ws = Path(disp_core["workspace"])
        p.write(
            "subagent.confirm_exit",
            caller=runner_caller,
            attempt_id=core_att["attempt_id"],
            expected_revision=core_att["revision"],
            evidence_ref=p.object("process exited 1"),
            exit_code=1,
            failure_class="EXECUTION_FAILED",
        )
        shutil.rmtree(old_core_ws)
        git(p.repo, "worktree", "prune")

        core_blocked = p.get("dev-core")
        with pytest.raises(DeliveryError) as bad_fw:
            p.write(
                "task.retry",
                task_id="dev-core",
                expected_revision=core_blocked["revision"],
                reason="Invalid fresh_workspace type",
                fresh_workspace="yes",
            )
        assert bad_fw.value.code == "INPUT_INVALID", bad_fw.value.as_dict()

        retried_core = p.write(
            "task.retry",
            task_id="dev-core",
            expected_revision=core_blocked["revision"],
            reason="Rebuild failed task worktree",
            fresh_workspace=True,
        )
        assert retried_core["state"] == "READY"
        assert not retried_core.get("workspace") and not retried_core.get("worktree_branch")
        assert retried_core.get("oracle_ref") == "oracle-r70"

        prepared_core = p.write(
            "workspace.prepare",
            task_id="dev-core",
            expected_revision=retried_core["task_revision"],
            branch="coco/dev-core-fresh",
            base_commit=p.base,
        )
        assert Path(prepared_core["workspace"]).is_dir()
        assert prepared_core["worktree_branch"] == "refs/heads/coco/dev-core-fresh"
        assert prepared_core.get("oracle_ref") == "oracle-r70"
    finally:
        harness.controller.close()


def test_r70_state_conflict_revision_hints_and_wave_start_oracle_mismatch(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r70-guard"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [
                {"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"},
                {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
            ],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r70-guard",
            scope="m19-r70-guard",
            tasks=[
                task("t-oracle-a", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-oracle-b", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"])
                | {
                    "role": "develop",
                    "kind": "change",
                    "deliver_to": "local",
                    "resource_policy": {"constraints": {"harness": "codex_exec"}},
                },
                task("dev-ui", owned_paths=["public"])
                | {
                    "role": "develop",
                    "kind": "change",
                    "deliver_to": "local",
                    "resource_policy": {"constraints": {"harness": "agy_exec"}},
                },
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 4, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        for h_name in ("codex_exec", "agy_exec"):
            p.write(
                "resources.observe",
                scope_id="authority",
                observation={"signal": "HOST_EXPOSED", "source": "m19-r70", "harness": h_name},
            )

        # Register frozen `oracle-a` bound initially only to `t-test`.
        oracle_a = _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle-a",
            oracle_id="oracle-a",
            content="# Oracle A\nPrimary test and backend contract.",
            target_task_ids=["t-test"],
        )

        # 1) `oracle.bind` revision mismatch MUST include `current_revision` and `expected_revision`.
        wrong_oracle_rev = oracle_a["revision"] + 5
        with pytest.raises(DeliveryError) as bind_conflict:
            p.write(
                "oracle.bind",
                oracle_id="oracle-a",
                expected_revision=wrong_oracle_rev,
                target_task_ids=["dev-core"],
            )
        assert bind_conflict.value.code == "STATE_CONFLICT", bind_conflict.value.as_dict()
        assert bind_conflict.value.details.get("current_revision") == oracle_a["revision"], bind_conflict.value.details
        assert bind_conflict.value.details.get("expected_revision") == wrong_oracle_rev, bind_conflict.value.details

        # Using the returned `current_revision` binds `dev-core` cleanly.
        p.write(
            "oracle.bind",
            oracle_id="oracle-a",
            expected_revision=bind_conflict.value.details["current_revision"],
            target_task_ids=["dev-core"],
        )
        assert p.get("dev-core")["oracle_ref"] == "oracle-a"

        # 2) Task CAS revision mismatch (`task.retry`) also reports `current_revision` and `expected_revision`.
        dev_core_rec = p.get("dev-core")
        wrong_task_rev = dev_core_rec["revision"] + 9
        with pytest.raises(DeliveryError) as task_conflict:
            p.write(
                "task.retry",
                task_id="dev-core",
                expected_revision=wrong_task_rev,
                reason="Check CAS hint",
            )
        assert task_conflict.value.code == "STATE_CONFLICT", task_conflict.value.as_dict()
        assert task_conflict.value.details.get("current_revision") == dev_core_rec["revision"], task_conflict.value.details
        assert task_conflict.value.details.get("expected_revision") == wrong_task_rev, task_conflict.value.details

        # 3) Register a DIFFERENT frozen `oracle-b` bound to `dev-ui`.
        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle-b",
            oracle_id="oracle-b",
            content="# Oracle B\nSeparate conflicting oracle for dev-ui.",
            target_task_ids=["dev-ui"],
        )
        assert p.get("t-test")["oracle_ref"] == "oracle-a"
        assert p.get("dev-core")["oracle_ref"] == "oracle-a"
        assert p.get("dev-ui")["oracle_ref"] == "oracle-b"

        # 4) Pending Develop task Oracle mismatch fails closed on `wave.start(auto_verify=True)`.
        with pytest.raises(DeliveryError) as pending_mismatch:
            p.write(
                "wave.start",
                config_groups=["g"],
                task_ids=["t-test", "dev-core", "dev-ui"],
                auto_verify=True,
            )
        assert pending_mismatch.value.code == "ORACLE_MISMATCH", pending_mismatch.value.as_dict()
        assert pending_mismatch.value.details.get("expected_oracle_id") == "oracle-a", pending_mismatch.value.details
        assert "dev-ui" in (pending_mismatch.value.details.get("mismatched_task_ids") or []), (
            pending_mismatch.value.details
        )

        # 5) Watched `cli_sandbox` Develop attempt (`dev-ui` via `agy_exec` while caller is `codex`)
        #    with mismatched `oracle_ref` fails closed on `wave.start(auto_verify=True)`.
        acq_ui = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["dev-ui"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        assert len(acq_ui["granted"]) == 1, acq_ui
        assert acq_ui["granted"][0]["execution_mode"] == "cli_sandbox", acq_ui

        with pytest.raises(DeliveryError) as watched_mismatch:
            p.write("wave.start", config_groups=["g"], auto_verify=True)
        assert watched_mismatch.value.code == "ORACLE_MISMATCH", watched_mismatch.value.as_dict()
        assert watched_mismatch.value.details.get("expected_oracle_id") == "oracle-a", watched_mismatch.value.details
        assert "dev-ui" in (watched_mismatch.value.details.get("mismatched_task_ids") or []), (
            watched_mismatch.value.details
        )

        # 6) `wave.start(auto_verify=False)` is NOT blocked by auto-verify Oracle mismatch.
        started_no_verify = p.write("wave.start", config_groups=["g"], auto_verify=False)
        assert started_no_verify["status"] == "RUNNING", started_no_verify
        assert acq_ui["granted"][0]["attempt_id"] in (started_no_verify.get("watched_attempt_ids") or []), (
            started_no_verify
        )
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R71: `ui_locale`, Pure Backend Shared Module Heuristic, Truncation Guard
# =============================================================================


def test_r71_design_brief_ui_locale_prompt_fidelity_backend_heuristic_and_truncation_boundary(tmp_path):
    # 1) `architect.validate_design_brief` accepts valid `ui_locale` and rejects invalid values.
    base_brief = _sample_design_brief(include_tokens=True)
    assert "ui_locale" not in architect.validate_design_brief(base_brief)

    for valid_locale in ("zh-CN", "en-US", "ja-JP", "auto", "zh", "en"):
        validated = architect.validate_design_brief({**base_brief, "ui_locale": valid_locale})
        assert validated.get("ui_locale") == valid_locale, (valid_locale, validated)

    wp = _sample_workpacks_payload()
    wp["design_brief"] = {**base_brief, "ui_locale": "zh-CN"}
    validated_wp = architect.extract_and_validate_workpacks(wp)
    assert validated_wp["design_brief"]["ui_locale"] == "zh-CN", validated_wp["design_brief"]

    for invalid_locale in ("bad locale!", "", "   ", 123, True, None, "zh/CN", "12345"):
        with pytest.raises(DeliveryError) as loc_err:
            architect.validate_design_brief({**base_brief, "ui_locale": invalid_locale})
        assert loc_err.value.code == "INPUT_INVALID", (invalid_locale, loc_err.value.as_dict())
        fp = loc_err.value.details.get("field_path") or ""
        assert fp.endswith("/ui_locale"), (invalid_locale, loc_err.value.details)

    # 2) `_build_prompt` renders `UI Locale: zh-CN` and user-language fidelity guidance
    #    for both `t-oracle` (`test`/`analysis`) and UI `develop` tasks.
    oracle_ctx = _sample_context(
        workspace=tmp_path,
        task_id="t-oracle",
        attempt_id="att-r71-oracle",
        role="test",
        kind="analysis",
        owned_paths=[],
        delivery_mode="quality",
    )
    oracle_prompt = cli_harnesses._build_prompt(oracle_ctx, None)
    assert "ui_locale" in oracle_prompt, oracle_prompt
    assert re.search(r"(?i)(user[- ]facing|original|baseline|language|locale)", oracle_prompt), oracle_prompt

    zh_brief = {**base_brief, "ui_locale": "zh-CN"}
    ui_ctx = _sample_context(
        workspace=tmp_path,
        task_id="dev-ui",
        attempt_id="att-r71-ui",
        role="develop",
        kind="change",
        owned_paths=["public/index.html", "public/app.mjs"],
        delivery_mode="quality",
        extra_inputs={"oracle_design_brief": zh_brief},
    )
    ui_prompt = cli_harnesses._build_prompt(ui_ctx, "# Frozen Oracle\nUI contract.")
    assert "Oracle Design Brief:" in ui_prompt, ui_prompt
    assert "UI Locale: zh-CN" in ui_prompt, ui_prompt
    assert re.search(r"(?i)ui_locale|UI Locale", ui_prompt), ui_prompt
    assert re.search(r"(?i)(english|user[- ]facing|labels|navigation|language)", ui_prompt), ui_prompt

    # 3) `_is_pure_backend_develop_task` classifies shared pure-logic modules under `public/`
    #    as pure backend (`True`) and skips `Oracle Design Brief`, while keeping real UI files (`False`).
    for pure_backend_paths in (
        ["server", "public/core.mjs"],
        ["server", "public/domain.js"],
        ["backend", "public/utils.ts"],
        ["server", "public/schema.mjs"],
    ):
        be_ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-backend",
            attempt_id="att-r71-be",
            role="develop",
            kind="change",
            owned_paths=pure_backend_paths,
            delivery_mode="quality",
            extra_inputs={"oracle_design_brief": zh_brief},
        )
        assert cli_harnesses._is_pure_backend_develop_task(be_ctx) is True, (
            f"Expected pure backend True for {pure_backend_paths}"
        )

    be_shared_ctx = _sample_context(
        workspace=tmp_path,
        task_id="dev-backend",
        attempt_id="att-r71-be-shared",
        role="develop",
        kind="change",
        owned_paths=["server", "public/core.mjs"],
        delivery_mode="quality",
        extra_inputs={"oracle_design_brief": zh_brief},
    )
    be_prompt = cli_harnesses._build_prompt(be_shared_ctx, "# Frozen Oracle\nBackend API contract.")
    assert "Oracle Design Brief:" not in be_prompt, be_prompt
    assert "UI Locale: zh-CN" not in be_prompt, be_prompt
    assert "coco-ui-mock-preview" not in be_prompt, be_prompt

    for ui_paths in (
        ["public/index.html", "public/app.mjs"],
        ["public/styles.css"],
        ["server", "public/app.js"],
        ["server", "public/index.mjs"],
        ["server", "public/main.ts"],
        ["server", "public/ui.mjs"],
        ["server", "public/view-list.mjs"],
        ["server", "public/page-home.mjs"],
        ["public"],
    ):
        non_be_ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-ui",
            attempt_id="att-r71-non-be",
            role="develop",
            kind="change",
            owned_paths=ui_paths,
            delivery_mode="quality",
        )
        assert cli_harnesses._is_pure_backend_develop_task(non_be_ctx) is False, (
            f"Expected pure backend False for UI paths {ui_paths}"
        )

    # 4) M20 R75 supersedes the hard truncation at 8000 characters with Option B.
    intent_path = REPO_ROOT / "controller" / "intent.py"
    intent_tree = ast.parse(intent_path.read_text(encoding="utf-8"), filename=str(intent_path))
    grant_lease = next(node for node in intent_tree.body if isinstance(node, ast.FunctionDef) and node.name == "_grant_lease")
    resolve_oracle = next(
        node for node in ast.walk(grant_lease)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_resolve_oracle_document"
    )
    keywords = {kw.arg: kw.value for kw in resolve_oracle.keywords}
    max_chars = keywords.get("max_chars")
    reference_dir = keywords.get("reference_dir")
    strip_workpacks = keywords.get("strip_workpacks")
    assert isinstance(max_chars, ast.Constant) and max_chars.value == 8000
    assert isinstance(reference_dir, ast.Name) and reference_dir.id == "folder"
    assert isinstance(strip_workpacks, ast.Constant) and strip_workpacks.value is True


# =============================================================================
# COCO-BETA-R72: ESM-Safe `--click-text`, `click_text_matched`, Mobile Form A4
# =============================================================================


def test_r72_ui_probe_esm_safe_click_text_match_telemetry_and_local_verification_forwarding(tmp_path, monkeypatch):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit verification")

    with _esm_spa_server(boot_delay_sec=0.05) as base_url:
        # 1) Single-viewport `--click-text Templates` waits for ES module listener binding,
        #    switches the active view, reflects updated DOM, and returns `click_text_matched: True`.
        rc_hit, res_hit = ui_probe.run_probe(
            [
                "--url",
                base_url,
                "--viewport",
                "1440x900",
                "--click-text",
                "Templates",
                "--wait-ms",
                "300",
                "--audit",
                "--eval-js",
                "document.getElementById('view').innerText",
            ]
        )
        assert rc_hit == 0 and res_hit["ok"] is True, res_hit
        assert res_hit.get("click_text_matched") is True, res_hit
        assert "Templates Catalog" in str(res_hit.get("eval_result") or ""), res_hit
        assert res_hit["dom_metrics"].get("title") == "Templates View", res_hit

        # 2) Non-existent target `--click-text NonExistentTab` reports `click_text_matched: False`
        #    and leaves initial DOM unchanged.
        rc_miss, res_miss = ui_probe.run_probe(
            [
                "--url",
                base_url,
                "--viewport",
                "1440x900",
                "--click-text",
                "NonExistentTab",
                "--wait-ms",
                "300",
                "--audit",
                "--eval-js",
                "document.getElementById('view').innerText",
            ]
        )
        assert rc_miss == 0 and res_miss["ok"] is True, res_miss
        assert res_miss.get("click_text_matched") is False, res_miss
        assert "Overview Workspace" in str(res_miss.get("eval_result") or ""), res_miss

        # 3) Multi-viewport `--click-text Templates` propagates `click_text_matched` boolean.
        rc_multi, res_multi = ui_probe.run_probe(
            [
                "--url",
                base_url,
                "--viewports",
                "1440x900,390x844",
                "--click-text",
                "Templates",
                "--wait-ms",
                "300",
                "--audit",
            ]
        )
        assert rc_multi == 0 and res_multi["ok"] is True, res_multi
        assert res_multi.get("click_text_matched") is True, res_multi
        assert all(vp.get("click_text_matched") is True for vp in (res_multi.get("viewports") or [])), res_multi

    # 4) `local_verification._run_ui_probe` exposes `click_text` + `click_text_matched` per view
    #    and surfaces an explicit warning/diagnostic when a configured `click_text` did not match.
    repo = tmp_path / "repo-r72-lv"
    repo.mkdir()
    (repo / "index.html").write_text("<!doctype html><html><body><h1>LV</h1></body></html>", encoding="utf-8")
    scratch = tmp_path / "scratch-r72-lv"
    scratch.mkdir()
    home = tmp_path / "home-r72-lv"
    home.mkdir(mode=0o700)
    png_bytes = _make_png_with_ancillary_text("r72-view")

    def fake_run_probe(argv: list[str]) -> tuple[int, dict]:
        out_arg = argv[argv.index("--out") + 1]
        click_val = argv[argv.index("--click-text") + 1] if "--click-text" in argv else None
        matched = click_val == "Templates" if click_val is not None else None
        vp_out = Path(out_arg)
        vp_out.parent.mkdir(parents=True, exist_ok=True)
        vp_out.write_bytes(png_bytes)
        entry = {
            "ok": True,
            "viewport": {"width": 1440, "height": 900},
            "screenshot_path": str(vp_out.resolve()),
            "console_errors": [],
            "page_errors": [],
            "dom_metrics": {
                "title": "LV",
                "root_text_len": 20,
                "scroll_width": 1440,
                "client_width": 1440,
                "horizontal_overflow": False,
                "interactive_count": 2,
            },
            "eval_result": None,
            "audit": {
                "zero_size_interactive_count": 0,
                "small_tap_target_count": 0,
                "css_custom_property_count": 4,
                "body_contrast_ok": True,
                "ergonomics": {"applicable": False, "signals": [], "visual_telemetry": {}},
                "ergonomics_warnings": [],
            },
            "audit_passed": True,
            "audit_issues": [],
        }
        payload = {
            "ok": True,
            "engine": "macos-webkit",
            "target": str(repo / "index.html"),
            "viewports": [entry],
            "audit_passed": True,
            "audit_issues": [],
            "ergonomics_warnings": [],
        }
        if click_val is not None:
            entry["click_text_matched"] = matched
            payload["click_text_matched"] = matched
        return 0, payload

    monkeypatch.setattr(ui_probe, "run_probe", fake_run_probe)
    settings = {
        "html": "index.html",
        "viewports": ["1440x900"],
        "inline_assets": False,
        "audit": True,
        "strict_ergonomics": False,
        "eval_js": None,
        "views": [
            {"name": "templates_tab", "click_text": "Templates"},
            {"name": "missing_tab", "click_text": "NonExistentTab"},
        ],
    }
    receipt = local_verification._run_ui_probe(repo, settings, scratch, {}, home=home, scope="m19-r72")
    views_by_name = {v["name"]: v for v in (receipt.get("views") or [])}
    assert views_by_name["templates_tab"].get("click_text") == "Templates", views_by_name
    assert views_by_name["templates_tab"].get("click_text_matched") is True, views_by_name
    assert views_by_name["missing_tab"].get("click_text") == "NonExistentTab", views_by_name
    assert views_by_name["missing_tab"].get("click_text_matched") is False, views_by_name

    combined_diags = list(receipt.get("audit_issues") or []) + list(receipt.get("ergonomics_warnings") or [])
    assert any("NonExistentTab" in d or "click_text" in d.lower() for d in combined_diags), (
        f"Unmatched click_text must emit explicit diagnostic/warning, got receipt={receipt!r}"
    )


def test_r72_ui_probe_click_text_waits_for_slow_esm_async_boot_fetch():
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit verification")

    # Boot fetch exceeds the initial 200ms pre-click delay; ProbeRunner must still wait
    # for the in-flight ES module fetch to settle before clicking `Templates`.
    with _esm_spa_server(boot_delay_sec=0.35) as base_url:
        rc, res = ui_probe.run_probe(
            [
                "--url",
                base_url,
                "--viewport",
                "1440x900",
                "--click-text",
                "Templates",
                "--wait-ms",
                "300",
                "--audit",
                "--eval-js",
                "document.getElementById('view').innerText",
            ]
        )
        assert rc == 0 and res["ok"] is True, res
        assert res.get("click_text_matched") is True, res
        assert "Templates Catalog" in str(res.get("eval_result") or ""), res
        assert res["dom_metrics"].get("title") == "Templates View", res


def test_r72_ui_probe_mobile_multi_control_form_a4_focal_count_and_boundaries(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit verification")

    form_html = tmp_path / "mobile-long-form.html"
    form_html.write_text(MOBILE_LONG_FORM_BELOW_FOLD_CTA_HTML, encoding="utf-8")

    # 1) Mobile 390x844 multi-control form (`>= 4` visible controls, primary submit CTA
    #    naturally below the 844px fold and unobstructed):
    #    MUST NOT emit `A4_FOCAL_COUNT`, and MUST record `mobile_below_fold_form_cta: True`.
    rc_mob, res_mob = ui_probe.run_probe(
        ["--html", str(form_html), "--viewport", "390x844", "--audit", "--strict-ergonomics"]
    )
    assert rc_mob == 0 and res_mob["ok"] is True, res_mob
    mob_audit = res_mob.get("audit") or {}
    mob_erg = mob_audit.get("ergonomics") or {}
    mob_cta = mob_erg.get("primary_cta") or {}
    assert mob_cta.get("found") is True, mob_cta
    assert mob_cta.get("occluded") is False, mob_cta
    assert mob_cta.get("above_fold") is False, f"Fixture CTA must sit naturally below 844px fold: {mob_cta}"

    mob_sig_ids = {s.get("id") for s in (mob_erg.get("signals") or []) if isinstance(s, dict)}
    mob_warns = list(mob_audit.get("ergonomics_warnings") or [])
    assert "A4_FOCAL_COUNT" not in mob_sig_ids, (mob_erg, mob_warns)
    assert not any("A4_FOCAL_COUNT" in w for w in mob_warns), mob_warns
    mob_telemetry = mob_erg.get("visual_telemetry") or {}
    assert mob_telemetry.get("mobile_below_fold_form_cta") is True, mob_telemetry

    # 2) Desktop 1440x900 (>= 500px) with the same below-fold CTA STILL emits `A4_FOCAL_COUNT`
    #    and does NOT set `mobile_below_fold_form_cta: True`.
    rc_desk, res_desk = ui_probe.run_probe(
        ["--html", str(form_html), "--viewport", "1440x900", "--audit", "--strict-ergonomics"]
    )
    assert rc_desk == 0 and res_desk["ok"] is True, res_desk
    desk_audit = res_desk.get("audit") or {}
    desk_erg = desk_audit.get("ergonomics") or {}
    desk_sig_ids = {s.get("id") for s in (desk_erg.get("signals") or []) if isinstance(s, dict)}
    assert "A4_FOCAL_COUNT" in desk_sig_ids, (desk_erg, desk_audit.get("ergonomics_warnings"))
    assert (desk_erg.get("visual_telemetry") or {}).get("mobile_below_fold_form_cta") is not True, desk_erg

    # 3) Mobile 390x844 with > 3 above-fold saturated filled buttons STILL emits `A4_FOCAL_COUNT`.
    many_html = tmp_path / "mobile-too-many-focal.html"
    many_html.write_text(MOBILE_TOO_MANY_FOCAL_HTML, encoding="utf-8")
    rc_many, res_many = ui_probe.run_probe(
        ["--html", str(many_html), "--viewport", "390x844", "--audit", "--strict-ergonomics"]
    )
    assert rc_many == 0 and res_many["ok"] is True, res_many
    many_audit = res_many.get("audit") or {}
    many_sig_ids = {s.get("id") for s in ((many_audit.get("ergonomics") or {}).get("signals") or []) if isinstance(s, dict)}
    assert "A4_FOCAL_COUNT" in many_sig_ids, (many_audit, many_sig_ids)


# =============================================================================
# COCO-BETA-R73: `agy_exec` Retry Resume + Parallel Hybrid Skills Budget
# =============================================================================


def test_r73_agy_exec_retry_resume_conversation_id_and_transparent_fallback(tmp_path, monkeypatch):
    # --- Part 1: Controller `task.retry` populates `resume_conversation_id` safely ---
    ctrl_dir = tmp_path / "ctrl-r73-resume"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [{"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"}],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r73-resume",
            scope="m19-r73-resume",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 2, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        for h_name in ("codex_exec", "agy_exec"):
            p.write(
                "resources.observe",
                scope_id="authority",
                observation={"signal": "HOST_EXPOSED", "source": "m19-r73", "harness": h_name},
            )
        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle",
            oracle_id="oracle-r73",
            content="# Frozen R73 Oracle\nVerify agy_exec retry resume.",
            target_task_ids=["dev-ui"],
        )

        runner_caller = Caller("controller-runner", "operator")
        t0 = p.get("dev-ui")
        disp1 = p.write(
            "task.dispatch",
            task_id="dev-ui",
            expected_revision=t0["task_revision"],
            config_groups=["g"],
            max_attempts_per_candidate=6,
            max_total_attempts=6,
            workspace_prepare={"branch": "coco/dev-ui", "base_commit": p.base},
            invocation={"mode": "cli", "adapter": "agy_exec", "harness_family": "agy"},
        )
        att1 = disp1["attempt"]
        aid1 = att1["attempt_id"]

        # Write valid regular `spool/<aid1>/progress.json` containing `conversation_id`.
        spool1 = harness.state_dir / "spool" / aid1
        spool1.mkdir(parents=True, exist_ok=True)
        (spool1 / "progress.json").write_text(
            json.dumps(
                {
                    "adapter": "agy_exec",
                    "conversation_id": "conv-m19-resume-77",
                    "step_index": 3,
                    "step_type": "EDIT_FILE",
                    "step_state": "RUNNING",
                    "updated_at": 1765250000.0,
                }
            ),
            encoding="utf-8",
        )
        p.write(
            "subagent.confirm_exit",
            caller=runner_caller,
            attempt_id=aid1,
            expected_revision=att1["revision"],
            evidence_ref=p.object("attempt 1 failed"),
            exit_code=1,
            failure_class="EXECUTION_FAILED",
        )

        # (a) Same intact worktree (`fresh_workspace=False`) -> populates `resume_conversation_id`.
        t1 = p.get("dev-ui")
        p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=t1["revision"],
            reason="Retry in same worktree to reuse prompt cache",
            fresh_workspace=False,
        )
        t1_ready = p.get("dev-ui")
        disp2 = p.write(
            "task.dispatch",
            task_id="dev-ui",
            expected_revision=t1_ready["task_revision"],
            config_groups=["g"],
            max_attempts_per_candidate=6,
            max_total_attempts=6,
            invocation={"mode": "cli", "adapter": "agy_exec", "harness_family": "agy"},
        )
        ctx2 = p.read("task.context", task_id="dev-ui")
        assert (ctx2.get("retry_context") or {}).get("resume_conversation_id") == "conv-m19-resume-77", ctx2

        # (b) Symlinked `progress.json` MUST be ignored (no `resume_conversation_id`).
        att2 = disp2["attempt"]
        aid2 = att2["attempt_id"]
        spool2 = harness.state_dir / "spool" / aid2
        spool2.mkdir(parents=True, exist_ok=True)
        external_prog = tmp_path / "external-r73-progress.json"
        external_prog.write_text(
            json.dumps({"adapter": "agy_exec", "conversation_id": "conv-symlink-forbidden"}),
            encoding="utf-8",
        )
        (spool2 / "progress.json").symlink_to(external_prog)
        p.write(
            "subagent.confirm_exit",
            caller=runner_caller,
            attempt_id=aid2,
            expected_revision=att2["revision"],
            evidence_ref=p.object("attempt 2 failed"),
            exit_code=1,
            failure_class="EXECUTION_FAILED",
        )
        t2 = p.get("dev-ui")
        p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=t2["revision"],
            reason="Retry after symlinked progress",
            fresh_workspace=False,
        )
        t2_ready = p.get("dev-ui")
        disp3 = p.write(
            "task.dispatch",
            task_id="dev-ui",
            expected_revision=t2_ready["task_revision"],
            config_groups=["g"],
            max_attempts_per_candidate=6,
            max_total_attempts=6,
            invocation={"mode": "cli", "adapter": "agy_exec", "harness_family": "agy"},
        )
        ctx3 = p.read("task.context", task_id="dev-ui")
        assert not (ctx3.get("retry_context") or {}).get("resume_conversation_id"), ctx3

        # (c) `fresh_workspace=True` MUST NOT populate `resume_conversation_id`, even when
        #     previous `progress.json` has a valid regular `conversation_id`.
        att3 = disp3["attempt"]
        aid3 = att3["attempt_id"]
        spool3 = harness.state_dir / "spool" / aid3
        spool3.mkdir(parents=True, exist_ok=True)
        (spool3 / "progress.json").write_text(
            json.dumps({"adapter": "agy_exec", "conversation_id": "conv-must-not-resume-fresh"}),
            encoding="utf-8",
        )
        p.write(
            "subagent.confirm_exit",
            caller=runner_caller,
            attempt_id=aid3,
            expected_revision=att3["revision"],
            evidence_ref=p.object("attempt 3 failed"),
            exit_code=1,
            failure_class="EXECUTION_FAILED",
        )
        t3 = p.get("dev-ui")
        retried_fresh = p.write(
            "task.retry",
            task_id="dev-ui",
            expected_revision=t3["revision"],
            reason="Reset to fresh workspace without resuming old conversation",
            fresh_workspace=True,
        )
        prepared_fresh = p.write(
            "workspace.prepare",
            task_id="dev-ui",
            expected_revision=retried_fresh["task_revision"],
            branch="coco/dev-ui-r73-fresh",
            base_commit=p.base,
        )
        p.write(
            "task.dispatch",
            task_id="dev-ui",
            expected_revision=prepared_fresh["task_revision"],
            config_groups=["g"],
            max_attempts_per_candidate=6,
            max_total_attempts=6,
            invocation={"mode": "cli", "adapter": "agy_exec", "harness_family": "agy"},
        )
        ctx4 = p.read("task.context", task_id="dev-ui")
        assert not (ctx4.get("retry_context") or {}).get("resume_conversation_id"), ctx4
    finally:
        harness.controller.close()

    # --- Part 2: `_run_agy_exec` `--resume <conversation_id>` + transparent fallback ---
    monkeypatch.setattr(cli_harnesses, "_fetch_oracle", lambda _ctx: None)
    monkeypatch.setattr(
        cli_harnesses,
        "_put_object",
        lambda _ctx, content: hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )

    # (a) Direct `--resume` succeeds on first invocation.
    ws_ok = tmp_path / "ws-r73-ok"
    _init_git_worktree(ws_ok, {"public/app.mjs": "export const v = 1;\n"})
    ok_log = tmp_path / "r73-ok.jsonl"
    mock_ok_agy = _make_executable(
        tmp_path / "bin-r73-ok" / "agy",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
with Path({str(ok_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv}}) + '\\n')
Path('public/app.mjs').write_text('export const v = 2;\\n', encoding='utf-8')
print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'conv-r73-direct-1', 'status': 'SUCCESS', 'response': 'Resumed OK'}}}}))
""",
    )
    ctx_ok = _sample_context(
        workspace=ws_ok,
        task_id="dev-ui",
        attempt_id="att-r73-ok",
        role="develop",
        kind="change",
        owned_paths=["public"],
        retry_context={
            "retry_reason": "Polish layout",
            "prior_attempt_id": "att-prev-1",
            "resume_conversation_id": "conv-r73-direct-1",
        },
    )
    rc_ok, res_ok, out_ok = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_ok_agy,
        context=ctx_ok,
        requested_model="gemini-4-hydrogen",
        requested_effort="xhigh",
        case_dir=tmp_path / "case-r73-ok",
    )
    assert rc_ok == 0 and res_ok.is_file() and not out_ok.exists(), (
        out_ok.read_text(encoding="utf-8") if out_ok.exists() else rc_ok
    )
    ok_calls = _read_jsonl(ok_log)
    assert len(ok_calls) == 1, ok_calls
    ok_argv = ok_calls[0]["argv"]
    ok_flags = ok_argv[: ok_argv.index("-p")]
    assert "--resume" in ok_flags and ok_flags[ok_flags.index("--resume") + 1] == "conv-r73-direct-1", ok_argv

    # (b) `--resume` exits non-zero -> automatically falls back to fresh call without `--resume` and succeeds.
    ws_fb = tmp_path / "ws-r73-fb"
    _init_git_worktree(ws_fb, {"public/app.mjs": "export const v = 1;\n"})
    fb_log = tmp_path / "r73-fb.jsonl"
    mock_fb_agy = _make_executable(
        tmp_path / "bin-r73-fb" / "agy",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
with Path({str(fb_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv}}) + '\\n')
if '--resume' in argv:
    sys.stderr.write('Error: upstream conversation expired\\n')
    raise SystemExit(1)
Path('public/app.mjs').write_text('export const v = 3;\\n', encoding='utf-8')
print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'conv-r73-fresh-2', 'status': 'SUCCESS', 'response': 'Fallback OK'}}}}))
""",
    )
    ctx_fb = _sample_context(
        workspace=ws_fb,
        task_id="dev-ui",
        attempt_id="att-r73-fb",
        role="develop",
        kind="change",
        owned_paths=["public"],
        retry_context={
            "retry_reason": "Retry after expired session",
            "prior_attempt_id": "att-prev-2",
            "resume_conversation_id": "conv-r73-expired-2",
        },
    )
    rc_fb, res_fb, out_fb = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_fb_agy,
        context=ctx_fb,
        requested_model="gemini-4-hydrogen",
        requested_effort="xhigh",
        case_dir=tmp_path / "case-r73-fb",
    )
    assert rc_fb == 0 and res_fb.is_file() and not out_fb.exists(), (
        out_fb.read_text(encoding="utf-8") if out_fb.exists() else rc_fb
    )
    fb_calls = _read_jsonl(fb_log)
    assert len(fb_calls) == 2, f"Expected 1 resumed attempt + 1 fresh fallback, got {fb_calls!r}"
    first_flags = fb_calls[0]["argv"][: fb_calls[0]["argv"].index("-p")]
    second_flags = fb_calls[1]["argv"][: fb_calls[1]["argv"].index("-p")]
    assert "--resume" in first_flags and first_flags[first_flags.index("--resume") + 1] == "conv-r73-expired-2", (
        fb_calls[0]
    )
    assert "--resume" not in second_flags, fb_calls[1]

    # (c) `--resume` exits 0 without valid JSON -> also falls back cleanly without `--resume`.
    ws_badjson = tmp_path / "ws-r73-badjson"
    _init_git_worktree(ws_badjson, {"public/app.mjs": "export const v = 1;\n"})
    bj_log = tmp_path / "r73-badjson.jsonl"
    mock_bj_agy = _make_executable(
        tmp_path / "bin-r73-bj" / "agy",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
with Path({str(bj_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv}}) + '\\n')
if '--resume' in argv:
    print('not valid json output')
    raise SystemExit(0)
Path('public/app.mjs').write_text('export const v = 4;\\n', encoding='utf-8')
print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'conv-r73-fresh-3', 'status': 'SUCCESS', 'response': 'Recovered from invalid JSON'}}}}))
""",
    )
    ctx_bj = _sample_context(
        workspace=ws_badjson,
        task_id="dev-ui",
        attempt_id="att-r73-bj",
        role="develop",
        kind="change",
        owned_paths=["public"],
        retry_context={
            "retry_reason": "Retry after non-json resume",
            "prior_attempt_id": "att-prev-3",
            "resume_conversation_id": "conv-r73-nonjson-3",
        },
    )
    rc_bj, res_bj, out_bj = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_bj_agy,
        context=ctx_bj,
        requested_model="gemini-4-hydrogen",
        requested_effort="xhigh",
        case_dir=tmp_path / "case-r73-bj",
    )
    assert rc_bj == 0 and res_bj.is_file() and not out_bj.exists(), (
        out_bj.read_text(encoding="utf-8") if out_bj.exists() else rc_bj
    )
    bj_calls = _read_jsonl(bj_log)
    assert len(bj_calls) == 2, bj_calls
    assert "--resume" in bj_calls[0]["argv"] and "--resume" not in bj_calls[1]["argv"], bj_calls

    # (d) Without `resume_conversation_id`, `--resume` is NOT passed.
    ws_nores = tmp_path / "ws-r73-nores"
    _init_git_worktree(ws_nores, {"public/app.mjs": "export const v = 1;\n"})
    nores_log = tmp_path / "r73-nores.jsonl"
    mock_nores_agy = _make_executable(
        tmp_path / "bin-r73-nores" / "agy",
        f"""
import json, sys
from pathlib import Path
with Path({str(nores_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:]}}) + '\\n')
Path('public/app.mjs').write_text('export const v = 5;\\n', encoding='utf-8')
print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'conv-r73-new-4', 'status': 'SUCCESS', 'response': 'Fresh OK'}}}}))
""",
    )
    ctx_nores = _sample_context(
        workspace=ws_nores,
        task_id="dev-ui",
        attempt_id="att-r73-nores",
        role="develop",
        kind="change",
        owned_paths=["public"],
        retry_context={"retry_reason": "Fresh workspace retry", "prior_attempt_id": "att-prev-4"},
    )
    rc_nr, res_nr, out_nr = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_nores_agy,
        context=ctx_nores,
        requested_model="gemini-4-hydrogen",
        requested_effort="xhigh",
        case_dir=tmp_path / "case-r73-nores",
    )
    assert rc_nr == 0 and res_nr.is_file() and not out_nr.exists()
    nr_calls = _read_jsonl(nores_log)
    assert len(nr_calls) == 1 and "--resume" not in nr_calls[0]["argv"], nr_calls


def test_r73_skills_readme_m19_parallel_hybrid_tcc_locale_budget_and_zero_overfitting():
    skills_dir = REPO_ROOT / "skills"
    skill_path = skills_dir / "SKILL.md"
    leader_path = skills_dir / "roles" / "leader.md"
    readme_path = REPO_ROOT / "README.md"

    skill_bytes = len(skill_path.read_bytes())
    leader_bytes = len(leader_path.read_bytes())
    combined_bytes = skill_bytes + leader_bytes
    assert combined_bytes <= 22_000, (
        f"Expected skills/SKILL.md ({skill_bytes} B) + skills/roles/leader.md ({leader_bytes} B) "
        f"= {combined_bytes} B <= 22,000 B"
    )

    skill_md = skill_path.read_text(encoding="utf-8")
    leader_md = leader_path.read_text(encoding="utf-8")
    test_md = (skills_dir / "roles" / "test.md").read_text(encoding="utf-8")
    develop_md = (skills_dir / "roles" / "develop.md").read_text(encoding="utf-8")
    integrate_md = (skills_dir / "roles" / "integrate.md").read_text(encoding="utf-8")
    common_md = (skills_dir / "common.md").read_text(encoding="utf-8")
    readme_md = readme_path.read_text(encoding="utf-8")

    # M19 required topics across SKILL.md, leader.md, and README.md.
    for name, content in (
        ("skills/SKILL.md", skill_md),
        ("skills/roles/leader.md", leader_md),
        ("README.md", readme_md),
    ):
        # 1) macOS TCC `COCO_HOME` path safety & `home.paths.update`.
        assert "home.paths.update" in content, f"Expected `home.paths.update` in {name}"
        assert re.search(r"~/Documents|TCC", content), f"Expected macOS TCC / ~/Documents guidance in {name}"

        # 2) Parallel hybrid `wave.acquire` + native `spawn_agent` overlap.
        assert "wave.acquire" in content, f"Expected `wave.acquire` in {name}"
        assert "spawn_agent" in content, f"Expected `spawn_agent` in {name}"
        assert "native_lease" in content, f"Expected `native_lease` in {name}"
        assert "agy_exec" in content, f"Expected `agy_exec` in {name}"
        assert "live_progress" in content, f"Expected `live_progress` in {name}"

        # 3) User language `ui_locale` fidelity.
        assert "ui_locale" in content, f"Expected `ui_locale` in {name}"

    # Preserve critical prior anchors after M19 edits.
    for name, content in (("skills/SKILL.md", skill_md), ("skills/roles/leader.md", leader_md)):
        for anchor in (
            "codex queue",
            "delivery_mode",
            "stream-json",
            "NODE_PATH",
            "ui_probe.views",
            "xhigh",
            "wave.start",
            "analysis_content",
            "wait_ms",
            "lease.release",
            "wave.advance",
            "design_brief",
            "coco-ui-mock-preview",
            "verification.screenshots",
            "review.record_visual",
            "candidate.freeze_local",
            "AGENTS.md",
        ):
            assert anchor in content, f"Prior anchor {anchor!r} lost in {name}"

    # Strictly zero A/B demo overfitting keywords across ALL skills and README.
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
