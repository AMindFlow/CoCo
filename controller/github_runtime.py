"""Connect persisted project jobs to repository-scoped GitHub App identities."""
from functools import partial
from os.path import lexists

from adapters.github import GitHubAdapter
from adapters.github_auth import InstallationTokenProvider, branch_protection_reader
from adapters.github_review_trigger import ReviewUserTrigger

from . import delivery
from .errors import DeliveryError, require
from .git_push import _push_git
from .github_flow import (CANDIDATE_REVIEW_COMMANDS, CANDIDATE_REVIEW_OPEN, CANDIDATE_REVIEW_REQUEST,
                          CANDIDATE_REVIEW_WRITES, GitHubFlow, PR_RECONCILE, authorize_capabilities)
from .merge_queue import MergeQueueFlow, COMMANDS as QUEUE_COMMANDS, validate_queue_payload
from .permissions import require_distinct_role_apps, require_github_identity_mode, require_supported_permission
from .pr_sync import READY, READY_RECONCILE, SYNC
from .release_flow import ReleaseFlow, COMMANDS as RELEASE_COMMANDS
from .serial_integration import SerialIntegration, COMMANDS as SERIAL_COMMANDS
from .storage import Store
from .verification import VerificationFlow, COMMANDS as VERIFICATION_COMMANDS, RETRY as VERIFICATION_RETRY, validate_verification_payload


