"""Bounded task input packages with one shared rule set and one role."""
from hashlib import sha256
from importlib.resources import files
import json
from os.path import lexists
from pathlib import Path
import re

from .command_contracts import project_delivery_mode
from .errors import DeliveryError, require
from .git_inputs import MarkdownTree
from .specs import resolve_instruction_refs
from .stages import run_id
from .storage import canonical
from .workspaces import _COMMIT, _git, _git_value, _repo


PLACEHOLDER = "@COCO_CONTEXT@"
RULES_SNAPSHOT_KIND = "rules_snapshot"
_BASELINE_CONTENT_MAX_BYTES = 16384
_BASELINE_TRUNCATION_SUFFIX = "\n...[truncated]"
_BASELINE_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"
)
_BASELINE_SECRET_RE = re.compile(
    r"(?i)\b(Bearer|Basic)([ \t]+)([A-Za-z0-9._~+/=-]{8,})"
    r"|\b(?:sk-(?:live-|proj-)?[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}"
    r"|github_pat_[A-Za-z0-9_]{12,}|AKIA[A-Z0-9]{16})\b"
)
_RULES_BINDING_FIELDS = {"task_id", "task_revision", "task_brief_digest", "effective_specs_digest",
                         "spec_profile_revision", "role"}
_BRIEF_FIELDS = ("inputs", "requirements", "contracts", "architecture", "protected_inputs", "acceptance_criteria",
                 "target_branch", "issue_ref", "spec_entry_refs", "completion_policy", "outputs", "budget",
                 "resource_policy", "required_capabilities",
                 "feedback_id", "regression_ref", "regression_case_refs", "verification_set_id",
                 "max_attempts", "max_execution_wall_seconds", "deliver_to",
                 "accepts_local_dependencies", "minimum_dependency_tier")


def context_budget(project):
    budget = project["policy"].get("context_budget_bytes", 65536)
    require(type(budget) is int and budget > 0, "INPUT_INVALID", "context_budget_bytes must be positive")
    return budget


def dependency_satisfied(upstream_task, downstream_task):
    if upstream_task["state"] != "DONE":
        return False
    if upstream_task.get("completion_tier") != "local":
        return True
    if downstream_task.get("minimum_dependency_tier") == "remote":
        return False
    return bool(downstream_task.get("accepts_local_dependencies", downstream_task.get("deliver_to") == "local"))


def unlock_ready_tasks(store, scope):
    for task in store.find(scope, "task"):
        if task["state"] == "PLANNED" and all(
            dependency_satisfied(store.get(scope, "task", dep), task) for dep in task["dependencies"]
        ):
            store.put(scope, "task", task["task_id"], {**task, "state": "READY"}, task["revision"])


def context_dependencies(store, scope, dependencies, downstream_task=None):
    result = []
    for key in dependencies:
        task = store.get(scope, "task", key)
        require(dependency_satisfied(task, downstream_task or {}), "DEPENDENCY_UNSATISFIED",
                f"Dependency {key} has no completion at the required tier")
        result.append({"task_id": key, "task_revision": task["task_revision"],
                       "output_ref": task.get("verified_output_ref")})
    return result


def _skill_root():
    try:
        return files("controller.skills")
    except ModuleNotFoundError as exc:
        if exc.name != "controller.skills":
            raise
        # Running directly from the project checkout uses the packaged source.
        return Path(__file__).resolve().parent.parent / "skills"


def _task_instruction_tree(store, project, task, snapshot):
    if commit := task.get("instruction_source_commit"):
        return MarkdownTree(project["workspace"], commit)
    if commit := task.get("worktree_base_commit"):
        return MarkdownTree(task["workspace"], commit)

    workspace = project["workspace"]
    if snapshot["digest"] != "sha256:" + snapshot["content_ref"]:
        effective = json.loads(store.object_get(project["project_id"], snapshot["content_ref"]))
        commit = effective["official_ref"]["commit"]
    elif "previous_run_id" in project:
        commit = project["base_commit"]
    elif (not lexists(Path(workspace) / ".git")
          and _git(workspace, "rev-parse", "--is-inside-work-tree", check=False).returncode != 0):
        # Legacy plain baseline objects also support projects without a Git checkout.
        return None
    root, _ = _repo(workspace)
    return MarkdownTree(root, commit or _git_value(root, "rev-parse", "--verify", "HEAD^{commit}"))


