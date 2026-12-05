"""AC-002 execution feedback and explicit recheck through public commands."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import partial
import json
from types import SimpleNamespace

import pytest

from cli.client import request
from controller import resources
from controller.errors import DeliveryError
from controller.storage import Store
from test_controller_contract import harness
from test_handoff_contract import handoff_job
from test_resource_probe_contract import (
    CREDENTIAL, KEY, ROLE, await_models, bindings, by_model, configure, diagnostics,
    models_server, put_private, start_fixture_attempt,
)
from test_transport_contract import issue_leader_credential, local_delivery


@pytest.fixture
def timed_controller(harness, monkeypatch):
    clock = SimpleNamespace(now=datetime(2030, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(resources, "ResourceManager", partial(resources.ResourceManager, clock=lambda: clock.now))
    harness.restart()
    return harness, clock


def scoped_diagnostics(harness):
    return harness.query("resources.diagnose", "authority", caller=harness.operator, **ROLE)


def current_failure(report, model):
    item = by_model(report)[model]
    [observation] = [report["observations"][ref] for ref in item["observation_refs"]
                     if "failure" in report["observations"][ref]]
    return observation


def recheck_arguments(report, model):
    failure = current_failure(report, model)
    return {"option_id": failure["option_id"], "observation_id": failure["observation_id"],
            "configuration_revision": report["configuration_revision"]}


@pytest.mark.parametrize("through", ["start_failure", "confirmed_exit"])
def test_transient_failure_has_one_durable_cooldown(timed_controller, through):
    harness, clock = timed_controller
    for project in ("alpha", "beta"):
        harness.ready_project(project)
    harness.observe_native()
    alpha_chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    beta_chain = harness.plan_chain("beta", harness.candidates("beta"))
    attempt = harness.begin("alpha", harness.reserve("alpha", alpha_chain))
    if through == "start_failure":
        failed = harness.attempt_command("report_start_failure", "alpha", attempt,
            confirmed_not_created=True, evidence_ref="fixture:launch-declined", failure_class="RESOURCE_TRANSIENT")
    else:
        running = harness.attempt_command("bind", "alpha", attempt, handle="fixture:transient-runtime")
        failed = harness.attempt_command("confirm_exit", "alpha", running,
            exit_code=1, evidence_ref="fixture:terminal-runtime", failure_class="RESOURCE_TRANSIENT")
    assert failed["state"] == "FAILED" and failed["terminal_confirmed"] is True

    before = by_model(scoped_diagnostics(harness))["first"]
    assert (before["availability"], before["basis"]) == ("COOLDOWN", "RESOURCE_TRANSIENT")
    assert datetime.fromisoformat(before["checked_at"]) == clock.now
    retry_at = datetime.fromisoformat(before["retry_at"])
    assert retry_at - clock.now == timedelta(seconds=60)
    assert [item["entry"]["model"] for item in harness.candidates("beta")["candidates"]] == ["second"]

    clock.now = retry_at - timedelta(microseconds=1)
    harness.restart()
    during = by_model(scoped_diagnostics(harness))["first"]
    assert (during["availability"], during["retry_at"]) == ("COOLDOWN", before["retry_at"])
    with pytest.raises(DeliveryError) as denied:
        harness.reserve("beta", beta_chain)
    assert denied.value.code == "RESOURCE_UNAVAILABLE"

    clock.now = retry_at
    [restored] = [item for item in harness.candidates("beta")["candidates"] if item["entry"]["model"] == "first"]
    assert restored["basis"] == "HOST_EXPOSED"
    assert harness.reserve("beta", beta_chain)["state"] == "RESERVED"
    assert harness.query("task.get", "alpha", task_id="work")["state"] == "BLOCKED"
    assert harness.query("subagent.status", "alpha", attempt_id=failed["attempt_id"]) == failed


def test_legacy_transient_feedback_uses_original_recorded_time(timed_controller):
    harness, clock = timed_controller
    harness.observe_native()
    option = by_model(scoped_diagnostics(harness))["first"]["option_id"]
    earlier = clock.now - timedelta(seconds=25)
    # This is the persisted shape written by the previous Controller after a failed attempt.
    harness.controller.close()
    with closing(Store(harness.state_dir)) as store:
        store.put("authority", "resource_failure", "legacy-terminal", {"arguments": {
            "option_id": option, "source": "execution:legacy-terminal", "failure": "RESOURCE_TRANSIENT",
            "checked_at": earlier.isoformat(),
        }}, None)
    harness.restart()

    migrated = by_model(scoped_diagnostics(harness))["first"]
    assert migrated["availability"] == "COOLDOWN"
    assert datetime.fromisoformat(migrated["retry_at"]) == earlier + timedelta(seconds=60)
    clock.now = earlier + timedelta(seconds=60)
    harness.restart()
    assert by_model(scoped_diagnostics(harness))["first"]["availability"] == "EXPECTED_AVAILABLE"


def test_recheck_rejects_a_newer_failure_and_replay_does_not_clear_it(timed_controller):
    harness, clock = timed_controller
    harness.write_resources(limit=2)
    harness.observe_native()
    active = {}
    for project in ("alpha", "beta"):
        harness.ready_project(project)
        chain = harness.plan_chain(project, harness.candidates(project))
        active[project] = harness.begin(project, harness.reserve(project, chain))

    for project in active:
        harness.attempt_command("report_start_failure", project, active[project], confirmed_not_created=True,
            failure_class="RESOURCE_AUTH", evidence_ref=f"fixture:{project}-denied")
        if project == "alpha":
            original = recheck_arguments(scoped_diagnostics(harness), "first")
            clock.now += timedelta(seconds=1)
    latest_report = scoped_diagnostics(harness)
    latest = recheck_arguments(latest_report, "first")
    assert original["observation_id"] != latest["observation_id"]
    with pytest.raises(DeliveryError) as stale:
        harness.write("resources.recheck_failure", "authority", caller=harness.operator, **original)
    assert stale.value.code == "EVIDENCE_STALE"
    unrelated = by_model(latest_report)["second"]["option_id"]
    with pytest.raises(DeliveryError) as wrong_option:
        harness.write("resources.recheck_failure", "authority", caller=harness.operator,
                      **(latest | {"option_id": unrelated}))
    assert wrong_option.value.code == "EVIDENCE_STALE"
    assert recheck_arguments(scoped_diagnostics(harness), "first") == latest

    payload = {**latest, "request_id": "operator-recheck-current-feedback"}
    cleared = harness.write("resources.recheck_failure", "authority", caller=harness.operator, **payload)
    assert cleared["accepted"] is True
    harness.restart()
    assert by_model(scoped_diagnostics(harness))["first"]["availability"] == "EXPECTED_AVAILABLE"
    assert harness.query("task.get", "beta", task_id="work")["state"] == "BLOCKED"

    harness.ready_project("gamma")
    chain = harness.plan_chain("gamma", harness.candidates("gamma"))
    attempt = harness.begin("gamma", harness.reserve("gamma", chain))
    clock.now += timedelta(seconds=1)
    harness.attempt_command("report_start_failure", "gamma", attempt, confirmed_not_created=True,
        failure_class="RESOURCE_AUTH", evidence_ref="fixture:gamma-denied")
    new_failure = current_failure(scoped_diagnostics(harness), "first")
    harness.restart()
    assert harness.write("resources.recheck_failure", "authority", caller=harness.operator, **payload) == cleared
    assert current_failure(scoped_diagnostics(harness), "first") == new_failure
    assert by_model(scoped_diagnostics(harness))["first"]["availability"] == "UNAVAILABLE"


def test_recheck_restores_unknown_when_positive_evidence_has_expired(timed_controller):
    harness, clock = timed_controller
    harness.ready_project("alpha")
    expiry = clock.now + timedelta(seconds=5)
    harness.write("resources.observe", "authority", caller=harness.operator, observation={
        "signal": "HOST_EXPOSED", "source": "fixture", "harness": "native", "expires_at": expiry.isoformat(),
    })
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    harness.attempt_command("report_start_failure", "alpha", attempt, confirmed_not_created=True,
        failure_class="RESOURCE_AUTH", evidence_ref="fixture:launch-auth-denied")

    clock.now = expiry
    report = scoped_diagnostics(harness)
    assert by_model(report)["first"]["availability"] == "UNAVAILABLE"
    cleared = harness.write("resources.recheck_failure", "authority", caller=harness.operator,
                            **recheck_arguments(report, "first"))
    assert cleared["accepted"] is True
    assert by_model(scoped_diagnostics(harness))["first"]["availability"] == "UNKNOWN"
    assert harness.candidates("alpha")["candidates"] == []


def test_probe_does_not_clear_real_auth_failure_and_only_exact_operator_recheck_does(local_delivery, models_server):
    daemon = local_delivery
    origin, calls, _, _, _ = models_server
    option, = configure(daemon, [CREDENTIAL]).values()
    key = daemon.home / "recheck-fixture.key"
    put_private(key, KEY + "\n")
    settings = {option: {"models_url": f"{origin}/denied/models", "credential_file": key.name,
                         "credential_revision": 1}}
    bindings(daemon, settings)
    await_models(daemon, [CREDENTIAL])
    write, active = start_fixture_attempt(daemon, option)
    leader = issue_leader_credential(daemon, "alpha")
    worker = write("credential.issue", role="test", identity="fixture-recheck-worker", task_id="work",
                   attempt_id=active["attempt_id"])["token"]
    failed = write("subagent.report_start_failure", attempt_id=active["attempt_id"], expected_revision=active["revision"],
                   failure_class="RESOURCE_AUTH", confirmed_not_created=True, evidence_ref="fixture:recheck-auth-denied")
    assert failed["state"] == "FAILED" and failed["terminal_confirmed"] is True

    original = recheck_arguments(diagnostics(daemon), CREDENTIAL)
    probe = handoff_job(daemon, "resources.probe", scope_id="authority", request_id="observe-same-credential",
                        option_id=option, configuration_revision=original["configuration_revision"])
    assert probe["status"] == "SUCCEEDED"
    assert recheck_arguments(diagnostics(daemon), CREDENTIAL) == original
    item = by_model(diagnostics(daemon))[CREDENTIAL]
    assert (item["availability"], item["basis"]) == ("UNAVAILABLE", "RESOURCE_AUTH")

    payload = {**original, "scope_id": "authority", "request_id": "recheck-auth-feedback"}
    for token in (leader, worker):
        with pytest.raises(DeliveryError) as denied:
            asyncio.run(request("resources.recheck_failure", payload, home=daemon.home, token=token))
        assert denied.value.code == "PERMISSION_REQUIRED"

    # Reformatting changes the configuration revision but preserves the normalized option.
    assert configure(daemon, [CREDENTIAL], legacy=False)[CREDENTIAL] == option
    rejected = daemon.cli_process("resources.recheck_failure", payload)
    assert rejected.returncode != 0
    assert json.loads(rejected.stderr)["error"]["code"] == "EVIDENCE_STALE"
    checked = recheck_arguments(diagnostics(daemon), CREDENTIAL)
    assert checked["observation_id"] == original["observation_id"]
    rechecked = daemon.cli("resources.recheck_failure", **(payload | checked))
    assert rechecked["accepted"] is True
    daemon.close()
    daemon.start()
    assert daemon.cli("resources.recheck_failure", **(payload | checked)) == rechecked
    assert by_model(diagnostics(daemon))[CREDENTIAL]["availability"] == "EXPECTED_AVAILABLE"
    assert all(method == "GET" for method, _, _ in calls)
