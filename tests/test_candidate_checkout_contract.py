"""Candidate CI must prove the final phase commit actually ran."""

import asyncio
import json

import pytest

from controller.git_inputs import snapshot_git_specs
from controller.jobs import Jobs
from controller.specs import validate_profile
from test_candidate_review_contract import (
    CANDIDATE, PHASE, SELECTION, candidate_case, cli, configure_review_client, denied,
    freeze_args, prepare_complete_review, prepare_review_fixture, reviewed_sources, revision, submit_report, succeeded,
)
from test_serial_integration_contract import read, wait
from test_specs_dev import DIMENSIONS
from test_verification_contract import listen
from test_transport_contract import LocalDelivery
import test_ci_checkout_dev as checkout_fixtures
import test_github_flow_dev as github_fixtures
from test_controller_contract import ControllerFixture, task as controller_task


class PhaseActions(checkout_fixtures.Actions):
    def __init__(self, check_run, *, selection=checkout_fixtures.EVIDENCE, additional_checkouts=()):
        super().__init__()
        checkouts = [(check_run, github_fixtures.D), *additional_checkouts]
        self.check_runs = [check for check, _ in checkouts]
        self.run_id = selection["workflow_run_id"]
        self.attempt = selection["run_attempt"]
        self.aggregate = selection["artifact_id"]
        fragments = [(self.aggregate + 104 + index, str(check["id"]), checkout)
                     for index, (check, checkout) in enumerate(checkouts)]
        self.fragment_checks = {artifact_id: check_id for artifact_id, check_id, _ in fragments}
        self.job_offset = self.run_id - checkout_fixtures.EVIDENCE["workflow_run_id"]
        self.producer = 102 + self.job_offset
        policy = github_fixtures.CHECKOUT_POLICY
        self.workflow = policy
        self.ref = "phase"
        self.event = "push"
        self.workflow_versions = {commit: policy["workflow_blob"] for commit in (github_fixtures.B, github_fixtures.T)}
        self.report.update(workflow_run_id=self.run_id, run_attempt=self.attempt, producer_check_run_id=self.producer,
                           jobs={check_id: checkout_fixtures.entry(checkout, artifact_id)
                                 for artifact_id, check_id, checkout in fragments})

    def workflow_attempt(self, role, workflow_run_id, run_attempt):
        run = super().workflow_attempt(role, workflow_run_id, run_attempt)
        return {**run, "id": self.run_id, "run_attempt": self.attempt, "workflow_id": self.workflow["workflow_id"], "path": self.workflow["workflow_path"],
                "repository": {"id": 90}, "head_repository": {"id": 90}, "head_sha": github_fixtures.T,
                "head_branch": self.ref, "event": self.event}

    def workflow_attempt_jobs(self, role, workflow_run_id, run_attempt):
        *source_jobs, producer = super().workflow_attempt_jobs(role, workflow_run_id, run_attempt)
        sources = source_jobs[:len(self.check_runs)]
        for source, check in zip(sources, self.check_runs, strict=True):
            source.update(head_sha=github_fixtures.T, name=check["name"],
                          check_run_url=f"https://api.github.com/repos/{self.owner}/{self.repo}/check-runs/{check['id']}")
        producer.update(head_sha=github_fixtures.T,
                        check_run_url=f"https://api.github.com/repos/{self.owner}/{self.repo}/check-runs/{self.producer}")
        for item in (*sources, producer):
            item.update(id=item["id"] + self.job_offset, run_id=self.run_id)
        return [*sources, producer]

    def artifact_metadata(self, role, artifact_id):
        aggregate = artifact_id == self.aggregate
        item = super().artifact_metadata(role, 66 if aggregate else 170)
        item["id"] = artifact_id
        item["workflow_run"].update(id=self.run_id, repository_id=90, head_repository_id=90, head_sha=github_fixtures.T)
        item["name"] = (f"coco-checkout-{self.attempt}-{self.producer}" if aggregate
                        else f"coco-job-checkout-{self.attempt}-{self.fragment_checks[artifact_id]}")
        return item

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        assert (source_commit, workflow_run_id) == (github_fixtures.T, self.run_id)
        if artifact_id == self.aggregate:
            return {"coco-checkout.json": json.dumps(self.report).encode()}
        check_id = self.fragment_checks[artifact_id]
        return {"checkout.json": json.dumps({"check_run_id": int(check_id),
                "checked_out_sha": self.report["jobs"][check_id]["checked_out_sha"]}).encode()}


