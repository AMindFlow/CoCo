"""Project-level dispatch, event waiting, and review evidence."""
from collections import Counter
import json
import re
import shlex
import uuid

from adapters.cli_harnesses import _ADAPTER_BY_HARNESS, resolve_cli_invocation
from . import stages
from .candidate_gate import evaluate_candidate_in_store
from .command_contracts import SENSITIVE_FIELD_NAMES
from .context import PLACEHOLDER, dependency_satisfied, task_context, task_profile
from .errors import DeliveryError, require
from .home_security import require_private_home
from .observability import request_secrets
from .recovery import _SECRET_TEXT, _transaction
from .runner import redact_text
from .schemas import task_attempt_limit
from .storage import canonical
from .workspaces import _branch_ref, prepare_workspace, registered_checkout_digest, validate_workspace, workspace_receipt


def require_ready(task, payload):
    require(payload.get("expected_revision") == task["task_revision"], "STATE_CONFLICT", "Task input revision changed")
    require(task["state"] == "READY" and not task.get("pending_change_id"), "STATE_CONFLICT", "Task is not ready")


def prepare_context(core, project, task, payload):
    invocation = payload["invocation"]
    require(isinstance(invocation, dict) and invocation.get("mode") in {"native", "cli"},
            "LAUNCH_PLAN_INVALID", "Invocation requires native or cli mode")
    transport = "native_host"
    if invocation["mode"] == "cli":
        invocation = resolve_cli_invocation(invocation, requested_model=payload.get("requested_model"),
                                            requested_effort=payload.get("requested_effort"), placeholder=PLACEHOLDER)
        transport = "argv_inline" if "adapter" not in invocation and PLACEHOLDER in invocation["argv"] else "env_file"
    attempt_id = str(uuid.uuid4())
    context = task_context(core.store, project, task, {"attempt_id": attempt_id,
        "workspace": task.get("workspace", project["workspace"]), "context_transport": transport})
    return {"attempt_id": attempt_id, "context_transport": transport, "invocation": invocation,
            "content": canonical(context), "task_record_revision": task["revision"],
            "workspace_binding": registered_checkout_digest(project),
            "spec_profile_revision": project["spec_profile"]["profile_revision"], "target_branch": project["target_branch"],
            "context_budget_bytes": context["context_budget_bytes"], "dependencies": context["dependencies"],
            "oracle_revision": context["inputs"].get("oracle_revision")}


def validate_launch_workspace(core, scope, attempt):
    task = core.task(scope, attempt["task_id"])
    if task["kind"] in {"change", "document"} or task.get("workspace") or (task["role"] == "test" and task["kind"] == "verification"):
        prior = any(a["task_id"] == task["task_id"] and a["task_revision"] == task["task_revision"]
                    and a["attempt_id"] != attempt["attempt_id"] and a.get("began_at")
                    for a in core.store.find(scope, "attempt"))
        project = core.project(scope)
        sync_head = (task.get("phase_sync") or {}).get("head_sha") if not prior else None
        receipt = validate_workspace(project, task, allow_advanced=prior, initial_head=sync_head)
        require(attempt["workspace"] == receipt["workspace"], "WORKSPACE_CONFLICT", "Launch plan uses another workspace")
        return project["workspace"], project["epoch"], task["task_id"], task["revision"]


def _strings(values):
    return isinstance(values, list) and all(isinstance(value, str) and value.strip() for value in values)


def prepare_dispatch(core, scope, payload, daemon_managed):
    task, project = core.task(scope, payload["task_id"]), core.project(scope)
    wp = payload.get("workspace_prepare")
    if wp is not None:
        require(isinstance(wp, dict) and wp.keys() == {"branch", "base_commit"}
                and all(isinstance(value, str) and value.strip() for value in wp.values()),
                "INPUT_INVALID", "Workspace preparation requires branch and base_commit")
    recovered_wp = False
    if wp is not None and task.get("workspace"):
        expected_branch = _branch_ref(wp["branch"])
        require(task.get("worktree_branch") == expected_branch and task.get("worktree_base_commit") == wp["base_commit"],
                "WORKSPACE_CONFLICT", "Task workspace is already bound to a different branch or base commit")
        if task["task_revision"] == payload.get("expected_revision", -1) + 1:
            receipt = workspace_receipt(
                core.store,
                scope,
                {
                    "task_id": task["task_id"],
                    "expected_revision": payload["expected_revision"],
                    "branch": expected_branch,
                    "base_commit": wp["base_commit"],
                },
                stages.run_id(project),
            )
            if receipt is not None:
                recovered_wp = True
    if not recovered_wp:
        require_ready(task, payload)
    else:
        require(task["state"] == "READY" and not task.get("pending_change_id"), "STATE_CONFLICT", "Task is not ready")
    require(not any(a["task_id"] == task["task_id"] and stages.attempt_open(a)
                    for a in core.store.find(scope, "attempt")), "STATE_CONFLICT", "Task already has an unresolved attempt")
    require_private_home(core.store.root)
    candidates = core.candidates(task["role"], payload["config_groups"], project=project, task=task,
                                 constraints=payload.get("constraints"))
    cross = len(candidates["config_groups"]) > 1
    require(not cross or (payload.get("allow_cross_group") is True and project["policy"].get("allow_cross_group") is True),
            "PERMISSION_REQUIRED", "Cross-group fallback is not authorized")
    options = {candidate["option_id"]: candidate for candidate in candidates["candidates"]}
    if "ordered_option_ids" in payload:
        option_ids = payload["ordered_option_ids"]
        require(_strings(option_ids) and len(option_ids) > 0 and len(set(option_ids)) == len(option_ids),
                "INPUT_INVALID", "Unique nonempty option chain required")
    else:
        option_ids = list(options)
        require(option_ids, "RESOURCE_UNAVAILABLE", "No available role candidates")
    require(all(option_id in options for option_id in option_ids),
            "RESOURCE_UNAVAILABLE", "Chain must contain available role candidates")
    per_candidate = payload.get("max_attempts_per_candidate", 3)
    require(type(per_candidate) is int and per_candidate > 0, "INPUT_INVALID", "Positive candidate attempt limit required")
    maximum = payload.get("max_total_attempts", len(option_ids) * per_candidate)
    require(type(maximum) is int and 0 < maximum <= len(option_ids) * per_candidate,
            "INPUT_INVALID", "Attempt budget must be positive and bounded by chain")
    option = options[option_ids[0]]
    entry = option["entry"]
    invocation = payload.get("invocation")
    if invocation is None:
        harness = entry["harness"]
        adapter = _ADAPTER_BY_HARNESS.get(harness)
        invocation = ({"mode": "cli", "adapter": adapter, "harness_family": harness} if adapter else
                      {"mode": "native", "tool": "invoke_subagent", "arguments": {"task_id": task["task_id"]},
                       "harness_family": harness})
    reserve = {"task_id": task["task_id"], "expected_revision": task["task_revision"], "invocation": invocation,
               "requested_model": entry["model"], "requested_effort": entry.get("effort")}
    # Pre-validate invocation shape and task eligibility before any disk worktree creation.
    probe_context = prepare_context(core, project, task, reserve)
    probe_inv = probe_context["invocation"]
    if probe_inv["mode"] == "native":
        require(isinstance(probe_inv.get("tool"), str) and bool(probe_inv.get("tool"))
                and isinstance(probe_inv.get("arguments"), dict),
                "LAUNCH_PLAN_INVALID", "Native invocation requires tool and arguments")
    probe_chain = {"allow_cross_group": cross, "constraints": candidates["constraints"],
                   "max_total_attempts": maximum, "max_attempts_per_candidate": per_candidate}
    core._eligibility(scope, task, probe_chain, option, probe_context["attempt_id"], probe_inv)
    if wp is not None and not task.get("workspace"):
        prepare_workspace(core.store, scope, task["task_id"], expected_revision=task["task_revision"],
                          branch=wp["branch"], base_commit=wp["base_commit"], expected_run_id=payload.get("run_id"))
        task = core.task(scope, task["task_id"])
    reserve["expected_revision"] = task["task_revision"]
    context = prepare_context(core, project, task, reserve)
    workspace_version = None
    if context["invocation"]["mode"] == "cli":
        workspace_version = validate_launch_workspace(core, scope, {
            "task_id": task["task_id"], "task_revision": task["task_revision"],
            "attempt_id": context["attempt_id"], "workspace": task.get("workspace", project["workspace"]),
        })
    return candidates["candidate_set_id"], option_ids, reserve, context, daemon_managed, workspace_version


