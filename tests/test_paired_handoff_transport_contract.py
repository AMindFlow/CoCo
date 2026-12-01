"""Exercise the paired handoff and authority gates through two actual CLI daemons."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from test_execution_contract import ExecutionProject, checkout, git, start_daemon_with_fault
from test_handoff_contract import assert_read_only_writer_boundary, handoff_job
from test_transport_contract import LocalDelivery, local_delivery


@pytest.fixture
def paired(local_delivery, checkout):
    source = local_delivery
    repo, base = checkout
    project = ExecutionProject(source, repo)
    state = project.read("project.status")["project"]
    checkpoint = project.write("checkpoint.create", expected_revision=state["revision"])["checkpoint_id"]
    project.write("run.pause", expected_revision=state["control_revision"])

    workspace = source.workspace / "target-machine"
    workspace.mkdir()
    target_repo = workspace / "checkout"
    git(workspace, "clone", "--no-local", str(repo), str(target_repo))
    assert git(target_repo, "rev-parse", "HEAD") == base
    resources = workspace / "orchestrator.json"
    resources.write_bytes(source.resources.read_bytes())
    with TemporaryDirectory(prefix="cc-") as directory:
        target = LocalDelivery(Path(directory), workspace, resources)
        try:
            target.start()
            target_authority = target.cli("handoff.authority", scope_id="authority", request_id="identify-target")
            yield source, project, target, target_authority["authority_id"], target_repo, checkpoint
        finally:
            target.close()


def rejected(daemon, command, code, **payload):
    reply = daemon.cli_process(command, payload)
    assert reply.returncode != 0
    assert json.loads(reply.stderr)["error"]["code"] == code


def prepare_input(project, target_id):
    return {
        "scope_id": "alpha", "target_authority_id": target_id, "target_project_id": "restored",
        "expected_revision": project.read("project.status")["project"]["revision"],
    }


def test_paired_handoff_fences_source_and_requires_verified_pairing_before_target_runs(paired):
    source, project, target, target_id, target_repo, checkpoint = paired
    original_boundary = project.read("project.status")["project"]["permission_boundary"]
    assert "may remain active" not in original_boundary.casefold()
    assert "blocks new project credentials and github writes" not in original_boundary.casefold()
    prepare = prepare_input(project, target_id) | {"request_id": "prepare-paired-handoff"}
    receipt = source.cli("handoff.prepare", **prepare)
    assert receipt["authority_status"] == "RELINQUISHED"
    assert receipt["checkpoint_id"] == checkpoint
    assert source.cli("handoff.prepare", **prepare) == receipt
    fenced = project.read("project.status")["project"]
    assert fenced["authority_status"] == "RELINQUISHED"
    assert fenced["control_status"] == "RECOVERY_READ_ONLY"
    assert_read_only_writer_boundary(fenced)

    for command, details in (
        ("run.resume", {"expected_revision": fenced["control_revision"]}),
        ("object.put", {"content": "Attempted post-fence mutation"}),
        ("credential.issue", {"role": "leader", "identity": "source-leader"}),
        ("project.attach", {"expected_revision": fenced["revision"], "workspace": fenced["workspace"]}),
        ("workspace.prepare", {"task_id": "work", "expected_revision": 1, "branch": "feature/late",
                               "base_commit": git(Path(fenced["workspace"]), "rev-parse", "HEAD")}),
    ):
        rejected(source, command, "AUTHORITY_LOST", scope_id="alpha", request_id=f"fenced-{command}", **details)
    assert project.read("project.status")["project"] == fenced

    key = source.workspace / "paired-transfer.key"
    generated = handoff_job(source, "handoff.keygen", scope_id="authority", request_id="paired-key", key_file=str(key))
    assert generated["status"] == "SUCCEEDED", generated
    bundle = source.workspace / "paired-transfer.coco"
    exported = handoff_job(
        source, "handoff.export", scope_id="alpha", request_id="paired-export",
        expected_revision=fenced["revision"], prepare_id=receipt["prepare_id"],
        key_file=str(key), destination=str(bundle),
    )
    assert exported["status"] == "SUCCEEDED", exported
    imported = handoff_job(
        target, "handoff.import", scope_id="authority", request_id="paired-import", expected_absent=True,
        key_file=str(key), source=str(bundle), target_project_id="restored",
    )
    assert imported["status"] == "SUCCEEDED", imported
    restored = target.cli("project.status", scope_id="restored")["project"]
    assert restored["control_status"] == "RECOVERY_READ_ONLY"
    assert_read_only_writer_boundary(restored)
    attached = target.cli(
        "project.attach", scope_id="restored", request_id="attach-target", expected_revision=restored["revision"],
        workspace=str(target_repo),
    )["result"]
    target.cli(
        "resources.observe", scope_id="authority", request_id="observe-target",
        observation={"signal": "HOST_EXPOSED", "source": "target-fixture", "harness": "fixture"},
    )
    apply = {
        "scope_id": "restored", "request_id": "activate-target", "expected_revision": attached["revision"],
        "checkpoint_id": checkpoint,
    }
    before_apply = target.cli("project.status", scope_id="restored")["project"]
    assert before_apply["revision"] == attached["revision"]
    rejected(target, "recover.apply", "AUTHORITY_SOURCE_UNVERIFIED", **apply)
    assert target.cli("project.status", scope_id="restored")["project"] == before_apply

    config = target.home / "recovery-sources.json"
    config.write_text(json.dumps({receipt["source_authority_id"]: str(source.home.resolve())}), encoding="utf-8")
    config.chmod(0o600)
    active = target.cli("recover.apply", **apply)
    assert active["authority_status"] == "ACTIVE"
    assert active["authority_boundary"] == "COOPERATIVE_LOCAL_AUTHORITY"
    assert active["checkpoint_id"] == checkpoint
    assert active["rebuild_tasks"] == ["work"]
    assert target.cli("recover.apply", **apply) == active
    usable = target.cli("project.status", scope_id="restored")
    assert usable["project"]["control_status"] == "RUNNING"
    assert usable["project"]["permission_boundary"] == original_boundary
    assert usable["project"]["epoch"] > fenced["epoch"]
    assert usable["tasks"][0]["state"] == "READY"
    rejected(source, "run.resume", "AUTHORITY_LOST", scope_id="alpha", request_id="fenced-after-claim",
             expected_revision=fenced["control_revision"])


def test_failed_release_smoke_observation_does_not_hold_source_authority(paired):
    source, project, _, target_id, _, checkpoint = paired
    evidence = handoff_job(
        source, "release.smoke.observe", scope_id="alpha", request_id="observe-unconfigured-release",
        candidate_id="rc1", expected_revision=1, workflow_run_id=44, run_attempt=1, artifact_id=88,
    )
    assert evidence["error"]["code"] == "GITHUB_REPOSITORY_UNBOUND"
    assert evidence["status"] == "FAILED"
    receipt = source.cli("handoff.prepare", request_id="after-smoke-rejection", **prepare_input(project, target_id))
    assert receipt["authority_status"] == "RELINQUISHED" and receipt["checkpoint_id"] == checkpoint


def test_paired_handoff_refuses_live_then_uncertain_workspace_job(paired):
    source, project, _, target_id, _, _ = paired
    source.close()
    start_daemon_with_fault(source, """
