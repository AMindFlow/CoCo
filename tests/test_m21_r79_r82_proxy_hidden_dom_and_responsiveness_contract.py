"""Independent Test Oracle for CoCo M21 (Beta 18): COCO-BETA-R79 through COCO-BETA-R82.

Derived strictly from `docs/specs/spike/runner-proxy-hidden-dom-and-responsiveness.md`
and public daemon, CLI harness, UI probe, design-reference, and skill contracts.

Uses real Daemon / Controller SQLite stores (with runner transport mocked only
at launch boundaries to inspect the exact forwarded environment without spawning
external launchd/worker processes), real local mock `agy` CLI binaries, real
macOS Swift WebKit `coco-ui-probe` rendering, and direct contract assertions.
No production files, docs, skills, or existing tests are modified.

Covers:
1. COCO-BETA-R79 (Track A — `controller/daemon.py`, `adapters/cli_harnesses.py`):
   - `daemon.RUNNER_ENV_ALLOWLIST` (`frozenset[str]`) contains all required base,
     upper/lowercase proxy, user identity, and CA certificate keys while strictly
     excluding secrets; `Daemon.launch_attempt` forwards allowlisted keys and
     blocks secret env vars across both `launchd` (`darwin`) and POSIX
     (`subprocess.Popen`) dispatch paths; `controller/git_push.py` keeps strict
     isolation.
   - `_run_agy_exec` omits `--effort` when `normalized_model` already carries an
     effort suffix (`gemini-4-hydrogen-high` + `high`, `claude-opus-5-5-high` +
     `high`, `gemini-4-hydrogen-xhigh` + `ultra`), while preserving M17/M18
     `--model <base> --effort <effort>` behavior for mismatched suffixes
     (`gemini-4-hydrogen-high` + `xhigh`/`ultra`) and unsuffixed base models
     (`gemini-4-hydrogen` + `high`).
   - `_run_agy_exec` non-zero exit extracts concise single-line sanitized error
     detail (preferring structured `event` error over `stderr`, redacting all
     secrets via `[REDACTED]`, total length `<= 280` chars, clean fallback when
     empty) into `adapter-outcome.json` (`reason`) and `runner._read_adapter_outcome`
     (`error`).
2. COCO-BETA-R80 (Track B — `controller/ui_probe.py`):
   - `_COLLECT_METRICS_JS` has zero backslashes and passes `node --check`.
   - Live macOS WebKit `coco-ui-probe` hard gate `H4_HIDDEN_ATTR_OVERRIDDEN`:
     triggers (`severity == "hard"`, `audit_passed is False`,
     `visual_telemetry["hidden_overridden_count"] >= 1`, `evidence_selector`
     identifying the element) for CSS-overridden empty `<div id="modal-error-box"
     class="alert" hidden>` and `<button id="reset-btn" class="btn" hidden>`;
     zero false positives with `[hidden] { display: none !important; }`, inside a
     closed `display: none` modal backdrop (or `opacity: 0`), and on non-visual
     metadata tags (`<template hidden>`, `<datalist hidden>`).
3. COCO-BETA-R81 (Track B + Track A prompt sync — `controller/design_references.py`,
   `adapters/cli_harnesses.py`):
   - `HCI_DESIGN_PHILOSOPHIES` defines `"perceived_responsiveness"`.
   - `render_design_catalogue_summary` across profiles includes perceived
     responsiveness / Doherty / immediate loading transition / avoiding redundant
     blocking fetches while preserving `DESIGN_CATALOGUE_VERSION == 1`, length
     `200..12000`, and zero demo overfitting terms.
   - UI `develop` (`quality`) prompt reflects perceived responsiveness /
     non-blocking transitions while keeping ZERO forbidden hardcoded UI
     micro-recipes.
4. COCO-BETA-R82 (Track B — `skills/SKILL.md`, `skills/roles/leader.md`, `README.md`):
   - `skills/SKILL.md` + `skills/roles/leader.md` total size `<= 22,000` bytes.
   - Zero demo overfitting terms across all skills and `README.md`.
   - `SKILL.md`, `leader.md`, and `README.md` document `H4_HIDDEN_ATTR_OVERRIDDEN`,
     preferring managed `ui_probe.views` (with `click_text`) over duplicating
     heavy manual browser E2E scripts, and preferring `wave.start` `codex`
     callback (`remote: "auto"`) over `file_signal` for Codex Desktop async wakeup.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import textwrap

import pytest

import adapters.cli_harnesses as cli_harnesses
import controller.daemon as daemon
import controller.design_references as design_references
import controller.git_push as git_push
import controller.runner as runner
import controller.ui_probe as ui_probe
from test_execution_contract import ExecutionProject, start_arguments
from test_m1_r1_home_and_launch_recovery_contract import InProcessDelivery
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    _make_executable,
    _read_jsonl,
)
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    EXPECTED_ARCHETYPES,
    FORBIDDEN_DEMO_TERMS as M15_FORBIDDEN_DEMO_TERMS,
    _sample_design_brief,
)


REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_DEMO_TERMS = (
    *M15_FORBIDDEN_DEMO_TERMS,
    "Release Inspector",
    "ResourceHub",
    "TriageDesk",
)

FORBIDDEN_HARDCODED_UI_RECIPES = (
    "never render visible native radio/checkbox circles",
    "at most 2 visible border nesting levels",
    "monospace typography for code/data payloads",
    "single focal primary CTA comfortably above the desktop 900px fold",
)

EXPECTED_BASE_ENV_KEYS = frozenset({
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "SYSTEMROOT",
})
EXPECTED_PROXY_ENV_KEYS = frozenset({
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "NODE_USE_ENV_PROXY",
    "GRPC_PROXY",
    "grpc_proxy",
})
EXPECTED_USER_ENV_KEYS = frozenset({"USER", "LOGNAME"})
EXPECTED_CA_ENV_KEYS = frozenset({
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
})
EXPECTED_RUNNER_ENV_ALLOWLIST = (
    EXPECTED_BASE_ENV_KEYS
    | EXPECTED_PROXY_ENV_KEYS
    | EXPECTED_USER_ENV_KEYS
    | EXPECTED_CA_ENV_KEYS
)
FORBIDDEN_SECRET_ENV_VALUES = {
    "OPENAI_API_KEY": "sk-proj-m21forbiddenopenai1234567890",
    "ANTHROPIC_API_KEY": "sk-ant-m21forbiddenanthropic1234567890",
    "GEMINI_API_KEY": "AIzaSyM21ForbiddenGeminiSecret123456",
    "GITHUB_TOKEN": "ghp_m21forbiddengithubtoken1234567890",
    "GH_TOKEN": "gho_m21forbiddenghtoken1234567890123",
    "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYM21SECRET",
    "UNRELATED_PRIVATE_TOKEN": "m21-unrelated-secret-must-never-forward",
}


# ---------------------------------------------------------------------------
# Independent M21 helpers
# ---------------------------------------------------------------------------


def _sample_context(
    *,
    workspace: Path,
    task_id: str,
    attempt_id: str,
    role: str,
    kind: str,
    owned_paths: list[str],
    goal: str = "Execute M21 contract task",
    delivery_mode: str = "quality",
    extra_inputs: dict | None = None,
) -> dict:
    inputs: dict = {
        "baseline_ref": "a" * 64,
        "baseline_content": "Deliver responsive, reliable software with clean contracts.",
        "delivery_mode": delivery_mode,
    }
    if extra_inputs:
        inputs.update(extra_inputs)
    return {
        "schema_version": 1,
        "project_id": "m21-contract",
        "run_id": "run-m21",
        "task_id": task_id,
        "attempt_id": attempt_id,
        "task_revision": 1,
        "task_brief_digest": "b" * 64,
        "authority_epoch": 1,
        "workspace": str(workspace),
        "role": role,
        "owned_paths": owned_paths,
        "goal": goal,
        "task_brief": {"kind": kind, "deliver_to": "local"},
        "inputs": inputs,
    }


def _run_cli_driver(
    monkeypatch,
    *,
    adapter: str,
    binary: Path,
    context: dict,
    requested_model: str,
    requested_effort: str,
    case_dir: Path,
) -> tuple[int, Path, Path]:
    resolved = cli_harnesses.resolve_cli_invocation(
        {
            "mode": "cli",
            "adapter": adapter,
            "binary": str(binary),
            "harness_family": "agy" if adapter == "agy_exec" else "codex",
        },
        requested_model=requested_model,
        requested_effort=requested_effort,
    )
    argv = resolved["argv"]
    case_dir.mkdir(parents=True, exist_ok=True)
    ctx_path = case_dir / "context.json"
    res_path = case_dir / "result.json"
    outcome_path = case_dir / "adapter-outcome.json"
    ctx_path.write_text(json.dumps(context), encoding="utf-8")
    monkeypatch.setenv("COCO_CONTEXT_PATH", str(ctx_path))
    monkeypatch.setenv("COCO_RESULT_PATH", str(res_path))
    rc = cli_harnesses.main(argv[2:])
    return rc, res_path, outcome_path


def _assert_zero_demo_overfitting(text: str, label: str) -> None:
    assert not re.search(r"\bReconcile\b", text), f"Overfitting term 'Reconcile' found in {label}"
    assert not re.search(r"\bCSV\b", text), f"Overfitting term 'CSV' found in {label}"
    for forbidden in FORBIDDEN_DEMO_TERMS:
        assert not re.search(re.escape(forbidden), text, re.IGNORECASE), (
            f"Overfitting term {forbidden!r} found in {label}"
        )


def _make_daemon_project(tmp_path: Path, name: str) -> tuple[InProcessDelivery, ExecutionProject, dict]:
    home = tmp_path / f"home-{name}"
    home.mkdir(mode=0o700)
    ws = tmp_path / f"ws-{name}"
    ws.mkdir()
    resources = tmp_path / f"resources-{name}.json"
    resources.write_text(
        json.dumps(
            {
                "g": {
                    "maxConcurrent": 2,
                    "pool": {
                        "test": [{"model": "fixture", "effort": "high", "harness": "fixture"}],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    service = InProcessDelivery(home, ws, resources)
    project = ExecutionProject(service, ws)
    invocation = {
        "mode": "cli",
        "harness_family": "fixture",
        "cwd": str(ws),
        "argv": [sys.executable, "-c", "pass"],
    }
    held = project.write("subagent.reserve", **project.reservation(project.chain(), invocation))
    started = project.write("subagent.start", **start_arguments(held))
    return service, project, started


# ---------------------------------------------------------------------------
# HTML fixtures for live `coco-ui-probe` H4_HIDDEN_ATTR_OVERRIDDEN (R80)
# ---------------------------------------------------------------------------


def _hidden_probe_page(*, extra_css: str, extra_body: str, title: str) -> str:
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
              padding: 24px;
              background: var(--bg);
              color: var(--fg);
              font-family: -apple-system, BlinkMacSystemFont, sans-serif;
              font-size: 15px;
              line-height: 1.5;
            }}
            main {{
              max-width: 760px;
              margin: 0 auto;
              padding: 24px;
              background: var(--surface);
              border: 1px solid var(--border);
              border-radius: 10px;
            }}
            .primary-cta {{
              height: 38px;
              padding: 0 18px;
              border: none;
              border-radius: 8px;
              background: var(--accent);
              color: #ffffff;
              font-weight: 600;
            }}
            {extra_css}
          </style>
        </head>
        <body>
          <main>
            <h1>Workspace Dialog</h1>
            <p>Confirm details before saving changes to the active workspace.</p>
            {extra_body}
            <div style="margin-top: 16px;">
              <button type="button" class="primary-cta">Save Changes</button>
            </div>
          </main>
        </body>
        </html>
        """
    )


