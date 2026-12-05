"""Exercise the offline schema inspector and live SQLite backup."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time

import pytest

from controller.errors import DeliveryError
from controller.storage import Store, inspect_database
from test_transport_contract import local_delivery, register_project


def test_schema_initializes_only_an_empty_database_and_preserves_an_unversioned_existing_layout(tmp_path):
    assert inspect_database(tmp_path)["status"] == "MISSING"
    path = tmp_path / "state.sqlite"
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
    assert inspect_database(tmp_path)["migration"] == {"from": 0, "to": 1, "action": "INITIALIZE"}
    with closing(Store(tmp_path)) as store:
        assert inspect_database(tmp_path)["status"] == "CURRENT"
        store.put("alpha", "project", "alpha", {"goal": "preserve this record"}, None)
        store.db.execute("PRAGMA user_version=0")
    before = path.read_bytes()
    assert inspect_database(tmp_path)["status"] == "UNSUPPORTED_LAYOUT"
    with pytest.raises(DeliveryError) as denied:
        Store(tmp_path)
    assert denied.value.code == "DATABASE_SCHEMA_UNSUPPORTED"
    assert path.read_bytes() == before


@pytest.mark.parametrize(("version", "expected"), [(0, "UNSUPPORTED_LAYOUT"), (99, "UNSUPPORTED_VERSION")])
def test_offline_cli_and_store_reject_unsupported_schema_without_touching_data(tmp_path, version, expected):
    path = tmp_path / "state.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE foreign_store(value TEXT)")
        db.execute("INSERT INTO foreign_store VALUES('must survive')")
        db.execute(f"PRAGMA user_version={version}")
    before = path.read_bytes()
    result = subprocess.run([sys.executable, "-m", "cli.main", "--home", str(tmp_path), "database.inspect_schema"],
                            text=True, capture_output=True, check=True)
    assert json.loads(result.stdout)["status"] == expected
    with pytest.raises(DeliveryError) as rejected:
        Store(tmp_path)
    assert rejected.value.code == "DATABASE_SCHEMA_UNSUPPORTED"
    assert path.read_bytes() == before


def test_live_backup_checks_schema_and_contains_current_committed_state(local_delivery):
    register_project(local_delivery, "alpha")
    payload = {"scope_id": "authority", "request_id": "database-backup"}
    start = local_delivery.cli("database.backup", **payload)
    assert local_delivery.cli("database.backup", **payload) == start
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        observed = local_delivery.cli("job.status", scope_id="authority", job_id=start["job_id"])
        if observed["status"] != "RUNNING":
            break
        time.sleep(0.03)
    assert observed["status"] == "SUCCEEDED", observed
    receipt = observed["result"]
    backup = Path(receipt["path"])
    assert backup.parent == local_delivery.home / "backups"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert sha256(backup.read_bytes()).hexdigest() == receipt["sha256"]
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert db.execute("SELECT id FROM records WHERE scope=? AND kind='project'", ("alpha",)).fetchone() == ("alpha",)
