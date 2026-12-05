"""Independent CLI contract for create-only recovery of one VerificationSet push."""

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from threading import Event, Thread

import pytest

from controller import github_runtime, git_push
from controller.daemon import Daemon
from controller.errors import DeliveryError
from test_transport_contract import LocalDelivery


SCOPE = "coco-add-dsh-github-phase"
REPOSITORY_ID = 1478573377
LEGACY_RUNTIME = "54591d52415e01119080994e0c9da399682f4b9c"


def git(folder, *args, check=True):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=CoCo Fixture",
                           "-c", "user.email=fixture@example.test", *args], check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


def _legacy_seed_script():
    return r'''
import asyncio, json, os, sqlite3, sys
from pathlib import Path
from unittest.mock import patch
import test_verification_dev as fixture
from test_transport_contract import LocalDelivery
from controller import github_runtime
from controller.daemon import Daemon
from controller.errors import DeliveryError
from controller.verification import VerificationFlow

scope, repository_id, source_commit = sys.argv[1:]
fixture.SCOPE = scope
case = fixture.VerificationTests()
case.setUp()
case.directory._finalizer.detach()
project = case.store.get(scope, "project", scope)
case.project = case.store.put(scope, "project", scope, {**project, "repository_id": repository_id}, project["revision"])
for number, pull in case.repo.pulls.items():
    case.repo.pulls[number] = {**pull, "repository_id": repository_id, "head_repository_id": repository_id}
case.repo.lost_response = True
root = case.directory.name
home = case.store.root
workspace = Path(root)
case.store.close()

class Provider:
    def __init__(self, path): pass
    def identities(self, selected_repository_id, *, permissions_by_role=None):
        assert selected_repository_id == int(repository_id)
        return {"integrate": {"token_ref": "fixture"}}

daemon = Daemon(home)
client = LocalDelivery(home, workspace, None)
async def main():
    async with await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock"):
        with patch.object(github_runtime, "InstallationTokenProvider", Provider), \
             patch.object(github_runtime.GitHubAdapter, "for_repository_id", lambda *a, **k: case.repo), \
             patch.object(github_runtime, "VerificationFlow", lambda store, adapter: VerificationFlow(store, adapter, push_git=case.repo.push)):
            first = await asyncio.to_thread(client.cli, "verification.prepare", scope_id=scope,
                request_id="legacy-initial-write", expected_revision=case.project["revision"],
                test_task_id="test", develop_task_id="develop")
            while True:
                original = await asyncio.to_thread(client.cli, "job.status", scope_id=scope, job_id=first["job_id"])
                if original["status"] != "RUNNING": break
                await asyncio.sleep(.02)
            assert original["status"] == "UNKNOWN", original
            assert original["error"]["message"] == "Reconcile the prepared verification ref before continuing", original
            verification_id = original["verification_id"]
            record = daemon.core.store.get(scope, "verification_set", verification_id)
            ref = "refs/heads/" + record["branch"]
            tested_sha = record["tested_sha"]
            fixture.git(case.remote, "update-ref", "-d", ref, tested_sha)
            reconcile = await asyncio.to_thread(client.cli, "verification.reconcile", scope_id=scope,
                request_id="legacy-missing-read", verification_id=verification_id)
            while True:
                readback = await asyncio.to_thread(client.cli, "job.status", scope_id=scope, job_id=reconcile["job_id"])
                if readback["status"] != "RUNNING": break
                await asyncio.sleep(.02)
            assert readback["status"] == "FAILED", readback
    db = sqlite3.connect(home / "state.sqlite")
    event = db.execute("SELECT seq,data FROM events WHERE scope=? AND kind='job.completed' AND json_extract(data,'$.job_id')=? ORDER BY seq DESC LIMIT 1",
                       (scope, first["job_id"])).fetchone()
    record = db.execute("SELECT revision,data FROM records WHERE scope=? AND kind='verification_set' AND id=?",
                        (scope, verification_id)).fetchone()
    outbox = db.execute("SELECT id,status,data FROM outbox WHERE scope=? AND kind='pull_request.verification_set'",
                        (scope,)).fetchone()
    db.close()
    assert event and record and outbox and outbox[0] == original["remote_operation_id"]
    event_data = json.loads(event[1])
    assert event_data["job_id"] == first["job_id"] and event_data["status"] == "UNKNOWN"
    assert original["error"]["message"] == "Reconcile the prepared verification ref before continuing"
    assert outbox[1] == "UNKNOWN"
    output = {"home":str(home),"workspace":str(workspace),"source":str(case.source),"remote":str(case.remote),
        "scope":scope,"repository_id":repository_id,"verification_id":verification_id,"operation_id":outbox[0],
        "ref":ref,"tested_sha":tested_sha,"original_job_id":first["job_id"],"blocked_job_id":first["job_id"],
        "completed_event_seq":event[0],"completed_event":json.loads(event[1]),"record_revision":record[0],
        "outbox_status":outbox[1],"outbox":json.loads(outbox[2]),"pulls":{str(k):v for k,v in case.repo.pulls.items()},
        "phase_base":case.base,"verification_commit_source":source_commit}
    print(json.dumps(output))
    daemon.core.close(); daemon.lock.close()

asyncio.run(main())
'''


