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


def test_inspector_does_not_create_a_database_and_matching_unversioned_data_is_preserved(tmp_path):
    assert inspect_database(tmp_path)["status"] == "MISSING"
    assert not (tmp_path / "state.sqlite").exists()
    with closing(Store(tmp_path)) as store:
        store.put("alpha", "project", "alpha", {"goal": "preserve this record"}, None)
        store.db.execute("PRAGMA user_version=0")
    report = inspect_database(tmp_path)
    assert report["migration"] == {"from": 0, "to": 1, "action": "STAMP_CURRENT_LAYOUT"}
    assert inspect_database(tmp_path)["schema_version"] == 0
    with closing(Store(tmp_path)) as store:
        assert store.get("alpha", "project", "alpha")["goal"] == "preserve this record"
    assert inspect_database(tmp_path)["status"] == "CURRENT"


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
