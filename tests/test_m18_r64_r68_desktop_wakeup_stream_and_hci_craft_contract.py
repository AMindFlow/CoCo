"""Independent Test Oracle for CoCo M18 (Beta 15): COCO-BETA-R64 through COCO-BETA-R68.

Derived strictly from `docs/specs/spike/desktop-wakeup-stream-and-hci-craft.md`
and public adapter, controller, resource, design-reference, and verification contracts.

Uses real Controller SQLite stores, real temporary Git repositories and worktrees,
real local mock CLI binaries, real `node --test` isolated verifications, real local
Python stdlib HTTP servers, and real macOS Swift WebKit `coco-ui-probe` rendering.
No production files, docs, skills, or existing tests are modified.

Covers:
1. COCO-BETA-R64 (`adapters/wakeup_harnesses.py`):
   - `delivery_mode` validation (`"auto"` | `"resume"` | `"queue"`; invalid
     strings/types and unsupported harness fields rejected with `INPUT_INVALID`).
   - `delivery_mode="queue"` directly invokes `codex queue [--remote ...] --thread
     <session_id> --message[=]<msg> --resume` and never passes `-m`/`--model` or
     `model_reasoning_effort`; returns `delivered=True, status="DELIVERED",
     delivery_mode="queue"`.
   - `delivery_mode="auto"` on persistent `already has an active writer` retries
     `exec resume` at most once (total 2 resume attempts), then falls back to
     `codex queue` (`fallback="queue", fallback_reason="ACTIVE_WRITER_CONFLICT"`),
     and if `codex queue` fails, falls back to `codex exec fork --skip-git-repo-check`
     without `--remote` forwarding optional `model`/`reasoning_effort`
     (`fallback="fork", fallback_reason="ACTIVE_WRITER_CONFLICT"`).
   - `delivery_mode="resume"` skips `codex queue` and falls straight back to
     `codex exec fork` on `already has an active writer`.
   - Zero raw subprocess stderr or secret text leaked in failed wakeup receipts.
2. COCO-BETA-R65 (`adapters/cli_harnesses.py`, `controller/core.py`,
   `controller/resource_ops.py`):
   - `_run_agy_exec` passes `--output-format stream-json` before `-p <prompt>`
     (preserving `--disable-slash-commands`), streams `init` + `step_update` +
     wrapped `{"event": "result", "result": {...}}` NDJSON events, incrementally
     updates `result_path.parent / "progress.json"` mid-flight with sanitized
     metadata (`adapter`, `conversation_id`, `step_index`, `step_type`,
     `step_state`, `updated_at`, zero secret/prompt/stderr leakage), and retains
     legacy flat `{"status": "SUCCESS", "response": ...}` compatibility.
   - `controller/core.py` `_attempt_view` (`subagent.status`, `project.status`)
     and `controller/resource_ops.py` (`resources.overview` `active_attempts`)
     expose sanitized `live_progress` for valid regular `progress.json`
     (`<= 16 KiB`) while safely ignoring symlinked or oversized `progress.json`.
3. COCO-BETA-R66 (`controller/local_verification.py`, `controller/ui_probe.py`):
   - `verification.local` with `test_runner="node_test"` inherits read-only
     `<workspace>/node_modules` via `NODE_PATH` (and non-symlink `.bin` on `PATH`)
     while keeping `HOME` isolated to scratch, workspace `node_modules` unmutated,
     recording `isolation["node_path_inherited"]`, and rejecting symlinked
     `node_modules` / `.bin`.
   - `ui_probe.views` strict validation (`1..8` entries, duplicate/invalid fields,
     `path` forbidden in `html` mode -> `INPUT_INVALID` + `field_path`) and
     `ui_probe._build_parser()` `--click-text` flag acceptance.
   - `_run_ui_probe` multi-view forwarding (`--click-text`, `hash`, `path`,
     `--wait-ms`), sanitized per-view+viewport screenshot persistence, cross-view
     `audit_issues` / `ergonomics_warnings` aggregation, and `receipt["views"]`.
4. COCO-BETA-R67 (`controller/design_references.py`, `adapters/cli_harnesses.py`,
   `controller/ui_probe.py`):
   - `HCI_DESIGN_PHILOSOPHIES` and `render_design_catalogue_summary` canvas-first
     progressive disclosure and HCI laws (Hick, Fitts, Gestalt, Recognition over
     Recall) with zero demo-specific overfitting terms.
   - Archetype-aware `_build_prompt` decoupling (`data_table` / `dashboard_grid` /
     `master_detail` / `canvas_inspector` omit workbench CTA bias and add
     canvas-first modal/drawer guidance; `workbench` retains workbench guidance).
   - `Reviewed Oracle:` deduplication strips redundant fenced ```coco-workpacks```
     JSON when structured Oracle sections are rendered while keeping header order
     and preserving prose outside the fence (and keeping verbatim when no
     structured sections are rendered).
   - Real `coco-ui-probe` verification of `A4_FOCAL_COUNT`: read-only dashboard
     (`0` filled buttons, `< 2` form controls, no submit button, `ergApplicable=True`)
     does NOT trigger `A4_FOCAL_COUNT`, whereas actionable forms with `0` filled
     buttons or pages with `> 3` filled buttons DO trigger `A4_FOCAL_COUNT`.
5. COCO-BETA-R68 (`controller/resources.py`, `adapters/cli_harnesses.py`,
   `skills/SKILL.md`, `skills/roles/leader.md`, `README.md`):
   - `ResourceManager.candidates` & `resource_selection` cross-harness effort
     adaptation (`agy`: `ultra <-> xhigh` with exact-match precedence; `codex`:
     `max <-> ultra` with exact-match precedence).
   - `_run_agy_exec` stale model-suffix normalization (`gemini-4-hydrogen-high` +
     `xhigh`/`ultra` -> `--model gemini-4-hydrogen --effort xhigh`) and
     `_run_codex_exec` `max -> ultra` normalization.
   - `skills/SKILL.md`, `skills/roles/leader.md`, and `README.md` M18 coverage,
     `<= 22,000` byte compaction budget, and zero demo overfitting terms.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import textwrap
import zlib

import pytest

import adapters.cli_harnesses as cli_harnesses
import adapters.wakeup_harnesses as wakeup_harnesses
from controller.core import Caller
import controller.design_references as design_references
from controller.errors import DeliveryError
import controller.local_verification as local_verification
from controller.resources import ResourceManager, resource_selection
import controller.ui_probe as ui_probe
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    _MultiNodeDelivery,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    _make_executable,
    _read_jsonl,
)
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    FORBIDDEN_DEMO_TERMS as M15_FORBIDDEN_DEMO_TERMS,
    _sample_design_brief,
)


REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_DEMO_TERMS = (
    *M15_FORBIDDEN_DEMO_TERMS,
    "Release Inspector",
    "ResourceHub",
)


# ---------------------------------------------------------------------------
# Independent M18 helpers (zero reliance on unpinned production internals)
# ---------------------------------------------------------------------------


def _sample_context(
    *,
    workspace: Path,
    task_id: str,
    attempt_id: str,
    role: str,
    kind: str,
    owned_paths: list[str],
    goal: str = "Execute M18 contract task",
    delivery_mode: str = "quality",
    extra_inputs: dict | None = None,
) -> dict:
    inputs: dict = {
        "baseline_ref": "a" * 64,
        "baseline_content": "Deliver clean, well-structured software artifacts.",
        "delivery_mode": delivery_mode,
    }
    if extra_inputs:
        inputs.update(extra_inputs)
    return {
        "schema_version": 1,
        "project_id": "m18-contract",
        "run_id": "run-m18",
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


def _init_git_worktree(path: Path, files: dict[str, str]) -> str:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "--initial-branch=main")
    return commit_files(path, files)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_distinct_png(r: int, g: int, b: int, *, ancillary_text: str | None = None) -> bytes:
    """Create a valid 1x1 RGB PNG with distinct pixel values so sanitized SHA-256 differs."""
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    raw_scanline = bytes([0, r & 0xFF, g & 0xFF, b & 0xFF])
    idat = zlib.compress(raw_scanline)
    parts = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    if ancillary_text:
        parts.append(_png_chunk(b"tEXt", b"Comment\x00" + ancillary_text.encode("utf-8")))
    parts.append(_png_chunk(b"IDAT", idat))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def _assert_queue_argv(
    argv: list[str],
    *,
    session_id: str,
    message: str,
    expected_remote: str | None,
) -> None:
    assert argv[:1] == ["queue"], f"Expected `codex queue`, got argv={argv!r}"
    assert "--thread" in argv and argv[argv.index("--thread") + 1] == session_id, argv
    assert "--resume" in argv, argv

    has_eq_msg = f"--message={message}" in argv
    has_sep_msg = "--message" in argv and argv.index("--message") + 1 < len(argv) and argv[argv.index("--message") + 1] == message
    assert has_eq_msg or has_sep_msg, f"Expected --message[=]<msg> in queue argv={argv!r}"

    if expected_remote is not None:
        assert "--remote" in argv and argv[argv.index("--remote") + 1] == expected_remote, argv
    else:
        assert "--remote" not in argv, argv

    # `codex queue` MUST NEVER forward model or reasoning effort flags.
    assert "-m" not in argv and "--model" not in argv, f"Forbidden model flag in queue argv={argv!r}"
    assert not any("model_reasoning_effort" in arg for arg in argv), (
        f"Forbidden model_reasoning_effort in queue argv={argv!r}"
    )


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


# Minimal stdlib loopback HTTP server for multi-view `_run_ui_probe` tests.
MULTI_VIEW_SERVER_PY = textwrap.dedent(
    """\
    import http.server
    import os
    import socketserver
    import sys

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))

    class _FastThreadingHTTPServer(http.server.ThreadingHTTPServer):
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<!doctype html><html><head><title>M18 MultiView</title></head><body><h1>Items</h1></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    srv = _FastThreadingHTTPServer((host, port), Handler)
    srv.serve_forever()
    """
)


# HTML fixtures for real `coco-ui-probe` `A4_FOCAL_COUNT` verification (COCO-BETA-R67).
READONLY_DASHBOARD_NO_FOCAL_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <title>Read-Only Operations Dashboard</title>
      <style>
        :root {
          --bg: #f8fafc;
          --surface: #ffffff;
          --fg: #0f172a;
          --muted: #475569;
          --border: #cbd5e1;
        }
        * { box-sizing: border-box; }
        body {
          margin: 0;
          padding: 24px;
          background: var(--bg);
          color: var(--fg);
          font-family: -apple-system, BlinkMacSystemFont, sans-serif;
          font-size: 15px;
          line-height: 1.5;
        }
        header {
          max-width: 1120px;
          margin: 0 auto 20px;
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 16px;
        }
        .toolbar {
          display: flex;
          align-items: center;
          gap: 12px;
        }
        input[type="date"] {
          height: 36px;
          padding: 0 10px;
          border: 1px solid var(--border);
          border-radius: 6px;
          background: var(--surface);
          color: var(--fg);
        }
        button.ghost {
          height: 36px;
          padding: 0 14px;
          border: 1px solid var(--border);
          border-radius: 6px;
          background: transparent;
          color: var(--fg);
        }
        .cards {
          max-width: 1120px;
          margin: 0 auto;
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: 24px;
        }
        section.card {
          min-height: 240px;
          padding: 20px;
          background: var(--surface);
          border: 1px solid var(--border);
          border-radius: 10px;
        }
      </style>
    </head>
    <body>
      <header>
        <h1>Fleet Overview</h1>
        <div class="toolbar">
          <label for="day-filter">Date</label>
          <input id="day-filter" type="date" value="2026-12-09">
          <button type="button" class="ghost">Refresh</button>
        </div>
      </header>
      <main class="cards">
        <section class="card">
          <h2>Active Capacity</h2>
          <p>All regional clusters are operating within normal latency budgets with balanced traffic distribution across availability zones.</p>
          <p>Current utilization stands at 64 percent across 18 scheduled nodes with zero queued backlogs.</p>
        </section>
        <section class="card">
          <h2>Recent Audit Stream</h2>
          <p>Automated health probes verified endpoint responsiveness, storage replication lag, and certificate validity across every service tier.</p>
          <p>No operator intervention is required at this time; inspect historical trends by switching the date filter above.</p>
        </section>
      </main>
    </body>
    </html>
    """
)

