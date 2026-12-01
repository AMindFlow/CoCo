"""Independent contract for one separately approved verification retry."""

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from threading import Event, Thread

import pytest

from test_git_https_proxy_contract import app_config
from test_verification_retry_contract import (
    LocalGitRepository, REPOSITORY_ID, SCOPE, approve_retry, git, legacy_seed, running, set_ref, wait_job,
)


PREVIOUS_RUNTIME = "409663533a2ff7993158bbcc66d9b11112834100"
FIRST_DECISION = "approve-verification-retry"
PROXY = "http://127.0.0.1:43128"


def verification(daemon, seed):
    return daemon.core.store.get(SCOPE, "verification_set", seed["verification_id"])


def retry_payload(seed, revision, request_id, decision):
    return {"scope_id": SCOPE, "run_id": "initial", "verification_id": seed["verification_id"],
            "expected_revision": revision, "request_id": request_id, "decision_ref": decision}


def event_for_job(daemon, job_id):
    row = daemon.core.store.db.execute(
        "SELECT seq,data FROM events WHERE scope=? AND kind='job.completed' "
        "AND json_extract(data,'$.job_id')=? AND json_extract(data,'$.status')='UNKNOWN'",
        (SCOPE, job_id),
    ).fetchone()
    return row["seq"], json.loads(row["data"])


async def cli(client, command, **payload):
    return await asyncio.to_thread(client.cli, command, **({"scope_id": SCOPE} | payload))


async def process(client, command, payload):
    return await asyncio.to_thread(client.cli_process, command, {"scope_id": SCOPE} | payload)


async def reconcile(client, seed, request_id):
    job = await cli(client, "verification.reconcile", request_id=request_id, verification_id=seed["verification_id"])
    return await wait_job(client, job, {"SUCCEEDED", "FAILED", "UNKNOWN"})


@contextmanager
def refusing_proxy():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        requests = []

        def refuse():
            connection, _ = listener.accept()
            with connection, connection.makefile("rb") as incoming:
                connection.settimeout(5)
                headers = []
                while (line := incoming.readline()) not in {b"\r\n", b""}:
                    headers.append(line)
                requests.append(b"".join(headers).lower())
                connection.sendall(b"HTTP/1.1 502 Proxy refused CONNECT\r\nContent-Length: 0\r\n\r\n")

        thread = Thread(target=refuse, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        thread.join(timeout=5)
        assert len(requests) == 1 and requests[0].startswith(b"connect github.com:443 http/")
        assert b"authorization:" not in requests[0]


async def record_previous_attempt(seed, proxy_url):
    with pytest.MonkeyPatch.context() as patch:
        repo = LocalGitRepository(seed, lost_reply=proxy_url is None)
        async with running(seed["home"], repo, patch, proxy_url=proxy_url) as (client, daemon):
            started = await approve_retry(client, seed)
            assert started["accepted"] is True
            submitted = await cli(client, "verification.retry",
                                  **retry_payload(seed, seed["record_revision"], "first-retry", FIRST_DECISION))
            previous = await wait_job(client, submitted, {"UNKNOWN"})
            assert previous["error"]["code"] == "OPERATION_UNKNOWN"
            seq, completion = event_for_job(daemon, previous["job_id"])
            if proxy_url is None:
                # This old fixture lost a response without durable process-exit evidence.
                git(seed["remote"], "update-ref", "-d", seed["ref"], seed["tested_sha"])
                assert "git_push_diagnostic" not in completion
            else:
                diagnostic = previous["git_push_diagnostic"]
                assert diagnostic["reason"] == "process_exit" and diagnostic["exit_code"] != 0
                assert diagnostic["target_porcelain"] is False
                assert completion["git_push_diagnostic"] == diagnostic
            assert len(repo.pushes) == 1
            assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) is None
            current = verification(daemon, seed)
            assert current["retry"]["decision_ref"] == FIRST_DECISION
            return {"previous_job": previous, "previous_seq": seq, "previous_event": completion,
                    "previous_retry": current["retry"], "current_revision": current["revision"]}


@pytest.fixture
def followup_case(tmp_path, request):
    seed, _ = legacy_seed(tmp_path)
    try:
        runtime = tmp_path / "previous-retry-runtime"
        runtime.mkdir()
        repo = Path(__file__).resolve().parents[1]
        archive = subprocess.run(["git", "-C", str(repo), "archive", PREVIOUS_RUNTIME],
                                 check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", str(runtime)], check=True, input=archive)
        seed_file = tmp_path / "prepare-retry.json"
        seed_file.write_text(json.dumps(seed), encoding="utf-8")
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join((str(runtime), str(runtime / "tests")))
        mode = getattr(request, "param", "process-exit")
        source = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(seed_file), mode],
                                cwd=runtime, env=env, capture_output=True, text=True, timeout=45)
        assert source.returncode == 0, source.stderr
        yield seed | json.loads(source.stdout)
    finally:
        shutil.rmtree(seed["scratch_root"])


