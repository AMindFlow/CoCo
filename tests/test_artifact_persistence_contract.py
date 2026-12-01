"""G.1 and AC-001 checks for durable Candidate artifact adoption over the CLI."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import time

import pytest

from controller.storage import Store
from test_execution_contract import start_daemon_with_fault
from test_github_flow_dev import T
from test_transport_contract import local_delivery, register_project


FILES = {"app.dmg": b"small binary installer\x00\xff", "inputs.json": b'{"runtime":"fixture"}'}
FETCH = {"scope_id": "project", "request_id": "fetch-candidate-files", "expected_revision": 1,
         "artifact_id": 99, "workflow_run_id": 50, "run_attempt": 1, "source_commit": T}


DAEMON = """
import errno
import os
from pathlib import Path
import sys
import time

from controller import github_runtime
from controller.daemon import main
from controller.jobs import Jobs

directory, test_directory, second_object, mode = sys.argv[1:5]
sys.path.insert(0, test_directory)
from test_artifact_persistence_contract import FILES
from test_github_flow_dev import GitHubFixture

signals = Path(directory)
replace = os.replace
finish = Jobs.finish

class Provider:
    def __init__(self, path):
        pass

    def identities(self, repository_id, *, permissions_by_role):
        assert repository_id == 90
        return {'leader': {}}

class Remote(GitHubFixture):
    def observe(self, method, **fields):
        with (signals / 'remote-reads').open('a', encoding='utf-8') as journal:
            journal.write(method + '\\n')

def repository(repository_id, *, role, **kwargs):
    assert repository_id == 90 and role == 'leader'
    remote = Remote(None)
    remote.workflow_files = FILES
    return remote

def pause_publication(source, destination, *args, **kwargs):
    target = Path(destination)
    if mode != 'lost-reply' and target.parent.name == 'objects' and target.name == second_object:
        (signals / 'object-ready-to-publish').touch()
        deadline = time.monotonic() + 20
        while not (signals / 'release-publication').exists():
            if time.monotonic() >= deadline:
                raise TimeoutError('Artifact publication test watchdog')
            time.sleep(0.01)
        if mode == 'io-error':
            raise OSError(errno.EIO, 'Fixture injected a disk publication failure')
        result = replace(source, destination, *args, **kwargs)
        (signals / 'object-published').touch()
        return result
    return replace(source, destination, *args, **kwargs)

def lose_job_reply(self, scope, job, status, value):
    armed = signals / 'lose-job-reply'
    if armed.exists() and job['command'] == 'artifacts.fetch' and status == 'SUCCEEDED':
        armed.rename(signals / 'job-reply-lost')
        return
    return finish(self, scope, job, status, value)

