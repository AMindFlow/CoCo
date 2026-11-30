"""Bounded task input packages with one shared rule set and one role."""
from importlib.resources import files
import json
from os.path import lexists
from pathlib import Path

from .errors import require
from .git_inputs import MarkdownTree
from .specs import resolve_instruction_refs
from .storage import canonical
from .workspaces import _git, _git_value, _repo


PLACEHOLDER = "@COCO_CONTEXT@"
_BRIEF_FIELDS = ("inputs", "requirements", "contracts", "architecture", "protected_inputs", "acceptance_criteria",
                 "target_branch", "issue_ref", "spec_entry_refs", "completion_policy", "outputs", "budget",
                 "resource_policy", "required_capabilities",
                 "feedback_id", "regression_ref", "regression_case_refs", "verification_set_id",
                 "max_attempts", "max_execution_wall_seconds")


def context_budget(project):
    budget = project["policy"].get("context_budget_bytes", 65536)
    require(type(budget) is int and budget > 0, "INPUT_INVALID", "context_budget_bytes must be positive")
    return budget


def context_dependencies(store, scope, dependencies):
    result = []
    for key in dependencies:
        task = store.get(scope, "task", key)
        require(task["state"] == "DONE", "DEPENDENCY_UNSATISFIED", f"Dependency {key} not done")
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
    if commit := task.get("worktree_base_commit"):
        return MarkdownTree(task["workspace"], commit)

    workspace = project["workspace"]
    if snapshot["digest"] != "sha256:" + snapshot["content_ref"]:
        effective = json.loads(store.object_get(project["project_id"], snapshot["content_ref"]))
        commit = effective["official_ref"]["commit"]
    elif (not lexists(Path(workspace) / ".git")
          and _git(workspace, "rev-parse", "--is-inside-work-tree", check=False).returncode != 0):
        # Legacy plain baseline objects also support projects without a Git checkout.
        return None
    root, _ = _repo(workspace)
    return MarkdownTree(root, commit or _git_value(root, "rev-parse", "--verify", "HEAD^{commit}"))


def task_context(store, project, task, attempt):
    budget = context_budget(project)
    role = task["role"]
    skill_root = _skill_root()
    rules = [{"source": name, "content": skill_root.joinpath(name).read_text(encoding="utf-8")}
             for name in ("common.md", "roles/" + role + ".md")]
    snapshot = store.get(project["project_id"], "spec_snapshot", task["effective_specs_digest"])
    inputs = {"effective_specs_digest": task["effective_specs_digest"], "spec_object_ref": snapshot["content_ref"],
              "baseline_ref": task["baseline_ref"], "spec_profile_revision": task["spec_workflow_profile"]["revision"]}
    source = _task_instruction_tree(store, project, task, snapshot)
    instructions = []
    if source is not None:
        inputs["instruction_source_commit"] = source.commit
        instructions = [{**ref, "content": source[ref["path"]]} for ref in
                        resolve_instruction_refs(project["spec_profile"], source, task["owned_paths"])]
    if task.get("oracle_ref"):
        oracle = store.get(project["project_id"], "oracle", task["oracle_ref"])
        inputs["oracle_object_ref"] = oracle["oracle_content_ref"]
    dependencies = context_dependencies(store, project["project_id"], task["dependencies"])
    brief = {key: task[key] for key in _BRIEF_FIELDS if key in task}
    brief.setdefault("target_branch", project["target_branch"])
    context = {"schema_version": 1, "project_id": project["project_id"], "task_id": task["task_id"],
        "task_revision": task["task_revision"], "task_brief_digest": task["brief_digest"],
        "attempt_id": attempt["attempt_id"], "authority_epoch": project["epoch"], "goal": task["goal"],
        "role": role, "workspace": attempt["workspace"], "owned_paths": task["owned_paths"],
        "role_rules": rules, "applicable_instructions": instructions, "inputs": inputs, "dependencies": dependencies,
        "task_brief": brief, "context_transport": attempt["context_transport"],
        "context_budget_bytes": budget,
        "result_protocol": {"destination": "task.submit_result" if attempt["context_transport"] == "native_host" else "COCO_RESULT_PATH",
                            "fields": ["schema_version", "project_id", "task_id", "attempt_id", "task_revision",
                                       "task_brief_digest", "authority_epoch", "outcome", "outputs"],
                            "outcome": "OUTPUT_READY", "objects_command": "object.get"}}
    require(len(canonical(context).encode("utf-8")) <= budget, "CONTEXT_BUDGET_EXCEEDED",
            "Required task inputs exceed the configured context budget; narrow the task or explicitly revise its budget")
    return context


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