def configure_proxy(seed, proxy=PROXY):
    path = Path(seed["home"]) / "github-apps.json"
    config = app_config(path)
    config["apps"]["integrate"]["repository_ids"] = [REPOSITORY_ID]
    config["git_https_proxy"] = proxy
    path.write_text(json.dumps(config), encoding="utf-8")
    assert path.stat().st_mode & 0o777 == 0o600


async def submit_decision(client, seed, decision_id, evidence=None):
    if evidence is None:
        evidence = {"previous_job_id": seed["previous_job"]["job_id"], "completed_event_seq": seed["previous_seq"]}
    saved = await cli(client, "object.put", request_id=f"evidence-{decision_id}", content=json.dumps(evidence))
    return await process(client, "decision.submit", {
        "kind": "verification_retry", "run_id": "initial", "verification_id": seed["verification_id"],
        "expected_revision": seed["current_revision"], "decision_id": decision_id,
        "request_id": f"approve-{decision_id}", "exit_evidence_ref": saved["result"]["object_ref"],
        "actor_id": "fixture-user", "raw_message": "Approve one create-only follow-up. CI may run again.",
    })


async def approved_decision(client, seed, decision_id):
    receipt = await submit_decision(client, seed, decision_id)
    assert receipt.returncode == 0, receipt.stderr
    assert json.loads(receipt.stdout)["accepted"] is True


async def rejected_retry(client, arguments):
    result = await process(client, "verification.retry", arguments)
    if result.returncode == 0:
        await wait_job(client, json.loads(result.stdout), {"FAILED"})


class FollowupRemote(LocalGitRepository):
    def __init__(self, seed, **settings):
        super().__init__(seed, **settings)
        self.proxies = []
        self.hide_verification_ref = False

    def branch_head(self, role, branch):
        if self.hide_verification_ref and branch == self.seed["ref"].removeprefix("refs/heads/"):
            return None
        return super().branch_head(role, branch)

    def push(self, bare, url, token, pin, *, proxy_url=None):
        self.proxies.append(proxy_url)
        return super().push(bare, url, token, pin)


def test_followup_consumes_one_new_approval_and_reconciles_all_attempts(followup_case, monkeypatch):
    seed = followup_case
    configure_proxy(seed)
    entered, release = Event(), Event()
    repo = FollowupRemote(seed, lost_reply=True, entered=entered, release=release)
    ids = [seed["original_job_id"], seed["previous_job"]["job_id"]]

    async def exercise():
        async with asyncio.timeout(20):
            async with running(seed["home"], repo, monkeypatch, proxy_url=PROXY) as (client, daemon):
                await approved_decision(client, seed, "followup-approved")
                args = retry_payload(seed, seed["current_revision"], "followup", "followup-approved")
                submitted = await cli(client, "verification.retry", **args)
                try:
                    assert await asyncio.to_thread(entered.wait, 3)
                    before_write = verification(daemon, seed)
                    assert before_write["retry"] == seed["previous_retry"]
                    new_attempt = before_write["retry_attempts"][-1]
                    assert new_attempt["decision_ref"] == "followup-approved"
                    assert await cli(client, "verification.retry", **args) == submitted
                    competing = await process(client, "verification.retry", args | {"request_id": "competing"})
                finally:
                    release.set()
                await wait_job(client, submitted, {"UNKNOWN"})
                if competing.returncode == 0:
                    await wait_job(client, json.loads(competing.stdout), {"FAILED"})
                ids.append(submitted["job_id"])
                assert [(pin["ref"], pin["head_sha"], pin["previous_sha"]) for pin in repo.pushes] == [
                    (seed["ref"], seed["tested_sha"], None),
                ]
                assert repo.proxies == [PROXY]
                current = verification(daemon, seed)
                assert current["retry"] == seed["previous_retry"]
                attempts = current["retry_attempts"]
                assert [attempt["decision_ref"] for attempt in attempts].count("followup-approved") == 1
                assert attempts[-1]["decision_ref"] == "followup-approved"
                observed_attempts = attempts
                repo.hide_verification_ref = True

            async with running(seed["home"], repo, monkeypatch, proxy_url=PROXY) as (client, daemon):
                assert await cli(client, "verification.retry", **args) == submitted
                assert (await reconcile(client, seed, "unseen-after-restart"))["status"] != "SUCCEEDED"
                for job_id in ids:
                    assert (await cli(client, "job.status", job_id=job_id))["status"] == "UNKNOWN"
                next_seq, _ = event_for_job(daemon, ids[-1])
                newest = seed | {"current_revision": verification(daemon, seed)["revision"]}
                no_exit = await submit_decision(client, newest, "reject-inherited-diagnostic", {
                    "previous_job_id": ids[-1], "completed_event_seq": next_seq,
                })
                assert no_exit.returncode != 0
                repo.hide_verification_ref = False
                confirmed = await reconcile(client, seed, "exact-after-restart")
                assert confirmed["status"] == "SUCCEEDED"
                assert confirmed["result"]["result"]["tested_sha"] == seed["tested_sha"]
                for job_id in ids:
                    final = await cli(client, "job.status", job_id=job_id)
                    assert final["status"] == "SUCCEEDED"
                    assert final["result"]["result"]["operation_id"] == seed["operation_id"]
                assert event_for_job(daemon, ids[1]) == (seed["previous_seq"], seed["previous_event"])
                retained = verification(daemon, seed)
                assert retained["retry"] == seed["previous_retry"]
                assert [item["decision_ref"] for item in retained["retry_attempts"]] == [
                    item["decision_ref"] for item in observed_attempts
                ]
                status = daemon.core.store.db.execute(
                    "SELECT status FROM outbox WHERE scope=? AND id=?", (SCOPE, seed["operation_id"]),
                ).fetchone()
                assert status["status"] == "CONFIRMED"
                assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) == seed["tested_sha"]
                assert repo.proxies == [PROXY]

    asyncio.run(exercise())


