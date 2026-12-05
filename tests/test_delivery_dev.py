from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import unittest
from urllib.parse import urlsplit
from zipfile import ZipFile

from adapters.github import GitHubAdapter, app_manifests
from controller import delivery


INSTALLER = b"the original signed installer"
FILE = "CoCo.dmg"
DIGEST = sha256(INSTALLER).hexdigest()
ASSETS = {FILE: {"sha256": DIGEST, "size_bytes": len(INSTALLER)}}


def run(sha, *, number=1, conclusion="success", status="completed", app_id=42):
    return {"id": number, "name": "tests", "head_sha": sha, "status": status,
            "conclusion": conclusion, "app_id": app_id}


def evidence():
    return {"head_sha": "C", "actor": "codex[bot]", "policy_revision": "review-1",
            "completed": True, "parsed": True, "request_id": 5, "review_id": 6,
            "findings": []}


def pair():
    return {
        "test": {"role": "test", "number": 5, "head_sha": "T", "integrated": True,
                 "merge_commit": "MT", "included_in_source": True},
        "develop": {"role": "develop", "number": 6, "head_sha": "D", "integrated": True,
                    "merge_commit": "MD", "included_in_source": True},
    }


def candidate_inputs():
    manifest = {
        "schema_version": 1, "candidate_id": "rc-1", "version": "1.0.0",
        "project_id": "project", "phase_id": "phase", "source_commit": "C", "source_tree": "tree-C",
        "main_base_sha": "B", "baseline_refs": {"specs": "spec-snapshot", "requirements": "requirements",
                                             "contracts": "contracts"},
        "build": {"head_sha": "C", "workflow_run_id": 1, "run_attempt": 1,
                  "workflow_revision": "wf@C", "input_manifest": "build-inputs"},
        "artifacts": [{"file_name": FILE, **ASSETS[FILE], "artifact_id": 7, "platform": "macos-arm64",
                       "installation_evidence_ref": "install-success"}],
        "evidence_refs": ["ci-1", "review-ref"], "candidate_report_ref": "candidate-report",
    }
    phase = {
        "phase_id": "phase", "source_commit": "C", "main_base_sha": "B", "base_is_ancestor": True,
        "report_ref": "candidate-report", "report_verified": True, "acceptance_refs": ["AC"],
        "required_tasks": ["develop", "test"], "completed_tasks": ["develop", "test"],
        "required_pr_pairs": [pair()],
    }
    return manifest, {
        "phase": phase,
        "integration_ci": delivery.check_ci("C", ["tests"], [run("C")]),
        "review": {"status": "PASS", "head_sha": "C", "evidence_refs": ["review-ref"]},
        "artifact_bytes": {FILE: INSTALLER}, "required_platforms": ["macos-arm64"],
    }


def approve(candidate, decision="accepted"):
    return {
        "project_id": "project", "candidate_id": candidate["candidate_id"],
        "candidate_digest": candidate["candidate_digest"], "artifact_digests": {FILE: DIGEST},
        "spec_revision": "spec-snapshot", "decision": decision, "authority_ref": "human-review",
        "actor": "operator", "original_text": "Approved.",
    }


def promotion_input(candidate):
    return {
        "current_main_sha": "B", "source_is_descendant": True, "prospective_tree": "tree-C",
        "protection_verified": True, "approval": approve(candidate),
        "promotion_ci": delivery.check_ci(
            "C", ["tests"], [run("M-test")], tested_sha="M-test",
            sha_relationship={"target_sha": "C", "tested_sha": "M-test", "base_sha": "B",
                              "kind": "merge_group", "evidence_ref": "trusted-merge-group"},
        ),
    }