import asyncio
from controller.daemon import main
from controller.jobs import Jobs

original = Jobs.perform

async def interruptible_job(self, scope, job_id, work):
    if self.core.store.get(scope, "job", job_id)["command"] == "workspace.prepare":
        await asyncio.Future()
    else:
        await original(self, scope, job_id, work)

Jobs.perform = interruptible_job
main()
""")
    current = project.read("project.status")["project"]
    job = source.cli(
        "workspace.prepare", scope_id="alpha", request_id="queue-workspace", task_id="work", expected_revision=1,
        branch="feature/in-flight", base_commit=git(Path(current["workspace"]), "rev-parse", "HEAD"),
    )["job_id"]
    assert source.cli("job.status", scope_id="alpha", job_id=job)["status"] == "RUNNING"
    prepare = prepare_input(project, target_id)
    try:
        rejected(source, "handoff.prepare", "HANDOFF_SOURCE_NOT_QUIESCENT", request_id="while-running", **prepare)
    finally:
        source.daemon.kill()
        source.daemon.wait(timeout=5)
    source.start()

    assert source.cli("job.status", scope_id="alpha", job_id=job)["status"] == "UNKNOWN"
    rejected(source, "handoff.prepare", "HANDOFF_SOURCE_NOT_QUIESCENT", request_id="while-unknown", **prepare)
    still_paused = project.read("project.status")["project"]
    assert still_paused["control_status"] == "PAUSED"
    assert still_paused.get("authority_status") != "RELINQUISHED"