# =============================================================================
# COCO-BETA-R79 (Track A): Runner Env Allowlist & `agy_exec` Effort/Error Sync
# =============================================================================


def test_r79_daemon_runner_env_allowlist_forwards_proxy_and_blocks_secrets(tmp_path, monkeypatch):
    # 1) Verify module-level `RUNNER_ENV_ALLOWLIST` constant contract.
    assert hasattr(daemon, "RUNNER_ENV_ALLOWLIST"), "controller.daemon must define module-level RUNNER_ENV_ALLOWLIST"
    allowlist = daemon.RUNNER_ENV_ALLOWLIST
    assert isinstance(allowlist, frozenset), f"RUNNER_ENV_ALLOWLIST must be frozenset[str], got {type(allowlist).__name__}"
    assert EXPECTED_RUNNER_ENV_ALLOWLIST <= allowlist, (
        f"Missing required allowlist keys: {sorted(EXPECTED_RUNNER_ENV_ALLOWLIST - allowlist)}"
    )
    assert allowlist == EXPECTED_RUNNER_ENV_ALLOWLIST, (
        f"Unexpected extra keys in RUNNER_ENV_ALLOWLIST: {sorted(allowlist - EXPECTED_RUNNER_ENV_ALLOWLIST)}"
    )
    assert allowlist.isdisjoint(FORBIDDEN_SECRET_ENV_VALUES.keys()), (
        f"Secret keys must never appear in RUNNER_ENV_ALLOWLIST: {sorted(allowlist & set(FORBIDDEN_SECRET_ENV_VALUES))}"
    )

    # 2) Populate all allowlisted proxy/CA/user/base env vars AND forbidden secrets.
    expected_forwarded = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path / "fake-home"),
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "TMPDIR": str(tmp_path / "fake-tmp"),
        "SYSTEMROOT": "/fake/systemroot",
        "HTTP_PROXY": "http://127.0.0.1:7890",
        "HTTPS_PROXY": "http://127.0.0.1:7890",
        "ALL_PROXY": "socks5://127.0.0.1:7891",
        "NO_PROXY": "localhost,127.0.0.1",
        "http_proxy": "http://127.0.0.1:7892",
        "https_proxy": "http://127.0.0.1:7892",
        "all_proxy": "socks5://127.0.0.1:7893",
        "no_proxy": "localhost,::1",
        "NODE_USE_ENV_PROXY": "1",
        "GRPC_PROXY": "http://127.0.0.1:7894",
        "grpc_proxy": "http://127.0.0.1:7895",
        "USER": "coco-runner-user",
        "LOGNAME": "coco-runner-logname",
        "SSL_CERT_FILE": "/etc/ssl/m21-custom-ca.pem",
        "SSL_CERT_DIR": "/etc/ssl/m21-certs",
        "REQUESTS_CA_BUNDLE": "/etc/ssl/m21-requests-ca.pem",
        "NODE_EXTRA_CA_CERTS": "/etc/ssl/m21-node-ca.pem",
    }
    for key, val in {**expected_forwarded, **FORBIDDEN_SECRET_ENV_VALUES}.items():
        monkeypatch.setenv(key, val)

    def _assert_forwarded_env(captured_env: dict[str, str], expected_home: Path, path_label: str) -> None:
        for key, val in expected_forwarded.items():
            assert captured_env.get(key) == val, f"[{path_label}] Missing or altered allowlisted env {key!r}: {captured_env!r}"
        assert isinstance(captured_env.get("COCO_TOKEN"), str) and captured_env["COCO_TOKEN"].strip(), (
            f"[{path_label}] Expected worker COCO_TOKEN in launched env"
        )
        assert captured_env.get("COCO_HOME") == str(expected_home.resolve()), (
            f"[{path_label}] Expected COCO_HOME={expected_home.resolve()}, got {captured_env.get('COCO_HOME')!r}"
        )
        for secret_key, secret_val in FORBIDDEN_SECRET_ENV_VALUES.items():
            assert secret_key not in captured_env, f"[{path_label}] Secret key {secret_key!r} leaked into runner env"
            assert all(secret_val not in str(v) for v in captured_env.values()), (
                f"[{path_label}] Secret value for {secret_key!r} leaked into runner env"
            )
        allowed_keys = set(expected_forwarded) | {"COCO_TOKEN", "COCO_HOME"}
        unexpected = set(captured_env) - allowed_keys
        assert not unexpected, f"[{path_label}] Unexpected env keys forwarded to runner: {sorted(unexpected)}"

    # 3) Exercise `Daemon.launch_attempt` on the macOS `launchd` path (`macos_runner.launch` mocked).
    darwin_service, _, darwin_started = _make_daemon_project(tmp_path, "darwin")
    try:
        captured_launchd_envs: list[dict[str, str]] = []

        def fake_prepare(folder, argv, write_json, *, controller_binding):
            return {"label": f"org.coco.runner.{folder.name}", "target": f"gui/501/org.coco.runner.{folder.name}"}

        def fake_launch(folder, intent_obj, env):
            captured_launchd_envs.append(dict(env))

        with monkeypatch.context() as mp:
            mp.setattr(daemon.sys, "platform", "darwin")
            mp.setattr(daemon.macos_runner, "prepare", fake_prepare)
            mp.setattr(daemon.macos_runner, "launch", fake_launch)
            asyncio.run(darwin_service.daemon.launch_attempt(darwin_started))

        assert len(captured_launchd_envs) == 1, f"Expected 1 launchd invocation, got {len(captured_launchd_envs)}"
        _assert_forwarded_env(captured_launchd_envs[0], darwin_service.home, "darwin/launchd")
    finally:
        darwin_service.close()

    # 4) Exercise `Daemon.launch_attempt` on the POSIX `subprocess.Popen` path (mocked).
    posix_service, _, posix_started = _make_daemon_project(tmp_path, "posix")
    try:
        captured_posix_envs: list[dict[str, str]] = []

        class _DummyProc:
            def poll(self):
                return 0

        def fake_popen(argv, *, env=None, **kwargs):
            captured_posix_envs.append(dict(env or {}))
            return _DummyProc()

        with monkeypatch.context() as mp:
            mp.setattr(daemon.sys, "platform", "linux")
            mp.setattr(daemon.subprocess, "Popen", fake_popen)
            asyncio.run(posix_service.daemon.launch_attempt(posix_started))

        assert len(captured_posix_envs) == 1, f"Expected 1 POSIX Popen invocation, got {len(captured_posix_envs)}"
        _assert_forwarded_env(captured_posix_envs[0], posix_service.home, "posix/Popen")
    finally:
        posix_service.close()

    # 5) `controller/git_push.py` maintains its strictly isolated environment (no proxy/CA/user/secrets).
    git_env = git_push._git_environment()
    for key in (
        EXPECTED_PROXY_ENV_KEYS
        | EXPECTED_USER_ENV_KEYS
        | EXPECTED_CA_ENV_KEYS
        | set(FORBIDDEN_SECRET_ENV_VALUES)
    ):
        assert key not in git_env, f"git_push._git_environment must remain strictly isolated; found {key!r}"


