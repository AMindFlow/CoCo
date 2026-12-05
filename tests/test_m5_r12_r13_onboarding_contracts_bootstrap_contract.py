"""Independent M5 R12/R13 Oracle; real local probes, no external services.

Authored from onboarding-and-usability.md and existing contract fixtures only.
Failures against unfinished M5 behavior are intentional; no production stubs.
"""

import json
import subprocess
import sys

import pytest

from controller.doctor import run_doctor
from controller.errors import DeliveryError
from test_controller_contract import ControllerFixture, task
from test_m1_r2_structured_input_errors_contract import parse_cli_error
from test_m2_r7_harness_adapters_contract import _probe_binary, no_network
from test_transport_contract import local_delivery


CORE_COMMANDS = {
    "project.register", "baseline.confirm", "plan.commit", "run.start",
    "resources.diagnose", "resources.bootstrap_local", "harness.observe",
    "harness.probe", "task.dispatch", "verification.local", "project.brief",
    "candidate.evaluate", "daemon.stop",
}
CATALOG_FIELDS = {
    "command", "category", "summary", "scope_kind", "required_fields",
    "optional_fields", "revision_field", "example_payload",
}


@pytest.fixture
def controller_fixture(tmp_path):
    fixture = ControllerFixture(tmp_path)
    try:
        yield fixture
    finally:
        fixture.controller.close()


def _catalog(result):
    items = result["commands"]
    assert items and isinstance(items, list)
    assert len({item["command"] for item in items}) == len(items)
    for item in items:
        assert CATALOG_FIELDS <= item.keys(), item
        assert item["scope_kind"] in {"authority", "project", "any"}
        assert isinstance(item["category"], str) and item["category"].strip()
        assert isinstance(item["summary"], str) and item["summary"].strip()
        assert isinstance(item["required_fields"], list)
        assert isinstance(item["optional_fields"], list)
        assert not set(item["required_fields"]) & set(item["optional_fields"])
        assert item["revision_field"] is None or isinstance(item["revision_field"], str)
        assert isinstance(item["example_payload"], dict)
    return items


@pytest.mark.parametrize("payload", [{}, {"scope_id": "authority"}])
def test_command_list_controller_catalog(controller_fixture, payload):
    f = controller_fixture
    items = _catalog(f.controller.execute("command.list", payload, f.operator))
    assert CORE_COMMANDS <= {item["command"] for item in items}


def test_command_list_category_is_a_nonempty_subset(controller_fixture):
    f = controller_fixture
    all_items = _catalog(f.controller.execute("command.list", {}, f.operator))
    category = next(item["category"] for item in all_items if item["command"] == "plan.commit")
    items = _catalog(f.controller.execute("command.list", {"category": category}, f.operator))
    assert all(item["category"] == category for item in items)
    assert items == [item for item in all_items if item["category"] == category]
    assert len(items) < len(all_items)



def test_command_list_contract_advertises_optional_filters(controller_fixture):
    f = controller_fixture
    contract = f.controller.execute(
        "command.contract", {"command": "command.list"}, f.operator,
    )
    assert contract["command"] == "command.list"
    assert contract["required_fields"] == []
    assert {"scope_id", "category"} <= set(contract["optional_fields"])


def test_command_list_rejects_unknown_fields(controller_fixture):
    f = controller_fixture
    with pytest.raises(DeliveryError) as error:
        f.controller.execute("command.list", {"unexpected": True}, f.operator)
    assert error.value.code == "INPUT_INVALID"


def test_command_list_daemon_cli_filters_and_rejects_unknown_fields(local_delivery):
    all_items = _catalog(local_delivery.cli("command.list"))
    assert CORE_COMMANDS <= {item["command"] for item in all_items}
    category = next(item["category"] for item in all_items if item["command"] == "plan.commit")
    scoped = _catalog(local_delivery.cli("command.list", scope_id="authority"))
    assert scoped == all_items
    filtered = _catalog(local_delivery.cli("command.list", scope_id="authority", category=category))
    assert filtered == [item for item in all_items if item["category"] == category]
    error = parse_cli_error(local_delivery.cli_process("command.list", {"unexpected": True}))
    assert error["code"] == "INPUT_INVALID"


@pytest.mark.parametrize(("command", "required", "revision", "scope"), [
    ("project.register", {"scope_id", "request_id", "expected_absent", "repository_id",
                          "name", "target_branch", "workspace"}, None, "project"),
    ("plan.commit", {"scope_id", "request_id", "expected_revision", "baseline_ref", "tasks"},
     "plan_revision", "project"),
    ("run.start", {"scope_id", "request_id", "expected_revision"}, "control_revision", "project"),
    ("baseline.confirm", {"scope_id", "request_id", "expected_revision"}, "baseline_revision", "project"),
    ("resources.diagnose", {"scope_id", "role"}, None, None),
    ("harness.observe", {"scope_id", "request_id", "harness", "family", "source", "version"},
     None, "authority"),
    ("resources.bootstrap_local", {"scope_id", "request_id"}, None, "authority"),
])
def test_command_contract_complete_metadata(controller_fixture, command, required, revision, scope):
    f = controller_fixture
    contract = f.controller.execute("command.contract", {"command": command}, f.operator)
    assert contract["command"] == command
    assert required <= set(contract["required_fields"])
    if revision is not None:
        assert contract["revision_field"] == revision
    if scope is not None:
        assert contract["scope_kind"] == scope


