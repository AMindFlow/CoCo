"""Independent M1 checks for cancellation, bounded retry, and Leader yield."""

import asyncio
import json
import sys

import pytest

from cli.client import request
from controller.errors import DeliveryError

from test_controller_contract import competing_projects, harness, task
from test_transport_contract import issue_leader_credential, local_delivery, register_project


def test_run_cancel_cancels_unstarted_work_and_waits_for_actual_worker_exit(harness):
    harness.register("alpha")
    baseline_ref = harness.confirm_baseline("alpha")
    task_ids = ("running", "reserved", "queued", "ready")
    harness.write(
        "plan.commit",
        "alpha",
        expected_revision=0,
        baseline_ref=baseline_ref,
        tasks=[task(task_id) for task_id in task_ids],
    )
    harness.write("run.start", "alpha", expected_revision=0)
    harness.write_resources(limit=2)
    harness.observe_native()
    chains = {
        task_id: harness.plan_chain("alpha", harness.candidates("alpha"), task_id=task_id) for task_id in task_ids
    }
    running = harness.begin("alpha", harness.reserve("alpha", chains["running"], task_id="running"))
    running = harness.attempt_command("bind", "alpha", running, handle="fixture:active-worker")
    reserved = harness.reserve("alpha", chains["reserved"], task_id="reserved")
    queued = harness.reserve("alpha", chains["queued"], task_id="queued")
    assert reserved["state"] == "RESERVED"
    assert queued["state"] == "QUEUED"
    control_revision = harness.query("project.status", "alpha")["project"]["control_revision"]

    harness.write("run.cancel", "alpha", expected_revision=control_revision)

    pending = harness.query("project.status", "alpha")
    assert pending["project"]["control_status"] == "PAUSED"
    assert pending["project"]["state"] == "EXECUTING"
    attempts = {attempt["attempt_id"]: attempt for attempt in pending["attempts"]}
    assert attempts[reserved["attempt_id"]]["state"] == "CANCELLED"
    assert attempts[queued["attempt_id"]]["state"] == "CANCELLED"
    still_running = attempts[running["attempt_id"]]
    assert still_running["state"] == "CANCEL_REQUESTED"
    capacity = harness.candidates("alpha")["capacity_by_group"]["g"]
    assert capacity["available_for_admission"] == 1
    with pytest.raises(DeliveryError):
        harness.reserve("alpha", chains["ready"], task_id="ready")
    assert len(harness.query("project.status", "alpha")["attempts"]) == 3

    harness.attempt_command("confirm_exit", "alpha", still_running, exit_code=1, evidence_ref="fixture:host-exit")

    finished = harness.query("project.status", "alpha")
    assert finished["project"]["state"] == "CANCELLED"
    assert all(attempt["state"] == "CANCELLED" for attempt in finished["attempts"])
    assert harness.candidates("alpha")["capacity_by_group"]["g"]["available_for_admission"] == 2


def retry_current_task(harness):
    current = harness.query("task.get", "alpha", task_id="work")
    return harness.write(
        "task.retry",
        "alpha",
        task_id="work",
        expected_revision=current["revision"],
        reason="Retry the same task input with its previously approved resource.",
    )["result"]


