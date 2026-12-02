"""Verify public release status and reconciliation through the daemon."""

import asyncio
from contextlib import asynccontextmanager, closing
import json
from pathlib import Path
import signal
import sqlite3
import time

import pytest

from controller import github_runtime
from controller.daemon import Daemon
from controller.errors import DeliveryError
from controller.planned_handoff import authority_identity
from controller.storage import Store
from test_execution_contract import checkout, start_daemon_with_fault
from test_handoff_contract import handoff_job
import test_release_flow_dev as release_fixtures
from test_serial_integration_contract import read, wait
from test_transport_contract import LocalDelivery


def promote_fixture(fixture, workspace):
    fixture.promote()
    store = fixture.store
    project = store.get("project", "project", "project")
    baseline = store.object_put("project", '{"requirements":["Release recovery fixture"]}')
    store.put("project", "project", "project", {**project, "workspace": str(workspace), "target_branch": "phase/current",
        "control_revision": 0, "plan_revision": 0, "baseline_ref": baseline, "baseline_revision": 1}, project["revision"])


@asynccontextmanager
async def ready_release(monkeypatch, workspace):
    fixture = release_fixtures.ReleaseFlowTests()
    fixture.setUp()
    daemon = None
    try:
        promote_fixture(fixture, workspace)
        store, remote = fixture.store, fixture.remote
        home = store.root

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


DRAFT_REMOTE = """
import json, os, sqlite3, sys, time
from contextlib import closing
from pathlib import Path

remote_path, home, fixtures = map(Path, sys.argv[1:4])
lose_daemon = sys.argv[4] == 'before-reply'
sys.argv[1:5] = []
sys.path.insert(0, str(fixtures))
from test_release_flow_dev import Remote, M
from controller import github_runtime
from controller.daemon import main

class DurableDraftRemote(Remote):
    def __init__(self):
        super().__init__(None)
        self.tip = M
        self.tags = json.loads((remote_path / 'tags.json').read_text())
        self.draft_path = remote_path / 'draft.json'
        self.release = json.loads(self.draft_path.read_text()) if self.draft_path.exists() else None

    def assert_write_intent(self, step):
        with closing(sqlite3.connect((home / 'state.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
            assert db.execute('SELECT 1 FROM outbox WHERE scope=? AND kind=? AND status=?',
                              ('project', f'release.{step}', 'PREPARED')).fetchone()

    def call(self, kind, **fields):
        if kind in {'tag', 'asset', 'publish'}:
            assert fields.get('reconcile_only') is True, f'Unexpected remote write during draft test: {kind}'
        if kind == 'draft':
            with (remote_path / 'draft-actions.log').open('a', encoding='utf-8') as journal:
                journal.write(('lookup' if fields['reconcile_only'] else 'create') + '\\n')
                journal.flush()
                os.fsync(journal.fileno())

    def ensure_draft_release(self, *args, reconcile_only, **kwargs):
        response = super().ensure_draft_release(*args, reconcile_only=reconcile_only, **kwargs)
        if reconcile_only:
            return response
        staged = remote_path / 'draft-writing.json'
        with staged.open('x', encoding='utf-8') as remote:
            json.dump(response, remote)
            remote.flush()
            os.fsync(remote.fileno())
        assert not self.draft_path.exists(), 'The draft must only be created once'
        os.replace(staged, self.draft_path)
        folder = os.open(remote_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
        if lose_daemon:
            (remote_path / 'committed-before-reply').touch()
            # The parent must kill this daemon before the successful remote reply reaches ReleaseFlow.
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                time.sleep(.02)
            raise TimeoutError('parent did not terminate the daemon at the draft boundary')
        return response

class Provider:
    def __init__(self, path):
        assert path == home / 'github-apps.json'

    def identities(self, repository_id, *, permissions_by_role=None):
        assert repository_id == 42
        return {'integrate': {}}

github_runtime.InstallationTokenProvider = Provider
github_runtime.GitHubAdapter.for_repository_id = lambda *args, **kwargs: DurableDraftRemote()
main()
"""


