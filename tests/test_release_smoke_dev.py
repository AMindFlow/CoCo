from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from controller import delivery
from controller.core import Caller
from controller.errors import DeliveryError
from controller.release_flow import ReleaseFlow
from controller.storage import Store, canonical


SOURCE = "a" * 40
PUBLISHED_AT = "2026-11-30T08:00:00Z"
WORKFLOW = ".github/workflows/release-smoke.yml"
INSTALLERS = {
    "app-arm64.dmg": ("macos-arm64", b"actual macOS installation bytes"),
    "app-x64.exe": ("windows-x64", b"actual Windows installation bytes"),
}
JOBS = {"macos-arm64": "Install macOS arm64", "windows-x64": "Install Windows x64"}


class PublishedGitHub:
    def __init__(self, store):
        self.store = store
        self.files = {name: content for name, (_, content) in INSTALLERS.items()}
        self.asset_ids = {name: 70 + index for index, name in enumerate(self.files)}
        self.jobs = [{"id": 60 + index, "run_id": 44, "head_sha": SOURCE, "name": name, "status": "completed",
                      "conclusion": "success"} for index, name in enumerate(JOBS.values())]
        self.run = {"id": 44, "run_attempt": 1, "workflow_id": 55, "path": WORKFLOW + "@refs/tags/v1",
                    "event": "release", "status": "completed", "conclusion": "success", "head_sha": SOURCE,
                    "repository": {"id": 42}, "head_repository": {"id": 42},
                    "run_started_at": "2026-11-30T08:01:00Z", "updated_at": "2026-11-30T08:04:00Z"}
        self.artifact = {"id": 88, "expired": False, "created_at": "2026-11-30T08:03:00Z",
                         "workflow_run": {"id": 44, "head_sha": SOURCE, "repository_id": 42, "head_repository_id": 42}}
        self.receipt = {"schema_version": 1, "release_id": 66, "tag": "v1", "source_commit": SOURCE,
                        "workflow_run_id": 44, "run_attempt": 1, "installations": {
                            name: {"platform": platform, "sha256": sha256(content).hexdigest(), "size_bytes": len(content),
                                   "asset_id": self.asset_ids[name], "job_id": self.jobs[index]["id"],
                                   "installed": True, "launched": True}
                            for index, (name, (platform, content)) in enumerate(INSTALLERS.items())}}

    def published_release(self, role, release_id):
        assert role == "integrate" and release_id == 66 and not self.store.db.in_transaction
        return {"id": 66, "tag_name": "v1", "draft": False, "published_at": PUBLISHED_AT}

    def tag_commit(self, role, tag):
        assert tag == "v1"
        return SOURCE

    def workflow_attempt(self, role, workflow_run_id, run_attempt):
        assert role == "integrate" and workflow_run_id == 44 and not self.store.db.in_transaction
        return deepcopy(self.run)

    def workflow_attempt_jobs(self, role, workflow_run_id, run_attempt):
        assert (workflow_run_id, run_attempt) == (44, self.run["run_attempt"])
        return deepcopy(self.jobs)

    def artifact_metadata(self, role, artifact_id):
        assert artifact_id == 88
        return deepcopy(self.artifact)

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        assert (artifact_id, source_commit, workflow_run_id) == (88, SOURCE, 44)
        return {"release-smoke.json": canonical(self.receipt).encode()}

    def published_installation_assets(self, role, release_id):
        assert role == "integrate" and release_id == 66 and not self.store.db.in_transaction
        return {name: {"sha256": sha256(content).hexdigest(), "size_bytes": len(content), "asset_id": self.asset_ids[name]}
                for name, content in self.files.items()}


class ReleaseSmokeTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(Path(temporary.name) / "store")
        self.addCleanup(self.store.close)
        self.caller = Caller("operator", "operator")
        self.remote = PublishedGitHub(self.store)
        self.flow = ReleaseFlow(self.store, self.remote)
        self.project = self.store.put("p", "project", "p", {"project_id": "p", "epoch": 1, "repository_id": "42",
            "control_status": "ACTIVE", "policy": {"github": {"release_smoke_workflow": {
                "id": 55, "path": WORKFLOW, "jobs": JOBS}}}}, None)
        files = []
        for name, (platform, data) in INSTALLERS.items():
            ref = self.store.object_put("p", data)
            files.append({"file_name": name, "object_ref": ref, "sha256": ref, "size_bytes": len(data), "platform": platform})
        candidate = {"candidate_id": "rc1", "project_id": "p", "source_commit": SOURCE, "baseline_refs": {"specs": "v1"},
                     "artifacts": files}
        fingerprint = delivery._digest(candidate)
        self.store.put("p", "candidate", "rc1", {**candidate, "candidate_digest": fingerprint}, None)
        self.run_command("candidate.accept", "accept", 1, expected_candidate_digest=fingerprint, hold=False,
                         artifact_digests={file["file_name"]: file["sha256"] for file in files}, spec_revision="v1",
                         raw_message="Approved these official installation bytes.")
        approval = self.store.get("p", "candidate_control", "rc1")["acceptance_ref"]
        assets = {item["file_name"]: {key: item[key] for key in ("sha256", "size_bytes")} for item in files}
        download = self.store.object_put("p", canonical({"asset_digests_and_sizes": assets, "remote_id": 66, "tag": "v1"}))
        self.store.put("p", "release", "rc1", {"candidate_id": "rc1", "candidate_digest": fingerprint,
            "authority_epoch": 1, "repository_id": "42", "approval_ref": approval, "tag": "v1", "remote_id": 66,
            "source_commit": SOURCE, "assets": assets, "download_evidence_ref": download,
            "stage": "DOWNLOAD_VERIFIED", "health": "PENDING"}, None)

    def run_command(self, command, request, revision, **payload):
        return self.flow.execute(command, {"scope_id": "p", "candidate_id": "rc1", "request_id": request,
                                           "expected_revision": revision, **payload}, self.caller)["result"]

    def observe(self, request="observe", attempt=1):
        revision = self.store.get("p", "release", "rc1")["revision"]
        return self.run_command("release.smoke.observe", request, revision, workflow_run_id=44, run_attempt=attempt, artifact_id=88)

    def advance(self, request="advance"):
        revision = self.store.get("p", "release", "rc1")["revision"]
        return self.run_command("release.advance", request, revision)

    def test_only_published_installation_bytes_in_the_trusted_run_pass(self):
        with self.assertRaises(DeliveryError) as invalid:
            self.run_command("release.smoke.observe", "unsupported", 1, workflow_run_id=44, run_attempt=1,
                             artifact_id=88, status="PASS")
        self.assertEqual(invalid.exception.code, "INPUT_INVALID")
        pre_observation = self.advance("early")
        self.assertEqual((pre_observation["stage"], pre_observation["health"]), ("DOWNLOAD_VERIFIED", "BLOCKED"))
        observed = self.observe()
        self.assertEqual(observed["observation"]["status"], "PASS")
        self.assertEqual(set(observed["observation"]["installations"]), set(INSTALLERS))
        self.assertEqual(observed["stage"], "DOWNLOAD_VERIFIED")
        verified = self.advance()
        self.assertEqual((verified["stage"], verified["health"]), ("SMOKE_VERIFIED", "PASS"))
        self.assertTrue(self.store.object_get("p", verified["smoke_evidence_ref"]))

    def test_other_workflow_predates_release_or_reports_wrong_attempt_and_hash(self):
        for where, key, wrong, code in (
            (self.remote.run, "workflow_id", 99, "RELEASE_SMOKE_PROVENANCE_UNVERIFIED"),
            (self.remote.run, "run_started_at", "2026-11-30T07:50:00Z", "RELEASE_SMOKE_PROVENANCE_UNVERIFIED"),
            (self.remote.receipt, "run_attempt", 2, "RELEASE_SMOKE_RECEIPT_INVALID"),
            (self.remote.receipt["installations"]["app-arm64.dmg"], "sha256", "f" * 64, "RELEASE_SMOKE_RECEIPT_INVALID"),
        ):
            with self.subTest(field=key):
                original, where[key] = where[key], wrong
                result = self.observe(key)
                self.assertEqual((result["observation"]["status"], result["observation"]["code"]), ("BLOCKED", code))
                where[key] = original
        self.assertNotIn("workflow_smoke_ref", self.store.get("p", "release", "rc1"))

    def test_failed_installation_preserves_published_release_and_health_failure(self):
        self.remote.jobs[0]["conclusion"] = "failure"
        self.remote.run["conclusion"] = "failure"
        self.remote.receipt["installations"]["app-arm64.dmg"]["launched"] = False
        evidence = self.observe()
        self.assertEqual((evidence["observation"]["status"], evidence["health"]), ("FAIL", "FAIL"))
        result = self.advance()
        self.assertEqual((result["stage"], result["health"], result["remote_id"], result["tag"]),
                         ("DOWNLOAD_VERIFIED", "FAIL", 66, "v1"))

    def test_missing_workflow_policy_records_a_specific_blocker(self):
        self.store.put("p", "project", "p", {**self.project, "policy": {}}, self.project["revision"])
        result = self.observe()
        self.assertEqual(result["observation"]["code"], "RELEASE_SMOKE_POLICY_REQUIRED")
        self.assertEqual(self.advance()["stage"], "DOWNLOAD_VERIFIED")

    def test_replaced_asset_after_successful_run_cannot_advance_even_at_same_bytes(self):
        self.assertEqual(self.observe()["observation"]["status"], "PASS")
        self.remote.asset_ids["app-arm64.dmg"] = 999
        verified = self.advance()
        self.assertEqual((verified["stage"], verified["health"]), ("DOWNLOAD_VERIFIED", "FAIL"))
        self.assertNotIn("smoke_evidence_ref", verified)

    def test_installation_success_cannot_validate_an_old_head_only_promotion(self):
        self.observe()
        verified = self.advance()
        self.store.put("p", "promotion", "rc1", {"state": "PROMOTED", "serial_pr_number": 12,
            "verified_promotion": {"main_commit": "b" * 40}}, None)
        with self.assertRaises(DeliveryError) as invalid:
            self.run_command("release.finalize", "final", verified["revision"], report_ref="a" * 64)
        self.assertEqual(invalid.exception.code, "RELEASE_SOURCE_UNCONFIRMED")
        self.assertEqual(self.store.get("p", "release", "rc1")["stage"], "SMOKE_VERIFIED")
