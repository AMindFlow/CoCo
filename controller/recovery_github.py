"""Reconstruct observed GitHub facts in an unused read-only namespace."""

from contextlib import closing
import re
from time import time
from urllib.parse import quote

from adapters.github import GitHubAdapter
from adapters.github_auth import InstallationTokenProvider

from .delivery import DeliveryError as GitHubError
from .errors import DeliveryError, require
from .github_flow import _require_branch, _sha
from .recovery import _check_scope, _transaction, plan_recovery, require_unused_namespace
from .storage import Store


_ROLE = "leader"
_READ_PERMISSIONS = {"contents": "read", "pull_requests": "read"}
_REQUIRED = {"scope_id", "request_id", "target_project_id", "repository_id", "target_branch", "expected_absent"}


def validate_github_recovery(payload):
    require(isinstance(payload, dict) and _REQUIRED <= payload.keys() <= _REQUIRED | {"pull_requests", "release_tags"},
            "INPUT_INVALID", "Use the GitHub-only recovery request fields")
    require(payload["scope_id"] == "authority" and payload["expected_absent"] is True, "INPUT_INVALID",
            "Recover from GitHub into an unused namespace using authority scope")
    require(isinstance(payload["request_id"], str) and bool(payload["request_id"].strip()),
            "INPUT_INVALID", "An explicit request ID is required")
    _check_scope(payload["target_project_id"])
    repository = payload["repository_id"]
    require(isinstance(repository, str) and re.fullmatch(r"[1-9][0-9]{0,19}", repository),
            "INPUT_INVALID", "Use the numeric GitHub repository ID as a string")
    _require_branch(payload["target_branch"])
    pulls = payload.get("pull_requests", [])
    require(isinstance(pulls, list) and len(pulls) <= 20 and all(type(item) is int and item > 0 for item in pulls)
            and len(set(pulls)) == len(pulls), "INPUT_INVALID", "Provide up to 20 distinct positive PR numbers")
    tags = payload.get("release_tags", [])
    require(isinstance(tags, list) and len(tags) <= 20 and all(isinstance(item, str)
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+/\-]{0,249}", item)
            and all(part and not part.startswith(".") and not part.endswith((".", ".lock")) for part in item.split("/"))
            and ".." not in item for item in tags) and len(set(tags)) == len(tags),
            "INPUT_INVALID", "Provide up to 20 distinct repository-local release tags")


def _release_facts(adapter, tag):
    release = adapter._get(_ROLE, "/releases/tags/" + quote(tag, safe=""), missing=True)
    if release is None:
        return None
    require(isinstance(release, dict) and release.get("tag_name") == tag and type(release.get("id")) is int
            and release["id"] > 0 and type(release.get("draft")) is bool,
            "GITHUB_RECOVERY_FACT_INVALID", "GitHub did not identify the requested release")
    source = adapter.tag_commit(_ROLE, tag)
    require(source is None or _sha(source), "GITHUB_RECOVERY_FACT_INVALID", "GitHub returned an invalid release tag commit")
    assets = []
    for asset in release.get("assets", []):
        if asset.get("state") == "uploaded":
            reported = asset.get("digest") or ""
            assets.append({"id": asset["id"], "name": asset["name"], "size_bytes": asset["size"],
                           "reported_sha256": reported[7:] if re.fullmatch(r"sha256:[0-9a-f]{64}", reported) else None})
    return {"release_id": release["id"], "tag": tag, "source_commit": source, "draft": release["draft"],
            "published_at": release.get("published_at"), "assets": assets, "asset_bytes_verified": False}


def _pull_facts(adapter, repository_id, number):
    pull = adapter.pull_request(_ROLE, number)
    require(pull["number"] == number and pull["repository_id"] == repository_id and _sha(pull["head_sha"])
            and _sha(pull["base_sha"]) and type(pull["merged"]) is bool
            and (not pull["merged"] or _sha(pull["merge_commit_sha"])),
            "GITHUB_RECOVERY_FACT_INVALID", "GitHub did not identify the requested repository pull request")
    return {**{key: pull[key] for key in ("number", "state", "draft", "head_sha", "head_ref", "head_repository_id",
                                        "base_sha", "base_ref", "merged")},
            "merge_commit_sha": pull["merge_commit_sha"] if pull["merged"] else None}


