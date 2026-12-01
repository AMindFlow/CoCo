"""Approved single-repository User Review triggering over the public CLI."""

import asyncio
from base64 import b64decode
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from shutil import copytree
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from cli.client import request
from controller.errors import DeliveryError
from controller.storage import Store, digest
import test_github_flow_dev as github_fixtures
from test_execution_contract import start_daemon_with_fault
from test_github_flow_dev import B, D, run
from test_handoff_contract import handoff_job
from test_transport_contract import local_delivery


SCOPE = "project"
REPOSITORY_ID = 90
REPOSITORY = "owner/repo"
USER = {"id": 778, "login": "fixture-reviewer", "type": "User"}
OTHER = {**USER, "id": 779}
BOT = {"id": 780, "login": "fixture-develop[bot]", "type": "Bot"}
PAT = "github_pat_fixture_coco_review_canary_never_persist"
APP = "ghs_fixture_role_app"
PR = 1
ISSUE = f"https://api.github.com/repos/{REPOSITORY}/issues/{PR}"


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


class ReviewHTTP:
    """Controlled GitHub wire responses. The HTTP journal never records credentials."""

    def __init__(self, folder):
        self.folder = folder
        self.comments = folder / "comments.json"

    def __call__(self, method, url, headers, data):
        route = urlsplit(url)
        assert route.scheme == "https" and route.netloc == "api.github.com"
        bearer = headers["Authorization"].removeprefix("Bearer ")
        path = route.path
        settings = json.loads((self.folder / "remote.json").read_text(encoding="utf-8"))
        comment = f"/repos/{REPOSITORY}/issues/{PR}/comments"
        token_kind = "user" if bearer == PAT else "app" if bearer == APP else "installation"
        with (self.folder / "http.jsonl").open("a", encoding="utf-8") as journal:
            journal.write(json.dumps([method, path, token_kind]) + "\n")

        def reply(payload, status=200):
            return status, {}, json.dumps(payload).encode()

        repo = {"id": REPOSITORY_ID, "owner": {"login": "owner"}, "name": "repo", "full_name": REPOSITORY}
        if path.startswith("/app/installations/"):
            assert method == "POST" and token_kind == "installation"
            binding = json.loads(data)
            assert binding["repository_ids"] == [REPOSITORY_ID]
            return reply({"token": APP, "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                          "permissions": binding["permissions"], "repositories": [{"id": REPOSITORY_ID}],
                          "repository_selection": "selected"}, 201)
        if path == "/user":
            assert method == "GET" and token_kind == "user"
            return reply(settings.get("actor", USER))
        if path == f"/repositories/{REPOSITORY_ID}":
            assert method == "GET"
            return reply(repo)
        assert path.startswith(f"/repos/{REPOSITORY}") and token_kind in {"app", "user"}
        if path == comment:
            existing = json.loads(self.comments.read_text(encoding="utf-8"))
            if method == "GET":
                return reply(existing)
            assert method == "POST"
            body = json.loads(data)["body"]
            assert body.startswith("@codex review\n") and PAT not in body
            if settings.get("reject_comment"):
                return reply({"message": "Fixture rejects this comment without creating it"}, 403)
            actor = settings.get("reply_actor", USER) if token_kind == "user" else BOT
            item = {"id": 701 + len(existing), "body": body, "issue_url": ISSUE, "user": actor,
                    "html_url": f"https://github.com/{REPOSITORY}/pull/{PR}#issuecomment-{701 + len(existing)}",
                    "created_at": "2026-12-01T01:12:00Z", "updated_at": "2026-12-01T01:12:00Z",
                    "performed_via_github_app": {"id": 42} if token_kind == "app" else None}
            write_json(self.comments, [*existing, item])
            if settings.get("lose_reply"):
                raise OSError("Fixture lost the response after accepting the exact comment")
            return reply(item, 201)
        assert method == "GET" and token_kind == "app"
        head = settings.get("head", D)
        base = settings.get("base", B)
        check = run(head, "develop", settings.get("ci", "success"))
        check["completed_at"] = "2026-12-01T01:11:00Z"
        tested = digest([base, head])[:40]
        suffix = path.removeprefix(f"/repos/{REPOSITORY}")
        files = [{"filename": "src/tool.py", "status": "modified"}]
        if suffix.startswith("/compare/"):
            comparison_base, comparison_head = suffix.removeprefix("/compare/").split("...")
            assert comparison_head == head
            return reply({"merge_base_commit": {"sha": comparison_base}, "files": files, "status": "ahead"})
        if suffix in settings.get("routes", {}):
            raw = settings["routes"][suffix]
            return (200, {}, b64decode(raw, validate=True)) if suffix.endswith("/zip") else reply(raw)
        facts = {
            "": repo,
            f"/pulls/{PR}": {"number": PR, "state": "open", "draft": False, "merged": False,
                             "head": {"sha": head, "ref": "feature/dev", "repo": repo},
                             "base": {"sha": base, "ref": settings.get("base_ref", "phase"), "repo": repo},
                             "merge_commit_sha": tested,
                             "url": f"https://api.github.com/repos/{REPOSITORY}/pulls/{PR}",
                             "html_url": f"https://github.com/{REPOSITORY}/pull/{PR}", "changed_files": 1},
            f"/pulls/{PR}/reviews": settings.get("reviews", []), f"/pulls/{PR}/comments": [],
            f"/pulls/{PR}/files": files,
            f"/commits/{head}/check-runs": {"check_runs": [{**check, "app": {"id": check["app_id"]}}]},
            f"/git/commits/{tested}": {"parents": [{"sha": base}, {"sha": head}]},
            f"/git/commits/{base}": {"tree": {"sha": "f" * 40}},
            f"/git/commits/{head}": {"tree": {"sha": "f" * 40}},
            f"/git/trees/{'f' * 40}": {"truncated": False, "tree": [{"path": "src/tool.py", "mode": "100644"}]},
        }
        assert suffix in facts, (method, suffix)
        return reply(facts[suffix])


