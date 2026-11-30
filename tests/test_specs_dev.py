"""Development checks for pinned specification policy and Oracle gates."""

from copy import deepcopy
import hashlib

from hypothesis import given, strategies as st
import pytest

from controller.specs import (
    SpecError,
    build_effective_snapshot,
    change_set_digest,
    resolve_instruction_refs,
    validate_oracle,
    validate_profile,
    validate_same_pr,
    validate_specs,
)


BASE_COMMIT = "1" * 40
SPIKE_COMMIT = "2" * 40
STAGE_PATHS = {stage: f"docs/specs/{stage}/preview.md" for stage in ("official", "spike", "superseded")}
DIMENSIONS = {"preview": "preview.md"}


def profile(**options):
    return validate_profile({"profile_id": "dimension-sdd-v1", **options})


def item(number, requirement):
    return (
        f"## PREVIEW-{number:03} Preview\n\n"
        f"- **要求** {requirement}\n"
        "- **来源** https://github.com/example/project/issues/42\n"
        "- **验收** Observe the configured limit.\n"
    )


def parse(workflow, files, commit):
    result = validate_specs(workflow, files, DIMENSIONS, commit)
    assert result["structural_check_result"] == "PASS", result
    return result["entries"]


def test_rule_resolution_uses_actual_path_scope_and_revision():
    files = {
        "AGENTS.md": "Root rules",
        "docs/specs/AGENTS.md": "Specification rules",
        "docs/workflow/sdd.md": "Project workflow",
        "docs/templates/spec.md": "Template",
    }
    workflow = profile()
    source_refs = resolve_instruction_refs(workflow, files, ["src/preview.py"])
    assert [(ref["path"], ref["scope"]) for ref in source_refs] == [
        ("AGENTS.md", "."),
        ("docs/workflow/sdd.md", "project_workflow"),
    ]
    mixed_refs = resolve_instruction_refs(workflow, files, ["src/preview.py", STAGE_PATHS["official"]])
    assert next(ref for ref in mixed_refs if ref["path"] == "docs/specs/AGENTS.md") == {
        "path": "docs/specs/AGENTS.md",
        "scope": "docs/specs",
        "revision": "sha256:" + hashlib.sha256(files["docs/specs/AGENTS.md"].encode()).hexdigest(),
    }
    assert any(ref["scope"] == "spec_template" for ref in mixed_refs)
    assert resolve_instruction_refs(workflow, {"docs/specs/AGENTS.md": "Local only"}, ["src/preview.py"]) == []


@given(st.sampled_from(["`", "~"]), st.integers(3, 7), st.sampled_from(["\n", "\r\n"]))
def test_fenced_headings_and_fields_are_literal_and_line_endings_preserve_revision(marker, length, newline):
    fence = marker * length
    first_item = item(1, "Limit to 10") + f"\n{fence}markdown\n## PREVIEW-999 Example\n- **来源** example\n{fence}\n"
    document = first_item + "\n" + item(2, "Protect stored data")
    entries = parse(profile(), {STAGE_PATHS["official"]: document.replace("\n", newline)}, BASE_COMMIT)
    assert [entry["item_id"] for entry in entries] == ["PREVIEW-001", "PREVIEW-002"]
    assert entries[0]["revision_id"] == "sha256:" + hashlib.sha256(first_item.encode()).hexdigest()


def test_structure_reports_unregistered_dimension_file_and_missing_field():
    invalid_path = "docs/specs/spike/preview-v2.md"
    result = validate_specs(
        profile(),
        {
            STAGE_PATHS["spike"]: item(1, "Limit to 10").replace("**验收**", "example"),
            invalid_path: item(1, "Limit to 20"),
        },
        DIMENSIONS,
        SPIKE_COMMIT,
    )
    assert result["structural_check_result"] == "FAIL"
    assert {problem["path"] for problem in result["blocking_reasons"]} == {STAGE_PATHS["spike"], invalid_path}
    assert any(problem.get("field") == "acceptance" for problem in result["blocking_reasons"])


