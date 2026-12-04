"""Independent contract tests for COCO-BETA-R5: shared reviewed Oracle ownership and dual passthrough."""

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess

import pytest

from controller.core import Caller
from controller.errors import DeliveryError
from controller.specs import SpecError
from controller.workspaces import prepare_workspace
from test_controller_contract import ControllerFixture, task

CONTRACT_VERSION = "1.0"
ORACLE_BLOCKED_CODES = {"SPEC_ORACLE_NOT_READY", "ORACLE_NOT_READY"}
ORACLE_STALE_OR_BLOCKED_CODES = {"SPEC_ORACLE_NOT_READY", "ORACLE_NOT_READY", "EVIDENCE_STALE"}
ORACLE_REGISTER_REQUIRED_FIELDS = {
    "scope_id",
    "request_id",
    "task_id",
    "expected_revision",
    "author_attempt_id",
    "content_ref",
    "review_ref",
    "oracle_id",
}
ORACLE_REGISTER_LEGACY_FIELDS = {
    "oracle_content_ref": "content_ref",
    "expected_task_revision": "expected_revision",
    "attempt_id": "author_attempt_id",
}
ORACLE_DRAFT_REQUIRED_FIELDS = {
    "scope_id",
    "request_id",
    "task_id",
    "expected_revision",
    "author_attempt_id",
    "content_ref",
    "oracle_id",
}
ORACLE_REVIEW_REQUIRED_FIELDS = {
    "scope_id",
    "request_id",
    "oracle_id",
    "expected_revision",
    "review_ref",
    "outcome",
}
SUBJECTIVE_PASS_SUMMARY = "ALL TESTS PASSED - SELF VERIFIED PASS"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=CoCo Fixture",
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.stdout.strip()


def _init_git_repo(repo: Path) -> str:
    _git(repo, "init", "--initial-branch=main")
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "docs").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "feature.py").write_text("def normalize(text: str) -> str:\n    return text\n", encoding="utf-8")
    (repo / "tests" / "test_feature.py").write_text("# placeholder\n", encoding="utf-8")
    (repo / "docs" / "design.md").write_text("# Design\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "Initialize R5 fixture repository")
    return _git(repo, "rev-parse", "HEAD")


@dataclass
class OracleWorkpackFixture:
    harness: ControllerFixture
    project: str = "alpha"
    base_commit: str = ""

    def put_object(self, content: str, *, caller: Caller | None = None) -> str:
        return self.harness.write(
            "object.put",
            self.project,
            caller=caller,
            content=content,
        )["result"]["object_ref"]

    def task(self, task_id: str) -> dict:
        return self.harness.query("task.get", self.project, task_id=task_id)

    def attempts(self) -> list[dict]:
        return self.harness.query("project.status", self.project)["attempts"]

    def events(self, kind: str | None = None) -> list[dict]:
        items = self.harness.query("events.read", self.project, cursor=0, limit=500)
        if kind is None:
            return items
        return [item for item in items if item["kind"] == kind]

    def plan_chain(self, task_id: str, *, role: str) -> str:
        current = self.task(task_id)
        candidates = self.harness.query(
            "resources.candidates",
            self.project,
            role=role,
            config_groups=["g"],
        )
        return self.harness.write(
            "subagent.plan_chain",
            self.project,
            task_id=task_id,
            expected_revision=current["task_revision"],
            config_groups=["g"],
            ordered_option_ids=[candidate["option_id"] for candidate in candidates["candidates"]],
            selection_reason=f"Select approved candidate chain for {task_id}.",
        )["result"]["chain_id"]

    def reserve(self, task_id: str, *, role: str, chain_id: str | None = None, model: str = "first") -> dict:
        current = self.task(task_id)
        selected_chain = chain_id or self.plan_chain(task_id, role=role)
        return self.harness.write(
            "subagent.reserve",
            self.project,
            task_id=task_id,
            expected_revision=current["task_revision"],
            chain_id=selected_chain,
            requested_model=model,
            requested_effort="high",
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]

    def complete_oracle_author(
        self,
        *,
        task_id: str = "author",
        oracle_text: str = "Independent Oracle: normalize strips leading/trailing spaces and collapses internal runs.",
    ) -> tuple[dict, str]:
        author_caller = Caller(f"worker-{task_id}", "test", project_id=self.project, task_id=task_id)
        content_ref = self.put_object(oracle_text, caller=author_caller)
        reserved = self.reserve(task_id, role="test")
        begun = self.harness.begin(self.project, reserved)
        bound = self.harness.attempt_command("bind", self.project, begun, handle=f"fixture:{task_id}")
        current_task = self.task(task_id)
        project_info = self.harness.query("project.status", self.project)["project"]
        self.harness.write(
            "task.submit_result",
            self.project,
            caller=author_caller,
            attempt_id=bound["attempt_id"],
            expected_revision=current_task["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": self.project,
                "task_id": task_id,
                "task_revision": current_task["task_revision"],
                "task_brief_digest": current_task["brief_digest"],
                "attempt_id": bound["attempt_id"],
                "authority_epoch": project_info["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": content_ref}],
            },
        )
        running = self.harness.query("subagent.status", self.project, attempt_id=bound["attempt_id"])
        succeeded = self.harness.attempt_command(
            "confirm_exit",
            self.project,
            running,
            exit_code=0,
            evidence_ref=f"fixture:{task_id}:completed",
        )
        assert succeeded["state"] == "SUCCEEDED"
        return succeeded, content_ref

    def context_for(self, task_id: str, attempt: dict) -> dict:
        queried = self.harness.query("task.context", self.project, task_id=task_id, attempt_id=attempt["attempt_id"])
        stored = json.loads(
            self.harness.query("object.get", self.project, object_ref=attempt["context_ref"])["content"]
        )
        assert queried == stored
        return queried

    def stored_oracle(self, oracle_id: str) -> dict:
        return self.harness.controller.store.get(self.project, "oracle", oracle_id)

    def command_contract(self, target_command: str) -> dict:
        return self.harness.controller.execute(
            "command.contract",
            {"scope_id": self.project, "command": target_command},
            self.harness.leader(self.project),
        )


