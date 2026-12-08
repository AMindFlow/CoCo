"""Approval of the final candidate requires review of the complete B-to-C change."""

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from adapters import github
from controller import github_runtime
from controller.ci_checkout import observe_checkout
from cli.client import request as ipc_request
from controller.errors import DeliveryError
from test_execution_contract import git
import test_github_flow_dev as fixtures
from test_handoff_contract import handoff_job
from test_review_trigger_contract import PAT, REPOSITORY, USER, user_config
from test_specs_dev import item
from test_transport_contract import LocalDelivery
from test_verification_contract import listen


SCOPE = "project"
PHASE = "phase/review"
CANDIDATE = "rc-complete-review"
SELECTION = {"workflow_run_id": 55, "run_attempt": 2, "artifact_id": 66}


@pytest.fixture
def reviewed_sources(tmp_path, monkeypatch, request):
    git(tmp_path, "init", "--initial-branch=main")
    if official := getattr(request, "param", None):
        spec = tmp_path / official / "preview.md"
        spec.parent.mkdir(parents=True)
        spec.write_text(item(1, "Keep the approved project behavior."), encoding="utf-8")
        git(tmp_path, "add", str(spec))
    git(tmp_path, "commit", "--allow-empty", "-m", "main")
    base = git(tmp_path, "rev-parse", "HEAD")
    if official:
        git(tmp_path, "switch", "-c", "feature/dev")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/tool.py").write_text("print('reviewed develop change')\n")
    git(tmp_path, "add", "src/tool.py")
    git(tmp_path, "commit", "-m", "Develop task")
    develop = git(tmp_path, "rev-parse", "HEAD")
    integrated = git(tmp_path, "commit-tree", git(tmp_path, "rev-parse", "HEAD^{tree}"),
                     "-p", base, "-p", develop, "-m", "Integrated develop task")
    git(tmp_path, "switch", "--detach", integrated)
    (tmp_path / "src/extra.py").write_text("UNREVIEWED = True\n")
    git(tmp_path, "add", "src/extra.py")
    git(tmp_path, "commit", "-m", "A change outside both task reviews")
    task_base = git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_tool.py").write_text("def test_reviewed():\n    assert True\n")
    git(tmp_path, "add", "tests/test_tool.py")
    git(tmp_path, "commit", "-m", "Reviewed test task")
    source = git(tmp_path, "rev-parse", "HEAD")

    for name, value in (("B", base), ("D", develop), ("M", integrated), ("T", source)):
        monkeypatch.setattr(fixtures, name, value)
    return tmp_path, task_base


@contextmanager
def candidate_case(monkeypatch, reviewed_sources):
    workspace, task_base = reviewed_sources
    case = fixtures.GitHubFlowTests()
    case.phase = PHASE
    case.setUp()
    try:
        remote = case.github
        create = remote.create_pull_request
        review_facts = remote.review_facts

        def task_pr(*args, **kwargs):
            result = create(*args, **kwargs)
            if result and result["number"] == 2:
                remote.pulls[2]["base_sha"] = task_base
            return result

        monkeypatch.setattr(remote, "create_pull_request", task_pr)
        monkeypatch.setattr(remote, "review_facts",
                            lambda role, number: {**review_facts(role, number), "base_sha": remote.pulls[number]["base_sha"]})
        build = case.ready_for_candidate()
        def trace(action, **fields):
            remote.calls.append((action, fields))

        monkeypatch.setattr(remote, "observe", trace)
        monkeypatch.setattr(remote, "commit_tree", lambda role, sha: git(workspace, "rev-parse", f"{sha}^{{tree}}"))
        project = case.store.get(SCOPE, "project", SCOPE)
        case.store.put(SCOPE, "project", SCOPE, {**project, "workspace": str(workspace),
                       "state": "EXECUTING", "control_revision": 0}, project["revision"])
        observation = {"requirement_id": "AC-WORK", "observation": "Implementation and separate tests integrated.",
                       "evidence_refs": [case.store.get(SCOPE, "github_pr", "test")["evidence_ref"]]}
        report = {"schema_version": 1, "candidate_id": CANDIDATE, "version": "1.0.0",
                  "summary": "Candidate includes independently integrated implementation and test.",
                  "source_commit": fixtures.T, "main_base_sha": fixtures.B,
                  "requirements": [observation], "verification": [observation], "open_items": [],
                  "manual_acceptance": [{"requirement_id": "AC-WORK", "steps": ["Open app"],
                                         "expected": "Window opens"}],
                  "artifact_files": [{"artifact_ref": build["artifact_ref"], "file_name": "app.dmg",
                                      "platform": "macos-arm64"}],
                  "build_input_file": {"artifact_ref": build["artifact_ref"], "file_name": "inputs.json"}}
        yield case, report, LocalDelivery(case.store.root, workspace, None)
    finally:
        case.doCleanups()


