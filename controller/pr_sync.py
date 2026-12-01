"""Advance an independently authored Test PR onto a verified phase commit."""

from pathlib import Path
from tempfile import TemporaryDirectory

from .changes import _TASK_FIELDS
from .errors import require
from .storage import canonical, digest
from .workspaces import _git, validate_workspace


SYNC = "pr.sync.prepare"
READY = "pr.ready"
READY_RECONCILE = "pr.ready.reconcile"


def _require_settled(store, scope, task_id):
    from .verification import has_pending_test_verification_write

    require(all(attempt.get("terminal_confirmed") is True for attempt in store.find(scope, "attempt")
                if attempt["task_id"] == task_id), "OPERATION_UNKNOWN", "Resolve the Test execution before syncing the PR")
    pending = store.db.execute(
        "SELECT 1 FROM outbox WHERE scope=? AND status IN ('PREPARED','DISPATCHED','UNKNOWN') AND kind NOT IN ('launch',?)"
        " AND (json_extract(data,'$.task_id')=? OR json_extract(data,'$.intent.task_id')=?)",
        (scope, SYNC, task_id, task_id),
    ).fetchone()
    require(pending is None and not has_pending_test_verification_write(store, scope, task_id),
            "OPERATION_UNKNOWN", "Reconcile the earlier write for this Test PR before syncing")


def prepare(flow, scope, project, payload, expected):
    task_id = payload["task_id"]
    task, pr = flow._task_pr(scope, task_id)
    require(task["revision"] == expected and pr["revision"] == payload["expected_pr_revision"],
            "STATE_CONFLICT", "Test task or PR revision changed")
    attempt = flow.store.get(scope, "attempt", task["current_attempt_id"])
    require(task["role"] == "test" and task["state"] in {"OUTPUT_READY", "VERIFYING"}
            and not task.get("pending_change_id") and attempt["state"] == "SUCCEEDED"
            and attempt.get("terminal_confirmed") is True,
            "DEPENDENCY_UNSATISFIED", "Sync requires a completed Test attempt with an unmerged PR")
    _require_settled(flow.store, scope, task_id)
    repository = int(project["repository_id"])
    owner = flow.store.get(scope, "branch_push", digest([repository, task["worktree_branch"]]))
    head = owner["head_sha"]
    require(owner["task_id"] == task_id and owner["role"] == "test" and owner["attempt_id"] == attempt["attempt_id"]
            and owner["task_revision"] == task["task_revision"] and owner["authority_epoch"] == project["epoch"]
            and pr.get("head_sha", head) == head and head in task["verified_git_commits"]
            and task["worktree_branch"] == "refs/heads/" + pr["head_ref"]
            and task.get("output_manifest_ref"),
            "EVIDENCE_STALE", "Test branch must match its confirmed App push and adopted attempt")
    declared = (pr.get("expected_failure") or {}).get("waiting_on_task_id")
    pairs = [pair["develop_task_id"] for pair in flow._policy(project).get("pr_pairs", []) if pair["test_task_id"] == task_id]
    if declared:
        pairs.append(declared)
    require(len(set(pairs)) == 1, "VERIFICATION_PAIR_MISMATCH", "Bind the independent Develop PR for this Test PR")
    development, develop_pr = flow._task_pr(scope, pairs[0])
    proof = develop_pr.get("integration") or {}
    require(development["role"] == "develop" and development["state"] == "DONE"
            and develop_pr["number"] != pr["number"] and develop_pr["base_ref"] == pr["base_ref"]
            and proof.get("write_mode") in {"atomic_base", "native_merge_queue"}
            and proof.get("repository_id") == repository and develop_pr.get("actual_merged") is True
            and proof.get("number") == develop_pr["number"] and proof.get("base_ref") == develop_pr["base_ref"]
            and proof.get("head_ref") == develop_pr["head_ref"] and proof.get("merge_commit") == develop_pr.get("merge_commit"),
            "DEPENDENCY_UNSATISFIED", "Require the prior protected Develop integration on this phase")
    return {"task": task, "pr": pr, "owner": owner, "develop_pr": develop_pr, "phase": payload["phase_commit"]}