ACTIONABLE_FORM_NO_FOCAL_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <title>Actionable Form Without Filled Primary CTA</title>
      <style>
        :root {
          --bg: #f8fafc;
          --surface: #ffffff;
          --fg: #0f172a;
          --border: #cbd5e1;
        }
        * { box-sizing: border-box; }
        body {
          margin: 0;
          padding: 24px;
          background: var(--bg);
          color: var(--fg);
          font-family: -apple-system, BlinkMacSystemFont, sans-serif;
          font-size: 15px;
          line-height: 1.5;
        }
        form {
          max-width: 640px;
          margin: 0 auto;
          padding: 24px;
          background: var(--surface);
          border: 1px solid var(--border);
          border-radius: 10px;
          display: flex;
          flex-direction: column;
          gap: 14px;
        }
        label { display: block; font-weight: 600; margin-bottom: 4px; }
        input {
          width: 100%;
          height: 38px;
          padding: 0 10px;
          border: 1px solid var(--border);
          border-radius: 6px;
        }
        button.outline {
          align-self: flex-start;
          height: 38px;
          padding: 0 18px;
          border: 1px solid var(--border);
          border-radius: 6px;
          background: transparent;
          color: var(--fg);
        }
      </style>
    </head>
    <body>
      <main>
        <form>
          <h1>Create Schedule</h1>
          <div>
            <label for="f-title">Title</label>
            <input id="f-title" type="text" value="Weekly Maintenance">
          </div>
          <div>
            <label for="f-owner">Owner</label>
            <input id="f-owner" type="text" value="Platform Team">
          </div>
          <div>
            <label for="f-window">Window</label>
            <input id="f-window" type="text" value="02:00 UTC">
          </div>
          <button type="submit" class="outline">Save Schedule</button>
        </form>
      </main>
    </body>
    </html>
    """
)

MINI_SUBMIT_FORM_NO_FOCAL_HTML = READONLY_DASHBOARD_NO_FOCAL_HTML.replace(
    '<button type="button" class="ghost">Refresh</button>',
    '<form style="display:inline"><button type="submit" class="ghost">Apply Filter</button></form>',
)

TOO_MANY_FOCAL_BUTTONS_HTML = READONLY_DASHBOARD_NO_FOCAL_HTML.replace(
    '<button type="button" class="ghost">Refresh</button>',
    (
        '<button type="button" style="height:36px;padding:0 14px;border:none;border-radius:6px;background:#2563eb;color:#fff">Primary One</button>'
        '<button type="button" style="height:36px;padding:0 14px;border:none;border-radius:6px;background:#16a34a;color:#fff">Primary Two</button>'
        '<button type="button" style="height:36px;padding:0 14px;border:none;border-radius:6px;background:#dc2626;color:#fff">Primary Three</button>'
        '<button type="button" style="height:36px;padding:0 14px;border:none;border-radius:6px;background:#9333ea;color:#fff">Primary Four</button>'
    ),
)


# =============================================================================
# COCO-BETA-R64: Codex Desktop in-place async wakeup (`codex queue` + 3-tier fallback)
# =============================================================================


def test_r64_codex_wakeup_delivery_mode_validation_and_direct_queue(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    session = "0195a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a64"
    payload = {"wave_job_id": "wj-r64-q", "status": "COMPLETED"}
    message = "Wave finished cleanly; resume orchestration."

    # 1) `delivery_mode` validation on `codex` (and rejection on non-codex harnesses).
    for valid_mode in ("auto", "resume", "queue"):
        validated = wakeup_harnesses.validate_wakeup(
            {"harness": "codex", "session_id": session, "delivery_mode": valid_mode}
        )
        assert validated["harness"] == "codex"
        assert validated["session_id"] == session
        assert validated.get("delivery_mode") == valid_mode

    for bad_mode in ("fork", "direct", "", "QUEUE", "AUTO", 123, True, False, None, ["queue"]):
        with pytest.raises(DeliveryError) as exc_info:
            wakeup_harnesses.validate_wakeup(
                {"harness": "codex", "session_id": session, "delivery_mode": bad_mode}
            )
        assert exc_info.value.code == "INPUT_INVALID", (bad_mode, exc_info.value.as_dict())

    # M22 COCO-BETA-R84 (Issue #3) extended `delivery_mode` to `agy` and `dsh`;
    # `file_signal` remains an unsupported harness that must reject `delivery_mode`.
    with pytest.raises(DeliveryError) as unsupported_exc:
        wakeup_harnesses.validate_wakeup(
            {"harness": "file_signal", "signal_path": "/tmp/m18-unsupported.json", "delivery_mode": "queue"}
        )
    assert unsupported_exc.value.code == "INPUT_INVALID", unsupported_exc.value.as_dict()

    # 2) `delivery_mode="queue"` invokes `codex queue` directly (with & without `--remote`)
    #    and NEVER forwards `-m`/`--model` or `model_reasoning_effort`.
    queue_bin = tmp_path / "queue-ok-bin"
    queue_log = tmp_path / "queue-ok.jsonl"
    _make_executable(
        queue_bin / "codex",
        f"""
import json, sys
from pathlib import Path
with Path({str(queue_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:]}}) + '\\n')
print('QUEUED_OK')
raise SystemExit(0)
""",
    )
    monkeypatch.setenv("PATH", f"{queue_bin}{os.pathsep}{orig_path}")

    remote_addr = "ws://127.0.0.1:9244"
    res_with_remote = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": session,
            "delivery_mode": "queue",
            "remote": remote_addr,
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
        },
        message,
        payload=payload,
    )
    assert res_with_remote["delivered"] is True, res_with_remote
    assert res_with_remote["status"] == "DELIVERED", res_with_remote
    assert res_with_remote.get("delivery_mode") == "queue", res_with_remote

    res_no_remote = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": session,
            "delivery_mode": "queue",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "high",
        },
        message,
        payload=payload,
    )
    assert res_no_remote["delivered"] is True, res_no_remote
    assert res_no_remote["status"] == "DELIVERED", res_no_remote
    assert res_no_remote.get("delivery_mode") == "queue", res_no_remote

    calls = _read_jsonl(queue_log)
    assert len(calls) == 2, calls
    _assert_queue_argv(calls[0]["argv"], session_id=session, message=message, expected_remote=remote_addr)
    _assert_queue_argv(calls[1]["argv"], session_id=session, message=message, expected_remote=None)

    # 3) Failed `delivery_mode="queue"` never leaks raw stderr or secrets.
    fail_bin = tmp_path / "queue-fail-bin"
    secret_stderr = "RAW_QUEUE_STDERR_SECRET_TOKEN_98765"
    _make_executable(
        fail_bin / "codex",
        f"""
