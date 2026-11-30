"""Require current checkout evidence at the public PR and Review gates."""

import asyncio
from hashlib import sha256
from io import BytesIO
import json
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile, ZipInfo

from adapters.github import GitHubAdapter
from controller import github_runtime
from controller.daemon import Daemon
import test_github_flow_dev as github_fixtures
from test_serial_integration_contract import read, wait


def test_review_rechecks_exact_checkout_evidence_after_successful_checks_are_replaced(monkeypatch):
    fixture = github_fixtures.GitHubFlowTests()
    fixture.setUp()
    try:
        original = fixture.open_pr("dev")
        home, remote = fixture.store.root, fixture.github
        pull = remote.pull_request("develop", original["number"])
        head, tested = pull["head_sha"], pull["merge_commit_sha"]
        current_checks = remote.by_commit[head]
        assert head != tested and current_checks and all(check["conclusion"] == "success" for check in current_checks)
        requested = []
        artifacts = {}
        collector_conclusion = "success"
        workflow = github_fixtures.CHECKOUT_POLICY
        current_check_id = current_checks[0]["id"]
        collector_id = 4099

        def save_artifact(artifact_id, name, created, filename, data):
            directory = BytesIO()
            with ZipFile(directory, "w") as archive:
                archive.writestr(ZipInfo(filename), json.dumps(data))
            body = directory.getvalue()
            metadata = {"id": artifact_id, "name": name, "created_at": created, "expired": False,
                        "digest": "sha256:" + sha256(body).hexdigest(), "workflow_run": {
                            "id": 170, "head_sha": head, "repository_id": 90, "head_repository_id": 90}}
            artifacts[artifact_id] = (metadata, body)
            return metadata

        def save_checkout(aggregate_id, check_id, fragment_id, fragment_created):
            fragment = save_artifact(fragment_id, f"coco-job-checkout-1-{check_id}", fragment_created, "checkout.json",
                                     {"check_run_id": check_id, "checked_out_sha": tested})
            save_artifact(aggregate_id, f"coco-checkout-1-{collector_id}", "2026-11-30T00:01:15Z", "coco-checkout.json", {
                "schema_version": 2, "workflow_run_id": 170, "run_attempt": 1, "producer_check_run_id": collector_id,
                "jobs": {str(check_id): {"checked_out_sha": tested, "artifact_id": fragment_id,
                                         "artifact_digest": fragment["digest"]}},
            })

        save_checkout(85, current_check_id, 9001, "2026-11-30T00:00:10Z")
        save_checkout(87, current_check_id, 9002, "2026-11-30T00:00:20Z")
        assert artifacts[9001][1] == artifacts[9002][1]

        def observe(kind, **fields):
            remote.calls.append((kind, fields))

        def review_transport(method, url, headers, body):
            assert headers["Authorization"] == "Bearer fixture-develop-token"
            target = urlsplit(url)
            suffix = target.path.removeprefix("/repos/owner/repo")
            assert suffix != target.path
            if method == "POST":
                assert suffix == "/issues/1/comments"
                requested.append(json.loads(body)["body"])
                return 201, {}, b'{"id":701,"performed_via_github_app":{"id":42}}'
            assert method == "GET"
            if suffix == f"/contents/{workflow['workflow_path']}":
                assert parse_qs(target.query)["ref"][0] in {pull["base_sha"], head, tested}
                entry = {"type": "file", "path": workflow["workflow_path"], "sha": workflow["workflow_blob"]}
                return 200, {}, json.dumps(entry).encode()
            if suffix.startswith("/actions/artifacts/"):
                artifact = artifacts[int(suffix.split("/")[3])]
                return 200, {}, artifact[1] if suffix.endswith("/zip") else json.dumps(artifact[0]).encode()

            check_id = remote.by_commit[head][0]["id"]
            check_url = "https://api.github.com/repos/owner/repo/check-runs"
            facts = {
                "": {"id": 90},
                "/issues/1/comments": [],
                "/pulls/1": {"state": "open", "head": {"sha": head}, "base": {"sha": pull["base_sha"]},
                             "merge_commit_sha": tested, "url": pull["url"]},
                f"/git/commits/{tested}": {"parents": [{"sha": pull["base_sha"]}, {"sha": head}]},
                f"/commits/{head}/check-runs": {"check_runs": [{**item, "app": {"id": item["app_id"]}}
                                                             for item in remote.by_commit[head]]},
                "/actions/runs/170/attempts/1": {
                    "id": 170, "run_attempt": 1, "status": "completed", "head_sha": head,
                    "event": "pull_request", "pull_requests": [{"number": 1}], "repository": {"id": 90},
                    "head_repository": {"id": 90}, "workflow_id": workflow["workflow_id"],
                    "path": workflow["workflow_path"] + "@refs/pull/1/merge",
                    "run_started_at": "2026-11-30T00:00:00Z", "updated_at": "2026-11-30T00:02:00Z",
                },
                "/actions/runs/170/attempts/1/jobs": {"jobs": [
                    {"id": 12, "run_id": 170, "head_sha": head, "name": current_checks[0]["name"],
                     "status": "completed", "started_at": "2026-11-30T00:00:03Z", "completed_at": "2026-11-30T00:00:50Z",
                     "check_run_url": f"{check_url}/{check_id}", "steps": [{
                         "name": workflow["untrusted_step"], "started_at": "2026-11-30T00:00:20Z", "conclusion": "success"}]},
                    {"id": 13, "run_id": 170, "head_sha": head, "name": workflow["producer_job"],
                     "status": "completed", "conclusion": collector_conclusion, "started_at": "2026-11-30T00:01:00Z",
                     "completed_at": "2026-11-30T00:01:30Z", "check_run_url": f"{check_url}/{collector_id}"},
                ]},
            }
            return 200, {}, json.dumps(facts[suffix]).encode()

        adapter = GitHubAdapter("owner", "repo", transport=review_transport, identities={"develop": {
            "app_id": 42, "installation_id": 404, "token_ref": "fixture-develop-ref",
        }}, token_provider=lambda ref: "fixture-develop-token")

        class Provider:
            def __init__(self, path):
                assert path == home / "github-apps.json"

            def identities(self, repository_id, *, permissions_by_role=None):
                assert repository_id == 90
                return {"develop": {}, "leader": {}}

        monkeypatch.setattr(remote, "observe", observe)
        monkeypatch.setattr(remote, "checkout_evidence", adapter.checkout_evidence)
        monkeypatch.setattr(remote, "ensure_review_request", adapter.ensure_review_request)
        monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
        monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
        project = fixture.store.get("project", "project", "project")
        project["policy"]["github"]["pre_review_context"] = "test_merge"
        fixture.store.put("project", "project", "project", project, project["revision"])

        async def exercise():
            nonlocal collector_conclusion
            daemon = Daemon(home)
            try:
                async with asyncio.timeout(15), await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock"):
                    async def run(command, label, revision, **payload):
                        accepted = await read(home, command, scope="project", task_id="dev", request_id=label,
                                              expected_revision=revision, **payload)
                        return await wait(home, accepted, scope="project")

                    missing = await run("pr.refresh", "without-evidence", original["revision"])
                    assert missing["status"] == "SUCCEEDED"
                    pr = missing["result"]["result"]
                    assert (pr["ci"]["status"], pr["ci"]["code"]) == ("BLOCKED", "CI_CHECKOUT_UNVERIFIED")
                    gated = await run("review.request", "without-proof-review", pr["revision"])
                    assert gated["error"]["code"] == "CI_CHECKS_NOT_PASSED" and requested == []

                    def evidence(artifact_id):
                        return {"checkout_evidence": {"workflow_run_id": 170, "run_attempt": 1, "artifact_id": artifact_id}}

                    late = await run("pr.refresh", "replacement-with-identical-bytes", pr["revision"], **evidence(87))
                    assert late["status"] == "SUCCEEDED"
                    pr = late["result"]["result"]
                    assert (pr["ci"]["status"], pr["ci"]["code"]) == ("BLOCKED", "CI_CHECKOUT_UNVERIFIED")
                    assert "tested_sha" not in pr["ci"]

                    collector_conclusion = "failure"
                    failed_collector = await run("pr.refresh", "failed-collector", pr["revision"], **evidence(85))
                    assert failed_collector["status"] == "SUCCEEDED"
                    pr = failed_collector["result"]["result"]
                    assert (pr["ci"]["status"], pr["ci"]["code"]) == ("BLOCKED", "CI_CHECKOUT_UNVERIFIED")
                    collector_conclusion = "success"

                    good = await run("pr.refresh", "verified-test-merge", pr["revision"], **evidence(85))
                    assert good["status"] == "SUCCEEDED"
                    pr = good["result"]["result"]
                    assert pr["ci"]["status"] == "PASS", pr["ci"]
                    assert (pr["ci"]["reported_sha"], pr["ci"]["tested_sha"]) == (head, tested)
                    assert pr["ci"]["checkout_evidence"]["checks"][str(current_check_id)]["artifact_id"] == 9001
                    remote.by_commit[head] = [{**item, "id": item["id"] + 1000} for item in current_checks]
                    stale = await run("review.request", "new-check-old-proof", pr["revision"])
                    assert stale["error"]["code"] == "CI_CHECKOUT_UNVERIFIED" and requested == []

                    save_checkout(86, current_check_id + 1000, 9003, "2026-11-30T00:00:10Z")
                    current = await run("pr.refresh", "updated-proof", pr["revision"], **evidence(86))
                    assert current["status"] == "SUCCEEDED"
                    pr = current["result"]["result"]
                    assert (pr["ci"]["status"], pr["ci"]["reported_sha"], pr["ci"]["tested_sha"]) == ("PASS", head, tested)
                    review = await run("review.request", "with-current-proof", pr["revision"])
                    assert review["status"] == "SUCCEEDED"
                    assert len(requested) == 1 and requested[0].startswith("@codex review\n")
            finally:
                await asyncio.gather(*daemon.jobs.running)
                daemon.core.close()
                daemon.lock.close()

        asyncio.run(exercise())
    finally:
        fixture.doCleanups()
