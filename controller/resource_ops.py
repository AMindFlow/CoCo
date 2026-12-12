"""Resource hot-update and read-only overview/route-preview operations for Controller."""

import json
from pathlib import Path
import time

from adapters.cli_harnesses import probe_harness
from .core import _attempt_live_progress
from .errors import DeliveryError, require
from .observability import identifier
from .resources import ResourceError, read_resources, update_resources
from .storage import canonical, digest
from . import stages


_UPDATE_FIELDS = frozenset({
    "scope_id",
    "request_id",
    "expected_configuration_revision",
    "changes",
    "dry_run",
    "source",
})
_OVERVIEW_FIELDS = frozenset({"scope_id", "project_id", "route_preview"})
_ROUTE_PREVIEW_FIELDS = frozenset({"role", "config_groups", "project_id", "task_id", "constraints"})
_BOOTSTRAP_LOCAL_FIELDS = frozenset({"scope_id", "request_id", "harnesses"})


def _require_authority_operator(p, caller, action, *, scope=None):
    actual_scope = p.get("scope_id") if scope is None else scope
    if caller.role != "operator" or caller.delegated:
        raise DeliveryError(
            "PERMISSION_REQUIRED",
            f"{action} requires non-delegated operator authority",
        )
    if actual_scope != "authority":
        raise DeliveryError(
            "PERMISSION_REQUIRED",
            f"{action} requires scope_id='authority' (received scope_id='{actual_scope}')",
            details={"expected_scope_id": "authority"},
        )


def _reject_unknown_fields(payload, allowed, prefix=""):
    unknown = sorted(set(payload.keys()) - allowed)
    if unknown:
        paths = [f"{prefix}/{key}" for key in unknown]
        raise DeliveryError(
            "INPUT_INVALID",
            f"Remove unsupported input fields: {paths[0]}",
            details={"field_path": paths[0], "unknown_fields": paths},
        )


def _latest_cursor(store):
    row = store.db.execute("SELECT COALESCE(MAX(seq), 0) AS latest FROM events").fetchone()
    return int(row["latest"]) if row is not None else 0


