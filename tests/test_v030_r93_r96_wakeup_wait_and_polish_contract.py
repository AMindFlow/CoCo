"""Independent RED oracle for the frozen R93–R96 wakeup, wait, and polish spec.

LocalDelivery exercises real IPC and SQLite. Synthetic executables and an RPC
fixture replace external harnesses. Subtests keep distinct contract failures
observable on the same baseline.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from itertools import count
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import pytest

from adapters import cli_harnesses, wakeup_harnesses
from cli import main as cli_main
from controller import command_contracts, daemon as daemon_module, visual_review
from controller.core import Caller, Controller
from controller.errors import DeliveryError
import mcp_facade
from test_m22_r83_r86_multi_harness_wakeup_and_ergonomics_contract import (
    LocalDelivery,
    _complete_native_lease_task,
    _hold_writer_lock,
    _make_executable,
    _setup_local_node_project_controller,
    commit_files,
    git,
    ipc_request,
    task,
)
from test_v030_r89_r90_visual_aesthetic_review_slot_contract import (
    _build_ui_verified_project,
    _install_fake_ui_probe,
    SECRET_ATTEMPT_SUMMARY_SENTINEL,
    SECRET_DEV_SOURCE_SENTINEL,
    SECRET_TEST_SOURCE_SENTINEL,
)


ROOT = Path(__file__).resolve().parents[1]
DEADLINE = 15
WAVE_PAYLOAD = {"status": "COMPLETED", "wave_job_id": "finished-wave"}


async def _until(check, *, description):
    try:
        async with asyncio.timeout(DEADLINE):
            while not (value := await check()):
                await asyncio.sleep(0.025)
            return value
    except TimeoutError:
        pytest.fail(f"Timed out waiting for {description}")


async def _wait_for_file(path):
    async def exists():
        return path.is_file()

    await _until(exists, description=str(path))


def _install_cli(monkeypatch, tmp_path, name, script):
    bin_dir = tmp_path / "bin"
    _make_executable(bin_dir / name, script)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def _cli_calls(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _dispatch(callback):
    return wakeup_harnesses.dispatch_wakeup(callback, "A wave finished.", payload=WAVE_PAYLOAD)


def test_r93_agy_cancelling_state_model_discovery_and_session_resume_mutex(tmp_path, monkeypatch, subtests):
    log = tmp_path / "agy.jsonl"
    _install_cli(monkeypatch, tmp_path, "agy", f"""
import json, sys
with open({str(log)!r}, "a") as out:
    print(json.dumps(sys.argv[1:]), file=out)
""")
    always = "conversation-cancelling"
    transition = "conversation-recovering"
    calls = []

    def conversation_rpc(method, payload, env):
        assert method == "GetConversation", method
        cid = payload["conversationId"]
        state = "RUN_STATE_IDLE" if cid == transition and cid in calls else "RUN_STATE_CANCELLING"
        calls.append(cid)
        return {"state": {"runState": state}}

    with monkeypatch.context() as patch:
        patch.setattr(wakeup_harnesses, "_agy_conversation_rpc", conversation_rpc)
        patch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:30303")
        patch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)
        patch.setenv("ANTIGRAVITY_CONVERSATION_ID", always)
        patch.delenv("ANTIGRAVITY_MODEL", raising=False)
        expected = {"conversation_id": always, "remote": "http://127.0.0.1:30303"}
        assert wakeup_harnesses.discover_harness_session("agy") == expected
        callback = {"harness": "agy", "conversation_id": always}
        auto = {"harness": "agy", "conversation_id": "auto"}
        with subtests.test("recognize RUN_STATE_CANCELLING"):
            assert wakeup_harnesses.inspect_agy_conversation_state(always) == "RUN_STATE_CANCELLING"
        with subtests.test("steer is rejected while cancelling"):
            receipt = _dispatch(callback | {"delivery_mode": "steer"})
            assert (receipt["delivered"], receipt["reason"]) == (False, "TURN_NOT_STEERABLE"), receipt
            assert not _cli_calls(log)
        for mode in ("auto", "queue"):
            with subtests.test("bounded busy recheck without spawning", mode=mode):
                before = (len(calls), len(_cli_calls(log)))
                start = time.monotonic()
                receipt = _dispatch(callback | {"delivery_mode": mode})
                elapsed = time.monotonic() - start
                assert 1 < len(calls) - before[0] and 0.02 <= elapsed < 6, (calls[before[0]:], elapsed, receipt)
                assert (receipt["delivered"], receipt["status"], receipt.get("reason")) == (
                    False, "FAILED", "SESSION_BUSY"
                ), receipt
                assert len(_cli_calls(log)) == before[1], "Spawned agy while its conversation was cancelling"
        with subtests.test("resume after a cancelling conversation becomes idle"):
            call_count, spawn_count = len(calls), len(_cli_calls(log))
            receipt = _dispatch(callback | {"conversation_id": transition})
            assert len(calls) - call_count >= 2, "Spawned agy before rechecking cancelling state"
            assert receipt["delivered"] is True, receipt
            spawned = _cli_calls(log)[spawn_count:]
            assert len(spawned) == 1 and spawned[0][:2] == ["--resume", transition], spawned
        patch.setenv("ANTIGRAVITY_MODEL", "gemini-4-carbon")
        with subtests.test("discover model on a valid agy session"):
            assert wakeup_harnesses.discover_harness_session("agy") == expected | {"model": "gemini-4-carbon"}
        with subtests.test("fill omitted model on automatic callback"):
            assert wakeup_harnesses.resolve_wakeup_callback(auto) == expected | {
                "harness": "agy", "model": "gemini-4-carbon",
            }
        assert wakeup_harnesses.resolve_wakeup_callback(auto | {"model": "gemini-4-neon"})["model"] == "gemini-4-neon"
        patch.setenv("SYNTHETIC_API_KEY", "fake-secret-model-43cc1f6")
        for model in ("invalid model name", "fake-secret-model-43cc1f6"):
            with subtests.test("omit invalid or secret-like model"):
                patch.setenv("ANTIGRAVITY_MODEL", model)
                assert wakeup_harnesses.discover_harness_session("agy") == expected
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)

    for harness, id_key, flag in (
        ("agy", "conversation_id", "--resume"),
        ("dsh", "session_id", "--session-id"),
    ):
        with subtests.test("same-session child retains nonblocking mutex", harness=harness):
            started = tmp_path / f"{harness}-mutex.jsonl"
            release = tmp_path / f"{harness}-release"
            _install_cli(monkeypatch, tmp_path, harness, f"""
