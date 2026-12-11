"""Track native MQ work without reissuing unknown GitHub mutations."""

import asyncio
import json
from threading import Event

import pytest

from controller import github_runtime, merge_queue
from controller.core import Controller
from controller.errors import DeliveryError
from controller.github_flow import _write_transaction
from controller.jobs import Jobs
from controller.storage import Store, canonical
from test_branch_transport_dev import job, mcp_call, transport
from test_transport_contract import issue_leader_credential


def test_native_queue_jobs_remain_async_and_reconcile_linked_unknown_write(tmp_path, monkeypatch):
    preflight = Event()
    release = Event()
    calls = []
    remote_operation = "fixture-queue-operation"

    def queue_work(home, command, payload, caller):
        calls.append(command)
        store = Store(home)
        scope = payload["scope_id"]
        try:
            if command == "merge_queue.start":
                preflight.set()
                if not release.wait(5):
                    raise AssertionError("The caller did not receive a job while preflight was pending")
                with _write_transaction(store):
                    store.put(scope, "merge_queue", remote_operation, {"operation_id": remote_operation,
                              "task_id": payload["task_id"], "state": "PREPARED", "pending": {"step": "head"},
                              "events_cursor": 0, "protection": {"gate": "fixture-queue-gate"}}, None)
                    store.db.execute("INSERT INTO commands VALUES(?,?,?,?)", (caller.identity,
                        "github-flow:" + payload["request_id"], "inner-fingerprint",
                        canonical({"operation_id": remote_operation})))
                raise DeliveryError("OPERATION_UNKNOWN", "Native result has yet to be observed")
            if command == "merge_queue.advance":
                raise DeliveryError("STATE_CONFLICT", "Queue operation revision changed before dispatch")
            assert command == "merge_queue.reconcile"
            with _write_transaction(store):
                previous = store.get(scope, "merge_queue", remote_operation)
                updated = store.put(scope, "merge_queue", remote_operation, {**previous, "state": "HEAD_VERIFIED",
                                    "pending": None}, previous["revision"])
            return merge_queue.queue_response(updated)
        finally:
            store.close()

    monkeypatch.setattr(github_runtime, "run_github", queue_work)

    async def exercise():
        async with asyncio.timeout(12), transport(tmp_path, monkeypatch, None, None) as (client, _):
            start = {"scope_id": "alpha", "task_id": "tests", "request_id": "queue-start", "expected_revision": 1}
            async with client.mcp("fixture-worker") as session:
                assert (await mcp_call(session, "merge_queue.start", **start)).isError
            accepted = await asyncio.to_thread(client.cli, "merge_queue.start", **start)
            try:
                assert await asyncio.to_thread(preflight.wait, 1)
                running = await asyncio.to_thread(client.cli, "job.status", scope_id="alpha", job_id=accepted["job_id"])
                assert running["status"] == "RUNNING"
                assert await asyncio.to_thread(client.cli, "merge_queue.start", **start) == accepted
            finally:
                release.set()
            unknown = await job(client, accepted["job_id"], {"UNKNOWN"})
            assert unknown["error"]["remote_operation_id"] == remote_operation
            assert unknown["error"]["operation_id"] == accepted["job_id"]

            leader = await asyncio.to_thread(issue_leader_credential, client, "alpha")
            async with client.mcp(leader) as session:
                response = await mcp_call(session, "merge_queue.reconcile", scope_id="alpha",
                                          request_id="queue-read", operation_id=remote_operation)
                assert not response.isError
                receipt = json.loads(response.content[0].text)
            observed = await job(client, receipt["job_id"], {"SUCCEEDED"})
            confirmed = await job(client, accepted["job_id"], {"SUCCEEDED"})
            assert confirmed["result"] == observed["result"]
            assert confirmed["result"]["result"]["state"] == "HEAD_VERIFIED"

            stale = await asyncio.to_thread(client.cli, "merge_queue.advance", scope_id="alpha",
                                            request_id="queue-stale", operation_id=remote_operation, expected_revision=1)
            assert (await job(client, stale["job_id"], {"FAILED"}))["error"]["code"] == "STATE_CONFLICT"
            assert calls == ["merge_queue.start", "merge_queue.reconcile", "merge_queue.advance"]

    asyncio.run(exercise())


@pytest.mark.parametrize(("inner_state", "expected"), [
    (None, "FAILED"), ("pending", "UNKNOWN"), ("confirmed", "SUCCEEDED"),
])
def test_queue_restart_projects_only_durable_inner_outcome(tmp_path, inner_state, expected):
    core = Controller(tmp_path)
    store = core.store
    try:
        job_id = "fixture-outer-job"
        operation = "fixture-inner-operation"
        store.put("alpha", "job", job_id, {"job_id": job_id, "command": "merge_queue.start", "status": "RUNNING",
                  "caller_identity": "leader", "request_id": "queued-before-restart"}, None)
        store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (job_id, "alpha", "merge_queue.start", "PREPARED", "{}"))
        if inner_state:
            pending = {"step": "head"} if inner_state == "pending" else None
            store.put("alpha", "merge_queue", operation, {"operation_id": operation, "state": "HEAD_VERIFIED",
                      "pending": pending, "events_cursor": 0, "protection": {"gate": "fixture-queue-gate"}}, None)
            store.db.execute("INSERT INTO commands VALUES(?,?,?,?)", ("leader", "github-flow:queued-before-restart",
                             "fixture-digest", canonical({"operation_id": operation})))
        Jobs(core)
        recovered = store.get("alpha", "job", job_id)
        assert recovered["status"] == expected
        if inner_state:
            assert recovered["remote_operation_id"] == operation
        if inner_state == "confirmed":
            assert recovered["result"]["result"]["state"] == "HEAD_VERIFIED"
    finally:
        core.close()
