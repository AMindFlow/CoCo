"""Promotion observation jobs retain exact local outcomes across daemon restarts."""

import asyncio
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest

from controller import github_runtime
from controller.errors import DeliveryError
from controller.jobs import Jobs
from controller.planned_handoff import authority_identity
from controller.storage import Store
from test_execution_contract import checkout
import test_release_flow_dev as release_fixtures
from test_transport_contract import LocalDelivery
from test_verification_contract import listen


SCOPE = "project"
LEGACY = "46b11965b9c7e3e60dfe9d27e11fe12a6e38efd1"
REJECTIONS = {
    "promotion.prepare": "PROMOTION_PROTECTION_UNVERIFIED",
    "promotion.reconcile": "PROMOTION_PREFLIGHT_REQUIRED",
}


@contextmanager
def promotion_fixture(monkeypatch, workspace):
    case = release_fixtures.ReleaseFlowTests()
    case.setUp()
    try:
        store, remote = case.store, case.remote
        project = store.get(SCOPE, "project", SCOPE)
        baseline = store.object_put(SCOPE, '{"requirements":["Promotion recovery fixture"]}')
        store.put(SCOPE, "project", SCOPE, {
            **project, "workspace": str(workspace), "target_branch": "phase/current", "control_revision": 0,
            "plan_revision": 0, "baseline_ref": baseline, "baseline_revision": 1,
        }, project["revision"])
        candidate = store.get(SCOPE, "candidate", "rc1")
        manifest = {**case.candidate, "phase_id": "phase/current"}
        del manifest["candidate_digest"]
        digest = release_fixtures.delivery._digest(manifest)
        store.put(SCOPE, "candidate", "rc1", {**manifest, "candidate_digest": digest}, candidate["revision"])
        case.command("candidate.accept", **(case.approval | {"expected_candidate_digest": digest}))

        class Provider:
            def __init__(self, path):
                assert path == store.root / "github-apps.json"

            def identities(self, repository_id, *, permissions_by_role=None):
                assert repository_id == 42
                return {"leader": {}, "integrate": {}}

        def journal(kind, **fields):
            remote.calls.append((kind, fields))

        monkeypatch.setattr(remote, "call", journal)
        monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
        monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
        yield case, LocalDelivery(store.root, workspace, None)
    finally:
        case.doCleanups()


async def cli(client, command, **payload):
    return await asyncio.to_thread(client.cli, command, scope_id=SCOPE, **payload)


async def start(client, case, command, request_id):
    candidate = case.store.get(SCOPE, "candidate", "rc1")
    arguments = {"request_id": request_id, "candidate_id": "rc1", "expected_revision": candidate["revision"]}
    return await cli(client, command, **arguments), arguments


async def status(client, started):
    return await cli(client, "job.status", job_id=started["job_id"])


async def finish(client, started):
    while (job := await status(client, started))["status"] == "RUNNING":
        await asyncio.sleep(0.025)
    return job


async def refused_jobs(client, case):
    jobs = {}
    case.remote.protected = False
    for command, tip in (("promotion.prepare", release_fixtures.B), ("promotion.reconcile", release_fixtures.M)):
        case.remote.tip = tip
        started, _ = await start(client, case, command, f"refused-{command}")
        jobs[command] = await finish(client, started)
        assert jobs[command]["error"]["code"] == REJECTIONS[command]
    assert {kind for kind, _ in case.remote.calls} <= {"main", "protected", "tree", "parents", "ancestry", "checks"}
    assert case.store.find(SCOPE, "spec_activation") == []
    return jobs


async def prepare_handoff(client):
    project = (await cli(client, "project.status"))["project"]
    checkpoint = await cli(client, "checkpoint.create", request_id="checkpoint",
                           expected_revision=project["revision"])
    await cli(client, "run.pause", request_id="pause", expected_revision=project["control_revision"])
    project = (await cli(client, "project.status"))["project"]
    with closing(Store(client.workspace / "target-authority")) as target:
        authority_id = authority_identity(target)["authority_id"]
    payload = {"request_id": "fence", "expected_revision": project["revision"],
               "target_authority_id": authority_id, "target_project_id": "restored"}
    return checkpoint["result"]["checkpoint_id"], payload


def test_refused_promotion_observation_does_not_hold_source_authority(monkeypatch, checkout):
    async def exercise():
        async with asyncio.timeout(15), listen(client.home):
            jobs = await refused_jobs(client, case)
            assert {command: job["status"] for command, job in jobs.items()} == dict.fromkeys(REJECTIONS, "FAILED")
            checkpoint, payload = await prepare_handoff(client)
            fenced = await cli(client, "handoff.prepare", **payload)
            assert fenced["authority_status"] == "RELINQUISHED"
            assert fenced["checkpoint_id"] == checkpoint

    with promotion_fixture(monkeypatch, checkout[0]) as (case, client):
        asyncio.run(exercise())


