"""Keep the Controller authority namespace separate from new projects."""

import json

from test_transport_contract import local_delivery


def test_reserved_authority_scope_never_registers_a_new_project(local_delivery):
    daemon = local_delivery
    scope = {"scope_id": "authority"}
    global_capacity = daemon.cli("resources.candidates", **scope, role="test", config_groups=["g"])
    existing = daemon.cli("events.read", **scope, cursor=0)
    fields = {"expected_absent": True, "name": "Ordinary project", "repository_id": "123", "target_branch": "main",
              "workspace": str(daemon.workspace), "policy": {}}
    control = {"scope_id": "authority-demo"}
    registered = daemon.cli("project.register", **control, **fields, request_id="valid-registration")["result"]
    before = daemon.cli("project.status", **control)
    assert before["project"]["project_id"] == registered["project_id"] == control["scope_id"]
    assert before["project"]["revision"] == registered["revision"]

    for label in ("first-invalid-registration", "second-invalid-registration"):
        rejected = daemon.cli_process("project.register", {**scope, **fields, "request_id": label})
        assert rejected.returncode != 0
        error = json.loads(rejected.stderr)["error"]
        assert error["code"] == "INPUT_INVALID" and "authority" in error["message"].casefold()
    lookup = daemon.cli_process("project.status", scope)
    assert lookup.returncode != 0 and json.loads(lookup.stderr)["error"]["code"] == "NOT_FOUND"
    assert daemon.cli("events.read", **scope, cursor=0) == existing
    reported = daemon.cli("resources.candidates", **scope, role="test", config_groups=["g"])
    assert reported["capacity_scope"] == global_capacity["capacity_scope"] == "controller_local"
    assert reported["capacity_by_group"] == global_capacity["capacity_by_group"]

    assert daemon.cli("project.status", **control) == before
