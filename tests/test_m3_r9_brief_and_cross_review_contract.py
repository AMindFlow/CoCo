"""Independent COCO-BETA-R9 Oracle: project.brief, review.record_local and review.evaluate_local.

Black-box contract suite built on real ControllerFixture, LocalProject, Store,
and controller.recovery helpers without mocking ledger or verification logic.
"""

import inspect
import json

import pytest

from controller import recovery
from controller.core import Caller
from controller.errors import DeliveryError
from controller.storage import canonical
import mcp_facade
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import LocalProject, SCOPE as LOCAL_SCOPE


SHA_V1, SHA_V2, SHA_64, PROJECT = "1a2b3c4d5e" * 4, "9f8e7d6c5b" * 4, "a1b2c3d4" * 8, "alpha"
REQUIRED_BRIEF_KEYS = frozenset({
    "project_summary", "oracles", "task_counts", "tasks", "verified_evidence",
    "evidence_gaps", "pending_decisions", "resource_summary",
    "cross_review_summary", "details", "markdown",
})
TECHNICAL_GAP_CODES = frozenset({
    "DRAFT_ORACLE_UNREVIEWED", "TASK_AWAITING_VERIFICATION", "LOCAL_VERIFIED_REMOTE_PENDING",
    "TASK_BLOCKED", "ATTEMPT_SUSPECT", "OUTBOX_OPERATION_UNKNOWN", "CROSS_REVIEW_PENDING",
})
HUMAN_DECISION_CODES = frozenset({
    "BASELINE_CONFIRMATION_REQUIRED", "ORACLE_LEADER_REVIEW_REQUIRED",
    "CANDIDATE_HUMAN_ACCEPTANCE_REQUIRED", "RELEASE_APPROVAL_REQUIRED",
    "SUSPECT_OPERATOR_RECONCILIATION_REQUIRED", "UNKNOWN_REMOTE_RECONCILIATION_REQUIRED",
})


@pytest.fixture
def harness(tmp_path):
    root = (tmp_path / "ctrl").resolve()
    root.mkdir()
    fx = ControllerFixture(root)
    try:
        yield fx
    finally:
        fx.controller.close()


@pytest.fixture
def local_project(tmp_path):
    projects = []

    def make(**kwargs):
        root = (tmp_path / f"local-{len(projects)}").resolve()
        root.mkdir()
        project = LocalProject.__new__(LocalProject)
        projects.append(project)
        project.__init__(root, **kwargs)
        return project

    yield make
    for project in projects:
        if hasattr(project, "h"):
            project.h.controller.close()


def _register_project(h, project_id, *, name="CoCo Brief Project", policy=None):
    workspace = h.root / project_id
    workspace.mkdir(exist_ok=True)
    return h.write(
        "project.register", project_id, caller=h.operator, expected_absent=True,
        name=name, repository_id=f"repo-{project_id}", target_branch="main",
        workspace=str(workspace), policy={} if policy is None else policy,
    )["result"]


def _put_evidence(h, project_id, *, verdict="PASS", scope="core", notes="Independent read-only review."):
    payload = canonical({"verdict": verdict, "scope": scope, "findings": [], "notes": notes})
    return h.write("object.put", project_id, content=payload)["result"]["object_ref"], payload.encode("utf-8")


def _record_review(
    h, project_id, *, review_id, target_sha=SHA_V1, scope_label="core",
    author_families=("Gemini",), author_sessions=("gem-author-1",),
    reviewer_family="GPT", reviewer_model="gpt-6-astra", reviewer_effort="medium",
    reviewer_session="gpt-rev-1", independent_readonly=True, outcome="PASS",
    evidence_ref=None, **extra,
):
    if evidence_ref is None:
        evidence_ref, _ = _put_evidence(h, project_id, verdict=outcome, scope=scope_label)
    return h.write(
        "review.record_local", project_id, review_id=review_id, target_sha=target_sha,
        scope_label=scope_label, author_families=list(author_families),
        author_sessions=list(author_sessions), reviewer_family=reviewer_family,
        reviewer_model=reviewer_model, reviewer_effort=reviewer_effort,
        reviewer_session=reviewer_session, independent_readonly=independent_readonly,
        outcome=outcome, evidence_ref=evidence_ref, **extra,
    )


