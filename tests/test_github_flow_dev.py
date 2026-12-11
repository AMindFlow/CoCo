import asyncio
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from controller import delivery
from controller.errors import DeliveryError
from controller.github_flow import GitHubFlow
from controller.jobs import Jobs
from controller.storage import Store, canonical, digest


B, D, T, M, N = (character * 40 for character in "bdace")
CHECKOUT_POLICY = {"workflow_id": 86, "workflow_path": ".github/workflows/review.yml", "workflow_blob": "b" * 40, "producer_job": "checkout-evidence", "untrusted_step": "Install dependencies"}
BUILD_RUN_ID = 50
BUILD_RUN_ATTEMPT = 1


@dataclass(frozen=True)
class Caller:
    identity: str
    role: str
    project_id: str
    task_id: str | None = None
    delegated: bool = False


def run(sha, name, conclusion="success"):
    return {"id": sum(name.encode()), "name": name, "head_sha": sha, "status": "completed",
            "conclusion": conclusion, "app_id": 4}


class GitHubFixture:
    def __init__(self, store, phase="phase"):
        self.store = store
        self.phase = phase
        self.calls = []
        self.pulls = {}
        self.comments = {}
        self.unknown = set()
        self.files = {
            1: [{"filename": "src/tool.py", "previous_filename": None, "status": "modified"}],
            2: [{"filename": "tests/test_tool.py", "previous_filename": None, "status": "added"}],
        }
        self.modes = {}
        self.verified_review = False
        self.workflow_files = {}
        self.phase_checkout = None
        self.branch_heads = {"main": B, phase: T, "feature/dev": D, "feature/test": T}
        self.by_commit = {
            D: [run(D, "develop")],
            T: [run(T, "test", "failure"), run(T, "integration"), run(T, "launch-macos")],
        }

    def observe(self, action, **fields):
        assert not self.store.db.in_transaction, "Remote work inside a database transaction"
        self.calls.append((action, fields))

    def branch_sha(self, role, branch):
        self.observe("branch", role=role, branch=branch)
        return self.branch_heads[branch]

    def compare_diff(self, role, base_sha, head_sha):
        self.observe("compare", role=role)
        files = self.files[1 if head_sha == D else 2]
        return {"complete": True, "base_sha": base_sha, "head_sha": head_sha, "files": files}

    def pull_files(self, role, pr_number):
        self.observe("diff", role=role, number=pr_number)
        return self.files[pr_number]

    def file_modes(self, role, sha, paths):
        self.observe("modes", role=role, sha=sha, paths=sorted(paths))
        return {path: self.modes.get((sha, path), "100644") for path in paths}

    def pull_request_actor(self, role):
        return {"app_id": 42, "actor_login": role}

    def create_pull_request(self, role, *, task_id, agent_instance_id, attempt, head, base, title, body,
                            draft, reconcile_only, binding):
        self.observe("pull", role=role, attempt=attempt, head=head, reconcile_only=reconcile_only)
        number = 1 if task_id == "dev" else 2
        result = {"remote_id": 100 + number, "number": number, "operation_marker": f"coco:pull:{number}",
                  "url": f"https://example.com/pull/{number}"}
        if reconcile_only:
            return result if number in self.pulls else None
        assert self.store.db.execute(
            "SELECT 1 FROM outbox WHERE kind='pull_request' AND status='PREPARED'",
        ).fetchone()
        self.pulls[number] = {**result, "state": "open", "draft": draft, "merged": False, "merge_commit_sha": None,
                              "head_sha": D if number == 1 else T, "head_ref": head, "base_ref": base, "base_sha": B,
                              "repository_id": 90, "head_repository_id": 90, "repository_full_name": "owner/repo"}
        if "pull" in self.unknown:
            self.unknown.remove("pull")
            raise delivery.DeliveryError("GITHUB_WRITE_UNKNOWN", "Response was lost")
        return result

    def pull_request(self, role, pr_number):
        self.observe("pull-read", role=role, number=pr_number)
        pull = {**self.pulls[pr_number], "changed_files": len(self.files[pr_number])}
        if not pull["merged"]:
            pull["merge_commit_sha"] = digest([pull["base_sha"], pull["head_sha"]])[:40]
        return pull

    def commit_parents(self, role, sha):
        for number in self.pulls:
            pull = self.pull_request(role, number)
            if pull["merge_commit_sha"] == sha:
                return [pull["base_sha"], pull["head_sha"]]
        return []

    def checkout_evidence(self, role, binding, identity):
        sha = binding["head_sha"]
        actual = self.phase_checkout if self.phase_checkout and binding.get("phase_ref") else binding["tested_sha"]
        return {**identity, "binding": binding, "reported_sha": sha, "receipt_digest": digest(identity),
                "checks": {str(check["id"]): {"job_id": check["id"], "name": check["name"],
                           "checked_out_sha": actual} for check in self.check_runs(role, sha)}}

    def check_runs(self, role, sha):
        self.observe("checks", role=role, sha=sha)
        return self.by_commit.get(sha, [])

    def review_facts(self, role, pr_number):
        self.observe("review-facts", role=role, number=pr_number)
        return {"head_sha": self.pulls[pr_number]["head_sha"], "base_sha": B, "reviews": [],
                "review_comments": [], "issue_comments": [self.comments[pr_number]] if pr_number in self.comments else []}

    def ensure_review_request(self, role, pr_number, *, head_sha, policy_revision, attempt,
                              required_checks, tested_sha, reconcile_only, checkout_proof=None):
        self.observe("review", role=role, number=pr_number, head_sha=head_sha, reconcile_only=reconcile_only)
        if reconcile_only:
            return self.comments.get(pr_number)
        assert self.store.db.execute(
            "SELECT 1 FROM outbox WHERE kind='review' AND status='PREPARED'",
        ).fetchone()
        self.comments[pr_number] = {"remote_id": 500 + pr_number, "operation_marker": f"coco:review:{pr_number}"}
        if "review" in self.unknown:
            self.unknown.remove("review")
            raise delivery.DeliveryError("GITHUB_WRITE_UNKNOWN", "Response was lost")
        return self.comments[pr_number]

    def review_evidence(self, role, pr_number, *, request, raw_facts, actor=None, trust=None):
        self.observe("review-evidence", number=pr_number)
        if self.verified_review:
            return {"request_id": request["remote_id"], "head_sha": self.pulls[pr_number]["head_sha"],
                    "policy_revision": "rev1", "actor": "trusted-codex[bot]", "completed": True,
                    "parsed": True, "review_id": 600 + pr_number, "findings": []}
        return None

    def is_ancestor(self, role, ancestor, descendant):
        self.observe("ancestry", role=role)
        return descendant == T and ancestor in {B, M, T}

    def commit_tree(self, role, sha):
        self.observe("tree", role=role)
        return digest(["fixture-commit-tree", sha])[:40]

    def workflow_attempt(self, role, workflow_run_id, run_attempt):
        self.observe("workflow", role=role, attempt=run_attempt)
        return {"id": BUILD_RUN_ID, "run_attempt": run_attempt, "head_sha": T, "status": "completed", "conclusion": "success",
                "workflow_id": 87, "path": f".github/workflows/release.yml@{self.phase}", "repository": {"id": 90},
                "head_repository": {"id": 90}, "head_branch": self.phase, "event": "workflow_dispatch",
                "run_started_at": "2026-11-30T00:00:00Z", "updated_at": "2026-11-30T00:02:00Z"}

    def workflow_attempt_jobs(self, role, workflow_run_id, run_attempt):
        assert (workflow_run_id, run_attempt) == (BUILD_RUN_ID, BUILD_RUN_ATTEMPT)
        check, = [item for item in self.by_commit[T] if item["name"] == "launch-macos"]
        return [{"id": 625, "run_id": workflow_run_id, "run_attempt": run_attempt, "head_sha": T,
                 "name": check["name"], "status": check["status"], "conclusion": check["conclusion"],
                 "check_run_url": f"https://api.github.com/repos/owner/repo/check-runs/{check['id']}",
                 "started_at": "2026-11-30T00:00:20Z", "completed_at": "2026-11-30T00:01:30Z"}]

    def artifact_metadata(self, role, artifact_id):
        self.observe("artifact", role=role, artifact_id=artifact_id)
        return {"id": 99, "expired": False, "created_at": "2026-11-30T00:01:00Z",
                "workflow_run": {"id": BUILD_RUN_ID, "head_sha": T, "repository_id": 90, "head_repository_id": 90}}

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        self.observe("download", role=role, artifact_id=artifact_id)
        return self.workflow_files


