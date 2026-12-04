"""Project-level dispatch, event waiting, and review evidence."""
from collections import Counter
import json
import re
import uuid

from adapters.cli_harnesses import _ADAPTER_BY_HARNESS, resolve_cli_invocation
from . import stages
from .command_contracts import SENSITIVE_FIELD_NAMES
from .context import PLACEHOLDER, task_context
from .errors import require
from .home_security import require_private_home
from .observability import request_secrets
from .recovery import _transaction
from .runner import redact_text
from .storage import canonical
from .workspaces import prepare_workspace, registered_checkout_digest, validate_workspace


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
    require_ready(task, payload)
    require(not any(a["task_id"] == task["task_id"] and stages.attempt_open(a)
                    for a in core.store.find(scope, "attempt")), "STATE_CONFLICT", "Task already has an unresolved attempt")
    require_private_home(core.store.root)
    candidates = core.candidates(task["role"], payload["config_groups"], project=project, task=task,
                                 constraints=payload.get("constraints"))
    options = {candidate["option_id"]: candidate for candidate in candidates["candidates"]}
    option_ids = payload.get("ordered_option_ids") or list(options)
    require(option_ids, "RESOURCE_UNAVAILABLE", "No available role candidates")
    require(_strings(option_ids) and len(set(option_ids)) == len(option_ids),
            "INPUT_INVALID", "Unique nonempty option chain required")
    require(all(option_id in options for option_id in option_ids),
            "RESOURCE_UNAVAILABLE", "Chain must contain available role candidates")
    entry = options[option_ids[0]]["entry"]
    invocation = payload.get("invocation")
    if invocation is None:
        harness = entry["harness"]
        adapter = _ADAPTER_BY_HARNESS.get(harness)
        invocation = ({"mode": "cli", "adapter": adapter, "harness_family": harness} if adapter else
                      {"mode": "native", "tool": "invoke_subagent", "arguments": {"task_id": task["task_id"]},
                       "harness_family": harness})
    reserve = {"task_id": task["task_id"], "expected_revision": payload["expected_revision"], "invocation": invocation,
               "requested_model": entry["model"], "requested_effort": entry.get("effort")}
    if "workspace_prepare" in payload:
        wp = payload["workspace_prepare"]
        require(wp.keys() == {"branch", "base_commit"} and all(isinstance(value, str) for value in wp.values()),
                "INPUT_INVALID", "Workspace preparation requires branch and base_commit")
        if not task.get("workspace"):
            prepare_workspace(core.store, scope, task["task_id"], expected_revision=task["task_revision"],
                              branch=wp["branch"], base_commit=wp["base_commit"], expected_run_id=payload.get("run_id"))
            task = core.task(scope, task["task_id"])
    reserve["expected_revision"] = task["task_revision"]
    return candidates["candidate_set_id"], option_ids, reserve, prepare_context(core, project, task, reserve), daemon_managed


def launch_payload(scope, attempt, prefix):
    return {"scope_id": scope, "request_id": f"{prefix}:{attempt['attempt_id']}", "attempt_id": attempt["attempt_id"],
            "expected_revision": attempt["revision"], "ticket": attempt["ticket"], "plan_digest": attempt["plan_digest"],
            **({"run_id": attempt["run_id"]} if "run_id" in attempt else {})}


