"""Independent Test Oracle for CoCo M20 (Beta 17): COCO-BETA-R75 through COCO-BETA-R78.

Derived strictly from `docs/specs/spike/philosophy-reference-prompt-and-friction-reduction.md`
and public intent, controller, command-contract, design-reference, architect,
UI probe, and CLI harness contracts.

Uses real Controller SQLite stores, real temporary Git repositories and
worktrees, real Node `node --test` isolated verifications, real local mock
`agy` CLI binaries, and real macOS Swift WebKit `coco-ui-probe` offscreen
rendering. No production code, docs, skills, or existing tests are modified.

Covers:
1. COCO-BETA-R75 (`controller/intent.py`, `controller/core.py`,
   `controller/command_contracts.py`, `adapters/cli_harnesses.py`):
   - Option B progressive read-only reference files in `_resolve_oracle_document`
     (`strip_workpacks=True`, `reference_dir`, `max_chars=8000`, `0700` dir /
     `0600` `oracle-<digest12>.md`, symlink refusal, structured heading + char
     count + `oracle_document_path` + absolute reference path summary with zero
     mid-text/mid-fence `...` truncation), `_grant_lease` integration, and
     preserved `_resolve_oracle_preview(..., max_chars=600)` compatibility.
   - Option B progressive reference file in `cli_harnesses._build_prompt(...,
     artifact_dir=...)` when deduplicated Oracle exceeds 8000 chars.
   - `agy_exec` `--resume` delta retry prompt (`_build_resume_delta_prompt`),
     Option B `0600` JSON spillover for `retry_context` > 2000 chars,
     mock-preview restraint guidance for narrow/copy retries, and automatic
     switch back to full `_build_prompt` when `--resume` fails (non-zero exit or
     invalid JSON) and falls back to a fresh session.
   - `task.retry(effort=...)` explicit effort override with
     `effort_oracle_binding` preservation (no `ORACLE_INPUT_DRIFT` on dispatch
     or verification), `task.retried` event `retry_effort_from`/`retry_effort_to`,
     invalid-effort rejection, and mutual exclusion with `escalate_effort=True`.
2. COCO-BETA-R76 (`controller/design_references.py`, `adapters/cli_harnesses.py`,
   `controller/architect.py`, `controller/ui_probe.py`):
   - Pure design philosophy in `render_design_catalogue_summary` preserving all
     backward-compatibility invariants (`DESIGN_CATALOGUE_VERSION == 1`, 8
     archetypes, >= 8 mature systems, 5 profiles, 200..12000 chars, zero demo
     terms) while articulating complete spatial & action-tiering philosophy
     (space for info + frequent actions at primary layer + infrequent
     create/edit/configure flows in secondary layers), Return-to-Origin
     navigation continuity across multi-entry views, classic HCI laws (Hick,
     Fitts, Gestalt, Recognition over Recall), and creative requirement-grounded
     derivation instead of fixed templates.
   - `adapters/cli_harnesses.py` `t-oracle` and UI `develop` (`quality`) prompts
     stripped of hardcoded concrete UI micro-recipes while preserving complete
     HCI philosophy, Return-to-Origin continuity, `ui_locale`, and
     `docs/.agent/conventions/frontend.md` guidance.
   - `design_brief.view_archetypes` validation (1..12 entries mapping non-blank
     view names to supported `LAYOUT_ARCHETYPES`) and `_render_design_brief`
     rendering.
   - Live macOS WebKit `coco-ui-probe` `A4_FOCAL_COUNT` repeated item action
     grouping: 6 `<article>` cards or 6 `<tr>` rows with 1 saturated filled
     action button each do NOT trigger `A4_FOCAL_COUNT` and report
     `repeated_item_action_count >= 6`, `raw_focal_count >= 6`,
     `effective_focal_count <= 3`; 4 competing page-level saturated filled
     buttons outside repeated sibling item containers STILL trigger
     `A4_FOCAL_COUNT`, and desktop actionable forms with 0 focal buttons still
     trigger `A4_FOCAL_COUNT`.
3. COCO-BETA-R77 (`controller/command_contracts.py`, `controller/core.py`,
   `controller/architect.py`, `docs/specs/spike/home-paths-recovery-locale-and-resume.md`,
   `skills/SKILL.md`, `skills/roles/leader.md`, `README.md`):
   - `command.contract` (`inspect_command_contract`) `response_shape` metadata
     with accurate `envelope`, `top_level_keys`, and optional `result_keys` /
     `item_keys` across read, array, and write commands.
   - `wave.start` `attach_running` contract field and tolerant `task_ids`
     handling (`READY` dispatched, in-flight `cli_sandbox` attached to
     `watched_attempt_ids`, `DONE` safely skipped; blocked/unready or active
     `native_lease` fails closed with `STATE_CONFLICT` + `not_ready_task_ids`;
     all-`DONE` raises `STATE_CONFLICT`; unknown ID raises `NOT_FOUND`).
   - `coco-architect validate` accepting both `--file <path>` and positional
     `<path>`, and rejecting neither or both with `INPUT_INVALID` (exit code 2).
   - Spec typo fix (`baseline.approve` absent from
     `home-paths-recovery-locale-and-resume.md`), `SKILL.md` + `leader.md`
     `<= 22,000` bytes with zero demo overfitting terms, `managit` target-repo
     governance boundary note, and `response_shape` / `task.retry` `effort`
     guidance.
4. COCO-BETA-R78 (`controller/core.py`):
   - Native committed worktree safe adoption via `lease.release(outcome="SUCCEEDED")`
     WITHOUT `auto_commit_worktree=False`: clean worker `git commit` within
     `owned_paths` adopts cleanly into `OUTPUT_READY` (`verified_git_commits ==
     [head]`), out-of-scope commit fails closed with `PR_PATH_SCOPE_VIOLATION`
     (or `OWNED_PATH_VIOLATION`), mixed commit + dirty uncommitted edits still
     fails closed with `WORKSPACE_HEAD_CHANGED`, and empty worktree fails closed.
   - `task.retry(reopen_completed_local=True)` extended to completed local
     `test/verification` tasks: returns `DONE` (`completion_tier="local"`)
     `test/verification` task to `READY`, clears completion fields, preserves
     `oracle_ref`, records `task.retried` with `reopen_completed_local: True`,
     and rejects non-`DONE`, non-`local`, or `test/analysis` tasks with
     `STATE_CONFLICT`.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import textwrap

import pytest

import adapters.cli_harnesses as cli_harnesses
import controller.architect as architect
import controller.changes as changes
from controller.command_contracts import COMMAND_CONTRACTS, inspect_command_contract
from controller.core import Caller
import controller.design_references as design_references
from controller.errors import DeliveryError
import controller.intent as intent
from controller.storage import digest as storage_digest
import controller.ui_probe as ui_probe
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    _MultiNodeDelivery,
    _sample_workpacks_payload,
)
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    NODE_CORE_ONLY_TEST,
    _make_executable,
    _read_jsonl,
)
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    EXPECTED_ARCHETYPES,
    FORBIDDEN_DEMO_TERMS as M15_FORBIDDEN_DEMO_TERMS,
    _sample_design_brief,
)


REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_DEMO_TERMS = (
    *M15_FORBIDDEN_DEMO_TERMS,
    "Release Inspector",
    "ResourceHub",
    "TriageDesk",
)

FORBIDDEN_HARDCODED_UI_RECIPES = (
    "never render visible native radio/checkbox circles",
    "at most 2 visible border nesting levels",
    "monospace typography for code/data payloads",
    "single focal primary CTA comfortably above the desktop 900px fold",
)

EXPECTED_MATURE_DESIGN_SYSTEMS = (
    "Apple HIG",
    "Material 3",
    "Stripe",
    "VS Code",
    "Figma",
    "Notion",
    "Airtable",
    "GitHub Primer",
    "Shopify Polaris",
    "Refactoring UI",
    "WCAG 2.2",
    "Raycast",
    "ChatGPT",
)


# ---------------------------------------------------------------------------
# Independent M20 helpers
# ---------------------------------------------------------------------------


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
    goal: str = "Execute M20 contract task",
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
        "project_id": "m20-contract",
        "run_id": "run-m20",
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
    document_path: str | None = None,
) -> dict:
    """Acquire native_lease analysis task, release output, freeze Oracle, and complete task."""
    acq = project.write(
        "wave.acquire",
        config_groups=["g"],
        task_ids=[analysis_task_id],
        caller_harness="codex",
        execution_mode="auto",
        lease_ttl_seconds=600,
    )
    assert len(acq["granted"]) == 1, acq
    aid = acq["granted"][0]["attempt_id"]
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
    if document_path:
        reg_payload["document_path"] = document_path
    oracle = project.write("oracle.register", **reg_payload)
    t_after = project.get(analysis_task_id)
    project.write(
        "task.complete",
        task_id=analysis_task_id,
        expected_revision=t_after["revision"],
        review_ref=review_ref,
    )
    return oracle


def _has_balanced_backtick_fences(text: str) -> bool:
    """Return True iff top-level fenced ``` code blocks are balanced (no mid-fence truncation)."""
    in_fence = False
    fence_len = 0
    for line in text.splitlines():
        if not in_fence:
            m = re.match(r"^ {0,3}(`{3,})[^`]*$", line)
            if m:
                in_fence = True
                fence_len = len(m.group(1))
        else:
            m = re.match(r"^ {0,3}(`{3,})[ \t]*$", line)
            if m and len(m.group(1)) >= fence_len:
                in_fence = False
                fence_len = 0
    return not in_fence


def _build_large_oracle_markdown(
    *,
    prose_repeat: int = 85,
    include_workpacks_fence: bool = True,
    secret_token: str | None = None,
) -> str:
    """Build deterministic Markdown Oracle with headings, a fence crossing char 8000, and optional coco-workpacks."""
    parts = [
        "# Main Contract Overview",
        "HEAD_ORACLE_SENTINEL_M20: Establish deterministic domain invariants and clean module interfaces.",
        "",
        "## Data & State Invariants",
    ]
    for idx in range(prose_repeat):
        parts.append(
            f"- Invariant {idx:03d}: Persist state atomically using explicit revision checks and "
            "deterministic validation errors across all boundaries."
        )
    if secret_token:
        parts.append(f"- Redaction check token: api_key={secret_token}")
    parts.extend(
        [
            "",
            "### Wire Protocol Schema",
            "```python",
            "def verify_boundary(payload: dict) -> bool:",
            "    # Code block positioned well across the 8000-char boundary to catch mid-fence truncation.",
            "    return isinstance(payload, dict) and bool(payload.get('id'))",
            "```",
            "",
            "## Error Matrix & Boundaries",
            "TAIL_ORACLE_SENTINEL_M20: Reject malformed payloads with structured INPUT_INVALID diagnostics.",
        ]
    )
    if include_workpacks_fence:
        wp_payload = {
            "schema_version": 1,
            "intent_decisions": [
                {
                    "topic": f"topic_{i}",
                    "decision": f"WORKPACK_DUP_SENTINEL_M20_{i:02d} " + ("x" * 180),
                    "source": "user_explicit",
                }
                for i in range(25)
            ],
            "acceptance_checks": ["All contract invariants hold."],
            "tasks": [],
        }
        parts.extend(
            [
                "",
                "```coco-workpacks",
                json.dumps(wp_payload, indent=2),
                "```",
            ]
        )
    return "\n".join(parts) + "\n"