@pytest.mark.parametrize("command", REJECTIONS)
def test_restart_recovers_the_exact_committed_promotion_receipt(monkeypatch, checkout, command):
    async def exercise():
        observed = asyncio.Queue()
        original_finish = Jobs.finish

        def interrupt_finish(self, scope, job, job_status, value):
            if job["command"] == command:
                observed.put_nowait((job_status, value))
            else:
                original_finish(self, scope, job, job_status, value)

        async with asyncio.timeout(15):
            with monkeypatch.context() as fault:
                async with listen(client.home):
                    if command == "promotion.reconcile":
                        prep, _ = await start(client, case, "promotion.prepare", "preflight")
                        assert (await finish(client, prep))["status"] == "SUCCEEDED"
                        case.remote.tip = release_fixtures.M

                    fault.setattr(Jobs, "finish", interrupt_finish)
                    committed, arguments = await start(client, case, command, "committed")
                    job_status, value = await observed.get()
                    assert job_status == "SUCCEEDED", value
                    assert (await status(client, committed))["status"] == "RUNNING"

                    unrelated = await cli(client, command, **(arguments | {
                        "request_id": "different-request", "expected_revision": arguments["expected_revision"] + 100,
                    }))
                    refused, error = await observed.get()
                    assert refused in {"UNKNOWN", "FAILED"} and error["error"]["code"] == "STATE_CONFLICT"
                    assert (await status(client, unrelated))["status"] == "RUNNING"

            calls = list(case.remote.calls)
            activation = case.store.find(SCOPE, "spec_activation")
            assert len(activation) == (1 if command == "promotion.reconcile" else 0)
            candidate = case.store.get(SCOPE, "candidate", "rc1")
            async with listen(client.home):
                restored = await status(client, committed)
                assert (restored["status"], restored.get("result")) == ("SUCCEEDED", value["result"])
                assert (await status(client, unrelated))["status"] in {"UNKNOWN", "FAILED"}
                assert await cli(client, command, **arguments) == committed
            assert case.remote.calls == calls
            assert case.store.find(SCOPE, "spec_activation") == activation
            assert case.store.get(SCOPE, "candidate", "rc1") == candidate

    with promotion_fixture(monkeypatch, checkout[0]) as (case, client):
        asyncio.run(exercise())


async def legacy_jobs(workspace, snapshot):
    with pytest.MonkeyPatch.context() as patch, promotion_fixture(patch, workspace) as (case, client):
        created = {}

        def open_then_lose_reply(*, head, base, head_sha, base_sha, candidate_id, marker, reconcile_only):
            assert (head, base, head_sha, base_sha, candidate_id) == (
                "phase/current", "main", release_fixtures.C, release_fixtures.B, "rc1",
            )
            if reconcile_only:
                return created.get(marker)
            assert not created
            created[marker] = {"number": 22}
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "Fixture lost its response after creating the remote PR")

        remote = case.remote
        observe = remote.branch_sha
        patch.setattr(remote, "branch_sha", lambda role, ref: (
            release_fixtures.C if ref.endswith("phase/current") else observe(role, ref)
        ))
        patch.setattr(remote, "open_promotion_pull", open_then_lose_reply, raising=False)

        async with asyncio.timeout(15), listen(client.home):
            jobs = await refused_jobs(client, case)
            assert {job["status"] for job in jobs.values()} == {"UNKNOWN"}
            remote.tip = release_fixtures.B
            opened, _ = await start(client, case, "promotion.open", "lost-open")
            external = await finish(client, opened)
            assert external["status"] == "UNKNOWN", external
            assert len(created) == 1
            _, handoff = await prepare_handoff(client)
            old_ids = {external["job_id"], *(job["job_id"] for job in jobs.values())}
            events = [event for event in await cli(client, "events.read", cursor=0)
                      if event["kind"] == "job.completed" and event["data"]["job_id"] in old_ids]
            assert {event["data"]["job_id"] for event in events} == old_ids

        # The old daemon has closed its connection. Copy its durable state without the IPC socket.
        shutil.copytree(client.home, snapshot, dirs_exist_ok=True, ignore=shutil.ignore_patterns("delivery.sock"))
        return {"jobs": jobs, "external": external, "handoff": handoff, "events": events}


def test_upgrade_closes_old_definite_rejections_and_keeps_a_dispatched_open_unknown(checkout, tmp_path):
    repo = Path(__file__).resolve().parents[1]
    legacy = tmp_path / "old"
    legacy.mkdir()
    archive = subprocess.run(["git", "-C", str(repo), "archive", LEGACY], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(legacy)], input=archive, check=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(legacy)

    async def exercise(client, data):
        async with asyncio.timeout(15), listen(client.home):
            rejected = {}
            for command, prior in data["jobs"].items():
                observed = await status(client, prior)
                assert observed["job_id"] == prior["job_id"] and observed["error"] == prior["error"]
                rejected[command] = observed["status"]
            assert rejected == dict.fromkeys(REJECTIONS, "FAILED")
            external = await status(client, data["external"])
            assert external["status"] == "UNKNOWN"
            assert external["error"] == data["external"]["error"]
            events = await cli(client, "events.read", cursor=0)
            assert all(event in events for event in data["events"])

            reply = await asyncio.to_thread(client.cli_process, "handoff.prepare", {
                **data["handoff"], "scope_id": SCOPE,
            })
            assert reply.returncode != 0
            assert json.loads(reply.stderr)["error"]["code"] == "HANDOFF_SOURCE_NOT_QUIESCENT"

    with TemporaryDirectory(prefix="cc-promotion-") as home:
        seed = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(checkout[0]), home],
                              cwd=legacy, env=env, capture_output=True, text=True, timeout=45)
        assert seed.returncode == 0, seed.stderr
        asyncio.run(exercise(LocalDelivery(Path(home), checkout[0], None), json.loads(seed.stdout)))


if __name__ == "__main__":
    print(json.dumps(asyncio.run(legacy_jobs(Path(sys.argv[1]), Path(sys.argv[2])))))
