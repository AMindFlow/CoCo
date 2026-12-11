"""M14 (Beta 11) cross-family review hardening regression suite.

Covers all P2/P3 defects identified during independent cross-family reviews of
commit `11325550b1344ad59b70a1211dee46535f6b2450`:
1. `controller/ui_probe.py`:
   - Hidden `opacity: 0` ancestors do not trigger `H2_OCCLUDED_CTA`.
   - `H5_RENDER_LEAK` exempts `<code>`/`<pre>`/`<kbd>`/`<samp>`,
     `data-coco-allow-literal-tokens`, and invisible containers while still
     catching visible prose leaks.
2. `controller/local_verification.py`:
   - `ui_probe.audit=False` with `strict_ergonomics=True` still enforces
     `audit_passed` (`VERIFICATION_UI_PROBE_FAILED`).
   - `ui_probe.server` rejects colliding `port_env == host_env`, reserved or
     sensitive env names, and whitespace/control characters in `ready_path`/`path`.
   - `_suspect_develops` strips `http://127.0.0.1:<port>/` prefixes and maps
     `server.argv` script paths when server startup fails.
   - `_run_ui_probe` normalizes `result["target"]` to `server.path` even on
     spawn `OSError`.
3. `controller/context.py`, `controller/command_contracts.py`, `controller/core.py`:
   - `project_delivery_mode` and `task.context` handle `policy=None` and legacy
     projects storing `delivery_mode` only under `project["policy"]`.
4. `controller/intent.py`:
   - `project.brief` handles attempts with `ended_at=None` or boolean timestamps
     without `TypeError`.
5. `controller/architect.py`:
   - `validate_oracle_design` rejects untrimmed IDs and returns non-mutating
     copies with trimmed reference lists.
   - `build_architect_prompt` validates `delivery_mode` strictly.
"""

from copy import deepcopy
import io
import os
import shutil
import signal
import subprocess
import sys
from threading import Event, Thread
import time

import pytest

from controller import local_verification, ui_probe
from controller.architect import build_architect_prompt, validate_oracle_design
from controller.command_contracts import project_delivery_mode
from controller.errors import DeliveryError
from test_controller_contract import ControllerFixture, task
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    _MultiNodeDelivery,
)
from test_m14_r48_r51_world_knowledge_design_and_pruned_qa_contract import (
    ANTI_ERGONOMIC_HTML,
    NODE_CORE_ONLY_TEST,
)


# ---------------------------------------------------------------------------
# 1. controller/ui_probe.py: opacity:0 ancestor & H5_RENDER_LEAK exemptions
# ---------------------------------------------------------------------------


