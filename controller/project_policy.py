"""Adopt explicitly approved project configuration at a settled boundary."""

import json

from adapters.codex_review import REPORT_PROMPT_SHA256, valid_review_trust

from .changes import dependent_tasks
from .context import (
    _task_instruction_tree, context_budget, legacy_adopted_rules_ref, rules_snapshot_binding,
    rules_snapshot_metadata, task_profile,
)
from .errors import DeliveryError, require
from .git_inputs import MarkdownTree, activation_commit
from .permissions import require_supported_permission
from .planned_handoff import project_activity
from .resources import ResourceError, resource_admission_inputs
from .specs import STAGES, SpecError, resolve_instruction_refs, validate_profile
from .storage import canonical, digest


_KIND = "project_policy"
_PROFILE_KIND = "project_profile"
_STALE_CANDIDATE = "candidate_policy_stale"
_VISUAL_REVIEW_FLAGS = {"require_independent_visual_review", "require_heterogeneous_visual_review"}
_FIELDS = {"resources", "allow_cross_group", "context_budget_bytes", "log_limit_bytes", "permissions",
           "permission_mode", "github", "release"} | _VISUAL_REVIEW_FLAGS
_GITHUB_FIELDS = {
    "pre_review_checks", "pre_review_checkout", "pre_review_context", "review_actor", "review_evidence",
    "review_policy_revision", "review_prompt_sha256",
    "read_role", "contract_ref", "integration_checks", "integration_checkout", "promotion_checks",
    "merge_queue", "combined_verification_required", "verification_checks", "verification_checkout", "pr_pairs",
    "required_platforms", "release_workflow_id", "installation_checks", "release_smoke_workflow",
    "release_smoke_checks", "sdd_check",
    "delivery_tier", "merge_policy", "identity_mode", "allow_local_review_fallback",
}
_RELEASE_FIELDS = {"approvalMode", "required_human_ac", "require_real_world_observation", "release_target"}
_DELIVERY_TIERS = {"tier3", "tier2_standard_pr"}
_MERGE_POLICIES = {"L1_merge_queue", "L2_pr_merge", "L2_ready_pr"}
_IDENTITY_MODES = {"distinct_role_apps", "shared_app"}
_APPLY = {"scope_id", "request_id", "expected_revision", "decision_ref"}
_DECISION = {"scope_id", "request_id", "expected_revision", "decision_id", "kind", "raw_message", "actor_id",
             "changes", "task_ids"}
_TERMINAL = {"CANCELLED", "SUPERSEDED"}
_LAUNCH = {"PLANNED", "READY", "ACTIVE", "BLOCKED"}
_PROFILE_ORACLE = ("oracle_independence", "issue_link_required_for_implementation",
                   "oracle_required_before_delegated_implementation")
_SPEC_SOURCES = ("profile_id", "profile_semantic_version", "template_adapter")
_RULE_FIELDS = ("paths", "scope", "source_refs")


def _policy_revision(project):
    return project.get("policy_revision") or digest({"policy": project["policy"], "spec_profile": project.get("spec_profile")})


def versions(store, project):
    profile = project.get("spec_profile") or {}
    resources = store.find("authority", "resource_source")
    return {
        "policy_revision": _policy_revision(project),
        "configuration_revision": resources[0]["configuration_revision"] if resources else None,
        "profile_revision": profile.get("profile_revision"),
    }


def _changed_fields(old, new):
    return {key for key in old.keys() | new.keys() if (key in old) != (key in new) or old.get(key) != new.get(key)}


def validate_visual_review_policy(policy):
    for field in sorted(_VISUAL_REVIEW_FLAGS):
        require(type(policy.get(field, False)) is bool, "INPUT_INVALID", f"{field} must be boolean")


def release_approval_mode(policy, *, error_code="GITHUB_POLICY_MISSING"):
    release = policy.get("release", {})
    require(isinstance(release, dict), error_code, "Release policy must be an object")
    mode = release.get("approvalMode", "acceptance_implies_release")
    require(mode in ("acceptance_implies_release", "separate_release_approval"), error_code,
            "Unknown project release approval mode")
    return mode


def validate_review_prompt_policy(github):
    if isinstance(github, dict) and "review_prompt_sha256" in github:
        revision = github.get("review_policy_revision")
        require(github["review_prompt_sha256"] == REPORT_PROMPT_SHA256
                and isinstance(revision, str) and bool(revision.strip()),
                "INPUT_INVALID", "Pin the bundled Review prompt digest and local policy revision")


