import asyncio
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from controller import delivery
from controller.ci_checkout import checkout_binding
from controller.errors import DeliveryError
from controller.jobs import Jobs
from controller.release_flow import ReleaseFlow
from controller.storage import Store, canonical, digest


B, C, M, P, L = (letter * 40 for letter in "bcade")
TREE = "f" * 40
INSTALLERS = {"app.dmg": b"approved macOS installer", "app.exe": b"approved Windows installer"}


@dataclass(frozen=True)
class Caller:
    identity: str
    role: str
    project_id: str
    delegated: bool = False


def check(sha, name, conclusion):
    return {"id": sum(name.encode()), "name": name, "head_sha": sha, "app_id": 92,
            "status": "completed", "conclusion": conclusion}


class Remote:
    def __init__(self, store):
        self.store = store
        self.tip = B
        self.parents = {M: [B, C]}
        self.ancestors = {(B, C), (C, M), (M, L), (C, L)}
        self.tree = {B: TREE, C: TREE, M: TREE, P: TREE, L: TREE}
        self.protected = True
        self.tags = {}
        self.release = None
        self.calls = []
        self.lose_reply = set()
        self.hide_tag = False
        self.smoke_completion = "success"
        self.smoke_bound = True

    def call(self, kind, **kwargs):
        assert not self.store.db.in_transaction
        self.calls.append((kind, kwargs))

    def assert_write_intent(self, step):
        assert self.store.db.execute(
            "SELECT 1 FROM outbox WHERE kind=? AND status='PREPARED'", (f"release.{step}",),
        ).fetchone()

    def result(self, step, result):
        if step in self.lose_reply:
            self.lose_reply.remove(step)
            raise delivery.DeliveryError("GITHUB_WRITE_UNKNOWN", "Simulated loss after remote write")
        return result

    def branch_sha(self, role, branch):
        self.call("main", role=role, branch=branch)
        return self.tip

    def commit_tree(self, role, sha):
        self.call("tree", sha=sha)
        return self.tree[sha]

    def commit_parents(self, role, sha):
        self.call("parents", sha=sha)
        return self.parents.get(sha, [])

    def is_ancestor(self, role, ancestor, descendant):
        self.call("ancestry", ancestor=ancestor, descendant=descendant)
        return ancestor == descendant or (ancestor, descendant) in self.ancestors

    def promotion_evidence(self, role, *, target_branch, base_sha, source_sha):
        self.call("protected")
        if not self.protected:
            return None
        return {"protection_verified": True, "protection_ref": "trusted-rule",
                "kind": "merge_group", "evidence_ref": "trusted-group", "repository_id": 42,
                "target_branch": target_branch, "source_sha": source_sha, "base_sha": base_sha, "tested_sha": P}

    def check_runs(self, role, sha):
        self.call("checks", sha=sha)
        return [check(sha, "promote" if sha == P else "smoke", "success" if sha == P else self.smoke_completion)]

    def ensure_tag(self, role, tag, source, *, reconcile_only):
        self.call("tag", role=role, reconcile_only=reconcile_only)
        if not reconcile_only:
            self.assert_write_intent("tag")
        if tag in self.tags and self.tags[tag] != source:
            raise delivery.DeliveryError("GITHUB_TAG_CONFLICT", "Tag points elsewhere")
        if reconcile_only and (tag not in self.tags or self.hide_tag):
            return None
        self.tags[tag] = source
        return self.result("tag", {"tag": tag, "source_commit": source, "operation_marker": "tag-ref"})

    def tag_commit(self, role, tag):
        self.call("read-tag")
        return self.tags.get(tag)

    def ensure_draft_release(self, role, tag, source_commit, *, candidate_digest, name, notes,
                             expected_assets, reconcile_only):
        self.call("draft", role=role, reconcile_only=reconcile_only)
        if reconcile_only:
            return deepcopy(self.release)
        self.assert_write_intent("draft")
        self.release = {"remote_id": 500, "tag": tag, "draft": True, "assets": {}, "source_commit": source_commit,
                        "operation_marker": "draft-ref", "url": "https://github.com/owner/repo/releases/tag/v1.0"}
        return self.result("draft", deepcopy(self.release))

    def ensure_asset(self, role, release_id, name, data, *, expected, reconcile_only):
        self.call("asset", role=role, name=name, reconcile_only=reconcile_only)
        if reconcile_only and name not in self.release["assets"]:
            return None
        if not reconcile_only:
            self.assert_write_intent("asset")
            assert release_id == self.release["remote_id"] and data == INSTALLERS[name]
            self.release["assets"][name] = expected
        return self.result(f"asset:{name}", {"remote_id": 501, **expected, "operation_marker": "asset-ref"})

    def publish_release(self, role, tag, *, release_gate, reconcile_only):
        self.call("publish", role=role, reconcile_only=reconcile_only)
        assert release_gate["tag_commit"] == C and release_gate["main_commit"] == M
        assert release_gate["assets"] == self.release["assets"]
        if not reconcile_only:
            self.assert_write_intent("publish")
            self.release["draft"] = False
        return self.result("publish", deepcopy(self.release))

    def verify_downloaded_assets(self, role, release_id, expected):
        self.call("download", role=role)
        assert release_id == self.release["remote_id"] and self.release["draft"] is False
        return deepcopy(self.release["assets"])

    def release_smoke_evidence(self, role, *, release_id, tag, source_sha, expected_assets):
        self.call("smoke", role=role)
        return {"release_id": release_id, "tag": tag, "source_sha": source_sha, "evidence_ref": "smoke-evidence",
                "assets": expected_assets if self.smoke_bound else {}}