def task_dispatch(core, scope, payload, caller, prepared):
    candidate_set, option_ids, reserve, context, daemon_managed = prepared
    chain = core.subagent_plan_chain(scope, {"selection_reason": "task.dispatch", **payload,
        "expected_revision": reserve["expected_revision"],
        "ordered_option_ids": option_ids, "source_candidate_set_id": candidate_set}, caller)
    attempt = core.subagent_reserve(scope, {**reserve, "chain_id": chain["chain_id"]}, caller, prepared_context=context)
    action = None
    if attempt["state"] == "QUEUED":
        state = "QUEUED"
    elif attempt["invocation"]["mode"] == "native":
        state = "AWAITING_HOST_LAUNCH"
        action = {"action": "native_launch_and_bind", "begin_command": "subagent.begin",
                  "begin_payload": launch_payload(scope, attempt, "dispatch-begin"),
                  "bind_command": "subagent.bind", "context_ref": attempt["context_ref"]}
    elif daemon_managed:
        state = "RESERVED_CLI"
    else:
        validate_launch_workspace(core, scope, attempt)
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
    require(not (scope == "authority" or include_authority) or caller.role == "operator",
            "PERMISSION_REQUIRED", "Authority events require operator access")
    wait_timeout(payload)
    limit = payload.get("limit", 100)
    require(type(limit) is int and 1 <= limit <= 500, "INPUT_INVALID", "limit must be 1..500")
    filters = [payload.get(key, []) for key in ("event_types", "task_ids", "attempt_ids")]
    require(all(_strings(values) for values in filters), "INPUT_INVALID", "Event filters require string arrays")
    kinds, tasks, attempts = map(set, filters)
    db = core.store.db
    session_id = payload.get("session_id")
    with _transaction(db, write=bool(session_id and payload.get("ack_consumed"))):
        session = core._owned_session(scope, session_id, caller) if session_id else None
        cursor = payload.get("after_cursor", session["consumed_cursor"] if session else 0)
        require(type(cursor) is int and cursor >= 0, "INPUT_INVALID", "Nonnegative cursor required")
        scopes = (scope, "authority" if include_authority else scope)
        first, last = db.execute("SELECT min(seq),max(seq) FROM events WHERE scope IN (?,?)", scopes).fetchone()
        gap = cursor > 0 and (last is None or cursor > last or
              (cursor < first and db.execute("SELECT 1 FROM events WHERE seq=?", (cursor,)).fetchone() is None))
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
        latest = last or 0
        next_cursor = events[-1]["seq"] if events else latest if gap else cursor
        if events and session and payload.get("ack_consumed") and next_cursor > session["consumed_cursor"]:
            core.save(scope, "session", session_id, {**session, "consumed_cursor": next_cursor})
    return {"scope_id": scope, "events": events, "after_cursor": cursor, "next_cursor": next_cursor,
            "latest_cursor": latest, "matched": bool(events), "timed_out": not events and not gap,
            "gap_detected": gap, "snapshot_required": gap, "stopped": False}


_REVIEWERS = {"Gemini": {"GPT"}, "GPT": {"Gemini"}, "Claude": {"GPT", "Gemini"}}
_PASSING = {"PASS", "PASS_WITH_MINOR_NOTES"}


def _target_sha(value):
    require(re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", value),
            "INPUT_INVALID", "Provide a full Git commit SHA")


def record_local_review(core, scope, payload):
    _target_sha(payload["target_sha"])
    authors, sessions = payload["author_families"], payload["author_sessions"]
    require(_strings(authors) and authors and set(authors) <= _REVIEWERS.keys() and _strings(sessions) and sessions
            and _strings(payload.get("task_ids", [])), "INPUT_INVALID", "Provide author families and sessions")
    reviewer, reviewer_session = payload["reviewer_family"], payload["reviewer_session"]
    require(payload["independent_readonly"] and reviewer_session not in sessions
            and any(reviewer in _REVIEWERS[author] for author in authors), "CROSS_REVIEW_VIOLATION",
            "Review requires an independent read-only session and an eligible reviewer family")
    require(payload["outcome"] in _PASSING | {"CHANGES_REQUESTED"}, "INPUT_INVALID", "Invalid local review outcome")
    core.store.object_get(scope, payload["evidence_ref"])
    record = {key: value for key, value in payload.items() if key not in {"scope_id", "request_id"}}
    return core.store.put(scope, "local_review", payload["review_id"], record, None)