import json, sys, time
from pathlib import Path
with open({str(started)!r}, "a") as out:
    print(json.dumps(sys.argv[1:]), file=out)
until = time.monotonic() + 12
while not Path({str(release)!r}).exists():
    if time.monotonic() >= until:
        raise SystemExit("fixture child was not released")
    time.sleep(0.01)
""")
            callback = {"harness": harness, id_key: "shared-wakeup-session", "delivery_mode": "resume"}
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(_dispatch, callback)
                try:
                    asyncio.run(_wait_for_file(started))
                    assert not first.done(), "Fixture child must still be running"
                    second = executor.submit(_dispatch, callback)
                    try:
                        busy = second.result(timeout=1)
                    except TimeoutError:
                        spawns = _cli_calls(started)
                        pytest.fail(f"{harness} same-session dispatch did not return SESSION_BUSY; CLI calls: {spawns}")
                    expected_busy = {
                        "delivered": False, "status": "FAILED", "reason": "SESSION_BUSY",
                        "capability_tier": "resume",
                    }
                    assert {key: busy.get(key) for key in expected_busy} == expected_busy, busy
                    (argv,) = _cli_calls(started)
                    assert argv[argv.index(flag) + 1] == "shared-wakeup-session", argv
                finally:
                    release.touch()
                assert first.result(timeout=5)["delivered"] is True
            assert _dispatch(callback)["delivered"] is True, "Session must be available after child exit"
            assert len(_cli_calls(started)) == 2

    with subtests.test("detached child inherits kernel flock and lock errors fail closed"):
        detached_started = tmp_path / "dsh-detached.jsonl"
        detached_release = tmp_path / "dsh-detached-release"
        _install_cli(monkeypatch, tmp_path, "dsh", f"""
import json, sys, time
from pathlib import Path
with open({str(detached_started)!r}, "a") as out:
    print(json.dumps(sys.argv[1:]), file=out)
until = time.monotonic() + 12
while not Path({str(detached_release)!r}).exists():
    if time.monotonic() >= until:
        raise SystemExit("detached fixture child was not released")
    time.sleep(0.02)
""")
        det_cb = {"harness": "dsh", "session_id": "detached-flock-session", "delivery_mode": "resume"}
        try:
            parent_proc = subprocess.run(
                [
                    sys.executable, "-c",
                    "import json, sys; from adapters import wakeup_harnesses as w; "
                    f"r = w.dispatch_wakeup({det_cb!r}, 'A wave finished.', payload={WAVE_PAYLOAD!r}); "
                    "print(json.dumps(r))",
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            det_receipt = json.loads(parent_proc.stdout.strip())
            assert det_receipt["delivered"] is True and det_receipt.get("detached") is True, det_receipt
            lock_file = wakeup_harnesses._session_lock_path("dsh", "detached-flock-session")
            with lock_file.open("r+b") as probe_stream:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(probe_stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            busy = _dispatch(det_cb)
            assert (busy["delivered"], busy["reason"]) == (False, "SESSION_BUSY"), busy
        finally:
            detached_release.touch()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with wakeup_harnesses._session_lock_path("dsh", "detached-flock-session").open("r+b") as probe_stream:
                try:
                    fcntl.flock(probe_stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    time.sleep(0.03)
                else:
                    fcntl.flock(probe_stream.fileno(), fcntl.LOCK_UN)
                    break
        else:
            pytest.fail("Detached child did not release kernel flock after exit")

        bad_tmpdir = tmp_path / "not-a-directory"
        bad_tmpdir.write_text("file\n")
        with monkeypatch.context() as patch:
            patch.setenv("TMPDIR", str(bad_tmpdir))
            failed = _dispatch({"harness": "dsh", "session_id": "lock-fail-closed", "delivery_mode": "resume"})
            assert (failed["delivered"], failed["reason"]) == (False, "WAKEUP_EXEC_FAILED"), failed
            assert ("dsh", "lock-fail-closed") not in wakeup_harnesses._ACTIVE_SESSION_LOCKS


@asynccontextmanager
async def _daemon_transport(home, log_dir, resources):
    # Workspace sandboxes can reject named socket bind/connect while allowing socketpair.
    probe_path = home / "probe.sock"
    try:
        with socket.socket(socket.AF_UNIX) as probe, socket.socket(socket.AF_UNIX) as client_probe:
            probe.bind(str(probe_path))
            probe.listen(1)
            client_probe.connect(str(probe_path))
            accepted, _ = probe.accept()
            accepted.close()
    except PermissionError:
        named_socket = False
    else:
        named_socket = True
    finally:
        probe_path.unlink(missing_ok=True)
    if named_socket:
        delivery = LocalDelivery(home, log_dir, resources)
        try:
            delivery.start()

            async def send(command, payload):
                return await ipc_request(command, payload, home=delivery.home)

            yield send
        finally:
            delivery.close()
        return

    daemon = daemon_module.Daemon(home, resources)
    token = next(iter(json.loads(daemon.credentials.read_text())))
    reconcile = asyncio.create_task(daemon.reconcile_loop(asyncio.Event()))

    async def send(command, payload):
        client, server = socket.socketpair()
        reader, writer = await asyncio.open_connection(sock=client)
        daemon_reader, daemon_writer = await asyncio.open_connection(sock=server)
        handled = asyncio.create_task(daemon.handle(daemon_reader, daemon_writer))
        try:
            writer.write(json.dumps({"command": command, "payload": payload, "token": token}).encode() + b"\n")
            await writer.drain()
            response = json.loads(await reader.readline())
        finally:
            writer.close()
            await writer.wait_closed()
            await handled
        if not response["ok"]:
            error = response["error"]
            raise DeliveryError(error["code"], error["message"], details=error)
        return response["data"]

    try:
        yield send
    finally:
        daemon.stopping = True
        await daemon._notify_events()
        reconcile.cancel()
        with suppress(asyncio.CancelledError):
            await reconcile
        pending = daemon.jobs.running | daemon.inflight | daemon._wait_connections
        await asyncio.gather(*pending, return_exceptions=True)
        daemon.core.close()
        daemon.lock.close()


@asynccontextmanager
async def _local_daemon(tmp_path, *, analysis_tasks=None, prepare=None):
    # LocalDelivery's Unix socket needs a short path on macOS.
    scope = "wait-contract"
    if analysis_tasks is not None:
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        commit_files(repo, {"README.md": "Local fixture.\n"})
    with TemporaryDirectory(prefix="cc-wp5-") as short_home:
        home = Path(short_home)
        res = tmp_path / "resources.json"
        if analysis_tasks is None:
            core, repo, base, _, leader = _setup_local_node_project_controller(home, scope=scope)
            res = home / f"resources-{scope}.json"
            state_home = home / f"home-{scope}"
            try:
                prepare(core, scope, base, leader)
            finally:
                core.close()
        else:
            state_home = home
            option = {"model": "gpt-6-astra", "effort": "medium", "harness": "codex_exec"}
            res.write_text(json.dumps({
                "schemaVersion": 1, "groups": {"local": {"maxConcurrent": 2, "pool": {"test": [option]}}},
            }))
        async with _daemon_transport(state_home, tmp_path, res) as transport:
            async def send(command, **payload):
                return await transport(command, {"scope_id": scope, **payload})

            if analysis_tasks is not None:
                await send("resources.observe", scope_id="authority", request_id="observe", observation={
                    "signal": "HOST_EXPOSED", "source": "wp5-fixture", "harness": "codex_exec",
                })
                await send("project.register", request_id="register", expected_absent=True,
                    repository_id="wait-repo", name=scope, target_branch="main", workspace=str(repo), policy={})
                await send("baseline.confirm", request_id="baseline", expected_revision=0,
                    baseline={"requirements": ["Run a local analysis task."]}, raw_message="Approved.", actor_id="owner")
                baseline = (await send("project.status"))["project"]["baseline_ref"]
                await send("plan.commit", request_id="plan", expected_revision=0, baseline_ref=baseline,
                    tasks=[task(tid, owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"}
                           for tid in analysis_tasks])
                await send("run.start", request_id="run", expected_revision=0)
            yield send


async def _wave(send, request_id, task_ids, **parameters):
    return (await send(
        "wave.start", config_groups=["local"], request_id=request_id, task_ids=task_ids,
        execution_mode="native_lease", caller_harness="codex", timeout_seconds=DEADLINE,
        **({"auto_verify": False} | parameters),
    ))["result"]


async def _grant(send, wave):
    async def granted():
        view = await send("wave.status", wave_job_id=wave["wave_job_id"])
        assert view["status"] == "RUNNING", view
        return view["granted"]

    (lease,) = await _until(granted, description="native worker grant")
    return lease


async def _release(send, lease, **result):
    return await send(
        "lease.release", request_id=f"release-{lease['attempt_id']}",
        releases=[{"attempt_id": lease["attempt_id"], **({"outcome": "SUCCEEDED"} | result)}],
    )


async def _terminal_wave(send, job_id):
    async def terminal():
        view = await send("wave.status", wave_job_id=job_id)
        return view if view["status"] in {"COMPLETED", "FAILED", "CANCELLED"} else None

    return await _until(terminal, description=f"terminal wave {job_id}")


async def _still_waiting(waiter):
    done, _ = await asyncio.wait({waiter}, timeout=0.25)
    if waiter in done:
        try:
            result = waiter.result()
        except DeliveryError as exc:
            pytest.fail(f"project.wait rejected the terminal wait: {exc.as_dict()}")
        pytest.fail(f"project.wait returned while work was held in flight: {result}")


def test_r93_online_project_wait_suppresses_duplicate_wave_wakeup(tmp_path, monkeypatch, subtests):
    wakeups = tmp_path / "external-wakeups.jsonl"
    _install_cli(monkeypatch, tmp_path, "dsh", f"""
