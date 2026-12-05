"""Scoped plan changes and Test-first user feedback, inside Controller transactions."""

import json

from . import stages
from .context import dependency_satisfied
from .errors import DeliveryError, require
from .storage import canonical, digest


_TASK_FIELDS = frozenset({
    "schema_version", "project_id", "task_id", "role", "kind", "goal", "inputs", "owned_paths", "protected_inputs",
    "dependencies", "effective_specs_digest", "spec_entry_refs", "issue_ref", "target_branch",
    "acceptance_criteria", "completion_policy", "required_capabilities", "resource_policy", "budget",
    "outputs", "verification_set_id", "max_attempts", "max_execution_wall_seconds",
    "feedback_id", "regression_ref", "regression_case_refs",
    "deliver_to", "accepts_local_dependencies", "minimum_dependency_tier",
})
_FEEDBACK_CATEGORIES = {"defect", "new_requirement", "oracle_error", "packaging", "question"}


def task_inputs(task):
    require(isinstance(task, dict) and not task.keys() - _TASK_FIELDS, "INPUT_INVALID",
            "Task input contains fields reserved for Controller state or unsupported fields")
    return task


def oracle_input_digest(task):
    # Preparing a worktree can advance task_revision without changing Oracle inputs.
    return digest({key: value for key, value in task.items()
                   if key in _TASK_FIELDS or key in {"baseline_ref", "previous_task_ref"}})


def _text(payload, field):
    value = payload.get(field)
    require(isinstance(value, str) and value.strip(), "INPUT_INVALID", f"{field} is required")
    return value


def _ids(payload, field):
    values = payload.get(field, [])
    require(isinstance(values, list) and all(isinstance(v, str) and v.strip() for v in values)
            and len(set(values)) == len(values), "INPUT_INVALID", f"{field} must contain distinct IDs")
    return sorted(values)


def dependent_tasks(tasks, changed):
    affected = set(changed)
    while True:
        children = {task["task_id"] for task in tasks if affected.intersection(task["dependencies"])}
        if children <= affected:
            return affected
        affected.update(children)


def _plan(core, scope, project, proposed):
    current = {task["task_id"]: task for task in core.store.find(scope, "task")}
    edits = proposed["edits"]
    retire = {key for key, edit in edits.items() if edit.get("retire")}
    additions = proposed["new_tasks"]
    require(not additions.keys() & current.keys(), "STATE_CONFLICT", "New task ID already exists")
    for key, edit in edits.items():
        old = current.get(key)
        require(old and old["state"] != "SUPERSEDED" and old["task_revision"] == edit["expected_task_revision"],
                "STATE_CONFLICT", f"Task input changed or is retired: {key}")

    affected = dependent_tasks([task for task in current.values() if task["state"] != "SUPERSEDED"], edits)

    revised = {}
    specs = proposed["snapshots"]
    if specs:
        core.verify_baseline_inputs(scope, project, proposed["target_baseline_ref"], specs)
    available = set(specs) if specs else set(project["approved_spec_digests"])
    default = next(iter(specs)) if specs else project["effective_specs_digest"]
    for key in sorted(affected - retire):
        old = current[key]
        inputs = {k: v for k, v in old.items() if k in _TASK_FIELDS}
        inputs.update(edits.get(key, {}).get("patch", {}))
        if "effective_specs_digest" not in edits.get(key, {}).get("patch", {}) and (
            specs or inputs.get("effective_specs_digest") not in available
        ):
            inputs["effective_specs_digest"] = default
        revised[key] = inputs
    revised.update(additions)
    for task in revised.values():
        require(task.get("effective_specs_digest", default) in available, "EVIDENCE_STALE",
                "Task requires a specification snapshot approved for the target baseline")
    retained = [task for key, task in current.items() if key not in affected and task["state"] != "SUPERSEDED"]
    core.validate_plan_tasks(project, [*retained, *revised.values()])
    return current, affected, retire, revised


