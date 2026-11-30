"""Require current checkout evidence at the public PR and Review gates."""

import asyncio
import json
from urllib.parse import urlsplit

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

        def observe(kind, **fields):
            remote.calls.append((kind, fields))

        def review_transport(method, url, headers, body):
            assert headers["Authorization"] == "Bearer fixture-develop-token"
            path = urlsplit(url).path
            suffix = path.removeprefix("/repos/owner/repo")
            assert suffix != path
            if method == "POST":
                assert suffix == "/issues/1/comments"
                requested.append(json.loads(body)["body"])
                return 201, {}, b'{"id":701,"performed_via_github_app":{"id":42}}'
            assert method == "GET"
            facts = {
                "": {"id": 90},
                "/issues/1/comments": [],
                "/pulls/1": {"state": "open", "head": {"sha": head}, "base": {"sha": pull["base_sha"]},
                             "merge_commit_sha": tested, "url": pull["url"]},
                f"/git/commits/{tested}": {"parents": [{"sha": pull["base_sha"]}, {"sha": head}]},
                f"/commits/{head}/check-runs": {"check_runs": [{**item, "app": {"id": item["app_id"]}}
                                                             for item in remote.by_commit[head]]},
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
        monkeypatch.setattr(remote, "ensure_review_request", adapter.ensure_review_request)
        monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
        monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
        project = fixture.store.get("project", "project", "project")
        project["policy"]["github"]["pre_review_context"] = "test_merge"
        fixture.store.put("project", "project", "project", project, project["revision"])

        async def exercise():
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

                    good = await run("pr.refresh", "verified-test-merge", pr["revision"], **evidence(85))
                    assert good["status"] == "SUCCEEDED"
                    pr = good["result"]["result"]
                    assert pr["ci"]["status"] == "PASS", pr["ci"]
                    assert (pr["ci"]["reported_sha"], pr["ci"]["tested_sha"]) == (head, tested)
                    remote.by_commit[head] = [{**item, "id": item["id"] + 1000} for item in current_checks]
                    stale = await run("review.request", "new-check-old-proof", pr["revision"])
                    assert stale["error"]["code"] == "CI_CHECKOUT_UNVERIFIED" and requested == []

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
