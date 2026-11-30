"""Serial integration over the daemon using a controlled GitHub adapter and real Git objects."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json

import pytest

from cli.client import request
from controller import delivery, github_runtime
from controller.daemon import Daemon
import test_serial_integration_dev as serial_fixtures


@asynccontextmanager
async def protected_target(monkeypatch):
    fixture = serial_fixtures.SerialTest()
    fixture.setUp()
    daemon = None
    try:
        fixture.seed("other")
        home = fixture.store.root
        remote = fixture.remote
        # Only the remote adapter is replaced. The daemon and service open separate
        # SQLite connections and use the Git history prepared by the shared fixture.
        monkeypatch.setattr(remote, "outside", lambda: None)

        class Provider:
            def __init__(self, path):
                assert path == home / "github-apps.json"

            def identities(self, repository):
                assert repository == 34
                return {"leader": {}, "integrate": {}}

        def adapter(repository, *, role, protection_reader, **kwargs):
            assert repository == 34
            assert role in {"leader", "integrate"}
            return remote

        monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
        monkeypatch.setattr(github_runtime, "branch_protection_reader", lambda path, repository: object())
        monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", adapter)
        daemon = Daemon(home)
        socket = await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock")
        async with socket:
            yield fixture, home
    finally:
        if daemon is not None:
            await asyncio.gather(*daemon.jobs.running)
            daemon.core.close()
            daemon.lock.close()
        fixture.doCleanups()


async def read(home, command, *, scope="p", **payload):
    return await request(command, {"scope_id": scope, **payload}, home=home)


async def wait(home, start, *, scope="p"):
    assert start["accepted"]
    while True:
        result = await read(home, "job.status", scope=scope, job_id=start["job_id"])
        if result["status"] != "RUNNING":
            return result
        await asyncio.sleep(0.025)


async def integrate(home, request_id, *, scope="p", expected_revision=1):
    return await read(home, "pr.integrate", scope=scope, request_id=request_id, task_id="dev",
                      expected_revision=expected_revision)


def test_serial_unknown_retains_shared_target_until_read_only_reconciliation(monkeypatch):
    async def exercise():
        async with asyncio.timeout(15), protected_target(monkeypatch) as (fixture, home):
            remote, store = fixture.remote, fixture.store
            nominal = deepcopy(remote.pulls[1])

            def lose_response(number, *, head_sha, operation):
                assert (number, head_sha) == (1, fixture.head)
                remote.writes.append((number, head_sha, operation))
                raise delivery.DeliveryError("GITHUB_WRITE_UNKNOWN", "Response lost after the request was sent")

            monkeypatch.setattr(remote, "merge_pull_request", lose_response)
            remote.pulls[1]["merge_commit_sha"] = fixture.head
            invalid = await wait(home, await integrate(home, "wrong-combination"))
            assert invalid["status"] == "FAILED"
            assert invalid["error"]["code"] == "INTEGRATION_COMBINATION_UNVERIFIED"
            remote.pulls[1] = nominal
            remote.required["checks"][0]["app_id"] = 28
            untrusted = await wait(home, await integrate(home, "wrong-check-source"))
            assert untrusted["status"] == "FAILED"
            assert untrusted["error"]["code"] == "GITHUB_SINGLE_WRITER_UNVERIFIED"
            remote.required["checks"][0]["app_id"] = 27
            assert remote.writes == []

            start = await integrate(home, "merge-protected")
            assert (await wait(home, start))["status"] == "UNKNOWN"
            assert await integrate(home, "merge-protected") == start
            writes = list(remote.writes)
            assert len(writes) == 1
            inner_id = writes[0][2]

            async def reconcile(request_id):
                return await read(home, "pr.integrate.reconcile", request_id=request_id, task_id="dev",
                                  original_request_id="merge-protected")

            pending = await reconcile("reconcile-pending")
            unresolved = await wait(home, pending)
            assert unresolved["status"] == "FAILED" and unresolved["error"]["code"] == "OPERATION_UNKNOWN"
            assert (await wait(home, start))["status"] == "UNKNOWN"
            other = await wait(home, await integrate(home, "conflicting-project", scope="other"), scope="other")
            assert other["status"] == "FAILED" and other["error"]["code"] == "GITHUB_TARGET_BUSY"
            assert (await read(home, "task.get", task_id="dev"))["state"] == "OUTPUT_READY"

            remote.pulls[1].update(state="closed", merged=True, merge_commit_sha=fixture.merge)
            remote.branches["phase/current"] = fixture.merge
            confirmed = await reconcile("reconcile-confirmed")
            result = await wait(home, confirmed)
            assert result["status"] == "SUCCEEDED"
            merged = result["result"]["result"]["integration"]
            assert (merged["base_sha"], merged["head_sha"], merged["tested_sha"], merged["merge_commit"]) == (
                fixture.base, fixture.head, fixture.tested, fixture.merge,
            )
            assert (await wait(home, start))["result"] == result["result"]
            assert (await read(home, "task.get", task_id="dev"))["state"] == "DONE"
            terminal = {row["id"]: row["status"] for row in store.db.execute(
                "SELECT id,status FROM outbox WHERE scope='p' AND kind LIKE 'pr.integrate%'"
            )}
            for operation in (inner_id, start["job_id"], confirmed["job_id"]):
                assert terminal[operation] == "CONFIRMED"
            assert terminal[pending["job_id"]] == "REJECTED"
            assert remote.writes == writes

            other = await wait(home, await integrate(home, "observe-after-release", scope="other"), scope="other")
            assert other["status"] == "FAILED" and other["error"]["code"] == "INTEGRATION_PR_CHANGED"
            assert remote.writes == writes

    asyncio.run(exercise())


def test_external_merge_is_observable_but_does_not_complete_a_task(monkeypatch):
    async def exercise():
        async with asyncio.timeout(10), protected_target(monkeypatch) as (fixture, home):
            fixture.remote.pulls[1].update(state="closed", merged=True, merge_commit_sha=fixture.merge)
            fixture.remote.branches["phase/current"] = fixture.merge
            job = await read(home, "pr.refresh", request_id="observe-foreign-merge", task_id="dev",
                             expected_revision=1)
            result = await wait(home, job)
            assert result["status"] == "SUCCEEDED"
            observation = result["result"]["result"]
            assert observation["actual_merged"] and observation["included_in_phase"]
            assert observation["ci"]["status"] == observation["review"]["status"] == "PASS"
            denied = await wait(home, await integrate(home, "adopt-foreign-merge",
                                                     expected_revision=observation["revision"]))
            assert denied["status"] == "FAILED"
            assert denied["error"]["code"] == "INTEGRATION_PR_CHANGED"
            assert (await read(home, "task.get", task_id="dev"))["state"] == "OUTPUT_READY"
            assert fixture.remote.writes == []

            store = fixture.store
            project = store.get("p", "project", "p")
            project["policy"]["github"].update(required_platforms=["macos-arm64"], release_workflow_id=42)
            project = store.put("p", "project", "p", {
                **project, "baseline_ref": store.object_put("p", "approved baseline"), "plan_revision": 1,
            }, project["revision"])
            source = {"source_commit": fixture.merge, "main_base_sha": fixture.base}
            inputs = {**source, "workflow_run_id": 9, "run_attempt": 1, "inputs": {"sdk": "fixture"}}
            assets = {name: {"object_ref": store.object_put("p", content)} for name, content in
                      {"app.dmg": "installer fixture", "inputs.json": json.dumps(inputs)}.items()}
            store.put("p", "artifact", "download", {
                "source_commit": fixture.merge, "workflow_id": 42, "workflow_path": ".github/workflows/build.yml",
                "workflow_run_id": 9, "run_attempt": 1, "artifact_id": 8, "files": assets,
            }, None)
            proof = {"requirement_id": "fixture", "observation": "Observed current merged PR.",
                     "evidence_refs": [observation["evidence_ref"]]}
            report = {**source, "schema_version": 1, "candidate_id": "rc1", "version": "1.0", "summary": "Phase assets.",
                      "requirements": [proof], "verification": [proof], "open_items": [],
                      "manual_acceptance": [{"requirement_id": "fixture", "steps": ["Open app"], "expected": "App opens"}],
                      "artifact_files": [{"artifact_ref": "download", "file_name": "app.dmg", "platform": "macos-arm64"}],
                      "build_input_file": {"artifact_ref": "download", "file_name": "inputs.json"}}
            draft = await read(home, "report.submit", request_id="submit-candidate-report", report_id="report",
                               report_ref=store.object_put("p", json.dumps(report)), expected_revision=project["revision"])
            assert (await wait(home, draft))["status"] == "SUCCEEDED"
            freeze = await read(home, "candidate.freeze", request_id="freeze-external-only", report_id="report",
                                expected_revision=project["revision"])
            blocked = await wait(home, freeze)
            assert blocked["error"]["code"] == "CANDIDATE_PHASE_INCOMPLETE"
            assert store.find("p", "candidate") == []

    asyncio.run(exercise())