@pytest.fixture
def modification():
    workflow = profile()
    old_text = item(1, "Limit to 10")
    official = parse(
        workflow,
        {STAGE_PATHS["official"]: old_text + "\n" + item(2, "Protect stored data")},
        BASE_COMMIT,
    )
    proposed = parse(
        workflow,
        {STAGE_PATHS["spike"]: item(1, "Limit to 20") + "\n" + item(3, "Unapproved retention change")},
        SPIKE_COMMIT,
    )
    official_ref = {"activation_ref": "refs/heads/main", "commit": BASE_COMMIT, "path": "docs/specs/official"}
    scope_entry = {"dimension_id": "preview", "item_id": "PREVIEW-001"}
    change_set = {
        "schema_version": 1,
        "profile_revision": workflow["profile_revision"],
        "spike_source": {"commit": SPIKE_COMMIT, "path": STAGE_PATHS["spike"]},
        "decision_ref": "approved-implementation",
        "changes": [{
            **scope_entry,
            "operation": "modify",
            "previous_revision_id": official[0]["revision_id"],
            "next_revision_id": proposed[0]["revision_id"],
        }],
    }
    change_set["change_set_digest"] = change_set_digest(change_set)
    approval = {
        "change_set_digest": change_set["change_set_digest"],
        "source_ref": "user-request:42",
        "recorded_by": "leader",
        "scope": [scope_entry],
    }
    return workflow, official_ref, official, proposed, change_set, approval


def test_effective_snapshot_requires_pinned_approval_and_rejects_conflicting_changes(modification):
    workflow, official_ref, official, proposed, change_set, approval = modification
    decisions = {change_set["decision_ref"]: approval}
    snapshot = build_effective_snapshot(workflow, official_ref, official, [change_set], proposed, decisions)
    assert [entry["fields"]["requirement"] for entry in snapshot["entries"]] == ["Limit to 20", "Protect stored data"]
    assert snapshot["approved_change_set_refs"] == ["object:" + change_set["change_set_digest"]]

    with pytest.raises(SpecError) as missing:
        build_effective_snapshot(workflow, official_ref, official, [change_set], proposed, {})
    assert missing.value.code == "SPEC_SOURCE_MISSING"

    obsolete = deepcopy(change_set)
    obsolete["changes"][0]["previous_revision_id"] = proposed[0]["revision_id"]
    obsolete["change_set_digest"] = change_set_digest(obsolete)
    obsolete_approval = {**approval, "change_set_digest": obsolete["change_set_digest"]}
    with pytest.raises(SpecError) as pinned:
        build_effective_snapshot(
            workflow, official_ref, official, [obsolete], proposed, {obsolete["decision_ref"]: obsolete_approval}
        )
    assert pinned.value.code == "SPEC_CHANGE_CONFLICT"

    overlapping = {
        **change_set,
        "decision_ref": "other-decision",
        "changes": [{
            "dimension_id": "preview",
            "item_id": "PREVIEW-001",
            "operation": "retire",
            "previous_revision_id": official[0]["revision_id"],
        }],
    }
    overlapping["change_set_digest"] = change_set_digest(overlapping)
    decisions[overlapping["decision_ref"]] = {**approval, "change_set_digest": overlapping["change_set_digest"]}
    with pytest.raises(SpecError) as conflict:
        build_effective_snapshot(workflow, official_ref, official, [change_set, overlapping], proposed, decisions)
    assert conflict.value.code == "SPEC_CHANGE_CONFLICT"


def test_same_pr_checks_archive_and_revision_without_activating_phase(modification):
    workflow, official_ref, official, proposed, change_set, approval = modification
    snapshot = build_effective_snapshot(
        workflow, official_ref, official, [change_set], proposed, {change_set["decision_ref"]: approval}
    )
    old, new = official[0], proposed[0]
    archive = (
        "## PREVIEW-001 Archived\n"
        f"- 原修订：{old['revision_id']}\n"
        f"- 原文件：{BASE_COMMIT}:{STAGE_PATHS['official']}\n"
        "- 原阶段：official\n"
        "- 曾生效：true\n"
        "- 撤销原因：Approved replacement revision\n"
        f"- 决策：{change_set['decision_ref']}\n"
        f"- 后继：PREVIEW-001@{new['revision_id']}\n"
        "\n### 原条目\n\n"
        f"```markdown\n{old['text']}```\n"
    )
    head = parse(workflow, {
        STAGE_PATHS["official"]: new["text"] + "\n" + official[1]["text"],
        STAGE_PATHS["superseded"]: archive,
    }, SPIKE_COMMIT)
    assert next(entry for entry in head if entry["stage"] == "superseded")["revision_id"] == old["revision_id"]
    changed = ["src/preview.py", STAGE_PATHS["official"], STAGE_PATHS["superseded"]]
    check = {"implementation_paths": ["src/"], "target_ref": "refs/heads/phase/example"}
    assert validate_same_pr(workflow, snapshot, changed, pr_entries=head, **check)["spec_status"] == "prospective"
    with pytest.raises(SpecError) as incomplete:
        validate_same_pr(workflow, snapshot, changed[:-1], pr_entries=head, **check)
    assert incomplete.value.details["missing_paths"] == [STAGE_PATHS["superseded"]]
    with pytest.raises(SpecError) as wrong_revision:
        validate_same_pr(workflow, snapshot, changed, pr_entries=head[1:] + [old], **check)
    assert wrong_revision.value.code == "SPEC_CHANGE_CONFLICT"


