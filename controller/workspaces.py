"""Prepare and reconcile a local Git worktree bound to one task revision."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess

from .errors import DeliveryError, require
from .storage import canonical, digest


_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_INTENT = "workspace_intent"


def _git(path, *arguments, check=True, env=None, env_overrides=None, input_bytes=None):
    # Git repository and index overrides from the authority process cannot select
    # the repository for a different project. Do not dispatch checkout hooks.
    if env is None:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    else:
        env = dict(env)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if env_overrides:
        env.update(env_overrides)
    result = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(path), "-c", f"core.hooksPath={os.devnull}", *arguments],
        capture_output=True, env=env, check=False, input=input_bytes,
    )
    if check and result.returncode:
        raise DeliveryError(
            "WORKSPACE_GIT_ERROR", f"Git {arguments[0]} failed",
            details={"path": str(path), "stderr": os.fsdecode(result.stderr).strip()},
        )
    return result


def _git_value(path, *arguments, **kwargs):
    return os.fsdecode(_git(path, *arguments, **kwargs).stdout).removesuffix("\n")


def registered_checkout_digest(project):
    identity = [project["project_id"], project["epoch"], project["repository_id"],
                project["workspace"], project.get("workspace_binding_revision", 0)]
    if "previous_run_id" in project:
        identity.append(project["run_id"])
    return digest(identity)


def _repo(path):
    require(isinstance(path, str) and bool(path), "WORKSPACE_REQUIRED", "Project needs a local Git checkout")
    root = Path(path).resolve()
    actual = Path(_git_value(root, "rev-parse", "--show-toplevel")).resolve()
    require(root == actual, "WORKSPACE_CONFLICT", "Workspace must identify the Git checkout root")
    common = _git_value(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return root, Path(common).resolve()


def _branch_ref(branch):
    require(isinstance(branch, str) and bool(branch) and "\0" not in branch,
            "INPUT_INVALID", "A task branch is required")
    name = branch.removeprefix("refs/heads/")
    require(bool(name) and not name.startswith(("-", "refs/")) and name != "HEAD",
            "INPUT_INVALID", "Expected a local Git branch name")
    return "refs/heads/" + name


def _checked_commit(path, commit):
    require(isinstance(commit, str) and _COMMIT.fullmatch(commit), "INPUT_INVALID",
            "Use the full immutable Git commit ID for the worktree base")
    resolved = _git(path, "rev-parse", "--verify", "--end-of-options", commit + "^{commit}", check=False)
    require(resolved.returncode == 0 and resolved.stdout.decode("ascii").strip() == commit,
            "WORKSPACE_BASE_UNAVAILABLE", "Worktree base must be a local commit object")
    return commit


def _registered(project_root, target):
    records = _git(project_root, "worktree", "list", "--porcelain", "-z").stdout.split(b"\0\0")
    for record in records:
        fields = {}
        for field in record.split(b"\0"):
            key, _, value = field.partition(b" ")
            fields[key] = value
        if b"worktree" in fields and Path(os.fsdecode(fields[b"worktree"])) == target:
            return fields
    return None


def _check_owned_paths(root, owned_paths):
    for item in owned_paths:
        require(isinstance(item, str) and bool(item) and "\0" not in item,
                "INPUT_INVALID", "Owned paths must be nonempty repository-relative paths")
        relative = Path(item)
        require(not relative.is_absolute() and not PureWindowsPath(item).drive and ".." not in relative.parts,
                "WORKSPACE_SCOPE_VIOLATION", "Owned path must stay inside the task checkout")
        try:
            actual = (root / relative).resolve()
        except (OSError, RuntimeError) as exc:
            raise DeliveryError("WORKSPACE_SCOPE_VIOLATION", f"Cannot resolve owned path: {item}") from exc
        require(actual.is_relative_to(root), "WORKSPACE_SCOPE_VIOLATION", f"Owned path escapes checkout: {item}")


def validate_workspace(project, task, *, allow_advanced=False, initial_head=None):
    """Verify the bound checkout, branch, base, and actual paths before dispatch."""
    project_root, project_common = _repo(project.get("workspace"))
    workspace = task.get("workspace")
    require(isinstance(workspace, str) and bool(workspace), "WORKSPACE_REQUIRED", "Prepare the task worktree first")
    target = Path(workspace)
    require(target.is_absolute() and target.resolve() == target and target != project_root,
            "WORKSPACE_CONFLICT", "Task worktree path no longer identifies its own checkout")
    branch = task["worktree_branch"]
    base = task["worktree_base_commit"]
    registration = _registered(project_root, target)
    require(registration is not None and b"prunable" not in registration
            and registration.get(b"branch") == os.fsencode(branch),
            "WORKSPACE_CONFLICT", "Task worktree is missing or registered on another branch")
    _, actual_common = _repo(workspace)
    require(actual_common == project_common == Path(task["worktree_common_dir"]),
            "WORKSPACE_CONFLICT", "Task worktree does not share the bound repository")
    head = _git_value(target, "rev-parse", "--verify", "HEAD^{commit}")
    require(registration.get(b"HEAD") == head.encode("ascii"), "WORKSPACE_CONFLICT",
            "Worktree HEAD changed during verification")
    if initial_head is not None:
        require(head == initial_head, "WORKSPACE_HEAD_CHANGED", "Test sync must start at its pinned prior head")
    elif head != base:
        require(allow_advanced and _git(target, "merge-base", "--is-ancestor", base, head, check=False).returncode == 0,
                "WORKSPACE_HEAD_CHANGED", "Worktree HEAD differs from its pinned base")
    _check_owned_paths(target, task["owned_paths"])
    return {"workspace": workspace, "branch": branch, "base_commit": base, "head": head,
            "common_dir": str(project_common)}


@contextmanager
def _transaction(store):
    require(not store.db.in_transaction, "STATE_CONFLICT", "Workspace preparation owns its short transactions")
    store.db.execute("BEGIN IMMEDIATE")
    try:
        yield
        store.db.execute("COMMIT")
    except BaseException:
        if store.db.in_transaction:
            store.db.execute("ROLLBACK")
        raise


def _intent(store, project_id, task_id):
    row = store.db.execute("SELECT revision,data FROM records WHERE scope=? AND kind=? AND id=?",
                           (project_id, _INTENT, task_id)).fetchone()
    return {**json.loads(row["data"]), "revision": row["revision"]} if row else None


def _intent_id(task_id, input_revision):
    return task_id if input_revision == 1 else digest([task_id, input_revision])


def workspace_intent(store, scope, payload, selected_run):
    """Find the intent for exactly this job's worktree input."""
    from .stages import INITIAL_RUN_ID

    task_id, revision = payload.get("task_id"), payload.get("expected_revision")
    if not isinstance(task_id, str) or type(revision) is not int or revision < 1:
        return None
    intent = _intent(store, scope, _intent_id(task_id, revision))
    if (intent is None or intent["task_id"] != task_id
            or intent["expected_task_revision"] != revision or intent.get("run_id", INITIAL_RUN_ID) != selected_run
            or intent["worktree_base_commit"] != payload.get("base_commit")):
        return None
    branch = intent["worktree_branch"]
    if payload.get("branch") in (branch, branch.removeprefix("refs/heads/")):
        return intent
    return None


