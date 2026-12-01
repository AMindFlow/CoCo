"""Resolve Worker Git output using the task's bound local repository."""
import os
import re

from .errors import DeliveryError, require
from .path_scope import changed_paths
from .storage import canonical
from .workspaces import _git, _git_value, validate_workspace


def validate_git_changes(root, base, commit, owned_paths, *, git=_git, phase_sync=None):
    """Check every commit and parent against the task's ordinary-file scope."""
    # Every new commit is checked, including changes reverted before the final tree.
    if phase_sync:
        parents = os.fsdecode(git(root, "show", "-s", "--format=%P", commit, "--").stdout).split()
        tree = os.fsdecode(git(root, "rev-parse", commit + "^{tree}").stdout).strip()
        require(base == phase_sync["phase_commit"] and parents == [phase_sync["head_sha"], base]
                and tree == phase_sync["tree"], "PR_SYNC_TREE_MISMATCH",
                "Test output must be the exact clean merge of the pinned Test head and phase")
        commits = [commit]
    else:
        commits = os.fsdecode(git(root, "rev-list", base + ".." + commit, "--").stdout).splitlines()
    names = set()
    for current in commits:
        parents = [base] if phase_sync else os.fsdecode(git(root, "show", "-s", "--format=%P", current, "--").stdout).split()
        for parent in parents or [None]:
            command = ["diff", parent, current] if parent else ["diff-tree", "--root", "--no-commit-id", "-r", current]
            raw = git(root, *command, "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "--no-textconv",
                      "--ignore-submodules=none", "--no-relative", "-z", "--").stdout.split(b"\0")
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
            old, new = changed_paths(owned_paths, files, len(files))
            names.update(old | new)
    return names


def resolve_git_output(store, project, task, commit):
    require(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit),
            "RESULT_GIT_INVALID", "Git output requires a full immutable commit")
    binding = validate_workspace(project, task, allow_advanced=True)
    require(binding["head"] == commit, "RESULT_GIT_INVALID", "Output must be the bound task HEAD")
    root, base = binding["workspace"], binding["base_commit"]
    validate_git_changes(root, base, commit, task["owned_paths"], phase_sync=task.get("phase_sync"))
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