def _eval_status(h, project_id, target_sha, contributions=None):
    payload = {"target_sha": target_sha}
    if contributions is not None:
        payload["contributions"] = contributions
    return h.query("review.evaluate_local", project_id, **payload)["status"]


def _codes(items):
    assert isinstance(items, list), items
    codes = set()
    for item in items:
        code = item.get("code") if isinstance(item, dict) else item
        assert isinstance(code, str) and code.strip(), item
        codes.add(code)
    return codes


def _assert_brief_envelope(brief):
    assert REQUIRED_BRIEF_KEYS <= set(brief.keys()), set(brief.keys())
    assert isinstance(brief["markdown"], str) and brief["markdown"].strip()
    gaps, decisions = _codes(brief["evidence_gaps"]), _codes(brief["pending_decisions"])
    assert gaps.isdisjoint(decisions), (gaps, decisions)
    assert gaps.isdisjoint(HUMAN_DECISION_CODES), gaps
    assert decisions.isdisjoint(TECHNICAL_GAP_CODES), decisions
    return gaps, decisions


# 1. review.record_local & review.evaluate_local happy paths


def test_local_review_gemini_authored_reviewed_by_gpt_covers_exact_sha(harness):
    harness.ready_project(PROJECT)
    evidence_ref, _ = _put_evidence(harness, PROJECT, verdict="PASS", scope="core")
    args = dict(
        request_id="rev-gem-gpt-1", review_id="rev-1", target_sha=SHA_V1, scope_label="core",
        author_families=["Gemini"], author_sessions=["gem-author-1"], reviewer_family="GPT",
        reviewer_model="gpt-6-astra", reviewer_effort="medium", reviewer_session="gpt-rev-1",
        independent_readonly=True, outcome="PASS", evidence_ref=evidence_ref,
        task_ids=["work"], invocation_source="codex_mcp",
    )
    recorded = _record_review(harness, PROJECT, **args)
    assert recorded["accepted"] is True and recorded["result"]["outcome"] == "PASS"
    stored = harness.controller.store.get(PROJECT, "local_review", "rev-1")
    assert (stored["target_sha"], stored["reviewer_family"], stored["reviewer_model"],
            stored["reviewer_effort"], stored["evidence_ref"]) == (SHA_V1, "GPT", "gpt-6-astra", "medium", evidence_ref)
    assert _record_review(harness, PROJECT, **args) == recorded
    assert _eval_status(harness, PROJECT, SHA_V1) == "review_covered"
    assert _eval_status(harness, PROJECT, SHA_V1, {"core": {"Gemini": ["gem-author-1"]}}) == "review_covered"


def test_local_review_gpt_authored_reviewed_by_gemini_pass_with_minor_notes_covers(harness):
    harness.ready_project(PROJECT)
    recorded = _record_review(
        harness, PROJECT, review_id="rev-gpt-gem-1", target_sha=SHA_64, scope_label="engine",
        author_families=["GPT"], author_sessions=["gpt-sol-high-1"], reviewer_family="Gemini",
        reviewer_model="gemini-4-neon-high", reviewer_effort="high", reviewer_session="gem-neon-rev-1",
        independent_readonly=True, outcome="PASS_WITH_MINOR_NOTES",
    )
    assert recorded["accepted"] is True and recorded["result"]["outcome"] == "PASS_WITH_MINOR_NOTES"
    assert _eval_status(harness, PROJECT, SHA_64) == "review_covered"
    assert _eval_status(harness, PROJECT, SHA_64, {"engine": {"GPT": ["gpt-sol-high-1"]}}) == "review_covered"


