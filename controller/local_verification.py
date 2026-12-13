"""Combine independently adopted Git outputs and record local test evidence."""

import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from errno import ELOOP, ENOTDIR
import fcntl
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from itertools import combinations
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir
from threading import Event
import time
from urllib.parse import quote, unquote
from xml.etree import ElementTree
import zlib

from .command_contracts import SENSITIVE_FIELD_NAMES
from .context import task_profile, unlock_ready_tasks
from .errors import DeliveryError, require
from .observability import request_secrets
from .runner import redact_text
from .schemas import DEFAULT_CLI_WALL_SECONDS
from .stages import run_id
from .storage import canonical, digest
from .workspaces import _COMMIT, _git, _repo, registered_checkout_digest


KIND = "local_verification"
RETRY_MARKERS = ("reopen_completed_local", "retry_escalated_from", "retry_escalated_to")
_NODE_SUFFIXES = {".mjs", ".js", ".cjs"}
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SENSITIVE_ENV_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "API_KEY")
_SERVER_LOG_LIMIT = 16 * 1024
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_TEXT_CHUNKS = {b"tEXt", b"iTXt", b"zTXt"}
_SCREENSHOT_LIMIT = 10 * 1024 * 1024
_SCREENSHOT_DIR = PurePosixPath("artifacts/ui-probe")
_UI_OWNED_DIRECTORIES = {"client", "frontend", "public", "templates", "ui", "views", "web"}
_UI_OWNED_SUFFIXES = {".css", ".html", ".jsx", ".svelte", ".tsx", ".vue"}
_JS_ESCAPE_RE = re.compile(
    r"""\\(?:\r\n|\n|\r|u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(.))""",
    re.DOTALL,
)
_JS_SIMPLE_ESCAPES = {
    "n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0",
    "\\": "\\", "'": "'", '"': '"', "`": "`",
}
_JS_CONTROL_KEYWORDS = frozenset({"if", "while", "for", "with"})
_JS_EXPR_KEYWORDS = frozenset({
    "return", "case", "throw", "yield", "await", "typeof", "void", "delete",
    "in", "instanceof", "of", "else", "do", "new",
})


def _unescape_js_literal(literal):
    body = literal[1:-1]

    def _replace(match):
        if match.group(1) is not None:
            codepoint = int(match.group(1), 16)
            return chr(codepoint) if 0 <= codepoint <= 0x10FFFF else match.group(0)
        if match.group(2) is not None:
            return chr(int(match.group(2), 16))
        if match.group(3) is not None:
            return chr(int(match.group(3), 16))
        ch = match.group(4)
        if ch is None:
            return ""  # line continuation
        return _JS_SIMPLE_ESCAPES.get(ch, ch)

    return _JS_ESCAPE_RE.sub(_replace, body)


def _is_js_ident_start(ch):
    return ch.isalpha() or ch in {"_", "$"}


def _is_js_ident_part(ch):
    return ch.isalnum() or ch in {"_", "$"}


def _scan_js_string(source, start):
    quote = source[start]
    i = start + 1
    n = len(source)
    while i < n:
        ch = source[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        if ch in "\r\n":
            return i
        i += 1
    return n


def _scan_js_regex(source, start):
    i = start + 1
    n = len(source)
    in_class = False
    while i < n:
        ch = source[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            i += 1
            while i < n and source[i].isalpha():
                i += 1
            return i
        elif ch in "\r\n":
            return start + 1
        i += 1
    return n


def _extract_node_cases(source):
    """Tokenize JS/ESM enough to skip comments, strings, templates, and regex literals
    (including after control-flow parens) and extract top-level/nested `test(...)`/`it(...)` names."""
    tokens = []
    n = len(source)
    i = 0
    expr_allowed = True
    prev_ident = None
    prev_token = None
    paren_stack = []
    # Track whether each `{` opens an expression/object literal (True -> `/` after `}` is division)
    # vs a statement/class/function block (False -> `/` after `}` can start a regex literal).
    brace_is_expr_stack = []
    ternary_stack = []
    bracket_depth = 0
    prev_colon_is_expr = False
    # Stack of brace depths for active `${ ... }` template interpolations.
    template_brace_stack = []
    brace_depth = 0
    _OBJ_OPEN_TOKENS = frozenset({
        ("punct", "="), ("punct", "("), ("punct", "["), ("punct", ","),
        ("punct", "?"), ("punct", "!"), ("punct", "&"),
        ("punct", "|"), ("punct", "^"), ("punct", "~"), ("punct", "+"),
        ("punct", "-"), ("punct", "*"), ("punct", "%"), ("punct", "<"),
        ("punct", ">"), ("punct", "=>"), ("punct", "??"),
    })
    _OBJ_OPEN_KEYWORDS = frozenset({"return", "throw", "yield", "await", "case", "of", "in"})

    def _scan_template(start_idx, *, resumed=False):
        nonlocal i, expr_allowed, prev_ident, prev_token
        j = start_idx + 1
        static = not resumed
        while j < n:
            ch = source[j]
            if ch == "\\":
                j += 2
                continue
            if ch == "$" and j + 1 < n and source[j + 1] == "{":
                static = False
                template_brace_stack.append(brace_depth)
                i = j + 2
                expr_allowed = True
                prev_ident = None
                prev_token = ("tmpl_part", source[start_idx:i])
                tokens.append(prev_token)
                return
            if ch == "`":
                literal = source[start_idx:j + 1]
                prev_token = ("static_tmpl" if static else "tmpl_part", literal)
                tokens.append(prev_token)
                i = j + 1
                expr_allowed = False
                prev_ident = None
                return
            j += 1
        i = n

    while i < n:
        ch = source[i]
        if ch in " \t\r\n\f\v":
            i += 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            nl = source.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            end = source.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch in {"'", '"'}:
            end = _scan_js_string(source, i)
            prev_token = ("string", source[i:end])
            tokens.append(prev_token)
            i = end
            expr_allowed = False
            prev_ident = None
            continue
        if ch == "`":
            _scan_template(i)
            continue
        if ch == "/" and expr_allowed:
            i = _scan_js_regex(source, i)
            prev_token = ("regex", "")
            tokens.append(prev_token)
            expr_allowed = False
            prev_ident = None
            continue
        if _is_js_ident_start(ch):
            j = i + 1
            while j < n and _is_js_ident_part(source[j]):
                j += 1
            word = source[i:j]
            is_member = prev_token in {("punct", "."), ("punct", "?.")}
            prev_token = ("ident", word)
            tokens.append(prev_token)
            expr_allowed = (not is_member) and (word in _JS_EXPR_KEYWORDS)
            prev_ident = None if is_member else word
            i = j
            continue
        if ch.isdigit():
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] in "._"):
                j += 1
            prev_token = ("number", source[i:j])
            tokens.append(prev_token)
            expr_allowed = False
            prev_ident = None
            i = j
            continue
        if ch == "=" and i + 1 < n and source[i + 1] == ">":
            prev_token = ("punct", "=>")
            tokens.append(prev_token)
            expr_allowed = True
            prev_ident = None
            i += 2
            continue
        if ch == "(":
            paren_stack.append(prev_ident in _JS_CONTROL_KEYWORDS)
            prev_token = ("punct", "(")
            tokens.append(prev_token)
            expr_allowed = True
            prev_ident = None
            i += 1
            continue
        if ch == ")":
            is_ctrl = paren_stack.pop() if paren_stack else False
            prev_token = ("punct", ")")
            tokens.append(prev_token)
            expr_allowed = is_ctrl
            prev_ident = None
            i += 1
            continue
        if ch == "{":
            is_obj = (
                prev_token in _OBJ_OPEN_TOKENS
                or (prev_token == ("punct", ":") and prev_colon_is_expr)
                or (prev_token is not None and prev_token[0] == "ident" and prev_token[1] in _OBJ_OPEN_KEYWORDS)
            )
            brace_is_expr_stack.append(is_obj)
            brace_depth += 1
            prev_token = ("punct", "{")
            tokens.append(prev_token)
            expr_allowed = True
            prev_ident = None
            prev_colon_is_expr = False
            i += 1
            continue
        if ch == "}":
            if template_brace_stack and brace_depth == template_brace_stack[-1]:
                template_brace_stack.pop()
                # Continue scanning the enclosing template literal from after `}`.
                _scan_template(i, resumed=True)
                continue
            brace_depth = max(0, brace_depth - 1)
            is_obj = brace_is_expr_stack.pop() if brace_is_expr_stack else False
            prev_token = ("punct", "}")
            tokens.append(prev_token)
            expr_allowed = not is_obj
            prev_ident = None
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
            prev_token = ("punct", "[")
            tokens.append(prev_token)
            expr_allowed = True
            prev_ident = None
            i += 1
            continue
        if ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
            prev_token = ("punct", "]")
            tokens.append(prev_token)
            expr_allowed = False
            prev_ident = None
            i += 1
            continue
        if ch == "?" and i + 1 < n and source[i + 1] in {"?", "."}:
            op = source[i:i + 2]
            prev_token = ("punct", op)
            tokens.append(prev_token)
            expr_allowed = op == "??"
            prev_ident = None
            prev_colon_is_expr = False
            i += 2
            continue
        # Operators & other punctuation
        if ch == "?":
            ternary_stack.append((len(brace_is_expr_stack), len(paren_stack), bracket_depth))
            prev_colon_is_expr = False
        elif ch == ":":
            depth = (len(brace_is_expr_stack), len(paren_stack), bracket_depth)
            if ternary_stack and ternary_stack[-1] == depth:
                ternary_stack.pop()
                prev_colon_is_expr = True
            else:
                prev_colon_is_expr = bool(brace_is_expr_stack and brace_is_expr_stack[-1])
        else:
            prev_colon_is_expr = False
        prev_token = ("punct", ch)
        tokens.append(prev_token)
        expr_allowed = ch != "."
        prev_ident = None
        i += 1

    names = []
    tlen = len(tokens)
    k = 0
    while k < tlen:
        kind, val = tokens[k]
        if kind == "ident" and val in {"test", "it"}:
            # Exclude member accesses like `t.test(...)`, `obj?.test(...)`, or `foo.it(...)`.
            if k > 0 and tokens[k - 1] in {("punct", "."), ("punct", "?.")}:
                k += 1
                continue
            pos = k + 1
            if (pos + 1 < tlen and tokens[pos] == ("punct", ".")
                    and tokens[pos + 1][0] == "ident"
                    and tokens[pos + 1][1] in {"skip", "todo", "only"}):
                pos += 2
            if (pos + 2 < tlen and tokens[pos] == ("punct", "(")
                    and tokens[pos + 1][0] in {"string", "static_tmpl"}
                    and tokens[pos + 2] in {("punct", ","), ("punct", ")")}):
                names.append(_unescape_js_literal(tokens[pos + 1][1]))
                k = pos + 3
                continue
        k += 1
    return names


def _find(store, scope, kind, key):
    try:
        return store.get(scope, kind, key)
    except DeliveryError as error:
        if error.code != "NOT_FOUND":
            raise
        return None


def _output(core, scope, task, expected):
    store = core.store
    attempt = _find(store, scope, "attempt", task.get("current_attempt_id"))
    require(attempt and not attempt.get("auxiliary") and attempt["state"] == "SUCCEEDED"
            and attempt.get("terminal_confirmed") is True
            and attempt["task_id"] == task["task_id"] and attempt["task_revision"] == task["task_revision"],
            "DEPENDENCY_UNSATISFIED", "Each task needs a confirmed successful current attempt")
    commits = task.get("verified_git_commits", [])
    require(commits and task.get("output_manifest_ref"), "DEPENDENCY_UNSATISFIED", "Verified Git output is required")
    require(expected is None or expected == commits[-1], "EVIDENCE_STALE", "Expected Git commit changed")
    commit = commits[-1]
    require(_COMMIT.fullmatch(commit), "DEPENDENCY_UNSATISFIED", "Verified Git output needs a full commit ID")
    manifest = json.loads(store.object_get(scope, task["output_manifest_ref"]))
    for item in manifest["outputs"]:
        if item.get("source_kind") == "git_commit" and item["commit"] == commit:
            receipt = json.loads(store.object_get(scope, item["ref"]))
            base = receipt.get("base_commit")
            require(receipt.get("commit") == commit and base and _COMMIT.fullmatch(base),
                    "DEPENDENCY_UNSATISFIED", "Verified output needs a Git receipt with its base commit")
            return attempt, commit, base
    raise DeliveryError("DEPENDENCY_UNSATISFIED", "Verified output is missing its Git receipt")


def _oracle(store, scope, project, test, develops):
    develop = develops[0]
    oracle_id = develop.get("oracle_ref")
    multi = len(develops) > 1
    required = any(task_profile(store, project, dev)["oracle_required_before_delegated_implementation"]
                   for dev in develops)
    require(all(task.get("oracle_ref") == oracle_id for task in develops)
            and test.get("oracle_ref") in {None, oracle_id},
            "ORACLE_NOT_READY", "Test and Develop must share an Oracle")
    if not oracle_id:
        require(not required, "ORACLE_NOT_READY", "Local verification requires a reviewed Oracle")
        return None
    oracle = _find(store, scope, "oracle", oracle_id)
    require(oracle and oracle.get("oracle_content_ref"), "ORACLE_NOT_READY", "Oracle record is missing")
    require(oracle.get("state") not in {"draft", "rejected"}
            and (not multi or oracle.get("state") == "frozen")
            and {task["task_id"] for task in develops} <= set(oracle.get("task_ids", [])),
            "ORACLE_NOT_READY", "Local verification requires an accepted Oracle bound to every Develop task")
    if required:
        review = oracle.get("review") or {}
        decision = _find(store, scope, "decision", review.get("decision_ref"))
        require(oracle.get("effective_specs_digest") == develop["effective_specs_digest"]
                and not oracle.get("blocking_reasons") and review.get("outcome") == "accepted"
                and review.get("reviewer_role") == "leader"
                and decision and decision.get("outcome") == "accepted" and decision.get("reviewer_role") == "leader"
                and decision.get("oracle_id") == oracle_id and review.get("evidence_ref") == decision.get("evidence_ref")
                and review.get("evidence_ref"),
                "ORACLE_NOT_READY", "Local verification requires an accepted Oracle for the effective specs")
        store.object_get(scope, review["evidence_ref"])
    store.object_get(scope, oracle["oracle_content_ref"])
    return oracle


def require_disjoint_owned_paths(workspace, tasks, *, added_ids=None):
    owned = [(task["task_id"], [(workspace / path).resolve() for path in task["owned_paths"]])
             for task in tasks]
    for (left_id, left), (right_id, right) in combinations(owned, 2):
        if added_ids is not None and left_id not in added_ids and right_id not in added_ids:
            continue
        require(not any(a.is_relative_to(b) or b.is_relative_to(a) for a in left for b in right),
                "WRITE_SCOPE_CONFLICT", f"Overlapping write scopes for {left_id} and {right_id}")