def task_profile(store, project, task):
    """Resolve the Profile recorded in the frozen Task Brief."""
    revision = task["spec_workflow_profile"]["revision"]
    if project["spec_profile"]["profile_revision"] == revision:
        return project["spec_profile"]
    return store.get(project["project_id"], "project_profile", revision)["profile"]


def oracle_context_inputs(store, scope, task):
    if oracle_id := task.get("oracle_ref"):
        oracle = store.get(scope, "oracle", oracle_id)
        task_ids = oracle.get("task_ids")
        bound = task_ids is None or task["task_id"] in task_ids
        if (bound and not task.get("policy_revalidation")
                and oracle.get("state") not in {"draft", "rejected"} and not oracle.get("blocking_reasons")
                and oracle.get("effective_specs_digest") == task["effective_specs_digest"]):
            inputs = {"oracle_object_ref": oracle["oracle_content_ref"], "oracle_id": oracle["oracle_id"],
                      "oracle_revision": oracle["revision"]}
            for field in ("intent_decisions", "acceptance_checks", "design_brief", "design_decisions", "verification_plan",
                          "requirement_coverage"):
                if oracle.get(field):
                    inputs[f"oracle_{field}"] = oracle[field]
            return inputs
    return {}


def _retry_text(text):
    from .intent import _brief_view, _scrub_unterminated_secrets

    return _scrub_unterminated_secrets(_brief_view(text))


def _scrub_baseline_tokens(text):
    text = _BASELINE_PEM_RE.sub("[REDACTED]", text)
    return _BASELINE_SECRET_RE.sub(
        lambda m: (m.group(1) + m.group(2) + "[REDACTED]") if m.group(1) else "[REDACTED]",
        text,
    )


def _scrub_baseline_text(text):
    from .runner import redact_text

    text = _BASELINE_PEM_RE.sub("[REDACTED]", text)
    return _scrub_baseline_tokens(redact_text(_retry_text(text)))


def _scrub_baseline_value(value):
    if isinstance(value, dict):
        return {key: _scrub_baseline_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_baseline_value(item) for item in value]
    if isinstance(value, str):
        return _scrub_baseline_text(value)
    return value


def _truncate_utf8(text, max_bytes):
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = _BASELINE_TRUNCATION_SUFFIX
    suffix_bytes = suffix.encode("utf-8")
    if max_bytes <= len(suffix_bytes):
        return encoded[:max_bytes].decode("utf-8", errors="ignore")
    head = encoded[: max_bytes - len(suffix_bytes)].decode("utf-8", errors="ignore").rstrip()
    return head + suffix


def _baseline_content_for_context(store, scope, baseline_ref):
    if baseline_ref is None or (isinstance(baseline_ref, str) and not baseline_ref.strip()):
        return None
    raw = store.object_get(scope, baseline_ref)
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    if not text.strip():
        return None
    from .intent import _brief_view

    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        cleaned = _scrub_baseline_text(text)
    else:
        scrubbed_obj = _scrub_baseline_value(_brief_view(_scrub_baseline_value(parsed)))
        if isinstance(scrubbed_obj, (dict, list)):
            formatted = json.dumps(scrubbed_obj, ensure_ascii=False, indent=2)
        else:
            formatted = str(scrubbed_obj)
        cleaned = _scrub_baseline_tokens(formatted)
    cleaned = cleaned.strip()
    if not cleaned:
        return None
    return _truncate_utf8(cleaned, _BASELINE_CONTENT_MAX_BYTES)


