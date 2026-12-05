import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from controller import recovery
from controller.context import rules_snapshot_binding
from controller.errors import DeliveryError
from controller.storage import Store, canonical


KEY = bytes(range(32))
SOURCE = "primary"
TARGET = "takeover"


def seeded_project(store, name=SOURCE):
    baseline = store.object_put(name, canonical({"summary": "independent requirements"}))
    store.put(name, "project", name, {
        "project_id": name, "state": "EXECUTING", "control_status": "RUNNING",
        "name": name, "repository_id": "repo", "baseline_ref": baseline, "epoch": 27,
        "workspace": "/Users/old-machine/sensitive", "target_branch": "main",
        "policy": {"authToken": "secret-key-for-old-machine", "extra": "relative-settings"},
    }, None)
    return baseline


def checkpoint(store, checkpoint_id, *, baseline, **fields):
    value = {
        "checkpoint_id": checkpoint_id, "type": "integration", "verified": True, "project_id": SOURCE,
        "baselines": {"requirements": baseline}, "object_refs": [], "task_frontier": [],
        **fields,
    }
    store.put(SOURCE, "checkpoint", checkpoint_id, value, None)


def with_rules(store, scope, task):
    task = {"role": "test", "task_revision": 1, "brief_digest": "fixture-brief", "effective_specs_digest": "fixture-spec",
            "spec_workflow_profile": {"revision": "fixture-profile"}, **task}
    rules = {"schema_version": 1, **rules_snapshot_binding(task), "instruction_source_commit": None,
             "role_rules": [{"source": "common.md", "content": "/opt/project-kit/guide.md\n"},
                            {"source": f"roles/{task['role']}.md", "content": "Review the task requirements."}],
             "applicable_instructions": []}
    return {**task, "rules_snapshot_ref": store.object_put(scope, canonical(rules))}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.old = Store(root / "old")
        self.new = Store(root / "new")
        self.addCleanup(self.old.close)
        self.addCleanup(self.new.close)
        self.file = root / "handoff.coco"
        self.baseline = seeded_project(self.old)

    def reject(self, code, action, *args, **kwargs):
        with self.assertRaises(DeliveryError) as denied:
            action(*args, **kwargs)
        self.assertEqual(denied.exception.code, code)

    def unpack(self):
        bundle = self.file.read_bytes()
        start = len(recovery._MAGIC)
        return json.loads(AESGCM(KEY).decrypt(bundle[start:start + 12], bundle[start + 12:], bundle[:start]))

    def test_encrypted_package_is_project_scoped_and_import_is_read_only(self):
        seeded_project(self.old, "another-project")
        portable = self.old.object_put(SOURCE, b"portable patch bytes")
        log = self.old.object_put(SOURCE, b"RAW CONVERSATION FOR AUDIT ONLY")
        secret = self.old.object_put(SOURCE, b"-----BEGIN PRIVATE KEY-----\na private test fixture")
        checkpoint(self.old, "good", baseline=self.baseline, object_refs=[{"kind": "patch", "digest": portable}])
        checkpoint(self.old, "needs-private", baseline=self.baseline,
                   object_refs=[log, {"kind": "document", "digest": secret}])
        self.old.put("authority", "credential", "offline-token", {"value": "secret"}, None)
        self.old.put(SOURCE, "session", "latest-session", {"raw_log": "raw-session-log"}, None)
        self.old.put(SOURCE, "attempt", "living", {
            "attempt_id": "living", "task_id": "task", "state": "RUNNING", "pid": 481,
            "lease": {"expires_at": "later"}, "cwd": "/Users/old-machine/work",
        }, None)
        self.old.put(SOURCE, "remote_fact", "published", {
            "kind": "release", "id": "published", "ref": "release-10", "verified": True,
            "url": "https://github.com/owner/repo/releases/1?access_token=private", "project_id": SOURCE,
        }, None)
        self.old.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)",
                            ("publish", SOURCE, "release", "UNKNOWN",
                             canonical({"remote_id": "release-10", "token": "never include"})))
        result = recovery.export_project(self.old, SOURCE, self.file, key=KEY)
        self.assertFalse(b"independent requirements" in self.file.read_bytes())
        self.assertFalse(KEY in self.file.read_bytes())
        cleartext = canonical(self.unpack())
        for forbidden in ("another-project", "secret-key-for-old-machine", "raw-session-log",
                          "old-machine", "access_token", "offline-token",
                          "RAW CONVERSATION", "PRIVATE KEY", "never include"):
            self.assertNotIn(forbidden, cleartext)
        self.assertEqual(result["object_count"], 2)
        self.assertIn("NONPORTABLE_OBJECT", [entry["reason"] for entry in result["missing_inputs"]])
        self.assertIn("OBJECT_PROVENANCE_REQUIRED", [entry["reason"] for entry in result["missing_inputs"]])
        imported = recovery.import_project(self.new, self.file, TARGET, key=KEY)
        self.assertEqual(imported["bundle_digest"], result["bundle_digest"])
        self.assertEqual(imported["quarantined_attempts"], ["living"])
        self.assertEqual(imported["authority_status"], "RECOVERY_READ_ONLY")
        self.assertEqual(self.new.get(TARGET, "project", TARGET)["state"], "EXECUTING")
        self.assertEqual(self.new.get(TARGET, "project", TARGET)["control_status"], "RECOVERY_READ_ONLY")
        self.assertIsNone(self.new.get(TARGET, "project", TARGET)["workspace"])
        self.assertEqual(self.new.object_get(TARGET, portable), b"portable patch bytes")
        self.assertEqual(self.new.find(TARGET, "attempt"), [])
        self.assertEqual(self.new.find(TARGET, "session"), [])
        self.assertEqual(self.new.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)
        plan = recovery.plan_recovery(self.new, TARGET)
        self.assertEqual(plan["selected_checkpoint"], "good")
        self.assertEqual(plan["authority_status"], "RECOVERY_READ_ONLY")
        self.assertEqual(plan["remote_facts"][0]["ref"], "release-10")
        self.assertEqual(plan["remote_operations_to_reconcile"][0]["status"], "UNKNOWN")
        self.assertEqual(plan["quarantined_attempts"], ["living"])

    def test_wrong_key_tampering_and_existing_destination_are_safe(self):
        recovery.export_project(self.old, SOURCE, self.file, key=KEY)
        original = self.file.read_bytes()
        self.reject("RECOVERY_DESTINATION_EXISTS", recovery.export_project, self.old, SOURCE, self.file, key=KEY)
        self.assertEqual(self.file.read_bytes(), original)
        self.reject("RECOVERY_AUTHENTICATION_FAILED", recovery.import_project, self.new, self.file, TARGET,
                    key=b"z" * 32)
        self.file.write_bytes(original[:-1] + bytes([original[-1] ^ 4]))
        self.reject("RECOVERY_AUTHENTICATION_FAILED", recovery.import_project, self.new, self.file, TARGET, key=KEY)
        self.assertEqual(self.new.db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 0)
        self.file.write_bytes(original)
        recovery.import_project(self.new, self.file, TARGET, key=KEY)
        self.reject("RECOVERY_NAMESPACE_EXISTS", recovery.import_project, self.new, self.file, TARGET, key=KEY)
        self.assertEqual(self.new.get(TARGET, "project", TARGET)["state"], "EXECUTING")

    def test_corruption_inside_valid_envelope_is_rejected_before_import(self):
        recovery.export_project(self.old, SOURCE, self.file, key=KEY)
        payload = self.unpack()
        payload["objects"][self.baseline]["data"] = "bm90IHRoZSBvcmlnaW5hbCBvYmplY3Q="
        payload["snapshot_digest"] = recovery.digest({key: val for key, val in payload.items()
                                                     if key != "snapshot_digest"})
        nonce = b"0" * 12
        self.file.write_bytes(recovery._MAGIC + nonce +
                              AESGCM(KEY).encrypt(nonce, canonical(payload).encode(), recovery._MAGIC))
        self.reject("RECOVERY_BUNDLE_CORRUPT", recovery.import_project, self.new, self.file, TARGET, key=KEY)
        self.assertEqual(self.new.db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 0)

    def test_newer_incomplete_checkpoint_falls_back_and_keeps_independent_work(self):
        review = self.old.object_put(SOURCE, b"verified check result")
        output = self.old.object_put(SOURCE, b"verified work product")
        task = lambda key, deps, evidence=review: with_rules(self.old, SOURCE, {
            "task_id": key, "dependencies": deps, "state": "DONE", "task_revision": 1,
            "completion_review_ref": evidence, "required_object_refs": [output], "baseline_ref": self.baseline,
        })
        lost = "0" * 64
        frontier = [task("design", []), task("independent", []), task("unfinished", [], evidence=lost),
                    task("dependent", ["unfinished"])]
        for item in frontier:
            self.old.put(SOURCE, "task", item["task_id"], item, None)
        checkpoint(self.old, "verified", baseline=self.baseline, task_frontier=frontier)
        checkpoint(self.old, "newer-missing", baseline=self.baseline, object_refs=[lost],
                   task_frontier=frontier, checkpoint_dependencies=["verified"])
        checkpoint(self.old, "newer-cycle", baseline=self.baseline, checkpoint_dependencies=["newer-cycle"])
        plan = recovery.plan_recovery(self.old, SOURCE)
        self.assertEqual(plan["selected_checkpoint"], "verified")
        self.assertEqual(plan["keep_tasks"], ["design", "independent"])
        self.assertEqual(plan["rebuild_reasons"],
                         {"dependent": "TASK_DEPENDENCY_UNAVAILABLE", "unfinished": "TASK_EVIDENCE_MISSING"})
        self.assertEqual({"newer-missing", "newer-cycle"}, {i["checkpoint_id"] for i in plan["missing_inputs"]})
        self.assertEqual(plan["authority_status"], "RECOVERY_READ_ONLY")

    def test_repeated_handoff_preserves_original_and_intermediate_project_evidence(self):
        checkpoint(self.old, "origin", baseline=self.baseline)
        self.old.put(SOURCE, "remote_fact", "release-old", {
            "kind": "release", "ref": "already-published", "project_id": SOURCE, "verified": True,
        }, None)
        recovery.export_project(self.old, SOURCE, self.file, key=KEY)
        recovery.import_project(self.new, self.file, TARGET, key=KEY)
        self.new.put(TARGET, "remote_fact", "integration-new", {
            "kind": "commit", "ref": "reconciled-commit", "project_id": TARGET, "verified": True,
        }, None)
        second = Path(self.temp.name) / "second.coco"
        recovery.export_project(self.new, TARGET, second, key=KEY)
        third = Store(Path(self.temp.name) / "third")
        self.addCleanup(third.close)
        recovery.import_project(third, second, "second-takeover", key=KEY)
        plan = recovery.plan_recovery(third, "second-takeover")
        self.assertEqual(plan["selected_checkpoint"], "origin")
        self.assertEqual(plan["authority_status"], "RECOVERY_READ_ONLY")
        self.assertEqual(
            {fact["ref"]: fact["project_id"] for fact in plan["remote_facts"]},
            {"already-published": SOURCE, "reconciled-commit": TARGET},
        )
        self.assertEqual(third.get("second-takeover", "project", "second-takeover")["state"], "EXECUTING")

    def test_review_alone_cannot_keep_work_with_missing_output_dependencies(self):
        review = self.old.object_put(SOURCE, b"accepted review")
        output = self.old.object_put(SOURCE, b"reviewed actual output")
        missing = "a" * 64
        ready_manifest = self.old.object_put(SOURCE, canonical({
            "outputs": [{"kind": "object", "ref": output}], "self_checks": ["fixture satisfied"],
        }))
        incomplete_manifest = self.old.object_put(SOURCE, canonical({
            "outputs": [{"kind": "object", "ref": missing}], "self_checks": ["fixture satisfied"],
        }))
        frontier = [
            with_rules(self.old, SOURCE, {"task_id": key, "state": "DONE", "completion_review_ref": review,
                                          "baseline_ref": self.baseline, **refs})
            for key, refs in (
                ("complete", {"verified_output_ref": ready_manifest}),
                ("missing-output", {"verified_output_ref": incomplete_manifest}),
                ("also-needs-local-output", {"verified_output_ref": ready_manifest,
                                             "required_object_refs": [missing]}),
                ("review-only", {}),
            )
        ]
        checkpoint(self.old, "closed", baseline=self.baseline, task_frontier=frontier)
        recovery.export_project(self.old, SOURCE, self.file, key=KEY)
        recovery.import_project(self.new, self.file, TARGET, key=KEY)
        self.assertEqual(self.new.object_get(TARGET, output), b"reviewed actual output")
        rules = self.new.object_get(TARGET, frontier[0]["rules_snapshot_ref"])
        self.assertEqual(json.loads(rules)["role_rules"][0]["content"], "/opt/project-kit/guide.md\n")
        plan = recovery.plan_recovery(self.new, TARGET)
        self.assertEqual(plan["selected_checkpoint"], "closed")
        self.assertEqual(plan["keep_tasks"], ["complete"])
        self.assertEqual(plan["rebuild_reasons"], {
            "also-needs-local-output": "TASK_OUTPUTS_UNAVAILABLE",
            "missing-output": "TASK_OUTPUTS_UNAVAILABLE",
            "review-only": "TASK_OUTPUTS_UNAVAILABLE",
        })

    def test_unchanged_tasks_need_their_own_verified_baseline_bytes(self):
        old = self.old.object_put(SOURCE, b"earlier approved baseline")
        missing = "0" * 64
        review = self.old.object_put(SOURCE, b"completed review")
        output = self.old.object_put(SOURCE, b"verified artifact")
        frontier = []
        for key, baseline, deps in (
            ("kept-old", old, []), ("missing-old", missing, []),
            ("dependent", self.baseline, ["missing-old"]), ("kept-new", self.baseline, []),
        ):
            task = with_rules(self.old, SOURCE, {
                "task_id": key, "task_revision": 3, "brief_digest": key, "state": "DONE",
                "baseline_ref": baseline, "dependencies": deps, "completion_review_ref": review,
                "required_object_refs": [output],
            })
            self.old.put(SOURCE, "task", key, task, None)
            frontier.append(task)
        checkpoint(self.old, "frontier", baseline=self.baseline, task_frontier=frontier)
        result = recovery.plan_recovery(
            self.old, SOURCE, remote_facts=[{"kind": "commit", "ref": missing, "verified": True}],
        )
        self.assertEqual(result["selected_checkpoint"], "frontier")
        self.assertEqual(result["keep_tasks"], ["kept-new", "kept-old"])
        self.assertEqual(result["rebuild_reasons"], {
            "dependent": "TASK_DEPENDENCY_UNAVAILABLE", "missing-old": "TASK_BASELINE_UNAVAILABLE",
        })
        self.assertIn({
            "checkpoint_id": "frontier", "task_id": "missing-old", "ref": missing,
            "reason": "TASK_BASELINE_UNAVAILABLE",
        }, result["missing_inputs"])

    def test_legacy_checkpoint_portable_closure_preserves_baseline_but_not_workspace(self):
        project = self.old.get(SOURCE, "project", SOURCE)
        snapshot = canonical({"project": project, "object_refs": [self.baseline], "tasks": [],
                              "created_at": 1, "durability": "LOCAL_ONLY"})
        original_id = self.old.object_put(SOURCE, snapshot)
        self.old.put(SOURCE, "checkpoint", original_id,
                     {"checkpoint_id": original_id, "object_refs": [self.baseline]}, None)
        self.assertEqual(recovery.plan_recovery(self.old, SOURCE)["selected_checkpoint"], original_id)
        recovery.export_project(self.old, SOURCE, self.file, key=KEY)
        self.assertNotIn("old-machine", canonical(self.unpack()))
        recovery.import_project(self.new, self.file, TARGET, key=KEY)
        self.assertEqual(recovery.plan_recovery(self.new, TARGET)["selected_checkpoint"], original_id)
        self.reject("RECOVERY_INCOMPLETE", self.new.object_get, TARGET, original_id)

    def test_github_only_missing_private_input_stays_read_only(self):
        facts = [
            {"kind": "commit", "ref": "remote-base", "verified": True},
            {"kind": "release", "ref": "release-known", "verified": True},
            {"kind": "authority", "ref": "old-device", "verified": True, "old_authority_stopped": True},
        ]
        remote_checkpoints = [
            {"checkpoint_id": "remote-good", "type": "INTEGRATION", "verified": True,
             "project_id": TARGET, "baselines": {"requirements": "remote-base"}, "task_frontier": {}},
            {"checkpoint_id": "remote-private", "type": "candidate", "verified": True,
             "project_id": TARGET, "baselines": {"requirements": "remote-base"},
             "required_private_inputs": ["missing-oracle"], "task_frontier": {}},
        ]
        plan = recovery.plan_recovery(self.new, TARGET, remote_facts=facts, remote_checkpoints=remote_checkpoints)
        self.assertEqual(plan["selected_checkpoint"], "remote-good")
        self.assertEqual(plan["authority_status"], "RECOVERY_READ_ONLY")
        self.assertIn("missing-oracle", [entry.get("ref") for entry in plan["missing_inputs"]])
        self.assertEqual(plan["remote_facts"][1]["ref"], "release-known")
        self.assertEqual(self.new.db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 0)

    def test_export_outbox_uses_the_same_read_snapshot_as_records(self):
        writer = Store(self.old.root)
        self.addCleanup(writer.close)
        writer.put(SOURCE, "task", "snapshot-generation", {"task_id": "snapshot-generation", "generation": 0}, None)
        writer.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)",
                          ("snapshot-generation", SOURCE, "release", "UNKNOWN", canonical({"generation": 0})))
        read_rows = recovery._project_rows

        def concurrent_write(store, scope):
            rows = read_rows(store, scope)
            # Keep the export's read transaction open while another connection
            # advances both sides of the relation in several committed writes.
            for generation in range(1, 4):
                writer.db.execute("BEGIN IMMEDIATE")
                task = writer.get(SOURCE, "task", "snapshot-generation")
                writer.put(SOURCE, "task", "snapshot-generation",
                           {"task_id": "snapshot-generation", "generation": generation}, task["revision"])
                writer.db.execute("UPDATE outbox SET data=? WHERE id=?",
                                  (canonical({"generation": generation}), "snapshot-generation"))
                writer.db.execute("COMMIT")
            return rows

        with patch.object(recovery, "_project_rows", side_effect=concurrent_write):
            recovery.export_project(self.old, SOURCE, self.file, key=KEY)
        payload = self.unpack()
        task = next(row for row in payload["records"]
                    if row["kind"] == "task" and row["id"] == "snapshot-generation")
        operation = next(item for item in payload["operations"] if item["id"] == "snapshot-generation")
        self.assertEqual(task["data"]["generation"], 0)
        self.assertEqual(operation["data"]["generation"], 0)
        self.assertEqual(writer.get(SOURCE, "task", "snapshot-generation")["generation"], 3)
        latest_operation = writer.db.execute("SELECT data FROM outbox WHERE id=?", ("snapshot-generation",)).fetchone()
        self.assertEqual(json.loads(latest_operation["data"])["generation"], 3)


if __name__ == "__main__":
    unittest.main()
