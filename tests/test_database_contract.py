"""Independent FR-019 checks for backup authority and safe startup rejection."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import pytest

from test_execution_contract import start_daemon_with_fault
from test_handoff_contract import handoff_job
from test_transport_contract import LocalDelivery, issue_leader_credential, local_delivery, register_project


def schema(daemon):
    return daemon.cli("database.inspect_schema", scope_id="authority")["schema_version"]


def migration_receipts(daemon):
    with closing(sqlite3.connect((daemon.home / "state.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        return [json.loads(raw) for raw, in db.execute(
            "SELECT data FROM records WHERE scope='authority' AND kind='database_migration'"
        )]


def assert_v1_snapshot(backup, old_projects, *, committed_request=None):
    assert backup.is_file() and backup.stat().st_mode & 0o077 == 0, backup
    assert backup.parent.stat().st_mode & 0o077 == 0
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        projects = {scope: (revision, json.loads(raw)["baseline_ref"]) for scope, revision, raw in db.execute(
            "SELECT scope,revision,data FROM records WHERE kind='project'"
        )}
        assert projects == {scope: (project["revision"], project["baseline_ref"]) for scope, project in old_projects.items()}
        if committed_request:
            assert db.execute("SELECT COUNT(*) FROM commands WHERE request_id=?", (committed_request,)).fetchone() == (1,)


def assert_migration(daemon, command, scope, operation, old_projects, *, committed_request=None):
    assert schema(daemon) == 2
    receipts = migration_receipts(daemon)
    assert len(receipts) == 1, f"Expected one migration receipt with an independently readable v1 backup for {command}"
    receipt, = receipts
    assert (receipt["from_version"], receipt["to_version"]) == (1, 2)
    assert receipt["trigger"] == {"command": command, "scope_id": scope, "operation_id": operation}
    metadata = receipt["backup"]
    assert (metadata["schema_version"], metadata["contents"]) == (1, "SQLITE_ONLY")
    path = Path(metadata["path"])
    assert path.parent.resolve() == (daemon.home / "backups").resolve()
    assert sha256(path.read_bytes()).hexdigest() == metadata["sha256"]
    assert_v1_snapshot(path, old_projects, committed_request=committed_request)
    return receipt


def test_backup_requires_operator_and_remains_a_point_in_time_snapshot(local_delivery):
    daemon = local_delivery
    register_project(daemon, "alpha")
    leader = issue_leader_credential(daemon, "alpha")

    async def reject_scoped_backup():
        async with asyncio.timeout(8), daemon.mcp(leader) as session:
            for scope in ("alpha", "authority"):
                result = await session.call_tool("delivery_command", {
                    "command": "database.backup",
                    "payload": {"scope_id": scope, "request_id": f"scoped-backup-{scope}"},
                })
                assert result.isError
                assert "PERMISSION_REQUIRED" in result.content[0].text

    asyncio.run(reject_scoped_backup())
    assert not list((daemon.home / "backups").glob("*.sqlite"))
    snapshot = handoff_job(daemon, "database.backup", scope_id="authority", request_id="operator-backup")
    assert snapshot["status"] == "SUCCEEDED"
    backup = Path(snapshot["result"]["path"])
    assert snapshot["result"]["contents"] == "SQLITE_ONLY"
    register_project(daemon, "beta")
    assert daemon.cli("project.status", scope_id="beta")["project"]["project_id"] == "beta"
    assert sha256(backup.read_bytes()).hexdigest() == snapshot["result"]["sha256"]
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT id FROM records WHERE kind='project'").fetchall() == [("alpha",)]


def test_public_startup_refuses_newer_schema_without_mutating_the_existing_database(local_delivery):
    daemon = local_delivery
    register_project(daemon, "alpha")
    daemon.close()
    database = daemon.home / "state.sqlite"
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA user_version=99")
    original = database.read_bytes()

    startup = subprocess.run(
        [str(Path(sys.executable).with_name("deliveryd")), "--home", str(daemon.home),
         "--resources", str(daemon.resources)],
        text=True, capture_output=True, timeout=5,
    )
    assert startup.returncode != 0
    assert "UNSUPPORTED_VERSION" in startup.stderr and "schema 99" in startup.stderr
    assert not (daemon.home / "delivery.sock").exists()
    inspected = daemon.cli("database.inspect_schema", scope_id="authority")
    assert (inspected["status"], inspected["schema_version"]) == ("UNSUPPORTED_VERSION", 99)
    assert database.read_bytes() == original


@pytest.fixture
def policy_migration(local_delivery):
    from test_controller_contract import task
    from test_project_policy_contract import configure_resources, invoke, pause, policy_decision, register, status

    daemon = local_delivery
    configure_resources(daemon)
    register(daemon, "alpha", [task("next")])
    register(daemon, "beta", [task("other")])
    paused = pause(daemon, "alpha")
    invoke(daemon, "alpha", "decision.submit", "approve-schema-migration",
           **policy_decision(paused["revision"], "policy-approved"))
    assert schema(daemon) == 1
    old = {scope: status(daemon, scope)["project"] for scope in ("alpha", "beta")}
    command = {"scope_id": "alpha", "expected_revision": paused["revision"], "decision_ref": "policy-approved"}
    return daemon, old, command, daemon.resources.read_bytes()


def test_versioned_import_preserves_the_receiving_homes_v1_schema_backup(policy_migration):
    from test_controller_contract import task
    from test_project_policy_contract import register, status

    source, old, command, resource_bytes = policy_migration
    source.cli("project.policy.apply", request_id="source-adoption", **command)
    current = status(source, "alpha")["project"]
    key = source.workspace / "transit.key"
    bundle = source.workspace / "transit.coco"
    key_job = handoff_job(source, "handoff.keygen", scope_id="authority", request_id="transit-key", key_file=str(key))
    assert key_job["status"] == "SUCCEEDED", key_job
    exported = handoff_job(source, "handoff.export", scope_id="alpha", request_id="transit-export",
                           expected_revision=current["revision"], key_file=str(key), destination=str(bundle))
    assert exported["status"] == "SUCCEEDED", exported
    workspace = source.workspace / "receiver"
    workspace.mkdir()
    resources = workspace / "orchestrator.json"
    resources.write_bytes(resource_bytes)
    with TemporaryDirectory(prefix="cc-schema-") as home:
        target = LocalDelivery(Path(home), workspace, resources)
        try:
            target.start()
            register(target, "already-here", [task("before-import")])
            receiving = {"already-here": status(target, "already-here")["project"]}
            assert schema(target) == 1
            imported = handoff_job(target, "handoff.import", scope_id="authority", request_id="transit-import",
                key_file=str(key), source=str(bundle), target_project_id="imported", expected_absent=True)
            assert imported["status"] == "SUCCEEDED", imported
            assert status(target, "imported")["project"]["authority_status"] == "RECOVERY_READ_ONLY"
            assert status(target, "imported")["project"]["baseline_ref"] == old["alpha"]["baseline_ref"]
            assert status(target, "already-here")["project"] == receiving["already-here"]
            assert_migration(target, "handoff.import", "imported", exported["result"]["snapshot_digest"], receiving)
            assert resources.read_bytes() == resource_bytes
        finally:
            target.close()


MIGRATION_FAULT = """
import os, sqlite3, sys, time
from pathlib import Path

