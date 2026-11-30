from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from controller.errors import DeliveryError
from controller.handoff import run_handoff
from controller.planned_handoff import apply_recovery, assert_authority, authority_identity, prepare_handoff
from controller.recovery import _MAGIC, export_project, import_project, plan_recovery
from controller.resources import ResourceManager
from controller.storage import Store, canonical, digest
from test_recovery_dev import with_rules


KEY = bytes(range(32))
SRC, DST = "source-project", "target-project"


@dataclass(frozen=True)
class Caller:
    identity: str = "local-operator"
    role: str = "operator"
    delegated: bool = False


def git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ).stdout.strip()


class PlannedHandoffTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source_workspace = self.root / "original"
        self.source_workspace.mkdir()
        git(self.source_workspace, "init", "--quiet")
        git(self.source_workspace, "config", "user.email", "test@example.com")
        git(self.source_workspace, "config", "user.name", "Fixture")
        (self.source_workspace / "requirements.txt").write_text("Original fixture.")
        git(self.source_workspace, "add", "requirements.txt")
        git(self.source_workspace, "commit", "--quiet", "-m", "Pin source")
        self.target_workspace = self.root / "fresh"
        subprocess.run(["git", "clone", "--quiet", str(self.source_workspace), str(self.target_workspace)], check=True)

        self.source = Store(self.root / "source-home")
        self.target = Store(self.root / "target-home")
        self.addCleanup(lambda: self.source.close())
        self.addCleanup(lambda: self.target.close())
        self.operator = Caller()
        self.bundle = self.root / "handoff.coco"
        self.destination_identity = authority_identity(self.target)["authority_id"]
        self.source_identity = authority_identity(self.source)["authority_id"]
        self.baseline = self.source.object_put(SRC, b"approved baseline")
        spec = self.source.object_put(SRC, b"approved spec")
        self.source.put(SRC, "spec_snapshot", "spec", {"content_ref": spec, "baseline_ref": self.baseline}, None)
        self.source.put(SRC, "project", SRC, {
            "project_id": SRC, "state": "EXECUTING", "control_status": "PAUSED", "control_revision": 2,
            "epoch": 4, "workspace": str(self.source_workspace), "baseline_ref": self.baseline,
            "effective_specs_digest": "spec",
        }, None)
        self.source.put("other", "project", "other", {"state": "EXECUTING", "control_status": "RUNNING",
                                                    "epoch": 8}, None)
        review = self.source.object_put(SRC, b"review of real output")
        output = self.source.object_put(SRC, b"actual output")
        done = with_rules(self.source, SRC, {
            "task_id": "done", "state": "DONE", "role": "test", "dependencies": [], "task_revision": 1,
            "baseline_ref": self.baseline, "brief_digest": "done-brief", "completion_review_ref": review,
            "required_object_refs": [output],
        })
        todo = {
            "task_id": "todo", "state": "BLOCKED", "role": "develop", "dependencies": ["done"], "task_revision": 2,
            "baseline_ref": self.baseline, "brief_digest": "todo-brief", "current_attempt_id": "ancient",
            "workspace": str(self.source_workspace), "oracle_ref": "stale-oracle", "github_pr_number": 17,
            "effective_specs_digest": "spec",
        }
        for task in (done, todo):
            self.source.put(SRC, "task", task["task_id"], task, None)
        manifest = {
            "schema_version": 1, "checkpoint_id": "closed", "project_id": SRC, "verified": True,
            "type": "baseline", "baselines": {"baseline_ref": self.baseline}, "task_frontier": [done, todo],
            "object_refs": [{"kind": "spec", "digest": spec}],
        }
        self.source.put(SRC, "checkpoint", "closed", {"checkpoint_id": "closed", "manifest": manifest,
                                                     "portable_manifest_digest": digest(manifest)}, None)
        self.source.put(SRC, "remote_fact", "release", {"project_id": SRC, "kind": "release", "ref": "tag-v1",
                                                       "verified": True}, None)
        self.source.put(SRC, "feedback", "FB-1", {"project_id": SRC, "category": "defect"}, None)
        cfg = self.root / "orchestrator.json"
        cfg.write_text(json.dumps({"custom": {"maxConcurrent": 2, "pool": {
            role: [{"model": "fixture", "effort": "high", "harness": "fixture"}]
            for role in ("test", "develop")
        }}}))
        self.resources = ResourceManager(cfg)
        self.resources.observe_host(harness="fixture", source="local test host")

    def prepare(self, **kwargs):
        args = {
            "expected_revision": self.source.get(SRC, "project", SRC)["revision"], "request_id": "prepare",
            "caller": self.operator, "target_authority_id": self.destination_identity, "target_project_id": DST,
            **kwargs,
        }
        return prepare_handoff(self.source, SRC, **args)

    def pair(self):
        path = self.target.root / "recovery-sources.json"
        path.write_text(canonical({self.source_identity: str(self.source.root.resolve())}))
        path.chmod(0o600)
        return path

    def attach(self, target):
        project = target.get(DST, "project", DST)
        target.put(DST, "project", DST, {**project, "workspace": str(self.target_workspace)}, project["revision"])

    def prepared_import(self):
        receipt = self.prepare()
        export_project(self.source, SRC, self.bundle, key=KEY, prepare_id=receipt["prepare_id"])
        import_project(self.target, self.bundle, DST, key=KEY)
        self.attach(self.target)
        return receipt

    def apply(self, **kwargs):
        args = {
            "expected_revision": self.target.get(DST, "project", DST)["revision"], "request_id": "apply",
            "caller": self.operator, "checkpoint_id": "closed", "resource_manager": self.resources, **kwargs,
        }
        return apply_recovery(self.target, DST, **args)

    def blocked(self, code, operation, **kwargs):
        with self.assertRaises(DeliveryError) as fail:
            operation(**kwargs)
        self.assertEqual(fail.exception.code, code)

    def test_pause_and_drain_block_before_the_source_fence(self):
        current = self.source.get(SRC, "project", SRC)
        running = self.source.put(SRC, "project", SRC, {**current, "control_status": "RUNNING"}, current["revision"])
        self.blocked("STATE_CONFLICT", self.prepare)
        self.source.put(SRC, "project", SRC, {**running, "control_status": "PAUSED"}, running["revision"])
        active = self.source.put(SRC, "attempt", "unknown-worker", {
            "attempt_id": "unknown-worker", "state": "SUSPECT", "terminal_confirmed": False,
        }, None)
        self.blocked("HANDOFF_SOURCE_NOT_QUIESCENT", self.prepare)
        self.source.put(SRC, "attempt", "unknown-worker", {
            **active, "state": "CANCELLED", "terminal_confirmed": True,
        }, active["revision"])
        self.source.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", ("review", SRC, "review", "UNKNOWN", "{}"))
        self.blocked("HANDOFF_SOURCE_NOT_QUIESCENT", self.prepare)
        self.source.db.execute("UPDATE outbox SET status='CONFIRMED' WHERE id=?", ("review",))
        self.assertEqual(self.prepare()["authority_status"], "RELINQUISHED")
        self.assertEqual(self.source.get("other", "project", "other")["control_status"], "RUNNING")

    def test_prepare_blocks_running_and_unknown_jobs_only_in_the_source_scope(self):
        payload = {
            "scope_id": SRC, "request_id": "paired-job", "expected_revision": 1,
            "target_authority_id": self.destination_identity, "target_project_id": DST,
        }
        command = "handoff.prepare"
        self.source.put("other", "job", "other-job", {
            "job_id": "other-job", "command": "workspace.prepare", "status": "RUNNING",
        }, None)
        running = self.source.put(SRC, "job", "running-specs", {
            "job_id": "running-specs", "command": "specs.snapshot", "status": "RUNNING",
        }, None)
        self.blocked("HANDOFF_SOURCE_NOT_QUIESCENT", run_handoff, home=self.source.root,
                     command=command, payload=payload, caller=self.operator)
        self.source.put(SRC, "job", running["job_id"], {**running, "status": "SUCCEEDED"}, running["revision"])
        unknown = self.source.put(SRC, "job", "uncertain-workspace", {
            "job_id": "uncertain-workspace", "command": "workspace.prepare", "status": "UNKNOWN",
        }, None)
        self.blocked("HANDOFF_SOURCE_NOT_QUIESCENT", run_handoff, home=self.source.root,
                     command=command, payload=payload, caller=self.operator)
        self.source.put(SRC, "job", unknown["job_id"], {**unknown, "status": "SUCCEEDED"}, unknown["revision"])
        result = run_handoff(self.source.root, command, payload, caller=self.operator)
        self.assertEqual(result["authority_status"], "RELINQUISHED")
        self.assertEqual(self.source.get("other", "job", "other-job")["status"], "RUNNING")

    def test_target_requires_actual_source_and_rebuilds_only_unverified_work(self):
        receipt = self.prepared_import()
        fenced = self.source.get(SRC, "project", SRC)
        for permissive in (False, True):
            self.blocked("AUTHORITY_LOST", lambda: assert_authority(fenced, allow_recovery=permissive))
        self.assertEqual(fenced["epoch"], 5)
        self.assertEqual(self.prepare(expected_revision=1), receipt)
        self.blocked("AUTHORITY_SOURCE_UNVERIFIED", self.apply)
        self.assertEqual(self.target.get(DST, "project", DST)["control_status"], "RECOVERY_READ_ONLY")
        self.pair()
        revision = self.target.get(DST, "project", DST)["revision"]
        result = self.apply(expected_revision=revision)
        self.assertEqual(self.apply(expected_revision=revision), result)
        self.assertEqual(result["authority_status"], "ACTIVE")
        self.assertEqual(result["keep_tasks"], ["done"])
        self.assertEqual(result["rebuild_tasks"], ["todo"])
        self.assertEqual(result["credential_delivery"], "controller_only")
        self.assertEqual(self.target.get(DST, "project", DST)["epoch"], 6)
        self.assertEqual(self.target.get(DST, "task", "done")["state"], "DONE")
        task = self.target.get(DST, "task", "todo")
        self.assertEqual(task["state"], "READY")
        self.assertEqual(task["task_revision"], 3)
        self.assertFalse(set(task) & {"oracle_ref", "workspace", "current_attempt_id", "github_pr_number"})
        self.assertEqual(self.target.get(DST, "feedback", "FB-1")["category"], "defect")
        self.assertEqual(plan_recovery(self.target, DST)["remote_facts"][0]["ref"], "tag-v1")
        self.assertEqual(self.source.get(SRC, "handoff_prepare", receipt["prepare_id"])["state"], "CLAIMED")

    def test_source_claim_survives_target_crash_and_is_replayed_to_the_same_home(self):
        receipt = self.prepared_import()
        self.pair()
        with patch("controller.planned_handoff._restore_tasks", side_effect=RuntimeError("target crashed")):
            with self.assertRaisesRegex(RuntimeError, "target crashed"):
                self.apply()
        self.assertEqual(self.target.get(DST, "project", DST)["control_status"], "RECOVERY_READ_ONLY")
        claim = self.source.get(SRC, "handoff_prepare", receipt["prepare_id"])
        self.assertEqual(claim["state"], "CLAIMED")
        old_source, old_target = self.source.root, self.target.root
        self.source.close()
        self.target.close()
        self.source, self.target = Store(old_source), Store(old_target)
        self.assertEqual(self.apply()["authority_status"], "ACTIVE")
        self.assertEqual(claim, self.source.get(SRC, "handoff_prepare", receipt["prepare_id"]))
        stranger = Store(self.root / "other-target")
        self.addCleanup(stranger.close)
        authority_identity(stranger)
        import_project(stranger, self.bundle, DST, key=KEY)
        self.attach(stranger)
        self.blocked(
            "AUTHORITY_TARGET_CONFLICT", apply_recovery, store=stranger, project_id=DST,
            expected_revision=stranger.get(DST, "project", DST)["revision"], request_id="foreign",
            checkpoint_id="closed", caller=self.operator, trusted_source_store=self.source,
            resource_manager=self.resources,
        )

    def test_a_validly_reencrypted_package_cannot_change_source_bound_snapshot(self):
        receipt = self.prepare()
        export_project(self.source, SRC, self.bundle, key=KEY, prepare_id=receipt["prepare_id"])
        data = self.bundle.read_bytes()
        start = len(_MAGIC)
        manifest = json.loads(AESGCM(KEY).decrypt(data[start:start + 12], data[start + 12:], _MAGIC))
        manifest.pop("snapshot_digest")
        manifest["records"].append({
            "kind": "remote_fact", "id": "forged", "revision": 1,
            "data": {"project_id": SRC, "kind": "commit", "ref": "invented", "verified": True},
        })
        forged = {**manifest, "snapshot_digest": digest(manifest)}
        nonce = b"x" * 12
        self.bundle.write_bytes(_MAGIC + nonce + AESGCM(KEY).encrypt(nonce, canonical(forged).encode(), _MAGIC))
        import_project(self.target, self.bundle, DST, key=KEY)
        self.attach(self.target)
        self.pair()
        self.blocked("AUTHORITY_SOURCE_UNVERIFIED", self.apply)
        self.assertEqual(self.target.get(DST, "project", DST)["control_status"], "RECOVERY_READ_ONLY")

    def test_no_snapshot_or_boolean_can_replace_controlled_proof(self):
        export_project(self.source, SRC, self.bundle, key=KEY)
        import_project(self.target, self.bundle, DST, key=KEY)
        self.attach(self.target)
        self.pair()
        self.blocked("AUTHORITY_SOURCE_UNVERIFIED", self.apply)
        self.blocked(
            "INPUT_INVALID", run_handoff, home=self.target.root, command="recover.apply",
            payload={"scope_id": DST, "request_id": "boolean", "expected_revision": 2,
                     "checkpoint_id": "closed", "old_authority_stopped": True}, caller=self.operator,
            resource_manager=self.resources,
        )

    def test_workspace_and_target_resource_observation_are_required_before_claim(self):
        receipt = self.prepared_import()
        binding = self.pair()
        (self.target_workspace / "dirty").write_text("local unsaved work")
        self.blocked("WORKSPACE_CONFLICT", self.apply)
        self.assertEqual(self.source.get(SRC, "handoff_prepare", receipt["prepare_id"])["state"], "EXPORTED")
        (self.target_workspace / "dirty").unlink()
        empty_manager = ResourceManager(self.resources.source)
        self.blocked("RESOURCE_REOBSERVATION_REQUIRED", self.apply, resource_manager=empty_manager)
        binding.chmod(0o644)
        self.blocked("AUTHORITY_SOURCE_UNVERIFIED", self.apply)
        self.assertEqual(self.source.get(SRC, "handoff_prepare", receipt["prepare_id"])["state"], "EXPORTED")

    def test_git_output_receipt_and_patch_are_portable_without_promoting_unverified_work(self):
        patch_bytes = b"diff --git a/file b/file\nBinary patch\x00"
        patch_ref = self.source.object_put(SRC, patch_bytes)
        output_receipt = self.source.object_put(SRC, canonical({
            "schema_version": 1, "kind": "git_commit", "commit": "a" * 40,
            "objects": [{"kind": "patch", "ref": patch_ref}],
        }))
        manifest_ref = self.source.object_put(SRC, canonical({
            "outputs": [{"kind": "object", "ref": output_receipt, "source_kind": "git_commit",
                         "required_object_refs": [patch_ref]}],
        }))
        old = self.source.get(SRC, "task", "todo")
        self.source.put(SRC, "task", "todo", {**old, "state": "OUTPUT_READY",
                                             "output_manifest_ref": manifest_ref}, old["revision"])
        export_project(self.source, SRC, self.bundle, key=KEY)
        import_project(self.target, self.bundle, DST, key=KEY)
        for ref in (manifest_ref, output_receipt, patch_ref):
            self.assertEqual(self.target.object_get(DST, ref), self.source.object_get(SRC, ref))
        replanned = plan_recovery(self.target, DST)
        self.assertNotIn("todo", replanned["keep_tasks"])
        self.assertEqual(replanned["authority_status"], "RECOVERY_READ_ONLY")

    def test_verified_task_is_not_kept_when_its_typed_git_patch_is_missing(self):
        patch_ref = self.source.object_put(SRC, b"patch")
        receipt = self.source.object_put(SRC, canonical({
            "schema_version": 1, "kind": "git_commit", "objects": [{"kind": "patch", "ref": patch_ref}],
        }))
        manifest_ref = self.source.object_put(SRC, canonical({
            "outputs": [{"kind": "object", "ref": receipt, "source_kind": "git_commit"}],
        }))
        row = self.source.get(SRC, "checkpoint", "closed")
        row["manifest"]["task_frontier"][0]["verified_output_ref"] = manifest_ref
        row["portable_manifest_digest"] = digest(row["manifest"])
        self.source.put(SRC, "checkpoint", "closed", row, row["revision"])
        export_project(self.source, SRC, self.bundle, key=KEY)
        import_project(self.target, self.bundle, DST, key=KEY)
        self.assertEqual(self.target.object_get(DST, patch_ref), b"patch")
        self.assertEqual(plan_recovery(self.target, DST)["keep_tasks"], ["done"])
        read = self.target.object_get

        def missing(scope, ref):
            if ref == patch_ref:
                raise DeliveryError("RECOVERY_INCOMPLETE", "Missing local patch")
            return read(scope, ref)

        with patch.object(self.target, "object_get", side_effect=missing):
            self.assertEqual(plan_recovery(self.target, DST)["rebuild_reasons"]["done"], "TASK_OUTPUTS_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