def install_adapter(monkeypatch, remote):
    class Provider:
        def __init__(self, path):
            pass

        def identities(self, repository_id, *, permissions_by_role=None):
            assert repository_id == 90
            return {"leader": {}, "integrate": {}}

    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: remote)


async def cli(client, command, **payload):
    return await asyncio.to_thread(client.cli, command, scope_id=SCOPE, **payload)


async def job(client, command, **payload):
    return await asyncio.to_thread(handoff_job, client, command, scope_id=SCOPE, **payload)


async def submit_report(client, report, project_revision):
    obj = await cli(client, "object.put", request_id="authored-candidate-report", content=json.dumps(report))
    result = await job(client, "report.submit", request_id="submit-candidate-report", report_id="report",
                       report_ref=obj["result"]["object_ref"], expected_revision=project_revision)
    assert result["status"] == "SUCCEEDED", result


def test_a_task_review_at_c_does_not_cover_new_changes_outside_its_comparison(monkeypatch, reviewed_sources):
    workspace, task_base = reviewed_sources
    with candidate_case(monkeypatch, reviewed_sources) as (case, report, client):
        install_adapter(monkeypatch, case.github)
        reviewed = case.store.get(SCOPE, "github_pr", "test")
        assert reviewed["head_sha"] == fixtures.T and reviewed["base_sha"] == task_base
        assert reviewed["review"]["status"] == "PASS" and reviewed["actual_merged"]
        assert git(workspace, "diff", "--name-only", task_base, fixtures.T) == "tests/test_tool.py"
        assert "src/extra.py" in git(workspace, "diff", "--name-only", fixtures.B, fixtures.T).splitlines()

        async def exercise():
            async with asyncio.timeout(15), listen(client.home):
                project = (await cli(client, "project.status"))["project"]
                await submit_report(client, report, project["revision"])
                rejected = await job(client, "candidate.freeze", request_id="without-complete-review",
                                     report_id="report", expected_revision=project["revision"], checkout_evidence=SELECTION)
                assert rejected["status"] == "FAILED", rejected
                assert rejected["error"]["code"] == "REVIEW_UNCONFIRMED"
                assert case.store.find(SCOPE, "candidate") == []

        asyncio.run(exercise())


REVIEW_PR = 3
INTEGRATE_APP = 44
INTEGRATE = {"id": 744, "login": "fixture-integrate[bot]", "type": "Bot"}
REPO = {"id": 90, "owner": {"login": "owner"}, "name": "repo", "full_name": REPOSITORY}
REST_REPO = f"https://api.github.com/repos/{REPOSITORY}"
PULL_URL = f"https://github.com/{REPOSITORY}/pull/{REVIEW_PR}"
ISSUE_URL = f"{REST_REPO}/issues/{REVIEW_PR}"


def captured_summary():
    path = Path(__file__).parent / "fixtures" / "codex-review-summary.json"
    summary = json.loads(path.read_text(encoding="utf-8"))
    return {**summary, "issue_url": ISSUE_URL, "html_url": f"{PULL_URL}#issuecomment-{summary['id']}",
            "body": summary["body"].replace("9d99ee9cc3aff7b8590d625bb7e1d4a486518548", fixtures.T)}


def install_policy(case, summary):
    project = case.store.get(SCOPE, "project", SCOPE)
    policy = project["policy"]["github"]
    policy.update(review_actor=summary["user"]["login"], promotion_checks=["promotion"],
                  review_evidence={"format": "codex-review-state:v1", "user_id": summary["user"]["id"],
                                   "app_id": summary["performed_via_github_app"]["id"]})
    # These task reviews were independently accepted before the final-candidate check.
    for task_id in ("dev", "test"):
        pr = case.store.get(SCOPE, "github_pr", task_id)
        pr["review"]["actor"] = policy["review_actor"]
        case.store.put(SCOPE, "github_pr", task_id, pr, pr["revision"])
    return case.store.put(SCOPE, "project", SCOPE, project, project["revision"])


