"""Independent COCO-BETA-R10 oracle; live tests require an installed console CLI.

Console startup discovery expects a loopback /auth?ticket=... URL on stdout.
This fixture convention is the only startup seam beyond the published HTTP API.
"""

import concurrent.futures
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from controller.errors import DeliveryError
from test_controller_contract import ControllerFixture
from test_transport_contract import LocalDelivery


@pytest.fixture
def harness():
    directory = TemporaryDirectory(prefix="cc-r10-")
    fixture = ControllerFixture(Path(directory.name))
    raw = json.loads(fixture.resource_source.read_text())
    raw["customMeta"] = {"owner": "oracle", "nested": [1, {"keep": True}]}
    raw["g"].update(maxConcurrent=2, quotaPolicy={"burst": 7})
    raw["g"]["pool"]["test"][0]["customMeta"] = {"keep": "entry"}
    raw["off"] = {"maxConcurrent": 1, "enabled": False, "pool": {
        "test": [{"model": "disabled", "effort": "high", "harness": "native"}]}}
    fixture.resource_source.write_text(json.dumps(raw))
    fixture.restart()
    fixture.ready_project("alpha")
    fixture.ready_project("beta")
    fixture.observe_native()
    try:
        yield fixture
    finally:
        fixture.controller.close()
        directory.cleanup()


def overview(harness, **payload):
    return harness.query("resources.overview", "authority", caller=harness.operator, **payload)


def update(harness, changes, *, revision=None, dry_run=False):
    return harness.write("resources.update", "authority", caller=harness.operator,
                         expected_configuration_revision=revision or overview(harness)["configuration_revision"],
                         changes=changes, dry_run=dry_run)["result"]


def config_files(harness):
    return {str(path): path.read_bytes() for path in
            [harness.resource_source, *sorted((harness.state_dir / "config-backups").rglob("*"))]
            if path.is_file()}


def running(harness):
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    attempt = harness.attempt_command("bind", "alpha", attempt, handle="native:r10-attested")
    assert attempt["state"] == "RUNNING"
    return attempt


def assert_secret_free(value, secrets):
    text = value if isinstance(value, str) else json.dumps(value)
    assert "COCO_TOKEN" not in text
    for secret in secrets:
        assert secret not in text


def test_dry_run_reports_diff_without_disk_or_revision_changes(harness):
    before = config_files(harness)
    revision = overview(harness)["configuration_revision"]
    digest = hashlib.sha256(harness.resource_source.read_bytes()).hexdigest()
    result = update(harness, {"groups": {"g": {"hostReserve": 1}}}, dry_run=True)
    assert result["applied"] is False and result["dry_run"] is True
    assert result["previous_configuration_revision"] == revision
    assert result["target_configuration_revision"] != revision
    assert result["diff"] and result["groups"]
    assert config_files(harness) == before
    assert hashlib.sha256(harness.resource_source.read_bytes()).hexdigest() == digest
    assert overview(harness)["configuration_revision"] == revision


@pytest.mark.parametrize("schema", ["legacy-v0", 1])
def test_apply_preserves_schema_extensions_and_atomic_backup(harness, schema):
    raw = json.loads(harness.resource_source.read_text())
    if schema == 1:
        raw = {"schemaVersion": 1, "customMeta": raw.pop("customMeta"), "groups": raw}
        harness.resource_source.write_text(json.dumps(raw))
        harness.restart()
        harness.observe_native()
    before = harness.resource_source.read_bytes()
    revision = overview(harness)["configuration_revision"]
    option = harness.candidates("alpha")["candidates"][0]["option_id"]
    with harness.resource_source.open("rb") as old_descriptor:
        result = update(harness, {"groups": {"g": {
            "maxConcurrent": 3, "hostReserve": 1, "enabled": False}},
            "options": {option: {"enabled": False}}})
        assert old_descriptor.read() == before  # Replacement, not in-place truncation.
        assert os.fstat(old_descriptor.fileno()).st_ino != harness.resource_source.stat().st_ino
    assert result["applied"] is True and result["dry_run"] is False
    assert result["previous_configuration_revision"] == revision
    assert result["configuration_revision"] != revision
    assert result["backup_ref"] and result["diff"] and result["groups"]
    backups = [p.read_bytes() for p in (harness.state_dir / "config-backups").rglob("*") if p.is_file()]
    assert before in backups
    expected = json.loads(before)
    groups = expected["groups"] if schema == 1 else expected
    groups["g"].update(maxConcurrent=3, hostReserve=1, enabled=False)
    groups["g"]["pool"]["test"][0]["enabled"] = False
    assert json.loads(harness.resource_source.read_text()) == expected
    current = overview(harness)
    assert current["source_schema"] == schema
    assert current["configuration_revision"] == result["configuration_revision"]
    events = harness.query("events.read", "authority", caller=harness.operator, cursor=0, limit=500)
    assert any(event["kind"] == "resources.updated" for event in events)


