"""Use the captured Codex issue-comment format at the public PR gate."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path

import pytest

from controller.storage import Store
from test_handoff_contract import handoff_job
from test_review_trigger_contract import (
    D, ISSUE, PR, REPOSITORY, REPOSITORY_ID, SCOPE, comment_authors, pr_revision,
    review, review_daemon, start, write_json,
)
from test_transport_contract import local_delivery


@pytest.fixture
def result_daemon(review_daemon):
    daemon = review_daemon
    daemon.close()
    # Captured GitHub issue comment 7297161630. Change the test PR namespace and H,
    # preserving the machine block, source IDs, and absence of any request backlink.
    path = Path(__file__).parent / "fixtures" / "codex-review-summary.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    summary.update(issue_url=ISSUE,
                   html_url=f"https://github.com/{REPOSITORY}/pull/{PR}#issuecomment-{summary['id']}",
                   body=summary["body"].replace("9d99ee9cc3aff7b8590d625bb7e1d4a486518548", D))
    with closing(Store(daemon.home)) as store:
        project = store.get(SCOPE, "project", SCOPE)
        github = project["policy"]["github"]
        github["review_actor"] = summary["user"]["login"]
        github["review_evidence"] = {"format": "codex-review-state:v1", "user_id": summary["user"]["id"],
                                     "app_id": summary["performed_via_github_app"]["id"]}
        store.put(SCOPE, "project", SCOPE, project, project["revision"])
    start(daemon)
    return daemon, summary


def refresh(daemon, label):
    return handoff_job(daemon, "pr.refresh", scope_id=SCOPE, request_id=label, task_id="dev",
                       expected_revision=pr_revision(daemon))


def pr_view(daemon, label):
    job = refresh(daemon, label)
    assert job["status"] == "SUCCEEDED", job
    return job["result"]["result"]


def replace_summary(daemon, *summaries):
    path = daemon.workspace / "comments.json"
    existing = json.loads(path.read_text(encoding="utf-8"))
    requests = [item for item in existing if item["body"].startswith("@codex review\n")]
    write_json(path, [*requests, *summaries])


@pytest.mark.parametrize("published_after_ci", [False, True], ids=["review-before-ci", "review-after-ci"])
def test_current_verified_ci_and_completed_same_pr_review_may_arrive_in_either_order(result_daemon, published_after_ci):
    daemon, summary = result_daemon
    if published_after_ci:
        summary.update(created_at="2026-12-01T01:13:00Z", updated_at="2026-12-01T01:13:10Z")
    replace_summary(daemon, summary)
    missing_request = pr_view(daemon, "missing-confirmed-request")
    assert missing_request["ci"]["status"] == "PASS" and missing_request["review"]["status"] == "BLOCKED"
    sent = review(daemon, "request-after-current-ci")
    assert sent["status"] == "SUCCEEDED", sent
    request_id = sent["result"]["result"]["remote_id"]
    assert request_id != summary["id"] and str(request_id) not in summary["body"]

    verified = pr_view(daemon, "trust-the-completed-current-head")
    assert (verified["ci"]["status"], verified["review"]["status"]) == ("PASS", "PASS")
    observed = verified["review"]
    assert (observed["head_sha"], observed["review_id"], observed["request_id"]) == (D, summary["id"], request_id)
    assert observed["policy_revision"] == "rev1"
    origin = observed["provider_evidence"]
    assert (origin["repository_id"], origin["pr_number"], origin["comment_id"]) == (REPOSITORY_ID, PR, summary["id"])
    assert (origin["user_id"], origin["app_id"], origin["updated_at"]) == (
        summary["user"]["id"], summary["performed_via_github_app"]["id"], summary["updated_at"])
    assert observed["scope"] == "provider_pr_diff" and observed["request_binding"] == "independent"
    assert "policy_revision" not in origin and "request_id" not in origin
    artifact = daemon.cli("object.get", scope_id=SCOPE, object_ref=verified["evidence_ref"])
    assert summary in json.loads(artifact["content"])["raw"]["review"]["issue_comments"]
    assert comment_authors(daemon) == ["app"]


def test_untrusted_unsupported_or_conflicting_results_cannot_reuse_a_previous_pass(result_daemon):
    daemon, summary = result_daemon
    assert review(daemon, "pin-request")["status"] == "SUCCEEDED"
    replace_summary(daemon, summary)
    assert pr_view(daemon, "initial-valid-review")["review"]["status"] == "PASS"

    wrong_user = deepcopy(summary)
    wrong_user["user"]["id"] += 1
    wrong_app = deepcopy(summary)
    wrong_app["performed_via_github_app"]["id"] += 1
    body = summary["body"]
    contradictory = {**summary, "id": summary["id"] + 1,
                     "body": body.replace('"has_unresolved_findings":false', '"has_unresolved_findings":true')}
    for reason, evidence in (
        ("wrong-user", [wrong_user]),
        ("wrong-app", [wrong_app]),
        ("wrong-repo", [{**summary, "issue_url": ISSUE.replace(REPOSITORY, "owner/unrelated")}]),
        ("wrong-pr", [{**summary, "issue_url": ISSUE.rsplit("/", 1)[0] + "/2"}]),
        ("old-head", [{**summary, "body": body.replace(D, "a" * 40)}]),
        ("short-head", [{**summary, "body": body.replace(D, D[:12])}]),
        ("unknown-format", [{**summary, "body": body.replace("codex-review-state:v1", "codex-review-state:v7")}]),
        ("quoted-marker", [{**summary, "body": "A conversation quoted this state:\n" + body}]),
        ("pending-status", [{**summary, "body": body.replace('"completed"', '"pending"')}]),
        ("absent-flag", [{**summary, "body": body.replace('"has_any_findings":false,', "")}]),
        ("unparsed-findings", [{**summary, "body": body.replace('"has_any_findings":false', '"has_any_findings":true')}]),
        ("conflicting-current-results", [summary, contradictory]),
    ):
        replace_summary(daemon, *evidence)
        current = pr_view(daemon, reason)
        assert current["ci"]["status"] == "PASS" and current["review"]["status"] == "BLOCKED", (reason, current["review"])

    replace_summary(daemon, summary)
    write_json(daemon.workspace / "remote.json", {"ci": "failure"})
    failed_ci = pr_view(daemon, "same-review-but-ci-failed")
    assert failed_ci["ci"]["status"] == "FAIL" and failed_ci["review"]["status"] == "BLOCKED"

    write_json(daemon.workspace / "remote.json", {"head": "a" * 40})
    other_head = pr_view(daemon, "review-cannot-follow-new-head")
    assert other_head["head_sha"] == "a" * 40 and other_head["review"]["status"] == "BLOCKED"

    write_json(daemon.workspace / "remote.json", {"base_ref": "phase/unapproved-retarget"})
    retargeted = refresh(daemon, "changed-review-scope")
    assert (retargeted["status"], retargeted["error"]["code"]) == ("FAILED", "PR_SCOPE_MISMATCH")
    assert comment_authors(daemon) == ["app"]
