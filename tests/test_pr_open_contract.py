"""PR creation through the real daemon preserves action settlement and caller scope."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
from shutil import copytree
import time
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from cli.client import request
from controller.errors import DeliveryError
from controller.specs import validate_profile
from controller.storage import Store
from test_execution_contract import start_daemon_with_fault
from test_github_flow_dev import B, D, T
import test_github_flow_dev as github_fixtures
from test_review_result_contract import adopt_policy, pause_for_policy
from test_review_trigger_contract import APP, DAEMON, REPOSITORY, SCOPE, ReviewHTTP, app_config, trace, write_json
from test_transport_contract import local_delivery


class PROpenHTTP(ReviewHTTP):
    def __call__(self, method, url, headers, data):
        route = urlsplit(url)
        root = f"/repos/{REPOSITORY}"
        suffix = unquote(route.path.removeprefix(root))
        observed = (suffix == "/pulls" or suffix.startswith(("/branches/", "/compare/", "/git/")))
        if not route.path.startswith(root) or not observed:
            return super().__call__(method, url, headers, data)
        assert route.netloc == "api.github.com" and headers["Authorization"] == f"Bearer {APP}"
        with (self.folder / "http.jsonl").open("a", encoding="utf-8") as journal:
            journal.write(json.dumps([method, route.path, "app"]) + "\n")

        def reply(payload, status=200):
            return status, {}, json.dumps(payload).encode()

        remote = self.folder / "pulls.json"
        pulls = json.loads(remote.read_text(encoding="utf-8"))
        if method == "POST":
            assert suffix == "/pulls"
            body = json.loads(data)
            head = body["head"]
            assert head in {"feature/dev", "feature/test"} and body["base"] == "phase"
            number = 1 + len(pulls)
            repo = {"id": 90, "full_name": REPOSITORY}
            value = {"id": 700 + number, "number": number, "head_ref": head, "base_ref": body["base"],
                     "body": body["body"], "state": "open", "html_url": f"https://github.com/{REPOSITORY}/pull/{number}",
                     "head": {"sha": D if head == "feature/dev" else T, "ref": head, "repo": repo},
                     "base": {"sha": B, "ref": "phase", "repo": repo},
                     "performed_via_github_app": {"id": 42 if head == "feature/dev" else 44}}
            write_json(remote, [*pulls, value])
            if (self.folder / "lose-open-response").exists():
                raise OSError("The fixture committed the PR before the response was lost")
            return reply(value, 201)
        assert method == "GET"
        if suffix == "/pulls":
            filters = parse_qs(route.query)
            branch = filters["head"][0].split(":", 1)[1]
            return reply([pull for pull in pulls if pull["head_ref"] == branch and pull["base_ref"] == filters["base"][0]])
        if suffix.startswith("/branches/"):
            heads = {"phase": B, "feature/dev": D, "feature/test": T}
            return reply({"commit": {"sha": heads[suffix.removeprefix("/branches/")]}})
        if suffix.startswith("/compare/"):
            base, head = suffix.removeprefix("/compare/").split("...")
            files = {D: "src/tool.py", T: "tests/test_tool.py"}
            assert base == B
            return reply({"merge_base_commit": {"sha": B}, "files": [{"filename": files[head], "status": "modified"}]})
        if suffix.startswith("/git/commits/"):
            return reply({"tree": {"sha": "a" * 40}})
        assert suffix == f"/git/trees/{'a' * 40}"
        return reply({"truncated": False, "tree": [{"path": path, "mode": "100644"}
                                                    for path in ("src/tool.py", "tests/test_tool.py")]})


def start(daemon):
    script = DAEMON.replace("from test_review_trigger_contract import ReviewHTTP", "from test_pr_open_contract import PROpenHTTP as ReviewHTTP")
    start_daemon_with_fault(daemon, script, str(daemon.workspace), str(Path(__file__).parent))


@pytest.fixture
def pr_daemon(local_delivery):
    daemon = local_delivery
    daemon.close()
    seeded = github_fixtures.GitHubFlowTests()
    seeded.setUp()
    try:
        project = seeded.store.get(SCOPE, "project", SCOPE)
        project.update(workspace=str(daemon.workspace), state="EXECUTING", control_revision=0,
                       spec_profile=validate_profile({"profile_id": "dimension-sdd-v1"}))
        seeded.store.put(SCOPE, "project", SCOPE, project, project["revision"])
        for attempt in seeded.store.find(SCOPE, "attempt"):
            seeded.store.put(SCOPE, "attempt", attempt["attempt_id"],
                             {**attempt, "invocation": {"mode": "native"}}, attempt["revision"])
        seeded.store.backup(daemon.home / "state.sqlite")
        copytree(seeded.store.root / "projects", daemon.home / "projects", dirs_exist_ok=True)
    finally:
        seeded.doCleanups()
    app_config(daemon.home)
    app_file = daemon.home / "github-apps.json"
    apps = json.loads(app_file.read_text(encoding="utf-8"))
    apps["apps"]["test"] = {**apps["apps"]["develop"], "app_id": 44, "installation_id": 53}
    write_json(app_file, apps)
    write_json(daemon.workspace / "remote.json", {})
    write_json(daemon.workspace / "pulls.json", [])
    start(daemon)
    return daemon


def use_active_worker_fixture(daemon):
    daemon.close()
    with closing(Store(daemon.home)) as store:
        # An active Native Worker may have already submitted checkout output.
        for attempt in store.find(SCOPE, "attempt"):
            store.put(SCOPE, "attempt", attempt["attempt_id"], {**attempt, "state": "RUNNING", "terminal_confirmed": False},
                      attempt["revision"])
    start(daemon)


def worker_credential(daemon, task_id, identity):
    role = "develop" if task_id == "dev" else "test"
    return daemon.cli("credential.issue", scope_id=SCOPE, request_id=f"credential-{identity}", role=role, identity=identity,
                      task_id=task_id, attempt_id=f"attempt-{task_id}")["result"]["token"]


def payload(label, task_id="dev", **fields):
    return {"scope_id": SCOPE, "request_id": label, "task_id": task_id,
            "title": "Open this task's PR", "body": "Approved task output.", **fields}


def outcome(daemon, started):
    assert started["accepted"]
    deadline = time.monotonic() + 10
    while True:
        job = daemon.cli("job.status", scope_id=SCOPE, job_id=started["job_id"])
        if job["status"] != "RUNNING":
            return job
        assert time.monotonic() < deadline, job
        time.sleep(0.025)


def posts(daemon):
    return [entry for entry in trace(daemon) if tuple(entry[:2]) == ("POST", f"/repos/{REPOSITORY}/pulls")]


def test_definite_pr_open_rejections_leave_no_remote_write_or_activity(pr_daemon):
    daemon = pr_daemon
    for data, code in ((payload("old-task-revision", expected_revision=2), "STATE_CONFLICT"),
                       (payload("missing-task-revision"), "INPUT_INVALID")):
        accepted = daemon.cli("pr.open", **data)
        job = outcome(daemon, accepted)
        assert (job["status"], job["error"]["code"]) == ("FAILED", code), job
        assert daemon.cli("pr.open", **data) == accepted
        assert outcome(daemon, accepted) == job
    assert posts(daemon) == []
    policy = pause_for_policy(daemon, SCOPE)
    changed = adopt_policy(daemon, SCOPE, "after-unbound-pr-open-errors", {**policy, "log_limit_bytes": 65536})
    assert changed["policy"]["log_limit_bytes"] == 65536


@pytest.mark.parametrize("task_id", ["dev", "test"])
def test_pr_open_worker_can_read_only_jobs_owned_by_its_credential(pr_daemon, task_id):
    daemon = pr_daemon
    use_active_worker_fixture(daemon)
    owner = worker_credential(daemon, task_id, "actual-pr-owner")
    same_task_other = worker_credential(daemon, task_id, "other-identity-on-same-task")
    other_task = worker_credential(daemon, "test" if task_id == "dev" else "dev", "other-task-worker")
    started = asyncio.run(request("pr.open", payload("worker-pr-request", task_id, expected_revision=1),
                                  home=daemon.home, token=owner))
    recorded = outcome(daemon, started)
    assert recorded["status"] == "SUCCEEDED", recorded
    daemon.close()
    start(daemon)
    query = {"scope_id": SCOPE, "job_id": started["job_id"]}
    received = asyncio.run(request("job.status", query, home=daemon.home, token=owner))
    assert received["result"] == recorded["result"]
    assert received["task_id"] == task_id and len(posts(daemon)) == 1
    for outsider in (same_task_other, other_task):
        with pytest.raises(DeliveryError) as denied:
            asyncio.run(request("job.status", query, home=daemon.home, token=outsider))
        assert denied.value.code == "PERMISSION_REQUIRED"


def test_an_observed_remote_pr_survives_an_unknown_write_and_read_only_recovery(pr_daemon):
    daemon = pr_daemon
    use_active_worker_fixture(daemon)
    owner = worker_credential(daemon, "dev", "original-pull-authority")
    outsider = worker_credential(daemon, "dev", "different-pull-authority")
    other_task = worker_credential(daemon, "test", "other-task-authority")

    def as_worker(command, fields, token=owner):
        return asyncio.run(request(command, fields, home=daemon.home, token=token))

    def reconciliation(label, task_id="dev"):
        return {"scope_id": SCOPE, "request_id": label, "task_id": task_id, "original_request_id": "lost-open-response"}

    (daemon.workspace / "lose-open-response").touch()
    data = payload("lost-open-response", expected_revision=1)
    started = as_worker("pr.open", data)
    unknown = outcome(daemon, started)
    assert unknown["status"] == "UNKNOWN" and len(posts(daemon)) == 1
    remote = daemon.workspace / "pulls.json"
    original, = json.loads(remote.read_text(encoding="utf-8"))

    daemon.close()
    start(daemon)
    assert as_worker("pr.open", data) == started
    assert outcome(daemon, started)["status"] == "UNKNOWN"
    assert len(posts(daemon)) == 1

    ahead = len(trace(daemon))
    for token, data_for_outsider in ((outsider, reconciliation("other-caller")),
                                    (other_task, reconciliation("other-task", task_id="test"))):
        with pytest.raises(DeliveryError) as denied:
            as_worker("pr.open.reconcile", data_for_outsider, token)
        assert denied.value.code in {"NOT_FOUND", "PERMISSION_REQUIRED"}
    assert len(trace(daemon)) == ahead

    for label, altered in (
        ("wrong-marker", {**original, "body": "An unrelated PR exists on the same branch."}),
        ("wrong-actor", {**original, "performed_via_github_app": {"id": 57}}),
        ("wrong-head", {**original, "head": {**original["head"], "sha": "e" * 40}}),
        ("wrong-repository", {**original, "head": {**original["head"], "repo": {"id": 91}}}),
    ):
        write_json(remote, [altered])
        inspected = as_worker("pr.open.reconcile", reconciliation(label))
        failed = outcome(daemon, inspected)
        assert (failed["status"], failed["error"]["code"]) == ("FAILED", "OPERATION_UNKNOWN"), failed
        assert outcome(daemon, started)["status"] == "UNKNOWN"

    write_json(remote, [original])
    inspected = as_worker("pr.open.reconcile", reconciliation("lookup-original-pr"))
    observation = outcome(daemon, inspected)
    recovered = outcome(daemon, started)
    assert observation["status"] == recovered["status"] == "SUCCEEDED"
    assert observation["result"]["result"]["remote_id"] == recovered["result"]["result"]["remote_id"] == original["id"]
    assert as_worker("job.status", {"scope_id": SCOPE, "job_id": started["job_id"]})["result"] == recovered["result"]
    assert as_worker("job.status", {"scope_id": SCOPE, "job_id": inspected["job_id"]})["result"] == observation["result"]
    assert as_worker("pr.open", data) == started and outcome(daemon, started) == recovered
    assert any(method == "GET" and path == f"/repos/{REPOSITORY}/pulls" for method, path, _ in trace(daemon)[ahead:])
    assert len(posts(daemon)) == 1
