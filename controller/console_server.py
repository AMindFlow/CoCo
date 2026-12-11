"""Loopback-only local HTTP/1.1 bridge for the CoCo resource workbench console."""

import argparse
import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import secrets
import signal
import sys
import urllib.parse


CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

ALLOWED_ASSETS = {
    "styles.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}

SESSION_COOKIE_NAME = "coco_console_session"
MAX_REQUEST_LINE_BYTES = 8192
MAX_HEADER_COUNT = 100
MAX_HEADERS_BYTES = 32768
MAX_BODY_BYTES = 1024 * 1024

_STATUS_PHRASES = {
    200: "OK",
    303: "See Other",
    400: "Bad Request",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Payload Too Large",
    414: "URI Too Long",
    431: "Request Header Fields Too Large",
    500: "Internal Server Error",
    501: "Not Implemented",
    503: "Service Unavailable",
}

_SENSITIVE_KEY_NAMES = frozenset({
    "token",
    "coco_token",
    "github_token",
    "gh_token",
    "access_token",
    "api_key",
    "provider_api_key",
    "private_key",
    "access_key",
    "bearer",
    "authorization",
    "password",
    "passwd",
    "secret",
    "client_secret",
    "credential",
})


def _is_loopback_host(host: str) -> bool:
    if not isinstance(host, str):
        return False
    candidate = host.strip()
    if not candidate:
        return False
    if candidate.lower() == "localhost":
        return True
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def _allowed_hosts(actual_port: int, bind_host: str) -> set[str]:
    hosts = {
        "127.0.0.1",
        "localhost",
        "[::1]",
        f"127.0.0.1:{actual_port}",
        f"localhost:{actual_port}",
        f"[::1]:{actual_port}",
    }
    clean = bind_host.strip().lower()
    if clean:
        if ":" in clean and not clean.startswith("["):
            hosts.add(f"[{clean}]")
            hosts.add(f"[{clean}]:{actual_port}")
        else:
            hosts.add(clean)
            hosts.add(f"{clean}:{actual_port}")
    return hosts


def _allowed_origins(actual_port: int, bind_host: str) -> set[str]:
    origins = {
        f"http://127.0.0.1:{actual_port}",
        f"http://localhost:{actual_port}",
        f"http://[::1]:{actual_port}",
    }
    clean = bind_host.strip().lower()
    if clean:
        host_part = f"[{clean}]" if ":" in clean and not clean.startswith("[") else clean
        origins.add(f"http://{host_part}:{actual_port}")
    return origins


def _parse_cookie(header_value: str, name: str) -> str | None:
    for part in header_value.split(";"):
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        if key.strip() == name:
            return val.strip()
    return None


def _parse_bool_param(raw: str, name: str) -> bool:
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes"}:
        return True
    if lowered in {"0", "false", "no"}:
        return False
    raise ValueError(f"{name} must be a boolean")


def _parse_list_param(values: list[str]) -> list[str]:
    items = []
    for raw in values:
        for piece in raw.split(","):
            piece = piece.strip()
            if piece:
                items.append(piece)
    return items


def _collect_secrets(home: Path, ticket: str, session_cookie: str) -> tuple[str, ...]:
    found = [ticket, session_cookie]
    env_token = os.environ.get("COCO_TOKEN")
    if env_token:
        found.append(env_token)
    connections_path = home / "connections.json"
    try:
        if connections_path.is_file():
            bindings = json.loads(connections_path.read_text(encoding="utf-8"))
            if isinstance(bindings, dict):
                for token in bindings.keys():
                    if isinstance(token, str) and token:
                        found.append(token)
    except (OSError, ValueError):
        pass
    # Longest first to avoid partial substring mismatches during redaction.
    return tuple(sorted({s for s in found if s}, key=len, reverse=True))


def _scrub_string(value: str, known_secrets: tuple[str, ...]) -> str:
    text = value.replace("COCO_TOKEN", "[REDACTED]")
    for secret in known_secrets:
        if secret in text:
            text = text.replace(secret, "[REDACTED]")
    return text


def _scrub_value(value, known_secrets: tuple[str, ...]):
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            norm = str(key).lower().replace("-", "_")
            if norm in _SENSITIVE_KEY_NAMES:
                cleaned[key] = "[REDACTED]"
            else:
                cleaned[key] = _scrub_value(item, known_secrets)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_scrub_value(item, known_secrets) for item in value]
    if isinstance(value, str):
        return _scrub_string(value, known_secrets)
    return value