import sys
sys.stderr.write('Error: queue transport failed: {secret_stderr}\\n')
raise SystemExit(3)
""",
    )
    monkeypatch.setenv("PATH", f"{fail_bin}{os.pathsep}{orig_path}")
    fail_res = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": session, "delivery_mode": "queue"},
        message,
        payload=payload,
    )
    assert fail_res["delivered"] is False and fail_res["status"] == "FAILED", fail_res
    assert fail_res.get("reason") in {
        "ACTIVE_WRITER_CONFLICT",
        "SESSION_BUSY",
        "WAKEUP_EXIT_NONZERO",
        "WAKEUP_EXEC_FAILED",
    }, fail_res
    assert "error_excerpt" not in fail_res, fail_res
    assert secret_stderr not in json.dumps(fail_res), fail_res


def test_r64_codex_wakeup_auto_three_tier_fallback_and_resume_mode(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    session = "0195a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a65"
    remote_addr = "ws://127.0.0.1:9265"
    payload = {"wave_job_id": "wj-r64-auto", "status": "COMPLETED"}
    message = "Wave finished; continue verification."

    sleep_delays: list[float] = []
    real_time = wakeup_harnesses.time

    class _WakeupTimeProxy:
        def __getattr__(self, name):
            return getattr(real_time, name)

        def sleep(self, sec):
            sleep_delays.append(sec)

    monkeypatch.setattr(wakeup_harnesses, "time", _WakeupTimeProxy())

    # 1) Headless `delivery_mode="auto"` (omitted default): persistent `already has an active writer`
    #    retries `exec resume` at most ONCE (total 2 resume attempts), then invokes `codex queue`.
    auto_q_bin = tmp_path / "auto-queue-bin"
    auto_q_log = tmp_path / "auto-queue.jsonl"
    _make_executable(
        auto_q_bin / "codex",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
stdin_text = sys.stdin.read() if argv[:2] == ['exec', 'resume'] or argv[:2] == ['exec', 'fork'] else ''
with Path({str(auto_q_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv, 'stdin': stdin_text}}) + '\\n')
if argv[:2] == ['exec', 'resume']:
    sys.stderr.write('Error: thread/resume failed: thread {session} already has an active writer (code -32600)\\n')
    raise SystemExit(1)
if argv[:1] == ['queue']:
    print('IN_PLACE_QUEUE_OK')
    raise SystemExit(0)
raise SystemExit(2)
""",
    )
    monkeypatch.setenv("PATH", f"{auto_q_bin}{os.pathsep}{orig_path}")
    sleep_delays.clear()
    auto_q_res = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": session,
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
        },
        message,
        payload=payload,
    )
    assert auto_q_res["delivered"] is True and auto_q_res["status"] == "DELIVERED", auto_q_res
    assert auto_q_res.get("fallback") == "queue", auto_q_res
    assert auto_q_res.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", auto_q_res

    auto_q_calls = _read_jsonl(auto_q_log)
    resume_calls = [c for c in auto_q_calls if c["argv"][:2] == ["exec", "resume"]]
    queue_calls = [c for c in auto_q_calls if c["argv"][:1] == ["queue"]]
    fork_calls = [c for c in auto_q_calls if c["argv"][:2] == ["exec", "fork"]]
    assert len(resume_calls) == 2, f"Expected at most 1 retry (2 total resume calls), got {auto_q_calls!r}"
    assert len(queue_calls) == 1, auto_q_calls
    assert len(fork_calls) == 0, auto_q_calls
    assert len(sleep_delays) == 1, f"Expected 1 short retry delay between 2 resume calls, got {sleep_delays!r}"
    _assert_queue_argv(queue_calls[0]["argv"], session_id=session, message=message, expected_remote=None)

    # 2) Remote `delivery_mode="auto"` tries queue first. If queue and both resume attempts
    #    fail, it falls back to `codex exec fork --skip-git-repo-check`
    #    without `--remote`, forwarding optional `model` and `reasoning_effort`.
    auto_f_bin = tmp_path / "auto-fork-bin"
    auto_f_log = tmp_path / "auto-fork.jsonl"
    _make_executable(
        auto_f_bin / "codex",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
stdin_text = sys.stdin.read() if argv[:2] == ['exec', 'resume'] or argv[:2] == ['exec', 'fork'] else ''
with Path({str(auto_f_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv, 'stdin': stdin_text}}) + '\\n')
if argv[:2] == ['exec', 'resume']:
    sys.stderr.write('Error: thread {session} already has an active writer\\n')
    raise SystemExit(1)
if argv[:1] == ['queue']:
    sys.stderr.write('Error: queue control channel unavailable\\n')
    raise SystemExit(2)
if argv[:2] == ['exec', 'fork']:
    print('FORK_FALLBACK_OK')
    raise SystemExit(0)
raise SystemExit(9)
""",
    )
    monkeypatch.setenv("PATH", f"{auto_f_bin}{os.pathsep}{orig_path}")
    sleep_delays.clear()
    auto_f_res = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": session,
            "delivery_mode": "auto",
            "remote": remote_addr,
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
        },
        message,
        payload=payload,
    )
    assert auto_f_res["delivered"] is True and auto_f_res["status"] == "DELIVERED", auto_f_res
    assert auto_f_res.get("fallback") == "fork", auto_f_res
    assert auto_f_res.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", auto_f_res

    auto_f_calls = _read_jsonl(auto_f_log)
    assert len(auto_f_calls) == 4, f"Expected 1 queue + 2 resume + 1 fork calls, got {auto_f_calls!r}"
    _assert_queue_argv(auto_f_calls[0]["argv"], session_id=session, message=message, expected_remote=remote_addr)
    assert [c["argv"][:2] for c in auto_f_calls[1:3]] == [["exec", "resume"], ["exec", "resume"]]
    fork_argv = auto_f_calls[3]["argv"]
    assert fork_argv[:3] == ["exec", "fork", "--skip-git-repo-check"], fork_argv
    assert "--remote" not in fork_argv, fork_argv
    assert "-m" in fork_argv and fork_argv[fork_argv.index("-m") + 1] == "gpt-6.2-sol", fork_argv
    assert 'model_reasoning_effort="ultra"' in fork_argv, fork_argv
    assert auto_f_calls[3]["stdin"] == message

    # 3) `delivery_mode="resume"` skips `codex queue` and falls straight back to `exec fork`.
    res_mode_bin = tmp_path / "resume-mode-bin"
    res_mode_log = tmp_path / "resume-mode.jsonl"
    _make_executable(
        res_mode_bin / "codex",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
stdin_text = sys.stdin.read()
with Path({str(res_mode_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv, 'stdin': stdin_text}}) + '\\n')
if argv[:2] == ['exec', 'resume']:
    sys.stderr.write('Error: thread {session} already has an active writer\\n')
    raise SystemExit(1)
if argv[:2] == ['exec', 'fork']:
    print('RESUME_MODE_FORK_OK')
    raise SystemExit(0)
raise SystemExit(5)
""",
    )
    monkeypatch.setenv("PATH", f"{res_mode_bin}{os.pathsep}{orig_path}")
    res_mode = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": session,
            "delivery_mode": "resume",
            "remote": remote_addr,
            "model": "gpt-6.2-sol",
            "reasoning_effort": "high",
        },
        message,
        payload=payload,
    )
    assert res_mode["delivered"] is True and res_mode["status"] == "DELIVERED", res_mode
    assert res_mode.get("fallback") == "fork" and res_mode.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", res_mode
    res_mode_calls = _read_jsonl(res_mode_log)
    assert not any(c["argv"][:1] == ["queue"] for c in res_mode_calls), (
        f"delivery_mode='resume' must skip `codex queue`, got {res_mode_calls!r}"
    )
    assert res_mode_calls[0]["argv"][:2] == ["exec", "resume"], res_mode_calls
    assert res_mode_calls[-1]["argv"][:3] == ["exec", "fork", "--skip-git-repo-check"], res_mode_calls
    assert "--remote" not in res_mode_calls[-1]["argv"], res_mode_calls

    # 4) Total failure across resume + queue + fork leaks ZERO raw stderr text.
    all_fail_bin = tmp_path / "all-fail-bin"
    secret_marker = "DO_NOT_LEAK_SENSITIVE_STDERR_XYZ"
    _make_executable(
        all_fail_bin / "codex",
        f"""
import sys
argv = sys.argv[1:]
if argv[:2] == ['exec', 'resume']:
    sys.stderr.write('thread {session} already has an active writer: {secret_marker}\\n')
    raise SystemExit(1)
sys.stderr.write('fatal internal diagnostic: {secret_marker}\\n')
raise SystemExit(4)
""",
    )
    monkeypatch.setenv("PATH", f"{all_fail_bin}{os.pathsep}{orig_path}")
    all_fail = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": session, "delivery_mode": "auto"},
        message,
        payload=payload,
    )
    assert all_fail["delivered"] is False and all_fail["status"] == "FAILED", all_fail
    assert all_fail.get("reason") in {
        "ACTIVE_WRITER_CONFLICT",
        "SESSION_BUSY",
        "WAKEUP_EXIT_NONZERO",
        "WAKEUP_EXEC_FAILED",
    }, all_fail
    assert "error_excerpt" not in all_fail, all_fail
    assert secret_marker not in json.dumps(all_fail), all_fail


# =============================================================================
# COCO-BETA-R65: `agy_exec` live `stream-json` progress observability
# =============================================================================