def test_local_review_claude_ui_reviewed_by_gpt_and_gemini_covers(harness):
    harness.ready_project(PROJECT)
    _record_review(harness, PROJECT, review_id="rev-claude-gpt-1", target_sha=SHA_V1, scope_label="ui",
                   author_families=["Claude"], author_sessions=["claude-opus-1"], reviewer_family="GPT",
                   reviewer_model="gpt-6-astra", reviewer_effort="medium", reviewer_session="gpt-astra-ui-rev-1")
    assert _eval_status(harness, PROJECT, SHA_V1, {"ui": {"Claude": ["claude-opus-1"]}}) == "review_covered"

    _record_review(harness, PROJECT, review_id="rev-claude-gem-2", target_sha=SHA_V2, scope_label="ui-alt",
                   author_families=["Claude"], author_sessions=["claude-opus-2"], reviewer_family="Gemini",
                   reviewer_model="gemini-4-neon-high", reviewer_effort="high", reviewer_session="gem-neon-ui-rev-2")
    assert _eval_status(harness, PROJECT, SHA_V2, {"ui-alt": {"Claude": ["claude-opus-2"]}}) == "review_covered"


# 2. Cross-family hard rejections & CHANGES_REQUESTED non-coverage


def test_local_review_rejects_same_family_gemini_despite_effort_and_session_change(harness):
    harness.ready_project(PROJECT)
    with pytest.raises(DeliveryError) as exc:
        _record_review(harness, PROJECT, review_id="bad-gem-self", author_families=["Gemini"],
                       author_sessions=["gem-xhigh-author-1"], reviewer_family="Gemini",
                       reviewer_model="gemini-4-neon-high", reviewer_effort="high",
                       reviewer_session="gem-high-fresh-2")
    assert exc.value.code == "CROSS_REVIEW_VIOLATION"
    assert harness.controller.store.find(PROJECT, "local_review") == []


def test_local_review_rejects_same_family_gpt_across_sol_and_astra(harness):
    harness.ready_project(PROJECT)
    with pytest.raises(DeliveryError) as exc:
        _record_review(harness, PROJECT, review_id="bad-gpt-self", author_families=["GPT"],
                       author_sessions=["gpt-sol-high-1"], reviewer_family="GPT",
                       reviewer_model="gpt-6-astra", reviewer_effort="medium", reviewer_session="gpt-astra-med-2")
    assert exc.value.code == "CROSS_REVIEW_VIOLATION"
    assert harness.controller.store.find(PROJECT, "local_review") == []


def test_local_review_rejects_non_readonly_and_reviewer_in_author_sessions(harness):
    harness.ready_project(PROJECT)
    with pytest.raises(DeliveryError) as not_readonly:
        _record_review(harness, PROJECT, review_id="bad-writable", author_families=["Gemini"],
                       author_sessions=["gem-1"], reviewer_family="GPT", reviewer_session="gpt-rev-1",
                       independent_readonly=False)
    assert not_readonly.value.code == "CROSS_REVIEW_VIOLATION"

    with pytest.raises(DeliveryError) as shared_session:
        _record_review(harness, PROJECT, review_id="bad-shared-session", author_families=["Gemini"],
                       author_sessions=["shared-session-1", "gem-aux-2"], reviewer_family="GPT",
                       reviewer_session="shared-session-1", independent_readonly=True)
    assert shared_session.value.code == "CROSS_REVIEW_VIOLATION"
    assert harness.controller.store.find(PROJECT, "local_review") == []


def test_local_review_rejects_disallowed_reviewer_family_for_gemini_and_gpt(harness):
    harness.ready_project(PROJECT)
    for review_id, author_family in (("bad-claude-on-gem", "Gemini"), ("bad-claude-on-gpt", "GPT")):
        with pytest.raises(DeliveryError) as exc:
            _record_review(harness, PROJECT, review_id=review_id, author_families=[author_family],
                           author_sessions=[f"{author_family.lower()}-1"], reviewer_family="Claude",
                           reviewer_model="claude-opus-5-5-high", reviewer_effort="high",
                           reviewer_session=f"claude-rev-{author_family.lower()}")
        assert exc.value.code == "CROSS_REVIEW_VIOLATION"
    assert harness.controller.store.find(PROJECT, "local_review") == []


