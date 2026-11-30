"""Candidate CI must prove the final phase commit actually ran."""

import asyncio
import json

from controller import github_runtime
from controller.ci_checkout import observe_checkout
from test_serial_integration_contract import read, wait
from test_verification_contract import listen
import test_ci_checkout_dev as checkout_fixtures
import test_github_flow_dev as github_fixtures


class PhaseActions(checkout_fixtures.Actions):
    def __init__(self, check_run):
        super().__init__()
        self.check_run = check_run
        policy = github_fixtures.CHECKOUT_POLICY
        self.workflow = policy
        self.ref = "phase"
        self.event = "push"
        self.workflow_versions = {commit: policy["workflow_blob"] for commit in (github_fixtures.B, github_fixtures.T)}
        self.report["jobs"] = {str(check_run["id"]): checkout_fixtures.entry(github_fixtures.D, 170)}

    def workflow_attempt(self, role, workflow_run_id, run_attempt):
        run = super().workflow_attempt(role, workflow_run_id, run_attempt)
        return {**run, "workflow_id": self.workflow["workflow_id"], "path": self.workflow["workflow_path"],
                "repository": {"id": 90}, "head_repository": {"id": 90}, "head_sha": github_fixtures.T,
                "head_branch": self.ref, "event": self.event}

    def workflow_attempt_jobs(self, role, workflow_run_id, run_attempt):
        source, _, producer = super().workflow_attempt_jobs(role, workflow_run_id, run_attempt)
        check = self.check_run
        source.update(head_sha=github_fixtures.T, name=check["name"],
                      check_run_url=f"https://api.github.com/repos/{self.owner}/{self.repo}/check-runs/{check['id']}")
        producer["head_sha"] = github_fixtures.T
        return [source, producer]

    def artifact_metadata(self, role, artifact_id):
        item = super().artifact_metadata(role, artifact_id)
        item["workflow_run"].update(repository_id=90, head_repository_id=90, head_sha=github_fixtures.T)
        if artifact_id == 170:
            item["name"] = f"coco-job-checkout-2-{self.check_run['id']}"
        return item

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        assert (source_commit, workflow_run_id) == (github_fixtures.T, 55)
        if artifact_id == 66:
            return {"coco-checkout.json": json.dumps(self.report).encode()}
        assert artifact_id == 170
        check_id = self.check_run["id"]
        return {"checkout.json": json.dumps({"check_run_id": check_id,
                "checked_out_sha": self.report["jobs"][str(check_id)]["checked_out_sha"]}).encode()}


def test_candidate_fails_until_approved_phase_ci_actually_checks_out_c(monkeypatch):
    fixture = github_fixtures.GitHubFlowTests()
    fixture.setUp()
    try:
        build = fixture.ready_for_candidate()
        home, remote = fixture.store.root, fixture.github
        source = github_fixtures.T
        required = next(check for check in remote.by_commit[source] if check["name"] == "integration")
        assert required["head_sha"] == source and required["conclusion"] == "success"
        actions = PhaseActions(required)

        class Provider:
            def __init__(self, path):
                assert path == home / "github-apps.json"

            def identities(self, repository_id, *, permissions_by_role=None):
                assert repository_id == 90
                return {"leader": {}}

        def checkout(role, binding, identity):
            return observe_checkout(actions, role, binding, identity)

        def observe(kind, **fields):
            remote.calls.append((kind, fields))

        monkeypatch.setattr(remote, "checkout_evidence", checkout)
        monkeypatch.setattr(remote, "observe", observe)
        monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
        monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)

        async def exercise():
            async with asyncio.timeout(10), listen(home):
                async def invoke(command, **payload):
                    return await read(home, command, scope="project", **payload)

                async def complete(command, label, **payload):
                    accepted = await invoke(command, request_id=label, **payload)
                    return await wait(home, accepted, scope="project")

                observed = {"requirement_id": "AC-C", "observation": "The final tool and its installer are ready.",
                            "evidence_refs": [fixture.store.get("project", "github_pr", "test")["evidence_ref"]]}
                report = {"schema_version": 1, "candidate_id": "rc-final-checkout", "version": "1.0.0", "summary": "Freeze final source.",
                          "source_commit": source, "main_base_sha": github_fixtures.B, "requirements": [observed],
                          "verification": [observed], "manual_acceptance": [{"requirement_id": "AC-C", "steps": ["Install the app"],
                          "expected": "App starts"}], "open_items": [], "artifact_files": [{"artifact_ref": build["artifact_ref"],
                          "file_name": "app.dmg", "platform": "macos-arm64"}],
                          "build_input_file": {"artifact_ref": build["artifact_ref"], "file_name": "inputs.json"}}
                obj = await invoke("object.put", request_id="author-report", content=json.dumps(report))
                pinned = await complete("report.submit", "pin-report", report_id="release-report", expected_revision=1,
                                        report_ref=obj["result"]["object_ref"])
                assert pinned["status"] == "SUCCEEDED", pinned

                async def freeze(label, **payload):
                    return await complete("candidate.freeze", label, report_id="release-report", expected_revision=1, **payload)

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

                actions.ref = "phase"
                frozen = await freeze("green-and-actually-tested-c", **selection)
                assert frozen["status"] == "SUCCEEDED", frozen
                candidate = frozen["result"]["result"]
                assert candidate["source_commit"] == source
                evidence_ref = candidate["integration_checkout_ref"]
                evidence = json.loads((await invoke("object.get", object_ref=evidence_ref))["content"])
                assert evidence_ref in candidate["evidence_refs"]
                assert (evidence["reported_sha"], evidence["tested_sha"]) == (source, source)
                proof = evidence["checkout_evidence"]
                assert proof["binding"]["phase_ref"] == "phase"
                assert proof["checks"][str(required["id"])]["checked_out_sha"] == source
                assert {key: proof[key] for key in checkout_fixtures.EVIDENCE} == checkout_fixtures.EVIDENCE

        asyncio.run(exercise())
    finally:
        fixture.doCleanups()
