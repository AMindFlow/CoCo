"""Exercise the durable VerificationSet job through the public CLI and MCP."""

import asyncio
from base64 import b64encode
from contextlib import asynccontextmanager
import json
import sys
from threading import Event
from unittest.mock import patch

from controller import git_push, github_runtime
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

    diagnostic = {"reason": "process_exit", "exit_code": 128, "target_porcelain": False}
    process = """
import base64
import os
import sys
value = os.environ["COCO_GIT_PUSH_AUTH_HEADER"].split()[-1]
token = base64.b64decode(value).decode().split(":", 1)[1]
message = f"{token} {value} https://user@storage.invalid/archive?sig=fixture-process-canary"
print(message)
print(message, file=sys.stderr)
raise SystemExit(128)
"""

    def push(*args):
        entered.set()
        assert release.wait(5)
        repo.push(*args)
        with patch.object(git_push, "_git_command", return_value=[sys.executable, "-c", process]):
            return git_push._push_git(*args)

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
                assert unknown["git_push_diagnostic"] == diagnostic
                assert unknown["task_ids"] == ["test", "develop"]
                assert [row["status"] for row in git_fixture.store.db.execute(
                    "SELECT status FROM outbox WHERE scope=? AND kind='pull_request.verification_set'", (fixture.SCOPE,))] == ["UNKNOWN"]

            async with serve(home):
                original = await status(client, launched, {"UNKNOWN"})
                assert original["remote_operation_id"] == unknown["remote_operation_id"]
                assert original["git_push_diagnostic"] == diagnostic
                async with client.mcp("fixture-leader") as leader:
                    ref = f"refs/heads/{repo.branch}"
                    fixture.git(repo.remote, "update-ref", "-d", ref, repo.tested)
                    response = await mcp_call(leader, "verification.reconcile", scope_id=fixture.SCOPE, request_id="missing",
                                              verification_id=unknown["verification_id"])
                    assert not response.isError
                    missing = await status(client, json.loads(response.content[0].text), {"FAILED"})
                    assert missing["error"]["code"] == "OPERATION_UNKNOWN"
                    assert missing["git_push_diagnostic"] == diagnostic
                    assert (await status(client, launched, {"UNKNOWN"}))["status"] == "UNKNOWN"
                    fixture.git(repo.remote, "update-ref", ref, repo.tested)
                    response = await mcp_call(leader, "verification.reconcile", scope_id=fixture.SCOPE, request_id="reconcile",
                                              verification_id=unknown["verification_id"])
                    assert not response.isError
                    reconciliation = json.loads(response.content[0].text)
                reconciled = await status(client, reconciliation, {"SUCCEEDED"})
                original = await status(client, launched, {"SUCCEEDED"})
                prepared = original["result"]["result"]
                assert prepared == reconciled["result"]["result"]
                assert prepared["push_evidence"] == "reconciled_remote_head"
                assert (await status(client, launched, {"SUCCEEDED"}))["git_push_diagnostic"] == diagnostic
                assert len(repo.push_pins) == 1

                observation = await asyncio.to_thread(client.cli, "verification.observe", scope_id=fixture.SCOPE, request_id="ci",
                    verification_id=prepared["verification_id"], expected_revision=prepared["revision"], **fixture.SELECTION)
                passed = await status(client, observation, {"SUCCEEDED"})
                assert passed["result"]["result"]["state"] == "PASS"
                invalid = await asyncio.to_thread(client.cli, "verification.prepare", **{**payload, "request_id": "stale", "expected_revision": 2})
                failed = await status(client, invalid, {"FAILED"})
                assert failed["error"]["code"] == "STATE_CONFLICT"
                assert len(repo.push_pins) == 1
                assert credentials_requested[:4] == [
                    {"integrate": {"contents": "write", "pull_requests": "read"}},
                    {"integrate": {"contents": "read", "pull_requests": "read"}},
                    {"integrate": {"contents": "read", "pull_requests": "read"}},
                    {"integrate": {"contents": "read", "pull_requests": "read", "actions": "read", "checks": "read"}},
                ]
                db = git_fixture.store.db
                (retained,) = db.execute("SELECT json_extract(data,'$.git_push_diagnostic') FROM outbox WHERE id=?",
                                         (unknown["remote_operation_id"],)).fetchone()
                assert json.loads(retained) == diagnostic
                event = db.execute("SELECT data FROM events WHERE kind='job.completed' AND json_extract(data,'$.job_id')=?"
                                   " AND json_extract(data,'$.status')='UNKNOWN'", (unknown["job_id"],)).fetchone()
                assert json.loads(event["data"])["git_push_diagnostic"] == diagnostic
                persisted = "\n".join(db.iterdump())
                token = "fixture-installation-token"
                basic = b64encode(f"x-access-token:{token}".encode()).decode()
                assert all(value not in persisted for value in (token, basic, "fixture-process-canary", "user@storage.invalid"))

    try:
        asyncio.run(exercise())
    finally:
        git_fixture.doCleanups()