class CandidateHTTP:
    """GitHub wire fixture. PRs and comments survive Controller restarts."""

    def __init__(self, case):
        self.fixture = case.github
        self.phase = case.phase
        self.summary = captured_summary()
        self.pull = None
        self.comments = []
        self.pages = {}
        self.calls = []
        self.pull_posts = []
        self.comment_posts = []
        self.lose = set()
        self.actor = USER
        self.allow_force = False
        self.test_merge = "f" * 40

    def __call__(self, method, url, headers, data):
        route = urlsplit(url)
        assert route.scheme == "https" and route.netloc == "api.github.com"
        self.calls.append((method, unquote(route.path), parse_qs(route.query)))
        caller = headers["Authorization"].removeprefix("Bearer ")
        body = json.loads(data) if data else None
        path = unquote(route.path)

        def respond(result, status=200):
            return status, {}, json.dumps(result).encode()

        if path == "/user":
            assert method == "GET" and caller == PAT
            return respond(self.actor)
        if path == "/graphql":
            assert method == "POST" and caller == "integrate" and "query QueueProtection" in body["query"]
            ref = body["variables"]["ref"].removeprefix("refs/heads/")
            assert ref in ("main", self.phase)
            return respond({"data": {"repository": {"ref": {"name": ref, "prefix": "refs/heads/",
                "branchProtectionRule": {"isAdminEnforced": True, "allowsDeletions": False,
                    "allowsForcePushes": self.allow_force, "requiresLinearHistory": False,
                    "requiresStatusChecks": True, "requiredStatusChecks": [
                        {"context": "promotion", "app": {"databaseId": 4}},
                    ]}}}}})
        if path == "/repositories/90" or path == f"/repos/{REPOSITORY}":
            return respond(REPO)

        assert path.startswith(f"/repos/{REPOSITORY}/")
        suffix = path.removeprefix(f"/repos/{REPOSITORY}")
        if suffix == "/pulls":
            return self.pulls(method, route, caller, body, respond)
        if suffix == f"/issues/{REVIEW_PR}/comments":
            if method == "GET":
                return respond([*self.comments, *([self.summary] if self.summary is not None else [])])
            assert method == "POST" and caller == PAT
            assert body["body"].startswith("@codex review\n")
            self.comment_posts.append(body["body"])
            item = {"id": 805, "body": body["body"], "issue_url": ISSUE_URL, "html_url": PULL_URL + "#issuecomment-805",
                    "user": self.actor, "performed_via_github_app": None,
                    "created_at": "2026-12-01T13:18:00Z", "updated_at": "2026-12-01T13:18:00Z"}
            self.comments.append(item)
            if "comment" in self.lose:
                self.lose.remove("comment")
                raise OSError("Fixture lost the response after recording the comment")
            return respond(item, 201)

        assert method == "GET" and caller in {"leader", "integrate"}, (method, path)
        if suffix == f"/issues/{REVIEW_PR}/timeline":
            page = int(parse_qs(route.query)["page"][0])
            return respond(self.pages.get(page, []))
        if suffix in (f"/pulls/{REVIEW_PR}/reviews", f"/pulls/{REVIEW_PR}/comments"):
            return respond([])
        if suffix == f"/pulls/{REVIEW_PR}":
            return respond(self.pull, 200 if self.pull is not None else 404)
        if suffix.startswith("/branches/"):
            ref = suffix.removeprefix("/branches/")
            if ref in self.fixture.branch_heads:
                return respond({"name": ref, "commit": {"sha": self.fixture.branch_heads[ref]}, "protected": True})
        if suffix.startswith("/git/ref/heads/"):
            ref = suffix.removeprefix("/git/ref/heads/")
            return respond({"ref": f"refs/heads/{ref}",
                            "object": {"sha": self.fixture.branch_heads[ref], "type": "commit"}})
        if suffix.startswith("/rules/branches/"):
            return respond([{"type": "non_fast_forward"}, {"type": "deletion"}])
        if suffix.startswith("/compare/"):
            base, head = suffix.removeprefix("/compare/").split("...")
            reachable = self.fixture.is_ancestor("integrate", base, head)
            return respond({"status": "identical" if base == head else "ahead" if reachable else "diverged",
                            "merge_base_commit": {"sha": base}, "files": [{"filename": "src/extra.py", "status": "added"}]})
        if suffix.startswith("/git/commits/"):
            sha = suffix.removeprefix("/git/commits/")
            tree_sha = fixtures.T if sha == self.test_merge else sha
            return respond({"sha": sha, "tree": {"sha": self.fixture.commit_tree("integrate", tree_sha)},
                            "parents": [{"sha": fixtures.B}, {"sha": fixtures.T}] if sha == self.test_merge else []})
        if suffix == f"/commits/{self.test_merge}/check-runs":
            check = fixtures.run(self.test_merge, "promotion")
            return respond({"check_runs": [{**check, "app": {"id": check["app_id"]}}]})
        build = fixtures.BUILD_RUN_ID, fixtures.BUILD_RUN_ATTEMPT
        attempt = f"/actions/runs/{build[0]}/attempts/{build[1]}"
        if suffix == attempt:
            return respond(self.fixture.workflow_attempt(caller, *build))
        if suffix == f"{attempt}/jobs":
            return respond({"jobs": self.fixture.workflow_attempt_jobs(caller, *build)})
        raise AssertionError(f"Unexpected GitHub fixture request: {method} {suffix}")

    def pulls(self, method, route, caller, body, respond):
        if method == "GET":
            assert parse_qs(route.query)["base"] == ["main"]
            return respond([self.pull] if self.pull is not None else [])
        assert method == "POST" and caller == "integrate"
        assert (body["base"], body["head"], body["draft"]) == ("main", self.phase, False)
        self.pull_posts.append(body)
        assert self.pull is None, "Submitted a second pull request POST"
        self.pull = {"id": 9003, "number": REVIEW_PR, "node_id": "PR_candidate_review_9003",
                     "title": body["title"], "body": body["body"], "headline": body["title"],
                     "state": "open", "draft": False, "merged": False,
                     "head": {"sha": fixtures.T, "ref": self.phase, "repo": REPO, "label": f"owner:{self.phase}"},
                     "base": {"sha": fixtures.B, "ref": "main", "repo": REPO},
                     "merge_commit_sha": self.test_merge, "changed_files": 3,
                     "html_url": PULL_URL, "url": f"{REST_REPO}/pulls/{REVIEW_PR}",
                     "user": INTEGRATE, "performed_via_github_app": {"id": INTEGRATE_APP},
                     "created_at": "2026-12-01T13:00:00Z", "updated_at": "2026-12-01T13:00:00Z"}
        if "pull" in self.lose:
            self.lose.remove("pull")
            raise OSError("Fixture lost the response after opening the pull request")
        return respond(self.pull, 201)


