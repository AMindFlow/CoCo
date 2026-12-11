"""Independent COCO-BETA-R11 Part 2 Oracle: candidate.evaluate & project.brief candidate_evaluations.

Covers progressive positive verdicts (P01-P04), technical & real-byte integrity negatives
(N01-N09, N16-N18, N21-N23, N25-N26), human decision & promotion negatives
(N10-N15, N19-N20, N24, N27), and integration with project.brief, command.contract, and mcp_facade.
"""

from dataclasses import dataclass, field
import inspect
from itertools import count
from pathlib import Path

import pytest

from controller import delivery, release_flow
from controller.command_contracts import COMMAND_CONTRACTS
from controller.core import Caller
from controller.errors import DeliveryError
from controller.release_flow import ReleaseFlow
from controller.storage import canonical, digest
import mcp_facade
from test_controller_contract import ControllerFixture


SCOPE = "alpha"
MAIN_BASE_SHA, MOVED_MAIN_SHA = "34" * 20, "98" * 20
SOURCE_COMMIT, ALT_COMMIT_A, ALT_COMMIT_B = "13" * 20, "14" * 20, "15" * 20
OLD_COMMIT, TEST_COMMIT, SOURCE_TREE, WRONG_SHA = "bc" * 20, "24" * 20, "56" * 20, "ff" * 20
WRONG_HASH_POLICY, WRONG_HASH_ASSET, STALE_DIGEST = "dd" * 32, "ee" * 32, "cc" * 32
RELEASE_TARGET, PUBLIC_TARGET = "fixture-internal-pilot", "fixture-public"
REQUIRED_HUMAN_AC = ["UX-01", "UX-02"]
REQUIRED_CASES = ["test_ac_01", "test_ac_02"]
AC_BY_CASE = {"test_ac_01": "AC-01", "test_ac_02": "AC-02"}
REQUIRED_EVAL_KEYS = frozenset({
    "candidate_id", "target", "eligible", "verdict", "hold", "binding",
    "asset_digests_verified", "effective_decision_ids", "blocking_reasons",
})
_UNSET = object()


