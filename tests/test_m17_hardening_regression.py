"""Targeted hardening regression tests for CoCo M17 Track A cross-review fixes."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import socket
import sys
from tempfile import TemporaryDirectory
import time

import pytest

import adapters.wakeup_harnesses as wakeup_harnesses
import cli.main as cli_main
import controller.local_verification as local_verification
from controller.resources import ResourceManager, resource_admission_inputs, resource_selection
import controller.ui_probe as ui_probe
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import _make_executable
from test_m15_r52_r55_design_exemplars_and_visual_qa_contract import (
    CLEAN_WORKBENCH_HTML,
    _make_png_with_ancillary_text,
)


@contextmanager
def _short_socket_dir():
    base = "/tmp" if Path("/tmp").is_dir() and os.access("/tmp", os.W_OK) else None
    with TemporaryDirectory(prefix="cc17h-", dir=base) as raw_dir:
        yield Path(raw_dir)


def test_m17_codex_remote_validates_env_symlinks_and_socket_liveness(tmp_path, monkeypatch):
    # 1. Invalid CODEX_REMOTE values fail closed (None), never injected.
    for bad_remote in ("auto", "http://127.0.0.1:9999", "ws://evil.example:9999", "unix:///tmp/../etc/passwd"):
        monkeypatch.setenv("CODEX_REMOTE", bad_remote)
        assert cli_main._codex_remote() is None, bad_remote

    monkeypatch.setenv("CODEX_REMOTE", "ws://127.0.0.1:9123")
    assert cli_main._codex_remote() == "ws://127.0.0.1:9123"
    monkeypatch.delenv("CODEX_REMOTE", raising=False)

    # 2. Dead/stale Unix socket (bound then closed, not listening) returns None.
    with _short_socket_dir() as codex_home:
        sock_dir = codex_home / "app-server-control"
        sock_dir.mkdir(parents=True)
        sock_path = sock_dir / "app-server-control.sock"
        dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        dead.bind(str(sock_path))
        dead.close()
        monkeypatch.setenv("CODEX_HOME", str(codex_home))
        assert cli_main._codex_remote() is None

        # 3. Live listening Unix socket resolves cleanly.
        sock_path.unlink()
        live = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            live.bind(str(sock_path))
            live.listen(1)
            resolved = cli_main._codex_remote()
            assert resolved is not None and resolved.startswith("unix:///"), resolved
            assert Path(resolved.removeprefix("unix://")).resolve() == sock_path.resolve()

            # 4. Symlinked socket file and symlinked app-server-control dir are rejected.
            with _short_socket_dir() as symlink_home:
                sdir = symlink_home / "app-server-control"
                sdir.mkdir(parents=True)
                (sdir / "app-server-control.sock").symlink_to(sock_path)
                monkeypatch.setenv("CODEX_HOME", str(symlink_home))
                assert cli_main._codex_remote() is None

            with _short_socket_dir() as symlink_dir_home:
                (symlink_dir_home / "app-server-control").symlink_to(sock_dir)
                monkeypatch.setenv("CODEX_HOME", str(symlink_dir_home))
                assert cli_main._codex_remote() is None
        finally:
            live.close()

    # 5. Traversal in CODEX_HOME rejected; whitespace CODEX_HOME treated as unset.
    monkeypatch.setenv("CODEX_HOME", "/tmp/../etc")
    assert cli_main._codex_remote() is None
    monkeypatch.setenv("CODEX_HOME", "   ")
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    assert cli_main._codex_remote() is None


def test_m17_multi_layer_constraint_intersection_handles_aliases_and_model_families(tmp_path):
    cfg = tmp_path / "resources.json"
    cfg.write_text(json.dumps({
        "schemaVersion": 1,
        "groups": {
            "local": {
                "maxConcurrent": 4,
                "pool": {
                    "develop": [
                        {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
                        {"model": "gemini-4-hydrogen-high", "effort": "high", "harness": "agy_exec"},
                        {"model": "gemini-4-hydrogen-low", "effort": "low", "harness": "agy_exec"},
                    ]
                },
            }
        },
    }), encoding="utf-8")
    manager = ResourceManager(cfg)
    manager.observe("HOST_EXPOSED", source="test", harness="codex_exec")
    manager.observe("HOST_EXPOSED", source="test", harness="agy_exec")

    # 1. Project policy allows ["agy", "codex"], task pins ["agy_exec"] + model ["hydrogen"],
    #    call narrows model to ["gemini-4-hydrogen-high"] -> preserves agy_exec + gemini-4-hydrogen-high only.
    project = {"policy": {"resources": {"constraints": {"harness": ["agy", "codex"], "model": ["hydrogen"]}}}}
    task_rec = {"role": "develop", "resource_policy": {"constraints": {"harness": "agy_exec", "model": "gemini-4-hydrogen-high"}}}
    admission = resource_admission_inputs(project, task_rec)
    assert admission["constraints"]["harness"] == ["agy"], admission
    assert admission["constraints"]["model"] == ["gemini-4-hydrogen-high"], admission

    groups, constraints, _ = resource_selection(project, task_rec, "develop", ["local"], {"model": ["agy-hydrogen"]})
    assert constraints["harness"] == ["agy"], constraints
    assert constraints["model"] == ["gemini-4-hydrogen-high"], constraints

    cands = manager.candidates("develop", groups, constraints=constraints)
    models = [(c["entry"]["harness"], c["entry"]["model"]) for c in cands["candidates"]]
    assert models == [("agy_exec", "gemini-4-hydrogen-high")], models

    # 2. Symmetric order: project pins specific suffix, task specifies alias base -> keeps specific suffix.
    project_specific = {"policy": {"resources": {"constraints": {"model": ["gemini-4-hydrogen-high"]}}}}
    task_base = {"role": "develop", "resource_policy": {"constraints": {"model": ["hydrogen"]}}}
    _, c_sym, _ = resource_selection(project_specific, task_base, "develop", ["local"], None)
    assert c_sym["model"] == ["gemini-4-hydrogen-high"], c_sym

    # 3. Conflicting effort suffixes intersect to empty set (matches nothing).
    project_low = {"policy": {"resources": {"constraints": {"model": ["gemini-4-hydrogen-low"]}}}}
    task_high = {"role": "develop", "resource_policy": {"constraints": {"model": ["gemini-4-hydrogen-high"]}}}
    _, c_empty, _ = resource_selection(project_low, task_high, "develop", ["local"], None)
    assert c_empty["model"] == [], c_empty
    assert manager.candidates("develop", ["local"], constraints=c_empty)["candidates"] == []

    # 4. Alias-only intersection ("hydrogen" & "agy-hydrogen") -> canonical base "gemini-4-hydrogen".
    _, c_alias, _ = resource_selection(
        {"policy": {"resources": {"constraints": {"model": ["hydrogen"]}}}},
        {"role": "develop", "resource_policy": {"constraints": {"model": ["agy-hydrogen"]}}},
        "develop", ["local"], None,
    )
    assert c_alias["model"] == ["gemini-4-hydrogen"], c_alias


def test_m17_wakeup_large_stdin_detached_and_busy_regex_precision(tmp_path, monkeypatch):
    orig_path = os.environ.get("PATH", "")
    session = "0195a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
    payload = {"wave_job_id": "wj-h1", "status": "COMPLETED"}

    # 1. Large (>128 KiB) stdin delivered cleanly via unlinked TemporaryFile even when child sleeps before reading.
    big_msg = "CoCo wave completed: " + ("X" * 160_000)
    big_bin = tmp_path / "big-bin"
    big_marker = tmp_path / "big-stdin-len.txt"
    _make_executable(
        big_bin / "codex",
        f"""