def develop_commits(record):
    return record.get("develop_commits") or [record["develop_commit"]]


def latest_passed_verification(verifications):
    # Store.find returns insertion order. Explicit timestamps take precedence when present.
    passed = ((row.get("created_at") or 0, i, row)
              for i, row in enumerate(verifications) if row.get("status") == "PASSED")
    return max(passed, default=(0, 0, None))[2]


def completed_local_output(task):
    return (task.get("state") == "DONE" and task.get("deliver_to") == "local"
            and task.get("completion_tier") == "local" and not task.get("pending_change_id")
            and not task.get("policy_revalidation"))


_REGULAR_BLOB_MODES = {b"100644", b"100755"}
_MAX_MERGE_BLOB_BYTES = 1 * 1024 * 1024
_MAX_SQUASH_HISTORY_COMMITS = 64
_INTEGRATION_CHECK_WALL_SECONDS = 10.0
_PER_GIT_CALL_WALL_SECONDS = 5.0
_MAX_DIFF_TREE_BYTES = 2 * 1024 * 1024
_MAX_DIFF_TREE_ENTRIES = 2048
_MAX_DIFF_STDOUT_BYTES = 2 * 1024 * 1024
_MAX_REV_LIST_BYTES = 256 * 1024
_MAX_UNRESOLVED_PATHS = 32
_MAX_BLOB_DIFFS_PER_CHECK = 128
_MAX_PRE_STATES_PER_COMMIT = 8
_HUNK_HEADER_RE = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _new_integration_budget():
    return {
        "deadline": time.monotonic() + _INTEGRATION_CHECK_WALL_SECONDS,
        "diffs": 0,
    }


