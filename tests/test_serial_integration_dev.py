from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from adapters.github import GitHubAdapter
from adapters.github_auth import branch_protection_reader

from controller import delivery
from controller.ci_checkout import checkout_binding
from controller.core import Caller
from controller.errors import DeliveryError
from controller.github_flow import GitHubFlow
from controller.release_flow import ReleaseFlow
from controller.serial_integration import SerialIntegration
from controller.storage import Store, canonical, digest
from test_release_flow_dev import bind_open_promotion_fixture, with_frozen_candidate_review


CHECKOUT_POLICY = {"workflow_id": 15, "workflow_path": ".github/workflows/review.yml", "workflow_blob": "d" * 40, "producer_job": "checkout-evidence", "untrusted_step": "Install dependencies"}


def run(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def check(name, sha):
    return {"id": sum(name.encode()), "name": name, "head_sha": sha, "app_id": 27, "status": "completed", "conclusion": "success"}


class Remote:
    def __init__(self, store, repo, base, head, tested, merge, *, phase="phase/current"):
        self.store, self.repo = store, repo
        self.branches = {phase: base, "main": base}
        self.pulls = {1: self.pr(1, phase, "feature/dev", base, head, tested)}
        self.required = {"strict": True, "checks": [{"context": name, "app_id": 27} for name in ("integration", "promotion")]}
        self.protection = {"enforce_admins": {"enabled": True}, "allow_force_pushes": {"enabled": False},
                           "allow_deletions": {"enabled": False}, "required_linear_history": {"enabled": False},
                           "restrictions": {"apps": [{"id": 42}], "users": [], "teams": []}}
        self.checks = {tested: [check("integration", tested), check("promotion", tested)], head: [check("worker", head)]}
        self.merge = merge
        self.before_merge = lambda: None
        self.lose_reply = False
        self.writes = []

    def pr(self, number, target, source, base, head, tested):
        return {"number": number, "state": "open", "draft": False, "merged": False, "merge_commit_sha": tested,
                "head_sha": head, "head_ref": source, "head_repository_id": 34, "base_sha": base, "base_ref": target,
                "repository_id": 34, "repository_full_name": "test/repo", "url": f"https://example.com/pr/{number}",
                "changed_files": 1}

    def outside(self):
        assert not self.store.db.in_transaction

    def pull_request(self, role, number):
        self.outside()
        return deepcopy(self.pulls[number])

    def branch_sha(self, role, target):
        self.outside()
        return self.branches[target]

    def commit_parents(self, role, sha):
        self.outside()
        return run(self.repo, "show", "-s", "--format=%P", sha).split()

    def commit_tree(self, role, sha):
        self.outside()
        return run(self.repo, "rev-parse", sha + "^{tree}")

    def is_ancestor(self, role, parent, child):
        self.outside()
        return subprocess.run(["git", "-C", str(self.repo), "merge-base", "--is-ancestor", parent, child],
                              capture_output=True).returncode == 0

    def check_runs(self, role, sha):
        self.outside()
        return self.checks.get(sha, [])

    def checkout_evidence(self, role, binding, identity, *, run=None):
        reported = run["head_sha"] if run else binding["head_sha"]
        return {**identity, "binding": binding, "reported_sha": reported, "receipt_digest": digest(identity),
                "checks": {str(check["id"]): {"job_id": check["id"], "name": check["name"],
                           "checked_out_sha": binding["tested_sha"]} for check in self.check_runs(role, reported)}}

    def pull_files(self, role, number):
        self.outside()
        return [{"filename": "owned.txt", "status": "added"}]

    def file_modes(self, role, sha, paths):
        self.outside()
        return {path: run(self.repo, "ls-tree", sha, path).split()[0] for path in paths}

    def review_facts(self, role, number):
        pr = self.pull_request(role, number)
        return {"head_sha": pr["head_sha"], "base_sha": pr["base_sha"]}

    def review_evidence(self, role, number, *, request, raw_facts, actor=None, trust=None):
        return {"actor": "reviewer", "head_sha": raw_facts["head_sha"], "policy_revision": "v1", "completed": True,
                "parsed": True, "request_id": request["remote_id"], "review_id": 502, "findings": []}

    def serial_protection(self, target):
        self.outside()
        return {"app_id": 42, "installation_id": 404, "protection": deepcopy(self.protection),
                "required_status_checks": deepcopy(self.required)}

    def merge_pull_request(self, pr_number, *, head_sha, operation):
        self.outside()
        pending = self.store.db.execute("SELECT status FROM outbox WHERE id=?", (operation,)).fetchone()
        assert pending["status"] == "DISPATCHED"
        self.before_merge()
        self.writes.append((pr_number, head_sha))
        pr = self.pulls[pr_number]
        assert pr["head_sha"] == head_sha
        self.branches[pr["base_ref"]] = self.merge
        pr.update(state="closed", merged=True, merge_commit_sha=self.merge)
        if self.lose_reply:
            raise delivery.DeliveryError("GITHUB_WRITE_UNKNOWN", "Test lost response after writing target")
        return self.merge

    def merge_pull_request_at_base(self, pr_number, *, base_sha, tested_sha, head_sha, operation):
        pr = self.pulls[pr_number]
        self.before_merge()
        if self.branches[pr["base_ref"]] != base_sha or pr["merge_commit_sha"] != tested_sha:
            raise delivery.DeliveryError("GITHUB_HTTP_ERROR", "Expected base or tested merge changed",
                                         operation_marker=operation, status=409)
        with patch.object(self, "before_merge", return_value=None):
            return self.merge_pull_request(pr_number, head_sha=head_sha, operation=operation)

    def open_promotion_pull(self, *, head, base, head_sha, base_sha, candidate_id, marker, reconcile_only):
        self.outside()
        if not reconcile_only:
            assert self.branches[head] == head_sha and self.branches[base] == base_sha
            self.pulls[2] = self.pr(2, base, head, base_sha, head_sha, self.pulls[1]["merge_commit_sha"])
        return {"number": 2} if 2 in self.pulls else None


class SerialTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.repo = self.path / "git"
        self.repo.mkdir()
        run(self.repo, "init", "-b", "main")
        run(self.repo, "config", "user.name", "Local Tests")
        run(self.repo, "config", "user.email", "tests@example.invalid")
        run(self.repo, "commit", "--allow-empty", "-m", "base")
        self.base = run(self.repo, "rev-parse", "HEAD")
        (self.repo / "owned.txt").write_text("tested work")
        run(self.repo, "add", "owned.txt")
        run(self.repo, "commit", "-m", "task work")
        self.head = run(self.repo, "rev-parse", "HEAD")
        self.tree = run(self.repo, "rev-parse", "HEAD^{tree}")
        parents = ("-p", self.base, "-p", self.head)
        self.tested = run(self.repo, "commit-tree", self.tree, *parents, "-m", "simulated merge")
        self.merge = run(self.repo, "commit-tree", self.tree, *parents, "-m", "actual protected merge")
        self.store = Store(self.path / "store")
        self.addCleanup(self.store.close)
        self.remote = Remote(self.store, self.repo, self.base, self.head, self.tested, self.merge)
        self.caller = Caller("leader", "leader", "p")
        self.operator = Caller("operator", "operator")
        self.flow = SerialIntegration(self.store, self.remote)
        self.seed("p")

    def seed(self, scope):
        project = self.store.put(scope, "project", scope, {
            "project_id": scope, "repository_id": "34", "target_branch": "phase/current", "epoch": 5,
            "control_status": "ACTIVE", "policy": {"github": {"pre_review_checks": {"develop": ["worker"]},
                "pre_review_checkout": {"develop": CHECKOUT_POLICY},
                "review_actor": "reviewer", "review_policy_revision": "v1", "integration_checks": ["integration"],
                "promotion_checks": ["promotion"]}},
        }, None)
        artifact = self.store.object_put(scope, b"worker output")
        output = self.store.object_put(scope, canonical({"outputs": [{"kind": "object", "ref": artifact}]}))
        self.store.put(scope, "attempt", "attempt", {"state": "SUCCEEDED", "terminal_confirmed": True}, None)
        self.store.put(scope, "task", "dev", {
            "task_id": "dev", "role": "develop", "kind": "change", "task_revision": 1, "state": "OUTPUT_READY",
            "current_attempt_id": "attempt", "brief_digest": "brief", "verified_git_commits": [self.head],
            "output_manifest_ref": output, "owned_paths": ["owned.txt"], "dependencies": [],
        }, None)
        binding = checkout_binding(CHECKOUT_POLICY, repository_id=34, head_sha=self.head, base_sha=self.base,
                                   tested_sha=self.head, workflow_commits=[self.base, self.head, self.tested], pr_number=1)
        receipt = self.remote.checkout_evidence("develop", binding, {"workflow_run_id": 91, "run_attempt": 1, "artifact_id": 22})
        self.store.put(scope, "github_pr", "dev", {"number": 1, "head_ref": "feature/dev", "base_ref": "phase/current",
            "task_revision": 1, "task_brief_digest": "brief", "attempt_id": "attempt", "task_id": "dev",
            "ci": {"checkout_evidence": receipt},
            "review_requests": [{"head_sha": self.head, "policy_revision": "v1", "remote_id": 501}]}, None)
        return project

    def phase(self, request="github-flow:merge", *, scope="p", flow=None, caller=None):
        return (flow or self.flow).execute("pr.integrate", {
            "scope_id": scope, "task_id": "dev", "request_id": request, "expected_revision": 1,
        }, caller or self.caller)

    def reject(self, code, operation, *args, **kwargs):
        with self.assertRaises(DeliveryError) as failed:
            operation(*args, **kwargs)
        self.assertEqual(failed.exception.code, code)
        return failed.exception

    def test_only_exact_tested_combination_and_protection_can_merge(self):
        with patch.object(self.remote, "merge_pull_request_at_base", None):
            self.reject("GITHUB_TARGET_CAS_UNVERIFIED", self.phase, "head-only")
        self.assertEqual(self.remote.writes, [])
        old = self.remote.checks.pop(self.tested)
        self.remote.checks[self.head].append(check("integration", self.head))
        self.reject("CI_CHECKS_NOT_PASSED", self.phase, "wrong-sha")
        self.assertEqual(self.remote.writes, [])
        self.remote.checks[self.tested] = old
        self.remote.protection["restrictions"]["users"] = [{"id": 9}]
        self.reject("GITHUB_SINGLE_WRITER_UNVERIFIED", self.phase, "wrong-writer")
        self.assertEqual(self.remote.writes, [])
        self.remote.protection["restrictions"]["users"] = []
        result = self.phase()["result"]
        self.assertEqual(result["integration"]["tested_sha"], self.tested)
        self.assertEqual(result["integration"]["write_mode"], "atomic_base")
        self.assertEqual(result["merge_commit"], self.merge)
        self.assertEqual(self.store.get("p", "task", "dev")["state"], "DONE")
        self.assertEqual(self.remote.writes, [(1, self.head)])
        self.assertEqual(self.phase()["result"], result)
        refresh = GitHubFlow(self.store, self.remote).execute("pr.refresh", {
            "scope_id": "p", "task_id": "dev", "request_id": "refresh-integrated", "expected_revision": result["revision"],
        }, self.caller)["result"]
        self.assertEqual(refresh["integration"]["merge_commit"], self.merge)

    def test_old_confirmed_outbox_receipt_without_atomic_base_cannot_be_adopted(self):
        operation = self.phase()["result"]["operation_id"]
        self.store.db.execute("UPDATE outbox SET data=json_remove(data,'$.write_mode') WHERE id=?", (operation,))
        self.reject("GITHUB_TARGET_CAS_UNVERIFIED", self.phase)
        self.assertEqual(self.remote.writes, [(1, self.head)])

    def test_same_repository_target_is_locked_across_projects_through_unknown(self):
        self.seed("other")
        second = Store(self.store.root)
        self.addCleanup(second.close)
        other = SerialIntegration(second, self.remote)
        witness = lambda: self.reject("GITHUB_TARGET_BUSY", self.phase, "foreign", scope="other", flow=other,
                                      caller=self.operator)
        self.remote.before_merge = witness
        self.remote.lose_reply = True
        failed = self.reject("OPERATION_UNKNOWN", self.phase)
        self.assertEqual(failed.details["operation_status"], "UNKNOWN")
        witness()
        result = self.flow.execute("pr.integrate.reconcile", {"scope_id": "p", "task_id": "dev", "request_id": "reconcile",
                                                              "original_request_id": "merge"}, self.operator)["result"]
        self.assertEqual(result["merge_commit"], self.merge)
        self.assertEqual(result["original_caller_identity"], self.caller.identity)
        self.assertEqual(self.remote.writes, [(1, self.head)])
        self.assertEqual(self.store.all("github_target_lease")[0][1]["status"], "RELEASED")

    def test_base_moves_after_checks_and_protection_so_no_merge_is_dispatched(self):
        protection = self.remote.serial_protection
        observations = []

        def race(target):
            observations.append(target)
            if len(observations) == 2:
                self.remote.branches[target] = self.head
            return protection(target)

        with patch.object(self.remote, "serial_protection", side_effect=race):
            self.reject("INTEGRATION_PR_CHANGED", self.phase)
        self.assertEqual(self.remote.writes, [])
        self.assertEqual(self.store.all("github_target_lease")[0][1]["status"], "RELEASED")

    def test_promotion_requires_immutable_candidate_protection_and_dispatch(self):
        self.remote.branches["phase/current"] = self.head
        asset = self.store.object_put("p", b"candidate installer")
        manifest = {"schema_version": 1, "candidate_id": "rc1", "project_id": "p", "phase_id": "phase/current", "version": "1.0",
                    "source_commit": self.head, "source_tree": self.tree, "main_base_sha": self.base,
                    "baseline_refs": {"specs": "spec"}, "effective_specs_snapshot": "spec",
                    "artifacts": [{"file_name": "app.dmg", "sha256": asset, "object_ref": asset, "size_bytes": 19}]}
        manifest = with_frozen_candidate_review(self.store, manifest,
                                                base_tree=run(self.repo, "rev-parse", self.base + "^{tree}"),
                                                pr_number=2)
        fingerprint = delivery._digest(manifest)
        self.store.put("p", "candidate", "rc1", {**manifest, "candidate_digest": fingerprint}, None)
        release = ReleaseFlow(self.store, self.remote)
        base = {"scope_id": "p", "candidate_id": "rc1", "expected_revision": 1}
        command = lambda name, **data: release.execute(name, {**base, "request_id": name, **data}, self.operator)
        self.reject("CANDIDATE_APPROVAL_MISMATCH", command, "promotion.open")
        command("candidate.accept", expected_candidate_digest=fingerprint, artifact_digests={"app.dmg": asset},
                spec_revision="spec", raw_message="I approve the inspected installer and its release", hold=False)
        base["expected_revision"] = self.store.get("p", "candidate", "rc1")["revision"]
        self.remote.open_promotion_pull(head="phase/current", base="main", head_sha=self.head,
                                        base_sha=self.base, candidate_id="rc1", marker="fixture", reconcile_only=False)
        bind_open_promotion_fixture(self.store, manifest, pr_number=2)
        command("promotion.prepare")
        self.reject("PROMOTION_PREFLIGHT_REQUIRED", command, "promotion.reconcile")
        with patch.object(self.remote, "merge_pull_request_at_base", None):
            self.reject("PROMOTION_EXCLUSIVE_WRITER_UNVERIFIED", self.flow.execute, "promotion.apply",
                        {**base, "request_id": "head-only"}, self.operator)
        self.assertEqual(self.remote.writes, [])
        self.remote.branches["main"] = self.head
        self.reject("PROMOTION_MAIN_MOVED", self.flow.execute, "promotion.apply", {**base, "request_id": "moved"}, self.operator)
        self.assertEqual(self.remote.writes, [])
        self.remote.branches["main"] = self.base

        def racing_writer():
            self.remote.branches["main"] = self.head

        with patch.object(self.remote, "before_merge", side_effect=racing_writer):
            self.reject("GITHUB_HTTP_ERROR", self.flow.execute, "promotion.apply", {**base, "request_id": "racing"}, self.operator)
        self.assertEqual(self.remote.writes, [])
        self.assertEqual(self.remote.branches["main"], self.head)
        self.remote.branches["main"] = self.base
        result = self.flow.execute("promotion.apply", {**base, "request_id": "actual"}, self.operator)["result"]
        self.assertEqual(result["verified_promotion"]["main_commit"], self.merge)
        self.assertEqual(result["verified_promotion"]["source_commit"], self.head)
        self.assertEqual(result["verified_promotion"]["write_mode"], "atomic_base")
        self.assertEqual(self.store.get("p", "spec_activation", "rc1")["activation_commit"], self.merge)


class ProtectionTransportTest(TestCase):
    def test_separate_reader_has_only_an_administration_read_scope(self):
        calls = []
        def http(method, url, headers, body):
            calls.append((method, url, headers["Authorization"], json.loads(body) if body else None))
            if url.endswith("/access_tokens"):
                expiry = datetime.now(timezone.utc) + timedelta(minutes=59)
                result = {"expires_at": expiry.isoformat(), "token": "synthetic-read-token", "repository_selection": "selected",
                          "repositories": [{"id": 34}], "permissions": {"administration": "read", "metadata": "read"}}
                return 201, {}, json.dumps(result).encode()
            return 200, {}, b"{}"

        with TemporaryDirectory() as folder:
            keys = Path(folder)
            private_key = keys / "readonly.pem"
            private_key.write_bytes(generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
                Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
            private_key.chmod(0o600)
            config = keys / "protection.json"
            config.write_text(json.dumps({"schema_version": 1, "apps": {"integrate": {"app_id": 45, "installation_id": 55,
                "private_key_path": private_key.name, "repository_ids": [34], "permissions": {"administration": "read"}}}}))
            config.chmod(0o600)
            reader = branch_protection_reader(config, 34, transport=http)
            adapter = GitHubAdapter("org", "repository", transport=http, protection_reader=reader,
                                    identities={"integrate": {"app_id": 42, "installation_id": 404, "token_ref": "writer"}},
                                    token_provider=lambda reference: "synthetic-integrate-token")
            self.assertEqual(adapter.serial_protection("phase/current")["app_id"], 42)

        self.assertEqual(calls[0][3], {"repository_ids": [34], "permissions": {"administration": "read"}})
        self.assertTrue(all(method == "GET" and auth == "Bearer synthetic-read-token" for method, _, auth, _ in calls[1:3]))
        self.assertIn("/branches/phase%2Fcurrent/protection", calls[1][1])
