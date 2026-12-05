"""Black-box Controller checks for AC-001 through AC-004."""

import asyncio
import json
import subprocess
import sys
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from cli.client import request
from controller.core import Caller, Controller
from controller.errors import DeliveryError
from controller.specs import SpecError, validate_profile
from controller.workspaces import prepare_workspace


@dataclass
class ControllerFixture:
    root: Path

    def __post_init__(self):
        self.resource_source = self.root / "orchestrator.json"
        self.state_dir = self.root / "state"
        self.request_ids = count(1)
        self.operator = Caller("operator", "operator")
        self.write_resources()
        self.controller = Controller(self.state_dir, self.resource_source)

    def write_resources(self, limit=1, models=("first", "second")):
        pool = [{"model": model, "effort": "high", "harness": "native"} for model in models]
        config = {
            "g": {
                "maxConcurrent": limit,
                "pool": {"test": pool, "develop": pool},
            }
        }
        self.resource_source.write_text(json.dumps(config), encoding="utf-8")

    def restart(self):
        self.controller.close()
        self.controller = Controller(self.state_dir, self.resource_source)

    @staticmethod
    def leader(project):
        return Caller(f"leader-{project}", "leader", project_id=project)

    def write(self, command, project, *, caller=None, request_id=None, **payload):
        return self.controller.execute(
            command,
            {
                "scope_id": project,
                "request_id": request_id or f"request-{next(self.request_ids)}",
                **payload,
            },
            caller or self.leader(project),
        )

    def query(self, command, project, /, *, caller=None, **payload):
        return self.controller.execute(
            command, {"scope_id": project, **payload}, caller or self.leader(project)
        )

    def register(self, project):
        workspace = self.root / project
        workspace.mkdir()
        self.write(
            "project.register",
            project,
            caller=self.operator,
            expected_absent=True,
            name="same-name",
            repository_id=f"repo-{project}",
            target_branch="main",
            workspace=str(workspace),
            policy={},
        )

    def confirm_baseline(self, project, *, spec_object_refs=()):
        baseline = {"requirements": ["REQ-1"]}
        if spec_object_refs:
            baseline["spec_object_refs"] = list(spec_object_refs)
        self.write(
            "baseline.confirm",
            project,
            expected_revision=0,
            baseline=baseline,
            raw_message="Approve the fixture baseline.",
            actor_id="fixture-user",
        )
        return self.query("project.status", project)["project"]["baseline_ref"]

    def ready_project(self, project):
        self.register(project)
        baseline_ref = self.confirm_baseline(project)
        self.write(
            "plan.commit",
            project,
            expected_revision=0,
            baseline_ref=baseline_ref,
            tasks=[task("work")],
        )
        self.write("run.start", project, expected_revision=0)

    def observe_native(self):
        self.write(
            "resources.observe",
            "authority",
            caller=self.operator,
            observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "native"},
        )

    def candidates(self, project):
        return self.query("resources.candidates", project, role="test", config_groups=["g"])

    def plan_chain(self, project, candidates, *, task_id="work", expected_revision=None):
        if expected_revision is None:
            expected_revision = self.query("task.get", project, task_id=task_id)["task_revision"]
        return self.write(
            "subagent.plan_chain",
            project,
            task_id=task_id,
            expected_revision=expected_revision,
            config_groups=["g"],
            ordered_option_ids=[candidate["option_id"] for candidate in candidates["candidates"]],
            selection_reason="Use the currently configured order.",
        )["result"]["chain_id"]

    def reserve(self, project, chain_id, model="first", *, task_id="work", expected_revision=None):
        if expected_revision is None:
            expected_revision = self.query("task.get", project, task_id=task_id)["task_revision"]
        return self.write(
            "subagent.reserve",
            project,
            task_id=task_id,
            expected_revision=expected_revision,
            chain_id=chain_id,
            requested_model=model,
            requested_effort="high",
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]

    def attempt_command(self, command, project, attempt, **payload):
        return self.write(
            f"subagent.{command}",
            project,
            attempt_id=attempt["attempt_id"],
            expected_revision=attempt["revision"],
            **payload,
        )["result"]

    def begin(self, project, attempt):
        return self.attempt_command(
            "begin", project, attempt, ticket=attempt["ticket"], plan_digest=attempt["plan_digest"]
        )