def validate_github_delivery_policy(github):
    if github is None:
        return
    require(isinstance(github, dict), "INPUT_INVALID", "GitHub policy must be an object")
    delivery_tier = github.get("delivery_tier", "tier3")
    require(isinstance(delivery_tier, str) and delivery_tier in _DELIVERY_TIERS,
            "INPUT_INVALID", "delivery_tier must be 'tier3' or 'tier2_standard_pr'")
    merge_policy = github.get("merge_policy", "L1_merge_queue")
    require(isinstance(merge_policy, str) and merge_policy in _MERGE_POLICIES,
            "INPUT_INVALID", "merge_policy must be 'L1_merge_queue', 'L2_pr_merge', or 'L2_ready_pr'")
    identity_mode = github.get("identity_mode", "distinct_role_apps")
    require(isinstance(identity_mode, str) and identity_mode in _IDENTITY_MODES,
            "INPUT_INVALID", "identity_mode must be 'distinct_role_apps' or 'shared_app'")
    fallback = github.get("allow_local_review_fallback", False)
    require(type(fallback) is bool, "INPUT_INVALID", "allow_local_review_fallback must be boolean")
    if delivery_tier == "tier3":
        require(
            identity_mode == "distinct_role_apps" and merge_policy == "L1_merge_queue" and fallback is False,
            "INPUT_INVALID",
            "tier3 requires distinct_role_apps, L1_merge_queue, and allow_local_review_fallback=False",
        )


def validate_release_policy(release):
    if release is None:
        return
    require(isinstance(release, dict), "INPUT_INVALID", "Release policy must be an object")
    require(release.keys() <= _RELEASE_FIELDS, "INPUT_INVALID", "Use the supported Release policy fields")
    release_approval_mode({"release": release}, error_code="INPUT_INVALID")
    if "required_human_ac" in release:
        required_ac = release["required_human_ac"]
        require(
            isinstance(required_ac, list) and all(isinstance(item, str) and bool(item.strip()) for item in required_ac),
            "INPUT_INVALID", "required_human_ac must be a list of non-empty strings",
        )
    if "require_real_world_observation" in release:
        require(
            type(release["require_real_world_observation"]) is bool,
            "INPUT_INVALID", "require_real_world_observation must be boolean",
        )
    if "release_target" in release:
        target = release["release_target"]
        require(
            isinstance(target, str) and bool(target.strip()),
            "INPUT_INVALID", "release_target must be a non-empty string",
        )


