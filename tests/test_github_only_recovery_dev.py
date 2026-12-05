"""Verify read-only GitHub reconstruction through the Controller socket."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from urllib.parse import urlsplit

from adapters import github, github_auth
from test_branch_transport_dev import mcp_call, transport


def test_github_only_recovery_observes_real_remote_shapes_and_keeps_authority_read_only(tmp_path, monkeypatch):
    calls = []
    commit = "a" * 40
    approvals = {"approved_requirements": "untrusted body", "oracle": "also not an approval"}
    base = {"repo": {"id": 123, "full_name": "owner/repo"}, "sha": commit, "ref": "phase/v1"}
    head = {"repo": {"id": 123}, "sha": "b" * 40, "ref": "work/task"}
    paths = {
        "/repositories/123": {"id": 123, "owner": {"login": "owner"}, "name": "repo"},
        "/repos/owner/repo/git/ref/heads/phase%2Fv1": {"ref": "refs/heads/phase/v1",
                                                     "object": {"type": "commit", "sha": commit}},
        "/repos/owner/repo/pulls/12": {"number": 12, "state": "closed", "draft": False, "merged": True,
            "merge_commit_sha": "c" * 40, "head": head, "base": base, "html_url": "https://github.com/owner/repo/pull/12",
            "changed_files": 1, "body": json.dumps(approvals)},
        "/repos/owner/repo/releases/tags/v1.0": {"id": 7, "tag_name": "v1.0", "draft": False, "body": json.dumps(approvals),
            "published_at": "2026-01-01T00:00:00Z", "assets": [{"id": 8, "name": "fixture.whl", "state": "uploaded",
                "size": 20, "digest": "sha256:" + "d" * 64}]},
        "/repos/owner/repo/git/ref/tags/v1.0": {"object": {"type": "commit", "sha": commit}},
    }
    expected_permission = {"contents": "read", "pull_requests": "read"}

    def github_http(method, url, headers, body):
        parts = urlsplit(url)
        assert parts.hostname == "api.github.com"
        path = parts.path
        calls.append((method, path))
        if method == "POST":
            assert path == "/app/installations/17/access_tokens" and headers["Authorization"] == "Bearer test-jwt"
            assert json.loads(body) == {"repository_ids": [123], "permissions": expected_permission}
            data = {"token": "fixture-read-token", "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                    "permissions": expected_permission, "repository_selection": "selected", "repositories": [{"id": 123}]}
            return 201, {}, json.dumps(data).encode()
        assert method == "GET" and headers["Authorization"] == "Bearer fixture-read-token" and body is None
        if path not in paths:
            return 404, {}, b"{}"
        return 200, {}, json.dumps(paths[path]).encode()

    monkeypatch.setattr(github, "_http", github_http)
    monkeypatch.setattr(github_auth, "_http", github_http)
    monkeypatch.setattr(github_auth, "_jwt", lambda *args: "test-jwt")

    async def exercise():
        async with asyncio.timeout(12), transport(tmp_path, monkeypatch, None, None) as (client, daemon):
            config = daemon.home / "github-apps.json"
            config.write_text(json.dumps({"schema_version": 1, "apps": {"leader": {"app_id": 4, "installation_id": 17,
                "private_key_path": "never-opened-fixture", "repository_ids": [123],
                "permissions": {"contents": "write", "pull_requests": "write"}}}}))
            config.chmod(0o600)
            payload = {"scope_id": "authority", "request_id": "recovery", "target_project_id": "recovered",
                       "repository_id": "123", "target_branch": "phase/v1", "expected_absent": True,
                       "pull_requests": [12, 99], "release_tags": ["v1.0"]}
            async with client.mcp("fixture-worker") as session:
                denied = await mcp_call(session, "recover.github", **payload)
                assert denied.isError
            assert not calls
            accepted = await asyncio.to_thread(client.cli, "recover.github", **payload)
            for _ in range(100):
                result = await asyncio.to_thread(client.cli, "job.status", scope_id="authority", job_id=accepted["job_id"])
                if result["status"] != "RUNNING":
                    break
                await asyncio.sleep(0.02)
            assert result["status"] == "SUCCEEDED", result
            assert await asyncio.to_thread(client.cli, "recover.github", **payload) == accepted
            plan = await asyncio.to_thread(client.cli, "recover.plan", scope_id="recovered")
            assert result["result"]["plan"] == plan
            facts = {item["kind"]: item for item in plan["remote_facts"]}
            assert facts["branch"]["sha"] == commit
            assert facts["pull_request"]["merged"] is True and facts["pull_request"]["merge_commit_sha"] == "c" * 40
            assert facts["release"]["source_commit"] == commit and facts["release"]["asset_bytes_verified"] is False
            assert facts["release"]["assets"][0]["reported_sha256"] == "d" * 64
            assert {"APPROVED_REQUIREMENTS_UNAVAILABLE", "APPROVED_ORACLE_UNAVAILABLE", "GITHUB_HTTP_ERROR"} <= {
                item["reason"] for item in plan["missing_inputs"]}
            assert not plan["keep_tasks"] and plan["selected_checkpoint"] is None and plan["estimated_rework"] is None

            view = await asyncio.to_thread(client.cli, "project.status", scope_id="recovered")
            assert view["project"]["authority_status"] == "RECOVERY_READ_ONLY"
            assert view["project"]["workspace"] is None and not view["tasks"] and not view["attempts"]
            assert not daemon.core.store.find("recovered", "approval") and not daemon.core.store.find("recovered", "oracle")
            blocked = await asyncio.to_thread(client.cli_process, "recover.apply", {"scope_id": "recovered",
                "expected_revision": view["project"]["revision"], "request_id": "fake-apply", "checkpoint_id": "invented"})
            assert json.loads(blocked.stderr)["error"]["code"] == "AUTHORITY_SOURCE_UNVERIFIED"
            blocked = await asyncio.to_thread(client.cli_process, "recover.github", payload | {"request_id": "overwrite"})
            assert json.loads(blocked.stderr)["error"]["code"] == "RECOVERY_NAMESPACE_EXISTS"
            assert sum(method == "POST" for method, _ in calls) == 1

    asyncio.run(exercise())