def _retry_context(store, scope, task):
    from .local_verification import KIND, _find, latest_matching_visual_review, resolve_screenshots, ui_probe_summary

    reason, prior_id = task.get("retry_reason"), task.get("retry_from_attempt_id")
    safe_reason = _retry_text(str(reason))[:1200].rstrip() if reason else reason
    retry = {"retry_reason": safe_reason, "prior_attempt_id": prior_id}
    if prior_id == task.get("current_attempt_id") and task.get("resume_conversation_id"):
        retry["resume_conversation_id"] = task["resume_conversation_id"]
    if task.get("reopen_completed_local"):
        retry["reopen_completed_local"] = True
    if task.get("retry_escalated_to"):
        retry["escalated_from"] = task.get("retry_escalated_from")
        retry["escalated_to"] = task.get("retry_escalated_to")
    if prior_id and (prior := _find(store, scope, "attempt", prior_id)) is not None:
        retry["prior_verified_commits"] = prior.get("verified_git_commits") or []
        if failure := prior.get("failure_class"):
            retry["prior_failure_class"] = failure
        if error := prior.get("result_error") or prior.get("error"):
            if isinstance(error, dict):
                error = error.get("message") or error.get("code") or ""
            retry["prior_error"] = _retry_text(str(error))[:1200].rstrip()
        if diag := prior.get("diagnostic_ref"):
            retry["prior_diagnostic_ref"] = diag
    if task.get("workspace") and task.get("worktree_base_commit"):
        try:
            retry["worktree_head"] = _git_value(task["workspace"], "rev-parse", "--verify", "HEAD^{commit}")
        except (DeliveryError, OSError):
            retry["worktree_head"] = None

    verification_id = task.get("retry_local_verification_id")
    if not verification_id or (rec := _find(store, scope, KIND, verification_id)) is None:
        return retry
    if probe := rec.get("ui_probe_result"):
        polish = latest_matching_visual_review(rec, store.find(scope, "visual_review"), verdict="NEEDS_POLISH")
        summary = ui_probe_summary(probe)
        try:
            shots = resolve_screenshots(store, scope, rec)
            shots_unavailable = False
        except DeliveryError:
            shots = []
            shots_unavailable = True
        feedback = {
            "verification_id": verification_id,
            "audit_passed": summary["audit_passed"],
            "audit_issues": [_retry_text(str(item))[:240] for item in (summary.get("audit_issues") or [])[:16]],
            "ergonomics_warnings": [_retry_text(str(item))[:240] for item in (summary.get("ergonomics_warnings") or [])[:16]],
            "visual_telemetry": summary.get("visual_telemetry") or {},
            "findings": [_retry_text(str(finding))[:240] for finding in (polish["findings"] if polish else [])[:16]],
            "screenshots": shots,
        }
        if shots_unavailable:
            feedback["screenshots_unavailable"] = True
        retry["ui_probe_feedback"] = feedback
    if rec["status"] == "FAILED":
        failure = {key: rec[key] for key in ("verification_id", "evidence_ref", "status", "failure_class",
                                           "test_task_id", "develop_task_id", "develop_commit", "test_commit")}
        for category in ("passed", "failed", "skipped"):
            failure[category + "_count"] = len(rec.get(category + "_cases") or [])
        cases = [_retry_text(str(case))[:240] for case in (rec.get("failed_cases") or [])[:25]]
        missing = [_retry_text(str(case))[:240] for case in (rec.get("missing_required_cases") or [])[:25]]
        raw_lines = "\n".join(rec.get(stream) or "" for stream in ("stdout", "stderr")).splitlines()
        summaries = [line for line in raw_lines if line.lstrip().startswith(("FAILED ", "not ok ", "✖"))]
        assertions = [line for line in raw_lines if "AssertionError" in line or "ERR_ASSERTION" in line]
        error_lines = [line for line in raw_lines if line.startswith(("ERROR ", "E   "))
                       or any(token in line for token in (
                           "ImportPathMismatchError", "ModuleNotFoundError", "ImportError",
                           "SyntaxError", "import file mismatch", "ERROR collecting",
                           "ERR_MODULE_NOT_FOUND", "ERR_REQUIRE_ESM", "ERR_TEST_FAILURE",
                           "TypeError:", "ReferenceError:", "RangeError:"))]
        non_info_lines = [line for line in raw_lines if line.strip() and not line.lstrip().startswith("ℹ")]
        tail_lines = non_info_lines[-3:] if non_info_lines else raw_lines[-3:]
        selected = cases[:1] + missing[:4] + summaries[:4] + error_lines[:8] + assertions[:3] + tail_lines
        failure["failed_cases"] = cases
        if missing:
            failure["missing_required_cases"] = missing
        failure["failure_excerpt"] = "\n".join(
            _retry_text(line)[:240] for line in dict.fromkeys(selected) if line.strip()
        )
        retry["failed_verification"] = failure
    return retry


