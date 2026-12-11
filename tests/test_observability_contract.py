"""NFR-04 checks through a real CLI process, daemon and scoped MCP session."""

import asyncio
from contextlib import closing
import json
import sys

import pytest

from cli.client import request
from controller.errors import DeliveryError
from controller.storage import Store, digest
from test_execution_contract import ExecutionProject, start_arguments
from test_transport_contract import issue_leader_credential, local_delivery, register_project


def test_runner_redacts_known_and_named_secrets_across_child_writes(local_delivery):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    worker = r"""
import hashlib
import os
from pathlib import Path
import sys
import time

def write_split(stream, *chunks):
    for chunk in chunks:
        stream.write(chunk)
        stream.flush()
        time.sleep(0.12)

credential = os.environ["COCO_TOKEN"]
Path("logged-credential-digest").write_text(hashlib.sha256(
    ('"' + credential + '"').encode()).hexdigest())
write_split(sys.stdout, "before worker credential: " + credential[:9],
    credential[9:23], credential[23:] + " after worker credential\n")
write_split(sys.stderr, "begin diagnostic api_", "key=synthetic-api-",
    "key-material\nend diagnostic\n")
print("fetch https://fixture-user:synthetic-url-password@example.invalid/repo",
    file=sys.stderr, flush=True)
"""
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", worker], "harness_family": "fixture"}
    reservation = project.reservation(project.chain(), invocation)
    reserved = project.write("subagent.reserve", **reservation)
    project.write("subagent.start", **start_arguments(reserved))
    terminal = project.wait_for_attempt(reserved["attempt_id"], {"FAILED"})
    assert terminal["terminal_confirmed"]

    expected = (daemon.workspace / "logged-credential-digest").read_text()
    with closing(Store(daemon.home)) as store:
        credentials = store.find("authority", "credential")
        assert any(row["token_digest"] == expected for row in credentials)

    spool = daemon.home / "spool" / reserved["attempt_id"]
    out = (spool / "stdout.log").read_text()
    err = (spool / "stderr.log").read_text()
    prefix = "before worker credential: "
    suffix = " after worker credential\n"
    context_preserved = out.startswith(prefix) and out.endswith(suffix)
    credential_exposed = digest(out.removeprefix(prefix).removesuffix(suffix)) == expected
    assert context_preserved, "Non-secret stdout context was lost"
    assert not credential_exposed, "Worker credential leaked to spool"
    assert "synthetic-api-key-material" not in err
    assert "synthetic-url-password" not in err
    assert "begin diagnostic" in err and "end diagnostic" in err and "example.invalid/repo" in err


def test_scoped_errors_and_metrics_identify_the_same_task_operation(local_delivery):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    register_project(daemon, "beta")
    alpha = issue_leader_credential(daemon, "alpha")
    beta = issue_leader_credential(daemon, "beta")
    invocation = {"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"}
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    starting = project.write("subagent.begin", **start_arguments(held))
    worker = project.write("credential.issue", role="test", identity="telemetry-worker",
                           task_id="work", attempt_id=starting["attempt_id"])["token"]

    submitted = {"scope_id": "alpha", "task_id": "missing-task", "request_id": "lookup-via-cli"}
    failed = daemon.cli_process("task.get", submitted)
    assert failed.returncode != 0
    error = json.loads(failed.stderr)["error"]
    assert {key: error[key] for key in ("code", "project_id", "task_id", "operation_id")} == {
        "code": "NOT_FOUND", "project_id": "alpha", "task_id": "missing-task", "operation_id": "lookup-via-cli",
    }
    daemon.cli("project.status", scope_id="beta", request_id="beta-observation")

    async def exercise():
        async def call(session, command, payload):
            return await session.call_tool("delivery_command", {"command": command, "payload": payload})

        async with asyncio.timeout(12), daemon.mcp(alpha) as session:
            invalid = await call(session, "task.get", submitted | {"request_id": "lookup-via-mcp"})
            assert invalid.isError
            message = " ".join(block.text for block in invalid.content)
            error, _ = json.JSONDecoder().raw_decode(message[message.index("{"):])
            assert {key: error[key] for key in ("code", "project_id", "task_id", "operation_id")} == {
                "code": "NOT_FOUND", "project_id": "alpha", "task_id": "missing-task", "operation_id": "lookup-via-mcp",
            }

            selected = await call(session, "metrics.read", {
                "scope_id": "alpha", "task_id": "missing-task", "operation_id": "lookup-via-mcp", "limit": 5,
            })
            assert not selected.isError
            result = json.loads(selected.content[0].text)
            assert result["scope_id"] == "alpha"
            [sample] = result["samples"]
            assert (sample["command"], sample["project_id"], sample["task_id"], sample["operation_id"]) == (
                "task.get", "alpha", "missing-task", "lookup-via-mcp",
            )
            assert sample["status"] == "FAILED" and sample["error_code"] == "NOT_FOUND"
            assert sample["duration_ms"] >= 0
            assert (await call(session, "metrics.read", {"scope_id": "authority"})).isError
            assert (await call(session, "metrics.read", {"scope_id": "beta"})).isError

        for token in (beta, worker):
            async with asyncio.timeout(8), daemon.mcp(token) as session:
                assert (await call(session, "metrics.read", {"scope_id": "alpha"})).isError

        with pytest.raises(DeliveryError) as rejected:
            await request(alpha, {"scope_id": "alpha", "request_id": "malformed-command"},
                          home=daemon.home, token=alpha)
        assert rejected.value.code == "COMMAND_UNSUPPORTED"

    asyncio.run(exercise())
    authority = daemon.cli("metrics.read", scope_id="authority", limit=100)
    assert authority["scope_id"] == "authority"
    assert all(sample["project_id"] not in {"alpha", "beta"} for sample in authority["samples"])
    log = daemon.log.read_text()
    credential_logged = any(token in log for token in (alpha, beta, worker))
    assert not credential_logged, "A connection credential appeared in the operation log"
    summaries = [json.loads(line) for line in log.splitlines() if line.startswith("{")]
    [entry] = [item for item in summaries if item.get("operation_id") == "lookup-via-mcp"]
    assert (entry["project_id"], entry["task_id"], entry["status"], entry["error_code"]) == (
        "alpha", "missing-task", "FAILED", "NOT_FOUND",
    )
