import pytest

from controller.errors import DeliveryError

from test_controller_contract import harness, task


def test_candidate_set_cannot_authorize_an_option_outside_the_task_scope(harness):
    workspace = harness.root / "alpha"
    workspace.mkdir()
    harness.write("project.register", "alpha", caller=harness.operator, expected_absent=True, name="selection",
                  repository_id="42", target_branch="main", workspace=str(workspace),
                  policy={"resources": {"config_groups": ["g"], "constraints": {"harness": "native"}}})
    baseline = harness.confirm_baseline("alpha")
    policy = {"config_group": "g", "allowed_roles": ["test"], "constraints": {"model": "first"}}
    harness.write("plan.commit", "alpha", expected_revision=0, baseline_ref=baseline,
                  tasks=[task("work") | {"resource_policy": policy}])
    harness.write("run.start", "alpha", expected_revision=0)
    harness.observe_native()

    offered = harness.candidates("alpha")
    allowed, excluded = (item["option_id"] for item in offered["candidates"])
    filters = {"role": "test", "config_groups": ["g"], "task_id": "work", "constraints": {"effort": "high"}}
    assigned = harness.query("resources.candidates", "alpha", **filters)
    assert [item["option_id"] for item in assigned["candidates"]] == [allowed]
    assert offered["policy_revision"] != assigned["policy_revision"]
    planned = {"task_id": "work", "expected_revision": 1, "config_groups": ["g"],
               "selection_reason": "Use the approved Test resource.", "constraints": filters["constraints"]}
    with pytest.raises(DeliveryError) as outside:
        harness.write("subagent.plan_chain", "alpha", ordered_option_ids=[excluded], **planned)
    assert outside.value.code == "RESOURCE_UNAVAILABLE"
    with pytest.raises(DeliveryError) as stale:
        harness.write("subagent.plan_chain", "alpha", ordered_option_ids=[allowed],
                      source_candidate_set_id=offered["candidate_set_id"], **planned)
    assert stale.value.code == "EVIDENCE_STALE"

    chain = harness.write("subagent.plan_chain", "alpha", ordered_option_ids=[allowed],
                          source_candidate_set_id=assigned["candidate_set_id"], **planned)["result"]
    attempt = harness.reserve("alpha", chain["chain_id"])
    started = harness.begin("alpha", attempt)
    assert started["start_policy_revision"] == chain["policy_revision"] == assigned["policy_revision"]
    assert chain["constraints"] == {"model": ["first"], "effort": ["high"], "harness": ["native"]}
