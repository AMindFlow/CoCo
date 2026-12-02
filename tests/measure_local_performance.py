"""Opt-in NFR-01/02 measurements. Run with pytest -s tests/measure_local_performance.py."""

import asyncio
import json
import math
import platform
import sqlite3
import time
from collections import deque
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from cli.client import connection_token, request
from test_controller_contract import task
from test_execution_contract import start_arguments, start_daemon_with_fault
from test_handoff_contract import handoff_job
from test_transport_contract import LocalDelivery, register_project


WARMUP = 10
SAMPLES = 100
CLI_SAMPLES = 5
OPERATIONS = ("task.submit_result", "project.status", "events.read")


TRANSACTION_OBSERVER = """
import sqlite3, sys, time
from pathlib import Path
from contextvars import ContextVar

log = Path(sys.argv.pop(1))
observe = ContextVar('observe', default=False)
connect = sqlite3.connect

class MeasuredConnection(sqlite3.Connection):
    def execute(self, sql, *args):
        statement = sql.upper()
        if not observe.get() or statement not in {'BEGIN IMMEDIATE', 'COMMIT', 'ROLLBACK'}:
            return super().execute(sql, *args)
        began_call = time.perf_counter_ns()
        result = super().execute(sql, *args)
        completed = time.perf_counter_ns()
        if statement == 'BEGIN IMMEDIATE':
            assert self.in_transaction
            self.measurement = (began_call, completed)
        if statement in {'COMMIT', 'ROLLBACK'} and getattr(self, 'measurement', None):
            assert not self.in_transaction
            sent, acquired = self.measurement
            self.measurement = None
            with log.open('a', encoding='utf-8') as f:
                f.write(f'{statement} {acquired - sent} {completed - acquired}\\n')
        return result

sqlite3.connect = lambda *a, **kw: connect(*a, **kw, factory=MeasuredConnection)
from controller.core import Controller
from controller.daemon import main

execute = Controller.execute
def dispatch(self, command, payload, caller):
    flag = observe.set(command == 'task.submit_result')
    try:
        return execute(self, command, payload, caller)
    finally:
        observe.reset(flag)
Controller.execute = dispatch
main()
"""


ASYNC_GATES = """
import json, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import local
from urllib.parse import urlsplit
from adapters import github, github_auth
from controller import doctor, handoff
from controller.daemon import main
from controller.storage import Store

folder = Path(sys.argv.pop(1))
def wait_until_released(name):
    (folder / (name + '.entered')).touch()
    deadline = time.monotonic() + 15
    while not (folder / (name + '.release')).exists():
        if time.monotonic() > deadline:
            raise TimeoutError(name)
        time.sleep(.01)

run_doctor = doctor.run_doctor
def controlled_doctor(*args, **kwargs):
    wait_until_released('doctor')
    return run_doctor(*args, **kwargs)
doctor.run_doctor = controlled_doctor

export = handoff.export_project
def controlled_export(*args, **kwargs):
    wait_until_released('handoff.export')
    return export(*args, **kwargs)
handoff.export_project = controlled_export

stores = local()
open_store, close_store = Store.__init__, Store.close
def track_open(self, root):
    open_store(self, root)
    if not hasattr(stores, 'opened'):
        stores.opened = set()
    stores.opened.add(self)
def track_close(self):
    close_store(self)
    stores.opened.discard(self)
Store.__init__, Store.close = track_open, track_close

def github_http(method, url, headers, body):
    route = urlsplit(url)
    assert route.netloc == 'api.github.com' and route.scheme == 'https'
    assert stores.opened, 'The HTTP boundary must observe the recovery Store'
    assert all(not store.db.in_transaction for store in stores.opened), 'GitHub HTTP started inside a database transaction'
    with (folder / 'verified-http-requests').open('a', encoding='utf-8') as report:
        report.write(f'{method} {route.path}\\n')
    if method == 'POST':
        assert route.path == '/app/installations/17/access_tokens'
        assert json.loads(body) == {'repository_ids': [123], 'permissions': {'contents': 'read', 'pull_requests': 'read'}}
        response = {'token': 'fixture-read-token', 'expires_at': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                    'permissions': {'contents': 'read', 'pull_requests': 'read'}, 'repository_selection': 'selected',
                    'repositories': [{'id': 123}]}
        return 201, {}, json.dumps(response).encode()
    assert method == 'GET' and headers['Authorization'] == 'Bearer fixture-read-token'
    if route.path == '/repositories/123':
        wait_until_released('recover.github')
        response = {'id': 123, 'owner': {'login': 'example'}, 'name': 'repo'}
    else:
        assert route.path == '/repos/example/repo/git/ref/heads/main'
        response = {'ref': 'refs/heads/main', 'object': {'type': 'commit', 'sha': 'a' * 40}}
    return 200, {}, json.dumps(response).encode()

github._http = github_auth._http = github_http
github_auth._jwt = lambda *args: 'fixture-jwt'
main()
"""