def _feedback_regression(core, scope, proposed):
    feedback = core.store.get(scope, "feedback", proposed["feedback_id"])
    category = feedback["category"]
    require(category != "question", "INPUT_INVALID", "A question cannot queue implementation")
    if category == "new_requirement":
        snapshots = proposed["snapshots"]
        require(snapshots, "DEPENDENCY_UNSATISFIED", "New behavior needs an approved specification snapshot")
        for task in proposed["new_tasks"].values():
            if task["kind"] == "change":
                effective = task.get("effective_specs_digest", next(iter(snapshots)))
                snapshot = json.loads(core.store.object_get(scope, snapshots[effective]))
                require(snapshot.get("approved_change_set_refs"), "DEPENDENCY_UNSATISFIED",
                        "New behavior needs an approved specification change in its snapshot")
        return
    task = core.task(scope, feedback["test_task_id"])
    require(task["state"] == "DONE" and task["role"] == "test", "DEPENDENCY_UNSATISFIED",
            "Complete the independent Test feedback task before scheduling repair")
    output = json.loads(core.store.object_get(scope, task["verified_output_ref"]))
    outputs = {item["ref"] for item in output["outputs"] if item["kind"] == "object"}
    ref = proposed.get("regression_ref")
    require(ref in outputs, "DEPENDENCY_UNSATISFIED", "Test must deliver the reviewed regression object")
    evidence = json.loads(core.store.object_get(scope, ref))
    require(isinstance(evidence, dict) and evidence.get("feedback_id") == proposed["feedback_id"]
            and evidence.get("candidate_digest") == feedback["candidate_digest"]
            and evidence.get("requirement_ids") == feedback["requirement_ids"]
            and evidence.get("case_ref") in outputs, "EVIDENCE_STALE",
            "Regression scope or Test-authored case does not match the feedback")
    core.store.object_get(scope, evidence["case_ref"])
    if evidence.get("old_outcome") == "FAIL":
        require(evidence.get("old_evidence_ref") in outputs, "DEPENDENCY_UNSATISFIED",
                "Observed old failure requires Test-authored evidence")
        core.store.object_get(scope, evidence["old_evidence_ref"])
    else:
        require(evidence.get("old_outcome") == "NOT_RUN"
                and isinstance(evidence.get("missing_condition"), str) and evidence["missing_condition"].strip(),
                "DEPENDENCY_UNSATISFIED", "Record the missing condition and a reviewed manual case")


def require_feedback_repair(core, scope, task):
    feedback = core.store.get(scope, "feedback", task["feedback_id"])
    require(feedback.get("state") == "REPAIR_PLANNED", "DEPENDENCY_UNSATISFIED",
            "Feedback requires an approved Test-first repair plan")
    proposal = core.store.get(scope, "change", feedback["repair_change_id"])
    require(proposal["state"] == "APPLIED" and task["task_id"] in proposal["new_tasks"],
            "EVIDENCE_STALE", "Task is outside the approved feedback repair plan")