def workspace_receipt(store, scope, payload, selected_run):
    intent = workspace_intent(store, scope, payload, selected_run)
    if intent is not None and intent["state"] == "BOUND":
        return intent["result"]
    return None


def _before_dispatch(store, project_id, task, expected_revision):
    from .stages import attempt_open

    if task["task_revision"] != expected_revision:
        raise DeliveryError("STATE_CONFLICT", "Task input revision changed",
                            details={"expected_revision": expected_revision, "current_revision": task["task_revision"]})
    require(task["state"] in {"PLANNED", "READY"}, "STATE_CONFLICT", "Worktree must be prepared before dispatch")
    require(not task.get("workspace") and not task.get("pending_change_id"), "STATE_CONFLICT",
            "A bound or suspended task cannot prepare another checkout for the same input")
    require(not any(
        attempt["task_id"] == task["task_id"] and (
            attempt_open(attempt)
            or (attempt["state"] not in {"SUCCEEDED", "FAILED", "CANCELLED", "SUPERSEDED"}
                and not (task.get("fresh_workspace_reset") and attempt["state"] == "LOST"
                         and attempt.get("task_revision", expected_revision) < expected_revision))
            or (attempt.get("task_revision") == expected_revision and attempt.get("began_at"))
        )
        for attempt in store.find(project_id, "attempt")
    ), "STATE_CONFLICT", "A task with a started or unresolved attempt cannot be rebound")


