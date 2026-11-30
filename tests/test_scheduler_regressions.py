"""Regression tests for reachable scheduling and execution-lifetime failures."""

import asyncio
import sys
import time
from itertools import count

import pytest

from cli.client import request
from controller.core import Caller
from controller.errors import DeliveryError

from test_controller_contract import competing_projects, harness, task
from test_transport_contract import issue_leader_credential, local_delivery, register_project


def test_older_queue_entry_keeps_next_capacity_when_new_reservation_arrives(competing_projects):
    controller = competing_projects
    controller.ready_project("gamma")
    alpha_chain = controller.plan_chain("alpha", controller.candidates("alpha"))
    beta_chain = controller.plan_chain("beta", controller.candidates("beta"))
    gamma_chain = controller.plan_chain("gamma", controller.candidates("gamma"))

    active = controller.begin("alpha", controller.reserve("alpha", alpha_chain))
    active = controller.attempt_command("bind", "alpha", active, handle="fixture:occupying-slot")
    older = controller.reserve("beta", beta_chain)
    assert older["state"] == "QUEUED"
    controller.attempt_command("confirm_exit", "alpha", active, exit_code=1, evidence_ref="fixture:exited")

    newer = controller.reserve("gamma", gamma_chain)

    assert newer["state"] == "QUEUED"
    assert controller.begin("beta", older)["state"] == "STARTING"
    with pytest.raises(DeliveryError) as waiting:
        controller.begin("gamma", newer)
    assert waiting.value.code == "SLOT_UNAVAILABLE"


@pytest.mark.parametrize("finished", [False, True], ids=["new_attempt_running", "task_done"])
def test_old_failed_attempt_cannot_reset_current_task_state(harness, finished):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    older = harness.begin("alpha", harness.reserve("alpha", chain))
    older = harness.attempt_command(
        "report_start_failure",
        "alpha",
        older,
        failure_class="RESOURCE_AUTH",
        evidence_ref="fixture:failed-before-start",
        confirmed_not_created=True,
    )
    harness.attempt_command("next_fallback", "alpha", older)
    newer = harness.begin("alpha", harness.reserve("alpha", chain, model="second"))
    newer = harness.attempt_command("bind", "alpha", newer, handle="fixture:replacement")
    if finished:
        result_ref = harness.write("object.put", "alpha", content="Verified work.")["result"]["object_ref"]
        work = harness.query("task.get", "alpha", task_id="work")
        epoch = harness.query("project.status", "alpha")["project"]["epoch"]
        harness.write(
            "task.submit_result",
            "alpha",
            caller=Caller("replacement-worker", "test", project_id="alpha", task_id="work"),
            attempt_id=newer["attempt_id"],
            expected_revision=1,
            manifest={
                "schema_version": 1,
                "project_id": "alpha",
                "task_id": "work",
                "task_revision": 1,
                "task_brief_digest": work["brief_digest"],
                "attempt_id": newer["attempt_id"],
                "authority_epoch": epoch,
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": result_ref}],
            },
        )
        observed = harness.query("subagent.status", "alpha", attempt_id=newer["attempt_id"])
        harness.attempt_command("confirm_exit", "alpha", observed, exit_code=0, evidence_ref="fixture:exited")
        current = harness.query("task.get", "alpha", task_id="work")
        review_ref = harness.write("object.put", "alpha", content="Accepted work.")["result"]["object_ref"]
        harness.write("task.complete", "alpha", task_id="work", expected_revision=current["revision"], review_ref=review_ref)

    with pytest.raises(DeliveryError) as stale:
        harness.attempt_command("next_fallback", "alpha", older)

    assert stale.value.code == "STATE_CONFLICT"
    assert harness.query("task.get", "alpha", task_id="work")["state"] == ("DONE" if finished else "ACTIVE")
    observed = harness.query("subagent.status", "alpha", attempt_id=newer["attempt_id"])
    assert observed["state"] == ("SUCCEEDED" if finished else "RUNNING")
    capacity = harness.candidates("alpha")["capacity_by_group"]["g"]
    assert capacity["available_for_admission"] == (1 if finished else 0)