def _git_bounded(repo, *arguments, max_stdout_bytes=65536, budget=None):
    now = time.monotonic()
    if budget is not None:
        rem = budget["deadline"] - now
        if rem <= 0:
            return None
        call_deadline = now + min(_PER_GIT_CALL_WALL_SECONDS, rem)
    else:
        call_deadline = now + _PER_GIT_CALL_WALL_SECONDS
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    cmd = ["git", "--no-replace-objects", "-C", str(repo), "-c", f"core.hooksPath={os.devnull}", *arguments]
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
    except OSError:
        return None
    out_chunks = []
    out_len = 0
    overflow_or_timeout = False
    sel = selectors.DefaultSelector()
    try:
        assert proc.stdout is not None and proc.stderr is not None
        for stream, tag in ((proc.stdout, "out"), (proc.stderr, "err")):
            os.set_blocking(stream.fileno(), False)
            sel.register(stream, selectors.EVENT_READ, tag)
        while sel.get_map():
            wait_s = call_deadline - time.monotonic()
            if wait_s <= 0:
                overflow_or_timeout = True
                break
            events = sel.select(timeout=min(wait_s, 0.25))
            if not events:
                if time.monotonic() >= call_deadline:
                    overflow_or_timeout = True
                    break
                continue
            for key, _ in events:
                try:
                    chunk = os.read(key.fd, 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    sel.unregister(key.fileobj)
                    continue
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                if key.data == "out":
                    out_len += len(chunk)
                    if out_len > max_stdout_bytes:
                        overflow_or_timeout = True
                        break
                    out_chunks.append(chunk)
            if overflow_or_timeout:
                break
        if overflow_or_timeout:
            proc.kill()
            proc.wait()
            return None
        try:
            rc = proc.wait(timeout=max(0.05, call_deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return None
    finally:
        sel.close()
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return subprocess.CompletedProcess(cmd, rc, b"".join(out_chunks), b"")


def _diff_tree_entries(repo, left, right, *, budget=None):
    res = _git_bounded(
        repo,
        "diff-tree",
        "-r",
        "-z",
        "--no-commit-id",
        "--no-renames",
        "--no-ext-diff",
        left,
        right,
        max_stdout_bytes=_MAX_DIFF_TREE_BYTES,
        budget=budget,
    )
    if res is None or res.returncode != 0:
        return None
    tokens = res.stdout.split(b"\0")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    if len(tokens) % 2 != 0 or (len(tokens) // 2) > _MAX_DIFF_TREE_ENTRIES:
        return None
    entries = {}
    for idx in range(0, len(tokens), 2):
        parts = tokens[idx].lstrip(b":").split(b" ")
        if len(parts) < 5:
            return None
        entries[tokens[idx + 1]] = (parts[0], parts[1], parts[2], parts[3])
    return entries


def _split_lf_lines(data):
    if not data:
        return []
    parts = data.split(b"\n")
    return [*(part + b"\n" for part in parts[:-1]), *([parts[-1]] if parts[-1] else [])]


def _blob_hunks(repo, src, anc_oid_str, other_oid_str, *, budget=None):
    if budget is not None:
        if time.monotonic() >= budget["deadline"] or budget["diffs"] >= _MAX_BLOB_DIFFS_PER_CHECK:
            return None
        budget["diffs"] += 1
    res = _git_bounded(
        repo,
        "-c",
        "diff.algorithm=myers",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-indent-heuristic",
        "--unified=0",
        anc_oid_str,
        other_oid_str,
        max_stdout_bytes=_MAX_DIFF_STDOUT_BYTES,
        budget=budget,
    )
    if res is None or res.returncode not in (0, 1):
        return None
    raw = []
    lines = _split_lf_lines(res.stdout)
    idx = 0
    while idx < len(lines):
        match = _HUNK_HEADER_RE.match(lines[idx])
        if not match:
            idx += 1
            continue
        old_start = int(match.group(1))
        old_count = int(match.group(2)) if match.group(2) is not None else 1
        new_count = int(match.group(4)) if match.group(4) is not None else 1
        i1 = old_start if old_count == 0 else old_start - 1
        i2 = i1 + old_count
        idx += 1
        repl = []
        rem_old, rem_new = old_count, new_count
        while idx < len(lines) and (rem_old > 0 or rem_new > 0):
            line = lines[idx]
            if line.startswith(b"-") and rem_old > 0:
                rem_old -= 1
                if idx + 1 < len(lines) and lines[idx + 1].startswith(b"\\"):
                    idx += 1
            elif line.startswith(b"+") and rem_new > 0:
                content = line[1:]
                if idx + 1 < len(lines) and lines[idx + 1].startswith(b"\\"):
                    if content.endswith(b"\n"):
                        content = content[:-1]
                    idx += 1
                repl.append(content)
                rem_new -= 1
            else:
                return None
            idx += 1
        if rem_old != 0 or rem_new != 0:
            return None
        if raw and raw[-1][1] == i1:
            raw[-1] = (raw[-1][0], i2, raw[-1][2] + repl)
        else:
            raw.append((i1, i2, repl))
    norm = []
    for i1, i2, repl in raw:
        while i1 < i2 and repl and src[i1] == repl[0]:
            i1 += 1
            repl.pop(0)
        while i1 < i2 and repl and src[i2 - 1] == repl[-1]:
            i2 -= 1
            repl.pop()
        min_i = max(norm[-1][1] + 1 if norm else 0, i1 - 256)
        if i1 == i2 and repl:
            while i1 > min_i and src[i1 - 1] == repl[-1]:
                i1 -= 1
                i2 -= 1
                repl = [repl[-1], *repl[:-1]]
        elif not repl and i1 < i2:
            while i1 > min_i and src[i1 - 1] == src[i2 - 1]:
                i1 -= 1
                i2 -= 1
        norm.append((i1, i2, repl))
    return norm


def _read_raw_blob(repo, oid_bytes, *, budget=None):
    oid_str = oid_bytes.decode("ascii")
    size_res = _git_bounded(repo, "cat-file", "-s", oid_str, max_stdout_bytes=64, budget=budget)
    if size_res is None or size_res.returncode != 0:
        return None
    try:
        blob_size = int(size_res.stdout.strip())
    except ValueError:
        return None
    if blob_size < 0 or blob_size > _MAX_MERGE_BLOB_BYTES:
        return None
    res = _git_bounded(
        repo, "cat-file", "blob", oid_str, max_stdout_bytes=_MAX_MERGE_BLOB_BYTES, budget=budget
    )
    if res is None or res.returncode != 0 or len(res.stdout) > _MAX_MERGE_BLOB_BYTES or b"\x00" in res.stdout:
        return None
    return res.stdout


def _task_hunks_in_base_hunks(task_hunks, base_hunks):
    # Collapsed single-snapshot comparison accepts only exact non-coalesced task
    # hunks `(i1, i2) == (k1, k2)` with identical replacement lines. Any hunk that
    # coalesced with an adjacent base edit is verified via commit-step provenance
    # in `_path_squashed_in_history` so collapsed snapshots never guess provenance.
    b_idx = 0
    n_base = len(base_hunks)
    for i1, i2, trepl in task_hunks:
        while b_idx < n_base and (
            base_hunks[b_idx][1] < i1
            or (base_hunks[b_idx][1] == i1 and (i1 < i2 or base_hunks[b_idx][0] < base_hunks[b_idx][1]))
        ):
            b_idx += 1
        if b_idx >= n_base:
            return False
        k1, k2, b_repl = base_hunks[b_idx]
        if (i1, i2) != (k1, k2) or trepl != b_repl:
            return False
        b_idx += 1
    return True


def _same_file_hunks_in_base(repo, anc_entry, base_vs_sha_entry, *, budget=None):
    anc_mode, sha_mode, anc_oid, sha_oid = anc_entry
    base_mode, _, base_oid, _ = base_vs_sha_entry
    if sha_mode not in _REGULAR_BLOB_MODES or base_mode != sha_mode:
        return None
    sha_blob = _read_raw_blob(repo, sha_oid, budget=budget)
    base_blob = _read_raw_blob(repo, base_oid, budget=budget)
    if sha_blob is None or base_blob is None:
        return None
    if anc_mode == b"000000":
        return False
    if anc_mode not in _REGULAR_BLOB_MODES:
        return None
    anc_blob = _read_raw_blob(repo, anc_oid, budget=budget)
    if anc_blob is None:
        return None
    anc_lines = _split_lf_lines(anc_blob)
    anc_oid_str = anc_oid.decode("ascii")
    task_hunks = _blob_hunks(repo, anc_lines, anc_oid_str, sha_oid.decode("ascii"), budget=budget)
    base_hunks = _blob_hunks(repo, anc_lines, anc_oid_str, base_oid.decode("ascii"), budget=budget)
    if not task_hunks or base_hunks is None:
        return None
    return _task_hunks_in_base_hunks(task_hunks, base_hunks)


def _history_commits_between(repo, start_commit, base, *, budget=None):
    res = _git_bounded(
        repo,
        "rev-list",
        "--topo-order",
        "--ancestry-path",
        "--parents",
        "--reverse",
        f"--max-count={_MAX_SQUASH_HISTORY_COMMITS + 1}",
        f"{start_commit}..{base}",
        max_stdout_bytes=_MAX_REV_LIST_BYTES,
        budget=budget,
    )
    if res is None or res.returncode != 0:
        return None
    raw_lines = [line.strip() for line in res.stdout.decode("ascii", errors="replace").splitlines() if line.strip()]
    if not raw_lines or len(raw_lines) > _MAX_SQUASH_HISTORY_COMMITS:
        return None
    commits = []
    anc_or_self = {start_commit: {start_commit}}
    for line in raw_lines:
        parts = line.lower().split()
        if not parts or not all(_COMMIT.fullmatch(part) for part in parts):
            return None
        commit_sha, parents = parts[0], parts[1:]
        strict_ancs = set()
        for p in parents:
            if p in anc_or_self:
                strict_ancs |= anc_or_self[p]
        commits.append((commit_sha, parents, strict_ancs))
        anc_or_self[commit_sha] = strict_ancs | {commit_sha}
    return commits


def _entry_at_commit(repo, anc_commit, anc_mode, anc_oid, commit_sha, path, tree_cache, *, budget=None):
    if commit_sha == anc_commit:
        return anc_mode, anc_oid
    if commit_sha not in tree_cache:
        tree_cache[commit_sha] = _diff_tree_entries(repo, anc_commit, commit_sha, budget=budget)
    entries = tree_cache[commit_sha]
    if entries is None:
        return None, None
    if path not in entries:
        return anc_mode, anc_oid
    _, c_mode, _, c_oid = entries[path]
    return c_mode, c_oid


def _apply_hunks(lines, hunks):
    out = []
    pos = 0
    for i1, i2, repl in hunks:
        if i1 < pos or i2 < i1 or i2 > len(lines):
            return None
        out.extend(lines[pos:i1])
        out.extend(repl)
        pos = i2
    out.extend(lines[pos:])
    return out


def _exact_hunk_positions(actual_hunks, expected_hunks):
    if actual_hunks is None:
        return None
    a_idx = 0
    n_act = len(actual_hunks)
    cum_delta = 0
    positions = []
    for e1, e2, e_repl, net_del in expected_hunks:
        while a_idx < n_act:
            k1, k2, r = actual_hunks[a_idx]
            if k2 < e1 or (k2 == e1 and not (k1 == e1 and k2 == e2)):
                cum_delta += len(r) - (k2 - k1)
                a_idx += 1
            else:
                break
        if a_idx >= n_act:
            return None
        k1, k2, r = actual_hunks[a_idx]
        if (k1, k2) != (e1, e2) or r != e_repl:
            return None
        s1 = e1 + cum_delta
        s2 = s1 + len(e_repl)
        positions.append((s1, s2, e_repl, net_del))
        cum_delta += len(r) - (k2 - k1)
        a_idx += 1
    return positions


def _shift_disjoint_task_hunks(anc_lines, p_lines, pre_hunks, task_hunks_with_del):
    if pre_hunks is None:
        return None
    p_idx = 0
    n_pre = len(pre_hunks)
    cum_delta = 0
    shifted = []
    for t1, t2, t_repl, net_del in task_hunks_with_del:
        while p_idx < n_pre:
            p1, p2, p_repl = pre_hunks[p_idx]
            if p2 < t1 or (p2 == t1 and not (p1 == p2 and t1 == t2)):
                cum_delta += len(p_repl) - (p2 - p1)
                p_idx += 1
            else:
                break
        if p_idx < n_pre:
            p1, p2, _ = pre_hunks[p_idx]
            if not (p1 > t2 or (p1 == t2 and not (p1 == p2 and t1 == t2))):
                return None
        pt1 = t1 + cum_delta
        pt2 = t2 + cum_delta
        if pt1 < 0 or pt2 < pt1 or pt2 > len(p_lines) or p_lines[pt1:pt2] != anc_lines[t1:t2]:
            return None
        shifted.append((pt1, pt2, t_repl, net_del))
    return shifted


def _step_preserves_and_shifts_task_hunks(p_lines, c_lines, step_hunks, active_hunks, *, budget=None):
    if step_hunks is None:
        return None
    n_step = len(step_hunks)
    for idx in range(1, n_step):
        if step_hunks[idx][0] < step_hunks[idx - 1][1]:
            return None
    updated = []
    j = 0
    running_delta = 0
    prev_s1 = 0
    cnt_cache = {}

    def _counters_for(k_idx):
        if k_idx not in cnt_cache:
            ku1, ku2, ku_repl = step_hunks[k_idx]
            cnt_cache[k_idx] = (Counter(p_lines[ku1:ku2]), Counter(ku_repl))
        return cnt_cache[k_idx]

    for a_idx, (s1, s2, t_repl, net_del) in enumerate(active_hunks):
        if budget is not None and (a_idx & 63) == 0 and time.monotonic() >= budget["deadline"]:
            return None
        if s1 < prev_s1 or s2 < s1 or p_lines[s1:s2] != t_repl:
            return None
        prev_s1 = s1
        while j < n_step and step_hunks[j][1] < s1:
            ju1, ju2, ju_repl = step_hunks[j]
            running_delta += len(ju_repl) - (ju2 - ju1)
            j += 1
        delta_before = running_delta
        spanning_new_s1 = None
        k = j
        while k < n_step and step_hunks[k][0] <= s2:
            u1, u2, u_repl = step_hunks[k]
            if s1 < s2:
                if u1 < u2:
                    if not (u2 <= s1 or u1 >= s2):
                        return None
                elif s1 < u1 < s2:
                    return None
                if net_del and (u2 == s1 or u1 == s2):
                    orig_cnt, new_cnt = _counters_for(k)
                    if any(new_cnt[line] > orig_cnt[line] for line in net_del):
                        return None
                if u2 <= s1:
                    delta_before += len(u_repl) - (u2 - u1)
            else:
                if u1 == u2 == s1:
                    return None
                if u1 <= s1 <= u2 and net_del:
                    orig_cnt, new_cnt = _counters_for(k)
                    if any(new_cnt[line] > orig_cnt[line] for line in net_del):
                        return None
                if u2 <= s1:
                    delta_before += len(u_repl) - (u2 - u1)
                elif u1 < s1 < u2 and spanning_new_s1 is None:
                    spanning_new_s1 = u1 + delta_before
            k += 1
        if s1 < s2:
            ns1 = s1 + delta_before
            ns2 = s2 + delta_before
            if ns1 < 0 or ns2 > len(c_lines) or c_lines[ns1:ns2] != t_repl:
                return None
            updated.append((ns1, ns2, t_repl, net_del))
        else:
            ns1 = spanning_new_s1 if spanning_new_s1 is not None else (s1 + delta_before)
            ns1 = min(max(ns1, 0), len(c_lines))
            updated.append((ns1, ns1, t_repl, net_del))
    if budget is not None and time.monotonic() >= budget["deadline"]:
        return None
    return updated


def _path_squashed_in_history(
    repo,
    anc_commit,
    base,
    path,
    anc_entry,
    base_vs_sha_entry,
    commits,
    tree_cache,
    *,
    initial_integrated_commit=None,
    budget=None,
):
    anc_mode, sha_mode, anc_oid, sha_oid = anc_entry
    base_mode, _, base_oid, _ = base_vs_sha_entry
    if sha_mode not in _REGULAR_BLOB_MODES or base_mode != sha_mode:
        return False
    sha_blob = _read_raw_blob(repo, sha_oid, budget=budget)
    base_blob = _read_raw_blob(repo, base_oid, budget=budget)
    if sha_blob is None or base_blob is None:
        return False
    lines_cache = {
        sha_oid: _split_lf_lines(sha_blob),
        base_oid: _split_lf_lines(base_blob),
    }

    def _lines_for(oid):
        if oid not in lines_cache:
            blob = _read_raw_blob(repo, oid, budget=budget)
            lines_cache[oid] = _split_lf_lines(blob) if blob is not None else None
        return lines_cache[oid]

    if anc_mode == b"000000":
        anc_lines = None
        task_hunks_with_del = None
        sha_lines = lines_cache[sha_oid]
        direct_sha_positions = [(0, len(sha_lines), sha_lines, set())]
    elif anc_mode in _REGULAR_BLOB_MODES:
        anc_blob = _read_raw_blob(repo, anc_oid, budget=budget)
        if anc_blob is None:
            return False
        anc_lines = _split_lf_lines(anc_blob)
        lines_cache[anc_oid] = anc_lines
        task_hunks = _blob_hunks(repo, anc_lines, anc_oid.decode("ascii"), sha_oid.decode("ascii"), budget=budget)
        if not task_hunks:
            return False
        task_hunks_with_del = [
            (t1, t2, t_repl, set((Counter(anc_lines[t1:t2]) - Counter(t_repl)).keys()))
            for t1, t2, t_repl in task_hunks
        ]
        direct_sha_positions = []
        cum = 0
        for t1, t2, t_repl, net_del in task_hunks_with_del:
            s1 = t1 + cum
            direct_sha_positions.append((s1, s1 + len(t_repl), t_repl, net_del))
            cum += len(t_repl) - (t2 - t1)
    else:
        return False

    diff_cache = {}

    def _cached_hunks(src_oid, dst_oid, src_lines):
        key = (src_oid, dst_oid)
        if key not in diff_cache:
            diff_cache[key] = _blob_hunks(
                repo, src_lines, src_oid.decode("ascii"), dst_oid.decode("ascii"), budget=budget
            )
        return diff_cache[key]

    disjoint_shifted_by_oid = {}

    def _disjoint_shifted_for(p_oid):
        if p_oid not in disjoint_shifted_by_oid:
            p_lines = _lines_for(p_oid)
            if p_lines is None:
                disjoint_shifted_by_oid[p_oid] = None
            else:
                pre_hunks = _cached_hunks(anc_oid, p_oid, anc_lines)
                disjoint_shifted_by_oid[p_oid] = _shift_disjoint_task_hunks(
                    anc_lines, p_lines, pre_hunks, task_hunks_with_del
                )
        return disjoint_shifted_by_oid[p_oid]

    state_by_commit = {}
    if initial_integrated_commit is not None:
        state_by_commit[initial_integrated_commit] = direct_sha_positions

    topo_shas = [c_sha for c_sha, _, _ in commits]
    for idx, (commit_sha, parents, strict_ancs) in enumerate(commits):
        if budget is not None and time.monotonic() >= budget["deadline"]:
            return False
        s_mode, s_oid = _entry_at_commit(
            repo, anc_commit, anc_mode, anc_oid, commit_sha, path, tree_cache, budget=budget
        )
        if s_mode != sha_mode or s_oid is None:
            continue
        s_lines = anc_lines if (anc_lines is not None and s_oid == anc_oid) else _lines_for(s_oid)
        if s_lines is None:
            continue
        established = None
        if s_oid == sha_oid:
            established = direct_sha_positions
        elif anc_lines is not None and s_oid != anc_oid:
            ms_hunks = _cached_hunks(anc_oid, s_oid, anc_lines)
            established = _exact_hunk_positions(ms_hunks, task_hunks_with_del)
            if established is None:
                tried_p_oids = set()
                for anc_sha in reversed(topo_shas[:idx]):
                    if anc_sha not in strict_ancs or len(tried_p_oids) >= _MAX_PRE_STATES_PER_COMMIT:
                        if len(tried_p_oids) >= _MAX_PRE_STATES_PER_COMMIT:
                            break
                        continue
                    p_mode, p_oid = _entry_at_commit(
                        repo, anc_commit, anc_mode, anc_oid, anc_sha, path, tree_cache, budget=budget
                    )
                    if (
                        p_mode != anc_mode
                        or p_oid is None
                        or p_oid in (anc_oid, s_oid)
                        or p_oid in tried_p_oids
                    ):
                        continue
                    tried_p_oids.add(p_oid)
                    shifted = _disjoint_shifted_for(p_oid)
                    if shifted is None:
                        continue
                    p_lines = _lines_for(p_oid)
                    applied = _apply_hunks(p_lines, [(pt1, pt2, tr) for pt1, pt2, tr, _ in shifted])
                    if applied == s_lines:
                        pos_list = []
                        delta = 0
                        for pt1, pt2, tr, net_del in shifted:
                            ps1 = pt1 + delta
                            pos_list.append((ps1, ps1 + len(tr), tr, net_del))
                            delta += len(tr) - (pt2 - pt1)
                        established = pos_list
                        break
                    ps_hunks = _cached_hunks(p_oid, s_oid, p_lines)
                    established = _exact_hunk_positions(ps_hunks, shifted)
                    if established is not None:
                        break
        if established is not None:
            state_by_commit[commit_sha] = established
            continue
        for parent_sha in parents:
            parent_state = state_by_commit.get(parent_sha)
            if parent_state is None:
                continue
            p_mode, p_oid = _entry_at_commit(
                repo, anc_commit, anc_mode, anc_oid, parent_sha, path, tree_cache, budget=budget
            )
            if p_mode != sha_mode or p_oid is None:
                continue
            if p_oid == s_oid:
                state_by_commit[commit_sha] = parent_state
                break
            p_lines = _lines_for(p_oid)
            if p_lines is None:
                continue
            step_hunks = _cached_hunks(p_oid, s_oid, p_lines)
            propagated = _step_preserves_and_shifts_task_hunks(
                p_lines, s_lines, step_hunks, parent_state, budget=budget
            )
            if propagated is not None:
                state_by_commit[commit_sha] = propagated
                break
    if budget is not None and time.monotonic() >= budget["deadline"]:
        return False
    return state_by_commit.get(base) is not None


def _verify_output_entries_in_base(
    repo, anc_commit, history_start, sha, base, *, initial_integrated_commit=None, budget=None
):
    rem_entries = _diff_tree_entries(repo, anc_commit, sha, budget=budget)
    if not rem_entries:
        return False
    base_diff = _diff_tree_entries(repo, base, sha, budget=budget)
    if base_diff is None:
        return False
    unresolved = []
    for path, anc_entry in rem_entries.items():
        if budget is not None and time.monotonic() >= budget["deadline"]:
            return False
        if path in base_diff:
            same_file_ok = _same_file_hunks_in_base(repo, anc_entry, base_diff[path], budget=budget)
            if same_file_ok is None:
                return False
            if not same_file_ok:
                if len(unresolved) >= _MAX_UNRESOLVED_PATHS:
                    return False
                unresolved.append((path, anc_entry, base_diff[path]))
    if not unresolved:
        return True
    commits = _history_commits_between(repo, history_start, base, budget=budget)
    if not commits:
        return False
    tree_cache = {}
    for path, anc_entry, base_entry in unresolved:
        if not _path_squashed_in_history(
            repo,
            anc_commit,
            base,
            path,
            anc_entry,
            base_entry,
            commits,
            tree_cache,
            initial_integrated_commit=initial_integrated_commit,
            budget=budget,
        ):
            return False
    return True


def _aggregate_patch_in_base(repo, sha, base, *, task_base, budget=None):
    mb_res = _git_bounded(repo, "merge-base", base, sha, max_stdout_bytes=256, budget=budget)
    if mb_res is None or mb_res.returncode != 0:
        return False
    mb = mb_res.stdout.strip().decode("ascii", errors="replace").lower()
    if not _COMMIT.fullmatch(mb) or mb == sha:
        return False
    tb_anc = _git_bounded(repo, "merge-base", "--is-ancestor", task_base, mb, max_stdout_bytes=64, budget=budget)
    mb_anc = _git_bounded(repo, "merge-base", "--is-ancestor", mb, base, max_stdout_bytes=64, budget=budget)
    if tb_anc is None or tb_anc.returncode != 0 or mb_anc is None or mb_anc.returncode != 0:
        return False
    return _verify_output_entries_in_base(repo, task_base, task_base, sha, base, budget=budget)


def resolve_task_output_base(task, *, store=None, scope=None):
    if not isinstance(task, dict):
        return None
    direct = task.get("worktree_base_commit")
    manifest_ref = task.get("output_manifest_ref") or task.get("verified_output_ref")
    receipt_base = None
    if store is not None and scope and isinstance(manifest_ref, str) and manifest_ref:
        commits = task.get("verified_git_commits")
        if not isinstance(commits, list) or not commits:
            return None
        normalized_commits = []
        for raw in commits:
            if not isinstance(raw, str) or not _COMMIT.fullmatch(raw.lower()):
                return None
            normalized_commits.append(raw.lower())
        try:
            manifest = json.loads(store.object_get(scope, manifest_ref))
        except (DeliveryError, ValueError, TypeError):
            return None
        outputs = manifest.get("outputs") if isinstance(manifest, dict) else None
        if not isinstance(outputs, list):
            return None
        bases = []
        expected_task_id = task.get("task_id")
        for target_sha in normalized_commits:
            matched = None
            for item in outputs:
                if (
                    isinstance(item, dict)
                    and item.get("source_kind") == "git_commit"
                    and isinstance(item.get("commit"), str)
                    and item["commit"].lower() == target_sha
                    and isinstance(item.get("ref"), str)
                    and item["ref"]
                ):
                    try:
                        receipt = json.loads(store.object_get(scope, item["ref"]))
                    except (DeliveryError, ValueError, TypeError):
                        return None
                    if not isinstance(receipt, dict):
                        return None
                    if (
                        receipt.get("kind") not in (None, "git_commit")
                        or (
                            receipt.get("task_id") is not None
                            and expected_task_id is not None
                            and receipt.get("task_id") != expected_task_id
                        )
                    ):
                        return None
                    rc_base = receipt.get("base_commit")
                    rc_commit = receipt.get("commit")
                    if (
                        isinstance(rc_commit, str)
                        and rc_commit.lower() == target_sha
                        and isinstance(rc_base, str)
                        and _COMMIT.fullmatch(rc_base.lower())
                    ):
                        matched = rc_base.lower()
                        break
            if matched is None:
                return None
            bases.append(matched)
        if len(set(bases)) != 1:
            return None
        receipt_base = bases[0]
    if direct is not None:
        if not isinstance(direct, str) or not _COMMIT.fullmatch(direct.lower()):
            return direct
        if receipt_base is not None and direct.lower() != receipt_base:
            return None
        return direct.lower()
    return receipt_base


def _commits_integrated_into_base(repo, commits, base, *, task_base=None):
    if (
        not commits
        or not isinstance(base, str)
        or not _COMMIT.fullmatch(base.lower())
        or not isinstance(task_base, str)
        or not _COMMIT.fullmatch(task_base.lower())
    ):
        return False
    base = base.lower()
    task_base = task_base.lower()
    budget = _new_integration_budget()
    for sha in commits:
        if not isinstance(sha, str) or not _COMMIT.fullmatch(sha.lower()):
            return False
        sha = sha.lower()
        if time.monotonic() >= budget["deadline"] or sha == task_base:
            return False
        tb_sha = _git_bounded(
            repo, "merge-base", "--is-ancestor", task_base, sha, max_stdout_bytes=64, budget=budget
        )
        if tb_sha is None or tb_sha.returncode != 0 or not _diff_tree_entries(repo, task_base, sha, budget=budget):
            return False
        sha_base = _git_bounded(
            repo, "merge-base", "--is-ancestor", sha, base, max_stdout_bytes=64, budget=budget
        )
        if sha_base is not None and sha_base.returncode == 0:
            if sha == base or _verify_output_entries_in_base(
                repo, task_base, sha, sha, base, initial_integrated_commit=sha, budget=budget
            ):
                continue
            return False
        if _aggregate_patch_in_base(repo, sha, base, task_base=task_base, budget=budget):
            if time.monotonic() >= budget["deadline"]:
                return False
            continue
        return False
    return time.monotonic() < budget["deadline"]


def develop_output_in_base(task, workspace, base, *, store=None, scope=None):
    commits = task.get("verified_git_commits")
    if not completed_local_output(task) or not commits or not base:
        return False
    repo = Path(workspace) if workspace else None
    if repo is None or not repo.is_dir():
        return False
    return _commits_integrated_into_base(
        repo,
        commits,
        base,
        task_base=resolve_task_output_base(task, store=store, scope=scope),
    )


def verification_covers_active_tasks(verification, project, active_tasks, *, store=None):
    if not verification or verification.get("status") != "PASSED":
        return False, "A passed local verification is required"
    if (verification.get("baseline_ref") != project.get("baseline_ref")
            or verification.get("effective_specs_digest") != project.get("effective_specs_digest")):
        return False, "Local verification does not match the current project baseline and specs"
    verif_dev_ids = verification.get("develop_task_ids") or [verification.get("develop_task_id")]
    verif_dev_commits = develop_commits(verification)
    if (not verif_dev_ids or len(verif_dev_ids) != len(verif_dev_commits)
            or not all(isinstance(tid, str) and tid for tid in verif_dev_ids)
            or not all(isinstance(sha, str) and sha for sha in verif_dev_commits)):
        return False, "Local verification has malformed Develop commit bindings"
    dev_commit_map = {tid: sha.lower() for tid, sha in zip(verif_dev_ids, verif_dev_commits)}
    if len(dev_commit_map) != len(verif_dev_ids):
        return False, "Local verification contains duplicate Develop task IDs"
    verif_test_id = verification.get("test_task_id")
    verif_test_commit = str(verification.get("test_commit") or "").lower()
    active_devs = [t for t in active_tasks if (t.get("role"), t.get("kind")) == ("develop", "change")]
    active_tests = [t for t in active_tasks if (t.get("role"), t.get("kind")) == ("test", "verification")]
    active_dev_ids = {t["task_id"] for t in active_devs}
    active_test_ids = {t["task_id"] for t in active_tests}
    if not active_dev_ids or dev_commit_map.keys() - active_dev_ids:
        return False, "Local verification must cover the exact set of active Develop tasks"
    if active_test_ids != {verif_test_id} or not verif_test_commit:
        return False, "Local verification must cover the exact active verification Test task"
    scope = project.get("project_id") if isinstance(project, dict) else None
    for task in active_devs:
        task_id = task["task_id"]
        if task_id not in dev_commit_map:
            if develop_output_in_base(
                task,
                project.get("workspace"),
                verification.get("base_commit"),
                store=store,
                scope=scope,
            ):
                continue
            return False, "Local verification must cover the exact set of active Develop tasks"
        commits = [c.lower() for c in (task.get("verified_git_commits") or []) if isinstance(c, str)]
        if not commits or commits[-1] != dev_commit_map[task_id]:
            return False, f"Local verification does not cover the current verified commit of {task_id}"
    for task in active_tests:
        commits = [c.lower() for c in (task.get("verified_git_commits") or []) if isinstance(c, str)]
        if not commits or commits[-1] != verif_test_commit:
            return False, f"Local verification does not cover the current verified commit of {task['task_id']}"
    return True, ""


def _ui_probe_server_settings(server):
    root = "/ui_probe/server"
    defaults = {"ready_path": "/", "path": "/", "startup_timeout_seconds": 15,
                "port_env": "PORT", "host_env": "HOST", "env": {}}
    if not isinstance(server, dict):
        raise DeliveryError("INPUT_INVALID", "ui_probe.server must be an object", details={"field_path": root})
    if unknown := sorted(server.keys() - (defaults.keys() | {"argv"})):
        paths = [root + "/" + key.replace("~", "~0").replace("/", "~1") for key in unknown]
        raise DeliveryError("INPUT_INVALID", "Remove unsupported ui_probe.server fields",
                            details={"field_path": paths[0], "unknown_fields": paths})
    settings = defaults | server
    argv = settings.get("argv")
    if (not isinstance(argv, list) or not argv
            or not all(isinstance(arg, str) and arg and "\0" not in arg for arg in argv)
            or not argv[0].strip()):
        raise DeliveryError("INPUT_INVALID", "ui_probe.server.argv must contain non-empty strings and an executable",
                            details={"field_path": root + "/argv"})
    for field in ("ready_path", "path"):
        value = settings[field]
        if (not isinstance(value, str) or not value.startswith("/")
                or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in value)
                or ".." in unquote(re.split(r"[?#]", value, maxsplit=1)[0]).split("/")):
            raise DeliveryError("INPUT_INVALID", f"ui_probe.server.{field} must be an absolute URL path without traversal",
                                details={"field_path": f"{root}/{field}"})
    timeout = settings["startup_timeout_seconds"]
    if type(timeout) not in (int, float) or not 1 <= timeout <= 60:
        raise DeliveryError("INPUT_INVALID", "ui_probe.server.startup_timeout_seconds must be within 1..60",
                            details={"field_path": root + "/startup_timeout_seconds"})
    reserved_env = {"HOME", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX"}
    for field in ("port_env", "host_env"):
        name = settings[field]
        if (not isinstance(name, str) or not _ENV_NAME.fullmatch(name)
                or name in reserved_env
                or any(marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS)):
            raise DeliveryError("INPUT_INVALID", f"ui_probe.server.{field} must be a non-reserved, non-sensitive environment variable name",
                                details={"field_path": f"{root}/{field}"})
    if settings["port_env"] == settings["host_env"]:
        raise DeliveryError("INPUT_INVALID", "ui_probe.server.port_env and host_env must be distinct",
                            details={"field_path": root + "/port_env"})
    env = settings["env"]
    if not isinstance(env, dict):
        raise DeliveryError("INPUT_INVALID", "ui_probe.server.env must be an object", details={"field_path": root + "/env"})
    for name, value in env.items():
        if (not isinstance(name, str) or not _ENV_NAME.fullmatch(name)
                or any(marker in name.upper() for marker in _SENSITIVE_ENV_MARKERS)
                or not isinstance(value, str) or "\0" in value):
            raise DeliveryError("INPUT_INVALID", "ui_probe.server.env requires non-sensitive names and string values without NUL",
                                details={"field_path": root + "/env"})
    return settings


def _ui_probe_view_settings(views, *, html_mode):
    from .ui_probe import _ProbeError, _parse_click_text, _parse_hash

    root = "/ui_probe/views"
    if not isinstance(views, list) or not 1 <= len(views) <= 8:
        raise DeliveryError("INPUT_INVALID", "ui_probe.views must be a list of 1..8 views", details={"field_path": root})
    seen_lower = set()
    settings = []
    for index, view in enumerate(views):
        pointer = f"{root}/{index}"
        if not isinstance(view, dict):
            raise DeliveryError("INPUT_INVALID", "UI probe view must be an object", details={"field_path": pointer})
        if unknown := sorted(view.keys() - {"name", "path", "hash", "click_text", "wait_ms"}):
            paths = [pointer + "/" + key.replace("~", "~0").replace("/", "~1") for key in unknown]
            raise DeliveryError("INPUT_INVALID", "Remove unsupported UI probe view fields",
                                details={"field_path": paths[0], "unknown_fields": paths})
        name = view.get("name")
        if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,32}", name)
                or name.lower() in seen_lower):
            raise DeliveryError("INPUT_INVALID",
                                "UI probe view name must be a case-insensitively unique 1..32 character identifier",
                                details={"field_path": pointer + "/name"})
        seen_lower.add(name.lower())
        if "path" in view:
            path = view["path"]
            decoded = unquote(path) if isinstance(path, str) else ""
            if (html_mode or not isinstance(path, str) or not path.startswith("/")
                    or ".." in decoded or "\\" in decoded
                    or any(ch.isspace() or ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in decoded)):
                raise DeliveryError("INPUT_INVALID", "UI probe view path must be an absolute server path without traversal",
                                    details={"field_path": pointer + "/path"})
        if "wait_ms" in view and (type(view["wait_ms"]) is not int or not 0 <= view["wait_ms"] <= 15000):
            raise DeliveryError("INPUT_INVALID", "UI probe view wait_ms must be an integer within 0..15000",
                                details={"field_path": pointer + "/wait_ms"})
        normalized = dict(view)
        for field, parse in (("hash", _parse_hash), ("click_text", _parse_click_text)):
            if field in view:
                try:
                    normalized[field] = parse(view[field])
                except _ProbeError as error:
                    raise DeliveryError("INPUT_INVALID", str(error), details={"field_path": f"{pointer}/{field}"}) from error
        settings.append(normalized)
    return settings


def _ui_probe_settings(probe):
    from .ui_probe import _ProbeError, _parse_viewports

    defaults = {"inline_assets": True, "viewports": ["1440x900", "390x844"], "audit": True,
                "strict_ergonomics": False, "eval_js": None, "wait_ms": None}
    if not isinstance(probe, dict):
        raise DeliveryError("INPUT_INVALID", "ui_probe must be an object", details={"field_path": "/ui_probe"})
    if unknown := sorted(probe.keys() - (defaults.keys() | {"html", "server", "views"})):
        paths = ["/ui_probe/" + key.replace("~", "~0").replace("/", "~1") for key in unknown]
        raise DeliveryError("INPUT_INVALID", "Remove unsupported ui_probe fields",
                            details={"field_path": paths[0], "unknown_fields": paths})
    if ("html" in probe) == ("server" in probe):
        raise DeliveryError("INPUT_INVALID", "Specify exactly one of ui_probe.html and ui_probe.server",
                            details={"field_path": "/ui_probe"})
    settings = {**defaults, **probe}
    if "server" in probe:
        settings["server"] = _ui_probe_server_settings(probe["server"])
    else:
        html = probe["html"]
        clean = isinstance(html, str) and html.strip() and "\\" not in html and "\0" not in html
        path = PurePosixPath(html) if clean else None
        if (path is None or path.is_absolute() or PureWindowsPath(html).drive or not path.parts
                or ".." in path.parts or path.as_posix() != html):
            raise DeliveryError("INPUT_INVALID", "ui_probe.html must be a clean repository-relative POSIX path",
                                details={"field_path": "/ui_probe/html"})
    for option in ("inline_assets", "audit", "strict_ergonomics"):
        if type(settings[option]) is not bool:
            raise DeliveryError("INPUT_INVALID", f"ui_probe.{option} must be a boolean",
                                details={"field_path": f"/ui_probe/{option}"})
    if settings["eval_js"] is not None and not isinstance(settings["eval_js"], str):
        raise DeliveryError("INPUT_INVALID", "ui_probe.eval_js must be a string or null",
                            details={"field_path": "/ui_probe/eval_js"})
    wait_ms = settings["wait_ms"]
    if wait_ms is not None and (type(wait_ms) is not int or not 0 <= wait_ms <= 15000):
        raise DeliveryError("INPUT_INVALID", "ui_probe.wait_ms must be an integer within 0..15000",
                            details={"field_path": "/ui_probe/wait_ms"})
    viewports = settings["viewports"]
    viewport_error = DeliveryError("INPUT_INVALID", "ui_probe.viewports must contain 1..16 WxH sizes within 1..8192",
                                   details={"field_path": "/ui_probe/viewports"})
    if not isinstance(viewports, list) or not all(isinstance(v, str) and "," not in v for v in viewports):
        raise viewport_error
    try:
        dimensions = _parse_viewports(",".join(viewports))
    except (ValueError, _ProbeError) as error:
        raise viewport_error from error
    settings["viewports"] = [f"{width}x{height}" for width, height in dimensions]
    if "views" in probe:
        settings["views"] = _ui_probe_view_settings(probe["views"], html_mode="html" in probe)
    return settings


def _settings(payload):
    if "required_cases" in payload and payload["required_cases"] is not None:
        require(isinstance(payload["required_cases"], list) and len(payload["required_cases"]) > 0,
                "INPUT_INVALID", "required_cases must be a non-empty list when supplied")
    for field in ("required_cases", "test_targets"):
        values = payload.get(field)
        if values is not None:
            require(all(isinstance(value, str) and value.strip() and "\0" not in value for value in values),
                    "INPUT_INVALID", f"{field} must contain nonempty strings")
    targets = payload.get("test_targets", [])
    for target in targets:
        path = PurePosixPath(target.split("::", 1)[0])
        require(not target.startswith("-") and not path.is_absolute() and ".." not in path.parts,
                "INPUT_INVALID", "Test targets must be repository-relative paths")
    wall = payload.get("wall_seconds", DEFAULT_CLI_WALL_SECONDS)
    require(0 < wall <= 86400, "INPUT_INVALID", "wall_seconds must be finite, positive and at most 86400")
    runner = payload.get("test_runner", "auto")
    if runner not in ("auto", "pytest", "node_test"):
        raise DeliveryError("INPUT_INVALID", "test_runner must be auto, pytest or node_test",
                            details={"field_path": "/test_runner"})
    settings = {"required_cases": payload.get("required_cases"), "test_targets": targets,
                "wall_seconds": wall, "test_runner": runner}
    for field in ("python_executable", "node_executable"):
        value = payload.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise DeliveryError("INPUT_INVALID", f"{field} must be a non-empty path without NUL characters",
                                details={"field_path": f"/{field}"})
        settings[field] = value
    if "python_executable" in settings and "node_executable" in settings:
        raise DeliveryError("INPUT_INVALID", "Specify only one test runner executable",
                            details={"field_path": "/node_executable"})
    incompatible = {"node_test": "python_executable", "pytest": "node_executable"}.get(runner)
    if incompatible in settings:
        raise DeliveryError("INPUT_INVALID", f"{incompatible} is incompatible with {runner}",
                            details={"field_path": f"/{incompatible}"})
    if "ui_probe" in payload:
        settings["ui_probe"] = _ui_probe_settings(payload["ui_probe"])
    return settings


def prepare_and_execute(core, scope, payload, caller):
    settings = _settings(payload)
    store = core.store
    project = core.project(scope)
    workspace = Path(project["workspace"])
    runner = settings["test_runner"]
    executable_field = "node_executable" if "node_executable" in settings else "python_executable"
    executable = settings.get(executable_field)
    if executable is not None:
        executable = str(workspace / executable)
        if not os.access(executable, os.X_OK) or not Path(executable).is_file():
            raise DeliveryError("INPUT_INVALID", f"{executable_field} must be an existing executable file",
                                details={"field_path": f"/{executable_field}"})
        if runner == "auto":
            runner = "node_test" if executable_field == "node_executable" else "pytest"
    test = core.task(scope, payload["test_task_id"])
    dev_ids = payload["develop_task_ids"] if "develop_task_ids" in payload else [payload["develop_task_id"]]
    develops = [core.task(scope, tid) for tid in dev_ids]
    tasks = (test, *develops)
    require(test["role"] == "test" and test["state"] in {"OUTPUT_READY", "DONE"}
            and all(dev["role"] == "develop" and dev["kind"] == "change"
                    and (dev["state"] == "OUTPUT_READY"
                         or dev["state"] == "DONE" and dev.get("completion_tier") == "local")
                    for dev in develops)
            and not any(task.get("pending_change_id") or task.get("policy_revalidation") for task in tasks),
            "DEPENDENCY_UNSATISFIED", "Current independent Test and Develop outputs are required")
    require(all(test["baseline_ref"] == dev["baseline_ref"]
                and test["effective_specs_digest"] == dev["effective_specs_digest"] for dev in develops),
            "DEPENDENCY_UNSATISFIED", "Test and Develop must use the same baseline and effective specs")
    require_disjoint_owned_paths(workspace, tasks)
    test_attempt, test_commit, base = _output(core, scope, test, payload.get("expected_test_commit"))
    expected_commits = {tid: sha.lower() for tid, sha in payload.get("expected_develop_commits", {}).items()}
    if "expected_develop_commit" in payload:
        require(len(dev_ids) == 1, "INPUT_INVALID",
                "Use expected_develop_commits instead of expected_develop_commit for multi-Develop verification")
        expected_commits = {dev_ids[0]: payload["expected_develop_commit"].lower()}
    dev_attempts, dev_commits = [], []
    for develop in develops:
        expected = expected_commits.get(develop["task_id"])
        dev_attempt, dev_commit, dev_base = _output(core, scope, develop, expected)
        if base != dev_base:
            raise DeliveryError(
                "DEPENDENCY_UNSATISFIED", "Test and Develop outputs must share a Git base",
                details={"test_base_commit": base, "develop_base_commit": dev_base,
                         "develop_task_id": develop["task_id"],
                         "recoverable_action": f"Re-dispatch Test or Develop on a shared base commit "
                                               f"(e.g. {base} or {dev_base}) so both share one Git base."},
            )
        dev_attempts.append(dev_attempt)
        dev_commits.append(dev_commit)
    oracle = _oracle(store, scope, project, test, develops)
    checkout = registered_checkout_digest(project)
    attempts = (test_attempt, *dev_attempts)
    dev_attempt_ids = [attempt["attempt_id"] for attempt in dev_attempts]
    dev_output_refs = [task["output_manifest_ref"] for task in develops]
    inputs = {
        "run_id": run_id(project), "authority_epoch": project["epoch"], "baseline_ref": test["baseline_ref"],
        "test_task_id": test["task_id"], "develop_task_id": dev_ids[0],
        "test_attempt_id": test_attempt["attempt_id"], "develop_attempt_id": dev_attempt_ids[0],
        "test_output_ref": test["output_manifest_ref"], "develop_output_ref": dev_output_refs[0],
        "base_commit": base, "test_commit": test_commit, "develop_commit": dev_commits[-1],
        "effective_specs_digest": test["effective_specs_digest"],
        "oracle_id": oracle["oracle_id"] if oracle else None,
        "oracle_object_ref": oracle["oracle_content_ref"] if oracle else None,
    }
    ordered_inputs = {"develop_task_ids": dev_ids, "develop_attempt_ids": dev_attempt_ids,
                      "develop_output_refs": dev_output_refs, "develop_commits": dev_commits}
    if len(dev_ids) > 1:
        inputs.update(ordered_inputs)
    changed = []
    if runner != "pytest" or settings["required_cases"] is None:
        changed = _changed_test_paths(workspace, base, test_commit, settings["test_targets"])
    if runner == "auto":
        suffixes = {path.suffix for path in changed}
        if not suffixes and settings["test_targets"]:
            suffixes = {PurePosixPath(target.split("::", 1)[0]).suffix for target in settings["test_targets"]}
        runner = "node_test" if ".py" not in suffixes and suffixes & _NODE_SUFFIXES else "pytest"
    resolved_settings = {**settings, "test_runner": runner}
    verification_id = digest([checkout, inputs, resolved_settings])
    if _find(store, scope, KIND, verification_id):
        return verification_id, checkout, tasks, attempts, oracle, None
    if settings["test_runner"] == "auto":
        raw_id = digest([checkout, inputs, settings])
        if _find(store, scope, KIND, raw_id):
            return raw_id, checkout, tasks, attempts, oracle, None
    if "test_runner" not in payload and runner == "pytest":
        # A default Python request can still retrieve a receipt from before runner selection was added.
        legacy_settings = {key: value for key, value in settings.items() if key != "test_runner"}
        legacy_id = digest([checkout, inputs, legacy_settings])
        if _find(store, scope, KIND, legacy_id):
            return legacy_id, checkout, tasks, attempts, oracle, None
    require(any(dev["state"] == "OUTPUT_READY" for dev in develops),
            "DEPENDENCY_UNSATISFIED", "At least one Develop output must be awaiting verification")
    inputs.update(ordered_inputs)
    evidence = _run(workspace, inputs, resolved_settings, runner, executable, changed, develops,
                    home=store.root, scope=scope)
    return verification_id, checkout, tasks, attempts, oracle, {**inputs, **evidence, "verification_id": verification_id}


def _changed_test_paths(workspace, base, test, targets):
    paths = [PurePosixPath(target.split("::", 1)[0]) for target in targets]
    changed = _git(workspace, "diff", "--name-only", "--no-renames", "--diff-filter=AMT", "-z", base, test, "--").stdout
    candidates = [PurePosixPath(os.fsdecode(raw_path)) for raw_path in changed.split(b"\0") if raw_path]
    return [path for path in candidates if not paths or any(path.is_relative_to(target) for target in paths)]


def _discover(git, test, changed):
    required = set()
    for path in changed:
        if path.suffix == ".py":
            source = git("show", f"{test}:{path}").stdout
            try:
                tree = ast.parse(source, filename=str(path))
            except SyntaxError:
                continue  # Pytest reports invalid source as a collection failure.
            required.update(node.name for node in ast.walk(tree)
                            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"))
    return sorted(required)


def _discover_node(git, test, changed):
    targets, required = [], set()
    for path in changed:
        if path.suffix not in _NODE_SUFFIXES:
            continue
        source = git("show", f"{test}:{path}").stdout.decode("utf-8", errors="replace")
        names = _extract_node_cases(source)
        required.update(names)
        if (names or path.stem == "test" or path.stem.startswith("test-")
                or path.stem.endswith((".test", "-test", "_test"))):
            target = path.as_posix()
            targets.append(f"./{target}" if target.startswith("-") else target)
    return targets, sorted(required)


def _cases(path, *, include_suites=False):
    passed, failed, skipped = [], [], []
    passed_suites, skipped_suites = [], []
    if path.is_file():
        root = ElementTree.parse(path).getroot()
        for case in root.iter("testcase"):
            name = case.get("name")
            if not name:
                raise ValueError("JUnit testcase missing name attribute")
            if classname := case.get("classname"):
                name = f"{classname}::{name}"
            if case.find("failure") is not None or case.find("error") is not None:
                failed.append(name)
            elif case.find("skipped") is not None:
                skipped.append(name)
            else:
                passed.append(name)
        if include_suites:
            for suite in root.iter("testsuite"):
                suite_name = suite.get("name")
                if not suite_name:
                    continue
                descendants = list(suite.iter("testcase"))
                if not descendants:
                    continue
                has_fail = (
                    any(c.find("failure") is not None or c.find("error") is not None for c in descendants)
                    or suite.get("failures", "0") != "0"
                    or suite.get("errors", "0") != "0"
                )
                has_skip = (
                    any(c.find("skipped") is not None for c in descendants)
                    or suite.get("skipped", "0") != "0"
                    or suite.get("disabled", "0") != "0"
                )
                if has_skip:
                    skipped_suites.append(suite_name)
                elif not has_fail:
                    passed_suites.append(suite_name)
    if include_suites:
        return passed, failed, skipped, passed_suites, skipped_suites
    return passed, failed, skipped


def _matches(case, required):
    name = case.split("[", 1)[0]
    return case == required or case.endswith(f"::{required}") or name == required or name.endswith(f"::{required}")


def _select_pytest(workspace, probe_cwd, executable, env):
    if executable is not None:
        candidates = [executable]
    else:
        candidates = [sys.executable]
        for folder in (".venv", "venv"):
            path = workspace / folder / "bin" / "python"
            if os.access(path, os.X_OK) and path.is_file():
                candidates.append(str(path))
    for candidate in candidates:
        try:
            probe = subprocess.run([candidate, "-m", "pytest", "--version"], cwd=probe_cwd, env=env,
                                   capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
            stderr = str(error)
        else:
            if probe.returncode == 0:
                lines = [line.strip() for line in probe.stdout.splitlines() if line.strip()]
                if lines and "pytest" in lines[0].lower() and len(lines[0].split()) >= 2:
                    pytest_version = lines[0].split()[-1]
                    py_version = sys.version.split()[0] if candidate == sys.executable else "unknown"
                    try:
                        py_probe = subprocess.run(
                            [candidate, "-c", "import sys; print(sys.version.split()[0])"],
                            cwd=probe_cwd, env=env, capture_output=True, text=True, timeout=15,
                        )
                        if py_probe.returncode == 0 and py_probe.stdout.strip():
                            py_version = py_probe.stdout.strip().splitlines()[0].strip()
                    except (OSError, subprocess.TimeoutExpired, UnicodeError):
                        pass
                    return candidate, pytest_version, py_version
            stderr = probe.stderr or probe.stdout
    raise DeliveryError("TEST_RUNNER_UNAVAILABLE", f"pytest is unavailable in {candidate}", details={
        "python_executable": candidate, "stderr": stderr,
        "recoverable_action": "Create an isolated project test environment with "
                              "`python3 -m venv <project-test-venv> && <project-test-venv>/bin/pip install pytest`. "
                              "Pass `<project-test-venv>/bin/python` as python_executable to verification.local.",
    })


def _select_node(probe_cwd, executable, env):
    executable = executable or shutil.which("node") or "node"
    detected_version = ""
    stderr_text = ""
    try:
        probe = subprocess.run([executable, "--version"], cwd=probe_cwd, env=env,
                               capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        stderr_text = str(error)
    else:
        detected_version = probe.stdout.decode("utf-8", errors="replace").strip()
        stderr_text = probe.stderr.decode("utf-8", errors="replace").strip()
        match = re.fullmatch(r"v(\d+)\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", detected_version)
        if probe.returncode == 0 and match and int(match[1]) >= 22:
            return executable, detected_version
    raise DeliveryError("TEST_RUNNER_UNAVAILABLE", f"Node.js 22+ is unavailable in {executable}", details={
        "node_executable": executable,
        "detected_version": detected_version,
        "stderr": stderr_text,
        "recoverable_action": "Install Node.js 22+ supporting `--test-reporter=junit` or pass a Node 22+ binary via `node_executable`.",
    })


def _verification_tmp_parent(home, root):
    coco_tmp = Path(home).resolve() / "tmp" if home is not None else None
    if coco_tmp is None or coco_tmp.is_relative_to(root):
        temp_parent = Path(gettempdir()).resolve()
        require(not temp_parent.is_relative_to(root), "WORKSPACE_CONFLICT",
                "The temporary directory for local verification must be outside the project checkout")
    else:
        try:
            require(not coco_tmp.is_symlink(), "WORKSPACE_CONFLICT",
                    "The CoCo temporary directory must not be a symlink")
            coco_tmp.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(coco_tmp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(fd, 0o700)
            finally:
                os.close(fd)
        except OSError as exc:
            raise DeliveryError("WORKSPACE_CONFLICT",
                                "The CoCo temporary directory must be a private non-symlink directory") from exc
        temp_parent = coco_tmp
    return temp_parent


def _combine_tree(repo, common, inputs, git):
    """Reconstruct the same ordered Test/Develop merge for verification and export."""
    base = inputs["base_commit"]
    git("init", "--template=", f"--object-format={'sha256' if len(base) == 64 else 'sha1'}")
    (repo / ".git" / "objects" / "info" / "alternates").write_text(str(common / "objects") + "\n", encoding="utf-8")
    git("checkout", "--detach", base)
    for commit in (inputs["test_commit"], *develop_commits(inputs)):
        merge = git("merge", "--no-edit", "--no-ff", commit, check=False)
        if merge.returncode:
            return merge
    return None


def _safe_delivery_scope(scope):
    if (
        isinstance(scope, str)
        and scope
        and scope not in {".", ".."}
        and "/" not in scope
        and "\\" not in scope
        and "\0" not in scope
        and (Path("deliveries") / scope).parent == Path("deliveries")
    ):
        return scope
    return digest(str(scope))


def materialized_delivery_path(store_root, scope, verification_id):
    return Path(store_root).resolve() / "deliveries" / f"{_safe_delivery_scope(scope)}-{verification_id[:12]}"


def legacy_delivery_path(deliveries_root, scope, verification_id):
    return deliveries_root / _safe_delivery_scope(scope) / verification_id[:12]


def _publish_legacy_delivery_alias(deliveries_root, scope, verification_id, output_dir):
    legacy = legacy_delivery_path(deliveries_root, scope, verification_id)
    name = legacy.parent.name
    if name == ".targets" or re.search(r"-[0-9a-f]{12}$", name):
        return  # This name can identify another delivery or an internal directory.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(deliveries_root, flags)
    try:
        try:
            os.mkdir(name, mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        try:
            scope_fd = os.open(name, flags, dir_fd=root_fd)
        except OSError as error:
            if error.errno in {ELOOP, ENOTDIR}:
                return  # Leave occupied aliases and user-owned symlinks intact.
            raise
        try:
            try:
                os.symlink(f"../{output_dir.name}", legacy.name, target_is_directory=True, dir_fd=scope_fd)
            except FileExistsError:
                pass
        finally:
            os.close(scope_fd)
    finally:
        os.close(root_fd)


def _normalize_platform_root_symlinks(path):
    if sys.platform != "darwin":
        return path
    parts = path.parts
    if len(parts) >= 2 and parts[0] == "/" and parts[1] in {"tmp", "var", "etc"}:
        alias = Path("/", parts[1])
        if alias.is_symlink():
            return Path(alias.resolve(), *parts[2:])
    return path


def _target_receipt_path(deliveries_root, resolved_target):
    return deliveries_root / ".targets" / (sha256(str(resolved_target).encode("utf-8")).hexdigest() + ".json")


def prepare_materialize_local(core, scope, p, caller):
    require(not caller.delegated and caller.role in {"operator", "leader"},
            "PERMISSION_REQUIRED", "Materializing local delivery requires operator or project leader access")
    project = core.project(scope)
    require(project.get("control_status") != "RECOVERY_READ_ONLY",
            "AUTHORITY_LOST", "Recovery remains read-only")
    if p.get("verification_id") is not None:
        record = core.store.get(scope, KIND, p["verification_id"])
        require(record["status"] == "PASSED", "STATE_CONFLICT", "Local verification must have passed")
    else:
        record = latest_passed_verification(core.store.find(scope, KIND))
        require(record, "NOT_FOUND", "No passed local verification is available")
    checkout_root = Path(project["workspace"]).resolve()
    coco_home = core.store.root.resolve()
    deliveries_root = coco_home / "deliveries"
    targets_root = deliveries_root / ".targets"
    default_output = materialized_delivery_path(coco_home, scope, record["verification_id"])
    explicit_output = "output_dir" in p
    if explicit_output:
        raw = p["output_dir"]
        require(isinstance(raw, str) and raw.strip() and "\0" not in raw,
                "INPUT_INVALID", "output_dir must be a nonempty path")
        expanded = Path(raw).expanduser()
        require(expanded.is_absolute() and ".." not in expanded.parts,
                "INPUT_INVALID", "output_dir must be an absolute path without '..' segments")
        output_dir = _normalize_platform_root_symlinks(expanded)
        legacy = legacy_delivery_path(deliveries_root, scope, record["verification_id"])
        if (output_dir == legacy and legacy.is_symlink() and not any(parent.is_symlink() for parent in legacy.parents)
                and os.readlink(legacy) == f"../{default_output.name}"):
            output_dir = default_output
    else:
        output_dir = default_output
    return {
        "scope": scope,
        "record": dict(record),
        "checkout_root": checkout_root,
        "coco_home": coco_home,
        "deliveries_root": deliveries_root,
        "targets_root": targets_root,
        "explicit_output": explicit_output,
        "uses_default_output": output_dir == default_output,
        "output_dir": output_dir,
        "target_branch": project.get("target_branch", "main"),
    }


def execute_materialize_local(plan):
    scope = plan["scope"]
    record = plan["record"]
    checkout_root = plan["checkout_root"]
    coco_home = plan["coco_home"]
    deliveries_root = plan["deliveries_root"]
    targets_root = plan["targets_root"]
    explicit_output = plan["explicit_output"]
    uses_default_output = plan["uses_default_output"]
    output_dir = plan["output_dir"]

    def require_binding(receipt, resolved):
        message = "Delivery path is occupied without a matching CoCo receipt"
        require(not targets_root.is_symlink() and not receipt.is_symlink() and receipt.is_file(),
                "WORKSPACE_CONFLICT", message)
        try:
            owner = json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:  # ValueError includes UnicodeDecodeError.
            raise DeliveryError("WORKSPACE_CONFLICT", message) from exc
        require(isinstance(owner, dict) and owner.get("scope_id") == scope
                and owner.get("output_dir") == str(resolved)
                and (not uses_default_output or owner.get("verification_id") == record["verification_id"]),
                "WORKSPACE_CONFLICT", message)

    def protect_target():
        message = "Materialization output_dir must be a non-symlink path outside the checkout and CoCo state"
        hint = {"recoverable_action": "Omit output_dir or choose a path under COCO_HOME/deliveries/."}
        if any(path.is_symlink() for path in (output_dir, *output_dir.parents)):
            raise DeliveryError("WORKSPACE_CONFLICT", message, details=hint if output_dir.is_relative_to(coco_home) else None)
        resolved = output_dir.resolve()
        require(not resolved.is_relative_to(checkout_root) and not checkout_root.is_relative_to(resolved),
                "WORKSPACE_CONFLICT", "Materialization output_dir must be outside the registered project checkout")
        if coco_home.is_relative_to(resolved):
            raise DeliveryError("WORKSPACE_CONFLICT", "Materialization output_dir cannot overwrite or contain COCO_HOME",
                                details=hint)
        if resolved.is_relative_to(coco_home):
            if (resolved == deliveries_root or not resolved.is_relative_to(deliveries_root)
                    or resolved.is_relative_to(targets_root)):
                raise DeliveryError("WORKSPACE_CONFLICT", "Inside COCO_HOME, output_dir must be under deliveries/",
                                    details=hint)
        if os.path.lexists(output_dir):
            st = os.lstat(output_dir)
            require(stat.S_ISDIR(st.st_mode), "WORKSPACE_CONFLICT",
                    "Materialization output_dir cannot overwrite an existing non-directory file")
            if any(output_dir.iterdir()):
                receipt = _target_receipt_path(deliveries_root, resolved)
                if resolved.is_relative_to(deliveries_root):
                    require_binding(receipt, resolved)
                elif not receipt.is_file():
                    raise DeliveryError(
                        "WORKSPACE_CONFLICT",
                        "Refusing to overwrite an existing non-empty directory not materialized by CoCo; "
                        "choose a new or empty output_dir.",
                    )
        return resolved

    try:
        resolved_target = protect_target()
        _, common = _repo(str(checkout_root))
        temp_parent = _verification_tmp_parent(coco_home, checkout_root)
        lock_dir = temp_parent if temp_parent is not None else Path(gettempdir())
        lock_path = Path(lock_dir) / f"coco-materialize-{sha256(str(resolved_target).encode('utf-8')).hexdigest()[:16]}.lock"
        with lock_path.open("a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                with TemporaryDirectory(prefix="coco-local-materialize-", dir=temp_parent) as directory:
                    repo = Path(directory) / "repo"
                    repo.mkdir()
                    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
                    env.update(HOME=directory, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")

                    def git(*args, check=True):
                        return _git(repo, "-c", "user.name=CoCo Local Verification", "-c", "user.email=local-verification@example.invalid",
                                    "-c", "commit.gpgsign=false", *args, env=env, check=check)

                    merge = _combine_tree(repo, common, record, git)
                    require(merge is None, "EVIDENCE_STALE", "Verified commits no longer combine cleanly")
                    tree = git("rev-parse", "HEAD^{tree}").stdout.decode("ascii").strip()
                    require(tree == record["combined_tree"], "EVIDENCE_STALE", "Materialized tree differs from verified evidence")
                    resolved_target = protect_target()
                    output_dir.parent.mkdir(parents=True, exist_ok=True)
                    with TemporaryDirectory(prefix=".coco-materialize-", dir=output_dir.parent) as staging:
                        fresh = Path(staging) / "tree"
                        fresh.mkdir()
                        git("checkout-index", "-a", f"--prefix={fresh}/")
                        resolved_target = protect_target()
                        created_receipt = None
                        previous = Path(staging) / "previous"
                        try:
                            if resolved_target.is_relative_to(deliveries_root):
                                require(not targets_root.is_symlink(), "WORKSPACE_CONFLICT",
                                        "Delivery receipt directory cannot use a symlink")
                                targets_root.mkdir(exist_ok=True, mode=0o700)
                                receipt = _target_receipt_path(deliveries_root, resolved_target)
                                if os.path.lexists(receipt):
                                    require_binding(receipt, resolved_target)
                                else:
                                    fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                                    created_receipt = receipt
                                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                                        stream.write(canonical({"output_dir": str(resolved_target), "scope_id": scope,
                                                                "verification_id": record["verification_id"]}))
                                        stream.flush()
                                        os.fsync(stream.fileno())
                            if os.path.lexists(output_dir):
                                output_dir.rename(previous)
                            fresh.rename(output_dir)
                        except OSError:
                            try:
                                if os.path.lexists(previous):
                                    previous.rename(output_dir)
                            finally:
                                if created_receipt is not None:
                                    created_receipt.unlink()
                            raise
                    if explicit_output and not resolved_target.is_relative_to(deliveries_root):
                        targets_root.mkdir(parents=True, exist_ok=True, mode=0o700)
                        _target_receipt_path(deliveries_root, resolved_target).write_text(
                            canonical({"output_dir": str(resolved_target), "scope_id": scope,
                                       "verification_id": record["verification_id"]}),
                            encoding="utf-8",
                        )
                    if not explicit_output:
                        _publish_legacy_delivery_alias(deliveries_root, scope, record["verification_id"], output_dir)
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except OSError as exc:
        raise DeliveryError("WORKSPACE_CONFLICT", f"Failed to materialize delivery directory: {exc}") from exc
    resolved_output = str(output_dir.resolve())
    return {"verification_id": record["verification_id"], "combined_tree": record["combined_tree"],
            "output_dir": resolved_output, "materialized_delivery_dir": resolved_output,
            "test_commit": record.get("test_commit"), "develop_commit": record.get("develop_commit"),
            "develop_commits": develop_commits(record),
            "target_branch": plan["target_branch"]}


def materialize_local(core, scope, p, caller):
    return execute_materialize_local(prepare_materialize_local(core, scope, p, caller))


def _probe_diagnostic_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _probe_diagnostic_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _probe_diagnostic_strings(item)


def _suspect_develops(evidence, develops, repo, probe_settings):
    if evidence["status"] == "PASSED":
        return []
    probe = evidence.get("ui_probe_result")
    probe_failed = probe and evidence["failure_class"] == "VERIFICATION_UI_PROBE_FAILED"
    if probe_failed and "html" in probe_settings:
        html = PurePosixPath(probe_settings["html"])
        owners = [task["task_id"] for task in develops
                  if any(html.is_relative_to(path) for path in task["owned_paths"])]
        if owners:
            return owners
    diagnostic = "\n".join(_probe_diagnostic_strings(probe) if probe_failed else
                           (evidence["stdout"], evidence["stderr"], *evidence["failed_cases"]))
    diagnostic = unquote(diagnostic).replace(f"file://{repo}/", "").replace(f"{repo}/", "")
    diagnostic = re.sub(r"https?://127\.0\.0\.1:\d+/", "", diagnostic)
    owners = [
        task["task_id"] for task in develops
        if any(re.search(r"(?<![\w./\\%+-])(?:\./)?" + re.escape(str(PurePosixPath(path)))
                         + r"(?=/|$|[\s:'\"\x60),>\]?#])", diagnostic)
               for path in task["owned_paths"])
    ]
    probe_error_code = (
        probe.get("error", {}).get("code")
        if isinstance(probe, dict) and isinstance(probe.get("error"), dict)
        else None
    )
    server_lifecycle_failed = (
        isinstance(probe, dict)
        and probe.get("ok") is False
        and probe_error_code in {
            "UI_PROBE_SERVER_START_FAILED",
            "UI_PROBE_SERVER_START_TIMEOUT",
            "UI_PROBE_SERVER_STOP_FAILED",
        }
    )
    if not owners and probe_failed and server_lifecycle_failed and "server" in probe_settings:
        argv_paths = []
        for arg in probe_settings["server"].get("argv", ())[1:]:
            if isinstance(arg, str) and arg and not arg.startswith("-") and "\\" not in arg and "\0" not in arg:
                cand = PurePosixPath(arg.removeprefix("./"))
                if not cand.is_absolute() and ".." not in cand.parts and cand.parts:
                    argv_paths.append(cand)
        if argv_paths:
            srv_owners = [task["task_id"] for task in develops
                          if any(cand.is_relative_to(path) for cand in argv_paths for path in task["owned_paths"])]
            if srv_owners:
                return srv_owners
    if not owners and probe_failed and probe.get("audit_passed") is False and probe.get("audit_issues"):
        ui_owners = [task["task_id"] for task in develops if any(
            _UI_OWNED_DIRECTORIES.intersection(PurePosixPath(path.lower()).parts)
            or PurePosixPath(path.lower()).suffix in _UI_OWNED_SUFFIXES for path in task["owned_paths"]
        )]
        if len(ui_owners) == 1:
            return ui_owners
    return owners


def _probe_receipt(value, repo, private_roots):
    if isinstance(value, dict):
        return {_probe_receipt(key, repo, private_roots): _probe_receipt(item, repo, private_roots)
                for key, item in value.items()
                if key != "screenshot_path" and key.lower().replace("-", "_") not in SENSITIVE_FIELD_NAMES
                and not key.lower().endswith(("_token", "_api_key", "_secret", "_password"))}
    if isinstance(value, list):
        return [_probe_receipt(item, repo, private_roots) for item in value]
    if isinstance(value, str):
        for checkout in (str(repo), quote(str(repo))):
            value = value.replace(f"file://{checkout}/", "").replace(f"{checkout}/", "")
        for root in private_roots:
            value = value.replace(root, "<verification>")
        return redact_text(value, request_secrets.get())
    return value


def _read_screenshot(path, *, dir_fd=None):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _SCREENSHOT_LIMIT:
            raise ValueError("Screenshot must be a regular file no larger than 10 MiB")
        with os.fdopen(fd, "rb", closefd=False) as file:
            raw = file.read(_SCREENSHOT_LIMIT + 1)
    finally:
        os.close(fd)
    if len(raw) > _SCREENSHOT_LIMIT:
        raise ValueError("Screenshot exceeds 10 MiB")
    return raw


def _sanitize_png(raw):
    if not raw.startswith(_PNG_MAGIC):
        raise ValueError("Invalid PNG signature")
    pos = len(_PNG_MAGIC)
    chunks = [_PNG_MAGIC]
    saw_data = False
    while pos + 12 <= len(raw):
        size = int.from_bytes(raw[pos:pos + 4], "big")
        chunk_type = raw[pos + 4:pos + 8]
        end = pos + 12 + size
        if end > len(raw) or zlib.crc32(raw[pos + 4:end - 4]) != int.from_bytes(raw[end - 4:end], "big"):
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


def _open_screenshot_dir(home, scope, *, create=False):
    # Open every component below CoCo Home without following symlinks.
    home = Path(home).resolve()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(home, flags)
    path = home
    try:
        for name in ("projects", digest(scope), *_SCREENSHOT_DIR.parts):
            if create:
                try:
                    os.mkdir(name, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            path /= name
            if create and name in _SCREENSHOT_DIR.parts:
                os.fchmod(fd, 0o700)
        return fd, path
    except OSError:
        os.close(fd)
        raise


def _write_screenshot(dir_fd, filename, raw):
    temp = f".{secrets.token_hex(16)}.png"
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dir_fd), "wb") as file:
        try:
            os.fchmod(file.fileno(), 0o600)
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temp, filename, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        finally:
            try:
                os.unlink(temp, dir_fd=dir_fd)
            except FileNotFoundError:
                pass


def _viewport_label(entry):
    viewport = entry["viewport"]
    return f"{viewport['width']}x{viewport['height']}"


def _read_probe_screenshot_in_dir(out, raw_screenshot):
    if not isinstance(raw_screenshot, str) or not raw_screenshot or "\0" in raw_screenshot:
        raise ValueError("Invalid screenshot path")
    candidate = Path(raw_screenshot)
    if candidate.is_absolute():
        rel = candidate.relative_to(out)
    else:
        rel = candidate
    if not rel.parts or ".." in rel.parts:
        raise ValueError("Screenshot escapes probe output directory")
    dir_fd = os.open(out, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in rel.parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = nxt
        file_fd = os.open(
            rel.parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
            dir_fd=dir_fd,
        )
        try:
            st = os.fstat(file_fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("Screenshot is not a regular file")
            if st.st_size > _SCREENSHOT_LIMIT:
                raise ValueError("Screenshot exceeds size limit")
            with os.fdopen(file_fd, "rb") as stream:
                file_fd = -1
                data = stream.read(_SCREENSHOT_LIMIT + 1)
            if len(data) > _SCREENSHOT_LIMIT:
                raise ValueError("Screenshot exceeds size limit")
            return data
        finally:
            if file_fd >= 0:
                os.close(file_fd)
    finally:
        os.close(dir_fd)


def _persist_probe_screenshots(result, out, home, scope):
    screenshots = []
    for entry in result.get("viewports", [result]):
        if not (screenshot := entry.get("screenshot_path")):
            continue
        viewport = "unknown"
        try:
            viewport = _viewport_label(entry)
            clean = _sanitize_png(_read_probe_screenshot_in_dir(out, screenshot))
            sha = sha256(clean).hexdigest()
            filename = f"{sha}.png"
            fd, _ = _open_screenshot_dir(home, scope, create=True)
            try:
                _write_screenshot(fd, filename, clean)
            finally:
                os.close(fd)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            result["ok"] = False
            result.setdefault("audit_issues", []).append(f"[{viewport}] Screenshot could not be safely persisted")
            continue
        screenshots.append({"viewport": viewport, "rel_path": (_SCREENSHOT_DIR / filename).as_posix(),
                            "sha256": sha, "bytes": len(clean)})
    return screenshots


def screenshot_receipts(verification):
    probe = (verification or {}).get("ui_probe_result") or {}
    return probe.get("artifacts", {}).get("screenshots", [])


def resolve_screenshots(store, scope, verification):
    receipts = screenshot_receipts(verification)
    if not receipts:
        return []
    screenshots = []
    try:
        fd, directory = _open_screenshot_dir(store.root, scope)
        try:
            for receipt in receipts:
                sha = receipt["sha256"]
                require(re.fullmatch(r"[0-9a-f]{64}", sha), "EVIDENCE_STALE", "Invalid screenshot digest")
                filename = f"{sha}.png"
                require(receipt["rel_path"] == (_SCREENSHOT_DIR / filename).as_posix(),
                        "EVIDENCE_STALE", "Invalid screenshot evidence path")
                raw = _read_screenshot(filename, dir_fd=fd)
                require(len(raw) == receipt["bytes"] and sha256(raw).hexdigest() == sha,
                        "EVIDENCE_STALE", "Persisted screenshot does not match its verification receipt")
                screenshots.append({**receipt, "path": str(directory / filename)})
        finally:
            os.close(fd)
    except (OSError, ValueError) as error:
        raise DeliveryError("EVIDENCE_STALE", "Persisted screenshot is missing or unreadable") from error
    return screenshots


def ui_probe_summary(probe):
    views = probe.get("views")
    multi_view = isinstance(views, list) and bool(views)
    telemetry = {}
    for view in (views if multi_view else [probe]):
        for entry in view.get("viewports", [view]):
            audit = entry.get("audit") or {}
            metrics = (audit.get("ergonomics") or {}).get("visual_telemetry")
            if metrics is not None:
                viewport = _viewport_label(entry)
                label = f"{view['name']}/{viewport}" if multi_view else viewport
                telemetry[label] = metrics
    audit = probe.get("audit") or {}
    return {
        "audit_passed": probe.get("audit_passed"),
        "audit_issues": probe.get("audit_issues", []),
        "ergonomics_warnings": probe.get("ergonomics_warnings", audit.get("ergonomics_warnings", [])),
        "visual_telemetry": probe.get("visual_telemetry", telemetry),
    }


def active_probe_verification(store, scope, active_run, verification_id=None, *, passed_only=False):
    if verification_id is not None:
        verification = store.get(scope, KIND, verification_id)
        require(run_id(verification) == active_run, "EVIDENCE_STALE", "Verification belongs to a different run")
        require(verification.get("ui_probe_result"), "NOT_FOUND", "Verification has no UI probe result")
        return verification
    verification = next((row for row in reversed(store.find(scope, KIND))
                         if run_id(row) == active_run and screenshot_receipts(row)
                         and (not passed_only or row["status"] == "PASSED")), None)
    require(verification is not None, "NOT_FOUND", "No verification has persisted screenshots in the active run")
    return verification


def visual_review_binding(verification):
    return {
        "verification_id": verification["verification_id"],
        "combined_tree": verification["combined_tree"],
        "screenshot_digests": [receipt["sha256"] for receipt in screenshot_receipts(verification)],
        "run_id": run_id(verification),
    }


def latest_matching_visual_review(verification, reviews, *, verdict=None):
    binding = visual_review_binding(verification)
    return next((review for review in reversed(reviews)
                 if (verdict is None or review["verdict"] == verdict)
                 and all(review[key] == value for key, value in binding.items())), None)


def _capture_server_logs(proc, stdout, stderr, stopped):
    # Keep draining both streams after their log files reach the byte limit.
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ, stdout)
        selector.register(proc.stderr, selectors.EVENT_READ, stderr)
        drain_rounds = 0
        while selector.get_map():
            is_stopped = stopped.is_set()
            ready = selector.select(timeout=0 if is_stopped else 0.1)
            for key, _ in ready:
                chunk = os.read(key.fd, _SERVER_LOG_LIMIT)
                if chunk:
                    log = key.data
                    log.write(chunk[:_SERVER_LOG_LIMIT - log.tell()])
                else:
                    selector.unregister(key.fileobj)
            if is_stopped:
                drain_rounds += 1
                if not ready or drain_rounds >= 32:
                    break


def _wait_for_probe_server(proc, host, port, settings):
    from .ui_probe import _ProbeError

    deadline = time.monotonic() + settings["startup_timeout_seconds"]
    while (remaining := deadline - time.monotonic()) > 0:
        if proc.poll() is not None:
            raise _ProbeError("UI_PROBE_SERVER_START_FAILED", f"UI probe server exited with status {proc.returncode}")
        conn = HTTPConnection(host, port, timeout=min(0.5, remaining))
        try:
            ready_path = settings["ready_path"].split("#", 1)[0]
            conn.request("GET", ready_path)
            with conn.getresponse() as response:
                if response.status < 500:
                    if proc.poll() is not None:
                        raise _ProbeError("UI_PROBE_SERVER_START_FAILED", f"UI probe server exited with status {proc.returncode}")
                    return
        except (OSError, HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(max(0, min(0.05, deadline - time.monotonic())))
    if proc.poll() is not None:
        raise _ProbeError("UI_PROBE_SERVER_START_FAILED", f"UI probe server exited with status {proc.returncode}")
    raise _ProbeError("UI_PROBE_SERVER_START_TIMEOUT", "UI probe server did not become ready before its startup timeout")


def _stop_probe_server(proc):
    from .ui_probe import _ProbeError

    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        if proc.poll() is None:
            try:
                proc.terminate()
            except (ProcessLookupError, PermissionError):
                pass
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        proc.poll()
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            proc.wait()
            return
        except PermissionError:
            # On macOS/XNU, killpg() transiently returns EPERM while the last member
            # of a process group is in P_WEXIT/zombie teardown; keep polling and reaping
            # until ESRCH confirms the group is gone or the deadline expires.
            pass
        time.sleep(0.02)
    kill_perm_error = None
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError as error:
        kill_perm_error = error
        if proc.poll() is None:
            try:
                proc.kill()
            except (ProcessLookupError, PermissionError):
                pass
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired as error:
        raise _ProbeError("UI_PROBE_SERVER_STOP_FAILED", "UI probe server did not exit after cleanup") from error
    kill_deadline = time.monotonic() + 2
    last_perm_error = kill_perm_error
    while True:
        try:
            os.killpg(proc.pid, 0)
            last_perm_error = None
        except ProcessLookupError:
            return
        except PermissionError as error:
            last_perm_error = error
        if time.monotonic() >= kill_deadline:
            break
        time.sleep(0.02)
    if last_perm_error is not None:
        raise _ProbeError(
            "UI_PROBE_SERVER_STOP_FAILED",
            "Cannot terminate the UI probe server process group",
        ) from last_perm_error
    raise _ProbeError("UI_PROBE_SERVER_STOP_FAILED", "UI probe server did not exit after cleanup")


def _run_managed_probe(repo, settings, probe, scratch, env):
    from .ui_probe import _ProbeError

    host = "127.0.0.1"
    with socket.socket() as sock:
        sock.bind((host, 0))
        port = sock.getsockname()[1]
    server_env = env | settings["env"]
    server_env.update({settings["host_env"]: host, settings["port_env"]: str(port)})
    for key in ("HOME", "TMPDIR", "PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX"):
        server_env[key] = env[key]
    stopped = Event()
    with ((scratch / "ui-server.stdout.log").open("w+b") as stdout,
          (scratch / "ui-server.stderr.log").open("w+b") as stderr,
          ThreadPoolExecutor(max_workers=1) as executor):
        proc = subprocess.Popen(settings["argv"], cwd=repo, env=server_env, start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        capture = None
        try:
            capture = executor.submit(_capture_server_logs, proc, stdout, stderr, stopped)
            _wait_for_probe_server(proc, host, port, settings)
            code, result = probe(f"http://{host}:{port}")
        except (_ProbeError, OSError, UnicodeError) as error:
            code = 1
            result = (error.as_payload() if isinstance(error, _ProbeError) else
                      _ProbeError("UI_PROBE_SERVER_FAILED", str(error)).as_payload())
        finally:
            try:
                _stop_probe_server(proc)
            finally:
                stopped.set()
                try:
                    if capture is not None:
                        capture.result()
                finally:
                    proc.stdout.close()
                    proc.stderr.close()
        if code or result.get("ok") is not True:
            for stream, name in ((stdout, "server_stdout"), (stderr, "server_stderr")):
                stream.seek(0)
                if output := stream.read().decode("utf-8", errors="replace"):
                    result[name] = output
    return code, result


def _probe_view_args(settings, view, view_out, *, html_target, origin):
    if html_target is None:
        path = view.get("path", settings["server"]["path"])
        if "hash" in view:
            path = path.split("#", 1)[0] + view["hash"]
        target_args = ["--url", origin + path]
    else:
        target_args = ["--html", str(html_target)]
        if "hash" in view:
            target_args.extend(("--html-hash", view["hash"]))
    if click := view.get("click_text"):
        target_args.extend([f"--click-text={click}"] if click.startswith("-") else ["--click-text", click])
    if (wait_ms := view.get("wait_ms", settings.get("wait_ms"))) is not None:
        target_args.extend(("--wait-ms", str(wait_ms)))
    screenshot = view_out / "probe.png" if len(settings["viewports"]) == 1 else view_out
    return [*target_args, "--out", str(screenshot)]


def _run_ui_probe(repo, settings, scratch, env, *, home=None, scope=None):
    from .ui_probe import _ProbeError, run_probe

    repo = Path(repo).resolve()
    html = settings.get("html")
    screenshots = []
    try:
        with TemporaryDirectory(prefix="ui-probe-", dir=scratch) as out:
            out_dir = Path(out).resolve()
            args = ["--viewports", ",".join(settings["viewports"])]
            if html is not None and settings["inline_assets"]:
                args.append("--inline-assets")
            if settings["audit"]:
                args.append("--audit")
            if settings["strict_ergonomics"]:
                args.append("--strict-ergonomics")
            if settings["eval_js"] is not None:
                # The probe CLI interprets @ as a file input. Give it only a file we own.
                script = out_dir / "eval.js"
                script.write_text(settings["eval_js"], encoding="utf-8")
                args.extend(("--eval-js", f"@{script}"))
            target = None
            if html is not None:
                try:
                    target = (repo / html).resolve(strict=True)
                except (OSError, RuntimeError) as error:
                    raise _ProbeError("INPUT_INVALID", "UI probe HTML could not be resolved in the combined tree") from error
                if not target.is_relative_to(repo) or target.is_relative_to(repo / ".git") or not target.is_file():
                    raise _ProbeError("INPUT_INVALID", "UI probe HTML must be a file inside the combined tree")

            def capture(view, view_out, origin):
                command = _probe_view_args(settings, view, view_out, html_target=target, origin=origin)
                code, result = run_probe([*command, *args])
                if home is not None:
                    saved = _persist_probe_screenshots(result, view_out, home, scope)
                    screenshots.extend({**shot, "view": view["name"]} if "name" in view else shot for shot in saved)
                return code, result

            def probe(origin):
                if "views" not in settings:
                    return capture({}, out_dir, origin)
                views, issues, warnings = [], [], []
                for index, view in enumerate(settings["views"]):
                    name = view["name"]
                    view_out = out_dir / f"{index}-{name}"
                    try:
                        view_out.mkdir()
                        code, result = capture(view, view_out, origin)
                    except (_ProbeError, OSError, UnicodeError) as error:
                        code = 1
                        result = (error.as_payload() if isinstance(error, _ProbeError) else
                                  _ProbeError("UI_PROBE_FAILED", str(error)).as_payload())
                    if code or result.get("ok") is not True:
                        result.update(ok=False, audit_passed=False)
                    view_entry = {**result, "name": name}
                    view_warnings = list(result.get("ergonomics_warnings", []))
                    if "click_text" in view:
                        click_text = view["click_text"]
                        view_entry["click_text"] = click_text
                        matched = result.get("click_text_matched")
                        if not isinstance(matched, bool):
                            vp_rows = result.get("viewports")
                            if isinstance(vp_rows, list) and any(
                                isinstance(vp, dict) and isinstance(vp.get("click_text_matched"), bool)
                                for vp in vp_rows
                            ):
                                matched = all(
                                    vp.get("click_text_matched") is True
                                    for vp in vp_rows
                                    if isinstance(vp, dict)
                                )
                            else:
                                matched = None
                        if isinstance(matched, bool):
                            view_entry["click_text_matched"] = matched
                            if matched is False:
                                view_warnings.append(
                                    f"CLICK_TEXT_UNMATCHED: click_text {click_text!r} "
                                    "matched no visible interactive control"
                                )
                                view_entry["ergonomics_warnings"] = view_warnings
                    views.append(view_entry)
                    issues.extend(f"[{name}] {issue}" for issue in result.get("audit_issues", []))
                    warnings.extend(f"[{name}] {warning}" for warning in view_warnings)
                ok = all(view["ok"] for view in views)
                return int(not ok), {
                    "ok": ok,
                    "audit_passed": all(view.get("audit_passed") is True for view in views),
                    "audit_issues": issues,
                    "ergonomics_warnings": warnings,
                    "views": views,
                }

            if html is None:
                code, result = _run_managed_probe(repo, settings["server"], probe, scratch, env)
            else:
                code, result = probe(None)
    except (_ProbeError, OSError) as error:
        code = 1
        result = (error.as_payload() if isinstance(error, _ProbeError) else
                  _ProbeError("UI_PROBE_FAILED", str(error)).as_payload())
    if code or result.get("ok") is not True:
        result.update(ok=False, audit_passed=False)
    result["target"] = html if html is not None else settings["server"]["path"]
    result.pop("artifacts", None)
    tmp = Path(gettempdir())
    roots = {str(repo.parent), str(Path(scratch).absolute()), str(Path(scratch).resolve()),
             str(tmp / "coco-ui-probe-"), str(tmp.resolve() / "coco-ui-probe-")}
    if home is not None:
        roots.update((str(Path(home).absolute()), str(Path(home).resolve())))
    private_roots = sorted({path for root in roots for path in (root, quote(root), quote(root, safe=""))},
                           key=len, reverse=True)
    receipt = _probe_receipt(result, repo, private_roots)
    if home is not None:
        receipt["artifacts"] = {"screenshots": screenshots}
    return receipt


def _run(workspace, inputs, settings, runner, executable, changed, develops, *, home, scope):
    root, common = _repo(str(workspace))
    temp_parent = _verification_tmp_parent(home, root)
    isolation = {}
    with TemporaryDirectory(prefix="coco-local-verify-", dir=temp_parent) as directory:
        directory = Path(directory).resolve()
        evidence = _run_in_directory(workspace, common, inputs, settings, runner, executable, changed,
                                     home, scope, directory, isolation)
        evidence["suspect_develop_task_ids"] = _suspect_develops(
            evidence, develops, directory / "repo", settings.get("ui_probe"))
    isolation["cleaned_up"] = True
    return evidence


def _valid_playwright_cache(candidate):
    try:
        raw = os.fspath(candidate)
        if not raw or "\0" in raw:
            return None
        path = Path(raw)
        if not path.is_absolute() or ".." in path.parts:
            return None
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            return None
        return path.resolve()
    except (OSError, ValueError):
        return None


def _playwright_cache_dir():
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if configured:
        return _valid_playwright_cache(configured)
    raw_home = os.environ.get("HOME", "").strip()
    try:
        if raw_home:
            if "\0" in raw_home:
                return None
            host_home = Path(raw_home)
            if not host_home.is_absolute() or ".." in host_home.parts:
                return None
        else:
            host_home = Path.home()
    except (OSError, ValueError):
        return None
    mac_cache = host_home / "Library" / "Caches" / "ms-playwright"
    linux_cache = host_home / ".cache" / "ms-playwright"
    caches = (mac_cache, linux_cache) if sys.platform == "darwin" else (linux_cache, mac_cache)
    for cache in caches:
        if (valid := _valid_playwright_cache(cache)) is not None:
            return valid
    return None


def _non_symlink_directory(path):
    if not path.is_absolute() or ".." in path.parts:
        return False
    try:
        return all(stat.S_ISDIR(os.lstat(part).st_mode) for part in (*reversed(path.parents), path))
    except (OSError, ValueError):
        return False


def _workspace_node_modules_dir(workspace):
    path = Path(workspace) / "node_modules"
    return path if _non_symlink_directory(path) else None


def _run_in_directory(workspace, common, inputs, settings, runner, executable, changed,
                      home, scope, directory, isolation):
    repo = Path(directory) / "repo"
    scratch = Path(directory) / "scratch"
    evidence_dir = Path(directory) / "evidence"
    repo.mkdir()
    scratch.mkdir()
    evidence_dir.mkdir()
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    env.update(HOME=str(scratch), TMPDIR=str(scratch), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPYCACHEPREFIX=str(scratch / "pycache"))
    node_modules = None
    if runner == "node_test" or "server" in (settings.get("ui_probe") or {}):
        node_modules = _workspace_node_modules_dir(workspace)
        if node_modules is not None:
            env["NODE_PATH"] = os.pathsep.join(filter(None, (str(node_modules), os.environ.get("NODE_PATH"))))
            node_bin = node_modules / ".bin"
            if _non_symlink_directory(node_bin):
                env["PATH"] = os.pathsep.join(filter(None, (env.get("PATH", os.defpath), str(node_bin))))
    isolation["node_path_inherited"] = node_modules is not None
    if (cache_dir := _playwright_cache_dir()) is not None:
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache_dir)
    if runner == "node_test":
        executable, node_version = _select_node(scratch, executable, env)
        versions = {"node": node_version}
        isolation["node_executable"] = executable
    else:
        executable, pytest_version, python_version = _select_pytest(workspace, scratch, executable, env)
        versions = {"python": python_version, "pytest": pytest_version}
        isolation["python_executable"] = executable
    isolation.update(
        work_dir_parent=str(Path(directory).parent.resolve()),
        work_dir_mode=f"{stat.S_IMODE(Path(directory).stat().st_mode):04o}",
        tmpdir=str(scratch),
        coco_home_tmp_isolated=(home is not None and
                                Path(directory).parent.resolve() == Path(home).resolve() / "tmp"),
        cleaned_up=False,
    )
    git_env = {**env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"}

    def git(*args, check=True):
        return _git(repo, "-c", "user.name=CoCo Local Verification", "-c", "user.email=local-verification@example.invalid",
                    "-c", "commit.gpgsign=false", *args, env=git_env, check=check)

    junit = evidence_dir / "junit.xml"
    targets = settings["test_targets"]
    required = settings["required_cases"]
    merge = _combine_tree(repo, common, inputs, git)
    if runner == "node_test":
        if merge is None and (not targets or required is None):
            discovered_targets, discovered_cases = _discover_node(git, inputs["test_commit"], changed)
            targets = targets or discovered_targets
            if required is None:
                required = discovered_cases
        command = [executable, "--test", "--test-reporter=junit", "--test-reporter-destination=../evidence/junit.xml",
                   "--test-reporter=spec", "--test-reporter-destination=stdout", *targets]
    else:
        command = [executable, "-m", "pytest", "-q", "--junitxml=../evidence/junit.xml",
                   "-p", "no:cacheprovider", "--", *targets]
        if merge is None and required is None:
            required = _discover(git, inputs["test_commit"], changed)
    evidence = {"input_order": ["test", *(["develop"] * len(develop_commits(inputs)))],
                "combined_tree": None, "command": command,
                "test_runner": runner,
                "isolation_mode": "temporary_git_repository", "isolation": isolation,
                "required_cases_mode": ("explicit" if settings["required_cases"] is not None
                                        else "auto_discovered_all_tests"),
                "test_targets": targets,
                "wall_seconds": settings["wall_seconds"], "exit_code": None, "stdout": "", "stderr": "",
                "tool_versions": {"git": os.fsdecode(git("--version").stdout).strip(), **versions},
                "passed_cases": [], "failed_cases": [], "skipped_cases": [], "tree_mutated": False}
    if merge is not None:
        return {**evidence, "status": "FAILED", "failure_class": "COMBINATION_CONFLICT",
                "required_cases": required or [], "missing_required_cases": required or [],
                "stdout": merge.stdout.decode("utf-8", errors="replace"),
                "stderr": merge.stderr.decode("utf-8", errors="replace")}
    tree = git("rev-parse", "HEAD^{tree}").stdout
    evidence["combined_tree"] = tree.decode("ascii").strip()
    evidence["required_cases"] = required
    timed_out = False
    try:
        result = subprocess.run(command, cwd=repo, env=env, capture_output=True, timeout=settings["wall_seconds"])
        evidence["exit_code"] = result.returncode
    except subprocess.TimeoutExpired as error:
        result = error
        timed_out = True
    evidence.update(stdout=(result.stdout or b"").decode("utf-8", errors="replace"),
                    stderr=(result.stderr or b"").decode("utf-8", errors="replace"))
    def tree_mutated():
        post_tree = git("rev-parse", "HEAD^{tree}", check=False)
        status = git("status", "--porcelain=v1", "-z", "--untracked-files=all", check=False)
        return bool(post_tree.returncode or post_tree.stdout != tree or status.returncode or status.stdout)

    mutated = tree_mutated()
    passed_suites, skipped_suites = [], []
    try:
        if runner == "node_test":
            passed, failed, skipped, passed_suites, skipped_suites = _cases(junit, include_suites=True)
        else:
            passed, failed, skipped = _cases(junit)
    except (ElementTree.ParseError, ValueError):
        passed, failed, skipped = [], [], []
        if not timed_out and evidence["exit_code"] == 0:
            failed.append(f"Invalid {runner} JUnit evidence")
    passed_match = passed + passed_suites
    skipped_match = skipped + skipped_suites
    missing = [case for case in required if not any(_matches(p, case) for p in passed_match)
               or any(_matches(s, case) for s in skipped_match)]
    # Under auto-discovered Node test mode, any JUnit-reported skipped case fails closed
    # even if a test was registered dynamically or through unusual JS syntax.
    if runner == "node_test" and settings["required_cases"] is None and skipped:
        for skipped_case in skipped:
            if not any(_matches(skipped_case, existing) for existing in missing):
                missing.append(skipped_case)
    exit_code = evidence["exit_code"]
    if timed_out:
        failure = "EXECUTION_TIMEOUT"
    # Pytest uses exit code 5 specifically for an empty collection.
    elif failed or (exit_code != 0 and (runner != "pytest" or exit_code != 5 or passed or skipped)):
        failure = "VERIFICATION_TESTS_FAILED"
    elif missing and (passed or runner == "node_test"):
        failure = "VERIFICATION_REQUIRED_CASES_MISSING"
    elif not passed:
        failure = "VERIFICATION_ZERO_TESTS"
    elif mutated:
        failure = "VERIFICATION_TREE_MUTATED"
    else:
        failure = None
    if failure is None and (probe_settings := settings.get("ui_probe")) is not None:
        probe = _run_ui_probe(repo, probe_settings, scratch, env, home=home, scope=scope)
        evidence["ui_probe_result"] = probe
        mutated = tree_mutated()
        if (probe.get("ok") is not True
                or ((probe_settings["audit"] or probe_settings["strict_ergonomics"]) and probe.get("audit_passed") is not True)):
            failure = "VERIFICATION_UI_PROBE_FAILED"
        elif mutated:
            failure = "VERIFICATION_TREE_MUTATED"
    return {**evidence, "status": "FAILED" if failure else "PASSED", "failure_class": failure,
            "tree_mutated": mutated, "missing_required_cases": missing,
            "passed_cases": passed, "failed_cases": failed, "skipped_cases": skipped}


def persist(core, scope, prepared):
    verification_id, checkout, tasks, attempts, oracle, evidence = prepared
    store = core.store
    existing = _find(store, scope, KIND, verification_id)
    require(registered_checkout_digest(core.project(scope)) == checkout, "EVIDENCE_STALE",
            "Project authority, workspace or run changed during local verification")
    if existing:
        return existing
    require(all(_find(store, scope, "task", task["task_id"]) == task for task in tasks)
            and all(_find(store, scope, "attempt", attempt["attempt_id"]) == attempt for attempt in attempts)
            and (oracle is None or _find(store, scope, "oracle", oracle["oracle_id"]) == oracle),
            "EVIDENCE_STALE", "Task, attempt or Oracle changed during local verification")
    test, *develops = tasks
    closed = []
    if evidence["status"] != "PASSED":
        outcome = "evidence_incomplete"
    elif any(dev.get("deliver_to", "pr") != "local" for dev in develops):
        outcome = "local_verified_remote_target_pending"
    else:
        outcome = "completed_local"
        closed.extend(dev["task_id"] for dev in develops if dev["state"] == "OUTPUT_READY")
        if test.get("deliver_to") == "local" and test["state"] == "OUTPUT_READY":
            closed.append(test["task_id"])
    evidence.update(
        delivery_outcome=outcome,
        closed_task_ids=closed,
        stdout_sha256=sha256(evidence.get("stdout", "").encode("utf-8")).hexdigest(),
        stderr_sha256=sha256(evidence.get("stderr", "").encode("utf-8")).hexdigest(),
    )
    portable_isolation = (
        {
            key: value for key, value in evidence["isolation"].items()
            if key in {"work_dir_mode", "coco_home_tmp_isolated", "cleaned_up"}
        }
        if isinstance(evidence.get("isolation"), dict)
        else None
    )
    portable_evidence = {
        key: (portable_isolation if key == "isolation" else value)
        for key, value in evidence.items()
        if key not in {"authority_epoch", "stdout", "stderr"}
    }
    evidence_ref = store.object_put(scope, canonical(portable_evidence))
    verification = {"local_verification_id": verification_id, "local_verification_ref": evidence_ref,
                    "verified_combined_tree": evidence["combined_tree"], "delivery_outcome": outcome}
    for task in (*develops, test):
        task_id = task["task_id"]
        if task_id in closed:
            completed = {key: value for key, value in task.items() if key not in RETRY_MARKERS}
            store.put(scope, "task", task_id, {**completed, **verification, "state": "DONE", "completion_tier": "local",
                      "completion_review_ref": evidence_ref, "verified_output_ref": task["output_manifest_ref"]}, task["revision"])
        elif task["role"] == "develop" and task["state"] == "OUTPUT_READY" and outcome == "local_verified_remote_target_pending":
            store.put(scope, "task", task_id, {**task, **verification}, task["revision"])
    if closed:
        unlock_ready_tasks(store, scope)
    return store.put(scope, KIND, verification_id, {**evidence, "evidence_ref": evidence_ref, "created_at": time.time()}, None)


def local_verification_evidence_metadata(value):
    """Validate local verification evidence and normalize the host interpreter entry for portability checks."""
    if (not isinstance(value, dict)
            or value.get("isolation_mode") != "temporary_git_repository"
            or "verification_id" not in value
            or "combined_tree" not in value):
        return None
    command = value.get("command")
    if (not isinstance(command, list) or len(command) < 2
            or not isinstance(command[0], str) or not command[0].strip()):
        return None
    if command[1:4] == ["-m", "pytest", "-q"]:
        executable = "python"
    elif command[1] == "--test":
        executable = "node"
    else:
        return None
    return {**value, "command": [executable, *command[1:]]}
