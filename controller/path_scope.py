"""One path-scope policy for local commit and GitHub diff observations."""
from pathlib import PurePosixPath

from .errors import require


def changed_paths(owned_paths, files, expected_count):
    require(expected_count == len(files), "PR_DIFF_INCOMPLETE", "The complete diff is required")
    allowed = [PurePosixPath(path) for path in owned_paths]
    old_paths, new_paths = set(), set()
    for item in files:
        status = item["status"]
        require(status in {"added", "removed", "modified", "changed", "renamed", "copied"},
                "PR_DIFF_STATUS_UNSUPPORTED", "Unsupported change status")
        current, previous = item["filename"], item.get("previous_filename")
        require(status not in {"renamed", "copied"} or previous, "PR_DIFF_INCOMPLETE", "Rename source is missing")
        if status != "added":
            old_paths.add(previous or current)
        if status != "removed":
            new_paths.add(current)
    for name in old_paths | new_paths:
        path = PurePosixPath(name)
        require(not path.is_absolute() and ".." not in path.parts and "\\" not in name
                and any(path.is_relative_to(owned) for owned in allowed),
                "PR_PATH_SCOPE_VIOLATION", "Changed path is outside task ownership")
    return old_paths, new_paths
