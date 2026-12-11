"""Independent Test Oracle for CoCo M8 (Beta 5) Track B: COCO-BETA-R26 & COCO-BETA-R27.

Covers:
1. R26.1: `command.contract("change.propose")` nested `item_schema` on `edits` and `new_tasks`,
   three complete `examples` (add `new_tasks`, edit via `edits[].patch`, retire via
   `edits[].retire: true`), real end-to-end execution (`change.propose` -> `decision.submit`
   -> `change.apply`) using only advertised contract shapes, and exact `/edits/0...` `field_path`
   plus actionable `recoverable_action` on malformed `edits`.
2. R26.2: Real-time line-streamed logs (`subprocess.Popen` + `flush()`) and Runner `heartbeat.json`
   observability through real `controller/runner.py` + `adapters/cli_harnesses.py` (`codex_exec`
   and `dsh_headless`) polled via `subagent.status` WHILE `RUNNING`, plus `_attempt_view` unit
   tests for 0-byte spool logs, `heartbeat.json` precedence, and `O_NOFOLLOW` symlink rejection.
3. R26.3: Resource source transparency in `daemon.health` (`resources_source`, `resources_loaded`,
   `configured_groups`) and `RESOURCE_GROUP_UNKNOWN` error details (`configured_groups`,
   `resources_source`, `recoverable_action` mentioning `--resources`) on both `resources.candidates`
   and `task.dispatch`.
4. R27.1: Delivery hygiene — `adapters.cli_harnesses._safe_env()` sets `PYTHONDONTWRITEBYTECODE=1`,
   `_build_prompt()` adds hygiene constraint, `commit_worktree_output` excludes untracked Python/OS
   cache artifacts (`__pycache__`, `*.pyc`, `*.pyo`, `.pytest_cache`, `.DS_Store`), and cache-only
   worktrees raise `RESULT_GIT_EMPTY` (while `_detect_outputs` ignores cache-only changes).
5. R27.2: Markdown-first `oracle_preview` (strips unified diff headers and leading `+`, preserves
   `oracle_document_ref`, redacts secrets before truncation) and traceable `local_verifications`
   in both `verified_evidence.local_verifications` and `details.local_verifications` exposing
   `test_commit`, `develop_commit`, and redacted bounded `stdout_excerpt`.
6. R27.3: `verification.materialize_local` contract & controlled read-only materialization under
   `<COCO_HOME>/deliveries/<project_id>/<vid[:12]>` (runnable, tree digest matches `combined_tree`,
   protects user checkout from overwrites and never mutates `main`), `project.brief`'s
   `local_delivery_summary` before and after cherry-picking onto `main`, and real unmodified
   `controller/console_static/app.js` rendering in Node under strict CSP guards.
"""

from copy import deepcopy
from itertools import count
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

import pytest

from adapters import cli_harnesses
from controller.command_contracts import validate_command_payload
from controller.core import Caller, Controller, _attempt_view
from controller.errors import DeliveryError
from controller.intent import _resolve_oracle_preview
from controller.outputs import commit_worktree_output
from controller.resources import ResourceError
from controller.runner import __file__ as RUNNER_FILE
from controller.workspaces import prepare_workspace
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import INVOCATION, commit_files, git


REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE_STATIC = REPO_ROOT / "controller" / "console_static"

ORACLE_SECRET = "sk-live-secret-99999999"
VERIFY_SECRET = "sk-verify-secret-88888888"

MARKDOWN_ORACLE_DOC = (
    "# Behavioral Oracle: Port Validator\n\n"
    "- Accept integer ports strictly within 1..65535.\n"
    "- Reject 0, negatives, booleans, and values above 65535.\n"
    f'- Synthetic credential fixture: API_KEY="{ORACLE_SECRET}"\n'
)

PORT_TEST_SUITE = (
    "from src import valid_port\n\n"
    "def test_valid_port_bounds():\n"
    "    assert valid_port(1) is True\n"
    "    assert valid_port(65535) is True\n"
    "    assert valid_port(0) is False\n"
    "    assert valid_port(65536) is False\n"
    "    assert valid_port(True) is False\n"
)

PORT_TEST_SUITE_WITH_SECRET_STDOUT = (
    "from src import valid_port\n\n"
    "def test_valid_port_bounds():\n"
    f"    print('debug API_KEY=\"{VERIFY_SECRET}\" ' + ('Z' * 4500))\n"
    "    assert valid_port(1) is True\n"
    "    assert valid_port(65535) is True\n"
    "    assert valid_port(0) is False\n"
    "    assert valid_port(65536) is False\n"
    "    assert valid_port(True) is False\n"
)

PORT_IMPL_BUGGY = (
    "def valid_port(port: int) -> bool:\n"
    "    return isinstance(port, int) and 0 <= port <= 65535\n"
)

PORT_IMPL_GOOD = (
    "def valid_port(port: int) -> bool:\n"
    "    return type(port) is int and 1 <= port <= 65535\n"
)


# --- Shared in-process delivery fixture ---


class M8Delivery:
    """In-process Controller + real Git repository fixture for M8 R26/R27 contracts."""

    def __init__(self, harness, repo, *, scope="m8-demo", extra_tasks=()):
        self.h = harness
        self.repo = repo
        self.scope = scope
        self.ids = count(1)
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        self.base = commit_files(
            repo,
            {
                "src/__init__.py": "def valid_port(port: int) -> bool:\n    raise NotImplementedError\n",
                "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n',
            },
        )
        self.write(
            "project.register",
            expected_absent=True,
            repository_id="local-m8",
            name="M8 Local Delivery Fixture",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        self.write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": ["COCO-BETA-R26", "COCO-BETA-R27"]},
            raw_message="Approve M8 local delivery fixture baseline.",
            actor_id="owner",
        )
        baseline_ref = self.read("project.status")["project"]["baseline_ref"]
        tasks = [
            task("t-oracle", owned_paths=["docs/oracle"])
            | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            task("t-test", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("t-dev", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
            *extra_tasks,
        ]
        self.write(
            "plan.commit",
            expected_revision=0,
            baseline_ref=baseline_ref,
            tasks=tasks,
        )
        self.write("run.start", expected_revision=0)
        self.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m8-oracle-fixture", "harness": "native"},
        )

    @property
    def coco_home(self):
        return self.h.controller.store.root

    def call(self, command, payload):
        caller = (
            self.h.operator
            if command == "project.register" or payload.get("scope_id") == "authority"
            else self.h.leader(self.scope)
        )
        return self.h.controller.execute(command, payload, caller)

    def read(self, command, **payload):
        return self.call(command, {"scope_id": self.scope, **payload})

    def write(self, command, **payload):
        return self.read(command, request_id=f"m8-{next(self.ids)}", **payload)["result"]

    def get(self, task_id):
        return self.read("task.get", task_id=task_id)

    def object(self, content):
        return self.write("object.put", content=content)["object_ref"]

    def outputs(self, task_id):
        ref = self.get(task_id)["output_manifest_ref"]
        return json.loads(self.read("object.get", object_ref=ref)["content"])["outputs"]

    def dispatch(self, task_id):
        record = self.get(task_id)
        preparation = (
            {}
            if record.get("workspace")
            else {"workspace_prepare": {"branch": f"coco/{task_id}", "base_commit": self.base}}
        )
        return self.write(
            "task.dispatch",
            task_id=task_id,
            expected_revision=record["task_revision"],
            config_groups=["g"],
            invocation=INVOCATION,
            max_attempts_per_candidate=4,
            max_total_attempts=4,
            **preparation,
        )["attempt"]

    def produce_git(self, task_id, files):
        reserved = self.dispatch(task_id)
        begun = self.write(
            "subagent.begin",
            attempt_id=reserved["attempt_id"],
            expected_revision=reserved["revision"],
            ticket=reserved["ticket"],
            plan_digest=reserved["plan_digest"],
        )
        running = self.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m8-fixture:{task_id}:{begun['attempt_id']}",
        )
        record = self.get(task_id)
        sha = commit_files(Path(record["workspace"]), files)
        self.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=record["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": self.scope,
                "task_id": task_id,
                "task_revision": record["task_revision"],
                "task_brief_digest": record["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": self.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "git_commit", "ref": sha}],
            },
        )
        ended = self.read("subagent.status", attempt_id=running["attempt_id"])
        assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True
        return sha, ended

    def produce_object(self, task_id, content):
        reserved = self.dispatch(task_id)
        begun = self.write(
            "subagent.begin",
            attempt_id=reserved["attempt_id"],
            expected_revision=reserved["revision"],
            ticket=reserved["ticket"],
            plan_digest=reserved["plan_digest"],
        )
        running = self.write(
            "subagent.bind",
            attempt_id=begun["attempt_id"],
            expected_revision=begun["revision"],
            handle=f"m8-fixture:{task_id}:{begun['attempt_id']}",
        )
        record = self.get(task_id)
        ref = self.object(content)
        self.write(
            "task.submit_result",
            attempt_id=running["attempt_id"],
            expected_revision=record["task_revision"],
            execution_ended=True,
            exit_code=0,
            manifest={
                "schema_version": 1,
                "project_id": self.scope,
                "task_id": task_id,
                "task_revision": record["task_revision"],
                "task_brief_digest": record["brief_digest"],
                "attempt_id": running["attempt_id"],
                "authority_epoch": self.read("project.status")["project"]["epoch"],
                "outcome": "OUTPUT_READY",
                "outputs": [{"kind": "object", "ref": ref}],
            },
        )
        ended = self.read("subagent.status", attempt_id=running["attempt_id"])
        assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True
        return ref, ended

    def freeze_git_oracle(self, *, oracle_id="oracle-v1", doc_path="docs/oracle/spec.md", doc_content=MARKDOWN_ORACLE_DOC):
        self.produce_git("t-oracle", {doc_path: doc_content})
        output = self.outputs("t-oracle")[0]
        assert output["source_kind"] == "git_commit"
        receipt_ref = output["ref"]
        patch_ref = output["required_object_refs"][0]
        review_ref = self.object("Leader reviewed behavioral Oracle and approved it.")
        t_oracle = self.get("t-oracle")
        oracle = self.write(
            "oracle.register",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            author_attempt_id=t_oracle["current_attempt_id"],
            content_ref=receipt_ref,
            review_ref=review_ref,
            oracle_id=oracle_id,
            target_task_ids=["t-dev"],
        )
        assert oracle["state"] == "frozen"
        return oracle, receipt_ref, patch_ref, review_ref

    def freeze_object_oracle(self, *, oracle_id="oracle-v1", doc_content=MARKDOWN_ORACLE_DOC):
        content_ref, _ = self.produce_object("t-oracle", doc_content)
        review_ref = self.object("Leader reviewed behavioral Oracle and approved it.")
        t_oracle = self.get("t-oracle")
        oracle = self.write(
            "oracle.register",
            task_id="t-oracle",
            expected_revision=t_oracle["task_revision"],
            author_attempt_id=t_oracle["current_attempt_id"],
            content_ref=content_ref,
            review_ref=review_ref,
            oracle_id=oracle_id,
            target_task_ids=["t-dev"],
        )
        assert oracle["state"] == "frozen"
        return oracle, content_ref, review_ref

    def complete_oracle_task(self, review_ref):
        t_oracle = self.get("t-oracle")
        return self.write(
            "task.complete",
            task_id="t-oracle",
            expected_revision=t_oracle["revision"],
            review_ref=review_ref,
        )

    def verify_local(self, **overrides):
        payload = {
            "test_task_id": "t-test",
            "develop_task_id": "t-dev",
            "python_executable": sys.executable,
            "test_targets": ["tests/test_port.py"],
            "wall_seconds": 30,
        }
        payload.update(overrides)
        return self.write("verification.local", **payload)


