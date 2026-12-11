"""Independent Oracle A: R16 C01/C06/C08 and R18 C05, EXPECTED_RED.

Expected behavior comes from onboarding-and-usability.md. In-process Controller commands, real
Git output adoption and pytest execution; only the adapter's IPC boundary is
substituted in its focused text-propagation tests. No production mutations.
"""

from itertools import count
import json
from pathlib import Path
import subprocess
import sys

import pytest

from adapters import cli_harnesses
from controller.errors import DeliveryError
from controller.workspaces import prepare_workspace
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import (
    IMPLEMENTATION, INVOCATION, SUITE, commit_files, git, local_project,
)


class GitDelivery:
    """Exercise Controller commands with independently owned real Git outputs."""

    def __init__(self, harness, repo):
        self.h, self.repo = harness, repo
        self.ids = count(1)
        self.scope = "m6-oracle"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        self.base = commit_files(repo, {
            "textproc/__init__.py": "raise NotImplementedError\n",
            "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
        })
        self.write("project.register", expected_absent=True, repository_id="local-m6",
                   name="M6 independent Oracle", target_branch="main", workspace=str(repo), policy={})
        self.write("baseline.confirm", expected_revision=0,
                   baseline={"requirements": ["COCO-BETA-R16"]},
                   raw_message="Approve independent acceptance fixture.", actor_id="human-fixture")
        baseline = self.read("project.status")["project"]["baseline_ref"]
        self.write("plan.commit", expected_revision=0, baseline_ref=baseline, tasks=[
            task("oracle", owned_paths=["oracle.md"]) | {"deliver_to": "local"},
            task("other", owned_paths=["other.md"]) | {"deliver_to": "local"},
            task("test", owned_paths=["tests"]) | {"kind": "verification", "deliver_to": "local"},
            task("impl", owned_paths=["textproc"]) | {
                "role": "develop", "kind": "change", "deliver_to": "local"},
        ])
        self.write("run.start", expected_revision=0)
        self.write("resources.observe", scope_id="authority", observation={
            "signal": "HOST_EXPOSED", "source": "independent-test-fixture", "harness": "native"})

    def call(self, command, payload):
        caller = (self.h.operator if command == "project.register" or payload["scope_id"] == "authority"
                  else self.h.leader(self.scope))
        return self.h.controller.execute(command, payload, caller)

    def read(self, command, **payload):
        return self.call(command, {"scope_id": self.scope, **payload})

    def write(self, command, **payload):
        return self.read(command, request_id=f"m6-{next(self.ids)}", **payload)["result"]

    def get(self, task_id):
        return self.read("task.get", task_id=task_id)

    def object(self, content):
        return self.write("object.put", content=content)["object_ref"]

    def outputs(self, task_id):
        ref = self.get(task_id)["output_manifest_ref"]
        return json.loads(self.read("object.get", object_ref=ref)["content"])["outputs"]

    def dispatch(self, task_id):
        record = self.get(task_id)
        preparation = {} if record.get("workspace") else {
            "workspace_prepare": {"branch": f"work/{task_id}", "base_commit": self.base}}
        return self.write("task.dispatch", task_id=task_id,
                          expected_revision=record["task_revision"], config_groups=["g"],
                          invocation=INVOCATION, max_attempts_per_candidate=3,
                          max_total_attempts=3, **preparation)["attempt"]

    def produce(self, task_id, files):
        reserved = self.dispatch(task_id)
        begun = self.write("subagent.begin", attempt_id=reserved["attempt_id"],
                           expected_revision=reserved["revision"], ticket=reserved["ticket"],
                           plan_digest=reserved["plan_digest"])
        running = self.write("subagent.bind", attempt_id=begun["attempt_id"],
                             expected_revision=begun["revision"], handle=f"independent:{begun['attempt_id']}")
        record = self.get(task_id)
        sha = commit_files(Path(record["workspace"]), files)
        self.write("task.submit_result", attempt_id=running["attempt_id"],
                   expected_revision=record["task_revision"], execution_ended=True, exit_code=0,
                   manifest={"schema_version": 1, "project_id": self.scope, "task_id": task_id,
                             "task_revision": record["task_revision"],
                             "task_brief_digest": record["brief_digest"],
                             "attempt_id": running["attempt_id"],
                             "authority_epoch": self.read("project.status")["project"]["epoch"],
                             "outcome": "OUTPUT_READY", "outputs": [{"kind": "git_commit", "ref": sha}]})
        ended = self.read("subagent.status", attempt_id=running["attempt_id"])
        assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True
        output = self.outputs(task_id)[0]
        assert output == {"kind": "object", "ref": output["ref"], "source_kind": "git_commit",
                          "commit": sha, "required_object_refs": [output["required_object_refs"][0]]}
        return sha, ended

    def freeze(self, method="register", ref_kind="receipt", **overrides):
        output = self.outputs("oracle")[0]
        content = output["ref"] if ref_kind == "receipt" else output["required_object_refs"][0]
        review = self.object("Reviewed literal text processing expectations and independent ownership.")
        payload = dict(task_id="oracle", expected_revision=self.get("oracle")["task_revision"],
                       author_attempt_id=self.get("oracle")["current_attempt_id"], content_ref=content,
                       oracle_id="m6-oracle", target_task_ids=["impl"])
        if method == "register":
            payload["review_ref"] = review
        payload.update(overrides)
        result = self.write(f"oracle.{method}", **payload)
        if method == "draft":
            assert result["state"] == "draft"
            result = self.write("oracle.review", oracle_id=result["oracle_id"],
                                expected_revision=result["revision"], review_ref=review, outcome="accepted")
        assert result["state"] == "frozen"
        assert result["oracle_content_ref"] == content
        assert self.get("impl")["oracle_ref"] == result["oracle_id"]
        return result

    def verify(self):
        return self.write("verification.local", test_task_id="test", develop_task_id="impl",
                          python_executable=sys.executable, test_targets=["tests/test_textproc.py"],
                          wall_seconds=30)

    def receipts(self):
        return self.h.controller.store.find(self.scope, "local_verification")


