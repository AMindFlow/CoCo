"""Exercise public diagnostic jobs and optional scoped GitHub verification."""

import asyncio
import json
import time

from adapters.github import GitHubAdapter, role_app_permissions
from controller.doctor import run_doctor
from controller.storage import Store
from test_transport_contract import issue_leader_credential, local_delivery, register_project


def _result(delivery, scope, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = delivery.cli("job.status", scope_id=scope, job_id=job_id)
        if job["status"] != "RUNNING":
            assert job["status"] == "SUCCEEDED", job
            return job["result"]
        time.sleep(0.02)
    raise AssertionError("Doctor job did not finish")


def test_doctor_cli_and_mcp_queue_scoped_reports_with_observed_resource_facts(local_delivery):
    health = local_delivery.cli("daemon.health", scope_id="authority")
    start = local_delivery.cli("doctor", scope_id="authority", request_id="initial-doctor")
    assert start["accepted"] and "checks" not in start
    first = _result(local_delivery, "authority", start["job_id"])
    assert first["runtime"] == health
    checks = {entry["check_id"]: entry for entry in first["checks"]}
    assert checks["resources.pool"]["exclusion_counts"] == {"NO_POSITIVE_SIGNAL": 1}
    assert checks["harness.binding"]["status"] == "UNVERIFIED"
    assert checks["github.apps"]["status"] == "MISSING"
    for key in ("actor", "reason", "action", "verify"):
        assert checks["github.apps"][key]

    local_delivery.cli("harness.observe", scope_id="authority", request_id="harness", harness="fixture",
                       family="fixture-family", version="fixture-1", source="observed local fixture")
    local_delivery.cli("resources.observe", scope_id="authority", request_id="resource",
        observation={"signal": "HOST_EXPOSED", "harness": "fixture", "source": "observed local fixture"})
    register_project(local_delivery, "alpha")
    leader = issue_leader_credential(local_delivery, "alpha")

    async def submit():
        async with local_delivery.mcp(leader) as session:
            call = await session.call_tool("delivery_command", {
                "command": "doctor", "payload": {"scope_id": "alpha", "request_id": "project-doctor"}})
            assert not call.isError
            denied = await session.call_tool("delivery_command", {
                "command": "doctor", "payload": {"scope_id": "authority"}})
            assert denied.isError
            return json.loads(call.content[0].text)

    job = asyncio.run(submit())
    report = _result(local_delivery, "alpha", job["job_id"])
    checks = {entry["check_id"]: entry for entry in report["checks"]}
    assert checks["resources.pool"]["candidate_count"] == 1
    assert checks["harness.binding"]["family"] == "fixture-family"
    assert checks["github.repository"]["status"] == "MISSING"
    assert checks["github.pr_policy"]["status"] == "MISSING"
    assert checks["github.remote_gates"]["status"] == "UNVERIFIED"


def test_optional_github_access_check_reports_evidence_without_private_refs(tmp_path, monkeypatch):
    store = Store(tmp_path)
    try:
        store.put("alpha", "project", "alpha", {"repository_id": "123", "policy": {}, "target_branch": "phase"}, None)
    finally:
        store.close()
    config = tmp_path / "github-apps.json"
    config.write_text(json.dumps({"schema_version": 1, "apps": {"test": {"app_id": 1, "installation_id": 2,
        "private_key_path": "fixture-private-material.pem", "repository_ids": [123],
        "permissions": role_app_permissions("test")}}}))
    config.chmod(0o600)

    class Adapter:
        def branch_head(self, role, branch):
            assert (role, branch) == ("test", "phase")
            return "a" * 40

    calls = []
    def repository(repository_id, *, role, identities, token_provider):
        assert role in identities
        calls.append((repository_id, role))
        return Adapter()
    monkeypatch.setattr(GitHubAdapter, "for_repository_id", repository)

    def checks(verify):
        result = run_doctor(tmp_path, "alpha", None, None, verify_github=verify)
        assert "fixture-private-material.pem" not in json.dumps(result)
        return result["checks"]

    passive = checks(False)
    assert not calls
    assert any(c.get("role") == "test" and c["authentication"] == "UNVERIFIED" for c in passive)
    live = checks(True)
    assert calls == [(123, "test")]
    assert any(c["check_id"] == "github.target_branch" and c["head_sha"] == "a" * 40 for c in live)
    assert any(c["check_id"] == "github.remote_gates" and c["status"] == "UNVERIFIED" for c in live)