def test_r79_agy_exec_effort_suffix_dedup_and_sanitized_error_detail(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cli_harnesses,
        "_put_object",
        lambda _ctx, content: hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )
    monkeypatch.setattr(cli_harnesses, "_fetch_oracle", lambda _ctx: None)

    ws = tmp_path / "ws-agy-r79"
    ws.mkdir()
    ctx = _sample_context(
        workspace=ws,
        task_id="t-oracle",
        attempt_id="att-r79-agy",
        role="test",
        kind="analysis",
        owned_paths=[],
    )

    # 1) Effort-suffix deduplication & M17/M18 compatibility.
    argv_log = tmp_path / "agy-argv-r79.jsonl"
    mock_ok_agy = _make_executable(
        tmp_path / "bin-r79-ok" / "agy",
        f"""
import json, sys
from pathlib import Path
with Path({str(argv_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': sys.argv[1:]}}) + '\\n')
print(json.dumps({{'event': 'result', 'result': {{'status': 'SUCCESS', 'response': 'Effort dedup OK'}}}}))
""",
    )

    cases = (
        # (requested_model, requested_effort, expected_model, expected_effort_or_none)
        ("gemini-4-hydrogen-high", "high", "gemini-4-hydrogen-high", None),
        ("claude-opus-5-5-high", "high", "claude-opus-5-5-high", None),
        ("gemini-4-hydrogen-xhigh", "ultra", "gemini-4-hydrogen-xhigh", None),
        ("gemini-4-hydrogen-high", "xhigh", "gemini-4-hydrogen", "xhigh"),
        ("gemini-4-hydrogen-high", "ultra", "gemini-4-hydrogen", "xhigh"),
        ("gemini-4-hydrogen", "high", "gemini-4-hydrogen", "high"),
    )
    for idx, (req_model, req_effort, _, _) in enumerate(cases):
        rc, res_p, out_p = _run_cli_driver(
            monkeypatch,
            adapter="agy_exec",
            binary=mock_ok_agy,
            context=ctx,
            requested_model=req_model,
            requested_effort=req_effort,
            case_dir=tmp_path / f"case-r79-dedup-{idx}",
        )
        assert rc == 0 and res_p.is_file() and not out_p.exists(), (
            req_model,
            req_effort,
            out_p.read_text(encoding="utf-8") if out_p.exists() else rc,
        )

    calls = _read_jsonl(argv_log)
    assert len(calls) == len(cases), calls
    for call, (req_model, req_effort, exp_model, exp_effort) in zip(calls, cases, strict=True):
        args = call["argv"]
        p_idx = args.index("-p")
        flags = args[:p_idx]
        assert "--model" in flags and flags[flags.index("--model") + 1] == exp_model, (
            req_model,
            req_effort,
            flags,
        )
        if exp_effort is None:
            assert "--effort" not in flags, (
                f"Expected NO --effort when model {exp_model!r} already carries effort suffix; got flags={flags!r}"
            )
        else:
            assert "--effort" in flags and flags[flags.index("--effort") + 1] == exp_effort, (
                f"Expected --effort {exp_effort!r} for ({req_model!r}, {req_effort!r}); got flags={flags!r}"
            )

    # 2a) Non-zero exit with multiline stderr + synthetic API key & proxy credentials -> concise sanitized summary.
    raw_api_key = "sk-proj-syntheticsecret1234567890"
    raw_proxy_cred = "user:pass@proxy.local:8080"
    mock_stderr_fail = _make_executable(
        tmp_path / "bin-r79-stderr-fail" / "agy",
        f"""
import sys
sys.stderr.write(
    "Upstream tunnel error via http://{raw_proxy_cred} with api_key={raw_api_key} "
    + ("overflow-detail " * 40)
    + "\\nSecondary traceback line must not break single-line summary\\n"
)
raise SystemExit(1)
""",
    )
    stderr_case_dir = tmp_path / "case-r79-stderr-fail"
    rc_err, res_err, out_err = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_stderr_fail,
        context=ctx,
        requested_model="gemini-4-hydrogen-high",
        requested_effort="high",
        case_dir=stderr_case_dir,
    )
    assert rc_err == 1 and not res_err.exists() and out_err.is_file(), (rc_err, out_err)
    stderr_outcome = json.loads(out_err.read_text(encoding="utf-8"))
    stderr_reason = stderr_outcome.get("reason") or ""
    assert stderr_reason.startswith("agy_exec exited with status 1: "), stderr_outcome
    assert "\n" not in stderr_reason and "\r" not in stderr_reason, stderr_reason
    assert len(stderr_reason) <= 280, (len(stderr_reason), stderr_reason)
    assert "Upstream tunnel error" in stderr_reason, stderr_reason
    assert "[REDACTED]" in stderr_reason, stderr_reason
    for leaked in (raw_api_key, "user:pass", "pass@proxy.local"):
        assert leaked not in stderr_reason, (leaked, stderr_reason)
        assert leaked not in json.dumps(stderr_outcome), (leaked, stderr_outcome)

    # Verify runner maps `adapter-outcome.json` `reason` into `error` for `exit.json` / `subagent.status`.
    runner_outcome = runner._read_adapter_outcome(stderr_case_dir, {"adapter": "agy_exec"})
    assert isinstance(runner_outcome, dict), runner_outcome
    runner_err = runner_outcome.get("error") or ""
    assert runner_err.startswith("agy_exec exited with status 1: "), runner_outcome
    assert len(runner_err) <= 280 and "[REDACTED]" in runner_err, runner_outcome
    assert raw_api_key not in runner_err and "user:pass" not in runner_err, runner_outcome

    # 2b) Non-zero exit with structured JSON event error AND stderr -> prioritizes sanitized event error.
    raw_event_secret = "sk-proj-eventsynthetic9876543210"
    raw_bearer_secret = "m21-bearer-synthetic-token-abcdef"
    mock_event_fail = _make_executable(
        tmp_path / "bin-r79-event-fail" / "agy",
        f"""
import json, sys
print(json.dumps({{
    "event": "result",
    "result": {{
        "status": "ERROR",
        "error": {{
            "code": "UPSTREAM_CONNECT",
            "message": "Event handshake failure with Bearer {raw_bearer_secret} and api_key={raw_event_secret}"
        }}
    }}
}}))
sys.stderr.write("Fallback stderr text that should not shadow structured event error\\n")
raise SystemExit(1)
""",
    )
    event_case_dir = tmp_path / "case-r79-event-fail"
    rc_ev, res_ev, out_ev = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_event_fail,
        context=ctx,
        requested_model="gemini-4-hydrogen-high",
        requested_effort="high",
        case_dir=event_case_dir,
    )
    assert rc_ev == 1 and not res_ev.exists() and out_ev.is_file(), (rc_ev, out_ev)
    event_outcome = json.loads(out_ev.read_text(encoding="utf-8"))
    event_reason = event_outcome.get("reason") or ""
    assert event_reason.startswith("agy_exec exited with status 1: "), event_outcome
    assert "\n" not in event_reason and "\r" not in event_reason, event_reason
    assert len(event_reason) <= 280, (len(event_reason), event_reason)
    assert "Event handshake failure" in event_reason, event_reason
    assert "Fallback stderr text" not in event_reason, event_reason
    assert "[REDACTED]" in event_reason, event_reason
    for leaked in (raw_event_secret, raw_bearer_secret):
        assert leaked not in event_reason, (leaked, event_reason)
        assert leaked not in json.dumps(event_outcome), (leaked, event_outcome)

    # 2c) Non-zero exit with empty stderr & no JSON event -> clean status-only fallback.
    mock_silent_fail = _make_executable(
        tmp_path / "bin-r79-silent-fail" / "agy",
        "raise SystemExit(2)\n",
    )
    rc_sil, res_sil, out_sil = _run_cli_driver(
        monkeypatch,
        adapter="agy_exec",
        binary=mock_silent_fail,
        context=ctx,
        requested_model="gemini-4-hydrogen-high",
        requested_effort="high",
        case_dir=tmp_path / "case-r79-silent-fail",
    )
    assert rc_sil == 2 and not res_sil.exists() and out_sil.is_file()
    silent_outcome = json.loads(out_sil.read_text(encoding="utf-8"))
    assert silent_outcome.get("reason") == "agy_exec exited with status 2", silent_outcome