def configure_review_client(monkeypatch, case, client, *, exact_checkout=False, actions=None):
    wire = CandidateHTTP(case)
    install_policy(case, wire.summary)
    user_config(client)
    token = client.home / "secrets" / "review.pat"
    token.parent.mkdir(mode=0o700, exist_ok=True)
    token.write_text(PAT + "\n", encoding="utf-8")
    token.chmod(0o600)
    action = actions
    if exact_checkout:
        from test_candidate_checkout_contract import PhaseActions
        integration = next(check for check in case.github.by_commit[fixtures.T] if check["name"] == "integration")
        action = PhaseActions(integration)
        action.ref = wire.phase
        action.report["jobs"][str(integration["id"])]["checked_out_sha"] = fixtures.T

    class CandidateAdapter(github.GitHubAdapter):
        def checkout_evidence(self, role, binding, identity):
            if action is None:
                return case.github.checkout_evidence(role, binding, identity)
            return observe_checkout(action, role, binding, identity)

        def check_runs(self, role, sha):
            if sha == wire.test_merge:
                return super().check_runs(role, sha)
            return case.github.check_runs(role, sha)

    identities = {role: {"app_id": app_id, "installation_id": app_id + 10,
                         "actor_login": INTEGRATE["login"] if role == "integrate" else "fixture-leader[bot]",
                         "token_ref": role} for role, app_id in (("leader", 43), ("integrate", INTEGRATE_APP))}

    class Provider:
        def __init__(self, path):
            assert path == client.home / "github-apps.json"

        def identities(self, repo_id, *, permissions_by_role=None):
            assert repo_id == 90
            return identities

        def __call__(self, token_ref):
            return token_ref

    def serial_protection(path, target, identity):
        assert target == "main" and identity["app_id"] == INTEGRATE_APP
        if path.endswith("/required_status_checks"):
            return {"strict": True, "checks": [{"context": "promotion", "app_id": 4}]}
        return {"enforce_admins": {"enabled": True}, "allow_deletions": {"enabled": False},
                "allow_force_pushes": {"enabled": wire.allow_force}, "required_linear_history": {"enabled": False},
                "restrictions": {"apps": [{"id": INTEGRATE_APP}], "users": [], "teams": []}}

    adapter = CandidateAdapter("owner", "repo", identities=identities, token_provider=Provider(
        client.home / "github-apps.json"), transport=wire, protection_reader=serial_protection)
    monkeypatch.setattr(github, "_http", wire)
    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: adapter)
    return wire, adapter, action


def open_args(project_revision, candidate_id=CANDIDATE, **fields):
    return {"run_id": "initial", "request_id": "review-open", "candidate_id": candidate_id,
            "expected_revision": project_revision, "main_base_sha": fixtures.B, "source_commit": fixtures.T, **fields}


def request_args(review_revision, candidate_id=CANDIDATE, **fields):
    return {"run_id": "initial", "request_id": "review-request", "candidate_id": candidate_id,
            "expected_revision": review_revision, "checkout_evidence": SELECTION, **fields}


async def succeeded(client, command, **payload):
    record = await job(client, command, **payload)
    assert record["status"] == "SUCCEEDED", record
    return record["result"]["result"]


async def denied(client, command, **payload):
    reply = await asyncio.to_thread(client.cli_process, command, {"scope_id": SCOPE, **payload})
    if reply.returncode != 0:
        return json.loads(reply.stderr)["error"]
    accepted = json.loads(reply.stdout)
    record = await asyncio.to_thread(await_job, client, accepted["job_id"])
    assert record["status"] == "FAILED", record
    return record["error"]


def await_job(client, job_id):
    end = monotonic() + 10
    while True:
        record = client.cli("job.status", scope_id=SCOPE, job_id=job_id)
        if record["status"] != "RUNNING":
            return record
        assert monotonic() < end
        sleep(0.025)