def launch_payload(scope, attempt, prefix):
    return {"scope_id": scope, "request_id": f"{prefix}:{attempt['attempt_id']}", "attempt_id": attempt["attempt_id"],
            "expected_revision": attempt["revision"], "ticket": attempt["ticket"], "plan_digest": attempt["plan_digest"],
            **({"run_id": attempt["run_id"]} if "run_id" in attempt else {})}


def task_dispatch(core, scope, payload, caller, prepared):
    candidate_set, option_ids, reserve, context, daemon_managed, _ = prepared
    per_candidate = payload.get("max_attempts_per_candidate", 3)
    maximum = payload.get("max_total_attempts", len(option_ids) * per_candidate)
    chain = core.subagent_plan_chain(scope, {
        "selection_reason": "task.dispatch",
        "max_attempts_per_candidate": per_candidate,
        "max_total_attempts": maximum,
        **payload,
        "expected_revision": reserve["expected_revision"],
        "ordered_option_ids": option_ids,
        "source_candidate_set_id": candidate_set,
    }, caller)
    attempt = core.subagent_reserve(scope, {**reserve, "chain_id": chain["chain_id"]}, caller, prepared_context=context)
    action = None
    if attempt["state"] == "QUEUED":
        state = "QUEUED"
    elif attempt["invocation"]["mode"] == "native":
        state = "AWAITING_HOST_LAUNCH"
        action = {"action": "native_launch_and_bind", "begin_command": "subagent.begin",
                  "begin_payload": launch_payload(scope, attempt, "dispatch-begin"),
                  "bind_command": "subagent.bind", "context_ref": attempt["context_ref"]}
    else:
        attempt = core.subagent_start(scope, launch_payload(scope, attempt, "dispatch-start"), caller)
        state = "STARTING"
    return {"dispatch_id": chain["chain_id"], "task_id": attempt["task_id"], "chain_id": chain["chain_id"],
            "attempt_id": attempt["attempt_id"], "dispatch_state": state, "attempt": attempt,
            "workspace": attempt["workspace"], "host_action": action}


def wait_timeout(payload):
    timeout = payload.get("timeout_seconds", 30.0)
    require(0 <= timeout <= 300, "INPUT_INVALID", "timeout_seconds must be 0..300")
    return timeout


def project_wait(core, scope, payload, caller):
    include_authority = payload.get("include_authority", False)
    require(not (scope == "authority" or bool(include_authority)) or (caller.role == "operator" and not caller.delegated),
            "PERMISSION_REQUIRED", "Authority events require operator access")
    wait_timeout(payload)
    limit = payload.get("limit", 100)
    require(type(limit) is int and 1 <= limit <= 500, "INPUT_INVALID", "limit must be 1..500")
    filters = [payload.get(key, []) for key in ("event_types", "task_ids", "attempt_ids")]
    require(all(_strings(values) for values in filters), "INPUT_INVALID", "Event filters require string arrays")
    kinds, tasks, attempts = map(set, filters)
    session_id = payload.get("session_id")
    ack_consumed = bool(payload.get("ack_consumed", False))
    if ack_consumed:
        require(bool(session_id), "INPUT_INVALID", "ack_consumed requires session_id")
        require(not (kinds or tasks or attempts), "INPUT_INVALID",
                "ack_consumed cannot be combined with event filters")
    db = core.store.db
    with _transaction(db, write=False):
        session = core._owned_session(scope, session_id, caller) if session_id else None
        cursor = payload.get("after_cursor", session["consumed_cursor"] if session else 0)
        require(type(cursor) is int and cursor >= 0, "INPUT_INVALID", "Nonnegative cursor required")
        scopes = (scope, "authority" if include_authority else scope)
        global_last = db.execute("SELECT max(seq) FROM events").fetchone()[0]
        last = db.execute("SELECT max(seq) FROM events WHERE scope IN (?,?)", scopes).fetchone()[0]
        gap = cursor > 0 and (
            global_last is None
            or cursor > global_last
            or db.execute("SELECT 1 FROM events WHERE seq=?", (cursor,)).fetchone() is None
        )
        events = []
        if not gap:
            for row in db.execute("SELECT seq,kind,data FROM events WHERE scope IN (?,?) AND seq>? ORDER BY seq",
                                  (*scopes, cursor)):
                data = json.loads(row["data"])
                if ((not kinds or row["kind"] in kinds) and (not tasks or data.get("task_id") in tasks)
                        and (not attempts or (data.get("attempt_id") or data.get("operation_id")) in attempts)):
                    events.append({"seq": row["seq"], "kind": row["kind"], "data": data})
                    if len(events) == limit:
                        break
        latest = max(last or 0, global_last or 0) if gap else (last or 0)
        next_cursor = events[-1]["seq"] if events else (latest if gap else cursor)
    if events and session_id and ack_consumed:
        with _transaction(db, write=True):
            latest_session = core._owned_session(scope, session_id, caller)
            if next_cursor > latest_session["consumed_cursor"]:
                core.save(scope, "session", session_id, {**latest_session, "consumed_cursor": next_cursor})
    return {"scope_id": scope, "events": events, "after_cursor": cursor, "next_cursor": next_cursor,
            "latest_cursor": max(latest, next_cursor), "matched": bool(events), "timed_out": not events and not gap,
            "gap_detected": gap, "snapshot_required": gap, "stopped": False}