def _configuration(store, project, changes):
    require(isinstance(changes, dict) and changes and changes.keys() <= {"policy", "spec_profile"},
            "INPUT_INVALID", "Provide the complete replacement policy, Profile, or both")
    original = project["policy"]
    policy = changes.get("policy", original)
    require(isinstance(policy, dict), "INPUT_INVALID", "Project policy must be an object")
    fields = _changed_fields(original, policy)
    require(fields <= _FIELDS, "INPUT_INVALID", "Project policy contains an unsupported change")
    if "release" in fields:
        release_approval_mode(policy, error_code="INPUT_INVALID")
        release = original.get("release", {})
        new_release = policy.get("release", {})
        require(_changed_fields(release if isinstance(release, dict) else {}, new_release) <= _RELEASE_FIELDS,
                "INPUT_INVALID", "Use the supported Release policy fields")
        validate_release_policy(new_release)
    github = policy.get("github", {})
    require(isinstance(github, dict), "INPUT_INVALID", "GitHub policy must be an object")
    old_github = original.get("github", {})
    require(isinstance(old_github, dict), "INPUT_INVALID", "Current GitHub policy is not an object")
    github_changes = _changed_fields(old_github, github)
    require(github_changes <= _GITHUB_FIELDS, "INPUT_INVALID", "Use supported GitHub policy fields")
    validate_github_delivery_policy(github)
    review_revision = github.get("review_policy_revision")
    validate_review_prompt_policy(github)
    if "review_evidence" in github:
        actor = github.get("review_actor")
        require(valid_review_trust(github["review_evidence"])
                and all(isinstance(value, str) and bool(value.strip()) for value in (actor, review_revision)),
                "INPUT_INVALID", "Pin the Codex Review format, actor, user ID, App ID, and local policy revision")
    if github_changes & {"review_actor", "review_evidence"}:
        require(review_revision != old_github.get("review_policy_revision"),
                "INPUT_INVALID", "A changed Review trust policy requires a distinct Review policy revision")
    if "review_prompt_sha256" in github_changes:
        require(isinstance(review_revision, str) and bool(review_revision.strip())
                and review_revision != old_github.get("review_policy_revision"),
                "INPUT_INVALID", "A changed Review prompt requires a distinct Review policy revision")
    if "review_policy_revision" in github_changes and "review_policy_revision" in github:
        require(isinstance(review_revision, str) and bool(review_revision.strip()),
                "INPUT_INVALID", "Provide a nonempty Review policy revision")
        history = store.find(project["project_id"], _KIND)
        require(all(row["policy"].get("github", {}).get("review_policy_revision") != review_revision for row in history),
                "INPUT_INVALID", "A previously used Review policy revision cannot be reused")
    resources = policy.get("resources", {})
    require(isinstance(resources, dict) and resources.keys() <= {"config_groups", "constraints"},
            "INPUT_INVALID", "Use the supported project resource policy fields")
    require(type(policy.get("allow_cross_group", False)) is bool, "INPUT_INVALID", "allow_cross_group must be boolean")
    validate_visual_review_policy(policy)
    log_limit = policy.get("log_limit_bytes", 1024 * 1024)
    require(type(log_limit) is int and log_limit > 0, "INPUT_INVALID", "log_limit_bytes must be positive")
    updated = {**project, "policy": policy}
    context_budget(updated)
    updated.update(require_supported_permission(updated))
    if "spec_profile" in changes:
        try:
            profile = validate_profile(changes["spec_profile"])
        except SpecError as error:
            raise DeliveryError(error.code, str(error), details=error.details) from None
        updated.update(spec_profile=profile,
                       spec_profile_explicit=project.get("spec_profile_explicit") is True or profile != project["spec_profile"])
    return updated


def _resource_inputs(project, task=None):
    try:
        return resource_admission_inputs(project, task)
    except ResourceError as error:
        raise DeliveryError(error.code, str(error), details=error.details) from None


def _rule_refs(rows):
    return [{key: row[key] for key in ("path", "scope", "revision")} for row in rows]


def _instructions_changed(store, project, task, previous, proposed, new_tree):
    if new_tree is None and all(previous.get(key) == proposed.get(key) for key in _RULE_FIELDS):
        return False
    scope = project["project_id"]
    try:
        if task["state"] in {"DONE", "OUTPUT_READY"}:
            reference = task.get("rules_snapshot_ref") or legacy_adopted_rules_ref(store, scope, task)
            if not reference:
                return True
            frozen = json.loads(store.object_get(scope, reference))
            metadata = rules_snapshot_metadata(frozen)
            if not metadata or any(frozen[key] != value for key, value in rules_snapshot_binding(task).items()):
                return True
            old_refs = _rule_refs(frozen["applicable_instructions"])
            commit = frozen["instruction_source_commit"]
            tree = MarkdownTree(project["workspace"], commit) if commit else None
        else:
            snapshot = store.get(scope, "spec_snapshot", task["effective_specs_digest"])
            tree = _task_instruction_tree(store, project, task, snapshot)
            old_refs = resolve_instruction_refs(previous, tree, task["owned_paths"]) if tree is not None else []
        current = new_tree if new_tree is not None else tree
        if current is None:
            return bool(proposed.get("source_refs"))
        return old_refs != resolve_instruction_refs(proposed, current, task["owned_paths"])
    except SpecError:
        # An instruction not present at the old Git snapshot requires fresh evidence.
        return True
    except DeliveryError as error:
        if error.code not in {"NOT_FOUND", "RECOVERY_INCOMPLETE", "OBJECT_CORRUPT", "WORKSPACE_CONFLICT", "SPEC_SOURCE_MISSING"}:
            raise
        return True