def test_local_review_changes_requested_recorded_but_does_not_cover(harness):
    harness.ready_project(PROJECT)
    recorded = _record_review(harness, PROJECT, review_id="rev-changes-1", target_sha=SHA_V1, scope_label="core",
                              author_families=["Gemini"], author_sessions=["gem-1"], reviewer_family="GPT",
                              reviewer_session="gpt-rev-1", outcome="CHANGES_REQUESTED")
    assert recorded["accepted"] is True
    assert harness.controller.store.get(PROJECT, "local_review", "rev-changes-1")["outcome"] == "CHANGES_REQUESTED"
    assert _eval_status(harness, PROJECT, SHA_V1) == "review_pending"
    assert _eval_status(harness, PROJECT, SHA_V1, {"core": {"Gemini": ["gem-1"]}}) == "review_pending"


# 3. Mixed-author bidirectional coverage & SHA binding


def test_mixed_author_bidirectional_coverage_and_new_sha_invalidation(harness):
    harness.ready_project(PROJECT)
    contributions = {"ui": {"Claude": ["c1"]}, "core": {"GPT": ["g1"]}, "shared": {"Claude": ["c1"], "GPT": ["g1"]}}

    _record_review(harness, PROJECT, review_id="mix-gpt-ui", target_sha=SHA_V1, scope_label="ui",
                   author_families=["Claude"], author_sessions=["c1"], reviewer_family="GPT",
                   reviewer_model="gpt-6-astra", reviewer_effort="medium", reviewer_session="gpt-rev-ui")
    _record_review(harness, PROJECT, review_id="mix-gpt-shared", target_sha=SHA_V1, scope_label="shared",
                   author_families=["Claude", "GPT"], author_sessions=["c1", "g1"], reviewer_family="GPT",
                   reviewer_model="gpt-6-astra", reviewer_effort="medium", reviewer_session="gpt-rev-shared")
    assert _eval_status(harness, PROJECT, SHA_V1, contributions) == "review_pending"

    _record_review(harness, PROJECT, review_id="mix-gem-core", target_sha=SHA_V1, scope_label="core",
                   author_families=["GPT"], author_sessions=["g1"], reviewer_family="Gemini",
                   reviewer_model="gemini-4-neon-high", reviewer_effort="high", reviewer_session="gem-rev-core")
    # GPT's contribution inside "shared" is still uncovered by Gemini.
    assert _eval_status(harness, PROJECT, SHA_V1, contributions) == "review_pending"

    _record_review(harness, PROJECT, review_id="mix-gem-shared", target_sha=SHA_V1, scope_label="shared",
                   author_families=["Claude", "GPT"], author_sessions=["c1", "g1"], reviewer_family="Gemini",
                   reviewer_model="gemini-4-neon-high", reviewer_effort="high", reviewer_session="gem-rev-shared")
    assert _eval_status(harness, PROJECT, SHA_V1, contributions) == "review_covered"
    # New candidate SHA never inherits old SHA review receipts.
    assert _eval_status(harness, PROJECT, SHA_V2, contributions) == "review_pending"


# 4. Handoff portability of local_review


def test_local_review_and_evidence_survive_handoff_export_and_import(harness, tmp_path):
    harness.ready_project(PROJECT)
    evidence_ref, evidence_bytes = _put_evidence(
        harness, PROJECT, verdict="PASS", scope="core", notes="Portable cross-family review receipt."
    )
    _record_review(harness, PROJECT, review_id="rev-portable-1", target_sha=SHA_V1, scope_label="core",
                   author_families=["Gemini"], author_sessions=["gem-author-1"], reviewer_family="GPT",
                   reviewer_model="gpt-6-astra", reviewer_effort="medium",
                   reviewer_session="gpt-rev-portable-1", evidence_ref=evidence_ref)
    bundle, key = tmp_path / "alpha-r9.coco-handoff", b"r" * 32
    exported = recovery.export_project(harness.controller.store, PROJECT, bundle, key=key)
    assert exported["missing_inputs"] == [] and "NONPORTABLE_OBJECT" not in json.dumps(exported)

    dest_root = (tmp_path / "dest").resolve()
    dest_root.mkdir()
    dest = ControllerFixture(dest_root)
    try:
        imported = recovery.import_project(dest.controller.store, bundle, "alpha-restored", key=key)
        assert imported["missing_inputs"] == []
        restored = dest.controller.store.get("alpha-restored", "local_review", "rev-portable-1")
        expected = {
            "target_sha": SHA_V1, "scope_label": "core", "author_families": ["Gemini"],
            "reviewer_family": "GPT", "reviewer_model": "gpt-6-astra", "reviewer_effort": "medium",
            "reviewer_session": "gpt-rev-portable-1", "independent_readonly": True,
            "outcome": "PASS", "evidence_ref": evidence_ref,
        }
        assert all(restored[k] == v for k, v in expected.items()), restored
        assert dest.controller.store.object_get("alpha-restored", evidence_ref) == evidence_bytes
        assert _eval_status(dest, "alpha-restored", SHA_V1) == "review_covered"
    finally:
        dest.controller.close()


