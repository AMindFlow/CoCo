"""Durable job intents; external work is never performed in a DB transaction."""
import asyncio
import json
import uuid

from .errors import require
from .planned_handoff import assert_authority
from .storage import canonical, digest


class Jobs:
    def __init__(self, controller):
        self.core = controller
        self.running = set()
        # In-process jobs cannot be presumed finished after an authority restart.
        for scope, job in self.core.store.all("job"):
            if job["status"] == "RUNNING":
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
            store.put(scope, "job", job_id, {"job_id": job_id, "command": command, "status": "RUNNING"}, None)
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

    async def perform(self, scope, job_id, work):
        try:
            result = await asyncio.to_thread(work)
            status, value = "SUCCEEDED", {"result": result}
        except (ValueError, OSError) as exc:
            # A failed response to a mutating job can follow a successful filesystem
            # or remote side effect. Preserve uncertainty and reconcile, never replay.
            status, value = "UNKNOWN", {"error": {"code": getattr(exc, "code", "JOB_OUTCOME_UNKNOWN"), "message": str(exc)}}
        store = self.core.store
        store.db.execute("BEGIN IMMEDIATE")
        try:
            job = store.get(scope, "job", job_id)
            store.put(scope, "job", job_id, {**job, "status": status, **value}, job["revision"])
            store.db.execute("UPDATE outbox SET status=? WHERE id=?", ("CONFIRMED" if status == "SUCCEEDED" else "UNKNOWN", job_id))
            store.event(scope, "job.completed", {"job_id": job_id, "status": status})
            store.db.execute("COMMIT")
        except BaseException:
            store.db.execute("ROLLBACK")
            raise