class GitHubFlowTests(unittest.TestCase):
    phase = "phase"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "store")
        self.addCleanup(self.store.close)
        self.github = GitHubFixture(self.store, phase=self.phase)
        self.flow = GitHubFlow(self.store, self.github)
        self.caller = Caller("leader-user", "leader", "project")
        self.baseline = self.store.object_put("project", b"confirmed baseline")
        self.contract = self.store.object_put("project", b"verified contracts")
        self.store.put("project", "project", "project", {
            "project_id": "project", "epoch": 1, "repository_id": "90", "target_branch": self.phase,
            "permission_mode": "identity", "control_status": "RUNNING", "baseline_ref": self.baseline,
            "plan_revision": 1,
            "policy": {"github": {
                "pre_review_checks": {"test": ["test"], "develop": ["develop"]}, "review_policy_revision": "rev1",
                "pre_review_checkout": {"test": CHECKOUT_POLICY, "develop": CHECKOUT_POLICY},
                "review_actor": "trusted-codex[bot]", "release_workflow_id": 87, "contract_ref": self.contract,
                "integration_checks": ["integration"], "integration_checkout": CHECKOUT_POLICY, "installation_checks": {"macos-arm64": "launch-macos"},
                "required_platforms": ["macos-arm64"],
            }},
        }, None)
        for task_id, role, directory in (("dev", "develop", "src"), ("test", "test", "tests")):
            output = self.store.object_put("project", f"{task_id} actual proof")
            result = self.store.object_put("project", canonical({"outputs": [{"kind": "object", "ref": output}]}))
            self.store.put("project", "task", task_id, {
                "task_id": task_id, "role": role, "kind": "change" if task_id == "dev" else "verification",
                "task_revision": 1, "brief_digest": f"brief-{task_id}", "current_attempt_id": f"attempt-{task_id}",
                "state": "OUTPUT_READY", "output_manifest_ref": result, "owned_paths": [directory], "dependencies": [],
                "verified_git_commits": [D if task_id == "dev" else T],
            }, None)
            self.store.put("project", "attempt", f"attempt-{task_id}", {
                "task_id": task_id, "task_revision": 1, "task_brief_digest": f"brief-{task_id}",
                "attempt_id": f"attempt-{task_id}", "began_at": 1, "state": "SUCCEEDED", "terminal_confirmed": True,
            }, None)
        self.sequence = 0

    def command(self, command, *, caller=None, request=None, **payload):
        self.sequence += 1
        fields = {"scope_id": "project", "request_id": request or str(self.sequence), **payload}
        return self.flow.execute(command, fields, caller or self.caller)["result"]

    def open_pr(self, task, *, expected_revision=1, **options):
        return self.command("pr.open", task_id=task, title=f"Change {task}", body="Agreed task",
                            expected_revision=expected_revision, **options)

    def refresh(self, task, *, request=None):
        pr = self.store.get("project", "github_pr", task)
        checkout = {} if self.github.pulls[pr["number"]]["merged"] else {
            "checkout_evidence": {"workflow_run_id": 170, "run_attempt": 1, "artifact_id": 85}}
        return self.command("pr.refresh", task_id=task, expected_revision=pr["revision"], request=request, **checkout)

    def review(self, task, *, request=None, revision=None):
        pr = self.store.get("project", "github_pr", task)
        return self.command("review.request", task_id=task,
                            expected_revision=pr["revision"] if revision is None else revision, request=request)

    def reject(self, code, action, *args, **kwargs):
        with self.assertRaises(DeliveryError) as error:
            action(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def test_unknown_pr_remote_write_reconciles_before_replay_cas(self):
        self.github.unknown.add("pull")
        self.reject("OPERATION_UNKNOWN", self.open_pr, "dev", request="open-dev")
        status = self.store.db.execute("SELECT status FROM outbox").fetchone()
        self.assertEqual(status["status"], "UNKNOWN")
        result = self.open_pr("dev", request="open-dev")
        self.assertEqual(result["number"], 1)
        self.assertEqual(self.open_pr("dev", request="open-dev"), result)
        self.assertEqual([fields["reconcile_only"] for name, fields in self.github.calls if name == "pull"],
                         [False, True])
        self.assertEqual(self.store.db.execute("SELECT status FROM outbox").fetchone()["status"], "CONFIRMED")
        self.reject("STATE_CONFLICT", self.command, "pr.open", request="open-dev", task_id="dev",
                    title="new title", body="Agreed task", expected_revision=1)

    def test_independent_test_red_remains_failure_and_review_requires_confirmed_completion(self):
        self.open_pr("dev")
        declaration = {"requirement_refs": ["AC"], "failing_case_refs": ["test-new-behavior"],
                       "waiting_on_task_id": "dev", "reason": "Unimplemented", "check_names": ["test"]}
        self.open_pr("test", expected_failure=declaration)
        result = self.refresh("test")
        self.assertEqual(result["ci"]["status"], "FAIL")
        self.assertEqual(result["ci"]["expectation"], "EXPECTED_PENDING_IMPLEMENTATION")
        self.assertEqual(self.store.get("project", "task", "test")["state"], "VERIFYING")
        self.reject("CI_CHECKS_NOT_PASSED", self.review, "test")

        self.refresh("dev")
        self.github.unknown.add("review")
        old = self.store.get("project", "github_pr", "dev")["revision"]
        self.reject("OPERATION_UNKNOWN", self.review, "dev", request="review-dev", revision=old)
        recovered = self.review("dev", request="review-dev", revision=old)
        self.assertEqual(self.review("dev", request="review-dev", revision=old), recovered)
        self.assertEqual([fields["reconcile_only"] for name, fields in self.github.calls if name == "review"],
                         [False, True])
        self.assertEqual(self.refresh("dev")["review"]["status"], "BLOCKED")
        self.github.pulls[1].update(merged=True, merge_commit_sha=M, state="closed")
        self.assertEqual(self.refresh("dev")["review"]["code"], "REVIEW_UNCONFIRMED")
        self.assertEqual(self.store.get("project", "task", "dev")["state"], "OUTPUT_READY")

    def test_unowned_rename_deletion_and_git_special_modes_block(self):
        self.github.files[1] = [{"filename": "src/new.py", "previous_filename": "unowned/old.py", "status": "renamed"}]
        self.reject("PR_PATH_SCOPE_VIOLATION", self.open_pr, "dev")
        self.github.files[1] = [{"filename": "unowned/deleted.py", "previous_filename": None, "status": "removed"}]
        self.reject("PR_PATH_SCOPE_VIOLATION", self.open_pr, "dev")
        self.github.files[1] = [{"filename": "src/link", "previous_filename": None, "status": "added"}]
        self.github.modes[(D, "src/link")] = "120000"
        self.reject("PR_TREE_MODE_UNSUPPORTED", self.open_pr, "dev")
        self.github.modes[(D, "src/link")] = "100644"
        self.open_pr("dev")
        self.github.modes[(D, "src/link")] = "160000"
        snapshot = self.refresh("dev")
        self.assertFalse(snapshot["paths_valid"])
        self.assertEqual(snapshot["path_violation"], "PR_TREE_MODE_UNSUPPORTED")
        self.reject("CI_CHECKS_NOT_PASSED", self.review, "dev")
        self.assertEqual(len([name for name, fields in self.github.calls if name == "pull"]), 1)

    def test_normalized_review_keeps_its_own_request_and_policy_binding(self):
        self.open_pr("dev")
        self.refresh("dev")
        self.review("dev")
        self.github.verified_review = True
        normalize = self.github.review_evidence
        self.assertEqual(self.refresh("dev")["review"]["status"], "PASS")
        for mismatch in ({"request_id": 9999}, {"policy_revision": "earlier-policy"}):
            with self.subTest(mismatch=mismatch):
                self.github.review_evidence = lambda *args, **kwargs: {**normalize(*args, **kwargs), **mismatch}
                self.assertEqual(self.refresh("dev")["review"]["status"], "BLOCKED")

    def test_open_pr_uses_the_bound_nondefault_feature_branch(self):
        task = self.store.get("project", "task", "dev")
        head = "feature/delivery/repair-42"
        self.github.branch_heads.pop("feature/dev")
        self.github.branch_heads[head] = D
        bound = self.store.put("project", "task", "dev", {
            **task, "branch": "feature/stale-plan-branch", "worktree_branch": f"refs/heads/{head}",
        }, task["revision"])
        pr = self.open_pr("dev", expected_revision=bound["revision"])
        self.assertEqual(pr["head_ref"], head)
        self.assertEqual(self.github.pulls[pr["number"]]["head_ref"], head)
        self.assertEqual(self.refresh("dev")["head_sha"], D)

    def test_merged_new_head_cannot_adopt_old_local_output(self):
        self.github.verified_review = True
        self.open_pr("dev")
        self.assertTrue(self.refresh("dev")["output_matches_head"])
        self.github.pulls[1]["head_sha"] = N
        self.github.by_commit[N] = [run(N, "develop")]
        self.assertFalse(self.refresh("dev")["output_matches_head"])
        self.review("dev")
        self.github.pulls[1].update(merged=True, merge_commit_sha=M, state="closed")
        refreshed = self.refresh("dev")
        self.assertEqual(refreshed["head_sha"], N)
        self.assertTrue(refreshed["included_in_phase"])
        self.assertEqual(refreshed["ci"]["status"], "PASS")
        self.assertEqual(refreshed["review"]["status"], "PASS")
        self.assertFalse(refreshed["output_matches_head"])
        task = self.store.get("project", "task", "dev")
        self.assertEqual(task["state"], "OUTPUT_READY")
        self.assertEqual(task["verified_git_commits"], [D])
        self.assertNotIn("verified_output_ref", task)

    def test_external_merge_with_current_output_ci_and_review_is_observed_without_completing_task(self):
        self.github.verified_review = True
        self.open_pr("dev")
        self.refresh("dev")
        self.review("dev")
        self.github.pulls[1].update(merged=True, merge_commit_sha=M, state="closed")
        refreshed = self.refresh("dev")
        self.assertTrue(refreshed["actual_merged"] and refreshed["included_in_phase"] and refreshed["output_matches_head"])
        self.assertEqual((refreshed["ci"]["status"], refreshed["review"]["status"]), ("PASS", "PASS"))
        self.assertNotIn("integration", refreshed)
        self.assertEqual(self.store.get("project", "task", "dev")["state"], "OUTPUT_READY")

    def ready_for_candidate(self, *, phase=None):
        if phase is not None:
            project = self.store.get("project", "project", "project")
            self.store.put("project", "project", "project", {**project, "target_branch": phase}, project["revision"])
            self.github.branch_heads[phase] = self.github.branch_heads.pop(self.phase)
            self.github.phase = self.phase = phase
        self.github.verified_review = True
        self.github.by_commit[T][0] = run(T, "test")
        for number, task, merge_sha in ((1, "dev", M), (2, "test", T)):
            self.open_pr(task)
            self.refresh(task)
            self.review(task)
            pull = self.github.pulls[number]
            pr = self.store.get("project", "github_pr", task)
            tested = str(number) * 40
            head, base = pull["head_sha"], pull["base_sha"]
            policy = ["integration"]
            relation = {"kind": "serial_integration", "base_sha": base, "target_sha": head,
                        "tested_sha": tested, "evidence_ref": pull["url"]}
            checks = delivery.check_ci(head, policy, [run(tested, "integration")], tested_sha=tested, sha_relationship=relation)
            self.store.put("project", "github_pr", task, {**pr, "integration": {
                "number": number, "repository_id": pull["repository_id"], "base_ref": pull["base_ref"],
                "head_ref": pull["head_ref"], "base_sha": base, "head_sha": head, "tested_sha": tested,
                "merge_commit": merge_sha, "checks_policy_digest": digest(policy), "checks": checks,
                "write_mode": "atomic_base",
            }}, pr["revision"])
            pull.update(merged=True, merge_commit_sha=merge_sha, state="closed")
            self.refresh(task)
            self.assertEqual(self.store.get("project", "task", task)["state"], "DONE")
        self.github.workflow_files = {
            "app.dmg": b"actual installer",
            "inputs.json": canonical({"source_commit": T, "main_base_sha": B, "workflow_run_id": BUILD_RUN_ID,
                                      "run_attempt": BUILD_RUN_ATTEMPT, "inputs": {"runtime": "fixture"},
                                      "installation_artifacts": [{
                                          "artifact_id": 99, "file_name": "app.dmg", "platform": "macos-arm64",
                                          "sha256": sha256(b"actual installer").hexdigest(),
                                          "check_id": run(T, "launch-macos")["id"],
                                      }]}).encode(),
        }
        files = self.command("artifacts.fetch", artifact_id=99, workflow_run_id=BUILD_RUN_ID, run_attempt=BUILD_RUN_ATTEMPT,
                             source_commit=T, expected_revision=self.store.get("project", "project", "project")["revision"])
        self.assertEqual(self.store.object_get("project", files["files"]["app.dmg"]["sha256"]), b"actual installer")
        return files

    def test_candidate_freeze_consumes_authored_report_and_persisted_facts(self):
        receipt = self.ready_for_candidate(phase="phase/review")
        project_revision = self.store.get("project", "project", "project")["revision"]
        item = {"requirement_id": "AC-WORK", "observation": "Tool installed and passed its smoke run.",
                "evidence_refs": [self.store.get("project", "github_pr", "test")["evidence_ref"]]}
        report = {
            "schema_version": 1, "candidate_id": "rc-1", "version": "1.0.0", "summary": "Actual phase work.",
            "source_commit": T, "main_base_sha": B, "requirements": [item], "verification": [item],
            "manual_acceptance": [{"requirement_id": "AC-WORK", "steps": ["Open the app"], "expected": "Window opens"}],
            "open_items": [], "artifact_files": [{"artifact_ref": receipt["artifact_ref"], "file_name": "app.dmg",
                                                  "platform": "macos-arm64"}],
            "build_input_file": {"artifact_ref": receipt["artifact_ref"], "file_name": "inputs.json"},
        }
        placeholder = self.store.object_put("project", canonical({**report, "summary": "<fill me>"}))
        self.reject("REPORT_INCOMPLETE", self.command, "report.submit", report_id="placeholder",
                    report_ref=placeholder, expected_revision=project_revision)
        incorrect = self.store.object_put("project", canonical({**report, "permission_mode": "brokered"}))
        self.reject("REPORT_EVIDENCE_MISMATCH", self.command, "report.submit", report_id="incorrect-mode",
                    report_ref=incorrect, expected_revision=project_revision)
        authored = self.store.object_put("project", canonical(report))
        controller = SimpleNamespace(store=self.store, project=lambda scope: self.store.get(scope, "project", scope))

        def committed_after_interruption(command, **fields):
            payload = {"scope_id": "project", "request_id": command + "-interrupted", "expected_revision": project_revision, **fields}

            async def prepare_outer_job():
                jobs = Jobs(controller)
                submitted = jobs.submit(command, payload, self.caller, lambda: self.fail("Unexpected worker replay"))
                future, = jobs.running
                future.cancel()
                await asyncio.gather(future, return_exceptions=True)
                return submitted

            queued = asyncio.run(prepare_outer_job())
            inner = self.flow.execute(command, {**payload, "request_id": "github-flow:" + payload["request_id"]},
                                      self.caller)
            restarted = Jobs(controller)
            completed = self.store.get("project", "job", queued["job_id"])
            self.assertEqual(completed["status"], "SUCCEEDED")
            self.assertEqual(completed["result"], inner)
            replay = restarted.submit(command, payload, self.caller, lambda: self.fail("Unexpected replay"))
            self.assertEqual(replay, queued)
            return inner["result"]

        submitted = committed_after_interruption("report.submit", report_id="report", report_ref=authored)
        validated = self.flow.execute("report.validate", {"scope_id": "project", "report_id": "report"}, self.caller)
        self.assertTrue(validated["valid"])
        self.assertEqual(validated["authored_report_ref"], authored)
        self.assertEqual(validated["report_ref"], submitted["report_ref"])
        effective = json.loads(self.store.object_get("project", submitted["report_ref"]))
        self.assertEqual(effective["permission_mode"], "identity")
        self.assertIn("repository-scoped", effective["permission_boundary"])
        self.assertEqual(json.loads(self.store.object_get("project", authored)), report)
        self.reject("INPUT_INVALID", self.command, "candidate.freeze", report_id="report", expected_revision=project_revision,
                    integrated=True, passed=True)
        selection = {"workflow_run_id": 61, "run_attempt": 2, "artifact_id": 70}
        self.reject("CI_CHECKOUT_UNVERIFIED", self.command, "candidate.freeze", report_id="report", expected_revision=project_revision)
        self.github.phase_checkout = B
        self.reject("CI_CHECKOUT_UNVERIFIED", self.command, "candidate.freeze", report_id="report", expected_revision=project_revision,
                    checkout_evidence=selection)
        self.assertEqual(self.store.find("project", "candidate"), [])
        self.github.phase_checkout = T
        current = self.store.get("project", "github_pr", "dev")
        stale = self.store.put("project", "github_pr", "dev", {
            **current, "integration": {**current["integration"], "write_mode": "head_only"},
        }, current["revision"])
        self.reject("CANDIDATE_PRS_INCOMPLETE", self.command, "candidate.freeze", report_id="report",
                    expected_revision=project_revision, checkout_evidence=selection)
        self.store.put("project", "github_pr", "dev", current, stale["revision"])
        from test_candidate_review_contract import prepare_review_fixture
        prepare_review_fixture(self, "rc-1", selection)
        project_revision = self.store.get("project", "project", "project")["revision"]
        candidate = committed_after_interruption("candidate.freeze", report_id="report",
                                                checkout_evidence=selection, expected_revision=project_revision)
        ref = candidate["integration_checkout_ref"]
        ci = json.loads(self.store.object_get("project", ref))
        self.assertIn(ref, candidate["evidence_refs"])
        self.assertEqual((ci["target_sha"], ci["tested_sha"], ci["reported_sha"]), (T, T, T))
        proof = ci["checkout_evidence"]
        self.assertEqual(proof["binding"]["phase_ref"], self.phase)
        self.assertEqual({name: proof[name] for name in selection}, selection)
        self.assertEqual(candidate["source_commit"], T)
        self.assertEqual(candidate["main_base_sha"], B)
        self.assertEqual(candidate["artifacts"][0]["sha256"], receipt["files"]["app.dmg"]["sha256"])
        self.assertEqual(candidate["candidate_report_ref"], submitted["report_ref"])

    def test_worker_can_only_open_its_own_role_pr(self):
        worker = Caller("dev-worker", "develop", "project", "dev", True)
        self.reject("PERMISSION_REQUIRED", self.open_pr, "test", caller=worker)
        result = self.open_pr("dev", caller=worker)
        self.assertEqual(result["role"], "develop")
        self.reject("PERMISSION_REQUIRED", self.command, "pr.refresh", caller=worker,
                    task_id="dev", expected_revision=1)


if __name__ == "__main__":
    unittest.main()