def test_cas_conflict_preserves_external_bytes_and_reports_current_state(harness):
    revision = overview(harness)["configuration_revision"]
    raw = json.loads(harness.resource_source.read_text())
    raw["g"]["maxConcurrent"] = 4
    harness.resource_source.write_text(json.dumps(raw, indent=3) + "\n")
    before = config_files(harness)
    with pytest.raises(DeliveryError) as error:
        update(harness, {"groups": {"g": {"maxConcurrent": 3}}}, revision=revision)
    assert error.value.code == "RESOURCE_CONFIG_CONFLICT"
    details = error.value.details
    assert details["actual_configuration_revision"] != revision
    assert details["diff"] and details["current_groups"]
    assert config_files(harness) == before
    assert details["actual_configuration_revision"] == overview(harness)["configuration_revision"]


@pytest.mark.parametrize("changes", [
    {"groups": {"g": {"hostReserve": 3}}},
    {"groups": {"g": {"maxConcurrent": -1}}},
    {"groups": {"g": {"hostReserve": -1}}},
    {"groups": {"g": {"enabled": "false"}}},
    {"options": {"SELECT_FIRST": {"enabled": 1}}},
])
def test_invalid_updates_reject_without_config_or_backup_writes(harness, changes):
    if "options" in changes:
        option = harness.candidates("alpha")["candidates"][0]["option_id"]
        changes = {"options": {option: changes["options"]["SELECT_FIRST"]}}
    before = config_files(harness)
    revision = overview(harness)["configuration_revision"]
    with pytest.raises(DeliveryError) as error:
        update(harness, changes, revision=revision)
    assert error.value.code in {"INPUT_INVALID", "RESOURCE_CONFIG_INVALID"}
    assert config_files(harness) == before
    assert overview(harness)["configuration_revision"] == revision


def test_host_reserve_reduces_admission_and_queues_second_reservation(harness):
    update(harness, {"groups": {"g": {"hostReserve": 1}}})
    view = harness.candidates("alpha")
    assert view["capacity_by_group"]["g"]["effective_cap"] == 1
    assert view["capacity_by_group"]["g"]["available_for_admission"] == 1
    alpha = harness.plan_chain("alpha", view)
    beta = harness.plan_chain("beta", harness.candidates("beta"))
    assert harness.reserve("alpha", alpha)["state"] == "RESERVED"
    assert harness.reserve("beta", beta)["state"] == "QUEUED"


@pytest.mark.parametrize("change", [{"enabled": False}, {"maxConcurrent": 0}])
def test_hot_update_blocks_new_work_but_running_frozen_attempt_can_finish(harness, change):
    attempt = running(harness)
    chain = harness.plan_chain("beta", harness.candidates("beta"))
    update(harness, {"groups": {"g": change}})
    try:
        new_attempt = harness.reserve("beta", chain)
    except DeliveryError as error:
        assert error.code in {"SLOT_UNAVAILABLE", "RESOURCE_UNAVAILABLE"}
    else:
        assert new_attempt["state"] in {"QUEUED", "BLOCKED"}
    current = harness.query("subagent.status", "alpha", attempt_id=attempt["attempt_id"])
    assert current["state"] == "RUNNING"
    for field in ("option", "configuration_revision", "context_ref"):
        assert current[field] == attempt[field]
    output = harness.write("object.put", "alpha", content="R10 completed analysis.")["result"]["object_ref"]
    task = harness.query("task.get", "alpha", task_id="work")
    project = harness.query("project.status", "alpha")["project"]
    harness.write("task.submit_result", "alpha", attempt_id=attempt["attempt_id"],
                  expected_revision=task["task_revision"], execution_ended=True, exit_code=0,
                  manifest={"schema_version": 1, "project_id": "alpha", "task_id": "work",
                            "task_revision": task["task_revision"], "task_brief_digest": task["brief_digest"],
                            "attempt_id": attempt["attempt_id"], "authority_epoch": project["epoch"],
                            "outcome": "OUTPUT_READY", "outputs": [{"kind": "object", "ref": output}]})
    assert harness.query("task.get", "alpha", task_id="work")["state"] == "OUTPUT_READY"


def test_overview_preview_explains_exclusions_without_reserving_or_leaking(harness, monkeypatch):
    secret = "r10-environment-secret-sentinel"
    monkeypatch.setenv("COCO_TOKEN", secret)
    before = harness.candidates("alpha")["capacity_by_group"]
    result = overview(harness, project_id="alpha", route_preview={"role": "test", "config_groups": ["g", "off"]})
    assert {"configuration_revision", "source_schema", "loaded", "groups", "options",
            "active_attempts", "queued_attempts", "projects", "latest_cursor", "route_preview"} <= result.keys()
    assert result["loaded"] is True
    assert result["route_preview"]["candidates"]
    assert any(item["reason"] == "GROUP_DISABLED" for item in result["route_preview"]["excluded"])
    assert result["active_attempts"] == [] and result["queued_attempts"] == []
    assert harness.candidates("alpha")["capacity_by_group"] == before
    assert_secret_free(result, [secret])


