"""FR-046 keeps the actual Git combination and each PR's own gates independent."""

import asyncio
from contextlib import asynccontextmanager
import json

from controller import github_runtime
from controller.daemon import Daemon
from controller.verification import VerificationFlow
from test_serial_integration_contract import read, wait
from test_verification_dev import SCOPE, SELECTION, Repository, git
import test_verification_dev as verification_fixtures


NEXT_SELECTION = {"workflow_run_id": 29, "run_attempt": 1, "artifact_id": 32}


@asynccontextmanager
async def listen(home):
    daemon = Daemon(home)
    try:
        async with await asyncio.start_unix_server(daemon.handle, path=home / "delivery.sock"):
            yield
    finally:
        await asyncio.gather(*daemon.jobs.running)
        daemon.core.close()
        daemon.lock.close()


class ProtectedFixture(Repository):
    def __init__(self, repo):
        super().__init__(repo.source, repo.remote, repo.pulls)
        self.shadow_verification_ref = False
        self.review_completed = False
        self.signatures = []
        self.previous_workflow_head = None

    def branch_head(self, role, ref):
        if self.shadow_verification_ref and ref.startswith("verification/"):
            return None
        return super().branch_head(role, ref)

    def push(self, bare, url, token, pin):
        if self.tested:
            self.previous_workflow_head = {"head_sha": self.tested, "head_branch": self.branch}
        return super().push(bare, url, token, pin)

    def workflow_attempt(self, role, run_id, attempt):
        run = super().workflow_attempt(role, run_id, attempt)
        if run_id == SELECTION["workflow_run_id"] and self.previous_workflow_head:
            run.update(self.previous_workflow_head)
        return run

    def artifact_metadata(self, role, artifact_id):
        if artifact_id < NEXT_SELECTION["artifact_id"]:
            return super().artifact_metadata(role, artifact_id)
        item = super().artifact_metadata(role, artifact_id - 10)
        return {**item, "id": artifact_id, "workflow_run": {**item["workflow_run"], "id": NEXT_SELECTION["workflow_run_id"]}}

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        next_run = workflow_run_id == NEXT_SELECTION["workflow_run_id"]
        files = super().artifact_files(role, artifact_id - 10 if next_run else artifact_id,
                                       source_commit=source_commit, workflow_run_id=workflow_run_id)
        if next_run and artifact_id == NEXT_SELECTION["artifact_id"]:
            report = json.loads(files["coco-checkout.json"])
            report["workflow_run_id"] = workflow_run_id
            report["jobs"]["91"]["artifact_id"] = artifact_id + 1
            return {"coco-checkout.json": json.dumps(report).encode()}
        return files

    def commit_parents(self, role, sha):
        return git(self.source, "show", "-s", "--format=%P", sha).split()

    def pull_files(self, role, number):
        return [{"filename": "test.txt", "status": "added"}]

    def file_modes(self, role, sha, paths):
        return {path: git(self.source, "ls-tree", sha, path).split()[0] for path in paths}

    def review_facts(self, role, number):
        return {key: self.pulls[number][key] for key in ("head_sha", "base_sha")}

    def review_evidence(self, role, number, *, request, raw_facts, actor=None, trust=None):
        if self.review_completed:
            return {"head_sha": self.pulls[number]["head_sha"], "actor": "fixture-reviewer[bot]",
                    "policy_revision": "approved-review", "completed": True, "parsed": True,
                    "request_id": request["remote_id"], "review_id": 333, "findings": []}

    def check_runs(self, role, sha):
        if sha == self.pulls[4]["head_sha"]:
            return [{"id": 401, "name": "Test PR", "head_sha": sha, "app_id": 7,
                     "status": "completed", "conclusion": "success"}]
        return super().check_runs(role, sha)

    def checkout_evidence(self, role, binding, identity, *, run=None):
        if binding["pr_number"] == 4:
            head = self.pulls[4]["head_sha"]
            return {**identity, "binding": binding, "reported_sha": head,
                    "checks": {"401": {"name": "Test PR", "checked_out_sha": head}}}
        return super().checkout_evidence(role, binding, identity)

    def native_queue_protection(self, target):
        return {"app_id": 42, "installation_id": 99, "actor_login": "fixture-integrate[bot]",
                "active_rules": [{"type": "merge_queue", "parameters": {
                    "merge_method": "MERGE", "grouping_strategy": "ALLGREEN", "max_entries_to_build": 1,
                    "max_entries_to_merge": 1, "min_entries_to_merge": 1}}],
                "protection": {"enforce_admins": {"enabled": True}, "allow_force_pushes": {"enabled": False},
                               "allow_deletions": {"enabled": False}, "required_linear_history": {"enabled": False}},
                "required_status_checks": {"checks": [{"context": f"Fixture gate [refs/heads/{target}]", "app_id": 42}]}}

    def native_queue_entry(self, number):
        pull = self.pulls[number]
        return {"number": number, "repository_id": 70, "head_sha": pull["head_sha"], "head_ref": pull["head_ref"],
                "target": pull["base_ref"], "pull_request_id": f"fixture-{number}", "queue_id": "queue/phase/one",
                "merged": False, "in_queue": False, "enabled": True, "entry": None}

    def post_queue_check(self, *, name, head_sha, operation):
        self.signatures.append(head_sha)
        return {"id": 554, "head_sha": head_sha, "name": name, "external_id": operation, "app_id": 42}


