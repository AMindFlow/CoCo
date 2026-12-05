"""Independent COCO-BETA-R11 Part 1 Oracle; fixture remotes never contact GitHub."""
from copy import deepcopy
import inspect
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from adapters.github import GitHubAdapter
from adapters import github_auth
from cli import github_baseline as setup, github_setup
from controller import delivery
from controller.core import Controller
from controller.errors import DeliveryError
from controller.github_flow import GitHubFlow
from controller.merge_queue import MergeQueueFlow
from controller.permissions import permission_view
from controller.release_flow import ReleaseFlow
import mcp_facade
from test_controller_contract import ControllerFixture
from test_github_baseline_setup import Repository, REPO, ROOT, QUEUE, INPUTS
from test_merge_queue_dev import NativeRemote, WORKFLOW
from test_serial_integration_dev import SerialTest, check


@pytest.fixture
def case():
    fixture = SerialTest(methodName="runTest")
    fixture.setUp()
    project = fixture.store.get("p", "project", "p")
    fixture.store.put("p", "project", "p", {**project, "name": "CoCo M4 Project"}, project["revision"])
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def update(case, kind, key, **changes):
    current = case.store.get("p", kind, key)
    return case.store.put("p", kind, key, {**current, **changes}, current["revision"])


def policy(case, **changes):
    project = case.store.get("p", "project", "p")
    value = deepcopy(project["policy"])
    value.setdefault("github", {}).update(changes)
    return update(case, "project", "p", policy=value)


def with_queue_policy(case):
    policy(
        case,
        merge_queue={
            purpose: {
                "gate": f"CoCo {purpose} gate",
                "workflow_id": 51,
                "workflow_path": WORKFLOW,
                "workflow_blob": "d" * 40,
                "producer_job": "checkout-evidence",
                "untrusted_step": "Install dependencies",
            }
            for purpose in ("phase", "promotion")
        },
    )


def tier2(case, mode="L2_pr_merge", **changes):
    policy(
        case,
        delivery_tier="tier2_standard_pr",
        merge_policy=mode,
        identity_mode="distinct_role_apps",
        allow_local_review_fallback=False,
        **changes,
    )
    update(case, "project", "p", target_branch="trunk")
    update(case, "task", "dev", deliver_to="pr")
    case.remote.branches["trunk"] = case.base
    case.remote.pulls[1] = case.remote.pr(1, "trunk", "feature/dev", case.base, case.head, case.tested)
    case.remote.protection["restrictions"] = None
    pr_seed = {**case.store.get("p", "github_pr", "dev"), "base_ref": "trunk"}
    pr_seed.pop("revision", None)
    case.store.db.execute(
        "UPDATE records SET data=? WHERE scope='p' AND kind='github_pr' AND id='dev'",
        (json.dumps(pr_seed),),
    )
    case.remote.checks[case.head] += [check("integration", case.head), check("promotion", case.head)]


def payload(request="r11"):
    return {"scope_id": "p", "task_id": "dev", "request_id": request, "expected_revision": 1}


def rejects(code, call, *args, **kwargs):
    with pytest.raises(DeliveryError) as failure:
        call(*args, **kwargs)
    assert failure.value.code == code
    return failure.value


def ctrl_exec(case, name, data, caller=None):
    controller = Controller(case.store.root)
    try:
        out = controller.execute(name, data, caller or case.operator)
        return out["result"] if isinstance(out, dict) and "result" in out else out
    finally:
        controller.close()


def ready(case):
    return GitHubFlow(case.store, case.remote).execute("pr.complete_ready", payload(), case.caller)["result"]


def probe(case, native=False, missing=False):
    if native:
        with_queue_policy(case)
        remote = NativeRemote(case)
    else:
        remote = NativeRemote(case)
        remote.native_rules = []
        remote.protection["restrictions"] = None
    if missing:
        remote.required["checks"] = []
    before = case.store.db.execute("SELECT count(*) FROM outbox").fetchone()[0]
    raw = GitHubFlow(case.store, remote).execute("github.capabilities", {"scope_id": "p"}, case.caller)
    result = raw["result"] if isinstance(raw, dict) and "result" in raw else raw
    assert remote.writes == []
    assert case.store.db.execute("SELECT count(*) FROM outbox").fetchone()[0] == before
    return result


