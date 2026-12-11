"""FR-083 independently verifies the activation branch at the spec snapshot gate."""

import asyncio
from contextlib import closing
import json

from controller.specs import build_effective_snapshot
from controller.storage import Store
from test_controller_contract import task
from test_execution_contract import git, start_daemon_with_fault
from test_serial_integration_contract import read, wait
from test_specs_dev import DIMENSIONS, STAGE_PATHS, item
from test_transport_contract import local_delivery


def record_spec(workspace, number, text):
    spec = workspace / STAGE_PATHS["official"]
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text(item(number, text))
    git(workspace, "add", str(spec))
    git(workspace, "commit", "-m", f"Record requirement {number}")
    return git(workspace, "rev-parse", "HEAD")


def activation_repository(workspace):
    git(workspace, "init", "-b", "main")
    main = record_spec(workspace, 1, "Use the approved main behavior.")
    git(workspace, "switch", "-c", "phase/proposal")
    phase = record_spec(workspace, 2, "Proposed phase behavior has not been activated.")
    return main, phase


def register_snapshot_scope(daemon, scope):
    return daemon.cli("project.register", scope_id=scope, request_id=f"register-{scope}", expected_absent=True,
                      name=scope, repository_id="123", target_branch="phase/proposal", workspace=str(daemon.workspace),
                      policy={}, spec_profile={"profile_id": "dimension-sdd-v1", "activation_ref": "refs/heads/main"})["result"]


def result(daemon, receipt, scope):
    async def observe():
        async with asyncio.timeout(5):
            return await wait(daemon.home, receipt, scope=scope)

    return asyncio.run(observe())


def snapshot(daemon, scope, label, commit):
    receipt = daemon.cli("specs.snapshot", scope_id=scope, request_id=label, dimensions=DIMENSIONS,
                         official_commit=commit, changes=[], decisions={})
    return result(daemon, receipt, scope)


def approval_payload(scope, label, job_id):
    return {"scope_id": scope, "request_id": label, "expected_revision": 0, "snapshot_job_ids": [job_id],
            "baseline": {"requirements": ["Review the selected specification"]}, "actor_id": "fixture-reviewer",
            "raw_message": "Approve the exact observed specification snapshot."}


def test_only_current_activation_ref_can_produce_new_official_evidence(local_delivery):
    daemon = local_delivery
    main, phase = activation_repository(daemon.workspace)
    register_snapshot_scope(daemon, "specs")
    phase_structure = result(daemon, daemon.cli("specs.validate", scope_id="specs", request_id="phase-structure",
                                               dimensions=DIMENSIONS, commit=phase), "specs")
    assert phase_structure["status"] == "SUCCEEDED"
    assert phase_structure["result"]["structural_check_result"] == "PASS"
    off_branch = snapshot(daemon, "specs", "phase-is-unapproved", phase)
    assert (off_branch["status"], off_branch["error"]["code"]) == ("FAILED", "EVIDENCE_STALE")

    official = snapshot(daemon, "specs", "actual-main", main)
    assert official["status"] == "SUCCEEDED", official
    assert official["result"]["official_ref"] == {"commit": main, "activation_ref": "refs/heads/main",
        "path": "docs/specs/official", "observation_source": "local_git_exact_ref"}
    approved = daemon.cli("baseline.confirm", **approval_payload("specs", "approve-main", official["job_id"]))["result"]
    assert approved["effective_specs_digest"] == official["result"]["digest"]

    git(daemon.workspace, "switch", "main")
    next_main = record_spec(daemon.workspace, 3, "Approved main moved after the fixed snapshot.")
    assert next_main != main
    stale = snapshot(daemon, "specs", "main-was-moved", main)
    assert (stale["status"], stale["error"]["code"]) == ("FAILED", "EVIDENCE_STALE")
    daemon.cli("plan.commit", scope_id="specs", request_id="plan-approved-snapshot", expected_revision=0,
               baseline_ref=approved["baseline_ref"], tasks=[task("review")])
    planned = daemon.cli("task.get", scope_id="specs", task_id="review")
    assert planned["effective_specs_digest"] == official["result"]["digest"]


