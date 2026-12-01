"""Attempt-scoped macOS launchd registration and resource coalition evidence."""

from ctypes import CDLL, c_int, c_size_t, c_uint64, c_void_p, get_errno, sizeof
from errno import ENXIO, ESRCH
from functools import lru_cache
import json
import os
import plistlib
from stat import S_ISFIFO
import subprocess
import time


INTENT = "macos-launch.json"
SCOPE = "macos-scope.json"
PIPE = "macos-environment.pipe"
PROOF = "darwin_coalition_empty"
WRAPPER_ACTIVE = object()
_HANDOFF_SECONDS = 5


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


def _identity(folder):
    label = f"org.coco.runner.{folder.name}"
    return {"attempt_id": folder.name, "boot_session": boot_session(), "label": label,
            "target": f"gui/{os.geteuid()}/{label}"}


def _launchctl(*args, stderr=subprocess.DEVNULL):
    try:
        return subprocess.run(["/bin/launchctl", *args], stdout=subprocess.DEVNULL, stderr=stderr, timeout=5)
    except subprocess.SubprocessError as error:
        raise OSError("macOS launchd operation is unconfirmed") from error


def prepare(folder, argv, write_json):
    intent = {**_identity(folder), "launcher_coalition_id": _resource_coalition(os.getpid())}
    write_json(folder / INTENT, intent, sync_directory=True)
    os.mkfifo(folder / PIPE, 0o600)
    # LaunchOnlyOnce removes the coalition as soon as the last member exits.
    # Keep this idle job observable until the Controller persists the zero proof.
    (folder / "macos-job.plist").write_bytes(plistlib.dumps({"Label": intent["label"], "ProgramArguments": argv,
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


def confirm_exit(folder, exit_info, write_json):
    intent_path, scope_path = folder / INTENT, folder / SCOPE
    if not intent_path.exists() or not scope_path.exists():
        return None
    intent = json.loads(intent_path.read_text())
    scope = json.loads(scope_path.read_text())
    if not isinstance(intent, dict) or not isinstance(scope, dict):
        return None
    coalition = scope.get("resource_coalition_id")
    launcher_coalition = intent.get("launcher_coalition_id")
    wrapper_pid = scope.get("wrapper_pid")
    if (exit_info.get("attempt_id") != folder.name or exit_info.get("macos_scope") != scope
            or any(intent.get(key) != value for key, value in _identity(folder).items())
            or any(scope.get(key) != value for key, value in intent.items())
            or type(coalition) is not int or not 0 < coalition < 2**64
            or type(launcher_coalition) is not int or not 0 < launcher_coalition < 2**64 or coalition == launcher_coalition
            or type(wrapper_pid) is not int or not 0 < wrapper_pid < 2**31):
        return None

    if exit_info.get("terminal_proof") == PROOF:
        started, exited = exit_info.get("tasks_started"), exit_info.get("tasks_exited")
        if (exit_info.get("terminal_confirmed") is not True or type(started) is not int or type(exited) is not int
                or started <= 0 or started != exited):
            return None
    else:
        if exit_info.get("terminal_confirmed") is not False:
            return None
        try:
            if _resource_coalition(wrapper_pid) == coalition:
                return WRAPPER_ACTIVE
        except OSError as error:
            if error.errno != ESRCH:
                raise
        started, exited = _counts(coalition)
        if started <= 0 or started != exited:
            return None
        exit_info = {**exit_info, "terminal_confirmed": True, "terminal_proof": PROOF,
                     "tasks_started": started, "tasks_exited": exited}
        write_json(folder / "exit.json", exit_info, sync_directory=True)

    cleaned = _launchctl("bootout", intent["target"])
    if cleaned.returncode != 0:
        job = _launchctl("print", intent["target"], stderr=subprocess.PIPE)
        if job.returncode == 0 or b"Could not find service" not in job.stderr:
            raise OSError("macOS launchd job cleanup remains unconfirmed")
    (folder / "macos-job.plist").unlink(missing_ok=True)
    return exit_info
