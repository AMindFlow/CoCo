"""Correlate local operation summaries without retaining raw request bodies."""

from contextvars import ContextVar
import json
import sqlite3
import sys

from .command_contracts import SENSITIVE_FIELD_NAMES
from .errors import DeliveryError
from .runner import redact_text


request_secrets = ContextVar("request_secrets", default=())


def identifier(value):
    if isinstance(value, str) and len(value) <= 200 and value.isprintable():
        return value if redact_text(value, request_secrets.get()) == value else None
    return None


def correlation(scope, payload, *, record=None, store=None, operation_id=None, task_override=None):
    record = record if isinstance(record, dict) else {}
    task = task_override if task_override is not None else record.get("task_id") or payload.get("task_id")
    attempt = record.get("attempt_id") or payload.get("attempt_id")
    if not task and isinstance(attempt, str) and scope and store is not None:
        try:
            task = store.get(scope, "attempt", attempt)["task_id"]
        except DeliveryError as error:
            if error.code != "NOT_FOUND":
                raise
        except sqlite3.Error:
            # Failure summaries must survive an unavailable state store.
            pass
    operation = (record.get("operation_id") or record.get("job_id") or payload.get("operation_id")
                 or payload.get("job_id") or attempt or payload.get("request_id"))
    return {"project_id": identifier(scope), "task_id": identifier(task),
            "operation_id": identifier(operation) or operation_id}


def public_error(error, fields, *, default_code="INPUT_INVALID"):
    def sanitize(value):
        if isinstance(value, dict):
            return {key: "[REDACTED]" if str(key).lower().replace("-", "_") in SENSITIVE_FIELD_NAMES
                    else sanitize(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [sanitize(item) for item in value]
        if isinstance(value, str):
            return redact_text(value, request_secrets.get())
        return value

    if not isinstance(error, DeliveryError) and isinstance(error, KeyError):
        name = error.args[0] if error.args else "payload"
        message = f"Missing required field: {identifier(name) or 'payload'}"
    elif not isinstance(error, DeliveryError) and isinstance(error, TypeError):
        message = "Request field has an unsupported type"
    else:
        message = redact_text(error, request_secrets.get())[:1000]
    return {**sanitize(getattr(error, "details", {})),
            "code": getattr(error, "code", default_code), "message": message, **fields}


def operation_log(event, fields, **summary):
    print(json.dumps({"event": event, **fields, **summary}, ensure_ascii=False), file=sys.stderr, flush=True)