def test_verification_recovery_and_new_base_require_an_exact_fresh_set(monkeypatch):
    fixture = verification_fixtures.VerificationTests()
    fixture.setUp()
    store = fixture.store
    home = store.root
    remote = ProtectedFixture(fixture.repo)
    remote.lost_response = True

    class Provider:
        git_https_proxy = None

        def __init__(self, path):
            assert path == home / "github-apps.json"

        def identities(self, repository_id, *, permissions_by_role):
            assert repository_id == 70
            return {"integrate": {}, "leader": {}}

    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)
    monkeypatch.setattr(github_runtime, "VerificationFlow", lambda state, adapter, *, push_git=None:
                        VerificationFlow(state, adapter, push_git=remote.push))

    project = fixture.project
    project["control_status"] = "RUNNING"
    policy = project["policy"]["github"]
    workflow = policy["verification_checkout"]
    policy.update(pre_review_checks={"test": ["Test PR"]}, pre_review_checkout={"test": workflow},
                  review_policy_revision="approved-review", review_actor="fixture-reviewer[bot]",
                  integration_checks=["group"], merge_queue={"phase": {"gate": "Fixture gate", **workflow}})
    project = store.put(SCOPE, "project", SCOPE, project, project["revision"])
    test = store.get(SCOPE, "task", "test")
    store.put(SCOPE, "task", "test", {**test, "dependencies": [], "owned_paths": ["test.txt"]}, test["revision"])
    pull = store.get(SCOPE, "github_pr", "test")
    pull = store.put(SCOPE, "github_pr", "test", {**pull, "review_requests": [{"head_sha": fixture.heads["test"],
                      "policy_revision": "approved-review", "remote_id": 222}]}, pull["revision"])

    def set_test_base(base, branch):
        git(fixture.source, "switch", "-c", branch, base)
        git(fixture.source, "merge", "--no-ff", "-m", "Prospective Test merge", fixture.heads["test"])
        composition = git(fixture.source, "rev-parse", "HEAD")
        remote.pulls[4].update(base_sha=base, merge_commit_sha=composition, draft=False, changed_files=1)

    async def submit(command, label, **payload):
        return await read(home, command, scope=SCOPE, request_id=label, **payload)

    async def complete(command, label, **payload):
        return await wait(home, await submit(command, label, **payload), scope=SCOPE)

    async def prepare(label):
        return await submit("verification.prepare", label, expected_revision=project["revision"],
                            test_task_id="test", develop_task_id="develop")

    async def observe(label, record, *, selection=SELECTION):
        observed = await complete("verification.observe", label, verification_id=record["verification_id"],
                                  expected_revision=record["revision"], **selection)
        assert observed["status"] == "SUCCEEDED", observed
        result = observed["result"]["result"]
        assert result["state"] == "PASS" and result["evidence_ref"], result
        return result

    async def refresh_test(label, revision):
        job = await complete("pr.refresh", label, task_id="test", expected_revision=revision,
                             checkout_evidence={"workflow_run_id": 44, "run_attempt": 1, "artifact_id": 51})
        assert job["status"] == "SUCCEEDED", job
        current = job["result"]["result"]
        assert current["ci"]["status"] == "PASS" and current["ci"]["tested_sha"] == fixture.heads["test"]
        return current

    async def exercise():
        async with asyncio.timeout(20):
            async with listen(home):
                initial = await prepare("prepare-original")
                unknown = await wait(home, initial, scope=SCOPE)
                assert (unknown["status"], unknown["error"]["code"]) == ("UNKNOWN", "OPERATION_UNKNOWN")
                verify_id = unknown["verification_id"]
                assert len(remote.push_pins) == 1

            async with listen(home):
                assert await prepare("prepare-original") == initial
                remote.shadow_verification_ref = True
                hidden = await complete("verification.reconcile", "ref-not-visible", verification_id=verify_id)
                assert (hidden["status"], hidden["error"]["code"]) == ("FAILED", "OPERATION_UNKNOWN")
                assert (await wait(home, initial, scope=SCOPE))["status"] == "UNKNOWN"
                remote.shadow_verification_ref = False
                recovered = await complete("verification.reconcile", "ref-visible", verification_id=verify_id)
                original = await wait(home, initial, scope=SCOPE)
                assert original["status"] == "SUCCEEDED" and original["result"]["result"] == recovered["result"]["result"]
                assert len(remote.push_pins) == 1
                pushed = original["result"]["result"]
                assert pushed["basis"]["base_sha"] == fixture.base
                dev_merge, test_merge = pushed["stages"]
                assert git(fixture.remote, "show", "-s", "--format=%P", dev_merge["commit"]).split() == [fixture.base, fixture.heads["develop"]]
                assert git(fixture.remote, "show", "-s", "--format=%P", test_merge["commit"]).split() == [dev_merge["commit"], fixture.heads["test"]]
                old = await observe("original-ci", pushed)

                set_test_base(fixture.base, "prospective-before-develop")
                independent = await refresh_test("test-head-unreviewed", pull["revision"])
                gate = await complete("merge_queue.start", "without-own-review", expected_revision=independent["revision"], task_id="test")
                assert (gate["status"], gate["error"]["code"]) == ("FAILED", "INTEGRATION_PR_GATE_BLOCKED")
                assert remote.signatures == []

                git(fixture.source, "switch", "phase/one")
                git(fixture.source, "merge", "--no-ff", "-m", "Integrate Develop through its independent PR", fixture.heads["develop"])
                new_base = git(fixture.source, "rev-parse", "HEAD")
                git(fixture.source, "push", str(fixture.remote), "phase/one")
                remote.pulls[3].update(state="closed", merged=True, merge_commit_sha=new_base)
                developer = store.get(SCOPE, "task", "develop")
                store.put(SCOPE, "task", "develop", {**developer, "state": "DONE"}, developer["revision"])
                dev_pr = store.get(SCOPE, "github_pr", "develop")
                store.put(SCOPE, "github_pr", "develop", {**dev_pr, "integration": {"write_mode": "native_merge_queue",
                          "head_sha": fixture.heads["develop"], "merge_commit": new_base}}, dev_pr["revision"])
                set_test_base(new_base, "prospective-after-develop")
                remote.review_completed = True
                independent = await refresh_test("test-head-reviewed", independent["revision"])
                assert independent["review"]["status"] == "PASS"
                denied = await complete("merge_queue.start", "old-combination", expected_revision=independent["revision"], task_id="test")
                assert (denied["status"], denied["error"]["code"]) == ("FAILED", "INTEGRATION_COMBINATION_UNVERIFIED")
                assert remote.signatures == [] and len(remote.push_pins) == 1
                stale = await complete("verification.observe", "reobserve-old-ci", verification_id=old["verification_id"],
                                       expected_revision=old["revision"], **SELECTION)
                assert (stale["status"], stale["error"]["code"]) == ("FAILED", "EVIDENCE_STALE")

                remote.lost_response = False
                next_job = await wait(home, await prepare("prepare-new-base"), scope=SCOPE)
                fresh = next_job["result"]["result"]
                assert fresh["verification_id"] != old["verification_id"] and fresh["basis"]["base_sha"] == new_base
                assert fresh["basis"]["develop"]["included"] is True
                assert git(fixture.remote, "show", "-s", "--format=%P", fresh["tested_sha"]).split() == [new_base, fixture.heads["test"]]
                wrong_run = await complete("verification.observe", "old-run-on-new-set", verification_id=fresh["verification_id"],
                                            expected_revision=fresh["revision"], **SELECTION)
                assert wrong_run["status"] == "SUCCEEDED", wrong_run
                fresh = wrong_run["result"]["result"]
                assert (fresh["state"], fresh["ci"]["code"], fresh["evidence_ref"]) == ("BLOCKED", "CI_CHECKOUT_UNVERIFIED", None)
                await observe("new-base-ci", fresh, selection=NEXT_SELECTION)
                allowed = await complete("merge_queue.start", "fresh-combination", expected_revision=independent["revision"], task_id="test")
                assert allowed["status"] == "SUCCEEDED", allowed
                assert allowed["result"]["result"]["state"] == "HEAD_VERIFIED"
                assert remote.signatures == [fixture.heads["test"]] and len(remote.push_pins) == 2
                assert git(fixture.remote, "rev-parse", "refs/heads/phase/one") == new_base
                assert (await read(home, "task.get", scope=SCOPE, task_id="test"))["state"] == "OUTPUT_READY"

    try:
        asyncio.run(exercise())
    finally:
        fixture.doCleanups()
