"""Controller behavior for a scoped change and Test-first feedback."""

import json
from pathlib import Path

import pytest

from controller.errors import DeliveryError
from controller.git_inputs import snapshot_git_specs
from controller.workspaces import prepare_workspace, registered_checkout_digest, validate_workspace
from test_controller_contract import ControllerFixture, task
from test_workspaces_dev import git


PROJECT = "alpha"


@pytest.fixture
def app(tmp_path):
    harness = ControllerFixture(tmp_path)
    harness.register(PROJECT)
    baseline = harness.confirm_baseline(PROJECT)
    harness.write("plan.commit", PROJECT, expected_revision=0, baseline_ref=baseline, tasks=[
        task("edit"), task("downstream", dependencies=["edit"]), task("unaffected"),
    ])
    harness.write("run.start", PROJECT, expected_revision=0)
    harness.write_resources(limit=3)
    harness.observe_native()
    try:
        yield harness
    finally:
        harness.controller.close()


def put_object(app, content):
    return app.write("object.put", PROJECT, content=content)["result"]["object_ref"]


def start(app, identifier):
    chain = app.plan_chain(PROJECT, app.candidates(PROJECT), task_id=identifier)
    attempt = app.reserve(PROJECT, chain, task_id=identifier)
    return app.attempt_command("bind", PROJECT, app.begin(PROJECT, attempt),
                               handle=f"native:{identifier}")


def submit(app, attempt, outputs, *, expected_revision=1):
    return app.write("task.submit_result", PROJECT, expected_revision=expected_revision,
        attempt_id=attempt["attempt_id"], execution_ended=True, exit_code=0,
        manifest={"schema_version": 1, "project_id": PROJECT, "task_id": attempt["task_id"],
                  "attempt_id": attempt["attempt_id"], "task_revision": attempt["task_revision"],
                  "task_brief_digest": attempt["task_brief_digest"], "authority_epoch": attempt["epoch"],
                  "outcome": "OUTPUT_READY", "outputs": [{"kind": "object", "ref": ref} for ref in outputs]}
    )["result"]


def propose(app, identifier, **fields):
    project = app.controller.project(PROJECT)
    return app.write("change.propose", PROJECT, change_id=identifier,
        expected_plan_revision=project["plan_revision"], expected_baseline_revision=project["baseline_revision"],
        raw_message="Please make the scoped change.", actor_id="fixture-user", **fields)["result"]


def approve(app, proposal, **extra):
    payload = {"decision_id": "approval-" + proposal["change_id"], "kind": "change_plan",
               "expected_revision": app.controller.project(PROJECT)["baseline_revision"],
               "change_id": proposal["change_id"], "proposal_digest": proposal["proposal_digest"],
               "task_ids": sorted(proposal["affected_task_revisions"].keys() | proposal["new_tasks"].keys()),
               "actor_id": "fixture-user", "raw_message": "I approve these exact tasks and the stated scope.",
               **extra}
    return app.write("decision.submit", PROJECT, **payload)["result"]


def apply(app, proposal, decision, **options):
    return app.write("change.apply", PROJECT, change_id=proposal["change_id"],
        expected_revision=proposal["revision"], decision_ref=decision["decision_id"], **options)["result"]


def edit(**patch):
    return {"task_id": "edit", "expected_task_revision": 1, "patch": patch}


def snapshot_job(app):
    project = app.controller.project(PROJECT)
    checkout = Path(project["workspace"])
    git(checkout, "init", "-b", "main")
    git(checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "commit", "--allow-empty", "-m", "Create the active specification branch")
    commit = git(checkout, "rev-parse", "HEAD")
    snapshot = snapshot_git_specs(str(checkout), project["spec_profile"], {}, commit, [], {})
    app.controller.store.put(PROJECT, "job", "resolved-spec",
        {"job_id": "resolved-spec", "command": "specs.snapshot", "status": "SUCCEEDED", "result": snapshot,
         "spec_workspace_binding": registered_checkout_digest(project)}, None)
    return snapshot