DAEMON = """
from pathlib import Path
import sys
from adapters import github, github_auth
from controller.daemon import main

sys.path.insert(0, sys.argv[2])
from test_review_trigger_contract import ReviewHTTP

github._http = github_auth._http = ReviewHTTP(Path(sys.argv[1]))
sys.argv[1:] = sys.argv[3:]
main()
"""


def start(daemon):
    start_daemon_with_fault(daemon, DAEMON, str(daemon.workspace), str(Path(__file__).parent))


def user_config(daemon, *, actor=USER, repository=REPOSITORY, token_file="secrets/review.pat"):
    write_json(daemon.home / "github-review-trigger.json", {
        "schema_version": 1, "actor": {"id": actor["id"], "login": actor["login"]},
        "repositories": {str(REPOSITORY_ID): {"repository": repository, "token_file": token_file}},
    })


def app_config(home):
    key = generate_private_key(public_exponent=65537, key_size=2048)
    pem = home / "review-fixture.pem"
    pem.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    pem.chmod(0o600)
    write_json(home / "github-apps.json", {"schema_version": 1, "apps": {
        role: {"app_id": app, "installation_id": installation, "private_key_path": pem.name,
               "repository_ids": [REPOSITORY_ID], "permissions": {"pull_requests": "write", "checks": "read"}}
        for role, app, installation in [("develop", 42, 51), ("leader", 43, 52)]
    }})


