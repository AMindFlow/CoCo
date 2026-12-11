"""Read the local configuration and optionally verify scoped GitHub access."""

from collections import Counter
from contextlib import closing
from pathlib import Path
import platform
import shlex
import sqlite3

from adapters.github import GitHubAdapter, ROLE_PERMISSIONS, role_app_permissions
from adapters.github_auth import InstallationTokenProvider

from .delivery import DeliveryError as GitHubError
from .errors import DeliveryError
from .home_security import inspect_private_home
from .permissions import permission_view, require_github_identity_mode
from .resources import READER_VERSIONS, ResourceManager
from .storage import Store


def resource_runtime_info(resources, resource_status=None):
    if isinstance(resource_status, dict):
        snapshot = resource_status.get("snapshot")
    elif resources is not None:
        with resources._lock:
            snapshot = resources._snapshot
    else:
        snapshot = None
    return {
        "resources_source": str(resources.source) if resources is not None else None,
        "resources_loaded": snapshot is not None,
        "configured_groups": sorted(snapshot["groups"]) if snapshot is not None else [],
    }


def runtime_info(store, *, resources=None, resource_status=None):
    schema = store.db.execute("PRAGMA user_version").fetchone()[0] if store is not None else None
    return {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "database_schema": schema,
        "platform": platform.system(),
        "permission_mode": "identity",
        "resource_readers": list(READER_VERSIONS),
        **resource_runtime_info(resources, resource_status),
    }


def _check(check_id, status, *, actor, reason, action, verify, **evidence):
    return {"check_id": check_id, "status": status, "actor": actor, "reason": reason,
            "action": action, "verify": verify, **evidence}


def _annotate_check(check):
    if check["check_id"].startswith("github."):
        return {**check, "stage": "remote_github", "required_for_local": False}
    return {**check, "stage": "local", "required_for_local": True}


def _resource_checks(resources, observed, *, home=None):
    home_arg = shlex.quote(str(home)) if home is not None else "<HOME>"
    bootstrap_cmd = (
        f"deliveryctl --home {home_arg} resources.bootstrap_local "
        "--payload '{\"scope_id\":\"authority\",\"request_id\":\"boot-1\"}'"
    )
    repair = {"actor": "local_operator", "action": "Repair the private resource configuration.",
              "verify": "Run resources.inspect_schema and check that the active configuration revision changes."}
    if resources is None:
        yield _check("resources.configuration", "MISSING", reason="No resource source was configured.", **repair)
        return
    loaded = resources.reload()
    snapshot = loaded["snapshot"]
    if diagnostic := loaded["diagnostic"]:
        yield _check("resources.configuration", "DEGRADED" if snapshot else "BLOCKED", reason=diagnostic["code"],
                     pointer=diagnostic.get("pointer"), last_valid_revision=loaded["configuration_revision"], **repair)
    if snapshot is None:
        return
    if not diagnostic:
        yield {"check_id": "resources.configuration", "status": "VERIFIED",
               "configuration_revision": snapshot["configuration_revision"], "schema": snapshot["source_schema"]}

    pools = [(group, role) for group, settings in snapshot["groups"].items()
             for role in settings["pool"]]
    if not pools:
        yield _check("resources.pools", "MISSING", actor="local_operator", reason="No role pools are configured.",
                     action="Configure the roles to be dispatched in a resource group.",
                     verify="Run resources.diagnose for each configured group and role.")
    for group, role in pools:
        report = resources.diagnose(role, [group], snapshot_status=loaded)
        facts = {"config_group": group, "role": role, "candidate_count": len(report["candidates"]),
                 "exclusion_counts": dict(Counter(entry["basis"] for entry in report["excluded_candidates"]))}
        if report["candidates"]:
            yield {"check_id": "resources.pool", "status": "EXPECTED_AVAILABLE", **facts}
        else:
            yield _check(
                "resources.pool",
                "BLOCKED",
                actor="local_operator",
                reason="No expected-available candidate.",
                action=(
                    f"Run `{bootstrap_cmd}` (scope_id='authority') to probe installed local CLIs and publish "
                    "HOST_EXPOSED observations, or check disabled/failure states for this role."
                ),
                verify="Run resources.bootstrap_local with scope_id='authority', then run resources.diagnose to confirm a usable candidate.",
                suggested_command=bootstrap_cmd,
                **facts,
            )

    for harness in sorted({option["entry"]["harness"] for option in snapshot["options"].values() if option["enabled"]}):
        if harness in observed:
            record = observed[harness]
            yield {"check_id": "harness.binding", "status": "OBSERVED", "harness": harness, "family": record["family"],
                   "version": record["version"], "observed_at": record["observed_at"]}
        else:
            yield _check(
                "harness.binding",
                "UNVERIFIED",
                actor="harness_operator",
                reason="No local Harness identity observation.",
                action=(
                    f"Run `{bootstrap_cmd}` (scope_id='authority') to observe installed local CLIs, "
                    "or inspect the actual host/CLI and record it via harness.observe with scope_id='authority'."
                ),
                verify="Run resources.bootstrap_local or harness.observe with scope_id='authority' and re-run doctor.",
                suggested_command=bootstrap_cmd,
                harness=harness,
            )