def test_command_contract_exposes_both_resource_commands(harness):
    for command in ("resources.update", "resources.overview"):
        result = harness.query("command.contract", "authority", caller=harness.operator, command=command)
        assert result["command"] == command
        assert "scope_id" in result["required_fields"]
        if command == "resources.update":
            assert {"expected_configuration_revision", "changes"} <= set(result["required_fields"])


@pytest.mark.parametrize("entry", ["script", "module"])
def test_help_exits_under_two_seconds_without_file_or_socket_writes(tmp_path, entry):
    code = '''
import sys, os, runpy
from importlib.metadata import entry_points
entry = sys.argv[1]
def audit(event, args):
    if event == "open":
        mode, flags = args[1:3]
        assert not (isinstance(mode, str) and any(c in mode for c in "wax+")), event
        assert not (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)), event
    assert event not in {"os.mkdir", "os.remove", "os.rename", "os.rmdir", "os.chmod", "os.truncate"}, event
    assert not event.startswith("socket."), event
sys.addaudithook(audit)
sys.argv = ["coco-console", "--help"]
if entry == "script":
    matches = list(entry_points(group="console_scripts", name="coco-console"))
    assert len(matches) == 1
    sys.exit(matches[0].load()())
else:
    runpy.run_module("controller.console_server", run_name="__main__")
'''
    env = dict(os.environ, COCO_HOME=str(tmp_path / "untouched"), PYTHONDONTWRITEBYTECODE="1")
    started = time.monotonic()
    result = subprocess.run([sys.executable, "-B", "-c", code, entry], env=env,
                            capture_output=True, text=True, timeout=2)
    assert time.monotonic() - started < 2
    assert result.returncode == 0, result.stderr
    assert "--host" in result.stdout and "--port" in result.stdout
    assert not (tmp_path / "untouched").exists()


def test_console_refuses_nonloopback_bind(tmp_path):
    result = subprocess.run([sys.executable, "-m", "controller.console_server", "--home",
                             str(tmp_path / "home"), "--host", "0.0.0.0", "--port", "0"],
                            capture_output=True, text=True, timeout=2)
    assert result.returncode != 0
    assert "CONSOLE_BIND_FORBIDDEN" in result.stderr + result.stdout


class ConsoleClient:
    def __init__(self, process, url, daemon, attempt):
        self.process, self.daemon, self.attempt = process, daemon, attempt
        parsed = urlsplit(url)
        self.port = parsed.port
        self.ticket = parse_qs(parsed.query)["ticket"][0]
        self.secrets = list(json.loads((daemon.home / "connections.json").read_text()))

    def request(self, method, path, payload=None, *, authenticated=True, headers=None):
        supplied = {"X-CoCo-Console-Token": self.ticket} if authenticated else {}
        supplied.update(headers or {})
        body = None if payload is None else json.dumps(payload)
        if body is not None:
            supplied["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=7)
        try:
            connection.request(method, path, body=body, headers=supplied)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode()
        finally:
            connection.close()

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)


