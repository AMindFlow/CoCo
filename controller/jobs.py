"""Durable job intents; external work is never performed in a DB transaction."""
import asyncio
import json
import uuid

from .errors import require
from .planned_handoff import assert_authority
from .storage import canonical, digest


BRANCH_COMMANDS = {"branch.push", "branch.push.reconcile"}


class Jobs:
    def __init__(self, controller):
        self.core = controller
        self.running = set()
        # In-process jobs cannot be presumed finished after an authority restart.
        for scope, job in self.core.store.all("job"):
            if job["status"] == "RUNNING":
                if job["command"] == "branch.push.reconcile":
                    # An interrupted observation leaves the original push as the
                    # only outstanding external write.
                    self.core.store.db.execute("BEGIN IMMEDIATE")
                    try:
                        self.finish(scope, job, "FAILED", {"error": {"code": "OBSERVATION_INTERRUPTED",
                            "message": "Run a new explicit reconciliation request"}})
                        self.core.store.db.execute("COMMIT")
                    except BaseException:
                        self.core.store.db.execute("ROLLBACK")
                        raise
                else:
                    job["status"] = "UNKNOWN"
                    self.core.store.put(scope, "job", job["job_id"], job, job["revision"])

    def submit(self, command, payload, caller, work):
        scope, request_id = payload["scope_id"], payload["request_id"]
        fingerprint = digest({"command": command, "payload": payload})
        store = self.core.store
        store.db.execute("BEGIN IMMEDIATE")
        try:
            old = store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?", (caller.identity, request_id)).fetchone()
            if old:
                require(old["digest"] == fingerprint, "STATE_CONFLICT", "Request ID reused with different job input")
                store.db.execute("COMMIT")
                return json.loads(old["response"])
            if scope != "authority" and command != "handoff.export":
                assert_authority(self.core.project(scope))
            job_id = str(uuid.uuid4())
            job = {"job_id": job_id, "command": command, "status": "RUNNING"}
            if command in BRANCH_COMMANDS:
                job.update(caller_identity=caller.identity, request_id=request_id, task_id=payload["task_id"])
            if command == "branch.push.reconcile":
                original = self.original_push(scope, payload, caller)
                require(original["status"] != "RUNNING", "STATE_CONFLICT", "Original branch push is still running")
                job["original_job_id"] = original["job_id"]
            store.put(scope, "job", job_id, job, None)
            store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (job_id, scope, command, "PREPARED", canonical(payload)))
            seq = store.event(scope, "job.prepared", {"job_id": job_id})
            response = {"accepted": True, "job_id": job_id, "events_cursor": seq}
            store.db.execute("INSERT INTO commands VALUES(?,?,?,?)", (caller.identity, request_id, fingerprint, canonical(response)))
            store.db.execute("COMMIT")
        except BaseException:
            if store.db.in_transaction:
                store.db.execute("ROLLBACK")
            raise
        future = asyncio.create_task(self.perform(scope, job_id, work))
        self.running.add(future)
        future.add_done_callback(self.running.discard)
        return response

    def original_push(self, scope, payload, caller):
        origin = payload.get("original_request_id")
        require(isinstance(origin, str) and bool(origin.strip()), "INPUT_INVALID", "original_request_id is required")
        coordinator = caller.role in {"operator", "leader"} and not caller.delegated
        matches = [job for job in self.core.store.find(scope, "job") if job["command"] == "branch.push"
                   and job.get("task_id") == payload["task_id"] and job.get("request_id") == origin
                   and (coordinator or job.get("caller_identity") == caller.identity)]
        require(matches, "NOT_FOUND", "No original branch push for this task and caller")
        require(len(matches) == 1, "STATE_CONFLICT", "Original branch push request is ambiguous")
        return matches[0]

    async def perform(self, scope, job_id, work):
        error = None
        try:
            result = await asyncio.to_thread(work)
            status, value = "SUCCEEDED", {"result": result}
        except (ValueError, OSError) as exc:
            # A failed response to a mutating job can follow a successful filesystem
            # or remote side effect. Preserve uncertainty and reconcile, never replay.
            error = getattr(exc, "details", {})
            status, value = "UNKNOWN", {"error": {"code": getattr(exc, "code", "JOB_OUTCOME_UNKNOWN"), "message": str(exc)}}
        store = self.core.store
        store.db.execute("BEGIN IMMEDIATE")
        try:
            job = store.get(scope, "job", job_id)
            if error is not None and (job["command"] == "branch.push.reconcile"
                    or job["command"] == "branch.push" and error.get("operation_status") == "REJECTED"):
                status = "FAILED"
            if job["command"] == "branch.push.reconcile":
                original = store.get(scope, "job", job["original_job_id"])
                evidence = value["result"]["result"] if status == "SUCCEEDED" else error
                confirmed_origin = (evidence.get("original_caller_identity") == original["caller_identity"]
                                    and evidence.get("original_request_id") == original["request_id"])
                if status == "SUCCEEDED" and not confirmed_origin:
                    status, value = "FAILED", {"error": {"code": "STATE_CONFLICT",
                        "message": "Reconciliation did not identify the original branch push"}}
                rejected = status == "FAILED" and ((confirmed_origin and evidence.get("operation_status") == "REJECTED")
                            or value["error"]["code"] == "BRANCH_PUSH_NOT_DISPATCHED")
                if original["status"] == "UNKNOWN" and (status == "SUCCEEDED" and confirmed_origin or rejected):
                    self.finish(scope, original, status, value)
            self.finish(scope, job, status, value)
            store.db.execute("COMMIT")
        except BaseException:
            store.db.execute("ROLLBACK")
            raise

    def finish(self, scope, job, status, value):
        store = self.core.store
        job_id = job["job_id"]
        job.pop("error", None)
        job.pop("result", None)
        store.put(scope, "job", job_id, {**job, "status": status, **value}, job["revision"])
        outbox_status = {"SUCCEEDED": "CONFIRMED", "FAILED": "REJECTED", "UNKNOWN": "UNKNOWN"}[status]
        store.db.execute("UPDATE outbox SET status=? WHERE id=?", (outbox_status, job_id))
        store.event(scope, "job.completed", {"job_id": job_id, "status": status})
