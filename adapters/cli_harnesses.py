"""Built-in CLI harness adapters and bounded local capability probing."""
from __future__ import annotations

import argparse
import asyncio
import codecs
from contextlib import contextmanager, suppress
import errno
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import secrets
import selectors
import shutil
import signal
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event, Thread
import time

if not __package__:
    _ROOT = str(Path(__file__).resolve().parent.parent)
    if not sys.path or sys.path[0] != _ROOT:
        sys.path.insert(0, _ROOT)

from controller.command_contracts import SENSITIVE_FIELD_NAMES
from controller.errors import DeliveryError, require


ADAPTERS = frozenset({"codex_exec", "codex_app_server", "dsh_headless", "agy_exec", "stdio_file"})
MANAGED_ADAPTERS = ADAPTERS - {"stdio_file"}
ADAPTER_FAILURE_CLASSES = frozenset({
    "RESOURCE_AUTH",
    "RESOURCE_TRANSIENT",
    "PERMISSION_BLOCKED",
    "RESULT_INVALID",
    "EXECUTION_FAILED",
})

_BASE_ENV_KEYS = frozenset({"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT"})
_PROXY_ENV_KEYS = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "NODE_USE_ENV_PROXY", "GRPC_PROXY", "grpc_proxy",
})
_SAFE_ENV_KEYS = _BASE_ENV_KEYS | _PROXY_ENV_KEYS | {
    "USER", "LOGNAME", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
}
_FORBIDDEN_CHILD_ENV = ("COCO_TOKEN", "COCO_HOME", "COCO_CONTEXT_PATH", "COCO_RESULT_PATH")
_VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\b")
_FLAG_C_RE = re.compile(r"(?<!\S)(?:-C|--cd)\b")
_FLAG_M_RE = re.compile(r"(?<!\S)(?:-m|--model)\b")

_AUTH_CODES = frozenset({
    "AUTH", "AUTHENTICATION_ERROR", "AUTHENTICATION_FAILED", "UNAUTHORIZED", "UNAUTHENTICATED", "RESOURCE_AUTH",
})
_TRANSIENT_CODES = frozenset({
    "RATE_LIMIT", "RATE_LIMIT_EXCEEDED", "RATE_LIMITED", "TOO_MANY_REQUESTS", "OVERLOADED", "RESOURCE_TRANSIENT",
})
_PERMISSION_CODES = frozenset({
    "APPROVAL_REQUIRED", "PERMISSION_DENIED", "PERMISSION_BLOCKED", "FORBIDDEN_TOOL", "SANDBOX_DENIED",
})

_AUTH_TEXT_RE = re.compile(
    r"(?i)\b401\b|unauthorized|login required|authentication failed|not logged in|invalid api key"
    r"|auth(?:entication)?\s+(?:error|required)"
)
_TRANSIENT_TEXT_RE = re.compile(
    r"(?i)\b429\b|rate[\s_-]?limit|too many requests|quota exceeded|temporarily overloaded"
)
_PERMISSION_TEXT_RE = re.compile(
    r"(?i)approval required|permission denied|requires approval|interactive approval"
    r"|headless.*approval|sandbox.*denied"
)

_ADAPTER_BY_HARNESS = {
    "codex": "codex_exec",
    "codex_exec": "codex_exec",
    "codex_app_server": "codex_app_server",
    "dsh": "dsh_headless",
    "dsh_headless": "dsh_headless",
    "agy": "agy_exec",
    "agy_exec": "agy_exec",
    "stdio": "stdio_file",
    "stdio_file": "stdio_file",
}

_DEFAULT_FAMILY_BY_ADAPTER = {
    "codex_exec": "codex",
    "codex_app_server": "codex",
    "dsh_headless": "dsh",
    "agy_exec": "agy",
    "stdio_file": "stdio",
}

_DEFAULT_BINARY_BY_ADAPTER = {
    "codex_exec": "codex",
    "codex_app_server": "codex",
    "dsh_headless": "dsh",
    "agy_exec": "agy",
}

_AGY_MODEL_ALIASES = {
    "hydrogen": "gemini-4-hydrogen",
    "agy-hydrogen": "gemini-4-hydrogen",
}
_AGY_KNOWN_MODEL_BASES = frozenset(_AGY_MODEL_ALIASES.values())
_AGY_VALID_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_AGY_MODEL_EFFORT_SUFFIX_RE = re.compile(
    r"^(?P<base>.+)-(?P<suffix>low|medium|high|xhigh|ultra|max)$",
    re.IGNORECASE,
)
_CM_OPEN_BACKTICK_FENCE_RE = re.compile(r"^ {0,3}(`{3,})([^`]*)$")
_CM_OPEN_TILDE_FENCE_RE = re.compile(r"^ {0,3}(~{3,})(.*)$")
_CM_CLOSE_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_MD_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_ORACLE_INLINE_MAX_CHARS = 8000
_RETRY_CONTEXT_INLINE_MAX_CHARS = 2000
_DARWIN_SYSTEM_SYMLINKS = {Path("/tmp"): Path("/private/tmp"), Path("/var"): Path("/private/var")}

_PROGRESS_CONV_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_RESUME_CONV_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{1,127}")
_PROGRESS_STEP_TYPE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_PROGRESS_SECRET_RE = re.compile(
    r"(?i)(?:(?:^|[_-])(?:gh[pousr]_|github_pat_|sk-|akia|bearer)|token|secret|password|api[_-]?key)"
)
_PROGRESS_ALLOWED_STEP_STATES = frozenset({
    "ACTIVE",
    "RUNNING",
    "PENDING",
    "QUEUED",
    "DONE",
    "COMPLETED",
    "SUCCESS",
    "ERROR",
    "FAILED",
    "CANCELLED",
    "CANCELED",
    "INIT",
    "STARTED",
    "WAITING",
    "IDLE",
})
_PROGRESS_ALLOWED_STEP_TYPES = frozenset({
    "init",
    "user_input",
    "agent_response",
    "planner_response",
    "thinking",
    "thought",
    "tool_call",
    "tool_use",
    "tool_result",
    "command",
    "run_command",
    "command_status",
    "send_command_input",
    "file_edit",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "view_file",
    "view_file_outline",
    "view_code_item",
    "find_by_name",
    "grep_search",
    "list_dir",
    "code_action",
    "mcp_tool",
    "read_url_content",
    "search_web",
    "notify_user",
    "checkpoint",
    "ephemeral_message",
    "task_boundary",
    "error_message",
    "subagent",
    "read",
    "write",
    "search",
    "result",
    "error",
    "status",
    "message",
})
_CANVAS_FIRST_ARCHETYPES = frozenset({
    "data_table",
    "dashboard_grid",
    "master_detail",
    "canvas_inspector",
})

_UI_PATH_SEGMENTS = frozenset({
    "public",
    "web",
    "frontend",
    "ui",
    "client",
    "views",
    "templates",
    "static",
    "styles",
    "components",
    "pages",
    "dist",
})
_UI_FILE_SUFFIXES = frozenset({
    ".html",
    ".htm",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".jsx",
    ".tsx",
    ".vue",
    ".svelte",
    ".svg",
})
_SHARED_LOGIC_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".ts"})
_UI_VIEW_STEM_TOKENS = frozenset({
    "app",
    "index",
    "main",
    "ui",
    "view",
    "views",
    "page",
    "pages",
    "client",
    "browser",
    "render",
    "renderer",
    "component",
    "components",
    "widget",
    "widgets",
})
_BACKEND_PATH_SEGMENTS = frozenset({
    "server",
    "backend",
    "api",
    "db",
    "database",
    "migrations",
    "cli",
    "scripts",
    "lib",
    "core",
    "engine",
    "models",
    "services",
    "storage",
})


def _safe_env(keys: frozenset[str] = _SAFE_ENV_KEYS) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key in keys and key not in _FORBIDDEN_CHILD_ENV
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _git_env() -> dict[str, str]:
    env = _safe_env(_BASE_ENV_KEYS)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _kill_probe_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _run_probe_cmd(argv: list[str], *, timeout: float) -> tuple[int, str]:
    probe_env = {
        **_safe_env(_SAFE_ENV_KEYS - _PROXY_ENV_KEYS),
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "ALL_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "",
        "http_proxy": "http://127.0.0.1:1",
        "https_proxy": "http://127.0.0.1:1",
        "all_proxy": "http://127.0.0.1:1",
        "no_proxy": "",
        "CODEX_OFFLINE": "1",
    }
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=probe_env,
            start_new_session=True,
        )
    except OSError:
        return -1, ""
    try:
        stdout, stderr = proc.communicate(timeout=max(0.1, timeout))
    except subprocess.TimeoutExpired:
        _kill_probe_group(proc.pid)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        return -1, ""
    finally:
        _kill_probe_group(proc.pid)
    combined = "\n".join(part for part in (stdout, stderr) if part)
    return proc.returncode, combined


def _extract_capabilities(help_text: str) -> list[str]:
    capabilities: list[str] = []
    if "--json" in help_text:
        capabilities.append("json_events")
    if "--sandbox" in help_text:
        capabilities.append("workspace_write_sandbox")
    if _FLAG_C_RE.search(help_text):
        capabilities.append("working_directory")
    if _FLAG_M_RE.search(help_text):
        capabilities.append("model_selection")
    if "--profile" in help_text or "headless" in help_text:
        capabilities.append("headless_profile")
    if "--add-dir" in help_text:
        capabilities.append("directory_grant")
    return capabilities


def _resolve_executable(harness: str, adapter: str | None, binary: str | None) -> Path | None:
    if binary is not None:
        candidate = Path(binary)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
        if os.sep not in binary and (os.altsep is None or os.altsep not in binary):
            located = shutil.which(binary)
            if located:
                path = Path(located)
                if path.is_file() and os.access(path, os.X_OK):
                    return path.resolve()
        return None
    lookup = _DEFAULT_BINARY_BY_ADAPTER.get(adapter or "", harness)
    located = shutil.which(lookup)
    if not located:
        return None
    path = Path(located)
    return path.resolve() if path.is_file() and os.access(path, os.X_OK) else None


def probe_harness(harness: str, *, binary: str | None = None, family: str | None = None) -> dict:
    """Inspect a local CLI harness using bounded local --version / --help checks."""
    if harness == "stdio_file" or family == "stdio_file":
        stdio_caps = ["stdin_goal", "stdout_object", "result_manifest"]
        return {
            "harness": harness,
            "family": family or "stdio",
            "binary": sys.executable,
            "binary_path": sys.executable,
            "found": True,
            "installed": True,
            "version": "1.0",
            "adapter": "stdio_file",
            "version_status": "verified",
            "capabilities": list(stdio_caps),
            "observed_capabilities": list(stdio_caps),
            "missing_receipts": [],
            "allowed_deliver_to": ["local", "pr", "release"],
        }

    if harness in {"agy", "agy_exec"} or (harness not in _ADAPTER_BY_HARNESS and family == "agy"):
        resolved_family = family or "agy"
        executable = _resolve_executable("agy", "agy_exec", binary)
        if executable is None:
            return {
                "harness": harness,
                "family": resolved_family,
                "binary": str(binary) if binary else None,
                "binary_path": str(binary) if binary else None,
                "found": False,
                "installed": False,
                "version": None,
                "adapter": "agy_exec",
                "version_status": "missing",
                "capabilities": [],
                "observed_capabilities": [],
                "missing_receipts": ["binary_not_found"],
                "allowed_deliver_to": [],
            }
        code, version_output = _run_probe_cmd([str(executable), "--version"], timeout=3.0)
        match = _VERSION_RE.search(version_output) if code == 0 else None
        version = match.group(1) if match else None
        if version is None:
            return {
                "harness": harness,
                "family": resolved_family,
                "binary": str(executable),
                "binary_path": str(executable),
                "found": True,
                "installed": False,
                "version": None,
                "version_exit_code": code,
                "adapter": "agy_exec",
                "version_status": "version_failed" if code != 0 else "unverified_version",
                "capabilities": [],
                "observed_capabilities": [],
                "missing_receipts": ["version_unavailable"],
                "allowed_deliver_to": [],
            }
        verified = version.startswith("1.5.")
        agy_caps = [
            "local_cli_version",
            "json_output",
            "model_selection",
            "workspace_sandbox",
            "directory_grant",
        ]
        return {
            "harness": harness,
            "family": resolved_family,
            "binary": str(executable),
            "binary_path": str(executable),
            "found": True,
            "installed": True,
            "version": version,
            "version_exit_code": code,
            "adapter": "agy_exec",
            "version_status": "verified" if verified else "unverified_version",
            "capabilities": list(agy_caps),
            "observed_capabilities": list(agy_caps),
            "missing_receipts": [] if verified else ["verified_terminal_event_schema"],
            "allowed_deliver_to": ["local", "pr", "release"] if verified else ["local"],
        }

    adapter = _ADAPTER_BY_HARNESS.get(harness) or _ADAPTER_BY_HARNESS.get(family or "")
    resolved_family = family or _DEFAULT_FAMILY_BY_ADAPTER.get(adapter or "", harness)
    if adapter is None:
        return {
            "harness": harness,
            "family": resolved_family,
            "binary": str(binary) if binary else None,
            "binary_path": str(binary) if binary else None,
            "found": False,
            "installed": False,
            "version": None,
            "adapter": None,
            "version_status": "unsupported",
            "capabilities": [],
            "observed_capabilities": [],
            "missing_receipts": ["unsupported_harness"],
            "allowed_deliver_to": [],
        }

    executable = _resolve_executable(harness, adapter, binary)
    if executable is None:
        return {
            "harness": harness,
            "family": resolved_family,
            "binary": str(binary) if binary else None,
            "binary_path": str(binary) if binary else None,
            "found": False,
            "installed": False,
            "version": None,
            "adapter": adapter,
            "version_status": "missing",
            "capabilities": [],
            "observed_capabilities": [],
            "missing_receipts": ["binary_not_found"],
            "allowed_deliver_to": [],
        }

    deadline = time.monotonic() + 5.0
    version_code, version_output = _run_probe_cmd([str(executable), "--version"], timeout=min(3.0, deadline - time.monotonic()))
    match = _VERSION_RE.search(version_output) if version_code == 0 else None
    version = match.group(1) if match else None

    help_output = ""
    if adapter in {"codex_exec", "codex_app_server"}:
        code, help_output = _run_probe_cmd(
            [str(executable), "exec", "--help"], timeout=min(3.0, max(0.1, deadline - time.monotonic()))
        )
        if code != 0 or not help_output.strip():
            _, fallback_help = _run_probe_cmd(
                [str(executable), "--help"], timeout=min(2.0, max(0.1, deadline - time.monotonic()))
            )
            help_output = fallback_help or help_output
    else:
        _, help_output = _run_probe_cmd(
            [str(executable), "--help"], timeout=min(3.0, max(0.1, deadline - time.monotonic()))
        )

    capabilities = _extract_capabilities(help_output)

    if adapter in {"codex_exec", "codex_app_server"}:
        verified = (version is not None and version.startswith(("0.174.", "0.175."))
                    and (adapter == "codex_app_server" or "json_events" in capabilities))
    elif adapter == "dsh_headless":
        verified = version == "0.2.2-rc.5"
    else:
        verified = False

    if version_code != 0 or version is None:
        version_status = "version_failed" if version_code != 0 else "unverified_version"
        missing_receipts: list[str] = ["version_unavailable"]
        allowed_deliver_to: list[str] = []
        installed_ok = False
    elif verified:
        version_status = "verified"
        missing_receipts = []
        allowed_deliver_to = ["local", "pr", "release"]
        installed_ok = True
    else:
        version_status = "unverified_version"
        missing_receipts = ["verified_terminal_event_schema"]
        allowed_deliver_to = ["local"]
        installed_ok = True

    return {
        "harness": harness,
        "family": resolved_family,
        "binary": str(executable),
        "binary_path": str(executable),
        "found": True,
        "installed": installed_ok,
        "version": version,
        "version_exit_code": version_code,
        "adapter": adapter,
        "version_status": version_status,
        "capabilities": list(capabilities),
        "observed_capabilities": capabilities,
        "missing_receipts": missing_receipts,
        "allowed_deliver_to": allowed_deliver_to,
    }