def oracle_inputs(independence):
    workflow = profile(oracle_independence=independence)
    effective_digest = "sha256:" + "5" * 64
    revision = workflow["profile_revision"]
    task = {
        "task_id": "implement-preview", "role": "develop", "kind": "change",
        "issue_ref": "https://github.com/example/project/issues/42",
        "spec_workflow_profile": {"revision": revision},
        "effective_specs_snapshot": {"digest": effective_digest},
    }
    executor = {
        "execution_handle_ref": "test-session", "requested_model": "test-model", "requested_effort": "medium",
        "configuration_revision": "configuration", "launch_plan_ref": "launch-plan", "harness_family": "codex",
    }
    author = {
        "attempt_id": "oracle-attempt", "role": "test", "state": "SUCCEEDED",
        "effective_specs_digest": effective_digest, **executor,
    }
    review = {"decision_ref": "review-1", "reviewer_role": "leader", "outcome": "accepted", "evidence_ref": "review"}
    oracle = {
        "oracle_id": "oracle-1", "task_ids": [task["task_id"]], "profile_revision": revision,
        "effective_specs_digest": effective_digest, "oracle_content_ref": "oracle-content",
        "oracle_content_sha256": "6" * 64, "author_attempt_id": author["attempt_id"], "executor": executor,
        "review": review, "ready_event_id": 3,
    }
    decision = {
        "decision_id": review["decision_ref"], "reviewer_role": "leader", "outcome": "accepted",
        "oracle_id": oracle["oracle_id"], "evidence_ref": review["evidence_ref"],
    }
    implementation = {"attempt_id": "implementation-attempt", "harness_family": "codex"}
    return workflow, task, oracle, author, implementation, decision


def test_oracle_rejects_missing_ready_evidence_and_stale_author_attempt_data():
    workflow, task, oracle, author, implementation, decision = oracle_inputs("separate_attempt")
    validate_oracle(workflow, {**task, "role": "test"}, None, None, implementation)
    validate_oracle(workflow, task, oracle, author, implementation, review_decision=decision)
    for presented, attempt in (
        (None, author),
        ({**oracle, "ready_event_id": None}, author),
        (oracle, {**author, "effective_specs_digest": "sha256:" + "7" * 64}),
        (oracle, {**author, "requested_effort": "high"}),
    ):
        with pytest.raises(SpecError) as denied:
            validate_oracle(workflow, task, presented, attempt, implementation, review_decision=decision)
        assert denied.value.code == "ORACLE_NOT_READY"


@pytest.mark.parametrize(
    ("independence", "attempt_id", "family", "allowed"),
    [
        ("separate_attempt", "oracle-attempt", "dsh", False),
        ("separate_attempt", "implementation-attempt", "codex", True),
        ("different_harness_family", "implementation-attempt", "codex", False),
        ("different_harness_family", "implementation-attempt", "dsh", True),
    ],
)
def test_oracle_enforces_selected_execution_independence(independence, attempt_id, family, allowed):
    workflow, task, oracle, author, _, decision = oracle_inputs(independence)
    implementation = {"attempt_id": attempt_id, "harness_family": family}
    if allowed:
        validate_oracle(workflow, task, oracle, author, implementation, review_decision=decision)
        return
    with pytest.raises(SpecError) as denied:
        validate_oracle(workflow, task, oracle, author, implementation, review_decision=decision)
    assert denied.value.code == "ORACLE_INDEPENDENCE_UNSATISFIED"