def test_r65_agy_exec_stream_json_incremental_progress_and_legacy_compat(tmp_path, monkeypatch):
    stored_objects: dict[str, str] = {}

    def fake_put_object(context: dict, content: str) -> str:
        ref = hashlib.sha256(content.encode("utf-8")).hexdigest()
        stored_objects[ref] = content
        return ref

    monkeypatch.setattr(cli_harnesses, "_put_object", fake_put_object)
    monkeypatch.setattr(cli_harnesses, "_fetch_oracle", lambda _ctx: None)
    monkeypatch.setenv("COCO_TOKEN", "secret-coco-token-must-never-leak-r65")

    # 1) Direct `_parse_agy_json_event` compatibility for wrapped `stream-json` and legacy flat JSON.
    wrapped_ndjson = "\n".join(
        [
            json.dumps({"event": "init", "conversation_id": "conv-parse-1"}),
            json.dumps({"event": "step_update", "step_index": 1, "step_type": "VIEW_FILE", "step_state": "DONE"}),
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "conversation_id": "conv-parse-1",
                        "status": "SUCCESS",
                        "response": "Wrapped result payload",
                    },
                }
            ),
        ]
    )
    parsed_wrapped = cli_harnesses._parse_agy_json_event(wrapped_ndjson)
    assert isinstance(parsed_wrapped, dict), parsed_wrapped
    assert parsed_wrapped.get("status") == "SUCCESS", parsed_wrapped
    assert parsed_wrapped.get("response") == "Wrapped result payload", parsed_wrapped

    flat_json = json.dumps({"status": "SUCCESS", "response": "Flat legacy payload"})
    parsed_flat = cli_harnesses._parse_agy_json_event(flat_json)
    assert isinstance(parsed_flat, dict), parsed_flat
    assert parsed_flat.get("status") == "SUCCESS" and parsed_flat.get("response") == "Flat legacy payload"

    # 2) Full streaming `_run_agy_exec`: verifies `--output-format stream-json` before `-p <prompt>`,
    #    incremental mid-flight `progress.json` writes BEFORE child exits, zero secret/prompt leakage,
    #    and wrapped `result` adoption.
    ws = tmp_path / "ws-stream"
    ws.mkdir()
    case_dir = tmp_path / "case-stream"
    progress_file = case_dir / "progress.json"
    stream_log = tmp_path / "stream-events.json"
    prompt_secret = "PROMPT_GOAL_SECRET_SENTINEL_R65"
    stderr_secret = "STDERR_SECRET_SENTINEL_R65"
    expected_response = "# Frozen M18 Streamed Oracle\nAll modules verified."

    mock_stream_agy = _make_executable(
        tmp_path / "bin-stream" / "agy",
        f"""
import json, os, sys, time
from pathlib import Path

progress_path = Path({str(progress_file)!r})
log_path = Path({str(stream_log)!r})

def wait_for_step(expected_step, timeout=2.5):
    deadline = time.monotonic() + timeout
    last_seen = None
    while time.monotonic() < deadline:
        if progress_path.is_file():
            try:
                data = json.loads(progress_path.read_text(encoding='utf-8'))
                last_seen = data
                if data.get('step_index') == expected_step:
                    return True, data
            except Exception:
                pass
        time.sleep(0.02)
    return False, last_seen

sys.stderr.write('diagnostic stderr: {stderr_secret}\\n')
sys.stderr.flush()

print(json.dumps({{'event': 'init', 'conversation_id': 'conv-m18-stream-01'}}), flush=True)
print(json.dumps({{
    'event': 'step_update',
    'conversation_id': 'conv-m18-stream-01',
    'step_index': 1,
    'step_type': 'CORTEX_STEP_TYPE_VIEW_FILE',
    'step_state': 'RUNNING',
    'status': 'RUNNING',
    'step': {{'index': 1, 'type': 'CORTEX_STEP_TYPE_VIEW_FILE', 'status': 'RUNNING'}},
}}), flush=True)
ok1, snap1 = wait_for_step(1)

print(json.dumps({{
    'event': 'step_update',
    'conversation_id': 'conv-m18-stream-01',
    'step_index': 2,
    'step_type': 'CORTEX_STEP_TYPE_PLANNER_RESPONSE',
    'step_state': 'DONE',
    'status': 'DONE',
    'step': {{'index': 2, 'type': 'CORTEX_STEP_TYPE_PLANNER_RESPONSE', 'status': 'DONE'}},
}}), flush=True)
ok2, snap2 = wait_for_step(2)

log_path.write_text(json.dumps({{
    'argv': sys.argv[1:],
    'has_coco_token': 'COCO_TOKEN' in os.environ,
    'ok1': ok1,
    'snap1': snap1,
    'ok2': ok2,
    'snap2': snap2,
}}), encoding='utf-8')

print(json.dumps({{
    'event': 'result',
    'result': {{
        'conversation_id': 'conv-m18-stream-01',
        'status': 'SUCCESS',
        'response': {expected_response!r},
    }},
}}), flush=True)
""",
    )
    stream_ctx = _sample_context(
        workspace=ws,
        task_id="t-oracle",
        attempt_id="att-stream-1",
        role="test",
        kind="analysis",
        owned_paths=[],
        goal=f"Analyze repository architecture ({prompt_secret})",
    )
    rc, res_path, out_path = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_stream_agy,
        context=stream_ctx,
        requested_model="gemini-4-hydrogen",
        requested_effort="xhigh",
        case_dir=case_dir,
    )
    assert rc == 0, out_path.read_text(encoding="utf-8") if out_path.exists() else "no outcome"
    assert res_path.is_file() and not out_path.exists()

    recorded = json.loads(stream_log.read_text(encoding="utf-8"))
    assert recorded["has_coco_token"] is False
    args = recorded["argv"]
    assert "-p" in args, args
    p_idx = args.index("-p")
    assert p_idx == len(args) - 2 and args[p_idx + 1].strip(), args
    flags = args[:p_idx]
    assert flags[flags.index("--output-format") + 1] == "stream-json", args
    assert "--disable-slash-commands" in flags, args

    # Mid-flight incremental updates must have been persisted BEFORE child exit.
    assert recorded["ok1"] is True, f"progress.json did not update mid-flight for step 1: {recorded!r}"
    assert recorded["ok2"] is True, f"progress.json did not update mid-flight for step 2: {recorded!r}"
    for snap, exp_idx, exp_type, exp_state in (
        (recorded["snap1"], 1, "CORTEX_STEP_TYPE_VIEW_FILE", "RUNNING"),
        (recorded["snap2"], 2, "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "DONE"),
    ):
        assert isinstance(snap, dict), snap
        assert snap.get("adapter") == "agy_exec", snap
        assert snap.get("conversation_id") == "conv-m18-stream-01", snap
        assert snap.get("step_index") == exp_idx, snap
        assert snap.get("step_type") == exp_type, snap
        assert snap.get("step_state") == exp_state, snap
        assert snap.get("updated_at") is not None, snap
        dumped = json.dumps(snap)
        assert prompt_secret not in dumped, snap
        assert stderr_secret not in dumped, snap
        assert "secret-coco-token-must-never-leak-r65" not in dumped, snap

    assert progress_file.is_file()
    final_prog = json.loads(progress_file.read_text(encoding="utf-8"))
    for key in ("adapter", "conversation_id", "step_index", "step_type", "step_state", "updated_at"):
        assert key in final_prog, (key, final_prog)
    assert final_prog["adapter"] == "agy_exec"
    assert final_prog["conversation_id"] == "conv-m18-stream-01"
    final_dumped = json.dumps(final_prog)
    assert prompt_secret not in final_dumped
    assert stderr_secret not in final_dumped
    assert "secret-coco-token-must-never-leak-r65" not in final_dumped

    manifest = json.loads(res_path.read_text(encoding="utf-8"))
    assert manifest["outcome"] == "OUTPUT_READY", manifest
    assert len(manifest["outputs"]) == 1 and manifest["outputs"][0]["kind"] == "object"
    assert stored_objects[manifest["outputs"][0]["ref"]] == expected_response

    # 3) Wrapped `stream-json` error payload classifies cleanly into `adapter-outcome.json`.
    mock_err_agy = _make_executable(
        tmp_path / "bin-stream-err" / "agy",
        (
            "import json\n"
            "print(json.dumps({'event': 'init', 'conversation_id': 'conv-err-1'}))\n"
            "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'conv-err-1', "
            "'status': 'ERROR', 'error': {'code': 'UNAUTHORIZED', 'message': '401 login required'}}}))\n"
        ),
    )
    rc_err, res_err, out_err = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_err_agy,
        context=stream_ctx,
        requested_model="gemini-4-hydrogen",
        requested_effort="high",
        case_dir=tmp_path / "case-stream-err",
    )
    assert rc_err != 0 and not res_err.exists() and out_err.is_file()
    assert json.loads(out_err.read_text(encoding="utf-8"))["failure_class"] == "RESOURCE_AUTH"

    # 4) Legacy flat JSON mock `{"status": "SUCCESS", "response": ...}` remains cleanly supported.
    legacy_text = "# Legacy Flat Response\nStill works seamlessly."
    mock_flat_agy = _make_executable(
        tmp_path / "bin-flat" / "agy",
        f"import json\nprint(json.dumps({{'status': 'SUCCESS', 'response': {legacy_text!r}}}))\n",
    )
    rc_flat, res_flat, out_flat = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_flat_agy,
        context=stream_ctx,
        requested_model="gemini-4-hydrogen",
        requested_effort="high",
        case_dir=tmp_path / "case-flat",
    )
    assert rc_flat == 0, out_flat.read_text(encoding="utf-8") if out_flat.exists() else "no outcome"
    flat_manifest = json.loads(res_flat.read_text(encoding="utf-8"))
    assert flat_manifest["outcome"] == "OUTPUT_READY", flat_manifest
    assert stored_objects[flat_manifest["outputs"][0]["ref"]] == legacy_text


def test_r65_attempt_view_and_resources_overview_live_progress_sanitization_and_hardening(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r65-progress"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"}],
            "develop": [{"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"}],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r65-progress",
            scope="m18-r65-live",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 2, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        p.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m18-test", "harness": "agy_exec"},
        )

        t_oracle = p.get("t-oracle")
        att = p.write(
            "task.dispatch",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            config_groups=["g"],
            invocation={"mode": "cli", "adapter": "agy_exec", "harness_family": "agy"},
        )["attempt"]
        harness.controller.execute(
            "subagent.bind",
            {
                "scope_id": p.scope,
                "request_id": "r65-bind-1",
                "attempt_id": att["attempt_id"],
                "expected_revision": att["revision"],
                "handle": "agy-live-1",
            },
            Caller("controller-runner", "operator"),
        )

        aid = att["attempt_id"]
        spool_dir = harness.state_dir / "spool" / aid
        spool_dir.mkdir(parents=True, exist_ok=True)
        progress_path = spool_dir / "progress.json"

        def _query_all() -> tuple[dict, dict, dict]:
            sub = p.read("subagent.status", attempt_id=aid)
            st = p.read("project.status")
            st_att = next(a for a in st["attempts"] if a["attempt_id"] == aid)
            ov = harness.query("resources.overview", "authority", caller=harness.operator)
            ov_att = next(a for a in ov["active_attempts"] if a["attempt_id"] == aid)
            return sub, st_att, ov_att

        # 1) Valid regular `progress.json` (<= 16 KiB) with extra secret trap fields ->
        #    exposed sanitized `live_progress` with ZERO leaked secrets across all views.
        progress_path.write_text(
            json.dumps(
                {
                    "adapter": "agy_exec",
                    "conversation_id": "conv-live-777",
                    "step_index": 4,
                    "step_type": "CORTEX_STEP_TYPE_EDIT_FILE",
                    "step_state": "RUNNING",
                    "updated_at": 1765246123.5,
                    "prompt": "SENSITIVE_PROMPT_MUST_BE_STRIPPED",
                    "stderr": "SENSITIVE_STDERR_MUST_BE_STRIPPED",
                    "token": "sk-sensitive-must-be-stripped",
                }
            ),
            encoding="utf-8",
        )
        for label, view in zip(("subagent.status", "project.status", "resources.overview"), _query_all(), strict=True):
            lp = view.get("live_progress")
            assert isinstance(lp, dict), f"Missing live_progress in {label}: {view!r}"
            assert lp.get("adapter") == "agy_exec", (label, lp)
            assert lp.get("conversation_id") == "conv-live-777", (label, lp)
            assert lp.get("step_index") == 4, (label, lp)
            assert lp.get("step_type") == "CORTEX_STEP_TYPE_EDIT_FILE", (label, lp)
            assert lp.get("step_state") == "RUNNING", (label, lp)
            assert lp.get("updated_at") is not None, (label, lp)
            dumped = json.dumps(lp)
            assert "SENSITIVE_PROMPT_MUST_BE_STRIPPED" not in dumped, (label, lp)
            assert "SENSITIVE_STDERR_MUST_BE_STRIPPED" not in dumped, (label, lp)
            assert "sk-sensitive-must-be-stripped" not in dumped, (label, lp)

        # 2) Symlinked `progress.json` is safely ignored (no crash, live_progress absent/None).
        external_prog = tmp_path / "external-progress.json"
        external_prog.write_text(
            json.dumps(
                {
                    "adapter": "agy_exec",
                    "conversation_id": "conv-symlink-evil",
                    "step_index": 9,
                    "step_type": "READ",
                    "step_state": "RUNNING",
                    "updated_at": 1765246200.0,
                }
            ),
            encoding="utf-8",
        )
        progress_path.unlink()
        progress_path.symlink_to(external_prog)
        for label, view in zip(("subagent.status", "project.status", "resources.overview"), _query_all(), strict=True):
            assert view.get("live_progress") is None, f"Symlink progress.json must be ignored in {label}: {view!r}"

        # 3) Oversized `progress.json` (> 16 KiB) is safely ignored.
        progress_path.unlink()
        oversized_payload = {
            "adapter": "agy_exec",
            "conversation_id": "conv-oversized",
            "step_index": 5,
            "step_type": "A" * 20_000,
            "step_state": "RUNNING",
            "updated_at": 1765246300.0,
        }
        raw_oversized = json.dumps(oversized_payload)
        assert len(raw_oversized.encode("utf-8")) > 16 * 1024
        progress_path.write_text(raw_oversized, encoding="utf-8")
        for label, view in zip(("subagent.status", "project.status", "resources.overview"), _query_all(), strict=True):
            assert view.get("live_progress") is None, f"Oversized progress.json must be ignored in {label}: {view!r}"
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R66: Workspace read-only `NODE_PATH` passthrough & `ui_probe.views`
# =============================================================================


