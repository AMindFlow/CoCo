"""Execution-context regressions against the real Controller and CLI Runner."""

import asyncio
import json
from pathlib import Path
import sys

import pytest

from controller.context import PLACEHOLDER
from controller.errors import DeliveryError
from controller.jobs import Jobs
from controller.storage import canonical, digest
from controller.workspaces import prepare_workspace
from test_controller_contract import ControllerFixture, task
from test_execution_contract import ExecutionProject, git, start_arguments
from test_transport_contract import local_delivery


@pytest.fixture
def harness(tmp_path):
    instance = ControllerFixture(tmp_path)
    try:
        yield instance
    finally:
        instance.controller.close()


def _plan(harness, supplied, *, register=True):
    if register:
        harness.register("alpha")
    baseline = harness.confirm_baseline("alpha")
    harness.write("plan.commit", "alpha", expected_revision=0, baseline_ref=baseline, tasks=[supplied])
    harness.write("run.start", "alpha", expected_revision=0)
    harness.observe_native()


def _reserve_native(harness, revision, *, role="test", request_id=None):
    options = harness.query("resources.candidates", "alpha", role=role, config_groups=["g"])["candidates"]
    chain = harness.write("subagent.plan_chain", "alpha", task_id="work", expected_revision=revision,
        config_groups=["g"], ordered_option_ids=[options[0]["option_id"]], selection_reason="Exercise the context package")["result"]
    return harness.write("subagent.reserve", "alpha", request_id=request_id, task_id="work",
        expected_revision=revision, chain_id=chain["chain_id"], requested_model=options[0]["entry"]["model"],
        requested_effort=options[0]["entry"]["effort"],
        invocation={"mode": "native", "tool": "spawn", "arguments": {}})["result"]


def test_adopted_historical_rules_require_a_frozen_source(harness):
    _plan(harness, task("work"))
    reserved = _reserve_native(harness, 1)
    attempt = harness.attempt_command("bind", "alpha", harness.begin("alpha", reserved), handle="fixture:rules")
    before = harness.query("task.get", "alpha", task_id="work")
    project = harness.query("project.status", "alpha")["project"]
    store = harness.controller.store
    output = store.object_put("alpha", "Rules were reviewed.")
    reported = harness.write("task.submit_result", "alpha", attempt_id=attempt["attempt_id"], expected_revision=1,
        execution_ended=True, exit_code=0, manifest={"schema_version": 1, "project_id": "alpha", "task_id": "work",
            "attempt_id": attempt["attempt_id"], "task_revision": 1, "task_brief_digest": before["brief_digest"],
            "authority_epoch": project["epoch"], "outcome": "OUTPUT_READY", "outputs": [{"kind": "object", "ref": output}]})["result"]
    done = harness.write("task.complete", "alpha", task_id="work", expected_revision=reported["revision"],
                         review_ref=store.object_put("alpha", "Approved fixture output."))["result"]
    expected = done.pop("rules_snapshot_ref")
    # Persist the historical shape, where the frozen context was the only evidence of applied rules.
    store.put("alpha", "task", "work", done, done["revision"])
    projected = harness.write("checkpoint.create", "alpha", expected_revision=project["revision"])["result"]
    assert projected["manifest"]["task_frontier"][0]["rules_snapshot_ref"] == expected
    assert "rules_snapshot_ref" not in harness.query("task.get", "alpha", task_id="work")

    frozen = json.loads(store.object_get("alpha", attempt["context_ref"]))
    assert frozen["inputs"].pop("instruction_source_commit") is None
    ended = harness.query("subagent.status", "alpha", attempt_id=attempt["attempt_id"])
    ended["context_ref"] = store.object_put("alpha", canonical(frozen))
    store.put("alpha", "attempt", ended["attempt_id"], ended, ended["revision"])
    historical = harness.write("checkpoint.create", "alpha", expected_revision=project["revision"])["result"]
    assert "rules_snapshot_ref" not in historical["manifest"]["task_frontier"][0]
    plan = harness.query("recover.plan", "alpha")
    assert plan["selected_checkpoint"] == historical["checkpoint_id"]
    assert plan["rebuild_reasons"] == {"work": "TASK_RULES_UNAVAILABLE"}


