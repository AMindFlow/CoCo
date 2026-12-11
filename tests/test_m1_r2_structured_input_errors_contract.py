"""Independent contract tests for COCO-BETA-R2: structured input errors and command.contract."""

import asyncio
from contextlib import closing
from dataclasses import dataclass
import json

import pytest

from controller.core import Caller
from controller.errors import DeliveryError
from controller.observability import public_error, request_secrets
from controller.storage import Store
from test_controller_contract import ControllerFixture, task
from test_transport_contract import (
    LocalDelivery,
    issue_leader_credential,
    local_delivery,
    register_project,
)

CONTRACT_VERSION = "1.0"
SYNTHETIC_SECRET = "SYNTHETIC_SECRET_VALUE_991"
ORACLE_REGISTER_LEGACY_FIELDS = {
    "oracle_content_ref": "content_ref",
    "expected_task_revision": "expected_revision",
    "attempt_id": "author_attempt_id",
}
ORACLE_REGISTER_REQUIRED_FIELDS = {
    "scope_id",
    "request_id",
    "task_id",
    "expected_revision",
    "author_attempt_id",
    "content_ref",
    "review_ref",
    "oracle_id",
}


@dataclass(frozen=True)
class OracleProjectContext:
    daemon: LocalDelivery
    project: str
    leader_token: str
    worker_token: str | None
    author_attempt_id: str
    content_ref: str
    review_ref: str

    def oracle_payload(self, *, request_id="oracle-register-valid", oracle_id="fixture-oracle-1", **overrides):
        payload = {
            "scope_id": self.project,
            "request_id": request_id,
            "task_id": "work",
            "expected_revision": 1,
            "author_attempt_id": self.author_attempt_id,
            "content_ref": self.content_ref,
            "review_ref": self.review_ref,
            "oracle_id": oracle_id,
        }
        payload.update(overrides)
        return payload


def parse_cli_error(result):
    assert result.returncode != 0, f"expected CLI failure, got stdout={result.stdout!r}"
    body = json.loads(result.stderr)
    assert isinstance(body, dict) and isinstance(body.get("error"), dict), body
    return body["error"]


def parse_mcp_error(result):
    assert result.isError, f"expected MCP tool error, got {result.content!r}"
    raw_text = " ".join(block.text for block in result.content if hasattr(block, "text"))
    assert "{" in raw_text, f"expected structured JSON in MCP ToolError, got {raw_text!r}"
    error, _ = json.JSONDecoder().raw_decode(raw_text[raw_text.index("{"):])
    assert isinstance(error, dict), error
    return error, raw_text


def call_mcp_command(daemon: LocalDelivery, token: str | None, command: str, payload: dict):
    async def run():
        async with asyncio.timeout(10), daemon.mcp(token) as session:
            return await session.call_tool("delivery_command", {"command": command, "payload": payload})

    return asyncio.run(run())


def assert_structured_input_invalid(error: dict, *, command: str, field_path: str | None = None):
    assert error.get("code") == "INPUT_INVALID", error
    assert isinstance(error.get("message"), str) and error["message"].strip(), error
    assert error["message"] != "Invalid request fields", error
    assert "Invalid request fields" not in error["message"], error
    assert error.get("contract_version") == CONTRACT_VERSION, error
    assert error.get("command") == command, error
    assert isinstance(error.get("field_path"), str) and error["field_path"].startswith("/"), error
    if field_path is not None:
        assert error["field_path"] == field_path, error
    assert isinstance(error.get("missing_fields"), list), error
    assert isinstance(error.get("unknown_fields"), list), error
    assert isinstance(error.get("legacy_fields"), list), error
    assert isinstance(error.get("type_errors"), list), error
    assert isinstance(error.get("recoverable_action"), str) and error["recoverable_action"].strip(), error


def count_oracles(home, project: str) -> int:
    with closing(Store(home)) as store:
        row = store.db.execute(
            "SELECT COUNT(*) FROM records WHERE scope=? AND kind='oracle'",
            (project,),
        ).fetchone()
        return int(row[0])


def count_command_rows(home, request_id: str) -> int:
    with closing(Store(home)) as store:
        row = store.db.execute(
            "SELECT COUNT(*) FROM commands WHERE request_id=?",
            (request_id,),
        ).fetchone()
        return int(row[0])


def count_events(home, project: str, kind: str | None = None) -> int:
    with closing(Store(home)) as store:
        if kind is None:
            row = store.db.execute("SELECT COUNT(*) FROM events WHERE scope=?", (project,)).fetchone()
        else:
            row = store.db.execute(
                "SELECT COUNT(*) FROM events WHERE scope=? AND kind=?",
                (project, kind),
            ).fetchone()
        return int(row[0])


