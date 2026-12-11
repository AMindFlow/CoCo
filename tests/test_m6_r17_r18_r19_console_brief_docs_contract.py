"""Independent COCO-BETA-R17, COCO-BETA-R18 (C03), and COCO-BETA-R19 Oracle.

Covers:
1. R17 (C02): Real ConsoleServer + LocalDelivery HTTP POST /api/resources/update
   2 -> 3 -> 2 Dry-Run/Apply round-trip, real unmodified app.js execution in Node
   with the exact wrapped {"accepted": true, "result": {...}} server responses
   (verifying #ed-diff revision/JSON Pointer table and #ed-status revision/backup),
   flat-response compatibility, strict CSP headers, and zero secret leakage.
2. R17 (C04): Strict one-time /auth?ticket=... redemption (HEAD does not consume,
   first GET issues 303 + HttpOnly; SameSite=Strict Cookie, first Cookie session
   remains valid across repeated API requests, second independent unauthenticated
   GET returns 403 AUTH_REQUIRED with no Set-Cookie and clear expiry/consumed
   message, wrong/missing ticket returns 403 AUTH_REQUIRED, and programmatic
   X-CoCo-Console-Token header auth stays backward-compatible).
3. R18 (C03): Precondition-aware project.brief.next_actions across 5 real states
   driven through a real LocalDelivery daemon + real Git worktrees + real
   LocalProject(variant="buggy") verification failure.
4. R19 (C06/C07/C09/C10): Shipped skills/roles/leader.md and skills/SKILL.md
   consistency (daemon.stop payload contract validation, non-stale oracle.register
   expected_revision + task_revision guidance, python_executable / pytest venv
   isolation, gpt-6-astra / medium starter config, and CLI scope_id vs MCP
   project_id mapping).
"""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from controller.command_contracts import validate_command_payload
from test_controller_contract import ControllerFixture
from test_m2_r4_local_verification_contract import (
    IMPLEMENTATION,
    LocalProject,
    SCOPE as LOCAL_SCOPE,
    SUITE,
    commit_files,
    git,
)
from test_transport_contract import LocalDelivery


REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE_STATIC = REPO_ROOT / "controller" / "console_static"
SKILLS_DIR = REPO_ROOT / "skills"


# --- Shared helpers ---


def _assert_secret_free(value, secrets):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    assert "COCO_TOKEN" not in text
    for secret in secrets:
        if secret:
            assert secret not in text


def _short_rev(rev):
    assert isinstance(rev, str) and rev.strip(), rev
    tail = rev.rsplit(":", 1)[-1]
    return tail[:10] if len(tail) > 12 else tail


def _config_snapshot(resource_source, state_dir):
    files = [resource_source, *sorted((state_dir / "config-backups").rglob("*"))]
    return {str(path): path.read_bytes() for path in files if path.is_file()}


def _write_v1_resources(path, *, max_concurrent=2, harness="native"):
    config = {
        "schemaVersion": 1,
        "groups": {
            "default": {
                "maxConcurrent": max_concurrent,
                "hostReserve": 0,
                "enabled": True,
                "pool": {
                    "test": [{"model": "gpt-6-astra", "effort": "medium", "harness": harness}],
                    "develop": [{"model": "gpt-6-astra", "effort": "medium", "harness": harness}],
                },
            }
        },
    }
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")


def _assert_strict_csp(headers):
    lowered = {key.lower(): value for key, value in headers}
    csp = lowered.get("content-security-policy", "")
    assert csp, f"Missing Content-Security-Policy header: {headers}"
    assert "default-src 'self'" in csp or "default-src 'none'" in csp, csp
    assert "'unsafe-inline'" not in csp, csp
    assert "'unsafe-eval'" not in csp, csp
    assert "object-src 'none'" in csp and "frame-ancestors 'none'" in csp, csp


class ConsoleTestClient:
    """Real loopback HTTP/1.1 client for ConsoleServer with explicit auth control."""

    def __init__(self, process, url, daemon, state_dir):
        self.process = process
        self.daemon = daemon
        self.state_dir = state_dir
        parsed = urlsplit(url)
        self.port = parsed.port
        self.ticket = parse_qs(parsed.query)["ticket"][0]
        self.secrets = list(json.loads((daemon.home / "connections.json").read_text(encoding="utf-8")))
        self.cookie = None
        self.cookie_value = None

    @property
    def all_secrets(self):
        extra = [self.ticket]
        if self.cookie_value:
            extra.append(self.cookie_value)
        return [*self.secrets, *extra]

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

    def authenticate_cookie(self):
        status, headers, body = self.raw_request("GET", f"/auth?ticket={self.ticket}")
        assert status == 303, f"Expected 303 on first GET /auth, got {status}: {body}"
        set_cookies = [value for key, value in headers if key.lower() == "set-cookie"]
        assert set_cookies, f"Missing Set-Cookie from /auth: {headers}"
        cookie_attr = set_cookies[0]
        assert "httponly" in cookie_attr.lower(), cookie_attr
        assert "samesite=strict" in cookie_attr.lower(), cookie_attr
        self.cookie = cookie_attr.split(";", 1)[0]
        self.cookie_value = self.cookie.split("=", 1)[1] if "=" in self.cookie else self.cookie
        return status, headers, body

    def cookie_request(self, method, path, payload=None, *, headers=None):
        assert self.cookie is not None, "Cookie session must be initialized first"
        supplied = {"Cookie": self.cookie}
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            supplied["Origin"] = f"http://127.0.0.1:{self.port}"
        supplied.update(headers or {})
        return self.raw_request(method, path, payload, headers=supplied)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)