@pytest.fixture
def git_delivery(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        yield GitDelivery(harness, tmp_path / "repo")
    finally:
        harness.controller.close()


def _author(p):
    return p.produce("oracle", {"oracle.md": "# Reviewed Oracle\nWord count uses whitespace-separated words.\n"})


@pytest.mark.parametrize("method", ["register", "draft"])
@pytest.mark.parametrize("ref_kind", ["receipt", "patch"])
@pytest.mark.parametrize("gate", ["dispatch", "reserve"])
def test_git_oracle_freezes_and_admits_develop(git_delivery, method, ref_kind, gate):
    p = git_delivery
    _author(p)
    p.freeze(method, ref_kind)
    if gate == "dispatch":
        attempt = p.dispatch("impl")
    else:
        record = p.get("impl")
        prepare_workspace(p.h.controller.store, p.scope, "impl",
                          expected_revision=record["task_revision"], branch="work/impl", base_commit=p.base)
        record = p.get("impl")
        candidates = p.read("resources.candidates", role="develop", config_groups=["g"])
        chain = p.write("subagent.plan_chain", task_id="impl", expected_revision=record["task_revision"],
                        config_groups=["g"], ordered_option_ids=[c["option_id"] for c in candidates["candidates"]],
                        selection_reason="Independent Oracle gate check")
        attempt = p.write("subagent.reserve", task_id="impl", expected_revision=record["task_revision"],
                          chain_id=chain["chain_id"], requested_model="first", requested_effort="high",
                          invocation=INVOCATION)
    assert attempt["state"] == "RESERVED"


@pytest.mark.parametrize("method", ["register", "draft"])
@pytest.mark.parametrize("foreign", ["leader-object", "other-attempt"])
def test_git_oracle_rejects_foreign_ref_with_actionable_details(git_delivery, method, foreign):
    p = git_delivery
    _author(p)
    if foreign == "leader-object":
        ref = p.object("Leader-authored text is not independent Test output.")
    else:
        p.produce("other", {"other.md": "Another attempt's output.\n"})
        ref = p.outputs("other")[0]["ref"]
    with pytest.raises(DeliveryError) as caught:
        p.freeze(method, content_ref=ref)
    assert caught.value.code == "ORACLE_NOT_READY"
    details = caught.value.details
    assert details["author_attempt_id"] == p.get("oracle")["current_attempt_id"]
    assert details["provided_content_ref"] == ref
    available = details["available_output_refs"]
    assert available and ref not in available
    assert p.outputs("oracle")[0]["ref"] in available
    assert details["recoverable_action"].strip()
    assert not p.get("impl").get("oracle_ref")


@pytest.mark.parametrize("method", ["register", "draft"])
def test_oracle_stale_revision_reports_task_input_revision(git_delivery, method):
    p = git_delivery
    _author(p)
    assert p.get("oracle")["task_revision"] == 2
    with pytest.raises(DeliveryError) as caught:
        p.freeze(method, expected_revision=1)
    assert caught.value.code == "STATE_CONFLICT"
    details = caught.value.details
    assert details["revision_field"] == "task_revision"
    assert details["expected_revision"] == 1
    assert details["actual_revision"] == 2
    assert details["recoverable_action"].strip()


@pytest.mark.parametrize("method", ["register", "draft"])
def test_oracle_boolean_revision_is_not_integer_one(git_delivery, method):
    p = git_delivery
    _author(p)
    # impl is still at revision 1: equality with True must never authorize it.
    assert p.get("impl")["task_revision"] == 1
    with pytest.raises(DeliveryError) as caught:
        p.freeze(method, task_id="impl", expected_revision=True)
    assert caught.value.code in {"INPUT_INVALID", "STATE_CONFLICT"}
    assert not p.get("impl").get("oracle_ref")


@pytest.mark.parametrize("receipt", [True, False], ids=["git-receipt", "plain-text"])
def test_fetch_oracle_propagates_readable_document(monkeypatch, receipt):
    text = "# Independent Oracle\nUnicode and whitespace must preserve word boundaries.\n"
    patch = "diff --git a/oracle.md b/oracle.md\n--- /dev/null\n+++ b/oracle.md\n@@ -0,0 +1,2 @@\n" + "".join("+" + line for line in text.splitlines(True))
    ref, patch_ref = "a" * 64, "b" * 64
    objects = {ref: json.dumps({"kind": "git_commit", "objects": [{"kind": "patch", "ref": patch_ref}]})
               if receipt else text, patch_ref: patch}
    calls = []

    def fetch(command, payload):
        assert command == "object.get" and payload["scope_id"] == "project"
        calls.append(payload["object_ref"])
        return {"content": objects[payload["object_ref"]]}

    monkeypatch.setattr(cli_harnesses, "_ipc_request", fetch)
    result = cli_harnesses._fetch_oracle({"project_id": "project", "inputs": {"oracle_object_ref": ref}})
    if receipt:
        assert "Unicode and whitespace must preserve word boundaries." in result
        assert calls == [ref, patch_ref]
    else:
        assert result == text
        assert calls == [ref]


@pytest.fixture
def contracts(tmp_path):
    f = ControllerFixture(tmp_path)
    try:
        yield f
    finally:
        f.controller.close()


def _contract(f, command):
    return f.controller.execute("command.contract", {"command": command}, f.operator)


def test_verification_contract_advertises_interpreter(contracts):
    contract = _contract(contracts, "verification.local")
    assert "python_executable" in contract["optional_fields"]
    assert contract["fields"]["python_executable"]["type"] == "string"


@pytest.mark.parametrize("invalid", ["empty", "whitespace", "nul", "directory", "missing", "non-executable"])
def test_verification_rejects_invalid_interpreter(local_project, tmp_path, invalid):
    p = local_project()
    blocked = tmp_path / "not-executable"
    blocked.write_text("#!/bin/sh\nexit 0\n")
    blocked.chmod(0o600)
    values = {"empty": "", "whitespace": " \t", "nul": "python\0bad", "directory": str(tmp_path),
              "missing": str(tmp_path / "missing-python"), "non-executable": str(blocked)}
    with pytest.raises(DeliveryError) as caught:
        p.verify(python_executable=values[invalid])
    assert caught.value.code == "INPUT_INVALID"
    assert "/python_executable" not in caught.value.details.get("unknown_fields", [])
    assert p.store.find("textproc", "local_verification") == []
    assert p.get("impl")["state"] == "OUTPUT_READY"


def test_missing_pytest_is_recoverable_without_poisoning_receipts(local_project, tmp_path):
    p = local_project()
    shim = tmp_path / "isolated-python"
    log = tmp_path / "interpreter-calls.jsonl"
    shim.write_text(f"#!{sys.executable}\nimport json, sys\n"
                    f"with open({str(log)!r}, 'a') as stream: stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                    "print('No module named pytest', file=sys.stderr)\nsys.exit(1)\n")
    shim.chmod(0o700)
    with pytest.raises(DeliveryError) as caught:
        p.verify(python_executable=str(shim))
    assert caught.value.code == "TEST_RUNNER_UNAVAILABLE"
    assert caught.value.details["python_executable"] == str(shim)
    action = caught.value.details["recoverable_action"]
    assert "pytest" in action and "python_executable" in action
    assert ["-m", "pytest", "--version"] in [json.loads(line) for line in log.read_text().splitlines()]
    assert p.store.find("textproc", "local_verification") == []
    result = p.verify(python_executable=sys.executable)["result"]
    assert result["status"] == "PASSED" and result["delivery_outcome"] == "completed_local"
    assert result["command"][0] == sys.executable
    assert len(p.store.find("textproc", "local_verification")) == 1


def test_real_git_bug_gate_failure_retry_and_fixed_commit_keep_distinct_receipts(git_delivery):
    p = git_delivery
    _author(p)
    p.freeze()
    p.produce("test", {"tests/test_textproc.py": SUITE})
    buggy = IMPLEMENTATION.replace("return len(value.split())", "return 999")
    bad_sha, bad_attempt = p.produce("impl", {"textproc/__init__.py": buggy})
    failed = p.verify()
    assert failed["status"] == "FAILED"
    assert failed["failure_class"] == "VERIFICATION_TESTS_FAILED"
    assert failed["delivery_outcome"] == "evidence_incomplete"
    assert {name.rsplit("::", 1)[-1] for name in failed["failed_cases"]} == {
        "test_count_empty", "test_count_spaces", "test_count_unicode", "test_count_punctuation"}
    assert p.get("impl")["state"] == "OUTPUT_READY"
    version = subprocess.run([sys.executable, "-m", "pytest", "--version"],
                             capture_output=True, text=True, check=True).stdout.strip().split()[-1]
    assert failed["tool_versions"]["pytest"] == version
    assert failed["command"][:4] == [sys.executable, "-m", "pytest", "-q"]
    record = p.get("impl")
    retried = p.write("task.retry", task_id="impl", expected_revision=record["revision"],
                      reason="Fix word_count after independent local verification failure")
    assert retried["state"] == "READY"
    fixed_sha, fixed_attempt = p.produce("impl", {"textproc/__init__.py": IMPLEMENTATION})
    assert fixed_sha != bad_sha and fixed_attempt["attempt_id"] != bad_attempt["attempt_id"]
    passed = p.verify()
    assert passed["status"] == "PASSED" and passed["delivery_outcome"] == "completed_local"
    assert passed["failed_cases"] == []
    assert p.get("impl")["state"] == "DONE"
    assert passed["verification_id"] != failed["verification_id"]
    rows = {row["verification_id"]: row for row in p.receipts()}
    assert set(rows) == {failed["verification_id"], passed["verification_id"]}
    for receipt, sha, status in [(failed, bad_sha, "FAILED"), (passed, fixed_sha, "PASSED")]:
        stored = rows[receipt["verification_id"]]
        assert stored["status"] == status and stored["develop_commit"] == sha
        assert stored["evidence_ref"] == receipt["evidence_ref"]


# Literal field expectations are derived from the operational handlers' public
# inputs. Optional lists may be empty where the command accepts only scope_id.
CAS = {"scope_id", "request_id", "expected_revision"}
ATTEMPT = CAS | {"attempt_id"}
OPERATIONS = [
    ("subagent.status", {"scope_id"}, {"attempt_id", "task_id"}, "project", None),
    ("subagent.cancel", ATTEMPT, {"run_id"}, "project", "revision"),
    ("subagent.confirm_exit", ATTEMPT | {"evidence_ref"}, {"exit_code", "failure_class", "not_started", "receipt_missing"}, "project", "revision"),
    ("subagent.reconcile_suspect", ATTEMPT | {"resolution", "isolation_attestation", "evidence_ref"}, set(), "project", "revision"),
    ("subagent.next_fallback", ATTEMPT, {"run_id"}, "project", "revision"),
    ("subagent.waiting", ATTEMPT | {"reason", "request_ref", "unblock_condition"}, set(), "project", "revision"),
    ("subagent.resume", ATTEMPT | {"wait_request_ref", "handle", "host_event_ref"}, set(), "project", "revision"),
    ("events.read", {"scope_id"}, {"session_id", "cursor", "limit"}, "any", None),
    ("events.ack", CAS | {"session_id", "cursor"}, {"consumed"}, "project", "revision"),
    ("resources.candidates", {"scope_id", "role", "config_groups"}, {"constraints", "task_id"}, "any", None),
    ("resources.reload", {"scope_id"}, set(), "authority", None),
    ("resources.inspect_schema", {"scope_id"}, {"source"}, "authority", None),
    ("resources.validate", {"scope_id"}, {"source"}, "authority", None),
    ("resources.migrate_plan", {"scope_id"}, {"source", "to"}, "authority", None),
    ("session.status", {"scope_id", "session_id"}, set(), "project", None),
]


@pytest.mark.parametrize("command,required,optional,scope,revision", OPERATIONS,
                         ids=[row[0] for row in OPERATIONS])
def test_operational_contracts_describe_real_inputs(contracts, command, required, optional, scope, revision):
    contract = _contract(contracts, command)
    declared = set(contract["required_fields"]) | set(contract["optional_fields"])
    assert required <= set(contract["required_fields"])
    # confirm_exit's exit_code may be required for the normal exit contract;
    # receipt_missing is its explicitly supported conditional alternative.
    assert optional <= declared
    assert optional - {"exit_code"} <= set(contract["optional_fields"])
    assert not set(contract["required_fields"]) & set(contract["optional_fields"])
    assert contract["scope_kind"] == scope
    assert contract["revision_field"] == revision
    example = contract["example_payload"]
    assert isinstance(example, dict) and set(contract["required_fields"]) <= example.keys()
    assert example.keys() <= declared
    if scope == "authority":
        assert example["scope_id"] == "authority"
    else:
        assert example["scope_id"]
    types = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
             "array": list, "object": dict}
    assert declared == contract["fields"].keys()
    for name, value in example.items():
        expected = contract["fields"][name]["type"]
        assert isinstance(value, types[expected]), (name, value, expected)
        if expected in {"integer", "number"}:
            assert not isinstance(value, bool)
        if expected == "string":
            assert value.strip()


def test_subagent_status_contract_example_reaches_real_attempt(contracts):
    f = contracts
    f.ready_project("status-example")
    f.observe_native()
    chain = f.plan_chain("status-example", f.candidates("status-example"))
    attempt = f.reserve("status-example", chain)
    contract = _contract(f, "subagent.status")
    assert {"scope_id"} <= set(contract["required_fields"])
    assert {"attempt_id", "task_id"} <= set(contract["optional_fields"])
    payload = {**contract["example_payload"], "scope_id": "status-example",
               "attempt_id": attempt["attempt_id"]}
    result = f.controller.execute("subagent.status", payload, f.operator)
    assert result["attempt_id"] == attempt["attempt_id"]
    assert result["state"] == "RESERVED"


def test_selected_interpreter_runs_both_pytest_probe_and_acceptance(local_project, tmp_path):
    p = local_project()
    shim, log = tmp_path / "selected-python", tmp_path / "selected-calls.jsonl"
    shim.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                    f"with open({str(log)!r}, 'a') as stream: stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                    f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n")
    shim.chmod(0o700)
    result = p.verify(python_executable=str(shim))["result"]
    assert result["status"] == "PASSED"
    assert result["command"][:4] == [str(shim), "-m", "pytest", "-q"]
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert ["-m", "pytest", "--version"] in calls
    assert any(args[:3] == ["-m", "pytest", "-q"] for args in calls)
    observed = subprocess.run([str(shim), "-m", "pytest", "--version"],
                              check=True, capture_output=True, text=True).stdout.strip().split()[-1]
    assert result["tool_versions"]["pytest"] == observed
