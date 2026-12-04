"""Validate the local authority directory before starting or dispatching."""

import os
from pathlib import Path
import stat

from .errors import DeliveryError


def inspect_private_home(home):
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


def require_private_home(home):
    report = inspect_private_home(home)
    if not report["valid"]:
        raise DeliveryError("HOME_NOT_PRIVATE", "State directory must be a private owner-only 0700 directory",
                            details={key: report[key] for key in ("actual_mode", "expected_mode", "recoverable_action")})


def ensure_private_home(home):
    home = Path(home)
    if not home.exists() and not home.is_symlink():
        home.parent.mkdir(parents=True, exist_ok=True)
        try:
            home.mkdir(mode=0o700)
        except FileExistsError:
            pass  # A concurrent creator must pass the same check as an existing home.
        else:
            os.chmod(home, 0o700)
    require_private_home(home)
