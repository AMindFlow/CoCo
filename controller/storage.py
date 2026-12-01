"""Single-authority SQLite and content-addressed objects."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from .errors import DeliveryError, require


_INITIAL_SCHEMA_VERSION = 1
SCHEMA_VERSION = 2
_SUPPORTED_VERSIONS = (_INITIAL_SCHEMA_VERSION, SCHEMA_VERSION)
_SCHEMA = {
    "records": """CREATE TABLE records (
        scope TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL,
        revision INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY(scope,kind,id))""",
    "commands": """CREATE TABLE commands (
        caller TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
        response TEXT NOT NULL, PRIMARY KEY(caller,request_id))""",
    "events": """CREATE TABLE events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL)""",
    "outbox": """CREATE TABLE outbox (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL)""",
}


def _normalized_sql(statement):
    return "".join(statement.lower().split())


_LAYOUT = {name: _normalized_sql(sql) for name, sql in _SCHEMA.items()}


def _schema_report(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    report = {"schema_version": version, "supported_versions": list(_SUPPORTED_VERSIONS), "migration": None}
    if version != 0 and version not in _SUPPORTED_VERSIONS:
        return report | {"status": "UNSUPPORTED_VERSION"}
    schema = {name: _normalized_sql(sql) for name, sql in db.execute(
        "SELECT name,sql FROM sqlite_schema WHERE type IN ('table','view','trigger') AND name NOT GLOB 'sqlite_*'")}
    if schema == _LAYOUT and version in _SUPPORTED_VERSIONS:
        return report | {"status": "CURRENT"}
    if version == 0 and not schema:
        return report | {"status": "UNVERSIONED",
                         "migration": {"from": 0, "to": _INITIAL_SCHEMA_VERSION, "action": "INITIALIZE"}}
    return report | {"status": "UNSUPPORTED_LAYOUT"}


def _require_schema(report):
    require(report["status"] in {"CURRENT", "UNVERSIONED"}, "DATABASE_SCHEMA_UNSUPPORTED",
            f"Cannot open controller database with status {report['status']} and schema {report['schema_version']}")


def inspect_database(root):
    """Report schema eligibility without initializing or modifying the database."""
    path = Path(root).resolve() / "state.sqlite"
    if not path.exists():
        return {"status": "MISSING", "schema_version": None,
                "supported_versions": list(_SUPPORTED_VERSIONS), "migration": None}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            return _schema_report(db)
    except sqlite3.DatabaseError as error:
        raise DeliveryError("DATABASE_UNREADABLE", "Cannot inspect the SQLite database") from error


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(self.root / "state.sqlite", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("BEGIN")
            report = _schema_report(self.db)
            _require_schema(report)
            self.db.execute("COMMIT")
            self.db.execute("PRAGMA busy_timeout=5000")
            if report["migration"]:
                self.db.execute("BEGIN IMMEDIATE")
                report = _schema_report(self.db)
                _require_schema(report)
                if report["migration"]:
                    for sql in _SCHEMA.values():
                        self.db.execute(sql)
                    self.db.execute(f"PRAGMA user_version={_INITIAL_SCHEMA_VERSION}")
                self.db.execute("COMMIT")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA journal_mode=WAL")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def enable_versioned_project_state(self):
        """Fence older runtimes before committing project state they cannot interpret."""
        require(self.db.in_transaction, "STATE_CONFLICT", "Versioned project state requires its write transaction")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def get(self, scope, kind, key):
        row = self.db.execute("SELECT revision,data FROM records WHERE scope=? AND kind=? AND id=?",
                              (scope, kind, key)).fetchone()
        require(row is not None, "NOT_FOUND", f"{kind}/{key} not found in {scope}")
        return {**json.loads(row["data"]), "revision": row["revision"]}

    def find(self, scope, kind):
        return [{**json.loads(r["data"]), "revision": r["revision"]} for r in self.db.execute(
            "SELECT revision,data FROM records WHERE scope=? AND kind=? ORDER BY rowid", (scope, kind))]

    def all(self, kind):
        return [(r["scope"], {**json.loads(r["data"]), "revision": r["revision"]}) for r in self.db.execute(
            "SELECT scope,revision,data FROM records WHERE kind=? ORDER BY rowid", (kind,))]

    def put(self, scope, kind, key, value, expected):
        data = dict(value)
        data.pop("revision", None)
        if expected is None:
            try:
                self.db.execute("INSERT INTO records VALUES(?,?,?,?,?)", (scope, kind, key, 1, canonical(data)))
            except sqlite3.IntegrityError as exc:
                raise DeliveryError("STATE_CONFLICT", f"{kind}/{key} already exists") from exc
            return {**data, "revision": 1}
        result = self.db.execute("UPDATE records SET revision=revision+1,data=? WHERE scope=? AND kind=? AND id=? AND revision=?",
                                 (canonical(data), scope, kind, key, expected))
        require(result.rowcount == 1, "STATE_CONFLICT", f"Stale {kind}/{key} revision {expected}")
        return {**data, "revision": expected + 1}

    def event(self, scope, kind, value):
        return self.db.execute("INSERT INTO events(scope,kind,data) VALUES(?,?,?)",
                               (scope, kind, canonical(value))).lastrowid

    def original_job_input(self, scope, job):
        from .stages import INITIAL_RUN_ID

        rows = self.db.execute(
            "SELECT o.data,c.caller,c.request_id,c.digest FROM outbox o"
            " JOIN commands c ON json_extract(c.response,'$.job_id')=o.id"
            " WHERE o.scope=? AND o.id=? AND o.kind=?",
            (scope, job["job_id"], job["command"]),
        ).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        payload = json.loads(row["data"])
        selected_run = payload.get("run_id")
        if selected_run is None:
            selected_run = INITIAL_RUN_ID
        if (payload.get("scope_id") != scope or payload.get("request_id") != row["request_id"]
                or job.get("caller_identity", row["caller"]) != row["caller"]
                or job.get("request_id", row["request_id"]) != row["request_id"]
                or job.get("task_id") is not None and job["task_id"] != payload.get("task_id")
                or job.get("run_id", INITIAL_RUN_ID) != selected_run
                or row["digest"] != digest({"command": job["command"], "payload": payload})):
            return None
        return row["caller"], payload

    def object_put(self, scope, data):
        raw = data.encode() if isinstance(data, str) else data
        key = hashlib.sha256(raw).hexdigest()
        folder = self.root / "projects" / digest(scope) / "objects"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = folder / key
        if not target.exists():
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as file:
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
                temporary = file.name
            os.replace(temporary, target)
        return key

    def object_get(self, scope, key):
        require(len(key) == 64 and all(c in "0123456789abcdef" for c in key), "INPUT_INVALID", "Invalid object digest")
        path = self.root / "projects" / digest(scope) / "objects" / key
        require(path.is_file(), "RECOVERY_INCOMPLETE", f"Missing object {key}")
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == key, "OBJECT_CORRUPT", f"Object {key} digest mismatch")
        return raw

    def backup(self, destination):
        with closing(sqlite3.connect(destination)) as target:
            self.db.backup(target)


def backup_database(root, backup_id):
    """Publish a private, checked snapshot via the SQLite Online Backup API."""
    directory = Path(root) / "backups"
    directory.mkdir(mode=0o700, exist_ok=True)
    destination = directory / (backup_id + ".sqlite")
    with tempfile.TemporaryDirectory(prefix=".backup-", dir=directory) as staging:
        snapshot = Path(staging) / "state.sqlite"
        try:
            with closing(Store(root)) as store:
                store.backup(snapshot)
            snapshot.chmod(0o600)
            with closing(sqlite3.connect(snapshot)) as db:
                report = _schema_report(db)
                require(report["status"] == "CURRENT" and db.execute("PRAGMA quick_check").fetchone()[0] == "ok",
                        "DATABASE_BACKUP_INVALID", "The SQLite backup failed verification")
        except sqlite3.DatabaseError as error:
            raise DeliveryError("DATABASE_BACKUP_INVALID", "The SQLite backup failed verification") from error
        with snapshot.open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            os.fsync(stream.fileno())
        try:
            os.link(snapshot, destination)
        except FileExistsError as error:
            raise DeliveryError("STATE_CONFLICT", "This backup destination already exists") from error
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return {"path": str(destination), "sha256": checksum, "schema_version": report["schema_version"],
            "contents": "SQLITE_ONLY"}
