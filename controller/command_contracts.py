"""Public command input metadata and value-free validation errors."""
from .errors import DeliveryError

CONTRACT_VERSION = "1.0"
SENSITIVE_FIELD_NAMES = frozenset({
    "token", "coco_token", "github_token", "gh_token", "access_token", "api_key",
    "private_key", "access_key", "bearer", "authorization", "password", "passwd",
    "secret", "client_secret", "key", "raw_message", "credential",
})


def json_type_name(value):
    for cls, name in ((bool, "boolean"), (int, "integer"), (float, "number"),
                      (str, "string"), (list, "array"), (dict, "object")):
        if isinstance(value, cls):
            return name
    if value is None:
        return "null"
    return type(value).__name__


def _contract(required=None, optional=None, *, reject_unknown=False, legacy_fields=None):
    required, optional = required or {}, optional or {}
    return {"required_fields": list(required), "optional_fields": list(optional),
            "fields": {name: {"type": kind, "sensitive": name in SENSITIVE_FIELD_NAMES}
                       for name, kind in (required | optional).items()},
            "reject_unknown": reject_unknown, "legacy_fields": legacy_fields or {}}


# Complex commands retain their authoritative domain validators.
COMMAND_CONTRACTS = {name: _contract(optional={"scope_id": "string"}) for name in """
project.register project.attach project.status project.policy.apply project.policy.get
 task.get task.context task.submit_result task.complete task.retry plan.commit
 run.start run.pause run.resume run.cancel object.put object.get
 subagent.plan_chain subagent.reserve subagent.begin subagent.start subagent.bind
 subagent.cancel subagent.confirm_exit subagent.status subagent.reconcile_suspect
 subagent.report_start_failure subagent.waiting subagent.resume subagent.next_fallback
 events.read events.ack doctor metrics.read daemon.health daemon.stop
 decision.submit credential.issue checkpoint.create checkpoint.list
 resources.observe resources.recheck_failure resources.candidates resources.diagnose
 resources.inspect_schema resources.validate resources.migrate_plan resources.reload
 resources.migrate resources.probe harness.observe session.bind session.yield session.status
 change.propose change.apply change.get feedback.record feedback.get
 stage.get stage.list stage.create resume.brief job.status recover.plan recover.github
 database.inspect_schema database.backup workspace.prepare specs.validate specs.snapshot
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
""".split()}
COMMAND_CONTRACTS["oracle.register"] = _contract(
    {name: "integer" if name == "expected_revision" else "string" for name in (
        "scope_id", "request_id", "task_id", "expected_revision", "author_attempt_id",
        "content_ref", "review_ref", "oracle_id")},
    {"run_id": "string", "target_task_ids": "array"}, reject_unknown=True,
    legacy_fields={"oracle_content_ref": "content_ref", "expected_task_revision": "expected_revision",
                   "attempt_id": "author_attempt_id"})
COMMAND_CONTRACTS["verification.local"] = _contract(
    {"scope_id": "string", "request_id": "string", "test_task_id": "string", "develop_task_id": "string"},
    {"run_id": "string", "expected_test_commit": "string", "expected_develop_commit": "string",
     "required_cases": "array", "test_targets": "array", "wall_seconds": "number"}, reject_unknown=True)
COMMAND_CONTRACTS["oracle.draft"] = _contract(
    {"scope_id": "string", "request_id": "string", "task_id": "string", "expected_revision": "integer",
     "author_attempt_id": "string", "content_ref": "string", "oracle_id": "string"},
    {"run_id": "string", "target_task_ids": "array"}, reject_unknown=True)
COMMAND_CONTRACTS["oracle.review"] = _contract(
    {"scope_id": "string", "request_id": "string", "oracle_id": "string", "expected_revision": "integer",
     "review_ref": "string", "outcome": "string"},
    {"run_id": "string", "target_task_ids": "array"}, reject_unknown=True)
COMMAND_CONTRACTS["baseline.confirm"] = _contract(
    {"scope_id": "string", "request_id": "string", "expected_revision": "integer",
     "baseline": "object", "raw_message": "string", "actor_id": "string"},
    {"snapshots": "array", "spec_snapshots": "array", "snapshot_job_ids": "array",
     "baseline_ref": "string", "run_id": "string", "approval_ref": "string"})
COMMAND_CONTRACTS["command.contract"] = _contract(
    {"command": "string"}, {"scope_id": "string"}, reject_unknown=True)
COMMAND_CONTRACTS["harness.probe"] = _contract(
    {"scope_id": "string", "harness": "string"},
    {"binary": "string", "family": "string"},
    reject_unknown=True,
)