@dataclass
class GateFixture:
    fx: ControllerFixture
    scope: str = SCOPE
    approval_mode: str = "acceptance_implies_release"
    require_real_world: bool = True
    required_human_ac: list[str] = field(default_factory=lambda: list(REQUIRED_HUMAN_AC))
    release_target: str = RELEASE_TARGET
    seq: count = field(default_factory=lambda: count(1))

    def __post_init__(self):
        self.store = self.fx.controller.store
        self.operator, self.leader = self.fx.operator, self.fx.leader(self.scope)
        self.flow = ReleaseFlow(self.store, None)
        workspace = self.fx.root / self.scope
        workspace.mkdir(exist_ok=True)
        policy = {
            "github": {"promotion_checks": [{"name": "promote", "app_id": 92}]},
            "release": {
                "approvalMode": self.approval_mode, "required_human_ac": list(self.required_human_ac),
                "require_real_world_observation": self.require_real_world, "release_target": self.release_target,
            },
        }
        self.fx.write(
            "project.register", self.scope, caller=self.operator, expected_absent=True,
            name="CoCo Release Gate Project", repository_id="42", target_branch="phase/current",
            workspace=str(workspace), policy=policy,
        )
        self.baseline_ref = self.fx.confirm_baseline(self.scope)
        self.spec_rev = f"sha256:{self.baseline_ref}"
        self.contract_ref = self.store.object_put(self.scope, canonical({"schema": 1, "contract": "m4-r11"}))
        self.oracle_id = "oracle-v1"
        self.oracle_ref = self.store.object_put(self.scope, "Independent oracle v1 covering AC-01 and AC-02.")
        self.old_oracle_ref = self.store.object_put(self.scope, "Superseded oracle v0.")
        review_ref = self.store.object_put(self.scope, "Leader approved oracle-v1.")
        dec_id = f"oracle-review:{self.oracle_id}"
        self.store.put(self.scope, "decision", dec_id, {
            "decision_id": dec_id, "reviewer_role": "leader", "outcome": "accepted",
            "oracle_id": self.oracle_id, "evidence_ref": review_ref, "recorded_by": self.leader.identity,
        }, None)
        self.store.put(self.scope, "oracle", self.oracle_id, {
            "oracle_id": self.oracle_id, "task_ids": ["dev-task"], "effective_specs_digest": self.spec_rev,
            "oracle_content_ref": self.oracle_ref, "oracle_content_sha256": self.oracle_ref,
            "state": "frozen", "blocking_reasons": [],
            "review": {"reviewer_role": "leader", "decision_ref": dec_id, "outcome": "accepted", "evidence_ref": review_ref},
        }, None)

    def add_observation(
        self, obs_id, *, candidate_id="rc1", source_commit=SOURCE_COMMIT, oracle_id=None,
        oracle_object_ref=None, oracle_revision=None, channel="verifier_receipt",
        actor_id="coco-verifier", observer_role="verifier", actually_observed=True,
        terminal="completed", status="PASSED", exit_code=0, failure_class=None,
        required_cases=None, passed_cases=None, failed_cases=None, skipped_cases=None,
        missing_required_cases=None, cases=None, extra=None,
    ):
        req = list(REQUIRED_CASES if required_cases is None else required_cases)
        passed = list(req if passed_cases is None else passed_cases)
        failed, skipped, missing = list(failed_cases or []), list(skipped_cases or []), list(missing_required_cases or [])
        if cases is None:
            cases = [
                {"case": name, "ac": AC_BY_CASE.get(name, "AC-02"), "status": st}
                for st, names in (("pass", passed), ("fail", failed), ("skipped", skipped))
                for name in names
            ]
        record = {
            "verification_id": obs_id, "candidate_id": candidate_id, "run_id": "initial", "authority_epoch": 1,
            "baseline_ref": self.baseline_ref, "test_task_id": "test-task", "develop_task_id": "dev-task",
            "test_attempt_id": "att-test-1", "develop_attempt_id": "att-dev-1",
            "base_commit": MAIN_BASE_SHA, "test_commit": TEST_COMMIT,
            "develop_commit": source_commit, "source_commit": source_commit, "combined_tree": SOURCE_TREE,
            "effective_specs_digest": self.spec_rev,
            "oracle_id": self.oracle_id if oracle_id is None else oracle_id,
            "oracle_object_ref": self.oracle_ref if oracle_object_ref is None else oracle_object_ref,
            "isolation_mode": "temporary_git_repository", "command": ["python", "-m", "pytest", "-q"],
            "exit_code": exit_code, "status": status, "failure_class": failure_class,
            "delivery_outcome": "completed_local" if status == "PASSED" else "evidence_incomplete",
            "required_cases": req, "missing_required_cases": missing, "passed_cases": passed,
            "failed_cases": failed, "skipped_cases": skipped, "tree_mutated": False,
            "closed_task_ids": ["dev-task", "test-task"] if status == "PASSED" else [],
            "channel": channel, "actor_id": actor_id, "observer_role": observer_role,
            "actually_observed": actually_observed, "terminal": terminal, "cases": cases,
            **({"oracle_revision": oracle_revision} if oracle_revision is not None else {}),
            **(extra or {}),
        }
        record["evidence_ref"] = self.store.object_put(self.scope, canonical(record))
        return self.store.put(self.scope, "local_verification", obs_id, record, None)

    def freeze_candidate(
        self, candidate_id="rc1", *, source_commit=SOURCE_COMMIT, main_base_sha=MAIN_BASE_SHA,
        assets=None, observation=None, with_default_observation=True, extra_manifest=None,
    ):
        raw_assets = {"app.dmg": b"approved macOS installer bytes v1.0"} if assets is None else assets
        artifacts = [
            {"file_name": name, "sha256": (ref := self.store.object_put(self.scope, data)),
             "object_ref": ref, "size_bytes": len(data)}
            for name, data in raw_assets.items()
        ]
        obs = observation
        if obs is None and with_default_observation:
            obs = self.add_observation(
                digest(["obs", candidate_id, source_commit]), candidate_id=candidate_id, source_commit=source_commit,
            )
        manifest = {
            "schema_version": 1, "candidate_id": candidate_id, "project_id": self.scope, "version": "1.0",
            "phase_id": "phase/current", "source_commit": source_commit, "source_tree": SOURCE_TREE,
            "main_base_sha": main_base_sha,
            "baseline_refs": {"requirements": self.baseline_ref, "specs": self.spec_rev, "contracts": self.contract_ref},
            "effective_specs_snapshot": self.spec_rev, "oracle_id": self.oracle_id, "oracle_object_ref": self.oracle_ref,
            "artifacts": artifacts, "evidence_refs": [obs["evidence_ref"]] if obs else [],
            **({"local_verification_id": obs["verification_id"], "observation_ref": obs["verification_id"]} if obs else {}),
            **(extra_manifest or {}),
        }
        return self.store.put(
            self.scope, "candidate", candidate_id, {**manifest, "candidate_digest": delivery._digest(manifest)}, None,
        )

    def _decision_payload(self, candidate_id="rc1", *, raw_message="Inspected frozen candidate.", **extra):
        cand = self.store.get(self.scope, "candidate", candidate_id)
        return {
            "scope_id": self.scope, "candidate_id": candidate_id, "request_id": f"decision-{next(self.seq)}",
            "expected_revision": cand["revision"], "expected_candidate_digest": cand["candidate_digest"],
            "artifact_digests": {item["file_name"]: item["sha256"] for item in cand["artifacts"]},
            "spec_revision": cand["effective_specs_snapshot"], "raw_message": raw_message, **extra,
        }

    def accept(
        self, candidate_id="rc1", *, hold=False, human_ac_covered=None,
        real_world_observed=True, release_target=None, caller=None, **extra,
    ):
        payload = self._decision_payload(
            candidate_id, hold=hold,
            human_ac_covered=list(REQUIRED_HUMAN_AC if human_ac_covered is None else human_ac_covered),
            real_world_observed=real_world_observed,
            release_target=self.release_target if release_target is None else release_target, **extra,
        )
        return self.flow.execute("candidate.accept", payload, caller or self.operator)["result"]

    def reject_candidate(self, candidate_id="rc1", *, caller=None, raw_message="Regression observed during trial."):
        return self.flow.execute(
            "candidate.reject", self._decision_payload(candidate_id, raw_message=raw_message), caller or self.operator,
        )["result"]

    def approve_release(self, candidate_id="rc1", *, release_target=None, caller=None, **extra):
        payload = self._decision_payload(
            candidate_id, raw_message="Grant release for exact accepted candidate.",
            release_target=self.release_target if release_target is None else release_target, **extra,
        )
        return self.flow.execute("release.approve", payload, caller or self.operator)["result"]

    def put_raw_approval(self, candidate, ref, *, control_acceptance=_UNSET, control_release=None, **fields):
        msg_ref = self.store.object_put(self.scope, fields.pop("raw_message", "Raw ledger approval record."))
        record = {
            "project_id": self.scope, "candidate_id": candidate["candidate_id"],
            "candidate_digest": candidate["candidate_digest"],
            "artifact_digests": {item["file_name"]: item["sha256"] for item in candidate["artifacts"]},
            "spec_revision": self.spec_rev, "authority_ref": ref, "actor": self.operator.identity,
            "decision": "accepted", "recorded_by": self.operator.identity, "raw_message_ref": msg_ref,
            "authentication_source": "operator_cli", "human_ac_covered": list(REQUIRED_HUMAN_AC),
            "real_world_observed": True, "release_target": self.release_target, **fields,
        }
        self.store.put(self.scope, "approval", ref, record, None)
        self.store.put(self.scope, "candidate_control", candidate["candidate_id"], {
            "candidate_id": candidate["candidate_id"], "candidate_digest": record["candidate_digest"],
            "status": "ACCEPTED", "acceptance_ref": ref if control_acceptance is _UNSET else control_acceptance,
            "release_approval_ref": control_release,
        }, None)

    def evaluate(self, candidate_id="rc1", *, caller=None, **payload):
        fields, actor = {"scope_id": self.scope, "candidate_id": candidate_id, **payload}, caller or self.operator
        try:
            return self.fx.controller.execute("candidate.evaluate", fields, actor)
        except DeliveryError as exc:
            if exc.code == "COMMAND_UNSUPPORTED" and "candidate.evaluate" in release_flow.COMMANDS:
                return self.flow.execute("candidate.evaluate", fields, actor)
            raise

    def eval_at(self, target="Release", candidate_id="rc1", **overrides):
        params = {"target": target, "release_target": self.release_target, "current_main_sha": MAIN_BASE_SHA}
        params.update(overrides)
        return self.evaluate(candidate_id, **params)

    def object_path(self, ref):
        return Path(self.store.root) / "projects" / digest(self.scope) / "objects" / ref