def test_candidate_fails_until_approved_phase_ci_actually_checks_out_c(monkeypatch):
    fixture = github_fixtures.GitHubFlowTests()
    fixture.phase = PHASE
    fixture.setUp()
    try:
        build = fixture.ready_for_candidate()
        home, remote = fixture.store.root, fixture.github
        source = github_fixtures.T
        required = next(check for check in remote.by_commit[source] if check["name"] == "integration")
        assert required["head_sha"] == source and required["conclusion"] == "success"
        actions = PhaseActions(required)
        actions.ref = fixture.phase

        client = LocalDelivery(home, home, None)

        def observe(kind, **fields):
            remote.calls.append((kind, fields))

        monkeypatch.setattr(remote, "observe", observe)
        configure_review_client(monkeypatch, fixture, client, actions=actions)
        project_revision = fixture.store.get("project", "project", "project")["revision"]

        async def invoke(command, **payload):
            return await read(home, command, scope="project", **payload)

        async def complete(command, label, **payload):
            accepted = await invoke(command, request_id=label, **payload)
            return await wait(home, accepted, scope="project")

        async def exercise_before_restart():
            inner_receipts = {}
            reached = {command: asyncio.Event() for command in ("report.submit", "candidate.freeze")}
            finished = Jobs.finish

            def lose_outer_receipt(self, scope, job, status, value):
                command = job["command"]
                if command in reached and status == "SUCCEEDED":
                    inner_receipts[command] = value["result"]
                    reached[command].set()
                    return
                finished(self, scope, job, status, value)

            with monkeypatch.context() as fault:
                fault.setattr(Jobs, "finish", lose_outer_receipt)
                async with listen(home):
                    observed = {"requirement_id": "AC-C", "observation": "The final tool and its installer are ready.",
                                "evidence_refs": [fixture.store.get("project", "github_pr", "test")["evidence_ref"]]}
                    report = {"schema_version": 1, "candidate_id": "rc-final-checkout", "version": "1.0.0", "summary": "Freeze final source.",
                              "source_commit": source, "main_base_sha": github_fixtures.B, "requirements": [observed],
                              "verification": [observed], "manual_acceptance": [{"requirement_id": "AC-C", "steps": ["Install the app"],
                              "expected": "App starts"}], "open_items": [], "artifact_files": [{"artifact_ref": build["artifact_ref"],
                              "file_name": "app.dmg", "platform": "macos-arm64"}],
                              "build_input_file": {"artifact_ref": build["artifact_ref"], "file_name": "inputs.json"}}
                    obj = await invoke("object.put", request_id="author-report", content=json.dumps(report))
                    report_request = {"request_id": "pin-report", "report_id": "release-report",
                                      "report_ref": obj["result"]["object_ref"], "expected_revision": project_revision}
                    pinned = await invoke("report.submit", **report_request)
                    await reached["report.submit"].wait()
                    assert (await invoke("job.status", job_id=pinned["job_id"]))["status"] == "RUNNING"

                    async def freeze(label, **payload):
                        return await complete("candidate.freeze", label, report_id="release-report", expected_revision=project_revision, **payload)

                    absent = await freeze("missing-proof")
                    assert (absent["status"], absent["error"]["code"]) == ("FAILED", "CI_CHECKOUT_UNVERIFIED")
                    selection = {"checkout_evidence": checkout_fixtures.EVIDENCE}
                    wrong_checkout = await freeze("green-at-c-but-tested-d", **selection)
                    assert (wrong_checkout["status"], wrong_checkout["error"]["code"]) == ("FAILED", "CI_CHECKOUT_UNVERIFIED")
                    actions.report["jobs"][str(required["id"])]["checked_out_sha"] = source
                    actions.ref = "another-phase"
                    unrelated = await freeze("green-at-c-but-another-phase", **selection)
                    assert (unrelated["status"], unrelated["error"]["code"]) == ("FAILED", "CI_CHECKOUT_UNVERIFIED")
                    assert fixture.store.find("project", "candidate") == []

                    actions.ref = fixture.phase
                    await prepare_complete_review(client, project_revision, "rc-final-checkout", checkout_fixtures.EVIDENCE)
                    freeze_request = {"request_id": "green-and-actually-tested-c", "report_id": "release-report",
                                      "expected_revision": project_revision, **selection}
                    frozen = await invoke("candidate.freeze", **freeze_request)
                    await reached["candidate.freeze"].wait()
                    assert (await invoke("job.status", job_id=frozen["job_id"]))["status"] == "RUNNING"
                    assert len(fixture.store.find("project", "candidate")) == 1
            return inner_receipts, {"report.submit": (pinned, report_request), "candidate.freeze": (frozen, freeze_request)}

        async def exercise():
            async with asyncio.timeout(10):
                inner_receipts, submissions = await exercise_before_restart()
                before = list(remote.calls)
                async with listen(home):
                    for command, (original, payload) in submissions.items():
                        recovered = await invoke("job.status", job_id=original["job_id"])
                        assert recovered["status"] == "SUCCEEDED", recovered
                        assert recovered["result"] == inner_receipts[command]
                        assert await invoke(command, **payload) == original
                    assert remote.calls == before
                    candidate = inner_receipts["candidate.freeze"]["result"]
                    assert candidate["source_commit"] == source
                    evidence_ref = candidate["integration_checkout_ref"]
                    evidence = json.loads((await invoke("object.get", object_ref=evidence_ref))["content"])
                    assert evidence_ref in candidate["evidence_refs"]
                    assert (evidence["reported_sha"], evidence["tested_sha"]) == (source, source)
                    proof = evidence["checkout_evidence"]
                    assert proof["binding"]["phase_ref"] == fixture.phase
                    assert proof["checks"][str(required["id"])]["checked_out_sha"] == source
                    assert {key: proof[key] for key in checkout_fixtures.EVIDENCE} == checkout_fixtures.EVIDENCE

        asyncio.run(exercise())
    finally:
        fixture.doCleanups()


