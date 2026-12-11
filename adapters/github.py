"""GitHub REST evidence and explicit, reconcilable operations for role App identities."""

from hashlib import sha256
from io import BytesIO
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from controller.delivery import DeliveryError, check_ci, operation_marker
from controller.ci_checkout import evaluate_checkout, observe_checkout
from controller.errors import DeliveryError as ControllerDeliveryError


ROLE_PERMISSIONS = {
    "leader": {"contents": "write", "issues": "write", "pull_requests": "write"},
    "test": {"contents": "write", "pull_requests": "write"},
    "develop": {"contents": "write", "pull_requests": "write"},
    "integrate": {"contents": "write", "workflows": "write", "pull_requests": "write", "actions": "write",
                  "checks": "write", "merge_queues": "write"},
}
GITHUB_API_VERSION = "2022-11-28"
_QUEUE_ENTRY_FIELDS = """id position state enqueuedAt enqueuer { __typename ... on Bot { id databaseId } }
  baseCommit { oid } headCommit { oid } pullRequest { id number headRefOid baseRefName }
  jump mergeQueue { id repository { fullDatabaseId } }"""
_QUEUE_QUERY = """query Queue($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) { fullDatabaseId pullRequest(number: $number) {
    id number headRefOid headRefName baseRefName merged closed isInMergeQueue isMergeQueueEnabled
    mergeQueueEntry { ...QueueEntry }
    mergeQueue { id entries(first: 1) { nodes { id } } }
  } }
} fragment QueueEntry on MergeQueueEntry { """ + _QUEUE_ENTRY_FIELDS + " }"
_QUEUE_ENQUEUE = """mutation EnqueuePull($input: EnqueuePullRequestInput!) {
  enqueuePullRequest(input: $input) {
    clientMutationId
    mergeQueueEntry { ...QueueEntry }
  }
} fragment QueueEntry on MergeQueueEntry { """ + _QUEUE_ENTRY_FIELDS + " }"
_QUEUE_PROTECTION = """query QueueProtection($owner: String!, $repo: String!, $ref: String!) {
  repository(owner: $owner, name: $repo) { ref(qualifiedName: $ref) {
    name prefix branchProtectionRule {
      isAdminEnforced allowsDeletions allowsForcePushes requiresLinearHistory requiresStatusChecks
      requiredStatusChecks { context app { databaseId } }
    }
  } }
}"""


def role_app_permissions(role):
    return {"actions": "read", "checks": "read", **ROLE_PERMISSIONS[role]}


