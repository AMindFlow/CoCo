"""Independent Test Oracle for CoCo M11 (Beta 8): COCO-BETA-R34 through COCO-BETA-R38.

EXPECTED_RED against baseline `373e563` (except backward-compatibility assertions
that naturally pass). Derived strictly from `docs/specs/spike/low-friction-qa-loop.md`
and public command/CLI/adapter contracts. Uses real Controller SQLite stores, real
`LocalDelivery` daemons, real mock `codex` subprocesses, real Node `node --test` and
Python `pytest` isolated verifications, and real macOS Swift WebKit `coco-ui-probe`
offscreen rendering. No production code, docs, or existing tests are modified.

Covers:
1. COCO-BETA-R34 (`project.wait` terminal blocking + `project.brief` closure):
   - `timeout_seconds` upper bound 1800 (`600`/`1800` accepted, `1801` rejected),
     `wait_for` (`"any"` | `"task_terminal"`), invalid `wait_for` and
     `wait_for="task_terminal"` + `ack_consumed=True` rejected (`INPUT_INVALID`),
     `mcp_facade.delivery_project_wait` signature & tool schema exposure.
   - `wait_for="task_terminal"` with no open/in-flight attempts returns immediately
     (`< 1.0s` even with `timeout_seconds=60`) with `idle=True`, `matched=False`,
     `timed_out=False`.
   - Real daemon `wait_for="task_terminal"` + `include_brief=True` ignores
     intermediate `subagent.start` / `subagent.bind` events, wakes immediately on
     terminal event (`task.submit_result` / `subagent.confirm_exit`), returns
     `matched=True`, `idle=False`, and inline `brief` with `latest_cursor` and
     `next_actions`; `event_types` intersects cleanly with `task_terminal`.
   - `project.brief`: `project_summary.latest_cursor`, `REGISTER_ORACLE` for
     `role="test", kind="verification"` at `OUTPUT_READY` (without triggering
     `COMPLETE_ORACLE_TASK`), and zero-placeholder `WAIT_FOR_TASKS` when an
     attempt is open/in-flight and no higher-priority local write action exists.
2. COCO-BETA-R35 (`codex_exec` anti-nesting & prompt discipline / locked intent):
   - Default `codex_exec` passes `["--disable", "multi_agent"]` to `codex`.
   - Explicit `allow_nested_subagents=True` in `invocation` and in `resources.json`
     pool entry omits `--disable multi_agent`.
   - Non-boolean `allow_nested_subagents` (e.g. `"yes"`, `1`) fails closed with
     `LAUNCH_PLAN_INVALID` / `RESOURCE_CONFIG_INVALID`.
   - Develop prompt received by real mock `codex` contains direct-execution
     discipline guidance and renders `Locked Intent Decisions` and
     `Mandatory Acceptance Checks` strictly before `Reviewed Oracle:`.
3. COCO-BETA-R36 (Multi-ecosystem native `verification.local`: `pytest` + `node_test`):
   - Pure Node ESM project (zero `.py` files, `tests/demo.test.mjs`) with default
     `test_runner="auto"` and no `python_executable` auto-selects `node_test`,
     runs isolated `node --test`, parses JUnit XML, passes (`PASSED` /
     `completed_local`), records `tool_versions["node"]`, auto-discovers required
     cases (`required_cases_mode="auto_discovered_all_tests"`), produces valid
     `combined_tree`, and validates via `local_verification_evidence_metadata`.
   - Failing Node test yields `FAILED` / `VERIFICATION_TESTS_FAILED` and populates
     `retry_context.failed_verification.failure_excerpt` with Node failure details.
   - Skipped auto-discovered Node test fails closed (`VERIFICATION_REQUIRED_CASES_MISSING`).
   - Conflicting / invalid runner flags rejected (`INPUT_INVALID`), Node `< 22`
     rejected (`TEST_RUNNER_UNAVAILABLE` + `recoverable_action`), and Python `.py`
     commits remain backward compatible (`test_runner="pytest"`).
4. COCO-BETA-R37 (Intent/Acceptance Lock + `oracle.bind` + `coco-ui-probe`):
   - `oracle.register` / `oracle.draft` accept, persist, and expose optional
     `intent_decisions` and `acceptance_checks` in `project.brief(include_details=True)`,
     rejecting invalid `source` or blank entries with `INPUT_INVALID` + `field_path`.
   - `oracle.bind` command discovery, contract, `BIND_EXISTING_ORACLE` action,
     and full same-spec hotfix flow (`change.propose` -> `decision.submit` ->
     `change.apply` -> `oracle.bind` -> `verification.local` reusing already-`DONE`
     independent Test task).
   - `oracle.bind` negative boundaries: draft Oracle (`STATE_CONFLICT`), cross-spec
     `effective_specs_digest` mismatch (`EVIDENCE_STALE`), non-leader / delegated
     caller (`PERMISSION_REQUIRED`).
   - `coco-ui-probe`: `pyproject.toml` script entry, rejects external non-loopback
     URL (`https://example.com`), traversal (`../escape.html`), and missing `--html`
     with `INPUT_INVALID` JSON and non-zero exit; on macOS with `swiftc`, renders
     `1440x900` and `390x844` pages (including overflow + `console.error` +
     `--eval-js`) producing valid `\x89PNG` files and accurate structured JSON.
5. COCO-BETA-R38 (Skills & Docs Alignment):
   - `skills/SKILL.md` documents `wait_for`, `include_brief`, `node_test`,
     `oracle.bind`, and `coco-ui-probe` while preserving `local` group &
     `codex_exec` consistency.
   - `skills/roles/test.md` and `skills/roles/develop.md` mention
     `intent_decisions`/`acceptance_checks` and `coco-ui-probe` visual checks.
"""

import asyncio
from copy import deepcopy
import inspect
from itertools import count
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tomllib

import pytest

from adapters.cli_harnesses import resolve_cli_invocation
from cli.client import request as ipc_request
from controller.core import Caller
from controller.errors import DeliveryError
from controller.git_inputs import snapshot_git_specs
from controller.local_verification import local_verification_evidence_metadata
from controller.resources import ResourceError, inspect_schema, read_resources
from controller.workspaces import registered_checkout_digest
import mcp_facade
from test_controller_contract import ControllerFixture, task
from test_execution_contract import ExecutionProject, start_arguments
from test_m2_r4_local_verification_contract import INVOCATION, commit_files, git
from test_m9_r30_r31_mcp_baseline_diagnostics_isolation_contract import (
    M9Delivery,
    R1_IMPL,
    R1_TEST_SUITE,
    _parse_cli_action_command,
)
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

NODE_MATH_STUB = (
    "export function add(a, b) {\n"
    "  throw new Error('not implemented');\n"
    "}\n"
    "export function sub(a, b) {\n"
    "  throw new Error('not implemented');\n"
    "}\n"
)

NODE_MATH_GOOD = (
    "export function add(a, b) {\n"
    "  return a + b;\n"
    "}\n"
    "export function sub(a, b) {\n"
    "  return a - b;\n"
    "}\n"
)

NODE_MATH_BUGGY = (
    "export function add(a, b) {\n"
    "  return a - b;\n"
    "}\n"
    "export function sub(a, b) {\n"
    "  return a - b;\n"
    "}\n"
)

NODE_TEST_PASS = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { add, sub } from "../src/math.mjs";\n\n'
    'test("adds positive numbers", () => {\n'
    "  assert.equal(add(2, 3), 5);\n"
    "});\n\n"
    "test('subtracts cleanly', () => {\n"
    "  assert.equal(sub(9, 4), 5);\n"
    "});\n"
)

NODE_TEST_WITH_SKIP = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { add } from "../src/math.mjs";\n\n'
    'test("active_case", () => {\n'
    "  assert.equal(add(1, 2), 3);\n"
    "});\n\n"
    'test("skipped_case", { skip: true }, () => {\n'
    "  assert.equal(add(2, 2), 4);\n"
    "});\n"
)


# ---------------------------------------------------------------------------
# Shared local helpers (independent of production internals)
# ---------------------------------------------------------------------------


def _find_action(brief, code):
    actions = brief.get("next_actions") or []
    matched = [entry for entry in actions if isinstance(entry, dict) and entry.get("code") == code]
    assert matched, f"Expected next_action {code!r} in project.brief, got: {actions!r}"
    action = matched[0]
    cmd_name, payload = _parse_cli_action_command(action["command"])
    return action, cmd_name, payload


def _action_codes(brief):
    return [entry.get("code") for entry in (brief.get("next_actions") or []) if isinstance(entry, dict)]


def _latest_cursor_daemon(project):
    events = project.read("events.read", cursor=0, limit=500)
    return events[-1]["seq"] if events else 0


async def _daemon_wait(project, **payload):
    return await ipc_request("project.wait", {"scope_id": "alpha", **payload}, home=project.daemon.home)


def _make_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o700)
    return path


def _make_mock_codex(
    binary_path: Path,
    log_path: Path,
    *,
    write_file_rel: str = "artifact.txt",
    write_content: str = "mock codex output\n",
) -> Path:
    body = f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ['--version']:
    print('codex-cli 0.174.0')
    raise SystemExit(0)
if args in (['--help'], ['exec', '--help']):
    print('exec --json --sandbox -C -m')
    raise SystemExit(0)

Path({str(log_path)!r}).parent.mkdir(parents=True, exist_ok=True)
with Path({str(log_path)!r}).open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({{'argv': args}}) + '\\n')

if '-C' in args:
    os.chdir(args[args.index('-C') + 1])

target = Path({write_file_rel!r})
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text({write_content!r}, encoding='utf-8')