def _trim_string_to_budget(context, container, key, budget):
    value = container.get(key)
    if not isinstance(value, str) or not value:
        return
    total = len(canonical(context).encode("utf-8"))
    if total <= budget:
        return
    fixed_bytes = total - len(canonical(value).encode("utf-8"))
    low, high = 0, len(value)
    while low < high:
        mid = (low + high + 1) // 2
        if fixed_bytes + len(canonical(value[:mid]).encode("utf-8")) <= budget:
            low = mid
        else:
            high = mid - 1
    container[key] = value[:low].rstrip()


def _fit_retry_context(context, budget):
    retry = context.get("retry_context")
    if not isinstance(retry, dict):
        return
    failure = retry.get("failed_verification")
    if isinstance(failure, dict):
        _trim_string_to_budget(context, failure, "failure_excerpt", budget)
        if len(canonical(context).encode("utf-8")) > budget:
            cases = list(failure.get("failed_cases") or [])
            while len(cases) > 1 and len(canonical(context).encode("utf-8")) > budget:
                cases.pop()
                failure["failed_cases"] = cases
            if len(canonical(context).encode("utf-8")) > budget and cases:
                failure["failed_cases"] = [cases[0][:80]]
    feedback = retry.get("ui_probe_feedback")
    if isinstance(feedback, dict) and len(canonical(context).encode("utf-8")) > budget:
        for list_key in ("ergonomics_warnings", "audit_issues", "findings"):
            items = list(feedback.get(list_key) or [])
            while len(items) > 1 and len(canonical(context).encode("utf-8")) > budget:
                items.pop()
                feedback[list_key] = items
            if len(canonical(context).encode("utf-8")) > budget and items:
                feedback[list_key] = [items[0][:80]]
        if len(canonical(context).encode("utf-8")) > budget and feedback.get("visual_telemetry"):
            feedback["visual_telemetry"] = {}
    if len(canonical(context).encode("utf-8")) > budget:
        _trim_string_to_budget(context, retry, "prior_error", budget)
    if len(canonical(context).encode("utf-8")) > budget:
        _trim_string_to_budget(context, retry, "retry_reason", budget)


