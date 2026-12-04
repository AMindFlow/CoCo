"""Plan and verify repository protection using an administrator's GitHub CLI."""
from dataclasses import dataclass
import json
import re
import subprocess
from urllib.parse import quote

from controller.errors import DeliveryError
from controller.merge_queue import NATIVE_QUEUE_REQUIRED, queue_gate_name


class SetupError(Exception):
    pass


class GitHubError(SetupError):
    pass


def gh(endpoint, *, method="GET", body=None, pages=False, missing=False):
    argv = ["gh", "api", endpoint, "--hostname", "github.com", "--method", method]
    if pages:
        argv.extend(("--paginate", "--slurp"))
    if body is not None:
        argv.extend(("--input", "-"))
    try:
        result = subprocess.run(argv, input=json.dumps(body) if body is not None else "",
                                capture_output=True, encoding="utf-8", timeout=120)
    except FileNotFoundError:
        raise SetupError("Install GitHub CLI and sign in with gh auth login.") from None
    except subprocess.TimeoutExpired:
        raise SetupError(f"{method} {endpoint} timed out. Run a fresh preview to check GitHub state.") from None
    if result.returncode:
        detail = result.stderr.strip()
        match = re.search(r"\(HTTP (\d{3})\)", detail)
        status = int(match[1]) if match else None
        if missing and status == 404:
            return None
        raise GitHubError(f"{method} {endpoint}: {detail}")
    data = json.loads(result.stdout)
    return [item for page in data for item in page] if pages else data


def repository_name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", value) or value.endswith(("/.", "/..")):
        raise SetupError("Enter a repository as OWNER/REPO.")
    return value


def parse_check(value):
    context, _, app = value.rpartition("=")
    context = context.strip()
    if not context or not app.isascii() or not app.isdecimal() or int(app) <= 0:
        raise SetupError("Enter a check as CONTEXT=APP_ID with a positive GitHub App ID.")
    return context, int(app)


def desired_checks(branch, business_checks, gate_prefix, gate_app):
    try:
        gate = queue_gate_name(gate_prefix, branch)
    except DeliveryError as exc:
        raise SetupError(f"CoCo does not support the default branch name {branch!r}.") from exc
    names = [context for context, _ in business_checks]
    if not names or len(names) != len(set(names)) or gate in names:
        raise SetupError("Specify distinct business check names, separate from the promotion gate.")
    return [{"context": name, "app_id": app} for name, app in sorted([*business_checks, (gate, gate_app)])]


def classic_payload(checks):
    return {
        "required_status_checks": {"strict": False, "checks": checks},
        "enforce_admins": True,
        "required_pull_request_reviews": {"required_approving_review_count": 0},
        "restrictions": None,
        "required_linear_history": False,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }


def ruleset_payload(branch):
    return {
        "name": f"CoCo native merge queue {branch}",
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": [],
        "conditions": {"ref_name": {"include": [f"refs/heads/{branch}"], "exclude": []}},
        "rules": [
            {"type": "pull_request", "parameters": {
                "allowed_merge_methods": ["merge"],
                "dismiss_stale_reviews_on_push": False,
                "require_code_owner_review": False,
                "require_last_push_approval": False,
                "required_approving_review_count": 0,
                "required_review_thread_resolution": False,
            }},
            {"type": "merge_queue", "parameters": {
                **NATIVE_QUEUE_REQUIRED,
                "check_response_timeout_minutes": 90,
                "min_entries_to_merge_wait_minutes": 5,
            }},
        ],
    }


def _pairs(checks):
    return {(check["context"], check.get("app_id")) for check in checks}


def _classic_checks(protection):
    status = (protection or {}).get("required_status_checks") or {}
    pairs = {name: None for name in status.get("contexts") or []}
    pairs.update((name, None if app == -1 else app) for name, app in _pairs(status.get("checks") or []))
    return pairs


