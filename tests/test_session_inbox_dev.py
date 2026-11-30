import pytest

from controller.core import Caller
from controller.errors import DeliveryError

from test_controller_contract import harness


def test_bound_session_restarts_from_consumed_cursor_and_keeps_display_independent(harness):
    harness.ready_project("alpha")
    session_id = "fixture-session"
    bound = harness.write("session.bind", "alpha", session_id=session_id, harness="fixture", capabilities={})["result"]
    first = harness.query("events.read", "alpha", session_id=session_id)
    cursor = first[-1]["seq"]
    shown = harness.write("events.ack", "alpha", session_id=session_id, expected_revision=bound["revision"],
                          cursor=cursor)["result"]
    assert harness.query("events.read", "alpha", session_id=session_id)[:len(first)] == first
    consumed = harness.write("events.ack", "alpha", session_id=session_id, expected_revision=shown["revision"],
                              cursor=cursor, consumed=True)["result"]
    harness.restart()

    after = harness.query("events.read", "alpha", session_id=session_id)
    assert after and all(event["seq"] > cursor for event in after)
    assert harness.query("events.read", "alpha", session_id=session_id, cursor=0)[:len(first)] == first
    assert harness.query("session.status", "alpha", session_id=session_id) == consumed
    stranger = Caller("another-leader", "leader", "alpha")
    for command in ("session.status", "events.read"):
        with pytest.raises(DeliveryError) as forbidden:
            harness.query(command, "alpha", session_id=session_id, caller=stranger)
        assert forbidden.value.code == "PERMISSION_REQUIRED"


def test_unconsumed_current_failure_prevents_yield_until_disposition_is_recorded(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    attempt = harness.attempt_command("bind", "alpha", attempt, handle="fixture:ended")
    harness.attempt_command("confirm_exit", "alpha", attempt, exit_code=7, evidence_ref="fixture:failed")
    failed = next(event for event in harness.query("events.read", "alpha") if event["kind"] == "subagent.confirm_exit")
    session = harness.write("session.bind", "alpha", session_id="fixture-session", harness="fixture", capabilities={})["result"]
    plan = {"session_id": session["session_id"], "expected_revision": session["revision"], "waiting_on": ["user"],
            "resume_trigger": "next user message", "next_action": "Ask whether to retry the failed check."}
    with pytest.raises(DeliveryError) as actionable:
        harness.write("session.yield", "alpha", **plan)
    assert actionable.value.code == "ACTIONABLE_WORK"
    consumed = harness.write("events.ack", "alpha", session_id=session["session_id"], expected_revision=session["revision"],
                              cursor=failed["seq"], consumed=True)["result"]
    plan["expected_revision"] = consumed["revision"]
    with pytest.raises(DeliveryError) as unknown:
        harness.write("session.yield", "alpha", **(plan | {"waiting_on": ["absent-job"]}))
    assert unknown.value.code == "DEPENDENCY_UNSATISFIED"
    yielded = harness.write("session.yield", "alpha", **plan)["result"]
    assert yielded["next_action"] == plan["next_action"]
    assert yielded["consumed_cursor"] == failed["seq"]