def _read_target(store, repository_id, branch, permissions):
    provider = InstallationTokenProvider(store.root / "github-apps.json")
    identities = provider.identities(repository_id, permissions_by_role={_ROLE: permissions})
    adapter = GitHubAdapter.for_repository_id(repository_id, role=_ROLE, identities=identities, token_provider=provider)
    head = adapter.branch_head(_ROLE, branch)
    require(_sha(head), "GITHUB_RECOVERY_TARGET_UNAVAILABLE", "The bound repository target branch could not be read")
    return adapter, head


def observe_recovery_target(store, project):
    repository = project["repository_id"]
    require(isinstance(repository, str) and re.fullmatch(r"[1-9][0-9]{0,19}", repository),
            "GITHUB_REPOSITORY_UNBOUND", "Portable handoff requires a numeric GitHub repository ID")
    branch = _require_branch(project["target_branch"])
    _, head = _read_target(store, int(repository), branch, {"contents": "read"})
    return {"repository_id": repository, "target_branch": branch, "target_head_sha": head}


def recover_from_github(home, payload, caller):
    require(caller.role == "operator" and not caller.delegated,
            "PERMISSION_REQUIRED", "GitHub-only recovery requires operator authority")
    validate_github_recovery(payload)
    scope = payload["target_project_id"]
    repository_id = int(payload["repository_id"])
    branch = _require_branch(payload["target_branch"])
    with closing(Store(home)) as store:
        require_unused_namespace(store, scope)
        adapter, head = _read_target(store, repository_id, branch, _READ_PERMISSIONS)

        facts = []
        def observed(kind, identifier, data):
            facts.append({"id": f"{kind}:{identifier}", "kind": kind, "source": "github_api", "project_id": scope,
                          "repository_id": repository_id, "observed_at": time(), "verified": True, **data})

        observed("branch", branch, {"branch": branch, "sha": head})
        missing = [
            {"kind": "requirements", "reason": "APPROVED_REQUIREMENTS_UNAVAILABLE"},
            {"kind": "oracle", "reason": "APPROVED_ORACLE_UNAVAILABLE"},
            {"kind": "task_plan", "reason": "LOCAL_TASK_PLAN_UNAVAILABLE"},
            {"kind": "acceptance", "reason": "LOCAL_ACCEPTANCE_UNAVAILABLE"},
            {"kind": "authority", "reason": "SOURCE_AUTHORITY_UNVERIFIED"},
        ]
        selectors = [("pull_request", number) for number in payload.get("pull_requests", [])]
        selectors.extend(("release", tag) for tag in payload.get("release_tags", []))
        for kind, identifier in selectors:
            try:
                data = (_pull_facts(adapter, repository_id, identifier) if kind == "pull_request"
                        else _release_facts(adapter, identifier))
                if data is None:
                    raise DeliveryError("GITHUB_RELEASE_UNAVAILABLE", "The requested release was unavailable")
            except (DeliveryError, GitHubError) as error:
                missing.append({"kind": kind, "ref": identifier, "reason": error.code})
            except (KeyError, TypeError):
                missing.append({"kind": kind, "ref": identifier, "reason": "GITHUB_RECOVERY_FACT_INVALID"})
            else:
                observed(kind, identifier, data)
                if kind == "release" and data["source_commit"] is None:
                    missing.append({"kind": "release_tag", "ref": identifier, "reason": "GITHUB_RELEASE_TAG_UNAVAILABLE"})

        with _transaction(store.db, write=True):
            require_unused_namespace(store, scope)
            project = store.put(scope, "project", scope, {
                "project_id": scope, "name": f"{adapter.owner}/{adapter.repo}", "repository_id": str(repository_id),
                "target_branch": branch, "workspace": None, "workspace_binding_required": True, "policy": {},
                "state": "DRAFT", "authority_status": "RECOVERY_READ_ONLY", "control_status": "RECOVERY_READ_ONLY",
                "epoch": 0, "baseline_revision": 0, "plan_revision": 0, "control_revision": 0,
                "permission_mode": "identity", "recovery_mode": "GITHUB_ONLY",
            }, None)
            for fact in facts:
                store.put(scope, "remote_fact", fact["id"], fact, None)
            store.put(scope, "handoff", "github", {"mode": "GITHUB_ONLY", "missing_inputs": missing}, None)
            cursor = store.event(scope, "recover.github",
                                 {"repository_id": repository_id, "target_sha": head, "recorded_by": caller.identity})
        return {"project": project, "plan": plan_recovery(store, scope), "events_cursor": cursor}
