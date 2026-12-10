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

            # 4. Same-UID symlinked socket file (macOS Codex app-server-control.sock layout) is accepted,
            #    while symlinked app-server-control directory is rejected.
            with _short_socket_dir() as symlink_home:
                sdir = symlink_home / "app-server-control"
                sdir.mkdir(parents=True)
                (sdir / "app-server-control.sock").symlink_to(sock_path)
                monkeypatch.setenv("CODEX_HOME", str(symlink_home))
                sym_resolved = cli_main._codex_remote()
                assert sym_resolved is not None and Path(sym_resolved.removeprefix("unix://")).resolve() == sock_path.resolve(), sym_resolved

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
    assert res["reason"] == "WAKEUP_EXIT_NONZERO" and "error_excerpt" not in res, res
    assert "database is busy" not in json.dumps(res)
    assert int(counter.read_text()) == 1

    # 3. Remote auto tries queue first, then retries resume on a writer conflict before forking
    #    with the optional model and reasoning_effort and without `--remote`.
    real_time = wakeup_harnesses.time

    class _WakeupTimeProxy:
        def __getattr__(self, name):
            return getattr(real_time, name)

        def sleep(self, _s):
            return None

    monkeypatch.setattr(wakeup_harnesses, "time", _WakeupTimeProxy())
    fork_bin = tmp_path / "fork-bin"
    fork_log = tmp_path / "fork-calls.jsonl"
    _make_executable(
        fork_bin / "codex",
        f"""
import json, sys
from pathlib import Path
msg = sys.stdin.read()
argv = sys.argv[1:]
with Path({str(fork_log)!r}).open('a', encoding='utf-8') as f:
    f.write(json.dumps({{'argv': argv, 'stdin': msg}}) + '\\n')
if argv[:2] == ['exec', 'resume']:
    sys.stderr.write('Error: thread/resume failed: thread {session} already has an active writer (code -32600)\\n')
    raise SystemExit(1)
if argv[:2] == ['exec', 'fork']:
    print('FORK_OK')
    raise SystemExit(0)
raise SystemExit(2)
""",
    )
    monkeypatch.setenv("PATH", f"{fork_bin}{os.pathsep}{orig_path}")
    fork_res = wakeup_harnesses.dispatch_wakeup(
        {
            "harness": "codex",
            "session_id": session,
            "remote": "ws://127.0.0.1:9123",
            "model": "gpt-6.2-sol",
            "reasoning_effort": "ultra",
        },
        "Wave completed.",
        payload=payload,
    )
    assert fork_res["delivered"] is True and fork_res["status"] == "DELIVERED", fork_res
    assert fork_res.get("fallback") == "fork" and fork_res.get("fallback_reason") == "ACTIVE_WRITER_CONFLICT", fork_res
    calls = [json.loads(ln) for ln in fork_log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 4 and calls[0]["argv"][0] == "queue", calls
    assert [call["argv"][:2] for call in calls[1:3]] == [["exec", "resume"], ["exec", "resume"]], calls
    assert calls[-1]["argv"][:3] == ["exec", "fork", "--skip-git-repo-check"], calls[-1]["argv"]
    assert "--remote" not in calls[-1]["argv"], calls[-1]["argv"]
    assert "-m" in calls[-1]["argv"] and "gpt-6.2-sol" in calls[-1]["argv"], calls[-1]["argv"]
    assert 'model_reasoning_effort="ultra"' in calls[-1]["argv"], calls[-1]["argv"]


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


def test_m17_wave_start_attaches_to_inflight_cli_attempt_and_session_yield_accepts_wave_job_id(tmp_path):
    from controller.core import Caller
    from test_controller_contract import ControllerFixture, task
    from test_m12_r39_r43_parallel_decomposition_and_composition_contract import _MultiNodeDelivery

    ctrl_dir = tmp_path / "ctrl-hybrid"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        pool = {
            "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"}],
            "develop": [
                {"model": "gpt-6.2-sol", "effort": "high", "harness": "codex_exec"},
                {"model": "gemini-4-hydrogen-high", "effort": "high", "harness": "agy_exec"},
            ],
        }
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo-hybrid",
            scope="m17-hybrid",
            tasks=[
                task("t-test", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local",
                   "resource_policy": {"constraints": {"harness": "codex"}}},
                task("dev-be", owned_paths=["server"])
                | {"role": "develop", "kind": "change", "deliver_to": "local",
                   "resource_policy": {"constraints": {"harness": "codex"}}},
                task("dev-ui", owned_paths=["public"])
                | {"role": "develop", "kind": "change", "deliver_to": "local",
                   "resource_policy": {"constraints": {"harness": "agy", "model": "hydrogen"}}},
            ],
        )
        cfg = {"schemaVersion": 1, "groups": {"g": {"maxConcurrent": 4, "pool": pool}}}
        harness.resource_source.write_text(json.dumps(cfg), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)
        for h_name in ("codex_exec", "agy_exec"):
            p.write("resources.observe", scope_id="authority",
                    observation={"signal": "HOST_EXPOSED", "source": "test", "harness": h_name})
        p.produce_git("t-test", {"tests/app.test.mjs": "export const ok = true;\n"})
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-be", "dev-ui"])

        # Acquire mixed wave: dev-be gets native_lease, dev-ui gets cli_sandbox (agy_exec).
        acq = p.write("wave.acquire", config_groups=["g"], caller_harness="codex", execution_mode="auto")
        by_task = {g["task_id"]: g for g in acq["granted"]}
        assert by_task["dev-be"]["execution_mode"] == "native_lease"
        assert by_task["dev-ui"]["execution_mode"] == "cli_sandbox"

        # Simulate daemon starting the cli_sandbox dev-ui attempt into RUNNING.
        ui_att = p.read("subagent.status", attempt_id=by_task["dev-ui"]["attempt_id"])
        ui_begun = harness.controller.execute(
            "subagent.start",
            {
                "scope_id": p.scope,
                "request_id": "start-ui-cli",
                "attempt_id": ui_att["attempt_id"],
                "expected_revision": ui_att["revision"],
                "ticket": ui_att["ticket"],
                "plan_digest": ui_att["plan_digest"],
            },
            harness.operator,
            daemon_managed=True,
        )["result"]
        harness.controller.execute(
            "subagent.bind",
            {
                "scope_id": p.scope,
                "request_id": "bind-ui-cli",
                "attempt_id": ui_begun["attempt_id"],
                "expected_revision": ui_begun["revision"],
                "handle": "agy-cli-1",
            },
            Caller("controller-runner", "operator"),
        )

        # Finish dev-be native lease -> OUTPUT_READY while dev-ui cli_sandbox is still RUNNING.
        (Path(by_task["dev-be"]["worktree"]) / "server").mkdir(parents=True, exist_ok=True)
        (Path(by_task["dev-be"]["worktree"]) / "server" / "api.mjs").write_text("export const x = 1;\n", encoding="utf-8")
        p.write("lease.release", releases=[{"attempt_id": by_task["dev-be"]["attempt_id"], "outcome": "SUCCEEDED"}])

        # wave.start with no task_ids attaches to the already-open cli_sandbox dev-ui attempt!
        wj = p.write("wave.start", config_groups=["g"], auto_verify=True)
        assert by_task["dev-ui"]["attempt_id"] in wj["watched_attempt_ids"], wj

        # Bind leader session and yield waiting_on=[wave_job_id] cleanly (no ACTIONABLE_WORK or DEPENDENCY_UNSATISFIED).
        bound = p.write("session.bind", session_id="leader-1", harness="codex", capabilities={})
        yielded = p.write(
            "session.yield",
            session_id="leader-1",
            expected_revision=bound["revision"],
            waiting_on=[wj["wave_job_id"]],
            resume_trigger="CoCo callback",
            next_action="Inspect wave.status",
        )
        assert yielded["waiting_on"] == [wj["wave_job_id"]], yielded

        # Unscoped auto_verify completion-race: even if all tasks finished right before wave.start,
        # wave.start + session.yield still succeeds for the verifiable OUTPUT_READY group.
        ui_res_wt = Path(by_task["dev-ui"]["worktree"])
        (ui_res_wt / "public").mkdir(parents=True, exist_ok=True)
        (ui_res_wt / "public" / "index.html").write_text("<html><body>ok</body></html>\n", encoding="utf-8")
        from test_m2_r4_local_verification_contract import commit_files
        ui_sha = commit_files(ui_res_wt, {"public/index.html": "<html><body>ok</body></html>\n"})
        ui_task = p.get("dev-ui")
        harness.controller.execute(
            "task.submit_result",
            {
                "scope_id": p.scope,
                "request_id": "res-ui-cli",
                "attempt_id": by_task["dev-ui"]["attempt_id"],
                "expected_revision": ui_task["task_revision"],
                "execution_ended": True,
                "exit_code": 0,
                "manifest": {
                    "schema_version": 1,
                    "project_id": p.scope,
                    "task_id": "dev-ui",
                    "task_revision": ui_task["task_revision"],
                    "task_brief_digest": ui_task["brief_digest"],
                    "attempt_id": by_task["dev-ui"]["attempt_id"],
                    "authority_epoch": p.read("project.status")["project"]["epoch"],
                    "outcome": "OUTPUT_READY",
                    "outputs": [{"kind": "git_commit", "ref": ui_sha}],
                },
            },
            Caller("controller-runner", "operator"),
        )
        # Mark first wave COMPLETED so only a brand-new post-completion wave_job is RUNNING.
        wj_rec = harness.controller.store.get(p.scope, "wave_job", wj["wave_job_id"])
        harness.controller.save(p.scope, "wave_job", wj["wave_job_id"], {**wj_rec, "status": "COMPLETED"})
        wj2 = p.write("wave.start", config_groups=["g"], auto_verify=True)
        assert wj2["watched_attempt_ids"] == [] and wj2["dispatch"]["pending_task_ids"] == [], wj2
        yielded2 = p.write(
            "session.yield",
            session_id="leader-1",
            expected_revision=yielded["revision"],
            waiting_on=[wj2["wave_job_id"]],
            resume_trigger="CoCo completion-race auto_verify callback",
            next_action="Inspect verification",
        )
        assert yielded2["waiting_on"] == [wj2["wave_job_id"]], yielded2

        # Deferred wave must NOT exempt OUTPUT_READY tasks from ACTIONABLE_WORK.
        wj2_rec = harness.controller.store.get(p.scope, "wave_job", wj2["wave_job_id"])
        harness.controller.save(
            p.scope, "wave_job", wj2["wave_job_id"],
            {**wj2_rec, "dispatch": {**wj2_rec["dispatch"], "deferred": [{"task_id": "x", "reason": "CAPACITY_LIMITED"}]}},
        )
        from controller.errors import DeliveryError
        with pytest.raises(DeliveryError) as err_info:
            p.write(
                "session.yield",
                session_id="leader-1",
                expected_revision=yielded2["revision"],
                waiting_on=[wj2["wave_job_id"]],
                resume_trigger="Should fail",
                next_action="Should fail",
            )
        assert err_info.value.code == "ACTIONABLE_WORK"
    finally:
        harness.controller.close()