@pytest.mark.parametrize("reviewed_sources", ["spec/catalog"], indirect=True)
@pytest.mark.parametrize("sdd_uses_current_source", [False, True], ids=["old-sdd-checkout", "custom-official-path"])
def test_candidate_sdd_freeze_binds_actual_checkout_and_official_profile(
    monkeypatch, reviewed_sources, sdd_uses_current_source,
):
    with candidate_case(monkeypatch, reviewed_sources) as (case, report, client):
        source, base = github_fixtures.T, github_fixtures.B
        sdd = github_fixtures.run(source, "validate-final-sdd")
        checks = case.github.by_commit[source]
        integration, = [check for check in checks if check["name"] == "integration"]
        checks.append(sdd)
        sdd_checkout = source if sdd_uses_current_source else base
        actions = PhaseActions(integration, additional_checkouts=[(sdd, sdd_checkout)])
        actions.ref = case.phase
        actions.report["jobs"][str(integration["id"])]["checked_out_sha"] = source
        configure_review_client(monkeypatch, case, client, actions=actions)

        profile = validate_profile({"profile_id": "dimension-sdd-v1", "paths": {"official": "spec/catalog"}})
        snapshot = snapshot_git_specs(client.workspace, profile, DIMENSIONS, base, [], {})
        project = case.store.get("project", "project", "project")
        project.update(spec_profile=profile, spec_profile_explicit=True, effective_specs_digest=snapshot["digest"])
        project["policy"]["github"]["sdd_check"] = {"name": sdd["name"], "app_id": sdd["app_id"]}
        case.store.put("project", "project", "project", project, project["revision"])

        async def exercise():
            async with asyncio.timeout(25), listen(client.home):
                current = await revision(client)
                await submit_report(client, report, current)
                await prepare_complete_review(client, current, CANDIDATE, SELECTION)
                if not sdd_uses_current_source:
                    error = await denied(client, "candidate.freeze", **freeze_args(current))
                    assert error["code"] in {"CI_CHECKOUT_UNVERIFIED", "CANDIDATE_SDD_UNCONFIRMED"}
                    assert case.store.find("project", "candidate") == []
                    return

                candidate = await succeeded(client, "candidate.freeze", **freeze_args(current))
                assert candidate["spec_policy_ref"] == profile["profile_revision"]
                assert candidate["effective_specs_snapshot"] == snapshot["digest"]
                assert candidate["candidate_specs_ref"] == f"{source}:spec/catalog/"

        asyncio.run(exercise())


