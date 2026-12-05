"""Confirm a persisted native input wait through scoped Controller connections."""

import asyncio
import json

import pytest

from cli.client import request
from controller.errors import DeliveryError
from test_execution_contract import ExecutionProject, start_arguments
from test_transport_contract import local_delivery, register_project


def test_scoped_input_wait_survives_restart_and_only_accepts_the_current_host_event(local_delivery):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    register_project(daemon, "beta")

    def record_in_other_project(label, pending):
        attempt_id = pending["attempt_id"]
        assert project.read("subagent.status", attempt_id=attempt_id) == pending
        written = daemon.cli("object.put", scope_id="beta", request_id=f"continue-beta-{label}", content=label)
        assert written["accepted"] is True
        received = daemon.cli("object.get", scope_id="beta", object_ref=written["result"]["object_ref"])
        assert received["content"] == label
        assert project.read("subagent.status", attempt_id=attempt_id) == pending

    invocation = {"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}
    reserved = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    began = project.write("subagent.begin", **start_arguments(reserved))
    assert began["state"] == "STARTING"
    record_in_other_project("before-host-bind", began)
    handle = "fixture:execution-awaiting-approval"
    running = project.write("subagent.bind", attempt_id=began["attempt_id"], expected_revision=began["revision"], handle=handle)
    native = {"attempt_id": running["attempt_id"]}
    test_token = project.write("credential.issue", **native, role="test", identity="fixture-worker", task_id="work")["token"]
    leader_token = project.write("credential.issue", role="leader", identity="fixture-leader")["token"]

    async def scoped(command, token, **payload):
        return (await request(command, project.payload(**payload), home=daemon.home, token=token))["result"]

    async def block_twice():
        first = await scoped("object.put", test_token, content="The fixture requires authentication.")
        waiting = await scoped("subagent.waiting", test_token, **native, expected_revision=running["revision"],
                               reason="auth", request_ref=first["object_ref"], unblock_condition="Host reports authentication accepted")
        second = await scoped("object.put", test_token, content="The authenticated fixture now requires approval.")
        wait = await scoped("subagent.waiting", test_token, **native, expected_revision=waiting["revision"],
                            reason="approval", request_ref=second["object_ref"], unblock_condition="Host reports approval accepted")
        return first["object_ref"], wait

    superseded, waiting = asyncio.run(block_twice())
    assert waiting["state"] == "WAITING_INPUT" and waiting["wait_reported_by"] == "fixture-worker"
    daemon.close()
    daemon.start()
    current = project.read("subagent.status", **native)
    assert current == waiting
    assert current["wait_request_ref"] != superseded
    assert current["wait_reason"] == "approval" and current["unblock_condition"] == "Host reports approval accepted"
    record_in_other_project("before-approval-observation", current)

    def capacity():
        resource = project.read("resources.candidates", role="test", config_groups=["g"], task_id="work")
        return resource["capacity_by_group"]["g"]

    assert capacity()["available_for_admission"] == 0
    event = {"project_id": "alpha", **native, "authority_epoch": current["epoch"], "handle": handle,
             "request_ref": current["wait_request_ref"], "event": "input_accepted", "event_id": "fixture-host-event"}
    old = project.write("object.put", content=json.dumps({**event, "request_ref": superseded}))["object_ref"]
    new = project.write("object.put", content=json.dumps(event))["object_ref"]
    binding = {**native, "expected_revision": current["revision"], "handle": handle,
               "wait_request_ref": current["wait_request_ref"], "host_event_ref": new}

    async def attempt_resume():
        with pytest.raises(DeliveryError) as worker:
            await scoped("subagent.resume", test_token, **binding)
        assert worker.value.code == "PERMISSION_REQUIRED"
        with pytest.raises(DeliveryError) as stale:
            await scoped("subagent.resume", leader_token, **{**binding, "host_event_ref": old})
        assert stale.value.code == "EVIDENCE_STALE"
        assert project.read("subagent.status", **native) == waiting
        return await scoped("subagent.resume", leader_token, **binding)

    resumed = asyncio.run(attempt_resume())
    assert resumed["state"] == "RUNNING" and resumed["attempt_id"] == current["attempt_id"] and resumed["handle"] == handle
    assert resumed["input_resume"] == {"host_event_ref": new, "recorded_by": "fixture-leader", "observation_source": "leader_attested"}
    assert capacity()["available_for_admission"] == 0
    released = project.write("subagent.confirm_exit", **native, expected_revision=resumed["revision"], exit_code=1,
                             evidence_ref="fixture-host:execution-ended")
    assert released["terminal_confirmed"] and capacity()["available_for_admission"] == 1