def task(task_id, *, dependencies=(), owned_paths=(), goal="Inspect the fixture."):
    return {
        "task_id": task_id,
        "role": "test",
        "kind": "analysis",
        "goal": goal,
        "owned_paths": list(owned_paths),
        "dependencies": list(dependencies),
    }


@pytest.fixture
def harness(tmp_path):
    instance = ControllerFixture(tmp_path)
    try:
        yield instance
    finally:
        instance.controller.close()


@pytest.fixture
def competing_projects(harness):
    harness.ready_project("alpha")
    harness.ready_project("beta")
    harness.observe_native()
    return harness


def test_confirmed_write_replays_original_result_before_cas_even_after_restart(harness):
    harness.register("alpha")
    baseline_ref = harness.confirm_baseline("alpha")
    plan = {
        "request_id": "commit-alpha-plan",
        "expected_revision": 0,
        "baseline_ref": baseline_ref,
        "tasks": [task("work")],
    }
    committed = harness.write("plan.commit", "alpha", **plan)
    assert committed["accepted"] is True
    before = harness.query("events.read", "alpha", cursor=0, limit=100)

    harness.restart()

    assert harness.write("plan.commit", "alpha", **plan) == committed
    with pytest.raises(DeliveryError) as collision:
        harness.write("plan.commit", "alpha", **(plan | {"tasks": [task("other")]}))
    assert collision.value.code == "STATE_CONFLICT"
    with pytest.raises(DeliveryError) as stale:
        harness.write("plan.commit", "alpha", **(plan | {"request_id": "new-request"}))
    assert stale.value.code == "STATE_CONFLICT"
    assert harness.query("events.read", "alpha", cursor=0, limit=100) == before
    assert harness.query("task.get", "alpha", task_id="work")["task_id"] == "work"


def test_same_named_projects_and_same_task_id_remain_scoped(harness):
    harness.ready_project("alpha")
    harness.ready_project("beta")
    first = harness.query("project.status", "alpha")["project"]
    second = harness.query("project.status", "beta")["project"]
    assert first["name"] == second["name"] == "same-name"
    assert first["repository_id"] != second["repository_id"]

    for command, payload in (
        ("project.status", {}),
        ("task.get", {"task_id": "work"}),
        ("events.read", {"cursor": 0, "limit": 100}),
    ):
        with pytest.raises(DeliveryError) as cross_scope:
            harness.query(command, "beta", caller=harness.leader("alpha"), **payload)
        assert cross_scope.value.code == "PERMISSION_REQUIRED"


@pytest.mark.parametrize(
    ("tasks", "code"),
    [
        (
            [task("first", dependencies=["second"]), task("second", dependencies=["first"])],
            "DEPENDENCY_CYCLE",
        ),
        ([task("first", dependencies=["missing"])], "DEPENDENCY_UNSATISFIED"),
        (
            [task("first", owned_paths=["src/shared.py"]), task("second", owned_paths=["src/shared.py"])],
            "WRITE_SCOPE_CONFLICT",
        ),
    ],
    ids=["cycle", "missing_dependency", "shared_write_path"],
)
def test_invalid_dag_does_not_commit_tasks_or_events(harness, tasks, code):
    harness.register("alpha")
    baseline_ref = harness.confirm_baseline("alpha")
    before = harness.query("events.read", "alpha", cursor=0, limit=100)

    with pytest.raises(DeliveryError) as invalid:
        harness.write("plan.commit", "alpha", expected_revision=0, baseline_ref=baseline_ref, tasks=tasks)
    assert invalid.value.code == code

    assert harness.query("project.status", "alpha")["tasks"] == []
    assert harness.query("events.read", "alpha", cursor=0, limit=100) == before
    assert harness.write(
        "plan.commit", "alpha", expected_revision=0, baseline_ref=baseline_ref, tasks=[task("valid")]
    )["accepted"] is True


