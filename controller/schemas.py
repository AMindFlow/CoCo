"""Validation at public JSON trust boundaries."""
from jsonschema import Draft202012Validator

from .errors import DeliveryError

TASK = {
    "type": "object",
    "required": ["task_id", "role", "kind", "goal", "owned_paths", "dependencies", "effective_specs_digest"],
    "properties": {
        "task_id": {"type": "string", "minLength": 1},
        "role": {"enum": ["leader", "test", "develop", "integrate"]},
        "kind": {"enum": ["analysis", "document", "change", "verification", "release-operation"]},
        "goal": {"type": "string", "minLength": 1},
        "owned_paths": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
        "dependencies": {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True},
        "effective_specs_digest": {"type": "string", "minLength": 1},
        "max_attempts": {"type": "integer", "minimum": 1},
        "max_execution_wall_seconds": {"type": "number", "exclusiveMinimum": 0},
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


def validate_task(task):
    error = next(Draft202012Validator(TASK).iter_errors(task), None)
    if error:
        raise DeliveryError("INPUT_INVALID", error.message, details={"path": list(error.path)})
