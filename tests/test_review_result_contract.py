"""Use the captured Codex issue-comment format at the public PR gate."""

from base64 import b64encode
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from adapters.codex_review import completed_review
from controller.delivery import DeliveryError
from controller.specs import validate_profile
from controller.storage import Store
from test_github_flow_dev import CHECKOUT_POLICY, run
from test_handoff_contract import handoff_job
from test_review_trigger_contract import (
    D, ISSUE, PR, REPOSITORY, REPOSITORY_ID, SCOPE, comment_authors, pr_revision,
    review, review_daemon, start, write_json,
)
from test_transport_contract import local_delivery


PRIOR_REVIEW_HEAD = "a" * 40


def load_codex_summary():
    # Captured GitHub issue comment 7297161630. Change the test PR namespace and H,
    # preserving the machine block, source IDs, and absence of any request backlink.
    path = Path(__file__).parent / "fixtures" / "codex-review-summary.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    summary.update(issue_url=ISSUE,
                   html_url=f"https://github.com/{REPOSITORY}/pull/{PR}#issuecomment-{summary['id']}",
                   body=summary["body"].replace("9d99ee9cc3aff7b8590d625bb7e1d4a486518548", D))
    return summary


@pytest.fixture
def result_daemon(review_daemon):
    daemon = review_daemon
    daemon.close()
    summary = load_codex_summary()
    with closing(Store(daemon.home)) as store:
        project = store.get(SCOPE, "project", SCOPE)
        github = project["policy"]["github"]
        github["review_actor"] = summary["user"]["login"]
        github["review_evidence"] = {"format": "codex-review-state:v1", "user_id": summary["user"]["id"],
                                     "app_id": summary["performed_via_github_app"]["id"]}
        project["control_revision"] = 0
        project["spec_profile"] = validate_profile({"profile_id": "dimension-sdd-v1"})
        store.put(SCOPE, "project", SCOPE, project, project["revision"])
        idle = store.get(SCOPE, "attempt", "attempt-test")
        store.put(SCOPE, "attempt", "attempt-test", {**idle, "state": "SUCCEEDED", "terminal_confirmed": True}, idle["revision"])
    start(daemon)
    return daemon, summary


def refresh(daemon, label, **payload):
    return handoff_job(daemon, "pr.refresh", scope_id=SCOPE, request_id=label, task_id="dev",
                       expected_revision=pr_revision(daemon), **payload)


def pr_view(daemon, label, **payload):
    job = refresh(daemon, label, **payload)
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
    cited = {**summary, "id": summary["id"] + 2, "body": "A conversation quoted this state:\n" + body}
    old = {**summary, "id": summary["id"] + 3, "body": body.replace(D, "a" * 40),
           "updated_at": "2026-12-01T01:16:00Z"}
    replace_summary(daemon, old, cited, summary)
    live = pr_view(daemon, "current-summary-with-quote-and-older-head")["review"]
    assert (live["status"], live["review_id"]) == ("PASS", summary["id"])
    contradictory = {**summary, "id": summary["id"] + 1,
                     "body": body.replace('"has_unresolved_findings":false', '"has_unresolved_findings":true')}
    for reason, evidence in (
        ("wrong-user", [wrong_user]),
        ("wrong-app", [wrong_app]),
        ("wrong-repo", [{**summary, "issue_url": ISSUE.replace(REPOSITORY, "owner/unrelated")}]),
        ("wrong-pr", [{**summary, "issue_url": ISSUE.rsplit("/", 1)[0] + "/2"}]),
        ("old-head", [{**summary, "body": body.replace(D, "a" * 40)}]),
        ("short-head", [{**summary, "body": body.replace(D, D[:12])}]),
        ("bare-marker-without-summary-header", [{**summary, "body": body.splitlines()[1]}]),
        ("unknown-format", [{**summary, "body": body.replace("codex-review-state:v1", "codex-review-state:v7")}]),
        ("quoted-marker", [cited]),
        ("pending-status", [{**summary, "body": body.replace('"completed"', '"pending"')}]),
        ("absent-flag", [{**summary, "body": body.replace('"has_any_findings":false,', "")}]),
        ("unparsed-findings", [{**summary, "body": body.replace('"has_any_findings":false', '"has_any_findings":true')}]),
        ("conflicting-current-results", [summary, contradictory]),
    ):
        replace_summary(daemon, *evidence)
        current = pr_view(daemon, reason)
        assert current["ci"]["status"] == "PASS" and current["review"]["status"] == "BLOCKED", (reason, current["review"])

    replace_summary(daemon, summary)
    for phase in ("APPROVED", "DISMISSED", "UNRECOGNIZED"):
        submitted = {"id": 100501, "user": summary["user"], "performed_via_github_app": summary["performed_via_github_app"],
                     "commit_id": D, "state": phase, "body": "Requires human verification. Finding details were omitted.",
                     "submitted_at": "2026-12-01T01:10:29Z"}
        write_json(daemon.workspace / "remote.json", {"reviews": [submitted]})
        unresolved = pr_view(daemon, f"unparsed-authentic-{phase}")
        assert unresolved["ci"]["status"] == "PASS" and unresolved["review"]["status"] == "BLOCKED", unresolved["review"]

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