def _check_classic(actual, checks):
    expected = classic_payload(checks)
    mismatches = [key for key in ("enforce_admins", "allow_force_pushes", "allow_deletions", "required_linear_history")
                  if actual.get(key, {}).get("enabled") is not expected[key]]
    reviews = actual.get("required_pull_request_reviews") or {}
    if (reviews.get("required_approving_review_count", 0) or reviews.get("require_code_owner_reviews")
            or reviews.get("require_last_push_approval")
            or any((reviews.get("bypass_pull_request_allowances") or {}).values())):
        mismatches.append("required_pull_request_reviews")
    if actual.get("restrictions") or (actual.get("lock_branch") or {}).get("enabled"):
        mismatches.append("branch update restrictions")
    status = actual.get("required_status_checks") or {}
    if status.get("strict"):
        mismatches.append("strict required status checks")
    expected_sources = dict(_pairs(checks))
    for name, app in _classic_checks(actual).items():
        if name in expected_sources and expected_sources[name] != app:
            mismatches.append(f"{name} is bound to App {app}, expected {expected_sources[name]}")
    if mismatches:
        raise SetupError("Existing classic protection differs: " + ", ".join(mismatches))


def _check_active_rules(active, checks):
    sources = dict(_pairs(checks))
    for rule in active:
        params = rule.get("parameters") or {}
        match rule["type"]:
            case "merge_queue":
                if any(params.get(key) != value for key, value in NATIVE_QUEUE_REQUIRED.items()):
                    raise SetupError("The active merge queue parameters differ from the selected baseline.")
            case "required_status_checks":
                if params.get("strict_required_status_checks_policy"):
                    raise SetupError("An active ruleset requires updating the PR branch before merging.")
                for check in params["required_status_checks"]:
                    context = check["context"]
                    if context in sources and sources[context] != check.get("integration_id"):
                        raise SetupError(f"An active ruleset requires {context} from a different App.")
            case "pull_request":
                if (params.get("required_approving_review_count") or params.get("require_code_owner_review")
                        or params.get("require_last_push_approval") or params.get("required_reviewers")
                        or "merge" not in params.get("allowed_merge_methods", ["merge"])):
                    raise SetupError("An active pull request rule conflicts with zero approvals or MERGE.")
            case "update" | "required_linear_history":
                raise SetupError(f"Active ruleset rule {rule['type']} conflicts with the native MERGE queue.")


@dataclass(frozen=True)
class Plan:
    name: str
    repo_id: int
    branch: str
    checks: list
    protection: dict | None
    ruleset_id: int | None
    active_rules: list

    @property
    def missing_checks(self):
        return _pairs(self.checks) - _classic_checks(self.protection).items()

    @property
    def operations(self):
        steps = []
        if self.protection is None:
            steps.append("create classic branch protection")
        elif self.missing_checks:
            steps.append("add missing required checks to classic protection")
        if self.ruleset_id is None:
            steps.append("create native queue ruleset")
        return steps

    def preview(self):
        ruleset = ruleset_payload(self.branch)
        classic = classic_payload(self.checks)
        queue = next((rule["parameters"] for rule in self.active_rules if rule["type"] == "merge_queue"),
                     ruleset["rules"][1]["parameters"])
        existing = _classic_checks(self.protection)
        missing = [{"context": name, "app_id": app} for name, app in sorted(self.missing_checks)]
        preserved = [{"context": name, "app_id": app} for name, app in sorted(existing.items())]
        classic_status = (
            "create" if self.protection is None else "update" if self.missing_checks else "unchanged"
        )
        queue_status = "create" if self.ruleset_id is None else "unchanged"
        return {"repository": self.name, "repository_id": self.repo_id,
                "ref": f"refs/heads/{self.branch}", "required_checks": self.checks,
                "enforce_admins": classic["enforce_admins"], "allow_force_pushes": classic["allow_force_pushes"],
                "allow_deletions": classic["allow_deletions"], "require_pull_request": True,
                "github_approvals_required": ruleset["rules"][0]["parameters"]["required_approving_review_count"],
                "bypass_actors": ruleset["bypass_actors"], "merge_queue": queue, "operations": self.operations,
                "diff": {
                    "in_sync": not self.operations,
                    "classic_protection": {
                        "status": classic_status,
                        "missing_checks": missing,
                        "preserved_checks": preserved,
                    },
                    "native_queue_ruleset": {
                        "status": queue_status,
                        "existing_ruleset_id": self.ruleset_id,
                    },
                }}


def _eligible(repo):
    if repo["owner"]["type"] != "Organization":
        raise SetupError("GitHub's native merge queue requires an organization repository.")
    if not repo.get("permissions", {}).get("admin") or repo["archived"] or repo["disabled"]:
        raise SetupError("The repository must be administrable, active and unarchived.")
    if not repo.get("allow_merge_commit"):
        raise SetupError("The repository must allow merge commits to use the CoCo native queue.")


