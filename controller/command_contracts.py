"""Public command metadata and value-free validation errors."""
from copy import deepcopy

from .design_references import DESIGN_PHILOSOPHY_PROFILES, validate_design_preferences
from .errors import DeliveryError
from .workspaces import _COMMIT

CONTRACT_VERSION = "1.0"
DEFAULT_WAVE_TIMEOUT_SECONDS = 900
DEFAULT_LEASE_TTL_SECONDS = 1800
LEASE_EXECUTION_MODES = ("auto", "native_lease", "cli_sandbox")
LEASE_RELEASE_OUTCOMES = ("SUCCEEDED", "FAILED", "CANCELLED")
DELIVERY_MODES = ("quality", "prototype")
_RETRY_EFFORTS = ("low", "medium", "high", "xhigh", "ultra", "max")
SENSITIVE_FIELD_NAMES = frozenset({
    "token", "coco_token", "github_token", "gh_token", "access_token", "api_key",
    "private_key", "access_key", "bearer", "authorization", "password", "passwd",
    "secret", "client_secret", "key", "raw_message", "credential",
})


def validate_delivery_mode(value, field_path):
    if not isinstance(value, str) or value not in DELIVERY_MODES:
        raise DeliveryError("INPUT_INVALID", "delivery_mode must be quality or prototype",
                            details={"field_path": field_path})
    return value


def project_delivery_mode(project):
    return project.get("delivery_mode") or (project.get("policy") or {}).get("delivery_mode") or "quality"


def json_type_name(value):
    for cls, name in ((bool, "boolean"), (int, "integer"), (float, "number"),
                      (str, "string"), (list, "array"), (dict, "object")):
        if isinstance(value, cls):
            return name
    if value is None:
        return "null"
    return type(value).__name__


def _contract(required=None, optional=None, *, category, summary, scope_kind="any",
              revision_field=None, example_payload=None, reject_unknown=False, legacy_fields=None,
              domain_validated=False, item_schemas=None, examples=None, field_summaries=None):
    required, optional = required or {}, optional or {}
    fields = {name: {"type": kind, "sensitive": name in SENSITIVE_FIELD_NAMES}
              for name, kind in (required | optional).items()}
    for name, schema in (item_schemas or {}).items():
        if name in fields:
            fields[name]["item_schema"] = deepcopy(schema)
    for name, note in (field_summaries or {}).items():
        if name in fields:
            fields[name]["summary"] = note
    contract = {"required_fields": list(required), "optional_fields": list(optional),
                "fields": fields,
                "reject_unknown": reject_unknown, "legacy_fields": legacy_fields or {},
                "category": category, "summary": summary, "scope_kind": scope_kind,
                "revision_field": revision_field, "example_payload": example_payload or {},
                "domain_validated": domain_validated}
    if examples is not None:
        contract["examples"] = deepcopy(examples)
    return contract


# Commands outside the core workflow keep their existing domain contracts.
COMMAND_CONTRACTS = {
    name: _contract(optional={"scope_id": "string"}, category=name.split(".")[0],
                    summary=name.replace(".", " ").replace("_", " ").capitalize())
    for name in """
 project.attach project.policy.apply project.policy.get
 subagent.plan_chain subagent.reserve subagent.begin subagent.start subagent.bind
 subagent.report_start_failure metrics.read
 checkpoint.create checkpoint.list
 resources.recheck_failure resources.migrate
 stage.get stage.list stage.create resume.brief recover.plan recover.github
 database.inspect_schema database.backup specs.validate specs.snapshot
 setup.github_apps branch.push branch.push.reconcile pr.open pr.open.reconcile pr.refresh
 pr.sync.prepare pr.ready pr.ready.reconcile pr.integrate pr.integrate.reconcile
 review.request review.request.reconcile artifacts.fetch report.submit report.validate
 candidate.freeze candidate.accept candidate.reject
 candidate.review.open candidate.review.open.reconcile
 candidate.review.request candidate.review.request.reconcile
 merge_queue.start merge_queue.advance merge_queue.reconcile
 verification.prepare verification.observe verification.reconcile verification.retry
 promotion.open promotion.open.reconcile promotion.prepare promotion.reconcile
 promotion.apply promotion.apply.reconcile
 release.approve release.request release.advance release.smoke.observe release.finalize release.status
 handoff.export handoff.import handoff.keygen handoff.prepare handoff.authority recover.apply
""".split()
}

_SCOPE = {"scope_id": "string"}
_WRITE = _SCOPE | {"request_id": "string"}
_CAS = _WRITE | {"expected_revision": "integer"}
_ATTEMPT_CAS = _CAS | {"attempt_id": "string"}
_RUN = {"run_id": "string"}
_BATCH_DISPATCH_FIELDS = {
    **_RUN, "task_ids": "array", "base_commit": "string", "max_tasks": "integer",
    "constraints": "object", "max_attempts_per_candidate": "integer", "max_total_attempts": "integer",
}
_VERIFICATION_OVERRIDES = {
    "test_runner": "string", "python_executable": "string", "node_executable": "string", "ui_probe": "object",
}
_DEMO_COMMIT = "a" * 40
_DEMO_DIGEST = "b" * 64
_ORACLE_DOCUMENT_PATH_SUMMARY = (
    "Optional repository-relative POSIX path to the Oracle document. For a Git commit receipt, "
    "the path must appear in the commit's patch and selects the document shown in the project brief."
)

_LEASE_SETTINGS = {"execution_mode": "string", "caller_harness": "string", "lease_ttl_seconds": "integer",
                   "max_grants": "integer"}
_ASYNC_WAVE_SETTINGS = {"callback": "object", "notify_on": "string"}
_WAVE_SETTINGS = _BATCH_DISPATCH_FIELDS | _VERIFICATION_OVERRIDES | {
    "timeout_seconds": "number", "auto_verify": "boolean", "compact": "boolean",
}
_LEASE_RELEASE_FIELDS = {"releases": "array"}
LEASE_RELEASE_OPTIONAL_FIELDS = {
    "summary": "string", "auto_commit_worktree": "boolean", "analysis_content": "string", "object_ref": "string",
}
_LEASE_RELEASE_ITEMS = {"releases": {
    "type": "object",
    "required_fields": ["attempt_id", "outcome"],
    "optional_fields": list(LEASE_RELEASE_OPTIONAL_FIELDS),
    "fields": {
        "attempt_id": {"type": "string", "sensitive": False},
        "outcome": {"type": "string", "sensitive": False, "enum": list(LEASE_RELEASE_OUTCOMES)},
        **{name: {"type": kind, "sensitive": False} for name, kind in LEASE_RELEASE_OPTIONAL_FIELDS.items()},
    },
}}

