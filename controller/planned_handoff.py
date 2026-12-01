"""Cooperative same-device handoff using a verified source SQLite fence."""

from contextlib import closing
import json
import os
from pathlib import Path
import stat
from uuid import UUID, uuid4

from .errors import DeliveryError, require
from .recovery import (
    _REMOTE_OPERATION_KINDS, _check_scope, _frontier, _manifest, _sha, _transaction, plan_recovery,
)
from .storage import Store, canonical, digest
from .stages import require_current_run
from .workspaces import _git_value, _repo


_RECEIPT_FIELDS = {
    "prepare_id", "source_authority_id", "source_project_id", "fenced_epoch",
    "target_authority_id", "target_project_id", "checkpoint_id", "workspace_head",
    "credential_delivery",
}
_TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"}
_RUNTIME_TASK_FIELDS = {
    "current_attempt_id", "current_chain_id", "workspace", "worktree_branch", "worktree_base_commit",
    "worktree_common_dir", "worktree_ref", "oracle_ref", "github_pr_number", "waiting_on",
    "wait_reason", "failure_class", "phase_sync",
}
_RESULT_TASK_FIELDS = {
    "completion_review_ref", "verified_output_ref", "output_manifest_ref", "required_object_refs", "result_ref", "rules_snapshot_ref",
}


def assert_authority(project, *, allow_recovery=False):
    """Allow no project mutations on the relinquished source."""
    require(project.get("authority_status") != "RELINQUISHED", "AUTHORITY_LOST",
            "This source project relinquished authority")
    if not allow_recovery:
        require(project.get("authority_status") != "RECOVERY_READ_ONLY"
                and project.get("control_status") != "RECOVERY_READ_ONLY", "AUTHORITY_LOST",
                "Imported project remains read-only until authority is re-established")


def _operator(caller):
    require(caller.role == "operator" and not getattr(caller, "delegated", False),
            "PERMISSION_REQUIRED", "An authenticated operator must authorize planned handoff")


def _positive_revision(value):
    require(type(value) is int and value > 0, "INPUT_INVALID", "Expected a positive project revision")


def _git_sha(value):
    return _sha(value) or (
        isinstance(value, str) and len(value) == 40 and all(char in "0123456789abcdef" for char in value)
    )


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _record(store, scope, kind, key):
    row = store.db.execute(
        "SELECT revision,data FROM records WHERE scope=? AND kind=? AND id=?", (scope, kind, key),
    ).fetchone()
    return {**json.loads(row["data"]), "revision": row["revision"]} if row else None


def _home_identity(store):
    path = store.root.resolve(strict=True)
    info = path.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
            "AUTHORITY_SOURCE_UNVERIFIED", "Authority storage must be a local owner-only directory")
    return {"device": info.st_dev, "inode": info.st_ino}


def _authority_record(store):
    identity = _record(store, "authority", "local_identity", "current")
    require(identity and _uuid(identity.get("authority_id")) and identity["home_identity"] == _home_identity(store),
            "AUTHORITY_SOURCE_UNVERIFIED", "Recorded authority does not belong to this private home")
    return identity


def authority_identity(store, *, register=True):
    """Return a stable public pairing identifier bound to this physical local home."""
    if not register:
        if _record(store, "authority", "local_identity", "current") is None:
            return {}
        return {"authority_id": _authority_record(store)["authority_id"]}
    with _transaction(store.db, write=True):
        identity = _record(store, "authority", "local_identity", "current")
        if identity is None:
            identity = store.put("authority", "local_identity", "current",
                                 {"authority_id": str(uuid4()), "home_identity": _home_identity(store)}, None)
        else:
            identity = _authority_record(store)
    return {"authority_id": identity["authority_id"]}