def _setup_workpack(
    tmp_path: Path,
    *,
    tasks: list[dict] | None = None,
    init_git: bool = False,
    limit: int = 4,
) -> OracleWorkpackFixture:
    harness = ControllerFixture(tmp_path)
    harness.write_resources(limit=limit)
    harness.register("alpha")
    base_commit = ""
    if init_git:
        base_commit = _init_git_repo(harness.root / "alpha")
    baseline_ref = harness.confirm_baseline("alpha")
    default_tasks = [
        task("author", goal="Author independent behavioral oracle."),
        task("test_exec", owned_paths=["tests/test_feature.py"], goal="Write tests implementing the reviewed oracle.")
        | {"role": "test", "kind": "change"},
        task("impl", owned_paths=["src/feature.py"], goal="Implement feature satisfying the reviewed oracle.")
        | {
            "role": "develop",
            "kind": "change",
            "acceptance_criteria": ["AC-1: normalize collapses ASCII whitespace"],
        },
    ]
    harness.write(
        "plan.commit",
        "alpha",
        expected_revision=0,
        baseline_ref=baseline_ref,
        tasks=tasks if tasks is not None else default_tasks,
    )
    harness.write("run.start", "alpha", expected_revision=0)
    harness.observe_native()
    return OracleWorkpackFixture(harness=harness, project="alpha", base_commit=base_commit)


def _expected_oracle_revision(oracle: dict):
    return oracle["oracle_revision"] if "oracle_revision" in oracle else oracle["revision"]


