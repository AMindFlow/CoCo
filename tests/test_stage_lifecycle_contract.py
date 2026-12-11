"""AC-009 next-stage admission and historical isolation through the CLI."""

import asyncio
from contextlib import closing
from pathlib import Path

import pytest

from cli.client import request
from controller.errors import DeliveryError
from controller.storage import Store, canonical

from test_branch_push_transport_contract import branch_fixture, push, trace
from test_controller_contract import task
from test_database_contract import assert_migration
from test_execution_contract import checkout, git, start_arguments, start_daemon_with_fault
from test_handoff_contract import handoff_job
from test_project_policy_contract import invoke, reject, status
from test_transport_contract import issue_leader_credential, local_delivery
import test_release_flow_dev as release_fixtures


TARGET = "phase/next"
APPROVAL = "Approve the protected next stage at its exact base commit."
STAGE_POLICY = {"github": {
    "integration_checks": [{"name": "Fixture CI", "app_id": 15368}],
    "merge_queue": {"phase": {
        "gate": "Stage gate", "workflow_id": 7, "workflow_path": ".github/workflows/phase.yml",
        "workflow_blob": "e" * 40, "producer_job": "checkout-evidence", "untrusted_step": "Install dependencies",
    }},
}}


READ_ONLY_REMOTE = """
import json
from pathlib import Path
import subprocess
import sys

from controller import stages, workspaces
from controller.daemon import main

remote, enabled, journal = (Path(value) for value in sys.argv[1:4])
lost_receipt = remote.parent / 'lose-worktree-receipt'
validate_workspace = workspaces.validate_workspace

def observe(kind, value):
    with journal.open('a', encoding='utf-8') as log:
        log.write(json.dumps([kind, value]) + '\\n')

class Provider:
    def __init__(self, path):
        assert path.name == 'github-apps.json'

    def identities(self, repository_id, *, permissions_by_role):
        assert repository_id == 42
        assert permissions_by_role == {'integrate': {'contents': 'read', 'pull_requests': 'read'}}
        return {'integrate': {'app_id': 91, 'installation_id': 92, 'actor_login': 'fixture-integrate[bot]'}}

class Repository:
    def branch_head(self, role, target):
        assert role == 'integrate'
        observe('read-ref', target)
        result = subprocess.run(['git', '-C', str(remote), 'rev-parse', '--verify', 'refs/heads/' + target],
                                capture_output=True, text=True, check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def native_queue_protection(self, target):
        observe('read-protection', target)
        gate_target = 'phase/unrelated' if enabled.exists() and enabled.read_text() == 'wrong-check' else target
        rule = {'type': 'merge_queue', 'parameters': {
            'merge_method': 'MERGE', 'grouping_strategy': 'ALLGREEN', 'max_entries_to_build': 1,
            'max_entries_to_merge': 1, 'min_entries_to_merge': 1,
        }}
        return {'app_id': 91, 'installation_id': 92, 'actor_login': 'fixture-integrate[bot]',
                'active_rules': [rule] if enabled.exists() else [],
                'protection': {'enforce_admins': {'enabled': True}, 'allow_force_pushes': {'enabled': False},
                               'allow_deletions': {'enabled': False}, 'required_linear_history': {'enabled': False}},
                'required_status_checks': {'strict': True, 'checks': [
                    {'context': f'Stage gate [refs/heads/{gate_target}]', 'app_id': 91},
                    {'context': 'Fixture CI', 'app_id': 15368},
                ]}}

def adapter(repository_id, *, role, identities, **kwargs):
    assert repository_id == 42 and role == 'integrate' and identities['integrate']['app_id'] == 91
    observe('read-repository', repository_id)
    return Repository()

def interrupt_after_git(path, *args, **kwargs):
    result = validate_workspace(path, *args, **kwargs)
    if lost_receipt.exists():
        lost_receipt.rename(lost_receipt.with_suffix('.interrupted'))
        raise OSError('Fixture lost the checked worktree receipt after Git finished')
    return result

stages.InstallationTokenProvider = Provider
stages.GitHubAdapter.for_repository_id = adapter
stages.branch_protection_reader = lambda *_: None
workspaces.validate_workspace = interrupt_after_git
sys.argv[1:] = sys.argv[4:]
main()
"""


def stage_arguments(daemon, base, scope="alpha"):
    return {"run_id": "initial", "expected_revision": status(daemon, scope)["project"]["revision"],
            "phase_id": "next", "target_branch": TARGET, "base_commit": base}