@pytest.fixture
def gate(tmp_path):
    created = []

    def make(**kwargs):
        root = (tmp_path / f"gate-{len(created)}").resolve()
        root.mkdir()
        fx = ControllerFixture(root)
        created.append(fx)
        return GateFixture(fx, **kwargs)

    yield make
    for fx in created:
        fx.controller.close()


def _check(result, *, candidate_id="rc1", target, eligible, verdict):
    assert REQUIRED_EVAL_KEYS <= set(result.keys()), set(result.keys())
    assert (result["candidate_id"], result["target"], result["eligible"], result["verdict"]) == (
        candidate_id, target, eligible, verdict,
    )
    assert isinstance(result["hold"], bool) and isinstance(result["binding"], dict)
    assert isinstance(result["asset_digests_verified"], bool)
    assert isinstance(result["effective_decision_ids"], list) and isinstance(result["blocking_reasons"], list)
    assert (result["blocking_reasons"] == []) if eligible else bool(result["blocking_reasons"])
    return result


# 1. Progressive positive verdicts (P01-P04)


def test_p01_candidate_ready_verifies_real_bytes_binding_and_is_read_only(gate):
    g = gate()
    candidate = g.freeze_candidate()
    events_before = g.fx.query("events.read", g.scope, cursor=0, limit=500)
    outbox_before = g.store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]

    res = _check(g.evaluate(target="Candidate"), target="Candidate", eligible=True, verdict="candidate_ready")
    assert res["asset_digests_verified"] is True and res["hold"] is False
    assert res["binding"].get("source_commit") == SOURCE_COMMIT
    assert res["binding"].get("policy_digest") and res["binding"].get("asset_sha256")

    assert g.evaluate(target="Candidate", caller=g.leader, expected_binding=res["binding"]) == res
    assert g.fx.query("events.read", g.scope, cursor=0, limit=500) == events_before
    assert g.store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == outbox_before
    assert g.store.get(g.scope, "candidate", "rc1")["revision"] == candidate["revision"]