COMMAND_CONTRACTS.update({
    "change.propose": _contract(
        _WRITE | {"change_id": "string", "expected_plan_revision": "integer",
                  "expected_baseline_revision": "integer", "raw_message": "string", "actor_id": "string"},
        {"new_tasks": "array", "edits": "array"},
        category="change", summary="Propose a revision-pinned plan change for human approval.",
        scope_kind="project", revision_field="plan_revision", domain_validated=True,
        item_schemas={
            "edits": {
                "type": "object",
                "required_fields": ["task_id", "expected_task_revision"],
                "optional_fields": ["patch", "retire"],
                "fields": {
                    "task_id": {"type": "string", "sensitive": False},
                    "expected_task_revision": {"type": "integer", "sensitive": False},
                    "patch": {
                        "type": "object",
                        "sensitive": False,
                        "summary": "Partial task fields to update (e.g. goal, owned_paths, dependencies, deliver_to); mutually exclusive with retire=true",
                    },
                    "retire": {
                        "type": "boolean",
                        "sensitive": False,
                        "summary": "Set true to retire/supersede the task; mutually exclusive with patch",
                    },
                },
            },
            "new_tasks": {
                "type": "object",
                "required_fields": ["task_id", "role", "kind", "goal", "owned_paths", "dependencies"],
                "optional_fields": ["deliver_to", "acceptance_criteria", "max_attempts", "max_execution_wall_seconds"],
                "fields": {
                    "task_id": {"type": "string", "sensitive": False},
                    "role": {"type": "string", "sensitive": False},
                    "kind": {"type": "string", "sensitive": False},
                    "goal": {"type": "string", "sensitive": False},
                    "owned_paths": {"type": "array", "sensitive": False},
                    "dependencies": {"type": "array", "sensitive": False},
                    "deliver_to": {"type": "string", "sensitive": False},
                    "acceptance_criteria": {"type": "array", "sensitive": False},
                    "max_attempts": {"type": "integer", "sensitive": False},
                    "max_execution_wall_seconds": {"type": "number", "sensitive": False},
                },
            },
        },
        example_payload={"scope_id": "demo", "request_id": "propose-round-2", "change_id": "round-2",
                         "expected_plan_revision": 1, "expected_baseline_revision": 1,
                         "raw_message": "Add a second inspection task.", "actor_id": "human",
                         "new_tasks": [{"task_id": "inspect-2", "role": "develop", "kind": "analysis",
                                        "goal": "Inspect the checkout.", "owned_paths": [], "dependencies": []}]},
        examples=[
            {
                "name": "add_new_tasks",
                "summary": "Add new tasks to an existing committed plan.",
                "payload": {
                    "scope_id": "demo", "request_id": "propose-round-2", "change_id": "round-2",
                    "expected_plan_revision": 1, "expected_baseline_revision": 1,
                    "raw_message": "Add a second inspection task.", "actor_id": "human",
                    "new_tasks": [{"task_id": "inspect-2", "role": "develop", "kind": "analysis",
                                   "goal": "Inspect the checkout.", "owned_paths": [], "dependencies": []}],
                },
            },
            {
                "name": "edit_task_patch",
                "summary": "Edit an existing task via edits[].patch pinned to expected_task_revision.",
                "payload": {
                    "scope_id": "demo", "request_id": "propose-edit-inspect", "change_id": "edit-inspect",
                    "expected_plan_revision": 1, "expected_baseline_revision": 1,
                    "raw_message": "Refine the inspection task goal.", "actor_id": "human",
                    "edits": [{"task_id": "inspect", "expected_task_revision": 1,
                               "patch": {"goal": "Refine inspection scope."}}],
                },
            },
            {
                "name": "retire_task",
                "summary": "Retire/supersede an existing task via edits[].retire=true.",
                "payload": {
                    "scope_id": "demo", "request_id": "propose-retire-inspect", "change_id": "retire-inspect",
                    "expected_plan_revision": 1, "expected_baseline_revision": 1,
                    "raw_message": "Retire the obsolete inspection task.", "actor_id": "human",
                    "edits": [{"task_id": "inspect", "expected_task_revision": 1, "retire": True}],
                },
            },
        ]),
    "change.apply": _contract(
        _CAS | {"change_id": "string", "decision_ref": "string"},
        {"align_to_target_head": "boolean"},
        category="change", summary="Apply the approved plan change.",
        scope_kind="project", revision_field="revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "apply-round-2", "change_id": "round-2",
                         "expected_revision": 1, "decision_ref": "approve-round-2"}),
    "change.get": _contract(
        _SCOPE | {"change_id": "string"}, category="change", summary="Read a plan change proposal.",
        scope_kind="project", domain_validated=True,
        example_payload={"scope_id": "demo", "change_id": "round-2"}),
    "decision.submit": _contract(
        _CAS | {"decision_id": "string", "kind": "string", "raw_message": "string", "actor_id": "string"},
        {"change_id": "string", "proposal_digest": "string", "task_ids": "array"},
        category="decision", summary="Record human approval of the exact plan change.",
        scope_kind="project", revision_field="baseline_revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "approve-round-2", "decision_id": "approve-round-2",
                         "expected_revision": 1, "kind": "change_plan", "raw_message": "Approve this plan change.",
                         "actor_id": "human", "change_id": "round-2", "proposal_digest": _DEMO_DIGEST,
                         "task_ids": ["inspect-2"]}),
    "feedback.record": _contract(
        _WRITE | {"feedback_id": "string", "expected_plan_revision": "integer", "candidate_id": "string",
                  "candidate_digest": "string", "category": "string", "raw_message": "string", "actor_id": "string"},
        {"requirement_ids": "array", "related_task_ids": "array", "environment": "string",
         "observable_behavior": "string"},
        category="feedback", summary="Record feedback against a frozen candidate.",
        scope_kind="project", revision_field="plan_revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "record-feedback", "feedback_id": "feedback-1",
                         "expected_plan_revision": 1, "candidate_id": "candidate-1", "candidate_digest": _DEMO_DIGEST,
                         "category": "question", "raw_message": "Clarify the inspection result.", "actor_id": "human"}),
    "feedback.get": _contract(
        _SCOPE | {"feedback_id": "string"}, category="feedback", summary="Read recorded candidate feedback.",
        scope_kind="project", domain_validated=True,
        example_payload={"scope_id": "demo", "feedback_id": "feedback-1"}),
    "command.list": _contract(
        {}, _SCOPE | {"category": "string", "names_only": "boolean"}, reject_unknown=True,
        category="command", summary="List public commands, optionally filtered by category.",
        example_payload={"category": "project"}),
    "command.contract": _contract(
        {"command": "string"}, _SCOPE, reject_unknown=True,
        category="command", summary="Inspect the inputs, examples, and response shape for one public command.",
        example_payload={"command": "project.register"}),
    "project.register": _contract(
        _WRITE | {"expected_absent": "boolean", "repository_id": "string", "name": "string",
                  "target_branch": "string", "workspace": "string"},
        {"policy": "object", "spec_profile": "object"},
        category="project", summary="Register a project and its local checkout.", scope_kind="project",
        example_payload={"scope_id": "demo", "request_id": "register-demo", "expected_absent": True,
                         "repository_id": "local-demo", "name": "Demo", "target_branch": "main", "workspace": "."},
        domain_validated=True),
    "project.status": _contract(
        _SCOPE, category="project", summary="Read project state, revisions, tasks, and attempts.",
        scope_kind="project", example_payload={"scope_id": "demo"}),
    "baseline.confirm": _contract(
        _CAS | {"baseline": "object", "raw_message": "string", "actor_id": "string"},
        _RUN | {"snapshots": "array", "spec_snapshots": "array", "snapshot_job_ids": "array",
                "baseline_ref": "string", "approval_ref": "string", "delivery_mode": "string",
                "design_profile": "string", "design_guidance": "string"},
        category="baseline", summary="Record the human-approved requirements baseline.",
        scope_kind="project", revision_field="baseline_revision",
        example_payload={"scope_id": "demo", "request_id": "confirm-demo", "expected_revision": 0,
                         "baseline": {"requirements": ["Inspect the checkout."]},
                         "raw_message": "I approve this baseline.", "actor_id": "human"}),
    "plan.commit": _contract(
        _CAS | {"baseline_ref": "string", "tasks": "array"}, _RUN,
        category="plan", summary="Commit the task graph against the confirmed baseline.",
        scope_kind="project", revision_field="plan_revision",
        example_payload={"scope_id": "demo", "request_id": "plan-demo", "expected_revision": 0,
                         "baseline_ref": _DEMO_DIGEST,
                         "tasks": [{"task_id": "inspect", "role": "develop", "kind": "analysis",
                                    "goal": "Inspect the checkout.", "owned_paths": [], "dependencies": []}]},
        domain_validated=True),
    "workspace.prepare": _contract(
        _CAS | {"task_id": "string", "branch": "string", "base_commit": "string"}, _RUN,
        category="workspace", summary="Prepare an isolated task checkout from a Git commit.",
        scope_kind="project", revision_field="task_revision",
        example_payload={"scope_id": "demo", "request_id": "prepare-inspect", "task_id": "inspect",
                         "expected_revision": 1, "branch": "coco/inspect", "base_commit": _DEMO_COMMIT},
        domain_validated=True),
    "task.get": _contract(
        _SCOPE | {"task_id": "string"},
        category="task", summary="Read the task brief, state, and revisions.", scope_kind="project",
        example_payload={"scope_id": "demo", "task_id": "inspect"}, domain_validated=True),
    "task.context": _contract(
        _SCOPE | {"task_id": "string"}, {"attempt_id": "string"},
        category="task", summary="Read the frozen context for the current task attempt.",
        scope_kind="project", example_payload={"scope_id": "demo", "task_id": "inspect"}, domain_validated=True),
    "task.submit_result": _contract(
        _CAS | {"attempt_id": "string", "manifest": "object"},
        _RUN | {"execution_ended": "boolean", "exit_code": "integer"},
        category="task", summary="Submit an attempt result and its output references.",
        scope_kind="project", revision_field="task_revision",
        example_payload={"scope_id": "demo", "request_id": "submit-inspect", "attempt_id": "attempt-1",
                         "expected_revision": 1,
                         "manifest": {"schema_version": 1, "project_id": "demo", "task_id": "inspect",
                                      "attempt_id": "attempt-1", "task_revision": 1,
                                      "task_brief_digest": _DEMO_DIGEST, "authority_epoch": 1,
                                      "outcome": "OUTPUT_READY",
                                      "outputs": [{"kind": "object", "ref": _DEMO_DIGEST}]}},
        domain_validated=True),
    "task.complete": _contract(
        _CAS | {"task_id": "string", "review_ref": "string"}, _RUN,
        category="task", summary="Complete an analysis or document task with reviewed output.",
        scope_kind="project", revision_field="revision",
        example_payload={"scope_id": "demo", "request_id": "complete-inspect", "task_id": "inspect",
                         "expected_revision": 3, "review_ref": _DEMO_DIGEST}, domain_validated=True),
    "task.retry": _contract(
        _CAS | {"task_id": "string", "reason": "string"},
        _RUN | {"effort": "string", "escalate_effort": "boolean", "reopen_completed_local": "boolean",
                "fresh_workspace": "boolean"},
        category="task", summary="Return an eligible task to ready after confirmed execution failure.",
        scope_kind="project", revision_field="revision",
        field_summaries={"effort": "Set the retry's reasoning effort explicitly. Mutually exclusive with escalate_effort=true."},
        example_payload={"scope_id": "demo", "request_id": "retry-inspect", "task_id": "inspect",
                         "expected_revision": 3, "reason": "Retry after correcting the input."}, domain_validated=True),
    "subagent.status": _contract(
        _SCOPE, {"attempt_id": "string", "task_id": "string"},
        category="subagent", summary="Read an attempt or the current attempt of a task.",
        scope_kind="project", example_payload={"scope_id": "demo", "attempt_id": "attempt-1"}),
    "subagent.cancel": _contract(
        _ATTEMPT_CAS, _RUN, category="subagent", summary="Cancel a pending attempt or request active cancellation.",
        scope_kind="project", revision_field="revision",
        example_payload={"scope_id": "demo", "request_id": "cancel-attempt", "attempt_id": "attempt-1",
                         "expected_revision": 1}),
    "subagent.confirm_exit": _contract(
        _ATTEMPT_CAS | {"evidence_ref": "string"},
        _RUN | {"exit_code": "integer", "failure_class": "string", "not_started": "boolean",
                "receipt_missing": "boolean", "error": "string", "diagnostic_ref": "string"},
        category="subagent", summary="Confirm termination with an exit code, or let the Runner attest a missing receipt.",
        scope_kind="project", revision_field="revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "confirm-exit", "attempt_id": "attempt-1",
                         "expected_revision": 3, "evidence_ref": _DEMO_DIGEST, "exit_code": 0}),
    "subagent.reconcile_suspect": _contract(
        _ATTEMPT_CAS | {"resolution": "string", "isolation_attestation": "string", "evidence_ref": "string"}, _RUN,
        category="subagent", summary="Reconcile a SUSPECT attempt with stored evidence and operator attestation.",
        scope_kind="project", revision_field="revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "reconcile-attempt", "attempt_id": "attempt-1",
                         "expected_revision": 3, "resolution": "confirmed_terminated", "evidence_ref": _DEMO_DIGEST,
                         "isolation_attestation": "Confirmed the execution scope has terminated."}),
    "subagent.next_fallback": _contract(
        _ATTEMPT_CAS, _RUN, category="subagent", summary="Advance the approved fallback chain after a resource failure.",
        scope_kind="project", revision_field="revision",
        example_payload={"scope_id": "demo", "request_id": "next-fallback", "attempt_id": "attempt-1",
                         "expected_revision": 4}),
    "subagent.waiting": _contract(
        _ATTEMPT_CAS | {"reason": "string", "request_ref": "string", "unblock_condition": "string"}, _RUN,
        category="subagent", summary="Record a wait for authentication, approval, or clarification.",
        scope_kind="project", revision_field="revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "record-wait", "attempt_id": "attempt-1",
                         "expected_revision": 3, "reason": "approval", "request_ref": _DEMO_DIGEST,
                         "unblock_condition": "The host confirms approval."}),
    "subagent.resume": _contract(
        _ATTEMPT_CAS | {"wait_request_ref": "string", "handle": "string", "host_event_ref": "string"}, _RUN,
        category="subagent", summary="Resume a native attempt using a host event for its current input request.",
        scope_kind="project", revision_field="revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "resume-attempt", "attempt_id": "attempt-1",
                         "expected_revision": 4, "wait_request_ref": _DEMO_DIGEST, "handle": "native:worker-1",
                         "host_event_ref": "c" * 64}),
    "events.read": _contract(
        _SCOPE, {"session_id": "string", "cursor": "integer", "limit": "integer"},
        category="events", summary="Read durable events after a cursor or an owned session's consumed cursor.",
        example_payload={"scope_id": "demo", "cursor": 0}, domain_validated=True),
    "events.ack": _contract(
        _CAS | {"session_id": "string", "cursor": "integer"}, _RUN | {"consumed": "boolean"},
        category="events", summary="Advance the displayed or consumed cursor of an owned session.",
        scope_kind="project", revision_field="revision", domain_validated=True,
        example_payload={"scope_id": "demo", "request_id": "ack-events", "expected_revision": 1,
                         "session_id": "session-1", "cursor": 0, "consumed": True}),
    "resources.candidates": _contract(
        _SCOPE | {"role": "string", "config_groups": "array"}, {"constraints": "object", "task_id": "string"},
        category="resources", summary="List eligible resource candidates for a role and configuration groups.",
        example_payload={"scope_id": "authority", "role": "test", "config_groups": ["local"]},
        domain_validated=True),
    "resources.reload": _contract(
        _SCOPE, category="resources", summary="Refresh the configured resource inventory.",
        scope_kind="authority", example_payload={"scope_id": "authority"}, domain_validated=True),
    "resources.inspect_schema": _contract(
        _SCOPE, {"source": "string"}, category="resources", summary="Inspect resource schema support and source diagnostics.",
        scope_kind="authority", example_payload={"scope_id": "authority"}, domain_validated=True),
    "resources.validate": _contract(
        _SCOPE, {"source": "string"}, category="resources", summary="Validate a resource configuration source.",
        scope_kind="authority", example_payload={"scope_id": "authority"}, domain_validated=True),
    "resources.migrate_plan": _contract(
        _SCOPE, {"source": "string", "to": "integer"},
        category="resources", summary="Preview a resource schema migration.",
        scope_kind="authority", example_payload={"scope_id": "authority", "to": 1}, domain_validated=True),
    "credential.issue": _contract(
        _WRITE | {"role": "string", "identity": "string"},
        _RUN | {"task_id": "string", "attempt_id": "string"},
        category="credential",
        summary=(
            "Issue a project-scoped connection token (operator-only); set role='leader' to mint "
            "a COCO_TOKEN for MCP/CLI leader access, or include task_id and attempt_id for non-leader worker roles."
        ),
        scope_kind="project",
        field_summaries={
            "role": "Role to bind ('leader' for project-scoped leader access, or 'test'/'develop'/'integrate' for an active worker attempt).",
            "identity": "Non-empty caller identity label (cannot be 'controller-runner').",
            "task_id": "Required for non-leader roles or delegated attempts; task bound to the worker credential.",
            "attempt_id": "Required for non-leader roles or delegated attempts; current active attempt bound to the worker credential.",
        },
        example_payload={"scope_id": "demo", "request_id": "issue-demo-leader",
                         "role": "leader", "identity": "demo-leader"}),
    "session.bind": _contract(
        _WRITE | {"session_id": "string", "harness": "string", "capabilities": "object"},
        _RUN,
        category="session",
        summary="Bind a durable project session and its host capabilities for cursor tracking.",
        scope_kind="project",
        field_summaries={
            "session_id": "Unique identifier for the project session owned by the calling identity.",
            "harness": "Host harness name for the bound session (e.g. 'codex').",
            "capabilities": "Host capability flags object (e.g. {'workers_survive_turn': False}).",
        },
        example_payload={"scope_id": "demo", "request_id": "bind-session-1",
                         "session_id": "leader-session-1", "harness": "codex",
                         "capabilities": {"workers_survive_turn": False}}),
    "session.yield": _contract(
        _CAS | {"session_id": "string", "waiting_on": "array", "resume_trigger": "string", "next_action": "string"},
        _RUN,
        category="session",
        summary=(
            "Yield an owned session when no actionable work remains; record waiting_on, "
            "resume_trigger, and next_action for recovery."
        ),
        scope_kind="project",
        revision_field="revision",
        field_summaries={
            "waiting_on": "Non-empty array of pending task/attempt/job IDs or ['user']; required when yielding.",
            "resume_trigger": "Event or condition that resumes this session; required when yielding.",
            "next_action": "Next concrete step to execute on resume; required when yielding.",
        },
        example_payload={"scope_id": "demo", "request_id": "yield-session-1",
                         "session_id": "leader-session-1", "expected_revision": 1,
                         "waiting_on": ["user"], "resume_trigger": "next user message",
                         "next_action": "Confirm the next step with the user."},
        domain_validated=True),
    "session.status": _contract(
        _SCOPE | {"session_id": "string"}, category="session", summary="Read an owned session and its event cursors.",
        scope_kind="project", example_payload={"scope_id": "demo", "session_id": "session-1"}),
    "resources.diagnose": _contract(
        _SCOPE | {"role": "string"}, {"config_groups": "array", "constraints": "object", "task_id": "string"},
        category="resources", summary="Explain resource eligibility and capacity for a role.",
        example_payload={"scope_id": "authority", "role": "develop"}, domain_validated=True),
    "resources.observe": _contract(
        _WRITE | {"observation": "object"}, category="resources",
        summary="Record a positive resource observation from an identified source.", scope_kind="authority",
        example_payload={"scope_id": "authority", "request_id": "observe-codex-path",
                         "observation": {"signal": "HOST_EXPOSED", "source": "local_cli_probe",
                                         "harness": "codex"}},
        domain_validated=True),
    "resources.probe": _contract(
        _WRITE | {"configuration_revision": "string", "option_id": "string"}, reject_unknown=True,
        category="resources", summary="Submit a runtime readiness probe for a configured resource option.",
        scope_kind="authority", revision_field="configuration_revision",
        example_payload={"scope_id": "authority", "request_id": "probe-option",
                         "configuration_revision": _DEMO_DIGEST, "option_id": "c" * 64}),
    "resources.bootstrap_local": _contract(
        _WRITE, {"harnesses": "array"}, reject_unknown=True,
        category="resources", summary="Probe configured local harnesses and record verified availability.",
        scope_kind="authority", example_payload={"scope_id": "authority", "request_id": "bootstrap-local"}),
    "harness.observe": _contract(
        _WRITE | dict.fromkeys(("harness", "family", "source", "version"), "string"),
        {"expected_revision": "integer"}, category="harness", summary="Record a harness identity and version.",
        scope_kind="authority", revision_field="revision",
        example_payload={"scope_id": "authority", "request_id": "observe-codex", "harness": "codex",
                         "family": "codex", "source": "local_cli_probe", "version": "0.174.0",
                         "expected_revision": 0}, domain_validated=True),
    "harness.probe": _contract(
        _SCOPE | {"harness": "string"}, {"binary": "string", "family": "string"}, reject_unknown=True,
        category="harness", summary="Read the installed local harness version and capabilities.",
        scope_kind="authority", example_payload={"scope_id": "authority", "harness": "codex"}),
    "doctor": _contract(
        _SCOPE, _RUN | {"request_id": "string", "verify_github": "boolean"}, reject_unknown=True,
        category="doctor", summary="Run the local readiness checklist and optionally verify GitHub.",
        example_payload={"scope_id": "authority"}),
    "job.status": _contract(
        _SCOPE | {"job_id": "string"}, category="job", summary="Read an asynchronous operation and its result.",
        example_payload={"scope_id": "authority", "job_id": "job-id"}, domain_validated=True),
    "daemon.health": _contract(
        {}, _SCOPE, category="daemon", summary="Read local daemon runtime status.",
        example_payload={"scope_id": "authority"}),
    "daemon.stop": _contract(
        {}, _SCOPE | {"cancel_running": "boolean"}, reject_unknown=True,
        category="daemon", summary="Stop the daemon, optionally requesting cancellation of active attempts.",
        scope_kind="authority", example_payload={"scope_id": "authority"}),
    "object.put": _contract(
        _WRITE | {"content": "string"}, _RUN, category="object", summary="Store text and return its content digest.",
        scope_kind="project", example_payload={"scope_id": "demo", "request_id": "store-note", "content": "Review notes"},
        domain_validated=True),
    "object.get": _contract(
        _SCOPE | {"object_ref": "string"}, category="object", summary="Read a project object by content digest.",
        scope_kind="project", example_payload={"scope_id": "demo", "object_ref": _DEMO_DIGEST},
        domain_validated=True),
})

