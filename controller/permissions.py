"""Resolve the configured permission mode before issuing write credentials."""

from .errors import require


_IDENTITY_BOUNDARY = (
    "Role Apps issue short-lived, repository-scoped write credentials. "
    "CoCo checks task paths before task branch pushes and PR integration. "
    "GitHub enforces the configured branch protections. "
    "Same-user filesystem access and task path checks are soft constraints."
)
_BLOCKED_BOUNDARY = (
    "CoCo blocks new project credentials and GitHub writes. "
    "Previously issued GitHub credentials may remain active until expiry."
)


def permission_view(project):
    policy = project.get("policy", {})
    if not isinstance(policy, dict):
        return {"permission_mode": None, "permission_status": "INPUT_INVALID", "permission_boundary": _BLOCKED_BOUNDARY}
    github = policy.get("github") if isinstance(policy.get("github"), dict) else {}
    shared = github.get("identity_mode") == "shared_app"
    if shared:
        require(github.get("delivery_tier", "tier3") == "tier2_standard_pr", "GITHUB_ROLE_IDENTITY_SHARED",
                "shared_app identity_mode is only allowed under tier2_standard_pr")
    selected = policy.get("permissions", {})
    modes = [selected.get("mode", "identity") if isinstance(selected, dict) else None, policy.get("permission_mode", "identity"),
             project.get("permission_mode", "identity")]
    if "brokered" in modes:
        return {"permission_mode": "brokered", "permission_status": "CAPABILITY_UNSUPPORTED",
                "permission_boundary": _BLOCKED_BOUNDARY}
    if (not isinstance(selected, dict) or selected.keys() - {"mode"}
            or any(not isinstance(mode, str) or not mode.strip() for mode in modes)):
        return {"permission_mode": None, "permission_status": "INPUT_INVALID", "permission_boundary": _BLOCKED_BOUNDARY}
    if any(mode != "identity" for mode in modes):
        return {"permission_mode": None, "permission_status": "CAPABILITY_UNSUPPORTED",
                "permission_boundary": _BLOCKED_BOUNDARY}
    boundary = _IDENTITY_BOUNDARY
    if (project.get("authority_status") in {"RECOVERY_READ_ONLY", "RELINQUISHED"}
            or project.get("control_status") == "RECOVERY_READ_ONLY"):
        boundary += " " + _BLOCKED_BOUNDARY
    if shared:
        boundary += " Shared GitHub App identity_mode=shared_app (Tier 2 standard PR only)."
    return {"permission_mode": "identity", "permission_status": "SUPPORTED", "permission_boundary": boundary}


def require_distinct_role_apps(project, identity_mode):
    policy = project.get("policy") if isinstance(project.get("policy"), dict) else {}
    github = policy.get("github") if isinstance(policy.get("github"), dict) else {}
    require(identity_mode != "shared_app" and github.get("identity_mode") != "shared_app",
            "GITHUB_ROLE_IDENTITY_SHARED", "Candidate, promotion, release, and native queue operations require distinct role Apps")


def require_github_identity_mode(project, identity_mode):
    policy = project.get("policy") if isinstance(project.get("policy"), dict) else {}
    github = policy.get("github") if isinstance(policy.get("github"), dict) else {}
    configured = github.get("identity_mode", "distinct_role_apps")
    if "shared_app" in (configured, identity_mode):
        require(configured == identity_mode and github.get("delivery_tier") == "tier2_standard_pr",
                "GITHUB_ROLE_IDENTITY_SHARED", "Shared GitHub Apps require explicit Tier 2 policy and App configuration")


def require_supported_permission(project):
    view = permission_view(project)
    status = view["permission_status"]
    require(status != "INPUT_INVALID", status, "Use a permission mode string in policy.permissions.mode")
    mode = view["permission_mode"] or "Configured permission mode"
    require(status == "SUPPORTED", status, f"{mode} is unsupported. {_BLOCKED_BOUNDARY}")
    return view


def bind_report_permissions(project, body):
    view = require_supported_permission(project)
    require(all(body.get(field, value) == value for field, value in view.items()),
            "REPORT_EVIDENCE_MISMATCH", "Authored permission statements must match the project boundary")
    return body | view