@pytest.mark.parametrize("reason", ["bad-evidence", "basis", "transport"])
def test_followup_binding_and_current_inputs_are_required(followup_case, monkeypatch, reason):
    seed = followup_case
    configure_proxy(seed)
    repo = FollowupRemote(seed)

    async def exercise():
        async with asyncio.timeout(15), running(seed["home"], repo, monkeypatch, proxy_url=PROXY) as (client, daemon):
            old = retry_payload(seed, seed["current_revision"], "reuse-old", FIRST_DECISION)
            await rejected_retry(client, old)
            if reason == "bad-evidence":
                invalid = await submit_decision(client, seed, "stale-event", {
                    "previous_job_id": seed["previous_job"]["job_id"],
                    "completed_event_seq": seed["completed_event_seq"],
                })
                assert invalid.returncode != 0
            else:
                await approved_decision(client, seed, "bound-followup")
                if reason == "transport":
                    configure_proxy(seed, "http://127.0.0.1:43129")
                else:
                    # A different commit with the same tree still changes the approved source.
                    old_head = repo.pulls[3]["head_sha"]
                    tree = git(seed["source"], "rev-parse", f"{old_head}^{{tree}}")
                    changed = git(seed["source"], "commit-tree", tree, "-p", old_head, "-m", "different source")
                    git(seed["source"], "push", str(seed["remote"]), f"{changed}:refs/heads/work/develop")
                    repo.pulls[3]["head_sha"] = changed
                await rejected_retry(client, retry_payload(seed, seed["current_revision"], "stale", "bound-followup"))
            assert verification(daemon, seed)["retry"] == seed["previous_retry"]
            assert not verification(daemon, seed).get("retry_attempts")
            assert repo.pushes == []
            assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) is None
            assert (await cli(client, "job.status", job_id=seed["previous_job"]["job_id"]))["status"] == "UNKNOWN"

    asyncio.run(exercise())


@pytest.mark.parametrize("followup_case", ["no-exit"], indirect=True)
def test_followup_needs_evidence_for_the_previous_git_call(followup_case, monkeypatch):
    seed = followup_case
    configure_proxy(seed)
    repo = FollowupRemote(seed)

    async def exercise():
        async with asyncio.timeout(15), running(seed["home"], repo, monkeypatch, proxy_url=PROXY) as (client, daemon):
            assert (await submit_decision(client, seed, "no-process-evidence")).returncode != 0
            assert not verification(daemon, seed).get("retry_attempts")
            assert repo.pushes == []
            assert (await cli(client, "job.status", job_id=seed["previous_job"]["job_id"]))["status"] == "UNKNOWN"

    asyncio.run(exercise())


def test_existing_ref_only_closes_followup_history_on_exact_match(followup_case, monkeypatch):
    seed = followup_case
    configure_proxy(seed)
    repo = FollowupRemote(seed)

    async def exercise():
        async with asyncio.timeout(15), running(seed["home"], repo, monkeypatch, proxy_url=PROXY) as (client, daemon):
            await approved_decision(client, seed, "followup-ref-race")
            other = seed["phase_base"]
            assert other != seed["tested_sha"]
            set_ref(seed, other)
            reply = await process(client, "verification.retry",
                                  retry_payload(seed, seed["current_revision"], "occupied", "followup-ref-race"))
            if reply.returncode == 0:
                await wait_job(client, json.loads(reply.stdout), {"FAILED", "UNKNOWN"})
            assert repo.branch_head("integrate", seed["ref"].removeprefix("refs/heads/")) == other
            for job_id in (seed["original_job_id"], seed["previous_job"]["job_id"]):
                assert (await cli(client, "job.status", job_id=job_id))["status"] == "UNKNOWN"
            set_ref(seed, seed["tested_sha"])
            assert (await reconcile(client, seed, "present"))["status"] == "SUCCEEDED"
            for job_id in (seed["original_job_id"], seed["previous_job"]["job_id"]):
                assert (await cli(client, "job.status", job_id=job_id))["status"] == "SUCCEEDED"
            assert not verification(daemon, seed).get("retry_attempts")
            assert repo.pushes == []

    asyncio.run(exercise())


if __name__ == "__main__":
    previous_seed = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if sys.argv[2] == "no-exit":
        result = asyncio.run(record_previous_attempt(previous_seed, None))
    else:
        with refusing_proxy() as proxy:
            result = asyncio.run(record_previous_attempt(previous_seed, proxy))
    print(json.dumps(result))
