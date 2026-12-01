"""FR-061/064 planned handoff through separate Controller homes and Git checkouts."""

import json
import os
from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from shutil import copy
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from test_controller_contract import task
from test_execution_contract import checkout, git, start_arguments, start_daemon_with_fault
from test_handoff_contract import assert_read_only_writer_boundary, handoff_job
from test_paired_handoff_transport_contract import rejected
from test_transport_contract import LocalDelivery, issue_leader_credential, register_project


REPO = 123
HEADER = b"CoCoProjectExport\x01"
SIGNATURE_DOMAIN = b"CoCo/planned-handoff/v1\x00"
PRIVATE_CANARY = "fixture-private-key-do-not-export"


DAEMON = """
import asyncio, json, os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from adapters import github, github_auth
from controller.daemon import Daemon, main
from controller.storage import Store

remote, journal = map(Path, sys.argv[1:3])
fault = sys.argv[3]
sys.argv[1:4] = []

def http(method, url, headers, body):
    route = urlsplit(url)
    assert route.scheme == 'https' and route.netloc == 'api.github.com'
    path = route.path
    with journal.open('a', encoding='utf-8') as log:
        log.write(json.dumps([method, path, json.loads(body) if body else None]) + '\\n')
    if method == 'POST':
        assert path == '/app/installations/17/access_tokens'
        assert headers['Authorization'] == 'Bearer fixture-jwt'
        assert json.loads(body) == {'repository_ids': [123], 'permissions': {'contents': 'read'}}
        value = {'token': 'fixture-installation-read-token', 'repository_selection': 'selected',
                 'expires_at': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                 'repositories': [{'id': 123}], 'permissions': {'contents': 'read'}}
        return 201, {}, json.dumps(value).encode()
    assert method == 'GET' and headers['Authorization'] == 'Bearer fixture-installation-read-token'
    if path == '/repositories/123':
        value = {'id': 123, 'owner': {'login': 'owner'}, 'name': 'repo'}
    else:
        assert path == '/repos/owner/repo/git/ref/heads/main', (method, path)
        value = {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': remote.read_text().strip()}}
    return 200, {}, json.dumps(value).encode()

github._http = github_auth._http = http
github_auth._jwt = lambda *args: 'fixture-jwt'

if fault == 'before-apply-commit':
    put = Store.put
    def crash_after_staging_authority(self, scope, kind, key, value, expected):
        result = put(self, scope, kind, key, value, expected)
        if scope == key == 'restored' and kind == 'project' and result['authority_status'] == 'ACTIVE':
            assert self.db.in_transaction
            os._exit(72)
        return result
    Store.put = crash_after_staging_authority

if fault.startswith('after-'):
    command = {'after-apply-commit': 'recover.apply', 'after-prepare-commit': 'handoff.prepare'}[fault]
    handle = Daemon.handle
    async def lose_reply(self, reader, writer):
        line = await reader.readline()
        if json.loads(line).get('command') == command:
            send = writer.write
            def crash_after_commit(data):
                if json.loads(data)['ok']:
                    os._exit(73)
                send(data)
            writer.write = crash_after_commit
        incoming = asyncio.StreamReader()
        incoming.feed_data(line)
        incoming.feed_eof()
        return await handle(self, incoming, writer)
    Daemon.handle = lose_reply

main()
"""


def private_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


def remote_daemon(daemon, remote, fault=""):
    daemon.close()
    start_daemon_with_fault(daemon, DAEMON, str(remote), str(daemon.workspace / "github.jsonl"), fault)


