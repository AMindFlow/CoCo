"""Public CLI contract for resuming one Test task on its new phase base."""

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

from controller import github_runtime, git_push
from controller.daemon import Daemon
from controller.errors import DeliveryError
from controller.git_push import _GitPushUnconfirmed
from controller.project_policy import validate_profile
from controller.storage import Store, canonical, digest
from test_git_push_dev import BranchPushTest, git
from test_transport_contract import LocalDelivery


SCOPE = "p"
TEST_TASK = "t"
DEV_TASK = "dev"
TEST_PR = 1
DEV_PR = 2


class AppProvider:
    git_https_proxy = None

    def __init__(self, token):
        self.token = token

    def identities(self, repository_id, *, permissions_by_role=None):
        assert repository_id == 42
        roles = permissions_by_role or {"test": {"contents": "read"}, "integrate": {"contents": "read"}}
        return {role: {"app_id": 12, "installation_id": 34, "token_ref": f"{role}-fixture"}
                for role in roles}


class PhaseRemote:
    owner = "Canonical"
    repo = "Bound"

    def __init__(self, bare, pulls, token):
        self.bare = Path(bare)
        self.pulls = pulls
        self.token = token
        self.pushes = []
        self.verification_pushes = []
        self.ready_posts = []
        self.lose_ready_reply = False
        self.lose_verification_reply = False

    def branch_head(self, role, branch):
        ref = branch if branch.startswith("refs/") else "refs/heads/" + branch
        result = subprocess.run(["git", "-C", str(self.bare), "rev-parse", "--verify", ref],
                                check=False, capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None

    branch_sha = branch_head

    def pull_request(self, role, number):
        pull = dict(self.pulls[number])
        if pull["state"] == "open":
            pull["head_sha"] = self.branch_head(role, pull["head_ref"])
            pull["base_sha"] = self.branch_head("integrate", pull["base_ref"])
        return pull

    def lease_token(self, role):
        assert role in {"test", "integrate"}
        return self.token

    def pull_request_actor(self, role):
        assert role == "test"
        return {"app_id": 12, "actor_login": "fixture-test[bot]"}

    def commit_parents(self, role, sha):
        value = git(self.bare, "show", "-s", "--format=%P", sha)
        return value.split() if value else []

    def commit_tree(self, role, sha):
        return git(self.bare, "rev-parse", f"{sha}^{{tree}}")

    def is_ancestor(self, role, ancestor, descendant):
        result = subprocess.run(["git", "-C", str(self.bare), "merge-base", "--is-ancestor", ancestor, descendant],
                                check=False)
        assert result.returncode in (0, 1)
        return result.returncode == 0

    def compare_diff(self, role, base_sha, head_sha):
        names = git(self.bare, "diff", "--name-status", base_sha, head_sha).splitlines()
        return {"complete": True, "base_sha": base_sha, "head_sha": head_sha,
                "files": [{"filename": row.split("\t", 1)[1], "status": row.split("\t", 1)[0]}
                          for row in names]}

    def pull_files(self, role, number):
        pull = self.pulls[number]
        return self.compare_diff(role, pull["base_sha"], pull["head_sha"])["files"]

    def mark_pull_request_ready(self, intent, marker, *, reconcile_only):
        pull = self.pulls[intent["number"]]
        if reconcile_only:
            return dict(pull) if not pull["draft"] and pull["head_sha"] == intent["head_sha"] else None
        self.ready_posts.append((dict(intent), marker))
        pull["draft"] = False
        pull["operation_marker"] = marker
        if self.lose_ready_reply:
            self.lose_ready_reply = False
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "The fixture lost the ready response")
        return dict(pull)

    def push_verification(self, scratch, url, token, pin, *, proxy_url=None):
        self.verification_pushes.append((url, dict(pin), proxy_url))
        updated = subprocess.run(["git", "-C", str(scratch), "push", str(self.bare),
                                  f"{pin['head_sha']}:{pin['ref']}"],
                                 env={**os.environ, "GIT_ALLOW_PROTOCOL": "file"}, capture_output=True, text=True)
        assert updated.returncode == 0, updated.stderr
        if self.lose_verification_reply:
            self.lose_verification_reply = False
            return "UNKNOWN"
        return "UPDATED"


