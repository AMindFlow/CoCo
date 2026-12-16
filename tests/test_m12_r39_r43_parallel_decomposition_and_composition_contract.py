"""Independent Test Oracle for CoCo M12 (Beta 9): COCO-BETA-R39 through COCO-BETA-R43.

EXPECTED_RED against baseline `8a490ff21275c7370b5f066e970ae1029c88ba07` (except
backward-compatibility assertions that naturally pass). Derived strictly from
`docs/specs/spike/parallel-decomposition-and-composition.md` and public command,
CLI, and adapter contracts.

Uses real Controller SQLite stores, real Git repositories and worktrees, real
`LocalDelivery` daemons, real Node `node --test` isolated verifications, real
`deliveryctl` / `coco-architect` CLI invocations, and real macOS Swift WebKit
`coco-ui-probe` offscreen rendering. No production code, docs, or existing tests
are modified.

Covers:
1. COCO-BETA-R39 (N-way parallel multi-Develop composition & selective retry):
   - `verification.local` contract backward compatibility (`develop_task_id` in
     `required_fields`, `develop_task_ids` + `expected_develop_commits` in
     `optional_fields`) and `INPUT_INVALID` conflict/unknown-key rejections.
   - 3-way parallel pure Node ESM Develop modules (`dev-core`, `dev-server`,
     `dev-ui`) + independent `t-test` sharing one `base_commit` and frozen
     Oracle: `project.brief` emits `VERIFY_LOCAL` with `develop_task_ids` +
     `expected_develop_commits`, `verification.local` auto-selects `node_test`,
     merges all 4 commits in order, closes all 4 tasks to `DONE`
     (`completed_local`), records array + backward-compat scalar fields;
     `verification.materialize_local` reproduces `combined_tree`;
     `project.brief` `local_delivery_summary` lists all 4 commits and generates
     working `recommended_integration_commands`.
   - Selective single-module failure on non-first Develop (`dev-server`) ->
     `task.retry` retries ONLY `dev-server` carrying `retry_context.failed_verification`
     -> re-verifies all 3 to `PASSED`.
   - Overlapping `owned_paths` between two Develop tasks in `develop_task_ids`
     fails with `WRITE_SCOPE_CONFLICT`, while disjoint partial `DONE` +
     `OUTPUT_READY` hotfix composition succeeds.
2. COCO-BETA-R40 (`task.batch_dispatch`, `wait_for="wave_terminal"`, `candidate.freeze_local`):
   - `task.batch_dispatch` dispatches multiple eligible `READY` tasks in 1 call
     bounded by `max_tasks` and group capacity, preparing disjoint branches on
     shared `base_commit`, returning `dispatched`, `skipped`, `dispatched_count`,
     `latest_cursor`; `project.brief` emits `BATCH_DISPATCH_TASKS`.
   - Real `LocalDelivery` daemon `project.wait(wait_for="wave_terminal", include_brief=True)`
     with 2 staggered gated CLI workers does NOT wake when worker #1 finishes;
     wakes ONCE after BOTH finish with all terminal events, `idle=True`, and
     inline `brief`; preserves exact M3 R8 `project.wait` `optional_fields` set;
     `project.brief` emits `WAIT_FOR_TASKS` with `wait_for="wave_terminal"` when
     `>= 2` open attempts exist.
   - `candidate.freeze_local` enforces `CANDIDATE_PHASE_INCOMPLETE`,
     `INPUT_INVALID` (`bundle_sha256` / `candidate_id`), `PERMISSION_REQUIRED`,
     and immutability without numeric GitHub repo IDs, emits
     `candidate.frozen_local`, exposes `local_candidates` in `project.brief`,
     and clears `FREEZE_LOCAL_CANDIDATE` once frozen.
3. COCO-BETA-R41 (`controller/architect.py`, `coco-architect`, `oracle.apply_decomposition`, `oracle.bind` on verification Test):
   - `pyproject.toml` script entry `coco-architect = "controller.architect:main"`.
   - `extract_and_validate_workpacks` parses raw JSON and fenced
     ```` ```coco-workpacks ... ``` ```` Markdown blocks, enforces disjoint
     relative paths, `intent_decisions`, `acceptance_checks`, and exact `1`
     verification Test task; `coco-architect validate --file <path>` offline CLI.
   - Atomic `oracle.apply_decomposition` from 1-task `t-oracle` (`analysis`)
     plan freezes `oracle-v1`, marks `t-oracle` `DONE`, appends `t-test` +
     3 `t-dev-*` in `READY` bound to `oracle-v1`, and preserves tiered
     `resource_policy.constraints.effort` honored by `resources.candidates`.
   - `oracle.bind` accepts pre-execution (`PLANNED`/`READY`)
     `role="test", kind="verification"` tasks.
4. COCO-BETA-R42 (`deliveryctl --compact`, `command.list(names_only=True)`, `project.brief(compact=True)`, `coco-ui-probe --viewports --audit`):
   - `command.list(names_only=True)` returns compact list of command name strings.
   - `project.brief(compact=True)` trims verbose task / passed `stdout_excerpt`
     fields while preserving summary, gaps, decisions, `next_actions`,
     `local_delivery_summary`, and `local_candidates`.
   - `deliveryctl --compact` emits single-line minified JSON and injects
     `compact: true` for `project.brief` unless explicitly set.
   - `coco-ui-probe --html ... --inline-assets --viewports 1440x900,390x844 --audit --out <png>`
     renders both viewports in one call, writes `<stem>-1440x900.png` and
     `<stem>-390x844.png`, returns `audit_passed: true` on a clean page with
     CSS custom properties & landmarks, and `audit_passed: false` with non-empty
     `audit_issues` on a `0x0` visible button or invisible same-color text/bg.
5. COCO-BETA-R43 (Skills & Docs alignment):
   - `skills/SKILL.md` and `skills/roles/leader.md` document all M12 commands
     and flags while preserving M10/M11 anchors (`local`, `codex_exec`,
     `wait_for`, `include_brief`, `node_test`, `oracle.bind`, `coco-ui-probe`,
     and `skills/common.md` MCP `initialize` + `AUTH_REQUIRED`).
"""

import asyncio
from copy import deepcopy
import importlib
from itertools import count
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tomllib

import pytest

from cli.client import request as ipc_request
from controller.core import Caller
from controller.errors import DeliveryError
from controller.local_verification import local_verification_evidence_metadata
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import INVOCATION, commit_files, git
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent

TERMINAL_WAIT_EVENTS = frozenset({
    "task.submit_result",
    "subagent.confirm_exit",
    "subagent.report_start_failure",
    "subagent.suspect_resolved",
    "attempt.suspect",
    "subagent.waiting",
})

M3_R8_WAIT_OPTIONAL_FIELDS = frozenset({
    "after_cursor",
    "session_id",
    "timeout_seconds",
    "limit",
    "event_types",
    "task_ids",
    "attempt_ids",
    "include_authority",
    "ack_consumed",
    "wait_for",
    "wave_job_id",
    "verification_id",
    "include_brief",
})


# --- Pure Node ESM 3-module fixtures (zero .py files in fixture repo) ---

NODE_CORE_STUB = (
    "export function computeTotal(items) {\n"
    "  throw new Error('core not implemented');\n"
    "}\n"
)

NODE_SERVER_STUB = (
    "export function handleQuote(items) {\n"
    "  throw new Error('server not implemented');\n"
    "}\n"
)

NODE_UI_STUB = (
    "export function renderSummary(quote) {\n"
    "  throw new Error('ui not implemented');\n"
    "}\n"
)

NODE_CORE_GOOD = (
    "export function computeTotal(items) {\n"
    "  return items.reduce((acc, item) => acc + item.price * item.qty, 0);\n"
    "}\n"
)

NODE_CORE_HOTFIX = (
    "// Hotfix: validate non-negative quantities while keeping exact totals\n"
    "export function computeTotal(items) {\n"
    "  return items.reduce((acc, item) => {\n"
    "    if (item.qty < 0) throw new RangeError('negative qty');\n"
    "    return acc + item.price * item.qty;\n"
    "  }, 0);\n"
    "}\n"
)

NODE_SERVER_GOOD = (
    'import { computeTotal } from "../core/calc.mjs";\n\n'
    "export function handleQuote(items) {\n"
    "  const subtotal = computeTotal(items);\n"
    "  return { status: 200, subtotal, count: items.length };\n"
    "}\n"
)

NODE_SERVER_BUGGY = (
    'import { computeTotal } from "../core/calc.mjs";\n\n'
    "export function handleQuote(items) {\n"
    "  const subtotal = computeTotal(items);\n"
    "  return { status: 500, subtotal: subtotal + 999, count: items.length };\n"
    "}\n"
)

NODE_UI_GOOD = (
    "export function renderSummary(quote) {\n"
    "  return `Items: ${quote.count} | Total: $${quote.subtotal}`;\n"
    "}\n"
)

NODE_THREE_WAY_TEST = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { computeTotal } from "../src/core/calc.mjs";\n'
    'import { handleQuote } from "../src/server/router.mjs";\n'
    'import { renderSummary } from "../public/view.mjs";\n\n'
    'test("core computes weighted item total", () => {\n'
    "  assert.equal(computeTotal([{ price: 12, qty: 2 }, { price: 5, qty: 3 }]), 39);\n"
    "});\n\n"
    'test("server composes core calculation into HTTP 200 quote", () => {\n'
    "  const quote = handleQuote([{ price: 10, qty: 3 }]);\n"
    "  assert.deepEqual(quote, { status: 200, subtotal: 30, count: 1 });\n"
    "});\n\n"
    'test("ui renders composed server quote cleanly", () => {\n'
    "  const quote = handleQuote([{ price: 7, qty: 2 }, { price: 6, qty: 1 }]);\n"
    '  assert.equal(renderSummary(quote), "Items: 2 | Total: $20");\n'
    "});\n"
)

NODE_TWO_WAY_TEST = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { computeTotal } from "../src/core/calc.mjs";\n'
    'import { handleQuote } from "../src/server/router.mjs";\n\n'
    'test("core computes weighted total", () => {\n'
    "  assert.equal(computeTotal([{ price: 10, qty: 2 }]), 20);\n"
    "});\n\n"
    'test("server quote returns 200 and subtotal", () => {\n'
    "  assert.deepEqual(handleQuote([{ price: 4, qty: 5 }]), { status: 200, subtotal: 20, count: 1 });\n"
    "});\n"
)


# ---------------------------------------------------------------------------
# Shared local test helpers (independent of production internals)
# ---------------------------------------------------------------------------