def _assert_char_count_reported(summary: str, full_text: str) -> None:
    """Assert summary reports the character length of full_text (raw or stripped, plain or comma-formatted)."""
    lengths = {len(full_text), len(full_text.strip())}
    candidates = {str(n) for n in lengths} | {f"{n:,}" for n in lengths}
    assert any(tok in summary for tok in candidates), (
        f"Expected structured summary to include total char count ({sorted(candidates)}), got:\n{summary}"
    )


def _assert_zero_demo_overfitting(text: str, label: str) -> None:
    assert not re.search(r"\bReconcile\b", text), f"Overfitting term 'Reconcile' found in {label}"
    assert not re.search(r"\bCSV\b", text), f"Overfitting term 'CSV' found in {label}"
    for forbidden in FORBIDDEN_DEMO_TERMS:
        assert not re.search(re.escape(forbidden), text, re.IGNORECASE), (
            f"Overfitting term {forbidden!r} found in {label}"
        )


def _assert_complete_spatial_and_hci_philosophy(text: str, label: str) -> None:
    # 1) Complete spatial & action-tiering philosophy:
    #    space for information + frequent/direct actions at primary layer +
    #    infrequent create/edit/configure flows in secondary/on-demand layers.
    assert re.search(r"(?i)(space|canvas).{0,60}(info|data|brows|scan|read|content)", text), (
        f"Missing 'space for information/browsing' philosophy in {label}:\n{text}"
    )
    assert re.search(
        r"(?i)(frequent|high[- ]freq|direct action|primary[- ]layer|primary layer|primary surface)",
        text,
    ), f"Missing frequent/primary-layer action philosophy in {label}:\n{text}"
    assert re.search(
        r"(?i)(infrequent|low[- ]freq|secondary|on[- ]demand|modal|drawer|popover)",
        text,
    ), f"Missing infrequent/secondary-layer disclosure philosophy in {label}:\n{text}"

    # 2) Return-to-Origin navigation continuity across multi-entry views.
    assert re.search(
        r"(?i)(return[- ]to[- ]origin|originat(?:ing|e).{0,25}view|source\s+view|previous\s+view|direct(?:ly)?\s+entered|multi[- ]entry)",
        text,
    ), f"Missing Return-to-Origin navigation continuity philosophy in {label}:\n{text}"

    # 3) Classic HCI laws: Hick, Fitts, Gestalt, Recognition over Recall.
    assert re.search(r"(?i)hick", text), f"Missing Hick's Law in {label}"
    assert re.search(r"(?i)fitts", text), f"Missing Fitts's Law in {label}"
    assert re.search(r"(?i)gestalt", text), f"Missing Gestalt grouping in {label}"
    assert re.search(r"(?i)recognition.{0,30}recall", text), f"Missing Recognition over Recall in {label}"


# ---------------------------------------------------------------------------
# HTML fixtures for live `coco-ui-probe` A4_FOCAL_COUNT verification (R76)
# ---------------------------------------------------------------------------

REPEATED_ARTICLE_CARDS_BOARD_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <title>Operations Board</title>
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
          padding: 20px 28px;
          background: var(--bg);
          color: var(--fg);
          font-family: -apple-system, BlinkMacSystemFont, sans-serif;
          font-size: 14px;
          line-height: 1.45;
        }
        header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          margin-bottom: 16px;
        }
        h1 { margin: 0; font-size: 20px; }
        .ghost-btn {
          height: 36px;
          padding: 0 14px;
          border-radius: 8px;
          border: 1px solid var(--border);
          background: var(--surface);
          color: var(--fg);
          font-weight: 600;
        }
        main.board {
          display: grid;
          grid-template-columns: repeat(3, minmax(0, 1fr));
          gap: 16px;
        }
        article.item-card {
          background: var(--surface);
          border: 1px solid var(--border);
          border-radius: 10px;
          padding: 16px;
          min-height: 180px;
          display: flex;
          flex-direction: column;
          justify-content: space-between;
          gap: 12px;
        }
        article.item-card h2 { margin: 0 0 6px; font-size: 15px; }
        article.item-card p { margin: 0; color: var(--muted); }
        button.card-action {
          align-self: flex-start;
          height: 34px;
          padding: 0 14px;
          border: none;
          border-radius: 8px;
          background: var(--accent);
          color: #ffffff;
          font-weight: 600;
        }
      </style>
    </head>
    <body>
      <header>
        <h1>Active Queue Board</h1>
        <button type="button" class="ghost-btn">New Entry</button>
      </header>
      <main class="board">
        <article class="item-card">
          <div><h2>Item Alpha</h2><p>Ready for next stage handoff with complete telemetry and owner assigned.</p></div>
          <button type="button" class="card-action">Advance</button>
        </article>
        <article class="item-card">
          <div><h2>Item Beta</h2><p>Verification report uploaded and waiting on transition trigger.</p></div>
          <button type="button" class="card-action">Advance</button>
        </article>
        <article class="item-card">
          <div><h2>Item Gamma</h2><p>Dependencies resolved; scheduled for immediate status progression.</p></div>
          <button type="button" class="card-action">Advance</button>
        </article>
        <article class="item-card">
          <div><h2>Item Delta</h2><p>Review notes cleared with zero open blockers on current milestone.</p></div>
          <button type="button" class="card-action">Advance</button>
        </article>
        <article class="item-card">
          <div><h2>Item Epsilon</h2><p>Smoke suite green across target configurations; ready to proceed.</p></div>
          <button type="button" class="card-action">Advance</button>
        </article>
        <article class="item-card">
          <div><h2>Item Zeta</h2><p>Artifacts hashed and archived for routine promotion step.</p></div>
          <button type="button" class="card-action">Advance</button>
        </article>
      </main>
    </body>
    </html>
    """
)

REPEATED_TABLE_ROWS_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <title>Operations Table</title>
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
          padding: 20px 28px;
          background: var(--bg);
          color: var(--fg);
          font-family: -apple-system, BlinkMacSystemFont, sans-serif;
          font-size: 14px;
        }
        header { margin-bottom: 14px; }
        h1 { margin: 0; font-size: 20px; }
        table {
          width: 100%;
          border-collapse: collapse;
          background: var(--surface);
          border: 1px solid var(--border);
        }
        th, td {
          text-align: left;
          padding: 10px 14px;
          border-bottom: 1px solid var(--border);
        }
        button.row-action {
          height: 32px;
          padding: 0 12px;
          border: none;
          border-radius: 6px;
          background: var(--accent);
          color: #ffffff;
          font-weight: 600;
        }
      </style>
    </head>
    <body>
      <header><h1>Pending Transitions</h1></header>
      <main>
        <table>
          <thead><tr><th>ID</th><th>Summary</th><th>Action</th></tr></thead>
          <tbody>
            <tr><td>REC-1</td><td>Primary queue entry one with clean checks.</td><td><button type="button" class="row-action">Approve</button></td></tr>
            <tr><td>REC-2</td><td>Primary queue entry two with clean checks.</td><td><button type="button" class="row-action">Approve</button></td></tr>
            <tr><td>REC-3</td><td>Primary queue entry three with clean checks.</td><td><button type="button" class="row-action">Approve</button></td></tr>
            <tr><td>REC-4</td><td>Primary queue entry four with clean checks.</td><td><button type="button" class="row-action">Approve</button></td></tr>
            <tr><td>REC-5</td><td>Primary queue entry five with clean checks.</td><td><button type="button" class="row-action">Approve</button></td></tr>
            <tr><td>REC-6</td><td>Primary queue entry six with clean checks.</td><td><button type="button" class="row-action">Approve</button></td></tr>
          </tbody>
        </table>
      </main>
    </body>
    </html>
    """
)

