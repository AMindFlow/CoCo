"""Independent Test Oracle for CoCo M22: COCO-BETA-R83 through COCO-BETA-R86.

Derived strictly from `docs/specs/spike/m22-multi-harness-wakeup-and-ergonomics.md`,
`docs/workflow/codex-harness-notes.md`, and public adapter, controller, daemon,
CLI, MCP facade, and UI probe contracts.

EXPECTED_RED before M22 implementation. Uses synthetic local CLI binaries, real
Controller SQLite stores, real Git repositories and worktrees, real Runner and
Daemon execution, real local Unix domain sockets, real loopback RFC 6455
WebSocket and HTTP servers, real `node --test` isolated verifications, and real
macOS Swift WebKit `coco-ui-probe` rendering (with zero external network or paid
LLM calls).

No production files, docs, skills, or existing test files are modified.

AC Coverage Map:
1. COCO-BETA-R83 (`adapters/cli_harnesses.py`, `adapters/wakeup_harnesses.py`,
   `controller/core.py`, `controller/intent.py`, `controller/resources.py`,
   `cli/main.py`, `mcp_facade.py`):
   - `dsh_headless` real Runner execution (read-only analysis vs code change):
     `argv[:4] == [binary, "--profile", "headless", "--json"]`, `argv[-1] == prompt`,
     `--permission-mode read-only|workspace-write --approval-policy never`,
     no unknown `--model`/`--effort` flags passed to `dsh` while recording
     `requested_model`/`requested_effort` and live-streaming `progress.json`
     (`adapter="dsh_headless"`, `conversation_id=sessionId`, `step_type`),
     same-worktree `task.retry` `--session-id <id>` resumption + fallback to
     fresh session on failure, and non-zero exit secret sanitization (`<= 240`
     chars detail).
   - `wave.acquire(caller_harness="dsh")` returns `dsh`-specific
     `native_launch_hint` (`tool="subagent"`, `isolation.provider="spawn"`).
   - `harness.probe` for `codex` accepts both `0.174.0` and `0.175.0` as
     `version_status="verified"` (preserving `dsh 0.2.2-rc.5` / `0.3.0`).
   - `discover_harness_session` and `resolve_wakeup_callback` in
     `adapters/wakeup_harnesses.py` (wired into both `cli/main.py` and
     `mcp_facade.py`): resolves `agy` (`ANTIGRAVITY_CONVERSATION_ID` + loopback
     `ANTIGRAVITY_LS_ADDRESS` `ConversationService/ListConversations` without
     echoing `ANTIGRAVITY_CSRF_TOKEN`), `dsh` (`DSH_SESSION_ID` +
     `$DSH_HOME/sessions` latest JSONL file with `O_NOFOLLOW`), and `codex`
     (`CODEX_THREAD_ID`).
   - `codex_app_server` first-class adapter (`ADAPTERS` +
     `HARNESS_FAMILY_ALIASES["codex_app_server"] == "codex"`): real Runner
     JSON-RPC 2.0 `app-server --stdio` forkless sequence (`initialize` with
     `clientInfo.name == "vscode"` -> `initialized` -> `thread/start` with
     `ephemeral=False`, NO `thread/fork` -> optional `thread/name/set` ->
     `turn/start`), live `progress.json` streaming (`adapter="codex_app_server"`,
     `conversation_id=threadId`), output/git-commit harvesting, and
     `thread/resume` on same-worktree retry with fallback to `thread/start`.
   - `_run_codex_exec` live `progress.json` streaming (`adapter="codex_exec"`,
     `conversation_id=thread_id`).
2. COCO-BETA-R84 (`adapters/wakeup_harnesses.py`):
   - `list_wakeup_adapters()` includes `"dsh"`, `"agy"`, `"codex"`, `"file_signal"`.
   - `validate_wakeup` accepts `delivery_mode` in `("auto", "steer", "queue",
     "resume")` for `"codex"`, `"agy"`, and `"dsh"` and rejects invalid modes
     or traversal/non-loopback `remote`.
   - Real local Unix domain socket AND real loopback `ws://127.0.0.1:<port>`
     mock `codex app-server`: active turn (`inProgress`) -> `turn/steer` for
     `steer`/`auto` (`capability_tier="steer"`, `steered_turn_id`); idle /
     `activeTurnNotSteerable` -> `steer` fails closed (`NO_ACTIVE_TURN` /
     `TURN_NOT_STEERABLE`), `auto` degrades to `codex queue --remote ... --resume`
     (`capability_tier="queue"`).
   - Default no-remote Desktop locked session keeps R74 `queue_first`
     (`capability_tier="queue"`), offline session uses `resume`
     (`capability_tier="resume"`).
   - `dsh` wakeup invokes `dsh --profile headless --json --session-id <id>
     --approval-policy never <msg>`, strips secrets (`COCO_TOKEN`,
     `OPENAI_API_KEY`) while preserving proxy env vars (`HTTP_PROXY`/`HTTPS_PROXY`).
   - `agy` wakeup checks loopback `GetConversation` (`RUN_STATE_RUNNING` ->
     `steer` returns `TURN_NOT_STEERABLE`, `auto` retries/resumes) and never
     leaks `ANTIGRAVITY_CSRF_TOKEN` into child env or receipts.
3. COCO-BETA-R85 (`controller/command_contracts.py`, `mcp_facade.py`,
   `controller/core.py`, `controller/daemon.py`):
   - `command.contract` & `mcp_facade.server.list_tools()` expose `notify_on`
     enum `["wave_terminal", "any_terminal", "failed_only", "none"]` on
     `wave.start` and `wave.advance`.
   - Real daemon E2E: `notify_on="none"` (`SKIPPED` / `NOTIFY_NONE`),
     `notify_on="failed_only"` (COMPLETED -> `SKIPPED` / `NOTIFY_FAILED_ONLY`;
     FAILED -> `DELIVERED`).
   - Stale suppression (`SUPPRESSED_STALE`, `suppressed_stale=True`,
     `delivered=False`, `wave.wakeup_suppressed`, zero callback invocation):
     post-terminal `wave.status` (`WAVE_STATUS_CONSUMED`) vs mid-flight
     `wave.status` non-suppression, external `verification.local`
     (`VERIFICATION_CONSUMED`), `candidate.freeze_local` (`CANDIDATE_FROZEN`),
     newer `wave.start` (`SUPERSEDED_BY_NEWER_WAVE`), and daemon restart
     idempotency after `SUPPRESSED_STALE` / `SKIPPED`.
4. COCO-BETA-R86 (`controller/core.py`, `controller/changes.py`,
   `controller/local_verification.py`, `controller/intent.py`,
   `controller/ui_probe.py`):
   - Real Git repo + Controller Round-2 follow-up E2E:
     `task.retry(..., reopen_completed_local=True, fresh_workspace=True)`,
     `change.apply(..., align_to_target_head=True)`,
     `oracle.bind(..., allow_amended_tasks=True)`,
     `verification_covers_active_tasks` + `candidate.freeze_local` on `base_r2`
     without re-running integrated `t-dev-be`, `project.brief`
     `ALIGN_SHARED_BASELINE`, and `task.dispatch` `DEPENDENCY_UNSATISFIED` with
     `details.recovery_command`.
   - `coco-ui-probe` static hygiene (zero backslashes, `node --check`) + real
     WebKit verification of `.sr-only` `<input type="file">` with `<label>` or
     `<button>` (zero `H3_SMALL_TARGET` / `small_tap_target_count`, preserving
     real `16x16` `<button>` `H3_SMALL_TARGET` and `[hidden]`
     `H4_HIDDEN_ATTR_OVERRIDDEN`) and open `<dialog open>` / `.showModal()`
     (`active_modal_detected=True`, background CTA exempt, occluded inner CTA
     and plain `<div id="blocking-overlay">` still hard-failing `H2_OCCLUDED_CTA`).
"""

from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
import threading
import time

import pytest

import adapters.cli_harnesses as cli_harnesses
import adapters.wakeup_harnesses as wakeup_harnesses
from cli.client import request as ipc_request
import cli.main as cli_main
from controller.core import Caller, Controller, _attempt_live_progress
from controller.daemon import Daemon
from controller.errors import DeliveryError
import controller.local_verification as local_verification
import controller.resources as resources
import controller.ui_probe as ui_probe
import mcp_facade
from test_controller_contract import task
from test_execution_contract import start_arguments
from test_handoff_contract import handoff_job as await_job
from test_m1_r1_home_and_launch_recovery_contract import InProcessDelivery, _resources
from test_m2_r4_local_verification_contract import commit_files, git
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    _make_executable,
    _read_jsonl,
)
from test_m19_1_r74_codex_desktop_queue_first_and_late_recovery_contract import (
    _assert_queue_argv_strict,
    _hold_writer_lock,
)
from test_transport_contract import LocalDelivery


POLL_DEADLINE_SECONDS = 35.0
TERMINAL_ATTEMPT_STATES = {"SUCCEEDED", "FAILED", "CANCELLED", "LOST"}
WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

ROUND1_BE_CODE = (
    "export function formatCurrency(amount) {\n"
    "  return `$${Number(amount).toFixed(2)}`;\n"
    "}\n"
)
ROUND1_UI_CODE = (
    'import { formatCurrency } from "../src/server/api.mjs";\n'
    "export function renderBanner(amount) {\n"
    "  return `Total: ${formatCurrency(amount)}`;\n"
    "}\n"
)
ROUND2_UI_CODE = (
    'import { formatCurrency } from "../src/server/api.mjs";\n'
    "export function renderBanner(amount) {\n"
    "  return `Updated Total: ${formatCurrency(amount)}`;\n"
    "}\n"
)
ROUND1_TEST_CODE = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { formatCurrency } from "../src/server/api.mjs";\n'
    'import { renderBanner } from "../public/app.mjs";\n\n'
    'test("round1 backend formats currency", () => {\n'
    '  assert.equal(formatCurrency(12.5), "$12.50");\n'
    "});\n\n"
    'test("round1 ui renders banner", () => {\n'
    '  assert.equal(renderBanner(12.5), "Total: $12.50");\n'
    "});\n"
)
ROUND2_TEST_CODE = (
    'import test from "node:test";\n'
    'import assert from "node:assert/strict";\n'
    'import { formatCurrency } from "../src/server/api.mjs";\n'
    'import { renderBanner } from "../public/app.mjs";\n\n'
    'test("round2 preserves integrated backend", () => {\n'
    '  assert.equal(formatCurrency(19.9), "$19.90");\n'
    "});\n\n"
    'test("round2 ui renders updated banner", () => {\n'
    '  assert.equal(renderBanner(19.9), "Updated Total: $19.90");\n'
    "});\n"
)


# ---------------------------------------------------------------------------
# Independent M22 Helpers (Local Synthetic Servers, Mock Binaries & Fixtures)
# ---------------------------------------------------------------------------


def _probe_binary(tmp_path: Path, name: str, version: str) -> tuple[Path, Path]:
    log = tmp_path / f"{name}-{version}-probe.jsonl"
    binary = _make_executable(
        tmp_path / f"bin-{name}-{version}" / name,
        f"""
import json, sys
from pathlib import Path

args = sys.argv[1:]
with Path({str(log)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(args) + "\\n")
if args == ["--version"]:
    print({f"{name}-cli {version}"!r})
elif args in (["--help"], ["exec", "--help"]):
    print("exec --json --sandbox -C -m --profile headless --add-dir")
else:
    raise SystemExit("Unexpected probe invocation: " + repr(args))
""",
    )
    return binary, log


def _start_connect_http_server(
    *,
    conversations: list[dict],
    get_states: dict[str, list[str]] | None = None,
    expected_csrf: str | None = None,
) -> tuple[ThreadingHTTPServer, int, list[dict]]:
    """Loopback Connect HTTP+JSON server for Antigravity `ConversationService`."""
    calls: list[dict] = []
    state_queues = {k: list(v) for k, v in (get_states or {}).items()}
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                body = {}
            csrf = (
                self.headers.get("x-antigravity-csrf-token")
                or self.headers.get("x-codeium-csrf-token")
                or self.headers.get("X-CSRF-Token")
                or ""
            )
            with lock:
                calls.append({"path": self.path, "body": body, "csrf_present": bool(csrf), "csrf": csrf})
                if expected_csrf and csrf != expected_csrf:
                    payload = {"code": "unauthenticated", "message": "missing or invalid csrf"}
                    status = 401
                elif "ConversationService/ListConversations" in self.path:
                    payload = {"conversations": list(conversations)}
                    status = 200
                elif "ConversationService/GetConversation" in self.path:
                    cid = body.get("conversationId") or body.get("conversation_id") or ""
                    queue = state_queues.get(cid)
                    if queue:
                        run_state = queue.pop(0) if len(queue) > 1 else queue[0]
                    else:
                        run_state = "RUN_STATE_IDLE"
                    payload = {
                        "id": cid,
                        "metadata": {},
                        "annotations": {},
                        "state": {"runState": run_state, "summary": "Mock agy session"},
                    }
                    status = 200
                else:
                    payload = {"code": "unimplemented", "message": self.path}
                    status = 404
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, calls


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("socket closed")
        buf.extend(chunk)
    return bytes(buf)


def _ws_read_frame(conn: socket.socket) -> tuple[int, bytes]:
    while True:
        hdr = _recv_exact(conn, 2)
        opcode = hdr[0] & 0x0F
        masked = bool(hdr[1] & 0x80)
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", _recv_exact(conn, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", _recv_exact(conn, 8))[0]
        mask_key = _recv_exact(conn, 4) if masked else b""
        payload = _recv_exact(conn, length) if length else b""
        if masked:
            payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        if opcode == 0x9:  # Ping -> reply Pong
            _ws_send_frame(conn, payload, opcode=0xA)
            continue
        return opcode, payload


def _ws_send_frame(conn: socket.socket, payload: bytes, *, opcode: int = 0x1) -> None:
    n = len(payload)
    if n < 126:
        header = bytes([0x80 | opcode, n])
    elif n < 65536:
        header = bytes([0x80 | opcode, 126]) + struct.pack("!H", n)
    else:
        header = bytes([0x80 | opcode, 127]) + struct.pack("!Q", n)
    conn.sendall(header + payload)


class _MockCodexAppServerEndpoint:
    """Stdlib mock `codex app-server` serving either `AF_UNIX` or loopback RFC 6455 `ws://`."""

    def __init__(
        self,
        transport: str,
        *,
        session_id: str,
        active_turn_id: str | None,
        non_steerable: bool = False,
    ) -> None:
        self.transport = transport
        self.session_id = session_id
        self.active_turn_id = active_turn_id
        self.non_steerable = non_steerable
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._tmpdir: TemporaryDirectory | None = None
        self.remote: str = ""
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> _MockCodexAppServerEndpoint:
        if self.transport == "unix":
            self._tmpdir = TemporaryDirectory(prefix="cc-m22-u-")
            sock_path = Path(self._tmpdir.name) / "app.sock"
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.bind(str(sock_path))
            sock.listen(8)
            self.remote = f"unix://{sock_path}"
        elif self.transport == "ws":
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(8)
            port = sock.getsockname()[1]
            self.remote = f"ws://127.0.0.1:{port}"
        else:
            raise ValueError(f"Unsupported transport: {self.transport}")
        sock.settimeout(0.1)
        self._sock = sock
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        if self._tmpdir is not None:
            self._tmpdir.cleanup()

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _dispatch_rpc(self, msg: dict) -> dict | None:
        with self._lock:
            self.requests.append(msg)
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        if req_id is None:
            return None  # JSON-RPC notification (e.g. `initialized`)
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"userAgent": "codex-mock/0.175.0"}}
        if method == "thread/turns/list":
            turns = (
                [{"id": self.active_turn_id, "status": "inProgress"}]
                if self.active_turn_id
                else [{"id": "turn-finished-0", "status": "completed"}]
            )
            return {"jsonrpc": "2.0", "id": req_id, "result": {"turns": turns}}
        if method == "thread/read":
            turns = (
                [{"id": self.active_turn_id, "status": "inProgress"}]
                if self.active_turn_id
                else [{"id": "turn-finished-0", "status": "completed"}]
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"thread": {"id": self.session_id, "turns": turns}},
            }
        if method == "turn/steer":
            if self.non_steerable:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32600,
                        "message": "activeTurnNotSteerable: current turn cannot be steered",
                        "data": {"code": "activeTurnNotSteerable"},
                    },
                }
            if not self.active_turn_id or params.get("expectedTurnId") != self.active_turn_id:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "expectedTurnId mismatch or no active turn"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": {"turnId": self.active_turn_id}}
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"unknown method {method}"}}

    def _handle_conn(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        try:
            peek = conn.recv(4, socket.MSG_PEEK)
            if not peek:
                return
            if peek.startswith(b"GET "):
                # RFC 6455 WebSocket handshake (used by `ws://` and optionally by `unix://`)
                req_buf = bytearray()
                while b"\r\n\r\n" not in req_buf:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    req_buf.extend(chunk)
                header_text = bytes(req_buf).decode("utf-8", errors="replace")
                ws_key = ""
                for line in header_text.split("\r\n"):
                    if line.lower().startswith("sec-websocket-key:"):
                        ws_key = line.split(":", 1)[1].strip()
                        break
                accept = base64.b64encode(
                    hashlib.sha1((ws_key + WS_MAGIC_GUID).encode("ascii")).digest()
                ).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                while not self._stop.is_set():
                    try:
                        opcode, payload = _ws_read_frame(conn)
                    except (EOFError, OSError, TimeoutError):
                        break
                    if opcode == 0x8:
                        try:
                            _ws_send_frame(conn, b"", opcode=0x8)
                        except OSError:
                            pass
                        break
                    if opcode != 0x1:
                        continue
                    try:
                        msg = json.loads(payload.decode("utf-8"))
                    except ValueError:
                        continue
                    reply = self._dispatch_rpc(msg)
                    if reply is not None:
                        _ws_send_frame(conn, json.dumps(reply).encode("utf-8"))
            else:
                # Raw NDJSON JSON-RPC 2.0 over Unix stream socket
                with conn.makefile("rwb", buffering=0) as stream:
                    while not self._stop.is_set():
                        raw_line = stream.readline()
                        if not raw_line:
                            break
                        try:
                            msg = json.loads(raw_line.decode("utf-8"))
                        except ValueError:
                            continue
                        reply = self._dispatch_rpc(msg)
                        if reply is not None:
                            stream.write((json.dumps(reply) + "\n").encode("utf-8"))
        except (OSError, TimeoutError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


def _extract_discovered_session_id(result: object) -> str | None:
    if isinstance(result, str):
        return result.strip() or None
    if isinstance(result, dict):
        for key in ("session_id", "conversation_id", "thread_id", "id"):
            val = result.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


class _RunnerProject:
    """Self-contained project helper for real `LocalDelivery` Runner contract tests."""

    def __init__(
        self,
        daemon: LocalDelivery,
        workspace: Path,
        *,
        project_id: str,
        kind: str = "analysis",
        owned_paths: list[str] | None = None,
        observe_harnesses: tuple[str, ...] = (),
    ) -> None:
        self.daemon = daemon
        self.scope = project_id
        self.requests = count(1)
        for harness in observe_harnesses:
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id=f"obs-{project_id}-{harness}-{next(self.requests)}",
                observation={"signal": "HOST_EXPOSED", "source": "m22-fixture", "harness": harness},
            )
        self.write(
            "project.register",
            expected_absent=True,
            repository_id=f"repo-{project_id}",
            name=f"M22 {project_id}",
            target_branch="main",
            workspace=str(workspace),
            policy={},
        )
        self.write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": [f"M22 fixture {project_id}"]},
            raw_message="Approve M22 fixture.",
            actor_id="fixture-user",
        )
        project = self.read("project.status")["project"]
        work_owned = list(owned_paths) if owned_paths is not None else ([] if kind == "analysis" else ["artifact.txt"])
        work = task("work", owned_paths=work_owned) | {
            "kind": kind,
            "goal": "Inspect the fixture." if kind == "analysis" else "Update artifact.txt cleanly.",
            "deliver_to": "local",
        }
        self.write("plan.commit", expected_revision=0, baseline_ref=project["baseline_ref"], tasks=[work])
        self.write("run.start", expected_revision=0)

    def payload(self, **data) -> dict:
        return {"scope_id": self.scope, "request_id": f"{self.scope}-{next(self.requests)}", **data}

    def write(self, command: str, **data):
        return self.daemon.cli(command, **self.payload(**data))["result"]

    def read(self, command: str, **data):
        return self.daemon.cli(command, scope_id=self.scope, **data)

    def prepare(self, commit: str, *, branch: str = "feature/work") -> dict:
        queued = await_job(
            self.daemon,
            "workspace.prepare",
            **self.payload(task_id="work", expected_revision=1, branch=branch, base_commit=commit),
        )
        assert queued["status"] == "SUCCEEDED", queued
        return queued["result"]

    def wait_for_attempt(self, attempt_id: str, states: set[str], *, timeout: float = POLL_DEADLINE_SECONDS) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            observed = self.read("subagent.status", attempt_id=attempt_id)
            if observed["state"] in states:
                return observed
            assert time.monotonic() < deadline, observed
            time.sleep(0.05)


def _run_attempt_via_runner(
    project: _RunnerProject,
    invocation: dict,
    *,
    task_id: str = "work",
    model: str = "m22-test-model",
    effort: str = "high",
    group: str = "g",
) -> dict:
    record = project.read("task.get", task_id=task_id)
    revision = record["task_revision"]
    chain_id = record.get("current_chain_id")
    if not chain_id:
        candidates = project.read("resources.candidates", role=record["role"], config_groups=[group])
        chain = project.write(
            "subagent.plan_chain",
            task_id=task_id,
            expected_revision=revision,
            config_groups=[group],
            ordered_option_ids=[candidates["candidates"][0]["option_id"]],
            max_attempts_per_candidate=3,
            max_total_attempts=3,
            selection_reason="Execute M22 R83 contract through the real Runner.",
        )
        chain_id = chain["chain_id"]
    held = project.write(
        "subagent.reserve",
        task_id=task_id,
        expected_revision=revision,
        chain_id=chain_id,
        invocation=invocation,
        requested_model=model,
        requested_effort=effort,
    )
    project.write("subagent.start", **start_arguments(held))
    return project.wait_for_attempt(held["attempt_id"], TERMINAL_ATTEMPT_STATES, timeout=POLL_DEADLINE_SECONDS)