@pytest.fixture
def m8_delivery(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        yield M8Delivery(harness, tmp_path / "repo")
    finally:
        harness.controller.close()


# --- Contract / result parsing helpers ---


def _schema_fields(schema):
    assert isinstance(schema, dict), f"Expected dict item_schema, got {type(schema).__name__}: {schema!r}"
    if isinstance(schema.get("fields"), dict):
        return schema["fields"]
    if isinstance(schema.get("properties"), dict):
        return schema["properties"]
    return schema


def _extract_contract_examples(contract):
    raw = contract.get("examples")
    assert raw, f"Expected non-empty 'examples' on command.contract('change.propose'): {contract!r}"
    items = list(raw.values()) if isinstance(raw, dict) else list(raw) if isinstance(raw, list) else []
    payloads = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("payload"), dict):
            payloads.append(item["payload"])
        elif isinstance(item, dict):
            payloads.append(item)
    return payloads


def _unwrap_result(response):
    if isinstance(response, dict) and response.get("accepted") is True and isinstance(response.get("result"), dict):
        return response["result"]
    return response


def _extract_commit_shas(verified_commits):
    shas = []
    for entry in verified_commits or []:
        if isinstance(entry, str) and entry.strip():
            shas.append(entry.strip())
        elif isinstance(entry, dict):
            sha = entry.get("commit") or entry.get("sha") or entry.get("commit_sha")
            if isinstance(sha, str) and sha.strip():
                shas.append(sha.strip())
    return shas