def approve_stage(daemon, decision, arguments, scope="alpha"):
    return invoke(daemon, scope, "decision.submit", decision, kind="stage_create", decision_id=decision,
                  actor_id="fixture-user", raw_message=APPROVAL, **arguments)


def create_stage(daemon, label, decision, arguments, scope="alpha"):
    return handoff_job(daemon, "stage.create", scope_id=scope, request_id=label,
                       decision_ref=decision, **arguments)


def read_task(daemon, run_id):
    return daemon.cli("stage.get", scope_id="alpha", run_id=run_id, record_kind="task", record_id="work")["record"]


def prepare_legacy_work(daemon):
    scope = "alpha"
    available = daemon.cli("resources.candidates", scope_id=scope, role="test", config_groups=["g"], task_id="work")
    choice = available["candidates"][0]
    chain = invoke(daemon, scope, "subagent.plan_chain", "old-chain", task_id="work", expected_revision=1,
                   config_groups=["g"], ordered_option_ids=[choice["option_id"]],
                   selection_reason="Use the fixture analysis worker.")["result"]
    held = invoke(daemon, scope, "subagent.reserve", "old-reserve", task_id="work", expected_revision=1,
                  chain_id=chain["chain_id"], requested_model="fixture", requested_effort="high", invocation={
                      "mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture",
                  })["result"]
    began = invoke(daemon, scope, "subagent.begin", "old-begin", **start_arguments(held))["result"]
    active = invoke(daemon, scope, "subagent.bind", "old-bind", attempt_id=began["attempt_id"],
                    expected_revision=began["revision"], handle="fixture:old-run")["result"]
    token = invoke(daemon, scope, "credential.issue", "old-worker", role="test", identity="old-worker",
                   task_id="work", attempt_id=active["attempt_id"])["result"]["token"]
    context = asyncio.run(request("task.context", {"scope_id": scope, "task_id": "work", "attempt_id": active["attempt_id"]},
                                  home=daemon.home, token=token))
    output = invoke(daemon, scope, "object.put", "old-proof", content="Old-run verified result.")["result"]["object_ref"]
    manifest = {key: context[key] for key in ("schema_version", "project_id", "task_id", "task_revision",
                                             "task_brief_digest", "attempt_id", "authority_epoch")}
    callback = {"attempt_id": active["attempt_id"], "expected_revision": 1,
                "manifest": {**manifest, "outcome": "OUTPUT_READY", "outputs": [{"kind": "object", "ref": output}]}}
    worker_result_request = {"scope_id": scope, "request_id": "old-worker-result", **callback}
    accepted = asyncio.run(request("task.submit_result", worker_result_request, home=daemon.home, token=token))
    assert accepted["accepted"]
    active = daemon.cli("subagent.status", scope_id=scope, attempt_id=active["attempt_id"])
    invoke(daemon, scope, "subagent.confirm_exit", "old-exit", attempt_id=active["attempt_id"],
           expected_revision=active["revision"], exit_code=0, evidence_ref="fixture:old-terminal")
    task_revision = daemon.cli("task.get", scope_id=scope, task_id="work")["revision"]
    review_ref = invoke(daemon, scope, "object.put", "old-review", content="Review old-run result.")["result"]["object_ref"]
    completion = {"task_id": "work", "expected_revision": task_revision, "review_ref": review_ref}
    finished = invoke(daemon, scope, "task.complete", "old-done", **completion)
    return held, token, worker_result_request, completion, finished