@pytest.mark.parametrize("stored_object", [False, True], ids=["unknown_digest", "unapproved_object"])
def test_plan_rejects_unapproved_spec_digest_and_pins_default_snapshot(harness, stored_object):
    harness.register("alpha")
    baseline_ref = harness.confirm_baseline("alpha")
    digest = "a" * 64
    if stored_object:
        draft = harness.write("object.put", "alpha", content="Unapproved draft spec.")
        digest = draft["result"]["object_ref"]
    before = harness.query("project.status", "alpha")
    events = harness.query("events.read", "alpha", cursor=0, limit=100)

    with pytest.raises(DeliveryError) as unapproved:
        harness.write(
            "plan.commit",
            "alpha",
            expected_revision=0,
            baseline_ref=baseline_ref,
            tasks=[task("work") | {"effective_specs_digest": f"sha256:{digest}"}],
        )

    assert unapproved.value.code == "EVIDENCE_STALE"
    assert harness.query("project.status", "alpha") == before
    assert harness.query("events.read", "alpha", cursor=0, limit=100) == events
    harness.write("plan.commit", "alpha", expected_revision=0, baseline_ref=baseline_ref, tasks=[task("work")])
    pinned = harness.query("task.get", "alpha", task_id="work")["effective_specs_digest"]
    assert pinned == before["project"]["effective_specs_digest"] == f"sha256:{baseline_ref}"


@pytest.mark.parametrize(
    ("fault", "code"),
    [("missing", "RECOVERY_INCOMPLETE"), ("corrupted", "OBJECT_CORRUPT")],
)
def test_reserved_ticket_cannot_begin_when_its_approved_spec_object_is_unreadable(harness, fault, code):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    reserved = harness.reserve("alpha", chain)
    baseline_ref = harness.query("project.status", "alpha")["project"]["baseline_ref"]
    (source,) = (harness.state_dir / "projects").glob(f"*/objects/{baseline_ref}")
    original = source.read_bytes()
    quarantine = harness.root / "quarantined-spec"
    if fault == "missing":
        source.rename(quarantine)
    else:
        source.write_text("Bytes do not match the approved digest.", encoding="utf-8")

    try:
        with pytest.raises(DeliveryError) as unavailable:
            harness.begin("alpha", reserved)
        assert unavailable.value.code == code
    finally:
        if fault == "missing":
            quarantine.rename(source)
        else:
            source.write_bytes(original)

    observed = harness.query("subagent.status", "alpha", attempt_id=reserved["attempt_id"])
    assert observed["state"] not in {"STARTING", "RUNNING"}


def test_two_projects_with_same_free_capacity_snapshot_cannot_overbook(competing_projects):
    harness = competing_projects
    alpha_view = harness.candidates("alpha")
    beta_view = harness.candidates("beta")
    assert alpha_view["capacity_by_group"]["g"]["available_for_admission"] == 1
    assert beta_view["capacity_by_group"]["g"]["available_for_admission"] == 1
    alpha_chain = harness.plan_chain("alpha", alpha_view)
    beta_chain = harness.plan_chain("beta", beta_view)

    alpha = harness.reserve("alpha", alpha_chain)
    beta = harness.reserve("beta", beta_chain)

    assert alpha["state"] == "RESERVED"
    assert beta["state"] == "QUEUED"
    with pytest.raises(DeliveryError) as full:
        harness.begin("beta", beta)
    assert full.value.code == "SLOT_UNAVAILABLE"
    waiting_view = harness.candidates("beta")
    assert waiting_view["capacity_by_group"]["g"]["available_for_admission"] == 0
    assert waiting_view["candidates"][0]["availability"] == "EXPECTED_AVAILABLE"


