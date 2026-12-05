import json

import pytest

from controller.core import Caller
from controller.errors import DeliveryError

from test_controller_contract import competing_projects, harness


def test_native_input_wait_survives_restart_and_requires_the_matching_host_event(competing_projects):
    app = competing_projects
    chain = app.plan_chain("alpha", app.candidates("alpha"))
    attempt = app.begin("alpha", app.reserve("alpha", chain))
    handle = {"native_task_id": "fixture-handle"}
    active = app.attempt_command("bind", "alpha", attempt, handle=handle)
    request = app.write("object.put", "alpha", content="The host requests an approval.")["result"]["object_ref"]
    waiting = app.write("subagent.waiting", "alpha", caller=Caller("worker", "test", "alpha", "work", True),
        attempt_id=active["attempt_id"], expected_revision=active["revision"], reason="approval",
        request_ref=request, unblock_condition="Approve the tool invocation in the existing host session.")["result"]
    app.restart()
    current = app.query("subagent.status", "alpha", attempt_id=waiting["attempt_id"])
    assert current == waiting
    assert current["wait_request_ref"] == request and current["state"] == "WAITING_INPUT"
    assert app.candidates("beta")["capacity_by_group"]["g"]["available_for_admission"] == 0

    event = {"project_id": "alpha", "attempt_id": waiting["attempt_id"], "authority_epoch": waiting["epoch"],
             "handle": handle, "request_ref": request, "event": "input_accepted", "event_id": "observed-host-event"}
    wrong = app.write("object.put", "alpha", content=json.dumps(event | {"handle": "other"}))["result"]["object_ref"]
    with pytest.raises(DeliveryError) as stale:
        app.attempt_command("resume", "alpha", waiting, handle=handle, wait_request_ref=request, host_event_ref=wrong)
    assert stale.value.code == "EVIDENCE_STALE"
    reference = app.write("object.put", "alpha", content=json.dumps(event))["result"]["object_ref"]
    resumed = app.attempt_command("resume", "alpha", waiting, handle=handle, wait_request_ref=request,
                                  host_event_ref=reference)
    assert resumed["state"] == "RUNNING" and resumed["handle"] == handle
    assert resumed["input_resume"]["host_event_ref"] == reference
    assert resumed["input_resume"]["observation_source"] == "leader_attested"
    assert app.candidates("beta")["capacity_by_group"]["g"]["available_for_admission"] == 0
