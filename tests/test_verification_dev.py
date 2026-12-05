"""Drive the combined-verification contract with actual isolated Git commits."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from types import SimpleNamespace

from controller import delivery
from controller.ci_checkout import observe_checkout
from controller.errors import DeliveryError
from controller.storage import Store, canonical
from controller.verification import VerificationFlow, verifies_integration


SCOPE = "fixture"
CALLER = SimpleNamespace(role="operator", delegated=False, identity="operator:fixture")
POLICY = {"workflow_id": 210, "workflow_path": ".github/workflows/verify.yml", "producer_job": "checkout-evidence",
          "untrusted_step": "Install dependencies"}
SELECTION = {"workflow_run_id": 19, "run_attempt": 1, "artifact_id": 22}


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
                          check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


class Repository:
    owner, repo = "fixture", "project"

    def __init__(self, source, remote, pulls):
        self.source, self.remote, self.pulls = source, remote, pulls
        self.push_pins = []
        self.reported = self.tested = None
        self.checkout_correct = True
        self.conclusion = "success"
        self.check_id = 91
        self.lost_response = False

    def branch_head(self, role, ref):
        try:
            return git(self.remote, "show-ref", "--hash", "--verify", "refs/heads/" + ref)
        except subprocess.CalledProcessError:
            return None

    def branch_sha(self, role, branch):
        return self.branch_head(role, branch)

    def pull_request(self, role, number):
        return dict(self.pulls[number])

    def is_ancestor(self, role, ancestor, tip):
        command = subprocess.run(["git", "-C", str(self.source), "merge-base", "--is-ancestor", ancestor, tip], check=False)
        assert command.returncode in (0, 1)
        return command.returncode == 0

    def lease_token(self, role):
        assert role == "integrate"
        return "fixture-installation-token"

    def push(self, bare, url, token, pin):
        assert url == "https://github.com/fixture/project.git" and token == "fixture-installation-token"
        self.push_pins.append(pin)
        ref = pin["ref"]
        git(bare, "push", f"--force-with-lease={ref}:", str(self.remote), f"{pin['head_sha']}:{ref}")
        self.reported = self.tested = pin["head_sha"]
        self.branch = ref.removeprefix("refs/heads/")
        return "UNKNOWN" if self.lost_response else "UPDATED"

    def checkout_evidence(self, role, binding, identity):
        return observe_checkout(self, role, binding, identity)

    def workflow_attempt(self, role, run_id, attempt):
        return {"id": run_id, "run_attempt": attempt, "status": "completed", "workflow_id": POLICY["workflow_id"],
                "path": POLICY["workflow_path"], "repository": {"id": 70}, "head_repository": {"id": 70},
                "head_sha": self.reported, "head_branch": self.branch, "event": "push", "run_started_at": "2026-12-01T00:00:00Z",
                "updated_at": "2026-12-01T00:02:00Z"}

    def workflow_blob(self, role, path, commit):
        return git(self.source if commit != self.tested else self.remote, "rev-parse", f"{commit}:{path}")

    def artifact_metadata(self, role, artifact_id):
        parent = artifact_id == 22
        name = "coco-checkout-1-92" if parent else "coco-job-checkout-1-91"
        return {"id": artifact_id, "name": name, "expired": False, "digest": "sha256:" + "f" * 64,
                "created_at": "2026-12-01T00:01:00Z" if parent else "2026-12-01T00:00:15Z",
                "workflow_run": {"id": 19, "repository_id": 70, "head_repository_id": 70, "head_sha": self.reported}}

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        actual = self.tested if self.checkout_correct else self.pulls[3]["head_sha"]
        if artifact_id == 23:
            return {"checkout.json": canonical({"check_run_id": 91, "checked_out_sha": actual}).encode()}
        return {"coco-checkout.json": canonical({"schema_version": 2, "workflow_run_id": 19, "run_attempt": 1,
            "producer_check_run_id": 92, "jobs": {"91": {"checked_out_sha": actual, "artifact_id": 23,
                                                          "artifact_digest": "sha256:" + "f" * 64}}}).encode()}

    def workflow_attempt_jobs(self, role, run_id, attempt):
        return [{"id": 82, "run_id": run_id, "head_sha": self.reported, "name": "combination", "status": "completed",
                 "completed_at": "2026-12-01T00:00:40Z", "started_at": "2026-12-01T00:00:05Z",
                 "steps": [{"name": "Install dependencies", "started_at": "2026-12-01T00:00:25Z", "conclusion": "success"}],
                 "check_run_url": "https://api.github.com/repos/fixture/project/check-runs/91"},
                {"id": 83, "run_id": run_id, "head_sha": self.reported, "name": "checkout-evidence", "status": "completed",
                 "conclusion": "success", "started_at": "2026-12-01T00:00:45Z", "completed_at": "2026-12-01T00:01:20Z",
                 "check_run_url": "https://api.github.com/repos/fixture/project/check-runs/92"}]

    def check_runs(self, role, sha):
        assert sha == self.reported
        return [{"id": self.check_id, "name": "combination", "app_id": 7, "head_sha": sha, "status": "completed",
                 "conclusion": self.conclusion}]


class VerificationTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.source, self.remote = root / "checkout", root / "remote.git"
        self.source.mkdir()
        git(root, "init", "-b", "phase/one", str(self.source))
        git(root, "init", "--bare", str(self.remote))
        workflow = self.source / POLICY["workflow_path"]
        workflow.parent.mkdir(parents=True)
        workflow.write_text("Retained workflow definition\n")
        self.base = self.commit(POLICY["workflow_path"], "baseline")
        git(self.source, "push", str(self.remote), "phase/one")
        self.heads = {}
        pulls = {}
        self.store = Store(root / "home")
        self.addCleanup(self.store.close)
        baseline = self.store.object_put(SCOPE, b"Project baseline\n")
        workflow_id = git(self.source, "rev-parse", f"{self.base}:{POLICY['workflow_path']}")
        github = {"verification_checkout": {**POLICY, "workflow_blob": workflow_id}, "verification_checks": ["combination"],
                  "combined_verification_required": True, "pr_pairs": [{"test_task_id": "test", "develop_task_id": "develop"}]}
        self.project = self.store.put(SCOPE, "project", SCOPE, {"project_id": SCOPE, "epoch": 1, "repository_id": "70",
              "target_branch": "phase/one", "workspace": str(self.source), "baseline_ref": baseline, "policy": {"github": github}}, None)
        for role, number in (("develop", 3), ("test", 4)):
            git(self.source, "switch", "-c", f"work/{role}", self.base)
            head = self.commit(role + ".txt", role + " file\n")
            self.heads[role] = head
            manifest = self.store.object_put(SCOPE, canonical({"outputs": [{"git": head}]}))
            task = {"task_id": role, "kind": "change" if role == "develop" else "verification", "role": role,
                    "task_revision": 1, "brief_digest": "brief-" + role, "current_attempt_id": "attempt-" + role,
                    "state": "OUTPUT_READY", "verified_git_commits": [head], "output_manifest_ref": manifest}
            self.store.put(SCOPE, "task", role, task, None)
            self.store.put(SCOPE, "attempt", "attempt-" + role, {"task_id": role, "state": "SUCCEEDED", "terminal_confirmed": True}, None)
            self.store.put(SCOPE, "github_pr", role, {"number": number, "task_revision": 1, "task_brief_digest": "brief-" + role,
                "attempt_id": "attempt-" + role, "base_ref": "phase/one", "head_ref": f"work/{role}"}, None)
            pulls[number] = {"number": number, "repository_id": 70, "head_repository_id": 70, "base_ref": "phase/one",
                             "head_ref": f"work/{role}", "base_sha": self.base, "head_sha": head, "merged": False, "state": "open"}
            git(self.source, "push", str(self.remote), f"work/{role}")
        self.repo = Repository(self.source, self.remote, pulls)
        self.flow = VerificationFlow(self.store, self.repo, push_git=self.repo.push)

    def commit(self, rel, content):
        if rel != POLICY["workflow_path"]:
            (self.source / rel).write_text(content)
        git(self.source, "add", rel)
        git(self.source, "commit", "-m", rel)
        return git(self.source, "rev-parse", "HEAD")

    def prepare(self, request="prepare"):
        return self.flow.execute("verification.prepare", {"scope_id": SCOPE, "request_id": request,
               "expected_revision": self.project["revision"], "develop_task_id": "develop", "test_task_id": "test"}, CALLER)["result"]

    def observe(self, record, request="observe"):
        return self.flow.execute("verification.observe", {"scope_id": SCOPE, "request_id": request,
              "verification_id": record["verification_id"], "expected_revision": record["revision"], **SELECTION}, CALLER)["result"]

    def gate(self, role="develop", base=None):
        return self.flow.required_record(SCOPE, self.project, role, base_sha=base or self.base, head_sha=self.heads[role])

    def test_combine_separate_prs_and_bind_every_gate_to_the_checked_git_tree(self):
        with self.assertRaises(DeliveryError) as exc:
            self.gate()
        self.assertEqual(exc.exception.code, "INTEGRATION_COMBINATION_UNVERIFIED")
        prepared = self.prepare()
        self.assertEqual(self.prepare(), prepared)
        self.assertEqual(prepared["state"], "PUSHED")
        self.assertEqual(self.repo.push_pins, [{"ref": "refs/heads/" + prepared["branch"], "head_sha": prepared["tested_sha"],
                                                "previous_sha": None}])
        develop, test = prepared["stages"]
        self.assertEqual(git(self.remote, "show", "-s", "--format=%P", develop["commit"]).split(), [self.base, self.heads["develop"]])
        self.assertEqual(git(self.remote, "show", "-s", "--format=%P", test["commit"]).split(), [develop["commit"], self.heads["test"]])
        self.assertIn("develop.txt", git(self.remote, "ls-tree", "--name-only", prepared["tested_sha"]))
        self.assertIn("test.txt", git(self.remote, "ls-tree", "--name-only", prepared["tested_sha"]))
        self.assertEqual(self.repo.branch_head("integrate", "phase/one"), self.base)
        self.assertEqual({role: self.repo.branch_head("integrate", f"work/{role}") for role in self.heads}, self.heads)
        self.repo.checkout_correct = False
        blocked = self.observe(prepared)
        self.assertEqual((blocked["state"], blocked["ci"]["code"]), ("BLOCKED", "CI_CHECKOUT_UNVERIFIED"))
        self.repo.checkout_correct = True
        self.repo.conclusion = "failure"
        failed = self.observe(blocked, "fail")
        self.assertEqual(failed["state"], "FAIL")
        self.repo.conclusion = "success"
        passed = self.observe(failed, "pass")
        self.assertEqual(passed["evidence_ref"], self.gate())
        self.repo.check_id = 92
        with self.assertRaises(delivery.DeliveryError) as exc:
            self.gate()
        self.assertEqual(exc.exception.code, "CI_CHECKOUT_UNVERIFIED")
        self.assertEqual(self.store.get(SCOPE, "task", "test")["state"], "OUTPUT_READY")
        task, pr = self.flow.github._task_pr(SCOPE, "develop")
        proof = {"verification_evidence_ref": passed["evidence_ref"], "base_sha": self.base, "head_sha": self.heads["develop"]}
        self.assertTrue(verifies_integration(self.store, SCOPE, self.project, task, pr, proof))
        self.assertFalse(verifies_integration(self.store, SCOPE, self.project, task, pr, {**proof, "base_sha": prepared["tested_sha"]}))

    def test_develop_already_included_requires_new_base_and_fresh_verification(self):
        original = self.observe(self.prepare())
        git(self.source, "switch", "phase/one")
        git(self.source, "merge", "--no-ff", "-m", "Integrate Develop independently", self.heads["develop"])
        new_base = git(self.source, "rev-parse", "HEAD")
        git(self.source, "push", str(self.remote), "phase/one")
        self.repo.pulls[3].update(state="closed", merged=True, merge_commit_sha=new_base)
        self.repo.pulls[4]["base_sha"] = new_base
        develop, pr = self.flow.github._task_pr(SCOPE, "develop")
        self.store.put(SCOPE, "task", "develop", {**develop, "state": "DONE"}, develop["revision"])
        self.store.put(SCOPE, "github_pr", "develop", {**pr, "integration": {"write_mode": "native_merge_queue",
                       "merge_commit": new_base, "head_sha": self.heads["develop"]}}, pr["revision"])
        with self.assertRaises(DeliveryError) as exc:
            self.gate("test", new_base)
        self.assertEqual(exc.exception.code, "INTEGRATION_COMBINATION_UNVERIFIED")
        current = self.prepare("new-base")
        self.assertNotEqual(current["verification_id"], original["verification_id"])
        self.assertTrue(current["stages"][0]["already_included"])
        self.assertEqual(git(self.remote, "show", "-s", "--format=%P", current["tested_sha"]).split(), [new_base, self.heads["test"]])
        verified = self.observe(current, "after-develop")
        self.assertEqual(self.gate("test", new_base), verified["evidence_ref"])

    def test_lost_git_response_recovers_without_another_push(self):
        self.repo.lost_response = True
        with self.assertRaises(DeliveryError) as exc:
            self.prepare()
        self.assertEqual(exc.exception.code, "OPERATION_UNKNOWN")
        result = self.flow.execute("verification.reconcile", {"scope_id": SCOPE, "request_id": "reconcile",
                                   "verification_id": exc.exception.details["verification_id"]}, CALLER)["result"]
        self.assertEqual(result["state"], "PUSHED")
        self.assertEqual(result["push_evidence"], "reconciled_remote_head")
        self.assertEqual(self.prepare()["operation_id"], result["operation_id"])
        self.assertEqual(len(self.repo.push_pins), 1)

    def test_conflict_and_unverified_head_stop_before_remote_ref_creation(self):
        self.repo.pulls[4]["head_sha"] = self.heads["develop"]
        with self.assertRaises(DeliveryError) as exc:
            self.prepare()
        self.assertEqual(exc.exception.code, "VERIFICATION_SOURCE_UNVERIFIED")
        head = self.commit("develop.txt", "conflicts with Develop\n")
        self.repo.pulls[4]["head_sha"] = head
        git(self.source, "push", str(self.remote), "work/test")
        test, _ = self.flow.github._task_pr(SCOPE, "test")
        self.store.put(SCOPE, "task", "test", {**test, "verified_git_commits": [head]}, test["revision"])
        with self.assertRaises(DeliveryError) as exc:
            self.prepare("conflict")
        self.assertEqual(exc.exception.code, "VERIFICATION_MERGE_CONFLICT")
        self.assertEqual(self.repo.push_pins, [])
