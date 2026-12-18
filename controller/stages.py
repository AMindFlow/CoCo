"""Roll a drained project into a new delivery run and retain its closed history."""
from contextlib import closing
import json
import time
from uuid import uuid4

from adapters.github import GitHubAdapter
from adapters.github_auth import InstallationTokenProvider, branch_protection_reader

from .errors import DeliveryError, require
from .permissions import require_supported_permission
from .storage import Store, canonical, digest
from .workspaces import _COMMIT


CREATE = "stage.create"
INITIAL_RUN_ID = "initial"
STAGE = "stage"
ARCHIVE = "stage_archive"
RECEIPT = "stage_receipt"
_TERMINAL = {"RELEASED", "CANCELLED"}
_ACTIVE_ATTEMPTS = {"RESERVED", "STARTING", "RUNNING", "WAITING_INPUT", "CANCEL_REQUESTED", "SUSPECT"}
_PROJECT_KINDS = {"project", "project_policy", "project_profile", "handoff", "handoff_prepare", "session", STAGE, ARCHIVE, RECEIPT}
_RUN_FIELDS = {
    "run_id", "previous_run_id", "phase_id", "target_branch", "base_commit", "stage_decision_ref", "stage_protection_ref",
    "state", "control_status", "baseline_revision", "plan_revision", "control_revision", "baseline_ref",
    "approved_spec_digests", "effective_specs_digest", "cancellation_requested", "released_candidate_id", "release_report_ref",
}
_SELECTION = {"run_id", "expected_revision", "phase_id", "target_branch", "base_commit"}
_CREATE_FIELDS = _SELECTION | {"scope_id", "request_id", "decision_ref"}
_SUMMARY_FIELDS = ("project_id", "previous_run_id", "phase_id", "target_branch", "base_commit", "state", "control_status",
                   "stage_decision_ref", "stage_protection_ref")
_HISTORICAL_KINDS = {
    "approval", "attempt", "acceptance", "candidate", "candidate_control", "candidate_review", "checkpoint", "decision", "evidence", "github_pr",
    "harness_dispatch", "historical_attempt", "job", "local_verification", "local_review", "oracle", "outbox", "promotion", "promotion_pull", "release", "remote_fact", "report", "spec_activation",
    "visual_review", "local_candidate",
    "spec_snapshot", "task", "verification_set",
}


def attempt_active(attempt):
    state = attempt.get("state")
    return state in _ACTIVE_ATTEMPTS or state == "LOST" and attempt.get("terminal_confirmed") is not True


def attempt_open(attempt):
    return attempt.get("state") == "QUEUED" or attempt_active(attempt)


def run_id(project):
    return project.get("run_id", INITIAL_RUN_ID)


def require_current_run(project, selected):
    """Accept omitted run identity only for the first run of a legacy project."""
    if selected is None:
        require("previous_run_id" not in project, "INPUT_INVALID", "Supply the current run_id for project writes")
    else:
        require(isinstance(selected, str) and bool(selected), "INPUT_INVALID", "Provide a run_id")
        require(selected == run_id(project), "EVIDENCE_STALE", "Request belongs to a different stage run")


def worker_credential(caller):
    return caller.delegated or caller.role not in {"operator", "leader"}


def require_caller_run(project, caller):
    if worker_credential(caller):
        require((caller.run_id or INITIAL_RUN_ID) == run_id(project),
                "PERMISSION_REQUIRED", "Credential belongs to an old stage run")


def _coordinator(caller):
    require(not caller.delegated and caller.role in {"operator", "leader"},
            "PERMISSION_REQUIRED", "Stage history and changes require a project coordinator")


def _text(payload, field):
    value = payload.get(field)
    require(isinstance(value, str) and bool(value.strip()), "INPUT_INVALID", f"{field} is required")
    return value


def _selection(payload):
    from .github_flow import _require_branch

    result = {key: _text(payload, key) for key in ("run_id", "phase_id", "target_branch", "base_commit")}
    branch = _require_branch(result["target_branch"])
    require(branch == result["target_branch"] and branch.startswith("phase/"),
            "INPUT_INVALID", "Use the exact repository-local phase/<version> branch")
    require(_COMMIT.fullmatch(result["base_commit"]), "INPUT_INVALID", "Use a full immutable Git base commit")
    revision = payload.get("expected_revision")
    require(type(revision) is int and revision > 0, "INPUT_INVALID", "Supply the current project record revision")
    return {**result, "expected_revision": revision}


def validate_create(payload):
    require(isinstance(payload, dict) and payload.keys() == _CREATE_FIELDS, "INPUT_INVALID",
            "Use the stage.create request fields")
    _selection(payload)
    for name in ("scope_id", "request_id", "decision_ref"):
        _text(payload, name)


def _require_predecessor(project, selection):
    require_current_run(project, selection["run_id"])
    require(project["revision"] == selection["expected_revision"], "STATE_CONFLICT", "The current project revision changed")
    require(project["state"] in _TERMINAL, "DEPENDENCY_UNSATISFIED", "Finish or cancel the current delivery run first")