def app_manifests(*, names, homepage, redirect_url, organization=None):
    """Generate private role App registration payloads for the authorized owner."""
    action = ("https://github.com/settings/apps/new" if not organization else
              f"https://github.com/organizations/{quote(organization, safe='')}/settings/apps/new")
    return {
        role: {
            "registration_url": action,
            "manifest": {
                "name": names[role], "url": homepage, "redirect_url": redirect_url,
                "hook_attributes": {"active": False}, "public": False,
                "default_permissions": role_app_permissions(role),
                "default_events": [],
            },
        }
        for role in ROLE_PERMISSIONS
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http(method, url, headers, body):
    request = Request(url, data=body, headers=headers, method=method)
    try:
        response = build_opener(_NoRedirect()).open(request, timeout=30)
    except HTTPError as error:
        response = error
    with response:
        return response.code, response.headers, response.read()


def _comment(marker):
    return f"<!-- {marker} -->"


def _with_marker(body, marker):
    return f"{body.strip()}\n\n{_comment(marker)}"


def _structured_review_comment(marker, prompt_sha256):
    from .codex_review import REPORT_PROMPT_SHA256, REPORT_SCHEMA_SHA256

    if prompt_sha256 != REPORT_PROMPT_SHA256:
        raise DeliveryError("GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "The expected Review prompt digest does not match the bundled reference")
    body = _review_request_body(marker, None)
    return {"body": body, "body_sha256": sha256(body.encode("utf-8")).hexdigest(),
            "prompt_sha256": REPORT_PROMPT_SHA256, "schema_sha256": REPORT_SCHEMA_SHA256}


def _review_request_body(marker, trigger):
    if trigger is None or "comment" not in trigger:
        return _with_marker("@codex review", marker)
    comment = trigger["comment"]
    body = comment["body"]
    if (marker != trigger["marker"] or not body.endswith(_comment(marker))
            or sha256(body.encode("utf-8")).hexdigest() != comment["body_sha256"]):
        raise DeliveryError("GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "The original Review comment binding is inconsistent")
    return body


def _result(remote, marker):
    return {
        "remote_id": remote["id"], "operation_marker": marker,
        "url": remote.get("html_url") or remote.get("browser_download_url"),
    }


def _safe_download_host(host):
    return bool(host) and (host.endswith(".githubusercontent.com")
                           or host.endswith(".blob.core.windows.net"))


class GitHubRoleIdentityError(DeliveryError, ControllerDeliveryError):
    """Keep role configuration failures compatible with adapter and controller callers."""

    def __init__(self):
        ValueError.__init__(self, "Configure a distinct GitHub App per role")
        self.code = "GITHUB_ROLE_IDENTITY_SHARED"
        self.details = {}


class GitHubAdapter:
    """Resolve installation tokens by reference through an external credential provider."""

    def __init__(self, owner, repo, *, identities, token_provider, transport=None, protection_reader=None,
                 identity_mode="distinct_role_apps"):
        if identity_mode not in ("distinct_role_apps", "shared_app"):
            raise DeliveryError("GITHUB_APP_CONFIG_INVALID", "Use distinct_role_apps or shared_app as identity_mode")
        configured_ids = [item.get("app_id") for item in identities.values() if item.get("app_id")]
        if identity_mode != "shared_app" and len(set(configured_ids)) != len(configured_ids):
            raise GitHubRoleIdentityError()
        self.owner = owner
        self.repo = repo
        self.identity_mode = identity_mode
        self._identities = identities
        self._token_provider = token_provider
        self._http = transport or _http
        self._protection_reader = protection_reader
        self._path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
        self._api = "https://api.github.com"

    @classmethod
    def for_repository_id(cls, repository_id, *, role, identities, token_provider, transport=None,
                          protection_reader=None, identity_mode="distinct_role_apps"):
        """Resolve the current canonical repository name with the scoped role App."""
        if type(repository_id) is not int or repository_id <= 0:
            raise DeliveryError("GITHUB_REPOSITORY_UNBOUND", "Expected a numeric GitHub repository ID")
        adapter = cls("", "", identities=identities, token_provider=token_provider, transport=transport,
                      identity_mode=identity_mode)
        facts = adapter._request(role, "GET", f"/repositories/{repository_id}")
        account = facts.get("owner") if isinstance(facts, dict) else None
        owner = account.get("login") if isinstance(account, dict) else None
        name = facts.get("name") if isinstance(facts, dict) else None
        if (
            not isinstance(owner, str) or not re.fullmatch(r"[A-Za-z0-9-]+", owner) or facts.get("id") != repository_id
            or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name in {".", ".."}
        ):
            raise DeliveryError("GITHUB_REPOSITORY_UNBOUND", "GitHub repository identity could not be verified")
        return cls(owner, name, identities=identities, token_provider=token_provider, transport=transport,
                   protection_reader=protection_reader, identity_mode=identity_mode)

    def _identity(self, role):
        identity = self._identities.get(role)
        if (role not in ROLE_PERMISSIONS or not identity or not identity.get("token_ref")
                or type(identity.get("app_id")) is not int or identity["app_id"] <= 0
                or type(identity.get("installation_id")) is not int or identity["installation_id"] <= 0):
            raise DeliveryError("GITHUB_ROLE_UNCONFIGURED", "Configure the named role App and installation",
                                role=role)
        return identity

    def lease_token(self, role):
        """Return a current scoped token for a Controller-owned HTTP transport."""
        identity = self._identity(role)
        token = self._token_provider(identity["token_ref"])
        if not isinstance(token, str) or not token or any(character.isspace() for character in token):
            raise DeliveryError("GITHUB_TOKEN_UNAVAILABLE", "No valid role installation token", role=role)
        return token

    def _headers(self, role, accept):
        token = self.lease_token(role)
        return {
            "Authorization": f"Bearer {token}", "Accept": accept,
            "X-GitHub-Api-Version": GITHUB_API_VERSION, "User-Agent": "CoCo",
        }

    def _request(self, role, method, path, *, payload=None, allowed=(200,), operation=None,
                 accept="application/vnd.github+json", upload=False, raw=False):
        headers = self._headers(role, accept)
        host = "https://uploads.github.com" if upload else self._api
        if isinstance(payload, bytes):
            body = payload
            headers["Content-Type"] = "application/octet-stream"
        elif payload is not None:
            body = json.dumps(payload, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        else:
            body = None
        try:
            status, response_headers, data = self._http(method, host + path, headers, body)
        except (OSError, URLError) as exc:
            code = "GITHUB_WRITE_UNKNOWN" if operation else "GITHUB_READ_UNAVAILABLE"
            raise DeliveryError(code, "GitHub request outcome is unavailable",
                                operation_marker=operation) from exc
        if status not in allowed:
            code = "GITHUB_WRITE_UNKNOWN" if operation and status >= 500 else "GITHUB_HTTP_ERROR"
            raise DeliveryError(code, "GitHub returned an unsuccessful response",
                                status=status, operation_marker=operation)
        if raw:
            return status, response_headers, data
        if status == 404:
            return None
        try:
            return json.loads(data)
        except (ValueError, UnicodeError) as exc:
            code = "GITHUB_WRITE_UNKNOWN" if operation else "GITHUB_RESPONSE_INVALID"
            raise DeliveryError(code, "GitHub response could not be decoded", operation_marker=operation) from exc

    def _get(self, role, suffix, *, missing=False):
        return self._request(role, "GET", self._path + suffix, allowed=(200, 404) if missing else (200,))

    def _pages(self, role, suffix, *, key=None, **params):
        page = 1
        while True:
            query = urlencode({**params, "per_page": 100, "page": page})
            response = self._get(role, f"{suffix}?{query}")
            values = response if key is None else response[key]
            yield from values
            if len(values) < 100:
                break
            page += 1

    def _download(self, role, suffix, *, accept):
        path = self._path + suffix
        status, headers, data = self._request(
            role, "GET", path, accept=accept, allowed=(200, 301, 302, 303, 307, 308),
            raw=True,
        )
        url = self._api + path
        for _ in range(5):
            if status == 200:
                return data
            location = headers.get("Location") or headers.get("location")
            if not location:
                break
            url = urljoin(url, location)
            target = urlsplit(url)
            if (target.scheme != "https" or target.username or target.password or target.port not in (None, 443)
                    or not _safe_download_host(target.hostname)):
                raise DeliveryError("GITHUB_DOWNLOAD_REDIRECT_INVALID", "GitHub download target is untrusted")
            try:
                status, headers, data = self._http("GET", url, {"User-Agent": "CoCo"}, None)
            except (OSError, URLError) as exc:
                raise DeliveryError("GITHUB_READ_UNAVAILABLE", "GitHub artifact download is unavailable") from exc
            if status not in {200, 301, 302, 303, 307, 308}:
                break
        raise DeliveryError("GITHUB_DOWNLOAD_FAILED", "GitHub did not return downloadable bytes", status=status)

    def _is_actor(self, role, remote, *, identity=None):
        if identity is None:
            identity = self._identities[role]
        app = remote.get("performed_via_github_app") or {}
        user = remote.get("user") or {}
        if not isinstance(app, dict) or not isinstance(user, dict):
            return False
        if app.get("id") is not None:
            return app["id"] == identity.get("app_id")
        return bool(identity.get("actor_login")) and user.get("login") == identity["actor_login"]

    def _pr(self, role, pr_number):
        return self._get(role, f"/pulls/{int(pr_number)}")

    def _repo_id(self, role):
        return self._get(role, "")["id"]

    def pull_request(self, role, pr_number):
        """Return the GitHub-bound PR identity, refs, and actual merge state."""
        pull = self._pr(role, pr_number)
        return {
            "number": pull["number"], "state": pull["state"], "draft": pull["draft"],
            "merged": pull["merged"], "merge_commit_sha": pull.get("merge_commit_sha"),
            "head_sha": pull["head"]["sha"], "head_ref": pull["head"]["ref"],
            "head_repository_id": pull["head"]["repo"]["id"] if pull["head"]["repo"] else None,
            "base_sha": pull["base"]["sha"], "base_ref": pull["base"]["ref"],
            "repository_id": pull["base"]["repo"]["id"], "repository_full_name": pull["base"]["repo"]["full_name"],
            "url": pull["html_url"], "changed_files": pull["changed_files"],
        }

    def serial_protection(self, target):
        """Read current classic branch protection using a separate read-only identity."""
        if self._protection_reader is None:
            raise DeliveryError("GITHUB_PROTECTION_READER_REQUIRED", "Configure independent branch protection read access")
        identity = self._identity("integrate")
        path = self._path + f"/branches/{quote(target, safe='')}/protection"
        protection = self._protection_reader(path, target, identity)
        checks = self._protection_reader(path + "/required_status_checks", target, identity)
        return {"app_id": identity["app_id"], "installation_id": identity["installation_id"],
                "protection": protection, "required_status_checks": checks}

    def active_branch_rules(self, target):
        return list(self._pages("integrate", f"/rules/branches/{quote(target, safe='')}"))

    def native_queue_protection(self, target):
        rules = self.active_branch_rules(target)
        identity = self._identity("integrate")
        if not identity.get("actor_login"):
            raise DeliveryError("GITHUB_QUEUE_APP_ACTOR_REQUIRED", "Configure the reader-visible Integrate App actor login")
        try:
            raw = self._queue_graphql(_QUEUE_PROTECTION, {"owner": self.owner, "repo": self.repo, "ref": f"refs/heads/{target}"})
        except DeliveryError:
            if not self._protection_reader:
                raise
            raw = {}
        ref = ((raw.get("repository") or {}).get("ref") or {})
        protection = ref.get("branchProtectionRule") or {}
        if ref.get("name") == target and ref.get("prefix") == "refs/heads/" and protection.get("requiresStatusChecks") is True:
            mapping = {"enforce_admins": "isAdminEnforced", "allow_deletions": "allowsDeletions",
                       "allow_force_pushes": "allowsForcePushes", "required_linear_history": "requiresLinearHistory"}
            facts = {"app_id": identity["app_id"], "installation_id": identity["installation_id"],
                     "protection": {key: {"enabled": protection.get(field)} for key, field in mapping.items()},
                     "required_status_checks": {"checks": [{"context": check["context"],
                         "app_id": (check.get("app") or {}).get("databaseId")}
                         for check in protection.get("requiredStatusChecks") or []]}}
        elif self._protection_reader:
            facts = self.serial_protection(target)
        else:
            raise DeliveryError("GITHUB_QUEUE_PROTECTION_UNVERIFIED", "GitHub did not expose the target's effective required checks")
        return {**facts, "actor_login": identity["actor_login"], "active_rules": rules}

    def candidate_review_protection(self, branch):
        """Read the exact ref's effective classic protection without an admin write."""
        try:
            raw = self._queue_graphql(_QUEUE_PROTECTION, {"owner": self.owner, "repo": self.repo,
                                                         "ref": f"refs/heads/{branch}"})
        except DeliveryError:
            if not self._protection_reader:
                raise
            raw = {}
        ref = ((raw.get("repository") or {}).get("ref") or {})
        rule = ref.get("branchProtectionRule") or {}
        if ref.get("name") == branch and ref.get("prefix") == "refs/heads/" and rule:
            return {"enforce_admins": rule.get("isAdminEnforced"), "allow_deletions": rule.get("allowsDeletions"),
                    "allow_force_pushes": rule.get("allowsForcePushes")}
        if not self._protection_reader:
            raise DeliveryError("CANDIDATE_REVIEW_PROTECTION_UNVERIFIED", "GitHub did not expose exact ref protection")
        raw = self.serial_protection(branch)["protection"]
        return {key: (raw.get(key) or {}).get("enabled")
                for key in ("enforce_admins", "allow_deletions", "allow_force_pushes")}

    def native_queue_actor_matches(self, protection, actor):
        if not isinstance(actor, dict) or actor.get("__typename") != "Bot":
            return False
        identity = self._identity("integrate")
        if any(identity.get(key) != protection[key] for key in ("app_id", "installation_id", "actor_login")):
            return False
        login = protection["actor_login"]
        user = self._request("integrate", "GET", f"/users/{quote(login, safe='')}", allowed=(200, 404))
        if not (isinstance(user, dict) and user.get("type") == "Bot" and user.get("login") == login
                and isinstance(user.get("node_id"), str) and user["node_id"].strip()
                and actor.get("id") == user["node_id"]):
            return False
        rest_id, graphql_id = user.get("id"), actor.get("databaseId")
        return (rest_id is None or graphql_id is None
                or (type(rest_id) is int and type(graphql_id) is int and rest_id == graphql_id > 0))

    def _queue_graphql(self, query, variables, *, operation=None):
        response = self._request("integrate", "POST", "/graphql",
                                 payload={"query": query, "variables": variables}, operation=operation)
        if not isinstance(response, dict) or response.get("errors") or not isinstance(response.get("data"), dict):
            if operation is not None:
                raise DeliveryError("GITHUB_WRITE_UNKNOWN", "GitHub did not return a complete native enqueue response")
            raise DeliveryError("GITHUB_QUEUE_READ_UNAVAILABLE", "GitHub did not expose the requested merge queue facts")
        return response["data"]

    def native_queue_entry(self, number):
        raw = self._queue_graphql(_QUEUE_QUERY, {"owner": self.owner, "repo": self.repo, "number": number})
        repository = raw.get("repository") or {}
        pr = repository.get("pullRequest") or {}
        queue = pr.get("mergeQueue") or {}
        entries = (queue.get("entries") or {}).get("nodes") or []
        repository_id = repository.get("fullDatabaseId")
        if isinstance(repository_id, str) and repository_id.isascii() and repository_id.isdecimal():
            repository_id = int(repository_id)
        return {"repository_id": repository_id, "pull_request_id": pr.get("id"),
                "number": pr.get("number"), "head_sha": pr.get("headRefOid"), "head_ref": pr.get("headRefName"),
                "target": pr.get("baseRefName"), "merged": pr.get("merged"), "closed": pr.get("closed"),
                "in_queue": pr.get("isInMergeQueue"), "enabled": pr.get("isMergeQueueEnabled"), "queue_id": queue.get("id"),
                "first_entry_id": entries[0].get("id") if entries else None, "entry": pr.get("mergeQueueEntry")}

    def enqueue_native_pull(self, pull_request_id, head_sha, operation):
        response = self._queue_graphql(_QUEUE_ENQUEUE, {"input": {
            "pullRequestId": pull_request_id, "expectedHeadOid": head_sha, "clientMutationId": operation, "jump": False,
        }}, operation=operation)
        enqueue = response.get("enqueuePullRequest")
        if (not isinstance(enqueue, dict) or enqueue.get("clientMutationId") != operation
                or not isinstance(enqueue.get("mergeQueueEntry"), dict)):
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "GitHub did not confirm the bound native enqueue request")
        return enqueue["mergeQueueEntry"]

    def native_enqueue_status(self, number, request_uuid, head_sha):
        response = self._get("integrate", f"/pulls/{int(number)}/merge-async/{quote(request_uuid, safe='')}", missing=True)
        return self._native_enqueue_receipt(response, head_sha, request_uuid) if response else None

    def _native_enqueue_receipt(self, response, head_sha, request_uuid):
        status = response.get("status") if isinstance(response, dict) else None
        if status not in {"pending", "enqueued", "failed", "merged"}:
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "GitHub did not return an asynchronous enqueue receipt")
        if status == "pending":
            details = response.get("details") or {}
            try:
                returned = str(UUID(details.get("uuid", "")))
            except (ValueError, AttributeError, TypeError):
                raise DeliveryError("GITHUB_WRITE_UNKNOWN", "GitHub enqueue request UUID is missing or invalid") from None
            if (details.get("expected_head_sha") != head_sha or details.get("merge_action") != "merge_queue"
                    or details.get("bypass_rules", False) is not False or request_uuid != returned):
                raise DeliveryError("GITHUB_WRITE_UNKNOWN", "GitHub enqueue receipt does not match the prepared request")
            request_uuid = returned
        return {"status": status, "request_uuid": request_uuid}

    def find_queue_check(self, *, name, head_sha, operation):
        identity = self._identity("integrate")
        checks = self._pages("integrate", f"/commits/{quote(head_sha, safe='')}/check-runs", key="check_runs", filter="all")
        matches = [item for item in checks if item.get("name") == name and item.get("head_sha") == head_sha
                   and (item.get("app") or {}).get("id") == identity["app_id"] and item.get("external_id") == operation]
        if len(matches) > 1:
            raise DeliveryError("GITHUB_OPERATION_CONFLICT", "Multiple GitHub Checks have the same queue operation identity")
        return self._queue_check_receipt(matches[0], name, head_sha, operation) if matches else None

    def _queue_check_receipt(self, check, name, head_sha, operation):
        app_id = self._identity("integrate")["app_id"]
        if (check.get("name"), check.get("head_sha"), check.get("external_id"), (check.get("app") or {}).get("id"),
            check.get("status"), check.get("conclusion")) != (name, head_sha, operation, app_id, "completed", "success"):
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "The exact Integrate App check result is unconfirmed",
                                operation_marker=operation)
        return {"id": check["id"], "name": name, "head_sha": head_sha, "external_id": operation, "app_id": app_id}

    def post_queue_check(self, *, name, head_sha, operation):
        check = self._request("integrate", "POST", self._path + "/check-runs", operation=operation, allowed=(201,),
                              payload={"name": name, "head_sha": head_sha, "external_id": operation,
                                       "status": "completed", "conclusion": "success"})
        return self._queue_check_receipt(check, name, head_sha, operation)

    def pull_files(self, role, pr_number):
        return [
            {"filename": item["filename"], "previous_filename": item.get("previous_filename"),
             "status": item["status"]}
            for item in self._pages(role, f"/pulls/{int(pr_number)}/files")
        ]

    def compare_diff(self, role, base_sha, head_sha):
        contrast = self._get(
            role, f"/compare/{quote(base_sha, safe='')}...{quote(head_sha, safe='')}",
        )
        files = contrast["files"]
        return {
            "base_sha": contrast["merge_base_commit"]["sha"],
            "head_sha": head_sha,
            "complete": len(files) < 300,
            "files": [{
                "filename": item["filename"], "previous_filename": item.get("previous_filename"),
                "status": item["status"],
            } for item in files],
        }

    def file_modes(self, role, sha, paths):
        tree_sha = self.commit_tree(role, sha)
        tree = self._get(role, f"/git/trees/{quote(tree_sha, safe='')}?recursive=1")
        if tree["truncated"]:
            raise DeliveryError("GITHUB_TREE_INCOMPLETE", "GitHub tree listing exceeded its completeness limits")
        return {item["path"]: item["mode"] for item in tree["tree"] if item["path"] in paths}

    def branch_sha(self, role, branch):
        return self._get(role, f"/branches/{quote(branch, safe='')}")["commit"]["sha"]

    def branch_head(self, role, branch):
        ref = self._get(role, f"/git/ref/heads/{quote(branch, safe='')}", missing=True)
        if ref is None:
            return None
        target = ref.get("object") if isinstance(ref, dict) else None
        sha = target.get("sha") if isinstance(target, dict) else None
        if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha)
                or ref.get("ref") != f"refs/heads/{branch}" or target.get("type") != "commit"):
            raise DeliveryError("GITHUB_REF_UNVERIFIED", "GitHub did not return the exact requested branch")
        return sha

    def commit_tree(self, role, sha):
        return self._get(role, f"/git/commits/{quote(sha, safe='')}")["tree"]["sha"]

    def commit_parents(self, role, sha):
        commit = self._get(role, f"/git/commits/{quote(sha, safe='')}")
        return [parent["sha"] for parent in commit["parents"]]

    def is_ancestor(self, role, ancestor, descendant):
        compare = self._get(role, f"/compare/{quote(ancestor, safe='')}...{quote(descendant, safe='')}")
        return compare["status"] in {"ahead", "identical"} and compare["merge_base_commit"]["sha"] == ancestor

    def check_runs(self, role, sha):
        return [
            {
                "id": run["id"], "name": run["name"], "head_sha": run["head_sha"],
                "status": run["status"], "conclusion": run["conclusion"],
                "app_id": (run.get("app") or {}).get("id"),
            }
            for run in self._pages(role, f"/commits/{quote(sha, safe='')}/check-runs",
                                   key="check_runs", filter="latest")
        ]

    def review_facts(self, role, pr_number):
        """Return raw submissions, inline findings, and issue comments with their provenance."""
        number = int(pr_number)
        pull = self._pr(role, number)
        return {
            "repository_id": pull["base"]["repo"]["id"], "pr_number": pull["number"],
            "head_sha": pull["head"]["sha"], "base_sha": pull["base"]["sha"],
            "reviews": list(self._pages(role, f"/pulls/{number}/reviews")),
            "review_comments": list(self._pages(role, f"/pulls/{number}/comments")),
            "issue_comments": list(self._pages(role, f"/issues/{number}/comments")),
        }

    def candidate_review_pull(self, role, number, binding):
        pull = self._pr(role, number)
        if (not isinstance(pull, dict) or not self._pull_matches_binding(
                pull, binding["head_ref"], binding["base_ref"], binding)
                or pull.get("number") != number or pull.get("id") != binding["remote_id"]
                or pull.get("state") != "open" or pull.get("merged") is not False or pull.get("draft") is not False
                or not isinstance(pull.get("body"), str) or not pull["body"].endswith(_comment(binding["open_marker"]))
                or not self._is_actor(role, pull, identity=binding["actor"])):
            raise DeliveryError("CANDIDATE_REVIEW_COMPARISON_CHANGED", "GitHub pull request differs from the recorded comparison")
        return {"number": number, "remote_id": pull["id"], "url": pull.get("html_url")}

    def pull_timeline(self, role, number):
        """Return the complete, minimally projected GitHub PR timeline."""
        events = []
        page = 1
        while True:
            values = self._get(role, f"/issues/{int(number)}/timeline?per_page=100&page={page}")
            if not isinstance(values, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("event"), str) or not item["event"].strip()
                for item in values
            ):
                raise DeliveryError("GITHUB_RESPONSE_INVALID", "GitHub returned a malformed pull request timeline")
            events.extend(item["event"] for item in values)
            if len(values) < 100:
                return events
            page += 1

    def review_evidence(self, role, pr_number, *, request, raw_facts, actor, trust):
        from .codex_review import completed_review

        return completed_review(raw_facts, issue_url=f"{self._api}{self._path}/issues/{pr_number}",
                                head_sha=raw_facts["head_sha"], actor=actor, trust=trust)

    def _review_comment(self, item, role, number, marker, trigger):
        if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0:
            return False
        if trigger is None:
            return (item.get("body") or "").endswith(_comment(marker)) and self._is_actor(role, item)
        user = item.get("user") or {}
        actor = trigger["actor"]
        return (item.get("body") == _review_request_body(marker, trigger)
                and item.get("issue_url") == self._api + self._path + f"/issues/{number}"
                and item.get("performed_via_github_app") is None
                and isinstance(user, dict) and user.get("type") == "User" and type(user.get("id")) is int
                and user["id"] == actor["id"] and user.get("login") == actor["login"])

    def reconcile_review_request(self, role, pr_number, marker, *, trigger=None):
        """Find a previously sent command from the identity bound to this attempt."""
        number = int(pr_number)
        found = [
            item for item in self._pages(role, f"/issues/{number}/comments")
            if self._review_comment(item, role, number, marker, trigger)
        ]
        if len(found) > 1:
            raise DeliveryError("GITHUB_OPERATION_CONFLICT", "Multiple review requests share the operation marker",
                                operation_marker=marker)
        return self._review_receipt(found[0], marker, trigger) if found else None

    @staticmethod
    def _review_receipt(comment, marker, trigger):
        result = _result(comment, marker)
        if trigger is not None:
            result["trigger_actor"] = {"kind": "github_user", "id": comment["user"]["id"], "login": comment["user"]["login"]}
            if snapshot := trigger.get("comment"):
                result.update({key: snapshot[key] for key in ("body_sha256", "prompt_sha256", "schema_sha256")})
        return result

    def ensure_review_request(self, role, pr_number, *, head_sha, policy_revision, attempt,
                              required_checks, tested_sha=None, reconcile_only=False, checkout_proof=None,
                              trigger=None, user_post=None):
        number = int(pr_number)
        repository_id = self._repo_id(role)
        marker = operation_marker(
            "review", repository_id=repository_id, pr_number=number, head_sha=head_sha,
            policy_revision=policy_revision, attempt=attempt,
        )
        if trigger is not None and (trigger["repository_id"] != repository_id
                                     or trigger["repository"] != f"{self.owner}/{self.repo}"
                                     or trigger["marker"] != marker):
            raise DeliveryError("GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "The persisted Review trigger does not match its repository")
        previous = self.reconcile_review_request(role, number, marker, trigger=trigger)
        if previous and not reconcile_only and (
            trigger and "comment" in trigger or checkout_proof and checkout_proof["binding"].get("phase_ref")
        ):
            raise DeliveryError("GITHUB_OPERATION_CONFLICT", "Review comment predates this dispatch")
        if previous or reconcile_only:
            return previous
        pull = self._pr(role, number)
        if pull["head"]["sha"] != head_sha or pull["state"] != "open":
            raise DeliveryError("GITHUB_PR_HEAD_CHANGED", "Review request no longer targets the open PR head")
        relationship = None
        if tested_sha and tested_sha != head_sha:
            if (pull.get("merge_commit_sha") != tested_sha
                    or self.commit_parents(role, tested_sha) != [pull["base"]["sha"], head_sha]):
                raise DeliveryError("CI_SHA_RELATIONSHIP_UNVERIFIED", "GitHub test-merge commit changed")
            relationship = {
                "kind": "test_merge", "target_sha": head_sha, "tested_sha": tested_sha,
                "base_sha": pull["base"]["sha"], "evidence_ref": pull["url"],
            }
        if checkout_proof:
            binding = checkout_proof["binding"]
            phase_ref = binding.get("phase_ref")
            if (binding["repository_id"] != self._repo_id(role) or not phase_ref and binding["pr_number"] != number
                    or binding["head_sha"] != head_sha or binding["base_sha"] != pull["base"]["sha"]
                    or binding["tested_sha"] != (tested_sha or head_sha)
                    or (pull["head"]["ref"] != phase_ref if phase_ref
                        else pull.get("merge_commit_sha") != binding["workflow_commits"][-1])):
                raise DeliveryError("CI_CHECKOUT_UNVERIFIED", "Checkout evidence no longer matches the current pull request")
            evaluate_checkout(required_checks, self.check_runs(role, checkout_proof["reported_sha"]), checkout_proof, binding)
        else:
            check_ci(head_sha, required_checks, self.check_runs(role, tested_sha or head_sha),
                     tested_sha=tested_sha, sha_relationship=relationship)
        current = self._pr(role, number)
        if (current["head"]["sha"] != head_sha or current["state"] != "open"
                or relationship and (current.get("merge_commit_sha") != tested_sha
                                     or current["base"]["sha"] != relationship["base_sha"])
                or checkout_proof and (current["base"]["sha"] != binding["base_sha"]
                                       or (current["head"]["ref"] != phase_ref if phase_ref
                                           else current.get("merge_commit_sha") != binding["workflow_commits"][-1]))):
            raise DeliveryError("GITHUB_PR_HEAD_CHANGED", "PR SHA relationship changed before the review request")
        body = _review_request_body(marker, trigger)
        if trigger is not None:
            if user_post is None:
                raise DeliveryError("GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "No verified Review trigger credential")
            if (current.get("number") != number or (current["base"].get("repo") or {}).get("id") != repository_id
                    or (current["head"].get("repo") or {}).get("id") != repository_id
                    or current["head"].get("ref") != trigger["head_ref"] or current["base"].get("ref") != trigger["base_ref"]):
                raise DeliveryError("GITHUB_PR_HEAD_CHANGED", "Review trigger no longer targets the bound pull request")
            if (checkout_proof and phase_ref and (self.branch_sha(role, trigger["head_ref"]) != head_sha
                                                  or self.branch_sha(role, trigger["base_ref"]) != binding["base_sha"])):
                raise DeliveryError("GITHUB_PR_HEAD_CHANGED", "Candidate refs moved before the Review trigger")
            comment = user_post(number, marker)
        else:
            comment = self._request(role, "POST", self._path + f"/issues/{number}/comments",
                                    payload={"body": body}, allowed=(201,), operation=marker)
        origin_matches = (self._review_comment(comment, role, number, marker, trigger)
                          if trigger is not None else self._is_actor(role, comment))
        if not origin_matches:
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "Review request actor could not be verified",
                                operation_marker=marker)
        return self._review_receipt(comment, marker, trigger)

    def _matching_pulls(self, role, head, base):
        return self._pages(role, "/pulls", head=f"{self.owner}:{head}", base=base, state="all")

    def pull_request_actor(self, role):
        identity = self._identity(role)
        return {"app_id": identity["app_id"], "actor_login": identity.get("actor_login")}

    @staticmethod
    def _pull_matches_binding(pull, head, base, binding):
        source, target = pull.get("head"), pull.get("base")
        if not isinstance(source, dict) or not isinstance(target, dict):
            return False
        source_repo, target_repo = source.get("repo"), target.get("repo")
        if not isinstance(source_repo, dict) or not isinstance(target_repo, dict):
            return False
        repository = binding["repository_id"]
        return (source.get("sha") == binding["head_sha"] and source.get("ref") == head and target.get("ref") == base
                and ("base_sha" not in binding or target.get("sha") == binding["base_sha"])
                and source_repo.get("id") == repository and target_repo.get("id") == repository
                and type(pull.get("id")) is int and pull["id"] > 0
                and type(pull.get("number")) is int and pull["number"] > 0)

    def reconcile_pull_request(self, role, *, head, base, marker, binding=None):
        matches = list(self._matching_pulls(role, head, base))
        if any(not isinstance(item, dict) for item in matches):
            raise DeliveryError("OPERATION_UNKNOWN", "GitHub returned invalid pull request evidence",
                                operation_marker=marker)
        actor = binding["actor"] if binding is not None else None
        found = [item for item in matches if isinstance(item.get("body"), str) and item["body"].endswith(_comment(marker))
                 and self._is_actor(role, item, identity=actor)]
        if len(found) > 1 or (not found and any(item.get("state") == "open" for item in matches)):
            raise DeliveryError("GITHUB_OPERATION_CONFLICT", "PR branch pair already has another operation",
                                operation_marker=marker)
        if not found:
            return None
        pull = found[0]
        if binding is not None and not self._pull_matches_binding(pull, head, base, binding):
            raise DeliveryError("OPERATION_UNKNOWN", "The original pull request head or repository is unconfirmed",
                                operation_marker=marker)
        return {**_result(pull, marker), "number": pull["number"]}

    def mark_pull_request_ready(self, intent, marker, *, reconcile_only):
        role = "test"
        pull = self._pr(role, intent["number"])
        node = pull.get("node_id")
        actor = self.pull_request_actor(role)
        if (actor != intent["actor"] or self._identity(role)["installation_id"] != intent["installation_id"]
                or not self._is_actor(role, pull, identity=actor)
                or not self._pull_matches_binding(pull, intent["head_ref"], intent["base_ref"], intent)
                or pull.get("id") != intent["remote_id"] or pull.get("number") != intent["number"]
                or not isinstance(node, str) or not node or pull.get("state") != "open" or pull.get("merged") is not False
                or type(pull.get("draft")) is not bool):
            raise DeliveryError("GITHUB_PR_HEAD_CHANGED", "Require the bound open Test App pull request and exact head")
        result = {"remote_id": pull["id"], "operation_marker": marker, "number": pull["number"],
                  "head_sha": intent["head_sha"], "draft": False}
        if pull["draft"] is False:
            return {**result, "evidence": "observed_ready"}
        if reconcile_only:
            return None
        query = """mutation Ready($input: MarkPullRequestReadyForReviewInput!) {
          markPullRequestReadyForReview(input: $input) {
            clientMutationId pullRequest { id number headRefOid baseRefName isDraft }
          }
        }"""
        response = self._request(role, "POST", "/graphql", payload={"query": query, "variables": {"input": {
            "pullRequestId": node, "clientMutationId": marker,
        }}}, operation=marker)
        data = response.get("data") if isinstance(response, dict) else None
        ready = data.get("markPullRequestReadyForReview") if isinstance(data, dict) else None
        expected = {"id": node, "number": intent["number"], "headRefOid": intent["head_sha"],
                    "baseRefName": intent["base_ref"], "isDraft": False}
        observed = ready.get("pullRequest") if isinstance(ready, dict) else None
        if (not isinstance(observed, dict) or response.get("errors") or ready.get("clientMutationId") != marker
                or observed.get("isDraft") is not False or type(observed.get("number")) is not int or observed != expected):
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "GitHub did not confirm readiness for the exact Test head")
        return {**result, "evidence": "test_app_ready_receipt"}

    def create_pull_request(self, role, *, task_id, agent_instance_id, attempt, head, base,
                            title, body, draft=False, reconcile_only=False, binding=None):
        marker = operation_marker(
            "pull", repository_id=self._repo_id(role), role=role, task_id=task_id,
            agent_instance_id=agent_instance_id, attempt=attempt, head=head, base=base,
        )
        previous = self.reconcile_pull_request(role, head=head, base=base, marker=marker, binding=binding)
        if previous or reconcile_only:
            return previous
        metadata = f"CoCo {role} task {task_id}, agent {agent_instance_id}, attempt {attempt}."
        return self._post_pull(role, head, base, title, f"{body}\n\n{metadata}", draft, marker, binding=binding)

    def _post_pull(self, role, head, base, title, body, draft, marker, *, binding=None):
        pull = self._request(
            role, "POST", self._path + "/pulls",
            payload={"head": head, "base": base, "title": title, "draft": draft,
                     "body": _with_marker(body, marker)},
            allowed=(201,), operation=marker,
        )
        actor = binding["actor"] if binding is not None else None
        if not isinstance(pull, dict) or not self._is_actor(role, pull, identity=actor):
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "PR actor could not be verified",
                                operation_marker=marker)
        if binding is not None and not self._pull_matches_binding(pull, head, base, binding):
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "PR head or repository could not be verified",
                                operation_marker=marker)
        return {**_result(pull, marker), "number": pull["number"]}

    def open_promotion_pull(self, *, head, base, head_sha, base_sha, candidate_id, marker, reconcile_only=False):
        existing = self.reconcile_pull_request("integrate", head=head, base=base, marker=marker)
        if existing or reconcile_only:
            return existing
        if self.branch_sha("integrate", base) != base_sha or self.branch_sha("integrate", head) != head_sha:
            raise DeliveryError("PROMOTION_PREFLIGHT_STALE", "Promotion source or frozen main base moved")
        return self._post_pull("integrate", head, base, f"Promote Candidate {candidate_id}",
                               f"CoCo Candidate {candidate_id} at {head_sha}.", False, marker)

    def open_candidate_review_pull(self, role, intent, marker, *, reconcile_only):
        head, base = intent["head_ref"], intent["base_ref"]
        existing = self.reconcile_pull_request(role, head=head, base=base, marker=marker, binding=intent)
        if reconcile_only:
            return existing
        if existing:
            raise DeliveryError("GITHUB_OPERATION_CONFLICT", "Candidate Review pull request predates this dispatch")
        if self.branch_sha(role, base) != intent["base_sha"] or self.branch_sha(role, head) != intent["head_sha"]:
            raise DeliveryError("GITHUB_PR_HEAD_CHANGED", "Main or phase moved before Candidate Review creation")
        candidate = intent["candidate_id"]
        return self._post_pull(role, head, base, f"Review Candidate {candidate}",
                               "Final source review. Promotion requires separate approval.",
                               False, marker, binding=intent)

    def artifact_files(self, role, artifact_id, *, source_commit, workflow_run_id):
        path = f"/actions/artifacts/{int(artifact_id)}"
        artifact = self._get(role, path)
        run = artifact.get("workflow_run") or {}
        if (artifact["expired"] or run.get("id") != workflow_run_id or run.get("head_sha") != source_commit):
            raise DeliveryError("GITHUB_ARTIFACT_UNVERIFIED", "Artifact is expired or is not from the frozen build")
        archive = self._download(role, path + "/zip", accept="application/vnd.github+json")
        expected = artifact.get("digest")
        if expected and expected != f"sha256:{sha256(archive).hexdigest()}":
            raise DeliveryError("ARTIFACT_BYTES_MISMATCH", "GitHub Actions archive digest differs")
        files = {}
        try:
            with ZipFile(BytesIO(archive)) as zipped:
                for info in zipped.infolist():
                    if info.is_dir():
                        continue
                    name = info.filename
                    if (name in files or "/" in name or "\\" in name or name in {"", ".", ".."}
                            or any(ord(ch) < 32 for ch in name)):
                        raise DeliveryError("GITHUB_ARTIFACT_LAYOUT_INVALID",
                                            "Expected unique installation files in the archive root")
                    files[name] = zipped.read(info)
        except BadZipFile as exc:
            raise DeliveryError("GITHUB_ARTIFACT_LAYOUT_INVALID", "GitHub artifact archive is invalid") from exc
        return files

    def artifact_metadata(self, role, artifact_id):
        return self._get(role, f"/actions/artifacts/{int(artifact_id)}")

    def workflow_attempt(self, role, workflow_run_id, run_attempt):
        return self._get(role, f"/actions/runs/{int(workflow_run_id)}/attempts/{int(run_attempt)}")

    def workflow_attempt_jobs(self, role, workflow_run_id, run_attempt):
        return list(self._pages(role, f"/actions/runs/{int(workflow_run_id)}/attempts/{int(run_attempt)}/jobs", key="jobs"))

    def workflow_blob(self, role, path, commit):
        item = self._get(role, f"/contents/{quote(path, safe='/')}?{urlencode({'ref': commit})}")
        return item.get("sha") if isinstance(item, dict) and item.get("type") == "file" and item.get("path") == path else None

    def checkout_evidence(self, role, binding, identity, *, run=None):
        return observe_checkout(self, role, binding, identity, run=run)

    def tag_commit(self, role, tag):
        ref = self._get(role, f"/git/ref/tags/{quote(tag, safe='')}", missing=True)
        if ref is None:
            return None
        obj = ref["object"]
        seen = set()
        while obj["type"] == "tag" and obj["sha"] not in seen:
            seen.add(obj["sha"])
            obj = self._get(role, f"/git/tags/{quote(obj['sha'], safe='')}")["object"]
        if obj["type"] != "commit":
            raise DeliveryError("GITHUB_TAG_CONFLICT", "Release tag does not resolve to a commit", tag=tag)
        return obj["sha"]

    def _release_marker(self, role, kind, **scope):
        if role != "integrate":
            raise DeliveryError("GITHUB_ROLE_FORBIDDEN", "Release operations require the Integrate App", role=role)
        return operation_marker(kind, repository_id=self._repo_id(role), **scope)

    def ensure_tag(self, role, tag, source_commit, *, reconcile_only=False):
        marker = self._release_marker(role, "tag", tag=tag, source_commit=source_commit)
        current = self.tag_commit(role, tag)
        if current and current != source_commit:
            raise DeliveryError("GITHUB_TAG_CONFLICT", "Existing tag points to different source", tag=tag)
        if not current and reconcile_only:
            return None
        if not current:
            self._request(
                role, "POST", self._path + "/git/refs",
                payload={"ref": f"refs/tags/{tag}", "sha": source_commit}, allowed=(201,), operation=marker,
            )
            if self.tag_commit(role, tag) != source_commit:
                raise DeliveryError("GITHUB_WRITE_UNKNOWN", "Created tag has not been verified", operation_marker=marker)
        return {"tag": tag, "source_commit": source_commit, "operation_marker": marker}

    def _release(self, role, tag):
        matches = [release for release in self._pages(role, "/releases") if release["tag_name"] == tag]
        if len(matches) > 1:
            raise DeliveryError("GITHUB_RELEASE_CONFLICT", "Multiple releases share the same tag", tag=tag)
        return matches[0] if matches else None

    def _asset_facts(self, role, asset, *, download=False):
        if asset["state"] != "uploaded":
            raise DeliveryError("GITHUB_ASSET_CONFLICT", "Release asset upload has not been verified",
                                asset_id=asset["id"])
        digest = asset.get("digest")
        if download or not digest:
            data = self._download(role, f"/releases/assets/{int(asset['id'])}", accept="application/octet-stream")
            computed = f"sha256:{sha256(data).hexdigest()}"
            if len(data) != asset["size"] or (digest and computed != digest):
                raise DeliveryError("GITHUB_ASSET_CONFLICT", "Downloaded release asset failed verification",
                                    asset_id=asset["id"])
            digest = computed
        if not digest.startswith("sha256:"):
            raise DeliveryError("GITHUB_ASSET_CONFLICT", "Release asset upload has not been verified",
                                asset_id=asset["id"])
        return {"sha256": digest.split(":", 1)[1], "size_bytes": asset["size"]}

    def _release_assets(self, role, release_id, *, download=False, include_ids=False):
        facts = {}
        for asset in self._pages(role, f"/releases/{int(release_id)}/assets"):
            name = asset["name"]
            if name in facts:
                raise DeliveryError("GITHUB_ASSET_CONFLICT", "Release has duplicate asset names", name=name)
            facts[name] = self._asset_facts(role, asset, download=download)
            if include_ids:
                facts[name]["asset_id"] = asset["id"]
        return facts

    def reconcile_release(self, role, tag, source_commit, *, candidate_digest, expected_assets=None):
        marker = self._release_marker(role, "draft", tag=tag, source_commit=source_commit,
                                      candidate_digest=candidate_digest)
        release = self._release(role, tag)
        if release is None:
            return None
        actual_tag = self.tag_commit(role, tag)
        if actual_tag != source_commit:
            raise DeliveryError("GITHUB_TAG_CONFLICT", "Release tag does not match the build source", tag=tag)
        actual = self._release_assets(role, release["id"])
        marker_matches = (release.get("body") or "").endswith(_comment(marker))
        assets_match = bool(expected_assets) and actual == expected_assets
        if not marker_matches and not assets_match:
            raise DeliveryError("GITHUB_RELEASE_CONFLICT", "Existing release cannot be bound to this candidate",
                                operation_marker=marker)
        if expected_assets is not None and (
            any(expected_assets.get(name) != facts for name, facts in actual.items())
            or not release["draft"] and not assets_match
        ):
            raise DeliveryError("GITHUB_ASSET_CONFLICT", "Existing release assets differ from the candidate",
                                operation_marker=marker)
        return {
            **_result(release, marker), "tag": tag, "draft": release["draft"],
            "source_commit": source_commit, "assets": actual,
        }

    def ensure_draft_release(self, role, tag, source_commit, *, candidate_digest, name, notes,
                             expected_assets=None, reconcile_only=False):
        previous = self.reconcile_release(role, tag, source_commit, candidate_digest=candidate_digest,
                                          expected_assets=expected_assets)
        if previous or reconcile_only:
            return previous
        if self.tag_commit(role, tag) != source_commit:
            raise DeliveryError("GITHUB_TAG_CONFLICT", "Create and verify the candidate tag before the draft")
        marker = self._release_marker(role, "draft", tag=tag, source_commit=source_commit,
                                      candidate_digest=candidate_digest)
        release = self._request(
            role, "POST", self._path + "/releases",
            payload={"tag_name": tag, "target_commitish": source_commit, "name": name,
                     "body": _with_marker(notes, marker), "draft": True}, allowed=(201,), operation=marker,
        )
        return {
            **_result(release, marker), "tag": tag, "draft": release["draft"],
            "source_commit": source_commit, "assets": {},
        }

    def reconcile_asset(self, role, release_id, name, expected, *, marker):
        matching = [
            asset for asset in self._pages(role, f"/releases/{int(release_id)}/assets")
            if asset["name"] == name
        ]
        if not matching:
            return None
        if len(matching) > 1 or self._asset_facts(role, matching[0]) != expected:
            raise DeliveryError("GITHUB_ASSET_CONFLICT", "Existing asset differs from the approved file", name=name)
        return {**_result(matching[0], marker), **expected}

    def ensure_asset(self, role, release_id, name, data, *, expected, reconcile_only=False):
        facts = {"sha256": sha256(data).hexdigest(), "size_bytes": len(data)}
        if facts != expected:
            raise DeliveryError("ARTIFACT_BYTES_MISMATCH", "Asset bytes must match the frozen Candidate", name=name)
        marker = self._release_marker(role, "asset", release_id=release_id, name=name, sha256=facts["sha256"])
        previous = self.reconcile_asset(role, release_id, name, expected, marker=marker)
        if previous or reconcile_only:
            return previous
        release = self._get(role, f"/releases/{int(release_id)}")
        if not release["draft"]:
            raise DeliveryError("GITHUB_RELEASE_CONFLICT", "Only a draft can receive new candidate assets")
        query = urlencode({"name": name, "label": marker})
        asset = self._request(
            role, "POST", self._path + f"/releases/{int(release_id)}/assets?{query}", payload=data,
            upload=True, allowed=(201,), operation=marker,
        )
        if asset["name"] != name or self._asset_facts(role, asset) != expected:
            raise DeliveryError("GITHUB_ASSET_CONFLICT", "Uploaded asset could not be verified", name=name)
        return {**_result(asset, marker), **facts}

    def publish_release(self, role, tag, *, release_gate, reconcile_only=False):
        if (release_gate.get("status") != "PASS" or not release_gate.get("authorization_ref")
                or not release_gate.get("main_commit") or not release_gate.get("assets")):
            raise DeliveryError("RELEASE_NOT_AUTHORIZED", "Require the passed Candidate release gate")
        if release_gate.get("release_tag") and release_gate["release_tag"] != tag:
            raise DeliveryError("GITHUB_TAG_CONFLICT", "Release tag differs from the frozen Candidate")
        marker = self._release_marker(role, "publish", tag=tag,
                                      candidate_digest=release_gate["candidate_digest"])
        release = self.reconcile_release(
            role, tag, release_gate["tag_commit"], candidate_digest=release_gate["candidate_digest"],
            expected_assets=release_gate["assets"],
        )
        if release is None:
            raise DeliveryError("GITHUB_RELEASE_MISSING", "The candidate draft has not been created", tag=tag)
        if release["assets"] != release_gate["assets"]:
            raise DeliveryError("GITHUB_ASSET_CONFLICT", "Every approved asset must be uploaded before publishing")
        if release["draft"] and not reconcile_only:
            ident = release["remote_id"]
            published = self._request(
                role, "PATCH", self._path + f"/releases/{ident}", payload={"draft": False},
                allowed=(200,), operation=marker,
            )
            if published["draft"] or published["id"] != ident or published["tag_name"] != tag:
                raise DeliveryError("GITHUB_WRITE_UNKNOWN", "Release publication is not yet verified",
                                    operation_marker=marker)
            release = {**release, "draft": False, "url": published.get("html_url")}
        return {**release, "operation_marker": marker}

    def verify_downloaded_assets(self, role, release_id, expected):
        actual = self._release_assets(role, release_id, download=True)
        if actual != expected:
            raise DeliveryError("GITHUB_ASSET_CONFLICT", "Downloaded assets differ from the approved files")
        return actual

    def published_release(self, role, release_id):
        release = self._get(role, f"/releases/{int(release_id)}")
        return {key: release.get(key) for key in ("id", "tag_name", "draft", "published_at")}

    def published_installation_assets(self, role, release_id):
        return self._release_assets(role, release_id, download=True, include_ids=True)