print(json.dumps({{'type': 'thread.started', 'thread_id': 'm11-thread-1'}}), flush=True)
print(json.dumps({{'type': 'turn.completed', 'usage': {{'input_tokens': 10, 'output_tokens': 12}}}}), flush=True)
"""
    return _make_executable(binary_path, body)


def _has_disable_multi_agent(argv: list[str]) -> bool:
    for idx in range(len(argv) - 1):
        if argv[idx] == "--disable" and argv[idx + 1] == "multi_agent":
            return True
    return False


def _worktree_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    parts = [str(REPO_ROOT), str(REPO_ROOT / "tests")]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def _parse_probe_json(proc: subprocess.CompletedProcess[str]) -> dict:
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
        f"Expected structured JSON output from coco-ui-probe (rc={proc.returncode}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def _probe_error_code(data: dict) -> str | None:
    if isinstance(data.get("code"), str):
        return data["code"]
    err = data.get("error")
    if isinstance(err, dict) and isinstance(err.get("code"), str):
        return err["code"]
    return None


def _case_matches(reported: list[str], expected_name: str) -> bool:
    return any(case == expected_name or case.endswith(f"::{expected_name}") for case in reported)


class _NodeDelivery:
    """In-process Controller + pure Node ESM Git repository fixture (zero .py files)."""

    def __init__(self, harness: ControllerFixture, repo: Path, *, scope: str = "m11-node"):
        self.h = harness
        self.repo = repo
        self.scope = scope
        self.ids = count(1)
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        self.base = commit_files(
            repo,
            {
                "package.json": json.dumps({"name": "coco-node-fixture", "version": "1.0.0", "type": "module"}, indent=2) + "\n",
                "src/math.mjs": NODE_MATH_STUB,
                "README.md": "# Pure Node ESM Fixture\n",
            },
        )
        assert not list(repo.rglob("*.py")), "Pure Node fixture must contain zero .py files"
        self.write(
            "project.register",
            expected_absent=True,
            repository_id=f"local-{scope}",
            name="M11 Pure Node ESM Fixture",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        self.write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": ["COCO-BETA-R36"]},
            raw_message="Approve pure Node ESM fixture baseline.",
            actor_id="owner",
        )
        baseline_ref = self.read("project.status")["project"]["baseline_ref"]
        self.write(
            "plan.commit",
            expected_revision=0,
            baseline_ref=baseline_ref,
            tasks=[
                task("test-node", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-node", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        self.write("run.start", expected_revision=0)
        self.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m11-node-fixture", "harness": "native"},
        )

    def call(self, command, payload, *, caller=None):
        if caller is None:
            caller = (
                self.h.operator
                if command in {"project.register", "credential.issue"} or payload.get("scope_id") == "authority"
                else self.h.leader(self.scope)
            )
        return self.h.controller.execute(command, payload, caller)

    def read(self, command, *, caller=None, **payload):
        return self.call(command, {"scope_id": self.scope, **payload}, caller=caller)

    def write(self, command, *, caller=None, **payload):
        return self.read(command, caller=caller, request_id=f"m11-node-{next(self.ids)}", **payload)["result"]

    def get(self, task_id):
        return self.read("task.get", task_id=task_id)

    def object(self, content):
        return self.write("object.put", content=content)["object_ref"]

    def outputs(self, task_id):
        ref = self.get(task_id)["output_manifest_ref"]
        return json.loads(self.read("object.get", object_ref=ref)["content"])["outputs"]

    def dispatch(self, task_id, *, workspace_prepare=None):
        record = self.get(task_id)
        prep = {}
        if workspace_prepare is not None:
            prep = {"workspace_prepare": workspace_prepare}
        elif not record.get("workspace"):
            prep = {"workspace_prepare": {"branch": f"coco/{task_id}", "base_commit": self.base}}
        return self.write(
            "task.dispatch",
            task_id=task_id,
            expected_revision=record["task_revision"],
            config_groups=["g"],
            invocation=INVOCATION,
            max_attempts_per_candidate=4,
            max_total_attempts=4,
            **prep,
        )["attempt"]

    def produce_git(self, task_id, files):
        reserved = self.dispatch(task_id)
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
            handle=f"m11-node:{task_id}:{begun['attempt_id']}",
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

    def register_oracle(self, oracle_id="oracle-node-v1"):
        author = self.get("test-node")
        content_ref = self.outputs("test-node")[0]["ref"]
        review_ref = self.object("Leader reviewed pure Node ESM oracle.")
        oracle = self.write(
            "oracle.register",
            task_id="test-node",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id=oracle_id,
            target_task_ids=["dev-node"],
        )
        assert oracle["state"] == "frozen"
        return oracle


# =============================================================================
# COCO-BETA-R34: Zero-polling terminal project.wait & project.brief closure
# =============================================================================


def test_r34_project_wait_contract_timeout_bounds_validation_and_mcp_signature(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        harness.ready_project("alpha")
        harness.observe_native()

        # 1) Public contract exposes optional `wait_for` (string) and `include_brief` (boolean).
        contract = harness.query("command.contract", "authority", caller=harness.operator, command="project.wait")
        assert {"wait_for", "include_brief"} <= set(contract["optional_fields"]), contract
        assert contract["fields"]["wait_for"]["type"] == "string", contract["fields"]
        assert contract["fields"]["include_brief"]["type"] == "boolean", contract["fields"]

        # 2) `timeout_seconds` accepts 600 and 1800, rejects 1801 and negative values with INPUT_INVALID.
        for accepted_timeout in (600, 1800):
            res = harness.query("project.wait", "alpha", after_cursor=0, timeout_seconds=accepted_timeout)
            assert res["matched"] is True, res
            assert res["timed_out"] is False, res

        for rejected_timeout in (1801, -1):
            with pytest.raises(DeliveryError) as exc_info:
                harness.query("project.wait", "alpha", after_cursor=0, timeout_seconds=rejected_timeout)
            assert exc_info.value.code == "INPUT_INVALID", exc_info.value.as_dict()

        # 3) Invalid `wait_for` is rejected as INPUT_INVALID (recognized field, NOT unknown field).
        with pytest.raises(DeliveryError) as bad_wait_for:
            harness.query("project.wait", "alpha", after_cursor=0, wait_for="bogus_mode", timeout_seconds=0)
        assert bad_wait_for.value.code == "INPUT_INVALID", bad_wait_for.value.as_dict()
        assert "/wait_for" not in (bad_wait_for.value.details.get("unknown_fields") or []), bad_wait_for.value.as_dict()

        # 4) Combining `wait_for="task_terminal"` with `ack_consumed=True` is rejected with INPUT_INVALID.
        harness.write("session.bind", "alpha", session_id="r34-sess", harness="fixture", capabilities={})
        with pytest.raises(DeliveryError) as bad_combo:
            harness.query(
                "project.wait",
                "alpha",
                session_id="r34-sess",
                ack_consumed=True,
                wait_for="task_terminal",
                timeout_seconds=0,
            )
        assert bad_combo.value.code == "INPUT_INVALID", bad_combo.value.as_dict()
        assert "/wait_for" not in (bad_combo.value.details.get("unknown_fields") or []), bad_combo.value.as_dict()

        # 5) `mcp_facade.delivery_project_wait` signature & registered tool schema expose both parameters.
        sig = inspect.signature(mcp_facade.delivery_project_wait)
        assert "wait_for" in sig.parameters, sig
        assert "include_brief" in sig.parameters, sig
        assert sig.parameters["include_brief"].default is False, sig
        tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
        wait_props = tools["delivery_project_wait"].inputSchema["properties"]
        assert "wait_for" in wait_props, wait_props
        assert "include_brief" in wait_props, wait_props
    finally:
        harness.controller.close()


def test_r34_project_wait_task_terminal_returns_idle_immediately_without_inflight_attempts(tmp_path):
    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps({"g": {"maxConcurrent": 1, "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}}}),
        encoding="utf-8",
    )
    with TemporaryDirectory(prefix="cc-m11-idle-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            commit_files(repo, {"artifact.txt": "base\n"})
            project = ExecutionProject(daemon, repo, kind="document")
            cursor = _latest_cursor_daemon(project)

            # Without in-flight attempts, `wait_for="task_terminal"` must return immediately (< 1.0s)
            # even with a long `timeout_seconds=60`.
            started = time.monotonic()
            res = asyncio.run(
                _daemon_wait(project, after_cursor=cursor, wait_for="task_terminal", timeout_seconds=60)
            )
            elapsed = time.monotonic() - started
            assert elapsed < 1.0, f"Expected immediate idle return (< 1.0s), took {elapsed:.3f}s: {res!r}"
            assert res.get("idle") is True, res
            assert res["matched"] is False, res
            assert res["timed_out"] is False, res
            assert res["events"] == [], res
            assert res.get("brief") is None, res

            # With `include_brief=True`, idle return also includes synchronized inline `brief`.
            started = time.monotonic()
            res_with_brief = asyncio.run(
                _daemon_wait(
                    project,
                    after_cursor=cursor,
                    wait_for="task_terminal",
                    include_brief=True,
                    timeout_seconds=60,
                )
            )
            elapsed = time.monotonic() - started
            assert elapsed < 1.0, f"Expected immediate idle return (< 1.0s), took {elapsed:.3f}s"
            assert res_with_brief.get("idle") is True, res_with_brief
            assert res_with_brief["matched"] is False, res_with_brief
            assert res_with_brief["timed_out"] is False, res_with_brief
            brief = res_with_brief.get("brief")
            assert isinstance(brief, dict), res_with_brief
            assert brief["project_summary"]["latest_cursor"] == cursor, brief["project_summary"]
            assert isinstance(brief.get("next_actions"), list), brief
        finally:
            daemon.close()


def test_r34_project_wait_task_terminal_ignores_intermediate_events_wakes_on_terminal_with_brief(tmp_path):
    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps({"g": {"maxConcurrent": 2, "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}}}),
        encoding="utf-8",
    )
    gate_file = tmp_path / "release-worker.flag"
    with TemporaryDirectory(prefix="cc-m11-wait-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            base = commit_files(repo, {"artifact.txt": "base\n"})
            project = ExecutionProject(daemon, repo, kind="document")
            project.prepare(base)

            # Reserve a real CLI stdio_file worker gated on `gate_file` so attempt is open (RESERVED)
            # BEFORE `project.wait` starts, and `subagent.start` + `subagent.bind` happen AFTER `after_cursor`.
            record = project.read("task.get", task_id="work")
            chain_id = project.chain(revision=record["task_revision"])
            worker_script = (
                "import pathlib, time; "
                f"p = pathlib.Path({str(gate_file)!r}); "
                "deadline = time.monotonic() + 12.0; "
                "\nwhile not p.exists() and time.monotonic() < deadline:\n"
                "    time.sleep(0.05)\n"
                "print('r34 terminal receipt')\n"
            )
            reserved = project.write(
                "subagent.reserve",
                **project.reservation(
                    chain_id,
                    {
                        "mode": "cli",
                        "adapter": "stdio_file",
                        "harness_family": "stdio",
                        "command": [sys.executable, "-c", worker_script],
                    },
                    revision=record["task_revision"],
                ),
            )
            cursor = _latest_cursor_daemon(project)

            async def exercise():
                pending = asyncio.create_task(
                    _daemon_wait(
                        project,
                        after_cursor=cursor,
                        wait_for="task_terminal",
                        include_brief=True,
                        timeout_seconds=15,
                    )
                )
                try:
                    await asyncio.sleep(0.15)
                    assert not pending.done(), "Wait returned prematurely while attempt was RESERVED"

                    # Start the reserved CLI worker -> triggers durable `subagent.start` and runner `subagent.bind`.
                    await ipc_request(
                        "subagent.start",
                        project.payload(**start_arguments(reserved)),
                        home=daemon.home,
                    )

                    # Confirm BOTH `subagent.start` and `subagent.bind` were durably recorded after `cursor`.
                    seen_kinds = set()
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        evts = await ipc_request(
                            "events.read",
                            {"scope_id": "alpha", "cursor": cursor, "limit": 100},
                            home=daemon.home,
                        )
                        seen_kinds = {e["kind"] for e in evts}
                        if {"subagent.start", "subagent.bind"} <= seen_kinds:
                            break
                        await asyncio.sleep(0.05)
                    assert {"subagent.start", "subagent.bind"} <= seen_kinds, (
                        f"Expected intermediate subagent.start and subagent.bind events after cursor, saw: {seen_kinds!r}"
                    )

                    # `wait_for="task_terminal"` MUST ignore intermediate start/bind events.
                    await asyncio.sleep(0.2)
                    assert not pending.done(), (
                        "project.wait(wait_for='task_terminal') woke up prematurely on intermediate start/bind events"
                    )

                    # Release the worker -> reaches terminal (`task.submit_result` / `subagent.confirm_exit`).
                    started_release = time.monotonic()
                    gate_file.write_text("go\n", encoding="utf-8")
                    result = await asyncio.wait_for(pending, timeout=5.0)
                    assert time.monotonic() - started_release < 5.0
                    return result
                finally:
                    gate_file.write_text("cleanup\n", encoding="utf-8")
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)

            result = asyncio.run(exercise())
            assert result["matched"] is True, result
            assert result.get("idle") is False, result
            assert result["timed_out"] is False, result
            assert result["events"], result
            returned_kinds = {event["kind"] for event in result["events"]}
            assert returned_kinds <= TERMINAL_WAIT_EVENTS, (
                f"Expected only terminal/blocking events, got: {returned_kinds!r}"
            )
            assert "subagent.start" not in returned_kinds and "subagent.bind" not in returned_kinds

            brief = result.get("brief")
            assert isinstance(brief, dict), result
            assert isinstance(brief.get("project_summary"), dict), brief
            assert isinstance(brief["project_summary"].get("latest_cursor"), int), brief["project_summary"]
            assert brief["project_summary"]["latest_cursor"] >= result["next_cursor"], (
                brief["project_summary"],
                result["next_cursor"],
            )
            assert isinstance(brief.get("next_actions"), list), brief

            # Intersection check: combining `wait_for="task_terminal"` with non-terminal `event_types`
            # yields empty intersection (must NOT match `subagent.bind` even though it exists after cursor).
            disjoint = asyncio.run(
                _daemon_wait(
                    project,
                    after_cursor=cursor,
                    wait_for="task_terminal",
                    event_types=["subagent.bind"],
                    timeout_seconds=0,
                )
            )
            assert disjoint["matched"] is False, disjoint
            assert disjoint["events"] == [], disjoint
        finally:
            gate_file.write_text("cleanup\n", encoding="utf-8")
            daemon.close()


def test_r34_project_brief_latest_cursor_verification_register_oracle_and_wait_for_tasks(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v1", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m11-r34-brief", tasks=tasks)

        # 1) `project_summary.latest_cursor` tracks the exact latest durable event seq.
        events_before = p.read("events.read", cursor=0, limit=500)
        brief_initial = p.read("project.brief")
        assert brief_initial["project_summary"].get("latest_cursor") == events_before[-1]["seq"], (
            brief_initial["project_summary"]
        )

        # 2) Dispatch `test-v1` -> open/in-flight attempt while `develop` waits on frozen Oracle.
        #    No higher-priority local write action is pending -> `WAIT_FOR_TASKS` is emitted.
        attempt = p.dispatch("test-v1")
        events_inflight = p.read("events.read", cursor=0, limit=500)
        brief_inflight = p.read("project.brief")
        expected_cursor = events_inflight[-1]["seq"]
        assert brief_inflight["project_summary"].get("latest_cursor") == expected_cursor

        _, wait_cmd, wait_payload = _find_action(brief_inflight, "WAIT_FOR_TASKS")
        assert wait_cmd == "project.wait", (wait_cmd, wait_payload)
        assert wait_payload["scope_id"] == p.scope
        assert wait_payload["after_cursor"] == expected_cursor, wait_payload
        assert wait_payload["wait_for"] == "task_terminal", wait_payload
        assert wait_payload["include_brief"] is True, wait_payload
        assert wait_payload["timeout_seconds"] == 600, wait_payload

        # 3) Complete `test-v1` (role="test", kind="verification") to OUTPUT_READY.
        begun = p.write(
            "subagent.begin",
            attempt_id=attempt["attempt_id"],
            expected_revision=attempt["revision"],
            ticket=attempt["ticket"],
            plan_digest=attempt["plan_digest"],
        )
        running = p.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m11-r34:{begun['attempt_id']}",
        )
        rec = p.get("test-v1")
        sha = commit_files(
            Path(rec["workspace"]),
            {
                "docs/oracle.md": "# Verification Oracle\n\n- Validate integer ports 1..65535.\n",
                "tests/test_v1.py": R1_TEST_SUITE,
            },
        )
        p.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=rec["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": p.scope,
                "task_id": "test-v1",
                "task_revision": rec["task_revision"],
                "task_brief_digest": rec["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": p.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "git_commit", "ref": sha}],
            },
        )

        # `REGISTER_ORACLE` MUST trigger for `role="test", kind="verification"` at OUTPUT_READY!
        brief_ready = p.read("project.brief")
        assert "WAIT_FOR_TASKS" not in _action_codes(brief_ready)
        _, reg_cmd, reg_payload = _find_action(brief_ready, "REGISTER_ORACLE")
        assert reg_cmd == "oracle.register"
        assert reg_payload["task_id"] == "test-v1", reg_payload
        assert "develop" in (reg_payload.get("target_task_ids") or []), reg_payload
        assert "COMPLETE_ORACLE_TASK" not in _action_codes(brief_ready)

        # Execute `oracle.register` (filling review_ref), then verify `COMPLETE_ORACLE_TASK`
        # STILL does NOT trigger for `kind="verification"`, while `DISPATCH_TASK` unlocks `develop`.
        review_ref = p.object("Leader reviewed combined verification oracle.")
        p.call(reg_cmd, deepcopy(reg_payload) | {"review_ref": review_ref})
        brief_after_reg = p.read("project.brief")
        assert "COMPLETE_ORACLE_TASK" not in _action_codes(brief_after_reg), (
            "COMPLETE_ORACLE_TASK must only trigger for kind='analysis', never kind='verification': "
            f"{brief_after_reg['next_actions']!r}"
        )
        _, disp_cmd, disp_payload = _find_action(brief_after_reg, "DISPATCH_TASK")
        assert disp_cmd == "task.dispatch" and disp_payload["task_id"] == "develop", disp_payload
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R35: codex_exec anti-nesting & prompt discipline / intent injection
# =============================================================================


def test_r35_codex_exec_anti_nesting_validation_and_real_subprocess_flags(tmp_path, monkeypatch):
    # 1) Public `resolve_cli_invocation` validation & driver flag passthrough.
    default_inv = resolve_cli_invocation(
        {"mode": "cli", "adapter": "codex_exec", "binary": "/usr/bin/codex", "harness_family": "codex"},
        requested_model="gpt-6-astra",
        requested_effort="medium",
    )
    assert "--allow-nested-subagents" not in default_inv["argv"], default_inv["argv"]

    explicit_false_inv = resolve_cli_invocation(
        {
            "mode": "cli",
            "adapter": "codex_exec",
            "binary": "/usr/bin/codex",
            "harness_family": "codex",
            "allow_nested_subagents": False,
        },
        requested_model="gpt-6-astra",
        requested_effort="medium",
    )
    assert "--allow-nested-subagents" not in explicit_false_inv["argv"], explicit_false_inv["argv"]

    explicit_true_inv = resolve_cli_invocation(
        {
            "mode": "cli",
            "adapter": "codex_exec",
            "binary": "/usr/bin/codex",
            "harness_family": "codex",
            "allow_nested_subagents": True,
        },
        requested_model="gpt-6-astra",
        requested_effort="medium",
    )
    assert "--allow-nested-subagents" in explicit_true_inv["argv"], explicit_true_inv["argv"]

    for bad_value in ("yes", 1, []):
        with pytest.raises(DeliveryError) as exc_info:
            resolve_cli_invocation(
                {
                    "mode": "cli",
                    "adapter": "codex_exec",
                    "binary": "/usr/bin/codex",
                    "harness_family": "codex",
                    "allow_nested_subagents": bad_value,
                }
            )
        assert exc_info.value.code == "LAUNCH_PLAN_INVALID", exc_info.value.as_dict()

    # 2) `resources.json` pool entry validation (`allow_nested_subagents`: bool accepted, non-bool rejected).
    valid_res = tmp_path / "valid-resources.json"
    valid_res.write_text(
        json.dumps({
            "schemaVersion": 1,
            "groups": {
                "local": {
                    "maxConcurrent": 2,
                    "pool": {
                        "test": [
                            {
                                "model": "gpt-6-astra",
                                "effort": "medium",
                                "harness": "codex_exec",
                                "allow_nested_subagents": False,
                            }
                        ],
                        "develop": [
                            {
                                "model": "gpt-6-astra",
                                "effort": "medium",
                                "harness": "codex_exec",
                                "allow_nested_subagents": True,
                            }
                        ],
                    },
                }
            },
        }),
        encoding="utf-8",
    )
    snap = read_resources(valid_res)
    unmapped_nested = [
        d for d in snap["diagnostics"]
        if d.get("code") == "RESOURCE_FIELD_UNMAPPED" and "allow_nested_subagents" in d.get("pointer", "")
    ]
    assert unmapped_nested == [], f"allow_nested_subagents must be a first-class pool field: {snap['diagnostics']!r}"

    for bad_value in ("yes", 1):
        bad_res = tmp_path / f"bad-resources-{type(bad_value).__name__}.json"
        bad_res.write_text(
            json.dumps({
                "schemaVersion": 1,
                "groups": {
                    "local": {
                        "maxConcurrent": 1,
                        "pool": {
                            "test": [
                                {
                                    "model": "gpt-6-astra",
                                    "effort": "medium",
                                    "harness": "codex_exec",
                                    "allow_nested_subagents": bad_value,
                                }
                            ]
                        },
                    }
                },
            }),
            encoding="utf-8",
        )
        with pytest.raises(ResourceError) as res_err:
            read_resources(bad_res)
        assert res_err.value.code == "RESOURCE_CONFIG_INVALID", res_err.value.as_dict()
        report = inspect_schema(bad_res)
        assert report["valid"] is False
        assert report["diagnostics"][0]["code"] == "RESOURCE_CONFIG_INVALID"

    # 3) Real `LocalDelivery` subprocess tests with mock `codex` binary recording actual CLI args.
    mock_bin_dir = tmp_path / "mock-bin"
    log_path = tmp_path / "codex-invocations.jsonl"
    mock_smart = _make_executable(
        mock_bin_dir / "codex",
        f"""