def prepare_oracle_project(
    daemon: LocalDelivery,
    project: str = "alpha",
    *,
    include_active_worker: bool = False,
) -> OracleProjectContext:
    register_project(daemon, project)
    leader_token = issue_leader_credential(daemon, project)
    daemon.cli(
        "resources.observe",
        scope_id="authority",
        request_id=f"observe-fixture-{project}",
        observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"},
    )
    baseline = daemon.cli(
        "baseline.confirm",
        scope_id=project,
        request_id=f"baseline-{project}",
        expected_revision=0,
        baseline={"requirements": ["REQ-R2"]},
        raw_message="Approve the R2 fixture baseline.",
        actor_id="fixture-user",
    )["result"]

    tasks = [
        task("author"),
        task("work") | {"role": "develop", "kind": "change", "owned_paths": ["src/feature.py"]},
    ]
    if include_active_worker:
        tasks.append(task("active-worker"))

    daemon.cli(
        "plan.commit",
        scope_id=project,
        request_id=f"plan-{project}",
        expected_revision=0,
        baseline_ref=baseline["baseline_ref"],
        tasks=tasks,
    )
    daemon.cli("run.start", scope_id=project, request_id=f"run-start-{project}", expected_revision=0)

    candidates = daemon.cli("resources.candidates", scope_id=project, role="test", config_groups=["g"])
    option_id = candidates["candidates"][0]["option_id"]
    chain = daemon.cli(
        "subagent.plan_chain",
        scope_id=project,
        request_id=f"chain-author-{project}",
        task_id="author",
        expected_revision=1,
        config_groups=["g"],
        ordered_option_ids=[option_id],
        selection_reason="Author an independent test oracle.",
    )["result"]
    reserved = daemon.cli(
        "subagent.reserve",
        scope_id=project,
        request_id=f"reserve-author-{project}",
        task_id="author",
        expected_revision=1,
        chain_id=chain["chain_id"],
        requested_model="fixture",
        requested_effort="high",
        invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"},
    )["result"]
    begun = daemon.cli(
        "subagent.begin",
        scope_id=project,
        request_id=f"begin-author-{project}",
        attempt_id=reserved["attempt_id"],
        expected_revision=reserved["revision"],
        ticket=reserved["ticket"],
        plan_digest=reserved["plan_digest"],
    )["result"]
    bound = daemon.cli(
        "subagent.bind",
        scope_id=project,
        request_id=f"bind-author-{project}",
        attempt_id=begun["attempt_id"],
        expected_revision=begun["revision"],
        handle="fixture:oracle-author",
    )["result"]

    content_ref = daemon.cli(
        "object.put",
        scope_id=project,
        request_id=f"put-oracle-content-{project}",
        content="Independent oracle expectations for work.",
    )["result"]["object_ref"]
    review_ref = daemon.cli(
        "object.put",
        scope_id=project,
        request_id=f"put-oracle-review-{project}",
        content="Leader reviewed independent oracle expectations.",
    )["result"]["object_ref"]

    author_task = daemon.cli("task.get", scope_id=project, task_id="author")
    project_info = daemon.cli("project.status", scope_id=project)["project"]
    daemon.cli(
        "task.submit_result",
        scope_id=project,
        request_id=f"submit-author-{project}",
        attempt_id=bound["attempt_id"],
        expected_revision=1,
        execution_ended=True,
        exit_code=0,
        manifest={
            "schema_version": 1,
            "project_id": project,
            "task_id": "author",
            "task_revision": 1,
            "task_brief_digest": author_task["brief_digest"],
            "attempt_id": bound["attempt_id"],
            "authority_epoch": project_info["epoch"],
            "outcome": "OUTPUT_READY",
            "outputs": [{"kind": "object", "ref": content_ref}],
        },
    )
    author_status = daemon.cli("subagent.status", scope_id=project, attempt_id=bound["attempt_id"])
    assert author_status["state"] == "SUCCEEDED"

    worker_token = None
    if include_active_worker:
        worker_chain = daemon.cli(
            "subagent.plan_chain",
            scope_id=project,
            request_id=f"chain-worker-{project}",
            task_id="active-worker",
            expected_revision=1,
            config_groups=["g"],
            ordered_option_ids=[option_id],
            selection_reason="Run a scoped worker attempt for authorization tests.",
        )["result"]
        worker_reserved = daemon.cli(
            "subagent.reserve",
            scope_id=project,
            request_id=f"reserve-worker-{project}",
            task_id="active-worker",
            expected_revision=1,
            chain_id=worker_chain["chain_id"],
            requested_model="fixture",
            requested_effort="high",
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "fixture"},
        )["result"]
        worker_begun = daemon.cli(
            "subagent.begin",
            scope_id=project,
            request_id=f"begin-worker-{project}",
            attempt_id=worker_reserved["attempt_id"],
            expected_revision=worker_reserved["revision"],
            ticket=worker_reserved["ticket"],
            plan_digest=worker_reserved["plan_digest"],
        )["result"]
        worker_token = daemon.cli(
            "credential.issue",
            scope_id=project,
            request_id=f"worker-credential-{project}",
            role="test",
            identity=f"{project}-worker",
            task_id="active-worker",
            attempt_id=worker_begun["attempt_id"],
        )["result"]["token"]

    return OracleProjectContext(
        daemon=daemon,
        project=project,
        leader_token=leader_token,
        worker_token=worker_token,
        author_attempt_id=bound["attempt_id"],
        content_ref=content_ref,
        review_ref=review_ref,
    )


