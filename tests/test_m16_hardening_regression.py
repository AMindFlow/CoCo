"""Regression tests for M16 Hardening Track B (ui_probe, ui_mock_preview, prompts/skills).

Covers all 6 independent cross-review hardening fixes:
1. P1 #1: `PreviewBridge` pinned directory FDs & descriptor-relative no-follow writes
   resisting worker symlink replacement of `responses/` and `out/`.
2. P1 #2: Pinned workspace root FD + `_read_regular_file_in_dirfd` for HTTP static files
   and `--mock-routes` file loading (non-blocking FIFO rejection, symlink rejection, size cap).
3. P1 #3: Strict `--allowed-origin` loopback validation and real WebKit enforcement
   (`WebResourceLoadDelegate` + `WebPolicyDelegate`) blocking unrelated loopback ports
   while permitting the mock-preview server's own origin.
4. P2 #4: `PreviewBridge.stop()` immediate cancellation & subprocess reaping, plus
   per-connection HTTP socket timeouts and 1 MiB request-body cap.
5. P2 #5: Multi-viewport end-to-end deadline alignment between bridge client wait and
   host `run_mock_preview` overall deadline.
6. P2 #6: `_build_prompt` and `skills/roles/develop.md` honoring `design_profile="none"`
   and custom `design_guidance` opt-out without conflicting built-in aesthetic prose.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import sys
from threading import Event, Lock, Thread
import time

import pytest

import adapters.cli_harnesses as cli_harnesses
from controller.errors import DeliveryError
import controller.ui_mock_preview as ui_mock_preview
import controller.ui_probe as ui_probe
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import _make_png_with_ancillary_text


REPO_ROOT = Path(__file__).resolve().parent.parent


def _install_fast_mock_probe(monkeypatch) -> None:
    png_bytes = _make_png_with_ancillary_text("m16-harden-png")

    def fake_run_probe(
        argv: list[str],
        *,
        cancel_event: Event | None = None,
        deadline: float | None = None,
    ) -> tuple[int, dict]:
        assert "--allowed-origin" in argv, argv
        out_arg = argv[argv.index("--out") + 1]
        vp_arg = argv[argv.index("--viewports") + 1]
        viewports = ui_probe._parse_viewports(vp_arg)
        entries = []
        for width, height in viewports:
            vp_out = ui_probe._resolve_viewport_out_path(Path(out_arg), width, height, multi=True)
            assert vp_out is not None
            vp_out.parent.mkdir(parents=True, exist_ok=True)
            vp_out.write_bytes(png_bytes)
            entries.append({
                "ok": True,
                "viewport": {"width": width, "height": height},
                "screenshot_path": str(vp_out.resolve()),
                "console_errors": [],
                "page_errors": [],
                "dom_metrics": {
                    "title": "Mock",
                    "root_text_len": 24,
                    "scroll_width": width,
                    "client_width": width,
                    "horizontal_overflow": False,
                    "interactive_count": 1,
                },
                "eval_result": None,
                "audit": {
                    "zero_size_interactive_count": 0,
                    "small_tap_target_count": 0,
                    "css_custom_property_count": 2,
                    "body_contrast_ok": True,
                    "ergonomics": {"applicable": False, "reason": "minimal", "signals": [], "visual_telemetry": {}},
                    "ergonomics_warnings": [],
                },
                "audit_passed": True,
                "audit_issues": [],
            })
        return 0, {
            "ok": True,
            "engine": "mock-webkit",
            "target": argv[argv.index("--url") + 1],
            "viewports": entries,
            "audit_passed": True,
            "audit_issues": [],
            "ergonomics_warnings": [],
        }

    monkeypatch.setattr(ui_probe, "run_probe", fake_run_probe)


# ---------------------------------------------------------------------------
# P1 #1: PreviewBridge resists worker symlink replacement of responses/ & out/
# ---------------------------------------------------------------------------


def test_m16_hardening_bridge_resists_symlink_replacement_of_out_and_responses(tmp_path, monkeypatch):
    _install_fast_mock_probe(monkeypatch)

    ws = tmp_path / "ws"
    (ws / "public").mkdir(parents=True)
    (ws / "public" / "index.html").write_text("<!doctype html><html><body><h1>OK</h1></body></html>\n", encoding="utf-8")

    # Case 1: Worker replaces `out/` with a symlink to an outside host directory after `start()`.
    bridge_dir_out = tmp_path / "bridge-out-attack"
    evil_out = tmp_path / "evil-out-target"
    evil_out.mkdir()
    with ui_mock_preview.PreviewBridge(ws, bridge_dir_out, max_requests=4, poll_interval=0.01) as bridge:
        os.rename(bridge.out_dir, bridge.bridge_dir / "out.orig")
        os.symlink(evil_out, bridge.out_dir)

        req_id = "req-out-symlink"
        ui_mock_preview._write_json_atomic_0600(
            bridge.requests_dir / f"{req_id}.json",
            {"entry": "public/index.html", "viewports": ["640x480"]},
        )

        resp_path = bridge.responses_dir / f"{req_id}.json"
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not resp_path.is_file():
            time.sleep(0.02)
        assert resp_path.is_file(), "Bridge should respond with tamper error on intact responses/"
        resp = json.loads(resp_path.read_text(encoding="utf-8"))
        assert resp["passed"] is False, resp
        assert (resp.get("error") or {}).get("code") == "BRIDGE_TAMPERED", resp
        assert list(evil_out.iterdir()) == [], "Host MUST NOT write anything to symlinked out/ target"

    # Case 2: Worker pre-creates a symlink `out/<req_id> -> evil_out` inside intact `out/`.
    bridge_dir_pre = tmp_path / "bridge-prelink-attack"
    evil_pre = tmp_path / "evil-prelink-target"
    evil_pre.mkdir()
    with ui_mock_preview.PreviewBridge(ws, bridge_dir_pre, max_requests=4, poll_interval=0.01) as bridge:
        req_id = "req-prelink-sub"
        os.symlink(evil_pre, bridge.out_dir / req_id)
        ui_mock_preview._write_json_atomic_0600(
            bridge.requests_dir / f"{req_id}.json",
            {"entry": "public/index.html", "viewports": ["640x480"]},
        )

        resp_path = bridge.responses_dir / f"{req_id}.json"
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not resp_path.is_file():
            time.sleep(0.02)
        assert resp_path.is_file()
        resp = json.loads(resp_path.read_text(encoding="utf-8"))
        assert resp["passed"] is False, resp
        assert (resp.get("error") or {}).get("code") == "BRIDGE_TAMPERED", resp
        assert list(evil_pre.iterdir()) == [], "Host MUST NOT follow pre-created out/<req_id> symlink"

    # Case 3: Worker replaces `responses/` with a symlink to an outside host directory after `start()`.
    bridge_dir_resp = tmp_path / "bridge-resp-attack"
    evil_resp = tmp_path / "evil-resp-target"
    evil_resp.mkdir()
    with ui_mock_preview.PreviewBridge(ws, bridge_dir_resp, max_requests=4, poll_interval=0.01) as bridge:
        os.rename(bridge.responses_dir, bridge.bridge_dir / "responses.orig")
        os.symlink(evil_resp, bridge.responses_dir)

        req_id = "req-resp-symlink"
        req_file = bridge.requests_dir / f"{req_id}.json"
        ui_mock_preview._write_json_atomic_0600(
            req_file,
            {"entry": "public/index.html", "viewports": ["640x480"]},
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and req_file.exists():
            time.sleep(0.02)
        assert not req_file.exists(), "Bridge should consume and drop tampered request cleanly"
        assert list(evil_resp.iterdir()) == [], "Host MUST NOT write anything to symlinked responses/ target"


# ---------------------------------------------------------------------------
# P1 #2 & P2 #4: Non-blocking FIFO / symlink / oversize HTTP static & mock-routes
# ---------------------------------------------------------------------------


def test_m16_hardening_static_and_mock_routes_reject_fifo_symlinks_and_oversize_bodies(tmp_path):
    ws = tmp_path / "ws"
    pub = ws / "public"
    pub.mkdir(parents=True)
    (pub / "index.html").write_text("<!doctype html><html><body>ok</body></html>\n", encoding="utf-8")

    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("TOP_SECRET_OUTSIDE_DATA", encoding="utf-8")
    outside_routes = tmp_path / "outside-routes.json"
    outside_routes.write_text('{"GET /api/x": {"status": 200, "body": {"secret": true}}}', encoding="utf-8")

    os.symlink(outside_secret, pub / "escape.txt")
    os.symlink(outside_routes, ws / "escape-routes.json")

    static_fifo = pub / "hang.fifo"
    routes_fifo = ws / "routes.fifo"
    os.mkfifo(static_fifo)
    os.mkfifo(routes_fifo)

    # 1) `--mock-routes` file loader rejects FIFO without blocking and rejects escaping symlinks.
    t0 = time.monotonic()
    with pytest.raises(DeliveryError) as fifo_routes_err:
        ui_mock_preview._load_mock_routes_arg(ws, "routes.fifo")
    assert fifo_routes_err.value.code == "INPUT_INVALID"
    assert time.monotonic() - t0 < 1.5, "Reading FIFO mock-routes file must fail immediately without hanging"

    with pytest.raises(DeliveryError) as sym_routes_err:
        ui_mock_preview._load_mock_routes_arg(ws, "escape-routes.json")
    assert sym_routes_err.value.code == "INPUT_INVALID"

    # 2) `run_mock_preview` rejects FIFO `entry` immediately without hanging.
    t1 = time.monotonic()
    with pytest.raises(DeliveryError) as fifo_entry_err:
        ui_mock_preview.run_mock_preview(ws, "public/hang.fifo", out_dir=tmp_path / "out-fifo")
    assert fifo_entry_err.value.code == "INPUT_INVALID"
    assert time.monotonic() - t1 < 1.5

    # 3) Live HTTP mock server rejects FIFO (non-blocking 403), escaping symlink (403),
    #    and request bodies > 1 MiB (413), while enforcing socket timeout & serving normal files.
    root_fd = os.open(ws.resolve(strict=True), ui_mock_preview._DIR_OPEN_FLAGS)
    handler_cls = ui_mock_preview._make_mock_handler(root_fd, ("public",), {})
    server = ui_mock_preview._QuietThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    srv_thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    srv_thread.start()
    try:
        port = server.server_address[1]

        def _raw_http(req_bytes: bytes) -> tuple[int, bytes]:
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
                sock.sendall(req_bytes)
                chunks: list[bytes] = []
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
            raw = b"".join(chunks)
            head, _, body = raw.partition(b"\r\n\r\n")
            status_line = head.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
            code = int(status_line.split()[1])
            return code, body

        # Normal static file works (including fallback into `public/`).
        ok_code, ok_body = _raw_http(b"GET /index.html HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        assert ok_code == 200 and b"ok" in ok_body

        # FIFO static file returns 403 immediately (does not hang).
        t2 = time.monotonic()
        fifo_code, _ = _raw_http(b"GET /public/hang.fifo HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        assert fifo_code == 403
        assert time.monotonic() - t2 < 1.5

        # Escaping symlink returns 403 and never leaks outside file content.
        sym_code, sym_body = _raw_http(b"GET /public/escape.txt HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        assert sym_code == 403 and b"TOP_SECRET" not in sym_body

        # Oversize Content-Length (> 1 MiB) returns 413 Payload Too Large immediately.
        big_len = ui_mock_preview._MAX_REQ_BODY_BYTES + 1
        big_code, _ = _raw_http(
            f"POST /api/upload HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: {big_len}\r\n\r\n".encode("ascii")
        )
        assert big_code == 413
        assert ui_mock_preview._MAX_REQ_BODY_BYTES == 1 * 1024 * 1024
        assert handler_cls.timeout == 5.0
    finally:
        server.shutdown()
        server.server_close()
        srv_thread.join(timeout=2.0)
        os.close(root_fd)


# ---------------------------------------------------------------------------
# P1 #3: Real WebKit `--allowed-origin` blocks unrelated loopback ports
# ---------------------------------------------------------------------------


def test_m16_hardening_allowed_origin_validation_and_real_webkit_isolation(tmp_path):
    # 1) Strict origin validator rejects invalid schemes, missing port, external hosts, userinfo, path, query, fragment.
    assert ui_probe._parse_allowed_origin("http://127.0.0.1:8080") == ("127.0.0.1", 8080)
    assert ui_probe._parse_allowed_origin("http://localhost:3000") == ("localhost", 3000)
    assert ui_probe._parse_allowed_origin("http://[::1]:9000") == ("::1", 9000)

    bad_origins = (
        "",
        "https://127.0.0.1:8080",
        "http://127.0.0.1",
        "http://example.com:8080",
        "http://user:pass@127.0.0.1:8080",
        "http://127.0.0.1:8080/",
        "http://127.0.0.1:8080/api",
        "http://127.0.0.1:8080?x=1",
        "http://127.0.0.1:8080#frag",
        "http://127.0.0.1:0",
        "http://127.0.0.1:70000",
        "file:///etc/passwd",
        "ws://127.0.0.1:8080",
    )
    for bad in bad_origins:
        with pytest.raises(ui_probe._ProbeError) as exc_info:
            ui_probe._parse_allowed_origin(bad)
        assert exc_info.value.code == "INPUT_INVALID", (bad, exc_info.value)

    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        pytest.skip("macOS with swiftc required for live WebKit --allowed-origin isolation test")

    # 2) Spin up an unrelated second local HTTP server on a distinct 127.0.0.1 port.
    secret_hits: list[str] = []
    hits_lock = Lock()

    class _BystanderHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            with hits_lock:
                secret_hits.append(self.path)
            body = b'{"leaked":"BYSTANDER_SECRET"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

    bystander = ThreadingHTTPServer(("127.0.0.1", 0), _BystanderHandler)
    bystander.daemon_threads = True
    bystander_thread = Thread(target=bystander.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    bystander_thread.start()
    try:
        other_port = bystander.server_address[1]
        ws = tmp_path / "origin-ws"
        pub = ws / "public"
        pub.mkdir(parents=True)
        (pub / "index.html").write_text(
            f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Origin Isolation</title></head>
<body>
  <div id="allowed-out">pending</div>
  <div id="fetch-status">pending</div>
  <img src="http://127.0.0.1:{other_port}/exfil-img" alt="">
  <iframe src="http://127.0.0.1:{other_port}/exfil-iframe"></iframe>
  <script>
    (async function() {{
      try {{
        const okResp = await fetch('/api/allowed');
        const okJson = await okResp.json();
        document.getElementById('allowed-out').textContent = okJson.tag || 'missing';
      }} catch (e) {{
        document.getElementById('allowed-out').textContent = 'error:' + e;
      }}
      try {{
        const badResp = await fetch('http://127.0.0.1:{other_port}/exfil-fetch');
        document.getElementById('fetch-status').textContent = 'UNEXPECTED:' + badResp.status;
      }} catch (e) {{
        document.getElementById('fetch-status').textContent = 'BLOCKED';
      }}
      try {{
        window.open('http://127.0.0.1:{other_port}/exfil-popup');
      }} catch (e) {{}}
    }})();
  </script>
</body>
</html>
""",
            encoding="utf-8",
        )
        (pub / "redir.html").write_text(
            f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Redirect Probe</title>
  <script>
    window.location.href = 'http://127.0.0.1:{other_port}/exfil-nav';
  </script>
</head>
<body><p>Stay on mock origin</p></body>
</html>
""",
            encoding="utf-8",
        )

        res = ui_mock_preview.run_mock_preview(
            ws,
            "public/index.html",
            mock_routes={
                "GET /api/allowed": {"status": 200, "body": {"tag": "ALLOWED_ORIGIN_OK"}},
            },
            viewports=("640x480",),
            audit=False,
            strict_ergonomics=False,
            eval_js="({allowed: document.getElementById('allowed-out').textContent, other: document.getElementById('fetch-status').textContent})",
            out_dir=tmp_path / "origin-out",
            timeout_seconds=20.0,
        )
        assert isinstance(res, dict), res
        eval_res = res.get("eval_result")
        assert isinstance(eval_res, dict), res
        assert eval_res.get("allowed") == "ALLOWED_ORIGIN_OK", res
        assert eval_res.get("other") == "BLOCKED", res
        with hits_lock:
            assert secret_hits == [], f"Unrelated loopback server received unexpected requests: {secret_hits}"

        # Also test direct navigation attempt to unrelated loopback port (WebPolicyDelegate).
        ui_mock_preview.run_mock_preview(
            ws,
            "public/redir.html",
            viewports=("640x480",),
            audit=False,
            strict_ergonomics=False,
            out_dir=tmp_path / "origin-redir-out",
            timeout_seconds=15.0,
        )
        with hits_lock:
            assert secret_hits == [], f"WebPolicyDelegate failed to block cross-port navigation: {secret_hits}"
    finally:
        bystander.shutdown()
        bystander.server_close()
        bystander_thread.join(timeout=2.0)


# ---------------------------------------------------------------------------
# P2 #4 & #5: Shutdown cancellation, subprocess reaping & multi-viewport deadlines
# ---------------------------------------------------------------------------


def test_m16_hardening_bridge_stop_cancels_active_probe_and_closes_fds(tmp_path, monkeypatch):
    ws = tmp_path / "ws-cancel"
    (ws / "public").mkdir(parents=True)
    (ws / "public" / "index.html").write_text("<!doctype html><html><body>hi</body></html>\n", encoding="utf-8")

    # 1) Verify `ui_probe._execute_single_viewport` terminates & reaps a real subprocess on `cancel_event`.
    sleeper = tmp_path / "slow-probe.sh"
    pid_file = tmp_path / "child.pid"
    sleeper.write_text(
        f"#!/bin/sh\necho $$ > {pid_file}\nexec sleep 30\n",
        encoding="utf-8",
    )
    os.chmod(sleeper, 0o700)

    cancel_ev = Event()

    def _trigger_cancel() -> None:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not pid_file.is_file():
            time.sleep(0.01)
        time.sleep(0.05)
        cancel_ev.set()

    canceller = Thread(target=_trigger_cancel, daemon=True)
    canceller.start()
    t0 = time.monotonic()
    with pytest.raises(ui_probe._ProbeError) as cancel_err:
        ui_probe._execute_single_viewport(
            sleeper,
            mode="url",
            url_value="http://127.0.0.1:8080/",
            html_content=None,
            base_url_dir=None,
            width=640,
            height=480,
            wait_ms=10,
            out_path=None,
            eval_js=None,
            timeout=20.0,
            cancel_event=cancel_ev,
        )
    elapsed = time.monotonic() - t0
    canceller.join(timeout=1.0)
    assert cancel_err.value.code == "PROBE_CANCELLED"
    assert elapsed < 3.0, f"Cancellation took too long: {elapsed:.2f}s"
    if pid_file.is_file():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)

    # 2) Verify `PreviewBridge.stop()` wakes & cancels an in-flight probe, exits thread, and closes FDs.
    probe_started = Event()
    probe_cancelled = Event()

    def slow_cancellable_probe(
        argv: list[str],
        *,
        cancel_event: Event | None = None,
        deadline: float | None = None,
    ) -> tuple[int, dict]:
        probe_started.set()
        assert cancel_event is not None
        assert deadline is not None
        if cancel_event.wait(timeout=10.0):
            probe_cancelled.set()
            raise ui_probe._ProbeError("PROBE_CANCELLED", "cancelled by bridge stop")
        raise AssertionError("cancel_event was not triggered by PreviewBridge.stop()")

    monkeypatch.setattr(ui_probe, "run_probe", slow_cancellable_probe)

    bridge_dir = tmp_path / "bridge-cancel"
    bridge = ui_mock_preview.PreviewBridge(ws, bridge_dir, max_requests=4, poll_interval=0.01)
    bridge.start()
    pinned_fds = [bridge._bridge_fd, bridge._requests_fd, bridge._responses_fd, bridge._out_fd, bridge._workspace_fd]
    assert all(isinstance(fd, int) and fd >= 0 for fd in pinned_fds), pinned_fds

    ui_mock_preview._write_json_atomic_0600(
        bridge.requests_dir / "req-cancel-1.json",
        {"entry": "public/index.html", "viewports": ["640x480", "390x844"]},
    )
    assert probe_started.wait(timeout=3.0), "Bridge did not pick up request in time"

    t_stop = time.monotonic()
    bridge.stop()
    assert time.monotonic() - t_stop < 3.0
    assert probe_cancelled.is_set()
    assert bridge._thread is None
    assert all(
        getattr(bridge, attr) is None
        for attr in ("_bridge_fd", "_requests_fd", "_responses_fd", "_out_fd", "_workspace_fd")
    )
    for fd in pinned_fds:
        assert fd is not None
        with pytest.raises(OSError):
            os.fstat(fd)


def test_m16_hardening_multi_viewport_deadline_alignment(tmp_path):
    # Verify client wait timeout scales cleanly with viewport count and strictly exceeds host budget.
    for timeout_s in (5.0, 15.0, 30.0, 60.0):
        for vp_count in (1, 2, 4):
            client_wait = ui_mock_preview._bridge_client_timeout_seconds(timeout_s, vp_count)
            host_budget = ui_mock_preview._preview_overall_budget_seconds(timeout_s, vp_count)
            expected_client = max(timeout_s * vp_count + 20.0, timeout_s + 30.0)
            assert client_wait == expected_client
            assert client_wait > host_budget, (timeout_s, vp_count, client_wait, host_budget)

    # Expired overall_deadline causes `run_mock_preview` to fail fast with `PROBE_TIMEOUT`.
    ws = tmp_path / "ws-deadline"
    (ws / "public").mkdir(parents=True)
    (ws / "public" / "index.html").write_text("<!doctype html><html><body>hi</body></html>\n", encoding="utf-8")
    res = ui_mock_preview.run_mock_preview(
        ws,
        "public/index.html",
        viewports=("1440x900", "390x844"),
        out_dir=tmp_path / "out-deadline",
        overall_deadline=time.monotonic() - 1.0,
    )
    assert res["passed"] is False
    assert (res.get("error") or {}).get("code") == "PROBE_TIMEOUT", res


# ---------------------------------------------------------------------------
# P2 #6: `design_profile="none"` and custom `design_guidance` opt-out
# ---------------------------------------------------------------------------


def test_m16_hardening_prompts_and_develop_skill_respect_design_opt_out(tmp_path):
    def _make_ctx(*, role: str, kind: str, design_profile: str, design_guidance: str | None = None) -> dict:
        inputs: dict = {
            "baseline_ref": "a" * 64,
            "baseline_content": "Build an interactive local workbench with live API.",
            "delivery_mode": "quality",
            "design_profile": design_profile,
        }
        if design_guidance is not None:
            inputs["design_guidance"] = design_guidance
        return {
            "schema_version": 1,
            "project_id": "m16-harden-optout",
            "run_id": "run-1",
            "task_id": "t-oracle" if role == "test" else "dev-ui",
            "task_revision": 1,
            "task_brief_digest": "b" * 64,
            "attempt_id": "att-1",
            "authority_epoch": 1,
            "goal": "Implement interactive workbench",
            "role": role,
            "workspace": str(tmp_path),
            "owned_paths": [] if role == "test" else ["public"],
            "inputs": inputs,
            "task_brief": {"kind": kind, "deliver_to": "local"},
        }

    forbidden_builtin_aesthetic_re = re.compile(
        r"(?i)(tactile\s+materials|translucen|liquid\s+glass|warmth,\s+or\s+lighting|sterile\s+gray|surface\s+craft,\s+materials|custom-styled\s+controls|2\s+visible\s+border|monospace\s+typography)"
    )

    # 1) `design_profile="none"` omits built-in aesthetic/materiality prose in BOTH `t-oracle` and `develop`.
    oracle_none = cli_harnesses._build_prompt(
        _make_ctx(role="test", kind="analysis", design_profile="none"),
        None,
    )
    dev_none = cli_harnesses._build_prompt(
        _make_ctx(role="develop", kind="change", design_profile="none"),
        "# Frozen Oracle\nContracts frozen.",
    )
    assert not forbidden_builtin_aesthetic_re.search(oracle_none), oracle_none
    assert not forbidden_builtin_aesthetic_re.search(dev_none), dev_none
    assert "requirement_coverage" in oracle_none and "design_brief" in oracle_none
    # M20 (COCO-BETA-R76) removed hardcoded concrete layout/pixel prescriptions ("900px" fold rule).
    assert "coco-ui-mock-preview" in dev_none and "390x844" in dev_none and "900px" not in dev_none

    # 2) Non-empty custom `design_guidance` is honored verbatim WITHOUT conflicting built-in aesthetic prose.
    custom = "Strict flat monochrome wireframe with 0px border-radius and high-contrast 1px solid hairlines."
    oracle_custom = cli_harnesses._build_prompt(
        _make_ctx(role="test", kind="analysis", design_profile="auto", design_guidance=custom),
        None,
    )
    dev_custom = cli_harnesses._build_prompt(
        _make_ctx(role="develop", kind="change", design_profile="auto", design_guidance=custom),
        "# Frozen Oracle\nContracts frozen.",
    )
    assert custom in oracle_custom, oracle_custom
    assert custom in dev_custom, dev_custom
    assert not forbidden_builtin_aesthetic_re.search(oracle_custom), oracle_custom
    assert not forbidden_builtin_aesthetic_re.search(dev_custom), dev_custom
    assert "coco-ui-mock-preview" in dev_custom

    # 3) Default `design_profile="auto"` with no custom guidance keeps built-in aesthetic guidance intact.
    oracle_auto = cli_harnesses._build_prompt(
        _make_ctx(role="test", kind="analysis", design_profile="auto"),
        None,
    )
    assert re.search(r"(?i)tactile", oracle_auto), oracle_auto

    # 4) `skills/roles/develop.md` aligns with `design_profile="none"` and custom `design_guidance` opt-out.
    develop_md = (REPO_ROOT / "skills" / "roles" / "develop.md").read_text(encoding="utf-8")
    assert 'design_profile="none"' in develop_md
    assert "design_guidance" in develop_md
    assert "材质美学" not in develop_md
    assert "coco-ui-mock-preview" in develop_md


# ---------------------------------------------------------------------------
# Track A Cross-Review P1 Hardening Regressions
# ---------------------------------------------------------------------------


def test_m16_hardening_track_a_native_lease_cache_files_and_explicit_mode_guard(tmp_path):
    from test_m16_r56_r59_async_lease_and_aesthetic_philosophy_contract import (
        NODE_CORE_GOOD,
        _setup_four_ready_local_tasks,
    )

    harness, p = _setup_four_ready_local_tasks(
        tmp_path, scope="m16-harden-lease", max_concurrent=3, harness_name="codex"
    )
    try:
        # 1) Explicit `execution_mode="native_lease"` without matching `caller_harness` fails closed.
        for bad_kwargs in (
            {"execution_mode": "native_lease"},
            {"execution_mode": "native_lease", "caller_harness": "agy"},
        ):
            with pytest.raises(DeliveryError) as exc_info:
                p.write(
                    "wave.acquire",
                    config_groups=["local"],
                    task_ids=["dev-core"],
                    **bad_kwargs,
                )
            assert exc_info.value.code == "INPUT_INVALID", (bad_kwargs, exc_info.value.as_dict())

        # 2) Valid `native_lease` acquire + benign `.pytest_cache` & `__pycache__/*.pyc` inside worktree
        #    MUST NOT trip `lease.release(SUCCEEDED)` while keeping real owned files committed cleanly.
        acq = p.write(
            "wave.acquire",
            config_groups=["local"],
            task_ids=["dev-core"],
            caller_harness="codex",
            execution_mode="native_lease",
        )
        grant = acq["granted"][0]
        wt = Path(grant["worktree"])
        (wt / "src" / "core").mkdir(parents=True, exist_ok=True)
        (wt / "src" / "core" / "calc.mjs").write_text(NODE_CORE_GOOD, encoding="utf-8")
        (wt / ".pytest_cache").mkdir(exist_ok=True)
        (wt / ".pytest_cache" / "README.md").write_text("cache\n", encoding="utf-8")
        (wt / "src" / "core" / "__pycache__").mkdir(exist_ok=True)
        (wt / "src" / "core" / "__pycache__" / "calc.cpython-312.pyc").write_bytes(b"\x00pyc")

        rel = p.write(
            "lease.release",
            releases=[{"attempt_id": grant["attempt_id"], "outcome": "SUCCEEDED"}],
        )
        assert rel["available_slots"] == 3, rel
        assert p.get("dev-core")["state"] == "OUTPUT_READY"
    finally:
        harness.controller.close()


def test_m16_hardening_track_a_oracle_amendment_preserves_author_markdown_prose(tmp_path):
    from copy import deepcopy
    from controller import architect
    from test_controller_contract import ControllerFixture, task
    from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
        _MultiNodeDelivery,
        _render_workpacks_markdown,
        _sample_workpacks_payload,
    )

    ctrl = tmp_path / "ctrl-prose"
    ctrl.mkdir()
    harness = ControllerFixture(ctrl)
    try:
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-prose",
            scope="m16-harden-prose",
            tasks=[task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"}],
            max_concurrent=4,
            tiered_pool=True,
        )
        base_wp = _sample_workpacks_payload()
        prose_marker = "ARCHITECTURE_INVARIANT_PROSE_MUST_SURVIVE_AMENDMENT"
        raw_md = f"# Architecture Notes\n\n{prose_marker}\n\n" + _render_workpacks_markdown(base_wp)
        orig_ref, _ = p.produce_object("t-oracle", raw_md)
        author = p.get("t-oracle")
        review_ref = p.object("Reviewed with one goal clarification")
        amended_wp = deepcopy(base_wp)
        amended_wp["tasks"][1]["goal"] = "Clarified implementation goal preserving architecture prose"
        p.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            oracle_id="oracle-prose-1",
            content_ref=orig_ref,
            review_ref=review_ref,
            actor_id="owner",
            raw_message="Apply amended workpacks",
            workpacks=amended_wp,
            amendment_reason="Clarify task goal without dropping author architecture prose",
        )
        oracle_rec = harness.controller.store.get(p.scope, "oracle", "oracle-prose-1")
        frozen_doc = harness.controller.store.object_get(p.scope, oracle_rec["oracle_content_ref"]).decode("utf-8")
        assert prose_marker in frozen_doc, frozen_doc
        extracted = architect.extract_and_validate_workpacks(frozen_doc)
        assert extracted["tasks"][1]["goal"] == "Clarified implementation goal preserving architecture prose"
    finally:
        harness.controller.close()


def test_m16_hardening_track_a_design_guidance_blank_rejected_and_cross_project_deliveries_blocked(tmp_path):
    from controller import architect, design_references
    from test_controller_contract import task
    from test_m12_r39_r43_parallel_decomposition_and_composition_contract import _MultiNodeDelivery
    from test_m16_r56_r59_async_lease_and_aesthetic_philosophy_contract import (
        NODE_CORE_GOOD,
        NODE_SERVER_GOOD,
        NODE_THREE_WAY_TEST,
        NODE_UI_GOOD,
        _setup_four_ready_local_tasks,
    )

    # 1) Blank / whitespace / non-string `design_guidance` rejected consistently in both modes.
    for bad_guidance in ("", "   ", 123):
        with pytest.raises((DeliveryError, ValueError)):
            design_references.render_design_catalogue_summary("auto", bad_guidance)  # type: ignore[arg-type]
        for mode in ("quality", "prototype"):
            with pytest.raises((DeliveryError, ValueError)):
                architect.build_architect_prompt(
                    "Build tool",
                    delivery_mode=mode,
                    design_profile="auto",
                    design_guidance=bad_guidance,  # type: ignore[arg-type]
                )

    # 2) Cross-project overwrite inside `COCO_HOME/deliveries/` is rejected even with explicit `output_dir`.
    harness, p_a = _setup_four_ready_local_tasks(
        tmp_path, scope="m16-scope-a", max_concurrent=4, harness_name="codex"
    )
    try:
        acq = p_a.write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="native_lease",
        )
        files = {
            "independent_test": {"tests/app.test.mjs": NODE_THREE_WAY_TEST},
            "dev-core": {"src/core/calc.mjs": NODE_CORE_GOOD},
            "dev-server": {"src/server/router.mjs": NODE_SERVER_GOOD},
            "dev-ui": {"public/view.mjs": NODE_UI_GOOD},
        }
        for grant in acq["granted"]:
            wt = Path(grant["worktree"])
            for rel_path, body in files[grant["task_id"]].items():
                dst = wt / rel_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(body, encoding="utf-8")
            p_a.write("lease.release", releases=[{"attempt_id": grant["attempt_id"], "outcome": "SUCCEEDED"}])
        cv = p_a.write("wave.collect_and_verify", test_runner="node_test")
        assert cv["verification"]["status"] == "PASSED", cv
        mat_a = p_a.read("verification.materialize_local", verification_id=cv["verification"]["verification_id"])
        target_a = Path(mat_a["output_dir"])
        assert target_a.is_dir() and (target_a / "src" / "core" / "calc.mjs").is_file()

        # Register a second project `m16-scope-b` on the SAME `COCO_HOME` and verify it CANNOT clobber `target_a`.
        from itertools import count
        import subprocess
        from controller.core import Caller
        from test_m2_r4_local_verification_contract import commit_files

        operator = Caller("operator", "operator")
        repo_b = tmp_path / "repo-scope-b"
        repo_b.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=repo_b, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_b, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_b, check=True, capture_output=True)
        commit_files(repo_b, {"docs/spec.md": "# Spec B\n", "README.md": "repo b\n"})
        b_ids = count(1)

        def b_write(cmd: str, **payload: object) -> dict:
            return harness.controller.execute(
                cmd,
                {"scope_id": "m16-scope-b", "request_id": f"scope-b-{next(b_ids)}", **payload},
                operator,
            )["result"]

        b_write(
            "project.register",
            expected_absent=True,
            repository_id="local-m16-scope-b",
            name="M16 Scope B",
            target_branch="main",
            workspace=str(repo_b),
            policy={},
        )
        b_write(
            "baseline.confirm",
            expected_revision=0,
            baseline={"requirements": ["REQ-B-01"]},
            raw_message="Approve scope B baseline.",
            actor_id="owner",
        )
        baseline_ref_b = harness.controller.execute(
            "project.status", {"scope_id": "m16-scope-b"}, operator
        )["project"]["baseline_ref"]
        b_write(
            "plan.commit",
            expected_revision=0,
            baseline_ref=baseline_ref_b,
            tasks=[
                task("t-test-b", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-b", owned_paths=["src"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        b_write("run.start", expected_revision=0)
        acq_b1 = b_write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="native_lease",
        )
        t_grant = acq_b1["granted"][0]
        t_wt = Path(t_grant["worktree"])
        (t_wt / "tests").mkdir(parents=True, exist_ok=True)
        (t_wt / "tests" / "b.test.mjs").write_text(
            'import test from "node:test"; test("ok", () => {});\n', encoding="utf-8"
        )
        b_write("lease.release", releases=[{"attempt_id": t_grant["attempt_id"], "outcome": "SUCCEEDED"}])
        oracle_doc = b_write("object.put", kind="oracle_document", content="# Oracle B\n")["object_ref"]
        oracle_rev = b_write("object.put", kind="oracle_review", content="Reviewed B")["object_ref"]
        t_task = harness.controller.execute("task.get", {"scope_id": "m16-scope-b", "task_id": "t-test-b"}, operator)
        b_write(
            "oracle.register",
            task_id="t-test-b",
            expected_revision=t_task["task_revision"],
            author_attempt_id=t_grant["attempt_id"],
            content_ref=t_task["required_object_refs"][0] if t_task.get("required_object_refs") else oracle_doc,
            review_ref=oracle_rev,
            oracle_id="oracle-b",
            target_task_ids=["dev-b"],
        )
        acq_b2 = b_write(
            "wave.acquire",
            config_groups=["local"],
            caller_harness="codex",
            execution_mode="native_lease",
        )
        d_grant = acq_b2["granted"][0]
        d_wt = Path(d_grant["worktree"])
        (d_wt / "src").mkdir(parents=True, exist_ok=True)
        (d_wt / "src" / "b.mjs").write_text("export const b = 1;\n", encoding="utf-8")
        b_write("lease.release", releases=[{"attempt_id": d_grant["attempt_id"], "outcome": "SUCCEEDED"}])
        vb = b_write("wave.collect_and_verify", test_runner="node_test")["verification"]
        assert vb["status"] == "PASSED", vb
        with pytest.raises(DeliveryError) as clash:
            harness.controller.execute(
                "verification.materialize_local",
                {
                    "scope_id": "m16-scope-b",
                    "verification_id": vb["verification_id"],
                    "output_dir": str(target_a),
                },
                operator,
            )
        assert clash.value.code == "WORKSPACE_CONFLICT", clash.value.as_dict()
        assert (target_a / "src" / "core" / "calc.mjs").is_file()
    finally:
        harness.controller.close()


def test_m16_hardening_rereview_p2_fixes_chunked_trailers_compile_cancel_and_daemon_stop_native_lease(tmp_path):
    import asyncio
    import socket
    from controller.core import Caller
    from controller.daemon import Daemon
    from test_m16_r56_r59_async_lease_and_aesthetic_philosophy_contract import _setup_four_ready_local_tasks

    # 1) Chunked trailers exceeding 1 MiB must be rejected with HTTP 413 (not drained unboundedly).
    ws = tmp_path / "ws-trailer"
    (ws / "public").mkdir(parents=True)
    (ws / "public" / "index.html").write_text("<!doctype html><html><body>ok</body></html>\n", encoding="utf-8")
    root_fd = os.open(ws.resolve(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    routes = ui_mock_preview._normalize_mock_routes({"POST /api/upload": {"status": 200, "body": {"ok": True}}})
    handler_cls = ui_mock_preview._make_mock_handler(root_fd, ("public",), routes)
    srv = ui_mock_preview._QuietThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    srv_thread = Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    srv_thread.start()
    try:
        port = srv.server_address[1]
        with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
            sock.settimeout(5.0)
            sock.sendall(b"POST /api/upload HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n")
            trailer_line = b"X-Pad: " + (b"a" * 200) + b"\r\n"
            for _ in range(5600):  # ~1.16 MiB > 1 MiB limit
                try:
                    sock.sendall(trailer_line)
                except OSError:
                    break
            try:
                sock.sendall(b"\r\n")
            except OSError:
                pass
            resp_head = sock.recv(512)
        assert b"413" in resp_head, resp_head
    finally:
        srv.shutdown()
        srv.server_close()
        srv_thread.join(timeout=2.0)
        os.close(root_fd)

    # 2) Cold-cache compilation honors `cancel_event` and reaps `swiftc` immediately.
    fake_swiftc = tmp_path / "fake-swiftc.sh"
    pid_file = tmp_path / "swiftc.pid"
    fake_swiftc.write_text(f"#!/bin/sh\necho $$ > {pid_file}\nexec sleep 30\n", encoding="utf-8")
    os.chmod(fake_swiftc, 0o700)
    cancel_ev = Event()

    def _cancel_compile() -> None:
        end = time.monotonic() + 2.0
        while time.monotonic() < end and not pid_file.is_file():
            time.sleep(0.01)
        time.sleep(0.05)
        cancel_ev.set()

    t_cancel = Thread(target=_cancel_compile, daemon=True)
    t_cancel.start()
    t0 = time.monotonic()
    with pytest.raises(ui_probe._ProbeError) as comp_err:
        ui_probe._compile_macos_webkit_binary(
            str(fake_swiftc),
            tmp_path,
            tmp_path / "out.bin",
            cancel_event=cancel_ev,
        )
    t_cancel.join(timeout=1.0)
    assert comp_err.value.code == "PROBE_CANCELLED"
    assert time.monotonic() - t0 < 3.0
    if pid_file.is_file():
        cpid = int(pid_file.read_text(encoding="utf-8").strip())
        with pytest.raises(ProcessLookupError):
            os.kill(cpid, 0)

    # 3) `daemon.stop(cancel_running=True)` succeeds cleanly when a `native_lease` attempt is open.
    harness, p = _setup_four_ready_local_tasks(
        tmp_path / "dstop", scope="m16-dstop-native", max_concurrent=3, harness_name="codex"
    )
    try:
        acq = p.write(
            "wave.acquire",
            config_groups=["local"],
            task_ids=["dev-core"],
            caller_harness="codex",
            execution_mode="native_lease",
        )
        assert acq["granted"][0]["execution_mode"] == "native_lease"
        home = harness.state_dir
        harness.controller.close()

        d = Daemon(home)
        try:
            d._cancel_open_attempts(Caller("operator", "operator"))
            # Native lease stays intact (host-managed), and no STATE_CONFLICT aborts daemon.stop.
            still_open = d.core.store.get("m16-dstop-native", "attempt", acq["granted"][0]["attempt_id"])
            assert still_open["execution_mode"] == "native_lease"
            assert still_open["state"] == "RUNNING"
        finally:
            d.core.close()
            d.lock.close()
    finally:
        try:
            harness.controller.close()
        except Exception:
            pass