for _action, _summary, _revision in (
    ("start", "Start execution of the committed plan.", 0),
    ("pause", "Pause admission of new attempts.", 1),
    ("resume", "Resume admission of new attempts.", 2),
    ("cancel", "Request cancellation of the run and its unfinished work.", 1),
):
    COMMAND_CONTRACTS[f"run.{_action}"] = _contract(
        _CAS, _RUN, category="run", summary=_summary, scope_kind="project", revision_field="control_revision",
        example_payload={"scope_id": "demo", "request_id": f"{_action}-demo", "expected_revision": _revision},
        domain_validated=True)
_ORACLE_DESIGN_FIELDS = {"design_brief": "object", "design_decisions": "array", "verification_plan": "array",
                         "requirement_coverage": "array"}
VISUAL_REVIEW_VERDICTS = ("PASS", "NEEDS_POLISH")
COMMAND_CONTRACTS["oracle.register"] = _contract(
    {name: "integer" if name == "expected_revision" else "string" for name in (
        "scope_id", "request_id", "task_id", "expected_revision", "author_attempt_id",
        "content_ref", "review_ref", "oracle_id")},
    {"run_id": "string", "target_task_ids": "array", "document_path": "string",
     "intent_decisions": "array", "acceptance_checks": "array", **_ORACLE_DESIGN_FIELDS}, reject_unknown=True,
    category="oracle", summary="Register an independently authored and reviewed Test Oracle.",
    scope_kind="project", revision_field="task_revision",
    field_summaries={"document_path": _ORACLE_DOCUMENT_PATH_SUMMARY},
    example_payload={"scope_id": "demo", "request_id": "register-oracle", "task_id": "tests",
                     "expected_revision": 1, "author_attempt_id": "attempt-1", "content_ref": _DEMO_DIGEST,
                     "review_ref": "c" * 64, "oracle_id": "oracle-1"},
    legacy_fields={"oracle_content_ref": "content_ref", "expected_task_revision": "expected_revision",
                   "attempt_id": "author_attempt_id"})