def _setup_local_node_project_controller(
    tmp_path: Path,
    *,
    scope: str,
    harness_name: str = "codex",
    max_concurrent: int = 4,
) -> tuple[Controller, Path, str, Caller, Caller]:
    """Create a real local Git repo + Controller with `t-oracle`, `t-test`, `t-dev-be`, `t-dev-ui`."""
    repo = tmp_path / f"repo-{scope}"
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "--initial-branch=main")
    base_r1 = commit_files(
        repo,
        {
            "package.json": json.dumps({"name": f"coco-{scope}", "version": "1.0.0", "type": "module"}) + "\n",
            "src/server/api.mjs": "export function formatCurrency() { return 'stub'; }\n",
            "public/app.mjs": "export function renderBanner() { return 'stub'; }\n",
        },
    )
    res_file = tmp_path / f"resources-{scope}.json"
    res_file.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "local": {
                        "maxConcurrent": max_concurrent,
                        "pool": {
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": harness_name}],
                            "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": harness_name}],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    home = tmp_path / f"home-{scope}"
    home.mkdir(mode=0o700)
    core = Controller(home, res_file)
    operator = Caller("operator", "operator")
    leader = Caller(f"leader-{scope}", "leader", scope)
    core.execute(
        "resources.observe",
        {
            "scope_id": "authority",
            "request_id": f"obs-{scope}",
            "observation": {"signal": "HOST_EXPOSED", "source": "m22-fixture", "harness": harness_name},
        },
        operator,
    )
    core.execute(
        "project.register",
        {
            "scope_id": scope,
            "request_id": f"reg-{scope}",
            "expected_absent": True,
            "repository_id": f"local-{scope}",
            "name": f"M22 {scope}",
            "target_branch": "main",
            "workspace": str(repo),
            "policy": {},
        },
        operator,
    )
    core.execute(
        "baseline.confirm",
        {
            "scope_id": scope,
            "request_id": f"base-{scope}",
            "expected_revision": 0,
            "baseline": {"requirements": ["R1 backend currency formatting and UI banner rendering"]},
            "raw_message": "Confirm Round 1 baseline.",
            "actor_id": "owner",
        },
        operator,
    )
    baseline_ref = core.execute("project.status", {"scope_id": scope}, leader)["project"]["baseline_ref"]
    core.execute(
        "plan.commit",
        {
            "scope_id": scope,
            "request_id": f"plan-{scope}",
            "expected_revision": 0,
            "baseline_ref": baseline_ref,
            "tasks": [
                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("t-dev-be", owned_paths=["src/server"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("t-dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        },
        leader,
    )
    core.execute(
        "run.start",
        {"scope_id": scope, "request_id": f"run-{scope}", "expected_revision": 0},
        leader,
    )
    return core, repo, base_r1, operator, leader


def _complete_native_lease_task(
    core,
    scope: str,
    leader: Caller,
    req_counter: count,
    *,
    task_id: str,
    files: dict[str, str] | None = None,
    analysis_output: str | None = None,
    base_commit: str | None = None,
    caller_harness: str = "codex",
) -> dict:
    acq_payload = {
        "scope_id": scope,
        "request_id": f"acq-{task_id}-{next(req_counter)}",
        "config_groups": ["local"],
        "task_ids": [task_id],
        "caller_harness": caller_harness,
        "execution_mode": "native_lease",
        "lease_ttl_seconds": 600,
    }
    if base_commit is not None:
        acq_payload["base_commit"] = base_commit
    granted = core.execute("wave.acquire", acq_payload, leader)["result"]["granted"]
    assert len(granted) == 1 and granted[0]["task_id"] == task_id, granted
    entry = granted[0]
    release_item: dict = {"attempt_id": entry["attempt_id"], "outcome": "SUCCEEDED"}
    if files:
        wt = Path(entry["worktree"])
        for rel, content in files.items():
            dst = wt / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(content, encoding="utf-8")
    if analysis_output is not None:
        release_item["analysis_content"] = analysis_output
    core.execute(
        "lease.release",
        {"scope_id": scope, "request_id": f"rel-{task_id}-{next(req_counter)}", "releases": [release_item]},
        leader,
    )
    return core.execute("task.get", {"scope_id": scope, "task_id": task_id}, leader)


def _complete_round1_and_integrate(
    tmp_path: Path,
    *,
    scope: str,
    integration_mode: str = "cherry-pick",
) -> tuple[Controller, Path, str, str, Caller, Caller, count]:
    """Complete Round 1 (`t-oracle`, `t-test`, `t-dev-be`, `t-dev-ui`), freeze `cand-r1`, and advance `main` to `base_r2`."""
    core, repo, base_r1, operator, leader = _setup_local_node_project_controller(tmp_path, scope=scope)
    reqs = count(1)

    # 1) Author and freeze `oracle-r1` from `t-oracle`
    t_oracle = _complete_native_lease_task(
        core,
        scope,
        leader,
        reqs,
        task_id="t-oracle",
        analysis_output="Round 1 Oracle: formatCurrency returns $X.XX; renderBanner prefixes Total:.",
    )
    manifest = json.loads(
        core.execute("object.get", {"scope_id": scope, "object_ref": t_oracle["output_manifest_ref"]}, leader)["content"]
    )
    oracle_content_ref = manifest["outputs"][0]["ref"]
    review_ref = core.execute(
        "object.put",
        {"scope_id": scope, "request_id": f"rev-{next(reqs)}", "content": "Leader accepted Round 1 Oracle."},
        leader,
    )["result"]["object_ref"]
    core.execute(
        "oracle.register",
        {
            "scope_id": scope,
            "request_id": f"oreg-{next(reqs)}",
            "task_id": "t-oracle",
            "expected_revision": t_oracle["task_revision"],
            "author_attempt_id": t_oracle["current_attempt_id"],
            "content_ref": oracle_content_ref,
            "review_ref": review_ref,
            "oracle_id": "oracle-r1",
            "target_task_ids": ["t-test", "t-dev-be", "t-dev-ui"],
        },
        leader,
    )
    t_oracle = core.execute("task.get", {"scope_id": scope, "task_id": "t-oracle"}, leader)
    core.execute(
        "task.complete",
        {
            "scope_id": scope,
            "request_id": f"comp-oracle-{next(reqs)}",
            "task_id": "t-oracle",
            "expected_revision": t_oracle["revision"],
            "review_ref": review_ref,
        },
        leader,
    )

    # 2) Execute `t-test`, `t-dev-be`, `t-dev-ui` on `base_r1`
    t_test = _complete_native_lease_task(
        core, scope, leader, reqs, task_id="t-test", files={"tests/app.test.mjs": ROUND1_TEST_CODE}, base_commit=base_r1
    )
    t_dev_be = _complete_native_lease_task(
        core, scope, leader, reqs, task_id="t-dev-be", files={"src/server/api.mjs": ROUND1_BE_CODE}, base_commit=base_r1
    )
    t_dev_ui = _complete_native_lease_task(
        core, scope, leader, reqs, task_id="t-dev-ui", files={"public/app.mjs": ROUND1_UI_CODE}, base_commit=base_r1
    )

    # 3) Run combined Round-1 verification & freeze `cand-r1`
    verif_r1 = core.execute(
        "verification.local",
        {
            "scope_id": scope,
            "request_id": f"verif-r1-{next(reqs)}",
            "test_task_id": "t-test",
            "develop_task_ids": ["t-dev-be", "t-dev-ui"],
            "test_runner": "node_test",
        },
        leader,
    )["result"]
    assert verif_r1["status"] == "PASSED", verif_r1
    core.execute(
        "candidate.freeze_local",
        {"scope_id": scope, "request_id": f"freeze-r1-{next(reqs)}", "candidate_id": "cand-r1"},
        leader,
    )

    # 4) Integrate Round-1 commits onto `main` -> `base_r2`
    be_sha = t_dev_be["verified_git_commits"][-1]
    ui_sha = t_dev_ui["verified_git_commits"][-1]
    test_sha = t_test["verified_git_commits"][-1]
    if integration_mode == "merge":
        git(repo, "merge", "--no-ff", "-m", "Integrate Round 1 backend", be_sha)
        git(repo, "merge", "--no-ff", "-m", "Integrate Round 1 ui", ui_sha)
        git(repo, "merge", "--no-ff", "-m", "Integrate Round 1 test", test_sha)
    else:
        git(repo, "cherry-pick", be_sha)
        git(repo, "cherry-pick", ui_sha)
        git(repo, "cherry-pick", test_sha)
    base_r2 = git(repo, "rev-parse", "HEAD")
    assert base_r2 != base_r1
    return core, repo, base_r1, base_r2, operator, leader, reqs


# =============================================================================
# COCO-BETA-R83: `dsh_headless`, `agy` & `codex` Deep Adaptation + `codex_app_server`
# =============================================================================


def test_r83_dsh_headless_real_runner_permissions_progress_retry_and_sanitization(tmp_path):
    """Verify `dsh_headless` real Runner execution, live progress, retry resume/fallback, and secret redaction."""
    dsh_log = tmp_path / "dsh-invocations.jsonl"
    gate_file = tmp_path / "dsh-change-gate.flag"
    started_file = tmp_path / "dsh-change-started.flag"
    mode_file = tmp_path / "dsh-mode.json"

    raw_secret_sk = "sk-proj-m22dshsecretkey9876543210"
    raw_secret_ghp = "ghp_m22dshgithubtoken1234567890abcdef"
    long_error_body = ("X" * 340) + f" token={raw_secret_sk} gh={raw_secret_ghp} end-tail"

    dsh_bin = _make_executable(
        tmp_path / "bin-dsh" / "dsh",
        f"""
import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("dsh 0.2.2-rc.5")
    raise SystemExit(0)
if args == ["--help"]:
    print("dsh --profile headless --json --permission-mode --approval-policy --session-id --add-dir")
    raise SystemExit(0)

assert "COCO_TOKEN" not in os.environ, "Worker received COCO_TOKEN"
log_path = Path({str(dsh_log)!r})
with log_path.open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{"argv": [sys.argv[0], *args], "cwd": os.getcwd()}}) + "\\n")

cfg = json.loads(Path({str(mode_file)!r}).read_text(encoding="utf-8"))
behavior = cfg["behavior"]
session_id = cfg.get("session_id", "dsh-sess-default")

if behavior == "readonly_ok":
    print(json.dumps({{"type": "session", "sessionId": session_id}}), flush=True)
    print(json.dumps({{"type": "thinking", "sessionId": session_id}}), flush=True)
    print(json.dumps({{"type": "text", "sessionId": session_id, "text": "DSH read-only analysis complete.\\n"}}), flush=True)
    print(json.dumps({{"type": "final", "sessionId": session_id, "reason": {{"kind": "completed"}}}}), flush=True)
    raise SystemExit(0)

if behavior == "change_gated_ok":
    print(json.dumps({{"type": "session", "sessionId": session_id}}), flush=True)
    print(json.dumps({{"type": "tool_call", "sessionId": session_id, "name": "write_file"}}), flush=True)
    Path({str(started_file)!r}).write_text("started", encoding="utf-8")
    deadline = time.monotonic() + 25.0
    while not Path({str(gate_file)!r}).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    Path("artifact.txt").write_text("dsh-change-v1\\n", encoding="utf-8")
    print(json.dumps({{"type": "text", "sessionId": session_id, "text": "Updated artifact.txt\\n"}}), flush=True)
    print(json.dumps({{"type": "final", "sessionId": session_id, "reason": {{"kind": "completed"}}}}), flush=True)
    raise SystemExit(0)

if behavior == "fail_with_secret":
    print(json.dumps({{"type": "session", "sessionId": session_id}}), flush=True)
    print(json.dumps({{"type": "status", "sessionId": session_id, "status": "running"}}), flush=True)
    sys.stderr.write("line1 failure detail: " + {long_error_body!r} + "\\nline2 ignored\\n")
    sys.stderr.flush()
    raise SystemExit(1)

if behavior == "resume_succeeds":
    assert "--session-id" in args, f"Expected --session-id on retry, got {{args!r}}"
    resumed = args[args.index("--session-id") + 1]
    print(json.dumps({{"type": "session", "sessionId": resumed}}), flush=True)
    print(json.dumps({{"type": "tool_call", "sessionId": resumed, "name": "edit_file"}}), flush=True)
    Path("artifact.txt").write_text("dsh-resumed-ok\\n", encoding="utf-8")
    print(json.dumps({{"type": "final", "sessionId": resumed, "reason": {{"kind": "completed"}}}}), flush=True)
    raise SystemExit(0)

if behavior == "resume_fails_then_fresh_succeeds":
    if "--session-id" in args:
        sys.stderr.write("session expired or unavailable\\n")
        sys.stderr.flush()
        raise SystemExit(1)
    print(json.dumps({{"type": "session", "sessionId": "dsh-fresh-fallback-99"}}), flush=True)
    print(json.dumps({{"type": "tool_call", "sessionId": "dsh-fresh-fallback-99", "name": "edit_file"}}), flush=True)
    Path("artifact.txt").write_text("dsh-fresh-fallback\\n", encoding="utf-8")
    print(json.dumps({{"type": "final", "sessionId": "dsh-fresh-fallback-99", "reason": {{"kind": "completed"}}}}), flush=True)
    raise SystemExit(0)

raise SystemExit(99)
""",
    )

    # Check driver argv synthesis keeps requested model/effort metadata without forwarding to dsh child
    resolved_inv = cli_harnesses.resolve_cli_invocation(
        {"mode": "cli", "adapter": "dsh_headless", "binary": str(dsh_bin), "harness_family": "dsh"},
        requested_model="dsh-model-meta",
        requested_effort="high",
    )
    assert "--model" in resolved_inv["argv"] and "dsh-model-meta" in resolved_inv["argv"], resolved_inv["argv"]
    assert "--effort" in resolved_inv["argv"] and "high" in resolved_inv["argv"], resolved_inv["argv"]

    with TemporaryDirectory(prefix="cc-m22-dsh-") as home_dir:
        repo = tmp_path / "repo-dsh"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        base = commit_files(repo, {"artifact.txt": "initial\n"})
        res_file = tmp_path / "dsh-resources.json"
        res_file.write_text(
            json.dumps(
                {
                    "g": {
                        "maxConcurrent": 2,
                        "pool": {
                            "test": [{"model": "dsh-model-meta", "effort": "high", "harness": "dsh"}],
                            "develop": [{"model": "dsh-model-meta", "effort": "high", "harness": "dsh"}],
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        daemon = LocalDelivery(Path(home_dir), repo, res_file)
        try:
            daemon.start()
            dsh_invocation = {
                "mode": "cli",
                "adapter": "dsh_headless",
                "binary": str(dsh_bin),
                "harness_family": "dsh",
            }

            # (a) Read-only analysis task
            mode_file.write_text(json.dumps({"behavior": "readonly_ok", "session_id": "dsh-sess-ro-01"}), encoding="utf-8")
            ro_proj = _RunnerProject(
                daemon, repo, project_id="dsh-ro", kind="analysis", owned_paths=[], observe_harnesses=("dsh",)
            )
            ro_ended = _run_attempt_via_runner(
                ro_proj, dsh_invocation, task_id="work", model="dsh-model-meta", effort="high"
            )
            assert ro_ended["state"] == "SUCCEEDED" and ro_ended["terminal_confirmed"] is True, ro_ended

            ro_calls = _read_jsonl(dsh_log)
            assert len(ro_calls) == 1, ro_calls
            ro_argv = ro_calls[0]["argv"]
            assert Path(ro_argv[0]).resolve() == dsh_bin.resolve(), ro_argv
            assert ro_argv[1:4] == ["--profile", "headless", "--json"], ro_argv
            assert "--permission-mode" in ro_argv and ro_argv[ro_argv.index("--permission-mode") + 1] == "read-only", ro_argv
            assert "--approval-policy" in ro_argv and ro_argv[ro_argv.index("--approval-policy") + 1] == "never", ro_argv
            assert "--model" not in ro_argv and "-m" not in ro_argv and "--effort" not in ro_argv, ro_argv
            assert "Inspect the fixture." in ro_argv[-1], ro_argv[-1]

            ro_progress_path = daemon.home / "spool" / ro_ended["attempt_id"] / "progress.json"
            assert ro_progress_path.is_file(), "dsh_headless must write spool/<attempt_id>/progress.json"
            ro_progress_disk = json.loads(ro_progress_path.read_text(encoding="utf-8"))
            assert ro_progress_disk.get("adapter") == "dsh_headless", ro_progress_disk
            assert ro_progress_disk.get("conversation_id") == "dsh-sess-ro-01", ro_progress_disk
            assert ro_progress_disk.get("step_type"), ro_progress_disk
            assert ro_progress_disk.get("requested_model") == "dsh-model-meta", ro_progress_disk
            assert ro_progress_disk.get("requested_effort") == "high", ro_progress_disk

            ro_status = ro_proj.read("subagent.status", attempt_id=ro_ended["attempt_id"])
            assert (ro_status.get("live_progress") or {}).get("adapter") == "dsh_headless", ro_status
            assert (ro_status.get("live_progress") or {}).get("conversation_id") == "dsh-sess-ro-01", ro_status
            assert (ro_status.get("live_progress") or {}).get("step_type"), ro_status

            # (b) Code change task: workspace-write, live mid-flight progress.json, real git commit
            mode_file.write_text(
                json.dumps({"behavior": "change_gated_ok", "session_id": "dsh-sess-rw-02"}), encoding="utf-8"
            )
            rw_proj = _RunnerProject(daemon, repo, project_id="dsh-rw", kind="change", owned_paths=["artifact.txt"])
            rw_proj.prepare(base, branch="coco/dsh-rw-work")
            rw_record = rw_proj.read("task.get", task_id="work")
            rw_cand = rw_proj.read("resources.candidates", role=rw_record["role"], config_groups=["g"])
            rw_chain = rw_proj.write(
                "subagent.plan_chain",
                task_id="work",
                expected_revision=rw_record["task_revision"],
                config_groups=["g"],
                ordered_option_ids=[rw_cand["candidates"][0]["option_id"]],
                max_attempts_per_candidate=3,
                max_total_attempts=3,
                selection_reason="Run gated dsh_headless code change.",
            )
            rw_held = rw_proj.write(
                "subagent.reserve",
                task_id="work",
                expected_revision=rw_record["task_revision"],
                chain_id=rw_chain["chain_id"],
                invocation=dsh_invocation,
                requested_model="dsh-model-meta",
                requested_effort="high",
            )
            rw_proj.write("subagent.start", **start_arguments(rw_held))
            try:
                wait_start = time.monotonic() + POLL_DEADLINE_SECONDS
                while time.monotonic() < wait_start and not started_file.exists():
                    time.sleep(0.05)
                assert started_file.exists(), "dsh_headless worker did not start"
                # Mid-flight `progress.json` must already be visible BEFORE process exits!
                wait_prog = time.monotonic() + 10.0
                live_mid = None
                while time.monotonic() < wait_prog:
                    live_mid = _attempt_live_progress(daemon.home, rw_held["attempt_id"])
                    if live_mid and live_mid.get("conversation_id") == "dsh-sess-rw-02":
                        break
                    time.sleep(0.05)
                assert live_mid is not None and live_mid.get("adapter") == "dsh_headless", live_mid
                assert live_mid.get("conversation_id") == "dsh-sess-rw-02", live_mid
                assert live_mid.get("step_type"), live_mid
            finally:
                gate_file.write_text("go", encoding="utf-8")

            rw_ended = rw_proj.wait_for_attempt(
                rw_held["attempt_id"], TERMINAL_ATTEMPT_STATES, timeout=POLL_DEADLINE_SECONDS
            )
            assert rw_ended["state"] == "SUCCEEDED" and rw_ended["terminal_confirmed"] is True, rw_ended
            rw_calls = _read_jsonl(dsh_log)
            assert len(rw_calls) == 2, rw_calls
            rw_argv = rw_calls[1]["argv"]
            assert rw_argv[1:4] == ["--profile", "headless", "--json"], rw_argv
            assert "--permission-mode" in rw_argv and rw_argv[rw_argv.index("--permission-mode") + 1] == "workspace-write", rw_argv
            assert "--approval-policy" in rw_argv and rw_argv[rw_argv.index("--approval-policy") + 1] == "never", rw_argv
            assert "--model" not in rw_argv and "-m" not in rw_argv and "--effort" not in rw_argv, rw_argv
            assert rw_proj.read("task.get", task_id="work")["verified_git_commits"], "Expected committed git output"

            # (c) Non-zero exit secret sanitization (<= 240 chars detail) + same-worktree retry `--session-id` resume
            mode_file.write_text(
                json.dumps({"behavior": "fail_with_secret", "session_id": "dsh-sess-fail-03"}), encoding="utf-8"
            )
            retry_proj = _RunnerProject(daemon, repo, project_id="dsh-retry", kind="change", owned_paths=["artifact.txt"])
            retry_proj.prepare(base, branch="coco/dsh-retry-work")
            failed_attempt = _run_attempt_via_runner(
                retry_proj, dsh_invocation, task_id="work", model="dsh-model-meta", effort="high"
            )
            assert failed_attempt["state"] == "FAILED" and failed_attempt["terminal_confirmed"] is True, failed_attempt
            outcome_path = daemon.home / "spool" / failed_attempt["attempt_id"] / "adapter-outcome.json"
            assert outcome_path.is_file(), "Expected adapter-outcome.json on non-zero exit"
            outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
            reason = outcome.get("reason") or ""
            assert "\n" not in reason and "\r" not in reason, reason
            assert raw_secret_sk not in json.dumps(outcome), outcome
            assert raw_secret_ghp not in json.dumps(outcome), outcome
            detail = reason.split(": ", 1)[1] if ": " in reason else reason
            assert len(detail) <= 240 and len(reason) <= 280, (len(detail), len(reason), reason)

            # Same-worktree `task.retry` picks up `dsh-sess-fail-03` and passes `--session-id`
            blocked_task = retry_proj.read("task.get", task_id="work")
            retried_task = retry_proj.write(
                "task.retry",
                task_id="work",
                expected_revision=blocked_task["revision"],
                reason="Resume dsh session in same worktree.",
            )
            assert retried_task.get("resume_conversation_id") == "dsh-sess-fail-03", retried_task

            mode_file.write_text(json.dumps({"behavior": "resume_succeeds"}), encoding="utf-8")
            before_count = len(_read_jsonl(dsh_log))
            resumed_ok = _run_attempt_via_runner(
                retry_proj, dsh_invocation, task_id="work", model="dsh-model-meta", effort="high"
            )
            assert resumed_ok["state"] == "SUCCEEDED" and resumed_ok["terminal_confirmed"] is True, resumed_ok
            after_resume_calls = _read_jsonl(dsh_log)[before_count:]
            assert len(after_resume_calls) == 1, after_resume_calls
            res_argv = after_resume_calls[0]["argv"]
            assert "--session-id" in res_argv and res_argv[res_argv.index("--session-id") + 1] == "dsh-sess-fail-03", res_argv

            # (d) Same-worktree retry fallback to fresh session when `--session-id` fails
            mode_file.write_text(
                json.dumps({"behavior": "fail_with_secret", "session_id": "dsh-sess-stale-04"}), encoding="utf-8"
            )
            fb_proj = _RunnerProject(daemon, repo, project_id="dsh-fallback", kind="change", owned_paths=["artifact.txt"])
            fb_proj.prepare(base, branch="coco/dsh-fallback-work")
            fb_fail = _run_attempt_via_runner(
                fb_proj, dsh_invocation, task_id="work", model="dsh-model-meta", effort="high"
            )
            assert fb_fail["state"] == "FAILED", fb_fail
            fb_task = fb_proj.read("task.get", task_id="work")
            fb_retried = fb_proj.write(
                "task.retry",
                task_id="work",
                expected_revision=fb_task["revision"],
                reason="Resume stale dsh session and expect automatic fresh fallback.",
            )
            assert fb_retried.get("resume_conversation_id") == "dsh-sess-stale-04", fb_retried

            mode_file.write_text(json.dumps({"behavior": "resume_fails_then_fresh_succeeds"}), encoding="utf-8")
            before_fb = len(_read_jsonl(dsh_log))
            fb_ok = _run_attempt_via_runner(
                fb_proj, dsh_invocation, task_id="work", model="dsh-model-meta", effort="high"
            )
            assert fb_ok["state"] == "SUCCEEDED" and fb_ok["terminal_confirmed"] is True, fb_ok
            fb_calls = _read_jsonl(dsh_log)[before_fb:]
            assert len(fb_calls) == 2, f"Expected 1 failed --session-id attempt + 1 fresh fallback, got {fb_calls}"
            assert "--session-id" in fb_calls[0]["argv"], fb_calls[0]["argv"]
            assert "--session-id" not in fb_calls[1]["argv"], fb_calls[1]["argv"]
        finally:
            daemon.close()


def test_r83_wave_acquire_dsh_native_launch_hint(tmp_path):
    """Verify `wave.acquire(caller_harness='dsh')` emits `tool='subagent'` and `isolation.provider='spawn'`."""
    core, repo, base, operator, leader = _setup_local_node_project_controller(
        tmp_path, scope="m22-dsh-lease", harness_name="dsh", max_concurrent=2
    )
    try:
        granted = core.execute(
            "wave.acquire",
            {
                "scope_id": "m22-dsh-lease",
                "request_id": "acq-dsh-native",
                "config_groups": ["local"],
                "task_ids": ["t-oracle"],
                "caller_harness": "dsh",
                "execution_mode": "auto",
                "lease_ttl_seconds": 300,
            },
            leader,
        )["result"]["granted"]
        assert len(granted) == 1, granted
        entry = granted[0]
        assert entry["execution_mode"] == "native_lease", entry
        hint = entry.get("native_launch_hint") or {}
        assert hint.get("tool") == "subagent", hint
        assert isinstance(hint.get("isolation"), dict), hint
        assert hint["isolation"].get("provider") == "spawn", hint
        assert Path(hint["launch_prompt_path"]).is_file(), hint
        att = core.execute("subagent.status", {"scope_id": "m22-dsh-lease", "attempt_id": entry["attempt_id"]}, leader)
        assert (att.get("invocation") or {}).get("tool") == "subagent", att
    finally:
        core.close()

    # Also verify `caller_harness="dsh_headless"` normalizes to dsh family for native_launch_hint
    core2, _, _, _, leader2 = _setup_local_node_project_controller(
        tmp_path / "dsh-alias", scope="m22-dsh-alias", harness_name="dsh", max_concurrent=2
    )
    try:
        granted2 = core2.execute(
            "wave.acquire",
            {
                "scope_id": "m22-dsh-alias",
                "request_id": "acq-dsh-headless-alias",
                "config_groups": ["local"],
                "task_ids": ["t-oracle"],
                "caller_harness": "dsh_headless",
                "execution_mode": "auto",
                "lease_ttl_seconds": 300,
            },
            leader2,
        )["result"]["granted"]
        assert len(granted2) == 1 and (granted2[0].get("native_launch_hint") or {}).get("tool") == "subagent", granted2
    finally:
        core2.close()


def test_r83_harness_probe_codex_0174_and_0175_verified(tmp_path, monkeypatch):
    """Verify `harness.probe` marks both Codex `0.174.0` and `0.175.0` as `verified` without network access."""
    calls: list[tuple] = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("harness.probe must not perform network I/O")

    for attr in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, attr, forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)

    home = tmp_path / "probe-home"
    home.mkdir(mode=0o700)
    service = InProcessDelivery(home, tmp_path, _resources(tmp_path / "probe-res.json"))
    try:
        for harness, version, expected_adapter, expected_status in (
            ("codex", "0.174.0", "codex_exec", "verified"),
            ("codex", "0.175.0", "codex_exec", "verified"),
            ("dsh", "0.2.2-rc.5", "dsh_headless", "verified"),
            ("dsh", "0.3.0", "dsh_headless", "unverified_version"),
        ):
            binary, log = _probe_binary(tmp_path, harness, version)
            result = service.cli(
                "harness.probe",
                scope_id="authority",
                harness=harness,
                binary=str(binary),
                family=harness,
            )
            assert result["found"] is True, result
            assert result["version"] == version, result
            assert result["adapter"] == expected_adapter, result
            assert result["version_status"] == expected_status, result
            invocations = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            assert all(args in (["--version"], ["--help"], ["exec", "--help"]) for args in invocations), invocations
        assert calls == [], calls
    finally:
        service.close()


def test_r83_discover_harness_session_and_resolve_wakeup_callback_cli_and_mcp(tmp_path, monkeypatch):
    """Verify `discover_harness_session` and `resolve_wakeup_callback` for `agy`, `dsh`, `codex` across CLI & MCP."""
    assert hasattr(wakeup_harnesses, "discover_harness_session"), "Missing discover_harness_session"
    assert hasattr(wakeup_harnesses, "resolve_wakeup_callback"), "Missing resolve_wakeup_callback"

    csrf_secret = "m22-agy-csrf-secret-must-never-echo-42"
    ls_server, ls_port, ls_calls = _start_connect_http_server(
        conversations=[
            {"id": "agy-conv-ls-top-01", "state": {"runState": "RUN_STATE_IDLE"}},
            {"id": "agy-conv-ls-older-02", "state": {"runState": "RUN_STATE_IDLE"}},
        ],
        expected_csrf=csrf_secret,
    )
    try:
        # 1) `agy`: env `ANTIGRAVITY_CONVERSATION_ID` takes priority over LS discovery
        monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "agy-conv-env-99")
        monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", f"127.0.0.1:{ls_port}")
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", csrf_secret)
        disc_agy_env = wakeup_harnesses.discover_harness_session("agy")
        assert _extract_discovered_session_id(disc_agy_env) == "agy-conv-env-99", disc_agy_env
        assert csrf_secret not in json.dumps(disc_agy_env, default=str), disc_agy_env

        # 2) `agy`: fallback to loopback `ANTIGRAVITY_LS_ADDRESS` `ConversationService/ListConversations`
        monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
        disc_agy_ls = wakeup_harnesses.discover_harness_session("agy")
        assert _extract_discovered_session_id(disc_agy_ls) == "agy-conv-ls-top-01", disc_agy_ls
        assert csrf_secret not in json.dumps(disc_agy_ls, default=str), disc_agy_ls
        assert any("ConversationService/ListConversations" in c["path"] for c in ls_calls), ls_calls

        # 3) `dsh`: `DSH_SESSION_ID` takes priority, then `$DSH_HOME/sessions` latest JSONL file (ignoring symlinks)
        dsh_home = tmp_path / "dsh-home"
        sessions_dir = dsh_home / "sessions"
        sessions_dir.mkdir(parents=True)
        old_sess = sessions_dir / "dsh-old-001.jsonl"
        old_sess.write_text(json.dumps({"type": "session", "sessionId": "dsh-old-001"}) + "\n", encoding="utf-8")
        latest_sess = sessions_dir / "dsh-latest-002.jsonl"
        latest_sess.write_text(json.dumps({"type": "session", "sessionId": "dsh-latest-002"}) + "\n", encoding="utf-8")
        now = time.time()
        os.utime(old_sess, (now - 120, now - 120))
        os.utime(latest_sess, (now - 10, now - 10))
        escaped = tmp_path / "outside-dsh.jsonl"
        escaped.write_text(json.dumps({"type": "session", "sessionId": "dsh-symlink-evil"}) + "\n", encoding="utf-8")
        os.utime(escaped, (now, now))
        sym_sess = sessions_dir / "dsh-symlink-evil.jsonl"
        sym_sess.symlink_to(escaped)

        monkeypatch.setenv("DSH_HOME", str(dsh_home))
        monkeypatch.setenv("DSH_SESSION_ID", "dsh-env-77")
        assert _extract_discovered_session_id(wakeup_harnesses.discover_harness_session("dsh")) == "dsh-env-77"
        monkeypatch.delenv("DSH_SESSION_ID", raising=False)
        assert _extract_discovered_session_id(wakeup_harnesses.discover_harness_session("dsh")) == "dsh-latest-002"

        # 4) `codex`: `CODEX_THREAD_ID`
        monkeypatch.setenv("CODEX_THREAD_ID", "codex-thread-abc-123")
        assert _extract_discovered_session_id(wakeup_harnesses.discover_harness_session("codex")) == "codex-thread-abc-123"

        # 5) `resolve_wakeup_callback` directly (short *_API_KEY doesn't falsely drop loopback `remote`,
        #    while embedded short *_API_KEY in a session identifier is still blocked)
        assert wakeup_harnesses.discover_harness_session(
            "codex", env={"EXAMPLE_API_KEY": "demoKey", "CODEX_THREAD_ID": "thread-demoKey-123"}
        ) is None
        short_remote = wakeup_harnesses.discover_harness_session(
            "agy",
            env={
                "ANTIGRAVITY_CONVERSATION_ID": "agy-conv-clean",
                "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{ls_port}",
                "DUMMY_SHORT_API_KEY": "1",
            },
        )
        assert short_remote == {
            "conversation_id": "agy-conv-clean",
            "remote": f"http://127.0.0.1:{ls_port}",
        }, short_remote
        for raw_cb, expected_field, expected_val in (
            ({"harness": "agy", "conversation_id": "auto"}, "conversation_id", "agy-conv-ls-top-01"),
            ({"harness": "dsh", "session_id": "auto"}, "session_id", "dsh-latest-002"),
            ({"harness": "codex", "session_id": "auto"}, "session_id", "codex-thread-abc-123"),
        ):
            cb_copy = deepcopy(raw_cb)
            returned = wakeup_harnesses.resolve_wakeup_callback(cb_copy)
            resolved = returned if isinstance(returned, dict) else cb_copy
            assert resolved[expected_field] == expected_val, (raw_cb, resolved)
            if raw_cb["harness"] == "agy":
                assert resolved.get("remote") == f"http://127.0.0.1:{ls_port}", resolved
            assert csrf_secret not in json.dumps(resolved, default=str), resolved

        # 6) Wired into `cli/main.py` (`wave.start` and `wave.advance`)
        cli_captured: list[tuple[str, dict]] = []

        async def fake_cli_request(command, payload, home=None):
            cli_captured.append((command, deepcopy(payload)))
            return {"accepted": True, "result": {"wave_job_id": "wj-cli-1", "status": "RUNNING"}}

        fake_home = tmp_path / "fake-cli-home"
        fake_home.mkdir(mode=0o700)
        (fake_home / "delivery.sock").write_text("", encoding="utf-8")
        monkeypatch.setattr(cli_main, "request", fake_cli_request)
        for cmd_name, raw_cb, field, expected in (
            ("wave.start", {"harness": "dsh", "session_id": "auto"}, "session_id", "dsh-latest-002"),
            ("wave.advance", {"harness": "agy", "conversation_id": "auto"}, "conversation_id", "agy-conv-ls-top-01"),
        ):
            payload = {"scope_id": "demo", "request_id": f"r-{cmd_name}", "config_groups": ["local"], "callback": raw_cb}
            monkeypatch.setattr(
                sys,
                "argv",
                ["deliveryctl", "--home", str(fake_home), cmd_name, "--payload", json.dumps(payload)],
            )
            cli_main.main()
            sent_cmd, sent_payload = cli_captured[-1]
            assert sent_cmd == cmd_name and sent_payload["callback"][field] == expected, sent_payload
            assert csrf_secret not in json.dumps(sent_payload, default=str), sent_payload

        # 7) Wired into `mcp_facade.py` (`delivery_wave_start` and `delivery_wave_advance`)
        mcp_captured: list[tuple[str, dict]] = []

        async def fake_mcp_request(command, payload, home=None, token=None):
            mcp_captured.append((command, deepcopy(payload)))
            return {"accepted": True, "result": {"wave_job_id": "wj-mcp-1", "status": "RUNNING"}}

        monkeypatch.setenv("COCO_TOKEN", "tok-m22-mcp-test")
        monkeypatch.setattr(mcp_facade, "request", fake_mcp_request)
        asyncio.run(
            mcp_facade.delivery_wave_start(
                project_id="demo",
                request_id="mcp-ws-1",
                config_groups=["local"],
                callback={"harness": "dsh", "session_id": "auto"},
            )
        )
        assert mcp_captured[-1][0] == "wave.start"
        assert mcp_captured[-1][1]["callback"]["session_id"] == "dsh-latest-002", mcp_captured[-1]

        asyncio.run(
            mcp_facade.delivery_wave_advance(
                project_id="demo",
                request_id="mcp-wa-1",
                config_groups=["local"],
                async_mode=True,
                callback={"harness": "agy", "conversation_id": "auto"},
            )
        )
        assert mcp_captured[-1][0] == "wave.advance"
        assert mcp_captured[-1][1]["callback"]["conversation_id"] == "agy-conv-ls-top-01", mcp_captured[-1]
        assert csrf_secret not in json.dumps(mcp_captured[-1][1], default=str), mcp_captured[-1]
    finally:
        ls_server.shutdown()
        ls_server.server_close()


def test_r83_codex_app_server_forkless_runner_retry_and_codex_exec_progress(tmp_path):
    """Verify `codex_app_server` forkless JSON-RPC sequence, retry `thread/resume` fallback, and `codex_exec` progress."""
    assert "codex_app_server" in cli_harnesses.ADAPTERS, cli_harnesses.ADAPTERS
    assert resources.HARNESS_FAMILY_ALIASES.get("codex_app_server") == "codex", resources.HARNESS_FAMILY_ALIASES

    rpc_log = tmp_path / "codex-app-server-rpc.jsonl"
    scenario_file = tmp_path / "codex-app-server-scenario.json"
    mock_codex = _make_executable(
        tmp_path / "bin-codex-app" / "codex",
        f"""
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.175.0")
    raise SystemExit(0)
if args in (["--help"], ["exec", "--help"]):
    print("exec --json --sandbox -C -m")
    raise SystemExit(0)

assert "COCO_TOKEN" not in os.environ, "Worker received COCO_TOKEN"
log_path = Path({str(rpc_log)!r})
cfg = json.loads(Path({str(scenario_file)!r}).read_text(encoding="utf-8"))

if args and args[0] == "exec":
    if "-C" in args:
        os.chdir(args[args.index("-C") + 1])
    print(json.dumps({{"type": "thread.started", "thread_id": "thr-exec-stream-01"}}), flush=True)
    print(json.dumps({{"type": "turn.started"}}), flush=True)
    Path("artifact.txt").write_text("codex-exec-progress-ok\\n", encoding="utf-8")
    print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "exec done"}}}}), flush=True)
    print(json.dumps({{"type": "turn.completed"}}), flush=True)
    raise SystemExit(0)

assert "app-server" in args and "--stdio" in args, f"Expected app-server --stdio, got {{args!r}}"

behavior = cfg["behavior"]
thread_id = cfg.get("thread_id", "thr-forkless-01")
active_cwd = os.getcwd()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(msg) + "\\n")
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {{}}
    if method == "initialize":
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"userAgent": "codex-mock/0.175.0"}}}}), flush=True)
    elif method == "initialized":
        continue
    elif method == "thread/start":
        if params.get("cwd"):
            active_cwd = params["cwd"]
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"thread": {{"id": thread_id}}, "threadId": thread_id}}}}), flush=True)
    elif method == "thread/resume":
        if behavior == "resume_fails_fallback_start":
            print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32600, "message": "thread not found"}}}}), flush=True)
        else:
            tid = params.get("threadId") or thread_id
            thread_id = tid
            if params.get("cwd"):
                active_cwd = params["cwd"]
            print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"thread": {{"id": tid}}, "threadId": tid}}}}), flush=True)
    elif method == "thread/name/set":
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{}}}}), flush=True)
    elif method == "turn/start":
        turn_id = "turn-01"
        print(json.dumps({{"jsonrpc": "2.0", "id": req_id, "result": {{"turn": {{"id": turn_id, "status": "inProgress"}}, "turnId": turn_id}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "turn/started", "params": {{"threadId": thread_id, "turn": {{"id": turn_id, "status": "inProgress"}}}}}}), flush=True)
        if behavior == "fail_turn":
            print(json.dumps({{"jsonrpc": "2.0", "method": "turn/completed", "params": {{"threadId": thread_id, "turn": {{"id": turn_id, "status": "failed", "error": {{"message": "synthetic turn error"}}}}}}}}), flush=True)
            raise SystemExit(1)
        Path(active_cwd, "artifact.txt").write_text(cfg.get("content", "forkless-v1\\n"), encoding="utf-8")
        print(json.dumps({{"jsonrpc": "2.0", "method": "item/completed", "params": {{"threadId": thread_id, "turnId": turn_id, "item": {{"type": "agentMessage", "text": "completed"}}}}}}), flush=True)
        print(json.dumps({{"jsonrpc": "2.0", "method": "turn/completed", "params": {{"threadId": thread_id, "turn": {{"id": turn_id, "status": "completed"}}}}}}), flush=True)
        break
raise SystemExit(0)
""",
    )

    with TemporaryDirectory(prefix="cc-m22-cas-") as home_dir:
        repo = tmp_path / "repo-cas"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        base = commit_files(repo, {"artifact.txt": "base\n"})
        res_file = tmp_path / "cas-resources.json"
        res_file.write_text(
            json.dumps(
                {
                    "g": {
                        "maxConcurrent": 2,
                        "pool": {
                            "test": [
                                {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_app_server"},
                                {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_app_server"},
                            ],
                            "develop": [
                                {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_app_server"},
                                {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_app_server"},
                            ],
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        daemon = LocalDelivery(Path(home_dir), repo, res_file)
        try:
            daemon.start()
            app_server_inv = {
                "mode": "cli",
                "adapter": "codex_app_server",
                "binary": str(mock_codex),
                "harness_family": "codex",
            }

            # 1) Fresh forkless run
            scenario_file.write_text(
                json.dumps({"behavior": "ok", "thread_id": "thr-forkless-01", "content": "forkless-output\n"}),
                encoding="utf-8",
            )
            proj1 = _RunnerProject(
                daemon,
                repo,
                project_id="cas-fresh",
                kind="change",
                owned_paths=["artifact.txt"],
                observe_harnesses=("codex_app_server",),
            )
            prep1 = proj1.prepare(base, branch="coco/cas-fresh")
            ended1 = _run_attempt_via_runner(proj1, app_server_inv, model="gpt-6.2-sol", effort="high")
            assert ended1["state"] == "SUCCEEDED" and ended1["terminal_confirmed"] is True, ended1

            msgs1 = _read_jsonl(rpc_log)
            methods1 = [m.get("method") for m in msgs1]
            assert methods1[:3] == ["initialize", "initialized", "thread/start"], methods1
            assert methods1[-1] == "turn/start", methods1
            assert "thread/fork" not in methods1, methods1
            assert set(methods1[3:-1]) <= {"thread/name/set"}, methods1
            assert msgs1[0]["params"]["clientInfo"]["name"] == "vscode", msgs1[0]
            assert msgs1[2]["params"].get("ephemeral") is False, msgs1[2]
            assert "forkedFromId" not in msgs1[2]["params"] and "forked_from_id" not in msgs1[2]["params"], msgs1[2]

            prog1 = _attempt_live_progress(daemon.home, ended1["attempt_id"])
            assert prog1 is not None and prog1.get("adapter") == "codex_app_server", prog1
            assert prog1.get("conversation_id") == "thr-forkless-01", prog1
            assert git(Path(prep1["workspace"]), "show", "HEAD:artifact.txt") == "forkless-output"

            # 2) Same-worktree `task.retry` uses `thread/resume`, and falls back to `thread/start` on error
            scenario_file.write_text(
                json.dumps({"behavior": "fail_turn", "thread_id": "thr-retry-fail-02"}),
                encoding="utf-8",
            )
            proj2 = _RunnerProject(daemon, repo, project_id="cas-retry", kind="change", owned_paths=["artifact.txt"])
            proj2.prepare(base, branch="coco/cas-retry")
            fail2 = _run_attempt_via_runner(proj2, app_server_inv, model="gpt-6.2-sol", effort="high")
            assert fail2["state"] == "FAILED", fail2
            task2 = proj2.read("task.get", task_id="work")
            retried2 = proj2.write(
                "task.retry",
                task_id="work",
                expected_revision=task2["revision"],
                reason="Retry codex_app_server in same worktree.",
            )
            assert retried2.get("resume_conversation_id") == "thr-retry-fail-02", retried2

            before_retry_msgs = len(_read_jsonl(rpc_log))
            scenario_file.write_text(
                json.dumps(
                    {
                        "behavior": "resume_fails_fallback_start",
                        "thread_id": "thr-fallback-fresh-03",
                        "content": "fallback-after-resume-error\n",
                    }
                ),
                encoding="utf-8",
            )
            ok2 = _run_attempt_via_runner(proj2, app_server_inv, model="gpt-6.2-sol", effort="high")
            assert ok2["state"] == "SUCCEEDED" and ok2["terminal_confirmed"] is True, ok2
            retry_msgs = _read_jsonl(rpc_log)[before_retry_msgs:]
            retry_methods = [m.get("method") for m in retry_msgs]
            assert "thread/resume" in retry_methods and "thread/start" in retry_methods, retry_methods
            assert retry_methods.index("thread/resume") < retry_methods.index("thread/start"), retry_methods
            assert "thread/fork" not in retry_methods, retry_methods
            resume_req = next(m for m in retry_msgs if m.get("method") == "thread/resume")
            assert resume_req["params"].get("threadId") == "thr-retry-fail-02", resume_req

            # 2b) Successful `thread/resume` retry with changed model forwards updated `model` & `runtimeWorkspaceRoots`
            scenario_file.write_text(
                json.dumps({"behavior": "fail_turn", "thread_id": "thr-resume-ok-04"}),
                encoding="utf-8",
            )
            proj2b = _RunnerProject(daemon, repo, project_id="cas-resume-ok", kind="change", owned_paths=["artifact.txt"])
            prep2b = proj2b.prepare(base, branch="coco/cas-resume-ok")
            fail2b = _run_attempt_via_runner(proj2b, app_server_inv, model="gpt-6.2-sol", effort="high")
            assert fail2b["state"] == "FAILED", fail2b
            task2b = proj2b.read("task.get", task_id="work")
            retried2b = proj2b.write(
                "task.retry",
                task_id="work",
                expected_revision=task2b["revision"],
                effort="medium",
                reason="Retry codex_app_server with switched model/effort.",
            )
            assert retried2b.get("resume_conversation_id") == "thr-resume-ok-04", retried2b
            rec2b_after = proj2b.read("task.get", task_id="work")
            cands2b = proj2b.read("resources.candidates", role=rec2b_after["role"], config_groups=["g"])["candidates"]
            astra_opt = next(c for c in cands2b if c["entry"]["model"] == "gpt-6-astra")
            chain2b = proj2b.write(
                "subagent.plan_chain",
                task_id="work",
                expected_revision=rec2b_after["task_revision"],
                config_groups=["g"],
                ordered_option_ids=[astra_opt["option_id"]],
                max_attempts_per_candidate=3,
                max_total_attempts=3,
                selection_reason="task.dispatch",
            )

            before_resume_ok_msgs = len(_read_jsonl(rpc_log))
            scenario_file.write_text(
                json.dumps(
                    {
                        "behavior": "ok",
                        "thread_id": "thr-resume-ok-04",
                        "content": "resumed-with-updated-model\n",
                    }
                ),
                encoding="utf-8",
            )
            held2b = proj2b.write(
                "subagent.reserve",
                task_id="work",
                expected_revision=rec2b_after["task_revision"],
                chain_id=chain2b["chain_id"],
                invocation=app_server_inv,
                requested_model="gpt-6-astra",
                requested_effort="medium",
            )
            proj2b.write("subagent.start", **start_arguments(held2b))
            ok2b = proj2b.wait_for_attempt(held2b["attempt_id"], TERMINAL_ATTEMPT_STATES, timeout=POLL_DEADLINE_SECONDS)
            assert ok2b["state"] == "SUCCEEDED" and ok2b["terminal_confirmed"] is True, ok2b
            resume_ok_msgs = _read_jsonl(rpc_log)[before_resume_ok_msgs:]
            resume_ok_methods = [m.get("method") for m in resume_ok_msgs]
            assert "thread/resume" in resume_ok_methods and "thread/start" not in resume_ok_methods, resume_ok_methods
            resume_ok_req = next(m for m in resume_ok_msgs if m.get("method") == "thread/resume")
            turn_ok_req = next(m for m in resume_ok_msgs if m.get("method") == "turn/start")
            assert resume_ok_req["params"].get("model") == "gpt-6-astra", resume_ok_req
            assert str(Path(prep2b["workspace"])) in (resume_ok_req["params"].get("runtimeWorkspaceRoots") or []), resume_ok_req
            assert turn_ok_req["params"].get("model") == "gpt-6-astra", turn_ok_req
            assert str(Path(prep2b["workspace"])) in (turn_ok_req["params"].get("runtimeWorkspaceRoots") or []), turn_ok_req

            # 3) `_run_codex_exec` also streams `progress.json` (`adapter="codex_exec"`, `conversation_id=thread_id`)
            proj3 = _RunnerProject(daemon, repo, project_id="codex-exec-prog", kind="change", owned_paths=["artifact.txt"])
            proj3.prepare(base, branch="coco/codex-exec-prog")
            exec_inv = {
                "mode": "cli",
                "adapter": "codex_exec",
                "binary": str(mock_codex),
                "harness_family": "codex",
            }
            ended3 = _run_attempt_via_runner(proj3, exec_inv, model="gpt-6.2-sol", effort="high")
            assert ended3["state"] == "SUCCEEDED" and ended3["terminal_confirmed"] is True, ended3
            prog3 = _attempt_live_progress(daemon.home, ended3["attempt_id"])
            assert prog3 is not None and prog3.get("adapter") == "codex_exec", prog3
            assert prog3.get("conversation_id") == "thr-exec-stream-01", prog3
            status3 = proj3.read("subagent.status", attempt_id=ended3["attempt_id"])
            assert (status3.get("live_progress") or {}).get("adapter") == "codex_exec", status3
            assert (status3.get("live_progress") or {}).get("conversation_id") == "thr-exec-stream-01", status3
        finally:
            daemon.close()


# =============================================================================
# COCO-BETA-R84: Unified WakeupAdapter Capability Tiering & Mid-turn `turn/steer`
# =============================================================================


def test_r84_wakeup_registry_and_delivery_mode_validation():
    """Verify `dsh` registration and unified `delivery_mode`/`remote` validation across `codex`, `agy`, `dsh`."""
    adapters = set(wakeup_harnesses.list_wakeup_adapters())
    assert {"dsh", "agy", "codex", "file_signal"} <= adapters, adapters

    for harness, id_field, sample_id in (
        ("codex", "session_id", "codex-sess-01"),
        ("agy", "conversation_id", "agy-conv-01"),
        ("dsh", "session_id", "dsh-sess-01"),
    ):
        for mode in ("auto", "steer", "queue", "resume"):
            validated = wakeup_harnesses.validate_wakeup(
                {"harness": harness, id_field: sample_id, "delivery_mode": mode}
            )
            assert validated["harness"] == harness and validated["delivery_mode"] == mode, validated

        for bad_mode in ("invalid", "interrupt", "", 123, True):
            with pytest.raises(DeliveryError) as err:
                wakeup_harnesses.validate_wakeup(
                    {"harness": harness, id_field: sample_id, "delivery_mode": bad_mode}
                )
            assert err.value.code == "INPUT_INVALID", (harness, bad_mode, err.value.as_dict())

        for bad_remote in (
            "unix:///tmp/../etc/passwd",
            "ws://evil.example.com:8765",
            "http://10.0.0.5:8080",
            "ws://192.168.1.10:9000",
        ):
            with pytest.raises(DeliveryError) as err:
                wakeup_harnesses.validate_wakeup(
                    {"harness": harness, id_field: sample_id, "remote": bad_remote}
                )
            assert err.value.code == "INPUT_INVALID", (harness, bad_remote, err.value.as_dict())

    with pytest.raises(DeliveryError) as fs_err:
        wakeup_harnesses.validate_wakeup(
            {"harness": "file_signal", "signal_path": "/tmp/sig.json", "delivery_mode": "steer"}
        )
    assert fs_err.value.code == "INPUT_INVALID"


@pytest.mark.parametrize("transport", ["unix", "ws"])
def test_r84_codex_turn_steer_and_degradation_over_unix_and_websocket(tmp_path, monkeypatch, transport):
    """Verify real Unix socket & loopback WebSocket `turn/steer`, fail-closed `steer`, and `auto` -> `queue` fallback."""
    session_id = f"sess-r84-{transport}-01"
    codex_log = tmp_path / f"codex-cli-{transport}.jsonl"
    bin_dir = tmp_path / f"bin-{transport}"
    _make_executable(
        bin_dir / "codex",
        f"""
import json, sys
from pathlib import Path
with Path({str(codex_log)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{"argv": sys.argv[1:]}}) + "\\n")
raise SystemExit(0)
""",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    msg = f"Wave completed on {transport}"
    payload = {"wave_job_id": f"wj-{transport}", "status": "COMPLETED"}

    # 1) Active turn (`inProgress`) -> `steer` AND `auto` invoke `turn/steer` directly (zero CLI calls)
    for mode in ("steer", "auto"):
        with _MockCodexAppServerEndpoint(transport, session_id=session_id, active_turn_id="turn-active-42") as srv:
            receipt = wakeup_harnesses.dispatch_wakeup(
                {"harness": "codex", "session_id": session_id, "remote": srv.remote, "delivery_mode": mode},
                msg,
                payload=payload,
            )
            assert receipt["delivered"] is True and receipt["status"] == "DELIVERED", receipt
            assert receipt.get("delivery_mode") == "steer", receipt
            assert receipt.get("capability_tier") == "steer", receipt
            assert receipt.get("steered_turn_id") == "turn-active-42", receipt
            steer_reqs = [r for r in srv.requests if r.get("method") == "turn/steer"]
            assert len(steer_reqs) == 1, srv.requests
            params = steer_reqs[0]["params"]
            assert params.get("threadId") == session_id, params
            assert params.get("expectedTurnId") == "turn-active-42", params
            assert msg in json.dumps(params.get("input"), ensure_ascii=False), params
    assert not codex_log.exists(), "Successful turn/steer must not fall back to codex CLI subprocess"

    # 2) Idle (no inProgress turn) & activeTurnNotSteerable -> `steer` fails closed; `auto` degrades to Tier 2 `queue`
    for active_turn, non_steerable, allowed_reasons in (
        (None, False, {"NO_ACTIVE_TURN", "TURN_NOT_STEERABLE"}),
        ("turn-locked-99", True, {"TURN_NOT_STEERABLE"}),
    ):
        with _MockCodexAppServerEndpoint(
            transport, session_id=session_id, active_turn_id=active_turn, non_steerable=non_steerable
        ) as srv:
            before_cli = len(_read_jsonl(codex_log)) if codex_log.exists() else 0
            steer_fail = wakeup_harnesses.dispatch_wakeup(
                {"harness": "codex", "session_id": session_id, "remote": srv.remote, "delivery_mode": "steer"},
                msg,
                payload=payload,
            )
            assert steer_fail["delivered"] is False and steer_fail["status"] == "FAILED", steer_fail
            assert steer_fail.get("reason") in allowed_reasons, steer_fail
            after_steer_cli = len(_read_jsonl(codex_log)) if codex_log.exists() else 0
            assert after_steer_cli == before_cli, "delivery_mode='steer' must fail closed without spawning CLI"

            auto_degraded = wakeup_harnesses.dispatch_wakeup(
                {"harness": "codex", "session_id": session_id, "remote": srv.remote, "delivery_mode": "auto"},
                msg,
                payload=payload,
            )
            assert auto_degraded["delivered"] is True and auto_degraded["status"] == "DELIVERED", auto_degraded
            assert auto_degraded.get("delivery_mode") == "queue", auto_degraded
            assert auto_degraded.get("capability_tier") == "queue", auto_degraded
            cli_calls = _read_jsonl(codex_log)[before_cli:]
            assert len(cli_calls) == 1, cli_calls
            _assert_queue_argv_strict(
                cli_calls[0]["argv"], session_id=session_id, message=msg, expected_remote=srv.remote
            )


def test_r84_codex_desktop_locked_queue_first_and_offline_resume_tiers(tmp_path, monkeypatch):
    """Verify default no-remote Desktop locked session keeps R74 `queue_first` (`capability_tier='queue'`)."""
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir(mode=0o700)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    codex_log = tmp_path / "codex-desktop.jsonl"
    bin_dir = tmp_path / "bin-desktop"
    _make_executable(
        bin_dir / "codex",
        f"""
import json, sys
from pathlib import Path
stdin_data = sys.stdin.read() if sys.argv[1:3] == ["exec", "resume"] else ""
with Path({str(codex_log)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{"argv": sys.argv[1:], "stdin": stdin_data}}) + "\\n")
raise SystemExit(0)
""",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    # Locked Desktop session (no remote) -> queue_first + capability_tier="queue"
    locked_sid = "sess-desktop-locked-01"
    lock_path = codex_home / "thread-writer-locks" / f"{locked_sid}.lock"
    with _hold_writer_lock(lock_path):
        receipt_q = wakeup_harnesses.dispatch_wakeup(
            {"harness": "codex", "session_id": locked_sid},
            "Wave done on locked desktop.",
            payload={"wave_job_id": "wj-locked", "status": "COMPLETED"},
        )
    assert receipt_q["delivered"] is True and receipt_q.get("strategy") == "queue_first", receipt_q
    assert receipt_q.get("delivery_mode") == "queue", receipt_q
    assert receipt_q.get("capability_tier") == "queue", receipt_q
    calls = _read_jsonl(codex_log)
    assert len(calls) == 1, calls
    _assert_queue_argv_strict(
        calls[0]["argv"], session_id=locked_sid, message="Wave done on locked desktop.", expected_remote=None
    )

    # Offline unlocked session (no remote) -> resume + capability_tier="resume"
    offline_sid = "sess-desktop-offline-02"
    receipt_r = wakeup_harnesses.dispatch_wakeup(
        {"harness": "codex", "session_id": offline_sid},
        "Wave done offline.",
        payload={"wave_job_id": "wj-offline", "status": "COMPLETED"},
    )
    assert receipt_r["delivered"] is True and receipt_r.get("capability_tier") == "resume", receipt_r
    calls2 = _read_jsonl(codex_log)
    assert len(calls2) == 2 and calls2[1]["argv"][:2] == ["exec", "resume"], calls2[1]


def test_r84_dsh_and_agy_wakeup_env_sanitization_and_run_state_handling(tmp_path, monkeypatch):
    """Verify `dsh` & `agy` wakeup argv, proxy env forwarding, secret stripping, and `agy` `GetConversation` handling."""
    bin_dir = tmp_path / "bin-dsh-agy-wk"
    dsh_wk_log = tmp_path / "dsh-wk.jsonl"
    agy_wk_log = tmp_path / "agy-wk.jsonl"
    _make_executable(
        bin_dir / "dsh",
        f"""
import json, os, sys
from pathlib import Path
with Path({str(dsh_wk_log)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{"argv": sys.argv, "env": dict(os.environ)}}) + "\\n")
print(json.dumps({{"type": "session", "sessionId": "dsh-wk-01"}}))
print(json.dumps({{"type": "final", "sessionId": "dsh-wk-01", "reason": {{"kind": "completed"}}}}))
raise SystemExit(0)
""",
    )
    _make_executable(
        bin_dir / "agy",
        f"""
import json, os, sys
from pathlib import Path
with Path({str(agy_wk_log)!r}).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({{"argv": sys.argv, "env": dict(os.environ)}}) + "\\n")
print(json.dumps({{"status": "SUCCESS", "response": "ok"}}))
raise SystemExit(0)
""",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("COCO_TOKEN", "forbidden-coco-token-m22")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-forbidden-openai-m22")
    csrf_secret = "forbidden-agy-csrf-m22-wakeup"
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", csrf_secret)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:8118")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8118")

    # 1) `dsh` wakeup
    dsh_msg = "Wave completed for dsh leader."
    dsh_receipt = wakeup_harnesses.dispatch_wakeup(
        {"harness": "dsh", "session_id": "dsh-wk-01"},
        dsh_msg,
        payload={"wave_job_id": "wj-dsh-1", "status": "COMPLETED"},
    )
    assert dsh_receipt["delivered"] is True and dsh_receipt["status"] == "DELIVERED", dsh_receipt
    dsh_calls = _read_jsonl(dsh_wk_log)
    assert len(dsh_calls) == 1, dsh_calls
    dsh_argv = dsh_calls[0]["argv"]
    assert Path(dsh_argv[0]).name == "dsh", dsh_argv
    assert dsh_argv[1:4] == ["--profile", "headless", "--json"], dsh_argv
    assert "--session-id" in dsh_argv and dsh_argv[dsh_argv.index("--session-id") + 1] == "dsh-wk-01", dsh_argv
    assert "--approval-policy" in dsh_argv and dsh_argv[dsh_argv.index("--approval-policy") + 1] == "never", dsh_argv
    assert dsh_argv[-1] == dsh_msg, dsh_argv
    dsh_env = dsh_calls[0]["env"]
    for forbidden_key in ("COCO_TOKEN", "OPENAI_API_KEY", "ANTIGRAVITY_CSRF_TOKEN"):
        assert forbidden_key not in dsh_env, (forbidden_key, dsh_env)
    assert dsh_env.get("HTTP_PROXY") == "http://127.0.0.1:8118", dsh_env
    assert dsh_env.get("HTTPS_PROXY") == "http://127.0.0.1:8118", dsh_env
    assert csrf_secret not in json.dumps(dsh_receipt, default=str), dsh_receipt

    # `dsh` explicit `steer` fails closed without spawning `dsh`
    dsh_steer = wakeup_harnesses.dispatch_wakeup(
        {"harness": "dsh", "session_id": "dsh-wk-01", "delivery_mode": "steer"},
        "Steer dsh unsupported.",
        payload={"wave_job_id": "wj-dsh-steer", "status": "COMPLETED"},
    )
    assert dsh_steer["delivered"] is False and dsh_steer["status"] == "FAILED", dsh_steer
    assert dsh_steer.get("reason") == "STEER_UNAVAILABLE", dsh_steer
    assert len(_read_jsonl(dsh_wk_log)) == 1, "dsh steer failure must not spawn dsh CLI"

    # 2) `agy` wakeup with loopback `GetConversation`
    running_conv = "agy-conv-running-1"
    backoff_conv = "agy-conv-backoff-2"
    idle_conv = "agy-conv-idle-3"
    ls_server, ls_port, ls_calls = _start_connect_http_server(
        conversations=[],
        get_states={
            running_conv: ["RUN_STATE_RUNNING"],
            backoff_conv: ["RUN_STATE_RUNNING", "RUN_STATE_IDLE"],
            idle_conv: ["RUN_STATE_IDLE"],
        },
        expected_csrf=csrf_secret,
    )
    no_csrf_server, no_csrf_port, no_csrf_calls = _start_connect_http_server(
        conversations=[],
        get_states={idle_conv: ["RUN_STATE_IDLE"]},
        expected_csrf=None,
    )
    try:
        # Security binding: daemon's `ANTIGRAVITY_CSRF_TOKEN` MUST NOT be sent to a caller-selected `remote`
        # when `ANTIGRAVITY_LS_ADDRESS` is unset OR points to a different port.
        monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
        remote_url = f"http://127.0.0.1:{ls_port}"
        agy_steer_unconfigured_csrf = wakeup_harnesses.dispatch_wakeup(
            {"harness": "agy", "conversation_id": idle_conv, "remote": remote_url, "delivery_mode": "steer"},
            "Steer idle agy on unconfigured remote.",
            payload={"wave_job_id": "wj-agy-steer-unconf", "status": "COMPLETED"},
        )
        assert agy_steer_unconfigured_csrf["delivered"] is False and agy_steer_unconfigured_csrf["status"] == "FAILED", agy_steer_unconfigured_csrf
        assert agy_steer_unconfigured_csrf.get("reason") == "STEER_UNAVAILABLE", agy_steer_unconfigured_csrf
        assert ls_calls and all(not call["csrf_present"] and call["csrf"] == "" for call in ls_calls), ls_calls

        # Even with `ANTIGRAVITY_LS_ADDRESS` set to another port, calling a different `remote` strips the token;
        # an unauthenticated loopback server still inspects without receiving the daemon's CSRF token.
        monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", f"127.0.0.1:{ls_port}")
        agy_steer_other_port = wakeup_harnesses.dispatch_wakeup(
            {
                "harness": "agy",
                "conversation_id": idle_conv,
                "remote": f"http://127.0.0.1:{no_csrf_port}",
                "delivery_mode": "steer",
            },
            "Steer idle agy on different unauthenticated loopback port.",
            payload={"wave_job_id": "wj-agy-steer-other", "status": "COMPLETED"},
        )
        assert agy_steer_other_port["delivered"] is False and agy_steer_other_port["status"] == "FAILED", agy_steer_other_port
        assert agy_steer_other_port.get("reason") == "NO_ACTIVE_TURN", agy_steer_other_port
        assert no_csrf_calls and all(not call["csrf_present"] and call["csrf"] == "" for call in no_csrf_calls), no_csrf_calls

        # Matching configured `ANTIGRAVITY_LS_ADDRESS` (including `localhost` vs `127.0.0.1` normalization) attaches CSRF.
        agy_steer_remote_idle = wakeup_harnesses.dispatch_wakeup(
            {
                "harness": "agy",
                "conversation_id": idle_conv,
                "remote": f"http://localhost:{ls_port}",
                "delivery_mode": "steer",
            },
            "Steer idle agy via matching configured remote.",
            payload={"wave_job_id": "wj-agy-steer-idle", "status": "COMPLETED"},
        )
        assert agy_steer_remote_idle["delivered"] is False and agy_steer_remote_idle["status"] == "FAILED", agy_steer_remote_idle
        assert agy_steer_remote_idle.get("reason") == "NO_ACTIVE_TURN", agy_steer_remote_idle
        assert ls_calls[-1]["csrf"] == csrf_secret, ls_calls[-1]
        assert not agy_wk_log.exists(), "agy steer on idle turn must fail closed without spawning agy CLI"

        monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
        agy_steer_no_remote = wakeup_harnesses.dispatch_wakeup(
            {"harness": "agy", "conversation_id": idle_conv, "delivery_mode": "steer"},
            "Steer agy with no LS address.",
            payload={"wave_job_id": "wj-agy-steer-unavail", "status": "COMPLETED"},
        )
        assert agy_steer_no_remote["delivered"] is False and agy_steer_no_remote["status"] == "FAILED", agy_steer_no_remote
        assert agy_steer_no_remote.get("reason") == "STEER_UNAVAILABLE", agy_steer_no_remote
        assert not agy_wk_log.exists(), "agy steer without remote must fail closed without spawning agy CLI"

        monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", f"127.0.0.1:{ls_port}")
        # `steer` when RUN_STATE_RUNNING -> TURN_NOT_STEERABLE, zero child process, zero CSRF leak
        agy_steer = wakeup_harnesses.dispatch_wakeup(
            {"harness": "agy", "conversation_id": running_conv, "delivery_mode": "steer"},
            "Steer agy active turn.",
            payload={"wave_job_id": "wj-agy-steer", "status": "COMPLETED"},
        )
        assert agy_steer["delivered"] is False and agy_steer["status"] == "FAILED", agy_steer
        assert agy_steer.get("reason") == "TURN_NOT_STEERABLE", agy_steer
        assert csrf_secret not in json.dumps(agy_steer, default=str), agy_steer
        assert not agy_wk_log.exists(), "agy steer failure must not spawn agy CLI"

        # `auto` when RUN_STATE_RUNNING -> bounded backoff -> resumes once idle, zero CSRF in child env or receipt
        agy_auto = wakeup_harnesses.dispatch_wakeup(
            {"harness": "agy", "conversation_id": backoff_conv, "delivery_mode": "auto"},
            "Resume agy after active turn.",
            payload={"wave_job_id": "wj-agy-auto", "status": "COMPLETED"},
        )
        assert agy_auto["delivered"] is True and agy_auto["status"] == "DELIVERED", agy_auto
        assert csrf_secret not in json.dumps(agy_auto, default=str), agy_auto
        agy_calls = _read_jsonl(agy_wk_log)
        assert len(agy_calls) == 1, agy_calls
        agy_argv = agy_calls[0]["argv"]
        assert Path(agy_argv[0]).name == "agy" and "--resume" in agy_argv and backoff_conv in agy_argv, agy_argv
        agy_env = agy_calls[0]["env"]
        for forbidden_key in ("ANTIGRAVITY_CSRF_TOKEN", "COCO_TOKEN", "OPENAI_API_KEY"):
            assert forbidden_key not in agy_env, (forbidden_key, agy_env)
        assert agy_env.get("HTTP_PROXY") == "http://127.0.0.1:8118", agy_env
        assert agy_env.get("HTTPS_PROXY") == "http://127.0.0.1:8118", agy_env
        assert any("ConversationService/GetConversation" in c["path"] for c in ls_calls), ls_calls
    finally:
        no_csrf_server.shutdown()
        no_csrf_server.server_close()
        ls_server.shutdown()
        ls_server.server_close()


# =============================================================================
# COCO-BETA-R85: Stale Wakeup Suppression (`suppressed_stale`) & `notify_on` Modes
# =============================================================================


def test_r85_command_contracts_and_mcp_expose_notify_on_enum(tmp_path):
    """Verify `notify_on` enum `['wave_terminal', 'any_terminal', 'failed_only', 'none']` in contracts & MCP."""
    expected_enum = ["wave_terminal", "any_terminal", "failed_only", "none"]
    home = tmp_path / "r85-contract-home"
    home.mkdir(mode=0o700)
    service = InProcessDelivery(home, tmp_path, _resources(tmp_path / "r85-res.json"))
    try:
        for cmd in ("wave.start", "wave.advance"):
            contract = service.cli("command.contract", scope_id="authority", command=cmd)
            notify_field = contract["fields"]["notify_on"]
            assert notify_field["enum"] == expected_enum, (cmd, notify_field)
    finally:
        service.close()

    tools = {tool.name: tool for tool in asyncio.run(mcp_facade.server.list_tools())}
    for tool_name in ("delivery_wave_start", "delivery_wave_advance"):
        assert tool_name in tools, tools.keys()
        schema = tools[tool_name].inputSchema
        notify_prop = schema["properties"]["notify_on"]
        # Handle both direct `enum` and Pydantic `anyOf: [{"enum": [...]}, {"type": "null"}]`
        found_enums: list[str] = []
        if "enum" in notify_prop:
            found_enums.extend(notify_prop["enum"])
        for branch in notify_prop.get("anyOf", []):
            if isinstance(branch, dict) and "enum" in branch:
                found_enums.extend(branch["enum"])
        assert set(found_enums) == set(expected_enum), (tool_name, notify_prop)


def test_r85_daemon_notify_on_none_and_failed_only_e2e(tmp_path, monkeypatch):
    """Real Daemon E2E for `notify_on='none'` and `notify_on='failed_only'` (COMPLETED vs FAILED)."""
    fail_flag = tmp_path / "worker-fail.flag"
    bin_dir = tmp_path / "bin-r85-worker"
    _make_executable(
        bin_dir / "codex",
        f"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if "-C" in args:
    os.chdir(args[args.index("-C") + 1])
if Path({str(fail_flag)!r}).exists():
    print(json.dumps({{"type": "turn.failed", "error": {{"code": "EXEC_ERR", "message": "intentional failure"}}}}), flush=True)
    raise SystemExit(1)
Path("src/app.mjs").parent.mkdir(parents=True, exist_ok=True)
Path("src/app.mjs").write_text("export const ok = true;\\n", encoding="utf-8")
print(json.dumps({{"type": "thread.started", "thread_id": "thr-r85-1"}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "Analysis complete."}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
raise SystemExit(0)
""",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    res_file = tmp_path / "r85-daemon-res.json"
    res_file.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "local": {
                        "maxConcurrent": 2,
                        "pool": {
                            "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                            "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with TemporaryDirectory(prefix="cc-m22-r85-") as home_dir:
        daemon = LocalDelivery(Path(home_dir), tmp_path, res_file)
        try:
            daemon.start()
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-r85",
                observation={"signal": "HOST_EXPOSED", "source": "m22-r85", "harness": "codex_exec"},
            )

            def _start_and_wait(scope: str, notify_on: str, should_fail: bool) -> tuple[dict, Path]:
                if should_fail:
                    fail_flag.write_text("fail", encoding="utf-8")
                else:
                    fail_flag.unlink(missing_ok=True)
                repo = tmp_path / f"repo-{scope}"
                repo.mkdir()
                git(repo, "init", "--initial-branch=main")
                commit_files(repo, {"README.md": f"{scope}\n"})
                daemon.cli(
                    "project.register",
                    scope_id=scope,
                    request_id=f"reg-{scope}",
                    expected_absent=True,
                    repository_id=f"local-{scope}",
                    name=scope,
                    target_branch="main",
                    workspace=str(repo),
                    policy={},
                )
                daemon.cli(
                    "baseline.confirm",
                    scope_id=scope,
                    request_id=f"base-{scope}",
                    expected_revision=0,
                    baseline={"requirements": [f"Notify mode {notify_on}"]},
                    raw_message="Approve baseline.",
                    actor_id="owner",
                )
                bref = daemon.cli("project.status", scope_id=scope)["project"]["baseline_ref"]
                daemon.cli(
                    "plan.commit",
                    scope_id=scope,
                    request_id=f"plan-{scope}",
                    expected_revision=0,
                    baseline_ref=bref,
                    tasks=[
                        task("t-probe", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                    ],
                )
                daemon.cli("run.start", scope_id=scope, request_id=f"run-{scope}", expected_revision=0)
                sig_file = tmp_path / f"sig-{scope}.json"
                started = asyncio.run(
                    ipc_request(
                        "wave.start",
                        {
                            "scope_id": scope,
                            "request_id": f"ws-{scope}",
                            "config_groups": ["local"],
                            "auto_verify": False,
                            "notify_on": notify_on,
                            "callback": {"harness": "file_signal", "signal_path": str(sig_file)},
                        },
                        home=daemon.home,
                    )
                )
                job_id = started["result"]["wave_job_id"]
                deadline = time.monotonic() + POLL_DEADLINE_SECONDS
                final_view = None
                while time.monotonic() < deadline:
                    view = asyncio.run(
                        ipc_request("wave.status", {"scope_id": scope, "wave_job_id": job_id}, home=daemon.home)
                    )
                    if view["status"] in {"COMPLETED", "FAILED"}:
                        final_view = view
                        break
                    time.sleep(0.05)
                assert final_view is not None, f"Wave {scope} timed out waiting for terminal status"
                return final_view, sig_file

            # 1) `notify_on="none"` -> COMPLETED, SKIPPED / NOTIFY_NONE, no signal file
            view_none, sig_none = _start_and_wait("r85-none", "none", should_fail=False)
            assert view_none["status"] == "COMPLETED", view_none
            assert view_none["wakeup_receipt"]["status"] == "SKIPPED", view_none
            assert view_none["wakeup_receipt"]["reason"] == "NOTIFY_NONE", view_none
            assert view_none["wakeup_receipt"]["delivered"] is False, view_none
            assert not sig_none.exists(), "notify_on='none' must never fire callback"

            # 2) `notify_on="failed_only"` on COMPLETED -> SKIPPED / NOTIFY_FAILED_ONLY, no signal file
            view_fo_ok, sig_fo_ok = _start_and_wait("r85-fo-ok", "failed_only", should_fail=False)
            assert view_fo_ok["status"] == "COMPLETED", view_fo_ok
            assert view_fo_ok["wakeup_receipt"]["status"] == "SKIPPED", view_fo_ok
            assert view_fo_ok["wakeup_receipt"]["reason"] == "NOTIFY_FAILED_ONLY", view_fo_ok
            assert view_fo_ok["wakeup_receipt"]["delivered"] is False, view_fo_ok
            assert not sig_fo_ok.exists(), "notify_on='failed_only' must skip callback on COMPLETED"

            # 3) `notify_on="failed_only"` on FAILED -> DELIVERED, signal file created
            view_fo_fail, sig_fo_fail = _start_and_wait("r85-fo-fail", "failed_only", should_fail=True)
            assert view_fo_fail["status"] == "FAILED", view_fo_fail
            assert view_fo_fail["wakeup_receipt"]["status"] == "DELIVERED", view_fo_fail
            assert view_fo_fail["wakeup_receipt"]["delivered"] is True, view_fo_fail
            assert sig_fo_fail.is_file(), "notify_on='failed_only' must fire callback on FAILED"
        finally:
            daemon.close()


def test_r85_daemon_stale_wakeup_suppression_and_restart_idempotency(tmp_path):
    """Verify deterministic stale suppression (`WAVE_STATUS_CONSUMED`, `VERIFICATION_CONSUMED`,
    `CANDIDATE_FROZEN`, `SUPERSEDED_BY_NEWER_WAVE`), mid-flight non-suppression, and restart idempotency."""

    async def _run_all() -> None:
        with TemporaryDirectory(prefix="cc-m22-stale-") as home_dir:
            home = Path(home_dir)
            res_file = tmp_path / "r85-stale-res.json"
            res_file.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "groups": {
                            "local": {
                                "maxConcurrent": 4,
                                "pool": {
                                    "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                                    "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": "codex"}],
                                },
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            daemon = Daemon(home, res_file)
            operator = Caller("operator", "operator")
            daemon.core.execute(
                "resources.observe",
                {
                    "scope_id": "authority",
                    "request_id": "obs-stale",
                    "observation": {"signal": "HOST_EXPOSED", "source": "m22-stale", "harness": "codex"},
                },
                operator,
            )

            def _prepare_ready_dev_scope(scope: str) -> tuple[Caller, str, count]:
                repo = tmp_path / f"repo-{scope}"
                repo.mkdir()
                git(repo, "init", "--initial-branch=main")
                base = commit_files(
                    repo,
                    {
                        "package.json": json.dumps({"name": scope, "version": "1.0.0", "type": "module"}) + "\n",
                        "src/server/api.mjs": "export function formatCurrency() { return 'stub'; }\n",
                        "public/app.mjs": "export function renderBanner() { return 'stub'; }\n",
                    },
                )
                leader = Caller(f"leader-{scope}", "leader", scope)
                reqs = count(1)
                daemon.core.execute(
                    "project.register",
                    {
                        "scope_id": scope,
                        "request_id": f"reg-{scope}",
                        "expected_absent": True,
                        "repository_id": f"local-{scope}",
                        "name": scope,
                        "target_branch": "main",
                        "workspace": str(repo),
                        "policy": {},
                    },
                    operator,
                )
                daemon.core.execute(
                    "baseline.confirm",
                    {
                        "scope_id": scope,
                        "request_id": f"base-{scope}",
                        "expected_revision": 0,
                        "baseline": {"requirements": ["Stale wakeup suppression"]},
                        "raw_message": "Confirm baseline.",
                        "actor_id": "owner",
                    },
                    operator,
                )
                bref = daemon.core.execute("project.status", {"scope_id": scope}, leader)["project"]["baseline_ref"]
                daemon.core.execute(
                    "plan.commit",
                    {
                        "scope_id": scope,
                        "request_id": f"plan-{scope}",
                        "expected_revision": 0,
                        "baseline_ref": bref,
                        "tasks": [
                            task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                            task("t-dev", owned_paths=["src/server", "public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                        ],
                    },
                    leader,
                )
                daemon.core.execute("run.start", {"scope_id": scope, "request_id": f"run-{scope}", "expected_revision": 0}, leader)
                t_oracle = _complete_native_lease_task(
                    daemon.core, scope, leader, reqs, task_id="t-oracle", analysis_output="Oracle ready."
                )
                manifest = json.loads(
                    daemon.core.execute(
                        "object.get", {"scope_id": scope, "object_ref": t_oracle["output_manifest_ref"]}, leader
                    )["content"]
                )
                rev_ref = daemon.core.execute(
                    "object.put", {"scope_id": scope, "request_id": f"rev-{next(reqs)}", "content": "Approved."} , leader
                )["result"]["object_ref"]
                daemon.core.execute(
                    "oracle.register",
                    {
                        "scope_id": scope,
                        "request_id": f"oreg-{next(reqs)}",
                        "task_id": "t-oracle",
                        "expected_revision": t_oracle["task_revision"],
                        "author_attempt_id": t_oracle["current_attempt_id"],
                        "content_ref": manifest["outputs"][0]["ref"],
                        "review_ref": rev_ref,
                        "oracle_id": "oracle-1",
                        "target_task_ids": ["t-test", "t-dev"],
                    },
                    leader,
                )
                t_oracle = daemon.core.execute("task.get", {"scope_id": scope, "task_id": "t-oracle"}, leader)
                daemon.core.execute(
                    "task.complete",
                    {
                        "scope_id": scope,
                        "request_id": f"comp-o-{next(reqs)}",
                        "task_id": "t-oracle",
                        "expected_revision": t_oracle["revision"],
                        "review_ref": rev_ref,
                    },
                    leader,
                )
                _complete_native_lease_task(
                    daemon.core,
                    scope,
                    leader,
                    reqs,
                    task_id="t-test",
                    files={"tests/app.test.mjs": ROUND1_TEST_CODE},
                    base_commit=base,
                )
                return leader, base, reqs

            async def _start_parked_wave(
                scope: str, leader: Caller, req_id: str, sig: Path, *, auto_verify: bool = False
            ) -> tuple[str, dict, asyncio.Task]:
                started = daemon.wave_start(
                    {
                        "scope_id": scope,
                        "request_id": req_id,
                        "config_groups": ["local"],
                        "task_ids": ["t-dev"],
                        "caller_harness": "codex",
                        "execution_mode": "native_lease",
                        "auto_verify": auto_verify,
                        "test_runner": "node_test",
                        "timeout_seconds": 60,
                        "callback": {"harness": "file_signal", "signal_path": str(sig)},
                    },
                    leader,
                )
                job_id = started["result"]["wave_job_id"]
                task_handle = daemon._wave_jobs[(scope, job_id)]
                deadline = time.monotonic() + POLL_DEADLINE_SECONDS
                while time.monotonic() < deadline:
                    job = daemon.core.store.get(scope, "wave_job", job_id)
                    if job.get("dispatched") is True and job["dispatch"]["granted"]:
                        return job_id, job["dispatch"]["granted"][0], task_handle
                    await asyncio.sleep(0.02)
                raise AssertionError(f"Wave {job_id} did not acquire native_lease attempt in time")

            def _finish_dev_lease(scope: str, leader: Caller, entry: dict, reqs: count) -> None:
                wt = Path(entry["worktree"])
                for rel, content in (("src/server/api.mjs", ROUND1_BE_CODE), ("public/app.mjs", ROUND1_UI_CODE)):
                    dst = wt / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_text(content, encoding="utf-8")
                daemon.core.execute(
                    "lease.release",
                    {
                        "scope_id": scope,
                        "request_id": f"rel-dev-{next(reqs)}",
                        "releases": [{"attempt_id": entry["attempt_id"], "outcome": "SUCCEEDED"}],
                    },
                    leader,
                )

            def _assert_suppressed(scope: str, leader: Caller, job_id: str, sig: Path, expected_reason: str) -> None:
                assert not sig.exists(), f"Suppressed wakeup ({expected_reason}) must not invoke callback"
                view = daemon.core.execute("wave.status", {"scope_id": scope, "wave_job_id": job_id}, leader)
                assert view["status"] == "COMPLETED", view
                receipt = view["wakeup_receipt"]
                assert receipt["delivered"] is False, receipt
                assert receipt["status"] == "SUPPRESSED_STALE", receipt
                assert receipt.get("suppressed_stale") is True, receipt
                assert receipt.get("reason") == expected_reason, receipt
                events = daemon.core.execute("events.read", {"scope_id": scope, "cursor": 0, "limit": 200}, leader)
                assert any(ev["kind"] == "wave.wakeup_suppressed" for ev in events), events

            suppressed_jobs: list[tuple[str, str, Path]] = []
            try:
                # Case 0 (Control): mid-flight `wave.status` polling does NOT suppress wakeup!
                leader0, _, reqs0 = _prepare_ready_dev_scope("stale-midflight")
                sig0 = tmp_path / "sig-midflight.json"
                job0, grant0, handle0 = await _start_parked_wave("stale-midflight", leader0, "w-mid", sig0)
                mid_view = daemon.core.execute("wave.status", {"scope_id": "stale-midflight", "wave_job_id": job0}, leader0)
                assert mid_view["status"] == "RUNNING", mid_view
                _finish_dev_lease("stale-midflight", leader0, grant0, reqs0)
                await daemon._notify_events()
                await asyncio.wait_for(handle0, timeout=POLL_DEADLINE_SECONDS)
                assert sig0.is_file(), "Mid-flight wave.status polling must NOT suppress wakeup"
                end_view0 = daemon.core.execute("wave.status", {"scope_id": "stale-midflight", "wave_job_id": job0}, leader0)
                assert end_view0["wakeup_receipt"]["status"] == "DELIVERED", end_view0

                # Case 1: Post-terminal `wave.status` -> `WAVE_STATUS_CONSUMED`
                leader1, _, reqs1 = _prepare_ready_dev_scope("stale-status")
                sig1 = tmp_path / "sig-status.json"
                job1, grant1, handle1 = await _start_parked_wave("stale-status", leader1, "w-stat", sig1)
                _finish_dev_lease("stale-status", leader1, grant1, reqs1)
                # Poll `wave.status` AFTER attempts are terminal, BEFORE `_run_wave_job` fires wakeup
                daemon.core.execute("wave.status", {"scope_id": "stale-status", "wave_job_id": job1}, leader1)
                await daemon._notify_events()
                await asyncio.wait_for(handle1, timeout=POLL_DEADLINE_SECONDS)
                _assert_suppressed("stale-status", leader1, job1, sig1, "WAVE_STATUS_CONSUMED")
                suppressed_jobs.append(("stale-status", job1, sig1))

                # Case 2: External `verification.local` -> `VERIFICATION_CONSUMED`
                leader2, _, reqs2 = _prepare_ready_dev_scope("stale-verif")
                sig2 = tmp_path / "sig-verif.json"
                job2, grant2, handle2 = await _start_parked_wave("stale-verif", leader2, "w-ver", sig2)
                _finish_dev_lease("stale-verif", leader2, grant2, reqs2)
                verif2 = daemon.core.execute(
                    "verification.local",
                    {
                        "scope_id": "stale-verif",
                        "request_id": f"ext-verif-{next(reqs2)}",
                        "test_task_id": "t-test",
                        "develop_task_ids": ["t-dev"],
                        "test_runner": "node_test",
                    },
                    leader2,
                )["result"]
                assert verif2["status"] == "PASSED", verif2
                await daemon._notify_events()
                await asyncio.wait_for(handle2, timeout=POLL_DEADLINE_SECONDS)
                _assert_suppressed("stale-verif", leader2, job2, sig2, "VERIFICATION_CONSUMED")
                suppressed_jobs.append(("stale-verif", job2, sig2))

                # Case 2b: Multi-develop wave partial external verification must NOT suppress wakeup;
                # full coverage of all wave develop tasks DOES suppress with `VERIFICATION_CONSUMED`
                def _prepare_multi_dev_scope(scope_name: str) -> tuple[Caller, count]:
                    repo_m = tmp_path / f"repo-{scope_name}"
                    repo_m.mkdir()
                    git(repo_m, "init", "--initial-branch=main")
                    base_m = commit_files(
                        repo_m,
                        {
                            "package.json": json.dumps({"name": scope_name, "version": "1.0.0", "type": "module"}) + "\n",
                            "src/server/api.mjs": "export function formatCurrency() { return 'stub'; }\n",
                            "public/app.mjs": "export function renderBanner() { return 'stub'; }\n",
                        },
                    )
                    ldr = Caller(f"leader-{scope_name}", "leader", scope_name)
                    rq = count(1)
                    daemon.core.execute(
                        "project.register",
                        {
                            "scope_id": scope_name,
                            "request_id": f"reg-{scope_name}",
                            "expected_absent": True,
                            "repository_id": f"local-{scope_name}",
                            "name": scope_name,
                            "target_branch": "main",
                            "workspace": str(repo_m),
                            "policy": {},
                        },
                        operator,
                    )
                    daemon.core.execute(
                        "baseline.confirm",
                        {
                            "scope_id": scope_name,
                            "request_id": f"base-{scope_name}",
                            "expected_revision": 0,
                            "baseline": {"requirements": ["Multi-dev partial vs full verification"]},
                            "raw_message": "Confirm baseline.",
                            "actor_id": "owner",
                        },
                        operator,
                    )
                    bref_m = daemon.core.execute("project.status", {"scope_id": scope_name}, ldr)["project"]["baseline_ref"]
                    daemon.core.execute(
                        "plan.commit",
                        {
                            "scope_id": scope_name,
                            "request_id": f"plan-{scope_name}",
                            "expected_revision": 0,
                            "baseline_ref": bref_m,
                            "tasks": [
                                task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                                task("t-dev-a", owned_paths=["src/server"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                                task("t-dev-b", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                            ],
                        },
                        ldr,
                    )
                    daemon.core.execute("run.start", {"scope_id": scope_name, "request_id": f"run-{scope_name}", "expected_revision": 0}, ldr)
                    t_o = _complete_native_lease_task(daemon.core, scope_name, ldr, rq, task_id="t-oracle", analysis_output="Oracle ready.")
                    man = json.loads(daemon.core.execute("object.get", {"scope_id": scope_name, "object_ref": t_o["output_manifest_ref"]}, ldr)["content"])
                    rref = daemon.core.execute("object.put", {"scope_id": scope_name, "request_id": f"rev-{next(rq)}", "content": "Approved."}, ldr)["result"]["object_ref"]
                    daemon.core.execute(
                        "oracle.register",
                        {
                            "scope_id": scope_name,
                            "request_id": f"oreg-{next(rq)}",
                            "task_id": "t-oracle",
                            "expected_revision": t_o["task_revision"],
                            "author_attempt_id": t_o["current_attempt_id"],
                            "content_ref": man["outputs"][0]["ref"],
                            "review_ref": rref,
                            "oracle_id": "oracle-1",
                            "target_task_ids": ["t-test", "t-dev-a", "t-dev-b"],
                        },
                        ldr,
                    )
                    t_o = daemon.core.execute("task.get", {"scope_id": scope_name, "task_id": "t-oracle"}, ldr)
                    daemon.core.execute(
                        "task.complete",
                        {
                            "scope_id": scope_name,
                            "request_id": f"comp-o-{next(rq)}",
                            "task_id": "t-oracle",
                            "expected_revision": t_o["revision"],
                            "review_ref": rref,
                        },
                        ldr,
                    )
                    _complete_native_lease_task(
                        daemon.core,
                        scope_name,
                        ldr,
                        rq,
                        task_id="t-test",
                        files={"tests/app.test.mjs": ROUND1_TEST_CODE},
                        base_commit=base_m,
                    )
                    return ldr, rq

                async def _start_multi_dev_wave(scope_name: str, ldr: Caller, req_id: str, sig: Path) -> tuple[str, list[dict], asyncio.Task]:
                    started = daemon.wave_start(
                        {
                            "scope_id": scope_name,
                            "request_id": req_id,
                            "config_groups": ["local"],
                            "task_ids": ["t-dev-a", "t-dev-b"],
                            "caller_harness": "codex",
                            "execution_mode": "native_lease",
                            "auto_verify": False,
                            "test_runner": "node_test",
                            "timeout_seconds": 60,
                            "callback": {"harness": "file_signal", "signal_path": str(sig)},
                        },
                        ldr,
                    )
                    jid = started["result"]["wave_job_id"]
                    handle = daemon._wave_jobs[(scope_name, jid)]
                    dl = time.monotonic() + POLL_DEADLINE_SECONDS
                    while time.monotonic() < dl:
                        jb = daemon.core.store.get(scope_name, "wave_job", jid)
                        if jb.get("dispatched") is True and len(jb["dispatch"]["granted"]) == 2:
                            return jid, jb["dispatch"]["granted"], handle
                        await asyncio.sleep(0.02)
                    raise AssertionError(f"Multi-dev wave {jid} did not acquire both grants in time")

                def _finish_multi_dev(scope_name: str, ldr: Caller, grants: list[dict], rq: count) -> None:
                    releases = []
                    for entry in grants:
                        wt = Path(entry["worktree"])
                        if entry["task_id"] == "t-dev-a":
                            dst = wt / "src/server/api.mjs"
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            dst.write_text(ROUND1_BE_CODE, encoding="utf-8")
                        else:
                            dst = wt / "public/app.mjs"
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            dst.write_text(ROUND1_UI_CODE, encoding="utf-8")
                        releases.append({"attempt_id": entry["attempt_id"], "outcome": "SUCCEEDED"})
                    daemon.core.execute(
                        "lease.release",
                        {"scope_id": scope_name, "request_id": f"rel-multi-{next(rq)}", "releases": releases},
                        ldr,
                    )

                # Partial coverage (`t-dev-a` only) -> must NOT suppress wakeup
                ldr_partial, rq_partial = _prepare_multi_dev_scope("stale-verif-partial")
                sig_partial = tmp_path / "sig-verif-partial.json"
                job_partial, grants_partial, handle_partial = await _start_multi_dev_wave(
                    "stale-verif-partial", ldr_partial, "w-ver-partial", sig_partial
                )
                _finish_multi_dev("stale-verif-partial", ldr_partial, grants_partial, rq_partial)
                daemon.core.execute(
                    "verification.local",
                    {
                        "scope_id": "stale-verif-partial",
                        "request_id": f"ext-verif-partial-{next(rq_partial)}",
                        "test_task_id": "t-test",
                        "develop_task_ids": ["t-dev-a"],
                        "test_runner": "node_test",
                    },
                    ldr_partial,
                )
                await daemon._notify_events()
                await asyncio.wait_for(handle_partial, timeout=POLL_DEADLINE_SECONDS)
                assert sig_partial.is_file(), "Partial multi-dev verification must NOT suppress wakeup"
                view_partial = daemon.core.execute("wave.status", {"scope_id": "stale-verif-partial", "wave_job_id": job_partial}, ldr_partial)
                assert view_partial["wakeup_receipt"]["status"] == "DELIVERED", view_partial

                # Full coverage (`t-dev-a` + `t-dev-b`) -> suppresses with `VERIFICATION_CONSUMED`
                ldr_full, rq_full = _prepare_multi_dev_scope("stale-verif-full")
                sig_full = tmp_path / "sig-verif-full.json"
                job_full, grants_full, handle_full = await _start_multi_dev_wave(
                    "stale-verif-full", ldr_full, "w-ver-full", sig_full
                )
                _finish_multi_dev("stale-verif-full", ldr_full, grants_full, rq_full)
                verif_full = daemon.core.execute(
                    "verification.local",
                    {
                        "scope_id": "stale-verif-full",
                        "request_id": f"ext-verif-full-{next(rq_full)}",
                        "test_task_id": "t-test",
                        "develop_task_ids": ["t-dev-a", "t-dev-b"],
                        "test_runner": "node_test",
                    },
                    ldr_full,
                )["result"]
                assert verif_full["status"] == "PASSED", verif_full
                await daemon._notify_events()
                await asyncio.wait_for(handle_full, timeout=POLL_DEADLINE_SECONDS)
                _assert_suppressed("stale-verif-full", ldr_full, job_full, sig_full, "VERIFICATION_CONSUMED")
                suppressed_jobs.append(("stale-verif-full", job_full, sig_full))

                # Case 3: `candidate.freeze_local` after wave's own `auto_verify` -> `CANDIDATE_FROZEN`
                leader3, _, reqs3 = _prepare_ready_dev_scope("stale-cand")
                sig3 = tmp_path / "sig-cand.json"
                orig_run_policy = daemon.run_policy_command

                def freeze_after_wave_verify(command, payload, caller):
                    res = orig_run_policy(command, payload, caller)
                    if command == "verification.local" and payload.get("scope_id") == "stale-cand":
                        daemon.core.execute(
                            "candidate.freeze_local",
                            {
                                "scope_id": "stale-cand",
                                "request_id": f"freeze-cand-{next(reqs3)}",
                                "candidate_id": "cand-stale-3",
                                "verification_id": res["result"]["verification_id"],
                            },
                            leader3,
                        )
                    return res

                daemon.run_policy_command = freeze_after_wave_verify
                try:
                    job3, grant3, handle3 = await _start_parked_wave(
                        "stale-cand", leader3, "w-cand", sig3, auto_verify=True
                    )
                    _finish_dev_lease("stale-cand", leader3, grant3, reqs3)
                    await daemon._notify_events()
                    await asyncio.wait_for(handle3, timeout=POLL_DEADLINE_SECONDS)
                finally:
                    daemon.run_policy_command = orig_run_policy
                _assert_suppressed("stale-cand", leader3, job3, sig3, "CANDIDATE_FROZEN")
                suppressed_jobs.append(("stale-cand", job3, sig3))

                # Case 4: Superseded by a newer `wave.start` -> `SUPERSEDED_BY_NEWER_WAVE`
                leader4, _, reqs4 = _prepare_ready_dev_scope("stale-newer")
                sig4 = tmp_path / "sig-newer.json"
                job4, grant4, handle4 = await _start_parked_wave("stale-newer", leader4, "w-old", sig4)
                _finish_dev_lease("stale-newer", leader4, grant4, reqs4)
                # Start a newer wave job in the same run (with `notify_on="none"` + callback for SKIPPED restart test)
                skip_sig = tmp_path / "sig-skip-restart.json"
                newer = daemon.core.execute(
                    "wave.start",
                    {
                        "scope_id": "stale-newer",
                        "request_id": "w-new",
                        "config_groups": ["local"],
                        "auto_verify": False,
                        "notify_on": "none",
                        "callback": {"harness": "file_signal", "signal_path": str(skip_sig)},
                    },
                    leader4,
                )["result"]
                newer_job_id = newer["wave_job_id"]
                await daemon._notify_events()
                await asyncio.wait_for(handle4, timeout=POLL_DEADLINE_SECONDS)
                _assert_suppressed("stale-newer", leader4, job4, sig4, "SUPERSEDED_BY_NEWER_WAVE")
                suppressed_jobs.append(("stale-newer", job4, sig4))

                # Also run `newer_job_id` so we have a `SKIPPED` receipt persisted for restart test
                daemon._schedule_wave_job("stale-newer", newer_job_id)
                if ("stale-newer", newer_job_id) in daemon._wave_jobs:
                    await asyncio.wait_for(daemon._wave_jobs[("stale-newer", newer_job_id)], timeout=POLL_DEADLINE_SECONDS)
                skip_view = daemon.core.execute("wave.status", {"scope_id": "stale-newer", "wave_job_id": newer_job_id}, leader4)
                assert skip_view["status"] == "COMPLETED" and skip_view["wakeup_receipt"]["status"] == "SKIPPED", skip_view
                assert not skip_sig.exists()
            finally:
                daemon.core.close()
                daemon.lock.close()

            # Case 5: Daemon restart after `SUPPRESSED_STALE` and `SKIPPED` must NOT re-fire wakeup
            daemon2 = Daemon(home, res_file)
            try:
                for scope, job_id, sig in suppressed_jobs:
                    view_before = daemon2.core.wave_job_view(daemon2.core.store.get(scope, "wave_job", job_id))
                    assert view_before["status"] == "COMPLETED", view_before
                    daemon2._schedule_wave_job(scope, job_id)
                    assert (scope, job_id) not in daemon2._wave_jobs, (
                        f"Daemon restart must not reschedule SUPPRESSED_STALE job {job_id}"
                    )
                    assert not sig.exists(), f"Restart re-fired suppressed wakeup for {scope}"

                skip_view2 = daemon2.core.wave_job_view(daemon2.core.store.get("stale-newer", "wave_job", newer_job_id))
                assert skip_view2["status"] == "COMPLETED", skip_view2
                daemon2._schedule_wave_job("stale-newer", newer_job_id)
                assert ("stale-newer", newer_job_id) not in daemon2._wave_jobs, (
                    "Daemon restart must not reschedule SKIPPED job"
                )
                assert not skip_sig.exists()
            finally:
                daemon2.core.close()
                daemon2.lock.close()

    asyncio.run(_run_all())


# =============================================================================
# COCO-BETA-R86: Round-2 Cross-Baseline Alignment & `coco-ui-probe` Edge Cases
# =============================================================================


def test_r86_round2_cross_baseline_alignment_contracts_and_e2e(tmp_path):
    """Verify Round-2 follow-up cross-baseline alignment, `reopen_completed_local+fresh_workspace`,
    `change.apply(align_to_target_head=True)`, `oracle.bind(allow_amended_tasks=True)`,
    `verification_covers_active_tasks` + `candidate.freeze_local`, `ALIGN_SHARED_BASELINE`, and `recovery_command`."""

    # --- Path 1: Manual / diagnostic Round-2 flow (without `align_to_target_head`) ---
    core1, repo1, base_r1_1, base_r2_1, op1, leader1, reqs1 = _complete_round1_and_integrate(
        tmp_path, scope="m22-r86-manual", integration_mode="cherry-pick"
    )
    try:
        # Check command contracts expose the new optional fields
        ca_contract = core1.execute("command.contract", {"scope_id": "authority", "command": "change.apply"}, op1)
        assert "align_to_target_head" in ca_contract["optional_fields"], ca_contract
        ob_contract = core1.execute("command.contract", {"scope_id": "authority", "command": "oracle.bind"}, op1)
        assert "allow_amended_tasks" in ob_contract["optional_fields"], ob_contract

        status1 = core1.execute("project.status", {"scope_id": "m22-r86-manual"}, leader1)["project"]
        ui_task1 = core1.execute("task.get", {"scope_id": "m22-r86-manual", "task_id": "t-dev-ui"}, leader1)
        prop1 = core1.execute(
            "change.propose",
            {
                "scope_id": "m22-r86-manual",
                "request_id": f"prop-{next(reqs1)}",
                "change_id": "r2-manual",
                "expected_plan_revision": status1["plan_revision"],
                "expected_baseline_revision": status1["baseline_revision"],
                "raw_message": "Round 2 UI copy refinement.",
                "actor_id": "owner",
                "edits": [
                    {
                        "task_id": "t-dev-ui",
                        "expected_task_revision": ui_task1["task_revision"],
                        "patch": {"goal": "Render Updated Total banner in public/app.mjs"},
                    }
                ],
            },
            leader1,
        )["result"]
        dec1 = core1.execute(
            "decision.submit",
            {
                "scope_id": "m22-r86-manual",
                "request_id": f"dec-{next(reqs1)}",
                "decision_id": "approve-r2-manual",
                "expected_revision": status1["baseline_revision"],
                "kind": "change_plan",
                "raw_message": "Approve Round 2 UI refinement.",
                "actor_id": "owner",
                "change_id": "r2-manual",
                "proposal_digest": prop1["proposal_digest"],
                "task_ids": ["t-dev-ui"],
            },
            op1,
        )["result"]
        core1.execute(
            "change.apply",
            {
                "scope_id": "m22-r86-manual",
                "request_id": f"app-{next(reqs1)}",
                "change_id": "r2-manual",
                "expected_revision": prop1["revision"],
                "decision_ref": dec1["decision_id"],
            },
            leader1,
        )

        # `oracle.bind` rejects amended task by default (`allow_amended_tasks=False`), accepts with `True`
        oracle_rec1 = core1.store.get("m22-r86-manual", "oracle", "oracle-r1")
        with pytest.raises(DeliveryError) as bind_err:
            core1.execute(
                "oracle.bind",
                {
                    "scope_id": "m22-r86-manual",
                    "request_id": f"bind-fail-{next(reqs1)}",
                    "oracle_id": "oracle-r1",
                    "expected_revision": oracle_rec1["revision"],
                    "target_task_ids": ["t-dev-ui"],
                },
                leader1,
            )
        assert bind_err.value.code == "EVIDENCE_STALE", bind_err.value.as_dict()

        core1.execute(
            "oracle.bind",
            {
                "scope_id": "m22-r86-manual",
                "request_id": f"bind-ok-{next(reqs1)}",
                "oracle_id": "oracle-r1",
                "expected_revision": oracle_rec1["revision"],
                "target_task_ids": ["t-dev-ui"],
                "allow_amended_tasks": True,
            },
            leader1,
        )

        # `project.brief` surfaces `ALIGN_SHARED_BASELINE` when DONE `t-test` lags `target_head` (`base_r2_1`)
        brief1 = core1.execute("project.brief", {"scope_id": "m22-r86-manual"}, leader1)
        action_codes = [a.get("code") for a in (brief1.get("recommended_next_actions") or brief1.get("next_actions") or [])]
        assert "ALIGN_SHARED_BASELINE" in action_codes, (action_codes, brief1)

        # `task.dispatch` with mismatched `base_commit` (`base_r2_1` vs `t-test`'s `base_r1_1`) fails
        # `DEPENDENCY_UNSATISFIED` with `details.recovery_command`
        ui_ready1 = core1.execute("task.get", {"scope_id": "m22-r86-manual", "task_id": "t-dev-ui"}, leader1)
        with pytest.raises(DeliveryError) as disp_err:
            core1.execute(
                "task.dispatch",
                {
                    "scope_id": "m22-r86-manual",
                    "request_id": f"disp-mismatch-{next(reqs1)}",
                    "task_id": "t-dev-ui",
                    "expected_revision": ui_ready1["task_revision"],
                    "config_groups": ["local"],
                    "workspace_prepare": {"branch": "coco/t-dev-ui-r2", "base_commit": base_r2_1},
                },
                leader1,
            )
        assert disp_err.value.code == "DEPENDENCY_UNSATISFIED", disp_err.value.as_dict()
        rec_cmd = (disp_err.value.details or {}).get("recovery_command")
        assert isinstance(rec_cmd, str) and rec_cmd.strip(), disp_err.value.details

        # `task.retry` with `fresh_workspace=True` alone on DONE local `t-test` still rejects;
        # combining `reopen_completed_local=True, fresh_workspace=True` succeeds and resets worktree/base
        test_done1 = core1.execute("task.get", {"scope_id": "m22-r86-manual", "task_id": "t-test"}, leader1)
        with pytest.raises(DeliveryError) as no_reopen_err:
            core1.execute(
                "task.retry",
                {
                    "scope_id": "m22-r86-manual",
                    "request_id": f"retry-no-reopen-{next(reqs1)}",
                    "task_id": "t-test",
                    "expected_revision": test_done1["revision"],
                    "reason": "Missing reopen flag",
                    "fresh_workspace": True,
                },
                leader1,
            )
        assert no_reopen_err.value.code == "STATE_CONFLICT"

        reopened_test = core1.execute(
            "task.retry",
            {
                "scope_id": "m22-r86-manual",
                "request_id": f"retry-align-{next(reqs1)}",
                "task_id": "t-test",
                "expected_revision": test_done1["revision"],
                "reason": "Align independent test to main target_head for Round 2.",
                "reopen_completed_local": True,
                "fresh_workspace": True,
            },
            leader1,
        )["result"]
        assert reopened_test["state"] == "READY", reopened_test
        assert reopened_test.get("workspace") is None, reopened_test
        assert reopened_test.get("worktree_base_commit") is None, reopened_test
        assert reopened_test["task_revision"] == test_done1["task_revision"] + 1, reopened_test
    finally:
        core1.close()

    # --- Path 2: Automatic `change.apply(align_to_target_head=True)` + Round-2 verify & freeze ---
    for integration_mode in ("cherry-pick", "merge"):
        scope2 = f"m22-r86-auto-{integration_mode}"
        core2, repo2, base_r1_2, base_r2_2, op2, leader2, reqs2 = _complete_round1_and_integrate(
            tmp_path, scope=scope2, integration_mode=integration_mode
        )
        try:
            status2 = core2.execute("project.status", {"scope_id": scope2}, leader2)["project"]
            ui_task2 = core2.execute("task.get", {"scope_id": scope2, "task_id": "t-dev-ui"}, leader2)
            be_before = core2.execute("task.get", {"scope_id": scope2, "task_id": "t-dev-be"}, leader2)
            be_attempt_before = be_before["current_attempt_id"]

            prop2 = core2.execute(
                "change.propose",
                {
                    "scope_id": scope2,
                    "request_id": f"prop-{next(reqs2)}",
                    "change_id": "r2-auto",
                    "expected_plan_revision": status2["plan_revision"],
                    "expected_baseline_revision": status2["baseline_revision"],
                    "raw_message": "Round 2 UI update with automatic baseline alignment.",
                    "actor_id": "owner",
                    "edits": [
                        {
                            "task_id": "t-dev-ui",
                            "expected_task_revision": ui_task2["task_revision"],
                            "patch": {"goal": "Render Updated Total banner in public/app.mjs"},
                        }
                    ],
                },
                leader2,
            )["result"]
            dec2 = core2.execute(
                "decision.submit",
                {
                    "scope_id": scope2,
                    "request_id": f"dec-{next(reqs2)}",
                    "decision_id": "approve-r2-auto",
                    "expected_revision": status2["baseline_revision"],
                    "kind": "change_plan",
                    "raw_message": "Approve Round 2 UI update.",
                    "actor_id": "owner",
                    "change_id": "r2-auto",
                    "proposal_digest": prop2["proposal_digest"],
                    "task_ids": ["t-dev-ui"],
                },
                op2,
            )["result"]
            applied2 = core2.execute(
                "change.apply",
                {
                    "scope_id": scope2,
                    "request_id": f"app-{next(reqs2)}",
                    "change_id": "r2-auto",
                    "expected_revision": prop2["revision"],
                    "decision_ref": dec2["decision_id"],
                    "align_to_target_head": True,
                },
                leader2,
            )["result"]
            assert applied2["state"] == "APPLIED", applied2

            # Stale DONE `t-test` was automatically reopened to READY with reset workspace/base
            test_after = core2.execute("task.get", {"scope_id": scope2, "task_id": "t-test"}, leader2)
            assert test_after["state"] == "READY", test_after
            assert test_after.get("workspace") is None and test_after.get("worktree_base_commit") is None, test_after

            # Already-integrated `t-dev-be` stayed DONE and recorded integration at `base_r2_2`
            be_after = core2.execute("task.get", {"scope_id": scope2, "task_id": "t-dev-be"}, leader2)
            assert be_after["state"] == "DONE" and be_after.get("completion_tier") == "local", be_after
            assert be_after["current_attempt_id"] == be_attempt_before, be_after
            assert base_r2_2 in json.dumps({"change": applied2, "be_task": be_after}), (applied2, be_after)

            # Bind `oracle-r1` to amended `t-dev-ui`
            oracle_rec2 = core2.store.get(scope2, "oracle", "oracle-r1")
            core2.execute(
                "oracle.bind",
                {
                    "scope_id": scope2,
                    "request_id": f"bind-r2-{next(reqs2)}",
                    "oracle_id": "oracle-r1",
                    "expected_revision": oracle_rec2["revision"],
                    "target_task_ids": ["t-dev-ui"],
                    "allow_amended_tasks": True,
                },
                leader2,
            )

            # Execute ONLY `t-test` and `t-dev-ui` on `base_r2_2` (NEVER re-running `t-dev-be`!)
            _complete_native_lease_task(
                core2, scope2, leader2, reqs2, task_id="t-test", files={"tests/app.test.mjs": ROUND2_TEST_CODE}, base_commit=base_r2_2
            )
            _complete_native_lease_task(
                core2, scope2, leader2, reqs2, task_id="t-dev-ui", files={"public/app.mjs": ROUND2_UI_CODE}, base_commit=base_r2_2
            )

            # Combined local verification covering ONLY `t-test` + `t-dev-ui` on `base_r2_2`
            verif_r2 = core2.execute(
                "verification.local",
                {
                    "scope_id": scope2,
                    "request_id": f"verif-r2-{next(reqs2)}",
                    "test_task_id": "t-test",
                    "develop_task_ids": ["t-dev-ui"],
                    "test_runner": "node_test",
                },
                leader2,
            )["result"]
            assert verif_r2["status"] == "PASSED" and verif_r2["base_commit"] == base_r2_2, verif_r2

            # `verification_covers_active_tasks` recognizes integrated `t-dev-be` without re-running it
            project2 = core2.project(scope2)
            active2 = [t for t in core2.store.find(scope2, "task") if t["state"] not in {"SUPERSEDED", "CANCELLED"}]
            covered, cover_reason = local_verification.verification_covers_active_tasks(verif_r2, project2, active2)
            assert covered is True, (integration_mode, cover_reason)

            # `candidate.freeze_local` succeeds on `base_r2_2` without re-running `t-dev-be`
            cand_r2 = core2.execute(
                "candidate.freeze_local",
                {"scope_id": scope2, "request_id": f"freeze-r2-{next(reqs2)}", "candidate_id": "cand-r2"},
                leader2,
            )["result"]
            assert cand_r2["verification_id"] == verif_r2["verification_id"], cand_r2
            be_final = core2.execute("task.get", {"scope_id": scope2, "task_id": "t-dev-be"}, leader2)
            assert be_final["current_attempt_id"] == be_attempt_before, "t-dev-be must not have been re-run"
        finally:
            core2.close()

    # --- Path 3: Multi-commit output range validation (reject partial tip-only cherry-pick & evil merge; accept full cherry-pick & squash) ---
    mc_repo = tmp_path / "r86-multicommit-range"
    mc_repo.mkdir(parents=True)
    git(mc_repo, "init", "-b", "main")
    git(mc_repo, "config", "user.email", "r86@example.com")
    git(mc_repo, "config", "user.name", "R86")
    (mc_repo / "pre.txt").write_text("pre\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "pre-root")
    mc_pre_root = git(mc_repo, "rev-parse", "HEAD")
    (mc_repo / "base.txt").write_text("base\n", encoding="utf-8")
    (mc_repo / "shared.js").write_text("\n".join(f"export const line{i} = {i};" for i in range(20)) + "\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "base")
    mc_b0 = git(mc_repo, "rev-parse", "HEAD")

    git(mc_repo, "checkout", "-b", "task-multi", mc_b0)
    (mc_repo / "part1.js").write_text("export const part1 = 1;\n", encoding="utf-8")
    shared_lines = (mc_repo / "shared.js").read_text(encoding="utf-8").splitlines()
    shared_lines[0] = "export const line0 = 'TASK_C1_TOP';"
    (mc_repo / "shared.js").write_text("\n".join(shared_lines) + "\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "part1")
    mc_c1 = git(mc_repo, "rev-parse", "HEAD")
    (mc_repo / "part2.js").write_text("export const part2 = 2;\n", encoding="utf-8")
    shared_lines[5] = "export const line5 = 'TASK_C2_MID';"
    (mc_repo / "shared.js").write_text("\n".join(shared_lines) + "\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "part2")
    mc_c2 = git(mc_repo, "rev-parse", "HEAD")

    mc_task = {
        "task_id": "t-multi",
        "role": "develop",
        "kind": "change",
        "state": "DONE",
        "deliver_to": "local",
        "completion_tier": "local",
        "worktree_base_commit": mc_b0,
        "verified_git_commits": [mc_c2],
    }

    # 3a) Partial cherry-pick (only tip `mc_c2`, missing `mc_c1`) MUST be rejected!
    git(mc_repo, "checkout", "-b", "target-partial", mc_b0)
    (mc_repo / "ui.js").write_text("export const ui = true;\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "ui")
    git(mc_repo, "cherry-pick", mc_c2)
    mc_partial_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_partial_base) is False

    # 3b) Full cherry-pick (`mc_c1` and `mc_c2`) MUST be accepted (and fail-closed without provenance, while succeeding via imported `output_manifest_ref` receipt),
    # whereas reverting the cherry-picked `mc_c1` afterwards MUST be rejected!
    git(mc_repo, "checkout", "-b", "target-full", mc_b0)
    (mc_repo / "ui.js").write_text("export const ui = true;\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "ui")
    git(mc_repo, "cherry-pick", mc_c1)
    mc_cp_c1_head = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "cherry-pick", mc_c2)
    mc_full_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_full_base) is True
    assert (
        local_verification.develop_output_in_base(
            {**mc_task, "worktree_base_commit": None}, str(mc_repo), mc_full_base
        )
        is False
    )
    git(mc_repo, "checkout", "-b", "target-full-then-reverted-c1", mc_full_base)
    git(mc_repo, "revert", "--no-edit", mc_cp_c1_head)
    mc_reverted_cp_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_reverted_cp_base) is False

    # 3c) Squash merge (`git merge --squash mc_c2`), including BOTH separated AND adjacent independent edits in `shared.js`, MUST be accepted!
    git(mc_repo, "checkout", "-b", "target-squash", mc_b0)
    (mc_repo / "ui.js").write_text("export const ui = true;\n", encoding="utf-8")
    other_lines = (mc_repo / "shared.js").read_text(encoding="utf-8").splitlines()
    other_lines[19] = "export const line19 = 'TARGET_INDEPENDENT_BOTTOM';"
    (mc_repo / "shared.js").write_text("\n".join(other_lines) + "\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "ui and independent shared.js bottom edit")
    git(mc_repo, "merge", "--squash", mc_c2)
    git(mc_repo, "commit", "-m", "squash multi")
    # Now also commit an ADJACENT edit on line 1 (immediately adjacent to line 0 changed by `mc_c1`, coalescing into one hunk)!
    adj_lines = (mc_repo / "shared.js").read_text(encoding="utf-8").splitlines()
    adj_lines[1] = "export const line1 = 'TARGET_ADJACENT_LINE1';"
    (mc_repo / "shared.js").write_text("\n".join(adj_lines) + "\n", encoding="utf-8")
    git(mc_repo, "add", "shared.js")
    git(mc_repo, "commit", "-m", "adjacent post-squash edit on line 1")
    mc_squash_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_squash_base) is True

    # 3c-ii) Coalesced pure deletion AND contracting replacement adjacent to independent base edits (including expansions, pre-squash & post-squash) MUST be accepted, while unintegrated/reverted deletions MUST be rejected!
    assert (
        local_verification._task_hunks_in_base_hunks(
            [(1, 2, [])],
            [(1, 4, [b"delete_me_modified\n", b"adjacent2_modified\n"])],
        )
        is False
    )
    assert (
        local_verification._task_hunks_in_base_hunks(
            [(2, 4, [b"new_1\n", b"new_2\n"])],
            [(1, 5, [b"old_a_mod\n", b"new_1\n", b"new_2\n"])],
        )
        is False
    )
    git(mc_repo, "checkout", "-b", "del-coalesce-base", mc_b0)
    (mc_repo / "coalesce.txt").write_text(
        "keep0\ndel_pure\nold_adj1\nc_old_a\nc_old_b\nold_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "coalesce-base")
    del_b0 = git(mc_repo, "rev-parse", "HEAD")

    git(mc_repo, "checkout", "-b", "del-coalesce-task", del_b0)
    (mc_repo / "coalesce.txt").write_text(
        "keep0\nold_adj1\nc_old_a\nc_old_b\nold_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "delete-pure-line")
    (mc_repo / "coalesce.txt").write_text(
        "keep0\nold_adj1\nc_new_single\nold_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "contract-two-lines-to-one")
    del_c2 = git(mc_repo, "rev-parse", "HEAD")
    del_task = {**mc_task, "worktree_base_commit": del_b0, "verified_git_commits": [del_c2]}

    # Squash first, then post-squash adjacent EXPANDING edits coalescing with both the deletion and contraction
    git(mc_repo, "checkout", "-b", "del-coalesce-squash-ok", del_b0)
    git(mc_repo, "merge", "--squash", del_c2)
    git(mc_repo, "commit", "-m", "squash-del-and-contract")
    del_squash_only = git(mc_repo, "rev-parse", "HEAD")
    (mc_repo / "coalesce.txt").write_text(
        "keep0\ntarget_adj1_a\ntarget_adj1_b\nc_new_single\ntarget_adj2_a\ntarget_adj2_b\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "adjacent-expanding-edits-coalescing-with-deletion-and-contraction")
    del_squash_ok = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(del_task, str(mc_repo), del_squash_ok) is True

    # Pre-squash adjacent expanding edit FIRST, then conflict-resolved squash, then post-squash adjacent expanding edit
    git(mc_repo, "checkout", "-b", "del-coalesce-pre-and-post-squash-ok", del_b0)
    (mc_repo / "coalesce.txt").write_text(
        "keep0\ndel_pure\npre_adj1_a\npre_adj1_b\nc_old_a\nc_old_b\nold_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "pre-squash-adjacent-expansion")
    (mc_repo / "coalesce.txt").write_text(
        "keep0\npre_adj1_a\npre_adj1_b\nc_new_single\nold_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "squash-onto-pre-expanded")
    (mc_repo / "coalesce.txt").write_text(
        "keep0\npre_adj1_a\npre_adj1_b\nc_new_single\npost_adj2_a\npost_adj2_b\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "post-squash-bottom-adjacent-expansion")
    del_pre_post_ok = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(del_task, str(mc_repo), del_pre_post_ok) is True

    # Negative: 1-commit unintegrated deletion/contraction (including compensating adjacent gap deletion!)
    for branch_suffix, bad_content in (
        ("kept-deleted-line", "keep0\ndel_pure\nc_new_single\ntarget_adj2\ntail\n"),
        ("modified-deleted-with-gap-del", "keep0\ndel_pure_mod\nc_new_single\ntarget_adj2\ntail\n"),
        ("modified-deleted-line", "keep0\ndel_pure_mod\ntarget_adj1\nc_new_single\ntarget_adj2\ntail\n"),
        ("modified-contracted-with-gap-del", "keep0\ntarget_adj1\nc_old_a_mod\nc_new_single\ntail\n"),
        ("missing-contraction", "keep0\ntarget_adj1\nc_new_single\nc_old_b_mod\ntarget_adj2\ntail\n"),
    ):
        git(mc_repo, "checkout", "-b", f"del-coalesce-bad-{branch_suffix}", del_b0)
        (mc_repo / "coalesce.txt").write_text(bad_content, encoding="utf-8")
        git(mc_repo, "add", "coalesce.txt")
        git(mc_repo, "commit", "-m", f"bad-{branch_suffix}")
        bad_head = git(mc_repo, "rev-parse", "HEAD")
        assert local_verification.develop_output_in_base(del_task, str(mc_repo), bad_head) is False

    # Negative: 2-commit unintegrated deletion (commit 1 modifies deleted line, commit 2 deletes adjacent line & applies contraction)
    git(mc_repo, "checkout", "-b", "del-coalesce-bad-2step", del_b0)
    (mc_repo / "coalesce.txt").write_text(
        "keep0\ndel_pure_mod\nold_adj1\nc_old_a\nc_old_b\nold_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "modify-instead-of-delete")
    (mc_repo / "coalesce.txt").write_text(
        "keep0\ndel_pure_mod\nc_new_single\ntarget_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "delete-adjacent-and-contract")
    assert local_verification.develop_output_in_base(del_task, str(mc_repo), git(mc_repo, "rev-parse", "HEAD")) is False

    # Negative: squash followed by re-inserting into the deleted slot or reverting the deletion
    git(mc_repo, "checkout", "-b", "del-coalesce-reverted", del_squash_only)
    (mc_repo / "coalesce.txt").write_text(
        "keep0\ndel_pure_mod\nold_adj1\nc_new_single\nold_adj2\ntail\n",
        encoding="utf-8",
    )
    git(mc_repo, "add", "coalesce.txt")
    git(mc_repo, "commit", "-m", "reinsert-at-deleted-slot")
    assert local_verification.develop_output_in_base(del_task, str(mc_repo), git(mc_repo, "rev-parse", "HEAD")) is False

    # 3d) Internal evil merge commit whose non-merge parents were cherry-picked (missing merge-only file) MUST be rejected!
    git(mc_repo, "checkout", "-b", "side-branch", mc_b0)
    (mc_repo / "side.js").write_text("export const side = 1;\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "side")
    mc_side = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "checkout", "-b", "task-evil-merge", mc_c1)
    git(mc_repo, "merge", "--no-commit", "--no-ff", mc_side)
    (mc_repo / "merge_only.js").write_text("export const evil = 1;\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "evil-merge")
    (mc_repo / "tail.js").write_text("export const tail = 1;\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "tail")
    mc_evil_tip = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "checkout", "-b", "target-missing-merge", mc_b0)
    (mc_repo / "ui.js").write_text("export const ui = true;\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "ui")
    git(mc_repo, "cherry-pick", mc_c1, mc_side, mc_evil_tip)
    mc_missing_merge_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(
        {**mc_task, "verified_git_commits": [mc_evil_tip]}, str(mc_repo), mc_missing_merge_base
    ) is False

    # 3e) Hostile `merge=ours` driver AND `filter`/ext-diff + divergent `shared.js` (with `part1.js`/`part2.js` matching so `_blob_hunks` executes!)
    driver_marker = tmp_path / "r86-merge-driver-ran.flag"
    filter_marker = tmp_path / "r86-filter-driver-ran.flag"
    git(mc_repo, "config", "merge.ours.driver", "true")
    git(mc_repo, "checkout", "-b", "target-hostile-driver", mc_b0)
    (mc_repo / ".gitattributes").write_text("* merge=ours filter=evil diff=eviltext\n", encoding="utf-8")
    (mc_repo / "part1.js").write_text("export const part1 = 1;\n", encoding="utf-8")
    div_shared = (mc_repo / "shared.js").read_text(encoding="utf-8").splitlines()
    div_shared[0] = "export const line0 = 'HOSTILE_DIVERGENT_TOP';"
    (mc_repo / "shared.js").write_text("\n".join(div_shared) + "\n", encoding="utf-8")
    git(mc_repo, "add", ".")
    git(mc_repo, "commit", "-m", "divergent shared.js with matching part1.js and merge=ours")
    git(mc_repo, "cherry-pick", mc_c2)
    mc_hostile_base = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "config", "merge.ours.driver", f"touch {driver_marker}")
    git(mc_repo, "config", "filter.evil.smudge", f"sh -c 'touch {filter_marker}; cat'")
    git(mc_repo, "config", "filter.evil.clean", f"sh -c 'touch {filter_marker}; cat'")
    git(mc_repo, "config", "diff.eviltext.textconv", f"sh -c 'touch {filter_marker}; cat'")
    git(mc_repo, "config", "diff.external", f"touch {filter_marker}")
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_hostile_base) is False
    assert not driver_marker.exists(), "Integration check must never invoke configured Git merge drivers"
    assert not filter_marker.exists(), "Integration check must never invoke configured Git smudge/clean/textconv/external-diff drivers"
    for cfg_key in ("merge.ours.driver", "filter.evil.smudge", "filter.evil.clean", "diff.eviltext.textconv", "diff.external"):
        git(mc_repo, "config", "--unset", cfg_key)

    # 3g) Bounded runtime on repetitive 32 KB same-file inputs (diverging directly in `rep.txt` AND matching in `rep.txt`), plus embedded `\r` divergence!
    git(mc_repo, "checkout", "-b", "rep-base-branch", mc_b0)
    (mc_repo / "rep.txt").write_text("ANCHOR_TOP\n" + ("x\n" * 16382) + "ANCHOR_BOT\n", encoding="utf-8")
    (mc_repo / "zz_cr.txt").write_bytes(b"old\nsep\ntail\n")
    git(mc_repo, "add", "rep.txt", "zz_cr.txt")
    git(mc_repo, "commit", "-m", "rep-base")
    rep_b0 = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "checkout", "-b", "rep-task", rep_b0)
    (mc_repo / "rep.txt").write_text("TASK_TOP_1\n" + ("x\n" * 16382) + "ANCHOR_BOT\n", encoding="utf-8")
    git(mc_repo, "add", "rep.txt")
    git(mc_repo, "commit", "-m", "rep-c1")
    (mc_repo / "rep.txt").write_text("TASK_TOP_2\n" + ("x\n" * 16382) + "ANCHOR_BOT\n", encoding="utf-8")
    (mc_repo / "zz_cr.txt").write_bytes(b"prefix\rTASK\nsep\ntail\n")
    git(mc_repo, "add", "rep.txt", "zz_cr.txt")
    git(mc_repo, "commit", "-m", "rep-c2")
    rep_c2 = git(mc_repo, "rev-parse", "HEAD")

    git(mc_repo, "checkout", "-b", "rep-target-rep-div", rep_b0)
    (mc_repo / "rep.txt").write_text("TASK_TOP_1\n" + ("x\n" * 16382) + "TARGET_BOT\n", encoding="utf-8")
    (mc_repo / "zz_cr.txt").write_bytes(b"prefix\rTASK\nsep\nTARGET_TAIL\n")
    git(mc_repo, "add", "rep.txt", "zz_cr.txt")
    git(mc_repo, "commit", "-m", "rep-target-rep-div")
    rep_target_rep_div = git(mc_repo, "rev-parse", "HEAD")
    t_rep_start = time.monotonic()
    assert local_verification.develop_output_in_base(
        {**mc_task, "worktree_base_commit": rep_b0, "verified_git_commits": [rep_c2]},
        str(mc_repo),
        rep_target_rep_div,
    ) is False

    git(mc_repo, "checkout", "-b", "rep-target-cr-div", rep_b0)
    (mc_repo / "rep.txt").write_text("TASK_TOP_2\n" + ("x\n" * 16382) + "TARGET_BOT\n", encoding="utf-8")
    (mc_repo / "zz_cr.txt").write_bytes(b"prefix\rOTHER\nsep\ntail\n")
    git(mc_repo, "add", "rep.txt", "zz_cr.txt")
    git(mc_repo, "commit", "-m", "rep-target-cr-div")
    rep_target_cr_div = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(
        {**mc_task, "worktree_base_commit": rep_b0, "verified_git_commits": [rep_c2]},
        str(mc_repo),
        rep_target_cr_div,
    ) is False

    git(mc_repo, "checkout", "-b", "rep-target-ok", rep_b0)
    (mc_repo / "rep.txt").write_text("TASK_TOP_2\n" + ("x\n" * 16382) + "TARGET_BOT\n", encoding="utf-8")
    (mc_repo / "zz_cr.txt").write_bytes(b"prefix\rTASK\nsep\nTARGET_TAIL\n")
    git(mc_repo, "add", "rep.txt", "zz_cr.txt")
    git(mc_repo, "commit", "-m", "rep-target-samefile-squash-ok")
    rep_target_ok = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(
        {**mc_task, "worktree_base_commit": rep_b0, "verified_git_commits": [rep_c2]},
        str(mc_repo),
        rep_target_ok,
    ) is True
    assert (time.monotonic() - t_rep_start) < 2.0, "Repetitive 32KB diff check must not stall"

    # Oversized blobs (> `_MAX_MERGE_BLOB_BYTES`) must be rejected via `cat-file -s` BEFORE `cat-file blob` allocates payload,
    # and tree-entry / diff-budget / wall-deadline bounds must fail closed!
    from unittest.mock import patch

    real_lv_git_bounded = local_verification._git_bounded
    cat_blob_calls: list[str] = []

    def _spy_lv_git_bounded(repo_arg, *git_args, **git_kwargs):
        if len(git_args) >= 3 and git_args[0] == "cat-file" and git_args[1] == "blob":
            cat_blob_calls.append(str(git_args[2]))
        return real_lv_git_bounded(repo_arg, *git_args, **git_kwargs)

    with patch.object(local_verification, "_MAX_MERGE_BLOB_BYTES", 4096), patch.object(
        local_verification, "_git_bounded", side_effect=_spy_lv_git_bounded
    ):
        assert (
            local_verification.develop_output_in_base(
                {**mc_task, "worktree_base_commit": rep_b0, "verified_git_commits": [rep_c2]},
                str(mc_repo),
                rep_target_ok,
            )
            is False
        )
    assert cat_blob_calls == [], f"Oversized blob must never invoke `cat-file blob`: {cat_blob_calls}"

    with patch.object(local_verification, "_MAX_DIFF_TREE_ENTRIES", 1):
        assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_full_base) is False
    with patch.object(local_verification, "_MAX_BLOB_DIFFS_PER_CHECK", 1):
        assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_squash_base) is False
    with patch.object(local_verification, "_INTEGRATION_CHECK_WALL_SECONDS", 0.0):
        assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_full_base) is False

    # Many-hunk ordered propagation sweep (`22,000` active hunks x `22,000` disjoint step hunks):
    # MUST run in bounded linear time (< 1.0s, vs > 12s quadratic) AND honor expired `budget["deadline"]`!
    n_many = 22_000
    many_p = [f"T{i}\n".encode() if (i % 2 == 0) else f"G{i}\n".encode() for i in range(n_many * 2)]
    many_c = [f"T{i}\n".encode() if (i % 2 == 0) else f"N{i}\n".encode() for i in range(n_many * 2)]
    many_active = [(i * 2, i * 2 + 1, [many_p[i * 2]], set()) for i in range(n_many)]
    many_steps = [(i * 2 + 1, i * 2 + 2, [many_c[i * 2 + 1]]) for i in range(n_many)]
    t_sweep_start = time.monotonic()
    swept = local_verification._step_preserves_and_shifts_task_hunks(
        many_p, many_c, many_steps, many_active, budget={"deadline": t_sweep_start + 5.0, "diffs": 0}
    )
    assert swept is not None and len(swept) == n_many
    assert (time.monotonic() - t_sweep_start) < 1.0, "Many-hunk propagation sweep must stay linear"
    assert (
        local_verification._step_preserves_and_shifts_task_hunks(
            many_p, many_c, many_steps, many_active, budget={"deadline": time.monotonic() - 0.01, "diffs": 0}
        )
        is None
    )

    # Byte-sensitive embedded-`\r` check even when `git patch-id` / `git cherry` would collide (`b"prefix\rTASK\n"` vs `b"prefixTASK\n"`)!
    git(mc_repo, "checkout", "-b", "cr-patchid-base", mc_b0)
    (mc_repo / "cr_only.txt").write_bytes(b"old\n")
    git(mc_repo, "add", "cr_only.txt")
    git(mc_repo, "commit", "-m", "cr-base")
    cr_b0 = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "checkout", "-b", "cr-patchid-task", cr_b0)
    (mc_repo / "cr_only.txt").write_bytes(b"prefix\rTASK\n")
    git(mc_repo, "add", "cr_only.txt")
    git(mc_repo, "commit", "-m", "cr-c1")
    (mc_repo / "cr_part2.txt").write_text("part2\n", encoding="utf-8")
    git(mc_repo, "add", "cr_part2.txt")
    git(mc_repo, "commit", "-m", "cr-c2")
    cr_c2 = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "checkout", "-b", "cr-patchid-target", cr_b0)
    (mc_repo / "cr_only.txt").write_bytes(b"prefixTASK\n")
    git(mc_repo, "add", "cr_only.txt")
    git(mc_repo, "commit", "-m", "stripped-cr-c1")
    git(mc_repo, "cherry-pick", cr_c2)
    cr_stripped_head = git(mc_repo, "rev-parse", "HEAD")
    for cr_tb in (cr_b0, None):
        assert (
            local_verification.develop_output_in_base(
                {**mc_task, "worktree_base_commit": cr_tb, "verified_git_commits": [cr_c2]},
                str(mc_repo),
                cr_stripped_head,
            )
            is False
        )

    # 3f) True ancestor rewind (`mc_pre_root`, parent of `mc_b0`), reverted merge, imported handoff (`worktree_base_commit=None` with/without receipt provenance), zero-diff commit (even when ancestral!), and malformed `task_base` (even when ancestral!) MUST be enforced!
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_pre_root) is False
    git(mc_repo, "checkout", "-b", "ancestral-merged", mc_b0)
    git(mc_repo, "merge", "--no-ff", "-m", "merge task-multi", mc_c2)
    mc_merged_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_merged_base) is True
    git(mc_repo, "checkout", "-b", "ancestral-merged-then-reverted", mc_merged_base)
    git(mc_repo, "revert", "--no-edit", mc_c1)
    mc_merged_reverted_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(mc_task, str(mc_repo), mc_merged_reverted_base) is False
    assert (
        local_verification.develop_output_in_base(
            {**mc_task, "worktree_base_commit": None}, str(mc_repo), mc_merged_reverted_base
        )
        is False
    )
    assert local_verification.develop_output_in_base(
        {**mc_task, "worktree_base_commit": "not-a-sha"}, str(mc_repo), mc_merged_base
    ) is False
    assert local_verification.develop_output_in_base(
        {**mc_task, "worktree_base_commit": mc_c2}, str(mc_repo), mc_c2
    ) is False
    git(mc_repo, "checkout", "-b", "zero-diff-task", mc_b0)
    git(mc_repo, "commit", "--allow-empty", "-m", "empty")
    mc_empty_sha = git(mc_repo, "rev-parse", "HEAD")
    git(mc_repo, "checkout", "-b", "merged-empty", mc_b0)
    git(mc_repo, "merge", "--no-ff", "-m", "merge empty", mc_empty_sha)
    mc_merged_empty_base = git(mc_repo, "rev-parse", "HEAD")
    assert local_verification.develop_output_in_base(
        {**mc_task, "verified_git_commits": [mc_empty_sha]}, str(mc_repo), mc_merged_empty_base
    ) is False
    assert local_verification.develop_output_in_base(
        {**mc_task, "worktree_base_commit": None, "verified_git_commits": [mc_empty_sha]},
        str(mc_repo),
        mc_merged_empty_base,
    ) is False

    # Imported `handoff.import` task (`worktree_base_commit=None`) with `output_manifest_ref` receipt in `Store`:
    # accepts intact cherry-pick/merge/squash, rejects reverted merge, reverted cherry-pick, CR-stripped patch-id collision, and empty commit!
    from controller.storage import Store, canonical

    imp_store = Store(tmp_path / "r86-imported-handoff-store")
    try:
        imp_scope = "imp-r86"

        def _make_imported_task(commit_sha: str, base_sha: str, *, task_id: str = "t-multi") -> dict:
            rc_ref = imp_store.object_put(
                imp_scope,
                canonical(
                    {
                        "schema_version": 1,
                        "kind": "git_commit",
                        "commit": commit_sha,
                        "base_commit": base_sha,
                        "task_id": task_id,
                    }
                ),
            )
            mf_ref = imp_store.object_put(
                imp_scope,
                canonical(
                    {
                        "outputs": [
                            {
                                "kind": "object",
                                "ref": rc_ref,
                                "source_kind": "git_commit",
                                "commit": commit_sha,
                            }
                        ],
                        "summary": "imported",
                    }
                ),
            )
            return {
                **mc_task,
                "task_id": task_id,
                "worktree_base_commit": None,
                "verified_git_commits": [commit_sha],
                "output_manifest_ref": mf_ref,
                "verified_output_ref": mf_ref,
            }

        imp_mc_task = _make_imported_task(mc_c2, mc_b0)
        assert (
            local_verification.develop_output_in_base(
                imp_mc_task, str(mc_repo), mc_full_base, store=imp_store, scope=imp_scope
            )
            is True
        )
        assert (
            local_verification.develop_output_in_base(
                imp_mc_task, str(mc_repo), mc_merged_base, store=imp_store, scope=imp_scope
            )
            is True
        )
        assert (
            local_verification.develop_output_in_base(
                imp_mc_task, str(mc_repo), mc_squash_base, store=imp_store, scope=imp_scope
            )
            is True
        )
        assert (
            local_verification.develop_output_in_base(
                imp_mc_task, str(mc_repo), mc_merged_reverted_base, store=imp_store, scope=imp_scope
            )
            is False
        )
        assert (
            local_verification.develop_output_in_base(
                imp_mc_task, str(mc_repo), mc_reverted_cp_base, store=imp_store, scope=imp_scope
            )
            is False
        )
        imp_cr_task = _make_imported_task(cr_c2, cr_b0)
        assert (
            local_verification.develop_output_in_base(
                imp_cr_task, str(mc_repo), cr_stripped_head, store=imp_store, scope=imp_scope
            )
            is False
        )
        imp_empty_task = _make_imported_task(mc_empty_sha, mc_b0)
        assert (
            local_verification.develop_output_in_base(
                imp_empty_task, str(mc_repo), mc_merged_empty_base, store=imp_store, scope=imp_scope
            )
            is False
        )
        # Missing or unavailable workspace MUST fail closed even if `integrated_into_base_commit == base` is cached on task!
        assert (
            local_verification.develop_output_in_base(
                {**mc_task, "worktree_base_commit": None, "integrated_into_base_commit": mc_full_base},
                str(tmp_path / "nonexistent-workspace"),
                mc_full_base,
            )
            is False
        )
        assert (
            local_verification.develop_output_in_base(
                {**mc_task, "integrated_into_base_commit": mc_full_base},
                None,
                mc_full_base,
            )
            is False
        )
    finally:
        imp_store.close()


def _r86_probe_html(*, title: str, extra_css: str = "", body_html: str, extra_script: str = "") -> str:
    return textwrap.dedent(
        f"""\
        <!doctype html>
        <html lang="en">
        <head>
          <meta charset="utf-8">
          <title>{title}</title>
          <style>
            :root {{
              --bg: #f8fafc;
              --surface: #ffffff;
              --fg: #0f172a;
              --border: #cbd5e1;
              --accent: #2563eb;
            }}
            * {{ box-sizing: border-box; }}
            body {{
              margin: 0;
              padding: 20px;
              background: var(--bg);
              color: var(--fg);
              font-family: -apple-system, BlinkMacSystemFont, sans-serif;
              font-size: 15px;
              line-height: 1.5;
            }}
            main {{
              max-width: 720px;
              margin: 0 auto;
              padding: 20px;
              background: var(--surface);
              border: 1px solid var(--border);
              border-radius: 10px;
            }}
            .field {{ margin-bottom: 12px; display: flex; flex-direction: column; gap: 4px; }}
            .field input[type="text"], .field select {{
              height: 38px;
              padding: 0 10px;
              border: 1px solid var(--border);
              border-radius: 6px;
              font-size: 14px;
            }}
            .primary-cta {{
              display: inline-flex;
              align-items: center;
              justify-content: center;
              min-width: 120px;
              height: 40px;
              padding: 0 18px;
              border: none;
              border-radius: 8px;
              background: var(--accent);
              color: #ffffff;
              font-weight: 600;
              font-size: 14px;
            }}
            .sr-only {{
              position: absolute;
              width: 1px;
              height: 1px;
              padding: 0;
              margin: -1px;
              overflow: hidden;
              clip: rect(0, 0, 0, 0);
              white-space: nowrap;
              border: 0;
            }}
            .upload-trigger {{
              display: inline-flex;
              align-items: center;
              justify-content: center;
              min-width: 128px;
              height: 40px;
              padding: 0 16px;
              border: 1px solid var(--border);
              border-radius: 8px;
              background: #f1f5f9;
              color: var(--fg);
              font-size: 14px;
              cursor: pointer;
            }}
            {extra_css}
          </style>
        </head>
        <body>
          {body_html}
          {extra_script}
        </body>
        </html>
        """
    )


def test_r86_ui_probe_sr_only_and_active_dialog_edge_cases(tmp_path):
    """Verify `_COLLECT_METRICS_JS` hygiene and real WebKit `sr-only` / `<dialog>` probe contracts."""
    # 1) Static JS invariants: zero backslashes & valid syntax via `node --check`
    assert "\\" not in ui_probe._COLLECT_METRICS_JS, "_COLLECT_METRICS_JS must contain zero backslashes"
    if node_bin := shutil.which("node"):
        js_file = tmp_path / "collect_metrics_m22.js"
        js_file.write_text(ui_probe._COLLECT_METRICS_JS, encoding="utf-8")
        chk = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, timeout=15, check=False)
        assert chk.returncode == 0, chk.stderr

    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit verification")

    def _run_probe(filename: str, html: str, viewport: str = "1440x900") -> dict:
        html_path = tmp_path / filename
        html_path.write_text(html, encoding="utf-8")
        rc, res = ui_probe.run_probe(["--html", str(html_path), "--viewport", viewport, "--audit"])
        assert rc == 0 and res["ok"] is True, (filename, viewport, rc, res)
        return res

    def _signals_by_id(res: dict) -> dict[str, dict]:
        signals = ((res.get("audit") or {}).get("ergonomics") or {}).get("signals") or []
        return {sig["id"]: sig for sig in signals if isinstance(sig, dict) and "id" in sig}

    form_controls_html = """
      <div class="field"><label for="f-title">Title</label><input id="f-title" type="text" value="Draft"></div>
      <div class="field"><label for="f-owner">Owner</label><input id="f-owner" type="text" value="Alex"></div>
      <div class="field"><label for="f-note">Note</label><input id="f-note" type="text" value="Ready"></div>
    """

    # Case 1: Standard `.sr-only` `<input type="file">` paired with `<label>` (desktop & mobile)
    html_sr_label = _r86_probe_html(
        title="SR-Only File Input With Label",
        body_html=f"""
        <main>
          <h1>Upload Settings</h1>
          <form>
            {form_controls_html}
            <div class="field">
              <input id="file-with-label" type="file" class="sr-only">
              <label for="file-with-label" class="upload-trigger">Choose Attachment</label>
            </div>
            <button type="submit" class="primary-cta">Save Record</button>
          </form>
        </main>
        """,
    )
    for vp in ("1440x900", "390x844"):
        res = _run_probe(f"r86-sr-label-{vp}.html", html_sr_label, viewport=vp)
        audit = res["audit"]
        assert audit["ergonomics"]["applicable"] is True, (vp, audit)
        assert "H3_SMALL_TARGET" not in _signals_by_id(res), (vp, audit)
        assert audit["small_tap_target_count"] == 0, (vp, audit)
        assert audit["zero_size_interactive_count"] == 0, (vp, audit)
        assert res["audit_passed"] is True, (vp, res.get("audit_issues"))

    # Case 2: Standard `.sr-only` `<input type="file">` paired with `<button>` trigger (desktop & mobile)
    html_sr_btn = _r86_probe_html(
        title="SR-Only File Input With Button",
        body_html=f"""
        <main>
          <h1>Import Workspace</h1>
          <form>
            {form_controls_html}
            <div class="field">
              <input id="file-with-btn" type="file" class="sr-only" aria-label="Import file">
              <button type="button" class="upload-trigger">Select File</button>
            </div>
            <button type="submit" class="primary-cta">Apply Import</button>
          </form>
        </main>
        """,
    )
    for vp in ("1440x900", "390x844"):
        res = _run_probe(f"r86-sr-btn-{vp}.html", html_sr_btn, viewport=vp)
        audit = res["audit"]
        assert audit["ergonomics"]["applicable"] is True, (vp, audit)
        assert "H3_SMALL_TARGET" not in _signals_by_id(res), (vp, audit)
        assert audit["small_tap_target_count"] == 0, (vp, audit)
        assert res["audit_passed"] is True, (vp, res.get("audit_issues"))

    # Case 3: Negative guard — real 16x16 `<button>` STILL triggers `H3_SMALL_TARGET`
    #         and `[hidden]` with author `display: flex` STILL triggers `H4_HIDDEN_ATTR_OVERRIDDEN`
    html_neg = _r86_probe_html(
        title="Tiny Button And Exposed Hidden",
        extra_css=".exposed-alert { display: flex; padding: 10px; background: #fee2e2; }",
        body_html=f"""
        <main>
          <h1>Guard Regression Check</h1>
          <form>
            {form_controls_html}
            <button id="tiny-action-btn" type="button" style="width:16px;height:16px;padding:0;font-size:10px;">+</button>
            <div id="leaked-hidden-box" class="exposed-alert" hidden>Should stay hidden</div>
            <button type="submit" class="primary-cta">Confirm</button>
          </form>
        </main>
        """,
    )
    res_neg = _run_probe("r86-neg-small-and-hidden.html", html_neg, viewport="1440x900")
    sigs_neg = _signals_by_id(res_neg)
    assert "H3_SMALL_TARGET" in sigs_neg, sigs_neg
    assert "H4_HIDDEN_ATTR_OVERRIDDEN" in sigs_neg and sigs_neg["H4_HIDDEN_ATTR_OVERRIDDEN"]["severity"] == "hard", sigs_neg
    assert res_neg["audit_passed"] is False, res_neg

    # Case 4a: Open `<dialog open>` covering background primary CTA -> NO `H2_OCCLUDED_CTA`, `active_modal_detected=True`
    html_dialog_open = _r86_probe_html(
        title="Open Dialog Covering Background CTA",
        extra_css="""
          dialog#open-dlg {
            position: fixed;
            inset: 0;
            width: 100vw;
            height: 100vh;
            margin: 0;
            padding: 32px;
            border: none;
            background: rgba(15, 23, 42, 0.55);
            display: flex;
            align-items: center;
            justify-content: center;
            z-index: 50;
          }
          .dlg-card {
            width: 420px;
            padding: 24px;
            border-radius: 12px;
            background: #ffffff;
          }
        """,
        body_html="""
        <main>
          <h1>Background Page</h1>
          <p>Main page action sitting underneath the active dialog.</p>
          <button id="bg-primary-cta" type="button" class="primary-cta" data-coco-primary="true">Background Save</button>
        </main>
        <dialog id="open-dlg" open>
          <div class="dlg-card">
            <h2>Confirm Action</h2>
            <p>Proceed with updating the active item?</p>
            <button id="dlg-confirm-btn" type="button" class="primary-cta">Confirm Update</button>
          </div>
        </dialog>
        """,
    )
    res_dlg_open = _run_probe("r86-dialog-open.html", html_dialog_open, viewport="1440x900")
    tel_dlg_open = res_dlg_open["audit"]["ergonomics"]["visual_telemetry"]
    assert tel_dlg_open.get("active_modal_detected") is True, tel_dlg_open
    assert type(res_dlg_open["dom_metrics"]["interactive_count"]) is int and res_dlg_open["dom_metrics"]["interactive_count"] >= 2, res_dlg_open["dom_metrics"]
    assert "H2_OCCLUDED_CTA" not in _signals_by_id(res_dlg_open), res_dlg_open["audit"]
    assert res_dlg_open["audit_passed"] is True, res_dlg_open.get("audit_issues")

    # Case 4b: `.showModal()` `<dialog>` covering background primary CTA -> NO `H2_OCCLUDED_CTA`, `active_modal_detected=True`
    html_show_modal = _r86_probe_html(
        title="ShowModal Dialog Covering Background CTA",
        extra_css="""
          dialog#native-modal {
            width: 440px;
            padding: 24px;
            border: 1px solid var(--border);
            border-radius: 12px;
            background: #ffffff;
          }
          dialog#native-modal::backdrop {
            background: rgba(15, 23, 42, 0.55);
          }
          #bg-centered-cta {
            position: fixed;
            top: 50%;
            left: 50%;
            transform: translate(-50%, -50%);
          }
        """,
        body_html="""
        <main>
          <h1>Workspace</h1>
          <button id="bg-centered-cta" type="button" class="primary-cta" data-coco-primary="true">Centered Primary</button>
        </main>
        <dialog id="native-modal">
          <h2>Modal Details</h2>
          <p>Review before applying.</p>
          <button id="modal-ok-btn" type="button" class="primary-cta">Apply Now</button>
        </dialog>
        """,
        extra_script="<script>document.getElementById('native-modal').showModal();</script>",
    )
    res_show_modal = _run_probe("r86-dialog-showmodal.html", html_show_modal, viewport="1440x900")
    tel_show_modal = res_show_modal["audit"]["ergonomics"]["visual_telemetry"]
    assert tel_show_modal.get("active_modal_detected") is True, tel_show_modal
    assert "H2_OCCLUDED_CTA" not in _signals_by_id(res_show_modal), res_show_modal["audit"]
    assert res_show_modal["audit_passed"] is True, res_show_modal.get("audit_issues")

    # Case 5: Occluded CTA INSIDE open `<dialog>` STILL hard-fails `H2_OCCLUDED_CTA`
    html_inner_occluded = _r86_probe_html(
        title="Occluded CTA Inside Open Dialog",
        extra_css="""
          dialog#occluded-modal {
            position: relative;
            width: 440px;
            padding: 24px;
            border: 1px solid var(--border);
            border-radius: 12px;
            background: #ffffff;
          }
          #inner-blocker {
            position: absolute;
            inset: 0;
            z-index: 30;
            background: rgba(15, 23, 42, 0.65);
          }
        """,
        body_html="""
        <main><h1>Workspace</h1></main>
        <dialog id="occluded-modal">
          <h2>Broken Dialog</h2>
          <p>An inner overlay blocks the dialog CTA.</p>
          <button id="dlg-blocked-cta" type="button" class="primary-cta" data-coco-primary="true">Blocked Confirm</button>
          <div id="inner-blocker"></div>
        </dialog>
        """,
        extra_script="<script>document.getElementById('occluded-modal').showModal();</script>",
    )
    res_inner_occ = _run_probe("r86-dialog-inner-occluded.html", html_inner_occluded, viewport="1440x900")
    sigs_inner_occ = _signals_by_id(res_inner_occ)
    assert res_inner_occ["audit"]["ergonomics"]["visual_telemetry"].get("active_modal_detected") is True, res_inner_occ["audit"]
    assert "H2_OCCLUDED_CTA" in sigs_inner_occ and sigs_inner_occ["H2_OCCLUDED_CTA"]["severity"] == "hard", sigs_inner_occ
    assert res_inner_occ["audit_passed"] is False, res_inner_occ

    # Case 6: Plain non-dialog blocking `<div id="blocking-overlay">` STILL hard-fails `H2_OCCLUDED_CTA`
    html_plain_blocker = _r86_probe_html(
        title="Plain Blocking Overlay",
        extra_css="""
          #blocking-overlay {
            position: fixed;
            inset: 0;
            z-index: 999;
            background: rgba(15, 23, 42, 0.5);
          }
        """,
        body_html="""
        <main>
          <h1>Workspace</h1>
          <p>A stuck backdrop covers the page.</p>
          <button id="stuck-page-cta" type="button" class="primary-cta">Publish</button>
        </main>
        <div id="blocking-overlay"></div>
        """,
    )
    res_plain = _run_probe("r86-plain-blocking-overlay.html", html_plain_blocker, viewport="1440x900")
    sigs_plain = _signals_by_id(res_plain)
    assert res_plain["audit"]["ergonomics"]["visual_telemetry"].get("active_modal_detected") is False, res_plain["audit"]
    assert "H2_OCCLUDED_CTA" in sigs_plain and sigs_plain["H2_OCCLUDED_CTA"]["severity"] == "hard", sigs_plain
    assert res_plain["audit_passed"] is False, res_plain