def test_scoped_change_waits_for_exit_and_unaffected_running_result_is_still_accepted(app):
    impacted = start(app, "edit")
    unaffected = start(app, "unaffected")
    old_baseline = app.controller.project(PROJECT)["baseline_ref"]
    app.ready_project("beta")
    snapshot = snapshot_job(app)
    proposal = propose(app, "scope-change", edits=[edit(goal="Revise scoped behavior")],
                       baseline={"requirements": ["REQ-2"]}, snapshot_job_ids=["resolved-spec"])
    assert proposal["affected_task_revisions"] == {"edit": 1, "downstream": 1}
    with pytest.raises(DeliveryError) as partial:
        approve(app, proposal, task_ids=["edit"])
    assert partial.value.code == "EVIDENCE_STALE"
    decision = approve(app, proposal)

    waiting = apply(app, proposal, decision, request_id="cancel-and-wait")
    assert waiting["state"] == "WAITING_ATTEMPTS"
    assert waiting["waiting_attempt_ids"] == [impacted["attempt_id"]]
    assert app.candidates(PROJECT)["capacity_by_group"]["g"]["confirmed_active"] == 2
    assert app.controller.attempt(PROJECT, unaffected["attempt_id"])["state"] == "RUNNING"
    beta_chain = app.plan_chain("beta", app.candidates("beta"))
    assert app.reserve("beta", beta_chain)["state"] == "RESERVED"
    app.restart()
    assert apply(app, proposal, decision, request_id="cancel-and-wait") == waiting
    pending_exit = app.controller.attempt(PROJECT, impacted["attempt_id"])
    assert pending_exit["state"] == "CANCEL_REQUESTED"
    app.attempt_command("confirm_exit", PROJECT, pending_exit, exit_code=1, evidence_ref="fixture:stopped")
    applied = apply(app, waiting, decision, request_id="apply-after-exit")
    assert applied["resulting_task_revisions"] == {"downstream": 2, "edit": 2}
    assert app.controller.project(PROJECT)["baseline_ref"] != old_baseline
    assert app.controller.task(PROJECT, "edit")["effective_specs_digest"] == snapshot["digest"]
    assert app.controller.task(PROJECT, "downstream")["state"] == "PLANNED"
    current = app.controller.task(PROJECT, "unaffected")
    assert (current["task_revision"], current["baseline_ref"]) == (1, old_baseline)

    output = put_object(app, "Unaffected result from the old pinned baseline")
    assert submit(app, unaffected, [output])["state"] == "OUTPUT_READY"
    with pytest.raises(DeliveryError):
        submit(app, impacted, [output])
    choice = app.candidates(PROJECT)["candidates"][0]
    chain = app.write("subagent.plan_chain", PROJECT, task_id="edit", expected_revision=2,
        config_groups=["g"], ordered_option_ids=[choice["option_id"]], selection_reason="Fresh per-input chain",
        max_total_attempts=1)["result"]
    fresh = app.write("subagent.reserve", PROJECT, task_id="edit", expected_revision=2, chain_id=chain["chain_id"],
        requested_model=choice["entry"]["model"], requested_effort=choice["entry"]["effort"],
        invocation={"mode": "native", "tool": "spawn", "arguments": {}})["result"]
    assert fresh["task_revision"] == 2


def test_rejects_arbitrary_specs_and_invalid_dag_before_changing_live_state(app):
    with pytest.raises(DeliveryError) as unapproved:
        propose(app, "unapproved", edits=[edit(effective_specs_digest="sha256:" + "f" * 64)])
    assert unapproved.value.code == "EVIDENCE_STALE"
    with pytest.raises(DeliveryError) as missing_snapshot:
        propose(app, "new-spec", edits=[edit(goal="New required behavior")], baseline={"requirements": ["REQ-9"]})
    assert missing_snapshot.value.code == "DEPENDENCY_UNSATISFIED"
    with pytest.raises(DeliveryError) as cycle:
        propose(app, "cycle", edits=[edit(dependencies=["downstream"])])
    assert cycle.value.code == "DEPENDENCY_CYCLE"
    assert app.controller.store.find(PROJECT, "change") == []
    assert app.controller.project(PROJECT)["plan_revision"] == 1


def feedback(app, key, category):
    return app.write("feedback.record", PROJECT, expected_plan_revision=app.controller.project(PROJECT)["plan_revision"],
        feedback_id=key, category=category, candidate_id="candidate-1", candidate_digest="candidate-manifest",
        requirement_ids=["REQ-1"], related_task_ids=["edit"], actor_id="fixture-user",
        raw_message="Observed different behavior in the candidate.", observable_behavior="Preview is empty",
        environment="Fixture platform")["result"]


