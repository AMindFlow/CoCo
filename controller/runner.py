"""Durable POSIX wrapper. Never owns or writes the Controller database."""
import asyncio
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import stat
import sys
from tempfile import mkdtemp
import time

if __package__:
    from . import macos_runner
    from .cli_protocol import terminal_protocol
    from .errors import DeliveryError
    from adapters.cli_harnesses import ADAPTERS, ADAPTER_FAILURE_CLASSES
else:
    _ROOT = str(Path(__file__).resolve().parent.parent)
    if not sys.path or sys.path[0] != _ROOT:
        sys.path.insert(0, _ROOT)
    import macos_runner
    from cli_protocol import terminal_protocol
    from controller.errors import DeliveryError
    from adapters.cli_harnesses import ADAPTERS, ADAPTER_FAILURE_CLASSES


_REDACTED = b"[REDACTED]"
PROOF_NOT_STARTED = "not_started"
PROOF_LINUX_TREE_ENDED = "linux_subreaper"
RUNNER_FAULT = "runner-fault.json"
DISPATCH_MARKERS = (macos_runner.INTENT, "runner-dispatch.json", "receipt.json", "child.json", "child.tmp",
                    "heartbeat.json", macos_runner.SCOPE, "result.json", "exit.json",
                    RUNNER_FAULT, "runner-fault.tmp", macos_runner.WRAPPER_STDERR)
_LINUX_WAIT_ALL = 0x40000000  # Linux __WALL includes clone children.
_URL_CREDENTIALS = re.compile(rb"(?i)(\b(?:https?|ssh)://)[^/@\s]+(@)")
_SECRET_TOKENS = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    rb"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|"
    rb"sk-(?:proj-)?[A-Za-z0-9_-]{16,}|AKIA[A-Z0-9]{16})\b"
)
_NAMED_CREDENTIAL = re.compile(rb"""(?imx)
    ((?<![\w-])["']?(?:coco[_-]?token|github[_-]?token|gh[_-]?token|access[_-]?token|token
       |(?:[a-z0-9]+[_-])*api[_ -]?key|antigravity[_-]csrf[_-]token|password|passwd|client[_-]?secret|secret|private[_-]?key
       |access[_-]?key|credential|authorization)["']?
       [ \t]*[:=][ \t]*(?:(?:Bearer|Basic)[ \t]+)?)
    ("(?:\\.|[^"\\\r\n])*(?:"|(?=\r?$))|'(?:\\.|[^'\\\r\n])*(?:'|(?=\r?$))
      |(?!(?:Bearer|Basic)[ \t])(?:\[REDACTED\][^\s"'},;\]&#]*|[^\s"'},;\]&#]+))
""")


def environment_secrets():
    return tuple(value for key, value in os.environb.items() if value and (
        key.endswith((b"_TOKEN", b"_API_KEY", b"_PASSWORD", b"_SECRET", b"_PRIVATE_KEY"))
    ))


def redact(data, sensitive=()):
    def named(match):
        val = match[2]
        if val.startswith(b'"'):
            return match[1] + (b'"[REDACTED]"' if val.endswith(b'"') and len(val) >= 2 else b'"[REDACTED]')
        if val.startswith(b"'"):
            return match[1] + (b"'[REDACTED]'" if val.endswith(b"'") and len(val) >= 2 else b"'[REDACTED]")
        return match[1] + _REDACTED

    data = _NAMED_CREDENTIAL.sub(named, data)
    data = _URL_CREDENTIALS.sub(lambda match: match[1] + _REDACTED + match[2], data)
    data = _SECRET_TOKENS.sub(_REDACTED, data)
    for secret in sensitive:
        if secret:
            data = data.replace(secret, _REDACTED)
    return data


def redact_text(value, sensitive=()):
    return redact(str(value).encode("utf-8", errors="replace"), sensitive).decode("utf-8", errors="replace")