def test_r66_local_verification_readonly_node_path_inheritance_and_symlink_rejection(tmp_path, monkeypatch):
    if not shutil.which("node"):
        pytest.skip("Node.js 22+ required for local_verification node_test NODE_PATH contract")

    host_home = tmp_path / "host-home-r66"
    host_home.mkdir()
    monkeypatch.setenv("HOME", str(host_home))

    def _run_node_case(scope: str, *, setup_nm, test_js: str) -> tuple[dict, Path]:
        ctrl_dir = tmp_path / f"ctrl-{scope}"
        ctrl_dir.mkdir()
        harness = ControllerFixture(ctrl_dir)
        try:
            repo_dir = tmp_path / f"repo-{scope}"
            p = _MultiNodeDelivery(
                harness,
                repo_dir,
                scope=scope,
                tasks=[
                    task("t-test", owned_paths=["tests"])
                    | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("dev-core", owned_paths=["src/core"])
                    | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            setup_nm(repo_dir)
            p.produce_git("t-test", {"tests/node_path.test.cjs": test_js})
            p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core"])
            p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
            ver = p.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_id="dev-core",
                test_runner="node_test",
                wall_seconds=30,
            )
            return ver, repo_dir
        finally:
            harness.controller.close()

    # 1) Real `<workspace>/node_modules` (with package + executable `.bin` tool) is inherited read-only
    #    via `NODE_PATH` and `PATH`, while `HOME` stays isolated to scratch and workspace `node_modules`
    #    is never mutated.
    def _setup_real_nm(repo_dir: Path) -> None:
        pkg_dir = repo_dir / "node_modules" / "m18-fixture-pkg"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "index.js").write_text("module.exports = { add22: (n) => n + 22 };\n", encoding="utf-8")
        bin_dir = repo_dir / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True)
        sentinel_bin = bin_dir / "m18-bin-sentinel"
        sentinel_bin.write_text("#!/bin/sh\necho M18_BIN_SENTINEL_OK\n", encoding="utf-8")
        sentinel_bin.chmod(0o755)

    test_inherit_js = f"""
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {{ execFileSync }} = require('node:child_process');
const pkg = require('m18-fixture-pkg');

test('inherits workspace node_modules via NODE_PATH and .bin on PATH with isolated HOME', () => {{
  assert.equal(pkg.add22(20), 42);
  assert.equal(fs.existsSync(path.join(process.cwd(), 'node_modules')), false);
  const binOut = execFileSync('m18-bin-sentinel', [], {{ encoding: 'utf8' }}).trim();
  assert.equal(binOut, 'M18_BIN_SENTINEL_OK');
  const hostHome = fs.realpathSync({str(host_home)!r});
  const actualHome = fs.realpathSync(process.env.HOME);
  assert.notEqual(actualHome, hostHome);
  fs.writeFileSync(path.join(actualHome, 'r66-scratch-write.txt'), 'isolated', 'utf8');
}});
"""
    ver_ok, repo_ok = _run_node_case("m18-r66-nm-ok", setup_nm=_setup_real_nm, test_js=test_inherit_js)
    assert ver_ok["status"] == "PASSED", (ver_ok.get("failure_class"), ver_ok.get("stdout"), ver_ok.get("stderr"))
    assert ver_ok["tree_mutated"] is False
    assert ver_ok["isolation"].get("node_path_inherited") is True, ver_ok["isolation"]
    assert not (host_home / "r66-scratch-write.txt").exists(), "Host HOME must remain isolated"
    assert sorted(p.name for p in (repo_ok / "node_modules").iterdir()) == [".bin", "m18-fixture-pkg"]
    assert sorted(p.name for p in (repo_ok / "node_modules" / "m18-fixture-pkg").iterdir()) == ["index.js"]

    # 2) Symlinked `<workspace>/node_modules` is rejected (`node_path_inherited` is False and package is NOT inherited).
    ext_nm = tmp_path / "external-node-modules"
    (ext_nm / "m18-fixture-pkg").mkdir(parents=True)
    (ext_nm / "m18-fixture-pkg" / "index.js").write_text("module.exports = { add22: (n) => n + 22 };\n", encoding="utf-8")

    def _setup_symlink_nm(repo_dir: Path) -> None:
        (repo_dir / "node_modules").symlink_to(ext_nm)

    test_symlink_rejected_js = """
const test = require('node:test');
const assert = require('node:assert/strict');

test('symlinked workspace node_modules must not be inherited via NODE_PATH', () => {
  assert.throws(() => require('m18-fixture-pkg'), { code: 'MODULE_NOT_FOUND' });
});
"""
    ver_sym, _ = _run_node_case("m18-r66-nm-symlink", setup_nm=_setup_symlink_nm, test_js=test_symlink_rejected_js)
    assert ver_sym["status"] == "PASSED", (ver_sym.get("failure_class"), ver_sym.get("stdout"), ver_sym.get("stderr"))
    assert ver_sym["isolation"].get("node_path_inherited") is False, ver_sym["isolation"]

    # 3) Absent `node_modules` sets `node_path_inherited` to False.
    test_absent_js = """
const test = require('node:test');
const assert = require('node:assert/strict');

test('absent node_modules runs cleanly', () => {
  assert.equal(1 + 1, 2);
});
"""
    ver_abs, _ = _run_node_case("m18-r66-nm-absent", setup_nm=lambda _r: None, test_js=test_absent_js)
    assert ver_abs["status"] == "PASSED", ver_abs
    assert ver_abs["isolation"].get("node_path_inherited") is False, ver_abs["isolation"]

    # 4) Real `node_modules` with symlinked `.bin` inherits `NODE_PATH` but rejects symlinked `.bin` from `PATH`.
    ext_bin = tmp_path / "external-bin"
    ext_bin.mkdir()
    evil_bin = ext_bin / "m18-symlink-bin-sentinel"
    evil_bin.write_text("#!/bin/sh\necho SHOULD_NOT_RUN\n", encoding="utf-8")
    evil_bin.chmod(0o755)

    def _setup_symlink_bin(repo_dir: Path) -> None:
        pkg_dir = repo_dir / "node_modules" / "m18-fixture-pkg"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "index.js").write_text("module.exports = { add22: (n) => n + 22 };\n", encoding="utf-8")
        (repo_dir / "node_modules" / ".bin").symlink_to(ext_bin)

    test_symlink_bin_js = """
const test = require('node:test');
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const pkg = require('m18-fixture-pkg');

test('inherits real node_modules but skips symlinked .bin', () => {
  assert.equal(pkg.add22(20), 42);
  const res = spawnSync('m18-symlink-bin-sentinel', [], { encoding: 'utf8' });
  assert.ok(res.error && res.error.code === 'ENOENT', `Expected ENOENT, got ${res.error || res.status}`);
});
"""
    ver_sbin, _ = _run_node_case("m18-r66-bin-symlink", setup_nm=_setup_symlink_bin, test_js=test_symlink_bin_js)
    assert ver_sbin["status"] == "PASSED", (ver_sbin.get("failure_class"), ver_sbin.get("stdout"), ver_sbin.get("stderr"))
    assert ver_sbin["isolation"].get("node_path_inherited") is True, ver_sbin["isolation"]