COMPETING_TOP_LEVEL_FOCAL_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <title>Competing Global CTAs</title>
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
          font-size: 14px;
        }
        header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 16px;
          margin-bottom: 20px;
        }
        .global-actions {
          display: flex;
          gap: 12px;
        }
        .cta {
          height: 38px;
          padding: 0 16px;
          border: none;
          border-radius: 8px;
          color: #ffffff;
          font-weight: 600;
        }
        .cta-1 { background: #2563eb; }
        .cta-2 { background: #16a34a; }
        .cta-3 { background: #dc2626; }
        .cta-4 { background: #7c3aed; }
        main {
          padding: 20px;
          background: var(--surface);
          border: 1px solid var(--border);
          border-radius: 10px;
        }
      </style>
    </head>
    <body>
      <header>
        <h1>Workspace Overview</h1>
        <div class="global-actions">
          <button type="button" class="cta cta-1">Deploy Now</button>
          <button type="button" class="cta cta-2">Sync All</button>
          <button type="button" class="cta cta-3">Purge Cache</button>
          <button type="button" class="cta cta-4">Export Bundle</button>
        </div>
      </header>
      <main>
        <p>Four competing page-level saturated filled primary buttons outside repeated item containers must still trigger A4_FOCAL_COUNT.</p>
      </main>
    </body>
    </html>
    """
)

DESKTOP_FORM_ZERO_FOCAL_HTML = textwrap.dedent(
    """\
    <!doctype html>
    <html lang="en">
    <head>
      <meta charset="utf-8">
      <title>Desktop Form Without Filled CTA</title>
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
          font-size: 14px;
        }
        form {
          max-width: 520px;
          padding: 20px;
          background: var(--surface);
          border: 1px solid var(--border);
          border-radius: 10px;
          display: flex;
          flex-direction: column;
          gap: 12px;
        }
        input {
          height: 36px;
          padding: 0 10px;
          border: 1px solid var(--border);
          border-radius: 6px;
        }
        button {
          height: 36px;
          padding: 0 14px;
          border: 1px solid var(--border);
          border-radius: 6px;
          background: transparent;
          color: var(--fg);
        }
      </style>
    </head>
    <body>
      <main>
        <h1>Settings</h1>
        <form>
          <label for="f-name">Name</label>
          <input id="f-name" type="text" placeholder="Enter name">
          <label for="f-email">Email</label>
          <input id="f-email" type="email" placeholder="Enter email">
          <button type="submit">Save</button>
        </form>
      </main>
    </body>
    </html>
    """
)


# =============================================================================
# COCO-BETA-R75: Option B Progressive Reference, Delta Retry Prompt & `effort`
# =============================================================================


def test_r75_intent_resolve_oracle_document_option_b_and_grant_lease(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r75-optb"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r75-optb",
            scope="m20-r75-optb",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 2, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        p.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m20-r75", "harness": "codex_exec"},
        )

        store = harness.controller.store
        scope = p.scope

        # 1) Raw Oracle > 8000 chars ONLY because of a redundant ```coco-workpacks``` fence;
        #    after stripping the fence (`strip_workpacks=True`), prose is <= 8000 and MUST be returned inline!
        short_prose_with_big_fence = _build_large_oracle_markdown(prose_repeat=18, include_workpacks_fence=True)
        assert len(short_prose_with_big_fence) > 8000
        short_ref = store.object_put(scope, short_prose_with_big_fence)
        short_oracle = {"oracle_id": "o-short", "oracle_content_ref": short_ref}
        ref_dir_short = tmp_path / "refs-short"

        _, inline_text, _, _ = intent._resolve_oracle_document(
            store,
            scope,
            short_oracle,
            max_chars=8000,
            reference_dir=ref_dir_short,
            strip_workpacks=True,
        )
        assert isinstance(inline_text, str) and len(inline_text) <= 8000
        assert "HEAD_ORACLE_SENTINEL_M20" in inline_text
        assert "TAIL_ORACLE_SENTINEL_M20" in inline_text
        assert "```coco-workpacks" not in inline_text
        assert "WORKPACK_DUP_SENTINEL_M20" not in inline_text
        assert not inline_text.rstrip().endswith("...")
        assert _has_balanced_backtick_fences(inline_text)
        assert not ref_dir_short.exists() or not list(ref_dir_short.iterdir()), (
            "Oracle <= 8000 chars after stripping coco-workpacks must stay inline without writing a spillover file"
        )

        # 2) Oracle STILL > 8000 chars after stripping ```coco-workpacks```:
        #    MUST materialize full scrubbed content to 0600 `oracle-<digest12>.md` in `reference_dir` (0700),
        #    and return a structured summary (headings, char count, oracle_document_path, absolute path, NO `...`).
        secret_tok = "sk-live-R75SecretLeakCheck987654321"
        long_oracle_md = _build_large_oracle_markdown(
            prose_repeat=90,
            include_workpacks_fence=True,
            secret_token=secret_tok,
        )
        long_ref = store.object_put(scope, long_oracle_md)
        long_oracle = {
            "oracle_id": "o-long",
            "oracle_content_ref": long_ref,
            "oracle_document_path": "docs/oracle-r75.md",
        }
        ref_dir_long = tmp_path / "refs-long"

        _, summary_text, selected_path, _ = intent._resolve_oracle_document(
            store,
            scope,
            long_oracle,
            max_chars=8000,
            reference_dir=ref_dir_long,
            strip_workpacks=True,
        )
        assert selected_path == "docs/oracle-r75.md"
        assert isinstance(summary_text, str) and len(summary_text) <= 8000
        assert not summary_text.rstrip().endswith("..."), f"Option B summary must not hard-truncate with '...':\n{summary_text}"
        assert _has_balanced_backtick_fences(summary_text), f"Broken code fence in summary:\n{summary_text}"
        for heading in ("Main Contract Overview", "Data & State Invariants", "Wire Protocol Schema", "Error Matrix & Boundaries"):
            assert heading in summary_text, f"Missing heading {heading!r} in Option B summary:\n{summary_text}"
        assert "docs/oracle-r75.md" in summary_text, f"Missing oracle_document_path in Option B summary:\n{summary_text}"
        assert secret_tok not in summary_text

        dir_mode = stat.S_IMODE(os.lstat(ref_dir_long).st_mode)
        assert dir_mode == 0o700, f"Expected 0700 reference_dir permissions, got {oct(dir_mode)}"
        ref_files = list(ref_dir_long.iterdir())
        assert len(ref_files) == 1, ref_files
        ref_file = ref_files[0]
        assert re.fullmatch(r"oracle-[0-9a-f]{12}\.md", ref_file.name), ref_file.name
        assert not ref_file.is_symlink()
        file_mode = stat.S_IMODE(os.lstat(ref_file).st_mode)
        assert file_mode == 0o600, f"Expected 0600 reference file permissions, got {oct(file_mode)}"
        assert str(ref_file.resolve()) in summary_text, (
            f"Expected absolute reference path {str(ref_file.resolve())!r} in summary:\n{summary_text}"
        )

        ref_content = ref_file.read_text(encoding="utf-8")
        assert len(ref_content) > 8000
        assert "HEAD_ORACLE_SENTINEL_M20" in ref_content
        assert "TAIL_ORACLE_SENTINEL_M20" in ref_content
        assert "```coco-workpacks" not in ref_content
        assert "WORKPACK_DUP_SENTINEL_M20" not in ref_content
        assert secret_tok not in ref_content, "Secret must be scrubbed before writing Option B reference file"
        assert _has_balanced_backtick_fences(ref_content)
        _assert_char_count_reported(summary_text, ref_content)

        # 3) Symlink defense: refuse symlinked `reference_dir`, symlinked parent in chain, AND target symlink.
        outside_dir = tmp_path / "outside-dir"
        outside_dir.mkdir()
        symlink_ref_dir = tmp_path / "symlink-ref-dir"
        symlink_ref_dir.symlink_to(outside_dir)
        for bad_ref_dir in (symlink_ref_dir, symlink_ref_dir / "nested-prompts"):
            with pytest.raises(DeliveryError):
                intent._resolve_oracle_document(
                    store,
                    scope,
                    long_oracle,
                    max_chars=8000,
                    reference_dir=bad_ref_dir,
                    strip_workpacks=True,
                )
        assert list(outside_dir.iterdir()) == [], "Must never write into or under a symlinked reference_dir"

        target_link_dir = tmp_path / "target-link-dir"
        target_link_dir.mkdir(mode=0o700)
        outside_sentinel = tmp_path / "outside-sentinel.md"
        outside_sentinel.write_text("DO_NOT_OVERWRITE", encoding="utf-8")
        (target_link_dir / ref_file.name).symlink_to(outside_sentinel)
        with pytest.raises(DeliveryError):
            intent._resolve_oracle_document(
                store,
                scope,
                long_oracle,
                max_chars=8000,
                reference_dir=target_link_dir,
                strip_workpacks=True,
            )
        assert outside_sentinel.read_text(encoding="utf-8") == "DO_NOT_OVERWRITE"

        # 4) `_resolve_oracle_preview(..., max_chars=600)` remains bounded & compatible for `project.brief`.
        preview_ref, short_preview = intent._resolve_oracle_preview(store, scope, long_oracle, max_chars=600)
        assert preview_ref == long_ref
        assert isinstance(short_preview, str) and len(short_preview) <= 603, len(short_preview)

        # 5) End-to-end `_grant_lease` via `wave.acquire` (native_lease) uses Option B for >8000 Oracle.
        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle",
            oracle_id="oracle-r75-long",
            content=long_oracle_md,
            target_task_ids=["dev-core"],
            document_path="docs/oracle-r75.md",
        )
        # Verify `project.brief(include_details=True)` still produces bounded `oracle_preview`.
        brief = p.read("project.brief", include_details=True)
        oracle_details = brief["details"]["oracles"]
        assert oracle_details and len(oracle_details[0]["oracle_preview"]) <= 603

        acq_dev = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["dev-core"],
            caller_harness="codex",
            execution_mode="native_lease",
            lease_ttl_seconds=600,
        )
        assert len(acq_dev["granted"]) == 1, acq_dev
        prompt_path = Path(acq_dev["granted"][0]["launch_prompt_path"])
        assert prompt_path.is_file()
        assert stat.S_IMODE(os.lstat(prompt_path).st_mode) == 0o600
        launch_prompt = prompt_path.read_text(encoding="utf-8")

        prompts_dir = harness.state_dir.resolve() / "projects" / storage_digest(scope) / "prompts"
        oracle_ref_files = sorted(prompts_dir.glob("oracle-*.md"))
        assert len(oracle_ref_files) == 1, f"Expected Option B oracle-<digest12>.md in {prompts_dir}, got {oracle_ref_files}"
        lease_oracle_file = oracle_ref_files[0]
        assert re.fullmatch(r"oracle-[0-9a-f]{12}\.md", lease_oracle_file.name)
        assert not lease_oracle_file.is_symlink()
        assert stat.S_IMODE(os.lstat(lease_oracle_file).st_mode) == 0o600
        assert str(lease_oracle_file.resolve()) in launch_prompt
        assert "Main Contract Overview" in launch_prompt
        assert "Error Matrix & Boundaries" in launch_prompt
        assert "docs/oracle-r75.md" in launch_prompt
        assert _has_balanced_backtick_fences(launch_prompt)
        lease_oracle_body = lease_oracle_file.read_text(encoding="utf-8")
        assert "HEAD_ORACLE_SENTINEL_M20" in lease_oracle_body
        assert "TAIL_ORACLE_SENTINEL_M20" in lease_oracle_body
        assert secret_tok not in lease_oracle_body
    finally:
        harness.controller.close()


def test_r75_cli_harnesses_option_b_and_agy_resume_delta_fallback(tmp_path, monkeypatch):
    # --- Part 1: `_build_prompt(..., artifact_dir=...)` Option B for >8000 deduplicated Oracle ---
    ws_optb = tmp_path / "ws-optb"
    ws_optb.mkdir()
    structured_inputs = {
        "baseline_content": "FULL_BASELINE_SENTINEL_R75: 构建可维护的中文交付面板。",
        "oracle_design_brief": _sample_design_brief(include_tokens=True),
        "oracle_intent_decisions": [
            {"topic": "storage", "decision": "Atomic writes", "source": "user_explicit"}
        ],
    }
    ctx_optb = _sample_context(
        workspace=ws_optb,
        task_id="dev-ui",
        attempt_id="att-optb-1",
        role="develop",
        kind="change",
        owned_paths=["public"],
        extra_inputs=structured_inputs,
    )

    # (a) <= 8000 after deduplicating coco-workpacks -> inlined without spillover file.
    short_dedup_oracle = _build_large_oracle_markdown(prose_repeat=18, include_workpacks_fence=True)
    art_inline = tmp_path / "art-inline"
    prompt_inline = cli_harnesses._build_prompt(ctx_optb, short_dedup_oracle, artifact_dir=art_inline)
    assert "HEAD_ORACLE_SENTINEL_M20" in prompt_inline
    assert "TAIL_ORACLE_SENTINEL_M20" in prompt_inline
    assert "WORKPACK_DUP_SENTINEL_M20" not in prompt_inline
    assert not art_inline.exists() or not list(art_inline.glob("*.md"))

    # (b) > 8000 even after deduplicating coco-workpacks -> 0600 spillover file in artifact_dir + summary.
    long_dedup_oracle = _build_large_oracle_markdown(prose_repeat=90, include_workpacks_fence=True)
    art_spill = tmp_path / "art-spill"
    prompt_spill = cli_harnesses._build_prompt(ctx_optb, long_dedup_oracle, artifact_dir=art_spill)
    assert "Reviewed Oracle:" in prompt_spill
    reviewed_section = prompt_spill.split("Reviewed Oracle:", 1)[1].split("Execution & Hygiene:", 1)[0]
    assert len(reviewed_section) < 8000, f"Expected concise Option B summary in prompt, got {len(reviewed_section)} chars"
    assert _has_balanced_backtick_fences(reviewed_section)
    assert "Main Contract Overview" in reviewed_section
    assert "Error Matrix & Boundaries" in reviewed_section
    md_files = sorted(art_spill.glob("*.md"))
    assert len(md_files) == 1, md_files
    md_ref = md_files[0]
    assert not md_ref.is_symlink()
    assert stat.S_IMODE(os.lstat(md_ref).st_mode) == 0o600
    assert str(md_ref.resolve()) in reviewed_section
    md_body = md_ref.read_text(encoding="utf-8")
    assert "HEAD_ORACLE_SENTINEL_M20" in md_body and "TAIL_ORACLE_SENTINEL_M20" in md_body
    assert "WORKPACK_DUP_SENTINEL_M20" not in md_body

    # (c) Symlinked artifact_dir must NOT write through symlink.
    ext_dir = tmp_path / "ext-art-dir"
    ext_dir.mkdir()
    sym_art_dir = tmp_path / "sym-art-dir"
    sym_art_dir.symlink_to(ext_dir)
    try:
        cli_harnesses._build_prompt(ctx_optb, long_dedup_oracle, artifact_dir=sym_art_dir)
    except Exception:
        pass
    assert list(ext_dir.iterdir()) == [], "_build_prompt must never materialize Option B files through a symlinked artifact_dir"

    # --- Part 2: `_build_resume_delta_prompt(context, artifact_dir=...)` ---
    retry_visual = {
        "verification_id": "ver-r75-1",
        "audit_passed": False,
        "screenshots": [{"viewport": "1440x900", "path": "/tmp/coco-shots/board-1440x900.png"}],
        "findings": ["Tighten filter toolbar spacing and fix Chinese empty-state wording"],
        "audit_issues": ["H1_CLIPPED_LABEL"],
    }
    ctx_delta = _sample_context(
        workspace=ws_optb,
        task_id="dev-ui",
        attempt_id="att-delta-1",
        role="develop",
        kind="change",
        owned_paths=["public/index.html", "public/app.mjs"],
        extra_inputs=structured_inputs,
        retry_context={
            "retry_reason": "Polish filter spacing and localize empty-state label",
            "prior_attempt_id": "att-prev-1",
            "resume_conversation_id": "conv-r75-delta-1",
            "ui_probe_feedback": retry_visual,
        },
    )
    delta_art = tmp_path / "art-delta-small"
    delta_prompt = cli_harnesses._build_resume_delta_prompt(ctx_delta, artifact_dir=delta_art)
    full_prompt = cli_harnesses._build_prompt(ctx_delta, short_dedup_oracle)
    assert len(delta_prompt) < len(full_prompt), (len(delta_prompt), len(full_prompt))
    assert "Confirmed Baseline Requirements" not in delta_prompt
    assert "FULL_BASELINE_SENTINEL_R75" not in delta_prompt
    assert "Design Reference Catalogue" not in delta_prompt
    assert "dev-ui" in delta_prompt
    assert "public/index.html" in delta_prompt and "public/app.mjs" in delta_prompt
    assert "Polish filter spacing and localize empty-state label" in delta_prompt
    assert "/tmp/coco-shots/board-1440x900.png" in delta_prompt
    assert "Tighten filter toolbar spacing" in delta_prompt
    assert "H1_CLIPPED_LABEL" in delta_prompt
    assert "coco-ui-mock-preview" in delta_prompt, (
        f"Expected mock-preview restraint guidance in delta prompt:\n{delta_prompt}"
    )

    # Large retry_context (> 2000 chars JSON) -> Option B 0600 JSON reference file in artifact_dir.
    retry_secret = "ghp_R75RetryContextSecretToken1234567890"
    ctx_delta_large = _sample_context(
        workspace=ws_optb,
        task_id="dev-ui",
        attempt_id="att-delta-large",
        role="develop",
        kind="change",
        owned_paths=["public"],
        extra_inputs=structured_inputs,
        retry_context={
            "retry_reason": "Fix verification failure with verbose diagnostic trace",
            "prior_attempt_id": "att-prev-2",
            "resume_conversation_id": "conv-r75-delta-2",
            "ui_probe_feedback": retry_visual,
            "failed_verification": {
                "verification_id": "ver-large-1",
                "stdout_excerpt": ("VERBOSE_TRACE_SEGMENT " * 140) + f" token={retry_secret} TAIL_RETRY_TRACE_M20",
            },
        },
    )
    assert len(json.dumps(ctx_delta_large["retry_context"])) > 2000
    delta_large_art = tmp_path / "art-delta-large"
    delta_large_prompt = cli_harnesses._build_resume_delta_prompt(ctx_delta_large, artifact_dir=delta_large_art)
    json_refs = sorted(delta_large_art.glob("*.json"))
    assert len(json_refs) == 1, f"Expected 1 Option B retry_context JSON file in {delta_large_art}, got {json_refs}"
    json_ref = json_refs[0]
    assert not json_ref.is_symlink()
    assert stat.S_IMODE(os.lstat(json_ref).st_mode) == 0o600
    assert str(json_ref.resolve()) in delta_large_prompt
    assert "TAIL_RETRY_TRACE_M20" not in delta_large_prompt, (
        "Large retry_context JSON (>2000 chars) should be spilled to reference file instead of dumped inline"
    )
    spilled_raw = json_ref.read_text(encoding="utf-8")
    assert retry_secret not in spilled_raw, "Secret in spilled retry_context JSON must be scrubbed"
    spilled_obj = json.loads(spilled_raw)
    assert isinstance(spilled_obj, dict) and "TAIL_RETRY_TRACE_M20" in json.dumps(spilled_obj)

    # --- Part 3: `_run_agy_exec` uses delta prompt for `--resume`, switches to FULL prompt on fallback ---
    monkeypatch.setattr(cli_harnesses, "_fetch_oracle", lambda _ctx: "# Frozen Oracle\nORACLE_BODY_SENTINEL_R75\n")
    monkeypatch.setattr(
        cli_harnesses,
        "_put_object",
        lambda _ctx, content: hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )

    # (a) Direct `--resume` succeeds -> receives concise delta prompt (no Confirmed Baseline Requirements).
    ws_direct = tmp_path / "ws-r75-direct"
    _init_git_worktree(ws_direct, {"public/app.mjs": "export const v = 1;\n"})
    direct_log = tmp_path / "r75-direct.jsonl"
    mock_direct = _make_executable(
        tmp_path / "bin-r75-direct" / "agy",
        f"""
import json, sys
from pathlib import Path
with Path({str(direct_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:]}}) + '\\n')
Path('public/app.mjs').write_text('export const v = 2;\\n', encoding='utf-8')
print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'conv-r75-ok', 'status': 'SUCCESS', 'response': 'Delta OK'}}}}))
""",
    )
    ctx_direct = _sample_context(
        workspace=ws_direct,
        task_id="dev-ui",
        attempt_id="att-r75-direct",
        role="develop",
        kind="change",
        owned_paths=["public"],
        extra_inputs=structured_inputs,
        retry_context={
            "retry_reason": "Narrow spacing tweak",
            "prior_attempt_id": "att-prev-d",
            "resume_conversation_id": "conv-r75-ok",
            "ui_probe_feedback": retry_visual,
        },
    )
    rc_d, res_d, out_d = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_direct,
        context=ctx_direct,
        requested_model="gemini-4-hydrogen",
        requested_effort="medium",
        case_dir=tmp_path / "case-r75-direct",
    )
    assert rc_d == 0 and res_d.is_file() and not out_d.exists(), (
        out_d.read_text(encoding="utf-8") if out_d.exists() else rc_d
    )
    direct_calls = _read_jsonl(direct_log)
    assert len(direct_calls) == 1
    d_argv = direct_calls[0]["argv"]
    d_p_idx = d_argv.index("-p")
    assert "--resume" in d_argv[:d_p_idx] and d_argv[d_argv.index("--resume") + 1] == "conv-r75-ok"
    d_prompt = d_argv[d_p_idx + 1]
    assert "Confirmed Baseline Requirements" not in d_prompt
    assert "FULL_BASELINE_SENTINEL_R75" not in d_prompt
    assert "Narrow spacing tweak" in d_prompt

    # (b) `--resume` fails (non-zero exit) -> fresh fallback without `--resume` MUST receive FULL `_build_prompt`!
    ws_fb1 = tmp_path / "ws-r75-fb1"
    _init_git_worktree(ws_fb1, {"public/app.mjs": "export const v = 1;\n"})
    fb1_log = tmp_path / "r75-fb1.jsonl"
    mock_fb1 = _make_executable(
        tmp_path / "bin-r75-fb1" / "agy",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
with Path({str(fb1_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv}}) + '\\n')
if '--resume' in argv:
    sys.stderr.write('session expired\\n')
    raise SystemExit(1)
Path('public/app.mjs').write_text('export const v = 3;\\n', encoding='utf-8')
print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'conv-r75-fresh1', 'status': 'SUCCESS', 'response': 'Fresh OK'}}}}))
""",
    )
    ctx_fb1 = _sample_context(
        workspace=ws_fb1,
        task_id="dev-ui",
        attempt_id="att-r75-fb1",
        role="develop",
        kind="change",
        owned_paths=["public"],
        extra_inputs=structured_inputs,
        retry_context={
            "retry_reason": "Retry expired session",
            "prior_attempt_id": "att-prev-fb1",
            "resume_conversation_id": "conv-r75-expired1",
            "ui_probe_feedback": retry_visual,
        },
    )
    rc_fb1, res_fb1, out_fb1 = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_fb1,
        context=ctx_fb1,
        requested_model="gemini-4-hydrogen",
        requested_effort="medium",
        case_dir=tmp_path / "case-r75-fb1",
    )
    assert rc_fb1 == 0 and res_fb1.is_file() and not out_fb1.exists()
    fb1_calls = _read_jsonl(fb1_log)
    assert len(fb1_calls) == 2, fb1_calls
    c1_argv, c2_argv = fb1_calls[0]["argv"], fb1_calls[1]["argv"]
    assert "--resume" in c1_argv[: c1_argv.index("-p")]
    assert "--resume" not in c2_argv[: c2_argv.index("-p")]
    c1_prompt = c1_argv[c1_argv.index("-p") + 1]
    c2_prompt = c2_argv[c2_argv.index("-p") + 1]
    assert "Confirmed Baseline Requirements" not in c1_prompt
    assert "Confirmed Baseline Requirements:" in c2_prompt
    assert "FULL_BASELINE_SENTINEL_R75" in c2_prompt
    assert "ORACLE_BODY_SENTINEL_R75" in c2_prompt

    # (c) `--resume` exits 0 with invalid JSON -> fresh fallback MUST ALSO switch back to FULL prompt!
    ws_fb2 = tmp_path / "ws-r75-fb2"
    _init_git_worktree(ws_fb2, {"public/app.mjs": "export const v = 1;\n"})
    fb2_log = tmp_path / "r75-fb2.jsonl"
    mock_fb2 = _make_executable(
        tmp_path / "bin-r75-fb2" / "agy",
        f"""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
with Path({str(fb2_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv}}) + '\\n')
if '--resume' in argv:
    print('corrupted non-json stream')
    raise SystemExit(0)
Path('public/app.mjs').write_text('export const v = 4;\\n', encoding='utf-8')
print(json.dumps({{'event': 'result', 'result': {{'conversation_id': 'conv-r75-fresh2', 'status': 'SUCCESS', 'response': 'Recovered OK'}}}}))
""",
    )
    ctx_fb2 = _sample_context(
        workspace=ws_fb2,
        task_id="dev-ui",
        attempt_id="att-r75-fb2",
        role="develop",
        kind="change",
        owned_paths=["public"],
        extra_inputs=structured_inputs,
        retry_context={
            "retry_reason": "Retry corrupted resume stream",
            "prior_attempt_id": "att-prev-fb2",
            "resume_conversation_id": "conv-r75-badjson2",
            "ui_probe_feedback": retry_visual,
        },
    )
    rc_fb2, res_fb2, out_fb2 = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_fb2,
        context=ctx_fb2,
        requested_model="gemini-4-hydrogen",
        requested_effort="medium",
        case_dir=tmp_path / "case-r75-fb2",
    )
    assert rc_fb2 == 0 and res_fb2.is_file() and not out_fb2.exists()
    fb2_calls = _read_jsonl(fb2_log)
    assert len(fb2_calls) == 2, fb2_calls
    b1_prompt = fb2_calls[0]["argv"][fb2_calls[0]["argv"].index("-p") + 1]
    b2_prompt = fb2_calls[1]["argv"][fb2_calls[1]["argv"].index("-p") + 1]
    assert "Confirmed Baseline Requirements" not in b1_prompt
    assert "Confirmed Baseline Requirements:" in b2_prompt
    assert "FULL_BASELINE_SENTINEL_R75" in b2_prompt


