"""Resolve Worker Git output using the task's bound local repository."""
import re

from .errors import DeliveryError, require
from .path_scope import changed_paths
from .storage import canonical
from .workspaces import _git, _git_value, validate_workspace


def resolve_git_output(store, project, task, commit):
    require(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit),
            "RESULT_GIT_INVALID", "Git output requires a full immutable commit")
    binding = validate_workspace(project, task, allow_advanced=True)
    require(binding["head"] == commit, "RESULT_GIT_INVALID", "Output must be the bound task HEAD")
    root, base = binding["workspace"], binding["base_commit"]
    # Every new commit is checked, including changes reverted before the final tree.
    commits = _git_value(root, "rev-list", base + ".." + commit, "--").splitlines()
    for current in commits:
        parents = _git_value(root, "show", "-s", "--format=%P", current, "--").split()
        for parent in parents:
            raw = _git(root, "diff", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", "--no-relative",
                       "-z", parent, current, "--").stdout.split(b"\0")
            files = []
            for index in range(0, len(raw) - 1, 2):
                header, path = raw[index], raw[index + 1]
                old_mode, new_mode, _, _, status = header[1:].split()
                require(old_mode in {b"000000", b"100644", b"100755"} and new_mode in {b"000000", b"100644", b"100755"},
                        "PR_TREE_MODE_UNSUPPORTED", "Changed Git entries must be ordinary files")
                try:
                    name = path.decode("utf-8")
                except UnicodeError as exc:
                    raise DeliveryError("RESULT_GIT_INVALID", "Output paths must use UTF-8") from exc
                require(status in {b"A", b"D", b"M", b"T"}, "PR_DIFF_STATUS_UNSUPPORTED", "Unsupported Git diff status")
                files.append({"filename": name, "status": {b"A": "added", b"D": "removed", b"M": "modified", b"T": "changed"}[status]})
            changed_paths(task["owned_paths"], files, len(files))
    patch = _git(root, "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv", "--ignore-submodules=none",
                 "--no-relative", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", base, commit, "--").stdout
    tree = _git_value(root, "rev-parse", commit + "^{tree}")
    require(validate_workspace(project, task, allow_advanced=True)["head"] == commit,
            "RESULT_GIT_INVALID", "Task HEAD moved during output resolution")
    patch_ref = store.object_put(project["project_id"], patch)
    receipt = {"schema_version": 1, "kind": "git_commit", "commit": commit, "base_commit": base,
               "tree": tree, "task_id": task["task_id"], "task_revision": task["task_revision"],
               "objects": [{"kind": "patch", "ref": patch_ref}]}
    return {"kind": "object", "ref": store.object_put(project["project_id"], canonical(receipt)),
            "source_kind": "git_commit", "commit": commit, "required_object_refs": [patch_ref]}