def retired_task_from_approved_change(root):
    retirement_root = root / "retirement"
    retirement_root.mkdir(parents=True, exist_ok=True)
    app = ControllerFixture(retirement_root)
    try:
        project = "retirement"
        app.register(project)
        app.confirm_baseline(project)
        app.write("plan.commit", project, expected_revision=0,
                  baseline_ref=app.controller.project(project)["baseline_ref"],
                  tasks=[controller_task("edit")])
        app.write("run.start", project, expected_revision=0)
        current = app.controller.project(project)
        proposal = app.write(
            "change.propose", project, change_id="retire-edit", expected_plan_revision=current["plan_revision"],
            expected_baseline_revision=current["baseline_revision"], raw_message="Retire the obsolete task.",
            actor_id="fixture-user", edits=[{"task_id": "edit", "expected_task_revision": 1, "retire": True}],
        )["result"]
        decision = app.write(
            "decision.submit", project, decision_id="approve-retirement", kind="change_plan",
            expected_revision=current["baseline_revision"], change_id=proposal["change_id"],
            proposal_digest=proposal["proposal_digest"], task_ids=["edit"], actor_id="fixture-user",
            raw_message="Approve retiring the obsolete task.",
        )["result"]
        applied = app.write(
            "change.apply", project, change_id=proposal["change_id"], expected_revision=proposal["revision"],
            decision_ref=decision["decision_id"],
        )["result"]
        assert applied["state"] == "APPLIED"
        retired = app.controller.task(project, "edit")
        assert retired["state"] == "SUPERSEDED"
        return retired
    finally:
        app.controller.close()


def candidate_fixture(retired_task, *, historical_pr=False):
    fixture = github_fixtures.GitHubFlowTests()
    fixture.phase = PHASE
    fixture.setUp()
    receipt = fixture.ready_for_candidate()
    retired = {key: value for key, value in retired_task.items() if key != "revision"}
    retired.update(task_id="retired-extra", role="develop", kind="change")
    fixture.store.put("project", "task", "retired-extra", retired, None)
    if historical_pr:
        previous_pr = fixture.store.get("project", "github_pr", "dev")
        fixture.store.put("project", "github_pr", "retired-extra",
                          {**previous_pr, "task_id": "retired-extra", "task_revision": retired["task_revision"],
                           "evidence_ref": fixture.store.object_put("project", b"Historical retired PR evidence")}, None)

    test_pr = fixture.store.get("project", "github_pr", "test")
    observed = {"requirement_id": "AC-WORK", "observation": "The implementation and independent test are integrated.",
                "evidence_refs": [test_pr["evidence_ref"]]}
    report = {
        "schema_version": 1, "candidate_id": "rc-retirement", "version": "1.0.0",
        "summary": "Freeze the phase after a scoped task retirement.",
        "source_commit": github_fixtures.T, "main_base_sha": github_fixtures.B,
        "requirements": [observed], "verification": [observed],
        "manual_acceptance": [{"requirement_id": "AC-WORK", "steps": ["Install the app"], "expected": "App starts"}],
        "open_items": [],
        "artifact_files": [{"artifact_ref": receipt["artifact_ref"], "file_name": "app.dmg", "platform": "macos-arm64"}],
        "build_input_file": {"artifact_ref": receipt["artifact_ref"], "file_name": "inputs.json"},
    }
    report_ref = fixture.store.object_put("project", json.dumps(report, sort_keys=True, separators=(",", ":")))
    fixture.command("report.submit", report_id="report", report_ref=report_ref, expected_revision=1)
    fixture.github.phase_checkout = github_fixtures.T
    return fixture