@pytest.fixture
def review_daemon(local_delivery):
    daemon = local_delivery
    daemon.close()
    fixture = github_fixtures.GitHubFlowTests()
    fixture.setUp()
    try:
        fixture.open_pr("dev")
        assert fixture.refresh("dev")["ci"]["status"] == "PASS"
        for attempt in fixture.store.find(SCOPE, "attempt"):
            lifecycle = {"state": "RUNNING", "terminal_confirmed": False} if attempt["task_id"] == "test" else {}
            fixture.store.put(SCOPE, "attempt", attempt["attempt_id"],
                              {**attempt, **lifecycle, "invocation": {"mode": "native"}}, attempt["revision"])
        fixture.store.backup(daemon.home / "state.sqlite")
        source = fixture.store.root / "projects"
        # Preserve the fixture's original verified object bytes by content address.
        copytree(source, daemon.home / "projects", dirs_exist_ok=True)
    finally:
        fixture.doCleanups()
    with closing(Store(daemon.home)) as store:
        project = store.get(SCOPE, "project", SCOPE)
        store.put(SCOPE, "project", SCOPE, {**project, "workspace": str(daemon.workspace),
                  "state": "EXECUTING"}, project["revision"])
    app_config(daemon.home)
    secrets = daemon.home / "secrets"
    secrets.mkdir(mode=0o700)
    token = secrets / "review.pat"
    token.write_text(PAT + "\n", encoding="utf-8")
    token.chmod(0o600)
    write_json(daemon.workspace / "comments.json", [])
    write_json(daemon.workspace / "remote.json", {})
    start(daemon)
    return daemon


def trace(daemon):
    journal = daemon.workspace / "http.jsonl"
    return [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()] if journal.exists() else []


def comment_authors(daemon):
    return [kind for verb, path, kind in trace(daemon) if verb == "POST" and path.endswith("/comments")]


def pr_revision(daemon):
    with closing(Store(daemon.home)) as store:
        return store.get(SCOPE, "github_pr", "dev")["revision"]


def review(daemon, label, **payload):
    return handoff_job(daemon, "review.request", scope_id=SCOPE, request_id=label, task_id="dev",
                       expected_revision=pr_revision(daemon), **payload)


def reconcile(daemon, original, label):
    return handoff_job(daemon, "review.request.reconcile", scope_id=SCOPE, request_id=label,
                       task_id="dev", original_request_id=original)


def test_current_ci_and_private_repository_binding_gate_the_user_comment(review_daemon):
    daemon = review_daemon
    user_config(daemon)
    worker = daemon.cli("credential.issue", scope_id=SCOPE, request_id="worker-credential", role="test",
                        identity="fixture-worker", task_id="test", attempt_id="attempt-test")["result"]["token"]
    worker_payload = {"scope_id": SCOPE, "request_id": "worker-review-request", "task_id": "test", "expected_revision": 1}
    before = trace(daemon)
    with pytest.raises(DeliveryError) as denied_worker:
        asyncio.run(request("review.request", worker_payload, home=daemon.home, token=worker))
    assert denied_worker.value.code == "PERMISSION_REQUIRED" and trace(daemon) == before
    for label, remote in (("failed-ci", {"ci": "failure"}), ("head-moved", {"head": "e" * 40}),
                          ("wrong-user", {"actor": {**OTHER, "message": PAT}})):
        write_json(daemon.workspace / "remote.json", remote)
        blocked = review(daemon, label)
        assert blocked["status"] == "FAILED", blocked
        assert comment_authors(daemon) == []

    write_json(daemon.workspace / "remote.json", {})
    user_config(daemon, repository="owner/another-repo")
    denied = review(daemon, "wrong-repository")
    assert denied["status"] == "FAILED" and comment_authors(daemon) == [], denied
    user_config(daemon, token_file="secrets/missing.pat")
    missing = review(daemon, "no-private-token")
    assert missing["status"] == "FAILED" and comment_authors(daemon) == [], missing
    user_config(daemon)

    posted = review(daemon, "qualified-review")
    assert posted["status"] == "SUCCEEDED", posted
    receipt = posted["result"]["result"]
    assert (receipt["head_sha"], receipt["review_attempt"], receipt["remote_id"]) == (D, 1, 701)
    assert receipt["policy_revision"] == "rev1"
    assert receipt["trigger_actor"] == {"kind": "github_user", "id": USER["id"], "login": USER["login"]}
    assert comment_authors(daemon) == ["user"]
    comments = json.loads((daemon.workspace / "comments.json").read_text(encoding="utf-8"))
    assert comments[0]["user"] == USER and comments[0]["issue_url"] == ISSUE
    assert receipt["operation_marker"] in comments[0]["body"]

    offset = len(trace(daemon))
    recomputed = handoff_job(daemon, "pr.refresh", scope_id=SCOPE, request_id="read-pr-with-role-app",
                             expected_revision=pr_revision(daemon), task_id="dev")
    assert recomputed["status"] == "SUCCEEDED", recomputed
    assert recomputed["result"]["result"]["review"]["status"] == "BLOCKED"
    assert trace(daemon)[offset:] and not any(kind == "user" for _, _, kind in trace(daemon)[offset:])
    assert comment_authors(daemon) == ["user"]
    verify_review_secret_is_not_exported(daemon)