def test_r75_task_retry_explicit_effort_contract_oracle_binding_and_mutual_exclusion(tmp_path):
    # 1) Command contract exposes `effort` optional string field on `task.retry`.
    retry_contract = inspect_command_contract("task.retry")
    assert "effort" in retry_contract["optional_fields"], retry_contract
    effort_meta = retry_contract["fields"]["effort"]
    assert effort_meta["type"] == "string", effort_meta
    if "enum" in effort_meta:
        assert set(effort_meta["enum"]) >= {"low", "medium", "high", "xhigh", "ultra", "max"}, effort_meta

    ctrl_dir = tmp_path / "ctrl-r75-effort"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [
                {"model": "gpt-6.2-sol", "effort": "xhigh", "harness": "codex_exec"},
                {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"},
            ],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r75-effort",
            scope="m20-r75-effort",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"])
                | {
                    "role": "develop",
                    "kind": "change",
                    "deliver_to": "local",
                    "resource_policy": {"constraints": {"effort": "xhigh"}},
                },
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 3, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        p.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m20-r75", "harness": "codex_exec"},
        )

        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle",
            oracle_id="oracle-r75-effort",
            content="# Frozen R75 Effort Oracle\nVerify explicit effort retry keeps Oracle bound.",
            target_task_ids=["t-test", "dev-core"],
        )
        reviewed_digest_before = intent.oracle_input_digest(p.get("dev-core"))

        # Dispatch `dev-core` at initial `xhigh`, then confirm failure so it enters `BLOCKED`.
        runner_caller = Caller("controller-runner", "operator")
        disp1 = p.write(
            "task.dispatch",
            task_id="dev-core",
            expected_revision=p.get("dev-core")["task_revision"],
            config_groups=["g"],
            max_attempts_per_candidate=4,
            max_total_attempts=6,
            workspace_prepare={"branch": "coco/dev-core", "base_commit": p.base},
            invocation={"mode": "cli", "adapter": "codex_exec", "harness_family": "codex"},
        )
        att1 = disp1["attempt"]
        assert att1["requested_effort"] == "xhigh", att1
        p.write(
            "subagent.confirm_exit",
            caller=runner_caller,
            attempt_id=att1["attempt_id"],
            expected_revision=att1["revision"],
            evidence_ref=p.object("attempt failed for effort override test"),
            exit_code=1,
            failure_class="EXECUTION_FAILED",
        )
        blocked = p.get("dev-core")
        assert blocked["state"] == "BLOCKED"

        # 2) Reject invalid effort values with INPUT_INVALID + field_path.
        for bad_effort in ("turbo", "", "   ", 123, True):
            with pytest.raises(DeliveryError) as bad_eff_err:
                p.write(
                    "task.retry",
                    task_id="dev-core",
                    expected_revision=blocked["revision"],
                    reason="Bad effort test",
                    effort=bad_effort,
                )
            assert bad_eff_err.value.code == "INPUT_INVALID", (bad_effort, bad_eff_err.value.as_dict())
            fp = bad_eff_err.value.details.get("field_path") or ""
            assert "effort" in fp, (bad_effort, bad_eff_err.value.details)

        # 3) Reject combining `effort` and `escalate_effort=True` with INPUT_INVALID + field_path.
        with pytest.raises(DeliveryError) as combo_err:
            p.write(
                "task.retry",
                task_id="dev-core",
                expected_revision=blocked["revision"],
                reason="Mutually exclusive flags",
                effort="medium",
                escalate_effort=True,
            )
        assert combo_err.value.code == "INPUT_INVALID", combo_err.value.as_dict()
        fp_combo = combo_err.value.details.get("field_path") or ""
        assert fp_combo.startswith("/"), combo_err.value.details

        # 4) Valid explicit `effort="medium"`: updates constraints, preserves `effort_oracle_binding` & Oracle,
        #    and records `retry_effort_from` / `retry_effort_to` in `task.retried` event.
        retried = p.write(
            "task.retry",
            task_id="dev-core",
            expected_revision=blocked["revision"],
            reason="Downgrade to medium effort for focused polish",
            effort="medium",
        )
        assert retried["state"] == "READY", retried
        assert retried["resource_policy"]["constraints"]["effort"] == "medium", retried["resource_policy"]
        assert retried.get("oracle_ref") == "oracle-r75-effort", retried
        binding = retried.get("effort_oracle_binding")
        assert isinstance(binding, dict), retried
        assert binding.get("reviewed") == reviewed_digest_before, binding
        assert binding.get("current") == changes.oracle_input_digest(retried), binding
        assert intent.oracle_input_digest(retried) == reviewed_digest_before

        events = p.read("events.read", cursor=0, limit=500)
        retried_events = [
            ev for ev in events if ev.get("kind") == "task.retried" and (ev.get("data") or {}).get("task_id") == "dev-core"
        ]
        assert retried_events, events
        latest_ev = retried_events[-1]["data"]
        assert latest_ev.get("retry_effort_from") == "xhigh", latest_ev
        assert latest_ev.get("retry_effort_to") == "medium", latest_ev

        # 5) Re-dispatch and verify frozen Oracle remains valid for BOTH dispatch AND `verification.local`!
        acq2 = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["t-test", "dev-core"],
            caller_harness="codex",
            execution_mode="native_lease",
            lease_ttl_seconds=600,
        )
        granted_by_id = {g["task_id"]: g for g in acq2["granted"]}
        assert granted_by_id["dev-core"]["requested_effort"] == "medium", granted_by_id["dev-core"]
        ctx_dev = p.read("task.context", task_id="dev-core")
        assert (ctx_dev.get("inputs") or {}).get("oracle_id") == "oracle-r75-effort", ctx_dev

        # Write real Node ESM outputs and run real `verification.local` to prove zero ORACLE_INPUT_DRIFT.
        test_wt = Path(granted_by_id["t-test"]["worktree"])
        dev_wt = Path(granted_by_id["dev-core"]["worktree"])
        (test_wt / "tests").mkdir(parents=True, exist_ok=True)
        (test_wt / "tests" / "core.test.mjs").write_text(NODE_CORE_ONLY_TEST, encoding="utf-8")
        (dev_wt / "src" / "core" / "calc.mjs").write_text(NODE_CORE_GOOD, encoding="utf-8")
        p.write(
            "lease.release",
            releases=[
                {"attempt_id": granted_by_id["t-test"]["attempt_id"], "outcome": "SUCCEEDED"},
                {"attempt_id": granted_by_id["dev-core"]["attempt_id"], "outcome": "SUCCEEDED"},
            ],
        )
        ver = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_id="dev-core",
            wall_seconds=30,
        )
        assert ver["status"] == "PASSED", ver
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R76: Pure Design Philosophy, `view_archetypes` & A4 Repeated Grouping
# =============================================================================