def test_p02_n11_human_accepted_with_hold_blocks_release_until_granted(gate):
    g = gate()
    g.freeze_candidate()
    accepted = g.accept(hold=True, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)

    ha = _check(g.eval_at("human_acceptance"), target="human_acceptance", eligible=True, verdict="human_accepted")
    assert ha["hold"] is True and accepted["decision_ref"] in ha["effective_decision_ids"]

    rel = _check(g.eval_at("Release"), target="Release", eligible=False, verdict="release_not_granted")
    assert rel["hold"] is True
    _check(
        g.evaluate(release_target=RELEASE_TARGET, current_main_sha=MAIN_BASE_SHA),
        target="Release", eligible=False, verdict="release_not_granted",
    )


def test_p03_combined_acceptance_implies_release_is_release_eligible(gate):
    g = gate(approval_mode="acceptance_implies_release")
    g.freeze_candidate()
    accepted = g.accept(hold=False, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)

    res = _check(g.eval_at("Release"), target="Release", eligible=True, verdict="release_eligible")
    assert res["hold"] is False and res["asset_digests_verified"] is True
    assert accepted["decision_ref"] in res["effective_decision_ids"]


def test_p04_separate_release_approval_two_step_flow_reaches_release_eligible(gate):
    g = gate(approval_mode="separate_release_approval")
    g.freeze_candidate("rc1", source_commit=SOURCE_COMMIT)
    acc = g.accept("rc1", hold=True, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)

    ha = _check(g.eval_at("human_acceptance", "rc1"), candidate_id="rc1", target="human_acceptance",
                eligible=True, verdict="human_accepted")
    assert ha["hold"] is True
    _check(g.eval_at("Release", "rc1"), candidate_id="rc1", target="Release",
           eligible=False, verdict="release_not_granted")

    rel = g.approve_release("rc1", release_target=RELEASE_TARGET)
    granted = _check(g.eval_at("Release", "rc1"), candidate_id="rc1", target="Release",
                     eligible=True, verdict="release_eligible")
    assert granted["hold"] is False and granted["asset_digests_verified"] is True
    assert {acc["decision_ref"], rel["decision_ref"]} <= set(granted["effective_decision_ids"])

    g.freeze_candidate("rc2", source_commit=ALT_COMMIT_A)
    g.accept("rc2", hold=False, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)
    _check(g.eval_at("Release", "rc2"), candidate_id="rc2", target="Release",
           eligible=False, verdict="release_not_granted")


