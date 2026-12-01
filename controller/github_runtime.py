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
                          CANDIDATE_REVIEW_WRITES, GitHubFlow, PR_RECONCILE)
from .merge_queue import MergeQueueFlow, COMMANDS as QUEUE_COMMANDS, validate_queue_payload
from .permissions import require_supported_permission
from .pr_sync import READY, READY_RECONCILE, SYNC
from .release_flow import ReleaseFlow, COMMANDS as RELEASE_COMMANDS
from .serial_integration import SerialIntegration, COMMANDS as SERIAL_COMMANDS
from .storage import Store
from .verification import VerificationFlow, COMMANDS as VERIFICATION_COMMANDS, RETRY as VERIFICATION_RETRY, validate_verification_payload


def run_github(home, command, payload, caller):
    if command in QUEUE_COMMANDS:
        validate_queue_payload(command, payload)
    if command in VERIFICATION_COMMANDS:
        validate_verification_payload(command, payload)
    store = Store(home)
    dispatched_to_flow = False
    try:
        adapter = None
        if command not in {"report.validate", "release.status"}:
            project = store.get(payload["scope_id"], "project", payload["scope_id"])
            require_supported_permission(project)
        if command not in {"report.submit", "report.validate", "candidate.accept", "candidate.reject", "release.approve",
                           "release.request", "release.finalize", "release.status"}:
            configured = project["repository_id"]
            require(configured.isascii() and configured.isdecimal() and int(configured) > 0,
                    "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
            repository_id = int(configured)
            provider = InstallationTokenProvider(store.root / "github-apps.json")
            permissions = None
            if command == "release.smoke.observe":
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
            identities = provider.identities(repository_id, permissions_by_role=permissions)
            role = (store.get(payload["scope_id"], "task", payload["task_id"])["role"] if command in {"pr.open", PR_RECONCILE}
                    else "test" if command in {SYNC, READY, READY_RECONCILE}
                    else "integrate" if command in RELEASE_COMMANDS | SERIAL_COMMANDS | QUEUE_COMMANDS
                    | VERIFICATION_COMMANDS | CANDIDATE_REVIEW_COMMANDS else "leader")
            require(role in identities, "GITHUB_ROLE_UNCONFIGURED", "The project role App is not configured")
            protection_path = store.root / "github-protection-app.json"
            reader = None
            if command in {"pr.integrate", "promotion.prepare", "promotion.apply"} | QUEUE_COMMANDS:
                reader = branch_protection_reader(protection_path, repository_id)
            elif command in {"promotion.open", "promotion.open.reconcile", "candidate.freeze"} | CANDIDATE_REVIEW_COMMANDS:
                if protection_path.exists():
                    def reader(path, target, identity):
                        read = branch_protection_reader(protection_path, repository_id)
                        require(read is not None, "GITHUB_PROTECTION_READER_REQUIRED", "Configured protection reader is unavailable")
                        return read(path, target, identity)
            adapter = GitHubAdapter.for_repository_id(repository_id, role=role, identities=identities,
                                                       token_provider=provider, protection_reader=reader)
        # The outer job has its own idempotency key; remote operation replay is independent.
        inner = {**payload, "request_id": "github-flow:" + payload["request_id"]} if command not in {"report.validate", "release.status"} else payload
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
