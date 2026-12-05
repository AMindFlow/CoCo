"""Attempt-scoped macOS launchd registration and resource coalition evidence."""

from ctypes import CDLL, c_int, c_size_t, c_uint32, c_uint64, c_void_p, get_errno, set_errno, sizeof
from errno import ENXIO, EPERM, ESRCH
from functools import lru_cache
import json
from math import isfinite
import os
import plistlib
import signal
from stat import S_ISFIFO
from struct import unpack_from
import subprocess
import time


INTENT = "macos-launch.json"
SCOPE = "macos-scope.json"
MISSING_EXIT_PROOF = "macos-exit-proof.json"
WRAPPER_STDERR = "runner-stderr.log"
PIPE = "macos-environment.pipe"
PROOF = "darwin_coalition_empty"
WRAPPER_ACTIVE = object()
_HANDOFF_SECONDS = 5
_TERMINATION_GRACE_SECONDS = 2


@lru_cache(maxsize=1)
def boot_session():
    try:
        value = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True, timeout=2).strip()
    except subprocess.SubprocessError as error:
        raise OSError("macOS boot session is unavailable") from error
    if not value:
        raise OSError("macOS boot session is unavailable")
    return value


@lru_cache(maxsize=1)
def _native():
    native = CDLL(None, use_errno=True)
    try:
        native.proc_pidinfo.argtypes = [c_int, c_int, c_uint64, c_void_p, c_int]
        native.proc_pidinfo.restype = c_int
        native.coalition_info_resource_usage.argtypes = [c_uint64, c_void_p, c_size_t]
        native.coalition_info_resource_usage.restype = c_int
    except AttributeError as error:
        raise OSError("macOS resource coalition API is unavailable") from error
    return native


def _resource_coalition(pid):
    # XNU's private PROC_PIDCOALITIONINFO flavor, first slot is the resource ID.
    info = (c_uint64 * 5)()
    size = _native().proc_pidinfo(pid, 20, 0, info, sizeof(info))
    if size != sizeof(info) or not info[0]:
        raise OSError(get_errno(), "macOS resource coalition is unavailable")
    return info[0]


def _counts(coalition_id):
    # XNU copies these first two counters from the same coalition lock snapshot.
    info = (c_uint64 * 2)()
    if _native().coalition_info_resource_usage(coalition_id, info, sizeof(info)) != 0:
        raise OSError(get_errno(), "macOS resource coalition counts are unavailable")
    return tuple(info)


@lru_cache(maxsize=1)
def _termination_api():
    native = _native()
    try:
        native.proc_listpids.argtypes = [c_uint32, c_uint32, c_void_p, c_int]
        native.proc_listpids.restype = c_int
        native.proc_signal_with_audittoken.argtypes = [c_void_p, c_int]
        native.proc_signal_with_audittoken.restype = c_int
    except AttributeError as error:
        raise OSError("macOS scoped process termination API is unavailable") from error
    return native


def _process_info(pid, flavor, words):
    info = (c_uint64 * words)()
    set_errno(0)
    if _native().proc_pidinfo(pid, flavor, 0, info, sizeof(info)) != sizeof(info):
        raise OSError(get_errno(), "macOS process identity is unavailable for termination")
    return bytes(info)


def _pid_identity(pid):
    # PROC_PIDUNIQIDENTIFIERINFO stores a UUID, unique ID, parent unique ID, then PID version.
    unique_id, _, version = unpack_from("=QQI", _process_info(pid, 17, 7), 16)
    return unique_id, version


