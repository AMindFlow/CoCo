"""Read the observed Codex Code Review completion format."""

from importlib.resources import files
from hashlib import sha256
import json
import re

from jsonschema import Draft202012Validator

from controller.delivery import DeliveryError


FORMAT = "codex-review-state:v1"
_SUMMARY = "<!-- codex-pull-request-review-summary -->"
_STATE = re.compile(r"<!-- codex-review-state:v1 (\{.+\}) -->")
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_REVIEW_FIELDS = {"commit_sha", "has_any_findings", "has_unresolved_findings", "status"}
_REPORT_MARKS = ("COCO_REVIEW_V1_BEGIN", "COCO_REVIEW_V1_END")
_REPORT_MARKERS = re.compile(rf"^({'|'.join(_REPORT_MARKS)})\r?$", re.MULTILINE)
_SCHEMA_BYTES = files(__package__).joinpath("codex-review-v1.schema.json").read_bytes()
_PROMPT_BYTES = files(__package__).joinpath("codex-review-v1.prompt.md").read_bytes()
REPORT_PROMPT_SHA256 = sha256(_PROMPT_BYTES).hexdigest()
REPORT_SCHEMA_SHA256 = sha256(_SCHEMA_BYTES).hexdigest()
REPORT_PROMPT = _PROMPT_BYTES.decode("utf-8")
_REPORT_SCHEMA = Draft202012Validator(json.loads(_SCHEMA_BYTES))


def valid_review_trust(trust):
    return (isinstance(trust, dict) and trust.keys() == {"format", "user_id", "app_id"}
            and trust["format"] == FORMAT
            and all(type(trust[key]) is int and trust[key] > 0 for key in ("user_id", "app_id")))


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate Codex Review state field")
    return result


def _unconfirmed(reason):
    return DeliveryError("REVIEW_UNCONFIRMED", "The Codex Review completion could not be verified", reason=reason)


def _reject_report_number(_value):
    raise ValueError("Expected a JSON integer")


def parse_structured_report(body):
    """Validate the machine report while leaving provenance and gate evaluation to the caller."""
    if not isinstance(body, str):
        raise _unconfirmed("review_report_block_invalid")
    markers = list(_REPORT_MARKERS.finditer(body))
    if tuple(marker[1] for marker in markers) != _REPORT_MARKS:
        raise _unconfirmed("review_report_block_invalid")
    try:
        report = json.loads(body[markers[0].end():markers[1].start()], object_pairs_hook=_unique_fields,
                            parse_float=_reject_report_number, parse_constant=_reject_report_number)
    except (ValueError, RecursionError) as error:
        raise _unconfirmed("review_report_json_invalid") from error
    if not _REPORT_SCHEMA.is_valid(report):
        raise _unconfirmed("review_report_schema_invalid")
    try:
        serialized = json.dumps(report, ensure_ascii=False).encode("utf-8")
    except UnicodeError as error:
        raise _unconfirmed("review_report_json_invalid") from error
    if any(marker.encode("ascii") in serialized for marker in _REPORT_MARKS):
        raise _unconfirmed("review_report_reserved_marker")
    identifiers = set()
    for finding in report["findings"]:
        if finding["id"] in identifiers:
            raise _unconfirmed("review_report_duplicate_finding")
        identifiers.add(finding["id"])
        location = finding["location"]
        if location is not None and location["end_line"] < location["start_line"]:
            raise _unconfirmed("review_report_location_invalid")
    return report


def _by_reviewer(entry, actor, user_id):
    author = entry.get("user")
    return (isinstance(author, dict) and author.get("login") == actor and author.get("type") == "Bot"
            and type(author.get("id")) is int and author["id"] == user_id)


def _findings_unverified(raw, actor, user_id, head_sha):
    for collection in ("reviews", "review_comments"):
        commit_field = "original_commit_id" if collection == "review_comments" else "commit_id"
        for entry in raw[collection]:
            if not _by_reviewer(entry, actor, user_id):
                continue
            commit = entry.get(commit_field)
            if isinstance(commit, str) and _SHA.fullmatch(commit) and commit != head_sha:
                continue
            if (collection == "review_comments" or entry.get("state") not in ("APPROVED", "COMMENTED")
                    or entry.get("body") not in (None, "")):
                return True
    return False


