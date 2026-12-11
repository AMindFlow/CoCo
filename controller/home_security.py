"""Validate the local authority directory before starting or dispatching."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import unicodedata

from .errors import DeliveryError


def _absolute_path(path):
    path = Path(os.path.abspath(path))
    return Path("/", *path.parts[1:]) if path.anchor == "//" else path


_DARWIN_SYSTEM_SYMLINKS = {Path("/tmp"): Path("/private/tmp"), Path("/var"): Path("/private/var")}


def _is_darwin_system_symlink_ancestor(entry, target, info):
    if sys.platform != "darwin" or entry == target:
        return False
    expected = _DARWIN_SYSTEM_SYMLINKS.get(entry)
    return (
        expected is not None
        and stat.S_ISLNK(info.st_mode)
        and info.st_uid == 0
        and Path(os.path.realpath(entry)) == expected
    )


def validate_allowed_path(raw_path, *, user_home=None, field_path="/path"):
    def invalid():
        return DeliveryError(
            "INPUT_INVALID", "Use an absolute directory path without symlinks, parent traversal, or control characters",
            details={"field_path": field_path},
        )

    if (not isinstance(raw_path, str) or not raw_path.strip()
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in raw_path)):
        raise invalid()
    path = Path(raw_path)
    if not path.is_absolute() or ".." in path.parts:
        raise invalid()
    path = _absolute_path(path)
    user_home = _absolute_path(Path.home() if user_home is None else user_home)
    real_home = Path(os.path.realpath(user_home))
    comparison_path = path
    if sys.platform == "darwin":
        comparison_path, user_home, real_home = (
            Path(str(entry).casefold()) for entry in (path, user_home, real_home)
        )
    if user_home.is_relative_to(comparison_path) or real_home.is_relative_to(comparison_path):
        raise invalid()
    for entry in (*reversed(path.parents), path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            break
        except OSError:
            raise invalid() from None
        if not stat.S_ISDIR(info.st_mode) and not _is_darwin_system_symlink_ancestor(entry, path, info):
            raise invalid()
    return str(path)


def _policy_path(user_home, policy_file):
    if policy_file is None:
        policy_file = os.environ.get("COCO_ALLOWED_PATHS_FILE") or user_home / ".config" / "coco-delivery" / "allowed-paths.json"
    return _absolute_path(policy_file)


def _policy_error(path):
    return DeliveryError("HOME_PATHS_POLICY_INVALID", "Use a private directory and an owner-controlled allowed paths file",
                         details={"allowed_paths_file": str(path)})


@contextmanager
def _policy_directory(path, *, write=False):
    try:
        if write:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        if write:
            raise _policy_error(path) from None
        yield None
        return
    except OSError:
        raise _policy_error(path) from None
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise _policy_error(path)
        if write:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _read_policy(path, directory, user_home):
    if directory is None:
        return []
    try:
        with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                               dir_fd=directory), encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise _policy_error(path)
            policy = json.load(stream)
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError) as error:
        raise _policy_error(path) from error
    if (not isinstance(policy, dict) or type(policy.get("schema_version")) is not int
            or policy["schema_version"] != 1 or not isinstance(policy.get("allowed_paths"), list)):
        raise _policy_error(path)
    try:
        return list(dict.fromkeys(validate_allowed_path(entry, user_home=user_home,
                                  field_path=f"/allowed_paths/{index}")
                                  for index, entry in enumerate(policy["allowed_paths"])))
    except DeliveryError as error:
        invalid = _policy_error(path)
        invalid.details.update(error.details)
        raise invalid from error


def _write_policy(path, directory, allowed):
    os.fchmod(directory, 0o700)
    temporary = f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump({"schema_version": 1, "allowed_paths": allowed}, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _tcc_roots(platform, user_home):
    return [user_home / name for name in ("Documents", "Desktop", "Downloads")] if platform == "darwin" else []


def _tcc_root(home, roots):
    def covers_tcc(candidate, root):
        return Path(str(candidate).casefold()).is_relative_to(Path(str(root).casefold()))

    if not roots:
        return None
    lexical = _absolute_path(home)
    for root in roots:
        if covers_tcc(lexical, root):
            return root
    resolved = Path(os.path.realpath(home))
    return next((root for root in roots if covers_tcc(resolved, Path(os.path.realpath(root)))), None)


def _normalize_darwin_system_prefix(path):
    absolute = _absolute_path(path)
    if sys.platform != "darwin":
        return absolute
    for alias, target in _DARWIN_SYSTEM_SYMLINKS.items():
        if absolute != alias and absolute.is_relative_to(alias):
            try:
                info = alias.lstat()
            except OSError:
                break
            if _is_darwin_system_symlink_ancestor(alias, absolute, info):
                return target / absolute.relative_to(alias)
    return absolute


def _path_policy_report(home, user_home, path, allowed, roots, tcc_root):
    lexical = _absolute_path(home)
    canonical_lexical = _normalize_darwin_system_prefix(lexical)
    covering = [
        (Path(entry), _normalize_darwin_system_prefix(entry))
        for entry in allowed
        if canonical_lexical.is_relative_to(_normalize_darwin_system_prefix(entry))
    ]
    resolved = Path(os.path.realpath(home)) if covering else None
    allowed_by_policy = any(
        resolved.is_relative_to(Path(os.path.realpath(entry)))
        for entry, _ in covering
    )
    restricted = tcc_root is not None and not allowed_by_policy
    return {
        "current_home": str(lexical), "tcc_restricted": restricted, "allowed_by_user_policy": allowed_by_policy,
        "tcc_root": str(tcc_root) if tcc_root is not None else None,
        "tcc_protected_roots": [str(root) for root in roots], "allowed_paths": allowed,
        "recommended_paths": ["/tmp/coco-home", str(user_home / ".cache" / "coco-delivery")],
        "policy_path": str(path), "allowed_paths_file": str(path),
        "recoverable_action": (
            "Choose a recommended COCO_HOME or add its directory through home.paths.update from an unrestricted COCO_HOME."
            if restricted else None
        ),
    }


def _inspect_home_path_policy(home, platform_name, user_home, policy_file, *, tcc_only=False):
    home = Path(home)
    user_home = _absolute_path(Path.home() if user_home is None else user_home)
    roots = _tcc_roots(platform_name or sys.platform, user_home)
    tcc_root = _tcc_root(home, roots)
    if tcc_only and tcc_root is None:
        return None
    path = _policy_path(user_home, policy_file)
    with _policy_directory(path) as directory:
        allowed = _read_policy(path, directory, user_home)
    return _path_policy_report(home, user_home, path, allowed, roots, tcc_root)


def inspect_home_path_policy(home, *, platform_name=None, user_home=None, policy_file=None):
    return _inspect_home_path_policy(home, platform_name, user_home, policy_file)


def update_home_path_policy(home, payload):
    user_home = _absolute_path(Path.home())
    path = _policy_path(user_home, None)
    action = payload["action"]
    required, unused = ("paths", "path") if action == "set" else ("path", "paths")
    if required not in payload or unused in payload:
        field = unused if unused in payload else required
        raise DeliveryError("INPUT_INVALID", f"Supply only {required} for this action",
                            details={"field_path": f"/{field}"})
    if action == "set":
        entries = list(dict.fromkeys(validate_allowed_path(entry, user_home=user_home,
                                    field_path=f"/paths/{index}")
                                    for index, entry in enumerate(payload["paths"])))
    else:
        entry = validate_allowed_path(payload["path"], user_home=user_home)
    with _policy_directory(path, write=True) as directory:
        if action != "set":
            entries = _read_policy(path, directory, user_home)
            if action == "add" and entry not in entries:
                entries.append(entry)
            if action == "remove":
                entries = [existing for existing in entries if existing != entry]
        roots = _tcc_roots(sys.platform, user_home)
        home = Path(home)
        report = _path_policy_report(home, user_home, path, entries, roots, _tcc_root(home, roots))
        _write_policy(path, directory, entries)
    return report


def _require_home_path_policy(home, platform_name, user_home, policy_file):
    report = _inspect_home_path_policy(home, platform_name, user_home, policy_file, tcc_only=True)
    if report and report["tcc_restricted"]:
        raise DeliveryError("HOME_TCC_RESTRICTED", "COCO_HOME is under a macOS protected directory",
                            details={key: report[key] for key in
                                     ("tcc_root", "recommended_paths", "allowed_paths_file", "recoverable_action")})


def inspect_private_home(home, *, platform_name=None, user_home=None, policy_file=None):
    _require_home_path_policy(home, platform_name, user_home, policy_file)
    return _inspect_home_permissions(home)


def _inspect_home_permissions(home):
    home = Path(home)
    report = {"exists": False, "valid": True, "is_symlink": False, "actual_mode": None,
              "expected_mode": "0700", "recoverable_action": None}
    try:
        info = home.lstat()
    except FileNotFoundError:
        return report

    report.update(exists=True, is_symlink=stat.S_ISLNK(info.st_mode))
    if report["is_symlink"]:
        try:
            info = home.stat()
        except OSError:
            pass
        report.update(valid=False, reason="HOME_NOT_PRIVATE", recoverable_action=(
            "Replace the symlink with a local owner-only directory and run chmod 0700 on COCO_HOME."))
    elif not stat.S_ISDIR(info.st_mode) or (
        os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
    ):
        report.update(valid=False, reason="HOME_NOT_PRIVATE", recoverable_action=(
            "Restrict state directory permissions with chmod 0700 on COCO_HOME, "
            "or configure a new owner-only COCO_HOME."))
    report["actual_mode"] = f"{stat.S_IMODE(info.st_mode):04o}"
    return report


def _require_home_permissions(home):
    report = _inspect_home_permissions(home)
    if not report["valid"]:
        raise DeliveryError("HOME_NOT_PRIVATE", "State directory must be a private owner-only 0700 directory",
                            details={key: report[key] for key in ("actual_mode", "expected_mode", "recoverable_action")})


def require_private_home(home, *, platform_name=None, user_home=None, policy_file=None):
    _require_home_path_policy(home, platform_name, user_home, policy_file)
    _require_home_permissions(home)


def ensure_private_home(home, *, platform_name=None, user_home=None, policy_file=None):
    _require_home_path_policy(home, platform_name, user_home, policy_file)
    home = Path(home)
    if not home.exists() and not home.is_symlink():
        home.parent.mkdir(parents=True, exist_ok=True)
        try:
            home.mkdir(mode=0o700)
        except FileExistsError:
            pass  # A concurrent creator must pass the same check as an existing home.
        else:
            os.chmod(home, 0o700)
    _require_home_permissions(home)