def test_legacy_success_without_activation_proof_cannot_create_a_baseline(local_delivery):
    daemon = local_delivery
    _, phase = activation_repository(daemon.workspace)
    project = register_snapshot_scope(daemon, "pending")
    validated = result(daemon, daemon.cli("specs.validate", scope_id="pending", request_id="validate-phase",
                                         dimensions=DIMENSIONS, commit=phase), "pending")
    assert validated["result"]["structural_check_result"] == "PASS"
    profile = project["spec_profile"]
    # Older Controllers accepted a pinned commit supplied by the caller and named it main.
    legacy = build_effective_snapshot(profile, {"commit": phase, "activation_ref": "refs/heads/main", "path": "docs/specs/official"},
                                      validated["result"]["entries"], [], [], {})
    daemon.close()
    with closing(Store(daemon.home)) as state:
        state.put("pending", "job", "old-success", {"job_id": "old-success", "command": "specs.snapshot",
                  "status": "SUCCEEDED", "result": legacy}, None)
    daemon.start()
    history = daemon.cli("job.status", scope_id="pending", job_id="old-success")
    assert history["status"] == "SUCCEEDED" and history["result"]["official_ref"]["commit"] == phase
    rejected = daemon.cli_process("baseline.confirm", approval_payload("pending", "try-old-job", "old-success"))
    assert rejected.returncode != 0 and json.loads(rejected.stderr)["error"]["code"] == "EVIDENCE_STALE"
    after = daemon.cli("project.status", scope_id="pending")["project"]
    assert after["state"] == "DRAFT" and after["baseline_revision"] == 0


def test_snapshot_keeps_its_original_checkout_when_registering_a_replacement(local_delivery):
    daemon = local_delivery
    directory = daemon.workspace
    replacement = directory / "replacement"
    source = directory / "source"
    source.mkdir()
    replacement.mkdir()
    daemon.workspace = source
    old_main, _ = activation_repository(source)
    git(replacement, "init", "-b", "main")
    new_main = record_spec(replacement, 3, "Effective rules of the replacement checkout.")
    initial = register_snapshot_scope(daemon, "attach")
    reading, release = (directory / name for name in ("snapshot-read-begun", "continue-snapshot-read"))
    daemon.close()
    start_daemon_with_fault(daemon, """
import sys
import time
from pathlib import Path
from controller import git_inputs
from controller.daemon import main

old, entered, release = (Path(sys.argv.pop(1)) for _ in range(3))
original = git_inputs.snapshot_git_specs

def delayed(workspace, *args):
    if Path(workspace) == old:
        entered.touch()
        deadline = time.monotonic() + 8
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert release.is_file()
    return original(workspace, *args)

git_inputs.snapshot_git_specs = delayed
main()
""", str(source.resolve()), str(reading), str(release))

    async def overlap():
        async with asyncio.timeout(7):
            pending = daemon.cli("specs.snapshot", scope_id="attach", request_id="old-in-flight", dimensions=DIMENSIONS,
                                 official_commit=old_main, changes=[], decisions={})
            try:
                while not reading.exists():
                    await asyncio.sleep(0.025)
                assert (await read(daemon.home, "job.status", scope="attach", job_id=pending["job_id"]))["status"] == "RUNNING"
                attached = await read(daemon.home, "project.attach", scope="attach", request_id="switch-checkout",
                                      expected_revision=initial["revision"], workspace=str(replacement))
                assert attached["result"]["workspace"] == str(replacement.resolve())
            finally:
                release.touch()
            return await wait(daemon.home, pending, scope="attach")

    old = asyncio.run(overlap())
    assert old["status"] == "SUCCEEDED" and old["result"]["official_ref"]["commit"] == old_main
    rejected = daemon.cli_process("baseline.confirm", approval_payload("attach", "approve-old-checkout", old["job_id"]))
    assert rejected.returncode != 0 and json.loads(rejected.stderr)["error"]["code"] == "EVIDENCE_STALE"
    assert daemon.cli("project.status", scope_id="attach")["project"]["baseline_revision"] == 0
    new = snapshot(daemon, "attach", "snapshot-new-checkout", new_main)
    assert new["status"] == "SUCCEEDED" and new["result"]["official_ref"]["commit"] == new_main
    approved = daemon.cli("baseline.confirm", **approval_payload("attach", "approve-new-checkout", new["job_id"]))["result"]
    assert approved["effective_specs_digest"] == new["result"]["digest"]