def test_oracle_register_missing_required_field_returns_identical_structured_error_on_cli_and_mcp(local_delivery):
    ctx = prepare_oracle_project(local_delivery)
    payload = ctx.oracle_payload(request_id="req-missing-oracle-id")
    del payload["oracle_id"]

    cli_error = parse_cli_error(ctx.daemon.cli_process("oracle.register", payload))
    mcp_error, _ = parse_mcp_error(call_mcp_command(ctx.daemon, ctx.leader_token, "oracle.register", payload))

    for error in (cli_error, mcp_error):
        assert_structured_input_invalid(error, command="oracle.register", field_path="/oracle_id")
        assert "/oracle_id" in error["missing_fields"]
        assert error["missing_fields"] == ["/oracle_id"]
        assert error["unknown_fields"] == []
        assert error["legacy_fields"] == []
        assert error["type_errors"] == []
    assert mcp_error == cli_error

    # Multiple missing required fields must all be reported in one round-trip.
    multi_missing = ctx.oracle_payload(request_id="req-missing-multiple")
    del multi_missing["oracle_id"]
    del multi_missing["review_ref"]
    cli_multi = parse_cli_error(ctx.daemon.cli_process("oracle.register", multi_missing))
    mcp_multi, _ = parse_mcp_error(call_mcp_command(ctx.daemon, ctx.leader_token, "oracle.register", multi_missing))
    assert_structured_input_invalid(cli_multi, command="oracle.register")
    assert cli_multi["field_path"] in {"/oracle_id", "/review_ref"}
    assert {"/oracle_id", "/review_ref"} <= set(cli_multi["missing_fields"])
    assert mcp_multi == cli_multi
    assert count_oracles(ctx.daemon.home, ctx.project) == 0


def test_oracle_register_unknown_extra_field_returns_structured_error_on_cli_and_mcp(local_delivery):
    ctx = prepare_oracle_project(local_delivery)
    payload = ctx.oracle_payload(request_id="req-unknown-extra-flag", extra_flag=True)

    cli_error = parse_cli_error(ctx.daemon.cli_process("oracle.register", payload))
    mcp_error, _ = parse_mcp_error(call_mcp_command(ctx.daemon, ctx.leader_token, "oracle.register", payload))

    for error in (cli_error, mcp_error):
        assert_structured_input_invalid(error, command="oracle.register", field_path="/extra_flag")
        assert "/extra_flag" in error["unknown_fields"]
        assert error["missing_fields"] == []
        assert error["legacy_fields"] == []
        assert error["type_errors"] == []
    assert mcp_error == cli_error
    assert count_oracles(ctx.daemon.home, ctx.project) == 0


def test_oracle_register_wrong_field_type_returns_structured_type_error_on_cli_and_mcp(local_delivery):
    ctx = prepare_oracle_project(local_delivery)
    payload = ctx.oracle_payload(request_id="req-wrong-type-revision", expected_revision="1")

    cli_error = parse_cli_error(ctx.daemon.cli_process("oracle.register", payload))
    mcp_error, _ = parse_mcp_error(call_mcp_command(ctx.daemon, ctx.leader_token, "oracle.register", payload))

    for error in (cli_error, mcp_error):
        assert_structured_input_invalid(error, command="oracle.register", field_path="/expected_revision")
        assert any(
            item.get("field_path") == "/expected_revision"
            and item.get("expected_type") == "integer"
            and item.get("actual_type") == "string"
            for item in error["type_errors"]
        ), error
        assert error["missing_fields"] == []
        assert error["unknown_fields"] == []
        assert error["legacy_fields"] == []
    assert mcp_error == cli_error

    # JSON booleans are not valid JSON integers even though bool subclasses int in Python.
    bool_payload = ctx.oracle_payload(request_id="req-wrong-type-bool-revision", expected_revision=True)
    bool_error = parse_cli_error(ctx.daemon.cli_process("oracle.register", bool_payload))
    assert_structured_input_invalid(bool_error, command="oracle.register", field_path="/expected_revision")
    assert any(
        item.get("field_path") == "/expected_revision"
        and item.get("expected_type") == "integer"
        and item.get("actual_type") == "boolean"
        for item in bool_error["type_errors"]
    ), bool_error

    # Valid integer type with a mismatched revision must still surface CAS STATE_CONFLICT.
    stale_payload = ctx.oracle_payload(request_id="req-stale-int-revision", expected_revision=999)
    stale_error = parse_cli_error(ctx.daemon.cli_process("oracle.register", stale_payload))
    assert stale_error["code"] == "STATE_CONFLICT"
    assert count_oracles(ctx.daemon.home, ctx.project) == 0