@pytest.mark.parametrize(
    ("review_head", "review_body", "inline_commits", "blocked"),
    [
        pytest.param(PRIOR_REVIEW_HEAD, "", {"original_commit_id": PRIOR_REVIEW_HEAD, "commit_id": D},
                     False, id="historical-finding-moved-to-current-head"),
        pytest.param(D, "", {"original_commit_id": D, "commit_id": PRIOR_REVIEW_HEAD},
                     True, id="current-finding-moved-to-another-commit"),
        pytest.param(PRIOR_REVIEW_HEAD, "", {"commit_id": PRIOR_REVIEW_HEAD},
                     True, id="missing-original-commit"),
        pytest.param(PRIOR_REVIEW_HEAD, "", {"original_commit_id": PRIOR_REVIEW_HEAD[:12], "commit_id": PRIOR_REVIEW_HEAD},
                     True, id="abbreviated-original-commit"),
        pytest.param(D, "The command accepts stale results.", None, True, id="nonempty-native-review-at-current-head"),
    ],
)
def test_empty_summary_checks_native_findings_against_the_original_review_commit(
    review_head, review_body, inline_commits, blocked,
):
    codex_summary = load_codex_summary()
    actor = codex_summary["user"]
    native_review = {"id": 100501, "user": actor, "commit_id": review_head,
                     "state": "COMMENTED", "body": review_body, "submitted_at": "2026-12-01T01:09:47Z"}
    inline = []
    if inline_commits is not None:
        inline.append({"id": 100502, "pull_request_review_id": native_review["id"], "user": actor,
                       "body": "The command accepts stale results.", "path": "src/tool.py", **inline_commits})
    facts = {"repository_id": REPOSITORY_ID, "pr_number": PR, "head_sha": D,
             "issue_comments": [codex_summary], "reviews": [native_review], "review_comments": inline}
    trust = {"format": "codex-review-state:v1", "user_id": actor["id"],
             "app_id": codex_summary["performed_via_github_app"]["id"]}

    if blocked:
        with pytest.raises(DeliveryError) as error:
            completed_review(facts, issue_url=ISSUE, head_sha=D, actor=actor["login"], trust=trust)
        assert error.value.code == "REVIEW_UNCONFIRMED"
    else:
        evidence = completed_review(facts, issue_url=ISSUE, head_sha=D, actor=actor["login"], trust=trust)
        assert (evidence["head_sha"], evidence["review_id"], evidence["findings"]) == (D, codex_summary["id"], [])


