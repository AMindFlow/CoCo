"""Exercise public diagnostic jobs and optional scoped GitHub verification."""

import asyncio
from contextlib import closing
import json
import time

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from adapters import github_auth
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


def test_failed_role_token_reports_only_missing_permissions_of_the_matching_installation(tmp_path, monkeypatch):
    with closing(Store(tmp_path)) as store:
        store.put("alpha", "project", "alpha", {"repository_id": "123", "policy": {}, "target_branch": "phase"}, None)
    private_key = generate_private_key(public_exponent=65537, key_size=2048)
    key_path = tmp_path / "private-role-key.pem"
    key_path.write_bytes(private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    key_path.chmod(0o600)
    roles = {"leader": (70, 71, "checks"), "integrate": (80, 81, "workflows")}
    config = tmp_path / "github-apps.json"
    config.write_text(json.dumps({"schema_version": 1, "apps": {role: {"app_id": app_id,
        "installation_id": installation_id, "private_key_path": key_path.name, "repository_ids": [123],
        "permissions": role_app_permissions(role)} for role, (app_id, installation_id, _) in roles.items()}}))
    config.chmod(0o600)
    replies = {installation_id: {"id": installation_id, "app_id": app_id, "target_type": "Organization",
        "account": {"login": "fixture-org"}, "permissions": {key: val for key, val in role_app_permissions(role).items()
        if key != missing}} for role, (app_id, installation_id, missing) in roles.items()}
    replies[71]["permissions"]["repository_projects"] = "admin"
    jwt_values = set()

    def github(method, url, headers, body):
        token = headers["Authorization"].removeprefix("Bearer ")
        claims = jwt.decode(token, private_key.public_key(), algorithms=["RS256"])
        jwt_values.add(token)
        if method == "POST":
            assert url.endswith("/access_tokens") and json.loads(body)["repository_ids"] == [123]
            return 422, {}, b'{"message":"do-not-copy-response"}'
        installation_id = int(url.rsplit("/", 1)[1])
        assert method == "GET" and body is None
        assert claims["iss"] in {"70", "80"}
        return 200, {}, json.dumps(replies[installation_id]).encode()

    monkeypatch.setattr(github_auth, "_http", github)

    def report():
        result = run_doctor(tmp_path, "alpha", None, None, verify_github=True)
        rendered = json.dumps(result)
        assert key_path.name not in rendered and "do-not-copy-response" not in rendered
        assert all(value not in rendered for value in jwt_values)
        return {item["role"]: item for item in result["checks"] if item["check_id"] == "github.app"}

    result = report()
    assert result["leader"]["missing_permissions"] == {"checks": "read"}
    assert result["integrate"]["missing_permissions"] == {"workflows": "write"}
    assert result["integrate"]["installation_settings"].endswith("/fixture-org/settings/installations/81")
    replies[71]["app_id"] = 999
    replies[81]["permissions"] = role_app_permissions("integrate")
    result = report()
    assert result["leader"]["installation_observation"] == "GITHUB_INSTALLATION_MISMATCH"
    for role in roles:
        assert result[role]["reason"] == "GITHUB_TOKEN_REQUEST_FAILED"
        assert "missing_permissions" not in result[role]