# 2. Technical & real-byte integrity negatives (N01-N09, N16-N18, N21-N23, N25-N26)


@pytest.mark.parametrize(
    ("field_name", "bad_value"),
    [("source_commit", WRONG_SHA), ("policy_digest", WRONG_HASH_POLICY), ("asset_sha256", WRONG_HASH_ASSET)],
    ids=["N01_source_commit", "N02_policy_digest", "N03_asset_sha256"],
)
def test_n01_n02_n03_expected_binding_mismatch_rejects_candidate(gate, field_name, bad_value):
    g = gate()
    g.freeze_candidate()
    baseline = _check(g.evaluate(target="Candidate"), target="Candidate", eligible=True, verdict="candidate_ready")
    _check(
        g.evaluate(target="Candidate", expected_binding={**baseline["binding"], field_name: bad_value}),
        target="Candidate", eligible=False, verdict="candidate_binding_mismatch",
    )


def test_n02_stale_project_policy_after_freeze_blocks_candidate(gate):
    g = gate()
    g.freeze_candidate()
    _check(g.evaluate(target="Candidate"), target="Candidate", eligible=True, verdict="candidate_ready")

    project = g.store.get(g.scope, "project", g.scope)
    g.fx.write("run.pause", g.scope, expected_revision=project["control_revision"])
    paused = g.store.get(g.scope, "project", g.scope)
    updated_policy = {
        "github": {"promotion_checks": [{"name": "promote-v2", "app_id": 92}]},
        "release": {"approvalMode": "separate_release_approval", "required_human_ac": ["UX-01", "UX-02", "UX-03"],
                    "require_real_world_observation": True, "release_target": RELEASE_TARGET},
    }
    g.fx.write(
        "decision.submit", g.scope, kind="project_policy", decision_id="pol-v2",
        expected_revision=paused["revision"], raw_message="Adopt updated policy.",
        actor_id="project-owner", changes={"policy": updated_policy}, task_ids=[],
    )
    g.fx.write("project.policy.apply", g.scope, expected_revision=paused["revision"], decision_ref="pol-v2")

    res = g.evaluate(target="Candidate")
    assert res["eligible"] is False and res["blocking_reasons"]
    assert res["verdict"] in {"candidate_binding_mismatch", "governance_binding_mismatch"}


def test_n26_corrupted_stored_artifact_bytes_return_asset_bytes_mismatch(gate):
    g = gate()
    candidate = g.freeze_candidate()
    g.accept(hold=False)
    _check(g.eval_at("Release"), target="Release", eligible=True, verdict="release_eligible")

    g.object_path(candidate["artifacts"][0]["sha256"]).write_bytes(b"corrupted tampered payload bytes")
    for target in ("Candidate", "Release"):
        res = _check(g.eval_at(target), target=target, eligible=False, verdict="asset_bytes_mismatch")
        assert res["asset_digests_verified"] is False


def test_n04_missing_observation_ignores_worker_summary_pass(gate):
    g = gate()
    g.store.put(g.scope, "task", "dev-task", {
        "task_id": "dev-task", "role": "develop", "kind": "change",
        "state": "OUTPUT_READY", "task_revision": 1, "worker_summary": "PASS",
    }, None)
    g.freeze_candidate(with_default_observation=False, extra_manifest={"worker_summary": "PASS"})
    res = g.evaluate(target="Candidate")
    assert res["eligible"] is False and res["verdict"] == "observation_missing" and res["blocking_reasons"]


def test_n05_n22_unobserved_and_pending_observations_block_despite_prefilled_pass(gate):
    g1 = gate()
    obs_unobs = g1.add_observation(
        digest(["obs", "unobserved"]), actually_observed=False, terminal="completed", exit_code=0,
        extra={"worker_summary": "PASS"},
    )
    g1.freeze_candidate(observation=obs_unobs, extra_manifest={"worker_summary": "PASS"})
    res_n05 = g1.evaluate(target="Candidate")
    assert res_n05["eligible"] is False and res_n05["verdict"] in {"observation_missing", "execution_unobserved"}

    g2 = gate()
    obs_pend = g2.add_observation(
        digest(["obs", "pending"]), actually_observed=True, terminal="pending", status="PENDING", exit_code=0,
        extra={"worker_summary": "PASS"},
    )
    g2.freeze_candidate(observation=obs_pend, extra_manifest={"worker_summary": "PASS"})
    _check(g2.evaluate(target="Candidate"), target="Candidate", eligible=False, verdict="execution_unobserved")


