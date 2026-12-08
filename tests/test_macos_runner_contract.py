"""FR-016 process lifetime checks for the native macOS Runner."""

from contextlib import contextmanager
import json
import os
import plistlib
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import uuid

import pytest

from test_execution_contract import ExecutionProject, start_arguments
from test_controller_contract import task
from test_transport_contract import LocalDelivery


pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS native process-group behavior")


REJECT_OLD_IDENTITY_ACCESS = """
import json, sys
from pathlib import Path
from controller import macos_runner

folder = Path(sys.argv.pop(1))
intent = json.loads((folder / "macos-launch.json").read_text())
scope = json.loads((folder / "macos-scope.json").read_text())
coalitions = {intent["launcher_coalition_id"], scope["resource_coalition_id"]}
pids = {scope["wrapper_pid"]}
target = intent["target"]

def forbidden(name):
    raise AssertionError("recovery accessed a previous-boot kernel or launchd identity: " + name)

counts = macos_runner._counts
def guarded_counts(coalition):
    if coalition in coalitions:
        forbidden("coalition")
    return counts(coalition)
macos_runner._counts = guarded_counts

resource_coalition = macos_runner._resource_coalition
def guarded_resource_coalition(pid):
    if pid in pids:
        forbidden("pid")
    return resource_coalition(pid)
macos_runner._resource_coalition = guarded_resource_coalition

launchctl = macos_runner._launchctl
def guarded_launchctl(*args, **options):
    if target in args:
        forbidden("launch label")
    return launchctl(*args, **options)
macos_runner._launchctl = guarded_launchctl

from controller.daemon import main
main()
"""


