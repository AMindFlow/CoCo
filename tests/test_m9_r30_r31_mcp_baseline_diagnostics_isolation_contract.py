"""Independent Test Oracle for CoCo M9 (Beta 6) Track B: COCO-BETA-R30 & COCO-BETA-R31.

EXPECTED_RED on the pre-M9 Track B implementation. Real Git repositories, real
`LocalDelivery` daemon + stdio MCP JSON-RPC, real `verification.local` pytest
runs, and real `Controller` transactions. No production code is modified.

Covers:
1. R30.1: `delivery-mcp --help` advertises `--home` with zero writes; over a real
   `LocalDelivery` daemon with clean `COCO_HOME`, minting a project-scoped `leader`
   token strictly via `command.contract("credential.issue")` and launching
   `sys.executable -m mcp_facade --home <daemon.home>` WITHOUT `COCO_HOME` env var
   (only `COCO_TOKEN`) completes MCP stdio `initialize`, `tools/list`, and 3+
   read-only tool calls while strictly preserving `AUTH_REQUIRED` (no token) and
   cross-project / authority scope denial (`PERMISSION_REQUIRED`).
2. R30.2: Explicit complete contracts for `credential.issue`, `session.bind`, and
   `session.yield` (`required_fields`, `optional_fields`, `fields`, `revision_field`,
   runnable `example_payload` verified on first try), plus structured `INPUT_INVALID`
   with exact `field_path` / `missing_fields` / `type_errors` (never `/payload`).
3. R31.1: Round-2 shared Git base auto-selection (`test-r2` gets unintegrated
   Round-1 `PASSED` `develop_commit` `d1`, NOT initial `main`; patched `dev-core`
   with frozen `oracle-r2` gets `d1` and non-colliding `coco/dev-core-r<rev>`,
   NOT existing `coco/dev-core`) in `project.brief`, validated end-to-end.
4. R31.2: Fail-fast base mismatch rejection in `task.dispatch` (`DEPENDENCY_UNSATISFIED`
   with `expected_base_commit`, `provided_base_commit`, `oracle_test_task_id`,
   actionable `recoverable_action`, zero attempts/worktrees/branches created) and
   enriched `verification.local` base mismatch details (`test_base_commit`,
   `develop_base_commit`, `recoverable_action`).
5. R31.3: Rich root-cause `retry_context["failed_verification"]["failure_excerpt"]`
   preserving pytest collection/import/syntax root-cause lines (`ERROR collecting`,
   `ImportPathMismatchError`, `import file mismatch`, `ModuleNotFoundError`,
   `SyntaxError`) ahead of trailing collection summary lines, with secret scrubbing.
6. R31.4: First-screen `project.brief` root-cause surfacing for
   `PR_TREE_MODE_UNSUPPORTED` and `result_error` (plus `diagnostic_ref` and secret
   redaction) directly in BOTH `next_actions` (`RETRY_BLOCKED_TASK` `summary` and
   `command` payload `reason`) AND the blocked task summary (`last_error`), without
   requiring `include_details=True` or `subagent.status`.
7. R31.5: Structured `isolation` (`work_dir_parent`, `work_dir_mode == "0700"`,
   `tmpdir`, `python_executable`, `coco_home_tmp_isolated is True`,
   `cleaned_up is True`, work dir removed from disk) and `required_cases_mode`
   (`"auto_discovered_all_tests"` vs `"explicit"`) on real `verification.local`
   receipts, plus `command.contract("verification.local")` documentation of
   `required_cases` auto-discovery and `skip` semantics.
8. R31.6: Worker `_build_prompt()` instructions stating CoCo's Runner commits
   owned changes (no forced `git commit` against external `.git` index) and
   directing scratch/temp files to `$TMPDIR` without leaving symlinks or temporary
   snapshots in the worktree.
"""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from itertools import count
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from adapters.cli_harnesses import _build_prompt
from controller.errors import DeliveryError
from controller.storage import canonical
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import INVOCATION, commit_files, git
from test_transport_contract import local_delivery, register_project


REPO_ROOT = Path(__file__).resolve().parent.parent

COLLECTION_SECRET = "sk-r31collectionsecret1234567890"
BRIEF_SECRET = "sk-r31briefresulterror1234567890"

R1_TEST_SUITE = (
    "from src import valid_port\n\n"
    "def test_valid_port_bounds():\n"
    "    assert valid_port(1) is True\n"
    "    assert valid_port(65535) is True\n"
    "    assert valid_port(0) is False\n"
    "    assert valid_port(65536) is False\n"
    "    assert valid_port(True) is False\n"
)

R1_IMPL = (
    "def valid_port(port: int) -> bool:\n"
    "    return type(port) is int and 1 <= port <= 65535\n"
)

R2_TEST_SUITE = (
    "from src import is_privileged_port, valid_port\n\n"
    "def test_privileged_port_bounds():\n"
    "    assert valid_port(80) is True\n"
    "    assert is_privileged_port(1) is True\n"
    "    assert is_privileged_port(1023) is True\n"
    "    assert is_privileged_port(1024) is False\n"
    "    assert is_privileged_port(0) is False\n"
)

R2_IMPL = (
    "def valid_port(port: int) -> bool:\n"
    "    return type(port) is int and 1 <= port <= 65535\n\n"
    "def is_privileged_port(port: int) -> bool:\n"
    "    return valid_port(port) and port < 1024\n"
)


# --- Shared helpers & in-process M9 delivery fixture ---


def _worktree_pythonpath():
    existing = os.environ.get("PYTHONPATH", "")
    parts = [str(REPO_ROOT), str(REPO_ROOT / "tests")]
    if existing:
        parts.append(existing)
    return os.pathsep.join(parts)


def _clean_subprocess_env(*, extra=None):
    env = os.environ.copy()
    env.pop("COCO_TOKEN", None)
    env.pop("COCO_HOME", None)
    env["PYTHONPATH"] = _worktree_pythonpath()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


@asynccontextmanager
async def _mcp_stdio_session(daemon, *, args, token=None, coco_home=None):
    env = {
        "PYTHONPATH": _worktree_pythonpath(),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if coco_home is not None:
        env["COCO_HOME"] = str(coco_home)
    if token is not None:
        env["COCO_TOKEN"] = token
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_facade", *args],
        env=env,
    )
    with (daemon.workspace / "mcp.log").open("a", encoding="utf-8") as log:
        async with stdio_client(parameters, errlog=log) as (read, write):
            async with ClientSession(read, write) as session:
                initialized = await session.initialize()
                assert initialized.capabilities.tools is not None
                yield session


def _parse_mcp_error(result):
    assert result.isError, f"Expected MCP error result, got {result.content!r}"
    raw_text = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert "{" in raw_text, f"Expected structured JSON error in MCP ToolError, got {raw_text!r}"
    error, _ = json.JSONDecoder().raw_decode(raw_text[raw_text.index("{"):])
    assert isinstance(error, dict), error
    return error, raw_text