def task_context(store, project, task, attempt):
    budget = context_budget(project)
    role = task["role"]
    skill_root = _skill_root()
    rules = [{"source": name, "content": skill_root.joinpath(name).read_text(encoding="utf-8")}
             for name in ("common.md", "roles/" + role + ".md")]
    snapshot = store.get(project["project_id"], "spec_snapshot", task["effective_specs_digest"])
    policy = project.get("policy") or {}
    inputs = {"effective_specs_digest": task["effective_specs_digest"], "spec_object_ref": snapshot["content_ref"],
              "baseline_ref": task["baseline_ref"], "spec_profile_revision": task["spec_workflow_profile"]["revision"],
              "instruction_source_commit": None, "delivery_mode": project_delivery_mode(project),
              "design_profile": policy.get("design_profile", "auto"), "design_guidance": policy.get("design_guidance")}
    baseline_content = _baseline_content_for_context(
        store, project["project_id"], inputs.get("baseline_ref") or project.get("baseline_ref")
    )
    if baseline_content:
        inputs["baseline_content"] = baseline_content
    source = _task_instruction_tree(store, project, task, snapshot)
    instructions = []
    if source is not None:
        inputs["instruction_source_commit"] = source.commit
        instructions = [{**ref, "content": source[ref["path"]]} for ref in
                        resolve_instruction_refs(task_profile(store, project, task), source, task["owned_paths"])]
    inputs.update(oracle_context_inputs(store, project["project_id"], task))
    dependencies = context_dependencies(store, project["project_id"], task["dependencies"], task)
    brief = {key: task[key] for key in _BRIEF_FIELDS if key in task}
    brief["kind"] = task["kind"]
    if sync := task.get("phase_sync"):
        brief["phase_sync"] = {key: sync[key] for key in ("head_sha", "phase_commit", "tree", "pr_number")}
    brief.setdefault("target_branch", project["target_branch"])
    context = {"schema_version": 1, "project_id": project["project_id"], "run_id": run_id(project), "task_id": task["task_id"],
        "task_revision": task["task_revision"], "task_brief_digest": task["brief_digest"],
        "attempt_id": attempt["attempt_id"], "authority_epoch": project["epoch"], "goal": task["goal"],
               "role": role, "workspace": attempt["workspace"] or project["workspace"], "owned_paths": task["owned_paths"],
        "role_rules": rules, "applicable_instructions": instructions, "inputs": inputs, "dependencies": dependencies,
        "task_brief": brief, "context_transport": attempt["context_transport"],
        "context_budget_bytes": budget,
        "result_protocol": {"destination": "task.submit_result" if attempt["context_transport"] == "native_host" else "COCO_RESULT_PATH",
                            "fields": ["schema_version", "project_id", "task_id", "attempt_id", "task_revision",
                                       "task_brief_digest", "authority_epoch", "outcome", "outputs"],
                            "outcome": "OUTPUT_READY", "objects_command": "object.get"}}
    has_retry = bool(
        task.get("retry_reason") or task.get("retry_from_attempt_id")
        or task.get("reopen_completed_local") or task.get("retry_escalated_to")
    )
    if has_retry:
        context["retry_context"] = _retry_context(store, project["project_id"], task)
    if len(canonical(context).encode("utf-8")) > budget and "baseline_content" in inputs:
        _trim_string_to_budget(context, inputs, "baseline_content", budget)
        if not inputs.get("baseline_content"):
            inputs.pop("baseline_content", None)
    if has_retry and len(canonical(context).encode("utf-8")) > budget:
        _fit_retry_context(context, budget)
    require(len(canonical(context).encode("utf-8")) <= budget, "CONTEXT_BUDGET_EXCEEDED",
            "Required task inputs exceed the configured context budget; narrow the task or explicitly revise its budget")
    return context


def rules_snapshot_binding(task):
    profile = task.get("spec_workflow_profile")
    return {"task_id": task["task_id"], "task_revision": task.get("task_revision"),
            "task_brief_digest": task.get("brief_digest"), "effective_specs_digest": task.get("effective_specs_digest"),
            "spec_profile_revision": profile.get("revision") if isinstance(profile, dict) else None, "role": task.get("role")}


def rules_snapshot_metadata(value):
    """Validate rules evidence and return the metadata covered by device portability checks."""
    fields = _RULES_BINDING_FIELDS | {"schema_version", "instruction_source_commit", "role_rules", "applicable_instructions"}
    if (not isinstance(value, dict) or value.keys() != fields or type(value["schema_version"]) is not int
            or value["schema_version"] != 1 or type(value["task_revision"]) is not int or value["task_revision"] < 1
            or not all(isinstance(value[key], str) and value[key] for key in _RULES_BINDING_FIELDS - {"task_revision"})):
        return None
    role_rules, instructions = value["role_rules"], value["applicable_instructions"]
    if (not isinstance(role_rules, list) or not all(isinstance(item, dict) and item.keys() == {"source", "content"}
            and isinstance(item["content"], str) for item in role_rules)
            or [item["source"] for item in role_rules] != ["common.md", f"roles/{value['role']}.md"]):
        return None
    commit = value["instruction_source_commit"]
    if ((commit is not None and (not isinstance(commit, str) or not _COMMIT.fullmatch(commit)))
            or not isinstance(instructions, list) or (instructions and commit is None)):
        return None
    for entry in instructions:
        if (not isinstance(entry, dict) or entry.keys() != {"path", "scope", "revision", "content"}
                or not all(isinstance(entry[field], str) for field in ("path", "scope", "content"))
                or entry["revision"] != "sha256:" + sha256(entry["content"].encode()).hexdigest()):
            return None
    return {**value, "role_rules": [{"source": rule["source"]} for rule in role_rules],
            "applicable_instructions": [{key: val for key, val in rule.items() if key != "content"} for rule in instructions]}


