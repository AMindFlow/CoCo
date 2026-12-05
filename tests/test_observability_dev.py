"""Exercise the correlated operation projection and scoped metrics over IPC."""

import asyncio
import json
import subprocess
import sys
import time

from test_execution_contract import ExecutionProject, start_arguments
from test_transport_contract import local_delivery, issue_leader_credential


def test_daemon_correlates_task_events_errors_logs_and_project_metrics(local_delivery):
    project = ExecutionProject(local_delivery, local_delivery.workspace)
    attempt = project.write("subagent.reserve", **project.reservation(project.chain(),
        {"mode": "native", "tool": "fixture-native", "arguments": {}}))
    attempt_id = attempt["attempt_id"]
    binding = {"project_id": "alpha", "task_id": "work", "operation_id": attempt_id}

    event = next(item for item in project.read("events.read") if item["kind"] == "subagent.reserve")
    assert all(event["data"][key] == value for key, value in binding.items())
    stale = project.payload(**(start_arguments(attempt) | {"expected_revision": 1234}))
    rejected = subprocess.run([sys.executable, "-m", "cli.main", "--home", str(local_delivery.home),
        "subagent.begin", "--payload", json.dumps(stale)], capture_output=True, text=True, check=False)
    assert rejected.returncode != 0
    error = json.loads(rejected.stderr)["error"]
    assert error["code"] == "STATE_CONFLICT"
    assert all(error[key] == value for key, value in binding.items())

    token = issue_leader_credential(local_delivery, "alpha")
    async def metrics():
        async with local_delivery.mcp(token) as session:
            allowed = await session.call_tool("delivery_command", {"command": "metrics.read",
                "payload": {"scope_id": "alpha", "operation_id": attempt_id, "task_id": "work"}})
            denied = await session.call_tool("delivery_command", {"command": "metrics.read",
                "payload": {"scope_id": "authority"}})
            assert denied.isError
            assert not allowed.isError
            return json.loads(allowed.content[0].text)["samples"]
    samples = asyncio.run(metrics())
    assert [(item["command"], item["status"]) for item in samples] == [
        ("subagent.reserve", "SUCCEEDED"), ("subagent.begin", "FAILED")]
    assert all(item["duration_ms"] >= 0 and all(item[key] == value for key, value in binding.items()) for item in samples)

    entries = [json.loads(line) for line in local_delivery.log.read_text().splitlines() if line.startswith("{")]
    assert any(entry.get("command") == "subagent.begin" and entry.get("error_code") == "STATE_CONFLICT"
               and all(entry[key] == value for key, value in binding.items()) for entry in entries)


def test_smoke_observation_preflight_failure_is_definite_in_outer_job(local_delivery):
    project = ExecutionProject(local_delivery, local_delivery.workspace)
    held = local_delivery.cli("release.smoke.observe", **project.payload(candidate_id="candidate",
        expected_revision=1, workflow_run_id=1, run_attempt=1, artifact_id=1))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        observed = project.read("job.status", job_id=held["job_id"])
        if observed["status"] != "RUNNING":
            break
        time.sleep(0.02)
    assert observed["status"] == "FAILED"
    assert observed["error"]["code"] == "GITHUB_REPOSITORY_UNBOUND"
    assert observed["error"]["project_id"] == "alpha"
    assert observed["error"]["operation_id"] == held["job_id"]
