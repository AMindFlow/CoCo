"""Durable job intents; external work is never performed in a DB transaction."""
import asyncio
import json
from time import time
import uuid

from .errors import DeliveryError, require
from .github_flow import (CANDIDATE_REVIEW_RECONCILE, CANDIDATE_REVIEW_WRITES, GITHUB_RECONCILIATIONS,
                          LOCAL_COMMIT_COMMANDS, PR_RECONCILE, _sha)
from .pr_sync import READY, READY_RECONCILE
from .observability import correlation, identifier, public_error
from .planned_handoff import assert_authority
from .release_flow import LOCAL_RELEASE_COMMIT_COMMANDS, release_operation_receipt
from .resource_probes import AUTO_PROBE, PROBE_COMMANDS, ProbeSample, adopt_probe, register_schedule, verify_binding
from .stages import CREATE as CREATE_STAGE, INITIAL_RUN_ID, RECEIPT as STAGE_RECEIPT, require_caller_run, require_current_run, run_id, worker_credential
from .storage import canonical, digest
from .workspaces import registered_checkout_digest, workspace_intent, workspace_receipt
from .verification import RETRY as VERIFICATION_RETRY, verification_operation


BRANCH_COMMANDS = {"branch.push", "branch.push.reconcile"}
PHASE_INTEGRATION_COMMANDS = {"pr.integrate", "pr.integrate.reconcile"}
TASK_WRITE_COMMANDS = BRANCH_COMMANDS | {"pr.open", PR_RECONCILE, READY, READY_RECONCILE}
_REMOTE_WRITE_IDENTITIES = {"branch.push": "task_id", "pr.integrate": "task_id", "pr.open": "task_id", "review.request": "task_id",
                            READY: "task_id", "promotion.open": "candidate_id", "promotion.apply": "candidate_id",
                            **{command: "candidate_id" for command in CANDIDATE_REVIEW_WRITES}}
_RECONCILIATIONS = {command + ".reconcile": command for command in _REMOTE_WRITE_IDENTITIES}
_QUEUE_WRITES = {"merge_queue.start", "merge_queue.advance"}
_QUEUE_RECONCILE = "merge_queue.reconcile"
_VERIFICATION_WRITES = {"verification.prepare", VERIFICATION_RETRY}
_VERIFICATION_RECONCILE = "verification.reconcile"
_WORKSPACE_PREPARE = "workspace.prepare"
_LEGACY_PREDISPATCH = {_WORKSPACE_PREPARE, "pr.open", "review.request"}
_PR_LEDGER_WRITES = {"pr.open", READY} | CANDIDATE_REVIEW_WRITES
_GIT_PUSH_DIAGNOSTIC_ERRORS = {"branch.push", "branch.push.reconcile", _VERIFICATION_RECONCILE}
_LOCAL_COMMIT_COMMANDS = LOCAL_COMMIT_COMMANDS | LOCAL_RELEASE_COMMIT_COMMANDS
_OBSERVATION_COMMANDS = {"doctor", "release.smoke.observe", "specs.validate", "specs.snapshot",
                         "verification.observe", _VERIFICATION_RECONCILE, _QUEUE_RECONCILE} | _RECONCILIATIONS.keys() | PROBE_COMMANDS


def _record_git_push_diagnostic(job, evidence):
    if diagnostic := evidence.get("git_push_diagnostic"):
        job["git_push_diagnostic"] = diagnostic
        if task_ids := evidence.get("task_ids"):
            job["task_ids"] = [identifier(task_id) for task_id in task_ids]


