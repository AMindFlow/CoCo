"""Approval of the final candidate requires review of the complete B-to-C change."""

import asyncio
from contextlib import contextmanager
import json

import pytest

from controller import github_runtime
from test_execution_contract import git
import test_github_flow_dev as fixtures
from test_handoff_contract import handoff_job
from test_transport_contract import LocalDelivery
from test_verification_contract import listen


SCOPE = "project"
CANDIDATE = "rc-complete-review"
SELECTION = {"workflow_run_id": 61, "run_attempt": 2, "artifact_id": 70}


@pytest.fixture
def reviewed_sources(tmp_path, monkeypatch):
    git(tmp_path, "init", "--initial-branch=main")
    git(tmp_path, "commit", "--allow-empty", "-m", "main")
    base = git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/tool.py").write_text("print('reviewed develop change')\n")
    git(tmp_path, "add", "src/tool.py")
    git(tmp_path, "commit", "-m", "Develop task")
    develop = git(tmp_path, "rev-parse", "HEAD")
    integrated = git(tmp_path, "commit-tree", git(tmp_path, "rev-parse", "HEAD^{tree}"),
                     "-p", base, "-p", develop, "-m", "Integrated develop task")
    git(tmp_path, "reset", "--keep", integrated)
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
                assert rejected["error"]["code"] == "CANDIDATE_REVIEW_UNCONFIRMED"
                assert case.store.find(SCOPE, "candidate") == []

        asyncio.run(exercise())
