import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import permutations
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from threading import Event, local
import unittest
from unittest.mock import patch

from controller import resources


def entry(model, effort="high", harness="native", **extras):
    return {"model": model, "effort": effort, "harness": harness, **extras}


def fixture():
    return {
        "primary": {
            "maxConcurrent": 2,
            "pool": {
                "test": [entry("first"), entry("second", harness="[cmd]remote"),
                         entry("disabled", enabled=False), entry("first", note="duplicate")],
                "develop": [entry("first")],
            },
            "label": {"active": True},
        },
        "other": {"maxConcurrent": 0, "pool": {"test": [entry("first")]}},
    }


class ResourcesTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "orchestrator.json"
        self.backup = Path(self.temp.name) / "private"
        self.raw = fixture()
        self.write(self.raw)
        self.now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.manager = resources.ResourceManager(self.source, clock=lambda: self.now)
        self.snapshot = resources.read_resources(self.source)
        self.first, self.second, self.disabled, self.duplicate = self.snapshot["groups"]["primary"]["pool"]["test"]

    def write(self, value):
        self.source.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_envelope_and_pointer_do_not_define_option_identity(self):
        baseline = self.source.read_bytes()
        self.assertEqual(self.first, self.duplicate)
        self.assertNotEqual(self.first, self.snapshot["groups"]["primary"]["pool"]["develop"][0])
        self.assertNotEqual(self.first, self.snapshot["groups"]["other"]["pool"]["test"][0])
        self.assertEqual(self.source.read_bytes(), baseline)
        self.assertEqual(len(self.snapshot["options"][self.first]["sources"]), 2)

        v1 = {"schemaVersion": 1, "groups": self.raw, "uninterpreted": "kept"}
        self.write(v1)
        snapshot = resources.read_resources(self.source)
        self.assertEqual(snapshot["groups"], self.snapshot["groups"])
        self.assertEqual(snapshot["semantic_digest"], self.snapshot["semantic_digest"])
        self.assertNotEqual(snapshot["configuration_revision"], self.snapshot["configuration_revision"])
        self.assertEqual(snapshot["options"][self.first]["source_pointer"], "/groups/primary/pool/test/0")
        self.assertEqual(snapshot["raw"], v1)
        self.assertEqual(
            {diagnostic["pointer"] for diagnostic in snapshot["diagnostics"]},
            {"/groups/primary/label", "/groups/primary/pool/test/3/note", "/uninterpreted"},
        )

        self.source.write_text(json.dumps(v1, sort_keys=True), encoding="utf-8")
        reformatted = resources.read_resources(self.source)
        self.assertEqual(reformatted["configuration_revision"], snapshot["configuration_revision"])
        self.assertNotEqual(reformatted["source_file_digest"], snapshot["source_file_digest"])

    def test_resource_order_changes_without_reassigning_ids(self):
        for models in permutations(["one", "two", "three"]):
            self.write({"primary": {"maxConcurrent": 1, "pool": {"test": [entry(m) for m in models]}}})
            snapshot = resources.read_resources(self.source)
            ids = snapshot["groups"]["primary"]["pool"]["test"]
            actual = {snapshot["options"][i]["entry"]["model"]: i for i in ids}
            if models == ("one", "two", "three"):
                expected = actual
                first_semantic = snapshot["semantic_digest"]
            else:
                self.assertEqual(actual, expected)
                self.assertNotEqual(snapshot["semantic_digest"], first_semantic)
            self.assertEqual(ids, [expected[m] for m in models])

    def test_invalid_and_future_versions_keep_last_known_good(self):
        self.manager.observe_host(source="host", harness="native")
        self.assertTrue(self.manager.reload()["loaded"])
        first_loaded = self.manager.reload()["last_successful_load_at"]
        self.now += timedelta(minutes=1)
        for content, code in [
            ('{"primary":', "RESOURCE_JSON_INVALID"),
            ('{"schemaVersion":2,"primary":{}}', "RESOURCE_SCHEMA_UNSUPPORTED"),
            ('{"schemaVersion":true,"groups":{}}', "RESOURCE_CONFIG_INVALID"),
            ('{"metadata":{"description":"not a resource group"}}', "RESOURCE_CONFIG_INVALID"),
            ('{"schemaVersion":1,"groups":{"primary":{"maxConcurrent":true,"pool":{}}}}',
             "RESOURCE_CONFIG_INVALID"),
        ]:
            with self.subTest(content=content):
                self.source.write_text(content, encoding="utf-8")
                result = self.manager.reload()
                self.assertFalse(result["loaded"])
                self.assertEqual(result["diagnostic"]["code"], code)
                self.assertEqual(result["snapshot"], self.snapshot)
                self.assertEqual(result["last_successful_load_at"], first_loaded)
                candidates = self.manager.candidates("test", "primary")
                self.assertEqual(candidates["candidates"][0]["option_id"], self.first)
                self.assertEqual(candidates["source_diagnostic"]["code"], code)
                with self.assertRaises(resources.ResourceError) as missing:
                    resources.ResourceManager(self.source).candidates("test", "primary")
                self.assertEqual(missing.exception.code, "RESOURCE_CONFIG_UNAVAILABLE")

        self.raw["primary"]["pool"]["test"] = [entry("new")]
        self.write(self.raw)
        recovered = self.manager.candidates("test", "primary")
        self.assertEqual(recovered["candidates"][0]["entry"]["model"], "new")
        self.assertNotEqual(recovered["candidates"][0]["option_id"], self.first)

    def test_each_affirmative_signal_alone_is_enough(self):
        for signal in resources.SIGNALS:
            with self.subTest(signal=signal):
                manager = resources.ResourceManager(self.source, clock=lambda: self.now)
                manager.observe(signal, source="capability checker", option_id=self.second)
                result = manager.diagnose("test", ["primary"])
                self.assertEqual([candidate["option_id"] for candidate in result["candidates"]], [self.second])
                self.assertEqual(result["candidates"][0]["basis"], signal)
                self.assertEqual(
                    [candidate["availability"] for candidate in result["excluded_candidates"]],
                    ["UNKNOWN", "UNAVAILABLE"],
                )

    def test_applicable_scope_constraints_and_probe_revision(self):
        self.manager.observe("CREDENTIAL_PRESENT", source="credential files", harness="[cmd]remote",
                             config_group="primary", credential_ref="configured-ref")
        self.manager.observe_host(source="host", harness="native", config_group="primary")
        self.manager.observe_host(source="other-device", harness="native", device_id="remote")
        result = self.manager.candidates("test", ["primary", "other"])
        self.assertEqual([candidate["option_id"] for candidate in result["candidates"]],
                         [self.first, self.second])
        self.assertEqual(result["capacity_by_group"]["other"]["maxConcurrent"], 0)
        filtered = self.manager.diagnose("test", "primary", constraints={"harness": ["[cmd]remote"]})
        self.assertEqual(filtered["candidates"][0]["option_id"], self.second)
        self.assertEqual(filtered["excluded_candidates"][0]["exclusion_reason"], "TASK_CONSTRAINT")
        self.manager.observe_host(source="another group", harness="native", config_group="other")
        self.assertEqual(
            self.manager.candidates("test", "primary", constraints={"harness": "[cmd]remote"})["probe_revision"],
            filtered["probe_revision"],
        )
        self.assertTrue(self.manager.candidates("test", "other")["candidates"])

    def test_negative_priority_revision_and_cooldown(self):
        def credential(revision):
            self.manager.observe(
                "CREDENTIAL_PRESENT", source="credential files", option_id=self.first,
                credential_ref="configured-ref", credential_revision=revision,
                expires_at=self.now + timedelta(seconds=10),
            )

        def availability():
            result = self.manager.diagnose("test", "primary")
            return next(item["availability"] for item in result["candidates"] + result["excluded_candidates"]
                        if item["option_id"] == self.first)

        credential("one")
        self.manager.observe_host(source="host", option_id=self.first)
        self.manager.negative(self.first, "RESOURCE_AUTH", source="confirmed attempt",
                              credential_ref="configured-ref", credential_revision="one")
        self.now += timedelta(seconds=1)
        credential("one")
        self.assertEqual(availability(), "UNAVAILABLE")
        self.now += timedelta(seconds=1)
        credential("two")
        self.assertEqual(availability(), "EXPECTED_AVAILABLE")
        self.now += timedelta(seconds=11)
        self.assertEqual(availability(), "EXPECTED_AVAILABLE")

        retry_at = self.now + timedelta(seconds=5)
        self.manager.negative(self.first, "RESOURCE_TRANSIENT", source="attempt", retry_at=retry_at)
        self.assertEqual(availability(), "COOLDOWN")
        self.now = retry_at
        self.assertEqual(availability(), "EXPECTED_AVAILABLE")

        failure = self.manager.negative(self.first, "START_NOT_CREATED", source="attempt")
        self.assertEqual(availability(), "UNAVAILABLE")
        self.manager.clear_failure(self.first, failure["observation_id"])
        self.assertEqual(availability(), "EXPECTED_AVAILABLE")
        with self.assertRaises(resources.ResourceError):
            self.manager.negative(self.first, "BUSINESS_TEST_FAILED", source="tests")

    def test_expired_positive_evidence_visible_in_diagnostics(self):
        end = self.now + timedelta(seconds=1)
        evidence = self.manager.observe_host(source="host", option_id=self.first, expires_at=end)
        self.now = end
        output = self.manager.diagnose("test", "primary")
        self.assertEqual(output["candidates"], [])
        self.assertEqual(output["excluded_candidates"][0]["basis"], "POSITIVE_SIGNAL_EXPIRED")
        self.assertEqual(output["observations"][evidence["observation_id"]], evidence)

    @unittest.skipUnless(os.name == "posix", "POSIX migration")
    def test_explicit_migration_preserves_source_and_mode_in_verified_backup(self):
        self.source.chmod(0o640)
        original = self.source.read_bytes()
        plan = resources.plan_migration(self.source)
        self.assertTrue(plan["semantic_equivalent"])
        self.assertEqual(len(plan["unknown_fields"]), 2)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertFalse(self.backup.exists())
        result = resources.apply_migration(self.source, to=1, backup_dir=self.backup,
                                           expected_source_digest=plan["source_file_digest"])
        backup = Path(result["backup_ref"])
        self.assertTrue(result["applied"])
        self.assertEqual((backup / "source.json").read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.backup.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.source.stat().st_mode), 0o640)
        self.assertEqual(json.loads((backup / "migration-result.json").read_text()), result)
        self.assertEqual(json.loads(self.source.read_bytes()), {"schemaVersion": 1, "groups": self.raw})
        current = resources.read_resources(self.source)
        self.assertEqual(current["source_file_digest"], plan["target_file_digest"])
        self.assertEqual(current["semantic_digest"], self.snapshot["semantic_digest"])
        self.assertEqual(current["groups"], self.snapshot["groups"])

        second = resources.apply_migration(self.source, backup_dir=self.backup,
                                           expected_source_digest=current["source_file_digest"])
        self.assertFalse(second["applied"])
        self.assertIsNone(second["backup_ref"])

    @unittest.skipUnless(os.name == "posix", "POSIX migration")
    def test_refuses_unmapped_top_fields_and_stale_source_digest(self):
        self.raw["top-metadata"] = "meaning depends on its original location"
        self.write(self.raw)
        before = self.source.read_bytes()
        plan = resources.plan_migration(self.source)
        self.assertFalse(plan["applicable"])
        self.assertIn({"from": "/top-metadata", "status": "unmapped"}, plan["unknown_fields"])
        with self.assertRaises(resources.ResourceError) as raised:
            resources.apply_migration(self.source, backup_dir=self.backup,
                                      expected_source_digest=plan["source_file_digest"])
        self.assertEqual(raised.exception.code, "RESOURCE_MIGRATION_UNMAPPED")
        self.assertEqual(self.source.read_bytes(), before)

        self.source.write_bytes(before + b"\n")
        with self.assertRaises(resources.ResourceError) as raised:
            resources.apply_migration(self.source, backup_dir=self.backup,
                                      expected_source_digest=plan["source_file_digest"])
        self.assertEqual(raised.exception.code, "RESOURCE_SOURCE_CHANGED")
        self.assertEqual(self.source.read_bytes(), before + b"\n")

    @unittest.skipUnless(os.name == "posix", "POSIX migration")
    def test_rechecks_source_after_backup_before_replacement(self):
        digest = resources.plan_migration(self.source)["source_file_digest"]
        original = self.source.read_bytes()
        updated = original + b"\n"
        persist = resources._migration_metadata

        def edit_after_backup(directory, name, record):
            persist(directory, name, record)
            if name == "migration-plan.json":
                self.source.write_bytes(updated)

        with patch.object(resources, "_migration_metadata", side_effect=edit_after_backup):
            with self.assertRaises(resources.ResourceError) as raised:
                resources.apply_migration(self.source, backup_dir=self.backup, expected_source_digest=digest)
        self.assertEqual(raised.exception.code, "RESOURCE_SOURCE_CHANGED")
        self.assertFalse(raised.exception.details["committed"])
        backup = Path(raised.exception.details["backup_ref"])
        self.assertEqual((backup / "source.json").read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), updated)

    @unittest.skipUnless(os.name == "posix", "POSIX migration")
    def test_concurrent_migration_attempts_cannot_both_replace_source(self):
        digest = resources.plan_migration(self.source)["source_file_digest"]

        def migrate(_):
            try:
                return resources.apply_migration(
                    self.source, backup_dir=self.backup, expected_source_digest=digest,
                )["applied"]
            except resources.ResourceError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as executor:
            result = list(executor.map(migrate, range(2)))
        self.assertCountEqual(result, [True, "RESOURCE_SOURCE_CHANGED"])
        self.assertEqual(sum(path.is_dir() for path in self.backup.iterdir()), 1)
        self.assertEqual(resources.read_resources(self.source)["source_schema"], 1)

    def _interleave_migrations_at_replace(self, second, original, *, same_source):
        import fcntl

        # A real nonblocking acquisition distinguishes two locks even when thread scheduling varies.
        real_flock, real_replace = fcntl.flock, os.replace
        caller = local()
        lock_attempted = Event()
        lock_result = []
        at_replace = [Event(), Event()]
        allow_replace = [Event(), Event()]
        replacements = []
        watchdog = 8

        def observe_flock(fd, operation):
            if getattr(caller, "index", None) != 1 or operation != fcntl.LOCK_EX or lock_attempted.is_set():
                return real_flock(fd, operation)
            try:
                real_flock(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                lock_result.append("busy")
                lock_attempted.set()
                return real_flock(fd, operation)
            lock_result.append("acquired")
            lock_attempted.set()
            # The nonblocking probe already holds the real exclusive lock on this descriptor.
            return None

        def pause_replace(staged, destination):
            index = getattr(caller, "index", None)
            if index is not None and Path(staged).parent.name.startswith(".coco-migration-"):
                at_replace[index].set()
                self.assertTrue(allow_replace[index].wait(watchdog), "Source replacement was never released")
                replacements.append(index)
            return real_replace(staged, destination)

        def migrate(index, source):
            caller.index = index
            try:
                return resources.apply_migration(source, backup_dir=self.backup, expected_source_digest=sha256(original).hexdigest())
            except resources.ResourceError as error:
                return error

        with (patch.object(fcntl, "flock", new=observe_flock), patch.object(resources.os, "replace", new=pause_replace),
              ThreadPoolExecutor(max_workers=2) as executor):
            try:
                first_job = executor.submit(migrate, 0, self.source)
                self.assertTrue(at_replace[0].wait(watchdog), "First migration did not pass the final source CAS")
                second_job = executor.submit(migrate, 1, second)
                self.assertTrue(lock_attempted.wait(watchdog), "Second migration did not attempt its file lock")
                if lock_result == ["acquired"]:
                    # On a broken alias lock, enforce that both migrations have already passed CAS.
                    self.assertTrue(at_replace[1].wait(watchdog), "Independent lock did not let the second request reach replace")
                first_release, last_release = (0, 1) if same_source or lock_result == ["busy"] else (1, 0)
                jobs = (first_job, second_job)
                outcomes = [None, None]
                for index in (first_release, last_release):
                    allow_replace[index].set()
                    outcomes[index] = jobs[index].result(timeout=watchdog)
            finally:
                for gate in allow_replace:
                    gate.set()
        return lock_result, replacements, outcomes

    def _assert_migrated_bytes(self, source, applied, original):
        self.assertIsInstance(applied, dict)
        self.assertIs(applied["applied"], True)
        backup = Path(applied["backup_ref"])
        self.assertEqual(backup.parent.resolve(), self.backup.resolve())
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode) & 0o077, 0)
        self.assertEqual((backup / "source.json").read_bytes(), original)
        self.assertEqual(applied["source_file_digest"], sha256(original).hexdigest())
        self.assertEqual(json.loads(source.read_bytes()), {"schemaVersion": 1, "groups": self.raw})
        self.assertEqual(resources.read_resources(source)["source_file_digest"], applied["target_file_digest"])

    @unittest.skipUnless(os.name == "posix", "POSIX migration")
    def test_case_aliases_serialize_before_either_can_replace_the_same_source(self):
        second = self.source.with_name(self.source.name.upper())
        if not second.exists():
            self.skipTest("Temporary filesystem does not expose a case-insensitive alias")
        self.assertTrue(second.samefile(self.source))
        original = self.source.read_bytes()
        locks, replacements, (first, other) = self._interleave_migrations_at_replace(second, original, same_source=True)
        outcome = other.code if isinstance(other, resources.ResourceError) else other["applied"]
        self.assertEqual((locks, replacements, outcome), (["busy"], [0], "RESOURCE_SOURCE_CHANGED"))
        self.assertIs(other.details["committed"], False)
        self.assertIsNone(other.details["backup_ref"])
        self._assert_migrated_bytes(self.source, first, original)
        self.assertEqual(second.read_bytes(), self.source.read_bytes())

    @unittest.skipUnless(os.name == "posix", "POSIX migration")
    def test_distinct_sources_can_commit_independently(self):
        second = self.source.with_name(self.source.name.upper())
        if second.exists():
            second = self.source.with_name("other-orchestrator.json")
        original = self.source.read_bytes()
        second.write_bytes(original)
        self.assertFalse(second.samefile(self.source))
        locks, replacements, (first, other) = self._interleave_migrations_at_replace(second, original, same_source=False)
        self.assertEqual((locks, replacements), (["acquired"], [1, 0]))
        self._assert_migrated_bytes(self.source, first, original)
        self._assert_migrated_bytes(second, other, original)
        self.assertNotEqual(first["backup_ref"], other["backup_ref"])

    @unittest.skipUnless(os.name == "posix", "POSIX migration")
    def test_backup_failure_leaves_source_unchanged(self):
        original = self.source.read_bytes()
        digest = resources.plan_migration(self.source)["source_file_digest"]
        with patch.object(resources, "_durable_write", side_effect=OSError(28, "No space left")):
            with self.assertRaises(resources.ResourceError) as raised:
                resources.apply_migration(self.source, backup_dir=self.backup, expected_source_digest=digest)
        self.assertEqual(raised.exception.code, "RESOURCE_MIGRATION_IO")
        self.assertFalse(raised.exception.details["committed"])
        self.assertEqual(self.source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
