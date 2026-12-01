"""Verify public release status and reconciliation through the daemon."""

import asyncio
from contextlib import asynccontextmanager, closing

import pytest

from controller import github_runtime
from controller.daemon import Daemon
from controller.errors import DeliveryError
from controller.planned_handoff import authority_identity
from controller.storage import Store
from test_execution_contract import checkout
import test_release_flow_dev as release_fixtures
from test_serial_integration_contract import read, wait


@asynccontextmanager
async def ready_release(monkeypatch, workspace):
    fixture = release_fixtures.ReleaseFlowTests()
    fixture.setUp()
    daemon = None
    try:
        fixture.promote()
        store, remote = fixture.store, fixture.remote
        home = store.root
        project = store.get("project", "project", "project")
        baseline = store.object_put("project", '{"requirements":["Release recovery fixture"]}')
        store.put("project", "project", "project", {**project, "workspace": str(workspace), "target_branch": "phase/current",
            "control_revision": 0, "plan_revision": 0, "baseline_ref": baseline, "baseline_revision": 1},
            project["revision"])

        # Remote queries run off the daemon thread, with the same real stored release.
        def journal(kind, **fields):
            remote.calls.append((kind, fields))

        def durable_intent(step):
            with closing(Store(home)) as active:
                assert active.db.execute("SELECT 1 FROM outbox WHERE kind=? AND status='PREPARED'",
                                         (f"release.{step}",)).fetchone()

        class Provider:
            def __init__(self, path):
                assert path == home / "github-apps.json"

            def identities(self, repository_id, *, permissions_by_role=None):
                assert repository_id == 42
                return {"integrate": {}}

        monkeypatch.setattr(remote, "call", journal)
        monkeypatch.setattr(remote, "assert_write_intent", durable_intent)
        monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
        monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
        daemon = Daemon(home)
        async with await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock"):
            yield fixture, home
    finally:
        if daemon is not None:
            await asyncio.gather(*daemon.jobs.running)
            daemon.core.close()
            daemon.lock.close()
        fixture.doCleanups()


async def submit(home, command, request_id, expected_revision):
    job = await read(home, command, scope="project", request_id=request_id, expected_revision=expected_revision,
                     candidate_id="rc1")
    return await wait(home, job, scope="project")


async def request_release(home, store):
    candidate = store.get("project", "candidate", "rc1")
    received = await submit(home, "release.request", "create-release", candidate["revision"])
    assert received["status"] == "SUCCEEDED"
    return received["result"]["result"]


def test_release_status_lists_inner_operations_and_ignores_outer_jobs(monkeypatch, checkout):
    async def exercise():
        async with asyncio.timeout(10), ready_release(monkeypatch, checkout[0]) as (fixture, home):
            initial = await request_release(home, fixture.store)
            tag = await submit(home, "release.advance", "tag-for-status", initial["revision"])
            assert tag["status"] == "SUCCEEDED"
            status = await read(home, "release.status", scope="project", candidate_id="rc1")
            assert status["release"]["stage"] == "TAG_VERIFIED"
            assert [(item["step"], item["status"], item["operation_id"]) for item in status["operations"]] == [
                ("tag", "CONFIRMED", tag["result"]["result"]["operation_id"]),
            ]

    asyncio.run(exercise())


def test_lost_draft_response_closes_original_job_before_paired_handoff(monkeypatch, checkout):
    async def exercise():
        async with asyncio.timeout(15), ready_release(monkeypatch, checkout[0]) as (fixture, home):
            initial = await request_release(home, fixture.store)
            tag = await submit(home, "release.advance", "verify-tag", initial["revision"])
            assert tag["status"] == "SUCCEEDED" and tag["result"]["result"]["stage"] == "TAG_VERIFIED"
            outgoing = tag["result"]["result"]["revision"]
            fixture.remote.lose_reply.add("draft")
            lost = await submit(home, "release.advance", "draft-lost", outgoing)
            assert lost["status"] == "UNKNOWN" and lost["error"]["code"] == "OPERATION_UNKNOWN"
            assert (await submit(home, "release.advance", "draft-lost", outgoing))["job_id"] == lost["job_id"]

            project = (await read(home, "project.status", scope="project"))["project"]
            checkpoint = await read(home, "checkpoint.create", scope="project", request_id="checkpoint",
                                    expected_revision=project["revision"])
            await read(home, "run.pause", scope="project", request_id="pause",
                       expected_revision=project["control_revision"])
            paused = (await read(home, "project.status", scope="project"))["project"]
            with closing(Store(home.parent / "target-state")) as target:
                target_id = authority_identity(target)["authority_id"]
            handoff = {"expected_revision": paused["revision"], "target_authority_id": target_id,
                       "target_project_id": "restored"}
            with pytest.raises(DeliveryError) as pending:
                await read(home, "handoff.prepare", scope="project", request_id="fence-too-early", **handoff)
            assert pending.value.code == "HANDOFF_SOURCE_NOT_QUIESCENT"

            created = fixture.remote.release
            assert created["draft"] is True
            fixture.remote.release = None
            unresolved = await submit(home, "release.advance", "draft-not-yet-visible", outgoing)
            assert unresolved["status"] == "UNKNOWN"
            still_unknown = await read(home, "job.status", scope="project", job_id=lost["job_id"])
            assert still_unknown["status"] == "UNKNOWN"

            fixture.remote.release = created
            receipt = await submit(home, "release.advance", "draft-reconciled", outgoing)
            assert receipt["status"] == "SUCCEEDED"
            observed = receipt["result"]["result"]
            assert (observed["stage"], observed["remote_id"]) == ("UPLOADING", created["remote_id"])
            assert [fields["reconcile_only"] for kind, fields in fixture.remote.calls if kind == "draft"] == [
                False, True, True,
            ]
            prior = [await read(home, "job.status", scope="project", job_id=job["job_id"])
                     for job in (lost, unresolved)]
            assert [job["status"] for job in prior] == ["SUCCEEDED", "SUCCEEDED"]
            assert all(job["result"]["result"]["operation_id"] == observed["operation_id"] for job in prior)
            status = await read(home, "release.status", scope="project", candidate_id="rc1")
            assert [(item["step"], item["status"]) for item in status["operations"]] == [
                ("tag", "CONFIRMED"), ("draft", "CONFIRMED"),
            ]
            fenced = await read(home, "handoff.prepare", scope="project", request_id="fence-drained", **handoff)
            assert fenced["authority_status"] == "RELINQUISHED"
            assert fenced["checkpoint_id"] == checkpoint["result"]["checkpoint_id"]

    asyncio.run(exercise())
