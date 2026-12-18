"""Transactional application commands, shared by CLI and MCP."""
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from errno import ENOENT, ESRCH
import fcntl
import json
import math
import os
import re
import secrets
from pathlib import Path, PurePosixPath
import stat
import sys
import threading
import time
import uuid

from .command_contracts import (
    DEFAULT_LEASE_TTL_SECONDS, DEFAULT_WAVE_TIMEOUT_SECONDS, LEASE_RELEASE_OPTIONAL_FIELDS, LEASE_RELEASE_OUTCOMES,
    VISUAL_REVIEW_VERDICTS,
    _BATCH_DISPATCH_FIELDS, _LEASE_SETTINGS, _RETRY_EFFORTS, _VERIFICATION_OVERRIDES,
    enrich_input_invalid, inspect_command_contract, json_type_name, list_command_contracts, project_delivery_mode,
    validate_command_payload, validate_delivery_mode, validate_design_preferences,
)
from .cli_protocol import match_terminal_protocol
from .context import (
    RULES_SNAPSHOT_KIND, capture_rules_ref, dependency_satisfied, legacy_adopted_rules_ref,
    oracle_context_inputs, task_profile, unlock_ready_tasks,
)
from .errors import DeliveryError, require
from .github_flow import _branch
from .home_security import inspect_home_path_policy, require_private_home, update_home_path_policy
from .jobs import PHASE_INTEGRATION_COMMANDS, TASK_WRITE_COMMANDS
from .observability import correlation, identifier, request_secrets
from .permissions import permission_view, require_supported_permission
from .recovery import _machine_path, _transaction
from .resources import RESOURCE_FAILURES, ResourceError, infer_model_family, resource_selection
from .runner import environment_secrets, redact_text
from .storage import Store, canonical, digest
from .specs import ACTIVATION_OBSERVATION, validate_profile, validate_oracle
from .schemas import DEFAULT_CLI_WALL_SECONDS, RESULT, execution_wall_limit, validate_task
from .workspaces import prepare_workspace, registered_checkout_digest, validate_workspace
from . import candidate_gate, changes, harness_dispatch, intent, local_verification, macos_runner, project_policy, stages, visual_review
from .planned_handoff import assert_authority, authority_identity
from .verification import (
    RETRY_DECISION, read_retry_proxy, retry_decision_binding, retry_exit_evidence, retry_transport_digest,
)

ROLES = {"leader", "test", "develop", "integrate"}
_INPUT_WAIT_REASONS = {"auth", "approval", "clarification"}
_EFFORT_LADDER = ("low", "medium", "high", "xhigh", "ultra")
_LOCAL_COMPLETION_FIELDS = ("completion_tier", "delivery_outcome", "verified_output_ref", "completion_review_ref",
                            "local_verification_id", "local_verification_ref", "verified_combined_tree")
_LOCAL_OUTPUT_FIELDS = ("output_manifest_ref", "required_object_refs", "verified_git_commits", "rules_snapshot_ref",
                        "integrated_into_base_commit")
_PROGRESS_ADAPTERS = {"agy_exec", "dsh_headless", "codex_exec", "codex_app_server"}
_PROGRESS_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_PROGRESS_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_AUTHORITY_OPERATOR_COMMANDS = {
    "harness.observe", "resources.observe", "resources.probe", "harness.probe",
    "resources.update", "resources.overview", "resources.bootstrap_local", "home.paths.get", "home.paths.update",
}


def wave_timings(started, dispatched, waited, verified):
    return {stage: intent.milliseconds(end - start) for stage, start, end in (
        ("dispatch_ms", started, dispatched), ("wait_ms", dispatched, waited),
        ("verify_ms", waited, verified), ("total_ms", started, verified),
    )}


def _require_command_fields(payload, **required):
    missing, types = [], []
    for field, expected in required.items():
        path = "/" + field
        if field not in payload:
            missing.append(path)
            continue
        value = payload[field]
        actual = json_type_name(value)
        if actual != expected or expected == "string" and not value.strip():
            types.append({"field_path": path, "expected_type": expected, "actual_type": actual})
    if missing or types:
        path = missing[0] if missing else types[0]["field_path"]
        message = "Supply the missing required fields" if missing else "Use the required JSON type and non-empty string fields"
        raise DeliveryError("INPUT_INVALID", f"{message}: {path}",
                            details={"field_path": path, "missing_fields": missing, "type_errors": types})


def _revision_conflict(field, expected, actual, message):
    return DeliveryError(
        "STATE_CONFLICT", f"{message} ({field}: expected {expected}, actual {actual})",
        details={"revision_field": field, "expected_revision": expected, "actual_revision": actual,
                 "current_revision": actual},
    )


def _require_revision(field, expected, actual, message="Revision changed"):
    if type(expected) is not int or expected != actual:
        raise _revision_conflict(field, expected, actual, message)


def _require_authority_scope(caller, scope, command):
    if caller.role == "operator" and not caller.delegated and scope != "authority":
        raise DeliveryError(
            "PERMISSION_REQUIRED", f"{command} requires scope_id='authority' (received scope_id='{scope}')",
            details={"expected_scope_id": "authority"},
        )


def suspect_diagnostics(attempt):
    return {
        "outcome_class": "UNKNOWN_POSSIBLE_START",
        "missing_evidence": ["terminal_receipt", "execution_scope_proof"],
        "remediation_action": "Inspect or isolate the host execution domain and call subagent.reconcile_suspect with stored operator evidence.",
        "recheck_condition": "Automatic reconciliation resumes if durable exit.json or coalition zero-proof appears; otherwise operator attestation is required.",
    }


def _invalid_json_constant(_):
    raise ValueError("Non-finite JSON number")


def _read_spool_json(path, *, dir_fd, single_link=False):
    limit = 16384
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if (not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= limit
                    or (single_link and st.st_nlink != 1)):
                return None
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return None
        parsed = json.loads(raw, parse_constant=_invalid_json_constant)
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError, OverflowError, RecursionError):
        return None


def _heartbeat_at(path, *, dir_fd=None):
    at = (_read_spool_json(path, dir_fd=dir_fd) or {}).get("at")
    try:
        if type(at) in (int, float) and math.isfinite(at):
            return at
    except OverflowError:
        return None


@contextmanager
def _attempt_spool(store_root, attempt_id):
    if (store_root is None or not isinstance(attempt_id, str) or not attempt_id
            or attempt_id in {".", ".."} or any(c in attempt_id for c in ("/", "\\", "\0"))):
        yield None
        return
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        spool_fd = os.open(Path(store_root) / "spool", dir_flags)
        try:
            attempt_fd = os.open(attempt_id, dir_flags, dir_fd=spool_fd)
        finally:
            os.close(spool_fd)
    except OSError:
        yield None
    else:
        try:
            yield attempt_fd
        finally:
            os.close(attempt_fd)


def _progress_at(dir_fd):
    progress = _read_spool_json("progress.json", dir_fd=dir_fd, single_link=True) or {}
    adapter = progress.get("adapter")
    if not isinstance(adapter, str) or adapter not in _PROGRESS_ADAPTERS:
        return None
    result = {}
    sensitive = (*request_secrets.get(), *environment_secrets())
    for field in ("adapter", "conversation_id", "step_type", "step_state", "requested_model", "requested_effort"):
        value = progress.get(field)
        pattern = _PROGRESS_MODEL if field == "requested_model" else _PROGRESS_IDENTIFIER
        if (isinstance(value, str) and pattern.fullmatch(value)
                and redact_text(value, sensitive) == value):
            result[field] = value
    index = progress.get("step_index")
    if type(index) is int and 0 <= index <= sys.maxsize:
        result["step_index"] = index
    at = progress.get("updated_at")
    if (type(at) is int and 0 <= at <= sys.maxsize) or (type(at) is float and math.isfinite(at) and at >= 0):
        result["updated_at"] = at
    return result or None


def _attempt_live_progress(store_root, attempt_id):
    with _attempt_spool(store_root, attempt_id) as dir_fd:
        return _progress_at(dir_fd) if dir_fd is not None else None


def wave_attempt_ids(job):
    return dict.fromkeys([*job.get("watched_attempt_ids", []),
                          *(grant["attempt_id"] for grant in job["dispatch"]["granted"])])


def _reset_task_workspace(task):
    for field in ("worktree_common_dir", "resume_conversation_id"):
        task.pop(field, None)
    task.update(workspace=None, worktree_branch=None, worktree_base_commit=None,
                task_revision=task["task_revision"] + 1, fresh_workspace_reset=True)
    task["brief_digest"] = digest({"previous_brief_digest": task["brief_digest"],
                                   "task_revision": task["task_revision"], "workspace": None})


def _attempt_view(attempt, *, store_root=None, include_progress=True):
    lifecycle_ts = [
        attempt[field]
        for field in ("created_at", "began_at", "reserved_at", "started_at", "updated_at", "ended_at")
        if type(attempt.get(field)) in (int, float) and math.isfinite(attempt[field])
    ]
    spool_logs = {}
    spool_bytes = {"stdout": 0, "stderr": 0}
    last_spool_write_at = last_heartbeat_at = None
    live_progress = None
    attempt_id = attempt.get("attempt_id")
    with _attempt_spool(store_root, attempt_id) as dir_fd:
        if dir_fd is not None:
            folder = Path(store_root) / "spool" / attempt_id
            for name, filename in (("stdout", "stdout.log"), ("stderr", "stderr.log")):
                try:
                    st = os.lstat(filename, dir_fd=dir_fd)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    spool_logs[name] = str(folder / filename)
                    spool_bytes[name] = st.st_size
                    if st.st_size > 0 and (last_spool_write_at is None or st.st_mtime > last_spool_write_at):
                        last_spool_write_at = st.st_mtime
            last_heartbeat_at = _heartbeat_at("heartbeat.json", dir_fd=dir_fd)
            if include_progress:
                live_progress = _progress_at(dir_fd)
    # max preserves the first candidate when timestamps tie.
    activity = (("spool_output", last_spool_write_at), ("heartbeat", last_heartbeat_at),
                ("attempt_lifecycle", max(lifecycle_ts, default=None)))
    source, last_activity_at = max(((source, at) for source, at in activity if at is not None),
                                   key=lambda candidate: candidate[1], default=(None, None))
    view = attempt | {"spool_logs": spool_logs, "spool_bytes": spool_bytes,
                      "last_spool_write_at": last_spool_write_at, "last_heartbeat_at": last_heartbeat_at,
                      "last_activity_at": last_activity_at, "activity_source": source, "spool_buffering": "line_streamed"}
    if live_progress is not None:
        view["live_progress"] = live_progress
    if attempt.get("state") == "SUSPECT" and "suspect_diagnostics" not in attempt:
        view["suspect_diagnostics"] = suspect_diagnostics(attempt)
    return view


@dataclass(frozen=True)
class Caller:
    identity: str
    role: str
    project_id: str | None = None
    task_id: str | None = None
    delegated: bool = False
    run_id: str | None = None


def default_health_scope(caller):
    if caller.role == "operator" and not caller.project_id:
        return "authority"
    if isinstance(caller.project_id, str) and caller.project_id.strip():
        return caller.project_id
    return None


