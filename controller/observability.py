"""Correlate local operation summaries without retaining raw request bodies."""

from contextvars import ContextVar
import json
import sqlite3
import sys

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
    if isinstance(error, (KeyError, TypeError)):
        message = "Invalid request fields"
    else:
        message = redact_text(error, request_secrets.get())[:1000]
    return {"code": getattr(error, "code", default_code), "message": message, **fields}


def operation_log(event, fields, **summary):
    print(json.dumps({"event": event, **fields, **summary}, ensure_ascii=False), file=sys.stderr, flush=True)