class Jobs:
    def __init__(self, controller):
        self.core = controller
        self.running = set()
        # In-process jobs cannot be presumed finished after an authority restart.
        for scope, job in self.core.store.all("job"):
            if job["command"] in _LEGACY_PREDISPATCH | _PR_LEDGER_WRITES and job["status"] in {"RUNNING", "UNKNOWN"}:
                store = self.core.store
                with store.db:
                    store.db.execute("BEGIN IMMEDIATE")
                    if job["command"] == _WORKSPACE_PREPARE:
                        if (receipt := self._workspace_receipt(scope, job)) is not None:
                            self.finish(scope, job, "SUCCEEDED", {"result": receipt})
                            continue
                    elif job["command"] in _PR_LEDGER_WRITES:
                        status, value = self._pr_write_outcome(scope, job, {"error": job.get("error", {})})
                        if status != "UNKNOWN":
                            self.finish(scope, job, status, value)
                            continue
                    if (job["command"] in _LEGACY_PREDISPATCH and job["status"] == "UNKNOWN"
                            and self._legacy_predispatch_rejected(scope, job)):
                        self.finish(scope, job, "FAILED", {"error": job["error"]})
                        continue
            if job["command"] == CREATE_STAGE and job["status"] in {"RUNNING", "UNKNOWN"}:
                store = self.core.store
                with store.db:
                    store.db.execute("BEGIN IMMEDIATE")
                    status, value = self._stage_outcome(scope, job, {"error": {
                        "code": "JOB_INTERRUPTED", "message": "Stage creation did not commit",
                    }})
                    self.finish(scope, job, status, value)
            elif job["command"] == "release.advance" and job["status"] in {"RUNNING", "UNKNOWN"}:
                store = self.core.store
                with store.db:
                    store.db.execute("BEGIN IMMEDIATE")
                    original_operation_id = job.get("remote_operation_id")
                    error = job.get("error", {"code": "JOB_INTERRUPTED", "message": "Check the release operation"})
                    status, value = self._release_write_outcome(scope, job, "UNKNOWN", {"error": error})
                    if status != job["status"] or original_operation_id != job.get("remote_operation_id"):
                        self.finish(scope, job, status, value)
            elif job["command"] in _VERIFICATION_WRITES and job["status"] in {"RUNNING", "UNKNOWN"}:
                store = self.core.store
                with store.db:
                    store.db.execute("BEGIN IMMEDIATE")
                    error = job.get("error", {"code": "JOB_INTERRUPTED", "message": "Observe the verification ref"})
                    before = job.copy()
                    status, value = self._verification_write_outcome(scope, job, "UNKNOWN", {"error": error})
                    if status != before["status"] or job != before:
                        self.finish(scope, job, status, value)
            elif (job["command"] in _LOCAL_COMMIT_COMMANDS | {PR_RECONCILE} | CANDIDATE_REVIEW_RECONCILE.keys()
                  and job["status"] in {"RUNNING", "UNKNOWN"}):
                store = self.core.store
                with store.db:
                    store.db.execute("BEGIN IMMEDIATE")
                    error = job.get("error", {"code": "JOB_INTERRUPTED", "message": "The local commit was interrupted"})
                    status, value = self._local_github_write_outcome(scope, job, {"error": error})
                    if status != job["status"]:
                        self.finish(scope, job, status, value)
            elif job["status"] == "RUNNING":
                if job["command"] in _OBSERVATION_COMMANDS | _QUEUE_WRITES:
                    self.core.store.db.execute("BEGIN IMMEDIATE")
                    try:
                        if job["command"] in _QUEUE_WRITES:
                            status, value = self._queue_write_outcome(scope, job, "UNKNOWN",
                                {"error": {"code": "JOB_INTERRUPTED", "message": "Check the native queue operation"}})
                        else:
                            # An interrupted observation adds no pending external write.
                            status, value = "FAILED", {"error": {"code": "OBSERVATION_INTERRUPTED",
                                "message": "Submit a new observation request"}}
                        self.finish(scope, job, status, value)
                        self.core.store.db.execute("COMMIT")
                    except BaseException:
                        self.core.store.db.execute("ROLLBACK")
                        raise
                else:
                    job["status"] = "UNKNOWN"
                    self.core.store.put(scope, "job", job["job_id"], job, job["revision"])

    def submit(self, command, payload, caller, work, *, spec_workspace_binding=None):
        scope, request_id = payload["scope_id"], payload["request_id"]
        fingerprint = digest({"command": command, "payload": payload})
        store = self.core.store
        store.db.execute("BEGIN IMMEDIATE")
        try:
            if scope != "authority" and worker_credential(caller):
                project = self.core.project(scope)
                require_caller_run(project, caller)
                require_current_run(project, payload.get("run_id"))
            old = store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?", (caller.identity, request_id)).fetchone()
            if old:
                require(old["digest"] == fingerprint, "STATE_CONFLICT", "Request ID reused with different job input")
                store.db.execute("COMMIT")
                return json.loads(old["response"])
            selected_run = None
            if scope != "authority":
                project = self.core.project(scope)
                if command != "handoff.export":
                    assert_authority(project)
                require_current_run(project, payload.get("run_id"))
                require_caller_run(project, caller)
                selected_run = run_id(project)
                if spec_workspace_binding is not None:
                    require(spec_workspace_binding == registered_checkout_digest(project), "EVIDENCE_STALE",
                            "The project checkout changed before snapshot preparation")
            if command == CREATE_STAGE:
                require(not any(job["command"] == CREATE_STAGE and job["status"] == "RUNNING"
                                for job in store.find(scope, "job")),
                        "STATE_CONFLICT", "Another stage creation job is already running")
            if command == "recover.github":
                from .recovery import require_unused_namespace
                require_unused_namespace(store, payload["target_project_id"])
            job_id = str(uuid.uuid4())
            record = {"job_id": job_id}
            if command in {"merge_queue.advance", _QUEUE_RECONCILE}:
                operation = store.get(scope, "merge_queue", payload["operation_id"])
                record["task_id"] = operation.get("task_id")
            fields = correlation(scope, payload, record=record, store=store)
            job = {"job_id": job_id, "command": command, "status": "RUNNING", **fields}
            if command in PROBE_COMMANDS:
                job["configuration_revision"] = payload["configuration_revision"]
                job["origin"] = "automatic" if command == AUTO_PROBE else "operator"
            if command == AUTO_PROBE:
                register_schedule(store, payload, job_id)
            if selected_run is not None:
                job["run_id"] = selected_run
            if spec_workspace_binding is not None:
                job["spec_workspace_binding"] = spec_workspace_binding
            if command in _QUEUE_WRITES | _VERIFICATION_WRITES:
                job.update(caller_identity=caller.identity, request_id=request_id)
            if command in {"verification.observe", _VERIFICATION_RECONCILE}:
                operation = store.get(scope, "verification_set", payload["verification_id"])
                job.update(verification_id=operation["verification_id"], remote_operation_id=operation["operation_id"])
            if command in {"merge_queue.advance", _QUEUE_RECONCILE}:
                job["remote_operation_id"] = payload["operation_id"]
            original_command = _RECONCILIATIONS.get(command)
            key = _REMOTE_WRITE_IDENTITIES.get(original_command or command)
            if key:
                job.update(caller_identity=caller.identity, request_id=request_id, **{key: payload[key]})
            if original_command:
                original = self.original_operation(scope, original_command, key, payload, caller)
                require(original["status"] != "RUNNING", "STATE_CONFLICT", "The original operation is still running")
                if command in GITHUB_RECONCILIATIONS:
                    require(original.get("run_id", INITIAL_RUN_ID) == selected_run, "EVIDENCE_STALE",
                            "The original request belongs to a different run")
                job.update(original_job_id=original["job_id"], original_caller_identity=original["caller_identity"],
                           original_request_id=payload["original_request_id"])
            store.put(scope, "job", job_id, job, None)
            store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (job_id, scope, command, "PREPARED", canonical(payload)))
            seq = store.event(scope, "job.prepared", {"job_id": job_id, **fields})
            response = {"accepted": True, "job_id": job_id, "events_cursor": seq}
            store.db.execute("INSERT INTO commands VALUES(?,?,?,?)", (caller.identity, request_id, fingerprint, canonical(response)))
            store.db.execute("COMMIT")
        except BaseException:
            if store.db.in_transaction:
                store.db.execute("ROLLBACK")
            raise
        if command == CREATE_STAGE:
            future = asyncio.create_task(self.perform(scope, job_id, lambda: work(job_id)))
        else:
            future = asyncio.create_task(self.perform(scope, job_id, work))
        self.running.add(future)
        future.add_done_callback(self.running.discard)
        return response

    def original_operation(self, scope, command, key, payload, caller):
        coordinator = not caller.delegated and (caller.role in {"operator", "leader"}
                      or command == "pr.integrate" and caller.role == "integrate")
        store = self.core.store
        # Pair with the durable outer job, including promotion.open jobs
        # created before their record included request and caller metadata.
        rows = store.db.execute(
            "SELECT o.id,c.caller FROM commands c JOIN outbox o ON o.id=json_extract(c.response,'$.job_id') "
            "WHERE c.request_id=? AND o.scope=? AND o.kind=? AND json_extract(o.data,?)=?",
            (payload["original_request_id"], scope, command, "$." + key, payload[key]),
        )
        matches = [row for row in rows if row["caller"] == caller.identity
                   or coordinator and command not in GITHUB_RECONCILIATIONS.values()]
        require(matches, "NOT_FOUND", "No original operation for this target and caller")
        require(len(matches) == 1, "STATE_CONFLICT", "Original operation request is ambiguous")
        original = matches[0]
        job = store.get(scope, "job", original["id"])
        if command in GITHUB_RECONCILIATIONS.values():
            require(self._github_job_command(scope, job) is not None,
                    "OPERATION_UNKNOWN", "The original GitHub request ledger does not match")
        return {**job, "caller_identity": original["caller"]}

    def _queue_write_outcome(self, scope, job, status, value):
        store = self.core.store
        # Queue flow records this binding before the first possible remote mutation.
        inner = store.db.execute(
            "SELECT json_extract(response,'$.operation_id') AS operation_id FROM commands "
            "WHERE caller=? AND request_id=? AND json_type(response,'$.operation_id')='text'",
            (job["caller_identity"], "github-flow:" + job["request_id"]),
        ).fetchone()
        if inner is None:
            return ("FAILED" if status == "UNKNOWN" else status), value
        operation = store.get(scope, "merge_queue", inner["operation_id"])
        job["remote_operation_id"] = operation["operation_id"]
        if status == "UNKNOWN" and not operation.get("pending"):
            from .merge_queue import queue_response
            return "SUCCEEDED", {"result": queue_response(operation)}
        return status, value

    def _close_observed_queue_writes(self, scope, job):
        store = self.core.store
        operation_id = job["remote_operation_id"]
        operation = store.get(scope, "merge_queue", operation_id)
        if operation.get("pending"):
            return
        for original in store.find(scope, "job"):
            if (original["command"] in _QUEUE_WRITES and original["status"] == "UNKNOWN"
                    and original.get("remote_operation_id") == operation_id):
                status, value = self._queue_write_outcome(scope, original, "UNKNOWN", {"error": original["error"]})
                self.finish(scope, original, status, value)

    def _verification_write_outcome(self, scope, job, status, value, *, evidence=None):
        if status == "SUCCEEDED":
            result = value["result"]["result"]
            job.update(verification_id=result["verification_id"], remote_operation_id=result["operation_id"])
            return status, value
        store = self.core.store
        # The prepare flow links this authenticated request before it can push.
        row = store.db.execute(
            "SELECT COALESCE(json_extract(response,'$.operation_id'),json_extract(response,'$.result.operation_id')) AS id"
            " FROM commands WHERE caller=? AND request_id=?",
            (job["caller_identity"], "github-flow:" + job["request_id"]),
        ).fetchone()
        if not row or not row["id"]:
            return "FAILED", value
        receipt = verification_operation(store, scope, row["id"])
        require(receipt is not None, "STATE_CONFLICT", "Verification request lost its durable outbox intent")
        job.update(verification_id=receipt["verification_id"], remote_operation_id=row["id"])
        # Shared outbox diagnostics may belong to an earlier attempt.
        if evidence and evidence.get("operation_id") == row["id"]:
            _record_git_push_diagnostic(job, evidence)
        if receipt["status"] == "CONFIRMED":
            return "SUCCEEDED", {"result": receipt["response"]}
        if receipt["status"] == "REJECTED":
            return "FAILED", {"error": {"code": "VERIFICATION_REF_CONFLICT", "message": "The verification ref push was rejected"}}
        return "UNKNOWN", value

    def _close_observed_verifications(self, scope, operation_id):
        for original in self.core.store.find(scope, "job"):
            if (original["command"] in _VERIFICATION_WRITES and original["status"] == "UNKNOWN"
                    and original.get("remote_operation_id") == operation_id):
                status, value = self._verification_write_outcome(scope, original, "UNKNOWN", {"error": original["error"]})
                if status != "UNKNOWN":
                    self.finish(scope, original, status, value)

    def _github_job_command(self, scope, job):
        original = self.core.store.original_job_input(scope, job)
        if original is None:
            return None
        caller, payload = original
        payload.pop("run_id", None)
        payload["request_id"] = "github-flow:" + payload["request_id"]
        row = self.core.store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                                         (caller, payload["request_id"])).fetchone()
        if row is None:
            return payload, None
        if row["digest"] != digest({"command": job["command"], "payload": payload}):
            return None
        return payload, json.loads(row["response"])

    def _legacy_predispatch_rejected(self, scope, job):
        error = job.get("error", {})
        failure = error.get("code"), error.get("message")
        command = job["command"]
        # These older errors identify checks that ran before an inner intent was saved.
        if command == _WORKSPACE_PREPARE:
            if failure != ("WORKSPACE_BRANCH_CONFLICT", "Task branch already exists"):
                return False
            original = self.core.store.original_job_input(scope, job)
            if original is None:
                return False
            _, payload = original
            if (not isinstance(payload.get("task_id"), str) or not payload["task_id"]
                    or not isinstance(payload.get("branch"), str) or not payload["branch"]
                    or not _sha(payload.get("base_commit")) or type(payload.get("expected_revision")) is not int
                    or payload["expected_revision"] < 1):
                return False
            return workspace_intent(self.core.store, scope, payload, job.get("run_id", INITIAL_RUN_ID)) is None
        original = self._github_job_command(scope, job)
        if original is None or original[1] is not None:
            return False
        payload, _ = original
        if failure == ("INPUT_INVALID", "expected_revision must identify an existing record"):
            return "expected_revision" not in payload
        return (command == "review.request" and failure == ("STATE_CONFLICT", "PR revision changed")
                and type(payload.get("expected_revision")) is int and payload["expected_revision"] > 0)

    def _local_github_write_outcome(self, scope, job, value):
        command = self._github_job_command(scope, job)
        if command is None:
            return "UNKNOWN", value
        _, inner = command
        if inner and inner.get("accepted") is True and isinstance(inner.get("result"), dict):
            return "SUCCEEDED", {"result": inner}
        # The flow saves local records and the terminal command receipt in the same transaction.
        return "FAILED", value

    def _pr_write_outcome(self, scope, job, value, *, returned=False):
        original = self._github_job_command(scope, job)
        if original is None:
            return "UNKNOWN", value
        payload, inner = original
        if inner is not None and inner.get("accepted") is True:
            return "SUCCEEDED", {"result": inner}
        if inner is not None and "flow_rejected" in inner:
            return "FAILED", {"error": value["error"] or inner["flow_rejected"]}
        if job["command"] in CANDIDATE_REVIEW_WRITES:
            error = {"code": "CANDIDATE_REVIEW_NOT_DISPATCHED", "message": "Candidate Review did not reach GitHub",
                     "operation_status": "REJECTED"}
            if inner is None:
                return "FAILED", {"error": value["error"] or error}
            store = self.core.store
            operation = inner["flow_pending"]
            row = store.db.execute("SELECT status,data FROM outbox WHERE id=? AND scope=?", (operation, scope)).fetchone()
            if row and row["status"] == "PREPARED" and not json.loads(row["data"]).get("dispatch_binding"):
                store.db.execute("UPDATE outbox SET status='REJECTED',data=json_set(data,'$.error',json(?)) WHERE id=?",
                                 (canonical(error), operation))
                store.db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?",
                                 (canonical({"flow_rejected": error}), job["caller_identity"], payload["request_id"]))
                return "FAILED", {"error": error}
        # GitHubFlow commits the inner request before sending a PR write.
        if returned and inner is None:
            return "FAILED", value
        return "UNKNOWN", value

    def _release_write_outcome(self, scope, job, status, value):
        command = self._github_job_command(scope, job)
        if command is None:
            return status, value
        payload, inner = command
        if inner is None:
            # A release write cannot dispatch before committing this inner request.
            return ("FAILED" if status == "UNKNOWN" else status), value
        result = inner.get("result", {})
        operation_id = inner.get("release_pending") or result.get("operation_id")
        if operation_id:
            job["remote_operation_id"] = operation_id
            receipt = release_operation_receipt(self.core.store, scope, operation_id, payload["candidate_id"])
            if status == "UNKNOWN" and receipt:
                return "SUCCEEDED", {"result": receipt}
        elif status == "UNKNOWN" and inner.get("accepted") is True and result["candidate_id"] == payload["candidate_id"]:
            return "SUCCEEDED", {"result": inner}
        return status, value

    def _close_observed_release_writes(self, scope, operation_id):
        for original in self.core.store.find(scope, "job"):
            if original["command"] == "release.advance" and original["status"] == "UNKNOWN":
                status, value = self._release_write_outcome(scope, original, "UNKNOWN", {"error": original.get("error", {})})
                if status == "SUCCEEDED" and original.get("remote_operation_id") == operation_id:
                    self.finish(scope, original, status, value)

    def _stage_outcome(self, scope, job, value):
        try:
            receipt = self.core.store.get(scope, STAGE_RECEIPT, job["job_id"])
        except DeliveryError as error:
            if error.code != "NOT_FOUND":
                raise
            return "FAILED", {"error": value.get("error") or {
                "code": "JOB_RECEIPT_MISSING", "message": "Stage creation did not commit",
            }}
        return "SUCCEEDED", {"result": {key: receipt[key] for key in ("accepted", "result", "events_cursor")}}

    def _workspace_receipt(self, scope, job):
        store = self.core.store
        row = store.db.execute("SELECT data FROM outbox WHERE id=? AND scope=? AND kind=?",
                               (job["job_id"], scope, _WORKSPACE_PREPARE)).fetchone()
        if row is None:
            return None
        return workspace_receipt(store, scope, json.loads(row["data"]), job.get("run_id", INITIAL_RUN_ID))

    async def perform(self, scope, job_id, work):
        error = None
        publish_observations = []
        try:
            result = await asyncio.to_thread(work)
            if isinstance(result, ProbeSample):
                self.core.refresh_resources()
                # This is the final private file read before entering the write transaction.
                await asyncio.to_thread(verify_binding, self.core.store.root,
                                        [item["option_id"] for item in result.results], result.binding_revision)
            status, value = "SUCCEEDED", {"result": result}
        except (ValueError, OSError) as exc:
            # A failed response to a mutating job can follow a successful filesystem
            # or remote side effect. Preserve uncertainty and reconcile, never replay.
            error = getattr(exc, "details", {})
            status, value = "UNKNOWN", {"error": public_error(exc, {}, default_code="JOB_OUTCOME_UNKNOWN")}
        store = self.core.store
        store.db.execute("BEGIN IMMEDIATE")
        try:
            job = store.get(scope, "job", job_id)
            if job["command"] != CREATE_STAGE and job.get("run_id") is not None:
                require_current_run(self.core.project(scope), job["run_id"])
            if job["command"] in _GIT_PUSH_DIAGNOSTIC_ERRORS and error and error.get("git_push_diagnostic"):
                _record_git_push_diagnostic(job, error)
                job["remote_operation_id"] = error["operation_id"]
            if error is not None and (job["command"] in _OBSERVATION_COMMANDS
                    or (job["command"] in _REMOTE_WRITE_IDENTITIES.keys() - {"pr.open"} | {_WORKSPACE_PREPARE, "handoff.import"})
                    and error.get("operation_status") == "REJECTED"):
                status = "FAILED"
            if job["command"] in PROBE_COMMANDS and status == "SUCCEEDED":
                try:
                    result, publish_observations = adopt_probe(store, self.core.resources, job_id, value["result"])
                except DeliveryError as exc:
                    if exc.code != "EVIDENCE_STALE":
                        raise
                    status, value = "FAILED", {"error": public_error(exc, {})}
                else:
                    value = {"result": result}
            if job["command"] in _RECONCILIATIONS:
                original = store.get(scope, "job", job["original_job_id"])
                evidence = value["result"]["result"] if status == "SUCCEEDED" else error
                confirmed_origin = (evidence.get("original_caller_identity") == job["original_caller_identity"]
                                    and evidence.get("original_request_id") == job["original_request_id"])
                if status == "SUCCEEDED" and not confirmed_origin:
                    status, value = "FAILED", {"error": {"code": "STATE_CONFLICT",
                        "message": "Reconciliation did not identify the original operation"}}
                not_dispatched = ("BRANCH_PUSH_NOT_DISPATCHED" if original["command"] == "branch.push"
                                  else "MERGE_NOT_DISPATCHED")
                rejected = status == "FAILED" and ((confirmed_origin and evidence.get("operation_status") == "REJECTED")
                            or value["error"]["code"] == not_dispatched)
                if original["status"] == "UNKNOWN" and (status == "SUCCEEDED" and confirmed_origin or rejected):
                    if job["command"] in {PR_RECONCILE, READY_RECONCILE} | CANDIDATE_REVIEW_RECONCILE.keys():
                        original_status, original_value = self._pr_write_outcome(
                            scope, original, {"error": original.get("error", {})},
                        )
                        require(original_status == status, "STATE_CONFLICT", "The original PR disposition was not committed")
                        self.finish(scope, original, original_status, original_value)
                    else:
                        self.finish(scope, original, status, value)
            if job["command"] == CREATE_STAGE:
                status, value = self._stage_outcome(scope, job, value)
            elif job["command"] in _PR_LEDGER_WRITES and status == "UNKNOWN":
                status, value = self._pr_write_outcome(scope, job, value, returned=True)
            elif job["command"] == _WORKSPACE_PREPARE:
                if status == "UNKNOWN" and (receipt := self._workspace_receipt(scope, job)) is not None:
                    status, value = "SUCCEEDED", {"result": receipt}
                if status == "SUCCEEDED":
                    for original in store.find(scope, "job"):
                        if (original["command"] == _WORKSPACE_PREPARE and original["status"] == "UNKNOWN"
                                and self._workspace_receipt(scope, original) == value["result"]):
                            self.finish(scope, original, status, value)
            elif job["command"] in _QUEUE_WRITES:
                status, value = self._queue_write_outcome(scope, job, status, value)
            elif job["command"] == _QUEUE_RECONCILE and status == "SUCCEEDED":
                self._close_observed_queue_writes(scope, job)
            elif job["command"] in _VERIFICATION_WRITES:
                status, value = self._verification_write_outcome(scope, job, status, value, evidence=error)
                if job["command"] == VERIFICATION_RETRY and status == "SUCCEEDED":
                    self._close_observed_verifications(scope, job["remote_operation_id"])
            elif job["command"] == _VERIFICATION_RECONCILE and status == "SUCCEEDED":
                self._close_observed_verifications(scope, job["remote_operation_id"])
            elif job["command"] == "release.advance":
                status, value = self._release_write_outcome(scope, job, status, value)
                if status == "SUCCEEDED" and job.get("remote_operation_id"):
                    self._close_observed_release_writes(scope, job["remote_operation_id"])
            elif job["command"] in _LOCAL_COMMIT_COMMANDS:
                if status == "SUCCEEDED":
                    value = {"error": {"code": "JOB_RECEIPT_MISSING", "message": "The local commit has no matching receipt"}}
                status, value = self._local_github_write_outcome(scope, job, value)
            self.finish(scope, job, status, value)
            store.db.execute("COMMIT")
        except BaseException:
            store.db.execute("ROLLBACK")
            raise
        for observation in publish_observations:
            self.core.resources.observe(**observation)

    def finish(self, scope, job, status, value):
        store = self.core.store
        job_id = job["job_id"]
        fields = correlation(scope, {}, record=job)
        if "error" in value:
            value = {**value, "error": {**value["error"], **fields}}
            if job.get("remote_operation_id"):
                value["error"]["remote_operation_id"] = job["remote_operation_id"]
            if job.get("verification_id"):
                value["error"]["verification_id"] = job["verification_id"]
        job.pop("error", None)
        job.pop("result", None)
        if job["command"] in PROBE_COMMANDS:
            job["finished_at"] = time()
        store.put(scope, "job", job_id, {**job, "status": status, **value}, job["revision"])
        outbox_status = {"SUCCEEDED": "CONFIRMED", "FAILED": "REJECTED", "UNKNOWN": "UNKNOWN"}[status]
        store.db.execute("UPDATE outbox SET status=? WHERE id=?", (outbox_status, job_id))
        event = {"job_id": job_id, "status": status, **fields}
        if "git_push_diagnostic" in job:
            event.update({key: job[key] for key in ("git_push_diagnostic", "remote_operation_id", "task_ids") if key in job})
        store.event(scope, "job.completed", event)