def _evaluate_reviews(target, reviews, contributions):
    _target_sha(target)
    matching = [review for review in reviews if review["target_sha"] == target]
    if contributions is None:
        contributions = {}
        for review in matching:
            scope_authors = contributions.setdefault(review["scope_label"], {})
            for family in review["author_families"]:
                scope_authors.setdefault(family, [])
    coverage = []
    for label, authors in contributions.items():
        require(isinstance(authors, dict) and authors, "INPUT_INVALID", "Each contribution scope requires authors")
        scope_sessions = set()
        for family, sessions in authors.items():
            require(family in _REVIEWERS and _strings(sessions), "INPUT_INVALID", "Invalid contribution provenance")
            scope_sessions.update(sessions)
        for family, sessions in authors.items():
            eligible = [review["review_id"] for review in matching if review["scope_label"] == label
                        and review["outcome"] in _PASSING and family in review["author_families"]
                        and review["reviewer_family"] in _REVIEWERS[family]
                        and review["reviewer_session"] not in scope_sessions
                        and set(sessions) <= set(review["author_sessions"])]
            coverage.append({"scope_label": label, "author_family": family, "review_ids": eligible})
    covered = bool(coverage) and all(item["review_ids"] for item in coverage)
    return {"target_sha": target, "status": "review_covered" if covered else "review_pending", "coverage": coverage}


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
        return redact_text(value, request_secrets.get())
    return value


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
        unknown = list(store.db.execute("SELECT id FROM outbox WHERE scope=? AND status='UNKNOWN'", (scope,)))
    summary = _fields(project, "project_id", "name", "state", "control_status", "target_branch", "baseline_ref")
    summary.update(run_id=stages.run_id(project))
    gaps, decisions = [], []
    if project["state"] == "DRAFT":
        decisions.append({"code": "BASELINE_CONFIRMATION_REQUIRED"})
    for oracle in oracles:
        if oracle.get("state") == "draft":
            gaps.append({"code": "DRAFT_ORACLE_UNREVIEWED", "oracle_id": oracle["oracle_id"]})
            decisions.append({"code": "ORACLE_LEADER_REVIEW_REQUIRED", "oracle_id": oracle["oracle_id"]})
    for task in tasks:
        code = None
        if task.get("delivery_outcome") == "local_verified_remote_target_pending":
            code = "LOCAL_VERIFIED_REMOTE_PENDING"
        elif task["state"] == "OUTPUT_READY":
            code = "TASK_AWAITING_VERIFICATION"
        elif task["state"] == "BLOCKED":
            code = "TASK_BLOCKED"
        if code:
            gaps.append({"code": code, "task_id": task["task_id"]})
    for attempt in attempts:
        if attempt["state"] == "SUSPECT":
            gaps.append({"code": "ATTEMPT_SUSPECT", "attempt_id": attempt["attempt_id"]})
            decisions.append({"code": "SUSPECT_OPERATOR_RECONCILIATION_REQUIRED", "attempt_id": attempt["attempt_id"]})
    for operation in unknown:
        gaps.append({"code": "OUTBOX_OPERATION_UNKNOWN", "operation_id": operation["id"]})
        decisions.append({"code": "UNKNOWN_REMOTE_RECONCILIATION_REQUIRED", "operation_id": operation["id"]})
    for candidate in candidates:
        candidate_id = candidate["candidate_id"]
        control = controls.get(candidate_id)
        if not control:
            decisions.append({"code": "CANDIDATE_HUMAN_ACCEPTANCE_REQUIRED", "candidate_id": candidate_id})
        elif (approvals.get(control.get("acceptance_ref"), {}).get("decision") == "accepted_hold"
              and not control.get("release_approval_ref")):
            decisions.append({"code": "RELEASE_APPROVAL_REQUIRED", "candidate_id": candidate_id})
    cross_review = None
    if "target_sha" in payload:
        cross_review = _evaluate_reviews(payload["target_sha"], reviews, payload.get("contributions"))
        if cross_review["status"] == "review_pending":
            gaps.append({"code": "CROSS_REVIEW_PENDING"})
    task_views = [_fields(task, "task_id", "role", "kind", "state", "task_revision", "deliver_to",
                          "delivery_outcome", "completion_tier", "verified_output_ref", "completion_review_ref")
                  for task in tasks]
    verification_views = [_fields(record, "verification_id", "status", "evidence_ref", "delivery_outcome",
                                  "test_task_id", "develop_task_id", "combined_tree", "closed_task_ids")
                          for record in verifications]
    details = None
    if payload.get("include_details"):
        details = {"tasks_full": tasks, "local_verifications": verification_views, "local_reviews": reviews,
                   "candidates": [_fields(record, "candidate_id", "candidate_digest", "state", "revision",
                                          "commit_sha", "target_sha") for record in candidates]}
    markdown = (f"# {summary['name']}\n\n项目状态 **{summary['state']}**，共 {len(tasks)} 项任务。"
                f"\n\n技术证据缺口 {len(gaps)} 项，待人工决策 {len(decisions)} 项。")
    return _brief_view({"project_summary": summary, "oracles": [_fields(record, "oracle_id", "state", "oracle_content_ref")
                                                    for record in oracles],
            "task_counts": dict(Counter(task["state"] for task in tasks)), "tasks": task_views,
            "verified_evidence": {"tasks": [task for task in task_views if task["state"] == "DONE"],
                                  "local_verifications": [record for record in verification_views
                                                          if record["status"] == "PASSED"]},
            "evidence_gaps": gaps, "pending_decisions": decisions, "resource_summary": {"quota_source": "unknown"},
            "cross_review_summary": cross_review, "details": details, "markdown": markdown})