def test_draft_release_reconciles_after_daemon_dies_before_receiving_remote_success(checkout, tmp_path):
    fixture = release_fixtures.ReleaseFlowTests()
    fixture.setUp()
    workspace, _ = checkout
    home = fixture.store.root
    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({"g": {"maxConcurrent": 1,
        "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}}}), encoding="utf-8")
    daemon = LocalDelivery(home, workspace, resources)
    remote = tmp_path / "fixture-remote"
    remote.mkdir()

    def start(fault):
        start_daemon_with_fault(daemon, DRAFT_REMOTE, str(remote), str(home), str(Path(__file__).parent.resolve()), fault)

    def actions():
        return (remote / "draft-actions.log").read_text(encoding="utf-8").splitlines()

    try:
        promote_fixture(fixture, workspace)
        fixture.command("release.request")
        tag = fixture.command("release.advance")
        assert tag["stage"] == "TAG_VERIFIED"
        (remote / "tags.json").write_text(json.dumps(fixture.remote.tags), encoding="utf-8")
        fixture.store.close()
        request = {"scope_id": "project", "candidate_id": "rc1", "request_id": "draft-with-lost-daemon",
                   "expected_revision": tag["revision"]}
        start("before-reply")
        ack = daemon.cli("release.advance", **request)
        assert ack["accepted"] is True
        job_id = ack["job_id"]
        deadline = time.monotonic() + 5
        while not (remote / "committed-before-reply").exists():
            assert daemon.daemon.poll() is None and time.monotonic() < deadline, "Remote draft did not commit"
            time.sleep(.02)
        created = json.loads((remote / "draft.json").read_text(encoding="utf-8"))
        assert created["draft"] is True and created["tag"] == tag["tag"]
        assert created["source_commit"] == release_fixtures.C and actions() == ["create"]
        daemon.daemon.kill()
        assert daemon.daemon.wait(timeout=5) == -signal.SIGKILL

        with closing(sqlite3.connect((home / "state.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            operation, inner_state = db.execute("SELECT id,status FROM outbox WHERE scope=? AND kind=?",
                                                ("project", "release.draft")).fetchone()
            raw, = db.execute("SELECT data FROM records WHERE scope=? AND kind='job' AND id=?", ("project", job_id)).fetchone()
            assert (inner_state, json.loads(raw)["status"]) == ("PREPARED", "RUNNING")

        start("reconcile")
        pending = daemon.cli("job.status", scope_id="project", job_id=job_id)
        assert pending["status"] == "UNKNOWN", pending
        assert daemon.cli("release.advance", **request) == ack
        assert actions() == ["create"]
        release = daemon.cli("release.status", scope_id="project", candidate_id="rc1")["release"]
        assert release["stage"] == "TAG_VERIFIED" and release.get("remote_id") is None

        checked = handoff_job(daemon, "release.advance", scope_id="project", candidate_id="rc1",
                              request_id="reconcile-created-draft", expected_revision=tag["revision"])
        original = daemon.cli("job.status", scope_id="project", job_id=job_id)
        assert checked["job_id"] != job_id
        for job in (original, checked):
            assert job["status"] == "SUCCEEDED", job
            recovered = job["result"]["result"]
            assert (recovered["stage"], recovered["remote_id"], recovered["operation_id"]) == (
                "UPLOADING", created["remote_id"], operation,
            )
        status = daemon.cli("release.status", scope_id="project", candidate_id="rc1")
        draft, = (item for item in status["operations"] if item["step"] == "draft")
        assert (draft["operation_id"], draft["status"]) == (operation, "CONFIRMED")
        assert actions() == ["create", "lookup"]
        assert json.loads((remote / "draft.json").read_text(encoding="utf-8")) == created
    finally:
        daemon.close()
        fixture.doCleanups()