def test_cancel_before_begin_preserves_budget_but_actual_retries_consume_it(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    option = harness.candidates("alpha")["candidates"][0]["option_id"]
    chain = harness.write(
        "subagent.plan_chain",
        "alpha",
        task_id="work",
        expected_revision=1,
        config_groups=["g"],
        ordered_option_ids=[option],
        selection_reason="Permit exactly two live executions of this option.",
        max_attempts_per_candidate=2,
        max_total_attempts=2,
    )["result"]["chain_id"]
    unused = harness.reserve("alpha", chain)
    unused = harness.attempt_command("cancel", "alpha", unused)
    assert unused["state"] == "CANCELLED"
    assert retry_current_task(harness)["state"] == "READY"

    for run_number in range(2):
        attempt = harness.begin("alpha", harness.reserve("alpha", chain))
        attempt = harness.attempt_command("bind", "alpha", attempt, handle=f"fixture:retry-{run_number}")
        with pytest.raises(DeliveryError) as unconfirmed:
            retry_current_task(harness)
        assert unconfirmed.value.code == "OPERATION_UNKNOWN"
        terminal = harness.attempt_command(
            "confirm_exit", "alpha", attempt, exit_code=7, evidence_ref=f"fixture:confirmed-exit-{run_number}"
        )
        assert terminal["state"] == "FAILED"
        if run_number == 0:
            assert retry_current_task(harness)["state"] == "READY"

    with pytest.raises(DeliveryError) as exhausted:
        retry_current_task(harness)
    assert exhausted.value.code == "RETRY_EXHAUSTED"
    assert harness.query("task.get", "alpha", task_id="work")["state"] == "BLOCKED"
    assert len(harness.query("project.status", "alpha")["attempts"]) == 3


def test_retry_cannot_override_confirmed_resource_failure(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    failed = harness.attempt_command(
        "report_start_failure",
        "alpha",
        attempt,
        failure_class="RESOURCE_AUTH",
        evidence_ref="fixture:auth-disallowed-before-start",
        confirmed_not_created=True,
    )

    with pytest.raises(DeliveryError) as resource_failure:
        retry_current_task(harness)

    assert resource_failure.value.code == "FALLBACK_NOT_ALLOWED"
    assert harness.query("task.get", "alpha", task_id="work")["state"] == "BLOCKED"
    fallback = harness.attempt_command("next_fallback", "alpha", failed)
    assert fallback["options"][fallback["cursor"]]["entry"]["model"] == "second"


def test_default_per_candidate_budget_cannot_be_spent_on_same_option_twice(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    view = harness.candidates("alpha")
    assert len(view["candidates"]) == 2
    chain = harness.plan_chain("alpha", view)
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    attempt = harness.attempt_command("bind", "alpha", attempt, handle="fixture:failed-execution")
    harness.attempt_command("confirm_exit", "alpha", attempt, exit_code=7, evidence_ref="fixture:observed-exit")

    with pytest.raises(DeliveryError) as exhausted:
        retry_current_task(harness)

    assert exhausted.value.code == "RETRY_EXHAUSTED"
    assert harness.query("task.get", "alpha", task_id="work")["state"] == "BLOCKED"


def test_chain_cannot_authorize_more_attempts_than_its_options_and_per_candidate_caps(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    option = harness.candidates("alpha")["candidates"][0]["option_id"]
    plan = {
        "task_id": "work",
        "expected_revision": 1,
        "config_groups": ["g"],
        "ordered_option_ids": [option],
        "selection_reason": "One approved option with two permitted executions.",
        "max_attempts_per_candidate": 2,
    }
    events = harness.query("events.read", "alpha", cursor=0, limit=100)

    with pytest.raises(DeliveryError):
        harness.write("subagent.plan_chain", "alpha", max_total_attempts=3, **plan)

    assert harness.query("events.read", "alpha", cursor=0, limit=100) == events
    assert harness.write("subagent.plan_chain", "alpha", max_total_attempts=2, **plan)["accepted"] is True


def test_cli_reservation_can_only_start_through_the_runner(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    reserved = harness.write(
        "subagent.reserve",
        "alpha",
        task_id="work",
        expected_revision=1,
        chain_id=chain,
        requested_model="first",
        requested_effort="high",
        invocation={"mode": "cli", "argv": [sys.executable, "-c", "pass"], "harness_family": "fixture"},
    )["result"]

    with pytest.raises(DeliveryError) as wrong_entry:
        harness.begin("alpha", reserved)

    assert wrong_entry.value.code == "LAUNCH_PLAN_INVALID"
    assert harness.query("subagent.status", "alpha", attempt_id=reserved["attempt_id"])["state"] == "RESERVED"


def assert_cannot_yield_with_actionable_task(harness, project):
    harness.write(
        "session.bind",
        project,
        session_id="leader-session",
        harness="codex",
        capabilities={"workers_survive_turn": True},
    )
    with pytest.raises(DeliveryError) as actionable:
        harness.write(
            "session.yield",
            project,
            session_id="leader-session",
            expected_revision=1,
            waiting_on=["work"],
            resume_trigger="next user message",
        )
    assert actionable.value.code == "ACTIONABLE_WORK"


def test_leader_cannot_yield_with_an_unstarted_reservation(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    assert harness.reserve("alpha", chain)["state"] == "RESERVED"
    assert_cannot_yield_with_actionable_task(harness, "alpha")


def test_leader_cannot_yield_when_its_queued_task_can_start(competing_projects):
    harness = competing_projects
    alpha_chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    beta_chain = harness.plan_chain("beta", harness.candidates("beta"))
    active = harness.begin("alpha", harness.reserve("alpha", alpha_chain))
    active = harness.attempt_command("bind", "alpha", active, handle="fixture:holding-slot")
    assert harness.reserve("beta", beta_chain)["state"] == "QUEUED"
    harness.attempt_command("confirm_exit", "alpha", active, exit_code=1, evidence_ref="fixture:actual-exit")
    assert_cannot_yield_with_actionable_task(harness, "beta")


def test_delegated_leader_token_has_worker_scope_even_for_another_leader_task(local_delivery):
    daemon = local_delivery
    configuration = json.loads(daemon.resources.read_bytes())
    group = configuration["g"]
    group["maxConcurrent"] = 2
    group["pool"]["leader"] = group["pool"]["test"]
    daemon.resources.write_text(json.dumps(configuration), encoding="utf-8")
    register_project(daemon, "alpha")

    def write(command, request_name, **payload):
        return daemon.cli(command, scope_id="alpha", request_id=request_name, **payload)["result"]

    write(
        "baseline.confirm", "confirm-delegation-fixture", expected_revision=0,
        baseline={"requirements": ["Separate Worker and operator authority"]},
        raw_message="Approve the delegated-worker fixture.", actor_id="fixture-user",
    )
    project = daemon.cli("project.status", scope_id="alpha")["project"]
    write(
        "plan.commit", "plan-delegation-fixture", expected_revision=0, baseline_ref=project["baseline_ref"],
        tasks=[task(task_id) | {"role": "leader"} for task_id in ("own", "other")],
    )
    write("run.start", "start-delegation-fixture", expected_revision=0)
    daemon.cli(
        "resources.observe", scope_id="authority", request_id="observe-delegation-fixture",
        observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"},
    )
    candidates = daemon.cli("resources.candidates", scope_id="alpha", role="leader", config_groups=["g"])
    option = candidates["candidates"][0]["option_id"]
    attempts = {}
    for task_id in ("own", "other"):
        chain = write(
            "subagent.plan_chain", f"chain-{task_id}", task_id=task_id, expected_revision=1, config_groups=["g"],
            ordered_option_ids=[option], selection_reason="Use the approved delegated Leader option.",
        )
        held = write(
            "subagent.reserve", f"reserve-{task_id}", task_id=task_id, expected_revision=1, chain_id=chain["chain_id"],
            requested_model="fixture", requested_effort="high",
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"},
        )
        starting = write(
            "subagent.begin", f"begin-{task_id}", attempt_id=held["attempt_id"], expected_revision=held["revision"],
            ticket=held["ticket"], plan_digest=held["plan_digest"],
        )
        attempts[task_id] = write(
            "subagent.bind", f"bind-{task_id}", attempt_id=starting["attempt_id"],
            expected_revision=starting["revision"], handle=f"fixture:{task_id}",
        )

    delegated = write(
        "credential.issue", "delegate-own-attempt", role="leader", identity="delegated-leader", task_id="own",
        attempt_id=attempts["own"]["attempt_id"],
    )["token"]
    front_leader = issue_leader_credential(daemon, "alpha")
    result_ref = write("object.put", "other-output-fixture", content="A valid object in the scoped project.")["object_ref"]

    async def exercise():
        async def call(token, command, **payload):
            return await request(command, {"scope_id": "alpha", **payload}, home=daemon.home, token=token)

        own = await call(delegated, "task.get", task_id="own")
        assert own["task_id"] == "own"
        own_attempt = await call(delegated, "subagent.status", attempt_id=attempts["own"]["attempt_id"])
        assert own_attempt["state"] == "RUNNING"
        other = await call(front_leader, "task.get", task_id="other")
        other_attempt_id = attempts["other"]["attempt_id"]
        before = await call(front_leader, "subagent.status", attempt_id=other_attempt_id)
        assert before["state"] == "RUNNING"

        forbidden = [
            ("task.get", {"task_id": "other"}),
            ("task.context", {"task_id": "other"}),
            ("subagent.status", {"attempt_id": other_attempt_id}),
            ("task.submit_result", {
                "request_id": "delegated-cross-task-result",
                "attempt_id": other_attempt_id,
                "expected_revision": other["task_revision"],
                "manifest": {
                    "schema_version": 1,
                    "project_id": "alpha",
                    "task_id": "other",
                    "task_revision": other["task_revision"],
                    "task_brief_digest": other["brief_digest"],
                    "attempt_id": other_attempt_id,
                    "authority_epoch": project["epoch"],
                    "outcome": "OUTPUT_READY",
                    "outputs": [{"kind": "object", "ref": result_ref}],
                },
            }),
        ]
        for command, payload in forbidden:
            with pytest.raises(DeliveryError) as denied:
                await call(delegated, command, **payload)
            assert denied.value.code == "PERMISSION_REQUIRED"

        assert await call(front_leader, "task.get", task_id="other") == other
        assert await call(front_leader, "subagent.status", attempt_id=other_attempt_id) == before

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
