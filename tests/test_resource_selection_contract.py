"""Verify project and task resource selection through the public daemon."""

import json

from test_controller_contract import task
from test_execution_contract import start_arguments
from test_transport_contract import local_delivery


def test_resource_scope_controls_candidates_and_revised_task_admission(local_delivery):
    daemon = local_delivery
    config = {"g": {"maxConcurrent": 2, "pool": {"test": [
        {"model": name, "effort": effort, "harness": "fixture"}
        for name, effort in (("zulu", "high"), ("low", "low"), ("alpha", "high"), ("unapproved", "high"))
    ]}}, "spare": {"maxConcurrent": 1, "pool": {"test": [{"model": "spare", "effort": "high", "harness": "fixture"}]}}}
    daemon.resources.write_text(json.dumps(config))
    scope = {"scope_id": "scope"}

    def write(command, label, **payload):
        return daemon.cli(command, **scope, request_id=label, **payload)["result"]

    def reject(command, code, **payload):
        result = daemon.cli_process(command, {**scope, **payload})
        assert result.returncode != 0
        assert json.loads(result.stderr)["error"]["code"] == code

    write("project.register", "register", expected_absent=True, name="Constrained project", repository_id="123",
          target_branch="main", workspace=str(daemon.workspace),
          policy={"resources": {"config_groups": ["g"], "constraints": {"model": ["alpha", "low", "zulu"]}}})
    baseline = write("baseline.confirm", "baseline", expected_revision=0, baseline={"requirements": ["Scoped Test choices"]},
                     raw_message="Approve the scoped Test choices.", actor_id="fixture-user")
    allowed = {"config_group": "g", "allowed_roles": ["test"], "constraints": {"effort": "high"}}
    write("plan.commit", "plan", expected_revision=0, baseline_ref=baseline["baseline_ref"],
          tasks=[{**task(task_id), "resource_policy": allowed} for task_id in ("edit", "unchanged")])
    write("run.start", "run", expected_revision=0)
    daemon.cli("resources.observe", scope_id="authority", request_id="host-visible",
               observation={"signal": "HOST_EXPOSED", "source": "local fixture", "harness": "fixture"})
    selection = {"role": "test", "config_groups": ["g"], "constraints": {"model": ["alpha", "unapproved", "zulu"]}}

    def candidates(task_id):
        return daemon.cli("resources.candidates", **scope, task_id=task_id, **selection)

    project_pool = daemon.cli("resources.candidates", **scope, role="test", config_groups=["g"])
    assert [option["entry"]["model"] for option in project_pool["candidates"]] == ["zulu", "low", "alpha"]
    initial = candidates("edit")
    assert [option["entry"]["model"] for option in initial["candidates"]] == ["zulu", "alpha"]
    assert initial["policy_revision"] != project_pool["policy_revision"]
    diagnostic = daemon.cli("resources.diagnose", **scope, task_id="edit", **selection)
    assert diagnostic["candidate_set_id"] == initial["candidate_set_id"]
    assert {item["entry"]["model"]: item["exclusion_reason"] for item in diagnostic["excluded_candidates"]} == {
        "low": "TASK_CONSTRAINT", "unapproved": "TASK_CONSTRAINT"}
    empty = daemon.cli("resources.candidates", **scope, task_id="edit", **{**selection, "constraints": {"model": []}})
    assert empty["candidates"] == [] and empty["wait_reason"] == "NO_EXPECTED_AVAILABLE"
    reject("resources.candidates", "RESOURCE_SCOPE_INVALID", **{**selection, "config_groups": ["spare"]})
    reject("resources.candidates", "RESOURCE_SCOPE_INVALID", task_id="edit", **{**selection, "role": "develop"})

    def plan(task_id, revision, candidate_set, options):
        return {"task_id": task_id, "expected_revision": revision, "config_groups": ["g"],
                "constraints": selection["constraints"], "source_candidate_set_id": candidate_set["candidate_set_id"],
                "ordered_option_ids": options, "selection_reason": "Use the explicitly approved order."}

    zulu, alpha = (item["option_id"] for item in initial["candidates"])
    outside = next(item["option_id"] for item in project_pool["candidates"] if item["entry"]["model"] == "low")
    reject("subagent.plan_chain", "RESOURCE_UNAVAILABLE", request_id="outside", **plan("edit", 1, initial, [outside]))
    old = write("subagent.plan_chain", "old-edit", **plan("edit", 1, initial, [alpha, zulu]))
    assert [option["option_id"] for option in old["options"]] == [alpha, zulu]
    unchanged = write("subagent.plan_chain", "before-format-switch", **plan("unchanged", 1, candidates("unchanged"), [zulu, alpha]))

    daemon.resources.write_text(json.dumps({"schemaVersion": 1, "groups": config}))
    converted = candidates("edit")
    assert (initial["source_schema"], converted["source_schema"]) == ("legacy-v0", 1)
    assert converted["configuration_revision"] != initial["configuration_revision"]
    assert converted["semantic_digest"] == initial["semantic_digest"]
    assert converted["policy_revision"] == initial["policy_revision"]
    assert [item["option_id"] for item in converted["candidates"]] == [zulu, alpha]
    reject("subagent.plan_chain", "EVIDENCE_STALE", request_id="old-config-evidence", **plan("edit", 1, initial, [zulu]))

    proposal = write("change.propose", "propose-selection", change_id="narrow-selection", expected_plan_revision=1,
                     expected_baseline_revision=1, raw_message="Use only Zulu for this task.", actor_id="fixture-user",
                     edits=[{"task_id": "edit", "expected_task_revision": 1, "patch": {"resource_policy": {
                         **allowed, "constraints": {"effort": "high", "model": "zulu"}}}}])
    approval = write("decision.submit", "approve-selection", decision_id="selection-approval", kind="change_plan",
                     expected_revision=1, change_id=proposal["change_id"], proposal_digest=proposal["proposal_digest"],
                     task_ids=["edit"], raw_message="Approve the narrowed resource policy for this task.", actor_id="fixture-user")
    adopted = write("change.apply", "apply-selection", change_id=proposal["change_id"], expected_revision=proposal["revision"],
                    decision_ref=approval["decision_id"])
    assert adopted["state"] == "APPLIED"
    narrowed = candidates("edit")
    assert [item["option_id"] for item in narrowed["candidates"]] == [zulu]
    assert narrowed["configuration_revision"] == converted["configuration_revision"]
    assert narrowed["policy_revision"] != converted["policy_revision"]
    assert candidates("unchanged")["policy_revision"] == converted["policy_revision"]
    reject("subagent.plan_chain", "EVIDENCE_STALE", request_id="old-task-evidence", **plan("edit", 2, converted, [zulu]))

    def reserve(task_id, chain, model, revision):
        return {"task_id": task_id, "chain_id": chain["chain_id"], "expected_revision": revision,
                "requested_model": model, "requested_effort": "high",
                "invocation": {"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}}

    reject("subagent.reserve", "STATE_CONFLICT", request_id="pre-approval-chain", **reserve("edit", old, "alpha", 2))
    current = write("subagent.plan_chain", "new-edit-chain", **plan("edit", 2, narrowed, [zulu]))
    starts = {}
    for task_id, chain, revision, policy in (("edit", current, 2, narrowed), ("unchanged", unchanged, 1, converted)):
        attempt = write("subagent.reserve", f"reserve-{task_id}", **reserve(task_id, chain, "zulu", revision))
        began = write("subagent.begin", f"begin-{task_id}", **start_arguments(attempt))
        assert began["state"] == "STARTING"
        assert began["start_configuration_revision"] == policy["configuration_revision"]
        assert began["start_policy_revision"] == policy["policy_revision"]
        starts[task_id] = began

    began = starts["unchanged"]
    failed = write("subagent.report_start_failure", "confirmed-start-failure", attempt_id=began["attempt_id"],
                   expected_revision=began["revision"], failure_class="RESOURCE_AUTH", confirmed_not_created=True,
                   evidence_ref="fixture-host:launch-rejected")
    assert failed["state"] == "FAILED" and failed["terminal_confirmed"]
    fallback = {"attempt_id": failed["attempt_id"], "expected_revision": failed["revision"]}
    pool = config["g"]["pool"]["test"]
    config["g"]["pool"]["test"] = [entry for entry in pool if entry["model"] != "alpha"]
    daemon.resources.write_text(json.dumps({"schemaVersion": 1, "groups": config}))
    reject("subagent.next_fallback", "RESOURCE_UNAVAILABLE", request_id="removed-fallback", **fallback)
    assert daemon.cli("task.get", **scope, task_id="unchanged")["state"] == "BLOCKED"
    config["g"]["pool"]["test"] = pool
    daemon.resources.write_text(json.dumps({"schemaVersion": 1, "groups": config}))
    chain = write("subagent.next_fallback", "restore-approved-fallback", **fallback)
    assert chain["chain_id"] == unchanged["chain_id"] and chain["options"][chain["cursor"]]["option_id"] == alpha
