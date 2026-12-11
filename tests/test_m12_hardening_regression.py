"""M12 (Beta 9) cross-family review hardening regression suite.

Covers all P1/P2/P3 defects identified during bidirectional cross-family review
of commit `25e013614a8adc5faaca871f18dea5054154379d`:
1. `controller/architect.py`: non-string enum values raise `INPUT_INVALID` (not `TypeError`);
   timeout reaps descendant process group without leaving surviving grandchildren.
2. `controller/ui_probe.py`: `parseColor` handles `color(srgb ...)` so invisible
   same-color text/background fails `body_contrast_ok`.
3. `controller/daemon.py` & `controller/core.py`: concurrent duplicate
   `task.batch_dispatch` with identical `request_id` coalesces cleanly without
   corrupting the persisted receipt (and rejects conflicting payload with `STATE_CONFLICT`).
4. `controller/core.py`: `candidate.freeze_local` rejects partial verifications that
   omit an active `DONE` develop task or use stale baseline/specs;
   `oracle.apply_decomposition` rejects explicit `workpacks` conflicting with an
   embedded `coco-workpacks` block in `content_ref`.
5. `controller/command_contracts.py` & `controller/local_verification.py`:
   multi-develop (`len > 1`) + scalar `expected_develop_commit` fails with enriched
   `INPUT_INVALID`.
6. `controller/intent.py`: oracle-free multi-develop projects still emit `VERIFY_LOCAL`;
   retrying `t-test` after a failed verification clears the stale failure;
   `_brief_batch_groups` respects tiered `resource_policy.constraints.effort` and
   does not jump ahead of `REGISTER_ORACLE`.
"""

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from controller.architect import _run_architect_process, extract_and_validate_workpacks
from controller.command_contracts import validate_command_payload
from controller.daemon import Daemon
from controller.errors import DeliveryError
from controller.ui_probe import _COLLECT_METRICS_JS
from test_controller_contract import ControllerFixture, task
from test_m12_r39_r43_parallel_decomposition_and_composition_contract import (
    NODE_CORE_GOOD,
    NODE_SERVER_GOOD,
    NODE_THREE_WAY_TEST,
    NODE_UI_GOOD,
    _MultiNodeDelivery,
    _action_codes,
    _find_action,
    _sample_workpacks_payload,
)


# ---------------------------------------------------------------------------
# 1. controller/architect.py: non-string enum & process-group timeout cleanup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_source", [[], {}, 123, True, None])
def test_architect_non_string_intent_source_raises_input_invalid(bad_source):
    payload = _sample_workpacks_payload()
    payload["intent_decisions"][0]["source"] = bad_source
    with pytest.raises(DeliveryError) as exc_info:
        extract_and_validate_workpacks(payload)
    assert exc_info.value.code == "INPUT_INVALID"


def test_architect_timeout_reaps_descendant_process_group(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    launcher = tmp_path / "spawn_tree.py"
    launcher.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8')\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )

    with pytest.raises(subprocess.TimeoutExpired):
        _run_architect_process([sys.executable, str(launcher)], timeout=0.6)

    deadline = time.monotonic() + 2.0
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid_file.exists(), "launcher should have recorded grandchild pid before timeout"
    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())

    # Wait briefly for kernel process-group reaping; grandchild must not survive.
    alive = True
    for _ in range(25):
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    if alive:
        try:
            os.kill(grandchild_pid, 9)
        except OSError:
            pass
    assert not alive, f"Grandchild process {grandchild_pid} survived architect timeout!"


def test_architect_timeout_reaps_pipe_holding_grandchild_after_parent_exits(tmp_path):
    pid_file = tmp_path / "orphan_grandchild.pid"
    launcher = tmp_path / "early_exit_launcher.py"
    launcher.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"Path({str(pid_file)!r}).write_text(str(p.pid), encoding='utf-8')\n"
        # Parent exits immediately while grandchild inherits stdout/stderr pipes!
        "sys.exit(0)\n",
        encoding="utf-8",
    )

    with pytest.raises(subprocess.TimeoutExpired):
        _run_architect_process([sys.executable, str(launcher)], timeout=0.5)

    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    alive = True
    for _ in range(25):
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    if alive:
        try:
            os.kill(grandchild_pid, 9)
        except OSError:
            pass
    assert not alive, f"Pipe-holding grandchild {grandchild_pid} survived parent exit + timeout!"