def with_frozen_candidate_review(store, manifest, *, base_tree, pr_number=3):
    """Provide the nonempty final-review receipt for tests of later delivery stages."""
    scope = manifest["project_id"]
    project = store.get(scope, "project", scope)
    github = project["policy"]["github"]
    github.setdefault("review_actor", "fixture-codex[bot]")
    github.setdefault("review_policy_revision", "fixture-review-v1")
    github.setdefault("review_evidence", {"format": "codex-review-state:v1", "user_id": 701, "app_id": 97})
    github.setdefault("integration_checks", ["fixture-phase-ci"])
    github.setdefault("integration_checkout", {
        "workflow_id": 87, "workflow_path": ".github/workflows/phase.yml", "workflow_blob": "b" * 40,
        "producer_job": "checkout-evidence", "untrusted_step": "Install dependencies",
    })
    store.put(scope, "project", scope, project, project["revision"])
    base, source, tree = manifest["main_base_sha"], manifest["source_commit"], manifest["source_tree"]
    assert base_tree != tree
    repository = int(project["repository_id"])
    checks = [{"id": index, "name": required["name"], "app_id": required["app_id"]}
              if isinstance(required, dict) else {"id": index, "name": required, "app_id": 92}
              for index, required in enumerate(github["integration_checks"], start=101)]
    checkout = checkout_binding(github["integration_checkout"], repository_id=repository, head_sha=source,
                                base_sha=base, tested_sha=source, workflow_commits=[base, source],
                                phase_ref=manifest["phase_id"])
    integration = store.object_put(scope, canonical({
        "status": "PASS", "target_sha": source, "reported_sha": source, "tested_sha": source, "checks": checks,
        "checkout_evidence": {"binding": checkout, "reported_sha": source,
                              "workflow_run_id": 50, "run_attempt": 1, "artifact_id": 66,
                              "checks": {str(check["id"]): {"name": check["name"], "checked_out_sha": source}
                                         for check in checks}},
    }))
    comment_id = 802
    binding = {"candidate_id": manifest["candidate_id"], "role": "integrate", "repository_id": repository,
               "run_id": project.get("run_id", "initial"), "authority_epoch": project["epoch"],
               "base_ref": "main", "head_ref": manifest["phase_id"], "base_sha": base, "head_sha": source,
               "review_policy_revision": github.get("review_policy_revision", "fixture-review-v1"),
               "review_policy_digest": digest([github.get("review_actor"), github.get("review_evidence")]),
               "number": pr_number, "remote_id": 9000 + pr_number, "open_marker": "coco:candidate-review:fixture"}
    evidence = {"status": "PASS", "base_sha": base, "head_sha": source, "base_tree": base_tree, "head_tree": tree,
                "binding": binding, "comparison": {"number": pr_number, "remote_id": binding["remote_id"],
                                                    "comparison_events": []},
                "provider_evidence": {"pr_number": pr_number, "repository_id": repository},
                "request_id": comment_id, "request": {"remote_id": comment_id, "integration_ref": integration}}
    review = store.object_put(scope, canonical(evidence))
    return {**manifest, "candidate_review_ref": review, "integration_checkout_ref": integration,
            "evidence_refs": [integration, review]}


def bind_open_promotion_fixture(store, candidate, *, pr_number):
    scope = candidate["project_id"]
    project = store.get(scope, "project", scope)
    return store.put(scope, "promotion_pull", candidate["candidate_id"], {
        "candidate_id": candidate["candidate_id"], "number": pr_number, "repository_id": int(project["repository_id"]),
        "base": "main", "head": candidate["phase_id"], "base_sha": candidate["main_base_sha"],
        "head_sha": candidate["source_commit"], "url": f"https://github.com/owner/repo/pull/{pr_number}",
        "candidate_review_ref": candidate["candidate_review_ref"],
    }, None)