# 5. project.brief structure, Markdown, gap/decision separation & security


def test_project_brief_draft_requires_baseline_confirmation_and_renders_markdown(harness):
    _register_project(harness, "draft-proj", name="CoCo Draft Showcase")
    brief = harness.query("project.brief", "draft-proj")
    gaps, decisions = _assert_brief_envelope(brief)

    assert brief["details"] is None
    assert "BASELINE_CONFIRMATION_REQUIRED" in decisions and "BASELINE_CONFIRMATION_REQUIRED" not in gaps
    assert brief["project_summary"].get("project_id") == "draft-proj"
    assert brief["project_summary"].get("state") == "DRAFT"

    md = brief["markdown"]
    assert "CoCo Draft Showcase" in md
    assert any(token in md for token in ("DRAFT", "基线", "未确认", "baseline"))
    assert any("\u4e00" <= ch <= "\u9fff" for ch in md)

    harness.confirm_baseline("draft-proj")
    _, decisions_after = _assert_brief_envelope(harness.query("project.brief", "draft-proj"))
    assert "BASELINE_CONFIRMATION_REQUIRED" not in decisions_after


def test_project_brief_separates_draft_oracle_gap_and_leader_review_decision(harness):
    harness.register(PROJECT)
    baseline_ref = harness.confirm_baseline(PROJECT)
    harness.write(
        "plan.commit", PROJECT, expected_revision=0, baseline_ref=baseline_ref,
        tasks=[task("author", goal="Author independent behavioral oracle."),
               task("impl", owned_paths=["src/app.py"], goal="Implement feature.") | {"role": "develop", "kind": "change"}],
    )
    harness.write("run.start", PROJECT, expected_revision=0)
    harness.observe_native()

    candidates = harness.query("resources.candidates", PROJECT, role="test", config_groups=["g"])
    chain_id = harness.plan_chain(PROJECT, candidates, task_id="author")
    bound = harness.attempt_command(
        "bind", PROJECT, harness.begin(PROJECT, harness.reserve(PROJECT, chain_id, task_id="author")), handle="fixture:author"
    )
    author_task = harness.query("task.get", PROJECT, task_id="author")
    epoch = harness.query("project.status", PROJECT)["project"]["epoch"]
    oracle_ref = harness.write("object.put", PROJECT, content="Independent oracle: add(2, 3) == 5")["result"]["object_ref"]
    harness.write(
        "task.submit_result", PROJECT, attempt_id=bound["attempt_id"],
        expected_revision=author_task["task_revision"], execution_ended=True, exit_code=0,
        manifest={
            "schema_version": 1, "project_id": PROJECT, "task_id": "author",
            "task_revision": author_task["task_revision"], "task_brief_digest": author_task["brief_digest"],
            "attempt_id": bound["attempt_id"], "authority_epoch": epoch,
            "outcome": "OUTPUT_READY", "outputs": [{"kind": "object", "ref": oracle_ref}],
        },
    )
    assert harness.query("subagent.status", PROJECT, attempt_id=bound["attempt_id"])["state"] == "SUCCEEDED"

    draft = harness.write(
        "oracle.draft", PROJECT, task_id="impl", expected_revision=1,
        author_attempt_id=bound["attempt_id"], content_ref=oracle_ref, oracle_id="oracle-draft-r9",
    )["result"]
    assert draft["state"] == "draft"

    brief = harness.query("project.brief", PROJECT)
    gaps, decisions = _assert_brief_envelope(brief)
    assert "DRAFT_ORACLE_UNREVIEWED" in gaps and "ORACLE_LEADER_REVIEW_REQUIRED" in decisions
    assert "oracle-draft-r9" in json.dumps(brief["oracles"])

    review_ref = harness.write("object.put", PROJECT, content="Leader accepted oracle.")["result"]["object_ref"]
    harness.write("oracle.review", PROJECT, oracle_id="oracle-draft-r9",
                  expected_revision=draft["revision"], review_ref=review_ref, outcome="accepted")
    gaps_after, decisions_after = _assert_brief_envelope(harness.query("project.brief", PROJECT))
    assert "DRAFT_ORACLE_UNREVIEWED" not in gaps_after and "ORACLE_LEADER_REVIEW_REQUIRED" not in decisions_after


