"""Validated, local wakeup targets for asynchronous wave jobs."""
from collections.abc import Mapping
from contextlib import ExitStack, suppress
from dataclasses import dataclass
import base64
import errno
import fcntl
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
from tempfile import NamedTemporaryFile, TemporaryFile
from threading import Lock, Thread
import time
from typing import Protocol
from urllib.parse import urlsplit

from controller.errors import DeliveryError, require


class WakeupAdapter(Protocol):
    def validate(self, callback: dict) -> dict: ...

    def dispatch(self, callback: dict, message: str, payload: dict) -> dict: ...


_ADAPTERS: dict[str, WakeupAdapter] = {}
_SESSION_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}\Z")
_MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
_REASONING_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "ultra", "max"})
_LOOPBACK_WS = re.compile(r"ws://(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?\Z")
_LOOPBACK_HTTP = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]{1,5})\Z")
_WAKEUP_OUTPUT_READ_CAP = 65536
_WAKEUP_ENV_KEYS = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "NODE_USE_ENV_PROXY", "GRPC_PROXY", "grpc_proxy",
    "USER", "LOGNAME", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
    "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "CODEX_HOME", "DSH_HOME",
})
_AGY_BUSY_STATES = frozenset({"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"})
_SESSION_MUTEX = Lock()
_ACTIVE_SESSION_LOCKS: set[tuple[str, str]] = set()


def _session_lock_path(harness: str, session_id: str) -> Path:
    lock_root = Path(os.environ.get("TMPDIR") or "/tmp") / f"coco-wakeup-locks-{os.geteuid()}"
    lock_root.mkdir(mode=0o700, exist_ok=True)
    digest = hashlib.sha256(f"{harness}:{session_id}".encode("utf-8")).hexdigest()
    return lock_root / f"{digest}.lock"


def _acquire_session_lock(harness: str, session_id: str) -> tuple[ExitStack, int] | None:
    key = (harness, session_id)
    with _SESSION_MUTEX:
        if key in _ACTIVE_SESSION_LOCKS:
            return None
        _ACTIVE_SESSION_LOCKS.add(key)
    hold = ExitStack()
    hold.callback(lambda: _release_session_key(key))
    try:
        lock_path = _session_lock_path(harness, session_id)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        stream = hold.enter_context(os.fdopen(fd, "r+b"))
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            hold.close()
            return None
    except BaseException:
        hold.close()
        raise
    return hold, stream.fileno()


def _release_session_key(key: tuple[str, str]) -> None:
    with _SESSION_MUTEX:
        _ACTIVE_SESSION_LOCKS.discard(key)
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


def _configured_home(env: Mapping[str, str], key: str, default: str) -> Path:
    configured = env.get(key, "").strip()
    return Path(configured).expanduser() if configured else Path(env.get("HOME") or Path.home()) / default