COMMAND_CONTRACTS["verification.local"] = _contract(
    {"scope_id": "string", "request_id": "string", "test_task_id": "string", "develop_task_id": "string"},
    {"run_id": "string", "expected_test_commit": "string", "expected_develop_commit": "string",
     "develop_task_ids": "array", "expected_develop_commits": "object",
     "required_cases": "array", "test_targets": "array", "wall_seconds": "number",
     **_VERIFICATION_OVERRIDES}, reject_unknown=True,
    category="verification",
    summary=(
        "Run independent Test and Develop evidence checks locally in an isolated temporary directory; "
        "omitting required_cases discovers cases in changed Test-side Python or JavaScript files as required "
        "(skipped required tests fail as missing)."
    ),
    scope_kind="project",
    field_summaries={
        "required_cases": (
            "Optional list of required test case names or node IDs. When omitted, Python test_* functions and "
            "Node test()/it() literal names are discovered for the selected runner under test_targets "
            "(required_cases_mode='auto_discovered_all_tests') and any skipped required test fails with "
            "VERIFICATION_REQUIRED_CASES_MISSING; passing explicit required_cases scopes mandatory checks "
            "without skipping execution of other collected tests."
        ),
    },
    example_payload={"scope_id": "demo", "request_id": "verify-demo",
                     "test_task_id": "tests", "develop_task_id": "implement"})
COMMAND_CONTRACTS["verification.materialize_local"] = _contract(
    {"scope_id": "string"},
    {"verification_id": "string", "output_dir": "string"}, reject_unknown=True,
    category="verification",
    summary="Materialize a verified local combined tree into an isolated runnable directory without modifying the user checkout.",
    scope_kind="project", example_payload={"scope_id": "demo", "verification_id": _DEMO_DIGEST})
COMMAND_CONTRACTS["verification.screenshots"] = _contract(
    _SCOPE, {"verification_id": "string"}, reject_unknown=True, category="verification",
    summary="Read verified screenshot paths from a local verification in the active run.",
    scope_kind="project", example_payload={"scope_id": "demo", "verification_id": _DEMO_DIGEST})
COMMAND_CONTRACTS["review.record_visual"] = _contract(
    _WRITE | {"verification_id": "string", "verdict": "string", "summary": "string"},
    {"findings": "array", "reviewer_id": "string", "ergonomics_passed": "boolean", "aesthetics_passed": "boolean",
     "reviewer_model": "string", "reviewer_harness": "string", "reviewer_effort": "string"},
    reject_unknown=True, category="review",
    summary="Record a visual review bound to the active run's verification and screenshots.",
    scope_kind="project", example_payload={"scope_id": "demo", "request_id": "visual-review-demo",
                                           "verification_id": _DEMO_DIGEST, "verdict": "PASS",
                                           "summary": "Reviewed desktop and mobile screenshots."})
COMMAND_CONTRACTS["review.record_visual"]["fields"]["verdict"]["enum"] = list(VISUAL_REVIEW_VERDICTS)
COMMAND_CONTRACTS["review.evaluate_visual"] = _contract(
    _WRITE | {"config_groups": "array"},
    {"run_id": "string", "verification_id": "string", "constraints": "object",
     "ordered_option_ids": "array", "allow_same_family": "boolean", "timeout_seconds": "number"},
    reject_unknown=True, domain_validated=True, category="verification", scope_kind="project",
    summary="Evaluate persisted verification screenshots with a managed read-only visual reviewer.",
    example_payload={"scope_id": "demo", "request_id": "evaluate-visual-demo", "config_groups": ["local"]})