def propose_change(core, scope, p, caller):
    project = core.project(scope)
    require(project["state"] in {"BASELINED", "EXECUTING"}, "STATE_CONFLICT", "No committed project baseline to revise")
    rev_fields = ("expected_plan_revision", "expected_baseline_revision")
    missing_revs = [field for field in rev_fields if field not in p]
    if missing_revs:
        first = missing_revs[0]
        raise DeliveryError("INPUT_INVALID", f"Supply the missing required field: /{first}", details={
            "field_path": f"/{first}", "missing_fields": missing_revs, "type_errors": [],
            "recoverable_action": "Read project.status for current plan_revision and baseline_revision and supply "
                                  "both expected_plan_revision and expected_baseline_revision.",
        })
    for field in rev_fields:
        if type(p[field]) is not int:
            actual_type = "boolean" if isinstance(p[field], bool) else type(p[field]).__name__
            raise DeliveryError("INPUT_INVALID", f"{field} must be an integer", details={
                "field_path": f"/{field}", "missing_fields": [],
                "type_errors": [{"field_path": f"/{field}", "expected_type": "integer", "actual_type": actual_type}],
            })
    if (p["expected_plan_revision"] != project["plan_revision"]
            or p["expected_baseline_revision"] != project["baseline_revision"]):
        raise DeliveryError("STATE_CONFLICT", "Plan or baseline changed", details={
            "expected_plan_revision": p["expected_plan_revision"], "actual_plan_revision": project["plan_revision"],
            "expected_baseline_revision": p["expected_baseline_revision"],
            "actual_baseline_revision": project["baseline_revision"],
            "recoverable_action": "Read project.status and retry change.propose with the current plan_revision "
                                  "and baseline_revision.",
        })
    key = _text(p, "change_id")
    raw_message_ref = core.store.object_put(scope, _text(p, "raw_message"))
    edits = {}
    additions = {}
    if not isinstance(p.get("edits", []), list):
        raise DeliveryError("INPUT_INVALID", "edits must be a list", details={
            "field_path": "/edits", "recoverable_action": "Supply edits as a JSON array of edit objects.",
        })
    if not isinstance(p.get("new_tasks", []), list):
        raise DeliveryError("INPUT_INVALID", "new_tasks must be a list", details={
            "field_path": "/new_tasks", "recoverable_action": "Supply new_tasks as a JSON array of task objects.",
        })
    _EDIT_ALLOWED_KEYS = frozenset({"task_id", "expected_task_revision", "patch", "retire"})
    for idx, edit in enumerate(p.get("edits", [])):
        def invalid_edit(message, suffix, action):
            raise DeliveryError("INPUT_INVALID", message, details={
                "field_path": f"/edits/{idx}{suffix}", "recoverable_action": action,
            })

        if not isinstance(edit, dict):
            invalid_edit("An edit must be an object", "",
                         "Each entry in edits must be an object with task_id, expected_task_revision, and either patch or retire: true.")
        extra_keys = sorted(edit.keys() - _EDIT_ALLOWED_KEYS)
        if extra_keys:
            invalid_edit(
                f"Unsupported fields in edit: {', '.join(extra_keys)}",
                f"/{extra_keys[0]}",
                "Use only task_id, expected_task_revision, and either patch (object) or retire (boolean) inside each edit.",
            )
        task_id = edit.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            invalid_edit("task_id is required", "/task_id", "Supply a nonempty task_id from task.get or project.status.")
        if task_id in edits:
            invalid_edit("Duplicate task_id in edits", "/task_id", "Include each task_id at most once in edits.")
        revision = edit.get("expected_task_revision")
        if type(revision) is not int or revision <= 0:
            invalid_edit("Each edit must pin a distinct task input revision", "/expected_task_revision",
                         "Read task.get or project.status for the task's current task_revision and supply a positive integer expected_task_revision.")
        retire = edit.get("retire", False)
        if type(retire) is not bool:
            invalid_edit("Retire must be a boolean", "/retire",
                         "Set retire to true (without patch) or false/omitted (with a nonempty patch object).")
        patch = edit.get("patch", {})
        if not isinstance(patch, dict) or patch.keys() - _TASK_FIELDS or "task_id" in patch:
            invalid_edit("Task patch contains unsupported or reserved fields", "/patch",
                         "Supply a patch object containing only editable task fields, without task_id or Controller state fields.")
        if (retire and "patch" in edit) or (not retire and not patch):
            invalid_edit("Specify a task patch or retirement", "",
                         "Specify either a nonempty patch object (without retire: true) or retire: true (without patch).")
        edits[task_id] = {"expected_task_revision": revision, "patch": patch, "retire": retire}
    for supplied in p.get("new_tasks", []):
        task = task_inputs(supplied)
        task_id = _text(task, "task_id")
        require(task_id not in additions and task_id not in edits, "INPUT_INVALID", "Duplicate task change")
        additions[task_id] = task
    require(edits or additions, "INPUT_INVALID", "Select the affected tasks or additions")
    snapshots = {}
    baseline_ref = None
    if p.get("baseline") is not None or p.get("snapshot_job_ids") is not None:
        require(isinstance(p.get("baseline"), dict) and p["baseline"], "INPUT_INVALID", "A new baseline object is required")
        snapshots = dict(sorted(core.snapshot_jobs(scope, project, p.get("snapshot_job_ids")).items()))
        baseline_ref = core.store.object_put(scope, canonical(p["baseline"]))
        require(baseline_ref != project["baseline_ref"], "STATE_CONFLICT", "The proposed baseline has the current content")
    proposed = {
        "change_id": key, "project_id": scope, "epoch": project["epoch"],
        "baseline_ref": project["baseline_ref"], "target_baseline_ref": baseline_ref,
        "profile_revision": project["spec_profile"]["profile_revision"], "snapshots": snapshots,
        "raw_message_ref": raw_message_ref, "actor_id": _text(p, "actor_id"),
        "edits": edits, "new_tasks": additions,
    }
    if p.get("feedback_id"):
        proposed.update(feedback_id=_text(p, "feedback_id"), regression_ref=p.get("regression_ref"))
        feedback = core.store.get(scope, "feedback", proposed["feedback_id"])
        repair = [task for task in additions.values() if task.get("kind") == "change"]
        require(repair and all(task.get("feedback_id") in (None, proposed["feedback_id"]) for task in repair),
                "INPUT_INVALID", "Feedback repair requires a new change task bound to the feedback")
        require(not feedback.get("repair_change_id"), "STATE_CONFLICT", "Feedback already has an approved repair")
        required_role = {"defect": "develop", "packaging": "integrate"}.get(feedback["category"])
        if required_role:
            require(all(task.get("role") == required_role for task in repair), "INPUT_INVALID",
                    f"Feedback repair requires the {required_role} role")
        for task in repair:
            task["feedback_id"] = proposed["feedback_id"]
            if feedback.get("test_task_id"):
                dependencies = task.get("dependencies")
                require(isinstance(dependencies, list), "INPUT_INVALID", "Task dependencies are required")
                task["dependencies"] = list(dict.fromkeys([*dependencies, feedback["test_task_id"]]))
                task["regression_ref"] = proposed["regression_ref"]
    else:
        require(not any(task.get("feedback_id") for task in additions.values()), "INPUT_INVALID",
                "Feedback work must be proposed with an explicit feedback reference")
    current, affected, _, _ = _plan(core, scope, project, proposed)
    proposed["affected_task_revisions"] = {key: current[key]["task_revision"] for key in sorted(affected)}
    return core.store.put(scope, "change", key, {**proposed, "proposal_digest": digest(proposed),
        "state": "PROPOSED", "recorded_by": caller.identity}, None)