def test_next_stage_reads_current_protection_and_preserves_old_task_history(local_delivery):
    daemon, scope = local_delivery, "alpha"
    workspace = daemon.workspace / "repo"
    workspace.mkdir()
    git(workspace, "init", "--initial-branch=phase/first")
    git(workspace, "commit", "--allow-empty", "-m", "First stage base")
    first = git(workspace, "rev-parse", "HEAD")
    git(workspace, "switch", "-c", TARGET)
    git(workspace, "commit", "--allow-empty", "-m", "Next stage base")
    next_base = git(workspace, "rev-parse", "HEAD")
    git(workspace, "switch", "phase/first")
    remote = daemon.workspace / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare")
    git(workspace, "push", str(remote), "phase/first", TARGET)
    enabled, journal = (daemon.workspace / name for name in ("protected-next", "stage-observations.jsonl"))

    invoke(daemon, scope, "project.register", "register", expected_absent=True, repository_id="42", name="Stable project",
           target_branch="phase/first", workspace=str(workspace), policy=STAGE_POLICY)
    baseline = invoke(daemon, scope, "baseline.confirm", "old-baseline", expected_revision=0,
                      baseline={"requirements": ["Preserve old records."]},
                      raw_message="Approve the first stage.", actor_id="fixture-user")["result"]
    invoke(daemon, scope, "plan.commit", "old-plan", expected_revision=0, baseline_ref=baseline["baseline_ref"],
           tasks=[task("work", goal="Old stage analysis.")])
    invoke(daemon, scope, "run.start", "old-start", expected_revision=0)
    invoke(daemon, "authority", "resources.observe", "visible-host", observation={
        "signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture",
    })
    leader_token = issue_leader_credential(daemon, scope)
    held, worker_token, callback, old_completion, old_receipt = prepare_legacy_work(daemon)
    old_task = daemon.cli("task.get", scope_id=scope, task_id="work")
    assert old_task["state"] == "DONE"
    active = stage_arguments(daemon, next_base)
    approve_stage(daemon, "approved-while-active", active)
    refused = create_stage(daemon, "previous-run-active", "approved-while-active", active)
    assert (refused["status"], refused["error"]["code"]) == ("FAILED", "DEPENDENCY_UNSATISFIED")
    stages = daemon.cli("stage.list", scope_id=scope)
    assert stages["current_run_id"] == "initial"
    assert [row["run_id"] for row in stages["stages"]] == ["initial"]

    current = status(daemon, scope)["project"]
    invoke(daemon, scope, "run.cancel", "cancel-old", expected_revision=current["control_revision"])
    assert status(daemon, scope)["project"]["state"] == "CANCELLED"
    exact = stage_arguments(daemon, next_base)
    approve_stage(daemon, "approved-next", exact)
    daemon.close()
    start_daemon_with_fault(daemon, READ_ONLY_REMOTE, str(remote), str(enabled), str(journal))
    before = daemon.cli("stage.list", scope_id=scope)
    unprotected = create_stage(daemon, "unprotected-target", "approved-next", exact)
    assert unprotected["status"] == "FAILED"
    assert '"read-protection", "phase/next"' in journal.read_text(encoding="utf-8")
    assert daemon.cli("stage.list", scope_id=scope) == before
    assert daemon.cli("database.inspect_schema", scope_id="authority")["schema_version"] == 1

    enabled.write_text("wrong-check", encoding="utf-8")
    wrong_check = create_stage(daemon, "another-target-check", "approved-next", exact)
    assert wrong_check["status"] == "FAILED"
    assert daemon.cli("stage.list", scope_id=scope) == before

    enabled.write_text("correct-check", encoding="utf-8")
    git(remote, "update-ref", "refs/heads/phase/next", first, next_base)
    moved = create_stage(daemon, "stale-target", "approved-next", exact)
    assert (moved["status"], moved["error"]["code"]) == ("FAILED", "EVIDENCE_STALE")
    assert daemon.cli("stage.list", scope_id=scope) == before
    git(remote, "update-ref", "refs/heads/phase/next", next_base, first)
    prior_project = status(daemon, scope)["project"]
    result = create_stage(daemon, "start-next", "approved-next", exact)
    assert result["status"] == "SUCCEEDED", result
    assert daemon.cli("database.inspect_schema", scope_id="authority")["schema_version"] == 2
    assert_migration(daemon, "stage.create", scope, result["job_id"], {scope: prior_project})
    timeline = daemon.cli("stage.list", scope_id=scope)
    new = timeline["current_run_id"]
    assert new != "initial"
    assert [row["run_id"] for row in timeline["stages"]] == ["initial", new]
    previous = daemon.cli("stage.get", scope_id=scope, run_id="initial")
    following = daemon.cli("stage.get", scope_id=scope, run_id=new)
    assert (previous["state"], previous["current"], previous["target_branch"]) == ("CANCELLED", False, "phase/first")
    assert (following["run_id"], following["previous_run_id"], following["state"], following["current"]) == (new, "initial", "DRAFT", True)
    assert (following["project_id"], following["target_branch"], following["base_commit"]) == (scope, TARGET, next_base)
    assert read_task(daemon, "initial") == old_task
    assert status(daemon, scope)["tasks"] == []

    reject(daemon, scope, "run.start", "old-run-id", "EVIDENCE_STALE", run_id="initial", expected_revision=0)
    reject(daemon, scope, "run.start", "missing-run-id", "INPUT_INVALID", expected_revision=0)
    new_baseline = asyncio.run(request("baseline.confirm", {"scope_id": scope, "run_id": new,
        "request_id": "leader-new-baseline", "expected_revision": 0,
        "baseline": {"requirements": ["Different next stage input."]},
        "raw_message": "Approve the new stage only.", "actor_id": "fixture-user"}, home=daemon.home, token=leader_token))
    invoke(daemon, scope, "plan.commit", "new-plan", run_id=new, expected_revision=0,
           baseline_ref=new_baseline["result"]["baseline_ref"], tasks=[
               task("work", goal="Different new-stage analysis."),
               task("write", owned_paths=["artifact.txt"]) | {"kind": "document"},
           ])
    current_task = read_task(daemon, new)
    assert (current_task["task_revision"], current_task["state"], current_task["goal"]) == (1, "READY", "Different new-stage analysis.")
    assert current_task["brief_digest"] != old_task["brief_digest"]
    late = {**callback, "run_id": new, "request_id": "late-old-worker"}
    with pytest.raises(DeliveryError) as old_worker:
        asyncio.run(request("task.submit_result", late, home=daemon.home, token=worker_token))
    assert old_worker.value.code == "PERMISSION_REQUIRED"
    reject(daemon, scope, "subagent.begin", "old-ticket", "EVIDENCE_STALE", run_id="initial", **start_arguments(held))
    assert invoke(daemon, scope, "task.complete", "old-done", **old_completion) == old_receipt
    assert read_task(daemon, new) == current_task and read_task(daemon, "initial") == old_task

    invoke(daemon, scope, "run.start", "start-new", run_id=new, expected_revision=0)
    prepare = {"scope_id": scope, "run_id": new, "task_id": "write", "expected_revision": 1,
               "branch": "feature/next-stage-output"}
    wrong_base = handoff_job(daemon, "workspace.prepare", request_id="old-worktree-base", base_commit=first, **prepare)
    listing = git(workspace, "worktree", "list", "--porcelain")
    assert "feature/next-stage-output" not in listing
    assert not git(workspace, "branch", "--list", "feature/next-stage-output")
    assert (wrong_base["status"], wrong_base["error"]["code"]) == ("FAILED", "EVIDENCE_STALE")

    lost_receipt = remote.parent / "lose-worktree-receipt"
    lost_receipt.touch()
    uncertain = handoff_job(daemon, "workspace.prepare", request_id="worktree-written-without-receipt",
                            base_commit=next_base, **prepare)
    assert uncertain["status"] == "UNKNOWN", uncertain
    after_git = git(workspace, "worktree", "list", "--porcelain")
    assert f"HEAD {next_base}\nbranch refs/heads/feature/next-stage-output" in after_git
    correct_base = handoff_job(daemon, "workspace.prepare", request_id="approved-worktree-base", base_commit=next_base, **prepare)
    assert correct_base["status"] == "SUCCEEDED", correct_base
    assert git(Path(correct_base["result"]["workspace"]), "rev-parse", "HEAD") == next_base
    assert git(workspace, "worktree", "list", "--porcelain") == after_git
    reconciled = daemon.cli("job.status", scope_id=scope, job_id=uncertain["job_id"])
    assert reconciled["status"] == "SUCCEEDED", reconciled
    assert reconciled["result"] == correct_base["result"]

    available = daemon.cli("resources.candidates", scope_id=scope, task_id="work", role="test", config_groups=["g"])
    choice = available["candidates"][0]
    chain = invoke(daemon, scope, "subagent.plan_chain", "new-chain", run_id=new, task_id="work", expected_revision=1,
                   config_groups=["g"], ordered_option_ids=[choice["option_id"]],
                   selection_reason="Use the selected fixture Worker in the next stage.")["result"]
    new_hold = invoke(daemon, scope, "subagent.reserve", "new-reserve", run_id=new, task_id="work", expected_revision=1,
                      chain_id=chain["chain_id"], requested_model="fixture", requested_effort="high", invocation={
                          "mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture",
                      })["result"]
    started = invoke(daemon, scope, "subagent.begin", "new-begin", run_id=new, **start_arguments(new_hold))["result"]
    new_app = invoke(daemon, scope, "subagent.bind", "new-bind", run_id=new, attempt_id=started["attempt_id"],
                     expected_revision=started["revision"], handle="fixture:new-run")["result"]
    new_capability = invoke(daemon, scope, "credential.issue", "reuse-worker-identity", run_id=new, role="test",
                            identity="old-worker", task_id="work", attempt_id=new_app["attempt_id"])["result"]
    live_token = new_capability["token"]
    context = asyncio.run(request("task.context", {"scope_id": scope, "run_id": new,
                                                  "task_id": "work", "attempt_id": new_app["attempt_id"]},
                                  home=daemon.home, token=live_token))
    assert context["attempt_id"] == new_app["attempt_id"] != callback["attempt_id"]
    live_task = read_task(daemon, new)
    with pytest.raises(DeliveryError) as replay:
        asyncio.run(request("task.submit_result", callback, home=daemon.home, token=live_token))
    assert replay.value.code in {"INPUT_INVALID", "EVIDENCE_STALE", "PERMISSION_REQUIRED"}
    assert read_task(daemon, new) == live_task
    assert read_task(daemon, "initial") == old_task

    observed = journal.read_text(encoding="utf-8")
    daemon.close()
    start_daemon_with_fault(daemon, READ_ONLY_REMOTE, str(remote), str(enabled), str(journal))
    assert create_stage(daemon, "start-next", "approved-next", exact) == result
    replayed_workspace = handoff_job(daemon, "workspace.prepare", request_id="worktree-written-without-receipt",
                                     base_commit=next_base, **prepare)
    assert replayed_workspace == reconciled
    assert daemon.cli("stage.list", scope_id=scope)["current_run_id"] == new
    assert read_task(daemon, "initial") == old_task
    assert journal.read_text(encoding="utf-8") == observed