def _codex_remote(env: Mapping[str, str]) -> str | None:
    if remote := env.get("CODEX_REMOTE", "").strip():
        return remote if _local_remote(remote) else None
    try:
        home = _configured_home(env, "CODEX_HOME", ".codex")
        if ".." in home.parts:
            return None
        uid = os.geteuid()
        directory = home.resolve() / "app-server-control"
        sock = directory / "app-server-control.sock"
        dir_info, sock_info = directory.lstat(), sock.lstat()
        if (dir_info.st_uid != uid or not stat.S_ISDIR(dir_info.st_mode)
                or sock_info.st_uid != uid):
            return None
        endpoint = sock.resolve()
        endpoint_info = endpoint.stat()
        if endpoint_info.st_uid != uid or not stat.S_ISSOCK(endpoint_info.st_mode):
            return None
        candidate = f"unix://{endpoint}"
        if not _local_remote(candidate):
            return None
        # A datagram probe detects a stale path without opening a stream on a live server.
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as probe:
            if probe.connect_ex(str(endpoint)) in {0, errno.EPROTOTYPE}:
                return candidate
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _dsh_session(env: Mapping[str, str]) -> str | None:
    if not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
        return None
    flags = os.O_RDONLY | os.O_NOFOLLOW
    uid = os.geteuid()
    latest = None
    try:
        location = _configured_home(env, "DSH_HOME", ".dsh")
        with ExitStack() as directories:
            home_fd = os.open(location, flags | os.O_DIRECTORY)
            directories.callback(os.close, home_fd)
            sessions_fd = os.open("sessions", flags | os.O_DIRECTORY, dir_fd=home_fd)
            directories.callback(os.close, sessions_fd)
            if any(os.fstat(fd).st_uid != uid for fd in (home_fd, sessions_fd)):
                return None
            for name in os.listdir(sessions_fd):
                if not name.endswith(".jsonl"):
                    continue
                try:
                    fd = os.open(name, flags | os.O_NONBLOCK, dir_fd=sessions_fd)
                    with os.fdopen(fd, "rb") as stream:
                        info = os.fstat(stream.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid:
                            continue
                        order = info.st_mtime_ns, name
                        if latest and order <= latest[0]:
                            continue
                        line = stream.readline(_WAKEUP_OUTPUT_READ_CAP)
                    try:
                        event = json.loads(line)
                    except (ValueError, RecursionError):
                        event = {}
                    session = event.get("sessionId") if isinstance(event, dict) else None
                    if not isinstance(session, str) or not _SESSION_ID.fullmatch(session):
                        session = name.removesuffix(".jsonl")
                    if _SESSION_ID.fullmatch(session):
                        latest = order, session
                except OSError:
                    continue
    except (OSError, ValueError, RuntimeError):
        return None
    return latest[1] if latest else None


def _agy_ls_address(env: Mapping[str, str]) -> str | None:
    address = env.get("ANTIGRAVITY_LS_ADDRESS", "").strip().removeprefix("http://")
    match = _LOOPBACK_HTTP.fullmatch(address)
    return address if match and 0 < int(match[1]) <= 65535 else None


def _canonical_agy_endpoint(env: Mapping[str, str]) -> tuple[str, int] | None:
    address = _agy_ls_address(env)
    if not address:
        return None
    endpoint = urlsplit(f"http://{address}")
    host = "127.0.0.1" if endpoint.hostname in {"localhost", "127.0.0.1"} else endpoint.hostname
    return (host, endpoint.port) if host and endpoint.port else None


def _agy_conversation_rpc(method: str, params: dict, env: Mapping[str, str]) -> dict:
    address = _agy_ls_address(env)
    if not address:
        return {}
    headers = {"Content-Type": "application/json", "Connect-Protocol-Version": "1"}
    if token := env.get("ANTIGRAVITY_CSRF_TOKEN"):
        headers["x-antigravity-csrf-token"] = token
    endpoint = urlsplit(f"http://{address}")
    host = "127.0.0.1" if endpoint.hostname == "localhost" else endpoint.hostname
    connection = HTTPConnection(host, endpoint.port, timeout=1.5)
    try:
        connection.request("POST", f"/product.v1.ConversationService/{method}", json.dumps(params), headers)
        with connection.getresponse() as response:
            if response.status == 200:
                result = json.loads(response.read(_WAKEUP_OUTPUT_READ_CAP))
                if isinstance(result, dict):
                    return result
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    finally:
        connection.close()
    return {}


def inspect_agy_conversation_state(conversation_id: str, *, env: Mapping[str, str] | None = None) -> str | None:
    result = _agy_conversation_rpc("GetConversation", {"conversationId": conversation_id},
                                   os.environ if env is None else env)
    state = result.get("state")
    state = state.get("runState") if isinstance(state, dict) else result.get("runState")
    return state if state in (_AGY_BUSY_STATES | {"RUN_STATE_IDLE"}) else None


def discover_harness_session(harness: str, *, workspace: str | None = None,
                             env: Mapping[str, str] | None = None) -> dict | None:
    """Discover a calling session and any locally configured control endpoint."""
    env = os.environ if env is None else env
    target = {}
    field = "session_id"
    if harness == "agy":
        field = "conversation_id"
        session = env.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        if address := _agy_ls_address(env):
            target["remote"] = f"http://{address}"
        if not session:
            result = _agy_conversation_rpc("ListConversations", {}, env)
            conversations = result.get("conversations")
            top = conversations[0] if isinstance(conversations, list) and conversations else None
            session = (top.get("id") or top.get("conversationId")) if isinstance(top, dict) else None
    elif harness == "dsh":
        session = env.get("DSH_SESSION_ID", "").strip() or _dsh_session(env)
    elif harness == "codex":
        session = env.get("CODEX_THREAD_ID", "").strip() or env.get("CODEX_SESSION_ID", "").strip()
        if remote := _codex_remote(env):
            target["remote"] = remote
    else:
        return None
    if isinstance(session, str) and session != "auto" and _SESSION_ID.fullmatch(session):
        target[field] = session
        if harness == "agy":
            model = env.get("ANTIGRAVITY_MODEL", "").strip()
            if model and _MODEL_ID.fullmatch(model):
                target["model"] = model
    def _leaks_secret(field_name: str, value: str) -> bool:
        for key, secret in env.items():
            if not secret:
                continue
            if key in {"COCO_TOKEN", "ANTIGRAVITY_CSRF_TOKEN"}:
                if secret in value:
                    return True
            elif key.endswith("_API_KEY"):
                if field_name != "remote" or len(secret) >= 8:
                    if secret in value:
                        return True
                elif value == secret:
                    return True
        return False

    target = {key: value for key, value in target.items() if not _leaks_secret(key, value)}
    return target or None


def resolve_wakeup_callback(callback: dict, *, workspace: str | None = None,
                            env: Mapping[str, str] | None = None) -> dict:
    harness = callback.get("harness")
    session_fields = [field for field in ("session_id", "conversation_id") if callback.get(field) == "auto"]
    remote_auto = callback.get("remote") == "auto"
    infer_remote = harness in {"codex", "agy"} and session_fields and "remote" not in callback
    if not session_fields and not remote_auto:
        return dict(callback)
    discovered = discover_harness_session(harness, workspace=workspace, env=env) or {}
    resolved = dict(callback)
    for field in session_fields:
        session = discovered.get("session_id") or discovered.get("conversation_id")
        if not session:
            raise DeliveryError("INPUT_INVALID", "No calling session ID is available for this wakeup harness",
                                details={"field_path": f"/callback/{field}"})
        resolved[field] = session
    if harness == "agy" and "model" not in resolved and (model := discovered.get("model")):
        resolved["model"] = model
    if remote_auto or infer_remote:
        if remote := discovered.get("remote"):
            resolved["remote"] = remote
        elif remote_auto:
            if harness == "codex" and callback.get("delivery_mode", "auto") != "steer":
                resolved.pop("remote", None)
            else:
                raise DeliveryError("INPUT_INVALID", "No local control endpoint is available for this wakeup harness",
                                    details={"field_path": "/callback/remote"})
    return resolved


_RPC_MAX_MESSAGE = 4 * 1024 * 1024
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class _CodexRemoteRpc:
    def __init__(self, connection: socket.socket, deadline: float):
        self.connection = connection
        self.deadline = deadline
        self.buffer = bytearray()
        self.websocket = False
        self.request_id = 0

    def _set_timeout(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Codex control request timed out")
        self.connection.settimeout(remaining)

    def _receive(self):
        self._set_timeout()
        chunk = self.connection.recv(65536)
        if not chunk:
            raise EOFError("Codex control endpoint closed")
        self.buffer.extend(chunk)

    def _read(self, count):
        while len(self.buffer) < count:
            self._receive()
        value = bytes(self.buffer[:count])
        del self.buffer[:count]
        return value

    def _read_until(self, delimiter, limit):
        while (end := self.buffer.find(delimiter)) < 0 and len(self.buffer) <= limit:
            self._receive()
        if end < 0 or end > limit:
            raise ValueError("Oversized Codex control message")
        return self._read(end + len(delimiter))[:-len(delimiter)]

    def _send(self, payload):
        self._set_timeout()
        self.connection.sendall(payload)

    def upgrade(self, endpoint):
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest())
        self._send((f"GET {endpoint.path or '/'} HTTP/1.1\r\nHost: {endpoint.netloc}\r\n"
                    "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
                    f"Sec-WebSocket-Key: {key}\r\n\r\n").encode("ascii"))
        status, *fields = self._read_until(b"\r\n\r\n", 16384).split(b"\r\n")
        headers = {}
        for line in fields:
            name, separator, value = line.partition(b":")
            if not separator:
                raise ValueError("Invalid WebSocket response header")
            headers[name.lower()] = value.strip()
        if (status.split()[:2] != [b"HTTP/1.1", b"101"] or headers.get(b"sec-websocket-accept") != expected
                or headers.get(b"upgrade", b"").lower() != b"websocket"
                or b"upgrade" not in [part.strip() for part in headers.get(b"connection", b"").lower().split(b",")]):
            raise ValueError("Invalid WebSocket upgrade response")
        self.websocket = True

    def _send_frame(self, opcode, payload):
        length = len(payload)
        header = bytes((0x80 | opcode, 0x80 | (length if length < 126 else 126 if length < 65536 else 127)))
        if length >= 126:
            header += length.to_bytes(2 if length < 65536 else 8, "big")
        mask = os.urandom(4)
        self._send(header + mask + bytes(value ^ mask[index % 4] for index, value in enumerate(payload)))

    def _read_text(self):
        if not self.websocket:
            return self._read_until(b"\n", _RPC_MAX_MESSAGE)
        chunks = bytearray()
        fragmented = False
        while True:
            first, second = self._read(2)
            final, opcode = bool(first & 0x80), first & 0x0F
            length = second & 0x7F
            if first & 0x70 or second & 0x80 or (opcode >= 8 and (not final or length > 125)):
                raise ValueError("Invalid WebSocket frame")
            if length in (126, 127):
                length = int.from_bytes(self._read(2 if length == 126 else 8), "big")
            if len(chunks) + length > _RPC_MAX_MESSAGE:
                raise ValueError("Oversized WebSocket message")
            payload = self._read(length)
            if opcode == 8:
                self._send_frame(8, payload)
                raise EOFError("Codex WebSocket closed")
            if opcode == 9:
                self._send_frame(10, payload)
                continue
            if opcode == 10:
                continue
            if opcode != (0 if fragmented else 1):
                raise ValueError("Expected WebSocket text")
            chunks.extend(payload)
            if final:
                return bytes(chunks)
            fragmented = True

    def _message(self, method, params, **fields):
        payload = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, **fields}).encode("utf-8")
        if self.websocket:
            self._send_frame(1, payload)
        else:
            self._send(payload + b"\n")

    def notify(self, method, params):
        self._message(method, params)

    def request(self, method, params):
        self.request_id += 1
        self._message(method, params, id=self.request_id)
        while True:
            self._set_timeout()
            response = json.loads(self._read_text().decode("utf-8"))
            if isinstance(response, dict) and "method" not in response and response.get("id") == self.request_id:
                return response