def test_native_queue_capabilities_are_ready_and_read_only(case):
    result = probe(case, native=True)
    assert result["native_merge_queue_available"] is True
    assert "tier3_native_queue" in result["supported_tiers"]
    assert result["effective_status"] == "READY"


def test_classic_capabilities_require_explicit_degradation(case):
    result = probe(case, native=False)
    assert result["native_merge_queue_available"] is False
    assert result["classic_protection_enabled"] is True
    assert result["strict_status_checks"] is True
    assert "tier2_standard_pr" in result["supported_tiers"]
    assert "tier3_native_queue" not in result["supported_tiers"]
    assert result["effective_status"] == "DEGRADATION_DECISION_REQUIRED"
    assert "NATIVE_MERGE_QUEUE_UNAVAILABLE" in result["blocking_reasons"]


def test_capabilities_report_missing_policy_checks(case):
    result = probe(case, native=False, missing=True)
    assert result["missing_policy_checks"]
    assert result["effective_status"] == "PROTECTION_INCOMPLETE"
    assert "MISSING_REQUIRED_CHECKS" in result["blocking_reasons"]


def test_capabilities_disclose_forbidden_shared_identity(case):
    policy(case, delivery_tier="tier3", identity_mode="shared_app")
    assert "SHARED_APP_FORBIDDEN_FOR_TIER3" in probe(case, native=True)["blocking_reasons"]


def test_tier2_baseline_preview_is_strict_and_read_only(monkeypatch):
    remote = Repository()
    monkeypatch.setattr(setup, "gh", remote)
    plan = setup.plan_baseline(REPO, *INPUTS, tier="tier2")
    assert "create native queue ruleset" not in plan.operations
    assert plan.preview()["tier"] == "tier2"
    assert plan.preview()["diff"]["native_queue_ruleset"]["status"] == "not_requested"
    assert remote.writes == []
    setup.apply_baseline(plan, *INPUTS, actor="administrator")
    assert remote.protection["required_status_checks"]["strict"] is True
    assert remote.queue is None
    assert remote.protection["required_status_checks"]["checks"] == [
        {"context": name, "app_id": app} for name, app in sorted(INPUTS[0])
    ]
    assert callable(setup.classic_payload) and callable(setup.desired_checks)


@pytest.mark.parametrize("status", [422, 403])
def test_default_tier3_never_silently_discards_queue(monkeypatch, status):
    remote = Repository()

    def request(endpoint, **kwargs):
        if endpoint == QUEUE and kwargs.get("method") == "POST":
            raise setup.GitHubError(f"HTTP {status}: merge queue unsupported")
        return remote(endpoint, **kwargs)

    monkeypatch.setattr(setup, "gh", request)
    plan = setup.plan_baseline(REPO, *INPUTS)
    assert plan.preview()["tier"] == "tier3"
    with pytest.raises(setup.SetupError, match="--tier tier2"):
        setup.apply_baseline(plan, *INPUTS, actor="administrator")
    assert remote.queue is None


def test_setup_cli_exposes_both_tiers(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["coco-github-setup", "--help"])
    with pytest.raises(SystemExit) as stopped:
        github_setup.main()
    assert stopped.value.code == 0
    help_text = capsys.readouterr().out
    assert "--tier" in help_text and "tier2" in help_text and "tier3" in help_text


def test_queue_unavailable_requires_decision_without_remote_write(case):
    with_queue_policy(case)
    remote = NativeRemote(case)
    remote.native_rules = []
    failure = rejects(
        "GITHUB_QUEUE_PROTECTION_UNVERIFIED",
        MergeQueueFlow(case.store, remote).execute,
        "merge_queue.start",
        payload(),
        case.caller,
    )
    assert failure.details["available_degraded_modes"] == ["L2_pr_merge", "L2_ready_pr"]
    assert remote.writes == []