def test_r66_ui_probe_views_validation_and_click_text_cli_flag(tmp_path):
    # 1) `ui_probe._build_parser()` accepts `--click-text`.
    parser = ui_probe._build_parser()
    parsed = parser.parse_args(["--html", "public/index.html", "--click-text", "New Entry"])
    assert getattr(parsed, "click_text", None) == "New Entry", parsed

    # 2) `_COLLECT_METRICS_JS` retains zero raw backslashes and valid JS syntax.
    assert "\\" not in ui_probe._COLLECT_METRICS_JS
    if node_bin := shutil.which("node"):
        js_file = tmp_path / "collect_metrics_m18.js"
        js_file.write_text(ui_probe._COLLECT_METRICS_JS, encoding="utf-8")
        chk = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, timeout=15, check=False)
        assert chk.returncode == 0, chk.stderr

    # 3) Valid `ui_probe.views` settings accepted (1 entry in html mode, 8 entries in server mode, omitted).
    html_ok = local_verification._ui_probe_settings(
        {
            "html": "public/index.html",
            "views": [{"name": "modal_open", "hash": "#details", "click_text": "Open Modal", "wait_ms": 400}],
        }
    )
    assert len(html_ok["views"]) == 1 and html_ok["views"][0]["name"] == "modal_open", html_ok

    server_views_8 = [
        {"name": f"view-{i}", "path": f"/items/{i}", "hash": f"#tab-{i}", "click_text": f"Tab {i}", "wait_ms": 200}
        for i in range(8)
    ]
    srv_ok = local_verification._ui_probe_settings(
        {"server": {"argv": ["python3", "server.py"]}, "views": server_views_8}
    )
    assert len(srv_ok["views"]) == 8, srv_ok

    # 4) Invalid `ui_probe.views` rejected with `INPUT_INVALID` and `field_path` under `/ui_probe/views`.
    invalid_cases = [
        {"html": "public/index.html", "views": []},
        {"html": "public/index.html", "views": "overview"},
        {
            "server": {"argv": ["python3", "server.py"]},
            "views": [{"name": f"v{i}"} for i in range(9)],
        },
        {
            "html": "public/index.html",
            "views": [{"name": "dup"}, {"name": "dup"}],
        },
        {"html": "public/index.html", "views": ["not-an-object"]},
        {"html": "public/index.html", "views": [{"name": "v1", "unexpected": True}]},
        {"html": "public/index.html", "views": [{}]},
        {"html": "public/index.html", "views": [{"name": ""}]},
        {"html": "public/index.html", "views": [{"name": "bad name"}]},
        {"html": "public/index.html", "views": [{"name": "bad/name"}]},
        {"html": "public/index.html", "views": [{"name": "a" * 33}]},
        {"html": "public/index.html", "views": [{"name": 123}]},
        # `path` is forbidden in `html` mode.
        {"html": "public/index.html", "views": [{"name": "v1", "path": "/sub"}]},
        # Invalid `path` in `server` mode.
        {"server": {"argv": ["python3", "server.py"]}, "views": [{"name": "v1", "path": "relative"}]},
        {"server": {"argv": ["python3", "server.py"]}, "views": [{"name": "v1", "path": "/../escape"}]},
        {"server": {"argv": ["python3", "server.py"]}, "views": [{"name": "v1", "path": "/bad\\slash"}]},
        {"server": {"argv": ["python3", "server.py"]}, "views": [{"name": "v1", "path": "/bad\x00nul"}]},
        {"server": {"argv": ["python3", "server.py"]}, "views": [{"name": "v1", "path": "/bad space"}]},
        # Invalid `hash`.
        {"html": "public/index.html", "views": [{"name": "v1", "hash": "no-hash-prefix"}]},
        {"html": "public/index.html", "views": [{"name": "v1", "hash": "#has space"}]},
        {"html": "public/index.html", "views": [{"name": "v1", "hash": "#has\nnewline"}]},
        {"html": "public/index.html", "views": [{"name": "v1", "hash": 42}]},
        # Invalid `click_text`.
        {"html": "public/index.html", "views": [{"name": "v1", "click_text": ""}]},
        {"html": "public/index.html", "views": [{"name": "v1", "click_text": "   "}]},
        {"html": "public/index.html", "views": [{"name": "v1", "click_text": "x" * 81}]},
        {"html": "public/index.html", "views": [{"name": "v1", "click_text": True}]},
        # Invalid `wait_ms`.
        {"html": "public/index.html", "views": [{"name": "v1", "wait_ms": -1}]},
        {"html": "public/index.html", "views": [{"name": "v1", "wait_ms": 15001}]},
        {"html": "public/index.html", "views": [{"name": "v1", "wait_ms": True}]},
        {"html": "public/index.html", "views": [{"name": "v1", "wait_ms": "300"}]},
        {"html": "public/index.html", "views": [{"name": "v1", "wait_ms": 12.5}]},
    ]
    for bad_cfg in invalid_cases:
        with pytest.raises(DeliveryError) as exc_info:
            local_verification._ui_probe_settings(bad_cfg)
        assert exc_info.value.code == "INPUT_INVALID", (bad_cfg, exc_info.value.as_dict())
        fp = exc_info.value.details.get("field_path")
        assert isinstance(fp, str) and fp.startswith("/ui_probe/views"), (bad_cfg, exc_info.value.as_dict())


def test_r66_run_ui_probe_multi_view_forwarding_screenshots_and_aggregation(tmp_path, monkeypatch):
    repo = tmp_path / "repo-multiview"
    (repo / "public").mkdir(parents=True)
    (repo / "public" / "index.html").write_text("<!doctype html><title>Static Multi</title><body>ok</body>", encoding="utf-8")
    (repo / "server.py").write_text(MULTI_VIEW_SERVER_PY, encoding="utf-8")

    scratch = tmp_path / "scratch-multiview"
    scratch.mkdir()
    home = tmp_path / "coco-home-multiview"
    home.mkdir(mode=0o700)

    captured_argvs: list[list[str]] = []
    fail_second_view = {"flag": False}

    def fake_run_probe(argv: list[str]) -> tuple[int, dict]:
        call_idx = len(captured_argvs)
        captured_argvs.append(list(argv))
        out_arg = argv[argv.index("--out") + 1]
        vp_arg = argv[argv.index("--viewports") + 1]
        viewports = ui_probe._parse_viewports(vp_arg)
        multi = "--viewports" in argv

        is_failed_view = fail_second_view["flag"] and call_idx == 1
        view_warning = f"V1_SAMPLE_WARN_VIEW_{call_idx}"
        view_issue = f"H5_RENDER_LEAK_VIEW_{call_idx}" if is_failed_view else None

        entries = []
        all_issues: list[str] = []
        all_warnings: list[str] = []
        for vp_i, (width, height) in enumerate(viewports):
            vp_out = ui_probe._resolve_viewport_out_path(Path(out_arg), width, height, multi=multi)
            assert vp_out is not None
            vp_out.parent.mkdir(parents=True, exist_ok=True)
            png_bytes = _make_distinct_png(
                10 + call_idx * 40 + vp_i * 10,
                30 + call_idx * 30,
                90 + vp_i * 50,
                ancillary_text=f"strip-me-{call_idx}-{width}x{height}",
            )
            vp_out.write_bytes(png_bytes)
            vp_label = f"{width}x{height}"
            vp_issues = [f"[{vp_label}] {view_issue}"] if view_issue else []
            all_issues.extend(vp_issues)
            all_warnings.append(f"[{vp_label}] {view_warning}")
            entries.append(
                {
                    "ok": True,
                    "viewport": {"width": width, "height": height},
                    "screenshot_path": str(vp_out.resolve()),
                    "console_errors": [],
                    "page_errors": [],
                    "dom_metrics": {
                        "title": f"View {call_idx}",
                        "root_text_len": 40,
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
                        "ergonomics": {"applicable": True, "signals": [], "visual_telemetry": {}},
                        "ergonomics_warnings": [view_warning],
                    },
                    "audit_passed": not vp_issues,
                    "audit_issues": vp_issues,
                }
            )
        return 0, {
            "ok": True,
            "engine": "mock-webkit",
            "target": argv[argv.index("--url") + 1] if "--url" in argv else argv[argv.index("--html") + 1],
            "viewports": entries,
            "audit_passed": not all_issues,
            "audit_issues": all_issues,
            "ergonomics_warnings": all_warnings,
        }

    monkeypatch.setattr(ui_probe, "run_probe", fake_run_probe)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(scratch / "pycache"),
    }

    # 1) Passing multi-view `server` mode (`path`, `hash`, `click_text`, `wait_ms`).
    server_settings = local_verification._ui_probe_settings(
        {
            "server": {"argv": [sys.executable, "server.py"], "ready_path": "/", "path": "/"},
            "viewports": ["1440x900", "390x844"],
            "audit": True,
            "views": [
                {"name": "list", "path": "/items", "hash": "#all", "wait_ms": 250},
                {"name": "create_modal", "path": "/items", "click_text": "New Item", "wait_ms": 600},
            ],
        }
    )
    receipt_ok = local_verification._run_ui_probe(
        repo, server_settings, scratch, env, home=home, scope="m18-r66-mv-ok"
    )
    assert receipt_ok["ok"] is True and receipt_ok["audit_passed"] is True, receipt_ok
    assert len(captured_argvs) == 2, captured_argvs

    # Verify per-view arguments forwarded cleanly.
    argv_0, argv_1 = captured_argvs
    assert "--url" in argv_0 and argv_0[argv_0.index("--url") + 1].endswith("/items#all"), argv_0
    assert "--wait-ms" in argv_0 and argv_0[argv_0.index("--wait-ms") + 1] == "250", argv_0
    assert "--click-text" not in argv_0, argv_0

    assert "--url" in argv_1 and argv_1[argv_1.index("--url") + 1].endswith("/items"), argv_1
    assert "--click-text" in argv_1 and argv_1[argv_1.index("--click-text") + 1] == "New Item", argv_1
    assert "--wait-ms" in argv_1 and argv_1[argv_1.index("--wait-ms") + 1] == "600", argv_1

    # Verify all 4 screenshots persisted with `"view"` + `"viewport"` metadata and distinct SHA-256.
    shots = receipt_ok.get("artifacts", {}).get("screenshots", [])
    assert len(shots) == 4, shots
    assert {(s.get("view"), s.get("viewport")) for s in shots} == {
        ("list", "1440x900"),
        ("list", "390x844"),
        ("create_modal", "1440x900"),
        ("create_modal", "390x844"),
    }, shots
    assert len({s["sha256"] for s in shots}) == 4, shots

    # Verify warnings aggregated across BOTH views and per-view summary in `receipt["views"]`.
    warns = receipt_ok.get("ergonomics_warnings") or []
    assert any("V1_SAMPLE_WARN_VIEW_0" in w for w in warns), warns
    assert any("V1_SAMPLE_WARN_VIEW_1" in w for w in warns), warns
    views_summary = receipt_ok.get("views")
    assert isinstance(views_summary, list) and len(views_summary) == 2, receipt_ok
    assert [v.get("name") for v in views_summary] == ["list", "create_modal"], views_summary

    # 2) Failing second view aggregates `audit_issues`, marks `audit_passed=False`, and STILL persists all screenshots.
    captured_argvs.clear()
    fail_second_view["flag"] = True
    receipt_fail = local_verification._run_ui_probe(
        repo, server_settings, scratch, env, home=home, scope="m18-r66-mv-fail"
    )
    assert receipt_fail["ok"] is True and receipt_fail["audit_passed"] is False, receipt_fail
    issues = receipt_fail.get("audit_issues") or []
    assert any("H5_RENDER_LEAK_VIEW_1" in iss for iss in issues), receipt_fail
    fail_shots = receipt_fail.get("artifacts", {}).get("screenshots", [])
    assert len(fail_shots) == 4, fail_shots
    assert {(s.get("view"), s.get("viewport")) for s in fail_shots} == {
        ("list", "1440x900"),
        ("list", "390x844"),
        ("create_modal", "1440x900"),
        ("create_modal", "390x844"),
    }, fail_shots

    # 3) Multi-view `html` mode forwards `--click-text` / `--wait-ms` and persists all views.
    captured_argvs.clear()
    fail_second_view["flag"] = False
    html_settings = local_verification._ui_probe_settings(
        {
            "html": "public/index.html",
            "viewports": ["1440x900"],
            "audit": True,
            "views": [
                {"name": "default_view", "wait_ms": 150},
                {"name": "drawer_view", "click_text": "Open Drawer", "wait_ms": 350},
            ],
        }
    )
    receipt_html = local_verification._run_ui_probe(
        repo, html_settings, scratch, env, home=home, scope="m18-r66-mv-html"
    )
    assert receipt_html["ok"] is True and receipt_html["audit_passed"] is True, receipt_html
    assert len(captured_argvs) == 2, captured_argvs
    assert "--click-text" in captured_argvs[1] and captured_argvs[1][captured_argvs[1].index("--click-text") + 1] == "Open Drawer"
    assert "--wait-ms" in captured_argvs[1] and captured_argvs[1][captured_argvs[1].index("--wait-ms") + 1] == "350"
    html_shots = receipt_html.get("artifacts", {}).get("screenshots", [])
    assert [(s.get("view"), s.get("viewport")) for s in html_shots] == [
        ("default_view", "1440x900"),
        ("drawer_view", "1440x900"),
    ], html_shots
    assert [v.get("name") for v in (receipt_html.get("views") or [])] == ["default_view", "drawer_view"]