import json, os, subprocess, sys
from pathlib import Path

args = sys.argv[1:]
if args == ['--version']:
    print('codex-cli 0.174.0')
    raise SystemExit(0)
if args in (['--help'], ['exec', '--help']):
    print('exec --json --sandbox -C -m')
    raise SystemExit(0)

Path({str(log_path)!r}).parent.mkdir(parents=True, exist_ok=True)
with Path({str(log_path)!r}).open('a', encoding='utf-8') as stream:
    stream.write(json.dumps({{'argv': args}}) + '\\n')

if '-C' in args:
    os.chdir(args[args.index('-C') + 1])

branch = subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip()
folder = 'a' if 'default' in branch else ('b' if 'inv' in branch else 'c')
Path(folder).mkdir(exist_ok=True)
(Path(folder) / 'f.txt').write_text('updated ' + branch + '\\n', encoding='utf-8')
print(json.dumps({{'type': 'thread.started', 'thread_id': 'm11-t'}}), flush=True)
print(json.dumps({{'type': 'turn.completed'}}), flush=True)
""",
    )
    monkeypatch.setenv("PATH", f"{mock_bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    daemon_resources = tmp_path / "daemon-resources.json"
    daemon_resources.write_text(
        json.dumps({
            "schemaVersion": 1,
            "groups": {
                "default_nested_off": {
                    "maxConcurrent": 2,
                    "pool": {
                        "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                    },
                },
                "pool_nested_on": {
                    "maxConcurrent": 2,
                    "pool": {
                        "test": [
                            {
                                "model": "gpt-6-astra",
                                "effort": "medium",
                                "harness": "codex_exec",
                                "allow_nested_subagents": True,
                            }
                        ],
                    },
                },
            },
        }),
        encoding="utf-8",
    )

    def read_logs():
        return [json.loads(line)["argv"] for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    with TemporaryDirectory(prefix="cc-m11-r35-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, daemon_resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            base = commit_files(repo, {"a/f.txt": "1\n", "b/f.txt": "2\n", "c/f.txt": "3\n"})
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-codex",
                observation={"signal": "HOST_EXPOSED", "source": "m11-fixture", "harness": "codex_exec"},
            )
            daemon.cli(
                "project.register",
                scope_id="r35",
                request_id="reg-r35",
                expected_absent=True,
                repository_id="r35-repo",
                name="R35 Anti-Nesting Live",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="r35",
                request_id="base-r35",
                expected_revision=0,
                baseline={"requirements": ["COCO-BETA-R35"]},
                raw_message="Approve R35 live baseline.",
                actor_id="owner",
            )
            baseline_ref = daemon.cli("project.status", scope_id="r35")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="r35",
                request_id="plan-r35",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=[
                    task("t-default", owned_paths=["a"])
                    | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("t-inv-allow", owned_paths=["b"])
                    | {"role": "test", "kind": "verification", "deliver_to": "local"},
                    task("t-pool-allow", owned_paths=["c"])
                    | {"role": "test", "kind": "verification", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="r35", request_id="start-r35", expected_revision=0)

            def run_and_wait(task_id, group, *, invocation=None):
                rec = daemon.cli("task.get", scope_id="r35", task_id=task_id)
                payload = {
                    "scope_id": "r35",
                    "request_id": f"disp-{task_id}",
                    "task_id": task_id,
                    "expected_revision": rec["task_revision"],
                    "config_groups": [group],
                    "workspace_prepare": {"branch": f"coco/{task_id}", "base_commit": base},
                }
                if invocation is not None:
                    payload["invocation"] = invocation
                disp = daemon.cli("task.dispatch", **payload)["result"]
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    st = daemon.cli("subagent.status", scope_id="r35", attempt_id=disp["attempt_id"])
                    if st["state"] in {"SUCCEEDED", "FAILED", "SUSPECT", "CANCELLED"}:
                        assert st["state"] == "SUCCEEDED", st
                        return st
                    time.sleep(0.05)
                pytest.fail(f"Attempt for {task_id} timed out")

            # Case A: Default `codex_exec` invocation -> passes `["--disable", "multi_agent"]`.
            run_and_wait(
                "t-default",
                "default_nested_off",
                invocation={"mode": "cli", "adapter": "codex_exec", "binary": str(mock_smart), "harness_family": "codex"},
            )
            logs_a = read_logs()
            assert len(logs_a) == 1
            assert _has_disable_multi_agent(logs_a[-1]), (
                f"Default codex_exec invocation must pass ['--disable', 'multi_agent'], got: {logs_a[-1]!r}"
            )

            # Case B: Explicit `allow_nested_subagents=True` in `invocation` -> omits `--disable multi_agent`.
            run_and_wait(
                "t-inv-allow",
                "default_nested_off",
                invocation={
                    "mode": "cli",
                    "adapter": "codex_exec",
                    "binary": str(mock_smart),
                    "harness_family": "codex",
                    "allow_nested_subagents": True,
                },
            )
            logs_b = read_logs()
            assert len(logs_b) == 2
            assert not _has_disable_multi_agent(logs_b[-1]) and "multi_agent" not in logs_b[-1], (
                f"invocation allow_nested_subagents=True must omit '--disable multi_agent', got: {logs_b[-1]!r}"
            )

            # Case C: `resources.json` pool entry `allow_nested_subagents=True` (invocation omitted!) -> omits `--disable multi_agent`.
            run_and_wait("t-pool-allow", "pool_nested_on", invocation=None)
            logs_c = read_logs()
            assert len(logs_c) == 3
            assert not _has_disable_multi_agent(logs_c[-1]) and "multi_agent" not in logs_c[-1], (
                f"resources.json pool allow_nested_subagents=True must omit '--disable multi_agent', got: {logs_c[-1]!r}"
            )
        finally:
            daemon.close()


def test_r35_codex_exec_develop_prompt_injects_discipline_and_locked_intent_before_oracle(tmp_path):
    log_path = tmp_path / "develop-codex-argv.jsonl"
    mock_codex = _make_mock_codex(
        tmp_path / "mock-codex",
        log_path,
        write_file_rel="src/app.py",
        write_content="THEME = 'light'\n",
    )
    resources = tmp_path / "resources.json"
    resources.write_text(
        json.dumps({
            "schemaVersion": 1,
            "groups": {
                "local": {
                    "maxConcurrent": 2,
                    "pool": {
                        "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                        "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                    },
                }
            },
        }),
        encoding="utf-8",
    )
    with TemporaryDirectory(prefix="cc-m11-prompt-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, resources)
        try:
            daemon.start()
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "--initial-branch=main")
            base = commit_files(repo, {"src/app.py": "THEME = None\n"})

            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-1",
                observation={"signal": "HOST_EXPOSED", "source": "m11-fixture", "harness": "codex_exec"},
            )
            daemon.cli(
                "project.register",
                scope_id="r35p",
                request_id="reg-1",
                expected_absent=True,
                repository_id="r35p-repo",
                name="R35 Prompt Injection",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )
            daemon.cli(
                "baseline.confirm",
                scope_id="r35p",
                request_id="base-1",
                expected_revision=0,
                baseline={"requirements": ["COCO-BETA-R35", "COCO-BETA-R37"]},
                raw_message="Approve R35 prompt test baseline.",
                actor_id="owner",
            )
            baseline_ref = daemon.cli("project.status", scope_id="r35p")["project"]["baseline_ref"]
            daemon.cli(
                "plan.commit",
                scope_id="r35p",
                request_id="plan-1",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=[
                    task("t-oracle", owned_paths=["docs"])
                    | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                    task("t-dev", owned_paths=["src"])
                    | {"role": "develop", "kind": "change", "deliver_to": "local"},
                ],
            )
            daemon.cli("run.start", scope_id="r35p", request_id="start-1", expected_revision=0)

            # Produce a real Oracle document via stdio_file on `t-oracle`.
            oracle_body = "# Acceptance Oracle\n\nTheme toggle must default to light mode and persist.\n"
            t_oracle_rec = daemon.cli("task.get", scope_id="r35p", task_id="t-oracle")
            disp_oracle = daemon.cli(
                "task.dispatch",
                scope_id="r35p",
                request_id="disp-oracle",
                task_id="t-oracle",
                expected_revision=t_oracle_rec["task_revision"],
                config_groups=["local"],
                invocation={
                    "mode": "cli",
                    "adapter": "stdio_file",
                    "harness_family": "stdio",
                    "command": [sys.executable, "-c", f"print({oracle_body!r})"],
                },
            )["result"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                st = daemon.cli("subagent.status", scope_id="r35p", attempt_id=disp_oracle["attempt_id"])
                if st["state"] in {"SUCCEEDED", "FAILED", "SUSPECT"}:
                    assert st["state"] == "SUCCEEDED", st
                    break
                time.sleep(0.05)

            t_oracle_done = daemon.cli("task.get", scope_id="r35p", task_id="t-oracle")
            manifest = json.loads(
                daemon.cli("object.get", scope_id="r35p", object_ref=t_oracle_done["output_manifest_ref"])["content"]
            )
            oracle_ref = manifest["outputs"][0]["ref"]
            review_ref = daemon.cli(
                "object.put", scope_id="r35p", request_id="rev-1", content="Leader reviewed oracle & locked intent."
            )["result"]["object_ref"]

            # Register frozen Oracle WITH `intent_decisions` and `acceptance_checks`.
            intent_decisions = [
                {
                    "topic": "default_theme",
                    "decision": "Start in light mode with explicit dark toggle",
                    "source": "user_explicit",
                },
                {
                    "topic": "state_storage",
                    "decision": "Persist selected theme in localStorage key theme_v1",
                    "source": "agent_default",
                },
            ]
            acceptance_checks = [
                "Theme button toggles data-theme between light and dark",
                "Page reload restores persisted theme_v1 without console errors",
            ]
            daemon.cli(
                "oracle.register",
                scope_id="r35p",
                request_id="reg-oracle",
                task_id="t-oracle",
                expected_revision=t_oracle_done["task_revision"],
                author_attempt_id=t_oracle_done["current_attempt_id"],
                oracle_id="oracle-r35",
                content_ref=oracle_ref,
                review_ref=review_ref,
                target_task_ids=["t-dev"],
                intent_decisions=intent_decisions,
                acceptance_checks=acceptance_checks,
            )

            # Dispatch Develop worker via default `codex_exec` (anti-nesting enabled by default).
            t_dev_rec = daemon.cli("task.get", scope_id="r35p", task_id="t-dev")
            disp_dev = daemon.cli(
                "task.dispatch",
                scope_id="r35p",
                request_id="disp-dev",
                task_id="t-dev",
                expected_revision=t_dev_rec["task_revision"],
                config_groups=["local"],
                workspace_prepare={"branch": "coco/t-dev", "base_commit": base},
                invocation={
                    "mode": "cli",
                    "adapter": "codex_exec",
                    "binary": str(mock_codex),
                    "harness_family": "codex",
                },
            )["result"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                st = daemon.cli("subagent.status", scope_id="r35p", attempt_id=disp_dev["attempt_id"])
                if st["state"] in {"SUCCEEDED", "FAILED", "SUSPECT"}:
                    assert st["state"] == "SUCCEEDED", st
                    break
                time.sleep(0.05)

            recorded = [json.loads(line)["argv"] for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            assert len(recorded) == 1, recorded
            argv = recorded[0]
            assert _has_disable_multi_agent(argv), argv
            prompt = argv[-1]

            # 1) Direct-execution anti-nesting discipline guidance must be present.
            assert re.search(
                r"(?:do not|never|avoid|without|no|禁止|不要|不派生).{0,80}(?:sub-?agent|spawn|nest|recursive|sub-?orchestrat|子代理|子编排)",
                prompt,
                re.IGNORECASE | re.DOTALL,
            ), f"Expected direct-execution anti-nesting discipline guidance in prompt:\n{prompt}"

            # 2) `Locked Intent Decisions` and `Mandatory Acceptance Checks` must appear strictly BEFORE `Reviewed Oracle:`.
            assert "Reviewed Oracle:" in prompt, prompt
            assert "Locked Intent Decisions" in prompt, prompt
            assert "Mandatory Acceptance Checks" in prompt, prompt
            oracle_pos = prompt.index("Reviewed Oracle:")
            intent_pos = prompt.index("Locked Intent Decisions")
            checks_pos = prompt.index("Mandatory Acceptance Checks")
            assert intent_pos < oracle_pos, f"Locked Intent Decisions must precede Reviewed Oracle:\n{prompt}"
            assert checks_pos < oracle_pos, f"Mandatory Acceptance Checks must precede Reviewed Oracle:\n{prompt}"

            pre_oracle = prompt[:oracle_pos]
            for item in intent_decisions:
                assert item["topic"] in pre_oracle, pre_oracle
                assert item["decision"] in pre_oracle, pre_oracle
                assert item["source"] in pre_oracle, pre_oracle
            for check in acceptance_checks:
                assert check in pre_oracle, pre_oracle
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R36: Multi-ecosystem native verification.local (`pytest` + `node_test`)
# =============================================================================


def test_r36_pure_node_esm_auto_selects_node_test_passes_and_normalizes_portable_metadata(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _NodeDelivery(harness, tmp_path / "node-repo", scope="m11-r36-pass")
        p.produce_git("test-node", {"tests/demo.test.mjs": NODE_TEST_PASS})
        p.register_oracle("oracle-node-pass")
        p.produce_git("dev-node", {"src/math.mjs": NODE_MATH_GOOD})

        # Default `test_runner` (omitted -> "auto"), NO `python_executable`, NO `node_executable`.
        result = p.write(
            "verification.local",
            test_task_id="test-node",
            develop_task_id="dev-node",
            wall_seconds=30,
        )
        assert result["status"] == "PASSED", result
        assert result["delivery_outcome"] == "completed_local", result
        assert result.get("test_runner") == "node_test", result
        assert result["required_cases_mode"] == "auto_discovered_all_tests", result
        assert set(result["required_cases"]) == {"adds positive numbers", "subtracts cleanly"}, result
        assert _case_matches(result["passed_cases"], "adds positive numbers"), result
        assert _case_matches(result["passed_cases"], "subtracts cleanly"), result
        assert result["failed_cases"] == [], result
        assert result["skipped_cases"] == [], result
        assert isinstance(result["tool_versions"].get("node"), str) and result["tool_versions"]["node"].strip(), result
        assert isinstance(result["tool_versions"].get("git"), str) and result["tool_versions"]["git"].strip(), result
        assert isinstance(result["combined_tree"], str) and len(result["combined_tree"]) >= 40, result
        assert len(result["stdout_sha256"]) == 64 and len(result["stderr_sha256"]) == 64, result
        assert result["isolation"]["coco_home_tmp_isolated"] is True, result["isolation"]
        assert result["isolation"]["cleaned_up"] is True, result["isolation"]

        # Portable evidence object must pass `local_verification_evidence_metadata` normalization.
        evidence = json.loads(p.read("object.get", object_ref=result["evidence_ref"])["content"])
        normalized = local_verification_evidence_metadata(evidence)
        assert normalized is not None, f"local_verification_evidence_metadata rejected node_test evidence: {evidence!r}"
        assert normalized["command"][0] == "node", normalized["command"]
        assert p.read("project.brief")["project_summary"]["local_delivery_complete"] is True
    finally:
        harness.controller.close()


def test_r36_node_test_failure_retry_context_excerpt_and_skipped_case_fail_closed(tmp_path):
    # Part 1: Failing Node test -> VERIFICATION_TESTS_FAILED + rich Node failure_excerpt in retry_context.
    fail_root = tmp_path / "fail-case"
    fail_root.mkdir()
    harness_fail = ControllerFixture(fail_root)
    try:
        p = _NodeDelivery(harness_fail, tmp_path / "fail-repo", scope="m11-r36-fail")
        p.produce_git("test-node", {"tests/demo.test.mjs": NODE_TEST_PASS})
        p.register_oracle("oracle-node-fail")
        p.produce_git("dev-node", {"src/math.mjs": NODE_MATH_BUGGY})

        failed = p.write(
            "verification.local",
            test_task_id="test-node",
            develop_task_id="dev-node",
            test_targets=["tests/demo.test.mjs"],
            wall_seconds=30,
        )
        assert failed["status"] == "FAILED", failed
        assert failed["failure_class"] == "VERIFICATION_TESTS_FAILED", failed
        assert failed.get("test_runner") == "node_test", failed
        assert _case_matches(failed["failed_cases"], "adds positive numbers"), failed

        dev_rec = p.get("dev-node")
        p.write(
            "task.retry",
            task_id="dev-node",
            expected_revision=dev_rec["revision"],
            reason="Fix failing Node add() implementation",
        )
        retry_attempt = p.dispatch("dev-node")
        ctx = json.loads(p.read("object.get", object_ref=retry_attempt["context_ref"])["content"])
        retry_ctx = ctx.get("retry_context")
        assert isinstance(retry_ctx, dict), ctx
        fv = retry_ctx.get("failed_verification")
        assert isinstance(fv, dict), retry_ctx
        assert fv["failure_class"] == "VERIFICATION_TESTS_FAILED", fv
        assert _case_matches(fv["failed_cases"], "adds positive numbers"), fv
        excerpt = fv.get("failure_excerpt") or ""
        assert excerpt.strip(), fv
        assert "adds positive numbers" in excerpt, excerpt
        assert any(token in excerpt for token in ("AssertionError", "ERR_ASSERTION", "not ok", "✖", "-1 !== 5")), (
            f"Expected Node assertion/failure details in failure_excerpt:\n{excerpt}"
        )
    finally:
        harness_fail.controller.close()

    # Part 2: Skipped auto-discovered Node test fails closed with VERIFICATION_REQUIRED_CASES_MISSING.
    skip_root = tmp_path / "skip-case"
    skip_root.mkdir()
    harness_skip = ControllerFixture(skip_root)
    try:
        p_skip = _NodeDelivery(harness_skip, tmp_path / "skip-repo", scope="m11-r36-skip")
        p_skip.produce_git("test-node", {"tests/demo.test.mjs": NODE_TEST_WITH_SKIP})
        p_skip.register_oracle("oracle-node-skip")
        p_skip.produce_git("dev-node", {"src/math.mjs": NODE_MATH_GOOD})

        skipped_res = p_skip.write(
            "verification.local",
            test_task_id="test-node",
            develop_task_id="dev-node",
            test_targets=["tests/demo.test.mjs"],
            wall_seconds=30,
        )
        assert skipped_res["status"] == "FAILED", skipped_res
        assert skipped_res["failure_class"] == "VERIFICATION_REQUIRED_CASES_MISSING", skipped_res
        assert skipped_res["required_cases_mode"] == "auto_discovered_all_tests", skipped_res
        assert "skipped_case" in skipped_res["required_cases"], skipped_res
        assert "skipped_case" in skipped_res["missing_required_cases"], skipped_res
        assert _case_matches(skipped_res["skipped_cases"], "skipped_case"), skipped_res
    finally:
        harness_skip.controller.close()


def test_r36_verification_local_runner_validation_node_version_gate_and_python_compat(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = M9Delivery(
            harness,
            tmp_path / "py-repo",
            scope="m11-r36-compat",
            tasks=[
                task("test-py", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-py", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )

        # 1) Public contract exposes optional `test_runner` and `node_executable`.
        contract = p.call("command.contract", {"scope_id": "authority", "command": "verification.local"})
        assert {"test_runner", "node_executable"} <= set(contract["optional_fields"]), contract
        assert contract["fields"]["test_runner"]["type"] == "string", contract["fields"]
        assert contract["fields"]["node_executable"]["type"] == "string", contract["fields"]

        p.produce_git("test-py", {"tests/test_v1.py": R1_TEST_SUITE})
        p.register_oracle_from_task("test-py", oracle_id="oracle-py", target_task_ids=["dev-py"])
        p.produce_git("dev-py", {"src/__init__.py": R1_IMPL})

        real_node = shutil.which("node")
        assert real_node, "Host must have `node` available to validate runner conflict checks"

        # 2) Conflicting / invalid runner combinations must fail with INPUT_INVALID (NOT unknown_fields).
        invalid_payloads = [
            {"test_runner": "unknown"},
            {"test_runner": "node_test", "python_executable": sys.executable},
            {"test_runner": "pytest", "node_executable": real_node},
            {"test_runner": "node_test", "node_executable": str(tmp_path / "absent-node")},
        ]
        for extra in invalid_payloads:
            with pytest.raises(DeliveryError) as exc_info:
                p.write(
                    "verification.local",
                    test_task_id="test-py",
                    develop_task_id="dev-py",
                    wall_seconds=30,
                    **extra,
                )
            err = exc_info.value
            assert err.code == "INPUT_INVALID", (extra, err.as_dict())
            unknown = err.details.get("unknown_fields") or []
            assert "/test_runner" not in unknown and "/node_executable" not in unknown, (extra, err.as_dict())

        # 3) Node < 22 fails cleanly with TEST_RUNNER_UNAVAILABLE + actionable `recoverable_action`.
        old_node = _make_executable(
            tmp_path / "old-node",
            "import sys\nif sys.argv[1:] == ['--version']:\n    print('v20.11.0')\n    raise SystemExit(0)\nraise SystemExit(1)\n",
        )
        with pytest.raises(DeliveryError) as old_err:
            p.write(
                "verification.local",
                test_task_id="test-py",
                develop_task_id="dev-py",
                test_runner="node_test",
                node_executable=str(old_node),
                wall_seconds=30,
            )
        assert old_err.value.code == "TEST_RUNNER_UNAVAILABLE", old_err.value.as_dict()
        assert isinstance(old_err.value.details.get("recoverable_action"), str) and old_err.value.details[
            "recoverable_action"
        ].strip(), old_err.value.as_dict()

        # 4) Backward compatibility: Python `.py` test commit with default `test_runner` selects `pytest`.
        py_res = p.write(
            "verification.local",
            test_task_id="test-py",
            develop_task_id="dev-py",
            test_targets=["tests/test_v1.py"],
            wall_seconds=30,
        )
        assert py_res["status"] == "PASSED", py_res
        assert py_res.get("test_runner") == "pytest", py_res
        assert py_res["delivery_outcome"] == "completed_local", py_res
        py_evidence = json.loads(p.read("object.get", object_ref=py_res["evidence_ref"])["content"])
        py_norm = local_verification_evidence_metadata(py_evidence)
        assert py_norm is not None and py_norm["command"][0] == "python", py_norm
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R37: Intent/Acceptance Lock, `oracle.bind`, and `coco-ui-probe`
# =============================================================================


def test_r37_oracle_intent_decisions_and_acceptance_checks_persistence_and_validation(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v1", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m11-r37-intent", tasks=tasks)

        # 1) Public contracts for `oracle.register` and `oracle.draft` expose both optional arrays.
        for cmd_name in ("oracle.register", "oracle.draft"):
            contract = p.call("command.contract", {"scope_id": "authority", "command": cmd_name})
            assert {"intent_decisions", "acceptance_checks"} <= set(contract["optional_fields"]), (cmd_name, contract)
            assert contract["fields"]["intent_decisions"]["type"] == "array", contract["fields"]
            assert contract["fields"]["acceptance_checks"]["type"] == "array", contract["fields"]

        p.produce_git(
            "test-v1",
            {
                "docs/oracle.md": "# R37 Oracle\n\nValidates port ranges.\n",
                "tests/test_v1.py": R1_TEST_SUITE,
            },
        )
        out_ref = p.outputs("test-v1")[0]["ref"]
        author = p.get("test-v1")
        review_ref = p.object("Leader reviewed oracle intent & acceptance checks.")

        decisions = [
            {"topic": "port_bounds", "decision": "Accept 1..65535 only", "source": "user_explicit"},
            {"topic": "bool_handling", "decision": "Reject Python booleans", "source": "agent_default"},
        ]
        checks = [
            "valid_port(1) and valid_port(65535) return True",
            "valid_port(0) and valid_port(True) return False",
        ]

        # 2) Invalid structures rejected with INPUT_INVALID + exact `field_path` on BOTH register and draft.
        bad_cases = [
            (
                {"intent_decisions": [{"topic": "port", "decision": "1..65535", "source": "guessed"}]},
                "/intent_decisions",
            ),
            (
                {"intent_decisions": [{"topic": "   ", "decision": "1..65535", "source": "user_explicit"}]},
                "/intent_decisions",
            ),
            (
                {"intent_decisions": [{"topic": "port", "decision": "", "source": "agent_default"}]},
                "/intent_decisions",
            ),
            (
                {"acceptance_checks": ["valid check", "   "]},
                "/acceptance_checks",
            ),
        ]
        for cmd_name in ("oracle.register", "oracle.draft"):
            for bad_extra, expected_prefix in bad_cases:
                payload = {
                    "scope_id": p.scope,
                    "request_id": f"bad-{cmd_name}-{expected_prefix}-{len(str(bad_extra))}",
                    "task_id": "test-v1",
                    "expected_revision": author["task_revision"],
                    "author_attempt_id": author["current_attempt_id"],
                    "content_ref": out_ref,
                    "oracle_id": "oracle-invalid",
                    "target_task_ids": ["develop"],
                    **bad_extra,
                }
                if cmd_name == "oracle.register":
                    payload["review_ref"] = review_ref
                with pytest.raises(DeliveryError) as exc_info:
                    p.call(cmd_name, payload)
                err = exc_info.value
                assert err.code == "INPUT_INVALID", (cmd_name, bad_extra, err.as_dict())
                field_path = err.details.get("field_path") or ""
                assert field_path.startswith(expected_prefix), (cmd_name, bad_extra, err.as_dict())
                unknown = err.details.get("unknown_fields") or []
                assert expected_prefix not in unknown, (cmd_name, bad_extra, err.as_dict())

        # 3) Valid `oracle.register` persists and exposes in `project.brief(include_details=True)`.
        reg = p.write(
            "oracle.register",
            task_id="test-v1",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=out_ref,
            review_ref=review_ref,
            oracle_id="oracle-reg",
            target_task_ids=["develop"],
            intent_decisions=decisions,
            acceptance_checks=checks,
        )
        assert reg["intent_decisions"] == decisions, reg
        assert reg["acceptance_checks"] == checks, reg

        # 4) Valid `oracle.draft` -> `oracle.review(outcome="accepted")` preserves both fields.
        draft = p.write(
            "oracle.draft",
            task_id="test-v1",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=out_ref,
            oracle_id="oracle-draft",
            target_task_ids=["develop"],
            intent_decisions=decisions,
            acceptance_checks=checks,
        )
        assert draft["intent_decisions"] == decisions, draft
        assert draft["acceptance_checks"] == checks, draft
        reviewed = p.write(
            "oracle.review",
            oracle_id="oracle-draft",
            expected_revision=draft["revision"],
            review_ref=review_ref,
            outcome="accepted",
        )
        assert reviewed["state"] == "frozen"
        assert reviewed["intent_decisions"] == decisions, reviewed
        assert reviewed["acceptance_checks"] == checks, reviewed

        brief = p.read("project.brief", include_details=True)
        by_id = {row["oracle_id"]: row for row in brief["details"]["oracles"]}
        for oid in ("oracle-reg", "oracle-draft"):
            assert by_id[oid].get("intent_decisions") == decisions, by_id[oid]
            assert by_id[oid].get("acceptance_checks") == checks, by_id[oid]
    finally:
        harness.controller.close()


def test_r37_oracle_bind_same_spec_hotfix_flow_and_brief_recommendation(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v1", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m11-r37-bind", tasks=tasks)

        # 1) `oracle.bind` is listed in `command.list` and exposes its exact contract.
        all_cmds = p.call("command.list", {"scope_id": "authority"})
        listed_names = {entry["command"] for entry in all_cmds["commands"]}
        assert "oracle.bind" in listed_names, listed_names

        oracle_cmds = p.call("command.list", {"scope_id": "authority", "category": "oracle"})
        assert "oracle.bind" in {entry["command"] for entry in oracle_cmds["commands"]}

        bind_contract = p.call("command.contract", {"scope_id": "authority", "command": "oracle.bind"})
        assert bind_contract["command"] == "oracle.bind"
        assert set(bind_contract["required_fields"]) == {
            "scope_id",
            "request_id",
            "oracle_id",
            "expected_revision",
            "target_task_ids",
        }, bind_contract
        assert "run_id" in bind_contract["optional_fields"], bind_contract

        # 2) Round 1 completes `test-v1` and `develop` -> both `DONE` (`completed_local`).
        p.produce_git(
            "test-v1",
            {
                "docs/oracle.md": "# Port Oracle\n\nAccept 1..65535.\n",
                "tests/test_v1.py": R1_TEST_SUITE,
            },
        )
        oracle_v1 = p.register_oracle_from_task("test-v1", oracle_id="oracle-v1", target_task_ids=["develop"])
        p.produce_git("develop", {"src/__init__.py": R1_IMPL})
        r1 = p.write(
            "verification.local",
            test_task_id="test-v1",
            develop_task_id="develop",
            test_targets=["tests/test_v1.py"],
            wall_seconds=30,
        )
        assert r1["status"] == "PASSED" and r1["delivery_outcome"] == "completed_local", r1
        assert p.get("test-v1")["state"] == "DONE"
        assert p.get("develop")["state"] == "DONE"

        # 3) Same-spec hotfix: add `dev-hotfix` via `change.propose` -> `decision.submit` -> `change.apply`.
        p.apply_change(
            change_id="hotfix-1",
            new_tasks=[
                {
                    "task_id": "dev-hotfix",
                    "role": "develop",
                    "kind": "change",
                    "goal": "Hotfix valid_port implementation with cleaner docstring",
                    "owned_paths": ["src"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
        )
        assert p.get("dev-hotfix")["state"] == "READY"
        assert p.get("dev-hotfix").get("oracle_ref") is None

        # 4) `project.brief` emits zero-placeholder `BIND_EXISTING_ORACLE` for `dev-hotfix`.
        brief_before_bind = p.read("project.brief")
        _, bind_cmd, bind_payload = _find_action(brief_before_bind, "BIND_EXISTING_ORACLE")
        assert bind_cmd == "oracle.bind", (bind_cmd, bind_payload)
        assert bind_payload["oracle_id"] == "oracle-v1", bind_payload
        assert bind_payload["expected_revision"] == oracle_v1["revision"], bind_payload
        assert "dev-hotfix" in bind_payload["target_task_ids"], bind_payload
        assert isinstance(bind_payload.get("request_id"), str) and bind_payload["request_id"].strip()
        assert "<" not in json.dumps(bind_payload), f"BIND_EXISTING_ORACLE must have zero placeholders: {bind_payload!r}"

        # Execute the `BIND_EXISTING_ORACLE` command verbatim!
        bound_oracle = p.call(bind_cmd, deepcopy(bind_payload))["result"]
        assert "dev-hotfix" in bound_oracle["task_ids"], bound_oracle
        assert p.get("dev-hotfix")["oracle_ref"] == "oracle-v1"

        # 5) `project.brief` now recommends `DISPATCH_TASK` for `dev-hotfix` on `test-v1`'s shared base commit.
        brief_after_bind = p.read("project.brief")
        assert "BIND_EXISTING_ORACLE" not in _action_codes(brief_after_bind)
        _, disp_cmd, disp_payload = _find_action(brief_after_bind, "DISPATCH_TASK")
        assert disp_cmd == "task.dispatch" and disp_payload["task_id"] == "dev-hotfix", disp_payload
        assert disp_payload["workspace_prepare"]["base_commit"] == p.base, disp_payload

        # Produce hotfix Develop commit and verify against the ALREADY-DONE `test-v1`!
        hotfix_impl = (
            '"""Hotfix valid_port implementation."""\n\n'
            "def valid_port(port: int) -> bool:\n"
            "    return type(port) is int and 1 <= port <= 65535\n"
        )
        hotfix_sha, _ = p.produce_git(
            "dev-hotfix",
            {"src/__init__.py": hotfix_impl},
            workspace_prepare=disp_payload["workspace_prepare"],
        )
        assert p.get("test-v1")["state"] == "DONE"

        r2 = p.write(
            "verification.local",
            test_task_id="test-v1",
            develop_task_id="dev-hotfix",
            test_targets=["tests/test_v1.py"],
            wall_seconds=30,
        )
        assert r2["status"] == "PASSED", r2
        assert r2["delivery_outcome"] == "completed_local", r2
        assert r2["develop_commit"] == hotfix_sha
        assert r2["closed_task_ids"] == ["dev-hotfix"]
        assert p.get("dev-hotfix")["state"] == "DONE"
        assert p.read("project.brief")["project_summary"]["local_delivery_complete"] is True
    finally:
        harness.controller.close()


def test_r37_oracle_bind_negative_boundaries_draft_cross_spec_and_permissions(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v1", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-peer", owned_paths=["src_peer"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m11-r37-neg", tasks=tasks)
        p.produce_git("test-v1", {"docs/oracle.md": "# Oracle\n", "tests/test_v1.py": R1_TEST_SUITE})
        out_ref = p.outputs("test-v1")[0]["ref"]
        author = p.get("test-v1")

        # 1) Non-frozen / draft Oracle rejected with STATE_CONFLICT.
        draft_oracle = p.write(
            "oracle.draft",
            task_id="test-v1",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=out_ref,
            oracle_id="oracle-draft-only",
            target_task_ids=["develop"],
        )
        assert draft_oracle["state"] == "draft"
        with pytest.raises(DeliveryError) as draft_err:
            p.write(
                "oracle.bind",
                oracle_id="oracle-draft-only",
                expected_revision=draft_oracle["revision"],
                target_task_ids=["dev-peer"],
            )
        assert draft_err.value.code == "STATE_CONFLICT", draft_err.value.as_dict()

        # Freeze a valid Oracle for baseline 1.
        frozen_oracle = p.register_oracle_from_task("test-v1", oracle_id="oracle-frozen", target_task_ids=["develop"])

        # 2) Non-leader and delegated callers rejected with PERMISSION_REQUIRED.
        unauthorized_callers = [
            Caller("worker-dev", "develop", p.scope, task_id="dev-peer", delegated=False),
            Caller("worker-test", "test", p.scope, task_id="test-v1", delegated=False),
            Caller("delegated-leader", "leader", p.scope, task_id="dev-peer", delegated=True),
        ]
        for bad_caller in unauthorized_callers:
            with pytest.raises(DeliveryError) as perm_err:
                p.write(
                    "oracle.bind",
                    caller=bad_caller,
                    oracle_id="oracle-frozen",
                    expected_revision=frozen_oracle["revision"],
                    target_task_ids=["dev-peer"],
                )
            assert perm_err.value.code == "PERMISSION_REQUIRED", (bad_caller, perm_err.value.as_dict())

        # 3) Cross-spec (`effective_specs_digest` mismatch) rejected with EVIDENCE_STALE.
        project = p.read("project.status")["project"]
        commit_files(p.repo, {"docs/spec-v2.md": "# New Baseline Spec V2\n"})
        new_head = git(p.repo, "rev-parse", "HEAD")
        snapshot = snapshot_git_specs(str(p.repo), project["spec_profile"], {}, new_head, [], {})
        harness.controller.store.put(
            p.scope,
            "job",
            "resolved-spec-v2",
            {
                "job_id": "resolved-spec-v2",
                "command": "specs.snapshot",
                "status": "SUCCEEDED",
                "result": snapshot,
                "spec_workspace_binding": registered_checkout_digest(project),
            },
            None,
        )
        proposal = p.write(
            "change.propose",
            change_id="chg-new-spec",
            expected_plan_revision=project["plan_revision"],
            expected_baseline_revision=project["baseline_revision"],
            raw_message="Introduce new spec baseline task",
            actor_id="owner",
            baseline={"requirements": ["COCO-BETA-R37-V2"]},
            snapshot_job_ids=["resolved-spec-v2"],
            new_tasks=[
                {
                    "task_id": "dev-new-spec",
                    "role": "develop",
                    "kind": "change",
                    "goal": "Implement V2 spec change",
                    "owned_paths": ["src_v2"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
        )
        decision = p.write(
            "decision.submit",
            decision_id="dec-new-spec",
            expected_revision=project["baseline_revision"],
            kind="change_plan",
            raw_message="Approve V2 spec task",
            actor_id="owner",
            change_id="chg-new-spec",
            proposal_digest=proposal["proposal_digest"],
            task_ids=["dev-new-spec"],
        )
        p.write(
            "change.apply",
            change_id="chg-new-spec",
            expected_revision=proposal["revision"],
            decision_ref=decision["decision_id"],
        )
        new_spec_task = p.get("dev-new-spec")
        assert new_spec_task["effective_specs_digest"] != frozen_oracle["effective_specs_digest"]

        with pytest.raises(DeliveryError) as stale_err:
            p.write(
                "oracle.bind",
                oracle_id="oracle-frozen",
                expected_revision=frozen_oracle["revision"],
                target_task_ids=["dev-new-spec"],
            )
        assert stale_err.value.code == "EVIDENCE_STALE", stale_err.value.as_dict()
        assert p.get("dev-new-spec").get("oracle_ref") is None
    finally:
        harness.controller.close()


def test_r37_coco_ui_probe_entrypoint_security_rejections_and_macos_webkit_render(tmp_path):
    # 1) `pyproject.toml` registers the `coco-ui-probe` CLI script entry pointing to `controller.ui_probe`.
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = (pyproject.get("project") or {}).get("scripts") or {}
    assert "coco-ui-probe" in scripts, scripts
    assert scripts["coco-ui-probe"].startswith("controller.ui_probe:"), scripts["coco-ui-probe"]

    env = _worktree_env()

    def run_probe(*args, timeout=30):
        return subprocess.run(
            [sys.executable, "-m", "controller.ui_probe", *args],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    # 2) Rejects external non-loopback URL (`https://example.com`) with INPUT_INVALID JSON and non-zero exit.
    ext = run_probe("--url", "https://example.com")
    assert ext.returncode != 0, (ext.stdout, ext.stderr)
    ext_json = _parse_probe_json(ext)
    assert ext_json.get("ok") is not True, ext_json
    assert _probe_error_code(ext_json) == "INPUT_INVALID", ext_json

    # 3) Rejects path traversal (`../escape.html`) and nonexistent `--html` with INPUT_INVALID JSON.
    for bad_html in ("../escape.html", str(tmp_path / "does-not-exist.html")):
        bad = run_probe("--html", bad_html)
        assert bad.returncode != 0, (bad_html, bad.stdout, bad.stderr)
        bad_json = _parse_probe_json(bad)
        assert bad_json.get("ok") is not True, bad_json
        assert _probe_error_code(bad_json) == "INPUT_INVALID", (bad_html, bad_json)

    # 4) Real rendering verification on macOS with `swiftc` (or deterministic ENGINE_UNAVAILABLE otherwise).
    clean_html = tmp_path / "clean.html"
    clean_html.write_text(
        "<!doctype html>\n"
        "<html lang='en'><head><meta charset='utf-8'><title>CoCo Clean Probe</title>"
        "<style>html,body{margin:0;padding:16px;font-family:sans-serif;}</style></head>"
        "<body><main><h1 id='probe-badge'>PROBE_OK</h1>"
        "<p>Desktop layout without horizontal overflow.</p>"
        "<button id='btn'>Action</button><a href='#top'>Top</a></main></body></html>\n",
        encoding="utf-8",
    )
    overflow_html = tmp_path / "overflow.html"
    overflow_html.write_text(
        "<!doctype html>\n"
        "<html lang='en'><head><meta charset='utf-8'><title>CoCo Overflow Probe</title>"
        "<style>html,body{margin:0;padding:0;}</style></head>"
        "<body><div style='width:900px;height:80px;background:#ccc;'>Wide content forcing mobile overflow</div>"
        "<button>Tap</button>"
        "<script>console.error('probe-boom-marker');</script>"
        "</body></html>\n",
        encoding="utf-8",
    )

    desktop_png = tmp_path / "desktop-1440x900.png"
    mobile_png = tmp_path / "mobile-390x844.png"

    if sys.platform == "darwin" and shutil.which("swiftc"):
        # Desktop 1440x900 clean render + `--eval-js`.
        desk = run_probe(
            "--html",
            str(clean_html),
            "--viewport",
            "1440x900",
            "--out",
            str(desktop_png),
            "--eval-js",
            "document.querySelector('#probe-badge').textContent",
            timeout=60,
        )
        assert desk.returncode == 0, (desk.stdout, desk.stderr)
        desk_json = _parse_probe_json(desk)
        assert desk_json.get("ok") is True, desk_json
        assert isinstance(desk_json.get("engine"), str) and desk_json["engine"].strip(), desk_json
        assert desktop_png.is_file() and desktop_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert desktop_png.stat().st_size > 100
        assert Path(desk_json["screenshot_path"]).resolve() == desktop_png.resolve(), desk_json
        dm_desk = desk_json["dom_metrics"]
        assert dm_desk["title"] == "CoCo Clean Probe", dm_desk
        assert dm_desk["root_text_len"] > 0, dm_desk
        assert dm_desk["horizontal_overflow"] is False, dm_desk
        assert dm_desk["interactive_count"] >= 2, dm_desk
        assert desk_json["console_errors"] == [], desk_json
        assert desk_json["page_errors"] == [], desk_json
        assert desk_json["eval_result"] == "PROBE_OK", desk_json

        # Mobile 390x844 render with intentional horizontal overflow + `console.error` + `--eval-js`.
        mob = run_probe(
            "--html",
            str(overflow_html),
            "--viewport",
            "390x844",
            "--out",
            str(mobile_png),
            "--eval-js",
            "21 + 21",
            timeout=60,
        )
        assert mob.returncode == 0, (mob.stdout, mob.stderr)
        mob_json = _parse_probe_json(mob)
        assert mob_json.get("ok") is True, mob_json
        assert mobile_png.is_file() and mobile_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert mobile_png.stat().st_size > 100
        assert Path(mob_json["screenshot_path"]).resolve() == mobile_png.resolve(), mob_json
        dm_mob = mob_json["dom_metrics"]
        assert dm_mob["title"] == "CoCo Overflow Probe", dm_mob
        assert dm_mob["horizontal_overflow"] is True, dm_mob
        assert dm_mob["scroll_width"] > dm_mob["client_width"], dm_mob
        assert any("probe-boom-marker" in str(entry) for entry in mob_json["console_errors"]), mob_json
        assert mob_json["eval_result"] in (42, "42"), mob_json
    else:
        unavailable = run_probe("--html", str(clean_html), "--viewport", "1440x900", "--out", str(desktop_png))
        assert unavailable.returncode != 0
        unavail_json = _parse_probe_json(unavailable)
        assert unavail_json.get("ok") is not True
        assert _probe_error_code(unavail_json) == "ENGINE_UNAVAILABLE", unavail_json


# =============================================================================
# COCO-BETA-R38: Skills & role documentation alignment
# =============================================================================


def test_r38_skills_and_role_docs_cover_low_friction_qa_loop_and_preserve_m10_consistency():
    skill_md = (REPO_ROOT / "skills" / "SKILL.md").read_text(encoding="utf-8")
    test_role_md = (REPO_ROOT / "skills" / "roles" / "test.md").read_text(encoding="utf-8")
    develop_role_md = (REPO_ROOT / "skills" / "roles" / "develop.md").read_text(encoding="utf-8")

    # 1) `skills/SKILL.md` covers all new M11 low-friction workflow entrypoints.
    for token in ("wait_for", "include_brief", "node_test", "oracle.bind", "coco-ui-probe"):
        assert token in skill_md, f"Expected {token!r} documented in skills/SKILL.md"

    # Preserve M10 `local` group & `codex_exec` harness consistency in `skills/SKILL.md`.
    heredoc = re.search(
        r'cat\s*>\s*"\$COCO_HOME/resources\.json"\s*<<\'EOF\'\s*(\{.*?\})\s*EOF',
        skill_md,
        re.DOTALL,
    )
    assert heredoc is not None, "Expected resources.json heredoc in skills/SKILL.md"
    cfg = json.loads(heredoc.group(1))
    groups = cfg.get("groups") or {}
    assert "local" in groups and "default" not in groups, groups
    pool = groups["local"].get("pool") or {}
    assert pool, groups["local"]
    for role, entries in pool.items():
        assert isinstance(entries, list) and entries, (role, entries)
        for entry in entries:
            assert entry.get("harness") == "codex_exec", (role, entry)
    assert not re.search(r'"harness"\s*:\s*"codex"', skill_md), (
        "skills/SKILL.md must preserve 'codex_exec' rather than bare 'codex'"
    )
    config_groups = re.findall(r'"config_groups"\s*:\s*(\[[^\]]+\])', skill_md)
    assert config_groups, "Expected task.dispatch config_groups examples in skills/SKILL.md"
    for raw in config_groups:
        assert json.loads(raw) == ["local"], raw

    # 2) `skills/roles/test.md` covers `intent_decisions` and `acceptance_checks`.
    assert "intent_decisions" in test_role_md, "Expected 'intent_decisions' in skills/roles/test.md"
    assert "acceptance_checks" in test_role_md, "Expected 'acceptance_checks' in skills/roles/test.md"

    # 3) `skills/roles/develop.md` covers `coco-ui-probe` visual verification (and rendering/console check).
    assert "coco-ui-probe" in develop_role_md, "Expected 'coco-ui-probe' in skills/roles/develop.md"
    assert re.search(r"渲染|截图|视口|viewport|console|控制台|桌面|移动", develop_role_md, re.IGNORECASE), (
        "Expected visual/rendering/console self-verification guidance in skills/roles/develop.md"
    )