def test_feedback_requires_test_output_before_creating_repair_and_questions_leave_plan_alone(app):
    app.controller.store.put(PROJECT, "candidate", "candidate-1",
        {"project_id": PROJECT, "candidate_id": "candidate-1", "candidate_digest": "candidate-manifest"}, None)
    assert feedback(app, "question", "question")["state"] == "RECORDED"
    assert feedback(app, "new", "new_requirement")["state"] == "NEEDS_SPEC_APPROVAL"
    assert app.controller.project(PROJECT)["plan_revision"] == 1

    snapshot_job(app)
    feature = task("feature") | {"role": "develop", "kind": "change"}
    unapproved = propose(app, "feature-change", feedback_id="new", new_tasks=[feature],
                         baseline={"requirements": ["REQ-1", "REQ-NEW"]}, snapshot_job_ids=["resolved-spec"])
    with pytest.raises(DeliveryError) as missing_delta:
        apply(app, unapproved, approve(app, unapproved))
    assert missing_delta.value.code == "DEPENDENCY_UNSATISFIED"
    assert app.controller.project(PROJECT)["plan_revision"] == 1

    report = feedback(app, "defect", "defect")
    test_id = report["test_task_id"]
    case_ref = put_object(app, "Open the preview and verify that metadata is visible.")
    old_failure = put_object(app, "Pinned candidate showed an empty preview")
    regression = put_object(app, json.dumps({
        "feedback_id": "defect", "candidate_digest": "candidate-manifest", "requirement_ids": ["REQ-1"],
        "case_ref": case_ref, "old_outcome": "FAIL", "old_evidence_ref": old_failure,
    }))
    repair = task("repair") | {"role": "develop", "kind": "change"}
    proposal = propose(app, "fix", feedback_id="defect", regression_ref=regression, new_tasks=[repair])
    decision = approve(app, proposal)
    with pytest.raises(DeliveryError) as awaiting_test:
        apply(app, proposal, decision)
    assert awaiting_test.value.code == "DEPENDENCY_UNSATISFIED"
    assert not any(item["task_id"] == "repair" for item in app.controller.store.find(PROJECT, "task"))
    test_attempt = start(app, test_id)
    produced = submit(app, test_attempt, [case_ref, old_failure, regression])
    app.write("task.complete", PROJECT, task_id=test_id, expected_revision=produced["revision"],
              review_ref=put_object(app, "Leader reviewed the independent reproduction contract."))
    assert apply(app, proposal, decision)["state"] == "APPLIED"
    current = app.controller.task(PROJECT, "repair")
    assert current["dependencies"] == [test_id]
    assert current["regression_ref"] == regression
    assert current.get("oracle_ref") is None
    assert app.query("feedback.get", PROJECT, feedback_id="defect")["state"] == "REPAIR_PLANNED"


def test_task_revision_gets_new_worktree_and_preserves_previous_checkout(app):
    project = app.controller.project(PROJECT)
    checkout = project["workspace"]
    git(checkout, "init", "-b", "main")
    git(checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "base")
    base = git(checkout, "rev-parse", "HEAD")
    store = app.controller.store
    old = prepare_workspace(store, PROJECT, "edit", expected_revision=1, branch="fixture/old", base_commit=base)
    proposal = propose(app, "new-input", edits=[{**edit(goal="Changed worktree input"), "expected_task_revision": 2}])
    assert apply(app, proposal, approve(app, proposal))["state"] == "APPLIED"
    new = prepare_workspace(store, PROJECT, "edit", expected_revision=3, branch="fixture/new", base_commit=base)

    assert old["workspace"] != new["workspace"]
    assert validate_workspace(project, old)["branch"] == "refs/heads/fixture/old"
    assert validate_workspace(project, new)["branch"] == "refs/heads/fixture/new"
    assert json.loads(store.object_get(PROJECT, new["previous_task_ref"]))["workspace"] == old["workspace"]


def test_retirement_keeps_done_evidence_and_requires_explicit_dependency_rewire(app):
    attempt = start(app, "edit")
    produced = submit(app, attempt, [put_object(app, "Historical task output")])
    done = app.write("task.complete", PROJECT, task_id="edit", expected_revision=produced["revision"],
        review_ref=put_object(app, "Verified historical task output."))["result"]
    retirement = {"task_id": "edit", "expected_task_revision": 1, "retire": True}
    with pytest.raises(DeliveryError) as missing_dep:
        propose(app, "unsafe-retire", edits=[retirement])
    assert missing_dep.value.code == "DEPENDENCY_UNSATISFIED"

    proposal = propose(app, "retire", edits=[retirement, {
        "task_id": "downstream", "expected_task_revision": 1, "patch": {"dependencies": []},
    }])
    assert apply(app, proposal, approve(app, proposal))["state"] == "APPLIED"
    retired = app.controller.task(PROJECT, "edit")
    assert retired["state"] == "SUPERSEDED"
    assert retired.get("verified_output_ref") is None
    immutable = json.loads(app.controller.store.object_get(PROJECT, retired["previous_task_ref"]))
    assert immutable["verified_output_ref"] == done["verified_output_ref"]
    assert app.controller.task(PROJECT, "downstream")["state"] == "READY"


def test_relinquished_source_allows_reads_but_rejects_attach_and_object_write(app):
    ref = put_object(app, "Source history remains readable.")
    core = app.controller
    project = core.project(PROJECT)
    fenced = core.save(PROJECT, "project", PROJECT, {**project, "epoch": project["epoch"] + 1,
        "authority_status": "RELINQUISHED", "control_status": "RECOVERY_READ_ONLY"})
    with pytest.raises(DeliveryError) as attach:
        app.write("project.attach", PROJECT, expected_revision=fenced["revision"], workspace=project["workspace"])
    assert attach.value.code == "AUTHORITY_LOST"
    with pytest.raises(DeliveryError) as write:
        put_object(app, "Cannot add a source note after handoff.")
    assert write.value.code == "AUTHORITY_LOST"
    assert app.query("object.get", PROJECT, object_ref=ref)["content"] == "Source history remains readable."
