"""Independent contract tests for COCO-BETA-R6: controlled runner_commit for worktree_changes."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

from controller.core import Caller
from controller.errors import DeliveryError
from controller.workspaces import prepare_workspace
from test_controller_contract import ControllerFixture, task


def _git(path: Path, *args: str, extra_env: dict[str, str] | None = None) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(
        [
            "git",
            "--no-replace-objects",
            "-C",
            str(path),
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "user.name=CoCo Fixture",
            "-c",
            "user.email=fixture@example.test",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    return result.stdout.removesuffix("\n")


def _identity_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    raise AssertionError(f"Expected string or dict identity metadata, got {value!r}")


def _ls_tree(repo: Path, commit: str) -> dict[str, tuple[str, str]]:
    raw = _git(repo, "ls-tree", "-r", commit)
    entries: dict[str, tuple[str, str]] = {}
    for line in raw.splitlines():
        meta, relpath = line.split("\t", 1)
        mode, obj_type, obj_hash = meta.split(" ", 2)
        entries[relpath] = (mode, f"{obj_type}:{obj_hash}")
    return entries


def _trailer_lines(commit_body: str) -> set[str]:
    return {line.strip() for line in commit_body.splitlines() if ":" in line}


@dataclass
class RunnerCommitFixture:
    harness: ControllerFixture
    project: str
    repo: Path
    worktree: Path
    base_commit: str
    task_record: dict
    attempt: dict

    def current_task(self) -> dict:
        return self.harness.query("task.get", self.project, task_id=self.task_record["task_id"])

    def current_attempt(self) -> dict:
        return self.harness.query("subagent.status", self.project, attempt_id=self.attempt["attempt_id"])

    def manifest(self, outputs: list[dict], *, summary: str = "") -> dict:
        current = self.current_task()
        project_info = self.harness.query("project.status", self.project)["project"]
        payload = {
            "schema_version": 1,
            "project_id": self.project,
            "task_id": current["task_id"],
            "task_revision": current["task_revision"],
            "task_brief_digest": current["brief_digest"],
            "attempt_id": self.attempt["attempt_id"],
            "authority_epoch": project_info["epoch"],
            "outcome": "OUTPUT_READY",
            "outputs": outputs,
        }
        if summary:
            payload["summary"] = summary
        return payload

    def submit(
        self,
        outputs: list[dict],
        *,
        execution_ended: bool = True,
        exit_code: int | None = 0,
        caller: Caller | None = None,
        request_id: str | None = None,
    ) -> dict:
        current = self.current_task()
        payload = {
            "attempt_id": self.attempt["attempt_id"],
            "expected_revision": current["task_revision"],
            "execution_ended": execution_ended,
            "manifest": self.manifest(outputs),
        }
        if exit_code is not None:
            payload["exit_code"] = exit_code
        return self.harness.write(
            "task.submit_result",
            self.project,
            caller=caller,
            request_id=request_id,
            **payload,
        )["result"]

    def read_git_receipt(self, submitted_task: dict) -> tuple[dict, dict]:
        store = self.harness.controller.store
        manifest_ref = submitted_task["output_manifest_ref"]
        manifest_bytes = store.object_get(self.project, manifest_ref)
        assert sha256(manifest_bytes).hexdigest() == manifest_ref
        normalized_manifest = json.loads(manifest_bytes)
        (git_output,) = normalized_manifest["outputs"]
        receipt_bytes = store.object_get(self.project, git_output["ref"])
        assert sha256(receipt_bytes).hexdigest() == git_output["ref"]
        return git_output, json.loads(receipt_bytes)

    def assert_worktree_changes_rejected(
        self,
        expected_codes: set[str],
        *,
        expected_head: str | None = None,
        execution_ended: bool = True,
        exit_code: int | None = 0,
    ) -> None:
        head_before = expected_head or self.base_commit
        try:
            result = self.submit(
                [{"kind": "worktree_changes", "ref": "worktree"}],
                execution_ended=execution_ended,
                exit_code=exit_code,
            )
        except DeliveryError as exc:
            assert exc.code in expected_codes, (exc.code, exc.as_dict())
            current = self.current_task()
            assert current["state"] not in {"OUTPUT_READY", "DONE"}, current
            assert not current.get("verified_git_commits"), current
            assert not current.get("output_manifest_ref"), current
        else:
            assert result["state"] == "BLOCKED", result
            assert not result.get("verified_git_commits"), result
            assert not result.get("output_manifest_ref"), result
            attempt = self.current_attempt()
            result_error = attempt.get("result_error")
            assert isinstance(result_error, dict), attempt
            assert result_error.get("code") in expected_codes, (result_error, attempt)

        assert _git(self.worktree, "rev-parse", "HEAD") == head_before
        assert _git(self.repo, "rev-parse", "HEAD") == self.base_commit
        assert _git(self.repo, "status", "--porcelain") == ""


@pytest.fixture
def runner_checkout(tmp_path):
    harness = ControllerFixture(tmp_path)
    harness.write_resources(limit=3)
    project = "alpha"
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=main")
    (repo / "owned").mkdir()
    (repo / "outside").mkdir()
    (repo / "owned-sibling").mkdir()
    (repo / "owned" / "existing.txt").write_text("original line\n", encoding="utf-8")
    (repo / "owned" / "to_delete.txt").write_text("obsolete file\n", encoding="utf-8")
    (repo / "owned" / "to_rename.txt").write_text("movable payload\n", encoding="utf-8")
    script = repo / "owned" / "script.sh"
    script.write_text("#!/bin/sh\necho v1\n", encoding="utf-8")
    os.chmod(script, 0o644)
    (repo / "outside" / "protected.txt").write_text("outside file content\n", encoding="utf-8")
    (repo / "owned-sibling" / "protected.txt").write_text("sibling prefix content\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "Initialize R6 base repository")
    base_commit = _git(repo, "rev-parse", "HEAD")

    harness.write(
        "project.register",
        project,
        caller=harness.operator,
        expected_absent=True,
        name="r6-fixture",
        repository_id="repo-r6",
        target_branch="main",
        workspace=str(repo.resolve()),
        policy={},
    )
    baseline_ref = harness.confirm_baseline(project)
    work_task = task("work", owned_paths=["owned"], goal="Apply scoped edits without git index write access.") | {
        "role": "test",
        "kind": "change",
    }
    harness.write(
        "plan.commit",
        project,
        expected_revision=0,
        baseline_ref=baseline_ref,
        tasks=[work_task],
    )
    harness.write("run.start", project, expected_revision=0)
    harness.observe_native()

    prepared = prepare_workspace(
        harness.controller.store,
        project,
        "work",
        expected_revision=1,
        branch="feature/r6-work",
        base_commit=base_commit,
    )
    assert prepared["task_revision"] == 2
    worktree = Path(prepared["workspace"])
    assert worktree != repo

    candidates = harness.query("resources.candidates", project, role="test", config_groups=["g"])
    chain_id = harness.write(
        "subagent.plan_chain",
        project,
        task_id="work",
        expected_revision=prepared["task_revision"],
        config_groups=["g"],
        ordered_option_ids=[candidate["option_id"] for candidate in candidates["candidates"]],
        selection_reason="Run worktree_changes worker attempt.",
    )["result"]["chain_id"]
    reserved = harness.write(
        "subagent.reserve",
        project,
        task_id="work",
        expected_revision=prepared["task_revision"],
        chain_id=chain_id,
        requested_model="first",
        requested_effort="high",
        invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
    )["result"]
    begun = harness.begin(project, reserved)
    bound = harness.attempt_command("bind", project, begun, handle="fixture:seatbelt-worker")

    fixture = RunnerCommitFixture(
        harness=harness,
        project=project,
        repo=repo,
        worktree=worktree,
        base_commit=base_commit,
        task_record=prepared,
        attempt=bound,
    )
    try:
        yield fixture
    finally:
        harness.controller.close()


def test_runner_commit_creates_verified_commit_for_add_modify_delete_rename_and_exec_bit(runner_checkout):
    """COCO-BETA-R6: worktree_changes proxy commit handles add/modify/delete/rename/0o755 with dual attribution and trailers."""
    fx = runner_checkout
    attempt_id = fx.attempt["attempt_id"]

    # Pure filesystem edits inside owned_paths without invoking git add or git commit.
    added_exec = fx.worktree / "owned" / "added_exec.sh"
    added_exec.write_text("#!/bin/sh\necho added\n", encoding="utf-8")
    os.chmod(added_exec, 0o755)

    (fx.worktree / "owned" / "existing.txt").write_text("updated line\n", encoding="utf-8")
    script = fx.worktree / "owned" / "script.sh"
    script.write_text("#!/bin/sh\necho v2\n", encoding="utf-8")
    os.chmod(script, 0o755)

    (fx.worktree / "owned" / "to_delete.txt").unlink()
    (fx.worktree / "owned" / "to_rename.txt").rename(fx.worktree / "owned" / "renamed.txt")

    submitted = fx.submit(
        [{"kind": "worktree_changes", "ref": "worktree"}],
        execution_ended=True,
        exit_code=0,
    )

    assert submitted["state"] == "OUTPUT_READY"
    attempt_after = fx.current_attempt()
    assert attempt_after["state"] == "SUCCEEDED"
    assert attempt_after["terminal_confirmed"] is True

    new_sha = _git(fx.worktree, "rev-parse", "HEAD")
    assert new_sha != fx.base_commit
    assert submitted["verified_git_commits"] == [new_sha]
    assert _git(fx.worktree, "rev-parse", fx.task_record["worktree_branch"]) == new_sha
    assert _git(fx.worktree, "show", "-s", "--format=%P", new_sha) == fx.base_commit
    assert _git(fx.worktree, "status", "--porcelain") == ""
    assert _git(fx.repo, "rev-parse", "HEAD") == fx.base_commit
    assert _git(fx.repo, "status", "--porcelain") == ""

    # Verify exact committed tree paths, modes (including 100755), and contents.
    tree_entries = _ls_tree(fx.worktree, new_sha)
    assert tree_entries["owned/added_exec.sh"][0] == "100755"
    assert tree_entries["owned/script.sh"][0] == "100755"
    assert tree_entries["owned/existing.txt"][0] == "100644"
    assert tree_entries["owned/renamed.txt"][0] == "100644"
    assert "owned/to_delete.txt" not in tree_entries
    assert "owned/to_rename.txt" not in tree_entries
    assert tree_entries["outside/protected.txt"][0] == "100644"

    assert _git(fx.worktree, "show", f"{new_sha}:owned/added_exec.sh") == "#!/bin/sh\necho added"
    assert _git(fx.worktree, "show", f"{new_sha}:owned/existing.txt") == "updated line"
    assert _git(fx.worktree, "show", f"{new_sha}:owned/renamed.txt") == "movable payload"
    assert _git(fx.worktree, "show", f"{new_sha}:owned/script.sh") == "#!/bin/sh\necho v2"

    # Verify distinct Worker Author vs CoCo Runner Committer and required trailers on the real Git commit.
    author_name = _git(fx.worktree, "show", "-s", "--format=%an", new_sha)
    author_email = _git(fx.worktree, "show", "-s", "--format=%ae", new_sha)
    committer_name = _git(fx.worktree, "show", "-s", "--format=%cn", new_sha)
    committer_email = _git(fx.worktree, "show", "-s", "--format=%ce", new_sha)
    commit_body = _git(fx.worktree, "show", "-s", "--format=%B", new_sha)

    assert author_name.startswith("CoCo Worker ("), author_name
    assert fx.attempt["requested_model"] in author_name, author_name
    assert author_email == f"worker+{attempt_id}@coco.local"
    assert committer_name == "CoCo Runner"
    assert committer_email == "runner@coco.local"
    assert author_name != committer_name
    assert author_email != committer_email

    trailers = _trailer_lines(commit_body)
    assert "CoCo-Task-Id: work" in trailers, commit_body
    assert f"CoCo-Attempt-Id: {attempt_id}" in trailers, commit_body
    assert "CoCo-Commit-Mode: runner_commit" in trailers, commit_body

    # Verify stored git output receipt in Store.
    git_output, receipt = fx.read_git_receipt(submitted)
    assert git_output["kind"] == "object"
    assert git_output["source_kind"] == "git_commit"
    assert git_output["commit"] == new_sha
    assert receipt["kind"] == "git_commit"
    assert receipt["commit"] == new_sha
    assert receipt["base_commit"] == fx.base_commit
    assert receipt["tree"] == _git(fx.worktree, "rev-parse", f"{new_sha}^{{tree}}")
    assert receipt["commit_mode"] == "runner_commit"
    assert receipt["producer_attempt_id"] == attempt_id
    assert receipt["signature_status"] == "unsigned"
    assert f"worker+{attempt_id}@coco.local" in _identity_text(receipt["author"])
    assert "CoCo Worker" in _identity_text(receipt["author"])
    assert "runner@coco.local" in _identity_text(receipt["committer"])
    assert "CoCo Runner" in _identity_text(receipt["committer"])
    assert receipt["author"] != receipt["committer"]
    (patch_meta,) = receipt["objects"]
    assert patch_meta["kind"] == "patch"
    assert fx.harness.controller.store.object_get(fx.project, patch_meta["ref"])


def test_worker_commit_path_remains_compatible(runner_checkout):
    """COCO-BETA-R6: existing worker_commit ({'kind': 'git_commit', 'ref': sha}) continues to work cleanly."""
    fx = runner_checkout
    (fx.worktree / "owned" / "existing.txt").write_text("worker direct commit\n", encoding="utf-8")
    _git(fx.worktree, "add", "--", "owned/existing.txt")
    _git(fx.worktree, "commit", "-m", "Worker direct git commit")
    worker_sha = _git(fx.worktree, "rev-parse", "HEAD")
    assert worker_sha != fx.base_commit

    submitted = fx.submit(
        [{"kind": "git_commit", "ref": worker_sha}],
        execution_ended=True,
        exit_code=0,
    )

    assert submitted["state"] == "OUTPUT_READY"
    assert submitted["verified_git_commits"] == [worker_sha]
    assert _git(fx.worktree, "rev-parse", "HEAD") == worker_sha
    git_output, receipt = fx.read_git_receipt(submitted)
    assert git_output["source_kind"] == "git_commit"
    assert git_output["commit"] == worker_sha
    assert receipt["commit"] == worker_sha
    assert receipt["base_commit"] == fx.base_commit
    assert receipt.get("commit_mode", "worker_commit") == "worker_commit"


def test_runner_commit_crash_recovery_adopts_existing_matching_commit_read_only(runner_checkout):
    """COCO-BETA-R6: pre-SQLite crash after proxy commit adopts the exact existing commit SHA without creating a second commit."""
    fx = runner_checkout
    attempt_id = fx.attempt["attempt_id"]
    harness_name = fx.attempt["option"]["entry"]["harness"]
    model_name = fx.attempt["requested_model"]

    # Simulate crash right after commit creation on task["worktree_branch"] before SQLite commit.
    (fx.worktree / "owned" / "existing.txt").write_text("committed before crash\n", encoding="utf-8")
    _git(fx.worktree, "add", "--", "owned/existing.txt")
    commit_message = (
        "CoCo runner commit for task work\n\n"
        f"CoCo-Project-Id: {fx.project}\n"
        "CoCo-Task-Id: work\n"
        f"CoCo-Task-Revision: {fx.task_record['task_revision']}\n"
        f"CoCo-Attempt-Id: {attempt_id}\n"
        "CoCo-Commit-Mode: runner_commit\n"
    )
    _git(
        fx.worktree,
        "commit",
        "-m",
        commit_message,
        extra_env={
            "GIT_AUTHOR_NAME": f"CoCo Worker ({harness_name}:{model_name})",
            "GIT_AUTHOR_EMAIL": f"worker+{attempt_id}@coco.local",
            "GIT_COMMITTER_NAME": "CoCo Runner",
            "GIT_COMMITTER_EMAIL": "runner@coco.local",
        },
    )
    preexisting_sha = _git(fx.worktree, "rev-parse", "HEAD")
    assert preexisting_sha != fx.base_commit
    assert _git(fx.worktree, "show", "-s", "--format=%P", preexisting_sha) == fx.base_commit
    assert _git(fx.worktree, "status", "--porcelain") == ""

    submitted = fx.submit(
        [{"kind": "worktree_changes", "ref": "worktree"}],
        execution_ended=True,
        exit_code=0,
    )

    assert submitted["state"] == "OUTPUT_READY"
    assert submitted["verified_git_commits"] == [preexisting_sha]
    assert fx.current_attempt()["state"] == "SUCCEEDED"
    assert _git(fx.worktree, "rev-parse", "HEAD") == preexisting_sha
    assert _git(fx.worktree, "rev-list", "--count", f"{fx.base_commit}..HEAD") == "1"
    assert _git(fx.worktree, "status", "--porcelain") == ""

    _, receipt = fx.read_git_receipt(submitted)
    assert receipt["commit"] == preexisting_sha
    assert receipt["base_commit"] == fx.base_commit
    assert receipt["commit_mode"] == "runner_commit"
    assert receipt["producer_attempt_id"] == attempt_id
    assert receipt["signature_status"] == "unsigned"


@pytest.mark.parametrize(
    "violation",
    ["modified_outside", "untracked_outside", "prefix_collision_outside", "deleted_outside"],
    ids=["modified_outside", "untracked_outside", "prefix_collision_outside", "deleted_outside"],
)
def test_runner_commit_rejects_out_of_scope_changes_and_preserves_user_files(runner_checkout, violation):
    """COCO-BETA-R6: modified/untracked/deleted/prefix-collision files outside owned_paths fail with PR_PATH_SCOPE_VIOLATION."""
    fx = runner_checkout
    (fx.worktree / "owned" / "existing.txt").write_text("valid scoped edit\n", encoding="utf-8")

    sentinel_path = None
    sentinel_content = None
    if violation == "modified_outside":
        sentinel_path = fx.worktree / "outside" / "protected.txt"
        sentinel_content = "user modified outside file\n"
        sentinel_path.write_text(sentinel_content, encoding="utf-8")
    elif violation == "untracked_outside":
        sentinel_path = fx.worktree / "outside" / "user_untracked_notes.txt"
        sentinel_content = "keep this untracked user file intact\n"
        sentinel_path.write_text(sentinel_content, encoding="utf-8")
    elif violation == "prefix_collision_outside":
        sentinel_path = fx.worktree / "owned-sibling" / "protected.txt"
        sentinel_content = "modified sibling prefix directory\n"
        sentinel_path.write_text(sentinel_content, encoding="utf-8")
    else:
        (fx.worktree / "outside" / "protected.txt").unlink()

    fx.assert_worktree_changes_rejected({"PR_PATH_SCOPE_VIOLATION"})

    assert (fx.worktree / "owned" / "existing.txt").read_text(encoding="utf-8") == "valid scoped edit\n"
    if sentinel_path is not None:
        assert sentinel_path.is_file()
        assert sentinel_path.read_text(encoding="utf-8") == sentinel_content
    else:
        assert not (fx.worktree / "outside" / "protected.txt").exists()


def test_runner_commit_rejects_pre_staged_dirty_index_without_touching_index_or_worktree(runner_checkout):
    """COCO-BETA-R6: pre-staged Git index changes fail with RESULT_GIT_INDEX_DIRTY leaving index and worktree untouched."""
    fx = runner_checkout
    target = fx.worktree / "owned" / "existing.txt"
    target.write_text("pre-staged content\n", encoding="utf-8")
    _git(fx.worktree, "add", "--", "owned/existing.txt")
    cached_before = _git(fx.worktree, "diff", "--cached", "--name-status")
    assert cached_before

    fx.assert_worktree_changes_rejected({"RESULT_GIT_INDEX_DIRTY"})

    assert _git(fx.worktree, "diff", "--cached", "--name-status") == cached_before
    assert target.read_text(encoding="utf-8") == "pre-staged content\n"


def test_runner_commit_rejects_clean_worktree_with_zero_changes(runner_checkout):
    """COCO-BETA-R6: clean worktree with no changes fails with RESULT_GIT_EMPTY."""
    fx = runner_checkout
    assert _git(fx.worktree, "status", "--porcelain") == ""

    fx.assert_worktree_changes_rejected({"RESULT_GIT_EMPTY"})

    assert _git(fx.worktree, "status", "--porcelain") == ""


@pytest.mark.parametrize("kind", ["symlink", "nested_git_repo"], ids=["symlink_in_owned", "nested_git_in_owned"])
def test_runner_commit_rejects_symlink_and_nested_git_inside_owned_paths(runner_checkout, kind):
    """COCO-BETA-R6: symlinks and nested .git repositories inside owned_paths fail with PR_TREE_MODE_UNSUPPORTED."""
    fx = runner_checkout
    (fx.worktree / "owned" / "existing.txt").write_text("edited alongside unsupported entry\n", encoding="utf-8")

    if kind == "symlink":
        link = fx.worktree / "owned" / "escape_link"
        link.symlink_to("../outside/protected.txt")
    else:
        nested = fx.worktree / "owned" / "nested_subrepo"
        nested.mkdir()
        _git(nested, "init", "--initial-branch=main")
        (nested / "inner.txt").write_text("nested repo content\n", encoding="utf-8")
        _git(nested, "add", "inner.txt")
        _git(nested, "commit", "-m", "Nested repository commit")

    fx.assert_worktree_changes_rejected({"PR_TREE_MODE_UNSUPPORTED"})

    assert (fx.worktree / "owned" / "existing.txt").read_text(encoding="utf-8") == "edited alongside unsupported entry\n"
    if kind == "symlink":
        assert (fx.worktree / "owned" / "escape_link").is_symlink()
    else:
        assert (fx.worktree / "owned" / "nested_subrepo" / ".git").exists()


@pytest.mark.parametrize(
    "case",
    ["unrelated_commit", "different_attempt_trailer"],
    ids=["unrelated_commit", "different_attempt_trailer"],
)
def test_runner_commit_rejects_unexpected_head_change(runner_checkout, case):
    """COCO-BETA-R6: HEAD != base_commit without matching attempt runner-commit trailers fails with WORKSPACE_HEAD_CHANGED."""
    fx = runner_checkout
    (fx.worktree / "owned" / "existing.txt").write_text("advanced head edit\n", encoding="utf-8")
    _git(fx.worktree, "add", "--", "owned/existing.txt")
    if case == "unrelated_commit":
        message = "Unrelated commit on task branch without runner trailers"
    else:
        message = (
            "Runner commit belonging to another attempt\n\n"
            "CoCo-Task-Id: work\n"
            "CoCo-Attempt-Id: other-attempt-999\n"
            "CoCo-Commit-Mode: runner_commit\n"
        )
    _git(fx.worktree, "commit", "-m", message)
    moved_head = _git(fx.worktree, "rev-parse", "HEAD")
    assert moved_head != fx.base_commit

    fx.assert_worktree_changes_rejected({"WORKSPACE_HEAD_CHANGED"}, expected_head=moved_head)


def test_runner_commit_rejects_open_execution_ended_false(runner_checkout):
    """COCO-BETA-R6: proxy commit MUST NOT run while execution_ended=False (writer still open)."""
    fx = runner_checkout
    (fx.worktree / "owned" / "existing.txt").write_text("writer still running\n", encoding="utf-8")

    fx.assert_worktree_changes_rejected(
        {"STATE_CONFLICT", "RESULT_INVALID"},
        execution_ended=False,
        exit_code=None,
    )

    assert (fx.worktree / "owned" / "existing.txt").read_text(encoding="utf-8") == "writer still running\n"


def test_runner_commit_rejects_coexisting_open_attempt_on_same_task(runner_checkout):
    """COCO-BETA-R6: co-existing open attempt on the same task blocks proxy commit with STATE_CONFLICT."""
    fx = runner_checkout
    (fx.worktree / "owned" / "existing.txt").write_text("coexisting writer edit\n", encoding="utf-8")

    sibling_attempt = {
        **fx.attempt,
        "attempt_id": "attempt-coexisting-open",
        "ticket": "ticket-coexisting-open",
        "state": "SUSPECT",
        "terminal_confirmed": False,
        "created_at": time.time(),
    }
    sibling_attempt.pop("revision", None)
    fx.harness.controller.store.put(fx.project, "attempt", "attempt-coexisting-open", sibling_attempt, None)

    fx.assert_worktree_changes_rejected({"STATE_CONFLICT"}, execution_ended=True, exit_code=0)

    assert (fx.worktree / "owned" / "existing.txt").read_text(encoding="utf-8") == "coexisting writer edit\n"