def sync_fixture(tmp_path):
    fixture = BranchPushTest()
    fixture.setUp()
    store = fixture.store
    base = fixture.base
    old_task = store.get(SCOPE, "task", "t")
    store.put(SCOPE, "task", "t", {**old_task, "role": "test", "state": "VERIFYING"}, old_task["revision"])
    project = store.get(SCOPE, "project", SCOPE)
    spec_profile = validate_profile({"profile_id": "dimension-sdd-v1",
        "issue_link_required_for_implementation": False, "oracle_independence": "separate_attempt"})
    baseline_ref = store.object_put(SCOPE, canonical({"requirements": ["Preserve the Test branch on the approved phase"]}))
    store.put(SCOPE, "spec_snapshot", baseline_ref,
        {"digest": baseline_ref, "content_ref": baseline_ref, "profile_revision": spec_profile["profile_revision"],
         "baseline_ref": baseline_ref}, None)
    store.put(SCOPE, "approval", baseline_ref, {"baseline_ref": baseline_ref,
        "approved_spec_digests": [baseline_ref]}, None)
    project = store.put(SCOPE, "project", SCOPE, {**project,
        "state": "EXECUTING", "control_status": "RUNNING", "epoch": 1, "baseline_ref": baseline_ref,
        "effective_specs_digest": baseline_ref, "spec_profile": spec_profile,
        "policy": {**project.get("policy", {}), "resources": {"config_groups": ["g"]}}}, project["revision"])
    task = store.get(SCOPE, "task", TEST_TASK)
    task_input = {key: value for key, value in task.items() if key != "revision"}
    task_input.update({"goal": "Reconcile this Test result on the verified phase.", "dependencies": [],
        "baseline_ref": baseline_ref, "effective_specs_digest": baseline_ref,
        "spec_workflow_profile": {"revision": spec_profile["profile_revision"]},
        "owned_paths": ["owned"]})
    task_input["brief_digest"] = digest(task_input)
    task = store.put(SCOPE, "task", TEST_TASK, task_input, task["revision"])
    fixture.project = project
    fixture.task = task
    fixture.verify(fixture.head)

    # Establish H0 with the existing tested branch-push path and its confirmed receipt.
    fixture.remote.lease_token = lambda role: fixture.provider.token
    fixture.flow.adapter_factory = lambda repository, *, role, identities, token_provider: fixture.remote
    current_test = store.get(SCOPE, "task", "t")
    pushed = fixture.flow.execute({"scope_id": SCOPE, "task_id": TEST_TASK, "request_id": "test-h0",
                                   "expected_revision": current_test["revision"]}, fixture.caller)["result"]
    h0 = pushed["head_sha"]
    # BranchPushTest installs a process-wide push interceptor; stop only that
    # cleanup before using Git for the phase fixture.
    fixture._cleanups[-1][0]()

    # Create a real protected-phase merge P that includes Develop's path and
    # the approved workflow needed by the reachable verification.prepare path.
    git(fixture.repo, "switch", "-c", "develop/phase", base)
    (fixture.repo / "src").mkdir(exist_ok=True)
    (fixture.repo / "src" / "develop.py").write_text("integrated develop change\n", encoding="utf-8")
    git(fixture.repo, "add", "src/develop.py")
    git(fixture.repo, "commit", "-m", "Develop phase change")
    dev_head = git(fixture.repo, "rev-parse", "HEAD").stdout.strip()
    git(fixture.repo, "switch", "-c", "phase", base)
    git(fixture.repo, "merge", "--no-ff", "-m", "Integrate Develop", dev_head)
    dev_merge = git(fixture.repo, "rev-parse", "HEAD").stdout.strip()
    workflow = fixture.repo / ".github" / "workflows" / "test.yml"
    workflow.parent.mkdir(parents=True, exist_ok=True)
    workflow.write_text("name: test\n", encoding="utf-8")
    git(fixture.repo, "add", ".github/workflows/test.yml")
    git(fixture.repo, "commit", "-m", "Add approved verification workflow")
    phase = git(fixture.repo, "rev-parse", "HEAD").stdout.strip()
    workflow_blob = git(fixture.repo, "rev-parse", f"{phase}:.github/workflows/test.yml").stdout.strip()
    git(fixture.repo, "push", str(fixture.remote_path), f"{phase}:refs/heads/phase/release")
    git(fixture.repo, "push", str(fixture.remote_path), f"{dev_head}:refs/heads/feature/dev")

    project = store.get(SCOPE, "project", SCOPE)
    project = store.put(SCOPE, "project", SCOPE, {**project, "target_branch": "phase/release",
        "policy": {"github": {
                                  "pr_pairs": [{"test_task_id": TEST_TASK, "develop_task_id": DEV_TASK}],
            "verification_checkout": {"workflow_id": 87, "workflow_path": ".github/workflows/test.yml",
                "workflow_blob": workflow_blob, "producer_job": "checkout-evidence", "untrusted_step": "Install dependencies"},
            "verification_checks": ["Test checks"], "combined_verification_required": True,
                                  "pre_review_checks": {"test": ["Test checks"]},
                                  "review_policy_revision": "test-review-v1",
                                  "pre_review_checkout": {"test": {"workflow_id": 87,
                                      "workflow_path": ".github/workflows/test.yml",
                                      "workflow_blob": "b" * 40, "producer_job": "checkout-evidence",
                                      "untrusted_step": "Install dependencies"}},
                              }}}, project["revision"])
    test_task = store.get(SCOPE, "task", TEST_TASK)
    old_attempt = store.get(SCOPE, "attempt", "attempt")
    old_attempt = store.put(SCOPE, "attempt", "attempt", {**old_attempt, "config_group": "g"}, old_attempt["revision"])
    old_pr = {
        "task_id": TEST_TASK, "number": TEST_PR, "remote_id": 101, "role": "test",
        "task_revision": test_task["task_revision"], "task_brief_digest": test_task["brief_digest"],
        "attempt_id": test_task["current_attempt_id"], "head_ref": fixture.short, "head_sha": h0,
        "base_ref": "phase/release", "base_sha": base, "state": "open", "draft": True,
        "review_requests": [], "ci": {"status": "FAIL", "reported_sha": h0, "tested_sha": h0},
    }
    old_pr = store.put(SCOPE, "github_pr", TEST_TASK, old_pr, None)
    dev_attempt_id = "attempt-dev-phase"
    dev_task = store.put(SCOPE, "task", DEV_TASK, {
        "task_id": DEV_TASK, "role": "develop", "kind": "change", "task_revision": 1,
        "brief_digest": "brief-dev", "current_attempt_id": dev_attempt_id, "state": "DONE",
        "owned_paths": ["src"], "verified_git_commits": [dev_head],
    }, None)
    dev_manifest = store.object_put(SCOPE, canonical({"outputs": [{"git": dev_head}]}))
    dev_task = store.put(SCOPE, "task", DEV_TASK, {**dev_task, "output_manifest_ref": dev_manifest}, dev_task["revision"])
    store.put(SCOPE, "attempt", dev_attempt_id, {
        "attempt_id": dev_attempt_id, "task_id": DEV_TASK, "task_revision": 1,
        "state": "SUCCEEDED", "terminal_confirmed": True, "config_group": "g",
    }, None)
    dev_pr = store.put(SCOPE, "github_pr", DEV_TASK, {
        "task_id": DEV_TASK, "number": DEV_PR, "remote_id": 102, "role": "develop",
        "task_revision": 1, "task_brief_digest": "brief-dev", "attempt_id": dev_attempt_id,
        "head_ref": "feature/dev", "head_sha": dev_head, "base_ref": "phase/release", "base_sha": base,
        "state": "closed", "draft": False, "actual_merged": True, "merge_commit": dev_merge,
        "integration": {"write_mode": "atomic_base", "repository_id": 42, "number": DEV_PR,
                        "head_ref": "feature/dev", "base_ref": "phase/release", "head_sha": dev_head,
                        "merge_commit": dev_merge, "actual_merged": True},
    }, None)

    pulls = {
        TEST_PR: {"number": TEST_PR, "id": 101, "repository_id": 42, "head_repository_id": 42,
                  "remote_id": 101,
                  "head_ref": fixture.short, "head_sha": h0, "base_ref": "phase/release", "base_sha": base,
                  "state": "open", "draft": True, "merged": False, "merge_commit_sha": None},
        DEV_PR: {"number": DEV_PR, "id": 102, "repository_id": 42, "head_repository_id": 42,
                 "head_ref": "feature/dev", "head_sha": dev_head, "base_ref": "phase/release", "base_sha": base,
                 "state": "closed", "draft": False, "merged": True, "merge_commit_sha": dev_merge},
    }
    remote = PhaseRemote(fixture.remote_path, pulls, fixture.provider.token)
    original_task = dict(test_task)
    original_attempt = dict(old_attempt)
    old_manifest = test_task["output_manifest_ref"]
    old_pr_ref = old_pr["revision"]
    fixture.store.close()
    return fixture, remote, project, phase, h0, dev_head, original_task, original_attempt, old_manifest, old_pr_ref


