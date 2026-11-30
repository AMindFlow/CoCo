"""Bounded task input packages with one shared rule set and one role."""
from importlib.resources import files

from .errors import require
from .git_inputs import read_tree
from .specs import resolve_instruction_refs
from .storage import canonical


def task_context(store, project, task, attempt):
    budget = project["policy"].get("context_budget_bytes", 65536)
    require(type(budget) is int and budget > 0, "INPUT_INVALID", "context_budget_bytes must be positive")
    role = task["role"]
    rules = [{"source": name, "content": files("skills").joinpath(name).read_text(encoding="utf-8")}
             for name in ("common.md", "roles/" + role + ".md")]
    instructions = []
    if task.get("worktree_base_commit"):
        source = read_tree(task["workspace"], task["worktree_base_commit"])
        instructions = [{**ref, "content": source[ref["path"]]} for ref in
                        resolve_instruction_refs(project["spec_profile"], source, task["owned_paths"])]
    snapshot = store.get(project["project_id"], "spec_snapshot", task["effective_specs_digest"])
    inputs = {"effective_specs_digest": task["effective_specs_digest"], "spec_object_ref": snapshot["content_ref"],
              "baseline_ref": task["baseline_ref"], "spec_profile_revision": task["spec_workflow_profile"]["revision"]}
    if task.get("oracle_ref"):
        oracle = store.get(project["project_id"], "oracle", task["oracle_ref"])
        inputs["oracle_object_ref"] = oracle["oracle_content_ref"]
    dependencies = [{"task_id": key, "output_ref": store.get(project["project_id"], "task", key).get("verified_output_ref")}
                    for key in task["dependencies"]]
    context = {"schema_version": 1, "project_id": project["project_id"], "task_id": task["task_id"],
        "task_revision": task["task_revision"], "task_brief_digest": task["brief_digest"],
        "attempt_id": attempt["attempt_id"], "authority_epoch": project["epoch"], "goal": task["goal"],
        "role": role, "workspace": attempt["workspace"], "owned_paths": task["owned_paths"],
        "role_rules": rules, "applicable_instructions": instructions, "inputs": inputs, "dependencies": dependencies,
        "context_budget_bytes": budget,
        "result_protocol": "Write schema_version/project_id/task_id/attempt_id/task_revision/task_brief_digest/authority_epoch/outcome=OUTPUT_READY/outputs to COCO_RESULT_PATH. Read referenced inputs through deliveryctl object.get; self_checks remain claims."}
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
    budget = project["policy"].get("context_budget_bytes", 65536)
    require(type(budget) is int and budget > 0, "INPUT_INVALID", "context_budget_bytes must be positive")
    require(len(canonical(brief).encode()) <= budget, "CONTEXT_BUDGET_EXCEEDED", "Recovery envelope exceeds the context budget")
    for task in tasks:
        item = {key: task[key] for key in ("task_id", "role", "state", "goal", "task_revision")}
        item["output_ref"] = task.get("verified_output_ref")
        brief["tasks"].append(item)
        brief["omitted_tasks"] -= 1
        if len(canonical(brief).encode()) > budget:
            brief["tasks"].pop()
            brief["omitted_tasks"] += 1
            break
    return brief
