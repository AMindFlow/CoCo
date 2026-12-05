"""Resolve Worker and Runner Git output using the task's bound worktree."""
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from tempfile import TemporaryDirectory

from .errors import DeliveryError, require
from .path_scope import changed_paths
from .storage import canonical
from .workspaces import _git, _git_value, validate_workspace


_RUNNER_MODE_TRAILER = "CoCo-Commit-Mode: runner_commit"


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


def resolve_git_output(store, project, task, commit, *, commit_mode="worker_commit", extra_receipt=None):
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
               "commit_mode": commit_mode, "objects": [{"kind": "patch", "ref": patch_ref}], **(extra_receipt or {})}
    return {"kind": "object", "ref": store.object_put(project["project_id"], canonical(receipt)),
            "source_kind": "git_commit", "commit": commit, "required_object_refs": [patch_ref]}


def _is_cache_artifact(path: str) -> bool:
    relative = PurePosixPath(path)
    return (any(part in {"__pycache__", ".pytest_cache"} for part in relative.parts)
            or relative.name.endswith((".pyc", ".pyo")) or relative.name == ".DS_Store")


def _worktree_status(root):
    return _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=no",
                "--ignore-submodules=none", env_overrides={"GIT_OPTIONAL_LOCKS": "0"}).stdout


def _worktree_changes(raw):
    files, deleted = [], set()
    entries = iter(raw.split(b"\0")[:-1])
    try:
        for entry in entries:
            status = entry[:2]
            require(b"U" not in status and status not in {b"AA", b"DD"},
                    "RESULT_GIT_INVALID", "Worktree has unmerged paths")
            path = entry[3:].decode("utf-8").rstrip("/")
            if b"R" in status or b"C" in status:
                original = next(entries).decode("utf-8").rstrip("/")
                renamed = b"R" in status
                files.append({"filename": path, "previous_filename": original, "status": "renamed" if renamed else "copied"})
                if renamed:
                    deleted.add(original)
            elif b"D" in status:
                files.append({"filename": path, "status": "removed"})
                deleted.add(path)
            else:
                files.append({"filename": path, "status": "added" if status == b"??" else "modified"})
    except (UnicodeDecodeError, StopIteration) as exc:
        raise DeliveryError("RESULT_GIT_INVALID", "Worktree changes must have complete UTF-8 paths") from exc
    return files, deleted


def _worktree_file(root, name):
    path = root / name
    require(not (root / ".gitattributes").is_symlink(), "PR_TREE_MODE_UNSUPPORTED",
            "Symlinked .gitattributes is unsupported in runner_commit")
    for parent in path.parents:
        if parent == root:
            break
        rel_parent = parent.relative_to(root).as_posix()
        require(not parent.is_symlink(), "PR_TREE_MODE_UNSUPPORTED",
                f"Symlinks are unsupported in runner_commit: {rel_parent}")
        require(not (parent / ".gitattributes").is_symlink(), "PR_TREE_MODE_UNSUPPORTED",
                f"Symlinked .gitattributes is unsupported in runner_commit: {rel_parent}/.gitattributes")
        require(not os.path.lexists(parent / ".git"), "PR_TREE_MODE_UNSUPPORTED",
                f"Submodules or nested Git repositories are unsupported in runner_commit: {rel_parent}")
    mode = os.lstat(path).st_mode
    require(not stat.S_ISLNK(mode), "PR_TREE_MODE_UNSUPPORTED",
            f"Symlinks are unsupported in runner_commit: {name}")
    require(not stat.S_ISDIR(mode) and not os.path.lexists(path / ".git"), "PR_TREE_MODE_UNSUPPORTED",
            f"Submodules or nested Git repositories are unsupported in runner_commit: {name}")
    require(stat.S_ISREG(mode), "PR_TREE_MODE_UNSUPPORTED",
            f"Only ordinary regular files are supported in runner_commit: {name}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        require(stat.S_ISREG(mode), "PR_TREE_MODE_UNSUPPORTED",
                f"Only ordinary regular files are supported in runner_commit: {name}")
        return stream.read(), "100755" if mode & 0o111 else "100644"


def _runner_scope_trailers(project_id, task):
    return (f"CoCo-Project-Id: {project_id}", f"CoCo-Task-Id: {task['task_id']}",
            f"CoCo-Task-Revision: {task['task_revision']}")


def _runner_identities(attempt):
    attempt_id = attempt["attempt_id"]
    harness = (
        attempt.get("option", {}).get("entry", {}).get("harness")
        or attempt.get("invocation", {}).get("harness_family")
        or "worker"
    )
    model = attempt.get("requested_model") or "unknown"
    author = {"name": f"CoCo Worker ({harness}:{model})", "email": f"worker+{attempt_id}@coco.local",
              "harness": harness, "model": model}
    committer = {"name": "CoCo Runner", "email": "runner@coco.local", "identity": "controller-runner"}
    return author, committer, [author["name"], author["email"], committer["name"], committer["email"]]