@asynccontextmanager
async def serve(fixture, remote, tmp_path, monkeypatch, *, push_git=None):
    home = fixture.store.root
    resources = home / "orchestrator.json"
    resources.write_text(json.dumps({"g": {"maxConcurrent": 1, "pool": {
        "test": [{"model": "fixture", "effort": "high", "harness": "fixture"}],
        "develop": [{"model": "fixture", "effort": "high", "harness": "fixture"}],
    }}}), encoding="utf-8")
    provider = AppProvider("coco-synthetic-secret-A6uc")
    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", lambda path: provider)
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
    monkeypatch.setattr(github_runtime, "_push_git", remote.push_verification)

    original_push = git_push.GitBranchPush

    def branch_flow(store):
        return original_push(store, provider=provider,
                             adapter_factory=lambda repository, *, role, identities, token_provider: remote,
                             push_git=push_git)

    monkeypatch.setattr(git_push, "InstallationTokenProvider", lambda path: provider)
    monkeypatch.setattr(git_push, "GitBranchPush", branch_flow)
    daemon = Daemon(home, resources)
    bindings = json.loads(daemon.credentials.read_text(encoding="utf-8"))
    bindings["sync-fixture-leader"] = {"identity": "sync-fixture-leader", "role": "leader", "project_id": SCOPE}
    daemon.credentials.write_text(json.dumps(bindings), encoding="utf-8")
    client = LocalDelivery(home, Path(tmp_path), None)
    server = await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock")

    async def restart_daemon():
        nonlocal daemon, server
        server.close()
        await server.wait_closed()
        await asyncio.gather(*daemon.jobs.running, return_exceptions=True)
        daemon.core.close()
        daemon.lock.close()
        daemon = Daemon(home, resources)
        server = await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock")
        return daemon

    try:
        yield client, daemon, provider, restart_daemon
    finally:
        server.close()
        await server.wait_closed()
        await asyncio.gather(*daemon.jobs.running, return_exceptions=True)
        daemon.core.close()
        daemon.lock.close()


