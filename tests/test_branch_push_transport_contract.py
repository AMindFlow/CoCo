"""M3 branch push through real CLI jobs with a disposable bare Git destination."""

import asyncio
from base64 import b64encode
from contextlib import closing
from itertools import count
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import pytest

from cli.client import request
from controller.errors import DeliveryError
from controller.outputs import resolve_git_output
from controller.storage import Store, canonical

from test_controller_contract import task
from test_execution_contract import ExecutionProject, checkout, git, start_arguments, start_daemon_with_fault
from test_handoff_contract import handoff_job
from test_transport_contract import LocalDelivery, issue_leader_credential, local_delivery, register_project


REF = "refs/heads/feature/work"


class BranchProject(ExecutionProject):
    def __init__(self, daemon, repo):
        self.daemon = daemon
        self.requests = count(1)
        self.write(
            "project.register", expected_absent=True, name="branch-fixture", repository_id="42",
            target_branch="main", workspace=str(repo), policy={},
        )
        self.write(
            "baseline.confirm", expected_revision=0, baseline={"requirements": ["Only the task feature ref may change"]},
            raw_message="Approve the branch fixture.", actor_id="fixture-user",
        )
        state = self.read("project.status")["project"]
        self.write(
            "plan.commit", expected_revision=0, baseline_ref=state["baseline_ref"],
            tasks=[task("work", owned_paths=["artifact.txt"]) | {"kind": "change"}],
        )
        self.write("run.start", expected_revision=0)
        daemon.cli(
            "resources.observe", scope_id="authority", request_id="branch-fixture-host",
            observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"},
        )


FAKE_TRANSPORT = """
import base64
import json
import os
from pathlib import Path
import subprocess
import sys

from controller import git_push
from controller.daemon import main

remote, journal, lose_reply, race = map(Path, sys.argv[1:5])
del sys.argv[1:5]
token = 'coco-test-installation-token-branch-transport'
url = 'https://github.com/Fixture/Bound.git'
run = subprocess.run
original = git_push.GitBranchPush

def record(**fields):
    with journal.open('a') as out:
        out.write(json.dumps(fields) + '\\n')

class Provider:
    git_https_proxy = None

    def identities(self, repository, *, permissions_by_role):
        record(event='identity', repository=repository, roles=permissions_by_role)
        return {'test': {'app_id': 12, 'installation_id': 34, 'token_ref': 'test-ref'}}

class Remote:
    owner, repo = 'Fixture', 'Bound'

    def branch_head(self, role, short):
        record(event='read', role=role, ref=short)
        result = run(['git', '-C', str(remote), 'rev-parse', '--verify', 'refs/heads/' + short], capture_output=True)
        return result.stdout.decode().strip() if result.returncode == 0 else None

    def lease_token(self, role):
        record(event='lease', role=role)
        return token

def factory(repository, *, role, identities, token_provider):
    return Remote()

def flow(store):
    return original(store, provider=Provider(), adapter_factory=factory)

def exchange(argv, *args, **kwargs):
    if url not in argv:
        return run(argv, *args, **kwargs)
    config = Path(argv[3], 'config').read_text()
    expected = base64.b64encode(('x-access-token:' + token).encode()).decode()
    env = kwargs['env']
    lease = next(item for item in argv if item.startswith('--force-with-lease='))
    record(event='push', lease=lease, refspec=argv[-1],
           token_header_matches=env.get('COCO_GIT_PUSH_AUTH_HEADER') == 'Authorization: Basic ' + expected,
           argv_is_clean=not any(token in item or expected in item for item in argv),
           scratch_is_clean='insteadOf' not in config and 'credential' not in config,
           inherited_env_is_clean=all(key not in env for key in ('GITHUB_TOKEN', 'GIT_TRACE_CURL', 'GIT_CONFIG_COUNT')))
    if race.exists():
        ref, competing, previous = json.loads(race.read_text())
        run(['git', '-C', str(remote), 'update-ref', ref, competing, previous], check=True)
    local = ['git', '-C', argv[3], 'push', '--porcelain', '--no-tags', lease, '--', str(remote), argv[-1]]
    result = run(local, *args, **{**kwargs, 'env': {**env, 'GIT_ALLOW_PROTOCOL': 'file'}})
    if lose_reply.exists() and result.returncode == 0:
        private = f'{token} {expected} https://storage.invalid/artifact?sig=fixture-timeout-canary'.encode()
        raise subprocess.TimeoutExpired(argv, 1, output=private, stderr=private)
    return result

git_push.GitBranchPush = flow
git_push.subprocess.run = exchange
main()
"""


