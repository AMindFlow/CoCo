"""Independent COCO-BETA-R14 and COCO-BETA-R15 Oracle.

Covers real Daemon + real ConsoleServer HTTP integration (cookie auth, live
resources.update dry-run/apply, defensive source-label stripping, missing-config
actionable error, real resources.overview nested entry unpacking, exclusion code
humanization, initial live link state, strict CSP preservation, empty-project
brief next_actions, failed local_verification evidence details, and shipped
skills/ first-run command chain completeness).
"""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from test_controller_contract import ControllerFixture
from test_m2_r4_local_verification_contract import LocalProject, SCOPE as LOCAL_SCOPE
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE_STATIC = REPO_ROOT / "controller" / "console_static"
SKILLS_DIR = REPO_ROOT / "skills"

REQUIRED_BRIEF_KEYS = frozenset({
    "project_summary", "oracles", "task_counts", "tasks", "verified_evidence",
    "evidence_gaps", "pending_decisions", "resource_summary",
    "cross_review_summary", "details", "markdown",
})
REQUIRED_EXCLUSION_CODES = (
    "NO_POSITIVE_SIGNAL",
    "DISABLED",
    "GROUP_DISABLED",
    "HOST_CAPACITY_FULL",
)
REQUIRED_FIRST_RUN_COMMANDS = (
    "command.list",
    "resources.bootstrap_local",
    "project.register",
    "baseline.confirm",
    "plan.commit",
    "run.start",
    "task.dispatch",
    "verification.local",
    "project.brief",
    "daemon.stop",
)


def _assert_secret_free(value, secrets):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    assert "COCO_TOKEN" not in text
    for secret in secrets:
        if secret:
            assert secret not in text


def _codes(items):
    assert isinstance(items, list), items
    codes = set()
    for item in items:
        code = item.get("code") if isinstance(item, dict) else item
        assert isinstance(code, str) and code.strip(), item
        codes.add(code)
    return codes


def _unwrap_update_result(payload):
    assert isinstance(payload, dict), payload
    if isinstance(payload.get("result"), dict) and "dry_run" in payload["result"]:
        return payload["result"]
    return payload


def _config_snapshot(resource_source, state_dir):
    files = [resource_source, *sorted((state_dir / "config-backups").rglob("*"))]
    return {str(path): path.read_bytes() for path in files if path.is_file()}


def _register_project(fixture, project_id, *, name="CoCo M5 Project", policy=None):
    workspace = fixture.root / project_id
    workspace.mkdir(exist_ok=True)
    return fixture.write(
        "project.register", project_id, caller=fixture.operator, expected_absent=True,
        name=name, repository_id=f"repo-{project_id}", target_branch="main",
        workspace=str(workspace), policy={} if policy is None else policy,
    )["result"]


class CookieConsoleClient:
    """Real HTTP client authenticating exclusively through /auth?ticket=... cookies."""

    def __init__(self, process, url, daemon, state_dir):
        self.process = process
        self.daemon = daemon
        self.state_dir = state_dir
        parsed = urlsplit(url)
        self.port = parsed.port
        self.ticket = parse_qs(parsed.query)["ticket"][0]
        self.secrets = list(json.loads((daemon.home / "connections.json").read_text()))
        self.cookie = None

    def authenticate(self):
        status, headers, body = self.raw_request("GET", f"/auth?ticket={self.ticket}")
        assert status in {200, 302, 303}, f"Unexpected /auth status={status}: {body}"
        set_cookies = [value for key, value in headers if key.lower() == "set-cookie"]
        assert set_cookies, f"Missing Set-Cookie from /auth: {headers}"
        cookie_attr = set_cookies[0]
        assert "httponly" in cookie_attr.lower()
        assert "samesite=strict" in cookie_attr.lower()
        self.cookie = cookie_attr.split(";", 1)[0]
        return self.cookie

    def raw_request(self, method, path, payload=None, *, headers=None):
        supplied = dict(headers or {})
        body = None if payload is None else json.dumps(payload)
        if body is not None:
            supplied.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=supplied)
            response = connection.getresponse()
            return response.status, list(response.getheaders()), response.read().decode("utf-8")
        finally:
            connection.close()

    def request(self, method, path, payload=None, *, authenticated=True, headers=None):
        supplied = {}
        if authenticated:
            assert self.cookie is not None, "Cookie session must be initialized via /auth?ticket=..."
            supplied["Cookie"] = self.cookie
            if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
                supplied["Origin"] = f"http://127.0.0.1:{self.port}"
        supplied.update(headers or {})
        return self.raw_request(method, path, payload, headers=supplied)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)