# =============================================================================
# COCO-BETA-R67: HCI design philosophies, archetype decoupling, Oracle dedup, A4
# =============================================================================


def test_r67_hci_design_philosophies_and_catalogue_zero_overfitting():
    philosophies = getattr(design_references, "HCI_DESIGN_PHILOSOPHIES", None)
    assert philosophies, "controller.design_references must define non-empty HCI_DESIGN_PHILOSOPHIES"

    for profile in ("auto", "tactile_glass", "neutral_utility"):
        summary = design_references.render_design_catalogue_summary(design_profile=profile)
        assert isinstance(summary, str) and summary.strip()

        # Canvas-first / progressive disclosure (modals/drawers for infrequent create/edit actions).
        assert re.search(r"(?i)canvas[- ]first|progressive disclosure", summary), (profile, summary)
        assert re.search(r"(?i)modal|drawer", summary), (profile, summary)

        # Established HCI laws: Hick's Law, Fitts's Law, Gestalt, Recognition over Recall.
        assert re.search(r"(?i)hick", summary), (profile, summary)
        assert re.search(r"(?i)fitts", summary), (profile, summary)
        assert re.search(r"(?i)gestalt", summary), (profile, summary)
        assert re.search(r"(?i)recognition.{0,30}recall", summary), (profile, summary)

        # Zero demo-specific overfitting terms.
        assert not re.search(r"\bReconcile\b", summary), summary
        assert not re.search(r"\bCSV\b", summary), summary
        for forbidden in FORBIDDEN_DEMO_TERMS:
            assert not re.search(re.escape(forbidden), summary, re.IGNORECASE), (forbidden, summary)


def test_r67_prompt_archetype_decoupling_and_reviewed_oracle_deduplication(tmp_path):
    workbench_cta_bias = "single focal primary CTA comfortably above the desktop 900px fold at the natural end of the input path"

    # 1) Canvas-first / browsing archetypes (`data_table`, `dashboard_grid`, `master_detail`, `canvas_inspector`)
    #    omit workbench-era CTA bias and include canvas-first + modal/drawer transient action guidance.
    for archetype in ("data_table", "dashboard_grid", "master_detail", "canvas_inspector"):
        brief = _sample_design_brief(include_tokens=True)
        brief["layout_archetype"] = archetype
        ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-ui",
            attempt_id=f"att-{archetype}",
            role="develop",
            kind="change",
            owned_paths=["public"],
            delivery_mode="quality",
            extra_inputs={"oracle_design_brief": brief},
        )
        prompt = cli_harnesses._build_prompt(ctx, "# Reviewed Oracle\nUI behavioral contract.")
        assert workbench_cta_bias not in prompt, (archetype, prompt)
        assert re.search(r"(?i)canvas[- ]first|primary canvas|progressive disclosure", prompt), (archetype, prompt)
        assert re.search(r"(?i)modal|drawer", prompt), (archetype, prompt)

    # 2) `workbench` archetype (and omitted `design_brief`) replaces the superseded hardcoded 900px CTA
    #    pixel prescription (M20 COCO-BETA-R76) with pure workflow-aligned HCI philosophy.
    wb_brief = _sample_design_brief(include_tokens=True)
    wb_brief["layout_archetype"] = "workbench"
    for label, extra in (
        ("workbench", {"oracle_design_brief": wb_brief}),
        ("no_brief", {}),
    ):
        wb_ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-ui",
            attempt_id=f"att-{label}",
            role="develop",
            kind="change",
            owned_paths=["public"],
            delivery_mode="quality",
            extra_inputs=extra,
        )
        wb_prompt = cli_harnesses._build_prompt(wb_ctx, "# Reviewed Oracle\nWorkbench contract.")
        assert workbench_cta_bias not in wb_prompt, (label, wb_prompt)
        assert re.search(r"(?i)scroll[- ]back|hick|fitts|gestalt|primary layer", wb_prompt), (label, wb_prompt)

    # 3) `Reviewed Oracle:` deduplication when structured Oracle sections are rendered.
    lead_prose = "# Frozen Architecture Notes\nAll persisted timestamps use canonical UTC ISO-8601."
    trail_prose = "## Operational Boundary\nNever swallow structured API validation failures."
    dup_json_marker = "DUPLICATE_WORKPACKS_JSON_SENTINEL_R67"
    fenced_block = (
        "```coco-workpacks\n"
        + json.dumps(
            {
                "schema_version": 1,
                "intent_decisions": [{"topic": "dup", "decision": dup_json_marker, "source": "user_explicit"}],
                "acceptance_checks": ["Check 1"],
                "tasks": [],
            },
            indent=2,
        )
        + "\n```"
    )
    oracle_with_prose = f"{lead_prose}\n\n{fenced_block}\n\n{trail_prose}"

    structured_inputs = {
        "oracle_design_brief": {**_sample_design_brief(include_tokens=True), "layout_archetype": "data_table"},
        "oracle_intent_decisions": [
            {"topic": "storage", "decision": "Use atomic file writes.", "source": "user_explicit"}
        ],
        "oracle_design_decisions": [
            {
                "id": "DD-1",
                "topic": "api",
                "kind": "behavior",
                "decision": "Return 409 on conflict.",
                "rationale": "Deterministic concurrency.",
                "satisfies_constraints": ["R1"],
            }
        ],
        "oracle_verification_plan": [
            {"id": "VP-1", "layer": "integration", "outcome": "Conflict returns 409.", "covers": ["DD-1"]}
        ],
    }
    dedup_ctx = _sample_context(
        workspace=tmp_path,
        task_id="dev-ui",
        attempt_id="att-dedup",
        role="develop",
        kind="change",
        owned_paths=["public"],
        delivery_mode="quality",
        extra_inputs=structured_inputs,
    )
    dedup_prompt = cli_harnesses._build_prompt(dedup_ctx, oracle_with_prose)

    assert "Confirmed Baseline Requirements:" in dedup_prompt
    assert "Oracle Design Brief:" in dedup_prompt
    assert "Reviewed Oracle:" in dedup_prompt
    assert (
        dedup_prompt.index("Confirmed Baseline Requirements:")
        < dedup_prompt.index("Oracle Design Brief:")
        < dedup_prompt.index("Reviewed Oracle:")
    ), dedup_prompt
    assert lead_prose in dedup_prompt, dedup_prompt
    assert trail_prose in dedup_prompt, dedup_prompt
    assert dup_json_marker not in dedup_prompt, f"Duplicate coco-workpacks JSON was not stripped:\n{dedup_prompt}"
    assert "```coco-workpacks" not in dedup_prompt, dedup_prompt

    # 4) Fence-only `oracle_text` with structured sections still preserves `Reviewed Oracle:` header order
    #    and strips duplicate JSON.
    fence_only_prompt = cli_harnesses._build_prompt(dedup_ctx, fenced_block)
    assert "Reviewed Oracle:" in fence_only_prompt
    assert (
        fence_only_prompt.index("Confirmed Baseline Requirements:")
        < fence_only_prompt.index("Oracle Design Brief:")
        < fence_only_prompt.index("Reviewed Oracle:")
    ), fence_only_prompt
    assert dup_json_marker not in fence_only_prompt, fence_only_prompt
    assert "```coco-workpacks" not in fence_only_prompt, fence_only_prompt

    # 5) When structured Oracle sections are NOT rendered, `oracle_text` is kept verbatim.
    raw_ctx = _sample_context(
        workspace=tmp_path,
        task_id="dev-ui",
        attempt_id="att-raw-oracle",
        role="develop",
        kind="change",
        owned_paths=["public"],
        delivery_mode="quality",
    )
    raw_prompt = cli_harnesses._build_prompt(raw_ctx, oracle_with_prose)
    assert "Reviewed Oracle:\n" + oracle_with_prose in raw_prompt, raw_prompt
    assert dup_json_marker in raw_prompt, raw_prompt