def legacy_seed(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    legacy = tmp_path / "legacy-runtime"
    legacy.mkdir()
    archive = subprocess.run(["git", "-C", str(repo), "archive", LEGACY_RUNTIME], check=True,
                             stdout=subprocess.PIPE).stdout
    subprocess.run(["tar", "-x", "-C", str(legacy)], input=archive, check=True)
    script = tmp_path / "seed_legacy_verification.py"
    script.write_text(_legacy_seed_script(), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(legacy), str(repo / "tests"), str(repo)))
    env["TMPDIR"] = tempfile.gettempdir()
    completed = subprocess.run([sys.executable, str(script), SCOPE, str(REPOSITORY_ID), LEGACY_RUNTIME],
                               cwd=legacy, env=env, capture_output=True, text=True, timeout=45, check=False)
    if completed.returncode != 0:
        pytest.fail(completed.stderr)
    seed = json.loads(completed.stdout)
    seed["scratch_root"] = str(Path(seed["workspace"]))
    return seed, legacy


@pytest.fixture
def legacy_case(tmp_path):
    seed, _ = legacy_seed(tmp_path)
    try:
        yield seed
    finally:
        shutil.rmtree(seed["scratch_root"])


class LocalGitRepository:
    owner = "fixture"
    repo = "project"

    def __init__(self, seed, *, lost_reply=False, entered=None, release=None):
        self.seed = seed
        self.remote = Path(seed["remote"])
        self.source = Path(seed["source"])
        self.pulls = {int(k): v for k, v in seed["pulls"].items()}
        self.pushes = []
        self.lost_reply = lost_reply
        self.entered = entered
        self.release = release

    def branch_head(self, role, branch):
        result = subprocess.run(["git", "-C", str(self.remote), "show-ref", "--hash", "--verify", "refs/heads/" + branch],
                                check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return result.stdout.strip() if result.returncode == 0 else None

    def branch_sha(self, role, branch):
        return self.branch_head(role, branch)

    def pull_request(self, role, number):
        return dict(self.pulls[number])

    def is_ancestor(self, role, ancestor, tip):
        result = subprocess.run(["git", "-C", str(self.source), "merge-base", "--is-ancestor", ancestor, tip], check=False)
        assert result.returncode in (0, 1)
        return result.returncode == 0

    def lease_token(self, role):
        assert role == "integrate"
        return "fixture-installation-token"

    def push(self, bare, url, token, pin, *, proxy_url=None):
        assert token == "fixture-installation-token"
        self.pushes.append(dict(pin))
        if self.entered:
            self.entered.set()
            assert self.release and self.release.wait(10)
        if proxy_url is not None:
            return git_push._push_git(bare, url, token, pin, proxy_url=proxy_url)
        ref = pin["ref"]
        git(bare, "push", f"--force-with-lease={ref}:", str(self.remote), f"{pin['head_sha']}:{ref}")
        if self.lost_reply:
            raise DeliveryError("OPERATION_UNKNOWN", "Controlled lost verification push receipt")
        return "UPDATED"


@asynccontextmanager
async def running(home, repo, monkeypatch, *, proxy_url=None):
    home = Path(home)
    daemon = Daemon(home)
    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", lambda path: type("Provider", (), {
        "git_https_proxy": proxy_url,
        "identities": staticmethod(lambda repository_id, *, permissions_by_role=None: {"integrate": {"token_ref": "fixture"}})
    })())
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *a, **k: repo)
    monkeypatch.setattr(github_runtime, "_push_git", repo.push)
    from controller.verification import VerificationFlow
    monkeypatch.setattr(github_runtime, "VerificationFlow", lambda store, adapter, *, push_git=None:
                        VerificationFlow(store, adapter, push_git=push_git or repo.push))
    try:
        async with await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock"):
            yield LocalDelivery(home, Path(home).parent, None), daemon
    finally:
        await asyncio.gather(*daemon.jobs.running)
        daemon.core.close()
        daemon.lock.close()


