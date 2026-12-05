"""AC-010 fixed-format parser contract, independent of GitHub Review provenance."""

import json
from importlib.resources import files

import pytest
from jsonschema.validators import validator_for

from adapters import codex_review
from controller.delivery import DeliveryError


BEGIN = "COCO_REVIEW_V1_BEGIN"
END = "COCO_REVIEW_V1_END"
HEAD = "a" * 40
DIFF_BASE = "b" * 40


@pytest.fixture
def complete_report():
    return {
        "schema_version": 1,
        "contract_version": "coco-review-v1",
        "repository": "Owner/Repo",
        "pr_number": 123,
        "head_sha": HEAD,
        "base_sha": DIFF_BASE,
        "scope": "pr_diff",
        "status": "completed",
        "incomplete_reason": None,
        "findings": [{
            "id": "F001",
            "priority": 1,
            "title": "校验遗漏",
            "description": 'The "verify" path accepts an outdated result.',
            "location": {"path": "src/check.py", "start_line": 10, "end_line": 12, "side": "RIGHT"},
            "evidence": "src/check.py:11 returns before the comparison. Not executed.\nRecheck the comparison.",
            "acceptance_impact": "violates",
            "acceptance_refs": ["AC-010"],
            "acceptance_reason": "The result bypasses the authorized version comparison.",
        }],
    }


def raw_block(payload):
    return f"{BEGIN}\n{payload}\n{END}"


def report_block(report):
    return raw_block(json.dumps(report, ensure_ascii=False, indent=2))


def rejected(body):
    with pytest.raises(DeliveryError) as error:
        codex_review.parse_structured_report(body)
    assert error.value.code == "REVIEW_UNCONFIRMED"


def test_valid_report_preserves_exact_subject_findings_and_normal_prose(complete_report):
    body = "Review notes for the author.\n\n" + report_block(complete_report) + "\n\nThank you."
    parsed = codex_review.parse_structured_report(body)
    assert parsed == complete_report


def test_completed_empty_review_remains_a_report_without_a_gate_decision(complete_report):
    complete_report["findings"] = []
    assert codex_review.parse_structured_report(report_block(complete_report)) == complete_report


def test_packaged_prompt_example_conforms_to_the_review_schema():
    resources = files("adapters")
    prompt = resources.joinpath("codex-review-v1.prompt.md").read_text(encoding="utf-8")
    schema = json.loads(resources.joinpath("codex-review-v1.schema.json").read_text(encoding="utf-8"))
    lines = prompt.splitlines()
    example = json.loads("\n".join(lines[lines.index(BEGIN) + 1:lines.index(END)]))

    validator = validator_for(schema)
    validator.check_schema(schema)
    validator(schema).validate(example)
    assert codex_review.parse_structured_report(prompt) == example


@pytest.mark.parametrize("status", ["completed", "incomplete"])
def test_legitimate_null_and_unknown_fields_are_preserved(complete_report, status):
    finding = complete_report["findings"][0]
    finding.update(priority=None, location=None, acceptance_impact="unknown", acceptance_refs=[],
                   acceptance_reason="The available evidence does not establish acceptance impact.")
    if status == "incomplete":
        complete_report.update(status=status, base_sha=None,
                               incomplete_reason="The comparison baseline is unavailable.")
    assert codex_review.parse_structured_report(report_block(complete_report)) == complete_report


@pytest.mark.parametrize(
    "shape",
    ["missing", "unclosed", "multiple", "nonstandalone-marker", "fenced-json", "duplicate-key", "trailing-comma"],
)
def test_invalid_machine_block_is_rejected(complete_report, shape):
    block = report_block(complete_report)
    payload = json.dumps(complete_report, indent=2)
    variants = {
        "missing": "Only human-readable discussion.",
        "unclosed": f"{BEGIN}\n{payload}",
        "multiple": f"{block}\n{block}",
        "nonstandalone-marker": f"Review starts {BEGIN}\n{payload}\n{END}",
        "fenced-json": raw_block(f"```json\n{payload}\n```"),
        "duplicate-key": raw_block(payload.replace('"priority": 1,', '"priority": 1, "priority": 1,', 1)),
        "trailing-comma": raw_block(payload[:-1] + ",}"),
    }
    rejected(variants[shape])


@pytest.mark.parametrize(
    ("path", "invalid"),
    [
        pytest.param(("schema_version",), True, id="boolean-schema-version"),
        pytest.param(("contract_version",), "coco-review-v2", id="unknown-contract-version"),
        pytest.param(("repository",), "Repo", id="repository-without-owner"),
        pytest.param(("pr_number",), True, id="boolean-pr-number"),
        pytest.param(("base_sha",), HEAD[:12], id="short-diff-base"),
        pytest.param(("head_sha",), None, id="null-head-in-completed-report"),
        pytest.param(("scope",), "repository", id="scope-outside-pr-diff"),
        pytest.param(("incomplete_reason",), "Missing inputs", id="completed-with-incomplete-reason"),
        pytest.param(("findings", 0, "id"), "F01", id="short-local-finding-id"),
        pytest.param(("findings", 0, "priority"), True, id="boolean-priority"),
        pytest.param(("findings", 0, "priority"), 4, id="unknown-ordinal"),
        pytest.param(("findings", 0, "acceptance_impact"), "approved", id="unknown-acceptance-impact"),
        pytest.param(("findings", 0, "acceptance_refs"), [], id="violation-without-reference"),
        pytest.param(("findings", 0, "location", "path"), "/src/check.py", id="absolute-location"),
        pytest.param(("findings", 0, "location", "end_line"), 9, id="reversed-range"),
        pytest.param(("findings", 0, "location", "start_line"), True, id="boolean-line"),
    ],
)
def test_invalid_report_field_is_rejected(complete_report, path, invalid):
    nested = complete_report
    for key in path[:-1]:
        nested = nested[key]
    nested[path[-1]] = invalid
    rejected(report_block(complete_report))


@pytest.mark.parametrize("defect", ["missing-finding-field", "duplicate-finding-id", "extra-gate", "marker-in-value",
                                    "incomplete-without-reason"])
def test_report_completeness_and_authority_boundaries(complete_report, defect):
    finding = complete_report["findings"][0]
    if defect == "missing-finding-field":
        del finding["evidence"]
    elif defect == "duplicate-finding-id":
        complete_report["findings"].append({**finding, "title": "Second description with the same ID"})
    elif defect == "extra-gate":
        finding["gate_pass"] = True
    elif defect == "marker-in-value":
        finding["description"] = f"The body quotes {END} in the middle of an otherwise valid string."
    else:
        complete_report["status"] = "incomplete"
    rejected(report_block(complete_report))
