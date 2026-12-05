"""Independent Test Oracle (Oracle B) for CoCo M7 (Beta 4): COCO-BETA-R22 & COCO-BETA-R23.

Covers:
1. R22 P2-01: `COMPLETE_ORACLE_TASK` in `project.brief.next_actions` after `oracle.register`
   freezes a Git-output Oracle, priority ordering below active dispatch/verify actions,
   zero placeholders (`task_id`, record `expected_revision == task["revision"]`, real
   `review_ref`), and direct execution transitioning `t-oracle` to `DONE` (`completed_local`).
2. R22 P2-04: All-local-DONE state clarity (`project_summary.local_delivery_complete is True`,
   clear `markdown` explanation of `completed_local` + `EXECUTING` remaining open for
   `change.propose` or candidate acceptance), plus real unmodified `controller/console_static/app.js`
   execution in Node verifying both `COMPLETE_ORACLE_TASK` rendering and `local_delivery_complete`
   delivery view clarity with strict CSP preserved.
3. R22 P2-03: `subagent.status` real `last_activity_at` (spool log mtime with clean fallback to
   `began_at`/`reserved_at`) and `spool_logs`; `project.brief(include_details=True)` resolving
   Git-output Oracle `oracle_document_ref` (patch ref) and secret-scrubbed `oracle_preview`.
4. R23 P2-02: Non-polluting `TEST_RUNNER_UNAVAILABLE` `recoverable_action` (recommends separate
   project venv + `python_executable`, never suggests `pip install` into the failing/CoCo venv).
5. R23 P2-05: `verification.local` temp-directory isolation under `<COCO_HOME>/tmp` (`0700`) for
   both `TMPDIR` and pytest `cwd`, plus cleanup of `coco-local-verify-*` after verification returns.
6. R23 Docs: `skills/SKILL.md` and `skills/roles/leader.md` documentation for closing the Oracle
   task via `task.complete`, same-project second iteration (`change.propose` -> `decision.submit`
   -> `change.apply`), and `COCO_HOME/tmp` isolation.
"""

from itertools import count
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

from controller import local_verification
from controller.command_contracts import validate_command_payload
from controller.errors import DeliveryError
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import INVOCATION, commit_files, git


REPO_ROOT = Path(__file__).resolve().parent.parent
CONSOLE_STATIC = REPO_ROOT / "controller" / "console_static"
SKILLS_DIR = REPO_ROOT / "skills"