def _project_matches(project, request):
    from .stages import INITIAL_RUN_ID, require_current_run

    require_current_run(project, request.get("run_id", INITIAL_RUN_ID))
    require(project.get("control_status") != "RECOVERY_READ_ONLY"
            and project.get("authority_status") != "RECOVERY_READ_ONLY",
            "AUTHORITY_LOST", "Restore local project authority before preparing its worktree")
    require(project["workspace"] == request["project_workspace"] and project["epoch"] == request["epoch"],
            "STATE_CONFLICT", "Project workspace or authority changed during worktree preparation")


def _create_checkout(project_root, target, branch, base):
    require(not target.exists() and not target.is_symlink(), "WORKSPACE_CONFLICT",
            "Task worktree path already exists without a matching Git registration")
    result = _git(project_root, "worktree", "add", "-b", branch.removeprefix("refs/heads/"),
                  "--", str(target), base, check=False)
    if result.returncode and _registered(project_root, target) is None:
        exists = _git(project_root, "show-ref", "--verify", "--quiet", branch, check=False)
        raise DeliveryError(
            "WORKSPACE_BRANCH_CONFLICT" if exists.returncode == 0 else "WORKSPACE_GIT_ERROR",
            "Git did not create the requested worktree",
            details={"branch": branch, "stderr": os.fsdecode(result.stderr).strip()},
        )