def test_r67_ui_probe_a4_focal_count_readonly_vs_actionable_forms(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit verification")

    def _probe_signals(name: str, html_doc: str) -> tuple[dict, set[str], list[str]]:
        html_file = tmp_path / f"{name}.html"
        html_file.write_text(html_doc, encoding="utf-8")
        rc, res = ui_probe.run_probe(
            ["--html", str(html_file), "--viewport", "1440x900", "--audit", "--strict-ergonomics"]
        )
        assert rc == 0 and res["ok"] is True, (name, res)
        audit = res.get("audit") or {}
        erg = audit.get("ergonomics") or {}
        sig_ids = {s["id"] for s in (erg.get("signals") or []) if isinstance(s, dict) and s.get("id")}
        warnings = list(audit.get("ergonomics_warnings") or [])
        return erg, sig_ids, warnings

    # 1) Read-only dashboard (0 filled primary buttons, 1 date filter < 2 controls, no submit button,
    #    2 side-by-side cards so `ergApplicable=True`) -> MUST NOT emit `A4_FOCAL_COUNT`.
    erg_ro, sigs_ro, warns_ro = _probe_signals("readonly-dashboard", READONLY_DASHBOARD_NO_FOCAL_HTML)
    assert erg_ro.get("applicable") is True, erg_ro
    assert "A4_FOCAL_COUNT" not in sigs_ro, (erg_ro, warns_ro)
    assert not any("A4_FOCAL_COUNT" in w for w in warns_ro), warns_ro

    # 2) Actionable form page (3 visible form controls, 0 filled primary buttons) -> MUST emit `A4_FOCAL_COUNT`.
    erg_form, sigs_form, warns_form = _probe_signals("actionable-form", ACTIONABLE_FORM_NO_FOCAL_HTML)
    assert erg_form.get("applicable") is True, erg_form
    assert "A4_FOCAL_COUNT" in sigs_form, (erg_form, warns_form)
    assert any("A4_FOCAL_COUNT" in w for w in warns_form), warns_form

    # 3) Page with 1 control + visible `submit` button and 0 filled buttons -> MUST emit `A4_FOCAL_COUNT`.
    erg_sub, sigs_sub, warns_sub = _probe_signals("mini-submit-form", MINI_SUBMIT_FORM_NO_FOCAL_HTML)
    assert erg_sub.get("applicable") is True, erg_sub
    assert "A4_FOCAL_COUNT" in sigs_sub, (erg_sub, warns_sub)

    # 4) Read-only dashboard with 4 filled primary buttons above fold (> 3) -> MUST emit `A4_FOCAL_COUNT`.
    erg_many, sigs_many, warns_many = _probe_signals("too-many-focal", TOO_MANY_FOCAL_BUTTONS_HTML)
    assert erg_many.get("applicable") is True, erg_many
    assert "A4_FOCAL_COUNT" in sigs_many, (erg_many, warns_many)
    assert any("A4_FOCAL_COUNT" in w for w in warns_many), warns_many


# =============================================================================
# COCO-BETA-R68: Cross-harness effort adaptation, suffix alignment & docs
# =============================================================================


def test_r68_cross_harness_effort_adaptation_and_model_suffix_alignment(tmp_path, monkeypatch):
    # 1) `ResourceManager.candidates` & `resource_selection` cross-harness effort adaptation.
    cfg_path = tmp_path / "resources-r68.json"
    cfg_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "mixed": {
                        "maxConcurrent": 4,
                        "pool": {
                            "develop": [
                                {"model": "gemini-4-hydrogen-high", "effort": "high", "harness": "agy_exec"},
                                {"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"},
                                {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
                                {"model": "gpt-6.2-sol", "effort": "ultra", "harness": "codex_exec"},
                            ]
                        },
                    },
                    "exact_precedence": {
                        "maxConcurrent": 4,
                        "pool": {
                            "develop": [
                                {"model": "gemini-4-hydrogen-high", "effort": "high", "harness": "agy_exec"},
                                {"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"},
                                {"model": "gemini-4-hydrogen-ultra", "effort": "ultra", "harness": "agy_exec"},
                                {"model": "gpt-6.2-sol", "effort": "ultra", "harness": "codex_exec"},
                                {"model": "gpt-6.2-sol", "effort": "max", "harness": "codex_exec"},
                            ]
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    rm = ResourceManager(cfg_path)
    assert rm.reload()["loaded"] is True
    for h_name in ("agy_exec", "codex_exec"):
        rm.observe_host(source=f"m18-obs-{h_name}", harness=h_name)

    def _selected(group: str, constraints: dict) -> list[tuple[str, str, str]]:
        res = rm.candidates("develop", [group], constraints=constraints)
        return [(c["entry"]["harness"], c["entry"]["model"], c["entry"]["effort"]) for c in res["candidates"]]

    # (a) `agy` pool: `model="hydrogen"` + `effort="xhigh"` OR `effort="ultra"` selects ONLY `gemini-4-hydrogen-xhigh`.
    assert _selected("mixed", {"model": "hydrogen", "effort": "xhigh"}) == [
        ("agy_exec", "gemini-4-hydrogen-xhigh", "xhigh")
    ]
    assert _selected("mixed", {"model": "hydrogen", "effort": "ultra"}) == [
        ("agy_exec", "gemini-4-hydrogen-xhigh", "xhigh")
    ]

    # (b) Exact match takes precedence when `ultra` exists in the `agy` pool.
    assert _selected("exact_precedence", {"model": "hydrogen", "effort": "ultra"}) == [
        ("agy_exec", "gemini-4-hydrogen-ultra", "ultra")
    ]
    assert _selected("exact_precedence", {"model": "hydrogen", "effort": "xhigh"}) == [
        ("agy_exec", "gemini-4-hydrogen-xhigh", "xhigh")
    ]

    # (c) `codex` pool adapts `max -> ultra` when `max` is absent, and prefers exact `max` when present.
    assert _selected("mixed", {"harness": "codex", "effort": "max"}) == [
        ("codex_exec", "gpt-6.2-sol", "ultra")
    ]
    assert _selected("exact_precedence", {"harness": "codex", "effort": "max"}) == [
        ("codex_exec", "gpt-6.2-sol", "max")
    ]

    # (d) Multi-layer `resource_selection` preserves cross-harness effort equivalence cleanly.
    agy_proj = {"policy": {"resources": {"constraints": {"harness": ["agy", "codex"], "effort": ["high", "ultra"]}}}}
    agy_task = {
        "role": "develop",
        "resource_policy": {"constraints": {"harness": "agy", "model": "hydrogen", "effort": "xhigh"}},
    }
    groups_agy, constraints_agy, _ = resource_selection(agy_proj, agy_task, "develop", ["mixed"], None)
    assert _selected(groups_agy[0], constraints_agy) == [
        ("agy_exec", "gemini-4-hydrogen-xhigh", "xhigh")
    ], constraints_agy

    codex_proj = {"policy": {"resources": {"constraints": {"harness": ["codex"], "effort": ["ultra"]}}}}
    codex_task = {
        "role": "develop",
        "resource_policy": {"constraints": {"harness": "codex_exec", "effort": "max"}},
    }
    groups_cdx, constraints_cdx, _ = resource_selection(codex_proj, codex_task, "develop", ["mixed"], None)
    assert _selected(groups_cdx[0], constraints_cdx) == [
        ("codex_exec", "gpt-6.2-sol", "ultra")
    ], constraints_cdx

    # 2) `_run_agy_exec` stale model-suffix alignment & `_run_codex_exec` `max -> ultra` normalization.
    monkeypatch.setattr(cli_harnesses, "_fetch_oracle", lambda _ctx: None)
    monkeypatch.setattr(
        cli_harnesses,
        "_put_object",
        lambda _ctx, content: hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )

    ws_agy = tmp_path / "ws-r68-agy"
    ws_agy.mkdir()
    agy_argv_log = tmp_path / "r68-agy-argv.jsonl"
    mock_agy = _make_executable(
        tmp_path / "bin-r68-agy" / "agy",
        f"""
import json, sys
from pathlib import Path
with Path({str(agy_argv_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:]}}) + '\\n')
print(json.dumps({{'event': 'result', 'result': {{'status': 'SUCCESS', 'response': 'Aligned OK'}}}}))
""",
    )
    agy_ctx = _sample_context(
        workspace=ws_agy,
        task_id="t-oracle",
        attempt_id="att-r68-agy",
        role="test",
        kind="analysis",
        owned_paths=[],
    )

    for idx, (req_model, req_effort, exp_model, exp_effort) in enumerate(
        (
            ("gemini-4-hydrogen-high", "xhigh", "gemini-4-hydrogen", "xhigh"),
            ("gemini-4-hydrogen-high", "ultra", "gemini-4-hydrogen", "xhigh"),
            ("gemini-4-hydrogen-xhigh", "low", "gemini-4-hydrogen", "low"),
        )
    ):
        rc, _, out_p = _run_cli_driver(
            monkeypatch,
            adapter="agy_exec",
            binary=mock_agy,
            context=agy_ctx,
            requested_model=req_model,
            requested_effort=req_effort,
            case_dir=tmp_path / f"case-r68-agy-{idx}",
        )
        assert rc == 0, out_p.read_text(encoding="utf-8") if out_p.exists() else "no outcome"

    agy_calls = _read_jsonl(agy_argv_log)
    assert len(agy_calls) == 3, agy_calls
    for call, (exp_model, exp_effort) in zip(
        agy_calls,
        (("gemini-4-hydrogen", "xhigh"), ("gemini-4-hydrogen", "xhigh"), ("gemini-4-hydrogen", "low")),
        strict=True,
    ):
        args = call["argv"]
        p_idx = args.index("-p")
        flags = args[:p_idx]
        assert flags[flags.index("--model") + 1] == exp_model, args
        assert flags[flags.index("--effort") + 1] == exp_effort, args

    # `_run_codex_exec` normalizes `max -> ultra`.
    ws_cdx = tmp_path / "ws-r68-codex"
    _init_git_worktree(ws_cdx, {"server/app.mjs": "export const v = 1;\n"})
    cdx_argv_log = tmp_path / "r68-codex-argv.jsonl"
    mock_codex = _make_executable(
        tmp_path / "bin-r68-codex" / "codex",
        f"""
import json, sys
from pathlib import Path
with Path({str(cdx_argv_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:]}}) + '\\n')
Path('server/app.mjs').write_text('export const v = 2;\\n', encoding='utf-8')
print(json.dumps({{'type': 'turn.completed'}}))
""",
    )
    cdx_ctx = _sample_context(
        workspace=ws_cdx,
        task_id="dev-server",
        attempt_id="att-r68-codex",
        role="develop",
        kind="change",
        owned_paths=["server"],
    )
    rc_cdx, _, out_cdx = _run_cli_driver(
        monkeypatch,
        adapter="codex_exec",
        binary=mock_codex,
        context=cdx_ctx,
        requested_model="gpt-6.2-sol",
        requested_effort="max",
        case_dir=tmp_path / "case-r68-codex",
    )
    assert rc_cdx == 0, out_cdx.read_text(encoding="utf-8") if out_cdx.exists() else "no outcome"
    cdx_calls = _read_jsonl(cdx_argv_log)
    assert len(cdx_calls) == 1, cdx_calls
    cdx_args = cdx_calls[0]["argv"]
    assert 'model_reasoning_effort="ultra"' in cdx_args, cdx_args
    assert 'model_reasoning_effort="max"' not in cdx_args, cdx_args

    # 3) `t-oracle` prompt advertises `xhigh` among supported effort tiers.
    oracle_prompt = cli_harnesses._build_prompt(agy_ctx, None)
    assert "xhigh" in oracle_prompt, oracle_prompt


def test_r68_skills_readme_m18_alignment_budget_and_zero_overfitting():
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

    # M18 required topics across SKILL.md, leader.md, and README.md.
    for name, content in (
        ("skills/SKILL.md", skill_md),
        ("skills/roles/leader.md", leader_md),
        ("README.md", readme_md),
    ):
        assert "codex queue" in content, f"Expected `codex queue` in {name}"
        assert "delivery_mode" in content, f"Expected `delivery_mode` in {name}"
        assert "live_progress" in content, f"Expected `live_progress` in {name}"
        assert "stream-json" in content, f"Expected `stream-json` in {name}"
        assert "NODE_PATH" in content, f"Expected `NODE_PATH` in {name}"
        assert "ui_probe.views" in content, f"Expected `ui_probe.views` in {name}"
        assert "xhigh" in content, f"Expected `xhigh` in {name}"

    # Preserve critical prior anchors after M18 compaction.
    for name, content in (("skills/SKILL.md", skill_md), ("skills/roles/leader.md", leader_md)):
        for anchor in (
            "agy_exec",
            "wave.start",
            "analysis_content",
            "wait_ms",
            "wave.acquire",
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

    # Strictly zero demo-specific overfitting terms across ALL skills and README.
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
