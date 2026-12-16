"""Independent COCO-BETA-R8 Oracle: real Controller, SQLite, and deliveryd.

Expectations come from docs/specs/spike/controller.md, COCO-BETA-R8.
Runtime execution is deliberately left to the integration verifier.
"""

import asyncio
import inspect
import json
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

import mcp_facade
from cli.client import request
from controller.errors import DeliveryError
from test_controller_contract import ControllerFixture
from test_execution_contract import ExecutionProject, checkout, git
from test_transport_contract import LocalDelivery


@pytest.fixture
def native(tmp_path):
    fixture = ControllerFixture(tmp_path)
    try:
        fixture.ready_project("alpha")
        fixture.observe_native()
        yield fixture
    finally:
        fixture.controller.close()


@pytest.fixture
def service(tmp_path):
    resources = tmp_path / "resources.json"
    resources.write_text(json.dumps({"g": {
        "maxConcurrent": 1,
        "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]},
    }}), encoding="utf-8")
    # Short homes keep the real Unix socket path within the platform limit.
    with TemporaryDirectory(prefix="cc-r8-") as directory:
        daemon = LocalDelivery(Path(directory), tmp_path, resources)
        try:
            daemon.start()
            yield daemon
        finally:
            daemon.close()


@pytest.fixture
def project(service, checkout):
    repository, _ = checkout
    return ExecutionProject(service, repository)


def dispatch_payload(fixture, project_id="alpha", **overrides):
    revision = fixture.query("task.get", project_id, task_id="work")["task_revision"]
    return {"task_id": "work", "expected_revision": revision,
            "config_groups": ["g"], **overrides}


def dispatch(fixture, project_id="alpha", **overrides):
    return fixture.write("task.dispatch", project_id,
                         **dispatch_payload(fixture, project_id, **overrides))["result"]


def records(fixture, kind):
    return fixture.controller.store.find("alpha", kind)


def latest(project):
    return project.read("events.read", cursor=0, limit=500)[-1]["seq"]


async def wait(project, **payload):
    return await request("project.wait", {"scope_id": "alpha", **payload},
                         home=project.daemon.home)


def assert_wait_flags(result, *, matched=False, timed_out=False, gap=False, stopped=False):
    assert result["matched"] is matched
    assert result["timed_out"] is timed_out
    assert result["gap_detected"] is gap
    assert result["snapshot_required"] is gap
    assert result["stopped"] is stopped


def test_dispatch_replay_returns_identical_response_without_duplicate_records(native):
    payload = dispatch_payload(native)
    first = native.write("task.dispatch", "alpha", request_id="r8-replay", **payload)
    chains, attempts = records(native, "chain"), records(native, "attempt")
    assert len(chains) == len(attempts) == 1

    replay = native.write("task.dispatch", "alpha", request_id="r8-replay", **payload)

    assert replay == first
    assert records(native, "chain") == chains
    assert records(native, "attempt") == attempts


