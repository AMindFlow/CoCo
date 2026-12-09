"""Validated, local wakeup targets for asynchronous wave jobs."""
from contextlib import ExitStack, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile, TemporaryFile
from threading import Lock, Thread
import time
from typing import Protocol

from controller.errors import DeliveryError, require


class WakeupAdapter(Protocol):
    def validate(self, callback: dict) -> dict: ...

    def dispatch(self, callback: dict, message: str, payload: dict) -> dict: ...


_ADAPTERS: dict[str, WakeupAdapter] = {}
_SESSION_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}\Z")
_MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
_REASONING_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "ultra", "max"})
_LOOPBACK_WS = re.compile(r"ws://(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?\Z")
_WAKEUP_OUTPUT_READ_CAP = 65536
_ACTIVE_WRITER = re.compile(r"\balready\s+has\s+an\s+active\s+writer\b", re.I)
_BUSY = re.compile(
    r"\b(?:thread|session|conversation|turn)\b[^\n]{0,40}\b(?:busy|already\s+(?:running|active)|in\s+progress)\b"
    r"|\bactive\s+turn\b",
    re.I,
)


def _failure_reason(combined: str) -> str:
    if _ACTIVE_WRITER.search(combined):
        return "ACTIVE_WRITER_CONFLICT"
    if _BUSY.search(combined):
        return "SESSION_BUSY"
    return "WAKEUP_EXIT_NONZERO"


def _has_active_writer_lock(session_id: str) -> bool:
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        return False
    try:
        import fcntl
    except ImportError:
        return False
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        return False

    home_value = os.environ.get("CODEX_HOME", "")
    home = Path(home_value if home_value.strip() else os.path.expanduser("~/.codex"))
    if not home.is_absolute() or "\0" in str(home) or ".." in home.parts:
        return False
    uid = os.geteuid()
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        home_fd = os.open(home, flags | os.O_DIRECTORY)
        try:
            if os.fstat(home_fd).st_uid != uid:
                return False
            directory_fd = os.open("thread-writer-locks", flags | os.O_DIRECTORY, dir_fd=home_fd)
            try:
                if os.fstat(directory_fd).st_uid != uid:
                    return False
                fd = os.open(f"{session_id}.lock", flags | os.O_NONBLOCK, dir_fd=directory_fd)
                try:
                    info = os.fstat(fd)
                    if info.st_uid != uid or not stat.S_ISREG(info.st_mode):
                        return False
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return True
                finally:
                    os.close(fd)
            finally:
                os.close(directory_fd)
        finally:
            os.close(home_fd)
    except OSError:
        return False
    return False


def register_wakeup_adapter(name: str, adapter: WakeupAdapter) -> None:
    require(isinstance(name, str) and _SESSION_ID.fullmatch(name) and name not in _ADAPTERS,
            "INPUT_INVALID", "Wakeup adapter name must be valid and unregistered")
    _ADAPTERS[name] = adapter


def get_wakeup_adapter(name: str) -> WakeupAdapter:
    require(isinstance(name, str) and name in _ADAPTERS, "INPUT_INVALID", "Unknown wakeup harness")
    return _ADAPTERS[name]


def list_wakeup_adapters() -> tuple[str, ...]:
    return tuple(sorted(_ADAPTERS))


def validate_wakeup(callback: dict) -> dict:
    require(isinstance(callback, dict), "INPUT_INVALID", "callback must be an object")
    name = callback.get("harness")
    require(name == "codex" or "delivery_mode" not in callback,
            "INPUT_INVALID", "callback.delivery_mode is only supported by codex")
    return {**get_wakeup_adapter(name).validate(callback), "harness": name}


def dispatch_wakeup(callback: dict, message: str, *, payload: dict, on_update=None) -> dict:
    target = validate_wakeup(callback)
    name = target["harness"]
    adapter = get_wakeup_adapter(name)
    if isinstance(adapter, _SessionWakeup) and on_update is not None:
        def report(receipt):
            on_update({"harness": name, **receipt})

        receipt = adapter.dispatch(target, message, payload, report_update=report)
    else:
        receipt = adapter.dispatch(target, message, payload)
    return {"harness": name, **receipt}


def _local_remote(value):
    if not isinstance(value, str) or not value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return False
    if match := _LOOPBACK_WS.fullmatch(value):
        return match[1] is None or 0 < int(match[1]) <= 65535
    return bool(re.fullmatch(r"unix:///(?:[a-zA-Z0-9_.~/-]+)", value)
                and ".." not in Path(value.removeprefix("unix://")).parts)