@pytest.mark.parametrize(
    ("legacy_name", "current_name"),
    list(ORACLE_REGISTER_LEGACY_FIELDS.items()),
    ids=list(ORACLE_REGISTER_LEGACY_FIELDS.keys()),
)
def test_oracle_register_legacy_field_reports_explicit_replacement_on_cli_and_mcp(
    local_delivery, legacy_name, current_name
):
    ctx = prepare_oracle_project(local_delivery)
    payload = ctx.oracle_payload(request_id=f"req-legacy-{legacy_name}")
    payload[legacy_name] = payload.pop(current_name)

    cli_error = parse_cli_error(ctx.daemon.cli_process("oracle.register", payload))
    mcp_error, _ = parse_mcp_error(call_mcp_command(ctx.daemon, ctx.leader_token, "oracle.register", payload))

    expected_legacy_path = f"/{legacy_name}"
    expected_replacement_path = f"/{current_name}"
    for error in (cli_error, mcp_error):
        assert_structured_input_invalid(error, command="oracle.register")
        assert error["field_path"] in {expected_legacy_path, expected_replacement_path}, error
        assert any(
            item.get("field_path") == expected_legacy_path
            and item.get("replacement") == expected_replacement_path
            for item in error["legacy_fields"]
        ), error
    assert mcp_error == cli_error
    assert count_oracles(ctx.daemon.home, ctx.project) == 0


def test_oracle_register_all_legacy_fields_reported_together_on_cli_and_mcp(local_delivery):
    ctx = prepare_oracle_project(local_delivery)
    payload = ctx.oracle_payload(request_id="req-all-legacy-fields")
    for legacy_name, current_name in ORACLE_REGISTER_LEGACY_FIELDS.items():
        payload[legacy_name] = payload.pop(current_name)

    cli_error = parse_cli_error(ctx.daemon.cli_process("oracle.register", payload))
    mcp_error, _ = parse_mcp_error(call_mcp_command(ctx.daemon, ctx.leader_token, "oracle.register", payload))

    for error in (cli_error, mcp_error):
        assert_structured_input_invalid(error, command="oracle.register")
        reported = {
            (item.get("field_path"), item.get("replacement"))
            for item in error["legacy_fields"]
            if isinstance(item, dict)
        }
        expected = {
            (f"/{legacy_name}", f"/{current_name}")
            for legacy_name, current_name in ORACLE_REGISTER_LEGACY_FIELDS.items()
        }
        assert expected <= reported, error
    assert mcp_error == cli_error
    assert count_oracles(ctx.daemon.home, ctx.project) == 0