gate = Path(sys.argv.pop(1))
fault = sys.argv.pop(1)
connect = sqlite3.connect

def rendezvous(point):
    (gate / (point + '.ready')).touch()
    deadline = time.monotonic() + 12
    while not (gate / (point + '.release')).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(point)
        time.sleep(.01)

class FaultConnection(sqlite3.Connection):
    def backup(self, destination, *args, **kwargs):
        if fault == 'copy-failed':
            (gate / 'copy.attempted').touch()
            raise sqlite3.OperationalError('fixture copy failure before a migration backup was published')
        if fault == 'concurrent-commits':
            rendezvous('before-copy')
        result = super().backup(destination, *args, **kwargs)
        if fault == 'concurrent-commits':
            rendezvous('after-copy')
        return result

    def execute(self, sql, *args):
        result = super().execute(sql, *args)
        if fault == 'transaction-lost' and ''.join(sql.upper().split()) == 'PRAGMAUSER_VERSION=2':
            assert self.in_transaction
            os._exit(72)
        return result

sqlite3.connect = lambda *a, **kw: connect(*a, **kw, factory=FaultConnection)
from controller.daemon import main
main()
"""


def test_failed_policy_migration_preserves_v1_and_can_be_retried(policy_migration):
    from test_project_policy_contract import status

    daemon, old, command, resource_bytes = policy_migration
    backup_dir = daemon.home / "backups"
    request = command | {"request_id": "attempt-before-backup"}
    daemon.close()
    start_daemon_with_fault(daemon, MIGRATION_FAULT, str(daemon.workspace), "copy-failed")
    failure = daemon.cli_process("project.policy.apply", request)
    assert (daemon.workspace / "copy.attempted").is_file(), "Migration bypassed the SQLite backup"
    assert failure.returncode != 0, failure.stdout
    assert json.loads(failure.stderr)["error"]["code"] == "DATABASE_BACKUP_INVALID"
    assert not list(backup_dir.glob("*.sqlite")) and migration_receipts(daemon) == []
    assert schema(daemon) == 1 and status(daemon, "alpha")["project"] == old["alpha"]

    daemon.close()
    start_daemon_with_fault(daemon, MIGRATION_FAULT, str(daemon.workspace), "transaction-lost")
    interrupted = daemon.cli_process("project.policy.apply", command | {"request_id": "attempt-lost-in-migration"})
    assert interrupted.returncode != 0 and daemon.daemon.wait(timeout=5) == 72
    daemon.start()
    assert schema(daemon) == 1 and migration_receipts(daemon) == []
    assert all(status(daemon, scope)["project"] == state for scope, state in old.items())
    backup, = backup_dir.glob("*.sqlite")
    assert_v1_snapshot(backup, old)
    assert daemon.resources.read_bytes() == resource_bytes

    retry_id = "retry-after-interrupted-migration"
    retry = daemon.cli("project.policy.apply", request_id=retry_id, **command)
    assert retry["accepted"] is True
    assert_migration(daemon, "project.policy.apply", "alpha", retry_id, old)


def test_policy_migration_does_not_lose_writes_during_or_after_an_online_backup(policy_migration):
    from test_project_policy_contract import status

    daemon, old, command, resource_bytes = policy_migration
    daemon.close()
    start_daemon_with_fault(daemon, MIGRATION_FAULT, str(daemon.workspace), "concurrent-commits")
    apply = command | {"request_id": "adopt-with-concurrency"}
    gates = ("before-copy", "after-copy")
    with ThreadPoolExecutor(max_workers=1) as executor:
        job = executor.submit(daemon.cli_process, "project.policy.apply", apply)
        try:
            for point in gates:
                ready = daemon.workspace / f"{point}.ready"
                deadline = time.monotonic() + 4
                while not ready.exists():
                    assert not job.done(), "Migration returned without reaching the online backup"
                    assert time.monotonic() < deadline, f"Migration backup did not reach {point}"
                    time.sleep(.01)
                marker = daemon.cli("object.put", scope_id="beta", request_id=point, content=f"Confirmed write at {point}")
                assert marker["accepted"] is True
                events = daemon.cli("events.read", scope_id="beta", cursor=marker["events_cursor"] - 1)
                assert any(event["seq"] == marker["events_cursor"] for event in events)
                assert schema(daemon) == 1 and status(daemon, "alpha")["project"] == old["alpha"]
                (daemon.workspace / f"{point}.release").touch()
            observed = job.result(timeout=5)
        finally:
            for point in gates:
                (daemon.workspace / f"{point}.release").touch()

    if observed.returncode:
        assert json.loads(observed.stderr)["error"]["code"] == "EVIDENCE_STALE"
        assert schema(daemon) == 1 and migration_receipts(daemon) == []
        assert status(daemon, "alpha")["project"] == old["alpha"]
        daemon.close()
        daemon.start()
        apply = command | {"request_id": "fresh-apply-after-concurrency"}
        assert daemon.cli("project.policy.apply", **apply)["accepted"] is True
    assert_migration(daemon, "project.policy.apply", "alpha", apply["request_id"], old, committed_request="after-copy")
    assert daemon.resources.read_bytes() == resource_bytes
