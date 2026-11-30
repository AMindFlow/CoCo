"""Independent FR-019 checks for backup authority and safe startup rejection."""

import asyncio
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
import sys

from test_handoff_contract import handoff_job
from test_transport_contract import issue_leader_credential, local_delivery, register_project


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