def _paused_policy_fixture(tmp_path):
    fx = ControllerFixture(tmp_path)
    workspace = tmp_path / "p"
    workspace.mkdir(exist_ok=True)
    fx.write(
        "project.register", "p", caller=fx.operator, expected_absent=True,
        name="Tier Policy Project", repository_id="34", target_branch="phase/current",
        workspace=str(workspace), policy={"github": {"integration_checks": ["integration"]}},
    )
    fx.confirm_baseline("p")
    project = fx.controller.store.get("p", "project", "p")
    fx.write("run.pause", "p", caller=fx.operator, expected_revision=project["control_revision"])
    return fx, fx.controller.store.get("p", "project", "p")


@pytest.mark.parametrize(
    "override",
    [{"identity_mode": "shared_app"}, {"merge_policy": "L2_pr_merge"}, {"allow_local_review_fallback": True}],
)
def test_tier3_policy_rejects_degraded_settings(tmp_path, override):
    fx, paused = _paused_policy_fixture(tmp_path)
    try:
        proposed = deepcopy(paused["policy"])
        proposed["github"].update(delivery_tier="tier3", **override)
        rejects(
            "INPUT_INVALID",
            fx.write,
            "decision.submit",
            "p",
            caller=fx.operator,
            kind="project_policy",
            decision_id="bad-tier3-pol",
            expected_revision=paused["revision"],
            raw_message="Apply degraded tier3 policy",
            actor_id="project-owner",
            changes={"policy": proposed},
            task_ids=[],
        )
    finally:
        fx.controller.close()


@pytest.mark.parametrize("mode", ["L2_pr_merge", "L2_ready_pr"])
def test_paused_policy_transition_requires_recorded_human_decision(tmp_path, mode):
    fx, paused = _paused_policy_fixture(tmp_path)
    try:
        proposed = deepcopy(paused["policy"])
        proposed["github"].update(
            delivery_tier="tier2_standard_pr",
            merge_policy=mode,
            identity_mode="distinct_role_apps",
            allow_local_review_fallback=False,
        )
        fx.write(
            "decision.submit",
            "p",
            caller=fx.operator,
            kind="project_policy",
            decision_id="authorize-tier2",
            expected_revision=paused["revision"],
            raw_message="Authorize Tier 2 standard PR path",
            actor_id="project-owner",
            changes={"policy": proposed},
            task_ids=[],
        )
        fx.write(
            "project.policy.apply",
            "p",
            caller=fx.operator,
            expected_revision=paused["revision"],
            decision_ref="authorize-tier2",
        )
        updated = fx.controller.store.get("p", "project", "p")
        assert updated["policy"]["github"] == proposed["github"]
    finally:
        fx.controller.close()


@pytest.mark.parametrize(
    "mode,tier,allowed",
    [(None, "tier3", False), ("shared_app", "tier3", False), ("shared_app", "tier2_standard_pr", True)],
)
def test_shared_app_identity_requires_explicit_tier2(case, mode, tier, allowed):
    identities = {
        role: {"app_id": 42, "installation_id": 404, "token_ref": role}
        for role in ("leader", "test", "develop", "integrate")
    }
    policy(case, delivery_tier=tier, identity_mode=mode or "distinct_role_apps")
    project = case.store.get("p", "project", "p")

    def view():
        GitHubAdapter(
            "test", "repo", identities=identities, identity_mode=mode or "distinct_role_apps",
            token_provider=lambda _: "fixture-token",
        )
        return permission_view(project)

    if not allowed:
        rejects("GITHUB_ROLE_IDENTITY_SHARED", view)
    else:
        result = view()
        assert set(result) == {"permission_mode", "permission_status", "permission_boundary"}
        assert "shared_app" in str(result["permission_boundary"])