# =============================================================================
# COCO-BETA-R80 (Track B): `H4_HIDDEN_ATTR_OVERRIDDEN` Hard Defect Gate
# =============================================================================


def test_r80_ui_probe_h4_hidden_attr_overridden_hard_gate(tmp_path):
    # 1) Static JS hygiene check on `_COLLECT_METRICS_JS`.
    assert "\\" not in ui_probe._COLLECT_METRICS_JS, "_COLLECT_METRICS_JS must remain strictly backslash-free"
    if node_bin := shutil.which("node"):
        js_file = tmp_path / "collect_metrics_m21.js"
        js_file.write_text(ui_probe._COLLECT_METRICS_JS, encoding="utf-8")
        chk = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True, timeout=15, check=False)
        assert chk.returncode == 0, chk.stderr

    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit verification")

    def _run_case(filename: str, html: str) -> dict:
        html_path = tmp_path / filename
        html_path.write_text(html, encoding="utf-8")
        rc, res = ui_probe.run_probe(["--html", str(html_path), "--viewport", "1440x900", "--audit"])
        assert rc == 0 and res["ok"] is True, (filename, rc, res)
        return res

    def _find_h4_signal(res: dict) -> dict | None:
        signals = ((res.get("audit") or {}).get("ergonomics") or {}).get("signals") or []
        for sig in signals:
            if isinstance(sig, dict) and sig.get("id") == "H4_HIDDEN_ATTR_OVERRIDDEN":
                return sig
        return None

    # Case 1: Empty `<div id="modal-error-box" class="alert" hidden></div>` exposed by `.alert { display: flex; padding: 12px; }`.
    res_alert = _run_case(
        "r80-hidden-alert-exposed.html",
        _hidden_probe_page(
            title="Hidden Alert Overridden",
            extra_css=".alert { display: flex; padding: 12px; border: 1px solid #fca5a5; background: #fef2f2; }",
            extra_body='<div id="modal-error-box" class="alert" hidden></div>',
        ),
    )
    h4_alert = _find_h4_signal(res_alert)
    assert h4_alert is not None, f"Expected H4_HIDDEN_ATTR_OVERRIDDEN signal, got {res_alert.get('audit')!r}"
    assert h4_alert.get("severity") == "hard", h4_alert
    assert "#modal-error-box" in str(h4_alert.get("evidence_selector") or ""), h4_alert
    assert "#modal-error-box" in str(h4_alert.get("message") or ""), h4_alert
    assert res_alert.get("audit_passed") is False, res_alert
    assert any("H4_HIDDEN_ATTR_OVERRIDDEN" in issue for issue in (res_alert.get("audit_issues") or [])), (
        res_alert.get("audit_issues")
    )
    tel_alert = ((res_alert.get("audit") or {}).get("ergonomics") or {}).get("visual_telemetry") or {}
    assert isinstance(tel_alert.get("hidden_overridden_count"), int) and tel_alert["hidden_overridden_count"] >= 1, (
        tel_alert
    )

    # Case 2: `<button id="reset-btn" class="btn" hidden>Reset</button>` exposed by `.btn { display: inline-flex; ... }`.
    res_btn = _run_case(
        "r80-hidden-btn-exposed.html",
        _hidden_probe_page(
            title="Hidden Button Overridden",
            extra_css=".btn { display: inline-flex; align-items: center; height: 32px; padding: 0 10px; border: 1px solid #cbd5e1; }",
            extra_body='<button id="reset-btn" type="button" class="btn" hidden>Reset</button>',
        ),
    )
    h4_btn = _find_h4_signal(res_btn)
    assert h4_btn is not None, f"Expected H4_HIDDEN_ATTR_OVERRIDDEN for hidden button, got {res_btn.get('audit')!r}"
    assert h4_btn.get("severity") == "hard", h4_btn
    assert "#reset-btn" in str(h4_btn.get("evidence_selector") or ""), h4_btn
    assert res_btn.get("audit_passed") is False, res_btn
    assert any("H4_HIDDEN_ATTR_OVERRIDDEN" in issue for issue in (res_btn.get("audit_issues") or [])), (
        res_btn.get("audit_issues")
    )
    tel_btn = ((res_btn.get("audit") or {}).get("ergonomics") or {}).get("visual_telemetry") or {}
    assert isinstance(tel_btn.get("hidden_overridden_count"), int) and tel_btn["hidden_overridden_count"] >= 1, (
        tel_btn
    )

    # Case 3: Same modal alert page WITH `[hidden] { display: none !important; }` -> clean PASS, count == 0.
    res_fixed = _run_case(
        "r80-hidden-fixed.html",
        _hidden_probe_page(
            title="Hidden Properly Enforced",
            extra_css=(
                "[hidden] { display: none !important; }\n"
                ".alert { display: flex; padding: 12px; border: 1px solid #fca5a5; background: #fef2f2; }"
            ),
            extra_body='<div id="modal-error-box" class="alert" hidden></div>',
        ),
    )
    assert _find_h4_signal(res_fixed) is None, res_fixed.get("audit")
    assert res_fixed.get("audit_passed") is True, res_fixed.get("audit_issues")
    tel_fixed = ((res_fixed.get("audit") or {}).get("ergonomics") or {}).get("visual_telemetry") or {}
    assert tel_fixed.get("hidden_overridden_count") == 0, tel_fixed

    # Case 4: Closed modal backdrop (`.backdrop[hidden] { display: none; }`) containing inner `.alert[hidden]`
    #         (plus an `opacity: 0` hidden alert) -> MUST NOT false-positive because rendered area is 0x0 / invisible.
    res_backdrop = _run_case(
        "r80-closed-backdrop-inner-hidden.html",
        _hidden_probe_page(
            title="Closed Modal Backdrop",
            extra_css=(
                ".backdrop { position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; }\n"
                ".backdrop[hidden] { display: none; }\n"
                ".alert { display: flex; padding: 12px; border: 1px solid #fca5a5; }\n"
                ".faded { opacity: 0; }"
            ),
            extra_body=(
                '<div id="edit-backdrop" class="backdrop" hidden>'
                '  <div class="dialog"><div id="inner-err" class="alert" hidden></div></div>'
                '</div>'
                '<div id="faded-err" class="alert faded" hidden></div>'
            ),
        ),
    )
    assert _find_h4_signal(res_backdrop) is None, res_backdrop.get("audit")
    assert res_backdrop.get("audit_passed") is True, res_backdrop.get("audit_issues")
    tel_backdrop = ((res_backdrop.get("audit") or {}).get("ergonomics") or {}).get("visual_telemetry") or {}
    assert tel_backdrop.get("hidden_overridden_count") == 0, tel_backdrop

    # Case 5: Non-visual metadata tags (`<template hidden>`, `<datalist hidden>`) -> MUST NOT false-positive,
    #         even if CSS assigns them a non-none display box.
    res_meta = _run_case(
        "r80-metadata-hidden-tags.html",
        _hidden_probe_page(
            title="Hidden Metadata Tags",
            extra_css="template, datalist { display: block; width: 80px; height: 24px; }",
            extra_body=(
                '<template id="row-tpl" hidden><div class="tpl-row">Template Row</div></template>'
                '<datalist id="tag-opts" hidden><option value="alpha"></option></datalist>'
            ),
        ),
    )
    assert _find_h4_signal(res_meta) is None, res_meta.get("audit")
    assert res_meta.get("audit_passed") is True, res_meta.get("audit_issues")
    tel_meta = ((res_meta.get("audit") or {}).get("ergonomics") or {}).get("visual_telemetry") or {}
    assert tel_meta.get("hidden_overridden_count") == 0, tel_meta