def test_business_failure_cannot_be_bypassed_by_committing_a_new_resource_chain(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    failed = harness.begin("alpha", harness.reserve("alpha", chain))
    failed = harness.attempt_command("bind", "alpha", failed, handle="fixture:business-test")
    harness.attempt_command(
        "confirm_exit",
        "alpha",
        failed,
        exit_code=1,
        evidence_ref="fixture:business-test-failed",
        failure_class="BUSINESS_TEST",
    )

    view = harness.candidates("alpha")
    replacement_chain = harness.write(
        "subagent.plan_chain",
        "alpha",
        task_id="work",
        expected_revision=1,
        config_groups=["g"],
        ordered_option_ids=[candidate["option_id"] for candidate in reversed(view["candidates"])],
        selection_reason="Retry the failed business check with another resource.",
    )["result"]["chain_id"]
    for chain_id, model in ((chain, "first"), (replacement_chain, "second")):
        with pytest.raises(DeliveryError) as blocked:
            harness.reserve("alpha", chain_id, model=model)
        assert blocked.value.code == "STATE_CONFLICT"

    status = harness.query("project.status", "alpha")
    assert [attempt["attempt_id"] for attempt in status["attempts"]] == [failed["attempt_id"]]
    assert harness.query("task.get", "alpha", task_id="work")["state"] == "BLOCKED"


def test_restart_with_invalid_source_uses_latest_previously_adopted_configuration(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    earlier = harness.candidates("alpha")
    harness.write_resources(limit=2, models=("second", "third"))
    adopted = harness.candidates("alpha")
    assert adopted["configuration_revision"] != earlier["configuration_revision"]
    assert adopted["capacity_by_group"]["g"]["maxConcurrent"] == 2

    malformed = '{"g":'
    harness.resource_source.write_text(malformed, encoding="utf-8")
    harness.restart()
    harness.observe_native()

    recovered = harness.candidates("alpha")
    assert recovered["configuration_revision"] == adopted["configuration_revision"]
    assert recovered["capacity_by_group"]["g"]["maxConcurrent"] == 2
    assert [item["option_id"] for item in recovered["candidates"]] == [
        item["option_id"] for item in adopted["candidates"]
    ]
    assert harness.resource_source.read_text(encoding="utf-8") == malformed


def test_leader_cannot_claim_a_live_cli_attempt_has_exited(local_delivery):
    daemon = local_delivery
    register_project(daemon, "alpha")
    token = issue_leader_credential(daemon, "alpha")
    daemon.cli(
        "resources.observe",
        scope_id="authority",
        request_id="observe-cli-fixture",
        observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"},
    )
    worker = """
import json
import os
import sys
import time
from pathlib import Path

Path("live-worker").touch()
deadline = time.monotonic() + 20
while not Path("release-worker").exists():
    if time.monotonic() >= deadline:
        sys.exit(25)
    time.sleep(0.025)
manifest = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text())
manifest["schema_version"] = 1
manifest["outcome"] = "OUTPUT_READY"
manifest["outputs"] = [{"kind": "object", "ref": sys.argv[1]}]
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(manifest))
"""

    async def exercise():
        requests = count(1)

        async def read(command, **payload):
            return await request(command, {"scope_id": "alpha", **payload}, home=daemon.home, token=token)

        async def write(command, **payload):
            response = await request(
                command,
                {"scope_id": "alpha", "request_id": f"cli-exit-{next(requests)}", **payload},
                home=daemon.home,
                token=token,
            )
            return response["result"]

        await write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": ["REQ-1"]},
            raw_message="Approve the fixture baseline.",
            actor_id="fixture-user",
        )
        project = (await read("project.status"))["project"]
        await write("plan.commit", expected_revision=0, baseline_ref=project["baseline_ref"], tasks=[task("work")])
        await write("run.start", expected_revision=0)
        output = await write("object.put", content="The gate allowed the worker to finish.")
        candidates = await read("resources.candidates", role="test", config_groups=["g"])
        chain = await write(
            "subagent.plan_chain",
            task_id="work",
            expected_revision=1,
            config_groups=["g"],
            ordered_option_ids=[candidates["candidates"][0]["option_id"]],
            selection_reason="Observe a real CLI process until exit.",
        )
        attempt = await write(
            "subagent.reserve",
            task_id="work",
            expected_revision=1,
            chain_id=chain["chain_id"],
            requested_model="fixture",
            requested_effort="high",
            invocation={
                "mode": "cli",
                "argv": [sys.executable, "-c", worker, output["object_ref"]],
                "cwd": str(daemon.workspace),
                "harness_family": "fixture",
            },
        )
        attempt_id = attempt["attempt_id"]
        await write(
            "subagent.start",
            attempt_id=attempt_id,
            expected_revision=attempt["revision"],
            ticket=attempt["ticket"],
            plan_digest=attempt["plan_digest"],
        )
        while True:
            running = await read("subagent.status", attempt_id=attempt_id)
            if running["state"] == "RUNNING" and (daemon.workspace / "live-worker").exists():
                break
            await asyncio.sleep(0.025)
        work = await read("task.get", task_id="work")

        with pytest.raises(DeliveryError) as fabricated_result:
            await write(
                "task.submit_result",
                attempt_id=attempt_id,
                expected_revision=1,
                execution_ended=True,
                exit_code=0,
                manifest={
                    "schema_version": 1,
                    "project_id": "alpha",
                    "task_id": "work",
                    "task_revision": 1,
                    "task_brief_digest": work["brief_digest"],
                    "attempt_id": attempt_id,
                    "authority_epoch": project["epoch"],
                    "outcome": "OUTPUT_READY",
                    "outputs": [{"kind": "object", "ref": output["object_ref"]}],
                },
            )
        assert fabricated_result.value.code == "PERMISSION_REQUIRED"

        with pytest.raises(DeliveryError) as fabricated_exit:
            await write(
                "subagent.confirm_exit",
                attempt_id=attempt_id,
                expected_revision=running["revision"],
                exit_code=0,
                evidence_ref="fixture:unobserved-exit",
            )
        assert fabricated_exit.value.code == "PERMISSION_REQUIRED"
        assert (await read("subagent.status", attempt_id=attempt_id))["state"] == "RUNNING"
        capacity = (await read("resources.candidates", role="test", config_groups=["g"]))["capacity_by_group"]["g"]
        assert capacity["available_for_admission"] == 0

        (daemon.workspace / "release-worker").touch()
        while True:
            finished = await read("subagent.status", attempt_id=attempt_id)
            if finished["state"] in {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"}:
                break
            await asyncio.sleep(0.025)
        assert finished["state"] == "SUCCEEDED"

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