def test_r76_pure_design_philosophy_catalogue_and_prompt_cleanup(tmp_path):
    # --- Part 1: `controller/design_references.py` backward-compat invariants + pure philosophy ---
    assert design_references.DESIGN_CATALOGUE_VERSION == 1
    assert set(design_references.LAYOUT_ARCHETYPES) == EXPECTED_ARCHETYPES
    assert len(design_references.LAYOUT_ARCHETYPES) == 8
    assert design_references.DESIGN_PHILOSOPHY_PROFILES == (
        "auto",
        "tactile_glass",
        "editorial_craft",
        "neutral_utility",
        "none",
    )
    assert design_references.DESIGN_PHILOSOPHY_GUIDANCE["none"] == ""
    assert "navigation_return_continuity" in design_references.HCI_DESIGN_PHILOSOPHIES, (
        "HCI_DESIGN_PHILOSOPHIES must define `navigation_return_continuity` (Return-to-Origin)"
    )

    for profile in design_references.DESIGN_PHILOSOPHY_PROFILES:
        summary = design_references.render_design_catalogue_summary(design_profile=profile)
        assert 200 <= len(summary) <= 12000, (profile, len(summary))
        _assert_zero_demo_overfitting(summary, f"design_catalogue({profile})")
        _assert_complete_spatial_and_hci_philosophy(summary, f"design_catalogue({profile})")

        matched_systems = [name for name in EXPECTED_MATURE_DESIGN_SYSTEMS if name in summary]
        assert len(matched_systems) >= 8, (profile, matched_systems)

        # Creative, requirement-grounded derivation rather than mechanical template copying.
        assert re.search(
            r"(?i)(creative|deriv|ground(?:ed)?|tailor|adapt).{0,80}(requirement|domain|workflow|scenario|template|blindly|mechanical|copy)",
            summary,
        ) or re.search(
            r"(?i)(not|rather than|never).{0,40}(copy|mechanical|fixed template|rigid template)",
            summary,
        ), f"Catalogue should guide creative requirement-grounded design rather than fixed templates:\n{summary}"

    # --- Part 2: `adapters/cli_harnesses.py` prompts omit hardcoded UI micro-recipes & keep pure philosophy ---
    oracle_ctx = _sample_context(
        workspace=tmp_path,
        task_id="t-oracle",
        attempt_id="att-r76-oracle",
        role="test",
        kind="analysis",
        owned_paths=[],
        delivery_mode="quality",
    )
    oracle_prompt = cli_harnesses._build_prompt(oracle_ctx, None)
    for forbidden_recipe in FORBIDDEN_HARDCODED_UI_RECIPES:
        assert forbidden_recipe not in oracle_prompt, (
            f"Hardcoded micro-recipe {forbidden_recipe!r} must be removed from t-oracle prompt"
        )
    _assert_complete_spatial_and_hci_philosophy(oracle_prompt, "t-oracle quality prompt")
    assert "ui_locale" in oracle_prompt
    assert "docs/.agent/conventions/frontend.md" in oracle_prompt
    _assert_zero_demo_overfitting(oracle_prompt, "t-oracle quality prompt")

    for label, brief_archetype in (
        ("workbench", "workbench"),
        ("data_table", "data_table"),
        ("dashboard_grid", "dashboard_grid"),
        ("master_detail", "master_detail"),
        ("no_brief", None),
    ):
        extra: dict = {}
        if brief_archetype is not None:
            brief = _sample_design_brief(include_tokens=True)
            brief["layout_archetype"] = brief_archetype
            brief["ui_locale"] = "zh-CN"
            extra["oracle_design_brief"] = brief
        dev_ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-ui",
            attempt_id=f"att-r76-dev-{label}",
            role="develop",
            kind="change",
            owned_paths=["public/index.html", "public/app.mjs"],
            delivery_mode="quality",
            extra_inputs=extra,
        )
        dev_prompt = cli_harnesses._build_prompt(dev_ctx, "# Frozen Oracle\nUI behavioral contract.")
        for forbidden_recipe in FORBIDDEN_HARDCODED_UI_RECIPES:
            assert forbidden_recipe not in dev_prompt, (
                f"Hardcoded micro-recipe {forbidden_recipe!r} must be removed from UI develop ({label}) prompt"
            )
        _assert_complete_spatial_and_hci_philosophy(dev_prompt, f"UI develop ({label}) quality prompt")
        assert re.search(r"ui_locale|UI Locale", dev_prompt), (label, dev_prompt)
        assert "docs/.agent/conventions/frontend.md" in dev_prompt, (label, dev_prompt)
        _assert_zero_demo_overfitting(dev_prompt, f"UI develop ({label}) quality prompt")


