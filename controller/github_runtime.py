"""Connect persisted project jobs to repository-scoped GitHub App identities."""
from adapters.github import GitHubAdapter
from adapters.github_auth import InstallationTokenProvider, branch_protection_reader

from . import delivery
from .errors import DeliveryError, require
from .github_flow import GitHubFlow
from .release_flow import ReleaseFlow, COMMANDS as RELEASE_COMMANDS
from .serial_integration import SerialIntegration, COMMANDS as SERIAL_COMMANDS
from .storage import Store


def run_github(home, command, payload, caller):
    store = Store(home)
    dispatched_to_flow = False
    try:
        adapter = None
        if command not in {"report.submit", "report.validate", "candidate.accept", "candidate.reject", "release.approve",
                           "release.request", "release.finalize", "release.status"}:
            project = store.get(payload["scope_id"], "project", payload["scope_id"])
            configured = project["repository_id"]
            require(configured.isascii() and configured.isdecimal() and int(configured) > 0,
                    "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
            repository_id = int(configured)
            provider = InstallationTokenProvider(store.root / "github-apps.json")
            smoke_permissions = {"integrate": {"contents": "read", "actions": "read"}}
            identities = provider.identities(repository_id,
                permissions_by_role=smoke_permissions if command == "release.smoke.observe" else None)
            role = (store.get(payload["scope_id"], "task", payload["task_id"])["role"] if command == "pr.open"
                    else "integrate" if command in RELEASE_COMMANDS | SERIAL_COMMANDS else "leader")
            require(role in identities, "GITHUB_ROLE_UNCONFIGURED", "The project role App is not configured")
            reader = (branch_protection_reader(store.root / "github-protection-app.json", repository_id)
                      if command in {"pr.integrate", "promotion.prepare", "promotion.apply"} else None)
            adapter = GitHubAdapter.for_repository_id(repository_id, role=role, identities=identities,
                                                       token_provider=provider, protection_reader=reader)
        # The outer job has its own idempotency key; remote operation replay is independent.
        inner = {**payload, "request_id": "github-flow:" + payload["request_id"]} if command not in {"report.validate", "release.status"} else payload
        dispatched_to_flow = True
        if command in SERIAL_COMMANDS:
            return SerialIntegration(store, adapter).execute(command, inner, caller)
        flow = ReleaseFlow(store, adapter) if command in RELEASE_COMMANDS else GitHubFlow(store, adapter)
        return flow.execute(command, inner, caller)
    except (DeliveryError, delivery.DeliveryError) as exc:
        if (not dispatched_to_flow and command in SERIAL_COMMANDS | {"promotion.open", "promotion.open.reconcile"}
                and "operation_status" not in exc.details and exc.code != "OPERATION_UNKNOWN"):
            raise DeliveryError(exc.code, str(exc), details={**exc.details, "operation_status": "REJECTED"}) from None
        raise
    finally:
        store.close()
