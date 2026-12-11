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
from collections.abc import Callable, Sequence
import errno
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import math
import mimetypes
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import socket
import socketserver
import stat
import sys
import tempfile
from threading import Event, Lock, Thread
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
_MAX_BRIDGE_RESP_BYTES = 4 * 1024 * 1024
_MAX_MOCK_ROUTES_BYTES = 1 * 1024 * 1024
_MAX_REQ_BODY_BYTES = 1 * 1024 * 1024
_MAX_MOCK_ROUTES = 256
_HTTP_SOCKET_TIMEOUT_SECONDS = 5.0
_DEFAULT_VIEWPORTS = ("1440x900", "390x844")
_ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_DIR_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_FILE_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)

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


class _FileReadError(ValueError):
    """Base error raised by safe descriptor-based regular-file reads."""


class _FileTooLargeError(_FileReadError):
    """Raised when a file exceeds its configured byte limit."""


class _NotRegularFileError(_FileReadError):
    """Raised when a path refers to a FIFO, socket, device, or other non-regular file."""


class _IsDirectoryError(_FileReadError):
    """Raised when a target path resolves to a directory."""


def _validate_single_entry_name(name: str, *, field_name: str = "filename") -> str:
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or "\0" in name
    ):
        raise ValueError(f"Invalid {field_name}: {name!r}")
    return name