import json, sys
with open({str(wakeups)!r}, "a") as out:
    print(json.dumps(sys.argv[1:]), file=out)
""")
    async def scenario():
        async with _local_daemon(tmp_path, analysis_tasks=["analyse"]) as send:
            job = await _wave(
                send, "wave-online", ["analyse"], notify_on="wave_terminal",
                callback={"harness": "dsh", "session_id": "online-leader"},
            )
            assert job["callback_registered"] is True
            lease = await _grant(send, job)
            waiter = asyncio.create_task(send("project.wait", wait_for="wave_terminal", timeout_seconds=10))
            try:
                await _still_waiting(waiter)
            finally:
                await _release(send, lease, analysis_content="The fixture analysis is complete.")
            outcome = await asyncio.wait_for(waiter, timeout=8)
            assert outcome["timed_out"] is False and outcome["idle"] is True, outcome
            # Wait for a callback decision without wave.status, which itself consumes a terminal job.
            async def wakeup_finished():
                events = await send("events.read", cursor=0, limit=200)
                if any(e["kind"] == "wave.wakeup_suppressed" for e in events) or wakeups.exists():
                    return events
                return None

            events = await _until(wakeup_finished, description="wave wakeup decision")
            view = await _terminal_wave(send, job["wave_job_id"])
            assert view["status"] == "COMPLETED", view
            return view, events

    view, events = asyncio.run(scenario())

    receipt = view["wakeup_receipt"]
    with subtests.test("project.wait consumes the wave callback"):
        assert (receipt["status"], receipt.get("suppressed_stale"), receipt.get("reason"), receipt["delivered"]) == (
            "SUPPRESSED_STALE", True, "PROJECT_WAIT_CONSUMED", False,
        ), receipt
    with subtests.test("durable suppression event belongs to this wave"):
        assert any(
            e["kind"] == "wave.wakeup_suppressed"
            and e["data"].get("wave_job_id") == view["wave_job_id"]
            and e["data"].get("reason") == "PROJECT_WAIT_CONSUMED"
            for e in events
        ), events
    with subtests.test("interactive CLI did not spawn"):
        assert _cli_calls(wakeups) == []

    async def selective_wave_wait_scenario():
        selective_dir = tmp_path / "selective"
        selective_dir.mkdir()
        async with _local_daemon(selective_dir, analysis_tasks=["alpha", "beta"]) as send:
            job_a = await _wave(
                send, "wave-a", ["alpha"], notify_on="wave_terminal",
                callback={"harness": "dsh", "session_id": "leader-a"},
            )
            lease_a = await _grant(send, job_a)
            job_b = await _wave(
                send, "wave-b", ["beta"], notify_on="wave_terminal",
                callback={"harness": "dsh", "session_id": "leader-b"},
            )
            lease_b = await _grant(send, job_b)
            waiter_a = asyncio.create_task(send("project.wait", wave_job_id=job_a["wave_job_id"], timeout_seconds=10))
            try:
                await _still_waiting(waiter_a)
                await _release(send, lease_b, analysis_content="Wave B finished while Leader waited only on Wave A.")
                await _until(lambda: asyncio.sleep(0, result=wakeups.exists()), description="Wave B callback delivery")
            finally:
                await _release(send, lease_a, analysis_content="Wave A finished.")
            out_a = await asyncio.wait_for(waiter_a, timeout=8)
            assert not out_a["timed_out"] and out_a["idle"], out_a
            return _cli_calls(wakeups)

    with subtests.test("wave_job_id wait does not suppress another wave callback"):
        delivered_calls = asyncio.run(selective_wave_wait_scenario())
        assert any("leader-b" in argv for argv in delivered_calls), delivered_calls


def _verification_inputs(core, scope, base, leader, test_code, *, complete_develop=False):
    def execute(command, **payload):
        return core.execute(command, {"scope_id": scope, **payload}, leader)

    reqs = count(1)
    authored = _complete_native_lease_task(
        core, scope, leader, reqs, task_id="t-oracle", analysis_output="Verify the readiness signal.",
    )
    output = json.loads(execute("object.get", object_ref=authored["output_manifest_ref"])["content"])
    review = execute("object.put", request_id="oracle-review", content="Approved.")["result"]["object_ref"]
    execute(
        "oracle.register", request_id="register-oracle", task_id="t-oracle", oracle_id="readiness-oracle",
        expected_revision=authored["task_revision"], author_attempt_id=authored["current_attempt_id"],
        content_ref=output["outputs"][0]["ref"], review_ref=review,
        target_task_ids=["t-test", "t-dev-be", "t-dev-ui"],
    )
    execute("task.complete", request_id="complete-oracle", task_id="t-oracle", review_ref=review,
            expected_revision=execute("task.get", task_id="t-oracle")["revision"])
    outputs = [
        ("t-test", {"tests/readiness.test.mjs": test_code}),
        ("t-dev-ui", {"public/app.mjs": "export const title = 'Ready';\n"}),
    ]
    if complete_develop:
        outputs.append(("t-dev-be", {"src/server/api.mjs": "export const ready = true;\n"}))
    for task_id, files in outputs:
        _complete_native_lease_task(core, scope, leader, reqs, task_id=task_id, base_commit=base, files=files)


def test_r94_wave_start_cursor_and_project_wait_wave_and_verification_terminal(tmp_path, monkeypatch, subtests):
    contracts = command_contracts.COMMAND_CONTRACTS
    fields = contracts["project.wait"]["fields"]
    with subtests.test("project.wait advertises both filters and all modes"):
        assert fields["wait_for"].get("enum") == [
            "any", "task_terminal", "wave_terminal", "verification_terminal",
        ], fields
        assert all(fields.get(field, {}).get("type") == "string" for field in ("wave_job_id", "verification_id"))
    with subtests.test("command response surfaces register start_cursor"):
        assert "start_cursor" in command_contracts._WAVE_JOB_KEYS
        for command, key in (("wave.start", "result_keys"), ("wave.status", "top_level_keys")):
            assert "start_cursor" in command_contracts.inspect_command_contract(command)["response_shape"][key]

    async def echo_command(command, payload):
        return {"command": command, **payload}

    with monkeypatch.context() as patch:
        patch.setattr(mcp_facade, "delivery_command", echo_command)
        for field, wait_for in (("wave_job_id", "wave_terminal"), ("verification_id", "verification_terminal")):
            with subtests.test("MCP forwards exact wait selector", field=field):
                try:
                    result = asyncio.run(mcp_facade.delivery_project_wait("wait-contract", **{field: "target"}))
                except TypeError as exc:
                    pytest.fail(f"MCP wait is missing {field}: {exc}")
                assert (result["command"], result["scope_id"], result[field]) == (
                    "project.wait", "wait-contract", "target",
                ), result
                assert "wait_for" not in result, "Omitted mode must allow daemon inference"
                explicit = asyncio.run(mcp_facade.delivery_project_wait(
                    "wait-contract", wait_for=wait_for, **{field: "target"},
                ))
                assert explicit == result | {"wait_for": wait_for}

    async def history_scenario():
        async with _local_daemon(tmp_path, analysis_tasks=["first", "second"]) as send:
            first = await _wave(send, "wave-first", ["first"])
            first_lease = await _grant(send, first)
            attempt_id = first_lease["attempt_id"]
            attempt = await send("subagent.status", attempt_id=attempt_id)
            ref = (await send("object.put", request_id="wait-object", content="Approval requested."))["result"]["object_ref"]
            await send(
                "subagent.waiting", request_id="wave-one-intervention", attempt_id=attempt_id,
                expected_revision=attempt["revision"], reason="approval", request_ref=ref,
                unblock_condition="Fixture controller permits the worker to exit.",
            )
            await _release(send, first_lease, outcome="FAILED")
            finished = await _terminal_wave(send, first["wave_job_id"])
            assert finished["status"] == "FAILED", finished
            events = await send("events.read", cursor=0, limit=200)
            historical = next(e for e in events if e["kind"] == "subagent.waiting")
            second = await _wave(send, "wave-second", ["second"])
            job_id = second["wave_job_id"]
            second_lease = await _grant(send, second)
            try:
                running = await send("wave.status", wave_job_id=job_id)
                assert running["status"] == "RUNNING"
                with subtests.test("start_cursor is durable on both wave views"):
                    cursor = second.get("start_cursor")
                    assert type(cursor) is int and cursor >= historical["seq"], second
                    assert running["start_cursor"] == cursor
                explicit = await send("project.wait", wait_for="wave_terminal", after_cursor=0, timeout_seconds=0)
                assert any(e["seq"] == historical["seq"] for e in explicit["events"]), explicit
                waiter = asyncio.create_task(send("project.wait", wait_for="wave_terminal", timeout_seconds=10))
                with subtests.test("default cursor never replays Wave 1 during Wave 2"):
                    await _still_waiting(waiter)
                for params, code in (
                    ({"wave_job_id": job_id, "verification_id": "missing"}, "INPUT_INVALID"),
                    ({"wave_job_id": job_id, "wait_for": "any"}, "INPUT_INVALID"),
                    ({"verification_id": "missing", "wait_for": "task_terminal"}, "INPUT_INVALID"),
                    ({"wait_for": "verification_terminal", "ack_consumed": True}, "INPUT_INVALID"),
                    ({"wave_job_id": "0" * 64}, "NOT_FOUND"),
                ):
                    with subtests.test("validate wait selector", params=params):
                        with pytest.raises(DeliveryError) as exc:
                            await send("project.wait", timeout_seconds=0, **params)
                        assert exc.value.code == code, exc.value.as_dict()
                with subtests.test("wave_job_id alone defaults to the selected wave and cursor"):
                    selected = await send("project.wait", wave_job_id=job_id, timeout_seconds=0)
                    assert selected["timed_out"] and not selected["idle"], selected
                    assert selected["after_cursor"] == second["start_cursor"], selected
            finally:
                await _release(send, second_lease, analysis_content="Wave 2 completed its analysis.")
            complete = await _terminal_wave(send, job_id)
            assert complete["status"] == "COMPLETED", complete
            with subtests.test("default wait returns at the new wave terminal cursor"):
                outcome = await asyncio.wait_for(waiter, timeout=8)
                assert not outcome["timed_out"] and outcome["idle"], outcome
                assert outcome["after_cursor"] == second.get("start_cursor"), outcome
                assert all(e["seq"] > historical["seq"] for e in outcome["events"]), outcome
            with subtests.test("unbound wave_terminal defaults to cursor 0 once no waves are running"):
                idle_after = await send("project.wait", wait_for="wave_terminal", timeout_seconds=0)
                assert idle_after["after_cursor"] == 0 and idle_after["idle"], idle_after

    asyncio.run(history_scenario())

    with subtests.test("pre-dispatch FAILED wave is idle and startup filter isolates wave_job_id"):
        core_edge = Controller(tmp_path / "edge-home")
        try:
            scope_edge = "edge-scope"
            repo_edge = tmp_path / "edge-repo"
            repo_edge.mkdir()
            git(repo_edge, "init", "--initial-branch=main")
            commit_files(repo_edge, {"README.md": "Edge.\n"})
            op = Caller("op", "operator")
            lead = Caller("lead", "leader", scope_edge)
            core_edge.execute("project.register", {
                "scope_id": scope_edge, "request_id": "r1", "expected_absent": True,
                "repository_id": "edge", "name": "edge", "target_branch": "main",
                "workspace": str(repo_edge), "policy": {},
            }, op)
            core_edge.execute("baseline.confirm", {
                "scope_id": scope_edge, "request_id": "b1", "expected_revision": 0,
                "baseline": {"requirements": ["R"]}, "raw_message": "ok", "actor_id": "owner",
            }, lead)
            bref = core_edge.execute("project.status", {"scope_id": scope_edge}, lead)["project"]["baseline_ref"]
            core_edge.execute("plan.commit", {
                "scope_id": scope_edge, "request_id": "p1", "expected_revision": 0, "baseline_ref": bref,
                "tasks": [
                    task("t1", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                    task("t2", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                ],
            }, lead)
            core_edge.execute("run.start", {"scope_id": scope_edge, "request_id": "s1", "expected_revision": 0}, lead)
            run_id = core_edge.project(scope_edge).get("current_run_id", "initial")
            cur = core_edge.execute("project.wait", {"scope_id": scope_edge, "timeout_seconds": 0}, lead)["latest_cursor"]
            failed_pre = {
                "wave_job_id": "1" * 64, "scope_id": scope_edge, "run_id": run_id,
                "status": "FAILED", "start_cursor": cur, "created_at": time.time(),
                "dispatched": False, "watched_attempt_ids": [],
                "dispatch": {"pending_task_ids": ["t1"], "granted": [], "deferred": []},
            }
            core_edge.store.put(scope_edge, "wave_job", failed_pre["wave_job_id"], failed_pre, None)
            pre_res = core_edge.execute("project.wait", {
                "scope_id": scope_edge, "wave_job_id": failed_pre["wave_job_id"], "timeout_seconds": 0,
            }, lead)
            assert pre_res["idle"] is True and pre_res["timed_out"] is False, pre_res

            core_edge.store.put(scope_edge, "attempt", "att-other", {
                "attempt_id": "att-other", "project_id": scope_edge, "run_id": run_id,
                "task_id": "t1", "state": "WAITING_INPUT", "created_at": 1.0,
            }, None)
            startup_wave = {
                "wave_job_id": "2" * 64, "scope_id": scope_edge, "run_id": run_id,
                "status": "RUNNING", "start_cursor": cur, "created_at": 100.0,
                "dispatched": False, "watched_attempt_ids": [],
                "dispatch": {"pending_task_ids": ["t2"], "granted": [], "deferred": []},
            }
            core_edge.store.put(scope_edge, "wave_job", startup_wave["wave_job_id"], startup_wave, None)
            core_edge.store.event(scope_edge, "subagent.waiting", {
                "project_id": scope_edge, "task_id": "t1", "attempt_id": "att-other", "operation_id": "att-other",
            })
            startup_res = core_edge.execute("project.wait", {
                "scope_id": scope_edge, "wave_job_id": startup_wave["wave_job_id"], "timeout_seconds": 0,
            }, lead)
            assert startup_res["timed_out"] is True and startup_res["events"] == [], startup_res
        finally:
            core_edge.close()

    verifying = tmp_path / "verification-running"
    verify_release = tmp_path / "verification-release"
    test_code = f"""