def test_native_begin_returns_frozen_role_context_and_only_loads_applicable_markdown(harness, monkeypatch):
    phase = "phase/example"
    repo = harness.root / "alpha"
    repo.mkdir()
    harness.write("project.register", "alpha", caller=harness.operator, expected_absent=True, name="context-fixture",
                  repository_id="repo-alpha", target_branch=phase, workspace=str(repo), policy={})
    git(repo, "init", f"--initial-branch={phase}")
    (repo / "AGENTS.md").write_text("Project rules.\n")
    (repo / "src").mkdir()
    (repo / "src" / "AGENTS.md").write_text("Source rules.\n")
    (repo / "other").mkdir()
    (repo / "other" / "AGENTS.md").write_bytes(b"\xff")
    (repo / "legacy.md").write_bytes(b"\xff")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Pin scoped project rules")
    base = git(repo, "rev-parse", "HEAD")
    supplied = task("work", owned_paths=["src/file.py"], goal="Review 的执行范围") | {
        "role": "develop", "protected_inputs": ["contracts/approved.json"],
        "acceptance_criteria": ["Keep the approved contract."],
        "inputs": {"contracts": [{"ref": "contracts/approved.json", "revision": "contract-abc"}]},
        "target_branch": phase,
    }
    _plan(harness, supplied, register=False)
    prepared = prepare_workspace(harness.controller.store, "alpha", "work", expected_revision=1,
                                 branch="feature/context", base_commit=base)
    attempt = _reserve_native(harness, prepared["task_revision"], role="develop")
    context_ref = attempt["context_ref"]
    original = harness.controller.store.object_get("alpha", context_ref)
    plan = {key: value for key, value in attempt.items() if key not in {"plan_digest", "revision"}}
    assert attempt["plan_digest"] == digest(plan)
    context = json.loads(original)
    assert original == canonical(context).encode()
    assert context["run_id"] == harness.query("project.status", "alpha")["project"]["run_id"] == "initial"
    assert [rule["source"] for rule in context["role_rules"]] == ["common.md", "roles/develop.md"]
    assert [rule["path"] for rule in context["applicable_instructions"]] == ["AGENTS.md", "src/AGENTS.md"]
    for field in ("inputs", "target_branch", "protected_inputs", "acceptance_criteria"):
        assert context["task_brief"][field] == supplied[field]
    assert context["result_protocol"]["destination"] == "task.submit_result"

    from controller import context as context_module
    def regenerate():
        pytest.fail("begin and task.context must use the reserved context")
    monkeypatch.setattr(context_module, "_skill_root", regenerate)
    started = harness.begin("alpha", attempt)
    assert started["context_ref"] == context_ref
    assert started["context_transport"] == "native_host"
    assert started["context_consumption"] == "UNVERIFIED"
    assert harness.query("task.context", "alpha", task_id="work", attempt_id=attempt["attempt_id"]) == context


def test_analysis_without_a_worktree_uses_immutable_rules_with_a_plain_baseline_attachment(harness):
    harness.register("alpha")
    repo = Path(harness.controller.project("alpha")["workspace"])
    git(repo, "init", "--initial-branch=main")
    (repo / "AGENTS.md").write_text("Root rules from the registered repository.\n")
    (repo / "unrelated").mkdir()
    (repo / "unrelated" / "AGENTS.md").write_bytes(b"\xff")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Freeze the rule source")
    commit = git(repo, "rev-parse", "HEAD")
    attachment = harness.write("object.put", "alpha", content="# An approved legacy Markdown attachment")
    ref = attachment["result"]["object_ref"]
    baseline = harness.confirm_baseline("alpha", spec_object_refs=[ref])
    harness.write("plan.commit", "alpha", expected_revision=0, baseline_ref=baseline,
                  tasks=[task("work") | {"effective_specs_digest": "sha256:" + ref}])
    harness.write("run.start", "alpha", expected_revision=0)
    harness.observe_native()
    attempt = _reserve_native(harness, 1)
    package = harness.query("task.context", "alpha", task_id="work", attempt_id=attempt["attempt_id"])
    assert package["inputs"]["instruction_source_commit"] == commit
    assert package["inputs"]["spec_object_ref"] == ref
    assert [(ref["path"], ref["content"]) for ref in package["applicable_instructions"]] == [
        ("AGENTS.md", "Root rules from the registered repository.\n"),
    ]

    (repo / "AGENTS.md").write_text("A later working copy.\n")
    harness.restart()
    started = harness.begin("alpha", attempt)
    assert started["context_ref"] == attempt["context_ref"]
    assert harness.query("task.context", "alpha", task_id="work", attempt_id=attempt["attempt_id"]) == package


