"""Single-authority SQLite and content-addressed objects."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from .errors import DeliveryError, require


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
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            self.db.close()
            raise DeliveryError("DATABASE_SCHEMA_UNSUPPORTED", f"Unsupported database schema: {version}")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS records (
            scope TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL,
            revision INTEGER NOT NULL, data TEXT NOT NULL,
            PRIMARY KEY(scope,kind,id));
        CREATE TABLE IF NOT EXISTS commands (
            caller TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
            response TEXT NOT NULL, PRIMARY KEY(caller,request_id));
        CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL,
            kind TEXT NOT NULL, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outbox (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
            status TEXT NOT NULL, data TEXT NOT NULL);
        PRAGMA user_version=1;
        ''')

    def close(self):
        self.db.close()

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
        with sqlite3.connect(destination) as target:
            self.db.backup(target)
