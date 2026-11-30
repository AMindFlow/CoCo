"""Connect persisted project jobs to repository-scoped GitHub App identities."""
from adapters.github import GitHubAdapter, GITHUB_API_VERSION, _http
from adapters.github_auth import InstallationTokenProvider
import json

from .errors import require
from .github_flow import GitHubFlow
from .release_flow import ReleaseFlow, COMMANDS as RELEASE_COMMANDS
from .storage import Store


def run_github(home, command, payload, caller):
    store = Store(home)
    try:
        adapter = None
        if command not in {"report.submit", "report.validate", "candidate.accept", "candidate.reject", "release.approve",
                           "release.request", "release.finalize", "release.status"}:
            project = store.get(payload["scope_id"], "project", payload["scope_id"])
            repository_id = project["repository_id"]
            require(repository_id.isdecimal(), "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
            provider = InstallationTokenProvider(store.root / "github-apps.json")
            identities = provider.identities(int(repository_id))
            role = (store.get(payload["scope_id"], "task", payload["task_id"])["role"] if command == "pr.open"
                    else "integrate" if command in RELEASE_COMMANDS else "leader")
            require(role in identities, "GITHUB_ROLE_UNCONFIGURED", "The project role App is not configured")
            token = provider(identities[role]["token_ref"])
            status, _, body = _http("GET", "https://api.github.com/repositories/" + repository_id,
                {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": GITHUB_API_VERSION, "User-Agent": "CoCo"}, None)
            require(status == 200, "GITHUB_READ_UNAVAILABLE", "Cannot resolve the bound GitHub repository")
            repository = json.loads(body)
            require(repository["id"] == int(repository_id), "GITHUB_REPOSITORY_UNBOUND", "Repository identity changed")
            adapter = GitHubAdapter(repository["owner"]["login"], repository["name"],
                                    identities=identities, token_provider=provider)
        # The outer job has its own idempotency key; remote operation replay is independent.
        inner = {**payload, "request_id": "github-flow:" + payload["request_id"]} if command not in {"report.validate", "release.status"} else payload
        flow = ReleaseFlow(store, adapter) if command in RELEASE_COMMANDS else GitHubFlow(store, adapter)
        return flow.execute(command, inner, caller)
    finally:
        store.close()