async def revision(client):
    return (await cli(client, "project.status"))["project"]["revision"]


def freeze_args(project_revision, request_id="freeze-with-complete-review"):
    return {"report_id": "report", "expected_revision": project_revision, "request_id": request_id,
            "checkout_evidence": SELECTION}


def timeline_event(event, id):
    return {"event": event, "id": id, "created_at": "2026-12-01T13:05:00Z"}


def test_complete_review_binds_real_final_checkout_and_preserves_promotion_authority(monkeypatch, reviewed_sources):
    with candidate_case(monkeypatch, reviewed_sources) as (case, report, client):
        wire, _, actions = configure_review_client(monkeypatch, case, client, exact_checkout=True)

        async def exercise():
            async with asyncio.timeout(25), listen(client.home):
                current = await revision(client)
                await submit_report(client, report, current)
                assert case.store.find(SCOPE, "candidate") == []
                opened = await succeeded(client, "candidate.review.open", **open_args(current))
                assert opened["number"] == REVIEW_PR and opened["remote_id"] == 9003
                assert case.store.find(SCOPE, "candidate") == []
                assert case.store.find(SCOPE, "promotion_pull") == []

                args = request_args(opened["revision"])
                actions.event = "pull_request"
                await denied(client, "candidate.review.request", **(args | {"request_id": "test-merge-is-not-candidate-ci"}))
                assert wire.comment_posts == []
                actions.event = "push"
                binding_job, = actions.report["jobs"].values()
                binding_job["checked_out_sha"] = wire.test_merge
                await denied(client, "candidate.review.request", **(args | {"request_id": "actual-checkout-is-not-c"}))
                binding_job["checked_out_sha"] = fixtures.T
                workflow_attempt = actions.workflow_attempt
                actions.workflow_attempt = lambda *args: {**workflow_attempt(*args), "repository": {"id": 91}}
                await denied(client, "candidate.review.request", **(args | {"request_id": "other-repository-ci"}))
                actions.workflow_attempt = workflow_attempt
                assert wire.comment_posts == []
                wire.pages = {1: [timeline_event("labeled", id) for id in range(100)],
                              2: [timeline_event("commented", 100)]}
                await succeeded(client, "candidate.review.request", **args)
                assert len(wire.comment_posts) == 1
                # The captured Codex completion carries no trigger backlink.
                assert "805" not in wire.summary["body"].replace(fixtures.T, "")
                candidate = await succeeded(client, "candidate.freeze", **freeze_args(current))
                assert candidate["candidate_id"] == CANDIDATE
                assert (candidate["main_base_sha"], candidate["source_commit"]) == (fixtures.B, fixtures.T)
                assert case.store.find(SCOPE, "promotion_pull") == []
                payload = {"candidate_id": CANDIDATE, "expected_revision":
                           case.store.get(SCOPE, "candidate", CANDIDATE)["revision"]}
                await denied(client, "promotion.open", request_id="without-user-acceptance", **payload)
                assert len(wire.pull_posts) == 1 and case.store.find(SCOPE, "promotion_pull") == []

                accepted = await cli(client, "candidate.accept", request_id="candidate-approved", **payload,
                                     expected_candidate_digest=candidate["candidate_digest"],
                                     artifact_digests={item["file_name"]: item["sha256"] for item in candidate["artifacts"]},
                                     spec_revision=candidate["baseline_refs"]["specs"],
                                     raw_message="Approve these exact inspected files and authorize release.")
                assert accepted["accepted"] is True
                payload["expected_revision"] = case.store.get(SCOPE, "candidate", CANDIDATE)["revision"]
                wire.allow_force = True
                await denied(client, "promotion.open", request_id="without-protected-main", **payload)
                assert len(wire.pull_posts) == 1 and case.store.find(SCOPE, "promotion_pull") == []
                wire.allow_force = False
                adopted = await succeeded(client, "promotion.open", request_id="adopt-already-reviewed-pull", **payload)
                assert adopted["number"] == REVIEW_PR
                assert len(wire.pull_posts) == 1
                assert case.store.get(SCOPE, "promotion_pull", CANDIDATE)["number"] == REVIEW_PR

        asyncio.run(exercise())


