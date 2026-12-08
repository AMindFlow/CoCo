"""Validated, local wakeup targets for asynchronous wave jobs."""
from contextlib import ExitStack, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile, TemporaryFile
from threading import Thread
import time
from typing import Protocol

from controller.errors import DeliveryError, require


class WakeupAdapter(Protocol):
    def validate(self, callback: dict) -> dict: ...

    def dispatch(self, callback: dict, message: str, payload: dict) -> dict: ...


_ADAPTERS: dict[str, WakeupAdapter] = {}
_SESSION_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}\Z")
_LOOPBACK_WS = re.compile(r"ws://(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?\Z")
_WAKEUP_OUTPUT_READ_CAP = 65536
_BUSY = re.compile(
    r"\b(?:thread|session|conversation|turn)\b[^\n]{0,40}\b(?:busy|already\s+(?:running|active)|in\s+progress)\b"
    r"|\bactive\s+turn\b",
    re.I,
)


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
    return {**get_wakeup_adapter(name).validate(callback), "harness": name}


def dispatch_wakeup(callback: dict, message: str, *, payload: dict) -> dict:
    target = validate_wakeup(callback)
    name = target["harness"]
    return {"harness": name, **get_wakeup_adapter(name).dispatch(target, message, payload)}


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
        allowed = {"harness", field} | ({"remote", "json"} if codex else {"session_id"})
        require(callback.keys() <= allowed, "INPUT_INVALID", "Unsupported wakeup callback field")
        selected = callback.get(field, callback.get("session_id"))
        require(isinstance(selected, str) and selected != "auto" and _SESSION_ID.fullmatch(selected),
                "INPUT_INVALID", f"A valid {field} is required")
        if not codex and "conversation_id" in callback and "session_id" in callback:
            require(callback["session_id"] == selected, "INPUT_INVALID", "Conflicting conversation identifiers")
        target = {field: selected}
        if "remote" in callback:
            require(_local_remote(callback["remote"]), "INPUT_INVALID", "Wakeup remote must be a local Unix or loopback WebSocket address")
            target["remote"] = callback["remote"]
        if "json" in callback:
            require(type(callback["json"]) is bool, "INPUT_INVALID", "callback.json must be a boolean")
            target["json"] = callback["json"]
        return target

    def dispatch(self, callback, message, payload):
        if self.name == "codex":
            argv = ["codex", "exec", "resume"]
            if "remote" in callback:
                argv.extend(("--remote", callback["remote"]))
            if callback.get("json"):
                argv.append("--json")
            argv.extend((callback["session_id"], "-"))
            stdin = message
        else:
            argv = ["agy", "--resume", callback["conversation_id"], "--output-format", "json", "-p", message]
            stdin = None
        return self._run(argv, stdin)

    @staticmethod
    def _run(argv, stdin):
        env = {key: value for key, value in os.environ.items()
               if key in {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "CODEX_HOME"}}
        for delay in (0.5, 1.5, 3.0, 5.0, None):
            proc = None
            try:
                # Keep child stdin/output valid after the parent closes its handles.
                with ExitStack() as stack:
                    out_file = stack.enter_context(TemporaryFile(mode="w+b"))
                    err_file = stack.enter_context(TemporaryFile(mode="w+b"))
                    if stdin is not None:
                        in_file = stack.enter_context(TemporaryFile(mode="w+b"))
                        in_file.write(stdin.encode("utf-8"))
                        in_file.flush()
                        in_file.seek(0)
                        stdin_target = in_file
                    else:
                        stdin_target = subprocess.DEVNULL
                    proc = subprocess.Popen(
                        argv, stdin=stdin_target,
                        stdout=out_file, stderr=err_file, env=env, start_new_session=True,
                    )
                    try:
                        proc.wait(timeout=2.5)
                    except subprocess.TimeoutExpired:
                        Thread(target=proc.wait, daemon=True).start()
                        return {"delivered": True, "status": "DELIVERED", "detached": True, "pid": proc.pid}
                    if proc.returncode == 0:
                        return {"delivered": True, "status": "DELIVERED"}
                    err_file.seek(0)
                    out_file.seek(0)
                    combined = b"\n".join((
                        err_file.read(_WAKEUP_OUTPUT_READ_CAP),
                        out_file.read(_WAKEUP_OUTPUT_READ_CAP),
                    )).decode("utf-8", errors="replace")
            except OSError:
                if proc is not None and proc.poll() is None:
                    with suppress(OSError):
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                return {"delivered": False, "status": "FAILED", "reason": "WAKEUP_EXEC_FAILED"}
            if delay is None or not _BUSY.search(combined):
                return {"delivered": False, "status": "FAILED", "exit_code": proc.returncode}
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