def _steer_codex(remote, session, message):
    deadline = time.monotonic() + 3.0
    steer_sent = False
    try:
        with ExitStack() as resources:
            if remote.startswith("unix://"):
                connection = resources.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
                connection.settimeout(3.0)
                connection.connect(remote.removeprefix("unix://"))
                rpc = _CodexRemoteRpc(connection, deadline)
            else:
                endpoint = urlsplit(remote)
                port = endpoint.port or 80
                if endpoint.hostname == "localhost":
                    try:
                        connection = socket.create_connection(("127.0.0.1", port), timeout=3.0)
                    except OSError:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise
                        connection = socket.create_connection(("::1", port), timeout=remaining)
                else:
                    connection = socket.create_connection((endpoint.hostname, port), timeout=3.0)
                resources.enter_context(connection)
                rpc = _CodexRemoteRpc(connection, deadline)
                rpc.upgrade(endpoint)
            response = rpc.request("initialize", {"clientInfo": {"name": "coco", "version": "1.0.0"}})
            if "error" in response:
                return None, "STEER_UNAVAILABLE"
            rpc.notify("initialized", {})
            response = rpc.request("thread/turns/list", {"threadId": session, "limit": 5,
                                                        "itemsView": "notLoaded", "sortDirection": "desc"})
            result = response.get("result")
            turns = result.get("data") if isinstance(result, dict) else None
            if not isinstance(turns, list) and isinstance(result, dict):
                turns = result.get("turns")
            if not isinstance(turns, list):
                response = rpc.request("thread/read", {"threadId": session, "includeTurns": True})
                result = response.get("result") or {}
                thread = result.get("thread") if isinstance(result, dict) else None
                turns = thread.get("turns") if isinstance(thread, dict) else None
                if not isinstance(turns, list):
                    return None, "STEER_UNAVAILABLE"
            turn_id = next((turn["id"] for turn in turns if isinstance(turn, dict)
                            and turn.get("status") == "inProgress" and isinstance(turn.get("id"), str)
                            and _SESSION_ID.fullmatch(turn["id"])), None)
            if not turn_id:
                return None, "NO_ACTIVE_TURN"
            steer_sent = True
            response = rpc.request("turn/steer", {"threadId": session, "expectedTurnId": turn_id,
                                                  "input": [{"type": "text", "text": message}]})
            result = response.get("result")
            returned_id = result.get("turnId") if isinstance(result, dict) else None
            if isinstance(returned_id, str) and _SESSION_ID.fullmatch(returned_id):
                return returned_id, None
            err_blob = json.dumps(response.get("error")).lower()
            if "activeturnnotsteerable" in err_blob:
                return None, "TURN_NOT_STEERABLE"
            if any(marker in err_blob for marker in ("noactiveturn", "no active turn", "expectedturnid", "turn mismatch", "turn not active", "turn completed")):
                return None, "NO_ACTIVE_TURN"
            return None, "STEER_FAILED" if "error" in response else "STEER_UNCONFIRMED"
    except (OSError, EOFError, ValueError, RecursionError):
        return None, "STEER_UNCONFIRMED" if steer_sent else "STEER_UNAVAILABLE"


