"""AC-010 Review using platform-configured rules and durable request receipts."""

import asyncio
from hashlib import sha256
from importlib.resources import files
from io import BytesIO
import json
from pathlib import Path
from shutil import copytree
import subprocess
import tarfile

import pytest

import test_candidate_review_contract as candidate
import test_review_trigger_contract as trigger
from test_candidate_review_contract import reviewed_sources
from test_execution_contract import start_daemon_with_fault
from test_handoff_contract import handoff_job
from test_review_result_contract import (
    adopt_policy, pause_for_policy, policy_requests, pr_view, replace_summary, result_daemon,
)
from test_review_trigger_contract import review_daemon
from test_transport_contract import local_delivery


PROMPT = "codex-review-v1.prompt.md"
SCHEMA = "codex-review-v1.schema.json"
POLICY_KEY = "review_prompt_sha256"
PLAIN_RUNTIME = "06c6f81e7a73bb23560e5f65fe439db6a8e86b39"
LONG_PROMPT_RUNTIME = "82b882c3fe6ca32964ddb5b98721a7e23d2a71a8"


def packaged(name):
    return files("adapters").joinpath(name).read_bytes()


def pinned_policy(policy, prompt=None):
    prompt = packaged(PROMPT) if prompt is None else prompt
    return {**policy, "github": {**policy["github"], POLICY_KEY: sha256(prompt).hexdigest(),
                                 "review_policy_revision": "structured-probe-v1"}}


def enable_structured_prompt(daemon, prompt=None):
    plain = pause_for_policy(daemon, trigger.SCOPE)
    structured = pinned_policy(plain, prompt)
    adopted = adopt_policy(daemon, trigger.SCOPE, "enable-structured-prompt", structured)
    assert adopted["policy"] == structured
    return plain


def reject_policy(daemon, label, policy):
    for command, payload in policy_requests(daemon, trigger.SCOPE, label, policy):
        reply = daemon.cli_process(command, payload)
        if reply.returncode:
            assert json.loads(reply.stderr)["error"]["code"] == "INPUT_INVALID", reply.stderr
            return
    pytest.fail(f"Invalid Review Prompt policy adopted: {label}")


def assert_exact_request(receipt, comment, *, historical_resources=None):
    prompt, schema = historical_resources or (packaged(PROMPT), packaged(SCHEMA))
    marker = receipt["operation_marker"]
    command = "@codex review"
    if historical_resources is not None:
        command += "\n\n" + prompt.decode("utf-8").strip()
    expected = f"{command}\n\n<!-- {marker} -->"
    assert comment["body"] == expected
    assert (receipt["remote_id"], receipt["trigger_actor"]["id"]) == (comment["id"], trigger.USER["id"])
    assert receipt["prompt_sha256"] == sha256(prompt).hexdigest()
    assert receipt["schema_sha256"] == sha256(schema).hexdigest()
    assert receipt["body_sha256"] == sha256(expected.encode("utf-8")).hexdigest()


def start_with_runtime(daemon, runtime):
    prefix = """
import sys
runtime = sys.argv.pop(1)
sys.path.insert(0, runtime)
from adapters import github
assert github.__file__.startswith(runtime + "/")
"""
    start_daemon_with_fault(daemon, prefix + trigger.DAEMON, str(runtime), str(daemon.workspace),
                            str(Path(trigger.__file__).parent))


def archived_runtime(daemon, commit):
    runtime = daemon.workspace / f"controller-{commit[:12]}"
    runtime.mkdir()
    repository = Path(__file__).resolve().parents[1]
    archive = subprocess.run(["git", "-C", str(repository), "archive", commit], check=True,
                             capture_output=True).stdout
    with tarfile.open(fileobj=BytesIO(archive)) as old:
        old.extractall(runtime, filter="data")
    return runtime


def test_only_packaged_prompt_digest_can_be_adopted_under_a_new_review_revision(result_daemon):
    daemon, _ = result_daemon
    plain = pause_for_policy(daemon, trigger.SCOPE)
    structured = pinned_policy(plain)
    invalid = {**structured, "github": {**structured["github"], POLICY_KEY: "0" * 64}}
    reject_policy(daemon, "foreign-prompt-content", invalid)
    same_revision = {**structured, "github": {**structured["github"],
                                              "review_policy_revision": plain["github"]["review_policy_revision"]}}
    reject_policy(daemon, "add-prompt-without-review-revision", same_revision)
    active = adopt_policy(daemon, trigger.SCOPE, "approved-prompt", structured)
    assert active["policy"] == structured

    removed = {**plain, "github": {**plain["github"],
                                   "review_policy_revision": structured["github"]["review_policy_revision"]}}
    reject_policy(daemon, "remove-prompt-without-review-revision", removed)
    assert daemon.cli("project.status", scope_id=trigger.SCOPE)["project"] == active
    restored = {**plain, "github": {**plain["github"], "review_policy_revision": "plain-after-probe"}}
    assert adopt_policy(daemon, trigger.SCOPE, "approved-removal", restored)["policy"] == restored
    assert trigger.comment_authors(daemon) == []