# =============================================================================
# COCO-BETA-R81 (Track B + Track A prompt sync): Perceived Responsiveness
# =============================================================================


def test_r81_perceived_responsiveness_philosophy_catalogue_and_prompt(tmp_path):
    # 1) `controller/design_references.py` compatibility invariants + `perceived_responsiveness`.
    assert design_references.DESIGN_CATALOGUE_VERSION == 1
    assert set(design_references.LAYOUT_ARCHETYPES) == EXPECTED_ARCHETYPES
    assert len(design_references.LAYOUT_ARCHETYPES) == 8
    assert design_references.DESIGN_PHILOSOPHY_PROFILES == (
        "auto",
        "tactile_glass",
        "editorial_craft",
        "neutral_utility",
        "none",
    )
    assert design_references.DESIGN_PHILOSOPHY_GUIDANCE["none"] == ""

    assert "perceived_responsiveness" in design_references.HCI_DESIGN_PHILOSOPHIES, (
        "HCI_DESIGN_PHILOSOPHIES must define `perceived_responsiveness`"
    )
    pr_entry = design_references.HCI_DESIGN_PHILOSOPHIES["perceived_responsiveness"]
    assert isinstance(pr_entry, str) and len(pr_entry.strip()) >= 40, pr_entry

    def _assert_perceived_responsiveness_philosophy(text: str, label: str) -> None:
        assert re.search(r"(?i)(perceived\s+responsiveness|doherty)", text), (
            f"Missing perceived responsiveness / Doherty threshold philosophy in {label}:\n{text}"
        )
        assert re.search(
            r"(?i)(immediate(?:ly)?|instant(?:ly)?|non[- ]blocking).{0,90}(loading|placeholder|transition|frame|shell|feedback|view|state)",
            text,
        ), f"Missing immediate loading / non-blocking transition guidance in {label}:\n{text}"
        assert re.search(
            r"(?i)(stale|old|previous|freez|frozen|block(?:ed|ing)?|hang|wait(?:ing)?).{0,80}(canvas|view|screen|ui|async|request|fetch|response)",
            text,
        ), f"Missing non-freezing stale-canvas / async wait principle in {label}:\n{text}"
        assert re.search(
            r"(?i)(duplicate|redundant|repeated|serial|sequential|waterfall).{0,50}(fetch|request|round[- ]?trip|pull|call|wait)",
            text,
        ), f"Missing avoidance of duplicate/redundant blocking fetches in {label}:\n{text}"

    for profile in ("auto", "tactile_glass", "neutral_utility", "editorial_craft", "none"):
        summary = design_references.render_design_catalogue_summary(design_profile=profile)
        assert 200 <= len(summary) <= 12000, (profile, len(summary))
        _assert_zero_demo_overfitting(summary, f"design_catalogue({profile})")
        _assert_perceived_responsiveness_philosophy(summary, f"design_catalogue({profile})")

    # 2) `adapters/cli_harnesses.py` UI `develop` (`quality`) prompt integrates perceived responsiveness
    #    pure philosophy with ZERO forbidden hardcoded UI micro-recipes.
    for label, brief_archetype in (
        ("workbench", "workbench"),
        ("data_table", "data_table"),
        ("dashboard_grid", "dashboard_grid"),
        ("no_brief", None),
    ):
        extra: dict = {}
        if brief_archetype is not None:
            brief = _sample_design_brief(include_tokens=True)
            brief["layout_archetype"] = brief_archetype
            extra["oracle_design_brief"] = brief
        dev_ctx = _sample_context(
            workspace=tmp_path,
            task_id="dev-ui",
            attempt_id=f"att-r81-ui-{label}",
            role="develop",
            kind="change",
            owned_paths=["public/index.html", "public/app.mjs"],
            delivery_mode="quality",
            extra_inputs=extra,
        )
        dev_prompt = cli_harnesses._build_prompt(dev_ctx, "# Frozen Oracle\nInteractive UI contract.")
        for forbidden_recipe in FORBIDDEN_HARDCODED_UI_RECIPES:
            assert forbidden_recipe not in dev_prompt, (
                f"Forbidden hardcoded micro-recipe {forbidden_recipe!r} reappeared in UI develop ({label}) prompt"
            )
        _assert_zero_demo_overfitting(dev_prompt, f"UI develop ({label}) prompt")
        assert re.search(
            r"(?i)(perceived\s+responsiveness|doherty|non[- ]blocking\s+(?:view\s+|async\s+)?transition|immediate(?:ly)?\s+(?:loading|transition|frame|shell))",
            dev_prompt,
        ), f"UI develop ({label}) prompt must mention perceived responsiveness / immediate loading transition:\n{dev_prompt}"
        assert re.search(
            r"(?i)(loading|placeholder|non[- ]blocking|stale\s+(?:canvas|view)|redundant.{0,35}(?:fetch|request)|immediate.{0,45}(?:transition|loading|feedback))",
            dev_prompt,
        ), f"UI develop ({label}) prompt must articulate immediate non-blocking loading/transition feedback:\n{dev_prompt}"

    # Pure backend `develop` task stays free of UI craftsmanship prompt guidance.
    backend_ctx = _sample_context(
        workspace=tmp_path,
        task_id="dev-server",
        attempt_id="att-r81-backend",
        role="develop",
        kind="change",
        owned_paths=["src/server/api.mjs"],
        delivery_mode="quality",
    )
    backend_prompt = cli_harnesses._build_prompt(backend_ctx, "# Frozen Oracle\nBackend API contract.")
    assert "Product Craftsmanship" not in backend_prompt
    assert "Backend & Service Craftsmanship" in backend_prompt