def test_ui_probe_opacity_zero_ancestor_not_occluded_and_h5_code_exempt(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    clean_code_html = tmp_path / "code-and-hidden-drawer.html"
    clean_code_html.write_text(
        """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Workbench Docs</title>
<style>
  body { margin: 0; font-family: system-ui, sans-serif; color: #111827; background: #ffffff; padding: 24px; }
  .card { max-width: 720px; border: 1px solid #d1d5db; border-radius: 10px; padding: 16px; }
  .hidden-drawer { position: fixed; inset: 0; opacity: 0; pointer-events: none; z-index: 1; }
  .overlay-bar { position: fixed; top: 16px; left: 16px; width: 220px; height: 48px; background: #1d4ed8; color: #fff; z-index: 10; display: flex; align-items: center; padding: 0 12px; }
  .btn { padding: 10px 18px; min-height: 40px; border-radius: 8px; border: 0; background: #1d4ed8; color: #fff; font-size: 14px; }
  @media (min-width: 99999px) { select { height: 14px; } }
</style>
</head>
<body>
  <div class="overlay-bar">Active Header</div>
  <div class="hidden-drawer">
    <button type="button" style="position: fixed; top: 16px; left: 16px; width: 200px; height: 44px;">Hidden CTA</button>
  </div>
  <main class="card" style="margin-top: 72px;">
    <h1>Formula Reference</h1>
    <p>Missing values serialize as <code>undefined</code> or <pre>NaN</pre> in JS docs.</p>
    <p>Inline identifiers like undefined<span>Value</span> and un<code>x</code>defined are valid.</p>
    <p data-coco-allow-literal-tokens>Literal preview token: [object Object] / undefined</p>
    <div style="opacity: 0;">Hidden leak token: undefined NaN [object Object]</div>
    <label for="expr">Expression</label>
    <input id="expr" type="text" value="100 + 25" style="min-height:36px;padding:6px 10px;" />
    <label for="preset">Preset</label>
    <select id="preset"><option>Standard</option></select>
    <label style="display:inline-flex;align-items:center;min-height:32px;gap:6px;"><input type="checkbox" checked style="appearance:none;-webkit-appearance:none;width:14px;height:14px;border:1px solid #333;" /> Enable custom preview</label>
    <button type="submit" class="btn">Evaluate</button>
  </main>
</body>
</html>
""",
        encoding="utf-8",
    )
    rc, res = ui_probe.run_probe([
        "--html",
        str(clean_code_html),
        "--viewports",
        "1440x900",
        "--audit",
        "--strict-ergonomics",
        "--out",
        str(tmp_path / "out-clean"),
    ])
    assert rc == 0, res
    assert res["ok"] is True and res["audit_passed"] is True, res
    sig_ids = {s["id"] for s in res["viewports"][0]["audit"]["ergonomics"]["signals"]}
    assert "H2_OCCLUDED_CTA" not in sig_ids, sig_ids
    assert "H3_SMALL_TARGET" not in sig_ids, sig_ids
    assert "H5_RENDER_LEAK" not in sig_ids, sig_ids

    # Negative H3 cases: tiny custom button, author-shrunk native select, mismatched label[for] checkbox, and custom tiny range inside large label.
    for slug, extra_ctrl in (
        ("tiny-btn", '<button type="button" id="tiny-act" style="width:16px;height:16px;padding:0;font-size:10px;">x</button>'),
        ("author-select", '<label for="s-tiny">Pick</label><select id="s-tiny" style="height:16px;width:120px;"><option>A</option></select>'),
        ("logical-select", '<label for="s-log">Pick</label><select id="s-log" style="block-size:16px;inline-size:120px;"><option>A</option></select>'),
        ("wrong-label-cb", '<label for="i1" style="display:inline-flex;min-height:32px;"><input id="cb-orphan" type="checkbox" style="appearance:none;-webkit-appearance:none;width:14px;height:14px;border:1px solid #333;" /> Misbound</label>'),
        ("dup-id-cb", '<label for="dup-x" style="display:inline-flex;min-height:32px;">Bound to first</label><input id="dup-x" value="ok" style="height:36px" /><input id="dup-x" type="checkbox" aria-label="Second dup" style="appearance:none;-webkit-appearance:none;width:14px;height:14px;border:1px solid #333;" />'),
        ("custom-range", '<label style="display:inline-flex;min-height:36px;"><input type="range" style="appearance:none;-webkit-appearance:none;width:120px;height:12px;" /> Scale</label>'),
    ):
        neg_html = tmp_path / f"{slug}.html"
        neg_html.write_text(
            f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>{slug}</title></head>
<body style="color:#111;background:#fff;padding:24px;font-family:sans-serif;">
  <main>
    <label for="i1">A</label><input id="i1" value="x" style="height:36px" />
    <label for="i2">B</label><input id="i2" value="y" style="height:36px" />
    <label for="i3">C</label><input id="i3" value="z" style="height:36px" />
    {extra_ctrl}
    <button type="submit" style="min-height:40px;padding:8px 18px;background:#1d4ed8;color:#fff;border:0;">Submit</button>
  </main>
</body>
</html>
""",
            encoding="utf-8",
        )
        rc_tb, res_tb = ui_probe.run_probe([
            "--html", str(neg_html), "--viewports", "1440x900", "--audit", "--strict-ergonomics",
            "--out", str(tmp_path / f"out-{slug}"),
        ])
        assert rc_tb == 0 and res_tb["audit_passed"] is False, (slug, res_tb)
        tb_sigs = {s["id"] for s in res_tb["viewports"][0]["audit"]["ergonomics"]["signals"]}
        assert "H3_SMALL_TARGET" in tb_sigs, (slug, tb_sigs)

    # Visible prose leak must still fail H5_RENDER_LEAK.
    prose_leak_html = tmp_path / "prose-leak.html"
    prose_leak_html.write_text(
        """<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><title>Leak</title></head>
<body style="color:#111;background:#fff;padding:24px;font-family:sans-serif;">
  <main><h1>Balance</h1><p>Total amount: undefined</p></main>
</body>
</html>
""",
        encoding="utf-8",
    )
    rc2, res2 = ui_probe.run_probe([
        "--html",
        str(prose_leak_html),
        "--viewports",
        "1440x900",
        "--audit",
        "--out",
        str(tmp_path / "out-leak"),
    ])
    assert rc2 == 0, res2
    assert res2["ok"] is True and res2["audit_passed"] is False, res2
    sig_ids2 = {s["id"] for s in res2["viewports"][0]["audit"]["ergonomics"]["signals"]}
    assert "H5_RENDER_LEAK" in sig_ids2, sig_ids2

    # Split inline leaks (`un<span>defined</span>` and `[object <span>Object]</span>`) must still be caught.
    for slug, snippet in (
        ("inline-undef", "<p>Total: un<span>defined</span></p>"),
        ("inline-obj", "<p>Payload: [object <span>Object]</span></p>"),
    ):
        split_html = tmp_path / f"{slug}.html"
        split_html.write_text(
            f'<!doctype html><html lang="en"><head><meta charset="utf-8" /><title>{slug}</title></head>'
            f'<body style="color:#111;background:#fff;padding:24px;font-family:sans-serif;"><main>{snippet}</main></body></html>',
            encoding="utf-8",
        )
        rc_s, res_s = ui_probe.run_probe([
            "--html", str(split_html), "--viewports", "1440x900", "--audit", "--out", str(tmp_path / f"out-{slug}"),
        ])
        assert rc_s == 0, res_s
        assert res_s["ok"] is True and res_s["audit_passed"] is False, (slug, res_s)
        sigs = {s["id"] for s in res_s["viewports"][0]["audit"]["ergonomics"]["signals"]}
        assert "H5_RENDER_LEAK" in sigs, (slug, sigs)


# ---------------------------------------------------------------------------
# 2. controller/local_verification.py: strict_ergonomics, server validation, suspect attribution
# ---------------------------------------------------------------------------


def test_local_verification_strict_ergonomics_without_audit_flag_enforces_audit_passed(tmp_path):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live coco-ui-probe WebKit rendering")

    ctrl = tmp_path / "ctrl"
    ctrl.mkdir()
    harness = ControllerFixture(ctrl)
    try:
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo",
            scope="m14-hard-strict",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/index.html": ANTI_ERGONOMIC_HTML})

        res = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            test_runner="node_test",
            ui_probe={
                "html": "public/index.html",
                "viewports": ["1440x900"],
                "audit": False,
                "strict_ergonomics": True,
            },
            wall_seconds=30,
        )
        assert res["status"] == "FAILED", res
        assert res["failure_class"] == "VERIFICATION_UI_PROBE_FAILED", res
        assert res["closed_task_ids"] == [], res
    finally:
        harness.controller.close()


@pytest.mark.parametrize(
    "server_override",
    [
        {"port_env": "PORT", "host_env": "PORT"},
        {"port_env": "HOME"},
        {"host_env": "TMPDIR"},
        {"port_env": "PYTHONDONTWRITEBYTECODE"},
        {"host_env": "PYTHONPYCACHEPREFIX"},
        {"port_env": "MY_API_KEY"},
        {"host_env": "SERVICE_TOKEN"},
        {"ready_path": "/api /health"},
        {"path": "/app\tview"},
        {"path": "/app\x7f"},
    ],
)
def test_ui_probe_server_settings_rejects_reserved_colliding_env_and_bad_paths(server_override):
    cfg = {
        "argv": [sys.executable, "public/server.py"],
        "ready_path": "/api/health",
        "path": "/",
    } | server_override
    with pytest.raises(DeliveryError) as exc_info:
        local_verification._ui_probe_server_settings(cfg)
    assert exc_info.value.code == "INPUT_INVALID"


def test_suspect_develops_strips_loopback_url_and_separates_server_vs_ui_owners(tmp_path):
    develops = [
        {"task_id": "dev-core", "owned_paths": ["src/core"]},
        {"task_id": "dev-server", "owned_paths": ["server"]},
        {"task_id": "dev-ui", "owned_paths": ["public"]},
    ]
    srv_cfg = {"server": {"argv": [sys.executable, "./server/app.py"]}}

    evidence_url = {
        "status": "FAILED",
        "failure_class": "VERIFICATION_UI_PROBE_FAILED",
        "stdout": "",
        "stderr": "",
        "failed_cases": [],
        "ui_probe_result": {
            "ok": True,
            "audit_passed": False,
            "audit_issues": ["runtime error in http://127.0.0.1:43123/public/app.js:12"],
        },
    }
    assert local_verification._suspect_develops(evidence_url, develops, tmp_path, srv_cfg) == ["dev-ui"]

    # Rendered page failing UI audit (e.g. H5_RENDER_LEAK) must attribute to dev-ui, NOT dev-server.
    evidence_h5 = {
        "status": "FAILED",
        "failure_class": "VERIFICATION_UI_PROBE_FAILED",
        "stdout": "",
        "stderr": "",
        "failed_cases": [],
        "ui_probe_result": {
            "ok": True,
            "audit_passed": False,
            "audit_issues": ["[1440x900] H5_RENDER_LEAK: Visible text contains raw JS render leak token(s): undefined"],
        },
    }
    assert local_verification._suspect_develops(evidence_h5, develops, tmp_path, srv_cfg) == ["dev-ui"]

    # Server startup crash attributes to dev-server via server.argv.
    evidence_crash = {
        "status": "FAILED",
        "failure_class": "VERIFICATION_UI_PROBE_FAILED",
        "stdout": "",
        "stderr": "",
        "failed_cases": [],
        "ui_probe_result": {
            "ok": False,
            "audit_passed": False,
            "error": {"code": "UI_PROBE_SERVER_START_FAILED", "message": "server exited with status 1"},
        },
    }
    assert local_verification._suspect_develops(evidence_crash, develops, tmp_path, srv_cfg) == ["dev-server"]


def test_probe_server_log_drain_ready_exit_race_and_sigkill_process_group_cleanup(tmp_path):
    # 1) _capture_server_logs drains buffered bytes even when `stopped` is already set.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdout.write('hello-out'); sys.stderr.write('hello-err')"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    proc.wait(timeout=5)
    stopped = Event()
    stopped.set()
    out_buf = io.BytesIO()
    err_buf = io.BytesIO()
    local_verification._capture_server_logs(proc, out_buf, err_buf, stopped)
    proc.stdout.close()
    proc.stderr.close()
    assert out_buf.getvalue() == b"hello-out"
    assert err_buf.getvalue() == b"hello-err"

    # 2) _wait_for_probe_server rejects a server that exits right as /health replies 200.
    from http.server import BaseHTTPRequestHandler, HTTPServer

    exited = {"rc": None}

    class _FakeProc:
        def poll(self):
            return exited["rc"]

        @property
        def returncode(self):
            return exited["rc"]

    class _OneShotHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            exited["rc"] = 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _OneShotHandler)
    srv_thread = Thread(target=srv.handle_request, daemon=True)
    srv_thread.start()
    try:
        with pytest.raises(ui_probe._ProbeError) as race_exc:
            local_verification._wait_for_probe_server(
                _FakeProc(),
                "127.0.0.1",
                srv.server_address[1],
                {"ready_path": "/health", "startup_timeout_seconds": 3},
            )
        assert race_exc.value.code == "UI_PROBE_SERVER_START_FAILED"
    finally:
        srv_thread.join(timeout=2)
        srv.server_close()

    # 3) _stop_probe_server SIGKILLs a SIGTERM-ignoring process group + child with zero survivors.
    child_pid_file = tmp_path / "stubborn-child.pid"
    stubborn = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import signal, subprocess, sys, time; "
                "from pathlib import Path; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "c = subprocess.Popen([sys.executable, '-c', "
                "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)']); "
                f"Path({str(child_pid_file)!r}).write_text(str(c.pid), encoding='utf-8'); "
                "time.sleep(60)"
            ),
        ],
        start_new_session=True,
    )
    deadline = time.monotonic() + 3
    while not child_pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert child_pid_file.exists(), "stubborn process never wrote child pid"
    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
    local_verification._stop_probe_server(stubborn)
    for pid in (stubborn.pid, child_pid):
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_stop_probe_server_recovers_from_transient_eperm_and_fails_on_persistent_eperm(monkeypatch):
    # 1) Transient macOS/XNU P_WEXIT EPERM during SIGTERM polling recovers once ESRCH arrives.
    class _TransientProc:
        pid = 424242

        def __init__(self):
            self.polls = 0
            self.waited = False

        def poll(self):
            self.polls += 1
            return -signal.SIGTERM if self.polls >= 2 else None

        def wait(self, timeout=None):
            self.waited = True
            return -signal.SIGTERM

        def terminate(self):
            pass

        def kill(self):
            pass

    seen_signals: list[int] = []
    probe_calls = {"count": 0}

    def fake_killpg_transient(pgid, sig):
        assert pgid == 424242
        seen_signals.append(sig)
        if sig == signal.SIGTERM:
            return
        if sig == 0:
            probe_calls["count"] += 1
            if probe_calls["count"] == 1:
                raise PermissionError(1, "Operation not permitted")
            raise ProcessLookupError(3, "No such process")
        raise AssertionError(f"Unexpected signal after transient EPERM: {sig}")

    class _FastTime:
        def __init__(self):
            self.now = 100.0

        def monotonic(self):
            return self.now

        def sleep(self, secs):
            self.now += secs

    proc_ok = _TransientProc()
    monkeypatch.setattr(local_verification.os, "killpg", fake_killpg_transient)
    monkeypatch.setattr(local_verification, "time", _FastTime())
    local_verification._stop_probe_server(proc_ok)
    assert proc_ok.waited is True
    assert seen_signals == [signal.SIGTERM, 0, 0]

    # 2) Persistent EPERM after SIGKILL past cleanup deadline still fails closed with UI_PROBE_SERVER_STOP_FAILED.
    class _PersistentProc:
        pid = 434343

        def __init__(self):
            self.kill_called = False

        def poll(self):
            return None

        def wait(self, timeout=None):
            return -signal.SIGKILL

        def terminate(self):
            pass

        def kill(self):
            self.kill_called = True

    def fake_killpg_persistent(pgid, sig):
        assert pgid == 434343
        raise PermissionError(1, "Operation not permitted")

    proc_bad = _PersistentProc()
    monkeypatch.setattr(local_verification.os, "killpg", fake_killpg_persistent)
    monkeypatch.setattr(local_verification, "time", _FastTime())
    with pytest.raises(ui_probe._ProbeError) as exc_info:
        local_verification._stop_probe_server(proc_bad)
    assert exc_info.value.code == "UI_PROBE_SERVER_STOP_FAILED"
    assert proc_bad.kill_called is True


def test_run_ui_probe_normalizes_target_even_on_spawn_oserror(tmp_path):
    settings = {
        "html": None,
        "server": {
            "argv": ["/nonexistent-coco-probe-binary-xyz", "server.py"],
            "ready_path": "/health",
            "path": "/workbench",
            "startup_timeout_seconds": 2,
            "port_env": "PORT",
            "host_env": "HOST",
            "env": {},
        },
        "viewports": ("1440x900",),
        "audit": True,
        "strict_ergonomics": False,
        "eval_js": None,
        "wait_ms": 0,
    }
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = {
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(scratch / "pycache"),
        "PATH": "/usr/bin:/bin",
    }
    receipt = local_verification._run_ui_probe(tmp_path, settings, scratch, env)
    assert receipt["ok"] is False
    assert receipt["target"] == "/workbench"


# ---------------------------------------------------------------------------
# 3 & 4. context.py / command_contracts.py / core.py / intent.py null-safety
# ---------------------------------------------------------------------------


def test_delivery_mode_legacy_policy_null_safety_and_brief_null_ended_at(tmp_path):
    assert project_delivery_mode({"policy": None}) == "quality"
    assert project_delivery_mode({"policy": {"delivery_mode": "prototype"}}) == "prototype"

    ctrl = tmp_path / "ctrl"
    ctrl.mkdir()
    harness = ControllerFixture(ctrl)
    try:
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo",
            scope="m14-hard-legacy",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
            ],
        )
        # Simulate a legacy project row without top-level `delivery_mode` and with `policy={"delivery_mode": "prototype"}`.
        proj = harness.controller.store.get("m14-hard-legacy", "project", "m14-hard-legacy")
        proj.pop("delivery_mode", None)
        proj["policy"] = {"delivery_mode": "prototype"}
        harness.controller.store.put("m14-hard-legacy", "project", "m14-hard-legacy", proj, proj["revision"])

        att = p.dispatch("t-test")
        ctx = p.read("task.context", task_id="t-test", attempt_id=att["attempt_id"])
        assert ctx["inputs"]["delivery_mode"] == "prototype"

        # Inject corrupted/legacy attempt timestamps (`ended_at: None` and boolean timestamps) and verify `project.brief` never crashes.
        for bad_began, bad_ended in ((100.0, None), (True, True)):
            stored_att = harness.controller.store.get("m14-hard-legacy", "attempt", att["attempt_id"])
            stored_att["began_at"] = bad_began
            stored_att["ended_at"] = bad_ended
            harness.controller.store.put(
                "m14-hard-legacy", "attempt", att["attempt_id"], stored_att, stored_att["revision"]
            )
            brief = p.read("project.brief")
            assert brief["project_summary"]["delivery_mode"] == "prototype"
            assert "latest_attempt_timing" not in brief["project_summary"]

        # Also verify `baseline.confirm` survives a DRAFT project whose `policy` is `None`.
        draft_repo = tmp_path / "repo-draft"
        draft_repo.mkdir()
        harness.write(
            "project.register",
            "m14-hard-null-policy",
            caller=harness.operator,
            expected_absent=True,
            repository_id="local-m14-hard-null-policy",
            name="Null Policy Draft",
            target_branch="main",
            workspace=str(draft_repo),
            policy={},
        )
        draft_proj = harness.controller.store.get("m14-hard-null-policy", "project", "m14-hard-null-policy")
        draft_proj["policy"] = None
        harness.controller.store.put(
            "m14-hard-null-policy", "project", "m14-hard-null-policy", draft_proj, draft_proj["revision"]
        )
        harness.write(
            "baseline.confirm",
            "m14-hard-null-policy",
            expected_revision=0,
            baseline={"summary": "Baseline with null policy"},
            raw_message="Set baseline with null policy",
            actor_id="owner",
        )
        updated_brief = harness.query("project.brief", "m14-hard-null-policy")
        assert updated_brief["project_summary"]["delivery_mode"] == "quality"
    finally:
        harness.controller.close()


# ---------------------------------------------------------------------------
# 5. controller/architect.py: trimmed IDs, non-mutating copy, delivery_mode check
# ---------------------------------------------------------------------------


def test_architect_traceability_trimmed_ids_no_mutation_and_prompt_mode_validation():
    raw_payload = {
        "design_decisions": [
            {
                "id": "dd-1",
                "topic": "layout",
                "decision": "Single-screen workbench",
                "rationale": "Avoids scroll-back",
                "satisfies_constraints": [" REQ-1 "],
            }
        ],
        "verification_plan": [
            {
                "id": "vp-1",
                "covers": [" dd-1 ", "REQ-1"],
                "layer": "browser",
                "outcome": "Verify single-screen ergonomics",
            }
        ],
    }
    snapshot = deepcopy(raw_payload)
    cleaned = validate_oracle_design(raw_payload)
    assert raw_payload == snapshot, "validate_oracle_design must not mutate caller input"
    assert cleaned["design_decisions"][0]["satisfies_constraints"] == ["REQ-1"]
    assert cleaned["verification_plan"][0]["covers"] == ["dd-1", "REQ-1"]

    bad_id = deepcopy(snapshot)
    bad_id["design_decisions"][0]["id"] = "dd-1 "
    with pytest.raises(DeliveryError) as exc_info:
        validate_oracle_design(bad_id)
    assert exc_info.value.code == "INPUT_INVALID"

    with pytest.raises(DeliveryError) as mode_exc:
        build_architect_prompt("Build a tool", delivery_mode="turbo")
    assert mode_exc.value.code == "INPUT_INVALID"