def test_r76_design_brief_view_archetypes_validation_and_rendering(tmp_path):
    base_brief = _sample_design_brief(include_tokens=True)

    # 1) Omitting `view_archetypes` remains valid.
    assert "view_archetypes" not in architect.validate_design_brief(base_brief)

    # 2) Valid `view_archetypes` (1 entry, multi-view, and 12-entry upper bound).
    single_va = architect.validate_design_brief({**base_brief, "view_archetypes": {"board": "dashboard_grid"}})
    assert single_va["view_archetypes"] == {"board": "dashboard_grid"}

    multi_va = {
        "overview": "dashboard_grid",
        "list": "data_table",
        "detail": "master_detail",
        "settings": "settings_form",
    }
    validated_multi = architect.validate_design_brief({**base_brief, "view_archetypes": multi_va})
    assert validated_multi["view_archetypes"] == multi_va

    wp = _sample_workpacks_payload()
    wp["design_brief"] = {**base_brief, "view_archetypes": multi_va}
    validated_wp = architect.extract_and_validate_workpacks(wp)
    assert validated_wp["design_brief"]["view_archetypes"] == multi_va

    twelve_views = {f"view_{i}": design_references.LAYOUT_ARCHETYPES[i % 8] for i in range(12)}
    assert architect.validate_design_brief({**base_brief, "view_archetypes": twelve_views})["view_archetypes"] == twelve_views

    # 3) Invalid `view_archetypes` rejected with `INPUT_INVALID` + `field_path`.
    thirteen_views = {f"view_{i}": design_references.LAYOUT_ARCHETYPES[i % 8] for i in range(13)}
    invalid_values = [
        {},
        ["data_table"],
        "data_table",
        123,
        None,
        {"": "data_table"},
        {"   ": "data_table"},
        {"board": "unknown_archetype"},
        {"board": ""},
        {"board": 42},
        thirteen_views,
    ]
    for bad_va in invalid_values:
        with pytest.raises(DeliveryError) as va_err:
            architect.validate_design_brief({**base_brief, "view_archetypes": bad_va})
        assert va_err.value.code == "INPUT_INVALID", (bad_va, va_err.value.as_dict())
        fp = va_err.value.details.get("field_path") or ""
        assert fp.startswith("/design_brief/view_archetypes"), (bad_va, va_err.value.details)

    # 4) `_render_design_brief` and `_build_prompt` render `view_archetypes`.
    rendered = cli_harnesses._render_design_brief({**base_brief, "view_archetypes": multi_va})
    for view_name, arch in multi_va.items():
        assert view_name in rendered and arch in rendered, (view_name, arch, rendered)

    ui_ctx = _sample_context(
        workspace=tmp_path,
        task_id="dev-ui",
        attempt_id="att-r76-va",
        role="develop",
        kind="change",
        owned_paths=["public"],
        extra_inputs={"oracle_design_brief": {**base_brief, "view_archetypes": multi_va}},
    )
    prompt = cli_harnesses._build_prompt(ui_ctx, "# Oracle\nMulti-view UI.")
    assert "overview" in prompt and "dashboard_grid" in prompt
    assert "detail" in prompt and "master_detail" in prompt


def test_r76_ui_probe_a4_focal_count_repeated_item_action_grouping(tmp_path):
    # Static hygiene check on `_COLLECT_METRICS_JS`.
    assert "\\" not in ui_probe._COLLECT_METRICS_JS
    if node_bin := shutil.which("node"):
        js_file = tmp_path / "collect_metrics_m20.js"
        js_file.write_text(ui_probe._COLLECT_METRICS_JS, encoding="utf-8")
        chk = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, timeout=15, check=False)
        assert chk.returncode == 0, chk.stderr

    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit verification")

    # 1) Board with 6 `<article>` cards each having 1 saturated filled primary action button:
    #    MUST NOT emit `A4_FOCAL_COUNT`, and telemetry MUST expose repeated grouping counts.
    board_html = tmp_path / "board-6-cards.html"
    board_html.write_text(REPEATED_ARTICLE_CARDS_BOARD_HTML, encoding="utf-8")
    rc_b, res_b = ui_probe.run_probe(
        ["--html", str(board_html), "--viewport", "1440x900", "--audit", "--strict-ergonomics"]
    )
    assert rc_b == 0 and res_b["ok"] is True, res_b
    b_audit = res_b.get("audit") or {}
    b_erg = b_audit.get("ergonomics") or {}
    b_sig_ids = {s.get("id") for s in (b_erg.get("signals") or []) if isinstance(s, dict)}
    b_warns = list(b_audit.get("ergonomics_warnings") or [])
    assert "A4_FOCAL_COUNT" not in b_sig_ids, (b_erg, b_warns)
    assert not any("A4_FOCAL_COUNT" in w for w in b_warns), b_warns

    b_tel = b_erg.get("visual_telemetry") or {}
    assert isinstance(b_tel.get("repeated_item_action_count"), int) and b_tel["repeated_item_action_count"] >= 6, b_tel
    assert isinstance(b_tel.get("raw_focal_count"), int) and b_tel["raw_focal_count"] >= 6, b_tel
    assert isinstance(b_tel.get("effective_focal_count"), int) and 1 <= b_tel["effective_focal_count"] <= 3, b_tel

    # 2) Table with 6 `<tr>` rows each having 1 saturated filled primary action button:
    #    MUST NOT emit `A4_FOCAL_COUNT`, and telemetry exposes grouped counts.
    table_html = tmp_path / "table-6-rows.html"
    table_html.write_text(REPEATED_TABLE_ROWS_HTML, encoding="utf-8")
    rc_t, res_t = ui_probe.run_probe(
        ["--html", str(table_html), "--viewport", "1440x900", "--audit", "--strict-ergonomics"]
    )
    assert rc_t == 0 and res_t["ok"] is True, res_t
    t_audit = res_t.get("audit") or {}
    t_erg = t_audit.get("ergonomics") or {}
    t_sig_ids = {s.get("id") for s in (t_erg.get("signals") or []) if isinstance(s, dict)}
    t_warns = list(t_audit.get("ergonomics_warnings") or [])
    assert "A4_FOCAL_COUNT" not in t_sig_ids, (t_erg, t_warns)
    assert not any("A4_FOCAL_COUNT" in w for w in t_warns), t_warns

    t_tel = t_erg.get("visual_telemetry") or {}
    assert isinstance(t_tel.get("repeated_item_action_count"), int) and t_tel["repeated_item_action_count"] >= 6, t_tel
    assert isinstance(t_tel.get("raw_focal_count"), int) and t_tel["raw_focal_count"] >= 6, t_tel
    assert isinstance(t_tel.get("effective_focal_count"), int) and 1 <= t_tel["effective_focal_count"] <= 3, t_tel

    # 3) Positive regression: 4 competing top-level saturated filled buttons OUTSIDE repeated sibling item
    #    containers STILL emit `A4_FOCAL_COUNT`.
    competing_html = tmp_path / "competing-global-ctas.html"
    competing_html.write_text(COMPETING_TOP_LEVEL_FOCAL_HTML, encoding="utf-8")
    rc_c, res_c = ui_probe.run_probe(
        ["--html", str(competing_html), "--viewport", "1440x900", "--audit", "--strict-ergonomics"]
    )
    assert rc_c == 0 and res_c["ok"] is True, res_c
    c_audit = res_c.get("audit") or {}
    c_erg = c_audit.get("ergonomics") or {}
    c_sig_ids = {s.get("id") for s in (c_erg.get("signals") or []) if isinstance(s, dict)}
    assert "A4_FOCAL_COUNT" in c_sig_ids, (c_erg, c_audit.get("ergonomics_warnings"))
    c_tel = c_erg.get("visual_telemetry") or {}
    assert c_tel.get("repeated_item_action_count") == 0, c_tel
    assert isinstance(c_tel.get("raw_focal_count"), int) and c_tel["raw_focal_count"] >= 4, c_tel
    assert isinstance(c_tel.get("effective_focal_count"), int) and c_tel["effective_focal_count"] >= 4, c_tel

    # 4) Positive regression: desktop actionable form with 0 filled primary buttons STILL emits `A4_FOCAL_COUNT`.
    zero_html = tmp_path / "desktop-zero-focal-form.html"
    zero_html.write_text(DESKTOP_FORM_ZERO_FOCAL_HTML, encoding="utf-8")
    rc_z, res_z = ui_probe.run_probe(
        ["--html", str(zero_html), "--viewport", "1440x900", "--audit", "--strict-ergonomics"]
    )
    assert rc_z == 0 and res_z["ok"] is True, res_z
    z_erg = (res_z.get("audit") or {}).get("ergonomics") or {}
    z_sig_ids = {s.get("id") for s in (z_erg.get("signals") or []) if isinstance(s, dict)}
    assert "A4_FOCAL_COUNT" in z_sig_ids, z_erg


# =============================================================================
# COCO-BETA-R77: `response_shape`, Tolerant `wave.start`, `coco-architect`, Docs
# =============================================================================


def test_r77_command_contract_response_shape_metadata(tmp_path):
    top_object_expected = {
        "project.status": {"project", "tasks", "attempts"},
        "wave.status": {"wave_job_id", "status"},
        "task.get": {"task_id", "state"},
        "subagent.status": {"attempt_id", "state"},
        "verification.screenshots": {"verification_id", "screenshots"},
        "verification.materialize_local": {"verification_id", "output_dir"},
        "project.brief": {"project_summary", "next_actions"},
        "home.paths.get": {"current_home", "allowed_paths"},
    }
    top_array_expected = {
        "events.read": {"seq", "kind", "data"},
    }
    envelope_write_expected = (
        "wave.start",
        "wave.acquire",
        "lease.release",
        "task.retry",
        "baseline.confirm",
        "oracle.apply_decomposition",
        "candidate.freeze_local",
    )

    for cmd, required_keys in top_object_expected.items():
        contract = inspect_command_contract(cmd)
        shape = contract.get("response_shape")
        assert isinstance(shape, dict), (cmd, contract)
        assert shape.get("envelope") == "top_level_object", (cmd, shape)
        keys = shape.get("top_level_keys")
        assert isinstance(keys, list) and keys and all(isinstance(k, str) and k for k in keys), (cmd, shape)
        assert required_keys <= set(keys), (cmd, required_keys, shape)

    for cmd, required_item_keys in top_array_expected.items():
        contract = inspect_command_contract(cmd)
        shape = contract.get("response_shape")
        assert isinstance(shape, dict), (cmd, contract)
        assert shape.get("envelope") == "top_level_array", (cmd, shape)
        assert isinstance(shape.get("top_level_keys"), list), (cmd, shape)
        item_keys = shape.get("item_keys")
        assert isinstance(item_keys, list) and required_item_keys <= set(item_keys), (cmd, shape)

    for cmd in envelope_write_expected:
        contract = inspect_command_contract(cmd)
        shape = contract.get("response_shape")
        assert isinstance(shape, dict), (cmd, contract)
        assert shape.get("envelope") == "envelope_result", (cmd, shape)
        top_keys = shape.get("top_level_keys")
        assert isinstance(top_keys, list) and {"accepted", "result", "events_cursor"} <= set(top_keys), (cmd, shape)
        if "result_keys" in shape:
            assert isinstance(shape["result_keys"], list) and shape["result_keys"], (cmd, shape)

    # Every registered command must expose a well-formed `response_shape` envelope.
    for cmd in COMMAND_CONTRACTS:
        shape = inspect_command_contract(cmd).get("response_shape")
        assert isinstance(shape, dict), (cmd, shape)
        assert shape.get("envelope") in {"envelope_result", "top_level_object", "top_level_array"}, (cmd, shape)
        assert isinstance(shape.get("top_level_keys"), list), (cmd, shape)

    # Also verify `command.contract` via Controller.execute surfaces `response_shape` and `wave.start.attach_running`.
    ctrl_dir = tmp_path / "ctrl-r77-contract"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        ws_contract = harness.query("command.contract", "authority", caller=harness.operator, command="wave.start")
        assert ws_contract["response_shape"]["envelope"] == "envelope_result", ws_contract
        assert "attach_running" in ws_contract["optional_fields"], ws_contract
        assert ws_contract["fields"]["attach_running"]["type"] == "boolean", ws_contract["fields"]
    finally:
        harness.controller.close()