@pytest.fixture(scope="session")
def packaged_runtime(tmp_path_factory):
    import fcntl

    project_root = Path(__file__).resolve().parents[1]
    if os.environ.get("PYTEST_XDIST_WORKER"):
        shared_parent = tmp_path_factory.getbasetemp().parent
        runtime = shared_parent / "coco-macos-wheel-shared"
        lock_path = shared_parent / "coco-macos-wheel-shared.lock"
    else:
        runtime = tmp_path_factory.mktemp("coco-macos-wheel")
        lock_path = runtime / ".build.lock"
    runtime.mkdir(parents=True, exist_ok=True)
    ready_file = runtime / "ready.json"
    with lock_path.open("a+") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            if ready_file.is_file():
                cached = json.loads(ready_file.read_text(encoding="utf-8"))
                child_env = os.environ.copy()
                child_env["PYTHONPATH"] = cached["pythonpath"]
                return {"python": Path(cached["python"]), "env": child_env}
            wheelhouse = runtime / "wheelhouse"
            wheelhouse.mkdir(exist_ok=True)
            base_python = Path(sys.base_prefix) / "bin" / f"python{sys.version_info.major}.{sys.version_info.minor}"
            pip_python = next((candidate for candidate in (Path(sys.executable), base_python)
                               if subprocess.run([str(candidate), "-m", "pip", "--version"],
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                 check=False).returncode == 0), None)
            assert pip_python is not None, "An installed Python pip is required to build the packaged daemon fixture"
            src_dir = runtime / "src"
            if src_dir.exists():
                shutil.rmtree(src_dir)
            src_dir.mkdir()
            for name in ("pyproject.toml", "README.md", "mcp_facade.py"):
                shutil.copy2(project_root / name, src_dir / name)
            for name in ("controller", "cli", "adapters", "skills"):
                shutil.copytree(
                    project_root / name,
                    src_dir / name,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
            subprocess.run([str(pip_python), "-m", "pip", "wheel", "--no-deps", "--wheel-dir",
                            str(wheelhouse), str(src_dir)], cwd=src_dir, check=True)
            wheel, = wheelhouse.glob("*.whl")
            environment = runtime / "venv"
            subprocess.run([str(pip_python), "-m", "venv", str(environment)], check=True)
            python = environment / "bin" / "python"
            subprocess.run([str(python), "-m", "pip", "install", "--no-deps", str(wheel)], check=True)
            package_site = subprocess.run([str(python), "-c",
                                           "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                                          capture_output=True, text=True, check=True).stdout.strip()
            dependency_site = subprocess.run([sys.executable, "-c",
                                              "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                                             capture_output=True, text=True, check=True).stdout.strip()
            pythonpath = os.pathsep.join((package_site, dependency_site))
            child_env = os.environ.copy()
            child_env["PYTHONPATH"] = pythonpath
            packaged_module = subprocess.run(
                [str(python), "-c", "import controller.daemon; print(controller.daemon.__file__)"],
                cwd=runtime, env=child_env, capture_output=True, text=True, check=True,
            ).stdout.strip()
            assert Path(packaged_module).is_relative_to(Path(package_site)), packaged_module
            tmp_ready = runtime / f".ready.{os.getpid()}.json"
            tmp_ready.write_text(json.dumps({"python": str(python), "pythonpath": pythonpath}), encoding="utf-8")
            tmp_ready.replace(ready_file)
            return {"python": python, "env": child_env}
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


class PackagedLocalDelivery(LocalDelivery):
    def __init__(self, home, workspace, resources, runtime):
        super().__init__(home, workspace, resources)
        self.runner_python = runtime["python"]
        self.runner_env = runtime["env"]

    def start(self):
        with self.log.open("ab") as log:
            self.daemon = subprocess.Popen(
                [str(self.runner_python), "-m", "controller.daemon", "--home", str(self.home),
                 "--resources", str(self.resources)],
                cwd=self.home.parent, env=self.runner_env,
                stdout=subprocess.DEVNULL, stderr=log,
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.daemon.poll() is None:
            if self.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
                return
            time.sleep(0.025)
        pytest.fail(f"packaged daemon did not become reachable: {self.log.read_text()}")

    def cli_process(self, command, payload):
        env = self.runner_env.copy()
        env.pop("COCO_TOKEN", None)
        return subprocess.run(
            [str(self.runner_python.with_name("deliveryctl")), "--home", str(self.home),
             command, "--payload", json.dumps(payload)],
            capture_output=True, text=True, timeout=5, check=False, env=env,
        )


@pytest.fixture
def local_delivery(tmp_path, packaged_runtime):
    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({
        "g": {"maxConcurrent": 1,
              "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}},
        "g-beta": {"maxConcurrent": 1,
                    "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}},
    }), encoding="utf-8")
    with TemporaryDirectory(prefix="cc-macos-") as directory:
        daemon = PackagedLocalDelivery(Path(directory), tmp_path, resources, packaged_runtime)
        daemon.start()
        try:
            yield daemon
        finally:
            (tmp_path / "release-worker").touch()
            daemon.close()


def restart_packaged_daemon(daemon, script=None, *arguments):
    entry = ["-m", "controller.daemon"] if script is None else ["-c", script, *arguments]
    with daemon.log.open("ab") as log:
        daemon.daemon = subprocess.Popen(
            [str(daemon.runner_python), *entry, "--home", str(daemon.home),
             "--resources", str(daemon.resources)],
            cwd=daemon.home.parent, env=daemon.runner_env,
            stdout=subprocess.DEVNULL, stderr=log,
        )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and daemon.daemon.poll() is None:
        if daemon.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
            return
        time.sleep(0.025)
    pytest.fail(f"packaged daemon did not restart: {daemon.log.read_text()}")


def cleanup_launchd_attempt(daemon, attempt_id):
    folder = daemon.home / "spool" / attempt_id
    intent_path = folder / "macos-launch.json"
    if not intent_path.exists():
        return
    intent = json.loads(intent_path.read_text(encoding="utf-8"))
    assert intent["attempt_id"] == attempt_id
    assert intent["label"] == "org.coco.runner." + attempt_id
    assert intent["target"] == f"gui/{os.geteuid()}/{intent['label']}"
    printed = subprocess.run(["/bin/launchctl", "print", intent["target"]],
                             capture_output=True, text=True, check=False)
    if printed.returncode == 0:
        removed = subprocess.run(["/bin/launchctl", "bootout", intent["target"]],
                                 capture_output=True, text=True, check=False)
        assert removed.returncode == 0, removed.stderr


def prepare_beta_project(daemon, workspace):
    daemon.cli("project.register", scope_id="beta", request_id="register-beta", expected_absent=True,
               name="second fixture project", repository_id="fixture-repo-beta", target_branch="main",
               workspace=str(workspace), policy={})
    daemon.cli("baseline.confirm", scope_id="beta", request_id="baseline-beta",
               expected_revision=0, baseline={"requirements": ["second project fixture"]},
               raw_message="Approve second fixture project.", actor_id="fixture-user")
    project = daemon.cli("project.status", scope_id="beta")["project"]
    daemon.cli("plan.commit", scope_id="beta", request_id="plan-beta", expected_revision=0,
               baseline_ref=project["baseline_ref"], tasks=[task("work")])
    daemon.cli("run.start", scope_id="beta", request_id="run-beta", expected_revision=0)


def reserve_beta_attempt(daemon, invocation):
    candidates = daemon.cli("resources.candidates", scope_id="beta", role="test", config_groups=["g-beta"])
    chain = daemon.cli("subagent.plan_chain", scope_id="beta", request_id="chain-beta", task_id="work",
                       expected_revision=1, config_groups=["g-beta"],
                       ordered_option_ids=[candidates["candidates"][0]["option_id"]],
                       selection_reason="Keep the second project on its own group.")["result"]
    return daemon.cli("subagent.reserve", scope_id="beta", request_id="reserve-beta", task_id="work",
                      expected_revision=1, chain_id=chain["chain_id"], invocation=invocation,
                      requested_model="fixture", requested_effort="high")["result"]


def process_identity(pid):
    started = subprocess.run(
        ["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True, check=False,
    ).stdout.strip()
    command = subprocess.run(
        ["ps", "-ww", "-p", str(pid), "-o", "args="], capture_output=True, text=True, check=False,
    ).stdout.strip()
    return (started, command) if started and command else None


def owned_process_matches(pid, token, started):
    current = process_identity(pid)
    return current is not None and current[0] == started and token in current[1]


def wait_for_file(path, timeout=5):
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"Timed out waiting for {path.name}"
        time.sleep(0.02)
    return path.read_text(encoding="utf-8")


def stop_owned_process(pid, token, started):
    if not owned_process_matches(pid, token, started):
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline and owned_process_matches(pid, token, started):
        time.sleep(0.02)
    if owned_process_matches(pid, token, started):
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and owned_process_matches(pid, token, started):
            time.sleep(0.02)
    assert not owned_process_matches(pid, token, started), "Owned fixture process survived cleanup"


DETACHED_WORKER = """
import json, os, signal, subprocess, sys, time
from pathlib import Path

role, token, folder, result_ref = sys.argv[1:]
folder = Path(folder)

def record(name, **data):
    temporary = folder / (name + '.tmp')
    temporary.write_text(json.dumps(data), encoding='utf-8')
    temporary.replace(folder / name)

def launch_arguments(role):
    return [sys.executable, __file__, role, token, str(folder), result_ref]

if role == 'middle':
    if os.fork():
        os._exit(0)
    os.execv(sys.executable, launch_arguments('leaf'))
elif role == 'leaf':
    term_seen = False
    def observe_term(signum, frame):
        global term_seen
        term_seen = True
    signal.signal(signal.SIGTERM, observe_term)
    record('leaf.json', pid=os.getpid(), sid=os.getsid(0))
    while not (folder / 'release-leaf').exists():
        with (folder / 'writes').open('a', encoding='utf-8') as stream:
            stream.write('writing after TERM\\n' if term_seen else 'writing\\n')
        if term_seen:
            (folder / 'term-observed').touch()
        time.sleep(0.02)
else:
    started = time.monotonic()
    with (folder / 'worker-starts').open('a', encoding='utf-8') as stream:
        stream.write('started\\n')
    middle = subprocess.Popen(launch_arguments('middle'), stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    assert middle.wait(timeout=5) == 0
    record('parent.json', pid=os.getpid(), middle=middle.pid, started=started)
    while not (folder / 'release-parent').exists():
        time.sleep(0.02)
    result = json.loads(Path(os.environ['COCO_CONTEXT_PATH']).read_text(encoding='utf-8'))
    result.update(schema_version=1, outcome='OUTPUT_READY', outputs=[{'kind':'object', 'ref':result_ref}])
    Path(os.environ['COCO_RESULT_PATH']).write_text(json.dumps(result), encoding='utf-8')
"""


@contextmanager
def detached_attempt(daemon, folder, *, wall_seconds=None, allow_retry=False):
    folder.mkdir()
    worker = folder / "worker.py"
    worker.write_text(DETACHED_WORKER, encoding="utf-8")
    project = ExecutionProject(daemon, daemon.workspace, wall_seconds=wall_seconds)
    output = project.write("object.put", content="Result issued before the descendant exits.")["object_ref"]
    token = "coco-stop-fixture-" + uuid.uuid4().hex
    invocation = {"mode": "cli", "argv": [sys.executable, str(worker), "parent", token, str(folder), output],
                  "cwd": str(daemon.workspace), "harness_family": "fixture"}
    if allow_retry:
        candidates = project.read("resources.candidates", role="test", config_groups=["g"])
        chain_id = project.write("subagent.plan_chain", task_id="work", expected_revision=1, config_groups=["g"],
                                 ordered_option_ids=[candidates["candidates"][0]["option_id"]],
                                 selection_reason="Allow one explicit retry after a confirmed stop.",
                                 max_total_attempts=2, max_attempts_per_candidate=2)["chain_id"]
    else:
        chain_id = project.chain()
    held = project.write("subagent.reserve", **project.reservation(chain_id, invocation))
    attempt_id = held["attempt_id"]
    start = project.payload(**start_arguments(held))
    daemon.cli("subagent.start", **start)
    identities = {}
    try:
        for label in ("leaf", "parent"):
            identity_record = json.loads(wait_for_file(folder / f"{label}.json"))
            pid = identity_record["pid"]
            identity = process_identity(pid)
            assert identity is not None and token in identity[1], (label, pid)
            identities[label] = (identity_record, identity[0])
        leaf, leaf_start = identities["leaf"]
        parent, _ = identities["parent"]
        assert leaf["sid"] == parent["middle"] and leaf["sid"] != os.getsid(parent["pid"])
        project.wait_for_attempt(attempt_id, {"RUNNING"})
        (folder / "release-parent").touch()
        held = project.wait_for_attempt(attempt_id, {"SUSPECT", "SUCCEEDED", "FAILED"})
        assert held["state"] == "SUSPECT" and held.get("terminal_confirmed") is not True, held
        assert owned_process_matches(leaf["pid"], token, leaf_start)
        assert not (folder / "term-observed").exists(), "Natural parent exit must not signal the detached writer"
        assert available_capacity(project) == 0
        yield SimpleNamespace(project=project, attempt_id=attempt_id, start=start, started=parent["started"],
                              pid=leaf["pid"], identity=leaf_start, token=token, folder=folder, invocation=invocation)
    finally:
        (folder / "release-parent").touch()
        (folder / "release-leaf").touch()
        for record, started in identities.values():
            stop_owned_process(record["pid"], token, started)
        cleanup_launchd_attempt(daemon, attempt_id)


def available_capacity(project):
    return project.read("resources.candidates", role="test", config_groups=["g"])["capacity_by_group"]["g"]["available_for_admission"]


def cancel_detached(attempt):
    observed = attempt.project.read("subagent.status", attempt_id=attempt.attempt_id)
    result = attempt.project.write("subagent.cancel", attempt_id=attempt.attempt_id, expected_revision=observed["revision"])
    assert result["state"] == "CANCEL_REQUESTED" and result.get("terminal_confirmed") is not True


def assert_detached_ended(attempt, state, failure=None):
    wait_for_file(attempt.folder / "term-observed", timeout=14)
    observed = attempt.project.wait_for_attempt(attempt.attempt_id, {"CANCELLED", "FAILED", "SUCCEEDED"})
    assert observed["state"] == state and observed["terminal_confirmed"] is True, observed
    if failure is not None:
        assert observed["failure_class"] == failure, observed
    assert not owned_process_matches(attempt.pid, attempt.token, attempt.identity)
    spool = attempt.project.daemon.home / "spool" / attempt.attempt_id
    proof = json.loads((spool / "exit.json").read_text(encoding="utf-8"))
    assert proof["macos_scope"] == json.loads((spool / "macos-scope.json").read_text(encoding="utf-8"))
    assert proof["terminal_proof"] == "darwin_coalition_empty"
    assert 0 < proof["tasks_started"] == proof["tasks_exited"]
    assert "writing after TERM" in (attempt.folder / "writes").read_text(encoding="utf-8")
    assert (attempt.folder / "worker-starts").read_text(encoding="utf-8").splitlines() == ["started"]
    assert available_capacity(attempt.project) == 1


@pytest.mark.parametrize("ending", ["cancel", "timeout"])
def test_cancel_or_wall_timeout_terminates_actual_detached_writer(local_delivery, tmp_path, ending):
    daemon = local_delivery
    wall_seconds = 8 if ending == "timeout" else None
    with detached_attempt(daemon, tmp_path / "detached", wall_seconds=wall_seconds) as attempt:
        if ending == "cancel":
            cancel_detached(attempt)
        else:
            daemon.close()
            remaining = attempt.started + wall_seconds + 0.2 - time.monotonic()
            time.sleep(max(0, remaining))
            assert owned_process_matches(attempt.pid, attempt.token, attempt.identity)
            restart_packaged_daemon(daemon)
            wait_for_file(attempt.folder / "term-observed", timeout=5)
        assert_detached_ended(attempt, "CANCELLED" if ending == "cancel" else "FAILED",
                              failure="EXECUTION_TIMEOUT" if ending == "timeout" else None)


def test_cancellation_resumes_after_daemon_loss_and_preserves_another_same_uid_attempt(local_delivery, tmp_path):
    daemon = local_delivery
    prepare_beta_project(daemon, daemon.workspace)
    beta_token = "coco-other-attempt-" + uuid.uuid4().hex
    beta_marker = tmp_path / "other-writer"
    beta_process_file = tmp_path / "other-pid"
    other_worker = """
import os, sys, time
from pathlib import Path

Path(sys.argv[2]).write_text(str(os.getpid()), encoding='utf-8')
while True:
    with Path(sys.argv[3]).open('a', encoding='utf-8') as stream:
        stream.write('other attempt alive\\n')
    time.sleep(0.02)
"""
    fault = """
import os, signal, sys
from controller import macos_runner

leaf = int(sys.argv.pop(1))
send = macos_runner._signal
def lose_reply_after_term(pid, version, signum):
    result = send(pid, version, signum)
    if pid == leaf and signum == signal.SIGTERM and result == 0:
        os._exit(73)
    return result
macos_runner._signal = lose_reply_after_term
from controller.daemon import main
main()
"""
    with detached_attempt(daemon, tmp_path / "detached") as attempt:
        beta = reserve_beta_attempt(daemon, {"mode": "cli", "harness_family": "fixture",
            "argv": [sys.executable, "-c", other_worker, beta_token, str(beta_process_file), str(beta_marker)]})
        daemon.cli("subagent.start", scope_id="beta", request_id="start-other-attempt", **start_arguments(beta))
        beta_pid = int(wait_for_file(beta_process_file))
        beta_identity = process_identity(beta_pid)
        assert beta_identity and beta_token in beta_identity[1]
        try:
            daemon.close()
            restart_packaged_daemon(daemon, fault, str(attempt.pid))
            cancel_detached(attempt)
            assert daemon.daemon.wait(timeout=8) == 73
            wait_for_file(attempt.folder / "term-observed")
            assert owned_process_matches(attempt.pid, attempt.token, attempt.identity)
            before = beta_marker.stat().st_size
            restart_packaged_daemon(daemon)
            assert daemon.cli("subagent.start", **attempt.start)["result"]["attempt_id"] == attempt.attempt_id
            assert_detached_ended(attempt, "CANCELLED")
            assert beta_marker.stat().st_size > before
            assert owned_process_matches(beta_pid, beta_token, beta_identity[0])
            assert daemon.cli("subagent.status", scope_id="beta", attempt_id=beta["attempt_id"])["state"] == "RUNNING"
            capacity = daemon.cli("resources.candidates", scope_id="beta", role="test", config_groups=["g-beta"])
            assert capacity["capacity_by_group"]["g-beta"]["available_for_admission"] == 0
        finally:
            stop_owned_process(beta_pid, beta_token, beta_identity[0])
            cleanup_launchd_attempt(daemon, beta["attempt_id"])


@pytest.mark.parametrize("fault_kind", ["changed-pid-version", "inspection-denied"])
def test_detached_termination_retains_capacity_until_member_identity_is_proven(local_delivery, tmp_path, fault_kind):
    daemon = local_delivery
    fault = """
import errno, sys
from pathlib import Path
from controller import macos_runner

pid, mode, directory = sys.argv[1:4]
sys.argv[1:4] = []
pid, directory = int(pid), Path(directory)
members = macos_runner._members
send = macos_runner._signal
def changed_observation(coalition):
    current = members(coalition)
    if pid not in current or (directory / 'allow-native').exists():
        return current
    if mode == 'inspection-denied':
        (directory / 'fault-observed').touch()
        raise OSError(errno.EPERM, 'fixture denies reading the current member identity')
    unique_id, current_version = current[pid]
    return {**current, pid: (unique_id, current_version + 1)}
def observed_signal(target, version, signum):
    result = send(target, version, signum)
    if target == pid and not (directory / 'allow-native').exists():
        (directory / 'fault-observed').write_text(str(result), encoding='utf-8')
    return result
macos_runner._members = changed_observation
macos_runner._signal = observed_signal
from controller.daemon import main
main()
"""
    with detached_attempt(daemon, tmp_path / "detached") as attempt:
        daemon.close()
        restart_packaged_daemon(daemon, fault, str(attempt.pid), fault_kind, str(attempt.folder))
        cancel_detached(attempt)
        wait_for_file(attempt.folder / "fault-observed")
        held = attempt.project.wait_for_attempt(attempt.attempt_id, {"SUSPECT"})
        assert held.get("terminal_confirmed") is not True and available_capacity(attempt.project) == 0
        assert owned_process_matches(attempt.pid, attempt.token, attempt.identity)
        assert not (attempt.folder / "term-observed").exists()
        (attempt.folder / "allow-native").touch()
        assert_detached_ended(attempt, "CANCELLED")


def test_detached_writer_keeps_attempt_and_capacity_unconfirmed(local_delivery, tmp_path):
    daemon = local_delivery
    wall_seconds = 8
    with detached_attempt(daemon, tmp_path / "detached", wall_seconds=wall_seconds) as attempt:
        prior_writes = (attempt.folder / "writes").stat().st_size
        daemon.close()
        restart_packaged_daemon(daemon)
        observed = attempt.project.read("subagent.status", attempt_id=attempt.attempt_id)
        assert observed["state"] == "SUSPECT" and observed.get("terminal_confirmed") is not True
        assert available_capacity(attempt.project) == 0
        assert (attempt.folder / "writes").stat().st_size > prior_writes
        assert not (attempt.folder / "term-observed").exists()

        daemon.close()
        (attempt.folder / "release-leaf").touch()
        deadline = time.monotonic() + 3
        while owned_process_matches(attempt.pid, attempt.token, attempt.identity):
            assert time.monotonic() < deadline, "Fixture descendant did not exit naturally"
            time.sleep(0.025)
        budget_deadline = attempt.started + wall_seconds
        assert time.monotonic() < budget_deadline, "Fixture must exit before its execution deadline"
        time.sleep(max(0, budget_deadline + 0.2 - time.monotonic()))
        restart_packaged_daemon(daemon)
        finished = attempt.project.wait_for_attempt(attempt.attempt_id, {"CANCELLED", "FAILED", "SUCCEEDED"})
        assert finished["state"] == "SUCCEEDED" and finished["terminal_confirmed"] is True, finished
        assert available_capacity(attempt.project) == 1
        assert not (attempt.folder / "term-observed").exists()


@pytest.mark.parametrize("recovery_record", ["valid", "wrong-authority-epoch", "missing-zero-proof"])
def test_replays_durable_zero_proof_after_synthetic_boot_change(local_delivery, tmp_path, recovery_record):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    authority = daemon.cli("handoff.authority", scope_id="authority", request_id="read-authority",
                           signing_identity=False)
    project_row = project.read("project.status")["project"]
    home_stat = daemon.home.stat()
    expected_binding = {"version": 1, "authority_id": authority["authority_id"],
                        "home_identity": {"device": home_stat.st_dev, "inode": home_stat.st_ino},
                        "project_id": project_row["project_id"], "run_id": project_row["run_id"],
                        "authority_epoch": project_row["epoch"]}
    output_ref = project.write("object.put", content="Result retained across a simulated reboot.")["object_ref"]
    worker = """
import json, os, sys
from pathlib import Path

manifest = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
manifest.update(schema_version=1, outcome="OUTPUT_READY", outputs=[{"kind": "object", "ref": sys.argv[1]}])
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(manifest), encoding="utf-8")
"""
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", worker, output_ref],
                  "cwd": str(daemon.workspace), "harness_family": "fixture"}
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    start = project.payload(**start_arguments(held))
    spool = daemon.home / "spool" / held["attempt_id"]

    crash_after_proof = """
import os
from pathlib import Path
from controller import daemon as daemon_module

write = daemon_module.write_json
def persist_then_crash(path, value, **options):
    write(path, value, **options)
    if Path(path).name == "exit.json" and value.get("terminal_proof") == "darwin_coalition_empty":
        os._exit(73)

daemon_module.write_json = persist_then_crash
from controller.daemon import main
main()
"""
    daemon.close()
    restart_packaged_daemon(daemon, crash_after_proof)
    try:
        daemon.cli("subagent.start", **start)
        assert daemon.daemon.wait(timeout=12) == 73, "fixture daemon must die after syncing the terminal proof"

        intent_path = spool / "macos-launch.json"
        scope_path = spool / "macos-scope.json"
        exit_path = spool / "exit.json"
        intent = json.loads(intent_path.read_text(encoding="utf-8"))
        scope = json.loads(scope_path.read_text(encoding="utf-8"))
        exit_info = json.loads(exit_path.read_text(encoding="utf-8"))
        assert exit_info["terminal_confirmed"] is True, exit_info
        assert exit_info["terminal_proof"] == "darwin_coalition_empty", exit_info
        assert type(exit_info["tasks_started"]) is int and exit_info["tasks_started"] > 0, exit_info
        assert exit_info["tasks_started"] == exit_info["tasks_exited"], exit_info
        assert exit_info["macos_scope"] == scope and scope["attempt_id"] == held["attempt_id"]
        assert exit_info["exit_code"] == 0
        assert (spool / "result.json").is_file()
        original_binding = intent.get("controller_binding")

        # Change only this fixture's persisted boot observation; retain the real proof and scope bindings.
        previous_boot = "synthetic-prior-boot-session"
        intent["boot_session"] = previous_boot
        scope["boot_session"] = previous_boot
        exit_info["macos_scope"] = scope
        if recovery_record == "wrong-authority-epoch":
            assert original_binding == expected_binding
            wrong_binding = {**original_binding, "authority_epoch": expected_binding["authority_epoch"] + 1}
            intent["controller_binding"] = wrong_binding
            scope["controller_binding"] = wrong_binding
            exit_info["macos_scope"] = scope
        elif recovery_record == "missing-zero-proof":
            exit_info.pop("terminal_proof")
            exit_info.pop("tasks_started")
            exit_info.pop("tasks_exited")
        for path, value in ((intent_path, intent), (scope_path, scope), (exit_path, exit_info)):
            with path.open("w", encoding="utf-8") as stream:
                json.dump(value, stream)
                stream.flush()
                os.fsync(stream.fileno())

        # A recovery that probes the previous kernel or launchd identity fails visibly.
        restart_packaged_daemon(daemon, REJECT_OLD_IDENTITY_ACCESS, str(spool))
        recovered = project.wait_for_attempt(held["attempt_id"], {"SUCCEEDED", "FAILED", "LOST", "SUSPECT"})
        if recovery_record == "valid":
            assert recovered["state"] == "SUCCEEDED" and recovered["terminal_confirmed"] is True, recovered
            assert recovered["exit_code"] == 0 and recovered.get("result_ref"), recovered
            manifest = json.loads(project.read("object.get", object_ref=recovered["result_ref"])["content"])
            assert manifest["attempt_id"] == held["attempt_id"]
            assert manifest["outputs"] == [{"kind": "object", "ref": output_ref}]
            assert original_binding == expected_binding
            assert intent["controller_binding"] == expected_binding
            assert scope["controller_binding"] == expected_binding
            expected_capacity = 1
        else:
            assert recovered["state"] == "SUSPECT" and recovered.get("terminal_confirmed") is not True, recovered
            assert recovered.get("result_ref") is None and recovered.get("exit_code") is None, recovered
            expected_capacity = 0

        # Replaying the same public start request cannot create a new attempt or alter capacity.
        replay = daemon.cli("subagent.start", **start)["result"]
        assert replay["attempt_id"] == held["attempt_id"]
        assert project.read("subagent.status", attempt_id=held["attempt_id"]) == recovered
        assert available_capacity(project) == expected_capacity
    finally:
        if daemon.daemon.poll() is not None:
            restart_packaged_daemon(daemon)
        cleanup_launchd_attempt(daemon, held["attempt_id"])


def test_missing_raw_receipt_with_durable_zero_proof_recovers_as_lost_after_boot_change(local_delivery, tmp_path):
    daemon = local_delivery
    daemon.cli("handoff.authority", scope_id="authority", request_id="register-recovery-authority",
               signing_identity=False)
    with detached_attempt(daemon, tmp_path / "detached", allow_retry=True) as attempt:
        spool = daemon.home / "spool" / attempt.attempt_id
        intent_path = spool / "macos-launch.json"
        scope_path = spool / "macos-scope.json"
        exit_path = spool / "exit.json"
        proof_path = spool / "macos-exit-proof.json"
        intent = json.loads(wait_for_file(intent_path))
        target = intent["target"]
        launch_status = lambda: subprocess.run(["/bin/launchctl", "print", target],
                                                capture_output=True, text=True, check=False)
        daemon.close()
        (attempt.folder / "release-parent").touch()
        raw = json.loads(wait_for_file(exit_path))
        assert raw.get("terminal_confirmed") is not True, raw
        assert owned_process_matches(attempt.pid, attempt.token, attempt.identity)
        deadline = time.monotonic() + 4
        while True:
            job = launch_status()
            assert job.returncode == 0, job.stderr
            if "state = not running" in job.stdout:
                break
            assert time.monotonic() < deadline, job.stdout
            time.sleep(0.025)
        exit_path.unlink()
        (spool / "result.json").unlink(missing_ok=True)
        (attempt.folder / "release-leaf").touch()
        deadline = time.monotonic() + 5
        while owned_process_matches(attempt.pid, attempt.token, attempt.identity):
            assert time.monotonic() < deadline, "fixture descendant must exit before proof recovery"
            time.sleep(0.025)

        release_counts = tmp_path / "release-proof-read"
        crash_after_missing_proof = """
import os, sys, time
from pathlib import Path
from controller import daemon as daemon_module
from controller import macos_runner

release_counts = Path(sys.argv.pop(1))
counts = macos_runner._counts
def gated_counts(coalition):
    deadline = time.monotonic() + 10
    while not release_counts.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("test did not release proof read")
        time.sleep(0.01)
    return counts(coalition)
macos_runner._counts = gated_counts

write = daemon_module.write_json
def persist_then_crash(path, value, **options):
    write(path, value, **options)
    if Path(path).name == "macos-exit-proof.json" and value.get("terminal_proof") == "darwin_coalition_empty":
        os._exit(73)

daemon_module.write_json = persist_then_crash
from controller.daemon import main
main()
"""
        restart_packaged_daemon(daemon, crash_after_missing_proof, str(release_counts))
        try:
            release_counts.touch()
            assert daemon.daemon.wait(timeout=10) == 73, "fixture daemon must die after syncing the missing-receipt zero proof"
            intent = json.loads(intent_path.read_text(encoding="utf-8"))
            scope = json.loads(scope_path.read_text(encoding="utf-8"))
            proof = json.loads(proof_path.read_text(encoding="utf-8"))
            assert proof["terminal_proof"] == "darwin_coalition_empty" and proof["terminal_confirmed"] is True, proof
            assert type(proof["tasks_started"]) is int and proof["tasks_started"] > 0, proof
            assert proof["tasks_started"] == proof["tasks_exited"], proof
            assert proof.get("exit_code") is None and proof.get("signal") is None, proof
            assert proof["macos_scope"] == scope and scope["attempt_id"] == attempt.attempt_id

            previous_boot = "synthetic-prior-boot-session"
            intent["boot_session"] = previous_boot
            scope["boot_session"] = previous_boot
            proof["macos_scope"] = scope
            for path, value in ((intent_path, intent), (scope_path, scope), (proof_path, proof)):
                with path.open("w", encoding="utf-8") as stream:
                    json.dump(value, stream)
                    stream.flush()
                    os.fsync(stream.fileno())

            restart_packaged_daemon(daemon, REJECT_OLD_IDENTITY_ACCESS, str(spool))
            lost = attempt.project.wait_for_attempt(attempt.attempt_id, {"LOST", "FAILED", "SUCCEEDED", "SUSPECT"})
            assert lost["state"] == "LOST" and lost["terminal_confirmed"] is True, lost
            assert lost.get("exit_code") is None and lost.get("result_ref") is None, lost
            assert lost["exit_evidence"] == str(proof_path)
            assert available_capacity(attempt.project) == 1

            replay = daemon.cli("subagent.start", **attempt.start)["result"]
            assert replay["attempt_id"] == attempt.attempt_id
            assert attempt.project.read("subagent.status", attempt_id=attempt.attempt_id) == lost
            assert available_capacity(attempt.project) == 1
            assert not (spool / "result.json").exists()
        finally:
            if daemon.daemon.poll() is not None:
                restart_packaged_daemon(daemon)
            cleanup_launchd_attempt(daemon, attempt.attempt_id)


@pytest.mark.parametrize(("ending", "state", "failure"), [
    ("cancel", "CANCELLED", None),
    ("timeout", "FAILED", "EXECUTION_TIMEOUT"),
    ("already-empty", "LOST", None),
])
def test_missing_wrapper_exit_does_not_prevent_confirming_detached_stop(local_delivery, tmp_path, ending, state, failure):
    daemon = local_delivery
    wall_seconds = 8 if ending != "cancel" else None
    with detached_attempt(daemon, tmp_path / "detached", wall_seconds=wall_seconds,
                          allow_retry=ending == "already-empty") as attempt:
        daemon.close()
        spool = daemon.home / "spool" / attempt.attempt_id
        launch_target = json.loads((spool / "macos-launch.json").read_text())["target"]

        def launch_status():
            return subprocess.run(["/bin/launchctl", "print", launch_target], capture_output=True, text=True, check=False)

        # The wrapper has stopped, but its launchd job and the leaf's scope still exist.
        exit_path = spool / "exit.json"
        raw = json.loads(wait_for_file(exit_path))
        assert raw.get("terminal_confirmed") is not True, raw
        scope = json.loads((spool / "macos-scope.json").read_text(encoding="utf-8"))
        deadline = time.monotonic() + 3
        while True:
            job = launch_status()
            assert job.returncode == 0, job.stderr
            if "state = not running" in job.stdout:
                break
            assert time.monotonic() < deadline, job.stdout
            time.sleep(0.025)
        # Withhold only this test's original receipt. In particular leave the worker's output present.
        assert json.loads((spool / "result.json").read_text())["outcome"] == "OUTPUT_READY"
        exit_path.rename(tmp_path / "withheld-wrapper-exit.json")
        assert owned_process_matches(attempt.pid, attempt.token, attempt.identity)

        if ending == "cancel":
            prior_writes = (attempt.folder / "writes").stat().st_size
            restart_packaged_daemon(daemon)
            before = attempt.project.read("subagent.status", attempt_id=attempt.attempt_id)
            assert before["state"] == "SUSPECT" and before.get("terminal_confirmed") is not True
            assert available_capacity(attempt.project) == 0
            assert (attempt.folder / "writes").stat().st_size > prior_writes
            assert not (attempt.folder / "term-observed").exists()
            cancel_detached(attempt)
        else:
            budget_deadline = attempt.started + wall_seconds
            if ending == "already-empty":
                (attempt.folder / "release-leaf").touch()
                while owned_process_matches(attempt.pid, attempt.token, attempt.identity):
                    assert time.monotonic() < budget_deadline, "The test leaf must exit before its deadline"
                    time.sleep(0.025)
                assert time.monotonic() < budget_deadline, "The test leaf must exit before its deadline"
            time.sleep(max(0, budget_deadline + 0.2 - time.monotonic()))
            if ending == "timeout":
                assert owned_process_matches(attempt.pid, attempt.token, attempt.identity)
            restart_packaged_daemon(daemon)

        if ending != "already-empty":
            wait_for_file(attempt.folder / "term-observed", timeout=10)
            assert "writing after TERM" in (attempt.folder / "writes").read_text(encoding="utf-8")
        observed = attempt.project.wait_for_attempt(attempt.attempt_id, {"CANCELLED", "FAILED", "SUCCEEDED", "LOST"})
        assert observed["state"] == state and observed["terminal_confirmed"] is True, observed
        if failure is not None:
            assert observed["failure_class"] == failure, observed
        else:
            assert observed.get("failure_class") != "EXECUTION_TIMEOUT", observed
        assert observed.get("exit_code") is None and observed.get("result_ref") is None, observed
        assert not exit_path.exists(), "No raw Runner receipt was obtained"
        proof_path = spool / "macos-exit-proof.json"
        assert observed["exit_evidence"] == str(proof_path)
        proof = json.loads(proof_path.read_text(encoding="utf-8"))
        assert proof["attempt_id"] == attempt.attempt_id and proof["macos_scope"] == scope, proof
        assert proof["terminal_confirmed"] is True and proof["terminal_proof"] == "darwin_coalition_empty", proof
        assert 0 < proof["tasks_started"] == proof["tasks_exited"], proof
        assert proof.get("exit_code") is None and proof.get("signal") is None, proof
        assert not owned_process_matches(attempt.pid, attempt.token, attempt.identity)
        assert (attempt.folder / "term-observed").exists() == (ending != "already-empty")
        assert launch_status().returncode != 0, "The fixture's launchd job was not cleaned up"
        assert available_capacity(attempt.project) == 1

        daemon.close()
        restart_packaged_daemon(daemon)
        assert daemon.cli("subagent.start", **attempt.start)["result"]["attempt_id"] == attempt.attempt_id
        recovered = attempt.project.read("subagent.status", attempt_id=attempt.attempt_id)
        assert recovered["state"] == state and recovered["terminal_confirmed"] is True, recovered
        assert json.loads(proof_path.read_text(encoding="utf-8")) == proof
        assert available_capacity(attempt.project) == 1
        if ending == "already-empty":
            task_state = attempt.project.read("task.get", task_id="work")
            assert task_state["state"] == "BLOCKED", task_state
            reservation = attempt.project.reservation(recovered["chain_id"], attempt.invocation,
                                                      revision=task_state["task_revision"])
            attempt.project.reject("subagent.reserve", "STATE_CONFLICT", **reservation)
            attempt.project.reject("subagent.next_fallback", "OPERATION_UNKNOWN", attempt_id=attempt.attempt_id,
                                   expected_revision=recovered["revision"])
            retried = attempt.project.write("task.retry", task_id="work", expected_revision=task_state["revision"],
                                            reason="Re-run after the prior attempt stopped without a verified result.")
            assert retried["state"] == "READY", retried
            replacement = attempt.project.write("subagent.reserve", **reservation)
            assert replacement["state"] == "RESERVED" and replacement["attempt_id"] != attempt.attempt_id, replacement
        assert (attempt.folder / "worker-starts").read_text(encoding="utf-8").splitlines() == ["started"]


def test_normal_host_process_exit_releases_capacity_only_after_pid_is_gone(local_delivery, tmp_path):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    output_ref = project.write("object.put", content="Normal completion fixture result.")["object_ref"]
    token = "coco-normal-" + uuid.uuid4().hex
    started_path = tmp_path / "normal-process.json"
    token_path = tmp_path / "worker-token.txt"
    release_process = tmp_path / "release-normal-process"
    worker = """
import json, os, sys, time
from pathlib import Path

token, started_path, token_path, release_path, output_ref = sys.argv[1:]
Path(started_path).write_text(json.dumps({"pid": os.getpid(), "token": token}), encoding="utf-8")
Path(token_path).write_text(os.environ.get("COCO_TOKEN", ""), encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(release_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("test did not release the normal process")
    time.sleep(0.01)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
context.update({"schema_version": 1, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": output_ref}]})
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context), encoding="utf-8")
"""
    invocation = {
        "mode": "cli", "argv": [sys.executable, "-c", worker, token, str(started_path), str(token_path),
                                   str(release_process), output_ref],
        "cwd": str(daemon.workspace), "harness_family": "fixture",
    }
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    project.write("subagent.start", **start_arguments(held))
    identity = None
    started = None
    try:
        started = json.loads(wait_for_file(started_path))
        identity = process_identity(started["pid"])
        assert identity is not None and token in identity[1]
        assert project.wait_for_attempt(held["attempt_id"], {"RUNNING"})["state"] == "RUNNING"
        credential = token_path.read_text(encoding="utf-8")
        assert credential
        attempt_folder = daemon.home / "spool" / held["attempt_id"]
        launch_path = attempt_folder / "macos-job.plist"
        launch_arguments = plistlib.loads(launch_path.read_bytes())["ProgramArguments"]
        assert credential not in json.dumps(launch_arguments)
        assert credential not in identity[1]
        release_process.touch()
        terminal = project.wait_for_attempt(held["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})
    finally:
        release_process.touch()
        if started is not None and identity is not None:
            stop_owned_process(started["pid"], token, identity[0])

    assert terminal["state"] == "SUCCEEDED", terminal
    assert terminal.get("terminal_confirmed") is True, terminal
    assert not owned_process_matches(started["pid"], token, identity[0])
    exit_record = json.loads((daemon.home / "spool" / held["attempt_id"] / "exit.json").read_text())
    assert exit_record["exit_code"] == 0 and exit_record["terminal_confirmed"] is True
    assert exit_record["terminal_proof"] == "darwin_coalition_empty"
    assert exit_record["macos_scope"]["attempt_id"] == held["attempt_id"]
    for name in ("stdout.log", "stderr.log", "exit.json", "macos-launch.json", "macos-scope.json"):
        content = (daemon.home / "spool" / held["attempt_id"] / name).read_bytes()
        assert credential.encode() not in content, name
    capacity = project.read("resources.candidates", role="test", config_groups=["g"])
    assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 1


@pytest.mark.parametrize("damage", ["legacy_posix", "wrong_boot", "missing_coalition"])
def test_macos_attempt_rejects_unbound_or_legacy_exit_evidence(local_delivery, tmp_path, damage):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    output_ref = project.write("object.put", content="Untrusted exit evidence fixture.")["object_ref"]
    token = "coco-evidence-" + uuid.uuid4().hex
    started_path = tmp_path / "evidence-process.json"
    release_process = tmp_path / "release-evidence-process"
    worker = """
import json, os, sys, time
from pathlib import Path

token, started_path, release_path, output_ref = sys.argv[1:]
Path(started_path).write_text(json.dumps({"pid": os.getpid(), "token": token}), encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(release_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("test did not release the evidence process")
    time.sleep(0.01)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
context.update({"schema_version": 1, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": output_ref}]})
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context), encoding="utf-8")
"""
    invocation = {
        "mode": "cli", "argv": [sys.executable, "-c", worker, token, str(started_path),
                                   str(release_process), output_ref],
        "cwd": str(daemon.workspace), "harness_family": "fixture",
    }
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    project.write("subagent.start", **start_arguments(held))
    started = None
    identity = None
    try:
        started = json.loads(wait_for_file(started_path))
        identity = process_identity(started["pid"])
        assert identity is not None and token in identity[1]
        attempt_folder = daemon.home / "spool" / held["attempt_id"]
        scope_path = attempt_folder / "macos-scope.json"
        deadline = time.monotonic() + 5
        while not scope_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert scope_path.exists(), "launchd wrapper did not persist its coalition binding"
        scope = json.loads(scope_path.read_text(encoding="utf-8"))

        if damage == "wrong_boot":
            scope["boot_session"] = "wrong-boot-session"
            scope_path.write_text(json.dumps(scope), encoding="utf-8")
        elif damage == "missing_coalition":
            scope.pop("resource_coalition_id")
            scope_path.write_text(json.dumps(scope), encoding="utf-8")
        else:
            (attempt_folder / "exit.json").write_text(json.dumps({
                "attempt_id": held["attempt_id"], "exit_code": 0, "terminal_confirmed": True,
            }), encoding="utf-8")

        if damage != "legacy_posix":
            release_process.touch()
        observed = project.wait_for_attempt(held["attempt_id"], {"SUSPECT"})
        assert observed.get("terminal_confirmed") is not True, observed
        capacity = project.read("resources.candidates", role="test", config_groups=["g"])
        group = capacity["capacity_by_group"]["g"]
        assert group["maxConcurrent"] == 1
        assert group["available_for_admission"] == 0, group
    finally:
        release_process.touch()
        if started is not None and identity is not None:
            stop_owned_process(started["pid"], token, identity[0])


def test_same_uid_projects_keep_launchd_attempts_and_capacity_isolated(local_delivery, tmp_path):
    daemon = local_delivery
    alpha = ExecutionProject(daemon, daemon.workspace)
    alpha_output = alpha.write("object.put", content="First project output.")["object_ref"]
    prepare_beta_project(daemon, daemon.workspace)
    beta_output = daemon.cli("object.put", scope_id="beta", request_id="object-beta",
                             content="Second project output.")["result"]["object_ref"]
    token_alpha = "coco-alpha-" + uuid.uuid4().hex
    token_beta = "coco-beta-" + uuid.uuid4().hex
    started_alpha = tmp_path / "alpha-process.json"
    started_beta = tmp_path / "beta-process.json"
    release_alpha = tmp_path / "release-alpha"
    release_beta = tmp_path / "release-beta"
    worker = """
import json, os, sys, time
from pathlib import Path

token, started_path, release_path, output_ref = sys.argv[1:]
Path(started_path).write_text(json.dumps({"pid": os.getpid(), "token": token}), encoding="utf-8")
deadline = time.monotonic() + 10
while not Path(release_path).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("test did not release the project worker")
    time.sleep(0.01)
context = json.loads(Path(os.environ["COCO_CONTEXT_PATH"]).read_text(encoding="utf-8"))
context.update({"schema_version": 1, "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": output_ref}]})
Path(os.environ["COCO_RESULT_PATH"]).write_text(json.dumps(context), encoding="utf-8")
"""
    invocation_alpha = {"mode": "cli", "argv": [sys.executable, "-c", worker, token_alpha,
                                                    str(started_alpha), str(release_alpha), alpha_output],
                        "cwd": str(daemon.workspace), "harness_family": "fixture"}
    invocation_beta = {"mode": "cli", "argv": [sys.executable, "-c", worker, token_beta,
                                                   str(started_beta), str(release_beta), beta_output],
                       "cwd": str(daemon.workspace), "harness_family": "fixture"}
    held_alpha = alpha.write("subagent.reserve", **alpha.reservation(alpha.chain(), invocation_alpha))
    held_beta = reserve_beta_attempt(daemon, invocation_beta)
    alpha.write("subagent.start", **start_arguments(held_alpha))
    daemon.cli("subagent.start", scope_id="beta", request_id="start-beta", **start_arguments(held_beta))
    started_records = []
    try:
        started_records = [json.loads(wait_for_file(started_alpha)), json.loads(wait_for_file(started_beta))]
        identities = [process_identity(record["pid"]) for record in started_records]
        assert all(identity is not None for identity in identities)
        assert token_alpha in identities[0][1] and token_beta in identities[1][1]
        folders = [daemon.home / "spool" / held["attempt_id"] for held in (held_alpha, held_beta)]
        launches = [json.loads((folder / "macos-launch.json").read_text()) for folder in folders]
        scopes = [json.loads((folder / "macos-scope.json").read_text()) for folder in folders]
        assert launches[0]["attempt_id"] == held_alpha["attempt_id"]
        assert launches[1]["attempt_id"] == held_beta["attempt_id"]
        assert launches[0]["label"] != launches[1]["label"]
        assert scopes[0]["resource_coalition_id"] != scopes[1]["resource_coalition_id"]
        assert scopes[0]["target"].startswith(f"gui/{os.geteuid()}/")
        assert scopes[1]["target"].startswith(f"gui/{os.geteuid()}/")

        release_alpha.touch()
        alpha_terminal = alpha.wait_for_attempt(held_alpha["attempt_id"], {"SUCCEEDED", "FAILED", "SUSPECT"})
        assert alpha_terminal["state"] == "SUCCEEDED", alpha_terminal
        alpha_capacity = alpha.read("resources.candidates", role="test", config_groups=["g"])
        beta_status = daemon.cli("subagent.status", scope_id="beta", attempt_id=held_beta["attempt_id"])
        beta_capacity = daemon.cli("resources.candidates", scope_id="beta", role="test", config_groups=["g-beta"])
        assert alpha_capacity["capacity_by_group"]["g"]["available_for_admission"] == 1
        assert beta_status["state"] == "RUNNING" and beta_status.get("terminal_confirmed") is not True
        assert beta_capacity["capacity_by_group"]["g-beta"]["available_for_admission"] == 0

        release_beta.touch()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            beta_status = daemon.cli("subagent.status", scope_id="beta", attempt_id=held_beta["attempt_id"])
            if beta_status["state"] in {"SUCCEEDED", "FAILED", "SUSPECT"}:
                break
            time.sleep(0.025)
        assert beta_status["state"] == "SUCCEEDED", beta_status
        beta_capacity = daemon.cli("resources.candidates", scope_id="beta", role="test", config_groups=["g-beta"])
        assert beta_capacity["capacity_by_group"]["g-beta"]["available_for_admission"] == 1
    finally:
        release_alpha.touch()
        release_beta.touch()
        for token, record in zip((token_alpha, token_beta), started_records):
            identity = process_identity(record["pid"])
            if identity is not None:
                stop_owned_process(record["pid"], token, identity[0])


def test_lost_launch_reply_restart_and_replay_do_not_launch_a_second_worker(local_delivery, tmp_path):
    daemon = local_delivery
    project = ExecutionProject(daemon, daemon.workspace)
    marker = tmp_path / "worker-started-after-lost-reply"
    worker = "from pathlib import Path; Path(" + repr(str(marker)) + ").touch()"
    invocation = {"mode": "cli", "argv": [sys.executable, "-c", worker],
                  "cwd": str(daemon.workspace), "harness_family": "fixture"}
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    start_payload = {"scope_id": "alpha", "request_id": "launch-lost-reply",
                     **start_arguments(held)}
    daemon.close()
    fault = """
import os
import controller.macos_runner as runner

original = runner._launchctl
def crash_after_bootstrap(*args, **kwargs):
    result = original(*args, **kwargs)
    if args and args[0] == "bootstrap":
        os._exit(73)
    return result
runner._launchctl = crash_after_bootstrap
from controller.daemon import main
main()
"""
    with daemon.log.open("ab") as log:
        daemon.daemon = subprocess.Popen(
            [str(daemon.runner_python), "-c", fault, "--home", str(daemon.home),
             "--resources", str(daemon.resources)],
            cwd=daemon.home.parent, env=daemon.runner_env,
            stdout=subprocess.DEVNULL, stderr=log,
        )
    attempt_folder = daemon.home / "spool" / held["attempt_id"]
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and daemon.daemon.poll() is None:
            if daemon.cli_process("daemon.health", {"scope_id": "authority"}).returncode == 0:
                break
            time.sleep(0.025)
        reply_lost = daemon.cli_process("subagent.start", start_payload)
        assert reply_lost.returncode != 0
        assert daemon.daemon.wait(timeout=5) == 73
        intent_path = attempt_folder / "macos-launch.json"
        deadline = time.monotonic() + 8
        while not intent_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert intent_path.exists(), "launch intent must persist before launchd bootstrap"
        original_intent = intent_path.read_bytes()

        restart_packaged_daemon(daemon)
        scope_path = attempt_folder / "macos-scope.json"
        deadline = time.monotonic() + 8
        while not scope_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        observed = project.read("subagent.status", attempt_id=held["attempt_id"])
        assert observed["attempt_id"] == held["attempt_id"]
        assert observed.get("terminal_confirmed") is not True or observed["state"] in {"FAILED", "CANCELLED"}
        replay = daemon.cli("subagent.start", **start_payload)
        assert replay["result"]["attempt_id"] == held["attempt_id"]
        assert intent_path.read_bytes() == original_intent
        assert not marker.exists(), "worker must not start after the bootstrap reply was lost"
        assert not (attempt_folder / "child.json").exists()
        current = project.read("subagent.status", attempt_id=held["attempt_id"])
        assert current["attempt_id"] == held["attempt_id"]
        if current["state"] in {"STARTING", "RUNNING", "CANCEL_REQUESTED", "SUSPECT"}:
            capacity = project.read("resources.candidates", role="test", config_groups=["g"])
            assert capacity["capacity_by_group"]["g"]["available_for_admission"] == 0
    finally:
        cleanup_launchd_attempt(daemon, held["attempt_id"])