def test_structured_review_posts_only_the_command_and_marker_after_ci_and_keeps_raw(result_daemon):
    daemon, summary = result_daemon
    enable_structured_prompt(daemon)
    trigger.user_config(daemon)
    override = daemon.cli_process("review.request", {"scope_id": trigger.SCOPE, "request_id": "custom-body",
                                  "task_id": "dev", "expected_revision": trigger.pr_revision(daemon), "body": "custom"})
    assert override.returncode != 0
    trigger.write_json(daemon.workspace / "remote.json", {"ci": "failure"})
    assert trigger.review(daemon, "structured-request-before-ci")["status"] == "FAILED"
    assert trigger.comment_authors(daemon) == []

    trigger.write_json(daemon.workspace / "remote.json", {})
    offset = len(trigger.trace(daemon))
    job = trigger.review(daemon, "structured-request-after-ci")
    assert job["status"] == "SUCCEEDED", job
    receipt = job["result"]["result"]
    comment, = json.loads((daemon.workspace / "comments.json").read_text(encoding="utf-8"))
    assert receipt["policy_revision"] == "structured-probe-v1" and receipt["head_sha"] == trigger.D
    assert_exact_request(receipt, comment)
    assert [row for row in trigger.trace(daemon)[offset:] if row[-1] == "user"] == [
        ["GET", "/user", "user"], ["POST", trigger.ISSUE.removeprefix("https://api.github.com") + "/comments", "user"],
    ]

    replace_summary(daemon, summary)
    view = pr_view(daemon, "structured-mode-rejects-legacy-empty-summary")
    assert view["ci"]["status"] == "PASS"
    assert (view["review"]["status"], view["review"]["code"]) == ("BLOCKED", "REVIEW_UNCONFIRMED")
    raw = daemon.cli("object.get", scope_id=trigger.SCOPE, object_ref=view["evidence_ref"])
    assert summary in json.loads(raw["content"])["raw"]["review"]["issue_comments"]
    assert trigger.comment_authors(daemon) == ["user"]


def test_unknown_long_request_reconciles_only_the_saved_body_and_actor_after_upgrade(result_daemon):
    daemon, _ = result_daemon
    runtime = archived_runtime(daemon, LONG_PROMPT_RUNTIME)
    historical = tuple((runtime / "adapters" / name).read_bytes() for name in (PROMPT, SCHEMA))
    daemon.close()
    start_with_runtime(daemon, runtime)
    plain = enable_structured_prompt(daemon, historical[0])
    trigger.user_config(daemon)
    trigger.write_json(daemon.workspace / "remote.json", {"lose_reply": True})
    args = {"scope_id": trigger.SCOPE, "request_id": "lost-structured-request", "task_id": "dev",
            "expected_revision": trigger.pr_revision(daemon)}
    lost = handoff_job(daemon, "review.request", **args)
    assert lost["status"] == "UNKNOWN", lost
    comments = daemon.workspace / "comments.json"
    original, = json.loads(comments.read_text(encoding="utf-8"))

    daemon.close()
    alternate = daemon.workspace / "alternate-package"
    package = alternate / "adapters"
    copytree(files("adapters"), package)
    (package / PROMPT).write_bytes(packaged(PROMPT) + b"\nThe prompt changed after the dispatch.\n")
    (package / SCHEMA).write_bytes(packaged(SCHEMA) + b"\n")
    trigger.user_config(daemon, actor=trigger.OTHER)
    trigger.write_json(daemon.workspace / "remote.json", {"actor": trigger.OTHER, "head": "e" * 40})
    start_with_runtime(daemon, alternate)
    assert daemon.cli("review.request", **args)["job_id"] == lost["job_id"]
    offset = len(trigger.trace(daemon))

    impostor = {**original, "id": 2001, "user": trigger.OTHER}
    edited = {**original, "body": original["body"].replace("@codex review\n", "@codex review\n\nEdited after posting.\n", 1)}
    for label, rows in (("no-comment-evidence", []), ("rotated-author", [impostor]), ("modified-body", [edited]),
                        ("two-exact-matches", [original, {**original, "id": 2002}])):
        trigger.write_json(comments, rows)
        later = trigger.reconcile(daemon, args["request_id"], label)
        assert later["status"] != "SUCCEEDED", later
        assert daemon.cli("job.status", scope_id=trigger.SCOPE, job_id=lost["job_id"])["status"] == "UNKNOWN"

    trigger.write_json(comments, [impostor, original])
    recovered = trigger.reconcile(daemon, args["request_id"], "exact-original-structured-comment")
    assert recovered["status"] == "SUCCEEDED", recovered
    receipt = recovered["result"]["result"]
    assert receipt["head_sha"] == trigger.D and receipt["policy_revision"] == "structured-probe-v1"
    assert_exact_request(receipt, original, historical_resources=historical)
    assert not any(kind == "user" for _, _, kind in trigger.trace(daemon)[offset:])

    restored = {**plain, "github": {**plain["github"], "review_policy_revision": "plain-after-probe"}}
    adopt_policy(daemon, trigger.SCOPE, "later-plain-policy", restored)
    replay = handoff_job(daemon, "review.request", **args)
    assert replay["job_id"] == lost["job_id"] and replay["status"] == "SUCCEEDED"
    assert_exact_request(replay["result"]["result"], original, historical_resources=historical)
    assert trigger.comment_authors(daemon) == ["user"]


