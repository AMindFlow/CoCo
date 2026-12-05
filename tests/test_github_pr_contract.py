"""Regression for GitHub REST pull request merge facts."""

import json

import pytest

from adapters.github import GitHubAdapter


@pytest.mark.parametrize(("merged", "sha"), [(False, None), (False, "c" * 40), (True, "d" * 40)],
                         ids=["pending-test-merge", "test-merge", "actual-merge"])
def test_remote_pr_preserves_the_merge_commit_returned_by_the_supported_api(merged, sha):
    repository = {"id": 123, "full_name": "fixture/project"}
    pull = {
        "number": 1, "state": "closed" if merged else "open", "draft": sha is None,
        "merged": merged, "changed_files": 91,
        "head": {"ref": "feature/draft", "repo": repository, "sha": "a" * 40},
        "base": {"ref": "main", "repo": repository, "sha": "b" * 40},
        "html_url": "https://github.com/fixture/project/pull/1",
    }
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url))
        response = dict(pull)
        if sha and headers["X-GitHub-Api-Version"] == "2022-11-28":
            response["merge_commit_sha"] = sha
        return 200, {}, json.dumps(response).encode()

    adapter = GitHubAdapter("fixture", "project", identities={"leader": {
        "app_id": 41, "installation_id": 17, "token_ref": "fixture-read",
    }}, token_provider=lambda ref: "fixture", transport=transport)
    fact = adapter.pull_request("leader", 1)
    assert calls == [("GET", "https://api.github.com/repos/fixture/project/pulls/1")]
    assert fact["repository_id"] == 123 and fact["number"] == 1
    assert fact["head_sha"] == "a" * 40 and fact["base_sha"] == "b" * 40
    assert (fact["state"], fact["draft"], fact["merged"]) == (pull["state"], pull["draft"], merged)
    assert fact["merge_commit_sha"] == sha