def prepare_workspace(store, project_id, task_id, *, expected_revision, branch, base_commit, expected_run_id=None):
    """Record intent, reconcile Git, and atomically bind the independent checkout."""
    from .stages import require_current_run, run_id

    try:
        require(not store.db.in_transaction, "STATE_CONFLICT", "Workspace preparation owns its short transactions")
        require(type(expected_revision) is int and expected_revision > 0, "INPUT_INVALID",
                "Expected a positive task input revision")
        require(isinstance(base_commit, str) and _COMMIT.fullmatch(base_commit), "INPUT_INVALID",
                "Expected a full immutable Git commit ID")
        require(all(isinstance(value, str) and value for value in (project_id, task_id)),
                "INPUT_INVALID", "Project and task identifiers are required")
        branch = _branch_ref(branch)
        project = store.get(project_id, "project", project_id)
        require_current_run(project, expected_run_id)
        selected_run = run_id(project)
        parent = store.root.resolve() / "projects" / digest(project_id) / "worktrees"
        if "previous_run_id" in project:
            parent /= digest(selected_run)
        intent_id = _intent_id(task_id, expected_revision)
        generation = digest(task_id) if expected_revision == 1 else intent_id
        target = parent / generation
        require(parent.resolve() == parent, "WORKSPACE_CONFLICT", "Task worktree directory must not traverse a symlink")
    except DeliveryError as exc:
        exc.details["operation_status"] = "REJECTED"
        raise
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = target.with_suffix(".lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _prepare_locked(store, project_id, task_id, expected_revision, branch, base_commit, target, intent_id, selected_run)


def _prepare_locked(store, project_id, task_id, expected_revision, branch, base_commit, target, intent_id, selected_run):
    from .stages import require_current_run

    intent = _intent(store, project_id, intent_id)
    try:
        project = store.get(project_id, "project", project_id)
        require_current_run(project, selected_run)
        original = store.get(project_id, "task", task_id)
        request = {
            "project_workspace": project.get("workspace"), "epoch": project["epoch"],
            "workspace": str(target), "worktree_branch": branch, "worktree_base_commit": base_commit,
            "expected_task_revision": expected_revision,
        }
        if "previous_run_id" in project:
            request["run_id"] = selected_run
        _project_matches(project, request)
        if intent:
            require(all(intent.get(field) == value for field, value in request.items()), "WORKSPACE_CONFLICT",
                    "A different worktree request is already recorded for this task")
            if intent["state"] == "BOUND":
                return intent["result"]
        _before_dispatch(store, project_id, original, expected_revision)
        project_root, common = _repo(request["project_workspace"])
        require(not target.is_relative_to(project_root), "WORKSPACE_CONFLICT",
                "Task worktree must be outside the project checkout")
        require(_git(project_root, "check-ref-format", branch, check=False).returncode == 0,
                "INPUT_INVALID", "Invalid Git branch name")
        _checked_commit(project_root, base_commit)
        if "previous_run_id" in project:
            floor = _checked_commit(project_root, project["base_commit"])
            require(_git(project_root, "merge-base", "--is-ancestor", floor, base_commit, check=False).returncode == 0,
                    "EVIDENCE_STALE", "Worktree base must include the approved stage base commit")
        binding = {"workspace": str(target), "worktree_branch": branch, "worktree_base_commit": base_commit,
                   "worktree_common_dir": str(common)}
        if intent is None:
            require(_registered(project_root, target) is None and not target.exists() and not target.is_symlink(),
                    "WORKSPACE_CONFLICT", "Task worktree path is already occupied")
            require(_git(project_root, "show-ref", "--verify", "--quiet", branch, check=False).returncode != 0,
                    "WORKSPACE_BRANCH_CONFLICT", "Task branch already exists")
            previous_ref = store.object_put(project_id, canonical(original))
            with _transaction(store):
                _project_matches(store.get(project_id, "project", project_id), request)
                current = store.get(project_id, "task", task_id)
                _before_dispatch(store, project_id, current, expected_revision)
                require(current["revision"] == original["revision"], "STATE_CONFLICT",
                        "Task record changed during worktree preparation")
                intent = store.put(project_id, _INTENT, intent_id, {
                    **request, "worktree_common_dir": str(common), "state": "PREPARED",
                    "previous_task_ref": previous_ref, "task_id": task_id,
                }, None)
                store.event(project_id, "workspace.prepare_intent", {"task_id": task_id, "branch": branch, "base_commit": base_commit})
    except DeliveryError as exc:
        if intent is None:
            exc.details["operation_status"] = "REJECTED"
        raise
    require(intent["worktree_common_dir"] == str(common), "WORKSPACE_CONFLICT",
            "Git repository no longer matches the recorded worktree intent")

    if _registered(project_root, target) is None:
        _create_checkout(project_root, target, branch, base_commit)
    validate_workspace(project, {**original, **binding})

    with _transaction(store):
        _project_matches(store.get(project_id, "project", project_id), request)
        current = store.get(project_id, "task", task_id)
        _before_dispatch(store, project_id, current, expected_revision)
        require(current["brief_digest"] == original["brief_digest"], "STATE_CONFLICT",
                "Task brief changed during worktree preparation")
        updated = {**current, **binding, "task_revision": expected_revision + 1}
        updated.pop("fresh_workspace_reset", None)
        updated["brief_digest"] = digest({
            "previous_brief_digest": current["brief_digest"], "task_revision": updated["task_revision"], **binding,
        })
        result = store.put(project_id, "task", task_id, updated, current["revision"])
        store.put(project_id, _INTENT, intent_id, {**intent, "state": "BOUND", "result": result}, intent["revision"])
        store.event(project_id, "workspace.bound", {"task_id": task_id, "task_revision": result["task_revision"],
                                                    "branch": branch, "base_commit": base_commit})
    return result
