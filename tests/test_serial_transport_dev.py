"""Verify the protected GitHub routes and local outcome projection over IPC."""

import asyncio
import json

import pytest

from controller import github_runtime
from controller.errors import DeliveryError
from test_branch_transport_dev import job, mcp_call, transport


@pytest.mark.parametrize(("command", "identity"), [
    ("pr.integrate", "task_id"), ("promotion.open", "candidate_id"), ("promotion.apply", "candidate_id"),
])
def test_protected_actions_pair_only_with_the_matching_original_job(tmp_path, monkeypatch, command, identity):
    calls = []

    def work(home, action, payload, caller):
        calls.append((action, caller.identity))
        if action == command:
            raise DeliveryError("INTEGRATION_RESULT_MISMATCH", "Remote operation must be reconciled",
                                details={"operation_status": "UNKNOWN"})
        assert action == command + ".reconcile"
        result = {"original_caller_identity": "local-operator", "original_request_id": payload["original_request_id"],
                  identity: payload[identity]}
        return {"accepted": True, "result": result}

    monkeypatch.setattr(github_runtime, "run_github", work)

    async def exercise():
        async with asyncio.timeout(12), transport(tmp_path, monkeypatch, None, None) as (client, daemon):
            identifier = "tests" if identity == "task_id" else "candidate-a"
            shared = {"scope_id": "alpha", identity: identifier}
            payload = shared | {"request_id": "start", "expected_revision": 1}
            initial = await asyncio.to_thread(client.cli, command, **payload)
            repeated = await asyncio.to_thread(client.cli, command, **payload)
            assert initial == repeated
            original = await job(client, initial["job_id"], {"UNKNOWN"})
            assert original["error"]["code"] == "INTEGRATION_RESULT_MISMATCH"
            if command == "promotion.open":
                legacy = {key: original[key] for key in ("job_id", "command", "status", "error")}
                daemon.core.store.put("alpha", "job", original["job_id"], legacy, original["revision"])
            requested = shared | {"request_id": "reconcile", "original_request_id": "start"}
            if command == "promotion.open":
                requested["expected_revision"] = 1
            operator = next(iter(json.loads(daemon.credentials.read_text())))
            async with client.mcp(operator) as session:
                wrong = await mcp_call(session, command + ".reconcile", **(requested | {identity: "wrong"}))
                assert wrong.isError
                confirmed = await mcp_call(session, command + ".reconcile", **requested)
                assert not confirmed.isError
                confirmed_job = json.loads(confirmed.content[0].text)
            assert (await job(client, confirmed_job["job_id"], {"SUCCEEDED"}))["result"]["result"][identity] == identifier
            assert (await job(client, initial["job_id"], {"SUCCEEDED"}))["result"]["result"][identity] == identifier
            assert calls == [(command, "local-operator"), (command + ".reconcile", "local-operator")]

    asyncio.run(exercise())


def test_phase_integrate_job_access_is_scoped_and_cannot_open_promotion(tmp_path, monkeypatch):
    calls = []

    def integrate(home, command, payload, caller):
        calls.append((command, caller.identity))
        raise DeliveryError("GITHUB_SINGLE_WRITER_UNVERIFIED", "Branch protection evidence is absent",
                            details={"operation_status": "REJECTED"})

    monkeypatch.setattr(github_runtime, "run_github", integrate)

    async def exercise():
        async with asyncio.timeout(12), transport(tmp_path, monkeypatch, None, None) as (client, daemon):
            bindings = json.loads(daemon.credentials.read_text())
            bindings["fixture-integrate"] = {"identity": "fixture-integrate", "role": "integrate", "project_id": "alpha"}
            daemon.credentials.write_text(json.dumps(bindings))
            task = {"scope_id": "alpha", "task_id": "tests", "request_id": "phase", "expected_revision": 1}
            async with client.mcp("fixture-worker") as session:
                assert (await mcp_call(session, "pr.integrate", **task)).isError
            async with client.mcp("fixture-integrate") as session:
                assert (await mcp_call(session, "pr.integrate", **(task | {"scope_id": "beta"}))).isError
                assert (await mcp_call(session, "promotion.apply", scope_id="alpha", candidate_id="candidate",
                                       request_id="promotion", expected_revision=1)).isError
                result = await mcp_call(session, "pr.integrate", **task)
                assert not result.isError
                job_id = json.loads(result.content[0].text)["job_id"]
                response = await mcp_call(session, "job.status", scope_id="alpha", job_id=job_id)
                assert not response.isError
                record = await job(client, job_id, {"FAILED"})
                assert record["error"]["code"] == "GITHUB_SINGLE_WRITER_UNVERIFIED"
            assert calls == [("pr.integrate", "fixture-integrate")]

    asyncio.run(exercise())