def test_cancelled_stage_with_an_unknown_external_write_cannot_open_a_second_run(branch_fixture):
    daemon, project, _, base, _, _, _, journal, lose_reply, _, _ = branch_fixture
    scope = "alpha"
    lose_reply.touch()
    pending = push(project, daemon, "unconfirmed-before-stage")
    assert (pending["status"], pending["error"]["code"]) == ("UNKNOWN", "OPERATION_UNKNOWN")
    current = status(daemon, scope)["project"]
    invoke(daemon, scope, "run.cancel", "cancel-with-unknown", expected_revision=current["control_revision"])
    assert status(daemon, scope)["project"]["state"] == "CANCELLED"
    arguments = stage_arguments(daemon, base)
    approve_stage(daemon, "approved-next-pending", arguments)
    refused = create_stage(daemon, "blocked-stage", "approved-next-pending", arguments)
    assert (refused["status"], refused["error"]["code"]) == ("FAILED", "OPERATION_UNKNOWN")
    assert daemon.cli("stage.list", scope_id=scope)["current_run_id"] == "initial"
    assert len(trace(journal, "push")) == 1
    assert daemon.cli("database.inspect_schema", scope_id="authority")["schema_version"] == 1


def test_released_assets_and_prior_approval_remain_readable_only_as_old_stage_history(local_delivery, checkout):
    daemon, scope = local_delivery, "project"
    repo, old_base = checkout
    git(repo, "branch", "phase/first", old_base)
    git(repo, "switch", "-c", TARGET)
    git(repo, "commit", "--allow-empty", "-m", "New release-stage base")
    new_base = git(repo, "rev-parse", "HEAD")
    remote = daemon.workspace / "published-remote.git"
    remote.mkdir()
    git(remote, "init", "--bare")
    git(repo, "push", str(remote), "phase/first", TARGET)

    released = release_fixtures.ReleaseFlowTests()
    released.phase = "phase/first"
    released.integration_checks = STAGE_POLICY["github"]["integration_checks"]
    released.setUp()
    try:
        policy = {"github": {**released.project["policy"]["github"], **STAGE_POLICY["github"]}}
        invoke(daemon, scope, "project.register", "register-former-release", expected_absent=True, repository_id="42",
               name="Published project", target_branch="phase/first", workspace=str(repo), policy=policy)
        invoke(daemon, scope, "baseline.confirm", "old-release-baseline", expected_revision=0,
               baseline={"requirements": ["Keep the verified packages and their approval."]},
               raw_message="Approve the released stage requirements.", actor_id="fixture-user")
        daemon.close()
        with closing(Store(daemon.home)) as store:
            # Begin from the existing validated Candidate fixture, then drive the real release gates.
            references = [*(asset["object_ref"] for asset in released.candidate["artifacts"]),
                          *released.candidate["evidence_refs"]]
            for reference in references:
                assert store.object_put(scope, released.store.object_get(scope, reference)) == reference
            candidate_id = released.candidate["candidate_id"]
            store.put(scope, "candidate", candidate_id, released.candidate, None)
            project = store.get(scope, "project", scope)
            store.put(scope, "project", scope, {**project, "state": "AWAITING_ACCEPTANCE"}, project["revision"])
            released.store = released.remote.store = store
            released.flow = release_fixtures.ReleaseFlow(store, released.remote)
            released.promote()
            released.command("release.request")
            for expected in ("TAG_VERIFIED", "UPLOADING", "UPLOADING", "READY_TO_PUBLISH", "PUBLISHED",
                             "DOWNLOAD_VERIFIED", "SMOKE_VERIFIED"):
                verified = released.command("release.advance")
                assert verified["stage"] == expected
            report = {"schema_version": 1, "summary": "The frozen packages were installed and verified.",
                      "candidate_id": candidate_id, "candidate_digest": released.candidate["candidate_digest"],
                      "source_commit": release_fixtures.C, "main_commit": release_fixtures.M,
                      "release_id": verified["remote_id"], "release_url": verified["url"], "tag": verified["tag"],
                      "assets": verified["assets"], "download_evidence_ref": verified["download_evidence_ref"],
                      "smoke_evidence_ref": verified["smoke_evidence_ref"]}
            published = released.command("release.finalize", report_ref=store.object_put(scope, canonical(report)))
            assert published["stage"] == "COMPLETE"
            released_calls = list(released.remote.calls)

        enabled, journal = (daemon.workspace / name for name in ("next-release-protected", "release-stage-observations"))
        enabled.touch()
        daemon.start()
        assert status(daemon, scope)["project"]["state"] == "RELEASED"
        before = daemon.cli("release.status", scope_id=scope, candidate_id=candidate_id)
        assert before["acceptance_ref"] and before["release"]["assets"] == published["assets"]
        arguments = stage_arguments(daemon, new_base, scope)
        approve_stage(daemon, "approved-after-publication", arguments, scope)
        daemon.close()
        start_daemon_with_fault(daemon, READ_ONLY_REMOTE, str(remote), str(enabled), str(journal))
        completed = create_stage(daemon, "next-after-release", "approved-after-publication", arguments, scope)
        assert completed["status"] == "SUCCEEDED", completed
        stage = daemon.cli("stage.get", scope_id=scope, run_id="initial")
        assert (stage["target_branch"], stage["state"], stage["current"]) == ("phase/first", "RELEASED", False)
        old_release = daemon.cli("stage.get", scope_id=scope, run_id="initial", record_kind="release",
                                 record_id=candidate_id)["record"]
        old_candidate = daemon.cli("stage.get", scope_id=scope, run_id="initial", record_kind="candidate",
                                   record_id=candidate_id)["record"]
        old_approval = daemon.cli("stage.get", scope_id=scope, run_id="initial", record_kind="approval",
                                  record_id=before["acceptance_ref"])["record"]
        assert old_release == before["release"]
        assert old_candidate["candidate_digest"] == released.candidate["candidate_digest"]
        assert old_candidate["artifacts"] == released.candidate["artifacts"]
        assert old_approval["candidate_id"] == candidate_id
        assert old_approval["candidate_digest"] == old_candidate["candidate_digest"]
        current_id = daemon.cli("stage.list", scope_id=scope)["current_run_id"]
        missing = daemon.cli_process("stage.get", {"scope_id": scope, "run_id": current_id,
                                                   "record_kind": "candidate", "record_id": candidate_id})
        assert missing.returncode != 0
        reuse = handoff_job(daemon, "release.request", scope_id=scope, run_id=current_id,
                            request_id="reuse-previous-candidate", candidate_id=candidate_id,
                            expected_revision=before["candidate_revision"])
        assert reuse["status"] == "FAILED" and reuse["error"]["code"] in {"NOT_FOUND", "EVIDENCE_STALE"}, reuse
        assert released.remote.calls == released_calls
    finally:
        released.doCleanups()