@pytest.mark.parametrize("channel", ["cli", "mcp"])
def test_guided_single_retry_after_four_input_errors_persists_exactly_one_oracle(local_delivery, channel):
    ctx = prepare_oracle_project(local_delivery)
    reused_request_id = f"oracle-guided-retry-{channel}"

    def submit(payload):
        if channel == "cli":
            result = ctx.daemon.cli_process("oracle.register", payload)
            if result.returncode == 0:
                return True, json.loads(result.stdout)
            return False, parse_cli_error(result)
        result = call_mcp_command(ctx.daemon, ctx.leader_token, "oracle.register", payload)
        if not result.isError:
            return True, json.loads(result.content[0].text)
        error, _ = parse_mcp_error(result)
        return False, error

    # 1) Missing required field (oracle_id)
    missing_payload = ctx.oracle_payload(request_id=reused_request_id)
    del missing_payload["oracle_id"]
    ok1, err1 = submit(missing_payload)
    assert not ok1
    assert_structured_input_invalid(err1, command="oracle.register", field_path="/oracle_id")
    assert "/oracle_id" in err1["missing_fields"]

    # 2) Unknown extra field (extra_flag) reusing the exact same request_id
    extra_payload = ctx.oracle_payload(request_id=reused_request_id, extra_flag=True)
    ok2, err2 = submit(extra_payload)
    assert not ok2
    assert_structured_input_invalid(err2, command="oracle.register", field_path="/extra_flag")
    assert "/extra_flag" in err2["unknown_fields"]

    # 3) Wrong field type (expected_revision as string) reusing the exact same request_id
    wrong_type_payload = ctx.oracle_payload(request_id=reused_request_id, expected_revision="1")
    ok3, err3 = submit(wrong_type_payload)
    assert not ok3
    assert_structured_input_invalid(err3, command="oracle.register", field_path="/expected_revision")
    type_entry = next(
        item for item in err3["type_errors"] if item.get("field_path") == "/expected_revision"
    )
    assert (type_entry["expected_type"], type_entry["actual_type"]) == ("integer", "string")

    # 4) Legacy field names reusing the exact same request_id
    legacy_payload = ctx.oracle_payload(request_id=reused_request_id)
    for legacy_name, current_name in ORACLE_REGISTER_LEGACY_FIELDS.items():
        legacy_payload[legacy_name] = legacy_payload.pop(current_name)
    ok4, err4 = submit(legacy_payload)
    assert not ok4
    assert_structured_input_invalid(err4, command="oracle.register")
    assert len(err4["legacy_fields"]) >= len(ORACLE_REGISTER_LEGACY_FIELDS)

    # None of the 4 rejected requests may persist an Oracle, decision, event, or commands idempotency row.
    assert count_oracles(ctx.daemon.home, ctx.project) == 0
    assert count_command_rows(ctx.daemon.home, reused_request_id) == 0
    assert count_events(ctx.daemon.home, ctx.project, "oracle.ready") == 0
    assert ctx.daemon.cli("task.get", scope_id=ctx.project, task_id="work").get("oracle_ref") is None

    # Derive a single corrected request from the 4 structured error contracts and retry once with reused_request_id.
    repaired = dict(legacy_payload) | {"extra_flag": True, "expected_task_revision": "1"}
    repaired.pop("oracle_id", None)
    for mapping in err4["legacy_fields"]:
        old_key = mapping["field_path"].lstrip("/")
        new_key = mapping["replacement"].lstrip("/")
        if old_key in repaired:
            repaired[new_key] = repaired.pop(old_key)
    for unknown_path in err2["unknown_fields"]:
        repaired.pop(unknown_path.lstrip("/"), None)
    for entry in err3["type_errors"]:
        key = entry["field_path"].lstrip("/")
        if entry["expected_type"] == "integer" and isinstance(repaired.get(key), str):
            repaired[key] = int(repaired[key])
    for missing_path in err1["missing_fields"]:
        key = missing_path.lstrip("/")
        if key == "oracle_id":
            repaired[key] = "fixture-oracle-guided"

    ok_retry, accepted = submit(repaired)
    assert ok_retry, accepted
    assert accepted["accepted"] is True
    assert accepted["result"]["oracle_id"] == "fixture-oracle-guided"
    assert count_oracles(ctx.daemon.home, ctx.project) == 1
    assert count_command_rows(ctx.daemon.home, reused_request_id) == 1
    assert ctx.daemon.cli("task.get", scope_id=ctx.project, task_id="work")["oracle_ref"] == "fixture-oracle-guided"

    # Replaying the exact accepted request must remain idempotent with still exactly 1 Oracle record.
    ok_replay, replayed = submit(repaired)
    assert ok_replay and replayed == accepted
    assert count_oracles(ctx.daemon.home, ctx.project) == 1


def test_sensitive_field_input_errors_never_leak_secret_values(local_delivery):
    ctx = prepare_oracle_project(local_delivery, project="alpha")
    register_project(local_delivery, "draft-proj")
    draft_leader = issue_leader_credential(local_delivery, "draft-proj")

    # 1) Forbidden key / password fields on handoff.export via CLI
    for forbidden_key in ("key", "password"):
        handoff_result = local_delivery.cli_process(
            "handoff.export",
            {
                "scope_id": "alpha",
                "request_id": f"req-handoff-forbidden-{forbidden_key}",
                forbidden_key: SYNTHETIC_SECRET,
            },
        )
        handoff_error = parse_cli_error(handoff_result)
        assert_structured_input_invalid(handoff_error, command="handoff.export")
        assert (
            handoff_error["field_path"] == f"/{forbidden_key}"
            or f"/{forbidden_key}" in handoff_error["unknown_fields"]
        ), handoff_error
        assert SYNTHETIC_SECRET not in handoff_result.stderr

    # 2) Wrong type on sensitive raw_message field in baseline.confirm via BOTH CLI and MCP
    bad_raw_message_payload = {
        "scope_id": "draft-proj",
        "request_id": "req-baseline-secret-raw-message",
        "expected_revision": 0,
        "baseline": {"requirements": ["REQ-SECRET"]},
        "raw_message": [SYNTHETIC_SECRET],
        "actor_id": "fixture-user",
    }
    cli_baseline_res = local_delivery.cli_process("baseline.confirm", bad_raw_message_payload)
    cli_baseline_err = parse_cli_error(cli_baseline_res)
    mcp_baseline_res = call_mcp_command(local_delivery, draft_leader, "baseline.confirm", bad_raw_message_payload)
    mcp_baseline_err, mcp_baseline_raw = parse_mcp_error(mcp_baseline_res)

    for error in (cli_baseline_err, mcp_baseline_err):
        assert_structured_input_invalid(error, command="baseline.confirm", field_path="/raw_message")
        assert any(
            item.get("field_path") == "/raw_message"
            and item.get("expected_type") == "string"
            and item.get("actual_type") == "array"
            for item in error["type_errors"]
        ), error
    assert SYNTHETIC_SECRET not in cli_baseline_res.stderr
    assert SYNTHETIC_SECRET not in mcp_baseline_raw

    # 3) Sensitive extra fields (token, secret) on oracle.register via BOTH CLI and MCP
    for sensitive_name in ("token", "secret"):
        secret_oracle_payload = ctx.oracle_payload(
            request_id=f"req-oracle-sensitive-{sensitive_name}",
            **{sensitive_name: SYNTHETIC_SECRET},
        )
        cli_res = local_delivery.cli_process("oracle.register", secret_oracle_payload)
        cli_err = parse_cli_error(cli_res)
        mcp_res = call_mcp_command(local_delivery, ctx.leader_token, "oracle.register", secret_oracle_payload)
        mcp_err, mcp_raw = parse_mcp_error(mcp_res)
        for error in (cli_err, mcp_err):
            assert_structured_input_invalid(error, command="oracle.register", field_path=f"/{sensitive_name}")
            assert f"/{sensitive_name}" in error["unknown_fields"]
        assert SYNTHETIC_SECRET not in cli_res.stderr
        assert SYNTHETIC_SECRET not in mcp_raw

    # Confirm daemon.log actually recorded the failed INPUT_INVALID operations without leaking the secret.
    daemon_log = local_delivery.log.read_text(encoding="utf-8")
    assert "req-baseline-secret-raw-message" in daemon_log
    assert "req-oracle-sensitive-token" in daemon_log
    assert SYNTHETIC_SECRET not in daemon_log
    mcp_log = local_delivery.workspace / "mcp.log"
    if mcp_log.exists():
        assert SYNTHETIC_SECRET not in mcp_log.read_text(encoding="utf-8")