@dataclass(frozen=True)
class _SessionWakeup:
    name: str

    def validate(self, callback):
        field = "conversation_id" if self.name == "agy" else "session_id"
        alias = "session_id" if field == "conversation_id" else "conversation_id"
        allowed = {"harness", field, alias, "remote", "delivery_mode"}
        if self.name in {"codex", "agy"}:
            allowed.update({"model", "reasoning_effort"})
        if self.name == "codex":
            allowed.add("json")
        require(callback.keys() <= allowed, "INPUT_INVALID", "Unsupported wakeup callback field")
        selected = callback.get(field, callback.get(alias))
        require(isinstance(selected, str) and selected != "auto" and _SESSION_ID.fullmatch(selected),
                "INPUT_INVALID", f"A valid {field} is required")
        if field in callback and alias in callback:
            require(callback[alias] == selected, "INPUT_INVALID", "Conflicting conversation identifiers")
        target = {field: selected}
        if "delivery_mode" in callback:
            mode = callback["delivery_mode"]
            require(isinstance(mode, str) and mode in ("auto", "steer", "queue", "resume"),
                    "INPUT_INVALID", "callback.delivery_mode must be auto, steer, queue, or resume")
            target["delivery_mode"] = mode
        if "remote" in callback:
            remote = callback["remote"]
            agy_http = (self.name == "agy" and isinstance(remote, str) and remote.startswith("http://")
                        and _agy_ls_address({"ANTIGRAVITY_LS_ADDRESS": remote}) == remote.removeprefix("http://"))
            require(_local_remote(remote) or agy_http, "INPUT_INVALID", "Wakeup remote must be a local endpoint")
            target["remote"] = remote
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
        mode = callback.get("delivery_mode", "auto")
        if self.name in {"dsh", "agy"}:
            if self.name == "dsh":
                if mode == "steer":
                    return {"delivered": False, "status": "FAILED", "delivery_mode": "steer",
                            "reason": "STEER_UNAVAILABLE"}
                session_key = callback["session_id"]
                try:
                    acquired = _acquire_session_lock(self.name, session_key)
                except OSError:
                    return {"delivered": False, "status": "FAILED", "reason": "WAKEUP_EXEC_FAILED",
                            "capability_tier": "resume"}
                if acquired is None:
                    return {"delivered": False, "status": "FAILED", "reason": "SESSION_BUSY",
                            "capability_tier": "resume"}
                session_lock, session_lock_fd = acquired
                argv = ["dsh", "--profile", "headless", "--json", "--session-id", session_key,
                        "--approval-policy", "never", message]
            else:
                session = callback["conversation_id"]
                if "remote" in callback:
                    configured = _canonical_agy_endpoint(os.environ)
                    requested = _canonical_agy_endpoint({"ANTIGRAVITY_LS_ADDRESS": callback["remote"]})
                    inspect_env = {**os.environ, "ANTIGRAVITY_LS_ADDRESS": callback["remote"]}
                    if configured is None or requested != configured:
                        inspect_env.pop("ANTIGRAVITY_CSRF_TOKEN", None)
                else:
                    inspect_env = None
                if mode == "steer":
                    state = inspect_agy_conversation_state(session, env=inspect_env)
                    reason = ("TURN_NOT_STEERABLE" if state in _AGY_BUSY_STATES
                              else "NO_ACTIVE_TURN" if state == "RUN_STATE_IDLE" else "STEER_UNAVAILABLE")
                    return {"delivered": False, "status": "FAILED", "delivery_mode": "steer",
                            "reason": reason}
                try:
                    acquired = _acquire_session_lock(self.name, session)
                except OSError:
                    return {"delivered": False, "status": "FAILED", "reason": "WAKEUP_EXEC_FAILED",
                            "capability_tier": "resume"}
                if acquired is None:
                    return {"delivered": False, "status": "FAILED", "reason": "SESSION_BUSY",
                            "capability_tier": "resume"}
                session_lock, session_lock_fd = acquired
                try:
                    state = inspect_agy_conversation_state(session, env=inspect_env)
                    if state in _AGY_BUSY_STATES and mode in {"auto", "queue"}:
                        for delay in (0.15, 0.3, 0.5, 1.0):
                            time.sleep(delay)
                            if inspect_agy_conversation_state(session, env=inspect_env) == "RUN_STATE_IDLE":
                                break
                        else:
                            session_lock.close()
                            return {"delivered": False, "status": "FAILED", "reason": "SESSION_BUSY"}
                    argv = ["agy"]
                    if "model" in callback:
                        argv.extend(("--model", callback["model"]))
                    if "reasoning_effort" in callback:
                        argv.extend(("--effort", callback["reasoning_effort"]))
                    argv.extend(("--resume", session, "--output-format", "json", "-p", message))
                except BaseException:
                    session_lock.close()
                    raise

            def report_resume_failure(receipt):
                report_update({**receipt, "capability_tier": "resume"})

            receipt = self._run(argv, None, on_failure=report_resume_failure if report_update else None,
                                session_lock=session_lock, session_lock_fd=session_lock_fd)
            return {**receipt, "capability_tier": "resume"}

        session = callback["session_id"]
        remote = callback.get("remote")
        remote_args = ["--remote", callback["remote"]] if "remote" in callback else []
        queue_argv = ["codex", "queue", *remote_args, "--thread", session, f"--message={message}", "--resume"]

        def queue():
            return {**self._run(queue_argv, None, delays=(None,), detach=False),
                    "delivery_mode": "queue", "capability_tier": "queue"}

        if mode == "queue":
            return queue()
        if mode == "steer" or (mode == "auto" and remote):
            turn_id, reason = _steer_codex(remote, session, message) if remote else (None, "STEER_UNAVAILABLE")
            if turn_id:
                return {"delivered": True, "status": "DELIVERED", "delivery_mode": "steer",
                        "capability_tier": "steer", "steered_turn_id": turn_id}
            if mode == "steer" or reason in {"STEER_FAILED", "STEER_UNCONFIRMED"}:
                return {"delivered": False, "status": "FAILED", "delivery_mode": "steer", "reason": reason}
        queue_first = mode == "auto" and (remote or _has_active_writer_lock(session))
        if queue_first:
            queued = queue()
            if queued["delivered"]:
                return {**queued, "strategy": "queue_first"}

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
                    report_update({**receipt, "capability_tier": "resume"})

        def recover(reason):
            if mode == "auto" and not queue_first:
                queued = queue()
                if queued["delivered"]:
                    return {**queued, "fallback": "queue", "fallback_reason": reason}
            forked = self._run(["codex", "exec", "fork", "--skip-git-repo-check", *exec_args],
                               message, delays=(None,), on_failure=on_update)
            return {**forked, "capability_tier": "resume", "fallback": "fork", "fallback_reason": reason}

        def on_resume_failure(failure):
            # Publish the fork PID before its watcher can report a failure.
            with update_lock:
                reason = failure["reason"]
                if reason == "ACTIVE_WRITER_CONFLICT":
                    recovered = recover(reason)
                    if recovered["delivered"]:
                        failure = {**recovered, "late_recovery": True}
                if report_update is not None:
                    report_update({"capability_tier": "resume", **failure})

        receipt = self._run(["codex", "exec", "resume", *remote_args, *exec_args], message,
                            short_active_writer_retry=True, on_failure=on_resume_failure)
        if receipt.get("reason") == "ACTIVE_WRITER_CONFLICT":
            return recover(receipt["reason"])
        return {**receipt, "capability_tier": "resume"}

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
             detach=True, on_failure=None, session_lock=None, session_lock_fd=None):
        env = {key: value for key, value in os.environ.items() if key in _WAKEUP_ENV_KEYS}
        wait_timeout = 2.5 if detach else 15.0
        active_writer_retried = False
        inherited_fds = (session_lock_fd,) if session_lock_fd is not None else ()
        try:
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
                                pass_fds=inherited_fds,
                            )
                        try:
                            proc.wait(timeout=wait_timeout)
                        except subprocess.TimeoutExpired:
                            if not detach:
                                raise
                            if session_lock is not None:
                                outputs.callback(session_lock.close)
                                session_lock = None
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
        finally:
            if session_lock is not None:
                session_lock.close()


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
register_wakeup_adapter("dsh", _SessionWakeup("dsh"))
register_wakeup_adapter("file_signal", _FileSignal())
