"""AT-30/31/33 checks through the installed CLI and two local daemon authorities."""

import asyncio
import json
import time
from base64 import b64decode, b64encode
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cli.client import request
from controller.errors import DeliveryError

from test_controller_contract import task
from test_transport_contract import LocalDelivery, issue_leader_credential, local_delivery, register_project


APPROVED_REQUIREMENT = "fixture-approved-handoff-requirement"
PRIVATE_KEY_FIXTURE = "-----BEGIN PRIVATE KEY-----\nfixture-key-never-export\n-----END PRIVATE KEY-----"
HOST_HANDLE_FIXTURE = "fixture:live-handoff-handle"


def handoff_job(daemon, command, *, scope_id, **payload):
    start = daemon.cli(command, scope_id=scope_id, **payload)
    assert start["accepted"] is True
    deadline = time.monotonic() + 10
    while True:
        job = daemon.cli("job.status", scope_id=scope_id, job_id=start["job_id"])
        if job["status"] != "RUNNING":
            return job
        assert time.monotonic() < deadline, job
        time.sleep(0.025)


def assert_read_only_writer_boundary(project):
    assert (project["permission_mode"], project["permission_status"]) == ("identity", "SUPPORTED")
    boundary = project["permission_boundary"].casefold()
    assert "blocks new project credentials and github writes" in boundary
    assert "previously issued github credentials may remain active" in boundary


@pytest.fixture
def exported_project(local_delivery):
    daemon = local_delivery
    register_project(daemon, "beta")
    daemon.cli(
        "project.register",
        scope_id="alpha",
        request_id="register-alpha",
        expected_absent=True,
        name="handoff-fixture",
        repository_id="fixture-alpha",
        target_branch="main",
        workspace=str(daemon.workspace),
        policy={"fixture": {"private_key": PRIVATE_KEY_FIXTURE}},
    )
    leader_token = issue_leader_credential(daemon, "alpha")

    def write(command, **payload):
        return daemon.cli(command, scope_id="alpha", request_id=f"source-{command}", **payload)["result"]

    write(
        "baseline.confirm",
        expected_revision=0,
        baseline={"requirements": [APPROVED_REQUIREMENT]},
        raw_message="Approve the source baseline for the fixture.",
        actor_id="source-user",
    )
    project = daemon.cli("project.status", scope_id="alpha")["project"]
    assert project["policy"]["fixture"]["private_key"] == PRIVATE_KEY_FIXTURE
    checkpoint = write("checkpoint.create", expected_revision=project["revision"])
    write("plan.commit", expected_revision=0, baseline_ref=project["baseline_ref"], tasks=[task("work")])
    write("run.start", expected_revision=0)
    daemon.cli(
        "resources.observe",
        scope_id="authority",
        request_id="observe-handoff-fixture",
        observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"},
    )
    view = daemon.cli("resources.candidates", scope_id="alpha", role="test", config_groups=["g"])
    chain = write(
        "subagent.plan_chain",
        task_id="work",
        expected_revision=1,
        config_groups=["g"],
        ordered_option_ids=[view["candidates"][0]["option_id"]],
        selection_reason="Exercise export while the source still has an active lease.",
    )
    reserved = write(
        "subagent.reserve",
        task_id="work",
        expected_revision=1,
        chain_id=chain["chain_id"],
        requested_model="fixture",
        requested_effort="high",
        invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"},
    )
    starting = write(
        "subagent.begin",
        attempt_id=reserved["attempt_id"],
        expected_revision=reserved["revision"],
        ticket=reserved["ticket"],
        plan_digest=reserved["plan_digest"],
    )
    active = write(
        "subagent.bind",
        attempt_id=starting["attempt_id"],
        expected_revision=starting["revision"],
        handle=HOST_HANDLE_FIXTURE,
    )
    assert active["state"] == "RUNNING"

    key = daemon.workspace / "transfer.key"
    generated = handoff_job(
        daemon, "handoff.keygen", scope_id="authority", request_id="generate-key", key_file=str(key)
    )
    assert generated["status"] == "SUCCEEDED", generated
    assert generated["result"]["key_file"] == str(key)
    bundle = daemon.workspace / "handoff.coco"
    current = daemon.cli("project.status", scope_id="alpha")["project"]
    result = handoff_job(
        daemon,
        "handoff.export",
        scope_id="alpha",
        request_id="export-alpha",
        expected_revision=current["revision"],
        destination=str(bundle),
        key_file=str(key),
    )
    assert result["status"] == "SUCCEEDED", result
    return {
        "daemon": daemon,
        "key": key,
        "bundle": bundle,
        "export": result["result"],
        "source_token": leader_token,
        "source_attempt": active["attempt_id"],
        "source_ticket": reserved["ticket"],
        "baseline_ref": project["baseline_ref"],
        "checkpoint_id": checkpoint["checkpoint_id"],
    }