def test_project_register_from_contract_succeeds_first_try(controller_fixture, tmp_path):
    f = controller_fixture
    contract = f.controller.execute("command.contract", {"command": "project.register"}, f.operator)
    workspace = tmp_path / "guided-project"
    workspace.mkdir()
    values = {
        "scope_id": "guided", "request_id": "guided-register", "expected_absent": True,
        "repository_id": "local-guided", "name": "Guided project", "target_branch": "main",
        "workspace": str(workspace),
    }
    # Use exactly the advertised fields, without repairing an error response.
    payload = {field: values[field] for field in contract["required_fields"]}
    assert f.controller.execute("project.register", payload, f.operator)["accepted"] is True
    assert f.query("project.status", "guided")["project"]["repository_id"] == "local-guided"


@pytest.mark.parametrize(("command", "field"), [
    ("baseline.confirm", "baseline_revision"),
    ("plan.commit", "plan_revision"),
    ("run.start", "control_revision"),
])
def test_revision_conflict_explains_expected_and_actual(controller_fixture, command, field):
    f = controller_fixture
    f.register("proj")
    payload = {"baseline": {"requirements": ["R12"]}, "raw_message": "Approve.", "actor_id": "human"}
    if command != "baseline.confirm":
        baseline = f.confirm_baseline("proj")
        payload = {"baseline_ref": baseline, "tasks": [task("work")]}
        if command == "run.start":
            f.write("plan.commit", "proj", expected_revision=0, **payload)
            payload = {}
    before = f.query("project.status", "proj")["project"]
    actual = before[field]
    with pytest.raises(DeliveryError) as error:
        f.write(command, "proj", expected_revision=actual + 9, **payload)
    assert error.value.code == "STATE_CONFLICT"
    assert error.value.details["revision_field"] == field
    assert error.value.details["expected_revision"] == actual + 9
    assert error.value.details["actual_revision"] == actual
    assert field in str(error.value)
    assert f.query("project.status", "proj")["project"] == before


def _python(*args):
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, timeout=10)


def test_deliveryctl_help_groups_core_examples():
    result = _python("-m", "cli.main", "--help")
    assert result.returncode == 0, result.stderr
    for command in ("command.list", "project.register", "plan.commit",
                    "resources.bootstrap_local", "verification.local"):
        assert command in result.stdout
    # Examples must occupy multiple sections, rather than one flat command line.
    sections = result.stdout.split("\n\n")
    example_sections = [s for s in sections if any(c in s for c in CORE_COMMANDS)]
    assert len(example_sections) >= 2, result.stdout


def test_cli_missing_daemon_explains_how_to_start(tmp_path):
    home = tmp_path / "stopped-home"
    home.mkdir(mode=0o700)
    result = _python("-m", "cli.main", "--home", str(home), "command.list")
    assert result.returncode != 0
    assert "deliveryd" in result.stderr and "daemon.start" in result.stderr


def test_deliveryd_help_explains_private_home():
    result = _python("-m", "controller.daemon", "--help")
    assert result.returncode == 0, result.stderr
    assert "0700" in result.stdout


def test_deliveryd_insecure_home_has_actionable_error_without_traceback(tmp_path):
    home = tmp_path / "insecure-home"
    home.mkdir()
    home.chmod(0o755)
    result = _python("-m", "controller.daemon", "--home", str(home))
    assert result.returncode != 0
    assert "chmod 700" in result.stderr
    assert "Traceback (most recent call last):" not in result.stderr + result.stdout


def test_mcp_import_is_warning_free_and_exposes_async_catalog_tools():
    result = _python("-W", "always", "-c", """
import inspect, warnings
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter('always')
    import mcp_facade
assert not [w for w in caught if w.category.__name__ == 'IncompleteFieldDefinitionWarning'], caught
assert inspect.iscoroutinefunction(mcp_facade.delivery_command_list)
assert inspect.iscoroutinefunction(mcp_facade.delivery_command_contract)
""")
    assert result.returncode == 0, result.stderr


def test_delivery_mcp_help_has_no_incomplete_field_warnings():
    # Invoke the installed entry point without assuming its installation directory.
    result = _python("-W", "always", "-c", """
import sys
from importlib.metadata import entry_points
sys.argv = ['delivery-mcp', '--help']
entry_points(group='console_scripts', name='delivery-mcp')['delivery-mcp'].load()()
""")
    assert result.returncode == 0, result.stderr
    assert "IncompleteFieldDefinitionWarning" not in result.stdout + result.stderr