def verify_review_secret_is_not_exported(daemon):
    project = daemon.cli("project.status", scope_id=SCOPE)["project"]
    key = daemon.workspace / "handoff.key"
    bundle = daemon.workspace / "handoff.coco"
    generated = handoff_job(daemon, "handoff.keygen", scope_id="authority", request_id="review-backup-key", key_file=str(key))
    assert generated["status"] == "SUCCEEDED", generated
    checkpoint = daemon.cli("checkpoint.create", scope_id=SCOPE, request_id="review-backup-checkpoint",
                            expected_revision=project["revision"])
    assert checkpoint["accepted"] is True
    exported = handoff_job(daemon, "handoff.export", scope_id=SCOPE, request_id="review-backup-bundle",
                            expected_revision=project["revision"], key_file=str(key), destination=str(bundle))
    assert exported["status"] == "SUCCEEDED", exported
    header = b"CoCoProjectExport\x01"
    encrypted = bundle.read_bytes()
    clear = AESGCM(key.read_bytes()).decrypt(encrypted[len(header):len(header) + 12], encrypted[len(header) + 12:], header)
    assert PAT.encode() not in clear
    assert all(PAT.encode() not in b64decode(item["data"], validate=True) for item in json.loads(clear)["objects"].values())
    assert all(PAT.encode() not in file.read_bytes() for file in [daemon.log, *daemon.home.glob("state.sqlite*")])


def test_confirmed_app_attempt_is_not_reposted_as_user_without_explicit_attempt(review_daemon):
    daemon = review_daemon
    app_post = review(daemon, "app-attempt-one")
    assert app_post["status"] == "SUCCEEDED", app_post
    user_config(daemon)
    unchanged = review(daemon, "default-still-one")
    assert unchanged["status"] == "SUCCEEDED", unchanged
    assert unchanged["result"]["result"]["remote_id"] == app_post["result"]["result"]["remote_id"] == 701
    assert comment_authors(daemon) == ["app"]

    fallback = review(daemon, "explicit-user-attempt-two", review_attempt=2)
    assert fallback["status"] == "SUCCEEDED", fallback
    receipt = fallback["result"]["result"]
    assert (receipt["remote_id"], receipt["review_attempt"], receipt["trigger_actor"]["id"]) == (702, 2, USER["id"])
    assert review(daemon, "no-second-user-post", review_attempt=2)["result"]["result"]["remote_id"] == 702
    assert comment_authors(daemon) == ["app", "user"]


def test_unexpected_post_author_retains_unknown_without_reposting(review_daemon):
    daemon = review_daemon
    user_config(daemon)
    write_json(daemon.workspace / "remote.json", {"reply_actor": OTHER})
    posted = review(daemon, "unexpected-201-author")
    assert posted["status"] == "UNKNOWN", posted
    assert comment_authors(daemon) == ["user"]
    observed = reconcile(daemon, "unexpected-201-author", "cannot-adopt-another-author")
    assert observed["status"] != "SUCCEEDED", observed
    assert daemon.cli("job.status", scope_id=SCOPE, job_id=posted["job_id"])["status"] == "UNKNOWN"
    assert comment_authors(daemon) == ["user"]