def test_r77_wave_start_tolerant_task_ids_attach_running_and_fail_closed_boundaries(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r77-wave"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [
                {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
                {"model": "gemini-4-hydrogen-xhigh", "effort": "xhigh", "harness": "agy_exec"},
            ],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r77-wave",
            scope="m20-r77-wave",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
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
                task("dev-blocked", owned_paths=["src/blocked"], dependencies=["dev-core"])
                | {
                    "role": "develop",
                    "kind": "change",
                    "deliver_to": "local",
                    "resource_policy": {"constraints": {"harness": "codex_exec"}},
                },
                task("dev-native", owned_paths=["src/server"])
                | {
                    "role": "develop",
                    "kind": "change",
                    "deliver_to": "local",
                    "resource_policy": {"constraints": {"harness": "codex_exec"}},
                },
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 6, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        for h_name in ("codex_exec", "agy_exec"):
            p.write(
                "resources.observe",
                scope_id="authority",
                observation={"signal": "HOST_EXPOSED", "source": "m20-r77", "harness": h_name},
            )

        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle",
            oracle_id="oracle-r77",
            content="# Frozen R77 Oracle\nVerify tolerant wave.start task_ids.",
            target_task_ids=["t-test", "dev-core", "dev-ui", "dev-blocked", "dev-native"],
        )
        assert p.get("t-oracle")["state"] == "DONE"
        assert p.get("dev-core")["state"] == "READY"
        assert p.get("dev-blocked")["state"] == "PLANNED"

        # Start an in-flight `cli_sandbox` attempt on `dev-ui` (`agy_exec` while caller is `codex`).
        acq_ui = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["dev-ui"],
            caller_harness="codex",
            execution_mode="auto",
            lease_ttl_seconds=600,
        )
        assert len(acq_ui["granted"]) == 1 and acq_ui["granted"][0]["execution_mode"] == "cli_sandbox", acq_ui
        ui_attempt_id = acq_ui["granted"][0]["attempt_id"]

        # Start an active `native_lease` attempt on `dev-native` (NOT cli_sandbox, NOT finished).
        acq_nat = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["dev-native"],
            caller_harness="codex",
            execution_mode="native_lease",
            lease_ttl_seconds=600,
        )
        assert len(acq_nat["granted"]) == 1 and acq_nat["granted"][0]["execution_mode"] == "native_lease", acq_nat

        # 1) Mixed `task_ids` containing `DONE` (`t-oracle`) + in-flight `cli_sandbox` (`dev-ui`) + `READY` (`dev-core`):
        #    MUST succeed, queue `dev-core` for dispatch, attach `ui_attempt_id`, and skip `t-oracle`!
        started = p.write(
            "wave.start",
            config_groups=["g"],
            task_ids=["t-oracle", "dev-ui", "dev-core"],
            auto_verify=True,
        )
        assert started["status"] == "RUNNING", started
        assert started["dispatch"]["pending_task_ids"] == ["dev-core"], started
        assert ui_attempt_id in (started.get("watched_attempt_ids") or []), started

        # Explicit `attach_running=True` also succeeds with the same tolerant semantics.
        started_explicit = p.write(
            "wave.start",
            config_groups=["g"],
            task_ids=["t-oracle", "dev-ui", "dev-core"],
            attach_running=True,
            auto_verify=True,
        )
        assert started_explicit["status"] == "RUNNING", started_explicit
        assert started_explicit["dispatch"]["pending_task_ids"] == ["dev-core"], started_explicit
        assert ui_attempt_id in (started_explicit.get("watched_attempt_ids") or []), started_explicit

        # 2) Passing a dependency-blocked (`PLANNED`) task raises `STATE_CONFLICT` with `not_ready_task_ids`.
        with pytest.raises(DeliveryError) as blocked_err:
            p.write(
                "wave.start",
                config_groups=["g"],
                task_ids=["dev-core", "dev-blocked"],
                auto_verify=False,
            )
        assert blocked_err.value.code == "STATE_CONFLICT", blocked_err.value.as_dict()
        assert "dev-blocked" in (blocked_err.value.details.get("not_ready_task_ids") or []), blocked_err.value.details

        # 3) Passing an unresolved `native_lease` task fails closed with `STATE_CONFLICT` + `not_ready_task_ids`.
        with pytest.raises(DeliveryError) as native_err:
            p.write(
                "wave.start",
                config_groups=["g"],
                task_ids=["dev-core", "dev-native"],
                auto_verify=False,
            )
        assert native_err.value.code == "STATE_CONFLICT", native_err.value.as_dict()
        assert "dev-native" in (native_err.value.details.get("not_ready_task_ids") or []), native_err.value.details

        # 4) Passing ONLY `DONE` tasks raises `STATE_CONFLICT` (nothing to dispatch or watch).
        with pytest.raises(DeliveryError) as done_only_err:
            p.write(
                "wave.start",
                config_groups=["g"],
                task_ids=["t-oracle"],
                auto_verify=False,
            )
        assert done_only_err.value.code == "STATE_CONFLICT", done_only_err.value.as_dict()

        # 5) Passing an unknown task ID raises `NOT_FOUND`.
        with pytest.raises(DeliveryError) as not_found_err:
            p.write(
                "wave.start",
                config_groups=["g"],
                task_ids=["t-oracle", "nonexistent-task-id"],
                auto_verify=False,
            )
        assert not_found_err.value.code == "NOT_FOUND", not_found_err.value.as_dict()
    finally:
        harness.controller.close()


def test_r77_coco_architect_validate_positional_and_flag_arguments(tmp_path, capsys):
    wp_file = tmp_path / "workpacks.json"
    wp_file.write_text(json.dumps(_sample_workpacks_payload(), indent=2), encoding="utf-8")

    # 1) `validate --file <path>` succeeds (exit code 0).
    rc_flag = architect.main(["validate", "--file", str(wp_file)])
    out_flag = json.loads(capsys.readouterr().out)
    assert rc_flag == 0 and out_flag["ok"] is True and out_flag["disjoint_paths_verified"] is True, out_flag

    # 2) Positional `validate <path>` succeeds identically (exit code 0).
    rc_pos = architect.main(["validate", str(wp_file)])
    out_pos = json.loads(capsys.readouterr().out)
    assert rc_pos == 0 and out_pos == out_flag, (rc_pos, out_pos)

    # 3) Missing both `--file` and positional path -> INPUT_INVALID (exit code 2).
    rc_none = architect.main(["validate"])
    out_none = json.loads(capsys.readouterr().out)
    assert rc_none == 2 and out_none["ok"] is False and out_none["code"] == "INPUT_INVALID", (rc_none, out_none)

    # 4) Specifying BOTH `--file <path>` and positional `<path>` -> INPUT_INVALID (exit code 2).
    rc_both = architect.main(["validate", "--file", str(wp_file), str(wp_file)])
    out_both = json.loads(capsys.readouterr().out)
    assert rc_both == 2 and out_both["ok"] is False and out_both["code"] == "INPUT_INVALID", (rc_both, out_both)


def test_r77_docs_typo_fix_managit_boundary_and_skills_budget():
    # 1) `home-paths-recovery-locale-and-resume.md` contains zero `baseline.approve`.
    m19_spec = (REPO_ROOT / "docs" / "specs" / "spike" / "home-paths-recovery-locale-and-resume.md").read_text(
        encoding="utf-8"
    )
    assert "baseline.approve" not in m19_spec, "Typo `baseline.approve` must be fixed to `baseline.confirm`"
    assert "baseline.confirm" in m19_spec

    # 2) `skills/SKILL.md` + `skills/roles/leader.md` total byte size <= 22,000 B.
    skills_dir = REPO_ROOT / "skills"
    skill_path = skills_dir / "SKILL.md"
    leader_path = skills_dir / "roles" / "leader.md"
    combined_bytes = len(skill_path.read_bytes()) + len(leader_path.read_bytes())
    assert combined_bytes <= 22_000, (
        f"Expected skills/SKILL.md + skills/roles/leader.md <= 22,000 B, got {combined_bytes} B"
    )

    skill_md = skill_path.read_text(encoding="utf-8")
    leader_md = leader_path.read_text(encoding="utf-8")
    readme_md = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    # 3) `managit` target-repo boundary note (`docs/specs/spike/` + feature branch before human acceptance)
    #    plus `response_shape` and `task.retry` `effort` guidance.
    for name, content in (("skills/SKILL.md", skill_md), ("skills/roles/leader.md", leader_md)):
        assert "managit" in content, f"Expected `managit` target-repo boundary note in {name}"
        assert "docs/specs/spike/" in content, f"Expected `docs/specs/spike/` governance boundary note in {name}"
        assert re.search(r"特性分支|feature\s+branch", content, re.IGNORECASE), (
            f"Expected feature-branch boundary note before human acceptance in {name}"
        )
        assert "response_shape" in content, f"Expected `response_shape` contract guidance in {name}"
        assert re.search(r"task\.retry[^\n]*effort|effort[^\n]*task\.retry|`effort`", content), (
            f"Expected `task.retry` explicit `effort` guidance in {name}"
        )

    # 4) Zero demo overfitting terms across all skill files and README.md.
    docs = {
        "skills/SKILL.md": skill_md,
        "skills/roles/leader.md": leader_md,
        "skills/roles/test.md": (skills_dir / "roles" / "test.md").read_text(encoding="utf-8"),
        "skills/roles/develop.md": (skills_dir / "roles" / "develop.md").read_text(encoding="utf-8"),
        "skills/roles/integrate.md": (skills_dir / "roles" / "integrate.md").read_text(encoding="utf-8"),
        "skills/common.md": (skills_dir / "common.md").read_text(encoding="utf-8"),
        "README.md": readme_md,
    }
    for rel_path, content in docs.items():
        _assert_zero_demo_overfitting(content, rel_path)


# =============================================================================
# COCO-BETA-R78: Native Committed Worktree Adoption & Test Task Local Reopen
# =============================================================================