@pytest.mark.parametrize(
    ("security_review", "blocked"),
    [
        pytest.param((D, "completed", True, True), True, id="current-unresolved-security-findings"),
        pytest.param((D, "completed", None, None), True, id="current-security-missing-completion-flags"),
        pytest.param((PRIOR_REVIEW_HEAD, "completed", True, True), False, id="historical-security-findings"),
        pytest.param(None, False, id="legacy-no-security-section"),
        pytest.param((None, None, None, None), False, id="legacy-null-security-section"),
        pytest.param((D, "completed", False, False), False, id="current-clean-security-review"),
    ],
)
def test_empty_summary_checks_the_current_security_result(security_review, blocked):
    summary = load_codex_summary()
    heading, marker = summary["body"].splitlines()
    prefix, suffix = "<!-- codex-review-state:v1 ", " -->"
    state = json.loads(marker.removeprefix(prefix).removesuffix(suffix))
    if security_review is None:
        del state["security_review"]
    else:
        commit, status, any_findings, unresolved = security_review
        state["security_review"] = {"commit_sha": commit, "status": status, "has_any_findings": any_findings,
                                    "has_unresolved_findings": unresolved}
    summary["body"] = f"{heading}\n{prefix}{json.dumps(state)}{suffix}"
    user = summary["user"]
    facts = {"repository_id": REPOSITORY_ID, "pr_number": PR, "head_sha": D,
             "issue_comments": [summary], "reviews": [], "review_comments": []}
    trust = {"format": "codex-review-state:v1", "user_id": user["id"],
             "app_id": summary["performed_via_github_app"]["id"]}

    if blocked:
        with pytest.raises(DeliveryError) as error:
            completed_review(facts, issue_url=ISSUE, head_sha=D, actor=user["login"], trust=trust)
        assert error.value.code == "REVIEW_UNCONFIRMED"
    else:
        evidence = completed_review(facts, issue_url=ISSUE, head_sha=D, actor=user["login"], trust=trust)
        assert (evidence["head_sha"], evidence["review_id"], evidence["findings"]) == (D, summary["id"], [])


def policy_requests(daemon, scope, label, policy):
    project = daemon.cli("project.status", scope_id=scope)["project"]
    binding = {"scope_id": scope, "expected_revision": project["revision"]}
    return (
        ("decision.submit", {**binding, "request_id": f"approve-{label}", "decision_id": label, "kind": "project_policy",
         "actor_id": "fixture-user", "raw_message": "Approve the explicit project policy change.",
         "task_ids": [], "changes": {"policy": policy}}),
        ("project.policy.apply", {**binding, "request_id": f"adopt-{label}", "decision_ref": label}),
    )


def adopt_policy(daemon, scope, label, policy):
    for command, payload in policy_requests(daemon, scope, label, policy):
        assert daemon.cli(command, **payload)["accepted"] is True
    return daemon.cli("project.status", scope_id=scope)["project"]


def pause_for_policy(daemon, scope):
    project = daemon.cli("project.status", scope_id=scope)["project"]
    daemon.cli("run.pause", scope_id=scope, request_id=f"pause-{scope}-policy", expected_revision=project["control_revision"])
    return project["policy"]


def adopt_review_revision_two(daemon):
    policy = pause_for_policy(daemon, SCOPE)
    v2 = {**policy, "github": {**policy["github"], "review_policy_revision": "rev2"}}
    adopt_policy(daemon, SCOPE, "review-rule-v2", v2)
    assert daemon.cli("project.status", scope_id=SCOPE)["project"]["policy"]["github"]["review_policy_revision"] == "rev2"


def test_a_new_policy_and_request_cannot_relabel_adopted_review_evidence(result_daemon):
    daemon, summary = result_daemon
    original = review(daemon, "policy-one-request")["result"]["result"]
    replace_summary(daemon, summary)
    adopted = pr_view(daemon, "policy-one-adoption")
    reviewed = adopted["review"]
    assert (reviewed["status"], reviewed["policy_revision"], reviewed["request_id"]) == ("PASS", "rev1", original["remote_id"])
    adopt_review_revision_two(daemon)

    requested = review(daemon, "policy-two-request")
    assert requested["status"] == "SUCCEEDED", requested
    fresh = requested["result"]["result"]
    assert fresh["policy_revision"] == "rev2" and fresh["remote_id"] != original["remote_id"]
    same_provider_fact = pr_view(daemon, "old-provider-fact-under-new-rules")
    assert same_provider_fact["ci"]["status"] == "PASS" and same_provider_fact["review"]["status"] == "BLOCKED"
    historical = daemon.cli("object.get", scope_id=SCOPE, object_ref=adopted["evidence_ref"])
    assert json.loads(historical["content"])["review"] == reviewed
    assert comment_authors(daemon) == ["app", "app"]


