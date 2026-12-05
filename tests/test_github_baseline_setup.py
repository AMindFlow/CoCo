from copy import deepcopy

import pytest

from cli import github_baseline as setup


REPO = "organization/example"
ROOT = f"repos/{REPO}"
PROTECTION = f"{ROOT}/branches/trunk/protection"
QUEUE = f"{ROOT}/rulesets"
CHECKS = [("Build (macOS)", 15368), ("build=linux", 15368)]
INPUTS = (CHECKS, "Project promotion", 8042)


class Repository:
    def __init__(self):
        self.protection = None
        self.queue = None
        self.active_rules = []
        self.writes = []
        self.branch = "trunk"
        self.reject_queue = False

    def __call__(self, endpoint, *, method="GET", body=None, pages=False, **_):
        if method != "GET":
            self.writes.append((method, endpoint, deepcopy(body)))
        if endpoint == "user":
            return {"login": "administrator"}
        if endpoint == ROOT:
            return {"id": 12, "full_name": REPO, "default_branch": self.branch, "owner": {"type": "Organization"},
                    "permissions": {"admin": True}, "archived": False, "disabled": False, "allow_merge_commit": True}
        if endpoint == f"{ROOT}/branches/{self.branch}":
            return {"name": self.branch}
        if endpoint == f"{ROOT}/branches/{self.branch}/protection":
            if method == "PUT":
                self.protection = {
                    **{key: {"enabled": body[key]} for key in
                       ("enforce_admins", "allow_force_pushes", "allow_deletions", "required_linear_history")},
                    "required_status_checks": deepcopy(body["required_status_checks"]),
                    "required_pull_request_reviews": deepcopy(body["required_pull_request_reviews"]),
                }
            return deepcopy(self.protection)
        if endpoint == f"{PROTECTION}/required_status_checks":
            assert method == "PATCH"
            self.protection["required_status_checks"] = deepcopy(body)
            return deepcopy(body)
        if endpoint == f"{ROOT}/rules/branches/{self.branch}":
            queue_rules = [dict(rule, ruleset_id=27, ruleset_source_type="Repository")
                           for rule in self.queue["rules"]] if self.queue else []
            rules = [*queue_rules, *self.active_rules]
            return deepcopy(rules if pages else rules[:30])
        if endpoint == f"{QUEUE}?includes_parents=false&per_page=100":
            return []
        if endpoint == QUEUE and method == "POST":
            if self.reject_queue:
                raise setup.GitHubError("HTTP 422: merge queue unsupported")
            self.queue = deepcopy(body)
            return {"id": 27}
        if endpoint == f"{QUEUE}/27":
            return deepcopy(self.queue)
        pytest.fail(f"Unexpected request {method} {endpoint}")


@pytest.fixture
def repo(monkeypatch):
    remote = Repository()
    monkeypatch.setattr(setup, "gh", remote)
    return remote


def apply():
    plan = setup.plan_baseline(REPO, *INPUTS)
    return setup.apply_baseline(plan, *INPUTS, actor="administrator")


def test_protects_only_default_branch_and_can_repeat_without_writes(repo):
    final = apply()
    assert not final.operations
    assert [(method, endpoint) for method, endpoint, _ in repo.writes] == [
        ("PUT", PROTECTION), ("POST", QUEUE),
    ]
    payload = repo.writes[0][2]
    assert payload["required_status_checks"]["checks"] == [
        {"context": "Build (macOS)", "app_id": 15368},
        {"context": "Project promotion [refs/heads/trunk]", "app_id": 8042},
        {"context": "build=linux", "app_id": 15368},
    ]
    assert payload["enforce_admins"] is True
    assert payload["allow_force_pushes"] is payload["allow_deletions"] is False
    assert repo.queue["conditions"] == {"ref_name": {"include": ["refs/heads/trunk"], "exclude": []}}
    assert repo.queue["bypass_actors"] == []
    pr, queue = repo.queue["rules"]
    assert pr["type"] == "pull_request"
    assert pr["parameters"]["required_approving_review_count"] == 0
    assert queue["type"] == "merge_queue"
    assert {key: queue["parameters"][key] for key in ("merge_method", "grouping_strategy", "max_entries_to_build",
                                                     "max_entries_to_merge", "min_entries_to_merge")} == {
        "merge_method": "MERGE", "grouping_strategy": "ALLGREEN", "max_entries_to_build": 1,
        "max_entries_to_merge": 1, "min_entries_to_merge": 1,
    }

    repo.writes.clear()
    assert not apply().operations
    assert repo.writes == []


def test_resumes_after_classic_protection_was_applied(repo):
    repo.reject_queue = True
    with pytest.raises(setup.SetupError, match="Classic protection is present"):
        apply()

    repo.writes.clear()
    repo.reject_queue = False
    assert not apply().operations
    assert [(method, endpoint) for method, endpoint, _ in repo.writes] == [("POST", QUEUE)]


def test_adds_required_checks_without_replacing_existing_checks(repo):
    apply()
    extra = {"context": "Company lint", "app_id": 47}
    checks = repo.protection["required_status_checks"]["checks"]
    removed = checks.pop()
    checks.append(extra)
    repo.writes.clear()

    assert not apply().operations
    assert [(method, endpoint) for method, endpoint, _ in repo.writes] == [
        ("PATCH", f"{PROTECTION}/required_status_checks"),
    ]
    assert extra in repo.protection["required_status_checks"]["checks"]
    assert removed in repo.protection["required_status_checks"]["checks"]


def test_adding_checks_preserves_a_legacy_context_with_no_app_binding(repo):
    apply()
    status = repo.protection["required_status_checks"]
    status["checks"].pop()
    status["contexts"] = ["Legacy CI"]
    repo.writes.clear()

    assert not apply().operations
    assert {"context": "Legacy CI", "app_id": -1} in repo.writes[0][2]["checks"]


def test_preserves_an_existing_binding_from_the_wrong_app(repo):
    apply()
    repo.protection["required_status_checks"]["checks"][0]["app_id"] = 1
    repo.writes.clear()
    with pytest.raises(setup.SetupError, match="bound to App 1, expected 15368"):
        apply()
    assert repo.writes == []


def test_preserves_an_existing_queue_with_bypass(repo):
    apply()
    repo.queue["bypass_actors"] = [{"actor_id": 8042, "actor_type": "Integration"}]
    repo.writes.clear()
    with pytest.raises(setup.SetupError, match="no bypass actors"):
        apply()
    assert repo.writes == []


def test_later_page_approval_conflict_blocks_all_protection_writes(repo):
    repo.active_rules = [{"type": "deletion", "ruleset_id": number, "ruleset_source_type": "Organization"}
                         for number in range(100, 130)]
    repo.active_rules.append({"type": "pull_request", "ruleset_id": 130, "ruleset_source_type": "Organization",
                              "parameters": {"required_approving_review_count": 1}})

    with pytest.raises(setup.SetupError, match="conflicts with zero approvals"):
        apply()
    assert repo.writes == []


def test_reports_default_branch_drift_before_writing(repo):
    plan = setup.plan_baseline(REPO, *INPUTS)
    repo.branch = "changed"
    with pytest.raises(setup.SetupError, match="changed after preview"):
        setup.apply_baseline(plan, *INPUTS, actor="administrator")
    assert repo.writes == []