@pytest.fixture
def console(harness):
    attempt = running(harness)
    harness.controller.close()
    daemon = LocalDelivery(harness.state_dir, harness.root, harness.resource_source)
    process = None
    try:
        daemon.start()
        process = subprocess.Popen([sys.executable, "-u", "-m", "controller.console_server",
                                    "--home", str(daemon.home), "--host", "127.0.0.1", "--port", "0"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = b""
        deadline = time.monotonic() + 5
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                if selector.select(timeout=0.1):
                    chunk = os.read(process.stdout.fileno(), 4096)
                    assert chunk, "Console exited before publishing its local authentication URL"
                    output += chunk
                    match = re.search(rb"http://127\.0\.0\.1:[1-9][0-9]*/auth\?ticket=([A-Za-z0-9_%-]+)", output)
                    if match:
                        yield ConsoleClient(process, match[0].decode(), daemon, attempt)
                        break
            else:
                pytest.fail("Console did not publish its port-0 authentication URL within 5s")
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            process.stdout.close()
        daemon.close()


def test_console_static_workspaces_csp_and_no_operator_credentials(console):
    status, headers, body = console.request("GET", "/", authenticated=False)
    headers = {key.lower(): value for key, value in headers.items()}
    assert status == 200 and headers["content-type"].startswith("text/html")
    csp = headers["content-security-policy"]
    assert "default-src 'self'" in csp or "default-src 'none'" in csp
    assert "'unsafe-eval'" not in csp and "'unsafe-inline'" not in csp
    assert "object-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "资源调度" in body and "交付判断" in body
    assert re.search(r"<html\b[^>]*\blang=", body)
    assert "<main" in body or 'role="main"' in body
    assert_secret_free(body, console.secrets + [console.ticket])


@pytest.mark.parametrize("method,path", [("POST", "/api/resources/update"), ("GET", "/api/snapshot")])
def test_console_sensitive_endpoints_require_authentication(console, method, path):
    before = console.daemon.resources.read_bytes()
    status, _, _ = console.request(method, path, {} if method == "POST" else None, authenticated=False)
    assert status == 403
    assert console.daemon.resources.read_bytes() == before


@pytest.mark.parametrize("authentication", ["header", "cookie"])
def test_console_authenticated_snapshot_has_brief_cursor_and_no_secrets(console, authentication):
    headers = {}
    if authentication == "cookie":
        status, response_headers, _ = console.request("GET", "/auth?ticket=" + console.ticket, authenticated=False)
        assert status in {200, 302, 303}
        cookie = {k.lower(): v for k, v in response_headers.items()}["set-cookie"]
        assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
        headers["Cookie"] = cookie.split(";", 1)[0]
    status, _, body = console.request("GET", "/api/snapshot?project_id=alpha",
                                     authenticated=authentication == "header", headers=headers)
    assert status == 200
    assert {"overview", "brief", "cursor"} <= json.loads(body).keys()
    assert_secret_free(body, console.secrets + [console.ticket])


def test_console_route_preview_consumes_zero_slots(console):
    before = console.daemon.cli("resources.overview", scope_id="authority")
    status, _, body = console.request("POST", "/api/route-preview",
                                     {"project_id": "alpha", "role": "test", "config_groups": ["g", "off"]})
    assert status == 200
    result = json.loads(body)
    assert result["candidates"]
    assert any(item["reason"] == "GROUP_DISABLED" for item in result["excluded"])
    after = console.daemon.cli("resources.overview", scope_id="authority")
    for key in ("groups", "active_attempts", "queued_attempts"):
        assert after[key] == before[key]
    assert_secret_free(body, console.secrets + [console.ticket])


def test_console_update_maps_stale_revision_to_http_409(console):
    revision = console.daemon.cli("resources.overview", scope_id="authority")["configuration_revision"]
    payload = {"scope_id": "authority", "expected_configuration_revision": revision,
               "request_id": "http-apply", "dry_run": False, "changes": {"groups": {"g": {"maxConcurrent": 3}}}}
    status, _, body = console.request("POST", "/api/resources/update", payload)
    assert status == 200
    assert_secret_free(body, console.secrets + [console.ticket])
    before = console.daemon.resources.read_bytes()
    assert json.loads(before)["g"]["maxConcurrent"] == 3
    payload.update(request_id="http-conflict", changes={"groups": {"g": {"maxConcurrent": 4}}})
    status, _, body = console.request("POST", "/api/resources/update", payload)
    assert status == 409
    error = json.loads(body)
    assert error["code"] == "RESOURCE_CONFIG_CONFLICT"
    assert error["diff"] and error["actual_configuration_revision"] != revision
    assert console.daemon.resources.read_bytes() == before
    assert_secret_free(body, console.secrets + [console.ticket])


def test_console_wait_wakes_on_mutation_and_shutdown_preserves_daemon_attempt(console):
    daemon = console.daemon
    events = daemon.cli("events.read", scope_id="authority", cursor=0, limit=500)
    cursor = max((event["seq"] for event in events), default=0)
    started = threading.Event()
    def wait():
        started.set()
        return console.request("GET", f"/api/events/wait?scope_id=authority&after_cursor={cursor}&timeout_seconds=5")
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(wait)
        assert started.wait(timeout=1)
        time.sleep(0.15)
        assert not future.done(), "Event wait returned before any mutation"
        revision = daemon.cli("resources.overview", scope_id="authority")["configuration_revision"]
        daemon.cli("resources.update", scope_id="authority", request_id="wake-console", dry_run=False,
                   expected_configuration_revision=revision, changes={"groups": {"g": {"maxConcurrent": 3}}})
        status, _, body = future.result(timeout=2)
    assert status == 200 and "resources.updated" in body
    assert_secret_free(body, console.secrets + [console.ticket])
    before = daemon.cli("subagent.status", scope_id="alpha", attempt_id=console.attempt["attempt_id"])
    assert before["state"] == "RUNNING"
    console.stop()
    assert daemon.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0
    assert daemon.cli("subagent.status", scope_id="alpha", attempt_id=before["attempt_id"]) == before