@pytest.mark.parametrize("name", ["candidate.freeze", "promotion.prepare", "release.advance"])
def test_shared_app_cannot_enter_candidate_promotion_or_release(case, name):
    tier2(case)
    policy(case, identity_mode="shared_app")
    identities = {
        role: {"app_id": 42, "installation_id": 404, "token_ref": role}
        for role in ("leader", "test", "develop", "integrate")
    }
    adapter = GitHubAdapter(
        "test", "repo", identities=identities, identity_mode="shared_app",
        token_provider=lambda _: "fixture-token",
    )
    if name == "candidate.freeze":
        req = {
            "scope_id": "p", "request_id": "freeze-shared", "expected_revision": 1,
            "report_id": "rep1", "checkout_evidence": {"workflow_run_id": 1, "run_attempt": 1, "artifact_id": 1},
        }
        rejects("GITHUB_ROLE_IDENTITY_SHARED", GitHubFlow(case.store, adapter).execute, name, req, case.operator)
    else:
        req = {"scope_id": "p", "candidate_id": "rc1", "request_id": "rel-shared", "expected_revision": 1}
        rejects("GITHUB_ROLE_IDENTITY_SHARED", ReleaseFlow(case.store, adapter).execute, name, req, case.operator)


def test_tier2_standard_branch_integration_completes_task(case):
    tier2(case)
    rejects(
        "STATE_CONFLICT",
        case.flow.execute,
        "pr.integrate",
        {**payload("stale-merge"), "expected_revision": 99},
        case.operator,
    )
    result = case.phase()["result"]
    task = case.store.get("p", "task", "dev")
    assert (task["state"], task["completion_tier"], task["delivery_outcome"]) == ("DONE", "pr", "completed_pr")
    assert result["integration"]["write_mode"] == "atomic_base"
    assert case.remote.writes == [(1, case.head)]


@pytest.mark.parametrize(
    "fault,code",
    [
        ("strict", "GITHUB_BRANCH_PROTECTION_UNVERIFIED"),
        ("registration", "GITHUB_BRANCH_PROTECTION_UNVERIFIED"),
        ("failed", "CI_CHECKS_NOT_PASSED"),
        ("missing", "CI_CHECKS_NOT_PASSED"),
    ],
)
def test_tier2_protection_and_ci_fail_closed(case, fault, code):
    tier2(case)
    if fault == "strict":
        case.remote.required["strict"] = False
    elif fault == "registration":
        case.remote.required["checks"] = []
    elif fault == "failed":
        case.remote.checks[case.tested][0]["conclusion"] = "failure"
    else:
        case.remote.checks[case.tested] = []
    rejects(code, case.phase)
    assert case.remote.writes == []


@pytest.mark.parametrize(
    "status,sha,enabled,passes",
    [
        ("PASS", "head", True, True),
        ("review_pending", "head", True, False),
        ("CHANGES_REQUESTED", "head", True, False),
        ("PASS", "base", True, False),
        ("PASS", "head", False, False),
    ],
)
def test_local_review_fallback_is_explicit_and_sha_bound(case, status, sha, enabled, passes):
    tier2(case)
    policy(case, allow_local_review_fallback=enabled)
    case.remote.review_evidence = lambda *args, **kwargs: None
    if status != "review_pending":
        ev_ref = case.store.object_put("p", b"Independent cross-family review receipt")
        ctrl_exec(
            case,
            "review.record_local",
            {
                "scope_id": "p",
                "request_id": "local-review",
                "review_id": "rev-m4-1",
                "target_sha": getattr(case, sha),
                "scope_label": "dev",
                "author_families": ["GPT"],
                "author_sessions": ["gpt-s1"],
                "reviewer_family": "Gemini",
                "reviewer_model": "gemini-4-neon-high",
                "reviewer_effort": "high",
                "reviewer_session": "gem-rev-1",
                "independent_readonly": True,
                "outcome": status,
                "evidence_ref": ev_ref,
            },
        )
    if passes:
        result = case.phase()["result"]
        review_source = result.get("review_source") or result.get("integration", {}).get("review_source")
        assert review_source == "local_cross_family_fallback"
        assert case.store.get("p", "task", "dev")["state"] == "DONE"
    else:
        rejects("INTEGRATION_PR_GATE_BLOCKED", case.phase)
        assert case.remote.writes == []