def plan_baseline(name, business_checks, gate_prefix, gate_app):
    repo = gh(f"repos/{name}")
    _eligible(repo)
    if repo["full_name"].casefold() != name.casefold():
        raise SetupError(f"GitHub redirected the repository to {repo['full_name']}. Select it explicitly.")
    name, branch = repo["full_name"], repo["default_branch"]
    endpoint = f"repos/{name}"
    ref = quote(branch, safe="")
    desired = desired_checks(branch, business_checks, gate_prefix, gate_app)
    classic = gh(f"{endpoint}/branches/{ref}/protection", missing=True)
    if classic is not None:
        _check_classic(classic, desired)
    else:
        gh(f"{endpoint}/branches/{ref}")

    expected = ruleset_payload(branch)
    active = gh(f"{endpoint}/rules/branches/{ref}", pages=True)
    _check_active_rules(active, desired)
    queues = [rule for rule in active if rule["type"] == "merge_queue"]
    if len(queues) > 1:
        raise SetupError("Multiple native merge queues are effective for this branch.")
    ruleset_id = None
    if queues:
        ruleset_id = queues[0]["ruleset_id"]
        if queues[0]["ruleset_source_type"] != "Repository":
            raise SetupError("The active queue is inherited. Ask its administrator to verify the baseline.")
        ruleset = gh(f"{endpoint}/rulesets/{ruleset_id}")
        if (ruleset.get("bypass_actors") != [] or ruleset.get("conditions") != expected["conditions"]
                or not any(rule["type"] == "pull_request" and rule["ruleset_id"] == ruleset_id for rule in active)):
            raise SetupError("The active queue must target the exact branch, require a PR, and have no bypass actors.")
    else:
        rulesets = gh(f"{endpoint}/rulesets?includes_parents=false&per_page=100", pages=True)
        if any(rule["name"] == expected["name"] for rule in rulesets):
            raise SetupError("A ruleset with the CoCo queue name already exists. Inspect it in GitHub Settings.")
    return Plan(name, repo["id"], branch, desired, classic, ruleset_id,
                sorted(active, key=lambda rule: (rule["ruleset_id"], rule["type"])))


def apply_baseline(plan, business_checks, gate_prefix, gate_app, actor):
    if gh("user")["login"] != actor:
        raise SetupError("The active gh account changed. Run a fresh preview.")
    current = plan_baseline(plan.name, business_checks, gate_prefix, gate_app)
    if current != plan:
        raise SetupError("The repository or existing protection changed after preview. Run a fresh preview.")
    endpoint = f"repos/{plan.name}"
    protection = f"{endpoint}/branches/{quote(plan.branch, safe='')}/protection"
    if plan.protection is None:
        gh(protection, method="PUT", body=classic_payload(plan.checks))
    elif plan.missing_checks:
        existing = [{"context": name, "app_id": app if app is not None else -1}
                    for name, app in sorted(_classic_checks(plan.protection).items())]
        additions = [check for check in plan.checks if (check["context"], check["app_id"]) in plan.missing_checks]
        gh(f"{protection}/required_status_checks", method="PATCH",
           body={"strict": False, "checks": [*existing, *additions]})
    if plan.missing_checks:
        current = plan_baseline(plan.name, business_checks, gate_prefix, gate_app)
        if (current.protection is None or current.missing_checks or current.repo_id != plan.repo_id
                or current.branch != plan.branch or current.active_rules != plan.active_rules
                or not _classic_checks(plan.protection).items() <= _classic_checks(current.protection).items()):
            raise SetupError("GitHub protection did not match the approved plan. Run a fresh preview before continuing.")
    if plan.ruleset_id is None:
        try:
            gh(f"{endpoint}/rulesets", method="POST", body=ruleset_payload(plan.branch))
        except GitHubError as exc:
            raise SetupError(f"Classic protection is present. GitHub rejected or could not confirm the native queue. "
                             f"Review repository eligibility and run a fresh preview. {exc}") from exc
    final = plan_baseline(plan.name, business_checks, gate_prefix, gate_app)
    if final.operations or final.repo_id != plan.repo_id or final.branch != plan.branch:
        raise SetupError("GitHub readback did not confirm both protections. Run a fresh preview to inspect state.")
    return final