def test_current_candidate_scope_rejects_drift_and_untrusted_review(monkeypatch, reviewed_sources):
    with candidate_case(monkeypatch, reviewed_sources) as (case, report, client):
        wire, _, _ = configure_review_client(monkeypatch, case, client)

        async def exercise():
            async with asyncio.timeout(25), listen(client.home):
                current = await revision(client)
                await submit_report(client, report, current)
                await denied(client, "candidate.review.open", **open_args(current - 1, request_id="stale-project"))
                await denied(client, "candidate.review.open", **open_args(current, request_id="old-run", run_id="obsolete"))
                wire.allow_force = True
                await denied(client, "candidate.review.open", **open_args(current, request_id="unprotected-comparison"))
                assert wire.pull_posts == []
                wire.allow_force = False
                opened = await succeeded(client, "candidate.review.open", **open_args(current))
                args = request_args(opened["revision"])
                await denied(client, "candidate.review.request", **(args | {
                    "request_id": "stale-review", "expected_revision": opened["revision"] + 1,
                }))
                attempt = case.store.get(SCOPE, "attempt", "attempt-test")
                active = case.store.put(SCOPE, "attempt", "attempt-test",
                                        {**attempt, "state": "RUNNING", "invocation": {"mode": "native"}}, attempt["revision"])
                worker = await cli(client, "credential.issue", request_id="candidate-worker-role",
                                     role="test", task_id="test", attempt_id="attempt-test", identity="candidate-test-worker")
                with pytest.raises(DeliveryError) as rejected:
                    await ipc_request("candidate.review.request", {"scope_id": SCOPE, **args}, home=client.home,
                                      token=worker["result"]["token"])
                assert rejected.value.code == "PERMISSION_REQUIRED"
                case.store.put(SCOPE, "attempt", "attempt-test", attempt, active["revision"])

                for ref, target in (("main", fixtures.D), (PHASE, fixtures.D)):
                    old = wire.fixture.branch_heads[ref]
                    wire.fixture.branch_heads[ref] = target
                    await denied(client, "candidate.review.request", **(args | {"request_id": f"moved-{ref}"}))
                    wire.fixture.branch_heads[ref] = old
                approved_actor = wire.actor
                wire.actor = {**approved_actor, "id": approved_actor["id"] + 1}
                await denied(client, "candidate.review.request", **(args | {"request_id": "unrelated-user"}))
                assert wire.comment_posts == []
                wire.actor = approved_actor
                await succeeded(client, "candidate.review.request", **args)

                timeline_first = [timeline_event("labeled", id) for id in range(100)]
                for kind in ("base_ref_changed", "automatic_base_change_succeeded", "base_ref_force_pushed",
                             "base_ref_deleted", "head_ref_force_pushed", "head_ref_deleted", "head_ref_restored"):
                    first_call = len(wire.calls)
                    wire.pages = {1: timeline_first, 2: [timeline_event(kind, 100)]}
                    await denied(client, "candidate.freeze", **freeze_args(current, kind))
                    assert any(path.endswith("/timeline") and query.get("page") == ["2"]
                               for _, path, query in wire.calls[first_call:])
                wire.pages = {}
                summary = wire.summary
                for label, change in (("other-repo", {"issue_url": ISSUE_URL.replace(REPOSITORY, "owner/elsewhere")}),
                                      ("other-pr", {"issue_url": ISSUE_URL.rsplit("/", 1)[0] + "/1"}),
                                      ("wrong-author", {"user": {**summary["user"], "id": 999}}),
                                      ("wrong-app", {"performed_via_github_app": {"id": 999}})):
                    wire.summary = {**summary, **change}
                    await denied(client, "candidate.freeze", **freeze_args(current, label))
                wire.summary = summary
                project = case.store.get(SCOPE, "project", SCOPE)
                project["policy"]["github"]["review_policy_revision"] = "rev2"
                case.store.put(SCOPE, "project", SCOPE, project, project["revision"])
                await denied(client, "candidate.freeze", **freeze_args(await revision(client), "different-review-policy"))
                assert case.store.find(SCOPE, "candidate") == []
                assert len(wire.comment_posts) == len(wire.pull_posts) == 1

        asyncio.run(exercise())


def test_review_pull_and_comment_reconcile_after_lost_responses_without_reposting(monkeypatch, reviewed_sources):
    with candidate_case(monkeypatch, reviewed_sources) as (case, _, client):
        wire, _, _ = configure_review_client(monkeypatch, case, client)
        wire.lose = {"pull", "comment"}

        async def exercise():
            async with asyncio.timeout(25):
                async with listen(client.home):
                    args = open_args(await revision(client))
                    uncertain = await job(client, "candidate.review.open", **args)
                    assert uncertain["status"] == "UNKNOWN", uncertain
                    assert len(wire.pull_posts) == 1
                async with listen(client.home):
                    replay = await cli(client, "candidate.review.open", **args)
                    assert replay["job_id"] == uncertain["job_id"]
                    leader = await cli(client, "credential.issue", request_id="unrelated-leader",
                                       role="leader", identity="another-leader")
                    reconcile = {"run_id": "initial", "candidate_id": CANDIDATE, "request_id": "reconcile-open",
                                 "original_request_id": args["request_id"]}
                    try:
                        other = await ipc_request("candidate.review.open.reconcile", {"scope_id": SCOPE, **reconcile},
                                                  home=client.home, token=leader["result"]["token"])
                    except DeliveryError as denied_caller:
                        assert denied_caller.code in {"NOT_FOUND", "PERMISSION_REQUIRED"}
                    else:
                        other_job = await asyncio.to_thread(await_job, client, other["job_id"])
                        assert other_job["status"] == "FAILED"
                    assert case.store.find(SCOPE, "candidate_review") == []
                    opened = await succeeded(client, "candidate.review.open.reconcile", **reconcile)
                    assert opened["number"] == REVIEW_PR and len(wire.pull_posts) == 1
                    old = await cli(client, "job.status", job_id=uncertain["job_id"])
                    assert old["status"] == "SUCCEEDED"
                    args = request_args(opened["revision"])
                    pending = await job(client, "candidate.review.request", **args)
                    assert pending["status"] == "UNKNOWN", pending
                    assert len(wire.comment_posts) == 1
                async with listen(client.home):
                    replay = await cli(client, "candidate.review.request", **args)
                    assert replay["job_id"] == pending["job_id"]
                    await succeeded(client, "candidate.review.request.reconcile",
                                    run_id="initial", candidate_id=CANDIDATE, request_id="reconcile-request",
                                    original_request_id=args["request_id"])
                    old = await cli(client, "job.status", job_id=pending["job_id"])
                    assert old["status"] == "SUCCEEDED"
                    assert len(wire.comment_posts) == len(wire.pull_posts) == 1

        asyncio.run(exercise())