def test_project_brief_classifies_output_ready_completed_local_and_remote_pending(local_project):
    p_local = local_project(target="local")
    before = p_local.h.query("project.brief", LOCAL_SCOPE)
    gaps_before, _ = _assert_brief_envelope(before)
    assert "TASK_AWAITING_VERIFICATION" in gaps_before and "LOCAL_VERIFIED_REMOTE_PENDING" not in gaps_before
    assert "completed_local" not in json.dumps(before["verified_evidence"])

    verified = p_local.verify()["result"]
    assert verified["delivery_outcome"] == "completed_local"
    after_local = p_local.h.query("project.brief", LOCAL_SCOPE)
    gaps_local, _ = _assert_brief_envelope(after_local)
    assert "TASK_AWAITING_VERIFICATION" not in gaps_local and "LOCAL_VERIFIED_REMOTE_PENDING" not in gaps_local
    verified_json = json.dumps(after_local["verified_evidence"], ensure_ascii=False)
    assert "completed_local" in verified_json
    assert verified["verification_id"] in verified_json or verified["evidence_ref"] in verified_json

    p_remote = local_project(target="pr")
    assert p_remote.verify()["result"]["delivery_outcome"] == "local_verified_remote_target_pending"
    after_remote = p_remote.h.query("project.brief", LOCAL_SCOPE)
    gaps_remote, _ = _assert_brief_envelope(after_remote)
    assert "LOCAL_VERIFIED_REMOTE_PENDING" in gaps_remote
    assert "completed_local" not in json.dumps(after_remote["verified_evidence"])


def test_project_brief_surfaces_suspect_attempt_and_unknown_outbox_with_separate_decisions(harness):
    harness.ready_project(PROJECT)
    harness.observe_native()
    begun = harness.begin(PROJECT, harness.reserve(PROJECT, harness.plan_chain(PROJECT, harness.candidates(PROJECT))))
    harness.controller.store.put(PROJECT, "attempt", begun["attempt_id"], {**begun, "state": "SUSPECT"}, begun["revision"])

    op_id = "outbox-unknown-push-1"
    outbox_payload = {"scope_id": PROJECT, "task_id": "work", "request_id": "req-push-unknown-1"}
    harness.controller.store.put(
        PROJECT, "job", op_id, {"job_id": op_id, "command": "branch.push", "status": "UNKNOWN", "task_id": "work"}, None
    )
    harness.controller.store.db.execute(
        "INSERT INTO outbox VALUES(?,?,?,?,?)", (op_id, PROJECT, "branch.push", "UNKNOWN", canonical(outbox_payload))
    )

    gaps, decisions = _assert_brief_envelope(harness.query("project.brief", PROJECT))
    assert {"ATTEMPT_SUSPECT", "OUTBOX_OPERATION_UNKNOWN"} <= gaps
    assert {"SUSPECT_OPERATOR_RECONCILIATION_REQUIRED", "UNKNOWN_REMOTE_RECONCILIATION_REQUIRED"} <= decisions


