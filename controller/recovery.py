"""Single-project encrypted handoff and conservative, read-only recovery planning."""

from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from collections import deque
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit, urlunsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .context import RULES_SNAPSHOT_KIND, dependency_satisfied, rules_snapshot_binding, rules_snapshot_metadata
from .errors import DeliveryError
from .local_verification import local_verification_evidence_metadata
from .permissions import permission_view
from . import stages
from .storage import canonical, digest


_MAGIC = b"CoCoProjectExport\x01"
_NONCE_BYTES = 12
_FORMAT_VERSION = 1
_PORTABLE_KINDS = frozenset({
    "project", "task", "approval", "decision", "oracle", "checkpoint", "candidate",
    "acceptance", "release", "remote_fact", "report", "verification_set", "evidence",
    "baseline", "contract", "historical_attempt", "spec_snapshot", "github_pr", "artifact",
    "candidate_control", "candidate_review", "promotion", "promotion_pull", "spec_activation", "change", "feedback", "branch_push", "merge_queue",
    "project_policy", "project_profile", "candidate_policy_stale", "local_verification", "local_review",
    "visual_review", "local_candidate",
    stages.STAGE, stages.ARCHIVE, stages.RECEIPT,
})
_ARCHIVED_KINDS = (_PORTABLE_KINDS - {"project", "project_policy", "project_profile", stages.STAGE, stages.ARCHIVE,
                                    stages.RECEIPT}) | {"attempt", "job", "outbox"}
_HISTORICAL_ATTEMPT = {"attempt_id", "task_id", "run_id", "state", "terminal_confirmed", "result_ref", "failure_class", "created_at"}
_REMOTE_KINDS = {"release", "remote_fact", "github_pr", "candidate_review", "promotion", "promotion_pull", "spec_activation", "branch_push", "merge_queue", "verification_set"}
_REMOTE_OPERATION_KINDS = {
    "artifact", "artifacts", "asset", "check", "draft", "issue", "merge", "pr", "promotion", "publish", "pull_request",
    "release", "report", "review", "tag",
}
_OBJECT_KINDS = frozenset({
    "artifact", "baseline", "candidate_manifest", "code", "context_summary", "contract",
    "document", "evidence", "input_manifest", "oracle", "patch", "release_manifest",
    "report", "requirements", "spec", "output_manifest", "git_output_receipt", "pr_sync_history", RULES_SNAPSHOT_KIND,
})
_OBJECT_FIELDS = {
    "baseline_ref": "baseline", "completion_review_ref": "evidence",
    "oracle_content_ref": "oracle", "content_ref": "document", "result_ref": "evidence",
    "review_ref": "evidence", "verified_output_ref": "output_manifest",
    "output_manifest_ref": "output_manifest",
    "git_output_receipt_ref": "git_output_receipt",
    "previous_task_ref": "evidence", "previous_pr_ref": "pr_sync_history", "evidence_ref": "evidence", "report_ref": "report",
    "authored_report_ref": "report", "release_report_ref": "report",
    "rules_snapshot_ref": RULES_SNAPSHOT_KIND,
    "candidate_report_ref": "report", "download_evidence_ref": "evidence",
    "verification_evidence_ref": "evidence", "integration_checkout_ref": "evidence",
    "candidate_review_ref": "evidence", "integration_ref": "evidence",
    "smoke_evidence_ref": "evidence", "smoke_observation_ref": "evidence", "workflow_smoke_ref": "evidence",
    "stage_protection_ref": "evidence", "exit_evidence_ref": "evidence",
    "local_verification_ref": "evidence",
}
_CHECKPOINT_REFS = (
    "object_refs", "required_private_inputs", "source_commits", "evidence_refs", "acceptance_refs",
)
_UNPORTABLE = frozenset({
    "workspace", "workspace_root", "worktree", "worktree_path", "cwd", "absolute_path",
    "path_hint", "spool", "spool_path", "invocation", "handle", "execution_handle_ref",
    "argv", "env", "environment", "process_identity", "process_start_identity", "process_group",
    "pid", "pgid", "lease", "leases", "reservation", "reservations", "owned_lease", "expires_at",
    "authority_epoch", "authority_id", "authority_status", "epoch", "session", "capabilities",
    "raw_message", "raw_message_ref", "raw_log", "raw_logs", "raw_log_ref", "stdout", "stderr",
    "transcript", "transcript_ref", "raw_transcript", "chat_history", "session_history",
    "logs", "log_ref", "logs_ref", "raw_chat", "full_chat", "spool_ref",
    "auth", "authorization", "runner", "process",
    "worktree_common_dir", "handoff_prepare_id",
})
_PRIVATE_PARTS = {
    "credential", "credentials", "token", "tokens", "password", "secret", "secrets", "keychain", "pem",
    "lease", "leases", "pid", "pgid",
}
_SECRET_TEXT = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    rb"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|"
    rb"sk-(?:proj-)?[A-Za-z0-9_-]{16,}|AKIA[A-Z0-9]{16})\b"
)
_CHECKPOINT_RANK = {
    "integration": 3, "candidate": 3, "release": 3, "baseline": 2, "task_wip": 1,
}
_OMIT = object()


def _fail(code, message, **details):
    raise DeliveryError(code, message, details=details)


def _name(value):
    return (
        isinstance(value, str) and bool(value.strip()) and not _machine_path(value)
        and not _SECRET_TEXT.search(value.encode("utf-8", errors="surrogatepass"))
        and not any(ord(character) < 32 for character in value)
    )


def _machine_path(value):
    return (
        value.startswith(("/", "~/", "~\\", "file:", "\\\\"))
        or bool(PureWindowsPath(value).drive)
    )


def _sha(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _key_name(value):
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value).lower().replace("-", "_")