def _require_clean_security_review(state, head_sha):
    if not isinstance(state, dict) or state.keys() != _REVIEW_FIELDS:
        raise _unconfirmed("security_review_format_unsupported")
    if all(value is None for value in state.values()):
        return
    commit = state["commit_sha"]
    if not isinstance(commit, str) or not _SHA.fullmatch(commit):
        raise _unconfirmed("security_review_head_unconfirmed")
    if commit != head_sha:
        return
    if state["status"] != "completed":
        raise _unconfirmed("security_review_not_completed")
    if state["has_any_findings"] is not False or state["has_unresolved_findings"] is not False:
        raise _unconfirmed("security_review_findings_unverified")


def _summary_state(comment, lines, issue_url, head_sha):
    url = comment.get("issue_url")
    if not isinstance(url, str) or url.casefold() != issue_url.casefold():
        raise _unconfirmed("review_scope_mismatch")
    if (type(comment.get("id")) is not int or comment["id"] <= 0
            or not all(isinstance(comment.get(key), str) and comment[key] for key in ("created_at", "updated_at"))):
        raise _unconfirmed("review_summary_incomplete")

    states = [index for index, line in enumerate(lines) if "<!-- codex-review-state:" in line]
    state = _STATE.fullmatch(lines[1]) if states == [1] else None
    if state is None:
        raise _unconfirmed("review_format_unsupported")
    try:
        data = json.loads(state[1], object_pairs_hook=_unique_fields)
    except ValueError:
        raise _unconfirmed("review_format_unsupported") from None
    code = data.get("code_review") if isinstance(data, dict) else None
    if (not isinstance(code, dict) or code.keys() != _REVIEW_FIELDS or data.keys() - {"code_review", "security_review"}
            or not isinstance(code["status"], str) or not code["status"]):
        raise _unconfirmed("review_format_unsupported")
    flags = (code["has_any_findings"], code["has_unresolved_findings"])
    if (any(flag is not None and type(flag) is not bool for flag in flags)
            or code["status"] == "completed" and None in flags):
        raise _unconfirmed("review_format_unsupported")
    commit = code["commit_sha"]
    if not isinstance(commit, str) or not _SHA.fullmatch(commit):
        raise _unconfirmed("review_head_mismatch")
    if "security_review" in data:
        _require_clean_security_review(data["security_review"], head_sha)
    return code


def completed_review(raw, *, issue_url, head_sha, actor, trust):
    """Return exact, empty-finding Code Review evidence from the scoped PR."""
    if not valid_review_trust(trust) or not actor:
        raise _unconfirmed("review_service_unconfigured")
    if not all(isinstance(entry, dict) for key in ("issue_comments", "reviews", "review_comments") for entry in raw[key]):
        raise _unconfirmed("review_format_unsupported")
    summaries = []
    has_other_head = False
    for comment in raw["issue_comments"]:
        app = comment.get("performed_via_github_app")
        body = comment.get("body")
        if (not _by_reviewer(comment, actor, trust["user_id"]) or not isinstance(app, dict)
                or type(app.get("id")) is not int or app["id"] != trust["app_id"] or not isinstance(body, str)):
            continue
        # A bare or quoted state marker does not identify a machine summary.
        lines = body.splitlines()
        if not lines or lines[0] != _SUMMARY:
            continue
        code = _summary_state(comment, lines, issue_url, head_sha)
        if code["commit_sha"] == head_sha:
            summaries.append((comment, code))
        else:
            has_other_head = True
    if not summaries:
        raise _unconfirmed("review_head_mismatch" if has_other_head else "review_summary_missing")
    if len(summaries) != 1:
        raise _unconfirmed("review_summary_ambiguous")
    (comment, code), = summaries
    if code["status"] != "completed":
        raise _unconfirmed("review_not_completed")
    if (code["has_any_findings"] or code["has_unresolved_findings"]
            or _findings_unverified(raw, actor, trust["user_id"], head_sha)):
        raise _unconfirmed("review_findings_unverified")
    return {
        "actor": actor, "head_sha": head_sha, "completed": True, "parsed": True,
        "review_id": comment["id"], "findings": [],
        "provider_evidence": {
            "format": FORMAT, "repository_id": raw["repository_id"], "pr_number": raw["pr_number"],
            "comment_id": comment["id"], "user_id": trust["user_id"], "app_id": trust["app_id"],
            "state": code, "created_at": comment["created_at"], "updated_at": comment["updated_at"],
        },
    }