async def wait_job(client, receipt, terminal):
    for _ in range(500):
        job = await asyncio.to_thread(client.cli, "job.status", scope_id=SCOPE, job_id=receipt["job_id"])
        if job["status"] != "RUNNING":
            assert job["status"] in terminal, job
            return job
        await asyncio.sleep(.02)
    pytest.fail(f"job did not reach {terminal}")


async def approve_retry(client, seed, *, scope=SCOPE, event_ref=None, message=None):
    evidence = {"original_job_id": seed["blocked_job_id"],
                "completed_event_seq": seed["completed_event_seq"],
                "source_commit": seed["verification_commit_source"]}
    if message is not None:
        evidence.update(message)
    receipt = await asyncio.to_thread(client.cli, "object.put", scope_id=scope,
        request_id="save-termination-evidence", content=json.dumps(evidence, sort_keys=True))
    evidence_ref = receipt["result"]["object_ref"] if event_ref is None else event_ref
    approved = await asyncio.to_thread(client.cli, "decision.submit", scope_id=scope,
        request_id="approve-create-only-retry", decision_id="approve-verification-retry",
        expected_revision=seed["record_revision"], kind="verification_retry", actor_id="fixture-user",
        raw_message="Approve one create-only retry of this verification ref; the same commit CI may run again.",
        run_id="initial", verification_id=seed["verification_id"], exit_evidence_ref=evidence_ref)
    return approved


async def submit_unproven_approval(client, seed):
    evidence = {"original_job_id":"unrelated-job", "completed_event_seq":seed["completed_event_seq"],
                "source_commit":seed["verification_commit_source"]}
    receipt = await asyncio.to_thread(client.cli, "object.put", scope_id=SCOPE,
        request_id="save-invalid-termination-evidence", content=json.dumps(evidence, sort_keys=True))
    result = await asyncio.to_thread(client.cli_process, "decision.submit", {
        "scope_id":SCOPE,"request_id":"reject-unproven-approval","decision_id":"unproven-retry",
        "expected_revision":seed["record_revision"],"kind":"verification_retry","actor_id":"fixture-user",
        "raw_message":"Approve one create-only retry.","run_id":"initial","verification_id":seed["verification_id"],
        "exit_evidence_ref":receipt["result"]["object_ref"]})
    assert result.returncode != 0


def set_ref(seed, target_sha):
    git(seed["remote"], "update-ref", seed["ref"], target_sha)


def test_existing_verification_ref_at_v_is_read_only(legacy_case, monkeypatch):
    seed = legacy_case
    repo = LocalGitRepository(seed)
    async def exercise():
        async with running(seed["home"], repo, monkeypatch) as (client, daemon):
            set_ref(seed, seed["tested_sha"])
            match = await asyncio.to_thread(client.cli, "verification.reconcile", scope_id=SCOPE,
                request_id="reconcile-exact", verification_id=seed["verification_id"])
            result = await wait_job(client, match, {"SUCCEEDED"})
            assert result["result"]["result"]["tested_sha"] == seed["tested_sha"]
            assert repo.pushes == []
            assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) == seed["tested_sha"]
    asyncio.run(exercise())


def test_existing_verification_ref_at_other_sha_is_conflict(legacy_case, monkeypatch):
    seed = legacy_case
    repo = LocalGitRepository(seed)
    async def exercise():
        async with running(seed["home"], repo, monkeypatch) as (client, daemon):
            other = seed["phase_base"]
            assert other != seed["tested_sha"]
            set_ref(seed, other)
            conflict = await asyncio.to_thread(client.cli, "verification.reconcile", scope_id=SCOPE,
                request_id="reconcile-conflict", verification_id=seed["verification_id"])
            conflict_job = await wait_job(client, conflict, {"FAILED", "UNKNOWN"})
            assert conflict_job["status"] in {"FAILED", "UNKNOWN"}
            assert repo.pushes == []
            assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) == other
            assert (await asyncio.to_thread(client.cli, "job.status", scope_id=SCOPE,
                job_id=seed["original_job_id"]))["status"] == "UNKNOWN"
            outbox = daemon.core.store.db.execute("SELECT status FROM outbox WHERE id=?", (seed["operation_id"],)).fetchone()
            assert outbox[0] == "UNKNOWN"
    asyncio.run(exercise())