def _launch_console_raw(daemon, state_dir):
    process = subprocess.Popen(
        [
            sys.executable, "-u", "-m", "controller.console_server",
            "--home", str(daemon.home), "--host", "127.0.0.1", "--port", "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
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
                        return ConsoleTestClient(process, match[0].decode(), daemon, state_dir)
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
def unauth_console():
    """Real LocalDelivery + real ConsoleServer with schemaVersion=1 resources, ticket unredeemed."""
    directory = TemporaryDirectory(prefix="cc-m6-")
    fixture = ControllerFixture(Path(directory.name).resolve())
    daemon = None
    client = None
    try:
        _write_v1_resources(fixture.resource_source, max_concurrent=2, harness="native")
        fixture.restart()
        fixture.ready_project("alpha")
        fixture.observe_native()
        fixture.controller.close()

        daemon = LocalDelivery(fixture.state_dir, fixture.root, fixture.resource_source)
        daemon.start()
        client = _launch_console_raw(daemon, fixture.state_dir)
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


@pytest.fixture
def live_console(unauth_console):
    unauth_console.authenticate_cookie()
    return unauth_console


# --- Node harness for executing real unmodified controller/console_static/app.js ---

_NODE_APP_JS_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');

const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const indexHtml = fs.readFileSync(input.index_html_path, 'utf8');
const appJs = fs.readFileSync(input.app_js_path, 'utf8');

class FakeNode {
  constructor() {
    this.parentNode = null;
    this.childNodes = [];
  }
  get textContent() {
    return this.childNodes.map((c) => c.textContent).join('');
  }
}

class FakeTextNode extends FakeNode {
  constructor(text) {
    super();
    this._text = String(text);
  }
  get textContent() {
    return this._text;
  }
  set textContent(val) {
    this._text = String(val ?? '');
  }
}

class FakeClassList {
  constructor(el) {
    this._el = el;
    this._set = new Set();
  }
  add(...names) {
    for (const n of names) if (n) this._set.add(n);
    this._sync();
  }
  remove(...names) {
    for (const n of names) this._set.delete(n);
    this._sync();
  }
  toggle(name, force) {
    const on = force === undefined ? !this._set.has(name) : Boolean(force);
    if (on) this._set.add(name); else this._set.delete(name);
    this._sync();
    return on;
  }
  contains(name) {
    return this._set.has(name);
  }
  _sync() {
    this._el._className = Array.from(this._set).join(' ');
  }
  _fromString(str) {
    this._set = new Set(String(str || '').split(/\s+/).filter(Boolean));
  }
}

class FakeElement extends FakeNode {
  constructor(tag, id = '') {
    super();
    this.tagName = String(tag || 'div').toUpperCase();
    this.id = id;
    this._className = '';
    this.classList = new FakeClassList(this);
    this.dataset = {};
    this._attrs = new Map();
    this._listeners = new Map();
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.selected = false;
    this._value = '';
    this.title = '';
    this.tabIndex = 0;
    this.offsetWidth = 0;
  }
  get className() {
    return this._className;
  }
  set className(val) {
    this._className = String(val || '');
    this.classList._fromString(this._className);
  }
  get value() {
    if (this.tagName === 'SELECT') {
      const options = this._descendants().filter((n) => n instanceof FakeElement && n.tagName === 'OPTION');
      const selected = options.find((o) => o.selected);
      if (selected) return selected._value;
      if (this._value) return this._value;
      return options.length ? options[0]._value : '';
    }
    return this._value;
  }
  set value(val) {
    this._value = String(val ?? '');
    if (this.tagName === 'SELECT') {
      for (const opt of this._descendants()) {
        if (opt instanceof FakeElement && opt.tagName === 'OPTION') {
          opt.selected = opt._value === this._value;
        }
      }
    }
  }
  get textContent() {
    return this.childNodes.map((c) => c.textContent).join('');
  }
  set textContent(val) {
    const str = val === null || val === undefined ? '' : String(val);
    this.childNodes = [];
    if (str !== '') {
      const t = new FakeTextNode(str);
      t.parentNode = this;
      this.childNodes.push(t);
    }
  }
  append(...nodes) {
    for (const item of nodes) {
      const node = item instanceof FakeNode ? item : new FakeTextNode(String(item));
      node.parentNode = this;
      this.childNodes.push(node);
    }
  }
  replaceChildren(...nodes) {
    this.childNodes = [];
    this.append(...nodes);
  }
  setAttribute(name, value) {
    const v = String(value);
    this._attrs.set(name, v);
    if (name === 'id') this.id = v;
    else if (name === 'class') this.className = v;
    else if (name === 'value') this._value = v;
    else if (name === 'title') this.title = v;
    else if (name === 'hidden') this.hidden = true;
    else if (name === 'disabled') this.disabled = true;
  }
  getAttribute(name) {
    return this._attrs.has(name) ? this._attrs.get(name) : null;
  }
  removeAttribute(name) {
    this._attrs.delete(name);
  }
  addEventListener(type, fn) {
    if (!this._listeners.has(type)) this._listeners.set(type, []);
    this._listeners.get(type).push(fn);
  }
  removeEventListener(type, fn) {
    const arr = this._listeners.get(type);
    if (arr) this._listeners.set(type, arr.filter((f) => f !== fn));
  }
  dispatchEvent(ev) {
    const event = { target: this, preventDefault() {}, ...ev };
    for (const fn of (this._listeners.get(event.type) || [])) {
      fn(event);
    }
  }
  click() {
    this.dispatchEvent({ type: 'click', target: this });
  }
  focus() {}
  _descendants() {
    const out = [];
    const walk = (node) => {
      for (const child of node.childNodes) {
        out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  }
  _matchesSimple(selector) {
    const s = selector.trim();
    if (s === 'input:checked') return this.tagName === 'INPUT' && this.checked;
    if (s === 'input[type="checkbox"]:checked') {
      return this.tagName === 'INPUT' && this.getAttribute('type') === 'checkbox' && this.checked;
    }
    if (s.startsWith('.')) return this.classList.contains(s.slice(1));
    if (s.startsWith('[') && s.endsWith(']')) {
      const inner = s.slice(1, -1);
      const eq = inner.indexOf('=');
      if (eq === -1) return this._attrs.has(inner);
      const key = inner.slice(0, eq).trim();
      const val = inner.slice(eq + 1).trim().replace(/^["']|["']$/g, '');
      return this.getAttribute(key) === val;
    }
    return this.tagName === s.toUpperCase();
  }
  querySelectorAll(selector) {
    return this._descendants().filter((n) => n instanceof FakeElement && n._matchesSimple(selector));
  }
  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
  closest(selector) {
    let cur = this;
    while (cur instanceof FakeElement) {
      if (cur._matchesSimple(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
}

const byId = new Map();
const tagRe = /<([a-zA-Z0-9]+)\b([^>]*)>/g;
let match;
while ((match = tagRe.exec(indexHtml)) !== null) {
  const tag = match[1];
  const attrs = match[2];
  const idMatch = /\bid="([^"]+)"/.exec(attrs);
  if (idMatch) {
    const el = new FakeElement(tag, idMatch[1]);
    if (/\bhidden\b/.test(attrs)) el.hidden = true;
    if (/\bdisabled\b/.test(attrs)) el.disabled = true;
    byId.set(idMatch[1], el);
  }
}

const tabsNav = new FakeElement('nav');
tabsNav.className = 'tabs';

const docListeners = new Map();
const winListeners = new Map();

globalThis.Node = FakeNode;
globalThis.CSS = { escape: (s) => String(s) };
globalThis.location = {
  search: input.search || '',
  hash: '',
  href: 'http://127.0.0.1:8080/' + (input.search || ''),
  origin: 'http://127.0.0.1:8080',
  pathname: '/',
};
globalThis.history = {
  replaceState() {},
};
globalThis.window = {
  isSecureContext: true,
  getSelection: () => null,
  addEventListener(type, fn) {
    if (!winListeners.has(type)) winListeners.set(type, []);
    winListeners.get(type).push(fn);
  },
  dispatchEvent(ev) {
    for (const fn of (winListeners.get(ev.type) || [])) fn(ev);
  },
};
globalThis.document = {
  getElementById(id) {
    return byId.get(id) || null;
  },
  createElement(tag) {
    return new FakeElement(tag);
  },
  createTextNode(text) {
    return new FakeTextNode(text);
  },
  querySelector(selector) {
    if (selector === '.tabs') return tabsNav;
    return null;
  },
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
};

const snapshotQueue = [...input.snapshots];
const updateQueue = [...input.updates];
const recordedRequests = [];

function makeFetchResponse(status, text) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async text() {
      return text;
    },
  };
}

globalThis.fetch = (path, init = {}) => {
  const method = (init.method || 'GET').toUpperCase();
  if (path.startsWith('/api/events/wait')) {
    return new Promise((_resolve, reject) => {
      const abortErr = () => {
        const err = new Error('aborted');
        err.name = 'AbortError';
        reject(err);
      };
      if (init.signal) {
        if (init.signal.aborted) { abortErr(); return; }
        init.signal.addEventListener('abort', abortErr, { once: true });
      }
    });
  }
  let parsedBody = null;
  if (typeof init.body === 'string' && init.body) {
    parsedBody = JSON.parse(init.body);
  }
  recordedRequests.push({ method, path, body: parsedBody });
  if (path.startsWith('/api/snapshot')) {
    const next = snapshotQueue.length > 1 ? snapshotQueue.shift() : snapshotQueue[0];
    return Promise.resolve(makeFetchResponse(next.status, next.body));
  }
  if (path === '/api/resources/update') {
    const next = updateQueue.shift();
    if (!next) {
      return Promise.reject(new Error('Unexpected /api/resources/update call'));
    }
    return Promise.resolve(makeFetchResponse(next.status, next.body));
  }
  return Promise.resolve(makeFetchResponse(404, JSON.stringify({ code: 'NOT_FOUND', message: path })));
};

const flush = () => new Promise((resolve) => setTimeout(resolve, 25));

function extractDiffRows() {
  const panel = byId.get('ed-diff');
  const tbody = panel.querySelector('tbody');
  if (!tbody) return [];
  return tbody.querySelectorAll('tr').map((tr) => tr.querySelectorAll('td').map((td) => td.textContent.trim()));
}

(async () => {
  vm.runInThisContext(appJs, { filename: 'app.js' });
  await flush();

  const initial = {
    ed_group: byId.get('ed-group').value,
    ed_max: byId.get('ed-max').value,
    t_revision: byId.get('t-revision').textContent,
    link_state: byId.get('link-state').dataset.state,
    apply_disabled: byId.get('ed-apply').disabled,
  };

  const steps = [];
  for (const targetMax of input.edits) {
    const maxInput = byId.get('ed-max');
    maxInput.value = String(targetMax);
    maxInput.dispatchEvent({ type: 'input' });

    byId.get('ed-dryrun').click();
    await flush();

    const afterDry = {
      diff_hidden: byId.get('ed-diff').hidden,
      diff_text: byId.get('ed-diff').textContent,
      diff_rows: extractDiffRows(),
      ed_status: byId.get('ed-status').textContent,
      apply_disabled: byId.get('ed-apply').disabled,
    };

    byId.get('ed-apply').click();
    await flush();

    const afterApply = {
      ed_status: byId.get('ed-status').textContent,
      diff_hidden: byId.get('ed-diff').hidden,
      t_revision: byId.get('t-revision').textContent,
      ed_max: byId.get('ed-max').value,
      apply_disabled: byId.get('ed-apply').disabled,
    };

    steps.push({ targetMax, afterDry, afterApply });
  }

  window.dispatchEvent({ type: 'pagehide' });
  process.stdout.write(JSON.stringify({ initial, steps, requests: recordedRequests }));
  process.exit(0);
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


def _run_app_js_in_node(*, snapshots, updates, edits, search="?project_id=alpha"):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed on PATH")
    payload = {
        "index_html_path": str(CONSOLE_STATIC / "index.html"),
        "app_js_path": str(CONSOLE_STATIC / "app.js"),
        "search": search,
        "snapshots": snapshots,
        "updates": updates,
        "edits": edits,
    }
    proc = subprocess.run(
        [node, "-e", _NODE_APP_JS_HARNESS],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"Node execution of real app.js failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def live_app_js_round_trip():
    """Run real 2 -> 3 -> 2 updates on live ConsoleServer and replay exact responses in Node app.js."""
    directory = TemporaryDirectory(prefix="cc-m6-node-")
    fixture = ControllerFixture(Path(directory.name).resolve())
    daemon = None
    client = None
    try:
        _write_v1_resources(fixture.resource_source, max_concurrent=2, harness="native")
        fixture.restart()
        fixture.ready_project("alpha")
        fixture.observe_native()
        fixture.controller.close()

        daemon = LocalDelivery(fixture.state_dir, fixture.root, fixture.resource_source)
        daemon.start()
        client = _launch_console_raw(daemon, fixture.state_dir)
        client.authenticate_cookie()

        status, _, snap0_body = client.cookie_request("GET", "/api/snapshot?project_id=alpha")
        assert status == 200, snap0_body
        rev0 = json.loads(snap0_body)["overview"]["configuration_revision"]

        status, _, dry_up_body = client.cookie_request(
            "POST",
            "/api/resources/update",
            {
                "scope_id": "authority",
                "expected_configuration_revision": rev0,
                "dry_run": True,
                "changes": {"groups": {"default": {"maxConcurrent": 3}}},
            },
        )
        assert status == 200, dry_up_body
        dry_up_env = json.loads(dry_up_body)
        assert dry_up_env["accepted"] is True and isinstance(dry_up_env["result"], dict)
        rev3 = dry_up_env["result"]["target_configuration_revision"]

        status, _, apply_up_body = client.cookie_request(
            "POST",
            "/api/resources/update",
            {
                "scope_id": "authority",
                "request_id": "m6-node-apply-up",
                "expected_configuration_revision": rev0,
                "dry_run": False,
                "changes": {"groups": {"default": {"maxConcurrent": 3}}},
            },
        )
        assert status == 200, apply_up_body
        apply_up_env = json.loads(apply_up_body)
        backup_up = apply_up_env["result"]["backup_ref"]

        status, _, snap1_body = client.cookie_request("GET", "/api/snapshot?project_id=alpha")
        assert status == 200, snap1_body

        status, _, dry_down_body = client.cookie_request(
            "POST",
            "/api/resources/update",
            {
                "scope_id": "authority",
                "expected_configuration_revision": rev3,
                "dry_run": True,
                "changes": {"groups": {"default": {"maxConcurrent": 2}}},
            },
        )
        assert status == 200, dry_down_body
        dry_down_env = json.loads(dry_down_body)
        assert dry_down_env["accepted"] is True and isinstance(dry_down_env["result"], dict)

        status, _, apply_down_body = client.cookie_request(
            "POST",
            "/api/resources/update",
            {
                "scope_id": "authority",
                "request_id": "m6-node-apply-down",
                "expected_configuration_revision": rev3,
                "dry_run": False,
                "changes": {"groups": {"default": {"maxConcurrent": 2}}},
            },
        )
        assert status == 200, apply_down_body
        apply_down_env = json.loads(apply_down_body)
        backup_down = apply_down_env["result"]["backup_ref"]

        status, _, snap2_body = client.cookie_request("GET", "/api/snapshot?project_id=alpha")
        assert status == 200, snap2_body

        outcome = _run_app_js_in_node(
            snapshots=[
                {"status": 200, "body": snap0_body},
                {"status": 200, "body": snap1_body},
                {"status": 200, "body": snap2_body},
            ],
            updates=[
                {"status": 200, "body": dry_up_body},
                {"status": 200, "body": apply_up_body},
                {"status": 200, "body": dry_down_body},
                {"status": 200, "body": apply_down_body},
            ],
            edits=[3, 2],
        )
        yield {
            "rev0": rev0,
            "rev3": rev3,
            "backup_up": backup_up,
            "backup_down": backup_down,
            "outcome": outcome,
        }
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


# --- 1. R17 (C02): Console Dry-Run & Apply Real HTTP Response Unpacking ---


def test_console_resources_update_round_trip_http_envelope_and_strict_csp(live_console):
    # Verify strict CSP headers and zero secret leakage on HTML and static assets.
    for path in ("/", "/assets/app.js", "/assets/styles.css"):
        status, headers, body = live_console.raw_request("GET", path)
        assert status == 200, (path, status, body)
        _assert_strict_csp(headers)
        _assert_secret_free(body, live_console.all_secrets)

    status, _, snap0_body = live_console.cookie_request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap0_body
    snap0 = json.loads(snap0_body)
    rev0 = snap0["overview"]["configuration_revision"]
    assert snap0["overview"]["groups"]["default"]["maxConcurrent"] == 2
    _assert_secret_free(snap0_body, live_console.all_secrets)

    # 1) 2 -> 3 Dry-Run: wrapped response, non-empty diff, applied=False, zero disk writes.
    before_files = _config_snapshot(live_console.daemon.resources, live_console.state_dir)
    before_digest = hashlib.sha256(live_console.daemon.resources.read_bytes()).hexdigest()

    status, _, dry_up_body = live_console.cookie_request(
        "POST",
        "/api/resources/update",
        {
            "scope_id": "authority",
            "expected_configuration_revision": rev0,
            "dry_run": True,
            "changes": {"groups": {"default": {"maxConcurrent": 3}}},
        },
    )
    assert status == 200, dry_up_body
    dry_up_env = json.loads(dry_up_body)
    assert dry_up_env.get("accepted") is True, dry_up_env
    assert isinstance(dry_up_env.get("result"), dict), dry_up_env
    dry_up = dry_up_env["result"]
    assert dry_up["dry_run"] is True
    assert dry_up["applied"] is False
    assert dry_up["previous_configuration_revision"] == rev0
    target_rev_3 = dry_up["target_configuration_revision"]
    assert isinstance(target_rev_3, str) and target_rev_3 and target_rev_3 != rev0
    assert any(
        entry.get("path") == "/groups/default/maxConcurrent"
        and entry.get("before") == 2
        and entry.get("after") == 3
        for entry in dry_up.get("diff", [])
    ), dry_up
    assert _config_snapshot(live_console.daemon.resources, live_console.state_dir) == before_files
    assert hashlib.sha256(live_console.daemon.resources.read_bytes()).hexdigest() == before_digest
    _assert_secret_free(dry_up_body, live_console.all_secrets)

    # 2) 2 -> 3 Apply: persists to disk with backup_ref and updates configuration_revision.
    status, _, apply_up_body = live_console.cookie_request(
        "POST",
        "/api/resources/update",
        {
            "scope_id": "authority",
            "request_id": "m6-r17-apply-2-to-3",
            "expected_configuration_revision": rev0,
            "dry_run": False,
            "changes": {"groups": {"default": {"maxConcurrent": 3}}},
        },
    )
    assert status == 200, apply_up_body
    apply_up_env = json.loads(apply_up_body)
    assert apply_up_env.get("accepted") is True, apply_up_env
    apply_up = apply_up_env["result"]
    assert apply_up["dry_run"] is False
    assert apply_up["applied"] is True
    assert apply_up["configuration_revision"] == target_rev_3
    assert isinstance(apply_up.get("backup_ref"), str) and apply_up["backup_ref"].strip()
    assert json.loads(live_console.daemon.resources.read_text(encoding="utf-8"))["groups"]["default"]["maxConcurrent"] == 3
    _assert_secret_free(apply_up_body, live_console.all_secrets)

    status, _, snap1_body = live_console.cookie_request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap1_body
    snap1 = json.loads(snap1_body)
    assert snap1["overview"]["configuration_revision"] == target_rev_3
    assert snap1["overview"]["groups"]["default"]["maxConcurrent"] == 3

    # 3) Reverse 3 -> 2 Dry-Run: zero disk writes, target_configuration_revision returns to rev0.
    mid_files = _config_snapshot(live_console.daemon.resources, live_console.state_dir)
    mid_digest = hashlib.sha256(live_console.daemon.resources.read_bytes()).hexdigest()

    status, _, dry_down_body = live_console.cookie_request(
        "POST",
        "/api/resources/update",
        {
            "scope_id": "authority",
            "expected_configuration_revision": target_rev_3,
            "dry_run": True,
            "changes": {"groups": {"default": {"maxConcurrent": 2}}},
        },
    )
    assert status == 200, dry_down_body
    dry_down_env = json.loads(dry_down_body)
    assert dry_down_env.get("accepted") is True, dry_down_env
    dry_down = dry_down_env["result"]
    assert dry_down["dry_run"] is True
    assert dry_down["applied"] is False
    assert dry_down["previous_configuration_revision"] == target_rev_3
    assert dry_down["target_configuration_revision"] == rev0
    assert any(
        entry.get("path") == "/groups/default/maxConcurrent"
        and entry.get("before") == 3
        and entry.get("after") == 2
        for entry in dry_down.get("diff", [])
    ), dry_down
    assert _config_snapshot(live_console.daemon.resources, live_console.state_dir) == mid_files
    assert hashlib.sha256(live_console.daemon.resources.read_bytes()).hexdigest() == mid_digest
    _assert_secret_free(dry_down_body, live_console.all_secrets)

    # 4) Reverse 3 -> 2 Apply: restores disk value and revision cleanly.
    status, _, apply_down_body = live_console.cookie_request(
        "POST",
        "/api/resources/update",
        {
            "scope_id": "authority",
            "request_id": "m6-r17-apply-3-to-2",
            "expected_configuration_revision": target_rev_3,
            "dry_run": False,
            "changes": {"groups": {"default": {"maxConcurrent": 2}}},
        },
    )
    assert status == 200, apply_down_body
    apply_down_env = json.loads(apply_down_body)
    assert apply_down_env.get("accepted") is True, apply_down_env
    apply_down = apply_down_env["result"]
    assert apply_down["dry_run"] is False
    assert apply_down["applied"] is True
    assert apply_down["configuration_revision"] == rev0
    assert isinstance(apply_down.get("backup_ref"), str) and apply_down["backup_ref"].strip()
    assert json.loads(live_console.daemon.resources.read_text(encoding="utf-8"))["groups"]["default"]["maxConcurrent"] == 2
    _assert_secret_free(apply_down_body, live_console.all_secrets)

    status, _, snap2_body = live_console.cookie_request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap2_body
    snap2 = json.loads(snap2_body)
    assert snap2["overview"]["configuration_revision"] == rev0
    assert snap2["overview"]["groups"]["default"]["maxConcurrent"] == 2


def test_real_app_js_dry_run_unpacks_wrapped_server_response_in_node(live_app_js_round_trip):
    """Real app.js runDryRun() must unpack wrapped responses and render revision + JSON Pointer diff."""
    rev0 = live_app_js_round_trip["rev0"]
    rev3 = live_app_js_round_trip["rev3"]
    outcome = live_app_js_round_trip["outcome"]
    short0 = _short_rev(rev0)
    short3 = _short_rev(rev3)

    assert outcome["initial"]["ed_group"] == "default"
    assert outcome["initial"]["ed_max"] == "2"
    assert outcome["initial"]["t_revision"] == short0
    assert outcome["initial"]["link_state"] == "live"
    assert outcome["initial"]["apply_disabled"] is True

    update_reqs = [req["body"] for req in outcome["requests"] if req["path"] == "/api/resources/update"]
    assert len(update_reqs) == 4, update_reqs
    for req in update_reqs:
        assert req.get("source") != "coco-console", req
        assert req.get("scope_id") == "authority", req
    assert update_reqs[0]["dry_run"] is True and update_reqs[0]["expected_configuration_revision"] == rev0
    assert update_reqs[2]["dry_run"] is True and update_reqs[2]["expected_configuration_revision"] == rev3

    # 2 -> 3 Dry-Run DOM assertions.
    dry_up = outcome["steps"][0]["afterDry"]
    assert dry_up["diff_hidden"] is False
    assert dry_up["apply_disabled"] is False
    norm_up = " ".join(dry_up["diff_text"].split())
    assert short0 in norm_up, norm_up
    assert short3 in norm_up, norm_up
    assert "→ —" not in norm_up, norm_up
    assert "没有字段差异" not in norm_up, norm_up
    assert "/groups/default/maxConcurrent" in norm_up, norm_up
    assert ["/groups/default/maxConcurrent", "2", "3"] in dry_up["diff_rows"], dry_up["diff_rows"]

    # 3 -> 2 Reverse Dry-Run DOM assertions.
    dry_down = outcome["steps"][1]["afterDry"]
    assert dry_down["diff_hidden"] is False
    norm_down = " ".join(dry_down["diff_text"].split())
    assert short3 in norm_down, norm_down
    assert short0 in norm_down, norm_down
    assert "→ —" not in norm_down, norm_down
    assert "没有字段差异" not in norm_down, norm_down
    assert ["/groups/default/maxConcurrent", "3", "2"] in dry_down["diff_rows"], dry_down["diff_rows"]


def test_real_app_js_apply_unpacks_wrapped_server_response_in_node(live_app_js_round_trip):
    """Real app.js runApply() must unpack wrapped responses and render real new revision + backup_ref."""
    rev0 = live_app_js_round_trip["rev0"]
    rev3 = live_app_js_round_trip["rev3"]
    backup_up = live_app_js_round_trip["backup_up"]
    backup_down = live_app_js_round_trip["backup_down"]
    outcome = live_app_js_round_trip["outcome"]
    short0 = _short_rev(rev0)
    short3 = _short_rev(rev3)

    update_reqs = [req["body"] for req in outcome["requests"] if req["path"] == "/api/resources/update"]
    assert update_reqs[1]["dry_run"] is False and update_reqs[1].get("request_id")
    assert update_reqs[1]["expected_configuration_revision"] == rev0
    assert update_reqs[3]["dry_run"] is False and update_reqs[3].get("request_id")
    assert update_reqs[3]["expected_configuration_revision"] == rev3

    # 2 -> 3 Apply DOM assertions.
    apply_up = outcome["steps"][0]["afterApply"]
    norm_up_status = " ".join(apply_up["ed_status"].split())
    assert short3 in norm_up_status, norm_up_status
    assert "新修订 —" not in norm_up_status, norm_up_status
    assert backup_up in norm_up_status, norm_up_status
    assert apply_up["t_revision"] == short3
    assert apply_up["ed_max"] == "3"

    # 3 -> 2 Reverse Apply DOM assertions.
    apply_down = outcome["steps"][1]["afterApply"]
    norm_down_status = " ".join(apply_down["ed_status"].split())
    assert short0 in norm_down_status, norm_down_status
    assert "新修订 —" not in norm_down_status, norm_down_status
    assert backup_down in norm_down_status, norm_down_status
    assert apply_down["t_revision"] == short0
    assert apply_down["ed_max"] == "2"


def test_real_app_js_preserves_flat_update_response_compatibility_in_node(live_console):
    """Unwrapping wrapped envelopes must remain compatible with flat update objects."""
    status, _, snap0_body = live_console.cookie_request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap0_body
    rev0 = json.loads(snap0_body)["overview"]["configuration_revision"]

    status, _, dry_body = live_console.cookie_request(
        "POST",
        "/api/resources/update",
        {
            "scope_id": "authority",
            "expected_configuration_revision": rev0,
            "dry_run": True,
            "changes": {"groups": {"default": {"maxConcurrent": 3}}},
        },
    )
    assert status == 200, dry_body
    flat_dry = json.loads(dry_body)["result"]
    rev3 = flat_dry["target_configuration_revision"]

    status, _, apply_body = live_console.cookie_request(
        "POST",
        "/api/resources/update",
        {
            "scope_id": "authority",
            "request_id": "m6-flat-compat-apply",
            "expected_configuration_revision": rev0,
            "dry_run": False,
            "changes": {"groups": {"default": {"maxConcurrent": 3}}},
        },
    )
    assert status == 200, apply_body
    flat_apply = json.loads(apply_body)["result"]

    status, _, snap1_body = live_console.cookie_request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap1_body

    outcome = _run_app_js_in_node(
        snapshots=[
            {"status": 200, "body": snap0_body},
            {"status": 200, "body": snap1_body},
        ],
        updates=[
            {"status": 200, "body": json.dumps(flat_dry)},
            {"status": 200, "body": json.dumps(flat_apply)},
        ],
        edits=[3],
    )

    short3 = _short_rev(rev3)
    dry_dom = outcome["steps"][0]["afterDry"]
    assert short3 in dry_dom["diff_text"]
    assert ["/groups/default/maxConcurrent", "2", "3"] in dry_dom["diff_rows"]
    apply_dom = outcome["steps"][0]["afterApply"]
    assert short3 in apply_dom["ed_status"]
    assert flat_apply["backup_ref"] in apply_dom["ed_status"]


# --- 2. R17 (C04): Strict One-Time /auth?ticket=... Redemption ---


def test_console_auth_ticket_is_strictly_one_time_and_preserves_header_auth(unauth_console):
    # Unauthenticated access to protected API must fail with 403 AUTH_REQUIRED.
    status, _, unauth_body = unauth_console.raw_request("GET", "/api/snapshot?project_id=alpha")
    assert status == 403, unauth_body
    assert json.loads(unauth_body).get("code") == "AUTH_REQUIRED"
    _assert_secret_free(unauth_body, unauth_console.all_secrets)

    # Wrong and missing ticket must return 403 AUTH_REQUIRED with no Set-Cookie and must not consume valid ticket.
    for bad_path in ("/auth?ticket=definitely-wrong-ticket", "/auth"):
        status, headers, body = unauth_console.raw_request("GET", bad_path)
        assert status == 403, (bad_path, status, body)
        assert json.loads(body).get("code") == "AUTH_REQUIRED", body
        assert not [v for k, v in headers if k.lower() == "set-cookie"], headers
        _assert_secret_free(body, unauth_console.all_secrets)

    # HEAD /auth?ticket=<ticket> must NOT consume the one-time ticket.
    for _ in range(2):
        status, _, _ = unauth_console.raw_request("HEAD", f"/auth?ticket={unauth_console.ticket}")
        assert status in {200, 204, 303}, f"Unexpected HEAD /auth status: {status}"

    # First GET /auth?ticket=<ticket> succeeds with 303 + HttpOnly; SameSite=Strict Set-Cookie.
    status, headers, body = unauth_console.authenticate_cookie()
    assert status == 303
    header_map = {key.lower(): value for key, value in headers}
    assert header_map.get("location", "").startswith("/"), headers
    _assert_strict_csp(headers)
    _assert_secret_free(body, unauth_console.all_secrets)

    # First authenticated Cookie session stays valid across repeated /api/snapshot calls.
    for _ in range(3):
        status, _, snap_body = unauth_console.cookie_request("GET", "/api/snapshot?project_id=alpha")
        assert status == 200, snap_body
        snap = json.loads(snap_body)
        assert {"overview", "brief", "cursor"} <= set(snap.keys())
        _assert_secret_free(snap_body, unauth_console.all_secrets)

    # Second independent unauthenticated HTTP client (no Cookie header) reusing the same ticket
    # MUST receive HTTP 403, code == "AUTH_REQUIRED", NO Set-Cookie, and a clear used/expired message.
    status, replay_headers, replay_body = unauth_console.raw_request(
        "GET", f"/auth?ticket={unauth_console.ticket}"
    )
    assert status == 403, f"Replayed /auth?ticket=... must return 403, got {status}: {replay_body}"
    replay_set_cookies = [v for k, v in replay_headers if k.lower() == "set-cookie"]
    assert not replay_set_cookies, f"Replayed /auth must NOT issue Set-Cookie: {replay_headers}"
    replay_error = json.loads(replay_body)
    assert replay_error.get("code") == "AUTH_REQUIRED", replay_error
    msg = replay_error.get("message", "")
    assert isinstance(msg, str) and msg.strip(), replay_error
    msg_lower = msg.lower()
    used_tokens = (
        "used", "consumed", "redeemed", "expired", "one-time", "already",
        "已使用", "已消费", "已兑换", "已失效", "一次性", "失效",
    )
    assert any(token in msg_lower or token in msg for token in used_tokens), (
        f"Replay 403 message must explain the one-time ticket was already used/expired: {replay_error}"
    )
    _assert_secret_free(replay_body, unauth_console.all_secrets)

    # Original Cookie session still works after the rejected ticket replay.
    status, _, snap_after_replay = unauth_console.cookie_request("GET", "/api/snapshot?project_id=alpha")
    assert status == 200, snap_after_replay

    # Programmatic X-CoCo-Console-Token header auth remains backward-compatible (M3) even after /auth consumption.
    for _ in range(2):
        status, _, header_auth_body = unauth_console.raw_request(
            "GET",
            "/api/snapshot?project_id=alpha",
            headers={"X-CoCo-Console-Token": unauth_console.ticket},
        )
        assert status == 200, header_auth_body
        assert {"overview", "brief", "cursor"} <= set(json.loads(header_auth_body).keys())
        _assert_secret_free(header_auth_body, unauth_console.all_secrets)


# --- 3. R18 (C03): Precondition-Aware project.brief.next_actions Across 5 Real States ---


def _parse_cli_action_command(command):
    assert isinstance(command, str) and command.strip(), command
    tokens = shlex.split(command)
    assert tokens and tokens[0] == "deliveryctl", f"Expected deliveryctl CLI command: {command}"
    index = 1
    while index < len(tokens) and tokens[index].startswith("--"):
        index += 2
    assert index < len(tokens), f"Missing command name in: {command}"
    cmd_name = tokens[index]
    assert "--payload" in tokens[index + 1 :], f"Missing --payload in: {command}"
    payload_idx = tokens.index("--payload", index + 1)
    assert payload_idx + 1 < len(tokens), f"Missing payload value in: {command}"
    payload = json.loads(tokens[payload_idx + 1])
    assert isinstance(payload, dict), payload
    return cmd_name, payload


def _assert_next_actions_shape(actions):
    assert isinstance(actions, list) and len(actions) >= 1, f"Expected non-empty next_actions: {actions}"
    for item in actions:
        assert isinstance(item, dict), item
        for field in ("code", "summary", "command"):
            assert isinstance(item.get(field), str) and item[field].strip(), (field, item)


def _dispatch_and_submit_native(
    daemon,
    scope,
    *,
    task_id,
    base_sha,
    req_prefix,
    files=None,
    extra_outputs=(),
):
    task_before = daemon.cli("task.get", scope_id=scope, task_id=task_id)
    dispatched = daemon.cli(
        "task.dispatch",
        scope_id=scope,
        request_id=f"{req_prefix}-dispatch",
        task_id=task_id,
        expected_revision=task_before["task_revision"],
        config_groups=["default"],
        workspace_prepare={"branch": f"coco/{task_id}", "base_commit": base_sha},
    )["result"]
    assert dispatched["dispatch_state"] == "AWAITING_HOST_LAUNCH", dispatched
    begin_payload = dispatched["host_action"]["begin_payload"]
    begun = daemon.cli("subagent.begin", **begin_payload)["result"]
    bound = daemon.cli(
        "subagent.bind",
        scope_id=scope,
        request_id=f"{req_prefix}-bind",
        attempt_id=begun["attempt_id"],
        expected_revision=begun["revision"],
        handle=f"independent:{task_id}:{begun['attempt_id']}",
    )["result"]
    task_now = daemon.cli("task.get", scope_id=scope, task_id=task_id)
    outputs = []
    head = None
    if files:
        head = commit_files(Path(task_now["workspace"]), files)
        outputs.append({"kind": "git_commit", "ref": head})
    outputs.extend(extra_outputs)
    epoch = daemon.cli("project.status", scope_id=scope)["project"]["epoch"]
    submitted = daemon.cli(
        "task.submit_result",
        scope_id=scope,
        request_id=f"{req_prefix}-submit",
        attempt_id=bound["attempt_id"],
        expected_revision=task_now["task_revision"],
        execution_ended=True,
        exit_code=0,
        manifest={
            "schema_version": 1,
            "project_id": scope,
            "task_id": task_id,
            "task_revision": task_now["task_revision"],
            "task_brief_digest": task_now["brief_digest"],
            "attempt_id": bound["attempt_id"],
            "authority_epoch": epoch,
            "outcome": "OUTPUT_READY",
            "outputs": outputs,
        },
    )["result"]
    assert submitted["state"] == "OUTPUT_READY", submitted
    return submitted, bound["attempt_id"], head


@pytest.fixture(scope="module")
def five_state_briefs():
    """Drive one real LocalDelivery project through all 5 delivery states and capture each brief."""
    scope = "m6-nav"
    with TemporaryDirectory(prefix="cc-m6-nav-") as directory:
        root = Path(directory).resolve()
        home = root / "home"
        home.mkdir(mode=0o700)
        os.chmod(home, 0o700)
        resources = root / "resources.json"
        _write_v1_resources(resources, max_concurrent=2, harness="native")

        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        base_sha = commit_files(
            repo,
            {
                "textproc/__init__.py": "raise NotImplementedError('Implement reviewed Oracle')\n",
                "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n',
                "README.md": "M6 navigation contract fixture.\n",
            },
        )

        daemon = LocalDelivery(home, root, resources)
        try:
            daemon.start()
            daemon.cli(
                "resources.observe",
                scope_id="authority",
                request_id="obs-native",
                observation={"signal": "HOST_EXPOSED", "source": "local_fixture", "harness": "native"},
            )
            daemon.cli(
                "project.register",
                scope_id=scope,
                request_id="reg-1",
                expected_absent=True,
                repository_id="local-m6-nav",
                name="M6 Navigation Fixture",
                target_branch="main",
                workspace=str(repo),
                policy={},
            )
            baseline_ref = daemon.cli(
                "baseline.confirm",
                scope_id=scope,
                request_id="base-1",
                expected_revision=0,
                baseline={"requirements": ["R18-NAV"]},
                raw_message="Approve M6 navigation fixture baseline.",
                actor_id="owner",
            )["result"]["baseline_ref"]
            # Deliberately list t-dev before t-oracle and t-oracle before t-test so naive
            # list-order picks fail both Oracle-precondition and verification-kind selection.
            daemon.cli(
                "plan.commit",
                scope_id=scope,
                request_id="plan-1",
                expected_revision=0,
                baseline_ref=baseline_ref,
                tasks=[
                    {
                        "task_id": "t-dev",
                        "role": "develop",
                        "kind": "change",
                        "goal": "Implement textproc against frozen Oracle",
                        "owned_paths": ["textproc"],
                        "dependencies": [],
                        "deliver_to": "local",
                    },
                    {
                        "task_id": "t-oracle",
                        "role": "test",
                        "kind": "analysis",
                        "goal": "Author independent behavioral Oracle",
                        "owned_paths": ["docs/oracle"],
                        "dependencies": [],
                        "deliver_to": "local",
                    },
                    {
                        "task_id": "t-test",
                        "role": "test",
                        "kind": "verification",
                        "goal": "Author independent verification suite",
                        "owned_paths": ["tests"],
                        "dependencies": [],
                        "deliver_to": "local",
                    },
                ],
            )
            daemon.cli("run.start", scope_id=scope, request_id="start-1", expected_revision=0)

            # State 1: t-oracle (test/analysis) OUTPUT_READY, t-test READY, t-dev READY, 0 Oracles.
            oracle_obj_ref = daemon.cli(
                "object.put",
                scope_id=scope,
                request_id="put-oracle-doc",
                content="# Independent Oracle\n" + SUITE,
            )["result"]["object_ref"]
            _, oracle_attempt_id, _ = _dispatch_and_submit_native(
                daemon,
                scope,
                task_id="t-oracle",
                base_sha=base_sha,
                req_prefix="oracle",
                extra_outputs=[{"kind": "object", "ref": oracle_obj_ref}],
            )
            t_oracle_rec = daemon.cli("task.get", scope_id=scope, task_id="t-oracle")
            assert t_oracle_rec["task_revision"] == 2, t_oracle_rec
            manifest = json.loads(
                daemon.cli("object.get", scope_id=scope, object_ref=t_oracle_rec["output_manifest_ref"])["content"]
            )
            assert any(item.get("ref") == oracle_obj_ref for item in manifest["outputs"]), manifest
            brief1 = daemon.cli("project.brief", scope_id=scope)

            # State 2: Draft Oracle exists.
            draft_oracle = daemon.cli(
                "oracle.draft",
                scope_id=scope,
                request_id="draft-oracle-1",
                task_id="t-oracle",
                expected_revision=t_oracle_rec["task_revision"],
                author_attempt_id=oracle_attempt_id,
                content_ref=oracle_obj_ref,
                oracle_id="oracle-v1",
                target_task_ids=["t-dev"],
            )["result"]
            assert draft_oracle["state"] == "draft"
            brief2 = daemon.cli("project.brief", scope_id=scope)

            # State 3: Frozen Oracle exists, t-test OUTPUT_READY, t-dev READY.
            review_ref = daemon.cli(
                "object.put",
                scope_id=scope,
                request_id="put-review-doc",
                content="Leader reviewed and accepted oracle-v1.",
            )["result"]["object_ref"]
            frozen_oracle = daemon.cli(
                "oracle.review",
                scope_id=scope,
                request_id="review-oracle-1",
                oracle_id="oracle-v1",
                expected_revision=draft_oracle["revision"],
                review_ref=review_ref,
                outcome="accepted",
            )["result"]
            assert frozen_oracle["state"] == "frozen"

            _dispatch_and_submit_native(
                daemon,
                scope,
                task_id="t-test",
                base_sha=base_sha,
                req_prefix="test",
                files={"tests/test_textproc.py": SUITE},
            )
            t_dev_ready = daemon.cli("task.get", scope_id=scope, task_id="t-dev")
            assert t_dev_ready["state"] == "READY"
            brief3 = daemon.cli("project.brief", scope_id=scope)

            # State 4: Frozen Oracle, t-oracle/t-test/t-dev all OUTPUT_READY, 0 verifications.
            buggy_impl = IMPLEMENTATION.replace("return len(value.split())", "return 999")
            _dispatch_and_submit_native(
                daemon,
                scope,
                task_id="t-dev",
                base_sha=base_sha,
                req_prefix="dev",
                files={"textproc/__init__.py": buggy_impl},
            )
            brief4 = daemon.cli("project.brief", scope_id=scope)

            # State 5: Current t-dev attempt has FAILED local_verification and no PASSED receipt.
            ver_result = daemon.cli(
                "verification.local",
                scope_id=scope,
                request_id="verify-fail-1",
                test_task_id="t-test",
                develop_task_id="t-dev",
                test_targets=["tests/test_textproc.py"],
                wall_seconds=30,
            )["result"]
            assert ver_result["status"] == "FAILED", ver_result
            assert ver_result["failure_class"] == "VERIFICATION_TESTS_FAILED", ver_result
            assert ver_result["failed_cases"], ver_result
            assert ver_result["closed_task_ids"] == []
            t_dev_after_fail = daemon.cli("task.get", scope_id=scope, task_id="t-dev")
            assert t_dev_after_fail["state"] == "OUTPUT_READY"
            brief5 = daemon.cli("project.brief", scope_id=scope)

            yield {
                "scope": scope,
                "brief1": brief1,
                "t_oracle_rec": t_oracle_rec,
                "oracle_attempt_id": oracle_attempt_id,
                "oracle_obj_ref": oracle_obj_ref,
                "brief2": brief2,
                "draft_oracle": draft_oracle,
                "brief3": brief3,
                "t_dev_ready": t_dev_ready,
                "brief4": brief4,
                "brief5": brief5,
                "t_dev_after_fail": t_dev_after_fail,
            }
        finally:
            daemon.close()


def test_brief_state1_recommends_register_oracle_and_blocks_unready_dev(five_state_briefs):
    scope = five_state_briefs["scope"]
    t_oracle_rec = five_state_briefs["t_oracle_rec"]
    actions = five_state_briefs["brief1"].get("next_actions")
    _assert_next_actions_shape(actions)

    assert actions[0]["code"] == "REGISTER_ORACLE", actions
    cmd_name, cmd_payload = _parse_cli_action_command(actions[0]["command"])
    assert cmd_name == "oracle.register", actions[0]
    validate_command_payload("oracle.register", cmd_payload)
    assert cmd_payload["scope_id"] == scope
    assert cmd_payload["task_id"] == "t-oracle"
    assert cmd_payload["expected_revision"] == t_oracle_rec["task_revision"]
    assert cmd_payload["author_attempt_id"] == five_state_briefs["oracle_attempt_id"]
    assert cmd_payload["content_ref"] == five_state_briefs["oracle_obj_ref"]
    assert "t-dev" in cmd_payload.get("target_task_ids", []), cmd_payload

    for action in actions:
        if action["code"] == "DISPATCH_TASK":
            _, dispatch_payload = _parse_cli_action_command(action["command"])
            assert dispatch_payload.get("task_id") != "t-dev", (
                f"Must not recommend dispatching unready t-dev before Oracle registration: {actions}"
            )
        assert action["code"] != "VERIFY_LOCAL", (
            f"Must not recommend VERIFY_LOCAL before Develop output is ready: {actions}"
        )
        assert "<develop-task-id>" not in action["command"], action


def test_brief_state2_recommends_review_oracle_when_draft_exists(five_state_briefs):
    scope = five_state_briefs["scope"]
    draft_oracle = five_state_briefs["draft_oracle"]
    actions = five_state_briefs["brief2"].get("next_actions")
    _assert_next_actions_shape(actions)

    assert actions[0]["code"] == "REVIEW_ORACLE", actions
    cmd_name, cmd_payload = _parse_cli_action_command(actions[0]["command"])
    assert cmd_name == "oracle.review", actions[0]
    validate_command_payload("oracle.review", cmd_payload)
    assert cmd_payload["scope_id"] == scope
    assert cmd_payload["oracle_id"] == "oracle-v1"
    assert cmd_payload["expected_revision"] == draft_oracle["revision"]

    for action in actions:
        assert action["code"] != "REGISTER_ORACLE", actions
        if action["code"] == "DISPATCH_TASK":
            _, dispatch_payload = _parse_cli_action_command(action["command"])
            assert dispatch_payload.get("task_id") != "t-dev", (
                f"Must not dispatch t-dev while Oracle is still draft: {actions}"
            )
        assert action["code"] != "VERIFY_LOCAL", actions
        assert "<develop-task-id>" not in action["command"], action


def test_brief_state3_recommends_dispatch_dev_after_oracle_frozen(five_state_briefs):
    scope = five_state_briefs["scope"]
    t_dev_ready = five_state_briefs["t_dev_ready"]
    actions = five_state_briefs["brief3"].get("next_actions")
    _assert_next_actions_shape(actions)

    assert actions[0]["code"] == "DISPATCH_TASK", actions
    cmd_name, cmd_payload = _parse_cli_action_command(actions[0]["command"])
    assert cmd_name == "task.dispatch", actions[0]
    validate_command_payload("task.dispatch", cmd_payload)
    assert cmd_payload["scope_id"] == scope
    assert cmd_payload["task_id"] == "t-dev"
    assert cmd_payload["expected_revision"] == t_dev_ready["task_revision"]

    assert not any(a["code"] in {"REGISTER_ORACLE", "REVIEW_ORACLE", "VERIFY_LOCAL"} for a in actions), actions
    assert all("<develop-task-id>" not in a["command"] for a in actions), actions


def test_brief_state4_recommends_verify_local_using_verification_task_not_oracle(five_state_briefs):
    scope = five_state_briefs["scope"]
    actions = five_state_briefs["brief4"].get("next_actions")
    _assert_next_actions_shape(actions)

    assert actions[0]["code"] == "VERIFY_LOCAL", actions
    cmd_name, cmd_payload = _parse_cli_action_command(actions[0]["command"])
    assert cmd_name == "verification.local", actions[0]
    validate_command_payload("verification.local", cmd_payload)
    assert cmd_payload["scope_id"] == scope
    assert cmd_payload["test_task_id"] == "t-test", (
        f"VERIFY_LOCAL must choose verification task 't-test', never analysis task 't-oracle': {actions[0]}"
    )
    assert cmd_payload["develop_task_id"] == "t-dev", actions[0]
    assert "<" not in actions[0]["command"] and ">" not in actions[0]["command"], actions[0]


def test_brief_state5_recommends_retry_failed_verification_after_failed_run(five_state_briefs):
    scope = five_state_briefs["scope"]
    t_dev_after_fail = five_state_briefs["t_dev_after_fail"]
    actions = five_state_briefs["brief5"].get("next_actions")
    _assert_next_actions_shape(actions)

    assert actions[0]["code"] == "RETRY_FAILED_VERIFICATION", actions
    cmd_name, cmd_payload = _parse_cli_action_command(actions[0]["command"])
    assert cmd_name == "task.retry", actions[0]
    assert cmd_payload["scope_id"] == scope
    assert cmd_payload["task_id"] == "t-dev"
    assert cmd_payload["expected_revision"] == t_dev_after_fail["revision"], (
        f"task.retry expected_revision must match task['revision'] ({t_dev_after_fail['revision']}): {cmd_payload}"
    )
    assert isinstance(cmd_payload.get("request_id"), str) and cmd_payload["request_id"].strip()
    assert isinstance(cmd_payload.get("reason"), str) and cmd_payload["reason"].strip()
    assert not any(a["code"] == "VERIFY_LOCAL" for a in actions), (
        f"Must not repeat VERIFY_LOCAL for an already-failed Develop attempt: {actions}"
    )
    failure_context = actions[0]["summary"] + " " + cmd_payload["reason"]
    assert any(
        token in failure_context for token in ("test_count_", "t-dev", "FAILED", "失败")
    ), f"RETRY_FAILED_VERIFICATION must summarize failure context: {actions[0]}"


def test_local_project_buggy_transitions_brief_from_verify_local_to_retry_failed_verification():
    """Real LocalProject(variant='buggy') + LocalDelivery transitions VERIFY_LOCAL -> RETRY_FAILED_VERIFICATION."""
    directory = TemporaryDirectory(prefix="cc-m6-lp-")
    project = None
    daemon = None
    try:
        project = LocalProject(Path(directory.name).resolve(), target="local", variant="buggy")

        # Before running verification.local: VERIFY_LOCAL must point to real test/impl IDs.
        before_brief = project.h.query("project.brief", LOCAL_SCOPE)
        before_actions = before_brief.get("next_actions")
        _assert_next_actions_shape(before_actions)
        assert before_actions[0]["code"] == "VERIFY_LOCAL", before_actions
        cmd_before, payload_before = _parse_cli_action_command(before_actions[0]["command"])
        assert cmd_before == "verification.local"
        assert payload_before["test_task_id"] == "test"
        assert payload_before["develop_task_id"] == "impl"
        assert "<" not in before_actions[0]["command"]

        # Execute real failing pytest verification.
        verification = project.verify()["result"]
        project.assert_incomplete(verification, "VERIFICATION_TESTS_FAILED")
        assert verification["failed_cases"]
        impl_rec = project.get("impl")
        assert impl_rec["state"] == "OUTPUT_READY"

        # Query project.brief over a real LocalDelivery daemon mounted on the persisted state.
        project.h.controller.close()
        daemon = LocalDelivery(project.h.state_dir, project.h.root, project.h.resource_source)
        daemon.start()

        after_brief = daemon.cli("project.brief", scope_id=LOCAL_SCOPE)
        after_actions = after_brief.get("next_actions")
        _assert_next_actions_shape(after_actions)
        assert after_actions[0]["code"] == "RETRY_FAILED_VERIFICATION", after_actions
        cmd_after, payload_after = _parse_cli_action_command(after_actions[0]["command"])
        assert cmd_after == "task.retry", after_actions[0]
        assert payload_after["scope_id"] == LOCAL_SCOPE
        assert payload_after["task_id"] == "impl"
        assert payload_after["expected_revision"] == impl_rec["revision"]
        assert isinstance(payload_after.get("reason"), str) and payload_after["reason"].strip()
        assert not any(a["code"] == "VERIFY_LOCAL" for a in after_actions), after_actions
    finally:
        if daemon is not None:
            daemon.close()
        if project is not None and hasattr(project, "h"):
            try:
                project.h.controller.close()
            except Exception:
                pass
        directory.cleanup()


# --- 4. R19 (C06/C07/C09/C10): Shipped Skills Consistency ---


def _extract_command_payload_strings(markdown_text, command_name):
    """Extract raw JSON payload strings following `command_name ... --payload '...'`."""
    unfolded = re.sub(r"\\\r?\n\s*", " ", markdown_text)
    pattern = re.compile(
        rf"\b{re.escape(command_name)}\b[^\n]*?--payload\s+(?:'([^']+)'|\"([^\"]+)\")"
    )
    return [m.group(1) if m.group(1) is not None else m.group(2) for m in pattern.finditer(unfolded)]


def test_r19_daemon_stop_payloads_pass_command_contract_validation():
    for rel_path in ("roles/leader.md", "SKILL.md"):
        doc_path = SKILLS_DIR / rel_path
        assert doc_path.is_file(), f"Missing shipped skill doc: {doc_path}"
        text = doc_path.read_text(encoding="utf-8")
        raw_payloads = _extract_command_payload_strings(text, "daemon.stop")
        assert raw_payloads, f"Expected at least one daemon.stop --payload example in skills/{rel_path}"
        for raw in raw_payloads:
            payload = json.loads(raw)
            assert isinstance(payload, dict), (rel_path, raw)
            validate_command_payload("daemon.stop", payload)
            assert "request_id" not in payload, (
                f"Illegal `request_id` found in daemon.stop payload in skills/{rel_path}: {payload}"
            )
            assert payload.get("scope_id") == "authority", (rel_path, payload)


def test_r19_skill_md_oracle_register_revision_and_task_revision_guidance():
    text = (SKILLS_DIR / "SKILL.md").read_text(encoding="utf-8")
    oracle_reg_payloads = _extract_command_payload_strings(text, "oracle.register")
    assert oracle_reg_payloads, "skills/SKILL.md must include an oracle.register --payload example"
    for raw in oracle_reg_payloads:
        assert not re.search(r'"expected_revision"\s*:\s*1\b', raw), (
            f"skills/SKILL.md must not hardcode stale expected_revision=1 for oracle.register after task.dispatch: {raw}"
        )
    assert "task_revision" in text, "skills/SKILL.md must document retrieving current `task_revision`"
    assert "task.get" in text or "project.brief" in text, (
        "skills/SKILL.md must explain reading task_revision from task.get or project.brief"
    )


def test_r19_skill_md_documents_python_executable_and_pytest_venv_isolation():
    text = (SKILLS_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "python_executable" in text, (
        "skills/SKILL.md must document verification.local `python_executable` option"
    )
    assert "pytest" in text, (
        "skills/SKILL.md must document project pytest test environment isolation"
    )
    assert any(token in text for token in (".venv", "venv", "虚拟环境", "隔离", "独立")), (
        "skills/SKILL.md must explain isolating CoCo's runtime environment from the target project's pytest environment"
    )


def test_r19_skill_md_starter_resources_recommends_gpt_6_astra_medium():
    text = (SKILLS_DIR / "SKILL.md").read_text(encoding="utf-8")
    heredoc_match = re.search(
        r"resources\.json[^\n]*<<'?EOF'?\r?\n(.*?)\r?\nEOF",
        text,
        re.DOTALL,
    )
    assert heredoc_match, "skills/SKILL.md must include a starter resources.json heredoc example"
    starter_resources = json.loads(heredoc_match.group(1))
    assert starter_resources.get("schemaVersion") == 1, starter_resources
    groups = starter_resources.get("groups")
    assert isinstance(groups, dict) and groups, starter_resources
    for group_name, group_cfg in groups.items():
        pool = group_cfg.get("pool")
        assert isinstance(pool, dict), (group_name, group_cfg)
        for role in ("test", "develop"):
            entries = pool.get(role)
            assert isinstance(entries, list) and entries, (group_name, role, pool)
            primary = entries[0]
            assert primary.get("model") == "gpt-6-astra", (
                f"Starter resources.json {group_name}.pool.{role}[0] must recommend gpt-6-astra: {primary}"
            )
            assert primary.get("effort") == "medium", (
                f"Starter resources.json {group_name}.pool.{role}[0] must recommend effort='medium': {primary}"
            )


def test_r19_skill_md_documents_cli_scope_id_vs_mcp_project_id_mapping():
    text = (SKILLS_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "scope_id" in text and "project_id" in text, (
        "skills/SKILL.md must document CLI `scope_id` vs MCP `project_id` field mapping"
    )
    assert re.search(r"(?i)\bmcp\b", text), (
        "skills/SKILL.md must mention MCP when documenting scope_id vs project_id mapping"
    )
    mapping_window = any(
        ("scope_id" in text[max(0, m.start() - 250) : m.end() + 250])
        and bool(re.search(r"(?i)\bmcp\b", text[max(0, m.start() - 250) : m.end() + 250]))
        for m in re.finditer(r"\bproject_id\b", text)
    )
    assert mapping_window, (
        "skills/SKILL.md must clearly map CLI `scope_id` to MCP `project_id` in context"
    )