def approval_binding(core, scope, p):
    proposal = core.store.get(scope, "change", _text(p, "change_id"))
    affected = sorted(proposal["affected_task_revisions"].keys() | proposal["new_tasks"].keys())
    require(proposal["state"] == "PROPOSED" and p.get("proposal_digest") == proposal["proposal_digest"]
            and _ids(p, "task_ids") == affected, "EVIDENCE_STALE",
            "Decision must cover the exact proposal and affected task scope")
    return {"change_id": proposal["change_id"], "proposal_digest": proposal["proposal_digest"], "task_ids": affected}


def apply_change(core, scope, p, caller):
    proposal = core.store.get(scope, "change", _text(p, "change_id"))
    core.current(proposal, p)
    decision = core.store.get(scope, "decision", _text(p, "decision_ref"))
    affected_ids = sorted(proposal["affected_task_revisions"].keys() | proposal["new_tasks"].keys())
    require(decision.get("kind") == "change_plan" and decision.get("change_id") == proposal["change_id"]
            and decision.get("proposal_digest") == proposal["proposal_digest"] and decision.get("task_ids") == affected_ids,
            "EVIDENCE_STALE", "Decision does not approve this exact change scope")
    require(proposal.get("decision_ref", decision["decision_id"]) == decision["decision_id"],
            "STATE_CONFLICT", "The change already uses another decision")
    core.store.object_get(scope, decision["source_ref"])
    if proposal["state"] == "APPLIED":
        return proposal
    require(proposal["state"] in {"PROPOSED", "WAITING_ATTEMPTS"}, "STATE_CONFLICT", "Change is stale")
    project = core.project(scope)
    try:
        require(project["baseline_ref"] == proposal["baseline_ref"] and project["epoch"] == proposal["epoch"]
                and project["spec_profile"]["profile_revision"] == proposal["profile_revision"],
                "EVIDENCE_STALE", "Approved change no longer matches the project baseline or authority")
        current, affected, retire, revised = _plan(core, scope, project, proposal)
        require({key: current[key]["task_revision"] for key in affected} == proposal["affected_task_revisions"],
                "STATE_CONFLICT", "Affected task revisions changed; review the impact again")
        require(all(current[key].get("pending_change_id", proposal["change_id"]) == proposal["change_id"] for key in affected),
                "STATE_CONFLICT", "Another approved change already owns an affected task")
        if proposal.get("feedback_id"):
            _feedback_regression(core, scope, proposal)
            feedback = core.store.get(scope, "feedback", proposal["feedback_id"])
            require(not feedback.get("repair_change_id"), "STATE_CONFLICT", "Feedback already has an approved repair")
    except DeliveryError as exc:
        if proposal["state"] != "WAITING_ATTEMPTS":
            raise
        for task in core.store.find(scope, "task"):
            if task.get("pending_change_id") == proposal["change_id"]:
                task.pop("pending_change_id")
                core.save(scope, "task", task["task_id"], task)
        proposal.update(state="STALE", blocking_reason=exc.as_dict())
        return core.save(scope, "change", proposal["change_id"], proposal)

    waiting = []
    for attempt in core.store.find(scope, "attempt"):
        if attempt["task_id"] not in affected or not stages.attempt_open(attempt):
            continue
        if not attempt.get("cancel_requested"):
            attempt = core.subagent_cancel(scope, {"attempt_id": attempt["attempt_id"],
                "expected_revision": attempt["revision"]}, caller)
        if not attempt.get("terminal_confirmed"):
            waiting.append(attempt["attempt_id"])
    if waiting:
        for key in affected:
            task = core.task(scope, key)
            if not task.get("pending_change_id"):
                task["pending_change_id"] = proposal["change_id"]
                core.save(scope, "task", key, task)
        proposal.update(state="WAITING_ATTEMPTS", waiting_attempt_ids=sorted(waiting), decision_ref=decision["decision_id"])
        return core.save(scope, "change", proposal["change_id"], proposal)

    if proposal["target_baseline_ref"]:
        core.register_baseline(scope, project, proposal["target_baseline_ref"], proposal["snapshots"], {
            "raw_message_ref": decision["source_ref"], "actor_id": decision["actor_id"],
            "recorded_by": decision["recorded_by"], "authentication_source": decision["authentication_source"],
            "decision_ref": decision["decision_id"],
        })
    revision_map = {}
    for key in sorted(revised.keys() | retire):
        previous = core.task(scope, key) if key in affected else None
        task = revised[key] if key not in retire else {k: v for k, v in previous.items() if k in _TASK_FIELDS}
        target = project
        if key in retire:
            from .context import task_profile
            target = {**project, "baseline_ref": previous["baseline_ref"],
                      "spec_profile": task_profile(core.store, project, previous)}
        if previous:
            previous.pop("pending_change_id", None)
        frozen = core.freeze_task(scope, target, task, input_revision=previous["task_revision"] + 1 if previous else 1,
                                  completed={dep for dep in task["dependencies"] if dep in current and dep not in affected
                                             and dependency_satisfied(current[dep], task)},
                                  previous=previous, state="SUPERSEDED" if key in retire else None)
        core.store.put(scope, "task", key, frozen, previous["revision"] if previous else None)
        revision_map[key] = frozen["task_revision"]
    if proposal.get("feedback_id"):
        feedback.update(repair_change_id=proposal["change_id"], state="REPAIR_PLANNED")
        core.save(scope, "feedback", proposal["feedback_id"], feedback)
    project["plan_revision"] += 1
    core.save(scope, "project", scope, project)
    proposal.update(state="APPLIED", waiting_attempt_ids=[], decision_ref=decision["decision_id"],
                    resulting_task_revisions=revision_map, plan_revision=project["plan_revision"])
    return core.save(scope, "change", proposal["change_id"], proposal)