@pytest.fixture
def branch_fixture(local_delivery, checkout):
    daemon = local_delivery
    repo, base = checkout
    project = BranchProject(daemon, repo)
    prepared = project.prepare(base)
    revision = prepared["task_revision"]
    worktree = Path(prepared["workspace"])
    invocation = {"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}
    reserved = project.write("subagent.reserve", **project.reservation(project.chain(revision), invocation, revision=revision))
    running = project.write("subagent.begin", **start_arguments(reserved))
    running = project.write("subagent.bind", attempt_id=running["attempt_id"], expected_revision=running["revision"],
                            handle="fixture:git-worker")
    (worktree / "artifact.txt").write_bytes(b"\x00independent branch output\xff")
    git(worktree, "add", "artifact.txt")
    git(worktree, "commit", "-m", "Create verified branch output")
    head = git(worktree, "rev-parse", "HEAD")
    record = project.read("task.get", task_id="work")
    state = project.read("project.status")["project"]
    result = project.write(
        "task.submit_result", attempt_id=running["attempt_id"], expected_revision=revision, execution_ended=True, exit_code=0,
        manifest={
            "schema_version": 1, "project_id": "alpha", "task_id": "work", "task_revision": revision,
            "task_brief_digest": record["brief_digest"], "attempt_id": running["attempt_id"],
            "authority_epoch": state["epoch"], "outcome": "OUTPUT_READY",
            "outputs": [{"kind": "git_commit", "ref": head}],
        },
    )
    assert result["state"] == "OUTPUT_READY"

    remote = daemon.workspace / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare")
    git(repo, "tag", "existing", base)
    git(repo, "push", str(remote), "main", "refs/tags/existing")
    git(repo, "branch", "unrelated", base)
    hook_marker = daemon.workspace / "source-hook-ran"
    hook = repo / ".git/hooks/pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\ntouch "{hook_marker}"\n', encoding="utf-8")
    hook.chmod(0o700)
    git(repo, "config", "url.file:///ignored-fixture.insteadOf", "https://github.com/")
    journal = daemon.workspace / "transport.jsonl"
    lose_reply = daemon.workspace / "lose-reply"
    race = daemon.workspace / "competing-writer"
    daemon.close()
    start_daemon_with_fault(daemon, FAKE_TRANSPORT, *(str(item) for item in (remote, journal, lose_reply, race)))
    return daemon, project, repo, base, worktree, head, remote, journal, lose_reply, race, hook_marker


def push(project, daemon, name):
    current = project.read("task.get", task_id="work")
    return handoff_job(daemon, "branch.push", scope_id="alpha", task_id="work", request_id=name,
                       expected_revision=current["revision"])


def outbox_statuses(daemon):
    with closing(sqlite3.connect((daemon.home / "state.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        return dict(db.execute("SELECT id,status FROM outbox WHERE kind LIKE '%branch_push%' OR kind LIKE 'branch.push%'"))


def trace(journal, event):
    return [row for line in journal.read_text().splitlines() if (row := json.loads(line))["event"] == event]


def test_branch_push_lost_reply_reconciles_both_jobs_and_handoff_objects(branch_fixture):
    daemon, project, repo, _, _, head, remote, journal, lose_reply, _, hook_marker = branch_fixture
    lose_reply.touch()
    before = project.read("task.get", task_id="work")
    original = {"scope_id": "alpha", "task_id": "work", "expected_revision": before["revision"], "request_id": "first"}
    uncertain = handoff_job(daemon, "branch.push", **original)
    assert uncertain["status"] == "UNKNOWN"
    assert uncertain["error"]["code"] == "OPERATION_UNKNOWN"
    assert uncertain["git_push_diagnostic"] == {"reason": "timeout"}
    assert git(remote, "rev-parse", REF) == head
    initial_rows = outbox_statuses(daemon)
    assert initial_rows[uncertain["job_id"]] == "UNKNOWN"
    assert list(initial_rows.values()).count("UNKNOWN") == 2
    assert daemon.cli("branch.push", **original)["job_id"] == uncertain["job_id"]
    assert len(trace(journal, "push")) == 1

    fresh = handoff_job(daemon, "branch.push", **(original | {"request_id": "new-while-unknown"}))
    assert fresh["status"] == "UNKNOWN"
    absent_intent = handoff_job(
        daemon, "branch.push.reconcile", scope_id="alpha", task_id="work", request_id="check-unlaunched",
        original_request_id="new-while-unknown",
    )
    assert absent_intent["status"] == "FAILED"
    assert absent_intent["error"]["code"] == "BRANCH_PUSH_NOT_DISPATCHED"
    assert daemon.cli("job.status", scope_id="alpha", job_id=fresh["job_id"])["status"] == "FAILED"

    reconciled = handoff_job(
        daemon, "branch.push.reconcile", scope_id="alpha", task_id="work", request_id="check-first",
        original_request_id="first",
    )
    assert reconciled["status"] == "SUCCEEDED", reconciled
    original_job = daemon.cli("job.status", scope_id="alpha", job_id=uncertain["job_id"])
    assert original_job["status"] == "SUCCEEDED"
    assert original_job["git_push_diagnostic"] == uncertain["git_push_diagnostic"]
    receipt = reconciled["result"]["result"]
    assert original_job["result"]["result"]["operation_id"] == receipt["operation_id"]
    states = outbox_statuses(daemon)
    assert states[receipt["operation_id"]] == states[uncertain["job_id"]] == states[reconciled["job_id"]] == "CONFIRMED"
    assert states[fresh["job_id"]] == states[absent_intent["job_id"]] == "REJECTED"
    (written,) = trace(journal, "push")
    assert written["lease"] == f"--force-with-lease={REF}:"
    assert written["refspec"] == f"{head}:{REF}"
    assert all(written[key] for key in ("token_header_matches", "argv_is_clean", "scratch_is_clean", "inherited_env_is_clean"))
    assert trace(journal, "lease") == [{"event": "lease", "role": "test"}]
    assert not hook_marker.exists()
    assert git(repo, "status", "--porcelain") == ""
    assert set(git(remote, "for-each-ref", "--format=%(refname)").splitlines()) == {REF, "refs/heads/main", "refs/tags/existing"}
    assert project.read("recover.plan")["remote_operations_to_reconcile"] == []

    register_project(daemon, "foreign")
    other_token = issue_leader_credential(daemon, "foreign")
    with pytest.raises(DeliveryError) as wrong_project:
        asyncio.run(request("branch.push", original | {"request_id": "foreign-token"}, home=daemon.home, token=other_token))
    assert wrong_project.value.code == "PERMISSION_REQUIRED"
    assert len(trace(journal, "push")) == 1

    with closing(sqlite3.connect((daemon.home / "state.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        (diagnostic,) = db.execute("SELECT json_extract(data,'$.git_push_diagnostic') FROM outbox WHERE id=?",
                                   (receipt["operation_id"],)).fetchone()
        assert json.loads(diagnostic) == {"reason": "timeout"}
        persisted = "\n".join(db.iterdump()) + daemon.log.read_text() + journal.read_text()
    token = "coco-test-installation-token-branch-transport"
    basic = b64encode(("x-access-token:" + token).encode()).decode()
    assert token not in persisted and basic not in persisted
    assert "fixture-timeout-canary" not in persisted
    verify_portability(daemon, project, receipt)


def verify_portability(source, project, receipt):
    key = source.workspace / "branch-handoff.key"
    created = handoff_job(source, "handoff.keygen", scope_id="authority", request_id="branch-handoff-key", key_file=str(key))
    assert created["status"] == "SUCCEEDED", created
    bundle = source.workspace / "branch-handoff.coco"
    state = project.read("project.status")["project"]
    exported = handoff_job(
        source, "handoff.export", scope_id="alpha", request_id="branch-handoff-export", expected_revision=state["revision"],
        destination=str(bundle), key_file=str(key),
    )
    assert exported["status"] == "SUCCEEDED", exported
    workspace = source.workspace / "restored-fixture"
    workspace.mkdir()
    with TemporaryDirectory(prefix="cc-") as directory:
        target = LocalDelivery(Path(directory), workspace, source.resources)
        try:
            target.start()
            imported = handoff_job(
                target, "handoff.import", scope_id="authority", request_id="branch-handoff-import", expected_absent=True,
                source=str(bundle), target_project_id="restored", key_file=str(key),
            )
            assert imported["status"] == "SUCCEEDED", imported
            plan = target.cli("recover.plan", scope_id="restored")
            assert plan["authority_status"] == "RECOVERY_READ_ONLY"
            assert any(fact.get("operation_id") == receipt["operation_id"] for fact in plan["remote_facts"])
            assert plan["remote_operations_to_reconcile"] == []
            git_ref = receipt["git_output_receipt_ref"]
            copied = target.cli("object.get", scope_id="restored", object_ref=git_ref)["content"]
            assert copied == project.read("object.get", object_ref=git_ref)["content"]
            (patch,) = json.loads(copied)["objects"]
            assert target.cli("object.get", scope_id="restored", object_ref=patch["ref"])["content"] == project.read(
                "object.get", object_ref=patch["ref"]
            )["content"]
        finally:
            target.close()


def test_branch_push_rejects_foreign_first_ref_and_incremental_cas_race(branch_fixture):
    daemon, project, repo, base, worktree, head, remote, journal, _, race, _ = branch_fixture
    git(worktree, "push", str(remote), f"{head}:{REF}")
    foreign = push(project, daemon, "foreign-branch")
    assert foreign["status"] == "FAILED"
    assert foreign["error"]["code"] == "BRANCH_REMOTE_CONFLICT"
    assert not trace(journal, "push")
    assert outbox_statuses(daemon)[foreign["job_id"]] == "REJECTED"

    git(remote, "update-ref", "-d", REF, head)
    initial = push(project, daemon, "first-owned-branch")
    assert initial["status"] == "SUCCEEDED", initial
    first_receipt = initial["result"]["result"]
    assert git(remote, "rev-parse", REF) == head

    # Arrange a subsequent verified result for the same task ref. The product's Git
    # verifier builds the new receipt before the fixture updates the task record.
    daemon.close()
    (worktree / "artifact.txt").write_text("The next verified version.\n", encoding="utf-8")
    git(worktree, "add", "artifact.txt")
    git(worktree, "commit", "-m", "Create next task output")
    newer = git(worktree, "rev-parse", "HEAD")
    with closing(Store(daemon.home)) as store:
        current = store.get("alpha", "task", "work")
        project_record = store.get("alpha", "project", "alpha")
        normalized = resolve_git_output(store, project_record, current, newer)
        object_ref = store.object_put("alpha", canonical({"outputs": [normalized]}))
        store.put("alpha", "task", "work", {**current, "output_manifest_ref": object_ref,
                  "verified_git_commits": [newer], "required_object_refs": [normalized["ref"], *normalized["required_object_refs"]]},
                  current["revision"])
    # The competitor branches from the previously confirmed head and advances
    # only after CoCo's remote observation, at the actual push transport.
    prior_tree = git(repo, "rev-parse", f"{head}^{{tree}}")
    competitor = git(repo, "commit-tree", prior_tree, "-p", head, "-m", "Competing branch update")
    git(remote, "fetch", "--no-tags", str(repo), competitor)
    race.write_text(json.dumps([REF, competitor, head]), encoding="utf-8")
    lose_reply = daemon.workspace / "lose-reply"
    start_daemon_with_fault(daemon, FAKE_TRANSPORT, *(str(item) for item in (remote, journal, lose_reply, race)))
    conflict = push(project, daemon, "race-incremental-update")

    assert conflict["status"] == "FAILED"
    assert conflict["error"]["code"] == "BRANCH_REMOTE_CONFLICT"
    assert git(remote, "rev-parse", REF) == competitor
    assert trace(journal, "push")[-1]["lease"] == f"--force-with-lease={REF}:{head}"
    states = outbox_statuses(daemon)
    assert states[first_receipt["operation_id"]] == "CONFIRMED"
    assert states[conflict["job_id"]] == "REJECTED"
    assert "UNKNOWN" not in states.values()
    assert git(repo, "rev-parse", "HEAD") == base
