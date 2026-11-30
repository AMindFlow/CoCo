"""Regression from the standard GitHub REST response of an open draft PR."""

import json

from adapters.github import GitHubAdapter


def test_remote_draft_without_test_merge_sha_remains_observable():
    repository = {"id": 123, "full_name": "fixture/project"}
    draft = {
        "number": 1, "state": "open", "draft": True, "merged": False, "changed_files": 91,
        "head": {"ref": "feature/draft", "repo": repository, "sha": "a" * 40},
        "base": {"ref": "main", "repo": repository, "sha": "b" * 40},
        "html_url": "https://github.com/fixture/project/pull/1",
    }
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url))
        return 200, {}, json.dumps(draft).encode()

    adapter = GitHubAdapter("fixture", "project", identities={"leader": {
        "app_id": 41, "installation_id": 17, "token_ref": "fixture-read",
    }}, token_provider=lambda ref: "fixture", transport=transport)
    fact = adapter.pull_request("leader", 1)
    assert calls == [("GET", "https://api.github.com/repos/fixture/project/pulls/1")]
    assert fact["repository_id"] == 123 and fact["number"] == 1
    assert fact["head_sha"] == "a" * 40 and fact["base_sha"] == "b" * 40
    assert fact["state"] == "open" and fact["draft"] and not fact["merged"]
    assert fact["merge_commit_sha"] is None