def test_missing_ref_with_bound_decision_creates_original_v_once(legacy_case, monkeypatch):
    seed = legacy_case
    repo = LocalGitRepository(seed)
    async def exercise():
        async with running(seed["home"], repo, monkeypatch) as (client, daemon):
            await approve_retry(client, seed)
            receipt = await asyncio.to_thread(client.cli, "verification.retry", scope_id=SCOPE, run_id="initial",
                request_id="retry-create-once", verification_id=seed["verification_id"],
                expected_revision=seed["record_revision"], decision_ref="approve-verification-retry")
            completed = await wait_job(client, receipt, {"SUCCEEDED"})
            assert len(repo.pushes) == 1
            assert repo.pushes[0]["ref"] == seed["ref"]
            assert repo.pushes[0]["head_sha"] == seed["tested_sha"]
            assert repo.pushes[0]["previous_sha"] is None
            assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) == seed["tested_sha"]
            assert (await asyncio.to_thread(client.cli, "verification.retry", scope_id=SCOPE, run_id="initial",
                request_id="retry-create-once", verification_id=seed["verification_id"],
                expected_revision=seed["record_revision"], decision_ref="approve-verification-retry")) == receipt
            assert completed["status"] == "SUCCEEDED"
            jobs = [await asyncio.to_thread(client.cli, "job.status", scope_id=SCOPE, job_id=job_id)
                    for job_id in (seed["original_job_id"], seed["blocked_job_id"])]
            assert [job["status"] for job in jobs] == ["SUCCEEDED", "SUCCEEDED"]
            event = daemon.core.store.db.execute("SELECT data FROM events WHERE seq=?", (seed["completed_event_seq"],)).fetchone()
            assert json.loads(event[0])["status"] == "UNKNOWN"
            outbox = daemon.core.store.db.execute("SELECT status FROM outbox WHERE id=?", (seed["operation_id"],)).fetchone()
            assert outbox[0] == "CONFIRMED"
    asyncio.run(exercise())


@pytest.mark.parametrize("invalid", ["wrong-scope", "old-basis", "no-termination-proof"])
def test_invalid_binding_basis_or_process_evidence_never_writes(legacy_case, monkeypatch, invalid):
    seed = legacy_case
    repo = LocalGitRepository(seed)
    async def exercise():
        async with running(seed["home"], repo, monkeypatch) as (client, daemon):
            if invalid == "no-termination-proof":
                await submit_unproven_approval(client, seed)
            else:
                await approve_retry(client, seed)
            payload = {"scope_id":SCOPE,"run_id":"initial","request_id":"reject-invalid-retry",
                       "verification_id":seed["verification_id"],"expected_revision":seed["record_revision"],
                       "decision_ref":"approve-verification-retry"}
            if invalid == "wrong-scope":
                payload["scope_id"] = "another-project"
            elif invalid == "old-basis":
                git(seed["source"], "switch", "work/develop")
                (Path(seed["source"]) / "basis-drift.txt").write_text("changed approved basis\n")
                git(seed["source"], "add", "basis-drift.txt")
                git(seed["source"], "commit", "-m", "basis drift")
                changed_head = git(seed["source"], "rev-parse", "HEAD")
                git(seed["source"], "push", "--force", str(seed["remote"]), f"{changed_head}:refs/heads/work/develop")
                repo.pulls[3]["head_sha"] = changed_head
            before = sorted((line.split(" ",1)[0],line.split(" ",1)[1]) for line in subprocess.run(
                ["git", "-C", seed["remote"], "for-each-ref", "--format=%(refname) %(objectname)"],
                check=True, text=True, stdout=subprocess.PIPE).stdout.splitlines())
            result = await asyncio.to_thread(client.cli_process, "verification.retry", payload)
            if result.returncode == 0:
                rejected = await wait_job(client, json.loads(result.stdout), {"FAILED", "UNKNOWN"})
                assert rejected["status"] == "FAILED", rejected
            after = sorted((line.split(" ",1)[0],line.split(" ",1)[1]) for line in subprocess.run(
                ["git", "-C", seed["remote"], "for-each-ref", "--format=%(refname) %(objectname)"],
                check=True, text=True, stdout=subprocess.PIPE).stdout.splitlines())
            assert after == before
            assert repo.pushes == []
    asyncio.run(exercise())