def _portable(value, project_ids):
    if isinstance(value, dict):
        if "project_id" in value and value["project_id"] not in project_ids:
            return _OMIT
        result = {}
        for key, child in value.items():
            normalized = _key_name(key)
            if (not _name(key) or normalized in _UNPORTABLE
                    or normalized.startswith(("lease_", "raw_log", "process_"))
                    or normalized.endswith(("_token", "_secret", "_password"))
                    or _PRIVATE_PARTS.intersection(normalized.split("_"))
                    or normalized in {"api_key", "private_key", "access_key", "bearer"}):
                continue
            cleaned = _portable(child, project_ids)
            if cleaned is not _OMIT:
                result[key] = cleaned
        return result
    if isinstance(value, list):
        result = []
        for child in value:
            cleaned = _portable(child, project_ids)
            if cleaned is not _OMIT:
                result.append(cleaned)
        return result
    if isinstance(value, str):
        if _machine_path(value) or _SECRET_TEXT.search(value.encode("utf-8", errors="surrogatepass")):
            return _OMIT
        if value.startswith(("https://", "http://")) and not any(ch.isspace() for ch in value):
            try:
                url = urlsplit(value)
                if url.username is not None or url.password is not None:
                    return _OMIT
            except ValueError:
                return _OMIT
            return urlunsplit((url.scheme, url.netloc, url.path, "", ""))
    return value


@contextmanager
def _transaction(db, *, write=False):
    if db.in_transaction:
        _fail("RECOVERY_TRANSACTION_ACTIVE", "Handoff operations require their own database transaction")
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _project_rows(store, project_id):
    return [
        {
            "kind": row["kind"], "id": row["id"], "revision": row["revision"],
            "data": json.loads(row["data"]),
        }
        for row in store.db.execute(
            "SELECT kind,id,revision,data FROM records WHERE scope=? ORDER BY rowid", (project_id,),
        )
    ]


def _lineage(project_id, handoff):
    previous = handoff.get("project_lineage")
    if previous is None:
        previous = [handoff["source_project_id"]] if handoff.get("source_project_id") else []
    return list(dict.fromkeys([*previous, project_id]))


def _cipher(key):
    if not isinstance(key, bytes) or len(key) != 32:
        _fail("RECOVERY_KEY_INVALID", "Provide a 32-byte handoff encryption key")
    return AESGCM(key)


def _check_scope(project_id):
    if not _name(project_id) or project_id == "authority":
        _fail("RECOVERY_SCOPE_INVALID", "Provide an explicit project namespace")


def require_unused_namespace(store, project_id):
    existing = store.db.execute(
        "SELECT 1 FROM records WHERE scope=? UNION SELECT 1 FROM outbox WHERE scope=? "
        "UNION SELECT 1 FROM events WHERE scope=? LIMIT 1",
        (project_id, project_id, project_id),
    ).fetchone()
    if existing:
        _fail("RECOVERY_NAMESPACE_EXISTS", "Use an unused target project namespace")