def _commit_trailer_lines(root, commit):
    return _git_value(root, "show", "-s", "--format=%(trailers:only)", commit).splitlines()


def _single_attempt_trailer(lines):
    attempt_lines = [line for line in lines if line.startswith("CoCo-Attempt-Id:")]
    if len(attempt_lines) != 1:
        return None
    return attempt_lines[0].removeprefix("CoCo-Attempt-Id:").strip()


def _is_authorized_prior_chain(store, root, project_id, task, attempt_id, base, head):
    if head == base:
        return False
    prior_attempts = [
        a for a in store.find(project_id, "attempt")
        if a.get("task_id") == task["task_id"]
        and a.get("task_revision") == task["task_revision"]
        and a.get("attempt_id") != attempt_id
        and a.get("began_at")
        and not a.get("not_started")
    ]
    if not prior_attempts:
        return False

    prior_by_id = {a["attempt_id"]: a for a in prior_attempts}
    verified_commits = set()
    attempts_with_verified = set()
    for prior_id, prior in prior_by_id.items():
        adopted = prior.get("verified_git_commits")
        if isinstance(adopted, list):
            for sha in adopted:
                if isinstance(sha, str) and sha:
                    verified_commits.add(sha)
                    attempts_with_verified.add(prior_id)
    for row in store.find(project_id, "local_verification"):
        for att_key, sha_key in (("develop_attempt_id", "develop_commit"), ("test_attempt_id", "test_commit")):
            pid, sha = row.get(att_key), row.get(sha_key)
            if pid in prior_by_id and isinstance(sha, str) and sha:
                verified_commits.add(sha)
                attempts_with_verified.add(pid)

    revs = _git_value(root, "rev-list", f"{base}..{head}", "--").splitlines()
    if not revs:
        return False
    max_steps = len(revs)
    required_trailers = {*_runner_scope_trailers(project_id, task), _RUNNER_MODE_TRAILER}
    claimed_fallback = set()
    current = head
    steps = 0
    while current != base:
        steps += 1
        if steps > max_steps:
            return False
        parents = _git_value(root, "show", "-s", "--format=%P", current).split()
        if len(parents) != 1:
            return False
        if current not in verified_commits:
            lines = _commit_trailer_lines(root, current)
            matched_id = _single_attempt_trailer(lines)
            if (
                not matched_id
                or matched_id not in prior_by_id
                or matched_id in attempts_with_verified
                or matched_id in claimed_fallback
                or not required_trailers.issubset(lines)
            ):
                return False
            identities = _git_value(root, "show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce", current).split("\0")
            if identities != _runner_identities(prior_by_id[matched_id])[2]:
                return False
            claimed_fallback.add(matched_id)
        current = parents[0]
    return steps > 0


def _has_non_cache_status(raw):
    if not raw:
        return False
    files, _ = _worktree_changes(raw)
    return any(not (entry["status"] == "added" and _is_cache_artifact(entry["filename"])) for entry in files)


def _require_clean_replay(root, head, parent):
    if _has_non_cache_status(_worktree_status(root)):
        with TemporaryDirectory() as directory:
            index_env = {"GIT_INDEX_FILE": str(Path(directory) / "index")}
            _git(root, "read-tree", head, env_overrides=index_env)
            clean_against_head = not _has_non_cache_status(_git(
                root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=no",
                "--ignore-submodules=none", env_overrides={**index_env, "GIT_OPTIONAL_LOCKS": "0"},
            ).stdout)
        index_at_parent = _git_value(root, "write-tree") == _git_value(root, "rev-parse", parent + "^{tree}")
        if clean_against_head and index_at_parent:
            _git(root, "read-tree", "--reset", head)
    require(not _has_non_cache_status(_worktree_status(root)), "WORKSPACE_HEAD_CHANGED",
            "Worktree HEAD differs from its pinned base")