async def prepare_complete_review(client, project_revision, candidate_id, checkout_evidence):
    opened = await succeeded(client, "candidate.review.open", **open_args(project_revision, candidate_id))
    await succeeded(client, "candidate.review.request",
                    **request_args(opened["revision"], candidate_id, checkout_evidence=checkout_evidence))


@pytest.mark.parametrize("observe_build_job", [True, False], ids=["independent-build-job", "build-jobs-unavailable"])
def test_freeze_requires_installation_job_evidence_for_the_bound_build_attempt(monkeypatch, reviewed_sources, observe_build_job):
    with candidate_case(monkeypatch, reviewed_sources) as (case, report, client):
        _, adapter, integration = configure_review_client(monkeypatch, case, client, exact_checkout=True)
        attempt = fixtures.BUILD_RUN_ID, fixtures.BUILD_RUN_ATTEMPT
        if not observe_build_job:
            monkeypatch.setattr(case.github, "workflow_attempt_jobs", lambda role, run_id, run_attempt: [])
        jobs = adapter.workflow_attempt_jobs("leader", *attempt)
        check_id = str(fixtures.run(fixtures.T, "launch-macos")["id"])
        assert check_id not in integration.report["jobs"]
        assert integration.run_id != attempt[0]
        if observe_build_job:
            [installation] = jobs
            assert installation["check_run_url"].endswith(f"/check-runs/{check_id}")
        else:
            assert jobs == []

        async def exercise():
            async with asyncio.timeout(25), listen(client.home):
                current = await revision(client)
                await submit_report(client, report, current)
                await prepare_complete_review(client, current, CANDIDATE, SELECTION)
                args = freeze_args(current)
                if not observe_build_job:
                    error = await denied(client, "candidate.freeze", **args)
                    assert error["code"] == "CANDIDATE_ARTIFACTS_INCOMPLETE"
                    assert case.store.find(SCOPE, "candidate") == []
                    return
                frozen = await succeeded(client, "candidate.freeze", **args)
                assert (frozen["build"]["workflow_run_id"], frozen["build"]["run_attempt"]) == attempt
                [artifact] = frozen["artifacts"]
                assert artifact["installation_evidence_ref"] == check_id

        asyncio.run(exercise())


def prepare_review_fixture(case, candidate_id, checkout_evidence):
    # Direct-domain tests still obtain their final-review record through the public commands.
    client = LocalDelivery(case.store.root, case.store.root, None)
    with pytest.MonkeyPatch.context() as patch:
        _, adapter, _ = configure_review_client(patch, case, client)

        async def exercise():
            async with asyncio.timeout(10), listen(client.home):
                await prepare_complete_review(client, await revision(client), candidate_id, checkout_evidence)

        asyncio.run(exercise())
        case.flow.adapter = adapter