import test from 'node:test';
import assert from 'node:assert/strict';
import {{ existsSync, writeFileSync }} from 'node:fs';
import {{ setTimeout }} from 'node:timers/promises';
import {{ ready }} from '../src/server/api.mjs';

test('ready after composing independent outputs', async () => {{
  writeFileSync({json.dumps(str(verifying))}, '');
  const deadline = Date.now() + 10000;
  while (!existsSync({json.dumps(str(verify_release))})) {{
    assert.ok(Date.now() < deadline, 'fixture verification was not released');
    await setTimeout(20);
  }}
  assert.equal(ready, true);
}});
"""
    async def verification_scenario():
        async with _local_daemon(
            tmp_path, prepare=lambda core, scope, base, leader: _verification_inputs(core, scope, base, leader, test_code),
        ) as send:
            wave = await _wave(send, "auto-verify", ["t-dev-be"], auto_verify=True, test_runner="node_test")
            job_id = wave["wave_job_id"]
            lease = await _grant(send, wave)
            (Path(lease["worktree"]) / "src/server/api.mjs").write_text("export const ready = true;\n")
            await _release(send, lease)
            try:
                await _wait_for_file(verifying)
                running = await send("wave.status", wave_job_id=job_id)
                assert running["status"] == "RUNNING", running
                ids = set(running["watched_attempt_ids"]) | {a["attempt_id"] for a in running["granted"]}
                attempts = (await send("project.status"))["attempts"]
                assert ids and {a["state"] for a in attempts if a["attempt_id"] in ids} == {"SUCCEEDED"}, attempts
                cursor = (await send("project.wait", timeout_seconds=0))["latest_cursor"]
                wave_wait = asyncio.create_task(send(
                    "project.wait", wait_for="wave_terminal", after_cursor=cursor, timeout_seconds=10,
                ))
                verify_wait = asyncio.create_task(send(
                    "project.wait", wait_for="verification_terminal", after_cursor=cursor, timeout_seconds=10,
                ))
                other_wait = asyncio.create_task(send(
                    "project.wait", verification_id="f" * 64, after_cursor=cursor, timeout_seconds=10,
                ))
                with subtests.test("finished workers do not make auto-verifying wave idle"):
                    await _still_waiting(wave_wait)
                with subtests.test("verification terminal wait blocks until persistence"):
                    await _still_waiting(verify_wait)
                with subtests.test("in-flight verification keeps an ID-bound wait open"):
                    await _still_waiting(other_wait)
            finally:
                verify_release.touch()
            final = await _terminal_wave(send, job_id)
            assert final["status"] == "COMPLETED" and final["verification_status"] == "PASSED", final
            vid = final["verification"]["verification_id"]
            with subtests.test("wave resumes after successful auto-verify"):
                ended = await asyncio.wait_for(wave_wait, timeout=8)
                assert ended["idle"] and not ended["timed_out"], ended
            with subtests.test("verification event carries durable verification ID and status"):
                events = await send("events.read", cursor=cursor, limit=200)
                local = [e["data"] for e in events if e["kind"] == "verification.local"]
                assert any(row.get("verification_id") == vid and row.get("status") == "PASSED" for row in local), local
            with subtests.test("verification wait wakes on the persisted event"):
                try:
                    ended = await asyncio.wait_for(verify_wait, timeout=8)
                except DeliveryError as exc:
                    pytest.fail(f"project.wait rejected verification_terminal: {exc.as_dict()}")
                assert not ended["timed_out"] and any(
                    e["kind"] == "verification.local" and e["data"].get("verification_id") == vid
                    and e["data"].get("status") == "PASSED" for e in ended["events"]
                ), ended
            with subtests.test("verification ID filter excludes another completed verification"):
                try:
                    other = await asyncio.wait_for(other_wait, timeout=8)
                except DeliveryError as exc:
                    pytest.fail(f"project.wait rejected verification_id: {exc.as_dict()}")
                assert not other["matched"] and not other["events"], other
            with subtests.test("already persisted verification returns idle beyond its event"):
                after = (await send("project.wait", timeout_seconds=0))["latest_cursor"]
                saved = await asyncio.wait_for(send(
                    "project.wait", verification_id=vid, after_cursor=after, timeout_seconds=10,
                ), timeout=2)
                assert saved["idle"] and not saved["timed_out"] and not saved["events"], saved

    asyncio.run(verification_scenario())
    verifying.unlink()
    verify_release.unlink()

    async def standalone_verification_scenario():
        async with _local_daemon(
            tmp_path, prepare=lambda core, scope, base, leader: _verification_inputs(
                core, scope, base, leader, test_code, complete_develop=True,
            ),
        ) as send:
            cursor = (await send("project.wait", timeout_seconds=0))["latest_cursor"]
            verification = asyncio.create_task(send(
                "verification.local", request_id="direct-verification", test_task_id="t-test",
                develop_task_ids=["t-dev-be", "t-dev-ui"], test_runner="node_test",
            ))
            try:
                await _wait_for_file(verifying)
                waiter = asyncio.create_task(send(
                    "project.wait", wait_for="verification_terminal", after_cursor=cursor, timeout_seconds=10,
                ))
                with subtests.test("standalone verification is tracked without a running wave"):
                    await _still_waiting(waiter)
            finally:
                verify_release.touch()
            verified = (await asyncio.wait_for(verification, timeout=8))["result"]
            assert verified["status"] == "PASSED", verified
            with subtests.test("standalone verification wakes after its own record is saved"):
                complete = await asyncio.wait_for(waiter, timeout=8)
                assert not complete["timed_out"] and any(
                    e["kind"] == "verification.local"
                    and e["data"].get("verification_id") == verified["verification_id"]
                    and e["data"].get("status") == "PASSED"
                    for e in complete["events"]
                ), complete
            verifying.unlink(missing_ok=True)
            verify_release.unlink(missing_ok=True)
            ui_rev = (await send("task.get", task_id="t-dev-ui"))["revision"]
            await send(
                "task.retry", request_id="reopen-ui", task_id="t-dev-ui",
                expected_revision=ui_rev, reason="Polish check", reopen_completed_local=True,
            )
            round2_wave = await _wave(send, "wave-round2", ["t-dev-ui"], auto_verify=True, test_runner="node_test")
            round2_lease = await _grant(send, round2_wave)
            (Path(round2_lease["worktree"]) / "public/app.mjs").write_text("export const title = 'Polished';\n")
            after_saved = (await send("project.wait", timeout_seconds=0))["latest_cursor"]
            await _release(send, round2_lease)
            try:
                await _wait_for_file(verifying)
                with subtests.test("already persisted verification returns idle while another verification is in flight"):
                    saved_while_busy = await asyncio.wait_for(send(
                        "project.wait", verification_id=verified["verification_id"],
                        after_cursor=after_saved, timeout_seconds=10,
                    ), timeout=2)
                    assert saved_while_busy["idle"] and not saved_while_busy["timed_out"], saved_while_busy
            finally:
                verify_release.touch()
            await _terminal_wave(send, round2_wave["wave_job_id"])

    asyncio.run(standalone_verification_scenario())


def test_r95_codex_remote_auto_falls_back_when_no_control_endpoint(tmp_path, monkeypatch, capsys, subtests):
    home = tmp_path / "codex-home"
    locks = home / "thread-writer-locks"
    locks.mkdir(parents=True)
    session = "desktop-active-session"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("CODEX_THREAD_ID", session)
    monkeypatch.delenv("CODEX_REMOTE", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "agy-active-session")
    assert not (home / "app-server-control" / "app-server-control.sock").exists()
    assert wakeup_harnesses.discover_harness_session("codex") == {"session_id": session}
    log = tmp_path / "codex-wakeup.jsonl"
    _install_cli(monkeypatch, tmp_path, "codex", f"""