def record_feedback(core, scope, p, caller):
    project = core.project(scope)
    require(p.get("expected_plan_revision") == project["plan_revision"], "STATE_CONFLICT", "Plan changed")
    key = _text(p, "feedback_id")
    category = p.get("category")
    require(isinstance(category, str) and category in _FEEDBACK_CATEGORIES, "INPUT_INVALID",
            "Classify feedback before recording it")
    candidate = core.store.get(scope, "candidate", _text(p, "candidate_id"))
    require(candidate.get("project_id") == scope and candidate.get("candidate_digest") == _text(p, "candidate_digest"),
            "EVIDENCE_STALE", "Feedback must identify the frozen candidate manifest")
    requirements = _ids(p, "requirement_ids")
    task_ids = _ids(p, "related_task_ids")
    for task_id in task_ids:
        core.task(scope, task_id)
    feedback = {
        "feedback_id": key, "category": category, "candidate_id": candidate["candidate_id"],
        "candidate_digest": candidate["candidate_digest"], "requirement_ids": requirements,
        "related_task_ids": task_ids, "raw_message_ref": core.store.object_put(scope, _text(p, "raw_message")),
        "actor_id": _text(p, "actor_id"), "recorded_by": caller.identity, "state": "RECORDED",
    }
    if category != "question":
        require(requirements, "INPUT_INVALID", "Actionable feedback needs linked requirements")
        feedback.update(environment=_text(p, "environment"), observable_behavior=_text(p, "observable_behavior"))
    if category == "new_requirement":
        feedback["state"] = "NEEDS_SPEC_APPROVAL"
    elif category != "question":
        require(task_ids, "INPUT_INVALID", "Link actionable feedback to the affected task")
        test_task = f"feedback:{key}:test"
        task = {"task_id": test_task, "role": "test", "kind": "analysis", "goal": "Freeze the feedback regression case",
                "owned_paths": [], "dependencies": [], "feedback_id": key,
                "inputs": {"candidate_id": candidate["candidate_id"], "candidate_digest": candidate["candidate_digest"]}}
        others = [item for item in core.store.find(scope, "task") if item["state"] != "SUPERSEDED"]
        core.validate_plan_tasks(project, [*others, task])
        core.store.put(scope, "task", test_task, core.freeze_task(scope, project, task), None)
        feedback.update(test_task_id=test_task, state="AWAITING_TEST")
        project["plan_revision"] += 1
        core.save(scope, "project", scope, project)
    return core.store.put(scope, "feedback", key, feedback, None)
