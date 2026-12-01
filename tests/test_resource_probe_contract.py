"""Low-cost resource observations through the real CLI, daemon and local HTTP."""

import asyncio
from base64 import b64decode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
import time

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cli.client import request
from controller.errors import DeliveryError
from test_controller_contract import task
from test_execution_contract import start_arguments, start_daemon_with_fault
from test_handoff_contract import handoff_job
from test_transport_contract import issue_leader_credential, local_delivery, register_project


LISTED = "zeta-custom-model"
SECOND = "alpha-custom-model"
ABSENT = "unlisted-custom-model"
CREDENTIAL = "credential-custom-model"
KEY = "fixture-resource-credential-canary"
NEW_KEY = "fixture-rotated-resource-credential-canary"
ROLE = {"role": "test", "config_groups": ["g"]}


@pytest.fixture
def models_server():
    calls = []
    waiting = Event()
    release = Event()
    replaced = Event()

    class Models(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            auth = self.headers.get("Authorization")
            context = {None: "none", f"Bearer {KEY}": "original", f"Bearer {NEW_KEY}": "rotated"}.get(auth, "other")
            calls.append(("GET", self.path, context))
            if self.path == "/v1/models":
                waiting.set()
                assert release.wait(20), "Fixture did not release the blocked model enumeration"
                body, code = {"data": [{"id": SECOND}, {"id": LISTED}]}, 200
            elif self.path == "/denied/models":
                body, code = {"error": f"Fixture refused enumeration for {KEY}"}, 401
            elif self.path == "/empty/models":
                replaced.set()
                body, code = {"data": []}, 200
            else:
                body, code = {"error": "Unexpected resource path"}, 404
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            calls.append(("POST", self.path, "unexpected"))
            self.send_error(405)

    with ThreadingHTTPServer(("127.0.0.1", 0), Models) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls, waiting, release, replaced
        finally:
            release.set()
            server.shutdown()
            worker.join(timeout=5)


def diagnostics(daemon):
    return daemon.cli("resources.diagnose", scope_id="authority", **ROLE)


def by_model(report):
    return {item["entry"]["model"]: item for item in [*report["candidates"], *report["excluded_candidates"]]}


def put_private(path, content):
    temporary = path.with_suffix(".new")
    temporary.write_text(content, encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(path)


def configure(daemon, models, *, legacy=True):
    group = {"g": {"maxConcurrent": 2, "pool": {"test": [
        {"model": model, "effort": "high", "harness": "unknown probe-only fixture harness"} for model in models
    ]}}}
    daemon.resources.write_text(json.dumps(group if legacy else {"schemaVersion": 1, "groups": group}), encoding="utf-8")
    daemon.cli("resources.reload", scope_id="authority")
    report = diagnostics(daemon)
    return {name: item["option_id"] for name, item in by_model(report).items()}


def bindings(daemon, configured):
    path = daemon.home / "resource-probes.json"
    put_private(path, json.dumps({"schema_version": 1, "options": configured}))


def await_models(daemon, expected):
    deadline = time.monotonic() + 12
    while True:
        result = daemon.cli("resources.candidates", scope_id="authority", **ROLE)
        if [item["entry"]["model"] for item in result["candidates"]] == expected:
            return result
        assert time.monotonic() < deadline, diagnostics(daemon)
        time.sleep(0.04)


def test_normal_candidate_queries_use_automatic_deduplicated_signals(local_delivery, models_server):
    daemon = local_delivery
    origin, calls, waiting, release, _ = models_server
    options = configure(daemon, [LISTED, ABSENT, SECOND, CREDENTIAL])
    daemon.close()
    key = daemon.home / "fixture-resource.key"
    put_private(key, KEY + "\n")
    settings = {options[name]: {"models_url": f"{origin}/v1/models"} for name in (LISTED, ABSENT, SECOND)}
    settings[options[CREDENTIAL]] = {"models_url": f"{origin}/denied/models", "credential_file": key.name,
                                      "credential_revision": 1}
    bindings(daemon, settings)
    daemon.start()

    try:
        assert waiting.wait(8), "A configured daemon did not start the automatic GET /models observation"
        provisional = daemon.cli("resources.candidates", scope_id="authority", **ROLE)
        assert {item["entry"]["model"] for item in provisional["candidates"]}.isdisjoint({LISTED, SECOND})
        register_project(daemon, "unrelated")
        assert daemon.cli("project.status", scope_id="unrelated")["project"]["state"] == "DRAFT"
        assert not release.is_set()
    finally:
        release.set()

    published = await_models(daemon, [LISTED, SECOND, CREDENTIAL])
    assert published["source_schema"] == "legacy-v0"
    assert published["capacity_by_group"]["g"]["maxConcurrent"] == 2
    evidence = by_model(diagnostics(daemon))
    assert evidence[LISTED]["basis"] == evidence[SECOND]["basis"] == "MODEL_LISTED"
    assert evidence[CREDENTIAL]["basis"] == "CREDENTIAL_PRESENT"
    assert evidence[ABSENT]["availability"] == "UNKNOWN"
    assert all(evidence[name]["checked_at"] for name in (LISTED, SECOND, CREDENTIAL))
    assert sorted(calls) == [("GET", "/denied/models", "original"), ("GET", "/v1/models", "none")]

    daemon.close()
    daemon.start()
    restored = await_models(daemon, [LISTED, SECOND, CREDENTIAL])
    assert restored["probe_revision"] == published["probe_revision"]
    assert len(calls) == 2


def start_fixture_attempt(daemon, option_id):
    scope = "alpha"
    register_project(daemon, scope)

    def write(command, **data):
        return daemon.cli(command, scope_id=scope, request_id=f"fixture-{command}", **data)["result"]

    baseline = write("baseline.confirm", expected_revision=0, baseline={"requirements": ["Check resource eligibility."]},
                     raw_message="Approve resource fixture.", actor_id="fixture-user")
    write("plan.commit", expected_revision=0, baseline_ref=baseline["baseline_ref"], tasks=[task("work")])
    write("run.start", expected_revision=0)
    candidates = daemon.cli("resources.candidates", scope_id=scope, task_id="work", **ROLE)
    chain = write("subagent.plan_chain", task_id="work", expected_revision=1, config_groups=["g"],
                  source_candidate_set_id=candidates["candidate_set_id"], ordered_option_ids=[option_id],
                  selection_reason="Use the available fixture option.")
    held = write("subagent.reserve", task_id="work", expected_revision=1, chain_id=chain["chain_id"],
                 requested_model=CREDENTIAL, requested_effort="high",
                 invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"})
    active = write("subagent.begin", **start_arguments(held))
    assert active["state"] == "STARTING"
    return write, active


def assert_no_probe_secrets(daemon, private_values):
    scope = "alpha"
    project = daemon.cli("project.status", scope_id=scope)["project"]
    key = daemon.workspace / "handoff.key"
    bundle = daemon.workspace / "handoff.coco"
    generated = handoff_job(daemon, "handoff.keygen", scope_id="authority", request_id="resource-handoff-key", key_file=str(key))
    assert generated["status"] == "SUCCEEDED", generated
    checkpoint = daemon.cli("checkpoint.create", scope_id=scope, request_id="resource-checkpoint",
                            expected_revision=project["revision"])
    assert checkpoint["accepted"] is True
    exported = handoff_job(daemon, "handoff.export", scope_id=scope, request_id="resource-handoff",
                           expected_revision=project["revision"], destination=str(bundle), key_file=str(key))
    assert exported["status"] == "SUCCEEDED", exported
    header = b"CoCoProjectExport\x01"
    raw = bundle.read_bytes()
    clear = AESGCM(key.read_bytes()).decrypt(raw[len(header):len(header) + 12], raw[len(header) + 12:], header)
    bodies = [clear, json.dumps(diagnostics(daemon)).encode(), *[p.read_bytes() for p in daemon.home.glob("state.sqlite*")],
              daemon.log.read_bytes()]
    bodies.extend(b64decode(item["data"], validate=True) for item in json.loads(clear)["objects"].values())
    for private in private_values:
        assert all(private.encode() not in body for body in bodies), "Private probe input escaped its configuration scope"


def test_probe_permissions_and_rotation_cannot_clear_an_unbound_actual_failure(local_delivery, models_server):
    daemon = local_delivery
    origin, calls, _, _, _ = models_server
    option, = configure(daemon, [CREDENTIAL], legacy=False).values()
    path = daemon.home / "resource-first.key"
    put_private(path, KEY + "\n")
    url = f"{origin}/denied/models"
    bindings(daemon, {option: {"models_url": url, "credential_file": path.name, "credential_revision": 1}})
    initial = await_models(daemon, [CREDENTIAL])
    params = {"configuration_revision": initial["configuration_revision"], "option_id": option}
    write, active = start_fixture_attempt(daemon, option)
    leader = issue_leader_credential(daemon, "alpha")
    worker = write("credential.issue", role="test", identity="fixture-probe-worker", task_id="work",
                   attempt_id=active["attempt_id"])["token"]
    for actor, token in (("leader", leader), ("worker", worker)):
        with pytest.raises(DeliveryError) as denied:
            asyncio.run(request("resources.probe", {"scope_id": "authority", "request_id": f"probe-by-{actor}",
                                **params}, home=daemon.home, token=token))
        assert denied.value.code == "PERMISSION_REQUIRED"
    forged = daemon.cli_process("resources.probe", {"scope_id": "authority", "request_id": "probe-arbitrary-path",
                                **params, "models_url": f"{origin}/unexpected/models", "credential_file": str(path)})
    assert forged.returncode != 0
    assert all(route == "/denied/models" for _, route, _ in calls)

    failed = write("subagent.report_start_failure", attempt_id=active["attempt_id"], expected_revision=active["revision"],
                   failure_class="RESOURCE_AUTH", confirmed_not_created=True, evidence_ref="fixture:confirmed-launch-rejected")
    assert failed["state"] == "FAILED" and failed["terminal_confirmed"] is True

    def still_failed():
        item = by_model(diagnostics(daemon))[CREDENTIAL]
        assert (item["availability"], item["basis"]) == ("UNAVAILABLE", "RESOURCE_AUTH")

    still_failed()
    repeated = handoff_job(daemon, "resources.probe", scope_id="authority", request_id="explicit-credential-check", **params)
    assert repeated["status"] == "SUCCEEDED", repeated
    observed = list(calls)
    replay = handoff_job(daemon, "resources.probe", scope_id="authority", request_id="explicit-credential-check", **params)
    assert replay == repeated and calls == observed
    still_failed()
    rotated = daemon.home / "resource-second.key"
    put_private(rotated, NEW_KEY + "\n")
    bindings(daemon, {option: {"models_url": url, "credential_file": rotated.name, "credential_revision": 2}})
    deadline = time.monotonic() + 12
    while ("GET", "/denied/models", "rotated") not in calls:
        assert time.monotonic() < deadline, calls
        time.sleep(0.04)
    still_failed()
    daemon.close()
    daemon.start()
    still_failed()
    assert {method for method, _, _ in calls} == {"GET"}
    assert_no_probe_secrets(daemon, (KEY, NEW_KEY, url, path.name, rotated.name))


def test_obsoleted_probe_cannot_publish_model_availability(local_delivery, models_server):
    daemon = local_delivery
    origin, calls, waiting, release, replaced = models_server
    option, = configure(daemon, [LISTED]).values()
    bindings(daemon, {option: {"models_url": f"{origin}/v1/models"}})
    try:
        assert waiting.wait(8), "Daemon did not observe the initial endpoint"
        assert diagnostics(daemon)["candidates"] == []
        bindings(daemon, {option: {"models_url": f"{origin}/empty/models"}})
    finally:
        release.set()
    assert replaced.wait(8), "Daemon did not automatically observe the replacement binding"
    result = handoff_job(daemon, "resources.probe", scope_id="authority", request_id="confirm-current-binding",
                         configuration_revision=diagnostics(daemon)["configuration_revision"], option_id=option)
    assert result["status"] == "SUCCEEDED", result
    assert by_model(diagnostics(daemon))[LISTED]["availability"] == "UNKNOWN"
    assert calls[0] == ("GET", "/v1/models", "none") and all(path != "/unexpected/models" for _, path, _ in calls)


PROBE_BOUNDARY_DAEMON = """
import asyncio
from pathlib import Path
import socket
import sys
import time

from controller.core import Controller
from controller.daemon import main
from controller.resource_probes import ProbeSample

signals, mode = Path(sys.argv[1]), sys.argv[2]
if mode == 'revoke':
    sampled = False
    normal_to_thread = asyncio.to_thread
    normal_refresh = Controller.refresh_resources

    async def mark_sample_finished(work, *args, **kwargs):
        global sampled
        result = await normal_to_thread(work, *args, **kwargs)
        if isinstance(result, ProbeSample) and not (signals / 'awaiting-adoption').exists():
            sampled = True
        return result

    def pause_after_config_refresh(core):
        global sampled
        result = normal_refresh(core)
        if sampled:
            sampled = False
            (signals / 'awaiting-adoption').touch()
            deadline = time.monotonic() + 20
            while not (signals / 'allow-adoption').exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError('Fixture timed out before granting the adoption step')
                time.sleep(0.01)
        return result

    asyncio.to_thread = mark_sample_finished
    Controller.refresh_resources = pause_after_config_refresh
else:
    resolve = socket.getaddrinfo

    def refuse_hostname_lookup(host, *args, **kwargs):
        if host == 'localhost':
            raise OSError('Fixture disabled hostname lookup; use the numeric local address')
        return resolve(host, *args, **kwargs)

    socket.getaddrinfo = refuse_hostname_lookup

sys.argv[1:] = sys.argv[3:]
main()
"""


def await_probe_outcome(daemon, submitted):
    deadline = time.monotonic() + 10
    while True:
        outcome = daemon.cli("job.status", scope_id="authority", job_id=submitted["job_id"])
        if outcome["status"] != "RUNNING":
            return outcome
        assert time.monotonic() < deadline, outcome
        time.sleep(0.025)


def test_revocation_after_sampling_cannot_register_an_observation(local_delivery, models_server):
    daemon = local_delivery
    origin, calls, _, release, _ = models_server
    option, = configure(daemon, [LISTED]).values()
    daemon.close()
    start_daemon_with_fault(daemon, PROBE_BOUNDARY_DAEMON, str(daemon.workspace), "revoke")
    revision = diagnostics(daemon)["configuration_revision"]
    release.set()
    bindings(daemon, {option: {"models_url": f"{origin}/v1/models"}})
    submitted = daemon.cli("resources.probe", scope_id="authority", request_id="revoked-after-collection",
                           configuration_revision=revision, option_id=option)
    assert submitted["accepted"] is True
    try:
        deadline = time.monotonic() + 10
        marker = daemon.workspace / "awaiting-adoption"
        while not marker.exists():
            assert time.monotonic() < deadline and daemon.daemon.poll() is None, daemon.log.read_text(encoding="utf-8")
            time.sleep(0.02)
        assert calls == [("GET", "/v1/models", "none")]
        bindings(daemon, {})
    finally:
        (daemon.workspace / "allow-adoption").touch()
    final = await_probe_outcome(daemon, submitted)
    assert (final["status"], final.get("error", {}).get("code")) == ("FAILED", "EVIDENCE_STALE"), final
    daemon.close()
    daemon.start()
    report = diagnostics(daemon)
    assert by_model(report)[LISTED]["availability"] == "UNKNOWN" and report["observations"] == {}
    assert calls == [("GET", "/v1/models", "none")]


def test_localhost_models_with_bearer_uses_numeric_loopback_without_hostname_lookup(local_delivery, models_server):
    daemon = local_delivery
    origin, calls, _, release, _ = models_server
    option, = configure(daemon, [LISTED]).values()
    daemon.close()
    # A real IPv4 loopback socket is used with a localhost-only DNS fault in the daemon.
    start_daemon_with_fault(daemon, PROBE_BOUNDARY_DAEMON, str(daemon.workspace), "localhost")
    path = daemon.home / "localhost-only.key"
    put_private(path, KEY + "\n")
    local = origin.replace("127.0.0.1", "localhost")
    bindings(daemon, {option: {"models_url": f"{local}/v1/models", "credential_file": path.name, "credential_revision": 1}})
    release.set()
    # Control only ordering so the observed CI race is reproducible.
    await_models(daemon, [LISTED])
    assert calls == [("GET", "/v1/models", "original")]
    completed = handoff_job(daemon, "resources.probe", scope_id="authority", request_id="localhost-http-model-list",
                            configuration_revision=diagnostics(daemon)["configuration_revision"], option_id=option)
    assert completed["status"] == "SUCCEEDED", completed
    events = daemon.cli("events.read", scope_id="authority", cursor=0)
    jobs = [daemon.cli("job.status", scope_id="authority", job_id=event["data"]["operation_id"])
            for event in events if event["kind"] == "resources.probed"]
    print("probe job commands/statuses:", [(job["command"], job["status"]) for job in jobs])
    assert [(job["command"], job["status"]) for job in jobs] == [
        ("resources.probe_auto", "SUCCEEDED"), ("resources.probe", "SUCCEEDED"),
    ]
    report = diagnostics(daemon)
    assert by_model(report)[LISTED]["availability"] == "EXPECTED_AVAILABLE"
    assert {item["signal"] for item in report["observations"].values()} == {"MODEL_LISTED", "CREDENTIAL_PRESENT"}
    assert calls == [("GET", "/v1/models", "original")]