COMMAND_CONTRACTS["oracle.draft"] = _contract(
    {"scope_id": "string", "request_id": "string", "task_id": "string", "expected_revision": "integer",
     "author_attempt_id": "string", "content_ref": "string", "oracle_id": "string"},
    {"run_id": "string", "target_task_ids": "array", "document_path": "string",
     "intent_decisions": "array", "acceptance_checks": "array", **_ORACLE_DESIGN_FIELDS}, reject_unknown=True,
    category="oracle", summary="Record a Test Oracle draft for independent review.",
    scope_kind="project", revision_field="task_revision",
    field_summaries={"document_path": _ORACLE_DOCUMENT_PATH_SUMMARY},
    example_payload={"scope_id": "demo", "request_id": "draft-oracle", "task_id": "tests",
                     "expected_revision": 1, "author_attempt_id": "attempt-1", "content_ref": _DEMO_DIGEST,
                     "oracle_id": "oracle-1"})
COMMAND_CONTRACTS["oracle.review"] = _contract(
    {"scope_id": "string", "request_id": "string", "oracle_id": "string", "expected_revision": "integer",
     "review_ref": "string", "outcome": "string"},
    {"run_id": "string", "target_task_ids": "array"}, reject_unknown=True,
    category="oracle", summary="Record the independent review outcome for a draft Test Oracle.",
    scope_kind="project", revision_field="revision",
    example_payload={"scope_id": "demo", "request_id": "review-oracle", "oracle_id": "oracle-1",
                     "expected_revision": 1, "review_ref": _DEMO_DIGEST, "outcome": "accepted"})
COMMAND_CONTRACTS["oracle.bind"] = _contract(
    {"scope_id": "string", "request_id": "string", "oracle_id": "string", "expected_revision": "integer",
     "target_task_ids": "array"},
    {"run_id": "string", "allow_amended_tasks": "boolean"}, reject_unknown=True, category="oracle",
    summary="Bind a frozen Oracle to ready or planned Develop and verification Test tasks.",
    scope_kind="project", revision_field="revision",
    example_payload={"scope_id": "demo", "request_id": "bind-oracle", "oracle_id": "oracle-1",
                     "expected_revision": 1, "target_task_ids": ["hotfix"]})

COMMAND_CONTRACTS.update({
    "oracle.apply_decomposition": _contract(
        _WRITE | {"task_id": "string", "expected_revision": "integer", "author_attempt_id": "string",
                  "oracle_id": "string", "content_ref": "string", "review_ref": "string",
                  "actor_id": "string", "raw_message": "string"},
        {"run_id": "string", "workpacks": "object", "amendment_reason": "string", **_ORACLE_DESIGN_FIELDS},
        reject_unknown=True, category="oracle",
        summary="Freeze a reviewed Oracle and add its parallel workpacks in one operation.",
        scope_kind="project", revision_field="task_revision",
        example_payload={"scope_id": "demo", "request_id": "apply-workpacks", "task_id": "t-oracle",
                         "expected_revision": 1, "author_attempt_id": "attempt-1", "oracle_id": "oracle-1",
                         "content_ref": _DEMO_DIGEST, "review_ref": "c" * 64, "actor_id": "owner",
                         "raw_message": "Approve the workpacks."}),
    "harness.dispatch": _contract(
        _WRITE | {"purpose": "string", "config_groups": "array", "prompt": "string"},
        {"run_id": "string", "role": "string", "sandbox_mode": "string", "constraints": "object",
         "ordered_option_ids": "array", "input_refs": "array", "verification_id": "string",
         "attachment_relpaths": "array", "cwd_relpath": "string", "timeout_seconds": "number",
         "wait": "boolean", **_ASYNC_WAVE_SETTINGS},
        reject_unknown=True, category="execution", scope_kind="project", domain_validated=True,
        summary="Run an auxiliary review or analysis through a managed harness.",
        example_payload={"scope_id": "demo", "request_id": "review-diff", "purpose": "cross_review",
                         "config_groups": ["local"], "prompt": "Review the current diff."}),
    "harness.status": _contract(
        _SCOPE | {"dispatch_id": "string"}, reject_unknown=True, category="execution",
        scope_kind="project", domain_validated=True,
        summary="Read auxiliary harness progress, output and wakeup receipt.",
        example_payload={"scope_id": "demo", "dispatch_id": "dispatch-1"}),
    "task.dispatch": _contract(
        {"scope_id": "string", "request_id": "string", "task_id": "string",
         "expected_revision": "integer", "config_groups": "array"},
        {"run_id": "string", "workspace_prepare": "object", "ordered_option_ids": "array",
         "constraints": "object", "allow_cross_group": "boolean", "selection_reason": "string",
         "max_attempts_per_candidate": "integer", "max_total_attempts": "integer", "invocation": "object"},
        reject_unknown=True, category="task", summary="Select a resource and dispatch a ready task.",
        scope_kind="project", revision_field="task_revision",
        example_payload={"scope_id": "demo", "request_id": "dispatch-inspect", "task_id": "inspect",
                         "expected_revision": 1, "config_groups": ["local"]}),
    "project.wait": _contract(
        {"scope_id": "string"},
        {"after_cursor": "integer", "session_id": "string", "timeout_seconds": "number",
         "limit": "integer", "event_types": "array", "task_ids": "array", "attempt_ids": "array",
         "include_authority": "boolean", "ack_consumed": "boolean", "wait_for": "string",
         "wave_job_id": "string", "verification_id": "string",
         "include_brief": "boolean"}, reject_unknown=True,
        category="project", summary="Wait for matching durable project events after a cursor.",
        scope_kind="project", example_payload={"scope_id": "demo", "after_cursor": 0}),
    "task.batch_dispatch": _contract(
        _WRITE | {"config_groups": "array"},
        _BATCH_DISPATCH_FIELDS,
        reject_unknown=True, category="task", summary="Dispatch ready tasks within resource group capacity.",
        scope_kind="project", example_payload={"scope_id": "demo", "request_id": "dispatch-wave",
                                              "config_groups": ["local"]}),
    "wave.advance": _contract(
        _WRITE | {"config_groups": "array"},
        _WAVE_SETTINGS | _LEASE_SETTINGS | _ASYNC_WAVE_SETTINGS | {"async_mode": "boolean"},
        reject_unknown=True, category="wave", summary="Dispatch, wait for, and optionally verify a project wave.",
        scope_kind="project", example_payload={"scope_id": "demo", "request_id": "advance-wave",
                                              "config_groups": ["local"]}),
    "wave.acquire": _contract(
        _WRITE | {"config_groups": "array"}, _BATCH_DISPATCH_FIELDS | _LEASE_SETTINGS,
        reject_unknown=True, category="wave", scope_kind="project",
        summary="Grant ready tasks leases up to available resource capacity.",
        example_payload={"scope_id": "demo", "request_id": "acquire-wave", "config_groups": ["local"]}),
    "lease.release": _contract(
        _WRITE | _LEASE_RELEASE_FIELDS, _RUN, reject_unknown=True, category="lease", scope_kind="project",
        summary="Release completed attempts, optionally adopt native analysis output, and report available capacity.",
        item_schemas=_LEASE_RELEASE_ITEMS,
        example_payload={"scope_id": "demo", "request_id": "release-attempt",
                         "releases": [{"attempt_id": "attempt-1", "outcome": "SUCCEEDED"}]}),
    "lease.renew": _contract(
        _WRITE, _RUN | {"attempt_id": "string", "lease_id": "string", "lease_ttl_seconds": "integer"},
        reject_unknown=True, category="lease", scope_kind="project", summary="Extend an active lease.",
        example_payload={"scope_id": "demo", "request_id": "renew-attempt", "attempt_id": "attempt-1"}),
    "wave.collect_and_verify": _contract(
        _WRITE, _RUN | _LEASE_RELEASE_FIELDS | _VERIFICATION_OVERRIDES | {
            "attempt_ids": "array", "test_task_id": "string", "develop_task_id": "string",
            "develop_task_ids": "array", "compact": "boolean", "wall_seconds": "number",
        },
        reject_unknown=True, category="wave", scope_kind="project",
        summary="Collect completed leases and verify the combined local outputs.",
        item_schemas=_LEASE_RELEASE_ITEMS,
        example_payload={"scope_id": "demo", "request_id": "verify-wave", "attempt_ids": ["attempt-1", "attempt-2"]}),
    "wave.start": _contract(
        _WRITE | {"config_groups": "array"},
        _WAVE_SETTINGS | _LEASE_SETTINGS | _ASYNC_WAVE_SETTINGS | {"attach_running": "boolean"},
        reject_unknown=True, category="wave", scope_kind="project",
        summary="Start a durable background wave with an optional completion callback.",
        field_summaries={"attach_running": "Watch open CLI sandbox attempts in the current run. Defaults to true. "
                                           "Explicit task_ids always watch eligible attempts for those tasks."},
        example_payload={"scope_id": "demo", "request_id": "start-wave", "config_groups": ["local"]}),
    "wave.status": _contract(
        _SCOPE | {"wave_job_id": "string"}, reject_unknown=True, category="wave", scope_kind="project",
        summary="Read a background wave's dispatch, verification, and wakeup status.",
        example_payload={"scope_id": "demo", "wave_job_id": _DEMO_DIGEST}),
    "review.record_local": _contract(
        {**dict.fromkeys(("scope_id", "request_id", "review_id", "target_sha", "scope_label",
                          "reviewer_family", "reviewer_model", "reviewer_effort", "reviewer_session",
                          "outcome", "evidence_ref"), "string"),
         "author_families": "array", "author_sessions": "array", "independent_readonly": "boolean"},
        {"run_id": "string", "task_ids": "array", "invocation_source": "string"}, reject_unknown=True,
        category="review", summary="Record independent local review evidence for a commit.",
        scope_kind="project", example_payload={"scope_id": "demo", "request_id": "record-review",
            "review_id": "review-1", "target_sha": _DEMO_COMMIT, "scope_label": "local delivery",
            "reviewer_family": "Gemini", "reviewer_model": "gemini", "reviewer_effort": "high",
            "reviewer_session": "review-session", "outcome": "PASS", "evidence_ref": _DEMO_DIGEST,
            "author_families": ["GPT"], "author_sessions": ["author-session"], "independent_readonly": True}),
    "review.evaluate_local": _contract(
        {"scope_id": "string", "target_sha": "string"}, {"contributions": "object"}, reject_unknown=True,
        category="review", summary="Evaluate independent review coverage for a commit.",
        scope_kind="project", example_payload={"scope_id": "demo", "target_sha": _DEMO_COMMIT}),
    "project.brief": _contract(
        {"scope_id": "string"},
        {"include_details": "boolean", "target_sha": "string", "contributions": "object", "compact": "boolean"},
        reject_unknown=True,
        category="project", summary="Summarize verified evidence, gaps, and pending decisions.",
        scope_kind="project", example_payload={"scope_id": "demo"}),
    "home.paths.get": _contract(
        _SCOPE, reject_unknown=True, category="home", scope_kind="authority",
        summary="Inspect the current COCO_HOME and the user's allowed paths.",
        example_payload={"scope_id": "authority"}),
    "home.paths.update": _contract(
        _WRITE | {"action": "string"}, {"path": "string", "paths": "array"},
        reject_unknown=True, category="home", scope_kind="authority",
        summary="Add, remove, or replace the user's allowed COCO_HOME paths.",
        example_payload={"scope_id": "authority", "request_id": "reset-paths", "action": "set", "paths": []}),
    "resources.update": _contract(
        {"scope_id": "string", "expected_configuration_revision": "string", "changes": "object"},
        {"request_id": "string", "dry_run": "boolean", "source": "string"}, reject_unknown=True,
        category="resources", summary="Preview or apply a revision-checked resource configuration change.",
        scope_kind="authority", revision_field="configuration_revision",
        example_payload={"scope_id": "authority", "expected_configuration_revision": _DEMO_DIGEST,
                         "changes": {"groups": {"local": {"maxConcurrent": 2}}}, "dry_run": True}),
    "resources.overview": _contract(
        {"scope_id": "string"},
        {"project_id": "string", "route_preview": "object"}, reject_unknown=True,
        category="resources", summary="Read the resource inventory, capacity, and optional route preview.",
        scope_kind="authority", example_payload={"scope_id": "authority"}),
    "github.capabilities": _contract(
        {"scope_id": "string"},
        {"target_branch": "string", "run_id": "string"}, reject_unknown=True,
        category="github", summary="Inspect repository protections and supported GitHub delivery tiers.",
        scope_kind="project", example_payload={"scope_id": "demo", "target_branch": "main"}),
    "pr.complete_ready": _contract(
        {"scope_id": "string", "request_id": "string", "task_id": "string", "expected_revision": "integer"},
        {"run_id": "string"}, reject_unknown=True,
        category="pr", summary="Complete a task using evidence from an eligible ready pull request.",
        scope_kind="project", revision_field="revision",
        example_payload={"scope_id": "demo", "request_id": "complete-ready", "task_id": "implement",
                         "expected_revision": 1}),
    "candidate.freeze_local": _contract(
        _WRITE | {"candidate_id": "string"},
        {"run_id": "string", "verification_id": "string", "bundle_sha256": "string", "notes": "string"},
        reject_unknown=True, category="candidate", summary="Freeze an immutable verified local delivery candidate.",
        scope_kind="project", example_payload={"scope_id": "demo", "request_id": "freeze-local",
                                              "candidate_id": "local-v1"}),
    "candidate.evaluate": _contract(
        {"scope_id": "string", "candidate_id": "string"},
        {"target": "string", "release_target": "string", "current_main_sha": "string",
         "expected_binding": "object", "decision_refs": "array", "required_human_ac": "array",
         "observation_ref": "string"}, reject_unknown=True,
        category="candidate", summary="Evaluate frozen candidate evidence and release eligibility.",
        scope_kind="project", example_payload={"scope_id": "demo", "candidate_id": "candidate-1"}),
})