def test_tier2_unknown_merge_is_reconciled_without_replay(case):
    tier2(case)
    case.remote.lose_reply = True
    failure = rejects("OPERATION_UNKNOWN", case.phase)
    assert failure.details["operation_status"] == "UNKNOWN"
    writes = list(case.remote.writes)
    result = case.flow.execute(
        "pr.integrate.reconcile",
        {"scope_id": "p", "task_id": "dev", "request_id": "reconcile", "original_request_id": "merge"},
        case.operator,
    )["result"]
    assert result["merge_commit"] == case.merge
    assert case.remote.writes == writes == [(1, case.head)]


def test_ready_pr_closes_without_merge_and_remains_human_pending(case):
    tier2(case, "L2_ready_pr")
    rejects(
        "STATE_CONFLICT",
        GitHubFlow(case.store, case.remote).execute,
        "pr.complete_ready",
        {**payload("stale-ready"), "expected_revision": 99},
        case.caller,
    )
    ready(case)
    task = case.store.get("p", "task", "dev")
    assert (task["state"], task["completion_tier"], task["delivery_outcome"]) == (
        "DONE", "pr_ready", "ready_for_human_pr_merge",
    )
    assert case.remote.writes == [] and case.remote.pulls[1]["state"] == "open"
    brief = ctrl_exec(case, "project.brief", {"scope_id": "p"})
    assert any(item.get("code") == "HUMAN_PR_MERGE_REQUIRED" for item in brief["pending_decisions"])
    freeze_req = {
        "scope_id": "p", "request_id": "freeze-pr-ready", "expected_revision": 1,
        "report_id": "rep1", "checkout_evidence": {"workflow_run_id": 1, "run_attempt": 1, "artifact_id": 1},
    }
    with pytest.raises(DeliveryError):
        GitHubFlow(case.store, case.remote).execute("candidate.freeze", freeze_req, case.operator)


@pytest.mark.parametrize("fault", ["L1_merge_queue", "L2_pr_merge", "release", "closed", "draft", "paths", "ci", "review_sha"])
def test_ready_pr_enforces_policy_and_current_pr_evidence(case, fault):
    tier2(case, "L2_ready_pr")
    if fault.startswith("L"):
        policy(case, merge_policy=fault)
    elif fault == "release":
        update(case, "task", "dev", deliver_to="release")
    elif fault in ("closed", "draft"):
        case.remote.pulls[1].update({"state": "closed"} if fault == "closed" else {"draft": True})
    elif fault == "paths":
        case.remote.pull_files = lambda *args: [{"filename": "outside.txt", "status": "added"}]
    elif fault == "ci":
        case.remote.checks[case.head] = []
    else:
        original = case.remote.review_evidence
        case.remote.review_evidence = lambda *args, **kwargs: {**original(*args, **kwargs), "head_sha": case.base}
    with pytest.raises(DeliveryError) as failure:
        ready(case)
    if fault.startswith("L") or fault == "release":
        assert failure.value.code == "MERGE_POLICY_MISMATCH"
    assert case.store.get("p", "task", "dev")["state"] != "DONE"
    assert case.remote.writes == []


def test_command_contracts_are_closed_and_capabilities_facade_is_async(case):
    for name in ("github.capabilities", "pr.complete_ready"):
        contract = ctrl_exec(case, "command.contract", {"scope_id": "authority", "command": name})
        assert contract["command"] == name
        assert contract["required_fields"]
    assert inspect.iscoroutinefunction(mcp_facade.delivery_github_capabilities)