def _request(store, caller, request_id, fingerprint):
    require(isinstance(request_id, str) and bool(request_id), "INPUT_INVALID", "request_id is required")
    row = store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                           (caller.identity, request_id)).fetchone()
    if row is None:
        return None
    require(row["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different handoff input")
    return json.loads(row["response"])


def _remember(store, caller, request_id, fingerprint, result):
    store.db.execute("INSERT INTO commands VALUES(?,?,?,?)",
                     (caller.identity, request_id, fingerprint, canonical(result)))


def _closed_attempt(row):
    return row.get("terminal_confirmed") is True and row.get("state") in _TERMINAL


def _unresolved_operations(store, project_id, attempts):
    unresolved = []
    if any(item["state"] == "PREPARED" for item in store.find(project_id, "workspace_intent")):
        unresolved.append({"kind": "workspace", "status": "PREPARED"})
    for row in store.db.execute("SELECT id,kind,status FROM outbox WHERE scope=?", (project_id,)):
        kind, status = row["kind"], row["status"]
        prefix = kind.partition(".")[0]
        if kind == "launch":
            if not _closed_attempt(attempts.get(row["id"], {})):
                unresolved.append(dict(row))
        elif prefix in _REMOTE_OPERATION_KINDS and status not in {"CONFIRMED", "SUCCEEDED", "REJECTED"}:
            unresolved.append(dict(row))
    return unresolved


def project_activity(store, project_id):
    """Use the same local settlement facts for paused project transitions."""
    attempts = {row["attempt_id"]: row for row in store.find(project_id, "attempt")}
    return {
        "attempt_ids": sorted(key for key, row in attempts.items() if not _closed_attempt(row)),
        "operations": _unresolved_operations(store, project_id, attempts),
        "jobs": [
            {key: job[key] for key in ("job_id", "command", "status")}
            for job in store.find(project_id, "job") if job["status"] in {"RUNNING", "UNKNOWN"}
        ],
    }


def _workspace(project, *, clean=False):
    root, _ = _repo(project.get("workspace"))
    head = _git_value(root, "rev-parse", "--verify", "HEAD^{commit}")
    require(_git_sha(head), "WORKSPACE_CONFLICT", "Expected a complete local Git commit")
    if clean:
        require(not _git_value(root, "status", "--porcelain", "--untracked-files=all"),
                "WORKSPACE_CONFLICT", "Attach a clean target worktree for recovery")
    return head


def prepare_handoff(store, project_id, *, expected_revision, request_id, target_authority_id,
                    target_project_id, caller, selected_run=None):
    """Fence a paused, drained source and name its single intended recovery target."""
    _operator(caller)
    _check_scope(project_id)
    _check_scope(target_project_id)
    _positive_revision(expected_revision)
    local_id = authority_identity(store)["authority_id"]
    require(_uuid(target_authority_id) and target_authority_id != local_id, "AUTHORITY_TARGET_INVALID",
            "Pair with a different initialized local authority")
    fingerprint = digest({
        "command": "handoff.prepare", "project_id": project_id, "expected_revision": expected_revision,
        "target_authority_id": target_authority_id, "target_project_id": target_project_id,
        **({"run_id": selected_run} if selected_run is not None else {}),
    })
    previous = _request(store, caller, request_id, fingerprint)
    if previous:
        return previous
    original = store.get(project_id, "project", project_id)
    assert_authority(original)
    require_current_run(original, selected_run)
    require(original["revision"] == expected_revision and original["control_status"] == "PAUSED",
            "STATE_CONFLICT", "Pause the source project and supply its current revision")
    head = _workspace(original)
    plan = plan_recovery(store, project_id)
    checkpoint = plan["selected_checkpoint"]
    with _transaction(store.db, write=True):
        previous = _request(store, caller, request_id, fingerprint)
        if previous:
            return previous
        current = store.get(project_id, "project", project_id)
        assert_authority(current)
        require(current == original, "STATE_CONFLICT", "Source project changed during handoff preparation")
        activity = project_activity(store, project_id)
        if any(activity.values()) or plan["quarantined_attempts"] or plan["remote_operations_to_reconcile"]:
            raise DeliveryError("HANDOFF_SOURCE_NOT_QUIESCENT", "Resolve old execution and in-flight operations first",
                                details=activity)
        require(bool(checkpoint), "RECOVERY_INCOMPLETE", "Record a dependency-closed checkpoint before handoff")
        receipt = {
            "prepare_id": str(uuid4()), "source_authority_id": local_id, "source_project_id": project_id,
            "fenced_epoch": current["epoch"] + 1, "target_authority_id": target_authority_id,
            "target_project_id": target_project_id, "checkpoint_id": checkpoint, "workspace_head": head,
            "credential_delivery": "controller_only",
        }
        updated = store.put(project_id, "project", project_id, {
            **current, "epoch": receipt["fenced_epoch"], "control_status": "RECOVERY_READ_ONLY",
            "authority_status": "RELINQUISHED", "handoff_prepare_id": receipt["prepare_id"],
            "control_revision": current["control_revision"] + 1,
        }, current["revision"])
        store.put(project_id, "handoff_prepare", receipt["prepare_id"], {
            "receipt": receipt, "state": "PREPARED", "snapshot_digest": None, "claimed_by": None,
            "prepared_by": caller.identity,
        }, None)
        result = {**receipt, "project_revision": updated["revision"], "authority_status": "RELINQUISHED"}
        store.event(project_id, "handoff.source_relinquished", result)
        _remember(store, caller, request_id, fingerprint, result)
        return result


def validate_import_receipt(receipt, source_project, target_project):
    require(
        isinstance(receipt, dict) and receipt.keys() == _RECEIPT_FIELDS
        and all(_uuid(receipt[key]) for key in ("prepare_id", "source_authority_id", "target_authority_id"))
        and receipt["source_authority_id"] != receipt["target_authority_id"]
        and receipt["source_project_id"] == source_project and receipt["target_project_id"] == target_project
        and type(receipt["fenced_epoch"]) is int and receipt["fenced_epoch"] > 1
        and _git_sha(receipt["workspace_head"])
        and isinstance(receipt["checkpoint_id"], str) and bool(receipt["checkpoint_id"])
        and receipt["credential_delivery"] == "controller_only",
        "RECOVERY_BUNDLE_INVALID", "Prepared handoff receipt does not match the declared source and target",
    )


def _verify_fence(store, receipt):
    project_id, prepare_id = receipt["source_project_id"], receipt["prepare_id"]
    source_identity = _authority_record(store)
    project = store.get(project_id, "project", project_id)
    record = store.get(project_id, "handoff_prepare", prepare_id)
    require(
        source_identity["authority_id"] == receipt["source_authority_id"]
        and project["authority_status"] == "RELINQUISHED" and project["control_status"] == "RECOVERY_READ_ONLY"
        and project["epoch"] == receipt["fenced_epoch"] and project["handoff_prepare_id"] == prepare_id
        and record["receipt"] == receipt and record["state"] in {"PREPARED", "EXPORTED", "CLAIMED"}
        and receipt["credential_delivery"] == "controller_only",
        "AUTHORITY_SOURCE_UNVERIFIED", "Live source authority does not confirm this prepared fence",
    )
    attempts = {row["attempt_id"]: row for row in store.find(project_id, "attempt")}
    require(all(map(_closed_attempt, attempts.values())) and not _unresolved_operations(store, project_id, attempts),
            "HANDOFF_SOURCE_NOT_QUIESCENT", "Source fence still has unresolved execution or remote writes")
    return record


def bind_export(store, project_id, prepare_id, payload):
    """Bind the exact outgoing manifest while the frozen source snapshot is held."""
    require(store.db.in_transaction and _uuid(prepare_id), "INPUT_INVALID", "A prepared handoff ID is required")
    receipt = store.get(project_id, "handoff_prepare", prepare_id)["receipt"]
    require(receipt["source_project_id"] == project_id and receipt["prepare_id"] == prepare_id,
            "AUTHORITY_SOURCE_UNVERIFIED", "Handoff prepare ID belongs to another project")
    record = _verify_fence(store, receipt)
    prepared = {**payload, "prepared_handoff": receipt}
    snapshot_digest = digest(prepared)
    require(record["snapshot_digest"] in (None, snapshot_digest), "STATE_CONFLICT",
            "Prepared handoff bytes changed after the original export was bound")
    if record["state"] == "PREPARED":
        store.put(project_id, "handoff_prepare", prepare_id, {
            **record, "state": "EXPORTED", "snapshot_digest": snapshot_digest,
        }, record["revision"])
    return prepared, snapshot_digest


def _source_from_config(target_store, source_authority_id):
    config = target_store.root / "recovery-sources.json"
    try:
        fd = os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                    "AUTHORITY_SOURCE_UNVERIFIED", "Recovery source mapping must be owner-only")
            sources = json.load(stream)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise DeliveryError("AUTHORITY_SOURCE_UNVERIFIED",
                            "No trusted local source authority is configured") from None
    require(isinstance(sources, dict), "AUTHORITY_SOURCE_UNVERIFIED", "Recovery source mapping is invalid")
    source_home = sources.get(source_authority_id)
    require(isinstance(source_home, str) and Path(source_home).is_absolute(),
            "AUTHORITY_SOURCE_UNVERIFIED", "Pair this authority with a verifiable local source home")
    home = Path(source_home)
    require(home.is_dir() and home.resolve() == home and (home / "state.sqlite").is_file()
            and not (home / "state.sqlite").is_symlink(), "AUTHORITY_SOURCE_UNVERIFIED",
            "Trusted source home must identify its original local database")
    info = home.stat()
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o077, "AUTHORITY_SOURCE_UNVERIFIED",
            "Trusted source directory must be owner-only")
    return Store(home)