def commit_worktree_output(store, project, task, attempt):
    binding = validate_workspace(project, task, allow_advanced=True)
    root, base, branch, head = Path(binding["workspace"]), binding["base_commit"], binding["branch"], binding["head"]
    attempt_id = attempt["attempt_id"]
    author, committer, expected_identities = _runner_identities(attempt)
    receipt = {"producer_attempt_id": attempt_id, "author": author, "committer": committer, "signature_status": "unsigned"}
    project_id = project["project_id"]
    required_trailers = (*_runner_scope_trailers(project_id, task), f"CoCo-Attempt-Id: {attempt_id}",
                         _RUNNER_MODE_TRAILER)
    parent = head
    if head != base:
        parents = _git_value(root, "show", "-s", "--format=%P", head).split()
        identities = _git_value(root, "show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce", head).split("\0")
        head_trailers = _commit_trailer_lines(root, head)
        if (len(parents) == 1 and identities == expected_identities
                and _single_attempt_trailer(head_trailers) == attempt_id
                and set(head_trailers).issuperset(required_trailers)
                and (parents[0] == base or _is_authorized_prior_chain(
                    store, root, project_id, task, attempt_id, base, parents[0]))):
            _require_clean_replay(root, head, parents[0])
            return resolve_git_output(store, project, task, head, commit_mode="runner_commit", extra_receipt=receipt)
        require(_is_authorized_prior_chain(store, root, project_id, task, attempt_id, base, head),
                "WORKSPACE_HEAD_CHANGED", "Worktree HEAD differs from its pinned base")

    staged = _git(root, "diff", "--cached", "--name-only", "-z", "--ignore-submodules=none", "--").stdout
    require(not staged, "RESULT_GIT_INDEX_DIRTY", "Worktree Git index already has staged changes")
    initial_status = _worktree_status(root)
    require(initial_status, "RESULT_GIT_EMPTY", "Worktree has no changes to commit")
    files, deleted = _worktree_changes(initial_status)
    # _worktree_changes marks only porcelain ?? entries as added.
    files = [entry for entry in files
             if not (entry["status"] == "added" and _is_cache_artifact(entry["filename"]))]
    require(files, "RESULT_GIT_EMPTY", "Worktree has no changes to commit")
    _, live = changed_paths(task["owned_paths"], files, len(files))
    snapshots = {}
    try:
        for name in sorted(live):
            content, mode = _worktree_file(root, name)
            snapshots[name] = (sha256(content).digest(), mode)
    except OSError as exc:
        raise DeliveryError("RESULT_GIT_CONCURRENT_MODIFICATION", "Cannot capture a changed worktree file") from exc

    def check_snapshot(name):
        message = "Worktree changed during proxy commit preparation"
        try:
            content, mode = _worktree_file(root, name)
        except (OSError, DeliveryError) as exc:
            raise DeliveryError("RESULT_GIT_CONCURRENT_MODIFICATION", message) from exc
        require((sha256(content).digest(), mode) == snapshots[name], "RESULT_GIT_CONCURRENT_MODIFICATION", message)
        return content, mode

    with TemporaryDirectory() as directory:
        index_env = {"GIT_INDEX_FILE": str(Path(directory) / "index")}
        attr_env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        _git(root, "read-tree", parent, env_overrides=index_env)
        for name in sorted(deleted):
            _git(root, "update-index", "--force-remove", "--", name, env_overrides=index_env)
        if snapshots:
            attr_raw = _git(root, "check-attr", "-z", "filter", "--", *snapshots, env_overrides=attr_env).stdout.split(b"\0")
            for index in range(0, len(attr_raw) - 1, 3):
                require(attr_raw[index + 2] in {b"unspecified", b"unset"},
                        "PR_TREE_MODE_UNSUPPORTED", "External Git clean filters are unsupported in runner_commit")
        for name in snapshots:
            content, mode = check_snapshot(name)
            blob = _git_value(
                root, "hash-object", "-w", "--stdin", "--path", name,
                env_overrides={**index_env, **attr_env},
                input_bytes=content,
            )
            _git(root, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{name}", env_overrides=index_env)
        tree = _git_value(root, "write-tree", env_overrides=index_env)

    require(tree != _git_value(root, "rev-parse", parent + "^{tree}"), "RESULT_GIT_EMPTY", "Worktree has no changes to commit")
    require(_worktree_status(root) == initial_status, "RESULT_GIT_CONCURRENT_MODIFICATION",
            "Worktree changed during proxy commit preparation")
    for name in snapshots:
        check_snapshot(name)
    message = "\n".join((f"coco(runner-commit): {task['task_id']} attempt {attempt_id}", "", *required_trailers, ""))
    commit = _git_value(root, "commit-tree", tree, "-p", parent, "--no-gpg-sign", "-m", message, env_overrides={
        "GIT_AUTHOR_NAME": author["name"], "GIT_AUTHOR_EMAIL": author["email"],
        "GIT_COMMITTER_NAME": committer["name"], "GIT_COMMITTER_EMAIL": committer["email"],
    })
    validate_git_changes(root, base, commit, task["owned_paths"], phase_sync=task.get("phase_sync"))
    _git(root, "update-ref", branch, commit, parent)
    _git(root, "read-tree", "--reset", commit)
    return resolve_git_output(store, project, task, commit, commit_mode="runner_commit", extra_receipt=receipt)
