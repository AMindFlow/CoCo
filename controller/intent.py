"""Project-level dispatch, event waiting, and review evidence."""
from codecs import escape_decode
from collections import Counter
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import subprocess
import time
from urllib.parse import quote
import uuid

from adapters.cli_harnesses import (
    ADAPTERS, _ADAPTER_BY_HARNESS, _DEFAULT_BINARY_BY_ADAPTER, _build_prompt, _resolve_executable,
    resolve_cli_invocation, safe_flag_value,
)
from . import changes, local_verification, stages, visual_review
from .candidate_gate import evaluate_candidate_in_store
from .command_contracts import SENSITIVE_FIELD_NAMES, project_delivery_mode
from .context import PLACEHOLDER, dependency_satisfied, task_context, task_profile
from .errors import DeliveryError, require
from .home_security import _normalize_darwin_system_prefix, require_private_home
from .observability import request_secrets
from .recovery import _SECRET_TEXT, _transaction
from .resources import HARNESS_FAMILY_ALIASES, RESOURCE_FAILURES, ResourceError, resource_admission_inputs, resource_selection
from .runner import _NAMED_CREDENTIAL, redact_text
from .schemas import task_attempt_limit
from .specs import _FENCE, _heading, _markdown_structure
from .storage import canonical, digest
from .workspaces import _branch_ref, prepare_workspace, registered_checkout_digest, validate_workspace, workspace_receipt


_RETRYABLE_FAILURE_CLASSES = frozenset({
    "RESULT_INVALID", "EXECUTION_FAILED", "EXECUTION_TIMEOUT", "PERMISSION_BLOCKED",
})
_GIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$")
_DANGLING_CREDENTIAL = re.compile(rb"""(?ix)
    (?<![\w-])["']?(?:coco[_-]?token|github[_-]?token|gh[_-]?token|access[_-]?token|token
       |(?:x[_-])?api[_ -]?key|password|passwd|client[_-]?secret|secret|private[_-]?key
       |access[_-]?key|credential|authorization)["']?
       [ \t]*[:=][ \t]*(?:(?:Bearer|Basic)[ \t]*)?(?=["'},;\]&#]|$)
""")
_RESOURCE_FALLBACK_CLASSES = frozenset(RESOURCE_FAILURES)
URGENT_INTERVENTION_EVENTS = frozenset({"attempt.suspect", "subagent.waiting", "subagent.report_start_failure", "lease.expired"})
TASK_TERMINAL_EVENTS = URGENT_INTERVENTION_EVENTS | {
    "task.submit_result", "subagent.confirm_exit", "subagent.suspect_resolved", "lease.released",
}
VERIFICATION_TERMINAL_EVENTS = frozenset({
    "verification.local", "verification.completed", "verification.failed",
})
_IN_FLIGHT_ATTEMPTS = frozenset({"RESERVED", "STARTING", "RUNNING", "WAITING_INPUT", "CANCEL_REQUESTED", "QUEUED"})
_SAME_GIT_DIFF_PATH = re.compile(r'(?:a/(.+) b/\1|"a/(.+)" "b/\2")')
_GIT_PATH_ESCAPE = re.compile(rb'\\(?:[0-3][0-7]{2}|[abfnrtv"\\])')
_MARKDOWN_SUFFIXES = (".md", ".markdown")
_GENERIC_ORACLE_TOKENS = {"oracle", "test", "doc", "docs", "spec", "readme", "round", "md", "markdown"}
_EFFORT_WEIGHTS = {"ultra": 4, "xhigh": 3, "high": 2, "medium": 1, "low": 0}


def milliseconds(seconds):
    return max(0, int(round(seconds * 1000)))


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


def _preferred_option_ids(core, scope, task, options):
    if task.get("current_chain_id"):
        try:
            chain = core.store.get(scope, "chain", task["current_chain_id"])
        except DeliveryError as error:
            if error.code != "NOT_FOUND":
                raise
        else:
            if (chain.get("task_revision") == task["task_revision"]
                    and isinstance(chain.get("options"), list) and type(chain.get("cursor")) is int
                    and 0 <= chain["cursor"] < len(chain["options"])):
                active = chain["options"][chain["cursor"]].get("option_id")
                if active in options:
                    return [active, *(oid for oid in options if oid != active)]
    return list(options)


def _lease_family(core, option, lease):
    harness = option["entry"]["harness"]
    observed_family = core.harness_family(option) or harness
    family = HARNESS_FAMILY_ALIASES.get(observed_family, observed_family)
    caller = lease.get("caller_harness")
    same_family = HARNESS_FAMILY_ALIASES.get(caller, caller) == family
    if lease.get("execution_mode") == "native_lease" and not same_family:
        raise DeliveryError("INPUT_INVALID", "native_lease requires caller_harness to match the selected harness family",
                            details={"field_path": "/caller_harness"})
    return family, same_family


def prepare_dispatch(core, scope, payload, daemon_managed, *, caller, batch_member=False, lease=None):
    task, project = core.task(scope, payload["task_id"]), core.project(scope)
    wp = payload.get("workspace_prepare")
    if wp is not None:
        require(isinstance(wp, dict) and wp.keys() == {"branch", "base_commit"}
                and all(isinstance(value, str) and value.strip() for value in wp.values()),
                "INPUT_INVALID", "Workspace preparation requires branch and base_commit")
        require(_GIT_SHA_RE.fullmatch(wp["base_commit"]), "INPUT_INVALID",
                "Use the full immutable Git commit ID for the worktree base")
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
    invocation = payload.get("invocation")
    if isinstance(invocation, dict) and invocation.get("mode") == "cli":
        allowed = {"mode", "adapter", "harness_family", "allow_nested_subagents", "binary"}
        adapter = invocation.get("adapter")
        policy = project.get("policy") or {}
        raw_allowed = policy.get("allow_raw_cli_invocation") is True
        if raw_allowed and "argv" in invocation and "adapter" not in invocation:
            allowed.add("argv")
        else:
            require(isinstance(adapter, str) and adapter in ADAPTERS, "LAUNCH_PLAN_INVALID",
                    "Select a known managed CLI adapter")
            # The legacy stdio wrapper is an explicit local operator execution path.
            if adapter == "stdio_file" and caller.role == "operator" and invocation.get("harness_family") == "stdio":
                allowed.add("command")
        require(invocation.keys() <= allowed, "LAUNCH_PLAN_INVALID", "Unknown CLI invocation fields")
        if invocation.get("binary") is not None:
            binary = invocation["binary"]
            require(safe_flag_value(binary) and adapter in _DEFAULT_BINARY_BY_ADAPTER,
                    "LAUNCH_PLAN_INVALID", "Use the managed adapter executable")
            default = _DEFAULT_BINARY_BY_ADAPTER[adapter]
            resolved = _resolve_executable(default, adapter, None)
            operator_binary_ok = (
                ((caller.role == "operator" and not caller.delegated) or raw_allowed)
                and Path(binary).is_absolute()
                and Path(binary).is_file()
                and os.access(binary, os.X_OK)
            )
            require(
                binary.strip() == default
                or (resolved is not None and Path(binary).is_absolute() and Path(binary).resolve() == resolved)
                or operator_binary_ok,
                "LAUNCH_PLAN_INVALID",
                "Use the managed adapter executable",
            )
    candidates = core.candidates(task["role"], payload["config_groups"], project=project, task=task,
                                 constraints=payload.get("constraints"))
    cross = len(candidates["config_groups"]) > 1
    require(not cross or (payload.get("allow_cross_group") is True and (project.get("policy") or {}).get("allow_cross_group") is True),
            "PERMISSION_REQUIRED", "Cross-group fallback is not authorized")
    options = {candidate["option_id"]: candidate for candidate in candidates["candidates"]}
    if "ordered_option_ids" in payload:
        option_ids = payload["ordered_option_ids"]
        require(_strings(option_ids) and len(option_ids) > 0 and len(set(option_ids)) == len(option_ids),
                "INPUT_INVALID", "Unique nonempty option chain required")
    else:
        option_ids = _preferred_option_ids(core, scope, task, options)
        require(option_ids, "RESOURCE_UNAVAILABLE", "No available role candidates")
    require(all(option_id in options for option_id in option_ids),
            "RESOURCE_UNAVAILABLE", "Chain must contain available role candidates")
    per_candidate = payload.get("max_attempts_per_candidate", 3)
    require(type(per_candidate) is int and per_candidate > 0, "INPUT_INVALID", "Positive candidate attempt limit required")
    chain_limit = len(option_ids) * per_candidate
    requested_limit = payload.get("max_total_attempts", chain_limit)
    require(type(requested_limit) is int and requested_limit > 0, "INPUT_INVALID", "Positive total attempt limit required")
    maximum = min(chain_limit, requested_limit)
    option = options[option_ids[0]]
    entry = option["entry"]
    if lease is not None:
        harness = entry["harness"]
        family, same_family = _lease_family(core, option, lease)
        if same_family and lease.get("execution_mode") != "cli_sandbox":
            native_tool = "spawn_agent" if family == "codex" else "subagent" if family == "dsh" else "invoke_subagent"
            invocation = {"mode": "native", "harness_family": family, "arguments": {"task_id": task["task_id"]},
                          "tool": native_tool}
        else:
            adapter = _ADAPTER_BY_HARNESS.get(harness) or _ADAPTER_BY_HARNESS.get(family)
            require(adapter is not None, "CAPABILITY_UNSUPPORTED", "Selected harness has no managed sandbox adapter")
            invocation = {"mode": "cli", "adapter": adapter, "harness_family": family}
            if adapter == "codex_exec" and "allow_nested_subagents" in entry:
                invocation["allow_nested_subagents"] = entry["allow_nested_subagents"]
    if invocation is None:
        harness = entry["harness"]
        adapter = _ADAPTER_BY_HARNESS.get(harness)
        invocation = ({"mode": "cli", "adapter": adapter, "harness_family": harness} if adapter else
                      {"mode": "native", "tool": "invoke_subagent", "arguments": {"task_id": task["task_id"]},
                       "harness_family": harness})
        if adapter == "codex_exec" and "allow_nested_subagents" in entry:
            invocation["allow_nested_subagents"] = entry["allow_nested_subagents"]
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
    _check_dispatch_base(core, scope, task, wp)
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
    return (candidates["candidate_set_id"], option_ids, reserve, context, maximum, workspace_version, batch_member)


def launch_payload(scope, attempt, prefix):
    return {"scope_id": scope, "request_id": f"{prefix}:{attempt['attempt_id']}", "attempt_id": attempt["attempt_id"],
            "expected_revision": attempt["revision"], "ticket": attempt["ticket"], "plan_digest": attempt["plan_digest"],
            **({"run_id": attempt["run_id"]} if "run_id" in attempt else {})}


def _check_dispatch_base(core, scope, task, workspace_prepare, *, error_code="DEPENDENCY_UNSATISFIED"):
    if (task["role"] != "develop" or task["kind"] != "change"
            or task.get("deliver_to") != "local" or task.get("policy_revalidation")
            or not workspace_prepare or not workspace_prepare.get("base_commit")
            or not task.get("oracle_ref")):
        return
    try:
        oracle = core.store.get(scope, "oracle", task["oracle_ref"])
    except DeliveryError:
        return
    if (not _is_frozen_oracle(oracle)
            or oracle.get("effective_specs_digest") != task.get("effective_specs_digest")
            or task["task_id"] not in (oracle.get("task_ids") or [])):
        return
    author = None
    for kind in ("attempt", "historical_attempt"):
        try:
            author = core.store.get(scope, kind, oracle["author_attempt_id"])
            break
        except DeliveryError:
            continue
    test_task = None
    if isinstance(author, dict) and author.get("task_id"):
        try:
            candidate = core.task(scope, author["task_id"])
            if (candidate["role"] == "test" and candidate["kind"] == "verification"
                    and candidate.get("worktree_base_commit")):
                test_task = candidate
        except DeliveryError:
            pass
    if test_task is None:
        test_task = next(
            (
                candidate for candidate in core.store.find(scope, "task")
                if (candidate.get("role"), candidate.get("kind")) == ("test", "verification")
                and candidate.get("state") not in {"SUPERSEDED", "CANCELLED"}
                and candidate.get("oracle_ref") == oracle["oracle_id"]
                and candidate.get("worktree_base_commit")
            ),
            None,
        )
    if test_task is None:
        return
    test_base = test_task.get("worktree_base_commit")
    dev_base = workspace_prepare["base_commit"]
    if test_base and test_base.lower() != dev_base.lower():
        details = {"expected_base_commit": test_base, "provided_base_commit": dev_base,
                   "oracle_test_task_id": test_task["task_id"],
                   "recoverable_action": f"Re-dispatch Develop with workspace_prepare.base_commit={test_base}."}
        if local_verification.completed_local_output(test_task):
            details["recovery_command"] = _baseline_retry_command(core.project(scope), test_task, dev_base)
        raise DeliveryError(
            error_code, "Test and Develop outputs must share a Git base",
            details=details,
        )


