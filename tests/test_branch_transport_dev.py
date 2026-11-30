"""CLI and MCP checks for asynchronous branch operations."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import ModuleType

from controller.daemon import Daemon
from controller.errors import DeliveryError
from test_transport_contract import LocalDelivery, register_project


@asynccontextmanager
async def transport(tmp_path, monkeypatch, push, reconcile):
    backend = ModuleType("controller.git_push")
    backend.run_branch_push = push
    backend.run_branch_push_reconcile = reconcile
    def validate(payload, *, reconcile):
        if "token" in payload:
            raise DeliveryError("INPUT_INVALID", "Unexpected branch payload field")
    backend.validate_branch_payload = validate
    monkeypatch.setitem(sys.modules, backend.__name__, backend)
    with TemporaryDirectory(prefix="cc-bt-") as directory:
        home = Path(directory)
        daemon = Daemon(home)
        bindings = json.loads(daemon.credentials.read_text())
        bindings["fixture-worker"] = {"identity": "fixture-worker", "role": "test", "project_id": "alpha",
                                      "task_id": "tests", "delegated": True}
        daemon.credentials.write_text(json.dumps(bindings))
        client = LocalDelivery(home, tmp_path, None)
        socket = await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock")
        try:
            async with socket:
                for scope in ("alpha", "beta"):
                    await asyncio.to_thread(register_project, client, scope)
                    baseline = await asyncio.to_thread(client.cli, "baseline.confirm", scope_id=scope,
                        expected_revision=0, request_id=f"confirm-{scope}", baseline={"requirements": ["fixture"]},
                        raw_message="Approve the fixture", actor_id="test")
                    tasks = [{"task_id": task_id, "role": "test", "kind": "change", "goal": f"Change {task_id}",
                              "owned_paths": [path], "dependencies": []}
                             for task_id, path in (("tests", "tests/"), ("other", "other/"))]
                    await asyncio.to_thread(client.cli, "plan.commit", scope_id=scope, expected_revision=0,
                        baseline_ref=baseline["result"]["baseline_ref"], request_id=f"plan-{scope}", tasks=tasks)
                yield client, daemon
        finally:
            await asyncio.gather(*daemon.jobs.running)
            daemon.core.close()
            daemon.lock.close()


async def mcp_call(session, command, **payload):
    return await session.call_tool("delivery_command", {"command": command, "payload": payload})


async def job(client, job_id, terminal):
    while True:
        observed = await asyncio.to_thread(client.cli, "job.status", scope_id="alpha", job_id=job_id)
        if observed["status"] in terminal:
            return observed
        await asyncio.sleep(0.025)


def test_unknown_cli_push_reconciles_once_without_repeating_the_write(tmp_path, monkeypatch):
    release = Event()
    calls = []

    def push(home, payload, caller):
        calls.append(("push", payload["request_id"], caller.identity))
        if not release.wait(5):
            raise AssertionError("test did not release the push")
        raise DeliveryError("OPERATION_UNKNOWN", "Response lost")

    def reconcile(home, payload, caller):
        calls.append(("reconcile", payload["original_request_id"], caller.identity))
        if payload["request_id"] == "observe-offline":
            raise DeliveryError("OPERATION_UNKNOWN", "Remote reads unavailable")
        result = {"original_caller_identity": caller.identity, "original_request_id": payload["original_request_id"],
                  "head_sha": "a" * 40, "task_id": payload["task_id"]}
        return {"accepted": True, "result": result}

    async def exercise():
        async with asyncio.timeout(12), transport(tmp_path, monkeypatch, push, reconcile) as (client, daemon):
            original = {"scope_id": "alpha", "task_id": "tests", "request_id": "push-1", "expected_revision": 1}
            read = {"scope_id": "alpha", "task_id": "tests", "original_request_id": "push-1"}
            rejected = await asyncio.to_thread(client.cli_process, "branch.push", {**original, "token": "fixture"})
            assert json.loads(rejected.stderr)["error"]["code"] == "INPUT_INVALID"
            held = await asyncio.to_thread(client.cli, "branch.push", **original)
            try:
                duplicate = await asyncio.to_thread(client.cli, "branch.push", **original)
                assert duplicate == held
                getting_ahead = await asyncio.to_thread(client.cli_process, "branch.push.reconcile",
                                                       {**read, "request_id": "observe-too-early"})
                assert json.loads(getting_ahead.stderr)["error"]["code"] == "STATE_CONFLICT"
            finally:
                release.set()
            assert (await job(client, held["job_id"], {"UNKNOWN"}))["error"]["code"] == "OPERATION_UNKNOWN"

            offline = await asyncio.to_thread(client.cli, "branch.push.reconcile", **read, request_id="observe-offline")
            assert (await job(client, offline["job_id"], {"FAILED"}))["error"]["code"] == "OPERATION_UNKNOWN"
            assert (await job(client, held["job_id"], {"UNKNOWN"}))["status"] == "UNKNOWN"

            operator = next(iter(json.loads(daemon.credentials.read_text())))
            async with client.mcp(operator) as session:
                response = await mcp_call(session, "branch.push.reconcile", **read, request_id="observe-online")
                assert not response.isError
                confirmed = json.loads(response.content[0].text)
            result = await job(client, confirmed["job_id"], {"SUCCEEDED"})
            assert (await job(client, held["job_id"], {"SUCCEEDED"}))["result"] == result["result"]
            assert calls == [("push", "push-1", "local-operator"), ("reconcile", "push-1", "local-operator"),
                             ("reconcile", "push-1", "local-operator")]
            statuses = {row["id"]: row["status"] for row in daemon.core.store.db.execute(
                "SELECT id,status FROM outbox WHERE scope=? AND kind LIKE 'branch.push%'", ("alpha",))}
            assert statuses == {held["job_id"]: "CONFIRMED", offline["job_id"]: "REJECTED",
                                confirmed["job_id"]: "CONFIRMED"}

    asyncio.run(exercise())


def test_worker_branch_transport_is_scoped_and_fenced(tmp_path, monkeypatch):
    calls = []

    def push(home, payload, caller):
        calls.append((payload["task_id"], caller.identity))
        if payload["request_id"] == "interrupted":
            raise DeliveryError("OPERATION_UNKNOWN", "Original process interrupted")
        return {"accepted": True, "result": {"task_id": payload["task_id"]}}

    def reconcile(home, payload, caller):
        raise DeliveryError("BRANCH_PUSH_NOT_DISPATCHED", "No durable branch write intent")

    async def exercise():
        async with asyncio.timeout(12), transport(tmp_path, monkeypatch, push, reconcile) as (client, daemon):
            async with client.mcp("fixture-worker") as session:
                work = {"scope_id": "alpha", "task_id": "tests", "request_id": "worker-push", "expected_revision": 1}
                for patch in ({"scope_id": "beta"}, {"task_id": "other"}):
                    denied = await mcp_call(session, "branch.push", **(work | patch))
                    assert denied.isError
                result = await mcp_call(session, "branch.push", **work)
                assert not result.isError
                held = json.loads(result.content[0].text)
                observed = await mcp_call(session, "job.status", scope_id="alpha", job_id=held["job_id"])
                assert not observed.isError
                await job(client, held["job_id"], {"SUCCEEDED"})

                other = await asyncio.to_thread(client.cli, "branch.push", scope_id="alpha", task_id="other",
                                                request_id="operator-push", expected_revision=1)
                denied = await mcp_call(session, "job.status", scope_id="alpha", job_id=other["job_id"])
                assert denied.isError
                await job(client, other["job_id"], {"SUCCEEDED"})

                interrupted = await asyncio.to_thread(client.cli, "branch.push",
                                                     **(work | {"request_id": "interrupted"}))
                await job(client, interrupted["job_id"], {"UNKNOWN"})
                response = await asyncio.to_thread(client.cli, "branch.push.reconcile", scope_id="alpha",
                    task_id="tests", request_id="confirm-no-dispatch", original_request_id="interrupted")
                await job(client, response["job_id"], {"FAILED"})
                terminal = await job(client, interrupted["job_id"], {"FAILED"})
                assert terminal["error"]["code"] == "BRANCH_PUSH_NOT_DISPATCHED"

                project = daemon.core.project("alpha")
                daemon.core.save("alpha", "project", "alpha", {**project, "authority_status": "RELINQUISHED",
                                 "control_status": "RECOVERY_READ_ONLY"})
                denied = await mcp_call(session, "branch.push", **(work | {"request_id": "after-fence"}))
                assert denied.isError
                denied = await mcp_call(session, "branch.push.reconcile", scope_id="alpha", task_id="tests",
                                        request_id="observe-after-fence", original_request_id="worker-push")
                assert denied.isError
            assert calls == [("tests", "fixture-worker"), ("other", "local-operator"), ("tests", "local-operator")]

    asyncio.run(exercise())