def _reference(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return (value.get("digest") or value.get("ref") or value.get("object_ref")
                or value.get("sha") or value.get("sha256"))
    return None


def _children(value):
    if isinstance(value, dict):
        reference = _reference(value)
        if reference:
            yield reference
        else:
            for child in value.values():
                yield from _children(child)
    elif isinstance(value, list):
        for child in value:
            yield from _children(child)
    else:
        yield value


def _baseline_refs(manifest):
    baselines = manifest.get("baselines", {})
    if isinstance(baselines, dict):
        for key, ref in baselines.items():
            if key.endswith(("_ref", "_digest", "_snapshot")) or key in {
                "requirements", "specs", "contracts", "rules", "oracle", "baseline",
            }:
                yield from _children(ref)
    else:
        yield from _children(baselines)


def _manifest(store, project_id, key, data):
    if "manifest" in data:
        manifest = data["manifest"]
        if data.get("portable_manifest_digest") != digest(manifest):
            _fail("RECOVERY_CHECKPOINT_CORRUPT", "Portable checkpoint manifest does not match its digest")
        return manifest
    if isinstance(data.get("type"), str):
        manifest = {field: value for field, value in data.items() if field not in {"manifest_digest", "revision"}}
        if data.get("manifest_digest") and data["manifest_digest"] != digest(manifest):
            _fail("RECOVERY_CHECKPOINT_CORRUPT", "Checkpoint manifest does not match its digest")
        return manifest
    # The original Controller stores baseline snapshots as objects keyed by their byte digest.
    try:
        raw = json.loads(store.object_get(project_id, key))
        project = raw["project"]
        objects = raw["object_refs"]
        tasks = raw["tasks"]
    except (ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, DeliveryError):
            raise
        _fail("RECOVERY_CHECKPOINT_CORRUPT", "Legacy checkpoint object is unreadable")
    if project.get("project_id") != project_id or objects != data.get("object_refs"):
        _fail("RECOVERY_CHECKPOINT_CORRUPT", "Legacy checkpoint scope or object references are inconsistent")
    if not isinstance(tasks, list) or not project.get("baseline_ref"):
        _fail("RECOVERY_CHECKPOINT_CORRUPT", "Legacy checkpoint is missing its baseline or tasks")
    return {
        "checkpoint_id": key, "type": "baseline", "durability": raw.get("durability", "LOCAL_ONLY"),
        "project_id": project_id, "created_at": raw.get("created_at"), "verified": True,
        "baselines": {"baseline_ref": project["baseline_ref"]},
        "object_refs": objects, "task_frontier": tasks,
    }


def _record_object_refs(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in _OBJECT_FIELDS and _sha(child):
                yield child, _OBJECT_FIELDS[key]
            elif key == "required_object_refs" and isinstance(child, list):
                for item in child:
                    reference = _reference(item)
                    if _sha(reference):
                        kind = item.get("kind") if isinstance(item, dict) else None
                        yield reference, kind if isinstance(kind, str) and kind in _OBJECT_KINDS else "artifact"
            elif key in {"object_refs", "required_private_inputs", "evidence_refs"} and isinstance(child, list):
                for item in child:
                    if (isinstance(item, dict) and isinstance(item.get("kind"), str)
                            and item["kind"] in _OBJECT_KINDS and _sha(_reference(item))):
                        yield _reference(item), item["kind"]
            else:
                yield from _record_object_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from _record_object_refs(child)


def _portable_object(project_ids, data, kind):
    if _SECRET_TEXT.search(data):
        return False
    try:
        content = json.loads(data)
    except (UnicodeError, ValueError, RecursionError):
        return kind not in {RULES_SNAPSHOT_KIND, "pr_sync_history"}
    if kind == RULES_SNAPSHOT_KIND:
        try:
            metadata = rules_snapshot_metadata(content)
            return (metadata is not None and _portable(metadata, project_ids) == metadata
                    and not any(_SECRET_TEXT.search(rule["content"].encode())
                                for rule in content["role_rules"] + content["applicable_instructions"]))
        except UnicodeError:
            return False
    if kind == "pr_sync_history" and not isinstance(content, dict):
        return False
    if kind == "evidence" and isinstance(content, dict):
        lv_meta = local_verification_evidence_metadata(content)
        if lv_meta is not None:
            return _portable(lv_meta, project_ids) == lv_meta
    # Content-addressed objects cannot be rewritten with their original hash.
    return _portable(content, project_ids) == content


def _typed_output_refs(data, kind):
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        return [] if kind == "git_output_receipt" else None
    if kind == "git_output_receipt":
        if (not isinstance(value, dict) or value.get("schema_version") != 1
                or value.get("kind") != "git_commit" or not isinstance(value.get("objects"), list)):
            return []
        objects = value["objects"]
        if not objects or not all(
            isinstance(item, dict) and item.get("kind") == "patch" and _sha(_reference(item)) for item in objects
        ):
            return []
        return [(_reference(item), "patch") for item in objects]
    if not isinstance(value, dict) or "outputs" not in value:
        return None
    outputs = value["outputs"]
    if not isinstance(outputs, list):
        return []
    refs = []
    for item in outputs:
        if not isinstance(item, dict) or item.get("kind") != "object" or not _sha(_reference(item)):
            return []
        refs.append((_reference(item), "git_output_receipt" if item.get("source_kind") == "git_commit" else "artifact"))
        required = item.get("required_object_refs", [])
        if not isinstance(required, list) or not all(map(_sha, required)):
            return []
        refs.extend((ref, "artifact") for ref in required)
    return refs


def _delivery_objects(kind, value):
    if kind == "project_policy" or kind == "decision" and value.get("kind") in {"project_policy", "stage_create", "verification_retry"}:
        for field in ("configuration_input_ref", "source_ref"):
            if _sha(value.get(field)):
                yield value[field], "evidence"
        return
    if kind == "candidate":
        files = value.get("artifacts", [])
        manifest = (value.get("build") or {}).get("input_manifest")
        if _sha(manifest):
            yield manifest, "input_manifest"
    elif kind == "artifact":
        files = value.get("files", {}).values()
    else:
        return
    for file in files:
        if isinstance(file, dict) and _sha(file.get("object_ref")) and file["object_ref"] == file.get("sha256"):
            yield file["object_ref"], "artifact"


def _project_operations(store, project_id, project_ids):
    operations = []
    for row in store.db.execute("SELECT id,kind,status,data FROM outbox WHERE scope=? ORDER BY rowid", (project_id,)):
        if row["kind"].partition(".")[0] not in _REMOTE_OPERATION_KINDS:
            continue
        item = _portable(dict(row, data=json.loads(row["data"])), project_ids)
        if item is not _OMIT:
            operations.append(item)
    return operations


def _portable_record(store, project_id, kind, identifier, value, project_ids, missing):
    if kind == "checkpoint":
        try:
            manifest = _portable(_manifest(store, project_id, identifier, value), project_ids)
        except DeliveryError as exc:
            missing.append({"checkpoint_id": identifier, "reason": exc.code})
            return _OMIT
        if manifest is _OMIT:
            missing.append({"checkpoint_id": identifier, "reason": "CHECKPOINT_SCOPE_MISMATCH"})
            return _OMIT
        value = {"checkpoint_id": identifier, "object_refs": manifest.get("object_refs", []),
                 "manifest": manifest, "portable_manifest_digest": digest(manifest)}
    elif (kind == "local_verification" and isinstance(value, dict)
          and isinstance(value.get("command"), list) and value["command"][1:4] == ["-m", "pytest", "-q"]):
        value = {**value, "command": ["python", *value["command"][1:]]}
    cleaned = _portable(value, project_ids)
    if cleaned is not _OMIT and kind in {"approval", "acceptance"}:
        cleaned["requires_reconfirmation"] = True
    return cleaned


def _portable_archive(store, project_id, value, project_ids, missing):
    kind, identifier, data = (value[key] for key in ("record_kind", "record_id", "record_data"))
    if kind not in _ARCHIVED_KINDS or not _name(identifier):
        return _OMIT
    if kind == "attempt":
        data = {key: data[key] for key in _HISTORICAL_ATTEMPT if key in data}
    if kind == "outbox":
        if data["status"] not in {"CONFIRMED", "SUCCEEDED", "REJECTED"}:
            return _OMIT
        data = {key: data[key] for key in ("operation_id", "kind", "status")}
    cleaned = _portable_record(store, project_id, kind, identifier, data, project_ids, missing)
    return _OMIT if cleaned is _OMIT else {**value, "record_data": cleaned}


def _validate_stage_history(records):
    stages_by_id = {row["id"]: row["data"] for row in records if row["kind"] == stages.STAGE}
    for identifier, stage in stages_by_id.items():
        project = stage.get("project")
        if (stage.get("run_id") != identifier or not isinstance(project, dict)
                or project.get("run_id") != identifier or project.get("state") not in stages._TERMINAL):
            _fail("RECOVERY_BUNDLE_INVALID", "An archived stage is missing its terminal run identity")
    for row in records:
        kind, value = row["kind"], row["data"]
        if kind == "project" and "previous_run_id" in value:
            predecessor, current = value["previous_run_id"], value.get("run_id")
            if not _name(predecessor) or predecessor not in stages_by_id or not _name(current) or current in stages_by_id:
                _fail("RECOVERY_BUNDLE_INVALID", "The current stage is missing its predecessor binding")
        if kind != stages.ARCHIVE:
            continue
        identifier, record_kind, key = (value.get(field) for field in ("run_id", "record_kind", "record_id"))
        record = value.get("record_data")
        revision = value.get("record_revision")
        if (not all(_name(item) for item in (identifier, record_kind, key)) or identifier not in stages_by_id
                or record_kind not in _ARCHIVED_KINDS or row["id"] != stages._archive_key(identifier, record_kind, key)
                or type(revision) is not int or revision < 1 or not isinstance(record, dict)):
            _fail("RECOVERY_BUNDLE_INVALID", "A historical record is missing its archived run binding")
        if record_kind == "checkpoint" and (not isinstance(record.get("manifest"), dict)
                or digest(record["manifest"]) != record.get("portable_manifest_digest")):
            _fail("RECOVERY_BUNDLE_CORRUPT", "An archived checkpoint manifest digest differs", checkpoint_id=key)
        if record_kind == "attempt" and (record.get("terminal_confirmed") is not True or stages.attempt_open(record)):
            _fail("RECOVERY_BUNDLE_INVALID", "An archived stage cannot carry an open attempt")


def _export_snapshot(store, project_id):
    rows = _project_rows(store, project_id)
    if not any(row["kind"] == "project" and row["id"] == project_id for row in rows):
        _fail("NOT_FOUND", "Project was not found")
    handoff = next((row["data"] for row in rows if row["kind"] == "handoff"), {})
    project_ids = _lineage(project_id, handoff)
    portable_rows = []
    quarantine = {item["attempt_id"]: item for item in handoff.get("quarantined_attempts", [])}
    missing = []
    objects = {}
    refs = {}
    for row in rows:
        kind, identifier, value = row["kind"], row["id"], row["data"]
        if not _name(identifier):
            continue
        if kind == "attempt":
            if stages.attempt_open(value):
                quarantine[identifier] = {"attempt_id": identifier, "task_id": value.get("task_id"),
                                          "reason": "OLD_EXECUTION_UNVERIFIED"}
                continue
            value = {key: value[key] for key in _HISTORICAL_ATTEMPT if key in value}
            kind = "historical_attempt"
        if kind not in _PORTABLE_KINDS:
            continue
        if kind == stages.ARCHIVE:
            cleaned = _portable_archive(store, project_id, value, project_ids, missing)
        else:
            cleaned = _portable_record(store, project_id, kind, identifier, value, project_ids, missing)
        if cleaned is _OMIT:
            continue
        portable_rows.append({**row, "kind": kind, "data": cleaned})
        delivery_kind, delivery_data = ((cleaned["record_kind"], cleaned["record_data"])
                                        if kind == stages.ARCHIVE else (kind, cleaned))
        for ref, ref_kind in (*_record_object_refs(cleaned), *_delivery_objects(delivery_kind, delivery_data)):
            if ref not in refs or ref_kind in {"output_manifest", "git_output_receipt", "pr_sync_history", RULES_SNAPSHOT_KIND}:
                refs[ref] = ref_kind
    pending = deque(refs)
    while pending:
        ref = pending.popleft()
        ref_kind = refs[ref]
        try:
            raw = store.object_get(project_id, ref)
        except DeliveryError as exc:
            missing.append({"ref": ref, "kind": ref_kind, "reason": exc.code})
            continue
        if not _portable_object(project_ids, raw, ref_kind):
            missing.append({"ref": ref, "kind": ref_kind, "reason": "NONPORTABLE_OBJECT"})
            continue
        objects[ref] = {"kind": ref_kind, "data": b64encode(raw).decode("ascii")}
        if ref_kind == "pr_sync_history":
            for evidence_ref, evidence_kind in _record_object_refs(json.loads(raw)):
                if evidence_ref not in refs or (evidence_kind == "pr_sync_history" and refs[evidence_ref] != evidence_kind):
                    refs[evidence_ref] = evidence_kind
                    pending.append(evidence_ref)
        elif ref_kind in {"output_manifest", "git_output_receipt"}:
            for output_ref, output_kind in _typed_output_refs(raw, ref_kind) or []:
                if output_ref not in refs or (output_kind == "git_output_receipt" and refs[output_ref] != output_kind):
                    refs[output_ref] = output_kind
                    pending.append(output_ref)
    for row in portable_rows:
        original = row["data"]
        kind = row["kind"]
        if kind == stages.ARCHIVE:
            kind, original = original["record_kind"], original["record_data"]
        if kind == "checkpoint":
            for ref in original["manifest"].get("object_refs", []):
                key = _reference(ref)
                if key and key not in refs:
                    missing.append({"checkpoint_id": original["checkpoint_id"], "ref": key, "reason": "OBJECT_PROVENANCE_REQUIRED"})
    known_missing = {digest(item) for item in missing}
    for item in handoff.get("missing_inputs", []):
        ref = item.get("ref")
        if (not _sha(ref) or ref not in objects) and digest(item) not in known_missing:
            missing.append(item)
            known_missing.add(digest(item))
    operations = {
        operation["id"]: operation for operation in [
            *handoff.get("operations", []), *_project_operations(store, project_id, project_ids),
        ]
    }
    return {
        "schema_version": _FORMAT_VERSION, "source_project_id": project_id, "project_lineage": project_ids,
        "records": portable_rows, "objects": objects, "operations": list(operations.values()),
        "quarantined_attempts": _portable(list(quarantine.values()), project_ids), "missing_inputs": missing,
    }


def export_project(store, project_id, destination, *, key, prepare_id=None):
    """Write an AES-256-GCM handoff using a fixed read snapshot and no-overwrite commit."""
    _check_scope(project_id)
    cipher = _cipher(key)
    destination = Path(destination).expanduser()
    from .planned_handoff import bind_export, export_fence, sign_export

    with _transaction(store.db):
        record = export_fence(store, project_id, prepare_id) if prepare_id is not None else None
        receipt = record["receipt"] if record else {}
        portable = "proof_version" in receipt
        frozen_digest = record["snapshot_digest"] if portable else None
        if frozen_digest:
            payload = json.loads(store.object_get(project_id, frozen_digest))
        else:
            payload = _export_snapshot(store, project_id)
            if record:
                payload["prepared_handoff"] = receipt

    snapshot_digest = digest(payload)
    if portable and not frozen_digest:
        store.object_put(project_id, canonical(payload))
    if record:
        with _transaction(store.db, write=True):
            bind_export(store, project_id, prepare_id, snapshot_digest)
    envelope = {**payload, "snapshot_digest": snapshot_digest}
    if portable:
        envelope["prepared_handoff_signature"] = sign_export(store, receipt, snapshot_digest)
    nonce = os.urandom(_NONCE_BYTES)
    cleartext = canonical(envelope).encode("utf-8")
    bundle = _MAGIC + nonce + cipher.encrypt(nonce, cleartext, _MAGIC)
    try:
        with TemporaryDirectory(prefix=".coco-handoff-", dir=destination.parent) as temp:
            staged = Path(temp) / "bundle"
            descriptor = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(bundle)
                output.flush()
                os.fsync(output.fileno())
            os.link(staged, destination)
            if os.name == "posix":
                parent = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
    except FileExistsError:
        _fail("RECOVERY_DESTINATION_EXISTS", "Handoff destination already exists")
    return {
        "project_id": project_id, "bundle_digest": sha256(bundle).hexdigest(),
        "snapshot_digest": snapshot_digest, "record_count": len(payload["records"]),
        "object_count": len(payload["objects"]), "missing_inputs": payload["missing_inputs"],
    }


def _unseal(source, cipher):
    bundle = Path(source).expanduser().read_bytes()
    start = len(_MAGIC)
    if not bundle.startswith(_MAGIC) or len(bundle) <= start + _NONCE_BYTES:
        _fail("RECOVERY_BUNDLE_UNSUPPORTED", "This is not a supported CoCo handoff file")
    nonce, ciphertext = bundle[start:start + _NONCE_BYTES], bundle[start + _NONCE_BYTES:]
    try:
        payload = json.loads(cipher.decrypt(nonce, ciphertext, _MAGIC))
    except InvalidTag:
        _fail("RECOVERY_AUTHENTICATION_FAILED", "Handoff authentication failed")
    except (ValueError, UnicodeError, RecursionError):
        _fail("RECOVERY_BUNDLE_INVALID", "Handoff contains an invalid snapshot")
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int:
        _fail("RECOVERY_BUNDLE_INVALID", "Handoff snapshot is malformed")
    if payload["schema_version"] != _FORMAT_VERSION:
        _fail("RECOVERY_BUNDLE_UNSUPPORTED", "Unsupported handoff schema")
    declared_digest = payload.pop("snapshot_digest", None)
    signature = payload.pop("prepared_handoff_signature", None)
    if digest(payload) != declared_digest:
        _fail("RECOVERY_BUNDLE_CORRUPT", "Handoff snapshot digest does not match")
    return payload, declared_digest, sha256(bundle).hexdigest(), signature


def _validated_content(payload):
    source_project = payload.get("source_project_id")
    _check_scope(source_project)
    project_ids = payload.get("project_lineage", [source_project])
    if (
        not isinstance(project_ids, list) or source_project not in project_ids
        or not all(_name(item) and item != "authority" for item in project_ids)
        or len(set(project_ids)) != len(project_ids)
    ):
        _fail("RECOVERY_BUNDLE_INVALID", "Handoff project lineage is malformed")
    records = payload.get("records")
    packed = payload.get("objects")
    if not isinstance(records, list) or not isinstance(packed, dict):
        _fail("RECOVERY_BUNDLE_INVALID", "Handoff records and objects are required")
    seen = set()
    for row in records:
        if (
            not isinstance(row, dict) or set(row) != {"kind", "id", "revision", "data"}
            or not isinstance(row["kind"], str) or row["kind"] not in _PORTABLE_KINDS or not _name(row["id"])
            or type(row["revision"]) is not int or row["revision"] < 1
            or not isinstance(row["data"], dict) or _portable(row["data"], project_ids) != row["data"]
        ):
            _fail("RECOVERY_BUNDLE_INVALID", "Handoff contains a nonportable record")
        key = (row["kind"], row["id"])
        if key in seen:
            _fail("RECOVERY_BUNDLE_INVALID", "Handoff contains duplicate record identities")
        seen.add(key)
        if row["kind"] == "checkpoint":
            value = row["data"]
            if not isinstance(value.get("manifest"), dict) or digest(value["manifest"]) != value.get("portable_manifest_digest"):
                _fail("RECOVERY_BUNDLE_CORRUPT", "Handoff checkpoint manifest digest differs", checkpoint_id=row["id"])
    if {key for key in seen if key[0] == "project"} != {("project", source_project)}:
        _fail("RECOVERY_BUNDLE_INVALID", "Handoff must contain exactly its declared project")
    _validate_stage_history(records)
    history = {}
    for field in ("operations", "quarantined_attempts", "missing_inputs"):
        value = payload.get(field)
        if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
            _fail("RECOVERY_BUNDLE_INVALID", "Handoff history is malformed", field=field)
        if _portable(value, project_ids) != value:
            _fail("RECOVERY_BUNDLE_INVALID", "Handoff contains nonportable history", field=field)
        history[field] = value
    objects = {}
    for ref, item in packed.items():
        if (not _sha(ref) or not isinstance(item, dict) or not isinstance(item.get("kind"), str)
                or item["kind"] not in _OBJECT_KINDS
                or not isinstance(item.get("data"), str)):
            _fail("RECOVERY_BUNDLE_INVALID", "Handoff contains an invalid object manifest")
        try:
            raw = b64decode(item["data"], validate=True)
        except (ValueError, Base64Error):
            _fail("RECOVERY_BUNDLE_CORRUPT", "Handoff object cannot be decoded", ref=ref)
        if sha256(raw).hexdigest() != ref or not _portable_object(project_ids, raw, item["kind"]):
            _fail("RECOVERY_BUNDLE_CORRUPT", "Handoff object failed verification", ref=ref)
        objects[ref] = raw
    return records, objects, history, project_ids


@contextmanager
def _import_validation():
    """Mark only rejections from checks performed before the import writes."""
    try:
        yield
    except DeliveryError as error:
        raise DeliveryError(error.code, str(error), details={**error.details, "operation_status": "REJECTED"}) from None


def import_project(store, source, project_id, *, key):
    """Restore a validated snapshot to an absent project namespace in read-only mode."""
    with _import_validation():
        _check_scope(project_id)
        payload, snapshot_digest, bundle_digest, signature = _unseal(source, _cipher(key))
        records, objects, history, project_ids = _validated_content(payload)
        source_project = payload["source_project_id"]
        prepare = payload.get("prepared_handoff")
        proof = {}
        if prepare is not None:
            from .planned_handoff import validate_import_receipt, verify_portable_source
            validate_import_receipt(prepare, source_project, project_id)
            if "proof_version" in prepare:
                verify_portable_source(store, prepare, snapshot_digest, signature)
                proof["prepared_handoff_signature"] = signature
        if signature is not None and not proof:
            _fail("RECOVERY_BUNDLE_INVALID", "A portable signature requires a portable handoff receipt")
        versioned_state = any(row["kind"] in {"project_policy", "project_profile", "candidate_policy_stale",
                                             stages.STAGE, stages.ARCHIVE, stages.RECEIPT} for row in records)
        if versioned_state:
            require_unused_namespace(store, project_id)
            database_upgrade = store.prepare_versioned_project_state()
    with _transaction(store.db, write=True):
        with _import_validation():
            require_unused_namespace(store, project_id)
            if versioned_state:
                store.enable_versioned_project_state(database_upgrade, command="handoff.import",
                                                     scope_id=project_id, operation_id=snapshot_digest)
        for ref, raw in objects.items():
            store.object_put(project_id, raw)
            store.object_get(project_id, ref)
        for row in records:
            kind, identifier, data = row["kind"], row["id"], row["data"]
            if kind == "project":
                identifier = project_id
                data = {
                    **data, "project_id": project_id, "workspace": None,
                    "state": data.get("state", "DRAFT"),
                    "workspace_binding_required": True, "authority_status": "RECOVERY_READ_ONLY",
                    "control_status": "RECOVERY_READ_ONLY", "epoch": 0,
                }
            if kind in {"approval", "acceptance"}:
                data = {**data, "requires_reconfirmation": True}
            store.db.execute("INSERT INTO records VALUES(?,?,?,?,?)",
                             (project_id, kind, identifier, row["revision"], canonical(data)))
        store.put(
            project_id, "handoff", "import",
            {**history, "source_project_id": source_project, "project_lineage": project_ids,
             "prepared_handoff": prepare, **proof,
             "bundle_digest": bundle_digest,
             "snapshot_digest": snapshot_digest, "authority_status": "RECOVERY_READ_ONLY"},
            None,
        )
    return {
        "project_id": project_id, "source_project_id": source_project,
        "bundle_digest": bundle_digest, "snapshot_digest": snapshot_digest,
        "record_count": len(records), "object_count": len(objects),
        "workspace_binding_required": True, "authority_status": "RECOVERY_READ_ONLY",
        "missing_inputs": history["missing_inputs"],
        "quarantined_attempts": [entry["attempt_id"] for entry in history["quarantined_attempts"]],
    }


def _available(store, project_id, ref, remote, *, local_only=False):
    if not _name(ref):
        return False
    if not local_only and ref in remote:
        return True
    if _sha(ref):
        try:
            store.object_get(project_id, ref)
            return True
        except DeliveryError:
            return False
    return False


def _frontier(value):
    if isinstance(value, dict):
        return {
            key: {**item, "task_id": key}
            for key, item in value.items() if _name(key) and isinstance(item, dict)
        }
    if isinstance(value, list):
        tasks = {}
        for item in value:
            if isinstance(item, dict) and _name(item.get("task_id")):
                tasks[item["task_id"]] = item
            elif _name(item):
                tasks[item] = {"task_id": item}
        return tasks
    return {}


def _evidence_values(task):
    refs = [_reference(item) for item in task.get("evidence_refs", [])]
    refs.extend(task.get(field) for field in ("completion_review_ref", "review_ref") if task.get(field))
    return refs


def _outputs_ready(task, available, get_object):
    reference = _reference(task.get("verified_output_ref"))
    required = task.get("required_object_refs", [])
    if not isinstance(required, list) or not (reference or required):
        return False
    refs = [_reference(ref) for ref in required]
    if reference:
        refs.append(reference)
        if _sha(reference):
            try:
                outputs = _typed_output_refs(get_object(reference), "output_manifest")
            except DeliveryError:
                return False
            if outputs == []:
                return False
            if outputs is not None:
                for ref, kind in outputs:
                    refs.append(ref)
                    if kind == "git_output_receipt":
                        try:
                            children = _typed_output_refs(get_object(ref), kind)
                        except DeliveryError:
                            return False
                        if not children:
                            return False
                        if not all(available(child, local_only=True) for child, _ in children):
                            return False
    return all(available(ref) for ref in refs)


def _checkpoint_type(checkpoint):
    value = checkpoint.get("type")
    return value.lower().replace("-", "_") if isinstance(value, str) else ""


def _rules_ready(task, latest, get_object):
    reference = task.get("rules_snapshot_ref")
    if not _sha(reference) or latest.get("rules_snapshot_ref", reference) != reference:
        return False
    try:
        snapshot = json.loads(get_object(reference))
        return (rules_snapshot_metadata(snapshot) is not None
                and all(snapshot[key] == value for key, value in rules_snapshot_binding(task).items()))
    except (ValueError, UnicodeError, RecursionError):
        return False


def _task_plan(snapshot, current, available, get_object):
    frontier = _frontier(snapshot.get("task_frontier")) if snapshot else {}
    keep = set()
    reasons = {}
    awaiting = {}
    missing = []
    for task_id, task in frontier.items():
        latest = current.get(task_id, {})
        if latest.get("policy_revalidation"):
            reasons[task_id] = "TASK_POLICY_REVALIDATION_REQUIRED"
            continue
        if latest and any(
            task.get(field) != latest.get(field) for field in ("task_revision", "baseline_ref", "brief_digest")
        ):
            reasons[task_id] = "TASK_INPUTS_CHANGED"
            continue
        if task.get("state") != "DONE":
            reasons[task_id] = "TASK_NOT_VERIFIED"
            continue
        baseline = task.get("baseline_ref")
        if not _sha(baseline) or not available(baseline, local_only=True):
            reasons[task_id] = "TASK_BASELINE_UNAVAILABLE"
            missing.append({
                "checkpoint_id": snapshot["checkpoint_id"], "task_id": task_id,
                "ref": baseline, "reason": "TASK_BASELINE_UNAVAILABLE",
            })
            continue
        evidence = _evidence_values(task)
        if not evidence or not all(available(ref) for ref in evidence):
            reasons[task_id] = "TASK_EVIDENCE_MISSING"
            continue
        if not _outputs_ready(task, available, get_object):
            reasons[task_id] = "TASK_OUTPUTS_UNAVAILABLE"
            continue
        if not _rules_ready(task, latest, get_object):
            reasons[task_id] = "TASK_RULES_UNAVAILABLE"
            missing.append({"checkpoint_id": snapshot["checkpoint_id"], "task_id": task_id,
                            "ref": task.get("rules_snapshot_ref"), "reason": "TASK_RULES_UNAVAILABLE"})
            continue
        awaiting[task_id] = set(task.get("dependencies", []))
    while ready := {
        task_id for task_id, dependencies in awaiting.items()
        if dependencies <= keep and all(dependency_satisfied(frontier[dep], frontier[task_id]) for dep in dependencies)
    }:
        keep.update(ready)
        for task_id in ready:
            del awaiting[task_id]
    reasons.update({task_id: "TASK_DEPENDENCY_UNAVAILABLE" for task_id in awaiting})
    for task_id in (current.keys() | frontier.keys()) - keep:
        reasons.setdefault(task_id, "OUTSIDE_SELECTED_CHECKPOINT")
    return sorted(keep), {task_id: reasons[task_id] for task_id in sorted(reasons)}, missing


def _checkpoint_missing(checkpoint, checkpoints, available, visiting, cache):
    key = checkpoint["checkpoint_id"]
    if key in cache:
        return cache[key]
    if key in visiting:
        return [{"checkpoint_id": key, "ref": key, "reason": "CHECKPOINT_DEPENDENCY_CYCLE"}]
    missing = []
    checkpoint_type = _checkpoint_type(checkpoint)
    if checkpoint.get("verified") is not True or checkpoint_type not in _CHECKPOINT_RANK:
        missing.append({"checkpoint_id": key, "reason": "CHECKPOINT_NOT_VERIFIED"})
    baselines = list(_baseline_refs(checkpoint))
    if checkpoint_type != "task_wip" and not baselines:
        missing.append({"checkpoint_id": key, "reason": "CHECKPOINT_BASELINE_MISSING"})
    for ref in baselines:
        if not available(_reference(ref)):
            missing.append({"checkpoint_id": key, "ref": _reference(ref), "reason": "BASELINE_UNAVAILABLE"})
    task_rules = {task["rules_snapshot_ref"] for task in _frontier(checkpoint.get("task_frontier")).values()
                  if _sha(task.get("rules_snapshot_ref"))}
    for field in _CHECKPOINT_REFS:
        for item in checkpoint.get(field, []):
            ref = _reference(item)
            if field == "object_refs" and isinstance(item, dict) and item.get("kind") == RULES_SNAPSHOT_KIND and ref in task_rules:
                continue  # Missing rules invalidate the specific task and its dependents.
            if not available(ref, local_only=field == "required_private_inputs"):
                missing.append({"checkpoint_id": key, "ref": ref, "reason": "CHECKPOINT_INPUT_UNAVAILABLE",
                                "field": field})
    for parent in checkpoint.get("checkpoint_dependencies", []):
        dependency = checkpoints.get(parent)
        if dependency is None:
            missing.append({"checkpoint_id": key, "ref": parent, "reason": "CHECKPOINT_DEPENDENCY_UNAVAILABLE"})
        elif _checkpoint_missing(dependency, checkpoints, available, visiting | {key}, cache):
            missing.append({"checkpoint_id": key, "ref": parent, "reason": "CHECKPOINT_DEPENDENCY_NOT_CLOSED"})
    cache[key] = missing
    return missing


def plan_recovery(store, project_id, *, remote_facts=(), remote_checkpoints=()):
    """Find a dependency-closed frontier while leaving scheduling and remote writes disabled."""
    _check_scope(project_id)
    with _transaction(store.db):
        rows = _project_rows(store, project_id)
        project = next((row["data"] for row in rows if row["kind"] == "project" and row["id"] == project_id), {})
        current_run = stages.run_id(project)
        handoff = next((row["data"] for row in rows if row["kind"] == "handoff"), {})
        project_ids = _lineage(project_id, handoff)
        current = {row["id"]: row["data"] for row in rows if row["kind"] == "task"}
        history = [
            row["data"] for row in rows if row["kind"] in _REMOTE_KINDS
        ]
        missing = list(handoff.get("missing_inputs", []))
        checkpoints = {}
        for row in rows:
            if row["kind"] != "checkpoint":
                continue
            try:
                manifest = _manifest(store, project_id, row["id"], row["data"])
            except DeliveryError as exc:
                missing.append({"checkpoint_id": row["id"], "reason": exc.code})
                continue
            if (manifest.get("checkpoint_id") != row["id"] or manifest.get("project_id") not in project_ids
                    or stages.run_id(manifest) != current_run):
                missing.append({"checkpoint_id": row["id"], "reason": "CHECKPOINT_SCOPE_MISMATCH"})
                continue
            checkpoints[row["id"]] = manifest
        for checkpoint in remote_checkpoints:
            if (isinstance(checkpoint, dict) and _name(checkpoint.get("checkpoint_id"))
                    and stages.run_id(checkpoint) == current_run):
                canonical_checkpoint = _portable(checkpoint, project_ids)
                if canonical_checkpoint is not _OMIT:
                    checkpoints.setdefault(checkpoint["checkpoint_id"], canonical_checkpoint)
        facts = []
        for fact in [*history, *remote_facts]:
            if not isinstance(fact, dict):
                continue
            fact_scope = fact.get("project_id", project_id)
            if fact_scope in project_ids:
                cleaned = _portable(fact, project_ids)
                if cleaned is not _OMIT:
                    facts.append(cleaned)
        verified = {
            ref for fact in facts if fact.get("verified") is True
            for ref in (_reference(fact), fact.get("id")) if _name(ref)
        }

        def available(ref, *, local_only=False):
            return _available(store, project_id, ref, verified, local_only=local_only)

        selected = None
        cache = {}
        ranked = sorted(
            reversed(tuple(checkpoints.values())), key=lambda point: _CHECKPOINT_RANK.get(_checkpoint_type(point), 0),
            reverse=True,
        )
        for checkpoint in ranked:
            issues = _checkpoint_missing(checkpoint, checkpoints, available, set(), cache)
            if issues:
                missing.extend(issues)
            elif selected is None:
                selected = checkpoint
        keep, rebuild, missing_task_inputs = _task_plan(
            selected, current, available, lambda ref: store.object_get(project_id, ref),
        )
        missing.extend(missing_task_inputs)
        quarantine = {
            row["id"] for row in rows if row["kind"] == "attempt"
            and stages.attempt_open(row["data"])
        }
        quarantine.update(item["attempt_id"] for item in handoff.get("quarantined_attempts", []))
        operations = {
            item["id"]: item for item in [
                *handoff.get("operations", []), *_project_operations(store, project_id, project_ids),
            ]
        }
        blockers = [item for item in operations.values() if item["status"] not in {"CONFIRMED", "SUCCEEDED", "REJECTED"}]
        github_only = handoff.get("mode") == "GITHUB_ONLY"
        actions = ["VERIFY_OLD_WRITER_ISOLATION", "RECONCILE_REMOTE_FACTS", "BIND_CLEAN_WORKSPACE"]
        if github_only:
            actions.append("REESTABLISH_APPROVED_REQUIREMENTS_AND_ORACLE")
        return {
            "project_id": project_id, "selected_checkpoint": selected["checkpoint_id"] if selected else None,
            "keep_tasks": keep, "rebuild_tasks": list(rebuild), "rebuild_reasons": rebuild,
            "quarantined_attempts": sorted(quarantine), "missing_inputs": missing, "remote_facts": facts,
            "remote_operations": list(operations.values()), "remote_operations_to_reconcile": blockers,
            "required_reauth": ["RECONCILE_REMOTE_AUTHORITY", "BIND_LOCAL_WORKSPACE", "REBUILD_RESOURCE_OBSERVATIONS"],
            "authority_status": "RECOVERY_READ_ONLY", "estimated_rework": None if github_only and not selected else len(rebuild),
            "next_actions": actions, "permission_boundary": permission_view(project)["permission_boundary"],
        }