def approval_binding(project, payload):
    selection = _selection(payload)
    require_current_run(project, selection["run_id"])
    require(project["revision"] == selection["expected_revision"], "STATE_CONFLICT", "The current project revision changed")
    return {**selection, "repository_id": project["repository_id"]}


def _require_approval(store, scope, binding, decision_ref):
    decision = store.get(scope, "decision", decision_ref)
    require(decision.get("kind") == "stage_create" and decision.get("stage") == binding,
            "EVIDENCE_STALE", "Approval does not bind this predecessor and new stage")
    store.object_get(scope, decision["source_ref"])


def observe_target(home, project, target_branch, base_commit):
    """Read the approved repository's exact protected phase ref without writing it."""
    from .merge_queue import _queue_policy, _queue_protection
    from .serial_integration import validate_serial_protection

    repository = project["repository_id"]
    require(repository.isascii() and repository.isdecimal() and int(repository) > 0,
            "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
    repository_id = int(repository)
    github = project.get("policy", {}).get("github", {})
    checks = github.get("integration_checks")
    require(isinstance(checks, list) and checks and all(
        isinstance(check, dict) and isinstance(check.get("name"), str) and check["name"]
        and type(check.get("app_id")) is int and check["app_id"] > 0 for check in checks
    ), "GITHUB_POLICY_MISSING", "Pin the required integration check names and GitHub Apps")
    provider = InstallationTokenProvider(home / "github-apps.json")
    role = "integrate"
    identities = provider.identities(repository_id, permissions_by_role={role: {"contents": "read", "pull_requests": "read"}})
    reader = branch_protection_reader(home / "github-protection-app.json", repository_id)
    adapter = GitHubAdapter.for_repository_id(repository_id, role=role, identities=identities,
                                               token_provider=provider, protection_reader=reader)
    require(adapter.branch_head(role, target_branch) == base_commit, "EVIDENCE_STALE",
            "The exact phase ref must exist at the approved Git base commit")
    if "merge_queue" in github:
        mode = "native_merge_queue"
        protection = _queue_protection(adapter, target_branch, _queue_policy(project, "phase")["gate"])
        registered = {tuple(check) for check in protection["required_checks"]}
        require(all((check["name"], check["app_id"]) in registered for check in checks),
                "GITHUB_QUEUE_PROTECTION_UNVERIFIED", "The phase target must require the pinned integration checks")
    else:
        mode = "classic"
        protection = validate_serial_protection(adapter.serial_protection(target_branch), {"checks": checks})
    require(adapter.branch_head(role, target_branch) == base_commit, "EVIDENCE_STALE",
            "The phase ref moved while inspecting its protection")
    return {"repository_id": repository_id, "target_ref": f"refs/heads/{target_branch}", "base_commit": base_commit,
            "protection_mode": mode, "protection": protection, "observed_at": time.time(), "policy_digest": digest(github)}


def _summary(project, *, current):
    return {**{key: project.get(key) for key in _SUMMARY_FIELDS}, "run_id": run_id(project),
            "revision": project["revision"], "current": current}


def _archive_key(identifier, kind, key):
    return digest([identifier, kind, key])


def query(store, scope, command, payload, caller):
    from .recovery import _transaction

    _coordinator(caller)
    with _transaction(store.db):
        project = store.get(scope, "project", scope)
        current = _summary(project, current=True)
        if command == "stage.list":
            require(payload.keys() == {"scope_id"}, "INPUT_INVALID", "Provide the project scope")
            history = store.find(scope, STAGE)
            return {"project_id": scope, "current_run_id": current["run_id"],
                    "stages": [*(_summary(item["project"], current=False) for item in history), current]}
        require(payload.keys() in ({"scope_id", "run_id"}, {"scope_id", "run_id", "record_kind", "record_id"}),
                "INPUT_INVALID", "Provide scope_id, run_id and optionally a historical record kind and ID")
        identifier = _text(payload, "run_id")
        active = identifier == current["run_id"]
        selected = project if active else store.get(scope, STAGE, identifier)["project"]
        summary = _summary(selected, current=active)
        summary.update({key: selected[key] for key in ("released_candidate_id", "release_report_ref") if key in selected})
        if "record_kind" in payload:
            kind, key = (_text(payload, field) for field in ("record_kind", "record_id"))
            require(kind in _HISTORICAL_KINDS, "INPUT_INVALID", "Unsupported stage record kind")
            if active:
                require(kind != "outbox", "INPUT_INVALID", "Only historical outbox receipts are available")
                summary["record"] = store.get(scope, kind, key)
            else:
                entry = store.get(scope, ARCHIVE, _archive_key(identifier, kind, key))
                summary["record"] = {**entry["record_data"], "revision": entry["record_revision"]}
        elif not active:
            rows = store.db.execute(
                "SELECT json_extract(data,'$.record_kind') AS record_kind, json_extract(data,'$.record_id') AS record_id"
                " FROM records WHERE scope=? AND kind=? AND json_extract(data,'$.run_id')=? ORDER BY rowid",
                (scope, ARCHIVE, identifier),
            )
            summary["record_index"] = [dict(row) for row in rows if row["record_kind"] in _HISTORICAL_KINDS]
        return summary


def _require_drained(store, scope, job_id):
    from .planned_handoff import project_activity

    activity = project_activity(store, scope)
    activity["jobs"] = [item for item in activity["jobs"] if item["job_id"] != job_id]
    activity["operations"] = [item for item in activity["operations"] if item.get("id") != job_id]
    if any(activity.values()):
        raise DeliveryError("OPERATION_UNKNOWN", "Resolve old stage execution and writes first", details=activity)


def _save_archived(store, scope, identifier, kind, key, revision, data):
    store.put(scope, ARCHIVE, _archive_key(identifier, kind, key), {
        "run_id": identifier, "record_kind": kind, "record_id": key, "record_revision": revision, "record_data": data,
    }, None)


def _archive_current(store, scope, project):
    identifier = run_id(project)
    store.put(scope, STAGE, identifier, {"run_id": identifier, "project": {**project, "run_id": identifier}}, None)
    rows = list(store.db.execute("SELECT kind,id,revision,data FROM records WHERE scope=?", (scope,)))
    for row in rows:
        kind, key = row["kind"], row["id"]
        if kind in _PROJECT_KINDS:
            continue
        data = json.loads(row["data"])
        if kind == "job" and data["command"] == CREATE:
            continue
        _save_archived(store, scope, identifier, kind, key, row["revision"], data)
        store.db.execute("DELETE FROM records WHERE scope=? AND kind=? AND id=?", (scope, kind, key))
    operations = list(store.db.execute("SELECT id,kind,status,data FROM outbox WHERE scope=? AND kind<>?", (scope, CREATE)))
    for row in operations:
        value = {"operation_id": row["id"], "kind": row["kind"], "status": row["status"], "data": json.loads(row["data"])}
        _save_archived(store, scope, identifier, "outbox", row["id"], 1, value)
        store.db.execute("DELETE FROM outbox WHERE scope=? AND id=?", (scope, row["id"]))


def create(home, payload, caller, job_id):
    """Observe protection, then atomically archive and switch the current run."""
    from .planned_handoff import assert_authority
    from .recovery import _transaction

    validate_create(payload)
    _coordinator(caller)
    scope = payload["scope_id"]
    require(caller.role == "operator" or caller.project_id == scope, "PERMISSION_REQUIRED", "Project scope does not match")
    with closing(Store(home)) as store:
        previous = store.get(scope, "project", scope)
        assert_authority(previous)
        require_supported_permission(previous)
        binding = approval_binding(previous, payload)
        _require_predecessor(previous, binding)
        decision_ref = payload["decision_ref"]
        _require_approval(store, scope, binding, decision_ref)
        _require_drained(store, scope, job_id)
        phase, target, base = (binding[key] for key in ("phase_id", "target_branch", "base_commit"))
        protection = observe_target(store.root, previous, target, base)
        protection_ref = store.object_put(scope, canonical(protection))
        database_upgrade = store.prepare_versioned_project_state()
        with _transaction(store.db, write=True):
            project = store.get(scope, "project", scope)
            assert_authority(project)
            _require_predecessor(project, binding)
            require(protection["repository_id"] == int(project["repository_id"]) and protection["base_commit"] == base
                    and protection["target_ref"] == f"refs/heads/{target}"
                    and protection["policy_digest"] == digest(project["policy"]["github"]),
                    "EVIDENCE_STALE", "The observed phase protection does not match the approved current inputs")
            job = store.get(scope, "job", job_id)
            require(job["command"] == CREATE and job["status"] == "RUNNING" and job["run_id"] == binding["run_id"],
                    "STATE_CONFLICT", "Stage creation job is no longer running for this predecessor")
            require(all(old.get("phase_id") != phase and old.get("target_branch") != target
                        for old in [project, *(item["project"] for item in store.find(scope, STAGE))]),
                    "STATE_CONFLICT", "The project has already used this phase ID or target branch")
            _require_drained(store, scope, job_id)
            store.enable_versioned_project_state(database_upgrade, command=CREATE, scope_id=scope, operation_id=job_id)
            _archive_current(store, scope, project)
            next_run = {key: value for key, value in project.items() if key not in _RUN_FIELDS}
            next_run.update(run_id=str(uuid4()), previous_run_id=binding["run_id"], phase_id=phase, target_branch=target,
                            base_commit=base, stage_decision_ref=decision_ref, stage_protection_ref=protection_ref,
                            state="DRAFT", control_status="RUNNING", baseline_revision=0, plan_revision=0, control_revision=0)
            saved = store.put(scope, "project", scope, next_run, project["revision"])
            summary = _summary(saved, current=True)
            cursor = store.event(scope, CREATE, {"run_id": summary["run_id"], "previous_run_id": binding["run_id"], "job_id": job_id})
            response = {"accepted": True, "result": summary, "events_cursor": cursor}
            store.put(scope, RECEIPT, job_id, response, None)
            return response
