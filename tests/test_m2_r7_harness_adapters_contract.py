"""Independent COCO-BETA-R7 contract, authored against 5950629.

EXPECTED_RED until M2 adapters exist. Synthetic tools replace external paid
harnesses only; dispatch, IPC, object storage, Runner and Git remain real.
Session validation is syntax-only; no pytest execution is claimed.
"""

from itertools import count
import json
from pathlib import Path
import socket
import sys
import time

import pytest

from controller.core import Caller
from controller.errors import DeliveryError
from test_controller_contract import task
from test_execution_contract import ExecutionProject, checkout, git, start_arguments
from test_m1_r1_home_and_launch_recovery_contract import InProcessDelivery, _resources
from test_transport_contract import local_delivery


ORACLE_TEXT = "R7 reviewed oracle: artifact.txt must contain the amber otter receipt."
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"}


def _executable(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(0o700)
    return path


def _probe_binary(tmp_path, name, version):
    log = tmp_path / (name + "-probe-arguments.jsonl")
    binary = _executable(tmp_path, name, f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
with Path({str(log)!r}).open('a') as stream:
    stream.write(json.dumps(args) + '\\n')
if args == ['--version']:
    print({(name + '-cli ' + version)!r})
elif args in (['--help'], ['exec', '--help']):
    print('exec --json --sandbox -C -m --profile headless --add-dir')
else:
    raise SystemExit('Probe attempted an inference invocation: ' + repr(args))
""")
    return binary, log


@pytest.fixture
def probe_service(tmp_path):
    home = tmp_path / "probe-home"
    home.mkdir(mode=0o700)
    service = InProcessDelivery(home, tmp_path, _resources(tmp_path / "probe-resources.json"))
    try:
        yield service
    finally:
        service.close()


@pytest.fixture
def no_network(monkeypatch):
    """Observe network attempts in the probe process, including swallowed errors."""
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("harness.probe attempted network access")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    yield calls
    assert calls == [], calls


@pytest.mark.parametrize(
    ("harness", "version", "adapter", "status", "missing", "destinations"),
    [
        ("codex", "0.174.0", "codex_exec", "verified", [], ["local", "pr", "release"]),
        ("dsh", "0.2.2-rc.5", "dsh_headless", "verified", [], ["local", "pr", "release"]),
        ("dsh", "0.3.0", "dsh_headless", "unverified_version",
         ["verified_terminal_event_schema"], ["local"]),
    ],
)
def test_harness_probe_version_capabilities_are_local_and_bounded(
    probe_service, no_network, tmp_path, harness, version, adapter, status, missing, destinations,
):
    binary, log = _probe_binary(tmp_path, harness, version)
    started = time.monotonic()
    result = probe_service.cli("harness.probe", scope_id="authority", harness=harness,
                               binary=str(binary), family=harness)
    assert time.monotonic() - started < 3
    assert result["found"] is True
    assert result["version"] == version
    assert result["adapter"] == adapter
    assert result["version_status"] == status
    assert result["missing_receipts"] == missing
    assert result["allowed_deliver_to"] == destinations
    assert result["observed_capabilities"]
    assert result["harness"] == harness and result["family"] == harness
    assert Path(result["binary_path"]).resolve() == binary.resolve()
    invocations = [json.loads(line) for line in log.read_text().splitlines()]
    assert ["--version"] in invocations
    assert any("--help" in args for args in invocations)
    assert all(args in (["--version"], ["--help"], ["exec", "--help"]) for args in invocations)
    assert no_network == []


def test_harness_probe_missing_binary_has_no_delivery_authority(probe_service, no_network, tmp_path):
    result = probe_service.cli("harness.probe", scope_id="authority", harness="codex",
                               binary=str(tmp_path / "absent-codex"), family="codex")
    assert result["found"] is False
    assert result["version_status"] == "missing"
    assert result["allowed_deliver_to"] == []


def test_harness_probe_stdio_file_is_verified(probe_service, no_network):
    result = probe_service.cli("harness.probe", scope_id="authority", harness="stdio_file")
    assert result["adapter"] == "stdio_file"
    assert result["version_status"] == "verified"


@pytest.mark.parametrize("role", ["leader", "test", "develop", "integrate"])
def test_harness_probe_requires_operator(probe_service, role):
    with pytest.raises(DeliveryError) as rejected:
        probe_service.daemon.core.execute(
            "harness.probe", {"scope_id": "authority", "harness": "stdio_file"},
            Caller("r7-nonoperator", role, "authority"),
        )
    assert rejected.value.code == "PERMISSION_REQUIRED"


def test_command_contract_exposes_harness_probe(probe_service):
    contract = probe_service.cli("command.contract", scope_id="authority", command="harness.probe")
    assert contract["command"] == "harness.probe"
    assert {"scope_id", "harness"} <= set(contract["required_fields"])
    assert {"binary", "family"} <= set(contract["optional_fields"])


class OracleProject(ExecutionProject):
    """Two independent tasks; retain the existing execution fixture operations."""

    def __init__(self, daemon, workspace):
        self.daemon, self.requests = daemon, count(1)
        self.write("project.register", expected_absent=True, repository_id="r7-repo",
                   name="R7 Oracle fixture", target_branch="main", workspace=str(workspace), policy={})
        self.write("baseline.confirm", expected_revision=0, baseline={"requirements": ["R7"]},
                   raw_message="Approve the R7 fixture.", actor_id="fixture-user")
        baseline = self.read("project.status")["project"]["baseline_ref"]
        self.write("plan.commit", expected_revision=0, baseline_ref=baseline, tasks=[
            task("author"), task("work", owned_paths=["artifact.txt"]) | {"kind": "change"},
        ])
        self.write("run.start", expected_revision=0)
        daemon.cli("resources.observe", scope_id="authority", request_id="r7-host",
                   observation={"signal": "HOST_EXPOSED", "source": "fixture", "harness": "fixture"})


def _run(project, invocation, *, task_id="work"):
    record = project.read("task.get", task_id=task_id)
    revision = record["task_revision"]
    candidates = project.read("resources.candidates", role=record["role"], config_groups=["g"])
    chain = project.write("subagent.plan_chain", task_id=task_id, expected_revision=revision,
                          config_groups=["g"], ordered_option_ids=[candidates["candidates"][0]["option_id"]],
                          selection_reason="Execute the R7 contract through the real Runner.")
    assert "argv" not in invocation, "The caller must not supply a wrapper"
    held = project.write("subagent.reserve", task_id=task_id, expected_revision=revision,
                         chain_id=chain["chain_id"], invocation=invocation,
                         requested_model="fixture", requested_effort="high")
    project.write("subagent.start", **start_arguments(held))
    return project.wait_for_attempt(held["attempt_id"], TERMINAL)


def _stdio(command):
    return {"mode": "cli", "adapter": "stdio_file", "command": command, "harness_family": "stdio"}


def _outputs(project, task_id="work"):
    record = project.read("task.get", task_id=task_id)
    manifest = project.read("object.get", object_ref=record["output_manifest_ref"])
    return json.loads(manifest["content"])["outputs"]


def _bind_reviewed_oracle(project):
    # The Oracle author also executes as a real child; no forged successful attempt.
    author = _run(project, _stdio([sys.executable, "-c", f"print({ORACLE_TEXT!r})"]), task_id="author")
    assert author["state"] == "SUCCEEDED", author
    assert author["terminal_confirmed"] is True
    [output] = _outputs(project, "author")
    assert output["kind"] == "object"
    assert project.read("object.get", object_ref=output["ref"])["content"].strip() == ORACLE_TEXT
    review = project.write("object.put", content="Reviewed the R7 artifact expectation.")["object_ref"]
    revision = project.read("task.get", task_id="work")["task_revision"]
    project.write("oracle.register", task_id="work", expected_revision=revision,
                  author_attempt_id=author["attempt_id"], content_ref=output["ref"],
                  review_ref=review, oracle_id="r7-reviewed-oracle")
    return output["ref"]


def _codex(tmp_path, *, change=True, completed=True, oracle=False, fault=None):
    body = f"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ['--version']:
    print('codex-cli 0.174.0')
    raise SystemExit(0)
if args in (['--help'], ['exec', '--help']):
    print('exec --json --sandbox -C -m')
    raise SystemExit(0)
assert args and args[0] == 'exec', args
assert '--json' in args, args
assert 'COCO_TOKEN' not in os.environ, 'Worker received the controller credential'
if '-C' in args:
    os.chdir(args[args.index('-C') + 1])
if {oracle!r}:
    prompt = '\\n'.join(args[1:])
    if {ORACLE_TEXT!r} not in prompt:
        prompt += sys.stdin.read()
    assert {ORACLE_TEXT!r} in prompt, 'Reviewed Oracle content absent from prompt'
print(json.dumps({{'type': 'thread.started', 'thread_id': 't-1'}}), flush=True)
"""
    if fault is not None:
        code, message = fault
        body += f"print(json.dumps({{'type': 'turn.failed', 'error': {{'code': {code!r}, 'message': {message!r}}}}}), flush=True)\nraise SystemExit(1)\n"
    else:
        if change:
            body += "Path('artifact.txt').write_text('amber otter receipt\\n', encoding='utf-8')\n"
        if completed:
            body += "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 20}}), flush=True)\n"
    return {"mode": "cli", "adapter": "codex_exec", "binary": str(_executable(tmp_path, "codex", body)),
            "harness_family": "codex"}


@pytest.mark.parametrize("with_oracle", [False, True], ids=["plain", "reviewed-oracle"])
def test_codex_exec_real_runner_proxy_commits_owned_changes(local_delivery, checkout, tmp_path, with_oracle):
    repo, base = checkout
    project = OracleProject(local_delivery, repo) if with_oracle else ExecutionProject(local_delivery, repo, kind="change")
    prepared = project.prepare(base)
    oracle_ref = _bind_reviewed_oracle(project) if with_oracle else None
    ended = _run(project, _codex(tmp_path, oracle=with_oracle))
    assert ended["state"] == "SUCCEEDED", ended
    assert ended["terminal_confirmed"] is True
    assert ended["exit_code"] == 0
    record = project.read("task.get", task_id="work")
    assert record["state"] == "OUTPUT_READY"
    workspace = Path(prepared["workspace"])
    head = git(workspace, "rev-parse", "HEAD")
    assert head != base
    assert record["verified_git_commits"] == [head]
    assert git(workspace, "rev-parse", "HEAD^") == base
    assert git(workspace, "status", "--porcelain") == ""
    assert git(workspace, "show", "HEAD:artifact.txt") == "amber otter receipt"
    assert git(workspace, "diff-tree", "--no-commit-id", "--name-only", "-r", head) == "artifact.txt"
    message = git(workspace, "show", "-s", "--format=%B", head)
    assert "CoCo-Commit-Mode: runner_commit" in message
    assert f"CoCo-Attempt-Id: {ended['attempt_id']}" in message
    [output] = [item for item in _outputs(project) if item.get("source_kind") == "git_commit"]
    receipt = json.loads(project.read("object.get", object_ref=output["ref"])["content"])
    assert receipt["commit_mode"] == "runner_commit"
    assert receipt["producer_attempt_id"] == ended["attempt_id"]
    assert git(repo, "rev-parse", "HEAD") == base
    assert git(repo, "status", "--porcelain") == ""
    if with_oracle:
        context = json.loads(project.read("object.get", object_ref=ended["context_ref"])["content"])
        assert context["inputs"]["oracle_object_ref"] == oracle_ref


@pytest.mark.parametrize("check_secret", [False, True], ids=["uppercase-stdin", "secret-isolation"])
def test_stdio_file_real_runner_stores_stdout_object(local_delivery, check_secret):
    project = ExecutionProject(local_delivery, local_delivery.workspace)
    program = "import sys; print(sys.stdin.read().upper())"
    if check_secret:
        program = "import os; assert 'COCO_TOKEN' not in os.environ; " + program
    ended = _run(project, _stdio([sys.executable, "-c", program]))
    assert ended["state"] == "SUCCEEDED", ended
    assert ended["terminal_confirmed"] is True
    assert ended["exit_code"] == 0
    assert project.read("task.get", task_id="work")["state"] == "OUTPUT_READY"
    [output] = _outputs(project)
    assert output["kind"] == "object"
    content = project.read("object.get", object_ref=output["ref"])["content"]
    assert content.strip()
    assert content == content.upper()
    assert "INSPECT THE FIXTURE." in content


@pytest.mark.parametrize(("fault", "failure"), [
    (("AUTH", "Authentication failed: login required (401 Unauthorized)"), "RESOURCE_AUTH"),
    (("RATE_LIMIT", "Rate limit exceeded (429 Too Many Requests)"), "RESOURCE_TRANSIENT"),
    (("APPROVAL_REQUIRED", "Permission denied: approval required in headless mode"), "PERMISSION_BLOCKED"),
])
def test_codex_headless_blocks_are_classified(local_delivery, tmp_path, fault, failure):
    project = ExecutionProject(local_delivery, local_delivery.workspace)
    ended = _run(project, _codex(tmp_path, fault=fault))
    assert ended["state"] == "FAILED", ended
    assert ended["terminal_confirmed"] is True
    assert ended["failure_class"] == failure
    assert ended["exit_code"] != 0
    assert project.read("task.get", task_id="work")["state"] != "OUTPUT_READY"


@pytest.mark.parametrize(("change", "completed"), [(True, False), (False, True)],
                         ids=["changed-file-without-terminal-event", "terminal-event-without-output"])
def test_codex_exit_zero_requires_terminal_event_and_output(local_delivery, checkout, tmp_path, change, completed):
    repo, base = checkout
    project = ExecutionProject(local_delivery, repo, kind="change")
    project.prepare(base)
    ended = _run(project, _codex(tmp_path, change=change, completed=completed))
    assert ended["state"] == "FAILED", ended
    assert ended["terminal_confirmed"] is True
    assert ended["failure_class"] in {"RESULT_INVALID", "EXECUTION_FAILED"}
    record = project.read("task.get", task_id="work")
    assert record["state"] == "BLOCKED"
    assert not record.get("verified_git_commits")
    assert not record.get("output_manifest_ref")


def test_stdio_file_exit_zero_with_empty_stdout_fails_closed(local_delivery):
    project = ExecutionProject(local_delivery, local_delivery.workspace)
    ended = _run(project, _stdio([sys.executable, "-c", "pass"]))
    assert ended["state"] == "FAILED", ended
    assert ended["terminal_confirmed"] is True
    assert ended["failure_class"] in {"RESULT_INVALID", "EXECUTION_FAILED"}
    record = project.read("task.get", task_id="work")
    assert record["state"] == "BLOCKED"
    assert not record.get("output_manifest_ref")