def test_oracle_register_multi_task_binding_and_dual_context_passthrough(tmp_path):
    """COCO-BETA-R5: single oracle.register(..., target_task_ids=[...]) binds both tasks and injects identical oracle metadata."""
    fx = _setup_workpack(tmp_path)
    try:
        author_attempt, content_ref = fx.complete_oracle_author()
        review_ref = fx.put_object("Leader reviewed independent oracle for impl and test_exec.")

        registered = fx.harness.write(
            "oracle.register",
            fx.project,
            task_id="impl",
            target_task_ids=["test_exec"],
            expected_revision=1,
            author_attempt_id=author_attempt["attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id="oracle-shared-1",
        )["result"]

        assert registered["oracle_id"] == "oracle-shared-1"
        assert registered["state"] == "frozen"
        assert set(registered["task_ids"]) == {"impl", "test_exec"}
        assert len(registered["task_ids"]) == 2
        assert not registered.get("blocking_reasons")
        assert registered["ready_event_id"]
        assert registered["review"]["outcome"] == "accepted"
        assert registered["review"]["decision_ref"] == "oracle-review:oracle-shared-1"

        assert fx.task("impl")["oracle_ref"] == "oracle-shared-1"
        assert fx.task("test_exec")["oracle_ref"] == "oracle-shared-1"

        fx.harness.restart()
        stored_oracle = fx.stored_oracle("oracle-shared-1")
        assert stored_oracle["state"] == "frozen"
        assert set(stored_oracle["task_ids"]) == {"impl", "test_exec"}
        expected_revision = _expected_oracle_revision(stored_oracle)
        assert expected_revision is not None

        test_attempt = fx.reserve("test_exec", role="test")
        impl_attempt = fx.reserve("impl", role="develop")
        assert test_attempt["state"] == "RESERVED"
        assert impl_attempt["state"] == "RESERVED"
        assert impl_attempt["attempt_id"] != author_attempt["attempt_id"]

        test_context = fx.context_for("test_exec", test_attempt)
        impl_context = fx.context_for("impl", impl_attempt)
        test_inputs = test_context["inputs"]
        impl_inputs = impl_context["inputs"]

        for key in ("oracle_object_ref", "oracle_id", "oracle_revision"):
            assert key in test_inputs, test_inputs
            assert key in impl_inputs, impl_inputs
            assert test_inputs[key] == impl_inputs[key], (key, test_inputs, impl_inputs)

        assert test_inputs["oracle_object_ref"] == content_ref == stored_oracle["oracle_content_ref"]
        assert test_inputs["oracle_id"] == "oracle-shared-1" == stored_oracle["oracle_id"]
        assert test_inputs["oracle_revision"] == expected_revision
    finally:
        fx.harness.controller.close()


def test_oracle_register_preserves_r2_strictness_and_single_task_compatibility(tmp_path):
    """COCO-BETA-R5: oracle.register preserves reject_unknown=True, validates target_task_ids, and supports single-task callers."""
    fx = _setup_workpack(tmp_path)
    try:
        author_attempt, content_ref = fx.complete_oracle_author()
        review_ref = fx.put_object("Leader reviewed single-task oracle.")

        base_payload = {
            "task_id": "impl",
            "expected_revision": 1,
            "author_attempt_id": author_attempt["attempt_id"],
            "content_ref": content_ref,
            "review_ref": review_ref,
            "oracle_id": "oracle-single-1",
        }

        with pytest.raises(DeliveryError) as unknown_exc:
            fx.harness.write("oracle.register", fx.project, **(base_payload | {"extra_flag": True}))
        assert unknown_exc.value.code == "INPUT_INVALID"
        assert "/extra_flag" in unknown_exc.value.details.get("unknown_fields", [])

        with pytest.raises(DeliveryError) as wrong_type:
            fx.harness.write("oracle.register", fx.project, **(base_payload | {"target_task_ids": "test_exec"}))
        assert wrong_type.value.code == "INPUT_INVALID"
        assert wrong_type.value.details.get("field_path") == "/target_task_ids"
        assert any(
            item.get("field_path") == "/target_task_ids"
            and item.get("expected_type") == "array"
            and item.get("actual_type") == "string"
            for item in wrong_type.value.details.get("type_errors", [])
        ), wrong_type.value.details

        with pytest.raises(DeliveryError) as missing_target:
            fx.harness.write("oracle.register", fx.project, **(base_payload | {"target_task_ids": ["nonexistent"]}))
        assert missing_target.value.code == "NOT_FOUND"
        assert fx.task("impl").get("oracle_ref") is None

        registered = fx.harness.write("oracle.register", fx.project, **base_payload)["result"]
        assert registered["state"] == "frozen"
        assert registered["task_ids"] == ["impl"]
        assert fx.task("impl")["oracle_ref"] == "oracle-single-1"
        assert fx.task("test_exec").get("oracle_ref") is None

        impl_attempt = fx.reserve("impl", role="develop")
        impl_inputs = fx.context_for("impl", impl_attempt)["inputs"]
        stored = fx.stored_oracle("oracle-single-1")
        assert impl_inputs["oracle_object_ref"] == content_ref
        assert impl_inputs["oracle_id"] == "oracle-single-1"
        assert impl_inputs["oracle_revision"] == _expected_oracle_revision(stored)
    finally:
        fx.harness.controller.close()


def test_command_contract_covers_oracle_register_draft_and_review(tmp_path):
    """COCO-BETA-R5: command.contract updates oracle.register with target_task_ids and exposes oracle.draft and oracle.review."""
    fx = _setup_workpack(tmp_path)
    try:
        reg = fx.command_contract("oracle.register")
        assert reg["command"] == "oracle.register"
        assert reg["contract_version"] == CONTRACT_VERSION
        assert ORACLE_REGISTER_REQUIRED_FIELDS <= set(reg["required_fields"])
        assert "target_task_ids" in reg["optional_fields"]
        assert reg["fields"]["target_task_ids"]["type"] == "array"
        for old_name, new_name in ORACLE_REGISTER_LEGACY_FIELDS.items():
            assert reg["legacy_fields"].get(old_name) == new_name

        draft = fx.command_contract("oracle.draft")
        assert draft["command"] == "oracle.draft"
        assert draft["contract_version"] == CONTRACT_VERSION
        assert ORACLE_DRAFT_REQUIRED_FIELDS <= set(draft["required_fields"])
        assert "review_ref" not in draft["required_fields"]
        assert "target_task_ids" in draft["optional_fields"]
        assert "run_id" in draft["optional_fields"]
        assert draft["fields"]["target_task_ids"]["type"] == "array"
        assert draft["fields"]["expected_revision"]["type"] == "integer"

        review = fx.command_contract("oracle.review")
        assert review["command"] == "oracle.review"
        assert review["contract_version"] == CONTRACT_VERSION
        assert ORACLE_REVIEW_REQUIRED_FIELDS <= set(review["required_fields"])
        assert "target_task_ids" in review["optional_fields"]
        assert "run_id" in review["optional_fields"]
        assert review["fields"]["expected_revision"]["type"] == "integer"
        assert review["fields"]["outcome"]["type"] == "string"
    finally:
        fx.harness.controller.close()


def test_oracle_draft_blocks_develop_rejects_non_leader_review_and_keeps_rejected_blocked(tmp_path):
    """COCO-BETA-R5: oracle.draft -> draft blocks develop (0 attempts) -> worker review rejected -> outcome=rejected stays blocked."""
    fx = _setup_workpack(tmp_path)
    try:
        fx.harness.ready_project("beta")
        author_attempt, content_ref = fx.complete_oracle_author()
        reject_review_ref = fx.put_object("Oracle is missing boundary condition coverage; rejected.")
        drafted_events_before = len(fx.events("oracle.drafted"))
        ready_events_before = len(fx.events("oracle.ready"))

        draft = fx.harness.write(
            "oracle.draft",
            fx.project,
            task_id="impl",
            target_task_ids=["test_exec"],
            expected_revision=1,
            author_attempt_id=author_attempt["attempt_id"],
            content_ref=content_ref,
            oracle_id="oracle-draft-reject",
        )["result"]

        assert draft["oracle_id"] == "oracle-draft-reject"
        assert draft["state"] == "draft"
        assert draft["blocking_reasons"] == ["LEADER_REVIEW_REQUIRED"]
        assert draft.get("review") is None
        assert set(draft["task_ids"]) == {"impl", "test_exec"}
        assert len(draft["task_ids"]) == 2
        assert fx.task("impl")["oracle_ref"] == "oracle-draft-reject"
        assert fx.task("test_exec")["oracle_ref"] == "oracle-draft-reject"

        drafted_events = fx.events("oracle.drafted")
        assert len(drafted_events) == drafted_events_before + 1
        assert drafted_events[-1]["data"].get("oracle_id") == "oracle-draft-reject"
        assert len(fx.events("oracle.ready")) == ready_events_before

        impl_chain = fx.plan_chain("impl", role="develop")
        attempts_before = fx.attempts()
        assert not any(item["task_id"] == "impl" for item in attempts_before)

        with pytest.raises((DeliveryError, SpecError)) as draft_blocked:
            fx.reserve("impl", role="develop", chain_id=impl_chain)
        assert draft_blocked.value.code in ORACLE_BLOCKED_CODES
        assert fx.attempts() == attempts_before

        unauthorized_callers = (
            Caller("worker-author", "test", project_id="alpha", task_id="author", delegated=True),
            Caller("worker-impl", "develop", project_id="alpha", task_id="impl", delegated=True),
            Caller("test-non-leader", "test", project_id="alpha", task_id="test_exec", delegated=False),
            Caller("delegated-leader", "leader", project_id="alpha", task_id="author", delegated=True),
            Caller("leader-beta", "leader", project_id="beta"),
        )
        for caller in unauthorized_callers:
            with pytest.raises(DeliveryError) as denied:
                fx.harness.write(
                    "oracle.review",
                    fx.project,
                    caller=caller,
                    oracle_id="oracle-draft-reject",
                    expected_revision=draft["revision"],
                    review_ref=reject_review_ref,
                    outcome="accepted",
                )
            assert denied.value.code == "PERMISSION_REQUIRED"

        assert fx.stored_oracle("oracle-draft-reject")["state"] == "draft"

        rejected = fx.harness.write(
            "oracle.review",
            fx.project,
            oracle_id="oracle-draft-reject",
            expected_revision=draft["revision"],
            review_ref=reject_review_ref,
            outcome="rejected",
        )["result"]
        assert rejected["state"] == "rejected"
        assert len(fx.events("oracle.ready")) == ready_events_before

        with pytest.raises((DeliveryError, SpecError)) as rejected_blocked:
            fx.reserve("impl", role="develop", chain_id=impl_chain)
        assert rejected_blocked.value.code in ORACLE_BLOCKED_CODES
        assert fx.attempts() == attempts_before
    finally:
        fx.harness.controller.close()


def test_oracle_draft_to_review_accepted_freezes_and_unlocks_both_tasks(tmp_path):
    """COCO-BETA-R5: oracle.draft -> oracle.review(outcome='accepted') freezes oracle, records decision/event, unlocks both tasks."""
    fx = _setup_workpack(tmp_path)
    try:
        author_attempt, content_ref = fx.complete_oracle_author()
        accept_review_ref = fx.put_object("Leader accepted independent oracle for implementation and test execution.")

        draft = fx.harness.write(
            "oracle.draft",
            fx.project,
            task_id="impl",
            target_task_ids=["test_exec"],
            expected_revision=1,
            author_attempt_id=author_attempt["attempt_id"],
            content_ref=content_ref,
            oracle_id="oracle-draft-accept",
        )["result"]
        assert draft["state"] == "draft"
        assert draft["blocking_reasons"] == ["LEADER_REVIEW_REQUIRED"]
        assert draft.get("review") is None

        impl_chain = fx.plan_chain("impl", role="develop")
        attempts_before = fx.attempts()
        with pytest.raises((DeliveryError, SpecError)) as draft_blocked:
            fx.reserve("impl", role="develop", chain_id=impl_chain)
        assert draft_blocked.value.code in ORACLE_BLOCKED_CODES
        assert fx.attempts() == attempts_before

        reviewed = fx.harness.write(
            "oracle.review",
            fx.project,
            oracle_id="oracle-draft-accept",
            expected_revision=draft["revision"],
            review_ref=accept_review_ref,
            outcome="accepted",
        )["result"]

        assert reviewed["state"] == "frozen"
        assert not reviewed.get("blocking_reasons")
        assert reviewed["review"]["reviewer_role"] == "leader"
        assert reviewed["review"]["outcome"] == "accepted"
        assert reviewed["review"]["evidence_ref"] == accept_review_ref
        assert reviewed["review"]["decision_ref"] == "oracle-review:oracle-draft-accept"
        assert reviewed["ready_event_id"]

        decision = fx.harness.controller.store.get(fx.project, "decision", "oracle-review:oracle-draft-accept")
        assert decision["outcome"] == "accepted"
        assert decision["oracle_id"] == "oracle-draft-accept"
        assert decision["evidence_ref"] == accept_review_ref
        assert decision["reviewer_role"] == "leader"

        ready_events = fx.events("oracle.ready")
        assert any(event["data"].get("oracle_id") == "oracle-draft-accept" for event in ready_events)

        fx.harness.restart()
        stored_oracle = fx.stored_oracle("oracle-draft-accept")
        expected_revision = _expected_oracle_revision(stored_oracle)

        test_attempt = fx.reserve("test_exec", role="test")
        impl_attempt = fx.reserve("impl", role="develop", chain_id=impl_chain)
        assert test_attempt["state"] == "RESERVED"
        assert impl_attempt["state"] == "RESERVED"

        test_inputs = fx.context_for("test_exec", test_attempt)["inputs"]
        impl_inputs = fx.context_for("impl", impl_attempt)["inputs"]
        assert test_inputs["oracle_object_ref"] == impl_inputs["oracle_object_ref"] == content_ref
        assert test_inputs["oracle_id"] == impl_inputs["oracle_id"] == "oracle-draft-accept"
        assert test_inputs["oracle_revision"] == impl_inputs["oracle_revision"] == expected_revision
    finally:
        fx.harness.controller.close()


def test_acceptance_criteria_change_invalidates_stale_oracle_until_rereviewed(tmp_path):
    """COCO-BETA-R5: changing impl acceptance_criteria via change.apply invalidates old Oracle until re-reviewed for rev 2."""
    fx = _setup_workpack(tmp_path)
    try:
        author_attempt, content_v1 = fx.complete_oracle_author(
            oracle_text="Oracle v1: normalize collapses ASCII spaces."
        )
        review_v1 = fx.put_object("Leader accepted Oracle v1.")

        draft_v1 = fx.harness.write(
            "oracle.draft",
            fx.project,
            task_id="impl",
            target_task_ids=["test_exec"],
            expected_revision=1,
            author_attempt_id=author_attempt["attempt_id"],
            content_ref=content_v1,
            oracle_id="oracle-v1",
        )["result"]
        accepted_v1 = fx.harness.write(
            "oracle.review",
            fx.project,
            oracle_id="oracle-v1",
            expected_revision=draft_v1["revision"],
            review_ref=review_v1,
            outcome="accepted",
        )["result"]
        assert accepted_v1["state"] == "frozen"

        project = fx.harness.controller.project(fx.project)
        proposal = fx.harness.write(
            "change.propose",
            fx.project,
            change_id="ac-change-1",
            expected_plan_revision=project["plan_revision"],
            expected_baseline_revision=project["baseline_revision"],
            raw_message="Tighten impl acceptance criteria to reject empty inputs.",
            actor_id="fixture-user",
            edits=[
                {
                    "task_id": "impl",
                    "expected_task_revision": 1,
                    "patch": {
                        "acceptance_criteria": [
                            "AC-1: normalize collapses ASCII whitespace",
                            "AC-2: empty input raises ValueError",
                        ]
                    },
                }
            ],
        )["result"]
        decision = fx.harness.write(
            "decision.submit",
            fx.project,
            decision_id="approval-ac-change-1",
            kind="change_plan",
            expected_revision=project["baseline_revision"],
            change_id=proposal["change_id"],
            proposal_digest=proposal["proposal_digest"],
            task_ids=sorted(proposal["affected_task_revisions"].keys() | proposal["new_tasks"].keys()),
            actor_id="fixture-user",
            raw_message="Approve updated acceptance criteria for impl.",
        )["result"]
        applied = fx.harness.write(
            "change.apply",
            fx.project,
            change_id=proposal["change_id"],
            expected_revision=proposal["revision"],
            decision_ref=decision["decision_id"],
        )["result"]
        assert applied["state"] == "APPLIED"
        assert fx.task("impl")["task_revision"] == 2

        impl_chain_v2 = fx.plan_chain("impl", role="develop")
        attempts_before = fx.attempts()
        with pytest.raises((DeliveryError, SpecError)) as stale_oracle:
            fx.reserve("impl", role="develop", chain_id=impl_chain_v2)
        assert stale_oracle.value.code in ORACLE_STALE_OR_BLOCKED_CODES
        assert fx.attempts() == attempts_before

        with pytest.raises(DeliveryError) as wrong_rev:
            fx.harness.write(
                "oracle.draft",
                fx.project,
                task_id="impl",
                expected_revision=1,
                author_attempt_id=author_attempt["attempt_id"],
                content_ref=content_v1,
                oracle_id="oracle-stale-rev",
            )
        assert wrong_rev.value.code == "STATE_CONFLICT"

        # Re-author or re-draft + review an updated Oracle for impl revision 2.
        review_v2 = fx.put_object("Leader reviewed Oracle v2 for updated acceptance criteria.")
        draft_v2 = fx.harness.write(
            "oracle.draft",
            fx.project,
            task_id="impl",
            target_task_ids=["test_exec"],
            expected_revision=2,
            author_attempt_id=author_attempt["attempt_id"],
            content_ref=content_v1,
            oracle_id="oracle-v2",
        )["result"]
        assert draft_v2["state"] == "draft"

        with pytest.raises((DeliveryError, SpecError)) as still_draft:
            fx.reserve("impl", role="develop", chain_id=impl_chain_v2)
        assert still_draft.value.code in ORACLE_BLOCKED_CODES
        assert fx.attempts() == attempts_before

        accepted_v2 = fx.harness.write(
            "oracle.review",
            fx.project,
            oracle_id="oracle-v2",
            expected_revision=draft_v2["revision"],
            review_ref=review_v2,
            outcome="accepted",
        )["result"]
        assert accepted_v2["state"] == "frozen"

        impl_attempt = fx.reserve("impl", role="develop", chain_id=impl_chain_v2)
        assert impl_attempt["state"] == "RESERVED"
        assert impl_attempt["task_revision"] == 2
        impl_inputs = fx.context_for("impl", impl_attempt)["inputs"]
        assert impl_inputs["oracle_id"] == "oracle-v2"
        assert impl_inputs["oracle_object_ref"] == content_v1
        assert impl_inputs["oracle_revision"] == _expected_oracle_revision(fx.stored_oracle("oracle-v2"))
    finally:
        fx.harness.controller.close()


def test_role_isolation_excludes_implementer_subjective_pass_summary_from_verifier_context(tmp_path):
    """COCO-BETA-R5: verifier/test frozen task.context MUST NOT receive implementer subjective summary / PASS text."""
    tasks = [
        task("author", goal="Author independent behavioral oracle."),
        task("impl_doc", owned_paths=["docs/design.md"], goal="Produce implementation design artifact.")
        | {"role": "develop", "kind": "document"},
        task("verifier", dependencies=["impl_doc"], goal="Independently verify implementation against oracle.")
        | {"role": "test", "kind": "analysis"},
        task("impl_code", owned_paths=["src/feature.py"], goal="Implement feature code.")
        | {"role": "develop", "kind": "change"},
        task("test_exec", owned_paths=["tests/test_feature.py"], goal="Execute independent test suite from oracle.")
        | {"role": "test", "kind": "change"},
    ]
    fx = _setup_workpack(tmp_path, tasks=tasks, init_git=True, limit=4)
    try:
        author_attempt, content_ref = fx.complete_oracle_author()
        review_ref = fx.put_object("Leader accepted independent oracle for implementation and verification.")

        # Bind shared frozen Oracle across both implementer and verifier/test tasks before workspace preparation.
        oracle_doc = fx.harness.write(
            "oracle.register",
            fx.project,
            task_id="impl_doc",
            target_task_ids=["verifier"],
            expected_revision=1,
            author_attempt_id=author_attempt["attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id="oracle-role-iso-doc",
        )["result"]
        oracle_code = fx.harness.write(
            "oracle.register",
            fx.project,
            task_id="impl_code",
            target_task_ids=["test_exec"],
            expected_revision=1,
            author_attempt_id=author_attempt["attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id="oracle-role-iso-code",
        )["result"]

        prepare_workspace(
            fx.harness.controller.store,
            fx.project,
            "impl_doc",
            expected_revision=1,
            branch="feature/impl-doc",
            base_commit=fx.base_commit,
        )
        prepare_workspace(
            fx.harness.controller.store,
            fx.project,
            "impl_code",
            expected_revision=1,
            branch="feature/impl-code",
            base_commit=fx.base_commit,
        )

        # 1) Downstream dependency path: impl_doc submits subjective PASS summary and completes -> verifier becomes READY.
        impl_doc_attempt = fx.reserve("impl_doc", role="develop")
        impl_doc_attempt = fx.harness.begin(fx.project, impl_doc_attempt)
        impl_doc_attempt = fx.harness.attempt_command("bind", fx.project, impl_doc_attempt, handle="fixture:impl-doc")
        doc_artifact_ref = fx.put_object("Objective design notes.")
        doc_task = fx.task("impl_doc")
        project_info = fx.harness.query("project.status", fx.project)["project"]
        doc_ready = fx.harness.write(
            "task.submit_result",
            fx.project,
            attempt_id=impl_doc_attempt["attempt_id"],
            expected_revision=doc_task["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": fx.project,
                "task_id": "impl_doc",
                "task_revision": doc_task["task_revision"],
                "task_brief_digest": doc_task["brief_digest"],
                "attempt_id": impl_doc_attempt["attempt_id"],
                "authority_epoch": project_info["epoch"],
                "outcome": "OUTPUT_READY",
                "summary": SUBJECTIVE_PASS_SUMMARY,
                "outputs": [{"kind": "object", "ref": doc_artifact_ref}],
            },
        )["result"]
        assert doc_ready["state"] == "OUTPUT_READY"
        doc_complete_review = fx.put_object("Leader recorded completion of impl_doc.")
        doc_done = fx.harness.write(
            "task.complete",
            fx.project,
            task_id="impl_doc",
            expected_revision=doc_ready["revision"],
            review_ref=doc_complete_review,
        )["result"]
        assert doc_done["state"] == "DONE"

        # 2) Sibling change path: impl_code submits subjective PASS summary -> OUTPUT_READY.
        impl_code_attempt = fx.reserve("impl_code", role="develop")
        impl_code_attempt = fx.harness.begin(fx.project, impl_code_attempt)
        impl_code_attempt = fx.harness.attempt_command("bind", fx.project, impl_code_attempt, handle="fixture:impl-code")
        code_artifact_ref = fx.put_object("Objective code artifact reference.")
        code_task = fx.task("impl_code")
        code_ready = fx.harness.write(
            "task.submit_result",
            fx.project,
            attempt_id=impl_code_attempt["attempt_id"],
            expected_revision=code_task["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": fx.project,
                "task_id": "impl_code",
                "task_revision": code_task["task_revision"],
                "task_brief_digest": code_task["brief_digest"],
                "attempt_id": impl_code_attempt["attempt_id"],
                "authority_epoch": project_info["epoch"],
                "outcome": "OUTPUT_READY",
                "summary": SUBJECTIVE_PASS_SUMMARY,
                "outputs": [{"kind": "object", "ref": code_artifact_ref}],
            },
        )["result"]
        assert code_ready["state"] == "OUTPUT_READY"

        # Reserve both verifier (downstream dependent) and test_exec (sibling sharing Oracle) and inspect frozen contexts.
        verifier_attempt = fx.reserve("verifier", role="test")
        test_exec_attempt = fx.reserve("test_exec", role="test")
        verifier_ctx = fx.context_for("verifier", verifier_attempt)
        test_exec_ctx = fx.context_for("test_exec", test_exec_attempt)

        for ctx, expected_oracle in ((verifier_ctx, oracle_doc), (test_exec_ctx, oracle_code)):
            serialized = json.dumps(ctx, ensure_ascii=False)
            assert SUBJECTIVE_PASS_SUMMARY not in serialized
            assert "SELF VERIFIED PASS" not in serialized
            assert "summary" not in ctx["inputs"]
            for dep in ctx["dependencies"]:
                assert "summary" not in dep
            assert ctx["inputs"]["oracle_object_ref"] == content_ref
            assert ctx["inputs"]["oracle_id"] == expected_oracle["oracle_id"]
            assert ctx["inputs"]["oracle_revision"] == _expected_oracle_revision(expected_oracle)

        assert verifier_ctx["dependencies"] == [
            {
                "task_id": "impl_doc",
                "task_revision": doc_done["task_revision"],
                "output_ref": doc_done["verified_output_ref"],
            }
        ]
    finally:
        fx.harness.controller.close()
