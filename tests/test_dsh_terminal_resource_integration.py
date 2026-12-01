"""Official DSH Linux integration and separate synthetic protocol fixtures."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

import pytest

from test_controller_contract import task
from test_execution_contract import ExecutionProject, start_arguments
from test_transport_contract import LocalDelivery, local_delivery, register_project


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="The DSH Runner contract requires Linux process-tree proof")

DSH_VERSION = "0.2.2-rc.5"
DSH_KEY = "coco-loopback-fixture-key"
SUCCESS_EVENTS = (
    {"type": "message_start", "message": {"id": "msg_fixture", "model": "deepseek-chat",
                                             "usage": {"input_tokens": 1, "output_tokens": 0}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0,
     "delta": {"type": "text_delta", "text": "fixture success"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
    {"type": "message_stop"},
)


@pytest.fixture
def dsh_provider():
    calls = []
    statuses = []
    tool_commands = []
    tool_results = []

    def event_response(events):
        return [(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n").encode() for event in events]

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
            request = json.loads(body)
            has_tool_result = False
            for message in request.get("messages", []):
                for block in message.get("content", []) if isinstance(message.get("content"), list) else []:
                    if block.get("type") == "tool_result":
                        has_tool_result = True
                        text = " ".join(item.get("text", "") for item in block.get("content", [])
                                        if isinstance(item, dict) and item.get("type") == "text")
                        tool_results.append({"is_error": block.get("is_error", False),
                                             "text": text.replace(DSH_KEY, "<fixture-key>")[:1200]})
            fallback = "COCO_FIXTURE_RUN_FALLBACK" in body
            status = 200 if fallback else (statuses[0] if statuses else 401)
            calls.append({"path": self.path,
                          "authorized": self.headers.get("x-api-key") == DSH_KEY
                          or self.headers.get("Authorization") == f"Bearer {DSH_KEY}",
                          "fallback": fallback, "status": status})
            self.send_response(status)
            if status == 200:
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if fallback and not has_tool_result:
                    events = (
                        {"type": "message_start", "message": {"id": "msg_tool", "model": "deepseek-chat",
                                                                 "usage": {"input_tokens": 1, "output_tokens": 0}}},
                        {"type": "content_block_start", "index": 0,
                         "content_block": {"type": "tool_use", "id": "toolu_fixture", "name": "bash", "input": {}}},
                        {"type": "content_block_delta", "index": 0,
                         "delta": {"type": "input_json_delta", "partial_json": json.dumps({
                             "description": "Write the CoCo result manifest", "command": tool_commands[0],
                         })}},
                        {"type": "content_block_stop", "index": 0},
                        {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                         "usage": {"output_tokens": 1}},
                        {"type": "message_stop"},
                    )
                else:
                    events = SUCCESS_EVENTS
                for chunk in event_response(events):
                    self.wfile.write(chunk)
            else:
                self.send_header("Content-Type", "application/json")
                body = json.dumps({"type": "error", "error": {
                    "type": "authentication_error" if status == 401 else "rate_limit_error",
                    "message": "loopback fixture rejection",
                }}).encode()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/anthropic", calls, statuses, tool_commands, tool_results
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture
def dsh_delivery(tmp_path, dsh_provider):
    dsh = shutil.which("dsh")
    assert dsh, "Install the pinned official @deepseek-ai/dsh@0.2.2-rc.5 package on Linux before this contract suite"
    version = subprocess.run([dsh, "--version"], capture_output=True, text=True, timeout=10, check=True)
    assert version.stdout.strip() == DSH_VERSION

    origin, calls, statuses, tool_commands, tool_results = dsh_provider
    dsh_home = Path.home() / ".dsh"
    dsh_home.mkdir(exist_ok=True)
    assert not (dsh_home / ".credentials.yaml").exists(), "The isolated DSH home already has managed credentials"
    env_path = dsh_home / ".env"
    (tmp_path / ".env").write_text(
        f"DEEPSEEK_API_KEY={DSH_KEY}\n", encoding="utf-8",
    )
    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({"g": {"maxConcurrent": 1, "pool": {"test": [
        {"model": "deepseek-chat", "effort": "high", "harness": "dsh"},
        {"model": "deepseek-reasoner", "effort": "high", "harness": "dsh"},
    ]}}}), encoding="utf-8")
    with TemporaryDirectory(prefix="coco-dsh-terminal-") as directory:
        daemon = LocalDelivery(Path(directory), tmp_path, resources)
        created_env = False
        try:
            with env_path.open("x", encoding="utf-8") as config:
                config.write(f"DEEPSEEK_BASE_URL={origin}\n")
            created_env = True
            daemon.start()
            daemon.cli("harness.observe", scope_id="authority", request_id="observe-dsh-version", harness="dsh",
                       family="dsh", version=DSH_VERSION, source="verified official Linux DSH package")
            daemon.cli("resources.observe", scope_id="authority", request_id="observe-dsh-host",
                       observation={"signal": "HOST_EXPOSED", "source": "isolated Linux test", "harness": "dsh"})
            register_project(daemon, "alpha")
            baseline = daemon.cli("baseline.confirm", scope_id="alpha", request_id="baseline", expected_revision=0,
                                 baseline={"requirements": ["Run the DSH terminal resource contract."]},
                                 raw_message="Approve the DSH fixture.", actor_id="fixture-user")["result"]
            daemon.cli("plan.commit", scope_id="alpha", request_id="plan", expected_revision=0,
                       baseline_ref=baseline["baseline_ref"], tasks=[task("work")])
            daemon.cli("run.start", scope_id="alpha", request_id="run", expected_revision=0)
            yield daemon, dsh, calls, statuses, tool_commands, tool_results
        finally:
            daemon.close()
            if created_env:
                env_path.unlink()


def wait_for_attempt(daemon, attempt_id, states):
    deadline = time.monotonic() + 25
    while True:
        observed = daemon.cli("subagent.status", scope_id="alpha", attempt_id=attempt_id)
        if observed["state"] in states:
            return observed
        assert time.monotonic() < deadline, observed
        time.sleep(0.025)


def run_dsh_attempt(daemon, dsh, chain_id, model, request_id):
    task = "COCO_FIXTURE_RUN_FALLBACK" if request_id == "fallback" else "COCO_FIXTURE_RUN_FIRST"
    reserved = daemon.cli_process("subagent.reserve", {
        "scope_id": "alpha", "request_id": f"reserve-{request_id}", "task_id": "work",
        "expected_revision": 1, "chain_id": chain_id, "requested_model": model, "requested_effort": "high",
        "invocation": {"mode": "cli", "argv": [dsh, "--profile", "headless", "--json", task],
                       "cwd": str(daemon.workspace),
                       "harness_family": "dsh"},
    })
    assert reserved.returncode == 0, f"{reserved.stderr}\n{daemon.log.read_text()}"
    held = json.loads(reserved.stdout)["result"]
    daemon.cli("subagent.start", scope_id="alpha", request_id=f"start-{request_id}", **start_arguments(held))
    return wait_for_attempt(daemon, held["attempt_id"], {"FAILED", "SUCCEEDED", "SUSPECT"})


def fixture_dsh(daemon, workspace, *, wall_seconds=None):
    daemon.resources.write_text(json.dumps({"g": {"maxConcurrent": 1, "pool": {"test": [
        {"model": "deepseek-chat", "effort": "high", "harness": "dsh"},
    ]}}}), encoding="utf-8")
    daemon.cli("resources.reload", scope_id="authority", request_id="reload-dsh-fixture")
    daemon.cli("harness.observe", scope_id="authority", request_id="observe-dsh-fixture", harness="dsh",
               family="dsh", version=DSH_VERSION, source="synthetic DSH protocol fixture")
    daemon.cli("resources.observe", scope_id="authority", request_id="observe-dsh-fixture-host",
               observation={"signal": "HOST_EXPOSED", "source": "pinned protocol fixture", "harness": "dsh"})
    project = ExecutionProject(daemon, workspace, wall_seconds=wall_seconds)
    candidates = project.read("resources.candidates", role="test", config_groups=["g"])
    chain_id = project.write("subagent.plan_chain", task_id="work", expected_revision=1, config_groups=["g"],
                             ordered_option_ids=[item["option_id"] for item in candidates["candidates"]],
                             selection_reason="Use the protocol fixture candidate.")["chain_id"]
    return project, chain_id


def emit_dsh_fixture(path, *, reason, wait):
    lines = [
        {"type": "session", "sessionId": "fixture-session"},
        {"type": "final", "sessionId": "fixture-session", "reason": reason, "text": "fixture"},
    ]
    source = (
        f"#!{sys.executable}\n"
        "import json,sys,time\n"
        f"events = {json.dumps(lines)}\n"
        "for event in events: print(json.dumps(event), flush=True)\n"
        f"time.sleep({wait})\n"
    )
    path.write_text(source, encoding="utf-8")
    path.chmod(0o755)
    return path


def start_fixture_dsh(project, chain_id, path, request_id):
    held = project.write("subagent.reserve", task_id="work", expected_revision=1, chain_id=chain_id,
                         requested_model="deepseek-chat", requested_effort="high",
                         invocation={"mode": "cli", "argv": [str(path), "--profile", "headless", "--json"],
                                     "harness_family": "dsh"})
    project.daemon.cli("subagent.start", scope_id="alpha", request_id=f"start-{request_id}",
                       **start_arguments(held))
    return held


@pytest.mark.parametrize(("status", "code", "failure_class"), [
    (401, "AUTH", "RESOURCE_AUTH"),
    (429, "RATE_LIMIT", "RESOURCE_TRANSIENT"),
])
@pytest.mark.skipif(os.environ.get("COCO_DSH_CLI_ACCEPTANCE") != "1",
                    reason="Set COCO_DSH_CLI_ACCEPTANCE=1 in an isolated Linux test environment")
def test_real_dsh_terminal_failure_uses_the_approved_fallback(dsh_delivery, status, code, failure_class):
    daemon, dsh, calls, provider_statuses, tool_commands, tool_results = dsh_delivery
    candidates = daemon.cli("resources.candidates", scope_id="alpha", role="test", config_groups=["g"])
    assert [item["entry"]["model"] for item in candidates["candidates"]] == [
        "deepseek-chat", "deepseek-reasoner",
    ]
    chain = daemon.cli("subagent.plan_chain", scope_id="alpha", request_id="approved-chain", task_id="work",
                       expected_revision=1, config_groups=["g"],
                       ordered_option_ids=[item["option_id"] for item in candidates["candidates"]],
                       selection_reason="Use the approved DSH fallback order.")["result"]
    provider_statuses.append(status)

    failed = run_dsh_attempt(daemon, dsh, chain["chain_id"], "deepseek-chat", "first")

    assert failed["state"] == "FAILED"
    assert failed["terminal_confirmed"] is True
    spool = daemon.home / "spool" / failed["attempt_id"]
    assert failed["failure_class"] == failure_class, (failed, (spool / "stdout.log").read_text(),
                                                       (spool / "stderr.log").read_text())
    events = [json.loads(line) for line in (spool / "stdout.log").read_text().splitlines()]
    session = next(event["sessionId"] for event in events if event["type"] == "session")
    final = [event for event in events if event["type"] == "final"][-1]
    assert final["sessionId"] == session
    assert final["reason"] == {"kind": "error", "error": {"message": "loopback fixture rejection",
                                                              "code": code, "status": status}}
    first_calls = list(calls)
    assert first_calls
    assert all(call == {"path": "/anthropic/v1/messages", "authorized": True,
                        "fallback": False, "status": status} for call in first_calls)

    next_option = daemon.cli("subagent.next_fallback", scope_id="alpha", request_id="advance-approved-chain",
                             attempt_id=failed["attempt_id"], expected_revision=failed["revision"])["result"]
    assert next_option["chain_id"] == chain["chain_id"]
    assert next_option["options"][next_option["cursor"]]["entry"]["model"] == "deepseek-reasoner"

    output_ref = daemon.cli("object.put", scope_id="alpha", request_id="fallback-output",
                            content="DSH fallback output")["result"]["object_ref"]
    manifest_script = (
        "import json,os,pathlib; "
        "m=json.loads(pathlib.Path(os.environ['COCO_CONTEXT_PATH']).read_text()); "
        "m.update({'schema_version':1,'outcome':'OUTPUT_READY','outputs':[{'kind':'object','ref':"
        + repr(output_ref) + "}]}); "
        "pathlib.Path(os.environ['COCO_RESULT_PATH']).write_text(json.dumps(m))"
    )
    tool_commands.append("python3 -c " + shlex.quote(manifest_script))
    successful = run_dsh_attempt(daemon, dsh, chain["chain_id"], "deepseek-reasoner", "fallback")
    success_spool = daemon.home / "spool" / successful["attempt_id"]
    if successful["state"] != "SUCCEEDED":
        result_path = success_spool / "result.json"
        manifest = json.loads(result_path.read_text()) if result_path.exists() else None
        exit_info = json.loads((success_spool / "exit.json").read_text())
        events = [json.loads(line) for line in (success_spool / "stdout.log").read_text().splitlines()]
        diagnostic = {
            "attempt": {key: successful.get(key) for key in
                        ("state", "failure_class", "exit_code", "terminal_confirmed", "result_error")},
            "exit": {key: exit_info.get(key) for key in
                     ("exit_code", "failure_class", "terminal_confirmed", "terminal_proof")},
            "result_present": result_path.exists(),
            "manifest": {key: manifest.get(key) for key in
                         ("schema_version", "project_id", "task_id", "attempt_id", "task_revision",
                          "task_brief_digest", "authority_epoch", "outcome", "outputs")}
            if isinstance(manifest, dict) else None,
            "stdout_event_types": [event.get("type") for event in events],
            "tool_results": tool_results,
        }
        pytest.fail(f"fallback output acceptance failed: {json.dumps(diagnostic, sort_keys=True)}")
    success_events = [json.loads(line) for line in (success_spool / "stdout.log").read_text().splitlines()]
    success_final = [event for event in success_events if event["type"] == "final"][-1]
    assert success_final["reason"] == {"kind": "completed"}
    assert success_final["text"] == "fixture success"
    assert tool_results and not any(result["is_error"] for result in tool_results), tool_results
    assert len(calls) > len(first_calls)
    assert all(call == {"path": "/anthropic/v1/messages", "authorized": True,
                        "fallback": True, "status": 200} for call in calls[len(first_calls):])


@pytest.mark.parametrize(("ending", "failure_class"), [
    ("cancel", "CANCELLED"),
    ("timeout", "EXECUTION_TIMEOUT"),
])
def test_dsh_protocol_auth_event_does_not_override_cancel_or_timeout(local_delivery, tmp_path, ending, failure_class):
    daemon = local_delivery
    project, chain_id = fixture_dsh(daemon, daemon.workspace, wall_seconds=1 if ending == "timeout" else None)
    path = emit_dsh_fixture(tmp_path / "dsh", reason={"kind": "error", "error": {"code": "AUTH"}}, wait=30)
    held = start_fixture_dsh(project, chain_id, path, ending)
    if ending == "cancel":
        running = project.wait_for_attempt(held["attempt_id"], {"RUNNING"})
        project.write("subagent.cancel", attempt_id=held["attempt_id"], expected_revision=running["revision"])
    terminal = project.wait_for_attempt(held["attempt_id"], {"CANCELLED", "FAILED", "SUSPECT"})

    assert terminal["state"] == ("CANCELLED" if ending == "cancel" else "FAILED")
    assert terminal["failure_class"] == failure_class
    assert terminal["terminal_confirmed"] is True


def test_dsh_exit_zero_still_requires_a_result_manifest(local_delivery, tmp_path):
    daemon = local_delivery
    project, chain_id = fixture_dsh(daemon, daemon.workspace)
    path = emit_dsh_fixture(tmp_path / "dsh", reason={"kind": "completed"}, wait=0)
    held = start_fixture_dsh(project, chain_id, path, "missing-manifest")
    terminal = project.wait_for_attempt(held["attempt_id"], {"FAILED", "SUCCEEDED", "SUSPECT"})

    assert terminal["state"] == "FAILED"
    assert terminal["failure_class"] == "RESULT_INVALID"