def _executable(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(0o700)
    return path


# --- Node harness for real unmodified controller/console_static/app.js with strict CSP guards ---


_NODE_DELIVERY_HARNESS = r"""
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
    this.open = false;
    this._value = '';
    this.title = '';
    this.tabIndex = 0;
    this.offsetWidth = 0;
  }
  set innerHTML(_v) {
    throw new Error('CSP violation: innerHTML mutation forbidden');
  }
  set outerHTML(_v) {
    throw new Error('CSP violation: outerHTML mutation forbidden');
  }
  insertAdjacentHTML() {
    throw new Error('CSP violation: insertAdjacentHTML forbidden');
  }
  get style() {
    throw new Error('CSP violation: element.style mutation forbidden');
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
  appendChild(node) {
    this.append(node);
    return node;
  }
  remove() {
    if (this.parentNode) {
      this.parentNode.childNodes = this.parentNode.childNodes.filter((c) => c !== this);
      this.parentNode = null;
    }
  }
  replaceChildren(...nodes) {
    this.childNodes = [];
    this.append(...nodes);
  }
  setAttribute(name, value) {
    const lower = String(name).toLowerCase();
    if (lower === 'style' || /^on[a-z]/.test(lower)) {
      throw new Error('CSP violation: forbidden attribute ' + name);
    }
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
    for (const fn of (this._listeners.get(event.type) || [])) fn(event);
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
const deliveryPaneIds = new Set();
const deliveryStart = indexHtml.indexOf('id="pane-delivery"');
const footerStart = indexHtml.indexOf('<footer', deliveryStart >= 0 ? deliveryStart : 0);
const tagRe = /<([a-zA-Z0-9]+)\b([^>]*)>/g;
let match;
while ((match = tagRe.exec(indexHtml)) !== null) {
  const tag = match[1];
  const attrs = match[2];
  const idMatch = /\bid="([^"]+)"/.exec(attrs);
  if (idMatch) {
    const id = idMatch[1];
    const el = new FakeElement(tag, id);
    if (/\bhidden\b/.test(attrs)) el.hidden = true;
    if (/\bdisabled\b/.test(attrs)) el.disabled = true;
    byId.set(id, el);
    if (deliveryStart >= 0 && match.index >= deliveryStart && (footerStart < 0 || match.index < footerStart)) {
      deliveryPaneIds.add(id);
    }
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
  hash: '#delivery',
  href: 'http://127.0.0.1:8080/' + (input.search || '') + '#delivery',
  origin: 'http://127.0.0.1:8080',
  pathname: '/',
};
globalThis.history = { replaceState() {} };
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
  if (path.startsWith('/api/snapshot')) {
    return Promise.resolve(makeFetchResponse(200, JSON.stringify(input.snapshot)));
  }
  return Promise.resolve(makeFetchResponse(404, JSON.stringify({ code: 'NOT_FOUND', message: path })));
};

const flush = () => new Promise((resolve) => setTimeout(resolve, 25));

function inspectEl(id) {
  const el = byId.get(id);
  if (!el) {
    return { exists: false, hidden: true, className: '', text: '', code_texts: [], copy_payloads: [], notes: [] };
  }
  return {
    exists: true,
    hidden: Boolean(el.hidden),
    className: el.className,
    text: el.textContent,
    code_texts: el.querySelectorAll('.cmd__text').map((n) => n.textContent),
    copy_payloads: el.querySelectorAll('[data-copy]').map((n) => n.getAttribute('data-copy')),
    notes: el.querySelectorAll('.guide__note').map((n) => n.textContent),
  };
}

(async () => {
  vm.runInThisContext(appJs, { filename: 'app.js' });
  await flush();

  const excludedRaw = new Set(['raw-md', 'raw-json', 'dl-empty', 'dl-project', 'pane-delivery']);
  const visibleDelivery = {};
  const visibleCodeTexts = [];
  const visibleCopyPayloads = [];
  for (const id of deliveryPaneIds) {
    if (excludedRaw.has(id)) continue;
    const el = byId.get(id);
    if (!el || el.hidden) continue;
    const info = inspectEl(id);
    visibleDelivery[id] = info.text;
    for (const c of info.code_texts) visibleCodeTexts.push(c);
    for (const p of info.copy_payloads) visibleCopyPayloads.push(p);
  }

  const output = {
    dl_empty: inspectEl('dl-empty'),
    dl_body: inspectEl('dl-body'),
    bl_state: inspectEl('bl-state'),
    dl_next: inspectEl('dl-next'),
    or_list: inspectEl('or-list'),
    visible_delivery: visibleDelivery,
    visible_code_texts: visibleCodeTexts,
    visible_copy_payloads: visibleCopyPayloads,
  };

  window.dispatchEvent({ type: 'pagehide' });
  process.stdout.write(JSON.stringify(output));
  process.exit(0);
})().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""


def _snapshot_for_brief(brief, project_id):
    return {
        "overview": {
            "configuration_revision": "sha256:m8fixture0001",
            "source_schema": 1,
            "loaded": True,
            "groups": {
                "g": {
                    "enabled": True,
                    "maxConcurrent": 2,
                    "hostReserve": 0,
                    "effective_cap": 2,
                    "reserved": 0,
                    "confirmed_active": 0,
                    "unknown_active": 0,
                    "queued": 0,
                    "available_for_admission": 2,
                    "quota_source": "unknown",
                }
            },
            "options": [],
            "active_attempts": [],
            "queued_attempts": [],
            "projects": [
                {
                    "project_id": project_id,
                    "name": brief["project_summary"]["name"],
                    "state": brief["project_summary"]["state"],
                }
            ],
            "latest_cursor": 1,
        },
        "brief": brief,
        "cursor": 1,
    }


def _run_delivery_app_js_in_node(brief, *, project_id="m8-demo"):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed on PATH")
    payload = {
        "index_html_path": str(CONSOLE_STATIC / "index.html"),
        "app_js_path": str(CONSOLE_STATIC / "app.js"),
        "search": f"?project_id={project_id}",
        "snapshot": _snapshot_for_brief(brief, project_id),
    }
    proc = subprocess.run(
        [node, "-e", _NODE_DELIVERY_HARNESS],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, (
        f"Node execution of real app.js failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return json.loads(proc.stdout)


def _assert_static_console_strict_csp():
    index_html = (CONSOLE_STATIC / "index.html").read_text(encoding="utf-8")
    app_js = (CONSOLE_STATIC / "app.js").read_text(encoding="utf-8")
    for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", index_html, re.DOTALL | re.IGNORECASE):
        assert match.group(2).strip() == "", f"Inline <script> violates strict CSP: {match.group(0)}"
        assert re.search(r"\bsrc=", match.group(1), re.IGNORECASE), match.group(0)
    assert not re.search(r"<style\b", index_html, re.IGNORECASE), "Inline <style> violates strict CSP"
    assert not re.search(r"\bon[a-z]+\s*=", index_html, re.IGNORECASE), "Inline event handler violates strict CSP"
    assert not re.search(r"\bstyle\s*=", index_html, re.IGNORECASE), "Inline style attribute violates strict CSP"
    assert not re.search(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b", app_js)
    assert not re.search(r"\beval\s*\(|\bnew\s+Function\b", app_js)


# --- 1. R26.1: change.propose nested item_schema, 3 examples, and exact /edits/0 errors ---


def test_r26_1_change_propose_contract_exposes_nested_item_schema_and_three_examples(m8_delivery):
    contract = m8_delivery.call("command.contract", {"scope_id": "authority", "command": "change.propose"})
    assert contract["command"] == "change.propose"

    fields = contract["fields"]
    assert "edits" in fields and "new_tasks" in fields

    edits_schema = fields["edits"].get("item_schema")
    assert isinstance(edits_schema, dict), f"Missing nested item_schema on edits: {fields['edits']!r}"
    edits_fields = _schema_fields(edits_schema)
    assert {"task_id", "expected_task_revision", "patch", "retire"} <= set(edits_fields), (
        f"edits.item_schema must declare task_id, expected_task_revision, patch, retire: {edits_schema!r}"
    )
    retire_meta = edits_fields["retire"]
    if isinstance(retire_meta, dict) and "type" in retire_meta:
        assert retire_meta["type"] == "boolean", retire_meta
    patch_meta = edits_fields["patch"]
    if isinstance(patch_meta, dict) and "type" in patch_meta:
        assert patch_meta["type"] == "object", patch_meta

    new_tasks_schema = fields["new_tasks"].get("item_schema")
    assert isinstance(new_tasks_schema, dict), f"Missing nested item_schema on new_tasks: {fields['new_tasks']!r}"
    new_task_fields = _schema_fields(new_tasks_schema)
    assert {"task_id", "role", "kind", "goal", "owned_paths", "dependencies"} <= set(new_task_fields), (
        f"new_tasks.item_schema must declare core task fields: {new_tasks_schema!r}"
    )

    examples = _extract_contract_examples(contract)
    assert len(examples) >= 3, f"Expected at least 3 complete examples in change.propose contract: {contract!r}"

    required = set(contract["required_fields"])
    for example in examples:
        assert required <= set(example.keys()), f"Example missing required fields {required - set(example.keys())}: {example}"

    has_add = any(
        isinstance(ex.get("new_tasks"), list) and len(ex["new_tasks"]) > 0
        for ex in examples
    )
    has_patch = any(
        isinstance(ex.get("edits"), list)
        and any(
            isinstance(e, dict)
            and isinstance(e.get("patch"), dict)
            and bool(e["patch"])
            and e.get("retire") is not True
            and "task_id" in e
            and "expected_task_revision" in e
            for e in ex["edits"]
        )
        for ex in examples
    )
    has_retire = any(
        isinstance(ex.get("edits"), list)
        and any(
            isinstance(e, dict)
            and e.get("retire") is True
            and not e.get("patch")
            and "task_id" in e
            and "expected_task_revision" in e
            for e in ex["edits"]
        )
        for ex in examples
    )
    assert has_add, f"Missing new_tasks example in contract.examples: {examples!r}"
    assert has_patch, f"Missing edits[].patch example in contract.examples: {examples!r}"
    assert has_retire, f"Missing edits[].retire=true example in contract.examples: {examples!r}"


def test_r26_1_change_propose_executes_add_edit_retire_using_only_contract_shapes(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = M8Delivery(
            harness,
            tmp_path / "repo",
            extra_tasks=[
                task("t-extra", owned_paths=["docs/extra"])
                | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            ],
        )
        contract = p.call("command.contract", {"scope_id": "authority", "command": "change.propose"})
        allowed_top_keys = set(contract["fields"].keys())
        examples = _extract_contract_examples(contract)

        add_example = next(
            ex for ex in examples if isinstance(ex.get("new_tasks"), list) and ex["new_tasks"]
        )
        patch_example = next(
            ex
            for ex in examples
            if isinstance(ex.get("edits"), list)
            and any(isinstance(e, dict) and isinstance(e.get("patch"), dict) and e["patch"] and e.get("retire") is not True for e in ex["edits"])
        )
        retire_example = next(
            ex
            for ex in examples
            if isinstance(ex.get("edits"), list)
            and any(isinstance(e, dict) and e.get("retire") is True and not e.get("patch") for e in ex["edits"])
        )

        def submit_and_apply(raw_payload, change_id):
            assert set(raw_payload.keys()) <= allowed_top_keys, (
                f"Payload used keys outside advertised contract: {set(raw_payload) - allowed_top_keys}"
            )
            proposal = p.call("change.propose", raw_payload)["result"]
            assert proposal["state"] == "PROPOSED"
            affected = sorted(proposal["affected_task_revisions"].keys() | proposal["new_tasks"].keys())
            project = p.read("project.status")["project"]
            decision = p.write(
                "decision.submit",
                decision_id=f"dec-{change_id}",
                expected_revision=project["baseline_revision"],
                kind="change_plan",
                raw_message=f"Approve {change_id}",
                actor_id="owner",
                change_id=change_id,
                proposal_digest=proposal["proposal_digest"],
                task_ids=affected,
            )
            applied = p.write(
                "change.apply",
                change_id=change_id,
                expected_revision=proposal["revision"],
                decision_ref=decision["decision_id"],
            )
            assert applied["state"] == "APPLIED"
            return applied

        # 1) Add task using ONLY the advertised new_tasks example shape.
        proj = p.read("project.status")["project"]
        add_payload = deepcopy(add_example)
        add_payload.update(
            scope_id=p.scope,
            request_id="req-add-1",
            change_id="chg-add-1",
            expected_plan_revision=proj["plan_revision"],
            expected_baseline_revision=proj["baseline_revision"],
        )
        add_payload["new_tasks"][0]["task_id"] = "t-added"
        add_payload["new_tasks"][0]["owned_paths"] = []
        add_payload["new_tasks"][0]["dependencies"] = []
        submit_and_apply(add_payload, "chg-add-1")
        added = p.get("t-added")
        assert added["state"] == "READY"
        assert p.read("project.status")["project"]["plan_revision"] == proj["plan_revision"] + 1

        # 2) Edit existing task goal using ONLY the advertised edits[].patch example shape.
        proj = p.read("project.status")["project"]
        target_before = p.get("t-extra")
        patch_payload = deepcopy(patch_example)
        patch_payload.update(
            scope_id=p.scope,
            request_id="req-edit-1",
            change_id="chg-edit-1",
            expected_plan_revision=proj["plan_revision"],
            expected_baseline_revision=proj["baseline_revision"],
        )
        patch_payload["edits"][0]["task_id"] = "t-extra"
        patch_payload["edits"][0]["expected_task_revision"] = target_before["task_revision"]
        patch_payload["edits"][0]["patch"] = {"goal": "Updated goal from advertised contract patch shape"}
        submit_and_apply(patch_payload, "chg-edit-1")
        target_after_edit = p.get("t-extra")
        assert target_after_edit["goal"] == "Updated goal from advertised contract patch shape"
        assert target_after_edit["task_revision"] == target_before["task_revision"] + 1

        # 3) Retire existing task using ONLY the advertised edits[].retire=true example shape.
        proj = p.read("project.status")["project"]
        retire_payload = deepcopy(retire_example)
        retire_payload.update(
            scope_id=p.scope,
            request_id="req-retire-1",
            change_id="chg-retire-1",
            expected_plan_revision=proj["plan_revision"],
            expected_baseline_revision=proj["baseline_revision"],
        )
        retire_payload["edits"][0]["task_id"] = "t-extra"
        retire_payload["edits"][0]["expected_task_revision"] = target_after_edit["task_revision"]
        submit_and_apply(retire_payload, "chg-retire-1")
        target_after_retire = p.get("t-extra")
        assert target_after_retire["state"] == "SUPERSEDED"
    finally:
        harness.controller.close()


@pytest.mark.parametrize(
    ("bad_edit", "expected_subpath", "action_keywords"),
    [
        (
            {"task_id": "t-dev", "patch": {"goal": "Updated goal"}},
            "/edits/0/expected_task_revision",
            ("expected_task_revision", "task_revision"),
        ),
        (
            {"task_id": "t-dev", "expected_task_revision": "1", "patch": {"goal": "Updated goal"}},
            "/edits/0/expected_task_revision",
            ("expected_task_revision", "task_revision"),
        ),
        (
            {"task_id": "t-dev", "expected_task_revision": True, "patch": {"goal": "Updated goal"}},
            "/edits/0/expected_task_revision",
            ("expected_task_revision", "task_revision"),
        ),
        (
            {"task_id": "t-dev", "expected_task_revision": 1},
            "/edits/0",
            ("patch", "retire"),
        ),
        (
            {"task_id": "t-dev", "expected_task_revision": 1, "patch": {"goal": "Updated"}, "retire": True},
            "/edits/0",
            ("patch", "retire"),
        ),
    ],
    ids=[
        "missing-expected-task-revision",
        "string-expected-task-revision",
        "bool-expected-task-revision",
        "neither-patch-nor-retire",
        "both-patch-and-retire",
    ],
)
def test_r26_1_change_propose_malformed_edits_return_exact_field_path_and_action(
    m8_delivery, bad_edit, expected_subpath, action_keywords
):
    p = m8_delivery
    proj = p.read("project.status")["project"]
    with pytest.raises(DeliveryError) as caught:
        p.write(
            "change.propose",
            change_id="bad-edit-check",
            expected_plan_revision=proj["plan_revision"],
            expected_baseline_revision=proj["baseline_revision"],
            raw_message="Malformed edit test",
            actor_id="owner",
            edits=[bad_edit],
        )

    assert caught.value.code == "INPUT_INVALID"
    details = caught.value.details
    field_path = details.get("field_path")
    assert isinstance(field_path, str) and field_path.startswith("/edits/0"), (
        f"Expected field_path starting with /edits/0, got {details!r}"
    )
    assert field_path.startswith(expected_subpath), (
        f"Expected field_path starting with {expected_subpath}, got {field_path!r} ({details!r})"
    )
    action = details.get("recoverable_action")
    assert isinstance(action, str) and action.strip(), details
    lowered = action.lower()
    assert any(kw in lowered for kw in action_keywords), (
        f"recoverable_action must give concrete guidance mentioning {action_keywords}: {action!r}"
    )


def test_r26_1_change_propose_malformed_second_edit_reports_index_one(m8_delivery):
    p = m8_delivery
    proj = p.read("project.status")["project"]
    with pytest.raises(DeliveryError) as caught:
        p.write(
            "change.propose",
            change_id="bad-second-edit",
            expected_plan_revision=proj["plan_revision"],
            expected_baseline_revision=proj["baseline_revision"],
            raw_message="Second edit malformed",
            actor_id="owner",
            edits=[
                {"task_id": "t-test", "expected_task_revision": 1, "patch": {"goal": "Valid edit 0"}},
                {"task_id": "t-dev", "patch": {"goal": "Missing revision at index 1"}},
            ],
        )
    assert caught.value.code == "INPUT_INVALID"
    assert caught.value.details.get("field_path") == "/edits/1/expected_task_revision", caught.value.details


# --- 2. R26.2: Real-time line-streamed logs & heartbeat.json observability ---


@pytest.mark.parametrize("adapter", ["codex_exec", "dsh_headless"])
def test_r26_2_real_runner_line_streams_logs_and_advances_heartbeat_while_running(tmp_path, adapter):
    harness_name = "codex" if adapter == "codex_exec" else "dsh"
    resources_path = tmp_path / "orchestrator.json"
    resources_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "g": {
                        "maxConcurrent": 2,
                        "hostReserve": 0,
                        "enabled": True,
                        "pool": {
                            "test": [{"model": "fixture", "effort": "high", "harness": harness_name}],
                            "develop": [{"model": "fixture", "effort": "high", "harness": harness_name}],
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    base = commit_files(repo, {"README.md": "streaming test\n"})

    controller = Controller(state_dir, resources_path)
    operator = Caller("operator", "operator")
    leader = Caller("leader-stream", "leader", project_id="stream-proj")
    runner_caller = Caller("controller-runner", "operator")
    release_gate = tmp_path / f"release-{adapter}.flag"
    runner_proc = None
    try:
        controller.execute(
            "project.register",
            {
                "scope_id": "stream-proj",
                "request_id": "reg-1",
                "expected_absent": True,
                "repository_id": "local-stream",
                "name": "Stream Observability",
                "target_branch": "main",
                "workspace": str(repo),
                "policy": {},
            },
            operator,
        )
        controller.execute(
            "baseline.confirm",
            {
                "scope_id": "stream-proj",
                "request_id": "base-1",
                "expected_revision": 0,
                "baseline": {"requirements": ["R26.2"]},
                "raw_message": "Approve R26.2 fixture",
                "actor_id": "owner",
            },
            leader,
        )
        baseline_ref = controller.execute("project.status", {"scope_id": "stream-proj"}, leader)["project"]["baseline_ref"]
        controller.execute(
            "plan.commit",
            {
                "scope_id": "stream-proj",
                "request_id": "plan-1",
                "expected_revision": 0,
                "baseline_ref": baseline_ref,
                "tasks": [
                    task("t-stream", owned_paths=["tests"])
                    | {"role": "test", "kind": "verification", "deliver_to": "local"},
                ],
            },
            leader,
        )
        controller.execute(
            "run.start",
            {"scope_id": "stream-proj", "request_id": "run-1", "expected_revision": 0},
            leader,
        )
        controller.execute(
            "resources.observe",
            {
                "scope_id": "authority",
                "request_id": "obs-1",
                "observation": {"signal": "HOST_EXPOSED", "source": "m8-stream-test", "harness": harness_name},
            },
            operator,
        )
        prepared = prepare_workspace(
            controller.store,
            "stream-proj",
            "t-stream",
            expected_revision=1,
            branch="coco/t-stream",
            base_commit=base,
        )
        worktree = Path(prepared["workspace"])

        if adapter == "codex_exec":
            script_body = f"""
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if '-C' in args:
    os.chdir(args[args.index('-C') + 1])
print(json.dumps({{'type': 'thread.started', 'thread_id': 'm8-stream-thread'}}), flush=True)
print(json.dumps({{'type': 'item.completed', 'item': {{'type': 'agent_message', 'text': 'streaming line 1'}}}}), flush=True)
gate = Path({str(release_gate)!r})
deadline = time.monotonic() + 6.0
while not gate.exists() and time.monotonic() < deadline:
    time.sleep(0.05)
target = Path('tests') / 'test_stream.py'
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text('def test_stream():\\n    assert True\\n', encoding='utf-8')
print(json.dumps({{'type': 'turn.completed', 'usage': {{'input_tokens': 1, 'output_tokens': 1}}}}), flush=True)
"""
        else:
            script_body = f"""
import json, sys, time
from pathlib import Path
print(json.dumps({{'type': 'session', 'sessionId': 'dsh-stream-1'}}), flush=True)
print(json.dumps({{'type': 'status', 'sessionId': 'dsh-stream-1', 'message': 'streaming line 1'}}), flush=True)
gate = Path({str(release_gate)!r})
deadline = time.monotonic() + 6.0
while not gate.exists() and time.monotonic() < deadline:
    time.sleep(0.05)
target = Path('tests') / 'test_stream.py'
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text('def test_stream():\\n    assert True\\n', encoding='utf-8')
print(json.dumps({{'type': 'final', 'sessionId': 'dsh-stream-1', 'reason': {{'kind': 'completed'}}}}), flush=True)
"""
        binary = _executable(tmp_path, harness_name, script_body)
        invocation = {
            "mode": "cli",
            "adapter": adapter,
            "binary": str(binary),
            "harness_family": harness_name,
        }

        record = controller.execute("task.get", {"scope_id": "stream-proj", "task_id": "t-stream"}, leader)
        cands = controller.execute(
            "resources.candidates",
            {"scope_id": "stream-proj", "role": "test", "config_groups": ["g"]},
            leader,
        )
        chain = controller.execute(
            "subagent.plan_chain",
            {
                "scope_id": "stream-proj",
                "request_id": "chain-1",
                "task_id": "t-stream",
                "expected_revision": record["task_revision"],
                "config_groups": ["g"],
                "ordered_option_ids": [cands["candidates"][0]["option_id"]],
                "selection_reason": "R26.2 live streaming check",
            },
            leader,
        )["result"]
        reserved = controller.execute(
            "subagent.reserve",
            {
                "scope_id": "stream-proj",
                "request_id": "res-1",
                "task_id": "t-stream",
                "expected_revision": record["task_revision"],
                "chain_id": chain["chain_id"],
                "invocation": invocation,
                "requested_model": "fixture",
                "requested_effort": "high",
            },
            leader,
        )["result"]
        started = controller.execute(
            "subagent.start",
            {
                "scope_id": "stream-proj",
                "request_id": "start-1",
                "attempt_id": reserved["attempt_id"],
                "expected_revision": reserved["revision"],
                "ticket": reserved["ticket"],
                "plan_digest": reserved["plan_digest"],
            },
            leader,
        )["result"]
        attempt_id = started["attempt_id"]
        began_at = started["began_at"]

        spool_dir = state_dir / "spool" / attempt_id
        spool_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (spool_dir / "context.json").write_bytes(
            controller.store.object_get("stream-proj", started["context_ref"])
        )
        plan = {
            "attempt_id": attempt_id,
            "argv": started["invocation"]["argv"],
            "context_ref": started["context_ref"],
            "context_placeholder": None,
            "cwd": started["workspace"],
            "wall_seconds": 30,
            "log_limit": 1024 * 1024,
            "adapter": adapter,
        }
        (spool_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

        runner_env = {**os.environ, "COCO_HOME": str(state_dir.resolve())}
        runner_proc = subprocess.Popen(
            [sys.executable, str(Path(RUNNER_FILE).resolve()), str(spool_dir.resolve())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=runner_env,
        )

        # Wait for Runner to spawn child and bind attempt into RUNNING.
        bind_deadline = time.monotonic() + 5.0
        while not (spool_dir / "child.json").exists():
            assert runner_proc.poll() is None, "Runner exited before writing child.json"
            assert time.monotonic() < bind_deadline, "Timed out waiting for child.json"
            time.sleep(0.02)

        controller.execute(
            "subagent.bind",
            {
                "scope_id": "stream-proj",
                "request_id": "bind-1",
                "attempt_id": attempt_id,
                "expected_revision": started["revision"],
                "handle": {"spool": attempt_id},
            },
            runner_caller,
        )

        # Poll subagent.status WHILE the worker is still RUNNING (before touching release_gate).
        poll_deadline = time.monotonic() + 2.5
        last_status = None
        first_streamed = None
        first_hb = None
        second_hb = None
        while time.monotonic() < poll_deadline and runner_proc.poll() is None:
            status = controller.execute(
                "subagent.status",
                {"scope_id": "stream-proj", "attempt_id": attempt_id},
                leader,
            )
            last_status = status
            spool_bytes = status.get("spool_bytes")
            hb = status.get("last_heartbeat_at")
            if (
                status.get("state") == "RUNNING"
                and isinstance(spool_bytes, dict)
                and isinstance(spool_bytes.get("stdout"), int)
                and spool_bytes["stdout"] > 0
                and isinstance(hb, (int, float))
                and not isinstance(hb, bool)
                and math.isfinite(hb)
            ):
                if first_streamed is None:
                    first_streamed = status
                    first_hb = hb
                elif hb > first_hb:
                    second_hb = hb
                    break
            time.sleep(0.05)

        # Release the worker so it finishes cleanly, then assert what we observed while RUNNING.
        release_gate.touch()
        runner_proc.wait(timeout=10)

        assert first_streamed is not None, (
            f"Expected live streamed stdout (spool_bytes['stdout'] > 0) and finite last_heartbeat_at "
            f"while {adapter} was still RUNNING; last observed status: {last_status!r}"
        )
        assert first_streamed["state"] == "RUNNING"
        assert first_streamed["spool_bytes"]["stdout"] > 0
        assert isinstance(first_streamed["spool_bytes"].get("stderr"), int)
        assert first_streamed["spool_bytes"]["stderr"] >= 0
        assert first_hb >= began_at - 1.0, (first_hb, began_at)
        assert second_hb is not None and second_hb > first_hb, (
            f"Expected last_heartbeat_at to advance while RUNNING: first={first_hb}, second={second_hb}"
        )
        spool_write_at = first_streamed.get("last_spool_write_at")
        assert isinstance(spool_write_at, (int, float)) and not isinstance(spool_write_at, bool)
        assert math.isfinite(spool_write_at)
        assert first_streamed.get("activity_source") in {"spool_output", "heartbeat"}, first_streamed
        assert first_streamed.get("spool_buffering") == "line_streamed", first_streamed

        assert runner_proc.returncode == 0
        exit_info = json.loads((spool_dir / "exit.json").read_text(encoding="utf-8"))
        assert exit_info["exit_code"] == 0 and exit_info["terminal_confirmed"] is True
        result_manifest = json.loads((spool_dir / "result.json").read_text(encoding="utf-8"))
        assert result_manifest["outcome"] == "OUTPUT_READY"
        assert (worktree / "tests" / "test_stream.py").is_file()
    finally:
        release_gate.touch()
        if runner_proc is not None and runner_proc.poll() is None:
            runner_proc.terminate()
            try:
                runner_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                runner_proc.kill()
                runner_proc.wait(timeout=5)
        controller.close()


def test_r26_2_attempt_view_distinguishes_empty_spool_heartbeat_spool_output_and_blocks_symlinks(tmp_path):
    store_root = tmp_path / "coco-home"
    attempt_id = "att-r26-unit"
    spool_dir = store_root / "spool" / attempt_id
    spool_dir.mkdir(parents=True)
    began_at = 1_700_000_000.0
    attempt = {"attempt_id": attempt_id, "state": "RUNNING", "began_at": began_at}

    # 1) 0-byte stdout.log and stderr.log (even with newer mtime!) and NO heartbeat.json:
    #    must report spool_bytes == {0, 0}, last_spool_write_at is None, activity_source == "attempt_lifecycle".
    stdout_log = spool_dir / "stdout.log"
    stderr_log = spool_dir / "stderr.log"
    stdout_log.write_bytes(b"")
    stderr_log.write_bytes(b"")
    os.utime(stdout_log, (began_at + 50.0, began_at + 50.0))
    os.utime(stderr_log, (began_at + 55.0, began_at + 55.0))

    empty_view = _attempt_view(attempt, store_root=store_root)
    assert empty_view.get("spool_bytes") == {"stdout": 0, "stderr": 0}, empty_view
    assert empty_view.get("last_spool_write_at") is None, empty_view
    assert empty_view.get("last_heartbeat_at") is None, empty_view
    assert empty_view.get("activity_source") == "attempt_lifecycle", empty_view
    assert empty_view.get("spool_buffering") == "line_streamed", empty_view
    assert empty_view.get("last_activity_at") == pytest.approx(began_at, abs=0.05)

    # 2) Regular heartbeat.json advances activity_source to "heartbeat".
    hb_path = spool_dir / "heartbeat.json"
    hb_ts = began_at + 20.0
    hb_path.write_text(json.dumps({"at": hb_ts, "child_pid": 4242}), encoding="utf-8")
    hb_view = _attempt_view(attempt, store_root=store_root)
    assert hb_view.get("last_heartbeat_at") == pytest.approx(hb_ts, abs=0.05)
    assert hb_view.get("last_spool_write_at") is None
    assert hb_view.get("activity_source") == "heartbeat", hb_view
    assert hb_view.get("last_activity_at") == pytest.approx(hb_ts, abs=0.05)

    # 3) Non-empty stdout.log newer than heartbeat advances activity_source to "spool_output".
    stdout_log.write_bytes(b"event line\n")
    out_ts = began_at + 35.0
    os.utime(stdout_log, (out_ts, out_ts))
    out_view = _attempt_view(attempt, store_root=store_root)
    assert out_view.get("spool_bytes") == {"stdout": 11, "stderr": 0}, out_view
    assert out_view.get("last_spool_write_at") == pytest.approx(out_ts, abs=0.05)
    assert out_view.get("activity_source") == "spool_output", out_view
    assert out_view.get("last_activity_at") == pytest.approx(out_ts, abs=0.05)

    # 4) Security negative test: symlinked heartbeat.json (and symlinked stdout.log) must NOT be followed.
    outside_hb = tmp_path / "outside-heartbeat.json"
    outside_hb.write_text(json.dumps({"at": began_at + 999.0, "child_pid": 9999}), encoding="utf-8")
    hb_path.unlink()
    hb_path.symlink_to(outside_hb)

    outside_stdout = tmp_path / "outside-stdout.log"
    outside_stdout.write_bytes(b"leaked secret line\n")
    stdout_log.unlink()
    stdout_log.symlink_to(outside_stdout)

    symlink_view = _attempt_view(attempt, store_root=store_root)
    assert symlink_view.get("last_heartbeat_at") is None, symlink_view
    assert symlink_view.get("spool_bytes", {}).get("stdout") == 0, symlink_view
    assert "stdout" not in (symlink_view.get("spool_logs") or {}), symlink_view
    assert symlink_view.get("last_spool_write_at") is None, symlink_view
    assert symlink_view.get("activity_source") == "attempt_lifecycle", symlink_view


# --- 3. R26.3: Resource source transparency ---


def test_r26_3_daemon_health_exposes_resources_source_loaded_and_configured_groups(tmp_path):
    resources = tmp_path / "custom-resources.json"
    resources.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "groups": {
                    "alpha-group": {
                        "maxConcurrent": 2,
                        "pool": {"test": [{"model": "m1", "effort": "high", "harness": "native"}]},
                    },
                    "beta-group": {
                        "maxConcurrent": 1,
                        "pool": {"develop": [{"model": "m2", "effort": "medium", "harness": "native"}]},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    operator = Caller("operator", "operator")
    controller = Controller(tmp_path / "state-valid", resources)
    try:
        health = controller.execute("daemon.health", {"scope_id": "authority"}, operator)
        assert isinstance(health.get("resources_source"), str)
        assert Path(health["resources_source"]).resolve() == resources.resolve()
        assert health.get("resources_loaded") is True, health
        assert isinstance(health.get("configured_groups"), list), health
        assert set(health["configured_groups"]) == {"alpha-group", "beta-group"}, health
    finally:
        controller.close()

    # Missing resource file: daemon.health must still report resources_source honestly with resources_loaded=False.
    missing = tmp_path / "absent-resources.json"
    controller_missing = Controller(tmp_path / "state-missing", missing)
    try:
        health_missing = controller_missing.execute("daemon.health", {"scope_id": "authority"}, operator)
        assert isinstance(health_missing.get("resources_source"), str)
        assert Path(health_missing["resources_source"]).resolve() == missing.resolve()
        assert health_missing.get("resources_loaded") is False, health_missing
        assert health_missing.get("configured_groups") == [], health_missing
    finally:
        controller_missing.close()


def test_r26_3_unknown_resource_group_error_exposes_source_groups_and_cli_flag_hint(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        harness.resource_source.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "groups": {
                        "primary-pool": {
                            "maxConcurrent": 2,
                            "pool": {
                                "test": [{"model": "first", "effort": "high", "harness": "native"}],
                                "develop": [{"model": "first", "effort": "high", "harness": "native"}],
                            },
                        },
                        "backup-pool": {
                            "maxConcurrent": 1,
                            "pool": {
                                "test": [{"model": "second", "effort": "medium", "harness": "native"}],
                            },
                        },
                    },
                }
            ),
            encoding="utf-8",
        )
        harness.restart()
        p = M8Delivery(harness, tmp_path / "repo")

        # 1) resources.candidates with unknown group
        with pytest.raises((DeliveryError, ResourceError)) as cand_err:
            p.read("resources.candidates", role="test", config_groups=["nonexistent-group"])
        assert cand_err.value.code == "RESOURCE_GROUP_UNKNOWN"
        cand_details = cand_err.value.details
        assert set(cand_details.get("configured_groups") or []) == {"primary-pool", "backup-pool"}, cand_details
        assert isinstance(cand_details.get("resources_source"), str), cand_details
        assert Path(cand_details["resources_source"]).resolve() == harness.resource_source.resolve()
        assert "--resources" in str(cand_details.get("recoverable_action") or ""), cand_details

        # 2) task.dispatch with unknown group
        t_test = p.get("t-test")
        with pytest.raises((DeliveryError, ResourceError)) as dispatch_err:
            p.write(
                "task.dispatch",
                task_id="t-test",
                expected_revision=t_test["task_revision"],
                config_groups=["nonexistent-group"],
                invocation=INVOCATION,
                workspace_prepare={"branch": "coco/t-test", "base_commit": p.base},
            )
        assert dispatch_err.value.code == "RESOURCE_GROUP_UNKNOWN"
        disp_details = dispatch_err.value.details
        assert set(disp_details.get("configured_groups") or []) == {"primary-pool", "backup-pool"}, disp_details
        assert isinstance(disp_details.get("resources_source"), str), disp_details
        assert Path(disp_details["resources_source"]).resolve() == harness.resource_source.resolve()
        assert "--resources" in str(disp_details.get("recoverable_action") or ""), disp_details
    finally:
        harness.controller.close()


# --- 4. R27.1: Delivery hygiene ---


def test_r27_1_safe_env_disables_bytecode_and_prompt_states_hygiene_constraint(monkeypatch):
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.setenv("COCO_TOKEN", "should-never-leak-to-worker")
    env = cli_harnesses._safe_env()
    assert env.get("PYTHONDONTWRITEBYTECODE") == "1", env
    assert "COCO_TOKEN" not in env

    prompt = cli_harnesses._build_prompt({"goal": "Implement parser tests", "owned_paths": ["tests"]}, None)
    assert any(tok in prompt.lower() for tok in ("__pycache__", ".pyc", "bytecode", "缓存", "字节码")), prompt


def test_r27_1_commit_worktree_output_excludes_python_and_os_cache_artifacts(m8_delivery):
    p = m8_delivery
    attempt = p.dispatch("t-test")
    task_rec = p.get("t-test")
    worktree = Path(task_rec["workspace"])

    # Create one legitimate owned file plus untracked Python/OS cache artifacts.
    (worktree / "tests").mkdir(parents=True, exist_ok=True)
    (worktree / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (worktree / "tests" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (worktree / "tests" / "__pycache__" / "test_ok.cpython-312.pyc").write_bytes(b"\x00\x00pyc")
    (worktree / "tests" / "foo.pyo").write_bytes(b"\x00\x00pyo")
    (worktree / "tests" / ".pytest_cache").mkdir(parents=True, exist_ok=True)
    (worktree / "tests" / ".pytest_cache" / "README.md").write_text("pytest cache\n", encoding="utf-8")
    (worktree / "tests" / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")

    project = p.h.controller.project(p.scope)
    output = commit_worktree_output(p.h.controller.store, project, task_rec, attempt)
    assert output["source_kind"] == "git_commit"

    committed_files = git(worktree, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").splitlines()
    assert committed_files == ["tests/test_ok.py"], (
        f"Runner commit must contain ONLY tests/test_ok.py with zero cache artifacts: {committed_files}"
    )
    patch_text = p.read("object.get", object_ref=output["required_object_refs"][0])["content"]
    for forbidden in ("__pycache__", ".pyc", ".pyo", ".pytest_cache", ".DS_Store"):
        assert forbidden not in patch_text, f"Forbidden cache artifact {forbidden!r} leaked into commit patch"


def test_r27_1_cache_only_worktree_raises_result_git_empty_and_detect_outputs_ignores_cache(m8_delivery):
    p = m8_delivery
    attempt = p.dispatch("t-test")
    task_rec = p.get("t-test")
    worktree = Path(task_rec["workspace"])

    (worktree / "tests" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (worktree / "tests" / "__pycache__" / "junk.pyc").write_bytes(b"\x00\x00junk")
    (worktree / "tests" / ".pytest_cache").mkdir(parents=True, exist_ok=True)
    (worktree / "tests" / ".pytest_cache" / "README.md").write_text("cache\n", encoding="utf-8")
    (worktree / "tests" / ".DS_Store").write_bytes(b"ds")

    detected = cli_harnesses._detect_outputs(
        {"workspace": str(worktree), "inputs": {}},
        head_before=p.base,
        text_output=None,
    )
    assert detected == [], f"_detect_outputs must ignore cache-only untracked files: {detected!r}"

    project = p.h.controller.project(p.scope)
    with pytest.raises(DeliveryError) as caught:
        commit_worktree_output(p.h.controller.store, project, task_rec, attempt)
    assert caught.value.code == "RESULT_GIT_EMPTY"
    assert git(worktree, "rev-parse", "HEAD") == p.base


# --- 5. R27.2: Markdown-first oracle_preview & traceable local_verifications ---


def test_r27_2_git_oracle_preview_extracts_markdown_first_and_redacts_secrets(m8_delivery):
    p = m8_delivery
    _, _, patch_ref, _ = p.freeze_git_oracle(
        oracle_id="oracle-md",
        doc_path="docs/oracle/spec.md",
        doc_content=MARKDOWN_ORACLE_DOC,
    )

    brief = p.read("project.brief", include_details=True)
    oracles = brief["details"]["oracles"]
    assert len(oracles) == 1
    entry = oracles[0]
    assert entry["oracle_document_ref"] == patch_ref

    preview = entry["oracle_preview"]
    assert isinstance(preview, str) and preview.strip()
    assert preview.lstrip().startswith("# Behavioral Oracle: Port Validator"), (
        f"oracle_preview must start with Markdown body rather than diff header: {preview!r}"
    )
    for diff_marker in ("diff --git", "+++ b/", "--- /dev/null", "@@ ", "new file mode"):
        assert not preview.lstrip().startswith(diff_marker), preview
        assert diff_marker not in preview, f"Diff header {diff_marker!r} leaked into oracle_preview: {preview!r}"
    assert "- Accept integer ports strictly within 1..65535." in preview, preview
    assert "+- Accept integer ports" not in preview, preview
    assert ORACLE_SECRET not in preview
    assert "[REDACTED]" in preview
    assert ORACLE_SECRET not in json.dumps(brief, ensure_ascii=False)

    # Secret spanning the truncation boundary must be redacted BEFORE truncation.
    boundary_secret = "sk-boundary-secret-" + ("X" * 80)
    boundary_patch = (
        "diff --git a/docs/oracle/long.md b/docs/oracle/long.md\n"
        "new file mode 100644\n"
        "index 0000000..1111111\n"
        "--- /dev/null\n"
        "+++ b/docs/oracle/long.md\n"
        "@@ -0,0 +1,2 @@\n"
        "+# Long Oracle\n"
        f'+{"A" * 560} API_KEY="{boundary_secret}"\n'
    )
    store = p.h.controller.store
    long_patch_ref = store.object_put(p.scope, boundary_patch.encode("utf-8"))
    receipt_ref = store.object_put(
        p.scope,
        json.dumps({"kind": "git_commit", "objects": [{"kind": "patch", "ref": long_patch_ref}]}).encode("utf-8"),
    )
    doc_ref, long_preview = _resolve_oracle_preview(store, p.scope, {"oracle_content_ref": receipt_ref}, max_chars=600)
    assert doc_ref == long_patch_ref
    assert long_preview is not None and long_preview.startswith("# Long Oracle")
    assert "sk-boundary-secret" not in long_preview, f"Partial secret leaked across truncation boundary: {long_preview!r}"


def test_r27_2_project_brief_local_verifications_expose_commits_and_redacted_bounded_stdout_excerpt(m8_delivery):
    p = m8_delivery
    p.freeze_git_oracle()
    test_sha, _ = p.produce_git("t-test", {"tests/test_port.py": PORT_TEST_SUITE_WITH_SECRET_STDOUT})
    dev_sha_1, _ = p.produce_git("t-dev", {"src/__init__.py": PORT_IMPL_BUGGY})

    # Round 1: FAILED verification whose captured stdout contains a secret and >4500 chars.
    failed = p.verify_local()
    assert failed["status"] == "FAILED"
    assert VERIFY_SECRET in failed["stdout"]

    # Round 2: Retry -> fix -> PASSED verification.
    t_dev = p.get("t-dev")
    p.write("task.retry", task_id="t-dev", expected_revision=t_dev["revision"], reason="Fix port 0 boundary")
    dev_sha_2, _ = p.produce_git("t-dev", {"src/__init__.py": PORT_IMPL_GOOD})
    passed = p.verify_local()
    assert passed["status"] == "PASSED"

    brief = p.read("project.brief", include_details=True)
    assert VERIFY_SECRET not in json.dumps(brief, ensure_ascii=False)

    for location_name, rows in (
        ("verified_evidence.local_verifications", brief["verified_evidence"]["local_verifications"]),
        ("details.local_verifications", brief["details"]["local_verifications"]),
    ):
        assert len(rows) >= 2, f"Expected both historical verifications in {location_name}: {rows!r}"
        by_id = {row["verification_id"]: row for row in rows}
        assert failed["verification_id"] in by_id and passed["verification_id"] in by_id, (location_name, by_id)

        f_row = by_id[failed["verification_id"]]
        assert f_row.get("test_commit") == test_sha, (location_name, f_row)
        assert f_row.get("develop_commit") == dev_sha_1, (location_name, f_row)
        assert isinstance(f_row.get("stdout_excerpt"), str) and f_row["stdout_excerpt"].strip(), (location_name, f_row)
        assert len(f_row["stdout_excerpt"]) < 3000, f"{location_name} stdout_excerpt must be bounded: {len(f_row['stdout_excerpt'])}"
        assert VERIFY_SECRET not in f_row["stdout_excerpt"], (location_name, f_row)

        p_row = by_id[passed["verification_id"]]
        assert p_row.get("test_commit") == test_sha, (location_name, p_row)
        assert p_row.get("develop_commit") == dev_sha_2, (location_name, p_row)
        assert isinstance(p_row.get("stdout_excerpt"), str) and p_row["stdout_excerpt"].strip(), (location_name, p_row)
        assert len(p_row["stdout_excerpt"]) < 3000, (location_name, p_row)


# --- 6. R27.3: verification.materialize_local, local_delivery_summary & Node app.js rendering ---


def test_r27_3_materialize_local_contract_shape_and_unknown_field_rejection(m8_delivery):
    contract = m8_delivery.call(
        "command.contract",
        {"scope_id": "authority", "command": "verification.materialize_local"},
    )
    assert contract["command"] == "verification.materialize_local"
    assert contract["reject_unknown"] is True
    assert contract["scope_kind"] == "project"
    assert "scope_id" in contract["required_fields"]
    assert {"verification_id", "output_dir"} <= set(contract["optional_fields"])

    with pytest.raises(DeliveryError) as unknown_err:
        validate_command_payload("verification.materialize_local", {"scope_id": "demo", "unknown_field": True})
    assert unknown_err.value.code == "INPUT_INVALID"


def test_r27_3_materialize_local_writes_runnable_tree_and_protects_user_checkout(m8_delivery, tmp_path):
    p = m8_delivery
    _, _, review_ref = p.freeze_object_oracle()
    p.produce_git("t-test", {"tests/test_port.py": PORT_TEST_SUITE})
    p.produce_git("t-dev", {"src/__init__.py": PORT_IMPL_GOOD})
    verified = p.verify_local()
    assert verified["status"] == "PASSED"
    p.complete_oracle_task(review_ref)

    brief_done = p.read("project.brief")
    assert brief_done["project_summary"]["local_delivery_complete"] is True

    main_head_before = git(p.repo, "rev-parse", "HEAD")
    assert main_head_before == p.base

    # 1) Default materialization writes under <COCO_HOME>/deliveries/<project_id>/<vid[:12]>.
    vid = verified["verification_id"]
    mat = _unwrap_result(p.read("verification.materialize_local"))
    assert mat["combined_tree"] == verified["combined_tree"], mat
    assert mat.get("verification_id") == vid, mat

    expected_dir = (p.coco_home / "deliveries" / p.scope / vid[:12]).resolve()
    reported_dir = mat.get("output_dir") or mat.get("materialized_delivery_dir") or mat.get("delivery_dir")
    assert isinstance(reported_dir, str) and Path(reported_dir).resolve() == expected_dir, (mat, expected_dir)
    assert expected_dir.is_dir()

    # Materialized code is genuinely importable & runnable by Python.
    py_check = subprocess.run(
        [
            sys.executable,
            "-c",
            "from src import valid_port; assert valid_port(443) is True and valid_port(0) is False; print('RUNNABLE_OK')",
        ],
        cwd=expected_dir,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert py_check.returncode == 0 and "RUNNABLE_OK" in py_check.stdout, (py_check.stdout, py_check.stderr)

    pytest_check = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_port.py"],
        cwd=expected_dir,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert pytest_check.returncode == 0, (pytest_check.stdout, pytest_check.stderr)

    # User's main checkout must remain completely untouched.
    assert git(p.repo, "rev-parse", "HEAD") == main_head_before
    assert git(p.repo, "status", "--porcelain") == ""
    assert not (p.repo / "tests" / "test_port.py").exists()
    assert "NotImplementedError" in (p.repo / "src" / "__init__.py").read_text(encoding="utf-8")

    # 2) Explicit output_dir outside the checkout succeeds cleanly.
    custom_out = tmp_path / "custom-delivery-out"
    mat_custom = _unwrap_result(
        p.read("verification.materialize_local", verification_id=vid, output_dir=str(custom_out))
    )
    assert mat_custom["combined_tree"] == verified["combined_tree"]
    assert (custom_out / "src" / "__init__.py").is_file()
    assert (custom_out / "tests" / "test_port.py").is_file()

    # 3) output_dir pointing to or inside user's source checkout (or symlink into it) MUST be rejected!
    sneaky_link = tmp_path / "sneaky-checkout-link"
    sneaky_link.symlink_to(p.repo)
    for forbidden_target in (p.repo, p.repo / "nested-deliver", sneaky_link):
        with pytest.raises(DeliveryError) as rejected:
            p.read("verification.materialize_local", output_dir=str(forbidden_target))
        assert rejected.value.code in {"INPUT_INVALID", "WORKSPACE_CONFLICT"}, (
            f"Expected INPUT_INVALID or WORKSPACE_CONFLICT for {forbidden_target}, got {rejected.value.code}"
        )
    assert not (p.repo / "nested-deliver").exists()
    assert git(p.repo, "rev-parse", "HEAD") == main_head_before
    assert git(p.repo, "status", "--porcelain") == ""


def test_r27_3_project_brief_local_delivery_summary_tracks_main_integration_before_and_after_cherry_pick(m8_delivery):
    p = m8_delivery
    _, _, review_ref = p.freeze_object_oracle()
    test_sha, _ = p.produce_git("t-test", {"tests/test_port.py": PORT_TEST_SUITE})
    dev_sha, _ = p.produce_git("t-dev", {"src/__init__.py": PORT_IMPL_GOOD})
    verified = p.verify_local()
    assert verified["status"] == "PASSED"
    p.complete_oracle_task(review_ref)

    vid = verified["verification_id"]
    mat = _unwrap_result(p.read("verification.materialize_local"))
    expected_dir = (p.coco_home / "deliveries" / p.scope / vid[:12]).resolve()
    assert Path(mat.get("output_dir") or mat.get("materialized_delivery_dir") or mat.get("delivery_dir")).resolve() == expected_dir

    # Before cherry-picking into main: integrated_into_target_branch is False.
    main_head_before = git(p.repo, "rev-parse", "HEAD")
    brief_before = p.read("project.brief", include_details=True)
    summary = brief_before.get("local_delivery_summary")
    assert isinstance(summary, dict), f"Missing local_delivery_summary in project.brief: {brief_before!r}"
    assert summary.get("integrated_into_target_branch") is False, summary
    assert summary.get("target_branch") == "main", summary
    assert summary.get("target_branch_head") == main_head_before, summary
    assert summary.get("latest_passed_verification_id") == vid, summary

    verified_shas = _extract_commit_shas(summary.get("verified_commits"))
    assert {test_sha, dev_sha} <= set(verified_shas), (
        f"verified_commits must list verified task commits {test_sha}, {dev_sha}: {summary!r}"
    )

    mat_dir = summary.get("materialized_delivery_dir")
    assert isinstance(mat_dir, str) and Path(mat_dir).resolve() == expected_dir, summary

    mat_cmd = summary.get("materialize_command")
    assert isinstance(mat_cmd, str) and mat_cmd.startswith("deliveryctl verification.materialize_local"), summary
    assert p.scope in mat_cmd and "<" not in mat_cmd and ">" not in mat_cmd, mat_cmd

    assert isinstance(summary.get("integration_note"), str) and summary["integration_note"].strip(), summary

    rec_cmds = summary.get("recommended_integration_commands")
    assert isinstance(rec_cmds, list) and rec_cmds, summary
    assert any("git cherry-pick" in cmd for cmd in rec_cmds if isinstance(cmd, str)), rec_cmds

    # Manually cherry-pick verified commits onto main, then re-query project.brief.
    for sha in verified_shas:
        git(p.repo, "cherry-pick", sha)
    main_head_after = git(p.repo, "rev-parse", "HEAD")
    assert main_head_after != main_head_before

    brief_after = p.read("project.brief", include_details=True)
    summary_after = brief_after.get("local_delivery_summary")
    assert isinstance(summary_after, dict), brief_after
    assert summary_after.get("target_branch") == "main", summary_after
    assert summary_after.get("target_branch_head") == main_head_after, summary_after
    assert summary_after.get("integrated_into_target_branch") is True, summary_after


def test_r27_3_real_app_js_renders_local_delivery_summary_retry_blocked_note_and_markdown_oracle_with_strict_csp():
    _assert_static_console_strict_csp()

    materialize_cmd = (
        "deliveryctl verification.materialize_local --payload "
        '\'{"scope_id":"m8-ui","verification_id":"verif1234567890abcdef"}\''
    )
    cherry_pick_test = "git cherry-pick " + ("1" * 40)
    cherry_pick_dev = "git cherry-pick " + ("2" * 40)
    retry_blocked_cmd = (
        "deliveryctl task.retry --payload "
        '\'{"scope_id":"m8-ui","run_id":"run-1","request_id":"retry-blocked-1",'
        '"task_id":"t-dev","expected_revision":4,"reason":"Retry worker after no_git_output"}\''
    )
    md_preview = "# Behavioral Oracle: Port Validator\n\n- Accept ports 1..65535\n- Reject 0 and booleans"

    base_brief = {
        "project_summary": {
            "project_id": "m8-ui",
            "name": "M8 UI Fixture",
            "state": "EXECUTING",
            "control_status": "RUNNING",
            "target_branch": "main",
            "baseline_ref": "base-ref-1",
            "run_id": "run-1",
            "local_delivery_complete": True,
        },
        "oracles": [{"oracle_id": "oracle-v1", "state": "frozen", "oracle_content_ref": "oracle-receipt-1"}],
        "task_counts": {"DONE": 3},
        "tasks": [
            {"task_id": "t-oracle", "role": "test", "kind": "analysis", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
            {"task_id": "t-test", "role": "test", "kind": "verification", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
            {"task_id": "t-dev", "role": "develop", "kind": "change", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
        ],
        "verified_evidence": {"tasks": [], "local_verifications": []},
        "evidence_gaps": [],
        "pending_decisions": [],
        "next_actions": [],
        "resource_summary": {"quota_source": "unknown", "loaded": True, "active_attempts": 0, "queued_attempts": 0, "groups": {}},
        "candidate_evaluations": [],
        "cross_review_summary": None,
        "local_delivery_summary": {
            "target_branch": "main",
            "target_branch_head": "0" * 40,
            "integrated_into_target_branch": False,
            "verified_commits": ["1" * 40, "2" * 40],
            "latest_passed_verification_id": "verif1234567890abcdef",
            "materialized_delivery_dir": "/tmp/coco-home/deliveries/m8-ui/verif1234567",
            "materialize_command": materialize_cmd,
            "integration_note": "已验收本地记录尚未并入 main，请先物化可运行目录或按需 cherry-pick。",
            "recommended_integration_commands": [cherry_pick_test, cherry_pick_dev],
        },
        "details": {
            "oracles": [
                {
                    "oracle_id": "oracle-v1",
                    "state": "frozen",
                    "oracle_content_ref": "oracle-receipt-1",
                    "oracle_document_ref": "oracle-patch-1",
                    "oracle_preview": md_preview,
                }
            ],
            "local_verifications": [],
        },
        "markdown": "# M8 UI Fixture",
    }

    # 1) Unintegrated local_delivery_summary + Markdown oracle_preview.
    rendered_unintegrated = _run_delivery_app_js_in_node(base_brief, project_id="m8-ui")
    assert rendered_unintegrated["dl_body"]["hidden"] is False
    delivery_text = " ".join(rendered_unintegrated["visible_delivery"].values())
    assert re.search(r"尚未并入\s*main", delivery_text), (
        f"Expected clear '尚未并入 main' integration status in rendered delivery UI: {rendered_unintegrated['visible_delivery']}"
    )
    assert materialize_cmd in rendered_unintegrated["visible_code_texts"], rendered_unintegrated["visible_code_texts"]
    assert materialize_cmd in rendered_unintegrated["visible_copy_payloads"], rendered_unintegrated["visible_copy_payloads"]
    assert cherry_pick_test in rendered_unintegrated["visible_code_texts"], rendered_unintegrated["visible_code_texts"]
    assert cherry_pick_test in rendered_unintegrated["visible_copy_payloads"], rendered_unintegrated["visible_copy_payloads"]

    oracle_text = rendered_unintegrated["or_list"]["text"]
    assert "# Behavioral Oracle: Port Validator" in oracle_text, oracle_text
    assert "- Accept ports 1..65535" in oracle_text, oracle_text
    assert "diff --git" not in oracle_text, oracle_text

    # 2) Integrated local_delivery_summary ("已并入 main").
    integrated_brief = deepcopy(base_brief)
    integrated_brief["local_delivery_summary"]["integrated_into_target_branch"] = True
    integrated_brief["local_delivery_summary"]["target_branch_head"] = "9" * 40
    integrated_brief["local_delivery_summary"]["integration_note"] = "已验收本地提交已并入 main。"
    rendered_integrated = _run_delivery_app_js_in_node(integrated_brief, project_id="m8-ui")
    integrated_text = " ".join(rendered_integrated["visible_delivery"].values())
    assert re.search(r"已并入\s*main", integrated_text), (
        f"Expected clear '已并入 main' integration status in rendered delivery UI: {rendered_integrated['visible_delivery']}"
    )
    assert not re.search(r"尚未并入\s*main", integrated_text), (
        f"Integrated delivery view must not still claim '尚未并入 main': {rendered_integrated['visible_delivery']}"
    )

    # 3) RETRY_BLOCKED_TASK next_action renders copyable command + built-in NEXT_ACTION_NOTES note.
    blocked_brief = deepcopy(base_brief)
    blocked_brief["project_summary"]["local_delivery_complete"] = False
    blocked_brief["local_delivery_summary"] = None
    blocked_brief["evidence_gaps"] = [{"code": "TASK_BLOCKED", "task_id": "t-dev"}]
    blocked_brief["next_actions"] = [
        {
            "code": "RETRY_BLOCKED_TASK",
            "summary": "任务 t-dev 受阻（RESULT_INVALID: no_git_output），请执行 task.retry 恢复",
            "command": retry_blocked_cmd,
        }
    ]
    rendered_blocked = _run_delivery_app_js_in_node(blocked_brief, project_id="m8-ui")
    assert rendered_blocked["dl_next"]["hidden"] is False
    assert "RETRY_BLOCKED_TASK" in rendered_blocked["dl_next"]["text"]
    assert retry_blocked_cmd in rendered_blocked["dl_next"]["code_texts"]
    assert retry_blocked_cmd in rendered_blocked["dl_next"]["copy_payloads"]
    assert any(note.strip() for note in rendered_blocked["dl_next"]["notes"]), (
        f"Expected built-in NEXT_ACTION_NOTES['RETRY_BLOCKED_TASK'] guidance note in #dl-next: {rendered_blocked['dl_next']}"
    )

    # 4) Ordinary Markdown starting with `diff --git ` (no hunk) and `++ literal` inside raw patch are preserved.
    md_edge = deepcopy(base_brief)
    md_edge["details"]["oracles"][0]["oracle_preview"] = "diff --git note in ordinary markdown\n- keep this line"
    rendered_md_edge = _run_delivery_app_js_in_node(md_edge, project_id="m8-ui")
    assert "diff --git note in ordinary markdown" in rendered_md_edge["or_list"]["text"]

    raw_patch_edge = deepcopy(base_brief)
    raw_patch_edge["details"]["oracles"][0]["oracle_preview"] = (
        "diff --git a/spec.md b/spec.md\n--- /dev/null\n+++ b/spec.md\n@@ -0,0 +1,2 @@\n+# Spec\n+++ literal plusplus\n"
    )
    rendered_patch_edge = _run_delivery_app_js_in_node(raw_patch_edge, project_id="m8-ui")
    assert "++ literal plusplus" in rendered_patch_edge["or_list"]["text"]


def test_m8_hardening_replay_with_cache_materialize_guards_duplicate_edit_and_branch_resolution(m8_delivery, tmp_path):
    p = m8_delivery
    _, _, review_ref = p.freeze_object_oracle()

    # P1-1: commit_worktree_output idempotent replay succeeds even when untracked __pycache__/*.pyc stays on disk.
    attempt = p.dispatch("t-test")
    begun = p.write(
        "subagent.begin", attempt_id=attempt["attempt_id"], expected_revision=attempt["revision"],
        ticket=attempt["ticket"], plan_digest=attempt["plan_digest"],
    )
    running = p.write(
        "subagent.bind", attempt_id=begun["attempt_id"], expected_revision=begun["revision"],
        handle="m8-hardening:test",
    )
    task_rec = p.get("t-test")
    wt = Path(task_rec["workspace"])
    (wt / "tests").mkdir(parents=True, exist_ok=True)
    (wt / "tests" / "test_port.py").write_text(PORT_TEST_SUITE, encoding="utf-8")
    (wt / "tests" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (wt / "tests" / "__pycache__" / "test_port.cpython-315.pyc").write_bytes(b"\x00pyc")
    project = p.h.controller.project(p.scope)
    first = commit_worktree_output(p.h.controller.store, project, task_rec, running)
    replay = commit_worktree_output(p.h.controller.store, project, task_rec, running)
    assert replay["commit"] == first["commit"]

    # P2-4: duplicate task_id in edits reports /edits/1/task_id.
    proj = p.read("project.status")["project"]
    with pytest.raises(DeliveryError) as dup_err:
        p.write(
            "change.propose",
            change_id="dup-edit",
            expected_plan_revision=proj["plan_revision"],
            expected_baseline_revision=proj["baseline_revision"],
            raw_message="Duplicate edit",
            actor_id="owner",
            edits=[
                {"task_id": "t-dev", "expected_task_revision": 1, "patch": {"goal": "A"}},
                {"task_id": "t-dev", "expected_task_revision": 1, "patch": {"goal": "B"}},
            ],
        )
    assert dup_err.value.code == "INPUT_INVALID"
    assert dup_err.value.details.get("field_path") == "/edits/1/task_id"

    # P0-1 + P1-2: materialize_local protects COCO_HOME, existing regular files, non-empty unrelated dirs, relative/.. paths.
    p_test_rec = p.get("t-test")
    p.write(
        "task.submit_result", attempt_id=running["attempt_id"], expected_revision=p_test_rec["task_revision"],
        execution_ended=True, exit_code=0,
        manifest={
            "schema_version": 1, "project_id": p.scope, "task_id": "t-test",
            "task_revision": p_test_rec["task_revision"], "task_brief_digest": p_test_rec["brief_digest"],
            "attempt_id": running["attempt_id"], "authority_epoch": proj["epoch"],
            "outcome": "OUTPUT_READY", "outputs": [{"kind": "git_commit", "ref": first["commit"]}],
        },
    )
    p.produce_git("t-dev", {"src/__init__.py": PORT_IMPL_GOOD})
    verified = p.verify_local()
    assert verified["status"] == "PASSED"
    p.complete_oracle_task(review_ref)

    user_file = tmp_path / "important.txt"
    user_file.write_text("do not delete", encoding="utf-8")
    user_dir = tmp_path / "important-dir"
    user_dir.mkdir()
    (user_dir / "keep.txt").write_text("keep me", encoding="utf-8")

    for forbidden in (
        str(p.coco_home),
        str(p.coco_home / "projects"),
        str(p.coco_home / "deliveries"),
        str(user_file),
        str(user_dir),
    ):
        with pytest.raises(DeliveryError) as exc:
            p.read("verification.materialize_local", output_dir=forbidden)
        assert exc.value.code == "WORKSPACE_CONFLICT", (forbidden, exc.value.code)
    assert user_file.read_text(encoding="utf-8") == "do not delete"
    assert (user_dir / "keep.txt").read_text(encoding="utf-8") == "keep me"

    for invalid in ("relative/out", str(tmp_path / "a" / ".." / "b")):
        with pytest.raises(DeliveryError) as exc:
            p.read("verification.materialize_local", output_dir=invalid)
        assert exc.value.code == "INPUT_INVALID", (invalid, exc.value.code)

    # Explicit /tmp path works on macOS (despite /tmp -> /private/tmp OS symlink) and allows CoCo re-materialization.
    tmp_target = Path("/tmp") / f"coco-m8-mat-test-{os.getpid()}"
    try:
        m1 = _unwrap_result(p.read("verification.materialize_local", output_dir=str(tmp_target)))
        assert m1["combined_tree"] == verified["combined_tree"]
        m2 = _unwrap_result(p.read("verification.materialize_local", output_dir=str(tmp_target)))
        assert m2["combined_tree"] == verified["combined_tree"]
    finally:
        shutil.rmtree(tmp_target, ignore_errors=True)

    # Unresolved configured target_branch must NOT silently fall back to HEAD.
    stored_proj = p.h.controller.store.get(p.scope, "project", p.scope)
    p.h.controller.store.put(
        p.scope, "project", p.scope,
        {**stored_proj, "target_branch": "nonexistent-branch"}, stored_proj["revision"],
    )
    brief_missing_branch = p.read("project.brief")
    lds = brief_missing_branch["local_delivery_summary"]
    assert lds["target_branch"] == "nonexistent-branch"
    assert lds["target_branch_head"] is None
    assert lds["integrated_into_target_branch"] is False


def test_r27_3_materialize_local_over_live_daemon_avoids_sqlite_thread_affinity_fault(tmp_path):
    """Regression guard: verification.materialize_local over live async daemon must not touch SQLite from _run_thread."""
    from tempfile import TemporaryDirectory
    from test_transport_contract import LocalDelivery

    resources = tmp_path / "orchestrator.json"
    resources.write_text(json.dumps({
        "g": {"maxConcurrent": 1, "pool": {"test": [{"model": "fixture", "effort": "high", "harness": "fixture"}]}},
    }), encoding="utf-8")
    with TemporaryDirectory(prefix="cc-mat-") as directory:
        daemon = LocalDelivery(Path(directory), tmp_path, resources)
        daemon.start()
        try:
            repo = tmp_path / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "main")
            git(repo, "config", "user.name", "M8 Tester")
            git(repo, "config", "user.email", "m8@example.invalid")
            (repo / "src").mkdir()
            (repo / "src" / "__init__.py").write_text("def parse_port(v):\n    raise NotImplementedError\n", encoding="utf-8")
            git(repo, "add", "src/__init__.py")
            git(repo, "commit", "-m", "init")
            base_sha = git(repo, "rev-parse", "HEAD")

            # Seed a verified local delivery directly in daemon's SQLite store before testing live IPC dispatch.
            git(repo, "checkout", "-b", "branch-test")
            (repo / "tests").mkdir()
            (repo / "tests" / "test_port.py").write_text("from src import parse_port\ndef test_ok(): assert parse_port('80') == 80\n", encoding="utf-8")
            git(repo, "add", "tests/test_port.py")
            git(repo, "commit", "-m", "add test")
            test_sha = git(repo, "rev-parse", "HEAD")

            git(repo, "checkout", base_sha)
            git(repo, "checkout", "-b", "branch-dev")
            (repo / "src" / "__init__.py").write_text("def parse_port(v):\n    return int(v)\n", encoding="utf-8")
            git(repo, "add", "src/__init__.py")
            git(repo, "commit", "-m", "impl")
            dev_sha = git(repo, "rev-parse", "HEAD")

            # Compute exact combined tree via a throwaway branch and restore main.
            git(repo, "checkout", "-b", "branch-combine", test_sha)
            git(repo, "cherry-pick", dev_sha)
            combined_tree = git(repo, "rev-parse", "HEAD^{tree}")
            git(repo, "checkout", "main")
            git(repo, "branch", "-D", "branch-combine")

            daemon.cli("project.register", scope_id="live-mat", request_id="reg-1", expected_absent=True,
                       repository_id="local-live-mat", name="Live Mat", target_branch="main", workspace=str(repo),
                       policy={"delivery_tier": "local_only"})

            from controller.storage import Store
            store = Store(daemon.home)
            try:
                store.put("live-mat", "local_verification", "vid-live-0001", {
                    "verification_id": "vid-live-0001",
                    "status": "PASSED",
                    "created_at": 1.0,
                    "base_commit": base_sha,
                    "test_commit": test_sha,
                    "develop_commit": dev_sha,
                    "combined_tree": combined_tree,
                }, None)
            finally:
                store.close()

            # Forbidden checkout path returns WORKSPACE_CONFLICT (never INTERNAL_ERROR).
            bad = daemon.cli_process("verification.materialize_local", {"scope_id": "live-mat", "output_dir": str(repo)})
            assert bad.returncode != 0
            err = json.loads(bad.stderr or bad.stdout)
            assert err["error"]["code"] == "WORKSPACE_CONFLICT", err

            # Valid live daemon call materializes cleanly via worker thread without SQLite thread-affinity crash.
            mat = daemon.cli("verification.materialize_local", scope_id="live-mat")
            assert mat["verification_id"] == "vid-live-0001"
            assert mat["combined_tree"] == combined_tree
            out_dir = Path(mat["output_dir"])
            assert (out_dir / "src" / "__init__.py").is_file()
            assert (out_dir / "tests" / "test_port.py").is_file()
            assert git(repo, "rev-parse", "main") == base_sha

            # Multi-commit retried task chain: recommended_integration_commands emits range base..tip and applies cleanly!
            git(repo, "checkout", "branch-dev")
            (repo / "src" / "__init__.py").write_text("def parse_port(v):\n    return int(str(v).strip())\n", encoding="utf-8")
            git(repo, "add", "src/__init__.py")
            git(repo, "commit", "-m", "retry fix")
            dev_sha2 = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "-b", "branch-combine-2", test_sha)
            git(repo, "merge", "--no-edit", "--no-ff", dev_sha2)
            combined_tree2 = git(repo, "rev-parse", "HEAD^{tree}")
            git(repo, "checkout", "main")
            git(repo, "branch", "-D", "branch-combine-2")

            store = Store(daemon.home)
            try:
                store.put("live-mat", "local_verification", "vid-live-0002", {
                    "verification_id": "vid-live-0002",
                    "status": "PASSED",
                    "created_at": 2.0,
                    "base_commit": base_sha,
                    "test_commit": test_sha,
                    "develop_commit": dev_sha2,
                    "combined_tree": combined_tree2,
                }, None)
            finally:
                store.close()

            brief_multi = daemon.cli("project.brief", scope_id="live-mat")
            lds_multi = brief_multi["local_delivery_summary"]
            assert lds_multi["integrated_into_target_branch"] is False
            rec_cmds = lds_multi["recommended_integration_commands"]
            assert f"git cherry-pick {base_sha}..{dev_sha2}" in rec_cmds, rec_cmds
            for cmd in rec_cmds:
                git(repo, *cmd.split()[1:])
            brief_after = daemon.cli("project.brief", scope_id="live-mat")
            assert brief_after["local_delivery_summary"]["integrated_into_target_branch"] is True

            # Verify DAG edge cases: B->A->C (chained task bases) and B->A->{C,D} (shared prefix fork) apply cleanly!
            git(repo, "checkout", "main")
            git(repo, "reset", "--hard", base_sha)
            git(repo, "checkout", "-b", "dag-a", base_sha)
            (repo / "a.txt").write_text("a\n", encoding="utf-8")
            git(repo, "add", "a.txt")
            git(repo, "commit", "-m", "commit A")
            sha_a = git(repo, "rev-parse", "HEAD")

            git(repo, "checkout", "-b", "dag-c", sha_a)
            (repo / "c.txt").write_text("c\n", encoding="utf-8")
            git(repo, "add", "c.txt")
            git(repo, "commit", "-m", "commit C")
            sha_c = git(repo, "rev-parse", "HEAD")

            git(repo, "checkout", "-b", "dag-d", sha_a)
            (repo / "d.txt").write_text("d\n", encoding="utf-8")
            git(repo, "add", "d.txt")
            git(repo, "commit", "-m", "commit D")
            sha_d = git(repo, "rev-parse", "HEAD")
            git(repo, "checkout", "main")

            from controller.intent import _build_local_delivery_summary
            store = Store(daemon.home)
            try:
                proj = store.get("live-mat", "project", "live-mat")
                # Case 1: B -> A -> C with bases B and A must keep BOTH A and C!
                s1 = _build_local_delivery_summary(
                    store, "live-mat", proj,
                    [
                        {"task_id": "t-a", "role": "develop", "kind": "change", "state": "DONE",
                         "completion_tier": "local", "worktree_base_commit": base_sha, "verified_git_commits": [sha_a]},
                        {"task_id": "t-c", "role": "develop", "kind": "change", "state": "DONE",
                         "completion_tier": "local", "worktree_base_commit": sha_a, "verified_git_commits": [sha_c]},
                    ],
                    [],
                )
                assert s1["recommended_integration_commands"] == [f"git cherry-pick {sha_a}", f"git cherry-pick {sha_c}"], s1
                # Case 2: B -> A -> {C, D} with both based on B must NOT replay A twice!
                s2 = _build_local_delivery_summary(
                    store, "live-mat", proj,
                    [
                        {"task_id": "t-c", "role": "develop", "kind": "change", "state": "DONE",
                         "completion_tier": "local", "worktree_base_commit": base_sha, "verified_git_commits": [sha_c]},
                        {"task_id": "t-d", "role": "develop", "kind": "change", "state": "DONE",
                         "completion_tier": "local", "worktree_base_commit": base_sha, "verified_git_commits": [sha_d]},
                    ],
                    [],
                )
                assert s2["recommended_integration_commands"] == [f"git cherry-pick {base_sha}..{sha_c}", f"git cherry-pick {sha_d}"], s2
                # Case 3: A (base B), C (base A), D (base B) -> A must NOT be reordered after C!
                s3 = _build_local_delivery_summary(
                    store, "live-mat", proj,
                    [
                        {"task_id": "t-a", "role": "develop", "kind": "change", "state": "DONE",
                         "completion_tier": "local", "worktree_base_commit": base_sha, "verified_git_commits": [sha_a]},
                        {"task_id": "t-c", "role": "develop", "kind": "change", "state": "DONE",
                         "completion_tier": "local", "worktree_base_commit": sha_a, "verified_git_commits": [sha_c]},
                        {"task_id": "t-d", "role": "develop", "kind": "change", "state": "DONE",
                         "completion_tier": "local", "worktree_base_commit": base_sha, "verified_git_commits": [sha_d]},
                    ],
                    [],
                )
                assert s3["recommended_integration_commands"] == [f"git cherry-pick {base_sha}..{sha_d}", f"git cherry-pick {sha_c}"], s3
                for cmd in s3["recommended_integration_commands"]:
                    git(repo, *cmd.split()[1:])
                assert (repo / "a.txt").is_file() and (repo / "c.txt").is_file() and (repo / "d.txt").is_file()
            finally:
                store.close()
        finally:
            daemon.close()


