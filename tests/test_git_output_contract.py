"""D.5 Git-output Oracle against real, independently created task worktrees."""

import json
import shlex
import sys
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import pytest

from controller.errors import DeliveryError
from controller.outputs import resolve_git_output
from controller.storage import Store

from test_execution_contract import git


@dataclass
class GitOutputFixture:
    root: Path
    repo: Path
    worktree: Path
    base: str
    project: dict
    task: dict
    store: Store

    def commit(self, message):
        git(self.worktree, "add", "-A")
        git(self.worktree, "commit", "-m", message)
        return git(self.worktree, "rev-parse", "HEAD")

    def resolve(self, commit):
        return resolve_git_output(self.store, self.project, self.task, commit)


@pytest.fixture
def output_checkout(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    (repo / "owned").mkdir()
    (repo / "owned-sibling").mkdir()
    (repo / "owned" / "tracked.txt").write_text("Original task file.\n", encoding="utf-8")
    (repo / "owned" / "asset.bin").write_bytes(b"\0initial binary bytes\xff")
    (repo / "owned" / "legacy-link").symlink_to("asset.bin")
    (repo / "owned-sibling" / "protected.txt").write_text("Original restricted file.\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "Pin the fixture base")
    base = git(repo, "rev-parse", "HEAD")
    worktree = tmp_path / "task-worktree"
    git(repo, "worktree", "add", "-b", "feature/task", str(worktree), base)
    project = {"project_id": "alpha", "workspace": str(repo.resolve())}
    task = {
        "task_id": "work",
        "task_revision": 2,
        "workspace": str(worktree.resolve()),
        "worktree_branch": "refs/heads/feature/task",
        "worktree_base_commit": base,
        "worktree_common_dir": git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"),
        "owned_paths": ["owned"],
    }
    store = Store(tmp_path / "state")
    try:
        yield GitOutputFixture(tmp_path, repo, worktree, base, project, task, store)
    finally:
        store.close()


def test_git_output_binary_receipt_restores_the_exact_commit_tree(output_checkout):
    fixture = output_checkout
    git(fixture.worktree, "mv", "owned/tracked.txt", "owned/file with a tab\tin its name.txt")
    (fixture.worktree / "owned" / "asset.bin").write_bytes(bytes(range(256)))
    commit = fixture.commit("Rename scoped text and change scoped binary")

    output = fixture.resolve(commit)

    assert output["kind"] == "object"
    assert output["source_kind"] == "git_commit"
    assert output["commit"] == commit
    receipt_bytes = fixture.store.object_get("alpha", output["ref"])
    assert sha256(receipt_bytes).hexdigest() == output["ref"]
    receipt = json.loads(receipt_bytes)
    tree = git(fixture.worktree, "rev-parse", f"{commit}^{{tree}}")
    assert receipt["commit"] == commit
    assert receipt["base_commit"] == fixture.base
    assert receipt["tree"] == tree
    assert (receipt["task_id"], receipt["task_revision"]) == ("work", 2)
    (patch_ref,) = output["required_object_refs"]
    assert receipt["objects"] == [{"kind": "patch", "ref": patch_ref}]
    patch_bytes = fixture.store.object_get("alpha", patch_ref)
    assert sha256(patch_bytes).hexdigest() == patch_ref
    assert b"GIT binary patch" in patch_bytes

    base_bundle = fixture.root / "base.bundle"
    replica = fixture.root / "replica"
    git(fixture.repo, "bundle", "create", str(base_bundle), "refs/heads/main")
    git(fixture.root, "clone", "--branch", "main", str(base_bundle), str(replica))
    assert git(replica, "rev-parse", "HEAD") == fixture.base
    patch_path = fixture.root / "received.patch"
    patch_path.write_bytes(patch_bytes)
    git(replica, "apply", "--index", "--binary", str(patch_path))
    assert git(replica, "write-tree") == tree
    assert git(fixture.repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("reference", ["short", "symbolic", "different_full_commit"])
def test_git_output_requires_the_bound_worktree_full_head(output_checkout, reference):
    fixture = output_checkout
    (fixture.worktree / "owned" / "tracked.txt").write_text("Tracked work.\n", encoding="utf-8")
    head = fixture.commit("Create a normal task commit")
    submitted = {"short": head[:12], "symbolic": "HEAD", "different_full_commit": fixture.base}[reference]

    with pytest.raises(DeliveryError) as missing_binding:
        fixture.resolve(submitted)

    assert missing_binding.value.code == "RESULT_GIT_INVALID"


def test_git_output_rejects_head_from_divergent_history(output_checkout):
    fixture = output_checkout
    tree = git(fixture.repo, "rev-parse", "HEAD^{tree}")
    unrelated = git(fixture.worktree, "commit-tree", tree, "-m", "Unrelated root")
    git(fixture.worktree, "update-ref", "refs/heads/feature/task", unrelated, fixture.base)

    with pytest.raises(DeliveryError) as divergent:
        fixture.resolve(unrelated)

    assert divergent.value.code == "WORKSPACE_HEAD_CHANGED"


@pytest.mark.parametrize("operation", ["rename_out", "rename_in", "delete_outside", "prefix_collision"])
def test_git_output_checks_both_rename_sides_deletions_and_literal_scope(output_checkout, operation):
    fixture = output_checkout
    outside = "owned-sibling/protected.txt"
    if operation == "rename_out":
        git(fixture.worktree, "mv", "owned/tracked.txt", "owned-sibling/moved.txt")
    elif operation == "rename_in":
        git(fixture.worktree, "mv", outside, "owned/moved.txt")
    elif operation == "delete_outside":
        git(fixture.worktree, "rm", outside)
    else:
        (fixture.worktree / outside).write_text("Changed outside the literal path segment.\n", encoding="utf-8")
    head = fixture.commit("Change paths crossing task ownership")

    with pytest.raises(DeliveryError) as outside_scope:
        fixture.resolve(head)

    assert outside_scope.value.code == "PR_PATH_SCOPE_VIOLATION"


def test_git_output_rejects_history_with_reverted_out_of_scope_edit(output_checkout):
    fixture = output_checkout
    outside = fixture.worktree / "owned-sibling" / "protected.txt"
    original = outside.read_bytes()
    outside.write_text("Intermediate out-of-scope contents.\n", encoding="utf-8")
    fixture.commit("Change a protected path")
    outside.write_bytes(original)
    (fixture.worktree / "owned" / "tracked.txt").write_text("Allowed final tree change.\n", encoding="utf-8")
    head = fixture.commit("Restore protected path while changing owned text")
    assert git(fixture.worktree, "diff", "--name-only", fixture.base, head) == "owned/tracked.txt"

    with pytest.raises(DeliveryError) as historical_scope:
        fixture.resolve(head)

    assert historical_scope.value.code == "PR_PATH_SCOPE_VIOLATION"


@pytest.mark.parametrize("mode_change", ["new_symlink", "old_symlink", "new_gitlink"])
def test_git_output_refuses_unsafe_changed_entry_modes(output_checkout, mode_change):
    fixture = output_checkout
    if mode_change == "new_symlink":
        (fixture.worktree / "owned" / "new-link").symlink_to("tracked.txt")
        head = fixture.commit("Add an in-scope symlink")
    elif mode_change == "old_symlink":
        git(fixture.worktree, "rm", "owned/legacy-link")
        head = fixture.commit("Delete the existing symlink")
    else:
        git(fixture.worktree, "update-index", "--add", "--cacheinfo", f"160000,{fixture.base},owned/gitlink")
        git(fixture.worktree, "commit", "-m", "Add an in-scope Git link")
        head = git(fixture.worktree, "rev-parse", "HEAD")

    with pytest.raises(DeliveryError) as unsupported_mode:
        fixture.resolve(head)

    assert unsupported_mode.value.code == "PR_TREE_MODE_UNSUPPORTED"


def test_git_output_does_not_trust_repository_replace_refs(output_checkout):
    fixture = output_checkout
    (fixture.worktree / "owned-sibling" / "protected.txt").write_text("Out of scope.\n", encoding="utf-8")
    head = fixture.commit("Touch a protected path")
    base_tree = git(fixture.repo, "rev-parse", f"{fixture.base}^{{tree}}")
    replacement = git(fixture.repo, "commit-tree", base_tree, "-p", fixture.base, "-m", "Replacement tree only")
    git(fixture.repo, "replace", head, replacement)

    with pytest.raises(DeliveryError) as outside_scope:
        fixture.resolve(head)

    assert outside_scope.value.code == "PR_PATH_SCOPE_VIOLATION"


@pytest.mark.parametrize("driver_command", ["textconv", "command"])
def test_git_output_does_not_invoke_repository_supplied_diff_driver(output_checkout, driver_command):
    fixture = output_checkout
    common = Path(fixture.task["worktree_common_dir"])
    (common / "info" / "attributes").write_text("owned/tracked.txt diff=fixture\n", encoding="utf-8")
    marker = fixture.root / "diff-driver-invoked"
    driver = fixture.root / "diff_driver.py"
    driver.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")
    git(
        fixture.repo, "config", f"diff.fixture.{driver_command}",
        shlex.join([sys.executable, str(driver)]),
    )
    (fixture.worktree / "owned" / "tracked.txt").write_text("Changed scoped text.\n", encoding="utf-8")
    head = fixture.commit("Change file with a local Git driver configured")

    output = fixture.resolve(head)

    assert output["commit"] == head
    assert not marker.exists()
    git(fixture.worktree, "diff", "--ext-diff", "--textconv", fixture.base, head)
    assert marker.exists()