def _worktree_env(extra: dict[str, str] | None = None, *, strip_token: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    if strip_token:
        env.pop("COCO_TOKEN", None)
    existing = env.get("PYTHONPATH", "")
    parts = [str(REPO_ROOT), str(REPO_ROOT / "tests")]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def _parse_cli_action(command: str) -> tuple[str, dict]:
    assert isinstance(command, str) and command.strip(), command
    tokens = shlex.split(command)
    assert tokens and tokens[0] == "deliveryctl", f"Expected deliveryctl CLI command: {command!r}"
    idx = 1
    while idx < len(tokens) and tokens[idx].startswith("--"):
        if tokens[idx] in {"--compact", "--json"}:
            idx += 1
        else:
            idx += 2
    assert idx < len(tokens), f"Missing command name in: {command!r}"
    cmd_name = tokens[idx]
    assert "--payload" in tokens[idx + 1 :], f"Missing --payload in: {command!r}"
    payload_idx = tokens.index("--payload", idx + 1)
    assert payload_idx + 1 < len(tokens), f"Missing payload JSON in: {command!r}"
    payload = json.loads(tokens[payload_idx + 1])
    assert isinstance(payload, dict), payload
    return cmd_name, payload


def _action_codes(brief: dict) -> list[str]:
    return [entry.get("code") for entry in (brief.get("next_actions") or []) if isinstance(entry, dict)]


def _find_action(brief: dict, code: str) -> tuple[dict, str, dict]:
    actions = brief.get("next_actions") or []
    matched = [entry for entry in actions if isinstance(entry, dict) and entry.get("code") == code]
    assert matched, f"Expected next_action {code!r} in project.brief, got: {actions!r}"
    action = matched[0]
    cmd_name, payload = _parse_cli_action(action["command"])
    return action, cmd_name, payload


def _parse_json_output(proc: subprocess.CompletedProcess[str], tool_name: str) -> dict:
    for stream in (proc.stdout, proc.stderr):
        text = (stream or "").strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    pytest.fail(
        f"Expected structured JSON output from {tool_name} (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def _error_code_from_json(data: dict) -> str | None:
    if isinstance(data.get("code"), str):
        return data["code"]
    err = data.get("error")
    if isinstance(err, dict) and isinstance(err.get("code"), str):
        return err["code"]
    return None


def _compute_dir_git_tree(directory: Path, scratch_root: Path) -> str:
    """Independently compute the exact Git tree SHA of a materialized directory."""
    mirror = scratch_root / "tree-check"
    if mirror.exists():
        shutil.rmtree(mirror)
    shutil.copytree(directory, mirror)
    git(mirror, "init", "--initial-branch=main")
    git(mirror, "add", "-A")
    return git(mirror, "write-tree")


def _sample_workpacks_payload() -> dict:
    return {
        "intent_decisions": [
            {
                "topic": "module_boundaries",
                "decision": "Keep core calculation, server routing, and UI rendering in disjoint folders",
                "source": "user_explicit",
            },
            {
                "topic": "test_runtime",
                "decision": "Use native Node 22+ ESM node:test without external test deps",
                "source": "agent_default",
            },
        ],
        "acceptance_checks": [
            "computeTotal sums price * qty accurately across items",
            "handleQuote returns status 200 with composed subtotal and item count",
            "renderSummary formats item count and dollar total cleanly",
        ],
        "tasks": [
            {
                "task_id": "t-test",
                "role": "test",
                "kind": "verification",
                "goal": "Author independent Node ESM verification suite covering core, server, and UI",
                "owned_paths": ["tests"],
                "dependencies": [],
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
            {
                "task_id": "t-dev-core",
                "role": "develop",
                "kind": "change",
                "goal": "Implement core calculation logic in src/core",
                "owned_paths": ["src/core"],
                "dependencies": [],
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
            {
                "task_id": "t-dev-server",
                "role": "develop",
                "kind": "change",
                "goal": "Implement quote router in src/server",
                "owned_paths": ["src/server"],
                "dependencies": [],
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
            {
                "task_id": "t-dev-ui",
                "role": "develop",
                "kind": "change",
                "goal": "Implement summary renderer in public",
                "owned_paths": ["public"],
                "dependencies": [],
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "medium"}},
            },
        ],
    }


def _render_workpacks_markdown(payload: dict) -> str:
    return (
        "# Architect Blueprint & Contract\n\n"
        "## Module Export Contract\n"
        "- `src/core/calc.mjs`: `computeTotal(items)`\n"
        "- `src/server/router.mjs`: `handleQuote(items)`\n"
        "- `public/view.mjs`: `renderSummary(quote)`\n\n"
        "## Parallel Workpacks\n\n"
        "```coco-workpacks\n"
        + json.dumps(payload, indent=2, ensure_ascii=False)
        + "\n```\n"
    )


class _MultiNodeDelivery:
    """In-process Controller + real pure Node ESM Git repository fixture."""

    def __init__(
        self,
        harness: ControllerFixture,
        repo: Path,
        *,
        scope: str = "m12-node",
        tasks: list[dict] | None = None,
        repo_id: str | None = None,
        max_concurrent: int = 4,
        tiered_pool: bool = False,
    ):
        self.h = harness
        self.repo = repo
        self.scope = scope
        self.ids = count(1)
        if tiered_pool:
            pool_entries = [
                {"model": "arch-ultra", "effort": "ultra", "harness": "native"},
                {"model": "leaf-high", "effort": "high", "harness": "native"},
                {"model": "leaf-medium", "effort": "medium", "harness": "native"},
            ]
            config = {
                "g": {
                    "maxConcurrent": max_concurrent,
                    "pool": {"test": pool_entries, "develop": pool_entries},
                }
            }
            self.h.resource_source.write_text(json.dumps(config), encoding="utf-8")
            self.h.query("resources.reload", "authority", caller=self.h.operator)
        else:
            self.h.write_resources(limit=max_concurrent)
            self.h.query("resources.reload", "authority", caller=self.h.operator)

        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        self.base = commit_files(
            repo,
            {
                "package.json": json.dumps({"name": "coco-m12-fixture", "version": "1.0.0", "type": "module"}, indent=2) + "\n",
                "src/core/calc.mjs": NODE_CORE_STUB,
                "src/server/router.mjs": NODE_SERVER_STUB,
                "public/view.mjs": NODE_UI_STUB,
                "README.md": "# CoCo M12 Pure Node ESM Fixture\n",
            },
        )
        assert not list(repo.rglob("*.py")), "Pure Node fixture must contain zero .py files"
        self.write(
            "project.register",
            expected_absent=True,
            repository_id=repo_id or f"local-{scope}",
            name=f"M12 Fixture ({scope})",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        self.write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": ["COCO-BETA-R39", "COCO-BETA-R40", "COCO-BETA-R41"]},
            raw_message="Approve M12 local fixture baseline.",
            actor_id="owner",
        )
        if tasks is None:
            tasks = [
                task("t-test", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-server", owned_paths=["src/server"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ]
        baseline_ref = self.read("project.status")["project"]["baseline_ref"]
        self.write(
            "plan.commit",
            expected_revision=0,
            baseline_ref=baseline_ref,
            tasks=tasks,
        )
        self.write("run.start", expected_revision=0)
        self.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m12-fixture", "harness": "native"},
        )

    def call(self, command: str, payload: dict, *, caller=None):
        if caller is None:
            caller = (
                self.h.operator
                if command in {"project.register", "credential.issue"} or payload.get("scope_id") == "authority"
                else self.h.leader(self.scope)
            )
        return self.h.controller.execute(command, payload, caller)

    def read(self, command: str, *, caller=None, **payload):
        return self.call(command, {"scope_id": self.scope, **payload}, caller=caller)

    def write(self, command: str, *, caller=None, **payload):
        return self.read(command, caller=caller, request_id=f"m12-{next(self.ids)}", **payload)["result"]

    def get(self, task_id: str) -> dict:
        return self.read("task.get", task_id=task_id)

    def object(self, content: str) -> str:
        return self.write("object.put", content=content)["object_ref"]

    def outputs(self, task_id: str) -> list[dict]:
        ref = self.get(task_id)["output_manifest_ref"]
        return json.loads(self.read("object.get", object_ref=ref)["content"])["outputs"]

    def dispatch(self, task_id: str, *, workspace_prepare=None, prepare_default: bool = True) -> dict:
        record = self.get(task_id)
        prep = {}
        if workspace_prepare is not None:
            prep = {"workspace_prepare": workspace_prepare}
        elif prepare_default and not record.get("workspace") and (
            record["kind"] in {"change", "document", "verification"} or bool(record.get("owned_paths"))
        ):
            prep = {"workspace_prepare": {"branch": f"coco/{task_id}", "base_commit": self.base}}
        return self.write(
            "task.dispatch",
            task_id=task_id,
            expected_revision=record["task_revision"],
            config_groups=["g"],
            invocation=INVOCATION,
            max_attempts_per_candidate=4,
            max_total_attempts=8,
            **prep,
        )["attempt"]

    def produce_git(self, task_id: str, files: dict[str, str], *, workspace_prepare=None) -> tuple[str, dict]:
        reserved = self.dispatch(task_id, workspace_prepare=workspace_prepare)
        begun = self.write(
            "subagent.begin",
            attempt_id=reserved["attempt_id"],
            expected_revision=reserved["revision"],
            ticket=reserved["ticket"],
            plan_digest=reserved["plan_digest"],
        )
        running = self.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m12-node:{task_id}:{begun['attempt_id']}",
        )
        record = self.get(task_id)
        sha = commit_files(Path(record["workspace"]), files)
        self.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=record["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": self.scope,
                "task_id": task_id,
                "task_revision": record["task_revision"],
                "task_brief_digest": record["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": self.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "git_commit", "ref": sha}],
            },
        )
        ended = self.read("subagent.status", attempt_id=running["attempt_id"])
        assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True
        return sha, ended

    def produce_object(self, task_id: str, content: str) -> tuple[str, dict]:
        obj_ref = self.object(content)
        reserved = self.dispatch(task_id, prepare_default=False)
        begun = self.write(
            "subagent.begin",
            attempt_id=reserved["attempt_id"],
            expected_revision=reserved["revision"],
            ticket=reserved["ticket"],
            plan_digest=reserved["plan_digest"],
        )
        running = self.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m12-obj:{task_id}:{begun['attempt_id']}",
        )
        record = self.get(task_id)
        self.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=record["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": self.scope,
                "task_id": task_id,
                "task_revision": record["task_revision"],
                "task_brief_digest": record["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": self.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": obj_ref}],
            },
        )
        ended = self.read("subagent.status", attempt_id=running["attempt_id"])
        assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True
        return obj_ref, ended

    def register_oracle(self, author_task_id: str, *, oracle_id: str = "oracle-v1", target_task_ids: list[str]) -> dict:
        author = self.get(author_task_id)
        content_ref = self.outputs(author_task_id)[0]["ref"]
        review_ref = self.object(f"Leader reviewed {oracle_id}.")
        oracle = self.write(
            "oracle.register",
            task_id=author_task_id,
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id=oracle_id,
            target_task_ids=target_task_ids,
        )
        assert oracle["state"] == "frozen"
        return oracle

    def apply_change(self, *, change_id: str, new_tasks: list[dict]) -> dict:
        project = self.read("project.status")["project"]
        proposal = self.write(
            "change.propose",
            change_id=change_id,
            expected_plan_revision=project["plan_revision"],
            expected_baseline_revision=project["baseline_revision"],
            raw_message=f"Propose {change_id}",
            actor_id="owner",
            new_tasks=new_tasks,
        )
        decision = self.write(
            "decision.submit",
            decision_id=f"dec-{change_id}",
            expected_revision=project["baseline_revision"],
            kind="change_plan",
            raw_message=f"Approve {change_id}",
            actor_id="owner",
            change_id=change_id,
            proposal_digest=proposal["proposal_digest"],
            task_ids=[entry["task_id"] for entry in new_tasks],
        )
        return self.write(
            "change.apply",
            change_id=change_id,
            expected_revision=proposal["revision"],
            decision_ref=decision["decision_id"],
        )


# =============================================================================
# COCO-BETA-R39: N-way parallel multi-Develop verification & selective retry
# =============================================================================