# ---------------------------------------------------------------------------
# 2. controller/ui_probe.py: color(srgb ...) invisible-text contrast check
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="node required to execute probe JS")
@pytest.mark.parametrize(
    ("body_bg", "body_fg", "expected_ok"),
    [
        ("color(srgb 0 0 0)", "rgb(0, 0, 0)", False),
        ("color(srgb 1 1 1)", "rgb(255, 255, 255)", False),
        ("color(srgb 0.2 0.4 0.6)", "color(srgb 0.2 0.4 0.6)", False),
        ("color(srgb 0 0 0)", "rgb(255, 255, 255)", True),
        ("color(srgb-linear 0.2158605 0.2158605 0.2158605)", "rgb(128, 128, 128)", False),
    ],
)
def test_ui_probe_color_srgb_contrast_detection(body_bg, body_fg, expected_ok):
    runner_js = f"""
const doc = {{
  title: 'Color Test',
  documentElement: {{
    scrollWidth: 800,
    clientWidth: 800,
    _style: {{ backgroundColor: 'transparent', color: 'rgb(0, 0, 0)' }}
  }},
  body: {{
    innerText: 'Visible text sample',
    scrollWidth: 800,
    clientWidth: 800,
    _style: {{ backgroundColor: {json.dumps(body_bg)}, color: {json.dumps(body_fg)} }}
  }},
  styleSheets: [],
  querySelectorAll() {{ return []; }}
}};
globalThis.document = doc;
globalThis.window = {{
  innerWidth: 800,
  getComputedStyle(el) {{ return el._style || {{}}; }}
}};
const result = JSON.parse((function() {{ return eval({json.dumps(_COLLECT_METRICS_JS)}); }})());
console.log(JSON.stringify(result));
"""
    proc = subprocess.run(
        ["node", "-e", runner_js],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    payload = json.loads(proc.stdout.strip())
    assert payload["audit"]["body_contrast_ok"] is expected_ok, payload


# ---------------------------------------------------------------------------
# 3. controller/command_contracts.py & local_verification.py: multi + scalar SHA
# ---------------------------------------------------------------------------


def test_multi_develop_with_scalar_expected_develop_commit_rejected_with_enriched_details():
    sha = "a" * 40
    with pytest.raises(DeliveryError) as exc_info:
        validate_command_payload(
            "verification.local",
            {
                "scope_id": "demo",
                "request_id": "v-1",
                "test_task_id": "t-test",
                "develop_task_ids": ["dev-1", "dev-2"],
                "expected_develop_commit": sha,
            },
        )
    err = exc_info.value
    assert err.code == "INPUT_INVALID"
    assert err.details.get("field_path") == "/expected_develop_commit"
    assert err.details.get("command") == "verification.local"
    assert "contract_version" in err.details
    assert "recoverable_action" in err.details


# ---------------------------------------------------------------------------
# 4. controller/daemon.py: concurrent duplicate batch_dispatch coalescing
# ---------------------------------------------------------------------------


def test_daemon_concurrent_batch_dispatch_coalesces_without_corrupting_receipt(tmp_path):
    async def run():
        home = tmp_path / "home"
        home.mkdir(mode=0o700)
        os.chmod(home, 0o700)
        repo = tmp_path / "repo"
        resources = tmp_path / "resources.json"
        harness = ControllerFixture(home)
        try:
            p = _MultiNodeDelivery(harness, repo, scope="m12-hard-batch", max_concurrent=4)
            p.produce_git(
            "t-test",
            {"tests/app.test.mjs": NODE_THREE_WAY_TEST},
            workspace_prepare={"branch": "coco/t-test-r2", "base_commit": p.base},
        )
            p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server", "dev-ui"])
            resources.write_text(harness.resource_source.read_text(encoding="utf-8"), encoding="utf-8")
            state_dir = harness.controller.store.root
        finally:
            harness.controller.close()

        os.chmod(state_dir, 0o700)
        daemon = Daemon(state_dir, resources)
        try:
            leader = harness.leader("m12-hard-batch")
            payload = {
                "scope_id": "m12-hard-batch",
                "request_id": "batch-concurrent-1",
                "config_groups": ["g"],
            }
            orig_dispatch = daemon.dispatch

            async def slow_dispatch(child, caller, *, batch_member=False):
                await asyncio.sleep(0.05)
                return await orig_dispatch(child, caller, batch_member=batch_member)

            daemon.dispatch = slow_dispatch
            r1, r2 = await asyncio.gather(
                daemon.batch_dispatch(payload, leader),
                daemon.batch_dispatch(payload, leader),
            )
            assert r1 == r2
            assert r1["result"]["dispatched_count"] == 3, r1
            assert r1["result"]["skipped"] == [], r1

            # A conflicting payload with the same request_id still raises STATE_CONFLICT.
            with pytest.raises(DeliveryError) as conflict:
                await daemon.batch_dispatch({**payload, "max_tasks": 1}, leader)
            assert conflict.value.code == "STATE_CONFLICT"
        finally:
            daemon.core.close()
            daemon.lock.close()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 5. controller/core.py: candidate.freeze_local full active task coverage
# ---------------------------------------------------------------------------


def test_candidate_freeze_local_rejects_partial_verification_covering_subset_of_develops(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-core", owned_paths=["src/core"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-ui", owned_paths=["public"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-hard-freeze", tasks=tasks, max_concurrent=4)
        # Test verifies only core or ui individually so separate verifications can pass.
        p.produce_git(
            "t-test",
            {
                "tests/smoke.test.mjs": (
                    "import test from 'node:test';\n"
                    "import assert from 'node:assert/strict';\n"
                    "test('smoke passes', () => { assert.equal(1 + 1, 2); });\n"
                )
            },
        )
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        # Verify dev-core alone, then dev-ui alone: both become DONE (local) via SEPARATE receipts!
        v1 = p.write("verification.local", test_task_id="t-test", develop_task_id="dev-core", test_runner="node_test")
        assert v1["status"] == "PASSED"
        v2 = p.write("verification.local", test_task_id="t-test", develop_task_id="dev-ui", test_runner="node_test")
        assert v2["status"] == "PASSED"
        assert p.get("dev-core")["state"] == "DONE"
        assert p.get("dev-ui")["state"] == "DONE"

        # Neither v1 nor v2 covers ALL active develop tasks -> freeze_local MUST fail!
        with pytest.raises(DeliveryError) as partial_err:
            p.write("candidate.freeze_local", candidate_id="cand-partial", verification_id=v2["verification_id"])
        assert partial_err.value.code == "CANDIDATE_PHASE_INCOMPLETE"
        with pytest.raises(DeliveryError) as latest_err:
            p.write("candidate.freeze_local", candidate_id="cand-latest")
        assert latest_err.value.code == "CANDIDATE_PHASE_INCOMPLETE"
    finally:
        harness.controller.close()


# ---------------------------------------------------------------------------
# 6. controller/core.py: oracle.apply_decomposition explicit workpacks mismatch
# ---------------------------------------------------------------------------


def test_oracle_apply_decomposition_rejects_mismatched_explicit_workpacks(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-oracle", owned_paths=[]) | {"role": "test", "kind": "analysis", "deliver_to": "local"},
        ]
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-hard-decomp", tasks=tasks, max_concurrent=4)
        embedded = _sample_workpacks_payload()
        markdown = "# Oracle Blueprint\n\n```coco-workpacks\n" + json.dumps(embedded, indent=2) + "\n```\n"
        content_ref, _ = p.produce_object("t-oracle", markdown)
        review_ref = p.object("Leader reviewed oracle blueprint.")
        author = p.get("t-oracle")

        divergent = deepcopy(embedded)
        divergent["acceptance_checks"] = ["Injected divergent acceptance check"]
        with pytest.raises(DeliveryError) as mismatch:
            p.write(
                "oracle.apply_decomposition",
                task_id="t-oracle",
                expected_revision=author["task_revision"],
                author_attempt_id=author["current_attempt_id"],
                oracle_id="oracle-v1",
                content_ref=content_ref,
                review_ref=review_ref,
                actor_id="owner",
                raw_message="Approve decomposed workpacks",
                workpacks=divergent,
            )
        assert mismatch.value.code == "INPUT_INVALID"

        # Passing exact matching explicit workpacks succeeds.
        bound = p.write(
            "oracle.apply_decomposition",
            task_id="t-oracle",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            oracle_id="oracle-v1",
            content_ref=content_ref,
            review_ref=review_ref,
            actor_id="owner",
            raw_message="Approve decomposed workpacks",
            workpacks=embedded,
        )
        assert bound["state"] == "frozen"
    finally:
        harness.controller.close()


# ---------------------------------------------------------------------------
# 7. controller/intent.py: oracle-free VERIFY_LOCAL & test retry invalidation
# ---------------------------------------------------------------------------


def test_oracle_free_multi_develop_emits_verify_local(tmp_path):
    from controller.specs import validate_profile
    from test_m2_r4_local_verification_contract import commit_files, git

    harness = ControllerFixture(tmp_path)
    try:
        harness.write_resources(limit=4)
        harness.query("resources.reload", "authority", caller=harness.operator)
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "--initial-branch=main")
        base = commit_files(
            repo,
            {
                "package.json": json.dumps({"name": "nofreeze", "type": "module"}) + "\n",
                "src/a/mod.mjs": "export const a = 0;\n",
                "src/b/mod.mjs": "export const b = 0;\n",
            },
        )
        scope = "m12-hard-nofreeze"
        harness.write(
            "project.register",
            scope,
            caller=harness.operator,
            expected_absent=True,
            repository_id="local-nofreeze",
            name="Oracle Free Fixture",
            target_branch="main",
            workspace=str(repo),
            policy={},
        )
        proj = harness.controller.store.get(scope, "project", scope)
        profile = validate_profile({
            **{k: v for k, v in proj["spec_profile"].items() if k != "profile_revision"},
            "oracle_required_before_delegated_implementation": False,
        })
        harness.controller.store.put(scope, "project", scope, {**proj, "spec_profile": profile}, proj["revision"])
        baseline_ref = harness.confirm_baseline(scope)
        tasks = [
            task("t-test", owned_paths=["tests"]) | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("dev-a", owned_paths=["src/a"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
            task("dev-b", owned_paths=["src/b"]) | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        harness.write("plan.commit", scope, expected_revision=0, baseline_ref=baseline_ref, tasks=tasks)
        harness.write("run.start", scope, expected_revision=0)
        harness.write(
            "resources.observe",
            "authority",
            caller=harness.operator,
            observation={"signal": "HOST_EXPOSED", "source": "m12-hard", "harness": "native"},
        )

        # Produce git outputs for t-test, dev-a, dev-b without any Oracle.
        for tid, files in (
            ("t-test", {"tests/a.test.mjs": "import test from 'node:test'; test('ok', () => {});\n"}),
            ("dev-a", {"src/a/mod.mjs": "export const a = 1;\n"}),
            ("dev-b", {"src/b/mod.mjs": "export const b = 2;\n"}),
        ):
            rec = harness.query("task.get", scope, task_id=tid)
            res = harness.write(
                "task.dispatch",
                scope,
                task_id=tid,
                expected_revision=rec["task_revision"],
                config_groups=["g"],
                workspace_prepare={"branch": f"coco/{tid}", "base_commit": base},
            )["result"]
            begin_payload = res["host_action"]["begin_payload"]
            begun = harness.controller.execute("subagent.begin", begin_payload, harness.leader(scope))["result"]
            running = harness.write(
                "subagent.bind",
                scope,
                attempt_id=begun["attempt_id"],
                expected_revision=begun["revision"],
                handle=f"m12-hard:{tid}:{begun['attempt_id']}",
            )["result"]
            ws = Path(res["workspace"])
            sha = commit_files(ws, files)
            fresh_rec = harness.query("task.get", scope, task_id=tid)
            epoch = harness.query("project.status", scope)["project"]["epoch"]
            harness.write(
                "task.submit_result",
                scope,
                attempt_id=running["attempt_id"],
                expected_revision=fresh_rec["task_revision"],
                execution_ended=True,
                exit_code=0,
                manifest={
                    "schema_version": 1,
                    "project_id": scope,
                    "task_id": tid,
                    "task_revision": fresh_rec["task_revision"],
                    "task_brief_digest": fresh_rec["brief_digest"],
                    "attempt_id": running["attempt_id"],
                    "authority_epoch": epoch,
                    "outcome": "OUTPUT_READY",
                    "outputs": [{"kind": "git_commit", "ref": sha}],
                },
            )

        brief = harness.query("project.brief", scope)
        _, cmd, verify_payload = _find_action(brief, "VERIFY_LOCAL")
        assert cmd == "verification.local"
        assert set(verify_payload["develop_task_ids"]) == {"dev-a", "dev-b"}, verify_payload
        verif = harness.controller.execute("verification.local", verify_payload, harness.leader(scope))["result"]
        assert verif["status"] == "PASSED", verif
        # Now candidate.freeze_local MUST succeed cleanly on the combined oracle-free verification!
        frozen = harness.write(
            "candidate.freeze_local",
            scope,
            candidate_id="cand-oracle-free",
            verification_id=verif["verification_id"],
        )["result"]
        assert frozen["candidate_id"] == "cand-oracle-free"
        assert frozen["verification_id"] == verif["verification_id"]
    finally:
        harness.controller.close()


def test_test_retry_after_failed_multi_verification_re_enables_verify_local(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = _MultiNodeDelivery(harness, tmp_path / "repo", scope="m12-hard-test-retry", max_concurrent=4)
        p.produce_git(
            "t-test",
            {
                "tests/app.test.mjs": (
                    "import test from 'node:test';\n"
                    "import assert from 'node:assert/strict';\n"
                    "test('buggy test', () => { assert.equal(1, 2); });\n"
                )
            },
        )
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-core", "dev-server", "dev-ui"])
        p.produce_git("dev-core", {"src/core/calc.mjs": NODE_CORE_GOOD})
        p.produce_git("dev-server", {"src/server/handler.mjs": NODE_SERVER_GOOD})
        p.produce_git("dev-ui", {"public/view.mjs": NODE_UI_GOOD})

        failed = p.write(
            "verification.local",
            test_task_id="t-test",
            develop_task_ids=["dev-core", "dev-server", "dev-ui"],
            test_runner="node_test",
        )
        assert failed["status"] == "FAILED"

        # Replace ONLY `t-test` output via scoped change_plan; develops stay unchanged.
        proj = p.read("project.status")["project"]
        test_rec = p.get("t-test")
        proposal = p.write(
            "change.propose",
            change_id="chg-fix-test",
            expected_plan_revision=proj["plan_revision"],
            expected_baseline_revision=proj["baseline_revision"],
            actor_id="owner",
            raw_message="Fix buggy assertion in independent test suite",
            edits=[{
                "task_id": "t-test",
                "expected_task_revision": test_rec["task_revision"],
                "patch": {"goal": "Fixed independent 3-way test suite"},
            }],
        )
        decision = p.write(
            "decision.submit",
            decision_id="dec-fix-test",
            kind="change_plan",
            expected_revision=proj["baseline_revision"],
            change_id="chg-fix-test",
            proposal_digest=proposal["proposal_digest"],
            task_ids=["t-test"],
            actor_id="owner",
            raw_message="Approve test suite fix",
        )
        p.write(
            "change.apply",
            change_id="chg-fix-test",
            expected_revision=proposal["revision"],
            decision_ref=decision["decision_id"],
        )
        p.produce_git(
            "t-test",
            {"tests/app.test.mjs": NODE_THREE_WAY_TEST},
            workspace_prepare={"branch": "coco/t-test-r2", "base_commit": p.base},
        )

        brief = p.read("project.brief")
        assert "VERIFY_LOCAL" in _action_codes(brief), brief["next_actions"]
        assert "RETRY_FAILED_VERIFICATION" not in _action_codes(brief), brief["next_actions"]
    finally:
        harness.controller.close()


# ---------------------------------------------------------------------------
# 8. controller/intent.py: tiered effort routing in BATCH_DISPATCH_TASKS
# ---------------------------------------------------------------------------


def test_brief_batch_dispatch_selects_matching_tiered_effort_group(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("t-test", owned_paths=["tests"])
            | {
                "role": "test",
                "kind": "verification",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
            task("dev-a", owned_paths=["src/a"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
            task("dev-b", owned_paths=["src/b"])
            | {
                "role": "develop",
                "kind": "change",
                "deliver_to": "local",
                "resource_policy": {"constraints": {"effort": "high"}},
            },
        ]
        p = _MultiNodeDelivery(
            harness,
            tmp_path / "repo",
            scope="m12-hard-tier",
            tasks=tasks,
            max_concurrent=4,
            tiered_pool=True,
        )
        p.produce_git(
            "t-test",
            {"tests/app.test.mjs": NODE_THREE_WAY_TEST},
            workspace_prepare={"branch": "coco/t-test-r2", "base_commit": p.base},
        )
        p.register_oracle("t-test", oracle_id="oracle-v1", target_task_ids=["dev-a", "dev-b"])

        tiered_resources = {
            "architect": {
                "maxConcurrent": 4,
                "pool": {
                    "test": [{"model": "gpt-6.2-sol", "effort": "ultra", "harness": "native"}],
                    "develop": [{"model": "gpt-6.2-sol", "effort": "ultra", "harness": "native"}],
                },
            },
            "workers": {
                "maxConcurrent": 4,
                "pool": {
                    "test": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "native"}],
                    "develop": [{"model": "gpt-6.2-sol", "effort": "high", "harness": "native"}],
                },
            },
        }
        harness.resource_source.write_text(json.dumps(tiered_resources), encoding="utf-8")
        harness.query("resources.reload", "authority", caller=harness.operator)

        brief = p.read("project.brief")
        _, cmd, payload = _find_action(brief, "BATCH_DISPATCH_TASKS")
        assert cmd == "task.batch_dispatch"
        assert payload["config_groups"] == ["workers"], payload
        # Executing the exact recommended command dispatches both tasks cleanly!
        res = p.call("task.batch_dispatch", payload)["result"]
        assert res["dispatched_count"] == 2, res
    finally:
        harness.controller.close()