COMMAND_CONTRACTS["home.paths.update"]["fields"]["action"]["enum"] = ["add", "remove", "set"]
COMMAND_CONTRACTS["task.retry"]["fields"]["effort"]["enum"] = list(_RETRY_EFFORTS)
COMMAND_CONTRACTS["project.wait"]["fields"]["wait_for"]["enum"] = [
    "any", "task_terminal", "wave_terminal", "verification_terminal",
]

for _name, _values in (
    ("design_profile", DESIGN_PHILOSOPHY_PROFILES),
    ("execution_mode", LEASE_EXECUTION_MODES),
    ("notify_on", ("wave_terminal", "any_terminal", "failed_only", "none")),
):
    for _command in COMMAND_CONTRACTS.values():
        if _name in _command["fields"]:
            _command["fields"][_name]["enum"] = list(_values)

for _name, _values in (
    ("purpose", ("cross_review", "visual_review", "analysis")),
    ("role", ("review", "visual_review", "test", "develop")),
    ("sandbox_mode", ("read_only",)),
):
    COMMAND_CONTRACTS["harness.dispatch"]["fields"][_name]["enum"] = list(_values)


for _name in ("verification.local", "wave.advance", "wave.start", "wave.collect_and_verify"):
    for _field in ("python_executable", "node_executable"):
        COMMAND_CONTRACTS[_name]["fields"][_field]["nullable"] = True


def _pointer(name):
    return "/" + str(name).replace("~", "~0").replace("/", "~1")