def observe(flow, scope, project, lookup):
    from .git_push import _local_git, _scratch_commits

    task, pr, owner, develop_pr, phase = (lookup[key] for key in ("task", "pr", "owner", "develop_pr", "phase"))
    role, head, base_ref = "test", owner["head_sha"], pr["base_ref"]
    require(base_ref.startswith("phase/") and phase != task["worktree_base_commit"] and len(head) == len(phase),
            "EVIDENCE_STALE", "Supply the new phase commit for the bound Test PR")
    remote = flow.adapter.pull_request(role, pr["number"])
    require(flow._matches_pr(project, pr, remote) and remote["state"] == "open" and remote["merged"] is False
            and remote["head_sha"] == head and flow.adapter.branch_sha(role, pr["head_ref"]) == head
            and flow.adapter.branch_sha(role, base_ref) == phase,
            "GITHUB_PR_HEAD_CHANGED", "The live PR, head, or phase no longer matches the sync input")
    developed = flow.adapter.pull_request(role, develop_pr["number"])
    merge = develop_pr["integration"]["merge_commit"]
    require(flow._matches_pr(project, develop_pr, developed) and developed["merged"] is True
            and developed["head_sha"] == develop_pr["integration"]["head_sha"] and developed["merge_commit_sha"] == merge
            and flow.adapter.is_ancestor(role, merge, phase)
            and flow.adapter.is_ancestor(role, task["worktree_base_commit"], phase),
            "EVIDENCE_STALE", "Current phase must include the recorded Develop integration and earlier Test base")
    binding = validate_workspace(project, task, allow_advanced=True)
    flow.store.object_get(scope, task["output_manifest_ref"])
    flow.store.object_get(scope, owner["git_output_receipt_ref"])
    workspace = binding["workspace"]
    require(binding["head"] == head and not _git(workspace, "--no-optional-locks", "status", "--porcelain").stdout,
            "WORKSPACE_CONFLICT", "Require the clean, previously pushed Test worktree")
    with TemporaryDirectory(prefix="coco-test-sync-", dir=flow.store.root) as directory:
        bare = Path(directory).resolve() / "sync.git"
        _scratch_commits(workspace, bare, [head, phase])
        require(all(_local_git(bare, "merge-base", "--is-ancestor", x, y, check=False).returncode == 1
                    for x, y in ((head, phase), (phase, head))),
                "PR_SYNC_NOT_APPLICABLE", "Require a Test branch that diverged from the new phase")
        merged = _local_git(bare, "merge-tree", "--write-tree", head, phase, check=False)
        require(merged.returncode == 0, "PR_SYNC_MERGE_CONFLICT", "Resolve the Test and phase conflict before retrying sync")
        tree = merged.stdout.splitlines()[0].decode("ascii")
    require(flow.adapter.branch_sha(role, base_ref) == phase and flow.adapter.branch_sha(role, pr["head_ref"]) == head,
            "GITHUB_PR_HEAD_CHANGED", "A branch changed during Test sync preparation")
    old_task = {key: value for key, value in task.items() if key not in {"workspace", "worktree_common_dir"}}
    return {"head_sha": head, "phase_commit": phase, "tree": tree, "pr_number": pr["number"], "pr_revision": pr["revision"],
            "develop_merge": merge, "base_ref": base_ref, "head_ref": pr["head_ref"],
            "previous_pr_ref": flow.store.object_put(scope, canonical(pr)),
            "previous_task_ref": flow.store.object_put(scope, canonical(old_task))}


def bind_input(store, scope, task, facts):
    inherited = {"baseline_ref", "spec_workflow_profile", "run_id", "workspace", "worktree_branch", "worktree_common_dir"}
    updated = {key: value for key, value in task.items() if key in _TASK_FIELDS or key in inherited}
    history = {key: task[key] for key in ("output_manifest_ref", "required_object_refs", "rules_snapshot_ref") if key in task}
    history["previous_pr_ref"] = facts["previous_pr_ref"]
    previous_task = facts["previous_task_ref"]
    history["previous_task_ref"] = previous_task
    updated.update(state="READY", task_revision=task["task_revision"] + 1, worktree_base_commit=facts["phase_commit"],
                   phase_sync={key: value for key, value in facts.items() if key != "previous_task_ref"},
                   previous_task_ref=previous_task, phase_sync_history=history)
    updated["brief_digest"] = digest(updated)
    return store.put(scope, "task", task["task_id"], updated, task["revision"])


def check_push(adapter, pin, *, observed_update):
    sync = pin["phase_sync"]
    remote = adapter.pull_request("test", sync["pr_number"])
    head = pin["head_sha"] if observed_update else pin["previous_sha"]
    require(remote["number"] == sync["pr_number"] and remote["head_ref"] == sync["head_ref"]
            and remote["base_ref"] == sync["base_ref"] and remote["repository_id"] == pin["repository_id"]
            and remote["head_repository_id"] == pin["repository_id"] and remote["head_sha"] == head
            and remote["state"] == "open" and remote["merged"] is False,
            "GITHUB_PR_HEAD_CHANGED", "Test push must match the original PR and refs")
    if not observed_update:
        require(adapter.branch_sha("test", sync["base_ref"]) == sync["phase_commit"],
                "EVIDENCE_STALE", "Phase moved after the approved sync input was frozen")


def adopt_push(store, scope, task, pin):
    sync = pin["phase_sync"]
    pr = store.get(scope, "github_pr", task["task_id"])
    require(task.get("phase_sync") == sync and task["task_revision"] == pin["task_revision"]
            and task["current_attempt_id"] == pin["attempt_id"] and pin["head_sha"] in task["verified_git_commits"]
            and pr["revision"] == sync["pr_revision"] and pr["number"] == sync["pr_number"],
            "EVIDENCE_STALE", "Test task or original PR changed before push adoption")
    fields = {"task_id", "role", "number", "remote_id", "head_ref", "base_ref", "url", "operation_id", "operation_marker",
              "review_history", "review_requests"}
    rebound = {key: value for key, value in pr.items() if key in fields}
    saved = store.put(scope, "github_pr", task["task_id"], {**rebound, "task_revision": task["task_revision"],
                      "task_brief_digest": task["brief_digest"], "attempt_id": pin["attempt_id"], "head_sha": pin["head_sha"],
                      "base_sha": sync["phase_commit"], "expected_failure": None, "previous_pr_ref": sync["previous_pr_ref"],
                      "phase_sync_history": {key: value for key, value in task["phase_sync_history"].items()
                                             if key != "previous_pr_ref"}},
                      pr["revision"])
    store.put(scope, "task", task["task_id"], {**task, "github_pr_number": pr["number"]}, task["revision"])
    return {"pr_number": saved["number"], "pr_revision": saved["revision"]}