def safe_flag_value(value: object) -> bool:
    return (isinstance(value, str) and not value.lstrip().startswith("-")
            and all(ord(char) >= 32 and not 127 <= ord(char) <= 159 for char in value))


def _validate_model_effort(model, effort):
    require(all(value is None or safe_flag_value(value) for value in (model, effort)),
            "LAUNCH_PLAN_INVALID", "Model and effort must be safe CLI values")


def resolve_cli_invocation(
    invocation: dict,
    *,
    requested_model: str | None = None,
    requested_effort: str | None = None,
    placeholder: str = "@COCO_CONTEXT@",
) -> dict:
    """Validate explicit CLI argv or synthesize built-in adapter driver argv."""
    _validate_model_effort(requested_model, requested_effort)
    if "adapter" not in invocation:
        argv = invocation.get("argv")
        require(
            isinstance(argv, list) and bool(argv) and all(isinstance(arg, str) and bool(arg) for arg in argv),
            "LAUNCH_PLAN_INVALID",
            "CLI requires explicit argv",
        )
        require(argv.count(placeholder) <= 1, "LAUNCH_PLAN_INVALID", "CLI can inject the task context only once")
        require(argv[0] != placeholder, "LAUNCH_PLAN_INVALID", "Context placeholder cannot be the executable")
        return invocation

    require("argv" not in invocation, "LAUNCH_PLAN_INVALID", "CLI adapter invocation must not supply explicit argv")
    adapter = invocation["adapter"]
    require(isinstance(adapter, str) and adapter in ADAPTERS, "LAUNCH_PLAN_INVALID", f"Unsupported CLI adapter: {adapter}")
    if "binary" in invocation and invocation["binary"] is not None:
        require(
            isinstance(invocation["binary"], str) and bool(invocation["binary"].strip()) and safe_flag_value(invocation["binary"]),
            "LAUNCH_PLAN_INVALID",
            "CLI adapter binary must be a non-empty string",
        )

    driver = str(Path(__file__).resolve())
    model = requested_model.strip() if isinstance(requested_model, str) else ""
    effort = requested_effort.strip() if isinstance(requested_effort, str) else ""

    if adapter == "codex_exec":
        allow_nested = invocation.get("allow_nested_subagents")
        if "allow_nested_subagents" in invocation:
            require(
                type(allow_nested) is bool,
                "LAUNCH_PLAN_INVALID",
                "allow_nested_subagents must be a boolean",
            )
        binary = (invocation.get("binary") or "codex").strip()
        argv = [sys.executable, driver, "run", "--adapter", "codex_exec", "--binary", binary]
        if model:
            argv.extend(["--model", model])
        argv.extend(["--effort", effort or "medium"])
        if allow_nested is True:
            argv.append("--allow-nested-subagents")
    elif adapter in _DEFAULT_BINARY_BY_ADAPTER:
        binary = (invocation.get("binary") or _DEFAULT_BINARY_BY_ADAPTER[adapter]).strip()
        argv = [sys.executable, driver, "run", "--adapter", adapter, "--binary", binary]
        if model:
            argv.extend(["--model", model])
        if effort or adapter == "agy_exec":
            argv.extend(["--effort", effort or "medium"])
    else:
        command = invocation.get("command")
        require(
            isinstance(command, list)
            and bool(command)
            and all(isinstance(part, str) and bool(part) for part in command),
            "LAUNCH_PLAN_INVALID",
            "stdio_file adapter requires a non-empty command list",
        )
        argv = [sys.executable, driver, "run", "--adapter", "stdio_file", "--", *command]

    return {**invocation, "argv": argv}


def build_managed_invocation_args(
    *, adapter: str, binary: str, model: str | None, effort: str | None, workspace: str,
    prompt: str, sandbox_mode: str, attachment_paths: list[str],
) -> list[str]:
    """Build native argument vectors from checked auxiliary execution inputs."""
    _validate_model_effort(model, effort)
    require(adapter in MANAGED_ADAPTERS and sandbox_mode == "read_only"
            and safe_flag_value(binary) and bool(binary.strip())
            and isinstance(prompt, str) and "\x00" not in prompt
            and all(Path(path).is_absolute() and safe_flag_value(path) for path in [workspace, *attachment_paths]),
            "LAUNCH_PLAN_INVALID", "Invalid managed adapter inputs")
    binary = binary.strip()
    model, effort = (model or "").strip(), (effort or "").strip()
    if adapter == "codex_app_server":
        return [binary, "app-server", "--stdio"]
    if adapter == "codex_exec":
        args = [binary, "exec", "--skip-git-repo-check", "--json", "--disable", "multi_agent",
                "--sandbox", "read-only", "-C", workspace, "-c", 'approval_policy="never"']
        if model:
            args.extend(["-m", model])
        if normalized := _normalize_codex_effort(effort):
            args.extend(["-c", f'model_reasoning_effort="{normalized}"'])
        for path in attachment_paths:
            if _image_attachment(path):
                args.extend(["-i", path])
        return [*args, "--", "-"]
    if adapter == "agy_exec":
        args = [binary, "--output-format", "stream-json", "--disable-slash-commands", "--mode", "plan", "--sandbox"]
        effort = _normalize_agy_effort(effort)
        model = _align_agy_model_effort(_normalize_agy_model(model), effort)
        if model:
            args.extend(["--model", model])
        if effort and not _AGY_MODEL_EFFORT_SUFFIX_RE.match(model):
            args.extend(["--effort", effort])
    else:
        args = [binary, "--profile", "headless", "--json", "--permission-mode", "read-only", "--approval-policy", "never"]
    for parent in dict.fromkeys(str(Path(path).parent) for path in attachment_paths):
        args.extend(["--add-dir", parent])
    if adapter == "agy_exec":
        return [*args, "-p", prompt if not prompt.lstrip().startswith("-") else "\n" + prompt]
    return [*args, "--", prompt]


def _image_attachment(path: str) -> bool:
    return Path(path).suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def _managed_args(adapter, context, binary, model, effort):
    return build_managed_invocation_args(
        adapter=adapter, binary=binary, model=model, effort=effort, workspace=context["workspace"],
        prompt=context["prompt"], sandbox_mode=context["sandbox_mode"], attachment_paths=context["attachment_paths"],
    )


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.stem}-",
            suffix=".tmp",
            delete=False,
        ) as stream:
            tmp_path = stream.name
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _write_outcome(outcome_path: Path, failure_class: str, reason: str = "", *, diagnostic_ref: str | None = None) -> None:
    normalized = failure_class if failure_class in ADAPTER_FAILURE_CLASSES else "EXECUTION_FAILED"
    outcome = {"failure_class": normalized, "reason": reason}
    if diagnostic_ref:
        outcome["diagnostic_ref"] = diagnostic_ref
    _write_json_atomic(outcome_path, outcome)


def _write_result(result_path: Path, context: dict, outputs: list[dict], *, summary: str = "") -> None:
    manifest = {
        "schema_version": 1,
        "project_id": context["project_id"],
        "task_id": context["task_id"],
        "attempt_id": context["attempt_id"],
        "task_revision": context["task_revision"],
        "task_brief_digest": context["task_brief_digest"],
        "authority_epoch": context["authority_epoch"],
        "outcome": "OUTPUT_READY",
        "outputs": outputs,
    }
    if summary:
        manifest["summary"] = summary
    _write_json_atomic(result_path, manifest)


def _ipc_request(command: str, payload: dict) -> dict:
    from cli import client

    home = Path(os.environ["COCO_HOME"])
    return asyncio.run(client.request(command, payload, home=home))


def _fetch_oracle(context: dict) -> str | None:
    oracle_ref = (context.get("inputs") or {}).get("oracle_object_ref")
    if not oracle_ref:
        return None
    response = _ipc_request(
        "object.get",
        {"scope_id": context["project_id"], "object_ref": oracle_ref},
    )
    content = response["content"]
    try:
        receipt = json.loads(content)
    except json.JSONDecodeError:
        return content
    if not isinstance(receipt, dict) or receipt.get("kind") != "git_commit" or not isinstance(receipt.get("objects"), list):
        return content
    patches = [
        _ipc_request("object.get", {"scope_id": context["project_id"], "object_ref": item["ref"].strip()})["content"]
        for item in receipt["objects"]
        if isinstance(item, dict) and item.get("kind") == "patch"
        and isinstance(item.get("ref"), str) and item["ref"].strip()
    ]
    joined = "\n\n".join(patch for patch in patches if isinstance(patch, str) and patch.strip())
    return joined if joined else content


def _put_object(context: dict, content: str) -> str:
    payload = {
        "scope_id": context["project_id"],
        "request_id": "adapter-output-" + context["attempt_id"],
        "content": content,
    }
    if context.get("run_id"):
        payload["run_id"] = context["run_id"]
    response = _ipc_request("object.put", payload)
    return response["result"]["object_ref"]


def _classify_failure(*, code: str | None = None, text: str = "") -> str | None:
    if isinstance(code, str) and code.strip():
        upper = code.strip().upper()
        if upper in _AUTH_CODES:
            return "RESOURCE_AUTH"
        if upper in _TRANSIENT_CODES:
            return "RESOURCE_TRANSIENT"
        if upper in _PERMISSION_CODES:
            return "PERMISSION_BLOCKED"
    if text:
        if _PERMISSION_TEXT_RE.search(text):
            return "PERMISSION_BLOCKED"
        if _AUTH_TEXT_RE.search(text):
            return "RESOURCE_AUTH"
        if _TRANSIENT_TEXT_RE.search(text):
            return "RESOURCE_TRANSIENT"
    return None


def _is_readonly_analysis(context: dict) -> bool:
    if context.get("auxiliary") is True:
        return True
    kind = (context.get("task_brief") or {}).get("kind")
    owned = context.get("owned_paths") or []
    return kind == "analysis" and not owned


def _is_shared_public_logic_file(segments: list[str]) -> bool:
    if len(segments) < 2 or segments[0] != "public":
        return False
    if any(seg in _UI_PATH_SEGMENTS for seg in segments[1:-1]):
        return False
    filename = segments[-1]
    dot_idx = filename.rfind(".")
    if dot_idx <= 0:
        return False
    if filename[dot_idx:] not in _SHARED_LOGIC_SUFFIXES:
        return False
    stem = filename[:dot_idx]
    if not stem or stem.startswith(("view", "page")):
        return False
    tokens = [tok for tok in re.split(r"[-_.]+", stem) if tok]
    if not tokens or any(tok in _UI_VIEW_STEM_TOKENS for tok in tokens):
        return False
    return True


def _is_pure_backend_develop_task(context: dict) -> bool:
    if not isinstance(context, dict):
        return False
    if context.get("role") != "develop":
        return False
    if (context.get("task_brief") or {}).get("kind") != "change":
        return False
    owned_paths = context.get("owned_paths") or []
    if not isinstance(owned_paths, list) or not owned_paths:
        return False
    retry_ctx = context.get("retry_context")
    if isinstance(retry_ctx, dict) and retry_ctx.get("ui_probe_feedback"):
        return False
    has_backend_path = False
    for raw_path in owned_paths:
        if not isinstance(raw_path, str):
            return False
        normalized = raw_path.strip().replace("\\", "/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        normalized = normalized.strip("/")
        if not normalized:
            return False
        segments = [seg.lower() for seg in normalized.split("/") if seg]
        if not segments:
            return False
        last = segments[-1]
        if any(last.endswith(suffix) for suffix in _UI_FILE_SUFFIXES):
            return False
        if _is_shared_public_logic_file(segments):
            continue
        if any(seg in _UI_PATH_SEGMENTS for seg in segments):
            return False
        anchor = segments[1] if segments[0] == "src" and len(segments) > 1 else segments[0]
        if anchor not in _BACKEND_PATH_SEGMENTS:
            return False
        has_backend_path = True
    return has_backend_path


def _normalize_agy_model(model: str) -> str:
    cleaned = model.strip() if isinstance(model, str) else ""
    if not cleaned:
        return ""
    return _AGY_MODEL_ALIASES.get(cleaned.lower(), cleaned)


def _normalize_agy_effort(effort: str) -> str:
    cleaned = effort.strip().lower() if isinstance(effort, str) else ""
    if cleaned == "ultra":
        return "xhigh"
    if cleaned in _AGY_VALID_EFFORTS:
        return cleaned
    return "high"


def _is_known_agy_model_base(base: str) -> bool:
    lowered = base.lower()
    return lowered.startswith("gemini-4-") or lowered in _AGY_KNOWN_MODEL_BASES


def _align_agy_model_effort(model: str, effort: str) -> str:
    if not model or not effort:
        return model
    match = _AGY_MODEL_EFFORT_SUFFIX_RE.match(model)
    if not match:
        return model
    base = match.group("base")
    if not _is_known_agy_model_base(base):
        return model
    if match.group("suffix").lower() != effort.lower():
        return base
    return model


def _normalize_codex_effort(effort: str) -> str:
    cleaned = effort.strip() if isinstance(effort, str) else ""
    if not cleaned:
        return ""
    if cleaned.lower() == "max":
        return "ultra"
    return cleaned


def _deduplicate_oracle_text(oracle_text: str) -> str:
    """Strip top-level ```coco-workpacks / ~~~coco-workpacks fenced blocks while preserving surrounding prose."""
    kept_segments: list[str] = []
    removed = False
    fence_char = ""
    fence_len = 0
    in_workpacks = False
    fence_lines: list[str] = []

    for line in oracle_text.splitlines(keepends=True):
        stripped_eol = line.rstrip("\r\n")
        if not fence_len:
            match = _CM_OPEN_BACKTICK_FENCE_RE.match(stripped_eol) or _CM_OPEN_TILDE_FENCE_RE.match(stripped_eol)
            if match:
                fence_seq = match.group(1)
                fence_char = fence_seq[0]
                fence_len = len(fence_seq)
                info = match.group(2).strip()
                if info.lower() == "coco-workpacks":
                    in_workpacks = True
                    fence_lines = [line]
                    continue
            kept_segments.append(line)
        else:
            close = _CM_CLOSE_FENCE_RE.match(stripped_eol)
            is_closing = bool(
                close and close.group(1)[0] == fence_char and len(close.group(1)) >= fence_len
            )
            if in_workpacks:
                fence_lines.append(line)
                if is_closing:
                    removed = True
                    in_workpacks = False
                    fence_char = ""
                    fence_len = 0
                    fence_lines = []
            else:
                kept_segments.append(line)
                if is_closing:
                    fence_char = ""
                    fence_len = 0

    if in_workpacks:
        kept_segments.extend(fence_lines)
        return oracle_text
    if not removed:
        return oracle_text
    remaining = re.sub(r"\n{3,}", "\n\n", "".join(kept_segments)).strip()
    if not remaining:
        return "[Structured coco-workpacks fields rendered above]"
    return remaining


_STANDALONE_BEARER_RE = re.compile(r"(?i)(\bBearer[ \t]+)([^\s\"'},;\]&#]+)")
_SENSITIVE_KEY_SUFFIXES = (
    "_token",
    "_secret",
    "_key",
    "_password",
    "_passwd",
    "_credential",
    "_credentials",
    "api_key",
    "apikey",
    "authorization",
    "credential",
)


def _is_darwin_system_symlink_ancestor(entry: Path, target: Path, info: os.stat_result) -> bool:
    if sys.platform != "darwin" or entry == target:
        return False
    expected = _DARWIN_SYSTEM_SYMLINKS.get(entry)
    return (
        expected is not None
        and stat.S_ISLNK(info.st_mode)
        and info.st_uid == 0
        and Path(os.path.realpath(entry)) == expected
    )


def _open_private_artifact_dir_fd(raw_dir: Path) -> tuple[int, Path]:
    """Traverse and create `raw_dir` strictly via pinned `dir_fd` + `O_NOFOLLOW` to prevent TOCTOU races."""
    if not raw_dir.is_absolute():
        raise DeliveryError("WORKSPACE_CONFLICT", f"Artifact directory must be absolute: {raw_dir}")
    segments = raw_dir.parts[1:]
    if not segments:
        raise DeliveryError("WORKSPACE_CONFLICT", f"Refusing root artifact directory: {raw_dir}")

    open_dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    cur_fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    cur_path = Path("/")
    try:
        for idx, seg in enumerate(segments):
            if not seg or seg in {".", ".."} or "\x00" in seg:
                raise DeliveryError("WORKSPACE_CONFLICT", f"Invalid artifact directory segment: {seg!r}")
            is_final = idx == len(segments) - 1
            next_path = cur_path / seg
            created = False
            try:
                next_fd = os.open(seg, open_dir_flags, dir_fd=cur_fd)
            except FileNotFoundError:
                try:
                    os.mkdir(seg, 0o700, dir_fd=cur_fd)
                    created = True
                except FileExistsError:
                    created = False
                except OSError as exc:
                    raise DeliveryError(
                        "WORKSPACE_CONFLICT",
                        f"Failed to create private artifact directory {next_path}: {exc}",
                    ) from exc
                try:
                    next_fd = os.open(seg, open_dir_flags, dir_fd=cur_fd)
                except OSError as exc:
                    raise DeliveryError(
                        "WORKSPACE_CONFLICT",
                        f"Artifact directory component is not a safe directory: {next_path}",
                    ) from exc
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.EMLINK, errno.ENOTDIR}:
                    try:
                        info = os.lstat(seg, dir_fd=cur_fd)
                    except OSError as stat_exc:
                        raise DeliveryError(
                            "WORKSPACE_CONFLICT",
                            f"Failed to inspect artifact directory component {next_path}: {stat_exc}",
                        ) from stat_exc
                    if not is_final and _is_darwin_system_symlink_ancestor(next_path, raw_dir, info):
                        expected = _DARWIN_SYSTEM_SYMLINKS[next_path]
                        priv_fd = -1
                        try:
                            priv_fd = os.open("private", open_dir_flags, dir_fd=cur_fd)
                            next_fd = os.open(expected.name, open_dir_flags, dir_fd=priv_fd)
                        except OSError as darwin_exc:
                            raise DeliveryError(
                                "WORKSPACE_CONFLICT",
                                f"Failed to open macOS system directory {expected}: {darwin_exc}",
                            ) from darwin_exc
                        finally:
                            if priv_fd >= 0:
                                os.close(priv_fd)
                        next_path = expected
                    else:
                        raise DeliveryError(
                            "WORKSPACE_CONFLICT",
                            f"Artifact directory must not traverse symlinks or non-directories: {raw_dir}",
                        ) from exc
                else:
                    raise DeliveryError(
                        "WORKSPACE_CONFLICT",
                        f"Failed to open artifact directory component {next_path}: {exc}",
                    ) from exc

            try:
                st = os.fstat(next_fd)
                if not stat.S_ISDIR(st.st_mode):
                    raise DeliveryError(
                        "WORKSPACE_CONFLICT",
                        f"Artifact directory component is not a directory: {next_path}",
                    )
                if created:
                    os.fchmod(next_fd, 0o700)
            except BaseException:
                os.close(next_fd)
                raise

            os.close(cur_fd)
            cur_fd = next_fd
            cur_path = next_path
        result_fd = cur_fd
        cur_fd = -1
        return result_fd, cur_path
    finally:
        if cur_fd >= 0:
            os.close(cur_fd)


