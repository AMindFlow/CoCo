"""GitHub App installation tokens backed by private, operator-owned config files."""

from datetime import datetime
from hashlib import sha256
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import stat
from threading import RLock
from time import time

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from controller.delivery import DeliveryError
from .github import GITHUB_API_VERSION, ROLE_PERMISSIONS, GitHubRoleIdentityError, _http, app_manifests, role_app_permissions


_SCOPE_LEVEL = {"read": 1, "write": 2}
_REFRESH_MARGIN_SECONDS = 90
_APP_FIELDS = {
    "app_id", "installation_id", "private_key_path", "repository_ids", "permissions",
    "client_id", "actor_login",
}


def _private_bytes(path, *, label, role=None):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or (
                os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
            ):
                raise DeliveryError(
                    "GITHUB_APP_FILE_NOT_PRIVATE", "Use an owner-only regular GitHub App file",
                    file_kind=label, role=role,
                )
            return stream.read()
    except OSError:
        raise DeliveryError("GITHUB_APP_FILE_UNREADABLE", "Cannot read the private GitHub App file",
                            file_kind=label, role=role) from None


def _positive_int(value):
    return type(value) is int and value > 0


def _label(value):
    return isinstance(value, str) and bool(value) and not any(character.isspace() for character in value)


def _valid_permissions(value):
    return isinstance(value, dict) and bool(value) and all(
        isinstance(permission, str) and re.fullmatch("[a-z][a-z0-9_]*", permission)
        and isinstance(level, str) and level in _SCOPE_LEVEL
        for permission, level in value.items()
    )


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate GitHub App configuration field")
    return result


def _git_https_proxy(value):
    match = re.fullmatch(r"http://(\[[0-9a-fA-F:]+\]|[0-9.]+):([0-9]{1,5})", value) if isinstance(value, str) else None
    if match:
        host, port = match.groups()
        try:
            address = ip_address(host.strip("[]"))
        except ValueError:
            pass
        else:
            if address.is_loopback and 1 <= int(port) <= 65535:
                host = f"[{address}]" if address.version == 6 else str(address)
                return f"http://{host}:{int(port)}"
    raise DeliveryError("GITHUB_APP_CONFIG_INVALID", "git_https_proxy must be an HTTP URL with a loopback IP and port")


def _configuration(config_path):
    raw = _private_bytes(config_path, label="configuration")
    try:
        config = json.loads(raw, object_pairs_hook=_unique_fields)
    except (UnicodeError, ValueError, RecursionError):
        raise DeliveryError("GITHUB_APP_CONFIG_INVALID", "GitHub App configuration must contain valid JSON") from None
    if (
        not isinstance(config, dict) or config.keys() - {"schema_version", "apps", "git_https_proxy", "identity_mode"}
        or type(config.get("schema_version")) is not int or config["schema_version"] != 1
        or not isinstance(config.get("apps"), dict) or not config["apps"]
        or config["apps"].keys() - ROLE_PERMISSIONS.keys()
    ):
        raise DeliveryError("GITHUB_APP_CONFIG_INVALID", "Provide a version 1 GitHub App role configuration")
    identity_mode = config.get("identity_mode", "distinct_role_apps")
    if identity_mode not in ("distinct_role_apps", "shared_app"):
        raise DeliveryError("GITHUB_APP_CONFIG_INVALID", "Use distinct_role_apps or shared_app as identity_mode")
    proxy = _git_https_proxy(config["git_https_proxy"]) if "git_https_proxy" in config else None
    apps = {}
    used_app_ids = set()
    for role, entry in config["apps"].items():
        if (
            not isinstance(entry, dict) or entry.keys() - _APP_FIELDS
            or not _positive_int(entry.get("app_id")) or not _positive_int(entry.get("installation_id"))
            or not isinstance(entry.get("private_key_path"), str) or not entry["private_key_path"].strip()
            or "\x00" in entry["private_key_path"]
            or not isinstance(entry.get("repository_ids"), list) or not entry["repository_ids"]
            or not all(_positive_int(item) for item in entry["repository_ids"])
            or not _valid_permissions(entry.get("permissions"))
            or any(field in entry and not _label(entry[field]) for field in ("client_id", "actor_login"))
        ):
            raise DeliveryError("GITHUB_APP_CONFIG_INVALID", "GitHub App role configuration is incomplete",
                                role=role)
        if identity_mode != "shared_app" and entry["app_id"] in used_app_ids:
            raise GitHubRoleIdentityError()
        used_app_ids.add(entry["app_id"])
        apps[role] = {**entry, "private_key_path": config_path.parent / Path(entry["private_key_path"]).expanduser()}
    return apps, proxy, identity_mode