def _scrub_bytes(payload: bytes, known_secrets: tuple[str, ...]) -> bytes:
    cleaned = payload.replace(b"COCO_TOKEN", b"[REDACTED]")
    for secret in known_secrets:
        raw = secret.encode("utf-8")
        if raw in cleaned:
            cleaned = cleaned.replace(raw, b"[REDACTED]")
    return cleaned


def _load_static_asset(filename: str) -> bytes | None:
    local_path = Path(__file__).resolve().parent / "console_static" / filename
    if local_path.is_file():
        return local_path.read_bytes()
    try:
        from importlib import resources as importlib_resources

        resource = importlib_resources.files("controller.console_static").joinpath(filename)
        if resource.is_file():
            return resource.read_bytes()
    except (ModuleNotFoundError, FileNotFoundError, OSError):
        pass
    return None


def _http_status_for_error(code: str) -> int:
    if code in {"RESOURCE_CONFIG_CONFLICT", "STATE_CONFLICT"}:
        return 409
    if code in {"PERMISSION_REQUIRED", "AUTH_REQUIRED"}:
        return 403
    if code == "NOT_FOUND":
        return 404
    if code in {"RESOURCE_CONFIG_UNAVAILABLE", "DAEMON_STOPPING"}:
        return 503
    if code == "INTERNAL_ERROR":
        return 500
    return 400