def test_project_brief_reports_unknown_quota_source_and_never_leaks_credentials(harness):
    canary_gh, canary_api = "ghp_CANARYPOLICYSECRET9876543210abcdef", "sk-proj-CANARYAPIKEY1234567890abcdef"
    _register_project(harness, "secret-proj", name="Secret Guard Project",
                      policy={"github": {"access_token": canary_gh}, "provider_api_key": canary_api})
    issued_token = harness.write(
        "credential.issue", "secret-proj", caller=harness.operator, role="leader", identity="leader-canary"
    )["result"]["token"]
    assert issued_token

    for include_details in (False, True):
        brief = harness.query("project.brief", "secret-proj", include_details=include_details)
        _assert_brief_envelope(brief)
        assert brief["resource_summary"]["quota_source"] == "unknown"
        serialized = json.dumps(brief, ensure_ascii=False)
        for secret in (canary_gh, canary_api, issued_token, "CANARYPOLICYSECRET", "CANARYAPIKEY"):
            assert secret not in serialized


def test_project_brief_include_details_toggle_and_cross_review_summary(local_project):
    p = local_project(target="local")
    verification = p.verify()["result"]
    contributions = {"core": {"Gemini": ["gem-author-1"]}}

    compact = p.h.query("project.brief", LOCAL_SCOPE, include_details=False, target_sha=SHA_V1, contributions=contributions)
    gaps_pending, _ = _assert_brief_envelope(compact)
    assert compact["details"] is None
    assert compact["cross_review_summary"]["status"] == "review_pending" and "CROSS_REVIEW_PENDING" in gaps_pending

    _record_review(p.h, LOCAL_SCOPE, review_id="brief-detail-rev-1", target_sha=SHA_V1, scope_label="core",
                   author_families=["Gemini"], author_sessions=["gem-author-1"], reviewer_family="GPT",
                   reviewer_model="gpt-6-astra", reviewer_effort="medium", reviewer_session="gpt-rev-detail-1")
    detailed = p.h.query("project.brief", LOCAL_SCOPE, include_details=True, target_sha=SHA_V1, contributions=contributions)
    gaps_covered, _ = _assert_brief_envelope(detailed)
    assert detailed["cross_review_summary"]["status"] == "review_covered" and "CROSS_REVIEW_PENDING" not in gaps_covered

    details = detailed["details"]
    assert isinstance(details, dict)
    assert {"tasks_full", "local_verifications", "local_reviews", "candidates"} <= set(details.keys())
    assert len(details["tasks_full"]) >= 2 and len(details["local_verifications"]) >= 1
    assert len(details["local_reviews"]) >= 1 and isinstance(details["candidates"], list)
    assert verification["verification_id"] in json.dumps(details["local_verifications"])
    assert "brief-detail-rev-1" in json.dumps(details["local_reviews"])


def test_command_contract_and_mcp_facade_expose_r9_entrypoints(harness):
    harness.ready_project(PROJECT)
    expected_contracts = {
        "project.brief": ({"scope_id"}, {"include_details", "target_sha", "contributions"}),
        "review.record_local": (
            {"scope_id", "request_id", "review_id", "target_sha", "scope_label", "author_families",
             "author_sessions", "reviewer_family", "reviewer_model", "reviewer_effort",
             "reviewer_session", "independent_readonly", "outcome", "evidence_ref"},
            {"run_id", "task_ids", "invocation_source"},
        ),
        "review.evaluate_local": ({"scope_id", "target_sha"}, {"contributions"}),
    }
    for command, (req, opt) in expected_contracts.items():
        contract = harness.controller.execute("command.contract", {"scope_id": "authority", "command": command}, harness.operator)
        assert contract["command"] == command
        assert req <= set(contract["required_fields"]) and opt <= set(contract["optional_fields"])

    with pytest.raises(DeliveryError) as unknown_field:
        _record_review(harness, PROJECT, review_id="rev-unknown-field", unexpected_flag=True)
    assert unknown_field.value.code == "INPUT_INVALID" and "/unexpected_flag" in unknown_field.value.details.get("unknown_fields", [])

    worker = Caller("worker-test", "test", project_id=PROJECT, task_id="work", delegated=True)
    with pytest.raises(DeliveryError) as unauthorized:
        _record_review(harness, PROJECT, review_id="rev-unauth", caller=worker)
    assert unauthorized.value.code == "PERMISSION_REQUIRED"

    brief_tool = getattr(mcp_facade, "delivery_project_brief", None)
    assert callable(brief_tool) and inspect.iscoroutinefunction(brief_tool)
    assert "project_id" in inspect.signature(brief_tool).parameters