def _missing_permissions(required, granted):
    return {name: level for name, level in required.items() if granted.get(name) not in (level, "write", "admin")}


def _github_role_failure(provider, role, required, error):
    evidence = {"role": role}
    if error.code in {"GITHUB_TOKEN_REQUEST_FAILED", "GITHUB_APP_AUTH_REJECTED", "GITHUB_TOKEN_SCOPE_UNCONFIRMED"}:
        try:
            installed = provider.installation_permissions(role)
        except GitHubError as observation:
            evidence["installation_observation"] = observation.code
        else:
            missing = _missing_permissions(required, installed["permissions"])
            if missing:
                return _check("github.app", "BLOCKED", actor="repository_admin",
                    reason="GITHUB_INSTALLATION_PERMISSIONS_MISSING", missing_permissions=missing,
                    app_id=installed["app_id"], installation_id=installed["installation_id"],
                    installation_settings=installed.get("installation_settings"), token_error=error.code, **evidence,
                    action="Accept a pending permission update in the installation settings, or ask the App owner to request it.",
                    verify="Run doctor with verify_github and confirm the role can access the bound repository.")
    return _check("github.app", "BLOCKED", actor="repository_admin", reason=error.code, **evidence,
                  action="Inspect the configured App installation and its repository access.",
                  verify="Run doctor with verify_github on the bound project.")


def _github_checks(config, project, verify_remote):
    repo = project["repository_id"] if project else ""
    repository_id = int(repo) if repo.isascii() and repo.isdecimal() and len(repo) <= 20 else 0
    repository_id = repository_id or None
    scope_check = {"actor": "repository_admin", "action": "Bind the project to its numeric GitHub repository ID.",
                   "verify": "Run doctor with verify_github after the repository and role Apps are configured."}
    if project and repository_id is None:
        yield _check("github.repository", "MISSING", reason="Project has no numeric GitHub repository ID.", **scope_check)

    app_setup = {"actor": "repository_admin", "action": "Register and install the distinct role Apps, then configure the private role App file.",
                 "verify": "Run setup.github_apps for the role manifest and doctor with verify_github on the project."}
    provider = None
    if not config.is_file():
        yield _check("github.apps", "MISSING", reason="Private role App configuration is absent.",
                     roles=list(ROLE_PERMISSIONS), **app_setup)
    else:
        try:
            provider = InstallationTokenProvider(config)
        except GitHubError as error:
            yield _check("github.apps", "BLOCKED", reason=error.code, **app_setup)

    authenticated = None
    if provider and project:
        identity_mode = getattr(provider, "identity_mode", "distinct_role_apps")
        try:
            require_github_identity_mode(project, identity_mode)
        except DeliveryError as error:
            yield _check("github.apps", "BLOCKED", reason=error.code, **app_setup)
            provider = None
    if provider:
        identity_mode = getattr(provider, "identity_mode", "distinct_role_apps")
        mode = {"identity_mode": identity_mode} if identity_mode == "shared_app" else {}
        configured = provider.configuration_summary(repository_id)
        for role in ROLE_PERMISSIONS:
            required = role_app_permissions(role)
            app = configured.get(role)
            permissions = app["permissions"] if app else {}
            insufficient = _missing_permissions(required, permissions)
            if not app or insufficient or app["repository_bound"] is False:
                reason = ("Role App is absent." if not app else "Role App is outside the repository scope."
                          if app["repository_bound"] is False else "Role App lacks permissions from its manifest.")
                yield _check("github.app", "MISSING", reason=reason, role=role, required_permissions=required,
                             insufficient_permissions=insufficient, **app_setup)
            elif verify_remote and repository_id is not None:
                try:
                    identities = provider.identities(repository_id, permissions_by_role={role: required})
                    adapter = GitHubAdapter.for_repository_id(repository_id, role=role, identities=identities,
                                                              token_provider=provider, **mode)
                except GitHubError as error:
                    yield _github_role_failure(provider, role, required, error)
                else:
                    authenticated = authenticated or (adapter, role)
                    yield {"check_id": "github.app", "status": "VERIFIED", "role": role, "repository_id": repository_id}
            else:
                yield _check("github.app", "CONFIGURED", reason="Role configuration was checked locally.", role=role,
                             authentication="UNVERIFIED", actor="repository_admin",
                             action="Verify the existing installation and its repository access.",
                             verify="Run doctor with verify_github on the bound project.")

    if not project:
        return
    if authenticated:
        adapter, role = authenticated
        try:
            head = adapter.branch_head(role, project["target_branch"].removeprefix("refs/heads/"))
        except GitHubError as error:
            yield _check("github.target_branch", "BLOCKED", reason=error.code, **scope_check)
        else:
            if head:
                yield {"check_id": "github.target_branch", "status": "VERIFIED", "head_sha": head}
            else:
                yield _check("github.target_branch", "MISSING", reason="The project target branch was not found.",
                             actor="repository_admin", action="Provision the intended protected target branch.",
                             verify="Run doctor with verify_github and confirm the target branch head.")
    elif repository_id is not None:
        yield _check("github.target_branch", "UNVERIFIED", reason="There is no authenticated target branch read.",
                     actor="repository_admin", action="Configure a role App with access to the bound repository.",
                     verify="Run doctor with verify_github and confirm the target branch head.")

    policy = project["policy"].get("github")
    policy = policy if isinstance(policy, dict) else {}
    checks = policy.get("pre_review_checks")
    checks = checks if isinstance(checks, dict) else {}
    missing = [key for key in ("review_actor", "review_policy_revision") if not policy.get(key)]
    missing.extend("pre_review_checks." + role for role in ("test", "develop")
                   if not isinstance(checks.get(role), list) or not checks[role])
    if missing:
        yield _check("github.pr_policy", "MISSING", actor="repository_admin", reason="Required check or Review policy is incomplete.",
                     action="Set the required check names, trusted review actor, and review policy revision.",
                     verify="Observe the required checks and a trusted completed Review on a disposable PR head.",
                     missing=missing)
    else:
        yield {"check_id": "github.pr_policy", "status": "CONFIGURED"}
    yield _check("github.remote_gates", "UNVERIFIED", actor="repository_admin",
                 reason="A reachable repository or branch establishes access only.",
                 action="Configure protection, required CI, independent Review and the approved integration strategy.",
                 verify="Verify branch protection in GitHub and exercise the project gates on the exact test PR head.")