def test_unknown_start_survives_restart_and_holds_capacity(competing_projects):
    harness = competing_projects
    alpha_chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    beta_chain = harness.plan_chain("beta", harness.candidates("beta"))
    alpha = harness.begin("alpha", harness.reserve("alpha", alpha_chain))
    alpha = harness.attempt_command(
        "report_start_failure",
        "alpha",
        alpha,
        failure_class="RESOURCE_AUTH",
        evidence_ref="fixture:spawn-returned-no-handle",
        confirmed_not_created=False,
    )
    assert alpha["state"] == "SUSPECT"

    harness.restart()
    harness.observe_native()

    observed = harness.query("subagent.status", "alpha", attempt_id=alpha["attempt_id"])
    assert observed["state"] == "SUSPECT"
    with pytest.raises(DeliveryError) as unknown:
        harness.attempt_command("next_fallback", "alpha", observed)
    assert unknown.value.code == "OPERATION_UNKNOWN"
    assert harness.reserve("beta", beta_chain)["state"] == "QUEUED"


def test_cancel_request_holds_capacity_until_confirmed_exit(competing_projects):
    harness = competing_projects
    alpha_chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    beta_chain = harness.plan_chain("beta", harness.candidates("beta"))
    alpha = harness.begin("alpha", harness.reserve("alpha", alpha_chain))
    alpha = harness.attempt_command("bind", "alpha", alpha, handle="fixture:running")
    alpha = harness.attempt_command("cancel", "alpha", alpha)
    assert alpha["state"] == "CANCEL_REQUESTED"

    beta = harness.reserve("beta", beta_chain)
    assert beta["state"] == "QUEUED"
    with pytest.raises(DeliveryError) as full:
        harness.begin("beta", beta)
    assert full.value.code == "SLOT_UNAVAILABLE"

    alpha = harness.attempt_command(
        "confirm_exit", "alpha", alpha, exit_code=1, evidence_ref="fixture:observed-exit"
    )
    assert alpha["state"] == "CANCELLED"
    assert harness.begin("beta", beta)["state"] == "STARTING"