def test_r39_verification_local_contract_and_multi_develop_input_validation(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-r39-contract")

        # 1) Contract preserves `develop_task_id` in `required_fields` (M2 compat)
        #    while exposing `develop_task_ids` and `expected_develop_commits` in `optional_fields`.
        contract = p.call("command.contract", {"scope_id": "authority", "command": "verification.local"})
        assert "develop_task_id" in contract["required_fields"], contract
        assert {"develop_task_ids", "expected_develop_commits"} <= set(contract["optional_fields"]), contract
        assert contract["fields"]["develop_task_ids"]["type"] == "array", contract["fields"]
        assert contract["fields"]["expected_develop_commits"]["type"] == "object", contract["fields"]

        test_sha, _ = p.produce_git("t-test", {"tests/app.test.mjs": NODE_THREE_WAY_TEST})
        p.register_oracle("t-test", target_task_ids=["dev-core", "dev-server", "dev-ui"])
        core_sha, _ = p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        server_sha, _ = p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_GOOD})
        ui_sha, _ = p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        # 2) Reject supplying BOTH `develop_task_id` and `develop_task_ids` -> INPUT_INVALID (NOT unknown field).
        with pytest.raises(DeliveryError) as both_ids_err:
            p.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_id="dev-core",
                develop_task_ids=["dev-core", "dev-server"],
                wall_seconds=30,
            )
        assert both_ids_err.value.code == "INPUT_INVALID", both_ids_err.value.as_dict()
        assert "/develop_task_ids" not in (both_ids_err.value.details.get("unknown_fields") or []), (
            both_ids_err.value.as_dict()
        )

        # 3) Reject supplying BOTH `expected_develop_commit` and `expected_develop_commits` -> INPUT_INVALID.
        with pytest.raises(DeliveryError) as both_commits_err:
            p.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_ids=["dev-core", "dev-server"],
                expected_develop_commit=core_sha,
                expected_develop_commits={"dev-core": core_sha, "dev-server": server_sha},
                wall_seconds=30,
            )
        assert both_commits_err.value.code == "INPUT_INVALID", both_commits_err.value.as_dict()
        assert "/expected_develop_commits" not in (both_commits_err.value.details.get("unknown_fields") or []), (
            both_commits_err.value.as_dict()
        )

        # 4) Reject unknown key in `expected_develop_commits` -> INPUT_INVALID.
        with pytest.raises(DeliveryError) as unknown_key_err:
            p.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_ids=["dev-core", "dev-server"],
                expected_develop_commits={"dev-core": core_sha, "dev-ghost": ui_sha},
                wall_seconds=30,
            )
        assert unknown_key_err.value.code == "INPUT_INVALID", unknown_key_err.value.as_dict()

        # 5) Reject empty, duplicate, blank, or >16 entries in `develop_task_ids`, and missing both.
        bad_payloads = [
            {"test_task_id": "t-test"},
            {"test_task_id": "t-test", "develop_task_ids": []},
            {"test_task_id": "t-test", "develop_task_ids": ["dev-core", "dev-core"]},
            {"test_task_id": "t-test", "develop_task_ids": ["  "]},
            {"test_task_id": "t-test", "develop_task_ids": [f"dev-{i}" for i in range(17)]},
        ]
        for bad in bad_payloads:
            with pytest.raises(DeliveryError) as exc_info:
                p.write("verification.local", wall_seconds=30, **bad)
            assert exc_info.value.code == "INPUT_INVALID", (bad, exc_info.value.as_dict())
            assert "/develop_task_ids" not in (exc_info.value.details.get("unknown_fields") or []), (
                bad, exc_info.value.as_dict()
            )
        assert test_sha and core_sha and server_sha and ui_sha
    finally:
        harness.controller.close()


def test_r39_three_way_parallel_node_esm_composition_brief_materialize_and_integration(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-r39-three-way")
        test_sha, _ = p.produce_git("t-test", {"tests/app.test.mjs": NODE_THREE_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server", "dev-ui"])

        core_sha, core_att = p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        server_sha, server_att = p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_GOOD})
        ui_sha, ui_att = p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})
        shas_by_task = {"dev-core": core_sha, "dev-server": server_sha, "dev-ui": ui_sha}
        attempts_by_task = {
            "dev-core": core_att["attempt_id"],
            "dev-server": server_att["attempt_id"],
            "dev-ui": ui_att["attempt_id"],
        }

        # 1) `project.brief` emits `VERIFY_LOCAL` with `develop_task_ids` + `expected_develop_commits`.
        brief_ready = p.read("project.brief")
        _, verify_cmd, verify_payload = _find_action(brief_ready, "VERIFY_LOCAL")
        assert verify_cmd == "verification.local", (verify_cmd, verify_payload)
        assert verify_payload["test_task_id"] == "t-test", verify_payload
        assert "develop_task_id" not in verify_payload, verify_payload
        assert "expected_develop_commit" not in verify_payload, verify_payload
        assert isinstance(verify_payload.get("develop_task_ids"), list), verify_payload
        assert set(verify_payload["develop_task_ids"]) == {"dev-core", "dev-server", "dev-ui"}, verify_payload
        assert len(verify_payload["develop_task_ids"]) == 3, verify_payload
        assert verify_payload.get("expected_test_commit") == test_sha, verify_payload
        assert verify_payload.get("expected_develop_commits") == shas_by_task, verify_payload

        # 2) Execute the `VERIFY_LOCAL` command payload directly (auto-selects `node_test`).
        ordered_devs = list(verify_payload["develop_task_ids"])
        result = p.call(verify_cmd, deepcopy(verify_payload) | {"wall_seconds": 30})["result"]
        assert result["status"] == "PASSED", result
        assert result["delivery_outcome"] == "completed_local", result
        assert result.get("test_runner") == "node_test", result
        assert result["develop_task_ids"] == ordered_devs, result
        assert result["develop_commits"] == [shas_by_task[tid] for tid in ordered_devs], result
        assert result["develop_attempt_ids"] == [attempts_by_task[tid] for tid in ordered_devs], result
        assert isinstance(result.get("develop_output_refs"), list) and len(result["develop_output_refs"]) == 3, result

        # Backward-compat scalar fields align to [0] and [-1] as specified.
        assert result["develop_task_id"] == ordered_devs[0], result
        assert result["develop_attempt_id"] == result["develop_attempt_ids"][0], result
        assert result["develop_output_ref"] == result["develop_output_refs"][0], result
        assert result["develop_commit"] == result["develop_commits"][-1], result

        # All 4 tasks closed atomically to DONE (`completed_local`).
        assert set(result["closed_task_ids"]) == {"t-test", "dev-core", "dev-server", "dev-ui"}, result
        for tid in ("t-test", "dev-core", "dev-server", "dev-ui"):
            rec = p.get(tid)
            assert rec["state"] == "DONE", (tid, rec)
            assert rec["completion_tier"] == "local", (tid, rec)
            assert rec["delivery_outcome"] == "completed_local", (tid, rec)

        # Portable evidence object normalizes cleanly.
        evidence = json.loads(p.read("object.get", object_ref=result["evidence_ref"])["content"])
        normalized = local_verification_evidence_metadata(evidence)
        assert normalized is not None and normalized["command"][0] == "node", evidence

        # 3) `verification.materialize_local` materializes ALL 4 commits matching `combined_tree`.
        mat = p.read("verification.materialize_local", verification_id=result["verification_id"])
        mat_dir = Path(mat["output_dir"])
        assert mat_dir.is_dir(), mat
        assert mat["combined_tree"] == result["combined_tree"], mat
        for rel in ("tests/app.test.mjs", "src/core/calc.mjs", "src/server/router.mjs", "public/view.mjs"):
            assert (mat_dir / rel).is_file(), f"Missing {rel} in materialized directory {mat_dir}"
        computed_tree = _compute_dir_git_tree(mat_dir, tmp_path / "mat-tree-scratch")
        assert computed_tree == result["combined_tree"], (computed_tree, result["combined_tree"])
        node_run = subprocess.run(
            [shutil.which("node") or "node", "--test", "tests/app.test.mjs"],
            cwd=str(mat_dir),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert node_run.returncode == 0, (node_run.stdout, node_run.stderr)
        # Source checkout remained untouched.
        assert git(p.repo, "rev-parse", "HEAD") == p.base

        # 4) `project.brief` `local_delivery_summary` lists all 4 commits and generates working integration commands.
        brief_done = p.read("project.brief")
        assert brief_done["project_summary"]["local_delivery_complete"] is True, brief_done["project_summary"]
        lds = brief_done["local_delivery_summary"]
        assert isinstance(lds, dict), brief_done
        listed_shas = {entry["commit"].lower() for entry in lds["verified_commits"]}
        expected_all_shas = {test_sha.lower(), core_sha.lower(), server_sha.lower(), ui_sha.lower()}
        assert expected_all_shas <= listed_shas, (expected_all_shas, lds["verified_commits"])

        cmds = lds["recommended_integration_commands"]
        assert isinstance(cmds, list) and len(cmds) >= 1, lds
        integ_wt = tmp_path / "verify-integration-wt"
        git(p.repo, "worktree", "add", "-b", "verify-integration", str(integ_wt), p.base)
        try:
            for raw_cmd in cmds:
                tokens = shlex.split(raw_cmd)
                assert tokens[:2] == ["git", "cherry-pick"], f"Unexpected integration command: {raw_cmd!r}"
                proc = subprocess.run(
                    [
                        "git", "-C", str(integ_wt),
                        "-c", "user.name=CoCo Integration Test",
                        "-c", "user.email=integ@example.test",
                        *tokens[1:],
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                assert proc.returncode == 0, (raw_cmd, proc.stdout, proc.stderr)
            integ_tree = git(integ_wt, "rev-parse", "HEAD^{tree}")
            assert integ_tree == result["combined_tree"], (integ_tree, result["combined_tree"])
            integ_node = subprocess.run(
                [shutil.which("node") or "node", "--test", "tests/app.test.mjs"],
                cwd=str(integ_wt),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            assert integ_node.returncode == 0, (integ_node.stdout, integ_node.stderr)
        finally:
            subprocess.run(["git", "-C", str(p.repo), "worktree", "remove", "--force", str(integ_wt)], check=False)
    finally:
        harness.controller.close()


def test_r39_selective_single_module_retry_and_reverify_on_non_first_develop(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-r39-retry")
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_THREE_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server", "dev-ui"])

        # `dev-core` (index 0) and `dev-ui` (index 2) are valid; ONLY `dev-server` (index 1) has a bug.
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_BUGGY})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        failed = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server", "dev-ui"],
            wall_seconds=30,
        )
        assert failed["status"] == "FAILED", failed
        assert failed["failure_class"] == "VERIFICATION_TESTS_FAILED", failed
        assert failed["closed_task_ids"] == [], failed
        for tid in ("t-test", "dev-core", "dev-server", "dev-ui"):
            assert p.get(tid)["state"] == "OUTPUT_READY", tid

        # `project.brief` recognizes failed verification and surfaces RETRY_FAILED_VERIFICATION.
        brief_failed = p.read("project.brief")
        assert "RETRY_FAILED_VERIFICATION" in _action_codes(brief_failed), brief_failed["next_actions"]

        # Retry ONLY `dev-server` (non-first index in `develop_task_ids`), leaving `dev-core`, `dev-ui`, `t-test` untouched.
        srv_rec = p.get("dev-server")
        p.write(
            "task.retry",
            task_id="dev-server",
            expected_revision=srv_rec["revision"],
            reason="Fix broken status/subtotal calculation in src/server/router.mjs",
        )
        assert p.get("dev-server")["state"] == "READY"
        assert p.get("dev-core")["state"] == "OUTPUT_READY"
        assert p.get("dev-ui")["state"] == "OUTPUT_READY"
        assert p.get("t-test")["state"] == "OUTPUT_READY"

        # Retry dispatch context for `dev-server` carries `retry_context.failed_verification`.
        retry_attempt = p.dispatch("dev-server")
        ctx = json.loads(p.read("object.get", object_ref=retry_attempt["context_ref"])["content"])
        fv = (ctx.get("retry_context") or {}).get("failed_verification")
        assert isinstance(fv, dict), ctx
        assert fv["verification_id"] == failed["verification_id"], fv
        assert fv["failure_class"] == "VERIFICATION_TESTS_FAILED", fv
        assert (fv.get("failure_excerpt") or "").strip(), fv

        # Complete retry attempt with fixed `src/server/router.mjs` (no re-work on core/ui/test).
        begun = p.write(
            "subagent.begin",
            attempt_id=retry_attempt["attempt_id"],
            expected_revision=retry_attempt["revision"],
            ticket=retry_attempt["ticket"],
            plan_digest=retry_attempt["plan_digest"],
        )
        running = p.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m12-retry:dev-server:{begun['attempt_id']}",
        )
        srv_after = p.get("dev-server")
        fixed_sha = commit_files(Path(srv_after["workspace"]), {"src/server/router.mjs": NODE_SERVER_GOOD})
        p.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=srv_after["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": p.scope,
                "task_id": "dev-server",
                "task_revision": srv_after["task_revision"],
                "task_brief_digest": srv_after["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": p.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "git_commit", "ref": fixed_sha}],
            },
        )

        # Re-verify all 3 modules together -> PASSED and all 4 tasks closed to DONE.
        passed = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server", "dev-ui"],
            wall_seconds=30,
        )
        assert passed["status"] == "PASSED", passed
        assert passed["delivery_outcome"] == "completed_local", passed
        assert set(passed["closed_task_ids"]) == {"t-test", "dev-core", "dev-server", "dev-ui"}, passed
        for tid in ("t-test", "dev-core", "dev-server", "dev-ui"):
            assert p.get(tid)["state"] == "DONE", tid
    finally:
        harness.controller.close()


