"""Hardening regression tests for M13 (Beta 10) cross-family review findings."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import sys
from types import SimpleNamespace
import zlib

import pytest

from controller import context as ctx_mod
from controller import local_verification
from controller import ui_probe
from controller.core import Caller
from controller.daemon import Daemon
from controller.errors import DeliveryError
from controller.github_flow import GitHubFlow
from controller.storage import canonical, digest
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import _MultiNodeDelivery
from test_m13_r44_r47_autonomous_wave_and_aesthetic_gate_contract import (
    CLEAN_UI_CSS,
    CLEAN_UI_HTML,
    NODE_CORE_GOOD,
    NODE_CORE_ONLY_TEST,
    NODE_SERVER_GOOD,
    NODE_SERVER_THROWING,
    NODE_THREE_WAY_TEST,
    NODE_TWO_WAY_TEST,
    NODE_UI_GOOD,
    _write_five_tier_pool,
)


def _parse_cli_payload(command: str) -> tuple[str, dict]:
    tokens = shlex.split(command)
    idx = tokens.index("--payload")
    return tokens[idx - 1], json.loads(tokens[idx + 1])


def test_m13_h1_baseline_pem_private_key_fully_redacted_terminated_and_unterminated(tmp_path):
    pem_body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQDummySecretBodyLine1\nDummySecretBodyLine2=="
    terminated = (
        "Requirement A\n"
        "-----BEGIN RSA PRIVATE KEY-----\n"
        f"{pem_body}\n"
        "-----END RSA PRIVATE KEY-----\n"
        "Requirement B"
    )
    unterminated = (
        "Requirement C\n"
        "-----BEGIN PRIVATE KEY-----\n"
        f"{pem_body}\n"
        "TrailingTailSecret12345"
    )
    cleaned_term = ctx_mod._scrub_baseline_text(terminated)
    assert "Requirement A" in cleaned_term and "Requirement B" in cleaned_term
    assert "DummySecretBodyLine1" not in cleaned_term
    assert "DummySecretBodyLine2" not in cleaned_term
    assert "END RSA PRIVATE KEY" not in cleaned_term
    assert "[REDACTED]" in cleaned_term

    cleaned_unterm = ctx_mod._scrub_baseline_text(unterminated)
    assert "Requirement C" in cleaned_unterm
    assert "DummySecretBodyLine1" not in cleaned_unterm
    assert "TrailingTailSecret12345" not in cleaned_unterm
    assert "[REDACTED]" in cleaned_unterm

    # Also verify full JSON baseline object scrubbing through `_baseline_content_for_context`.
    harness = ControllerFixture(tmp_path)
    try:
        ref = harness.controller.store.object_put(
            "pem-scope",
            json.dumps({"requirements": [terminated, unterminated]}).encode("utf-8"),
        )
        rendered = ctx_mod._baseline_content_for_context(harness.controller.store, "pem-scope", ref)
        assert rendered and "Requirement A" in rendered and "Requirement C" in rendered
        assert "DummySecretBodyLine1" not in rendered and "TrailingTailSecret12345" not in rendered
    finally:
        harness.controller.close()


def test_m13_h2_large_baseline_trims_before_retry_instructions(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        base = commit_files(repo, {"README.md": "# Budget priority fixture\n"})
        harness.write(
            "project.register",
            "m13-budget",
            caller=harness.operator,
            expected_absent=True,
            repository_id="local-m13-budget",
            name="Budget Priority Test",
            target_branch="main",
            workspace=str(repo),
            policy={"context_budget_bytes": 16384},
        )
        big_reqs = [f"REQ-{i:04d}: " + ("specification-detail-" * 6) for i in range(120)]
        harness.write(
            "baseline.confirm",
            "m13-budget",
            expected_revision=0,
            baseline={"requirements": big_reqs},
            raw_message="Approve large baseline",
            actor_id="owner",
        )
        bref = harness.query("project.status", "m13-budget")["project"]["baseline_ref"]
        harness.write(
            "plan.commit",
            "m13-budget",
            expected_revision=0,
            baseline_ref=bref,
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        harness.write("run.start", "m13-budget", expected_revision=0)
        harness.observe_native()

        # Produce minimal oracle & completed local dev-ui, then reopen with explicit retry reason.
        t_att = harness.write(
            "task.dispatch",
            "m13-budget",
            task_id="t-test",
            expected_revision=1,
            config_groups=["g"],
            workspace_prepare={"branch": "coco/t-test", "base_commit": base},
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]["attempt"]
        beg = harness.write(
            "subagent.begin", "m13-budget", attempt_id=t_att["attempt_id"],
            expected_revision=t_att["revision"], ticket=t_att["ticket"], plan_digest=t_att["plan_digest"],
        )["result"]
        run = harness.write(
            "subagent.bind", "m13-budget", attempt_id=beg["attempt_id"],
            expected_revision=beg["revision"], handle=f"h:{beg['attempt_id']}",
        )["result"]
        t_rec = harness.query("task.get", "m13-budget", task_id="t-test")
        t_sha = commit_files(Path(t_rec["workspace"]), {"tests/a.test.mjs": NODE_CORE_ONLY_TEST})
        epoch = harness.query("project.status", "m13-budget")["project"]["epoch"]
        harness.write(
            "task.submit_result", "m13-budget", attempt_id=run["attempt_id"],
            expected_revision=t_rec["task_revision"], execution_ended=True, exit_code=0,
            manifest={
                "schema_version": 1, "project_id": "m13-budget", "task_id": "t-test",
                "task_revision": t_rec["task_revision"], "task_brief_digest": t_rec["brief_digest"],
                "attempt_id": run["attempt_id"], "authority_epoch": epoch,
                "outcome": "OUTPUT_READY", "outputs": [{"kind": "git_commit", "ref": t_sha}],
            },
        )
        t_rec = harness.query("task.get", "m13-budget", task_id="t-test")
        content_ref = json.loads(
            harness.query("object.get", "m13-budget", object_ref=t_rec["output_manifest_ref"])["content"]
        )["outputs"][0]["ref"]
        rev_ref = harness.write("object.put", "m13-budget", content="ok")["result"]["object_ref"]
        harness.write(
            "oracle.register", "m13-budget", task_id="t-test", expected_revision=t_rec["task_revision"],
            author_attempt_id=t_rec["current_attempt_id"], content_ref=content_ref, review_ref=rev_ref,
            oracle_id="oracle-b", target_task_ids=["dev-ui"],
        )

        # Dispatch dev-ui, fail it so we can retry with a clear reason under tight budget.
        d_att = harness.write(
            "task.dispatch", "m13-budget", task_id="dev-ui",
            expected_revision=harness.query("task.get", "m13-budget", task_id="dev-ui")["task_revision"],
            config_groups=["g"], workspace_prepare={"branch": "coco/dev-ui", "base_commit": base},
            invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]["attempt"]
        d_beg = harness.write(
            "subagent.begin", "m13-budget", attempt_id=d_att["attempt_id"],
            expected_revision=d_att["revision"], ticket=d_att["ticket"], plan_digest=d_att["plan_digest"],
        )["result"]
        d_run = harness.write(
            "subagent.bind", "m13-budget", attempt_id=d_beg["attempt_id"],
            expected_revision=d_beg["revision"], handle=f"h:{d_beg['attempt_id']}",
        )["result"]
        harness.write(
            "task.submit_result", "m13-budget", attempt_id=d_run["attempt_id"],
            expected_revision=harness.query("task.get", "m13-budget", task_id="dev-ui")["task_revision"],
            execution_ended=True, exit_code=0, manifest={"invalid": True},
        )
        retry_msg = "Preserve this exact post-review fix instruction for worker"
        d_blk = harness.query("task.get", "m13-budget", task_id="dev-ui")
        harness.write(
            "task.retry", "m13-budget", task_id="dev-ui", expected_revision=d_blk["revision"], reason=retry_msg,
        )
        d_att2 = harness.write(
            "task.dispatch", "m13-budget", task_id="dev-ui",
            expected_revision=harness.query("task.get", "m13-budget", task_id="dev-ui")["task_revision"],
            config_groups=["g"], invocation={"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"},
        )["result"]["attempt"]
        ctx = harness.query("task.context", "m13-budget", task_id="dev-ui", attempt_id=d_att2["attempt_id"])
        assert len(canonical(ctx).encode("utf-8")) <= 16384
        assert (ctx.get("retry_context") or {}).get("retry_reason") == retry_msg, ctx.get("retry_context")
    finally:
        harness.controller.close()


def test_m13_h3_corrupt_or_missing_baseline_ref_fails_closed(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-corrupt")
        bref = p.read("project.status")["project"]["baseline_ref"]
        obj_path = harness.controller.store.root / "projects" / digest("m13-corrupt") / "objects" / bref
        assert obj_path.is_file()

        # Tamper with confirmed baseline object -> must raise OBJECT_CORRUPT, not silently omit.
        obj_path.write_bytes(b'{"tampered": true}')
        with pytest.raises(DeliveryError) as corrupt_err:
            p.dispatch("t-test")
        assert corrupt_err.value.code == "OBJECT_CORRUPT", corrupt_err.value.as_dict()

        # Delete confirmed baseline object -> must raise RECOVERY_INCOMPLETE.
        obj_path.unlink()
        with pytest.raises(DeliveryError) as missing_err:
            p.dispatch("t-test")
        assert missing_err.value.code == "RECOVERY_INCOMPLETE", missing_err.value.as_dict()
    finally:
        harness.controller.close()


def test_m13_h4_symlinked_home_ui_probe_and_suspect_query_fragment_attribution(tmp_path, monkeypatch):
    if not (sys.platform == "darwin" and shutil.which("swiftc")):
        def _minimal_png() -> bytes:
            def _chunk(tag: bytes, data: bytes) -> bytes:
                body = tag + data
                return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

            ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
            idat = zlib.compress(b"\x00\x20\x40\x60")
            return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")

        def _fake_run_probe(argv: list[str]) -> tuple[int, dict]:
            out_arg = Path(argv[argv.index("--out") + 1])
            vp_arg = argv[argv.index("--viewports") + 1]
            viewports = ui_probe._parse_viewports(vp_arg)
            entries = []
            for width, height in viewports:
                vp_out = ui_probe._resolve_viewport_out_path(out_arg, width, height, multi=True)
                assert vp_out is not None
                vp_out.parent.mkdir(parents=True, exist_ok=True)
                vp_out.write_bytes(_minimal_png())
                entries.append(
                    {
                        "ok": True,
                        "viewport": {"width": width, "height": height},
                        "screenshot_path": str(vp_out.resolve()),
                        "console_errors": [],
                        "page_errors": [],
                        "dom_metrics": {
                            "title": "Symlink Home Probe",
                            "root_text_len": 24,
                            "scroll_width": width,
                            "client_width": width,
                            "horizontal_overflow": False,
                            "interactive_count": 1,
                        },
                        "eval_result": None,
                        "audit": {"ergonomics": {"applicable": False, "signals": [], "visual_telemetry": {}}},
                        "audit_passed": True,
                        "audit_issues": [],
                    }
                )
            return 0, {
                "ok": True,
                "engine": "mock-webkit-non-darwin",
                "target": argv[argv.index("--html") + 1],
                "viewports": entries,
                "audit_passed": True,
                "audit_issues": [],
                "ergonomics_warnings": [],
            }

        monkeypatch.setattr(ui_probe, "run_probe", _fake_run_probe)

    real_home = tmp_path / "real-home"
    real_home.mkdir()
    os.chmod(real_home, 0o700)
    symlink_home = tmp_path / "sym-home"
    symlink_home.symlink_to(real_home)

    ctrl_dir = tmp_path / "ctrl"
    ctrl_dir.mkdir()
    harness = ControllerFixture(ctrl_dir)
    try:
        harness.controller.home = symlink_home
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo",
            scope="m13-sym",
            tasks=[
                task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
                task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-sym", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/index.html": CLEAN_UI_HTML, "public/styles.css": CLEAN_UI_CSS})

        res = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-ui"],
            ui_probe={"html": "public/index.html", "inline_assets": True, "viewports": ["1440x900", "390x844"], "audit": True},
            wall_seconds=60,
        )
        assert res["status"] == "PASSED", res
        assert res["ui_probe_result"]["ok"] is True and res["ui_probe_result"]["audit_passed"] is True, res["ui_probe_result"]

        # Verify query/fragment URL path matching (`?v=2`, `#L10`) in `_suspect_develops`.
        develops = [
            {"task_id": "dev-a", "owned_paths": ["web/app.js"]},
            {"task_id": "dev-b", "owned_paths": ["web/other.js"]},
        ]
        ev_query = {
            "status": "FAILED",
            "failure_class": "VERIFICATION_TESTS_FAILED",
            "stdout": "TypeError at web/app.js?v=2: unexpected token",
            "stderr": "",
            "failed_cases": [],
        }
        assert local_verification._suspect_develops(ev_query, develops, Path("/private/tmp/repo"), None) == ["dev-a"]
        ev_frag = {**ev_query, "stdout": "Assertion failed at web/other.js#L10"}
        assert local_verification._suspect_develops(ev_frag, develops, Path("/private/tmp/repo"), None) == ["dev-b"]
    finally:
        harness.controller.close()


def test_m13_h5_cancel_unstarted_verification_retry_then_escalate_does_not_wedge(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"]) | {
                "role": "develop", "kind": "change", "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "medium"}},
            },
            task("dev-server", owned_paths=["src/server"]) | {
                "role": "develop", "kind": "change", "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "medium"}},
            },
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-unstarted-esc", tasks=tasks)
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_TWO_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-ue", target_task_ids=["dev-core", "dev-server"])
        _write_five_tier_pool(harness, max_concurrent=4)

        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_THROWING})
        failed = p.write(
            "verification.local", test_task_id="t-test", develop_task_ids=["dev-core", "dev-server"], wall_seconds=30,
        )
        assert failed["status"] == "FAILED" and failed["suspect_develop_task_ids"] == ["dev-server"]

        # Retry 1 (non-escalated), dispatch A2, begin & cancel A2 before starting (not_started=True).
        srv1 = p.get("dev-server")
        p.write("task.retry", task_id="dev-server", expected_revision=srv1["revision"], reason="First retry")
        a2 = p.dispatch("dev-server")
        a2_beg = p.write(
            "subagent.begin", attempt_id=a2["attempt_id"], expected_revision=a2["revision"],
            ticket=a2["ticket"], plan_digest=a2["plan_digest"],
        )
        a2_can = p.write(
            "subagent.cancel", attempt_id=a2_beg["attempt_id"], expected_revision=a2_beg["revision"],
            reason="Cancel before start",
        )
        ev_ref = p.object("cancelled before start")
        p.write(
            "subagent.confirm_exit", attempt_id=a2_can["attempt_id"], expected_revision=a2_can["revision"],
            exit_code=1, evidence_ref=ev_ref, not_started=True, failure_class="CANCELLED_BEFORE_START",
        )
        a2_rec = p.read("subagent.status", attempt_id=a2["attempt_id"])
        assert a2_rec["state"] == "CANCELLED" and a2_rec["not_started"] is True

        # Retry 2 with escalate_effort=True MUST align retry_from_attempt_id and dispatch cleanly at "high"!
        srv2 = p.get("dev-server")
        retried = p.write(
            "task.retry", task_id="dev-server", expected_revision=srv2["revision"],
            reason="Escalate after unstarted cancel", escalate_effort=True,
        )
        assert retried["retry_from_attempt_id"] == a2["attempt_id"]
        assert retried["retry_local_verification_id"] == failed["verification_id"]
        a3 = p.dispatch("dev-server")
        ctx = p.read("task.context", task_id="dev-server", attempt_id=a3["attempt_id"])
        assert (ctx.get("retry_context") or {}).get("escalated_to") == "high"
        assert (ctx.get("retry_context") or {}).get("failed_verification", {}).get("verification_id") == failed["verification_id"]
    finally:
        harness.controller.close()


def test_m13_h6_wave_advance_rejects_stale_run_leader_credential(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-stale-run")
        stale_leader = Caller(role="leader", project_id="m13-stale-run", identity="leader:stale", run_id="run-old-999")
        with pytest.raises(DeliveryError) as err:
            harness.controller.wave_advance(
                {
                    "scope_id": "m13-stale-run",
                    "request_id": "wave-stale-1",
                    "config_groups": ["g"],
                    "auto_verify": False,
                    "timeout_seconds": 0,
                },
                stale_leader,
            )
        assert err.value.code in {"RUN_MISMATCH", "STALE_RUN", "STATE_CONFLICT", "PERMISSION_REQUIRED"}, err.value.as_dict()
        # No wave_plan row should have been persisted for the rejected stale caller.
        row = harness.controller.store.db.execute(
            "SELECT response FROM commands WHERE caller=? AND request_id=?",
            ("leader:stale", "wave-stale-1"),
        ).fetchone()
        assert row is None
    finally:
        harness.controller.close()


def test_m13_h7_daemon_wave_advance_coalesces_before_prepare_and_guards_stopping(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-daemon-guard")
        daemon = Daemon(tmp_path / "dhome", harness.resource_source)
        daemon.core = harness.controller
        leader = harness.leader("m13-daemon-guard")

        # 1) Stopping during project_wait skips verification and does NOT commit a terminal commands receipt.
        async def run_stopped():
            async def fake_batch(batch_payload, caller):
                return {"result": {"scope_id": "m13-daemon-guard", "dispatched": [], "skipped": [], "dispatched_count": 0, "latest_cursor": 0}}

            async def fake_wait(wait_payload, caller):
                daemon.stopping = True
                return {"scope_id": "m13-daemon-guard", "idle": False, "timed_out": False, "stopped": True, "latest_cursor": 0, "events": []}

            daemon.batch_dispatch = fake_batch
            daemon.project_wait = fake_wait
            payload = {
                "scope_id": "m13-daemon-guard",
                "request_id": "wave-stop-1",
                "config_groups": ["g"],
                "auto_verify": True,
                "timeout_seconds": 5,
            }
            res = await daemon.wave_advance(payload, leader)
            assert res["result"]["wait"]["stopped"] is True
            assert res["result"]["verification"] is None
            assert "next_actions" in res["result"]["brief"] and "accepted" not in res["result"]["brief"], res["result"]["brief"]
            row = harness.controller.store.db.execute(
                "SELECT response FROM commands WHERE caller=? AND request_id=?",
                (leader.identity, "wave-stop-1"),
            ).fetchone()
            assert row is not None and "wave_plan" in json.loads(row["response"]), "Stopped wave must leave wave_plan resumable"

        asyncio.run(run_stopped())

        # 2) Concurrent identical wave_advance coalesces onto single in-flight run (prepare called once)
        #    and conflicting payload raises STATE_CONFLICT immediately.
        daemon.stopping = False
        prepare_calls = 0
        orig_prepare = harness.controller.prepare_wave_advance

        def counting_prepare(payload, caller):
            nonlocal prepare_calls
            prepare_calls += 1
            return orig_prepare(payload, caller)

        harness.controller.prepare_wave_advance = counting_prepare

        async def run_coalesce():
            gate = asyncio.Event()
            entered = asyncio.Event()

            async def fake_batch(batch_payload, caller):
                return {"result": {"scope_id": "m13-daemon-guard", "dispatched": [], "skipped": [], "dispatched_count": 0, "latest_cursor": 0}}

            async def gated_wait(wait_payload, caller):
                entered.set()
                await gate.wait()
                return {"scope_id": "m13-daemon-guard", "idle": True, "timed_out": False, "stopped": False, "latest_cursor": 0, "events": []}

            daemon.batch_dispatch = fake_batch
            daemon.project_wait = gated_wait
            payload = {
                "scope_id": "m13-daemon-guard",
                "request_id": "wave-coal-1",
                "config_groups": ["g"],
                "auto_verify": False,
                "timeout_seconds": 5,
            }
            t1 = asyncio.create_task(daemon.wave_advance(payload, leader))
            await entered.wait()
            # Unauthorized / stale-run caller sharing the SAME identity + request_id MUST be rejected before coalescing.
            stale_same_id = Caller(
                role="leader", project_id="m13-daemon-guard", identity=leader.identity, run_id="run-old-999"
            )
            with pytest.raises(DeliveryError) as auth_err:
                await daemon.wave_advance(payload, stale_same_id)
            assert auth_err.value.code == "PERMISSION_REQUIRED"
            # Same request_id with different payload -> STATE_CONFLICT without calling prepare_wave_advance again.
            with pytest.raises(DeliveryError) as conflict:
                await daemon.wave_advance({**payload, "timeout_seconds": 10}, leader)
            assert conflict.value.code == "STATE_CONFLICT"
            # Identical concurrent retry -> coalesces onto t1 without calling prepare_wave_advance again.
            t2 = asyncio.create_task(daemon.wave_advance(payload, leader))
            await asyncio.sleep(0.05)
            assert prepare_calls == 1, f"Expected 1 prepare call while coalesced, got {prepare_calls}"
            gate.set()
            r1, r2 = await asyncio.gather(t1, t2)
            assert r1 == r2
            assert prepare_calls == 1

        asyncio.run(run_coalesce())
    finally:
        harness.controller.close()


def test_m13_h8_brief_does_not_blame_innocent_output_ready_peer_when_suspect_is_done_local(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-reopen-suspect")
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_THREE_WAY_TEST})
        p.register_oracle("t-test", oracle_id="oracle-rs", target_task_ids=["dev-core", "dev-server", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/router.mjs": NODE_SERVER_GOOD})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        passed = p.write(
            "verification.local", test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server", "dev-ui"], wall_seconds=30,
        )
        assert passed["status"] == "PASSED"

        # Reopen dev-ui cleanly, produce a valid dev-ui commit, while dev-server is still DONE(local)
        # and simulate a failed combined verification attributing the failure strictly to DONE(local) dev-server.
        ui_done = p.get("dev-ui")
        p.write(
            "task.retry", task_id="dev-ui", expected_revision=ui_done["revision"],
            reason="Polish UI", reopen_completed_local=True,
        )
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD + "\n// tweak\n"})

        # Persist a failed verification receipt matching current commits where suspect is strictly DONE(local) dev-server.
        srv = p.get("dev-server")
        core = p.get("dev-core")
        ui = p.get("dev-ui")
        test_t = p.get("t-test")
        harness.controller.store.put(
            "m13-reopen-suspect",
            local_verification.KIND,
            "lv-synth-1",
            {
                "verification_id": "lv-synth-1",
                "status": "FAILED",
                "failure_class": "VERIFICATION_TESTS_FAILED",
                "test_task_id": "t-test",
                "test_attempt_id": test_t["current_attempt_id"],
                "test_output_ref": test_t["output_manifest_ref"],
                "develop_task_id": "dev-core",
                "develop_task_ids": ["dev-core", "dev-server", "dev-ui"],
                "develop_attempt_id": core["current_attempt_id"],
                "develop_output_ref": core["output_manifest_ref"],
                "develop_attempt_ids": [
                    core["current_attempt_id"],
                    srv["current_attempt_id"],
                    ui["current_attempt_id"],
                ],
                "develop_output_refs": [
                    core["output_manifest_ref"],
                    srv["output_manifest_ref"],
                    ui["output_manifest_ref"],
                ],
                "suspect_develop_task_ids": ["dev-server"],
                "evidence_ref": "0" * 64,
                "failed_cases": ["router failure"],
            },
            None,
        )

        brief = p.read("project.brief", compact=True)
        retry_actions = [a for a in brief["next_actions"] if a["code"] == "RETRY_FAILED_VERIFICATION"]
        assert len(retry_actions) == 1, retry_actions
        cmd, payload = _parse_cli_payload(retry_actions[0]["command"])
        assert cmd == "task.retry"
        assert payload["task_id"] == "dev-server", payload
        assert payload.get("reopen_completed_local") is True, payload
    finally:
        harness.controller.close()


def test_m13_h9_github_pr_completion_strips_retry_markers(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m13-pr-markers")
        p.produce_git("t-test", {"tests/app.test.mjs": NODE_CORE_ONLY_TEST})
        rec = p.get("t-test")
        # Seed stale retry markers on task prior to PR completion.
        seeded = {
            **rec,
            "reopen_completed_local": True,
            "retry_escalated_from": "medium",
            "retry_escalated_to": "high",
        }
        harness.controller.store.put("m13-pr-markers", "task", "t-test", seeded, rec["revision"])
        fresh = p.get("t-test")
        flow = GitHubFlow(harness.controller.store, None)
        flow._complete_pr_task("m13-pr-markers", fresh, "a" * 64, tier2=True)
        done = p.get("t-test")
        assert done["state"] == "DONE" and done["completion_tier"] == "pr"
        for marker in local_verification.RETRY_MARKERS:
            assert marker not in done, (marker, done)
    finally:
        harness.controller.close()
