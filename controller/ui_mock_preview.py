"""Managed real-browser mock-data UI self-test helper (`coco-ui-mock-preview`).

Serves static files strictly inside a validated `workspace_root` alongside
declarative JSON `mock_routes` on an ephemeral loopback port (`127.0.0.1:0`),
renders via `controller.ui_probe.run_probe`, strips ancillary PNG text chunks
(`tEXt`/`iTXt`/`zTXt`), and writes sanitized screenshots atomically (`0600`).

Also provides `PreviewBridge`, a host-side filesystem mailbox bridge allowing
sandboxed workers (`COCO_PREVIEW_BRIDGE_DIR`) to invoke real-browser mock-data
previews using pure file I/O with zero sandbox relaxation or arbitrary command
execution.
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mimetypes
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import stat
import sys
import tempfile
from threading import Event, Thread
import time
from typing import Any
from urllib.parse import quote, unquote, urlsplit
import uuid
import zlib

if not __package__:
    _ROOT = str(Path(__file__).resolve().parent.parent)
    if not sys.path or sys.path[0] != _ROOT:
        sys.path.insert(0, _ROOT)

from controller.errors import DeliveryError
from controller import ui_probe


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_TEXT_CHUNKS = frozenset({b"tEXt", b"iTXt", b"zTXt"})
_MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024
_MAX_STATIC_BYTES = 20 * 1024 * 1024
_MAX_BRIDGE_REQ_BYTES = 1 * 1024 * 1024
_MAX_REQUEST_BODY_BYTES = 4 * 1024 * 1024
_MAX_MOCK_ROUTES = 256
_DEFAULT_VIEWPORTS = ("1440x900", "390x844")
_ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_MIME_BY_SUFFIX = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".cjs": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".wasm": "application/wasm",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}


def _validate_workspace_root(workspace_root: str | os.PathLike[str]) -> Path:
    if not isinstance(workspace_root, (str, os.PathLike)):
        raise DeliveryError("INPUT_INVALID", "workspace_root must be a directory path")
    raw = os.fspath(workspace_root)
    if not raw or "\0" in raw:
        raise DeliveryError("INPUT_INVALID", "workspace_root must be a non-empty path")
    candidate = Path(raw)
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise DeliveryError("INPUT_INVALID", f"workspace_root does not exist: {raw}") from exc
    if not resolved.is_dir():
        raise DeliveryError("INPUT_INVALID", f"workspace_root is not a directory: {raw}")
    return resolved


def _parse_relative_posix_path(raw: Any, *, field_name: str) -> PurePosixPath:
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw or "\\" in raw:
        raise DeliveryError("INPUT_INVALID", f"{field_name} must be a clean relative POSIX path")
    if raw.startswith("/") or PureWindowsPath(raw).drive:
        raise DeliveryError("INPUT_INVALID", f"{field_name} must be relative to workspace_root")
    raw_segments = raw.split("/")
    if ".." in raw_segments:
        raise DeliveryError("INPUT_INVALID", f"{field_name} must not contain '..' path traversal")
    rel = PurePosixPath(raw)
    if rel.is_absolute() or not rel.parts or ".." in rel.parts:
        raise DeliveryError("INPUT_INVALID", f"{field_name} must be a relative path inside workspace_root")
    return rel


def _resolve_safe_relative_file(root: Path, raw_rel: Any, *, field_name: str) -> tuple[PurePosixPath, Path]:
    rel = _parse_relative_posix_path(raw_rel, field_name=field_name)
    cur = root
    for part in rel.parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except OSError as exc:
            raise DeliveryError("INPUT_INVALID", f"{field_name} does not exist inside workspace_root") from exc
        if stat.S_ISLNK(st.st_mode):
            target = cur.resolve(strict=False)
            if not target.is_relative_to(root):
                raise DeliveryError("INPUT_INVALID", f"{field_name} symlink escapes workspace_root")
    try:
        resolved = cur.resolve(strict=True)
    except OSError as exc:
        raise DeliveryError("INPUT_INVALID", f"{field_name} does not exist inside workspace_root") from exc
    if not resolved.is_relative_to(root):
        raise DeliveryError("INPUT_INVALID", f"{field_name} escapes workspace_root")
    if not resolved.is_file():
        raise DeliveryError("INPUT_INVALID", f"{field_name} must point to a regular file inside workspace_root")
    return rel, resolved


def _normalize_mock_routes(mock_routes: Any) -> dict[tuple[str, str], dict[str, Any]]:
    if mock_routes is None:
        return {}
    if not isinstance(mock_routes, dict):
        raise DeliveryError("INPUT_INVALID", "mock_routes must be a JSON object mapping route keys to response specs")
    if len(mock_routes) > _MAX_MOCK_ROUTES:
        raise DeliveryError("INPUT_INVALID", f"mock_routes cannot define more than {_MAX_MOCK_ROUTES} routes")

    normalized: dict[tuple[str, str], dict[str, Any]] = {}
    for raw_key, spec in mock_routes.items():
        if not isinstance(raw_key, str) or not raw_key.strip() or "\0" in raw_key:
            raise DeliveryError("INPUT_INVALID", "mock_routes keys must be non-empty strings")
        key_text = raw_key.strip()
        if " " in key_text:
            parts = key_text.split(None, 1)
            if len(parts) != 2:
                raise DeliveryError("INPUT_INVALID", f"Invalid mock route key: {raw_key!r}")
            method = parts[0].upper()
            route_path = parts[1].strip()
            if method not in _ALLOWED_METHODS:
                raise DeliveryError("INPUT_INVALID", f"Unsupported HTTP method in mock_routes: {method!r}")
        else:
            method = "*"
            route_path = key_text

        if (
            not route_path.startswith("/")
            or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in route_path)
            or ".." in unquote(route_path.split("?", 1)[0]).split("/")
        ):
            raise DeliveryError("INPUT_INVALID", f"Invalid mock route path: {route_path!r}")

        if not isinstance(spec, dict):
            raise DeliveryError("INPUT_INVALID", f"Mock route {raw_key!r} must map to a declarative JSON object")
        unknown_keys = sorted(set(spec.keys()) - {"status", "headers", "body"})
        if unknown_keys:
            raise DeliveryError(
                "INPUT_INVALID",
                f"Mock route {raw_key!r} contains unsupported fields: {', '.join(unknown_keys)}",
            )

        status = spec.get("status", 200)
        if type(status) is not int or not (100 <= status <= 599):
            raise DeliveryError("INPUT_INVALID", f"Mock route {raw_key!r} status must be an integer within 100..599")

        raw_headers = spec.get("headers")
        headers: dict[str, str] = {}
        if raw_headers is not None:
            if not isinstance(raw_headers, dict):
                raise DeliveryError("INPUT_INVALID", f"Mock route {raw_key!r} headers must be an object")
            for h_name, h_val in raw_headers.items():
                if (
                    not isinstance(h_name, str)
                    or not h_name.strip()
                    or not isinstance(h_val, str)
                    or any(ch in h_name or ch in h_val for ch in ("\r", "\n", "\0"))
                ):
                    raise DeliveryError("INPUT_INVALID", f"Invalid header in mock route {raw_key!r}")
                headers[h_name.strip()] = h_val

        lower_header_names = {name.lower(): value for name, value in headers.items()}
        content_type = lower_header_names.get("content-type", "application/json; charset=utf-8")
        if "body" not in spec:
            body_bytes = b"" if status in {204, 304} else b"{}"
        else:
            body = spec["body"]
            if isinstance(body, str) and "json" not in content_type.lower():
                body_bytes = body.encode("utf-8")
            else:
                try:
                    body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
                except (TypeError, ValueError) as exc:
                    raise DeliveryError(
                        "INPUT_INVALID",
                        f"Mock route {raw_key!r} body must be JSON-serializable",
                    ) from exc

        normalized[(method, route_path)] = {
            "status": status,
            "headers": headers,
            "content_type": content_type,
            "has_content_type": "content-type" in lower_header_names,
            "has_cache_control": "cache-control" in lower_header_names,
            "body_bytes": body_bytes,
        }
    return normalized


def _normalize_viewports(viewports: str | Sequence[str]) -> list[str]:
    if isinstance(viewports, str):
        raw = viewports
    elif isinstance(viewports, Sequence) and not isinstance(viewports, (bytes, bytearray)):
        if not viewports or not all(isinstance(v, str) and v.strip() and "," not in v for v in viewports):
            raise DeliveryError("INPUT_INVALID", "viewports must contain non-empty <W>x<H> strings")
        raw = ",".join(viewports)
    else:
        raise DeliveryError("INPUT_INVALID", "viewports must be a comma-separated string or sequence of <W>x<H> strings")
    try:
        parsed = ui_probe._parse_viewports(raw)
    except (ValueError, ui_probe._ProbeError) as exc:
        raise DeliveryError("INPUT_INVALID", f"Invalid viewports specification: {exc}") from exc
    return [f"{w}x{h}" for w, h in parsed]


def _sanitize_png(raw: bytes) -> bytes:
    if not raw.startswith(_PNG_MAGIC):
        raise ValueError("Invalid PNG signature")
    pos = len(_PNG_MAGIC)
    chunks = [_PNG_MAGIC]
    saw_data = False
    while pos + 12 <= len(raw):
        size = int.from_bytes(raw[pos:pos + 4], "big")
        chunk_type = raw[pos + 4:pos + 8]
        end = pos + 12 + size
        if end > len(raw) or (zlib.crc32(raw[pos + 4:end - 4]) & 0xFFFFFFFF) != int.from_bytes(raw[end - 4:end], "big"):
            raise ValueError("Invalid PNG chunk length or CRC")
        first = pos == len(_PNG_MAGIC)
        if (first and (chunk_type != b"IHDR" or size != 13)) or (not first and chunk_type == b"IHDR"):
            raise ValueError("Invalid PNG header chunk")
        if chunk_type not in _PNG_TEXT_CHUNKS:
            chunks.append(raw[pos:end])
        if chunk_type == b"IDAT":
            saw_data = True
        if chunk_type == b"IEND" and size == 0 and end == len(raw) and saw_data:
            return b"".join(chunks)
        if chunk_type == b"IEND":
            break
        pos = end
    raise ValueError("Missing or invalid PNG end chunk")


def _read_regular_file_in_dir(base_dir: Path, raw_file: str, *, max_bytes: int) -> bytes:
    if not isinstance(raw_file, str) or not raw_file or "\0" in raw_file:
        raise ValueError("Invalid file path")
    base_resolved = base_dir.resolve(strict=True)
    candidate = Path(raw_file)
    rel = candidate.relative_to(base_resolved) if candidate.is_absolute() else candidate
    if not rel.parts or ".." in rel.parts:
        raise ValueError("File path escapes directory")
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    dir_fd = os.open(base_resolved, dir_flags)
    try:
        for part in rel.parts[:-1]:
            nxt = os.open(part, dir_flags, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = nxt
        fd = os.open(rel.parts[-1], file_flags, dir_fd=dir_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
                raise ValueError("File is not a regular file within size limit")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("File exceeds size limit")
            return data
        finally:
            if fd >= 0:
                os.close(fd)
    finally:
        os.close(dir_fd)


def _write_bytes_atomic_0600(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp_name = f".{path.name}.{secrets.token_hex(8)}.tmp"
    tmp_path = path.parent / tmp_name
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
    finally:
        try:
            if tmp_path.exists() or tmp_path.is_symlink():
                tmp_path.unlink()
        except OSError:
            pass


def _write_json_atomic_0600(path: Path, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    _write_bytes_atomic_0600(path, data)


def _ensure_private_dir(path: Path) -> Path:
    if os.path.lexists(path):
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise DeliveryError("INPUT_INVALID", f"Directory path cannot be a symlink or non-directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path.resolve(strict=True)


def _guess_mime(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in _MIME_BY_SUFFIX:
        return _MIME_BY_SUFFIX[suffix]
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed:
        if guessed.startswith("text/") and "charset=" not in guessed:
            return f"{guessed}; charset=utf-8"
        return guessed
    return "application/octet-stream"


def _resolve_static_http_file(root: Path, entry_dir: Path, raw_url_path: str) -> tuple[int, Path | None]:
    decoded = unquote(raw_url_path)
    if "\0" in decoded or "\\" in decoded:
        return 403, None
    rel_text = decoded.lstrip("/")
    if not rel_text:
        rel_text = "index.html"
    segments = [seg for seg in rel_text.split("/") if seg]
    if any(seg == ".." for seg in segments):
        return 403, None
    if not segments:
        return 404, None

    def _check_base(base: Path) -> tuple[int, Path | None]:
        cur = base
        for seg in segments:
            cur = cur / seg
            if not os.path.lexists(cur):
                return 404, None
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode):
                target = cur.resolve(strict=False)
                if not target.is_relative_to(root):
                    return 403, None
        try:
            resolved = cur.resolve(strict=True)
        except OSError:
            return 404, None
        if not resolved.is_relative_to(root):
            return 403, None
        if resolved.is_dir():
            idx = resolved / "index.html"
            if not os.path.lexists(idx):
                return 404, None
            if os.path.islink(idx) and not idx.resolve(strict=False).is_relative_to(root):
                return 403, None
            try:
                idx_resolved = idx.resolve(strict=True)
            except OSError:
                return 404, None
            if not idx_resolved.is_relative_to(root) or not idx_resolved.is_file():
                return 403, None
            return 200, idx_resolved
        if not resolved.is_file():
            return 403, None
        return 200, resolved

    status, resolved = _check_base(root)
    if status == 404 and entry_dir != root and entry_dir.is_relative_to(root):
        fb_status, fb_resolved = _check_base(entry_dir)
        if fb_status != 404:
            return fb_status, fb_resolved
    return status, resolved


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _make_mock_handler(
    root: Path,
    entry_dir: Path,
    routes: dict[tuple[str, str], dict[str, Any]],
) -> type[BaseHTTPRequestHandler]:
    class _MockPreviewHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _drain_request_body(self) -> None:
            raw_len = self.headers.get("Content-Length")
            if not raw_len:
                return
            try:
                length = int(raw_len)
            except ValueError:
                return
            if length > 0:
                self.rfile.read(min(length, _MAX_REQUEST_BODY_BYTES))

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            *,
            content_type: str = "text/plain; charset=utf-8",
            extra_headers: dict[str, str] | None = None,
            has_content_type: bool = False,
            has_cache_control: bool = False,
            head_only: bool = False,
        ) -> None:
            self.send_response(status)
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            if not has_content_type:
                self.send_header("Content-Type", content_type)
            if not has_cache_control:
                self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)

        def _match_route(self, method: str, raw_path: str, decoded_path: str) -> dict[str, Any] | None:
            for candidate_method in (method, "*"):
                for candidate_path in (decoded_path, raw_path):
                    hit = routes.get((candidate_method, candidate_path))
                    if hit is not None:
                        return hit
            return None

        def _handle(self, method: str) -> None:
            self._drain_request_body()
            parsed = urlsplit(self.path)
            raw_path = parsed.path or "/"
            decoded_path = unquote(raw_path)

            route = self._match_route(method, raw_path, decoded_path)
            if route is None and method == "HEAD":
                route = self._match_route("GET", raw_path, decoded_path)
            if route is not None:
                self._send_bytes(
                    route["status"],
                    route["body_bytes"],
                    content_type=route["content_type"],
                    extra_headers=route["headers"],
                    has_content_type=route["has_content_type"],
                    has_cache_control=route["has_cache_control"],
                    head_only=(method == "HEAD"),
                )
                return

            if method not in {"GET", "HEAD"}:
                self._send_bytes(405, b'{"error":"method_not_allowed"}', content_type="application/json; charset=utf-8")
                return

            status, file_path = _resolve_static_http_file(root, entry_dir, raw_path)
            if status != 200 or file_path is None:
                msg = b"Forbidden" if status == 403 else b"Not Found"
                self._send_bytes(status, msg, head_only=(method == "HEAD"))
                return

            try:
                st = file_path.stat()
                if st.st_size > _MAX_STATIC_BYTES:
                    self._send_bytes(413, b"Payload Too Large", head_only=(method == "HEAD"))
                    return
                body = file_path.read_bytes()
            except OSError:
                self._send_bytes(404, b"Not Found", head_only=(method == "HEAD"))
                return

            self._send_bytes(
                200,
                body,
                content_type=_guess_mime(file_path),
                head_only=(method == "HEAD"),
            )

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_HEAD(self) -> None:  # noqa: N802
            self._handle("HEAD")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._handle("PUT")

        def do_PATCH(self) -> None:  # noqa: N802
            self._handle("PATCH")

        def do_DELETE(self) -> None:  # noqa: N802
            self._handle("DELETE")

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._handle("OPTIONS")

    return _MockPreviewHandler


def run_mock_preview(
    workspace_root: str | os.PathLike[str],
    entry: str,
    *,
    mock_routes: dict[str, Any] | None = None,
    viewports: str | Sequence[str] = _DEFAULT_VIEWPORTS,
    audit: bool = True,
    strict_ergonomics: bool = True,
    eval_js: str | None = None,
    out_dir: str | os.PathLike[str] | None = None,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """Serve `workspace_root` + declarative `mock_routes` on `127.0.0.1:0` and run real `coco-ui-probe`."""
    root = _validate_workspace_root(workspace_root)
    rel_entry, resolved_entry = _resolve_safe_relative_file(root, entry, field_name="entry")
    routes = _normalize_mock_routes(mock_routes)
    vp_labels = _normalize_viewports(viewports)

    if type(audit) is not bool:
        raise DeliveryError("INPUT_INVALID", "audit must be a boolean")
    if type(strict_ergonomics) is not bool:
        raise DeliveryError("INPUT_INVALID", "strict_ergonomics must be a boolean")
    if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or not (1.0 <= timeout_seconds <= 120.0):
        raise DeliveryError("INPUT_INVALID", "timeout_seconds must be within 1..120")
    if eval_js is not None:
        if not isinstance(eval_js, str) or "\0" in eval_js:
            raise DeliveryError("INPUT_INVALID", "eval_js must be a string without NUL characters")
        if eval_js.lstrip().startswith("@"):
            raise DeliveryError("INPUT_INVALID", "eval_js must be inline JavaScript, not a @file path reference")

    if out_dir is None:
        target_out = Path(tempfile.mkdtemp(prefix="coco-mock-preview-"))
        os.chmod(target_out, 0o700)
        target_out = target_out.resolve(strict=True)
    else:
        target_out = _ensure_private_dir(Path(out_dir))

    handler_cls = _make_mock_handler(root, resolved_entry.parent, routes)
    server = _QuietThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    server_thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    server_thread.start()
    try:
        port = server.server_address[1]
        encoded_entry = "/".join(quote(part, safe="") for part in rel_entry.parts)
        target_url = f"http://127.0.0.1:{port}/{encoded_entry}"

        with tempfile.TemporaryDirectory(prefix="coco-mock-preview-raw-") as raw_dir_str:
            raw_dir = Path(raw_dir_str)
            os.chmod(raw_dir, 0o700)

            probe_argv = [
                "--url",
                target_url,
                "--viewports",
                ",".join(vp_labels),
                "--out",
                str(raw_dir),
                "--wait-ms",
                "400",
                "--timeout",
                str(float(timeout_seconds)),
            ]
            if audit:
                probe_argv.append("--audit")
            if strict_ergonomics:
                probe_argv.append("--strict-ergonomics")
            if eval_js is not None:
                probe_argv.extend(["--eval-js", eval_js])

            try:
                _, probe_payload = ui_probe.run_probe(probe_argv)
            except ui_probe._ProbeError as exc:
                if exc.code == "INPUT_INVALID":
                    raise DeliveryError("INPUT_INVALID", exc.message) from exc
                return {
                    "passed": False,
                    "audit_passed": False,
                    "audit_issues": [f"{exc.code}: {exc.message}"],
                    "ergonomics_warnings": [],
                    "console_errors": [],
                    "visual_telemetry": {},
                    "eval_result": None,
                    "screenshots": [],
                    "error": {"code": exc.code, "message": exc.message},
                }

            viewport_entries = probe_payload.get("viewports")
            if not isinstance(viewport_entries, list) or not viewport_entries:
                viewport_entries = [probe_payload]

            console_errors: list[str] = []
            visual_telemetry: dict[str, Any] = {}
            eval_by_vp: dict[str, Any] = {}
            screenshots: list[dict[str, Any]] = []
            screenshot_issues: list[str] = []

            for vp_entry in viewport_entries:
                vp_info = vp_entry.get("viewport") or {}
                vp_label = f"{vp_info.get('width', 'unknown')}x{vp_info.get('height', 'unknown')}"
                for err in vp_entry.get("console_errors") or []:
                    console_errors.append(f"[{vp_label}] console_error: {err}")
                for err in vp_entry.get("page_errors") or []:
                    console_errors.append(f"[{vp_label}] page_error: {err}")

                erg = (vp_entry.get("audit") or {}).get("ergonomics") or {}
                telemetry = erg.get("visual_telemetry")
                if isinstance(telemetry, dict):
                    visual_telemetry[vp_label] = telemetry

                if eval_js is not None:
                    eval_by_vp[vp_label] = vp_entry.get("eval_result")

                raw_shot = vp_entry.get("screenshot_path")
                if raw_shot:
                    try:
                        raw_bytes = _read_regular_file_in_dir(raw_dir, raw_shot, max_bytes=_MAX_SCREENSHOT_BYTES)
                        clean_bytes = _sanitize_png(raw_bytes)
                        sha = hashlib.sha256(clean_bytes).hexdigest()
                        dest = target_out / f"preview-{vp_label}.png"
                        _write_bytes_atomic_0600(dest, clean_bytes)
                        screenshots.append({
                            "viewport": vp_label,
                            "path": str(dest.resolve()),
                            "sha256": sha,
                            "bytes": len(clean_bytes),
                        })
                    except (OSError, ValueError) as exc:
                        screenshot_issues.append(f"[{vp_label}] Screenshot sanitization failed: {exc}")

            if audit:
                audit_issues = list(probe_payload.get("audit_issues") or [])
                ergonomics_warnings = list(probe_payload.get("ergonomics_warnings") or [])
                audit_passed = bool(probe_payload.get("ok")) and bool(probe_payload.get("audit_passed"))
            else:
                audit_issues = []
                ergonomics_warnings = []
                audit_passed = bool(probe_payload.get("ok"))

            if screenshot_issues:
                audit_issues.extend(screenshot_issues)
                audit_passed = False
            if audit_issues:
                audit_passed = False

            if eval_js is None:
                eval_result: Any = None
            elif len(viewport_entries) == 1:
                eval_result = viewport_entries[0].get("eval_result")
            else:
                eval_result = eval_by_vp

            passed = bool(probe_payload.get("ok")) and audit_passed and not console_errors and not audit_issues
            return {
                "passed": passed,
                "audit_passed": audit_passed,
                "audit_issues": audit_issues,
                "ergonomics_warnings": ergonomics_warnings,
                "console_errors": console_errors,
                "visual_telemetry": visual_telemetry,
                "eval_result": eval_result,
                "screenshots": screenshots,
            }
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2.0)


def _error_response(code: str, message: str) -> dict[str, Any]:
    return {
        "passed": False,
        "audit_passed": False,
        "audit_issues": [f"{code}: {message}"],
        "ergonomics_warnings": [],
        "console_errors": [],
        "visual_telemetry": {},
        "eval_result": None,
        "screenshots": [],
        "error": {"code": code, "message": message},
    }


def _load_mock_routes_arg(root: Path, raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        raise DeliveryError("INPUT_INVALID", "--mock-routes must not be empty")
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except ValueError as exc:
            raise DeliveryError("INPUT_INVALID", f"Invalid inline JSON for --mock-routes: {exc}") from exc
        if not isinstance(parsed, dict):
            raise DeliveryError("INPUT_INVALID", "--mock-routes inline JSON must be an object")
        return parsed
    _, resolved = _resolve_safe_relative_file(root, stripped, field_name="mock_routes")
    try:
        content = resolved.read_text(encoding="utf-8")
        parsed = json.loads(content)
    except (OSError, UnicodeError, ValueError) as exc:
        raise DeliveryError("INPUT_INVALID", f"Failed to read --mock-routes JSON file: {exc}") from exc
    if not isinstance(parsed, dict):
        raise DeliveryError("INPUT_INVALID", "--mock-routes file must contain a JSON object")
    return parsed


class PreviewBridge:
    """Host-side Seatbelt-safe filesystem mailbox bridge for `coco-ui-mock-preview`."""

    def __init__(
        self,
        workspace_root: str | os.PathLike[str],
        bridge_dir: str | os.PathLike[str],
        *,
        max_requests: int = 12,
        poll_interval: float = 0.05,
    ) -> None:
        self.workspace_root = _validate_workspace_root(workspace_root)
        if type(max_requests) is not int or max_requests < 1:
            raise DeliveryError("INPUT_INVALID", "max_requests must be a positive integer")
        if type(poll_interval) not in (int, float) or not math.isfinite(poll_interval) or poll_interval <= 0:
            raise DeliveryError("INPUT_INVALID", "poll_interval must be positive")
        self.bridge_dir = Path(bridge_dir)
        self.max_requests = max_requests
        self.poll_interval = float(poll_interval)
        self.requests_dir = self.bridge_dir / "requests"
        self.responses_dir = self.bridge_dir / "responses"
        self.out_dir = self.bridge_dir / "out"
        self._stop_event = Event()
        self._thread: Thread | None = None
        self._handled_count = 0
        self._handled_ids: set[str] = set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.bridge_dir = _ensure_private_dir(self.bridge_dir)
        self.requests_dir = _ensure_private_dir(self.bridge_dir / "requests")
        self.responses_dir = _ensure_private_dir(self.bridge_dir / "responses")
        self.out_dir = _ensure_private_dir(self.bridge_dir / "out")
        self._stop_event.clear()
        self._thread = Thread(target=self._serve_loop, name="coco-preview-bridge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        self._thread = None

    def __enter__(self) -> PreviewBridge:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                entries = sorted(self.requests_dir.iterdir(), key=lambda p: p.name)
            except OSError:
                self._stop_event.wait(self.poll_interval)
                continue

            did_work = False
            for req_path in entries:
                if self._stop_event.is_set():
                    break
                name = req_path.name
                if name.startswith(".") or not name.endswith(".json"):
                    continue
                req_id = name[:-5]
                if not _REQ_ID_RE.fullmatch(req_id):
                    continue
                if req_id in self._handled_ids:
                    continue
                resp_path = self.responses_dir / f"{req_id}.json"
                if resp_path.exists():
                    self._handled_ids.add(req_id)
                    continue
                did_work = True
                self._process_request(req_id, req_path, resp_path)

            if not did_work:
                self._stop_event.wait(self.poll_interval)

    def _process_request(self, req_id: str, req_path: Path, resp_path: Path) -> None:
        self._handled_ids.add(req_id)
        try:
            if self._handled_count >= self.max_requests:
                response = _error_response(
                    "PREVIEW_LIMIT_EXCEEDED",
                    f"Preview request cap ({self.max_requests}) reached for this task",
                )
            else:
                self._handled_count += 1
                response = self._execute_request(req_id, req_path)
        except DeliveryError as exc:
            response = _error_response(exc.code, str(exc))
        except (ValueError, OSError) as exc:
            response = _error_response("INPUT_INVALID", str(exc))
        except Exception as exc:  # noqa: BLE001
            response = _error_response("PREVIEW_FAILED", f"Preview bridge execution failed: {type(exc).__name__}")

        try:
            _write_json_atomic_0600(resp_path, response)
        except OSError:
            pass
        finally:
            try:
                req_path.unlink()
            except OSError:
                pass

    def _execute_request(self, req_id: str, req_path: Path) -> dict[str, Any]:
        raw_bytes = _read_regular_file_in_dir(self.requests_dir, req_path.name, max_bytes=_MAX_BRIDGE_REQ_BYTES)
        try:
            req = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise DeliveryError("INPUT_INVALID", f"Malformed preview request JSON: {exc}") from exc
        if not isinstance(req, dict):
            raise DeliveryError("INPUT_INVALID", "Preview request payload must be a JSON object")

        allowed_fields = {
            "entry",
            "mock_routes",
            "mock_routes_path",
            "viewports",
            "audit",
            "strict_ergonomics",
            "eval_js",
            "timeout_seconds",
        }
        unknown = sorted(set(req.keys()) - allowed_fields)
        if unknown:
            raise DeliveryError("INPUT_INVALID", f"Unsupported preview request fields: {', '.join(unknown)}")

        entry = req.get("entry")
        mock_routes = req.get("mock_routes")
        if mock_routes is None and req.get("mock_routes_path") is not None:
            mock_routes_path = req.get("mock_routes_path")
            if not isinstance(mock_routes_path, str):
                raise DeliveryError("INPUT_INVALID", "mock_routes_path must be a relative string path")
            mock_routes = _load_mock_routes_arg(self.workspace_root, mock_routes_path)

        viewports = req.get("viewports", _DEFAULT_VIEWPORTS)
        audit = req.get("audit", True)
        strict_ergonomics = req.get("strict_ergonomics", True)
        eval_js = req.get("eval_js")
        raw_timeout = req.get("timeout_seconds", 30.0)
        if type(raw_timeout) not in (int, float) or not math.isfinite(raw_timeout):
            raise DeliveryError("INPUT_INVALID", "timeout_seconds must be a finite number")
        timeout_seconds = max(1.0, min(60.0, float(raw_timeout)))

        req_out_dir = _ensure_private_dir(self.out_dir / req_id)
        return run_mock_preview(
            self.workspace_root,
            entry,
            mock_routes=mock_routes,
            viewports=viewports,
            audit=audit,
            strict_ergonomics=strict_ergonomics,
            eval_js=eval_js,
            out_dir=req_out_dir,
            timeout_seconds=timeout_seconds,
        )


def _submit_via_bridge(
    bridge_dir: Path,
    *,
    entry: str,
    mock_routes: dict[str, Any] | None,
    viewports: list[str],
    audit: bool,
    strict_ergonomics: bool,
    eval_js: str | None,
    timeout_seconds: float,
) -> dict[str, Any]:
    requests_dir = bridge_dir / "requests"
    responses_dir = bridge_dir / "responses"
    if not requests_dir.is_dir() or not responses_dir.is_dir():
        raise DeliveryError("BRIDGE_UNAVAILABLE", f"Preview bridge directory is not ready: {bridge_dir}")

    req_id = f"req-{uuid.uuid4().hex[:16]}"
    req_payload: dict[str, Any] = {
        "entry": entry,
        "mock_routes": mock_routes,
        "viewports": viewports,
        "audit": audit,
        "strict_ergonomics": strict_ergonomics,
        "eval_js": eval_js,
        "timeout_seconds": timeout_seconds,
    }
    _write_json_atomic_0600(requests_dir / f"{req_id}.json", req_payload)

    resp_path = responses_dir / f"{req_id}.json"
    deadline = time.monotonic() + max(timeout_seconds + 15.0, 20.0)
    while time.monotonic() < deadline:
        if resp_path.is_file():
            try:
                raw = resp_path.read_text(encoding="utf-8")
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except (OSError, ValueError):
                pass
        time.sleep(0.05)
    raise DeliveryError("BRIDGE_TIMEOUT", f"Timed out waiting for preview bridge response ({req_id})")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="coco-ui-mock-preview",
        description="Managed real-browser mock-data UI self-test helper for CoCo.",
    )
    parser.add_argument("--entry", required=True, help="Relative POSIX path to HTML entry inside --root")
    parser.add_argument("--root", default=".", help="Workspace root directory (default: current directory)")
    parser.add_argument(
        "--mock-routes",
        default=None,
        help="Path to JSON mock routes file inside --root, or inline JSON object string",
    )
    parser.add_argument(
        "--viewports",
        default=",".join(_DEFAULT_VIEWPORTS),
        help="Comma-separated <W>x<H> viewports (default: 1440x900,390x844)",
    )
    parser.add_argument(
        "--audit",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run DOM & ergonomics audit (default: enabled)",
    )
    parser.add_argument(
        "--strict-ergonomics",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Promote core HCI ergonomics warnings into blocking audit issues (default: enabled)",
    )
    parser.add_argument("--eval-js", default=None, help="Optional inline JavaScript expression to evaluate after render")
    parser.add_argument("--out-dir", default=None, help="Optional directory to write sanitized PNG screenshots")
    parser.add_argument("--timeout", type=float, default=30.0, help="Probe timeout in seconds (default: 30.0)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0

    try:
        viewports = _normalize_viewports(args.viewports)
        bridge_env = os.environ.get("COCO_PREVIEW_BRIDGE_DIR", "").strip()
        if bridge_env:
            root = _validate_workspace_root(args.root)
            mock_routes = _load_mock_routes_arg(root, args.mock_routes)
            result = _submit_via_bridge(
                Path(bridge_env),
                entry=args.entry,
                mock_routes=mock_routes,
                viewports=viewports,
                audit=bool(args.audit),
                strict_ergonomics=bool(args.strict_ergonomics),
                eval_js=args.eval_js,
                timeout_seconds=float(args.timeout),
            )
        else:
            root = _validate_workspace_root(args.root)
            mock_routes = _load_mock_routes_arg(root, args.mock_routes)
            result = run_mock_preview(
                root,
                args.entry,
                mock_routes=mock_routes,
                viewports=viewports,
                audit=bool(args.audit),
                strict_ergonomics=bool(args.strict_ergonomics),
                eval_js=args.eval_js,
                out_dir=args.out_dir,
                timeout_seconds=float(args.timeout),
            )
    except DeliveryError as exc:
        sys.stdout.write(json.dumps(_error_response(exc.code, str(exc)), ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 2
    except ValueError as exc:
        sys.stdout.write(json.dumps(_error_response("INPUT_INVALID", str(exc)), ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 2

    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    if result.get("passed") is True:
        return 0
    err = result.get("error")
    if isinstance(err, dict) and err.get("code") == "INPUT_INVALID":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