class GateTests(unittest.TestCase):
    def rejects(self, code, function, *args, **kwargs):
        with self.assertRaises(delivery.DeliveryError) as rejected:
            function(*args, **kwargs)
        self.assertEqual(rejected.exception.code, code)

    def test_ci_identity_and_current_check_run(self):
        policy = [{"name": "tests", "app_id": 42}]
        for checks in (
            [],
            [run("old")],
            [run("C", app_id=7)],
            [run("C"), run("C", number=2, conclusion="cancelled")],
            [run("C"), run("C", number=2, status="in_progress", conclusion=None)],
        ):
            with self.subTest(checks=checks):
                self.rejects("CI_CHECKS_NOT_PASSED", delivery.check_ci, "C", policy, checks)
        proves = delivery.check_ci("C", policy, [run("C", app_id=7, conclusion="failure"), run("C")])
        self.assertEqual(proves["status"], "PASS")
        self.rejects("CI_SHA_RELATIONSHIP_UNVERIFIED", delivery.check_ci, "C", policy, [run("M")],
                     tested_sha="M")

    def test_review_requires_current_complete_and_trusted_evidence(self):
        kwargs = {"actor": "codex[bot]", "policy_revision": "review-1"}
        invalid = [None, {**evidence(), "head_sha": "old"}, {**evidence(), "completed": False},
                   {**evidence(), "parsed": False}, {**evidence(), "actor": "unknown"},
                   {**evidence(), "request_id": None}, {**evidence(), "findings": None}]
        for item in invalid:
            with self.subTest(item=item):
                self.rejects("REVIEW_UNCONFIRMED", delivery.check_review, "C", item, **kwargs)
        for priority in (0, 1, 2, 3):
            finding = {"priority": priority, "finding_ref": "inline-finding", "violates_ac": True}
            self.rejects("REVIEW_BLOCKED", delivery.check_review, "C",
                         {**evidence(), "findings": [finding]}, **kwargs)
        passing = delivery.check_review("C", evidence(), **kwargs)
        self.assertEqual(passing["review_id"], 6)
        followup = delivery.check_review("C", {**evidence(), "findings": [
            {"priority": 2, "finding_ref": "follow-up"},
        ]}, **kwargs)
        self.assertEqual(followup["followups"], ["follow-up"])

    def test_combination_gate_binds_pr_heads_and_base(self):
        prs = pair()
        evidence = {"test_pr": 5, "test_head_sha": "T", "develop_pr": 6, "develop_head_sha": "D",
                    "base_sha": "B", "status": "PASS", "tested_sha": "Temp", "evidence_ref": "run"}
        self.assertEqual(delivery.check_verification_set(prs["test"], prs["develop"], "B", evidence)["status"],
                         "PASS")
        for field in ("test_head_sha", "develop_head_sha", "base_sha", "status"):
            self.rejects("VERIFICATION_SET_UNCONFIRMED", delivery.check_verification_set,
                         prs["test"], prs["develop"], "B", {**evidence, field: "changed"})

    def test_frozen_candidate_requires_both_independent_integrated_prs(self):
        manifest, kwargs = candidate_inputs()
        for change in ({"number": 6}, {"head_sha": "D"}, {"integrated": False},
                       {"included_in_source": False}):
            with self.subTest(change=change):
                options = deepcopy(kwargs)
                options["phase"]["required_pr_pairs"][0]["test"].update(change)
                self.rejects("CANDIDATE_PRS_INCOMPLETE", delivery.freeze_candidate, manifest, **options)
        candidate = delivery.freeze_candidate(manifest, **kwargs)
        self.assertEqual(candidate["source_commit"], "C")
        self.assertEqual(candidate["main_base_sha"], "B")
        self.assertEqual(candidate["artifacts"][0]["sha256"], DIGEST)
        manifest["source_tree"] = "edited after freeze"
        self.assertEqual(candidate["source_tree"], "tree-C")
        invalid = deepcopy(candidate)
        invalid["source_tree"] = "edited internally"
        self.rejects("CANDIDATE_CONTENT_CHANGED", delivery.candidate_approval, invalid, approve(candidate))

    def test_approval_hold_main_movement_and_changed_assets_block_release(self):
        manifest, kwargs = candidate_inputs()
        candidate = delivery.freeze_candidate(manifest, **kwargs)
        approval = approve(candidate)
        for invalid in ({**approval, "candidate_id": "rc-2"},
                        {**approval, "artifact_digests": {FILE: "new"}},
                        {**approval, "spec_revision": "old"}):
            self.rejects("CANDIDATE_APPROVAL_MISMATCH", delivery.candidate_approval, candidate, invalid)
        hold = approve(candidate, decision="accepted_hold")
        self.assertTrue(delivery.candidate_approval(candidate, hold)["hold"])
        self.assertFalse(delivery.candidate_approval(candidate, approval, separate_release_approval=True)
                         ["release_authorized"])
        inputs = promotion_input(candidate)
        self.rejects("PROMOTION_NOT_AUTHORIZED", delivery.check_promotion, candidate,
                     **{**inputs, "approval": hold})
        self.rejects("PROMOTION_MAIN_MOVED", delivery.check_promotion, candidate,
                     **{**inputs, "current_main_sha": "new-B-same-tree"})
        preflight = delivery.check_promotion(candidate, **inputs)
        self.rejects("PROMOTION_RESULT_MISMATCH", delivery.verify_promotion, candidate, main_commit="M",
                     main_tree="tree-C", source_reachable=False, preflight=preflight)
        promotion = delivery.verify_promotion(candidate, main_commit="M", main_tree="tree-C",
                                              source_reachable=True, preflight=preflight)
        release = {"approval": approval, "promotion": promotion, "tag_commit": "C", "assets": {FILE: INSTALLER}}
        self.rejects("RELEASE_SOURCE_UNCONFIRMED", delivery.check_release, candidate,
                     **{**release, "tag_commit": "M"})
        self.rejects("ARTIFACT_BYTES_MISMATCH", delivery.check_release, candidate,
                     **{**release, "assets": {FILE: INSTALLER + b"re-signed"}})
        self.assertEqual(delivery.check_release(candidate, **release)["assets"], ASSETS)


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.head = "C"
        self.runs = []
        self.comments = []
        self.pulls = []
        self.releases = []
        self.assets = []
        self.tags = {}
        self.drop_after_draft_write = False
        self.drop_after_publish = False
        self.archive = b""

    @staticmethod
    def response(data, status=200):
        return status, {}, json.dumps(data).encode()

    def __call__(self, method, url, headers, body):
        address = urlsplit(url)
        path = address.path.removeprefix("/repos/owner/repo")
        self.calls.append((method, path))
        payload = json.loads(body) if body and headers.get("Content-Type") == "application/json" else body
        if path == "" and method == "GET":
            return self.response({"id": 101})
        if path == "/pulls/1" and method == "GET":
            return self.response({"head": {"sha": self.head}, "base": {"sha": "B"}, "state": "open",
                                  "url": url, "merge_commit_sha": "TC"})
        if path == "/pulls":
            if method == "GET":
                return self.response(self.pulls)
            pr = {"id": 25, "number": 1, "state": "open", "performed_via_github_app": {"id": 3}, **payload}
            self.pulls.append(pr)
            return self.response(pr, 201)
        if path.endswith("/check-runs"):
            return self.response({"check_runs": self.runs})
        if path == "/issues/1/comments":
            if method == "GET":
                return self.response(self.comments)
            comment = {"id": 2, "performed_via_github_app": {"id": 3}, **payload}
            self.comments.append(comment)
            return self.response(comment, 201)
        if path.startswith("/git/ref/tags/"):
            key = path.rsplit("/", 1)[-1]
            if key not in self.tags:
                return self.response({"message": "Not Found"}, 404)
            return self.response({"object": {"type": "commit", "sha": self.tags[key]}})
        if path == "/git/refs" and method == "POST":
            self.tags[payload["ref"].removeprefix("refs/tags/")] = payload["sha"]
            return self.response({}, 201)
        if path == "/releases":
            if method == "GET":
                return self.response(self.releases)
            release = {"id": 11, **payload}
            self.releases.append(release)
            if self.drop_after_draft_write:
                raise TimeoutError("local client timed out after create")
            return self.response(release, 201)
        if path == "/releases/11":
            if method == "GET":
                return self.response(self.releases[0])
            release = self.releases[0]
            release.update(payload)
            if self.drop_after_publish:
                raise TimeoutError("local client timed out after publish")
            return self.response(release)
        if path == "/releases/11/assets":
            if method == "GET":
                return self.response(self.assets)
            asset = {"id": 12, "name": FILE, "state": "uploaded", "size": len(payload),
                     "digest": f"sha256:{sha256(payload).hexdigest()}"}
            self.assets.append(asset)
            return self.response(asset, 201)
        if path == "/releases/assets/12":
            assert headers.get("Accept") == "application/octet-stream"
            return 302, {"Location": "https://release-assets.githubusercontent.com/original"}, b""
        if address.hostname == "release-assets.githubusercontent.com":
            assert "Authorization" not in headers
            return 200, {}, INSTALLER
        if path == "/actions/artifacts/7":
            return self.response({"expired": False, "workflow_run": {"id": 1, "head_sha": "C"},
                                  "digest": f"sha256:{sha256(self.archive).hexdigest()}"})
        if path == "/actions/artifacts/7/zip":
            if headers.get("Accept") != "application/vnd.github+json":
                return self.response({"message": "Unsupported Accept header"}, 415)
            return 302, {"Location": "https://actions.githubusercontent.com/archive"}, b""
        if address.hostname == "actions.githubusercontent.com":
            assert "Authorization" not in headers
            return 200, {}, self.archive
        raise AssertionError(f"Unexpected test call: {method} {url}")