@pytest.mark.parametrize("original_identity", ["app", "user"])
def test_unknown_request_only_reconciles_the_pinned_remote_actor_after_restart(review_daemon, original_identity):
    daemon = review_daemon
    if original_identity == "user":
        user_config(daemon)
    write_json(daemon.workspace / "remote.json", {"lose_reply": True})
    lost = review(daemon, "lost-user-receipt")
    assert lost["status"] == "UNKNOWN", lost
    assert comment_authors(daemon) == [original_identity]
    user_config(daemon)
    refused = review(daemon, "second-attempt-before-confirmation", review_attempt=2)
    assert refused["status"] == "FAILED", refused
    assert comment_authors(daemon) == [original_identity]

    other_leader = daemon.cli("credential.issue", scope_id=SCOPE, request_id="different-coordinator",
                              role="leader", identity="other-leader")["result"]["token"]
    direct = {"scope_id": SCOPE, "task_id": "dev", "original_request_id": "lost-user-receipt",
              "request_id": "reconcile-other-caller"}
    before = trace(daemon)
    with pytest.raises(DeliveryError) as denied:
        asyncio.run(request("review.request.reconcile", direct, home=daemon.home, token=other_leader))
    assert denied.value.code in {"NOT_FOUND", "PERMISSION_REQUIRED"} and trace(daemon) == before

    comments_path = daemon.workspace / "comments.json"
    actual, = json.loads(comments_path.read_text(encoding="utf-8"))
    fake = {**actual, "user": OTHER, "id": 2001, "performed_via_github_app": None}
    write_json(comments_path, [fake])
    user_config(daemon, actor=OTHER)
    write_json(daemon.workspace / "remote.json", {"head": "e" * 40, "actor": OTHER})
    daemon.close()
    start(daemon)
    missing = reconcile(daemon, "lost-user-receipt", "wrong-actor-comment")
    assert missing["status"] != "SUCCEEDED", missing
    assert daemon.cli("job.status", scope_id=SCOPE, job_id=lost["job_id"])["status"] == "UNKNOWN"
    write_json(comments_path, [actual, {**actual, "id": 2002}])
    ambiguous = reconcile(daemon, "lost-user-receipt", "ambiguous-markers")
    assert ambiguous["status"] != "SUCCEEDED", ambiguous
    assert daemon.cli("job.status", scope_id=SCOPE, job_id=lost["job_id"])["status"] == "UNKNOWN"

    write_json(comments_path, [fake, actual])
    recovered = reconcile(daemon, "lost-user-receipt", "find-exact-original-comment")
    assert recovered["status"] == "SUCCEEDED", recovered
    fact = recovered["result"]["result"]
    assert fact["head_sha"] == D and fact["remote_id"] == 701
    assert fact["original_request_id"] == "lost-user-receipt" and fact["original_caller_identity"] == "local-operator"
    assert fact["operation_marker"] in actual["body"] and fact["policy_revision"] == "rev1"
    if original_identity == "user":
        assert fact["review_attempt"] == 1 and fact["trigger_actor"]["id"] == USER["id"]
    original = daemon.cli("job.status", scope_id=SCOPE, job_id=lost["job_id"])
    assert original["status"] == "SUCCEEDED" and original["result"]["result"]["remote_id"] == 701
    checked = handoff_job(daemon, "pr.refresh", scope_id=SCOPE, request_id="refresh-new-head-after-recovery",
                          expected_revision=pr_revision(daemon), task_id="dev")
    assert checked["status"] == "SUCCEEDED", checked
    current = checked["result"]["result"]
    assert current["head_sha"] == "e" * 40 and current["review"]["status"] == "BLOCKED"
    assert comment_authors(daemon) == [original_identity]