def test_lost_receipt_restart_and_concurrent_replay_never_double_push(legacy_case, monkeypatch):
    seed = legacy_case
    entered, release = Event(), Event()
    repo = LocalGitRepository(seed, lost_reply=True, entered=entered, release=release)
    async def exercise():
        async with running(seed["home"], repo, monkeypatch) as (client, daemon):
            await approve_retry(client, seed)
            payload = {"scope_id":SCOPE,"run_id":"initial","request_id":"retry-timeout",
                       "verification_id":seed["verification_id"],"expected_revision":seed["record_revision"],
                       "decision_ref":"approve-verification-retry"}
            first = await asyncio.to_thread(client.cli, "verification.retry", **payload)
            assert await asyncio.to_thread(entered.wait, 5)
            duplicate = await asyncio.to_thread(client.cli, "verification.retry", **payload)
            assert duplicate == first
            competing = await asyncio.to_thread(client.cli_process, "verification.retry",
                {**payload, "request_id":"retry-racing-request"})
            release.set()
            unknown = await wait_job(client, first, {"UNKNOWN"})
            assert unknown["error"]["code"] == "OPERATION_UNKNOWN"
            if competing.returncode == 0:
                rejected = await wait_job(client, json.loads(competing.stdout), {"FAILED", "UNKNOWN"})
                assert rejected["status"] == "FAILED", rejected
            assert len(repo.pushes) == 1
            git(seed["remote"], "update-ref", "-d", seed["ref"], seed["tested_sha"])
            assert (await asyncio.to_thread(client.cli, "job.status", scope_id=SCOPE, job_id=first["job_id"]))["status"] == "UNKNOWN"
        async with running(seed["home"], repo, monkeypatch) as (restarted, restarted_daemon):
            assert (await asyncio.to_thread(restarted.cli, "verification.retry", **payload)) == first
            still_unknown = await asyncio.to_thread(restarted.cli, "job.status", scope_id=SCOPE, job_id=first["job_id"])
            assert still_unknown["status"] == "UNKNOWN"
            assert len(repo.pushes) == 1
            set_ref(seed, seed["tested_sha"])
            reconciliation = await asyncio.to_thread(restarted.cli, "verification.reconcile", scope_id=SCOPE,
                request_id="readonly-after-timeout", verification_id=seed["verification_id"])
            confirmed = await wait_job(restarted, reconciliation, {"SUCCEEDED"})
            original = await asyncio.to_thread(restarted.cli, "job.status", scope_id=SCOPE, job_id=seed["original_job_id"])
            blocked = await asyncio.to_thread(restarted.cli, "job.status", scope_id=SCOPE, job_id=seed["blocked_job_id"])
            assert original["status"] == blocked["status"] == "SUCCEEDED"
            assert confirmed["result"]["result"]["tested_sha"] == seed["tested_sha"]
            assert len(repo.pushes) == 1
    asyncio.run(exercise())


def test_proxy_refusal_keeps_retry_approval_consumed_and_does_not_retry_push(legacy_case, monkeypatch):
    seed = legacy_case
    repo = LocalGitRepository(seed)
    requests = []
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        proxy_url = f"http://127.0.0.1:{listener.getsockname()[1]}"

        def refuse_connect():
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(5)
                data = bytearray()
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    data.extend(chunk)
                requests.append(bytes(data))
                connection.sendall(b"HTTP/1.1 502 Proxy refused CONNECT\r\nContent-Length: 0\r\n\r\n")

        server = Thread(target=refuse_connect, daemon=True)
        server.start()

        async def exercise():
            async with running(seed["home"], repo, monkeypatch, proxy_url=proxy_url) as (client, daemon):
                await approve_retry(client, seed)
                payload = {"scope_id": SCOPE, "run_id": "initial", "request_id": "retry-proxy-refused",
                           "verification_id": seed["verification_id"], "expected_revision": seed["record_revision"],
                           "decision_ref": "approve-verification-retry"}
                receipt = await asyncio.to_thread(client.cli, "verification.retry", **payload)
                unknown = await wait_job(client, receipt, {"UNKNOWN"})
                assert unknown["error"]["code"] == "OPERATION_UNKNOWN"
                persisted = daemon.core.store.get(SCOPE, "verification_set", seed["verification_id"])
                assert persisted["retry"]["decision_ref"] == "approve-verification-retry"
                assert len(repo.pushes) == 1
                assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) is None

                retry_again = await asyncio.to_thread(client.cli_process, "verification.retry",
                    {**payload, "request_id": "retry-proxy-refused-again"})
                assert retry_again.returncode == 0
                rejected = await wait_job(client, json.loads(retry_again.stdout), {"FAILED", "UNKNOWN"})
                assert rejected["status"] == "FAILED", rejected
                assert rejected["error"]["code"] == "STATE_CONFLICT"
                assert len(repo.pushes) == 1
                assert (await asyncio.to_thread(client.cli, "job.status", scope_id=SCOPE,
                    job_id=receipt["job_id"]))["status"] == "UNKNOWN"

        asyncio.run(exercise())
        server.join(timeout=5)

    assert len(requests) == 1
    assert requests[0].lower().startswith(b"connect github.com:443 http/")
    assert b"authorization:" not in requests[0].lower()
    assert b"fixture-installation-token" not in requests[0]
