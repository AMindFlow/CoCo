"""Verify explicit execution wall limits on native and CLI admission."""

import json
import sys
import time

import pytest

from controller.errors import DeliveryError
from test_context_dev import _plan, _reserve_native, harness
from test_controller_contract import task
from test_execution_contract import start_arguments
from test_transport_contract import local_delivery, register_project


@pytest.mark.parametrize("limit", [{"max_execution_wall_seconds": 1}, {"budget": {"max_execution_wall_minutes": 1}}])
def test_unenforceable_native_wall_limit_does_not_reserve_capacity(harness, limit):
    _plan(harness, task("work") | limit)
    with pytest.raises(DeliveryError) as rejected:
        _reserve_native(harness, 1)
    assert rejected.value.code == "CAPABILITY_UNSUPPORTED"
    assert harness.query("project.status", "alpha")["attempts"] == []


def test_cli_enforces_task_brief_minutes_after_launch(local_delivery):
    client = local_delivery
    scope = "alpha"
    register_project(client, scope)
    baseline = client.cli("baseline.confirm", scope_id=scope, request_id="wall-baseline", expected_revision=0,
                          baseline={"requirements": ["wall limit"]}, raw_message="Approve fixture", actor_id="test")
    client.cli("plan.commit", scope_id=scope, request_id="wall-plan", expected_revision=0,
               baseline_ref=baseline["result"]["baseline_ref"],
               tasks=[task("work") | {"budget": {"max_execution_wall_minutes": 0.005}}])
    client.cli("run.start", scope_id=scope, request_id="wall-run", expected_revision=0)
    client.cli("resources.observe", scope_id="authority", request_id="wall-observe",
               observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"})
    candidates = client.cli("resources.candidates", scope_id=scope, role="test", config_groups=["g"])
    chain = client.cli("subagent.plan_chain", scope_id=scope, task_id="work", request_id="wall-chain", expected_revision=1,
        config_groups=["g"], ordered_option_ids=[candidates["candidates"][0]["option_id"]],
        selection_reason="Test the explicit wall-time budget")["result"]
    attempt = client.cli("subagent.reserve", scope_id=scope, task_id="work", request_id="wall-reserve", expected_revision=1,
        chain_id=chain["chain_id"], requested_model="fixture", requested_effort="high",
        invocation={"mode": "cli", "argv": [sys.executable, "-c", "import time; time.sleep(30)"]})["result"]
    assert attempt["max_execution_wall_seconds"] == pytest.approx(0.3)
    client.cli("subagent.start", scope_id=scope, request_id="wall-start", **start_arguments(attempt))

    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        status = client.cli("subagent.status", scope_id=scope, attempt_id=attempt["attempt_id"])
        if status["state"] == "FAILED":
            break
        time.sleep(0.03)
    assert status["state"] == "FAILED" and status["terminal_confirmed"] is True
    assert status["failure_class"] == "EXECUTION_TIMEOUT"
    spool = client.home / "spool" / attempt["attempt_id"] / "plan.json"
    assert json.loads(spool.read_text())["wall_seconds"] == pytest.approx(0.3)