@pytest.fixture
def measurement_home(tmp_path, monkeypatch):
    monkeypatch.delenv("COCO_TOKEN", raising=False)
    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({"g": {"maxConcurrent": 20,
        "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}}}), encoding="utf-8")
    with TemporaryDirectory(prefix="cc-perf-") as folder:
        daemon = LocalDelivery(Path(folder), tmp_path, resources)
        try:
            yield daemon
        finally:
            daemon.close()


class Requests:
    def __init__(self, daemon):
        self.daemon = daemon
        self.token = connection_token(daemon.home)
        self.sequence = count(1)

    def write_payload(self, scope, **data):
        return {"scope_id": scope, "request_id": f"measure-{next(self.sequence)}", **data}

    async def call(self, command, payload):
        return await asyncio.wait_for(request(command, payload, home=self.daemon.home, token=self.token), timeout=10)

    async def write(self, command, scope, **data):
        reply = await self.call(command, self.write_payload(scope, **data))
        assert reply["accepted"] is True
        return reply


@dataclass
class Project:
    scope: str
    task_count: int
    session: str
    manifest: dict
    outputs: list[str]
    events: deque


async def prepare(client, project_count, tasks_per_project, submissions):
    await client.call("resources.observe", client.write_payload("authority",
        observation={"signal": "HOST_EXPOSED", "source": "measurement-fixture", "harness": "fixture"}))
    projects = []
    for index in range(project_count):
        scope = f"measure-project-{index}"
        workspace = client.daemon.workspace / scope
        workspace.mkdir()
        tasks = [task(f"task-{i}") for i in range(tasks_per_project)]
        await client.write("project.register", scope, expected_absent=True, repository_id=scope, name=scope,
                           workspace=str(workspace), target_branch="main", policy={})
        await client.write("baseline.confirm", scope, expected_revision=0,
                           baseline={"requirements": ["Local performance fixture."]},
                           raw_message="Approve the local measurement fixture.", actor_id="fixture-user")
        view = await client.call("project.status", {"scope_id": scope})
        await client.write("plan.commit", scope, expected_revision=0, baseline_ref=view["project"]["baseline_ref"], tasks=tasks)
        await client.write("run.start", scope, expected_revision=0)
        session = f"inbox-{index}"
        await client.write("session.bind", scope, session_id=session, harness="fixture", capabilities={})

        task_id = tasks[0]["task_id"]
        candidates = await client.call("resources.candidates", {"scope_id": scope, "role": "test", "config_groups": ["g"]})
        chain = (await client.write("subagent.plan_chain", scope, task_id=task_id, expected_revision=1, config_groups=["g"],
                                    ordered_option_ids=[candidates["candidates"][0]["option_id"]],
                                    selection_reason="Reserve a measurement fixture attempt."))["result"]
        reserved = (await client.write("subagent.reserve", scope, task_id=task_id, expected_revision=1,
            chain_id=chain["chain_id"], requested_model="fixture", requested_effort="high",
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}))["result"]
        begun = (await client.write("subagent.begin", scope, **start_arguments(reserved)))["result"]
        running = (await client.write("subagent.bind", scope, attempt_id=begun["attempt_id"], expected_revision=begun["revision"],
                                     handle=f"fixture:measurement-{index}"))["result"]
        assert running["state"] == "RUNNING"
        current = await client.call("project.status", {"scope_id": scope})
        assert current["project"]["state"] == "EXECUTING" and len(current["tasks"]) == tasks_per_project
        work = next(item for item in current["tasks"] if item["task_id"] == task_id)
        manifest = {"schema_version": 1, "project_id": scope, "task_id": task_id, "attempt_id": running["attempt_id"],
                    "task_revision": work["task_revision"], "task_brief_digest": work["brief_digest"],
                    "authority_epoch": current["project"]["epoch"], "outcome": "OUTPUT_READY"}

        outputs = []
        for sample in range(index, submissions, project_count):
            evidence = await client.write("object.put", scope, content=f"Fixture result {scope} / {sample}")
            outputs.append(evidence["result"]["object_ref"])
        assert len(outputs) == len(set(outputs))
        initial = await client.call("events.read", {"scope_id": scope, "session_id": session, "limit": 500})
        assert initial
        projects.append(Project(scope, tasks_per_project, session, manifest, outputs[::-1],
                                deque((item["seq"] for item in initial), maxlen=32)))
    return projects


def stats(samples, threshold=None):
    values = sorted(samples)
    return {"n": len(values), "p50_ms": values[math.ceil(.50 * len(values)) - 1] / 1e6,
            "p95_ms": values[math.ceil(.95 * len(values)) - 1] / 1e6, "max_ms": values[-1] / 1e6,
            **({"at_or_above_goal": sum(value >= threshold * 1e6 for value in values)} if threshold is not None else {})}


async def round_trip(client, project, tick, invoke):
    scope = project.scope
    attempt_id = project.manifest["attempt_id"]
    output_ref = project.outputs.pop()
    manifest = {**project.manifest, "outputs": [{"kind": "object", "ref": output_ref}]}
    reply = await invoke("task.submit_result", client.write_payload(scope, attempt_id=attempt_id,
                         expected_revision=manifest["task_revision"], manifest=manifest))
    assert reply["accepted"] is True and reply["result"]["state"] == "OUTPUT_READY"
    assert reply["result"]["required_object_refs"] == [output_ref]
    view = await invoke("project.status", {"scope_id": scope})
    assert view["project"]["project_id"] == scope and len(view["tasks"]) == project.task_count
    work = next(item for item in view["tasks"] if item["task_id"] == manifest["task_id"])
    current_attempt = next(item for item in view["attempts"] if item["attempt_id"] == attempt_id)
    assert work["state"] == "OUTPUT_READY" and work["required_object_refs"] == [output_ref]
    assert current_attempt["state"] == "RUNNING" and current_attempt.get("terminal_confirmed") is not True
    cursor = project.events[0]
    items = await invoke("events.read", {"scope_id": scope, "session_id": project.session, "cursor": cursor, "limit": 50})
    event_sequence = reply["events_cursor"]
    assert any(event["seq"] == event_sequence and event["kind"] == "task.submit_result"
               and event["data"]["project_id"] == scope for event in items), (scope, tick, items)
    project.events.append(event_sequence)


async def measure(daemon, project_count, tasks_per_project, *, socket_timings):
    client = Requests(daemon)
    rounds = WARMUP + SAMPLES + (CLI_SAMPLES if socket_timings else 0)
    projects = await prepare(client, project_count, tasks_per_project, rounds)
    socket_samples = {name: [] for name in OPERATIONS}
    cli_samples = {name: [] for name in OPERATIONS}

    async def socket_call(command, payload):
        start = time.perf_counter_ns()
        result = await client.call(command, payload)
        elapsed = time.perf_counter_ns() - start
        if socket_timings and tick >= WARMUP:
            socket_samples[command].append(elapsed)
        return result

    async def cli_call(command, payload):
        start = time.perf_counter_ns()
        result = daemon.cli_process(command, payload)
        elapsed = time.perf_counter_ns() - start
        assert result.returncode == 0, result.stderr
        parsed = json.loads(result.stdout)
        cli_samples[command].append(elapsed)
        return parsed

    for tick in range(rounds):
        project = projects[tick % project_count]
        invoke = socket_call if tick < WARMUP + SAMPLES else cli_call
        await round_trip(client, project, tick, invoke)
    return socket_samples, cli_samples


@pytest.mark.parametrize(("projects", "tasks_per_project"), [(1, 1), (20, 5)], ids=["idle", "20-projects-100-tasks"])
def test_socket_and_cli_latency(measurement_home, projects, tasks_per_project):
    daemon = measurement_home
    daemon.start()
    socket, cli = asyncio.run(measure(daemon, projects, tasks_per_project, socket_timings=True))
    assert all(len(samples) == SAMPLES for samples in socket.values())
    assert all(len(samples) == CLI_SAMPLES for samples in cli.values())
    observation = {"projects": projects, "registered_tasks": projects * tasks_per_project, "in_flight_requests": 1,
                   "warmup_rounds": WARMUP, "failed_requests": 0, "python": platform.python_version(),
                   "platform": platform.platform(), "sqlite": sqlite3.sqlite_version,
                   "socket_round_trip": {command: stats(samples) for command, samples in socket.items()},
                   "cli_full_process": {command: stats(samples) for command, samples in cli.items()}}
    print("NFR-01 latency", json.dumps(observation, sort_keys=True))
    assert all(operation["p95_ms"] < 1000 for operation in observation["socket_round_trip"].values()), observation


def test_task_submit_write_transaction_timing(measurement_home):
    daemon = measurement_home
    journal = daemon.workspace / "write-transactions.log"
    start_daemon_with_fault(daemon, TRANSACTION_OBSERVER, str(journal))
    asyncio.run(measure(daemon, 20, 5, socket_timings=False))
    transactions = [line.split() for line in journal.read_text(encoding="utf-8").splitlines()]
    assert len(transactions) == WARMUP + SAMPLES and all(kind == "COMMIT" for kind, _, _ in transactions)
    steady = transactions[WARMUP:]
    print("NFR-02 write transaction", json.dumps({"command": "task.submit_result", "projects": 20, "registered_tasks": 100,
        "failed_transactions": 0, "begin_immediate_call": stats([int(lock) for _, lock, _ in steady]),
        "after_lock_through_commit": stats([int(held) for _, _, held in steady], threshold=50)}, sort_keys=True))


def test_long_operations_return_handles_before_the_work_finishes(measurement_home):
    daemon = measurement_home
    folder = daemon.workspace
    apps = daemon.home / "github-apps.json"
    apps.write_text(json.dumps({"schema_version": 1, "apps": {"leader": {"app_id": 4, "installation_id": 17,
        "private_key_path": "not-used-by-fixture", "repository_ids": [123],
        "permissions": {"contents": "read", "pull_requests": "read"}}}}), encoding="utf-8")
    apps.chmod(0o600)
    start_daemon_with_fault(daemon, ASYNC_GATES, str(folder))
    register_project(daemon, "alpha")
    project = daemon.cli("project.status", scope_id="alpha")["project"]
    key_file = folder / "handoff.key"
    exported = folder / "handoff.coco"
    key_job = handoff_job(daemon, "handoff.keygen", scope_id="authority", request_id="async-key", key_file=str(key_file))
    assert key_job["status"] == "SUCCEEDED", key_job
    cases = [("doctor", "alpha", {}), ("handoff.export", "alpha", {"expected_revision": project["revision"],
              "destination": str(exported), "key_file": str(key_file)}),
             ("recover.github", "authority", {"target_project_id": "recovered", "repository_id": "123",
              "target_branch": "main", "expected_absent": True})]
    observed = {}
    for command, scope, data in cases:
        started = time.perf_counter_ns()
        accepted = daemon.cli(command, scope_id=scope, request_id=f"async-{command}", **data)
        returned = time.perf_counter_ns()
        assert accepted["accepted"] is True and accepted["job_id"]
        entered, release = folder / f"{command}.entered", folder / f"{command}.release"
        deadline = time.monotonic() + 8
        try:
            while not entered.exists():
                assert time.monotonic() < deadline, f"Real {command} job did not reach the test gate"
                time.sleep(.01)
            assert not release.exists()
            status = daemon.cli("job.status", scope_id=scope, job_id=accepted["job_id"])
            assert status["status"] == "RUNNING", status
        finally:
            release.touch()
        deadline = time.monotonic() + 8
        while True:
            status = daemon.cli("job.status", scope_id=scope, job_id=accepted["job_id"])
            if status["status"] != "RUNNING":
                break
            assert time.monotonic() < deadline, status
        assert status["status"] == "SUCCEEDED", status
        observed[command] = {"handle_while_blocked": True, "terminal": status["status"],
                             "cli_submit_ms": (returned - started) / 1e6}
    assert exported.read_bytes().startswith(b"CoCoProjectExport\x01")
    assert daemon.cli("project.status", scope_id="recovered")["project"]["authority_status"] == "RECOVERY_READ_ONLY"
    http = (folder / "verified-http-requests").read_text(encoding="utf-8").splitlines()
    assert {"POST /app/installations/17/access_tokens", "GET /repositories/123", "GET /repos/example/repo/git/ref/heads/main"} <= set(http)
    observed["recover.github"]["http_calls_outside_transaction"] = len(http)
    print("NFR-01 asynchronous handles", json.dumps(observed, sort_keys=True))