def _impact(store, project, proposed, tasks, new_tree):
    old, new = project["spec_profile"], proposed["spec_profile"]
    rebuild = set()
    admission = set()
    resource_changed = _resource_inputs(project) != _resource_inputs(proposed)
    profile_changed = old["profile_revision"] != new["profile_revision"]
    relevant = [task for task in tasks if task["state"] not in _TERMINAL]
    for task in relevant:
        key = task["task_id"]
        if resource_changed and task["state"] in _LAUNCH and _resource_inputs(project, task) != _resource_inputs(proposed, task):
            admission.add(key)
        if not profile_changed:
            continue
        previous = task_profile(store, project, task)
        oracle_sensitive = task["role"] == "develop" and task["kind"] == "change"
        if (any(previous.get(field) != new.get(field) for field in _SPEC_SOURCES)
                or any(previous["paths"][stage] != new["paths"][stage] for stage in STAGES)
                or oracle_sensitive and any(previous.get(field) != new.get(field) for field in _PROFILE_ORACLE)
                or _instructions_changed(store, project, task, previous, new, new_tree)):
            rebuild.add(key)
    if rebuild:
        scope = project["project_id"]
        author_task_ids = {row["attempt_id"]: row["task_id"] for row in store.find(scope, "attempt")}
        oracle_dependencies = {row["oracle_id"]: author_task_ids.get(row["author_attempt_id"])
                               for row in store.find(scope, "oracle")}
        rebuild = dependent_tasks([
            {**task, "dependencies": [*task["dependencies"], author]}
            if (author := oracle_dependencies.get(task.get("oracle_ref"))) else task
            for task in relevant
        ], rebuild)
    return sorted(rebuild | admission), sorted(rebuild)


def _binding(project, changes, proposed, affected, rebuild, activation):
    semantic = {"policy": {key: value for key, value in proposed["policy"].items() if key not in {"resources", "allow_cross_group"}},
                "resource_admission": _resource_inputs(proposed),
                "profile_revision": proposed["spec_profile"]["profile_revision"]}
    return {
        "project_id": project["project_id"], "project_revision": project["revision"], "run_id": project.get("run_id"),
        "previous_policy_revision": _policy_revision(project),
        "changes_digest": digest(changes), "semantic_digest": digest(semantic),
        "affected_task_ids": affected, "rebuilt_task_ids": rebuild, "activation": activation,
    }


def prepare(store, scope, command, payload):
    """Compute Git-backed impact before the Controller acquires its write transaction."""
    deciding = command == "decision.submit"
    require(payload.keys() == (_DECISION if deciding else _APPLY), "INPUT_INVALID", "Use the exact project policy command fields")
    revision = payload.get("expected_revision")
    require(type(revision) is int and revision > 0, "INPUT_INVALID", "Provide the current project revision")
    project = store.get(scope, "project", scope)
    require(revision == project["revision"], "STATE_CONFLICT", "Project revision changed")
    if deciding:
        changes = payload["changes"]
        decision = None
        ids = payload["task_ids"]
        require(isinstance(ids, list) and all(isinstance(key, str) and key for key in ids)
                and len(set(ids)) == len(ids), "INPUT_INVALID", "Name distinct affected task IDs")
        require(isinstance(payload["decision_id"], str) and payload["decision_id"].strip(),
                "INPUT_INVALID", "Name the policy decision")
    else:
        require(project["control_status"] == "PAUSED", "STATE_CONFLICT", "Pause the project before adopting its policy")
        key = payload["decision_ref"]
        require(isinstance(key, str) and key.strip(), "INPUT_INVALID", "Provide the recorded project policy decision")
        try:
            decision = store.get(scope, "decision", key)
        except DeliveryError as error:
            if error.code != "NOT_FOUND":
                raise
            raise DeliveryError("EVIDENCE_STALE", "No project-owned policy decision matches this request") from None
        require(decision["kind"] == _KIND and decision["project_revision"] == revision,
                "EVIDENCE_STALE", "Decision does not approve the current project policy revision")
        store.object_get(scope, decision["source_ref"])
        changes = json.loads(store.object_get(scope, decision["configuration_input_ref"]))
    proposed = _configuration(store, project, changes)
    tasks = store.find(scope, "task")
    activation, tree = None, None
    ref = proposed["spec_profile"]["activation_ref"]
    if ref != project["spec_profile"]["activation_ref"]:
        activation = {"ref": ref, "commit": activation_commit(project["workspace"], ref)}
        tree = MarkdownTree(project["workspace"], activation["commit"])
    affected, rebuild = _impact(store, project, proposed, tasks, tree)
    binding = _binding(project, changes, proposed, affected, rebuild, activation)
    matches = sorted(ids) == affected if deciding else all(decision.get(key) == value for key, value in binding.items())
    require(matches, "EVIDENCE_STALE", "Decision must cover the exact project policy input and affected tasks")
    return {"project": project, "tasks": tasks, "changes": changes, "proposed": proposed, "binding": binding, "decision": decision}