class Controller:
    def __init__(self, state_dir, resource_source=None):
        self.store = Store(state_dir)
        self._owner_thread = threading.get_ident()
        self._request_locks = {}
        self._request_locks_guard = threading.Lock()
        self._active_verifications = {}
        self._verification_lock = threading.Lock()
        self.resources = None
        self.resource_status = None
        if resource_source is not None:
            from .resources import ResourceManager
            self.resources = ResourceManager(resource_source)
            pointers = self.store.find("authority", "resource_source")
            if pointers:
                saved = self.store.get("authority", "resource_snapshot", pointers[0]["configuration_revision"])
                self.resources.restore(saved["snapshot"], saved["loaded_at"])
            self.restore_resource_observations(self.store, self.resources)
        self.handlers = {name.replace("_", ".", 1): getattr(self, name) for name in (
            "decision_submit", "credential_issue", "project_register", "project_attach", "baseline_confirm", "plan_commit", "run_start", "run_pause", "run_resume", "run_cancel",
            "subagent_plan_chain", "subagent_reserve", "subagent_begin", "subagent_start", "subagent_bind", "subagent_report_start_failure",
            "subagent_cancel", "subagent_confirm_exit", "subagent_reconcile_suspect", "subagent_waiting", "subagent_resume", "subagent_next_fallback",
            "task_submit_result", "task_complete", "task_retry", "events_ack", "checkpoint_create",
            "oracle_register", "oracle_draft", "oracle_review", "oracle_bind", "object_put",
            "oracle_apply_decomposition", "candidate_freeze_local",
            "resources_observe", "resources_recheck_failure", "resources_bootstrap_local", "harness_observe", "session_bind", "session_yield",
            "change_propose", "change_apply", "feedback_record")}
        self.handlers.update({"lease.release": self.lease_release, "lease.renew": self.lease_renew,
                              "wave.start": self.wave_start, "home.paths.update": self.home_paths_update})
        self.handlers["project.policy.apply"] = self.project_policy_apply
        self.handlers["verification.local"] = self.verification_local
        self.handlers["task.dispatch"] = self.task_dispatch
        self.handlers["harness.dispatch"] = self.harness_dispatch
        self.handlers["review.record_local"] = self.review_record_local
        self.handlers["review.record_visual"] = self.review_record_visual
        self.handlers["review.evaluate_visual"] = self.review_evaluate_visual

    def has_active_verification(self, scope):
        with self._verification_lock:
            return self._active_verifications.get(scope, 0) > 0

    @staticmethod
    def restore_resource_observations(store, resources):
        for record in store.find("authority", "observation"):
            resources.observe(**record["arguments"])
        # A recheck must supersede only the failure that preceded it in the ledger.
        for row in store.db.execute(
            "SELECT kind,data FROM records WHERE scope='authority' "
            "AND kind IN ('resource_failure','resource_failure_recheck') ORDER BY rowid"
        ):
            record = json.loads(row["data"])
            if row["kind"] == "resource_failure":
                resources.negative(**record["arguments"])
            else:
                resources.clear_failure(record["option_id"], record["observation_id"])

    def refresh_resources(self):
        status = self.resources.reload()
        if status["loaded"]:
            key = status["configuration_revision"]
            pointers = self.store.find("authority", "resource_source")
            if not pointers or pointers[0]["configuration_revision"] != key:
                self.store.db.execute("BEGIN IMMEDIATE")
                try:
                    if not any(record["snapshot"]["configuration_revision"] == key for record in self.store.find("authority", "resource_snapshot")):
                        self.store.put("authority", "resource_snapshot", key, {"snapshot": status["snapshot"],
                            "loaded_at": status["last_successful_load_at"]}, None)
                    self.store.put("authority", "resource_source", "current", {"configuration_revision": key},
                                   pointers[0]["revision"] if pointers else None)
                    self.store.event("authority", "resources.reloaded", {"configuration_revision": key})
                    self.store.db.execute("COMMIT")
                except BaseException:
                    self.store.db.execute("ROLLBACK")
                    raise
        self.resource_status = status
        return status

    def close(self):
        self.store.close()

    def authorize(self, caller, scope, command):
        require(caller.role == "operator" or caller.role in ROLES, "PERMISSION_REQUIRED", "Unknown connection role")
        require(caller.role == "operator" or caller.project_id == scope, "PERMISSION_REQUIRED", "Connection is scoped to another project")
        if command in {"harness.dispatch", "harness.status", "review.evaluate_visual"}:
            require(scope != "authority" and not caller.delegated and caller.role in {"operator", "leader"}
                    and (caller.project_id is None or caller.project_id == scope),
                    "PERMISSION_REQUIRED", "Managed harness dispatch requires a project leader or operator")
            if caller.run_id is not None:
                require(caller.run_id == stages.run_id(self.project(scope)), "PERMISSION_REQUIRED",
                        "Credential belongs to an old stage run")
            return
        if command.startswith(("wave.", "lease.")):
            require(scope != "authority" and not caller.delegated and caller.role in {"operator", "leader"},
                    "PERMISSION_REQUIRED", "Wave advancement requires a project leader or operator")
            stages.require_caller_run(self.project(scope), caller)
            if caller.role == "leader" and caller.run_id is not None:
                require(caller.run_id == stages.run_id(self.project(scope)),
                        "PERMISSION_REQUIRED", "Credential belongs to an old stage run")
            return
        if command == "verification.local":
            require(scope != "authority" and not caller.delegated and caller.role in {"operator", "leader", "integrate"},
                    "PERMISSION_REQUIRED", "Local verification requires a project coordinator")
            stages.require_caller_run(self.project(scope), caller)
            return
        if command == "credential.issue":
            require(caller.role == "operator" and not caller.delegated, "PERMISSION_REQUIRED",
                    "Only operator can bind connection capabilities")
        if command == "subagent.reconcile_suspect":
            require(caller.role == "operator" and not caller.delegated, "PERMISSION_REQUIRED",
                    "Only an operator may reconcile a SUSPECT attempt")
        if command == "resources.recheck_failure":
            require(caller.role == "operator" and scope == "authority" and not caller.delegated,
                    "PERMISSION_REQUIRED", "Resource failure rechecks require operator authority")
        if command in _AUTHORITY_OPERATOR_COMMANDS:
            _require_authority_scope(caller, scope, command)
            require(caller.role == "operator" and scope == "authority" and not caller.delegated,
                    "PERMISSION_REQUIRED", f"{command} requires operator authority")
        if command in {"github.capabilities", "pr.complete_ready"}:
            require(
                scope != "authority" and not caller.delegated and caller.role in {"operator", "leader", "integrate"},
                "PERMISSION_REQUIRED",
                f"{command} requires a project coordinator or integrate role",
            )
            if caller.role == "integrate":
                stages.require_caller_run(self.project(scope), caller)
            return
        if command == "candidate.evaluate":
            require(
                scope != "authority" and not caller.delegated and caller.role in {"operator", "leader"},
                "PERMISSION_REQUIRED",
                "Candidate evaluation requires an authenticated project coordinator",
            )
            return
        if caller.role == "integrate" and not caller.delegated and command in PHASE_INTEGRATION_COMMANDS:
            stages.require_caller_run(self.project(scope), caller)
            return
        if caller.delegated or caller.role not in {"operator", "leader"}:
            require(command in {"task.submit_result", "object.put", "object.get", "task.get", "task.context",
                                "subagent.status", "subagent.waiting", "job.status"} | TASK_WRITE_COMMANDS,
                    "PERMISSION_REQUIRED", "Worker cannot change orchestration state")
            stages.require_caller_run(self.project(scope), caller)

    def require_mutation_authority(self, scope, command):
        if (command in self.handlers or command in {
            "task.batch_dispatch", "wave.advance", "wave.acquire", "wave.collect_and_verify", "workspace.prepare",
        }) and command != "project.register" and scope != "authority":
            assert_authority(self.project(scope), allow_recovery=command in {"project.attach", "object.put"})

    def prepare_materialize_local(self, payload, caller):
        command = "verification.materialize_local"
        try:
            require(isinstance(payload, dict), "INPUT_INVALID", "Payload must be an object")
            scope = payload.get("scope_id")
            if not isinstance(scope, str) or not scope.strip():
                raise DeliveryError(
                    "INPUT_INVALID",
                    "Explicit scope_id is required",
                    details={
                        "field_path": "/scope_id",
                        "missing_fields": ["/scope_id"] if "scope_id" not in payload else [],
                        "type_errors": (
                            []
                            if "scope_id" not in payload
                            else [{"field_path": "/scope_id", "expected_type": "string", "actual_type": json_type_name(scope)}]
                        ),
                    },
                )
            self.authorize(caller, scope, command)
            require(scope != "authority", "PERMISSION_REQUIRED", "Command requires project scope")
            self.require_mutation_authority(scope, command)
            validate_command_payload(command, payload)
            if stages.worker_credential(caller):
                stages.require_caller_run(self.project(scope), caller)
            return local_verification.prepare_materialize_local(self, scope, payload, caller)
        except DeliveryError as error:
            enrich_input_invalid(error, command, payload)
            raise

    def execute(self, command, payload, caller, *, daemon_managed=False, preprobed=None, batch_member=False, lease=None):
        try:
            if threading.get_ident() != self._owner_thread:
                # Policy hooks can issue follow-up commands on a worker thread.
                # Keep SQLite connections and transactions local to their owning thread.
                source = self.resources.source if self.resources is not None else None
                controller = Controller(self.store.root, source)
                try:
                    return controller._execute(command, payload, caller, daemon_managed=daemon_managed,
                                               preprobed=preprobed, batch_member=batch_member, lease=lease)
                finally:
                    controller.close()
            return self._execute(command, payload, caller, daemon_managed=daemon_managed, preprobed=preprobed,
                                 batch_member=batch_member, lease=lease)
        except DeliveryError as error:
            enrich_input_invalid(error, command, payload)
            raise

    def _execute(self, command, payload, caller, *, daemon_managed=False, preprobed=None, batch_member=False, lease=None):
        require(isinstance(payload, dict), "INPUT_INVALID", "Payload must be an object")
        if command == "task.batch_dispatch":
            return self.task_batch_dispatch(payload, caller)
        if command == "wave.advance":
            if payload.get("async_mode") is True:
                if isinstance(scope := payload.get("scope_id"), str) and scope.strip():
                    self.authorize(caller, scope, command)
                validate_command_payload(command, payload)
                return self.execute("wave.start", {key: value for key, value in payload.items() if key != "async_mode"}, caller)
            return self.wave_advance(payload, caller)
        if command == "wave.acquire":
            return self.task_batch_dispatch(payload, caller, command=command)
        if command == "wave.collect_and_verify":
            return self.wave_collect_and_verify(payload, caller)
        scope = payload.get("scope_id")
        if command in {"daemon.health", "command.contract", "command.list"} and "scope_id" not in payload:
            scope = default_health_scope(caller)
            if scope is not None:
                payload = {**payload, "scope_id": scope}
        if not isinstance(scope, str) or not scope.strip():
            raise DeliveryError(
                "INPUT_INVALID",
                "Explicit scope_id is required",
                details={
                    "field_path": "/scope_id",
                    "missing_fields": ["/scope_id"] if "scope_id" not in payload else [],
                    "type_errors": (
                        []
                        if "scope_id" not in payload
                        else [{"field_path": "/scope_id", "expected_type": "string", "actual_type": json_type_name(scope)}]
                    ),
                },
            )
        self.authorize(caller, scope, command)
        if command in {"task.dispatch", "workspace.prepare", "review.record_local", "review.record_visual", "review.evaluate_local",
                       "project.brief", "candidate.evaluate", "candidate.freeze_local",
                       "verification.materialize_local", "verification.screenshots",
                       "oracle.bind", "oracle.apply_decomposition"}:
            require(scope != "authority", "PERMISSION_REQUIRED", "Command requires project scope")
        self.require_mutation_authority(scope, command)
        if command in {"subagent.reserve", "subagent.begin", "subagent.start"}:
            require_private_home(self.store.root)
        if command == "command.list":
            return self.query(command, payload, caller)
        validate_command_payload(command, payload)
        if command == "review.evaluate_visual":
            require(daemon_managed, "CAPABILITY_UNSUPPORTED", "Visual evaluation requires the managed harness daemon")
        if command in {"lease.release", "lease.renew", "subagent.status", "wave.status", "task.dispatch",
                       "subagent.reserve", "subagent.begin", "subagent.start", "resources.candidates", "harness.dispatch",
                       "review.evaluate_visual"}:
            self.reclaim_expired_leases()
        if command == "command.contract":
            return inspect_command_contract(payload["command"])
        if command == "resources.update":
            from .resource_ops import execute_resources_update
            return execute_resources_update(self, payload, caller)
        if command == "credential.issue":
            require_supported_permission(self.project(scope))
        refresh = self.resources is not None and (command.startswith(("resources.", "subagent."))
                  or command in {"session.yield", "task.dispatch", "harness.dispatch", "review.evaluate_visual",
                                 "project.brief", "daemon.health", "lease.release"})
        if command not in self.handlers and command != "workspace.prepare":
            if refresh:
                self.refresh_resources()
            if stages.worker_credential(caller):
                from .recovery import _transaction
                with _transaction(self.store.db):
                    stages.require_caller_run(self.project(scope), caller)
                    return self.query(command, payload, caller)
            return self.query(command, payload, caller)
        if command == "session.yield":
            provided = {
                field: expected
                for field, expected in (
                    ("waiting_on", "array"),
                    ("resume_trigger", "string"),
                    ("next_action", "string"),
                    ("run_id", "string"),
                )
                if field in payload
            }
            _require_command_fields(
                payload,
                request_id="string",
                session_id="string",
                expected_revision="integer",
                **provided,
            )
        request = payload.get("request_id")
        require(isinstance(request, str) and bool(request), "INPUT_INVALID", "request_id is required")
        try:
            fingerprint = digest({"command": command, "payload": payload})
        except UnicodeEncodeError:
            raise DeliveryError("INPUT_INVALID", "Command payload must contain valid UTF-8 text") from None
        db = self.store.db
        if scope != "authority" and stages.worker_credential(caller):
            stages.require_current_run(self.project(scope), payload.get("run_id"))
        previous = db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?", (caller.identity, request)).fetchone()
        if previous:
            require(previous["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
            return json.loads(previous["response"])
        selected_run = None
        if scope != "authority" and command != "project.register":
            project = self.project(scope)
            selected_run = stages.run_id(project)
            # A visual review selects its run through the required verification receipt.
            if command != "review.record_visual":
                stages.require_current_run(project, payload.get("run_id"))
        if refresh:
            self.refresh_resources()
        host_event = None
        if command == "subagent.waiting":
            reference = payload.get("request_ref")
            require(isinstance(reference, str), "INPUT_INVALID", "A scoped wait request object is required")
            self.store.object_get(scope, reference)
        elif command == "subagent.resume":
            require(self.attempt(scope, payload["attempt_id"])["invocation"]["mode"] == "native", "CAPABILITY_UNSUPPORTED",
                    "CLI input is unavailable through CoCo. Complete external authentication if supported, or cancel and continue from a checkpoint.")
            reference = payload.get("host_event_ref")
            require(isinstance(reference, str), "INPUT_INVALID", "A scoped native Host event object is required")
            raw = self.store.object_get(scope, reference)
            try:
                host_event = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise DeliveryError("INPUT_INVALID", "Use a structured native Host event object") from None
        workspace_version = None
        resolved_outputs, output_error, output_version = None, None, None
        prepared_context = None
        prepared = None
        if command == "workspace.prepare":
            _require_command_fields(payload, task_id="string", expected_revision="integer", branch="string",
                                    base_commit="string")
            prepared = prepare_workspace(self.store, scope, payload["task_id"],
                                         expected_revision=payload["expected_revision"], branch=payload["branch"],
                                         base_commit=payload["base_commit"], expected_run_id=payload.get("run_id"))
        elif command == "verification.local":
            prepared = local_verification.prepare_and_execute(self, scope, payload, caller)
        elif command == "resources.bootstrap_local":
            from .resource_ops import prepare_bootstrap_local_resources
            prepared = prepare_bootstrap_local_resources(self, scope, payload, caller, preprobed=preprobed)
        elif command == "project.policy.apply" or command == "decision.submit" and payload.get("kind") == "project_policy":
            prepared = project_policy.prepare(self.store, scope, command,
                {key: value for key, value in payload.items() if key != "run_id"})
            if command == "project.policy.apply":
                prepared["database_upgrade"] = self.store.prepare_versioned_project_state()
        elif command == "decision.submit" and payload.get("kind") == RETRY_DECISION:
            require(caller.role == "operator" and not caller.delegated,
                    "PERMISSION_REQUIRED", "An operator must record the approved verification retry")
            require(payload.keys() == {"scope_id", "run_id", "request_id", "decision_id", "kind", "expected_revision",
                                      "verification_id", "exit_evidence_ref", "raw_message", "actor_id"},
                    "INPUT_INVALID", "Use the exact verification retry decision fields")
            evidence = retry_exit_evidence(self.store, scope, payload["exit_evidence_ref"])
            transport = retry_transport_digest(read_retry_proxy(self.store)) if "previous_job_id" in evidence else None
            prepared = (evidence, transport)
        if command == "subagent.reserve":
            task, project = self.task(scope, payload["task_id"]), self.project(scope)
            intent.require_ready(task, payload)
            prepared_context = intent.prepare_context(self, project, task, payload)
        elif command == "task.dispatch":
            prepared = intent.prepare_dispatch(self, scope, payload, daemon_managed, caller=caller, batch_member=batch_member, lease=lease)
            workspace_version = prepared[5]
        elif command == "lease.release":
            prepared = self._prepare_lease_release(scope, payload, caller)
        elif command == "task.retry":
            flags = ("reopen_completed_local", "escalate_effort", "fresh_workspace")
            _require_command_fields(payload, **{flag: "boolean" for flag in flags if flag in payload})
            if not payload.get("fresh_workspace"):
                prepared = self._prepare_retry_conversation(scope, payload)
        if command in {"subagent.begin", "subagent.start", "subagent.report_start_failure", "subagent.confirm_exit",
                       "subagent.waiting", "subagent.resume", "subagent.next_fallback", "task.submit_result"}:
            if "attempt_id" in payload:
                require(not self.attempt(scope, payload["attempt_id"]).get("auxiliary"), "STATE_CONFLICT",
                        "Managed harness execution has no task lifecycle")
        if command == "task.submit_result" and RESULT.is_valid(payload.get("manifest")):
            manifest = payload["manifest"]
            outputs = manifest["outputs"]
            proxy = [item for item in outputs if item["kind"] == "worktree_changes"]
            if payload.get("execution_ended"):
                require(self.attempt(scope, payload["attempt_id"]).get("execution_mode") != "native_lease",
                        "STATE_CONFLICT", "Finalize native lease outputs through lease.release")
            if proxy or any(item["kind"] == "git_commit" for item in outputs):
                attempt = self.attempt(scope, payload["attempt_id"])
                task, project = self.task(scope, attempt["task_id"]), self.project(scope)
                require((not caller.delegated and caller.role in {"operator", "leader"}) or caller.task_id == task["task_id"], "PERMISSION_REQUIRED", "Output belongs to another task")
                _require_revision("task_revision", payload.get("expected_revision"), task["task_revision"],
                                  "Task input changed")
                if proxy:
                    require(self._result_execution_ended(payload, caller), "STATE_CONFLICT",
                            "Proxy commit requires confirmed ended execution")
                    require(not any(a["task_id"] == task["task_id"] and a["attempt_id"] != attempt["attempt_id"]
                                    and stages.attempt_open(a) for a in self.store.find(scope, "attempt")),
                            "STATE_CONFLICT", "Another open attempt blocks proxy commit")
                output_version = (project["epoch"], task["task_id"], task["task_revision"], task["brief_digest"])
                from .outputs import commit_worktree_output, resolve_git_output
                try:
                    if proxy:
                        require(all(item["ref"] == "worktree" for item in proxy), "RESULT_GIT_INVALID",
                                "Proxy commit output must refer to the task worktree")
                        self._require_result_attempt(scope, payload, caller, task, attempt)
                        require(self._result_matches_attempt(project, task, attempt, payload, manifest),
                                "RESULT_INVALID", "Result does not match the active task input or successful execution")
                        for item in outputs:
                            if item["kind"] not in {"git_commit", "worktree_changes"}:
                                require(item["kind"] == "object", "RESULT_GIT_INVALID", "Unsupported result output kind")
                                self.store.object_get(scope, item["ref"])
                    resolved_outputs = [resolve_git_output(self.store, project, task, item["ref"])
                                        if item["kind"] == "git_commit" else {"kind": item["kind"], "ref": item["ref"]} for item in outputs]
                    if proxy:
                        proxy_output = commit_worktree_output(self.store, project, task, attempt)
                        resolved_outputs = [proxy_output if item["kind"] == "worktree_changes" else item
                                            for item in resolved_outputs]
                except DeliveryError as exc:
                    output_error = exc.as_dict()
        if command in {"subagent.begin", "subagent.start"}:
            attempt = self.attempt(scope, payload["attempt_id"])
            workspace_version = intent.validate_launch_workspace(self, scope, attempt)
        resource_failure = None
        db.execute("BEGIN IMMEDIATE")
        try:
            self.require_mutation_authority(scope, command)
            if selected_run is not None and stages.worker_credential(caller):
                project = self.project(scope)
                stages.require_current_run(project, selected_run)
                stages.require_caller_run(project, caller)
            previous = db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?", (caller.identity, request)).fetchone()
            if previous:
                require(previous["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
                db.execute("COMMIT")
                return json.loads(previous["response"])
            if selected_run is not None:
                project = self.project(scope)
                stages.require_current_run(project, selected_run)
                stages.require_caller_run(project, caller)
            if workspace_version:
                workspace, epoch, task_id, task_revision = workspace_version
                project = self.project(scope)
                require(project["workspace"] == workspace and project["epoch"] == epoch
                        and self.task(scope, task_id)["revision"] == task_revision,
                        "STATE_CONFLICT", "Workspace binding changed during launch validation")
            if output_version:
                epoch, task_id, revision, brief_digest = output_version
                task = self.task(scope, task_id)
                require(self.project(scope)["epoch"] == epoch and task["task_revision"] == revision and task["brief_digest"] == brief_digest,
                        "STATE_CONFLICT", "Output input binding changed during Git validation")
            if command == "workspace.prepare":
                result = prepared
            elif command == "subagent.reserve":
                result = self.subagent_reserve(scope, payload, caller, prepared_context=prepared_context)
            elif command == "task.dispatch":
                result = self.task_dispatch(scope, payload, caller, prepared=prepared, lease=lease)
            elif command == "task.submit_result":
                result = self.task_submit_result(scope, payload, caller, resolved_outputs=resolved_outputs, output_error=output_error)
            elif command == "subagent.resume":
                result = self.subagent_resume(scope, payload, caller, host_event=host_event)
            elif prepared is not None:
                result = self.handlers[command](scope, payload, caller, prepared=prepared)
            else:
                result = self.handlers[command](scope, payload, caller)
            if (command in {"subagent.report_start_failure", "subagent.confirm_exit"}
                    and result["state"] == "FAILED" and result["terminal_confirmed"] is True
                    and result["failure_class"] in RESOURCE_FAILURES):
                resource_failure = self.resources.failure_observation(
                    result["option_id"], result["failure_class"], source="execution:" + result["attempt_id"],
                )
                arguments = {key: resource_failure[key] for key in ("option_id", "failure", "source", "checked_at", "retry_at")}
                self.store.put("authority", "resource_failure", result["attempt_id"], {"arguments": arguments}, None)
            fields = correlation(scope, payload, record=result, store=self.store)
            if selected_run is not None and selected_run != stages.INITIAL_RUN_ID:
                fields["run_id"] = selected_run
            if command in {"subagent.waiting", "subagent.resume"}:
                fields.update(attempt_id=result["attempt_id"], request_ref=result["wait_request_ref"], reason=result["wait_reason"])
                if command == "subagent.resume":
                    fields["host_event_ref"] = result["input_resume"]["host_event_ref"]
            elif command == "oracle.bind":
                fields.update(oracle_id=identifier(result["oracle_id"]),
                              target_task_ids=[identifier(task_id) for task_id in payload["target_task_ids"]])
            elif command == "verification.local":
                fields.update(verification_id=identifier(result["verification_id"]),
                              status=identifier(result["status"]))
            seq = self.store.event(scope, command, {"request_id": identifier(request), "caller": identifier(caller.identity), **fields})
            if command in {
                "subagent.begin", "subagent.start", "subagent.bind",
                "subagent.report_start_failure", "subagent.reconcile_suspect",
                "subagent.cancel", "subagent.waiting", "subagent.resume", "subagent.confirm_exit",
            }:
                result = _attempt_view(result, store_root=self.store.root, include_progress=False)
            response = {"accepted": True, "result": result, "events_cursor": seq}
            db.execute("INSERT INTO commands VALUES(?,?,?,?)", (caller.identity, request, fingerprint, canonical(response)))
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        if resource_failure is not None:
            self.resources.publish_failure(resource_failure)
        elif command == "resources.recheck_failure":
            self.resources.clear_failure(result["option_id"], result["observation_id"])
        elif command == "resources.bootstrap_local" and prepared is not None:
            from .resource_ops import publish_bootstrap_local_resources
            publish_bootstrap_local_resources(self, prepared)
        return response

    def project(self, scope):
        return self.store.get(scope, "project", scope)

    def project_view(self, project):
        return (project | permission_view(project) | project_policy.versions(self.store, project)
                | {"run_id": stages.run_id(project), "delivery_mode": project_delivery_mode(project)})

    def task(self, scope, task_id):
        return self.store.get(scope, "task", task_id)

    def attempt(self, scope, attempt_id):
        return self.store.get(scope, "attempt", attempt_id)

    def current(self, record, payload):
        _require_revision("revision", payload.get("expected_revision"), record["revision"],
                          "Expected revision does not match")

    def home_paths_update(self, scope, p, caller):
        return update_home_path_policy(self.store.root, p)

    def save(self, scope, kind, key, value):
        return self.store.put(scope, kind, key, value, value["revision"])

    def decision_submit(self, scope, p, caller, *, prepared=None):
        project = self.project(scope)
        kind = p.get("kind")
        if prepared is None and kind not in {"stage_create", RETRY_DECISION}:
            _require_revision("baseline_revision", p.get("expected_revision"), project["baseline_revision"],
                              "Decision baseline changed")
        require(kind in {"spec_change", "change_plan", "project_policy", "stage_create", RETRY_DECISION},
                "INPUT_INVALID", "Expected a scoped change decision")
        require(isinstance(p.get("raw_message"), str) and p["raw_message"].strip()
                and isinstance(p.get("actor_id"), str) and p["actor_id"].strip(),
                "INPUT_INVALID", "Actual user expression and actor are required")
        if kind == "stage_create":
            binding = {"stage": stages.approval_binding(project, p)}
        elif kind == "project_policy":
            binding = project_policy.decision_binding(self.store, scope, prepared)
        elif kind == "change_plan":
            binding = changes.approval_binding(self, scope, p)
        elif kind == RETRY_DECISION:
            require(isinstance(p.get("decision_id"), str) and p["decision_id"].strip()
                    and p.get("run_id") == stages.run_id(project), "INPUT_INVALID",
                    "Provide a decision ID and the current run ID")
            binding = {RETRY_DECISION: retry_decision_binding(self.store, scope, project, p["verification_id"],
                p["expected_revision"], p["exit_evidence_ref"], *prepared)}
        else:
            from .specs import change_set_digest
            change = p["change_set"]
            require(change["profile_revision"] == project["spec_profile"]["profile_revision"], "EVIDENCE_STALE", "Decision profile changed")
            binding = {"change_set_digest": change_set_digest(change), "scope": p["scope"]}
        key = p["decision_id"]
        return self.store.put(scope, "decision", key, {"decision_id": key, "kind": kind, **binding,
            "source_ref": self.store.object_put(scope, p["raw_message"]), "recorded_by": caller.identity,
            "actor_id": p["actor_id"], "authentication_source": "operator_cli" if caller.role == "operator" else "leader_attested"}, None)

    def project_policy_apply(self, scope, p, caller, *, prepared):
        return project_policy.apply(self.store, scope, prepared, request_id=p["request_id"])

    def change_propose(self, scope, p, caller):
        return changes.propose_change(self, scope, p, caller)

    def change_apply(self, scope, p, caller):
        if "align_to_target_head" in p:
            _require_command_fields(p, align_to_target_head="boolean")
        if p.get("align_to_target_head") is not True:
            return changes.apply_change(self, scope, p, caller)
        previous = self.store.get(scope, "change", p["change_id"])
        applied = changes.apply_change(self, scope, p, caller)
        if applied["state"] != "APPLIED" or previous["state"] == "APPLIED":
            return applied
        project = self.project(scope)
        workspace = project["workspace"]
        target_head = intent._target_branch_head(workspace, project["target_branch"], fallback_to_head=True)
        require(target_head, "WORKSPACE_BASE_UNAVAILABLE", "The target workspace has no local Git head")
        open_task_ids = {a["task_id"] for a in self.store.find(scope, "attempt") if stages.attempt_open(a)}
        reopened, integrated, reverify = [], [], []
        reopened_test_attempts = set()
        for task in self.store.find(scope, "task"):
            task_id = task["task_id"]
            if (task_id in applied["resulting_task_revisions"] or task_id in open_task_ids
                    or not local_verification.completed_local_output(task)):
                continue
            role_kind = (task["role"], task["kind"])
            task_base = local_verification.resolve_task_output_base(task, store=self.store, scope=scope)
            if role_kind == ("test", "verification") and (task_base or "").lower() != target_head.lower():
                if cur_aid := task.get("current_attempt_id"):
                    reopened_test_attempts.add(cur_aid)
                for field in (*_LOCAL_OUTPUT_FIELDS, *_LOCAL_COMPLETION_FIELDS, *local_verification.RETRY_MARKERS):
                    task.pop(field, None)
                _reset_task_workspace(task)
                task.update(state="READY", reopen_completed_local=True)
                reopened.append(task_id)
            elif role_kind == ("develop", "change") and local_verification._commits_integrated_into_base(
                Path(workspace), task.get("verified_git_commits"), target_head,
                task_base=task_base,
            ):
                task["integrated_into_base_commit"] = target_head
                integrated.append(task_id)
            else:
                continue
            self.save(scope, "task", task_id, task)
        if reopened_test_attempts:
            superseded_verifications = {
                row["verification_id"] for row in self.store.find(scope, local_verification.KIND)
                if row.get("test_attempt_id") in reopened_test_attempts and row.get("status") == "PASSED"
            }
            for peer in self.store.find(scope, "task"):
                peer_id = peer["task_id"]
                if (peer_id not in applied["resulting_task_revisions"] and peer_id not in open_task_ids
                        and peer_id not in integrated
                        and (peer["role"], peer["kind"]) == ("develop", "change")
                        and peer.get("deliver_to") == "local"
                        and peer["state"] == "DONE" and peer.get("completion_tier") == "local"
                        and peer.get("local_verification_id") in superseded_verifications
                        and not peer.get("pending_change_id") and not peer.get("policy_revalidation")):
                    for field in (*_LOCAL_COMPLETION_FIELDS, "integrated_into_base_commit"):
                        peer.pop(field, None)
                    peer["state"] = "OUTPUT_READY"
                    self.save(scope, "task", peer_id, peer)
                    reverify.append(peer_id)
        applied["baseline_alignment"] = {
            "target_head": target_head, "reopened_test_task_ids": reopened,
            "integrated_develop_task_ids": integrated,
            **({"reverify_develop_task_ids": reverify} if reverify else {}),
        }
        return self.save(scope, "change", applied["change_id"], applied)

    def feedback_record(self, scope, p, caller):
        return changes.record_feedback(self, scope, p, caller)

    def credential_issue(self, scope, p, caller):
        require(caller.role == "operator", "PERMISSION_REQUIRED", "Only operator can bind connection capabilities")
        project = self.project(scope)
        _require_command_fields(p, role="string", identity="string")
        if p["role"] not in ROLES:
            raise DeliveryError("INPUT_INVALID", "Use a supported credential role", details={"field_path": "/role"})
        if p["identity"] == "controller-runner":
            raise DeliveryError("INPUT_INVALID", "The Runner identity is reserved", details={"field_path": "/identity"})
        if p["role"] != "leader" or p.get("attempt_id"):
            _require_command_fields(p, task_id="string", attempt_id="string")
            task = self.task(scope, p["task_id"])
            require(task["role"] == p["role"], "PERMISSION_REQUIRED", "Credential role must match task")
            attempt = self.attempt(scope, p["attempt_id"])
            require(attempt["task_id"] == task["task_id"] and task.get("current_attempt_id") == attempt["attempt_id"] and stages.attempt_active(attempt),
                    "PERMISSION_REQUIRED", "Worker credential requires the current active attempt")
        token = secrets.token_urlsafe(32)
        self.store.put("authority", "credential", digest(token), {"identity": p["identity"], "role": p["role"],
            "project_id": scope, "task_id": p.get("task_id"), "attempt_id": p.get("attempt_id"),
            "epoch": project["epoch"], "run_id": stages.run_id(project),
            "delegated": bool(p.get("attempt_id")), "token_digest": digest(token)}, None)
        return {"token": token, "project_id": scope, "role": p["role"], "permission_mode": "identity"}

    def project_register(self, scope, p, caller):
        require(scope != "authority", "INPUT_INVALID", "Scope ID 'authority' is reserved for the Controller authority")
        require(caller.role == "operator" and p.get("expected_absent") is True, "PERMISSION_REQUIRED", "Operator and expected_absent required")
        for key in ("repository_id", "name", "target_branch", "workspace"):
            require(isinstance(p.get(key), str) and bool(p[key]), "INPUT_INVALID", f"{key} required")
        workspace = Path(p["workspace"]).resolve(strict=True)
        require(workspace.is_dir(), "INPUT_INVALID", "workspace must be a directory")
        policy = p.get("policy", {})
        if isinstance(policy, dict):
            if "delivery_mode" in policy:
                validate_delivery_mode(policy["delivery_mode"], "/policy/delivery_mode")
            validate_design_preferences(policy, "/policy")
            project_policy.validate_review_prompt_policy(policy.get("github"))
            project_policy.validate_github_delivery_policy(policy.get("github"))
            project_policy.validate_release_policy(policy.get("release"))
            project_policy.validate_visual_review_policy(policy)
        permission = require_supported_permission({"policy": policy})
        profile = validate_profile(p.get("spec_profile", {"profile_id": "dimension-sdd-v1",
            "issue_link_required_for_implementation": False,
            "oracle_independence": policy.get("oracle_independence", "separate_attempt")}))
        return self.store.put(scope, "project", scope, {
            "project_id": scope, "name": p["name"], "repository_id": p["repository_id"],
            "target_branch": p["target_branch"], "workspace": str(workspace), "policy": policy, "spec_profile": profile, "spec_profile_explicit": "spec_profile" in p,
            "delivery_mode": policy.get("delivery_mode", "quality"),
            "state": "DRAFT", "control_status": "RUNNING", "epoch": 1,
            "baseline_revision": 0, "plan_revision": 0, "control_revision": 0, "workspace_binding_revision": 0,
            **permission}, None)

    def project_attach(self, scope, p, caller):
        project = self.project(scope)
        self.current(project, p)
        require(project["control_status"] == "RECOVERY_READ_ONLY" or not self.store.find(scope, "task"), "STATE_CONFLICT", "Attach with a committed plan requires recovery and input revalidation")
        path = Path(p["workspace"]).resolve(strict=True)
        require(path.is_dir(), "INPUT_INVALID", "workspace must be a directory")
        project["workspace"] = str(path)
        project["workspace_binding_revision"] = project.get("workspace_binding_revision", 0) + 1
        return self.project_view(self.save(scope, "project", scope, project))

    def baseline_confirm(self, scope, p, caller):
        project = self.project(scope)
        expected, actual = p.get("expected_revision"), project["baseline_revision"]
        _require_revision("baseline_revision", expected, actual)
        if project["state"] != "DRAFT":
            raise _revision_conflict("baseline_revision", expected, actual,
                                     "Existing baseline requires a versioned change operation")
        baseline = p.get("baseline")
        require(isinstance(baseline, dict) and bool(baseline), "INPUT_INVALID", "baseline must be a non-empty object")
        for key in ("raw_message", "actor_id"):
            require(bool(p.get(key)), "INPUT_INVALID", f"{key} required")
        mode = p.get("delivery_mode", (project.get("policy") or {}).get("delivery_mode") or "quality")
        project["delivery_mode"] = validate_delivery_mode(mode, "/delivery_mode")
        if preferences := validate_design_preferences(p):
            project["policy"] = {**(project.get("policy") or {}), **preferences}
        baseline_ref = self.store.object_put(scope, canonical(baseline))
        message_ref = self.store.object_put(scope, p["raw_message"])
        if project["spec_profile_explicit"]:
            snapshots = self.snapshot_jobs(scope, project, p.get("snapshot_job_ids"))
        else:
            snapshots = {"sha256:" + baseline_ref: baseline_ref}
            for ref in baseline.get("spec_object_refs", []):
                self.store.object_get(scope, ref)
                snapshots["sha256:" + ref] = ref
        self.register_baseline(scope, project, baseline_ref, snapshots, {
            "raw_message_ref": message_ref, "actor_id": p["actor_id"], "recorded_by": caller.identity,
            "authentication_source": "operator_cli" if caller.role == "operator" else "leader_attested",
        })
        project["state"] = "BASELINED"
        return self.save(scope, "project", scope, project)

    def snapshot_jobs(self, scope, project, job_ids):
        require(isinstance(job_ids, list) and job_ids, "DEPENDENCY_UNSATISFIED",
                "A resolved Git specification snapshot job is required")
        snapshots = {}
        for job_id in job_ids:
            job = self.store.get(scope, "job", job_id)
            require(job["command"] == "specs.snapshot" and job["status"] == "SUCCEEDED",
                    "DEPENDENCY_UNSATISFIED", "Specification snapshot job not ready")
            snapshot = job["result"]
            require(snapshot["profile_revision"] == project["spec_profile"]["profile_revision"]
                    and snapshot["digest"] == "sha256:" + digest({k: v for k, v in snapshot.items() if k != "digest"}),
                    "EVIDENCE_STALE", "Specification snapshot or profile changed")
            official = snapshot["official_ref"]
            require(official.get("observation_source") == ACTIVATION_OBSERVATION
                    and official["activation_ref"] == project["spec_profile"]["activation_ref"],
                    "EVIDENCE_STALE", "Resolve a specification snapshot with recorded activation branch evidence")
            require(job.get("spec_workspace_binding") == registered_checkout_digest(project),
                    "EVIDENCE_STALE", "Resolve a specification snapshot from the currently registered checkout")
            snapshots[snapshot["digest"]] = self.store.object_put(scope, canonical(snapshot))
        return snapshots

    def verify_baseline_inputs(self, scope, project, baseline_ref, snapshots):
        self.store.object_get(scope, baseline_ref)
        existing = {item["digest"]: item for item in self.store.find(scope, "spec_snapshot")}
        profile_revision = project["spec_profile"]["profile_revision"]
        for snapshot_digest, ref in snapshots.items():
            self.store.object_get(scope, ref)
            previous = existing.get(snapshot_digest)
            if previous:
                require(previous["content_ref"] == ref and previous["profile_revision"] == profile_revision,
                        "EVIDENCE_STALE", "Specification snapshot digest identifies a different object")
        approval = next((row for row in self.store.find(scope, "approval") if row["baseline_ref"] == baseline_ref), None)
        if approval:
            approved = approval.get("approved_spec_digests", [key for key, row in existing.items()
                                                                if row["baseline_ref"] == baseline_ref])
            require(set(approved) == snapshots.keys(), "EVIDENCE_STALE", "Existing baseline has different approved specifications")
        return existing, approval

    def register_baseline(self, scope, project, baseline_ref, snapshots, approval):
        existing, previous = self.verify_baseline_inputs(scope, project, baseline_ref, snapshots)
        profile_revision = project["spec_profile"]["profile_revision"]
        for snapshot_digest, ref in snapshots.items():
            if snapshot_digest not in existing:
                self.store.put(scope, "spec_snapshot", snapshot_digest, {"digest": snapshot_digest, "content_ref": ref,
                    "profile_revision": profile_revision, "baseline_ref": baseline_ref}, None)
        if previous is None:
            self.store.put(scope, "approval", baseline_ref, {**approval, "baseline_ref": baseline_ref,
                "approved_spec_digests": list(snapshots)}, None)
        project["baseline_revision"] += 1
        project.update(baseline_ref=baseline_ref, approved_spec_digests=list(snapshots),
                       effective_specs_digest=next(iter(snapshots)))

    def require_task_baseline(self, scope, task):
        baseline_ref = task["baseline_ref"]
        approval = self.store.get(scope, "approval", baseline_ref)
        approved = approval.get("approved_spec_digests")
        effective = task["effective_specs_digest"]
        require(approved is None or effective in approved, "EVIDENCE_STALE", "Task snapshot is outside its frozen baseline approval")
        snapshot = self.store.get(scope, "spec_snapshot", effective)
        require((approved is not None or snapshot["baseline_ref"] == baseline_ref)
                and snapshot["profile_revision"] == task["spec_workflow_profile"]["revision"],
                "EVIDENCE_STALE", "Task snapshot is outside its frozen baseline approval")
        self.store.object_get(scope, baseline_ref)
        return self.store.object_get(scope, snapshot["content_ref"])

    def validate_plan_tasks(self, project, tasks):
        by_id = {}
        owned = {}
        workspace = Path(project["workspace"])
        for task in tasks:
            validate_task(task)
            require(task.get("project_id", project["project_id"]) == project["project_id"],
                    "PERMISSION_REQUIRED", "Task belongs to another project")
            key = task["task_id"]
            branch = task.get("target_branch", project["target_branch"])
            require(isinstance(branch, str) and _branch(branch) == _branch(project["target_branch"]),
                    "INPUT_INVALID", f"Task {key} target_branch must match the project target_branch")
            require(key not in by_id, "INPUT_INVALID", "Duplicate task ID")
            by_id[key] = task
            owned[key] = [(path, (workspace / path).resolve()) for path in task["owned_paths"]]
            require(all(path.is_relative_to(workspace) for _, path in owned[key]),
                    "PERMISSION_REQUIRED", "Owned path escapes workspace")
        pending = {key: len(task["dependencies"]) for key, task in by_id.items()}
        successors = {key: [] for key in by_id}
        for key, task in by_id.items():
            for dep in task["dependencies"]:
                require(dep in by_id, "DEPENDENCY_UNSATISFIED", f"Missing dependency {dep}")
                successors[dep].append(key)
        ready = deque(key for key, count in pending.items() if count == 0)
        ancestors = {key: set() for key in by_id}
        while ready:
            key = ready.popleft()
            for child in successors[key]:
                ancestors[child].update(ancestors[key], (key,))
                pending[child] -= 1
                if pending[child] == 0:
                    ready.append(child)
        require(not any(pending.values()), "DEPENDENCY_CYCLE", "Task dependencies contain a cycle")
        active = [task["task_id"] for task in tasks if task.get("state") != "DONE"]
        for index, left in enumerate(active):
            for right in active[index + 1:]:
                if left in ancestors[right] or right in ancestors[left]:
                    continue
                for a, pa in owned[left]:
                    for b, pb in owned[right]:
                        require(not (pa.is_relative_to(pb) or pb.is_relative_to(pa)),
                                "WRITE_SCOPE_CONFLICT", f"Overlapping write scopes: {a}, {b}")

    def freeze_task(self, scope, project, task, *, input_revision=1, completed=(), previous=None, state=None):
        task = changes.task_inputs(task)
        require(task.get("project_id", scope) == scope, "PERMISSION_REQUIRED", "Task belongs to another project")
        frozen = {**task, "task_revision": input_revision, "baseline_ref": project["baseline_ref"],
                  "effective_specs_digest": task.get("effective_specs_digest", project["effective_specs_digest"]),
                  "spec_workflow_profile": {"revision": project["spec_profile"]["profile_revision"]},
                  "state": state or ("READY" if set(task["dependencies"]) <= set(completed) else "PLANNED")}
        if frozen["kind"] == "change":
            frozen.setdefault("deliver_to", "pr")
        if "previous_run_id" in project:
            frozen["run_id"] = stages.run_id(project)
        snapshot_bytes = self.require_task_baseline(scope, frozen)
        if previous is not None:
            if state != "SUPERSEDED" and (previous.get("policy_revalidation") or previous.get("instruction_source_commit")):
                source = json.loads(snapshot_bytes).get("official_ref")
                require(source, "EVIDENCE_STALE", "Renew the task using a Git-backed specification snapshot")
                frozen["instruction_source_commit"] = source["commit"]
            frozen["previous_task_ref"] = self.store.object_put(scope, canonical(previous))
        frozen["brief_digest"] = digest(frozen)
        return frozen

    def plan_commit(self, scope, p, caller):
        project = self.project(scope)
        require(project["state"] in {"BASELINED", "EXECUTING"}, "DEPENDENCY_UNSATISFIED", "Confirm baseline first")
        expected, actual = p.get("expected_revision"), project["plan_revision"]
        _require_revision("plan_revision", expected, actual)
        require(p.get("baseline_ref") == project["baseline_ref"], "EVIDENCE_STALE", "Plan baseline mismatch")
        tasks = p.get("tasks")
        require(isinstance(tasks, list) and bool(tasks), "INPUT_INVALID", "Nonempty tasks required")
        if self.store.find(scope, "task"):
            raise DeliveryError("STATE_CONFLICT", "Existing plan requires an explicit change operation", details={
                "revision_field": "plan_revision", "expected_revision": expected, "actual_revision": actual,
                "current_revision": actual,
                "recoverable_action": "Use change.propose, approve it with decision.submit (kind='change_plan'), "
                                      "and apply it with change.apply to update an existing plan.",
            })
        self.validate_plan_tasks(project, [changes.task_inputs(task) for task in tasks])
        for task in tasks:
            self.store.put(scope, "task", task["task_id"], self.freeze_task(scope, project, task), None)
        project["plan_revision"] += 1
        return self.save(scope, "project", scope, project)

    def run_start(self, scope, p, caller):
        project = self.project(scope)
        _require_revision("control_revision", p.get("expected_revision"), project["control_revision"])
        require(project["state"] == "BASELINED" and project["plan_revision"] > 0, "DEPENDENCY_UNSATISFIED", "Committed plan required")
        project.update(state="EXECUTING", control_status="RUNNING", control_revision=project["control_revision"] + 1)
        return self.save(scope, "project", scope, project)

    def run_pause(self, scope, p, caller):
        return self._control(scope, p, "PAUSED")

    def run_resume(self, scope, p, caller):
        return self._control(scope, p, "RUNNING")

    def run_cancel(self, scope, p, caller):
        project = self.project(scope)
        expected, actual = p.get("expected_revision"), project["control_revision"]
        _require_revision("control_revision", expected, actual)
        if project["state"] in {"RELEASED", "CANCELLED"}:
            raise _revision_conflict("control_revision", expected, actual, "Run is terminal")
        project.update(cancellation_requested=True, control_status="PAUSED", control_revision=project["control_revision"] + 1)
        self.save(scope, "project", scope, project)
        for attempt in self.store.find(scope, "attempt"):
            if stages.attempt_open(attempt):
                self.subagent_cancel(scope, {"attempt_id": attempt["attempt_id"], "expected_revision": attempt["revision"]},
                                     caller, run_cancellation=True)
        for task in self.store.find(scope, "task"):
            if task["state"] not in {"DONE", "SUPERSEDED"}:
                task["state"] = "CANCELLED"
                self.save(scope, "task", task["task_id"], task)
        self._finish_cancel(scope)
        return self.project(scope)

    def _finish_cancel(self, scope):
        project = self.project(scope)
        if project.get("cancellation_requested") and not any(stages.attempt_open(a) for a in self.store.find(scope, "attempt")):
            project["state"] = "CANCELLED"
            self.save(scope, "project", scope, project)
            for task in self.store.find(scope, "task"):
                if task["state"] not in {"DONE", "SUPERSEDED", "CANCELLED"}:
                    task["state"] = "CANCELLED"
                    self.save(scope, "task", task["task_id"], task)

    def _control(self, scope, p, status):
        project = self.project(scope)
        _require_revision("control_revision", p.get("expected_revision"), project["control_revision"])
        require(project["control_status"] != "RECOVERY_READ_ONLY", "AUTHORITY_LOST", "Recovery remains read-only")
        project.update(control_status=status, control_revision=project["control_revision"] + 1)
        return self.save(scope, "project", scope, project)

    def harness_observe(self, scope, p, caller):
        _require_authority_scope(caller, scope, "harness.observe")
        require(caller.role == "operator" and scope == "authority", "PERMISSION_REQUIRED", "Host observations require operator authority")
        for field in ("harness", "family", "source", "version"):
            require(isinstance(p.get(field), str) and bool(p[field]), "INPUT_INVALID", f"Observed {field} required")
        existing = [record for record in self.store.find(scope, "harness") if record["harness"] == p["harness"]]
        _require_revision("revision", p.get("expected_revision", 0), existing[0]["revision"] if existing else 0)
        return self.store.put(scope, "harness", p["harness"], {"harness": p["harness"], "family": p["family"],
            "source": p["source"], "version": p["version"], "observed_at": time.time(), "recorded_by": caller.identity},
            existing[0]["revision"] if existing else None)

    def harness_observation(self, option):
        return next((record for record in self.store.find("authority", "harness")
                     if record["harness"] == option["entry"]["harness"]), None)

    def harness_family(self, option):
        observed = self.harness_observation(option)
        return observed["family"] if observed else None

    def resources_observe(self, scope, p, caller):
        _require_authority_scope(caller, scope, "resources.observe")
        require(caller.role == "operator" and scope == "authority", "PERMISSION_REQUIRED", "Resource observations require operator authority")
        require(self.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source configured")
        arguments = p["observation"]
        # Persist the observation before publishing it to the in-memory resource reader.
        observation = self.resources.observe(**arguments)
        arguments = {**arguments, "checked_at": observation["checked_at"]}
        self.store.put(scope, "observation", p["request_id"], {"arguments": arguments}, None)
        return observation

    def resources_bootstrap_local(self, scope, p, caller, *, prepared=None):
        from .resource_ops import bootstrap_local_resources
        return bootstrap_local_resources(self, scope, p, caller, prepared=prepared)

    def resources_recheck_failure(self, scope, p, caller):
        fields = ("configuration_revision", "option_id", "observation_id")
        require(p.keys() == {"scope_id", "request_id", *fields}
                and all(isinstance(p[key], str) and p[key].strip() for key in fields),
                "INPUT_INVALID", "Provide the configuration revision, option ID and failure observation ID")
        require(self.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source configured")
        binding = {key: p[key] for key in fields}
        require(self.resources.current_failure_id(p["configuration_revision"], p["option_id"]) == p["observation_id"],
                "EVIDENCE_STALE", "Resource configuration or current applicable failure changed")
        self.store.put(scope, "resource_failure_recheck", p["observation_id"], binding, None)
        return binding

    def candidates(self, role, groups, *, project=None, task=None, constraints=None, diagnose=False):
        require(self.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source configured")
        groups, constraints, policy = resource_selection(project, task, role, groups, constraints)
        result = self.resources.candidates(role, groups, constraints=constraints, policy_revision=policy,
            include_unavailable=diagnose, snapshot_status=self.resource_status)
        all_attempts = self.store.all("attempt")
        for group, info in result["capacity_by_group"].items():
            attempts = [a for _, a in all_attempts if a["config_group"] == group]
            counts = {"reserved": sum(a["state"] == "RESERVED" for a in attempts),
                      "confirmed_active": sum(a["state"] in {"RUNNING", "WAITING_INPUT", "CANCEL_REQUESTED"}
                                              and intent.uses_semaphore_slot(a) for a in attempts),
                      "unknown_active": sum(a["state"] in {"STARTING", "SUSPECT", "LOST"} and intent.uses_semaphore_slot(a) for a in attempts),
                      "queued": sum(a["state"] == "QUEUED" for a in attempts)}
            info.update(counts)
            info["available_for_admission"] = max(0, info.get("effective_cap", info["maxConcurrent"]) - sum(counts[k] for k in ("reserved", "confirmed_active", "unknown_active")))
        return result

    def _capacity_scope(self):
        return {"capacity_scope": "controller_local", **authority_identity(self.store, register=False)}

    def subagent_plan_chain(self, scope, p, caller, *, reuse_current_chain=False):
        task = self.task(scope, p["task_id"])
        _require_revision("task_revision", p.get("expected_revision"), task["task_revision"], "Task input revision changed")
        require(bool(p.get("selection_reason")), "INPUT_INVALID", "Selection reason required")
        project = self.project(scope)
        candidates = self.candidates(task["role"], p["config_groups"], project=project, task=task,
                                     constraints=p.get("constraints"))
        groups = candidates["config_groups"]
        cross = len(groups) > 1
        require(not cross or (p.get("allow_cross_group") is True and project["policy"].get("allow_cross_group") is True), "PERMISSION_REQUIRED", "Cross-group fallback is not authorized")
        if "source_candidate_set_id" in p:
            require(p["source_candidate_set_id"] == candidates["candidate_set_id"], "EVIDENCE_STALE",
                    "Candidate set no longer matches the active configuration, observations or selection constraints")
        by_id = {c["option_id"]: c for c in candidates["candidates"]}
        ids = p["ordered_option_ids"]
        require(isinstance(ids, list) and len(ids) > 0 and len(ids) == len(set(ids)), "INPUT_INVALID", "Unique nonempty option chain required")
        require(all(key in by_id for key in ids), "RESOURCE_UNAVAILABLE", "Chain must contain available role candidates")
        per_candidate = p.get("max_attempts_per_candidate", 1)
        require(type(per_candidate) is int and per_candidate > 0, "INPUT_INVALID", "Positive candidate attempt limit required")
        maximum = p.get("max_total_attempts", len(ids))
        require(type(maximum) is int and 0 < maximum <= len(ids) * per_candidate, "INPUT_INVALID", "Attempt budget must be positive and bounded by chain")
        retry_binding = {}
        if (reuse_current_chain or p["selection_reason"] == "task.dispatch") and task["state"] == "READY" and task.get("current_chain_id"):
            chain = self.store.get(scope, "chain", task["current_chain_id"])
            if chain.get("task_revision") == task["task_revision"]:
                prior = [a for a in self.store.find(scope, "attempt")
                         if a["task_id"] == task["task_id"] and a["task_revision"] == task["task_revision"]
                         and a.get("began_at") and not a.get("not_started")]
                retry_from = task.get("retry_from_attempt_id")
                retrying = (retry_from == task.get("current_attempt_id") if retry_from else bool(task.get("retry_local_verification_id")))
                if prior or retrying or chain.get("cursor", 0) > 0:
                    option = chain["options"][chain["cursor"]]
                    retry_effort = task.get("retry_effort_to") or task.get("retry_escalated_to")
                    new_effort = retry_effort and retry_effort != option["entry"].get("effort")
                    if retrying and (new_effort or task.get("reopen_completed_local")):
                        retry_binding["retry_from_chain_id"] = chain["chain_id"]
                        per_candidate = min(per_candidate, chain["max_attempts_per_candidate"])
                        maximum = min(maximum, chain["max_total_attempts"], len(ids) * per_candidate)
                    else:
                        require(ids[0] == option["option_id"], "STATE_CONFLICT",
                                "Retry must select the current option from the approved chain")
                        return chain
        chain_id = p.get("chain_id", str(uuid.uuid4()))
        return self.store.put(scope, "chain", chain_id, {"chain_id": chain_id, "task_id": task["task_id"],
            "task_revision": task["task_revision"], "options": [by_id[key] for key in ids], "cursor": 0,
            "source_candidate_set_id": candidates["candidate_set_id"], "config_groups": groups,
            "constraints": candidates["constraints"], "configuration_revision": candidates["configuration_revision"],
            "policy_revision": candidates["policy_revision"], "probe_revision": candidates["probe_revision"],
            "selection_reason": p["selection_reason"],
            "allow_cross_group": cross, "max_total_attempts": maximum, "max_attempts_per_candidate": per_candidate,
            **retry_binding}, None)

    def _eligibility(self, scope, task, chain, option, attempt_id, invocation):
        project = self.project(scope)
        require(not chain.get("allow_cross_group") or project["policy"].get("allow_cross_group") is True,
                "PERMISSION_REQUIRED", "Cross-group policy revoked")
        require(invocation["mode"] != "native" or execution_wall_limit(task) is None, "CAPABILITY_UNSUPPORTED",
                "Use managed CLI execution to enforce an explicit wall-time budget")
        require(project["state"] == "EXECUTING" and project["control_status"] == "RUNNING", "STATE_CONFLICT", "Project is not dispatching")
        require(not task.get("pending_change_id"), "STATE_CONFLICT", "An approved change is waiting for this task")
        require(not task.get("policy_revalidation"), "EVIDENCE_STALE", "Adopt a current specification snapshot for this task")
        self.require_task_baseline(scope, task)
        if task.get("feedback_id") and task["kind"] == "change":
            changes.require_feedback_repair(self, scope, task)
        for dep in task["dependencies"]:
            require(dependency_satisfied(self.task(scope, dep), task), "DEPENDENCY_UNSATISFIED",
                    f"Dependency {dep} has no completion at the required tier")
        current = self.candidates(task["role"], [option["config_group"]], project=project, task=task,
                                  constraints=chain.get("constraints"))
        require(option["option_id"] in {c["option_id"] for c in current["candidates"]}, "RESOURCE_UNAVAILABLE", "Option removed or no longer expected available")
        if task["role"] == "develop" and task["kind"] == "change":
            profile = task_profile(self.store, project, task)
            oracle = actual = review_decision = None
            if profile["oracle_required_before_delegated_implementation"]:
                oracle_id = task.get("oracle_ref")
                require(bool(oracle_id), "ORACLE_NOT_READY", "Develop requires a reviewed Oracle")
                oracle = self.store.get(scope, "oracle", oracle_id)
                if (review := oracle.get("review")) and oracle.get("state") not in {"draft", "rejected"} and not oracle.get("blocking_reasons"):
                    input_digest = intent.oracle_input_digest(task)
                    if "task_input_digests" in oracle:
                        current_input = oracle["task_input_digests"].get(task["task_id"]) == input_digest
                    else:
                        current_input = (oracle.get("task_revision", 1) == task["task_revision"]
                                         or oracle.get("task_input_digest") == input_digest)
                    require(current_input, "EVIDENCE_STALE", "Oracle belongs to another task input revision")
                    self.store.object_get(scope, oracle["oracle_content_ref"])
                    self.store.object_get(scope, review["evidence_ref"])
                    author = self.attempt(scope, oracle["author_attempt_id"])
                    author_task = self.task(scope, author["task_id"])
                    actual = {**author, "role": author_task["role"], "effective_specs_digest": author_task["effective_specs_digest"],
                              "execution_handle_ref": canonical(author["handle"]), "launch_plan_ref": author["plan_digest"],
                              "harness_family": author.get("observed_harness_family")}
                    review_decision = self.store.get(scope, "decision", review["decision_ref"])
            validate_oracle(profile, {**task, "effective_specs_snapshot": {"digest": task["effective_specs_digest"]}},
                oracle, actual, {"attempt_id": attempt_id, "harness_family": self.harness_family(option)},
                review_decision=review_decision)
        return current

    def _require_attempt_budget(self, scope, task, chain):
        prior, exhausted = intent._attempt_budget(task, chain, self.store.find(scope, "attempt"))
        require(not exhausted, "RETRY_EXHAUSTED", "Task or approved chain attempt budget exhausted")
        return prior

    def subagent_reserve(self, scope, p, caller, *, prepared_context, require_admission=False):
        from .context import context_budget, context_dependencies
        task = self.task(scope, p["task_id"])
        project = self.project(scope)
        require(task["revision"] == prepared_context["task_record_revision"]
                and registered_checkout_digest(project) == prepared_context["workspace_binding"]
                and project["target_branch"] == prepared_context["target_branch"]
                and project["spec_profile"]["profile_revision"] == prepared_context["spec_profile_revision"]
                and context_budget(project) == prepared_context["context_budget_bytes"]
                and oracle_context_inputs(self.store, scope, task).get("oracle_revision") == prepared_context["oracle_revision"]
                and context_dependencies(self.store, scope, task["dependencies"], task) == prepared_context["dependencies"],
                "STATE_CONFLICT", "Task context inputs changed while preparing the launch plan")
        _require_revision("task_revision", p.get("expected_revision"), task["task_revision"], "Task input revision changed")
        require(task["state"] == "READY", "STATE_CONFLICT", "Task is not ready; resolve the recorded failure first")
        chain = self.store.get(scope, "chain", p["chain_id"])
        require(chain["task_id"] == task["task_id"] and chain["task_revision"] == task["task_revision"], "STATE_CONFLICT", "Chain is bound to another task revision")
        option = chain["options"][chain["cursor"]]
        invocation = prepared_context.get("invocation", p["invocation"])
        if invocation["mode"] == "native":
            require(isinstance(invocation.get("arguments"), dict) and bool(invocation.get("tool")), "LAUNCH_PLAN_INVALID", "Native tool and arguments required")
        require(p.get("requested_model") == option["entry"]["model"] and p.get("requested_effort") == option["entry"].get("effort"), "LAUNCH_PLAN_INVALID", "Requested model/effort must match approved option")
        prior = self._require_attempt_budget(scope, task, chain)
        require(sum(a["option_id"] == option["option_id"] for a in prior) < chain["max_attempts_per_candidate"], "RETRY_EXHAUSTED", "Candidate attempt budget exhausted")
        if prior or chain.get("retry_from_chain_id"):
            current_chain_id = task.get("current_chain_id")
            require(chain["chain_id"] == current_chain_id or (
                        chain.get("retry_from_chain_id") and chain["retry_from_chain_id"] == current_chain_id
                        and task.get("retry_from_attempt_id") == task.get("current_attempt_id")
                        and (task.get("retry_effort_to") or task.get("retry_escalated_to")
                             or task.get("reopen_completed_local"))
                    ), "STATE_CONFLICT", "Retry must follow the current approved chain")
        attempt_id = prepared_context["attempt_id"]
        current = self._eligibility(scope, task, chain, option, attempt_id, invocation)
        active = [a for _, a in self.store.all("attempt") if stages.attempt_open(a)]
        require(not any(a["project_id"] == scope and a["task_id"] == task["task_id"] for a in active), "STATE_CONFLICT", "Task already has an unresolved attempt")
        capacity = current["capacity_by_group"][option["config_group"]]["available_for_admission"]
        has_queued_waiters = any(a["state"] == "QUEUED" for _, a in self._eligible_waiters(option["config_group"]))
        state = "RESERVED" if capacity > 0 and not has_queued_waiters else "QUEUED"
        require(not require_admission or state == "RESERVED", "RESOURCE_CAPACITY_FULL",
                "No immediate capacity for batch dispatch")
        observed = self.harness_observation(option)
        attempt = {"attempt_id": attempt_id, "ticket": str(uuid.uuid4()), "project_id": scope, "task_id": task["task_id"],
            "task_revision": task["task_revision"], "task_brief_digest": task["brief_digest"], "chain_id": chain["chain_id"],
            "option_id": option["option_id"], "config_group": option["config_group"], "option": option,
            "configuration_revision": current["configuration_revision"], "policy_revision": current["policy_revision"],
            "probe_revision": current["probe_revision"], "invocation": invocation,
            "observed_harness_family": observed["family"] if observed else None,
            "workspace": task.get("workspace") or project["workspace"],
            "context_ref": self.store.object_put(scope, prepared_context["content"]),
            "context_transport": prepared_context["context_transport"],
            "context_consumption": "UNVERIFIED",
            "requested_model": p["requested_model"], "requested_effort": p["requested_effort"],
            "state": state, "epoch": project["epoch"], "created_at": time.time()}
        if "run_id" in task:
            attempt["run_id"] = task["run_id"]
        if invocation["mode"] == "cli":
            attempt["max_execution_wall_seconds"] = execution_wall_limit(task) or DEFAULT_CLI_WALL_SECONDS
            if protocol_id := match_terminal_protocol(observed, invocation["argv"]):
                attempt["terminal_protocol"] = protocol_id
        attempt["plan_digest"] = digest(attempt)
        result = self.store.put(scope, "attempt", attempt_id, attempt, None)
        task.pop("retry_effort_to", None)
        task.update(state="ACTIVE", current_attempt_id=attempt_id, current_chain_id=chain["chain_id"])
        self.save(scope, "task", task["task_id"], task)
        return result

    def _eligible_waiters(self, group):
        waiting = []
        for scope, attempt in self.store.all("attempt"):
            if (attempt["config_group"] != group or attempt["state"] not in {"QUEUED", "RESERVED"}
                    or attempt.get("auxiliary")):
                continue
            task = self.task(scope, attempt["task_id"])
            try:
                chain = self.store.get(scope, "chain", attempt["chain_id"])
                self._eligibility(scope, task, chain, attempt["option"], attempt["attempt_id"], attempt["invocation"])
            except ValueError as exc:
                if not hasattr(exc, "code"):
                    raise
                continue
            waiting.append((scope, attempt))
        return sorted(waiting, key=lambda item: item[1]["created_at"])

    def _admission_window(self, group):
        waiters = self._eligible_waiters(group)
        if not waiters:
            return waiters, set()
        group_info = self.resource_status["snapshot"]["groups"][group]
        limit = group_info.get("effective_cap", group_info["maxConcurrent"])
        active = sum(a["config_group"] == group and a["state"] != "RESERVED" and intent.uses_semaphore_slot(a)
                     for _, a in self.store.all("attempt"))
        return waiters, {a["attempt_id"] for _, a in waiters[:max(0, limit - active)]}

    def subagent_begin(self, scope, p, caller):
        require(self.attempt(scope, p["attempt_id"])["invocation"]["mode"] == "native", "LAUNCH_PLAN_INVALID", "Use subagent.start for delegated CLI execution")
        return self._begin_attempt(scope, p, caller)

    def _begin_attempt(self, scope, p, caller):
        from .context import context_budget, context_dependencies
        attempt = self.attempt(scope, p["attempt_id"])
        self.current(attempt, p)
        require(attempt["state"] in {"RESERVED", "QUEUED"}, "STATE_CONFLICT", "Attempt has already begun")
        require(p.get("ticket") == attempt["ticket"] and p.get("plan_digest") == attempt["plan_digest"], "LAUNCH_PLAN_INVALID", "Ticket/plan mismatch")
        task = self.task(scope, attempt["task_id"])
        require(attempt["task_revision"] == task["task_revision"] and task.get("current_attempt_id") == attempt["attempt_id"],
                "EVIDENCE_STALE", "Attempt is not bound to the current task input")
        require(attempt.get("context_ref"), "CONTEXT_REQUIRED", "Reserve a ticket with a frozen context")
        project = self.project(scope)
        context_bytes = self.store.object_get(scope, attempt["context_ref"])
        require(len(context_bytes) <= context_budget(project), "CONTEXT_BUDGET_EXCEEDED",
                "Frozen task context exceeds the current context budget")
        context = json.loads(context_bytes)
        oracle_inputs = oracle_context_inputs(self.store, scope, task)
        require(context["attempt_id"] == attempt["attempt_id"] and context["task_brief_digest"] == task["brief_digest"]
                and context["authority_epoch"] == project["epoch"]
                and context["dependencies"] == context_dependencies(self.store, scope, task["dependencies"], task)
                and {k: context["inputs"].get(k) for k in ("oracle_id", "oracle_object_ref", "oracle_revision")}
                == {k: oracle_inputs.get(k) for k in ("oracle_id", "oracle_object_ref", "oracle_revision")},
                "EVIDENCE_STALE", "Frozen context no longer matches the task inputs")
        chain = self.store.get(scope, "chain", attempt["chain_id"])
        current = self._eligibility(scope, task, chain, attempt["option"], attempt["attempt_id"], attempt["invocation"])
        waiters, admitted = self._admission_window(attempt["config_group"])
        require(attempt["attempt_id"] in admitted, "SLOT_UNAVAILABLE", "Capacity or earlier eligible request blocks startup")
        for other_scope, other in waiters:
            if other["state"] == "RESERVED" and other["attempt_id"] not in admitted:
                other["state"] = "QUEUED"
                self.save(other_scope, "attempt", other["attempt_id"], other)
        attempt["state"] = "STARTING"
        attempt["began_at"] = time.time()
        attempt["start_configuration_revision"] = current["configuration_revision"]
        attempt["start_policy_revision"] = current["policy_revision"]
        attempt["start_probe_revision"] = current["probe_revision"]
        result = self.save(scope, "attempt", attempt["attempt_id"], attempt)
        self.store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (attempt["attempt_id"], scope, "launch", "PREPARED", canonical({"attempt_id": attempt["attempt_id"]})))
        return result

    def subagent_start(self, scope, p, caller):
        attempt = self.attempt(scope, p["attempt_id"])
        require(attempt["invocation"]["mode"] == "cli", "LAUNCH_PLAN_INVALID", "start requires CLI invocation")
        result = self._begin_attempt(scope, p, caller)
        result["delegated_start"] = True
        return self.save(scope, "attempt", result["attempt_id"], result)

    def subagent_bind(self, scope, p, caller):
        attempt = self.attempt(scope, p["attempt_id"])
        self.current(attempt, p)
        if attempt.get("execution_mode") == "native_lease":
            require(attempt["lease_expires_at"] > time.time(), "STATE_CONFLICT", "Native lease has expired")
        require(attempt["state"] in {"STARTING", "SUSPECT"}, "STATE_CONFLICT", "Attempt is not awaiting binding")
        require(attempt["invocation"]["mode"] != "cli" or caller.identity == "controller-runner", "PERMISSION_REQUIRED", "CLI binding requires a Runner receipt")
        require(bool(p.get("handle")), "INPUT_INVALID", "Actual execution handle required")
        attempt.update(state="RUNNING", handle=p["handle"], observation_source="leader_attested" if caller.role == "leader" else "operator_cli")
        self.store.db.execute("UPDATE outbox SET status='CONFIRMED' WHERE id=?", (attempt["attempt_id"],))
        return self.save(scope, "attempt", attempt["attempt_id"], attempt)

    def subagent_report_start_failure(self, scope, p, caller):
        attempt = self.attempt(scope, p["attempt_id"])
        self.current(attempt, p)
        require(attempt["state"] in {"STARTING", "SUSPECT", "RESERVED"}, "STATE_CONFLICT", "Not in launch window")
        require(attempt["invocation"]["mode"] != "cli" or caller.identity == "controller-runner", "PERMISSION_REQUIRED", "CLI start outcome is observed by Runner")
        failure = p["failure_class"]
        require(failure in RESOURCE_FAILURES, "INPUT_INVALID", "Not a classified invocation failure")
        require(bool(p.get("evidence_ref")), "INPUT_INVALID", "Start failure evidence required")
        ended = p.get("confirmed_not_created") is True
        attempt.update(state="FAILED" if ended else "SUSPECT", failure_class=failure, failure_evidence=p["evidence_ref"], terminal_confirmed=ended)
        if ended:
            task = self.task(scope, attempt["task_id"])
            task["state"] = "BLOCKED"
            self.save(scope, "task", task["task_id"], task)
        else:
            attempt["suspect_diagnostics"] = suspect_diagnostics(attempt)
        return self.save(scope, "attempt", attempt["attempt_id"], attempt)

    def subagent_reconcile_suspect(self, scope, p, caller):
        for field in ("attempt_id", "isolation_attestation", "evidence_ref"):
            require(isinstance(p.get(field), str) and bool(p[field].strip()), "INPUT_INVALID", f"{field} is required")
        require(type(p.get("expected_revision")) is int, "INPUT_INVALID", "expected_revision must be an integer")
        resolution = p.get("resolution")
        require(resolution in ("confirmed_not_started", "confirmed_terminated"), "INPUT_INVALID", "Invalid SUSPECT resolution")
        self.store.object_get(scope, p["evidence_ref"])
        attempt = self.attempt(scope, p["attempt_id"])
        self.current(attempt, p)
        require(attempt["state"] == "SUSPECT", "STATE_CONFLICT", "Attempt is not SUSPECT")

        folder = self.store.root / "spool" / attempt["attempt_id"]
        lock_path = folder / "launch.lock"
        if lock_path.exists():
            with lock_path.open("rb") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise DeliveryError("OPERATION_UNKNOWN", "Attempt launch lock is still active") from exc
        if sys.platform == "darwin" and (folder / macos_runner.INTENT).exists() and (folder / macos_runner.SCOPE).exists():
            try:
                launch_scope = json.loads((folder / macos_runner.SCOPE).read_text())
                current_boot = macos_runner.boot_session()
            except (OSError, ValueError) as exc:
                raise DeliveryError("OPERATION_UNKNOWN", "macOS execution scope evidence is unreadable or invalid") from exc
            if (not isinstance(launch_scope, dict)
                    or not isinstance(launch_scope.get("boot_session"), str)
                    or not launch_scope["boot_session"]):
                raise DeliveryError("OPERATION_UNKNOWN", "macOS execution scope metadata is invalid")
            if launch_scope["boot_session"] == current_boot:
                pid, coalition = launch_scope.get("wrapper_pid"), launch_scope.get("resource_coalition_id")
                require(type(pid) is int and 0 < pid < 2**31 and type(coalition) is int and 0 < coalition < 2**64,
                        "OPERATION_UNKNOWN", "macOS execution scope metadata is invalid")
                try:
                    wrapper_alive = macos_runner._resource_coalition(pid) == coalition
                except OSError as exc:
                    if exc.errno != ESRCH:
                        raise DeliveryError("OPERATION_UNKNOWN", "macOS wrapper coalition state could not be verified") from exc
                    wrapper_alive = False
                require(not wrapper_alive, "OPERATION_UNKNOWN", "Attempt wrapper is still active in its macOS coalition")
                try:
                    started, exited = macos_runner._counts(coalition)
                except OSError as exc:
                    if exc.errno not in {ESRCH, ENOENT}:
                        raise DeliveryError("OPERATION_UNKNOWN", "macOS coalition usage state could not be verified") from exc
                else:
                    require(started == exited, "OPERATION_UNKNOWN",
                            "Attempt descendants are still active in its macOS coalition")

        not_started = resolution == "confirmed_not_started"
        if attempt.get("auxiliary"):
            attempt.update(not_started=not_started, exit_evidence=p["evidence_ref"],
                           suspect_resolution={"resolution": resolution, "isolation_attestation": p["isolation_attestation"],
                                               "evidence_ref": p["evidence_ref"], "resolved_by": caller.identity})
            cancelled = attempt.get("cancel_requested") is True
            return harness_dispatch.finish(self, scope, attempt, status="CANCELLED" if cancelled else "FAILED",
                error=None if cancelled else "Runner execution reconciled by operator",
                failure_class="CANCELLED" if cancelled else "EXECUTION_FAILED")
        attempt.update(state="FAILED" if not_started else "LOST", terminal_confirmed=True, exit_evidence=p["evidence_ref"],
                       suspect_resolution={"resolution": resolution, "isolation_attestation": p["isolation_attestation"],
                                           "evidence_ref": p["evidence_ref"], "resolved_by": caller.identity})
        if not_started:
            attempt["not_started"] = True
        attempt.pop("suspect_diagnostics", None)
        task = self.task(scope, attempt["task_id"])
        if task.get("current_attempt_id") == attempt["attempt_id"] and task["state"] in {"ACTIVE", "OUTPUT_READY"}:
            for field in ("output_manifest_ref", "required_object_refs", "verified_git_commits", "rules_snapshot_ref"):
                task.pop(field, None)
            task["state"] = "BLOCKED"
            self.save(scope, "task", task["task_id"], task)
        result = self.save(scope, "attempt", attempt["attempt_id"], attempt)
        self.store.event(scope, "subagent.suspect_resolved", {
            "attempt_id": attempt["attempt_id"], "resolution": resolution, "evidence_ref": p["evidence_ref"],
            **correlation(scope, p, record=attempt, store=self.store),
        })
        self._finish_cancel(scope)
        return result

    def subagent_cancel(self, scope, p, caller, *, run_cancellation=False):
        attempt = self.attempt(scope, p["attempt_id"])
        self.current(attempt, p)
        require(run_cancellation or attempt.get("execution_mode") != "native_lease", "STATE_CONFLICT",
                'Cancel native leases through lease.release with outcome="CANCELLED"')
        require(stages.attempt_open(attempt), "STATE_CONFLICT", "Attempt is terminal")
        if attempt["state"] in {"QUEUED", "RESERVED"}:
            attempt.update(state="CANCELLED", terminal_confirmed=True)
            if attempt.get("auxiliary"):
                return harness_dispatch.finish(self, scope, attempt, status="CANCELLED")
            task = self.task(scope, attempt["task_id"])
            task["state"] = "READY"
            self.save(scope, "task", task["task_id"], task)
        else:
            attempt.update(state="CANCEL_REQUESTED", cancel_requested=True)
        return self.save(scope, "attempt", attempt["attempt_id"], attempt)

    def subagent_waiting(self, scope, p, caller):
        attempt = self.attempt(scope, p["attempt_id"])
        task = self.task(scope, attempt["task_id"])
        require((not caller.delegated and caller.role in {"operator", "leader"})
                or (caller.task_id == task["task_id"] and caller.role == task["role"]),
                "PERMISSION_REQUIRED", "Worker can report waiting only for its own task")
        self.current(attempt, p)
        require(task.get("current_attempt_id") == attempt["attempt_id"], "EVIDENCE_STALE", "Attempt is no longer current")
        require(attempt["state"] in {"RUNNING", "WAITING_INPUT"}, "STATE_CONFLICT", "Attempt cannot wait")
        reason, unblock = p.get("reason"), p.get("unblock_condition")
        require(isinstance(reason, str) and reason in _INPUT_WAIT_REASONS and isinstance(unblock, str) and bool(unblock.strip()),
                "INPUT_INVALID", "An auth, approval or clarification wait requires a concrete unblock condition")
        attempt.pop("input_resume", None)
        attempt.update(state="WAITING_INPUT", wait_reason=reason, wait_request_ref=p["request_ref"],
                       unblock_condition=unblock, wait_reported_by=caller.identity)
        return self.save(scope, "attempt", attempt["attempt_id"], attempt)

    def subagent_resume(self, scope, p, caller, *, host_event):
        attempt = self.attempt(scope, p["attempt_id"])
        self.current(attempt, p)
        task = self.task(scope, attempt["task_id"])
        require(task.get("current_attempt_id") == attempt["attempt_id"], "EVIDENCE_STALE", "Attempt is no longer current")
        require(attempt["state"] == "WAITING_INPUT", "STATE_CONFLICT", "The attempt has no pending input request")
        reference = attempt.get("wait_request_ref")
        require(reference and p.get("wait_request_ref") == reference and p.get("handle") == attempt["handle"],
                "EVIDENCE_STALE", "Resume must identify the current wait request and native handle")
        binding = {"project_id": scope, "attempt_id": attempt["attempt_id"], "authority_epoch": attempt["epoch"],
                   "handle": attempt["handle"], "request_ref": reference}
        require(isinstance(host_event, dict) and all(host_event.get(key) == value for key, value in binding.items())
                and type(host_event.get("authority_epoch")) is int
                and host_event.get("event") in ("input_accepted", "resumed")
                and isinstance(host_event.get("event_id"), str) and bool(host_event["event_id"].strip()),
                "EVIDENCE_STALE", "Host event must identify confirmed input or resumption for this wait and handle")
        attempt.update(state="RUNNING", input_resume={"host_event_ref": p["host_event_ref"], "recorded_by": caller.identity,
            "observation_source": "leader_attested" if caller.role == "leader" else "operator_cli"})
        return self.save(scope, "attempt", attempt["attempt_id"], attempt)

    def subagent_confirm_exit(self, scope, p, caller):
        attempt = self.attempt(scope, p["attempt_id"])
        self.current(attempt, p)
        require(attempt.get("execution_mode") != "native_lease", "STATE_CONFLICT",
                "Finalize native leases through lease.release")
        require(stages.attempt_active(attempt), "STATE_CONFLICT", "Attempt is not active")
        require(attempt["invocation"]["mode"] != "cli" or caller.identity == "controller-runner", "PERMISSION_REQUIRED", "CLI termination is confirmed by the Runner receipt")
        require(bool(p.get("evidence_ref")), "INPUT_INVALID", "Termination evidence required")
        task = self.task(scope, attempt["task_id"])
        cancelled = attempt["state"] == "CANCEL_REQUESTED" or attempt.get("cancel_requested") is True
        if p.get("receipt_missing") is True:
            require(caller.identity == "controller-runner" and attempt["invocation"]["mode"] == "cli",
                    "PERMISSION_REQUIRED", "Only the Runner can attest termination without an exit receipt")
            failure = p.get("failure_class")
            require("exit_code" not in p and failure in (None, "EXECUTION_TIMEOUT"), "INPUT_INVALID",
                    "Missing receipt evidence cannot report an exit code or unverified failure class")
            succeeded = False
            state = "FAILED" if failure else "LOST"
            for field in ("exit_code", "result_ref", "result_error", "failure_class"):
                attempt.pop(field, None)
            if cancelled or failure:
                attempt["failure_class"] = "CANCELLED" if cancelled else failure
            for field in ("output_manifest_ref", "required_object_refs", "verified_git_commits", "rules_snapshot_ref"):
                task.pop(field, None)
        else:
            succeeded = p["exit_code"] == 0 and task["state"] == "OUTPUT_READY" and bool(attempt.get("result_ref"))
            state = "SUCCEEDED" if succeeded else "FAILED"
            attempt.update(exit_code=p["exit_code"], failure_class=p.get("failure_class", "EXECUTION_FAILED"))
        if caller.identity == "controller-runner":
            if isinstance(p.get("error"), str) and p["error"].strip():
                attempt["error"] = p["error"].strip()[:1200]
            if isinstance(p.get("diagnostic_ref"), str) and len(p["diagnostic_ref"]) == 64:
                attempt["diagnostic_ref"] = p["diagnostic_ref"]
        attempt.update(state="CANCELLED" if cancelled else state, terminal_confirmed=True, exit_evidence=p["evidence_ref"])
        if p.get("not_started") is True or p.get("failure_class") == "CANCELLED_BEFORE_START":
            attempt["not_started"] = True
        elif attempt.get("began_at"):
            attempt["ended_at"] = time.time()
        attempt.pop("suspect_diagnostics", None)
        if not succeeded or cancelled:
            task["state"] = "BLOCKED"
            self.save(scope, "task", task["task_id"], task)
        result = self.save(scope, "attempt", attempt["attempt_id"], attempt)
        self._finish_cancel(scope)
        return result

    def subagent_next_fallback(self, scope, p, caller):
        old = self.attempt(scope, p["attempt_id"])
        self.current(old, p)
        require(old["state"] == "FAILED" and old.get("terminal_confirmed") is True, "OPERATION_UNKNOWN", "Previous execution must be confirmed ended")
        require(old.get("failure_class") in RESOURCE_FAILURES, "FALLBACK_NOT_ALLOWED", "Business failure does not permit resource fallback")
        task = self.task(scope, old["task_id"])
        require(task.get("current_attempt_id") == old["attempt_id"] and task["state"] == "BLOCKED", "STATE_CONFLICT", "Failure is no longer the current task attempt")
        chain = self.store.get(scope, "chain", old["chain_id"])
        require(chain["options"][chain["cursor"]]["option_id"] == old["option_id"], "STATE_CONFLICT", "Fallback already advanced")
        self._require_attempt_budget(scope, task, chain)
        index = chain["cursor"] + 1
        require(index < len(chain["options"]), "RETRY_EXHAUSTED", "Approved fallback chain exhausted")
        option = chain["options"][index]
        self._eligibility(scope, task, chain, option, str(uuid.uuid4()), old["invocation"])
        if option["config_group"] != old["config_group"]:
            require(chain["allow_cross_group"], "PERMISSION_REQUIRED", "Cross-group fallback is not authorized")
        chain["cursor"] = index
        task["state"] = "READY"
        self.save(scope, "task", task["task_id"], task)
        return self.save(scope, "chain", chain["chain_id"], chain)

    @staticmethod
    def _result_execution_ended(p, caller):
        return p.get("execution_ended") is True and caller.role in {"operator", "leader"} and not caller.delegated

    def _require_result_attempt(self, scope, p, caller, task, attempt):
        require((not caller.delegated and caller.role in {"operator", "leader"}) or caller.task_id == task["task_id"], "PERMISSION_REQUIRED", "Worker is bound to another task")
        _require_revision("task_revision", p.get("expected_revision"), task["task_revision"], "Task input changed")
        if attempt.get("execution_mode") == "native_lease":
            require(attempt["lease_expires_at"] > time.time(), "STATE_CONFLICT", "Native lease has expired")
        require(attempt["state"] in {"RUNNING", "WAITING_INPUT"} or (attempt["state"] == "SUSPECT" and caller.identity == "controller-runner" and not attempt.get("cancel_requested")), "STATE_CONFLICT", "Attempt is not accepting output")
        require(attempt["invocation"]["mode"] != "cli" or not p.get("execution_ended") or caller.identity == "controller-runner",
                "PERMISSION_REQUIRED", "CLI termination is confirmed by the Runner receipt")
        require(not task.get("pending_change_id") and attempt["task_revision"] == task["task_revision"]
                and task.get("current_attempt_id") == attempt["attempt_id"],
                "EVIDENCE_STALE", "Result does not match the active task input")
        self.require_task_baseline(scope, task)

    @staticmethod
    def _result_matches_attempt(project, task, attempt, p, manifest):
        return (p.get("exit_code") in (None, 0) and manifest["project_id"] == project["project_id"]
                and manifest["task_id"] == task["task_id"] and manifest["attempt_id"] == attempt["attempt_id"]
                and manifest["task_revision"] == task["task_revision"] and manifest["task_brief_digest"] == task["brief_digest"]
                and manifest["authority_epoch"] == project["epoch"])

    def task_submit_result(self, scope, p, caller, *, resolved_outputs=None, output_error=None):
        attempt = self.attempt(scope, p["attempt_id"])
        task = self.task(scope, attempt["task_id"])
        self._require_result_attempt(scope, p, caller, task, attempt)
        manifest = p["manifest"]
        if not isinstance(manifest, dict):
            manifest = {"invalid_manifest": manifest}
        valid = RESULT.is_valid(manifest) and self._result_matches_attempt(self.project(scope), task, attempt, p, manifest)
        outputs = resolved_outputs if resolved_outputs is not None else manifest.get("outputs", [])
        valid = valid and output_error is None
        if not isinstance(outputs, list):
            valid = False
            outputs = []
        elif resolved_outputs is None:
            outputs = [{"kind": item.get("kind"), "ref": item.get("ref")} if isinstance(item, dict) else item for item in outputs]
        for output in outputs:
            if isinstance(output, dict) and output.get("kind") == "object":
                try:
                    self.store.object_get(scope, output.get("ref", ""))
                except DeliveryError:
                    valid = False
            else:
                valid = False  # Git/remote objects require a trusted adapter before adoption.
        attempt["result_ref"] = self.store.object_put(scope, canonical(manifest))
        ended = self._result_execution_ended(p, caller)
        attempt.update(state=("SUCCEEDED" if valid else "FAILED") if ended else "RUNNING", terminal_confirmed=ended, exit_code=p.get("exit_code"))
        if ended and attempt.get("began_at"):
            attempt["ended_at"] = time.time()
        task["state"] = "OUTPUT_READY" if valid else "BLOCKED"
        task.pop("rules_snapshot_ref", None)
        if valid:
            verified_commits = [item["commit"] for item in outputs if item.get("source_kind") == "git_commit"]
            task["output_manifest_ref"] = self.store.object_put(scope, canonical({"outputs": outputs, "summary": manifest.get("summary", "")}))
            task["required_object_refs"] = list(dict.fromkeys(ref for item in outputs for ref in [item["ref"], *item.get("required_object_refs", [])]))
            task["verified_git_commits"] = verified_commits
            task["rules_snapshot_ref"] = capture_rules_ref(self.store, scope, task, attempt)
            attempt["verified_git_commits"] = verified_commits
        if not valid:
            for field in ("output_manifest_ref", "required_object_refs", "verified_git_commits"):
                task.pop(field, None)
            attempt.pop("verified_git_commits", None)
            attempt["failure_class"] = "RESULT_INVALID"
            if output_error:
                attempt["result_error"] = output_error
        self.save(scope, "attempt", attempt["attempt_id"], attempt)
        return self.save(scope, "task", task["task_id"], task)

    def task_retry(self, scope, p, caller, *, prepared=None):
        if "escalate_effort" in p and not isinstance(p["escalate_effort"], bool):
            raise DeliveryError("INPUT_INVALID", "escalate_effort must be a boolean",
                                details={"field_path": "/escalate_effort"})
        if "effort" in p:
            effort = p["effort"]
            if not isinstance(effort, str) or effort not in _RETRY_EFFORTS:
                raise DeliveryError("INPUT_INVALID", "Use one of the allowed retry effort values",
                                    details={"field_path": "/effort", "allowed_values": list(_RETRY_EFFORTS)})
            if p.get("escalate_effort") is True:
                raise DeliveryError("INPUT_INVALID", "effort and escalate_effort=true are mutually exclusive",
                                    details={"field_path": "/effort"})
        task = self.task(scope, p["task_id"])
        self.current(task, p)
        role_kind = (task["role"], task["kind"])
        local_develop = role_kind == ("develop", "change") and task.get("deliver_to") == "local"
        require(bool(task.get("current_attempt_id")), "STATE_CONFLICT", "No previous attempt to retry")
        attempt = self.attempt(scope, task["current_attempt_id"])
        attempt_id = attempt["attempt_id"]
        fresh_workspace = p.get("fresh_workspace", False)
        failed_task_states = {"BLOCKED", "FAILED", "LOST"} if fresh_workspace else {"BLOCKED"}
        if fresh_workspace:
            reopening = p.get("reopen_completed_local") is True and task["state"] == "DONE"
            require((reopening or task["state"] in failed_task_states) and not task.get("pending_change_id")
                    and not any(a["task_id"] == task["task_id"] and stages.attempt_open(a)
                                for a in self.store.find(scope, "attempt")),
                    "STATE_CONFLICT", "Fresh workspace recovery requires a failed task with no open attempt or pending change")
        successful_output = task["state"] == "OUTPUT_READY" and attempt["state"] == "SUCCEEDED"
        receipts = [row for row in self.store.find(scope, local_verification.KIND)
                    if row.get("test_attempt_id") == attempt_id
                    or attempt_id in (row.get("develop_attempt_ids") or [row.get("develop_attempt_id")])]
        failed_verification = (receipts[-1]["verification_id"]
                               if successful_output and receipts and all(row["status"] == "FAILED" for row in receipts)
                               else None)
        prior_pass = None
        if local_develop and task["state"] == "DONE" and task.get("completion_tier") == "local":
            current_run = stages.run_id(self.project(scope))
            prior_pass = local_verification.latest_passed_verification(
                row for row in receipts if stages.run_id(row) == current_run)
        reopen = p.get("reopen_completed_local", False)
        if reopen and local_develop and failed_verification:
            reopen = False
        elif "reopen_completed_local" not in p and prior_pass:
            review = local_verification.latest_matching_visual_review(prior_pass, self.store.find(scope, "visual_review"))
            reopen = review is not None and review["verdict"] == "NEEDS_POLISH"
        if reopen:
            open_task_ids = {a["task_id"] for a in self.store.find(scope, "attempt") if stages.attempt_open(a)}
            require(role_kind in {("develop", "change"), ("test", "verification")}
                    and task.get("deliver_to") == "local"
                    and task["state"] == "DONE" and task.get("completion_tier") == "local"
                    and not task.get("pending_change_id") and not task.get("policy_revalidation")
                    and task["task_id"] not in open_task_ids,
                    "STATE_CONFLICT", "Reopening requires a completed local Develop change or Test verification "
                    "with no open attempt, pending change, or policy revalidation")
        require(attempt.get("terminal_confirmed") is True, "STATE_CONFLICT" if reopen else "OPERATION_UNKNOWN",
                "Previous execution remains unresolved")
        unfrozen_analysis = (successful_output and task["kind"] == "analysis"
                             and not any(row["author_attempt_id"] == attempt_id and intent.oracle_bindable(row)
                                         for row in self.store.find(scope, "oracle")))
        missing_git_output = (successful_output and task["kind"] in {"change", "verification"}
                              and bool(task.get("worktree_base_commit")) and not task.get("verified_git_commits"))
        reason = p.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise DeliveryError("INPUT_INVALID", "Retry reason must be a nonempty string", details={
                "field_path": "/reason",
                "recoverable_action": "Supply a nonempty string reason explaining why the task is being retried.",
            })
        retry_verification_id = failed_verification
        reverify = []
        if reopen:
            retry_verification_id = prior_pass["verification_id"] if prior_pass else task.get("local_verification_id")
            for field in _LOCAL_COMPLETION_FIELDS:
                task.pop(field, None)
            if role_kind == ("test", "verification"):
                # Keep the Develop outputs, but reverify completions backed by the superseded Test attempt.
                prior_receipts = {row["verification_id"] for row in receipts
                                  if row.get("test_attempt_id") == attempt_id and row["status"] == "PASSED"}
                project = self.project(scope)
                target_head = (intent._target_branch_head(project["workspace"], project["target_branch"],
                                                          fallback_to_head=True) if fresh_workspace else None)
                for peer in self.store.find(scope, "task"):
                    if ((peer["role"], peer["kind"]) == ("develop", "change")
                            and peer.get("deliver_to") == "local"
                            and peer["state"] == "DONE" and peer.get("completion_tier") == "local"
                            and peer.get("local_verification_id") in prior_receipts
                            and not peer.get("pending_change_id") and not peer.get("policy_revalidation")
                            and peer["task_id"] not in open_task_ids):
                        if target_head and local_verification._commits_integrated_into_base(
                            Path(project["workspace"]), peer.get("verified_git_commits"), target_head,
                            task_base=local_verification.resolve_task_output_base(peer, store=self.store, scope=scope),
                        ):
                            continue
                        for field in (*_LOCAL_COMPLETION_FIELDS, "integrated_into_base_commit"):
                            peer.pop(field, None)
                        peer["state"] = "OUTPUT_READY"
                        self.save(scope, "task", peer["task_id"], peer)
                        reverify.append(peer["task_id"])
        else:
            output_retry = failed_verification or missing_git_output or unfrozen_analysis
            require(attempt["state"] in {"FAILED", "CANCELLED", "LOST"} or output_retry,
                    "STATE_CONFLICT", "Previous attempt has no retryable outcome")
            require((task["state"] in failed_task_states or (task["state"] == "READY" and attempt["state"] == "CANCELLED")
                     or output_retry),
                    "STATE_CONFLICT", "Retry requires a retryable task and disposition")
            require(output_retry
                    or attempt.get("failure_class") in {"RESULT_INVALID", "EXECUTION_FAILED", "EXECUTION_TIMEOUT", "PERMISSION_BLOCKED"}
                    or attempt["state"] in {"CANCELLED", "LOST"}
                    or attempt.get("suspect_resolution", {}).get("resolution") == "confirmed_not_started",
                    "FALLBACK_NOT_ALLOWED", "Resource failures follow the approved fallback protocol")
            chain = self.store.get(scope, "chain", task["current_chain_id"])
            prior = self._require_attempt_budget(scope, task, chain)
            require(sum(a["option_id"] == attempt["option_id"] for a in prior) < chain["max_attempts_per_candidate"],
                    "RETRY_EXHAUSTED", "Candidate retry budget exhausted")
        for field in (*_LOCAL_OUTPUT_FIELDS, "retry_effort_to", *local_verification.RETRY_MARKERS):
            task.pop(field, None)
        if retry_verification_id:
            task["retry_local_verification_id"] = retry_verification_id
            task["retry_from_attempt_id"] = attempt["attempt_id"]
        elif not reopen and attempt.get("not_started") is True and task.get("retry_local_verification_id"):
            task["retry_from_attempt_id"] = attempt["attempt_id"]  # Preserve failed verification while aligning attempt id.
        else:
            task.pop("retry_local_verification_id", None)
            task["retry_from_attempt_id"] = attempt["attempt_id"]
        task.update(state="READY", retry_reason=reason.strip())
        task.pop("resume_conversation_id", None)
        event = {}
        if fresh_workspace:
            _reset_task_workspace(task)
            event["fresh_workspace_reset"] = True
        elif prepared is not None:
            conversation_id, task_revision, attempt_revision, epoch, workspace = prepared
            project = self.project(scope)
            if (task["revision"] == task_revision and attempt["revision"] == attempt_revision
                    and project["epoch"] == epoch and project["workspace"] == workspace):
                task["resume_conversation_id"] = conversation_id
        if reopen:
            task["reopen_completed_local"] = True
            event["reopen_completed_local"] = True
            if reverify:
                event["reverify_develop_task_ids"] = [identifier(tid) for tid in reverify]
        if "effort" in p or p.get("escalate_effort"):
            policy = task.get("resource_policy", {})
            constraints = policy.get("constraints") or {}
            previous = constraints.get("effort")
            if isinstance(previous, list) and len(previous) == 1:
                previous = previous[0]
            if not isinstance(previous, str) or not previous:
                previous = attempt.get("requested_effort")
            if "effort" in p:
                next_effort = p["effort"]
                task["retry_effort_to"] = next_effort
                event.update(retry_effort_from=previous, retry_effort_to=next_effort)
            else:
                if previous == "max":
                    next_effort = previous
                elif previous in _EFFORT_LADDER:
                    next_effort = _EFFORT_LADDER[min(_EFFORT_LADDER.index(previous) + 1, len(_EFFORT_LADDER) - 1)]
                else:
                    next_effort = "high"
                task.update(retry_escalated_from=previous, retry_escalated_to=next_effort)
                event.update(escalated_from=previous, escalated_to=next_effort)
            reviewed_digest = intent.oracle_input_digest(task)
            task["resource_policy"] = {**policy, "constraints": {**constraints, "effort": next_effort}}
            # Keep the frozen Oracle covering exactly the task inputs that differ only by this effort override.
            task["effort_oracle_binding"] = {"reviewed": reviewed_digest, "current": changes.oracle_input_digest(task)}
        if event:
            self.store.event(scope, "task.retried", {
                "task_id": identifier(task["task_id"]), "attempt_id": identifier(attempt["attempt_id"]),
                "request_id": identifier(p["request_id"]), **event,
            })
        return self.save(scope, "task", task["task_id"], task)

    def _prepare_retry_conversation(self, scope, payload):
        task = self.task(scope, payload["task_id"])
        expected = payload.get("expected_revision")
        if type(expected) is not int or task["revision"] != expected or not task.get("current_attempt_id"):
            return None
        attempt = self.attempt(scope, task["current_attempt_id"])
        adapter = attempt["invocation"].get("adapter")
        if (attempt.get("terminal_confirmed") is not True
                or adapter not in _PROGRESS_ADAPTERS or not task.get("worktree_base_commit")
                or not task.get("workspace") or task["workspace"] != attempt.get("workspace")
                or task["task_revision"] != attempt["task_revision"]):
            return None
        progress = _attempt_live_progress(self.store.root, attempt["attempt_id"]) or {}
        conversation_id = progress.get("conversation_id")
        if not conversation_id or len(conversation_id) < 2 or progress.get("adapter") != adapter:
            return None
        project = self.project(scope)
        try:
            validate_workspace(project, task, allow_advanced=True)
        except (DeliveryError, OSError):
            return None  # Progress is optional, and a missing or moved checkout cannot be resumed.
        return conversation_id, task["revision"], attempt["revision"], project["epoch"], project["workspace"]

    def task_complete(self, scope, p, caller, *, completed_local=False):
        task = self.task(scope, p["task_id"])
        self.current(task, p)
        require(task["kind"] in {"analysis", "document"}, "DEPENDENCY_UNSATISFIED", "This task kind requires independent execution/integration evidence")
        require(task["state"] == "OUTPUT_READY" and bool(p.get("review_ref")), "DEPENDENCY_UNSATISFIED", "Reviewed output required")
        deps = [self.task(scope, dep) for dep in task["dependencies"]]
        require(all(dependency_satisfied(dep, task) for dep in deps),
                "DEPENDENCY_UNSATISFIED", "Task dependencies have not completed at the required tier")
        self.store.object_get(scope, p["review_ref"])
        require(not any(a["task_id"] == task["task_id"] and stages.attempt_active(a) for a in self.store.find(scope, "attempt")), "OPERATION_UNKNOWN", "Execution remains active")
        task.update(state="DONE", completion_review_ref=p["review_ref"], verified_output_ref=task["output_manifest_ref"])
        for field in local_verification.RETRY_MARKERS:
            task.pop(field, None)
        if completed_local or task.get("deliver_to") == "local" or any(dep.get("completion_tier") == "local" for dep in deps):
            task.update(completion_tier="local", delivery_outcome="completed_local")
        result = self.save(scope, "task", task["task_id"], task)
        unlock_ready_tasks(self.store, scope)
        return result

    def verification_local(self, scope, p, caller, *, prepared):
        return local_verification.persist(self, scope, prepared)

    def candidate_freeze_local(self, scope, p, caller):
        key = p["candidate_id"]
        require(key == key.strip() and "\0" not in key, "INPUT_INVALID", "Use a trimmed non-blank candidate_id")
        bundle_sha = p.get("bundle_sha256")
        require(bundle_sha is None or re.fullmatch(r"[0-9a-fA-F]{64}", bundle_sha),
                "INPUT_INVALID", "bundle_sha256 must be a 64-character hexadecimal digest")
        if "verification_id" in p:
            verification = local_verification._find(self.store, scope, local_verification.KIND, p["verification_id"])
        else:
            verification = local_verification.latest_passed_verification(self.store.find(scope, local_verification.KIND))
        project = self.project(scope)
        tasks = [task for task in self.store.find(scope, "task") if task["state"] not in {"SUPERSEDED", "CANCELLED"}]
        require(verification and verification["status"] == "PASSED" and tasks
                and all(task["state"] == "DONE" and task.get("completion_tier") == "local" for task in tasks),
                "CANDIDATE_PHASE_INCOMPLETE", "A passed local verification and local completion of all active tasks are required")
        covered, reason = local_verification.verification_covers_active_tasks(
            verification, project, tasks, store=self.store
        )
        require(covered, "CANDIDATE_PHASE_INCOMPLETE", reason)
        independent_required = (project.get("policy") or {}).get("require_independent_visual_review") is True
        if independent_required or intent.visual_review_required(verification, project, tasks, self.store.find(scope, "oracle")):
            active_run = stages.run_id(project)
            require(stages.run_id(verification) == active_run, "EVIDENCE_STALE",
                    "Visual evidence must belong to the active run")
            reviews = [row for row in self.store.find(scope, "visual_review") if row["run_id"] == active_run]
            latest = local_verification.latest_matching_visual_review(verification, reviews)
            if latest is None:
                binding = local_verification.visual_review_binding(verification)
                older_ids = set()
                for row in self.store.find(scope, local_verification.KIND):
                    if row["verification_id"] == binding["verification_id"]:
                        break
                    older_ids.add(row["verification_id"])
                require(not any(row["verdict"] == "PASS" and (
                    row["verification_id"] in older_ids
                    or row["combined_tree"] != binding["combined_tree"]
                    or row["screenshot_digests"] != binding["screenshot_digests"]
                ) for row in reviews), "EVIDENCE_STALE", "Visual approval belongs to other verification evidence")
            require(latest and latest["verdict"] == "PASS", "CANDIDATE_PHASE_INCOMPLETE",
                    "Record a passing visual review for this verification before freezing")
            require(visual_review.approved(latest, independent_required=independent_required),
                    "CANDIDATE_PHASE_INCOMPLETE", "A passing managed read-only visual review is required")
            local_verification.resolve_screenshots(self.store, scope, verification)
        result = self.store.put(scope, "local_candidate", key, {
            "candidate_id": key, "run_id": stages.run_id(project),
            "verification_id": verification["verification_id"], "combined_tree": verification["combined_tree"],
            "oracle_id": verification.get("oracle_id"), "test_commit": verification["test_commit"],
            "develop_commits": local_verification.develop_commits(verification),
            "bundle_sha256": bundle_sha, "notes": p.get("notes"), "created_at": time.time(),
        }, None)
        self.store.event(scope, "candidate.frozen_local", {
            "candidate_id": identifier(key), "verification_id": verification["verification_id"],
            "run_id": result["run_id"], "created_at": result["created_at"],
        })
        return result

    def _oracle_target_tasks(self, scope, ids, effective_specs_digest):
        if not (isinstance(ids, list) and all(isinstance(key, str) and key.strip() for key in ids)):
            raise DeliveryError(
                "INPUT_INVALID",
                "Oracle target_task_ids must contain nonempty task IDs",
                details={"field_path": "/target_task_ids"},
            )
        tasks = [self.task(scope, key) for key in dict.fromkeys(ids)]
        for task in tasks:
            require(not task.get("pending_change_id"), "STATE_CONFLICT", "An approved change is waiting for this task")
            require(not task.get("policy_revalidation"), "EVIDENCE_STALE", "Renew the task's inputs before binding an Oracle")
            require(task["effective_specs_digest"] == effective_specs_digest, "EVIDENCE_STALE", "Oracle target baseline differs")
        return tasks

    def _bind_oracle_tasks(self, scope, key, tasks):
        for task in tasks:
            if task.get("oracle_ref") != key:
                task["oracle_ref"] = key
                self.save(scope, "task", task["task_id"], task)

    def _new_oracle(self, scope, p):
        from .architect import validate_oracle_design

        locked = validate_oracle_design(p)
        if "intent_decisions" in p:
            normalized_decisions = []
            for idx, entry in enumerate(p["intent_decisions"]):
                if (not isinstance(entry, dict)
                        or set(entry.keys()) != {"topic", "decision", "source"}
                        or not all(isinstance(entry.get(key), str) and entry[key].strip() for key in ("topic", "decision"))
                        or entry.get("source") not in ("user_explicit", "agent_default")):
                    raise DeliveryError("INPUT_INVALID", "Each intent decision requires exact keys topic, decision and valid source",
                                        details={"field_path": f"/intent_decisions/{idx}"})
                normalized_decisions.append({
                    "topic": entry["topic"],
                    "decision": entry["decision"],
                    "source": entry["source"],
                })
            locked["intent_decisions"] = normalized_decisions
        if "acceptance_checks" in p:
            for idx, check in enumerate(p["acceptance_checks"]):
                if not isinstance(check, str) or not check.strip():
                    raise DeliveryError("INPUT_INVALID", "Acceptance checks must be non-blank strings",
                                        details={"field_path": f"/acceptance_checks/{idx}"})
            locked["acceptance_checks"] = p["acceptance_checks"]
        task = self.task(scope, p["task_id"])
        if type(p["expected_revision"]) is not int:
            raise DeliveryError("INPUT_INVALID", "expected_revision must be an integer",
                                details={"field_path": "/expected_revision"})
        if p["expected_revision"] != task["task_revision"]:
            raise DeliveryError("STATE_CONFLICT", "Task inputs changed", details={
                "revision_field": "task_revision", "expected_revision": p["expected_revision"],
                "actual_revision": task["task_revision"], "current_revision": task["task_revision"],
                "recoverable_action": "Read task.get or project.brief and retry with the current task_revision.",
            })
        tasks = self._oracle_target_tasks(scope, [task["task_id"], *p.get("target_task_ids", [])], task["effective_specs_digest"])
        author = self.attempt(scope, p["author_attempt_id"])
        author_task = self.task(scope, author["task_id"])
        require(author_task["role"] == "test" and author["state"] == "SUCCEEDED"
                and author_task["task_revision"] == author["task_revision"] and not author_task.get("policy_revalidation"),
                "ORACLE_NOT_READY", "Successful Test author for the current Test input is required")
        require(author_task["effective_specs_digest"] == task["effective_specs_digest"], "EVIDENCE_STALE", "Oracle author baseline differs")
        content_ref = p["content_ref"]
        output_manifest_ref = (author_task.get("output_manifest_ref")
                               if author_task.get("current_attempt_id") == author["attempt_id"] else None)
        result_manifest = json.loads(self.store.object_get(scope, output_manifest_ref or author["result_ref"]))
        outputs = [output for output in result_manifest["outputs"] if isinstance(output, dict)]
        # Only the adopted manifest can attest references produced by Git output resolution.
        if not output_manifest_ref:
            outputs = [{"kind": output.get("kind"), "ref": output.get("ref")} for output in outputs]
        if not any((output.get("kind") == "object" and output.get("ref") == content_ref)
                   or (output.get("source_kind") == "git_commit"
                       and content_ref in (output.get("required_object_refs") or ())) for output in outputs):
            available_refs = {}
            for output in outputs:
                if output.get("kind") == "object" and isinstance(output.get("ref"), str):
                    available_refs[output["ref"]] = None
                for ref in output.get("required_object_refs") or ():
                    if isinstance(ref, str):
                        available_refs[ref] = None
            raise DeliveryError("ORACLE_NOT_READY", "Oracle must be an output of the independent author", details={
                "author_attempt_id": author["attempt_id"], "provided_content_ref": content_ref,
                "available_output_refs": list(available_refs),
                "recoverable_action": "Read output_manifest_ref from task.get and pass one of available_output_refs as content_ref.",
            })
        content = self.store.object_get(scope, content_ref)
        document = {}
        if "document_path" in p:
            path = p["document_path"]
            if (not isinstance(path, str) or not path or path != path.strip() or path.endswith("/")
                    or "\\" in path or any(ord(ch) < 32 for ch in path)):
                raise DeliveryError("INPUT_INVALID", "Oracle document_path must be a relative POSIX file path",
                                    details={"field_path": "/document_path"})
            relative = PurePosixPath(path)
            normalized_path = relative.as_posix()
            if (not relative.parts or relative.is_absolute() or ".." in relative.parts
                    or normalized_path == "." or _machine_path(normalized_path)):
                raise DeliveryError("INPUT_INVALID", "Oracle document_path must be a relative POSIX file path",
                                    details={"field_path": "/document_path"})
            if intent._is_git_commit_receipt(content):
                patch_refs = intent._git_patch_refs(content)
                if not patch_refs or not any(
                    normalized_path == patch_path
                    for ref in patch_refs
                    for patch_path, _ in intent._extract_patch_sections(
                        self.store.object_get(scope, ref).decode("utf-8", errors="replace"), include_empty=True,
                    )
                ):
                    raise DeliveryError("INPUT_INVALID", "Oracle document_path is absent from the commit patch",
                                        details={"field_path": "/document_path"})
            document["oracle_document_path"] = normalized_path
        executor = {"execution_handle_ref": canonical(author["handle"]), "requested_model": author["requested_model"],
                    "requested_effort": author["requested_effort"], "configuration_revision": author["configuration_revision"],
                    "launch_plan_ref": author["plan_digest"], "harness_family": author.get("observed_harness_family")}
        input_digests = {target["task_id"]: intent.oracle_input_digest(target) for target in tasks}
        return {"oracle_id": p["oracle_id"], "task_ids": list(input_digests), "task_input_digests": input_digests,
            "task_revision": task["task_revision"], "task_input_digest": input_digests[task["task_id"]],
            "effective_specs_digest": task["effective_specs_digest"], "profile_revision": task["spec_workflow_profile"]["revision"],
            "author_attempt_id": author["attempt_id"], "executor": executor,
            "oracle_content_ref": p["content_ref"], "oracle_content_sha256": p["content_ref"], **document, **locked,
            "state": "draft", "blocking_reasons": ["LEADER_REVIEW_REQUIRED"], "review": None, "ready_event_id": None}, tasks

    def _record_oracle_review(self, scope, oracle, review_ref, outcome, caller):
        if outcome not in {"accepted", "rejected"}:
            raise DeliveryError(
                "INPUT_INVALID",
                "Use an accepted or rejected Oracle review outcome",
                details={"field_path": "/outcome"},
            )
        self.store.object_get(scope, review_ref)
        key = oracle["oracle_id"]
        decision_id = "oracle-review:" + key
        decision = {"decision_id": decision_id, "reviewer_role": "leader", "outcome": outcome,
                    "oracle_id": key, "evidence_ref": review_ref, "recorded_by": caller.identity}
        prior = self.store.get(scope, "decision", decision_id)["revision"] if oracle["review"] else None
        self.store.put(scope, "decision", decision_id, decision, prior)
        oracle["review"] = {"reviewer_role": "leader", "decision_ref": decision_id,
                            "outcome": outcome, "evidence_ref": review_ref}
        if outcome == "accepted":
            ready = self.store.event(scope, "oracle.ready", {"oracle_id": key, "author_attempt_id": oracle["author_attempt_id"]})
            oracle.update(state="frozen", blocking_reasons=[], ready_event_id=ready)
        else:
            oracle.update(state="rejected", blocking_reasons=["LEADER_REVIEW_REJECTED"], ready_event_id=None)

    def oracle_register(self, scope, p, caller):
        oracle, tasks = self._new_oracle(scope, p)
        self._record_oracle_review(scope, oracle, p["review_ref"], "accepted", caller)
        key = oracle["oracle_id"]
        result = self.store.put(scope, "oracle", key, oracle, None)
        self._bind_oracle_tasks(scope, key, tasks)
        return result

    def oracle_apply_decomposition(self, scope, p, caller):
        task = self.task(scope, p["task_id"])
        project = self.project(scope)
        _require_revision("task_revision", p["expected_revision"], task["task_revision"])
        require((task["role"], task["kind"], task["state"]) == ("test", "analysis", "OUTPUT_READY"),
                "STATE_CONFLICT", "Decomposition requires an output-ready Oracle analysis task")
        require(task.get("current_attempt_id") == p["author_attempt_id"],
                "ORACLE_NOT_READY", "Use the current independent Oracle author attempt")
        require(task["baseline_ref"] == project["baseline_ref"]
                and task["effective_specs_digest"] == project["effective_specs_digest"],
                "EVIDENCE_STALE", "Oracle analysis does not use the current project inputs")
        require(task.get("oracle_ref") in {None, p["oracle_id"]}, "STATE_CONFLICT",
                "Oracle analysis already belongs to another Oracle")
        from .architect import amended_workpacks_document, extract_and_validate_workpacks

        raw_bytes = self.store.object_get(scope, p["content_ref"])
        design_brief = p.get("design_brief")
        workpacks = p.get("workpacks")
        embedded = None
        if workpacks is None:
            try:
                raw_text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise DeliveryError("INPUT_INVALID", "Oracle workpacks must be UTF-8 text") from exc
            workpacks = extract_and_validate_workpacks(raw_text, fallback_design_brief=design_brief)
        else:
            workpacks = extract_and_validate_workpacks(workpacks, fallback_design_brief=design_brief)
            try:
                raw_text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                raw_text = None
            if raw_text is not None:
                try:
                    embedded = extract_and_validate_workpacks(raw_text, fallback_design_brief=design_brief)
                except DeliveryError:
                    embedded = None
            if embedded != workpacks and "amendment_reason" not in p:
                raise DeliveryError(
                    "INPUT_INVALID",
                    "Explicit workpacks differ from content_ref. Supply amendment_reason to freeze a revision.",
                    details={"field_path": "/workpacks"},
                )
        amended = "workpacks" in p and embedded != workpacks
        additions = workpacks["tasks"]
        require(all(new.get("effective_specs_digest", project["effective_specs_digest"])
                    == project["effective_specs_digest"] for new in additions),
                "EVIDENCE_STALE", "Workpacks must use the current project specification snapshot")
        new_ids = [new["task_id"] for new in additions]
        active = [existing for existing in self.store.find(scope, "task")
                  if existing["state"] not in {"SUPERSEDED", "CANCELLED"}]
        local_verification.require_disjoint_owned_paths(Path(project["workspace"]), [*active, *additions],
                                                        added_ids=set(new_ids))
        key = p["oracle_id"]
        oracle_fields = {field: workpacks[field] for field in (
            "intent_decisions", "acceptance_checks", "design_brief", "design_decisions", "verification_plan",
            "requirement_coverage",
        ) if field in workpacks}
        oracle = self.oracle_register(scope, p | oracle_fields, caller)
        if amended:
            original = embedded or {}
            before = {row["task_id"]: row for row in original.get("tasks", [])}
            after = {row["task_id"]: row for row in additions}
            summary = {
                "changed_fields": sorted(field for field in original.keys() | workpacks.keys()
                                         if original.get(field) != workpacks.get(field)),
                "added_task_ids": sorted(after.keys() - before.keys()),
                "removed_task_ids": sorted(before.keys() - after.keys()),
                "changed_task_ids": sorted(tid for tid in before.keys() & after.keys() if before[tid] != after[tid]),
            }
            amended_json = canonical(workpacks)
            amended_ref = self.store.object_put(scope, amended_json)
            oracle_ref = self.store.object_put(scope, amended_workpacks_document(raw_text, amended_json))
            oracle.update(author_content_ref=p["content_ref"], amended_workpacks_ref=amended_ref,
                          amendment_reason=p["amendment_reason"], amended_by=caller.identity,
                          amendment_diff_summary=summary, oracle_content_ref=oracle_ref, oracle_content_sha256=oracle_ref)
            oracle = self.save(scope, "oracle", key, oracle)
            self.store.event(scope, "oracle.amended", {field: oracle[field] for field in (
                "oracle_id", "author_content_ref", "amended_workpacks_ref", "amendment_reason", "amended_by",
                "amendment_diff_summary",
            )})
        self.task_complete(scope, {"task_id": task["task_id"], "review_ref": p["review_ref"],
                                   "expected_revision": self.task(scope, task["task_id"])["revision"]},
                           caller, completed_local=True)
        change_id = f"oracle-decomposition:{key}"
        proposal = self.change_propose(scope, {
            "change_id": change_id, "expected_plan_revision": project["plan_revision"],
            "expected_baseline_revision": project["baseline_revision"], "new_tasks": additions,
            "actor_id": p["actor_id"], "raw_message": p["raw_message"],
        }, caller)
        decision = self.decision_submit(scope, {
            "decision_id": change_id, "kind": "change_plan", "expected_revision": project["baseline_revision"],
            "change_id": change_id, "proposal_digest": proposal["proposal_digest"], "task_ids": new_ids,
            "actor_id": p["actor_id"], "raw_message": p["raw_message"],
        }, caller)
        self.change_apply(scope, {"change_id": change_id, "expected_revision": proposal["revision"],
                                  "decision_ref": decision["decision_id"]}, caller)
        require(all(self.task(scope, tid)["state"] == "READY" for tid in new_ids),
                "DEPENDENCY_UNSATISFIED", "Parallel workpacks must be ready when the Oracle is frozen")
        return self.oracle_bind(scope, {"oracle_id": key, "expected_revision": oracle["revision"],
                                        "target_task_ids": new_ids}, caller)

    def oracle_draft(self, scope, p, caller):
        oracle, tasks = self._new_oracle(scope, p)
        key = oracle["oracle_id"]
        result = self.store.put(scope, "oracle", key, oracle, None)
        self._bind_oracle_tasks(scope, key, tasks)
        self.store.event(scope, "oracle.drafted", {"oracle_id": key, "author_attempt_id": oracle["author_attempt_id"]})
        return result

    def oracle_review(self, scope, p, caller):
        require(caller.role in {"operator", "leader"} and not caller.delegated,
                "PERMISSION_REQUIRED", "Oracle review requires Leader or operator authority")
        key = p["oracle_id"]
        oracle = self.store.get(scope, "oracle", key)
        self.current(oracle, p)
        require(oracle.get("state") == "draft", "STATE_CONFLICT", "Only a draft Oracle can be reviewed")
        outcome = p["outcome"]
        if outcome not in {"accepted", "rejected"}:
            raise DeliveryError(
                "INPUT_INVALID",
                "Use an accepted or rejected Oracle review outcome",
                details={"field_path": "/outcome"},
            )
        extra_ids = p.get("target_task_ids", [])
        if outcome == "rejected" and extra_ids:
            raise DeliveryError(
                "INPUT_INVALID",
                "Rejected Oracle review cannot bind additional target tasks",
                details={"field_path": "/target_task_ids"},
            )
        author = self.attempt(scope, oracle["author_attempt_id"])
        author_task = self.task(scope, author["task_id"])
        require(intent.oracle_author_current(oracle, author, author_task),
                "EVIDENCE_STALE", "Oracle author attempt is no longer current for the effective specs")
        existing_tasks = self._oracle_target_tasks(scope, oracle.get("task_ids", []), oracle["effective_specs_digest"])
        input_digests = oracle.setdefault("task_input_digests", {oracle["task_ids"][0]: oracle.get("task_input_digest")})
        for task in existing_tasks:
            task_id = task["task_id"]
            task_digest = intent.oracle_input_digest(task)
            require(input_digests.get(task_id, task_digest) == task_digest,
                    "EVIDENCE_STALE", "Oracle belongs to another task input revision")
        tasks = self._oracle_target_tasks(scope, extra_ids, oracle["effective_specs_digest"]) if outcome == "accepted" else []
        if tasks:
            for task in tasks:
                task_id = task["task_id"]
                task_digest = intent.oracle_input_digest(task)
                require(input_digests.get(task_id, task_digest) == task_digest,
                        "EVIDENCE_STALE", "Oracle belongs to another task input revision")
                input_digests[task_id] = task_digest
            oracle["task_ids"] = list(dict.fromkeys([*oracle["task_ids"], *(task["task_id"] for task in tasks)]))
        self._record_oracle_review(scope, oracle, p["review_ref"], outcome, caller)
        if outcome == "accepted":
            self._bind_oracle_tasks(scope, key, tasks)
        return self.save(scope, "oracle", key, oracle)

    def oracle_bind(self, scope, p, caller):
        require(caller.role in {"operator", "leader"} and not caller.delegated,
                "PERMISSION_REQUIRED", "Oracle binding requires Leader or operator authority")
        key = p["oracle_id"]
        oracle = self.store.get(scope, "oracle", key)
        self.current(oracle, p)
        require(intent.oracle_bindable(oracle), "STATE_CONFLICT", "Only an accepted frozen Oracle can be bound")
        target_ids = p["target_task_ids"]
        if (not isinstance(target_ids, list) or not target_ids
                or not all(isinstance(task_id, str) and task_id and task_id == task_id.strip() for task_id in target_ids)
                or len(set(target_ids)) != len(target_ids)):
            raise DeliveryError("INPUT_INVALID", "Oracle binding requires distinct trimmed non-blank target task IDs",
                                details={"field_path": "/target_task_ids"})
        try:
            author = self.attempt(scope, oracle["author_attempt_id"])
            author_task = self.task(scope, author["task_id"])
        except DeliveryError as error:
            if error.code != "NOT_FOUND":
                raise
            raise DeliveryError("EVIDENCE_STALE", "Oracle author attempt is no longer available") from error
        require(intent.oracle_author_current(oracle, author, author_task),
                "EVIDENCE_STALE", "Oracle author attempt is no longer current for the effective specs")
        open_attempt_tasks = {
            attempt["task_id"]
            for attempt in self.store.find(scope, "attempt")
            if attempt.get("task_id") is not None and stages.attempt_open(attempt)
        }
        tasks = [self.task(scope, task_id) for task_id in target_ids]
        for task in tasks:
            require(task.get("oracle_ref") in (None, key), "STATE_CONFLICT",
                    f"Task {task['task_id']} is already bound to Oracle {task.get('oracle_ref')}")
            require(not task.get("pending_change_id"), "STATE_CONFLICT",
                    f"An approved change is waiting for task {task['task_id']}")
            require(task.get("state") in {"PLANNED", "READY"} and task["task_id"] not in open_attempt_tasks,
                    "STATE_CONFLICT",
                    f"Cannot bind Oracle to task {task['task_id']} in state {task.get('state')}")
            require(intent.oracle_bind_target_current(oracle, task, open_attempt_tasks,
                                                       allow_amended_tasks=p.get("allow_amended_tasks", False)), "EVIDENCE_STALE",
                    f"Oracle does not match active task inputs for {task['task_id']}")
        input_digests = oracle.setdefault("task_input_digests", {oracle["task_ids"][0]: oracle.get("task_input_digest")})
        input_digests.update({task["task_id"]: intent.oracle_input_digest(task) for task in tasks})
        oracle["task_ids"] = list(dict.fromkeys([*oracle["task_ids"], *target_ids]))
        self._bind_oracle_tasks(scope, key, tasks)
        return self.save(scope, "oracle", key, oracle)

    def object_put(self, scope, p, caller):
        self.project(scope)
        require(isinstance(p.get("content"), str), "INPUT_INVALID", "Text object required")
        return {"object_ref": self.store.object_put(scope, p["content"])}

    def session_bind(self, scope, p, caller):
        self.project(scope)
        _require_command_fields(p, session_id="string", harness="string", capabilities="object")
        key = p["session_id"]
        return self.store.put(scope, "session", key, {"session_id": key, "harness": p["harness"], "caller": caller.identity,
            "displayed_cursor": 0, "consumed_cursor": 0, "capabilities": p["capabilities"]}, None)

    def _owned_session(self, scope, session_id, caller):
        session = self.store.get(scope, "session", session_id)
        require(session["caller"] == caller.identity, "PERMISSION_REQUIRED", "Session belongs to another caller")
        return session

    def events_ack(self, scope, p, caller):
        session = self._owned_session(scope, p["session_id"], caller)
        self.current(session, p)
        cursor = p["cursor"]
        require(type(cursor) is int and cursor >= 0, "INPUT_INVALID", "Nonnegative cursor required")
        if cursor:
            require(self.store.db.execute("SELECT 1 FROM events WHERE scope=? AND seq=?", (scope, cursor)).fetchone() is not None, "INPUT_INVALID", "Cursor is not a project event")
        field = "consumed_cursor" if p.get("consumed") is True else "displayed_cursor"
        session[field] = max(session[field], cursor)
        return self.save(scope, "session", session["session_id"], session)

    def session_yield(self, scope, p, caller):
        provided_types = {
            field: expected
            for field, expected in (
                ("waiting_on", "array"),
                ("resume_trigger", "string"),
                ("next_action", "string"),
                ("run_id", "string"),
            )
            if field in p
        }
        _require_command_fields(p, session_id="string", expected_revision="integer", **provided_types)
        session = self._owned_session(scope, p["session_id"], caller)
        self.current(session, p)
        tasks = {task["task_id"]: task for task in self.store.find(scope, "task")}
        attempts = [a for a in self.store.find(scope, "attempt") if not a.get("auxiliary")]
        attempts_by_id = {a["attempt_id"]: a for a in attempts}
        project = self.project(scope)
        stage = stages.run_id(project)
        running_waves = [
            wave for wave in self.store.find(scope, "wave_job")
            if wave["status"] == "RUNNING" and stages.run_id(wave) == stage
        ]
        wave_claimed_tasks = {
            tid for wave in running_waves
            for tid in (wave.get("dispatch", {}).get("pending_task_ids") or [])
        }
        wave_verified_tasks = set()
        auto_verify_waves = [
            wave for wave in running_waves
            if wave.get("auto_verify") and not wave.get("dispatch", {}).get("deferred")
        ]
        if auto_verify_waves:
            wave_oracle_refs = set()
            has_unscoped_auto_wave = False
            for wave in auto_verify_waves:
                member_tids = set(wave.get("dispatch", {}).get("pending_task_ids") or [])
                member_tids.update(
                    entry["task_id"] for entry in (wave.get("dispatch", {}).get("granted") or [])
                    if isinstance(entry, dict) and entry.get("task_id")
                )
                member_tids.update(
                    attempts_by_id[aid]["task_id"] for aid in (wave.get("watched_attempt_ids") or [])
                    if aid in attempts_by_id
                )
                if member_tids:
                    for tid in member_tids:
                        if tid in tasks:
                            wave_oracle_refs.add(tasks[tid].get("oracle_ref"))
                else:
                    has_unscoped_auto_wave = True
            for tid, task_rec in tasks.items():
                if task_rec["state"] == "OUTPUT_READY" and task_rec.get("oracle_ref") in wave_oracle_refs:
                    wave_verified_tasks.add(tid)
            if has_unscoped_auto_wave:
                active_tasks = [t for t in tasks.values() if t["state"] not in {"SUPERSEDED", "CANCELLED"}]
                oracles_by_id = {o["oracle_id"]: o for o in self.store.find(scope, "oracle")}
                verifications = self.store.find(scope, "local_verification")
                _, verify_groups = intent._local_verification_actions(
                    self.store, scope, project, active_tasks, oracles_by_id, attempts_by_id, verifications
                )
                if verify_groups:
                    verify_test, develops = verify_groups[0]
                    wave_verified_tasks.add(verify_test["task_id"])
                    wave_verified_tasks.update(dev["task_id"] for dev in develops)
        require(
            not any(
                (t["state"] == "READY" and tid not in wave_claimed_tasks)
                or (t["state"] == "OUTPUT_READY" and tid not in wave_verified_tasks)
                for tid, t in tasks.items()
            ),
            "ACTIONABLE_WORK",
            "Project has actionable work",
        )
        pending = [a for a in attempts if a["state"] in {"QUEUED", "RESERVED"}]
        require(not any(a["state"] == "RESERVED" for a in pending), "ACTIONABLE_WORK",
                "Handle the pending reservation before yielding")
        queued_ids = {a["attempt_id"] for a in pending}
        for group in {a["config_group"] for a in pending}:
            _, admitted = self._admission_window(group)
            require(queued_ids.isdisjoint(admitted), "ACTIONABLE_WORK", "A pending ticket can still be started")

        current_failures = {a["attempt_id"] for a in attempts if (a["state"] == "FAILED"
                            or a["state"] == "LOST" and a.get("terminal_confirmed") is True)
                            and tasks[a["task_id"]]["state"] == "BLOCKED"
                            and tasks[a["task_id"]].get("current_attempt_id") == a["attempt_id"]}
        if current_failures:
            terminal_events = self.store.db.execute(
                "SELECT json_extract(data,'$.operation_id') FROM events WHERE scope=? AND seq>?"
                " AND kind IN ('subagent.confirm_exit','subagent.report_start_failure','subagent.suspect_resolved','task.submit_result')",
                (scope, session["consumed_cursor"]),
            )
            require(not any(row[0] in current_failures for row in terminal_events), "ACTIONABLE_WORK",
                    "Consume the current task failure before yielding")

        waiting_on, trigger, next_action = p.get("waiting_on"), p.get("resume_trigger"), p.get("next_action")
        require(isinstance(waiting_on, list) and bool(waiting_on) and all(isinstance(key, str) for key in waiting_on)
                and all(isinstance(value, str) and bool(value.strip()) for value in (trigger, next_action)),
                "DEPENDENCY_UNSATISFIED", "Record the pending work, resume trigger and next action")
        live = [a for a in attempts if stages.attempt_active(a)]
        pending_ids = {key for key, task in tasks.items() if task["state"] not in {"DONE", "SUPERSEDED"}}
        pending_ids.update(a["attempt_id"] for a in live + pending)
        pending_ids.update(job["job_id"] for job in self.store.find(scope, "job") if job["status"] == "RUNNING")
        pending_ids.update(wave["wave_job_id"] for wave in running_waves)
        require(set(waiting_on) <= pending_ids | {"user"}, "DEPENDENCY_UNSATISFIED", "Wait references must identify pending work or the user")

        capabilities = session["capabilities"]
        native_can_survive = isinstance(capabilities, dict) and capabilities.get("workers_survive_turn") is True
        require(all(a["invocation"]["mode"] == "cli" or native_can_survive and a.get("handle")
                    and a["state"] in {"RUNNING", "WAITING_INPUT", "CANCEL_REQUESTED"} for a in live),
                "CAPABILITY_UNSUPPORTED", "Live native worker survival not established")
        session.update(waiting_on=waiting_on, resume_trigger=trigger, next_action=next_action)
        return self.save(scope, "session", session["session_id"], session)

    def checkpoint_create(self, scope, p, caller):
        project = self.project(scope)
        self.current(project, p)
        require(bool(project.get("baseline_ref")), "RECOVERY_INCOMPLETE", "Confirmed baseline required")
        refs = {project["baseline_ref"]: "baseline"}
        if project.get("stage_protection_ref"):
            refs[project["stage_protection_ref"]] = "evidence"
        tasks = self.store.find(scope, "task")
        refs.update({task["baseline_ref"]: "baseline" for task in tasks if task.get("baseline_ref")})
        for snapshot in self.store.find(scope, "spec_snapshot"):
            refs[snapshot["content_ref"]] = "spec"
        task_rules = set()
        for task in tasks:
            rules = task.get("rules_snapshot_ref") or legacy_adopted_rules_ref(self.store, scope, task)
            if rules:
                task["rules_snapshot_ref"] = rules
                refs[rules] = RULES_SNAPSHOT_KIND
                task_rules.add(rules)
            for field in ("completion_review_ref", "verified_output_ref"):
                if task.get(field):
                    refs[task[field]] = "evidence"
            if task.get("verified_output_ref"):
                output = json.loads(self.store.object_get(scope, task["verified_output_ref"]))
                task["required_object_refs"] = list(dict.fromkeys([*task.get("required_object_refs", []),
                    *[item["ref"] for item in output["outputs"] if item["kind"] == "object"]]))
                for ref in task["required_object_refs"]:
                    refs[ref] = "document"
        for oracle in self.store.find(scope, "oracle"):
            refs[oracle["oracle_content_ref"]] = "oracle"
            if review := oracle.get("review"):
                refs[review["evidence_ref"]] = "evidence"
        for item in p.get("object_refs", []):
            if isinstance(item, dict):
                if item["digest"] not in task_rules:
                    require(item["kind"] != RULES_SNAPSHOT_KIND, "OBJECT_PROVENANCE_REQUIRED",
                            "Rules snapshots must come from an adopted task result")
                    refs[item["digest"]] = item["kind"]
            else:
                require(item in refs, "OBJECT_PROVENANCE_REQUIRED", "Additional checkpoint objects need an explicit kind")
        for ref in refs:
            if ref not in task_rules:
                self.store.object_get(scope, ref)
        key = str(uuid.uuid4())
        snapshot = {"checkpoint_id": key, "project_id": scope, "type": "baseline", "verified": True,
                    "baselines": {"baseline_ref": project["baseline_ref"]}, "task_frontier": tasks,
                    "object_refs": [{"kind": kind, "digest": ref} for ref, kind in sorted(refs.items())],
                    "created_at": time.time(), "durability": "LOCAL_ONLY"}
        if "previous_run_id" in project:
            snapshot["run_id"] = stages.run_id(project)
        return self.store.put(scope, "checkpoint", key, {"checkpoint_id": key, "manifest": snapshot,
            "portable_manifest_digest": digest(snapshot)}, None)

    def harness_dispatch(self, scope, p, caller):
        return harness_dispatch.dispatch(self, scope, p)

    def task_dispatch(self, scope, p, caller, *, prepared, lease=None):
        return intent.task_dispatch(self, scope, p, caller, prepared, lease=lease)

    def reclaim_expired_leases(self):
        from .recovery import _transaction

        now = time.time()

        def expired(attempt):
            return ("lease_id" in attempt and "native_lease_expired_at" not in attempt
                    and (attempt["execution_mode"] == "native_lease" or not attempt.get("cancel_requested"))
                    and intent.uses_semaphore_slot(attempt)
                    and attempt["lease_expires_at"] <= now)

        stale = [(scope, a["attempt_id"]) for scope, a in self.store.all("attempt") if expired(a)]
        if not stale:
            return
        with _transaction(self.store.db, write=True):
            for scope, aid in stale:
                attempt = self.attempt(scope, aid)
                project = self.project(scope)
                if (not expired(attempt) or stages.run_id(attempt) != stages.run_id(project)
                        or project.get("authority_status") in {"RELINQUISHED", "RECOVERY_READ_ONLY"}
                        or project.get("control_status") == "RECOVERY_READ_ONLY"):
                    continue
                if attempt["execution_mode"] == "native_lease":
                    # Revoke admission and adoption immediately. Keep this worktree quarantined
                    # until the coordinator attests that the host worker has stopped.
                    attempt.update(state="SUSPECT", native_lease_expired_at=now, terminal_confirmed=False,
                                   suspect_diagnostics={"outcome_class": "NATIVE_LEASE_EXPIRED",
                                                        "remediation_action": "Confirm the host worker stopped and release the lease."})
                    self.save(scope, "attempt", aid, attempt)
                elif attempt["state"] != "SUSPECT":
                    self.subagent_cancel(scope, {"attempt_id": aid, "expected_revision": attempt["revision"]}, None)
                else:
                    continue
                self.store.event(scope, "lease.expired", {"attempt_id": aid, "task_id": attempt["task_id"]})

    def lease_slots(self, groups):
        summary = intent._resource_summary(self)["groups"]
        return sum(intent._batch_admission_capacity(self, group, summary[group])
                   for group in set(groups) if group in summary)

    def _lease_attempt(self, scope, p, caller):
        require(p.get("attempt_id") or p.get("lease_id"), "INPUT_INVALID", "Supply attempt_id or lease_id")
        if "attempt_id" in p:
            attempt = self.attempt(scope, p["attempt_id"])
        else:
            attempt = next((a for a in self.store.find(scope, "attempt") if a.get("lease_id") == p["lease_id"]), None)
        require(attempt and attempt.get("lease_id") and p.get("lease_id", attempt["lease_id"]) == attempt["lease_id"],
                "NOT_FOUND", "Lease not found for this attempt")
        require(caller.role == "operator" or caller.identity == attempt["lease_owner"],
                "PERMISSION_REQUIRED", "Lease is owned by another coordinator")
        stages.require_current_run(self.project(scope), stages.run_id(attempt))
        return attempt

    def lease_renew(self, scope, p, caller):
        attempt = self._lease_attempt(scope, p, caller)
        now = time.time()
        require(intent.uses_semaphore_slot(attempt) and not attempt.get("cancel_requested")
                and attempt["lease_expires_at"] > now, "STATE_CONFLICT", "Lease is no longer renewable")
        ttl = p.get("lease_ttl_seconds", DEFAULT_LEASE_TTL_SECONDS)
        attempt["lease_expires_at"] = min(attempt["lease_expires_at"] + ttl, now + 7200)
        saved = self.save(scope, "attempt", attempt["attempt_id"], attempt)
        return {key: saved[key] for key in ("lease_id", "attempt_id", "lease_expires_at")}

    @staticmethod
    def _lease_release_action(attempt, outcome):
        if attempt.get("terminal_confirmed") is True and not stages.attempt_open(attempt):
            require(attempt["state"] == outcome or attempt["state"] == "CANCELLED"
                    and attempt.get("lease_release_requested_outcome") == outcome,
                    "STATE_CONFLICT", "Release outcome differs from recorded terminal state")
            return "record"
        if attempt["execution_mode"] == "cli_sandbox" and attempt["state"] not in {"RESERVED", "QUEUED"}:
            require(outcome != "SUCCEEDED", "OPERATION_UNKNOWN", "Sandbox success requires a confirmed Runner result")
            require(attempt["state"] != "SUSPECT", "OPERATION_UNKNOWN", "Reconcile the sandbox before releasing it")
            return "wait"
        if outcome == "SUCCEEDED":
            require(attempt["execution_mode"] == "native_lease", "OPERATION_UNKNOWN",
                    "Sandbox success requires a confirmed Runner result")
            return "adopt"
        return "end"

    def _prepare_lease_release(self, scope, p, caller):
        releases = p["releases"]
        require(releases, "INPUT_INVALID", "Provide at least one lease release")
        entries = {}
        for item in releases:
            require(isinstance(item, dict) and item.keys() <= {"attempt_id", "outcome", *LEASE_RELEASE_OPTIONAL_FIELDS},
                    "INPUT_INVALID", "Release entries require attempt_id and outcome and only support documented fields")
            _require_command_fields(item, attempt_id="string", outcome="string",
                                    **{k: t for k, t in LEASE_RELEASE_OPTIONAL_FIELDS.items() if k in item})
            require(item["outcome"] in LEASE_RELEASE_OUTCOMES, "INPUT_INVALID", "Invalid release outcome")
            attempt = self._lease_attempt(scope, item, caller)
            aid = attempt["attempt_id"]
            require(aid not in entries, "INPUT_INVALID", "Release attempts must be distinct")
            analysis_fields = item.keys() & {"analysis_content", "object_ref"}
            if analysis_fields:
                require(len(analysis_fields) == 1, "INPUT_INVALID", "Provide only one of analysis_content and object_ref")
                require(item["outcome"] == "SUCCEEDED" and attempt["execution_mode"] == "native_lease"
                        and self.task(scope, attempt["task_id"])["kind"] == "analysis",
                        "INPUT_INVALID", "Analysis output requires a successful native lease for an analysis task")
                if "object_ref" in item:
                    self.store.object_get(scope, item["object_ref"])
            action = self._lease_release_action(attempt, item["outcome"])
            if analysis_fields:
                require(action == "adopt", "STATE_CONFLICT", "Lease attempt is no longer accepting analysis output")
            entries[aid] = (attempt, item, action)
        return {aid: self._prepare_native_output(scope, caller, attempt, item)
                for aid, (attempt, item, action) in entries.items() if action == "adopt"}

    def lease_release(self, scope, p, caller, *, prepared):
        entries = []
        project_revision = self.project(scope)["revision"]
        for item in p["releases"]:
            attempt = self._lease_attempt(scope, item, caller)
            aid = attempt["attempt_id"]
            action = self._lease_release_action(attempt, item["outcome"])
            if action == "adopt" or (aid in prepared and prepared[aid][2] is None):
                task = self.task(scope, attempt["task_id"])
                version = (project_revision, task["revision"], attempt["revision"])
                require(action == "adopt" and aid in prepared and prepared[aid][0] == version, "STATE_CONFLICT",
                        "Lease input binding changed during output validation")
            entries.append((attempt, item, action))
        released, pending = [], []
        for attempt, item, action in entries:
            aid, outcome = attempt["attempt_id"], item["outcome"]
            receipt = {"attempt_id": aid, "lease_id": attempt["lease_id"], "outcome": outcome}
            if action == "wait":
                if not attempt.get("cancel_requested"):
                    attempt = self.subagent_cancel(scope, {"attempt_id": aid, "expected_revision": attempt["revision"]}, caller)
                if "lease_release_requested_outcome" not in attempt:
                    self.save(scope, "attempt", aid, {**attempt, "lease_release_requested_outcome": outcome})
                pending.append({"attempt_id": aid, "reason": "RUNNER_EXIT_PENDING"})
                continue
            elif action == "adopt":
                _, submitted, adopted = prepared[aid]
                if adopted is None:
                    ref = item["object_ref"] if "object_ref" in item else self.store.object_put(scope, item["analysis_content"])
                    adopted = [{"kind": "object", "ref": ref}]
                    submitted["manifest"]["outputs"] = adopted
                    receipt["output_object_ref"] = ref
                final = self.task_submit_result(scope, submitted, caller, resolved_outputs=adopted)
                require(final["state"] == "OUTPUT_READY", "RESULT_INVALID", "Lease result did not pass adoption")
            elif action == "end":
                task = self.task(scope, attempt["task_id"])
                if task.get("current_attempt_id") == aid and task["state"] in {"ACTIVE", "OUTPUT_READY"}:
                    for field in ("output_manifest_ref", "required_object_refs", "verified_git_commits", "rules_snapshot_ref"):
                        task.pop(field, None)
                    self.save(scope, "task", task["task_id"], {**task, "state": "BLOCKED"})
                attempt.update(state=outcome, terminal_confirmed=True, ended_at=time.time(),
                               failure_class="CANCELLED" if outcome == "CANCELLED" else "EXECUTION_FAILED")
                attempt.pop("suspect_diagnostics", None)
                self.save(scope, "attempt", aid, attempt)
            latest = self.attempt(scope, aid)
            if "lease_released_at" not in latest:
                latest.update(lease_released_at=time.time(), lease_release_summary=item.get("summary"))
                self.save(scope, "attempt", aid, latest)
                self.store.db.execute("UPDATE outbox SET status='CONFIRMED' WHERE id=?", (aid,))
                self.store.event(scope, "lease.released", {"attempt_id": aid, "task_id": attempt["task_id"], "outcome": outcome})
            released.append(receipt)
        self._finish_cancel(scope)
        slots = self.lease_slots(a["config_group"] for a, _, _ in entries)
        project = self.project(scope)
        ready, _ = intent._ready_dispatch_tasks(self.store, project, self.store.find(scope, "task"),
                                                self.store.find(scope, "oracle"), self.store.find(scope, "attempt"))
        deferred = {row["task_id"] for admission in self.store.find(scope, "wave_admission")
                    if stages.run_id(admission) == stages.run_id(project)
                    for row in admission["deferred"] if row["reason"] == "CAPACITY_LIMITED"}
        ready.sort(key=intent.lease_dispatch_priority)
        return {"released": released, "pending": pending, "available_slots": slots,
                "next_deferred_task_ids": [t["task_id"] for t in ready if t["task_id"] in deferred][:slots]}

    def _prepare_native_output(self, scope, caller, attempt, item):
        from .outputs import _has_non_cache_status, _is_cache_artifact, _worktree_changes, _worktree_status
        from .outputs import commit_worktree_output, resolve_git_output
        from .workspaces import validate_workspace

        project = self.project(scope)
        task = self.task(scope, attempt["task_id"])
        aid = attempt["attempt_id"]
        submitted = {"attempt_id": aid, "expected_revision": task["task_revision"], "execution_ended": True, "exit_code": 0}
        manifest = {"schema_version": 1, "project_id": scope, "task_id": task["task_id"],
                    "task_revision": task["task_revision"], "task_brief_digest": task["brief_digest"],
                    "attempt_id": aid, "authority_epoch": project["epoch"], "outcome": "OUTPUT_READY",
                    "summary": item.get("summary", "")}
        version = (project["revision"], task["revision"], attempt["revision"])
        self._require_result_attempt(scope, submitted, caller, task, attempt)
        require(not _worktree_status(project["workspace"]), "WORKSPACE_CONFLICT", "Registered checkout must be clean")
        if "analysis_content" in item or "object_ref" in item:
            if task.get("workspace"):
                binding = validate_workspace(project, task)
                require(not _has_non_cache_status(_worktree_status(binding["workspace"])),
                        "WORKSPACE_CONFLICT", "Checkouts must stay clean during result adoption")
            return version, {**submitted, "manifest": manifest}, None
        binding = validate_workspace(project, task, allow_advanced=True)
        advanced = binding["head"] != binding["base_commit"]
        files, _ = _worktree_changes(_worktree_status(binding["workspace"]))
        files = [entry for entry in files
                 if not (entry["status"] == "added" and _is_cache_artifact(entry["filename"]))]
        if not files and task["state"] == "OUTPUT_READY" and attempt.get("result_ref"):
            manifest = json.loads(self.store.object_get(scope, attempt["result_ref"]))
            adopted = json.loads(self.store.object_get(scope, task["output_manifest_ref"]))["outputs"]
            if task["kind"] in {"change", "verification"} or advanced:
                require(task.get("verified_git_commits") == [binding["head"]], "RESULT_GIT_INVALID",
                        "Submitted Git output must match the current worktree HEAD")
                resolve_git_output(self.store, project, task, binding["head"])
        else:
            if not files and advanced:
                output = resolve_git_output(self.store, project, task, binding["head"])
            else:
                require(files, "RESULT_GIT_EMPTY", "Worktree has no changes to commit")
                if not item.get("auto_commit_worktree", True):
                    require(not advanced, "WORKSPACE_HEAD_CHANGED", "Worktree HEAD differs from its pinned base")
                    raise DeliveryError("RESULT_GIT_INVALID",
                                        "Disabling controlled commit requires a clean worktree with a committed output")
                output = commit_worktree_output(self.store, project, task, attempt)
            adopted = [output]
            manifest["outputs"] = [{"kind": "git_commit", "ref": output["commit"]}]
        require(not _worktree_status(project["workspace"])
                and not _has_non_cache_status(_worktree_status(binding["workspace"])),
                "WORKSPACE_CONFLICT", "Checkouts must stay clean during result adoption")
        return version, {**submitted, "manifest": manifest}, adopted

    def prepare_task_batch_dispatch(self, payload, caller, *, command="task.batch_dispatch"):
        from .recovery import _transaction

        validate_command_payload(command, payload)
        scope, request = payload["scope_id"], payload["request_id"]
        self.authorize(caller, scope, command)
        require(scope != "authority", "PERMISSION_REQUIRED", "Command requires project scope")
        self.require_mutation_authority(scope, command)
        if command == "wave.acquire":
            require_private_home(self.store.root)
        fingerprint = digest({"command": command, "payload": payload})
        if self.resources is not None:
            self.refresh_resources()
        self.reclaim_expired_leases()
        db = self.store.db
        with _transaction(db, write=True):
            self.require_mutation_authority(scope, command)
            previous = db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                                  (caller.identity, request)).fetchone()
            if previous:
                require(previous["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
                entry = json.loads(previous["response"])
                if "batch_plan" in entry:
                    stages.require_current_run(self.project(scope), entry["batch_plan"]["run_id"])
                return entry
            project = self.project(scope)
            stages.require_current_run(project, payload.get("run_id"))
            try:
                plan = intent.prepare_batch_dispatch(self, scope, payload, project, leasing=command == "wave.acquire")
            except DeliveryError as error:
                raise enrich_input_invalid(error, command, payload) from error
            for child in plan["children"]:
                require(db.execute("SELECT 1 FROM commands WHERE caller=? AND request_id=?",
                                   (caller.identity, child["request_id"])).fetchone() is None,
                        "STATE_CONFLICT", "A batch child request_id already exists")
            # Pin input revisions and workspace choices before any child creates a worktree.
            entry = {"batch_plan": {**plan, "run_id": stages.run_id(project)}}
            db.execute("INSERT INTO commands VALUES(?,?,?,?)", (caller.identity, request, fingerprint, canonical(entry)))
            return entry

    def finish_task_batch_dispatch(self, payload, caller, plan, outcomes, *, command="task.batch_dispatch"):
        from .recovery import _transaction

        dispatched, skipped = [], list(plan["skipped"])
        for child, outcome in zip(plan["children"], outcomes, strict=True):
            if (command == "wave.acquire" and payload.get("execution_mode") == "native_lease"
                    and isinstance(outcome, DeliveryError) and outcome.code == "INPUT_INVALID"
                    and outcome.details.get("field_path") == "/caller_harness"):
                raise outcome
            if isinstance(outcome, (DeliveryError, ResourceError)) and outcome.code not in {
                "PERMISSION_REQUIRED", "AUTHORITY_LOST",
            }:
                reason = outcome.code
                if command == "wave.acquire" and reason == "RESOURCE_CAPACITY_FULL":
                    reason = "CAPACITY_LIMITED"
                skipped.append({"task_id": child["task_id"], "reason": reason})
            elif isinstance(outcome, BaseException):
                raise outcome
            else:
                dispatched.append(outcome["result"])
        db = self.store.db
        scope, request = payload["scope_id"], payload["request_id"]
        with _transaction(db, write=True):
            row = db.execute("SELECT response FROM commands WHERE caller=? AND request_id=?",
                             (caller.identity, request)).fetchone()
            entry = json.loads(row["response"])
            if "batch_plan" not in entry:
                return entry
            self.require_mutation_authority(scope, command)
            stages.require_current_run(self.project(scope), plan["run_id"])
            cursor = self.store.event(scope, command, {
                "request_id": identifier(request), "caller": identifier(caller.identity),
                "dispatched_count": len(dispatched), "run_id": plan["run_id"],
            })
            result = {"scope_id": scope, "dispatched": dispatched, "skipped": skipped,
                      "dispatched_count": len(dispatched), "latest_cursor": cursor}
            if command == "wave.acquire":
                result = {"scope_id": scope, "granted": dispatched, "deferred": skipped,
                          "quota": {"requested": len(dispatched) + len(skipped), "granted": len(dispatched),
                                    "deferred": len(skipped), "remaining_slots": self.lease_slots(payload["config_groups"])}}
                self.store.put(scope, "wave_admission", digest([caller.identity, request]),
                               {"run_id": plan["run_id"], "deferred": skipped}, None)
            response = {"accepted": True, "result": result, "events_cursor": cursor}
            db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?",
                       (canonical(response), caller.identity, request))
            return response

    def _acquire_request_lock(self, caller, payload):
        req_id = payload.get("request_id") if isinstance(payload, dict) else None
        if not isinstance(req_id, str) or not req_id.strip():
            return None, None
        key = (caller.identity, req_id)
        with self._request_locks_guard:
            entry = self._request_locks.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                self._request_locks[key] = entry
            entry[1] += 1
        entry[0].acquire()
        return key, entry

    def _release_request_lock(self, key, entry):
        if key is None or entry is None:
            return
        try:
            entry[0].release()
        finally:
            with self._request_locks_guard:
                entry[1] -= 1
                if entry[1] <= 0 and self._request_locks.get(key) is entry:
                    self._request_locks.pop(key, None)

    def task_batch_dispatch(self, payload, caller, *, command="task.batch_dispatch"):
        lock_key, lock_entry = self._acquire_request_lock(caller, payload)
        try:
            entry = self.prepare_task_batch_dispatch(payload, caller, command=command)
            if "batch_plan" not in entry:
                return entry
            plan = entry["batch_plan"]
            outcomes = []
            lease = None if command != "wave.acquire" else {
                "lease_ttl_seconds": DEFAULT_LEASE_TTL_SECONDS,
                **{field: payload[field] for field in _LEASE_SETTINGS if field in payload},
            }
            for child in plan["children"]:
                try:
                    outcomes.append(self.execute("task.dispatch", child, caller, batch_member=True, lease=lease))
                except (DeliveryError, ResourceError) as error:
                    outcomes.append(error)
            return self.finish_task_batch_dispatch(payload, caller, plan, outcomes, command=command)
        finally:
            self._release_request_lock(lock_key, lock_entry)

    @staticmethod
    def _require_wave_oracle(tasks, selected_task_ids, attempts, run_id):
        selected = set(selected_task_ids)
        participating = selected | {a["task_id"] for a in attempts
                                    if stages.attempt_open(a) and stages.run_id(a) == run_id}
        current_tasks = [task for task in tasks if stages.run_id(task) == run_id]
        develops = [task for task in current_tasks if task["task_id"] in selected
                    and (task["role"], task["kind"]) == ("develop", "change")]
        tests = [task for task in current_tasks
                 if task["role"] == "test" and task["kind"] not in {"analysis", "document", "release-operation"}
                 and (task["task_id"] in participating or task["state"] in {"OUTPUT_READY", "DONE"})]
        if not develops or not tests:
            return
        tests.sort(key=lambda task: (
            task["task_id"] not in selected, task["task_id"] not in participating,
            task["state"] == "DONE", not task.get("oracle_ref"),
        ))
        test = tests[0]
        expected_oracle = test.get("oracle_ref") or next((dev["oracle_ref"] for dev in develops if dev.get("oracle_ref")), None)
        mismatches = [dev["task_id"] for dev in develops if dev.get("oracle_ref") != expected_oracle]
        if mismatches:
            raise DeliveryError("ORACLE_MISMATCH", "Auto-verification requires the wave to share one Test Oracle",
                                details={"expected_oracle_id": expected_oracle, "mismatched_task_ids": mismatches})

    def wave_start(self, scope, p, caller):
        from adapters.wakeup_harnesses import validate_wakeup

        project = self.project(scope)
        require(project["state"] == "EXECUTING" and project["control_status"] == "RUNNING",
                "STATE_CONFLICT", "Project is not dispatching")
        groups = p["config_groups"]
        require(intent._strings(groups) and groups, "INPUT_INVALID", "Provide nonempty configuration groups")
        resource_selection(project, None, None, groups, p.get("constraints"))
        local_verification._settings(p)
        callback = validate_wakeup(p["callback"]) if "callback" in p else None
        if callback and callback["harness"] == "file_signal":
            signal_path = Path(callback["signal_path"]).resolve()
            require(not signal_path.is_relative_to(self.store.root.resolve()), "INPUT_INVALID",
                    "signal_path must be outside Controller state")
        attempts = [a for a in self.store.find(scope, "attempt") if not a.get("auxiliary")]
        tasks = self.store.find(scope, "task")
        ready, _ = intent._ready_dispatch_tasks(self.store, project, tasks,
                                                self.store.find(scope, "oracle"), attempts)
        task_ids = p.get("task_ids")
        stage = stages.run_id(project)
        watched = [
            a for a in attempts
            if stages.run_id(a) == stage and stages.attempt_open(a) and a.get("execution_mode") == "cli_sandbox"
        ] if p.get("attach_running", True) or task_ids is not None else []
        if task_ids is not None:
            require(intent._strings(task_ids) and task_ids and len(set(task_ids)) == len(task_ids),
                    "INPUT_INVALID", "task_ids must contain distinct non-blank IDs")
            by_id = {t["task_id"]: t for t in tasks}
            for task_id in task_ids:
                require(task_id in by_id, "NOT_FOUND", f"task/{task_id} not found in {scope}")
            pending_ids = {tid for tid in task_ids if by_id[tid]["state"] not in {"DONE", "OUTPUT_READY"}}
            ready_ids = {t["task_id"] for t in ready}
            watched = [a for a in watched if a["task_id"] in pending_ids and by_id[a["task_id"]]["state"] == "ACTIVE"]
            eligible_ids = ready_ids | {a["task_id"] for a in watched}
            invalid = [tid for tid in task_ids if tid in pending_ids and tid not in eligible_ids]
            if invalid:
                raise DeliveryError("STATE_CONFLICT", "Requested tasks are not ready for dispatch or monitoring",
                                    details={"not_ready_task_ids": invalid})
            task_ids = [tid for tid in task_ids if tid in ready_ids]
            require(task_ids or watched, "STATE_CONFLICT", "No requested tasks are ready for dispatch or monitoring")
        else:
            task_ids = [t["task_id"] for t in ready]
        auto_verify = p.get("auto_verify", True)
        if auto_verify:
            self._require_wave_oracle(tasks, [*task_ids, *(a["task_id"] for a in watched)], attempts, stage)
        job_id = digest([scope, caller.identity, p["request_id"]])
        now = time.time()
        start_cursor = int(self.store.db.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0])
        dispatch = {"pending_task_ids": task_ids, "granted": [], "deferred": []}
        acquire = {key: p[key] for key in _BATCH_DISPATCH_FIELDS | _LEASE_SETTINGS if key in p}
        acquire.update(scope_id=scope, request_id=f"wave-job:{job_id}:acquire", run_id=stage, config_groups=groups)
        if task_ids:
            acquire["task_ids"] = task_ids
        job = self.store.put(scope, "wave_job", job_id, {
            "wave_job_id": job_id, "scope_id": scope, "run_id": stage, "status": "RUNNING",
            "start_cursor": start_cursor,
            "created_at": now, "deadline": now + p.get("timeout_seconds", DEFAULT_WAVE_TIMEOUT_SECONDS),
            "plan_revision": project["plan_revision"],
            "caller": vars(caller), "acquire": acquire if task_ids else None,
            "watched_attempt_ids": [a["attempt_id"] for a in watched], "dispatch": dispatch, "dispatched": False,
            "verification_status": None, "wakeup_receipt": None, "callback": callback,
            "notify_on": p.get("notify_on", "wave_terminal"), "auto_verify": auto_verify,
            "verification_overrides": {key: p[key] for key in _VERIFICATION_OVERRIDES if key in p},
        }, None)
        return self.wave_job_view(job)

    @staticmethod
    def wave_job_view(job):
        fields = ("wave_job_id", "scope_id", "run_id", "status", "dispatch", "watched_attempt_ids",
                  "verification_status", "verification", "wakeup_receipt", "error", "created_at", "finished_at")
        view = {**{key: job[key] for key in fields if key in job},
                "start_cursor": int(job.get("start_cursor", 0)),
                "granted": job["dispatch"]["granted"],
                "deferred": job["dispatch"]["deferred"], "callback_registered": job.get("callback") is not None}
        if view["callback_registered"] and (view["wakeup_receipt"] or {}).get("status") in {None, "DISPATCHING"}:
            view["status"] = "RUNNING"
        return view

    def wave_collect_and_verify(self, payload, caller):
        from .recovery import _transaction

        command = "wave.collect_and_verify"
        validate_command_payload(command, payload)
        scope, request = payload["scope_id"], payload["request_id"]
        self.authorize(caller, scope, command)
        self.require_mutation_authority(scope, command)
        local_verification._settings(payload)
        explicit = {key: payload[key] for key in ("test_task_id", "develop_task_id", "develop_task_ids") if key in payload}
        if explicit:
            validate_command_payload("verification.local", {"scope_id": scope, "request_id": request, **explicit})
        lock_key, lock_entry = self._acquire_request_lock(caller, payload)
        try:
            db = self.store.db
            fingerprint = digest({"command": command, "payload": payload})
            with _transaction(db, write=True):
                row = db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?", lock_key).fetchone()
                if row:
                    require(row["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
                    prior = json.loads(row["response"])
                    if "collect_plan" not in prior:
                        return prior
                    stage = prior["collect_plan"]["run_id"]
                else:
                    project = self.project(scope)
                    stage = stages.run_id(project)
                    stages.require_current_run(project, payload.get("run_id"))
                    prior = {"collect_plan": {"run_id": stage}}
                    db.execute("INSERT INTO commands VALUES(?,?,?,?)", (*lock_key, fingerprint, canonical(prior)))
            stages.require_current_run(self.project(scope), stage)
            attempt_ids = payload.get("attempt_ids", [])
            require(intent._strings(attempt_ids), "INPUT_INVALID", "attempt_ids must contain non-blank strings")
            self.reclaim_expired_leases()
            releases = payload.get("releases", []) + [{"attempt_id": aid, "outcome": "SUCCEEDED"} for aid in attempt_ids]
            released = None
            if releases:
                released = self.execute("lease.release", {"scope_id": scope, "run_id": stage,
                                        "request_id": f"{request}:release", "releases": releases}, caller)["result"]
            plan = prior["collect_plan"]
            if "verification_action" not in plan:
                _, action = intent._project_brief(self, scope, {"scope_id": scope, "compact": True}) if not explicit else (None, explicit)
                if not action:
                    verification = local_verification.latest_passed_verification(
                        row for row in self.store.find(scope, local_verification.KIND) if stages.run_id(row) == stage)
                    active = [t for t in self.store.find(scope, "task") if t["state"] not in {"SUPERSEDED", "CANCELLED"}]
                    require(verification and local_verification.verification_covers_active_tasks(
                                verification, self.project(scope), active, store=self.store
                            )[0],
                            "DEPENDENCY_UNSATISFIED", "No current independent Test and Develop outputs are ready to verify")
                    plan["verification"] = verification
                plan["verification_action"] = action
                db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?", (canonical(prior), *lock_key))
            verification = plan.get("verification")
            if action := plan["verification_action"]:
                overrides = {key: payload[key] for key in (*_VERIFICATION_OVERRIDES, "wall_seconds") if key in payload}
                verification = self.execute("verification.local", {**action, **overrides,
                                            "scope_id": scope, "run_id": stage, "request_id": f"{request}:verify"}, caller)["result"]
            brief = self.execute("project.brief", {"scope_id": scope, "compact": payload.get("compact", True)}, caller)
            with _transaction(db, write=True):
                self.require_mutation_authority(scope, command)
                stages.require_current_run(self.project(scope), stage)
                cursor = self.store.event(scope, command, {"verification_id": verification["verification_id"], "run_id": stage})
                response = {"accepted": True, "result": {"verification": verification, "brief": brief, "release": released},
                            "events_cursor": cursor}
                db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?", (canonical(response), *lock_key))
                return response
        finally:
            self._release_request_lock(lock_key, lock_entry)

    def _wave_entry(self, payload, caller):
        fingerprint = digest({"command": "wave.advance", "payload": payload})
        row = self.store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                                    (caller.identity, payload["request_id"])).fetchone()
        if row:
            require(row["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
        return fingerprint, json.loads(row["response"]) if row else None

    def prepare_wave_advance(self, payload, caller):
        from .recovery import _transaction

        command = "wave.advance"
        require(isinstance(payload, dict), "INPUT_INVALID", "Payload must be an object")
        if isinstance(scope := payload.get("scope_id"), str) and scope.strip():
            self.authorize(caller, scope, command)
        validate_command_payload(command, payload)
        timeout = payload.get("timeout_seconds", DEFAULT_WAVE_TIMEOUT_SECONDS)
        require(intent._strings(payload["config_groups"]) and payload["config_groups"],
                "INPUT_INVALID", "Provide nonempty configuration groups")
        local_verification._settings(payload)
        db = self.store.db
        with _transaction(db, write=True):
            self.require_mutation_authority(scope, command)
            fingerprint, entry = self._wave_entry(payload, caller)
            if entry is not None:
                if "wave_plan" in entry:
                    stages.require_current_run(self.project(scope), entry["wave_plan"]["run_id"])
                return entry
            project = self.project(scope)
            stages.require_current_run(project, payload.get("run_id"))
            pre_cursor = db.execute("SELECT max(seq) FROM events WHERE scope=?", (scope,)).fetchone()[0] or 0
            ready, _ = intent._ready_dispatch_tasks(self.store, project, self.store.find(scope, "task"),
                                                     self.store.find(scope, "oracle"), self.store.find(scope, "attempt"))
            dispatch = {"scope_id": scope, "dispatched": [], "skipped": [], "dispatched_count": 0,
                        "latest_cursor": pre_cursor}
            batch = None
            if "task_ids" in payload or ready:
                batch = {key: payload[key] for key in _BATCH_DISPATCH_FIELDS if key in payload}
                batch.update(scope_id=scope, request_id=f"{payload['request_id']}:batch",
                             config_groups=payload["config_groups"], run_id=stages.run_id(project))
            plan = {"batch": batch, "dispatch": dispatch, "run_id": stages.run_id(project),
                    "wait_payload": {"scope_id": scope, "after_cursor": pre_cursor, "wait_for": "wave_terminal",
                                     "timeout_seconds": timeout}}
            entry = {"wave_plan": plan}
            # Pin the original cursor and dispatch decision alongside the idempotent child commands.
            db.execute("INSERT INTO commands VALUES(?,?,?,?)",
                       (caller.identity, payload["request_id"], fingerprint, canonical(entry)))
            return entry

    def prepare_wave_verification(self, payload, caller, plan, wait):
        from .recovery import _transaction

        action_payload = plan.get("verification_action")
        if action_payload is None:
            if not (payload.get("auto_verify", True) and wait.get("idle") is True and not wait.get("timed_out")):
                return None
            scope = payload["scope_id"]
            if self.resources is not None:
                self.refresh_resources()
            _, action_payload = intent._project_brief(self, scope, {"scope_id": scope, "compact": True})
            if action_payload is None:
                return None
            # Preserve the chosen inputs if verification finishes before the parent receipt is saved.
            with _transaction(self.store.db, write=True):
                self.require_mutation_authority(scope, "wave.advance")
                stages.require_current_run(self.project(scope), plan["run_id"])
                _, entry = self._wave_entry(payload, caller)
                if "wave_plan" not in entry:
                    return None
                current = entry["wave_plan"]
                if "verification_action" in current:
                    action_payload = current["verification_action"]
                else:
                    current.update(wait=wait, verification_action=action_payload)
                    self.store.db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?",
                                          (canonical(entry), caller.identity, payload["request_id"]))
        return {**action_payload, "request_id": f"{payload['request_id']}:verify",
                **{key: payload[key] for key in _VERIFICATION_OVERRIDES if key in payload}}

    def finish_wave_advance(self, payload, caller, plan, dispatch, wait, verification, timings):
        from .recovery import _transaction

        scope, request = payload["scope_id"], payload["request_id"]
        brief = self.execute("project.brief", {"scope_id": scope, "compact": payload.get("compact", True)}, caller)
        db = self.store.db
        with _transaction(db, write=True):
            _, entry = self._wave_entry(payload, caller)
            if "wave_plan" not in entry:
                return entry
            self.require_mutation_authority(scope, "wave.advance")
            stages.require_current_run(self.project(scope), plan["run_id"])
            cursor = self.store.event(scope, "wave.advance", {
                "request_id": identifier(request), "caller": identifier(caller.identity), "run_id": plan["run_id"],
                "dispatched_count": dispatch["dispatched_count"],
                "verification_status": verification["status"] if verification is not None else None,
                "timings": timings,
            })
            brief["project_summary"]["latest_wave_timings"] = timings
            result = {"scope_id": scope, "dispatch": dispatch, "wait": wait, "verification": verification,
                      "brief": brief, "timings": timings}
            response = {"accepted": True, "result": result, "events_cursor": cursor}
            db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?",
                       (canonical(response), caller.identity, request))
            return response

    def wave_advance(self, payload, caller):
        lock_key, lock_entry = self._acquire_request_lock(caller, payload)
        try:
            started = time.monotonic()
            entry = self.prepare_wave_advance(payload, caller)
            if "wave_plan" not in entry:
                return entry
            plan = entry["wave_plan"]
            dispatch = (self.task_batch_dispatch(plan["batch"], caller)["result"]
                        if plan["batch"] else plan["dispatch"])
            dispatched = time.monotonic()
            wait = plan.get("wait")
            if wait is None:
                wait_payload = plan["wait_payload"]
                deadline = time.monotonic() + wait_payload["timeout_seconds"]
                while True:
                    wait = self.execute("project.wait", wait_payload, caller)
                    remaining = deadline - time.monotonic()
                    if not wait["timed_out"] or remaining <= 0:
                        break
                    time.sleep(min(remaining, 0.25))
            waited = time.monotonic()
            verify = self.prepare_wave_verification(payload, caller, plan, wait)
            verification = self.execute("verification.local", verify, caller)["result"] if verify else None
            timings = wave_timings(started, dispatched, waited, time.monotonic())
            return self.finish_wave_advance(payload, caller, plan, dispatch, wait, verification, timings)
        finally:
            self._release_request_lock(lock_key, lock_entry)

    def review_record_local(self, scope, p, caller):
        return intent.record_local_review(self, scope, p)

    def review_evaluate_visual(self, scope, p, caller):
        return visual_review.start(self, scope, p)

    def review_record_visual(self, scope, p, caller):
        verdict = p["verdict"]
        if verdict not in VISUAL_REVIEW_VERDICTS:
            raise DeliveryError("INPUT_INVALID", "Use PASS or NEEDS_POLISH", details={"field_path": "/verdict"})
        axes = {key: p[key] for key in ("ergonomics_passed", "aesthetics_passed") if key in p}
        for key, passed in axes.items():
            if verdict == "PASS" and passed is False:
                raise DeliveryError("INPUT_INVALID", "Visual PASS requires every reported axis to pass",
                                    details={"field_path": f"/{key}"})
        findings = p.get("findings", [])
        if "findings" in p and not (findings and intent._strings(findings)):
            raise DeliveryError("INPUT_INVALID", "findings must contain non-blank strings",
                                details={"field_path": "/findings"})
        active_run = stages.run_id(self.project(scope))
        verification = local_verification.active_probe_verification(self.store, scope, active_run, p["verification_id"])
        require(verdict != "PASS" or verification.get("status") == "PASSED",
                "STATE_CONFLICT", "Cannot record visual PASS on a FAILED verification")
        require(local_verification.resolve_screenshots(self.store, scope, verification),
                "CANDIDATE_PHASE_INCOMPLETE", "Visual review requires persisted screenshots")
        model, harness = p.get("reviewer_model"), p.get("reviewer_harness")
        record, _ = visual_review.record(self.store, scope, caller, p, local_verification.visual_review_binding(verification), {
            "verdict": verdict, "summary": p["summary"], "findings": findings, "reviewer_id": p.get("reviewer_id"),
            "review_source": "leader_manual", "independent_readonly": False, "reviewer_model": model,
            "reviewer_harness": harness, "reviewer_effort": p.get("reviewer_effort"),
            "reviewer_family": infer_model_family(model, harness) if model else None,
            **visual_review.author_provenance(self.store, scope, verification), **axes,
        })
        return record

    def _project_brief_view(self, scope, payload):
        brief = intent.project_brief(self, scope, payload)
        current_run = brief["project_summary"]["run_id"]
        tasks = {task["task_id"]: task for task in brief["tasks"]}
        for attempt in self.store.find(scope, "attempt"):
            task = tasks.get(attempt.get("task_id"))
            attempt_id = attempt.get("attempt_id")
            if task is not None and attempt_id and stages.run_id(attempt) == current_run and stages.attempt_active(attempt):
                if progress := _attempt_live_progress(self.store.root, attempt_id):
                    task.update(attempt_id=attempt_id, live_progress=progress)
        return brief

    def query(self, command, p, caller):
        if command == "command.list":
            validate_command_payload("command.list", p)
            return list_command_contracts(p.get("category"), names_only=p.get("names_only", False))
        scope = p["scope_id"]
        if command == "home.paths.get":
            return inspect_home_path_policy(self.store.root)
        if command == "harness.status":
            record = self.store.get(scope, harness_dispatch.KIND, p["dispatch_id"])
            view = harness_dispatch.view(record)
            if view["status"] not in harness_dispatch.TERMINAL:
                attempt = self.attempt(scope, record["attempt_id"])
                if progress := _attempt_live_progress(self.store.root, record["attempt_id"]):
                    view["live_progress"] = progress
                if attempt["state"] == "SUSPECT":
                    view["error"] = "Runner termination is unconfirmed"
            return view
        if command == "wave.status":
            job_id = p["wave_job_id"]
            with _transaction(self.store.db, write=True):
                job = self.store.get(scope, "wave_job", job_id)
                ids = wave_attempt_ids(job)
                if (job.get("consumed_at") is None and job["dispatched"] is True
                        and (job["status"] in {"COMPLETED", "FAILED"}
                             or (all(not stages.attempt_open(self.attempt(scope, aid)) for aid in ids)
                                 and (not job["auto_verify"]
                                      or job.get("verification") is not None
                                      or job.get("verification_status") in {"PASSED", "FAILED"})))):
                    job = self.save(scope, "wave_job", job_id, {**job, "consumed_at": time.time(),
                                                               "consumed_by": "wave.status"})
            view = self.wave_job_view(job)
            for attempt_id in ids:
                if progress := _attempt_live_progress(self.store.root, attempt_id):
                    view.setdefault("attempts", []).append({"attempt_id": attempt_id, "live_progress": progress})
            return view
        if command == "project.wait":
            result = intent.project_wait(self, scope, p, caller)
            if p.get("include_brief"):
                result["brief"] = self._project_brief_view(scope, {"scope_id": scope})
            return result
        if command == "review.evaluate_local":
            return intent.evaluate_local_review(self, scope, p)
        if command == "project.brief":
            return self._project_brief_view(scope, p)
        if command == "verification.materialize_local":
            return local_verification.materialize_local(self, scope, p, caller)
        if command == "verification.screenshots":
            active_run = stages.run_id(self.project(scope))
            verification = local_verification.active_probe_verification(
                self.store, scope, active_run, p.get("verification_id"))
            return {
                "verification_id": verification["verification_id"],
                "combined_tree": verification["combined_tree"], "status": verification["status"],
                "screenshots": local_verification.resolve_screenshots(self.store, scope, verification),
                "ui_probe_summary": local_verification.ui_probe_summary(verification["ui_probe_result"]),
            }
        if command == "candidate.evaluate":
            return candidate_gate.evaluate_candidate(self, scope, p, caller)
        if command in {"stage.get", "stage.list"}:
            return stages.query(self.store, scope, command, p, caller)
        if command == "resume.brief":
            from .context import resume_brief
            return resume_brief(self.store, self.project(scope))
        if command == "task.context":
            task = self.task(scope, p["task_id"])
            require(not caller.delegated and (not caller.delegated and caller.role in {"operator", "leader"}) or caller.task_id == task["task_id"],
                    "PERMISSION_REQUIRED", "Worker context belongs to another task")
            attempt_id = p.get("attempt_id", task.get("current_attempt_id"))
            require(bool(attempt_id) and attempt_id == task.get("current_attempt_id"), "EVIDENCE_STALE",
                    "Context belongs to the current task attempt")
            attempt = self.attempt(scope, attempt_id)
            require(attempt.get("context_ref"), "CONTEXT_REQUIRED", "Attempt has no frozen context")
            return json.loads(self.store.object_get(scope, attempt["context_ref"]))
        if command == "object.get":
            self.project(scope)
            ref = p["object_ref"]
            require(isinstance(ref, str), "INPUT_INVALID", "Object reference must be a digest")
            return {"object_ref": ref, "content": self.store.object_get(scope, ref).decode("utf-8")}
        if command in {"change.get", "feedback.get"}:
            kind = command.split(".")[0]
            return self.store.get(scope, kind, p[kind + "_id"])
        if command == "project.status":
            with _transaction(self.store.db):
                return {"project": self.project_view(self.project(scope)),
                        "tasks": self.store.find(scope, "task"),
                        "attempts": [_attempt_view(attempt, store_root=self.store.root) for attempt in self.store.find(scope, "attempt")]}
        if command == "project.policy.get":
            require(p.keys() == {"scope_id", "policy_revision"}, "INPUT_INVALID", "Provide scope and policy revision")
            return project_policy.get_policy(self.store, scope, p["policy_revision"])
        if command == "task.get":
            require((not caller.delegated and caller.role in {"operator", "leader"}) or caller.task_id == p["task_id"], "PERMISSION_REQUIRED", "Task is outside connection scope")
            return self.task(scope, p["task_id"])
        if command == "subagent.status":
            attempt_id = p.get("attempt_id")
            if attempt_id is None:
                require("task_id" in p, "INPUT_INVALID", "Supply attempt_id or task_id")
                task = self.query("task.get", p, caller)
                attempt_id = task.get("current_attempt_id")
                require(attempt_id, "NOT_FOUND", "Task has no current attempt")
            attempt = self.attempt(scope, attempt_id)
            require("task_id" not in p or p["task_id"] == attempt["task_id"],
                    "INPUT_INVALID", "attempt_id does not belong to task_id")
            require((not caller.delegated and caller.role in {"operator", "leader"})
                    or (not attempt.get("auxiliary") and caller.task_id == attempt["task_id"]),
                    "PERMISSION_REQUIRED", "Attempt is outside connection scope")
            return _attempt_view(attempt, store_root=self.store.root)
        if command in {"resources.candidates", "resources.diagnose"}:
            diagnostic = command == "resources.diagnose"
            require(not diagnostic or caller.role == "operator", "PERMISSION_REQUIRED", "Diagnostics require operator")
            project = self.project(scope) if scope != "authority" else None
            task = None
            if "task_id" in p:
                require(project is not None, "RESOURCE_SCOPE_INVALID", "Task selection requires project scope")
                task = self.task(scope, p["task_id"])
            if diagnostic and "config_groups" not in p:
                from .resources import resource_admission_inputs
                status = self.resource_status
                snapshot = status["snapshot"] if status is not None else None
                require(snapshot is not None, "RESOURCE_CONFIG_UNAVAILABLE", "Load a valid resource configuration")
                all_groups = list(snapshot["groups"])
                allowed = resource_admission_inputs(project, task)["config_groups"] if project is not None else None
                if allowed is not None:
                    allowed_set = set(allowed)
                    groups = [name for name in all_groups if name in allowed_set]
                    require(bool(groups), "RESOURCE_SCOPE_INVALID", "No configured group matches the project or task resource policy")
                else:
                    groups = all_groups
            else:
                groups = p["config_groups"]
            result = self.candidates(p["role"], groups, project=project, task=task,
                                     constraints=p.get("constraints"), diagnose=diagnostic)
            return result | self._capacity_scope()
        if command in {"resources.inspect_schema", "resources.validate", "resources.migrate_plan", "resources.reload"}:
            require(caller.role == "operator" and scope == "authority", "PERMISSION_REQUIRED", "Resource administration requires operator authority")
            require(self.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source")
            from .resources import inspect_schema, plan_migration
            if command == "resources.migrate_plan":
                return plan_migration(p.get("source", self.resources.source), to=p.get("to", 1))
            if command == "resources.reload":
                return self.refresh_resources()
            return inspect_schema(p.get("source", self.resources.source))
        if command == "job.status":
            job = self.store.get(scope, "job", p["job_id"])
            if caller.delegated or caller.role not in {"operator", "leader"}:
                own_task_write = (job["command"] in TASK_WRITE_COMMANDS and job.get("task_id") == caller.task_id
                                  and job.get("run_id", stages.INITIAL_RUN_ID) == (caller.run_id or stages.INITIAL_RUN_ID))
                own_integration = (caller.role == "integrate" and not caller.delegated
                                   and job["command"] in PHASE_INTEGRATION_COMMANDS)
                require((own_task_write or own_integration) and job.get("caller_identity") == caller.identity,
                        "PERMISSION_REQUIRED", "This connection can only read its own authorized operation jobs")
            return job
        if command == "events.read":
            limit = p.get("limit", 100)
            require(type(limit) is int and 0 < limit <= 500, "INPUT_INVALID", "limit must be 1..500")
            session = self._owned_session(scope, p["session_id"], caller) if "session_id" in p else None
            cursor = p.get("cursor", session["consumed_cursor"] if session else 0)
            require(type(cursor) is int and cursor >= 0, "INPUT_INVALID", "Nonnegative cursor required")
            return [dict(seq=r["seq"], kind=r["kind"], data=json.loads(r["data"])) for r in self.store.db.execute(
                "SELECT * FROM events WHERE scope=? AND seq>? ORDER BY seq LIMIT ?", (scope, cursor, limit))]
        if command == "session.status":
            return self._owned_session(scope, p["session_id"], caller)
        if command == "checkpoint.list":
            return self.store.find(scope, "checkpoint")
        if command == "recover.plan":
            from .recovery import plan_recovery
            return plan_recovery(self.store, scope)
        if command == "database.inspect_schema":
            require(caller.role == "operator" and scope == "authority" and not caller.delegated,
                    "PERMISSION_REQUIRED", "Database diagnostics require operator authority")
            require(p.keys() == {"scope_id"}, "INPUT_INVALID", "The database inspection uses the local authority database")
            from .storage import inspect_database
            return inspect_database(self.store.root)
        if command == "harness.probe":
            _require_authority_scope(caller, scope, command)
            require(caller.role == "operator" and scope == "authority" and not caller.delegated,
                    "PERMISSION_REQUIRED", "Harness probes require operator authority")
            from adapters.cli_harnesses import probe_harness
            return probe_harness(p["harness"], binary=p.get("binary"), family=p.get("family"))
        if command == "resources.overview":
            from .resource_ops import execute_resources_overview
            return execute_resources_overview(self, p, caller)
        if command == "daemon.health":
            from .doctor import runtime_info
            return runtime_info(self.store, resources=self.resources, resource_status=self.resource_status)
        raise DeliveryError("COMMAND_UNSUPPORTED", f"Unknown command {command}")