async def wait_job(client, receipt, statuses):
    assert receipt["accepted"]
    deadline = time.monotonic() + 10
    while True:
        job = await asyncio.to_thread(client.cli, "job.status", scope_id=SCOPE, job_id=receipt["job_id"])
        if job["status"] in statuses:
            return job
        assert time.monotonic() < deadline, job
        await asyncio.sleep(0.025)


def test_sync_prepare_and_successor_attempt_preserve_task_and_pr_history(tmp_path, monkeypatch):
    fixture, remote, project, phase, h0, dev_head, old_task, old_attempt, old_manifest, old_pr_revision = sync_fixture(tmp_path)
    try:
        async def exercise():
            def lose_push(scratch, url, token, pin, *, proxy_url=None):
                remote.pushes.append((url, dict(pin), proxy_url))
                updated = subprocess.run(["git", "-C", str(scratch), "push",
                        f"--force-with-lease={pin['ref']}:{pin['previous_sha']}", "--",
                        str(remote.bare), f"{pin['head_sha']}:{pin['ref']}"],
                        env={**os.environ, "GIT_ALLOW_PROTOCOL": "file"}, capture_output=True, text=True)
                assert updated.returncode == 0, updated.stderr
                raise _GitPushUnconfirmed("timeout")

            async with serve(fixture, remote, tmp_path, monkeypatch, push_git=lose_push) as (client, daemon, provider, restart_daemon):
                await asyncio.to_thread(client.cli, "resources.observe", scope_id="authority",
                    request_id="sync-fixture-host", observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"})
                current_task = await asyncio.to_thread(client.cli, "task.get", scope_id=SCOPE, task_id=TEST_TASK)
                current_pr = daemon.core.store.get(SCOPE, "github_pr", TEST_TASK)
                receipt = await asyncio.to_thread(client.cli, "pr.sync.prepare", scope_id=SCOPE, run_id="initial",
                    request_id="sync-test-on-phase", task_id=TEST_TASK, expected_revision=current_task["revision"],
                    expected_pr_revision=current_pr["revision"], phase_commit=phase)
                prepared = await wait_job(client, receipt, {"SUCCEEDED", "FAILED", "UNKNOWN"})
                assert prepared["status"] == "SUCCEEDED", prepared
                result = prepared["result"]["result"]
                assert result["task_id"] == TEST_TASK
                assert result["state"] == "READY"
                assert result["phase_sync"]["head_sha"] == h0
                assert result["phase_sync"]["phase_commit"] == phase
                assert result["previous_task_ref"]
                assert result["phase_sync"]["previous_pr_ref"]
                assert result["phase_sync"]["pr_number"] == TEST_PR
                assert result["phase_sync"]["pr_revision"] == old_pr_revision
                assert daemon.core.store.get(SCOPE, "github_pr", TEST_TASK)["revision"] == old_pr_revision
                previous_task = json.loads(daemon.core.store.object_get(SCOPE, result["previous_task_ref"]))
                previous_pr = json.loads(daemon.core.store.object_get(SCOPE, result["phase_sync"]["previous_pr_ref"]))
                assert previous_task["task_id"] == TEST_TASK and previous_task["current_attempt_id"] == old_attempt["attempt_id"]
                assert previous_task["output_manifest_ref"] == old_manifest
                assert previous_pr["number"] == TEST_PR and previous_pr["head_sha"] == h0
                assert daemon.core.store.object_get(SCOPE, old_manifest)

                new_task = await asyncio.to_thread(client.cli, "task.get", scope_id=SCOPE, task_id=TEST_TASK)
                candidates = await asyncio.to_thread(client.cli, "resources.candidates", scope_id=SCOPE,
                    task_id=TEST_TASK, role="test", config_groups=["g"])
                chain = await asyncio.to_thread(client.cli, "subagent.plan_chain", scope_id=SCOPE,
                    request_id="sync-chain", task_id=TEST_TASK, expected_revision=new_task["task_revision"],
                    config_groups=["g"], source_candidate_set_id=candidates["candidate_set_id"],
                    ordered_option_ids=[item["option_id"] for item in candidates["candidates"]],
                    selection_reason="Use the configured test resource.")
                chain = chain["result"]
                held = await asyncio.to_thread(client.cli, "subagent.reserve", scope_id=SCOPE,
                    request_id="sync-reserve", task_id=TEST_TASK, expected_revision=new_task["task_revision"],
                    chain_id=chain["chain_id"], requested_model="fixture", requested_effort="high",
                    invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"})
                held = held["result"]
                running = await asyncio.to_thread(client.cli, "subagent.begin", scope_id=SCOPE,
                    request_id="sync-begin", attempt_id=held["attempt_id"], expected_revision=held["revision"],
                    ticket=held["ticket"], plan_digest=held["plan_digest"])
                running = running["result"]
                running = (await asyncio.to_thread(client.cli, "subagent.bind", scope_id=SCOPE,
                    request_id="sync-bind", attempt_id=running["attempt_id"], expected_revision=running["revision"],
                    handle="fixture:sync-test"))["result"]
                assert running["state"] == "RUNNING"
                assert running["attempt_id"] != old_attempt["attempt_id"]
                assert running["task_id"] == TEST_TASK

                # S is the exact two-parent merge of the prior Test head H0 and phase P.
                worktree = Path(new_task["workspace"])
                merge = subprocess.run(["git", "-C", str(worktree), "merge", "--no-ff", "-m",
                                        "Resume Test on verified phase", phase], capture_output=True, text=True)
                assert merge.returncode == 0, merge.stderr
                s = subprocess.run(["git", "-C", str(worktree), "rev-parse", "HEAD"], check=True,
                                   capture_output=True, text=True).stdout.strip()
                parents = subprocess.run(["git", "-C", str(worktree), "show", "-s", "--format=%P", s],
                                         check=True, capture_output=True, text=True).stdout.split()
                assert parents == [h0, phase]
                assert await asyncio.to_thread(client.cli, "task.get", scope_id=SCOPE, task_id=TEST_TASK)
                task_record = daemon.core.store.get(SCOPE, "task", TEST_TASK)
                project_record = daemon.core.store.get(SCOPE, "project", SCOPE)
                manifest = {"schema_version": 1, "project_id": SCOPE, "task_id": TEST_TASK,
                    "task_revision": task_record["task_revision"], "task_brief_digest": task_record["brief_digest"],
                    "attempt_id": running["attempt_id"], "authority_epoch": project_record["epoch"],
                    "outcome": "OUTPUT_READY", "outputs": [{"kind": "git_commit", "ref": s}]}
                reported = await asyncio.to_thread(client.cli, "task.submit_result", scope_id=SCOPE,
                    request_id="sync-report", attempt_id=running["attempt_id"], expected_revision=task_record["task_revision"],
                    execution_ended=True, exit_code=0, manifest=manifest)
                assert reported["result"]["state"] == "OUTPUT_READY", daemon.core.store.get(SCOPE, "attempt", running["attempt_id"]).get("result_error")
                status = await asyncio.to_thread(client.cli, "subagent.status", scope_id=SCOPE,
                    attempt_id=running["attempt_id"])
                ended = status
                assert ended["state"] == "SUCCEEDED"

                before_push = await asyncio.to_thread(client.cli, "task.get", scope_id=SCOPE, task_id=TEST_TASK)
                push_job = await asyncio.to_thread(client.cli, "branch.push", scope_id=SCOPE,
                    request_id="sync-push-once", task_id=TEST_TASK, expected_revision=before_push["revision"])
                unknown = await wait_job(client, push_job, {"UNKNOWN", "SUCCEEDED", "FAILED"})
                assert unknown["status"] == "UNKNOWN", unknown
                assert len(remote.pushes) == 1
                daemon = await restart_daemon()
                reconciled = await asyncio.to_thread(client.cli, "branch.push.reconcile", scope_id=SCOPE,
                    request_id="sync-push-reconcile", original_request_id="sync-push-once", task_id=TEST_TASK)
                confirmed = await wait_job(client, reconciled, {"SUCCEEDED", "FAILED", "UNKNOWN"})
                assert confirmed["status"] == "SUCCEEDED", confirmed
                assert len(remote.pushes) == 1
                updated_task = await asyncio.to_thread(client.cli, "task.get", scope_id=SCOPE, task_id=TEST_TASK)
                assert updated_task["current_attempt_id"] == running["attempt_id"]
                updated_pr = daemon.core.store.get(SCOPE, "github_pr", TEST_TASK)
                assert updated_pr["number"] == TEST_PR and updated_pr["head_sha"] == s
                assert updated_pr["revision"] != old_pr_revision
                assert "ci" not in updated_pr and updated_pr["review_requests"] == []
                assert daemon.core.store.object_get(SCOPE, old_manifest)
                assert json.loads(daemon.core.store.object_get(SCOPE, result["phase_sync"]["previous_pr_ref"]))["head_sha"] == h0

                stale_result = await asyncio.to_thread(client.cli_process, "task.submit_result", {
                    "scope_id": SCOPE, "request_id": "old-test-attempt-result", "attempt_id": old_attempt["attempt_id"],
                    "expected_revision": old_task["task_revision"], "execution_ended": True, "exit_code": 0,
                    "manifest": {"schema_version": 1, "project_id": SCOPE, "task_id": TEST_TASK,
                        "task_revision": old_task["task_revision"], "task_brief_digest": old_task["brief_digest"],
                        "attempt_id": old_attempt["attempt_id"], "authority_epoch": 1, "outcome": "OUTPUT_READY",
                        "outputs": [{"kind": "git_commit", "ref": h0}]}})
                assert stale_result.returncode != 0
                assert json.loads(stale_result.stderr)["error"]["code"] in {"STATE_CONFLICT", "EVIDENCE_STALE"}
                assert daemon.core.store.get(SCOPE, "task", TEST_TASK)["current_attempt_id"] == running["attempt_id"]

                ready = await asyncio.to_thread(client.cli, "pr.ready", scope_id=SCOPE, run_id="initial",
                    request_id="sync-ready-once", task_id=TEST_TASK, expected_revision=updated_pr["revision"], head_sha=s)
                ready_job = await wait_job(client, ready, {"SUCCEEDED", "FAILED", "UNKNOWN"})
                assert ready_job["status"] == "SUCCEEDED", ready_job.get("error", ready_job)
                assert len(remote.ready_posts) == 1
                assert ready_job["result"], ready_job
                live_pr = remote.pull_request("test", TEST_PR)
                assert live_pr["draft"] is False and live_pr["head_sha"] == s
                final_pr = daemon.core.store.get(SCOPE, "github_pr", TEST_TASK)
                assert final_pr["number"] == TEST_PR and final_pr["head_sha"] == s
                assert "ci" not in final_pr and final_pr["review_requests"] == []

        asyncio.run(exercise())
    finally:
        fixture.doCleanups()


def test_unsettled_verification_push_for_same_test_task_blocks_sync_without_mutation(tmp_path, monkeypatch):
    fixture, remote, project, phase, h0, dev_head, old_task, old_attempt, old_manifest, old_pr_revision = sync_fixture(tmp_path)
    try:
        async def exercise():
            remote.lose_verification_reply = True
            async with serve(fixture, remote, tmp_path, monkeypatch) as (client, daemon, provider, restart_daemon):
                await asyncio.to_thread(client.cli, "resources.observe", scope_id="authority",
                    request_id="sync-fixture-host", observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"})
                current_project = daemon.core.store.get(SCOPE, "project", SCOPE)
                verification = await asyncio.to_thread(client.cli, "verification.prepare", scope_id=SCOPE,
                    request_id="verification-lost-push-reply", expected_revision=current_project["revision"],
                    test_task_id=TEST_TASK, develop_task_id=DEV_TASK)
                verification_job = await wait_job(client, verification, {"UNKNOWN", "SUCCEEDED", "FAILED"})
                assert verification_job["status"] == "UNKNOWN", verification_job
                assert verification_job["error"]["code"] == "OPERATION_UNKNOWN"
                assert len(remote.verification_pushes) == 1
                assert remote.pushes == []

                before_task = await asyncio.to_thread(client.cli, "task.get", scope_id=SCOPE, task_id=TEST_TASK)
                before_pr = daemon.core.store.get(SCOPE, "github_pr", TEST_TASK)
                before_outbox = daemon.core.store.db.execute(
                    "SELECT status FROM outbox WHERE scope=? AND kind='pull_request.verification_set'",
                    (SCOPE,)).fetchall()
                assert [row["status"] for row in before_outbox] == ["UNKNOWN"]
                sync = await asyncio.to_thread(client.cli, "pr.sync.prepare", scope_id=SCOPE, run_id="initial",
                    request_id="sync-blocked-by-verification", task_id=TEST_TASK,
                    expected_revision=before_task["revision"], expected_pr_revision=before_pr["revision"],
                    phase_commit=phase)
                blocked = await wait_job(client, sync, {"FAILED", "SUCCEEDED", "UNKNOWN"})
                assert blocked["status"] == "FAILED", blocked
                assert blocked["error"]["code"] == "OPERATION_UNKNOWN"
                after_task = await asyncio.to_thread(client.cli, "task.get", scope_id=SCOPE, task_id=TEST_TASK)
                after_pr = daemon.core.store.get(SCOPE, "github_pr", TEST_TASK)
                assert after_task["revision"] == before_task["revision"]
                assert after_pr["revision"] == before_pr["revision"]
                assert remote.pushes == []
                assert len(remote.verification_pushes) == 1
                assert [row["status"] for row in daemon.core.store.db.execute(
                    "SELECT status FROM outbox WHERE scope=? AND kind='pull_request.verification_set'", (SCOPE,))] == ["UNKNOWN"]

        asyncio.run(exercise())
    finally:
        fixture.doCleanups()