def _sync_dir(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_json(path, value, *, sync_directory=False):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as file:
        json.dump(value, file, ensure_ascii=False, separators=(",", ":"))
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
    if sync_directory:
        _sync_dir(path.parent)


def _write_runner_fault(folder, stage, exc, sensitive):
    fault = {"attempt_id": folder.name, "stage": stage, "error_type": type(exc).__name__,
             "error": redact_text(exc, sensitive), "at": time.time()}
    path = folder / RUNNER_FAULT
    try:
        write_json(path, fault, sync_directory=True)
    except Exception:
        # The original fault may also prevent write_json from recording itself.
        temporary = path.with_suffix(".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(temporary, flags, 0o600), "wb") as file:
            file.write(json.dumps(fault, separators=(",", ":")).encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        _sync_dir(folder)


@contextmanager
def _launch_lock(folder, *, blocking=False):
    with (folder / "launch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def _sync_spool(folder):
    # Cancellation can create both the attempt directory and its spool parent.
    for directory in (folder, folder.parent, folder.parent.parent):
        _sync_dir(directory)


def request_cancel(folder, *, confirm_not_started=False):
    """Persist cancellation and record an unstarted exit only with launch exclusion."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = folder / "cancel"
    try:
        with marker.open("xb") as file:
            os.fsync(file.fileno())
    except FileExistsError:
        pass
    else:
        _sync_spool(folder)

    if not confirm_not_started:
        return
    with _launch_lock(folder) as acquired:
        if not acquired:
            return
        # PROOF_NOT_STARTED rests on _launch_lock serialization + zero DISPATCH_MARKERS
        # + fsynced cancel fence (empty logs alone never prove non-start if any marker exists).
        if any((folder / name).exists() for name in DISPATCH_MARKERS):
            return
        if any(log.exists() and log.stat().st_size != 0 for log in (folder / "stdout.log", folder / "stderr.log")):
            return
        # A prior daemon may have stopped after creating the marker.
        with marker.open("rb") as file:
            os.fsync(file.fileno())
        _sync_spool(folder)
        write_json(folder / "exit.json", {
            "attempt_id": folder.name, "exit_code": -signal.SIGTERM,
            "failure_class": "CANCELLED_BEFORE_START", "not_started": True, "terminal_confirmed": True,
            "terminal_proof": PROOF_NOT_STARTED, "finished_at": time.time(),
        }, sync_directory=True)


def _prepare_dsh_exchange(folder, context):
    # Only the exchange leaf is passed to DSH, never its Controller-owned parent.
    path = Path(mkdtemp(prefix="dsh-exchange-", dir=folder)).resolve()
    try:
        with (path / "context.json").open("xb") as file:
            file.write(context)
        return path, os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        shutil.rmtree(path)
        raise


def _harvest_dsh_result(folder, descriptor):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open("result.json", flags, dir_fd=descriptor), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Expected an ordinary result file owned by this exchange")
        with (folder / "result.json").open("xb") as target:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())


def _cleanup_dsh_exchange(exchange, outcome, sensitive):
    path, descriptor = exchange
    try:
        if os.path.samestat(path.lstat(), os.fstat(descriptor)):
            shutil.rmtree(path)
        else:
            outcome["exchange_cleanup_error"] = "Exchange directory identity changed"
    except FileNotFoundError:
        return
    except OSError as error:
        outcome["exchange_cleanup_error"] = redact_text(error, sensitive)


async def drain(stream, path, limit, sensitive=(), *, terminal=None):
    written = 0
    overlong = False
    with path.open("wb") as log:
        while True:
            eof = False
            try:
                line = await stream.readuntil()
            except asyncio.LimitOverrunError as error:
                # Do not keep a line fragment that may contain part of a secret.
                await stream.readexactly(error.consumed)
                overlong = True
                continue
            except asyncio.IncompleteReadError as error:
                line, eof = error.partial, True
            if overlong:
                line, overlong = b"[oversized log line omitted]\n", False
            if terminal is not None and line:
                terminal.observe(line)
            take = redact(line, sensitive)[:max(0, limit - written)]
            if take:
                log.write(take)
                log.flush()
                written += len(take)
            if eof:
                return


def _enable_linux_subreaper():
    import ctypes

    if not (hasattr(os, "pidfd_open") and hasattr(os, "P_PIDFD") and hasattr(signal, "pidfd_send_signal")):
        raise OSError("Linux process-tree supervision requires pidfd and waitid support")
    Path("/proc/thread-self/children").read_text(encoding="ascii")
    descriptor = os.pidfd_open(os.getpid())
    try:
        os.waitid(os.P_PIDFD, descriptor, os.WEXITED | os.WNOHANG)
    except ChildProcessError:
        pass  # A valid pidfd for the caller itself cannot refer to its child.
    finally:
        os.close(descriptor)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError("Cannot enable the Linux child subreaper", os.strerror(ctypes.get_errno()))


def _linux_children(pid):
    try:
        for thread in Path(f"/proc/{pid}/task").iterdir():
            try:
                children = (thread / "children").read_text(encoding="ascii")
            except FileNotFoundError:
                continue  # A thread can disappear during this scan.
            yield from map(int, children.split())
    except FileNotFoundError:
        return  # The whole process may also exit during the scan.


def _term_linux_descendants(parent, parent_descriptor):
    parent_exit = select.poll()
    parent_exit.register(parent_descriptor, select.POLLIN)
    for pid in _linux_children(parent):
        try:
            descriptor = os.pidfd_open(pid)
            try:
                stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="surrogateescape")
                # A living parent anchors the relationship to this attempt even if a PID was reused.
                if int(stat.rsplit(")", 1)[1].split()[1]) == parent and not parent_exit.poll(0):
                    _term_linux_descendants(pid, descriptor)
                    signal.pidfd_send_signal(descriptor, signal.SIGTERM)
            finally:
                os.close(descriptor)
        except (FileNotFoundError, ProcessLookupError):
            pass


def _signal_linux_child(pid, sig):
    try:
        descriptor = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        # The pidfd can represent a recycled PID. Confirm kernel parentage before signaling.
        if os.waitid(os.P_PIDFD, descriptor, os.WEXITED | os.WNOHANG | os.WNOWAIT | _LINUX_WAIT_ALL) is None:
            if sig == signal.SIGTERM:
                _term_linux_descendants(pid, descriptor)
            signal.pidfd_send_signal(descriptor, sig)
    except (ChildProcessError, ProcessLookupError):
        pass
    finally:
        os.close(descriptor)


async def _end_linux_tree(kill_after=0):
    deadline = max(time.monotonic(), kill_after) + 2
    while time.monotonic() < deadline:
        try:
            # The direct harness process has already been reaped by asyncio.
            while time.monotonic() < deadline and os.waitpid(-1, os.WNOHANG | _LINUX_WAIT_ALL)[0]:
                pass
        except ChildProcessError:
            return True
        # Threads of this wrapper are the only possible reapers of its adopted children.
        # A proc listing can miss a racing exit, so emptiness of this listing proves nothing.
        if time.monotonic() >= kill_after:
            for pid in _linux_children("self"):
                _signal_linux_child(pid, signal.SIGKILL)
        await asyncio.sleep(0.02)
    return False


async def _supervise_linux(process, folder, wall_seconds):
    deadline = time.monotonic() + wall_seconds
    while process.returncode is None:
        write_json(folder / "heartbeat.json", {"at": time.time(), "child_pid": process.pid})
        cancelled = (folder / "cancel").exists()
        if cancelled or time.monotonic() >= deadline:
            _signal_linux_child(process.pid, signal.SIGTERM)
            for pid in _linux_children("self"):
                if pid != process.pid:
                    _signal_linux_child(pid, signal.SIGTERM)
            grace = time.monotonic() + 2
            while process.returncode is None and time.monotonic() < grace:
                await asyncio.sleep(0.02)
            if process.returncode is None:
                _signal_linux_child(process.pid, signal.SIGKILL)
                while process.returncode is None:
                    await asyncio.sleep(0.02)
            return ("CANCELLED" if cancelled else "EXECUTION_TIMEOUT"), grace
        await asyncio.sleep(0.2)
    return None, 0


_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def _read_adapter_outcome(folder, plan, sensitive=()):
    if plan.get("adapter") not in ADAPTERS:
        return None
    path = folder / "adapter-outcome.json"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not (0 < st.st_size <= 65536):
                return None
            raw = stream.read(65537)
        if len(raw) > 65536:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    failure_class = data.get("failure_class")
    if not (isinstance(failure_class, str) and failure_class in ADAPTER_FAILURE_CLASSES):
        return None
    result = {"failure_class": failure_class}
    reason = data.get("reason")
    if isinstance(reason, str) and reason.strip():
        result["error"] = redact_text(reason.strip(), sensitive)[:1200]
    diag = data.get("diagnostic_ref")
    if isinstance(diag, str) and _HEX_DIGEST_RE.fullmatch(diag):
        result["diagnostic_ref"] = diag
    return result


async def _run_linux_process(process, folder, plan, sensitive, exchange, protocol, set_stage):
    terminal = protocol.Terminal() if protocol is not None else None
    stdout = asyncio.create_task(drain(process.stdout, folder / "stdout.log", plan["log_limit"], sensitive,
                                       terminal=terminal))
    logs = [stdout, asyncio.create_task(drain(process.stderr, folder / "stderr.log", plan["log_limit"], sensitive))]
    outcome = {"attempt_id": plan["attempt_id"]}
    failure, kill_after = await _supervise_linux(process, folder, plan["wall_seconds"])
    if failure:
        outcome["failure_class"] = failure
    # asyncio sets returncode after its child watcher reaps the harness.
    # Reap the descendants before awaiting EOF, since they can hold the log pipes.
    set_stage("killpg_cleanup")
    try:
        ended = await _end_linux_tree(kill_after)
    except OSError as error:
        ended = False
        outcome["error"] = redact_text(error, sensitive)
    if ended:
        outcome["terminal_proof"] = PROOF_LINUX_TREE_ENDED
    set_stage("drain_logs")
    done, pending = await asyncio.wait(logs, timeout=2 if ended else 0)
    for task in pending:
        task.cancel()
    for result in await asyncio.gather(*logs, return_exceptions=True):
        if isinstance(result, Exception):
            raise result
    if (ended and not failure and process.returncode > 0 and stdout in done and terminal is not None
            and terminal.valid and terminal.failure and not (folder / "cancel").exists()):
        outcome["failure_class"] = terminal.failure
    if (ended and not failure and not outcome.get("failure_class") and process.returncode > 0
            and not (folder / "cancel").exists()):
        if adapter_outcome := _read_adapter_outcome(folder, plan, sensitive):
            outcome.update(adapter_outcome)
    if exchange and ended:
        if not failure and process.returncode == 0 and not (folder / "cancel").exists():
            try:
                _harvest_dsh_result(folder, exchange[1])
            except OSError as error:
                outcome["result_harvest_failed"] = True
                outcome["result_harvest_error"] = redact_text(error, sensitive)
        _cleanup_dsh_exchange(exchange, outcome, sensitive)
    set_stage("record_exit")
    write_json(folder / "exit.json", {"exit_code": process.returncode, "terminal_confirmed": ended,
                                     "finished_at": time.time(), **outcome}, sync_directory=True)


async def run(folder, *, launchd=False):
    # Any dispatched wrapper (including launchd) must survive a concurrent cancellation check.
    with _launch_lock(folder, blocking=True) as acquired:
        if acquired:
            await _run_locked(folder, launchd=launchd)


async def _run_locked(folder, *, launchd):
    stage = "bind_scope"
    sensitive = (os.environb.get(b"COCO_TOKEN", b""),)

    def set_stage(value):
        nonlocal stage
        stage = value

    try:
        # A durable receipt means this ticket has already been used, including when
        # the prior wrapper died between registration and creation of the child.
        if any((folder / name).exists() for name in ("receipt.json", "exit.json", macos_runner.SCOPE)):
            return
        scope = macos_runner.bind_scope(folder, write_json) if launchd else None
        if (folder / "cancel").exists():
            if scope:
                stage = "record_exit"
                write_json(folder / "exit.json", {"attempt_id": folder.name, "exit_code": -signal.SIGTERM,
                    "failure_class": "CANCELLED_BEFORE_START", "not_started": True, "terminal_confirmed": False,
                    "macos_scope": scope}, sync_directory=True)
            elif (folder / "runner-dispatch.json").exists():
                stage = "record_exit"
                write_json(folder / "exit.json", {"attempt_id": folder.name, "exit_code": -signal.SIGTERM,
                    "failure_class": "CANCELLED_BEFORE_START", "not_started": True, "terminal_confirmed": True,
                    "terminal_proof": PROOF_NOT_STARTED, "finished_at": time.time()}, sync_directory=True)
            return
        if scope:
            stage = "read_environment"
            try:
                environment = macos_runner.read_environment(folder)
            except (OSError, ValueError):
                stage = "record_exit"
                write_json(folder / "exit.json", {"attempt_id": folder.name, "exit_code": 127,
                    "failure_class": "START_NOT_CREATED", "terminal_confirmed": False,
                    "macos_scope": scope}, sync_directory=True)
                return
            sensitive += (environment.get("COCO_TOKEN", "").encode(),)
            os.environ.clear()
            os.environ.update(environment)
        stage = "prepare_context"
        plan = json.loads((folder / "plan.json").read_text())
        argv = plan["argv"]
        auxiliary = plan.get("auxiliary") is True
        raw_context = None
        runtime_context_path = None

        def record_exit(outcome):
            set_stage("record_exit")
            if scope:
                outcome.update(attempt_id=plan["attempt_id"], terminal_confirmed=False, macos_scope=scope)
            write_json(folder / "exit.json", outcome, sync_directory=True)

        if scope and (folder / "cancel").exists():
            record_exit({"exit_code": -signal.SIGTERM, "failure_class": "CANCELLED_BEFORE_START"})
            return

        if plan.get("context_ref"):
            try:
                raw_context = (folder / "context.json").read_bytes()
                if sha256(raw_context).hexdigest() != plan["context_ref"]:
                    raise ValueError("Task context differs from the approved launch plan")
                if auxiliary:
                    from controller.harness_dispatch import stage_attachments

                    context = json.loads(raw_context)
                    screenshot_digests = context.get("screenshot_digests")
                    cwd, source_paths, staged_paths = stage_attachments(
                        folder / "attachments", folder.parent.parent, plan["project_id"], plan["workspace_root"],
                        plan["cwd_relpath"], plan["attachment_relpaths"], screenshot_digests=screenshot_digests,
                    )
                    if cwd != plan["cwd"] or (screenshot_digests is None and source_paths != context["attachment_paths"]):
                        raise ValueError("Managed harness paths differ from the approved launch plan")
                    if screenshot_digests is not None:
                        # Reviewers start in the snapshot directory without a project checkout.
                        cwd = plan["cwd"] = str((folder / "attachments").resolve())
                    runtime_prompt = context["prompt"]
                    if staged_paths:
                        staged_lines = [
                            f"- {relpath}: {staged}"
                            for relpath, staged in zip(plan["attachment_relpaths"], staged_paths)
                        ]
                        runtime_prompt = (
                            runtime_prompt
                            + "\n\nVerified read-only attachment snapshots (use these immutable files):\n"
                            + "\n".join(staged_lines)
                        )
                    runtime_context = {**context, "workspace": cwd, "prompt": runtime_prompt,
                                       "attachment_paths": staged_paths}
                    runtime_context_path = folder / "runtime-context.json"
                    write_json(runtime_context_path, runtime_context)
                if marker := plan.get("context_placeholder"):
                    argv = [raw_context.decode("utf-8") if arg == marker else arg for arg in argv]
            except (OSError, ValueError, DeliveryError) as exc:
                record_exit({"attempt_id": plan["attempt_id"], "terminal_proof": PROOF_NOT_STARTED,
                    "exit_code": 1, "failure_class": "CONTEXT_INPUT_INVALID",
                    "error": redact_text(exc, sensitive), "terminal_confirmed": True})
                return
        if auxiliary:
            plan["wall_seconds"] = plan["deadline"] - time.time()
            if plan["wall_seconds"] <= 0:
                record_exit({"attempt_id": plan["attempt_id"], "terminal_proof": PROOF_NOT_STARTED,
                             "exit_code": 1, "failure_class": "EXECUTION_TIMEOUT", "not_started": True,
                             "terminal_confirmed": True})
                return
        write_json(folder / "receipt.json", {"attempt_id": plan["attempt_id"], "wrapper_pid": os.getpid(),
                                             "registered_at": time.time()}, sync_directory=True)
        linux = sys.platform == "linux"
        if linux:
            try:
                _enable_linux_subreaper()
            except OSError as exc:
                stage = "record_exit"
                write_json(folder / "exit.json", {"attempt_id": plan["attempt_id"], "terminal_proof": PROOF_NOT_STARTED,
                    "exit_code": 1, "failure_class": "CAPABILITY_UNSUPPORTED",
                    "error": redact_text(exc, sensitive), "terminal_confirmed": True}, sync_directory=True)
                return
        exchange = None
        io_folder = folder
        protocol = terminal_protocol(plan.get("terminal_protocol")) if linux else None
        if protocol is not None:
            try:
                if raw_context is None:
                    raise OSError("The DSH exchange requires a frozen context")
                exchange = _prepare_dsh_exchange(folder, raw_context)
            except OSError as error:
                stage = "record_exit"
                write_json(folder / "exit.json", {"attempt_id": plan["attempt_id"], "terminal_proof": PROOF_NOT_STARTED,
                    "exit_code": 1, "failure_class": "CONTEXT_INPUT_INVALID",
                    "error": redact_text(error, sensitive), "terminal_confirmed": True}, sync_directory=True)
                return
            io_folder = exchange[0]
            argv = protocol.with_exchange(argv, io_folder)
        env = {**os.environ, "COCO_RESULT_PATH": str(io_folder / "result.json"),
               "COCO_CONTEXT_PATH": str(runtime_context_path or (io_folder / "context.json"))}
        stage = "spawn_child"
        try:
            process = await asyncio.create_subprocess_exec(*argv, cwd=plan["cwd"], env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
                limit=1024 * 1024 + 1 if auxiliary else 65536)
        except OSError as exc:
            ended = not linux or await _end_linux_tree()
            outcome = {"attempt_id": plan["attempt_id"], "exit_code": 127, "failure_class": "START_NOT_CREATED",
                       "error": redact_text(exc, sensitive), "terminal_confirmed": ended}
            if exchange:
                if ended:
                    _cleanup_dsh_exchange(exchange, outcome, sensitive)
                os.close(exchange[1])
            if ended:
                outcome["terminal_proof"] = PROOF_LINUX_TREE_ENDED if linux else PROOF_NOT_STARTED
            record_exit(outcome)
            return
        child = {"attempt_id": plan["attempt_id"], "child_pid": process.pid, "started_at": time.time()}
        if scope:
            child.update(boot_session=scope["boot_session"], wall_deadline_monotonic=time.monotonic() + plan["wall_seconds"])
        write_json(folder / "child.json", child, sync_directory=scope is not None)
        stage = "supervise"
        if linux:
            try:
                return await _run_linux_process(process, folder, plan, sensitive, exchange, protocol, set_stage)
            finally:
                if exchange:
                    os.close(exchange[1])
        outcome = {}

        async def supervise():
            deadline = child["wall_deadline_monotonic"] if scope else time.monotonic() + plan["wall_seconds"]
            while process.returncode is None:
                write_json(folder / "heartbeat.json", {"at": time.time(), "child_pid": process.pid})
                cancelled = (folder / "cancel").exists()
                timed_out = time.monotonic() >= deadline
                if cancelled or timed_out:
                    outcome["failure_class"] = "CANCELLED" if cancelled else "EXECUTION_TIMEOUT"
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except (ProcessLookupError, PermissionError):
                        pass
                    grace = time.monotonic() + 2
                    while process.returncode is None and time.monotonic() < grace:
                        await asyncio.sleep(0.02)
                    if process.returncode is None:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except (ProcessLookupError, PermissionError):
                            try:
                                process.kill()
                            except ProcessLookupError:
                                pass
                        reap_deadline = time.monotonic() + 5
                        while process.returncode is None and time.monotonic() < reap_deadline:
                            await asyncio.sleep(0.02)
                        if process.returncode is None:
                            try:
                                process.kill()
                            except ProcessLookupError:
                                pass
                            raise RuntimeError("Child process remained alive after SIGKILL")
                    return
                await asyncio.sleep(0.2)
            set_stage("killpg_cleanup")
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

        logs = [asyncio.create_task(drain(stream, folder / name, plan["log_limit"], sensitive))
                for stream, name in ((process.stdout, "stdout.log"), (process.stderr, "stderr.log"))]
        await supervise()
        stage = "drain_logs"
        _, pending = await asyncio.wait(logs, timeout=2)
        for task in pending:
            task.cancel()
        for result in await asyncio.gather(*logs, return_exceptions=True):
            if isinstance(result, Exception):
                raise result
        stage = "killpg_cleanup"
        # Descendants must not outlive an exited parent and keep a second writer alive.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        group_ended = False
        if not scope:
            for _ in range(100):
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    group_ended = True
                    break
                except PermissionError:
                    # A zombie sibling can transiently return EPERM while exiting; keep polling
                    # without treating a denied probe as proof that the group is gone.
                    pass
                await asyncio.sleep(0.02)
        if (not outcome.get("failure_class") and process.returncode is not None and process.returncode > 0
                and not (folder / "cancel").exists()):
            if adapter_outcome := _read_adapter_outcome(folder, plan, sensitive):
                outcome.update(adapter_outcome)
        record_exit({"exit_code": process.returncode, "terminal_confirmed": group_ended,
                     "finished_at": time.time(), **outcome})
    except Exception as exc:
        try:
            _write_runner_fault(folder, stage, exc, sensitive)
        except OSError:
            # A failed spool write must not replace the original exception.
            pass
        raise


def main():
    try:
        asyncio.run(run(Path(sys.argv[1]).resolve(), launchd=sys.argv[2:] == ["--launchd"]))
    except Exception as exc:
        sensitive = (os.environ.get("COCO_TOKEN", "").encode(),)
        print(redact_text(f"{type(exc).__name__}: {exc}", sensitive), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