def test_n06_worker_develop_authored_observation_rejected_as_observer_untrusted(gate):
    g = gate()
    obs = g.add_observation(
        digest(["obs", "worker"]), channel="worker_summary",
        actor_id="worker:att-dev-1", observer_role="develop", extra={"role": "develop", "delegated": True},
    )
    g.freeze_candidate(observation=obs)
    _check(g.evaluate(target="Candidate"), target="Candidate", eligible=False, verdict="observer_untrusted")


def test_n07_n08_n09_n18_empty_skipped_missing_and_substituted_tests_rejected(gate):
    cases = [
        ("empty", "empty_test_run", dict(
            status="FAILED", failure_class="VERIFICATION_ZERO_TESTS",
            passed_cases=[], skipped_cases=[], missing_required_cases=REQUIRED_CASES, cases=[],
        )),
        ("skipped", "required_tests_incomplete", dict(
            status="FAILED", failure_class="VERIFICATION_REQUIRED_CASES_MISSING",
            passed_cases=[], skipped_cases=REQUIRED_CASES, missing_required_cases=REQUIRED_CASES,
        )),
        ("partial", "required_tests_incomplete", dict(
            status="FAILED", failure_class="VERIFICATION_REQUIRED_CASES_MISSING",
            passed_cases=["test_ac_01"], missing_required_cases=["test_ac_02"],
        )),
        ("wrong-case", "required_tests_incomplete", dict(
            status="FAILED", failure_class="VERIFICATION_REQUIRED_CASES_MISSING",
            passed_cases=["test_ac_01", "test_unrelated"], missing_required_cases=["test_ac_02"],
        )),
    ]
    for label, expected_verdict, obs_kwargs in cases:
        g = gate()
        g.freeze_candidate(observation=g.add_observation(digest(["obs", label]), **obs_kwargs))
        _check(g.evaluate(target="Candidate"), target="Candidate", eligible=False, verdict=expected_verdict)


def test_n21_failed_case_and_nonzero_exit_code_rejected_as_test_failure(gate):
    for label, exit_code in (("nonzero", 1), ("zero-with-fail", 0)):
        g = gate()
        obs = g.add_observation(
            digest(["obs", label]), status="FAILED", exit_code=exit_code,
            failure_class="VERIFICATION_TESTS_FAILED", passed_cases=["test_ac_02"],
            failed_cases=["test_ac_01"], missing_required_cases=["test_ac_01"],
        )
        g.freeze_candidate(observation=obs)
        _check(g.evaluate(target="Candidate"), target="Candidate", eligible=False, verdict="test_failure")


def test_n16_n17_n25_wrong_commit_stale_oracle_and_noncurrent_selection(gate):
    g16 = gate()
    g16.freeze_candidate(observation=g16.add_observation(digest(["obs", "old-commit"]), source_commit=OLD_COMMIT))
    _check(g16.evaluate(target="Candidate"), target="Candidate", eligible=False, verdict="observation_binding_mismatch")

    g17 = gate()
    obs_old_oracle = g17.add_observation(
        digest(["obs", "old-oracle"]), oracle_id="oracle-v0",
        oracle_object_ref=g17.old_oracle_ref, oracle_revision="oracle-v0",
    )
    g17.freeze_candidate(observation=obs_old_oracle)
    _check(g17.evaluate(target="Candidate"), target="Candidate", eligible=False, verdict="observation_binding_mismatch")

    g25 = gate()
    obs_old = g25.add_observation(digest(["obs", "older-green"]))
    g25.freeze_candidate(observation=obs_old)
    g25.add_observation(
        digest(["obs", "newer-unobserved"]), actually_observed=False, terminal="pending", status="PENDING",
    )
    contract = g25.fx.controller.execute(
        "command.contract", {"scope_id": "authority", "command": "candidate.evaluate"}, g25.operator,
    )
    extra = {"observation_ref": obs_old["verification_id"]} if "observation_ref" in contract["optional_fields"] else {}
    _check(
        g25.evaluate(target="Candidate", **extra),
        target="Candidate", eligible=False, verdict="observation_selection_mismatch",
    )