def _resolve_update_inputs(controller, p, caller):
    _require_authority_operator(p, caller, "Resource updates")
    _reject_unknown_fields(p, _UPDATE_FIELDS)
    dry_run = p.get("dry_run", False)
    require(type(dry_run) is bool, "INPUT_INVALID", "dry_run must be a boolean")
    expected_revision = p.get("expected_configuration_revision")
    require(
        isinstance(expected_revision, str) and bool(expected_revision.strip()),
        "INPUT_INVALID",
        "expected_configuration_revision is required",
    )
    changes = p.get("changes")
    require(isinstance(changes, dict), "INPUT_INVALID", "changes must be an object")
    if "source" in p:
        source = p["source"]
        require(isinstance(source, str) and bool(source.strip()), "INPUT_INVALID", "source must be a non-empty string")
    else:
        require(controller.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source configured")
        source = controller.resources.source
    return source, expected_revision, changes, dry_run


def resources_update_preview(controller, p, caller):
    """Dry-run resource hot update with zero disk or SQLite writes."""
    source, expected_revision, changes, _ = _resolve_update_inputs(controller, p, caller)
    if "request_id" in p and p["request_id"] is not None:
        require(
            isinstance(p["request_id"], str) and bool(p["request_id"].strip()),
            "INPUT_INVALID",
            "request_id must be a non-empty string",
        )
    try:
        result = update_resources(
            source,
            expected_configuration_revision=expected_revision,
            changes=changes,
            backup_dir=controller.store.root / "config-backups",
            dry_run=True,
        )
    except ResourceError as exc:
        raise DeliveryError(exc.code, str(exc), details=exc.details) from exc
    return {
        "accepted": True,
        "result": result,
        "events_cursor": _latest_cursor(controller.store),
    }


def _sync_snapshot_in_transaction(controller):
    status = controller.resources.reload()
    if status["loaded"]:
        key = status["configuration_revision"]
        pointers = controller.store.find("authority", "resource_source")
        if not pointers or pointers[0]["configuration_revision"] != key:
            if not any(
                record["snapshot"]["configuration_revision"] == key
                for record in controller.store.find("authority", "resource_snapshot")
            ):
                controller.store.put(
                    "authority",
                    "resource_snapshot",
                    key,
                    {"snapshot": status["snapshot"], "loaded_at": status["last_successful_load_at"]},
                    None,
                )
            controller.store.put(
                "authority",
                "resource_source",
                "current",
                {"configuration_revision": key},
                pointers[0]["revision"] if pointers else None,
            )
            controller.store.event("authority", "resources.reloaded", {"configuration_revision": key})
    controller.resource_status = status
    return status


def _scan_backup_evidence(backup_dir, intent, intent_id):
    """Inspect backup metadata for causal, per-operation completion proof of this update."""
    if not backup_dir.is_dir():
        return None, None, False
    resolved_source = intent["source"]
    prev_rev = intent["previous_configuration_revision"]
    target_rev = intent["target_configuration_revision"]
    require_exact_op = intent.get("operation_id") is not None

    completed_results = []
    own_plans = []
    other_target_plans = []

    for entry in backup_dir.iterdir():
        if not entry.is_dir():
            continue
        plan = None
        plan_mtime = 0
        plan_file = entry / "update-plan.json"
        if plan_file.is_file():
            try:
                plan = json.loads(plan_file.read_text(encoding="utf-8"))
                plan_mtime = plan_file.stat().st_mtime_ns
            except (OSError, json.JSONDecodeError):
                plan = None
        result_data = None
        result_mtime = 0
        result_file = entry / "update-result.json"
        if result_file.is_file():
            try:
                result_data = json.loads(result_file.read_text(encoding="utf-8"))
                result_mtime = result_file.stat().st_mtime_ns
            except (OSError, json.JSONDecodeError):
                result_data = None

        is_own_plan = False
        if isinstance(plan, dict) and plan.get("source") == resolved_source:
            plan_op = plan.get("operation_id")
            if plan_op == intent_id:
                is_own_plan = True
            elif (
                not require_exact_op
                and plan_op is None
                and plan.get("previous_configuration_revision") == prev_rev
                and plan.get("target_configuration_revision") == target_rev
            ):
                is_own_plan = True

            if is_own_plan:
                own_plans.append((plan_mtime, str(entry), plan))
            elif plan.get("previous_configuration_revision") == target_rev and plan_op != intent_id:
                other_target_plans.append((plan_mtime, plan))

        if isinstance(result_data, dict):
            exact_op = result_data.get("operation_id") == intent_id
            legacy_match = (
                not require_exact_op
                and is_own_plan
                and result_data.get("operation_id") is None
                and result_data.get("previous_configuration_revision") == prev_rev
                and result_data.get("configuration_revision") == target_rev
            )
            if exact_op or legacy_match:
                cleaned = {k: v for k, v in result_data.items() if k != "operation_id"}
                cleaned.setdefault("backup_ref", str(entry))
                completed_results.append((1 if exact_op else 0, result_mtime, cleaned))

    best_result = None
    if completed_results:
        completed_results.sort(key=lambda item: (item[0], item[1]), reverse=True)
        best_result = completed_results[0][2]

    best_plan_ref = None
    subsequent_saw_target = False
    if own_plans:
        own_plans.sort(key=lambda item: item[0], reverse=True)
        own_mtime, best_plan_ref, own_plan = own_plans[0]
        own_inode = (own_plan.get("source_dev"), own_plan.get("source_ino"))
        for other_mtime, other_plan in other_target_plans:
            other_inode = (other_plan.get("source_dev"), other_plan.get("source_ino"))
            inode_changed = (
                own_inode[0] is not None
                and own_inode[1] is not None
                and other_inode[0] is not None
                and other_inode[1] is not None
                and other_inode != own_inode
            )
            if other_mtime > own_mtime and inode_changed:
                subsequent_saw_target = True
                break
    return best_result, best_plan_ref, subsequent_saw_target


def _get_update_intent(db, intent_id):
    row = db.execute(
        "SELECT data FROM records WHERE scope='authority' AND kind='resource_update_intent' AND id=?",
        (intent_id,),
    ).fetchone()
    return json.loads(row["data"]) if row is not None else None


def _clear_update_intent(db, intent_id):
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute(
            "DELETE FROM records WHERE scope='authority' AND kind='resource_update_intent' AND id=?",
            (intent_id,),
        )
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _reloaded_after_intent(store, created_event_seq, target_rev):
    if type(created_event_seq) is not int:
        return False
    rows = store.db.execute(
        "SELECT data FROM events WHERE scope='authority' AND kind='resources.reloaded' AND seq>?",
        (created_event_seq,),
    ).fetchall()
    for row in rows:
        try:
            payload = json.loads(row["data"])
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("configuration_revision") == target_rev:
            return True
    return False


def _disk_still_pre_replace(intent, current_disk):
    if current_disk is None:
        return False
    if current_disk.get("configuration_revision") != intent["previous_configuration_revision"]:
        return False
    src_dev = intent.get("source_dev")
    src_ino = intent.get("source_ino")
    if src_dev is None or src_ino is None:
        return True
    try:
        st = Path(intent["source"]).lstat()
    except OSError:
        return False
    return (st.st_dev, st.st_ino) == (src_dev, src_ino)


def _find_completed_update_result(controller, backup_dir, intent, intent_id, current_disk):
    """Recover the exact original update result only from causal, post-intent completion proof."""
    durable_result, own_plan_ref, subsequent_saw_target = _scan_backup_evidence(backup_dir, intent, intent_id)
    if durable_result is not None:
        return durable_result

    target_rev = intent["target_configuration_revision"]
    disk_at_target = current_disk is not None and current_disk.get("configuration_revision") == target_rev
    applied = bool(intent.get("applied"))
    if not applied:
        if disk_at_target:
            return {
                "applied": False,
                "dry_run": False,
                "previous_configuration_revision": intent["previous_configuration_revision"],
                "configuration_revision": target_rev,
                "diff": intent["diff"],
                "backup_ref": None,
                "groups": current_disk["groups"],
            }
        return None

    # If the source file is still the untouched pre-replace inode at previous_configuration_revision,
    # replacement definitely never happened (prevents ABA false recovery after prior R1->R0 rollback).
    if _disk_still_pre_replace(intent, current_disk):
        return None

    if disk_at_target:
        return {
            "applied": True,
            "dry_run": False,
            "previous_configuration_revision": intent["previous_configuration_revision"],
            "configuration_revision": target_rev,
            "diff": intent["diff"],
            "backup_ref": own_plan_ref,
            "groups": current_disk["groups"],
        }

    reloaded_post_intent = (
        own_plan_ref is not None
        and not subsequent_saw_target
        and _reloaded_after_intent(controller.store, intent.get("created_event_seq"), target_rev)
    )
    if own_plan_ref is not None and (subsequent_saw_target or reloaded_post_intent):
        return {
            "applied": True,
            "dry_run": False,
            "previous_configuration_revision": intent["previous_configuration_revision"],
            "configuration_revision": target_rev,
            "diff": intent["diff"],
            "backup_ref": own_plan_ref,
            "groups": intent.get("groups", {}),
        }
    return None


def resources_update_apply(controller, p, caller):
    """Apply resource hot update atomically with CAS, verified backup, durable intent, and authority event."""
    source, expected_revision, changes, _ = _resolve_update_inputs(controller, p, caller)
    request_id = p.get("request_id")
    require(
        isinstance(request_id, str) and bool(request_id.strip()),
        "INPUT_INVALID",
        "request_id is required when dry_run is false",
    )

    fingerprint = digest({"command": "resources.update", "payload": p})
    backup_dir = controller.store.root / "config-backups"
    resolved_source = str(Path(source).expanduser().resolve())
    intent_id = f"{caller.identity}:{request_id}"
    db = controller.store.db
    in_outer_tx = db.in_transaction

    result = None
    intent = None
    if not in_outer_tx:
        previous = db.execute(
            "SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
            (caller.identity, request_id),
        ).fetchone()
        if previous:
            require(previous["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
            return json.loads(previous["response"])

        existing_intent = _get_update_intent(db, intent_id)
        if existing_intent is not None:
            require(
                existing_intent.get("fingerprint") == fingerprint,
                "STATE_CONFLICT",
                "request_id was used for different input",
            )
            intent = existing_intent
            try:
                current_disk = read_resources(source)
            except ResourceError:
                current_disk = None
            result = _find_completed_update_result(controller, backup_dir, intent, intent_id, current_disk)
        else:
            # Read-only pre-flight validates schema, changes, and CAS before any SQLite or disk write.
            try:
                preview = update_resources(
                    source,
                    expected_configuration_revision=expected_revision,
                    changes=changes,
                    backup_dir=backup_dir,
                    dry_run=True,
                )
            except ResourceError as exc:
                raise DeliveryError(exc.code, str(exc), details=exc.details) from exc

            try:
                src_stat = Path(resolved_source).lstat()
            except OSError:
                src_stat = None
            intent_payload = {
                "fingerprint": fingerprint,
                "operation_id": intent_id,
                "source": resolved_source,
                "source_dev": src_stat.st_dev if src_stat is not None else None,
                "source_ino": src_stat.st_ino if src_stat is not None else None,
                "created_event_seq": _latest_cursor(controller.store),
                "previous_configuration_revision": preview["previous_configuration_revision"],
                "target_configuration_revision": preview["target_configuration_revision"],
                "diff": preview["diff"],
                "groups": preview["groups"],
                "applied": bool(
                    preview["diff"]
                    or preview["target_configuration_revision"] != preview["previous_configuration_revision"]
                ),
            }
            db.execute("BEGIN IMMEDIATE")
            try:
                previous = db.execute(
                    "SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                    (caller.identity, request_id),
                ).fetchone()
                if previous:
                    require(previous["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
                    db.execute("COMMIT")
                    return json.loads(previous["response"])
                existing_intent = _get_update_intent(db, intent_id)
                if existing_intent is not None:
                    require(
                        existing_intent.get("fingerprint") == fingerprint,
                        "STATE_CONFLICT",
                        "request_id was used for different input",
                    )
                    intent = existing_intent
                else:
                    controller.store.put("authority", "resource_update_intent", intent_id, intent_payload, None)
                    intent = intent_payload
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    if result is None:
        try:
            result = update_resources(
                source,
                expected_configuration_revision=expected_revision,
                changes=changes,
                backup_dir=backup_dir,
                dry_run=False,
                operation_id=None if in_outer_tx else intent_id,
            )
        except ResourceError as exc:
            if not in_outer_tx and intent is not None:
                try:
                    current_disk = read_resources(source)
                except ResourceError:
                    current_disk = None
                result = _find_completed_update_result(controller, backup_dir, intent, intent_id, current_disk)
                if result is None and not exc.details.get("committed"):
                    _clear_update_intent(db, intent_id)
            if result is None:
                raise DeliveryError(exc.code, str(exc), details=exc.details) from exc

    if controller.resources is not None:
        if in_outer_tx:
            _sync_snapshot_in_transaction(controller)
        else:
            controller.refresh_resources()

    event_payload = {
        "request_id": identifier(request_id),
        "caller": identifier(caller.identity),
        "project_id": "authority",
        "task_id": None,
        "operation_id": identifier(request_id),
        "applied": result["applied"],
        "previous_configuration_revision": result["previous_configuration_revision"],
        "configuration_revision": result["configuration_revision"],
        "backup_ref": result["backup_ref"],
        "diff": result["diff"],
    }

    if in_outer_tx:
        controller.store.event("authority", "resources.updated", event_payload)
        return result

    db.execute("BEGIN IMMEDIATE")
    try:
        previous = db.execute(
            "SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
            (caller.identity, request_id),
        ).fetchone()
        if previous:
            require(previous["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
            db.execute(
                "DELETE FROM records WHERE scope='authority' AND kind='resource_update_intent' AND id=?",
                (intent_id,),
            )
            db.execute("COMMIT")
            return json.loads(previous["response"])
        seq = controller.store.event("authority", "resources.updated", event_payload)
        response = {"accepted": True, "result": result, "events_cursor": seq}
        db.execute(
            "INSERT INTO commands VALUES(?,?,?,?)",
            (caller.identity, request_id, fingerprint, canonical(response)),
        )
        db.execute(
            "DELETE FROM records WHERE scope='authority' AND kind='resource_update_intent' AND id=?",
            (intent_id,),
        )
        db.execute("COMMIT")
        return response
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def execute_resources_update(controller, p, caller):
    """Entrypoint for Controller `resources.update` command (preview or atomic apply)."""
    _, _, _, dry_run = _resolve_update_inputs(controller, p, caller)
    if dry_run:
        return resources_update_preview(controller, p, caller)
    return resources_update_apply(controller, p, caller)


def _sanitize_attempt(attempt, *, store_root):
    option = attempt.get("option") or {}
    entry = option.get("entry") if isinstance(option, dict) else {}
    invocation = attempt.get("invocation") or {}
    view = {
        "attempt_id": attempt.get("attempt_id"),
        "project_id": attempt.get("project_id"),
        "task_id": attempt.get("task_id"),
        "task_revision": attempt.get("task_revision"),
        "run_id": attempt.get("run_id"),
        "config_group": attempt.get("config_group"),
        "option_id": attempt.get("option_id"),
        "model": entry.get("model") or attempt.get("requested_model"),
        "effort": entry.get("effort") or attempt.get("requested_effort"),
        "harness": entry.get("harness"),
        "observed_harness_family": attempt.get("observed_harness_family"),
        "invocation_mode": invocation.get("mode") if isinstance(invocation, dict) else None,
        "state": attempt.get("state"),
        "configuration_revision": attempt.get("configuration_revision"),
        "created_at": attempt.get("created_at"),
        "began_at": attempt.get("began_at"),
        "wait_reason": attempt.get("wait_reason"),
        "cancel_requested": bool(attempt.get("cancel_requested", False)),
    }
    if attempt.get("auxiliary") is True:
        view.update(auxiliary=True, dispatch_id=attempt["dispatch_id"])
    if progress := _attempt_live_progress(store_root, attempt.get("attempt_id")):
        view["live_progress"] = progress
    return view


def _build_route_preview(controller, preview_request, default_project_id):
    require(isinstance(preview_request, dict), "INPUT_INVALID", "route_preview must be an object")
    _reject_unknown_fields(preview_request, _ROUTE_PREVIEW_FIELDS, prefix="/route_preview")
    role = preview_request.get("role")
    config_groups = preview_request.get("config_groups")
    require(isinstance(role, str) and bool(role.strip()), "INPUT_INVALID", "route_preview.role is required")
    require(config_groups is not None, "INPUT_INVALID", "route_preview.config_groups is required")

    project_id = preview_request.get("project_id") or default_project_id
    project = None
    if project_id is not None:
        require(isinstance(project_id, str) and bool(project_id.strip()), "INPUT_INVALID", "project_id must be a non-empty string")
        project = controller.project(project_id)

    task = None
    if preview_request.get("task_id") is not None:
        task_id = preview_request["task_id"]
        require(isinstance(task_id, str) and bool(task_id.strip()), "INPUT_INVALID", "task_id must be a non-empty string")
        require(project is not None, "RESOURCE_SCOPE_INVALID", "Task route preview requires project_id")
        task = controller.task(project_id, task_id)

    try:
        res = controller.candidates(
            role,
            config_groups,
            project=project,
            task=task,
            constraints=preview_request.get("constraints"),
            diagnose=True,
        )
    except ResourceError as exc:
        raise DeliveryError(exc.code, str(exc), details=exc.details) from exc

    excluded = []
    for item in res.get("excluded_candidates") or res.get("unavailable") or []:
        reason = (
            item.get("exclusion_reason")
            or (item["reasons"][0] if item.get("reasons") else None)
            or item.get("reason")
            or item.get("basis")
            or "UNAVAILABLE"
        )
        reasons = list(item["reasons"]) if item.get("reasons") else [reason]
        excluded.append({
            "option_id": item["option_id"],
            "config_group": item["config_group"],
            "role": item["role"],
            "entry": dict(item["entry"]),
            "reason": reason,
            "reasons": reasons,
            "availability": item.get("availability"),
            "basis": item.get("basis"),
        })

    candidates = [
        {
            "option_id": item["option_id"],
            "config_group": item["config_group"],
            "role": item["role"],
            "entry": dict(item["entry"]),
            "availability": item.get("availability"),
            "basis": item.get("basis"),
        }
        for item in res.get("candidates", [])
    ]

    return {
        "role": res["role"],
        "config_groups": res["config_groups"],
        "constraints": res["constraints"],
        "configuration_revision": res["configuration_revision"],
        "policy_revision": res["policy_revision"],
        "capacity_by_group": res["capacity_by_group"],
        "candidates": candidates,
        "excluded": excluded,
    }


def resources_overview(controller, p, caller):
    """Return read-only resource configuration, live capacity, attempts, projects, and optional route preview."""
    _require_authority_operator(p, caller, "Resource overview")
    _reject_unknown_fields(p, _OVERVIEW_FIELDS)

    project_id = p.get("project_id")
    if project_id is not None:
        require(isinstance(project_id, str) and bool(project_id.strip()), "INPUT_INVALID", "project_id must be a non-empty string")

    status = None
    snapshot = None
    loaded = False
    if controller.resources is not None:
        status = controller.resource_status if controller.resource_status is not None else controller.refresh_resources()
        snapshot = status.get("snapshot") if status else None
        loaded = bool(status.get("loaded")) if status else False

    all_attempts = controller.store.all("attempt")
    groups = {}
    options = []

    if snapshot is not None:
        for group_name, group_info in snapshot["groups"].items():
            limit = group_info["maxConcurrent"]
            host_reserve = group_info.get("hostReserve", 0)
            group_enabled = group_info.get("enabled", True)
            effective_cap = group_info.get(
                "effective_cap",
                0 if not group_enabled else max(0, limit - host_reserve),
            )

            group_options = []
            for role, option_ids in group_info.get("pool", {}).items():
                diag = controller.resources.diagnose(role, [group_name], snapshot_status=status)
                by_id = {
                    item["option_id"]: item
                    for item in [*diag.get("candidates", []), *diag.get("excluded_candidates", [])]
                }
                for option_id in dict.fromkeys(option_ids):
                    option_meta = snapshot["options"][option_id]
                    avail_item = by_id[option_id]
                    is_available = avail_item["availability"] == "EXPECTED_AVAILABLE" and group_enabled
                    exclusion = avail_item.get("exclusion_reason")
                    reasons = [] if is_available else [exclusion or avail_item.get("basis") or "UNAVAILABLE"]
                    opt_view = {
                        "option_id": option_id,
                        "config_group": group_name,
                        "role": role,
                        "entry": dict(option_meta["entry"]),
                        "model_family": avail_item["model_family"],
                        "enabled": bool(option_meta["enabled"]),
                        "group_enabled": bool(group_enabled),
                        "availability": avail_item["availability"],
                        "available": is_available,
                        "basis": avail_item["basis"],
                        "reasons": reasons,
                    }
                    group_options.append(opt_view)
                    options.append(opt_view)

            if not group_enabled:
                obs_status = "DISABLED"
            elif not group_options:
                obs_status = "UNOBSERVED"
            elif any(opt["available"] for opt in group_options):
                obs_status = "EXPECTED_AVAILABLE"
            elif any(opt["availability"] == "COOLDOWN" for opt in group_options):
                obs_status = "COOLDOWN"
            elif all(opt["availability"] == "UNAVAILABLE" for opt in group_options):
                obs_status = "UNAVAILABLE"
            else:
                obs_status = "UNKNOWN"

            group_attempts = [a for _, a in all_attempts if a.get("config_group") == group_name]
            reserved = sum(a.get("state") == "RESERVED" for a in group_attempts)
            confirmed_active = sum(
                a.get("state") in {"RUNNING", "WAITING_INPUT", "CANCEL_REQUESTED"} for a in group_attempts
            )
            unknown_active = sum(
                a.get("state") in {"STARTING", "SUSPECT", "LOST"} and stages.attempt_active(a)
                for a in group_attempts
            )
            queued = sum(a.get("state") == "QUEUED" for a in group_attempts)
            available_for_admission = max(0, effective_cap - reserved - confirmed_active - unknown_active)

            groups[group_name] = {
                "maxConcurrent": limit,
                "hostReserve": host_reserve,
                "enabled": group_enabled,
                "effective_cap": effective_cap,
                "reserved": reserved,
                "confirmed_active": confirmed_active,
                "unknown_active": unknown_active,
                "queued": queued,
                "available_for_admission": available_for_admission,
                "observation_status": obs_status,
                "quota_source": "unknown",
            }

    active_attempts = [_sanitize_attempt(a, store_root=controller.store.root)
                       for _, a in all_attempts if stages.attempt_active(a)]
    queued_attempts = [_sanitize_attempt(a, store_root=controller.store.root)
                       for _, a in all_attempts if a.get("state") == "QUEUED"]
    projects = [
        {
            "project_id": project["project_id"],
            "name": project.get("name"),
            "state": project.get("state"),
            "control_status": project.get("control_status"),
            "run_id": stages.run_id(project),
            "target_branch": project.get("target_branch"),
        }
        for _, project in controller.store.all("project")
    ]

    route_preview = None
    if p.get("route_preview") is not None:
        route_preview = _build_route_preview(controller, p["route_preview"], project_id)

    return {
        "configuration_revision": snapshot["configuration_revision"] if snapshot else None,
        "source_schema": snapshot["source_schema"] if snapshot else None,
        "loaded": loaded,
        "groups": groups,
        "options": options,
        "active_attempts": active_attempts,
        "queued_attempts": queued_attempts,
        "projects": projects,
        "latest_cursor": _latest_cursor(controller.store),
        "route_preview": route_preview,
    }


def execute_resources_overview(controller, p, caller):
    """Entrypoint for Controller `resources.overview` read-only query."""
    return resources_overview(controller, p, caller)


def resolve_bootstrap_targets(controller, scope, p, caller):
    """Validate bootstrap_local payload and resolve ordered target harnesses without blocking."""
    _require_authority_operator(p, caller, "resources.bootstrap_local", scope=scope)
    _reject_unknown_fields(p, _BOOTSTRAP_LOCAL_FIELDS)

    request_id = p.get("request_id")
    require(
        isinstance(request_id, str) and bool(request_id.strip()),
        "INPUT_INVALID",
        "request_id is required",
    )

    explicit_harnesses = None
    if "harnesses" in p:
        raw_harnesses = p["harnesses"]
        if (
            not isinstance(raw_harnesses, list)
            or not all(isinstance(item, str) and bool(item.strip()) for item in raw_harnesses)
        ):
            raise DeliveryError(
                "INPUT_INVALID",
                "harnesses must be a list of non-empty strings",
                details={"field_path": "/harnesses"},
            )
        explicit_harnesses = list(dict.fromkeys(item.strip() for item in raw_harnesses))

    require(controller.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source configured")
    if controller.resource_status is not None:
        status = controller.resource_status
    elif controller.store.db.in_transaction:
        status = _sync_snapshot_in_transaction(controller)
    else:
        status = controller.refresh_resources()
    snapshot = status.get("snapshot") if isinstance(status, dict) else None
    require(snapshot is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No valid resource configuration loaded")

    if explicit_harnesses is not None:
        target_harnesses = explicit_harnesses
    else:
        target_harnesses = list(dict.fromkeys(
            option["entry"]["harness"]
            for option in snapshot["options"].values()
            if option.get("enabled")
        ))
    return target_harnesses, status, snapshot, request_id


def probe_local_harnesses(target_harnesses):
    """Pure, thread-safe local CLI probing for bootstrap_local (zero SQLite or shared state)."""
    return {harness: probe_harness(harness) for harness in target_harnesses}


def prepare_bootstrap_local_resources(controller, scope, p, caller, *, preprobed=None):
    """Run local harness probes and compute post-commit preview strictly outside BEGIN IMMEDIATE."""
    from copy import deepcopy
    from .resources import ResourceManager

    target_harnesses, status, snapshot, request_id = resolve_bootstrap_targets(controller, scope, p, caller)
    configuration_revision = snapshot["configuration_revision"]
    probes = preprobed if preprobed is not None else probe_local_harnesses(target_harnesses)

    probed_positives = []
    unavailable_harnesses = []
    for harness in target_harnesses:
        probe = probes.get(harness) if isinstance(probes, dict) else None
        if probe is None:
            probe = probe_harness(harness)
        version = probe.get("version")
        version_exit_ok = probe.get("version_exit_code", 0) == 0
        if (
            probe.get("installed") is True
            and version_exit_ok
            and isinstance(version, str)
            and bool(version.strip())
        ):
            probed_positives.append((harness, probe, version.strip()))
        else:
            version_status = probe.get("version_status")
            if version_status == "unsupported":
                reason = "UNSUPPORTED_HARNESS"
            elif version_status == "missing" or not probe.get("found"):
                reason = "BINARY_NOT_FOUND"
            else:
                reason = "VERSION_UNAVAILABLE"
            unavailable_harnesses.append({"harness": harness, "reason": reason})

    observed_harnesses = []
    pending_observations = []
    for harness, probe, version in probed_positives:
        family = probe.get("family") or harness
        obs = controller.resources.observation(
            "HOST_EXPOSED",
            source="local_cli_probe",
            harness=harness,
        )
        pending_observations.append((harness, obs))
        observed_harnesses.append({
            "harness": harness,
            "family": family,
            "version": version,
            "binary_path": probe.get("binary_path"),
            "source": "local_cli_probe",
            "observation_id": obs["observation_id"],
        })

    observed_names = {item["harness"] for item in observed_harnesses}
    observed_option_count = sum(
        1
        for option in snapshot["options"].values()
        if option.get("enabled") and option["entry"]["harness"] in observed_names
    )

    preview_rm = ResourceManager(controller.resources.source)
    preview_rm.restore(deepcopy(snapshot), status.get("last_successful_load_at"))
    controller.restore_resource_observations(controller.store, preview_rm)
    for harness, obs in pending_observations:
        preview_rm.observe(
            "HOST_EXPOSED",
            source="local_cli_probe",
            harness=harness,
            checked_at=obs["checked_at"],
        )

    group_names = list(snapshot["groups"])
    roles = sorted({
        role
        for group_info in snapshot["groups"].values()
        for role in group_info.get("pool", {})
    })
    available_by_role = {}
    if group_names:
        for role in roles:
            report = preview_rm.diagnose(role, group_names, snapshot_status=status)
            available_by_role[role] = len(report["candidates"])

    if not observed_harnesses:
        next_step = (
            "No local CLI harnesses were observed. Install a supported CLI (codex, dsh, agy) "
            "or record a verified host observation via harness.observe and resources.observe with scope_id='authority'."
        )
    elif unavailable_harnesses:
        missing_list = ", ".join(item["harness"] for item in unavailable_harnesses)
        next_step = (
            f"Observed {len(observed_harnesses)} local harness(es) covering {observed_option_count} enabled option(s); "
            f"unavailable: {missing_list}. Proceed with project.register / resources.diagnose or install missing CLIs."
        )
    else:
        next_step = (
            f"Observed {len(observed_harnesses)} local harness(es) covering {observed_option_count} enabled option(s). "
            "Next: register a project with project.register or run doctor to confirm local readiness."
        )

    return {
        "request_id": request_id,
        "configuration_revision": configuration_revision,
        "probed_positives": probed_positives,
        "pending_observations": pending_observations,
        "observed_harnesses": observed_harnesses,
        "unavailable_harnesses": unavailable_harnesses,
        "observed_option_count": observed_option_count,
        "available_by_role": available_by_role,
        "next_step": next_step,
    }


def commit_bootstrap_local_resources(controller, scope, p, caller, *, prepared):
    """Persist prepared harness and HOST_EXPOSED observations inside BEGIN IMMEDIATE (no subprocesses)."""
    request_id = prepared["request_id"]
    existing_harnesses = {
        record["harness"]: record for record in controller.store.find("authority", "harness")
    }
    obs_by_harness = {harness: obs for harness, obs in prepared["pending_observations"]}
    for harness, probe, version in prepared["probed_positives"]:
        family = probe.get("family") or harness
        prior = existing_harnesses.get(harness)
        prior_revision = prior["revision"] if prior is not None else None
        controller.store.put(
            "authority",
            "harness",
            harness,
            {
                "harness": harness,
                "family": family,
                "source": "local_cli_probe",
                "version": version,
                "observed_at": time.time(),
                "recorded_by": caller.identity,
            },
            prior_revision,
        )
        obs = obs_by_harness[harness]
        arguments = {
            "signal": "HOST_EXPOSED",
            "source": "local_cli_probe",
            "harness": harness,
            "checked_at": obs["checked_at"],
        }
        controller.store.put(
            "authority",
            "observation",
            f"bootstrap-local:{request_id}:{harness}",
            {"arguments": arguments},
            None,
        )

    return {
        "configuration_revision": prepared["configuration_revision"],
        "observed_harnesses": prepared["observed_harnesses"],
        "unavailable_harnesses": prepared["unavailable_harnesses"],
        "observed_option_count": prepared["observed_option_count"],
        "available_by_role": prepared["available_by_role"],
        "next_step": prepared["next_step"],
    }


def publish_bootstrap_local_resources(controller, prepared):
    """Publish committed HOST_EXPOSED observations to in-memory ResourceManager strictly after COMMIT."""
    for harness, obs in prepared["pending_observations"]:
        controller.resources.observe(
            "HOST_EXPOSED",
            source="local_cli_probe",
            harness=harness,
            checked_at=obs["checked_at"],
        )


def bootstrap_local_resources(controller, scope, p, caller, *, prepared=None):
    """Commit prepared bootstrap observations (or prepare+commit+publish if invoked directly)."""
    if prepared is not None:
        return commit_bootstrap_local_resources(controller, scope, p, caller, prepared=prepared)
    prep = prepare_bootstrap_local_resources(controller, scope, p, caller)
    result = commit_bootstrap_local_resources(controller, scope, p, caller, prepared=prep)
    publish_bootstrap_local_resources(controller, prep)
    return result