def _launch_console(daemon, state_dir):
    process = subprocess.Popen(
        [sys.executable, "-u", "-m", "controller.console_server",
         "--home", str(daemon.home), "--host", "127.0.0.1", "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    output = b""
    deadline = time.monotonic() + 5
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                if selector.select(timeout=0.1):
                    chunk = os.read(process.stdout.fileno(), 4096)
                    assert chunk, (
                        "Console exited before publishing its local authentication URL:\n"
                        + output.decode("utf-8", errors="replace")
                    )
                    output += chunk
                    match = re.search(
                        rb"http://127\.0\.0\.1:[1-9][0-9]*/auth\?ticket=([A-Za-z0-9_%-]+)",
                        output,
                    )
                    if match:
                        client = CookieConsoleClient(process, match[0].decode(), daemon, state_dir)
                        client.authenticate()
                        return client
        pytest.fail(
            "Console did not publish its port-0 authentication URL within 5s:\n"
            + output.decode("utf-8", errors="replace")
        )
    except BaseException:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        process.stdout.close()
        raise


@pytest.fixture
def live_console():
    directory = TemporaryDirectory(prefix="cc-m5-")
    fixture = ControllerFixture(Path(directory.name).resolve())
    daemon = None
    client = None
    try:
        raw = json.loads(fixture.resource_source.read_text(encoding="utf-8"))
        raw["g"].update(maxConcurrent=2)
        raw["unobserved"] = {
            "maxConcurrent": 1,
            "enabled": True,
            "pool": {
                "test": [{"model": "claude-opus-5-5-high", "effort": "high", "harness": "codex"}],
            },
        }
        raw["off"] = {
            "maxConcurrent": 1,
            "enabled": False,
            "pool": {
                "test": [{"model": "disabled-model", "effort": "low", "harness": "native"}],
            },
        }
        fixture.resource_source.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        fixture.restart()
        fixture.ready_project("alpha")
        _register_project(fixture, "draft-empty", name="M5 Draft Empty Project")
        _register_project(fixture, "baselined-empty", name="M5 Baselined Empty Project")
        fixture.confirm_baseline("baselined-empty")
        fixture.observe_native()
        fixture.controller.close()

        daemon = LocalDelivery(fixture.state_dir, fixture.root, fixture.resource_source)
        daemon.start()
        client = _launch_console(daemon, fixture.state_dir)
        yield client
    finally:
        if client is not None:
            client.stop()
            client.process.stdout.close()
        if daemon is not None:
            daemon.close()
        try:
            fixture.controller.close()
        except Exception:
            pass
        directory.cleanup()


# --- Lightweight JS lexical helpers for static contract checks ---

_REGEX_PREV_KEYWORDS = frozenset({
    "return", "case", "throw", "typeof", "void", "delete", "in", "of", "new", "yield", "await",
})
_REGEX_PREV_CHARS = frozenset("([{:;,=!&|?+-*%^~<>")


def _strip_js_comments(source):
    out = []
    i = 0
    n = len(source)
    prev_sig = ""
    prev_word = ""
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                i += 1
                if c == quote:
                    break
            prev_sig = quote
            prev_word = ""
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i = min(i + 2, n)
            out.append(" ")
            continue
        if ch == "/" and (prev_sig == "" or prev_sig in _REGEX_PREV_CHARS or prev_word in _REGEX_PREV_KEYWORDS):
            out.append(ch)
            i += 1
            in_class = False
            while i < n:
                c = source[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(source[i + 1])
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    break
                elif c == "\n":
                    i += 1
                    break
                i += 1
            prev_sig = "/"
            prev_word = ""
            continue
        out.append(ch)
        if ch.isalnum() or ch in ("_", "$"):
            start = i
            while i + 1 < n and (source[i + 1].isalnum() or source[i + 1] in ("_", "$")):
                i += 1
                out.append(source[i])
            prev_word = source[start : i + 1]
            prev_sig = prev_word[-1]
        elif not ch.isspace():
            prev_sig = ch
            prev_word = ""
        i += 1
    return "".join(out)


def _scan_balanced(source, open_index, open_char="{", close_char="}"):
    depth = 0
    i = open_index
    n = len(source)
    prev_sig = ""
    prev_word = ""
    while i < n:
        ch = source[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == quote:
                    i += 1
                    break
                i += 1
            prev_sig = quote
            prev_word = ""
            continue
        if ch == "/" and (prev_sig == "" or prev_sig in _REGEX_PREV_CHARS or prev_word in _REGEX_PREV_KEYWORDS):
            i += 1
            in_class = False
            while i < n:
                c = source[i]
                if c == "\\" and i + 1 < n:
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    break
                elif c == "\n":
                    i += 1
                    break
                i += 1
            prev_sig = "/"
            prev_word = ""
            continue
        if ch == open_char:
            depth += 1
            prev_sig = ch
            prev_word = ""
        elif ch == close_char:
            depth -= 1
            prev_sig = ch
            prev_word = ""
            if depth == 0:
                return i + 1
        elif ch.isalnum() or ch in ("_", "$"):
            start = i
            while i + 1 < n and (source[i + 1].isalnum() or source[i + 1] in ("_", "$")):
                i += 1
            prev_word = source[start : i + 1]
            prev_sig = prev_word[-1]
        elif not ch.isspace():
            prev_sig = ch
            prev_word = ""
        i += 1
    raise AssertionError(f"Unbalanced {open_char}...{close_char} starting at {open_index}")


def _scan_js_value(source, start_index, stop_chars=",};\n"):
    i = start_index
    n = len(source)
    while i < n and source[i].isspace():
        i += 1
    if i < n and source[i] == "{":
        return source[i : _scan_balanced(source, i, "{", "}")]
    if i < n and source[i] == "[":
        return source[i : _scan_balanced(source, i, "[", "]")]
    pos = i
    while i < n:
        ch = source[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if source[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch in ("(", "{", "["):
            close = {"(": ")", "{": "}", "[": "]"}[ch]
            i = _scan_balanced(source, i, ch, close)
            continue
        if ch in stop_chars:
            break
        i += 1
    return source[pos:i]


def _extract_js_function(clean_js, name):
    patterns = (
        rf"(?:async\s+)?function\s+{re.escape(name)}\s*\([^)]*\)\s*\{{",
        rf"(?:const|let|var)\s+{re.escape(name)}\s*=\s*(?:async\s+)?function\s*\([^)]*\)\s*\{{",
        rf"(?:const|let|var)\s+{re.escape(name)}\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{{",
    )
    for pattern in patterns:
        match = re.search(pattern, clean_js)
        if match:
            brace_idx = match.end() - 1
            end_idx = _scan_balanced(clean_js, brace_idx, "{", "}")
            return clean_js[match.start() : end_idx], clean_js[brace_idx:end_idx]
    concise = re.search(
        rf"(?:const|let|var)\s+{re.escape(name)}\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\(",
        clean_js,
    )
    if concise:
        paren_idx = concise.end() - 1
        end_idx = _scan_balanced(clean_js, paren_idx, "(", ")")
        return clean_js[concise.start() : end_idx], clean_js[paren_idx:end_idx]
    raise AssertionError(f"Could not locate JS function `{name}` in app.js")


def _extract_code_mapping_values(clean_js, code):
    segments = []
    # Object property mapping: CODE: ... or 'CODE': ...
    for match in re.finditer(rf"(?<![A-Z0-9_])(['\"]?){re.escape(code)}\1\s*:\s*", clean_js):
        segments.append(_scan_js_value(clean_js, match.end(), stop_chars=",};\n"))
    # Switch case / equality / Map tuple mapping
    for pattern in (
        rf"\bcase\s+['\"]{re.escape(code)}['\"]\s*:",
        rf"===?\s*['\"]{re.escape(code)}['\"]",
        rf"\[\s*['\"]{re.escape(code)}['\"]\s*,",
    ):
        for match in re.finditer(pattern, clean_js):
            tail = clean_js[match.end() : match.end() + 300]
            stop = re.search(r"(?:\bbreak\b|\bcase\b|\bdefault\b|\]\s*,)", tail)
            segments.append(tail[: stop.start()] if stop else tail)
    return segments


# --- 1. Console resources.update Dry-Run & Apply Real Integration (R14 / F04) ---


def test_app_js_does_not_send_ui_label_as_resources_update_source():
    app_js = (CONSOLE_STATIC / "app.js").read_text(encoding="utf-8")
    clean_js = _strip_js_comments(app_js)
    assert "/api/resources/update" in clean_js
    assert not re.search(
        r"""(?:['"]source['"]|\bsource)\s*[:=]\s*['"`]coco-console['"`]""",
        clean_js,
    ), "app.js must never send UI label 'coco-console' as the file-path `source`"


def test_console_resources_update_dry_run_and_apply_over_cookie_session(live_console):
    status, _, snap_body = live_console.request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap_body
    snapshot = json.loads(snap_body)
    revision = snapshot["overview"]["configuration_revision"]
    _assert_secret_free(snap_body, live_console.secrets + [live_console.ticket])

    before_files = _config_snapshot(live_console.daemon.resources, live_console.state_dir)
    before_bytes = live_console.daemon.resources.read_bytes()
    before_digest = hashlib.sha256(before_bytes).hexdigest()

    dry_payload = {
        "scope_id": "authority",
        "expected_configuration_revision": revision,
        "request_id": "m5-cookie-dry-run",
        "dry_run": True,
        "changes": {"groups": {"g": {"maxConcurrent": 4}}},
    }
    status, _, dry_body = live_console.request("POST", "/api/resources/update", dry_payload)
    assert status == 200, dry_body
    dry_result = _unwrap_update_result(json.loads(dry_body))
    assert dry_result["dry_run"] is True
    assert dry_result["applied"] is False
    assert dry_result.get("diff"), dry_result
    assert _config_snapshot(live_console.daemon.resources, live_console.state_dir) == before_files
    assert hashlib.sha256(live_console.daemon.resources.read_bytes()).hexdigest() == before_digest
    _assert_secret_free(dry_body, live_console.secrets + [live_console.ticket])

    apply_payload = {
        "scope_id": "authority",
        "expected_configuration_revision": revision,
        "request_id": "m5-cookie-apply",
        "dry_run": False,
        "changes": {"groups": {"g": {"maxConcurrent": 4}}},
    }
    status, _, apply_body = live_console.request("POST", "/api/resources/update", apply_payload)
    assert status == 200, apply_body
    apply_result = _unwrap_update_result(json.loads(apply_body))
    assert apply_result["dry_run"] is False
    assert apply_result["applied"] is True
    assert apply_result.get("diff"), apply_result
    assert apply_result["configuration_revision"] != revision
    assert json.loads(live_console.daemon.resources.read_text(encoding="utf-8"))["g"]["maxConcurrent"] == 4
    _assert_secret_free(apply_body, live_console.secrets + [live_console.ticket])

    status, _, after_snap_body = live_console.request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200
    assert json.loads(after_snap_body)["overview"]["configuration_revision"] == apply_result["configuration_revision"]


def test_console_resources_update_defensively_strips_coco_console_source_label(live_console):
    status, _, snap_body = live_console.request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap_body
    revision = json.loads(snap_body)["overview"]["configuration_revision"]
    before_bytes = live_console.daemon.resources.read_bytes()

    payload = {
        "scope_id": "authority",
        "expected_configuration_revision": revision,
        "request_id": "m5-defensive-source-dry",
        "dry_run": True,
        "source": "coco-console",
        "changes": {"groups": {"g": {"maxConcurrent": 5}}},
    }
    status, _, body = live_console.request("POST", "/api/resources/update", payload)
    assert status == 200, f"Server should ignore non-path source='coco-console': {status} {body}"
    assert "RESOURCE_SOURCE_UNREADABLE" not in body
    result = _unwrap_update_result(json.loads(body))
    assert result["dry_run"] is True
    assert result["applied"] is False
    assert result.get("diff"), result
    assert live_console.daemon.resources.read_bytes() == before_bytes
    _assert_secret_free(body, live_console.secrets + [live_console.ticket])

    apply_payload = {
        **payload,
        "request_id": "m5-defensive-source-apply",
        "dry_run": False,
    }
    status, _, apply_body = live_console.request("POST", "/api/resources/update", apply_payload)
    assert status == 200, apply_body
    apply_result = _unwrap_update_result(json.loads(apply_body))
    assert apply_result["applied"] is True
    assert json.loads(live_console.daemon.resources.read_text(encoding="utf-8"))["g"]["maxConcurrent"] == 5
    _assert_secret_free(apply_body, live_console.secrets + [live_console.ticket])


def test_console_resources_update_missing_config_returns_actionable_guidance(live_console):
    status, _, snap_body = live_console.request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap_body
    revision = json.loads(snap_body)["overview"]["configuration_revision"]

    missing_path = live_console.daemon.resources
    missing_path.unlink()
    assert not missing_path.exists()

    payload = {
        "scope_id": "authority",
        "expected_configuration_revision": revision,
        "request_id": "m5-missing-config",
        "dry_run": True,
        "changes": {"groups": {"g": {"maxConcurrent": 3}}},
    }
    status, _, body = live_console.request("POST", "/api/resources/update", payload)
    assert 400 <= status < 600, f"Expected error status for missing config, got {status}: {body}"
    error = json.loads(body)
    assert isinstance(error, dict)
    assert isinstance(error.get("code"), str) and error["code"].strip(), error
    serialized = json.dumps(error, ensure_ascii=False)
    assert str(missing_path) in serialized or missing_path.name in serialized, error

    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    guidance_keys = {"hint", "next_step", "command", "init_command", "guidance", "remediation", "suggested_command"}
    has_guidance_field = any(
        isinstance(container.get(key), str) and container[key].strip()
        for container in (error, details)
        for key in guidance_keys
    )
    guidance_tokens = (
        "初始化", "创建", "resources.bootstrap_local", "--resources",
        "COCO_RESOURCES", "deliveryd", "mkdir", "init", "schemaVersion", "groups",
    )
    has_guidance_text = any(token in serialized for token in guidance_tokens)
    assert has_guidance_field or has_guidance_text, (
        f"Missing resource config must return actionable initialization guidance, not bare error: {error}"
    )
    _assert_secret_free(body, live_console.secrets + [live_console.ticket])


# --- 2. Real resources.overview Option Unpacking & Human-Readable Rendering (R14 / F09) ---


def test_snapshot_options_carry_nested_entry_and_app_js_unpacks_with_human_labels(live_console):
    status, _, snap_body = live_console.request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap_body
    snapshot = json.loads(snap_body)
    options = snapshot["overview"]["options"]
    assert isinstance(options, list) and len(options) >= 3
    for option in options:
        assert isinstance(option.get("option_id"), str) and option["option_id"]
        entry = option.get("entry")
        assert isinstance(entry, dict), f"Overview option must carry nested `entry`: {option}"
        for field in ("model", "effort", "harness"):
            assert isinstance(entry.get(field), str) and entry[field].strip(), (field, option)
    models = {option["entry"]["model"] for option in options}
    assert {"claude-opus-5-5-high", "disabled-model"} <= models

    # Confirm real route-preview emits machine exclusion codes against this fixture.
    status, _, preview_body = live_console.request(
        "POST", "/api/route-preview",
        {"project_id": "alpha", "role": "test", "config_groups": ["g", "unobserved", "off"]},
    )
    assert status == 200, preview_body
    excluded_reasons = {item.get("reason") for item in json.loads(preview_body).get("excluded", [])}
    assert {"NO_POSITIVE_SIGNAL", "GROUP_DISABLED"} <= excluded_reasons

    app_js_path = CONSOLE_STATIC / "app.js"
    app_js = app_js_path.read_text(encoding="utf-8")
    clean_js = _strip_js_comments(app_js)

    node = shutil.which("node")
    if node:
        syntax = subprocess.run([node, "--check", str(app_js_path)], capture_output=True, text=True, timeout=5)
        assert syntax.returncode == 0, f"app.js syntax error:\n{syntax.stderr}"

    norm_decl, norm_body = _extract_js_function(clean_js, "normOption")
    assert re.search(r"\.entry\b|\['entry'\]|\[\"entry\"\]|\{\s*[^}]*\bentry\b", norm_decl), (
        f"normOption must unpack nested `entry`:\n{norm_decl}"
    )

    entry_vars = {"entry"}
    for match in re.finditer(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*[^;]*\.entry\b", norm_body):
        entry_vars.add(match.group(1))
    var_union = "|".join(re.escape(var) for var in entry_vars)
    destructured = set()
    for match in re.finditer(rf"\{{([^}}]+)\}}\s*=\s*[^;]*(?:\b(?:{var_union})\b|\.entry\b)", norm_body):
        for field in ("model", "effort", "harness"):
            if re.search(rf"\b{field}\b", match.group(1)):
                destructured.add(field)
    for field in ("model", "effort", "harness"):
        direct = bool(re.search(rf"(?:\b(?:{var_union})\b|\.entry)\s*\??\.\s*{field}\b", norm_body))
        bracket = bool(
            re.search(rf"(?:\b(?:{var_union})\b|\.entry)\s*\??\.?\[\s*['\"]{field}['\"]\s*\]", norm_body)
        )
        assert direct or bracket or field in destructured, (
            f"normOption must extract entry.{field} from nested `entry`:\n{norm_body}"
        )

    if node:
        sample_option = next(opt for opt in options if opt["entry"]["model"] == "claude-opus-5-5-high")
        runner = (
            "const fs = require('fs');\n"
            "const input = JSON.parse(fs.readFileSync(0, 'utf8'));\n"
            f"{norm_decl}\n"
            "try {\n"
            "  const out = normOption(input);\n"
            "  process.stdout.write(JSON.stringify({ok: true, out}));\n"
            "} catch (err) {\n"
            "  if (err && err.name === 'ReferenceError') {\n"
            "    process.stdout.write(JSON.stringify({ok: false, refError: String(err.message || err)}));\n"
            "  } else {\n"
            "    console.error(err);\n"
            "    process.exit(1);\n"
            "  }\n"
            "}\n"
        )
        proc = subprocess.run(
            [node, "-e", runner],
            input=json.dumps(sample_option),
            capture_output=True, text=True, timeout=5,
        )
        assert proc.returncode == 0, proc.stderr
        outcome = json.loads(proc.stdout)
        if outcome["ok"]:
            normalized = outcome["out"]
            assert isinstance(normalized, dict), normalized
            serialized = json.dumps(normalized, ensure_ascii=False)
            assert sample_option["entry"]["model"] in serialized, normalized
            assert sample_option["entry"]["effort"] in serialized, normalized
            assert sample_option["entry"]["harness"] in serialized, normalized

    for code in REQUIRED_EXCLUSION_CODES:
        segments = _extract_code_mapping_values(clean_js, code)
        assert segments, f"app.js must explicitly map machine exclusion code `{code}`"
        assert any(re.search(r"[\u4e00-\u9fff]{2,}", segment) for segment in segments), (
            f"app.js mapping for `{code}` must provide a human-readable Chinese label/hint: {segments}"
        )


# --- 3. Initial Live Connection State & Strict CSP Preservation (R14 / F10) ---


def test_app_js_sets_live_link_after_initial_snapshot_and_preserves_strict_csp(live_console):
    status, raw_headers, html_body = live_console.raw_request("GET", "/")
    headers = {key.lower(): value for key, value in raw_headers}
    assert status == 200 and headers["content-type"].startswith("text/html")
    csp = headers["content-security-policy"]
    assert "default-src 'self'" in csp or "default-src 'none'" in csp
    assert "'unsafe-inline'" not in csp and "'unsafe-eval'" not in csp
    assert "object-src 'none'" in csp and "frame-ancestors 'none'" in csp
    _assert_secret_free(html_body, live_console.secrets + [live_console.ticket])

    index_html = (CONSOLE_STATIC / "index.html").read_text(encoding="utf-8")
    styles_css = (CONSOLE_STATIC / "styles.css").read_text(encoding="utf-8")
    app_js = (CONSOLE_STATIC / "app.js").read_text(encoding="utf-8")
    clean_js = _strip_js_comments(app_js)

    # Strict CSP static invariants across index.html, styles.css, and app.js
    for name, content in (("index.html", index_html), ("styles.css", styles_css), ("app.js", app_js)):
        assert content.strip(), f"{name} must not be empty"
        assert "COCO_TOKEN" not in content, f"{name} must never expose COCO_TOKEN"

    for script_match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", index_html, re.IGNORECASE | re.DOTALL):
        attrs, inner = script_match.group(1), script_match.group(2)
        assert re.search(r"\bsrc\s*=", attrs, re.IGNORECASE), f"Inline <script> forbidden in index.html: {script_match.group(0)}"
        assert not inner.strip(), f"Non-empty inline <script> body forbidden in index.html: {inner}"
    assert not re.search(r"<style\b", index_html, re.IGNORECASE), "Inline <style> forbidden in index.html"
    assert not re.search(r"\bstyle\s*=", index_html, re.IGNORECASE), "Inline style= attribute forbidden in index.html"
    assert not re.search(r"\bon[a-z]+\s*=", index_html, re.IGNORECASE), "Inline event handler forbidden in index.html"

    assert not re.search(r"<script\b|<style\b", clean_js, re.IGNORECASE), "Inline script/style markup forbidden in app.js"
    assert not re.search(r"""\bstyle\s*=\s*['"]""", clean_js, re.IGNORECASE), "Inline style= attribute forbidden in app.js"
    assert not re.search(r"""\bsetAttribute\s*\(\s*['"]style['"]""", clean_js, re.IGNORECASE), (
        "setAttribute('style', ...) forbidden under strict CSP"
    )
    assert not re.search(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b", clean_js), (
        "innerHTML/outerHTML/insertAdjacentHTML forbidden in app.js"
    )

    # Initial live link transition immediately after initial loadSnapshot succeeds
    live_call = re.compile(r"""\bsetLink\s*\(\s*['"]live['"]""")
    assert live_call.search(clean_js), "app.js must call setLink('live')"

    _, load_body = _extract_js_function(clean_js, "loadSnapshot")
    in_load_snapshot = False
    load_live = live_call.search(load_body)
    if load_live:
        first_await = load_body.find("await")
        in_load_snapshot = first_await == -1 or load_live.start() > first_await

    after_load_call = False
    for match in re.finditer(r"\bloadSnapshot\s*\(", clean_js):
        prefix = clean_js[max(0, match.start() - 20) : match.start()]
        if re.search(r"\bfunction\s+$", prefix):
            continue
        window = clean_js[match.end() : match.end() + 300]
        live_hit = live_call.search(window)
        if live_hit and "/api/events/wait" not in window[: live_hit.start()]:
            after_load_call = True
            break

    before_events_wait = False
    wait_match = re.search(r"/api/events/wait", clean_js)
    if wait_match:
        prefix = clean_js[: wait_match.start()]
        fn_starts = [m.start() for m in re.finditer(r"\bfunction\b|=>\s*\{", prefix)]
        fn_start = fn_starts[-1] if fn_starts else max(0, wait_match.start() - 400)
        before_events_wait = bool(live_call.search(clean_js[fn_start : wait_match.start()]))

    assert in_load_snapshot or after_load_call or before_events_wait, (
        "app.js must call setLink('live') immediately when initial loadSnapshot succeeds "
        "rather than waiting for the first 25s /api/events/wait round-trip"
    )


# --- 4. Empty Project Brief next_actions & Failure Details (R14 / F07) ---


def _assert_next_actions_schema(actions):
    assert isinstance(actions, list) and len(actions) >= 1, f"Expected non-empty next_actions, got: {actions}"
    for item in actions:
        assert isinstance(item, dict), item
        for key in ("code", "summary", "command"):
            assert isinstance(item.get(key), str) and item[key].strip(), (key, item)


def test_empty_project_brief_returns_next_actions_and_non_misleading_markdown(live_console):
    # DRAFT project (0 tasks, 0 oracles)
    status, _, draft_body = live_console.request("GET", "/api/snapshot?project_id=draft-empty")
    assert status == 200, draft_body
    draft_brief = json.loads(draft_body)["brief"]
    assert REQUIRED_BRIEF_KEYS <= set(draft_brief.keys())
    draft_gaps = _codes(draft_brief["evidence_gaps"])
    draft_decisions = _codes(draft_brief["pending_decisions"])
    assert draft_gaps.isdisjoint(draft_decisions)
    assert "BASELINE_CONFIRMATION_REQUIRED" in draft_decisions
    assert draft_brief["project_summary"]["state"] == "DRAFT"

    _assert_next_actions_schema(draft_brief.get("next_actions"))
    assert any("BASELINE" in item["code"].upper() for item in draft_brief["next_actions"]), draft_brief["next_actions"]
    assert any("baseline.confirm" in item["command"] for item in draft_brief["next_actions"]), draft_brief["next_actions"]
    draft_md = draft_brief["markdown"]
    assert any(token in draft_md for token in ("baseline.confirm", "基线", "DRAFT"))
    assert any(
        token in draft_md
        for token in ("尚未", "暂无", "未提交", "未规划", "无任务", "0 个任务", "0 任务", "下一步", "baseline.confirm")
    ), draft_md

    # BASELINED project with 0 tasks and 0 oracles
    status, _, base_body = live_console.request("GET", "/api/snapshot?project_id=baselined-empty")
    assert status == 200, base_body
    base_brief = json.loads(base_body)["brief"]
    assert REQUIRED_BRIEF_KEYS <= set(base_brief.keys())
    base_gaps = _codes(base_brief["evidence_gaps"])
    base_decisions = _codes(base_brief["pending_decisions"])
    assert base_gaps.isdisjoint(base_decisions)
    assert "BASELINE_CONFIRMATION_REQUIRED" not in base_decisions
    assert base_brief["project_summary"]["state"] == "BASELINED"
    assert base_brief["tasks"] == [] and base_brief["oracles"] == []

    _assert_next_actions_schema(base_brief.get("next_actions"))
    assert any(
        any(tok in item["code"].upper() for tok in ("PLAN", "TASK", "ORACLE"))
        for item in base_brief["next_actions"]
    ), base_brief["next_actions"]
    assert any("plan.commit" in item["command"] for item in base_brief["next_actions"]), base_brief["next_actions"]

    base_md = base_brief["markdown"]
    assert any(
        token in base_md
        for token in (
            "尚未提交", "尚未规划", "尚未创建", "尚未定义", "暂无任务", "暂无计划",
            "未提交任务", "未规划", "未定义任务", "无任务", "尚无任务",
            "0 个任务", "0 任务", "no tasks", "0 tasks",
        )
    ), f"BASELINED empty-project markdown must explicitly warn that no tasks/oracles are planned:\n{base_md}"
    assert any(
        token in base_md for token in ("plan.commit", "下一步", "建议执行", "待执行")
    ), f"BASELINED empty-project markdown must guide the next step:\n{base_md}"

    # app.js renders next_actions with copyable CLI command guidance
    app_js = _strip_js_comments((CONSOLE_STATIC / "app.js").read_text(encoding="utf-8"))
    assert re.search(r"\bnext_actions\b", app_js), "app.js must consume brief.next_actions"
    assert re.search(r"\.command\b|\bcommand\b", app_js), "app.js must render next_actions command"
    assert any(token in app_js for token in ("clipboard", "复制", "copy")), (
        "app.js must provide copyable CLI command UX for next-step guidance"
    )
    assert any(token in app_js for token in ("resources.bootstrap_local", "resources.observe", "harness.observe")), (
        "app.js must guide zero-candidate resource initialization"
    )


def test_failed_local_verification_preserves_failure_cases_and_command_in_brief_and_snapshot():
    directory = TemporaryDirectory(prefix="cc-b-")
    project = None
    daemon = None
    client = None
    try:
        project = LocalProject(Path(directory.name).resolve(), target="local", variant="buggy")
        verification = project.verify()["result"]
        project.assert_incomplete(verification, "VERIFICATION_TESTS_FAILED")
        assert verification["failed_cases"]

        for include_details in (False, True):
            brief = project.h.query("project.brief", LOCAL_SCOPE, include_details=include_details)
            assert REQUIRED_BRIEF_KEYS <= set(brief.keys())
            records = brief["verified_evidence"].get("local_verifications")
            assert isinstance(records, list) and len(records) >= 1, brief["verified_evidence"]
            matching = [
                row for row in records
                if row.get("verification_id") == verification["verification_id"]
            ]
            entry = matching[-1] if matching else records[-1]
            assert entry.get("status") == "FAILED", entry
            failed_cases = entry.get("failed_cases")
            assert isinstance(failed_cases, list) and len(failed_cases) >= 1, entry
            assert "test_count_" in json.dumps(failed_cases), failed_cases
            command = entry.get("command")
            assert (isinstance(command, str) and command.strip()) or (isinstance(command, list) and command), entry
            command_text = command if isinstance(command, str) else " ".join(str(part) for part in command)
            assert "pytest" in command_text, command

        # Verify the same failure details flow through real Daemon + real ConsoleServer HTTP snapshot.
        project.h.controller.close()
        daemon = LocalDelivery(project.h.state_dir, project.h.root, project.h.resource_source)
        daemon.start()
        client = _launch_console(daemon, project.h.state_dir)

        status, _, snap_body = client.request("GET", f"/api/snapshot?project_id={LOCAL_SCOPE}")
        assert status == 200, snap_body
        http_brief = json.loads(snap_body)["brief"]
        http_records = http_brief["verified_evidence"]["local_verifications"]
        assert isinstance(http_records, list) and len(http_records) >= 1
        http_entry = next(
            (row for row in http_records if row.get("verification_id") == verification["verification_id"]),
            http_records[-1],
        )
        assert http_entry["status"] == "FAILED"
        assert "test_count_" in json.dumps(http_entry["failed_cases"])
        http_cmd = http_entry["command"]
        http_cmd_text = http_cmd if isinstance(http_cmd, str) else " ".join(str(part) for part in http_cmd)
        assert "pytest" in http_cmd_text
        _assert_secret_free(snap_body, client.secrets + [client.ticket])
    finally:
        if client is not None:
            client.stop()
            client.process.stdout.close()
        if daemon is not None:
            daemon.close()
        if project is not None and hasattr(project, "h"):
            try:
                project.h.controller.close()
            except Exception:
                pass
        directory.cleanup()


# --- 5. Shipped skills/ First-Run Completeness (R15 / F01) ---


def test_shipped_skills_document_complete_local_first_run_without_private_paths():
    doc_paths = {
        "SKILL.md": SKILLS_DIR / "SKILL.md",
        "common.md": SKILLS_DIR / "common.md",
        "roles/leader.md": SKILLS_DIR / "roles" / "leader.md",
    }
    contents = {}
    for label, path in doc_paths.items():
        assert path.is_file(), f"Missing shipped skill doc: {path}"
        text = path.read_text(encoding="utf-8")
        assert text.strip(), f"Shipped skill doc is empty: {label}"
        assert "/Users/" not in text, f"Private developer path `/Users/` leaked in skills/{label}"
        assert "CoCo-Neon-Design" not in text, f"Private developer path `CoCo-Neon-Design` leaked in skills/{label}"
        contents[label] = text

    combined = "\n".join(contents.values())
    missing_commands = [cmd for cmd in REQUIRED_FIRST_RUN_COMMANDS if cmd not in combined]
    assert not missing_commands, f"Shipped skills/ missing local first-run commands: {missing_commands}"

    for runtime_token in ("chmod 700", "deliveryd", "deliveryctl", "coco-console"):
        assert runtime_token in combined, f"Shipped skills/ missing runtime command token `{runtime_token}`"

    bootstrap_docs = [text for text in contents.values() if "resources.bootstrap_local" in text]
    assert bootstrap_docs and any("authority" in text for text in bootstrap_docs), (
        "Documented resources.bootstrap_local command must specify scope_id='authority'"
    )
    assert "```" in combined, "Shipped skills/ must provide copyable fenced CLI command examples"