class GitHubTests(unittest.TestCase):
    def setUp(self):
        self.remote = FakeGitHub()
        self.adapter = GitHubAdapter(
            "owner", "repo", identities={
                "develop": {"app_id": 3, "installation_id": 13, "token_ref": "develop"},
                "integrate": {"app_id": 4, "installation_id": 14, "token_ref": "integrate"},
            }, token_provider=lambda ref: f"fake-{ref}", transport=self.remote,
        )

    def test_prepare_four_private_app_manifests(self):
        names = {role: "CoCo-" + role for role in ("leader", "develop", "test", "integrate")}
        manifests = app_manifests(names=names, homepage="https://example.com", redirect_url="https://example.com/callback")
        self.assertEqual(set(manifests), set(names))
        for role, setup in manifests.items():
            self.assertEqual(setup["manifest"]["name"], names[role])
            self.assertFalse(setup["manifest"]["public"])
            self.assertNotIn("administration", setup["manifest"]["default_permissions"])
            self.assertEqual(setup["manifest"]["default_permissions"]["checks"], "write" if role == "integrate" else "read")

    def test_adapter_requests_review_once_after_current_ci(self):
        request = dict(head_sha="C", policy_revision="review-1", attempt=1, required_checks=["tests"])
        self.remote.runs = [{**run("old"), "app": {"id": 42}}]
        with self.assertRaises(delivery.DeliveryError) as blocked:
            self.adapter.ensure_review_request("develop", 1, **request)
        self.assertEqual(blocked.exception.code, "CI_CHECKS_NOT_PASSED")
        self.assertNotIn(("POST", "/issues/1/comments"), self.remote.calls)
        self.remote.runs = [{**run("C"), "app": {"id": 42}}]
        first = self.adapter.ensure_review_request("develop", 1, **request)
        next_result = self.adapter.ensure_review_request("develop", 1, **request, reconcile_only=True)
        self.assertEqual(first, next_result)
        self.assertEqual(self.remote.calls.count(("POST", "/issues/1/comments")), 1)

    def test_review_request_only_reconciles_the_requesting_role_app(self):
        request = dict(head_sha="C", policy_revision="review-1", attempt=1, required_checks=["tests"])
        marker = delivery.operation_marker("review", repository_id=101, pr_number=1, head_sha="C",
                                           policy_revision="review-1", attempt=1)
        self.remote.comments.append({"id": 1001, "performed_via_github_app": {"id": 4},
                                     "body": f"@codex review\n\n<!-- {marker} -->"})
        self.assertIsNone(self.adapter.ensure_review_request("develop", 1, **request, reconcile_only=True))
        self.assertNotIn(("POST", "/issues/1/comments"), self.remote.calls)
        self.remote.runs = [{**run("C"), "app": {"id": 42}}]
        own = self.adapter.ensure_review_request("develop", 1, **request)
        self.assertNotEqual(own["remote_id"], 1001)
        self.assertEqual(self.adapter.ensure_review_request("develop", 1, **request, reconcile_only=True), own)
        self.assertEqual(self.remote.calls.count(("POST", "/issues/1/comments")), 1)

    def test_adapter_deduplicates_pr_and_keeps_instance_evidence(self):
        create = dict(task_id="task", agent_instance_id="agent", attempt=1, head="feature",
                      base="phase", title="Change", body="Description", draft=True)
        first = self.adapter.create_pull_request("develop", **create)
        replay = self.adapter.create_pull_request("develop", **create, reconcile_only=True)
        self.assertEqual(first, replay)
        self.assertEqual(self.remote.calls.count(("POST", "/pulls")), 1)
        self.assertIn("task task, agent agent, attempt 1", self.remote.pulls[0]["body"])

    def test_package_digest_verification_does_not_inherit_another_build(self):
        archive = BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr(FILE, INSTALLER)
        self.remote.archive = archive.getvalue()
        self.assertEqual(self.adapter.artifact_files("develop", 7, source_commit="C", workflow_run_id=1),
                         {FILE: INSTALLER})
        with self.assertRaises(delivery.DeliveryError):
            self.adapter.artifact_files("develop", 7, source_commit="other", workflow_run_id=1)

    def test_remote_success_with_unknown_response_is_reconciled_without_rewrite(self):
        role, tag = "integrate", "v1"
        draft = dict(candidate_digest="candidate-digest", name="1.0.0", notes="Release", expected_assets=ASSETS)
        self.assertEqual(self.adapter.ensure_tag(role, tag, "C")["source_commit"], "C")
        self.remote.drop_after_draft_write = True
        with self.assertRaises(delivery.DeliveryError) as unknown:
            self.adapter.ensure_draft_release(role, tag, "C", **draft)
        self.assertEqual(unknown.exception.code, "GITHUB_WRITE_UNKNOWN")
        recovered = self.adapter.ensure_draft_release(role, tag, "C", **draft, reconcile_only=True)
        self.assertEqual(recovered["remote_id"], 11)
        self.assertEqual(self.remote.calls.count(("POST", "/releases")), 1)
        self.adapter.ensure_asset(role, 11, FILE, INSTALLER, expected=ASSETS[FILE])
        gate = {
            "status": "PASS", "authorization_ref": "approval", "candidate_digest": "candidate-digest",
            "tag_commit": "C", "main_commit": "M", "assets": ASSETS,
        }
        self.remote.drop_after_publish = True
        with self.assertRaises(delivery.DeliveryError) as unknown:
            self.adapter.publish_release(role, tag, release_gate=gate)
        self.assertEqual(unknown.exception.code, "GITHUB_WRITE_UNKNOWN")
        published = self.adapter.publish_release(role, tag, release_gate=gate, reconcile_only=True)
        self.assertFalse(published["draft"])
        self.assertEqual(self.remote.calls.count(("PATCH", "/releases/11")), 1)
        self.assertEqual(self.adapter.verify_downloaded_assets(role, 11, ASSETS), ASSETS)


if __name__ == "__main__":
    unittest.main()