def test_bad_reload_keeps_last_good_but_valid_removal_rechecks_reserved_ticket(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    before = harness.candidates("alpha")
    first = before["candidates"][0]["option_id"]
    chain = harness.plan_chain("alpha", before)
    attempt = harness.reserve("alpha", chain)

    harness.resource_source.write_text('{"g":', encoding="utf-8")

    after_bad_reload = harness.candidates("alpha")
    assert after_bad_reload["configuration_revision"] == before["configuration_revision"]
    assert after_bad_reload["candidates"][0]["option_id"] == first

    harness.write_resources(models=("second",))

    after_removal = harness.candidates("alpha")
    assert after_removal["configuration_revision"] != before["configuration_revision"]
    assert first not in [candidate["option_id"] for candidate in after_removal["candidates"]]
    with pytest.raises(DeliveryError):
        harness.begin("alpha", attempt)
    observed = harness.query("subagent.status", "alpha", attempt_id=attempt["attempt_id"])
    assert observed["state"] not in {"STARTING", "RUNNING"}


def test_lower_limit_rechecks_unstarted_reservation_without_stopping_started_attempt(competing_projects):
    harness = competing_projects
    harness.write_resources(limit=2)
    alpha_chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    beta_chain = harness.plan_chain("beta", harness.candidates("beta"))
    alpha = harness.begin("alpha", harness.reserve("alpha", alpha_chain))
    beta = harness.reserve("beta", beta_chain)
    assert beta["state"] == "RESERVED"

    harness.write_resources(limit=1)

    capacity = harness.candidates("beta")["capacity_by_group"]["g"]
    assert capacity["maxConcurrent"] == 1
    assert capacity["available_for_admission"] == 0
    with pytest.raises(DeliveryError) as full:
        harness.begin("beta", beta)
    assert full.value.code == "SLOT_UNAVAILABLE"
    assert harness.attempt_command("bind", "alpha", alpha, handle="fixture:late-bind")["state"] == "RUNNING"


def test_confirmed_resource_failure_advances_approved_chain_and_overrides_host_signal(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    candidates = harness.candidates("alpha")
    first, second = [candidate["option_id"] for candidate in candidates["candidates"]]
    chain = harness.plan_chain("alpha", candidates)
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    attempt = harness.attempt_command(
        "report_start_failure",
        "alpha",
        attempt,
        failure_class="RESOURCE_AUTH",
        evidence_ref="fixture:auth-rejected-before-start",
        confirmed_not_created=True,
    )

    harness.observe_native()
    eligible = harness.candidates("alpha")["candidates"]
    assert [candidate["option_id"] for candidate in eligible] == [second]

    fallback = harness.attempt_command("next_fallback", "alpha", attempt)
    assert fallback["chain_id"] == chain
    assert [option["option_id"] for option in fallback["options"]] == [first, second]
    assert fallback["options"][fallback["cursor"]]["option_id"] == second


def test_business_failure_does_not_advance_resource_chain(harness):
    harness.ready_project("alpha")
    harness.observe_native()
    chain = harness.plan_chain("alpha", harness.candidates("alpha"))
    attempt = harness.begin("alpha", harness.reserve("alpha", chain))
    attempt = harness.attempt_command("bind", "alpha", attempt, handle="fixture:test-execution")
    attempt = harness.attempt_command(
        "confirm_exit",
        "alpha",
        attempt,
        exit_code=1,
        evidence_ref="fixture:failed-business-assertion",
        failure_class="BUSINESS_TEST",
    )

    with pytest.raises(DeliveryError) as business_failure:
        harness.attempt_command("next_fallback", "alpha", attempt)
    assert business_failure.value.code == "FALLBACK_NOT_ALLOWED"
    assert len(harness.candidates("alpha")["candidates"]) == 2


def test_delegated_implementation_requires_a_ready_oracle_before_booking_capacity(harness):
    harness.register("alpha")
    baseline_ref = harness.confirm_baseline("alpha")
    harness.write(
        "plan.commit",
        "alpha",
        expected_revision=0,
        baseline_ref=baseline_ref,
        tasks=[task("work") | {"role": "develop", "kind": "change", "owned_paths": ["src/feature.py"]}],
    )
    harness.write("run.start", "alpha", expected_revision=0)
    harness.observe_native()
    view = harness.query("resources.candidates", "alpha", role="develop", config_groups=["g"])
    chain = harness.plan_chain("alpha", view)

    with pytest.raises(DeliveryError) as missing_oracle:
        harness.reserve("alpha", chain)

    assert missing_oracle.value.code == "ORACLE_NOT_READY"
    assert harness.query("project.status", "alpha")["attempts"] == []
    after = harness.query("resources.candidates", "alpha", role="develop", config_groups=["g"])
    assert after["capacity_by_group"]["g"]["available_for_admission"] == 1


@pytest.mark.parametrize(
    ("issue_ref", "expected_error"),
    [("https://github.com/example/project/issues/42", None), (None, "SPEC_SOURCE_MISSING")],
    ids=["issue-linked", "issue-required"],
)
def test_optional_oracle_uses_frozen_profile_and_keeps_issue_requirement(harness, issue_ref, expected_error):
    harness.register("alpha")
    repository = harness.root / "alpha"
    subprocess.run(["git", "-C", str(repository), "init", "--initial-branch=main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Fixture"], check=True)
    subprocess.run(["git", "-C", str(repository), "config", "user.email", "fixture@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "--allow-empty", "-m", "Fixture baseline"],
                   check=True, capture_output=True)
    base_commit = subprocess.run(["git", "-C", str(repository), "rev-parse", "HEAD"], check=True,
                                 capture_output=True, text=True).stdout.strip()
    project = harness.controller.store.get("alpha", "project", "alpha")
    profile = validate_profile({
        **{key: value for key, value in project["spec_profile"].items() if key != "profile_revision"},
        "issue_link_required_for_implementation": True,
        "oracle_required_before_delegated_implementation": False,
    })
    harness.controller.store.put("alpha", "project", "alpha", {**project, "spec_profile": profile}, project["revision"])
    baseline_ref = harness.confirm_baseline("alpha")
    work = task("work") | {
        "role": "develop", "kind": "change", "owned_paths": ["src/feature.py"],
    }
    if issue_ref is not None:
        work["issue_ref"] = issue_ref
    harness.write("plan.commit", "alpha", expected_revision=0, baseline_ref=baseline_ref, tasks=[work])
    frozen = harness.query("task.get", "alpha", task_id="work")
    assert frozen["spec_workflow_profile"]["revision"] == profile["profile_revision"]
    assert frozen.get("oracle_ref") is None
    harness.write("run.start", "alpha", expected_revision=0)
    prepare_workspace(harness.controller.store, "alpha", "work", expected_revision=frozen["task_revision"],
                      branch="work/feature", base_commit=base_commit)
    frozen = harness.query("task.get", "alpha", task_id="work")
    harness.observe_native()
    view = harness.query("resources.candidates", "alpha", role="develop", config_groups=["g"])
    chain = harness.write(
        "subagent.plan_chain", "alpha", task_id="work", expected_revision=frozen["task_revision"],
        config_groups=["g"], ordered_option_ids=[candidate["option_id"] for candidate in view["candidates"]],
        selection_reason="Use the currently configured order.",
    )["result"]["chain_id"]

    if expected_error:
        with pytest.raises((DeliveryError, SpecError)) as missing_issue:
            harness.write(
                "subagent.reserve", "alpha", task_id="work", expected_revision=frozen["task_revision"],
                chain_id=chain, requested_model="first", requested_effort="high",
                invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
            )
        assert missing_issue.value.code == expected_error, str(missing_issue.value)
        assert harness.query("project.status", "alpha")["attempts"] == []
        return

    reserved = harness.write(
        "subagent.reserve", "alpha", task_id="work", expected_revision=frozen["task_revision"],
        chain_id=chain, requested_model="first", requested_effort="high",
        invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
    )["result"]
    assert reserved["state"] == "RESERVED"
    begun = harness.begin("alpha", reserved)
    assert begun["state"] == "STARTING"


@pytest.mark.parametrize("same_baseline", [False, True], ids=["stale_baseline", "matching_baseline"])
def test_only_reviewed_oracle_from_matching_baseline_unlocks_develop(harness, same_baseline):
    harness.register("alpha")
    current_result = harness.write("object.put", "alpha", content="Current approved specification.")
    earlier_result = harness.write("object.put", "alpha", content="Earlier approved specification.")
    current_spec = current_result["result"]["object_ref"]
    earlier_spec = earlier_result["result"]["object_ref"]
    baseline_ref = harness.confirm_baseline("alpha", spec_object_refs=[current_spec, earlier_spec])
    approved = f"sha256:{current_spec}"
    earlier = f"sha256:{earlier_spec}"
    harness.write(
        "plan.commit",
        "alpha",
        expected_revision=0,
        baseline_ref=baseline_ref,
        tasks=[
            task("author") | {"effective_specs_digest": approved if same_baseline else earlier},
            task("work") | {
                "role": "develop",
                "kind": "change",
                "owned_paths": ["src/feature.py"],
                "effective_specs_digest": approved,
            },
        ],
    )
    harness.write("run.start", "alpha", expected_revision=0)
    harness.observe_native()
    tester = Caller("oracle-author", "test", project_id="alpha", task_id="author")
    content = harness.write(
        "object.put",
        "alpha",
        caller=tester,
        content="Given the approved fixture input, observe the required output and reject a missing dependency.",
    )["result"]["object_ref"]
    review = harness.write(
        "object.put", "alpha", content="Leader reviewed the required output and missing-dependency example."
    )["result"]["object_ref"]
    author_chain = harness.plan_chain("alpha", harness.candidates("alpha"), task_id="author")
    author = harness.begin("alpha", harness.reserve("alpha", author_chain, task_id="author"))
    author = harness.attempt_command("bind", "alpha", author, handle="fixture:oracle-author")
    author_task = harness.query("task.get", "alpha", task_id="author")
    project = harness.query("project.status", "alpha")["project"]
    harness.write(
        "task.submit_result",
        "alpha",
        caller=tester,
        attempt_id=author["attempt_id"],
        expected_revision=1,
        execution_ended=True,
        exit_code=0,
        manifest={
            "schema_version": 1,
            "project_id": "alpha",
            "task_id": "author",
            "task_revision": 1,
            "task_brief_digest": author_task["brief_digest"],
            "attempt_id": author["attempt_id"],
            "authority_epoch": project["epoch"],
            "outcome": "OUTPUT_READY",
            "outputs": [{"kind": "object", "ref": content}],
        },
    )
    reported = harness.query("subagent.status", "alpha", attempt_id=author["attempt_id"])
    assert reported["state"] == "RUNNING"
    assert harness.candidates("alpha")["capacity_by_group"]["g"]["available_for_admission"] == 0
    ended = harness.attempt_command("confirm_exit", "alpha", reported, exit_code=0, evidence_ref="host:completed")
    assert ended["state"] == "SUCCEEDED"
    oracle_input = {
        "task_id": "work",
        "expected_revision": 1,
        "author_attempt_id": author["attempt_id"],
        "content_ref": content,
        "review_ref": review,
        "oracle_id": "fixture-oracle",
    }

    if not same_baseline:
        with pytest.raises(DeliveryError) as stale:
            harness.write("oracle.register", "alpha", **oracle_input)
        assert stale.value.code == "EVIDENCE_STALE"
        assert harness.query("task.get", "alpha", task_id="work").get("oracle_ref") is None
        return

    registered = harness.write("oracle.register", "alpha", **oracle_input)["result"]
    assert registered["oracle_id"] == "fixture-oracle"
    assert registered["ready_event_id"]
    harness.restart()
    assert harness.query("task.get", "alpha", task_id="work")["oracle_ref"]
    available = harness.query("resources.candidates", "alpha", role="develop", config_groups=["g"])
    chain = harness.plan_chain("alpha", available)
    implementation = harness.reserve("alpha", chain)
    assert implementation["state"] == "RESERVED"
    assert implementation["attempt_id"] != author["attempt_id"]


def test_daemon_clients_share_state_and_reject_forged_result_from_real_process(harness):
    worker = """
import json
import os
import sys
from pathlib import Path

context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text())
with Path("worker-starts").open("a") as starts:
    starts.write("started\\n")
context["task_id"] = "unrelated-task"
context["outcome"] = "OUTPUT_READY"
context["outputs"] = [{"kind": "object", "ref": context["task_brief_digest"]}]
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context))
sys.stdout.write("o" * 300_000)
sys.stderr.write("e" * 300_000)
"""

    async def exercise(home, daemon, log_path):
        async with asyncio.timeout(10):
            while True:
                if daemon.poll() is not None:
                    pytest.fail(f"daemon exited during startup: {log_path.read_text()}")
                try:
                    await request("daemon.health", {"scope_id": "authority"}, home=home)
                except (FileNotFoundError, ConnectionRefusedError):
                    await asyncio.sleep(0.025)
                else:
                    break

        registration = {
            "scope_id": "alpha",
            "request_id": "daemon-register-alpha",
            "expected_absent": True,
            "name": "fixture-project",
            "repository_id": "fixture-repo",
            "target_branch": "main",
            "workspace": str(harness.root),
            "policy": {},
        }
        first_client, second_client = await asyncio.gather(
            request("project.register", registration, home=home),
            request("project.register", registration, home=home),
        )
        assert first_client == second_client
        assert first_client["accepted"] is True
        issued = await request(
            "credential.issue",
            {"scope_id": "alpha", "request_id": "issue-alpha-leader", "identity": "alpha-leader", "role": "leader"},
            home=home,
        )
        token = issued["result"]["token"]
        await request(
            "resources.observe",
            {
                "scope_id": "authority",
                "request_id": "observe-available-fixture",
                "observation": {"signal": "HOST_EXPOSED", "source": "fixture", "harness": "native"},
            },
            home=home,
        )

        async def write(command, **payload):
            response = await request(
                command,
                {"scope_id": "alpha", "request_id": f"ipc-{command}", **payload},
                home=home,
                token=token,
            )
            assert response["accepted"] is True
            return response["result"]

        async def read(command, **payload):
            return await request(command, {"scope_id": "alpha", **payload}, home=home, token=token)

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
        candidates = await read("resources.candidates", role="test", config_groups=["g"])
        chain = await write(
            "subagent.plan_chain",
            task_id="work",
            expected_revision=1,
            config_groups=["g"],
            ordered_option_ids=[candidates["candidates"][0]["option_id"]],
            selection_reason="Check the temporary result manifest.",
        )
        attempt = await write(
            "subagent.reserve",
            task_id="work",
            expected_revision=1,
            chain_id=chain["chain_id"],
            requested_model="first",
            requested_effort="high",
            invocation={
                "mode": "cli",
                "argv": [sys.executable, "-c", worker],
                "cwd": str(harness.root),
                "harness_family": "fixture",
            },
        )
        start_request = {
            "scope_id": "alpha",
            "request_id": "ipc-subagent.start",
            "attempt_id": attempt["attempt_id"],
            "expected_revision": attempt["revision"],
            "ticket": attempt["ticket"],
            "plan_digest": attempt["plan_digest"],
        }
        started, retried = await asyncio.gather(
            request("subagent.start", start_request, home=home, token=token),
            request("subagent.start", start_request, home=home, token=token),
        )

        async with asyncio.timeout(10):
            while True:
                try:
                    observed = await read("subagent.status", attempt_id=attempt["attempt_id"])
                except (FileNotFoundError, ConnectionRefusedError):
                    pytest.fail(f"daemon unreachable with exit status {daemon.poll()}: {log_path.read_text()}")
                if observed["state"] in {"FAILED", "SUCCEEDED", "CANCELLED"}:
                    break
                await asyncio.sleep(0.025)

        assert observed["exit_code"] == 0
        assert observed["state"] == "FAILED"
        assert (await read("task.get", task_id="work"))["state"] == "BLOCKED"
        assert started["accepted"] is True
        assert "events_cursor" in started
        assert retried == started
        assert await request("subagent.start", start_request, home=home, token=token) == started
        assert (harness.root / "worker-starts").read_text().splitlines() == ["started"]

    log_path = harness.root / "daemon-test.log"
    with TemporaryDirectory(prefix="cc-") as directory, log_path.open("wb") as log:
        home = Path(directory)
        daemon = subprocess.Popen(
            [
                sys.executable, "-m", "controller.daemon", "--home", str(home),
                "--resources", str(harness.resource_source),
            ],
            stdout=subprocess.DEVNULL,
            stderr=log,
        )
        try:
            asyncio.run(exercise(home, daemon, log_path))
        finally:
            daemon.terminate()
            try:
                daemon.wait(timeout=5)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait(timeout=5)