def _claim_source(source, target, receipt, snapshot_digest):
    with _transaction(source.db, write=True):
        record = _verify_fence(source, receipt)
        require(record["snapshot_digest"] == snapshot_digest and record["state"] in {"EXPORTED", "CLAIMED"},
                "AUTHORITY_SOURCE_UNVERIFIED", "Imported snapshot does not match the source-bound export")
        claim = {
            "target_authority_id": receipt["target_authority_id"], "target_project_id": receipt["target_project_id"],
            "snapshot_digest": snapshot_digest, "target_home_identity": _home_identity(target),
        }
        require(record["claimed_by"] in (None, claim), "AUTHORITY_TARGET_CONFLICT",
                "This source fence was already claimed by a different target")
        if record["state"] == "EXPORTED":
            source.put(receipt["source_project_id"], "handoff_prepare", receipt["prepare_id"], {
                **record, "state": "CLAIMED", "claimed_by": claim,
            }, record["revision"])


def _observe_target_resources(resource_manager, tasks):
    require(resource_manager is not None, "RESOURCE_CONFIG_UNAVAILABLE", "Bind the target's resource source")
    status = resource_manager.reload()
    require(status["loaded"] is True, "RESOURCE_CONFIG_UNAVAILABLE", "Target resource configuration is not valid")
    snapshot = status["snapshot"]
    observations = {}
    roles = {task["role"] for task in tasks if task["state"] not in {"CANCELLED", "SUPERSEDED"}}
    for role in sorted(roles):
        candidates = [
            resource_manager.candidates(role, [group])
            for group, data in snapshot["groups"].items() if data["pool"].get(role)
        ]
        require(any(candidate["candidates"] for candidate in candidates), "RESOURCE_REOBSERVATION_REQUIRED",
                f"Observe an applicable target resource for the {role} role")
        require(all(item["configuration_revision"] == snapshot["configuration_revision"] for item in candidates),
                "STATE_CONFLICT", "Target resource configuration changed during recovery validation")
        observations[role] = [item["probe_revision"] for item in candidates]
    return {"configuration_revision": snapshot["configuration_revision"], "probe_revisions": observations}