class ConsoleServer:
    """Loopback-only asyncio HTTP/1.1 console bridge talking to local deliveryd."""

    def __init__(self, *, home: Path, bind_host: str, port: int, default_project: str | None = None):
        self.home = Path(home)
        self.bind_host = bind_host
        self.port = port
        self.default_project = default_project
        self.ticket = secrets.token_urlsafe(32)
        self._ticket_redeemed = False
        cookie_secret = secrets.token_bytes(32)
        self.session_cookie = hmac.new(
            cookie_secret, self.ticket.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        self.actual_port: int | None = None
        self._allowed_host_set: set[str] = set()
        self._allowed_origin_set: set[str] = set()
        self._active_tasks: set[asyncio.Task] = set()
        self._server: asyncio.AbstractServer | None = None

    def _secrets(self) -> tuple[str, ...]:
        return _collect_secrets(self.home, self.ticket, self.session_cookie)

    async def _send_response(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        headers: dict[str, str],
        body: bytes = b"",
        *,
        head_only: bool = False,
        scrub: bool = True,
    ) -> None:
        if scrub and body:
            body = _scrub_bytes(body, self._secrets())
        phrase = _STATUS_PHRASES.get(status, "Error")
        final_headers = {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            **headers,
            "Content-Length": str(len(body)),
            "Connection": "close",
        }
        head_lines = [f"HTTP/1.1 {status} {phrase}"]
        for key, val in final_headers.items():
            safe_val = str(val).replace("\r", "").replace("\n", "")
            head_lines.append(f"{key}: {safe_val}")
        raw_head = ("\r\n".join(head_lines) + "\r\n\r\n").encode("latin-1")
        try:
            writer.write(raw_head)
            if not head_only and body:
                writer.write(body)
            await writer.drain()
        except (ConnectionError, BrokenPipeError, OSError):
            pass

    async def _send_json(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        payload: object,
        *,
        extra_headers: dict[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
        known = self._secrets()
        cleaned = _scrub_value(payload, known)
        body = json.dumps(cleaned, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            **(extra_headers or {}),
        }
        await self._send_response(writer, status, headers, body, head_only=head_only, scrub=True)

    def _is_authenticated(self, headers: dict[str, str]) -> bool:
        token_hdr = headers.get("x-coco-console-token")
        if token_hdr is not None and hmac.compare_digest(token_hdr.strip(), self.ticket):
            return True
        cookie_hdr = headers.get("cookie")
        if cookie_hdr is not None:
            cookie_val = _parse_cookie(cookie_hdr, SESSION_COOKIE_NAME)
            if cookie_val is not None and hmac.compare_digest(cookie_val, self.session_cookie):
                return True
        return False

    def _origin_allowed(self, headers: dict[str, str]) -> bool:
        origin = headers.get("origin")
        if origin is not None and origin.strip().lower() not in self._allowed_origin_set:
            return False
        sec_fetch_site = headers.get("sec-fetch-site")
        if sec_fetch_site is not None and sec_fetch_site.strip().lower() == "cross-site":
            return False
        return True

    async def _ipc(self, command: str, payload: dict):
        from cli.client import request as ipc_request

        try:
            return await ipc_request(command, payload, home=self.home)
        except json.JSONDecodeError as exc:
            raise OSError("Local deliveryd returned an incomplete response") from exc

    async def _handle_api(
        self,
        method: str,
        path: str,
        qs: dict[str, list[str]],
        headers: dict[str, str],
        body: bytes,
        writer: asyncio.StreamWriter,
    ) -> None:
        from controller.errors import DeliveryError

        if not self._origin_allowed(headers):
            await self._send_json(
                writer,
                403,
                {"code": "CONSOLE_ORIGIN_FORBIDDEN", "message": "Cross-origin console requests are forbidden"},
            )
            return
        if not self._is_authenticated(headers):
            await self._send_json(
                writer,
                403,
                {"code": "AUTH_REQUIRED", "message": "Console authentication required"},
            )
            return

        head_only = method == "HEAD"
        try:
            if path == "/api/snapshot":
                if method not in {"GET", "HEAD"}:
                    await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use GET"})
                    return
                explicit_project = (qs.get("project_id") or [None])[0]
                if isinstance(explicit_project, str):
                    explicit_project = explicit_project.strip() or None
                selected_project = explicit_project or self.default_project
                # Sample per-scope cursors BEFORE reading snapshot state so concurrent events
                # occurring during snapshot generation are never skipped by restarted wait loops.
                auth_wait = await self._ipc(
                    "project.wait",
                    {"scope_id": "authority", "after_cursor": 0, "timeout_seconds": 0, "limit": 1},
                )
                cursors: dict[str, int] = {"authority": int(auth_wait.get("latest_cursor", 0))}
                if selected_project and selected_project != "authority":
                    try:
                        proj_wait = await self._ipc(
                            "project.wait",
                            {"scope_id": selected_project, "after_cursor": 0, "timeout_seconds": 0, "limit": 1},
                        )
                        cursors[selected_project] = int(proj_wait.get("latest_cursor", 0))
                    except DeliveryError as exc:
                        if explicit_project is None and exc.code == "NOT_FOUND":
                            pass
                        else:
                            raise
                overview_payload: dict = {"scope_id": "authority"}
                if selected_project:
                    overview_payload["project_id"] = selected_project
                overview = await self._ipc("resources.overview", overview_payload)
                brief = None
                if selected_project:
                    include_details = True
                    if "include_details" in qs:
                        include_details = _parse_bool_param(qs["include_details"][0], "include_details")
                    brief_payload: dict = {"scope_id": selected_project, "include_details": include_details}
                    if "target_sha" in qs and qs["target_sha"][0].strip():
                        brief_payload["target_sha"] = qs["target_sha"][0].strip()
                    try:
                        brief = await self._ipc("project.brief", brief_payload)
                    except DeliveryError as exc:
                        if explicit_project is None and exc.code == "NOT_FOUND":
                            brief = None
                        else:
                            raise
                if brief is None and selected_project and selected_project != "authority":
                    cursors.pop(selected_project, None)
                await self._send_json(
                    writer,
                    200,
                    {
                        "overview": overview,
                        "brief": brief,
                        "cursor": max(cursors.values()),
                        "cursors": cursors,
                    },
                    head_only=head_only,
                )
                return

            if path == "/api/route-preview":
                if method != "POST":
                    await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use POST"})
                    return
                data = self._parse_json_object(body)
                route_req = {
                    key: data[key]
                    for key in ("role", "config_groups", "project_id", "task_id", "constraints")
                    if key in data and data[key] is not None
                }
                ipc_payload: dict = {"scope_id": "authority", "route_preview": route_req}
                if data.get("project_id"):
                    ipc_payload["project_id"] = data["project_id"]
                overview = await self._ipc("resources.overview", ipc_payload)
                await self._send_json(writer, 200, overview.get("route_preview"))
                return

            if path == "/api/home-paths":
                if method in {"GET", "HEAD"}:
                    result = await self._ipc("home.paths.get", {"scope_id": "authority"})
                elif method == "POST":
                    try:
                        data = self._parse_json_object(body)
                    except ValueError as exc:
                        raise DeliveryError("INPUT_INVALID", str(exc), details={"field_path": "/payload"}) from exc
                    data["scope_id"] = "authority"
                    data.setdefault("request_id", secrets.token_hex(16))
                    result = await self._ipc("home.paths.update", data)
                else:
                    await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use GET or POST"})
                    return
                await self._send_json(writer, 200, result, head_only=head_only)
                return

            if path == "/api/resources/update":
                if method != "POST":
                    await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use POST"})
                    return
                data = self._parse_json_object(body)
                if isinstance(data.get("source"), str) and data["source"].strip() == "coco-console":
                    data = {key: value for key, value in data.items() if key != "source"}
                ipc_payload = {"scope_id": "authority", **data}
                try:
                    result = await self._ipc("resources.update", ipc_payload)
                except DeliveryError as exc:
                    if exc.code in {"RESOURCE_SOURCE_UNREADABLE", "RESOURCE_CONFIG_UNAVAILABLE"}:
                        details = dict(exc.details) if isinstance(exc.details, dict) else {}
                        missing_path = details.get("source")
                        target_path = (
                            missing_path
                            if isinstance(missing_path, str) and missing_path.strip()
                            else str(self.home / "resources.json")
                        )
                        init_command = (
                            f"deliveryd --home {self.home} --resources {target_path} && "
                            f"deliveryctl --home {self.home} resources.bootstrap_local "
                            "--payload '{\"scope_id\":\"authority\",\"request_id\":\"boot-1\"}'"
                        )
                        hint = (
                            f"资源配置文件不可读或尚未初始化（目标路径：{target_path}）。"
                            "请先创建包含 schemaVersion 与 groups 的 JSON 配置文件，"
                            f"通过 deliveryd --home {self.home} --resources {target_path} 启动，"
                            "再执行 resources.bootstrap_local（scope_id='authority'）完成本地宿主探活。"
                        )
                        next_step = (
                            f"创建 {target_path}（包含 schemaVersion: 1 与 groups 配置），"
                            f"使用 --resources {target_path} 启动 deliveryd 并运行 resources.bootstrap_local。"
                        )
                        enriched_details = {
                            **details,
                            "source": target_path,
                            "hint": hint,
                            "next_step": next_step,
                            "init_command": init_command,
                        }
                        status = _http_status_for_error(exc.code)
                        body_obj = {
                            **enriched_details,
                            "code": exc.code,
                            "message": f"{exc} ({hint})",
                            "details": enriched_details,
                        }
                        await self._send_json(writer, status, body_obj)
                        return
                    raise
                await self._send_json(writer, 200, result)
                return

            if path == "/api/dispatch":
                if method != "POST":
                    await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use POST"})
                    return
                data = self._parse_json_object(body)
                if "project_id" in data and "scope_id" not in data:
                    data["scope_id"] = data.pop("project_id")
                data.pop("role", None)
                if "option_id" in data and "ordered_option_ids" not in data:
                    option_id = data.pop("option_id")
                    if option_id:
                        data["ordered_option_ids"] = [option_id]
                if "expected_revision" not in data and isinstance(data.get("scope_id"), str) and isinstance(data.get("task_id"), str):
                    task_rec = await self._ipc("task.get", {"scope_id": data["scope_id"], "task_id": data["task_id"]})
                    data["expected_revision"] = task_rec["task_revision"]
                result = await self._ipc("task.dispatch", data)
                await self._send_json(writer, 200, result)
                return

            if path == "/api/events/wait":
                if method not in {"GET", "HEAD"}:
                    await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use GET"})
                    return
                scope_id = (qs.get("scope_id") or ["authority"])[0].strip() or "authority"
                wait_payload: dict = {"scope_id": scope_id}
                if "after_cursor" in qs:
                    wait_payload["after_cursor"] = int(qs["after_cursor"][0])
                if "timeout_seconds" in qs:
                    timeout_val = float(qs["timeout_seconds"][0])
                    if timeout_val != timeout_val or abs(timeout_val) == float("inf") or timeout_val < 0:
                        raise ValueError("timeout_seconds must be a finite non-negative number")
                    wait_payload["timeout_seconds"] = timeout_val
                if "limit" in qs:
                    wait_payload["limit"] = int(qs["limit"][0])
                if "session_id" in qs and qs["session_id"][0].strip():
                    wait_payload["session_id"] = qs["session_id"][0].strip()
                if "include_authority" in qs:
                    wait_payload["include_authority"] = _parse_bool_param(
                        qs["include_authority"][0], "include_authority"
                    )
                if "ack_consumed" in qs:
                    wait_payload["ack_consumed"] = _parse_bool_param(
                        qs["ack_consumed"][0], "ack_consumed"
                    )
                for list_key in ("event_types", "task_ids", "attempt_ids"):
                    if list_key in qs:
                        items = _parse_list_param(qs[list_key])
                        if items:
                            wait_payload[list_key] = items
                result = await self._ipc("project.wait", wait_payload)
                await self._send_json(writer, 200, result, head_only=head_only)
                return

            await self._send_json(writer, 404, {"code": "NOT_FOUND", "message": "Unknown console endpoint"})
        except DeliveryError as exc:
            status = _http_status_for_error(exc.code)
            details = exc.details if isinstance(exc.details, dict) else {}
            body_obj = {**details, "code": exc.code, "message": str(exc)}
            await self._send_json(writer, status, body_obj)
        except ValueError as exc:
            await self._send_json(writer, 400, {"code": "INPUT_INVALID", "message": str(exc)})
        except (OSError, EOFError, asyncio.TimeoutError):
            await self._send_json(
                writer,
                503,
                {"code": "DAEMON_UNAVAILABLE", "message": "Local deliveryd is unreachable"},
            )

    @staticmethod
    def _parse_json_object(body: bytes) -> dict:
        if not body:
            raise ValueError("JSON request body is required")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON request body") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._active_tasks.add(task)
        try:
            await self._serve_request(reader, writer)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self._send_json(
                writer,
                500,
                {"code": "INTERNAL_ERROR", "message": "Console server error"},
            )
        finally:
            if task is not None:
                self._active_tasks.discard(task)
            try:
                writer.close()
                await writer.wait_closed()
            except (ConnectionError, BrokenPipeError, OSError):
                pass

    async def _serve_request(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
        except (asyncio.TimeoutError, ConnectionError, OSError):
            return
        if not raw_line:
            return
        if len(raw_line) > MAX_REQUEST_LINE_BYTES:
            await self._send_json(writer, 414, {"code": "INPUT_INVALID", "message": "Request URI too long"})
            return
        try:
            request_line = raw_line.decode("latin-1").strip()
            parts = request_line.split(" ")
            if len(parts) != 3:
                raise ValueError("Malformed HTTP request line")
            method, target, version = parts
            if version not in {"HTTP/1.0", "HTTP/1.1"}:
                raise ValueError("Unsupported HTTP version")
        except ValueError:
            await self._send_json(writer, 400, {"code": "INPUT_INVALID", "message": "Malformed HTTP request"})
            return

        headers: dict[str, str] = {}
        total_header_bytes = 0
        header_count = 0
        while True:
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=10.0)
            except (asyncio.TimeoutError, ConnectionError, OSError):
                return
            if not line or line in {b"\r\n", b"\n"}:
                break
            total_header_bytes += len(line)
            header_count += 1
            if header_count > MAX_HEADER_COUNT or total_header_bytes > MAX_HEADERS_BYTES:
                await self._send_json(writer, 431, {"code": "INPUT_INVALID", "message": "Request headers too large"})
                return
            decoded = line.decode("latin-1").rstrip("\r\n")
            if ":" not in decoded:
                await self._send_json(writer, 400, {"code": "INPUT_INVALID", "message": "Malformed HTTP header"})
                return
            name, value = decoded.split(":", 1)
            key = name.strip().lower()
            val = value.strip()
            if key == "cookie" and key in headers:
                headers[key] = headers[key] + "; " + val
            else:
                headers[key] = val

        host_header = headers.get("host")
        if version == "HTTP/1.1" and not host_header:
            await self._send_json(writer, 400, {"code": "INPUT_INVALID", "message": "Host header is required"})
            return
        if host_header is not None and host_header.strip().lower() not in self._allowed_host_set:
            await self._send_json(
                writer,
                403,
                {"code": "CONSOLE_HOST_FORBIDDEN", "message": "Console accepts only loopback Host headers"},
            )
            return

        if "transfer-encoding" in headers:
            await self._send_json(
                writer,
                501,
                {"code": "CAPABILITY_UNSUPPORTED", "message": "Chunked transfer encoding is not supported"},
            )
            return

        body = b""
        if "content-length" in headers:
            try:
                content_length = int(headers["content-length"])
            except ValueError:
                await self._send_json(writer, 400, {"code": "INPUT_INVALID", "message": "Invalid Content-Length"})
                return
            if content_length < 0:
                await self._send_json(writer, 400, {"code": "INPUT_INVALID", "message": "Invalid Content-Length"})
                return
            if content_length > MAX_BODY_BYTES:
                await self._send_json(writer, 413, {"code": "INPUT_INVALID", "message": "Request body too large"})
                return
            if content_length > 0:
                try:
                    body = await asyncio.wait_for(reader.readexactly(content_length), timeout=10.0)
                except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                    await self._send_json(writer, 400, {"code": "INPUT_INVALID", "message": "Incomplete request body"})
                    return

        parsed = urllib.parse.urlsplit(target)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        head_only = method == "HEAD"

        if path == "/":
            if method not in {"GET", "HEAD"}:
                await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use GET"})
                return
            content = _load_static_asset("index.html")
            if content is None:
                await self._send_json(writer, 404, {"code": "NOT_FOUND", "message": "Console UI assets not installed"})
                return
            await self._send_response(
                writer,
                200,
                {
                    "Content-Type": "text/html; charset=utf-8",
                    "Content-Security-Policy": CSP_HEADER,
                    "Cache-Control": "no-store",
                },
                content,
                head_only=head_only,
                scrub=True,
            )
            return

        if path.startswith("/assets/"):
            if method not in {"GET", "HEAD"}:
                await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use GET"})
                return
            asset_name = path[len("/assets/"):]
            content_type = ALLOWED_ASSETS.get(asset_name)
            if content_type is None:
                await self._send_json(writer, 404, {"code": "NOT_FOUND", "message": "Unknown console asset"})
                return
            content = _load_static_asset(asset_name)
            if content is None:
                await self._send_json(writer, 404, {"code": "NOT_FOUND", "message": "Console asset not installed"})
                return
            await self._send_response(
                writer,
                200,
                {
                    "Content-Type": content_type,
                    "Content-Security-Policy": CSP_HEADER,
                    "Cache-Control": "no-store",
                },
                content,
                head_only=head_only,
                scrub=True,
            )
            return

        if path == "/auth":
            if method not in {"GET", "HEAD"}:
                await self._send_json(writer, 405, {"code": "METHOD_NOT_ALLOWED", "message": "Use GET"})
                return
            tickets = qs.get("ticket") or []
            provided = tickets[0] if len(tickets) == 1 else ""
            if not provided or not hmac.compare_digest(provided, self.ticket):
                await self._send_json(
                    writer,
                    403,
                    {"code": "AUTH_REQUIRED", "message": "Invalid console authentication ticket"},
                    head_only=head_only,
                )
                return
            if self._ticket_redeemed:
                await self._send_json(
                    writer,
                    403,
                    {
                        "code": "AUTH_REQUIRED",
                        "message": (
                            "One-time console authentication ticket has already been used; "
                            "restart coco-console or continue in your authenticated browser session"
                        ),
                    },
                    head_only=head_only,
                )
                return
            location = (
                f"/?project={urllib.parse.quote(self.default_project, safe='')}"
                if self.default_project
                else "/"
            )
            response_headers = {
                "Location": location,
                "Cache-Control": "no-store",
                "Content-Security-Policy": CSP_HEADER,
            }
            if method == "GET":
                self._ticket_redeemed = True
                response_headers["Set-Cookie"] = (
                    f"{SESSION_COOKIE_NAME}={self.session_cookie}; "
                    "HttpOnly; SameSite=Strict; Path=/"
                )
            await self._send_response(
                writer,
                303,
                response_headers,
                b"",
                head_only=head_only,
                scrub=False,
            )
            return

        if path.startswith("/api/"):
            await self._handle_api(method, path, qs, headers, body, writer)
            return

        await self._send_json(writer, 404, {"code": "NOT_FOUND", "message": "Not found"})

    async def serve(self) -> None:
        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass

        self._server = await asyncio.start_server(
            self._handle_client,
            host=self.bind_host,
            port=self.port,
        )
        sockets = self._server.sockets or []
        if not sockets:
            raise RuntimeError("Console server failed to bind a loopback socket")
        self.actual_port = sockets[0].getsockname()[1]
        self._allowed_host_set = _allowed_hosts(self.actual_port, self.bind_host)
        self._allowed_origin_set = _allowed_origins(self.actual_port, self.bind_host)

        display_host = (
            f"[{self.bind_host}]"
            if ":" in self.bind_host and not self.bind_host.startswith("[")
            else ("127.0.0.1" if self.bind_host.lower() == "localhost" else self.bind_host)
        )
        print(
            f"CoCo Console ready: http://{display_host}:{self.actual_port}/auth?ticket={self.ticket}",
            flush=True,
        )

        try:
            await stop_event.wait()
        finally:
            self._server.close()
            pending = list(self._active_tasks)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            await self._server.wait_closed()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coco-console",
        description="Loopback-only local resource workbench console for CoCo.",
    )
    parser.add_argument(
        "--home",
        default=None,
        help="CoCo state directory (defaults to COCO_HOME or ~/.agent/delivery).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Loopback bind host (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Loopback bind port; use 0 for an ephemeral port (default: 8765).",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="Optional default project scope_id.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not _is_loopback_host(args.host):
        print(
            json.dumps({
                "error": {
                    "code": "CONSOLE_BIND_FORBIDDEN",
                    "message": "Console binds only to loopback addresses",
                }
            }),
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1)

    if not (0 <= args.port <= 65535):
        print(
            json.dumps({
                "error": {
                    "code": "INPUT_INVALID",
                    "message": "Port must be between 0 and 65535",
                }
            }),
            file=sys.stderr,
            flush=True,
        )
        raise SystemExit(1)

    bind_host = args.host.strip()
    if bind_host.startswith("[") and bind_host.endswith("]"):
        bind_host = bind_host[1:-1]

    if args.home is not None:
        home = Path(args.home).expanduser()
    else:
        from controller.daemon import default_home

        home = default_home()

    server = ConsoleServer(
        home=home,
        bind_host=bind_host,
        port=args.port,
        default_project=args.project,
    )
    try:
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