def _open_subdir_nofollow(parent_fd: int, name: str) -> int:
    _validate_single_entry_name(name, field_name="directory name")
    fd = os.open(name, _DIR_OPEN_FLAGS, dir_fd=parent_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise OSError(errno.ENOTDIR, f"Not a directory: {name}")
        return fd
    except Exception:
        os.close(fd)
        raise


def _mkdir_0700_dirfd(parent_fd: int, name: str) -> int:
    _validate_single_entry_name(name, field_name="directory name")
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    fd = _open_subdir_nofollow(parent_fd, name)
    try:
        st = os.fstat(fd)
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            raise OSError(errno.EPERM, f"Directory not owned by current user: {name}")
        os.fchmod(fd, 0o700)
        return fd
    except Exception:
        os.close(fd)
        raise


def _dirfd_identity(fd: int) -> tuple[int, int]:
    st = os.fstat(fd)
    return (st.st_dev, st.st_ino)


def _verify_subdir_identity(parent_fd: int, name: str, expected_fd: int) -> bool:
    cur_fd = -1
    try:
        cur_fd = _open_subdir_nofollow(parent_fd, name)
        return _dirfd_identity(cur_fd) == _dirfd_identity(expected_fd)
    except (OSError, ValueError):
        return False
    finally:
        if cur_fd >= 0:
            try:
                os.close(cur_fd)
            except OSError:
                pass


def _write_bytes_atomic_0600_dirfd(dir_fd: int, filename: str, data: bytes) -> None:
    _validate_single_entry_name(filename, field_name="filename")
    tmp_name = f".{filename}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp_name, _FILE_CREATE_FLAGS, 0o600, dir_fd=dir_fd)
    replaced = False
    try:
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, filename, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        replaced = True
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if not replaced:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass


def _write_json_atomic_0600_dirfd(dir_fd: int, filename: str, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    _write_bytes_atomic_0600_dirfd(dir_fd, filename, data)


def _ensure_private_dir_fd(path: Path) -> tuple[Path, int]:
    if os.path.lexists(path):
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise DeliveryError("INPUT_INVALID", f"Directory path cannot be a symlink or non-directory: {path}")
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, _DIR_OPEN_FLAGS)
    except OSError as exc:
        raise DeliveryError("INPUT_INVALID", f"Failed to open private directory {path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise DeliveryError("INPUT_INVALID", f"Path is not a directory: {path}")
        if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
            raise DeliveryError("INPUT_INVALID", f"Directory is not owned by current user: {path}")
        os.fchmod(fd, 0o700)
        resolved = path.resolve(strict=True)
        return resolved, fd
    except Exception:
        os.close(fd)
        raise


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
    for part in rel.parts:
        if part in {"", ".", ".."}:
            raise DeliveryError("INPUT_INVALID", f"{field_name} contains an invalid path segment")
    return rel


def _validate_regular_file_in_dirfd(base_fd: int, rel_parts: Sequence[str], *, field_name: str) -> None:
    if not rel_parts:
        raise DeliveryError("INPUT_INVALID", f"{field_name} must be a non-empty relative path")
    cur_fd = base_fd
    owned_fd: int | None = None
    try:
        for part in rel_parts[:-1]:
            _validate_single_entry_name(part, field_name=field_name)
            nxt = os.open(part, _DIR_OPEN_FLAGS, dir_fd=cur_fd)
            if owned_fd is not None:
                os.close(owned_fd)
            owned_fd = nxt
            cur_fd = nxt
        leaf = _validate_single_entry_name(rel_parts[-1], field_name=field_name)
        fd = os.open(leaf, _FILE_READ_FLAGS, dir_fd=cur_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise DeliveryError("INPUT_INVALID", f"{field_name} must point to a regular file inside workspace_root")
        finally:
            os.close(fd)
    except DeliveryError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise DeliveryError("INPUT_INVALID", f"{field_name} symlink is forbidden inside workspace_root") from exc
        if exc.errno == errno.ENOENT:
            raise DeliveryError("INPUT_INVALID", f"{field_name} does not exist inside workspace_root") from exc
        raise DeliveryError("INPUT_INVALID", f"{field_name} cannot be opened safely inside workspace_root: {exc}") from exc
    except ValueError as exc:
        raise DeliveryError("INPUT_INVALID", str(exc)) from exc
    finally:
        if owned_fd is not None:
            os.close(owned_fd)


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


def _bridge_client_timeout_seconds(timeout_seconds: float, viewport_count: int) -> float:
    vp_count = max(1, int(viewport_count))
    return max(float(timeout_seconds) * vp_count + 20.0, float(timeout_seconds) + 30.0)


def _preview_overall_budget_seconds(timeout_seconds: float, viewport_count: int) -> float:
    vp_count = max(1, int(viewport_count))
    return float(timeout_seconds) * vp_count + 10.0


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


def _read_regular_file_in_dirfd(base_fd: int, rel_parts: Sequence[str], *, max_bytes: int) -> bytes:
    if not rel_parts:
        raise ValueError("Invalid file path")
    cur_fd = base_fd
    owned_fd: int | None = None
    try:
        for part in rel_parts[:-1]:
            _validate_single_entry_name(part, field_name="directory segment")
            nxt = os.open(part, _DIR_OPEN_FLAGS, dir_fd=cur_fd)
            if owned_fd is not None:
                os.close(owned_fd)
            owned_fd = nxt
            cur_fd = nxt
        leaf = _validate_single_entry_name(rel_parts[-1], field_name="file name")
        fd = os.open(leaf, _FILE_READ_FLAGS, dir_fd=cur_fd)
        try:
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode):
                raise _IsDirectoryError("Path is a directory")
            if not stat.S_ISREG(st.st_mode):
                raise _NotRegularFileError("File is not a regular file")
            if st.st_size > max_bytes:
                raise _FileTooLargeError("File exceeds size limit")
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise _FileTooLargeError("File exceeds size limit")
            return data
        finally:
            if fd >= 0:
                os.close(fd)
    finally:
        if owned_fd is not None:
            os.close(owned_fd)


def _read_regular_file_in_dir(base_dir: Path, raw_file: str, *, max_bytes: int) -> bytes:
    if not isinstance(raw_file, str) or not raw_file or "\0" in raw_file or "\\" in raw_file:
        raise ValueError("Invalid file path")
    base_resolved = base_dir.resolve(strict=True)
    candidate = Path(raw_file)
    rel = candidate.relative_to(base_resolved) if candidate.is_absolute() else candidate
    if not rel.parts or ".." in rel.parts:
        raise ValueError("File path escapes directory")
    dir_fd = os.open(base_resolved, _DIR_OPEN_FLAGS)
    try:
        return _read_regular_file_in_dirfd(dir_fd, rel.parts, max_bytes=max_bytes)
    finally:
        os.close(dir_fd)


def _write_bytes_atomic_0600(path: Path, data: bytes) -> None:
    _, parent_fd = _ensure_private_dir_fd(path.parent)
    try:
        _write_bytes_atomic_0600_dirfd(parent_fd, path.name, data)
    finally:
        os.close(parent_fd)


def _write_json_atomic_0600(path: Path, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    _write_bytes_atomic_0600(path, data)


def _guess_mime(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in _MIME_BY_SUFFIX:
        return _MIME_BY_SUFFIX[suffix]
    guessed, _ = mimetypes.guess_type(filename)
    if guessed:
        if guessed.startswith("text/") and "charset=" not in guessed:
            return f"{guessed}; charset=utf-8"
        return guessed
    return "application/octet-stream"


def _read_static_http_file(
    root_fd: int,
    entry_dir_parts: tuple[str, ...],
    raw_url_path: str,
) -> tuple[int, str | None, bytes | None]:
    decoded = unquote(raw_url_path)
    if "\0" in decoded or "\\" in decoded:
        return 403, None, None
    rel_text = decoded.lstrip("/")
    raw_segments = [seg for seg in rel_text.split("/") if seg]
    if any(seg == ".." for seg in raw_segments):
        return 403, None, None
    segments = [seg for seg in raw_segments if seg != "."]
    if not segments:
        segments = ["index.html"]

    def _try_parts(parts: Sequence[str]) -> tuple[int, str | None, bytes | None]:
        try:
            body = _read_regular_file_in_dirfd(root_fd, parts, max_bytes=_MAX_STATIC_BYTES)
            return 200, parts[-1], body
        except _IsDirectoryError:
            try:
                idx_body = _read_regular_file_in_dirfd(
                    root_fd,
                    [*parts, "index.html"],
                    max_bytes=_MAX_STATIC_BYTES,
                )
                return 200, "index.html", idx_body
            except _FileTooLargeError:
                return 413, None, None
            except (_IsDirectoryError, _NotRegularFileError):
                return 403, None, None
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    return 404, None, None
                return 403, None, None
            except ValueError:
                return 403, None, None
        except _FileTooLargeError:
            return 413, None, None
        except _NotRegularFileError:
            return 403, None, None
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                return 404, None, None
            return 403, None, None
        except ValueError:
            return 403, None, None

    status, filename, body = _try_parts(segments)
    if status == 404 and entry_dir_parts:
        fb_status, fb_name, fb_body = _try_parts([*entry_dir_parts, *segments])
        if fb_status != 404:
            return fb_status, fb_name, fb_body
    return status, filename, body


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address: Any, RequestHandlerClass: Any) -> None:
        self._active_sockets_lock = Lock()
        self._active_sockets: set[Any] = set()
        super().__init__(server_address, RequestHandlerClass)

    def server_bind(self) -> None:
        # Skip `socket.getfqdn()` reverse-DNS lookup in `HTTPServer.server_bind`, which can
        # stall 15-30s on headless macOS runners without an FQDN configured.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        with self._active_sockets_lock:
            self._active_sockets.add(request)
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._active_sockets_lock:
                self._active_sockets.discard(request)

    def close_active_connections(self) -> None:
        with self._active_sockets_lock:
            sockets = list(self._active_sockets)
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def shutdown(self) -> None:
        self.close_active_connections()
        super().shutdown()
        self.close_active_connections()


def _make_mock_handler(
    root_fd: int,
    entry_dir_parts: tuple[str, ...],
    routes: dict[tuple[str, str], dict[str, Any]],
) -> type[BaseHTTPRequestHandler]:
    class _MockPreviewHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = _HTTP_SOCKET_TIMEOUT_SECONDS

        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(_HTTP_SOCKET_TIMEOUT_SECONDS)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _drain_chunked_body(self) -> int | None:
            total = 0
            req_deadline = time.monotonic() + _HTTP_SOCKET_TIMEOUT_SECONDS
            buf = bytearray()

            def _read_more(limit: int) -> bytes | int:
                rem = req_deadline - time.monotonic()
                if rem <= 0:
                    return 408
                try:
                    self.connection.settimeout(rem)
                    chunk = self.rfile.read1(limit) if hasattr(self.rfile, "read1") else self.rfile.read(limit)
                except (TimeoutError, OSError):
                    return 408
                if time.monotonic() > req_deadline and not chunk:
                    return 408
                return chunk

            def _readline_bounded(max_len: int) -> bytes | int:
                while True:
                    nl = buf.find(b"\n")
                    if nl != -1 and nl < max_len:
                        out = bytes(buf[: nl + 1])
                        del buf[: nl + 1]
                        return out
                    if len(buf) >= max_len:
                        return 400
                    more = _read_more(max_len - len(buf))
                    if isinstance(more, int):
                        return more
                    if not more:
                        return 400
                    buf.extend(more)
                    if time.monotonic() > req_deadline and b"\n" not in buf[:max_len]:
                        return 408

            def _read_exact_bounded(count: int) -> bytes | int:
                out = bytearray()
                if buf:
                    take = min(len(buf), count)
                    out.extend(buf[:take])
                    del buf[:take]
                while len(out) < count:
                    more = _read_more(min(count - len(out), 65536))
                    if isinstance(more, int):
                        return more
                    if not more:
                        return 400
                    out.extend(more)
                    if len(out) < count and time.monotonic() > req_deadline:
                        return 408
                return bytes(out)

            while True:
                size_line = _readline_bounded(256)
                if isinstance(size_line, int):
                    return size_line
                total += len(size_line)
                if total > _MAX_REQ_BODY_BYTES:
                    return 413
                raw_hex = size_line.split(b";", 1)[0].strip()
                try:
                    chunk_size = int(raw_hex, 16)
                except ValueError:
                    return 400
                if chunk_size < 0:
                    return 400
                if chunk_size == 0:
                    while True:
                        trailer = _readline_bounded(256)
                        if isinstance(trailer, int):
                            return trailer
                        total += len(trailer)
                        if total > _MAX_REQ_BODY_BYTES:
                            return 413
                        if trailer in (b"\r\n", b"\n"):
                            return None
                if total + chunk_size > _MAX_REQ_BODY_BYTES:
                    return 413
                data = _read_exact_bounded(chunk_size)
                if isinstance(data, int):
                    return data
                total += len(data)
                crlf = _read_exact_bounded(2)
                if isinstance(crlf, int):
                    return crlf
                if crlf != b"\r\n":
                    return 400
                total += len(crlf)
                if total > _MAX_REQ_BODY_BYTES:
                    return 413

        def _drain_request_body(self) -> int | None:
            transfer_enc = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in transfer_enc:
                return self._drain_chunked_body()
            raw_len = self.headers.get("Content-Length")
            if not raw_len:
                return None
            try:
                length = int(raw_len.strip())
            except ValueError:
                return 400
            if length < 0:
                return 400
            if length > _MAX_REQ_BODY_BYTES:
                return 413
            remaining = length
            req_deadline = time.monotonic() + _HTTP_SOCKET_TIMEOUT_SECONDS
            while remaining > 0:
                rem = req_deadline - time.monotonic()
                if rem <= 0:
                    return 408
                try:
                    self.connection.settimeout(rem)
                    chunk = (
                        self.rfile.read1(min(remaining, 65536))
                        if hasattr(self.rfile, "read1")
                        else self.rfile.read(min(remaining, 65536))
                    )
                except (TimeoutError, OSError):
                    return 408
                if not chunk:
                    return 400
                remaining -= len(chunk)
                if remaining > 0 and time.monotonic() > req_deadline:
                    return 408
            return None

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
            self.close_connection = True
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
            drain_err = self._drain_request_body()
            if drain_err is not None:
                msg = {
                    400: b"Bad Request",
                    408: b"Request Timeout",
                    413: b"Payload Too Large",
                }.get(drain_err, b"Bad Request")
                self._send_bytes(drain_err, msg, head_only=(method == "HEAD"))
                return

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

            status, filename, body = _read_static_http_file(root_fd, entry_dir_parts, raw_path)
            if status != 200 or filename is None or body is None:
                msg = {
                    403: b"Forbidden",
                    404: b"Not Found",
                    413: b"Payload Too Large",
                }.get(status, b"Not Found")
                self._send_bytes(status, msg, head_only=(method == "HEAD"))
                return

            self._send_bytes(
                200,
                body,
                content_type=_guess_mime(filename),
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


def _invoke_ui_probe(
    probe_argv: list[str],
    *,
    cancel_event: Event | None,
    deadline: float | None,
) -> tuple[int, dict[str, Any]]:
    try:
        params = inspect.signature(ui_probe.run_probe).parameters
    except (TypeError, ValueError):
        params = {}
    kwargs: dict[str, Any] = {}
    if "cancel_event" in params and cancel_event is not None:
        kwargs["cancel_event"] = cancel_event
    if "deadline" in params and deadline is not None:
        kwargs["deadline"] = deadline
    return ui_probe.run_probe(probe_argv, **kwargs)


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
    out_dir_fd: int | None = None,
    workspace_root_fd: int | None = None,
    cancel_event: Event | None = None,
    overall_deadline: float | None = None,
    verify_out_dir: Callable[[], bool] | None = None,
    on_server_shutdown_hook: Callable[[Callable[[], None] | None], None] | None = None,
) -> dict[str, Any]:
    """Serve `workspace_root` + declarative `mock_routes` on `127.0.0.1:0` and run real `coco-ui-probe`."""
    root = _validate_workspace_root(workspace_root)
    rel_entry = _parse_relative_posix_path(entry, field_name="entry")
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

    owned_root_fd = workspace_root_fd is None
    if workspace_root_fd is None:
        try:
            root_fd = os.open(root, _DIR_OPEN_FLAGS)
        except OSError as exc:
            raise DeliveryError("INPUT_INVALID", f"Failed to open workspace_root securely: {exc}") from exc
    else:
        root_fd = workspace_root_fd

    owned_out_fd = out_dir_fd is None
    target_out_fd: int | None = out_dir_fd
    try:
        _validate_regular_file_in_dirfd(root_fd, rel_entry.parts, field_name="entry")

        if target_out_fd is None:
            if out_dir is None:
                raw_out = Path(tempfile.mkdtemp(prefix="coco-mock-preview-"))
                os.chmod(raw_out, 0o700)
                target_out, target_out_fd = _ensure_private_dir_fd(raw_out)
            else:
                target_out, target_out_fd = _ensure_private_dir_fd(Path(out_dir))
        else:
            if out_dir is None:
                raise DeliveryError("INPUT_INVALID", "out_dir path is required when out_dir_fd is supplied")
            target_out = Path(out_dir)

        effective_deadline = overall_deadline
        if effective_deadline is None:
            effective_deadline = time.monotonic() + _preview_overall_budget_seconds(timeout_seconds, len(vp_labels))

        if cancel_event is not None and cancel_event.is_set():
            return _error_response("PROBE_CANCELLED", "Mock preview cancelled before start")
        if time.monotonic() >= effective_deadline:
            return _error_response("PROBE_TIMEOUT", "Mock preview overall deadline exceeded before start")

        entry_dir_parts = rel_entry.parts[:-1]
        handler_cls = _make_mock_handler(root_fd, entry_dir_parts, routes)
        server = _QuietThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        server_shutdown_lock = Lock()
        server_closed = False

        def _shutdown_server_once() -> None:
            nonlocal server_closed
            with server_shutdown_lock:
                if server_closed:
                    return
                server_closed = True
                try:
                    server.shutdown()
                except OSError:
                    pass
                try:
                    server.server_close()
                except OSError:
                    pass

        server_thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        server_thread.start()
        if on_server_shutdown_hook is not None:
            on_server_shutdown_hook(_shutdown_server_once)
        try:
            port = server.server_address[1]
            encoded_entry = "/".join(quote(part, safe="") for part in rel_entry.parts)
            allowed_origin = f"http://127.0.0.1:{port}"
            target_url = f"{allowed_origin}/{encoded_entry}"

            with tempfile.TemporaryDirectory(prefix="coco-mock-preview-raw-") as raw_dir_str:
                raw_dir = Path(raw_dir_str)
                os.chmod(raw_dir, 0o700)

                probe_argv = [
                    "--url",
                    target_url,
                    "--allowed-origin",
                    allowed_origin,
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
                    _, probe_payload = _invoke_ui_probe(
                        probe_argv,
                        cancel_event=cancel_event,
                        deadline=effective_deadline,
                    )
                except ui_probe._ProbeError as exc:
                    if exc.code == "INPUT_INVALID":
                        raise DeliveryError("INPUT_INVALID", exc.message) from exc
                    return _error_response(exc.code, exc.message)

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
                        if cancel_event is not None and cancel_event.is_set():
                            return _error_response("PROBE_CANCELLED", "Mock preview cancelled")
                        if verify_out_dir is not None and not verify_out_dir():
                            return _error_response(
                                "BRIDGE_TAMPERED",
                                "Preview bridge output directory was replaced or tampered with",
                            )
                        try:
                            raw_bytes = _read_regular_file_in_dir(raw_dir, raw_shot, max_bytes=_MAX_SCREENSHOT_BYTES)
                            clean_bytes = _sanitize_png(raw_bytes)
                            sha = hashlib.sha256(clean_bytes).hexdigest()
                            shot_filename = f"preview-{vp_label}.png"
                            assert target_out_fd is not None
                            _write_bytes_atomic_0600_dirfd(target_out_fd, shot_filename, clean_bytes)
                            dest = target_out / shot_filename
                            screenshots.append({
                                "viewport": vp_label,
                                "path": str(dest),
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
            if on_server_shutdown_hook is not None:
                on_server_shutdown_hook(None)
            _shutdown_server_once()
            server_thread.join(timeout=2.0)
    finally:
        if owned_out_fd and target_out_fd is not None:
            try:
                os.close(target_out_fd)
            except OSError:
                pass
        if owned_root_fd:
            try:
                os.close(root_fd)
            except OSError:
                pass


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


def _load_mock_routes_arg(
    root: Path,
    raw: str | None,
    *,
    root_fd: int | None = None,
) -> dict[str, Any] | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        raise DeliveryError("INPUT_INVALID", "--mock-routes must not be empty")
    if stripped.startswith("{"):
        if len(stripped.encode("utf-8")) > _MAX_MOCK_ROUTES_BYTES:
            raise DeliveryError("INPUT_INVALID", "--mock-routes inline JSON exceeds maximum allowed size")
        try:
            parsed = json.loads(stripped)
        except ValueError as exc:
            raise DeliveryError("INPUT_INVALID", f"Invalid inline JSON for --mock-routes: {exc}") from exc
        if not isinstance(parsed, dict):
            raise DeliveryError("INPUT_INVALID", "--mock-routes inline JSON must be an object")
        return parsed
    rel = _parse_relative_posix_path(stripped, field_name="mock_routes")
    try:
        if root_fd is not None:
            raw_bytes = _read_regular_file_in_dirfd(root_fd, rel.parts, max_bytes=_MAX_MOCK_ROUTES_BYTES)
        else:
            raw_bytes = _read_regular_file_in_dir(root, rel.as_posix(), max_bytes=_MAX_MOCK_ROUTES_BYTES)
        parsed = json.loads(raw_bytes.decode("utf-8"))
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
        self._lock = Lock()
        self._active_server_shutdown: Callable[[], None] | None = None
        self._thread: Thread | None = None
        self._handled_count = 0
        self._handled_ids: set[str] = set()
        self._workspace_fd: int | None = None
        self._bridge_fd: int | None = None
        self._requests_fd: int | None = None
        self._responses_fd: int | None = None
        self._out_fd: int | None = None

    def _close_pinned_fds(self) -> None:
        for attr in ("_out_fd", "_responses_fd", "_requests_fd", "_bridge_fd", "_workspace_fd"):
            fd = getattr(self, attr)
            if fd is not None:
                setattr(self, attr, None)
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _set_active_server_shutdown(self, hook: Callable[[], None] | None) -> None:
        with self._lock:
            self._active_server_shutdown = hook

    def _verify_responses_dir_intact(self) -> bool:
        if self._bridge_fd is None or self._responses_fd is None:
            return False
        return _verify_subdir_identity(self._bridge_fd, "responses", self._responses_fd)

    def _verify_out_dir_intact(self) -> bool:
        if self._bridge_fd is None or self._out_fd is None:
            return False
        return _verify_subdir_identity(self._bridge_fd, "out", self._out_fd)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._close_pinned_fds()
        try:
            self._workspace_fd = os.open(self.workspace_root, _DIR_OPEN_FLAGS)
            self.bridge_dir, self._bridge_fd = _ensure_private_dir_fd(self.bridge_dir)
            self._requests_fd = _mkdir_0700_dirfd(self._bridge_fd, "requests")
            self._responses_fd = _mkdir_0700_dirfd(self._bridge_fd, "responses")
            self._out_fd = _mkdir_0700_dirfd(self._bridge_fd, "out")
            self.requests_dir = self.bridge_dir / "requests"
            self.responses_dir = self.bridge_dir / "responses"
            self.out_dir = self.bridge_dir / "out"
        except DeliveryError:
            self._close_pinned_fds()
            raise
        except OSError as exc:
            self._close_pinned_fds()
            raise DeliveryError("INPUT_INVALID", f"Failed to initialize preview bridge directories: {exc}") from exc

        self._stop_event.clear()
        self._thread = Thread(target=self._serve_loop, name="coco-preview-bridge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            shutdown_hook = self._active_server_shutdown
        if shutdown_hook is not None:
            try:
                shutdown_hook()
            except OSError:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=15.0)
        if thread is None or not thread.is_alive():
            self._thread = None
            self._close_pinned_fds()

    def __enter__(self) -> PreviewBridge:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _response_entry_exists(self, resp_name: str) -> bool:
        assert self._responses_fd is not None
        try:
            os.lstat(resp_name, dir_fd=self._responses_fd)
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return True

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            requests_fd = self._requests_fd
            if requests_fd is None:
                break
            try:
                names = sorted(os.listdir(requests_fd))
            except OSError:
                self._stop_event.wait(self.poll_interval)
                continue

            did_work = False
            for name in names:
                if self._stop_event.is_set():
                    break
                if name.startswith(".") or not name.endswith(".json"):
                    continue
                req_id = name[:-5]
                if not _REQ_ID_RE.fullmatch(req_id):
                    continue
                if req_id in self._handled_ids:
                    continue
                resp_name = f"{req_id}.json"
                if self._response_entry_exists(resp_name):
                    self._handled_ids.add(req_id)
                    continue
                did_work = True
                self._process_request(req_id, name, resp_name)

            if not did_work:
                self._stop_event.wait(self.poll_interval)

    def _process_request(self, req_id: str, req_name: str, resp_name: str) -> None:
        self._handled_ids.add(req_id)
        responses_fd = self._responses_fd
        requests_fd = self._requests_fd
        response: dict[str, Any] | None = None
        try:
            try:
                if not self._verify_responses_dir_intact():
                    return
                if self._handled_count >= self.max_requests:
                    response = _error_response(
                        "PREVIEW_LIMIT_EXCEEDED",
                        f"Preview request cap ({self.max_requests}) reached for this task",
                    )
                elif not self._verify_out_dir_intact():
                    response = _error_response(
                        "BRIDGE_TAMPERED",
                        "Preview bridge output directory was replaced or tampered with",
                    )
                else:
                    self._handled_count += 1
                    response = self._execute_request(req_id, req_name)
            except DeliveryError as exc:
                response = _error_response(exc.code, str(exc))
            except (ValueError, OSError) as exc:
                response = _error_response("INPUT_INVALID", str(exc))
            except Exception as exc:  # noqa: BLE001
                response = _error_response("PREVIEW_FAILED", f"Preview bridge execution failed: {type(exc).__name__}")

            if (
                response is not None
                and not self._stop_event.is_set()
                and responses_fd is not None
                and self._verify_responses_dir_intact()
            ):
                try:
                    _write_json_atomic_0600_dirfd(responses_fd, resp_name, response)
                except OSError:
                    pass
        finally:
            if requests_fd is not None:
                try:
                    os.unlink(req_name, dir_fd=requests_fd)
                except OSError:
                    pass

    def _execute_request(self, req_id: str, req_name: str) -> dict[str, Any]:
        assert self._requests_fd is not None
        assert self._out_fd is not None
        assert self._workspace_fd is not None

        raw_bytes = _read_regular_file_in_dirfd(self._requests_fd, (req_name,), max_bytes=_MAX_BRIDGE_REQ_BYTES)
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
            mock_routes = _load_mock_routes_arg(
                self.workspace_root,
                mock_routes_path,
                root_fd=self._workspace_fd,
            )

        viewports = req.get("viewports", _DEFAULT_VIEWPORTS)
        vp_labels = _normalize_viewports(viewports)
        audit = req.get("audit", True)
        strict_ergonomics = req.get("strict_ergonomics", True)
        eval_js = req.get("eval_js")
        raw_timeout = req.get("timeout_seconds", 30.0)
        if type(raw_timeout) not in (int, float) or not math.isfinite(raw_timeout):
            raise DeliveryError("INPUT_INVALID", "timeout_seconds must be a finite number")
        timeout_seconds = max(1.0, min(60.0, float(raw_timeout)))
        overall_deadline = time.monotonic() + _preview_overall_budget_seconds(timeout_seconds, len(vp_labels))

        if not self._verify_out_dir_intact():
            raise DeliveryError("BRIDGE_TAMPERED", "Preview bridge output directory was replaced or tampered with")
        try:
            req_out_fd = _mkdir_0700_dirfd(self._out_fd, req_id)
        except OSError as exc:
            raise DeliveryError("BRIDGE_TAMPERED", f"Failed to create isolated preview output directory: {exc}") from exc

        try:
            return run_mock_preview(
                self.workspace_root,
                entry,
                mock_routes=mock_routes,
                viewports=vp_labels,
                audit=audit,
                strict_ergonomics=strict_ergonomics,
                eval_js=eval_js,
                out_dir=self.out_dir / req_id,
                timeout_seconds=timeout_seconds,
                out_dir_fd=req_out_fd,
                workspace_root_fd=self._workspace_fd,
                cancel_event=self._stop_event,
                overall_deadline=overall_deadline,
                verify_out_dir=self._verify_out_dir_intact,
                on_server_shutdown_hook=self._set_active_server_shutdown,
            )
        finally:
            try:
                os.close(req_out_fd)
            except OSError:
                pass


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
    if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or not (1.0 <= timeout_seconds <= 120.0):
        raise DeliveryError("INPUT_INVALID", "timeout_seconds must be within 1..120")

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

    resp_name = f"{req_id}.json"
    resp_path = responses_dir / resp_name
    deadline = time.monotonic() + _bridge_client_timeout_seconds(timeout_seconds, len(viewports))
    while time.monotonic() < deadline:
        if resp_path.is_file():
            try:
                raw_bytes = _read_regular_file_in_dir(responses_dir, resp_name, max_bytes=_MAX_BRIDGE_RESP_BYTES)
                parsed = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(parsed, dict):
                    return parsed
            except (OSError, UnicodeError, ValueError):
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