@dataclass(frozen=True)
class _SessionWakeup:
    name: str

    def validate(self, callback):
        codex = self.name == "codex"
        field = "session_id" if codex else "conversation_id"
        allowed = {"harness", field} | (
            {"remote", "json", "model", "reasoning_effort", "delivery_mode"} if codex else {"session_id"}
        )
        require(callback.keys() <= allowed, "INPUT_INVALID", "Unsupported wakeup callback field")
        selected = callback.get(field, callback.get("session_id"))
        require(isinstance(selected, str) and selected != "auto" and _SESSION_ID.fullmatch(selected),
                "INPUT_INVALID", f"A valid {field} is required")
        if not codex and "conversation_id" in callback and "session_id" in callback:
            require(callback["session_id"] == selected, "INPUT_INVALID", "Conflicting conversation identifiers")
        target = {field: selected}
        if "delivery_mode" in callback:
            mode = callback["delivery_mode"]
            require(isinstance(mode, str) and mode in ("auto", "resume", "queue"),
                    "INPUT_INVALID", "callback.delivery_mode must be auto, resume, or queue")
            target["delivery_mode"] = mode
        if "remote" in callback:
            require(_local_remote(callback["remote"]), "INPUT_INVALID", "Wakeup remote must be a local Unix or loopback WebSocket address")
            target["remote"] = callback["remote"]
        if "json" in callback:
            require(type(callback["json"]) is bool, "INPUT_INVALID", "callback.json must be a boolean")
            target["json"] = callback["json"]
        if "model" in callback:
            require(isinstance(callback["model"], str) and _MODEL_ID.fullmatch(callback["model"]),
                    "INPUT_INVALID", "callback.model must be a valid model identifier")
            target["model"] = callback["model"]
        if "reasoning_effort" in callback:
            require(isinstance(callback["reasoning_effort"], str) and callback["reasoning_effort"] in _REASONING_EFFORTS,
                    "INPUT_INVALID", "callback.reasoning_effort must be a supported effort level")
            target["reasoning_effort"] = callback["reasoning_effort"]
        return target

    def dispatch(self, callback, message, payload, *, report_update=None):
        if self.name != "codex":
            return self._run(["agy", "--resume", callback["conversation_id"], "--output-format", "json", "-p", message],
                             None, on_failure=report_update)

        session = callback["session_id"]
        mode = callback.get("delivery_mode", "auto")
        remote_args = ["--remote", callback["remote"]] if "remote" in callback else []
        queue_argv = ["codex", "queue", *remote_args, "--thread", session, f"--message={message}", "--resume"]
        if mode == "queue":
            return {**self._run(queue_argv, None, delays=(None,), detach=False), "delivery_mode": "queue"}
        queue_first = mode == "auto" and ("remote" in callback or _has_active_writer_lock(session))
        if queue_first:
            queued = self._run(queue_argv, None, delays=(None,), detach=False)
            if queued["delivered"]:
                return {**queued, "delivery_mode": "queue", "strategy": "queue_first"}

        exec_args = []
        if "model" in callback:
            exec_args.extend(("-m", callback["model"]))
        if "reasoning_effort" in callback:
            exec_args.extend(("-c", f'model_reasoning_effort="{callback["reasoning_effort"]}"'))
        if callback.get("json"):
            exec_args.append("--json")
        exec_args.extend((session, "-"))
        update_lock = Lock()

        def on_update(receipt):
            if report_update is not None:
                with update_lock:
                    report_update(receipt)

        def recover(reason):
            if mode == "auto" and not queue_first:
                queued = self._run(queue_argv, None, delays=(None,), detach=False)
                if queued["delivered"]:
                    return {**queued, "delivery_mode": "queue", "fallback": "queue", "fallback_reason": reason}
            forked = self._run(["codex", "exec", "fork", "--skip-git-repo-check", *exec_args],
                               message, delays=(None,), on_failure=on_update)
            return {**forked, "fallback": "fork", "fallback_reason": reason}

        def on_resume_failure(failure):
            # Publish the fork PID before its watcher can report a failure.
            with update_lock:
                reason = failure["reason"]
                if reason == "ACTIVE_WRITER_CONFLICT":
                    recovered = recover(reason)
                    if recovered["delivered"]:
                        failure = {**recovered, "late_recovery": True}
                if report_update is not None:
                    report_update(failure)

        receipt = self._run(["codex", "exec", "resume", *remote_args, *exec_args], message,
                            short_active_writer_retry=True, on_failure=on_resume_failure)
        if receipt.get("reason") == "ACTIVE_WRITER_CONFLICT":
            return recover(receipt["reason"])
        return receipt

    @staticmethod
    def _exit_failure(proc, out_file, err_file):
        err_file.seek(0)
        out_file.seek(0)
        combined = b"\n".join((
            err_file.read(_WAKEUP_OUTPUT_READ_CAP),
            out_file.read(_WAKEUP_OUTPUT_READ_CAP),
        )).decode("utf-8", errors="replace")
        return {"delivered": False, "status": "FAILED", "exit_code": proc.returncode,
                "reason": _failure_reason(combined)}

    @staticmethod
    def _watch(proc, out_file, err_file, outputs, on_failure):
        try:
            if proc.wait() == 0:
                return
            failure = _SessionWakeup._exit_failure(proc, out_file, err_file)
        finally:
            outputs.close()
        if on_failure is not None:
            on_failure({**failure, "detached": True, "pid": proc.pid, "late_failure": True})

    @staticmethod
    def _run(argv, stdin, *, delays=(0.5, 1.5, 3.0, 5.0, None), short_active_writer_retry=False,
             detach=True, on_failure=None):
        env = {key: value for key, value in os.environ.items()
               if key in {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "CODEX_HOME"}}
        wait_timeout = 2.5 if detach else 15.0
        active_writer_retried = False
        for delay in delays:
            proc = None
            try:
                with ExitStack() as outputs:
                    out_file = outputs.enter_context(TemporaryFile(mode="w+b"))
                    err_file = outputs.enter_context(TemporaryFile(mode="w+b"))
                    with ExitStack() as inputs:
                        stdin_target = subprocess.DEVNULL
                        if stdin is not None:
                            in_file = inputs.enter_context(TemporaryFile(mode="w+b"))
                            in_file.write(stdin.encode("utf-8"))
                            in_file.flush()
                            in_file.seek(0)
                            stdin_target = in_file
                        proc = subprocess.Popen(
                            argv, stdin=stdin_target,
                            stdout=out_file, stderr=err_file, env=env, start_new_session=True,
                        )
                    try:
                        proc.wait(timeout=wait_timeout)
                    except subprocess.TimeoutExpired:
                        if not detach:
                            raise
                        owned_outputs = outputs.pop_all()
                        try:
                            Thread(target=_SessionWakeup._watch, daemon=True,
                                   args=(proc, out_file, err_file, owned_outputs, on_failure)).start()
                        except RuntimeError as error:
                            owned_outputs.close()
                            raise OSError("Could not start wakeup watcher") from error
                        return {"delivered": True, "status": "DELIVERED", "detached": True, "pid": proc.pid}
                    if proc.returncode == 0:
                        return {"delivered": True, "status": "DELIVERED"}
                    failure = _SessionWakeup._exit_failure(proc, out_file, err_file)
            except (OSError, subprocess.TimeoutExpired):
                if proc is not None and proc.poll() is None:
                    with suppress(OSError):
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                return {"delivered": False, "status": "FAILED", "reason": "WAKEUP_EXEC_FAILED"}
            reason = failure["reason"]
            if delay is not None and short_active_writer_retry and reason == "ACTIVE_WRITER_CONFLICT":
                if active_writer_retried:
                    delay = None
                else:
                    active_writer_retried = True
                    delay = 0.5
            if delay is None or reason == "WAKEUP_EXIT_NONZERO":
                return failure
            time.sleep(delay)


class _FileSignal:
    def validate(self, callback):
        require(callback.keys() == {"harness", "signal_path"}, "INPUT_INVALID", "file_signal requires signal_path")
        value = callback["signal_path"]
        require(isinstance(value, str) and "\0" not in value and Path(value).is_absolute()
                and ".." not in Path(value).parts and Path(value).name,
                "INPUT_INVALID", "signal_path must be an absolute file path without traversal")
        return {"signal_path": value}

    def dispatch(self, callback, message, payload):
        path = Path(callback["signal_path"])
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({**payload, "message": message}, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                return {"delivered": False, "status": "FAILED", "reason": "SIGNAL_PATH_OCCUPIED"}
        except OSError:
            return {"delivered": False, "status": "FAILED", "reason": "SIGNAL_WRITE_FAILED"}
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink()
        return {"delivered": True, "status": "DELIVERED"}


register_wakeup_adapter("codex", _SessionWakeup("codex"))
register_wakeup_adapter("agy", _SessionWakeup("agy"))
register_wakeup_adapter("file_signal", _FileSignal())