import sys, time
from pathlib import Path
time.sleep(3.5)
data = sys.stdin.read()
Path({str(big_marker)!r}).write_text(str(len(data)), encoding='utf-8')
""",
    )
    monkeypatch.setenv("PATH", f"{big_bin}{os.pathsep}{orig_path}")
    pid = None
    try:
        t0 = time.monotonic()
        receipt = wakeup_harnesses.dispatch_wakeup(
            {"harness": "codex", "session_id": session}, big_msg, payload=payload
        )
        assert time.monotonic() - t0 < 3.4
        assert receipt["delivered"] is True and receipt.get("detached") is True, receipt
        pid = receipt.get("pid")
        deadline = time.monotonic() + 5.0
        while not big_marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert big_marker.is_file() and int(big_marker.read_text(encoding="utf-8")) == len(big_msg)
    finally:
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    # 2. Non-session "database is busy" does NOT trigger false busy retry.
    db_busy_bin = tmp_path / "db-busy-bin"
    counter = tmp_path / "db-busy-count.txt"
    _make_executable(
        db_busy_bin / "codex",
        f"""
import sys
from pathlib import Path
_ = sys.stdin.read()
p = Path({str(counter)!r})
n = int(p.read_text()) + 1 if p.exists() else 1
p.write_text(str(n))
sys.stderr.write('sqlite3.OperationalError: database is busy\\n' + ('Z' * 100_000))
raise SystemExit(1)
""",
    )
    monkeypatch.setenv("PATH", f"{db_busy_bin}{os.pathsep}{orig_path}")
    res = wakeup_harnesses.dispatch_wakeup({"harness": "codex", "session_id": session}, "Wave done", payload=payload)
    assert res["delivered"] is False and res["status"] == "FAILED"
    assert int(counter.read_text()) == 1


def test_m17_playwright_cache_hardening_and_unresolved_scratch_probe_persist(tmp_path, monkeypatch):
    # 1. Playwright cache rejects relative, traversal, symlink, and falls closed when explicit env is invalid.
    real_home = tmp_path / "host-home"
    default_cache = real_home / ("Library/Caches/ms-playwright" if sys.platform == "darwin" else ".cache/ms-playwright")
    default_cache.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(real_home))
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    assert local_verification._playwright_cache_dir() == default_cache.resolve()

    symlink_cache = tmp_path / "symlink-cache"
    symlink_cache.symlink_to(default_cache)
    for bad in ("relative/ms-playwright", "/tmp/../tmp", str(symlink_cache), str(tmp_path / "missing")):
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", bad)
        assert local_verification._playwright_cache_dir() is None, bad

    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setenv("HOME", "relative-home")
    assert local_verification._playwright_cache_dir() is None

    # 2. Single-viewport _run_ui_probe persists screenshot cleanly even when `scratch` is an unresolved symlink.
    repo = tmp_path / "repo"
    (repo / "public").mkdir(parents=True)
    (repo / "public" / "index.html").write_text(CLEAN_WORKBENCH_HTML, encoding="utf-8")
    real_scratch = tmp_path / "real-scratch"
    real_scratch.mkdir()
    link_scratch = tmp_path / "link-scratch"
    link_scratch.symlink_to(real_scratch)
    home = tmp_path / "coco-home"
    home.mkdir(mode=0o700)

    png_bytes = _make_png_with_ancillary_text("m17-hardening")

    def fake_run_probe(argv):
        out_arg = Path(argv[argv.index("--out") + 1])
        out_arg.parent.mkdir(parents=True, exist_ok=True)
        out_arg.write_bytes(png_bytes)
        return 0, {
            "ok": True,
            "viewport": {"width": 1440, "height": 900},
            "screenshot_path": str(out_arg),
            "audit_passed": True,
            "audit_issues": [],
            "ergonomics_warnings": [],
        }

    monkeypatch.setattr(ui_probe, "run_probe", fake_run_probe)
    receipt = local_verification._run_ui_probe(
        repo,
        {
            "html": "public/index.html",
            "inline_assets": True,
            "viewports": ["1440x900"],
            "wait_ms": 200,
            "audit": True,
            "strict_ergonomics": True,
            "eval_js": None,
        },
        link_scratch,
        {},
        home=home,
        scope="m17-hardening",
    )
    assert receipt["ok"] is True, receipt
    shots = receipt.get("artifacts", {}).get("screenshots", [])
    assert len(shots) == 1 and shots[0]["viewport"] == "1440x900", receipt
