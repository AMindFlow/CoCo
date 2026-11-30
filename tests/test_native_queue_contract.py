"""Exercise native queue Jobs with a real daemon and Git history."""

import asyncio

import pytest

from controller import github_runtime
from controller.daemon import Daemon
from controller.errors import DeliveryError
import test_merge_queue_dev as queue_fixtures
from test_serial_integration_contract import read, wait


def test_native_queue_receipts_are_read_only_and_close_the_linked_job(monkeypatch):
    fixture = queue_fixtures.MergeQueueTests()
    fixture.setUp()
    home, remote = fixture.store.root, fixture.remote
    fixture.fixture.seed("other")
    donor = fixture.store.get("p", "project", "p")
    other = fixture.store.get("other", "project", "other")
    fixture.store.put("other", "project", "other", {**other, "policy": donor["policy"]}, other["revision"])
    monkeypatch.setattr(remote, "outside", lambda: None)

    class Provider:
        def __init__(self, path):
            assert path == home / "github-apps.json"

        def identities(self, repository_id, *, permissions_by_role=None):
            assert repository_id == 34
            return {"integrate": {"app_id": 42, "installation_id": 404}}

    receipts_read = []
    observe_receipt = remote.native_enqueue_status

    def record_receipt(number, request_uuid, head_sha):
        receipts_read.append((number, request_uuid, head_sha))
        return observe_receipt(number, request_uuid, head_sha)

    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
    monkeypatch.setattr(remote, "native_enqueue_status", record_receipt)

    async def exercise():
        daemon = Daemon(home)
        try:
            async with asyncio.timeout(15), await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock"):
                async def submit(command, label, *, scope="p", **kwargs):
                    return await read(home, command, scope=scope, request_id=label, **kwargs)

                start = await submit("merge_queue.start", "start", task_id="dev", expected_revision=1)
                job = await wait(home, start)
                assert job["status"] == "SUCCEEDED"
                operation = job["result"]["result"]
                assert operation["state"] == "HEAD_VERIFIED"
                operation_id = operation["operation_id"]
                assert operation["head_gate"]["head_sha"] == fixture.fixture.head
                assert operation["head_gate"]["name"] == "CoCo phase gate [refs/heads/phase/current]"

                write = {"operation_id": operation_id, "expected_revision": operation["revision"]}
                remote.async_result = "pending"
                accepted = await submit("merge_queue.advance", "enqueue", **write)
                pending = await wait(home, accepted)
                assert pending["status"] == "SUCCEEDED"
                observed = pending["result"]["result"]
                assert observed["pending_step"] == "enqueue"
                assert observed["enqueue_request"] == {"status": "pending", "request_uuid": queue_fixtures.REQUEST_UUID}
                assert await submit("merge_queue.advance", "enqueue", **write) == accepted
                assert remote.writes == [("check", fixture.fixture.head), ("enqueue", fixture.fixture.head)]

                contender = await submit("merge_queue.start", "other-project", scope="other", task_id="dev",
                                         expected_revision=1)
                blocked = await wait(home, contender, scope="other")
                assert blocked["status"] == "FAILED" and blocked["error"]["code"] == "GITHUB_TARGET_BUSY"
                see_pending = await submit("merge_queue.reconcile", "observe-pending", operation_id=operation_id)
                observed = await wait(home, see_pending)
                assert observed["status"] == "FAILED" and observed["error"]["code"] == "OPERATION_UNKNOWN"

                remote.async_result = "enqueued"
                entry = await submit("merge_queue.reconcile", "observe-entry", operation_id=operation_id)
                queued = await wait(home, entry)
                assert queued["status"] == "SUCCEEDED"
                assert queued["result"]["result"]["state"] == "QUEUED"
                assert receipts_read == [(1, queue_fixtures.REQUEST_UUID, fixture.fixture.head)] * 2
                assert (await read(home, "task.get", task_id="dev"))["state"] == "OUTPUT_READY"

                next_revision = queued["result"]["result"]["revision"]
                with pytest.raises(DeliveryError) as no_receipt:
                    await submit("merge_queue.advance", "group-without-checkout-receipt", operation_id=operation_id,
                                 expected_revision=next_revision, workflow_run_id=101, run_attempt=1)
                assert no_receipt.value.code == "INPUT_INVALID"
                remote.lost_step = "check"
                group = await submit("merge_queue.advance", "publish-group-check", operation_id=operation_id,
                                     expected_revision=next_revision, workflow_run_id=101, run_attempt=1, artifact_id=77)
                unknown = await wait(home, group)
                assert unknown["status"] == "UNKNOWN"
                assert unknown["error"]["remote_operation_id"] == operation_id
                assert (await read(home, "task.get", task_id="dev"))["state"] == "OUTPUT_READY"

                adopted = await submit("merge_queue.reconcile", "observe-group-check", operation_id=operation_id)
                check = await wait(home, adopted)
                assert check["status"] == "SUCCEEDED"
                assert check["result"]["result"]["state"] == "GROUP_VERIFIED"
                assert (await wait(home, group))["result"] == check["result"]
                proof = check["result"]["result"]["group"]
                assert (proof["base_sha"], proof["head_sha"], proof["tested_sha"]) == (
                    fixture.fixture.base, fixture.fixture.head, fixture.fixture.tested,
                )
                assert proof["gate_receipt"]["head_sha"] == fixture.fixture.tested
                assert (await read(home, "task.get", task_id="dev"))["state"] == "OUTPUT_READY"

                merged = await submit("merge_queue.reconcile", "observe-final-merge", operation_id=operation_id)
                done = await wait(home, merged)
                assert done["status"] == "SUCCEEDED"
                assert done["result"]["result"]["merge_commit"] == fixture.fixture.merge
                assert (await read(home, "task.get", task_id="dev"))["state"] == "DONE"
                assert remote.writes == [
                    ("check", fixture.fixture.head), ("enqueue", fixture.fixture.head), ("check", fixture.fixture.tested),
                ]
                final = {row["id"]: row["status"] for row in fixture.store.db.execute(
                    "SELECT id,status FROM outbox WHERE scope='p'"
                )}
                assert final[operation_id] == final[group["job_id"]] == final[merged["job_id"]] == "CONFIRMED"
        finally:
            await asyncio.gather(*daemon.jobs.running)
            daemon.core.close()
            daemon.lock.close()

    try:
        asyncio.run(exercise())
    finally:
        fixture.doCleanups()