def test_r39_overlapping_develop_owned_paths_rejected_and_partial_done_hotfix_composition(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-server", owned_paths=["src/server"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-r39-overlap", tasks=tasks)
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_TWO_WAY_TEST})
        oracle_v1 = p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_GOOD})

        r1 = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server"],
            wall_seconds=30,
        )
        assert r1["status"] == "PASSED" and r1["delivery_outcome"] == "completed_local", r1
        assert p.get("dev-core")["state"] == "DONE"
        assert p.get("dev-server")["state"] == "DONE"

        # Add same-spec hotfix task overlapping `dev-core`'s `src/core` ownership (allowed because `dev-core` is DONE).
        p.apply_change(
            change_id="core-hotfix-1",
            new_tasks=[
                {
                    "task_id": "dev-core-hotfix",
                    "role": "develop",
                    "kind": "change",
                    "goal": "Hotfix negative quantity guard in src/core/calc.mjs",
                    "owned_paths": ["src/core"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
        )
        p.write(
            "oracle.bind",
            oracle_id="oracle-v1",
            expected_revision=oracle_v1["revision"],
            target_task_ids=["dev-core-hotfix"],
        )
        hotfix_sha, _ = p.produce_git(
            "dev-core-hotfix",
            {"src/core/calc.mjs": NODE_CORE_HOTFIX},
            workspace_prepare={"branch": "coco/dev-core-hotfix", "base_commit": p.base},
        )

        # 1) Combining two Develop tasks with overlapping `owned_paths` (`src/core` vs `src/core`) -> WRITE_SCOPE_CONFLICT.
        with pytest.raises(DeliveryError) as overlap_err:
            p.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_ids=["dev-core", "dev-core-hotfix"],
                wall_seconds=30,
            )
        assert overlap_err.value.code == "WRITE_SCOPE_CONFLICT", overlap_err.value.as_dict()
        assert p.get("dev-core-hotfix")["state"] == "OUTPUT_READY"

        # 2) Combining disjoint `DONE` (`dev-server`) + `OUTPUT_READY` (`dev-core-hotfix`) succeeds and closes only the hotfix!
        r2 = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-server", "dev-core-hotfix"],
            wall_seconds=30,
        )
        assert r2["status"] == "PASSED", r2
        assert r2["delivery_outcome"] == "completed_local", r2
        assert r2["develop_task_ids"] == ["dev-server", "dev-core-hotfix"], r2
        assert r2["develop_commits"][-1] == hotfix_sha, r2
        assert r2["closed_task_ids"] == ["dev-core-hotfix"], r2
        assert p.get("dev-core-hotfix")["state"] == "DONE"
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R40: task.batch_dispatch, wave_terminal, candidate.freeze_local
# =============================================================================


def test_r40_task_batch_dispatch_capacity_disjoint_branches_and_brief_action(tmp_path):
    # Part 1: Contract discovery, `BATCH_DISPATCH_TASKS` recommendation, `max_tasks` cap,
    #         disjoint branches aligned to frozen Oracle Test base commit, and idempotency.
    root_a = tmp_path / "case-a"
    root_a.mkdir()
    harness_a = ControllerFixture(root_a)
    try:
        p = _MultiNodeDelivery(harness_a, tmp_path / "repo-a", scope="m12-r40-batch", max_concurrent=4)

        all_cmds = p.call("command.list", {"scope_id": "authority"})
        assert "task.batch_dispatch" in {entry["command"] for entry in all_cmds["commands"]}
        batch_contract = p.call("command.contract", {"scope_id": "authority", "command": "task.batch_dispatch"})
        assert set(batch_contract["required_fields"]) == {"scope_id", "request_id", "config_groups"}, batch_contract
        assert {
            "run_id",
            "task_ids",
            "base_commit",
            "max_tasks",
            "constraints",
            "max_attempts_per_candidate",
            "max_total_attempts",
        } <= set(batch_contract["optional_fields"]), batch_contract

        # Complete `t-test` and freeze `oracle-v1` so all 3 Develop tasks become eligible READY together.
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_THREE_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server", "dev-ui"])

        brief_ready = p.read("project.brief")
        codes = _action_codes(brief_ready)
        assert "BATCH_DISPATCH_TASKS" in codes, brief_ready["next_actions"]
        assert codes[0] == "BATCH_DISPATCH_TASKS", (
            f"Expected BATCH_DISPATCH_TASKS prioritized first when >=2 tasks ready, got: {codes!r}"
        )
        _, batch_cmd, batch_payload = _find_action(brief_ready, "BATCH_DISPATCH_TASKS")
        assert batch_cmd == "task.batch_dispatch", (batch_cmd, batch_payload)
        assert batch_payload["scope_id"] == p.scope
        assert batch_payload["config_groups"] == ["g"]

        # Dispatch with `max_tasks=2` -> dispatches 2, skips 1, prepares disjoint branches on `p.base`.
        cursor_before = brief_ready["project_summary"]["latest_cursor"]
        req_id = "batch-dispatch-cap-2"
        first_call = p.call(
            "task.batch_dispatch",
            {"scope_id": p.scope, "request_id": req_id, "config_groups": ["g"], "max_tasks": 2},
        )
        res = first_call["result"]
        assert res["dispatched_count"] == 2, res
        assert isinstance(res.get("dispatched"), list) and len(res["dispatched"]) == 2, res
        assert isinstance(res.get("skipped"), list) and len(res["skipped"]) == 1, res
        assert isinstance(res.get("latest_cursor"), int) and res["latest_cursor"] > cursor_before, res

        dispatched_ids = [item["task_id"] for item in res["dispatched"]]
        assert len(set(dispatched_ids)) == 2 and set(dispatched_ids) < {"dev-core", "dev-server", "dev-ui"}
        branches = set()
        for tid in dispatched_ids:
            rec = p.get(tid)
            assert rec.get("worktree_base_commit") == p.base, (tid, rec)
            assert rec.get("worktree_branch"), (tid, rec)
            assert f"coco/{tid}" in rec["worktree_branch"], (tid, rec)
            branches.add(rec["worktree_branch"])
        assert len(branches) == 2, branches

        # Idempotent replay with the same `request_id` does NOT duplicate attempts.
        replay = p.call(
            "task.batch_dispatch",
            {"scope_id": p.scope, "request_id": req_id, "config_groups": ["g"], "max_tasks": 2},
        )
        assert replay["result"]["dispatched_count"] == 2, replay

        # With >=2 open attempts and 1 remaining ready task, dispatch the remaining 1 via explicit `task_ids`.
        remaining_id = next(iter({"dev-core", "dev-server", "dev-ui"} - set(dispatched_ids)))
        res2 = p.write("task.batch_dispatch", config_groups=["g"], task_ids=[remaining_id])
        assert res2["dispatched_count"] == 1, res2
        assert [item["task_id"] for item in res2["dispatched"]] == [remaining_id], res2
        assert p.get(remaining_id)["worktree_base_commit"] == p.base

        # Now 3 open attempts exist and 0 eligible ready tasks remain -> `WAIT_FOR_TASKS` emits `wait_for="wave_terminal"`.
        brief_inflight = p.read("project.brief")
        _, wait_cmd, wait_payload = _find_action(brief_inflight, "WAIT_FOR_TASKS")
        assert wait_cmd == "project.wait", (wait_cmd, wait_payload)
        assert wait_payload["wait_for"] == "wave_terminal", wait_payload
        assert wait_payload["include_brief"] is True, wait_payload
    finally:
        harness_a.controller.close()

    # Part 2: Group `available_for_admission` capacity cap respected even when `max_tasks` is omitted.
    root_b = tmp_path / "case-b"
    root_b.mkdir()
    harness_b = ControllerFixture(root_b)
    try:
        p2 = _MultiNodeDelivery(harness_b, tmp_path / "repo-b", scope="m12-r40-cap", max_concurrent=2)
        p2.produce_git("t-test", {"tests/app.test.mjs": NODE_THREE_WAY_TEST})
        p2.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server", "dev-ui"])

        # 3 eligible ready tasks, group capacity = 2 -> dispatches exactly 2 and skips 1.
        cap_res = p2.write("task.batch_dispatch", config_groups=["g"])
        assert cap_res["dispatched_count"] == 2, cap_res
        assert len(cap_res["dispatched"]) == 2, cap_res
        assert len(cap_res["skipped"]) == 1, cap_res
    finally:
        harness_b.controller.close()


def test_r40_project_wait_wave_terminal_staggered_workers_and_contract_compat(tmp_path):
    # 1) Exact M3 R8 `project.wait` `optional_fields` preservation (NO new keys added!).
    contract_root = tmp_path / "contract-check"
    contract_root.mkdir()
    harness = ControllerFixture(contract_root)
    try:
        harness.ready_project("alpha")
        wait_contract = harness.query("command.contract", "authority", caller=harness.operator, command="project.wait")
        assert set(wait_contract["required_fields"]) == {"scope_id"}, wait_contract
        assert set(wait_contract["optional_fields"]) == M3_R8_WAIT_OPTIONAL_FIELDS, wait_contract

        # Combining `wait_for="wave_terminal"` with `ack_consumed=True` rejected with INPUT_INVALID.
        harness.write("session.bind", "alpha", session_id="wave-sess", harness="fixture", capabilities={})
        with pytest.raises(DeliveryError) as bad_ack:
            harness.query(
                "project.wait",
                "alpha",
                session_id="wave-sess",
                ack_consumed=True,
                wait_for="wave_terminal",
                timeout_seconds=0,
            )
        assert bad_ack.value.code == "INPUT_INVALID", bad_ack.value.as_dict()
    finally:
        harness.controller.close()

    # 2) Real `LocalDelivery` daemon test with 2 staggered gated CLI workers.
    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps({"g": {"maxConcurrent": 4, "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}}}),
        encoding="utf-8",
    )
    gate_1 = tmp_path / "release-w1.flag"
    gate_2 = tmp_path / "release-w2.flag"

    def make_gated_script(gate_path: Path, label: str) -> str:
        return (
            "import pathlib, time\n"
            f"p = pathlib.Path({str(gate_path)!r})\n"
            "deadline = time.monotonic() + 15.0\n"
            "while not p.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.03)\n"
            f"print({label!r})\n"
        )

    with TemporaryDirectory(prefix="cc-m12-wave-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            commit_files(repo, {"README.md": "wave test\n"})

            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-wave",
                observation={"signal": "HOST_EXPOSED", "source": "m12-wave", "harness": "fixture"},
            )
            daemon.cli(
                "project.register",
                scope_id="wave",
                request_id="reg-wave",
                expected_absent=True,
                repository_id="local-wave",
                name="Wave Terminal Test",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="wave",
                request_id="base-wave",
                expected_revision=0,
                baseline={"requirements": ["COCO-BETA-R40"]},
                raw_message="Approve wave terminal baseline.",
                actor_id="owner",
            )
            baseline_ref = daemon.cli("project.status", scope_id="wave")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="wave",
                request_id="plan-wave",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=[
                    task("w1", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                    task("w2", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="wave", request_id="start-wave", expected_revision=0)

            d1 = daemon.cli(
                "task.dispatch",
                scope_id="wave",
                request_id="disp-w1",
                task_id="w1",
                expected_revision=1,
                config_groups=["g"],
                invocation={
                    "mode": "cli",
                    "adapter": "stdio_file",
                    "harness_family": "stdio",
                    "command": [sys.executable, "-c", make_gated_script(gate_1, "w1-done")],
                },
            )["result"]
            d2 = daemon.cli(
                "task.dispatch",
                scope_id="wave",
                request_id="disp-w2",
                task_id="w2",
                expected_revision=1,
                config_groups=["g"],
                invocation={
                    "mode": "cli",
                    "adapter": "stdio_file",
                    "harness_family": "stdio",
                    "command": [sys.executable, "-c", make_gated_script(gate_2, "w2-done")],
                },
            )["result"]

            # Wait until BOTH workers are RUNNING.
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                s1 = daemon.cli("subagent.status", scope_id="wave", attempt_id=d1["attempt_id"])["state"]
                s2 = daemon.cli("subagent.status", scope_id="wave", attempt_id=d2["attempt_id"])["state"]
                if s1 == "RUNNING" and s2 == "RUNNING":
                    break
                time.sleep(0.05)
            assert s1 == "RUNNING" and s2 == "RUNNING", (s1, s2)

            # `project.brief` emits `WAIT_FOR_TASKS` with `wait_for="wave_terminal"` when >=2 attempts are open.
            brief_running = daemon.cli("project.brief", scope_id="wave")
            _, wait_cmd, wait_payload = _find_action(brief_running, "WAIT_FOR_TASKS")
            assert wait_cmd == "project.wait", (wait_cmd, wait_payload)
            assert wait_payload["wait_for"] == "wave_terminal", wait_payload
            assert wait_payload["include_brief"] is True, wait_payload
            cursor = brief_running["project_summary"]["latest_cursor"]

            async def exercise():
                pending = asyncio.create_task(
                    ipc_request(
                        "project.wait",
                        {
                            "scope_id": "wave",
                            "after_cursor": cursor,
                            "wait_for": "wave_terminal",
                            "include_brief": True,
                            "timeout_seconds": 15,
                        },
                        home=daemon.home,
                    )
                )
                try:
                    await asyncio.sleep(0.15)
                    assert not pending.done(), "wave_terminal returned prematurely while both workers running"

                    # Release ONLY worker #1 and confirm its terminal state is durably recorded.
                    gate_1.write_text("go\n", encoding="utf-8")
                    w1_deadline = time.monotonic() + 6.0
                    while time.monotonic() < w1_deadline:
                        st1 = await ipc_request(
                            "subagent.status",
                            {"scope_id": "wave", "attempt_id": d1["attempt_id"]},
                            home=daemon.home,
                        )
                        if st1["state"] == "SUCCEEDED" and st1.get("terminal_confirmed") is True:
                            break
                        await asyncio.sleep(0.04)
                    assert st1["state"] == "SUCCEEDED" and st1.get("terminal_confirmed") is True, st1

                    # Wait ~0.35s (> daemon 0.25s poll interval): `wave_terminal` MUST NOT wake while w2 is still running!
                    await asyncio.sleep(0.35)
                    assert not pending.done(), (
                        "project.wait(wait_for='wave_terminal') woke up prematurely when only 1 of 2 workers finished!"
                    )

                    # Release worker #2 -> wave reaches idle -> wakes ONCE with BOTH terminal events + inline brief.
                    gate_2.write_text("go\n", encoding="utf-8")
                    return await asyncio.wait_for(pending, timeout=6.0)
                finally:
                    gate_1.write_text("cleanup\n", encoding="utf-8")
                    gate_2.write_text("cleanup\n", encoding="utf-8")
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

            result = asyncio.run(exercise())
            assert result["matched"] is True, result
            assert result["idle"] is True, result
            assert result["timed_out"] is False, result
            assert result["events"], result
            returned_kinds = {event["kind"] for event in result["events"]}
            assert returned_kinds <= TERMINAL_WAIT_EVENTS, returned_kinds
            seen_tasks = {event["data"].get("task_id") for event in result["events"] if isinstance(event.get("data"), dict)}
            assert {"w1", "w2"} <= seen_tasks, (seen_tasks, result["events"])

            brief = result.get("brief")
            assert isinstance(brief, dict), result
            assert brief["project_summary"]["latest_cursor"] >= result["next_cursor"], brief["project_summary"]
            states = {row["task_id"]: row["state"] for row in brief["tasks"]}
            assert states == {"w1": "OUTPUT_READY", "w2": "OUTPUT_READY"}, states

            # Already idle -> immediate return (< 1.0s) with `idle=True`, `matched=False`, `timed_out=False`.
            idle_started = time.monotonic()
            idle_res = asyncio.run(
                ipc_request(
                    "project.wait",
                    {
                        "scope_id": "wave",
                        "after_cursor": brief["project_summary"]["latest_cursor"],
                        "wait_for": "wave_terminal",
                        "timeout_seconds": 30,
                    },
                    home=daemon.home,
                )
            )
            assert time.monotonic() - idle_started < 1.0, idle_res
            assert idle_res["idle"] is True and idle_res["matched"] is False and idle_res["timed_out"] is False, idle_res
        finally:
            gate_1.write_text("cleanup\n", encoding="utf-8")
            gate_2.write_text("cleanup\n", encoding="utf-8")
            daemon.close()


def test_r40_candidate_freeze_local_gates_immutability_and_brief_lifecycle(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-server", owned_paths=["src/server"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        # Explicitly non-numeric `repository_id` (zero GitHub dependency).
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo",
            scope="m12-r40-cand",
            tasks=tasks,
            repo_id="local-non-numeric-repo",
        )

        # 1) Command discovery & contract.
        cand_cmds = p.call("command.list", {"scope_id": "authority", "category": "candidate"})
        assert "candidate.freeze_local" in {entry["command"] for entry in cand_cmds["commands"]}, cand_cmds
        contract = p.call("command.contract", {"scope_id": "authority", "command": "candidate.freeze_local"})
        assert set(contract["required_fields"]) == {"scope_id", "request_id", "candidate_id"}, contract
        assert {"run_id", "verification_id", "bundle_sha256", "notes"} <= set(contract["optional_fields"]), contract

        # 2) Rejects incomplete phase before verification passes -> CANDIDATE_PHASE_INCOMPLETE.
        with pytest.raises(DeliveryError) as inc_err:
            p.write("candidate.freeze_local", candidate_id="cand-early")
        assert inc_err.value.code == "CANDIDATE_PHASE_INCOMPLETE", inc_err.value.as_dict()

        # Complete local delivery so all active tasks are DONE (`completion_tier == "local"`).
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_TWO_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_GOOD})
        ver = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server"],
            wall_seconds=30,
        )
        assert ver["status"] == "PASSED" and ver["delivery_outcome"] == "completed_local", ver

        # 3) Rejects invalid `bundle_sha256`, untrimmed/blank `candidate_id`, and unauthorized callers.
        for bad_sha in ("not-a-sha", "a" * 63, "g" * 64, ""):
            with pytest.raises(DeliveryError) as sha_err:
                p.write("candidate.freeze_local", candidate_id="cand-bad-sha", bundle_sha256=bad_sha)
            assert sha_err.value.code == "INPUT_INVALID", (bad_sha, sha_err.value.as_dict())

        for bad_cid in ("   ", " cand-padded "):
            with pytest.raises(DeliveryError) as cid_err:
                p.write("candidate.freeze_local", candidate_id=bad_cid)
            assert cid_err.value.code == "INPUT_INVALID", (bad_cid, cid_err.value.as_dict())

        for bad_caller in (
            Caller("worker-dev", "develop", p.scope, task_id="dev-core", delegated=False),
            Caller("delegated-leader", "leader", p.scope, task_id="dev-core", delegated=True),
        ):
            with pytest.raises(DeliveryError) as perm_err:
                p.write("candidate.freeze_local", caller=bad_caller, candidate_id="cand-unauth")
            assert perm_err.value.code == "PERMISSION_REQUIRED", (bad_caller, perm_err.value.as_dict())

        # 4) `project.brief` exposes `local_candidates` (empty) and emits `FREEZE_LOCAL_CANDIDATE`.
        brief_before = p.read("project.brief")
        assert brief_before.get("local_candidates") == [], brief_before
        _, freeze_cmd, freeze_payload = _find_action(brief_before, "FREEZE_LOCAL_CANDIDATE")
        assert freeze_cmd == "candidate.freeze_local", (freeze_cmd, freeze_payload)
        assert freeze_payload["scope_id"] == p.scope

        # 5) Freeze immutable local candidate with valid 64-hex `bundle_sha256`.
        valid_bundle_sha = "0123456789abcdef" * 4
        freeze_req_id = "freeze-local-cand-1"
        frozen = p.call(
            "candidate.freeze_local",
            {
                "scope_id": p.scope,
                "request_id": freeze_req_id,
                "candidate_id": "cand-local-v1",
                "verification_id": ver["verification_id"],
                "bundle_sha256": valid_bundle_sha,
                "notes": "Beta 9 local candidate verified cleanly",
            },
        )["result"]
        assert frozen["candidate_id"] == "cand-local-v1", frozen
        assert frozen["verification_id"] == ver["verification_id"], frozen
        assert frozen["combined_tree"] == ver["combined_tree"], frozen
        assert frozen["bundle_sha256"] == valid_bundle_sha, frozen

        # Durable `candidate.frozen_local` event emitted.
        events = p.read("events.read", cursor=0, limit=500)
        assert any(evt["kind"] == "candidate.frozen_local" for evt in events), [e["kind"] for e in events]

        # Immutability: new `request_id` cannot overwrite existing `candidate_id`, while same `request_id` replays.
        with pytest.raises(DeliveryError) as dup_err:
            p.write("candidate.freeze_local", candidate_id="cand-local-v1", notes="Attempt overwrite")
        assert dup_err.value.code == "STATE_CONFLICT", dup_err.value.as_dict()
        replayed = p.call(
            "candidate.freeze_local",
            {
                "scope_id": p.scope,
                "request_id": freeze_req_id,
                "candidate_id": "cand-local-v1",
                "verification_id": ver["verification_id"],
                "bundle_sha256": valid_bundle_sha,
                "notes": "Beta 9 local candidate verified cleanly",
            },
        )["result"]
        assert replayed == frozen

        # 6) `project.brief` now exposes `local_candidates` and clears `FREEZE_LOCAL_CANDIDATE`.
        brief_after = p.read("project.brief")
        cands = brief_after.get("local_candidates") or []
        assert len(cands) == 1 and cands[0]["candidate_id"] == "cand-local-v1", cands
        assert "FREEZE_LOCAL_CANDIDATE" not in _action_codes(brief_after), brief_after["next_actions"]

        # 7) Adding a new uncompleted task makes phase incomplete again -> CANDIDATE_PHASE_INCOMPLETE.
        p.apply_change(
            change_id="round-2-add",
            new_tasks=[
                {
                    "task_id": "dev-extra",
                    "role": "develop",
                    "kind": "change",
                    "goal": "Extra feature not yet completed",
                    "owned_paths": ["public"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
        )
        with pytest.raises(DeliveryError) as incomplete_r2:
            p.write("candidate.freeze_local", candidate_id="cand-local-v2")
        assert incomplete_r2.value.code == "CANDIDATE_PHASE_INCOMPLETE", incomplete_r2.value.as_dict()
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R41: coco-architect, oracle.apply_decomposition, oracle.bind(test)
# =============================================================================


def test_r41_coco_architect_entrypoint_extract_validate_and_cli_offline_checks(tmp_path):
    # 1) `pyproject.toml` registers `coco-architect = "controller.architect:main"`.
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = (pyproject.get("project") or {}).get("scripts") or {}
    assert scripts.get("coco-architect") == "controller.architect:main", scripts

    # 2) `controller.architect.extract_and_validate_workpacks` parses raw JSON & fenced Markdown.
    architect = importlib.import_module("controller.architect")
    extract_and_validate = architect.extract_and_validate_workpacks

    valid_payload = _sample_workpacks_payload()
    raw_parsed = extract_and_validate(json.dumps(valid_payload))
    assert len(raw_parsed["tasks"]) == 4, raw_parsed
    assert len(raw_parsed["intent_decisions"]) == 2, raw_parsed
    assert len(raw_parsed["acceptance_checks"]) == 3, raw_parsed
    by_id = {entry["task_id"]: entry for entry in raw_parsed["tasks"]}
    assert by_id["t-dev-core"]["resource_policy"]["constraints"]["effort"] in ("high", ["high"]), by_id["t-dev-core"]
    assert by_id["t-dev-ui"]["resource_policy"]["constraints"]["effort"] in ("medium", ["medium"]), by_id["t-dev-ui"]

    md_text = _render_workpacks_markdown(valid_payload)
    md_parsed = extract_and_validate(md_text)
    assert [entry["task_id"] for entry in md_parsed["tasks"]] == [
        "t-test",
        "t-dev-core",
        "t-dev-server",
        "t-dev-ui",
    ], md_parsed

    # 3) Negative rejections (`INPUT_INVALID` / `WRITE_SCOPE_CONFLICT` / `ARCHITECT_OUTPUT_INVALID`).
    allowed_invalid_codes = {"INPUT_INVALID", "WRITE_SCOPE_CONFLICT", "ARCHITECT_OUTPUT_INVALID"}

    # Missing `intent_decisions`.
    no_intent = deepcopy(valid_payload)
    del no_intent["intent_decisions"]
    with pytest.raises(DeliveryError) as e_no_intent:
        extract_and_validate(json.dumps(no_intent))
    assert e_no_intent.value.code in allowed_invalid_codes, e_no_intent.value.as_dict()

    # Empty `acceptance_checks`.
    no_checks = deepcopy(valid_payload)
    no_checks["acceptance_checks"] = []
    with pytest.raises(DeliveryError) as e_no_checks:
        extract_and_validate(json.dumps(no_checks))
    assert e_no_checks.value.code in allowed_invalid_codes, e_no_checks.value.as_dict()

    # Overlapping `owned_paths` (`src/core` vs `src/core/sub`).
    overlap = deepcopy(valid_payload)
    overlap["tasks"][2]["owned_paths"] = ["src/core/sub"]
    with pytest.raises(DeliveryError) as e_overlap:
        extract_and_validate(json.dumps(overlap))
    assert e_overlap.value.code in allowed_invalid_codes, e_overlap.value.as_dict()

    # Path traversal (`..`) in `owned_paths`.
    traversal = deepcopy(valid_payload)
    traversal["tasks"][1]["owned_paths"] = ["../escape"]
    with pytest.raises(DeliveryError) as e_traversal:
        extract_and_validate(json.dumps(traversal))
    assert e_traversal.value.code in allowed_invalid_codes, e_traversal.value.as_dict()

    # Zero verification Test tasks.
    zero_tests = deepcopy(valid_payload)
    zero_tests["tasks"] = [entry for entry in zero_tests["tasks"] if entry["role"] != "test"]
    with pytest.raises(DeliveryError) as e_zero_test:
        extract_and_validate(json.dumps(zero_tests))
    assert e_zero_test.value.code in allowed_invalid_codes, e_zero_test.value.as_dict()

    # Two verification Test tasks (!= 1).
    two_tests = deepcopy(valid_payload)
    two_tests["tasks"].append({
        "task_id": "t-test-extra",
        "role": "test",
        "kind": "verification",
        "goal": "Duplicate verification task",
        "owned_paths": ["tests_extra"],
        "dependencies": [],
        "deliver_to": "local",
    })
    with pytest.raises(DeliveryError) as e_two_tests:
        extract_and_validate(json.dumps(two_tests))
    assert e_two_tests.value.code in allowed_invalid_codes, e_two_tests.value.as_dict()

    # 4) Offline CLI `coco-architect validate --file <path>` positive & negative checks.
    valid_md_file = tmp_path / "blueprint.md"
    valid_md_file.write_text(md_text, encoding="utf-8")
    bad_json_file = tmp_path / "invalid-workpacks.json"
    bad_json_file.write_text(json.dumps(overlap), encoding="utf-8")

    env = _worktree_env()
    ok_proc = subprocess.run(
        [sys.executable, "-m", "controller.architect", "validate", "--file", str(valid_md_file)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert ok_proc.returncode == 0, (ok_proc.stdout, ok_proc.stderr)
    ok_data = _parse_json_output(ok_proc, "coco-architect")
    assert ok_data.get("ok") is True, ok_data
    assert ok_data.get("disjoint_paths_verified") is True, ok_data

    bad_proc = subprocess.run(
        [sys.executable, "-m", "controller.architect", "validate", "--file", str(bad_json_file)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert bad_proc.returncode != 0, (bad_proc.stdout, bad_proc.stderr)
    bad_data = _parse_json_output(bad_proc, "coco-architect")
    assert bad_data.get("ok") is not True, bad_data
    assert _error_code_from_json(bad_data) in allowed_invalid_codes, bad_data


def test_r41_oracle_apply_decomposition_atomic_flow_tiered_policy_and_negative_gates(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        # Seed 1-task plan with `t-oracle` (`role="test", kind="analysis", owned_paths=[]`) + tiered resource pool.
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo",
            scope="m12-r41-decomp",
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

        # 1) Command discovery & contract.
        oracle_cmds = p.call("command.list", {"scope_id": "authority", "category": "oracle"})
        assert "oracle.apply_decomposition" in {entry["command"] for entry in oracle_cmds["commands"]}, oracle_cmds
        contract = p.call("command.contract", {"scope_id": "authority", "command": "oracle.apply_decomposition"})
        assert set(contract["required_fields"]) == {
            "scope_id",
            "request_id",
            "task_id",
            "expected_revision",
            "author_attempt_id",
            "oracle_id",
            "content_ref",
            "review_ref",
            "actor_id",
            "raw_message",
        }, contract
        assert {"run_id", "workpacks"} <= set(contract["optional_fields"]), contract

        # 2) `t-oracle` submits Markdown containing `coco-workpacks` block.
        wp = _sample_workpacks_payload()
        content_ref, _ = p.produce_object("t-oracle", _render_workpacks_markdown(wp))
        author = p.get("t-oracle")
        review_ref = p.object("Leader reviewed architect blueprint and 4-way workpacks.")

        # 3) Negative checks fail closed with ZERO partial state mutation.
        for bad_caller in (
            Caller("worker-test", "test", p.scope, task_id="t-oracle", delegated=False),
            Caller("delegated-leader", "leader", p.scope, task_id="t-oracle", delegated=True),
        ):
            with pytest.raises(DeliveryError) as perm_err:
                p.write(
                    "oracle.apply_decomposition",
                    caller=bad_caller,
                    task_id="t-oracle",
                    expected_revision=author["task_revision"],
                    author_attempt_id=author["current_attempt_id"],
                    oracle_id="oracle-v1",
                    content_ref=content_ref,
                    review_ref=review_ref,
                    actor_id="owner",
                    raw_message="Unauthorized attempt",
                )
            assert perm_err.value.code == "PERMISSION_REQUIRED", perm_err.value.as_dict()

        overlapping_wp = deepcopy(wp)
        overlapping_wp["tasks"][2]["owned_paths"] = ["src/core/sub"]
        with pytest.raises(DeliveryError) as bad_wp_err:
            p.write(
                "oracle.apply_decomposition",
                task_id="t-oracle",
                expected_revision=author["task_revision"],
                author_attempt_id=author["current_attempt_id"],
                oracle_id="oracle-v1",
                content_ref=content_ref,
                review_ref=review_ref,
                actor_id="owner",
                raw_message="Attempt overlapping decomposition",
                workpacks=overlapping_wp,
            )
        assert bad_wp_err.value.code in {"WRITE_SCOPE_CONFLICT", "INPUT_INVALID", "ARCHITECT_OUTPUT_INVALID"}, (
            bad_wp_err.value.as_dict()
        )
        # Atomicity check: `t-oracle` still OUTPUT_READY, no oracle created, no child tasks added.
        assert p.get("t-oracle")["state"] == "OUTPUT_READY"
        assert len(p.read("project.status")["tasks"]) == 1

        # 4) Execute single atomic `oracle.apply_decomposition` (parsing Markdown from `content_ref`).
        p.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            oracle_id="oracle-v1",
            content_ref=content_ref,
            review_ref=review_ref,
            actor_id="owner",
            raw_message="Approve decomposed 4-way parallel delivery workpacks.",
        )

        # (a) `t-oracle` is DONE (`completed_local`).
        oracle_task = p.get("t-oracle")
        assert oracle_task["state"] == "DONE", oracle_task
        assert oracle_task["completion_tier"] == "local", oracle_task
        assert oracle_task["delivery_outcome"] == "completed_local", oracle_task

        # (b) `oracle-v1` is frozen with `intent_decisions`, `acceptance_checks`, and all 4 child task IDs.
        brief_details = p.read("project.brief", include_details=True)
        oracles_by_id = {row["oracle_id"]: row for row in brief_details["details"]["oracles"]}
        assert "oracle-v1" in oracles_by_id, oracles_by_id
        o1 = oracles_by_id["oracle-v1"]
        assert o1["state"] == "frozen", o1
        assert o1["review"]["outcome"] == "accepted", o1
        assert o1["intent_decisions"] == wp["intent_decisions"], o1
        assert o1["acceptance_checks"] == wp["acceptance_checks"], o1
        assert {"t-test", "t-dev-core", "t-dev-server", "t-dev-ui"} <= set(o1["task_ids"]), o1

        # (c) All 4 new tasks added in READY state, pre-bound to `oracle-v1`, with tiered `resource_policy`.
        expected_efforts = {
            "t-test": "high",
            "t-dev-core": "high",
            "t-dev-server": "high",
            "t-dev-ui": "medium",
        }
        for tid, expected_effort in expected_efforts.items():
            rec = p.get(tid)
            assert rec["state"] == "READY", (tid, rec)
            assert rec["oracle_ref"] == "oracle-v1", (tid, rec)
            assert rec["deliver_to"] == "local", (tid, rec)
            effort = ((rec.get("resource_policy") or {}).get("constraints") or {}).get("effort")
            assert effort in (expected_effort, [expected_effort]), (tid, rec.get("resource_policy"))

        # (d) Real Controller resource selection honors the preserved tiered `resource_policy.constraints.effort`!
        core_cands = p.read("resources.candidates", role="develop", config_groups=["g"], task_id="t-dev-core")
        ui_cands = p.read("resources.candidates", role="develop", config_groups=["g"], task_id="t-dev-ui")
        assert [c["entry"]["effort"] for c in core_cands["candidates"]] == ["high"], core_cands
        assert [c["entry"]["effort"] for c in ui_cands["candidates"]] == ["medium"], ui_cands

        # (e) `project.brief` now recommends `BATCH_DISPATCH_TASKS` for the 4 ready parallel tasks.
        assert "BATCH_DISPATCH_TASKS" in _action_codes(brief_details), brief_details["next_actions"]
    finally:
        harness.controller.close()


def test_r41_oracle_bind_accepts_pre_execution_verification_test_task(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-oracle", owned_paths=[])
            | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            task("t-test-v", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("t-test-planned", dependencies=["t-test-v"], owned_paths=["tests_e2e"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("t-analysis-other", owned_paths=[])
            | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-r41-bind-test", tasks=tasks)
        p.produce_object("t-oracle", "# Acceptance Oracle\n\nAll calculations must be exact.\n")
        oracle = p.register_oracle("t-oracle", oracle_id="oracle-v1", target_task_ids=["dev-core"])

        assert p.get("t-test-v")["state"] == "READY"
        assert p.get("t-test-planned")["state"] == "PLANNED"
        assert p.get("t-test-v").get("oracle_ref") is None
        assert p.get("t-test-planned").get("oracle_ref") is None

        # `oracle.bind` MUST accept pre-execution (`READY` and `PLANNED`) `role="test", kind="verification"` tasks!
        bound = p.write(
            "oracle.bind",
            oracle_id="oracle-v1",
            expected_revision=oracle["revision"],
            target_task_ids=["t-test-v", "t-test-planned"],
        )
        assert {"t-test-v", "t-test-planned"} <= set(bound["task_ids"]), bound
        assert p.get("t-test-v")["oracle_ref"] == "oracle-v1"
        assert p.get("t-test-planned")["oracle_ref"] == "oracle-v1"

        # Negative boundary: `role="test", kind="analysis"` is NOT a bindable verification target.
        with pytest.raises(DeliveryError) as analysis_err:
            p.write(
                "oracle.bind",
                oracle_id="oracle-v1",
                expected_revision=bound["revision"],
                target_task_ids=["t-analysis-other"],
            )
        assert analysis_err.value.code in {"EVIDENCE_STALE", "STATE_CONFLICT", "INPUT_INVALID"}, (
            analysis_err.value.as_dict()
        )
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R42: Compact CLI/brief output & coco-ui-probe --viewports --audit
# =============================================================================


def test_r42_command_list_names_only_and_project_brief_compact(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-server", owned_paths=["src/server"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-r42-compact", tasks=tasks)

        # 1) `command.list` contract exposes optional boolean `names_only`.
        list_contract = p.call("command.contract", {"scope_id": "authority", "command": "command.list"})
        assert "names_only" in list_contract["optional_fields"], list_contract
        assert list_contract["fields"]["names_only"]["type"] == "boolean", list_contract["fields"]

        full_list = p.call("command.list", {"scope_id": "authority"})
        names_only = p.call("command.list", {"scope_id": "authority", "names_only": True})
        assert isinstance(names_only.get("commands"), list) and names_only["commands"], names_only
        assert all(isinstance(name, str) for name in names_only["commands"]), names_only
        assert {
            "project.brief",
            "verification.local",
            "task.batch_dispatch",
            "candidate.freeze_local",
            "oracle.apply_decomposition",
        } <= set(names_only["commands"]), names_only
        assert len(json.dumps(names_only)) < len(json.dumps(full_list)) * 0.25, (
            len(json.dumps(names_only)),
            len(json.dumps(full_list)),
        )

        # Category filter + `names_only=True`.
        oracle_names = p.call("command.list", {"scope_id": "authority", "category": "oracle", "names_only": True})
        assert all(isinstance(n, str) and n.startswith("oracle.") for n in oracle_names["commands"]), oracle_names
        assert {"oracle.register", "oracle.bind", "oracle.apply_decomposition"} <= set(oracle_names["commands"])

        # Non-boolean `names_only` fails closed with INPUT_INVALID.
        with pytest.raises(DeliveryError) as bad_names_only:
            p.call("command.list", {"scope_id": "authority", "names_only": "yes"})
        assert bad_names_only.value.code == "INPUT_INVALID", bad_names_only.value.as_dict()

        # 2) `project.brief` contract exposes optional boolean `compact`.
        brief_contract = p.call("command.contract", {"scope_id": "authority", "command": "project.brief"})
        assert "compact" in brief_contract["optional_fields"], brief_contract
        assert brief_contract["fields"]["compact"]["type"] == "boolean", brief_contract["fields"]

        # Produce a real PASSED verification with non-empty stdout so compact trimming is observable.
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_TWO_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_GOOD})
        ver = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server"],
            wall_seconds=30,
        )
        assert ver["status"] == "PASSED", ver

        full_brief = p.read("project.brief")
        compact_brief = p.read("project.brief", compact=True)

        # Essential summary/action/delivery fields preserved.
        assert compact_brief["project_summary"] == full_brief["project_summary"], compact_brief
        assert compact_brief["next_actions"] == full_brief["next_actions"], compact_brief
        assert compact_brief["evidence_gaps"] == full_brief["evidence_gaps"], compact_brief
        assert compact_brief["pending_decisions"] == full_brief["pending_decisions"], compact_brief
        assert compact_brief["local_delivery_summary"] == full_brief["local_delivery_summary"], compact_brief
        assert "local_candidates" in compact_brief, compact_brief

        # Passed verification `stdout_excerpt` is trimmed/omitted in compact mode and payload is strictly smaller.
        full_vers = full_brief["verified_evidence"]["local_verifications"]
        assert full_vers and full_vers[0].get("stdout_excerpt"), full_vers
        compact_vers = compact_brief["verified_evidence"]["local_verifications"]
        assert compact_vers and not compact_vers[0].get("stdout_excerpt"), compact_vers

        full_len = len(json.dumps(full_brief, ensure_ascii=False, separators=(",", ":")))
        compact_len = len(json.dumps(compact_brief, ensure_ascii=False, separators=(",", ":")))
        assert compact_len < full_len, (compact_len, full_len)
    finally:
        harness.controller.close()


def test_r42_deliveryctl_compact_flag_single_line_json_and_brief_injection(tmp_path):
    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps({"g": {"maxConcurrent": 2, "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}}}),
        encoding="utf-8",
    )
    with TemporaryDirectory(prefix="cc-m12-cli-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            commit_files(repo, {"README.md": "cli compact test\n"})
            daemon.cli(
                "project.register",
                scope_id="cli-demo",
                request_id="reg-cli",
                expected_absent=True,
                repository_id="local-cli-demo",
                name="CLI Compact Demo",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )

            env = _worktree_env(strip_token=True)

            def run_deliveryctl(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, "-m", "cli.main", "--home", str(daemon.home), *args],
                    cwd=str(REPO_ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )

            # 1) `deliveryctl --compact command.list --payload '{"names_only":true}'` emits single-line minified JSON.
            proc_list = run_deliveryctl("--compact", "command.list", "--payload", '{"names_only":true}')
            assert proc_list.returncode == 0, (proc_list.stdout, proc_list.stderr)
            out_list = proc_list.stdout.strip()
            assert "\n" not in out_list, f"Expected single-line JSON with --compact, got:\n{out_list}"
            parsed_list = json.loads(out_list)
            assert out_list == json.dumps(parsed_list, ensure_ascii=False, separators=(",", ":")), out_list
            assert all(isinstance(item, str) for item in parsed_list["commands"]), parsed_list

            # 2) `deliveryctl --compact project.brief` emits single-line JSON AND auto-injects `compact: true`.
            proc_brief_compact = run_deliveryctl("--compact", "project.brief", "--payload", '{"scope_id":"cli-demo"}')
            assert proc_brief_compact.returncode == 0, (proc_brief_compact.stdout, proc_brief_compact.stderr)
            out_compact = proc_brief_compact.stdout.strip()
            assert "\n" not in out_compact, f"Expected single-line JSON with --compact, got:\n{out_compact}"
            parsed_compact = json.loads(out_compact)
            assert out_compact == json.dumps(parsed_compact, ensure_ascii=False, separators=(",", ":")), out_compact
            assert parsed_compact["project_summary"]["project_id"] == "cli-demo"
            assert isinstance(parsed_compact.get("next_actions"), list) and parsed_compact["next_actions"]

            # Matches explicit `compact: true` output.
            proc_explicit_true = run_deliveryctl(
                "--compact", "project.brief", "--payload", '{"scope_id":"cli-demo","compact":true}'
            )
            assert proc_explicit_true.returncode == 0, (proc_explicit_true.stdout, proc_explicit_true.stderr)
            assert json.loads(proc_explicit_true.stdout) == parsed_compact

            # Explicit `compact: false` is NOT overridden to true, while still formatted single-line by `--compact`.
            proc_explicit_false = run_deliveryctl(
                "--compact", "project.brief", "--payload", '{"scope_id":"cli-demo","compact":false}'
            )
            assert proc_explicit_false.returncode == 0, (proc_explicit_false.stdout, proc_explicit_false.stderr)
            assert "\n" not in proc_explicit_false.stdout.strip()

            # Default `deliveryctl` (without `--compact`) preserves pretty-printed multi-line JSON.
            proc_pretty = run_deliveryctl("project.brief", "--payload", '{"scope_id":"cli-demo"}')
            assert proc_pretty.returncode == 0, (proc_pretty.stdout, proc_pretty.stderr)
            assert "\n" in proc_pretty.stdout.strip(), proc_pretty.stdout
            assert json.loads(proc_explicit_false.stdout) == json.loads(proc_pretty.stdout)
        finally:
            daemon.close()


def test_r42_coco_ui_probe_multi_viewport_and_aesthetic_audit(tmp_path):
    env = _worktree_env()

    def run_probe(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "controller.ui_probe", *args],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def merged_metrics(entry: dict) -> dict:
        merged = {}
        for section in (entry, entry.get("dom_metrics"), entry.get("audit")):
            if isinstance(section, dict):
                merged.update(section)
        return merged

    # 1) Invalid `--viewports` rejected cleanly with INPUT_INVALID JSON.
    bad_vp = run_probe("--html", str(tmp_path / "missing.html"), "--viewports", "not-a-size")
    assert bad_vp.returncode != 0, (bad_vp.stdout, bad_vp.stderr)
    bad_vp_json = _parse_json_output(bad_vp, "coco-ui-probe")
    assert bad_vp_json.get("ok") is not True, bad_vp_json
    assert _error_code_from_json(bad_vp_json) == "INPUT_INVALID", bad_vp_json

    # Prepare clean page (with external relative CSS using custom properties + semantic landmarks).
    clean_dir = tmp_path / "clean-site"
    clean_dir.mkdir()
    (clean_dir / "styles.css").write_text(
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
        "}\n",
        encoding="utf-8",
    )
    clean_html = clean_dir / "index.html"
    clean_html.write_text(
        "<!doctype html>\n"
        "<html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>CoCo Audit Clean</title>"
        "<link rel='stylesheet' href='styles.css'></head>\n"
        "<body>\n"
        "  <header><h1>CoCo Clean Page</h1></header>\n"
        "  <nav><a class='cta' href='#main'>Overview</a></nav>\n"
        "  <main id='main'>\n"
        "    <p>High-contrast readable body copy without overflow.</p>\n"
        "    <button id='primary-btn' type='button'>Launch</button>\n"
        "  </main>\n"
        "  <footer><p>Footer note</p></footer>\n"
        "</body></html>\n",
        encoding="utf-8",
    )

    # Defect page A: visible `0x0` button.
    zero_html = tmp_path / "zero-btn.html"
    zero_html.write_text(
        "<!doctype html>\n"
        "<html lang='en'><head><meta charset='utf-8'><title>Zero Size Button</title>"
        "<style>"
        "html,body{margin:0;padding:16px;background:#ffffff;color:#111111;}"
        "#ghost-btn{display:inline-block;width:0;height:0;min-width:0;min-height:0;"
        "padding:0;margin:0;border:0;overflow:hidden;font-size:0;line-height:0;"
        "appearance:none;-webkit-appearance:none;}"
        "</style></head>\n"
        "<body><main><h1>Zero Button</h1><button id='ghost-btn' type='button'></button></main></body></html>\n",
        encoding="utf-8",
    )

    # Defect page B: invisible same-color text & background (`#ffffff` on `#ffffff`).
    invis_html = tmp_path / "invisible-text.html"
    invis_html.write_text(
        "<!doctype html>\n"
        "<html lang='en'><head><meta charset='utf-8'><title>Invisible Text</title>"
        "<style>html,body{margin:0;padding:16px;background-color:#ffffff;color:#ffffff;}</style></head>\n"
        "<body><main><h1>Invisible heading</h1><p>Invisible white text on white background.</p></main></body></html>\n",
        encoding="utf-8",
    )

    if sys.platform == "darwin" and shutil.which("swiftc"):
        # 2) Clean page rendered at BOTH viewports in one call with `--inline-assets --audit`.
        out_base = tmp_path / "clean-shot.png"
        clean_proc = run_probe(
            "--html", str(clean_html),
            "--inline-assets",
            "--viewports", "1440x900,390x844",
            "--audit",
            "--out", str(out_base),
        )
        assert clean_proc.returncode == 0, (clean_proc.stdout, clean_proc.stderr)
        clean_json = _parse_json_output(clean_proc, "coco-ui-probe")
        assert clean_json.get("ok") is True, clean_json
        assert clean_json.get("audit_passed") is True, clean_json
        assert clean_json.get("audit_issues") == [], clean_json

        png_desktop = tmp_path / "clean-shot-1440x900.png"
        png_mobile = tmp_path / "clean-shot-390x844.png"
        for png in (png_desktop, png_mobile):
            assert png.is_file(), f"Expected multi-viewport screenshot {png}"
            assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"), png
            assert png.stat().st_size > 100, png

        vp_entries = clean_json.get("viewports") or clean_json.get("results")
        assert isinstance(vp_entries, list) and len(vp_entries) == 2, clean_json
        seen_dims = set()
        for entry in vp_entries:
            vp = entry.get("viewport") or {}
            dims = (vp.get("width"), vp.get("height"))
            seen_dims.add(dims)
            m = merged_metrics(entry)
            assert m.get("zero_size_interactive_count") == 0, (dims, entry)
            assert m.get("body_contrast_ok") is True, (dims, entry)
            assert isinstance(m.get("css_custom_property_count"), int) and m["css_custom_property_count"] >= 3, (
                dims, entry
            )
            landmarks = m.get("landmark_counts")
            assert isinstance(landmarks, dict) and landmarks.get("main", 0) >= 1, (dims, entry)
            if dims == (390, 844):
                assert m.get("small_tap_target_count") == 0, (dims, entry)
        assert seen_dims == {(1440, 900), (390, 844)}, seen_dims

        # 3) Defect page A (`0x0` visible button) -> `audit_passed: false` + non-empty `audit_issues`.
        zero_proc = run_probe(
            "--html", str(zero_html),
            "--inline-assets",
            "--viewports", "1440x900,390x844",
            "--audit",
            "--out", str(tmp_path / "zero-shot.png"),
        )
        assert zero_proc.returncode == 0, (zero_proc.stdout, zero_proc.stderr)
        zero_json = _parse_json_output(zero_proc, "coco-ui-probe")
        assert zero_json.get("ok") is True, zero_json
        assert zero_json.get("audit_passed") is False, zero_json
        assert isinstance(zero_json.get("audit_issues"), list) and len(zero_json["audit_issues"]) >= 1, zero_json
        zero_entries = zero_json.get("viewports") or zero_json.get("results") or []
        assert any((merged_metrics(e).get("zero_size_interactive_count") or 0) >= 1 for e in zero_entries), zero_json

        # 4) Defect page B (invisible same-color text/background) -> `audit_passed: false` + non-empty `audit_issues`.
        invis_proc = run_probe(
            "--html", str(invis_html),
            "--inline-assets",
            "--viewports", "1440x900,390x844",
            "--audit",
            "--out", str(tmp_path / "invis-shot.png"),
        )
        assert invis_proc.returncode == 0, (invis_proc.stdout, invis_proc.stderr)
        invis_json = _parse_json_output(invis_proc, "coco-ui-probe")
        assert invis_json.get("ok") is True, invis_json
        assert invis_json.get("audit_passed") is False, invis_json
        assert isinstance(invis_json.get("audit_issues"), list) and len(invis_json["audit_issues"]) >= 1, invis_json
        invis_entries = invis_json.get("viewports") or invis_json.get("results") or []
        assert any(merged_metrics(e).get("body_contrast_ok") is False for e in invis_entries), invis_json
    else:
        unavailable = run_probe(
            "--html", str(clean_html),
            "--viewports", "1440x900,390x844",
            "--audit",
            "--out", str(tmp_path / "unavail.png"),
        )
        assert unavailable.returncode != 0
        unavail_json = _parse_json_output(unavailable, "coco-ui-probe")
        assert _error_code_from_json(unavail_json) == "ENGINE_UNAVAILABLE", unavail_json


# =============================================================================
# COCO-BETA-R43: Skills & Docs alignment
# =============================================================================


def test_r43_skills_and_docs_cover_m12_parallel_workflow_and_preserve_m10_m11_anchors():
    skill_md = (REPO_ROOT / "skills" / "SKILL.md").read_text(encoding="utf-8")
    leader_md = (REPO_ROOT / "skills" / "roles" / "leader.md").read_text(encoding="utf-8")
    common_md = (REPO_ROOT / "skills" / "common.md").read_text(encoding="utf-8")
    test_md = (REPO_ROOT / "skills" / "roles" / "test.md").read_text(encoding="utf-8")
    develop_md = (REPO_ROOT / "skills" / "roles" / "develop.md").read_text(encoding="utf-8")

    # 1) M12 R43 required tokens in BOTH `skills/SKILL.md` and `skills/roles/leader.md`.
    m12_tokens = (
        "oracle.apply_decomposition",
        "task.batch_dispatch",
        "wave_terminal",
        "develop_task_ids",
        "candidate.freeze_local",
        "--compact",
        "--audit",
    )
    for token in m12_tokens:
        assert token in skill_md, f"Expected {token!r} documented in skills/SKILL.md"
        assert token in leader_md, f"Expected {token!r} documented in skills/roles/leader.md"

    # 2) `skills/SKILL.md` resources.json heredoc reflects parallel 4-way concurrency while preserving `local` & `codex_exec`.
    heredoc = re.search(
        r'cat\s*>\s*"\$COCO_HOME/resources\.json"\s*<<\'EOF\'\s*(\{.*?\})\s*EOF',
        skill_md,
        re.DOTALL,
    )
    assert heredoc is not None, "Expected resources.json heredoc in skills/SKILL.md"
    cfg = json.loads(heredoc.group(1))
    groups = cfg.get("groups") or {}
    assert "local" in groups and "default" not in groups, groups
    assert groups["local"].get("maxConcurrent", 0) >= 4, groups["local"]
    for role, entries in (groups["local"].get("pool") or {}).items():
        assert isinstance(entries, list) and entries, (role, entries)
        for entry in entries:
            assert entry.get("harness") == "codex_exec", (role, entry)
    assert not re.search(r'"harness"\s*:\s*"codex"', skill_md), (
        "skills/SKILL.md must preserve 'codex_exec' rather than bare 'codex'"
    )
    config_groups = re.findall(r'"config_groups"\s*:\s*(\[[^\]]+\])', skill_md)
    assert config_groups, "Expected config_groups examples in skills/SKILL.md"
    for raw in config_groups:
        assert json.loads(raw) == ["local"], raw

    # 3) Strictly preserve ALL M10/M11 skill anchors.
    for token in ("local", "codex_exec", "wait_for", "include_brief", "node_test", "oracle.bind", "coco-ui-probe"):
        assert token in skill_md, f"M10/M11 anchor {token!r} missing from skills/SKILL.md"

    assert "## 本地 MCP 接入（3 步）" in common_md, "M10 MCP anchor missing from skills/common.md"
    assert "initialize" in common_md, "M10 MCP initialize anchor missing from skills/common.md"
    assert "AUTH_REQUIRED" in common_md, "M10 MCP AUTH_REQUIRED anchor missing from skills/common.md"
    assert "intent_decisions" in test_md and "acceptance_checks" in test_md
    assert "coco-ui-probe" in develop_md
