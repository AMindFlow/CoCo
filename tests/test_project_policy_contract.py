"""AC-008 project policy adoption through deliveryctl and the real daemon."""

import asyncio
from contextlib import closing
import json
import time

from cli.client import request
from controller import github_runtime
from controller.storage import Store, canonical
from test_branch_push_transport_contract import branch_fixture, push, trace
from test_controller_contract import task
from test_database_contract import assert_migration, migration_receipts
from test_execution_contract import checkout, git, start_arguments, start_daemon_with_fault
from test_handoff_contract import handoff_job
from test_serial_integration_contract import wait
from test_spec_activation_contract import record_spec, snapshot
from test_transport_contract import local_delivery
from test_verification_contract import listen
import test_release_flow_dev as release_fixtures


APPROVAL_MESSAGE = "Approve the narrower resource policy for this project's future work."
INITIAL_POLICY = {"resources": {"constraints": {"model": ["first", "second"]}}}
NARROWED_POLICY = {"resources": {"constraints": {"model": ["second"]}}}


def invoke(daemon, scope, command, label, **payload):
    return daemon.cli(command, scope_id=scope, request_id=f"{scope}-{label}", **payload)


def reject(daemon, scope, command, label, code, **payload):
    response = daemon.cli_process(command, {"scope_id": scope, "request_id": f"{scope}-{label}", **payload})
    assert response.returncode != 0, response.stdout
    assert json.loads(response.stderr)["error"]["code"] == code, response.stderr


def status(daemon, scope):
    return daemon.cli("project.status", scope_id=scope)


def register(daemon, scope, tasks):
    workspace = daemon.workspace / scope
    workspace.mkdir()
    invoke(daemon, scope, "project.register", "register", expected_absent=True,
           name=scope, repository_id="42" if scope == "alpha" else "43", target_branch="main",
           workspace=str(workspace), policy=INITIAL_POLICY)
    baseline = invoke(daemon, scope, "baseline.confirm", "baseline", expected_revision=0,
                      baseline={"requirements": ["Preserve approved analysis outputs."]},
                      raw_message="Approve the fixture baseline.", actor_id="fixture-user")["result"]
    invoke(daemon, scope, "plan.commit", "plan", expected_revision=0, baseline_ref=baseline["baseline_ref"], tasks=tasks)
    invoke(daemon, scope, "run.start", "start", expected_revision=0)


def configure_resources(daemon):
    pool = [
        {"model": model, "effort": "high", "harness": "fixture"} for model in ("first", "second")
    ]
    daemon.resources.write_text(json.dumps({"g": {"maxConcurrent": 2, "pool": {"test": pool, "develop": pool}}}),
                                encoding="utf-8")
    invoke(daemon, "authority", "resources.observe", "host", observation={
        "signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture",
    })


def task_record(daemon, scope, task_id):
    return daemon.cli("task.get", scope_id=scope, task_id=task_id)


def candidates(daemon, scope, task_id):
    role = task_record(daemon, scope, task_id)["role"]
    options = daemon.cli("resources.candidates", scope_id=scope, task_id=task_id, role=role, config_groups=["g"])
    return {option["entry"]["model"]: option["option_id"] for option in options["candidates"]}


def chain(daemon, scope, task_id, model, label):
    revision = task_record(daemon, scope, task_id)["task_revision"]
    return invoke(daemon, scope, "subagent.plan_chain", label, task_id=task_id, expected_revision=revision,
                  config_groups=["g"], ordered_option_ids=[candidates(daemon, scope, task_id)[model]],
                  selection_reason="Use the explicitly selected fixture resource.")["result"]["chain_id"]