github_runtime.InstallationTokenProvider = Provider
github_runtime.GitHubAdapter.for_repository_id = repository
os.replace = pause_publication
Jobs.finish = lose_job_reply
sys.argv[1:] = sys.argv[5:]
main()
"""


def start(daemon, mode):
    start_daemon_with_fault(daemon, DAEMON, str(daemon.workspace), str(Path(__file__).parent),
                            sha256(FILES["inputs.json"]).hexdigest(), mode)


def register_source(daemon):
    daemon.cli("project.register", scope_id="project", request_id="register-source", expected_absent=True,
               name="Artifact source", repository_id="90", target_branch="phase", workspace=str(daemon.workspace),
               policy={"github": {"release_workflow_id": 87}})


def wait_for_marker(daemon, name):
    deadline = time.monotonic() + 12
    while not (daemon.workspace / name).exists():
        assert daemon.daemon.poll() is None and time.monotonic() < deadline, (name, daemon.log.read_text())
        time.sleep(0.02)


def job_status(daemon, submitted):
    return daemon.cli("job.status", scope_id=FETCH["scope_id"], job_id=submitted["job_id"])


def completed(daemon, submitted):
    deadline = time.monotonic() + 12
    while True:
        job = job_status(daemon, submitted)
        if job["status"] != "RUNNING":
            return job
        assert time.monotonic() < deadline, job
        time.sleep(0.02)


def fetched_events(daemon):
    return [event for event in daemon.cli("events.read", scope_id=FETCH["scope_id"], cursor=0)
            if event["kind"] == "artifacts.fetch"]


def records(daemon):
    with closing(Store(daemon.home)) as store:
        return store.find(FETCH["scope_id"], "artifact")


def verify_bytes(daemon, receipt):
    assert set(receipt["files"]) == set(FILES)
    with closing(Store(daemon.home)) as store:
        for name, expected in FILES.items():
            info = receipt["files"][name]
            assert info["size_bytes"] == len(expected)
            assert info["sha256"] == sha256(expected).hexdigest()
            assert store.object_get(FETCH["scope_id"], info["object_ref"]) == expected


@pytest.mark.parametrize("mode", ["other-project", "io-error", "stale-project"])
def test_artifact_publication_does_not_block_other_projects_or_register_incomplete_files(local_delivery, mode):
    daemon = local_delivery
    register_source(daemon)
    if mode == "other-project":
        register_project(daemon, "unrelated")
    if mode != "io-error":
        new_checkout = daemon.workspace / "new-checkout"
        new_checkout.mkdir()
    daemon.close()
    start(daemon, mode)

    submitted = daemon.cli("artifacts.fetch", **FETCH)
    assert submitted["accepted"] is True
    try:
        wait_for_marker(daemon, "object-ready-to-publish")
        assert job_status(daemon, submitted)["status"] == "RUNNING"
        assert records(daemon) == [] and fetched_events(daemon) == []
        if mode != "io-error":
            scope = "unrelated" if mode == "other-project" else FETCH["scope_id"]
            status = daemon.cli("project.status", scope_id=scope)["project"]
            # A successful CLI response while publication is still paused proves the ordering.
            try:
                change = daemon.cli("project.attach", scope_id=scope, request_id="advance-project-binding",
                                    expected_revision=status["revision"], workspace=str(new_checkout))
            except subprocess.TimeoutExpired:
                pytest.fail("A project write could not complete while the artifact file publication was paused")
            assert change["accepted"] is True
            advanced = daemon.cli("project.status", scope_id=scope)["project"]
            assert (advanced["revision"], advanced["workspace"]) == (status["revision"] + 1, str(new_checkout))
            assert not (daemon.workspace / "object-published").exists()
    finally:
        (daemon.workspace / "release-publication").touch()

    job = completed(daemon, submitted)
    if mode == "other-project":
        assert job["status"] == "SUCCEEDED", job
        receipt = job["result"]["result"]
        assert records(daemon) == [receipt] and len(fetched_events(daemon)) == 1
        verify_bytes(daemon, receipt)
    else:
        assert job["status"] == "FAILED" and "result" not in job, job
        if mode == "stale-project":
            assert job["error"]["code"] == "STATE_CONFLICT", job
            assert (daemon.workspace / "object-published").exists()
        assert records(daemon) == [] and fetched_events(daemon) == []


def test_artifact_request_recovers_committed_files_after_losing_the_job_reply(local_delivery):
    daemon = local_delivery
    register_source(daemon)
    daemon.close()
    (daemon.workspace / "lose-job-reply").touch()
    start(daemon, "lost-reply")

    submitted = daemon.cli("artifacts.fetch", **FETCH)
    wait_for_marker(daemon, "job-reply-lost")
    assert job_status(daemon, submitted)["status"] == "RUNNING"
    receipt, = records(daemon)
    events = fetched_events(daemon)
    assert len(events) == 1
    verify_bytes(daemon, receipt)
    journal = daemon.workspace / "remote-reads"
    original_reads = journal.read_text(encoding="utf-8")
    assert original_reads.splitlines().count("download") == 1

    daemon.daemon.kill()
    daemon.daemon.wait(timeout=5)
    start(daemon, "lost-reply")
    assert daemon.cli("artifacts.fetch", **FETCH) == submitted
    restored = completed(daemon, submitted)
    assert restored["status"] == "SUCCEEDED", restored
    assert restored["result"] == {"accepted": True, "result": receipt, "events_cursor": events[0]["seq"]}
    assert records(daemon) == [receipt] and fetched_events(daemon) == events
    verify_bytes(daemon, receipt)
    assert journal.read_text(encoding="utf-8") == original_reads