def _members(coalition_id):
    native = _termination_api()
    uid = os.geteuid()
    # PROC_UID_ONLY limits discovery. Check effective UID again within the identity fence.
    size = native.proc_listpids(4, uid, None, 0)
    if size <= 0 or size % sizeof(c_int):
        raise OSError("macOS process list is unavailable for termination")
    pids = (c_int * (size // sizeof(c_int) + 64))()
    size = native.proc_listpids(4, uid, pids, sizeof(pids))
    if not 0 < size < sizeof(pids) or size % sizeof(c_int):
        raise OSError("macOS process list is incomplete for termination")

    members = {}
    for pid in pids[:size // sizeof(c_int)]:
        if pid <= 1:
            continue
        try:
            identity = _pid_identity(pid)
            if _resource_coalition(pid) != coalition_id:
                continue
            # PROC_PIDTBSDINFO's pbi_uid is its sixth uint32 field.
            effective_uid, = unpack_from("=I", _process_info(pid, 3, 17), 20)
            if effective_uid == uid and _pid_identity(pid) == identity:
                members[pid] = identity
        except OSError as error:
            if error.errno not in {ESRCH, EPERM}:
                raise
    return members


def _signal(pid, version, signum):
    # XNU verifies the PID version again when acquiring the target process reference.
    token = (c_uint32 * 8)()
    token[5], token[7] = pid, version
    return _termination_api().proc_signal_with_audittoken(token, signum)


def _signal_members(coalition_id, wrapper_pid, signum):
    members = _members(coalition_id)
    members.pop(wrapper_pid, None)
    if not members:
        raise OSError("macOS resource coalition members are unavailable for termination")
    for pid, (_, version) in members.items():
        error = _signal(pid, version, signum)
        if error == ESRCH:
            raise OSError(error, "macOS process identity changed before termination")
        if error:
            raise OSError(error, "macOS scoped termination signal was rejected")


def _wall_expired(folder, scope, now):
    path = folder / "child.json"
    if not path.exists():
        return False
    child = json.loads(path.read_text())
    if (not isinstance(child, dict) or child.get("attempt_id") != scope["attempt_id"]
            or child.get("boot_session") != scope["boot_session"]):
        return False
    deadline = child.get("wall_deadline_monotonic")
    return type(deadline) in {int, float} and isfinite(deadline) and 0 < deadline <= now


def _stop_remaining(evidence_path, exit_info, scope, cancelled, write_json, *, sample_started_at):
    now = time.monotonic()
    timed_out = exit_info.get("failure_class") == "EXECUTION_TIMEOUT"
    if not (cancelled or timed_out or _wall_expired(evidence_path.parent, scope, sample_started_at)):
        return
    if not cancelled and not timed_out:
        # An observed nonempty coalition at the frozen deadline is a timeout even if the parent exited 0.
        exit_info = {**exit_info, "failure_class": "EXECUTION_TIMEOUT"}
        write_json(evidence_path, exit_info, sync_directory=True)

    coalition, wrapper = scope["resource_coalition_id"], scope["wrapper_pid"]
    began = exit_info.get("termination_started_monotonic")
    if began is None:
        _signal_members(coalition, wrapper, signal.SIGTERM)
        write_json(evidence_path, {**exit_info, "termination_started_monotonic": time.monotonic()},
                   sync_directory=True)
    elif type(began) not in {int, float} or not isfinite(began) or not 0 < began <= now:
        raise OSError("macOS scoped termination grace evidence is invalid")
    elif now - began >= _TERMINATION_GRACE_SECONDS:
        _signal_members(coalition, wrapper, signal.SIGKILL)


def _identity(folder):
    label = f"org.coco.runner.{folder.name}"
    return {"attempt_id": folder.name, "boot_session": boot_session(), "label": label,
            "target": f"gui/{os.geteuid()}/{label}"}


def _launchctl(*args, stderr=subprocess.DEVNULL):
    try:
        return subprocess.run(["/bin/launchctl", *args], stdout=subprocess.DEVNULL, stderr=stderr, timeout=5)
    except subprocess.SubprocessError as error:
        raise OSError("macOS launchd operation is unconfirmed") from error


def prepare(folder, argv, write_json, *, controller_binding):
    intent = {**_identity(folder), "controller_binding": controller_binding,
              "launcher_coalition_id": _resource_coalition(os.getpid())}
    write_json(folder / INTENT, intent, sync_directory=True)
    os.mkfifo(folder / PIPE, 0o600)
    # LaunchOnlyOnce removes the coalition as soon as the last member exits.
    # Keep this idle job observable until the Controller persists the zero proof.
    (folder / "macos-job.plist").write_bytes(plistlib.dumps({"Label": intent["label"], "ProgramArguments": argv,
                                                           "StandardErrorPath": str((folder / WRAPPER_STDERR).resolve()),
                                                           "RunAtLoad": True, "KeepAlive": False}))
    return intent


def _require_private_pipe(descriptor):
    info = os.fstat(descriptor)
    if not S_ISFIFO(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise OSError("macOS Runner environment channel is not a private pipe")


def launch(folder, intent, env):
    pipe = folder / PIPE
    try:
        boot = _launchctl("bootstrap", intent["target"].rsplit("/", 1)[0], str((folder / "macos-job.plist").resolve()))
        if boot.returncode != 0:
            raise OSError("macOS launchd registration is unconfirmed")
        deadline = time.monotonic() + _HANDOFF_SECONDS
        while True:
            try:
                descriptor = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                break
            except OSError as error:
                if error.errno != ENXIO or time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        with os.fdopen(descriptor, "wb", buffering=0) as sink:
            _require_private_pipe(sink.fileno())
            pending = memoryview(json.dumps(env).encode() + b"\n")
            while pending and time.monotonic() < deadline:
                if written := sink.write(pending):
                    pending = pending[written:]
                else:
                    time.sleep(0.02)
            if pending:
                raise OSError("macOS Runner environment delivery is unconfirmed")
    finally:
        pipe.unlink(missing_ok=True)


def bind_scope(folder, write_json):
    intent = json.loads((folder / INTENT).read_text())
    identity = _identity(folder)
    coalition = _resource_coalition(os.getpid())
    if (os.getppid() != 1 or (folder / SCOPE).exists() or intent["launcher_coalition_id"] == coalition
            or any(intent[key] != value for key, value in identity.items())):
        raise OSError("macOS launchd job has no isolated resource coalition")
    scope = {**intent, "resource_coalition_id": coalition, "wrapper_pid": os.getpid()}
    write_json(folder / SCOPE, scope, sync_directory=True)
    return scope


def read_environment(folder):
    descriptor = os.open(folder / PIPE, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    deadline = time.monotonic() + _HANDOFF_SECONDS
    with os.fdopen(descriptor, "rb", buffering=0) as source:
        _require_private_pipe(source.fileno())
        payload = bytearray()
        while time.monotonic() < deadline:
            payload.extend(source.read(65536) or b"")
            if payload.endswith(b"\n"):
                return json.loads(payload)
            time.sleep(0.02)
    raise OSError("macOS Runner did not receive its launch environment")


def recovery_intent(folder, expected_binding):
    intent = json.loads((folder / INTENT).read_text())
    identity = _identity(folder)
    if (not isinstance(intent, dict) or not isinstance(intent.get("boot_session"), str) or not intent["boot_session"]
            or any(intent.get(key) != value for key, value in identity.items() if key != "boot_session")):
        return None
    same_boot = intent["boot_session"] == identity["boot_session"]
    if "controller_binding" in intent:
        if (expected_binding is None
                or json.dumps(intent["controller_binding"], sort_keys=True) != json.dumps(expected_binding, sort_keys=True)):
            return None
    elif not same_boot:
        return None
    scope_path = folder / SCOPE
    if not scope_path.exists():
        return same_boot, intent, None
    scope = json.loads(scope_path.read_text())
    if not isinstance(scope, dict):
        return None
    coalition = scope.get("resource_coalition_id")
    launcher_coalition = intent.get("launcher_coalition_id")
    wrapper_pid = scope.get("wrapper_pid")
    if (scope.keys() != intent.keys() | {"resource_coalition_id", "wrapper_pid"}
            or json.dumps({key: scope[key] for key in intent}, sort_keys=True) != json.dumps(intent, sort_keys=True)
            or type(coalition) is not int or not 0 < coalition < 2**64
            or type(launcher_coalition) is not int or not 0 < launcher_coalition < 2**64 or coalition == launcher_coalition
            or type(wrapper_pid) is not int or not 0 < wrapper_pid < 2**31):
        return None
    return same_boot, intent, scope


def confirm_exit(folder, exit_info, write_json, *, intent_context, cancelled=False):
    same_boot, intent, scope = intent_context
    if scope is None:
        return None

    evidence_path = folder / "exit.json"
    if exit_info is None:
        # Keep recovery evidence separate from the wrapper's original exit receipt.
        evidence_path = folder / MISSING_EXIT_PROOF
        if evidence_path.exists():
            exit_info = json.loads(evidence_path.read_text())
        else:
            exit_info = {"attempt_id": folder.name, "macos_scope": scope, "terminal_confirmed": False}
    if (not isinstance(exit_info, dict) or exit_info.get("attempt_id") != folder.name
            or json.dumps(exit_info.get("macos_scope"), sort_keys=True) != json.dumps(scope, sort_keys=True)):
        return None

    if exit_info.get("terminal_proof") == PROOF:
        started, exited = exit_info.get("tasks_started"), exit_info.get("tasks_exited")
        if (exit_info.get("terminal_confirmed") is not True or type(started) is not int or type(exited) is not int
                or started <= 0 or started != exited):
            return None
        if not same_boot:
            # The old launchd domain is gone. Only the durable zero proof crosses boots.
            return exit_info
    else:
        if not same_boot or exit_info.get("terminal_confirmed") is not False:
            return None
        coalition, wrapper_pid = scope["resource_coalition_id"], scope["wrapper_pid"]
        try:
            if _resource_coalition(wrapper_pid) == coalition:
                return WRAPPER_ACTIVE
        except OSError as error:
            if error.errno != ESRCH:
                raise
        # The read must begin after the deadline to prove that any member outlived it.
        sample_started_at = time.monotonic()
        started, exited = _counts(coalition)
        if started <= 0 or started < exited:
            return None
        if started > exited:
            _stop_remaining(evidence_path, exit_info, scope, cancelled, write_json, sample_started_at=sample_started_at)
            return None
        exit_info = {**exit_info, "terminal_confirmed": True, "terminal_proof": PROOF,
                     "tasks_started": started, "tasks_exited": exited}
        write_json(evidence_path, exit_info, sync_directory=True)

    cleaned = _launchctl("bootout", intent["target"])
    if cleaned.returncode != 0:
        job = _launchctl("print", intent["target"], stderr=subprocess.PIPE)
        if job.returncode == 0 or b"Could not find service" not in job.stderr:
            raise OSError("macOS launchd job cleanup remains unconfirmed")
    (folder / "macos-job.plist").unlink(missing_ok=True)
    return exit_info