def _parse_cli_action_command(command):
    assert isinstance(command, str) and command.strip(), command
    tokens = shlex.split(command)
    assert tokens and tokens[0] == "deliveryctl", f"Expected deliveryctl CLI command: {command}"
    index = 1
    while index < len(tokens) and tokens[index].startswith("--"):
        index += 2
    assert index < len(tokens), f"Missing command name in: {command}"
    cmd_name = tokens[index]
    assert "--payload" in tokens[index + 1 :], f"Missing --payload in: {command}"
    payload_idx = tokens.index("--payload", index + 1)
    assert payload_idx + 1 < len(tokens), f"Missing payload JSON in: {command}"
    payload = json.loads(tokens[payload_idx + 1])
    assert isinstance(payload, dict), payload
    return cmd_name, payload


def _git_branch_exists(repo, branch_name):
    ref = branch_name if branch_name.startswith("refs/heads/") else f"refs/heads/{branch_name}"
    proc = subprocess.run(
        ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", ref],
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0


class M9Delivery:
    """In-process Controller + real Git repository fixture for M9 R30/R31 contracts."""

    def __init__(self, harness, repo, *, scope="m9-demo", tasks=None, start_run=True):
        self.h = harness
        self.repo = repo
        self.scope = scope
        self.ids = count(1)
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        self.base = commit_files(
            repo,
            {
                "src/__init__.py": "def valid_port(port: int) -> bool:\n    raise NotImplementedError\n",
                "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n',
            },
        )
        self.write(
            "project.register",
            expected_absent=True,
            repository_id=f"local-{scope}",
            name="M9 Local Delivery Fixture",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        self.write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": ["COCO-BETA-R30", "COCO-BETA-R31"]},
            raw_message="Approve M9 local delivery fixture baseline.",
            actor_id="owner",
        )
        if tasks is None:
            tasks = [
                task("test-r1", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ]
        if tasks:
            baseline_ref = self.read("project.status")["project"]["baseline_ref"]
            self.write(
                "plan.commit",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=tasks,
            )
            if start_run:
                self.write("run.start", expected_revision=0)
        self.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m9-oracle-fixture", "harness": "native"},
        )

    @property
    def coco_home(self):
        return self.h.controller.store.root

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
        return self.read(command, caller=caller, request_id=f"m9-{next(self.ids)}", **payload)["result"]

    def get(self, task_id):
        return self.read("task.get", task_id=task_id)

    def object(self, content):
        return self.write("object.put", content=content)["object_ref"]

    def outputs(self, task_id):
        ref = self.get(task_id)["output_manifest_ref"]
        return json.loads(self.read("object.get", object_ref=ref)["content"])["outputs"]

    def dispatch(self, task_id, *, workspace_prepare=None):
        record = self.get(task_id)
        preparation = {}
        if workspace_prepare is not None:
            preparation = {"workspace_prepare": workspace_prepare}
        elif not record.get("workspace"):
            preparation = {"workspace_prepare": {"branch": f"coco/{task_id}", "base_commit": self.base}}
        return self.write(
            "task.dispatch",
            task_id=task_id,
            expected_revision=record["task_revision"],
            config_groups=["g"],
            invocation=INVOCATION,
            max_attempts_per_candidate=4,
            max_total_attempts=4,
            **preparation,
        )["attempt"]

    def produce_git(self, task_id, files, *, workspace_prepare=None):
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
            handle=f"m9-fixture:{task_id}:{begun['attempt_id']}",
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

    def produce_object(self, task_id, content):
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
            handle=f"m9-fixture:{task_id}:{begun['attempt_id']}",
        )
        record = self.get(task_id)
        ref = self.object(content)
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
                "outputs": [{"kind": "object", "ref": ref}],
            },
        )
        ended = self.read("subagent.status", attempt_id=running["attempt_id"])
        assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True
        return ref, ended

    def register_oracle_from_task(self, author_task_id, *, oracle_id, target_task_ids):
        author = self.get(author_task_id)
        content_ref = self.outputs(author_task_id)[0]["ref"]
        review_ref = self.object(f"Leader reviewed {oracle_id} authored by {author_task_id}.")
        oracle = self.write(
            "oracle.register",
            task_id=author_task_id,
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id=oracle_id,
            target_task_ids=list(target_task_ids),
        )
        assert oracle["state"] == "frozen"
        return oracle

    def apply_change(self, *, change_id, new_tasks=(), edits=()):
        project = self.read("project.status")["project"]
        proposal = self.write(
            "change.propose",
            change_id=change_id,
            expected_plan_revision=project["plan_revision"],
            expected_baseline_revision=project["baseline_revision"],
            raw_message=f"Propose {change_id}",
            actor_id="owner",
            **({"new_tasks": list(new_tasks)} if new_tasks else {}),
            **({"edits": list(edits)} if edits else {}),
        )
        affected = sorted(proposal["affected_task_revisions"].keys() | proposal["new_tasks"].keys())
        decision = self.write(
            "decision.submit",
            decision_id=f"dec-{change_id}",
            expected_revision=project["baseline_revision"],
            kind="change_plan",
            raw_message=f"Approve {change_id}",
            actor_id="owner",
            change_id=change_id,
            proposal_digest=proposal["proposal_digest"],
            task_ids=affected,
        )
        applied = self.write(
            "change.apply",
            change_id=change_id,
            expected_revision=proposal["revision"],
            decision_ref=decision["decision_id"],
        )
        assert applied["state"] == "APPLIED"
        return applied

    def complete_round1_unintegrated(self):
        """Complete Round 1 (`test-r1` + `dev-core` -> `d1`) without integrating onto `main`."""
        self.produce_git("test-r1", {"tests/test_r1.py": R1_TEST_SUITE})
        self.register_oracle_from_task("test-r1", oracle_id="oracle-r1", target_task_ids=["dev-core"])
        d1, _ = self.produce_git("dev-core", {"src/__init__.py": R1_IMPL})
        receipt = self.write(
            "verification.local",
            test_task_id="test-r1",
            develop_task_id="dev-core",
            python_executable=sys.executable,
            test_targets=["tests/test_r1.py"],
            wall_seconds=30,
        )
        assert receipt["status"] == "PASSED", receipt
        assert receipt["develop_commit"] == d1
        assert git(self.repo, "rev-parse", "refs/heads/main") == self.base
        assert _git_branch_exists(self.repo, "coco/dev-core")
        return d1, receipt

    def start_round2_change(self):
        """Add `test-r2` and patch `dev-core` (clearing its workspace while `coco/dev-core` remains)."""
        dev_r1 = self.get("dev-core")
        self.apply_change(
            change_id="round-2",
            new_tasks=[
                {
                    "task_id": "test-r2",
                    "role": "test",
                    "kind": "verification",
                    "goal": "Verify Round 2 privileged port helper",
                    "owned_paths": ["tests"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
            edits=[
                {
                    "task_id": "dev-core",
                    "expected_task_revision": dev_r1["task_revision"],
                    "patch": {"goal": "Implement Round 2 privileged port helper"},
                }
            ],
        )
        dev_r2 = self.get("dev-core")
        assert dev_r2["state"] == "READY"
        assert not dev_r2.get("workspace")
        assert dev_r2["task_revision"] > 1
        assert _git_branch_exists(self.repo, "coco/dev-core")
        return dev_r2

    def patch_record(self, kind, key, **changes):
        store = self.h.controller.store
        old = store.get(self.scope, kind, key)
        return store.put(self.scope, kind, key, {**old, **changes}, old["revision"])


@pytest.fixture
def m9_delivery(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        yield M9Delivery(harness, tmp_path / "repo")
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R30: MCP local onboarding (`--home`) & complete auth/session contracts
# =============================================================================


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_r30_1_delivery_mcp_help_advertises_home_flag_without_writing(tmp_path, flag):
    absent_home = tmp_path / "absent-home"
    empty_cwd = tmp_path / "empty-cwd"
    empty_cwd.mkdir()
    result = subprocess.run(
        [sys.executable, "-m", "mcp_facade", flag],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=empty_cwd,
        env=_clean_subprocess_env(extra={"COCO_HOME": str(absent_home)}),
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout.lower(), result.stdout
    assert "--home" in result.stdout, f"delivery-mcp {flag} must advertise --home:\n{result.stdout}"
    assert not absent_home.exists()
    assert list(empty_cwd.iterdir()) == []


def test_r30_1_delivery_mcp_home_flag_onboarding_and_scope_security(local_delivery):
    daemon = local_delivery
    for project in ("alpha", "beta"):
        register_project(daemon, project)

    # 1) Mint a project-scoped `leader` token strictly from the public `credential.issue` contract.
    contract = daemon.cli("command.contract", command="credential.issue")
    assert {"scope_id", "request_id", "role", "identity"} <= set(contract["required_fields"]), contract
    example = contract.get("example_payload")
    assert isinstance(example, dict) and example, f"credential.issue must expose runnable example_payload: {contract!r}"
    allowed_fields = set(contract["fields"].keys())
    assert set(example.keys()) <= allowed_fields, contract

    issue_payload = deepcopy(example)
    issue_payload.update(
        scope_id="alpha",
        request_id="r30-mint-alpha-leader",
        role="leader",
        identity="alpha-mcp-leader",
    )
    for worker_only in ("task_id", "attempt_id"):
        issue_payload.pop(worker_only, None)
    assert set(issue_payload.keys()) <= allowed_fields

    issued = daemon.cli("credential.issue", **issue_payload)["result"]
    assert issued["project_id"] == "alpha"
    assert issued["role"] == "leader"
    token = issued["token"]
    assert isinstance(token, str) and token.strip()

    expected_status = daemon.cli("project.status", scope_id="alpha")

    # 2) Spawn `sys.executable -m mcp_facade --home <daemon.home>` WITHOUT `COCO_HOME` env var.
    async def exercise():
        async with asyncio.timeout(15):
            # 2a) Authenticated leader over `--home`: initialize, tools/list, and 3+ read-only calls succeed.
            async with _mcp_stdio_session(
                daemon,
                args=["--home", str(daemon.home)],
                token=token,
                coco_home=None,
            ) as session:
                tools = await session.list_tools()
                tool_names = {tool.name for tool in tools.tools}
                assert {
                    "delivery_command",
                    "delivery_command_list",
                    "delivery_project_status",
                    "delivery_project_brief",
                } <= tool_names

                res_list = await session.call_tool("delivery_command_list", {})
                assert not res_list.isError, res_list.content
                listed = json.loads(res_list.content[0].text)
                command_names = {entry["command"] for entry in listed["commands"]}
                assert {"project.status", "credential.issue", "session.bind", "session.yield"} <= command_names

                res_status = await session.call_tool("delivery_project_status", {"project_id": "alpha"})
                assert not res_status.isError, res_status.content
                assert json.loads(res_status.content[0].text) == expected_status

                res_brief = await session.call_tool("delivery_project_brief", {"project_id": "alpha"})
                assert not res_brief.isError, res_brief.content
                brief = json.loads(res_brief.content[0].text)
                assert brief["project_summary"]["project_id"] == "alpha"

                res_health = await session.call_tool(
                    "delivery_command",
                    {"command": "daemon.health", "payload": {}},
                )
                assert not res_health.isError, res_health.content
                assert isinstance(json.loads(res_health.content[0].text), dict)

                # 2b) Negative scope invariants: alpha leader cannot touch beta or authority scope.
                cross_project = await session.call_tool("delivery_project_status", {"project_id": "beta"})
                cross_err, _ = _parse_mcp_error(cross_project)
                assert cross_err["code"] == "PERMISSION_REQUIRED", cross_err

                auth_doctor = await session.call_tool(
                    "delivery_command",
                    {"command": "doctor", "payload": {"scope_id": "authority"}},
                )
                doctor_err, _ = _parse_mcp_error(auth_doctor)
                assert doctor_err["code"] == "PERMISSION_REQUIRED", doctor_err

                auth_health = await session.call_tool(
                    "delivery_command",
                    {"command": "daemon.health", "payload": {"scope_id": "authority"}},
                )
                health_err, _ = _parse_mcp_error(auth_health)
                assert health_err["code"] == "PERMISSION_REQUIRED", health_err

                auth_stop = await session.call_tool(
                    "delivery_command",
                    {"command": "daemon.stop", "payload": {"scope_id": "authority"}},
                )
                stop_err, _ = _parse_mcp_error(auth_stop)
                assert stop_err["code"] == "PERMISSION_REQUIRED", stop_err

            # 2c) Missing COCO_TOKEN over `--home`: must fail closed with AUTH_REQUIRED.
            async with _mcp_stdio_session(
                daemon,
                args=["--home", str(daemon.home)],
                token=None,
                coco_home=None,
            ) as unauth_session:
                no_tok_status = await unauth_session.call_tool("delivery_project_status", {"project_id": "alpha"})
                no_tok_err, _ = _parse_mcp_error(no_tok_status)
                assert no_tok_err["code"] == "AUTH_REQUIRED", no_tok_err

                no_tok_list = await unauth_session.call_tool("delivery_command_list", {})
                no_tok_list_err, _ = _parse_mcp_error(no_tok_list)
                assert no_tok_list_err["code"] == "AUTH_REQUIRED", no_tok_list_err

    asyncio.run(exercise())
    assert daemon.daemon.poll() is None


def test_r30_1_delivery_mcp_home_flag_overrides_env_and_preserves_env_compat(local_delivery, tmp_path):
    daemon = local_delivery
    register_project(daemon, "alpha")
    token = daemon.cli(
        "credential.issue",
        scope_id="alpha",
        request_id="r30-env-compat-token",
        role="leader",
        identity="alpha-env-compat",
    )["result"]["token"]
    bogus_home = tmp_path / "does-not-exist-home"

    async def exercise():
        async with asyncio.timeout(15):
            # `--home` takes precedence over a stale/invalid `COCO_HOME` env var.
            async with _mcp_stdio_session(
                daemon,
                args=["--home", str(daemon.home)],
                token=token,
                coco_home=bogus_home,
            ) as session:
                res = await session.call_tool("delivery_project_status", {"project_id": "alpha"})
                assert not res.isError, res.content
                assert json.loads(res.content[0].text)["project"]["project_id"] == "alpha"

            # Legacy `COCO_HOME` env var without `--home` remains compatible.
            async with _mcp_stdio_session(
                daemon,
                args=[],
                token=token,
                coco_home=daemon.home,
            ) as session:
                res = await session.call_tool("delivery_project_status", {"project_id": "alpha"})
                assert not res.isError, res.content
                assert json.loads(res.content[0].text)["project"]["project_id"] == "alpha"

    asyncio.run(exercise())
    assert not bogus_home.exists()


def test_r30_2_credential_issue_session_bind_and_yield_contracts_complete_and_runnable(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        # Fresh project with 0 tasks so `session.yield` can execute cleanly against a bound session.
        p = M9Delivery(harness, tmp_path / "repo", tasks=[])
        leader = harness.leader(p.scope)

        # 1) `credential.issue` contract
        cred_contract = p.call("command.contract", {"scope_id": "authority", "command": "credential.issue"})
        assert cred_contract["command"] == "credential.issue"
        assert set(cred_contract["required_fields"]) == {"scope_id", "request_id", "role", "identity"}, cred_contract
        assert {"task_id", "attempt_id", "run_id"} <= set(cred_contract["optional_fields"]), cred_contract
        assert set(cred_contract["fields"].keys()) == (
            set(cred_contract["required_fields"]) | set(cred_contract["optional_fields"])
        )
        for field in ("scope_id", "request_id", "role", "identity", "task_id", "attempt_id", "run_id"):
            assert cred_contract["fields"][field]["type"] == "string", cred_contract["fields"][field]

        cred_example = cred_contract["example_payload"]
        assert isinstance(cred_example, dict) and cred_example, cred_contract
        assert set(cred_contract["required_fields"]) <= set(cred_example.keys()), cred_example
        assert set(cred_example.keys()) <= set(cred_contract["fields"].keys()), cred_example
        assert cred_example["role"] == "leader", cred_example

        cred_payload = deepcopy(cred_example) | {
            "scope_id": p.scope,
            "request_id": "r30-exec-credential-issue-example",
        }
        issued = p.call("credential.issue", cred_payload, caller=harness.operator)["result"]
        assert issued["project_id"] == p.scope
        assert issued["role"] == "leader"
        assert isinstance(issued["token"], str) and issued["token"].strip()

        # 2) `session.bind` contract
        bind_contract = p.call("command.contract", {"scope_id": "authority", "command": "session.bind"})
        assert bind_contract["command"] == "session.bind"
        assert set(bind_contract["required_fields"]) == {
            "scope_id",
            "request_id",
            "session_id",
            "harness",
            "capabilities",
        }, bind_contract
        assert set(bind_contract["fields"].keys()) == (
            set(bind_contract["required_fields"]) | set(bind_contract["optional_fields"])
        )
        assert bind_contract["fields"]["session_id"]["type"] == "string"
        assert bind_contract["fields"]["harness"]["type"] == "string"
        assert bind_contract["fields"]["capabilities"]["type"] == "object"

        bind_example = bind_contract["example_payload"]
        assert isinstance(bind_example, dict) and bind_example, bind_contract
        assert set(bind_contract["required_fields"]) <= set(bind_example.keys()), bind_example
        assert set(bind_example.keys()) <= set(bind_contract["fields"].keys()), bind_example

        bind_payload = deepcopy(bind_example) | {
            "scope_id": p.scope,
            "request_id": "r30-exec-session-bind-example",
        }
        bound = p.call("session.bind", bind_payload, caller=leader)["result"]
        assert bound["session_id"] == bind_payload["session_id"]
        assert bound["harness"] == bind_payload["harness"]
        assert bound["revision"] == 1

        # 3) `session.yield` contract
        yield_contract = p.call("command.contract", {"scope_id": "authority", "command": "session.yield"})
        assert yield_contract["command"] == "session.yield"
        assert {"scope_id", "request_id", "session_id", "expected_revision"} <= set(
            yield_contract["required_fields"]
        ), yield_contract
        assert "run_id" in yield_contract["optional_fields"], yield_contract
        assert yield_contract["revision_field"] == "revision", yield_contract
        assert set(yield_contract["fields"].keys()) == (
            set(yield_contract["required_fields"]) | set(yield_contract["optional_fields"])
        )
        assert yield_contract["fields"]["session_id"]["type"] == "string"
        assert yield_contract["fields"]["expected_revision"]["type"] == "integer"

        yield_example = yield_contract["example_payload"]
        assert isinstance(yield_example, dict) and yield_example, yield_contract
        assert set(yield_contract["required_fields"]) <= set(yield_example.keys()), yield_example
        assert set(yield_example.keys()) <= set(yield_contract["fields"].keys()), yield_example

        yield_payload = deepcopy(yield_example) | {
            "scope_id": p.scope,
            "request_id": "r30-exec-session-yield-example",
            "session_id": bound["session_id"],
            "expected_revision": bound["revision"],
        }
        if isinstance(yield_payload.get("waiting_on"), list) and yield_payload["waiting_on"] != ["user"]:
            yield_payload["waiting_on"] = ["user"]
        yielded = p.call("session.yield", yield_payload, caller=leader)["result"]
        assert yielded["session_id"] == bound["session_id"]
        assert yielded["revision"] == bound["revision"] + 1
    finally:
        harness.controller.close()


@pytest.mark.parametrize(
    ("command", "payload_overrides", "expected_field_path", "expect_missing"),
    [
        (
            "credential.issue",
            {"identity": "alpha-leader"},
            "/role",
            True,
        ),
        (
            "credential.issue",
            {"role": "leader"},
            "/identity",
            True,
        ),
        (
            "credential.issue",
            {"role": "leader", "identity": 123},
            "/identity",
            False,
        ),
        (
            "session.bind",
            {"harness": "codex", "capabilities": {}},
            "/session_id",
            True,
        ),
        (
            "session.bind",
            {"session_id": "sess-1", "capabilities": {}},
            "/harness",
            True,
        ),
        (
            "session.bind",
            {"session_id": "sess-1", "harness": "codex"},
            "/capabilities",
            True,
        ),
        (
            "session.bind",
            {"session_id": "sess-1", "harness": "codex", "capabilities": "not-an-object"},
            "/capabilities",
            False,
        ),
        (
            "session.yield",
            {"expected_revision": 1, "waiting_on": ["user"], "resume_trigger": "msg", "next_action": "continue"},
            "/session_id",
            True,
        ),
        (
            "session.yield",
            {"session_id": "sess-1", "waiting_on": ["user"], "resume_trigger": "msg", "next_action": "continue"},
            "/expected_revision",
            True,
        ),
    ],
    ids=[
        "credential-issue-missing-role",
        "credential-issue-missing-identity",
        "credential-issue-wrong-type-identity",
        "session-bind-missing-session-id",
        "session-bind-missing-harness",
        "session-bind-missing-capabilities",
        "session-bind-wrong-type-capabilities",
        "session-yield-missing-session-id",
        "session-yield-missing-expected-revision",
    ],
)
def test_r30_2_credential_issue_and_session_missing_or_invalid_fields_return_exact_field_path(
    m9_delivery, command, payload_overrides, expected_field_path, expect_missing
):
    p = m9_delivery
    caller = p.h.operator if command == "credential.issue" else p.h.leader(p.scope)
    payload = {"scope_id": p.scope, "request_id": f"r30-invalid-{command}", **payload_overrides}

    with pytest.raises(DeliveryError) as caught:
        p.call(command, payload, caller=caller)

    err = caught.value
    assert err.code == "INPUT_INVALID", err
    details = err.details
    assert details.get("command") == command, details
    assert details.get("field_path") == expected_field_path, (
        f"{command} must report exact field_path {expected_field_path!r}, got {details!r}"
    )
    assert details.get("field_path") != "/payload", details
    if expect_missing:
        assert expected_field_path in (details.get("missing_fields") or []), details
    else:
        assert any(
            item.get("field_path") == expected_field_path
            for item in (details.get("type_errors") or [])
        ), details
    assert isinstance(details.get("recoverable_action"), str) and details["recoverable_action"].strip()

    # The referenced contract itself must never be an empty stub.
    contract = p.call("command.contract", {"scope_id": "authority", "command": command})
    assert contract["required_fields"], f"Contract for {command} must not be empty: {contract!r}"


# =============================================================================
# COCO-BETA-R31: Round-2 base alignment, fail-fast, diagnostics & isolation
# =============================================================================


def test_r31_1_round2_project_brief_infers_shared_base_and_non_colliding_branch(m9_delivery):
    p = m9_delivery
    d1, _ = p.complete_round1_unintegrated()
    dev_r2 = p.start_round2_change()

    # 1) Before `test-r2` is dispatched, `project.brief` must suggest `d1` (NOT initial `main`).
    brief_before_test = p.read("project.brief")
    dispatch_actions = [a for a in brief_before_test["next_actions"] if a["code"] == "DISPATCH_TASK"]
    assert dispatch_actions, brief_before_test["next_actions"]
    cmd_name, test_dispatch_payload = _parse_cli_action_command(dispatch_actions[0]["command"])
    assert cmd_name == "task.dispatch"
    assert test_dispatch_payload["task_id"] == "test-r2", test_dispatch_payload
    test_wp = test_dispatch_payload.get("workspace_prepare")
    assert isinstance(test_wp, dict), test_dispatch_payload
    assert test_wp["base_commit"] == d1, (
        f"Round-2 test-r2 should infer latest unintegrated PASSED develop_commit {d1}, "
        f"not initial main {p.base}: {test_wp!r}"
    )
    assert not _git_branch_exists(p.repo, test_wp["branch"]), test_wp

    # 2) Run `test-r2` on `d1` using the suggested `workspace_prepare`, then freeze `oracle-r2` for `dev-core`.
    p.produce_git("test-r2", {"tests/test_r2.py": R2_TEST_SUITE}, workspace_prepare=test_wp)
    assert p.get("test-r2")["worktree_base_commit"] == d1
    p.register_oracle_from_task("test-r2", oracle_id="oracle-r2", target_task_ids=["dev-core"])

    # 3) Now `project.brief` `DISPATCH_TASK` for patched `dev-core` must suggest `d1` AND a non-colliding branch.
    brief_before_dev = p.read("project.brief")
    dev_dispatch_actions = [a for a in brief_before_dev["next_actions"] if a["code"] == "DISPATCH_TASK"]
    assert dev_dispatch_actions, brief_before_dev["next_actions"]
    cmd_name, dev_dispatch_payload = _parse_cli_action_command(dev_dispatch_actions[0]["command"])
    assert cmd_name == "task.dispatch"
    assert dev_dispatch_payload["task_id"] == "dev-core", dev_dispatch_payload
    assert dev_dispatch_payload["expected_revision"] == dev_r2["task_revision"]
    dev_wp = dev_dispatch_payload.get("workspace_prepare")
    assert isinstance(dev_wp, dict), dev_dispatch_payload
    assert dev_wp["base_commit"] == d1, (
        f"Patched dev-core with frozen oracle-r2 must align base_commit with test-r2 ({d1}): {dev_wp!r}"
    )
    suggested_branch = dev_wp["branch"]
    assert suggested_branch not in {"coco/dev-core", "refs/heads/coco/dev-core"}, (
        f"Must not reuse already-existing coco/dev-core branch: {dev_wp!r}"
    )
    assert suggested_branch.startswith("coco/dev-core-r"), suggested_branch
    assert f"-r{dev_r2['task_revision']}" in suggested_branch, suggested_branch
    assert not _git_branch_exists(p.repo, suggested_branch), suggested_branch

    # 4) Executing `dev-core` with the exact suggested `workspace_prepare` succeeds and Round-2 verification passes.
    p.produce_git("dev-core", {"src/__init__.py": R2_IMPL}, workspace_prepare=dev_wp)
    r2_receipt = p.write(
        "verification.local",
        test_task_id="test-r2",
        develop_task_id="dev-core",
        python_executable=sys.executable,
        test_targets=["tests/test_r2.py"],
        wall_seconds=30,
    )
    assert r2_receipt["status"] == "PASSED", r2_receipt
    assert r2_receipt["base_commit"] == d1


def test_r31_2_task_dispatch_fails_fast_on_oracle_test_base_mismatch(m9_delivery):
    p = m9_delivery
    d1, _ = p.complete_round1_unintegrated()
    p.start_round2_change()

    # Author frozen `oracle-r2` from `test-r2` rooted at `d1`.
    p.produce_git(
        "test-r2",
        {"tests/test_r2.py": R2_TEST_SUITE},
        workspace_prepare={"branch": "coco/test-r2", "base_commit": d1},
    )
    assert p.get("test-r2")["worktree_base_commit"] == d1
    p.register_oracle_from_task("test-r2", oracle_id="oracle-r2", target_task_ids=["dev-core"])

    dev_before = p.get("dev-core")
    attempts_before = len(p.read("project.status")["attempts"])
    assert not dev_before.get("workspace")
    assert dev_before["state"] == "READY"
    assert p.base != d1

    # Dispatching `dev-core` with mismatched `base_commit == p.base` MUST fail fast BEFORE launching anything.
    with pytest.raises(DeliveryError) as caught:
        p.write(
            "task.dispatch",
            task_id="dev-core",
            expected_revision=dev_before["task_revision"],
            config_groups=["g"],
            invocation=INVOCATION,
            workspace_prepare={"branch": "coco/dev-core-bad", "base_commit": p.base},
        )

    err = caught.value
    assert err.code == "DEPENDENCY_UNSATISFIED", err
    details = err.details
    assert details.get("expected_base_commit") == d1, details
    assert details.get("provided_base_commit") == p.base, details
    assert details.get("oracle_test_task_id") == "test-r2", details
    action = details.get("recoverable_action")
    assert isinstance(action, str) and action.strip(), details
    assert d1[:8] in action or "base_commit" in action.lower(), details

    # Zero side effects: no attempt created, task untouched, bad Git branch not created.
    assert len(p.read("project.status")["attempts"]) == attempts_before
    assert p.get("dev-core") == dev_before
    assert not _git_branch_exists(p.repo, "coco/dev-core-bad")

    # Aligning `base_commit` to `d1` succeeds immediately.
    aligned = p.write(
        "task.dispatch",
        task_id="dev-core",
        expected_revision=dev_before["task_revision"],
        config_groups=["g"],
        invocation=INVOCATION,
        workspace_prepare={"branch": f"coco/dev-core-r{dev_before['task_revision']}", "base_commit": d1},
    )
    assert aligned["attempt"]["task_id"] == "dev-core"
    assert p.get("dev-core")["worktree_base_commit"] == d1


def test_r31_2_verification_local_base_mismatch_returns_structured_details(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        # Use an analysis Oracle so `task.dispatch` is not pre-blocked on a verification Test task base,
        # allowing `verification.local` itself to observe `base != dev_base`.
        p = M9Delivery(
            harness,
            tmp_path / "repo",
            tasks=[
                task("t-oracle", owned_paths=["docs/oracle"])
                | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("t-dev", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_object("t-oracle", "# Behavioral Oracle\nValid ports are 1..65535.\n")
        p.register_oracle_from_task("t-oracle", oracle_id="oracle-v1", target_task_ids=["t-dev"])

        # Prepare a second commit `base1` distinct from `p.base`.
        git(p.repo, "checkout", "-b", "alt-base")
        base1 = commit_files(p.repo, {"README.md": "distinct base commit\n"})
        git(p.repo, "checkout", "main")
        assert base1 != p.base

        p.produce_git(
            "t-test",
            {"tests/test_r1.py": R1_TEST_SUITE},
            workspace_prepare={"branch": "coco/t-test", "base_commit": p.base},
        )
        p.produce_git(
            "t-dev",
            {"src/__init__.py": R1_IMPL},
            workspace_prepare={"branch": "coco/t-dev", "base_commit": base1},
        )

        with pytest.raises(DeliveryError) as caught:
            p.write(
                "verification.local",
                test_task_id="t-test",
                develop_task_id="t-dev",
                python_executable=sys.executable,
                test_targets=["tests/test_r1.py"],
                wall_seconds=30,
            )

        err = caught.value
        assert err.code == "DEPENDENCY_UNSATISFIED", err
        details = err.details
        assert details.get("test_base_commit") == p.base, details
        assert details.get("develop_base_commit") == base1, details
        action = details.get("recoverable_action")
        assert isinstance(action, str) and action.strip(), details
    finally:
        harness.controller.close()


def _seed_failed_collection_verification_and_retry(p, stdout_text):
    p.produce_git("test-r1", {"tests/test_r1.py": R1_TEST_SUITE})
    p.register_oracle_from_task("test-r1", oracle_id="oracle-r1", target_task_ids=["dev-core"])
    dev_commit, dev_attempt = p.produce_git("dev-core", {"src/__init__.py": R1_IMPL})
    test_task = p.get("test-r1")
    dev_task = p.get("dev-core")
    evidence_ref = p.object(canonical({"status": "FAILED", "failure_class": "VERIFICATION_TESTS_FAILED"}))
    vid = "f" * 64
    p.h.controller.store.put(
        p.scope,
        "local_verification",
        vid,
        {
            "verification_id": vid,
            "evidence_ref": evidence_ref,
            "status": "FAILED",
            "failure_class": "VERIFICATION_TESTS_FAILED",
            "test_task_id": "test-r1",
            "develop_task_id": "dev-core",
            "test_attempt_id": test_task["current_attempt_id"],
            "develop_attempt_id": dev_attempt["attempt_id"],
            "test_output_ref": test_task["output_manifest_ref"],
            "develop_output_ref": dev_task["output_manifest_ref"],
            "base_commit": p.base,
            "test_commit": test_task["verified_git_commits"][-1],
            "develop_commit": dev_commit,
            "passed_cases": [],
            "failed_cases": [],
            "skipped_cases": [],
            "stdout": stdout_text,
            "stderr": "",
        },
        None,
    )
    retried = p.write(
        "task.retry",
        task_id="dev-core",
        expected_revision=dev_task["revision"],
        reason="Fix pytest collection failure",
    )
    assert retried["state"] == "READY"
    assert retried["retry_local_verification_id"] == vid
    next_attempt = p.dispatch("dev-core")
    return p.read("task.context", task_id="dev-core", attempt_id=next_attempt["attempt_id"])


def test_r31_3_retry_context_preserves_pytest_collection_import_mismatch_and_scrubs_secrets(m9_delivery):
    p = m9_delivery
    trailing = "\n".join(f"trailing noise line {idx}" for idx in range(1, 11))
    collection_stdout = (
        "==================================== ERRORS ====================================\n"
        "____________________ ERROR collecting tests/test_round2.py _____________________\n"
        "import file mismatch:\n"
        "imported module 'test_round2' has this __file__ attribute:\n"
        "  /var/tmp/work-a/tests/test_round2.py\n"
        "which is not the same as the test file we want to collect:\n"
        "  /var/tmp/work-b/tests/test_round2.py\n"
        "HINT: remove __pycache__ / .pyc files and/or use a unique basename for your test file modules\n"
        "ImportPathMismatchError: ('test_round2', '/var/tmp/work-a/tests/test_round2.py', "
        "PosixPath('/var/tmp/work-b/tests/test_round2.py'))\n"
        f'ERROR collecting tests/test_round2.py (API_KEY="{COLLECTION_SECRET}")\n'
        f"{trailing}\n"
        "!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!\n"
        "1 error in 0.06s\n"
    )
    ctx = _seed_failed_collection_verification_and_retry(p, collection_stdout)
    excerpt = ctx["retry_context"]["failed_verification"]["failure_excerpt"]
    assert "ERROR collecting" in excerpt, excerpt
    assert "ImportPathMismatchError" in excerpt, excerpt
    assert "import file mismatch" in excerpt, excerpt
    assert COLLECTION_SECRET not in canonical(ctx), "Secret leaked into retry_context"


@pytest.mark.parametrize(
    ("error_line", "expected_token"),
    [
        (
            f'E   ModuleNotFoundError: No module named "semverx_missing" (token="{COLLECTION_SECRET}")',
            "ModuleNotFoundError",
        ),
        (
            f'E   SyntaxError: invalid syntax near "def" (token="{COLLECTION_SECRET}")',
            "SyntaxError",
        ),
    ],
    ids=["module-not-found", "syntax-error"],
)
def test_r31_3_retry_context_preserves_syntax_and_module_not_found_collection_errors(
    m9_delivery, error_line, expected_token
):
    p = m9_delivery
    trailing = "\n".join(f"trailing summary detail {idx}" for idx in range(1, 11))
    collection_stdout = (
        "==================================== ERRORS ====================================\n"
        "ERROR collecting tests/test_broken.py\n"
        'E     File "src/__init__.py", line 4\n'
        f"{error_line}\n"
        f"{trailing}\n"
        "!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!\n"
        "1 error in 0.05s\n"
    )
    ctx = _seed_failed_collection_verification_and_retry(p, collection_stdout)
    excerpt = ctx["retry_context"]["failed_verification"]["failure_excerpt"]
    assert "ERROR collecting" in excerpt, excerpt
    assert expected_token in excerpt, excerpt
    assert COLLECTION_SECRET not in canonical(ctx), "Secret leaked into retry_context"


def test_r31_4_project_brief_first_screen_surfaces_pr_tree_mode_unsupported_and_result_error(m9_delivery):
    p = m9_delivery
    p.produce_git("test-r1", {"tests/test_r1.py": R1_TEST_SUITE})
    p.register_oracle_from_task("test-r1", oracle_id="oracle-r1", target_task_ids=["dev-core"])

    reserved = p.dispatch("dev-core")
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
        handle=f"m9-fixture:dev-core:{begun['attempt_id']}",
    )
    dev_task = p.get("dev-core")
    p.write(
        "task.submit_result",
        attempt_id=running["attempt_id"],
        expected_revision=dev_task["task_revision"],
        execution_ended=True,
        exit_code=0,
        manifest={"invalid": True},
    )
    assert p.get("dev-core")["state"] == "BLOCKED"

    diag_ref = p.object("Runner commit rejected symlink tmp-link with mode 120000.")
    p.patch_record(
        "attempt",
        running["attempt_id"],
        failure_class="RESULT_INVALID",
        result_error={
            "code": "PR_TREE_MODE_UNSUPPORTED",
            "message": f'Unsupported Git tree entry mode 120000 for tmp-link (API_KEY="{BRIEF_SECRET}")',
        },
        diagnostic_ref=diag_ref,
    )

    # First-screen default `project.brief` (NO `include_details=True`, NO `subagent.status` call).
    brief = p.read("project.brief")
    assert brief.get("details") is None

    # 1) `next_actions` -> `RETRY_BLOCKED_TASK` surfaces code & path in both `summary` and `reason`.
    retry_actions = [a for a in brief["next_actions"] if a["code"] == "RETRY_BLOCKED_TASK"]
    assert retry_actions, brief["next_actions"]
    action = retry_actions[0]
    assert "PR_TREE_MODE_UNSUPPORTED" in action["summary"], action
    assert "tmp-link" in action["summary"], action

    cmd_name, retry_payload = _parse_cli_action_command(action["command"])
    assert cmd_name == "task.retry"
    assert "PR_TREE_MODE_UNSUPPORTED" in retry_payload["reason"], retry_payload
    assert "tmp-link" in retry_payload["reason"], retry_payload

    # 2) Blocked task summary in `brief["tasks"]` surfaces `last_error` directly.
    dev_view = next(item for item in brief["tasks"] if item["task_id"] == "dev-core")
    assert dev_view["state"] == "BLOCKED"
    assert "last_error" in dev_view and dev_view["last_error"], dev_view
    last_error_text = (
        dev_view["last_error"]
        if isinstance(dev_view["last_error"], str)
        else canonical(dev_view["last_error"])
    )
    assert "PR_TREE_MODE_UNSUPPORTED" in last_error_text, dev_view
    assert "tmp-link" in last_error_text, dev_view

    # 3) `diagnostic_ref` is surfaced on first screen and secrets are redacted everywhere.
    assert diag_ref in canonical({"task": dev_view, "action": action}), (dev_view, action)
    assert BRIEF_SECRET not in canonical(brief), "Secret leaked into project.brief"


@pytest.mark.parametrize(
    ("required_cases_arg", "expected_mode"),
    [
        (None, "auto_discovered_all_tests"),
        (["test_valid_port_bounds"], "explicit"),
    ],
    ids=["omitted-auto-discovered", "explicit-required-cases"],
)
def test_r31_5_verification_local_receipt_exposes_structured_isolation_and_required_cases_mode(
    m9_delivery, required_cases_arg, expected_mode
):
    p = m9_delivery
    p.produce_git("test-r1", {"tests/test_r1.py": R1_TEST_SUITE})
    p.register_oracle_from_task("test-r1", oracle_id="oracle-r1", target_task_ids=["dev-core"])
    p.produce_git("dev-core", {"src/__init__.py": R1_IMPL})

    verify_payload = {
        "test_task_id": "test-r1",
        "develop_task_id": "dev-core",
        "python_executable": sys.executable,
        "test_targets": ["tests/test_r1.py"],
        "wall_seconds": 30,
    }
    if required_cases_arg is not None:
        verify_payload["required_cases"] = required_cases_arg

    receipt = p.write("verification.local", **verify_payload)
    assert receipt["status"] == "PASSED", receipt
    assert receipt.get("required_cases_mode") == expected_mode, receipt
    assert "test_valid_port_bounds" in receipt["required_cases"]

    iso = receipt.get("isolation")
    assert isinstance(iso, dict), f"verification.local receipt must include structured isolation dict: {receipt!r}"
    expected_parent = (p.coco_home / "tmp").resolve()
    assert Path(iso["work_dir_parent"]).resolve() == expected_parent, iso
    assert iso.get("work_dir_mode") == "0700", iso
    assert isinstance(iso.get("tmpdir"), str) and iso["tmpdir"].strip(), iso
    tmpdir_path = Path(iso["tmpdir"])
    assert tmpdir_path.is_relative_to(Path(iso["work_dir_parent"])), iso
    assert iso.get("python_executable") == sys.executable, iso
    assert iso.get("coco_home_tmp_isolated") is True, iso
    assert iso.get("cleaned_up") is True, iso

    # Confirm the actual temporary verification directory no longer exists on disk.
    assert not tmpdir_path.exists(), f"tmpdir was not cleaned up: {tmpdir_path}"
    if isinstance(iso.get("work_dir"), str) and iso["work_dir"]:
        assert not Path(iso["work_dir"]).exists(), f"work_dir was not cleaned up: {iso['work_dir']}"
    leftovers = list(expected_parent.glob("coco-local-verify-*"))
    assert leftovers == [], f"Leftover verification work directories found: {leftovers}"


def test_r31_5_verification_local_contract_documents_required_cases_auto_discovery_and_skip(m9_delivery):
    contract = m9_delivery.call("command.contract", {"scope_id": "authority", "command": "verification.local"})
    assert contract["command"] == "verification.local"
    assert "required_cases" in contract["optional_fields"]
    assert "required_cases" in contract["fields"]

    field_meta = contract["fields"]["required_cases"]
    doc_blob = json.dumps(
        {key: val for key, val in contract.items() if key not in {"example_payload", "legacy_fields"}},
        ensure_ascii=False,
    ).lower()

    has_structured_doc = (
        any(key in field_meta for key in ("summary", "description", "notes", "default"))
        or "required_cases" in (contract.get("summary") or "")
        or any(key in contract for key in ("notes", "semantics", "behavior"))
    )
    assert has_structured_doc, (
        f"command.contract('verification.local') must document required_cases semantics: {contract!r}"
    )
    assert any(
        token in doc_blob for token in ("auto", "discover", "自动", "推导", "omit", "省略", "all test", "test_")
    ), f"Contract must document required_cases auto-discovery when omitted: {contract!r}"
    assert any(token in doc_blob for token in ("skip", "跳过")), (
        f"Contract must document skip behavior for required_cases: {contract!r}"
    )


def test_r31_6_worker_build_prompt_instructs_runner_commit_and_tmpdir_symlink_hygiene():
    context = {
        "goal": "Implement Round 2 privileged port helper",
        "owned_paths": ["src"],
    }
    oracle_text = "# Oracle\nPorts 1..1023 are privileged.\n"
    prompt = _build_prompt(context, oracle_text)
    lowered = prompt.lower()

    # Preserves core task/oracle/bytecode sections.
    assert "Implement Round 2 privileged port helper" in prompt
    assert "Owned paths: src" in prompt
    assert "Ports 1..1023 are privileged." in prompt
    assert "__pycache__" in prompt and ".pyc" in prompt

    # Instructs Workers that CoCo's Runner commits owned changes (no forced `git commit` against `.git` index).
    assert "runner" in lowered, prompt
    assert "git commit" in lowered, prompt

    # Directs temporary/scratch files to `$TMPDIR` and forbids symlinks/temp snapshots in the worktree.
    assert "tmpdir" in lowered, prompt
    assert any(token in lowered for token in ("symlink", "symbolic link")) or "符号链接" in prompt, prompt


def test_r30_hardening_mcp_rejects_empty_home_and_session_yield_contract_and_operator_guard(m9_delivery, tmp_path):
    empty_cwd = tmp_path / "empty-home-arg"
    empty_cwd.mkdir()
    result = subprocess.run(
        [sys.executable, "-m", "mcp_facade", "--home", "   "],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=empty_cwd,
        env=_clean_subprocess_env(),
        timeout=5,
    )
    assert result.returncode != 0
    assert "--home" in result.stderr

    yield_contract = m9_delivery.call("command.contract", {"scope_id": "authority", "command": "session.yield"})
    assert {"scope_id", "request_id", "session_id", "expected_revision", "waiting_on", "resume_trigger", "next_action"} <= set(
        yield_contract["required_fields"]
    ), yield_contract

    with pytest.raises(DeliveryError) as exc_info:
        m9_delivery.call(
            "credential.issue",
            {"scope_id": m9_delivery.scope, "request_id": "non-op-cred"},
            caller=m9_delivery.h.leader(m9_delivery.scope),
        )
    assert exc_info.value.code == "PERMISSION_REQUIRED"

    for bad_field, bad_value, expected_type in (
        ("waiting_on", 42, "array"),
        ("resume_trigger", 42, "string"),
        ("next_action", 42, "string"),
        ("run_id", 42, "string"),
    ):
        yield_payload = {
            "scope_id": m9_delivery.scope,
            "request_id": f"bad-yield-type-{bad_field}",
            "session_id": "sess-1",
            "expected_revision": 1,
            "waiting_on": ["user"],
            "resume_trigger": "msg",
            "next_action": "continue",
            bad_field: bad_value,
        }
        with pytest.raises(DeliveryError) as yield_type_exc:
            m9_delivery.call("session.yield", yield_payload, caller=m9_delivery.h.leader(m9_delivery.scope))
        assert yield_type_exc.value.code == "INPUT_INVALID"
        assert yield_type_exc.value.details.get("field_path") == f"/{bad_field}"
        assert any(
            err.get("field_path") == f"/{bad_field}" and err.get("expected_type") == expected_type
            for err in yield_type_exc.value.details.get("type_errors", [])
        ), yield_type_exc.value.details


def test_r31_hardening_local_verification_isolation_stays_portable_for_handoff_and_recover(m9_delivery, tmp_path):
    from controller.recovery import export_project, import_project, plan_recovery

    p = m9_delivery
    p.complete_round1_unintegrated()
    verifications = p.h.controller.store.find(p.scope, "local_verification")
    assert verifications and verifications[-1]["status"] == "PASSED"
    receipt = verifications[-1]
    assert isinstance(receipt.get("isolation"), dict)
    assert receipt["isolation"]["work_dir_parent"].startswith("/")

    stored_obj = json.loads(p.read("object.get", object_ref=receipt["evidence_ref"])["content"])
    stored_iso = stored_obj.get("isolation") or {}
    for host_key in ("work_dir_parent", "tmpdir", "python_executable"):
        assert host_key not in stored_iso, stored_iso
    assert stored_iso.get("cleaned_up") is True

    key = b"\x2a" * 32
    bundle_path = tmp_path / "m9-portable-handoff.coco"
    exported = export_project(p.h.controller.store, p.scope, bundle_path, key=key)
    assert exported["bundle_digest"], exported

    imported_dir = tmp_path / "imported"
    imported_dir.mkdir()
    imported_harness = ControllerFixture(imported_dir)
    try:
        import_project(imported_harness.controller.store, bundle_path, f"{p.scope}-imported", key=key)
        plan = plan_recovery(imported_harness.controller.store, f"{p.scope}-imported")
        reasons = {
            issue.get("reason")
            for item in plan.get("invalidated", [])
            for issue in (item.get("reasons") or [item])
            if isinstance(issue, dict)
        }
        assert "NONPORTABLE_OBJECT" not in reasons, plan
        assert "TASK_EVIDENCE_MISSING" not in reasons, plan
    finally:
        imported_harness.controller.close()


def test_r31_hardening_symlink_error_names_path_and_dangling_credential_keeps_retry_json_valid(m9_delivery, tmp_path):
    from controller.outputs import _worktree_file

    target = tmp_path / "target.txt"
    target.write_text("hello\n", encoding="utf-8")
    link = tmp_path / "bad_link.txt"
    link.symlink_to(target)
    with pytest.raises(DeliveryError) as exc_info:
        _worktree_file(tmp_path, "bad_link.txt")
    assert exc_info.value.code == "PR_TREE_MODE_UNSUPPORTED"
    assert "bad_link.txt" in str(exc_info.value)

    p = m9_delivery
    att = p.dispatch("test-r1")
    p.patch_record(
        "attempt",
        att["attempt_id"],
        state="FAILED",
        failure_class="EXECUTION_FAILED",
        terminal_confirmed=True,
        error="authentication failed, missing token:",
    )
    p.patch_record("task", "test-r1", state="BLOCKED", current_attempt_id=att["attempt_id"])
    brief = p.read("project.brief")
    actions = [a for a in brief["next_actions"] if a["code"] == "RETRY_BLOCKED_TASK"]
    assert len(actions) == 1, actions
    argv = shlex.split(actions[0]["command"])
    assert argv[:3] == ["deliveryctl", "task.retry", "--payload"]
    parsed = json.loads(argv[3])
    assert parsed["task_id"] == "test-r1"