@pytest.mark.parametrize("same_commit", [True, False], ids=["same-commit", "same-tree"])
def test_empty_candidate_difference_needs_no_review_but_still_needs_final_ci(monkeypatch, reviewed_sources, same_commit):
    workspace, _ = reviewed_sources
    tree = git(workspace, "rev-parse", f"{fixtures.T}^{{tree}}")
    base = git(workspace, "commit-tree", tree, "-p", fixtures.B, "-m", "Main already has the final tree")
    source = base if same_commit else git(workspace, "commit-tree", tree, "-p", base, "-m", "Unchanged phase tree")
    monkeypatch.setattr(fixtures, "B", base)
    monkeypatch.setattr(fixtures, "T", source)
    with candidate_case(monkeypatch, (workspace, base)) as (case, report, client):
        install_adapter(monkeypatch, case.github)

        async def exercise():
            async with asyncio.timeout(12), listen(client.home):
                current = await revision(client)
                await submit_report(client, report, current)
                args = freeze_args(current)
                without_checkout = {key: value for key, value in args.items() if key != "checkout_evidence"}
                error = await denied(client, "candidate.freeze", **(without_checkout | {"request_id": "empty-still-needs-ci"}))
                assert error["code"] == "CI_CHECKOUT_UNVERIFIED"
                frozen = await succeeded(client, "candidate.freeze", **args)
                assert frozen["source_tree"] == tree
                assert frozen["main_base_sha"] == base and frozen["source_commit"] == source
                assert case.store.find(SCOPE, "candidate_review") == []
                ref = frozen["candidate_review_ref"]
                assert {ref, frozen["integration_checkout_ref"]} <= set(frozen["evidence_refs"])
                fact = json.loads((await cli(client, "object.get", object_ref=ref))["content"])
                assert (fact["status"], fact["base_sha"], fact["head_sha"]) == ("NOT_REQUIRED", base, source)
                assert (fact["base_tree"], fact["head_tree"]) == (tree, tree)
                assert frozen["build"]["head_sha"] == source
                assert [item["file_name"] for item in frozen["artifacts"]] == ["app.dmg"]

        asyncio.run(exercise())


def test_candidate_freeze_can_use_a_later_successful_run_for_the_same_reviewed_source(monkeypatch, reviewed_sources):
    from test_candidate_checkout_contract import PhaseActions

    with candidate_case(monkeypatch, reviewed_sources) as (case, report, client):
        wire, adapter, first = configure_review_client(monkeypatch, case, client, exact_checkout=True)
        rerun = {"workflow_run_id": 155, "run_attempt": 1, "artifact_id": 166}
        check_runs = case.github.by_commit[fixtures.T]
        first_check = next(check for check in check_runs if check["name"] == "integration")
        next_check = {**first_check, "id": first_check["id"] + 100}
        second = PhaseActions(next_check, selection=rerun)
        second.ref = wire.phase
        second.report["jobs"][str(next_check["id"])]["checked_out_sha"] = fixtures.T
        actions = {SELECTION["workflow_run_id"]: first}

        def checkout(role, binding, identity):
            return observe_checkout(actions[identity["workflow_run_id"]], role, binding, identity)

        monkeypatch.setattr(adapter, "checkout_evidence", checkout)

        async def read_fact(ref):
            return json.loads((await cli(client, "object.get", object_ref=ref))["content"])

        async def exercise():
            async with asyncio.timeout(16), listen(client.home):
                current = await revision(client)
                await submit_report(client, report, current)
                opened = await succeeded(client, "candidate.review.open", **open_args(current))
                sent = await succeeded(client, "candidate.review.request", **request_args(opened["revision"]))
                original_ref = sent["integration_ref"]
                (posted,) = wire.comments
                assert len(wire.comment_posts) == 1

                # A later successful workflow on the same commit becomes the latest required check.
                actions[rerun["workflow_run_id"]] = second
                check_runs[check_runs.index(first_check)] = next_check
                arguments = freeze_args(current) | {"checkout_evidence": rerun}
                checked_out = second.report["jobs"][str(next_check["id"])]
                checked_out["checked_out_sha"] = fixtures.D
                wrong_c = await denied(client, "candidate.freeze",
                                       **(arguments | {"request_id": "rerun-checked-out-another-commit"}))
                assert wrong_c["code"] == "CI_CHECKOUT_UNVERIFIED"
                checked_out["checked_out_sha"] = fixtures.T
                wire.fixture.branch_heads["main"] = fixtures.D
                wrong_b = await denied(client, "candidate.freeze", **(arguments | {"request_id": "rerun-main-moved"}))
                assert wrong_b["code"] == "CANDIDATE_SOURCE_STALE"
                wire.fixture.branch_heads["main"] = fixtures.B
                frozen = await succeeded(client, "candidate.freeze", **arguments)
                assert (frozen["main_base_sha"], frozen["source_commit"]) == (fixtures.B, fixtures.T)
                review = await read_fact(frozen["candidate_review_ref"])
                assert review["request"]["remote_id"] == posted["id"]
                requested_ref = review["request"]["integration_ref"]
                final_ref = frozen["integration_checkout_ref"]
                assert requested_ref == original_ref and requested_ref != final_ref
                assert {requested_ref, final_ref} <= set(frozen["evidence_refs"])
                for ref, selection in ((requested_ref, SELECTION), (final_ref, rerun)):
                    evidence = await read_fact(ref)
                    assert evidence["status"] == "PASS" and evidence["tested_sha"] == fixtures.T
                    checkout_proof = evidence["checkout_evidence"]
                    assert checkout_proof["binding"]["base_sha"] == fixtures.B
                    assert {key: checkout_proof[key] for key in selection} == selection
                assert len(wire.comment_posts) == 1

        asyncio.run(exercise())
