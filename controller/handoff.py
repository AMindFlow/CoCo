"""Operator-requested encrypted handoff jobs; keys never enter job payloads."""
import os
from pathlib import Path
import stat

from .errors import require
from .recovery import export_project, import_project
from .storage import Store


def run_handoff(home, command, payload):
    key_path = Path(payload["key_file"]).expanduser()
    if command == "handoff.keygen":
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(os.urandom(32))
            file.flush()
            os.fsync(file.fileno())
        return {"key_file": str(key_path), "transport": "Transfer the key separately from the encrypted bundle"}
    fd = os.open(key_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "PERMISSION_REQUIRED", "Handoff key must be an owner-only regular file")
        key = file.read(33)
    require(len(key) == 32, "INPUT_INVALID", "Handoff requires a 32-byte AES key file")
    store = Store(home)
    try:
        if command == "handoff.export":
            project = store.get(payload["scope_id"], "project", payload["scope_id"])
            require(project["revision"] == payload["expected_revision"], "STATE_CONFLICT", "Project changed before export")
            return export_project(store, payload["scope_id"], payload["destination"], key=key)
        require(command == "handoff.import", "COMMAND_UNSUPPORTED", "Unknown handoff job")
        require(payload.get("expected_absent") is True, "INPUT_INVALID", "Import requires a new project namespace")
        return import_project(store, payload["source"], payload["target_project_id"], key=key)
    finally:
        store.close()