def test_n23_invalid_target_raises_input_invalid(gate):
    g = gate()
    g.freeze_candidate()
    for bad_target in ("release_eligible", "production"):
        with pytest.raises(DeliveryError) as exc:
            g.evaluate(target=bad_target)
        assert exc.value.code == "INPUT_INVALID"


# 3. Human decision & promotion negatives (N10, N12-N15, N19-N20, N24, N27)


def test_n10_candidate_reject_blocks_acceptance_and_release(gate):
    g = gate()
    g.freeze_candidate()
    rejected = g.reject_candidate()
    _check(g.evaluate(target="Candidate"), target="Candidate", eligible=True, verdict="candidate_ready")
    for target in ("human_acceptance", "Release"):
        res = _check(g.eval_at(target), target=target, eligible=False, verdict="human_rejected")
        assert rejected["decision_ref"] in res["effective_decision_ids"]


def test_n12_incomplete_human_ac_scope_rejected(gate):
    g = gate(required_human_ac=["UX-01", "UX-02"])
    g.freeze_candidate()
    g.accept(hold=False, human_ac_covered=["UX-01"], real_world_observed=True)
    for target in ("human_acceptance", "Release"):
        _check(g.eval_at(target), target=target, eligible=False, verdict="human_scope_incomplete")

    g2 = gate(required_human_ac=["UX-01", "UX-02"])
    g2.freeze_candidate()
    g2.accept(hold=False, human_ac_covered=["UX-01", "UX-02"], real_world_observed=True)
    _check(
        g2.evaluate(target="human_acceptance", required_human_ac=["UX-01", "UX-02", "UX-03"]),
        target="human_acceptance", eligible=False, verdict="human_scope_incomplete",
    )


def test_n13_delegated_worker_denied_and_untrusted_approval_rejected(gate):
    g = gate()
    candidate = g.freeze_candidate()
    worker = Caller("worker-dev-1", "develop", project_id=g.scope, task_id="dev-task", delegated=True)
    other_leader = Caller("leader-beta", "leader", project_id="beta")

    for caller in (worker, other_leader):
        with pytest.raises(DeliveryError) as eval_err:
            g.evaluate(target="Candidate", caller=caller)
        assert eval_err.value.code == "PERMISSION_REQUIRED"
    with pytest.raises(DeliveryError) as accept_err:
        g.accept(caller=worker)
    assert accept_err.value.code == "PERMISSION_REQUIRED"

    g.put_raw_approval(
        candidate, "coco:approval:forged-worker-decision", actor="worker-dev-1",
        recorded_by="worker:att-dev-1", authentication_source="worker_summary", channel="worker_summary",
    )
    for target in ("human_acceptance", "Release"):
        _check(g.eval_at(target), target=target, eligible=False, verdict="decision_untrusted")


def test_n14_n15_missing_real_world_observation_and_stale_decision_binding(gate):
    g14 = gate(require_real_world=True)
    g14.freeze_candidate()
    g14.accept(hold=False, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=False)
    for target in ("human_acceptance", "Release"):
        _check(g14.eval_at(target), target=target, eligible=False, verdict="human_observation_missing")

    g15 = gate()
    candidate = g15.freeze_candidate()
    g15.put_raw_approval(
        candidate, "coco:approval:stale-digest-decision",
        candidate_digest=STALE_DIGEST, artifact_digests={"app.dmg": STALE_DIGEST},
    )
    for target in ("human_acceptance", "Release"):
        _check(g15.eval_at(target), target=target, eligible=False, verdict="decision_binding_mismatch")


def test_n19_n20_release_target_mismatch_and_missing_human_acceptance(gate):
    g19 = gate(approval_mode="acceptance_implies_release", release_target=RELEASE_TARGET)
    g19.freeze_candidate()
    g19.accept(hold=False, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True, release_target=RELEASE_TARGET)
    _check(g19.eval_at("Release", release_target=PUBLIC_TARGET), target="Release",
           eligible=False, verdict="release_target_mismatch")

    g20 = gate(approval_mode="separate_release_approval")
    candidate = g20.freeze_candidate()
    with pytest.raises(DeliveryError) as no_accept_err:
        g20.approve_release(release_target=RELEASE_TARGET)
    assert no_accept_err.value.code == "CANDIDATE_APPROVAL_MISMATCH"
    _check(g20.eval_at("Release"), target="Release", eligible=False, verdict="human_acceptance_missing")

    rel_ref = "coco:approval:release-only-without-acceptance"
    g20.put_raw_approval(candidate, rel_ref, decision="release", control_acceptance=None, control_release=rel_ref)
    _check(g20.eval_at("Release"), target="Release", eligible=False, verdict="human_acceptance_missing")


