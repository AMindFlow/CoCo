"""Single local authority and authenticated Unix-socket transport."""
import argparse
import asyncio
from collections import deque
import fcntl
import json
import os
from pathlib import Path
import secrets
from shlex import quote
import signal
import stat
import subprocess
import sys
import threading
import time
import uuid

from adapters.cli_harnesses import ADAPTERS, _SAFE_ENV_KEYS
from adapters.wakeup_harnesses import dispatch_wakeup
from .command_contracts import (
    enrich_input_invalid, inspect_command_contract, json_type_name, list_command_contracts, validate_command_payload,
)
from .cli_protocol import TERMINAL_RESOURCE_FAILURES, terminal_protocol
from .core import Caller, Controller, default_health_scope, suspect_diagnostics, wave_attempt_ids, wave_timings
from .errors import DeliveryError, require
from .github_flow import CANDIDATE_REVIEW_COMMANDS, validate_candidate_review_action
from .home_security import ensure_private_home, require_private_home
from .observability import correlation, identifier, operation_log, public_error, request_secrets
from .permissions import require_supported_permission
from .planned_handoff import assert_authority, authority_home_binding
from .pr_sync import READY, READY_RECONCILE, SYNC
from .recovery import _transaction
from .runner import DISPATCH_MARKERS, PROOF_LINUX_TREE_ENDED, PROOF_NOT_STARTED, _launch_lock, request_cancel, write_json
from .runner import __file__ as runner_file
from .schemas import DEFAULT_CLI_WALL_SECONDS, execution_wall_limit
from . import harness_dispatch, intent, local_verification, macos_runner, runner, stages, visual_review
from .storage import canonical, digest
from .jobs import BRANCH_COMMANDS, Jobs
from .merge_queue import COMMANDS as QUEUE_COMMANDS, validate_queue_payload
from .release_flow import COMMANDS as RELEASE_COMMANDS
from .resource_probes import AUTO_PROBE, CONFIG_CHECK_SECONDS, PROBE, ProbeAdapter, due_probe, read_bindings, validate_request as validate_probe
from .serial_integration import COMMANDS as SERIAL_COMMANDS
from .verification import COMMANDS as VERIFICATION_COMMANDS, RETRY as VERIFICATION_RETRY, validate_verification_payload

MAX_FRAME = 2 * 1024 * 1024
RUNNER_ENV_ALLOWLIST = frozenset(_SAFE_ENV_KEYS)
_RUNNER_DIAGNOSTIC_LIMIT = 65536
_WORKER_TOKEN_REQUEST_PREFIX = "worker-token:"


def default_home():
    return Path(os.environ.get("COCO_HOME", Path.home() / ".agent" / "delivery"))


def _read_runner_diagnostic(path, *, tail=False):
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow:
        return b""
    flags = os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return b""
            if info.st_size > _RUNNER_DIAGNOSTIC_LIMIT:
                if not tail:
                    return b""
                stream.seek(max(0, info.st_size - _RUNNER_DIAGNOSTIC_LIMIT))
                chunk = stream.read(_RUNNER_DIAGNOSTIC_LIMIT)
                # Drop the initial partial line so truncation inside `password=...`
                # cannot strip the credential label while leaving the secret value intact.
                newline = chunk.find(b"\n")
                return chunk[newline + 1:] if newline != -1 else b""
            data = stream.read(_RUNNER_DIAGNOSTIC_LIMIT + 1)
    except OSError:
        return b""
    if len(data) <= _RUNNER_DIAGNOSTIC_LIMIT:
        return data
    if not tail:
        return b""
    chunk = data[-_RUNNER_DIAGNOSTIC_LIMIT:]
    newline = chunk.find(b"\n")
    return chunk[newline + 1:] if newline != -1 else b""