def test_public_error_redacts_nested_secrets_in_details_while_preserving_metadata():
    opaque_token = "OPAQUE_REQUEST_TOKEN_774"
    # 1) Without request_secrets set, named credentials and sensitive keys must still be redacted.
    err_named = DeliveryError(
        "INPUT_INVALID",
        f"Invalid field /token: token={SYNTHETIC_SECRET}",
        details={
            "contract_version": CONTRACT_VERSION,
            "command": "oracle.register",
            "field_path": "/token",
            "missing_fields": [],
            "unknown_fields": ["/token"],
            "legacy_fields": [],
            "type_errors": [
                {
                    "field_path": "/token",
                    "expected_type": "string",
                    "actual_type": "integer",
                }
            ],
            "recoverable_action": f"Remove /token (do not echo password={SYNTHETIC_SECRET})",
            "nested_debug": {
                "password": SYNTHETIC_SECRET,
                "raw_message": SYNTHETIC_SECRET,
                "token": SYNTHETIC_SECRET,
                "secret": SYNTHETIC_SECRET,
                "items": [f"https://user:{SYNTHETIC_SECRET}@example.invalid/repo"],
            },
        },
    )
    rendered_named = public_error(
        err_named,
        {"project_id": "alpha", "task_id": "work", "operation_id": "op-redact-1"},
    )
    serialized_named = json.dumps(rendered_named, ensure_ascii=False)
    assert SYNTHETIC_SECRET not in serialized_named
    assert rendered_named["code"] == "INPUT_INVALID"
    assert rendered_named["contract_version"] == CONTRACT_VERSION
    assert rendered_named["command"] == "oracle.register"
    assert rendered_named["field_path"] == "/token"
    assert rendered_named["unknown_fields"] == ["/token"]
    assert rendered_named["type_errors"] == [
        {"field_path": "/token", "expected_type": "string", "actual_type": "integer"}
    ]

    # 2) With request_secrets bound, opaque credential bytes must also be redacted from nested details.
    token_ctx = request_secrets.set((opaque_token.encode("utf-8"),))
    try:
        err_opaque = DeliveryError(
            "INPUT_INVALID",
            f"Rejected input mentioning {opaque_token}",
            details={
                "contract_version": CONTRACT_VERSION,
                "command": "oracle.register",
                "field_path": "/oracle_id",
                "missing_fields": ["/oracle_id"],
                "unknown_fields": [],
                "legacy_fields": [],
                "type_errors": [],
                "recoverable_action": f"Supply /oracle_id without echoing {opaque_token}",
                "nested": [opaque_token],
            },
        )
        rendered_opaque = public_error(
            err_opaque,
            {"project_id": "alpha", "task_id": "work", "operation_id": "op-redact-2"},
        )
    finally:
        request_secrets.reset(token_ctx)

    assert opaque_token not in json.dumps(rendered_opaque, ensure_ascii=False)
    assert rendered_opaque["field_path"] == "/oracle_id"
    assert rendered_opaque["missing_fields"] == ["/oracle_id"]