def _write_private_reference_file(artifact_dir: Path | str, filename: str, content: str) -> Path:
    """Atomically write a 0600 private reference file inside an fd-pinned non-symlink directory chain."""
    if (
        not isinstance(filename, str)
        or not filename
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
    ):
        raise DeliveryError("INPUT_INVALID", f"Invalid reference filename: {filename!r}")
    raw_dir = Path(os.path.abspath(os.fspath(artifact_dir)))
    dir_fd, resolved_dir = _open_private_artifact_dir_fd(raw_dir)

    tmp_name = f".{filename}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    created_tmp = False
    try:
        try:
            existing = os.lstat(filename, dir_fd=dir_fd)
        except FileNotFoundError:
            existing = None
        if existing is not None and (stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode)):
            raise DeliveryError("WORKSPACE_CONFLICT", f"Reference target must not be a symlink or non-regular file: {filename}")

        tmp_fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        created_tmp = True
        try:
            os.fchmod(tmp_fd, 0o600)
            data = content.encode("utf-8")
            with os.fdopen(tmp_fd, "wb") as stream:
                tmp_fd = -1
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            if tmp_fd >= 0:
                os.close(tmp_fd)

        try:
            existing_after = os.lstat(filename, dir_fd=dir_fd)
        except FileNotFoundError:
            existing_after = None
        if existing_after is not None and (stat.S_ISLNK(existing_after.st_mode) or not stat.S_ISREG(existing_after.st_mode)):
            raise DeliveryError("WORKSPACE_CONFLICT", f"Reference target became a symlink or non-regular file: {filename}")

        os.replace(tmp_name, filename, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        created_tmp = False
        return resolved_dir / filename
    finally:
        if created_tmp:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        os.close(dir_fd)


def _scrub_secret_text(text: str, *, sensitive=()) -> str:
    from controller.runner import redact_text

    scrubbed = redact_text(text, sensitive)
    scrubbed = re.sub(
        r"""(?i)(\bsocks(?:4a?|5h?)?://)[^/\s"'<>()\[\]{},;]+(@)""",
        r"\1[REDACTED]\2",
        scrubbed,
    )
    return _STANDALONE_BEARER_RE.sub(r"\1[REDACTED]", scrubbed)


def _is_sensitive_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    raw = key.strip()
    if not raw:
        return False
    plain = re.sub(r"[\s-]+", "_", raw).lower()
    split_camel = re.sub(
        r"([a-z0-9])([A-Z])",
        r"\1_\2",
        re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", raw),
    )
    norm = re.sub(r"[\s-]+", "_", split_camel).lower()
    return any(
        candidate and (candidate in SENSITIVE_FIELD_NAMES or candidate.endswith(_SENSITIVE_KEY_SUFFIXES))
        for candidate in (plain, norm)
    )


def _scrub_json_obj(value: object) -> object:
    if isinstance(value, str):
        return _scrub_secret_text(value)
    if isinstance(value, dict):
        out: dict[object, object] = {}
        for k, v in value.items():
            if _is_sensitive_key(k) and v is not None:
                out[k] = "[REDACTED]"
            else:
                out[k] = _scrub_json_obj(v)
        return out
    if isinstance(value, list):
        return [_scrub_json_obj(item) for item in value]
    if isinstance(value, tuple):
        return [_scrub_json_obj(item) for item in value]
    return value


def _extract_markdown_headings(text: str, *, limit: int = 32) -> list[str]:
    headings: list[str] = []
    fence_char = ""
    fence_len = 0
    for raw_line in text.splitlines():
        if not fence_len:
            m_open = _CM_OPEN_BACKTICK_FENCE_RE.match(raw_line) or _CM_OPEN_TILDE_FENCE_RE.match(raw_line)
            if m_open:
                fence_seq = m_open.group(1)
                fence_char = fence_seq[0]
                fence_len = len(fence_seq)
                continue
            m_head = _MD_HEADING_RE.match(raw_line)
            if m_head:
                title = m_head.group(2).strip()
                if title:
                    headings.append(f"{m_head.group(1)} {title}")
                    if len(headings) >= limit:
                        break
        else:
            m_close = _CM_CLOSE_FENCE_RE.match(raw_line)
            if m_close and m_close.group(1)[0] == fence_char and len(m_close.group(1)) >= fence_len:
                fence_char = ""
                fence_len = 0
    return headings


def _materialize_oracle_option_b(
    oracle_text: str,
    artifact_dir: Path | str,
    *,
    oracle_document_path: str | None = None,
) -> str:
    scrubbed = _scrub_secret_text(oracle_text).strip()
    digest12 = hashlib.sha256(scrubbed.encode("utf-8")).hexdigest()[:12]
    ref_path = _write_private_reference_file(artifact_dir, f"oracle-{digest12}.md", scrubbed + "\n")
    lines = [
        f"Full Reviewed Oracle saved to a read-only reference file ({len(scrubbed)} chars); read it directly when full contract detail is needed:",
        f"- Reference File: {ref_path}",
    ]
    if isinstance(oracle_document_path, str) and oracle_document_path.strip():
        lines.append(f"- Oracle Document Path: {oracle_document_path.strip()}")
    headings = _extract_markdown_headings(scrubbed)
    if headings:
        lines.append("- Section Outline:")
        lines.extend(f"  - {heading}" for heading in headings)
    return "\n".join(lines)


def _design_catalogue_summary(
    design_profile: str = "auto",
    design_guidance: str | None = None,
) -> str:
    try:
        from controller.design_references import render_design_catalogue_summary
    except ModuleNotFoundError:
        return ""
    try:
        params = inspect.signature(render_design_catalogue_summary).parameters
    except (TypeError, ValueError):
        params = {}
    kwargs: dict[str, object] = {}
    if "design_profile" in params:
        kwargs["design_profile"] = design_profile
    if "design_guidance" in params:
        kwargs["design_guidance"] = design_guidance
    summary = render_design_catalogue_summary(**kwargs)
    return summary.strip() if isinstance(summary, str) else ""


def _render_requirement_coverage(coverage: list) -> str:
    lines: list[str] = []
    for item in coverage:
        if not isinstance(item, dict):
            continue
        req = str(item.get("requirement", "")).strip()
        entry_point = str(item.get("entry_point", "")).strip()
        behaviors = [str(b).strip() for b in (item.get("behavior_ids") or []) if isinstance(b, str) and b.strip()]
        verifs = [str(v).strip() for v in (item.get("verification_ids") or []) if isinstance(v, str) and v.strip()]
        if req or entry_point:
            detail_parts: list[str] = []
            if entry_point:
                detail_parts.append(f"entry_point: {entry_point}")
            if behaviors:
                detail_parts.append("behaviors: " + ", ".join(behaviors))
            if verifs:
                detail_parts.append("verifications: " + ", ".join(verifs))
            suffix = " | " + "; ".join(detail_parts) if detail_parts else ""
            lines.append(f"- {req or 'Requirement'}{suffix}")
    if not lines:
        return ""
    return "Requirement Coverage Map:\n" + "\n".join(lines)


def _render_design_brief(brief: dict) -> str:
    lines: list[str] = []
    archetype = str(brief.get("layout_archetype", "")).strip()
    basis = str(brief.get("design_system_basis", "")).strip()
    ui_locale = brief.get("ui_locale").strip() if isinstance(brief.get("ui_locale"), str) else ""
    if archetype:
        lines.append(f"- Layout Archetype: {archetype}")
    if basis:
        lines.append(f"- Design System Basis: {basis}")
    if ui_locale:
        lines.append(f"- UI Locale: {ui_locale}")
    view_archetypes = brief.get("view_archetypes")
    if isinstance(view_archetypes, dict) and view_archetypes:
        va_lines = [
            f"  - {k.strip()}: {v.strip()}"
            for k, v in view_archetypes.items()
            if isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
        ]
        if va_lines:
            lines.append("- View Archetypes:\n" + "\n".join(va_lines))
    exemplars = brief.get("exemplars")
    if isinstance(exemplars, list) and exemplars:
        ex_lines: list[str] = []
        for ex in exemplars:
            if not isinstance(ex, dict):
                continue
            name = str(ex.get("name", "")).strip()
            borrow = str(ex.get("borrow", "")).strip()
            adapt = str(ex.get("adapt_or_reject", "")).strip()
            if name or borrow or adapt:
                details: list[str] = []
                if borrow:
                    details.append(f"borrow: {borrow}")
                if adapt:
                    details.append(f"adapt/reject: {adapt}")
                label = name or "Exemplar"
                ex_lines.append(f"  - {label}: " + "; ".join(details) if details else f"  - {label}")
        if ex_lines:
            lines.append("- Exemplars:\n" + "\n".join(ex_lines))
    tokens = brief.get("tokens")
    if isinstance(tokens, dict) and tokens:
        tok_lines = [
            f"  - {str(k).strip()}: {str(v).strip()}"
            for k, v in tokens.items()
            if str(k).strip() and isinstance(v, str) and v.strip()
        ]
        if tok_lines:
            lines.append("- Design Tokens:\n" + "\n".join(tok_lines))
    responsive = str(brief.get("responsive_rule", "")).strip()
    if responsive:
        lines.append(f"- Responsive Rule: {responsive}")
    anti_patterns = brief.get("anti_patterns")
    if isinstance(anti_patterns, list) and anti_patterns:
        ap_lines = [
            f"  - {item.strip()}"
            for item in anti_patterns
            if isinstance(item, str) and item.strip()
        ]
        if ap_lines:
            lines.append("- Anti-Patterns to Avoid:\n" + "\n".join(ap_lines))
    if not lines:
        return ""
    return "Oracle Design Brief:\n" + "\n".join(lines)


def _cap_inline_snippet(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return f"{text[:max_chars].rstrip()} [truncated; {len(text)} chars total in reference JSON]"


def _render_retry_visual_feedback(feedback: dict, *, compact: bool = False) -> str:
    scrubbed_feedback = _scrub_json_obj(feedback)
    if not isinstance(scrubbed_feedback, dict):
        return ""
    lines: list[str] = []
    ver_id = str(scrubbed_feedback.get("verification_id", "")).strip()
    if ver_id:
        lines.append(f"- Verification ID: {ver_id}")
    if isinstance(scrubbed_feedback.get("audit_passed"), bool):
        lines.append(f"- UI Probe Audit Passed: {str(scrubbed_feedback['audit_passed']).lower()}")
    screenshots = scrubbed_feedback.get("screenshots")
    if isinstance(screenshots, list) and screenshots:
        shot_lines: list[str] = []
        max_shots = 12 if compact else len(screenshots)
        for shot in screenshots[:max_shots]:
            if not isinstance(shot, dict):
                continue
            vp = str(shot.get("viewport", "")).strip() or "unknown"
            path = str(shot.get("path") or shot.get("rel_path") or "").strip()
            if path:
                shot_lines.append(f"  - [{vp}] {path}")
        if compact and len(screenshots) > max_shots:
            shot_lines.append(f"  - (+{len(screenshots) - max_shots} more screenshot(s) in reference JSON)")
        if shot_lines:
            lines.append("- Persisted Rendered Screenshots (inspect directly before editing):\n" + "\n".join(shot_lines))
    findings_raw = scrubbed_feedback.get("findings")
    if not isinstance(findings_raw, list):
        vr = scrubbed_feedback.get("visual_review")
        if isinstance(vr, dict) and isinstance(vr.get("findings"), list):
            findings_raw = vr["findings"]
        elif isinstance(scrubbed_feedback.get("visual_review_findings"), list):
            findings_raw = scrubbed_feedback["visual_review_findings"]
    if isinstance(findings_raw, list):
        clean_findings = [str(item).strip() for item in findings_raw if str(item).strip()]
        if clean_findings:
            if compact:
                shown = [f"  - {_cap_inline_snippet(item, 200)}" for item in clean_findings[:5]]
                if len(clean_findings) > 5:
                    shown.append(f"  - (+{len(clean_findings) - 5} more finding(s) in reference JSON)")
                lines.append("- Visual Review Findings:\n" + "\n".join(shown))
            else:
                lines.append("- Visual Review Findings:\n" + "\n".join(f"  - {item}" for item in clean_findings))
    vr_summary = ""
    if isinstance(scrubbed_feedback.get("visual_review"), dict):
        vr_summary = str(scrubbed_feedback["visual_review"].get("summary", "")).strip()
    elif isinstance(scrubbed_feedback.get("summary"), str):
        vr_summary = scrubbed_feedback["summary"].strip()
    if vr_summary:
        lines.append(f"- Visual Review Summary: {_cap_inline_snippet(vr_summary, 240) if compact else vr_summary}")
    audit_issues = scrubbed_feedback.get("audit_issues")
    if isinstance(audit_issues, list):
        clean_issues = [str(item).strip() for item in audit_issues if str(item).strip()]
        if clean_issues:
            if compact:
                shown = [f"  - {_cap_inline_snippet(item, 200)}" for item in clean_issues[:5]]
                if len(clean_issues) > 5:
                    shown.append(f"  - (+{len(clean_issues) - 5} more issue(s) in reference JSON)")
                lines.append("- Audit Issues:\n" + "\n".join(shown))
            else:
                lines.append("- Audit Issues:\n" + "\n".join(f"  - {item}" for item in clean_issues))
    erg_warnings = scrubbed_feedback.get("ergonomics_warnings")
    if isinstance(erg_warnings, list):
        clean_warns = [str(item).strip() for item in erg_warnings if str(item).strip()]
        if clean_warns:
            if compact:
                shown = [f"  - {_cap_inline_snippet(item, 200)}" for item in clean_warns[:5]]
                if len(clean_warns) > 5:
                    shown.append(f"  - (+{len(clean_warns) - 5} more warning(s) in reference JSON)")
                lines.append("- Ergonomics Warnings:\n" + "\n".join(shown))
            else:
                lines.append("- Ergonomics Warnings:\n" + "\n".join(f"  - {item}" for item in clean_warns))
    telemetry = scrubbed_feedback.get("visual_telemetry")
    if isinstance(telemetry, dict) and telemetry:
        if compact:
            lines.append(f"- Visual Telemetry: omitted inline ({len(telemetry)} keys; see reference JSON)")
        else:
            lines.append("- Visual Telemetry: " + json.dumps(telemetry, ensure_ascii=False, separators=(",", ":")))
    if not lines:
        return ""
    return "Retry Visual Feedback:\n" + "\n".join(lines)


def _build_prompt(
    context: dict,
    oracle_text: str | None,
    *,
    allow_nested_subagents: bool = False,
    artifact_dir: Path | str | None = None,
) -> str:
    if context.get("auxiliary") is True:
        return context["prompt"]
    parts = [str(context["goal"])]
    owned = context.get("owned_paths") or []
    if owned:
        parts.append("Owned paths: " + ", ".join(str(item) for item in owned))
    inputs = context.get("inputs")
    raw_mode = inputs.get("delivery_mode") if isinstance(inputs, dict) else None
    delivery_mode = raw_mode if isinstance(raw_mode, str) and raw_mode in {"quality", "prototype"} else "quality"
    raw_profile = (inputs.get("design_profile") if isinstance(inputs, dict) else None) or context.get("design_profile")
    has_explicit_profile = isinstance(raw_profile, str) and bool(raw_profile.strip())
    design_profile = raw_profile.strip() if has_explicit_profile else "auto"
    raw_guidance = (inputs.get("design_guidance") if isinstance(inputs, dict) else None) or context.get("design_guidance")
    design_guidance = raw_guidance.strip() if isinstance(raw_guidance, str) and raw_guidance.strip() else None
    structured_oracle_rendered = False
    is_pure_backend = _is_pure_backend_develop_task(context)
    design_brief = inputs.get("oracle_design_brief") if isinstance(inputs, dict) else None
    if isinstance(inputs, dict):
        baseline_content = inputs.get("baseline_content")
        if isinstance(baseline_content, str) and baseline_content.strip():
            parts.append("Confirmed Baseline Requirements:\n" + baseline_content.strip())
        parts.append(f"Delivery Mode: {delivery_mode}")
        if has_explicit_profile:
            parts.append(f"Design Profile: {design_profile}")
        if design_guidance:
            parts.append(f"Custom Design Guidance:\n{design_guidance}")
        intent_decisions = inputs.get("oracle_intent_decisions")
        if isinstance(intent_decisions, list) and intent_decisions:
            decision_lines: list[str] = []
            for item in intent_decisions:
                if isinstance(item, dict):
                    topic = str(item.get("topic", "")).strip()
                    decision = str(item.get("decision", "")).strip()
                    source = str(item.get("source", "")).strip()
                    if topic or decision or source:
                        decision_lines.append(f"- [{source}] {topic}: {decision}")
            if decision_lines:
                parts.append("Locked Intent Decisions:\n" + "\n".join(decision_lines))
                structured_oracle_rendered = True
        acceptance_checks = inputs.get("oracle_acceptance_checks")
        if isinstance(acceptance_checks, list) and acceptance_checks:
            check_lines = [
                f"- {check.strip()}"
                for check in acceptance_checks
                if isinstance(check, str) and check.strip()
            ]
            if check_lines:
                parts.append("Mandatory Acceptance Checks:\n" + "\n".join(check_lines))
                structured_oracle_rendered = True
        if isinstance(design_brief, dict) and design_brief and not is_pure_backend:
            rendered_brief = _render_design_brief(design_brief)
            if rendered_brief:
                parts.append(rendered_brief)
        design_decisions = inputs.get("oracle_design_decisions")
        if isinstance(design_decisions, list) and design_decisions:
            dd_lines: list[str] = []
            for item in design_decisions:
                if not isinstance(item, dict):
                    continue
                dd_id = str(item.get("id", "")).strip()
                topic = str(item.get("topic", "")).strip()
                dd_kind = str(item.get("kind", "")).strip()
                decision = str(item.get("decision", "")).strip()
                rationale = str(item.get("rationale", "")).strip()
                constraints = [
                    str(c).strip()
                    for c in (item.get("satisfies_constraints") or [])
                    if isinstance(c, str) and c.strip()
                ]
                ref = str(item.get("reference", "")).strip()
                if dd_id or topic or decision:
                    head = f"- [{dd_id}]" if dd_id else "-"
                    if topic:
                        head += f" ({topic})"
                    line = f"{head} {decision}".strip()
                    extras: list[str] = []
                    if dd_kind:
                        extras.append(f"kind: {dd_kind}")
                    if rationale:
                        extras.append(f"rationale: {rationale}")
                    if constraints:
                        extras.append("satisfies: " + ", ".join(constraints))
                    if ref:
                        extras.append(f"ref: {ref}")
                    if extras:
                        line += " | " + "; ".join(extras)
                    dd_lines.append(line)
            if dd_lines:
                parts.append("Adopted Design Decisions:\n" + "\n".join(dd_lines))
                structured_oracle_rendered = True
        verification_plan = inputs.get("oracle_verification_plan")
        if isinstance(verification_plan, list) and verification_plan:
            vp_lines: list[str] = []
            for item in verification_plan:
                if not isinstance(item, dict):
                    continue
                vp_id = str(item.get("id", "")).strip()
                layer = str(item.get("layer", "")).strip()
                outcome = str(item.get("outcome", "")).strip()
                covers = [
                    str(c).strip()
                    for c in (item.get("covers") or [])
                    if isinstance(c, str) and c.strip()
                ]
                prunes = str(item.get("prunes_redundant", "")).strip()
                if vp_id or outcome:
                    head = f"- [{vp_id}]" if vp_id else "-"
                    if layer:
                        head += f" ({layer})"
                    line = f"{head} {outcome}".strip()
                    extras = []
                    if covers:
                        extras.append("covers: " + ", ".join(covers))
                    if prunes:
                        extras.append(f"prunes: {prunes}")
                    if extras:
                        line += " | " + "; ".join(extras)
                    vp_lines.append(line)
            if vp_lines:
                parts.append("Verification Plan (Pruned & Traceable):\n" + "\n".join(vp_lines))
                structured_oracle_rendered = True
        req_coverage = inputs.get("oracle_requirement_coverage") or inputs.get("requirement_coverage")
        if isinstance(req_coverage, list) and req_coverage:
            rendered_cov = _render_requirement_coverage(req_coverage)
            if rendered_cov:
                parts.append(rendered_cov)
    else:
        if has_explicit_profile:
            parts.append(f"Design Profile: {design_profile}")
        if design_guidance:
            parts.append(f"Custom Design Guidance:\n{design_guidance}")
    if oracle_text is not None:
        rendered_oracle = _deduplicate_oracle_text(oracle_text) if structured_oracle_rendered else oracle_text
        if artifact_dir is not None and len(rendered_oracle) > _ORACLE_INLINE_MAX_CHARS:
            oracle_doc_path = inputs.get("oracle_document_path") if isinstance(inputs, dict) else None
            rendered_oracle = _materialize_oracle_option_b(
                rendered_oracle,
                artifact_dir,
                oracle_document_path=oracle_doc_path if isinstance(oracle_doc_path, str) else None,
            )
        parts.append("Reviewed Oracle:\n" + rendered_oracle)
    is_readonly_analysis = _is_readonly_analysis(context)
    if is_readonly_analysis:
        hygiene = (
            "Execution Mode (Read-Only Analysis): you are running in a strict read-only sandbox with NO owned write paths. "
            "Do NOT write, modify, edit, or create any files in the repository or workspace, and do not attempt `git commit`. "
            "Return your complete analysis, contracts, and deliverable directly in your final response."
        )
        if not allow_nested_subagents:
            hygiene += (
                " Work directly without spawning nested subagents or recursive sub-orchestrators; "
                "ground all conclusions in concrete repository facts."
            )
    else:
        hygiene = (
            "Execution & Hygiene: do not attempt direct `git commit` against an external `.git` index when sandboxed; "
            "leave clean tracked or untracked edits within your owned paths and CoCo's Runner will automatically commit "
            "them after exit. Place temporary or scratch files in `$TMPDIR`, and never create or leave symlinks, "
            "temporary snapshots, `__pycache__`/`.pyc` bytecode caches, or hardcoded host temporary absolute paths "
            "inside the Git worktree or generated docs."
        )
        if not allow_nested_subagents:
            hygiene += (
                " Work directly in this worktree without spawning nested subagents or recursive sub-orchestrators; "
                "verify concrete behavior before finishing."
            )
    parts.append(hygiene)
    role = context.get("role")
    kind = (context.get("task_brief") or {}).get("kind")
    if role == "test" and kind == "analysis":
        workpacks_block = (
            "Architect Decomposition Contract (`coco-workpacks` v1):\n"
            "End your response with EXACTLY ONE fenced ```coco-workpacks JSON block containing:\n"
            '- `"schema_version": 1`\n'
            '- `"intent_decisions"`: non-empty array of `{"topic": "...", "decision": "...", "source": "user_explicit" | "agent_default"}`\n'
            '- `"acceptance_checks"`: non-empty array of concrete, observable pass/fail check strings\n'
            '- `"design_brief"` (optional object, recommended for interactive UIs in `quality` mode): '
            '`{"layout_archetype": "...", "design_system_basis": "...", "ui_locale": "zh-CN", "view_archetypes": {"<view>": "<layout_archetype>"}, '
            '"exemplars": [{"name": "...", "borrow": "...", "adapt_or_reject": "..."}], '
            '"tokens": {"spacing_grid": "...", "type_scale": "...", "control_height": "...", "palette_roles": "...", "border_depth": "...", "radius_scale": "..."}, '
            '"responsive_rule": "...", "anti_patterns": ["..."]}` (`tokens`, `ui_locale`, and `view_archetypes` optional; '
            '`ui_locale` accepts `"auto"` or a BCP-47 tag like `"zh-CN"`, `"en-US"`, `"ja-JP"`; `view_archetypes` maps 1..12 named views to supported layout archetypes)\n'
            '- User-Language Fidelity (`ui_locale`): detect the user\'s original language from `Confirmed Baseline Requirements` and lock `design_brief.ui_locale` '
            '(unless the user explicitly requests a different UI language). Require all user-facing UI labels, navigation, headings, buttons, form controls, empty states, '
            'and error messages to match `ui_locale` / the user\'s original language rather than defaulting to English because framework prompts are in English.\n'
            '- `"design_decisions"` (optional array): `{"id": "...", "topic": "...", "kind": "behavior" | "craft", "decision": "...", "rationale": "...", '
            '"satisfies_constraints": ["..."], "reference": "..."}` (`kind` defaults to `"behavior"`; `reference` optional)\n'
            '- `"verification_plan"` (optional array): `{"id": "...", "outcome": "...", "covers": ["..."], '
            '"layer": "unit" | "integration" | "browser" | "manual", "prunes_redundant": "..."}` (`prunes_redundant` optional). '
            'Behavior vs Craft Manhole-Cover rule: every `"behavior"` decision MUST appear in at least one `verification_plan` entry\'s `covers`; '
            '`"craft"` decisions may be covered by `verification_plan` OR governed by a declared `design_brief` and visual screenshot review gate, '
            "while lower-level checks already implied by stronger adopted invariants should be pruned.\n"
            '- `"requirement_coverage"` (optional array, recommended in `quality` mode): '
            '`{"requirement": "...", "entry_point": "...", "behavior_ids": ["..."], "verification_ids": ["..."]}` mapping every explicit baseline requirement '
            'to a discoverable user-facing `entry_point`, its governing `behavior_ids` (from `design_decisions`), and its `verification_ids` '
            '(from `verification_plan`) so no explicit baseline feature is silently dropped or demoted to an unexposed internal helper.\n'
            '- `"tasks"`: 1 independent verification test task (`role: "test"`, `kind: "verification"`, `deliver_to: "local"`) '
            'plus 1..4 adaptive parallel develop tasks (`role: "develop"`, `kind: "change"`, `deliver_to: "local"`), sized to real '
            "architectural seams without over-fragmentation. Every task must declare unique `task_id`, concise `goal`, "
            "`dependencies: []`, non-empty repository-relative pairwise-disjoint `owned_paths` (no overlaps, parent/child containment, "
            '`..`, or leading `/`), and optional `resource_policy: {"constraints": {"effort": "low" | "medium" | "high" | "xhigh" | "ultra" | "max"}}` '
            "(recommend `xhigh` or `ultra` for heavy user-facing UI/craft or intricate core workpacks so UI craftsmanship is never starved)."
        )
        if delivery_mode == "quality":
            catalogue_summary = _design_catalogue_summary(
                design_profile=design_profile,
                design_guidance=design_guidance,
            )
            catalogue_section = f"\n\nDesign Reference Catalogue:\n{catalogue_summary}" if catalogue_summary else ""
            if design_guidance:
                aesthetic_lead = (
                    "Honor the configured `Custom Design Guidance` verbatim without imposing conflicting built-in aesthetic prescriptions, "
                    "while applying structural HCI ergonomics and contract fidelity to propose concrete, high-value `design_brief`, "
                    "`design_decisions`, and `requirement_coverage` without contradicting baseline constraints. "
                )
            elif design_profile == "none":
                aesthetic_lead = (
                    "With `Design Profile` set to `none`, omit built-in aesthetic or stylistic prescriptions and focus strictly on "
                    "structural HCI ergonomics, contract fidelity, and requirement coverage when proposing `design_brief`, "
                    "`design_decisions`, and `requirement_coverage` without contradicting baseline constraints. "
                )
            else:
                aesthetic_lead = (
                    "Proactively apply established design systems, mature product exemplars, and HCI ergonomics to propose concrete, "
                    "high-value `design_brief`, `design_decisions`, and `requirement_coverage` that elevate usability and visual craft without contradicting baseline constraints. "
                    "Match visual identity, tactile materials, lighting, and surface hierarchy to the product's semantics and configured `Design Profile` "
                    "(never force flat neutral gray or ban crafted surfaces, gradients, or brand personality unless `neutral_utility` is requested). "
                )
            workpacks_block += (
                "\n\nExemplar-Driven Design Craftsmanship (`quality` mode):\n"
                + aesthetic_lead
                + "ONLY emit UI `design_brief` guidance when the confirmed baseline involves an interactive UI (omit for pure CLI/library/headless projects):\n"
                "- Ground interactive UIs in the Design Reference Catalogue: choose the best-fitting `layout_archetype`, select 2–3 named `exemplars` "
                "(stating explicit `borrow` principles and `adapt_or_reject` trade-offs), and specify coherent `tokens`, `responsive_rule` "
                "(preserving matching mobile DOM and visual reading order), and `anti_patterns`.\n"
                "- Map every explicit baseline requirement in `requirement_coverage` with its user-facing `entry_point`, `behavior_ids`, and `verification_ids` "
                "so required capabilities remain discoverable and explicitly verified.\n"
                '- Layer decisions cleanly with `"kind": "behavior"` vs `"kind": "craft"`: use `"behavior"` for functional invariants, API/data contracts, '
                "accessibility/reachability, zero-friction defaults/samples, and Return-to-Origin navigation continuity across multi-entry views; "
                'use `"craft"` for visual hierarchy, spatial balance, action-frequency tiering (primary-layer frequent actions vs on-demand secondary modals/drawers/popovers), typography, and interaction craft.\n'
                '- Explicit Anti-Handcuff Boundary: NEVER freeze or lock brittle visual layout micro-placements (such as sidebar geometry, rigid side-by-side arrangement guesses, permanent inline forms, or forced control styling) as `"behavior"` test contracts — freeze behavioral outcomes, shared API/data contracts, accessibility/reachability invariants, and a high-level `design_brief` so UI implementers can derive creative, requirement-grounded solutions and refine spacing and craft from real rendered screenshots. Keep `[B-UI]` test locator contracts interaction-archetype agnostic so they accommodate natural primary-layer actions and on-demand secondary modal/drawer flows.\n'
                "- Web Runtime Architecture: prefer normal live-server Web architecture verified via managed `ui_probe.server` — "
                "never downgrade frontend architecture to `file://` classic scripts solely to accommodate static HTML probing; "
                "read `docs/.agent/conventions/frontend.md` when present in the target repository and scope `viewports` to the confirmed baseline "
                "(e.g. desktop-only `1440x900` when mobile adaptation is out of scope, `1440x900,390x844` when responsive/mobile is in scope)."
                + catalogue_section
                + "\n\nTest-Pruning Directive (Counter Over-Defensive Test Bloat):\n"
                "Keep `verification_plan` lean and 1:1 traceable to confirmed baseline constraints and adopted `design_decisions`. "
                "Group equivalent inputs and failure variants into table-driven / parameterized cases instead of multiplying repetitive boilerplate tests, "
                "require a distinct failure signal per planned check, and document pruned redundant low-level checks via `prunes_redundant`."
            )
        else:
            workpacks_block += (
                "\n\nPrototype Mode Guidance (`prototype` mode):\n"
                "Select the simplest, minimal spec-compliant design that satisfies explicit baseline requirements without adding unrequested "
                "extra `design_decisions` or decorative complexity. Plan only the smallest focused `verification_plan` needed to prove explicit "
                "baseline constraints via concise table-driven cases.\n"
                "UI Visual Baseline (ONLY when the confirmed baseline includes a Web UI; omit for pure CLI/library/headless projects): "
                "maintain clear first-screen hierarchy, `:root` CSS custom properties with verified contrast, zero `0x0` interactive controls, "
                "responsive desktop (`1440x900`) + mobile (`390x844`) layouts with zero horizontal overflow, and normal live-server `ui_probe.server` architecture when applicable."
            )
        parts.append(workpacks_block)
    elif role == "test" and kind == "verification":
        test_guidance = (
            "Verification & Test-Pruning Discipline:\n"
            "Execute the frozen `verification_plan` 1:1 with clear traceability to confirmed baseline constraints and adopted design decisions. "
            "Actively counter over-testing and defensive boilerplate bloat: consolidate equivalent inputs and failure variants into table-driven / "
            "parameterized cases rather than writing N repetitive micro-tests, prune redundant low-level checks already guaranteed by stronger "
            "adopted invariants, and ensure every test case provides a distinct failure signal. Rigorously preserve real security boundaries, "
            "data integrity invariants, and core user journeys."
        )
        if delivery_mode == "prototype":
            test_guidance += " In `prototype` mode, keep the suite lean and focused strictly on explicit baseline constraints."
        parts.append(test_guidance)
    elif role == "develop" and kind == "change":
        if delivery_mode == "quality":
            if is_pure_backend:
                parts.append(
                    "Backend & Service Craftsmanship (`quality` mode):\n"
                    "- Enforce server-side invariants, input validation, and strict API/data contract fidelity across your owned paths.\n"
                    "- Maintain data persistence integrity, deterministic state transitions, and concurrency consistency without race conditions.\n"
                    "- Surface explicit, structured errors without silent fallbacks or unrequested over-engineering.\n"
                    "- No frontend or Web UI files are in scope for this workpack; focus exclusively on backend/service verification."
                )
            else:
                if design_guidance:
                    ui_guidance_lead = (
                        "For interactive UI work, follow the `Oracle Design Brief` and the configured `Custom Design Guidance` verbatim "
                        "without applying conflicting built-in aesthetic presets: "
                    )
                    ui_style_clause = ""
                elif design_profile == "none":
                    ui_guidance_lead = (
                        "For interactive UI work, follow the `Oracle Design Brief` (when present) and confirmed requirements without applying "
                        "built-in aesthetic presets, focusing strictly on structural ergonomics and contract fidelity: "
                    )
                    ui_style_clause = ""
                else:
                    ui_guidance_lead = (
                        "For interactive UI work, embody the `Oracle Design Brief` exemplars, tokens, and configured `Design Profile` "
                        "as a senior product designer and frontend engineer (honor requested surface craft, materials, warmth, or lighting "
                        "rather than flattening to sterile gray): "
                    )
                    ui_style_clause = (
                        "derive cohesive visual hierarchy, typography, surface craft, and control ergonomics creatively from the "
                        "confirmed requirements and mature design systems rather than mechanically copying fixed templates, "
                    )
                archetype = (
                    str(design_brief.get("layout_archetype", "")).strip()
                    if isinstance(design_brief, dict) and design_brief
                    else ""
                )
                hci_philosophy_clause = (
                    "apply complete HCI design philosophy—reserve primary canvas space for information browsing, scanning, and reading, "
                    "keep frequent direct actions immediately operable at the primary layer, place infrequent create, edit, or configure "
                    "flows in on-demand secondary layers (modals, drawers, or popovers) matched to workflow frequency, preserve "
                    "Return-to-Origin navigation continuity across multi-entry views (returning directly to the originating source view "
                    "with prior context intact), and ground layout ergonomics in Hick's Law, Fitts's Law, Gestalt grouping and whitespace "
                    "rhythm, and recognition over recall with immediate state feedback—"
                )
                if not archetype or archetype == "workbench":
                    ui_layout_clause = (
                        "balanced workflow-aligned spatial hierarchy with proximate primary actions (zero unnecessary scroll-back), "
                        + hci_philosophy_clause
                    )
                elif archetype in _CANVAS_FIRST_ARCHETYPES:
                    ui_layout_clause = (
                        "canvas-first & progressive disclosure spatial hierarchy tailored to data scanning and browsing, "
                        + hci_philosophy_clause
                    )
                else:
                    ui_layout_clause = (
                        "clear archetype-aligned visual hierarchy and ergonomic flow, "
                        + hci_philosophy_clause
                    )
                parts.append(
                    "Product Craftsmanship (`quality` mode):\n"
                    "Take full ownership of product craftsmanship and usability within your owned paths. Faithfully implement all adopted design decisions, "
                    "locked intent decisions, and `Requirement Coverage Map` entry points. "
                    + ui_guidance_lead
                    + "deliver zero-friction first use with ready-to-use defaults/samples, "
                    + ui_layout_clause
                    + ui_style_clause
                    + "and, when mobile/responsive viewports are in scope, matching DOM and visual reading order (`390x844`, never hoisting an empty preview "
                    "above primary inputs). "
                    "Support perceived responsiveness with immediate loading feedback during view changes, filtering, and refreshes. "
                    "Keep transitions non-blocking, avoid freezing the previous view, and avoid redundant serial requests. "
                    "User-Language Fidelity: all user-facing UI labels, navigation, headings, buttons, form labels, empty states, and error messages MUST match "
                    "`UI Locale` (`ui_locale`) in `Oracle Design Brief` (or the user's original language in `Confirmed Baseline Requirements` when omitted or `auto`) "
                    "rather than defaulting to English because framework prompts are written in English. "
                    "Keep normal live-server Web architecture compatible with managed `ui_probe.server` (never downgrade to `file://` classic scripts). "
                    "Read `docs/.agent/conventions/frontend.md` when present in the target repository, and scope `viewports` to the confirmed baseline "
                    "(e.g. desktop-only `1440x900` when mobile adaptation is out of scope, `1440x900,390x844` when responsive/mobile is in scope). "
                    "For fast interactive Web UI smoke verification (keep mock-data routes minimal—do NOT spend excessive turns building elaborate mock harnesses or fighting raw sandbox loopback Playwright/Chromium or ad-hoc `render.swift` scripts), "
                    "run `coco-ui-mock-preview --entry <html_path> [--mock-routes <mock.json>] --viewports <baseline_viewports> --audit --strict-ergonomics` "
                    "to render your UI in a real browser (routed through CoCo's managed preview bridge when sandboxed) "
                    "and inspect the sanitized PNG screenshots, console errors, and ergonomics telemetry directly. "
                    "Deliver clean, verified code to CoCo's managed `ui_probe.server`, which persists real screenshots for the configured viewports "
                    "(desktop `1440x900` and, when in scope, mobile `390x844`), "
                    "and inspect `Retry Visual Feedback` directly on polish or fix retries. "
                    "Avoid unrequested defensive boilerplate without contract backing."
                )
        else:
            proto_guidance = (
                "Prototype Delivery (`prototype` mode):\n"
                "Deliver a clean, minimal, lean, direct, and concise spec-compliant implementation within your owned paths. "
                "Satisfy explicit baseline requirements and locked contracts quickly without over-engineering or unrequested extras."
            )
            if not is_pure_backend:
                proto_guidance += (
                    " For any user-facing UI, match all labels, navigation, headings, buttons, empty states, and error messages "
                    "to `UI Locale` (`ui_locale`) or the user's original baseline language rather than defaulting to English."
                )
            parts.append(proto_guidance)
    retry = context.get("retry_context")
    if isinstance(retry, dict):
        scrubbed_retry = _scrub_json_obj(retry)
        if isinstance(scrubbed_retry, dict):
            ui_feedback = scrubbed_retry.get("ui_probe_feedback")
            if isinstance(ui_feedback, dict) and ui_feedback:
                rendered_feedback = _render_retry_visual_feedback(ui_feedback)
                if rendered_feedback:
                    parts.append(rendered_feedback)
            if is_readonly_analysis:
                retry_footer = (
                    "\nAddress the reported feedback directly in your final read-only response without writing files. "
                    "Do not repeat the prior failing output."
                )
            else:
                retry_footer = (
                    "\nInspect the bound worktree and fix the reported failure within the owned paths. "
                    "Produce the required Git changes for code or test delivery. Do not repeat the prior failing change."
                )
            parts.append("Retry Context\n" + json.dumps(scrubbed_retry, ensure_ascii=False, indent=2) + retry_footer)
    return "\n\n".join(parts)


def _build_resume_delta_prompt(
    context: dict,
    *,
    artifact_dir: Path | str | None = None,
) -> str:
    """Build a concise incremental prompt when retrying in an existing conversation."""
    task_id = str(context.get("task_id") or "").strip() or "unknown-task"
    parts = [f"Resume Delta Retry (Task: {task_id})"]
    owned = context.get("owned_paths") or []
    if owned:
        parts.append("Owned paths: " + ", ".join(str(item) for item in owned))

    retry = context.get("retry_context")
    if isinstance(retry, dict) and retry:
        raw_retry_json = json.dumps(retry, ensure_ascii=False)
        scrubbed_retry = _scrub_json_obj(retry)
        assert isinstance(scrubbed_retry, dict)
        is_large_retry = len(raw_retry_json) > _RETRY_CONTEXT_INLINE_MAX_CHARS

        retry_reason = scrubbed_retry.get("retry_reason")
        if isinstance(retry_reason, str) and retry_reason.strip():
            reason_clean = retry_reason.strip()
            if is_large_retry:
                reason_clean = _cap_inline_snippet(reason_clean, 300)
            parts.append("Retry Reason: " + reason_clean)
        prior_attempt = scrubbed_retry.get("prior_attempt_id")
        if isinstance(prior_attempt, str) and prior_attempt.strip():
            parts.append("Prior Attempt: " + prior_attempt.strip())
        ui_feedback = scrubbed_retry.get("ui_probe_feedback")
        if isinstance(ui_feedback, dict) and ui_feedback:
            rendered_feedback = _render_retry_visual_feedback(ui_feedback, compact=is_large_retry)
            if rendered_feedback:
                parts.append(rendered_feedback)

        if is_large_retry:
            keys_summary = ", ".join(sorted(str(k) for k in scrubbed_retry.keys()))
            if artifact_dir is not None:
                raw_aid = str(context.get("attempt_id") or "retry").strip()
                safe_aid = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_aid).strip(".-") or "retry"
                ref_name = f"retry-context-{safe_aid[:64]}.json"
                spilled_json = json.dumps(scrubbed_retry, ensure_ascii=False, indent=2) + "\n"
                ref_path = _write_private_reference_file(artifact_dir, ref_name, spilled_json)
                parts.append(
                    f"Retry Context Reference ({len(raw_retry_json)} chars; keys: {keys_summary}):\n"
                    f"- Read-only JSON file: {ref_path}\n"
                    "Inspect the reference file on demand if you need full failure details beyond the summary above."
                )
            else:
                parts.append(
                    f"Retry Context Summary ({len(raw_retry_json)} chars; keys: {keys_summary}; "
                    "omitted inline to keep resumed context focused)."
                )
        else:
            extra_retry = {
                k: v
                for k, v in scrubbed_retry.items()
                if k not in {"retry_reason", "prior_attempt_id", "resume_conversation_id", "ui_probe_feedback"}
                and v is not None
            }
            if extra_retry:
                parts.append(
                    "Additional Retry Context:\n"
                    + json.dumps(extra_retry, ensure_ascii=False, indent=2)
                )

    if _is_readonly_analysis(context):
        parts.append(
            "Instructions: You are resuming your prior read-only analysis conversation. "
            "Address only the reported delta feedback directly in your final response without writing files."
        )
    else:
        parts.append(
            "Instructions: You are resuming your prior conversation in the existing worktree. "
            "Apply the targeted fix within your owned paths (do not run `git commit`; CoCo Runner commits clean edits on exit). "
            "If this retry is a narrow copy, spacing, or styling tweak—or targeted screenshots are already attached above—"
            "apply the focused edit directly and exit for CoCo managed verification without rebuilding a full `coco-ui-mock-preview` harness."
        )
    return "\n\n".join(parts)


def _git_run(workspace: str, *args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", workspace, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="surrogateescape",
            env=_git_env(),
            timeout=10,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None


def _is_git_worktree(workspace: str) -> bool:
    result = _git_run(workspace, "rev-parse", "--is-inside-work-tree")
    return result is not None and result.returncode == 0 and result.stdout.strip() == "true"


def _git_common_dir(workspace: str) -> str | None:
    result = _git_run(workspace, "rev-parse", "--path-format=absolute", "--git-common-dir", "--git-dir")
    if result is not None and result.returncode == 0:
        lines = result.stdout.splitlines()
        if len(lines) == 2 and lines[0] != lines[1]:
            return lines[0]
    return None


def _git_head(workspace: str) -> str | None:
    result = _git_run(workspace, "rev-parse", "--verify", "HEAD^{commit}")
    if result is None or result.returncode != 0:
        return None
    head = result.stdout.strip()
    return head or None


def _is_cache_path(path: str) -> bool:
    parts = [part for part in path.split("/") if part]
    if not parts:
        return False
    return (any(part in {"__pycache__", ".pytest_cache"} for part in parts)
            or parts[-1] == ".DS_Store" or parts[-1].endswith((".pyc", ".pyo")))


def _requires_git_output(context: dict) -> bool:
    return (context.get("task_brief") or {}).get("kind") in {"change", "verification"}


def _detect_outputs(context: dict, *, head_before: str | None, text_output: str | None) -> list[dict]:
    if _is_readonly_analysis(context):
        if isinstance(text_output, str) and text_output.strip():
            object_ref = _put_object(context, text_output)
            return [{"kind": "object", "ref": object_ref}]
        return []
    workspace = context["workspace"]
    if _is_git_worktree(workspace):
        status = _git_run(workspace, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        if status is not None and status.returncode == 0 and any(
            entry and not (entry.startswith("?? ") and _is_cache_path(entry[3:]))
            for entry in status.stdout.split("\0")
        ):
            return [{"kind": "worktree_changes", "ref": "worktree"}]
        head_after = _git_head(workspace)
        baseline = (head_before
                    or (context.get("retry_context") or {}).get("worktree_head")
                    or (context.get("inputs") or {}).get("instruction_source_commit"))
        if head_after and baseline and head_after != baseline:
            return [{"kind": "git_commit", "ref": head_after}]
        if _requires_git_output(context):
            return []
    if isinstance(text_output, str) and text_output.strip():
        object_ref = _put_object(context, text_output)
        return [{"kind": "object", "ref": object_ref}]
    return []


def _record_outputs(context, result_path, outcome_path, adapter, head_before, text_output):
    if context.get("auxiliary") is True:
        if text_output is None or not text_output.strip():
            _write_empty_output(outcome_path, context, adapter, text_output)
            return 1
        # Only final assistant text goes through the Runner output channel.
        print(_scrub_secret_text(text_output, sensitive=context.get("_redactions", ()))[:262144])
        _write_json_atomic(outcome_path, {"status": "SUCCEEDED"})
        return 0
    outputs = _detect_outputs(context, head_before=head_before, text_output=text_output)
    if not outputs:
        _write_empty_output(outcome_path, context, adapter, text_output)
        return 1
    _write_result(result_path, context, outputs)
    return 0


def _write_empty_output(outcome_path: Path, context: dict, adapter: str, text_output: str | None) -> None:
    reason = f"{adapter} exited 0 without verifiable output"
    diagnostic_ref = None
    if _requires_git_output(context) and _is_git_worktree(context["workspace"]):
        reason = f"{adapter} exited 0: no_git_output"
        if isinstance(text_output, str) and text_output.strip():
            try:
                diagnostic_ref = _put_object(context, text_output)
            except (OSError, KeyError, ValueError, RuntimeError):
                pass  # The attempt still fails closed if the diagnostic cannot be stored.
        if diagnostic_ref:
            reason += f"; diagnostic_ref={diagnostic_ref}"
    _write_outcome(outcome_path, "RESULT_INVALID", reason, diagnostic_ref=diagnostic_ref)


_STDERR_RETAIN_LIMIT = 131072
_STREAM_CHUNK_BYTES = 16384


def _run_streamed(
    cmd: list[str],
    workspace: str,
    *,
    extra_env: dict[str, str] | None = None,
    on_stdout_line=None,
    quiet=False,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    stdout, stderr = [], []
    errors = []
    stop_event = Event()
    timed_out = Event()

    def forward(source, destination, lines, *, max_chars: int | None = None, on_line=None):
        retained = 0
        line_buf = ""
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            with source, selectors.DefaultSelector() as selector:
                fd = source.fileno()
                selector.register(fd, selectors.EVENT_READ)
                while True:
                    ready = selector.select(timeout=0.1)
                    if not ready:
                        if stop_event.is_set():
                            timed_out.set()
                            return
                        continue
                    chunk = os.read(fd, _STREAM_CHUNK_BYTES)
                    if not chunk:
                        tail = decoder.decode(b"", final=True)
                        if tail:
                            try:
                                if not quiet:
                                    destination.write(tail)
                                    destination.flush()
                            except OSError:
                                pass
                            if max_chars is None:
                                lines.append(tail)
                            elif retained < max_chars:
                                take = tail[: max_chars - retained]
                                lines.append(take)
                                retained += len(take)
                            if on_line is not None:
                                line_buf += tail
                        if on_line is not None and line_buf:
                            for raw_line in line_buf.splitlines():
                                try:
                                    on_line(raw_line)
                                except Exception:
                                    pass
                            line_buf = ""
                        return
                    text = decoder.decode(chunk, final=False)
                    if text:
                        try:
                            if not quiet:
                                destination.write(text)
                                destination.flush()
                        except OSError:
                            pass
                        if max_chars is None:
                            lines.append(text)
                        elif retained < max_chars:
                            take = text[: max_chars - retained]
                            lines.append(take)
                            retained += len(take)
                        if on_line is not None:
                            line_buf += text
                            while "\n" in line_buf:
                                raw_line, line_buf = line_buf.split("\n", 1)
                                try:
                                    on_line(raw_line.rstrip("\r"))
                                except Exception:
                                    pass
                    if stop_event.is_set():
                        timed_out.set()
                        return
        except (OSError, ValueError) as error:
            errors.append(error)

    child_env = _safe_env()
    if extra_env:
        for key, value in extra_env.items():
            if key not in _FORBIDDEN_CHILD_ENV:
                child_env[key] = value
    proc = subprocess.Popen(
        cmd,
        cwd=workspace,
        env=child_env,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout_reader = Thread(
        target=forward,
        args=(proc.stdout, sys.stdout, stdout),
        kwargs={"on_line": on_stdout_line},
        daemon=True,
    )
    stderr_reader = Thread(
        target=forward,
        args=(proc.stderr, sys.stderr, stderr),
        kwargs={"max_chars": _STDERR_RETAIN_LIMIT},
        daemon=True,
    )
    readers = (stdout_reader, stderr_reader)
    try:
        for reader in readers:
            reader.start()
        if input_text is not None:
            with suppress(BrokenPipeError), proc.stdin:
                proc.stdin.write(input_text.encode("utf-8"))
        returncode = proc.wait()
    except BaseException:
        stop_event.set()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        for reader in readers:
            if reader.is_alive():
                reader.join(timeout=1.0)
        raise
    deadline = time.monotonic() + 2.0
    for reader in readers:
        reader.join(timeout=max(0.0, deadline - time.monotonic()))
    if stdout_reader.is_alive() or stderr_reader.is_alive():
        stop_event.set()
        close_deadline = time.monotonic() + 0.5
        for reader in readers:
            if reader.is_alive():
                reader.join(timeout=max(0.0, close_deadline - time.monotonic()))
        raise TimeoutError("Subprocess output stream remained open after child exit")
    if timed_out.is_set():
        raise TimeoutError("Subprocess output stream timed out before EOF")
    if errors:
        raise errors[0]
    return subprocess.CompletedProcess(cmd, returncode, "".join(stdout), "".join(stderr))


def _extract_codex_error(event: dict) -> tuple[str | None, str]:
    err = event.get("error")
    reason = event.get("reason")
    code = None
    messages: list[str] = []
    for candidate in (err, reason, event):
        if isinstance(candidate, dict):
            for key in ("code", "type"):
                val = candidate.get(key)
                if key == "type" and candidate is event:
                    continue
                if isinstance(val, str) and val.strip() and code is None:
                    code = val.strip()
            msg = candidate.get("message")
            if isinstance(msg, str) and msg.strip():
                messages.append(msg.strip())
            nested = candidate.get("error")
            if isinstance(nested, dict):
                if isinstance(nested.get("code"), str) and code is None:
                    code = nested["code"]
                if isinstance(nested.get("message"), str) and nested["message"].strip():
                    messages.append(nested["message"].strip())
        elif isinstance(candidate, str) and candidate.strip():
            messages.append(candidate.strip())
    return code, "\n".join(messages)


def _json_object(line: str | bytes) -> dict | None:
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


class _StreamingProgress:
    def __init__(self, path: Path, adapter: str, model: str | None, effort: str | None, *, sensitive=()):
        self.path = path
        self.sensitive = sensitive
        self.metadata = {"adapter": adapter}
        for key, value in (("requested_model", model), ("requested_effort", effort)):
            if value and _scrub_secret_text(value, sensitive=self.sensitive) == value:
                self.metadata[key] = value
        self.reset()

    def reset(self):
        self.conversation_id = None
        self.step_index = 0
        self._last_delta_write = 0.0

    def observe(self, kind, state, conversation_id=None, *, throttle_seconds=0.0):
        self.conversation_id = _validate_progress_conversation_id(conversation_id) or self.conversation_id
        self.step_index += 1
        now = time.monotonic()
        if throttle_seconds > 0.0 and self._last_delta_write > 0.0 and (now - self._last_delta_write) < throttle_seconds:
            return
        if throttle_seconds > 0.0:
            self._last_delta_write = now
        payload = {**self.metadata, "updated_at": round(time.time(), 3),
                   "step_index": self.step_index, "step_type": kind.replace("/", "."), "step_state": state}
        if (self.conversation_id is not None
                and _scrub_secret_text(self.conversation_id, sensitive=self.sensitive) == self.conversation_id):
            payload["conversation_id"] = self.conversation_id
        with suppress(OSError):
            _write_json_atomic(self.path, payload)


@contextmanager
def _preview_bridge(context: dict):
    workspace = Path(context["workspace"])
    if (not _is_readonly_analysis(context) and context.get("role") == "develop"
            and (context.get("task_brief") or {}).get("kind") == "change"
            and not _is_pure_backend_develop_task(context) and workspace.is_dir()):
        from controller.ui_mock_preview import PreviewBridge

        with TemporaryDirectory(prefix="coco-preview-") as bridge_dir:
            bridge_path = Path(bridge_dir)
            os.chmod(bridge_path, 0o700)
            with PreviewBridge(workspace, bridge_path, max_requests=12):
                yield bridge_dir, {"COCO_PREVIEW_BRIDGE_DIR": bridge_dir}
    else:
        yield None, None


_CODEX_EXEC_STATES = {
    "thread.started": "INIT", "turn.started": "STARTED", "turn.completed": "COMPLETED",
    "turn.failed": "FAILED", "item.started": "STARTED", "item.updated": "RUNNING",
    "item.completed": "COMPLETED", "error": "ERROR",
}


def _select_final_codex_message(messages: list[tuple[str | None, str]]) -> str | None:
    valid = [(phase, text) for phase, text in messages if isinstance(text, str) and text.strip()]
    if not valid:
        return None
    for predicate in (
        lambda phase: phase == "final_answer",
        lambda phase: phase != "commentary",
    ):
        for phase, text in reversed(valid):
            if predicate(phase):
                return text
    return None


class _AppServerMessageCollector:
    def __init__(self) -> None:
        self.messages: dict[object, str] = {}
        self.phases: dict[object, str | None] = {}
        self._anon_seq = 0
        self._active_key: object | None = None

    @staticmethod
    def _norm_id(value: object) -> str | None:
        return value.strip() if isinstance(value, str) and value.strip() else None

    @staticmethod
    def _norm_phase(value: object) -> str | None:
        return value.strip().lower() if isinstance(value, str) and value.strip() else None

    def _promote_anon(self, target_key: str) -> None:
        if isinstance(self._active_key, tuple):
            anon_key = self._active_key
            anon_text = self.messages.pop(anon_key, "")
            anon_phase = self.phases.pop(anon_key, None)
            if anon_text:
                self.messages[target_key] = anon_text + self.messages.get(target_key, "")
            if anon_phase is not None:
                self.phases.setdefault(target_key, anon_phase)
            self._active_key = target_key

    def _mark_prior_unphased_commentary(self, *, exclude_key: object = None) -> None:
        for existing_key in set(self.messages) | set(self.phases):
            if existing_key != exclude_key and self.phases.get(existing_key) is None:
                self.phases[existing_key] = "commentary"

    def observe(self, method: str, params: dict) -> None:
        item = params.get("item")
        if method in ("item/started", "item/completed") and isinstance(item, dict):
            item_type = item.get("type")
            if item_type in ("agentMessage", "agent_message"):
                raw_key = self._norm_id(item.get("id")) or self._norm_id(params.get("itemId"))
                if method == "item/started":
                    if raw_key is None:
                        self._anon_seq += 1
                        key: object = ("_anon", self._anon_seq)
                    else:
                        key = raw_key
                    self._mark_prior_unphased_commentary(exclude_key=key)
                    self._active_key = key
                    if (phase := self._norm_phase(item.get("phase"))) is not None:
                        self.phases[key] = phase
                    if isinstance(item.get("text"), str) and item["text"].strip():
                        self.messages.setdefault(key, item["text"])
                else:
                    if raw_key is not None:
                        self._promote_anon(raw_key)
                        key = raw_key
                    elif self._active_key is not None:
                        key = self._active_key
                    else:
                        self._anon_seq += 1
                        key = ("_anon", self._anon_seq)
                    self._active_key = None
                    self._mark_prior_unphased_commentary(exclude_key=key)
                    if (phase := self._norm_phase(item.get("phase"))) is not None:
                        self.phases[key] = phase
                    raw_text = item.get("text")
                    text = raw_text if isinstance(raw_text, str) and raw_text.strip() else self.messages.get(key, "")
                    self.messages.pop(key, None)
                    if isinstance(text, str) and text.strip():
                        self.messages[key] = text
            else:
                if item_type not in ("reasoning", "userMessage", "user_message"):
                    self._mark_prior_unphased_commentary()
                self._active_key = None
        elif method == "item/agentMessage/delta" and isinstance(params.get("delta"), str):
            raw_key = self._norm_id(params.get("itemId"))
            if raw_key is not None:
                self._promote_anon(raw_key)
                key = raw_key
                self._active_key = raw_key
            else:
                if self._active_key is None:
                    self._anon_seq += 1
                    self._active_key = ("_anon", self._anon_seq)
                key = self._active_key
            self._mark_prior_unphased_commentary(exclude_key=key)
            self.messages[key] = self.messages.get(key, "") + params["delta"]

    def final_text(self) -> str | None:
        return _select_final_codex_message(
            [(self.phases.get(key), text) for key, text in self.messages.items()]
        )


def _run_codex_exec(
    context: dict,
    result_path: Path,
    outcome_path: Path,
    *,
    binary: str,
    model: str,
    effort: str,
    allow_nested_subagents: bool = False,
) -> int:
    oracle_text = _fetch_oracle(context)
    prompt = _build_prompt(
        context,
        oracle_text,
        allow_nested_subagents=allow_nested_subagents,
        artifact_dir=result_path.parent,
    )
    workspace = context["workspace"]
    is_readonly_analysis = _is_readonly_analysis(context)
    auxiliary = context.get("auxiliary") is True
    head_before = None if auxiliary or is_readonly_analysis else (_git_head(workspace) if _is_git_worktree(workspace) else None)

    cmd = [binary, "exec", "--json"]
    if not allow_nested_subagents:
        cmd.extend(["--disable", "multi_agent"])
    if model:
        cmd.extend(["-m", model])
    normalized_effort = _normalize_codex_effort(effort)
    if normalized_effort:
        cmd.extend(["-c", f'model_reasoning_effort="{normalized_effort}"'])
    sandbox_mode = "read-only" if is_readonly_analysis else "workspace-write"
    progress = _StreamingProgress(result_path.parent / "progress.json", "codex_exec", model, effort,
                                  sensitive=context.get("_redactions", ()))

    def on_stdout_line(line):
        event = _json_object(line) or {}
        kind = event.get("type")
        if isinstance(kind, str) and kind in _CODEX_EXEC_STATES:
            thread_id = event.get("thread_id") if kind == "thread.started" else None
            progress.observe(kind, _CODEX_EXEC_STATES[kind], thread_id)

    if auxiliary:
        cmd = _managed_args("codex_exec", context, binary, model, effort)
        completed = _run_streamed(cmd, workspace, on_stdout_line=on_stdout_line, quiet=True, input_text=prompt)
    else:
        with _preview_bridge(context) as (bridge_dir, env):
            cmd.extend(["--sandbox", sandbox_mode])
            if bridge_dir:
                cmd.extend(["--add-dir", bridge_dir])
            cmd.extend(["-C", workspace, prompt])
            completed = _run_streamed(cmd, workspace, extra_env=env, on_stdout_line=on_stdout_line)

    turn_completed = False
    turn_failed = False
    classified: str | None = None
    collector = _AppServerMessageCollector()

    for line in completed.stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "turn.completed":
            turn_completed = True
        elif kind == "item.started":
            collector.observe("item/started", event)
        elif kind == "item.completed":
            collector.observe("item/completed", event)
        if kind in {"turn.failed", "error"} or event.get("error"):
            if kind == "turn.failed":
                turn_failed = True
            code, msg = _extract_codex_error(event)
            detected = _classify_failure(code=code, text=msg)
            if detected and classified is None:
                classified = detected

    if completed.returncode != 0:
        if classified is None:
            classified = _classify_failure(text=completed.stderr + "\n" + completed.stdout)
        _write_outcome(outcome_path, classified or "EXECUTION_FAILED", f"codex_exec exited with status {completed.returncode}")
        return completed.returncode if completed.returncode > 0 else 1

    if turn_failed or classified in {"RESOURCE_AUTH", "RESOURCE_TRANSIENT", "PERMISSION_BLOCKED"}:
        _write_outcome(outcome_path, classified or "EXECUTION_FAILED", "codex_exec reported a blocking failure event")
        return 1

    if not turn_completed:
        _write_outcome(outcome_path, "RESULT_INVALID", "codex_exec exited 0 without turn.completed")
        return 1

    text_output = collector.final_text()
    return _record_outputs(context, result_path, outcome_path, "codex_exec", head_before, text_output)


def _app_server_messages(proc, stderr: bytearray):
    pending = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        selector.register(proc.stderr, selectors.EVENT_READ)
        while selector.get_map():
            ready = selector.select(timeout=0.1)
            if not ready and proc.poll() is not None:
                break
            for key, _ in ready:
                chunk = os.read(key.fd, _STREAM_CHUNK_BYTES)
                if not chunk:
                    selector.unregister(key.fd)
                if key.fileobj is proc.stderr:
                    stderr.extend(chunk[:max(0, _STDERR_RETAIN_LIMIT - len(stderr))])
                    continue
                pending.extend(chunk)
                while (end := pending.find(b"\n")) >= 0:
                    line = bytes(pending[:end])
                    del pending[:end + 1]
                    if message := _json_object(line):
                        yield message
    if pending and (message := _json_object(bytes(pending))):
        yield message


def _run_codex_app_server(
    context: dict,
    result_path: Path,
    outcome_path: Path,
    *,
    binary: str,
    model: str | None = None,
    effort: str | None = None,
) -> int:
    workspace = context["workspace"]
    readonly = _is_readonly_analysis(context)
    auxiliary = context.get("auxiliary") is True
    head_before = None if auxiliary or readonly else _git_head(workspace)
    resume_id = _retry_conversation_id(context)
    progress = _StreamingProgress(result_path.parent / "progress.json", "codex_app_server", model, effort,
                                  sensitive=context.get("_redactions", ()))
    request_id = 0
    thread_id = None
    turn_id = None
    completed_turn = None
    turn_error = None
    collector = _AppServerMessageCollector()
    stderr = bytearray()

    def send(**message):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode("utf-8") + b"\n")
        proc.stdin.flush()

    def observe(message):
        nonlocal completed_turn, turn_id, turn_error
        method = message.get("method")
        params = message.get("params")
        if not isinstance(params, dict) or params.get("threadId", thread_id) != thread_id:
            return
        turn = params.get("turn")
        turn = turn if isinstance(turn, dict) else {}
        event_turn_id = turn.get("id") or params.get("turnId")
        if turn_id and event_turn_id and event_turn_id != turn_id:
            return
        if method == "turn/started":
            turn_id = event_turn_id or turn_id
            progress.observe(method, "STARTED")
        elif method == "turn/completed":
            completed_turn = turn or params
            status = "COMPLETED" if completed_turn.get("status") == "completed" else "FAILED"
            progress.observe(method, status)
        elif method in ("item/started", "item/completed", "item/agentMessage/delta"):
            progress.observe(
                method,
                "COMPLETED" if method == "item/completed" else "RUNNING",
                throttle_seconds=0.5 if method == "item/agentMessage/delta" else 0.0,
            )
            collector.observe(method, params)
        elif method == "error" and params.get("willRetry") is not True:
            turn_error = params

    def request(method, params, *, on_notification=None):
        nonlocal request_id
        request_id += 1
        send(id=request_id, method=method, params=params)
        for message in messages:
            if "method" not in message and message.get("id") == request_id:
                return message
            if on_notification is not None:
                on_notification(message)
        raise EOFError("app-server closed before its response")

    def handle_turn_message(message):
        if "id" in message and "method" in message:
            send(id=message["id"], error={"code": -32601, "message": "Unsupported server request"})
        else:
            observe(message)

    def buffer_turn_message(message):
        if "id" in message and "method" in message:
            handle_turn_message(message)
        else:
            early_notifications.append(message)

    failure = None
    failure_reason = "codex_app_server protocol failed"
    with _preview_bridge(context) as (bridge_dir, bridge_env):
        child_env = _safe_env(_SAFE_ENV_KEYS | {"CODEX_HOME"})
        child_env.update(bridge_env or {})
        cmd = (_managed_args("codex_app_server", context, binary, model, effort)
               if auxiliary else [binary, "app-server", "--stdio"])
        proc = subprocess.Popen(
            cmd, cwd=workspace, env=child_env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        messages = _app_server_messages(proc, stderr)
        try:
            response = request("initialize", {"clientInfo": {"name": "vscode", "version": "1.0.0"}})
            if "error" not in response:
                send(method="initialized", params={})
                roots = None
                if not readonly:
                    roots = [str(workspace)]
                    roots.extend(path for path in (_git_common_dir(workspace), bridge_dir) if path)
                if resume_id:
                    resume_params = {
                        "threadId": resume_id,
                        "cwd": str(workspace),
                        "approvalPolicy": "never",
                        "sandbox": "read-only" if readonly else "workspace-write",
                    }
                    if model:
                        resume_params["model"] = model
                    if roots is not None:
                        resume_params["runtimeWorkspaceRoots"] = roots
                    response = request("thread/resume", resume_params)
                    if "error" in response:
                        resume_id = None
                if not resume_id:
                    params = {"cwd": str(workspace), "approvalPolicy": "never", "ephemeral": False,
                              "sandbox": "read-only" if readonly else "workspace-write",
                              "persistExtendedHistory": True}
                    if model:
                        params["model"] = model
                    if roots is not None:
                        params["runtimeWorkspaceRoots"] = roots
                    response = request("thread/start", params)
            thread_result = response.get("result") or {}
            if isinstance(thread_result, dict):
                thread = thread_result.get("thread")
                thread_id = (thread.get("id") if isinstance(thread, dict) else None) or thread_result.get("threadId")
            if "error" not in response and _validate_resume_conversation_id(thread_id):
                progress.observe("thread/resume" if resume_id else "thread/start", "INIT", thread_id)
                prompt = (_build_resume_delta_prompt(context, artifact_dir=result_path.parent) if resume_id
                          else _build_prompt(context, _fetch_oracle(context), artifact_dir=result_path.parent))
                params = {"threadId": thread_id, "input": [{"type": "text", "text": prompt}]}
                if auxiliary:
                    params["input"].extend({"type": "localImage", "path": path}
                                           for path in context["attachment_paths"] if _image_attachment(path))
                if model:
                    params["model"] = model
                if roots is not None:
                    params["runtimeWorkspaceRoots"] = roots
                if normalized_effort := _normalize_codex_effort(effort):
                    params["effort"] = normalized_effort
                early_notifications = []
                response = request("turn/start", params, on_notification=buffer_turn_message)
                if "error" not in response:
                    turn_result = response.get("result")
                    if isinstance(turn_result, dict):
                        turn = turn_result.get("turn")
                        turn_id = (turn.get("id") if isinstance(turn, dict) else None) or turn_result.get("turnId")
                    for notification in early_notifications:
                        observe(notification)
                    while completed_turn is None and (message := next(messages, None)) is not None:
                        handle_turn_message(message)
            if "error" in response:
                failure = response
        except (EOFError, BrokenPipeError):
            failure_reason = "codex_app_server exited without turn/completed"
        finally:
            messages.close()
            with suppress(OSError):
                proc.stdin.close()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            _kill_probe_group(proc.pid)
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()

    if failure is not None or not completed_turn or completed_turn.get("status") != "completed":
        codes, details = [], []
        for source in (failure, completed_turn, turn_error):
            if isinstance(source, dict):
                c, d = _extract_codex_error(source)
                if c:
                    codes.append(c)
                if d:
                    details.append(d)
        code = codes[0] if codes else None
        detail = "\n".join(details)
        classified = _classify_failure(code=code, text=detail + "\n" + stderr.decode("utf-8", errors="replace"))
        if completed_turn is not None:
            failure_reason = "codex_app_server reported an unsuccessful turn/completed"
        elif failure is None:
            failure_reason = "codex_app_server exited without turn/completed"
        _write_outcome(outcome_path, classified or "EXECUTION_FAILED", failure_reason)
        return 1

    text_output = collector.final_text()
    return _record_outputs(context, result_path, outcome_path, "codex_app_server", head_before, text_output)


def _unwrap_agy_event(obj: dict) -> tuple[bool, dict]:
    ev_kind = obj.get("event")
    if isinstance(ev_kind, str) and ev_kind == "result" and isinstance(obj.get("result"), dict):
        unwrapped = dict(obj["result"])
        if not unwrapped.get("conversation_id") and isinstance(obj.get("conversation_id"), str):
            unwrapped["conversation_id"] = obj["conversation_id"]
        return True, unwrapped
    return False, obj


def _parse_agy_json_event(stdout: str) -> dict | None:
    stripped = stdout.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        is_wrapped, unwrapped = _unwrap_agy_event(parsed)
        if is_wrapped:
            return unwrapped
        ev_kind = parsed.get("event")
        if isinstance(ev_kind, str) and ev_kind in {"init", "step_update"} and not any(
            key in parsed for key in ("status", "response", "error")
        ):
            return None
        return parsed
    last_result: dict | None = None
    last_flat_terminal: dict | None = None
    last_dict: dict | None = None
    for line in stdout.splitlines():
        candidate = line.strip()
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        is_wrapped, unwrapped = _unwrap_agy_event(obj)
        if is_wrapped:
            last_result = unwrapped
        else:
            ev_kind = obj.get("event")
            if not (isinstance(ev_kind, str) and ev_kind in {"init", "step_update"}):
                if any(key in obj for key in ("status", "response", "error")):
                    last_flat_terminal = obj
                last_dict = obj
    return last_result if last_result is not None else (last_flat_terminal if last_flat_terminal is not None else last_dict)


def _validate_progress_conversation_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not _PROGRESS_CONV_ID_RE.fullmatch(cleaned):
        return None
    if _PROGRESS_SECRET_RE.search(cleaned):
        return None
    from controller.runner import redact_text

    if redact_text(cleaned) != cleaned:
        return None
    return cleaned


def _validate_progress_step_type(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not _PROGRESS_STEP_TYPE_RE.fullmatch(cleaned):
        return None
    base = cleaned.lower().removeprefix("cortex_step_type_")
    if base not in _PROGRESS_ALLOWED_STEP_TYPES:
        return None
    return cleaned


def _validate_progress_step_state(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().upper().removeprefix("CORTEX_STEP_STATUS_")
    if cleaned not in _PROGRESS_ALLOWED_STEP_STATES:
        return None
    return cleaned


def _update_agy_progress_from_line(raw_line: str, state: dict[str, object], progress_path: Path, *, sensitive=()) -> None:
    stripped = raw_line.strip()
    if not stripped or not stripped.startswith("{"):
        return
    try:
        obj = json.loads(stripped)
    except ValueError:
        return
    if not isinstance(obj, dict):
        return
    ev = obj.get("event")
    if not isinstance(ev, str) or ev not in {"init", "step_update", "result"}:
        return

    conv = _validate_progress_conversation_id(obj.get("conversation_id"))
    if ev == "result" and isinstance(obj.get("result"), dict):
        inner = obj["result"]
        conv = _validate_progress_conversation_id(inner.get("conversation_id")) or conv
        if conv is not None:
            state["conversation_id"] = conv
        res_status = _validate_progress_step_state(inner.get("status"))
        if res_status is not None:
            state["step_state"] = res_status
        if state.get("step_type") is None:
            state["step_type"] = "RESULT"
    elif ev == "init":
        if conv is not None:
            state["conversation_id"] = conv
        if state.get("step_state") is None:
            state["step_state"] = "INIT"
    elif ev == "step_update":
        if conv is not None:
            state["conversation_id"] = conv
        step_obj = obj.get("step") if isinstance(obj.get("step"), dict) else {}
        raw_idx = obj.get("step_index")
        if raw_idx is None:
            raw_idx = step_obj.get("index", step_obj.get("step_index"))
        if type(raw_idx) is int and 0 <= raw_idx <= 1_000_000:
            state["step_index"] = raw_idx
        step_type = (
            _validate_progress_step_type(obj.get("step_type"))
            or _validate_progress_step_type(step_obj.get("type"))
            or _validate_progress_step_type(step_obj.get("step_type"))
        )
        if step_type is not None:
            state["step_type"] = step_type
        step_state = (
            _validate_progress_step_state(obj.get("step_state"))
            or _validate_progress_step_state(step_obj.get("state"))
            or _validate_progress_step_state(step_obj.get("status"))
            or _validate_progress_step_state(obj.get("state"))
            or _validate_progress_step_state(obj.get("status"))
        )
        if step_state is not None:
            state["step_state"] = step_state

    adapter = state.get("adapter")
    if not isinstance(adapter, str) or adapter not in ADAPTERS:
        adapter = "agy_exec"
    updated_at = round(time.time(), 3)
    if not (isinstance(updated_at, float) and math.isfinite(updated_at) and updated_at > 0):
        return
    state["updated_at"] = updated_at

    sanitized: dict[str, object] = {
        "adapter": adapter,
        "updated_at": updated_at,
    }
    valid_conv = _validate_progress_conversation_id(state.get("conversation_id"))
    if valid_conv is not None and _scrub_secret_text(valid_conv, sensitive=sensitive) == valid_conv:
        sanitized["conversation_id"] = valid_conv
    valid_idx = state.get("step_index")
    if type(valid_idx) is int and 0 <= valid_idx <= 1_000_000:
        sanitized["step_index"] = valid_idx
    valid_type = _validate_progress_step_type(state.get("step_type"))
    if valid_type is not None:
        sanitized["step_type"] = valid_type
    valid_state = _validate_progress_step_state(state.get("step_state"))
    if valid_state is not None:
        sanitized["step_state"] = valid_state

    try:
        _write_json_atomic(progress_path, sanitized)
    except OSError:
        pass


def _validate_resume_conversation_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    if not _RESUME_CONV_ID_RE.fullmatch(value):
        return None
    return value


def _retry_conversation_id(context: dict) -> str | None:
    return _validate_resume_conversation_id(
        (context.get("inputs") or {}).get("resume_conversation_id")
        or (context.get("retry_context") or {}).get("resume_conversation_id")
    )


def _run_agy_exec(
    context: dict,
    result_path: Path,
    outcome_path: Path,
    *,
    binary: str,
    model: str,
    effort: str,
) -> int:
    artifact_dir = result_path.parent
    workspace = context["workspace"]
    is_readonly_analysis = _is_readonly_analysis(context)
    auxiliary = context.get("auxiliary") is True
    head_before = None if auxiliary or is_readonly_analysis else (_git_head(workspace) if _is_git_worktree(workspace) else None)

    normalized_effort = _normalize_agy_effort(effort)
    normalized_model = _align_agy_model_effort(_normalize_agy_model(model), normalized_effort)

    base_cmd = [binary]
    if normalized_model:
        base_cmd.extend(["--model", normalized_model])
    if normalized_effort and not _AGY_MODEL_EFFORT_SUFFIX_RE.match(normalized_model):
        base_cmd.extend(["--effort", normalized_effort])
    base_cmd.extend(["--output-format", "stream-json", "--disable-slash-commands"])
    if is_readonly_analysis:
        base_cmd.extend(["--mode", "plan", "--sandbox"])
    else:
        base_cmd.extend(["--dangerously-skip-permissions", "--sandbox"])

    retry_ctx = context.get("retry_context")
    raw_resume_id = retry_ctx.get("resume_conversation_id") if isinstance(retry_ctx, dict) else None
    resume_id = _validate_resume_conversation_id(raw_resume_id)

    full_prompt_cache: list[str] = []
    delta_prompt_cache: list[str] = []

    def _get_prompt(active_resume_id: str | None) -> str:
        if active_resume_id is not None:
            if not delta_prompt_cache:
                delta_prompt_cache.append(_build_resume_delta_prompt(context, artifact_dir=artifact_dir))
            return delta_prompt_cache[0]
        if not full_prompt_cache:
            oracle_text = _fetch_oracle(context)
            full_prompt_cache.append(_build_prompt(context, oracle_text, artifact_dir=artifact_dir))
        return full_prompt_cache[0]

    progress_path = result_path.parent / "progress.json"

    def _fresh_progress_state() -> dict[str, object]:
        return {
            "adapter": "agy_exec",
            "conversation_id": None,
            "step_index": None,
            "step_type": None,
            "step_state": None,
            "updated_at": None,
        }

    progress_state = _fresh_progress_state()

    def _on_agy_line(line: str) -> None:
        _update_agy_progress_from_line(line, progress_state, progress_path, sensitive=context.get("_redactions", ()))

    def _build_cmd(active_resume_id: str | None, bridge_path: Path | None) -> list[str]:
        cmd = list(base_cmd)
        if active_resume_id is not None:
            cmd.extend(["--resume", active_resume_id])
        if bridge_path is not None:
            cmd.extend(["--add-dir", str(bridge_path)])
        cmd.extend(["-p", _get_prompt(active_resume_id)])
        return cmd

    def _invoke(
        active_resume_id: str | None,
        bridge_path: Path | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], dict | None]:
        cmd = (_managed_args("agy_exec", context, binary, model, effort)
               if auxiliary else _build_cmd(active_resume_id, bridge_path))
        extra_env = {"COCO_PREVIEW_BRIDGE_DIR": str(bridge_path)} if bridge_path is not None else None
        proc_res = _run_streamed(cmd, workspace, extra_env=extra_env, on_stdout_line=_on_agy_line, quiet=auxiliary)
        return proc_res, _parse_agy_json_event(proc_res.stdout)

    def _has_valid_result_event(parsed_event: dict | None) -> bool:
        return (
            isinstance(parsed_event, dict)
            and isinstance(parsed_event.get("status"), str)
            and bool(parsed_event["status"].strip())
        )

    def _run_with_optional_resume(bridge_path: Path | None = None) -> tuple[subprocess.CompletedProcess[str], dict | None]:
        proc_res, parsed_event = _invoke(resume_id, bridge_path)
        if resume_id is not None and (proc_res.returncode != 0 or not _has_valid_result_event(parsed_event)):
            progress_state.clear()
            progress_state.update(_fresh_progress_state())
            try:
                progress_path.unlink()
            except OSError:
                pass
            proc_res, parsed_event = _invoke(None, bridge_path)
        return proc_res, parsed_event

    with _preview_bridge(context) as (bridge_dir, _):
        completed, event = _run_with_optional_resume(Path(bridge_dir) if bridge_dir else None)

    classified: str | None = None
    msg = ""
    if event is not None and (completed.returncode != 0 or event.get("status") != "SUCCESS" or event.get("error")):
        code, msg = _extract_codex_error(event)
        classified = _classify_failure(code=code, text=msg)

    if completed.returncode != 0:
        if classified is None:
            classified = _classify_failure(text=completed.stderr + "\n" + completed.stdout)
        detail = msg or next((line for line in completed.stderr.splitlines() if line.strip()), "")
        detail = _scrub_secret_text(" ".join(detail.split()))
        reason = f"agy_exec exited with status {completed.returncode}"
        if detail and not auxiliary:
            reason = f"{reason}: {detail[:240]}"[:280].rstrip()
        _write_outcome(
            outcome_path,
            classified or "EXECUTION_FAILED",
            reason,
        )
        return completed.returncode if completed.returncode > 0 else 1

    if event is None:
        _write_outcome(outcome_path, "RESULT_INVALID", "agy_exec exited 0 without valid JSON result")
        return 1

    if event.get("status") != "SUCCESS" or event.get("error"):
        if classified is None:
            classified = _classify_failure(text=completed.stderr + "\n" + completed.stdout)
        reason = "agy_exec reported an error payload" if event.get("error") else "agy_exec reported non-SUCCESS status"
        if not auxiliary and not event.get("error"):
            reason += f": {event.get('status')!r}"
        _write_outcome(
            outcome_path,
            classified or ("EXECUTION_FAILED" if event.get("error") else "RESULT_INVALID"),
            reason,
        )
        return 1

    raw_response = event.get("response")
    text_output = raw_response if isinstance(raw_response, str) and raw_response.strip() else None
    return _record_outputs(context, result_path, outcome_path, "agy_exec", head_before, text_output)


def _parse_dsh_headless_stream(stdout: str):
    from controller import dsh_headless

    terminal = dsh_headless.Terminal()
    reason = {}
    text_chunks: list[str] = []
    for line in stdout.splitlines(keepends=True):
        terminal.observe(line.encode("utf-8"))
        if not terminal.valid:
            break
        event = _json_object(line) or {}
        kind = event.get("type")
        if kind == "text":
            chunk = event.get("text") if isinstance(event.get("text"), str) else event.get("content")
            if isinstance(chunk, str):
                text_chunks.append(chunk)
        elif kind in {"tool_call", "tool_result"}:
            text_chunks.clear()
        elif kind == "final" and isinstance(event.get("reason"), dict):
            reason = event["reason"]
    joined = "".join(text_chunks)
    return terminal, reason, (joined if joined.strip() else None)


def _run_dsh_headless(
    context: dict,
    result_path: Path,
    outcome_path: Path,
    *,
    binary: str,
    model: str | None = None,
    effort: str | None = None,
) -> int:
    from controller import dsh_headless

    workspace = context["workspace"]
    readonly = _is_readonly_analysis(context)
    auxiliary = context.get("auxiliary") is True
    head_before = None if auxiliary or readonly else _git_head(workspace)
    sandbox = "read-only" if readonly else "workspace-write"
    base_cmd = [binary, "--profile", "headless", "--json", "--permission-mode", sandbox, "--approval-policy", "never"]
    if not auxiliary and (git_dir := _git_common_dir(workspace)):
        base_cmd.extend(["--add-dir", git_dir])

    progress = _StreamingProgress(result_path.parent / "progress.json", "dsh_headless", model, effort,
                                  sensitive=context.get("_redactions", ()))
    states = {"session": "INIT", "status": "RUNNING", "thinking": "RUNNING", "tool_call": "STARTED",
              "tool_result": "COMPLETED", "text": "RUNNING", "final": "FAILED"}

    def on_stdout_line(line):
        event = _json_object(line) or {}
        kind = event.get("type")
        if not isinstance(kind, str) or kind not in states:
            return
        conversation_id = event.get("sessionId")
        if kind != "session" and conversation_id is not None and conversation_id != progress.conversation_id:
            return
        state = states[kind]
        if kind == "status":
            state = _validate_progress_step_state(event.get("status")) or state
        elif kind == "final" and isinstance(event.get("reason"), dict) and event["reason"].get("kind") == "completed":
            state = "COMPLETED"
        progress.observe(kind, state, conversation_id if kind == "session" else None)

    def invoke(resume_id, env):
        cmd = list(base_cmd)
        if resume_id:
            cmd.extend(["--session-id", resume_id])
            prompt = _build_resume_delta_prompt(context, artifact_dir=result_path.parent)
        else:
            prompt = _build_prompt(context, _fetch_oracle(context), artifact_dir=result_path.parent)
        cmd = _managed_args("dsh_headless", context, binary, model, effort) if auxiliary else [*cmd, prompt]
        completed = _run_streamed(cmd, workspace, extra_env=env, on_stdout_line=on_stdout_line, quiet=auxiliary)
        terminal, reason, final_text = _parse_dsh_headless_stream(completed.stdout)
        return completed, terminal, reason, final_text

    with _preview_bridge(context) as (bridge_dir, env):
        if bridge_dir:
            base_cmd.extend(["--add-dir", bridge_dir])
        if "DSH_HOME" in os.environ:
            env = {**(env or {}), "DSH_HOME": os.environ["DSH_HOME"]}
        resume_id = _retry_conversation_id(context)
        completed, terminal, reason, text_output = invoke(resume_id, env)
        if resume_id and (completed.returncode != 0 or not terminal.valid or not terminal.final
                          or reason.get("kind") != "completed"):
            progress.reset()
            with suppress(FileNotFoundError):
                progress.path.unlink()
            completed, terminal, reason, text_output = invoke(None, env)

    code, message = _extract_codex_error(reason) if reason.get("kind") == "error" else (None, "")
    classified = _classify_failure(code=code, text=message) or (terminal.failure if terminal.valid else None)

    if completed.returncode != 0:
        if classified is None:
            classified = _classify_failure(text=completed.stderr + "\n" + completed.stdout)
        first_line = next((line for line in (message + "\n" + completed.stderr).splitlines() if line.strip()), "")
        sensitive = tuple(os.fsencode(value) for key, value in os.environ.items()
                          if key in {"COCO_TOKEN", "ANTIGRAVITY_CSRF_TOKEN"} or key.endswith("_API_KEY"))
        detail = " ".join(_scrub_secret_text(first_line, sensitive=sensitive).split())
        summary = f"dsh_headless exited with status {completed.returncode}"
        if detail and not auxiliary:
            summary = f"{summary}: {detail}"
        summary = summary[:240].rstrip()
        _write_outcome(outcome_path, classified or "EXECUTION_FAILED", summary)
        return completed.returncode if completed.returncode > 0 else 1

    if reason.get("kind") == "error":
        _write_outcome(outcome_path, classified or "EXECUTION_FAILED", "dsh_headless reported final error")
        return 1

    if not (terminal.valid and terminal.final and reason.get("kind") == "completed"):
        _write_outcome(outcome_path, "RESULT_INVALID", "dsh_headless exited 0 without completed final event")
        return 1

    return _record_outputs(context, result_path, outcome_path, "dsh_headless", head_before, text_output)


def _run_stdio_file(
    context: dict,
    result_path: Path,
    outcome_path: Path,
    *,
    command: list[str],
) -> int:
    oracle_text = _fetch_oracle(context)
    stdin_text = (
        f"{context['goal']}\n\nReviewed Oracle:\n{oracle_text}\n"
        if oracle_text is not None
        else str(context["goal"])
    )
    completed = subprocess.run(
        command,
        input=stdin_text,
        cwd=context["workspace"],
        env=_safe_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.stderr:
        sys.stderr.write(completed.stderr)
        sys.stderr.flush()
    if completed.returncode != 0:
        _write_outcome(outcome_path, "EXECUTION_FAILED", f"stdio_file exited with status {completed.returncode}")
        return completed.returncode if completed.returncode > 0 else 1
    if not completed.stdout.strip():
        _write_outcome(outcome_path, "RESULT_INVALID", "stdio_file produced empty stdout")
        return 1

    object_ref = _put_object(context, completed.stdout)
    _write_result(result_path, context, [{"kind": "object", "ref": object_ref}])
    return 0


def _exit_on_sigterm(signum, _frame):
    # The app-server owns a separate process group. Unwind the driver to reap it.
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw:
        sep = raw.index("--")
        head, passthrough = raw[:sep], raw[sep + 1:]
    else:
        head, passthrough = raw, []

    parser = argparse.ArgumentParser(description="CoCo built-in CLI harness adapter driver")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--adapter", required=True, choices=sorted(ADAPTERS))
    run_parser.add_argument("--binary", default="")
    run_parser.add_argument("--model", default="")
    run_parser.add_argument("--effort")
    run_parser.add_argument("--allow-nested-subagents", action="store_true", default=False)
    args = parser.parse_args(head)

    context_path = Path(os.environ["COCO_CONTEXT_PATH"])
    result_path = Path(os.environ["COCO_RESULT_PATH"])
    outcome_path = result_path.parent / "adapter-outcome.json"

    try:
        context = json.loads(context_path.read_text(encoding="utf-8"))
        if args.adapter == "codex_exec":
            return _run_codex_exec(
                context,
                result_path,
                outcome_path,
                binary=args.binary or "codex",
                model=args.model,
                effort=args.effort if args.effort is not None else "medium",
                allow_nested_subagents=args.allow_nested_subagents,
            )
        if args.adapter == "dsh_headless":
            return _run_dsh_headless(
                context,
                result_path,
                outcome_path,
                binary=args.binary or "dsh",
                model=args.model,
                effort=args.effort,
            )
        if args.adapter == "codex_app_server":
            previous_handler = signal.signal(signal.SIGTERM, _exit_on_sigterm)
            try:
                return _run_codex_app_server(
                    context,
                    result_path,
                    outcome_path,
                    binary=args.binary or "codex",
                    model=args.model,
                    effort=args.effort,
                )
            finally:
                signal.signal(signal.SIGTERM, previous_handler)
        if args.adapter == "agy_exec":
            return _run_agy_exec(
                context,
                result_path,
                outcome_path,
                binary=args.binary or "agy",
                model=args.model,
                effort=args.effort if args.effort is not None else "medium",
            )
        if not passthrough:
            _write_outcome(outcome_path, "EXECUTION_FAILED", "stdio_file adapter requires a child command")
            return 2
        return _run_stdio_file(context, result_path, outcome_path, command=passthrough)
    except OSError as exc:
        _write_outcome(outcome_path, "EXECUTION_FAILED", type(exc).__name__)
        sys.stderr.write(f"adapter error: {type(exc).__name__}\n")
        return 127
    except Exception as exc:
        _write_outcome(outcome_path, "EXECUTION_FAILED", type(exc).__name__)
        sys.stderr.write(f"adapter error: {type(exc).__name__}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