def test_pending_summaries_for_identified_old_heads_do_not_block_current_review(result_daemon):
    daemon, summary = result_daemon
    assert review(daemon, "request-for-current-head")["status"] == "SUCCEEDED"
    old = []
    uncompleted = summary["body"].replace('"has_any_findings":false', '"has_any_findings":null')
    uncompleted = uncompleted.replace('"has_unresolved_findings":false', '"has_unresolved_findings":null')
    for index, (prior, phase) in enumerate((("a" * 40, "running"), ("e" * 40, "pending")), start=1):
        body = uncompleted.replace(D, prior).replace('"completed"', json.dumps(phase))
        old.append({**summary, "id": summary["id"] + index, "body": body})
    replace_summary(daemon, *old, summary)
    current = pr_view(daemon, "current-completion-and-historical-pending")
    assert current["ci"]["status"] == "PASS"
    assert current["review"]["status"] == "PASS", current["review"]
    assert current["review"]["review_id"] == summary["id"]


def test_a_review_observed_before_its_gates_cannot_be_relabelled_after_rule_change(result_daemon):
    daemon, summary = result_daemon
    replace_summary(daemon, summary)
    write_json(daemon.workspace / "remote.json", {"ci": "failure"})
    observed = pr_view(daemon, "valid-summary-observed-while-ci-failed")
    assert observed["ci"]["status"] == "FAIL" and observed["review"]["status"] == "BLOCKED"
    earlier = daemon.cli("object.get", scope_id=SCOPE, object_ref=observed["evidence_ref"])
    assert summary in json.loads(earlier["content"])["raw"]["review"]["issue_comments"]
    assert comment_authors(daemon) == []

    adopt_review_revision_two(daemon)
    write_json(daemon.workspace / "remote.json", {})
    ready = pr_view(daemon, "v2-current-ci-without-request")
    assert ready["ci"]["status"] == "PASS" and ready["review"]["status"] == "BLOCKED"
    sent = review(daemon, "v2-request-after-ci")
    assert sent["status"] == "SUCCEEDED" and sent["result"]["result"]["policy_revision"] == "rev2", sent

    current = pr_view(daemon, "v2-must-not-adopt-original-summary")
    assert current["ci"]["status"] == "PASS" and current["review"]["status"] == "BLOCKED", current["review"]
    assert comment_authors(daemon) == ["app"]


def test_review_label_cannot_be_rebound_to_new_rules_in_the_same_project(result_daemon):
    daemon, _ = result_daemon
    original = daemon.cli("project.status", scope_id=SCOPE)["project"]
    v1 = pause_for_policy(daemon, SCOPE)
    trust = v1["github"]["review_evidence"]
    v2 = {**v1, "github": {**v1["github"], "review_policy_revision": "rev2",
                            "review_evidence": {**trust, "app_id": trust["app_id"] + 1}}}
    active = adopt_policy(daemon, SCOPE, "first-trust-change", v2)

    def history(revision):
        return daemon.cli("project.policy.get", scope_id=SCOPE, policy_revision=revision)

    revisions = [original["policy_revision"], active["policy_revision"]]
    before = [history(revision) for revision in revisions]
    rebind = {**v2, "github": {**v2["github"], "review_policy_revision": "rev1",
                                "review_evidence": {**trust, "app_id": trust["app_id"] + 2}}}
    for command, payload in policy_requests(daemon, SCOPE, "reuse-historical-review-label", rebind):
        response = daemon.cli_process(command, payload)
        if response.returncode:
            assert json.loads(response.stderr)["error"]["code"] == "INPUT_INVALID", response.stderr
            break
    else:
        pytest.fail("A new Review trust policy was adopted under a previously used label")
    assert daemon.cli("project.status", scope_id=SCOPE)["project"] == active
    assert [history(revision) for revision in revisions] == before

    unchanged_review = adopt_policy(daemon, SCOPE, "unrelated-policy-change", {**v2, "log_limit_bytes": 65536})
    assert unchanged_review["policy_revision"] != active["policy_revision"]
    assert unchanged_review["policy"]["github"] == v2["github"]
    restored = {**unchanged_review["policy"], "github": {**v1["github"], "review_policy_revision": "rev3"}}
    assert adopt_policy(daemon, SCOPE, "restore-older-rules-as-new", restored)["policy"] == restored
    assert [history(revision) for revision in revisions] == before

    other = "other-project"
    daemon.cli("project.register", scope_id=other, request_id="register-independent-review-policy",
               expected_absent=True, name="Independent project", repository_id=str(REPOSITORY_ID),
               target_branch="phase/independent", workspace=str(daemon.workspace), policy=v1)
    pause_for_policy(daemon, other)
    assert adopt_policy(daemon, other, "other-project-uses-same-label", v2)["policy"]["github"] == v2["github"]


