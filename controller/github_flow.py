"""Durable engineering gates around trusted GitHub observations and operations."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re

from adapters.github import _structured_review_comment

from . import delivery
from .ci_checkout import _check_id, checkout_binding, checkout_selection, evaluate_checkout
from .context import dependency_satisfied, unlock_ready_tasks
from .errors import DeliveryError, require
from .permissions import (bind_report_permissions, require_distinct_role_apps, require_github_identity_mode,
                          require_supported_permission)
from . import pr_sync
from .stages import require_current_run, run_id
from .storage import canonical, digest
from .path_scope import changed_paths


_READ = {"report.validate", "github.capabilities"}
CANDIDATE_REVIEW_OPEN = "candidate.review.open"
CANDIDATE_REVIEW_REQUEST = "candidate.review.request"
CANDIDATE_REVIEW_WRITES = {CANDIDATE_REVIEW_OPEN, CANDIDATE_REVIEW_REQUEST}
CANDIDATE_REVIEW_RECONCILE = {f"{command}.reconcile": command for command in CANDIDATE_REVIEW_WRITES}
CANDIDATE_REVIEW_COMMANDS = CANDIDATE_REVIEW_WRITES | CANDIDATE_REVIEW_RECONCILE.keys()
_REMOTE_WRITES = {"pr.open", "review.request", pr_sync.READY} | CANDIDATE_REVIEW_WRITES
PR_RECONCILE = "pr.open.reconcile"
REVIEW_RECONCILE = "review.request.reconcile"
GITHUB_RECONCILIATIONS = {PR_RECONCILE: "pr.open", REVIEW_RECONCILE: "review.request",
                          pr_sync.READY_RECONCILE: pr_sync.READY} | CANDIDATE_REVIEW_RECONCILE
LOCAL_COMMIT_COMMANDS = {"pr.refresh", "pr.complete_ready", "artifacts.fetch", "report.submit", "candidate.freeze", pr_sync.SYNC}
_ROUTES = _READ | _REMOTE_WRITES | LOCAL_COMMIT_COMMANDS | GITHUB_RECONCILIATIONS.keys()
_DEFINITE_NO_WRITE = {
    "CI_CHECKS_NOT_PASSED", "CI_SHA_RELATIONSHIP_UNVERIFIED", "CI_CHECKOUT_UNVERIFIED", "GITHUB_PR_HEAD_CHANGED",
    "GITHUB_ROLE_UNCONFIGURED", "GITHUB_APP_AUTH_REJECTED", "GITHUB_TOKEN_UNAVAILABLE",
    "GITHUB_READ_UNAVAILABLE", "GITHUB_HTTP_ERROR", "PR_DIFF_INCOMPLETE", "PR_TREE_MODE_UNSUPPORTED",
    "GITHUB_TREE_INCOMPLETE", "PR_DIFF_STATUS_UNSUPPORTED", "PR_PATH_SCOPE_VIOLATION",
    "GITHUB_APP_FILE_NOT_PRIVATE", "GITHUB_APP_FILE_UNREADABLE", "GITHUB_APP_KEY_INVALID",
    "GITHUB_TOKEN_REF_UNKNOWN", "GITHUB_TOKEN_REQUEST_FAILED", "GITHUB_TOKEN_REQUEST_UNAVAILABLE",
    "GITHUB_TOKEN_RESPONSE_INVALID", "GITHUB_TOKEN_SCOPE_UNCONFIRMED",
    "GITHUB_REVIEW_TRIGGER_CONFIG_INVALID", "GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "GITHUB_REVIEW_TRIGGER_AUTH_REJECTED",
}
_PLAIN_FIELDS = {
    "pr.open": {"task_id", "title", "body", "draft", "expected_failure"},
    "pr.refresh": {"task_id", "checkout_evidence"},
    "pr.complete_ready": {"task_id", "run_id"},
    "github.capabilities": {"target_branch", "run_id"},
    pr_sync.SYNC: {"task_id", "expected_pr_revision", "phase_commit"},
    pr_sync.READY: {"task_id", "head_sha"},
    pr_sync.READY_RECONCILE: {"task_id", "original_request_id"},
    "review.request": {"task_id", "review_attempt"},
    PR_RECONCILE: {"task_id", "original_request_id"},
    REVIEW_RECONCILE: {"task_id", "original_request_id"},
    "artifacts.fetch": {"artifact_id", "workflow_run_id", "run_attempt", "source_commit"},
    "report.submit": {"report_id", "report_ref"},
    "report.validate": {"report_id"},
    "candidate.freeze": {"report_id", "checkout_evidence"},
    CANDIDATE_REVIEW_OPEN: {"candidate_id", "main_base_sha", "source_commit"},
    CANDIDATE_REVIEW_REQUEST: {"candidate_id", "checkout_evidence", "review_attempt"},
    **{command: {"candidate_id", "original_request_id"} for command in CANDIDATE_REVIEW_RECONCILE},
}
_COMPARISON_EVENTS = {"base_ref_changed", "automatic_base_change_succeeded", "base_ref_force_pushed",
                      "base_ref_deleted", "base_ref_restored", "head_ref_force_pushed", "head_ref_deleted",
                      "head_ref_restored"}


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _positive(value):
    return type(value) is int and value > 0


def validate_pr_action(command, payload):
    fields = {"scope_id", "request_id", "task_id"}
    if command in GITHUB_RECONCILIATIONS:
        fields.add("original_request_id")
        require(payload.keys() == fields, "INPUT_INVALID", "Use the exact reconciliation fields")
    elif command == pr_sync.SYNC:
        require(payload.keys() == fields | {"expected_revision", "expected_pr_revision", "phase_commit"}
                and _positive(payload["expected_revision"]) and _positive(payload["expected_pr_revision"])
                and _sha(payload["phase_commit"]), "INPUT_INVALID", "Provide task and PR revisions and the full phase commit")
    elif command == pr_sync.READY:
        require(payload.keys() == fields | {"expected_revision", "head_sha"}
                and _positive(payload["expected_revision"]) and _sha(payload["head_sha"]),
                "INPUT_INVALID", "Provide the PR revision and full current Test head")
    else:
        require(payload.keys() in (fields | {"expected_revision"}, fields | {"expected_revision", "review_attempt"}),
                "INPUT_INVALID", "Use the exact Review request fields")
        require(_positive(payload["expected_revision"]) and _positive(payload.get("review_attempt", 1)),
                "INPUT_INVALID", "Review request needs a positive revision and attempt")
    for field in fields:
        _required_text(payload, field)


def validate_candidate_review_action(command, payload):
    fields = {"scope_id", "request_id"} | _PLAIN_FIELDS[command]
    if command in CANDIDATE_REVIEW_WRITES:
        fields.add("expected_revision")
        require(_positive(payload.get("expected_revision")), "INPUT_INVALID", "Supply the current record revision")
    optional = {"review_attempt"} if command == CANDIDATE_REVIEW_REQUEST else set()
    require(payload.keys() in (fields, fields - optional), "INPUT_INVALID",
            "Use the exact Candidate Review command fields")
    for field in fields & {"scope_id", "request_id", "candidate_id", "original_request_id"}:
        _required_text(payload, field)
    if command == CANDIDATE_REVIEW_OPEN:
        require(_sha(payload.get("main_base_sha")) and _sha(payload.get("source_commit")),
                "INPUT_INVALID", "Provide full main and phase commits")
    if command == CANDIDATE_REVIEW_REQUEST:
        require(_positive(payload.get("review_attempt", 1)), "INPUT_INVALID", "Review attempt must be positive")
        try:
            checkout_selection(payload.get("checkout_evidence"))
        except delivery.DeliveryError as error:
            raise _gate_error(error) from None


def _required_text(data, key):
    value = data.get(key)
    require(_nonempty(value), "INPUT_INVALID", f"{key} is required")
    return value


def authorize_capabilities(scope, caller):
    require(scope != "authority" and not caller.delegated and caller.role in {"operator", "leader", "integrate"}
            and (caller.role == "operator" or caller.project_id == scope), "PERMISSION_REQUIRED",
            "This GitHub command requires an authenticated project coordinator")


def classic_protection_enabled(protection):
    return ((protection.get("enforce_admins") or {}).get("enabled") is True
            and all((protection.get(flag) or {}).get("enabled") is False
                    for flag in ("allow_force_pushes", "allow_deletions")))


def _required_checks(status):
    checks = {(entry["context"], app if _positive(app := entry.get("app_id")) else None)
              for entry in status.get("checks") or []}
    contexts = set(status.get("contexts") or []) - {name for name, _ in checks}
    return checks | {(name, None) for name in contexts}


def _missing_protection(error):
    return (error.code == "GITHUB_PROTECTION_READER_REQUIRED"
            or error.code in {"GITHUB_HTTP_ERROR", "GITHUB_PROTECTION_UNAVAILABLE"}
            and error.details.get("status") == 404)


def _missing_rules_or_queue(error):
    return (_missing_protection(error)
            or error.code in {"GITHUB_HTTP_ERROR", "GITHUB_PROTECTION_UNAVAILABLE"}
            and error.details.get("status") == 403)


def _sha(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", value))


def _review_fact_key(provider):
    return digest({key: provider[key] for key in (
        "format", "repository_id", "pr_number", "comment_id", "user_id", "app_id", "state",
    )})


def _structured_review_trigger(trigger, number, prompt_sha256):
    require(trigger is not None, "GITHUB_REVIEW_TRIGGER_UNAVAILABLE",
            "The fixed Review prompt requires the approved repository-scoped trigger user")
    return {**trigger, "pr_number": number, "comment": _structured_review_comment(trigger["marker"], prompt_sha256)}


def _requires_pr(task):
    return task["kind"] == "change" or task["role"] == "test" and task["kind"] == "verification"


def _verified_integration(pr, facts, repository_id, policy):
    proof = facts.get("integration") or pr.get("integration")
    if not proof or facts["actual_merged"] is not True or facts["included_in_phase"] is not True:
        return None
    checks = proof["checks"]
    relation = checks["sha_relationship"]
    mode = proof.get("write_mode")
    serial = mode == "atomic_base" and relation["kind"] == "serial_integration"
    gate = proof.get("gate_receipt") or {}
    native = (mode == "native_merge_queue" and relation["kind"] == "merge_group" and proof.get("entry_id")
              and _positive(gate.get("id")) and gate.get("head_sha") == proof["tested_sha"]
              and (checks.get("checkout_evidence") or {}).get("binding", {}).get("tested_sha") == proof["tested_sha"]
              and proof.get("queue_policy_digest") == digest(policy.get("merge_queue", {}).get("phase")))
    if (proof["number"] == pr["number"] and proof["base_ref"] == pr["base_ref"] and proof["head_ref"] == pr["head_ref"]
            and _repo_matches(repository_id, proof["repository_id"])
            and proof["head_sha"] == facts["head_sha"] == checks["target_sha"] == relation["target_sha"]
            and proof["merge_commit"] == facts["merge_commit"] and checks["status"] == "PASS" and checks["checks"]
            and proof["checks_policy_digest"] == digest(policy.get("integration_checks"))
            and relation["base_sha"] == proof["base_sha"] and (serial or native)
            and relation["tested_sha"] == checks["tested_sha"] == proof["tested_sha"]):
        return proof
    return None


def _error(code, message, **details):
    return DeliveryError(code, message, details=details)


def _gate_error(error):
    return _error(error.code, str(error), **error.details)


def _branch(value):
    return value.removeprefix("refs/heads/")


def _require_branch(value):
    require(
        _nonempty(value) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", value)
        and not value.endswith(("/", ".", ".lock")) and not any(part in value for part in ("..", "//", "/.")),
        "INPUT_INVALID", "Use a repository-local branch without a remote prefix",
    )
    return _branch(value)


def _repo_matches(configured, repository_id, full_name=None):
    return str(configured) == str(repository_id) or (
        isinstance(full_name, str) and configured.casefold() == full_name.casefold()
    )


def _timestamp(value):
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() is not None:
            return result
    except (TypeError, ValueError):
        pass
    raise _error("GITHUB_ARTIFACT_UNVERIFIED", "The workflow and artifact timestamps could not be validated")


@contextmanager
def _write_transaction(store):
    db = store.db
    require(not db.in_transaction, "STATE_CONFLICT", "GitHub flow requires its own database transaction")
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


class GitHubFlow:
    """Use immutable commands plus a durable outbox for GitHub writes."""

    def __init__(self, store, adapter, *, review_trigger=None):
        self.store = store
        self.adapter = adapter
        self.review_trigger = review_trigger

    def _find_record(self, scope, kind, key):
        row = self.store.db.execute(
            "SELECT revision,data FROM records WHERE scope=? AND kind=? AND id=?", (scope, kind, key),
        ).fetchone()
        return {**json.loads(row["data"]), "revision": row["revision"]} if row else None

    def _authorize(self, scope, caller, command, payload):
        if command in {"github.capabilities", "pr.complete_ready"}:
            authorize_capabilities(scope, caller)
            return
        require(caller.role == "operator" or caller.project_id == scope,
                "PERMISSION_REQUIRED", "Authenticated caller belongs to another project")
        coordinator = caller.role in {"operator", "leader"} and not getattr(caller, "delegated", False)
        own_pr = (command in {"pr.open", PR_RECONCILE} and caller.role in {"test", "develop", "integrate"}
                  and caller.task_id == payload.get("task_id"))
        own_ready = (command in {pr_sync.READY, pr_sync.READY_RECONCILE} and caller.role == "test"
                     and caller.task_id == payload.get("task_id"))
        require(coordinator or own_pr or own_ready, "PERMISSION_REQUIRED", "This caller cannot operate the GitHub flow")

    def _context(self, scope, caller, command, payload):
        project = self.store.get(scope, "project", scope)
        if command not in _READ:
            if command == "candidate.freeze" or command in CANDIDATE_REVIEW_COMMANDS:
                require_distinct_role_apps(project, getattr(self.adapter, "identity_mode", "distinct_role_apps"))
            elif self.adapter is not None:
                require_github_identity_mode(project, getattr(self.adapter, "identity_mode", "distinct_role_apps"))
            require(project["control_status"] != "RECOVERY_READ_ONLY", "AUTHORITY_LOST",
                    "Recovery remains read-only until authority is re-established")
            require_supported_permission(project)
        return project

    def _command(self, caller, request_id, fingerprint):
        row = self.store.db.execute(
            "SELECT digest,response FROM commands WHERE caller=? AND request_id=?", (caller.identity, request_id),
        ).fetchone()
        if row is None:
            return None
        require(row["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
        return json.loads(row["response"])

    def _save_response(self, caller, request_id, fingerprint, response, *, already_saved=False):
        if already_saved:
            self.store.db.execute(
                "UPDATE commands SET response=? WHERE caller=? AND request_id=? AND digest=?",
                (canonical(response), caller.identity, request_id, fingerprint),
            )
        else:
            self.store.db.execute(
                "INSERT INTO commands VALUES(?,?,?,?)", (caller.identity, request_id, fingerprint, canonical(response)),
            )

    def _accepted(self, scope, command, result):
        cursor = self.store.event(scope, command, {
            "operation_id": result.get("operation_id"), "task_id": result.get("task_id"),
            **({"candidate_id": result["candidate_id"]} if "candidate_id" in result else {}),
        })
        return {"accepted": True, "result": result, "events_cursor": cursor}

    def execute(self, command, payload, caller):
        require(command in _ROUTES and isinstance(payload, dict), "INPUT_INVALID", "Unsupported GitHub flow command")
        scope = _required_text(payload, "scope_id")
        common = {"scope_id"} if command in _READ else {"scope_id", "request_id", "expected_revision"}
        if command in GITHUB_RECONCILIATIONS:
            common = {"scope_id", "request_id"}
        require(not payload.keys() - common - _PLAIN_FIELDS[command], "INPUT_INVALID",
                "Request contains fields outside this GitHub command contract")
        if command in {"github.capabilities", "pr.complete_ready"} and "run_id" in payload:
            _required_text(payload, "run_id")
        if command in {pr_sync.SYNC, pr_sync.READY, pr_sync.READY_RECONCILE}:
            validate_pr_action(command, payload)
        if command in CANDIDATE_REVIEW_COMMANDS:
            validate_candidate_review_action(command, payload)
        self._authorize(scope, caller, command, payload)
        if command == "candidate.freeze" or command in CANDIDATE_REVIEW_COMMANDS:
            require_distinct_role_apps(self.store.get(scope, "project", scope),
                                       getattr(self.adapter, "identity_mode", "distinct_role_apps"))
        if command in GITHUB_RECONCILIATIONS:
            return self._reconcile_write(scope, command, payload, caller)
        if command in _READ:
            project = self._context(scope, caller, command, payload)
            if command == "github.capabilities":
                try:
                    return self._capabilities(project, payload)
                except delivery.DeliveryError as exc:
                    raise _gate_error(exc) from None
            return self._validate_saved_report(scope, _required_text(payload, "report_id"))
        request_id = _required_text(payload, "request_id")
        expected = payload.get("expected_revision")
        require(_positive(expected), "INPUT_INVALID", "expected_revision must identify an existing record")
        fingerprint = digest({"command": command, "payload": payload})

        with _write_transaction(self.store):
            previous = self._command(caller, request_id, fingerprint)
            if previous and "flow_pending" not in previous and "flow_rejected" not in previous:
                # Replay an already accepted command before any revision precondition.
                return previous
            if previous and "flow_rejected" in previous:
                error = previous["flow_rejected"]
                raise _error(error["code"], error["message"], **error["details"])
            project = self._context(scope, caller, command, payload)
            if command in _REMOTE_WRITES:
                try:
                    operation, reconcile_only = self._prepare_write(
                        scope, command, payload, caller, project, expected, previous,
                    )
                except (DeliveryError, delivery.DeliveryError) as error:
                    if command in {"review.request", pr_sync.READY} | CANDIDATE_REVIEW_WRITES and previous is None:
                        raise _error(error.code, str(error), **error.details, operation_status="REJECTED") from None
                    raise
                pending = {"flow_pending": operation["operation_id"]}
                if previous is None:
                    self._save_response(caller, request_id, fingerprint, pending)
            else:
                lookup = self._prepare_read(scope, command, payload, project, expected)
                if command == "report.submit":
                    result = self._submit_report(scope, payload, caller, project)
                    response = self._accepted(scope, command, result)
                    self._save_response(caller, request_id, fingerprint, response)
                    return response

        if command in _REMOTE_WRITES:
            return self._deliver_write(scope, command, payload, caller, request_id, fingerprint,
                                       operation, reconcile_only)
        try:
            facts = self._observe(scope, command, payload, project, lookup)
        except delivery.DeliveryError as exc:
            raise _gate_error(exc) from None
        with _write_transaction(self.store):
            previous = self._command(caller, request_id, fingerprint)
            if previous:
                return previous
            current = self._context(scope, caller, command, payload)
            require(current["revision"] == project["revision"], "STATE_CONFLICT",
                    "Project changed while GitHub facts were being collected")
            current_lookup = self._prepare_read(scope, command, payload, current, expected)
            require(current_lookup == lookup, "STATE_CONFLICT", "A dependency changed during GitHub observation")
            result = self._save_observation(scope, command, facts, lookup)
            response = self._accepted(scope, command, result)
            self._save_response(caller, request_id, fingerprint, response)
            return response

    def _task_pr(self, scope, task_id):
        task = self.store.get(scope, "task", task_id)
        pr = self.store.get(scope, "github_pr", task_id)
        require(not task.get("policy_revalidation") and task.get("task_revision") == pr["task_revision"]
                and task.get("brief_digest") == pr["task_brief_digest"] and task.get("current_attempt_id") == pr["attempt_id"],
                "EVIDENCE_STALE", "PR belongs to an earlier task version or attempt")
        return task, pr

    def _policy(self, project):
        policy = project.get("policy", {}).get("github")
        require(isinstance(policy, dict), "GITHUB_POLICY_MISSING", "Configure a versioned GitHub project policy")
        return policy

    def _capabilities(self, project, payload):
        from .merge_queue import matches_native_queue_rules, queue_gate_name

        if "run_id" in payload:
            require_current_run(project, payload["run_id"])
        target = _require_branch(payload.get("target_branch") or project["target_branch"])
        policy = project.get("policy", {}).get("github", {})
        tier = policy.get("delivery_tier", "tier3")
        merge_policy = policy.get("merge_policy", "L1_merge_queue")
        adapter_mode = getattr(self.adapter, "identity_mode", None)
        policy_mode = policy.get("identity_mode")
        shared = policy_mode == "shared_app" or adapter_mode == "shared_app"
        identity_mismatch = (
            adapter_mode is not None
            and (policy_mode or "distinct_role_apps") != adapter_mode
        )
        actual = self._capability_protection(target)
        rules = actual.get("active_rules", [])
        protection = actual.get("protection") or {}
        status = actual.get("required_status_checks") or {}
        registered = _required_checks(status)
        if target.startswith("phase/"):
            check_keys = ("integration_checks",)
        elif target == _require_branch(project["target_branch"]):
            check_keys = ("integration_checks",) if policy.get("integration_checks") else ("promotion_checks",)
        else:
            check_keys = ("promotion_checks",)
        configured = {}
        for key in check_keys:
            for check in policy.get(key) or []:
                name, app = (check, None) if isinstance(check, str) else (check["name"], check.get("app_id"))
                configured[name, app] = {"context": name, "app_id": app}
        pinned = {name for name, app in registered if app is not None}
        missing = [item for (name, app), item in configured.items()
                   if name not in pinned or app is not None and (name, app) not in registered]

        queue_policy = policy.get("merge_queue") or {}
        purpose = "phase" if target.startswith("phase/") else "promotion"
        prefix = (queue_policy.get(purpose) or {}).get("gate")
        integrate_app = actual.get("app_id")
        gates = []
        if prefix:
            gates = [queue_gate_name(prefix, target)]
        elif not queue_policy:
            business_names = {name for name, _ in configured}
            gates = [name for name in pinned
                     if name.endswith(f" [refs/heads/{target}]") and name not in business_names]
        gate_registered = _positive(integrate_app) and any((gate, integrate_app) in registered for gate in gates)
        native_queue = matches_native_queue_rules(rules) and gate_registered
        classic = classic_protection_enabled(protection)
        strict = status.get("strict") is True
        permits_merge_commit = (protection.get("required_linear_history") or {}).get("enabled") is False
        restrictions = protection.get("restrictions") or {}
        single_writer = (_positive(integrate_app) and [app.get("id") for app in restrictions.get("apps", [])] == [integrate_app]
                         and restrictions.get("users") == [] and restrictions.get("teams") == [])

        supported = []
        if classic and permits_merge_commit and not missing:
            if strict and registered:
                supported.append("tier2_standard_pr")
            if native_queue and not shared:
                supported.append("tier3_native_queue")
        reasons = []
        if identity_mismatch:
            reasons.append("IDENTITY_MODE_MISMATCH")
        if tier == "tier3" and not native_queue:
            reasons.append("NATIVE_MERGE_QUEUE_UNAVAILABLE")
        if missing:
            reasons.append("MISSING_REQUIRED_CHECKS")
        if tier == "tier3" and shared:
            reasons.append("SHARED_APP_FORBIDDEN_FOR_TIER3")
        if not classic:
            reasons.append("CLASSIC_PROTECTION_REQUIRED")
        elif not permits_merge_commit:
            reasons.append("LINEAR_HISTORY_FORBIDDEN")
        if classic and not strict and (tier == "tier2_standard_pr" or not native_queue):
            reasons.append("STRICT_STATUS_CHECKS_REQUIRED")
        if classic and not registered and not missing:
            reasons.append("REQUIRED_CHECKS_EMPTY")
        selected = "tier3_native_queue" if tier == "tier3" else tier
        effective = "PROTECTION_INCOMPLETE"
        if selected in supported and not identity_mismatch:
            effective = "READY"
        elif tier == "tier3" and "tier2_standard_pr" in supported and not identity_mismatch:
            effective = "DEGRADATION_DECISION_REQUIRED"
        return {
            "target_branch": target, "native_merge_queue_available": native_queue,
            "classic_protection_enabled": classic, "strict_status_checks": strict,
            "single_writer_app_restricted": single_writer,
            "required_checks": [{"context": name, "app_id": app}
                                for name, app in sorted(registered, key=lambda check: (check[0], check[1] or 0))],
            "missing_policy_checks": missing, "identity_mode": "shared_app" if shared else "distinct_role_apps",
            "configured_delivery_tier": tier, "configured_merge_policy": merge_policy,
            "supported_tiers": supported, "effective_status": effective, "blocking_reasons": reasons,
        }

    def _capability_protection(self, target):
        actual = None
        read_native = getattr(self.adapter, "native_queue_protection", None)
        if read_native:
            try:
                actual = read_native(target)
            except (DeliveryError, delivery.DeliveryError) as error:
                if not _missing_rules_or_queue(error) and error.code not in {
                    "GITHUB_QUEUE_PROTECTION_UNVERIFIED", "GITHUB_QUEUE_APP_ACTOR_REQUIRED", "GITHUB_QUEUE_READ_UNAVAILABLE",
                }:
                    raise
        read_classic = getattr(self.adapter, "serial_protection", None)
        if read_classic and (not actual or "strict" not in (actual.get("required_status_checks") or {})):
            try:
                classic = read_classic(target)
            except (DeliveryError, delivery.DeliveryError) as error:
                if not _missing_protection(error):
                    raise
            else:
                actual = {**(actual or {}), **(classic or {})}
        if actual is None:
            actual = {}
        if "active_rules" not in actual and (read_rules := getattr(self.adapter, "active_branch_rules", None)):
            try:
                actual["active_rules"] = read_rules(target)
            except (DeliveryError, delivery.DeliveryError) as error:
                if not _missing_rules_or_queue(error):
                    raise
        return actual

    def _pr_review_source(self, scope, policy, facts):
        if facts["review"]["status"] == "PASS":
            return "github_review"
        if facts["review"].get("code") == "REVIEW_BLOCKED":
            raise _error("INTEGRATION_PR_GATE_BLOCKED", "Remote GitHub review explicitly blocked the current PR head")
        if policy.get("allow_local_review_fallback") is True:
            from .intent import _evaluate_reviews

            local = _evaluate_reviews(facts["head_sha"], self.store.find(scope, "local_review"), None)
            if local["status"] == "review_covered":
                return "local_cross_family_fallback"
        raise _error("INTEGRATION_PR_GATE_BLOCKED", "The current PR needs verified review for its exact head")

    def _check_policy(self, project, task_role):
        policy = self._policy(project)
        checks = policy.get("pre_review_checks", {}).get(task_role)
        require(isinstance(checks, list) and bool(checks), "GITHUB_POLICY_MISSING",
                "There are no configured pre-review checks for this task role")
        revision = _required_text(policy, "review_policy_revision")
        return checks, revision

    @staticmethod
    def _current_checkout_policy(pr, policy, role):
        binding = (pr.get("ci", {}).get("checkout_evidence") or {}).get("binding") or {}
        settings = (policy.get("pre_review_checkout") or {}).get(role, {})
        if not binding or not settings or any(binding.get(key) != settings.get(key) for key in
                ("workflow_id", "workflow_path", "workflow_blob", "producer_job", "untrusted_step")):
            return False
        tested = binding["workflow_commits"][-1] if policy.get("pre_review_context") == "test_merge" else pr["head_sha"]
        return binding.get("tested_sha") == tested == pr["ci"].get("tested_sha")

    def _expected_failure(self, scope, task, declaration):
        if declaration is None:
            return None
        require(task["role"] == "test" and isinstance(declaration, dict), "INPUT_INVALID",
                "Only an independent Test PR can declare expected pre-implementation failure")
        expected_keys = {"requirement_refs", "failing_case_refs", "waiting_on_task_id", "reason", "check_names"}
        require(declaration.keys() == expected_keys, "INPUT_INVALID", "Incomplete expected failure declaration")
        for field in ("requirement_refs", "failing_case_refs", "check_names"):
            value = declaration[field]
            require(isinstance(value, list) and bool(value) and all(map(_nonempty, value)),
                    "INPUT_INVALID", f"Provide {field} for the expected failure")
        _required_text(declaration, "reason")
        pending = self.store.get(scope, "task", _required_text(declaration, "waiting_on_task_id"))
        require(pending["role"] == "develop" and pending["state"] != "DONE", "DEPENDENCY_UNSATISFIED",
                "Expected failure requires a still-pending Develop task")
        return declaration

    def _load_operation(self, operation_id):
        row = self.store.db.execute("SELECT status,data FROM outbox WHERE id=?", (operation_id,)).fetchone()
        return {**json.loads(row["data"]), "status": row["status"]} if row else None

    def _prepare_write(self, scope, command, payload, caller, project, expected, previous):
        if previous:
            operation = self._load_operation(previous["flow_pending"])
            require(operation is not None and operation["scope"] == scope and operation["command"] == command,
                    "STATE_CONFLICT", "Stored GitHub operation is missing or mismatched")
            return operation, True
        if command in CANDIDATE_REVIEW_WRITES:
            return self._prepare_candidate_review(scope, command, payload, project, expected)
        task_id = _required_text(payload, "task_id")
        if command == "pr.open":
            task = self.store.get(scope, "task", task_id)
            require(task["revision"] == expected, "STATE_CONFLICT", "Task revision changed")
            require(caller.role in {"operator", "leader"} or task["role"] == caller.role,
                    "PERMISSION_REQUIRED", "PR role must match the authenticated task")
            attempt_id = _required_text(task, "current_attempt_id")
            attempt = self.store.get(scope, "attempt", attempt_id)
            require(attempt.get("task_id") == task_id and attempt.get("task_revision") == task.get("task_revision")
                    and attempt.get("task_brief_digest") == task.get("brief_digest") and task.get("brief_digest")
                    and attempt.get("began_at") and task["state"] not in {"DONE", "CANCELLED"},
                    "DEPENDENCY_UNSATISFIED", "PR creation requires a current executing or completed task attempt")
            require(task["role"] in {"test", "develop", "integrate", "leader"}, "INPUT_INVALID", "Unknown PR role")
            head = _require_branch(task.get("worktree_branch", task.get("branch", f"feature/{task_id}")))
            require(head.startswith("feature/") and head != _branch(project["target_branch"]),
                    "PERMISSION_REQUIRED", "Task PR must originate from its feature branch")
            base = _require_branch(project["target_branch"])
            existing = self._find_record(scope, "github_pr", task_id)
            require(existing is None or existing["attempt_id"] == attempt_id and existing["head_ref"] == head
                    and existing["base_ref"] == base, "STATE_CONFLICT", "Task already owns an independent PR")
            agent = attempt.get("agent_instance_id") or attempt["attempt_id"]
            expected_failure = self._expected_failure(scope, task, payload.get("expected_failure"))
            draft = payload.get("draft", expected_failure is not None)
            require(type(draft) is bool and (expected_failure is None or draft), "INPUT_INVALID",
                    "Declare early expected CI failure on a draft PR")
            intent = {
                "role": task["role"], "task_id": task_id, "task_revision": task["task_revision"],
                "task_brief_digest": task["brief_digest"],
                "attempt_id": attempt_id, "agent_instance_id": agent, "head_ref": head, "base_ref": base,
                "title": _required_text(payload, "title"), "body": _required_text(payload, "body"), "draft": draft,
                "expected_failure": expected_failure, "owned_paths": task["owned_paths"],
            }
            key = {"task_id": task_id, "attempt_id": attempt_id, "head": head, "base": base}
        elif command == pr_sync.READY:
            task, pr = self._task_pr(scope, task_id)
            require(pr["revision"] == expected, "STATE_CONFLICT", "PR revision changed")
            attempt = self.store.get(scope, "attempt", pr["attempt_id"])
            head = payload["head_sha"]
            require(task["role"] == "test" and task["state"] in {"OUTPUT_READY", "VERIFYING"}
                    and not task.get("pending_change_id") and attempt["state"] == "SUCCEEDED"
                    and attempt.get("terminal_confirmed") is True and head in task["verified_git_commits"]
                    and pr["head_ref"].startswith("feature/") and pr["base_ref"] == _branch(project["target_branch"]),
                    "EVIDENCE_STALE", "Require the adopted Test output for this pull request")
            owner = self.store.get(scope, "branch_push", digest([int(project["repository_id"]), task["worktree_branch"]]))
            actor = self.adapter.pull_request_actor("test")
            require(pr.get("head_sha", head) == head == owner["head_sha"] and owner["role"] == "test"
                    and owner["attempt_id"] == attempt["attempt_id"] and owner["task_id"] == task_id
                    and owner["app_id"] == actor["app_id"],
                    "EVIDENCE_STALE", "Require the original Test App's confirmed push of the current PR head")
            intent = {"role": "test", "task_id": task_id, "task_revision": task["task_revision"],
                      "task_brief_digest": task["brief_digest"], "attempt_id": pr["attempt_id"], "actor": actor,
                      "repository_id": int(project["repository_id"]), "head_sha": head, "installation_id": owner["installation_id"],
                      **{field: pr[field] for field in ("number", "remote_id", "head_ref", "base_ref")}}
            key = {"number": pr["number"], "head_sha": head, "attempt_id": pr["attempt_id"]}
        else:
            review_attempt = payload.get("review_attempt", 1)
            require(_positive(review_attempt), "INPUT_INVALID", "Review attempt must be a positive integer")
            task, pr = self._task_pr(scope, task_id)
            require(pr["revision"] == expected, "STATE_CONFLICT", "PR revision changed")
            checks, policy_revision = self._check_policy(project, task["role"])
            ci = pr.get("ci", {})
            checkout = ci.get("checkout_evidence") or {}
            policy = self._policy(project)
            require(ci.get("status") == "PASS" and ci.get("target_sha") == pr.get("head_sha")
                    and ci.get("checks_policy_digest") == digest(checks) and pr.get("paths_valid") is True
                    and checkout and self._current_checkout_policy(pr, policy, task["role"])
                    and pr.get("remote_state") == "open", "CI_CHECKS_NOT_PASSED",
                    "Refresh the current PR and pass its required pre-review checks first")
            intent = {
                "role": task["role"], "task_id": task_id, "task_revision": task["task_revision"],
                "task_brief_digest": task["brief_digest"],
                "attempt_id": pr["attempt_id"], "number": pr["number"], "head_sha": pr["head_sha"],
                "tested_sha": ci["tested_sha"], "review_policy_revision": policy_revision,
                "checks": checks, "attempt": review_attempt, "checkout_proof": checkout,
            }
            if "review_prompt_sha256" in policy:
                intent["review_prompt_sha256"] = policy["review_prompt_sha256"]
            key = {"number": pr["number"], "head_sha": pr["head_sha"], "policy": policy_revision, "attempt": review_attempt}
        operation_id = delivery.operation_marker(command.replace(".", "-"), scope=scope, **key)
        operation = self._load_operation(operation_id)
        if operation is not None:
            current, previous_intent = intent, operation["intent"]
            if command == "review.request":
                checks_fields = {"checks", "tested_sha", "checkout_proof", "review_trigger"}
                current = {key: value for key, value in intent.items() if key not in checks_fields}
                previous_intent = {key: value for key, value in previous_intent.items() if key not in checks_fields}
            require(previous_intent == current, "STATE_CONFLICT", "GitHub operation is already bound to other input")
            if operation["status"] != "REJECTED":
                return operation, True
        if command == "review.request":
            pending = self.store.db.execute(
                "SELECT id,status,data FROM outbox WHERE kind='review' AND id<>?"
                " AND json_extract(data,'$.repository_id')=? AND json_extract(data,'$.intent.number')=?"
                " AND json_extract(data,'$.intent.head_sha')=?"
                " AND (json_extract(data,'$.intent.review_policy_revision')=? OR (? AND status IN ('PREPARED','DISPATCHED','UNKNOWN')))",
                (operation_id, project["repository_id"], intent["number"], intent["head_sha"], intent["review_policy_revision"],
                 "review_prompt_sha256" in intent),
            )
            for row in pending:
                others = json.loads(row["data"])
                require(row["status"] in {"CONFIRMED", "REJECTED"}, "STATE_CONFLICT",
                        "Reconcile the existing request before opening another Review attempt")
                require(row["status"] == "REJECTED" or others["intent"]["attempt"] != review_attempt,
                        "STATE_CONFLICT", "Another project already owns this Review attempt")
            if operation is not None:
                trigger = operation["intent"].get("review_trigger")
            elif self.review_trigger is not None:
                trigger = self.review_trigger.binding(int(project["repository_id"]), f"{self.adapter.owner}/{self.adapter.repo}")
                if trigger:
                    trigger = {**trigger, "marker": delivery.operation_marker(
                        "review", repository_id=trigger["repository_id"], pr_number=intent["number"],
                        head_sha=intent["head_sha"], policy_revision=intent["review_policy_revision"], attempt=review_attempt),
                        "head_ref": pr["head_ref"], "base_ref": pr["base_ref"]}
            else:
                trigger = None
            if "review_prompt_sha256" in intent and operation is None:
                trigger = _structured_review_trigger(trigger, intent["number"], intent["review_prompt_sha256"])
            require(review_attempt == 1 or trigger is not None, "GITHUB_REVIEW_TRIGGER_UNAVAILABLE",
                    "Configure the approved user trigger for additional Review attempts")
            if trigger is not None:
                intent["review_trigger"] = trigger
        operation = {
            "operation_id": operation_id, "scope": scope, "command": command, "intent": intent,
            "repository_id": project["repository_id"], "authority_epoch": project["epoch"],
        }
        kind = {"pr.open": "pull_request", pr_sync.READY: "pull_request.ready", "review.request": "review"}[command]
        self.store.db.execute(
            "INSERT INTO outbox VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,data=excluded.data",
            (operation_id, scope, kind, "PREPARED", canonical(operation)),
        )
        return {**operation, "status": "PREPARED"}, False

    def _candidate_review_identity(self, project, candidate_id, base, head):
        policy = self._policy(project)
        main = _require_branch(project.get("spec_profile", {}).get("activation_ref", "refs/heads/main"))
        phase = _require_branch(project["target_branch"])
        require(phase.startswith("phase/") and phase != main, "INTEGRATION_TARGET_INVALID",
                "Candidate review requires separate phase and activation refs")
        require(_nonempty(policy.get("review_actor")) and isinstance(policy.get("review_evidence"), dict),
                "REVIEW_UNCONFIRMED", "Configure the trusted Review service")
        return {"candidate_id": candidate_id, "role": "integrate", "repository_id": int(project["repository_id"]),
                "run_id": run_id(project), "authority_epoch": project["epoch"],
                "base_ref": main, "head_ref": phase, "base_sha": base, "head_sha": head,
                "review_policy_revision": _required_text(policy, "review_policy_revision"),
                "review_policy_digest": digest([policy["review_actor"], policy["review_evidence"]]),
                **({"review_prompt_sha256": policy["review_prompt_sha256"]} if "review_prompt_sha256" in policy else {})}

    def _candidate_review_record(self, scope, project, candidate_id):
        record = self._find_record(scope, "candidate_review", candidate_id)
        require(record is not None, "CANDIDATE_REVIEW_UNCONFIRMED", "Open the exact Candidate review pull request")
        identity = self._candidate_review_identity(project, candidate_id, record["base_sha"], record["head_sha"])
        require(all(record[key] == value for key, value in identity.items()), "EVIDENCE_STALE",
                "Candidate review belongs to another run, authority or Review policy")
        return record

    def _prepare_candidate_review(self, scope, command, payload, project, expected):
        candidate = payload["candidate_id"]
        if command == CANDIDATE_REVIEW_OPEN:
            require(project["revision"] == expected, "STATE_CONFLICT", "Project revision changed")
            require(self._find_record(scope, "candidate_review", candidate) is None
                    and self._find_record(scope, "candidate", candidate) is None,
                    "STATE_CONFLICT", "Candidate ID is already bound")
            intent = self._candidate_review_identity(project, candidate, payload["main_base_sha"], payload["source_commit"])
            kind = "pull_request.candidate_review"
            collision = self.store.db.execute(
                "SELECT 1 FROM outbox WHERE kind=? AND status IN ('PREPARED','DISPATCHED','UNKNOWN')"
                " AND json_extract(data,'$.intent.repository_id')=? AND json_extract(data,'$.intent.base_ref')=?"
                " AND json_extract(data,'$.intent.head_ref')=?",
                (kind, intent["repository_id"], intent["base_ref"], intent["head_ref"]),
            ).fetchone()
            key = {"candidate_id": candidate, "base_sha": intent["base_sha"], "head_sha": intent["head_sha"]}
        else:
            record = self._candidate_review_record(scope, project, candidate)
            require(record["revision"] == expected, "STATE_CONFLICT", "Candidate review revision changed")
            attempt = payload.get("review_attempt", 1)
            require(all(request["review_attempt"] != attempt for request in record["review_requests"]),
                    "STATE_CONFLICT", "Review attempt already has a confirmed request")
            require(self.review_trigger is not None, "GITHUB_REVIEW_TRIGGER_UNAVAILABLE",
                    "Configure the approved Candidate Review trigger user")
            trigger = self.review_trigger.binding(record["repository_id"], f"{self.adapter.owner}/{self.adapter.repo}")
            require(trigger is not None, "GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "No approved Review trigger for this repository")
            marker = delivery.operation_marker("review", repository_id=record["repository_id"], pr_number=record["number"],
                                               head_sha=record["head_sha"], policy_revision=record["review_policy_revision"],
                                               attempt=attempt)
            trigger = {**trigger, "marker": marker, "head_ref": record["head_ref"], "base_ref": record["base_ref"]}
            if "review_prompt_sha256" in record:
                trigger = _structured_review_trigger(trigger, record["number"], record["review_prompt_sha256"])
            intent = {**record, "attempt": attempt, "checkout_selection": payload["checkout_evidence"], "review_trigger": trigger}
            kind = "review.candidate"
            collision = self.store.db.execute(
                "SELECT 1 FROM outbox WHERE kind=? AND status IN ('PREPARED','DISPATCHED','UNKNOWN')"
                " AND json_extract(data,'$.intent.repository_id')=? AND json_extract(data,'$.intent.number')=?",
                (kind, record["repository_id"], record["number"]),
            ).fetchone()
            key = {"number": record["number"], "head_sha": record["head_sha"],
                   "policy": record["review_policy_revision"], "attempt": attempt}
        require(collision is None, "OPERATION_UNKNOWN", "Reconcile the original Candidate Review operation")
        operation_id = delivery.operation_marker(command, scope=scope, run_id=run_id(project), **key)
        previous = self._load_operation(operation_id)
        require(previous is None or previous["status"] == "REJECTED", "STATE_CONFLICT",
                "Candidate Review operation already has a committed disposition")
        operation = {"operation_id": operation_id, "scope": scope, "command": command, "intent": intent,
                     "repository_id": project["repository_id"], "authority_epoch": project["epoch"]}
        self.store.db.execute(
            "INSERT INTO outbox VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,data=excluded.data",
            (operation_id, scope, kind, "PREPARED", canonical(operation)),
        )
        return {**operation, "status": "PREPARED"}, False

    def _candidate_review_refs(self, intent):
        role, base, head = (intent[key] for key in ("role", "base_sha", "head_sha"))
        require(self.adapter._repo_id(role) == intent["repository_id"]
                and self.adapter.branch_sha(role, intent["base_ref"]) == base
                and self.adapter.branch_sha(role, intent["head_ref"]) == head
                and self.adapter.is_ancestor(role, base, head),
                "CANDIDATE_SOURCE_STALE", "Require the current main and phase commits with main included in phase")
        protection = {branch: self.adapter.candidate_review_protection(branch)
                      for branch in (intent["base_ref"], intent["head_ref"])}
        require(all(facts == {"enforce_admins": True, "allow_deletions": False, "allow_force_pushes": False}
                    for facts in protection.values()), "CANDIDATE_REVIEW_PROTECTION_UNVERIFIED",
                "Candidate Review requires protection against ref deletion and force pushes")
        return protection

    def _candidate_review_comparison(self, intent):
        protection = self._candidate_review_refs(intent)
        role, number = intent["role"], intent["number"]
        remote = self.adapter.candidate_review_pull(role, number, intent)
        events = self.adapter.pull_timeline(role, number)
        require(not _COMPARISON_EVENTS.intersection(events), "CANDIDATE_REVIEW_COMPARISON_CHANGED",
                "The dedicated pull request comparison changed in GitHub history")
        require(self.adapter.candidate_review_pull(role, number, intent) == remote,
                "CANDIDATE_REVIEW_COMPARISON_CHANGED", "Pull request changed during timeline observation")
        return {**remote, "protection": protection, "comparison_events": []}

    def _candidate_integration_binding(self, project, *, base, source, branch):
        policy = self._policy(project)
        return checkout_binding(policy.get("integration_checkout"), repository_id=int(project["repository_id"]),
                                head_sha=source, base_sha=base, tested_sha=source, workflow_commits=[base, source],
                                phase_ref=branch)

    def _candidate_integration_ci(self, project, *, base, source, branch, selection, role):
        policy = self._policy(project)
        binding = self._candidate_integration_binding(project, base=base, source=source, branch=branch)
        proof = self.adapter.checkout_evidence(role, binding, selection)
        runs = self.adapter.check_runs(role, source)
        return evaluate_checkout(policy.get("integration_checks"), runs, proof, binding), runs

    def require_candidate_integration_evidence(self, scope, project, identity, reference):
        """Read the original CI evidence and compare its immutable binding to this candidate."""
        code = "CANDIDATE_REVIEW_UNCONFIRMED"
        message = "Require recorded integration CI for the exact main to candidate comparison"
        require(_sha(reference) and len(reference) == 64, code, message)
        try:
            proof = json.loads(self.store.object_get(scope, reference))
        except (ValueError, OSError) as error:
            raise _error(code, message) from error
        source = identity["head_sha"]
        binding = self._candidate_integration_binding(project, base=identity["base_sha"], source=source,
                                                      branch=identity["head_ref"])
        require(isinstance(proof, dict) and proof.get("status") == "PASS"
                and proof.get("target_sha") == proof.get("tested_sha") == proof.get("reported_sha") == source,
                code, message)
        checkout, observed = proof.get("checkout_evidence"), proof.get("checks")
        required = self._policy(project).get("integration_checks")
        require(isinstance(checkout, dict) and checkout.get("binding") == binding
                and checkout.get("reported_sha") == source and isinstance(checkout.get("checks"), dict)
                and all(_positive(checkout.get(key)) for key in ("workflow_run_id", "run_attempt", "artifact_id"))
                and isinstance(observed, list) and required and len(observed) == len(required), code, message)
        for setting, check in zip(required, observed):
            name, app = (setting, None) if isinstance(setting, str) else (setting["name"], setting.get("app_id"))
            job = checkout["checks"].get(str(check.get("id"))) if isinstance(check, dict) else None
            require(isinstance(job, dict) and _positive(check.get("id")) and check.get("name") == job.get("name") == name
                    and (app is None or check.get("app_id") == app) and job.get("checked_out_sha") == source,
                    code, message)

    def _deliver_write(self, scope, command, payload, caller, request_id, fingerprint, operation, reconcile_only):
        intent = operation["intent"]
        operation_id = operation["operation_id"]
        try:
            if operation["status"] == "CONFIRMED":
                remote = operation["remote"]
            elif command in CANDIDATE_REVIEW_WRITES:
                remote = (self._observe_candidate_review_write(operation) if reconcile_only
                          else self._send_candidate_review(scope, caller, payload, operation))
            elif command == "pr.open":
                if not reconcile_only:
                    head = self._check_open_diff(intent)
                    binding = {"head_sha": head, "repository_id": int(operation["repository_id"]),
                               "actor": self.adapter.pull_request_actor(intent["role"])}
                    with _write_transaction(self.store):
                        saved = self._load_operation(operation_id)
                        require(saved["status"] == "PREPARED" and "dispatch_binding" not in saved,
                                "OPERATION_UNKNOWN", "Pull request dispatch already has a pinned input")
                        self._update_operation(scope, saved, "PREPARED", dispatch_binding=binding)
                else:
                    binding = operation.get("dispatch_binding")
                    require(binding is not None, "OPERATION_UNKNOWN", "The original pull request head was not recorded")
                remote = self._send_or_read_pr(intent, binding, reconcile_only=reconcile_only)
            elif command == pr_sync.READY:
                remote = self.adapter.mark_pull_request_ready(intent, operation_id, reconcile_only=reconcile_only)
            else:
                checkout = {"checkout_proof": intent["checkout_proof"]} if intent.get("checkout_proof") else {}
                trigger = intent.get("review_trigger")
                if trigger is not None:
                    post = None
                    if not reconcile_only:
                        require(self.review_trigger is not None, "GITHUB_REVIEW_TRIGGER_UNAVAILABLE",
                                "The approved Review trigger configuration is unavailable")
                        post = self.review_trigger.authenticate(trigger)
                        with _write_transaction(self.store):
                            saved = self._load_operation(operation_id)
                            require(saved["status"] == "PREPARED", "OPERATION_UNKNOWN", "Review trigger dispatch is unsettled")
                            self._update_operation(scope, saved, "DISPATCHED", trigger_actor=trigger["actor"])
                    checkout.update(trigger=trigger, user_post=post)
                remote = self.adapter.ensure_review_request(
                    intent["role"], intent["number"], head_sha=intent["head_sha"],
                    policy_revision=intent["review_policy_revision"], attempt=intent["attempt"],
                    required_checks=intent["checks"], tested_sha=intent["tested_sha"],
                    reconcile_only=reconcile_only, **checkout,
                )
        except (DeliveryError, delivery.DeliveryError, OSError) as exc:
            error = (_gate_error(exc) if isinstance(exc, delivery.DeliveryError) else exc if isinstance(exc, DeliveryError)
                     else _error("OPERATION_UNKNOWN", "Remote outcome could not be determined"))
            if command in CANDIDATE_REVIEW_WRITES:
                dispatched = self._load_operation(operation_id).get("dispatch_binding")
                known = not reconcile_only and (not dispatched or error.code in {
                    "CI_CHECKS_NOT_PASSED", "CI_CHECKOUT_UNVERIFIED", "GITHUB_PR_HEAD_CHANGED",
                    "GITHUB_OPERATION_CONFLICT",
                } or error.code == "GITHUB_HTTP_ERROR" and error.details.get("status") in {401, 403, 404, 410, 422})
            else:
                known = not reconcile_only and (error.code in _DEFINITE_NO_WRITE
                                                or command == "review.request" and "review_prompt_sha256" in intent
                                                and error.code == "GITHUB_OPERATION_CONFLICT")
            if not reconcile_only:
                self._write_outcome(scope, operation_id, caller, request_id, fingerprint, error, rejected=known)
            if known:
                if command in {"review.request", pr_sync.READY} | CANDIDATE_REVIEW_WRITES:
                    raise _error(error.code, str(error), **error.details, operation_status="REJECTED") from None
                raise error from None
            raise _error("OPERATION_UNKNOWN", "GitHub operation requires read-only reconciliation",
                         operation_id=operation_id, cause=error.code) from None
        if remote is None:
            error = _error("OPERATION_UNKNOWN", "Remote operation has not been located", operation_id=operation_id)
            if not reconcile_only:
                self._write_outcome(scope, operation_id, caller, request_id, fingerprint, error)
            raise error
        with _write_transaction(self.store):
            previous = self._command(caller, request_id, fingerprint)
            if previous and previous.get("accepted") is True:
                return previous
            current = self._context(scope, caller, command, payload)
            require(current["epoch"] == operation["authority_epoch"]
                    and current["repository_id"] == operation["repository_id"], "AUTHORITY_LOST",
                    "Authority changed while the GitHub operation was in flight")
            persisted = self._load_operation(operation_id)
            if persisted["status"] == "CONFIRMED":
                result = persisted["result"]
            else:
                result = (self._adopt_candidate_review(scope, current, persisted, remote)
                          if command in CANDIDATE_REVIEW_WRITES
                          else self._adopt_write(scope, command, current, operation_id, intent, remote))
                self._update_operation(scope, persisted, "CONFIRMED", remote=remote, result=result)
            response = self._accepted(scope, command, result)
            self._save_response(caller, request_id, fingerprint, response, already_saved=True)
            return response

    def _send_candidate_review(self, scope, caller, payload, operation):
        intent, command = operation["intent"], operation["command"]
        role, marker = intent["role"], operation["operation_id"]
        if command == CANDIDATE_REVIEW_OPEN:
            protection = self._candidate_review_refs(intent)
            require(intent["base_sha"] != intent["head_sha"]
                    and self.adapter.commit_tree(role, intent["base_sha"]) != self.adapter.commit_tree(role, intent["head_sha"]),
                    "CANDIDATE_REVIEW_NOT_REQUIRED", "The candidate introduces no tree changes")
            binding = {"protection": protection, "actor": self.adapter.pull_request_actor(role)}
        else:
            project = self._context(scope, caller, command, payload)
            checked_policy = self._policy(project)
            comparison = self._candidate_review_comparison(intent)
            integration, _ = self._candidate_integration_ci(
                project, base=intent["base_sha"], source=intent["head_sha"], branch=intent["head_ref"],
                selection=intent["checkout_selection"], role=role,
            )
            post = self.review_trigger.authenticate(intent["review_trigger"])
            binding = {"comparison": comparison,
                       "integration_ref": self.store.object_put(scope, canonical(integration))}
        with _write_transaction(self.store):
            project = self._context(scope, caller, command, payload)
            saved = self._load_operation(marker)
            require(saved["status"] == "PREPARED" and not saved.get("dispatch_binding")
                    and self._candidate_review_current(scope, project, operation)
                    and (project["revision"] == payload["expected_revision"] if command == CANDIDATE_REVIEW_OPEN
                         else all(checked_policy.get(key) == self._policy(project).get(key)
                                  for key in ("integration_checks", "integration_checkout"))),
                    "EVIDENCE_STALE", "Candidate Review input changed before dispatch")
            self._update_operation(scope, saved, "DISPATCHED", dispatch_binding=binding)
        if command == CANDIDATE_REVIEW_OPEN:
            return self.adapter.open_candidate_review_pull(role, {**intent, "actor": binding["actor"]}, marker,
                                                           reconcile_only=False)
        return self.adapter.ensure_review_request(
            role, intent["number"], head_sha=intent["head_sha"], policy_revision=intent["review_policy_revision"],
            attempt=intent["attempt"], required_checks=checked_policy["integration_checks"],
            checkout_proof=integration["checkout_evidence"], trigger=intent["review_trigger"], user_post=post,
        )

    def _candidate_review_current(self, scope, project, operation):
        intent = operation["intent"]
        ident = intent["candidate_id"]
        identity = self._candidate_review_identity(project, ident, intent["base_sha"], intent["head_sha"])
        record = self._find_record(scope, "candidate_review", ident)
        return (all(intent[key] == value for key, value in identity.items())
                and self._find_record(scope, "candidate", ident) is None
                and (record is None if operation["command"] == CANDIDATE_REVIEW_OPEN
                     else record is not None and record["revision"] == intent["revision"]))

    def _observe_candidate_review_write(self, operation):
        intent, marker = operation["intent"], operation["operation_id"]
        binding = operation.get("dispatch_binding")
        require(binding is not None, "OPERATION_UNKNOWN", "The original Candidate Review dispatch is unconfirmed")
        role = intent["role"]
        if operation["command"] == CANDIDATE_REVIEW_OPEN:
            remote = self.adapter.open_candidate_review_pull(role, {**intent, "actor": binding["actor"]}, marker,
                                                             reconcile_only=True)
            if remote:
                try:
                    self._candidate_review_comparison({**intent, "actor": binding["actor"], "open_marker": marker,
                                                       "remote_id": remote["remote_id"], "number": remote["number"]})
                except (DeliveryError, delivery.DeliveryError) as error:
                    if error.code not in {"CANDIDATE_SOURCE_STALE", "CANDIDATE_REVIEW_COMPARISON_CHANGED",
                                          "CANDIDATE_REVIEW_PROTECTION_UNVERIFIED"}:
                        raise
                    remote = {**remote, "comparison_stale": error.code}
        else:
            trigger = intent["review_trigger"]
            require(self.adapter._repo_id(role) == intent["repository_id"], "PR_SCOPE_MISMATCH",
                    "Original Review trigger belongs to another repository")
            remote = self.adapter.reconcile_review_request(role, intent["number"], trigger["marker"], trigger=trigger)
        require(remote is not None, "OPERATION_UNKNOWN", "The original Candidate Review write has not been verified")
        return remote

    def _adopt_candidate_review(self, scope, project, operation, remote):
        intent, marker, binding = (operation[key] for key in ("intent", "operation_id", "dispatch_binding"))
        ident = intent["candidate_id"]
        current = self._candidate_review_current(scope, project, operation)
        require(_positive(remote.get("remote_id")) and _nonempty(remote.get("operation_marker")),
                "OPERATION_UNKNOWN", "Candidate Review remote write identity is unconfirmed")
        if operation["command"] == CANDIDATE_REVIEW_OPEN:
            require(_positive(remote.get("number")) and remote["operation_marker"] == marker,
                    "OPERATION_UNKNOWN", "Candidate Review pull request is unconfirmed")
            record = {**intent, "number": remote["number"], "remote_id": remote["remote_id"], "url": remote.get("url"),
                      "open_marker": marker, "operation_id": marker, "actor": binding["actor"],
                      "opening_protection": binding["protection"], "review_requests": []}
            return (self.store.put(scope, "candidate_review", ident, record, None)
                    if current and "comparison_stale" not in remote
                    else {**record, "current_candidate_updated": False,
                          **({"comparison_stale": remote["comparison_stale"]} if "comparison_stale" in remote else {})})
        request = {**self._review_request_receipt(marker, intent, remote), "integration_ref": binding["integration_ref"],
                   "comparison": binding["comparison"]}
        if current:
            record = self.store.get(scope, "candidate_review", ident)
            saved = self.store.put(scope, "candidate_review", ident,
                                   {**record, "review_requests": [*record["review_requests"], request]}, record["revision"])
            return {**request, "candidate_id": ident, "revision": saved["revision"]}
        return {**request, "candidate_id": ident, "current_candidate_updated": False}

    def _send_or_read_pr(self, intent, binding, *, reconcile_only):
        return self.adapter.create_pull_request(
            intent["role"], task_id=intent["task_id"], agent_instance_id=intent["agent_instance_id"],
            attempt=intent["attempt_id"], head=intent["head_ref"], base=intent["base_ref"],
            title=intent["title"], body=intent["body"], draft=intent["draft"],
            reconcile_only=reconcile_only, binding=binding,
        )

    def _check_open_diff(self, intent):
        role = intent["role"]
        base = self.adapter.branch_sha(role, intent["base_ref"])
        head = self.adapter.branch_sha(role, intent["head_ref"])
        diff = self.adapter.compare_diff(role, base, head)
        if not diff["complete"]:
            raise delivery.DeliveryError("PR_DIFF_INCOMPLETE", "Cannot verify the complete branch diff")
        violation = self._scope_paths(
            intent, diff["files"], {**diff, "changed_files": len(diff["files"])},
        )
        if violation:
            raise delivery.DeliveryError(violation, "Task branch contains unsupported or unowned path changes")
        if (self.adapter.branch_sha(role, intent["head_ref"]) != head
                or self.adapter.branch_sha(role, intent["base_ref"]) != base):
            raise delivery.DeliveryError("GITHUB_PR_HEAD_CHANGED", "A branch moved during the PR scope check")
        require(_sha(head), "GITHUB_PR_HEAD_CHANGED", "The task branch head is not a full Git commit")
        return head

    def _update_operation(self, scope, operation, state, **fields):
        data = {key: val for key, val in operation.items() if key != "status"}
        self.store.db.execute("UPDATE outbox SET status=?,data=? WHERE id=? AND scope=?",
                              (state, canonical({**data, **fields}), operation["operation_id"], scope))

    def _write_outcome(self, scope, operation_id, caller, request_id, fingerprint, error, *, rejected=False):
        with _write_transaction(self.store):
            current = self._load_operation(operation_id)
            if current["status"] == "CONFIRMED":
                return
            self._update_operation(scope, current, "REJECTED" if rejected else "UNKNOWN", error=error.as_dict())
            if rejected:
                self._save_response(caller, request_id, fingerprint, {"flow_rejected": error.as_dict()},
                                    already_saved=True)

    def _adopt_write(self, scope, command, project, operation_id, intent, remote):
        task_id = intent["task_id"]
        task = self.store.get(scope, "task", task_id)
        require(task["task_revision"] == intent["task_revision"] and task["brief_digest"] == intent["task_brief_digest"]
                and task["current_attempt_id"] == intent["attempt_id"],
                "EVIDENCE_STALE", "GitHub operation belongs to an earlier task version or attempt")
        require(_positive(remote.get("remote_id")) and _nonempty(remote.get("operation_marker")),
                "OPERATION_UNKNOWN", "GitHub operation is missing its remote ID or marker")
        if command == "pr.open":
            require(_positive(remote.get("number")) and _branch(project["target_branch"]) == intent["base_ref"],
                    "PR_SCOPE_MISMATCH", "Created PR does not match the project's current target")
            require(not any(pr["number"] == remote["number"] for pr in self.store.find(scope, "github_pr")),
                    "PR_INDEPENDENCE_REQUIRED", "The same PR cannot complete multiple independent tasks")
            record = {**self._pr_open_receipt(operation_id, intent, remote), "review_requests": []}
            saved = self.store.put(scope, "github_pr", task_id, record, None)
            self.store.put(scope, "task", task_id, {**task, "github_pr_number": remote["number"]}, task["revision"])
            return saved
        _, pr = self._task_pr(scope, task_id)
        if command == pr_sync.READY:
            return {**remote, "task_id": task_id, "operation_id": operation_id}
        request = self._review_request_receipt(operation_id, intent, remote)
        saved = {**pr, "review_requests": [*pr["review_requests"], request]}
        self.store.put(scope, "github_pr", task_id, saved, pr["revision"])
        return {**request, "task_id": task_id, "pr_revision": pr["revision"] + 1}

    @staticmethod
    def _pr_open_receipt(operation_id, intent, remote):
        return {key: intent[key] for key in (
            "role", "task_id", "task_revision", "task_brief_digest", "attempt_id", "head_ref", "base_ref", "expected_failure",
        )} | {
            "number": remote["number"], "remote_id": remote["remote_id"], "url": remote.get("url"),
            "operation_id": operation_id, "operation_marker": remote["operation_marker"],
        }

    @staticmethod
    def _review_request_receipt(operation_id, intent, remote):
        request = {
            "head_sha": intent["head_sha"], "policy_revision": intent["review_policy_revision"],
            "remote_id": remote["remote_id"], "operation_marker": remote["operation_marker"],
            "operation_id": operation_id,
        }
        if trigger := intent.get("review_trigger"):
            require(remote.get("trigger_actor") == trigger["actor"] and remote["operation_marker"] == trigger["marker"],
                    "OPERATION_UNKNOWN", "Review trigger actor and marker are unconfirmed")
            request.update(trigger_actor=remote["trigger_actor"], review_attempt=intent["attempt"])
            if snapshot := trigger.get("comment"):
                hashes = {key: snapshot[key] for key in ("body_sha256", "prompt_sha256", "schema_sha256")}
                require(all(remote.get(key) == value for key, value in hashes.items()),
                        "OPERATION_UNKNOWN", "The original fixed Review comment is unconfirmed")
                request.update(hashes)
        return request

    def _reconcile_write(self, scope, command, payload, caller):
        original_command = GITHUB_RECONCILIATIONS[command]
        candidate = original_command in CANDIDATE_REVIEW_WRITES
        target_field = "candidate_id" if candidate else "task_id"
        target = _required_text(payload, target_field)
        request = _required_text(payload, "request_id")
        original = _required_text(payload, "original_request_id")
        fingerprint = digest({"command": command, "payload": payload})
        inner = "github-flow:" + original
        prior = self._command(caller, request, fingerprint)
        if prior is not None:
            return prior
        row = self.store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                                    (caller.identity, inner)).fetchone()
        origin = {"original_request_id": original, "original_caller_identity": caller.identity}
        require(row is not None, "OPERATION_UNKNOWN", "No confirmed original dispatch intent")
        saved = json.loads(row["response"])
        if rejected := saved.get("flow_rejected"):
            raise _error(rejected["code"], rejected["message"], **rejected["details"], **origin,
                         operation_status="REJECTED")
        operation_id = saved.get("flow_pending") or saved.get("result", {}).get("operation_id")
        operation = self._load_operation(operation_id)
        require(operation and operation["scope"] == scope and operation["command"] == original_command
                and operation["intent"][target_field] == target, "OPERATION_UNKNOWN", "No matching original dispatch intent")
        intent = operation["intent"]
        remote = operation["remote"] if operation["status"] == "CONFIRMED" else self._observe_original_write(operation)
        with _write_transaction(self.store):
            prior = self._command(caller, request, fingerprint)
            if prior is not None:
                return prior
            project = self._context(scope, caller, command, payload)
            require(project["epoch"] == operation["authority_epoch"] and project["repository_id"] == operation["repository_id"],
                    "AUTHORITY_LOST", "The original operation belongs to another authority")
            if candidate:
                require(intent["run_id"] == run_id(project), "EVIDENCE_STALE",
                        "The original Candidate Review belongs to another run")
            persisted = self._load_operation(operation_id)
            require(persisted is not None and persisted["intent"] == intent
                    and persisted.get("dispatch_binding") == operation.get("dispatch_binding"),
                    "OPERATION_UNKNOWN", "The original dispatch input changed during reconciliation")
            current = self._command(caller, inner, row["digest"])
            require(current and (current.get("flow_pending") or current.get("result", {}).get("operation_id")) == operation_id,
                    "OPERATION_UNKNOWN", "The original write changed during reconciliation")
            if persisted["status"] == "CONFIRMED":
                result = persisted["result"]
            elif candidate:
                result = self._adopt_candidate_review(scope, project, persisted, remote)
                self._update_operation(scope, persisted, "CONFIRMED", remote=remote, result=result)
            else:
                task_id = target
                task = self._find_record(scope, "task", task_id)
                pr = self._find_record(scope, "github_pr", task_id)
                current_task = (task and not task.get("policy_revalidation") and task["task_revision"] == intent["task_revision"]
                                and task["brief_digest"] == intent["task_brief_digest"]
                                and task.get("current_attempt_id") == intent["attempt_id"])
                if original_command == "pr.open":
                    if current_task and pr is None and _branch(project["target_branch"]) == intent["base_ref"]:
                        result = self._adopt_write(scope, original_command, project, operation_id, intent, remote)
                    else:
                        result = self._pr_open_receipt(operation_id, intent, remote)
                elif original_command == pr_sync.READY:
                    result = {**remote, "task_id": task_id, "operation_id": operation_id}
                elif current_task and pr and pr["number"] == intent["number"] and pr["attempt_id"] == intent["attempt_id"]:
                    result = self._adopt_write(scope, original_command, project, operation_id, intent, remote)
                else:
                    result = {**self._review_request_receipt(operation_id, intent, remote), "task_id": task_id}
                self._update_operation(scope, persisted, "CONFIRMED", remote=remote, result=result)
            if current.get("accepted") is not True:
                self._save_response(caller, inner, row["digest"], self._accepted(scope, original_command, result),
                                    already_saved=True)
            response = self._accepted(scope, command, {**result, **origin})
            self._save_response(caller, request, fingerprint, response)
            return response

    def _observe_original_write(self, operation):
        intent = operation["intent"]
        role = intent["role"]
        repo = int(operation["repository_id"])
        try:
            require(self.adapter._repo_id(role) == repo, "OPERATION_UNKNOWN",
                    "Repository identity differs from the original operation")
            if operation["command"] in CANDIDATE_REVIEW_WRITES:
                remote = self._observe_candidate_review_write(operation)
            elif operation["command"] == "pr.open":
                binding = operation.get("dispatch_binding")
                require(binding is not None, "OPERATION_UNKNOWN", "The original pull request head was not recorded")
                remote = self._send_or_read_pr(intent, binding, reconcile_only=True)
            elif operation["command"] == pr_sync.READY:
                remote = self.adapter.mark_pull_request_ready(intent, operation["operation_id"], reconcile_only=True)
            else:
                trigger = intent.get("review_trigger")
                number = intent["number"]
                marker = (trigger["marker"] if trigger else delivery.operation_marker(
                    "review", repository_id=repo, pr_number=number, head_sha=intent["head_sha"],
                    policy_revision=intent["review_policy_revision"], attempt=intent["attempt"]))
                extra = {"trigger": trigger} if trigger else {}
                remote = self.adapter.reconcile_review_request(role, number, marker, **extra)
        except (DeliveryError, delivery.DeliveryError, OSError) as error:
            raise _error("OPERATION_UNKNOWN", "The original GitHub operation requires reconciliation",
                         cause=getattr(error, "code", "GITHUB_READ_UNAVAILABLE"),
                         operation_id=operation["operation_id"]) from None
        require(remote is not None, "OPERATION_UNKNOWN", "The original GitHub operation has not been verified")
        return remote

    def _prepare_read(self, scope, command, payload, project, expected):
        if command == pr_sync.SYNC:
            return pr_sync.prepare(self, scope, project, payload, expected)
        if command in {"pr.refresh", "pr.complete_ready"}:
            task, pr = self._task_pr(scope, _required_text(payload, "task_id"))
            if command == "pr.complete_ready":
                if "run_id" in payload:
                    require_current_run(project, payload["run_id"])
                policy = project.get("policy", {}).get("github", {})
                require(task.get("deliver_to", "pr") == "pr" and policy.get("delivery_tier") == "tier2_standard_pr"
                        and policy.get("merge_policy") == "L2_ready_pr", "MERGE_POLICY_MISMATCH",
                        "Ready PR completion requires Tier 2 L2_ready_pr policy and PR delivery")
                require(task["state"] in {"OUTPUT_READY", "VERIFYING"} and task.get("output_manifest_ref"),
                        "INTEGRATION_PR_GATE_BLOCKED", "The task needs output ready for PR completion")
            require(pr["revision"] == expected, "STATE_CONFLICT", "PR revision changed")
            selection = None
            if "checkout_evidence" in payload:
                try:
                    selection = checkout_selection(payload["checkout_evidence"])
                except delivery.DeliveryError as error:
                    raise _gate_error(error) from None
            return self._pr_observation_inputs(scope, task, pr, selection)
        require(project["revision"] == expected, "STATE_CONFLICT", "Project revision changed")
        if command == "artifacts.fetch":
            identity = {key: payload.get(key) for key in ("artifact_id", "workflow_run_id", "run_attempt")}
            require(all(map(_positive, identity.values())) and _sha(payload.get("source_commit")),
                    "INPUT_INVALID", "Artifact provenance requires numeric IDs, attempt, and a full source SHA")
            return {**identity, "source_commit": payload["source_commit"]}
        if command == "candidate.freeze":
            report_id = _required_text(payload, "report_id")
            report = self.store.get(scope, "report", report_id)
            body = self._bound_report_body(scope, project, report)
            binding = self._report_binding(scope, project, body)
            require(binding == report["binding"], "EVIDENCE_STALE", "Candidate report no longer matches its inputs")
            tasks = [task for task in self.store.find(scope, "task")
                     if task["kind"] != "release-operation" and task["state"] != "SUPERSEDED"]
            require(bool(tasks), "CANDIDATE_PHASE_INCOMPLETE", "The phase has no committed tasks")
            prs = [self.store.get(scope, "github_pr", task["task_id"]) for task in tasks if _requires_pr(task)]
            require(all(self._task_current(scope, task) for task in tasks), "CANDIDATE_PHASE_INCOMPLETE",
                    "Required tasks or their completion evidence are missing")
            require("checkout_evidence" in payload, "CI_CHECKOUT_UNVERIFIED", "Collect checkout evidence on the final phase commit")
            try:
                selection = checkout_selection(payload["checkout_evidence"])
            except delivery.DeliveryError as error:
                raise _gate_error(error) from None
            return {"report": report, "body": body, "binding": binding, "tasks": tasks, "prs": prs,
                    "candidate_review": self._find_record(scope, "candidate_review", body["candidate_id"]),
                    "checkout_selection": selection}
        return {}

    def _pr_observation_inputs(self, scope, task, pr, selection=None):
        expected_failure = pr.get("expected_failure")
        waiting = (self.store.get(scope, "task", expected_failure["waiting_on_task_id"]) if expected_failure else None)
        attempt = self.store.get(scope, "attempt", pr["attempt_id"])
        return {"task": task, "pr": pr, "waiting": waiting, "attempt": attempt, "checkout_selection": selection}

    def _task_current(self, scope, task):
        if task.get("completion_tier") in {"local", "pr_ready"}:
            return False
        if task["state"] != "DONE" or not _sha(task.get("completion_review_ref")) or not _sha(task.get("verified_output_ref")):
            return False
        self.store.object_get(scope, task["completion_review_ref"])
        output = json.loads(self.store.object_get(scope, task["verified_output_ref"]))
        if not isinstance(output, dict) or not isinstance(output.get("outputs"), list) or not output["outputs"]:
            return False
        for item in output["outputs"]:
            if not isinstance(item, dict) or item.get("kind") != "object" or not _sha(item.get("ref")):
                return False
            self.store.object_get(scope, item["ref"])
        return True

    def _observe(self, scope, command, payload, project, lookup):
        if command == pr_sync.SYNC:
            return pr_sync.observe(self, scope, project, lookup)
        if command in {"pr.refresh", "pr.complete_ready"}:
            return self._observe_pr(project, lookup)
        if command == "artifacts.fetch":
            return self._fetch_artifact(scope, project, lookup)
        return self._freeze_candidate(scope, project, lookup)

    def _matches_pr(self, project, pr, remote):
        return (
            remote["number"] == pr["number"] and remote["head_ref"] == pr["head_ref"]
            and remote["base_ref"] == pr["base_ref"] == _branch(project["target_branch"])
            and remote["head_repository_id"] == remote["repository_id"]
            and _repo_matches(project["repository_id"], remote["repository_id"], remote.get("repository_full_name"))
        )

    def _scope_paths(self, task, files, remote):
        try:
            old_paths, new_paths = changed_paths(task["owned_paths"], files, remote["changed_files"])
        except DeliveryError as error:
            return error.code
        try:
            for sha, names in ((remote["base_sha"], old_paths), (remote["head_sha"], new_paths)):
                if names:
                    modes = self.adapter.file_modes(task["role"], sha, names)
                    if modes.keys() != names or any(mode not in {"100644", "100755"} for mode in modes.values()):
                        return "PR_TREE_MODE_UNSUPPORTED"
        except delivery.DeliveryError as error:
            if error.code != "GITHUB_TREE_INCOMPLETE":
                raise
            return error.code
        return None

    def _ci_facts(self, task, pr, remote, checks, policy, waiting, selection):
        head = remote["head_sha"]
        role = task["role"]
        proof = pr.get("ci", {}).get("checkout_evidence")
        runs = []
        binding = None
        try:
            if not proof and not selection:
                raise delivery.DeliveryError("CI_CHECKOUT_UNVERIFIED", "Collect checkout evidence for the current PR version")
            if remote["merged"] and proof and not selection:
                previous = proof["binding"]
                base = previous["base_sha"]
                prospective = previous["workflow_commits"][-1]
            else:
                base = remote["base_sha"]
                prospective = remote.get("merge_commit_sha")
                if (remote["merged"] or not _sha(prospective)
                        or self.adapter.commit_parents(role, prospective) != [base, head]):
                    raise delivery.DeliveryError("CI_SHA_RELATIONSHIP_UNVERIFIED",
                                                 "GitHub has not verified the current PR test-merge composition")
            tested = prospective if policy.get("pre_review_context") == "test_merge" else head
            binding = checkout_binding((policy.get("pre_review_checkout") or {}).get(role),
                repository_id=remote["repository_id"], head_sha=head, base_sha=base, tested_sha=tested,
                workflow_commits=[base, head, prospective], pr_number=remote["number"])
            if selection:
                proof = self.adapter.checkout_evidence(role, binding, selection)
            if not proof or proof.get("binding") != binding:
                raise delivery.DeliveryError("CI_CHECKOUT_UNVERIFIED", "Collect checkout evidence for the current PR version")
            runs = self.adapter.check_runs(role, proof["reported_sha"])
            result = evaluate_checkout(checks, runs, proof, binding)
        except delivery.DeliveryError as error:
            failed = error.details.get("blocked", [])
            verdict = "FAIL" if any(item.get("conclusion") == "failure" for item in failed) else "BLOCKED"
            result = {"status": verdict, "target_sha": head, "code": error.code, "details": error.details}
            if proof and binding and proof.get("binding") == binding:
                result.update(checkout_evidence=proof, reported_sha=proof["reported_sha"])
                if verdict == "FAIL":
                    result["tested_sha"] = binding["tested_sha"]
            declaration = pr.get("expected_failure")
            if (verdict == "FAIL" and declaration and waiting["state"] != "DONE" and not error.details.get("missing")
                    and {item["name"] for item in failed} <= set(declaration["check_names"])
                    and all(item.get("conclusion") == "failure" for item in failed)):
                result.update({
                    "expectation": "EXPECTED_PENDING_IMPLEMENTATION", "declaration": declaration,
                    "expectation_source": "task_declared",
                })
        return {**result, "checks_policy_digest": digest(checks)}, runs

    def _review_facts(self, task, pr, remote, policy, policy_revision, ci, raw, comparison):
        head = remote["head_sha"]
        actor, trust = policy.get("review_actor"), policy.get("review_evidence")
        request = next((item for item in reversed(pr["review_requests"])
                        if item["head_sha"] == head and item["policy_revision"] == policy_revision
                        and _positive(item.get("remote_id"))), None)
        verifier = getattr(self.adapter, "review_evidence", None)
        current_ci = ci["status"] == "PASS" and ci["target_sha"] == head
        provider = None
        try:
            if trust is not None and (raw.get("repository_id") != remote["repository_id"]
                                      or raw.get("pr_number") != remote["number"]):
                raise delivery.DeliveryError("REVIEW_UNCONFIRMED", "Review evidence scope differs from the PR",
                                             reason="review_scope_mismatch")
            if "review_prompt_sha256" in policy:
                raise delivery.DeliveryError("REVIEW_UNCONFIRMED", "Structured Review provenance is still unconfirmed",
                                             reason="structured_review_provenance_unconfirmed")
            evidence = (verifier(task["role"], pr["number"], request=request, raw_facts=raw, actor=actor, trust=trust)
                        if verifier and (trust is not None or request and current_ci) else None)
            provider = evidence.get("provider_evidence") if evidence else None
            if not request:
                raise delivery.DeliveryError("REVIEW_UNCONFIRMED", "The current Review request has not been confirmed",
                                             reason="review_request_unconfirmed")
            if not current_ci:
                raise delivery.DeliveryError("REVIEW_UNCONFIRMED", "Current required CI has not passed",
                                             reason="review_ci_unconfirmed")
            if provider:
                observed = comparison.get("observations", {}).get(_review_fact_key(provider))
                if observed and observed["policy_revision"] != policy_revision:
                    raise delivery.DeliveryError("REVIEW_UNCONFIRMED", "The existing Review result does not establish the changed rules",
                                                 reason="review_policy_changed")
                base = ci["checkout_evidence"]["binding"]["base_sha"]
                previous_base = comparison["base_sha"]
                if base != previous_base:
                    previous = self.adapter.compare_diff(task["role"], previous_base, head)["base_sha"]
                    current = self.adapter.compare_diff(task["role"], base, head)["base_sha"]
                    if not _sha(previous) or previous != current:
                        raise delivery.DeliveryError("REVIEW_UNCONFIRMED", "The observed PR comparison changed",
                                                     reason="review_comparison_changed")
                evidence = {**evidence, "request_id": request["remote_id"], "policy_revision": policy_revision}
            elif evidence and evidence.get("request_id") != request["remote_id"]:
                evidence = None
            result = delivery.check_review(
                head, evidence, actor=actor, policy_revision=policy_revision,
            )
        except delivery.DeliveryError as error:
            result = {"status": "BLOCKED", "code": error.code, "details": error.details}
        if provider:
            result.update(provider_evidence=provider, scope="provider_pr_diff", policy_revision=policy_revision,
                          observed_base_sha=remote["base_sha"], observed_at=datetime.now(timezone.utc).isoformat())
            if request:
                result["request_binding"] = "independent"
        return result

    def _observe_pr(self, project, lookup):
        task, pr = lookup["task"], lookup["pr"]
        policy = self._policy(project)
        checks, policy_revision = self._check_policy(project, task["role"])
        remote = self.adapter.pull_request(task["role"], pr["number"])
        require(self._matches_pr(project, pr, remote), "PR_SCOPE_MISMATCH",
                "Remote pull request does not match the repository and task refs")
        files = self.adapter.pull_files(task["role"], pr["number"])
        ci, runs = self._ci_facts(task, pr, remote, checks, policy, lookup["waiting"], lookup.get("checkout_selection"))
        raw_review = self.adapter.review_facts(task["role"], pr["number"])
        require(raw_review["head_sha"] == remote["head_sha"] and raw_review["base_sha"] == remote["base_sha"],
                "EVIDENCE_STALE", "PR refs changed while reading review facts")
        comparison = pr.get("review_history", {}).get(remote["head_sha"], {})
        if policy.get("review_evidence") is not None and not comparison:
            proof = (ci.get("checkout_evidence") or {}).get("binding") or {}
            prior_base = pr.get("base_sha") if pr.get("head_sha") == remote["head_sha"] else None
            if remote["merged"] and proof.get("base_sha"):
                prior_base = proof["base_sha"]
            comparison = {"head_sha": remote["head_sha"],
                          "base_sha": prior_base or proof.get("base_sha") or remote["base_sha"]}
        review = self._review_facts(task, pr, remote, policy, policy_revision, ci, raw_review, comparison)
        included = (
            bool(remote["merged"] and remote["merge_commit_sha"])
            and self.adapter.is_ancestor(task["role"], remote["merge_commit_sha"],
                                         self.adapter.branch_sha(task["role"], pr["base_ref"]))
        )
        current = self.adapter.pull_request(task["role"], pr["number"])
        require(current == remote, "EVIDENCE_STALE", "PR changed while facts were being observed")
        mode_refs = remote
        if remote["merged"] and pr.get("head_sha") == remote["head_sha"] and pr.get("base_sha"):
            mode_refs = {**remote, "base_sha": pr["base_sha"]}
        path_violation = self._scope_paths(task, files, mode_refs)
        return {
            "head_sha": remote["head_sha"], "base_sha": remote["base_sha"], "remote_state": remote["state"],
            "actual_merged": remote["merged"], "merge_commit": remote["merge_commit_sha"] if remote["merged"] else None,
            "included_in_phase": included, "paths_valid": path_violation is None, "path_violation": path_violation,
            "ci": ci, "review": review, **({"review_comparison": comparison} if comparison else {}),
            "raw": {"pull_request": remote, "files": files, "ci_runs": runs, "review": raw_review},
        }

    def _fetch_artifact(self, scope, project, identity):
        policy = self._policy(project)
        role = policy.get("read_role", "leader")
        run = self.adapter.workflow_attempt(role, identity["workflow_run_id"], identity["run_attempt"])
        item = self.adapter.artifact_metadata(role, identity["artifact_id"])
        from_run = item.get("workflow_run") or {}
        repository = run.get("repository") or {}
        require(
            run.get("id") == identity["workflow_run_id"] and run.get("run_attempt") == identity["run_attempt"]
            and run.get("head_sha") == identity["source_commit"] and run.get("status") == "completed"
            and run.get("conclusion") == "success" and _positive(policy.get("release_workflow_id"))
            and run.get("workflow_id") == policy["release_workflow_id"] and _nonempty(run.get("path"))
            and _repo_matches(project["repository_id"], repository.get("id"), repository.get("full_name"))
            and item.get("id") == identity["artifact_id"] and item.get("expired") is False
            and from_run.get("id") == identity["workflow_run_id"] and from_run.get("head_sha") == identity["source_commit"]
            and from_run.get("repository_id") == repository.get("id")
            and from_run.get("head_repository_id") == repository.get("id"),
            "GITHUB_ARTIFACT_UNVERIFIED", "Artifact is outside the pinned successful workflow attempt",
        )
        created = _timestamp(item.get("created_at"))
        require(_timestamp(run.get("run_started_at")) <= created <= _timestamp(run.get("updated_at")),
                "GITHUB_ARTIFACT_UNVERIFIED", "Artifact was created outside the selected attempt's execution")
        if identity["run_attempt"] > 1:
            previous = self.adapter.workflow_attempt(role, identity["workflow_run_id"], identity["run_attempt"] - 1)
            require(_timestamp(previous.get("updated_at")) < created, "GITHUB_ARTIFACT_UNVERIFIED",
                    "Artifact could belong to an earlier workflow attempt")
        files = self.adapter.artifact_files(role, identity["artifact_id"], source_commit=identity["source_commit"],
                                            workflow_run_id=identity["workflow_run_id"])
        require(isinstance(files, dict) and bool(files) and all(
            delivery._artifact_name(name) and isinstance(data, bytes) for name, data in files.items()
        ), "GITHUB_ARTIFACT_LAYOUT_INVALID", "Artifact has no verifiable files")
        # Verify all objects before the transaction that registers their references.
        stored_files = {}
        for name, content in files.items():
            ref = self.store.object_put(scope, content)
            self.store.object_get(scope, ref)
            stored_files[name] = {"object_ref": ref, "sha256": ref, "size_bytes": len(content)}
        return {"artifact_ref": digest(identity), **identity, "workflow_id": run["workflow_id"],
                "workflow_path": run["path"], "workflow_url": run.get("html_url"),
                "artifact_digest": item.get("digest"), "files": stored_files}

    def _report_body(self, scope, ref):
        require(_sha(ref), "REPORT_INVALID", "Report must reference a stored, immutable document")
        try:
            body = json.loads(self.store.object_get(scope, ref))
        except (ValueError, UnicodeError):
            raise _error("REPORT_INVALID", "The authored report must be a structured JSON document") from None
        require(isinstance(body, dict) and type(body.get("schema_version")) is int and body["schema_version"] == 1,
                "REPORT_INVALID", "A version 1 authored report is required")
        for field in ("candidate_id", "version", "summary"):
            value = _required_text(body, field)
            require(not re.fullmatch(r"<[^>]+>|TBD|TODO|待填写", value.strip(), re.IGNORECASE),
                    "REPORT_INCOMPLETE", f"{field} is a template placeholder")
        require(_sha(body.get("source_commit")) and _sha(body.get("main_base_sha")), "REPORT_INCOMPLETE",
                "Report requires full candidate and main base commits")
        for field in ("requirements", "verification", "manual_acceptance", "artifact_files"):
            entries = body.get(field)
            require(isinstance(entries, list) and bool(entries) and all(isinstance(item, dict) for item in entries),
                    "REPORT_INCOMPLETE", f"Report is missing authored {field} entries")
        require(isinstance(body.get("open_items"), list), "REPORT_INCOMPLETE", "Report needs its open-items section")
        for row in body["requirements"] + body["verification"]:
            refs = row.get("evidence_refs")
            require(_nonempty(row.get("requirement_id")) and _nonempty(row.get("observation"))
                    and isinstance(refs, list) and bool(refs) and all(map(_sha, refs)), "REPORT_INCOMPLETE",
                    "Requirements and checks need a concrete observation and stored evidence")
            for evidence in refs:
                self.store.object_get(scope, evidence)
        for row in body["manual_acceptance"]:
            actions = row.get("steps")
            require(_nonempty(row.get("requirement_id")) and _nonempty(row.get("expected"))
                    and isinstance(actions, list) and bool(actions) and all(map(_nonempty, actions)),
                    "REPORT_INCOMPLETE", "Manual acceptance needs concrete steps and an expected result")
        return body

    def _report_binding(self, scope, project, body):
        policy = self._policy(project)
        platforms = policy.get("required_platforms")
        require(isinstance(platforms, list) and bool(platforms) and all(map(_nonempty, platforms)),
                "GITHUB_POLICY_MISSING", "Configure the candidate's required installation platforms")
        workflow = _required_text(project, "baseline_ref")
        self.store.object_get(scope, workflow)
        selections = [*body["artifact_files"], body.get("build_input_file")]
        require(isinstance(selections[-1], dict), "REPORT_INCOMPLETE", "Reserve the downloaded build input manifest")
        binding = []
        for item in selections:
            ident = _required_text(item, "artifact_ref")
            receipt = self.store.get(scope, "artifact", ident)
            name = _required_text(item, "file_name")
            file = receipt["files"].get(name)
            require(receipt["source_commit"] == body["source_commit"] and file is not None
                    and receipt["workflow_id"] == policy.get("release_workflow_id"), "REPORT_EVIDENCE_MISMATCH",
                    "Report file does not belong to the pinned candidate build")
            self.store.object_get(scope, file["object_ref"])
            binding.append({
                "artifact_ref": ident, "artifact_id": receipt["artifact_id"], "file_name": name,
                "workflow_path": receipt["workflow_path"], "workflow_run_id": receipt["workflow_run_id"],
                "run_attempt": receipt["run_attempt"], **file,
            })
        run_bindings = {(item["workflow_path"], item["workflow_run_id"], item["run_attempt"]) for item in binding}
        require(len(run_bindings) == 1, "REPORT_EVIDENCE_MISMATCH", "Candidate assets must share one build attempt")
        files, input_file = binding[:-1], binding[-1]
        for file, metadata in zip(files, body["artifact_files"]):
            file["platform"] = _required_text(metadata, "platform")
        require(
            len(files) == len({entry["file_name"] for entry in files}) and
            set(platforms) <= {entry["platform"] for entry in files} and
            input_file["file_name"] not in {entry["file_name"] for entry in files},
            "CANDIDATE_ARTIFACTS_INCOMPLETE", "Candidate report must cover every platform and a separate input manifest",
        )
        try:
            build_input = json.loads(self.store.object_get(scope, input_file["object_ref"]))
        except (ValueError, UnicodeError):
            raise _error("CANDIDATE_INPUTS_UNBOUND", "Build input artifact must be a structured manifest") from None
        require(
            isinstance(build_input, dict) and build_input.get("source_commit") == body["source_commit"]
            and build_input.get("main_base_sha") == body["main_base_sha"]
            and build_input.get("workflow_run_id") == input_file["workflow_run_id"]
            and build_input.get("run_attempt") == input_file["run_attempt"]
            and build_input.get("inputs"),
            "CANDIDATE_INPUTS_UNBOUND", "Build input manifest is missing its source, base, run or build inputs",
        )
        return {
            "platforms": platforms, "files": files, "build_input_file": input_file,
            "build_installation_proofs": build_input.get("installation_artifacts", []),
            "project_baseline_ref": project["baseline_ref"], "project_plan_revision": project["plan_revision"],
        }

    def _submit_report(self, scope, payload, caller, project):
        report_id = _required_text(payload, "report_id")
        reference = _required_text(payload, "report_ref")
        body = bind_report_permissions(project, self._report_body(scope, reference))
        binding = self._report_binding(scope, project, body)
        effective_ref = self.store.object_put(scope, canonical(body))
        return self.store.put(scope, "report", report_id, {
            "report_id": report_id, "report_ref": effective_ref, "authored_report_ref": reference, "author": caller.identity,
            "candidate_id": body["candidate_id"], "source_commit": body["source_commit"],
            "main_base_sha": body["main_base_sha"], "binding": binding,
        }, None)

    def _bound_report_body(self, scope, project, report):
        body = self._report_body(scope, report["report_ref"])
        require("authored_report_ref" in report and bind_report_permissions(project, body) == body,
                "REPORT_PERMISSION_UNVERIFIED", "Submit a report with the verified project permission boundary")
        self.store.object_get(scope, report["authored_report_ref"])
        return body

    def _validate_saved_report(self, scope, report_id):
        project = self.store.get(scope, "project", scope)
        report = self.store.get(scope, "report", report_id)
        body = self._bound_report_body(scope, project, report)
        require(self._report_binding(scope, project, body) == report["binding"], "EVIDENCE_STALE",
                "Report no longer covers the current candidate inputs")
        return {"valid": True, "report_id": report_id, "report_ref": report["report_ref"],
                "authored_report_ref": report["authored_report_ref"],
                "source_commit": report["source_commit"], "candidate_id": report["candidate_id"]}

    def _phase_pairs(self, scope, project, tasks, prs, policy, current_sha, read_role, review_policy_revision):
        from .verification import verifies_integration
        by_task = {pr["task_id"]: pr for pr in prs}
        tracked = {}
        for task in tasks:
            if not _requires_pr(task):
                continue
            pr = by_task[task["task_id"]]
            checks = policy.get("pre_review_checks", {}).get(task["role"])
            integration = _verified_integration(pr, pr, project["repository_id"], policy)
            require(
                task["task_revision"] == pr["task_revision"] and task["brief_digest"] == pr["task_brief_digest"]
                and pr.get("actual_merged") is True and pr.get("included_in_phase") is True
                and pr.get("merge_commit") and pr.get("paths_valid") is True
                and pr.get("output_matches_head") is True and pr.get("head_sha") in task.get("verified_git_commits", [])
                and pr.get("ci", {}).get("status") == "PASS" and pr["ci"].get("target_sha") == pr.get("head_sha")
                and pr["ci"].get("checkout_evidence")
                and pr["ci"].get("checks_policy_digest") == digest(checks)
                and self._current_checkout_policy(pr, policy, task["role"])
                and pr.get("review", {}).get("status") == "PASS" and pr["review"].get("head_sha") == pr["head_sha"]
                and pr["review"].get("policy_revision") == review_policy_revision
                and pr["review"].get("actor") == policy.get("review_actor") and pr.get("evidence_ref")
                and integration and verifies_integration(self.store, scope, project, task, pr, integration)
                and self.adapter.is_ancestor(read_role, pr["merge_commit"], current_sha),
                "CANDIDATE_PRS_INCOMPLETE", "A required task PR has no valid reviewed integration evidence",
            )
            tracked[task["task_id"]] = {
                "role": task["role"], "number": pr["number"], "head_sha": pr["head_sha"], "integrated": True,
                "merge_commit": pr["merge_commit"], "included_in_source": True,
                "verification_evidence_ref": integration.get("verification_evidence_ref"),
            }
        test = {task_id for task_id, pr in tracked.items() if pr["role"] == "test"}
        develop = {task_id for task_id, pr in tracked.items() if pr["role"] == "develop"}
        pairs = policy.get("pr_pairs")
        if pairs is None and len(test) == len(develop) == 1:
            pairs = [{"test_task_id": next(iter(test)), "develop_task_id": next(iter(develop))}]
        require(
            isinstance(pairs, list) and bool(pairs)
            and all(isinstance(item, dict) for item in pairs)
            and {item.get("test_task_id") for item in pairs} == test
            and {item.get("develop_task_id") for item in pairs} == develop,
            "CANDIDATE_PRS_INCOMPLETE", "Configure the required independent PR pairs and verified combination policy",
        )
        return [{"test": tracked[row["test_task_id"]], "develop": tracked[row["develop_task_id"]]} for row in pairs]

    def _freeze_candidate(self, scope, project, lookup):
        report, body, binding, tasks, prs = (lookup[key] for key in ("report", "body", "binding", "tasks", "prs"))
        policy = self._policy(project)
        role = policy.get("read_role", "leader")
        source = body["source_commit"]
        base = body["main_base_sha"]
        phase_branch = _branch(project["target_branch"])
        main_branch = _branch(project.get("spec_profile", {}).get("activation_ref", "refs/heads/main"))
        require(self.adapter.branch_sha(role, phase_branch) == source and self.adapter.branch_sha(role, main_branch) == base
                and self.adapter.is_ancestor(role, base, source), "CANDIDATE_SOURCE_STALE",
                "Final source must match the phase and incorporate the current main base")
        source_tree = self.adapter.commit_tree(role, source)
        base_tree = source_tree if base == source else self.adapter.commit_tree(role, base)
        require(_sha(source_tree) and _sha(base_tree), "CANDIDATE_SOURCE_STALE", "GitHub did not identify both source trees")
        integration, runs = self._candidate_integration_ci(
            project, base=base, source=source, branch=phase_branch, selection=lookup["checkout_selection"], role=role,
        )
        require(base_tree == source_tree or "review_prompt_sha256" not in policy, "REVIEW_UNCONFIRMED",
                "Structured Review provenance is still unconfirmed")
        integration_ref = digest(integration)
        revision = _required_text(policy, "review_policy_revision")
        pairs = self._phase_pairs(scope, project, tasks, prs, policy, source, role, revision)
        review = self._final_candidate_review(scope, project, body, lookup["candidate_review"], base_tree, source_tree)
        final_ref = digest(review)
        request_ci_ref = review.get("request", {}).get("integration_ref", integration_ref)
        ci_refs = dict.fromkeys((integration_ref, request_ci_ref))
        installs = policy.get("installation_checks", {})
        installation = {
            platform: delivery.check_ci(source, [installs[platform]], runs)
            for platform in binding["platforms"] if platform in installs
        }
        require(len(installation) == len(set(binding["platforms"])), "CANDIDATE_ARTIFACTS_INCOMPLETE",
                "Install and launch checks are required for every target platform")
        checkout_jobs = integration["checkout_evidence"]["checks"]
        required_build_checks = {
            (check["id"], check["name"])
            for result in installation.values() for check in result["checks"]
            if not ((job := checkout_jobs.get(str(check["id"]))) and job["name"] == check["name"]
                    and job["checked_out_sha"] == source)
        }
        build = binding["build_input_file"]
        if required_build_checks:
            # The build manifest binds source and inputs. Actions identifies the jobs for that exact attempt.
            run_id, attempt = build["workflow_run_id"], build["run_attempt"]
            jobs = self.adapter.workflow_attempt_jobs(role, run_id, attempt)
            required_names = {name for _, name in required_build_checks}
            verified_build_checks = {
                (_check_id(job, self.adapter), job["name"]) for job in jobs
                if job.get("name") in required_names and job.get("run_id") == run_id
                and job.get("head_sha") == source and job.get("status") == "completed"
                and job.get("conclusion") == "success" and job.get("check_run_url")
            }
            require(required_build_checks <= verified_build_checks, "CANDIDATE_ARTIFACTS_INCOMPLETE",
                    "Installation checks must identify successful jobs in the bound build attempt or the verified checkout")
        artifacts, raw = [], {}
        proofs = binding["build_installation_proofs"]
        require(isinstance(proofs, list) and all(isinstance(item, dict) for item in proofs),
                "CANDIDATE_ARTIFACTS_INCOMPLETE", "Build installation proofs are malformed")
        for file in binding["files"]:
            platform = file["platform"]
            require(platform in installation, "CANDIDATE_ARTIFACTS_INCOMPLETE",
                    "Artifact has no verified installation check")
            check_id = installation[platform]["checks"][0]["id"]
            proof = {key: file[key] for key in ("artifact_id", "file_name", "platform", "sha256")}
            require(any(all(item.get(key) == value for key, value in proof.items())
                        and item.get("check_id") == check_id for item in proofs),
                    "CANDIDATE_ARTIFACTS_INCOMPLETE",
                    "Installation check is not bound to this exact downloaded file")
            artifacts.append({
                **{key: file[key] for key in ("artifact_id", "file_name", "size_bytes", "sha256", "platform",
                                             "object_ref")},
                "installation_evidence_ref": str(check_id),
            })
            raw[file["file_name"]] = self.store.object_get(scope, file["object_ref"])
        manifest = {
            "schema_version": 1, "candidate_id": body["candidate_id"], "version": body["version"],
            "project_id": scope, "phase_id": phase_branch, "source_commit": source, "source_tree": source_tree,
            "main_base_sha": base, "candidate_report_ref": report["report_ref"], "artifacts": artifacts,
            "integration_checkout_ref": integration_ref,
            "candidate_review_ref": final_ref,
            "baseline_refs": {
                "requirements": project["baseline_ref"],
                "specs": project.get("effective_specs_digest") or project["baseline_ref"],
                "contracts": _required_text(policy, "contract_ref"),
            },
            "build": {
                "head_sha": source, "workflow_run_id": build["workflow_run_id"], "run_attempt": build["run_attempt"],
                "workflow_revision": f"{source}:{build['workflow_path'].split('@', 1)[0]}",
                "input_manifest": build["object_ref"],
            },
            "evidence_refs": [*ci_refs, final_ref, *(str(check["id"]) for check in integration["checks"]),
                              *(pr["evidence_ref"] for pr in prs),
                              *(ref for pair in pairs for item in pair.values() if (ref := item.get("verification_evidence_ref")))],
        }
        self.store.object_get(scope, manifest["baseline_refs"]["contracts"])
        needs_sdd = project.get("spec_profile_explicit") is True
        if needs_sdd:
            check = policy.get("sdd_check")
            require(check is not None and project.get("effective_specs_digest"), "CANDIDATE_SDD_UNCONFIRMED",
                    "Candidate policy requires a verified final specification snapshot check")
            checkout = integration["checkout_evidence"]
            evaluate_checkout([check], runs, checkout, checkout["binding"])
            profile = project["spec_profile"]
            manifest.update(
                spec_policy_ref=profile["profile_revision"],
                effective_specs_snapshot=project["effective_specs_digest"],
                candidate_specs_ref=f"{source}:{profile['paths']['official']}/",
            )
        phase = {
            "phase_id": phase_branch, "source_commit": source, "main_base_sha": base, "base_is_ancestor": True,
            "report_ref": report["report_ref"], "report_verified": True, "acceptance_refs": [report["report_ref"]],
            "required_tasks": [task["task_id"] for task in tasks], "completed_tasks": [task["task_id"] for task in tasks],
            "required_pr_pairs": pairs, "sdd_enabled": needs_sdd, "sdd_verified": needs_sdd,
        }
        require(self.adapter.branch_sha(role, phase_branch) == source and self.adapter.branch_sha(role, main_branch) == base,
                "CANDIDATE_SOURCE_STALE", "Phase or main changed during candidate evaluation")
        candidate = delivery.freeze_candidate(
            manifest, phase=phase, integration_ci=integration, required_platforms=binding["platforms"],
            review={**review, "evidence_refs": [final_ref]}, artifact_bytes=raw,
        )
        return candidate, integration, review

    def _final_candidate_review(self, scope, project, body, record, base_tree, source_tree):
        base, source = body["main_base_sha"], body["source_commit"]
        trees = {"base_sha": base, "head_sha": source, "base_tree": base_tree, "head_tree": source_tree}
        if base_tree == source_tree:
            return {**trees, "status": "NOT_REQUIRED"}
        identity = self._candidate_review_identity(project, body["candidate_id"], base, source)
        require(record is not None and all(record[key] == value for key, value in identity.items()),
                "CANDIDATE_REVIEW_UNCONFIRMED", "The exact main to candidate comparison has no dedicated Review")
        role, number = record["role"], record["number"]
        for request in reversed(record["review_requests"]):
            if request["head_sha"] != source or request["policy_revision"] != identity["review_policy_revision"]:
                continue
            try:
                self.require_candidate_integration_evidence(scope, project, identity, request["integration_ref"])
            except DeliveryError as error:
                if error.code != "CANDIDATE_REVIEW_UNCONFIRMED":
                    raise
                continue
            actor = request["trigger_actor"]
            receipt = self.adapter.reconcile_review_request(role, number, request["operation_marker"], trigger={"actor": actor})
            if receipt and receipt["remote_id"] == request["remote_id"] and receipt["trigger_actor"] == actor:
                break
        else:
            raise _error("CANDIDATE_REVIEW_UNCONFIRMED", "Confirm a Review request sent after applicable integration CI")
        raw = self.adapter.review_facts(role, number)
        require(raw.get("repository_id") == record["repository_id"] and raw.get("pr_number") == number
                and raw.get("head_sha") == source and raw.get("base_sha") == base,
                "CANDIDATE_REVIEW_COMPARISON_CHANGED", "Review facts do not match the dedicated comparison")
        policy = self._policy(project)
        evidence = self.adapter.review_evidence(role, number, request=request, raw_facts=raw,
                                                actor=policy["review_actor"], trust=policy["review_evidence"])
        provider = (evidence or {}).get("provider_evidence")
        require(provider and provider.get("repository_id") == record["repository_id"]
                and provider.get("pr_number") == number,
                "CANDIDATE_REVIEW_UNCONFIRMED", "Trusted Review completion is outside the dedicated comparison")
        checked = delivery.check_review(source, {**evidence, "request_id": request["remote_id"],
                                        "policy_revision": identity["review_policy_revision"]},
                                        actor=policy["review_actor"], policy_revision=identity["review_policy_revision"])
        comparison = self._candidate_review_comparison(record)
        return {**checked, **trees, "comparison": comparison, "provider_evidence": provider, "raw": raw,
                "request": request, "binding": {**identity, **{key: record[key] for key in (
                    "number", "remote_id", "actor", "open_marker", "opening_protection",
                )}}}

    def _save_observation(self, scope, command, facts, lookup):
        if command == pr_sync.SYNC:
            return pr_sync.bind_input(self.store, scope, lookup["task"], facts)
        if command == "artifacts.fetch":
            key = facts["artifact_ref"]
            previous = self._find_record(scope, "artifact", key)
            if previous is not None:
                require({k: v for k, v in previous.items() if k != "revision"} == facts,
                        "EVIDENCE_STALE", "Previously fetched bytes differ for the same GitHub artifact ID")
                return previous
            return self.store.put(scope, "artifact", key, facts, None)
        if command == "candidate.freeze":
            candidate, integration, review = facts
            self.store.object_put(scope, canonical(integration))
            self.store.object_put(scope, canonical(review))
            return self.store.put(scope, "candidate", candidate["candidate_id"], candidate, None)

        task, pr, attempt = (lookup[key] for key in ("task", "pr", "attempt"))
        project = self.store.get(scope, "project", scope)
        policy = self._policy(project)
        ready = command == "pr.complete_ready"
        if ready:
            remote = facts["raw"]["pull_request"]
            require(facts["remote_state"] == "open" and remote["draft"] is False and facts["actual_merged"] is False
                    and facts["head_sha"] in task.get("verified_git_commits", []) and facts["paths_valid"] is True
                    and facts["ci"]["status"] == "PASS", "INTEGRATION_PR_GATE_BLOCKED",
                    "Ready PR completion needs an open non-draft PR with valid paths, verified output, and passing CI")
            require(attempt.get("terminal_confirmed") is True and attempt["state"] == "SUCCEEDED"
                    and all(dependency_satisfied(self.store.get(scope, "task", dep), task) for dep in task["dependencies"]),
                    "INTEGRATION_PR_GATE_BLOCKED", "The current attempt and all PR completion prerequisites must be complete")
            facts["review_source"] = self._pr_review_source(scope, policy, facts)
        from .verification import verifies_integration
        integration = _verified_integration(pr, facts, project["repository_id"], policy)
        tier2_pr = (integration and integration.get("delivery_tier") == "tier2_standard_pr"
                    and policy.get("delivery_tier") == "tier2_standard_pr"
                    and policy.get("merge_policy") == "L2_pr_merge" and task.get("deliver_to", "pr") == "pr")
        if integration and not verifies_integration(self.store, scope, project, task, pr, integration):
            integration = None
        if integration:
            facts["integration"] = integration
        else:
            facts.pop("integration", None)
        facts["output_matches_head"] = facts["head_sha"] in task.get("verified_git_commits", [])
        evidence = self.store.object_put(scope, canonical(facts))
        if (comparison := facts.get("review_comparison")) is not None:
            review = facts["review"]
            if provider := review.get("provider_evidence"):
                key = _review_fact_key(provider)
                observations = comparison.get("observations", {})
                first = observations.get(key, {"policy_revision": review["policy_revision"], "evidence_ref": evidence})
                if review["status"] == "PASS" and "adopted" not in first:
                    first = {**first, "adopted": {"evidence_ref": evidence}}
                comparison = {**comparison, "observations": {**observations, key: first}}
            facts["review_history"] = {**pr.get("review_history", {}), facts["head_sha"]: comparison}
        saved = self.store.put(scope, "github_pr", task["task_id"], {
            **{key: val for key, val in pr.items() if key != "integration"},
            **{key: val for key, val in facts.items() if key != "raw"}, "evidence_ref": evidence,
        }, pr["revision"])
        prerequisites = all(dependency_satisfied(self.store.get(scope, "task", key), task) for key in task["dependencies"])
        if ready:
            self._complete_pr_task(scope, task, evidence, ready=True)
        elif (
            task["state"] in {"OUTPUT_READY", "VERIFYING"} and task.get("output_manifest_ref")
            and attempt.get("terminal_confirmed") is True and attempt["state"] == "SUCCEEDED"
            and integration and facts["paths_valid"] and facts["ci"]["status"] == "PASS"
            and (facts["review"]["status"] == "PASS" or
                 tier2_pr and integration.get("review_source") == "local_cross_family_fallback")
            and facts["output_matches_head"] and prerequisites
        ):
            self._complete_pr_task(scope, task, evidence, tier2=tier2_pr)
        elif task["state"] == "OUTPUT_READY" and facts["ci"].get("expectation") == "EXPECTED_PENDING_IMPLEMENTATION":
            waiting = facts["ci"]["declaration"]["waiting_on_task_id"]
            self.store.put(scope, "task", task["task_id"], {**task, "state": "VERIFYING", "waiting_on": waiting},
                           task["revision"])
        return saved

    def _complete_pr_task(self, scope, task, evidence, *, ready=False, tier2=False):
        self.store.object_get(scope, task["output_manifest_ref"])
        updated = {
            key: value for key, value in task.items()
            if key not in {
                "completion_tier", "delivery_outcome",
                "reopen_completed_local", "retry_escalated_from", "retry_escalated_to",
            }
        }
        if ready:
            updated.update(completion_tier="pr_ready", delivery_outcome="ready_for_human_pr_merge")
        elif tier2:
            updated.update(completion_tier="pr", delivery_outcome="completed_pr")
        self.store.put(scope, "task", task["task_id"], {
            **updated, "state": "DONE", "completion_review_ref": evidence,
            "verified_output_ref": task["output_manifest_ref"],
        }, task["revision"])
        unlock_ready_tasks(self.store, scope)
