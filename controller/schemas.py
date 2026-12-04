"""Validation at public JSON trust boundaries."""
from math import isclose, isfinite
from sys import float_info

from jsonschema import Draft202012Validator

from .errors import DeliveryError, require


DEFAULT_CLI_WALL_SECONDS = 5400

TASK = {
    "type": "object",
    "required": ["task_id", "role", "kind", "goal", "owned_paths", "dependencies"],
    "properties": {
        "task_id": {"type": "string", "minLength": 1},
        "role": {"enum": ["leader", "test", "develop", "integrate"]},
        "kind": {"enum": ["analysis", "document", "change", "verification", "release-operation"]},
        "goal": {"type": "string", "minLength": 1},
        "owned_paths": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
        "dependencies": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
        "deliver_to": {"enum": ["local", "pr", "release"]},
        "accepts_local_dependencies": {"type": "boolean"},
        "minimum_dependency_tier": {"enum": ["local", "remote"]},
        "effective_specs_digest": {"type": "string", "minLength": 1},
        "max_attempts": {"type": "integer", "minimum": 1},
        "max_execution_wall_seconds": {"type": "number", "exclusiveMinimum": 0},
        "budget": {"type": "object", "properties": {
            "max_attempts": {"type": "integer", "minimum": 1},
            "max_execution_wall_minutes": {"type": "number", "exclusiveMinimum": 0},
        }},
    },
}
RESULT = Draft202012Validator({
    "type": "object", "required": ["schema_version", "project_id", "task_id", "attempt_id", "task_revision",
        "task_brief_digest", "authority_epoch", "outcome", "outputs"],
    "properties": {
        "schema_version": {"const": 1}, "outcome": {"const": "OUTPUT_READY"},
        **{field: {"type": "string", "minLength": 1} for field in ("project_id", "task_id", "attempt_id", "task_brief_digest")},
        "task_revision": {"type": "integer", "minimum": 1}, "authority_epoch": {"type": "integer", "minimum": 1},
        "outputs": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["kind", "ref"],
            "properties": {"kind": {"type": "string"}, "ref": {"type": "string", "minLength": 1}}}},
    },
})


def _task_budget(task):
    budget = task.get("budget", {})
    require(isinstance(budget, dict), "INPUT_INVALID", "Task budget must be an object")
    return budget


def task_attempt_limit(task):
    """Return the optional attempt cap for the current task input revision."""
    configured = [source["max_attempts"] for source in (task, _task_budget(task)) if "max_attempts" in source]
    require(all(type(value) is int and value > 0 for value in configured), "INPUT_INVALID",
            "Task attempt budget must be a positive integer")
    require(len(set(configured)) <= 1, "INPUT_INVALID", "Task attempt budget aliases must agree")
    return configured[0] if configured else None


def execution_wall_limit(task):
    """Resolve the explicit attempt budget, keeping the supported unit aliases equal."""
    budget = _task_budget(task)
    configured = []
    for data, key, scale in ((task, "max_execution_wall_seconds", 1), (budget, "max_execution_wall_minutes", 60)):
        if key in data:
            value = data[key]
            require(type(value) in {int, float} and 0 < value <= float_info.max / scale,
                    "INPUT_INVALID", "Execution wall-time budget must be a finite positive number")
            seconds = float(value) * scale
            require(isfinite(seconds), "INPUT_INVALID", "Execution wall-time budget must be a finite positive number")
            configured.append(seconds)
    require(len(configured) < 2 or isclose(*configured, rel_tol=1e-12), "INPUT_INVALID",
            "Execution wall-time budget in seconds and minutes must agree")
    return configured[0] if configured else None


def validate_task(task):
    error = next(Draft202012Validator(TASK).iter_errors(task), None)
    if error:
        raise DeliveryError("INPUT_INVALID", error.message, details={"path": list(error.path)})
    task_attempt_limit(task)
    execution_wall_limit(task)