def test_auth_and_authorization_precede_input_schema_validation(local_delivery):
    ctx = prepare_oracle_project(local_delivery, project="alpha", include_active_worker=True)
    register_project(local_delivery, "beta")
    beta_leader = issue_leader_credential(local_delivery, "beta")

    malformed_payload = {
        "scope_id": "alpha",
        "task_id": "work",
        "expected_revision": "1",
        "oracle_content_ref": ctx.content_ref,
        "extra_flag": True,
        # Intentionally missing request_id, oracle_id, review_ref, author_attempt_id.
    }
    malformed_with_request_id = malformed_payload | {"request_id": "req-malformed-authz"}

    # 1) Unauthenticated MCP call (no COCO_TOKEN) -> AUTH_REQUIRED, never INPUT_INVALID
    for payload in (malformed_payload, malformed_with_request_id, {}):
        unauth_err, unauth_raw = parse_mcp_error(call_mcp_command(local_delivery, None, "oracle.register", payload))
        assert unauth_err.get("code") == "AUTH_REQUIRED", unauth_err
        assert unauth_err.get("code") != "INPUT_INVALID"
        for probe in ("oracle_id", "extra_flag", "oracle_content_ref"):
            assert probe not in unauth_raw

    # 2) Unknown / forged COCO_TOKEN -> AUTH_REQUIRED, never INPUT_INVALID
    for payload in (malformed_payload, {}):
        bad_tok_err, bad_tok_raw = parse_mcp_error(
            call_mcp_command(local_delivery, "forged-unknown-token", "oracle.register", payload)
        )
        assert bad_tok_err.get("code") == "AUTH_REQUIRED", bad_tok_err
        for probe in ("oracle_id", "extra_flag", "oracle_content_ref"):
            assert probe not in bad_tok_raw

    # 3) Cross-project leader token (beta leader calling alpha) -> PERMISSION_REQUIRED, never INPUT_INVALID
    for payload in (malformed_payload, malformed_with_request_id):
        cross_err, cross_raw = parse_mcp_error(
            call_mcp_command(local_delivery, beta_leader, "oracle.register", payload)
        )
        assert cross_err.get("code") == "PERMISSION_REQUIRED", cross_err
        for probe in ("oracle_id", "extra_flag", "oracle_content_ref"):
            assert probe not in cross_raw

    # 4) Active worker token in alpha calling oracle.register -> PERMISSION_REQUIRED, never INPUT_INVALID
    assert ctx.worker_token is not None
    for payload in (malformed_payload, malformed_with_request_id):
        worker_err, worker_raw = parse_mcp_error(
            call_mcp_command(local_delivery, ctx.worker_token, "oracle.register", payload)
        )
        assert worker_err.get("code") == "PERMISSION_REQUIRED", worker_err
        for probe in ("oracle_id", "extra_flag", "oracle_content_ref"):
            assert probe not in worker_raw

    assert count_oracles(local_delivery.home, "alpha") == 0


def test_controller_direct_authorization_precedes_input_validation(tmp_path):
    fixture = ControllerFixture(tmp_path)
    try:
        fixture.ready_project("alpha")
        fixture.ready_project("beta")

        malformed = {
            "scope_id": "alpha",
            "request_id": "direct-malformed",
            "task_id": "work",
            "expected_revision": "1",
            "oracle_content_ref": "legacy-ref",
            "extra_flag": True,
        }
        beta_leader = fixture.leader("beta")
        alpha_worker = Caller("worker-alpha", "test", project_id="alpha", task_id="work", delegated=True)

        for unauthorized in (beta_leader, alpha_worker):
            with pytest.raises(DeliveryError) as exc:
                fixture.controller.execute("oracle.register", malformed, unauthorized)
            assert exc.value.code == "PERMISSION_REQUIRED"

        # Authorized leader receives structured INPUT_INVALID directly from Controller.
        with pytest.raises(DeliveryError) as invalid:
            fixture.controller.execute("oracle.register", malformed, fixture.leader("alpha"))
        assert invalid.value.code == "INPUT_INVALID"
        details = invalid.value.details
        assert details.get("contract_version") == CONTRACT_VERSION
        assert details.get("command") == "oracle.register"
        assert isinstance(details.get("field_path"), str) and details["field_path"].startswith("/")
        assert any(
            details.get(key)
            for key in ("missing_fields", "unknown_fields", "legacy_fields", "type_errors")
        ), details

        # Single-fault missing oracle_id reports exact JSON pointer directly from Controller.
        missing_only = {
            "scope_id": "alpha",
            "request_id": "direct-missing-oracle-id",
            "task_id": "work",
            "expected_revision": 1,
            "author_attempt_id": "attempt-1",
            "content_ref": "a" * 64,
            "review_ref": "b" * 64,
        }
        with pytest.raises(DeliveryError) as missing_exc:
            fixture.controller.execute("oracle.register", missing_only, fixture.leader("alpha"))
        assert missing_exc.value.code == "INPUT_INVALID"
        assert missing_exc.value.details.get("field_path") == "/oracle_id"
        assert "/oracle_id" in missing_exc.value.details.get("missing_fields", [])
    finally:
        fixture.controller.close()