def _restore_tasks(store, project_id, tasks, kept_rules, checkpoint_id):
    rebuilt = []
    for task in tasks:
        identifier = task["task_id"]
        if task["state"] in {"CANCELLED", "SUPERSEDED"}:
            continue
        pending_policy = bool(task.get("policy_revalidation"))
        fields = _RUNTIME_TASK_FIELDS if identifier in kept_rules or pending_policy else _RUNTIME_TASK_FIELDS | _RESULT_TASK_FIELDS
        data = {key: value for key, value in task.items() if key not in fields}
        if identifier in kept_rules:
            data["rules_snapshot_ref"] = kept_rules[identifier]
        elif not pending_policy:
            rebuilt.append(identifier)
            data["state"] = "READY" if all(dep in kept_rules for dep in data["dependencies"]) else "PLANNED"
            data["task_revision"] += 1
            data["brief_digest"] = digest({
                "previous_brief_digest": task["brief_digest"], "task_revision": data["task_revision"],
                "recovery_checkpoint": checkpoint_id,
            })
        if data != task:
            store.put(project_id, "task", identifier, data, task["revision"])
    return sorted(rebuilt)


def apply_recovery(store, project_id, *, expected_revision, request_id, checkpoint_id, caller,
                   resource_manager, trusted_source_store=None, selected_run=None):
    """Claim one locally verified fence and re-establish target authority."""
    _operator(caller)
    _check_scope(project_id)
    _positive_revision(expected_revision)
    fingerprint = digest({
        "command": "recover.apply", "project_id": project_id, "expected_revision": expected_revision,
        "checkpoint_id": checkpoint_id,
        **({"run_id": selected_run} if selected_run is not None else {}),
    })
    previous = _request(store, caller, request_id, fingerprint)
    if previous:
        return previous
    project = store.get(project_id, "project", project_id)
    require_current_run(project, selected_run)
    require(project["revision"] == expected_revision and project["control_status"] == "RECOVERY_READ_ONLY"
            and project.get("authority_status") == "RECOVERY_READ_ONLY", "STATE_CONFLICT",
            "Apply recovery to the current read-only project revision")
    imported = _record(store, project_id, "handoff", "import")
    require(imported and imported.get("prepared_handoff"), "AUTHORITY_SOURCE_UNVERIFIED",
            "A readable backup cannot establish write authority without a verified source fence")
    receipt = imported["prepared_handoff"]
    validate_import_receipt(receipt, imported["source_project_id"], project_id)
    identity = _authority_record(store)
    require(identity["authority_id"] == receipt["target_authority_id"], "AUTHORITY_TARGET_CONFLICT",
            "Prepared handoff belongs to another target authority")
    require(checkpoint_id == receipt["checkpoint_id"], "RECOVERY_INCOMPLETE",
            "Apply the dependency-closed checkpoint selected by the prepared handoff")
    head = _workspace(project, clean=True)
    require(head == receipt["workspace_head"], "WORKSPACE_CONFLICT", "Target workspace must use the pinned source commit")
    plan = plan_recovery(store, project_id)
    require(plan["selected_checkpoint"] == checkpoint_id and not plan["quarantined_attempts"]
            and not plan["remote_operations_to_reconcile"], "RECOVERY_INCOMPLETE",
            "Resolve missing checkpoint inputs, remote side effects and old execution before applying recovery")
    checkpoint = _manifest(store, project_id, checkpoint_id, store.get(project_id, "checkpoint", checkpoint_id))
    require(checkpoint.get("baselines", {}).get("baseline_ref") == project.get("baseline_ref"),
            "RECOVERY_INCOMPLETE", "Prepared checkpoint must pin the imported project baseline")
    store.object_get(project_id, project["baseline_ref"])
    tasks = store.find(project_id, "task")
    kept = set(plan["keep_tasks"])
    frontier = _frontier(checkpoint.get("task_frontier"))
    kept_rules = {task_id: frontier[task_id]["rules_snapshot_ref"] for task_id in kept}
    resources = _observe_target_resources(resource_manager, [task for task in tasks if task["task_id"] not in kept])
    if trusted_source_store is None:
        with closing(_source_from_config(store, receipt["source_authority_id"])) as source:
            _claim_source(source, store, receipt, imported["snapshot_digest"])
    else:
        _claim_source(trusted_source_store, store, receipt, imported["snapshot_digest"])

    require(_workspace(project, clean=True) == head, "WORKSPACE_CONFLICT",
            "Target checkout changed during handoff validation")
    with _transaction(store.db, write=True):
        previous = _request(store, caller, request_id, fingerprint)
        if previous:
            return previous
        require(store.get(project_id, "project", project_id) == project and store.find(project_id, "task") == tasks,
                "STATE_CONFLICT", "Target project changed during handoff validation")
        rebuilt = _restore_tasks(store, project_id, tasks, kept_rules, checkpoint_id)
        restored = store.put(project_id, "project", project_id, {
            **project, "workspace_binding_required": False, "authority_status": "ACTIVE",
            "control_status": "RUNNING" if project["state"] == "EXECUTING" else "PAUSED",
            "epoch": receipt["fenced_epoch"] + 1, "control_revision": project["control_revision"] + 1,
        }, project["revision"])
        result = {
            "project_id": project_id, "source_project_id": receipt["source_project_id"],
            "source_authority_id": receipt["source_authority_id"], "authority_id": identity["authority_id"],
            "authority_status": "ACTIVE", "authority_boundary": "COOPERATIVE_LOCAL_AUTHORITY",
            "credential_delivery": receipt["credential_delivery"], "control_status": restored["control_status"],
            "checkpoint_id": checkpoint_id, "keep_tasks": sorted(kept), "rebuild_tasks": rebuilt,
            "resource_observations": resources, "project_revision": restored["revision"],
        }
        store.put(project_id, "handoff", "applied", {**result, "applied_by": caller.identity}, None)
        store.event(project_id, "handoff.target_activated", result)
        _remember(store, caller, request_id, fingerprint, result)
        return result