def test_budget_failure_does_not_reserve_and_begin_rechecks_frozen_package(harness):
    _plan(harness, task("work"))
    core = harness.controller
    project = core.project("alpha")
    core.save("alpha", "project", "alpha", {**project, "policy": {"context_budget_bytes": 64}})
    with pytest.raises(DeliveryError) as reserve:
        _reserve_native(harness, 1)
    assert reserve.value.code == "CONTEXT_BUDGET_EXCEEDED"
    assert core.store.find("alpha", "attempt") == []

    project = core.project("alpha")
    core.save("alpha", "project", "alpha", {**project, "policy": {"context_budget_bytes": 65536}})
    attempt = _reserve_native(harness, 1)
    project = core.project("alpha")
    core.save("alpha", "project", "alpha", {**project, "policy": {"context_budget_bytes": 64}})
    with pytest.raises(DeliveryError) as begin:
        harness.begin("alpha", attempt)
    assert begin.value.code == "CONTEXT_BUDGET_EXCEEDED"
    assert core.attempt("alpha", attempt["attempt_id"])["state"] == "RESERVED"


def test_analysis_rejects_a_nested_git_workspace_before_reservation(harness):
    repo = harness.root / "checkout"
    repo.mkdir()
    nested = repo / "src"
    nested.mkdir()
    git(repo, "init", "--initial-branch=main")
    (repo / "AGENTS.md").write_text("Applicable checkout root rules.\n")
    (nested / "sample.txt").write_text("Analysis input.\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Pin analysis input and root rules")
    harness.write("project.register", "alpha", caller=harness.operator, expected_absent=True, name="nested",
                  repository_id="42", target_branch="main", workspace=str(nested))
    _plan(harness, task("work"), register=False)
    with pytest.raises(DeliveryError) as denied:
        _reserve_native(harness, 1)
    assert denied.value.code == "WORKSPACE_CONFLICT"
    assert harness.query("project.status", "alpha")["attempts"] == []


def test_cli_inline_replaces_only_the_complete_argument(local_delivery):
    project = ExecutionProject(local_delivery, local_delivery.workspace)
    output = project.write("object.put", content="Observed by the temporary Python command")["object_ref"]
    script = """
import json
import os
from pathlib import Path
import sys
assert sys.argv[2] == "literal@COCO_CONTEXT@"
context = sys.argv[1].encode("utf-8")
assert context == Path(os.environ["COCO_CONTEXT_PATH"]).read_bytes()
Path("observed-context.json").write_bytes(context)
manifest = json.loads(context)
manifest["outcome"] = "OUTPUT_READY"
manifest["outputs"] = [{"kind": "object", "ref": sys.argv[3]}]
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(manifest))
"""
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", script, PLACEHOLDER, "literal" + PLACEHOLDER, output]}
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    assert held["context_transport"] == "argv_inline"
    project.write("subagent.start", **start_arguments(held))
    done = project.wait_for_attempt(held["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})
    assert done["state"] == "SUCCEEDED"
    assert done["context_consumption"] == "UNVERIFIED"
    observed = json.loads((local_delivery.workspace / "observed-context.json").read_bytes())
    assert observed == project.read("task.context", task_id="work", attempt_id=held["attempt_id"])


def test_handoff_authority_command_pairs_a_stable_local_identity(local_delivery):
    first = local_delivery.cli("handoff.authority", scope_id="authority", request_id="pair-local-1")
    second = local_delivery.cli("handoff.authority", scope_id="authority", request_id="pair-local-2")
    assert first == second and first["authority_id"]


def test_fenced_project_cannot_enqueue_new_jobs_except_private_export(harness):
    _plan(harness, task("work"))
    core = harness.controller
    project = core.project("alpha")
    core.save("alpha", "project", "alpha", {**project, "authority_status": "RELINQUISHED",
        "control_status": "RECOVERY_READ_ONLY"})

    async def exercise():
        jobs = Jobs(core)
        with pytest.raises(DeliveryError) as denied:
            jobs.submit("specs.snapshot", {"scope_id": "alpha", "request_id": "late"},
                        harness.operator, lambda: pytest.fail("Fenced source job ran"))
        assert denied.value.code == "AUTHORITY_LOST"
        assert core.store.find("alpha", "job") == []

        accepted = jobs.submit("handoff.export", {"scope_id": "alpha", "request_id": "export"},
                               harness.operator, lambda: {"read_only": True})
        await asyncio.gather(*jobs.running)
        assert core.store.get("alpha", "job", accepted["job_id"])["status"] == "SUCCEEDED"

    asyncio.run(exercise())