def test_command_contract_introspection_on_cli_and_mcp(local_delivery):
    register_project(local_delivery, "alpha")
    register_project(local_delivery, "beta")
    alpha_leader = issue_leader_credential(local_delivery, "alpha")
    beta_leader = issue_leader_credential(local_delivery, "beta")

    events_before = count_events(local_delivery.home, "alpha")
    authority_events_before = count_events(local_delivery.home, "authority")

    # 1) CLI omitting scope_id -> unambiguously defaults to "authority"
    cli_contract = local_delivery.cli("command.contract", command="oracle.register")
    assert (
        local_delivery.cli("command.contract", scope_id="authority", command="oracle.register")
        == cli_contract
    )

    # 2) MCP with project leader token omitting scope_id -> unambiguously defaults to project scope
    mcp_response = call_mcp_command(
        local_delivery,
        alpha_leader,
        "command.contract",
        {"command": "oracle.register"},
    )
    assert not mcp_response.isError, mcp_response.content
    mcp_contract = json.loads(mcp_response.content[0].text)

    explicit_mcp_response = call_mcp_command(
        local_delivery,
        alpha_leader,
        "command.contract",
        {"scope_id": "alpha", "command": "oracle.register"},
    )
    assert not explicit_mcp_response.isError, explicit_mcp_response.content
    assert json.loads(explicit_mcp_response.content[0].text) == mcp_contract

    assert mcp_contract == cli_contract

    for contract in (cli_contract, mcp_contract):
        assert contract["command"] == "oracle.register"
        assert contract["contract_version"] == CONTRACT_VERSION
        required_fields = contract["required_fields"]
        optional_fields = contract["optional_fields"]
        fields = contract["fields"]
        legacy_fields = contract["legacy_fields"]

        assert isinstance(required_fields, list)
        assert isinstance(optional_fields, list)
        assert isinstance(fields, dict)
        assert isinstance(legacy_fields, dict)
        assert ORACLE_REGISTER_REQUIRED_FIELDS <= set(required_fields)
        assert set(required_fields).isdisjoint(set(optional_fields))
        assert set(required_fields) | set(optional_fields) <= set(fields.keys())

        for field_name in (*required_fields, *optional_fields):
            meta = fields[field_name]
            assert isinstance(meta, dict), (field_name, meta)
            assert isinstance(meta.get("type"), str) and meta["type"], (field_name, meta)
            assert isinstance(meta.get("sensitive"), bool), (field_name, meta)

        assert fields["expected_revision"]["type"] == "integer"
        assert fields["oracle_id"]["type"] == "string"
        assert fields["oracle_id"]["sensitive"] is False
        for old_name, new_name in ORACLE_REGISTER_LEGACY_FIELDS.items():
            assert legacy_fields.get(old_name) == new_name, legacy_fields
            assert new_name in fields

    # Sensitive field metadata check on baseline.confirm
    baseline_contract = local_delivery.cli("command.contract", command="baseline.confirm")
    assert baseline_contract["command"] == "baseline.confirm"
    assert baseline_contract["contract_version"] == CONTRACT_VERSION
    assert baseline_contract["fields"]["raw_message"]["type"] == "string"
    assert baseline_contract["fields"]["raw_message"]["sensitive"] is True

    # Read-only query must not append project or authority events.
    assert count_events(local_delivery.home, "alpha") == events_before
    assert count_events(local_delivery.home, "authority") == authority_events_before

    # 3) Unknown command raises COMMAND_UNSUPPORTED on both CLI and MCP
    cli_unknown = parse_cli_error(
        local_delivery.cli_process("command.contract", {"command": "nonexistent.command"})
    )
    assert cli_unknown["code"] == "COMMAND_UNSUPPORTED"

    mcp_unknown, _ = parse_mcp_error(
        call_mcp_command(local_delivery, alpha_leader, "command.contract", {"command": "nonexistent.command"})
    )
    assert mcp_unknown["code"] == "COMMAND_UNSUPPORTED"

    # 4) Auth, cross-project authorization, and explicit empty scope_id enforcement
    unauth_contract, _ = parse_mcp_error(
        call_mcp_command(local_delivery, None, "command.contract", {"command": "oracle.register"})
    )
    assert unauth_contract["code"] == "AUTH_REQUIRED"

    cross_scope_contract, _ = parse_mcp_error(
        call_mcp_command(
            local_delivery,
            beta_leader,
            "command.contract",
            {"scope_id": "alpha", "command": "oracle.register"},
        )
    )
    assert cross_scope_contract["code"] == "PERMISSION_REQUIRED"

    empty_scope_contract = parse_cli_error(
        local_delivery.cli_process("command.contract", {"scope_id": "", "command": "oracle.register"})
    )
    assert empty_scope_contract["code"] == "INPUT_INVALID"