def run_github(home, command, payload, caller):
    capabilities = command == "github.capabilities"
    if capabilities or command == "pr.complete_ready":
        authorize_capabilities(payload.get("scope_id"), caller)
    if command in QUEUE_COMMANDS:
        validate_queue_payload(command, payload)
    if command in VERIFICATION_COMMANDS:
        validate_verification_payload(command, payload)
    store = Store(home)
    dispatched_to_flow = False
    try:
        adapter = None
        app_config = store.root / "github-apps.json"
        distinct_only = command in (RELEASE_COMMANDS | CANDIDATE_REVIEW_COMMANDS | QUEUE_COMMANDS
                                    | {"candidate.freeze", "promotion.apply", "promotion.apply.reconcile"})
        if command != "report.validate":
            project = store.get(payload["scope_id"], "project", payload["scope_id"])
            if distinct_only:
                require_distinct_role_apps(project, "distinct_role_apps")
            if command != "release.status" and not capabilities:
                require_supported_permission(project)
        if command not in {"report.submit", "report.validate", "candidate.accept", "candidate.reject", "release.approve",
                           "release.request", "release.finalize", "release.status"}:
            configured = project["repository_id"]
            require(configured.isascii() and configured.isdecimal() and int(configured) > 0,
                    "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
            repository_id = int(configured)
            provider = InstallationTokenProvider(app_config)
            identity_mode = getattr(provider, "identity_mode", "distinct_role_apps")
            if distinct_only:
                require_distinct_role_apps(project, identity_mode)
            elif not capabilities:
                require_github_identity_mode(project, identity_mode)
            permissions = None
            if capabilities:
                permissions = {"integrate": {"contents": "read"}}
            elif command == "release.smoke.observe":
                permissions = {"integrate": {"contents": "read", "actions": "read"}}
            elif command in {SYNC, READY, READY_RECONCILE}:
                permissions = {"test": {"contents": "read", "pull_requests": "write" if command == READY else "read"}}
            elif command in QUEUE_COMMANDS:
                permissions = {"integrate": {"contents": "write", "pull_requests": "write", "actions": "read",
                                            "checks": "write", "merge_queues": "write"}}
            elif command in VERIFICATION_COMMANDS:
                grants = {"contents": "read", "pull_requests": "read"}
                if command in {"verification.prepare", VERIFICATION_RETRY}:
                    grants["contents"] = "write"
                elif command == "verification.observe":
                    grants.update(actions="read", checks="read")
                permissions = {"integrate": grants}
            elif command in CANDIDATE_REVIEW_COMMANDS:
                grants = {"contents": "read", "pull_requests": "write" if command == CANDIDATE_REVIEW_OPEN else "read"}
                if command == CANDIDATE_REVIEW_REQUEST:
                    grants.update(actions="read", checks="read")
                permissions = {"integrate": grants}
            role = (store.get(payload["scope_id"], "task", payload["task_id"])["role"]
                    if command in {"pr.open", PR_RECONCILE, "pr.complete_ready"}
                    else "test" if command in {SYNC, READY, READY_RECONCILE}
                    else "integrate" if capabilities or command in RELEASE_COMMANDS | SERIAL_COMMANDS | QUEUE_COMMANDS
                    | VERIFICATION_COMMANDS | CANDIDATE_REVIEW_COMMANDS else "leader")
            if command == "pr.complete_ready":
                permissions = {role: {"contents": "read", "pull_requests": "read", "checks": "read"}}
            identities = provider.identities(repository_id, permissions_by_role=permissions)
            require(role in identities, "GITHUB_ROLE_UNCONFIGURED", "The project role App is not configured")
            protection_path = store.root / "github-protection-app.json"
            reader = None
            if (capabilities and protection_path.exists()
                    or command in {"pr.integrate", "promotion.prepare", "promotion.apply"} | QUEUE_COMMANDS):
                reader = branch_protection_reader(protection_path, repository_id)
            elif command in {"promotion.open", "promotion.open.reconcile", "candidate.freeze"} | CANDIDATE_REVIEW_COMMANDS:
                if protection_path.exists():
                    def reader(path, target, identity):
                        read = branch_protection_reader(protection_path, repository_id)
                        require(read is not None, "GITHUB_PROTECTION_READER_REQUIRED", "Configured protection reader is unavailable")
                        return read(path, target, identity)
            mode = {"identity_mode": identity_mode} if identity_mode == "shared_app" else {}
            adapter = GitHubAdapter.for_repository_id(repository_id, role=role, identities=identities,
                                                       token_provider=provider, protection_reader=reader, **mode)
            if distinct_only:
                require_distinct_role_apps(project, getattr(adapter, "identity_mode", "distinct_role_apps"))
        elif distinct_only and lexists(app_config):
            provider = InstallationTokenProvider(app_config)
            require_distinct_role_apps(project, getattr(provider, "identity_mode", "distinct_role_apps"))
        # The outer job has its own idempotency key; remote operation replay is independent.
        inner = payload if command in {"report.validate", "release.status", "github.capabilities"} else {
            **payload, "request_id": "github-flow:" + payload["request_id"],
        }
        dispatched_to_flow = True
        if command in QUEUE_COMMANDS:
            return MergeQueueFlow(store, adapter).execute(command, inner, caller)
        if command in SERIAL_COMMANDS:
            return SerialIntegration(store, adapter).execute(command, inner, caller)
        if command in {"verification.prepare", VERIFICATION_RETRY}:
            push = partial(_push_git, proxy_url=provider.git_https_proxy)
            return VerificationFlow(store, adapter, push_git=push).execute(command, inner, caller)
        if command in VERIFICATION_COMMANDS:
            return VerificationFlow(store, adapter).execute(command, inner, caller)
        trigger_path = store.root / "github-review-trigger.json"
        trigger = (ReviewUserTrigger(trigger_path)
                   if command in {"review.request", CANDIDATE_REVIEW_REQUEST} and lexists(trigger_path) else None)
        flow = ReleaseFlow(store, adapter) if command in RELEASE_COMMANDS else GitHubFlow(store, adapter, review_trigger=trigger)
        return flow.execute(command, inner, caller)
    except (DeliveryError, delivery.DeliveryError) as exc:
        if (not dispatched_to_flow and command in SERIAL_COMMANDS | CANDIDATE_REVIEW_WRITES
                | {"promotion.open", "promotion.open.reconcile", "review.request", READY}
                and "operation_status" not in exc.details and exc.code != "OPERATION_UNKNOWN"):
            raise DeliveryError(exc.code, str(exc), details={**exc.details, "operation_status": "REJECTED"}) from None
        raise
    finally:
        store.close()
