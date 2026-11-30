"""Verify session cursors and actionable work through the public CLI/MCP."""

import asyncio
import json

import pytest

from cli.client import request
from controller.errors import DeliveryError
from test_capacity_scope_contract import configure, reserve
from test_execution_contract import ExecutionProject, start_arguments
from test_transport_contract import local_delivery


def test_mcp_inbox_uses_persisted_consumption_after_reconnect(local_delivery):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    owner = project.write("credential.issue", role="leader", identity="inbox-owner")["token"]
    other = project.write("credential.issue", role="leader", identity="other-inbox-owner")["token"]
    bound = {"session_id": "durable-inbox"}

    async def scoped(command, token=owner, **payload):
        return await request(command, project.payload(**payload), home=daemon.home, token=token)

    async def inbox(client, **selectors):
        response = await client.call_tool("delivery_events_read", {"project_id": "alpha", **bound, **selectors})
        assert not response.isError, response
        return [json.loads(item.text) for item in response.content]

    attempt = project.write("subagent.reserve", **project.reservation(project.chain(), {
        "mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}))
    began = project.write("subagent.begin", **start_arguments(attempt))
    running = project.write("subagent.bind", attempt_id=began["attempt_id"], expected_revision=began["revision"], handle="fixture:ended")
    project.write("subagent.confirm_exit", attempt_id=running["attempt_id"], expected_revision=running["revision"],
                  exit_code=7, evidence_ref="fixture:failed")

    plan = {**bound, "waiting_on": ["user"], "resume_trigger": "next user message", "next_action": "Ask whether to retry the failed check."}

    async def consume():
        async with asyncio.timeout(10), daemon.mcp(owner) as client:
            session = (await scoped("session.bind", **bound, harness="fixture", capabilities={}))["result"]
            initial = await inbox(client)
            failure, = (event for event in initial if event["kind"] == "subagent.confirm_exit")
            cursor = failure["seq"]
            shown = (await scoped("events.ack", **bound, expected_revision=session["revision"], cursor=cursor))["result"]
            assert shown["displayed_cursor"] == cursor and shown["consumed_cursor"] == 0
            assert failure in await inbox(client)
            with pytest.raises(DeliveryError) as actionable:
                await scoped("session.yield", **plan, expected_revision=shown["revision"])
            assert actionable.value.code == "ACTIONABLE_WORK"
            consumed = (await scoped("events.ack", **bound, expected_revision=shown["revision"], cursor=cursor, consumed=True))["result"]
            return failure, consumed

    failure, consumed = asyncio.run(consume())
    daemon.close()
    daemon.start()

    async def reconnect():
        async with asyncio.timeout(10), daemon.mcp(owner) as client:
            resumed = await inbox(client)
            assert resumed and all(item["seq"] > failure["seq"] for item in resumed)
            assert failure in await inbox(client, cursor=0)
            assert await scoped("session.status", **bound) == consumed
            unknown = {**plan, "waiting_on": ["absent-work"]}
            with pytest.raises(DeliveryError) as unresolved:
                await scoped("session.yield", **unknown, expected_revision=consumed["revision"])
            assert unresolved.value.code == "DEPENDENCY_UNSATISFIED"
            pending = (await scoped("session.yield", **plan, expected_revision=consumed["revision"]))["result"]
            assert (pending["next_action"], pending["resume_trigger"]) == (plan["next_action"], plan["resume_trigger"])
            with pytest.raises(DeliveryError) as stranger:
                await scoped("session.status", token=other, **bound)
            assert stranger.value.code == "PERMISSION_REQUIRED"
            async with daemon.mcp(other) as visitor:
                forbidden = await visitor.call_tool("delivery_events_read", {"project_id": "alpha", **bound, "cursor": 0})
                assert forbidden.isError

    asyncio.run(reconnect())


def test_yield_does_not_confuse_free_capacity_with_an_eligible_queued_ticket(local_delivery):
    daemon = local_delivery
    configure(daemon)
    scope = {"scope_id": "alpha"}

    def write(command, label, **payload):
        return daemon.cli(command, **scope, request_id=label, **payload)["result"]

    def reject(command, label, code, **payload):
        result = daemon.cli_process(command, {**scope, "request_id": label, **payload})
        assert result.returncode != 0 and json.loads(result.stderr)["error"]["code"] == code

    active = write("subagent.begin", "occupy-group", **start_arguments(reserve(daemon, "first")))
    waiting = reserve(daemon, "second")
    assert waiting["state"] == "QUEUED"
    write("subagent.confirm_exit", "free-group", attempt_id=active["attempt_id"], expected_revision=active["revision"],
          exit_code=7, evidence_ref="fixture:ended")
    session_id = {"session_id": "wait-for-approved-resources"}
    session = write("session.bind", "bind-resource-wait", **session_id, harness="fixture", capabilities={})
    failure, = (event for event in daemon.cli("events.read", **scope) if event["kind"] == "subagent.confirm_exit")
    acknowledged = write("events.ack", "consume-failure", **session_id, expected_revision=session["revision"], cursor=failure["seq"], consumed=True)

    original = daemon.resources.read_bytes()
    changed = json.loads(original)
    changed["g"]["pool"]["test"][0]["model"] = "not-in-approved-chain"
    daemon.resources.write_text(json.dumps(changed))
    capacity = daemon.cli("resources.candidates", **scope, role="test", config_groups=["g"])["capacity_by_group"]["g"]
    assert capacity["available_for_admission"] == 1 and capacity["queued"] == 1
    reject("subagent.begin", "begin-with-removed-option", "RESOURCE_UNAVAILABLE", **start_arguments(waiting))
    plan = {**session_id, "waiting_on": [waiting["attempt_id"]], "resume_trigger": "approved resource returns",
            "next_action": "Recheck admission using the existing approved ticket."}
    sleeping = write("session.yield", "wait-for-original-option", **plan, expected_revision=acknowledged["revision"])
    assert sleeping["waiting_on"] == plan["waiting_on"]

    daemon.resources.write_bytes(original)
    reject("session.yield", "do-not-yield-eligible-ticket", "ACTIONABLE_WORK", **plan, expected_revision=sleeping["revision"])
    admitted = write("subagent.begin", "begin-restored-option", **start_arguments(waiting))
    assert admitted["attempt_id"] == waiting["attempt_id"] and admitted["state"] == "STARTING"
