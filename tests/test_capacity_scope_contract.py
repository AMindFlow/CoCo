"""Verify independently allocated capacity through two real Controller sockets."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_controller_contract import task
from test_execution_contract import start_arguments
from test_transport_contract import LocalDelivery, local_delivery, register_project


def configure(daemon):
    register_project(daemon, "alpha")
    baseline = daemon.cli("baseline.confirm", scope_id="alpha", request_id="baseline", expected_revision=0,
                          baseline={"requirements": ["Local capacity"]}, raw_message="Approve fixture", actor_id="tester")
    daemon.cli("plan.commit", scope_id="alpha", request_id="plan", expected_revision=0,
               baseline_ref=baseline["result"]["baseline_ref"], tasks=[task("first"), task("second")])
    daemon.cli("run.start", scope_id="alpha", request_id="run", expected_revision=0)
    daemon.cli("resources.observe", scope_id="authority", request_id="host-visible",
               observation={"signal": "HOST_EXPOSED", "source": "local fixture", "harness": "fixture"})


def reserve(daemon, name):
    selection = daemon.cli("resources.candidates", scope_id="alpha", role="test", config_groups=["g"])
    [option] = selection["candidates"]
    chain = daemon.cli("subagent.plan_chain", scope_id="alpha", task_id=name, request_id=f"chain-{name}",
                       expected_revision=1, config_groups=["g"], ordered_option_ids=[option["option_id"]],
                       selection_reason="Controller-local fixture")["result"]
    return daemon.cli("subagent.reserve", scope_id="alpha", task_id=name, request_id=f"reserve-{name}",
                      expected_revision=1, chain_id=chain["chain_id"], requested_model="fixture", requested_effort="high",
                      invocation={"mode": "native", "tool": "spawn", "arguments": {},
                                  "harness_family": "fixture"})["result"]


def test_separate_controllers_admit_by_local_capacity_without_creating_identity(local_delivery):
    left = local_delivery
    workspace = left.workspace / "second-controller"
    workspace.mkdir()
    resources = workspace / "resources.json"
    second_config = json.loads(left.resources.read_text())
    second_config["g"]["maxConcurrent"] = 2
    resources.write_text(json.dumps(second_config))

    def report(daemon, *, capacity, identity=None):
        for command in ("resources.candidates", "resources.diagnose"):
            result = daemon.cli(command, scope_id="alpha", role="test", config_groups=["g"])
            assert result["capacity_scope"] == "controller_local"
            assert result["capacity_by_group"]["g"]["maxConcurrent"] == capacity
            if identity is None:
                assert "authority_id" not in result
            else:
                assert result["authority_id"] == identity

    with TemporaryDirectory(prefix="cc-") as directory:
        right = LocalDelivery(Path(directory), workspace, resources)
        try:
            right.start()
            configure(left)
            configure(right)
            for _ in range(2):
                report(left, capacity=1)
                report(right, capacity=2)
            left_id = left.cli("handoff.authority", scope_id="authority", request_id="pair")["authority_id"]
            report(left, capacity=1, identity=left_id)
            report(right, capacity=2)
            right_id = right.cli("handoff.authority", scope_id="authority", request_id="pair")["authority_id"]
            assert left_id != right_id

            for daemon in (left, right):
                first = reserve(daemon, "first")
                assert first["state"] == "RESERVED"
                began = daemon.cli("subagent.begin", scope_id="alpha", request_id="begin-first",
                                   **start_arguments(first))["result"]
                assert began["state"] == "STARTING"
            denied = left.cli_process("subagent.begin", {"scope_id": "alpha", "request_id": "begin-second",
                                                        **start_arguments(reserve(left, "second"))})
            assert denied.returncode != 0 and json.loads(denied.stderr)["error"]["code"] == "SLOT_UNAVAILABLE"
            second = reserve(right, "second")
            assert second["state"] == "RESERVED"
            assert right.cli("subagent.begin", scope_id="alpha", request_id="begin-second",
                             **start_arguments(second))["result"]["state"] == "STARTING"
            report(left, capacity=1, identity=left_id)
            report(right, capacity=2, identity=right_id)
        finally:
            right.close()
