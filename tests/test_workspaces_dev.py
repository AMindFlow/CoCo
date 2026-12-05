"""Real local Git checks for task checkout preparation and recovery."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

import pytest

from controller.errors import DeliveryError
from controller.storage import Store, digest
from controller import workspaces


PROJECT = "fixture/project"
BASE_REVISION = 1


def git(path, *arguments):
    return subprocess.run(
        ["git", "-C", str(path), *arguments], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def workspace_repo(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    git(source, "init", "-b", "main")
    (source / "src").mkdir()
    (source / "src" / "code.txt").write_text("base\n")
    git(source, "add", ".")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false", "commit", "-m", "base")
    store = Store(tmp_path / "authority")
    project = store.put(PROJECT, "project", PROJECT, {
        "project_id": PROJECT, "workspace": str(source), "epoch": 1, "control_status": "RUNNING",
    }, None)
    try:
        yield store, project, git(source, "rev-parse", "HEAD")
    finally:
        store.close()


def put_task(store, identifier, role="develop", owned_paths=("src/",)):
    task = {
        "task_id": identifier, "role": role, "kind": "change", "task_revision": BASE_REVISION,
        "state": "READY", "owned_paths": list(owned_paths),
    }
    return store.put(PROJECT, "task", identifier, {**task, "brief_digest": digest(task)}, None)


def prepare(store, task, commit, *, branch="work/fix"):
    return workspaces.prepare_workspace(
        store, PROJECT, task, expected_revision=BASE_REVISION, branch=branch, base_commit=commit,
    )


def test_develop_and_test_receive_independent_git_checkouts(workspace_repo):
    store, project, base = workspace_repo
    original = put_task(store, "../develop")
    put_task(store, "tests/preview", role="test", owned_paths=("tests/",))
    development = prepare(store, "../develop", base)
    testing = prepare(store, "tests/preview", base, branch="refs/heads/work/test")
    source = Path(project["workspace"])
    develop_root = Path(development["workspace"])
    test_root = Path(testing["workspace"])
    assert len({source, develop_root, test_root}) == 3
    assert develop_root.parent == test_root.parent == store.root / "projects" / digest(PROJECT) / "worktrees"
    assert development["task_revision"] == original["task_revision"] + 1
    assert development["brief_digest"] != original["brief_digest"]
    assert workspaces.validate_workspace(project, development)["head"] == base
    assert workspaces.validate_workspace(project, testing)["branch"] == "refs/heads/work/test"
    (develop_root / "src" / "code.txt").write_text("develop change\n")
    assert (source / "src" / "code.txt").read_text() == "base\n"
    assert (test_root / "src" / "code.txt").read_text() == "base\n"
    intent = store.get(PROJECT, "workspace_intent", "../develop")
    assert json.loads(store.object_get(PROJECT, intent["previous_task_ref"])) == original


def test_binding_rejects_changed_checkout_branch_head_and_symlink(workspace_repo, tmp_path):
    store, project, base = workspace_repo
    put_task(store, "task")
    bound = prepare(store, "task", base)
    with pytest.raises(DeliveryError, match="own checkout") as wrong_cwd:
        workspaces.validate_workspace(project, {**bound, "workspace": project["workspace"]})
    assert wrong_cwd.value.code == "WORKSPACE_CONFLICT"

    checkout = Path(bound["workspace"])
    outside = tmp_path / "outside"
    outside.mkdir()
    (checkout / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(DeliveryError) as escaped:
        workspaces.validate_workspace(project, {**bound, "owned_paths": ["escape/new.txt"]})
    assert escaped.value.code == "WORKSPACE_SCOPE_VIOLATION"

    git(checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "advanced")
    with pytest.raises(DeliveryError) as advanced:
        workspaces.validate_workspace(project, bound)
    assert advanced.value.code == "WORKSPACE_HEAD_CHANGED"
    assert workspaces.validate_workspace(project, bound, allow_advanced=True)["head"] != base

    git(checkout, "switch", "-c", "work/unexpected")
    with pytest.raises(DeliveryError) as wrong_branch:
        workspaces.validate_workspace(project, bound)
    assert wrong_branch.value.code == "WORKSPACE_CONFLICT"


def test_same_branch_and_stale_task_revision_do_not_create_another_tree(workspace_repo):
    store, project, base = workspace_repo
    put_task(store, "first")
    put_task(store, "second")
    first = prepare(store, "first", base)
    with pytest.raises(DeliveryError) as branch_exists:
        prepare(store, "second", base)
    assert branch_exists.value.code == "WORKSPACE_BRANCH_CONFLICT"
    with pytest.raises(DeliveryError) as stale:
        workspaces.prepare_workspace(
            store, PROJECT, "second", expected_revision=2, branch="work/distinct", base_commit=base,
        )
    assert stale.value.code == "STATE_CONFLICT"
    assert "workspace" not in store.get(PROJECT, "task", "second")
    output = git(project["workspace"], "worktree", "list", "--porcelain")
    assert output.count("worktree ") == 2
    assert first["workspace"] in output


def test_lost_receipt_reconciles_intent_and_git_tree_once(workspace_repo, monkeypatch):
    store, project, base = workspace_repo
    put_task(store, "fixture")
    verify = workspaces.validate_workspace
    invoke = workspaces._git

    def asserted_git(path, *arguments, **options):
        assert not store.db.in_transaction
        if arguments[:2] == ("worktree", "add"):
            record = store.get(PROJECT, "workspace_intent", "fixture")
            assert record["state"] == "PREPARED"
            assert record["worktree_base_commit"] == base
        return invoke(path, *arguments, **options)

    def lose_receipt(*args, **kwargs):
        verify(*args, **kwargs)
        raise OSError("lost workspace receipt")

    monkeypatch.setattr(workspaces, "_git", asserted_git)
    monkeypatch.setattr(workspaces, "validate_workspace", lose_receipt)
    with pytest.raises(OSError, match="lost workspace receipt"):
        prepare(store, "fixture", base)
    assert store.get(PROJECT, "task", "fixture")["task_revision"] == BASE_REVISION
    registration = git(project["workspace"], "worktree", "list", "--porcelain")

    monkeypatch.setattr(workspaces, "validate_workspace", verify)
    prepared = prepare(store, "fixture", base)
    assert prepare(store, "fixture", base) == prepared
    assert git(project["workspace"], "worktree", "list", "--porcelain") == registration
    assert store.get(PROJECT, "workspace_intent", "fixture")["state"] == "BOUND"


def test_preparation_refuses_task_with_pending_attempt(workspace_repo):
    store, project, base = workspace_repo
    put_task(store, "reserved")
    store.put(PROJECT, "attempt", "queued-attempt", {"task_id": "reserved", "state": "QUEUED"}, None)
    with pytest.raises(DeliveryError) as busy:
        prepare(store, "reserved", base)
    assert busy.value.code == "STATE_CONFLICT"
    assert git(project["workspace"], "worktree", "list", "--porcelain").count("worktree ") == 1


def test_concurrent_same_intent_binds_one_worktree(workspace_repo):
    store, project, base = workspace_repo
    put_task(store, "same-task")

    def invoke():
        thread_store = Store(store.root)
        try:
            return prepare(thread_store, "same-task", base)
        finally:
            thread_store.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(invoke)
        second = executor.submit(invoke)
        assert first.result() == second.result()

    assert store.get(PROJECT, "task", "same-task")["task_revision"] == BASE_REVISION + 1
    assert git(project["workspace"], "worktree", "list", "--porcelain").count("worktree ") == 2