import json, sys
with open({str(log)!r}, "a") as out:
    print(json.dumps(sys.argv[1:]), file=out)
""")
    forwarded = []

    async def request(command, payload, **transport):
        assert command == "wave.start"
        forwarded.append(payload["callback"])
        return {"accepted": True}

    cli_home = tmp_path / "cli-home"
    cli_home.mkdir(mode=0o700)
    (cli_home / "delivery.sock").touch()
    monkeypatch.setattr(cli_main, "request", request)
    monkeypatch.setattr(mcp_facade, "request", request)
    monkeypatch.setenv("COCO_TOKEN", "local-test-token")

    def assert_queued(callback):
        assert "remote" not in callback and callback["session_id"] == session, callback
        before = len(_cli_calls(log))
        receipt = _dispatch(callback)
        assert receipt["delivered"] is True and receipt["capability_tier"] == "queue", receipt
        assert _cli_calls(log)[before:] == [
            ["queue", "--thread", session, "--message=A wave finished.", "--resume"],
        ]

    raw = {"harness": "codex", "session_id": "auto", "remote": "auto"}
    with _hold_writer_lock(locks / f"{session}.lock"):
        assert_queued({"harness": "codex", "session_id": session})
        for extra in ({}, {"delivery_mode": "auto"}):
            callback = raw | extra
            with subtests.test("resolver falls back", explicit_mode=bool(extra)):
                try:
                    resolved = wakeup_harnesses.resolve_wakeup_callback(callback)
                except DeliveryError as exc:
                    pytest.fail(f"Resolver rejected Codex fallback: {exc.as_dict()}")
                assert_queued(resolved)
            with subtests.test("CLI entry point falls back", explicit_mode=bool(extra)):
                payload = {
                    "scope_id": "wait-contract", "request_id": "cli-queue", "config_groups": ["local"],
                    "callback": callback,
                }
                monkeypatch.setattr(sys, "argv", [
                    "deliveryctl", "--home", str(cli_home), "wave.start", "--payload", json.dumps(payload),
                ])
                forwarded.clear()
                capsys.readouterr()
                try:
                    cli_main.main()
                except SystemExit as exc:
                    pytest.fail(f"CLI rejected Codex fallback (exit {exc.code}): {capsys.readouterr().err}")
                (resolved,) = forwarded
                assert_queued(resolved)
            with subtests.test("MCP entry point falls back", explicit_mode=bool(extra)):
                forwarded.clear()
                try:
                    asyncio.run(mcp_facade.delivery_wave_start(
                        "wait-contract", "mcp-queue", ["local"], callback=callback,
                    ))
                except mcp_facade.ToolError as exc:
                    pytest.fail(f"MCP rejected Codex fallback: {exc}")
                (resolved,) = forwarded
                assert_queued(resolved)

    for callback in (
        raw | {"delivery_mode": "steer"},
        {"harness": "agy", "conversation_id": "auto", "remote": "auto"},
    ):
        with subtests.test("explicit endpoint requirement still fails closed", harness=callback["harness"]):
            with pytest.raises(DeliveryError) as exc:
                wakeup_harnesses.resolve_wakeup_callback(callback)
            assert (exc.value.code, exc.value.details["field_path"]) == ("INPUT_INVALID", "/callback/remote")


class _StubStore:
    """Only the original prompt's read-only store surface."""

    def __init__(self, store):
        self.get = store.get
        self.object_get = store.object_get