class ReleaseFlowTests(unittest.TestCase):
    legacy_candidate = False
    phase = "phase/current"
    integration_checks = ["fixture-phase-ci"]

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "state")
        self.addCleanup(self.store.close)
        self.operator = Caller("operator-user", "operator", "project")
        self.leader = Caller("leader-session", "leader", "project")
        self.remote = Remote(self.store)
        self.flow = ReleaseFlow(self.store, self.remote)
        self.project = self.store.put("project", "project", "project", {
            "project_id": "project", "repository_id": "42", "epoch": 1, "permission_mode": "identity",
            "target_branch": self.phase,
            "control_status": "RUNNING", "state": "AWAITING_ACCEPTANCE",
            "policy": {"github": {"promotion_checks": [{"name": "promote", "app_id": 92}],
                                  "integration_checks": self.integration_checks, "release_smoke_checks": ["smoke"]}},
        }, None)
        files = []
        for name, source in INSTALLERS.items():
            ref = self.store.object_put("project", source)
            files.append({"file_name": name, "sha256": ref, "object_ref": ref, "size_bytes": len(source)})
        manifest = {"schema_version": 1, "candidate_id": "rc1", "project_id": "project", "version": "1.0",
                    "source_commit": C, "source_tree": TREE, "main_base_sha": B, "baseline_refs": {"specs": "spec"},
                    "phase_id": self.phase,
                    "effective_specs_snapshot": "spec", "artifacts": files}
        if not self.legacy_candidate:
            manifest = with_frozen_candidate_review(self.store, manifest, base_tree="0" * 40)
            self.project = self.store.get("project", "project", "project")
        self.candidate = {**manifest, "candidate_digest": delivery._digest(manifest)}
        self.store.put("project", "candidate", "rc1", self.candidate, None)
        self.approval = {"expected_candidate_digest": self.candidate["candidate_digest"],
                         "artifact_digests": {item["file_name"]: item["sha256"] for item in files},
                         "spec_revision": "spec", "raw_message": "I approve the inspected packages."}
        self.sequence = 0

    def command(self, command, *, caller=None, request=None, revision=None, **payload):
        self.sequence += 1
        if revision is None and command != "release.status":
            kind = "release" if command in {"release.advance", "release.finalize"} else "candidate"
            revision = self.store.get("project", kind, "rc1")["revision"]
        fields = {"scope_id": "project", "candidate_id": "rc1", **payload}
        if command != "release.status":
            fields.update(request_id=request or str(self.sequence), expected_revision=revision)
        response = self.flow.execute(command, fields, caller or self.operator)
        return response if command == "release.status" else response["result"]

    def reject(self, code, command, **fields):
        with self.assertRaises(DeliveryError) as error:
            self.command(command, **fields)
        self.assertEqual(error.exception.code, code)

    def promote(self):
        self.command("candidate.accept", **self.approval)
        self.command("promotion.prepare")
        self.remote.tip = M
        return self.command("promotion.reconcile")

    def test_decisions_reject_wrong_complete_binding_and_are_authenticated(self):
        for invalid in ({"expected_candidate_digest": "wrong"}, {"artifact_digests": {}}, {"spec_revision": "other"}):
            self.reject("CANDIDATE_APPROVAL_MISMATCH", "candidate.accept", **{**self.approval, **invalid})
            self.reject("CANDIDATE_APPROVAL_MISMATCH", "candidate.reject", **{**self.approval, **invalid})
        worker = Caller("worker", "develop", "project", True)
        self.reject("PERMISSION_REQUIRED", "candidate.accept", caller=worker, **self.approval)
        self.reject("PERMISSION_REQUIRED", "candidate.accept", caller=self.operator, actor_id="another-person",
                    **self.approval)
        declined = self.command("candidate.reject", caller=self.leader, actor_id="reviewing-user", **self.approval)
        record = self.store.get("project", "approval", declined["decision_ref"])
        self.assertEqual(record["authentication_source"], "leader_attested")
        self.assertEqual(record["recorded_by"], self.leader.identity)
        self.assertEqual(self.store.object_get("project", record["raw_message_ref"]).decode(), self.approval["raw_message"])
        self.assertEqual(self.command("release.status")["decision"], "REJECTED")
        self.reject("CANDIDATE_REJECTED", "candidate.accept", **self.approval)
        self.assertEqual(self.remote.calls, [])

    def test_hold_and_separate_approval_block_promotion_until_explicit_release(self):
        accepted = self.command("candidate.accept", hold=True, request="accept", revision=1, **self.approval)
        self.assertEqual(self.command("candidate.accept", hold=True, request="accept", revision=1, **self.approval), accepted)
        self.assertTrue(self.command("release.status")["hold"])
        self.reject("RELEASE_NOT_AUTHORIZED", "promotion.prepare")
        self.assertEqual(self.remote.calls, [])
        project = self.store.get("project", "project", "project")
        project["policy"]["release"] = {"approvalMode": "separate_release_approval"}
        self.store.put("project", "project", "project", project, project["revision"])
        self.command("candidate.accept", **self.approval)
        self.reject("RELEASE_NOT_AUTHORIZED", "promotion.prepare")
        separate = self.command("release.approve", **self.approval)
        self.assertEqual(self.command("promotion.prepare")["release_authority_ref"], separate["decision_ref"])

    def test_promotion_requires_prior_protection_exact_base_tree_and_ancestry(self):
        self.command("candidate.accept", **self.approval)
        self.remote.tip = M
        self.reject("PROMOTION_PREFLIGHT_REQUIRED", "promotion.reconcile")
        self.assertEqual(self.store.find("project", "spec_activation"), [])
        self.reject("PROMOTION_MAIN_MOVED", "promotion.prepare")
        self.remote.tip = B
        self.remote.protected = False
        self.reject("PROMOTION_PROTECTION_UNVERIFIED", "promotion.prepare")
        self.remote.protected = True
        self.command("promotion.prepare")

        self.remote.tip = M
        self.remote.parents[M] = [L, C]
        self.reject("PROMOTION_RESULT_MISMATCH", "promotion.reconcile")
        self.remote.parents[M] = [B, C]
        self.remote.tree[M] = "wrong-tree"
        self.reject("PROMOTION_RESULT_MISMATCH", "promotion.reconcile")
        self.remote.tree[M] = TREE
        self.remote.ancestors.remove((C, M))
        self.reject("PROMOTION_RESULT_MISMATCH", "promotion.reconcile")
        self.remote.ancestors.add((C, M))
        promotion = self.command("promotion.reconcile")
        self.assertEqual(promotion["verified_promotion"]["main_commit"], M)
        activation = self.store.get("project", "spec_activation", "rc1")
        self.assertEqual(activation["activation_commit"], M)
        self.assertEqual(activation["source_commit"], C)

    def test_timeout_on_each_remote_write_reconciles_and_never_republishes(self):
        promotion = self.promote()
        self.assertEqual(promotion["state"], "PROMOTED")
        self.remote.tip = L
        release = self.command("release.request")
        pending_steps = [
            ("tag", "TAG_VERIFIED"), ("draft", "UPLOADING"), ("asset:app.dmg", "UPLOADING"),
            ("asset:app.exe", "READY_TO_PUBLISH"), ("publish", "PUBLISHED"),
        ]
        for step, stage in pending_steps:
            request, revision = f"lost-{step}", release["revision"]
            self.remote.lose_reply.add(step)
            self.reject("OPERATION_UNKNOWN", "release.advance", request=request, revision=revision)
            release = self.command("release.advance", request=request, revision=revision)
            self.assertEqual(release["stage"], stage)
            self.assertEqual(self.command("release.advance", request=request, revision=revision), release)
        self.assertEqual([part["reconcile_only"] for kind, part in self.remote.calls if kind == "publish"],
                         [False, True])
        self.assertEqual(int(self.store.db.execute("SELECT COUNT(*) FROM outbox WHERE status='CONFIRMED'").fetchone()[0]), 5)
        self.assertEqual(self.command("release.advance")["stage"], "DOWNLOAD_VERIFIED")
        self.remote.smoke_completion = "failure"
        failed = self.command("release.advance")
        self.assertEqual(failed["stage"], "DOWNLOAD_VERIFIED")
        self.assertEqual(failed["health"], "FAIL")
        self.assertFalse(self.remote.release["draft"])
        self.remote.smoke_completion = "success"
        self.remote.smoke_bound = False
        self.assertEqual(self.command("release.advance")["health"], "BLOCKED")
        self.remote.smoke_bound = True
        verified = self.command("release.advance")
        self.assertEqual(verified["stage"], "SMOKE_VERIFIED")
        report = {
            "schema_version": 1, "summary": "Published and verified both approved packages.",
            "candidate_id": "rc1", "candidate_digest": self.candidate["candidate_digest"],
            "source_commit": C, "main_commit": M,
            "release_id": verified["remote_id"], "release_url": verified["url"], "tag": verified["tag"],
            "assets": verified["assets"], "download_evidence_ref": verified["download_evidence_ref"],
            "smoke_evidence_ref": verified["smoke_evidence_ref"],
        }
        bad = self.store.object_put("project", canonical({**report, "assets": {}}))
        self.reject("REPORT_EVIDENCE_MISMATCH", "release.finalize", report_ref=bad)
        authored = self.store.object_put("project", canonical(report))
        finalized = self.command("release.finalize", report_ref=authored)
        self.assertEqual(finalized["stage"], "COMPLETE")
        self.assertEqual(finalized["authored_report_ref"], authored)
        effective = json.loads(self.store.object_get("project", finalized["report_ref"]))
        self.assertEqual(effective["permission_mode"], "identity")
        self.assertIn("repository-scoped", effective["permission_boundary"])
        self.assertEqual(json.loads(self.store.object_get("project", authored)), report)
        project = self.store.get("project", "project", "project")
        self.assertEqual(project["state"], "RELEASED")
        self.assertEqual(project["release_report_ref"], finalized["report_ref"])

    def test_unknown_tag_absence_only_reconciles_and_conflicting_tag_is_never_replaced(self):
        self.promote()
        record = self.command("release.request")
        revision = record["revision"]
        self.remote.lose_reply.add("tag")
        self.reject("OPERATION_UNKNOWN", "release.advance", request="tag-pending", revision=revision)
        self.remote.hide_tag = True
        self.reject("OPERATION_UNKNOWN", "release.advance", request="tag-pending", revision=revision)
        self.assertEqual(self.command("release.status")["operations"][0]["status"], "UNKNOWN")
        self.assertEqual([part["reconcile_only"] for kind, part in self.remote.calls if kind == "tag"], [False, True])
        self.remote.hide_tag = False
        self.remote.tags["v1.0"] = M
        self.reject("GITHUB_TAG_CONFLICT", "release.advance", request="tag-pending", revision=revision)
        self.assertEqual(self.remote.tags["v1.0"], M)
        self.assertEqual(self.command("release.status")["release"]["stage"], "REQUESTED")

    def test_restarted_job_recovers_confirmed_receipt_before_outer_acknowledgement(self):
        self.promote()
        release = self.command("release.request")
        payload = {"scope_id": "project", "candidate_id": "rc1", "request_id": "interrupted-ack",
                   "expected_revision": release["revision"]}
        controller = SimpleNamespace(store=self.store, project=lambda _: self.project)

        async def interrupt():
            jobs = Jobs(controller)
            submitted = jobs.submit("release.advance", payload, self.operator, lambda: self.fail("Unexpected replay"))
            future, = jobs.running
            future.cancel()
            await asyncio.gather(future, return_exceptions=True)
            return submitted["job_id"]

        job_id = asyncio.run(interrupt())
        self.assertEqual(self.store.get("project", "job", job_id)["status"], "RUNNING")
        receipt = self.flow.execute("release.advance", {**payload, "request_id": "github-flow:interrupted-ack"},
                                    self.operator)
        remote_calls = list(self.remote.calls)
        restarted_store = Store(self.store.root)
        try:
            Jobs(SimpleNamespace(store=restarted_store))
            completed = restarted_store.get("project", "job", job_id)
            self.assertEqual(completed["status"], "SUCCEEDED")
            self.assertEqual(completed["result"], receipt)
            self.assertEqual(completed["remote_operation_id"], receipt["result"]["operation_id"])
        finally:
            restarted_store.close()
        self.assertEqual(self.remote.calls, remote_calls)

    def test_changed_candidate_bytes_or_unverified_main_stop_before_remote_write(self):
        self.promote()
        self.command("release.request")
        self.remote.tip = L
        self.remote.ancestors.remove((M, L))
        self.reject("RELEASE_SOURCE_UNCONFIRMED", "release.advance")
        self.assertEqual([kind for kind, _ in self.remote.calls if kind == "tag"], [])
        self.remote.tip = M
        original_get = self.store.object_get
        corrupt_name = self.candidate["artifacts"][0]["sha256"]

        def changed_bytes(scope, key):
            return b"different signatures" if key == corrupt_name else original_get(scope, key)

        self.store.object_get = changed_bytes
        self.reject("ARTIFACT_BYTES_MISMATCH", "release.advance")
        self.assertEqual([kind for kind, _ in self.remote.calls if kind == "tag"], [])


if __name__ == "__main__":
    unittest.main()