class Daemon:
    def __init__(self, home, resources=None):
        self.home = Path(home)
        ensure_private_home(self.home)
        self.lock = (self.home / "daemon.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.lock.close()
            raise DeliveryError("AUTHORITY_CONFLICT", "A daemon already owns this state directory") from exc
        credentials = self.home / "connections.json"
        if not credentials.exists():
            write_json(credentials, {secrets.token_urlsafe(32): {"identity": "local-operator", "role": "operator"}})
            credentials.chmod(0o600)
        self.credentials = credentials
        self.core = Controller(home, resources)
        self.jobs = Jobs(self.core)
        self.resource_probes = ProbeAdapter(self.home, resources)
        self.children = {}
        self.macos_launches = set()
        self.inflight = set()
        self._event_cond = asyncio.Condition()
        self._wait_connections = set()
        self._dispatch_starts = {}
        self._harness_redactions = {}
        self._harness_wakeups = {}
        self._batch_dispatches = {}
        self._wave_advances = {}
        self._lease_requests = {}
        self._wave_jobs = {}
        self._wave_waiters = {}
        self._internal_advance_tasks = set()
        self._active_verifications = {}
        self._verification_lock = threading.Lock()
        self.core._active_verifications = self._active_verifications
        self.core._verification_lock = self._verification_lock
        self.samples = deque(maxlen=1024)
        self.stopping = False
        self.stop_event = None

    async def _notify_events(self):
        async with self._event_cond:
            self._event_cond.notify_all()

    def _submit_job(self, *args, **kwargs):
        before = self.jobs.running.copy()
        result = self.jobs.submit(*args, **kwargs)
        for job in self.jobs.running - before:
            job.add_done_callback(lambda _: asyncio.create_task(self._notify_events()))
        return result

    def _has_wave_waiter(self, scope, wave_job_id):
        return any(target is None or target == wave_job_id
                   for _, target in self._wave_waiters.get(scope, ()))

    def _consume_wave_jobs_from_wait(self, scope, wave_job_id=None):
        if not isinstance(scope, str) or scope == "authority":
            return
        project = local_verification._find(self.core.store, scope, "project", scope)
        if project is None:
            return
        current_run = stages.run_id(project)
        with _transaction(self.core.store.db, write=True):
            for job in self.core.store.find(scope, "wave_job"):
                if (job.get("run_id") == current_run
                        and (wave_job_id is None or job["wave_job_id"] == wave_job_id)
                        and job.get("status") in {"COMPLETED", "FAILED", "CANCELLED"}
                        and job.get("consumed_at") is None):
                    self.core.save(scope, "wave_job", job["wave_job_id"], {
                        **job, "consumed_at": time.time(), "consumed_by": "project.wait",
                    })

    async def project_wait(self, payload, caller):
        scope = payload.get("scope_id")
        if isinstance(scope, str) and scope.strip():
            self.core.authorize(caller, scope, "project.wait")
            require(
                not (scope == "authority" or payload.get("include_authority") is True)
                or (caller.role == "operator" and not caller.delegated),
                "PERMISSION_REQUIRED",
                "Authority events require operator access",
            )
        validate_command_payload("project.wait", payload)
        include_brief = bool(payload.get("include_brief", False))
        if include_brief:
            require(scope != "authority", "INPUT_INVALID", "include_brief cannot be used with authority scope")
            self.core.authorize(caller, scope, "project.brief")
        timeout = intent.wait_timeout(payload)
        deadline = time.monotonic() + timeout
        query = {**payload, "timeout_seconds": 0}
        query.pop("include_brief", False)
        effective_wait_for = payload.get("wait_for") or ("wave_terminal" if payload.get("wave_job_id") else "any")
        is_wave_wait = (
            asyncio.current_task() not in self._internal_advance_tasks
            and effective_wait_for == "wave_terminal"
            and isinstance(scope, str)
            and scope != "authority"
        )
        target_wave_id = payload.get("wave_job_id") if isinstance(payload.get("wave_job_id"), str) else None
        waiter_entry = None
        try:
            async with self._event_cond:
                while True:
                    result = self.core.execute("project.wait", query, caller)
                    if "after_cursor" not in query and not query.get("session_id") and result["after_cursor"] > 0:
                        query["after_cursor"] = result["after_cursor"]
                    if not result["timed_out"]:
                        if is_wave_wait and not result.get("gap_detected"):
                            self._consume_wave_jobs_from_wait(scope, target_wave_id)
                        break
                    if self.stopping:
                        result.update(timed_out=False, stopped=True)
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if is_wave_wait and waiter_entry is None:
                        waiter_entry = (object(), target_wave_id)
                        self._wave_waiters.setdefault(scope, []).append(waiter_entry)
                    try:
                        await asyncio.wait_for(self._event_cond.wait(), min(remaining, 0.25))
                    except TimeoutError:
                        pass
        finally:
            if waiter_entry is not None:
                entries = self._wave_waiters.get(scope)
                if entries and waiter_entry in entries:
                    entries.remove(waiter_entry)
                    if not entries:
                        self._wave_waiters.pop(scope, None)
        if include_brief:
            result["brief"] = self.core.execute("project.brief", {"scope_id": scope}, caller)
        return result

    async def _run_batch_dispatch(self, payload, caller):
        entry = self.core.prepare_task_batch_dispatch(payload, caller)
        if "batch_plan" not in entry:
            return entry
        plan = entry["batch_plan"]
        outcomes = await asyncio.gather(*(self.dispatch(child, caller, batch_member=True)
                                          for child in plan["children"]), return_exceptions=True)
        return self.core.finish_task_batch_dispatch(payload, caller, plan, outcomes)

    async def batch_dispatch(self, payload, caller):
        return await self._coalesce_request("task.batch_dispatch", self._batch_dispatches, self._run_batch_dispatch,
                                            payload, caller)

    async def _coalesce_request(self, command, pending, run, payload, caller, *args):
        if isinstance(payload, dict) and isinstance(scope := payload.get("scope_id"), str) and scope.strip():
            self.core.authorize(caller, scope, command)
        req_id = payload.get("request_id") if isinstance(payload, dict) else None
        if not isinstance(req_id, str) or not req_id.strip():
            return await run(payload, caller, *args)
        fingerprint = digest({"command": command, "payload": payload})
        key = (caller.identity, req_id)
        inflight = pending.get(key)
        if inflight is not None:
            existing_fp, task = inflight
            require(existing_fp == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
            return await asyncio.shield(task)
        task = asyncio.create_task(run(payload, caller, *args))
        pending[key] = (fingerprint, task)
        self.inflight.add(task)
        task.add_done_callback(self.inflight.discard)
        task.add_done_callback(lambda fut: (pending.pop(key, None),
                                            fut.exception() if not fut.cancelled() else None))
        return await asyncio.shield(task)

    async def wave_advance(self, payload, caller):
        require(isinstance(payload, dict), "INPUT_INVALID", "Payload must be an object")
        if payload.get("async_mode") is True:
            if isinstance(scope := payload.get("scope_id"), str) and scope.strip():
                self.core.authorize(caller, scope, "wave.advance")
            validate_command_payload("wave.advance", payload)
            return self.wave_start({key: value for key, value in payload.items() if key != "async_mode"}, caller)
        return await self._coalesce_request("wave.advance", self._wave_advances, self._run_wave_advance,
                                            payload, caller)

    async def _acquire_wave_leases(self, payload, caller):
        result = await self._run_thread(self.run_policy_command, "wave.acquire", payload, caller)
        await self._notify_events()
        return result

    async def wave_acquire(self, payload, caller):
        return await self._coalesce_request("wave.acquire", self._lease_requests, self._acquire_wave_leases,
                                            payload, caller)

    async def lease_release(self, payload, caller):
        async def release(data, actor):
            return await self._run_thread(self.run_policy_command, "lease.release", data, actor)

        return await self._coalesce_request("lease.release", self._lease_requests, release, payload, caller)

    def wave_start(self, payload, caller):
        response = self.core.execute("wave.start", payload, caller)
        self._schedule_wave_job(payload["scope_id"], response["result"]["wave_job_id"])
        return response

    def _schedule_wave_job(self, scope, job_id):
        key = (scope, job_id)
        if key in self._wave_jobs:
            return
        job = self.core.store.get(scope, "wave_job", job_id)
        wakeup_status = (job["wakeup_receipt"] or {}).get("status")
        if job["status"] != "RUNNING" and (job["callback"] is None or wakeup_status not in {None, "DISPATCHING"}):
            return
        run = self._run_wave_job(scope, job_id)
        if job["status"] == "RUNNING" and job["acquire"] is None and not wave_attempt_ids(job) and not job["auto_verify"]:
            # Empty waves can claim their completion before yielding to another wave start.
            task = asyncio.Task(run, loop=asyncio.get_running_loop(), eager_start=True)
        else:
            task = asyncio.create_task(run)
        self._wave_jobs[key] = task
        self.inflight.add(task)
        task.add_done_callback(self.inflight.discard)
        task.add_done_callback(lambda _: self._wave_jobs.pop(key, None))

    def _stale_wave_wakeup(self, scope, project, job, payload):
        if job.get("consumed_by") == "project.wait" or self._has_wave_waiter(scope, job["wave_job_id"]):
            return "PROJECT_WAIT_CONSUMED"
        if job.get("consumed_at") is not None:
            return "WAVE_STATUS_CONSUMED"
        store = self.core.store
        siblings = [other for other in store.find(scope, "wave_job")
                    if other["run_id"] == job["run_id"] and other["wave_job_id"] != job["wave_job_id"]]
        created_at = job.get("created_at", 0)
        if any(other.get("created_at", 0) > created_at for other in siblings):
            return "SUPERSEDED_BY_NEWER_WAVE"

        verification_id = (job.get("verification") or {}).get("verification_id")

        def covers_candidate(record):
            return (stages.run_id(record) == job["run_id"]
                    and ((verification_id is not None and record.get("verification_id") == verification_id)
                         or record.get("created_at", -1) >= created_at))

        if any(covers_candidate(row) for row in store.find(scope, "local_candidate")) or any(
            covers_candidate(json.loads(row["data"])) for row in store.db.execute(
                "SELECT data FROM events WHERE scope=? AND kind='candidate.frozen_local'", (scope,),
            )
        ):
            return "CANDIDATE_FROZEN"

        ids = wave_attempt_ids(job)
        attempts = [self.core.attempt(scope, aid) for aid in ids]
        task_ids = {attempt["task_id"] for attempt in attempts}
        verifiable_tasks = set()
        verifiable_attempts = set()
        for attempt in attempts:
            task_record = self.core.task(scope, attempt["task_id"])
            if task_record.get("kind") in {"verification", "change"}:
                verifiable_tasks.add(attempt["task_id"])
                verifiable_attempts.add(attempt["attempt_id"])
        covered_tasks = set()
        covered_attempts = set()
        for verification in store.find(scope, local_verification.KIND):
            if (stages.run_id(verification) != job["run_id"] or verification["verification_id"] == verification_id
                    or verification.get("created_at", -1) < created_at):
                continue
            verified_attempts = {aid for aid in [
                verification.get("test_attempt_id"),
                *(verification.get("develop_attempt_ids") or [verification.get("develop_attempt_id")]),
            ] if aid}
            verified_tasks = {tid for tid in [
                verification.get("test_task_id"),
                *(verification.get("develop_task_ids") or [verification.get("develop_task_id")]),
            ] if tid}
            covered_attempts.update(verified_attempts)
            covered_tasks.update(verified_tasks)
        if verifiable_tasks and verifiable_tasks <= covered_tasks and verifiable_attempts <= covered_attempts:
            return "VERIFICATION_CONSUMED"

        if job.get("plan_revision", project["plan_revision"]) != project["plan_revision"] or any(
            current not in ids for task_id in task_ids
            if (current := self.core.task(scope, task_id).get("current_attempt_id")) is not None
        ):
            return "TASK_SUPERSEDED"

        callback = job["callback"]
        target = callback.get("session_id") or callback.get("conversation_id")
        if not target or payload["status"] not in {"COMPLETED", "FAILED"}:
            return None
        prior = max((
            other for other in siblings
            if other["status"] in {"COMPLETED", "FAILED"} and (other["wakeup_receipt"] or {}).get("delivered") is True
            and (other["callback"] or {}).get("harness") == callback["harness"]
            and ((other["callback"] or {}).get("session_id") or (other["callback"] or {}).get("conversation_id")) == target
        ), key=lambda other: other.get("wakeup_claimed_at", other.get("finished_at", 0)), default=None)
        if prior and prior.get("plan_revision", project["plan_revision"]) == project["plan_revision"]:
            prior_status = prior.get("wakeup_payload_status")
            if prior_status is None and prior.get("notify_on") != "any_terminal":
                prior_status = prior["status"]
            prior_claim = prior.get("wakeup_claimed_at", prior.get("finished_at", 0))
            if (prior_status == payload["status"] and prior["verification_status"] == payload["verification_status"]
                    and wave_attempt_ids(prior).keys() == ids.keys() and not any(
                        not attempt.get("auxiliary") and stages.run_id(attempt) == job["run_id"]
                        and max(attempt.get("created_at") or 0, attempt.get("ended_at") or 0) > prior_claim
                        for attempt in store.find(scope, "attempt")
                    )):
                return "DUPLICATE_TARGET_STATE"
        return None

    async def _run_wave_job(self, scope, job_id):
        store = self.core.store
        job = store.get(scope, "wave_job", job_id)
        caller = Caller(**job["caller"])

        def save_job(**fields):
            nonlocal job
            job = self.core.save(scope, "wave_job", job_id, {**job, **fields})

        def update(**fields):
            nonlocal job
            with _transaction(store.db, write=True):
                job = store.get(scope, "wave_job", job_id)
                save_job(**fields)

        async def wake(payload):
            nonlocal job
            with _transaction(store.db, write=True):
                job = store.get(scope, "wave_job", job_id)
                if not job["callback"] or job["wakeup_receipt"] is not None:
                    return
                project = self.core.project(scope)
                assert_authority(project)
                stages.require_current_run(project, job["run_id"])
                if reason := self._stale_wave_wakeup(scope, project, job, payload):
                    save_job(wakeup_receipt={"delivered": False, "status": "SUPPRESSED_STALE",
                                             "suppressed_stale": True, "reason": reason})
                    store.event(scope, "wave.wakeup_suppressed", {
                        "wave_job_id": job_id, "reason": reason, "status": job["status"],
                    })
                    return
                # An interrupted external claim is unknown and is never replayed.
                save_job(wakeup_receipt={"delivered": False, "status": "DISPATCHING"},
                         wakeup_claimed_at=time.time(), wakeup_payload_status=payload["status"])
            verification = payload["verification_status"]
            message = f"CoCo wave {job_id} is {payload['status']}"
            if verification:
                message += f" with {verification} verification"
            if payload.get("terminal_attempt_id"):
                message += f". Attempt {payload['terminal_attempt_id']} reached {payload['terminal_state']}"
            loop = asyncio.get_running_loop()
            receipt_ready = asyncio.Event()
            expected_pid = None

            async def apply_update(late_receipt):
                nonlocal job, expected_pid
                # A child can exit just after the timeout, before the initial receipt is saved.
                await receipt_ready.wait()
                if self.stopping or expected_pid is None:
                    return
                current = self.core.store.get(scope, "wave_job", job_id)
                stored = current["wakeup_receipt"] or {}
                if (stored.get("detached") is not True or stored.get("status") != "DELIVERED"
                        or stored.get("pid") != expected_pid):
                    return
                if (late_receipt.get("late_failure") and "pid" in late_receipt
                        and late_receipt["pid"] != expected_pid):
                    return
                job = self.core.save(scope, "wave_job", job_id, {**current, "wakeup_receipt": late_receipt})
                expected_pid = None
                if (late_receipt.get("late_recovery") and late_receipt.get("detached") is True
                        and isinstance(late_receipt.get("pid"), int)):
                    expected_pid = late_receipt["pid"]
                await self._notify_events()

            def on_update(late_receipt):
                def schedule_update():
                    if self.stopping:
                        return
                    task = loop.create_task(apply_update(late_receipt))
                    self.inflight.add(task)
                    task.add_done_callback(self.inflight.discard)

                try:
                    loop.call_soon_threadsafe(schedule_update)
                except RuntimeError:
                    if not loop.is_closed():
                        raise

            try:
                try:
                    receipt = await self._run_thread(dispatch_wakeup, job["callback"], message + ".",
                                                     payload=payload, on_update=on_update)
                except Exception as error:
                    receipt = {"delivered": False, "status": "UNKNOWN", "reason": getattr(error, "code", "WAKEUP_FAILED")}
                update(wakeup_receipt=receipt)
                if receipt.get("detached") is True and isinstance(receipt.get("pid"), int):
                    expected_pid = receipt["pid"]
            finally:
                receipt_ready.set()

        def event():
            return {key: job[key] for key in ("wave_job_id", "scope_id", "status", "verification_status")}

        async def finish_wakeup(payload):
            skip_reason = None
            if job["notify_on"] == "none":
                skip_reason = "NOTIFY_NONE"
            elif job["notify_on"] == "failed_only" and job["status"] == "COMPLETED":
                skip_reason = "NOTIFY_FAILED_ONLY"
            try:
                if skip_reason is None:
                    await wake(payload)
                elif job["callback"] is not None and job["wakeup_receipt"] is None:
                    update(wakeup_receipt={"delivered": False, "status": "SKIPPED", "reason": skip_reason})
            except DeliveryError as error:
                update(wakeup_receipt={"delivered": False, "status": "FAILED", "reason": error.code})
            await self._notify_events()

        if (job.get("wakeup_receipt") or {}).get("status") == "DISPATCHING":
            update(wakeup_receipt={"delivered": False, "status": "UNKNOWN", "reason": "DAEMON_INTERRUPTED"})
        if job["status"] != "RUNNING":
            await finish_wakeup(event())
            return
        intervention = None
        try:
            stages.require_current_run(self.core.project(scope), job["run_id"])
            if not job["dispatched"]:
                if job["acquire"] is not None:
                    response = await self.wave_acquire(job["acquire"], caller)
                    update(dispatch=response["result"], dispatched=True)
                else:
                    update(dispatch={"granted": [], "deferred": []}, dispatched=True)
            ids = wave_attempt_ids(job)
            while not self.stopping:
                async with self._event_cond:
                    attempts = [self.core.attempt(scope, aid) for aid in ids]
                    intervention = next((a for a in attempts if a.get("execution_mode") == "cli_sandbox"
                                         and a["state"] in {"SUSPECT", "WAITING_INPUT"}), None)
                    terminal = [a for a in attempts if not stages.attempt_open(a) or a.get("native_lease_expired_at")]
                    if intervention is not None or len(terminal) == len(ids):
                        break
                    wake_first = (bool(terminal) and job["notify_on"] == "any_terminal" and job["callback"]
                                  and job["wakeup_receipt"] is None)
                    if not wake_first:
                        remaining = job["deadline"] - time.time()
                        require(remaining > 0, "WAVE_TIMEOUT", "Wave attempts are still active")
                        try:
                            await asyncio.wait_for(self._event_cond.wait(), remaining)
                        except TimeoutError:
                            pass
                if wake_first:
                    attempt = terminal[0]
                    await wake({**event(), "terminal_attempt_id": attempt["attempt_id"], "terminal_state": attempt["state"]})
                    await self._notify_events()
            if self.stopping:
                return
            require(intervention is None, "WAVE_ATTEMPT_FAILED", "A sandbox attempt requires intervention")
            require(all(a["state"] == "SUCCEEDED" for a in terminal), "WAVE_ATTEMPT_FAILED", "A wave attempt failed")
            require(all(row["reason"] == "CAPACITY_LIMITED" for row in job["dispatch"]["deferred"]),
                    "WAVE_DISPATCH_FAILED", "A task could not be dispatched")
            if job["auto_verify"] and not job["dispatch"]["deferred"]:
                if "verification_action" not in job:
                    _, action = intent._project_brief(self.core, scope, {"scope_id": scope, "compact": True})
                    update(verification_action=action)
                action = job["verification_action"]
                if action:
                    covered = set(intent._develop_task_ids(action))
                    uncovered = set()
                    for attempt in terminal:
                        task = self.core.task(scope, attempt["task_id"])
                        if (task["role"], task["kind"]) == ("develop", "change") and (
                            task["task_id"] not in covered or task.get("current_attempt_id") != attempt["attempt_id"]
                        ):
                            uncovered.add(task["task_id"])
                    if uncovered:
                        raise DeliveryError("DEPENDENCY_UNSATISFIED", "Auto-verification does not cover all wave Develop attempts",
                                            details={"uncovered_task_ids": sorted(uncovered)})
                    try:
                        response = await self._run_thread(self.run_policy_command, "verification.local", {
                            **action, **job["verification_overrides"], "run_id": job["run_id"],
                            "request_id": f"wave-job:{job_id}:verify",
                        }, caller)
                    finally:
                        await self._notify_events()
                    verification = response["result"]
                    update(verification=verification, verification_status=verification["status"])
                    await self._notify_events()
            status = "FAILED" if job["verification_status"] == "FAILED" else "COMPLETED"
            update(status=status, finished_at=time.time())
        except (ValueError, OSError) as error:
            update(status="FAILED", finished_at=time.time(), error=public_error(error, {}))
        payload = event()
        if intervention is not None:
            payload.update(terminal_attempt_id=intervention["attempt_id"], terminal_state=intervention["state"])
        await finish_wakeup(payload)

    async def _run_wave_advance(self, payload, caller):
        started = time.monotonic()
        entry = self.core.prepare_wave_advance(payload, caller)
        if "wave_plan" not in entry:
            return entry
        plan = entry["wave_plan"]
        dispatch = (await self.batch_dispatch(plan["batch"], caller))["result"] if plan["batch"] else plan["dispatch"]
        dispatched = time.monotonic()
        wait = plan.get("wait")
        if wait is None:
            current_task = asyncio.current_task()
            if current_task is not None:
                self._internal_advance_tasks.add(current_task)
            try:
                wait = await self.project_wait(plan["wait_payload"], caller)
            finally:
                if current_task is not None:
                    self._internal_advance_tasks.discard(current_task)
        waited = time.monotonic()
        if self.stopping or wait.get("stopped"):
            scope = payload["scope_id"]
            brief = self.core.execute("project.brief", {"scope_id": scope, "compact": payload.get("compact", True)}, caller)
            cursor = self.core.store.db.execute("SELECT max(seq) FROM events WHERE scope=?", (scope,)).fetchone()[0] or 0
            return {
                "accepted": True,
                "result": {"scope_id": scope, "dispatch": dispatch, "wait": wait, "verification": None, "brief": brief,
                           "timings": wave_timings(started, dispatched, waited, waited)},
                "events_cursor": cursor,
            }
        verify = self.core.prepare_wave_verification(payload, caller, plan, wait)
        verification = None
        if verify is not None:
            try:
                response = await self._run_thread(self.run_policy_command, "verification.local", verify, caller)
            finally:
                await self._notify_events()
            verification = response["result"]
        timings = wave_timings(started, dispatched, waited, time.monotonic())
        return self.core.finish_wave_advance(payload, caller, plan, dispatch, wait, verification, timings)

    async def dispatch(self, payload, caller, *, batch_member=False):
        response = self.core.execute("task.dispatch", payload, caller, daemon_managed=True,
                                     batch_member=batch_member)
        result = response["result"]
        if result["dispatch_state"] != "STARTING" or result["attempt"]["invocation"]["mode"] != "cli":
            return response
        if result["attempt"].get("run_id", stages.INITIAL_RUN_ID) != stages.run_id(self.core.project(payload["scope_id"])):
            return response
        key = (caller.identity, payload["request_id"])
        task = self._dispatch_starts.get(key)
        if task is None:
            task = asyncio.create_task(self._finish_dispatch(payload["scope_id"], key, response, caller))
            self._dispatch_starts[key] = task
            self.inflight.add(task)
            task.add_done_callback(self.inflight.discard)
            task.add_done_callback(lambda _: self._dispatch_starts.pop(key, None))
        return await asyncio.shield(task)

    async def _finish_dispatch(self, scope, key, response, caller):
        result = response["result"]
        attempt = self.core.attempt(scope, result["attempt_id"])
        if attempt["state"] == "STARTING":
            await self.launch_attempt(attempt)
        latest = self.core.attempt(scope, result["attempt_id"])
        final_state = latest["state"] if latest["state"] in {"SUSPECT", "FAILED", "CANCELLED", "LOST"} else "STARTED"
        started = {**response, "result": {**result, "dispatch_state": final_state, "attempt": latest}}
        self.core.store.db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?",
                                   (canonical(started), *key))
        return started

    async def dispatch_harness(self, payload, caller):
        response = self.core.execute("harness.dispatch", payload, caller)
        scope = payload["scope_id"]
        result = response["result"]
        if result["status"] in harness_dispatch.TERMINAL:
            return response
        self._track_harness_redactions(scope, result["attempt_id"])
        if not payload.get("wait", True):
            return response
        result, completed_wait = await self._wait_harness(scope, result["dispatch_id"], caller)
        completed = {**response, "result": result}
        if completed_wait:
            self.core.store.db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?",
                                       (canonical(completed), caller.identity, payload["request_id"]))
        return completed

    def _track_harness_redactions(self, scope, attempt_id):
        if self.core.attempt(scope, attempt_id)["state"] == "STARTING":
            self._harness_redactions.setdefault(attempt_id, request_secrets.get())

    async def evaluate_visual(self, payload, caller):
        response = self.core.execute("review.evaluate_visual", payload, caller, daemon_managed=True)
        pending = response["result"]
        if "review_id" in pending:
            return response
        scope = payload["scope_id"]
        self._track_harness_redactions(scope, pending["attempt_id"])
        result, _ = await self._wait_harness(scope, pending["dispatch_id"], caller)
        return visual_review.finish(self.core, scope, payload, caller, result)

    async def _wait_harness(self, scope, dispatch_id, caller):
        store = self.core.store
        async with self._event_cond:
            while not self.stopping:
                record = store.get(scope, harness_dispatch.KIND, dispatch_id)
                if record["status"] in harness_dispatch.TERMINAL:
                    receipt = record["wakeup_receipt"]
                    if not record["callback"] or receipt and receipt["status"] != "DISPATCHING":
                        return harness_dispatch.view(record), True
                remaining = record["deadline"] - time.time()
                grace_remaining = (record["deadline"] + 6.0) - time.time()
                if grace_remaining <= 0:
                    break
                wait_slice = min(remaining, 0.5) if remaining > 0 else min(grace_remaining, 0.25)
                try:
                    await asyncio.wait_for(self._event_cond.wait(), max(0.05, wait_slice))
                except TimeoutError:
                    continue
        return self.core.execute("harness.status", {"scope_id": scope, "dispatch_id": dispatch_id}, caller), False

    def _schedule_harness_wakeup(self, scope, attempt):
        self._harness_redactions.pop(attempt["attempt_id"], None)
        dispatch_id = attempt["dispatch_id"]
        if dispatch_id in self._harness_wakeups:
            return
        try:
            record = self.core.store.get(scope, harness_dispatch.KIND, dispatch_id)
        except DeliveryError as exc:
            if exc.code == "NOT_FOUND":  # The stage may have archived this terminal attempt.
                return
            raise
        if not record["callback"]:
            return
        receipt = record["wakeup_receipt"]
        if receipt is not None:
            if receipt["status"] == "DISPATCHING":
                # A crash can leave the delivery outcome unknown. Never resend it.
                self._save_harness_wakeup(scope, record, {"status": "UNKNOWN", "delivered": False,
                                                          "reason": "DELIVERY_UNCONFIRMED"})
            return
        if record["notify_on"] == "none" or (record["notify_on"] == "failed_only" and record["status"] == "SUCCEEDED"):
            self._save_harness_wakeup(scope, record, {"status": "SKIPPED", "delivered": False,
                                                      "reason": "NOTIFY_NONE" if record["notify_on"] == "none"
                                                      else "NOTIFY_FAILED_ONLY"})
            return
        record = self._save_harness_wakeup(scope, record, {"status": "DISPATCHING", "delivered": False})
        task = asyncio.create_task(self._deliver_harness_wakeup(scope, record))
        self._harness_wakeups[dispatch_id] = task
        self.inflight.add(task)
        task.add_done_callback(self.inflight.discard)
        task.add_done_callback(lambda _: self._harness_wakeups.pop(dispatch_id, None))

    def _save_harness_wakeup(self, scope, record, receipt):
        dispatch_id = record["dispatch_id"]
        record = self.core.save(scope, harness_dispatch.KIND, dispatch_id, {**record, "wakeup_receipt": receipt})
        self.core.store.event(scope, "harness.wakeup", {"dispatch_id": dispatch_id, "status": receipt["status"]})
        return record

    async def _deliver_harness_wakeup(self, scope, record):
        dispatch_id = record["dispatch_id"]
        event = {key: record[key] for key in ("dispatch_id", "attempt_id", "status")}
        loop = asyncio.get_running_loop()
        receipt_ready = asyncio.Event()
        expected_pid = None

        async def apply_update(late_receipt):
            nonlocal expected_pid
            await receipt_ready.wait()
            if self.stopping or expected_pid is None:
                return
            try:
                current = self.core.store.get(scope, harness_dispatch.KIND, dispatch_id)
            except DeliveryError as exc:
                if exc.code == "NOT_FOUND":
                    return
                raise
            stored = current["wakeup_receipt"] or {}
            if (stored.get("detached") is not True or stored.get("status") != "DELIVERED"
                    or stored.get("pid") != expected_pid):
                return
            if (late_receipt.get("late_failure") and "pid" in late_receipt
                    and late_receipt["pid"] != expected_pid):
                return
            try:
                self._save_harness_wakeup(scope, current, late_receipt)
            except DeliveryError as exc:
                if exc.code not in {"STATE_CONFLICT", "NOT_FOUND"}:
                    raise
                return
            expected_pid = None
            if (late_receipt.get("late_recovery") and late_receipt.get("detached") is True
                    and isinstance(late_receipt.get("pid"), int)):
                expected_pid = late_receipt["pid"]
            await self._notify_events()

        def on_update(late_receipt):
            def schedule_update():
                if self.stopping:
                    return
                task = loop.create_task(apply_update(late_receipt))
                self.inflight.add(task)
                task.add_done_callback(self.inflight.discard)

            try:
                loop.call_soon_threadsafe(schedule_update)
            except RuntimeError:
                if not loop.is_closed():
                    raise

        try:
            try:
                receipt = await self._run_thread(
                    dispatch_wakeup, record["callback"],
                    f"CoCo harness dispatch {dispatch_id} is {record['status']}.",
                    payload={"scope_id": scope, **event}, on_update=on_update,
                )
            except (ValueError, OSError) as exc:
                receipt = {"status": "UNKNOWN", "delivered": False, "reason": getattr(exc, "code", "WAKEUP_FAILED")}
            try:
                current = self.core.store.get(scope, harness_dispatch.KIND, dispatch_id)
                if (current["wakeup_receipt"] or {}).get("status") == "DISPATCHING":
                    self._save_harness_wakeup(scope, current, receipt)
                    if receipt.get("detached") is True and isinstance(receipt.get("pid"), int):
                        expected_pid = receipt["pid"]
            except DeliveryError as exc:
                if exc.code not in {"STATE_CONFLICT", "NOT_FOUND"}:
                    raise
        finally:
            receipt_ready.set()
        await self._notify_events()

    async def _run_thread(self, fn, *args, **kwargs):
        task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
        self.inflight.add(task)
        try:
            return await task
        finally:
            self.inflight.discard(task)

    def caller(self, token):
        bindings = json.loads(self.credentials.read_text())
        if token in bindings:
            caller = Caller(**bindings[token])
            if caller.role != "operator" and (caller.role != "leader" or caller.delegated):
                stages.require_caller_run(self.core.project(caller.project_id), caller)
            return caller
        matches = [entry for entry in self.core.store.find("authority", "credential") if entry["token_digest"] == digest(token)]
        require(len(matches) == 1, "AUTH_REQUIRED", "Unknown connection credential")
        entry = matches[0]
        project = self.core.project(entry["project_id"])
        require(project["epoch"] == entry["epoch"], "AUTHORITY_LOST", "Credential belongs to an old authority")
        caller = Caller(entry["identity"], entry["role"], entry["project_id"], entry["task_id"],
                        entry.get("delegated", False), entry.get("run_id"))
        stages.require_caller_run(project, caller)
        if entry.get("delegated") or entry["role"] != "leader":
            require(self.core.task(entry["project_id"], entry["task_id"]).get("current_attempt_id") == entry["attempt_id"],
                    "PERMISSION_REQUIRED", "Credential belongs to an old attempt")
        return caller

    async def handle(self, reader, writer):
        began = time.monotonic()
        fallback = str(uuid.uuid4())
        token_context = None
        observed_scope, task_override, command, payload = None, None, None, {}
        failure_type = None
        stop_requested = False

        def fields(record=None):
            return correlation(observed_scope, payload if observed_scope else {}, record=record,
                               store=self.core.store, operation_id=fallback, task_override=task_override)

        try:
            line = await asyncio.wait_for(reader.readline(), timeout=10)
            require(len(line) <= MAX_FRAME, "INPUT_INVALID", "Request frame too large")
            request = json.loads(line)
            token = request["token"]
            if isinstance(token, str):
                token_context = request_secrets.set((token.encode(),))
            caller = self.caller(token)
            command, payload = request["command"], request["payload"]
            require(isinstance(command, str) and isinstance(payload, dict), "INPUT_INVALID",
                    "A command and object payload are required")
            if command == "daemon.health" and "scope_id" not in payload:
                inferred = default_health_scope(caller)
                if inferred is not None:
                    payload = {**payload, "scope_id": inferred}
            if self.stopping and command not in {"daemon.health", "daemon.stop", "subagent.status", "project.status", "job.status", "project.wait", "harness.status"}:
                raise DeliveryError("DAEMON_STOPPING", "Daemon is stopping and no longer accepting new mutations")
            business = {key: value for key, value in payload.items() if key != "run_id"}
            scope = payload.get("scope_id")
            if command == "daemon.stop" and "scope_id" not in payload and caller.role == "operator" and not caller.delegated:
                scope = "authority"
            if isinstance(scope, str) and (caller.role == "operator" or caller.project_id == scope):
                observed_scope = scope
                if caller.delegated:
                    task_override = caller.task_id
            if command in {"command.contract", "command.list"}:
                if "scope_id" not in payload:
                    scope = default_health_scope(caller)
                if not isinstance(scope, str) or not scope.strip():
                    raise DeliveryError(
                        "INPUT_INVALID",
                        "Supply a non-empty scope_id",
                        details={
                            "field_path": "/scope_id",
                            "missing_fields": ["/scope_id"] if "scope_id" not in payload else [],
                            "type_errors": (
                                []
                                if "scope_id" not in payload
                                else [{"field_path": "/scope_id", "expected_type": "string", "actual_type": json_type_name(scope)}]
                            ),
                        },
                    )
                self.core.authorize(caller, scope, command)
                validate_command_payload(command, payload)
                result = (list_command_contracts(payload.get("category"), names_only=payload.get("names_only", False))
                          if command == "command.list"
                          else inspect_command_contract(payload["command"]))
            elif command == "daemon.stop":
                require(caller.role == "operator" and not caller.delegated,
                        "PERMISSION_REQUIRED", "Stopping the daemon requires operator authority")
                require(not payload.keys() - {"scope_id", "cancel_running"},
                        "INPUT_INVALID", "Unexpected daemon.stop input")
                if "scope_id" in payload:
                    raw_scope = payload["scope_id"]
                    require(isinstance(raw_scope, str) and bool(raw_scope.strip()),
                            "INPUT_INVALID", "Explicit scope_id must be 'authority'")
                    require(raw_scope == "authority",
                            "PERMISSION_REQUIRED", "Stopping the daemon requires authority scope")
                cancel_running = payload.get("cancel_running", False)
                require(type(cancel_running) is bool, "INPUT_INVALID", "cancel_running must be a boolean")
                self.stopping = True
                await self._notify_events()
                if cancel_running:
                    self._cancel_open_attempts(caller)
                if getattr(self, "_server", None) is not None:
                    self._server.close()
                (self.home / "delivery.sock").unlink(missing_ok=True)
                pending = list(self.jobs.running) + list(self.inflight)
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if self._wait_connections:
                    await asyncio.gather(*self._wait_connections, return_exceptions=True)
                stop_requested = True
                result = {"stopped": True, "already_stopped": False}
            elif command == "metrics.read":
                require(isinstance(scope, str) and bool(scope.strip()), "INPUT_INVALID", "Explicit scope_id is required")
                self.core.authorize(caller, scope, command)
                require(not payload.keys() - {"scope_id", "task_id", "operation_id", "limit"}, "INPUT_INVALID",
                        "Unexpected metrics filter")
                task, operation = payload.get("task_id"), payload.get("operation_id")
                limit = payload.get("limit", 100)
                require(type(limit) is int and 0 < limit <= self.samples.maxlen
                        and all(value is None or identifier(value) for value in (task, operation)),
                        "INPUT_INVALID", "Use an explicit task or operation identifier and a valid sample limit")
                samples = [sample for sample in self.samples if sample["project_id"] == scope
                           and (task is None or sample["task_id"] == task)
                           and (operation is None or sample["operation_id"] == operation)]
                result = {"scope_id": scope, "samples": samples[-limit:]}
            elif command == "doctor":
                from .doctor import run_doctor
                require(not business.keys() - {"scope_id", "request_id", "verify_github"},
                        "INPUT_INVALID", "Unexpected doctor input")
                scope = payload.get("scope_id")
                require(isinstance(scope, str) and bool(scope.strip()), "INPUT_INVALID", "Explicit scope_id is required")
                self.core.authorize(caller, scope, command)
                if scope != "authority":
                    assert_authority(self.core.project(scope))
                verify = payload.get("verify_github", False)
                require(type(verify) is bool and (scope != "authority" or not verify), "INPUT_INVALID",
                        "GitHub verification requires a project scope and a boolean flag")
                payload = {"request_id": str(uuid.uuid4()), **payload}
                require(isinstance(payload["request_id"], str) and bool(payload["request_id"].strip()),
                        "INPUT_INVALID", "request_id is required")
                resource_source = self.core.resources.source if self.core.resources is not None else None
                last_valid = self.core.resource_status
                result = self._submit_job(command, payload, caller,
                    lambda: run_doctor(self.home, scope, resource_source, last_valid, verify_github=verify))
            elif command == "database.backup":
                require(caller.role == "operator" and not caller.delegated and payload.get("scope_id") == "authority",
                        "PERMISSION_REQUIRED", "Database backups require operator authority")
                require(payload.keys() == {"scope_id", "request_id"} and isinstance(payload["request_id"], str)
                        and bool(payload["request_id"].strip()), "INPUT_INVALID", "An explicit backup request ID is required")
                from .storage import backup_database
                backup_id = digest([caller.identity, payload["request_id"]])
                result = self._submit_job(command, payload, caller, lambda: backup_database(self.home, backup_id))
            elif command == "recover.github":
                require(caller.role == "operator" and not caller.delegated,
                        "PERMISSION_REQUIRED", "GitHub-only recovery requires operator authority")
                from .recovery_github import recover_from_github, validate_github_recovery
                validate_github_recovery(payload)
                result = self._submit_job(command, payload, caller, lambda: recover_from_github(self.home, payload, caller))
            elif command == stages.CREATE:
                stages.validate_create(payload)
                self.core.authorize(caller, scope, command)
                require(scope != "authority" and caller.role in {"operator", "leader"} and not caller.delegated,
                        "PERMISSION_REQUIRED", "Stage creation requires a project coordinator")
                result = self._submit_job(command, payload, caller, lambda job_id: stages.create(self.home, payload, caller, job_id))
            elif command == "workspace.prepare":
                self.core.authorize(caller, payload["scope_id"], command)
                assert_authority(self.core.project(payload["scope_id"]))
                from .workspaces import prepare_workspace
                from .storage import Store
                def prepare():
                    store = Store(self.home)
                    try:
                        return prepare_workspace(store, payload["scope_id"], payload["task_id"],
                            expected_revision=payload["expected_revision"], branch=payload["branch"],
                            base_commit=payload["base_commit"], expected_run_id=payload.get("run_id"))
                    finally:
                        store.close()
                result = self._submit_job(command, payload, caller, prepare)
            elif command in BRANCH_COMMANDS:
                from .git_push import run_branch_push, run_branch_push_reconcile, validate_branch_payload
                reconcile = command == "branch.push.reconcile"
                validate_branch_payload(business, reconcile=reconcile)
                scope = payload["scope_id"]
                self.core.authorize(caller, scope, command)
                require(scope != "authority", "PERMISSION_REQUIRED", "Branch operations require a project scope")
                self.require_github_authority(scope)
                task = self.core.task(scope, payload["task_id"])
                if caller.delegated or caller.role not in {"operator", "leader"}:
                    require(caller.task_id == task["task_id"] and caller.role == task["role"],
                            "PERMISSION_REQUIRED", "Worker can operate only on its own task branch")
                work = run_branch_push_reconcile if reconcile else run_branch_push
                result = self._submit_job(command, payload, caller, lambda: work(self.home, business, caller))
            elif command in SERIAL_COMMANDS | {"promotion.open", "promotion.open.reconcile"}:
                from .github_runtime import run_github
                if command in SERIAL_COMMANDS:
                    from .serial_integration import validate_serial_payload
                    validate_serial_payload(command, business)
                else:
                    from .release_flow import validate_release_payload
                    validate_release_payload(command, business)
                scope = payload["scope_id"]
                self.core.authorize(caller, scope, command)
                require(scope != "authority", "PERMISSION_REQUIRED", "Protected integration requires a project scope")
                self.require_github_authority(scope)
                result = self._submit_job(command, payload, caller, lambda: run_github(self.home, command, business, caller))
            elif command in QUEUE_COMMANDS:
                from .github_runtime import run_github
                validate_queue_payload(command, business)
                scope = payload["scope_id"]
                self.core.authorize(caller, scope, command)
                require(scope != "authority", "PERMISSION_REQUIRED", "Native merge queue requires a project scope")
                self.require_github_authority(scope)
                result = self._submit_job(command, payload, caller, lambda: run_github(self.home, command, business, caller))
            elif command in VERIFICATION_COMMANDS:
                from .github_runtime import run_github
                validate_verification_payload(command, business)
                scope = payload["scope_id"]
                self.core.authorize(caller, scope, command)
                require(scope != "authority", "PERMISSION_REQUIRED", "Combined verification requires a project scope")
                if command == VERIFICATION_RETRY:
                    require(caller.role == "operator" and not caller.delegated,
                            "PERMISSION_REQUIRED", "An operator must apply the approved verification retry")
                    require(isinstance(payload.get("run_id"), str) and payload["run_id"],
                            "INPUT_INVALID", "Provide the current run ID for verification retry")
                self.require_github_authority(scope)
                result = self._submit_job(command, payload, caller, lambda: run_github(self.home, command, business, caller))
            elif command in {"pr.open", "pr.open.reconcile", "pr.refresh", "pr.complete_ready", "github.capabilities",
                             SYNC, READY, READY_RECONCILE,
                             "review.request", "review.request.reconcile",
                             "artifacts.fetch", "report.submit", "report.validate", "candidate.freeze"
                             } | RELEASE_COMMANDS | CANDIDATE_REVIEW_COMMANDS:
                from .github_runtime import run_github
                if command in {"github.capabilities", "pr.complete_ready"}:
                    if isinstance(scope, str) and scope.strip():
                        self.core.authorize(caller, scope, command)
                    validate_command_payload(command, payload)
                if command in CANDIDATE_REVIEW_COMMANDS:
                    validate_candidate_review_action(command, business)
                    require(isinstance(payload.get("run_id"), str) and bool(payload["run_id"]),
                            "INPUT_INVALID", "Provide the current run ID for Candidate Review")
                if command in {"pr.open.reconcile", "review.request", "review.request.reconcile", SYNC, READY, READY_RECONCILE}:
                    from .github_flow import validate_pr_action
                    validate_pr_action(command, business)
                if command in {SYNC, READY, READY_RECONCILE}:
                    require(isinstance(payload.get("run_id"), str) and bool(payload["run_id"]),
                            "INPUT_INVALID", "Provide the current run ID for the Test PR command")
                if command == "release.smoke.observe":
                    from .release_flow import validate_release_payload
                    validate_release_payload(command, business)
                self.core.authorize(caller, payload["scope_id"], command)
                if command not in {"report.validate", "release.status", "github.capabilities"}:
                    self.require_github_authority(payload["scope_id"])
                if caller.delegated or caller.role not in {"operator", "leader"}:
                    if not (caller.role == "integrate" and not caller.delegated
                            and command in {"github.capabilities", "pr.complete_ready"}):
                        require(payload.get("task_id") == caller.task_id, "PERMISSION_REQUIRED", "Worker may open only its own PR")
                        if command in {READY, READY_RECONCILE}:
                            require(caller.role == "test", "PERMISSION_REQUIRED", "Only the bound Test role can mark its PR ready")
                run_payload = payload if command == "github.capabilities" else business
                work = lambda: run_github(self.home, command, run_payload, caller)
                result = (await self._run_thread(work) if command in {"report.validate", "release.status", "github.capabilities"}
                          else self._submit_job(command, payload, caller, work))
            elif command in {"handoff.authority", "handoff.prepare", "recover.apply",
                             "handoff.keygen", "handoff.export", "handoff.import"}:
                self.core.authorize(caller, payload["scope_id"], command)
                require(caller.role == "operator" and not caller.delegated,
                        "PERMISSION_REQUIRED", "Private handoff requires an operator connection")
                if command in {"handoff.authority", "handoff.keygen", "handoff.import"}:
                    require(payload["scope_id"] == "authority", "PERMISSION_REQUIRED", "Key creation and import use authority scope")
                validate_command_payload(command, payload)
                resource_source = self.core.resources.source if self.core.resources is not None else None
                if command in {"handoff.authority", "handoff.prepare", "recover.apply"}:
                    result = await self._run_thread(self.run_handoff_job, command, payload, caller, resource_source)
                else:
                    result = self._submit_job(command, payload, caller,
                        lambda: self.run_handoff_job(command, payload, caller, resource_source))
            elif command == "setup.github_apps":
                require(caller.role == "operator" and payload["scope_id"] == "authority", "PERMISSION_REQUIRED", "Setup requires operator authority")
                from adapters.github_auth import setup_github_apps
                result = setup_github_apps(names=payload["names"], homepage=payload["homepage"], redirect_url=payload["redirect_url"],
                    organization=payload.get("organization"), app_slugs=payload.get("app_slugs"))
            elif command == PROBE:
                if caller.role == "operator" and not caller.delegated and scope != "authority":
                    raise DeliveryError("PERMISSION_REQUIRED", "resources.probe requires scope_id='authority'",
                                        details={"expected_scope_id": "authority"})
                require(caller.role == "operator" and not caller.delegated and scope == "authority",
                        "PERMISSION_REQUIRED", "Resource probes require operator authority")
                validate_probe(payload)
                result = self.submit_resource_probe(command, payload, caller, [payload["option_id"]])
            elif command == "resources.migrate":
                self.core.authorize(caller, payload["scope_id"], command)
                require(caller.role == "operator" and payload["scope_id"] == "authority", "PERMISSION_REQUIRED", "Only operator may explicitly migrate resources")
                require(self.core.resources is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No resource source")
                from .resources import apply_migration
                result = self._submit_job(command, payload, caller, lambda: apply_migration(payload.get("source", self.core.resources.source),
                    expected_source_digest=payload["expected_source_digest"], backup_dir=self.home / "config-backups", to=payload.get("to", 1)))
            elif command in {"specs.validate", "specs.snapshot"}:
                scope = payload["scope_id"]
                self.core.authorize(caller, scope, command)
                require(caller.role in {"operator", "leader"}, "PERMISSION_REQUIRED", "Leader prepares specification snapshots")
                project = self.core.project(scope)
                assert_authority(project)
                from .git_inputs import validate_git_specs, snapshot_git_specs
                if command == "specs.validate":
                    work = lambda: validate_git_specs(project["workspace"], project["spec_profile"], payload["dimensions"], payload["commit"])
                    result = self._submit_job(command, payload, caller, work)
                else:
                    from .workspaces import registered_checkout_digest
                    decisions = {d["decision_id"]: d for d in self.core.store.find(scope, "decision")}
                    work = lambda: snapshot_git_specs(project["workspace"], project["spec_profile"], payload["dimensions"], payload["official_commit"], payload["changes"], decisions)
                    result = self._submit_job(command, payload, caller, work,
                                              spec_workspace_binding=registered_checkout_digest(project))
            elif command == "project.wait":
                self._wait_connections.add(asyncio.current_task())
                result = await self.project_wait(payload, caller)
            elif command == "task.dispatch":
                result = await self.dispatch(payload, caller)
            elif command == "harness.dispatch":
                if payload.get("wait", True) is True:
                    self._wait_connections.add(asyncio.current_task())
                result = await self.dispatch_harness(payload, caller)
            elif command == "review.evaluate_visual":
                self._wait_connections.add(asyncio.current_task())
                result = await self.evaluate_visual(payload, caller)
            elif command == "task.batch_dispatch":
                result = await self.batch_dispatch(payload, caller)
            elif command == "wave.acquire":
                result = await self.wave_acquire(payload, caller)
            elif command == "lease.release":
                result = await self.lease_release(payload, caller)
            elif command == "wave.start":
                result = self.wave_start(payload, caller)
            elif command == "wave.advance":
                result = await self.wave_advance(payload, caller)
            elif command == "subagent.start":
                result = await self.start(payload, caller)
            elif command == "resources.bootstrap_local":
                from .resource_ops import probe_local_harnesses, resolve_bootstrap_targets
                if not isinstance(scope, str) or not scope.strip():
                    result = self.core.execute(command, payload, caller)
                else:
                    self.core.authorize(caller, scope, command)
                    validate_command_payload(command, payload)
                    previous = self.core.store.db.execute(
                        "SELECT 1 FROM commands WHERE caller=? AND request_id=?",
                        (caller.identity, payload["request_id"]),
                    ).fetchone()
                    preprobed = None
                    if previous is None:
                        if self.core.resources is not None:
                            self.core.refresh_resources()
                        targets, _, _, _ = resolve_bootstrap_targets(self.core, scope, payload, caller)
                        preprobed = await self._run_thread(probe_local_harnesses, targets)
                    result = self.core.execute(command, payload, caller, preprobed=preprobed)
            elif command == "verification.materialize_local":
                from .local_verification import execute_materialize_local
                plan = self.core.prepare_materialize_local(payload, caller)
                result = await self._run_thread(execute_materialize_local, plan)
            elif command in {"project.policy.apply", "verification.local", "wave.collect_and_verify"} or command == "decision.submit" and payload.get("kind") == "project_policy":
                try:
                    result = await self._run_thread(self.run_policy_command, command, payload, caller)
                finally:
                    if command in {"verification.local", "wave.collect_and_verify"}:
                        await self._notify_events()
            else:
                result = self.core.execute(command, payload, caller)
            if command != "project.wait":
                await self._notify_events()
            record = result.get("result", result) if isinstance(result, dict) else None
            binding = fields(record)
            response = {"ok": True, "data": result}
        except (DeliveryError, ValueError, KeyError, TypeError, TimeoutError) as exc:
            if not isinstance(exc, DeliveryError):
                if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str) and identifier(exc.args[0]):
                    key_ptr = "/" + exc.args[0].replace("~", "~0").replace("/", "~1")
                    exc = DeliveryError(
                        "INPUT_INVALID",
                        f"Supply the missing required fields: {key_ptr}",
                        details={"field_path": key_ptr, "missing_fields": [key_ptr]},
                    )
                else:
                    code = getattr(exc, "code", None) or "INPUT_INVALID"
                    exc = DeliveryError(code, public_error(exc, {})["message"], details=getattr(exc, "details", None))
            enrich_input_invalid(exc, command, payload)
            binding = fields(getattr(exc, "details", None))
            response = {"ok": False, "error": public_error(exc, binding)}
            if getattr(exc, "code", None) == "HOME_NOT_PRIVATE":
                response["error"].update(exc.details)
        except Exception as exc:
            binding = fields()
            failure_type = type(exc).__name__
            response = {"ok": False, "error": {"code": "INTERNAL_ERROR", "message": "Controller fault; inspect daemon log",
                                               **binding}}
        finally:
            command_label = identifier(command) if observed_scope else None
            if token_context is not None:
                request_secrets.reset(token_context)
        if command not in ("daemon.health", "metrics.read"):
            summary = {"command": command_label,
                       "status": "SUCCEEDED" if response["ok"] else "FAILED",
                       "duration_ms": round((time.monotonic() - began) * 1000, 3)}
            if not response["ok"]:
                summary["error_code"] = response["error"]["code"]
            if failure_type:
                summary["failure_type"] = failure_type
            if binding["project_id"] is not None:
                self.samples.append({**binding, **summary})
            operation_log("ipc.operation", binding, **summary)
        try:
            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            finally:
                self._wait_connections.discard(asyncio.current_task())
                if stop_requested and self.stop_event is not None:
                    self.stop_event.set()

    def _cancel_open_attempts(self, caller):
        for attempt_scope, attempt in self.core.store.all("attempt"):
            if (
                not stages.attempt_open(attempt)
                or attempt.get("state") == "SUSPECT"
                or attempt.get("execution_mode") == "native_lease"
            ):
                continue
            project = self.core.project(attempt_scope)
            if (
                project.get("control_status") == "RECOVERY_READ_ONLY"
                or project.get("authority_status") in {"RELINQUISHED", "RECOVERY_READ_ONLY"}
            ):
                continue
            if attempt.get("run_id", stages.INITIAL_RUN_ID) != stages.run_id(project):
                continue
            stage = {"run_id": attempt["run_id"]} if "run_id" in attempt else {}
            updated = self.core.execute(
                "subagent.cancel",
                {
                    "scope_id": attempt_scope,
                    **stage,
                    "request_id": f"daemon-stop-cancel:{attempt['attempt_id']}:{attempt['revision']}",
                    "attempt_id": attempt["attempt_id"],
                    "expected_revision": attempt["revision"],
                },
                caller,
            )["result"]
            if updated["invocation"]["mode"] == "cli" and updated["state"] == "CANCEL_REQUESTED":
                folder = self.home / "spool" / updated["attempt_id"]
                request_cancel(
                    folder,
                    confirm_not_started=updated.get("delegated_start") is True
                    and not updated.get("handle")
                    and not updated.get("reconciliation_error"),
                )

    def require_github_authority(self, scope):
        project = self.core.project(scope)
        assert_authority(project)
        require_supported_permission(project)

    def submit_resource_probe(self, command, payload, caller, option_ids):
        status = self.core.resource_status or {}
        return self._submit_job(command, payload, caller, lambda: self.resource_probes.collect(
            payload["configuration_revision"], status.get("snapshot"), option_ids, payload.get("binding_revision")))

    async def maintain_resource_probes(self):
        caller = Caller("controller-resource-probes", "system")
        last_error = None
        while True:
            try:
                bindings = await asyncio.to_thread(read_bindings, self.home)
            except DeliveryError as error:
                if error.code != last_error:
                    operation_log("resources.probe.config_invalid", {"project_id": "authority", "task_id": None,
                                  "operation_id": PROBE}, error_code=error.code)
                last_error = error.code
            else:
                last_error = None
                snapshot = (self.core.resource_status or {}).get("snapshot")
                if not self.stopping and bindings and snapshot is not None:
                    if payload := due_probe(self.core.store, snapshot, bindings, time.time()):
                        self.submit_resource_probe(AUTO_PROBE, payload, caller, payload["option_ids"])
            await asyncio.sleep(CONFIG_CHECK_SECONDS)

    def run_policy_command(self, command, payload, caller):
        source = (self.core.resources.source if command in {"wave.acquire", "wave.collect_and_verify", "lease.release"}
                  and self.core.resources is not None else None)
        track_scope = (
            payload.get("scope_id")
            if command in {"verification.local", "wave.collect_and_verify"} and isinstance(payload, dict)
            else None
        )
        if isinstance(track_scope, str) and track_scope.strip():
            with self._verification_lock:
                self._active_verifications[track_scope] = self._active_verifications.get(track_scope, 0) + 1
        else:
            track_scope = None
        try:
            controller = Controller(self.home, source)
            try:
                return controller.execute(command, payload, caller)
            finally:
                controller.close()
        finally:
            if track_scope is not None:
                with self._verification_lock:
                    remaining = self._active_verifications.get(track_scope, 1) - 1
                    if remaining > 0:
                        self._active_verifications[track_scope] = remaining
                    else:
                        self._active_verifications.pop(track_scope, None)

    def run_handoff_job(self, command, payload, caller, resource_source):
        from .handoff import run_handoff
        resources = None
        if command == "recover.apply" and resource_source is not None:
            from contextlib import closing
            from .resources import ResourceManager
            from .storage import Store
            resources = ResourceManager(resource_source)
            with closing(Store(self.home)) as store:
                Controller.restore_resource_observations(store, resources)
        return run_handoff(self.home, command, payload, caller=caller, resource_manager=resources)

    async def start(self, payload, caller):
        response = self.core.execute("subagent.start", payload, caller)
        if response["result"].get("run_id", stages.INITIAL_RUN_ID) != stages.run_id(self.core.project(payload["scope_id"])):
            return response  # An exact historical replay has no launch authority.
        attempt = self.core.attempt(payload["scope_id"], payload["attempt_id"])
        if attempt["state"] == "STARTING":
            await self.launch_attempt(attempt)
        return response

    def _macos_launch_binding(self, project, attempt, *, register=False):
        require(attempt["project_id"] == project["project_id"]
                and stages.run_id(attempt) == stages.run_id(project) and attempt["epoch"] == project["epoch"],
                "EVIDENCE_STALE", "macOS launch scope belongs to another project authority or run")
        authority = authority_home_binding(self.core.store, register=register)
        if authority is None:
            return None
        return {"version": 1, **authority, "project_id": project["project_id"],
                "run_id": stages.run_id(project), "authority_epoch": project["epoch"]}

    async def launch_attempt(self, attempt):
        from .context import PLACEHOLDER
        scope = attempt["project_id"]
        folder = self.home / "spool" / attempt["attempt_id"]
        status = {"attempt_id": attempt["attempt_id"], "state": attempt["state"]}
        if attempt["state"] != "STARTING" or attempt.get("cancel_requested"):
            return status
        invocation_argv = attempt["invocation"]["argv"]
        protocol_id = attempt.get("terminal_protocol")
        protocol = terminal_protocol(protocol_id)
        matches_protocol = (
            protocol is not None
            and protocol.matches(self.core.harness_observation(attempt["option"]), invocation_argv)
        )
        # Only Linux protocol-backed launches use an isolated exchange dir with `O_EXCL`
        # harvesting (`_harvest_dsh_result`), which preserves preexisting `result.json` and
        # fails closed as `RESULT_INVALID`. Other launches expose `folder / "result.json"`
        # directly via `COCO_RESULT_PATH` and must quarantine a preexisting result instead
        # of launching or silently wedging in `STARTING`.
        uses_exclusive_harvest = sys.platform == "linux" and matches_protocol
        dispatch_blockers = (*(name for name in DISPATCH_MARKERS if name != "result.json"), "cancel")
        if any((folder / name).exists() for name in dispatch_blockers):
            return status
        if not uses_exclusive_harvest and (folder / "result.json").exists():
            self.quarantine(scope, attempt, "Preexisting result.json blocks unconfirmed launch")
            return {"attempt_id": attempt["attempt_id"], "state": "SUSPECT"}
        try:
            require_private_home(self.home)
        except DeliveryError as exc:
            if exc.code != "HOME_NOT_PRIVATE":
                raise
            if not self.home.is_symlink() and self.home.is_dir():
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                with _launch_lock(folder) as acquired:
                    if acquired and not any((folder / name).exists() for name in DISPATCH_MARKERS):
                        write_json(folder / "exit.json", {
                            "attempt_id": attempt["attempt_id"], "exit_code": 127, "failure_class": "EXECUTION_FAILED",
                            "not_started": True, "terminal_confirmed": True, "terminal_proof": PROOF_NOT_STARTED,
                            "finished_at": time.time(),
                        }, sync_directory=True)
            raise
        project = self.core.project(scope)
        assert_authority(project)
        stages.require_current_run(project, attempt.get("run_id", stages.INITIAL_RUN_ID))
        if sys.platform == "darwin":
            binding = self._macos_launch_binding(project, attempt, register=True)
        auxiliary = attempt.get("auxiliary") is True
        task = None if auxiliary else self.core.task(scope, attempt["task_id"])
        require(attempt.get("context_ref"), "CONTEXT_REQUIRED", "Attempt has no frozen context")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_json(folder / "context.json", json.loads(self.core.store.object_get(scope, attempt["context_ref"])))
        wall_seconds = attempt.get("max_execution_wall_seconds") or execution_wall_limit(task) or DEFAULT_CLI_WALL_SECONDS
        argv = invocation_argv
        plan = {"attempt_id": attempt["attempt_id"], "argv": argv,
            "context_ref": attempt["context_ref"],
            "context_placeholder": PLACEHOLDER if attempt["context_transport"] == "argv_inline" else None,
            "cwd": attempt["workspace"], "wall_seconds": wall_seconds,
            "log_limit": project["policy"].get("log_limit_bytes", 1024 * 1024)}
        if matches_protocol:
            plan["terminal_protocol"] = protocol_id
        if adapter := attempt["invocation"].get("adapter"):
            plan["adapter"] = adapter
        env = {key: value for key, value in os.environ.items() if key in RUNNER_ENV_ALLOWLIST}
        if auxiliary:
            record = self.core.store.get(scope, harness_dispatch.KIND, attempt["dispatch_id"])
            plan.update(auxiliary=True, project_id=scope, workspace_root=project["workspace"],
                        cwd_relpath=record["cwd_relpath"], attachment_relpaths=record["attachment_relpaths"],
                        deadline=record["deadline"])
        else:
            stage = {"run_id": attempt["run_id"]} if "run_id" in attempt else {}
            credential = self.core.execute("credential.issue", {"scope_id": scope, **stage, "request_id": _WORKER_TOKEN_REQUEST_PREFIX + attempt["attempt_id"],
                "role": task["role"], "identity": "worker:" + attempt["attempt_id"], "task_id": task["task_id"],
                "attempt_id": attempt["attempt_id"]}, Caller("controller-runner", "operator"))["result"]["token"]
            env.update(COCO_TOKEN=credential, COCO_HOME=str(self.home.resolve()))
        write_json(folder / "plan.json", plan)
        argv = [sys.executable, str(Path(runner_file).resolve()), str(folder.resolve())]
        if sys.platform == "darwin":
            self.macos_launches.add(attempt["attempt_id"])
            try:
                with _launch_lock(folder) as acquired:
                    if not acquired or any((folder / name).exists() for name in dispatch_blockers):
                        return status
                    if not uses_exclusive_harvest and (folder / "result.json").exists():
                        self.quarantine(scope, attempt, "Preexisting result.json blocks unconfirmed launch")
                        return {"attempt_id": attempt["attempt_id"], "state": "SUSPECT"}
                    intent = macos_runner.prepare(folder, [*argv, "--launchd"], write_json, controller_binding=binding)
                await asyncio.to_thread(macos_runner.launch, folder, intent, env)
            except OSError:
                latest = self.core.attempt(scope, attempt["attempt_id"])
                if stages.attempt_active(latest):
                    self.quarantine(scope, latest, "macOS launchd dispatch remains unconfirmed")
            finally:
                self.macos_launches.discard(attempt["attempt_id"])
            return status
        with _launch_lock(folder) as acquired:
            if not acquired or any((folder / name).exists() for name in dispatch_blockers):
                return status
            if not uses_exclusive_harvest and (folder / "result.json").exists():
                self.quarantine(scope, attempt, "Preexisting result.json blocks unconfirmed launch")
                return {"attempt_id": attempt["attempt_id"], "state": "SUSPECT"}
            write_json(folder / "runner-dispatch.json", {
                "attempt_id": attempt["attempt_id"], "dispatched_at": time.time(),
            }, sync_directory=True)
        # The wrapper owns its lifetime after launch. An asyncio subprocess
        # transport can kill its child when the daemon's loop shuts down.
        process = subprocess.Popen(argv, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.children[attempt["attempt_id"]] = process
        return status

    async def reconcile(self):
        if self.core.resources is None:
            await self.reconcile_loop(asyncio.Event())
        else:
            from .config_watch import watch_config
            async with watch_config(self.core.resources.source) as changed:
                await self.reconcile_loop(changed)

    async def reconcile_loop(self, changed):
        while True:
            changed.clear()
            db = self.core.store.db
            cursor = db.execute("SELECT max(seq) FROM events").fetchone()[0]
            self.children = {attempt_id: child for attempt_id, child in self.children.items() if child.poll() is None}
            if self.core.resources is not None:
                self.core.refresh_resources()
            self.core.reclaim_expired_leases()
            for scope, attempt in self.core.store.all("attempt"):
                if attempt.get("auxiliary") and attempt["state"] in harness_dispatch.TERMINAL:
                    if not self.stopping:
                        self._schedule_harness_wakeup(scope, attempt)
                    continue
                if attempt["invocation"]["mode"] != "cli" or not stages.attempt_active(attempt):
                    continue
                try:
                    await self.reconcile_attempt(scope, attempt)
                except (ValueError, OSError, KeyError, TypeError) as exc:
                    if (getattr(exc, "code", None) == "STATE_CONFLICT"
                            or attempt.get("run_id", stages.INITIAL_RUN_ID) != stages.run_id(self.core.project(scope))):
                        continue
                    exit_path = self.home / "spool" / attempt["attempt_id"] / "exit.json"
                    try:
                        receipt = json.loads(exit_path.read_text())
                    except (OSError, ValueError):
                        receipt = None
                    if isinstance(receipt, dict) and receipt.get("terminal_proof") == PROOF_NOT_STARTED:
                        continue
                    self.quarantine(scope, self.core.attempt(scope, attempt["attempt_id"]), public_error(exc, {})["message"])
            if db.execute("SELECT max(seq) FROM events").fetchone()[0] != cursor:
                await self._notify_events()
            try:
                await asyncio.wait_for(changed.wait(), timeout=0.2)
            except TimeoutError:
                pass

    def quarantine(self, scope, attempt, reason):
        if attempt.get("auxiliary"):
            self._scrub_auxiliary_spool(attempt, self.home / "spool" / attempt["attempt_id"])
        if attempt["state"] == "SUSPECT" and attempt.get("reconciliation_error") == reason:
            return
        self.core.store.db.execute("BEGIN IMMEDIATE")
        try:
            attempt.update(state="SUSPECT", reconciliation_error=reason, suspect_diagnostics=suspect_diagnostics(attempt))
            self.core.store.put(scope, "attempt", attempt["attempt_id"], attempt, attempt["revision"])
            binding = correlation(scope, {}, record=attempt)
            if attempt.get("auxiliary"):
                binding["auxiliary"] = True
            self.core.store.event(scope, "attempt.suspect", {"attempt_id": attempt["attempt_id"], "reason": reason, **binding})
            self.core.store.db.execute("COMMIT")
        except BaseException:
            self.core.store.db.execute("ROLLBACK")
            raise

    def _missing_exit_diagnostic(self, folder, exit_info):
        sensitive = (*request_secrets.get(), os.environb.get(b"COCO_TOKEN", b""))
        # Use the original issuance response so redaction also works after a daemon restart.
        issued = self.core.store.db.execute(
            "SELECT json_extract(response, '$.result.token') FROM commands WHERE caller=? AND request_id=?",
            ("controller-runner", _WORKER_TOKEN_REQUEST_PREFIX + folder.name),
        ).fetchone()
        if issued and issued[0]:
            sensitive += (issued[0].encode(),)

        try:
            result_present = stat.S_ISREG((folder / "result.json").lstat().st_mode)
        except OSError:
            result_present = False
        result_status = "present" if result_present else "absent or not a regular file"
        summary = f"Runner exited without exit.json (result.json {result_status})"
        report = [summary]

        fault_bytes = _read_runner_diagnostic(folder / runner.RUNNER_FAULT)
        try:
            fault = json.loads(fault_bytes) if fault_bytes else None
        except (ValueError, RecursionError):
            fault = None
        fault_summary = []
        if isinstance(fault, dict):
            for field in ("stage", "error_type", "error"):
                value = fault.get(field)
                if isinstance(value, str) and value.strip():
                    safe = runner.redact_text(value, sensitive).strip()
                    report.append(f"{runner.RUNNER_FAULT} {field}: {safe}")
                    fault_summary.append(" ".join(safe.split()))

        stderr_bytes = _read_runner_diagnostic(folder / macos_runner.WRAPPER_STDERR, tail=True)
        stderr = runner.redact(stderr_bytes, sensitive).decode("utf-8", errors="replace").strip()
        if stderr:
            report.append(f"{macos_runner.WRAPPER_STDERR}:\n{stderr}")
        report.append(f"{macos_runner.MISSING_EXIT_PROOF}: {runner.redact_text(canonical(exit_info), sensitive)}")
        detail = ": ".join(fault_summary)
        if not detail and stderr:
            detail = " ".join(stderr.splitlines()[-1].split())
        if detail:
            summary += f": {detail[:400]}"
        return summary, "\n".join(report)

    async def reconcile_attempt(self, scope, attempt):
        folder = self.home / "spool" / attempt["attempt_id"]
        if (not self.stopping and attempt.get("execution_mode") == "cli_sandbox" and attempt["state"] == "RESERVED"):
            caller = Caller("controller-runner", "operator")
            attempt = self.core.execute("subagent.start", intent.launch_payload(scope, attempt, "lease-start"), caller)["result"]
        if not self.stopping and attempt.get("delegated_start") and attempt["state"] == "STARTING" and not (folder / "receipt.json").exists():
            await self.launch_attempt(attempt)
            attempt = self.core.attempt(scope, attempt["attempt_id"])
        if attempt["state"] == "CANCEL_REQUESTED" or attempt.get("cancel_requested"):
            request_cancel(folder, confirm_not_started=attempt.get("delegated_start") is True
                           and not attempt.get("handle") and not attempt.get("reconciliation_error"))
        if not folder.exists():
            return
        caller = Caller("controller-runner", "operator")
        stage = {"run_id": attempt["run_id"]} if "run_id" in attempt else {}
        launch_context = None
        if sys.platform == "darwin" and (folder / macos_runner.INTENT).exists():
            binding = self._macos_launch_binding(self.core.project(scope), attempt)
            launch_context = macos_runner.recovery_intent(folder, binding)
            if launch_context is None:
                self.quarantine(scope, attempt, "macOS launch identity remains unconfirmed")
                return
        can_bind = launch_context is None or (launch_context[0] and launch_context[2] is not None)
        awaiting_bind = attempt["state"] == "STARTING" or (
            attempt["state"] == "SUSPECT" and not attempt.get("handle") and launch_context is not None)
        if can_bind and awaiting_bind and (folder / "child.json").exists():
            attempt = self.core.execute("subagent.bind", {"scope_id": scope, **stage, "request_id": "bind-" + attempt["attempt_id"],
                "attempt_id": attempt["attempt_id"], "expected_revision": attempt["revision"], "handle": {"spool": attempt["attempt_id"]}}, caller)["result"]
        if attempt.get("auxiliary"):
            self._scrub_auxiliary_spool(attempt, folder, names=("progress.json",))
        exit_path = folder / "exit.json"
        if not exit_path.exists():
            scope_bound = (folder / macos_runner.SCOPE).exists()
            if (folder / "receipt.json").exists() or scope_bound:
                with (folder / "launch.lock").open("a") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return
                    fcntl.flock(lock, fcntl.LOCK_UN)
                if not exit_path.exists() and not (sys.platform == "darwin" and scope_bound):
                    self.quarantine(scope, attempt, "Wrapper exited without a terminal receipt")
                    return
            elif not exit_path.exists():
                if (folder / macos_runner.INTENT).exists() and attempt["attempt_id"] not in self.macos_launches:
                    self.quarantine(scope, attempt, "macOS launchd dispatch remains unconfirmed")
                elif sys.platform != "darwin" and (folder / "runner-dispatch.json").exists():
                    child = self.children.get(attempt["attempt_id"])
                    if ((child is None or child.poll() is not None)
                            and not exit_path.exists() and not (folder / "receipt.json").exists()):
                        self.quarantine(scope, attempt, "Runner dispatch remains unconfirmed")
                return
        missing_receipt = not exit_path.exists()
        exit_info = None if missing_receipt else json.loads(exit_path.read_text())
        if not missing_receipt and not isinstance(exit_info, dict):
            self.quarantine(scope, attempt, "Process termination receipt is invalid")
            return
        confirmed = not missing_receipt and exit_info.get("terminal_confirmed") is True
        if sys.platform == "linux":
            proof = exit_info.get("terminal_proof")
            no_process = exit_info.get("failure_class") == "CANCELLED_BEFORE_START"
            confirmed = (confirmed and exit_info.get("attempt_id") == attempt["attempt_id"]
                         and (no_process or proof in {PROOF_LINUX_TREE_ENDED, PROOF_NOT_STARTED}))
        elif sys.platform == "darwin":
            if launch_context is not None:
                exit_info = await asyncio.to_thread(macos_runner.confirm_exit, folder, exit_info, write_json,
                                                     intent_context=launch_context, cancelled=attempt.get("cancel_requested") is True)
                if exit_info is macos_runner.WRAPPER_ACTIVE:
                    return
                attempt = self.core.attempt(scope, attempt["attempt_id"])
                if not stages.attempt_active(attempt):
                    return
                confirmed = exit_info is not None
            else:
                confirmed = (confirmed and exit_info.get("terminal_proof") == PROOF_NOT_STARTED
                             and exit_info.get("attempt_id") == attempt["attempt_id"]
                             and exit_info.get("failure_class") in {
                                 "CANCELLED_BEFORE_START", "EXECUTION_FAILED", "START_NOT_CREATED", "CONTEXT_INPUT_INVALID",
                             })
        if not confirmed:
            self.quarantine(scope, attempt, "Process tree termination remains unconfirmed")
            return
        if attempt.get("auxiliary"):
            self._finish_harness_attempt(scope, attempt, folder, exit_info, missing_receipt)
            return
        if missing_receipt:
            error, diagnostic = self._missing_exit_diagnostic(folder, exit_info)
            diagnostic_ref = self.core.store.object_put(scope, diagnostic)
            self.core.execute("subagent.confirm_exit", {"scope_id": scope, **stage, "request_id": "exit-" + attempt["attempt_id"],
                "attempt_id": attempt["attempt_id"], "expected_revision": attempt["revision"], "receipt_missing": True,
                "evidence_ref": str(folder / macos_runner.MISSING_EXIT_PROOF), "failure_class": exit_info.get("failure_class"),
                "error": error, "diagnostic_ref": diagnostic_ref}, caller)
            return
        cancelled = attempt["state"] == "CANCEL_REQUESTED" or attempt.get("cancel_requested")
        failure = exit_info.get("failure_class", "EXECUTION_FAILED")
        trusted_adapter = attempt["invocation"].get("adapter") in ADAPTERS
        if failure in TERMINAL_RESOURCE_FAILURES:
            if cancelled:
                failure = "CANCELLED"
            elif not (exit_info["exit_code"] > 0 and (
                trusted_adapter
                or (sys.platform == "linux" and terminal_protocol(attempt.get("terminal_protocol")) is not None
                    and exit_info.get("terminal_proof") == PROOF_LINUX_TREE_ENDED)
            )):
                failure = "EXECUTION_FAILED"
        if exit_info["exit_code"] == 0 and not exit_info.get("failure_class") and not cancelled:
            manifest = {}
            if not exit_info.get("result_harvest_failed") and (folder / "result.json").exists():
                try:
                    manifest = json.loads((folder / "result.json").read_text())
                except (ValueError, UnicodeError):
                    manifest = {}
            task = self.core.task(scope, attempt["task_id"])
            self.core.execute("task.submit_result", {"scope_id": scope, **stage, "request_id": "result-" + attempt["attempt_id"],
                "attempt_id": attempt["attempt_id"], "expected_revision": task["task_revision"], "manifest": manifest,
                "execution_ended": True, "exit_code": exit_info["exit_code"]}, caller)
        else:
            non_start = {"not_started": True} if (exit_info.get("not_started") is True
                        or exit_info.get("terminal_proof") == PROOF_NOT_STARTED) else {}
            extra = {}
            if isinstance(exit_info.get("error"), str) and exit_info["error"].strip():
                extra["error"] = exit_info["error"]
            if isinstance(exit_info.get("diagnostic_ref"), str) and exit_info["diagnostic_ref"]:
                extra["diagnostic_ref"] = exit_info["diagnostic_ref"]
            self.core.execute("subagent.confirm_exit", {"scope_id": scope, **stage, "request_id": "exit-" + attempt["attempt_id"],
                "attempt_id": attempt["attempt_id"], "expected_revision": attempt["revision"], "exit_code": exit_info["exit_code"],
                "evidence_ref": str(folder / "exit.json"), "failure_class": failure, **non_start, **extra}, caller)

    def _scrub_spool_file(self, path, sensitive):
        if not sensitive:
            return
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            with os.fdopen(os.open(path, flags), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return
                raw = stream.read(max(1024 * 1024 + 65536, min(info.st_size, 8 * 1024 * 1024)))
        except OSError:
            return
        redacted = runner.redact(raw, sensitive)
        if redacted != raw:
            tmp = path.with_name(f".{path.name}.scrub.{os.getpid()}")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            try:
                stream = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with stream as out:
                out.write(redacted)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, path)

    def _scrub_auxiliary_spool(self, attempt, folder, *, names=("stdout.log", "stderr.log", "progress.json")):
        extra_sensitive = self._harness_redactions.get(attempt["attempt_id"], ())
        spool_sensitive = (*runner.environment_secrets(), *extra_sensitive)
        for spool_name in names:
            self._scrub_spool_file(folder / spool_name, spool_sensitive)

    def _finish_harness_attempt(self, scope, attempt, folder, exit_info, missing_receipt):
        cancelled = (attempt.get("cancel_requested") or attempt["state"] == "CANCEL_REQUESTED"
                     or exit_info.get("failure_class") in {"CANCELLED", "CANCELLED_BEFORE_START"})
        failure = exit_info.get("failure_class")
        output = ""
        extra_sensitive = self._harness_redactions.get(attempt["attempt_id"], ())
        visual_review_output = attempt.get("managed_visual_review") is True
        if cancelled:
            status, error, failure = "CANCELLED", None, "CANCELLED"
        elif not missing_receipt and exit_info["exit_code"] == 0 and not failure:
            status, error = "SUCCEEDED", None
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            try:
                with os.fdopen(os.open(folder / "stdout.log", flags), "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise OSError("Invalid output spool file")
                    limit = 1024 * 1024
                    if visual_review_output:
                        policy = self.core.project(scope)["policy"]
                        limit = min(limit, policy.get("log_limit_bytes", limit))
                        # A capped log cannot prove that the JSON was the entire response.
                        if info.st_size >= limit:
                            raise ValueError("Visual reviewer output reached the log limit")
                    output = stream.read(limit).decode("utf-8", errors="strict" if visual_review_output else "replace")
            except (OSError, ValueError):
                status, error, failure = "FAILED", "Managed harness output spool is unreadable", "RESULT_INVALID"
        else:
            status = "FAILED"
            failure = failure or "EXECUTION_FAILED"
            error = exit_info.get("error") or failure
        self._scrub_auxiliary_spool(attempt, folder)
        failure_observation = None
        with _transaction(self.core.store.db, write=True):
            attempt = self.core.attempt(scope, attempt["attempt_id"])
            project = self.core.project(scope)
            assert_authority(project)
            stages.require_current_run(project, attempt["run_id"])
            if not stages.attempt_active(attempt):
                return
            attempt["exit_code"] = exit_info.get("exit_code")
            if exit_info.get("not_started") is True:
                attempt["not_started"] = True
            if attempt.get("cancel_requested") is True:
                status, error, failure, output = "CANCELLED", None, "CANCELLED", ""
            if status == "FAILED" and failure in TERMINAL_RESOURCE_FAILURES and self.core.resources is not None:
                failure_observation = self.core.resources.failure_observation(
                    attempt["option_id"], failure, source="execution:" + attempt["attempt_id"])
                arguments = {key: failure_observation[key] for key in ("option_id", "failure", "source", "checked_at", "retry_at")}
                self.core.store.put("authority", "resource_failure", attempt["attempt_id"], {"arguments": arguments}, None)
            harness_dispatch.finish(
                self.core, scope, attempt, status=status, output=output, error=error,
                failure_class=failure, extra_sensitive=extra_sensitive,
            )
        self._harness_redactions.pop(attempt["attempt_id"], None)
        if failure_observation is not None:
            self.core.resources.publish_failure(failure_observation)

    async def serve(self):
        socket = self.home / "delivery.sock"
        # Lock ownership proves no live daemon owns this stale socket.
        if socket.exists():
            socket.unlink()
        server = await asyncio.start_unix_server(self.handle, path=str(socket), limit=MAX_FRAME)
        self._server = server
        for scope, job in self.core.store.all("wave_job"):
            self._schedule_wave_job(scope, job["wave_job_id"])
        socket.chmod(0o600)
        stop = asyncio.Event()
        self.stop_event = stop
        loop = asyncio.get_running_loop()

        def request_stop():
            self.stopping = True
            stop.set()
            loop.create_task(self._notify_events())

        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, request_stop)
        tasks = [asyncio.create_task(self.reconcile()), asyncio.create_task(stop.wait())]
        if self.core.resources is not None:
            tasks.append(asyncio.create_task(self.maintain_resource_probes()))
        try:
            async with server:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
        finally:
            self.stopping = True
            await self._notify_events()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            pending = list(self.jobs.running) + list(self.inflight) + list(self._wait_connections)
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            self.core.close()
            socket.unlink(missing_ok=True)
            self.lock.close()


def main():
    parser = argparse.ArgumentParser(description="Run the local delivery daemon with a private 0700 state directory.")
    parser.add_argument("--home", type=Path, default=default_home(),
                        help="Private, owner-only 0700 state directory. Set permissions with chmod 700 <HOME>.")
    parser.add_argument("--resources", type=Path, default=Path.home() / ".agent" / "resources" / "orchestrator.json")
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("POSIX daemon supported; Windows transport is not yet verified")
    try:
        asyncio.run(Daemon(args.home, args.resources).serve())
    except DeliveryError as error:
        message = str(error)
        if error.code == "HOME_NOT_PRIVATE":
            message += f". Use a private directory you own and run chmod 700 {quote(str(args.home))}"
        elif error.code == "HOME_TCC_RESTRICTED":
            message += ". " + error.details["recoverable_action"]
        print(f"{error.code}: {' '.join(message.splitlines())}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