def calls(daemon):
    journal = daemon.workspace / "github.jsonl"
    return [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []


def project_status(daemon, scope="alpha"):
    return daemon.cli("project.status", scope_id=scope)["project"]


def write(daemon, command, request_id, *, scope="alpha", **data):
    return daemon.cli(command, scope_id=scope, request_id=request_id, **data)["result"]


@pytest.fixture
def pair(tmp_path, checkout):
    repo, commit = checkout
    git(repo, "remote", "add", "origin", "https://github.com/owner/repo.git")
    remote = tmp_path / "remote-sha"
    remote.write_text(commit)
    source_workspace = tmp_path / "source-workspace"
    target_workspace = tmp_path / "target-workspace"
    source_workspace.mkdir()
    target_workspace.mkdir()
    target_repo = target_workspace / "repo"
    git(target_workspace, "clone", "--no-local", str(repo), str(target_repo))
    git(target_repo, "remote", "set-url", "origin", "https://github.com/owner/repo.git")
    source_resources = source_workspace / "orchestrator.json"
    target_resources = target_workspace / "orchestrator.json"
    for path, model, maximum in ((source_resources, "source-model", 1), (target_resources, "target-model", 2)):
        private_json(path, {"g": {"maxConcurrent": maximum,
                        "pool": {"test": [{"model": model, "effort": "high", "harness": "fixture"}]}}})

    with TemporaryDirectory(prefix="cc-src-") as source_home, TemporaryDirectory(prefix="cc-dst-") as target_home:
        source = LocalDelivery(Path(source_home), source_workspace, source_resources)
        target = LocalDelivery(Path(target_home), target_workspace, target_resources)
        for daemon in (source, target):
            private_json(daemon.home / "github-apps.json", {"schema_version": 1, "apps": {"leader": {
                "app_id": 4, "installation_id": 17, "private_key_path": "unused-test-key", "repository_ids": [REPO],
                "permissions": {"contents": "write", "pull_requests": "write"}}}})
        try:
            remote_daemon(source, remote)
            remote_daemon(target, remote)
            write(source, "project.register", "source-project", expected_absent=True, name="portable-source",
                  repository_id=str(REPO), target_branch="main", workspace=str(repo),
                  policy={"fixture": {"private_key": PRIVATE_CANARY}})
            write(source, "baseline.confirm", "source-baseline", expected_revision=0,
                  baseline={"requirements": ["Portable source requirement"]},
                  raw_message="Approve the fixture requirement.", actor_id="fixture-user")
            source_state = project_status(source)
            write(source, "plan.commit", "source-plan", expected_revision=0,
                  baseline_ref=source_state["baseline_ref"], tasks=[task("work")])
            write(source, "run.start", "source-run", expected_revision=0)
            token = issue_leader_credential(source, "alpha")
            checkpoint = write(source, "checkpoint.create", "source-checkpoint",
                               expected_revision=project_status(source)["revision"])["checkpoint_id"]
            receiver = target.cli("handoff.authority", scope_id="authority", request_id="receiver")
            assert "ed25519_public_key" not in receiver
            key = source_workspace / "handoff.key"
            key_job = handoff_job(source, "handoff.keygen", scope_id="authority", request_id="source-key", key_file=str(key))
            assert key_job["status"] == "SUCCEEDED", key_job
            yield SimpleNamespace(source=source, target=target, repo=repo, target_repo=target_repo, commit=commit,
                                  remote=remote, target_id=receiver["authority_id"], checkpoint=checkpoint,
                                  key=key, token=token)
        finally:
            source.close()
            target.close()


def pause(pair):
    write(pair.source, "run.pause", "source-pause", expected_revision=project_status(pair.source)["control_revision"])


def pair_signer(pair):
    signer = pair.source.cli("handoff.authority", scope_id="authority", request_id="signer", signing_identity=True)
    public_key = b64decode(signer["ed25519_public_key"], validate=True)
    assert len(public_key) == 32
    assert signer["public_key_fingerprint"] == "sha256:" + sha256(public_key).hexdigest()
    private_json(pair.target.home / "recovery-sources.json", {
        signer["authority_id"]: {"ed25519_public_key": signer["ed25519_public_key"]},
    })
    return signer


def prepare_input(pair, request_id):
    return {"scope_id": "alpha", "request_id": request_id, "transport": "portable",
            "target_authority_id": pair.target_id, "target_project_id": "restored",
            "expected_revision": project_status(pair.source)["revision"]}


def export(pair, name, receipt=None):
    bundle = pair.source.workspace / f"{name}.coco"
    binding = {} if receipt is None else {"prepare_id": receipt["prepare_id"]}
    job = handoff_job(pair.source, "handoff.export", scope_id="alpha", request_id=f"export-{name}",
                      expected_revision=project_status(pair.source)["revision"], destination=str(bundle),
                      key_file=str(pair.key), **binding)
    assert job["status"] == "SUCCEEDED", job
    # Separate fixture channels represent the user's independent transfers to the receiver.
    received = pair.target.workspace / f"incoming-{name}.coco"
    received_key = pair.target.workspace / "private" / "received.key"
    received_key.parent.mkdir(mode=0o700, exist_ok=True)
    copy(bundle, received)
    copy(pair.key, received_key)
    return received, received_key


def contents(bundle, key):
    raw = bundle.read_bytes()
    assert raw.startswith(HEADER)
    return json.loads(AESGCM(key.read_bytes()).decrypt(raw[len(HEADER):len(HEADER) + 12], raw[len(HEADER) + 12:], HEADER))


def unsigned_digest(snapshot):
    unsigned = {name: value for name, value in snapshot.items() if name not in {"snapshot_digest", "prepared_handoff_signature"}}
    encoded = json.dumps(unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return sha256(encoded).hexdigest()


def import_bundle(pair, bundle, key, request_id, namespace="restored"):
    return handoff_job(pair.target, "handoff.import", scope_id="authority", request_id=request_id,
                       expected_absent=True, key_file=str(key), source=str(bundle), target_project_id=namespace)


def attach(pair, namespace="restored"):
    imported = project_status(pair.target, namespace)
    assert imported["workspace"] is None and imported["authority_status"] == "RECOVERY_READ_ONLY", imported
    assert_read_only_writer_boundary(imported)
    attached = write(pair.target, "project.attach", f"attach-{namespace}", scope=namespace,
                     expected_revision=imported["revision"], workspace=str(pair.target_repo))
    pair.target.cli("resources.observe", scope_id="authority", request_id=f"observe-{namespace}",
                    observation={"signal": "HOST_EXPOSED", "source": "portable-target", "harness": "fixture"})
    return {"scope_id": namespace, "expected_revision": attached["revision"], "checkpoint_id": pair.checkpoint}


def assert_read_only(daemon, scope):
    state = project_status(daemon, scope)
    assert state["authority_status"] == "RECOVERY_READ_ONLY", state
    assert_read_only_writer_boundary(state)
    rejected(daemon, "credential.issue", "AUTHORITY_LOST", scope_id=scope, request_id=f"cred-in-{scope}",
             role="leader", identity="fixture-leader")
    return state


def assert_no_remote_writes(daemon):
    assert all(method == "GET" or path == "/app/installations/17/access_tokens" for method, path, _ in calls(daemon))


def test_portable_handoff_activates_once_with_source_unreachable(pair):
    register_project(pair.source, "beta")
    signer = pair_signer(pair)
    pause(pair)
    prepare = prepare_input(pair, "portable-prepare")
    receipt = pair.source.cli("handoff.prepare", **prepare)
    assert receipt["authority_status"] == "RELINQUISHED" and receipt["checkpoint_id"] == pair.checkpoint
    assert receipt["source_public_key_fingerprint"] == signer["public_key_fingerprint"]
    assert (receipt["repository_id"], receipt["target_branch"], receipt["target_head_sha"]) == (str(REPO), "main", pair.commit)
    fenced = project_status(pair.source)
    assert_read_only_writer_boundary(fenced)
    rejected(pair.source, "credential.issue", "AUTHORITY_LOST", scope_id="alpha", request_id="source-fenced-credential",
             role="leader", identity="fixture-leader")
    assert write(pair.source, "object.put", "unrelated-project-still-writable", scope="beta", content="Keep working")

    bundle, key = export(pair, "first", receipt)
    again, _ = export(pair, "again", receipt)
    snapshot = contents(bundle, key)
    assert contents(again, key) == snapshot
    assert all(receipt[name] == value for name, value in snapshot["prepared_handoff"].items())
    digest = snapshot["snapshot_digest"]
    assert unsigned_digest(snapshot) == digest
    signature = b64decode(snapshot["prepared_handoff_signature"], validate=True)
    Ed25519PublicKey.from_public_bytes(b64decode(signer["ed25519_public_key"], validate=True)).verify(
        signature, SIGNATURE_DOMAIN + bytes.fromhex(digest),
    )
    clear = json.dumps(snapshot).encode() + b"".join(b64decode(item["data"]) for item in snapshot["objects"].values())
    assert not any(value in clear for value in (str(pair.repo).encode(), str(pair.source.home).encode(),
                                               pair.token.encode(), PRIVATE_CANARY.encode(), b"source-model", b"fixture-beta"))
    assert key.read_bytes() not in clear and b64encode(key.read_bytes()) not in clear
    for path in (bundle, key):
        assert path.stat().st_mode & 0o077 == 0

    pair.source.close()
    hidden_home = pair.source.home.with_name(pair.source.home.name + "-offline")
    hidden_repo = pair.repo.with_name(pair.repo.name + "-offline")
    pair.source.home.rename(hidden_home)
    pair.repo.rename(hidden_repo)
    try:
        imported = import_bundle(pair, bundle, key, "portable-import")
        assert imported["status"] == "SUCCEEDED", imported
        apply = attach(pair)
        before = assert_read_only(pair.target, "restored")
        before_calls = len(calls(pair.target))
        pair.remote.write_text("e" * 40)
        drift = pair.target.cli_process("recover.apply", apply | {"request_id": "drift"})
        assert drift.returncode and project_status(pair.target, "restored") == before, drift.stdout
        assert ["GET", "/repos/owner/repo/git/ref/heads/main", None] in calls(pair.target)[before_calls:]
        pair.remote.write_text(pair.commit)

        def activate(request_id):
            return pair.target.cli_process("recover.apply", apply | {"request_id": request_id})

        request_ids = ["competing-apply-1", "competing-apply-2"]
        with ThreadPoolExecutor(2) as workers:
            replies = list(workers.map(activate, request_ids))
        winners = [(request_id, reply) for request_id, reply in zip(request_ids, replies) if reply.returncode == 0]
        assert len(winners) == 1, [(reply.stdout, reply.stderr) for reply in replies]
        winning_request, reply = winners[0]
        active = project_status(pair.target, "restored")
        assert active["authority_status"] == "ACTIVE" and active["epoch"] == fenced["epoch"] + 1, active
        assert active["workspace"] == str(pair.target_repo) and active["control_status"] == "RUNNING", active
        assert json.loads(activate(winning_request).stdout) == json.loads(reply.stdout)
        assert project_status(pair.target, "restored") == active
        view = pair.target.cli("resources.candidates", scope_id="restored", role="test", config_groups=["g"])
        assert view["capacity_by_group"]["g"]["available_for_admission"] == 2
        revision = pair.target.cli("task.get", scope_id="restored", task_id="work")["task_revision"]
        chain = write(pair.target, "subagent.plan_chain", "restored-chain", scope="restored", task_id="work",
                      expected_revision=revision, config_groups=["g"], ordered_option_ids=[view["candidates"][0]["option_id"]],
                      selection_reason="Use the receiver's local configuration.")
        held = write(pair.target, "subagent.reserve", "restored-reserve", scope="restored", task_id="work",
                     expected_revision=revision, chain_id=chain["chain_id"], requested_model="target-model", requested_effort="high",
                     invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"})
        assert held["state"] == "RESERVED", held
    finally:
        hidden_home.rename(pair.source.home)
        hidden_repo.rename(pair.repo)
    remote_daemon(pair.source, pair.remote)
    assert project_status(pair.source)["authority_status"] == "RELINQUISHED"
    rejected(pair.source, "run.resume", "AUTHORITY_LOST", scope_id="alpha", request_id="fenced-after-target",
             expected_revision=fenced["control_revision"])
    for daemon in (pair.source, pair.target):
        assert_no_remote_writes(daemon)


def test_portable_handoff_needs_quiescence_and_the_paired_signer(pair):
    signer = pair_signer(pair)
    pair.source.cli("resources.observe", scope_id="authority", request_id="observe-source",
                    observation={"signal": "HOST_EXPOSED", "source": "portable-source", "harness": "fixture"})
    options = pair.source.cli("resources.candidates", scope_id="alpha", role="test", config_groups=["g"])
    chain = write(pair.source, "subagent.plan_chain", "source-chain", task_id="work", expected_revision=1,
                  config_groups=["g"], ordered_option_ids=[options["candidates"][0]["option_id"]],
                  selection_reason="Test the live-writer handoff gate.")
    reservation = write(pair.source, "subagent.reserve", "source-reserve", task_id="work", expected_revision=1,
                        chain_id=chain["chain_id"], requested_model="source-model", requested_effort="high",
                        invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"})
    begun = write(pair.source, "subagent.begin", "source-begin", **start_arguments(reservation))
    attempt = write(pair.source, "subagent.bind", "source-bind", attempt_id=begun["attempt_id"],
                    expected_revision=begun["revision"], handle="fixture:live-portable-writer")
    assert attempt["state"] == "RUNNING"
    pause(pair)
    paused = project_status(pair.source)
    assert paused["control_status"] == "PAUSED"
    rejected(pair.source, "handoff.prepare", "HANDOFF_SOURCE_NOT_QUIESCENT", **prepare_input(pair, "while-live"))
    assert project_status(pair.source) == paused
    assert pair.source.cli("subagent.status", scope_id="alpha", attempt_id=attempt["attempt_id"])["state"] == "RUNNING"

    old, key = export(pair, "legacy")
    imported = import_bundle(pair, old, key, "legacy-import", "legacy")
    assert imported["status"] == "SUCCEEDED", imported
    legacy_apply = attach(pair, "legacy")
    initial = assert_read_only(pair.target, "legacy")
    rejected(pair.target, "recover.apply", "AUTHORITY_SOURCE_UNVERIFIED", request_id="legacy-apply", **legacy_apply)
    assert project_status(pair.target, "legacy") == initial

    write(pair.source, "subagent.confirm_exit", "source-confirm-exit", attempt_id=attempt["attempt_id"],
          expected_revision=attempt["revision"], exit_code=1, evidence_ref="fixture:verified-writer-exit")
    receipt = pair.source.cli("handoff.prepare", **prepare_input(pair, "after-drain"))
    bundle, key = export(pair, "signed", receipt)
    original = contents(bundle, key)
    modified = pair.target.workspace / "modified-ciphertext.coco"
    encrypted = bundle.read_bytes()
    modified.write_bytes(encrypted[:-1] + bytes([encrypted[-1] ^ 1]))
    modified.chmod(0o600)
    damaged = import_bundle(pair, modified, key, "modified-ciphertext")
    assert damaged["status"] == "FAILED" and damaged["error"]["code"] == "RECOVERY_AUTHENTICATION_FAILED", damaged
    malicious_signer = Ed25519PrivateKey.generate()
    malicious_public = malicious_signer.public_key().public_bytes_raw()
    for mode in ("changed-snapshot", "unpaired-signature"):
        forged = {**original, "prepared_handoff": dict(original["prepared_handoff"])}
        if mode == "changed-snapshot":
            forged["prepared_handoff"]["target_head_sha"] = "f" * 40
        else:
            forged["prepared_handoff"]["source_public_key_fingerprint"] = "sha256:" + sha256(malicious_public).hexdigest()
        forged["snapshot_digest"] = unsigned_digest(forged)
        if mode == "unpaired-signature":
            signature = malicious_signer.sign(SIGNATURE_DOMAIN + bytes.fromhex(forged["snapshot_digest"]))
            forged["prepared_handoff_signature"] = b64encode(signature).decode("ascii")
        nonce = os.urandom(12)
        forged_bundle = pair.target.workspace / f"{mode}.coco"
        forged_bundle.write_bytes(HEADER + nonce + AESGCM(key.read_bytes()).encrypt(nonce, json.dumps(forged).encode(), HEADER))
        forged_bundle.chmod(0o600)
        denied = import_bundle(pair, forged_bundle, key, mode)
        assert denied["status"] == "FAILED" and denied["error"]["code"] == "AUTHORITY_SOURCE_UNVERIFIED", denied
        assert pair.target.cli_process("project.status", {"scope_id": "restored"}).returncode != 0

    denied = import_bundle(pair, bundle, key, "wrong-namespace", "different")
    assert denied["status"] == "FAILED" and denied["error"]["code"] == "RECOVERY_BUNDLE_INVALID", denied
    assert pair.target.cli_process("project.status", {"scope_id": "different"}).returncode != 0
    with TemporaryDirectory(prefix="cc-other-") as home:
        stranger = LocalDelivery(Path(home), pair.target.workspace, pair.target.resources)
        try:
            stranger.start()
            identity = stranger.cli("handoff.authority", scope_id="authority", request_id="stranger")
            assert identity["authority_id"] != pair.target_id
            private_json(stranger.home / "recovery-sources.json", {
                signer["authority_id"]: {"ed25519_public_key": signer["ed25519_public_key"]},
            })
            denied = handoff_job(stranger, "handoff.import", scope_id="authority", request_id="wrong-authority",
                                 expected_absent=True, key_file=str(key), source=str(bundle), target_project_id="restored")
            assert denied["status"] == "FAILED" and denied["error"]["code"] == "AUTHORITY_TARGET_CONFLICT", denied
            assert stranger.cli_process("project.status", {"scope_id": "restored"}).returncode != 0
        finally:
            stranger.close()
    valid = import_bundle(pair, bundle, key, "valid-signed")
    assert valid["status"] == "SUCCEEDED", valid
    assert_read_only(pair.target, "restored")
    activate = attach(pair)
    result = pair.target.cli("recover.apply", request_id="activate-after-rejections", **activate)
    assert result["authority_status"] == "ACTIVE", result
    assert_no_remote_writes(pair.target)


@pytest.mark.parametrize("fault", ["before-apply-commit", "after-apply-commit"])
def test_portable_handoff_restarts_at_the_original_authority_transition(pair, fault):
    pair_signer(pair)
    pause(pair)
    prepare = prepare_input(pair, "durable-prepare")
    if fault == "before-apply-commit":
        remote_daemon(pair.source, pair.remote, "after-prepare-commit")
        lost = pair.source.cli_process("handoff.prepare", prepare)
        assert lost.returncode != 0 and pair.source.daemon.wait(timeout=5) == 73, (lost.stdout, lost.stderr)
        remote_daemon(pair.source, pair.remote)
        assert project_status(pair.source)["authority_status"] == "RELINQUISHED"
    receipt = pair.source.cli("handoff.prepare", **prepare)
    assert receipt["authority_status"] == "RELINQUISHED"
    assert pair.source.cli("handoff.prepare", **prepare) == receipt

    bundle, key = export(pair, "restart", receipt)
    pair.source.close()
    imported = import_bundle(pair, bundle, key, "restart-import")
    assert imported["status"] == "SUCCEEDED", imported
    apply = attach(pair) | {"request_id": "durable-apply"}
    remote_daemon(pair.target, pair.remote, fault)
    interrupted = pair.target.cli_process("recover.apply", apply)
    exit_status = 72 if fault == "before-apply-commit" else 73
    assert interrupted.returncode != 0 and pair.target.daemon.wait(timeout=5) == exit_status, (interrupted.stdout, interrupted.stderr)
    remote_daemon(pair.target, pair.remote)
    if fault == "before-apply-commit":
        assert_read_only(pair.target, "restored")
    else:
        assert project_status(pair.target, "restored")["authority_status"] == "ACTIVE"
    replay = pair.target.cli("recover.apply", **apply)
    assert replay["authority_status"] == "ACTIVE" and replay["checkpoint_id"] == pair.checkpoint, replay
    after = project_status(pair.target, "restored")
    assert after["epoch"] == receipt["fenced_epoch"] + 1, after
    assert pair.target.cli("recover.apply", **apply) == replay
    assert project_status(pair.target, "restored") == after
    assert_no_remote_writes(pair.target)