def test_n24_decision_refs_cannot_hide_subsequent_rejection(gate):
    g = gate(approval_mode="acceptance_implies_release")
    g.freeze_candidate()
    accept_ref = g.accept(hold=False, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)["decision_ref"]
    _check(g.eval_at("Release", decision_refs=[accept_ref]), target="Release",
           eligible=True, verdict="release_eligible")

    reject_ref = g.reject_candidate(raw_message="Critical issue found after initial acceptance.")["decision_ref"]
    mismatch = _check(g.eval_at("Release", decision_refs=[accept_ref]), target="Release",
                      eligible=False, verdict="decision_set_mismatch")
    assert reject_ref in mismatch["effective_decision_ids"]
    _check(g.eval_at("Release"), target="Release", eligible=False, verdict="human_rejected")


def test_n27_moved_main_blocks_release_even_after_full_approval(gate):
    g = gate(approval_mode="separate_release_approval")
    g.freeze_candidate()
    g.accept(hold=True, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)
    g.approve_release(release_target=RELEASE_TARGET)
    _check(g.eval_at("Release"), target="Release", eligible=True, verdict="release_eligible")
    _check(g.eval_at("Release", current_main_sha=MOVED_MAIN_SHA), target="Release",
           eligible=False, verdict="PROMOTION_MAIN_MOVED")


# 4. Integration with project.brief, command.contract, and mcp_facade


def test_project_brief_summarizes_candidate_evaluations_across_verdicts(gate):
    g = gate(approval_mode="separate_release_approval")
    g.freeze_candidate("rc-held", source_commit=SOURCE_COMMIT, assets={"app.dmg": b"held build v1"})
    g.accept("rc-held", hold=True, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)

    g.freeze_candidate("rc-ready", source_commit=ALT_COMMIT_A, assets={"app.dmg": b"ready build v2"})
    g.accept("rc-ready", hold=True, human_ac_covered=REQUIRED_HUMAN_AC, real_world_observed=True)
    g.approve_release("rc-ready", release_target=RELEASE_TARGET)

    g.freeze_candidate("rc-rejected", source_commit=ALT_COMMIT_B, assets={"app.dmg": b"rejected build v3"})
    g.reject_candidate("rc-rejected")

    brief = g.fx.query("project.brief", g.scope)
    assert "candidate_evaluations" in brief
    raw_evals = brief["candidate_evaluations"]
    by_id = {item["candidate_id"]: item for item in raw_evals} if isinstance(raw_evals, list) else raw_evals
    assert {"rc-held", "rc-ready", "rc-rejected"} <= set(by_id.keys())
    assert by_id["rc-held"]["verdict"] == "release_not_granted" and by_id["rc-held"]["eligible"] is False
    assert by_id["rc-ready"]["verdict"] == "release_eligible" and by_id["rc-ready"]["eligible"] is True
    assert by_id["rc-rejected"]["verdict"] == "human_rejected" and by_id["rc-rejected"]["eligible"] is False


def test_command_contract_reject_unknown_and_mcp_facade_expose_candidate_evaluate(gate):
    g = gate()
    g.freeze_candidate()

    contract = g.fx.controller.execute(
        "command.contract", {"scope_id": "authority", "command": "candidate.evaluate"}, g.operator,
    )
    assert contract["command"] == "candidate.evaluate"
    assert {"scope_id", "candidate_id"} <= set(contract["required_fields"])
    assert {
        "target", "release_target", "current_main_sha", "expected_binding", "decision_refs", "required_human_ac",
    } <= set(contract["optional_fields"])
    assert COMMAND_CONTRACTS["candidate.evaluate"]["reject_unknown"] is True

    with pytest.raises(DeliveryError) as unknown_field:
        g.evaluate(target="Candidate", unexpected_gate_flag=True)
    assert unknown_field.value.code == "INPUT_INVALID"

    mcp_tool = getattr(mcp_facade, "delivery_candidate_evaluate", None)
    assert callable(mcp_tool) and inspect.iscoroutinefunction(mcp_tool)
    params = set(inspect.signature(mcp_tool).parameters)
    assert "candidate_id" in params and ("project_id" in params or "scope_id" in params)