# =============================================================================
# COCO-BETA-R82 (Track B): Skills & README Managed Probe + Codex Callback Guide
# =============================================================================


def test_r82_skills_and_readme_managed_probe_and_codex_callback_guidance():
    skills_dir = REPO_ROOT / "skills"
    skill_path = skills_dir / "SKILL.md"
    leader_path = skills_dir / "roles" / "leader.md"
    readme_path = REPO_ROOT / "README.md"

    # 1) Compaction budget: `skills/SKILL.md` + `skills/roles/leader.md` <= 22,000 bytes.
    combined_bytes = len(skill_path.read_bytes()) + len(leader_path.read_bytes())
    assert combined_bytes <= 22_000, (
        f"Expected skills/SKILL.md + skills/roles/leader.md <= 22,000 B, got {combined_bytes} B"
    )

    skill_md = skill_path.read_text(encoding="utf-8")
    leader_md = leader_path.read_text(encoding="utf-8")
    readme_md = readme_path.read_text(encoding="utf-8")

    # 2) Zero demo overfitting terms across all skill markdown files and `README.md`.
    all_docs: dict[str, str] = {"README.md": readme_md}
    for md_path in sorted(skills_dir.rglob("*.md")):
        all_docs[str(md_path.relative_to(REPO_ROOT))] = md_path.read_text(encoding="utf-8")
    for rel_path, content in all_docs.items():
        _assert_zero_demo_overfitting(content, rel_path)

    # 3) M21 low-friction guidance in `skills/SKILL.md`, `skills/roles/leader.md`, and `README.md`.
    for label, content in (
        ("skills/SKILL.md", skill_md),
        ("skills/roles/leader.md", leader_md),
        ("README.md", readme_md),
    ):
        # (a) `H4_HIDDEN_ATTR_OVERRIDDEN` + managed `ui_probe.views` (`click_text`) instead of duplicating manual browser E2E scripts.
        assert "H4_HIDDEN_ATTR_OVERRIDDEN" in content, f"Expected H4_HIDDEN_ATTR_OVERRIDDEN in {label}"
        assert "ui_probe.views" in content, f"Expected ui_probe.views guidance in {label}"
        assert "click_text" in content, f"Expected click_text view-probe guidance in {label}"
        assert re.search(
            r"(?i)(手工.{0,14}(?:浏览器|E2E)|重复.{0,18}(?:浏览器|E2E)|免.{0,12}手工.{0,12}E2E|manual.{0,22}(?:browser|E2E)|duplicat.{0,26}(?:browser|E2E))",
            content,
        ), f"Expected guidance against duplicating manual browser E2E scripts outside managed ui_probe.views in {label}"

        # (b) Prefer `wave.start` `codex` callback (`remote: "auto"`) / `codex queue` over `file_signal` for Codex Desktop async wakeup.
        assert "wave.start" in content, f"Expected wave.start async wakeup reference in {label}"
        assert re.search(r'remote["\']?\s*:\s*["\']auto["\']', content), (
            f"Expected Codex callback `remote: \"auto\"` guidance in {label}"
        )
        assert re.search(r"(?i)codex\s+queue", content), f"Expected `codex queue` in-place wakeup mention in {label}"
        assert "file_signal" in content, f"Expected `file_signal` contrast/boundary guidance in {label}"
        assert re.search(
            r"(?i)(codex.{0,140}file_signal|file_signal.{0,140}(?:COCO_HOME|signal_path|codex))",
            content,
        ), f"Expected Codex callback preference / `file_signal` boundary guidance in {label}"

    # 4) Preserve critical historical anchors in `skills/SKILL.md` and `skills/roles/leader.md`.
    for label, content in (("skills/SKILL.md", skill_md), ("skills/roles/leader.md", leader_md)):
        for anchor in (
            "managit",
            "docs/specs/spike/",
            "response_shape",
            "task.retry",
            "live_progress",
            "coco-ui-mock-preview",
        ):
            assert anchor in content, f"Historical anchor {anchor!r} must be preserved in {label}"