def test_handoff_bundle_encrypts_only_portable_project_facts(exported_project):
    export = exported_project
    key = export["key"].read_bytes()
    encrypted = export["bundle"].read_bytes()
    assert len(key) == 32
    assert export["key"].stat().st_mode & 0o077 == 0
    assert export["bundle"].stat().st_mode & 0o077 == 0
    assert sha256(encrypted).hexdigest() == export["export"]["bundle_digest"]
    assert APPROVED_REQUIREMENT.encode() not in encrypted

    header = b"CoCoProjectExport\x01"
    assert encrypted.startswith(header)
    nonce, ciphertext = encrypted[len(header):len(header) + 12], encrypted[len(header) + 12:]
    cleartext = AESGCM(key).decrypt(nonce, ciphertext, header)
    snapshot = json.loads(cleartext)
    assert snapshot["snapshot_digest"] == export["export"]["snapshot_digest"]
    assert snapshot["source_project_id"] == "alpha"
    assert snapshot["project_lineage"] == ["alpha"]
    assert {record["kind"] for record in snapshot["records"]}.isdisjoint({"attempt", "credential", "session"})
    assert [attempt["attempt_id"] for attempt in snapshot["quarantined_attempts"]] == [export["source_attempt"]]

    portable_objects = {ref: b64decode(item["data"], validate=True) for ref, item in snapshot["objects"].items()}
    assert APPROVED_REQUIREMENT.encode() in portable_objects[export["baseline_ref"]]
    forbidden = {
        "handoff key": key,
        "base64 handoff key": b64encode(key),
        "hex handoff key": key.hex().encode(),
        "handoff key path": str(export["key"]).encode(),
        "source role token": export["source_token"].encode(),
        "source private key": b"fixture-key-never-export",
        "source worker handle": HOST_HANDLE_FIXTURE.encode(),
        "source launch ticket": export["source_ticket"].encode(),
        "source workspace": str(export["daemon"].workspace).encode(),
        "other project": b"fixture-beta",
    }
    leaked = [
        label for label, secret in forbidden.items()
        if secret in cleartext or any(secret in value for value in portable_objects.values())
    ]
    assert not leaked


def test_handoff_import_rejects_tampering_and_keeps_new_namespace_read_only(exported_project, tmp_path):
    export = exported_project
    encrypted = export["bundle"].read_bytes()
    tampered = tmp_path / "tampered.coco"
    tampered.write_bytes(encrypted[:-1] + bytes([encrypted[-1] ^ 1]))
    target_workspace = tmp_path / "target-workspace"
    target_workspace.mkdir()
    target_resources = target_workspace / "orchestrator.json"
    target_resources.write_bytes(export["daemon"].resources.read_bytes())

    with TemporaryDirectory(prefix="cc-") as directory:
        target = LocalDelivery(Path(directory), target_workspace, target_resources)
        try:
            target.start()

            def import_bundle(path, request_id):
                return handoff_job(
                    target,
                    "handoff.import",
                    scope_id="authority",
                    request_id=request_id,
                    expected_absent=True,
                    key_file=str(export["key"]),
                    source=str(path),
                    target_project_id="restored",
                )

            rejected = import_bundle(tampered, "import-tampered")
            assert rejected["status"] != "SUCCEEDED"
            assert rejected["error"]["code"] == "RECOVERY_AUTHENTICATION_FAILED"
            before_import = target.cli_process("project.status", {"scope_id": "restored"})
            assert before_import.returncode != 0

            imported = import_bundle(export["bundle"], "import-verified")
            assert imported["status"] == "SUCCEEDED", imported
            result = imported["result"]
            assert result["project_id"] == "restored"
            assert result["source_project_id"] == "alpha"
            assert result["bundle_digest"] == export["export"]["bundle_digest"]
            assert result["quarantined_attempts"] == [export["source_attempt"]]
            assert result["workspace_binding_required"] is True

            restored = target.cli("project.status", scope_id="restored")
            project = restored["project"]
            assert project["control_status"] == "RECOVERY_READ_ONLY"
            assert project["workspace"] is None
            assert project["baseline_ref"] == export["baseline_ref"]
            assert [item["task_id"] for item in restored["tasks"]] == ["work"]
            assert restored["attempts"] == []
            capacity = target.cli("resources.candidates", scope_id="restored", role="test", config_groups=["g"])
            assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 1
            assert capacity["candidates"] == []

            plan = target.cli("recover.plan", scope_id="restored")
            assert plan["authority_status"] == "RECOVERY_READ_ONLY"
            assert plan["selected_checkpoint"] == export["checkpoint_id"]
            assert export["source_attempt"] in plan["quarantined_attempts"]
            assert "VERIFY_OLD_WRITER_ISOLATION" in plan["next_actions"]
            assert_read_only_writer_boundary(project)
            assert plan["permission_boundary"] == project["permission_boundary"]
            source_attempt = export["daemon"].cli(
                "subagent.status", scope_id="alpha", attempt_id=export["source_attempt"]
            )
            assert source_attempt["state"] == "RUNNING"

            for command, payload in (
                ("run.start", {"expected_revision": project["control_revision"]}),
                ("credential.issue", {"role": "leader", "identity": "target-leader"}),
            ):
                blocked = target.cli_process(command, {"scope_id": "restored", "request_id": command, **payload})
                assert blocked.returncode != 0
                assert json.loads(blocked.stderr)["error"]["code"] == "AUTHORITY_LOST"

            with pytest.raises(DeliveryError) as old_authority:
                asyncio.run(request(
                    "project.status", {"scope_id": "restored"}, home=target.home, token=export["source_token"],
                ))
            assert old_authority.value.code == "AUTH_REQUIRED"

            duplicate = import_bundle(export["bundle"], "import-over-existing")
            assert duplicate["status"] != "SUCCEEDED"
            assert duplicate["error"]["code"] == "RECOVERY_NAMESPACE_EXISTS"
            assert target.cli("project.status", scope_id="restored") == restored
        finally:
            target.close()