@pytest.mark.parametrize("command", ["harness.observe", "resources.bootstrap_local"])
def test_project_scope_operator_is_told_to_use_authority(controller_fixture, command):
    f = controller_fixture
    f.register("proj")
    payload = {}
    if command == "harness.observe":
        payload = {"harness": "codex", "family": "codex", "source": "local_cli_probe", "version": "0.174.0"}
    with pytest.raises(DeliveryError) as error:
        f.write(command, "proj", caller=f.operator, **payload)
    assert error.value.code == "PERMISSION_REQUIRED"
    assert error.value.details["expected_scope_id"] == "authority"
    assert "authority" in str(error.value)


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "missing"])
def test_agy_probe_is_real_local_observation(tmp_path, no_network, installed):
    from adapters.cli_harnesses import probe_harness

    binary = tmp_path / "missing-agy"
    if installed:
        binary, log = _probe_binary(tmp_path, "agy", "1.2.3")
    result = probe_harness("agy", binary=str(binary))
    assert result["installed"] is installed
    if installed:
        assert result["version"] == "1.2.3"
        assert json.loads(log.read_text().splitlines()[0]) == ["--version"]
        assert all(json.loads(line) == ["--version"] for line in log.read_text().splitlines())
    else:
        assert result["allowed_deliver_to"] == []
    assert no_network == []


@pytest.fixture
def bootstrap_fixture(tmp_path, monkeypatch, no_network):
    binaries = tmp_path / "bin"
    binaries.mkdir()
    _probe_binary(binaries, "codex", "0.174.0")
    # Only our executable can be discovered; dsh is absent even on developer hosts.
    monkeypatch.setenv("PATH", str(binaries))
    fixture = ControllerFixture(tmp_path)
    config = {"g": {"maxConcurrent": 2, "pool": {
        "test": [{"model": "codex-model", "effort": "high", "harness": "codex"}],
        "develop": [{"model": "dsh-model", "effort": "high", "harness": "dsh"}],
    }}}
    fixture.resource_source.write_text(json.dumps(config), encoding="utf-8")
    fixture.restart()
    fixture.register("proj")
    try:
        yield fixture
    finally:
        fixture.controller.close()


def _diagnose(f, role):
    return f.query("resources.diagnose", "proj", caller=f.operator, role=role, config_groups=["g"])


def _bootstrap(f, request_id="bootstrap"):
    return f.write("resources.bootstrap_local", "authority", caller=f.operator,
                   request_id=request_id, harnesses=["codex", "dsh"])["result"]


def _assert_bootstrapped(f):
    assert len(_diagnose(f, "test")["candidates"]) > 0
    missing = _diagnose(f, "develop")
    assert len(missing["candidates"]) == 0
    assert [item["basis"] for item in missing["excluded_candidates"]] == ["NO_POSITIVE_SIGNAL"]
    observation = f.controller.store.get("authority", "harness", "codex")
    assert observation["source"] == "local_cli_probe"
    assert observation["version"] == "0.174.0"
    assert "dsh" not in {row["harness"] for row in f.controller.store.find("authority", "harness")}


def test_bootstrap_only_installed_harness_becomes_a_candidate(bootstrap_fixture):
    f = bootstrap_fixture
    assert len(_diagnose(f, "test")["candidates"]) == 0
    assert len(_diagnose(f, "develop")["candidates"]) == 0
    result = _bootstrap(f)
    assert {"configuration_revision", "observed_harnesses", "unavailable_harnesses",
            "observed_option_count", "available_by_role", "next_step"} <= result.keys()
    assert "codex" in json.dumps(result["observed_harnesses"])
    assert "dsh" not in json.dumps(result["observed_harnesses"])
    assert "dsh" in json.dumps(result["unavailable_harnesses"])
    assert result["observed_option_count"] == 1
    _assert_bootstrapped(f)
    assert _bootstrap(f) == result  # Request replay cannot duplicate positive facts.


def test_bootstrap_observations_restore_after_controller_restart(bootstrap_fixture):
    f = bootstrap_fixture
    _bootstrap(f)
    f.restart()  # Exercises restore_resource_observations without another probe/write.
    _assert_bootstrapped(f)


def test_doctor_local_project_stages_and_bootstrap_guidance(controller_fixture, no_network):
    f = controller_fixture
    f.register("proj")  # The shared fixture uses non-numeric repository_id='repo-proj'.
    report = run_doctor(f.state_dir, "proj", f.resource_source, None, verify_github=False)
    checks = report["checks"]
    assert checks
    for check in checks:
        assert check["stage"] in {"local", "remote_github"}
        assert type(check["required_for_local"]) is bool
    github = [check for check in checks if check["check_id"].startswith("github.")]
    assert github
    assert all(c["stage"] == "remote_github" and c["required_for_local"] is False for c in github)
    by_id = {check["check_id"]: check for check in checks}
    for name in ("resources.pool", "harness.binding"):
        check = by_id[name]
        assert check["stage"] == "local"
        assert "resources.bootstrap_local" in json.dumps(check, ensure_ascii=False)
        assert "authority" in json.dumps(check, ensure_ascii=False)
