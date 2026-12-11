"""Independent AT-59 checks over frozen context delivery and recovery summaries."""

import asyncio
from hashlib import sha256
import json
import sys

import pytest

from cli.client import request
from controller.core import Caller
from controller.errors import DeliveryError

from test_controller_contract import competing_projects, harness, task
from test_execution_contract import ExecutionProject, git, start_arguments
from test_spec_activation_contract import approval_payload, record_spec, register_snapshot_scope, snapshot
from test_transport_contract import local_delivery


@pytest.mark.parametrize("inline", [True, False], ids=["inline_argument", "file_only"])
def test_real_cli_receives_exact_content_addressed_context(local_delivery, inline):
    project = ExecutionProject(local_delivery, local_delivery.workspace)
    output = project.write("object.put", content="The fixture process observed its context.")["object_ref"]
    worker = """
import json
import os
import sys
from pathlib import Path

context = Path(os.environ["COCO_CONTEXT_PATH"]).read_bytes()
Path("observed-context").write_bytes(context)
Path("observed-argv").write_text(sys.argv[1], encoding="utf-8")
manifest = json.loads(context)
manifest.update(outcome="OUTPUT_READY", outputs=[{"kind": "object", "ref": sys.argv[2]}])
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(manifest))
"""
    marker = "@COCO_CONTEXT@" if inline else "an ordinary argument 工"
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", worker, marker, output], "harness_family": "fixture"}
    reserved = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    frozen = project.read("object.get", object_ref=reserved["context_ref"])["content"].encode("utf-8")
    assert sha256(frozen).hexdigest() == reserved["context_ref"]
    bounded = json.loads(frozen)
    assert len(frozen) <= bounded["context_budget_bytes"]
    assert [rule["source"] for rule in bounded["role_rules"]] == ["common.md", "roles/test.md"]
    assert bounded["task_brief"]["target_branch"] == "main"
    project.write("subagent.start", **start_arguments(reserved))
    finished = project.wait_for_attempt(reserved["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})

    assert finished["state"] == "SUCCEEDED"
    assert (local_delivery.workspace / "observed-context").read_bytes() == frozen
    passed_argument = (local_delivery.workspace / "observed-argv").read_bytes()
    assert passed_argument == (frozen if inline else marker.encode("utf-8"))
    assert finished["context_consumption"] == "UNVERIFIED"


def test_native_context_stays_bound_across_queue_rejection_and_new_attempt(competing_projects):
    harness = competing_projects
    alpha_chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    occupying = harness.begin("alpha", harness.reserve("alpha", alpha_chain))
    occupying = harness.attempt_command("bind", "alpha", occupying, handle="fixture:holding-capacity")
    beta_option = harness.candidates("beta")["candidates"][0]["option_id"]
    chain = harness.write(
        "subagent.plan_chain", "beta", task_id="work", expected_revision=1, config_groups=["g"],
        ordered_option_ids=[beta_option], selection_reason="Exercise a queued native attempt and a retry.",
        max_attempts_per_candidate=2, max_total_attempts=2,
    )["result"]["chain_id"]
    queued = harness.reserve("beta", chain)
    assert queued["state"] == "QUEUED"
    frozen = harness.query("task.context", "beta", task_id="work", attempt_id=queued["attempt_id"])
    assert frozen["attempt_id"] == queued["attempt_id"]
    assert frozen["context_transport"] == "native_host"

    with pytest.raises(DeliveryError) as unavailable:
        harness.begin("beta", queued)
    assert unavailable.value.code == "SLOT_UNAVAILABLE"
    still_queued = harness.query("subagent.status", "beta", attempt_id=queued["attempt_id"])
    assert still_queued["plan_digest"] == queued["plan_digest"]
    assert still_queued["context_ref"] == queued["context_ref"]
    harness.attempt_command("confirm_exit", "alpha", occupying, exit_code=1, evidence_ref="fixture:exit")

    with pytest.raises(DeliveryError) as wrong_digest:
        harness.attempt_command(
            "begin", "beta", queued, ticket=queued["ticket"], plan_digest=occupying["plan_digest"],
        )
    assert wrong_digest.value.code == "LAUNCH_PLAN_INVALID"
    began = harness.begin("beta", queued)
    assert began["context_ref"] == queued["context_ref"]
    assert began["context_consumption"] == "UNVERIFIED"
    worker = Caller("beta-worker", "test", project_id="beta", task_id="work", delegated=True)
    assert harness.query("task.context", "beta", caller=worker, task_id="work", attempt_id=queued["attempt_id"]) == frozen

    bound = harness.attempt_command("bind", "beta", began, handle="fixture:beta")
    harness.attempt_command("confirm_exit", "beta", bound, exit_code=1, evidence_ref="fixture:retryable-exit")
    task_record = harness.query("task.get", "beta", task_id="work")
    harness.write("task.retry", "beta", task_id="work", expected_revision=task_record["revision"], reason="Retry fixture execution")
    next_attempt = harness.reserve("beta", chain)
    assert next_attempt["context_ref"] != queued["context_ref"]
    with pytest.raises(DeliveryError) as stale:
        harness.query("task.context", "beta", task_id="work", attempt_id=queued["attempt_id"])
    assert stale.value.code == "EVIDENCE_STALE"


def test_read_only_native_context_keeps_approved_git_rules_after_restart(local_delivery):
    daemon = local_delivery
    repo = daemon.workspace
    git(repo, "init", "-b", "main")
    root_rule = "Use the approved project rules.\n"
    local_rule = "Apply the scoped source inspection rule.\n"
    (repo / "AGENTS.md").write_text(root_rule)
    source = repo / "src"
    source.mkdir()
    (source / "AGENTS.md").write_text(local_rule)
    git(repo, "add", "AGENTS.md", "src/AGENTS.md")
    approved_commit = record_spec(repo, 1, "Read only the approved task scope.")
    register_snapshot_scope(daemon, "analysis")
    official = snapshot(daemon, "analysis", "pin-official", approved_commit)
    assert official["status"] == "SUCCEEDED"
    selected = daemon.cli("baseline.confirm", **approval_payload("analysis", "approve-snapshot", official["job_id"]))["result"]

    git(repo, "switch", "-c", "phase/proposal")
    (repo / "AGENTS.md").write_text("These phase rules are unapproved.\n")
    git(repo, "add", "AGENTS.md")
    git(repo, "commit", "-m", "Propose a different rule")
    (source / "AGENTS.md").write_text("These working-copy rules are dirty.\n")

    scope = {"scope_id": "analysis"}
    daemon.cli("plan.commit", **scope, request_id="plan-readonly", expected_revision=0, baseline_ref=selected["baseline_ref"],
               tasks=[task("review", owned_paths=["src/tool.py"])])
    daemon.cli("run.start", **scope, request_id="run-readonly", expected_revision=0)
    daemon.cli("resources.observe", scope_id="authority", request_id="host-fixture-visible",
               observation={"signal": "HOST_EXPOSED", "source": "local fixture", "harness": "fixture"})
    candidates = daemon.cli("resources.candidates", **scope, role="test", config_groups=["g"], task_id="review")
    [option] = candidates["candidates"]
    chain = daemon.cli("subagent.plan_chain", **scope, request_id="chain-readonly", task_id="review", expected_revision=1,
                       config_groups=["g"], ordered_option_ids=[option["option_id"]], selection_reason="Inspect approved rules.")["result"]
    held = daemon.cli("subagent.reserve", **scope, request_id="reserve-readonly", task_id="review", expected_revision=1,
                      chain_id=chain["chain_id"], requested_model="fixture", requested_effort="high",
                      invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"})["result"]
    context_selector = {**scope, "task_id": "review", "attempt_id": held["attempt_id"]}
    archived = daemon.cli("object.get", **scope, object_ref=held["context_ref"])["content"].encode()
    assert sha256(archived).hexdigest() == held["context_ref"]

    (repo / "AGENTS.md").write_text("The working copy changed again after reserve.\n")
    daemon.close()
    daemon.start()
    started = daemon.cli("subagent.begin", **scope, request_id="begin-readonly", **start_arguments(held))["result"]
    assert started["state"] == "STARTING" and started["context_ref"] == held["context_ref"]
    capability = daemon.cli("credential.issue", **scope, request_id="analysis-capability", role="test", identity="rules-reader",
                            task_id="review", attempt_id=held["attempt_id"])["result"]["token"]
    scoped = asyncio.run(request("task.context", context_selector, home=daemon.home, token=capability))
    assert scoped == json.loads(archived)
    assert scoped["inputs"]["instruction_source_commit"] == approved_commit
    assert scoped["inputs"]["effective_specs_digest"] == official["result"]["digest"]
    assert [(entry["path"], entry["content"]) for entry in scoped["applicable_instructions"]] == [
        ("AGENTS.md", root_rule), ("src/AGENTS.md", local_rule),
    ]
    assert [rule["source"] for rule in scoped["role_rules"]] == ["common.md", "roles/test.md"]


def test_resume_brief_is_bounded_and_retains_required_recovery_routing_after_restart(harness):
    workspace = harness.root / "resume-repo"
    workspace.mkdir()
    budget = 1024
    harness.write(
        "project.register", "alpha", caller=harness.operator, expected_absent=True, name="resume-fixture",
        repository_id="resume-repo", target_branch="main", workspace=str(workspace),
        policy={"context_budget_bytes": budget},
    )
    historical_marker = "PRIVATE_OLD_APPROVAL_TEXT"
    harness.write(
        "baseline.confirm", "alpha", expected_revision=0, baseline={"requirements": ["Retain current intent"]},
        raw_message=historical_marker * 100, actor_id="fixture-user",
    )
    project = harness.query("project.status", "alpha")["project"]
    tasks = [task(f"task-{index}", goal="保留可恢复任务约束。" * 9) for index in range(7)]
    harness.write("plan.commit", "alpha", expected_revision=0, baseline_ref=project["baseline_ref"], tasks=tasks)
    harness.restart()

    summary = harness.query("resume.brief", "alpha")
    rendered = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert len(rendered) <= budget
    assert historical_marker.encode() not in rendered
    assert summary["baseline_ref"] == project["baseline_ref"]
    assert summary["details_command"] == "project.status"
    assert 0 < summary["omitted_tasks"] < len(tasks)
    assert summary["task_count"] == len(summary["tasks"]) + summary["omitted_tasks"] == len(tasks)
    assert summary["tasks"][0]["goal"] == tasks[0]["goal"]
