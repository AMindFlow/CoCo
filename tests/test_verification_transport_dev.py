"""Exercise the durable VerificationSet job through the public CLI and MCP."""

import asyncio
from contextlib import asynccontextmanager
import json
from threading import Event

from controller import github_runtime
from controller.daemon import Daemon
from controller.verification import VerificationFlow
from test_branch_transport_dev import mcp_call
from test_transport_contract import LocalDelivery
import test_verification_dev as fixture


@asynccontextmanager
async def serve(home):
    daemon = Daemon(home)
    bindings = json.loads(daemon.credentials.read_text())
    bindings["fixture-leader"] = {"identity": "leader", "role": "leader", "project_id": fixture.SCOPE}
    bindings["fixture-worker"] = {"identity": "tester", "role": "test", "project_id": fixture.SCOPE,
                                  "task_id": "test", "delegated": True}
    daemon.credentials.write_text(json.dumps(bindings))
    socket = await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock")
    try:
        async with socket:
            yield daemon
    finally:
        await asyncio.gather(*daemon.jobs.running)
        daemon.core.close()
        daemon.lock.close()


async def status(client, receipt, expected):
    while True:
        job = await asyncio.to_thread(client.cli, "job.status", scope_id=fixture.SCOPE, job_id=receipt["job_id"])
        if job["status"] in expected:
            return job
        await asyncio.sleep(0.025)


def test_verification_ref_restarts_and_reconciles_through_public_jobs(tmp_path, monkeypatch):
    git_fixture = fixture.VerificationTests()
    git_fixture.setUp()
    repo = git_fixture.repo
    repo.lost_response = True
    home = git_fixture.store.root
    release = Event()
    entered = Event()
    credentials_requested = []

    class AppProvider:
        def __init__(self, config):
            assert config == home / "github-apps.json"

        def identities(self, repository_id, *, permissions_by_role):
            assert repository_id == 70
            credentials_requested.append(permissions_by_role)
            return {"integrate": {"fixture": True}}

    def push(*args):
        entered.set()
        assert release.wait(5)
        return repo.push(*args)

    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", AppProvider)
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: repo)
    monkeypatch.setattr(github_runtime, "VerificationFlow", lambda store, adapter: VerificationFlow(store, adapter, push_git=push))
    client = LocalDelivery(home, tmp_path, None)

    async def exercise():
        async with asyncio.timeout(15):
            payload = {"scope_id": fixture.SCOPE, "request_id": "prepare-once", "expected_revision": 1,
                       "test_task_id": "test", "develop_task_id": "develop"}
            async with serve(home):
                async with client.mcp("fixture-worker") as worker:
                    assert (await mcp_call(worker, "verification.prepare", **payload)).isError
                denied = await asyncio.to_thread(client.cli_process, "verification.prepare", {**payload, "role": "integrate"})
                assert json.loads(denied.stderr)["error"]["code"] == "INPUT_INVALID"
                launched = await asyncio.to_thread(client.cli, "verification.prepare", **payload)
                try:
                    assert await asyncio.to_thread(entered.wait, 2)
                    assert (await status(client, launched, {"RUNNING"}))["status"] == "RUNNING"
                    assert await asyncio.to_thread(client.cli, "verification.prepare", **payload) == launched
                finally:
                    release.set()
                unknown = await status(client, launched, {"UNKNOWN"})
                assert unknown["error"]["code"] == "OPERATION_UNKNOWN"
                assert unknown["error"]["verification_id"] == unknown["verification_id"]
                assert [row["status"] for row in git_fixture.store.db.execute(
                    "SELECT status FROM outbox WHERE scope=? AND kind='pull_request.verification_set'", (fixture.SCOPE,))] == ["UNKNOWN"]

            async with serve(home):
                assert (await status(client, launched, {"UNKNOWN"}))["remote_operation_id"] == unknown["remote_operation_id"]
                async with client.mcp("fixture-leader") as leader:
                    response = await mcp_call(leader, "verification.reconcile", scope_id=fixture.SCOPE, request_id="reconcile",
                                              verification_id=unknown["verification_id"])
                    assert not response.isError
                    reconciliation = json.loads(response.content[0].text)
                reconciled = await status(client, reconciliation, {"SUCCEEDED"})
                original = await status(client, launched, {"SUCCEEDED"})
                prepared = original["result"]["result"]
                assert prepared == reconciled["result"]["result"]
                assert prepared["push_evidence"] == "reconciled_remote_head"
                assert len(repo.push_pins) == 1

                observation = await asyncio.to_thread(client.cli, "verification.observe", scope_id=fixture.SCOPE, request_id="ci",
                    verification_id=prepared["verification_id"], expected_revision=prepared["revision"], **fixture.SELECTION)
                passed = await status(client, observation, {"SUCCEEDED"})
                assert passed["result"]["result"]["state"] == "PASS"
                invalid = await asyncio.to_thread(client.cli, "verification.prepare", **{**payload, "request_id": "stale", "expected_revision": 2})
                failed = await status(client, invalid, {"FAILED"})
                assert failed["error"]["code"] == "STATE_CONFLICT"
                assert len(repo.push_pins) == 1
                assert credentials_requested[:3] == [
                    {"integrate": {"contents": "write", "pull_requests": "read"}},
                    {"integrate": {"contents": "read", "pull_requests": "read"}},
                    {"integrate": {"contents": "read", "pull_requests": "read", "actions": "read", "checks": "read"}},
                ]

    try:
        asyncio.run(exercise())
    finally:
        git_fixture.doCleanups()