def capture_rules_ref(store, scope, task, attempt):
    """Archive the rule subset of the immutable context for the adopted result."""
    require(bool(attempt.get("context_ref")), "CONTEXT_REQUIRED", "Attempt has no frozen context")
    context = json.loads(store.object_get(scope, attempt["context_ref"]))
    binding = rules_snapshot_binding(task)
    inputs = context["inputs"]
    bound = {**{key: context[key] for key in ("task_id", "task_revision", "task_brief_digest", "role")},
             **{key: inputs[key] for key in ("effective_specs_digest", "spec_profile_revision")}}
    require(context.get("schema_version") == 1 and bound == binding and context["project_id"] == scope
            and context["attempt_id"] == attempt["attempt_id"] and context["authority_epoch"] == attempt["epoch"],
            "EVIDENCE_STALE", "Frozen rules do not match this attempt and task input")
    require("instruction_source_commit" in inputs or bool(task.get("worktree_base_commit")),
            "CONTEXT_REQUIRED", "Frozen context did not record the source of project rules")
    snapshot = {"schema_version": 1, **binding,
                "instruction_source_commit": inputs.get("instruction_source_commit", task.get("worktree_base_commit")),
                "role_rules": context["role_rules"], "applicable_instructions": context["applicable_instructions"]}
    require(rules_snapshot_metadata(snapshot) is not None, "OBJECT_CORRUPT", "Frozen rules evidence is invalid")
    return store.object_put(scope, canonical(snapshot))


def legacy_adopted_rules_ref(store, scope, task):
    """Recover rules only when the old task's adopted output can be tied to its context."""
    if task["state"] != "DONE" or not task.get("current_attempt_id") or not task.get("verified_output_ref"):
        return None
    try:
        attempt = store.get(scope, "attempt", task["current_attempt_id"])
        if attempt["state"] != "SUCCEEDED" or attempt.get("terminal_confirmed") is not True:
            return None
        result = json.loads(store.object_get(scope, attempt["result_ref"]))
        binding = {"project_id": scope, "task_id": task["task_id"], "task_revision": task["task_revision"],
                   "task_brief_digest": task["brief_digest"], "attempt_id": attempt["attempt_id"],
                   "authority_epoch": attempt["epoch"], "outcome": "OUTPUT_READY"}
        if any(result[key] != value for key, value in binding.items()):
            return None
        adopted = json.loads(store.object_get(scope, task["verified_output_ref"]))
        outputs = [("git_commit", item["commit"]) if item.get("source_kind") == "git_commit" else ("object", item["ref"])
                   for item in adopted["outputs"]]
        if not outputs or outputs != [(item["kind"], item["ref"]) for item in result["outputs"]]:
            return None
        return capture_rules_ref(store, scope, task, attempt)
    except (ValueError, KeyError, TypeError, RecursionError):
        return None


def resume_brief(store, project):
    """Keep old logs and task detail out of the default recovery context."""
    scope = project["project_id"]
    tasks = store.find(scope, "task")
    brief = {"project_id": scope, "state": project["state"], "control_status": project["control_status"],
             "baseline_ref": project.get("baseline_ref"), "task_count": len(tasks), "tasks": [], "omitted_tasks": len(tasks),
             "details_command": "project.status", "history": "Fetch specific immutable evidence only when needed"}
    budget = context_budget(project)
    require(len(canonical(brief).encode()) <= budget, "CONTEXT_BUDGET_EXCEEDED", "Recovery envelope exceeds the context budget")
    for task in tasks:
        item = {key: task[key] for key in ("task_id", "role", "state", "goal", "task_revision")}
        item["output_ref"] = task.get("verified_output_ref")
        brief["tasks"].append(item)
        brief["omitted_tasks"] -= 1
        if len(canonical(brief).encode()) > budget:
            brief["tasks"].pop()
            brief["omitted_tasks"] += 1
    return brief
