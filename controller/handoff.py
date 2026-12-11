"""Operator-requested encrypted handoff jobs; keys never enter job payloads."""
import os
from pathlib import Path
import stat

from .errors import require
from .planned_handoff import apply_recovery, authority_identity, prepare_handoff
from .recovery import export_project, import_project
from .stages import require_current_run
from .storage import Store


def run_handoff(home, command, payload, *, caller=None, resource_manager=None):
    if command in {"handoff.authority", "handoff.prepare", "recover.apply"}:
        require(caller is not None and caller.role == "operator" and not getattr(caller, "delegated", False),
                "PERMISSION_REQUIRED", "Planned handoff requires an authenticated operator")
        common = {"scope_id", "request_id", "expected_revision", "run_id"}
        fields = {
            "handoff.authority": {"scope_id", "request_id", "signing_identity"},
            "handoff.prepare": common | {"target_authority_id", "target_project_id", "transport"},
            "recover.apply": common | {"checkpoint_id"},
        }
        require(not payload.keys() - fields[command], "INPUT_INVALID",
                "Unexpected fields in the planned handoff request")
        store = Store(home)
        try:
            if command == "handoff.authority":
                require(payload["scope_id"] == "authority", "PERMISSION_REQUIRED", "Pairing uses authority scope")
                signing_identity = payload.get("signing_identity", False)
                require(type(signing_identity) is bool, "INPUT_INVALID", "Use a boolean signing_identity")
                return authority_identity(store, signing_identity=signing_identity)
            request = {field: payload[field] for field in ("expected_revision",)}
            request.update(request_id="handoff-flow:" + payload["request_id"], caller=caller, selected_run=payload.get("run_id"))
            if command == "handoff.prepare":
                return prepare_handoff(
                    store, payload["scope_id"], target_authority_id=payload["target_authority_id"],
                    target_project_id=payload["target_project_id"], transport=payload.get("transport", "local"), **request,
                )
            return apply_recovery(
                store, payload["scope_id"], checkpoint_id=payload["checkpoint_id"],
                resource_manager=resource_manager, **request,
            )
        finally:
            store.close()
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
            require_current_run(project, payload.get("run_id"))
            require(project["revision"] == payload["expected_revision"], "STATE_CONFLICT", "Project changed before export")
            return export_project(store, payload["scope_id"], payload["destination"], key=key,
                                  prepare_id=payload.get("prepare_id"))
        require(command == "handoff.import", "COMMAND_UNSUPPORTED", "Unknown handoff job")
        require(payload.get("expected_absent") is True, "INPUT_INVALID", "Import requires a new project namespace")
        return import_project(store, payload["source"], payload["target_project_id"], key=key)
    finally:
        store.close()