def run_doctor(home, scope, resource_source, last_valid, *, verify_github):
    from .core import Controller
    home = Path(home)
    try:
        report = inspect_private_home(home)
    except DeliveryError as error:
        if error.code not in {"HOME_TCC_RESTRICTED", "HOME_PATHS_POLICY_INVALID"}:
            raise
        details = dict(error.details)
        action = details.pop("recoverable_action", str(error))
        checks = [_check("authority.home", "BLOCKED", actor="local_operator", reason=error.code, action=action,
                         verify="Run doctor and confirm authority.home is VERIFIED.", **details)]
        return {"scope_id": scope, "runtime": runtime_info(None), "checks": [_annotate_check(check) for check in checks]}
    modes = {"actual_mode": report["actual_mode"], "expected_mode": report["expected_mode"]}
    if report["valid"]:
        checks = [{"check_id": "authority.home", "status": "VERIFIED", **modes}]
    else:
        checks = [_check("authority.home", "BLOCKED", actor="local_operator", reason="HOME_NOT_PRIVATE",
                         action=report["recoverable_action"]
                         or "Restrict the state directory permissions with chmod 0700 on COCO_HOME.",
                         verify="Run doctor and confirm authority.home is VERIFIED.", **modes)]
    resources = ResourceManager(resource_source) if resource_source is not None else None
    if resources is not None and last_valid is not None and last_valid["snapshot"] is not None:
        resources.restore(last_valid["snapshot"], last_valid["last_successful_load_at"])
    project, observed = None, {}
    if report["valid"] or (not report["is_symlink"] and home.is_dir()):
        with closing(Store(home)) as store:
            project = store.get(scope, "project", scope) if scope != "authority" else None
            observed = {item["harness"]: item for item in store.find("authority", "harness")}
            if resources is not None:
                Controller.restore_resource_observations(store, resources)
            runtime = runtime_info(store)
    else:
        runtime = runtime_info(None)
    checks.extend(_resource_checks(resources, observed, home=home))
    runtime.update(resource_runtime_info(resources))
    if project is not None:
        permission = permission_view(project)
        runtime.update(permission)
        if permission["permission_status"] != "SUPPORTED":
            checks.append(_check("project.permission_mode", "BLOCKED", actor="local_operator",
                reason=permission["permission_status"], action="Resolve the project permission policy before requesting write access.",
                verify="Run doctor again and confirm the project is configured for an approved supported mode.", **permission))
            verify_github = False
        else:
            checks.append({"check_id": "project.permission_mode", "status": "VERIFIED", **permission})
    if report["is_symlink"]:
        checks.append(_check("github.apps", "BLOCKED", actor="local_operator", reason="HOME_NOT_PRIVATE",
                             action=report["recoverable_action"]
                             or "Replace the symlink with a local owner-only directory and run chmod 0700 on COCO_HOME.",
                             verify="Run doctor after replacing the symlinked COCO_HOME with a private 0700 directory."))
    else:
        checks.extend(_github_checks(home / "github-apps.json", project, verify_github))
    return {"scope_id": scope, "runtime": runtime, "checks": [_annotate_check(check) for check in checks]}