def task_dispatch(core, scope, payload, caller, prepared, *, lease=None):
    candidate_set, option_ids, reserve, context, maximum, _, batch_member = prepared
    chain = core.subagent_plan_chain(scope, {
        "selection_reason": "task.dispatch",
        "max_attempts_per_candidate": 3,
        **payload,
        "max_total_attempts": maximum,
        "expected_revision": reserve["expected_revision"],
        "ordered_option_ids": option_ids,
        "source_candidate_set_id": candidate_set,
    }, caller, reuse_current_chain=True)
    attempt = core.subagent_reserve(scope, {**reserve, "chain_id": chain["chain_id"]}, caller,
                                    prepared_context=context, require_admission=batch_member)
    if lease is not None:
        return _grant_lease(core, scope, caller, attempt, lease)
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


def _dispatch_priority(task):
    efforts = resource_admission_inputs(None, task)["constraints"].get("effort", [])
    weight = max((_EFFORT_WEIGHTS.get(effort, 1.5) for effort in efforts), default=1.5)
    return -weight, (task["role"], task["kind"]) != ("develop", "change")


def lease_dispatch_priority(task):
    return _dispatch_priority(task)[0], task["role"] != "test", task["task_id"]


def _grant_lease(core, scope, caller, attempt, lease):
    aid = attempt["attempt_id"]
    native = attempt["invocation"]["mode"] == "native"
    attempt.update(lease_id=str(uuid.uuid4()), lease_expires_at=time.time() + lease["lease_ttl_seconds"],
                   execution_mode="native_lease" if native else "cli_sandbox", lease_owner=caller.identity)
    if native:
        folder = _normalize_darwin_system_prefix(core.store.root) / "projects" / digest(scope) / "prompts"
        require(not any(path.is_symlink() for path in (*reversed(folder.parents), folder)),
                "WORKSPACE_CONFLICT", "Launch prompt directory cannot use symlinks")
        context = json.loads(core.store.object_get(scope, attempt["context_ref"]))
        oracle_text = None
        if oracle_ref := context["inputs"].get("oracle_id"):
            oracle = core.store.get(scope, "oracle", oracle_ref)
            _, oracle_text, _, _ = _resolve_oracle_document(
                core.store, scope, oracle, max_chars=8000, reference_dir=folder, strip_workpacks=True,
            )
        prompt = f"Work in this isolated checkout: {attempt['workspace']}\n\n" + _build_prompt(context, oracle_text)
        for task in core.store.find(scope, "task"):
            if (task["task_id"] != attempt["task_id"] and (workspace := task.get("workspace"))
                    and workspace != attempt["workspace"]):
                prompt = prompt.replace(workspace, "[isolated worktree]")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        prompt_path = folder / f"{aid}.md"
        fd = os.open(prompt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(prompt)
        attempt["launch_prompt_path"] = str(prompt_path)
        tool = attempt["invocation"]["tool"]
        isolation = {"fork_turns": "none"} if tool == "spawn_agent" else {"workspace": "share"}
        caller_family = HARNESS_FAMILY_ALIASES.get(lease.get("caller_harness"), lease.get("caller_harness"))
        if caller_family == "dsh":
            tool = "subagent"
            isolation = {"isolation": {"provider": "spawn", "workspace": attempt["workspace"]}}
        attempt["native_launch_hint"] = {"tool": tool, **isolation, "worktree": attempt["workspace"],
                                         "launch_prompt_path": str(prompt_path)}
        attempt = core.save(scope, "attempt", aid, attempt)
        attempt = core.subagent_begin(scope, launch_payload(scope, attempt, "lease-begin"), caller)
        attempt = core.subagent_bind(scope, {"attempt_id": aid, "expected_revision": attempt["revision"],
                                             "handle": {"native_lease": attempt["lease_id"]}}, caller)
    else:
        attempt = core.save(scope, "attempt", aid, attempt)
    fields = ("attempt_id", "lease_id", "task_id", "config_group", "execution_mode", "lease_expires_at",
              "launch_prompt_path", "native_launch_hint", "requested_model", "requested_effort")
    return {**{key: attempt[key] for key in fields if key in attempt}, "worktree": attempt["workspace"]}


def prepare_batch_dispatch(core, scope, payload, project, *, leasing=False):
    require(project["state"] == "EXECUTING" and project["control_status"] == "RUNNING",
            "STATE_CONFLICT", "Project is not dispatching")
    groups = payload["config_groups"]
    require(_strings(groups) and groups, "INPUT_INVALID", "Provide nonempty configuration groups")
    # Validate project-level group and constraint policy before selecting task-specific routes.
    resource_selection(project, None, None, groups, payload.get("constraints"))
    require(core.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source configured")
    capacity = _resource_summary(core)["groups"]
    require(capacity or (core.resource_status or {}).get("loaded"),
            "RESOURCE_CONFIG_UNAVAILABLE", "Load a valid resource configuration")
    require(all(group in capacity for group in groups), "RESOURCE_GROUP_UNKNOWN",
            "Configuration group is not present")
    remaining = {group: _batch_admission_capacity(core, group, capacity[group]) for group in groups}
    for field in ("max_tasks", "max_attempts_per_candidate", "max_total_attempts"):
        require(field not in payload or (type(payload[field]) is int and payload[field] > 0),
                "INPUT_INVALID", f"{field} must be positive")
    base = payload.get("base_commit")
    require(base is None or (isinstance(base, str) and bool(_GIT_SHA_RE.fullmatch(base))),
            "INPUT_INVALID", "Use a full Git base commit ID")
    if base:
        base = base.lower()

    tasks = core.store.find(scope, "task")
    attempts = core.store.find(scope, "attempt")
    oracles = core.store.find(scope, "oracle")
    eligible, _ = _ready_dispatch_tasks(core.store, project, tasks, oracles, attempts)
    if "task_ids" in payload:
        ids = payload["task_ids"]
        require(_strings(ids) and ids and all(tid == tid.strip() for tid in ids) and len(set(ids)) == len(ids),
                "INPUT_INVALID", "task_ids must contain distinct trimmed non-blank IDs")
        ready_by_id = {task["task_id"]: task for task in eligible}
        for tid in ids:
            core.task(scope, tid)
            require(tid in ready_by_id, "STATE_CONFLICT", f"Task {tid} is not eligible for dispatch")
        eligible = [ready_by_id[tid] for tid in ids]
    if leasing:
        eligible.sort(key=lease_dispatch_priority)
    elif "task_ids" not in payload:
        eligible.sort(key=_dispatch_priority)

    children, skipped, branches = [], [], None
    limit = payload.get("max_grants", payload.get("max_tasks", len(eligible)))
    shared_fields = {key: payload[key] for key in ("constraints", "max_total_attempts", "max_attempts_per_candidate")
                     if key in payload}
    for task in eligible:
        tid = task["task_id"]
        if len(children) >= limit:
            skipped.append({"task_id": tid, "reason": "CAPACITY_LIMITED" if leasing else "max_tasks"})
            continue
        allowed_groups = resource_admission_inputs(project, task)["config_groups"]
        candidate_groups = [
            group for group in groups
            if remaining[group] > 0 and (allowed_groups is None or group in allowed_groups)
        ]
        if not candidate_groups:
            has_allowed_group = any(allowed_groups is None or group in allowed_groups for group in groups)
            reason = ("CAPACITY_LIMITED" if has_allowed_group else "RESOURCE_UNAVAILABLE") if leasing else "capacity_or_group_unavailable"
            skipped.append({"task_id": tid, "reason": reason})
            continue
        candidates = core.candidates(task["role"], candidate_groups, project=project, task=task,
                                     constraints=payload.get("constraints"))["candidates"]
        if not candidates:
            skipped.append({"task_id": tid, "reason": "RESOURCE_UNAVAILABLE"})
            continue
        group = candidates[0]["config_group"]
        if leasing and payload.get("execution_mode") == "native_lease":
            options = {option["option_id"]: option for option in candidates if option["config_group"] == group}
            selected_id = _preferred_option_ids(core, scope, task, options)[0]
            _lease_family(core, options[selected_id], payload)
        children.append({"scope_id": scope, "run_id": stages.run_id(project), "task_id": tid,
                         "request_id": f"{payload['request_id']}:{tid}",
                         "expected_revision": task["task_revision"], "config_groups": [group], **shared_fields})
        remaining[group] -= 1

    by_id = {task["task_id"]: task for task in eligible}
    selected = [by_id[child["task_id"]] for child in children]
    needs_ws_tasks = [task for task in selected if _needs_dispatch_workspace(task) or leasing and not task.get("workspace")]
    needs_ws_ids = {task["task_id"] for task in needs_ws_tasks}
    existing_bases = {
        task["worktree_base_commit"].lower()
        for task in selected
        if task["task_id"] not in needs_ws_ids and isinstance(task.get("worktree_base_commit"), str)
        and task["worktree_base_commit"].strip()
    }
    workspace = project["workspace"]
    if base is None:
        frozen_bases = {
            commit.lower() for task in selected
            if (task["task_id"] in needs_ws_ids or task.get("worktree_base_commit"))
            and (commit := _frozen_oracle_test_base(task, tasks, oracles, attempts))
        }
        require(len(frozen_bases) <= 1, "DEPENDENCY_UNSATISFIED", "Batch tasks require different Oracle Test bases")
        require(len(existing_bases) <= 1, "WORKSPACE_CONFLICT", "Batch tasks already use different Git bases")
        if frozen_bases and existing_bases and frozen_bases != existing_bases:
            existing_base = next(iter(existing_bases))
            for task in selected:
                _check_dispatch_base(core, scope, task, {"base_commit": existing_base}, error_code="WORKSPACE_CONFLICT")
            raise DeliveryError("WORKSPACE_CONFLICT", "Existing task worktree base differs from Oracle Test base")
        base = next(iter(frozen_bases), None) or next(iter(existing_bases), None)
        if base is None and needs_ws_tasks:
            base = _target_branch_head(workspace, project["target_branch"])
            require(base, "WORKSPACE_BASE_UNAVAILABLE", "The target branch has no local Git head")
    for child, task in zip(children, selected):
        if task["task_id"] not in needs_ws_ids:
            existing_base = task.get("worktree_base_commit")
            if isinstance(existing_base, str) and existing_base.strip() and base is not None:
                if existing_base.lower() != base.lower():
                    _check_dispatch_base(core, scope, task, {"base_commit": existing_base}, error_code="WORKSPACE_CONFLICT")
                _check_dispatch_base(core, scope, task, {"base_commit": base})
                require(existing_base.lower() == base.lower(), "WORKSPACE_CONFLICT",
                        f"Task {task['task_id']} already uses a different Git base")
            continue
        if branches is None:
            refs = _git_readonly(workspace, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads/")
            require(refs and refs.returncode == 0, "WORKSPACE_REQUIRED", "Cannot read local Git branches")
            branches = set(refs.stdout.splitlines())
        normal = f"coco/{task['task_id']}"
        branch = next((name for name in (normal, f"{normal}-r{task['task_revision']}")
                       if not any(name == ref or name.startswith(ref + "/") or ref.startswith(name + "/")
                                  for ref in branches)), None)
        require(branch, "WORKSPACE_CONFLICT", f"No available branch for task {task['task_id']}")
        branches.add(branch)
        child["workspace_prepare"] = {"branch": branch, "base_commit": base}
        _check_dispatch_base(core, scope, task, child["workspace_prepare"])
    return {"children": children, "skipped": skipped}


def wait_timeout(payload):
    timeout = payload.get("timeout_seconds", 30.0)
    require(0 <= timeout <= 1800, "INPUT_INVALID", "timeout_seconds must be 0..1800")
    return timeout


def project_wait(core, scope, payload, caller):
    include_authority = payload.get("include_authority", False)
    require(not (scope == "authority" or bool(include_authority)) or (caller.role == "operator" and not caller.delegated),
            "PERMISSION_REQUIRED", "Authority events require operator access")
    include_brief = bool(payload.get("include_brief", False))
    if include_brief:
        require(scope != "authority", "INPUT_INVALID", "include_brief cannot be used with authority scope")
        core.authorize(caller, scope, "project.brief")
    wait_timeout(payload)
    limit = payload.get("limit", 100)
    require(type(limit) is int and 1 <= limit <= 500, "INPUT_INVALID", "limit must be 1..500")
    filters = [payload.get(key, []) for key in ("event_types", "task_ids", "attempt_ids")]
    require(all(_strings(values) for values in filters), "INPUT_INVALID", "Event filters require string arrays")
    kinds, tasks, attempts = map(set, filters)
    session_id = payload.get("session_id")
    ack_consumed = bool(payload.get("ack_consumed", False))
    wave_job_id = payload.get("wave_job_id")
    verification_id = payload.get("verification_id")
    if wave_job_id is not None:
        require(isinstance(wave_job_id, str) and bool(wave_job_id.strip()) and wave_job_id == wave_job_id.strip(),
                "INPUT_INVALID", "wave_job_id must be a trimmed non-blank string")
        require(scope != "authority", "INPUT_INVALID", "wave_job_id requires a project scope")
    if verification_id is not None:
        require(isinstance(verification_id, str) and bool(verification_id.strip())
                and verification_id == verification_id.strip(),
                "INPUT_INVALID", "verification_id must be a trimmed non-blank string")
        require(scope != "authority", "INPUT_INVALID", "verification_id requires a project scope")
    if wave_job_id is not None and verification_id is not None:
        raise DeliveryError("INPUT_INVALID", "wave_job_id and verification_id cannot be combined",
                            details={"field_path": "/verification_id"})
    if "wait_for" in payload:
        wait_for = payload["wait_for"]
    elif wave_job_id is not None:
        wait_for = "wave_terminal"
    elif verification_id is not None:
        wait_for = "verification_terminal"
    else:
        wait_for = "any"
    if wait_for not in {"any", "task_terminal", "wave_terminal", "verification_terminal"}:
        raise DeliveryError(
            "INPUT_INVALID",
            "wait_for must be any, task_terminal, wave_terminal or verification_terminal",
            details={"field_path": "/wait_for"},
        )
    if wave_job_id is not None and wait_for != "wave_terminal":
        raise DeliveryError("INPUT_INVALID", "wave_job_id requires wait_for=wave_terminal",
                            details={"field_path": "/wait_for"})
    if verification_id is not None and wait_for != "verification_terminal":
        raise DeliveryError("INPUT_INVALID", "verification_id requires wait_for=verification_terminal",
                            details={"field_path": "/wait_for"})
    wave = wait_for == "wave_terminal"
    verif = wait_for == "verification_terminal"
    task_term = wait_for == "task_terminal"
    terminal = wave or verif or task_term
    if terminal and ack_consumed:
        raise DeliveryError("INPUT_INVALID", f"{wait_for} cannot be combined with ack_consumed",
                            details={"field_path": "/wait_for"})
    if ack_consumed:
        require(bool(session_id), "INPUT_INVALID", "ack_consumed requires session_id")
        require(not (kinds or tasks or attempts), "INPUT_INVALID",
                "ack_consumed cannot be combined with event filters")
    event_filter = kinds or None
    if wave or task_term:
        event_filter = (TASK_TERMINAL_EVENTS & kinds) if kinds else TASK_TERMINAL_EVENTS
    elif verif:
        event_filter = (VERIFICATION_TERMINAL_EVENTS & kinds) if kinds else VERIFICATION_TERMINAL_EVENTS
    db = core.store.db
    with _transaction(db, write=False):
        target_wave = core.store.get(scope, "wave_job", wave_job_id) if wave_job_id is not None else None
        current_run_id = None
        if scope != "authority":
            project_row = local_verification._find(core.store, scope, "project", scope)
            if project_row is not None:
                current_run_id = stages.run_id(project_row)
        run_waves = [
            job for job in core.store.find(scope, "wave_job")
            if job.get("run_id") == current_run_id
        ] if current_run_id is not None else []
        running_waves = [job for job in run_waves if job.get("status") == "RUNNING"]
        session = core._owned_session(scope, session_id, caller) if session_id else None
        if "after_cursor" in payload:
            cursor = payload["after_cursor"]
        elif session is not None:
            cursor = session["consumed_cursor"]
        elif target_wave is not None:
            cursor = int(target_wave.get("start_cursor", 0))
        elif wave and running_waves:
            cursor = min(int(job.get("start_cursor", 0)) for job in running_waves)
        else:
            cursor = 0
        require(type(cursor) is int and cursor >= 0, "INPUT_INVALID", "Nonnegative cursor required")
        scopes = (scope, "authority" if include_authority else scope)
        global_last = db.execute("SELECT max(seq) FROM events").fetchone()[0]
        last = db.execute("SELECT max(seq) FROM events WHERE scope IN (?,?)", scopes).fetchone()[0]
        gap = cursor > 0 and (
            global_last is None
            or cursor > global_last
            or db.execute("SELECT 1 FROM events WHERE seq=?", (cursor,)).fetchone() is None
        )
        target_attempts = None
        target_dispatched = False
        target_pending_tasks = frozenset()
        other_wave_attempts = frozenset()
        if target_wave is not None:
            target_dispatched = bool(target_wave.get("dispatched"))
            target_attempts = {
                *(target_wave.get("watched_attempt_ids") or ()),
                *(grant["attempt_id"] for grant in (target_wave.get("dispatch") or {}).get("granted", ())),
            }
            target_pending_tasks = frozenset((target_wave.get("dispatch") or {}).get("pending_task_ids") or ())
            if not target_dispatched:
                other_wave_attempts = frozenset(
                    aid
                    for other in run_waves
                    if other["wave_job_id"] != wave_job_id
                    for aid in (
                        *(other.get("watched_attempt_ids") or ()),
                        *(grant["attempt_id"] for grant in (other.get("dispatch") or {}).get("granted", ())),
                    )
                )
        events, intervention = [], False
        if not gap:
            for row in db.execute("SELECT seq,kind,data FROM events WHERE scope IN (?,?) AND seq>? ORDER BY seq",
                                  (*scopes, cursor)):
                if event_filter is not None and row["kind"] not in event_filter:
                    continue
                data = json.loads(row["data"])
                if (wave or task_term) and data.get("auxiliary") is True:
                    continue
                if verif and verification_id is not None and data.get("verification_id") != verification_id:
                    continue
                if target_wave is not None:
                    aid = data.get("attempt_id") or data.get("operation_id")
                    tid = data.get("task_id")
                    if target_dispatched:
                        if aid:
                            if aid not in target_attempts:
                                continue
                        elif tid not in {
                            grant["task_id"] for grant in (target_wave.get("dispatch") or {}).get("granted", ())
                        }:
                            continue
                    else:
                        if aid in target_attempts:
                            pass
                        elif aid:
                            if aid in other_wave_attempts:
                                continue
                            att = local_verification._find(core.store, scope, "attempt", aid)
                            if (
                                att is None
                                or att.get("task_id") not in target_pending_tasks
                                or (att.get("created_at") or 0) < (target_wave.get("created_at") or 0)
                            ):
                                continue
                        elif tid not in target_pending_tasks:
                            continue
                if ((not tasks or data.get("task_id") in tasks)
                        and (not attempts or (data.get("attempt_id") or data.get("operation_id")) in attempts)):
                    if len(events) < limit:
                        events.append({"seq": row["seq"], "kind": row["kind"], "data": data})
                    intervention |= wave and row["kind"] in URGENT_INTERVENTION_EVENTS
                    if len(events) == limit and (not wave or intervention):
                        break
        latest = max(last or 0, global_last or 0) if gap else (last or 0)
        next_cursor = events[-1]["seq"] if events else (latest if gap else cursor)
        if verif:
            already_persisted = (
                verification_id is not None
                and scope != "authority"
                and local_verification._find(core.store, scope, local_verification.KIND, verification_id) is not None
            )
            verif_in_flight = (
                core.has_active_verification(scope)
                or any(job.get("auto_verify") is True for job in running_waves)
                or any(
                    job.get("status") in {"QUEUED", "RUNNING"}
                    and str(job.get("command") or "").startswith("verification.")
                    for job in core.store.find(scope, "job")
                )
            )
            ready = bool(events)
            idle = (not gap) and (not ready) and (already_persisted or not verif_in_flight)
        elif wave:
            if target_wave is not None:
                wave_running = target_wave.get("status") == "RUNNING"
                attempts_open = (wave_running and not target_dispatched) or any(
                    not attempt.get("auxiliary") and stages.attempt_open(attempt)
                    for attempt in core.store.find(scope, "attempt")
                    if attempt["attempt_id"] in target_attempts
                )
            else:
                wave_running = bool(running_waves)
                attempts_open = any(
                    not attempt.get("auxiliary") and stages.attempt_open(attempt)
                    for attempt in core.store.find(scope, "attempt")
                )
            ready = intervention
            idle = (not gap) and (not wave_running) and (not attempts_open)
        elif task_term:
            ready = bool(events)
            idle = (not events) and (not gap) and not any(
                not attempt.get("auxiliary") and attempt["state"] in _IN_FLIGHT_ATTEMPTS
                for attempt in core.store.find(scope, "attempt")
            )
        else:
            ready = bool(events)
            idle = False
    if events and session_id and ack_consumed:
        with _transaction(db, write=True):
            latest_session = core._owned_session(scope, session_id, caller)
            if next_cursor > latest_session["consumed_cursor"]:
                core.save(scope, "session", session_id, {**latest_session, "consumed_cursor": next_cursor})
    result = {"scope_id": scope, "events": events, "after_cursor": cursor, "next_cursor": next_cursor,
              "latest_cursor": max(latest, next_cursor), "matched": bool(events),
              "timed_out": not ready and not gap and not idle, "idle": idle,
              "gap_detected": gap, "snapshot_required": gap, "stopped": False}
    if include_brief:
        result["brief"] = project_brief(core, scope, {"scope_id": scope})
    return result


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


def _attempt_error_summary(attempt):
    result = attempt.get("result_error")
    if isinstance(result, dict):
        result_parts = [str(result[key]) for key in ("code", "message") if result.get(key)]
        details = result.get("details")
        if details:
            result_parts.append(canonical(details) if isinstance(details, (dict, list)) else str(details))
        result = ": ".join(result_parts)
    parts = [str(value) for value in (result, attempt.get("error")) if value]
    cleaned = _brief_view(" | ".join(parts))
    # Remove credential assignments and dangling credential labels so later redaction
    # of shell-quoted JSON cannot reinterpret its escaped quotes as a fresh credential value.
    encoded = _NAMED_CREDENTIAL.sub(b"[REDACTED]", cleaned.encode("utf-8"))
    encoded = _DANGLING_CREDENTIAL.sub(b"[REDACTED]", encoded)
    cleaned = encoded.decode("utf-8")
    return " ".join(cleaned.split())[:1200]


def uses_semaphore_slot(attempt):
    return stages.attempt_active(attempt) and not attempt.get("native_lease_expired_at")


def _resource_summary(core):
    status = core.resource_status if isinstance(core.resource_status, dict) else {}
    snapshot = status.get("snapshot") if isinstance(status.get("snapshot"), dict) else None
    all_attempts = core.store.all("attempt")
    active_count = sum(1 for _, a in all_attempts if uses_semaphore_slot(a))
    queued_count = sum(1 for _, a in all_attempts if a.get("state") == "QUEUED")
    groups = {}
    if snapshot is not None:
        for name, group in (snapshot.get("groups") or {}).items():
            g_attempts = [a for _, a in all_attempts if a.get("config_group") == name]
            reserved = sum(1 for a in g_attempts if a.get("state") == "RESERVED")
            confirmed_active = sum(1 for a in g_attempts if a.get("state") in {"RUNNING", "WAITING_INPUT", "CANCEL_REQUESTED"}
                                   and uses_semaphore_slot(a))
            unknown_active = sum(1 for a in g_attempts if a.get("state") in {"STARTING", "SUSPECT", "LOST"} and uses_semaphore_slot(a))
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


def _batch_admission_capacity(core, group, info):
    available = info["available_for_admission"]
    if available and info["queued"] and any(
        attempt["state"] == "QUEUED" for _, attempt in core._eligible_waiters(group)
    ):
        return 0
    return available


def _brief_batch_groups(core, project, tasks, groups):
    if len(tasks) < 2 or core.resources is None:
        return []
    remaining = {
        group: _batch_admission_capacity(core, group, info)
        for group, info in groups.items()
        if info.get("enabled", True) and _batch_admission_capacity(core, group, info) > 0
    }
    if sum(remaining.values()) < 2:
        return []
    matched_groups = []
    admitted = 0
    for task in tasks:
        allowed = resource_admission_inputs(project, task)["config_groups"]
        candidate_groups = [
            group for group in remaining
            if remaining[group] > 0 and (allowed is None or group in allowed)
        ]
        if not candidate_groups:
            continue
        try:
            candidates = core.candidates(task["role"], candidate_groups, project=project, task=task)["candidates"]
        except (DeliveryError, ResourceError):
            continue
        if not candidates:
            continue
        group = candidates[0]["config_group"]
        remaining[group] -= 1
        admitted += 1
        if group not in matched_groups:
            matched_groups.append(group)
    return matched_groups if admitted >= 2 else []


def _cli_command(command, payload_dict):
    encoded = json.dumps(payload_dict, ensure_ascii=False, separators=(",", ":"))
    return f"deliveryctl {command} --payload {shlex.quote(encoded)}"


def _brief_request_id(action, scope, run_id, *parts):
    binding = ":".join(quote(str(part), safe="") for part in (scope, run_id, *parts))
    return f"brief-{action}:{binding}"


def _baseline_retry_command(project, test_task, target_head):
    scope, run_id = project["project_id"], stages.run_id(project)
    task_id, revision = test_task["task_id"], test_task["revision"]
    return _cli_command("task.retry", {
        "scope_id": scope, "run_id": run_id, "task_id": task_id, "expected_revision": revision,
        "request_id": _brief_request_id("align-shared-baseline", scope, run_id, task_id, f"r{revision}", target_head),
        "reason": f"在 Git 基线 {target_head} 上重新运行独立测试",
        "reopen_completed_local": True, "fresh_workspace": True,
    })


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


def visual_review_required(verification, project, active_tasks, oracles):
    if not local_verification.screenshot_receipts(verification):
        return False
    bound_refs = {task.get("oracle_ref") for task in active_tasks}
    for oracle in oracles:
        if oracle["oracle_id"] == verification.get("oracle_id") and _is_frozen_oracle(oracle) and oracle.get("design_brief"):
            return True
    return any(
        oracle["oracle_id"] in bound_refs and _is_frozen_oracle(oracle)
        and oracle.get("effective_specs_digest") == project.get("effective_specs_digest")
        and oracle.get("design_brief") for oracle in oracles
    )


def oracle_bindable(oracle):
    return (oracle.get("state") == "frozen" and not oracle.get("blocking_reasons")
            and (oracle.get("review") or {}).get("outcome") == "accepted")


def oracle_author_current(oracle, attempt, task):
    return (attempt.get("state") == "SUCCEEDED" and task.get("role") == "test"
            and task.get("state") not in {"CANCELLED", "SUPERSEDED"}
            and not task.get("pending_change_id")
            and task.get("task_revision") == attempt.get("task_revision") and not task.get("policy_revalidation")
            and task.get("effective_specs_digest") == oracle["effective_specs_digest"])


def oracle_input_digest(task):
    current = changes.oracle_input_digest(task)
    binding = task.get("effort_oracle_binding")
    if binding and binding["current"] == current:
        return binding["reviewed"]
    return current


def oracle_bind_target_current(oracle, task, open_attempt_tasks=None, *, allow_amended_tasks=False):
    if ((task.get("role"), task.get("kind")) not in {("develop", "change"), ("test", "verification")}
            or task.get("state") not in {"PLANNED", "READY"}
            or (open_attempt_tasks is not None and task.get("task_id") in open_attempt_tasks)
            or task.get("oracle_ref") not in (None, oracle.get("oracle_id"))
            or task.get("pending_change_id") or task.get("policy_revalidation")
            or task.get("effective_specs_digest") != oracle["effective_specs_digest"]):
        return False
    input_digests = oracle.get("task_input_digests") or {}
    task_id = task["task_id"]
    return allow_amended_tasks or task_id not in input_digests or input_digests[task_id] == oracle_input_digest(task)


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


def _ready_dispatch_tasks(store, project, tasks, oracles, attempts):
    eligible, unpinned = [], []
    if project.get("state") != "EXECUTING" or project.get("control_status", "RUNNING") != "RUNNING":
        return eligible, unpinned
    task_by_id = {task["task_id"]: task for task in tasks}
    oracles_by_id = {oracle["oracle_id"]: oracle for oracle in oracles}
    open_tasks = {attempt["task_id"] for attempt in attempts
                  if attempt.get("task_id") is not None and stages.attempt_open(attempt)}
    for task in tasks:
        if (task["state"] != "READY" or task.get("pending_change_id") or task.get("policy_revalidation")
                or task["task_id"] in open_tasks):
            continue
        if not all(dep in task_by_id and dependency_satisfied(task_by_id[dep], task)
                   for dep in (task.get("dependencies") or [])):
            continue
        if _oracle_required(store, project, task) and not _task_has_frozen_oracle(task, oracles_by_id):
            unpinned.append(task)
        else:
            eligible.append(task)
    eligible.sort(key=_ready_task_sort_key)
    return eligible, unpinned


def _needs_dispatch_workspace(task):
    return not task.get("workspace") and (
        task["kind"] in {"change", "document"} or bool(task["owned_paths"])
        or (task["role"], task["kind"]) == ("test", "verification"))


def _develop_task_ids(record):
    return record.get("develop_task_ids") or [record.get("develop_task_id")]


def _matching_verifications(verifications, dev_task):
    def matches(record):
        ids = _develop_task_ids(record)
        attempt_ids = record.get("develop_attempt_ids") or [record.get("develop_attempt_id")]
        output_refs = record.get("develop_output_refs") or [record.get("develop_output_ref")]
        task_id = dev_task["task_id"]
        attempt = dev_task.get("current_attempt_id")
        output = dev_task.get("output_manifest_ref")
        for tid, attempt_id, output_ref in zip(ids, attempt_ids, output_refs):
            if tid == task_id:
                if record.get("develop_task_ids") and attempt_id and output_ref:
                    return (attempt, output) == (attempt_id, output_ref)
                if attempt and attempt_id:
                    return attempt == attempt_id
                return bool(output and output == output_ref)
        return False

    return [record for record in verifications if matches(record)]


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


def _frozen_oracle_test_base(target_task, tasks, oracles, attempts):
    oracle = next((row for row in oracles if row.get("oracle_id") == target_task.get("oracle_ref")
                   and _is_frozen_oracle(row)), None)
    if not oracle:
        return None
    author_id = oracle.get("author_attempt_id")
    author = next((row for row in attempts if row.get("attempt_id") == author_id), None)
    for task in tasks:
        if ((author and task["task_id"] == author["task_id"]
             or author_id and task.get("current_attempt_id") == author_id)
                and (task.get("role"), task.get("kind")) == ("test", "verification")
                and task.get("worktree_base_commit")):
            return task["worktree_base_commit"]
    return next((task["worktree_base_commit"] for task in tasks
                 if (task.get("role"), task.get("kind")) == ("test", "verification")
                 and task["state"] not in {"SUPERSEDED", "CANCELLED"}
                 and task.get("oracle_ref") == oracle["oracle_id"] and task.get("worktree_base_commit")), None)


def _default_base_commit(project, tasks, target_task=None, oracles=(), verifications=(), attempts=()):
    if target_task:
        if base := _frozen_oracle_test_base(target_task, tasks, oracles, attempts):
            return base
        for other in tasks:
            if (other["task_id"] != target_task["task_id"]
                    and other.get("state") not in {"DONE", "SUPERSEDED", "CANCELLED"}
                    and other.get("run_id") == target_task.get("run_id")
                    and {other.get("role"), target_task.get("role")} == {"test", "develop"}
                    and other.get("kind") in {"verification", "change"}
                    and other.get("worktree_base_commit")):
                return other["worktree_base_commit"]
        if target_task.get("fresh_workspace_reset") and target_task.get("reopen_completed_local"):
            if head := _target_branch_head(project["workspace"], project["target_branch"], fallback_to_head=True):
                return head
    workspace = project.get("workspace")
    for record in reversed(verifications):
        if record.get("status") == "PASSED" and record.get("develop_commit"):
            head = _target_branch_head(workspace, project.get("target_branch") or "main")
            commit = record["develop_commit"]
            return head if _commit_integrated(workspace, head, commit) else commit
    for task in tasks:
        base = task.get("worktree_base_commit")
        if isinstance(base, str) and base.strip():
            return base
    workspace = project.get("workspace")
    proc = _git_readonly(workspace, "rev-parse", "HEAD")
    if proc and proc.returncode == 0:
        sha = proc.stdout.strip()
        if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", sha):
            return sha
    return "<base-commit>"


def _git_readonly(workspace, *args):
    if not isinstance(workspace, str) or not workspace.strip():
        return None
    env = {
        **os.environ,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    try:
        return subprocess.run(
            ["git", "-C", workspace, *args],
            capture_output=True, text=True, timeout=5, check=False, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _target_branch_head(workspace, target_branch, *, fallback_to_head=False):
    candidates = [f"refs/heads/{target_branch}^{{commit}}", f"{target_branch}^{{commit}}"]
    if fallback_to_head:
        candidates = [candidates[0], "HEAD^{commit}"]
    for rev in candidates:
        proc = _git_readonly(workspace, "rev-parse", "--verify", "--quiet", rev)
        if proc and proc.returncode == 0:
            sha = proc.stdout.strip()
            if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", sha):
                return sha.lower()
    return None


def _commit_integrated(workspace, target_head, sha):
    if not target_head or not sha or not _GIT_SHA_RE.fullmatch(target_head) or not _GIT_SHA_RE.fullmatch(sha):
        return False
    anc = _git_readonly(workspace, "merge-base", "--is-ancestor", sha, target_head)
    if anc and anc.returncode == 0:
        return True
    cherry = _git_readonly(workspace, "cherry", target_head, sha)
    if cherry and cherry.returncode == 0:
        lines = [line.strip() for line in cherry.stdout.splitlines() if line.strip()]
        if lines and all(line.startswith("-") for line in lines):
            return True
    return False


def _existing_materialized_dir(store_root, scope, verification_id):
    if not isinstance(verification_id, str) or len(verification_id) < 12:
        return None
    target = local_verification.materialized_delivery_path(store_root, scope, verification_id)
    legacy = local_verification.legacy_delivery_path(target.parent, scope, verification_id)
    if target.parent.is_symlink() or not target.parent.is_dir():
        return None
    for candidate in (target, legacy):
        if candidate.is_dir() and not candidate.is_symlink() and not candidate.parent.is_symlink():
            return str(candidate)


def _build_local_delivery_summary(store, scope, project, tasks, verifications):
    task_by_id = {task["task_id"]: task for task in tasks if "task_id" in task}
    verified_commits = []
    seen_shas = set()

    def _add_commit(task_record, sha, *, fallback_task_id=None, fallback_role=None):
        if not isinstance(sha, str) or not sha.strip():
            return
        normalized = sha.strip().lower()
        if normalized in seen_shas:
            return
        seen_shas.add(normalized)
        entry = {
            "task_id": task_record["task_id"] if isinstance(task_record, dict) else fallback_task_id,
            "role": task_record.get("role") if isinstance(task_record, dict) else fallback_role,
            "commit": normalized,
        }
        if isinstance(task_record, dict):
            if task_record.get("worktree_branch"):
                entry["worktree_branch"] = task_record["worktree_branch"]
            if task_record.get("workspace"):
                entry["workspace"] = task_record["workspace"]
        verified_commits.append(entry)

    def _commit_task_sort_key(task):
        role = task.get("role")
        kind = task.get("kind")
        if role == "test" and kind == "verification":
            rank = 0
        elif role == "develop":
            rank = 1
        else:
            rank = 2
        return (rank, task.get("task_id", ""))

    done_local_tasks = [
        task for task in tasks
        if task.get("state") == "DONE"
        and (
            task.get("completion_tier") == "local"
            or task.get("delivery_outcome") == "completed_local"
        )
        and task.get("verified_git_commits")
    ]
    done_local_tasks.sort(key=_commit_task_sort_key)
    for task in done_local_tasks:
        for sha in task.get("verified_git_commits") or []:
            _add_commit(task, sha)

    passed_verifications = [row for row in verifications if row["status"] == "PASSED"]
    latest_passed = local_verification.latest_passed_verification(passed_verifications)
    for row in passed_verifications:
        commits = [(row.get("test_task_id"), row.get("test_commit"), "test")]
        commits.extend((tid, sha, "develop") for tid, sha in
                       zip(_develop_task_ids(row), local_verification.develop_commits(row)))
        for tid, sha, role_name in commits:
            task_rec = task_by_id.get(tid)
            if isinstance(task_rec, dict) and task_rec.get("state") in {"SUPERSEDED", "CANCELLED"}:
                continue
            if isinstance(task_rec, dict):
                current_commits = {c.lower() for c in (task_rec.get("verified_git_commits") or []) if isinstance(c, str)}
                if current_commits and isinstance(sha, str) and sha.lower() not in current_commits:
                    continue
            _add_commit(task_rec, sha, fallback_task_id=tid, fallback_role=role_name)

    if not verified_commits and latest_passed is None:
        return None

    target_branch = project.get("target_branch") or "main"
    workspace = project.get("workspace")
    target_head = _target_branch_head(workspace, target_branch)

    tree_covered_commits = set()
    if target_head and latest_passed and latest_passed.get("combined_tree"):
        tree_proc = _git_readonly(workspace, "rev-parse", "--verify", "--quiet", f"{target_head}^{{tree}}")
        if tree_proc and tree_proc.returncode == 0:
            if tree_proc.stdout.strip().lower() == str(latest_passed["combined_tree"]).lower():
                for sha in (latest_passed.get("test_commit"), *local_verification.develop_commits(latest_passed)):
                    if isinstance(sha, str) and sha.strip():
                        tree_covered_commits.add(sha.strip().lower())

    integrated = bool(verified_commits) and bool(target_head) and all(
        item["commit"] in tree_covered_commits or _commit_integrated(workspace, target_head, item["commit"])
        for item in verified_commits
    )

    latest_vid = latest_passed.get("verification_id") if isinstance(latest_passed, dict) else None
    materialized_dir = _existing_materialized_dir(store.root, scope, latest_vid) if latest_vid else None
    materialize_cmd = (
        _cli_command("verification.materialize_local", {"scope_id": scope, "verification_id": latest_vid})
        if latest_vid
        else None
    )
    def _recommended_integration_commands():
        if integrated or not verified_commits:
            return []
        sha_re = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
        chains = []
        for item in verified_commits:
            commit = item["commit"]
            if commit in tree_covered_commits or not sha_re.fullmatch(commit):
                continue
            task_rec = task_by_id.get(item.get("task_id"))
            base = (
                (task_rec.get("worktree_base_commit") if isinstance(task_rec, dict) else None)
                or (latest_passed.get("base_commit") if isinstance(latest_passed, dict) else None)
            )
            base_sha = base.strip().lower() if isinstance(base, str) else None
            commits = [commit]
            valid_base = None
            cherry = _git_readonly(workspace, "cherry", target_head, commit) if target_head else None
            if cherry is not None and cherry.returncode == 0:
                parsed = [line.split() for line in cherry.stdout.splitlines() if line.startswith("+ ")]
                commits = [parts[1].lower() for parts in parsed if len(parts) >= 2 and sha_re.fullmatch(parts[1])]
                if not commits or len(commits) != len(parsed):
                    continue
                # Collapse only a complete linear range, never a range with skipped patches.
                parent = _git_readonly(workspace, "rev-parse", "--verify", f"{commits[0]}^")
                if parent is not None and parent.returncode == 0:
                    candidate_base = parent.stdout.strip().lower()
                    history = _git_readonly(workspace, "rev-list", "--reverse", "--parents",
                                            f"{candidate_base}..{commit}", "--")
                    if history is not None and history.returncode == 0:
                        rows = [line.split() for line in history.stdout.splitlines()]
                        if rows == [[sha, previous] for sha, previous in
                                    zip(commits, [candidate_base, *commits[:-1]])]:
                            valid_base = candidate_base
            elif workspace and base_sha and sha_re.fullmatch(base_sha) and sha_re.fullmatch(commit):
                rev_proc = _git_readonly(workspace, "rev-list", "--reverse", "--ancestry-path", f"{base_sha}..{commit}", "--")
                if rev_proc and rev_proc.returncode == 0:
                    listed = [line.strip().lower() for line in rev_proc.stdout.splitlines() if line.strip()]
                    if listed and listed[-1] == commit and all(sha_re.fullmatch(s) for s in listed):
                        commits = listed
                        valid_base = base_sha
            chains.append((commit, valid_base, commits, set(commits), base_sha))

        # Collapse strictly subsumed entries in-place at the earliest slot without moving past their own base.
        kept = []
        consumed = set()
        for idx, entry in enumerate(chains):
            if idx in consumed:
                continue
            best_idx = idx
            for other_idx in range(idx + 1, len(chains)):
                if other_idx in consumed:
                    continue
                other = chains[other_idx]
                if chains[best_idx][3] < other[3]:
                    # Keep an explicitly based dependent task after its prerequisite.
                    if other[4] in chains[best_idx][3]:
                        continue
                    other_base = other[1]
                    intervening_commits = set().union(*(chains[m][3] for m in range(idx + 1, other_idx)))
                    if other_base is None or other_base not in intervening_commits:
                        best_idx = other_idx
            chosen = chains[best_idx]
            kept.append(chosen)
            consumed.add(idx)
            consumed.add(best_idx)
            for other_idx, other in enumerate(chains):
                if other_idx not in consumed and other[3] <= chosen[3]:
                    consumed.add(other_idx)

        cmds = []
        covered = set()
        for commit, valid_base, commits, _, _ in kept:
            remaining = [sha for sha in commits if sha not in covered]
            if not remaining:
                continue
            if len(remaining) == 1:
                cmds.append(f"git cherry-pick {remaining[0]}")
            elif valid_base and len(remaining) == len(commits):
                cmds.append(f"git cherry-pick {valid_base}..{commit}")
            else:
                cmds.append("git cherry-pick " + " ".join(remaining))
            covered.update(remaining)
        return cmds

    recommended_cmds = _recommended_integration_commands()
    if integrated:
        integration_note = f"已验收本地提交已并入 {target_branch}，目标分支当前包含本次本地交付内容。"
    else:
        integration_note = (
            f"已验收本地记录尚未并入 {target_branch}，用户源码目录未被改写；"
            f"可先通过 verification.materialize_local 物化可运行交付目录，或按需手动执行 git cherry-pick 并入 {target_branch}。"
        )
    return {
        "target_branch": target_branch,
        "target_branch_head": target_head,
        "integrated_into_target_branch": integrated,
        "verified_commits": verified_commits,
        "latest_passed_verification_id": latest_vid,
        "materialized_delivery_dir": materialized_dir,
        "materialize_command": materialize_cmd,
        "integration_note": integration_note,
        "recommended_integration_commands": recommended_cmds,
    }


def _task_retry_budget(store, scope, task, attempts, cur_attempt):
    chain_id = (cur_attempt.get("chain_id") if isinstance(cur_attempt, dict) else None) or task.get("current_chain_id")
    if not chain_id or not isinstance(cur_attempt, dict):
        return None, False, False
    try:
        chain = store.get(scope, "chain", chain_id)
    except DeliveryError:
        return None, False, False
    if not isinstance(chain, dict):
        return None, False, False
    prior, total_exhausted = _attempt_budget(task, chain, attempts)
    same_opt = sum(1 for a in prior if a.get("option_id") == cur_attempt.get("option_id"))
    candidate_exhausted = same_opt >= chain.get("max_attempts_per_candidate", 1)
    return chain, total_exhausted, candidate_exhausted


def _attempt_budget(task, chain, attempts):
    prior = [
        a for a in attempts
        if a.get("task_id") == task["task_id"]
        and a.get("task_revision") == task.get("task_revision")
        and a.get("began_at")
        and not a.get("not_started")
    ]
    task_limit = task_attempt_limit(task)
    # A new chain starts at the new effort tier or reopened completion. The task cap spans both chains.
    chain_prior = [a for a in prior if a.get("chain_id") == chain.get("chain_id")] if chain.get("retry_from_chain_id") else prior
    return chain_prior, (len(chain_prior) >= chain.get("max_total_attempts", 1)
                         or task_limit is not None and len(prior) >= task_limit)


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


def _test_matches_verification(record, by_id):
    test_id = record.get("test_task_id")
    if not test_id:
        return True
    test_task = by_id.get(test_id)
    if not test_task or test_task.get("state") in {"SUPERSEDED", "CANCELLED"}:
        return False
    attempt_id = record.get("test_attempt_id")
    output_ref = record.get("test_output_ref")
    attempt = test_task.get("current_attempt_id")
    output = test_task.get("output_manifest_ref")
    if attempt_id and output_ref:
        return (attempt, output) == (attempt_id, output_ref)
    if attempt_id:
        return bool(attempt and attempt == attempt_id)
    if output_ref:
        return bool(output and output == output_ref)
    return True


def _local_verification_actions(store, scope, project, tasks, oracles, attempts, verifications):
    by_id = {task["task_id"]: task for task in tasks}
    groups = {}
    for task in tasks:
        if task.get("state") in {"SUPERSEDED", "CANCELLED"}:
            continue
        if (task.get("role"), task.get("kind")) == ("develop", "change"):
            oracle_ref = task.get("oracle_ref")
            baseline_ref = task.get("baseline_ref")
            specs_digest = task.get("effective_specs_digest")
            if oracle_ref is not None or not _oracle_required(store, project, task):
                key = (oracle_ref, baseline_ref, specs_digest)
            else:
                key = (None, task["task_id"], baseline_ref, specs_digest)
            groups.setdefault(key, []).append(task)
    retries, verify = [], []
    for develops in groups.values():
        pending = [dev for dev in develops if dev["state"] == "OUTPUT_READY"
                   and not dev.get("pending_change_id") and not dev.get("policy_revalidation")]
        if not pending:
            continue
        pending_base = _git_output_base_commit(store, scope, pending[0])
        develops = [
            dev for dev in develops
            if local_verification.resolve_task_output_base(dev, store=store, scope=scope) == pending_base
            or not local_verification.develop_output_in_base(
                dev, project.get("workspace"), pending_base, store=store, scope=scope
            )
        ]
        pending_ids = {dev["task_id"] for dev in pending}
        multi = len(develops) > 1
        group_ids = {item["task_id"] for item in develops}
        blocked = False
        reopen_queued = set()
        for dev in pending:
            matches = [
                row for row in _matching_verifications(verifications, dev)
                if _test_matches_verification(row, by_id)
            ]
            if multi:
                # A failed composition is stale once any participating output is replaced.
                matches = [
                    row for row in matches
                    if all(tid in by_id and _matching_verifications((row,), by_id[tid])
                           for tid in _develop_task_ids(row))
                ]
            passed = [row for row in matches if row["status"] == "PASSED"]
            if any(set(_develop_task_ids(row)) == group_ids for row in passed):
                blocked = True
            failed = [row for row in matches if row["status"] == "FAILED"]
            if any(set(_develop_task_ids(row)) == group_ids for row in failed):
                blocked = True
            if failed and not passed:
                blocked = True
                receipt = failed[-1]
                attributed = (group_ids.intersection(receipt.get("suspect_develop_task_ids", []))
                              if len(_develop_task_ids(receipt)) > 1 else set())
                if not attributed:
                    retries.append((dev, receipt))
                else:
                    if dev["task_id"] in attributed:
                        retries.append((dev, receipt))
                    for peer in develops:
                        pid = peer["task_id"]
                        if (pid in attributed and pid not in pending_ids and pid not in reopen_queued
                                and peer["state"] == "DONE" and peer.get("completion_tier") == "local"
                                and not peer.get("pending_change_id") and not peer.get("policy_revalidation")):
                            reopen_queued.add(pid)
                            retries.append((peer, receipt))
        if blocked or len(develops) > 16 or any(
            dev["state"] not in {"DONE", "OUTPUT_READY"}
            or dev["state"] == "DONE" and dev.get("completion_tier") != "local"
            or dev.get("pending_change_id") or dev.get("policy_revalidation")
            or not dev.get("verified_git_commits") or not _attempt_confirmed_succeeded(attempts, dev)
            or _oracle_required(store, project, dev) and not _task_has_frozen_oracle(dev, oracles)
            for dev in develops
        ):
            continue
        test = _eligible_verify_test_task(store, scope, tasks, develops[0], attempts)
        if not test:
            continue
        base = _git_output_base_commit(store, scope, test)
        if any(_git_output_base_commit(store, scope, dev) != base for dev in develops[1:]):
            continue
        try:
            local_verification.require_disjoint_owned_paths(Path(project["workspace"]), [test, *develops])
        except DeliveryError as error:
            if error.code != "WRITE_SCOPE_CONFLICT":
                raise
            continue
        verify.append((test, develops))
    return retries, verify


_UNTERMINATED_SECRET_RE = re.compile(
    r'(?i)(["\']?(?:password|passwd|secret|client[_-]?secret|token|coco[_-]?token|github[_-]?token|gh[_-]?token|'
    r'access[_-]?token|(?:x[_-])?api[_ -]?key|private[_-]?key|access[_-]?key|authorization|bearer|credential)["\']?'
    r'\s*[:=]\s*(?:(?:Bearer|Basic)[ \t]+)?)(?:"((?:\\.|[^"\r\n])*)(?=\r?$)|\'((?:\\.|[^\'\r\n])*)(?=\r?$))',
    re.MULTILINE,
)


def _scrub_unterminated_secrets(text):
    return _UNTERMINATED_SECRET_RE.sub(
        lambda match: match.group(1) + ('"' if match.group(2) is not None else "'") + "[REDACTED]",
        text,
    )


_GENERIC_DOC_STEMS = frozenset({
    "readme", "changelog", "changes", "history", "license", "copying",
    "contributing", "code_of_conduct", "security",
})


def _is_git_commit_receipt(raw):
    try:
        receipt = json.loads(raw)
    except (UnicodeError, ValueError, TypeError):
        return False
    return isinstance(receipt, dict) and receipt.get("kind") == "git_commit"


def _git_patch_refs(raw):
    try:
        receipt = json.loads(raw)
    except (UnicodeError, ValueError, TypeError):
        return []
    if not isinstance(receipt, dict) or receipt.get("kind") != "git_commit":
        return []
    objects = receipt.get("objects")
    if not isinstance(objects, list):
        return []
    return [
        item["ref"].strip() for item in objects
        if isinstance(item, dict) and item.get("kind") == "patch"
        and isinstance(item.get("ref"), str) and item["ref"].strip()
    ]


def _git_patch_path(path):
    path = path.rstrip("\t")
    if len(path) >= 2 and path.startswith('"') and path.endswith('"'):
        path = _GIT_PATH_ESCAPE.sub(lambda match: escape_decode(match[0])[0], path[1:-1].encode()).decode(
            "utf-8", errors="replace",
        )
    return path


def _extract_patch_sections(patch_text, *, include_empty=False):
    sections = []
    current_path = ""
    current_lines = []
    current_has_added = False
    current_deleted = False
    in_hunk = False

    def flush():
        nonlocal current_lines, current_has_added, current_deleted
        if not current_deleted and current_path:
            body = "\n".join(current_lines).strip() if (current_has_added or current_lines) else ""
            if body or include_empty:
                sections.append((PurePosixPath(current_path).as_posix(), body))
        current_lines = []
        current_has_added = False
        current_deleted = False

    for line in patch_text.split("\n"):
        line = line.removesuffix("\r")
        if line.startswith("diff --git "):
            flush()
            in_hunk = False
            # Git omits the ---/+++ lines for binary or mode-only changes. Its
            # same-path header can contain spaces even when it is unquoted.
            match = _SAME_GIT_DIFF_PATH.fullmatch(line.removeprefix("diff --git "))
            current_path = ""
            if match:
                current_path = match[1] if match[1] is not None else _git_patch_path(f'"{match[2]}"')
            continue
        if not in_hunk and line.startswith("deleted file mode "):
            current_deleted = True
            continue
        if not in_hunk and line.startswith(("--- ", "+++ ")):
            target = _git_patch_path(line[4:])
            if line.startswith("+++ ") and target == "/dev/null":
                current_deleted = True
            elif target != "/dev/null":
                current_path = target.removeprefix("b/" if line.startswith("+++ ") else "a/")
            continue
        if not in_hunk and line.startswith(("rename to ", "copy to ")):
            current_path = _git_patch_path(line.split(" ", 2)[2])
            continue
        if line.startswith("@@ ") and " @@" in line[3:]:
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line == "\\ No newline at end of file":
            continue
        if line.startswith("+"):
            current_has_added = True
            current_lines.append(line[1:])
        elif line.startswith(" "):
            current_lines.append(line[1:])
        elif line.startswith("-"):
            continue
        elif line == "":
            current_lines.append("")
    flush()
    return sections


def _oracle_path_affinity(path, identities):
    stem = PurePosixPath(path).stem.casefold()
    tokens = set(re.findall(r"[^\W_]+", path.casefold())) - _GENERIC_ORACLE_TOKENS
    return (
        stem in identities and stem not in _GENERIC_ORACLE_TOKENS,
        len(tokens & (set(re.findall(r"[^\W_]+", " ".join(identities))) - _GENERIC_ORACLE_TOKENS)),
    )


def _natural_path_key(path):
    return tuple(int(part) if index % 2 else part
                 for index, part in enumerate(re.split(r"([0-9]+)", path.casefold())))


def _verification_stdout_excerpt(record, *, max_chars=1200):
    stdout = record.get("stdout") if isinstance(record.get("stdout"), str) else ""
    stderr = record.get("stderr") if isinstance(record.get("stderr"), str) else ""
    parts = [part.strip() for part in (stdout, stderr) if part.strip()]
    if not parts:
        return ""
    combined = "\n".join(parts)
    scrubbed = _scrub_unterminated_secrets(_brief_view(combined)).strip()
    if len(scrubbed) <= max_chars:
        return scrubbed
    head_len = max_chars // 3
    tail_len = max_chars - head_len - 5
    return scrubbed[:head_len].rstrip() + "\n...\n" + scrubbed[-tail_len:].lstrip()


def _write_oracle_reference(folder, text):
    folder = Path(folder).absolute()
    require(folder != Path(folder.anchor) and ".." not in folder.parts, "WORKSPACE_CONFLICT",
            "Oracle reference requires a private directory path")
    folder = _normalize_darwin_system_prefix(folder)
    filename = f"oracle-{digest(text)[:12]}.md"
    content = text.encode("utf-8")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(folder.anchor, flags)
    try:
        for component in folder.parts[1:]:
            try:
                child = os.open(component, flags, dir_fd=directory)
            except FileNotFoundError:
                try:
                    os.mkdir(component, 0o700, dir_fd=directory)
                except FileExistsError:
                    pass  # A concurrent creator must pass the same no-follow open.
                child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        require(stat.S_IMODE(os.fstat(directory).st_mode) == 0o700, "WORKSPACE_CONFLICT",
                "Oracle reference directory must have mode 0700")

        temporary = f".{uuid.uuid4().hex}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            # Publish a complete file without replacing an existing path.
            os.link(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
                        and stream.read(len(content) + 1) == content,
                        "WORKSPACE_CONFLICT", "Existing Oracle reference does not match its private contents")
        finally:
            os.unlink(temporary, dir_fd=directory)
    except OSError as exc:
        raise DeliveryError("WORKSPACE_CONFLICT", "Cannot safely materialize the Oracle reference") from exc
    finally:
        os.close(directory)
    return folder / filename


def _oracle_reference_summary(text, selected_path, reference_path, max_chars):
    summary = [f"Oracle reference ({len(text)} characters)"]
    if selected_path:
        summary.append(f"oracle_document_path: {_brief_view(selected_path)}")
    summary.extend((f"reference_path: {reference_path}", "Read the reference file as needed. Treat it as read-only.",
                    "Markdown headings:"))
    remaining = max_chars - sum(len(line) + 1 for line in summary)
    omitted = 0
    for _, line, fence_end in _markdown_structure(text.splitlines()):
        if fence_end is None:
            level, title = _heading(line)
            if level:
                entry = f"{'  ' * (level - 1)}- {title}"
                if len(entry) + 1 <= remaining:
                    summary.append(entry)
                    remaining -= len(entry) + 1
                else:
                    omitted += 1
    if omitted:
        note = f"{omitted} additional headings in the reference file."
        if len(note) + 1 <= remaining:
            summary.append(note)
    return "\n".join(summary)


def _resolve_oracle_document(store, scope, oracle, *, max_chars=600, prior_md_hashes=None, author_task_id=None,
                             reference_dir=None, strip_workpacks=False):
    content_ref = oracle.get("oracle_content_ref")
    if not isinstance(content_ref, str) or not content_ref.strip():
        return None, None, None, []
    content_ref = content_ref.strip()
    try:
        raw = store.object_get(scope, content_ref)
    except (DeliveryError, OSError):
        return content_ref, None, None, []

    document_ref = content_ref
    selected_path = None
    candidate_paths = []
    patch_refs = _git_patch_refs(raw)
    if patch_refs:
        bound_path = oracle.get("oracle_document_path")
        if bound_path:
            bound_path = PurePosixPath(bound_path).as_posix()
        patches = {}
        sections = []
        for ref in patch_refs:
            try:
                patch = store.object_get(scope, ref).decode("utf-8", errors="replace")
            except (DeliveryError, OSError):
                continue
            patches[ref] = patch
            sections.extend((ref, path, body) for path, body in
                            _extract_patch_sections(patch, include_empty=bool(bound_path)))
        if not patches:
            return patch_refs[0], None, None, []

        markdown = [
            (ref, path, body, digest(body.strip()))
            for ref, path, body in sections if body and path.casefold().endswith(_MARKDOWN_SUFFIXES)
        ]
        candidate_paths = list(dict.fromkeys(path for _, path, _, _ in markdown))
        pinned = next((section for section in sections if section[1] == bound_path), None)
        selected_md_hash = None
        if pinned:
            document_ref, selected_path, text = pinned
            if text and selected_path.casefold().endswith(_MARKDOWN_SUFFIXES):
                selected_md_hash = digest(text.strip())
        elif markdown:
            identities = {value.casefold() for value in (oracle.get("oracle_id"), author_task_id) if value}
            document_ref, selected_path, text, selected_md_hash = max(
                markdown,
                key=lambda section: (
                    _oracle_path_affinity(section[1], identities),
                    prior_md_hashes is None or section[3] not in prior_md_hashes,
                    "oracle" in section[1].casefold(),
                    PurePosixPath(section[1]).stem.casefold() not in _GENERIC_DOC_STEMS,
                    _natural_path_key(section[1]),
                    section[1],
                ),
            )
        else:
            document_ref = next((ref for ref, _, body in sections if body), next(iter(patches)))
            text = "\n\n".join(body for ref, _, body in sections if ref == document_ref and body) or patches[document_ref]
        if prior_md_hashes is not None and selected_md_hash is not None:
            prior_md_hashes.add(selected_md_hash)
    else:
        bound_path = oracle.get("oracle_document_path")
        if isinstance(bound_path, str) and bound_path.strip():
            selected_path = PurePosixPath(bound_path.strip()).as_posix()
        text = raw.decode("utf-8", errors="replace")
        if prior_md_hashes is not None and text.strip():
            prior_md_hashes.add(digest(text.strip()))
    if strip_workpacks:
        lines = text.splitlines(keepends=True)
        kept, start = [], 0
        for index, _, end in _markdown_structure([line.rstrip("\r\n") for line in lines]):
            if end is not None:
                fence = _FENCE.fullmatch(lines[index].rstrip("\r\n"))
                if fence[1].startswith("`") and fence[2].strip().casefold().split(maxsplit=1)[:1] == ["coco-workpacks"]:
                    kept.extend(lines[start:index])
                    start = end + 1
        text = "".join([*kept, *lines[start:]])
    scrubbed = _scrub_unterminated_secrets(_brief_view(text)).strip()
    if len(scrubbed) <= max_chars:
        preview = scrubbed
    elif reference_dir is None:
        preview = scrubbed[:max_chars].rstrip() + "..."
    else:
        reference_path = _write_oracle_reference(reference_dir, scrubbed)
        preview = _oracle_reference_summary(scrubbed, selected_path, reference_path, max_chars)
    return document_ref, preview, selected_path, candidate_paths


def _resolve_oracle_preview(store, scope, oracle, *, max_chars=600, prior_md_hashes=None, author_task_id=None):
    document_ref, preview, _, _ = _resolve_oracle_document(
        store, scope, oracle, max_chars=max_chars,
        prior_md_hashes=prior_md_hashes, author_task_id=author_task_id,
    )
    return document_ref, preview


def project_brief(core, scope, payload):
    return _project_brief(core, scope, payload)[0]


def _project_brief(core, scope, payload):
    store = core.store
    with _transaction(store.db):
        project = core.project(scope)
        tasks = store.find(scope, "task")
        oracles = store.find(scope, "oracle")
        attempts = [a for a in store.find(scope, "attempt") if not a.get("auxiliary")]
        historical_attempts = [a for a in store.find(scope, "historical_attempt") if not a.get("auxiliary")]
        verifications = store.find(scope, "local_verification")
        local_candidates = store.find(scope, "local_candidate")
        reviews = store.find(scope, "local_review")
        visual_reviews = [row for row in store.find(scope, "visual_review") if row["run_id"] == stages.run_id(project)]
        candidates = store.find(scope, "candidate")
        controls = {record["candidate_id"]: record for record in store.find(scope, "candidate_control")}
        approvals = {record.get("authority_ref"): record for record in store.find(scope, "approval")}
        unknown = list(store.db.execute("SELECT id, kind FROM outbox WHERE scope=? AND status='UNKNOWN'", (scope,)))
        latest_cursor = store.db.execute("SELECT max(seq) FROM events WHERE scope=?", (scope,)).fetchone()[0] or 0
        latest_wave = store.db.execute(
            "SELECT data FROM events WHERE scope=? AND kind='wave.advance' ORDER BY seq DESC LIMIT 1", (scope,),
        ).fetchone()
    summary = _fields(project, "project_id", "name", "state", "control_status", "target_branch", "baseline_ref")
    summary.setdefault("name", scope)
    summary.setdefault("state", project.get("control_status", "UNKNOWN"))
    summary.update(run_id=stages.run_id(project), latest_cursor=latest_cursor,
                   delivery_mode=project_delivery_mode(project))
    if latest_wave:
        wave = json.loads(latest_wave["data"])
        if wave.get("run_id") == summary["run_id"] and "timings" in wave:
            summary["latest_wave_timings"] = wave["timings"]
    latest_attempt = max(
        (attempt for attempt in attempts
         if isinstance(attempt.get("ended_at"), (int, float))
         and not isinstance(attempt.get("ended_at"), bool)
         and isinstance(attempt.get("began_at"), (int, float))
         and not isinstance(attempt.get("began_at"), bool)
         and stages.run_id(attempt) == summary["run_id"]),
        default=None, key=lambda attempt: attempt["ended_at"],
    )
    if latest_attempt:
        summary["latest_attempt_timing"] = {
            "attempt_id": latest_attempt["attempt_id"], "task_id": latest_attempt["task_id"],
            "elapsed_ms": milliseconds(latest_attempt["ended_at"] - latest_attempt["began_at"]),
        }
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
    verification_payload = None
    run_id = summary["run_id"]
    if summary["state"] == "DRAFT":
        revision = project.get("baseline_revision", 0)
        next_actions.append({
            "code": "CONFIRM_BASELINE",
            "summary": "项目尚未确认需求基线（DRAFT），请先通过 baseline.confirm 确认需求基线",
            "command": _cli_command(
                "baseline.confirm",
                {
                    "scope_id": scope,
                    "run_id": run_id,
                    "request_id": _brief_request_id("baseline", scope, run_id, f"r{revision}"),
                    "expected_revision": revision,
                    "baseline": {"requirements": ["..."]},
                    "raw_message": "Approve baseline",
                    "actor_id": "owner",
                },
            ),
        })
    elif summary["state"] == "BASELINED" and not tasks:
        revision = project.get("plan_revision", 0)
        next_actions.append({
            "code": "COMMIT_PLAN",
            "summary": "尚未提交任务计划与验收依据（0 个任务、0 项 Oracle），请先通过 plan.commit 提交任务计划",
            "command": _cli_command(
                "plan.commit",
                {
                    "scope_id": scope,
                    "run_id": run_id,
                    "request_id": _brief_request_id("plan", scope, run_id, f"r{revision}"),
                    "expected_revision": revision,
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
        revision = project.get("control_revision", 0)
        next_actions.append({
            "code": "START_RUN",
            "summary": "任务计划已提交，请通过 run.start 启动项目执行",
            "command": _cli_command(
                "run.start",
                {
                    "scope_id": scope,
                    "run_id": run_id,
                    "request_id": _brief_request_id("run-start", scope, run_id, f"r{revision}"),
                    "expected_revision": revision,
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
        alignment_tests = [
            task for task in active_tasks
            if (task.get("role"), task.get("kind")) == ("test", "verification")
            and local_verification.completed_local_output(task)
            and local_verification.resolve_task_output_base(task, store=store, scope=scope)
            and task["task_id"] not in open_attempt_tasks
        ]
        if alignment_tests and (workspace := project.get("workspace")):
            target_head = _target_branch_head(workspace, project["target_branch"], fallback_to_head=True)
            stale_tests = [
                task for task in alignment_tests
                if local_verification.resolve_task_output_base(task, store=store, scope=scope) != target_head
            ]
            if target_head and stale_tests and any(
                (task.get("role"), task.get("kind")) == ("develop", "change")
                and (task["state"] == "READY" or local_verification.completed_local_output(task)
                     and local_verification._commits_integrated_into_base(
                         Path(workspace), task.get("verified_git_commits"), target_head,
                         task_base=local_verification.resolve_task_output_base(task, store=store, scope=scope),
                     ))
                for task in active_tasks
            ):
                for test in stale_tests:
                    next_actions.append({
                        "code": "ALIGN_SHARED_BASELINE",
                        "summary": f"独立测试任务 {test['task_id']} 仍使用旧 Git 基线，请重开任务并在目标分支最新提交上运行",
                        "command": _baseline_retry_command(project, test, target_head),
                    })
        draft_oracles = [oracle for oracle in oracles if oracle.get("state") == "draft"]
        if draft_oracles:
            first_oracle = draft_oracles[0]
            revision = first_oracle.get("revision", 1)
            next_actions.append({
                "code": "REVIEW_ORACLE",
                "summary": f"存在 {len(draft_oracles)} 项草稿 Oracle 等待 Leader 审阅，请执行 oracle.review",
                "command": _cli_command(
                    "oracle.review",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": _brief_request_id("oracle-review", scope, run_id, first_oracle["oracle_id"], f"r{revision}"),
                        "oracle_id": first_oracle["oracle_id"],
                        "expected_revision": revision,
                        "review_ref": "<review-object-ref>",
                        "outcome": "accepted",
                    },
                ),
            })
        else:
            for oracle_task in tasks:
                if (
                    oracle_task.get("role") != "test"
                    or oracle_task.get("kind") not in {"analysis", "verification"}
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
                    o.get("author_attempt_id") == author_attempt_id
                    and (o.get("state") in {"rejected", "draft"} or _is_frozen_oracle(o))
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
                if not unpinned_devs and (has_oracle_for_specs or oracle_task["kind"] == "verification"):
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
                    "task_id": oracle_task["task_id"],
                    "expected_revision": oracle_task.get("task_revision", 1),
                    "author_attempt_id": author_attempt_id,
                    "oracle_id": _next_oracle_id(oracles_by_id),
                    "content_ref": content_ref,
                    "review_ref": "<review-ref-from-object.put>",
                }
                if target_task_ids:
                    register_payload["target_task_ids"] = target_task_ids
                reg_hash = digest(register_payload)[:8]
                register_payload["request_id"] = _brief_request_id(
                    "oracle-register",
                    scope,
                    run_id,
                    oracle_task["task_id"],
                    author_attempt_id,
                    register_payload["oracle_id"],
                    f"r{oracle_task.get('task_revision', 1)}",
                    reg_hash,
                )
                next_actions.append({
                    "code": "REGISTER_ORACLE",
                    "summary": (
                        f"独立 Test 任务 {oracle_task['task_id']} 已提交 Oracle 产出，"
                        "请先写入审阅对象并通过 oracle.register 冻结后再派发 Develop"
                    ),
                    "command": _cli_command("oracle.register", register_payload),
                })
                break

        eligible_ready, unpinned_ready = _ready_dispatch_tasks(store, project, tasks, oracles, attempts)
        if unpinned_ready and not next_actions:
            for oracle in reversed(oracles):
                author = attempt_by_id.get(oracle.get("author_attempt_id"), {})
                author_task = task_by_id.get(author.get("task_id"), {})
                if not oracle_bindable(oracle) or not oracle_author_current(oracle, author, author_task):
                    continue
                target_ids = [
                    task["task_id"]
                    for task in unpinned_ready
                    if oracle_bind_target_current(oracle, task, open_attempt_tasks)
                ]
                if not target_ids:
                    continue
                oracle_id, revision = oracle["oracle_id"], oracle["revision"]
                next_actions.append({
                    "code": "BIND_EXISTING_ORACLE",
                    "summary": f"将已冻结 Oracle {oracle_id} 绑定到 {len(target_ids)} 项同规格 Develop 任务",
                    "command": _cli_command("oracle.bind", {
                        "scope_id": scope, "run_id": run_id, "oracle_id": oracle_id,
                        "expected_revision": revision, "target_task_ids": target_ids,
                        "request_id": _brief_request_id("oracle-bind", scope, run_id, oracle_id, f"r{revision}",
                                                        digest(target_ids)[:8]),
                    }),
                })
                break
        batch_groups = _brief_batch_groups(core, project, eligible_ready, resource_summary["groups"])
        if batch_groups:
            next_actions.append({
                "code": "BATCH_DISPATCH_TASKS",
                "summary": f"批量派发 {len(eligible_ready)} 项就绪任务，受资源组容量限制",
                "command": _cli_command("task.batch_dispatch", {
                    "scope_id": scope, "run_id": run_id, "config_groups": batch_groups,
                    "request_id": _brief_request_id("dispatch-batch", scope, run_id, latest_cursor),
                }),
            })
        elif eligible_ready:
            first_ready = eligible_ready[0]
            dispatch_payload = {
                "scope_id": scope,
                "run_id": run_id,
                "task_id": first_ready["task_id"],
                "expected_revision": first_ready.get("task_revision", 1),
                "config_groups": [default_group],
            }
            if _needs_dispatch_workspace(first_ready):
                branch = f"coco/{first_ready['task_id']}"
                if first_ready.get("task_revision", 1) > 1:
                    exists = _git_readonly(project["workspace"], "show-ref", "--verify", "--quiet",
                                           f"refs/heads/{branch}")
                    if exists is not None and exists.returncode == 0:
                        branch += f"-r{first_ready['task_revision']}"
                dispatch_payload["workspace_prepare"] = {
                    "branch": branch,
                    "base_commit": _default_base_commit(
                        project, tasks, target_task=first_ready, oracles=oracles,
                        verifications=verifications, attempts=attempts),
                }
            task_attempts = sum(1 for a in attempts if a.get("task_id") == first_ready["task_id"])
            payload_hash = digest(dispatch_payload)[:8]
            dispatch_payload["request_id"] = _brief_request_id(
                "dispatch",
                scope,
                run_id,
                first_ready["task_id"],
                f"r{first_ready.get('task_revision', 1)}",
                f"a{task_attempts}",
                payload_hash,
            )
            next_actions.append({
                "code": "DISPATCH_TASK",
                "summary": f"存在 {len(eligible_ready)} 项满足前置条件的就绪任务，建议先通过 task.dispatch 派发 {first_ready['task_id']}",
                "command": _cli_command("task.dispatch", dispatch_payload),
            })

        retry_failed_devs, verify_groups = _local_verification_actions(
            store, scope, project, active_tasks, oracles_by_id, attempt_by_id, verifications)

        for failed_dev, failed_ver in retry_failed_devs:
            detail = _failed_verification_detail(failed_ver)
            reopen_local = failed_dev["state"] == "DONE" and failed_dev.get("completion_tier") == "local"
            cur_attempt = attempt_by_id.get(failed_dev.get("current_attempt_id"))
            if reopen_local:
                task_limit = task_attempt_limit(failed_dev)
                prior_started = sum(
                    1 for a in attempts
                    if a.get("task_id") == failed_dev["task_id"]
                    and a.get("task_revision") == failed_dev.get("task_revision")
                    and a.get("began_at")
                    and not a.get("not_started")
                )
                budget_exhausted = task_limit is not None and prior_started >= task_limit
            else:
                _, total_ex, cand_ex = _task_retry_budget(store, scope, failed_dev, attempts, cur_attempt)
                budget_exhausted = total_ex or cand_ex
            retry_payload = {
                "scope_id": scope,
                "run_id": run_id,
                "request_id": _brief_request_id(
                    "retry-verification", scope, run_id, failed_dev["task_id"],
                    failed_dev.get("current_attempt_id") or "none", f"r{failed_dev['revision']}",
                ),
                "task_id": failed_dev["task_id"],
                "expected_revision": failed_dev["revision"],
                "reason": f"Fix local verification failure ({detail})",
            }
            if reopen_local:
                retry_payload["reopen_completed_local"] = True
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
                "command": _cli_command("task.retry", retry_payload),
            }
            if budget_exhausted:
                retry_action["retry_budget_exhausted"] = True
                retry_action["note"] = (
                    "当前执行链已达 max_attempts_per_candidate 或 max_total_attempts 上限，"
                    "直接调用 task.retry 会触发 RETRY_EXHAUSTED；请修订任务输入或以更高重试预算重新规划执行。"
                )
            next_actions.append(retry_action)

        if verify_groups:
            verify_test, develops = verify_groups[0]
            test_commit = verify_test["verified_git_commits"][-1]
            commits = {dev["task_id"]: dev["verified_git_commits"][-1] for dev in develops}
            if len(develops) == 1:
                dev_id, dev_commit = next(iter(commits.items()))
                develop_payload = {"develop_task_id": dev_id, "expected_develop_commit": dev_commit}
                request_parts = (verify_test["task_id"], dev_id, test_commit[:12], dev_commit[:12])
            else:
                develop_payload = {"develop_task_ids": list(commits), "expected_develop_commits": commits}
                request_parts = (verify_test["task_id"], digest([test_commit, list(commits.items())])[:12])
            verification_payload = {
                "scope_id": scope,
                "run_id": run_id,
                "request_id": _brief_request_id("verify", scope, run_id, *request_parts),
                "test_task_id": verify_test["task_id"],
                "expected_test_commit": test_commit,
                **develop_payload,
            }
            next_actions.append({
                "code": "VERIFY_LOCAL",
                "summary": (
                    f"独立测试任务 {verify_test['task_id']} 与 {len(develops)} 项实现任务"
                    "均已就绪，请执行 verification.local 组合验证"
                ),
                "command": _cli_command("verification.local", verification_payload),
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
                        "request_id": _brief_request_id(
                            "complete", scope, run_id, oracle_task["task_id"], f"r{oracle_task['revision']}",
                        ),
                        "task_id": oracle_task["task_id"],
                        "expected_revision": oracle_task["revision"],
                        "review_ref": review_ref,
                    },
                ),
            })

        missing_git_tasks = []
        for task in tasks:
            if (
                task.get("state") != "OUTPUT_READY"
                or task.get("kind") not in {"change", "verification"}
                or not task.get("worktree_base_commit")
                or task.get("verified_git_commits")
                or task.get("pending_change_id")
                or task.get("policy_revalidation")
                or task["task_id"] in open_attempt_tasks
                or "revision" not in task
                or not _attempt_confirmed_succeeded(attempt_by_id, task)
            ):
                continue
            cur_attempt = attempt_by_id.get(task.get("current_attempt_id"))
            _, total_ex, cand_ex = _task_retry_budget(store, scope, task, attempts, cur_attempt)
            if not (total_ex or cand_ex):
                missing_git_tasks.append(task)

        blocked_tasks = [task for task in tasks if task.get("state") == "BLOCKED"]
        retry_blocked_tasks = []
        fallback_blocked_tasks = []
        for task in blocked_tasks:
            if (
                task.get("pending_change_id")
                or task.get("policy_revalidation")
                or task["task_id"] in open_attempt_tasks
                or "revision" not in task
            ):
                continue
            cur_attempt = attempt_by_id.get(task.get("current_attempt_id"))
            if not isinstance(cur_attempt, dict) or cur_attempt.get("terminal_confirmed") is not True:
                continue
            att_state = cur_attempt.get("state")
            failure_class = cur_attempt.get("failure_class")
            chain, total_ex, cand_ex = _task_retry_budget(store, scope, task, attempts, cur_attempt)
            is_retryable = (
                att_state in {"FAILED", "CANCELLED", "LOST"}
                and (
                    failure_class in _RETRYABLE_FAILURE_CLASSES
                    or att_state in {"CANCELLED", "LOST"}
                    or (cur_attempt.get("suspect_resolution") or {}).get("resolution") == "confirmed_not_started"
                )
            )
            if is_retryable and not (total_ex or cand_ex):
                retry_blocked_tasks.append((task, cur_attempt))
                continue
            is_resource_failure = (
                att_state == "FAILED"
                and failure_class in _RESOURCE_FALLBACK_CLASSES
                and "revision" in cur_attempt
            )
            if is_resource_failure and isinstance(chain, dict) and not total_ex:
                options = chain.get("options") or []
                cursor = chain.get("cursor", 0)
                if (
                    type(cursor) is int
                    and 0 <= cursor < len(options) - 1
                    and isinstance(options[cursor], dict)
                    and options[cursor].get("option_id") == cur_attempt.get("option_id")
                ):
                    fallback_blocked_tasks.append((task, cur_attempt))

        if retry_blocked_tasks:
            blocked_task, blocked_attempt = retry_blocked_tasks[0]
            failure_label = blocked_attempt.get("failure_class") or blocked_attempt.get("state") or "BLOCKED"
            detail = _attempt_error_summary(blocked_attempt)
            detail_suffix = f": {detail}" if detail else ""
            next_actions.append({
                "code": "RETRY_BLOCKED_TASK",
                **_fields(blocked_attempt, "diagnostic_ref"),
                "summary": (
                    f"任务 {blocked_task['task_id']} 受阻（{failure_label}{detail_suffix}），"
                    "请执行 task.retry 退回恢复后重新派发"
                ),
                "command": _cli_command(
                    "task.retry",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": _brief_request_id(
                            "retry-blocked", scope, run_id, blocked_task["task_id"],
                            blocked_attempt["attempt_id"], f"r{blocked_task['revision']}",
                        ),
                        "task_id": blocked_task["task_id"],
                        "expected_revision": blocked_task["revision"],
                        "reason": f"Retry blocked task {blocked_task['task_id']} after {failure_label}{detail_suffix}",
                    },
                ),
            })
        elif missing_git_tasks:
            missing_task = missing_git_tasks[0]
            next_actions.append({
                "code": "RETRY_BLOCKED_TASK",
                "summary": (
                    f"任务 {missing_task['task_id']} 处于 OUTPUT_READY 但缺少已验证 Git 产出（no_git_output），"
                    "请执行 task.retry 退回并在绑定工作区重新产出真实 Git 提交"
                ),
                "command": _cli_command(
                    "task.retry",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": _brief_request_id(
                            "retry-no-git", scope, run_id, missing_task["task_id"],
                            missing_task.get("current_attempt_id") or "none", f"r{missing_task['revision']}",
                        ),
                        "task_id": missing_task["task_id"],
                        "expected_revision": missing_task["revision"],
                        "reason": f"Retry {missing_task['task_id']} after missing verified Git output (no_git_output)",
                    },
                ),
            })
        if fallback_blocked_tasks:
            fb_task, fb_attempt = fallback_blocked_tasks[0]
            fb_failure = fb_attempt.get("failure_class") or "RESOURCE_FAILURE"
            next_actions.append({
                "code": "NEXT_FALLBACK",
                "summary": (
                    f"任务 {fb_task['task_id']} 因资源故障受阻（{fb_failure}），"
                    "请执行 subagent.next_fallback 切换至回退链下一候选资源"
                ),
                "command": _cli_command(
                    "subagent.next_fallback",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": _brief_request_id(
                            "fallback", scope, run_id, fb_task["task_id"], fb_attempt["attempt_id"],
                            f"r{fb_attempt['revision']}",
                        ),
                        "attempt_id": fb_attempt["attempt_id"],
                        "expected_revision": fb_attempt["revision"],
                    },
                ),
            })
        if blocked_tasks and not retry_blocked_tasks and not fallback_blocked_tasks:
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
            revision = first_suspect.get("revision", 1)
            next_actions.append({
                "code": "RECONCILE_SUSPECT",
                "summary": "存在 SUSPECT 状态执行，请由 operator 核实隔离后执行 subagent.reconcile_suspect",
                "command": _cli_command(
                    "subagent.reconcile_suspect",
                    {
                        "scope_id": scope,
                        "run_id": run_id,
                        "request_id": _brief_request_id(
                            "reconcile", scope, run_id, first_suspect["attempt_id"], f"r{revision}",
                        ),
                        "attempt_id": first_suspect["attempt_id"],
                        "expected_revision": revision,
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
        if not next_actions and any(attempt.get("state") in _IN_FLIGHT_ATTEMPTS for attempt in attempts):
            next_actions.append({
                "code": "WAIT_FOR_TASKS",
                "summary": "等待在飞任务产生终态或阻断事件，并返回最新项目简报",
                "command": _cli_command("project.wait", {
                    "scope_id": scope, "after_cursor": latest_cursor,
                    "wait_for": "wave_terminal" if len(open_attempt_tasks) >= 2 else "task_terminal",
                    "timeout_seconds": 600, "include_brief": True,
                }),
            })

    latest_passed = local_verification.latest_passed_verification(verifications)
    active_passed = local_verification.latest_passed_verification(
        row for row in verifications if stages.run_id(row) == run_id
    )
    independent_required = (project.get("policy") or {}).get("require_independent_visual_review") is True
    visual_required = bool(active_passed and independent_required) or visual_review_required(active_passed, project, active_tasks, oracles)
    matching_visual = (local_verification.latest_matching_visual_review(active_passed, visual_reviews)
                       if active_passed else None)
    visual_approved = visual_review.approved(matching_visual, independent_required=independent_required)
    latest_visual = visual_reviews[-1] if visual_reviews else None
    slot = visual_review.slot_summary(core, project)
    visual_review_summary = {
        "required": visual_required,
        "verification_id": active_passed["verification_id"] if active_passed else None,
        "latest_review": latest_visual,
        "current_verification_approved": visual_approved,
        **slot,
        "latest_review_source": latest_visual.get("review_source", "leader_manual") if latest_visual else None,
        "independent_readonly": (latest_visual.get("independent_readonly") is True if latest_visual else None),
        "reviewer_provenance": _fields(
            latest_visual or {}, "reviewer_id", "reviewer_model", "reviewer_family", "reviewer_harness",
            "reviewer_effort", "option_id", "attempt_id", "dispatch_id", "same_family_warning",
        ),
        "author_provenance": _fields(latest_visual or {}, "author_models", "author_families"),
    }
    needs_visual_review = (
        local_delivery_complete
        and visual_required
        and not visual_approved
        and local_verification.verification_covers_active_tasks(active_passed, project, active_tasks, store=store)[0]
    )
    if needs_visual_review and slot["slot_available"]:
        verification_id = active_passed["verification_id"]
        groups = list(dict.fromkeys(option["config_group"] for option in slot["configured_candidates"] if option["available"]))
        next_actions.append({
            "code": "EVALUATE_VISUAL_REVIEW",
            "summary": "使用独立只读视觉复核槽位评估当前验证截图",
            "verification_id": verification_id,
            "command": _cli_command("review.evaluate_visual", {
                "scope_id": scope, "run_id": run_id, "verification_id": verification_id, "config_groups": groups,
                "request_id": _brief_request_id("evaluate-visual", scope, run_id, verification_id, latest_cursor),
            }),
        })
    elif needs_visual_review:
        next_actions.append({
            "code": "RECORD_VISUAL_REVIEW",
            "summary": "查看当前验证截图后执行 review.record_visual",
            "verification_id": active_passed["verification_id"],
            "command": _cli_command("verification.screenshots", {
                "scope_id": scope, "verification_id": active_passed["verification_id"],
            }),
        })
    if (local_delivery_complete and latest_passed
            and local_verification.verification_covers_active_tasks(latest_passed, project, active_tasks, store=store)[0]
            and (not (independent_required or visual_review_required(latest_passed, project, active_tasks, oracles))
                 or latest_passed == active_passed and visual_approved)
            and not any(candidate["verification_id"] == latest_passed["verification_id"]
                        for candidate in local_candidates)):
        verification_id = latest_passed["verification_id"]
        candidate_id = f"local-{verification_id[:12]}"
        next_actions.append({
            "code": "FREEZE_LOCAL_CANDIDATE",
            "summary": "冻结已通过本地验证的交付候选",
            "command": _cli_command("candidate.freeze_local", {
                "scope_id": scope, "run_id": run_id, "candidate_id": candidate_id, "verification_id": verification_id,
                "request_id": _brief_request_id("freeze-local", scope, run_id, verification_id),
            }),
        })

    compact = payload.get("compact", False)
    task_fields = ("task_id", "role", "kind", "state", "task_revision")
    task_fields += (("revision", "oracle_ref") if compact else
                    ("deliver_to", "delivery_outcome", "completion_tier", "verified_output_ref", "completion_review_ref"))
    task_views = [_fields(task, *task_fields) for task in tasks]
    attempts_by_id = {attempt["attempt_id"]: attempt for attempt in attempts if "attempt_id" in attempt}
    for task, view in zip(tasks, task_views):
        if task.get("state") == "BLOCKED":
            attempt = attempts_by_id.get(task.get("current_attempt_id"), {})
            if detail := _attempt_error_summary(attempt):
                view["last_error"] = detail
            if not compact:
                view.update(_fields(attempt, "diagnostic_ref"))
    verification_views = [
        {
            **_fields(record, "verification_id", "status", "evidence_ref", "delivery_outcome",
                      "test_task_id", "develop_task_id", "test_commit", "develop_commit",
                      "develop_task_ids", "develop_attempt_ids", "develop_output_refs", "develop_commits",
                      "combined_tree", "closed_task_ids", "failure_class", "exit_code", "command",
                      "passed_cases", "failed_cases", "skipped_cases"),
            "suspect_develop_task_ids": record.get("suspect_develop_task_ids", []),
            **({} if compact and record["status"] == "PASSED"
               else {"stdout_excerpt": _verification_stdout_excerpt(record)}),
        }
        for record in verifications
    ]
    local_delivery_summary = _build_local_delivery_summary(store, scope, project, tasks, verifications)
    details = None
    if payload.get("include_details"):
        oracle_details = []
        prior_md_hashes = set()
        oracle_authors = {
            **{attempt["attempt_id"]: attempt for attempt in historical_attempts if "attempt_id" in attempt},
            **attempts_by_id,
        }
        # Store.find returns records in insertion order, including after review updates.
        for record in oracles:
            author = oracle_authors.get(record.get("author_attempt_id"), {})
            author_task_id = author.get("task_id") or (record.get("task_ids") or [None])[0]
            doc_ref, preview, selected_path, candidate_paths = _resolve_oracle_document(
                store, scope, record, prior_md_hashes=prior_md_hashes, author_task_id=author_task_id,
            )
            detail = {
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
                    "intent_decisions",
                    "acceptance_checks",
                    "design_brief",
                    "design_decisions",
                    "verification_plan",
                    "requirement_coverage",
                    "author_content_ref",
                    "amended_workpacks_ref",
                    "amendment_reason",
                    "amended_by",
                    "amendment_diff_summary",
                ),
                "oracle_document_ref": doc_ref,
                "oracle_preview": preview,
            }
            if selected_path is not None:
                detail["oracle_document_path"] = selected_path
            if candidate_paths or doc_ref != record.get("oracle_content_ref"):
                detail["oracle_candidate_paths"] = candidate_paths
            oracle_details.append(detail)
        details = {
            "tasks_full": task_views if compact else tasks,
            "oracles": oracle_details,
            "local_verifications": verification_views,
            "local_reviews": reviews,
            "visual_reviews": visual_reviews,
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
        complete_line = (
            "全部本地任务已完成（`completed_local`，`local_delivery_complete=true`）。"
            "项目顶层运行态保持 `EXECUTING`，以便继续通过 `change.propose` 追加二轮迭代，"
            "或进入候选验收与发布（`candidate.freeze` / 人工验收）。"
        )
        if local_delivery_summary:
            tb = local_delivery_summary["target_branch"]
            if local_delivery_summary["integrated_into_target_branch"]:
                complete_line += (
                    f" 目标分支 `{tb}` 集成状态：已并入 `{tb}`；"
                    "如需在隔离目录复核可运行树，可执行 `verification.materialize_local`。"
                )
            else:
                complete_line += (
                    f" 目标分支 `{tb}` 集成状态：已验收本地记录尚未并入 `{tb}`（用户源码目录未被改写）；"
                    "可执行 `verification.materialize_local` 物化可运行交付目录，或按 `local_delivery_summary` 推荐命令手动 cherry-pick。"
                )
        markdown_lines.append(complete_line)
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
            "cross_review_summary": cross_review,
            "visual_review_summary": visual_review_summary,
            "local_delivery_summary": local_delivery_summary, "local_candidates": local_candidates,
            "details": details, "markdown": markdown}), verification_payload