def validate_command_payload(command, payload):
    contract = COMMAND_CONTRACTS.get(command)
    if command == "task.retry" and "effort" in payload:
        if payload["effort"] not in _RETRY_EFFORTS:
            raise DeliveryError("INPUT_INVALID", "Use one of the allowed retry effort values",
                                details={"field_path": "/effort", "allowed_values": list(_RETRY_EFFORTS)})
        if payload.get("escalate_effort") is True:
            raise DeliveryError("INPUT_INVALID", "effort and escalate_effort=true are mutually exclusive",
                                details={"field_path": "/effort"})
    # These legacy handlers own validation order and result semantics (including
    # failed result adoption and registration's expected_absent permission check).
    if contract is None or (contract["domain_validated"] and command not in {
        "harness.dispatch", "harness.status", "review.evaluate_visual",
    }):
        return
    aliases = contract["legacy_fields"]
    legacy = [{"field_path": _pointer(old), "replacement": _pointer(new)}
              for old, new in aliases.items() if old in payload]
    supplied_aliases = {new for old, new in aliases.items() if old in payload}
    if command == "verification.local" and "develop_task_ids" in payload:
        supplied_aliases.add("develop_task_id")
    missing = [_pointer(name) for name in contract["required_fields"]
               if name not in payload and name not in supplied_aliases]
    unknown = [_pointer(name) for name in payload
               if (contract["reject_unknown"] and name not in contract["fields"] and name not in aliases)
               or (command.startswith("handoff.") or command == "recover.apply") and name in {"key", "password"}]
    types = []
    for name, meta in contract["fields"].items():
        if name in payload:
            if meta.get("nullable") and payload[name] is None:
                continue
            actual = json_type_name(payload[name])
            expected = meta["type"]
            if (actual != expected and (expected, actual) != ("number", "integer")
                    or expected == "string" and not payload[name].strip()):
                types.append({"field_path": _pointer(name), "expected_type": meta["type"], "actual_type": actual})
            elif meta.get("enum") and payload[name] not in meta["enum"]:
                types.append({"field_path": _pointer(name), "expected_type": meta["type"], "actual_type": actual,
                              "allowed_values": meta["enum"]})
    if not (legacy or missing or unknown or types):
        if command == "verification.local":
            try:
                _validate_verification_develop_inputs(payload)
            except DeliveryError as error:
                raise enrich_input_invalid(error, command, payload) from error
        if command in {"wave.advance", "wave.start"} and not 0 <= payload.get("timeout_seconds", DEFAULT_WAVE_TIMEOUT_SECONDS) <= 1800:
            error = DeliveryError("INPUT_INVALID", "timeout_seconds must be finite and within 0..1800",
                                  details={"field_path": "/timeout_seconds"})
            raise enrich_input_invalid(error, command, payload)
        for field, predicate in (
            ("lease_ttl_seconds", lambda n: 30 <= n <= 7200),
            ("max_grants", lambda n: n > 0),
        ):
            if field in contract["fields"] and field in payload and not predicate(payload[field]):
                error = DeliveryError("INPUT_INVALID", f"Invalid {field}", details={"field_path": _pointer(field)})
                raise enrich_input_invalid(error, command, payload)
        if ("execution_mode" in contract["fields"] and payload.get("execution_mode") == "native_lease"
                and not payload.get("caller_harness")):
            error = DeliveryError("INPUT_INVALID", "native_lease requires caller_harness",
                                  details={"field_path": "/caller_harness"})
            raise enrich_input_invalid(error, command, payload)
        if command == "wave.advance" and not payload.get("async_mode") and payload.keys() & (_LEASE_SETTINGS | _ASYNC_WAVE_SETTINGS).keys():
            error = DeliveryError("INPUT_INVALID", "Lease and callback settings require async_mode=true",
                                  details={"field_path": "/async_mode"})
            raise enrich_input_invalid(error, command, payload)
        return
    if legacy:
        path, message = legacy[0]["field_path"], "Replace legacy input fields with their current names"
    elif missing:
        path, message = missing[0], "Supply the missing required fields"
    elif unknown:
        path, message = unknown[0], "Remove unsupported input fields"
    else:
        path, message = types[0]["field_path"], "Use the required JSON type and non-empty string fields"
    raise DeliveryError("INPUT_INVALID", f"{message}: {path}", details={
        "contract_version": CONTRACT_VERSION, "command": command, "field_path": path,
        "missing_fields": missing, "unknown_fields": unknown, "legacy_fields": legacy,
        "type_errors": types, "recoverable_action": "Inspect command.contract and correct the reported fields before retrying."})


def _validate_verification_develop_inputs(payload):
    for singular, plural in (("develop_task_id", "develop_task_ids"),
                             ("expected_develop_commit", "expected_develop_commits")):
        if singular in payload and plural in payload:
            raise DeliveryError("INPUT_INVALID", f"Specify only one of {singular} and {plural}",
                                details={"field_path": _pointer(plural)})
    if "develop_task_ids" in payload:
        ids = payload["develop_task_ids"]
        if not (1 <= len(ids) <= 16
                and all(isinstance(tid, str) and tid and tid == tid.strip() for tid in ids)
                and len(set(ids)) == len(ids)):
            raise DeliveryError("INPUT_INVALID", "develop_task_ids must contain 1..16 distinct trimmed non-blank IDs",
                                details={"field_path": "/develop_task_ids"})
    else:
        ids = [payload["develop_task_id"]]
    if "expected_develop_commit" in payload and len(ids) > 1:
        raise DeliveryError(
            "INPUT_INVALID",
            "Use expected_develop_commits instead of expected_develop_commit when verifying multiple Develop tasks",
            details={"field_path": "/expected_develop_commit"},
        )
    for tid, sha in payload.get("expected_develop_commits", {}).items():
        if tid not in ids or not isinstance(sha, str) or not _COMMIT.fullmatch(sha.lower()):
            raise DeliveryError("INPUT_INVALID", "Expected Develop commits must map selected task IDs to full Git SHAs",
                                details={"field_path": "/expected_develop_commits" + _pointer(tid)})


_CATALOG_FIELDS = ("category", "summary", "scope_kind", "required_fields", "optional_fields", "revision_field",
                   "example_payload")
_WAVE_JOB_KEYS = ("wave_job_id", "scope_id", "run_id", "status", "start_cursor", "dispatch", "watched_attempt_ids",
                  "verification_status", "wakeup_receipt", "created_at", "granted", "deferred", "callback_registered")
_RESOURCE_CANDIDATE_KEYS = (
    "role", "config_groups", "constraints", "configuration_revision", "semantic_digest", "source_schema",
    "policy_revision", "probe_revision", "capacity_by_group", "candidates", "exclusions", "wait_reason",
    "candidate_set_id", "source_diagnostic", "last_successful_load_at", "capacity_scope", "authority_id",
)
_RESOURCE_SCHEMA_KEYS = ("reader_versions", "migration_paths", "valid", "source_schema", "source_file_digest",
                         "configuration_revision", "semantic_digest", "diagnostics")
# Daemon job submissions return a job receipt. Synchronous controller writes return a result.
_JOB_SUBMISSIONS = frozenset("""
    artifacts.fetch branch.push branch.push.reconcile database.backup doctor handoff.export handoff.import
    handoff.keygen recover.github resources.migrate resources.probe specs.snapshot specs.validate stage.create
    pr.open pr.open.reconcile pr.refresh pr.complete_ready pr.sync.prepare pr.ready pr.ready.reconcile
    pr.integrate pr.integrate.reconcile review.request review.request.reconcile report.submit
    candidate.freeze candidate.accept candidate.reject candidate.review.open candidate.review.open.reconcile
    candidate.review.request candidate.review.request.reconcile
    merge_queue.start merge_queue.advance merge_queue.reconcile
    verification.prepare verification.observe verification.reconcile verification.retry
    promotion.open promotion.open.reconcile promotion.prepare promotion.reconcile
    promotion.apply promotion.apply.reconcile release.approve release.request release.advance
    release.smoke.observe release.finalize workspace.prepare
""".split())
_HARNESS_DISPATCH_KEYS = ("dispatch_id", "status", "purpose", "sandbox_mode", "attempt_id", "selected_option",
                          "live_progress", "output_ref", "output_excerpt", "error", "wakeup_receipt")