def _jwt(app, role, clock):
    raw = _private_bytes(app["private_key_path"], label="signing_key", role=role)
    try:
        key = load_pem_private_key(raw, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise DeliveryError("GITHUB_APP_KEY_INVALID", "GitHub App signing key must be a usable RSA PEM file",
                            role=role) from None
    if not isinstance(key, RSAPrivateKey):
        raise DeliveryError("GITHUB_APP_KEY_INVALID", "GitHub App signing requires an RSA private key", role=role)
    now = int(clock())
    try:
        return jwt.encode(
            {"iat": now - 60, "exp": now + 9 * 60, "iss": app.get("client_id") or str(app["app_id"])},
            key, algorithm="RS256",
        )
    except (ValueError, jwt.PyJWTError):
        raise DeliveryError("GITHUB_APP_KEY_INVALID", "Could not sign the GitHub App JWT", role=role) from None


def _jwt_headers(app, role, clock):
    return {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {_jwt(app, role, clock)}",
            "X-GitHub-Api-Version": GITHUB_API_VERSION, "User-Agent": "CoCo"}


def _verified_token(data, repository_id, permissions, clock, role):
    try:
        payload = json.loads(data)
        token = payload["token"]
        expiry = datetime.fromisoformat(payload["expires_at"])
        expires_at = expiry.timestamp() if expiry.utcoffset() is not None else 0
        granted = payload["permissions"]
        repositories = payload.get("repositories")
        actual_ids = tuple(item["id"] for item in repositories) if isinstance(repositories, list) else None
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise DeliveryError("GITHUB_TOKEN_RESPONSE_INVALID", "GitHub returned invalid installation token data",
                            role=role) from None
    if not _label(token) or expires_at <= clock():
        raise DeliveryError("GITHUB_TOKEN_RESPONSE_INVALID", "GitHub returned an unusable installation token",
                            role=role)

    expected_permissions = dict(permissions)
    if isinstance(granted, dict) and granted.get("metadata") == "read":
        expected_permissions.setdefault("metadata", "read")
    if (
        granted != expected_permissions or payload.get("repository_selection") == "all"
        or repositories is not None and not isinstance(repositories, list)
        or (actual_ids is not None and (actual_ids != (repository_id,) or not all(map(_positive_int, actual_ids))))
        or (actual_ids is None and payload.get("repository_selection") != "selected")
    ):
        raise DeliveryError("GITHUB_TOKEN_SCOPE_UNCONFIRMED", "GitHub token scope differs from the requested scope",
                            role=role)
    return token, expires_at


class InstallationTokenProvider:
    """Bind role identities to one repository; refresh each scoped token in memory."""

    def __init__(self, config_path, *, transport=None, clock=None):
        self._apps, self.git_https_proxy, self.identity_mode = _configuration(Path(config_path).expanduser())
        self._transport = transport or _http
        self._clock = clock or time
        self._lock = RLock()
        self._bindings = {}
        self._tokens = {}

    def configuration_summary(self, repository_id=None):
        """Expose role scope without credential references or signing key paths."""
        return {role: {"permissions": dict(app["permissions"]),
                       "repository_bound": repository_id in app["repository_ids"] if repository_id is not None else None}
                for role, app in self._apps.items()}

    def installation_permissions(self, role):
        """Read the configured App installation's granted permissions."""
        app = self._apps.get(role)
        if app is None:
            raise DeliveryError("GITHUB_ROLE_UNCONFIGURED", "The project role App is not configured", role=role)
        headers = _jwt_headers(app, role, self._clock)
        installation_id = app["installation_id"]
        url = f"https://api.github.com/app/installations/{installation_id}"
        try:
            status, _, body = self._transport("GET", url, headers, None)
        except OSError:
            raise DeliveryError("GITHUB_INSTALLATION_UNAVAILABLE", "Cannot read the GitHub App installation", role=role) from None
        if status != 200:
            raise DeliveryError("GITHUB_INSTALLATION_UNAVAILABLE", "Cannot read the GitHub App installation", role=role)
        try:
            facts = json.loads(body)
        except (UnicodeError, ValueError):
            raise DeliveryError("GITHUB_INSTALLATION_INVALID", "GitHub installation response is invalid", role=role) from None
        if (not isinstance(facts, dict) or not _positive_int(facts.get("id")) or not _positive_int(facts.get("app_id"))
                or facts["id"] != installation_id or facts["app_id"] != app["app_id"]):
            raise DeliveryError("GITHUB_INSTALLATION_MISMATCH", "GitHub returned a different App installation", role=role)
        grants = facts.get("permissions")
        if not isinstance(grants, dict):
            raise DeliveryError("GITHUB_INSTALLATION_INVALID", "GitHub installation permissions are invalid", role=role)
        permissions = {name: grants[name] for name in role_app_permissions(role) if name in grants}
        if any(level not in ("none", "read", "write", "admin") for level in permissions.values()):
            raise DeliveryError("GITHUB_INSTALLATION_INVALID", "GitHub installation permissions are invalid", role=role)
        report = {"app_id": app["app_id"], "installation_id": installation_id, "permissions": permissions}
        account = facts.get("account")
        owner = account.get("login") if isinstance(account, dict) else None
        if facts.get("target_type") == "Organization" and isinstance(owner, str) and re.fullmatch(r"[A-Za-z0-9-]+", owner):
            report["installation_settings"] = f"https://github.com/organizations/{owner}/settings/installations/{installation_id}"
        elif facts.get("target_type") == "User":
            report["installation_settings"] = f"https://github.com/settings/installations/{installation_id}"
        return report

    def identities(self, repository_id, *, permissions_by_role=None):
        """Return credential references usable as GitHubAdapter identity records."""
        if not _positive_int(repository_id):
            raise DeliveryError("GITHUB_TOKEN_SCOPE_INVALID", "Provide the numeric GitHub repository ID")
        selected = {} if permissions_by_role is None else permissions_by_role
        if not isinstance(selected, dict) or selected.keys() - self._apps.keys():
            raise DeliveryError("GITHUB_TOKEN_SCOPE_INVALID", "Requested permissions refer to an unconfigured role")
        records, bindings = {}, {}
        for role, app in self._apps.items():
            if repository_id not in app["repository_ids"]:
                if role in selected:
                    raise DeliveryError(
                        "GITHUB_TOKEN_SCOPE_INVALID", "Role App configuration excludes this repository", role=role,
                    )
                continue
            granted = app["permissions"]
            requested = selected.get(role, granted)
            if not _valid_permissions(requested) or any(
                permission not in granted or _SCOPE_LEVEL[level] > _SCOPE_LEVEL[granted[permission]]
                for permission, level in requested.items()
            ):
                raise DeliveryError("GITHUB_TOKEN_SCOPE_INVALID", "Role request exceeds configured permissions",
                                    role=role)
            scope = (role, repository_id, tuple(sorted(requested.items())))
            scope_digest = sha256(json.dumps(scope, separators=(",", ":")).encode("ascii")).hexdigest()
            ref = f"github-app:{scope_digest}"
            bindings[ref] = scope
            records[role] = {
                "app_id": app["app_id"], "installation_id": app["installation_id"], "token_ref": ref,
            }
            if "actor_login" in app:
                records[role]["actor_login"] = app["actor_login"]
        if not records:
            raise DeliveryError("GITHUB_TOKEN_SCOPE_INVALID", "No configured role App can access this repository")
        with self._lock:
            self._bindings.update(bindings)
        return records

    def invalidate(self, token_ref):
        """Forget a previously issued token after a credential rejection."""
        with self._lock:
            self._tokens.pop(token_ref, None)

    def __call__(self, token_ref):
        """Resolve an internal token reference at the point of an authorized HTTP call."""
        with self._lock:
            scope = self._bindings.get(token_ref)
            if scope is None:
                raise DeliveryError("GITHUB_TOKEN_REF_UNKNOWN", "Bind the role App to a repository before use")
            current = self._tokens.get(token_ref)
            if current is not None and current[1] - _REFRESH_MARGIN_SECONDS > self._clock():
                return current[0]
            self._tokens.pop(token_ref, None)
            result = self._request_token(*scope)
            self._tokens[token_ref] = result
            return result[0]

    def _request_token(self, role, repository_id, scope_permissions):
        app = self._apps[role]
        body = json.dumps({"repository_ids": [repository_id], "permissions": dict(scope_permissions)}).encode()
        headers = {**_jwt_headers(app, role, self._clock), "Content-Type": "application/json"}
        url = f"https://api.github.com/app/installations/{app['installation_id']}/access_tokens"
        try:
            status, _, data = self._transport("POST", url, headers, body)
        except OSError:
            raise DeliveryError("GITHUB_TOKEN_REQUEST_UNAVAILABLE", "GitHub token endpoint is unavailable",
                                role=role) from None
        if status != 201:
            code = "GITHUB_APP_AUTH_REJECTED" if status in {401, 403, 404} else "GITHUB_TOKEN_REQUEST_FAILED"
            raise DeliveryError(code, "GitHub rejected the App installation token request",
                                role=role, status=status)
        return _verified_token(data, repository_id, scope_permissions, self._clock, role)


def setup_github_apps(*, names, homepage, redirect_url, organization=None, app_slugs=None):
    """Prepare registration manifests and known installation links without accessing credentials."""
    if not isinstance(names, dict) or names.keys() != ROLE_PERMISSIONS.keys() or not all(
        isinstance(name, str) and name.strip() for name in names.values()
    ):
        raise DeliveryError("GITHUB_APP_SETUP_INVALID", "Name each of the four role Apps")
    if len({name.strip().casefold() for name in names.values()}) != len(names):
        raise DeliveryError("GITHUB_APP_SETUP_INVALID", "Choose a distinct name for each role App")
    slugs = {} if app_slugs is None else app_slugs
    if not isinstance(slugs, dict) or slugs.keys() - names.keys() or not all(
        isinstance(slug, str) and re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", slug)
        for slug in slugs.values()
    ):
        raise DeliveryError("GITHUB_APP_SETUP_INVALID", "Provide GitHub's registered slug for each known App")
    plans = app_manifests(names=names, homepage=homepage, redirect_url=redirect_url, organization=organization)
    for role, plan in plans.items():
        slug = slugs.get(role)
        plan["installation_url"] = f"https://github.com/apps/{slug}/installations/new" if slug else None
    return plans


def branch_protection_reader(config_path, repository_id, *, transport=None):
    """Bind optional private diagnostics to an independent Administration:read installation."""
    path = Path(config_path)
    if not path.exists():
        return None
    http = transport or _http
    provider = InstallationTokenProvider(path, transport=http)
    identity = provider.identities(repository_id, permissions_by_role={"integrate": {"administration": "read"}})["integrate"]

    def read(endpoint, target, writer):
        if identity["app_id"] == writer["app_id"]:
            raise DeliveryError("GITHUB_PROTECTION_READER_REQUIRED", "Branch protection diagnostics require a separate App")
        token = provider(identity["token_ref"])
        try:
            status, _, body = http("GET", "https://api.github.com" + endpoint, {
                "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": GITHUB_API_VERSION, "User-Agent": "CoCo",
            }, None)
        except OSError:
            raise DeliveryError("GITHUB_PROTECTION_UNAVAILABLE", "Could not inspect current branch protection") from None
        if status != 200:
            raise DeliveryError("GITHUB_PROTECTION_UNAVAILABLE", "Could not inspect current branch protection", status=status)
        try:
            decoded = json.loads(body)
        except (ValueError, UnicodeError):
            raise DeliveryError("GITHUB_PROTECTION_UNAVAILABLE", "GitHub branch protection response is invalid") from None
        if not isinstance(decoded, dict):
            raise DeliveryError("GITHUB_PROTECTION_UNAVAILABLE", "GitHub branch protection response is invalid")
        return decoded

    return read