def test_r78_native_committed_worktree_safe_adoption_and_safety_boundaries(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r78-native"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r78-native",
            scope="m20-r78-native",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-server", owned_paths=["src/server"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 5, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        p.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m20-r78", "harness": "codex_exec"},
        )

        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle",
            oracle_id="oracle-r78",
            content="# Frozen R78 Oracle\nVerify native committed worktree safe adoption.",
            target_task_ids=["t-test", "dev-core", "dev-server", "dev-ui"],
        )

        acq = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["t-test", "dev-core", "dev-server", "dev-ui"],
            caller_harness="codex",
            execution_mode="native_lease",
            lease_ttl_seconds=600,
        )
        grants = {g["task_id"]: g for g in acq["granted"]}
        assert set(grants) == {"t-test", "dev-core", "dev-server", "dev-ui"}, grants

        # 1) Happy path: native worker commits cleanly inside `owned_paths`, Leader calls
        #    `lease.release(outcome="SUCCEEDED")` WITHOUT `auto_commit_worktree=False`.
        core_wt = Path(grants["dev-core"]["worktree"])
        core_head = commit_files(core_wt, {"src/core/calc.mjs": NODE_CORE_GOOD})
        rel_ok = p.write(
            "lease.release",
            releases=[
                {
                    "attempt_id": grants["dev-core"]["attempt_id"],
                    "outcome": "SUCCEEDED",
                    "summary": "Worker committed compliant change cleanly",
                }
            ],
        )
        assert len(rel_ok["released"]) == 1, rel_ok
        core_after = p.get("dev-core")
        assert core_after["state"] == "OUTPUT_READY", core_after
        assert core_after.get("verified_git_commits") == [core_head], core_after

        # 2) Out-of-scope commit (`owned_paths` violation): fails closed even on clean committed worktree!
        server_wt = Path(grants["dev-server"]["worktree"])
        commit_files(server_wt, {"public/outside_owned.mjs": "export const bad = true;\n"})
        with pytest.raises(DeliveryError) as scope_err:
            p.write(
                "lease.release",
                releases=[{"attempt_id": grants["dev-server"]["attempt_id"], "outcome": "SUCCEEDED"}],
            )
        # Note: `resolve_git_output` -> `changed_paths` raises `PR_PATH_SCOPE_VIOLATION`
        # (referred to in R78 prose as `OWNED_PATH_VIOLATION`).
        assert scope_err.value.code in {"PR_PATH_SCOPE_VIOLATION", "OWNED_PATH_VIOLATION"}, scope_err.value.as_dict()
        assert p.get("dev-server")["state"] != "OUTPUT_READY"

        # 3) Mixed state: BOTH a new worker commit (`head != base`) AND dirty uncommitted edits ->
        #    MUST still fail closed with `WORKSPACE_HEAD_CHANGED`!
        ui_wt = Path(grants["dev-ui"]["worktree"])
        commit_files(ui_wt, {"public/view.mjs": "export const renderSummary = () => 'committed';\n"})
        (ui_wt / "public" / "dirty_uncommitted.mjs").write_text("export const dirty = true;\n", encoding="utf-8")
        with pytest.raises(DeliveryError) as mixed_err:
            p.write(
                "lease.release",
                releases=[{"attempt_id": grants["dev-ui"]["attempt_id"], "outcome": "SUCCEEDED"}],
            )
        assert mixed_err.value.code == "WORKSPACE_HEAD_CHANGED", mixed_err.value.as_dict()
        assert p.get("dev-ui")["state"] != "OUTPUT_READY"

        # 4) Empty worktree (no commit advancement AND no uncommitted changes) -> still rejected.
        with pytest.raises(DeliveryError) as empty_err:
            p.write(
                "lease.release",
                releases=[{"attempt_id": grants["t-test"]["attempt_id"], "outcome": "SUCCEEDED"}],
            )
        assert empty_err.value.code == "RESULT_GIT_EMPTY", empty_err.value.as_dict()
    finally:
        harness.controller.close()


def test_r78_task_retry_reopen_completed_local_test_verification_task(tmp_path):
    ctrl_dir = tmp_path / "ctrl-r78-reopen-test"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-r78-reopen-test",
            scope="m20-r78-reopen-test",
            tasks=[
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("t-test-pr", owned_paths=["tests_pr"]) | {"role": "test", "kind": "verification", "deliver_to": "pr"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 4, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        p.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m20-r78", "harness": "codex_exec"},
        )

        _complete_analysis_and_register_oracle(
            p,
            analysis_task_id="t-oracle",
            oracle_id="oracle-r78-reopen",
            content="# Frozen R78 Reopen Oracle\nVerify local test verification reopen.",
            target_task_ids=["t-test", "dev-core"],
        )

        # 1) Non-DONE (`READY`) local `test/verification` -> rejected with `STATE_CONFLICT`.
        with pytest.raises(DeliveryError) as ready_err:
            p.write(
                "task.retry",
                task_id="t-test",
                expected_revision=p.get("t-test")["revision"],
                reason="Cannot reopen READY test task",
                reopen_completed_local=True,
            )
        assert ready_err.value.code == "STATE_CONFLICT", ready_err.value.as_dict()

        # Produce real outputs for `t-test` and `dev-core` via native leases.
        acq1 = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["t-test", "dev-core"],
            caller_harness="codex",
            execution_mode="native_lease",
            lease_ttl_seconds=600,
        )
        g1 = {g["task_id"]: g for g in acq1["granted"]}
        test_wt = Path(g1["t-test"]["worktree"])
        dev_wt = Path(g1["dev-core"]["worktree"])
        (test_wt / "tests").mkdir(parents=True, exist_ok=True)
        (test_wt / "tests" / "core.test.mjs").write_text(NODE_CORE_ONLY_TEST, encoding="utf-8")
        (dev_wt / "src" / "core" / "calc.mjs").write_text(NODE_CORE_GOOD, encoding="utf-8")
        p.write(
            "lease.release",
            releases=[
                {"attempt_id": g1["t-test"]["attempt_id"], "outcome": "SUCCEEDED"},
                {"attempt_id": g1["dev-core"]["attempt_id"], "outcome": "SUCCEEDED"},
            ],
        )

        # 2) Non-DONE (`OUTPUT_READY`) local `test/verification` -> rejected with `STATE_CONFLICT`.
        out_test = p.get("t-test")
        assert out_test["state"] == "OUTPUT_READY"
        with pytest.raises(DeliveryError) as out_err:
            p.write(
                "task.retry",
                task_id="t-test",
                expected_revision=out_test["revision"],
                reason="Cannot reopen OUTPUT_READY test task",
                reopen_completed_local=True,
            )
        assert out_err.value.code == "STATE_CONFLICT", out_err.value.as_dict()

        # Complete local verification -> both `t-test` and `dev-core` reach `DONE` (`completion_tier="local"`).
        ver1 = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_id="dev-core",
            wall_seconds=30,
        )
        assert ver1["status"] == "PASSED" and ver1["delivery_outcome"] == "completed_local", ver1

        done_test = p.get("t-test")
        assert done_test["state"] == "DONE"
        assert done_test["completion_tier"] == "local"
        assert done_test["oracle_ref"] == "oracle-r78-reopen"

        # 3) Completed `test/analysis` (`t-oracle`, even though `DONE` + `local`) -> rejected with `STATE_CONFLICT`.
        with pytest.raises(DeliveryError) as analysis_err:
            p.write(
                "task.retry",
                task_id="t-oracle",
                expected_revision=p.get("t-oracle")["revision"],
                reason="Cannot reopen analysis task",
                reopen_completed_local=True,
            )
        assert analysis_err.value.code == "STATE_CONFLICT", analysis_err.value.as_dict()

        # 4) Non-`local` (`deliver_to="pr"`) `test/verification` task (even when `DONE` with remote tier) ->
        #    rejected with `STATE_CONFLICT`.
        acq_pr = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["t-test-pr"],
            caller_harness="codex",
            execution_mode="native_lease",
            lease_ttl_seconds=600,
        )
        pr_aid = acq_pr["granted"][0]["attempt_id"]
        pr_wt = Path(acq_pr["granted"][0]["worktree"])
        (pr_wt / "tests_pr").mkdir(parents=True, exist_ok=True)
        (pr_wt / "tests_pr" / "pr.test.mjs").write_text(NODE_CORE_ONLY_TEST, encoding="utf-8")
        p.write(
            "lease.release",
            releases=[{"attempt_id": pr_aid, "outcome": "SUCCEEDED"}],
        )
        pr_task_rec = p.get("t-test-pr")
        harness.controller.store.put(
            p.scope,
            "task",
            "t-test-pr",
            {**pr_task_rec, "state": "DONE", "completion_tier": "remote", "delivery_outcome": "completed_remote"},
            pr_task_rec["revision"],
        )
        done_pr_test = p.get("t-test-pr")
        assert done_pr_test["state"] == "DONE" and done_pr_test["deliver_to"] == "pr"
        with pytest.raises(DeliveryError) as pr_err:
            p.write(
                "task.retry",
                task_id="t-test-pr",
                expected_revision=done_pr_test["revision"],
                reason="Cannot reopen non-local PR test task",
                reopen_completed_local=True,
            )
        assert pr_err.value.code == "STATE_CONFLICT", pr_err.value.as_dict()

        # 5) Happy path: `task.retry(reopen_completed_local=True)` on `DONE` local `test/verification` task!
        reopened = p.write(
            "task.retry",
            task_id="t-test",
            expected_revision=done_test["revision"],
            reason="Add extra edge-case test assertions",
            reopen_completed_local=True,
        )
        assert reopened["state"] == "READY", reopened
        assert reopened.get("oracle_ref") == "oracle-r78-reopen", reopened
        assert reopened.get("reopen_completed_local") is True, reopened
        for cleared_field in (
            "completion_tier",
            "delivery_outcome",
            "verified_output_ref",
            "completion_review_ref",
            "local_verification_id",
            "local_verification_ref",
            "verified_combined_tree",
        ):
            assert not reopened.get(cleared_field), (cleared_field, reopened)

        events = p.read("events.read", cursor=0, limit=500)
        reopen_events = [
            ev
            for ev in events
            if ev.get("kind") == "task.retried"
            and (ev.get("data") or {}).get("task_id") == "t-test"
            and (ev.get("data") or {}).get("reopen_completed_local") is True
        ]
        assert reopen_events, f"Expected task.retried event with reopen_completed_local=True for t-test, got {events!r}"

        # 6) Reopened `t-test` can be re-dispatched, updated, and re-verified cleanly to `PASSED`!
        acq2 = p.write(
            "wave.acquire",
            config_groups=["g"],
            task_ids=["t-test"],
            caller_harness="codex",
            execution_mode="native_lease",
            lease_ttl_seconds=600,
        )
        assert len(acq2["granted"]) == 1, acq2
        att2 = acq2["granted"][0]
        wt2 = Path(att2["worktree"])
        updated_test_js = (
            NODE_CORE_ONLY_TEST
            + '\ntest("core handles empty items list", () => {\n  assert.equal(computeTotal([]), 0);\n});\n'
        )
        (wt2 / "tests" / "core.test.mjs").write_text(updated_test_js, encoding="utf-8")
        p.write(
            "lease.release",
            releases=[{"attempt_id": att2["attempt_id"], "outcome": "SUCCEEDED"}],
        )
        ver2 = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_id="dev-core",
            wall_seconds=30,
        )
        assert ver2["status"] == "PASSED" and ver2["delivery_outcome"] == "completed_local", ver2
        assert p.get("t-test")["state"] == "DONE"
    finally:
        harness.controller.close()