COMMAND_CONTRACTS.update({
    "task.dispatch": _contract(
        {"scope_id": "string", "request_id": "string", "task_id": "string",
         "expected_revision": "integer", "config_groups": "array"},
        {"run_id": "string", "workspace_prepare": "object", "ordered_option_ids": "array",
         "constraints": "object", "allow_cross_group": "boolean", "selection_reason": "string",
         "max_attempts_per_candidate": "integer", "max_total_attempts": "integer", "invocation": "object"},
        reject_unknown=True),
    "project.wait": _contract(
        {"scope_id": "string"},
        {"after_cursor": "integer", "session_id": "string", "timeout_seconds": "number",
         "limit": "integer", "event_types": "array", "task_ids": "array", "attempt_ids": "array",
         "include_authority": "boolean", "ack_consumed": "boolean"}, reject_unknown=True),
    "review.record_local": _contract(
        {**dict.fromkeys(("scope_id", "request_id", "review_id", "target_sha", "scope_label",
                          "reviewer_family", "reviewer_model", "reviewer_effort", "reviewer_session",
                          "outcome", "evidence_ref"), "string"),
         "author_families": "array", "author_sessions": "array", "independent_readonly": "boolean"},
        {"run_id": "string", "task_ids": "array", "invocation_source": "string"}, reject_unknown=True),
    "review.evaluate_local": _contract(
        {"scope_id": "string", "target_sha": "string"}, {"contributions": "object"}, reject_unknown=True),
    "project.brief": _contract(
        {"scope_id": "string"},
        {"include_details": "boolean", "target_sha": "string", "contributions": "object"}, reject_unknown=True),
    "resources.update": _contract(
        {"scope_id": "string", "expected_configuration_revision": "string", "changes": "object"},
        {"request_id": "string", "dry_run": "boolean", "source": "string"}, reject_unknown=True),
    "resources.overview": _contract(
        {"scope_id": "string"},
        {"project_id": "string", "route_preview": "object"}, reject_unknown=True),
    "github.capabilities": _contract(
        {"scope_id": "string"},
        {"target_branch": "string", "run_id": "string"}, reject_unknown=True),
    "pr.complete_ready": _contract(
        {"scope_id": "string", "request_id": "string", "task_id": "string", "expected_revision": "integer"},
        {"run_id": "string"}, reject_unknown=True),
    "candidate.evaluate": _contract(
        {"scope_id": "string", "candidate_id": "string"},
        {"target": "string", "release_target": "string", "current_main_sha": "string",
         "expected_binding": "object", "decision_refs": "array", "required_human_ac": "array",
         "observation_ref": "string"}, reject_unknown=True),
})


def _pointer(name):
    return "/" + str(name).replace("~", "~0").replace("/", "~1")


def validate_command_payload(command, payload):
    contract = COMMAND_CONTRACTS.get(command)
    if contract is None:
        return
    aliases = contract["legacy_fields"]
    legacy = [{"field_path": _pointer(old), "replacement": _pointer(new)}
              for old, new in aliases.items() if old in payload]
    supplied_aliases = {new for old, new in aliases.items() if old in payload}
    missing = [_pointer(name) for name in contract["required_fields"]
               if name not in payload and name not in supplied_aliases]
    unknown = [_pointer(name) for name in payload
               if (contract["reject_unknown"] and name not in contract["fields"] and name not in aliases)
               or (command.startswith("handoff.") or command == "recover.apply") and name in {"key", "password"}]
    types = []
    for name, meta in contract["fields"].items():
        if name in payload:
            actual = json_type_name(payload[name])
            expected = meta["type"]
            if (actual != expected and (expected, actual) != ("number", "integer")
                    or expected == "string" and not payload[name].strip()):
                types.append({"field_path": _pointer(name), "expected_type": meta["type"], "actual_type": actual})
    if not (legacy or missing or unknown or types):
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


def inspect_command_contract(command):
    if not isinstance(command, str) or command not in COMMAND_CONTRACTS:
        raise DeliveryError("COMMAND_UNSUPPORTED", f"Unknown command {command}")
    contract = COMMAND_CONTRACTS[command]
    return {"command": command, "contract_version": CONTRACT_VERSION,
            "required_fields": list(contract["required_fields"]),
            "optional_fields": list(contract["optional_fields"]),
            "fields": {name: dict(meta) for name, meta in contract["fields"].items()},
            "legacy_fields": dict(contract["legacy_fields"])}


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