RETIREMENT_SELECTION = {"workflow_run_id": 61, "run_attempt": 2, "artifact_id": 70}


def freeze_candidate(fixture):
    return fixture.command("candidate.freeze", report_id="report",
                           expected_revision=fixture.store.get("project", "project", "project")["revision"],
                           checkout_evidence=RETIREMENT_SELECTION)


def test_retired_task_without_pr_does_not_block_complete_candidate(tmp_path):
    retired = retired_task_from_approved_change(tmp_path)
    fixture = candidate_fixture(retired)
    try:
        prepare_review_fixture(fixture, "rc-retirement", RETIREMENT_SELECTION)
        frozen = freeze_candidate(fixture)
        assert frozen["candidate_id"] == "rc-retirement"
        assert fixture.store.get("project", "task", "retired-extra")["state"] == "SUPERSEDED"
        assert fixture.store.find("project", "candidate")
    finally:
        fixture.doCleanups()


def test_retired_task_with_historical_pr_does_not_block_or_replace_active_pr_evidence(tmp_path):
    retired = retired_task_from_approved_change(tmp_path)
    fixture = candidate_fixture(retired, historical_pr=True)
    try:
        historical = fixture.store.get("project", "github_pr", "retired-extra")
        prepare_review_fixture(fixture, "rc-retirement", RETIREMENT_SELECTION)
        frozen = freeze_candidate(fixture)
        assert frozen["candidate_id"] == "rc-retirement"
        assert fixture.store.get("project", "github_pr", "retired-extra") == historical
        active_evidence = {fixture.store.get("project", "github_pr", task_id)["evidence_ref"]
                           for task_id in ("dev", "test")}
        assert active_evidence <= set(frozen["evidence_refs"])
        assert historical["evidence_ref"] not in frozen["evidence_refs"]
    finally:
        fixture.doCleanups()


def test_only_retired_tasks_cannot_freeze_an_empty_candidate(tmp_path):
    retired = retired_task_from_approved_change(tmp_path)
    fixture = candidate_fixture(retired, historical_pr=True)
    try:
        for task_id in ("dev", "test"):
            task = fixture.store.get("project", "task", task_id)
            fixture.store.put("project", "task", task_id, {**task, "state": "SUPERSEDED"}, task["revision"])
        fixture.reject("CANDIDATE_PHASE_INCOMPLETE", freeze_candidate, fixture)
        assert fixture.store.find("project", "candidate") == []
    finally:
        fixture.doCleanups()


def test_active_incomplete_task_still_blocks_candidate_after_retirement(tmp_path):
    retired = retired_task_from_approved_change(tmp_path)
    fixture = candidate_fixture(retired, historical_pr=True)
    try:
        active = fixture.store.get("project", "task", "test")
        fixture.store.put("project", "task", "test", {**active, "state": "OUTPUT_READY"}, active["revision"])
        fixture.reject("CANDIDATE_PHASE_INCOMPLETE", freeze_candidate, fixture)
        assert fixture.store.find("project", "candidate") == []
    finally:
        fixture.doCleanups()
