"""FR-066 prevents a requested unsupported mode from issuing write capabilities."""

import asyncio
from contextlib import closing
import json

import pytest

from controller.storage import Store
from test_execution_contract import start_daemon_with_fault
from test_serial_integration_contract import wait
from test_transport_contract import LocalDelivery, local_delivery
import test_github_flow_dev as github_fixtures


def registration(daemon, scope, policy):
    return {"scope_id": scope, "request_id": f"register-{scope}", "expected_absent": True,
            "name": scope, "repository_id": "123", "target_branch": "main",
            "workspace": str(daemon.workspace), "policy": policy}


@pytest.mark.parametrize(("policy", "reason"), [
    ({"permissions": {"mode": "brokered"}}, "CAPABILITY_UNSUPPORTED"),
    ({"permission_mode": "brokered"}, "CAPABILITY_UNSUPPORTED"),
    ({"permission_mode": "identity", "permissions": {"mode": "brokered"}}, "CAPABILITY_UNSUPPORTED"),
    ({"permissions": {"mode": "unrecognized"}}, "CAPABILITY_UNSUPPORTED"),
    ({"permissions": "identity"}, "INPUT_INVALID"),
])
def test_unsupported_permission_policy_does_not_create_a_project(local_delivery, policy, reason):
    response = local_delivery.cli_process("project.register", registration(local_delivery, "blocked", policy))
    assert response.returncode != 0, "Unsupported permission policy was accepted"
    assert json.loads(response.stderr)["error"]["code"] == reason
    missing = local_delivery.cli_process("project.status", {"scope_id": "blocked"})
    assert missing.returncode != 0 and json.loads(missing.stderr)["error"]["code"] == "NOT_FOUND"


def test_explicit_identity_policy_keeps_the_effective_mode(local_delivery):
    policy = {"permissions": {"mode": "identity"}}
    registered = local_delivery.cli("project.register", **registration(local_delivery, "identity", policy))["result"]
    current = local_delivery.cli("project.status", scope_id="identity")["project"]
    assert registered["permission_mode"] == current["permission_mode"] == "identity"
    assert current["permission_boundary"]


def test_legacy_brokered_policy_is_reported_and_write_capabilities_are_denied(local_delivery):
    daemon = local_delivery
    daemon.cli("project.register", **registration(daemon, "legacy", {}))
    daemon.close()
    with closing(Store(daemon.home)) as state:
        # 0.1.x persisted the nested policy verbatim but separately stamped identity.
        project = state.get("legacy", "project", "legacy")
        assert project["permission_mode"] == "identity"
        project["policy"]["permissions"] = {"mode": "brokered"}
        state.put("legacy", "project", "legacy", project, project["revision"])

    provider_used = daemon.workspace / "github-provider-opened"
    start_daemon_with_fault(daemon, """
import sys
from pathlib import Path
from controller import github_runtime
from controller.daemon import main

provider_used = Path(sys.argv.pop(1))

def record_provider_use(*args, **kwargs):
    provider_used.touch()
    raise AssertionError('Unsupported project must not construct its GitHub token provider')

github_runtime.InstallationTokenProvider = record_provider_use
main()
""", str(provider_used))

    current = daemon.cli("project.status", scope_id="legacy")["project"]
    assert (current["permission_mode"], current["permission_status"]) == ("brokered", "CAPABILITY_UNSUPPORTED")

    async def diagnose():
        async with asyncio.timeout(5):
            accepted = daemon.cli("doctor", scope_id="legacy")
            return await wait(daemon.home, accepted, scope="legacy")

    doctor = asyncio.run(diagnose())
    assert doctor["status"] == "SUCCEEDED", doctor
    assert doctor["result"]["runtime"]["permission_mode"] == "brokered"
    check, = (item for item in doctor["result"]["checks"] if item["check_id"] == "project.permission_mode")
    assert (check["status"], check["reason"]) == ("BLOCKED", "CAPABILITY_UNSUPPORTED")

    for command, payload in (
        ("credential.issue", {"role": "leader", "identity": "temporary-leader"}),
        ("pr.open", {"task_id": "change", "title": "Authorized feature", "body": "Requested change", "expected_revision": 1}),
    ):
        response = daemon.cli_process(command, {"scope_id": "legacy", "request_id": f"blocked-{command}", **payload})
        assert response.returncode != 0, f"Unsupported project accepted {command}"
        assert json.loads(response.stderr)["error"]["code"] == "CAPABILITY_UNSUPPORTED"
    assert not provider_used.exists()


def test_candidate_report_persists_the_observed_permission_boundary(tmp_path):
    fixture = github_fixtures.GitHubFlowTests()
    fixture.setUp()
    daemon = LocalDelivery(fixture.store.root, tmp_path, None)
    try:
        build = fixture.ready_for_candidate()
        for attempt in fixture.store.find("project", "attempt"):
            fixture.store.put("project", "attempt", attempt["attempt_id"], {**attempt, "invocation": {"mode": "native"}},
                              attempt["revision"])
        daemon.start()
        scope = {"scope_id": "project"}
        status = daemon.cli("project.status", **scope)["project"]
        evidence = daemon.cli("object.put", **scope, request_id="permission-evidence", content="The role boundary was observed.")
        item = {"requirement_id": "FR-066", "observation": "The installed tool reports its permission boundary.",
                "evidence_refs": [evidence["result"]["object_ref"]]}
        source = {"schema_version": 1, "candidate_id": "rc-permissions", "version": "1.0.0", "summary": "Verify permission modes.",
                  "source_commit": github_fixtures.T, "main_base_sha": github_fixtures.B, "requirements": [item],
                  "verification": [item], "manual_acceptance": [{"requirement_id": "FR-066", "steps": ["Inspect project status"],
                  "expected": "The permission boundary is visible"}], "open_items": [],
                  "artifact_files": [{"artifact_ref": build["artifact_ref"], "file_name": "app.dmg", "platform": "macos-arm64"}],
                  "build_input_file": {"artifact_ref": build["artifact_ref"], "file_name": "inputs.json"}}

        async def submit(body, label):
            authored = daemon.cli("object.put", **scope, request_id=f"object-{label}", content=json.dumps(body))["result"]["object_ref"]
            submitted = daemon.cli("report.submit", **scope, request_id=f"submit-{label}", report_id=label,
                                   expected_revision=status["revision"], report_ref=authored)
            async with asyncio.timeout(5):
                outcome = await wait(daemon.home, submitted, scope="project")
            return authored, outcome

        ref, outcome = asyncio.run(submit(source, "candidate-report"))
        assert outcome["status"] == "SUCCEEDED", outcome
        report = outcome["result"]["result"]
        assert ref == report["authored_report_ref"] and ref != report["report_ref"]
        original = daemon.cli("object.get", **scope, object_ref=ref)["content"]
        effective = daemon.cli("object.get", **scope, object_ref=report["report_ref"])["content"]
        observed = {key: status[key] for key in ("permission_mode", "permission_status", "permission_boundary")}
        assert observed["permission_mode"] == "identity" and observed["permission_status"] == "SUPPORTED"
        assert json.loads(original) == source
        assert json.loads(effective) == {**source, **observed}

        _, conflicting = asyncio.run(submit({**source, "permission_mode": "brokered"}, "conflicting-report"))
        assert (conflicting["status"], conflicting["error"]["code"]) == ("FAILED", "REPORT_EVIDENCE_MISMATCH")
        _, retry = asyncio.run(submit({**source, "permission_mode": "brokered"}, "conflicting-report"))
        assert retry == conflicting
    finally:
        daemon.close()
        fixture.doCleanups()