def test_rejected_long_request_cannot_send_its_archived_body_after_upgrade(result_daemon):
    daemon, _ = result_daemon
    runtime = archived_runtime(daemon, LONG_PROMPT_RUNTIME)
    daemon.close()
    start_with_runtime(daemon, runtime)
    enable_structured_prompt(daemon, (runtime / "adapters" / PROMPT).read_bytes())
    trigger.user_config(daemon)
    trigger.write_json(daemon.workspace / "remote.json", {"reject_comment": True})
    rejected = trigger.review(daemon, "old-long-post-rejected")
    assert (rejected["status"], rejected["error"]["code"]) == ("FAILED", "GITHUB_HTTP_ERROR"), rejected
    assert trigger.comment_authors(daemon) == ["user"]
    assert json.loads((daemon.workspace / "comments.json").read_text(encoding="utf-8")) == []

    daemon.close()
    trigger.write_json(daemon.workspace / "remote.json", {})
    trigger.start(daemon)
    offset = len(trigger.trace(daemon))
    for label, token_file in (("retry-same-rejected-attempt", "secrets/review.pat"),
                              ("retry-with-no-pat-file", "secrets/missing.pat")):
        trigger.user_config(daemon, token_file=token_file)
        replay = trigger.review(daemon, label, review_attempt=1)
        assert replay["status"] == "FAILED", replay
        assert replay["error"]["code"] == "GITHUB_REVIEW_TRIGGER_UNAVAILABLE", replay
    assert not any(kind == "user" for _, _, kind in trigger.trace(daemon)[offset:])
    assert trigger.comment_authors(daemon) == ["user"]
    assert json.loads((daemon.workspace / "comments.json").read_text(encoding="utf-8")) == []


def test_plain_unknown_from_previous_runtime_is_still_reconciled(review_daemon):
    daemon = review_daemon
    runtime = archived_runtime(daemon, PLAIN_RUNTIME)
    daemon.close()
    trigger.user_config(daemon)
    trigger.write_json(daemon.workspace / "remote.json", {"lose_reply": True})
    start_with_runtime(daemon, runtime)
    lost = trigger.review(daemon, "legacy-plain-unknown")
    assert lost["status"] == "UNKNOWN", lost
    posted, = json.loads((daemon.workspace / "comments.json").read_text(encoding="utf-8"))

    daemon.close()
    trigger.start(daemon)
    recovered = trigger.reconcile(daemon, "legacy-plain-unknown", "read-legacy-plain-comment")
    assert recovered["status"] == "SUCCEEDED", recovered
    receipt = recovered["result"]["result"]
    assert posted["body"] == f"@codex review\n\n<!-- {receipt['operation_marker']} -->"
    assert receipt["remote_id"] == posted["id"]
    assert daemon.cli("job.status", scope_id=trigger.SCOPE, job_id=lost["job_id"])["status"] == "SUCCEEDED"
    assert trigger.comment_authors(daemon) == ["user"]


def test_structured_candidate_cannot_freeze_using_a_legacy_empty_summary(monkeypatch, reviewed_sources):
    with candidate.candidate_case(monkeypatch, reviewed_sources) as (case, report, client):
        wire, _, _ = candidate.configure_review_client(monkeypatch, case, client, exact_checkout=True)
        project = case.store.get(candidate.SCOPE, "project", candidate.SCOPE)
        policy = project["policy"]
        policy["github"][POLICY_KEY] = sha256(packaged(PROMPT)).hexdigest()
        case.store.put(candidate.SCOPE, "project", candidate.SCOPE,
                       {**project, "policy": policy}, project["revision"])

        async def exercise():
            async with asyncio.timeout(15), candidate.listen(client.home):
                current = await candidate.revision(client)
                await candidate.submit_report(client, report, current)
                opened = await candidate.succeeded(client, "candidate.review.open", **candidate.open_args(current))
                receipt = await candidate.succeeded(client, "candidate.review.request",
                                                     **candidate.request_args(opened["revision"]))
                blocked = await candidate.denied(client, "candidate.freeze", **candidate.freeze_args(current))
                assert blocked["code"] in {"REVIEW_UNCONFIRMED", "CANDIDATE_REVIEW_UNCONFIRMED"}, blocked
                assert case.store.find(candidate.SCOPE, "candidate") == []
                assert len(wire.comment_posts) == 1
                comment, = wire.comments
                assert_exact_request(receipt, comment)

        asyncio.run(exercise())