_REVIEWERS = {"Gemini": {"GPT"}, "GPT": {"Gemini"}, "Claude": {"GPT", "Gemini"}}
_PASSING = {"PASS", "PASS_WITH_MINOR_NOTES"}


def _target_sha(value):
    require(isinstance(value, str) and bool(re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", value)),
            "INPUT_INVALID", "Provide a full Git commit SHA")
    return value.lower()


def record_local_review(core, scope, payload):
    target_sha = _target_sha(payload["target_sha"])
    authors, sessions = payload["author_families"], payload["author_sessions"]
    require(_strings(authors) and authors and set(authors) <= _REVIEWERS.keys() and _strings(sessions) and sessions
            and _strings(payload.get("task_ids", [])), "INPUT_INVALID", "Provide author families and sessions")
    reviewer, reviewer_session = payload["reviewer_family"], payload["reviewer_session"]
    require(payload["independent_readonly"] is True and reviewer_session not in sessions
            and any(reviewer in _REVIEWERS[author] for author in authors), "CROSS_REVIEW_VIOLATION",
            "Review requires an independent read-only session and an eligible reviewer family")
    require(payload["outcome"] in _PASSING | {"CHANGES_REQUESTED"}, "INPUT_INVALID", "Invalid local review outcome")
    core.store.object_get(scope, payload["evidence_ref"])
    record = {key: value for key, value in payload.items() if key not in {"scope_id", "request_id"}}
    record["target_sha"] = target_sha
    return core.store.put(scope, "local_review", payload["review_id"], record, None)


def _evaluate_reviews(target, reviews, contributions):
    target = _target_sha(target)
    matching = [review for review in reviews if str(review.get("target_sha", "")).lower() == target]
    if contributions is None:
        contributions = {}
        for review in matching:
            scope_authors = contributions.setdefault(review["scope_label"], {})
            for family in review["author_families"]:
                existing = scope_authors.setdefault(family, [])
                for sess in review.get("author_sessions", []):
                    if sess not in existing:
                        existing.append(sess)
    coverage = []
    scope_ok = {}
    for label, authors in contributions.items():
        require(isinstance(authors, dict) and authors, "INPUT_INVALID", "Each contribution scope requires authors")
        scope_sessions = set()
        for family, sessions in authors.items():
            require(family in _REVIEWERS and _strings(sessions), "INPUT_INVALID", "Invalid contribution provenance")
            scope_sessions.update(sessions)
        scope_covered = True
        for family, sessions in authors.items():
            passing = [
                review["review_id"] for review in matching if review["scope_label"] == label
                and review.get("independent_readonly") is True
                and review["outcome"] in _PASSING
                and family in review["author_families"]
                and review["reviewer_family"] in _REVIEWERS[family]
                and review["reviewer_session"] not in scope_sessions
                and set(sessions) <= set(review["author_sessions"])
            ]
            blocking = [
                review["review_id"] for review in matching if review["scope_label"] == label
                and review.get("independent_readonly") is True
                and review["outcome"] == "CHANGES_REQUESTED"
                and family in review["author_families"]
                and review["reviewer_family"] in _REVIEWERS[family]
                and review["reviewer_session"] not in scope_sessions
                and (not sessions or bool(set(sessions) & set(review["author_sessions"])))
            ]
            item_covered = bool(passing) and not blocking
            if not item_covered:
                scope_covered = False
            coverage.append({
                "scope_label": label, "author_family": family,
                "review_ids": passing if item_covered else [],
                "blocking_review_ids": blocking,
            })
        scope_ok[label] = scope_covered
    covered_scopes = [label for label, ok in scope_ok.items() if ok]
    pending_scopes = [label for label, ok in scope_ok.items() if not ok]
    covered = bool(coverage) and not pending_scopes
    return {
        "target_sha": target, "status": "review_covered" if covered else "review_pending",
        "coverage": coverage, "covered_scopes": covered_scopes, "pending_scopes": pending_scopes,
    }


def evaluate_local_review(core, scope, payload):
    core.project(scope)
    return _evaluate_reviews(payload["target_sha"], core.store.find(scope, "local_review"), payload.get("contributions"))


def _fields(record, *keys):
    return {key: record[key] for key in keys if key in record}


def _brief_view(value):
    if isinstance(value, dict):
        return {key: _brief_view(item) for key, item in value.items()
                if key.lower().replace("-", "_") not in SENSITIVE_FIELD_NAMES
                and not key.lower().endswith(("_token", "_api_key", "_secret", "_password"))}
    if isinstance(value, list):
        return [_brief_view(item) for item in value]
    if isinstance(value, str):
        cleaned = redact_text(value, request_secrets.get())
        return _SECRET_TEXT.sub(b"[REDACTED]", cleaned.encode("utf-8", errors="surrogatepass")).decode("utf-8", errors="surrogatepass")
    return value


def _resource_summary(core):
    status = core.resource_status if isinstance(core.resource_status, dict) else {}
    snapshot = status.get("snapshot") if isinstance(status.get("snapshot"), dict) else None
    all_attempts = core.store.all("attempt")
    active_count = sum(1 for _, a in all_attempts if stages.attempt_active(a))
    queued_count = sum(1 for _, a in all_attempts if a.get("state") == "QUEUED")
    groups = {}
    if snapshot is not None:
        for name, group in (snapshot.get("groups") or {}).items():
            g_attempts = [a for _, a in all_attempts if a.get("config_group") == name]
            reserved = sum(1 for a in g_attempts if a.get("state") == "RESERVED")
            confirmed_active = sum(1 for a in g_attempts if a.get("state") in {"RUNNING", "WAITING_INPUT", "CANCEL_REQUESTED"})
            unknown_active = sum(1 for a in g_attempts if a.get("state") in {"STARTING", "SUSPECT", "LOST"} and stages.attempt_active(a))
            queued = sum(1 for a in g_attempts if a.get("state") == "QUEUED")
            max_c = group.get("maxConcurrent", 0)
            host_r = group.get("hostReserve", 0)
            enabled = group.get("enabled", True)
            eff = group.get("effective_cap", 0 if not enabled else max(0, max_c - host_r))
            groups[name] = {
                "enabled": enabled, "maxConcurrent": max_c, "hostReserve": host_r, "effective_cap": eff,
                "reserved": reserved, "confirmed_active": confirmed_active, "unknown_active": unknown_active,
                "queued": queued, "available_for_admission": max(0, eff - reserved - confirmed_active - unknown_active),
                "quota_source": "unknown",
            }
    return {
        "quota_source": "unknown",
        "loaded": bool(status.get("loaded", snapshot is not None)),
        "configuration_revision": snapshot.get("configuration_revision") if snapshot else status.get("configuration_revision"),
        "source_schema": snapshot.get("source_schema") if snapshot else None,
        "active_attempts": active_count,
        "queued_attempts": queued_count,
        "groups": groups,
    }


def _cli_command(command, payload_dict):
    encoded = json.dumps(payload_dict, ensure_ascii=False, separators=(",", ":"))
    return f"deliveryctl {command} --payload {shlex.quote(encoded)}"


def _oracle_required(store, project, task):
    if task.get("role") != "develop" or task.get("kind") != "change":
        return False
    try:
        profile = task_profile(store, project, task)
    except (DeliveryError, KeyError, TypeError):
        profile = project.get("spec_profile") or {}
    return bool(profile.get("oracle_required_before_delegated_implementation", True))


def _is_frozen_oracle(oracle):
    return (
        isinstance(oracle, dict)
        and oracle.get("state") not in {"draft", "rejected"}
        and not oracle.get("blocking_reasons")
    )


def _task_has_frozen_oracle(task, oracles_by_id):
    oracle_id = task.get("oracle_ref")
    if not oracle_id or task.get("policy_revalidation"):
        return False
    oracle = oracles_by_id.get(oracle_id)
    if not _is_frozen_oracle(oracle):
        return False
    task_ids = oracle.get("task_ids")
    if task_ids is not None and task["task_id"] not in task_ids:
        return False
    return oracle.get("effective_specs_digest") == task.get("effective_specs_digest")


def _first_output_ref(store, scope, task):
    manifest_ref = task.get("output_manifest_ref")
    if not isinstance(manifest_ref, str) or not manifest_ref:
        return None
    try:
        manifest = json.loads(store.object_get(scope, manifest_ref))
    except (DeliveryError, ValueError, TypeError):
        return None
    outputs = manifest.get("outputs") if isinstance(manifest, dict) else None
    if not isinstance(outputs, list):
        return None
    for item in outputs:
        if isinstance(item, dict) and item.get("kind") == "object":
            ref = item.get("ref")
            if isinstance(ref, str) and ref.strip():
                return ref.strip()
    for item in outputs:
        if isinstance(item, dict):
            ref = item.get("ref")
            if isinstance(ref, str) and ref.strip():
                return ref.strip()
    return None


def _next_oracle_id(oracles_by_id):
    version = 1
    while f"oracle-v{version}" in oracles_by_id:
        version += 1
    return f"oracle-v{version}"


def _ready_task_sort_key(task):
    role = task.get("role")
    kind = task.get("kind")
    if role == "test" and kind == "analysis":
        return 0
    if role == "test":
        return 1
    if role == "develop":
        return 2
    return 3


def _matching_verifications(verifications, dev_task):
    dev_id = dev_task["task_id"]
    dev_attempt = dev_task.get("current_attempt_id")
    dev_output = dev_task.get("output_manifest_ref")
    matches = []
    for record in verifications:
        if record.get("develop_task_id") != dev_id:
            continue
        rec_attempt = record.get("develop_attempt_id")
        rec_output = record.get("develop_output_ref")
        if dev_attempt and rec_attempt:
            if rec_attempt == dev_attempt:
                matches.append(record)
        elif dev_output and rec_output and rec_output == dev_output:
            matches.append(record)
    return matches


def _failed_verification_detail(record):
    failure_class = record.get("failure_class") or "VERIFICATION_FAILED"
    failed_cases = [str(case).strip() for case in (record.get("failed_cases") or []) if str(case).strip()]
    missing_cases = [str(case).strip() for case in (record.get("missing_required_cases") or []) if str(case).strip()]
    if failed_cases:
        shown = ", ".join(failed_cases[:3])
        if len(failed_cases) > 3:
            shown += f" 等共 {len(failed_cases)} 项"
        return f"{failure_class}: {shown}"
    if missing_cases:
        shown = ", ".join(missing_cases[:3])
        if len(missing_cases) > 3:
            shown += f" 等共 {len(missing_cases)} 项"
        return f"{failure_class} (missing: {shown})"
    return str(failure_class)


def _attempt_confirmed_succeeded(attempt_by_id, task):
    attempt_id = task.get("current_attempt_id")
    if not attempt_id:
        return False
    attempt = attempt_by_id.get(attempt_id)
    return (
        isinstance(attempt, dict)
        and attempt.get("state") == "SUCCEEDED"
        and attempt.get("terminal_confirmed") is True
        and attempt.get("task_id") == task.get("task_id")
        and attempt.get("task_revision") == task.get("task_revision")
    )


def _git_output_base_commit(store, scope, task):
    commits = task.get("verified_git_commits") or []
    manifest_ref = task.get("output_manifest_ref")
    if not commits or not manifest_ref:
        return None
    commit = commits[-1]
    try:
        manifest = json.loads(store.object_get(scope, manifest_ref))
    except (DeliveryError, ValueError, TypeError):
        return None
    outputs = manifest.get("outputs") if isinstance(manifest, dict) else None
    if not isinstance(outputs, list):
        return None
    for item in outputs:
        if isinstance(item, dict) and item.get("source_kind") == "git_commit" and item.get("commit") == commit:
            ref = item.get("ref")
            if not isinstance(ref, str) or not ref:
                continue
            try:
                receipt = json.loads(store.object_get(scope, ref))
            except (DeliveryError, ValueError, TypeError):
                continue
            base = receipt.get("base_commit") if isinstance(receipt, dict) else None
            if receipt.get("commit") == commit and isinstance(base, str) and base.strip():
                return base
    return None


def _default_base_commit(project, tasks):
    for task in tasks:
        base = task.get("worktree_base_commit")
        if isinstance(base, str) and base.strip():
            return base
    workspace = project.get("workspace")
    if isinstance(workspace, str) and workspace.strip():
        import subprocess
        try:
            proc = subprocess.run(
                ["git", "-C", workspace, "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            sha = proc.stdout.strip()
            if proc.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", sha):
                return sha
        except (OSError, subprocess.SubprocessError):
            pass
    return "<base-commit>"


def _eligible_verify_test_task(store, scope, tasks, dev_task, attempt_by_id):
    dev_base = _git_output_base_commit(store, scope, dev_task)
    if not dev_base:
        return None
    candidates = []
    dev_oracle_ref = dev_task.get("oracle_ref")
    for task in tasks:
        if (
            task.get("role") != "test"
            or task.get("state") not in {"OUTPUT_READY", "DONE"}
            or task.get("kind") in {"analysis", "document", "release-operation"}
            or task.get("pending_change_id")
            or task.get("policy_revalidation")
            or task.get("baseline_ref") != dev_task.get("baseline_ref")
            or task.get("effective_specs_digest") != dev_task.get("effective_specs_digest")
            or not task.get("verified_git_commits")
            or not _attempt_confirmed_succeeded(attempt_by_id, task)
        ):
            continue
        test_oracle_ref = task.get("oracle_ref")
        if test_oracle_ref and test_oracle_ref != dev_oracle_ref:
            continue
        if _git_output_base_commit(store, scope, task) != dev_base:
            continue
        candidates.append(task)
    if not candidates:
        return None
    candidates.sort(key=lambda task: (0 if task.get("kind") == "verification" else 1))
    return candidates[0]


_UNTERMINATED_SECRET_RE = re.compile(
    r'(?i)(["\']?(?:password|passwd|secret|client_secret|token|coco_token|github_token|gh_token|'
    r'access_token|api_key|private_key|access_key|authorization|bearer|credential)["\']?'
    r'\s*[:=]\s*)(?:"((?:\\.|[^"\r\n])*)(?=\r?$)|\'((?:\\.|[^\'\r\n])*)(?=\r?$))',
    re.MULTILINE,
)


def _scrub_unterminated_secrets(text):
    return _UNTERMINATED_SECRET_RE.sub(
        lambda match: match.group(1) + ('"' if match.group(2) is not None else "'") + "[REDACTED]",
        text,
    )


def _resolve_oracle_preview(store, scope, oracle, *, max_chars=600):
    content_ref = oracle.get("oracle_content_ref")
    if not isinstance(content_ref, str) or not content_ref.strip():
        return None, None
    content_ref = content_ref.strip()
    try:
        raw = store.object_get(scope, content_ref)
    except (DeliveryError, OSError):
        return content_ref, None
    document_ref = content_ref
    doc_raw = raw
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict) and parsed.get("kind") == "git_commit" and isinstance(parsed.get("objects"), list):
        for item in parsed["objects"]:
            if isinstance(item, dict) and item.get("kind") == "patch":
                patch_ref = item.get("ref")
                if isinstance(patch_ref, str) and patch_ref.strip():
                    document_ref = patch_ref.strip()
                    try:
                        doc_raw = store.object_get(scope, document_ref)
                    except (DeliveryError, OSError):
                        return document_ref, None
                    break
    text = doc_raw.decode("utf-8", errors="replace")
    scrubbed = _scrub_unterminated_secrets(_brief_view(text)).strip()
    if len(scrubbed) > max_chars:
        preview = scrubbed[:max_chars].rstrip() + "..."
    else:
        preview = scrubbed
    return document_ref, preview


def project_brief(core, scope, payload):
    store = core.store
    with _transaction(store.db):
        project = core.project(scope)
        tasks = store.find(scope, "task")
        oracles = store.find(scope, "oracle")
        attempts = store.find(scope, "attempt")
        verifications = store.find(scope, "local_verification")
        reviews = store.find(scope, "local_review")
        candidates = store.find(scope, "candidate")
        controls = {record["candidate_id"]: record for record in store.find(scope, "candidate_control")}
        approvals = {record.get("authority_ref"): record for record in store.find(scope, "approval")}
        unknown = list(store.db.execute("SELECT id, kind FROM outbox WHERE scope=? AND status='UNKNOWN'", (scope,)))
    summary = _fields(project, "project_id", "name", "state", "control_status", "target_branch", "baseline_ref")
    summary.setdefault("name", scope)
    summary.setdefault("state", project.get("control_status", "UNKNOWN"))
    summary.update(run_id=stages.run_id(project))
    gaps, decisions = [], []
    if summary["state"] == "DRAFT":
        decisions.append({"code": "BASELINE_CONFIRMATION_REQUIRED"})
    for oracle in oracles:
        if oracle.get("state") == "draft":
            gaps.append({"code": "DRAFT_ORACLE_UNREVIEWED", "oracle_id": oracle["oracle_id"]})
            decisions.append({"code": "ORACLE_LEADER_REVIEW_REQUIRED", "oracle_id": oracle["oracle_id"]})
    for task in tasks:
        if (task.get("delivery_outcome") == "ready_for_human_pr_merge"
                and task["state"] not in {"SUPERSEDED", "CANCELLED"}):
            decisions.append({"code": "HUMAN_PR_MERGE_REQUIRED", "task_id": task["task_id"]})
        code = None
        if (task.get("delivery_outcome") == "local_verified_remote_target_pending"
                and task["state"] not in {"DONE", "SUPERSEDED", "CANCELLED"}):
            code = "LOCAL_VERIFIED_REMOTE_PENDING"
        elif task["state"] == "OUTPUT_READY":
            code = "TASK_AWAITING_VERIFICATION"
        elif task["state"] == "BLOCKED":
            code = "TASK_BLOCKED"
        if code:
            gaps.append({"code": code, "task_id": task["task_id"]})
    for attempt in attempts:
        if attempt.get("state") == "SUSPECT" and attempt.get("attempt_id"):
            gaps.append({"code": "ATTEMPT_SUSPECT", "attempt_id": attempt["attempt_id"]})
            decisions.append({"code": "SUSPECT_OPERATOR_RECONCILIATION_REQUIRED", "attempt_id": attempt["attempt_id"]})
    for operation in unknown:
        gaps.append({"code": "OUTBOX_OPERATION_UNKNOWN", "operation_id": operation["id"]})
        if operation["kind"] == "workspace.prepare":
            decisions.append({
                "code": "UNKNOWN_LOCAL_WORKSPACE_RECONCILIATION_REQUIRED",
                "operation_id": operation["id"],
            })
        else:
            decisions.append({
                "code": "UNKNOWN_REMOTE_RECONCILIATION_REQUIRED",
                "operation_id": operation["id"],
            })
    candidate_evaluations = []
    for candidate in candidates:
        candidate_id = candidate["candidate_id"]
        control = controls.get(candidate_id)
        if not control:
            decisions.append({"code": "CANDIDATE_HUMAN_ACCEPTANCE_REQUIRED", "candidate_id": candidate_id})
        elif (approvals.get(control.get("acceptance_ref"), {}).get("decision") == "accepted_hold"
              and not control.get("release_approval_ref")):
            decisions.append({"code": "RELEASE_APPROVAL_REQUIRED", "candidate_id": candidate_id})
        try:
            evaluation = evaluate_candidate_in_store(
                store, scope, candidate_id, {"scope_id": scope, "candidate_id": candidate_id, "target": "Release"},
            )
        except DeliveryError as exc:
            evaluation = {
                "candidate_id": candidate_id,
                "target": "Release",
                "eligible": False,
                "verdict": "candidate_binding_mismatch",
                "hold": False,
                "binding": {"project_id": scope, "candidate_id": candidate_id},
                "asset_digests_verified": False,
                "effective_decision_ids": [],
                "blocking_reasons": [str(exc)],
            }
        candidate_evaluations.append(evaluation)
    cross_review = None
    if "target_sha" in payload:
        cross_review = _evaluate_reviews(payload["target_sha"], reviews, payload.get("contributions"))
        if cross_review["status"] == "review_pending":
            gaps.append({"code": "CROSS_REVIEW_PENDING"})

    active_tasks = [
        task for task in tasks
        if task.get("state") not in {"SUPERSEDED", "CANCELLED"}
    ]
    local_delivery_complete = (
        summary["state"] == "EXECUTING"
        and bool(active_tasks)
        and all(
            task.get("state") == "DONE"
            and (
                task.get("completion_tier") == "local"
                or task.get("delivery_outcome") == "completed_local"
            )
            for task in active_tasks
        )
        and not gaps
        and not decisions
    )
    summary["local_delivery_complete"] = local_delivery_complete

    resource_summary = _resource_summary(core)
    enabled_groups = [
        name for name, info in (resource_summary.get("groups") or {}).items()
        if info.get("enabled", True)
    ]
    default_group = enabled_groups[0] if enabled_groups else "<group>"

    next_actions = []
    run_id = summary["run_id"]
    if summary["state"] == "DRAFT":
        next_actions.append({
            "code": "CONFIRM_BASELINE",
            "summary": "项目尚未确认需求基线（DRAFT），请先通过 baseline.confirm 确认需求基线",
            "command": _cli_command(
                "baseline.confirm",
                {
                    "scope_id": scope,
                    "run_id": run_id,
                    "request_id": "baseline-1",
                    "expected_revision": project.get("baseline_revision", 0),
                    "baseline": {"requirements": ["..."]},
                    "raw_message": "Approve baseline",
                    "actor_id": "owner",
                },
            ),
        })
    elif summary["state"] == "BASELINED" and not tasks:
        next_actions.append({
            "code": "COMMIT_PLAN",
            "summary": "尚未提交任务计划与验收依据（0 个任务、0 项 Oracle），请先通过 plan.commit 提交任务计划",
            "command": _cli_command(
                "plan.commit",
                {
                    "scope_id": scope,
                    "run_id": run_id,
                    "request_id": "plan-1",
                    "expected_revision": project.get("plan_revision", 0),
                    "baseline_ref": project.get("baseline_ref") or "",
                    "tasks": [
                        {
                            "task_id": "t-test",
                            "role": "test",
                            "kind": "verification",
                            "goal": "Define behavioral oracle and independent tests",
                            "owned_paths": ["tests"],
                            "dependencies": [],
                            "deliver_to": "local",
                        },
                        {
                            "task_id": "t-dev",
                            "role": "develop",
                            "kind": "change",
                            "goal": "Implement requested behavior against reviewed oracle",
                            "owned_paths": ["src"],
                            "dependencies": [],
                            "deliver_to": "local",
                        },
                    ],
                },
            ),
        })
    elif summary["state"] == "BASELINED" and tasks:
        next_actions.append({
            "code": "START_RUN",
            "summary": "任务计划已提交，请通过 run.start 启动项目执行",
            "command": _cli_command(
                "run.start",
                {
                    "scope_id": scope,
                    "run_id": run_id,
                    "request_id": "run-start-1",
                    "expected_revision": project.get("control_revision", 0),
                },
            ),
        })
    else:
        task_by_id = {task["task_id"]: task for task in tasks if "task_id" in task}
        oracles_by_id = {oracle["oracle_id"]: oracle for oracle in oracles if "oracle_id" in oracle}
        attempt_by_id = {attempt["attempt_id"]: attempt for attempt in attempts if "attempt_id" in attempt}
        open_attempt_tasks = {
            attempt["task_id"]
            for attempt in attempts
            if "task_id" in attempt and "state" in attempt and stages.attempt_open(attempt)
        }
        draft_oracles = [oracle for oracle in oracles if oracle.get("state") == "draft"]
        if draft_oracles:
            first_oracle = draft_oracles[0]
            next_actions.append({
                "code": "REVIEW_ORACLE",
                "summary": f"存在 {len(draft_oracles)} 项草稿 Oracle 等待 Leader 审阅，请执行 oracle.review",
                "command": _cli_command(
                    "oracle.review",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": "oracle-review-1",
                        "oracle_id": first_oracle["oracle_id"],
                        "expected_revision": first_oracle.get("revision", 1),
                        "review_ref": "<review-object-ref>",
                        "outcome": "accepted",
                    },
                ),
            })
        else:
            for oracle_task in tasks:
                if (
                    oracle_task.get("role") != "test"
                    or oracle_task.get("kind") != "analysis"
                    or oracle_task.get("state") != "OUTPUT_READY"
                    or oracle_task.get("pending_change_id")
                    or oracle_task.get("policy_revalidation")
                    or not oracle_task.get("current_attempt_id")
                ):
                    continue
                author_attempt_id = oracle_task["current_attempt_id"]
                author_attempt = attempt_by_id.get(author_attempt_id)
                if (
                    not author_attempt
                    or author_attempt.get("state") != "SUCCEEDED"
                    or author_attempt.get("task_revision") != oracle_task.get("task_revision")
                ):
                    continue
                if any(
                    o.get("author_attempt_id") == author_attempt_id and o.get("state") == "rejected"
                    for o in oracles
                ):
                    continue
                specs_digest = oracle_task.get("effective_specs_digest")
                has_oracle_for_specs = any(
                    (o.get("state") == "draft" or _is_frozen_oracle(o))
                    and o.get("effective_specs_digest") == specs_digest
                    for o in oracles
                )
                active_devs_for_specs = [
                    task for task in tasks
                    if task.get("role") == "develop"
                    and task.get("kind") == "change"
                    and task.get("state") not in {"DONE", "SUPERSEDED", "CANCELLED"}
                    and not task.get("pending_change_id")
                    and not task.get("policy_revalidation")
                    and task.get("effective_specs_digest") == specs_digest
                ]
                unpinned_devs = [
                    task for task in active_devs_for_specs
                    if _oracle_required(store, project, task)
                    and not _task_has_frozen_oracle(task, oracles_by_id)
                ]
                if not unpinned_devs and has_oracle_for_specs:
                    continue
                content_ref = _first_output_ref(store, scope, oracle_task)
                if not content_ref:
                    continue
                target_task_ids = [
                    task["task_id"] for task in (unpinned_devs or active_devs_for_specs)
                ]
                register_payload = {
                    "scope_id": scope,
                    "run_id": run_id,
                    "request_id": "oracle-register-1",
                    "task_id": oracle_task["task_id"],
                    "expected_revision": oracle_task.get("task_revision", 1),
                    "author_attempt_id": author_attempt_id,
                    "oracle_id": _next_oracle_id(oracles_by_id),
                    "content_ref": content_ref,
                    "review_ref": "<review-ref-from-object.put>",
                }
                if target_task_ids:
                    register_payload["target_task_ids"] = target_task_ids
                next_actions.append({
                    "code": "REGISTER_ORACLE",
                    "summary": (
                        f"独立 Test 任务 {oracle_task['task_id']} 已提交 Oracle 产出，"
                        "请先写入审阅对象并通过 oracle.register 冻结后再派发 Develop"
                    ),
                    "command": _cli_command("oracle.register", register_payload),
                })
                break

        eligible_ready = []
        if summary["state"] == "EXECUTING" and summary.get("control_status", "RUNNING") == "RUNNING":
            for task in tasks:
                if (
                    task.get("state") != "READY"
                    or task.get("pending_change_id")
                    or task.get("policy_revalidation")
                    or task["task_id"] in open_attempt_tasks
                ):
                    continue
                deps = task.get("dependencies") or []
                if not all(
                    dep in task_by_id and dependency_satisfied(task_by_id[dep], task)
                    for dep in deps
                ):
                    continue
                if _oracle_required(store, project, task) and not _task_has_frozen_oracle(task, oracles_by_id):
                    continue
                eligible_ready.append(task)
            eligible_ready.sort(key=_ready_task_sort_key)
        if eligible_ready:
            first_ready = eligible_ready[0]
            dispatch_payload = {
                "scope_id": scope,
                "run_id": run_id,
                "request_id": "dispatch-1",
                "task_id": first_ready["task_id"],
                "expected_revision": first_ready.get("task_revision", 1),
                "config_groups": [default_group],
            }
            needs_workspace = (
                not first_ready.get("workspace")
                and (
                    first_ready.get("kind") in {"change", "document"}
                    or bool(first_ready.get("owned_paths"))
                    or (first_ready.get("role") == "test" and first_ready.get("kind") == "verification")
                )
            )
            if needs_workspace:
                dispatch_payload["workspace_prepare"] = {
                    "branch": f"coco/{first_ready['task_id']}",
                    "base_commit": _default_base_commit(project, tasks),
                }
            next_actions.append({
                "code": "DISPATCH_TASK",
                "summary": f"存在 {len(eligible_ready)} 项满足前置条件的就绪任务，建议先通过 task.dispatch 派发 {first_ready['task_id']}",
                "command": _cli_command("task.dispatch", dispatch_payload),
            })

        retry_failed_devs = []
        verify_pairs = []
        for task in tasks:
            if (
                task.get("state") != "OUTPUT_READY"
                or task.get("role") != "develop"
                or task.get("kind") != "change"
                or task.get("pending_change_id")
                or task.get("policy_revalidation")
            ):
                continue
            matched_vers = _matching_verifications(verifications, task)
            has_passed = any(record.get("status") == "PASSED" for record in matched_vers)
            if has_passed:
                continue
            failed_vers = [record for record in matched_vers if record.get("status") == "FAILED"]
            if failed_vers:
                retry_failed_devs.append((task, failed_vers[-1]))
                continue
            if not task.get("verified_git_commits") or not _attempt_confirmed_succeeded(attempt_by_id, task):
                continue
            if _oracle_required(store, project, task) and not _task_has_frozen_oracle(task, oracles_by_id):
                continue
            verify_test = _eligible_verify_test_task(store, scope, tasks, task, attempt_by_id)
            if verify_test is not None:
                verify_pairs.append((verify_test, task))

        if retry_failed_devs:
            failed_dev, failed_ver = retry_failed_devs[0]
            detail = _failed_verification_detail(failed_ver)
            budget_exhausted = False
            chain_id = failed_dev.get("current_chain_id")
            cur_attempt = attempt_by_id.get(failed_dev.get("current_attempt_id"))
            if chain_id and isinstance(cur_attempt, dict):
                try:
                    chain = store.get(scope, "chain", chain_id)
                except DeliveryError:
                    chain = None
                if isinstance(chain, dict):
                    prior = [
                        a for a in attempts
                        if a.get("task_id") == failed_dev["task_id"]
                        and a.get("task_revision") == failed_dev.get("task_revision")
                        and a.get("began_at")
                        and not a.get("not_started")
                    ]
                    same_opt = sum(1 for a in prior if a.get("option_id") == cur_attempt.get("option_id"))
                    chain_limit = chain.get("max_total_attempts", 1)
                    total_limit = min(task_attempt_limit(failed_dev) or chain_limit, chain_limit)
                    if (
                        len(prior) >= total_limit
                        or same_opt >= chain.get("max_attempts_per_candidate", 1)
                    ):
                        budget_exhausted = True
            retry_action = {
                "code": "RETRY_FAILED_VERIFICATION",
                "summary": (
                    f"任务 {failed_dev['task_id']} 当前产出的本地验收失败（{detail}），"
                    + (
                        "当前链重试预算已用尽，请先修订任务输入或提高 max_attempts_per_candidate/max_total_attempts 预算后再重试"
                        if budget_exhausted
                        else "请先通过 task.retry 退回修复后再重新验收"
                    )
                ),
                "command": _cli_command(
                    "task.retry",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": f"retry-{failed_dev['task_id']}-1",
                        "task_id": failed_dev["task_id"],
                        "expected_revision": failed_dev["revision"],
                        "reason": f"Fix local verification failure ({detail})",
                    },
                ),
            }
            if budget_exhausted:
                retry_action["retry_budget_exhausted"] = True
                retry_action["note"] = (
                    "当前执行链已达 max_attempts_per_candidate 或 max_total_attempts 上限，"
                    "直接调用 task.retry 会触发 RETRY_EXHAUSTED；请修订任务输入或以更高重试预算重新规划执行。"
                )
            next_actions.append(retry_action)

        if verify_pairs:
            verify_test, verify_dev = verify_pairs[0]
            next_actions.append({
                "code": "VERIFY_LOCAL",
                "summary": (
                    f"独立测试任务 {verify_test['task_id']} 与实现任务 {verify_dev['task_id']} "
                    "均已就绪，请执行 verification.local 组合验证"
                ),
                "command": _cli_command(
                    "verification.local",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": "verify-1",
                        "test_task_id": verify_test["task_id"],
                        "develop_task_id": verify_dev["task_id"],
                    },
                ),
            })

        completable_oracles = []
        for oracle_task in tasks:
            if (
                oracle_task.get("role") != "test"
                or oracle_task.get("kind") != "analysis"
                or oracle_task.get("state") != "OUTPUT_READY"
                or oracle_task.get("pending_change_id")
                or oracle_task.get("policy_revalidation")
                or oracle_task["task_id"] in open_attempt_tasks
                or not oracle_task.get("current_attempt_id")
                or "revision" not in oracle_task
            ):
                continue
            deps = oracle_task.get("dependencies") or []
            if not all(
                dep in task_by_id and dependency_satisfied(task_by_id[dep], oracle_task)
                for dep in deps
            ):
                continue
            author_attempt_id = oracle_task["current_attempt_id"]
            author_attempt = attempt_by_id.get(author_attempt_id)
            if (
                not author_attempt
                or author_attempt.get("state") != "SUCCEEDED"
                or author_attempt.get("task_revision") != oracle_task.get("task_revision")
            ):
                continue
            matched_oracle = None
            for oracle in oracles:
                if (
                    oracle.get("author_attempt_id") == author_attempt_id
                    and oracle.get("state") == "frozen"
                    and _is_frozen_oracle(oracle)
                    and oracle.get("effective_specs_digest") == oracle_task.get("effective_specs_digest")
                ):
                    review = oracle.get("review")
                    review_ref = review.get("evidence_ref") if isinstance(review, dict) else None
                    if (
                        isinstance(review, dict)
                        and review.get("outcome") == "accepted"
                        and isinstance(review_ref, str)
                        and review_ref.strip()
                    ):
                        matched_oracle = (oracle, review_ref.strip())
                        break
            if matched_oracle is not None:
                completable_oracles.append((oracle_task, matched_oracle[0], matched_oracle[1]))
        if completable_oracles:
            oracle_task, frozen_oracle, review_ref = completable_oracles[0]
            next_actions.append({
                "code": "COMPLETE_ORACLE_TASK",
                "summary": (
                    f"Oracle 任务 {oracle_task['task_id']} 已冻结（{frozen_oracle['oracle_id']}），"
                    "请执行 task.complete 完成任务收尾"
                ),
                "command": _cli_command(
                    "task.complete",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": f"complete-{oracle_task['task_id']}-1",
                        "task_id": oracle_task["task_id"],
                        "expected_revision": oracle_task["revision"],
                        "review_ref": review_ref,
                    },
                ),
            })

        blocked_tasks = [task for task in tasks if task.get("state") == "BLOCKED"]
        if blocked_tasks:
            next_actions.append({
                "code": "RESOLVE_BLOCKED_TASK",
                "summary": f"存在 {len(blocked_tasks)} 项阻塞任务，请查看状态并执行 task.retry 或 subagent.next_fallback",
                "command": _cli_command("project.status", {"scope_id": scope}),
            })
        suspect_attempts = [
            attempt for attempt in attempts
            if attempt.get("state") == "SUSPECT" and attempt.get("attempt_id")
        ]
        if suspect_attempts:
            first_suspect = suspect_attempts[0]
            next_actions.append({
                "code": "RECONCILE_SUSPECT",
                "summary": "存在 SUSPECT 状态执行，请由 operator 核实隔离后执行 subagent.reconcile_suspect",
                "command": _cli_command(
                    "subagent.reconcile_suspect",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": "reconcile-1",
                        "attempt_id": first_suspect["attempt_id"],
                        "expected_revision": first_suspect.get("revision", 1),
                        "resolution": "confirmed_terminated",
                        "isolation_attestation": "<attestation>",
                        "evidence_ref": "<object-ref>",
                    },
                ),
            })
        unknown_remote = [operation for operation in unknown if operation["kind"] != "workspace.prepare"]
        unknown_local = [operation for operation in unknown if operation["kind"] == "workspace.prepare"]
        if unknown_remote:
            next_actions.append({
                "code": "RECONCILE_UNKNOWN_REMOTE",
                "summary": f"存在 {len(unknown_remote)} 项未知状态的外部操作，请先只读对账再决定重试",
                "command": _cli_command("project.status", {"scope_id": scope}),
            })
        if unknown_local:
            next_actions.append({
                "code": "RECONCILE_UNKNOWN_LOCAL_WORKSPACE",
                "summary": f"存在 {len(unknown_local)} 项未知状态的本地工作区准备操作，请先核对工作区状态再决定重试",
                "command": _cli_command("project.status", {"scope_id": scope}),
            })

    task_views = [_fields(task, "task_id", "role", "kind", "state", "task_revision", "deliver_to",
                          "delivery_outcome", "completion_tier", "verified_output_ref", "completion_review_ref")
                  for task in tasks]
    verification_views = [_fields(record, "verification_id", "status", "evidence_ref", "delivery_outcome",
                                  "test_task_id", "develop_task_id", "combined_tree", "closed_task_ids",
                                  "failure_class", "exit_code", "command",
                                  "passed_cases", "failed_cases", "skipped_cases")
                          for record in verifications]
    details = None
    if payload.get("include_details"):
        oracle_details = []
        for record in oracles:
            doc_ref, preview = _resolve_oracle_preview(store, scope, record)
            oracle_details.append({
                **_fields(
                    record,
                    "oracle_id",
                    "state",
                    "revision",
                    "task_ids",
                    "author_attempt_id",
                    "oracle_content_ref",
                    "review",
                    "blocking_reasons",
                ),
                "oracle_document_ref": doc_ref,
                "oracle_preview": preview,
            })
        details = {
            "tasks_full": tasks,
            "oracles": oracle_details,
            "local_verifications": verification_views,
            "local_reviews": reviews,
            "candidates": [_fields(record, "candidate_id", "candidate_digest", "state", "revision",
                                   "commit_sha", "target_sha") for record in candidates],
        }
    markdown_lines = [
        f"# {summary['name']}",
        f"项目状态 **{summary['state']}**，共 {len(tasks)} 项任务、{len(oracles)} 项 Oracle。",
    ]
    if summary["state"] == "DRAFT":
        markdown_lines.append("当前尚未确认需求基线，下一步请执行 `baseline.confirm` 确认需求基线。")
    elif summary["state"] == "BASELINED" and not tasks:
        markdown_lines.append("尚未提交任务计划与验收依据（0 个任务、0 项 Oracle），下一步请执行 `plan.commit`。")
    elif summary["state"] == "BASELINED" and tasks:
        markdown_lines.append("任务计划已提交但尚未启动执行，下一步请执行 `run.start`。")
    elif local_delivery_complete:
        markdown_lines.append(
            "全部本地任务已完成（`completed_local`，`local_delivery_complete=true`）。"
            "项目顶层运行态保持 `EXECUTING`，以便继续通过 `change.propose` 追加二轮迭代，"
            "或进入候选验收与发布（`candidate.freeze` / 人工验收）。"
        )
    markdown_lines.append(f"技术证据缺口 {len(gaps)} 项，待人工决策 {len(decisions)} 项。")
    markdown = "\n\n".join(markdown_lines)
    return _brief_view({"project_summary": summary, "oracles": [_fields(record, "oracle_id", "state", "oracle_content_ref")
                                                    for record in oracles],
            "task_counts": dict(Counter(task["state"] for task in tasks)), "tasks": task_views,
            "verified_evidence": {"tasks": [task for task in task_views if task["state"] == "DONE"],
                                  "local_verifications": verification_views},
            "evidence_gaps": gaps, "pending_decisions": decisions, "next_actions": next_actions,
            "resource_summary": resource_summary,
            "candidate_evaluations": candidate_evaluations,
            "cross_review_summary": cross_review, "details": details, "markdown": markdown})