def reservation(daemon, scope, task_id, chain_id, model):
    return {"task_id": task_id, "expected_revision": task_record(daemon, scope, task_id)["task_revision"],
            "chain_id": chain_id, "requested_model": model, "requested_effort": "high",
            "invocation": {"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}}


def begin_analysis(daemon, scope, task_id, model="second"):
    chain_id = chain(daemon, scope, task_id, model, f"chain-{task_id}")
    attempt = invoke(daemon, scope, "subagent.reserve", f"reserve-{task_id}",
                     **reservation(daemon, scope, task_id, chain_id, model))["result"]
    began = invoke(daemon, scope, "subagent.begin", f"begin-{task_id}", **start_arguments(attempt))["result"]
    return invoke(daemon, scope, "subagent.bind", f"bind-{task_id}", attempt_id=began["attempt_id"],
                  expected_revision=began["revision"], handle=f"fixture:{scope}:{task_id}")["result"]


def finish_analysis(daemon, scope, attempt):
    task_id, attempt_id = attempt["task_id"], attempt["attempt_id"]
    context = daemon.cli("task.context", scope_id=scope, task_id=task_id, attempt_id=attempt_id)
    manifest = {key: context[key] for key in ("schema_version", "project_id", "task_id", "task_revision",
                                             "task_brief_digest", "attempt_id", "authority_epoch")}
    output = invoke(daemon, scope, "object.put", f"output-{task_id}", content="Verified analysis output.")["result"]
    invoke(daemon, scope, "task.submit_result", f"report-{task_id}", expected_revision=manifest["task_revision"],
           attempt_id=attempt_id, manifest={**manifest, "outcome": "OUTPUT_READY",
                                            "outputs": [{"kind": "object", "ref": output["object_ref"]}]})
    running = daemon.cli("subagent.status", scope_id=scope, attempt_id=attempt_id)
    invoke(daemon, scope, "subagent.confirm_exit", f"exit-{task_id}", attempt_id=attempt_id,
           expected_revision=running["revision"], exit_code=0, evidence_ref="fixture:host-observed-exit")
    review = invoke(daemon, scope, "object.put", f"review-{task_id}", content="Review pinned analysis.")["result"]
    result = invoke(daemon, scope, "task.complete", f"complete-{task_id}",
                    expected_revision=task_record(daemon, scope, task_id)["revision"],
                    task_id=task_id, review_ref=review["object_ref"])["result"]
    assert result["state"] == "DONE"
    return task_record(daemon, scope, task_id)


def policy_decision(revision, decision_id, *, task_ids=None, changes=None):
    return {"decision_id": decision_id, "kind": "project_policy", "expected_revision": revision,
            "raw_message": APPROVAL_MESSAGE, "actor_id": "fixture-user",
            "changes": {"policy": NARROWED_POLICY} if changes is None else changes,
            "task_ids": ["next"] if task_ids is None else task_ids}


def pause(daemon, scope, label="pause"):
    invoke(daemon, scope, "run.pause", label, expected_revision=status(daemon, scope)["project"]["control_revision"])
    return status(daemon, scope)["project"]


def assert_database_schema(daemon, expected):
    actual = daemon.cli("database.inspect_schema", scope_id="authority")["schema_version"]
    health = daemon.cli("daemon.health", scope_id="authority")["database_schema"]
    diagnosis = handoff_job(daemon, "doctor", scope_id="authority", request_id=f"doctor-schema-{expected}")
    assert diagnosis["status"] == "SUCCEEDED", diagnosis
    assert (actual, health, diagnosis["result"]["runtime"]["database_schema"]) == (expected, expected, expected)


def test_policy_adoption_is_versioned_and_only_changes_future_eligible_work(local_delivery):
    daemon = local_delivery
    configure_resources(daemon)
    register(daemon, "alpha", [task("done"), task("next")])
    register(daemon, "beta", [task("other"), task("still-ready")])
    done = finish_analysis(daemon, "alpha", begin_analysis(daemon, "alpha", "done"))
    revoked = candidates(daemon, "alpha", "next")["first"]
    prior_chain = chain(daemon, "alpha", "next", "first", "prior-chain")
    paused = pause(daemon, "alpha")
    revision = paused["revision"]
    before = status(daemon, "alpha")

    reject(daemon, "alpha", "decision.submit", "foreign-field", "INPUT_INVALID",
           **policy_decision(revision, "foreign-field", changes={"target_branch": "phase/other"}))
    reject(daemon, "alpha", "decision.submit", "incomplete-impact", "EVIDENCE_STALE",
           **policy_decision(revision, "incomplete-impact", task_ids=[]))
    invoke(daemon, "beta", "decision.submit", "approve-only-beta",
           **policy_decision(status(daemon, "beta")["project"]["revision"], "only-beta",
                             task_ids=["other", "still-ready"]))
    reject(daemon, "alpha", "project.policy.apply", "other-project-decision", "EVIDENCE_STALE",
           expected_revision=revision, decision_ref="only-beta")
    assert status(daemon, "alpha") == before

    # The daemon must keep the approval and old revision even when it stops before adoption.
    invoke(daemon, "alpha", "decision.submit", "approve-policy", **policy_decision(revision, "resource-policy"))
    daemon.close()
    daemon.start()
    assert status(daemon, "alpha") == before
    previous = daemon.cli("project.policy.get", scope_id="alpha", policy_revision=paused["policy_revision"])
    assert previous["policy"] == INITIAL_POLICY
    reject(daemon, "alpha", "project.policy.apply", "stale-apply", "STATE_CONFLICT",
           expected_revision=revision - 1, decision_ref="resource-policy")
    assert status(daemon, "alpha") == before
    assert_database_schema(daemon, 1)

    other = finish_analysis(daemon, "beta", begin_analysis(daemon, "beta", "other"))
    previous_projects = {scope: status(daemon, scope)["project"] for scope in ("alpha", "beta")}
    resource_file = daemon.resources.read_bytes()
    adopted = invoke(daemon, "alpha", "project.policy.apply", "adopt-policy",
                     expected_revision=revision, decision_ref="resource-policy")
    assert adopted["result"]["affected_task_ids"] == ["next"]
    assert adopted["result"]["rebuilt_task_ids"] == []
    current = status(daemon, "alpha")["project"]
    assert current["policy_revision"] != paused["policy_revision"]
    assert current["configuration_revision"] == paused["configuration_revision"]
    assert current["spec_profile"]["profile_revision"] == paused["spec_profile"]["profile_revision"]
    assert current["control_status"] == "PAUSED"
    assert task_record(daemon, "alpha", "done") == done
    assert task_record(daemon, "beta", "other") == other
    assert revoked not in candidates(daemon, "alpha", "next").values()
    assert candidates(daemon, "beta", "still-ready")["first"] == revoked
    historical = daemon.cli("project.policy.get", scope_id="alpha", policy_revision=current["policy_revision"])
    assert historical["policy"] == NARROWED_POLICY
    assert historical["decision_ref"] == "resource-policy"
    raw = daemon.cli("object.get", scope_id="alpha", object_ref=historical["source_ref"])
    assert raw["content"] == APPROVAL_MESSAGE
    assert_database_schema(daemon, 2)
    receipt = assert_migration(daemon, "project.policy.apply", "alpha", "alpha-adopt-policy", previous_projects)
    original_backups = list((daemon.home / "backups").glob("*.sqlite"))
    assert len(original_backups) == 1 and daemon.resources.read_bytes() == resource_file

    # A former CAS version is valid only as an exact replay of the already adopted request.
    after = status(daemon, "alpha")
    events = daemon.cli("events.read", scope_id="alpha", cursor=0)
    daemon.close()
    daemon.start()
    assert invoke(daemon, "alpha", "project.policy.apply", "adopt-policy",
                  expected_revision=revision, decision_ref="resource-policy") == adopted
    assert migration_receipts(daemon) == [receipt]
    assert list((daemon.home / "backups").glob("*.sqlite")) == original_backups
    reject(daemon, "alpha", "project.policy.apply", "adopt-policy", "STATE_CONFLICT",
           expected_revision=revision, decision_ref="only-beta")
    assert status(daemon, "alpha") == after
    assert daemon.cli("events.read", scope_id="alpha", cursor=0) == events
    assert daemon.cli("project.policy.get", scope_id="alpha", policy_revision=paused["policy_revision"]) == previous
    assert daemon.cli("project.policy.get", scope_id="alpha", policy_revision=current["policy_revision"]) == historical
    backup = handoff_job(daemon, "database.backup", scope_id="authority", request_id="backup-policy-history")
    assert backup["status"] == "SUCCEEDED", backup
    assert backup["result"]["schema_version"] == 2
    invoke(daemon, "alpha", "run.resume", "resume", expected_revision=current["control_revision"])
    rejected = daemon.cli_process("subagent.reserve", {
        "scope_id": "alpha", "request_id": "old-selection",
        **reservation(daemon, "alpha", "next", prior_chain, "first"),
    })
    assert rejected.returncode != 0
    assert json.loads(rejected.stderr)["error"]["code"] in {"RESOURCE_UNAVAILABLE", "EVIDENCE_STALE", "STATE_CONFLICT"}

    restore_from = pause(daemon, "alpha", "pause-for-restore")
    reject(daemon, "alpha", "project.policy.apply", "reuse-adopted-approval", "EVIDENCE_STALE",
           expected_revision=restore_from["revision"], decision_ref="resource-policy")
    invoke(daemon, "alpha", "decision.submit", "approve-restore", **policy_decision(
        restore_from["revision"], "restore-resource-policy", changes={"policy": INITIAL_POLICY},
    ))
    previous_backups = set((daemon.home / "backups").glob("*.sqlite"))
    invoke(daemon, "alpha", "project.policy.apply", "restore-original-content", expected_revision=restore_from["revision"],
           decision_ref="restore-resource-policy")
    assert migration_receipts(daemon) == [receipt]
    assert set((daemon.home / "backups").glob("*.sqlite")) == previous_backups
    restored = status(daemon, "alpha")["project"]
    assert restored["policy_revision"] not in {paused["policy_revision"], current["policy_revision"]}
    new_history = daemon.cli("project.policy.get", scope_id="alpha", policy_revision=restored["policy_revision"])
    assert new_history["policy"] == INITIAL_POLICY and new_history["decision_ref"] == "restore-resource-policy"
    assert daemon.cli("project.policy.get", scope_id="alpha", policy_revision=paused["policy_revision"]) == previous
    assert daemon.cli("project.policy.get", scope_id="alpha", policy_revision=current["policy_revision"]) == historical
    assert candidates(daemon, "alpha", "next")["first"] == revoked
    invoke(daemon, "alpha", "run.resume", "resume-after-restore", expected_revision=restored["control_revision"])
    assert begin_analysis(daemon, "alpha", "next", model="first")["state"] == "RUNNING"


def test_policy_apply_waits_for_pause_and_host_confirmed_exit(local_delivery):
    daemon = local_delivery
    configure_resources(daemon)
    pinned = task("active") | {"resource_policy": {"constraints": {"model": "second"}}}
    register(daemon, "alpha", [pinned, task("next")])
    active = begin_analysis(daemon, "alpha", "active")

    running = status(daemon, "alpha")["project"]
    invoke(daemon, "alpha", "decision.submit", "approve-running", **policy_decision(running["revision"], "running"))
    reject(daemon, "alpha", "project.policy.apply", "not-paused", "STATE_CONFLICT",
           expected_revision=running["revision"], decision_ref="running")

    paused = pause(daemon, "alpha")
    revision = paused["revision"]
    invoke(daemon, "alpha", "decision.submit", "approve-paused", **policy_decision(revision, "paused"))
    stopping = invoke(daemon, "alpha", "subagent.cancel", "cancel-active", attempt_id=active["attempt_id"],
                      expected_revision=active["revision"])["result"]
    assert stopping["state"] == "CANCEL_REQUESTED" and not stopping.get("terminal_confirmed")
    before = status(daemon, "alpha")
    reject(daemon, "alpha", "project.policy.apply", "waiting-for-exit", "PROJECT_NOT_QUIESCENT",
           expected_revision=revision, decision_ref="paused")
    assert status(daemon, "alpha") == before
    invoke(daemon, "alpha", "subagent.confirm_exit", "confirmed-exit", attempt_id=active["attempt_id"],
           expected_revision=stopping["revision"], exit_code=1, evidence_ref="fixture:host-observed-exit")
    applied = invoke(daemon, "alpha", "project.policy.apply", "after-exit",
                     expected_revision=revision, decision_ref="paused")
    assert applied["result"]["affected_task_ids"] == ["next"]
    assert applied["result"]["rebuilt_task_ids"] == []


def test_policy_apply_waits_for_unknown_remote_write_after_worker_has_exited(branch_fixture):
    daemon, project, _, _, _, _, _, journal, lose_reply, _, _ = branch_fixture
    scope = "alpha"
    current = status(daemon, scope)["project"]
    proposal = invoke(daemon, scope, "change.propose", "add-future-task", change_id="add-next",
                      expected_plan_revision=current["plan_revision"], expected_baseline_revision=current["baseline_revision"],
                      new_tasks=[task("next")], raw_message="Add a future analysis task.", actor_id="fixture-user")["result"]
    invoke(daemon, scope, "decision.submit", "approve-future-task", kind="change_plan", decision_id="add-next-decision",
           expected_revision=current["baseline_revision"], change_id=proposal["change_id"],
           proposal_digest=proposal["proposal_digest"], task_ids=["next"],
           raw_message="Approve the addition.", actor_id="fixture-user")
    invoke(daemon, scope, "change.apply", "add-next", change_id=proposal["change_id"],
           expected_revision=proposal["revision"], decision_ref="add-next-decision")
    saved = task_record(daemon, scope, "work")
    assert saved["state"] == "OUTPUT_READY"
    lose_reply.touch()
    unknown = push(project, daemon, "lost-branch-reply")
    assert unknown["status"] == "UNKNOWN"
    assert unknown["error"]["code"] == "OPERATION_UNKNOWN"

    paused = pause(daemon, scope)
    revision = paused["revision"]
    assert all(attempt["terminal_confirmed"] for attempt in status(daemon, scope)["attempts"])
    invoke(daemon, scope, "decision.submit", "approve-policy-under-pending-write",
           **policy_decision(revision, "approve-after-push"))
    before = status(daemon, scope)
    reject(daemon, scope, "project.policy.apply", "wait-for-remote", "PROJECT_NOT_QUIESCENT",
           expected_revision=revision, decision_ref="approve-after-push")
    assert status(daemon, scope) == before
    assert daemon.cli("job.status", scope_id=scope, job_id=unknown["job_id"])["status"] == "UNKNOWN"

    reconciled = handoff_job(daemon, "branch.push.reconcile", scope_id=scope, task_id="work",
                             request_id="observe-lost-branch-reply", original_request_id="lost-branch-reply")
    assert reconciled["status"] == "SUCCEEDED", reconciled
    assert len(trace(journal, "push")) == 1
    adopted = invoke(daemon, scope, "project.policy.apply", "after-remote-observed",
                     expected_revision=revision, decision_ref="approve-after-push")
    assert adopted["result"]["affected_task_ids"] == ["next"]
    assert adopted["result"]["rebuilt_task_ids"] == []
    assert task_record(daemon, scope, "work") == saved


def test_policy_apply_waits_for_prepared_workspace_job_without_an_active_worker(local_delivery):
    daemon = local_delivery
    scope = "alpha"
    configure_resources(daemon)
    register(daemon, scope, [task("next", owned_paths=["artifact.txt"]) | {"kind": "change"}])
    repo = daemon.workspace / scope
    git(repo, "init", "--initial-branch=main")
    git(repo, "commit", "--allow-empty", "-m", "Create workspace base")
    base = git(repo, "rev-parse", "HEAD")
    entered = daemon.workspace / "workspace-prepared"
    release = daemon.workspace / "release-worktree-add"
    daemon.close()
    start_daemon_with_fault(daemon, """
from pathlib import Path
import sys
import time
from controller import workspaces
from controller.daemon import main

entered, release = (Path(value) for value in sys.argv[1:3])
git = workspaces._git

def blocked_git(path, *arguments, **options):
    if arguments[:2] == ("worktree", "add"):
        entered.touch()
        deadline = time.monotonic() + 15
        while not release.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("Fixture did not release the paused worktree preparation")
            time.sleep(0.025)
    return git(path, *arguments, **options)

workspaces._git = blocked_git
sys.argv[1:] = sys.argv[3:]
main()
""", str(entered), str(release))
    job = invoke(daemon, scope, "workspace.prepare", "prepare-work", task_id="next", expected_revision=1,
                 branch="feature/policy-workspace", base_commit=base)
    try:
        deadline = time.monotonic() + 5
        while not entered.exists():
            assert time.monotonic() < deadline, "workspace.prepare did not reach the real Git worktree call"
            time.sleep(0.025)
        assert daemon.cli("job.status", scope_id=scope, job_id=job["job_id"])["status"] == "RUNNING"
        assert status(daemon, scope)["attempts"] == []
        revision = pause(daemon, scope)["revision"]
        invoke(daemon, scope, "decision.submit", "approve-while-preparing", **policy_decision(revision, "wait-for-worktree"))
        before = status(daemon, scope)
        reject(daemon, scope, "project.policy.apply", "workspace-in-flight", "PROJECT_NOT_QUIESCENT",
               expected_revision=revision, decision_ref="wait-for-worktree")
        assert status(daemon, scope) == before
        assert daemon.cli("job.status", scope_id=scope, job_id=job["job_id"])["status"] == "RUNNING"
    finally:
        release.touch()
    settled = handoff_job(daemon, "workspace.prepare", scope_id=scope, request_id="alpha-prepare-work",
                          task_id="next", expected_revision=1, branch="feature/policy-workspace", base_commit=base)
    assert settled["status"] == "SUCCEEDED", settled


def test_profile_rule_change_rebuilds_only_its_dependents_and_keeps_an_unrelated_oracle(local_delivery):
    daemon = local_delivery
    scope = "alpha"
    configure_resources(daemon)
    repo = daemon.workspace / scope
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    for name, rule in (("src", "Inspect the old source contract."), ("docs", "Preserve document references.")):
        (repo / name).mkdir()
        (repo / name / "AGENTS.md").write_text(rule + "\n", encoding="utf-8")
    git(repo, "add", "src/AGENTS.md", "docs/AGENTS.md")
    original = record_spec(repo, 1, "Use the explicitly approved contract.")
    git(repo, "switch", "-c", "profile/rules-v2")
    (repo / "src/AGENTS.md").write_text("Inspect the newly approved source contract.\n", encoding="utf-8")
    git(repo, "add", "src/AGENTS.md")
    git(repo, "commit", "-m", "Revise only source instructions")
    updated = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "main")

    profile = {"profile_id": "dimension-sdd-v1", "activation_ref": "refs/heads/main"}
    invoke(daemon, scope, "project.register", "register-profile", expected_absent=True, name="Scoped rules",
           repository_id="42", target_branch="main", workspace=str(repo), policy=INITIAL_POLICY, spec_profile=profile)
    old_snapshot = snapshot(daemon, scope, "pin-original-rules", original)
    assert old_snapshot["status"] == "SUCCEEDED", old_snapshot
    requirements = ["Keep document references and inspect the source contract."]
    baseline = invoke(daemon, scope, "baseline.confirm", "approve-original-rules", expected_revision=0,
                      raw_message="Approve the initial rules.", actor_id="fixture-user",
                      baseline={"requirements": requirements}, snapshot_job_ids=[old_snapshot["job_id"]])["result"]
    invoke(daemon, scope, "plan.commit", "plan-rules", expected_revision=0, baseline_ref=baseline["baseline_ref"], tasks=[
        task("source-done", owned_paths=["src/review.txt"]),
        task("after-source", dependencies=["source-done"]),
        task("docs-done", owned_paths=["docs/review.txt"]),
        task("oracle-author"),
        task("docs-ready", owned_paths=["docs/feature.txt"]) | {
            "role": "develop", "kind": "change", "issue_ref": "https://github.com/example/project/issues/42",
        },
    ])
    invoke(daemon, scope, "run.start", "run-rules", expected_revision=0)
    old_source = finish_analysis(daemon, scope, begin_analysis(daemon, scope, "source-done"))
    old_docs = finish_analysis(daemon, scope, begin_analysis(daemon, scope, "docs-done"))
    author = begin_analysis(daemon, scope, "oracle-author")
    finish_analysis(daemon, scope, author)
    content = invoke(daemon, scope, "object.put", "oracle-content", content="Verified analysis output.")["result"]
    review = invoke(daemon, scope, "object.put", "oracle-review", content="Approve the document contract checks.")["result"]
    prepared = handoff_job(daemon, "workspace.prepare", scope_id=scope, request_id="prepare-docs",
                           task_id="docs-ready", expected_revision=1, branch="feature/docs-ready", base_commit=original)
    assert prepared["status"] == "SUCCEEDED", prepared
    doc_revision = task_record(daemon, scope, "docs-ready")["task_revision"]
    invoke(daemon, scope, "oracle.register", "freeze-docs-oracle", task_id="docs-ready", expected_revision=doc_revision,
           author_attempt_id=author["attempt_id"], content_ref=content["object_ref"], review_ref=review["object_ref"],
           oracle_id="document-oracle")
    old_ready = task_record(daemon, scope, "docs-ready")
    assert old_ready["state"] == "READY" and old_ready["oracle_ref"]
    old_rules = daemon.cli("object.get", scope_id=scope, object_ref=old_source["rules_snapshot_ref"])

    paused = pause(daemon, scope)
    changed = {"spec_profile": {**profile, "activation_ref": "refs/heads/profile/rules-v2"}}
    impacted = ["after-source", "source-done"]
    approve = policy_decision(paused["revision"], "profile-rules-v2", task_ids=impacted, changes=changed)
    invoke(daemon, scope, "decision.submit", "approve-new-profile", **approve)
    applied = invoke(daemon, scope, "project.policy.apply", "adopt-new-profile",
                     expected_revision=paused["revision"], decision_ref="profile-rules-v2")["result"]
    assert applied["affected_task_ids"] == impacted
    now = status(daemon, scope)["project"]
    assert now["spec_profile"]["profile_revision"] != paused["spec_profile"]["profile_revision"]
    assert task_record(daemon, scope, "source-done")["state"] == "BLOCKED"
    assert task_record(daemon, scope, "after-source")["state"] == "BLOCKED"
    assert task_record(daemon, scope, "docs-done") == old_docs
    assert task_record(daemon, scope, "docs-ready") == old_ready
    assert daemon.cli("object.get", scope_id=scope, object_ref=old_source["rules_snapshot_ref"]) == old_rules

    fresh = snapshot(daemon, scope, "pin-rules-v2", updated)
    assert fresh["status"] == "SUCCEEDED", fresh
    proposal = invoke(daemon, scope, "change.propose", "propose-profile-rebuild", change_id="rebuild-source",
                      expected_plan_revision=now["plan_revision"], expected_baseline_revision=now["baseline_revision"],
                      baseline={"requirements": requirements, "rules_commit": updated}, snapshot_job_ids=[fresh["job_id"]],
                      edits=[{"task_id": "source-done", "expected_task_revision": old_source["task_revision"],
                              "patch": {"effective_specs_digest": fresh["result"]["digest"]}}],
                      raw_message="Adopt the new scoped source snapshot.", actor_id="fixture-user")["result"]
    invoke(daemon, scope, "decision.submit", "approve-profile-rebuild", decision_id="rebuild-source-decision",
           kind="change_plan", expected_revision=now["baseline_revision"], change_id=proposal["change_id"],
           proposal_digest=proposal["proposal_digest"], task_ids=impacted,
           raw_message="Approve rebuilding source work and its dependent.", actor_id="fixture-user")
    invoke(daemon, scope, "change.apply", "rebuild-source", change_id=proposal["change_id"],
           expected_revision=proposal["revision"], decision_ref="rebuild-source-decision")
    next_source = task_record(daemon, scope, "source-done")
    assert next_source["state"] == "READY"
    assert next_source["task_revision"] == old_source["task_revision"] + 1
    assert next_source["effective_specs_digest"] == fresh["result"]["digest"]
    assert task_record(daemon, scope, "after-source")["state"] == "PLANNED"

    control = status(daemon, scope)["project"]["control_revision"]
    invoke(daemon, scope, "run.resume", "resume-after-profile", expected_revision=control)
    docs = begin_analysis(daemon, scope, "docs-ready")
    assert docs["state"] == "RUNNING"
    context = daemon.cli("task.context", scope_id=scope, task_id="docs-ready", attempt_id=docs["attempt_id"])
    assert context["inputs"]["spec_profile_revision"] == paused["spec_profile"]["profile_revision"]
    assert context["inputs"]["oracle_object_ref"] == content["object_ref"]
    assert task_record(daemon, scope, "docs-done") == old_docs


def test_policy_preserves_candidate_bytes_but_only_matching_gates_remain_writable(local_delivery, monkeypatch):
    daemon = local_delivery
    scope = "project"
    release = release_fixtures.ReleaseFlowTests()
    release.setUp()
    try:
        policy = {**release.project["policy"], **INITIAL_POLICY}
        invoke(daemon, scope, "project.register", "register-candidate-project", expected_absent=True,
               name="Candidate policy fixture", repository_id="42", target_branch=release.phase,
               workspace=str(daemon.workspace), policy=policy)
        invoke(daemon, scope, "baseline.confirm", "candidate-baseline", expected_revision=0,
               baseline={"requirements": ["Require the pinned candidate checks."]},
               raw_message="Approve the requirements.", actor_id="fixture-user")
        daemon.close()
        # Preserve the existing release fixture's valid frozen Candidate and content-addressed artifact inputs.
        with closing(Store(daemon.home)) as store:
            references = [*(asset["object_ref"] for asset in release.candidate["artifacts"]),
                          *release.candidate["evidence_refs"]]
            for reference in references:
                assert store.object_put(scope, release.store.object_get(scope, reference)) == reference
            store.put(scope, "candidate", release.candidate["candidate_id"], release.candidate, None)
            frozen_manifest = canonical({key: value for key, value in release.candidate.items() if key != "candidate_digest"})
            frozen_ref = store.object_put(scope, frozen_manifest)
            assert frozen_ref == release.candidate["candidate_digest"]
            current = store.get(scope, "project", scope)
            store.put(scope, "project", scope, {**current, "state": release.project["state"]}, current["revision"])

        class Provider:
            def __init__(self, _path):
                pass

            def identities(self, repository_id, **_requirements):
                assert repository_id == 42
                return {"integrate": {}, "leader": {}}

        monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
        monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *_args, **_kwargs: release.remote)
        candidate_id = release.candidate["candidate_id"]

        async def operation(command, label=None, **payload):
            if label:
                payload["request_id"] = label
            reply = await request(command, {"scope_id": scope, **payload}, home=daemon.home)
            return await wait(daemon.home, reply, scope=scope) if "job_id" in reply else reply

        async def apply_policy(label, updated):
            project = (await operation("project.status"))["project"]
            revision = project["revision"]
            await operation("decision.submit", f"approve-{label}", **policy_decision(
                revision, label, task_ids=[], changes={"policy": updated},
            ))
            await operation("project.policy.apply", f"apply-{label}", expected_revision=revision, decision_ref=label)

        async def exercise():
            async with asyncio.timeout(20), listen(daemon.home):
                current = (await operation("project.status"))["project"]
                await operation("run.pause", "pause-for-policy", expected_revision=current["control_revision"])
                frozen = await operation("release.status", candidate_id=candidate_id)
                old_manifest = await operation("object.get", object_ref=frozen_ref)
                assert old_manifest["content"] == frozen_manifest
                narrowed = {**policy, **NARROWED_POLICY}
                await apply_policy("resource-only", narrowed)
                accepted = await operation("candidate.accept", "accept-same-artifacts", candidate_id=candidate_id,
                                           expected_revision=frozen["candidate_revision"], **release.approval)
                assert accepted["status"] == "SUCCEEDED", accepted
                historical = await operation("release.status", candidate_id=candidate_id)
                assert historical["acceptance_ref"] and historical["decision"] == "ACCEPTED"
                changed_gates = {**narrowed, "github": {**narrowed["github"],
                    "promotion_checks": [{"name": "promote", "app_id": 93}],
                }}
                await apply_policy("updated-required-ci-identity", changed_gates)
                remote_before = list(release.remote.calls)
                for command, fields in (("candidate.accept", release.approval), ("promotion.open", {}), ("release.request", {})):
                    failure = await operation(command, f"stale-{command}", candidate_id=candidate_id,
                                              expected_revision=historical["candidate_revision"], **fields)
                    assert (failure["status"], failure["error"]["code"]) == ("FAILED", "EVIDENCE_STALE"), failure
                retained = await operation("release.status", candidate_id=candidate_id)
                assert retained["candidate_revision"] == historical["candidate_revision"]
                assert retained["acceptance_ref"] == historical["acceptance_ref"]
                assert await operation("object.get", object_ref=frozen_ref) == old_manifest
                assert release.remote.calls == remote_before

        asyncio.run(exercise())
    finally:
        release.doCleanups()