def verify_prepared(store, scope, prepared):
    require(store.get(scope, "project", scope) == prepared["project"] and store.find(scope, "task") == prepared["tasks"],
            "STATE_CONFLICT", "Project or task inputs changed during policy evaluation")
    if activation := prepared["binding"]["activation"]:
        require(activation_commit(prepared["project"]["workspace"], activation["ref"]) == activation["commit"],
                "EVIDENCE_STALE", "The approved local activation ref changed")


def decision_binding(store, scope, prepared):
    verify_prepared(store, scope, prepared)
    return {**prepared["binding"], "configuration_input_ref": store.object_put(scope, canonical(prepared["changes"]))}


def get_policy(store, scope, revision):
    require(isinstance(revision, str) and revision, "INPUT_INVALID", "Provide a policy revision")
    project = store.get(scope, "project", scope)
    if revision == _policy_revision(project) and "policy_revision" not in project:
        return _history(store, project)
    record = store.get(scope, _KIND, revision)
    record.pop("revision")
    profile = store.get(scope, _PROFILE_KIND, record["profile_revision"])["profile"]
    return {**record, "spec_profile": profile}


def _history(store, project):
    return {**versions(store, project), "policy": project["policy"], "project_id": project["project_id"],
            "spec_profile": project.get("spec_profile")}


def _keep_profile(store, scope, profile):
    revision = profile["profile_revision"]
    if not any(row["profile_revision"] == revision for row in store.find(scope, _PROFILE_KIND)):
        store.put(scope, _PROFILE_KIND, revision, {"profile_revision": revision, "profile": profile}, None)


def apply(store, scope, prepared, *, request_id):
    verify_prepared(store, scope, prepared)
    activity = project_activity(store, scope)
    if any(activity.values()):
        raise DeliveryError("PROJECT_NOT_QUIESCENT", "Resolve this project's execution and external operations first",
                            details=activity)
    store.enable_versioned_project_state(prepared["database_upgrade"], command="project.policy.apply",
                                         scope_id=scope, operation_id=request_id)
    project, proposed, decision = (prepared[key] for key in ("project", "proposed", "decision"))
    binding = prepared["binding"]
    for profile in (project["spec_profile"], proposed["spec_profile"]):
        _keep_profile(store, scope, profile)
    previous = _policy_revision(project)
    if "policy_revision" not in project:
        record = _history(store, project)
        record.pop("spec_profile")
        store.put(scope, _KIND, previous, record, None)
    revision = digest({"previous": previous, "decision_id": decision["decision_id"], "binding": binding})
    proposed = {**proposed, "policy_revision": revision}
    history = _history(store, proposed)
    history.pop("spec_profile")
    store.put(scope, _KIND, revision, {**history, **binding, "source_ref": decision["source_ref"],
        "decision_ref": decision["decision_id"], "configuration_input_ref": decision["configuration_input_ref"]}, None)
    rebuild = set(binding["rebuilt_task_ids"])
    for task in prepared["tasks"]:
        if task["task_id"] in rebuild:
            store.put(scope, "task", task["task_id"], {**task, "state": "BLOCKED",
                "policy_revalidation": {"policy_revision": revision, "profile_revision": history["profile_revision"]}}, task["revision"])
    if (rebuild or binding["activation"]
            or project["policy"].get("github", {}) != proposed["policy"].get("github", {})):
        stale = {item["candidate_id"] for item in store.find(scope, _STALE_CANDIDATE)}
        for candidate in store.find(scope, "candidate"):
            key = candidate["candidate_id"]
            if key not in stale:
                store.put(scope, _STALE_CANDIDATE, key, {"candidate_id": key, "policy_revision": revision}, None)
    updated = store.put(scope, "project", scope, proposed, project["revision"])
    return {**versions(store, updated), "project_revision": updated["revision"],
            **{key: binding[key] for key in ("affected_task_ids", "rebuilt_task_ids")}}


def require_current_candidate_policy(store, scope, candidate_id):
    stale = store.db.execute("SELECT 1 FROM records WHERE scope=? AND kind=? AND id=?",
                             (scope, _STALE_CANDIDATE, candidate_id)).fetchone()
    require(stale is None, "EVIDENCE_STALE", "Candidate evidence must be renewed under the adopted project policy")