_OBJECT_KEYS = {
    "harness.status": _HARNESS_DISPATCH_KEYS,
    "candidate.evaluate": ("candidate_id", "target", "eligible", "verdict", "hold", "binding",
                           "asset_digests_verified", "effective_decision_ids", "blocking_reasons"),
    "change.get": ("change_id", "state", "revision"),
    "command.contract": ("command", *_CATALOG_FIELDS, "contract_version", "fields", "reject_unknown",
                         "legacy_fields", "response_shape", "examples"),
    "command.list": ("contract_version", "commands"),
    "daemon.health": ("python", "sqlite", "database_schema", "platform", "permission_mode", "resource_readers",
                      "resources_source", "resources_loaded", "configured_groups"),
    "daemon.stop": ("stopped", "already_stopped"),
    "database.inspect_schema": ("status", "schema_version", "supported_versions", "migration"),
    "feedback.get": ("feedback_id", "category", "candidate_id", "state", "revision"),
    "github.capabilities": ("target_branch", "native_merge_queue_available", "classic_protection_enabled",
                            "strict_status_checks", "single_writer_app_restricted", "required_checks",
                            "missing_policy_checks", "identity_mode", "configured_delivery_tier",
                            "configured_merge_policy", "supported_tiers", "effective_status", "blocking_reasons"),
    "handoff.authority": ("authority_id", "ed25519_public_key", "public_key_fingerprint"),
    "handoff.prepare": ("prepare_id", "source_project_id", "target_project_id", "checkpoint_id", "authority_status"),
    "harness.probe": ("harness", "family", "binary", "binary_path", "found", "installed", "version",
                      "version_exit_code", "adapter", "version_status", "capabilities", "observed_capabilities",
                      "missing_receipts", "allowed_deliver_to"),
    "home.paths.get": ("current_home", "tcc_restricted", "allowed_by_user_policy", "tcc_root", "tcc_protected_roots",
                       "allowed_paths", "recommended_paths", "policy_path", "allowed_paths_file", "recoverable_action"),
    "job.status": ("job_id", "command", "status", "revision"),
    "metrics.read": ("scope_id", "samples"),
    "object.get": ("object_ref", "content"),
    "project.brief": ("project_summary", "oracles", "task_counts", "tasks", "verified_evidence", "evidence_gaps",
                      "pending_decisions", "next_actions", "resource_summary", "candidate_evaluations",
                      "cross_review_summary", "visual_review_summary", "local_delivery_summary", "local_candidates",
                      "details", "markdown"),
    "project.policy.get": ("project_id", "policy_revision", "configuration_revision", "profile_revision",
                           "policy", "spec_profile"),
    "project.status": ("project", "tasks", "attempts"),
    "project.wait": ("scope_id", "events", "after_cursor", "next_cursor", "latest_cursor", "matched", "timed_out",
                     "idle", "gap_detected", "snapshot_required", "stopped", "brief"),
    "recover.apply": ("project_id", "authority_status", "control_status", "checkpoint_id", "keep_tasks", "rebuild_tasks"),
    "recover.plan": ("project_id", "selected_checkpoint", "keep_tasks", "rebuild_tasks", "rebuild_reasons",
                     "quarantined_attempts", "missing_inputs", "remote_facts", "remote_operations",
                     "remote_operations_to_reconcile", "required_reauth", "authority_status", "estimated_rework",
                     "next_actions", "permission_boundary"),
    "release.status": ("candidate_id", "candidate_revision", "permission_mode", "permission_status",
                       "permission_boundary", "decision", "hold", "acceptance_ref", "release_approval_ref",
                       "promotion", "release", "operations"),
    "report.validate": ("valid", "report_id", "report_ref", "authored_report_ref", "source_commit", "candidate_id"),
    "resources.candidates": _RESOURCE_CANDIDATE_KEYS,
    "resources.diagnose": (*_RESOURCE_CANDIDATE_KEYS, "excluded_candidates", "observations"),
    "resources.inspect_schema": _RESOURCE_SCHEMA_KEYS,
    "resources.migrate_plan": ("source_schema", "target_schema", "source_file_digest", "target_file_digest",
                               "configuration_revision", "target_configuration_revision", "semantic_digest",
                               "semantic_equivalent", "changed", "applicable", "diff", "unknown_fields"),
    "resources.overview": ("configuration_revision", "source_schema", "loaded", "groups", "options",
                           "active_attempts", "queued_attempts", "projects", "latest_cursor", "route_preview"),
    "resources.reload": ("loaded", "snapshot", "configuration_revision", "last_successful_load_at", "diagnostic",
                         "new_dispatch_blocked"),
    "resources.validate": _RESOURCE_SCHEMA_KEYS,
    "resume.brief": ("project_id", "state", "control_status", "baseline_ref", "task_count", "tasks", "omitted_tasks",
                     "details_command", "history"),
    "review.evaluate_local": ("target_sha", "status", "coverage", "covered_scopes", "pending_scopes"),
    "session.status": ("session_id", "harness", "caller", "displayed_cursor", "consumed_cursor", "capabilities",
                       "revision"),
    "setup.github_apps": ("leader", "test", "develop", "integrate"),
    "stage.get": ("project_id", "previous_run_id", "phase_id", "target_branch", "base_commit", "state",
                  "control_status", "stage_decision_ref", "stage_protection_ref", "run_id", "revision", "current",
                  "released_candidate_id", "release_report_ref", "record", "record_index"),
    "stage.list": ("project_id", "current_run_id", "stages"),
    "subagent.status": ("attempt_id", "task_id", "state", "revision", "spool_logs", "spool_bytes",
                        "last_spool_write_at", "last_heartbeat_at", "last_activity_at", "activity_source",
                        "spool_buffering", "live_progress", "suspect_diagnostics"),
    "task.context": ("schema_version", "project_id", "run_id", "task_id", "task_revision", "task_brief_digest",
                     "attempt_id", "authority_epoch", "goal", "role", "workspace", "owned_paths", "role_rules",
                     "applicable_instructions", "inputs", "dependencies", "task_brief", "context_transport",
                     "context_budget_bytes", "result_protocol", "retry_context"),
    "task.get": ("task_id", "task_revision", "role", "kind", "state", "revision"),
    "verification.materialize_local": ("verification_id", "combined_tree", "output_dir", "materialized_delivery_dir",
                                       "test_commit", "develop_commit", "develop_commits", "target_branch"),
    "verification.screenshots": ("verification_id", "combined_tree", "status", "screenshots", "ui_probe_summary"),
    "wave.status": (*_WAVE_JOB_KEYS, "verification", "error", "finished_at", "attempts"),
}
_ARRAY_ITEM_KEYS = {
    "checkpoint.list": ("checkpoint_id", "manifest", "portable_manifest_digest", "revision"),
    "events.read": ("seq", "kind", "data"),
}
_RESULT_KEYS = {
    "harness.dispatch": _HARNESS_DISPATCH_KEYS,
    "review.evaluate_visual": (
        "review_id", "verification_id", "combined_tree", "screenshot_digests", "run_id",
        "verdict", "summary", "findings", "ergonomics_passed", "aesthetics_passed",
        "review_source", "independent_readonly", "reviewer_id", "reviewer_model", "reviewer_family",
        "reviewer_harness", "reviewer_effort", "option_id", "attempt_id", "dispatch_id",
        "author_models", "author_families", "same_family_warning", "evidence_ref", "recorded_at", "revision",
    ),
    "baseline.confirm": ("project_id", "state", "baseline_ref", "baseline_revision", "delivery_mode", "revision"),
    "candidate.freeze_local": ("candidate_id", "run_id", "verification_id", "combined_tree", "oracle_id", "test_commit",
                               "develop_commits", "bundle_sha256", "notes", "revision"),
    "lease.release": ("released", "pending", "available_slots", "next_deferred_task_ids"),
    "oracle.apply_decomposition": ("oracle_id", "state", "oracle_content_ref", "author_attempt_id",
                                   "task_ids", "task_input_digests", "revision"),
    "task.retry": ("task_id", "task_revision", "state", "retry_reason", "retry_from_attempt_id", "retry_effort_to",
                   "revision"),
    "wave.acquire": ("scope_id", "granted", "deferred", "quota"),
    "wave.collect_and_verify": ("verification", "brief", "release"),
    "wave.start": _WAVE_JOB_KEYS,
}


def _response_shape(command):
    if command in _ARRAY_ITEM_KEYS:
        return {"envelope": "top_level_array", "top_level_keys": [], "item_keys": list(_ARRAY_ITEM_KEYS[command])}
    if command in _JOB_SUBMISSIONS:
        return {"envelope": "top_level_object", "top_level_keys": ["accepted", "job_id", "events_cursor"]}
    if command in _OBJECT_KEYS:
        return {"envelope": "top_level_object", "top_level_keys": list(_OBJECT_KEYS[command])}
    shape = {"envelope": "envelope_result", "top_level_keys": ["accepted", "result", "events_cursor"]}
    if command in _RESULT_KEYS:
        shape["result_keys"] = list(_RESULT_KEYS[command])
    return shape


def inspect_command_contract(command):
    if not isinstance(command, str) or command not in COMMAND_CONTRACTS:
        raise DeliveryError("COMMAND_UNSUPPORTED", f"Unknown command {command}")
    contract = COMMAND_CONTRACTS[command]
    result = {**_catalog_entry(command, contract), "contract_version": CONTRACT_VERSION,
              "fields": deepcopy(contract["fields"]),
              "reject_unknown": contract["reject_unknown"],
              "legacy_fields": dict(contract["legacy_fields"]),
              "response_shape": _response_shape(command)}
    if "examples" in contract:
        result["examples"] = deepcopy(contract["examples"])
    return result


def _catalog_entry(command, contract):
    return {"command": command, **deepcopy({key: contract[key] for key in _CATALOG_FIELDS})}


def list_command_contracts(category=None, *, names_only=False):
    commands = [(command, contract) for command, contract in sorted(COMMAND_CONTRACTS.items())
                if category is None or contract["category"] == category]
    if names_only:
        return {"commands": [command for command, _ in commands]}
    return {"contract_version": CONTRACT_VERSION,
            "commands": [_catalog_entry(command, contract) for command, contract in commands]}


def enrich_input_invalid(error, command, payload):
    if not isinstance(error, DeliveryError) or error.code != "INPUT_INVALID":
        return error
    details = error.details
    path = details.get("path")
    if isinstance(path, (list, tuple)):
        path = "".join(_pointer(part) for part in path)
    elif isinstance(path, str) and not path.startswith("/"):
        path = _pointer(path)
    defaults = {"contract_version": CONTRACT_VERSION, "command": command,
                "field_path": path or "/payload", "missing_fields": [], "unknown_fields": [],
                "legacy_fields": [], "type_errors": [],
                "recoverable_action": "Inspect command.contract and correct the reported input before retrying."}
    for name, value in defaults.items():
        details.setdefault(name, value)
    return error