def checkout_routes():
    """Raw Actions archives for the re-run on H after the move to a different base."""
    check, collector, run_id = run(D, "develop")["id"], 802, 809
    routes = {}

    def archive(identifier, name, filename, record, created):
        buffer = BytesIO()
        with ZipFile(buffer, "w") as output:
            output.writestr(filename, json.dumps(record))
        raw = buffer.getvalue()
        archive_digest = "sha256:" + sha256(raw).hexdigest()
        route = f"/actions/artifacts/{identifier}"
        routes[route] = {"id": identifier, "name": name, "created_at": created, "expired": False,
                         "digest": archive_digest, "workflow_run": {"id": run_id, "head_sha": D,
                         "repository_id": REPOSITORY_ID, "head_repository_id": REPOSITORY_ID}}
        routes[route + "/zip"] = b64encode(raw).decode()
        return archive_digest

    child = archive(910, f"coco-job-checkout-1-{check}", "checkout.json", {"check_run_id": check, "checked_out_sha": D},
                    "2026-12-01T08:00:10Z")
    archive(911, f"coco-checkout-1-{collector}", "coco-checkout.json", {"schema_version": 2, "workflow_run_id": run_id,
            "run_attempt": 1, "producer_check_run_id": collector, "jobs": {str(check): {"checked_out_sha": D,
            "artifact_id": 910, "artifact_digest": child}}}, "2026-12-01T08:01:00Z")
    job_url = f"https://api.github.com/repos/{REPOSITORY}/check-runs"
    job = {"run_id": run_id, "head_sha": D, "status": "completed", "conclusion": "success"}
    endpoint = f"/actions/runs/{run_id}/attempts/1"
    workflow = CHECKOUT_POLICY["workflow_path"]
    routes[endpoint] = {"id": run_id, "run_attempt": 1, "status": "completed", "head_sha": D, "event": "pull_request",
                        "workflow_id": CHECKOUT_POLICY["workflow_id"], "path": workflow + f"@refs/pull/{PR}/merge",
                        "pull_requests": [{"number": PR}], "repository": {"id": REPOSITORY_ID},
                        "head_repository": {"id": REPOSITORY_ID}, "run_started_at": "2026-12-01T08:00:00Z",
                        "updated_at": "2026-12-01T08:02:00Z"}
    routes[endpoint + "/jobs"] = {"jobs": [
        {**job, "id": 810, "name": "develop", "started_at": "2026-12-01T08:00:02Z", "completed_at": "2026-12-01T08:00:40Z",
         "check_run_url": f"{job_url}/{check}", "steps": [{"name": CHECKOUT_POLICY["untrusted_step"],
         "started_at": "2026-12-01T08:00:20Z", "conclusion": "success"}]},
        {**job, "id": 811, "name": CHECKOUT_POLICY["producer_job"], "started_at": "2026-12-01T08:00:51Z",
         "completed_at": "2026-12-01T08:01:10Z", "check_run_url": f"{job_url}/{collector}"},
    ]}
    routes[f"/contents/{workflow}"] = {"type": "file", "path": workflow, "sha": CHECKOUT_POLICY["workflow_blob"]}
    return routes, {"workflow_run_id": run_id, "run_attempt": 1, "artifact_id": 911}


def test_returning_to_an_old_head_remembers_prior_review_comparison_scope(result_daemon):
    daemon, summary = result_daemon
    assert review(daemon, "request-for-original-head")["status"] == "SUCCEEDED"
    replace_summary(daemon, summary)
    assert pr_view(daemon, "original-review-adopted")["review"]["status"] == "PASS"

    write_json(daemon.workspace / "remote.json", {"head": "a" * 40})
    moved = pr_view(daemon, "head-temporarily-moved")
    assert moved["head_sha"] == "a" * 40 and moved["review"]["status"] == "BLOCKED"

    routes, evidence = checkout_routes()
    write_json(daemon.workspace / "remote.json", {"base": "c" * 40, "routes": routes})
    returned = pr_view(daemon, "old-head-with-new-comparison-base", checkout_evidence=evidence)
    assert returned["head_sha"] == D and returned["base_sha"] == "c" * 40
    assert returned["ci"]["status"] == "PASS" and returned["review"]["status"] == "BLOCKED", returned["review"]
    assert comment_authors(daemon) == ["app"]