def test_dispatch_prepares_workspace_and_runs_stdio_to_output_ready(service, checkout):
    repository, commit = checkout
    project = ExecutionProject(service, repository, kind="document")
    revision = project.read("task.get", task_id="work")["task_revision"]
    result = project.write(
        "task.dispatch", task_id="work", expected_revision=revision, config_groups=["g"],
        workspace_prepare={"branch": "feature/r8-dispatch", "base_commit": commit},
        invocation={"mode": "cli", "adapter": "stdio_file", "harness_family": "stdio",
                    "command": [sys.executable, "-c", "print('r8 stdout receipt')"]},
    )
    assert result["dispatch_state"] == "STARTED"
    assert result["host_action"] is None
    assert result["dispatch_id"] and result["chain_id"]
    assert result["attempt_id"] == result["attempt"]["attempt_id"]
    workspace = Path(result["workspace"])
    assert workspace != repository and workspace.is_dir()
    assert git(workspace, "branch", "--show-current") == "feature/r8-dispatch"
    assert git(workspace, "rev-parse", "HEAD") == commit

    ended = project.wait_for_attempt(result["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})
    assert ended["state"] == "SUCCEEDED", ended
    record = project.read("task.get", task_id="work")
    assert record["state"] == "OUTPUT_READY"
    manifest = project.read("object.get", object_ref=record["output_manifest_ref"])
    [output] = json.loads(manifest["content"])["outputs"]
    assert output["kind"] == "object"
    assert project.read("object.get", object_ref=output["ref"])["content"].strip() == "r8 stdout receipt"


def test_native_dispatch_host_action_can_begin_without_payload_repair(native):
    result = dispatch(native)
    assert result["dispatch_state"] == "AWAITING_HOST_LAUNCH"
    action = result["host_action"]
    assert action["action"] == "native_launch_and_bind"
    assert action["begin_command"] == "subagent.begin"
    assert action["bind_command"] == "subagent.bind"
    assert action["context_ref"] == result["attempt"]["context_ref"]
    assert native.query("object.get", "alpha", object_ref=action["context_ref"])["content"]

    # Forward the advertised payload verbatim, including scope and request ID.
    begun = native.controller.execute(action["begin_command"], action["begin_payload"],
                                      native.leader("alpha"))["result"]
    assert begun["attempt_id"] == result["attempt_id"]
    assert begun["state"] == "STARTING"


def test_dispatch_queues_when_another_task_occupies_the_only_slot(native):
    native.ready_project("beta")
    chain = native.plan_chain("beta", native.candidates("beta"))
    occupied = native.begin("beta", native.reserve("beta", chain))
    native.attempt_command("bind", "beta", occupied, handle="r8:occupied")

    result = dispatch(native)

    assert result["dispatch_state"] == "QUEUED"
    assert result["attempt"]["state"] == "QUEUED"
    assert result["host_action"] is None


def test_dispatch_rejects_external_writer_while_native_attempt_is_open(native):
    chain = native.plan_chain("alpha", native.candidates("alpha"))
    held = native.reserve("alpha", chain)
    before = records(native, "attempt")
    with pytest.raises(DeliveryError) as error:
        dispatch(native, invocation={
            "mode": "cli", "adapter": "stdio_file", "harness_family": "stdio",
            "command": [sys.executable, "-c", "print('must not launch')"],
        })
    assert error.value.code == "STATE_CONFLICT"
    assert records(native, "attempt") == before
    assert native.query("subagent.status", "alpha", attempt_id=held["attempt_id"])["state"] == "RESERVED"


def test_dispatch_rejects_empty_and_unavailable_candidate_pools(tmp_path):
    # No host observation makes the configured native candidates unavailable.
    for name, models in (("empty", ()), ("unavailable", ("first",))):
        root = tmp_path / name
        root.mkdir()
        fixture = ControllerFixture(root)
        try:
            fixture.write_resources(models=models)
            fixture.ready_project("alpha")
            with pytest.raises(DeliveryError) as error:
                dispatch(fixture)
            assert error.value.code == "RESOURCE_UNAVAILABLE"
            assert records(fixture, "attempt") == []
            assert records(fixture, "chain") == []
        finally:
            fixture.controller.close()


def test_dispatch_rejects_unknown_fields_with_structured_error(native):
    with pytest.raises(DeliveryError) as error:
        dispatch(native, unsupported_flag=True)
    assert error.value.code == "INPUT_INVALID"
    assert "/unsupported_flag" in error.value.details["unknown_fields"]
    assert records(native, "attempt") == []


def test_wait_returns_existing_events_and_consistent_cursors(project):
    expected = project.read("events.read", cursor=0, limit=500)
    started = time.monotonic()
    result = asyncio.run(wait(project, after_cursor=0, timeout_seconds=10, limit=500))
    assert time.monotonic() - started < 2.5
    assert_wait_flags(result, matched=True)
    assert result["events"] == expected
    assert all(event["seq"] > 0 for event in result["events"])
    assert result["next_cursor"] == result["events"][-1]["seq"]
    assert result["latest_cursor"] >= result["next_cursor"]


def test_wait_wakes_on_a_second_clients_mutation_without_polling(project):
    cursor = latest(project)

    async def exercise():
        pending = asyncio.create_task(wait(project, after_cursor=cursor, timeout_seconds=10))
        try:
            await asyncio.sleep(0.2)
            assert not pending.done(), "Wait returned before a new event existed"
            started = time.monotonic()
            await request("session.bind", project.payload(
                session_id="r8-wakeup", harness="fixture", capabilities={}),
                home=project.daemon.home)
            result = await asyncio.wait_for(pending, timeout=2.5)
            assert time.monotonic() - started < 2.5
            return result
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    result = asyncio.run(exercise())
    assert_wait_flags(result, matched=True)
    assert any(event["kind"] == "session.bind" and event["seq"] > cursor
               for event in result["events"])


def test_wait_times_out_without_new_events(project):
    cursor = latest(project)
    started = time.monotonic()
    result = asyncio.run(wait(project, after_cursor=cursor, timeout_seconds=0.35))
    elapsed = time.monotonic() - started
    assert 0.30 <= elapsed < 2.5
    assert_wait_flags(result, timed_out=True)
    assert result["events"] == []


def test_wait_reports_future_cursor_gap_immediately(project):
    started = time.monotonic()
    result = asyncio.run(wait(project, after_cursor=999999, timeout_seconds=10))
    assert time.monotonic() - started < 1
    assert_wait_flags(result, gap=True)
    assert result["events"] == []


def test_wait_applies_event_task_and_attempt_filters(native):
    chain = native.plan_chain("alpha", native.candidates("alpha"))
    held = native.reserve("alpha", chain)
    native.begin("alpha", held)
    events = native.query("events.read", "alpha", cursor=0, limit=500)
    expected = [event for event in events if event["kind"] == "subagent.begin"]
    assert expected
    filters = {"event_types": ["subagent.begin"], "task_ids": ["work"],
               "attempt_ids": [held["attempt_id"]]}
    result = native.query("project.wait", "alpha", after_cursor=0,
                          timeout_seconds=0, **filters)
    assert_wait_flags(result, matched=True)
    assert result["events"] == expected
    # Each filter must exclude otherwise matching events independently.
    for key in filters:
        rejected = native.query("project.wait", "alpha", after_cursor=0,
                                timeout_seconds=0, **(filters | {key: ["absent"]}))
        assert_wait_flags(rejected, timed_out=True)
        assert rejected["events"] == []


def test_wait_uses_session_consumed_cursor_and_acknowledges_returned_batch(native):
    bound = native.write("session.bind", "alpha", session_id="r8-session",
                         harness="fixture", capabilities={})["result"]
    cursor = native.query("events.read", "alpha", cursor=0)[-1]["seq"]
    native.write("events.ack", "alpha", session_id="r8-session",
                 expected_revision=bound["revision"], cursor=cursor, consumed=True)
    dispatch(native)
    expected = native.query("events.read", "alpha", cursor=cursor, limit=500)
    assert expected

    result = native.query("project.wait", "alpha", session_id="r8-session",
                          ack_consumed=True, timeout_seconds=0, limit=500)

    assert_wait_flags(result, matched=True)
    assert result["events"] == expected
    assert all(event["seq"] > cursor for event in result["events"])
    assert result["next_cursor"] == expected[-1]["seq"]
    session = native.query("session.status", "alpha", session_id="r8-session")
    assert session["consumed_cursor"] == result["next_cursor"]


def test_wait_is_woken_cleanly_by_daemon_stop(project):
    cursor = latest(project)

    async def exercise():
        pending = asyncio.create_task(wait(project, after_cursor=cursor, timeout_seconds=15))
        try:
            await asyncio.sleep(0.2)
            assert not pending.done()
            started = time.monotonic()
            stopped, result = await asyncio.wait_for(asyncio.gather(
                request("daemon.stop", {"scope_id": "authority"}, home=project.daemon.home),
                pending,
            ), timeout=3)
            assert time.monotonic() - started < 3
            assert stopped["stopped"] is True
            return result
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    result = asyncio.run(exercise())
    assert_wait_flags(result, stopped=True)
    assert result["events"] == []
    assert project.daemon.daemon.wait(timeout=3) == 0


def test_command_contract_exposes_exact_dispatch_and_wait_fields(native):
    contracts = {
        "task.dispatch": (
            {"scope_id", "request_id", "task_id", "expected_revision", "config_groups"},
            {"run_id", "workspace_prepare", "ordered_option_ids", "constraints", "allow_cross_group",
             "selection_reason", "max_attempts_per_candidate", "max_total_attempts", "invocation"},
        ),
        "project.wait": (
            {"scope_id"},
            {"after_cursor", "session_id", "timeout_seconds", "limit", "event_types", "task_ids",
             "attempt_ids", "include_authority", "ack_consumed", "wait_for", "wave_job_id",
             "verification_id", "include_brief"},
        ),
    }
    for command, (required, optional) in contracts.items():
        contract = native.query("command.contract", "authority", caller=native.operator, command=command)
        assert contract["command"] == command
        assert set(contract["required_fields"]) == required
        assert set(contract["optional_fields"]) == optional


def test_mcp_facade_exposes_callable_async_dispatch_and_wait_tools():
    for name in ("delivery_task_dispatch", "delivery_project_wait"):
        tool = getattr(mcp_facade, name)
        assert callable(tool)
        assert inspect.iscoroutinefunction(tool)
    registered = asyncio.run(mcp_facade.server.list_tools())
    assert {"delivery_task_dispatch", "delivery_project_wait"} <= {tool.name for tool in registered}
