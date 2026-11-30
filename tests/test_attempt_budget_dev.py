"""Exercise task and approved chain attempt limits together."""

import pytest

from controller.errors import DeliveryError
from test_context_dev import _plan, harness
from test_controller_contract import task


def _chain(harness, limit):
    options = harness.candidates("alpha")["candidates"]
    return harness.write("subagent.plan_chain", "alpha", task_id="work", expected_revision=1,
        config_groups=["g"], ordered_option_ids=[item["option_id"] for item in options],
        selection_reason="Use the approved fallback order.", max_total_attempts=limit,
        max_attempts_per_candidate=2)["result"]["chain_id"]


def test_task_attempt_alias_conflict_rejects_plan_commit(harness):
    proposed = task("work") | {"max_attempts": 3, "budget": {"max_attempts": 1}}
    with pytest.raises(DeliveryError) as denied:
        _plan(harness, proposed)
    assert denied.value.code == "INPUT_INVALID"
    assert harness.query("project.status", "alpha")["tasks"] == []


@pytest.mark.parametrize(("budget", "chain_limit"), [
    ({"budget": {"max_attempts": 1}}, 2),
    ({"max_attempts": 3}, 1),
])
def test_fallback_respects_both_task_and_approved_chain_limits(harness, budget, chain_limit):
    _plan(harness, task("work") | budget)
    chain = _chain(harness, chain_limit)
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    failed = harness.write("subagent.report_start_failure", "alpha", attempt_id=attempt["attempt_id"],
        expected_revision=attempt["revision"], failure_class="RESOURCE_TRANSIENT", evidence_ref="checked-start",
        confirmed_not_created=True)["result"]
    with pytest.raises(DeliveryError) as denied:
        harness.write("subagent.next_fallback", "alpha", attempt_id=failed["attempt_id"],
                      expected_revision=failed["revision"])
    assert denied.value.code == "RETRY_EXHAUSTED"
    assert harness.query("task.get", "alpha", task_id="work")["state"] == "BLOCKED"


def test_nested_attempt_limit_also_blocks_business_retry(harness):
    _plan(harness, task("work") | {"budget": {"max_attempts": 1}})
    attempt = harness.begin("alpha", harness.reserve("alpha", _chain(harness, 2)))
    harness.write("subagent.confirm_exit", "alpha", attempt_id=attempt["attempt_id"],
                  expected_revision=attempt["revision"], exit_code=1, evidence_ref="observed-exit")
    current = harness.query("task.get", "alpha", task_id="work")
    with pytest.raises(DeliveryError) as denied:
        harness.write("task.retry", "alpha", task_id="work", expected_revision=current["revision"], reason="retry")
    assert denied.value.code == "RETRY_EXHAUSTED"