def _prompt_context(prompt):
    return json.loads(prompt.rsplit("\n\n", 1)[1])


def test_r96_visual_review_severity_rubric_polish_history_proxy_env_and_skills(tmp_path, monkeypatch, subtests):
    _install_fake_ui_probe(monkeypatch)
    home = tmp_path / "visual-home"
    resources = tmp_path / "visual-resources.json"
    scope = "polish"
    fixture = _build_ui_verified_project(
        home, tmp_path / "visual-repo", resources, scope=scope, observe_harnesses=("codex",),
    )
    verification = fixture["verification"]
    vid = verification["verification_id"]
    shots = fixture["screenshots"]
    core = Controller(home, resources)
    leader = Caller("polish-leader", "leader", scope)
    try:
        project = core.project(scope)
        stub = _StubStore(core.store)
        first = visual_review._prompt(core.store, scope, project, verification, shots)
        assert "polish_history" not in _prompt_context(first)
        assert "polish_history" not in _prompt_context(visual_review._prompt(stub, scope, project, verification, shots))
        with subtests.test("blocking severity vs advisory PASS rubric"):
            instruction = first.split("\n\n", 1)[0].lower()
            assert re.search(r"\bblock(?:ing|er|ers)?\b", instruction), instruction
            assert re.search(r"\b(?:non[- ]blocking|advisory|optional|minor)\b", instruction), instruction
            assert re.search(r"clip|occlu|overlap|obscur|overflow|contrast", instruction), instruction
            assert all(field in instruction for field in ("needs_polish", "pass", "findings")), instruction
            assert "both axes" in instruction or all(
                re.search(rf"{axis}[\s`\"]*[:=]?[\s`\"]*true", instruction)
                for axis in ("ergonomics_passed", "aesthetics_passed")
            ), instruction

        findings = ["Primary action is obscured at the compact viewport."]
        prior = core.execute("review.record_visual", {
            "scope_id": scope, "request_id": "history-review", "verification_id": vid,
            "verdict": "NEEDS_POLISH", "ergonomics_passed": False, "aesthetics_passed": True,
            "summary": "Resolve the primary action obstruction.", "findings": findings,
        }, leader)["result"]
        second_id = "b" * 64
        second = verification | {"verification_id": second_id,
                                 "created_at": prior["recorded_at"] + 1, "verified_at": prior["recorded_at"] + 1}
        assert "polish_history" not in _prompt_context(visual_review._prompt(core.store, scope, project, second, shots))
        second = second | {
            "combined_tree": "a" * 40, "source": "PRIVATE-SOURCE-SENTINEL",
            "diff": "PRIVATE-DIFF-SENTINEL", "transcript": "PRIVATE-TRANSCRIPT-SENTINEL",
        }
        core.store.put(scope, "local_verification", second_id, second, None)
        other_verification = verification | {
            "run_id": "unrelated-run", "combined_tree": "f" * 40, "verification_id": "d" * 64,
        }
        core.store.put(scope, "local_verification", other_verification["verification_id"], other_verification, None)
        unrelated = prior | {
            "run_id": "unrelated-run", "combined_tree": other_verification["combined_tree"],
            "verification_id": other_verification["verification_id"], "review_id": "c" * 64,
            "recorded_at": prior["recorded_at"] + 0.5, "findings": ["OTHER-RUN-FINDING"],
        }
        core.store.put(scope, "visual_review", unrelated["review_id"], unrelated, None)
        next_prompt = visual_review._prompt(core.store, scope, project, second, shots)
        assert "polish_history" not in _prompt_context(visual_review._prompt(stub, scope, project, second, shots))
        with subtests.test("second round receives only same-run cross-tree polish history"):
            assert _prompt_context(next_prompt).get("polish_history") == {
                "round": 2, "prior_verdict": "NEEDS_POLISH", "prior_findings": findings,
            }, next_prompt
        with subtests.test("manual record_visual findings sanitize paths and secrets before polish_history"):
            secret_val = "sk-wp5-manual-finding-secret-123456"
            monkeypatch.setenv("WP5_MANUAL_FINDING_API_KEY", secret_val)
            leaking_review = core.execute("review.record_visual", {
                "scope_id": scope, "request_id": "leaking-history-review", "verification_id": second_id,
                "verdict": "NEEDS_POLISH", "ergonomics_passed": False, "aesthetics_passed": True,
                "summary": "Check path and secret handling.",
                "findings": [f"Fix layout in /Users/alice/private/app.tsx using {secret_val}"],
            }, leader)["result"]
            third = second | {
                "verification_id": "e" * 64, "combined_tree": "9" * 40,
                "created_at": leaking_review["recorded_at"] + 1, "verified_at": leaking_review["recorded_at"] + 1,
            }
            third_prompt = visual_review._prompt(core.store, scope, project, third, shots)
            assert "/Users/alice" not in third_prompt, third_prompt
            assert secret_val not in third_prompt, third_prompt
            assert _prompt_context(third_prompt)["polish_history"]["round"] == 3
        with subtests.test("review context remains isolated from source, diff, and transcripts"):
            for prompt in (first, next_prompt):
                for marker in (
                    SECRET_DEV_SOURCE_SENTINEL, SECRET_TEST_SOURCE_SENTINEL, SECRET_ATTEMPT_SUMMARY_SENTINEL,
                    "PRIVATE-SOURCE-SENTINEL", "PRIVATE-DIFF-SENTINEL", "PRIVATE-TRANSCRIPT-SENTINEL",
                    "OTHER-RUN-FINDING",
                ):
                    assert marker not in prompt, marker
        with subtests.test("advisory findings on a dual-axis PASS allow local freeze"):
            advisory = ["Optionally increase spacing below the heading."]
            review = core.execute("review.record_visual", {
                "scope_id": scope, "request_id": "advisory-pass", "verification_id": vid, "verdict": "PASS",
                "ergonomics_passed": True, "aesthetics_passed": True, "findings": advisory,
                "summary": "Both axes meet the rubric.",
            }, leader)["result"]
            assert review["findings"] == advisory, review
            candidate = core.execute("candidate.freeze_local", {
                "scope_id": scope, "request_id": "freeze-pass", "candidate_id": "polished",
                "verification_id": vid,
            }, leader)["result"]
            assert candidate["verification_id"] == vid, candidate
    finally:
        core.close()

    proxy = {"NODE_USE_ENV_PROXY": "1", "GRPC_PROXY": "http://127.0.0.1:8011",
             "grpc_proxy": "http://127.0.0.1:8012"}
    secrets = {f"WP5_{suffix}": f"fixture-forbidden-{suffix}" for suffix in ("API_KEY", "TOKEN", "SECRET")}
    for key, value in (proxy | secrets).items():
        monkeypatch.setenv(key, value)
    for name, keys in (
        ("CLI proxy keys", cli_harnesses._PROXY_ENV_KEYS),
        ("Runner allowlist", daemon_module.RUNNER_ENV_ALLOWLIST),
        ("Wakeup allowlist", wakeup_harnesses._WAKEUP_ENV_KEYS),
    ):
        with subtests.test(name):
            assert proxy.keys() <= keys, proxy.keys() - keys
            assert not secrets.keys() & keys
    with subtests.test("runner child forwarding"):
        env = cli_harnesses._safe_env()
        assert {key: env.get(key) for key in proxy} == proxy
        assert not secrets.keys() & env.keys()
    with subtests.test("offline probes strip added proxy variables and secret keys"):
        keys = tuple(proxy | secrets)
        code, stdout = cli_harnesses._run_probe_cmd([
            sys.executable, "-c", f"import json,os; print(json.dumps([k for k in {keys!r} if k in os.environ]))",
        ], timeout=5)
        assert code == 0 and json.loads(stdout) == [], (code, stdout)
    with subtests.test("wakeup child forwards only allowed proxy variables"):
        observed = tmp_path / "child-env.json"
        keys = tuple(proxy | secrets)
        _install_cli(monkeypatch, tmp_path, "dsh", f"""
import json, os
from pathlib import Path
Path({str(observed)!r}).write_text(json.dumps({{k: os.environ[k] for k in {keys!r} if k in os.environ}}))
""")
        assert _dispatch({"harness": "dsh", "session_id": "proxy-session"})["delivered"] is True
        assert json.loads(observed.read_text()) == proxy

    skills = {name: (ROOT / "skills" / name).read_bytes() for name in ("SKILL.md", "roles/leader.md")}
    with subtests.test("skill byte budget and generic examples"):
        assert sum(map(len, skills.values())) <= 22_000, {name: len(raw) for name, raw in skills.items()}
        skill_text = b"\n".join(skills.values()).decode("utf-8").lower()
        assert not re.search(r"promptlab|resourcehub|triagedesk|release inspector|/users/[^/]+/", skill_text)
    for name, raw in skills.items():
        blocks = re.split(r"\n\s*\n", raw.decode("utf-8").lower())
        with subtests.test("interactive wait guidance", skill=name):
            assert any(
                all(term in block for term in ("agy", "dsh", "wave.start", "project.wait", "wave_terminal", "wave_job_id"))
                and re.search(r"notify_on[`\"']*\s*[:=]\s*[`\"']*none\b", block)
                for block in blocks
            ), "Missing agy/dsh notify_on=none + wave-ID-bound project.wait guidance"
        with subtests.test("offline tests are separated from post-deploy smoke probes", skill=name):
            assert any(
                re.search(r"offline|离线", block)
                and re.search(r"deterministic|确定性", block)
                and re.search(r"smoke|冒烟", block)
                and re.search(r"deploy|部署", block)
                and re.search(r"director(?:y|ies)|folder|目录", block)
                and re.search(r"separat|split|different|分开|分目录|分离|不同", block)
                for block in blocks
            ), "Missing separate-directory guidance for deterministic offline tests and post-deploy smoke probes"
