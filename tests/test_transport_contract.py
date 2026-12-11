"""AC-004 checks using the official MCP stdio client and the installed CLI."""

import asyncio
import json
import math
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from test_controller_contract import task


class LocalDelivery:
    def __init__(self, home, workspace, resources):
        self.home = home
        self.workspace = workspace
        self.resources = resources
        self.daemon = None
        self.log = workspace / "daemon.log"

    def start(self):
        with self.log.open("ab") as log:
            self.daemon = subprocess.Popen(
                [
                    sys.executable, "-m", "controller.daemon", "--home", str(self.home),
                    "--resources", str(self.resources),
                ],
                stdout=subprocess.DEVNULL,
                stderr=log,
            )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and self.daemon.poll() is None:
            result = self.cli_process("daemon.health", {"scope_id": "authority"}, timeout=10)
            if result.returncode == 0:
                return
            time.sleep(0.025)
        pytest.fail(f"temporary daemon did not become reachable: {self.log.read_text()}")

    def close(self):
        if self.daemon is not None and self.daemon.poll() is None:
            self.daemon.terminate()
            try:
                self.daemon.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.daemon.kill()
                self.daemon.wait(timeout=5)

    def cli_process(self, command, payload, *, timeout=None):
        env = os.environ.copy()
        env.pop("COCO_TOKEN", None)
        if timeout is None:
            wall = payload.get("wall_seconds") if isinstance(payload, dict) else None
            timeout = 30.0
            if isinstance(wall, (int, float)) and not isinstance(wall, bool):
                try:
                    wall_float = float(wall)
                except OverflowError:
                    wall_float = 0.0
                if math.isfinite(wall_float) and 0 < wall_float <= 600:
                    timeout = max(30.0, wall_float + 15.0)
        return subprocess.run(
            [
                str(Path(sys.executable).with_name("deliveryctl")), "--home", str(self.home),
                command, "--payload", json.dumps(payload),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )

    def cli(self, command, /, **payload):
        result = self.cli_process(command, payload)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    @asynccontextmanager
    async def mcp(self, token=None):
        env = {"COCO_HOME": str(self.home)}
        for name in ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE"):
            if name in os.environ:
                env[name] = os.environ[name]
        if token is not None:
            env["COCO_TOKEN"] = token
        parameters = StdioServerParameters(command=sys.executable, args=["-m", "mcp_facade"], env=env)
        with (self.workspace / "mcp.log").open("a") as log:
            async with stdio_client(parameters, errlog=log) as (read, write):
                async with ClientSession(read, write) as session:
                    initialized = await session.initialize()
                    assert initialized.capabilities.tools is not None
                    yield session


@pytest.fixture
def local_delivery(tmp_path):
    resources = tmp_path / "orchestrator.json"
    configuration = {
        "g": {
            "maxConcurrent": 1,
            "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]},
        },
    }
    resources.write_text(json.dumps(configuration), encoding="utf-8")
    with TemporaryDirectory(prefix="cc-") as directory:
        daemon = LocalDelivery(Path(directory), tmp_path, resources)
        try:
            daemon.start()
            yield daemon
        finally:
            (tmp_path / "release-worker").touch()
            daemon.close()


def register_project(daemon, project):
    daemon.cli(
        "project.register",
        scope_id=project,
        request_id=f"register-{project}",
        expected_absent=True,
        name="shared-name",
        repository_id=f"fixture-{project}",
        target_branch="main",
        workspace=str(daemon.workspace),
        policy={},
    )


def issue_leader_credential(daemon, project):
    return daemon.cli(
        "credential.issue",
        scope_id=project,
        request_id=f"{project}-leader-credential",
        role="leader",
        identity=f"{project}-leader",
    )["result"]["token"]


def test_cli_rejects_string_baseline_without_persisting_confirmation(local_delivery):
    daemon = local_delivery
    register_project(daemon, "alpha")
    draft = daemon.cli("project.status", scope_id="alpha")
    payload = {
        "scope_id": "alpha",
        "request_id": "confirm-baseline",
        "expected_revision": 0,
        "baseline": "REQ-1",
        "raw_message": "Approve the fixture baseline.",
        "actor_id": "fixture-user",
    }

    rejected = daemon.cli_process("baseline.confirm", payload)
    assert rejected.returncode != 0
    assert json.loads(rejected.stderr)["error"]["code"] == "INPUT_INVALID"
    assert daemon.cli("project.status", scope_id="alpha") == draft
    for content in (json.dumps(payload["baseline"]), payload["raw_message"]):
        reference = sha256(content.encode()).hexdigest()
        lookup = daemon.cli_process("object.get", {"scope_id": "alpha", "object_ref": reference})
        assert lookup.returncode != 0
        assert json.loads(lookup.stderr)["error"]["code"] == "RECOVERY_INCOMPLETE"

    confirmed = daemon.cli("baseline.confirm", **(payload | {"baseline": {"requirements": ["REQ-1"]}}))
    assert confirmed["accepted"] is True
    assert confirmed["result"]["state"] == "BASELINED"
    assert confirmed["result"]["baseline_revision"] == 1


@pytest.mark.parametrize("submission", ["plan", "edit", "addition"])
def test_cli_rejects_task_target_outside_the_project_phase(local_delivery, submission):
    daemon = local_delivery
    scope = {"scope_id": "alpha"}
    register_project(daemon, "alpha")
    baseline = daemon.cli("baseline.confirm", **scope, request_id="baseline", expected_revision=0,
                          baseline={"requirements": ["REQ-1"]}, raw_message="Approve the baseline.",
                          actor_id="fixture-user")["result"]
    initial = {"expected_revision": 0, "baseline_ref": baseline["baseline_ref"]}
    primary = task("primary") | {"role": "develop", "kind": "change"}
    other = task("other", dependencies=["primary"])
    wrong_branch = "phase/other"
    if submission == "plan":
        command = "plan.commit"
        payload = {**initial, "tasks": [primary, other | {"target_branch": wrong_branch}]}
    else:
        daemon.cli("plan.commit", **scope, request_id="plan", **initial, tasks=[primary])
        command = "change.propose"
        payload = {"change_id": "retarget", "expected_plan_revision": 1, "expected_baseline_revision": 1,
                   "raw_message": "Approve the task update.", "actor_id": "fixture-user"}
        if submission == "edit":
            payload["edits"] = [{"task_id": "primary", "expected_task_revision": 1,
                                  "patch": {"target_branch": wrong_branch}}]
        else:
            payload["new_tasks"] = [other | {"target_branch": wrong_branch}]

    before = daemon.cli("project.status", **scope)
    rejected = daemon.cli_process(command, {**scope, "request_id": "submit", **payload})
    assert rejected.returncode != 0
    error = json.loads(rejected.stderr)["error"]
    assert error["code"] == "INPUT_INVALID" and "target_branch" in error["message"]
    assert daemon.cli("project.status", **scope) == before
    if submission == "plan":
        approved = daemon.cli(command, **scope, request_id="submit", **initial,
                              tasks=[primary, other | {"target_branch": "refs/heads/main"}])["result"]
        assert approved["plan_revision"] == 1
        assert "target_branch" not in daemon.cli("task.get", **scope, task_id="primary")
        assert daemon.cli("task.get", **scope, task_id="other")["target_branch"] == "refs/heads/main"
    else:
        missing = daemon.cli_process("change.get", {**scope, "change_id": payload["change_id"]})
        assert json.loads(missing.stderr)["error"]["code"] == "NOT_FOUND"
        assert missing.returncode != 0


def test_mcp_tool_calls_require_a_credential_and_honor_its_project_scope(local_delivery):
    daemon = local_delivery
    for project in ("alpha", "beta"):
        register_project(daemon, project)
    token = issue_leader_credential(daemon, "alpha")

    async def exercise():
        async with daemon.mcp() as session:
            tools = await session.list_tools()
            assert "delivery_project_status" in {tool.name for tool in tools.tools}
            unauthenticated = await session.call_tool("delivery_project_status", {"project_id": "alpha"})
            assert unauthenticated.isError
            assert "COCO_TOKEN" in " ".join(content.text for content in unauthenticated.content)

        async with daemon.mcp(token) as session:
            alpha = await session.call_tool("delivery_project_status", {"project_id": "alpha"})
            assert not alpha.isError
            assert json.loads(alpha.content[0].text) == daemon.cli("project.status", scope_id="alpha")

            beta = await session.call_tool("delivery_project_status", {"project_id": "beta"})
            assert beta.isError
            assert "project" in " ".join(content.text for content in beta.content).lower()

    async def bounded_exercise():
        async with asyncio.timeout(10):
            await exercise()

    asyncio.run(bounded_exercise())


def test_doctor_job_preserves_project_and_resource_configuration(local_delivery):
    daemon = local_delivery
    for scope in ("alpha", "beta"):
        register_project(daemon, scope)
    alpha = issue_leader_credential(daemon, "alpha")
    beta = issue_leader_credential(daemon, "beta")
    project_before = daemon.cli("project.status", scope_id="alpha")
    resources_before = daemon.resources.read_bytes()

    async def exercise():
        async with asyncio.timeout(10), daemon.mcp(alpha) as session:
            payload = {"scope_id": "alpha", "request_id": "alpha-read-diagnostics"}
            response = await session.call_tool("delivery_command", {"command": "doctor", "payload": payload})
            assert not response.isError
            accepted = json.loads(response.content[0].text)
            assert accepted["accepted"] and accepted["job_id"]
            assert "checks" not in accepted
            repeated = await session.call_tool("delivery_command", {"command": "doctor", "payload": payload})
            assert not repeated.isError
            assert json.loads(repeated.content[0].text) == accepted
            lookup = {"scope_id": "alpha", "job_id": accepted["job_id"]}
            while True:
                result = await session.call_tool("delivery_command", {"command": "job.status", "payload": lookup})
                assert not result.isError
                job = json.loads(result.content[0].text)
                if job["status"] != "RUNNING":
                    break
                await asyncio.sleep(0.025)
            assert job["status"] == "SUCCEEDED", job
            checks = {item["check_id"]: item for item in job["result"]["checks"]}
            assert checks["resources.pool"]["config_group"] == "g"
            assert checks["resources.pool"]["candidate_count"] == 0
            assert checks["github.remote_gates"]["status"] == "UNVERIFIED"
            assert all(checks["github.apps"][key] for key in ("actor", "reason", "action", "verify"))

            async with daemon.mcp(beta) as other:
                result = await other.call_tool("delivery_command", {"command": "job.status", "payload": lookup})
                assert result.isError
                result = await other.call_tool("delivery_command", {
                    "command": "doctor", "payload": {"scope_id": "alpha", "verify_github": True},
                })
                assert result.isError

    asyncio.run(exercise())
    assert daemon.cli("project.status", scope_id="alpha") == project_before
    assert daemon.resources.read_bytes() == resources_before


def test_mcp_worker_survives_disconnect_and_daemon_restart_under_same_attempt(local_delivery):
    daemon = local_delivery
    register_project(daemon, "alpha")
    token = issue_leader_credential(daemon, "alpha")
    daemon.cli(
        "resources.observe",
        scope_id="authority",
        request_id="observe-fixture",
        observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"},
    )
    worker = """
import json
import os
import sys
import time
from pathlib import Path

with Path("worker-attempts").open("a") as attempts:
    attempts.write("started\\n")
deadline = time.monotonic() + 20
while not Path("release-worker").exists():
    if time.monotonic() >= deadline:
        sys.exit(25)
    time.sleep(0.025)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text())
context["schema_version"] = 1
context["outcome"] = "OUTPUT_READY"
context["outputs"] = [{"kind": "object", "ref": sys.argv[1]}]
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context))
"""

    async def start_through_mcp():
        async with asyncio.timeout(10), daemon.mcp(token) as session:
            tools = await session.list_tools()
            assert "delivery_command" in {tool.name for tool in tools.tools}

            async def call(command, **payload):
                result = await session.call_tool(
                    "delivery_command", {"command": command, "payload": {"scope_id": "alpha", **payload}}
                )
                assert not result.isError, result.content
                return json.loads(result.content[0].text)

            async def write(command, **payload):
                response = await call(command, request_id=f"mcp-{command}", **payload)
                assert response["accepted"] is True
                return response["result"]

            await write(
                "baseline.confirm",
                expected_revision=0,
                baseline={"requirements": ["REQ-1"]},
                raw_message="Approve the fixture baseline.",
                actor_id="fixture-user",
            )
            project = (await call("project.status"))["project"]
            await write(
                "plan.commit",
                expected_revision=0,
                baseline_ref=project["baseline_ref"],
                tasks=[{
                    "task_id": "work",
                    "role": "test",
                    "kind": "analysis",
                    "goal": "Produce a verifiable result after the MCP session closes.",
                    "owned_paths": [],
                    "dependencies": [],
                }],
            )
            await write("run.start", expected_revision=0)
            output = await write("object.put", content="Observed fixture output.")
            candidates = await call("resources.candidates", role="test", config_groups=["g"])
            chain = await write(
                "subagent.plan_chain",
                task_id="work",
                expected_revision=1,
                config_groups=["g"],
                ordered_option_ids=[candidates["candidates"][0]["option_id"]],
                selection_reason="Validate one daemon-managed fixture.",
            )
            attempt = await write(
                "subagent.reserve",
                task_id="work",
                expected_revision=1,
                chain_id=chain["chain_id"],
                requested_model="fixture",
                requested_effort="high",
                invocation={
                    "mode": "cli",
                    "argv": [sys.executable, "-c", worker, output["object_ref"]],
                    "cwd": str(daemon.workspace),
                    "harness_family": "fixture",
                },
            )
            await write(
                "subagent.start",
                attempt_id=attempt["attempt_id"],
                expected_revision=attempt["revision"],
                ticket=attempt["ticket"],
                plan_digest=attempt["plan_digest"],
            )
            while (await call("subagent.status", attempt_id=attempt["attempt_id"]))["state"] != "RUNNING":
                await asyncio.sleep(0.025)
            return attempt["attempt_id"]

    attempt_id = asyncio.run(start_through_mcp())
    assert daemon.cli("subagent.status", scope_id="alpha", attempt_id=attempt_id)["state"] == "RUNNING"

    daemon.close()
    daemon.start()
    (daemon.workspace / "release-worker").touch()

    deadline = time.monotonic() + 10
    while True:
        observed = daemon.cli("subagent.status", scope_id="alpha", attempt_id=attempt_id)
        if observed["state"] in {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"}:
            break
        assert time.monotonic() < deadline, observed
        time.sleep(0.025)

    assert observed["state"] == "SUCCEEDED"
    assert observed["exit_code"] == 0
    assert (daemon.workspace / "worker-attempts").read_text().splitlines() == ["started"]
    project = daemon.cli("project.status", scope_id="alpha")
    assert [attempt["attempt_id"] for attempt in project["attempts"]] == [attempt_id]