FAKE_ORACLE_SECRET = "ghp_m7OraclePreviewSecret1234567890abcd"
PORT_ORACLE_DOC = (
    "# Behavioral Oracle: port 1..65535\n"
    "Accept integer ports in 1..65535; reject 0, negatives, booleans, and values > 65535.\n"
    f"Fixture token that must be redacted: {FAKE_ORACLE_SECRET}\n"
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
PORT_IMPL = (
    "def valid_port(port: int) -> bool:\n"
    "    return type(port) is int and 1 <= port <= 65535\n"
)


# --- Shared in-process delivery & CLI helpers ---


class M7Delivery:
    """In-process Controller + real Git repository fixture for M7 contract verification."""

    def __init__(self, harness, repo, *, scope="m7-demo"):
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
            repository_id="local-m7",
            name="M7 Local Delivery Fixture",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        self.write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": ["COCO-BETA-R22", "COCO-BETA-R23"]},
            raw_message="Approve M7 local delivery fixture baseline.",
            actor_id="owner",
        )
        baseline_ref = self.read("project.status")["project"]["baseline_ref"]
        self.write(
            "plan.commit",
            expected_revision=0,
            baseline_ref=baseline_ref,
            tasks=[
                task("t-oracle", owned_paths=["docs/oracle"])
                | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("t-dev", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        self.write("run.start", expected_revision=0)
        self.write(
            "resources.observe",
            scope_id="authority",
            observation={"signal": "HOST_EXPOSED", "source": "m7-oracle-fixture", "harness": "native"},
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
        return self.read(command, request_id=f"m7-{next(self.ids)}", **payload)["result"]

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
            max_attempts_per_candidate=3,
            max_total_attempts=3,
            **preparation,
        )["attempt"]

    def produce(self, task_id, files):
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
            handle=f"m7-fixture:{task_id}:{begun['attempt_id']}",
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

    def freeze_git_oracle(self, *, oracle_id="oracle-v1", doc_content=PORT_ORACLE_DOC):
        self.produce("t-oracle", {"docs/oracle/port_oracle.md": doc_content})
        output = self.outputs("t-oracle")[0]
        assert output["source_kind"] == "git_commit"
        receipt_ref = output["ref"]
        patch_ref = output["required_object_refs"][0]
        assert receipt_ref != patch_ref
        review_ref = self.object("Leader reviewed port 1..65535 behavioral Oracle and approved it.")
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
        assert oracle["oracle_content_ref"] == receipt_ref
        assert oracle["review"]["evidence_ref"] == review_ref
        return oracle, receipt_ref, patch_ref, review_ref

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
def m7_delivery(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        yield M7Delivery(harness, tmp_path / "repo")
    finally:
        harness.controller.close()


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


def _extract_command_payload_strings(markdown_text, command_name):
    """Extract raw JSON payload strings following `command_name ... --payload '...'`."""
    unfolded = re.sub(r"\\\r?\n\s*", " ", markdown_text)
    pattern = re.compile(
        rf"\b{re.escape(command_name)}\b[^\n]*?--payload\s+(?:'([^']+)'|\"([^\"]+)\")"
    )
    return [m.group(1) if m.group(1) is not None else m.group(2) for m in pattern.finditer(unfolded)]


def _find_oracle_entries(brief, oracle_id):
    found = []
    for item in brief.get("oracles") or []:
        if isinstance(item, dict) and item.get("oracle_id") == oracle_id:
            found.append(item)
    details = brief.get("details")
    if isinstance(details, dict):
        for value in details.values():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict) and item.get("oracle_id") == oracle_id:
                        found.append(item)
    return found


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
  if (!el) return { exists: false, hidden: true, className: '', text: '', code_texts: [], copy_payloads: [] };
  return {
    exists: true,
    hidden: Boolean(el.hidden),
    className: el.className,
    text: el.textContent,
    code_texts: el.querySelectorAll('.cmd__text').map((n) => n.textContent),
    copy_payloads: el.querySelectorAll('[data-copy]').map((n) => n.getAttribute('data-copy')),
  };
}

(async () => {
  vm.runInThisContext(appJs, { filename: 'app.js' });
  await flush();

  const visibleDeliveryGuide = {};
  for (const [id, el] of byId.entries()) {
    if ((id.startsWith('dl-') || id.startsWith('bl-'))
        && !['dl-empty', 'dl-body', 'dl-project'].includes(id)
        && !el.hidden) {
      visibleDeliveryGuide[id] = el.textContent;
    }
  }

  const output = {
    dl_empty: inspectEl('dl-empty'),
    dl_body: inspectEl('dl-body'),
    bl_state: inspectEl('bl-state'),
    bl_note: inspectEl('bl-note'),
    dl_flow: inspectEl('dl-flow'),
    dl_next: inspectEl('dl-next'),
    gap_list: inspectEl('gap-list'),
    dec_list: inspectEl('dec-list'),
    tk_body: inspectEl('tk-body'),
    or_list: inspectEl('or-list'),
    visible_delivery_guide: visibleDeliveryGuide,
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
            "configuration_revision": "sha256:m7fixture0001",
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
            "projects": [{"project_id": project_id, "name": brief["project_summary"]["name"], "state": brief["project_summary"]["state"]}],
            "latest_cursor": 1,
        },
        "brief": brief,
        "cursor": 1,
    }


def _run_delivery_app_js_in_node(brief, *, project_id="m7-demo"):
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
    # index.html must not contain inline scripts, inline styles, or inline event handlers.
    for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", index_html, re.DOTALL | re.IGNORECASE):
        assert match.group(2).strip() == "", f"Inline <script> violates strict CSP: {match.group(0)}"
        assert re.search(r"\bsrc=", match.group(1), re.IGNORECASE), match.group(0)
    assert not re.search(r"<style\b", index_html, re.IGNORECASE), "Inline <style> violates strict CSP"
    assert not re.search(r"\bon[a-z]+\s*=", index_html, re.IGNORECASE), "Inline event handler violates strict CSP"
    assert not re.search(r"\bstyle\s*=", index_html, re.IGNORECASE), "Inline style attribute violates strict CSP"
    # app.js must not use innerHTML / eval / Function / inline style mutation.
    assert not re.search(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b", app_js)
    assert not re.search(r"\beval\s*\(|\bnew\s+Function\b", app_js)


def _assert_rendered_local_delivery_complete(rendered):
    assert rendered["dl_body"]["hidden"] is False
    assert rendered["dl_empty"]["hidden"] is True
    # Must not present misleading bare "in progress" status.
    bl_state_text = rendered["bl_state"]["text"].strip()
    assert bl_state_text not in {"", "执行中", "进行中"}, rendered["bl_state"]
    dl_flow_text = rendered["dl_flow"]["text"]
    assert "进行中" not in dl_flow_text and "取证中" not in dl_flow_text, rendered["dl_flow"]
    # Visible delivery header/guidance area (explicitly excluding #raw-md / #raw-json / #tk-body)
    # must clearly communicate all-local completion and why EXECUTING remains open.
    combined_guide = " ".join(rendered["visible_delivery_guide"].values())
    assert any(
        token in combined_guide
        for token in (
            "completed_local",
            "全部本地任务",
            "本地任务已完成",
            "本地交付已完成",
            "本地已完成",
            "local_delivery_complete",
        )
    ), f"Rendered delivery view must clearly communicate local completion: {rendered['visible_delivery_guide']}"
    assert "change.propose" in combined_guide, (
        f"Rendered delivery view must explain EXECUTING stays available for change.propose: {rendered['visible_delivery_guide']}"
    )
    assert any(
        token in combined_guide.lower()
        for token in ("验收", "迭代", "候选", "candidate", "acceptance")
    ), f"Rendered delivery view must mention follow-up iteration or candidate acceptance: {rendered['visible_delivery_guide']}"


# --- 1. R22 P2-01: COMPLETE_ORACLE_TASK in project.brief.next_actions ---


def test_r22_p2_01_complete_oracle_task_priority_and_zero_placeholder_execution(m7_delivery):
    p = m7_delivery
    oracle, _, _, review_ref = p.freeze_git_oracle()

    # While higher-priority work remains (t-test/t-dev READY), DISPATCH_TASK stays first.
    brief_ready = p.read("project.brief")
    assert brief_ready["next_actions"], brief_ready
    assert brief_ready["next_actions"][0]["code"] == "DISPATCH_TASK", brief_ready["next_actions"]

    # Produce t-test and t-dev; while verification is pending, VERIFY_LOCAL stays first.
    p.produce("t-test", {"tests/test_port.py": PORT_TEST_SUITE})
    p.produce("t-dev", {"src/__init__.py": PORT_IMPL})
    brief_verify = p.read("project.brief")
    assert brief_verify["next_actions"][0]["code"] == "VERIFY_LOCAL", brief_verify["next_actions"]

    # Complete local verification: t-test and t-dev become DONE (completed_local); t-oracle stays OUTPUT_READY.
    verified = p.verify_local()
    assert verified["status"] == "PASSED" and verified["delivery_outcome"] == "completed_local"
    assert p.get("t-test")["state"] == "DONE" and p.get("t-test")["delivery_outcome"] == "completed_local"
    assert p.get("t-dev")["state"] == "DONE" and p.get("t-dev")["delivery_outcome"] == "completed_local"
    t_oracle = p.get("t-oracle")
    assert t_oracle["state"] == "OUTPUT_READY"
    # Record revision differs from task_revision after workspace_prepare + dispatch + submit + oracle bind.
    assert t_oracle["revision"] != t_oracle["task_revision"]

    # Now COMPLETE_ORACLE_TASK must be the top next_action with zero placeholders.
    brief_pending = p.read("project.brief")
    assert brief_pending["project_summary"].get("local_delivery_complete") is not True
    actions = brief_pending["next_actions"]
    assert actions and actions[0]["code"] == "COMPLETE_ORACLE_TASK", actions

    command = actions[0]["command"]
    assert "<" not in command and ">" not in command, f"Placeholders forbidden in COMPLETE_ORACLE_TASK: {command}"
    cmd_name, cmd_payload = _parse_cli_action_command(command)
    assert cmd_name == "task.complete", actions[0]
    validate_command_payload("task.complete", cmd_payload)
    assert cmd_payload["scope_id"] == p.scope
    assert cmd_payload["task_id"] == "t-oracle"
    assert cmd_payload["expected_revision"] == t_oracle["revision"], (
        f"task.complete expected_revision must match task['revision'] ({t_oracle['revision']}), "
        f"not task_revision ({t_oracle['task_revision']}): {cmd_payload}"
    )
    assert cmd_payload["review_ref"] == review_ref
    assert isinstance(cmd_payload.get("request_id"), str) and cmd_payload["request_id"].strip()

    # Feed this real brief into unmodified app.js in Node and confirm #dl-next displays it with copy button.
    rendered = _run_delivery_app_js_in_node(brief_pending, project_id=p.scope)
    assert rendered["dl_next"]["hidden"] is False
    assert "COMPLETE_ORACLE_TASK" in rendered["dl_next"]["text"]
    assert command in rendered["dl_next"]["code_texts"]
    assert command in rendered["dl_next"]["copy_payloads"]

    # Executing that exact parsed payload transitions t-oracle to DONE (completed_local).
    completed = p.call("task.complete", cmd_payload)["result"]
    assert completed["state"] == "DONE"
    assert completed["completion_tier"] == "local"
    assert completed["delivery_outcome"] == "completed_local"
    assert completed["completion_review_ref"] == review_ref


# --- 2. R22 P2-04: All-Local-DONE State Clarity + Real app.js Node Verification ---


def test_r22_p2_04_all_local_done_brief_summary_and_markdown_clarity(m7_delivery, tmp_path):
    # Sanity check: empty DRAFT / BASELINED project must never report local_delivery_complete=True.
    empty_dir = tmp_path / "empty-check"
    empty_dir.mkdir()
    empty_harness = ControllerFixture(empty_dir)
    try:
        empty_repo = tmp_path / "empty-repo"
        empty_repo.mkdir()
        empty_harness.controller.execute(
            "project.register",
            {
                "scope_id": "empty-proj",
                "request_id": "empty-reg",
                "expected_absent": True,
                "repository_id": "local-empty",
                "name": "Empty Project",
                "target_branch": "main",
                "workspace": str(empty_repo),
                "policy": {},
            },
            empty_harness.operator,
        )
        draft_brief = empty_harness.controller.execute(
            "project.brief", {"scope_id": "empty-proj"}, empty_harness.leader("empty-proj")
        )
        assert draft_brief["project_summary"].get("local_delivery_complete") is not True
    finally:
        empty_harness.controller.close()

    p = m7_delivery
    oracle, _, _, review_ref = p.freeze_git_oracle()
    p.produce("t-test", {"tests/test_port.py": PORT_TEST_SUITE})
    p.produce("t-dev", {"src/__init__.py": PORT_IMPL})
    verified = p.verify_local()
    assert verified["status"] == "PASSED" and verified["delivery_outcome"] == "completed_local"

    t_oracle = p.get("t-oracle")
    p.write(
        "task.complete",
        task_id="t-oracle",
        expected_revision=t_oracle["revision"],
        review_ref=review_ref,
    )

    for task_id in ("t-oracle", "t-test", "t-dev"):
        rec = p.get(task_id)
        assert rec["state"] == "DONE" and rec["delivery_outcome"] == "completed_local", rec

    brief_done = p.read("project.brief")
    assert brief_done["evidence_gaps"] == []
    assert brief_done["pending_decisions"] == []
    assert brief_done["task_counts"] == {"DONE": 3}
    assert brief_done["project_summary"]["state"] == "EXECUTING"
    assert brief_done["project_summary"].get("local_delivery_complete") is True, brief_done["project_summary"]
    assert not any(a.get("code") == "COMPLETE_ORACLE_TASK" for a in brief_done["next_actions"])

    md = brief_done["markdown"]
    assert "completed_local" in md, md
    assert "EXECUTING" in md, md
    assert "change.propose" in md, md
    assert any(tok in md.lower() for tok in ("已完成", "全部本地", "local_delivery_complete", "all local")), md
    assert any(tok in md.lower() for tok in ("验收", "迭代", "候选", "candidate", "acceptance")), md

    # Real unmodified app.js in Node fed with the real all-DONE brief.
    rendered = _run_delivery_app_js_in_node(brief_done, project_id=p.scope)
    _assert_rendered_local_delivery_complete(rendered)


def test_r22_p2_04_real_app_js_renders_complete_oracle_and_local_done_with_strict_csp():
    _assert_static_console_strict_csp()

    complete_cmd = (
        "deliveryctl task.complete --payload "
        '\'{"scope_id":"m7-ui","run_id":"run-1","request_id":"complete-oracle-1",'
        '"task_id":"t-oracle","expected_revision":5,"review_ref":"rev-obj-1"}\''
    )
    pending_oracle_brief = {
        "project_summary": {
            "project_id": "m7-ui",
            "name": "M7 UI Fixture",
            "state": "EXECUTING",
            "control_status": "RUNNING",
            "target_branch": "main",
            "baseline_ref": "base-ref-1",
            "run_id": "run-1",
            "local_delivery_complete": False,
        },
        "oracles": [{"oracle_id": "oracle-v1", "state": "frozen", "oracle_content_ref": "oracle-ref-1"}],
        "task_counts": {"DONE": 2, "OUTPUT_READY": 1},
        "tasks": [
            {"task_id": "t-oracle", "role": "test", "kind": "analysis", "state": "OUTPUT_READY", "deliver_to": "local"},
            {"task_id": "t-test", "role": "test", "kind": "verification", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
            {"task_id": "t-dev", "role": "develop", "kind": "change", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
        ],
        "verified_evidence": {"tasks": [], "local_verifications": []},
        "evidence_gaps": [{"code": "TASK_AWAITING_VERIFICATION", "task_id": "t-oracle"}],
        "pending_decisions": [],
        "next_actions": [
            {
                "code": "COMPLETE_ORACLE_TASK",
                "summary": "Oracle 任务 t-oracle 已冻结，请执行 task.complete 完成任务收尾",
                "command": complete_cmd,
            }
        ],
        "resource_summary": {"quota_source": "unknown", "loaded": True, "active_attempts": 0, "queued_attempts": 0, "groups": {}},
        "candidate_evaluations": [],
        "cross_review_summary": None,
        "details": None,
        "markdown": "# M7 UI Fixture",
    }

    rendered_pending = _run_delivery_app_js_in_node(pending_oracle_brief, project_id="m7-ui")
    assert rendered_pending["dl_next"]["hidden"] is False
    assert "COMPLETE_ORACLE_TASK" in rendered_pending["dl_next"]["text"]
    assert complete_cmd in rendered_pending["dl_next"]["code_texts"]
    assert complete_cmd in rendered_pending["dl_next"]["copy_payloads"]

    all_local_done_brief = {
        **pending_oracle_brief,
        "project_summary": {**pending_oracle_brief["project_summary"], "local_delivery_complete": True},
        "task_counts": {"DONE": 3},
        "tasks": [
            {"task_id": "t-oracle", "role": "test", "kind": "analysis", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
            {"task_id": "t-test", "role": "test", "kind": "verification", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
            {"task_id": "t-dev", "role": "develop", "kind": "change", "state": "DONE", "deliver_to": "local", "completion_tier": "local", "delivery_outcome": "completed_local"},
        ],
        "evidence_gaps": [],
        "pending_decisions": [],
        "next_actions": [],
    }
    rendered_done = _run_delivery_app_js_in_node(all_local_done_brief, project_id="m7-ui")
    _assert_rendered_local_delivery_complete(rendered_done)


# --- 3. R22 P2-03: subagent.status Activity + project.brief Oracle Preview ---


def test_r22_p2_03_subagent_status_reports_spool_activity_and_clean_fallback(m7_delivery):
    p = m7_delivery

    # 1) RESERVED (no began_at, no spool directory yet): must never crash.
    reserved = p.dispatch("t-oracle")
    attempt_id = reserved["attempt_id"]
    status_reserved = p.read("subagent.status", attempt_id=attempt_id)
    reserved_activity = status_reserved.get("last_activity_at")
    if reserved_activity is not None:
        assert isinstance(reserved_activity, (int, float))
        assert not isinstance(reserved_activity, bool)
    assert not (status_reserved.get("spool_logs") or {}), status_reserved

    # 2) RUNNING (began_at present, still no spool files): falls back cleanly to began_at.
    begun = p.write(
        "subagent.begin",
        attempt_id=attempt_id,
        expected_revision=reserved["revision"],
        ticket=reserved["ticket"],
        plan_digest=reserved["plan_digest"],
    )
    bound = p.write(
        "subagent.bind",
        attempt_id=attempt_id,
        expected_revision=begun["revision"],
        handle=f"m7-activity:{attempt_id}",
    )
    status_no_spool = p.read("subagent.status", attempt_id=attempt_id)
    began_at = begun["began_at"]
    assert isinstance(status_no_spool.get("last_activity_at"), (int, float))
    assert not isinstance(status_no_spool["last_activity_at"], bool)
    assert status_no_spool["last_activity_at"] == pytest.approx(began_at, abs=0.05)
    assert "stdout" not in (status_no_spool.get("spool_logs") or {})

    # 3) Write <COCO_HOME>/spool/<attempt_id>/stdout.log with a newer mtime -> reflected in last_activity_at & spool_logs.
    spool_dir = p.coco_home / "spool" / attempt_id
    spool_dir.mkdir(parents=True, exist_ok=True)
    stdout_log = spool_dir / "stdout.log"
    stdout_log.write_text("worker progress line 1\n", encoding="utf-8")
    stdout_mtime = began_at + 15.0
    os.utime(stdout_log, (stdout_mtime, stdout_mtime))

    status_stdout = p.read("subagent.status", attempt_id=attempt_id)
    assert isinstance(status_stdout.get("last_activity_at"), (int, float))
    assert not isinstance(status_stdout["last_activity_at"], bool)
    assert status_stdout["last_activity_at"] >= stdout_mtime - 0.05
    spool_logs = status_stdout.get("spool_logs")
    assert isinstance(spool_logs, dict) and "stdout" in spool_logs, status_stdout
    stdout_reported = Path(spool_logs["stdout"])
    if not stdout_reported.is_absolute():
        stdout_reported = p.coco_home / stdout_reported
    assert stdout_reported.resolve() == stdout_log.resolve()

    # 4) Newer stderr.log advances last_activity_at and appears in spool_logs; persists after completion.
    stderr_log = spool_dir / "stderr.log"
    stderr_log.write_text("diagnostic warning\n", encoding="utf-8")
    stderr_mtime = stdout_mtime + 10.0
    os.utime(stderr_log, (stderr_mtime, stderr_mtime))

    record = p.get("t-oracle")
    sha = commit_files(Path(record["workspace"]), {"docs/oracle/port_oracle.md": PORT_ORACLE_DOC})
    p.write(
        "task.submit_result",
        attempt_id=bound["attempt_id"],
        expected_revision=record["task_revision"],
        execution_ended=True,
        exit_code=0,
        manifest={
            "schema_version": 1,
            "project_id": p.scope,
            "task_id": "t-oracle",
            "task_revision": record["task_revision"],
            "task_brief_digest": record["brief_digest"],
            "attempt_id": bound["attempt_id"],
            "authority_epoch": p.read("project.status")["project"]["epoch"],
            "outcome": "OUTPUT_READY",
            "outputs": [{"kind": "git_commit", "ref": sha}],
        },
    )
    status_done = p.read("subagent.status", attempt_id=attempt_id)
    assert status_done["state"] == "SUCCEEDED"
    assert isinstance(status_done.get("last_activity_at"), (int, float))
    assert status_done["last_activity_at"] >= stderr_mtime - 0.05
    assert "stdout" in status_done.get("spool_logs", {})
    assert "stderr" in status_done.get("spool_logs", {})


def test_r22_p2_03_project_brief_resolves_git_oracle_preview_and_scrubs_secrets(m7_delivery):
    p = m7_delivery
    _, receipt_ref, patch_ref, _ = p.freeze_git_oracle(doc_content=PORT_ORACLE_DOC)

    # Confirm the stored oracle_content_ref is the JSON git_commit receipt pointing to patch_ref.
    receipt_json = json.loads(p.read("object.get", object_ref=receipt_ref)["content"])
    assert receipt_json.get("kind") == "git_commit"

    brief_details = p.read("project.brief", include_details=True)
    oracle_entries = _find_oracle_entries(brief_details, "oracle-v1")
    assert oracle_entries, f"Missing oracle-v1 in brief: {brief_details}"

    enriched = [
        entry
        for entry in oracle_entries
        if "oracle_document_ref" in entry and "oracle_preview" in entry
    ]
    assert enriched, (
        f"Expected oracle_document_ref and oracle_preview in project.brief(include_details=True): {oracle_entries}"
    )
    entry = enriched[0]
    assert entry["oracle_document_ref"] == patch_ref, entry
    assert entry["oracle_document_ref"] != receipt_ref, entry

    preview = entry["oracle_preview"]
    assert isinstance(preview, str) and preview.strip(), entry
    assert "port 1..65535" in preview, preview
    assert '"kind": "git_commit"' not in preview and '"kind":"git_commit"' not in preview, preview
    assert FAKE_ORACLE_SECRET not in preview, "Oracle preview must scrub secret-like tokens"
    assert FAKE_ORACLE_SECRET not in json.dumps(brief_details, ensure_ascii=False)


def test_r22_p2_03_oracle_preview_scrubs_crlf_escaped_and_long_credentials(m7_delivery):
    from controller.intent import _resolve_oracle_preview

    p = m7_delivery
    store = p.h.controller.store
    marker = "SYNTHETIC_LEAK_MARKER_9981"
    payloads = [
        f'{{"password":"{marker}\r\nnext line',
        f'{{"password":"it\'s \\"{marker}',
        f'{{"token":"{marker}' + ("x" * 5200) + '"}',
        f"{{'secret':'a\\'b {marker}\r\n",
    ]
    for content in payloads:
        ref = store.object_put(p.scope, content.encode("utf-8"))
        doc_ref, preview = _resolve_oracle_preview(store, p.scope, {"oracle_content_ref": ref})
        assert doc_ref == ref
        assert preview is not None and marker not in preview, (content[:60], preview)
        assert "[REDACTED]" in preview, (content[:60], preview)


# --- 4. R23 P2-02: Non-Polluting TEST_RUNNER_UNAVAILABLE Hint ---


@pytest.mark.parametrize("mode", ["explicit", "default_sys_executable"])
def test_r23_p2_02_test_runner_unavailable_hint_never_suggests_polluting_coco_venv(
    m7_delivery, tmp_path, monkeypatch, mode
):
    p = m7_delivery
    p.freeze_git_oracle()
    p.produce("t-test", {"tests/test_port.py": PORT_TEST_SUITE})
    p.produce("t-dev", {"src/__init__.py": PORT_IMPL})

    shim = tmp_path / "coco-bundle" / ".venv" / "bin" / "python"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text('#!/bin/sh\necho "No module named pytest" >&2\nexit 1\n', encoding="utf-8")
    shim.chmod(0o700)

    if mode == "explicit":
        verify_kwargs = {"python_executable": str(shim)}
    else:
        monkeypatch.setattr(local_verification.sys, "executable", str(shim))
        verify_kwargs = {"python_executable": None}

    with pytest.raises(DeliveryError) as caught:
        payload = {
            "test_task_id": "t-test",
            "develop_task_id": "t-dev",
            "test_targets": ["tests/test_port.py"],
            "wall_seconds": 30,
        }
        if verify_kwargs["python_executable"] is not None:
            payload["python_executable"] = verify_kwargs["python_executable"]
        p.write("verification.local", **payload)

    assert caught.value.code == "TEST_RUNNER_UNAVAILABLE"
    details = caught.value.details
    assert details["python_executable"] == str(shim)
    action = details["recoverable_action"]
    assert isinstance(action, str) and action.strip()
    assert "pytest" in action, action
    assert "python_executable" in action, action
    assert "venv" in action.lower(), f"Hint must guide creating/using a separate project venv: {action}"
    assert f"{shim} -m pip install pytest" not in action, action
    assert f"{shim} -m pip install" not in action, action
    assert not re.search(
        r"""['"]?""" + re.escape(str(shim)) + r"""['"]?\s+-m\s+pip\b""", action
    ), f"Hint must never advise pip install into the failing/CoCo interpreter: {action}"
    assert not re.search(
        r"coco-bundle[^\n]*pip\s+install", action
    ), f"Hint must never advise polluting CoCo bundle venv: {action}"
    assert p.h.controller.store.find(p.scope, "local_verification") == []
    assert p.get("t-dev")["state"] == "OUTPUT_READY"


# --- 5. R23 P2-05: COCO_HOME/tmp Isolation for verification.local ---


def test_r23_p2_05_local_verification_isolates_temp_dir_under_coco_home_tmp_and_cleans_up(m7_delivery):
    p = m7_delivery
    expected_tmp_root = (p.coco_home / "tmp").resolve()
    p.freeze_git_oracle()

    isolation_suite = (
        "import os\n"
        "from pathlib import Path\n"
        "from src import valid_port\n\n"
        "def test_verification_isolated_under_coco_home_tmp():\n"
        f"    expected_root = Path({str(expected_tmp_root)!r}).resolve()\n"
        "    observed_tmpdir = Path(os.environ['TMPDIR']).resolve()\n"
        "    observed_cwd = Path.cwd().resolve()\n"
        "    assert observed_tmpdir.is_relative_to(expected_root), (\n"
        "        f'TMPDIR={observed_tmpdir} is not under {expected_root}'\n"
        "    )\n"
        "    assert observed_cwd.is_relative_to(expected_root), (\n"
        "        f'cwd={observed_cwd} is not under {expected_root}'\n"
        "    )\n"
        "    assert any(part.startswith('coco-local-verify-') for part in observed_tmpdir.parts), str(observed_tmpdir)\n"
        "    assert any(part.startswith('coco-local-verify-') for part in observed_cwd.parts), str(observed_cwd)\n"
        "    assert valid_port(443) is True\n"
    )
    p.produce("t-test", {"tests/test_port.py": isolation_suite})
    p.produce("t-dev", {"src/__init__.py": PORT_IMPL})

    result = p.verify_local()
    assert result["status"] == "PASSED", (
        f"Expected PASSED with TMPDIR and cwd under {expected_tmp_root}; "
        f"got {result.get('failure_class')}\nSTDOUT:\n{result.get('stdout')}\nSTDERR:\n{result.get('stderr')}"
    )
    assert result["delivery_outcome"] == "completed_local"
    assert expected_tmp_root.is_dir()
    assert stat.S_IMODE(expected_tmp_root.stat().st_mode) == 0o700
    assert list(expected_tmp_root.glob("coco-local-verify-*")) == [], (
        f"Temporary verification directory was not cleaned up: {list(expected_tmp_root.glob('coco-local-verify-*'))}"
    )


# --- 6. R23 Docs: skills/SKILL.md and skills/roles/leader.md ---


def test_r23_docs_skill_and_leader_cover_oracle_completion_second_iteration_and_tmp_isolation():
    skill_text = (SKILLS_DIR / "SKILL.md").read_text(encoding="utf-8")
    leader_text = (SKILLS_DIR / "roles" / "leader.md").read_text(encoding="utf-8")

    # 1) skills/SKILL.md documents task.complete for closing the Oracle task after oracle.register.
    assert "task.complete" in skill_text, "skills/SKILL.md must document task.complete for closing the Oracle task"
    complete_payloads = _extract_command_payload_strings(skill_text, "task.complete")
    assert complete_payloads, "skills/SKILL.md must include a copyable task.complete --payload command"
    assert any("review_ref" in raw and "expected_revision" in raw for raw in complete_payloads), complete_payloads
    oracle_reg_pos = skill_text.find("oracle.register")
    task_complete_pos = skill_text.find("task.complete")
    assert oracle_reg_pos != -1 and task_complete_pos > oracle_reg_pos, (
        "skills/SKILL.md should document task.complete after oracle.register"
    )

    # 2) skills/SKILL.md documents same-project second iteration: change.propose -> decision.submit -> change.apply.
    for cmd in ("change.propose", "decision.submit", "change.apply"):
        assert cmd in skill_text, f"skills/SKILL.md must document {cmd} for same-project second iteration"
        payloads = _extract_command_payload_strings(skill_text, cmd)
        assert payloads, f"skills/SKILL.md must provide a copyable {cmd} --payload example"
    decision_payloads = _extract_command_payload_strings(skill_text, "decision.submit")
    assert any("change_plan" in raw for raw in decision_payloads), (
        f"skills/SKILL.md decision.submit example must show kind='change_plan': {decision_payloads}"
    )
    assert skill_text.find("change.propose") < skill_text.find("decision.submit") < skill_text.find("change.apply")

    # 3) skills/SKILL.md documents COCO_HOME/tmp isolation.
    assert re.search(r"\$?COCO_HOME/tmp\b", skill_text), (
        "skills/SKILL.md must document COCO_HOME/tmp verification temp-directory isolation"
    )

    # 4) skills/roles/leader.md stays aligned on Oracle task completion and second-iteration flow.
    assert "task.complete" in leader_text, "skills/roles/leader.md must mention task.complete for closing the Oracle task"
    for cmd in ("change.propose", "decision.submit", "change.apply"):
        assert cmd in leader_text, f"skills/roles/leader.md must mention {cmd} for same-project follow-up iteration"
