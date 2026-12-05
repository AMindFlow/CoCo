"""Independent Test Oracle for CoCo M10 (Beta 7): COCO-BETA-R32 & COCO-BETA-R33.

EXPECTED_RED on the pre-M10 implementation. Uses real Controller SQLite stores,
real Git repositories & unified-diff `git_commit` receipts, real `verification.local`
pytest runs, and real unmodified `controller/console_static/app.js` in Node under
strict CSP guards. No production code, docs, or other tests are modified.

Covers:
1. R32 (`project.brief` collision-free deterministic idempotent `request_id`s):
   - Full 2-round + 1-retry local delivery workflow executing `project.brief()`'s
     `DISPATCH_TASK`, `VERIFY_LOCAL`, and `RETRY_FAILED_VERIFICATION` commands
     verbatim without editing `request_id` (0 `STATE_CONFLICT`, every distinct
     dispatch/verify step gets a unique non-static `request_id`, never
     `"dispatch-1"` or `"verify-1"`, and re-submitting the identical
     `DISPATCH_TASK` command before any state change replays idempotently
     without creating a second attempt).
   - Lifecycle, Oracle, and Suspect reconciliation write actions
     (`CONFIRM_BASELINE`, `COMMIT_PLAN`, `START_RUN`, `REGISTER_ORACLE`,
     `REVIEW_ORACLE`, `COMPLETE_ORACLE_TASK`, `RECONCILE_SUSPECT`) all produce
     deterministic entity/revision-scoped `request_id`s (never static
     `"baseline-1"`, `"plan-1"`, `"run-start-1"`, `"oracle-review-1"`,
     `"oracle-register-1"`, `"complete-<id>-1"`, `"reconcile-1"`).
2. R33 (Multi-file `git_commit` Oracle preview disambiguation, explicit
   `document_path`, console rendering, and skills doc alignment):
   - Round-6 exact reproduction (no `document_path`): V1 commits
     `docs/oracle-v1.md` + `tests/test_v1.py`; V2 commits identical
     `docs/oracle-v1.md` + new `docs/oracle-v2.md` + `tests/test_v2.py` via
     real `git_commit` receipts -> `oracle-v1` shows `# V1 acceptance oracle`
     (`oracle_document_path == "docs/oracle-v1.md"`), `oracle-v2` shows
     `# V2 acceptance oracle` (`oracle_document_path == "docs/oracle-v2.md"`,
     `oracle_candidate_paths` contains both paths).
   - Priority 3 (version-less filename dedup): `docs/alpha-spec.md` vs
     `docs/beta-notes.md` with no shared version tokens selects
     `docs/beta-notes.md` for the second Oracle.
   - Priority 4 (`oracle`-named doc beats generic `README.md`): single commit
     with `README.md` and `docs/oracle.md` selects `docs/oracle.md`.
   - Explicit `document_path` contract & behavior on `oracle.register` and
     `oracle.draft`: optional string field in `command.contract`, Priority 1
     pinning over `docs/oracle-v2.md`, preservation across `oracle.draft` ->
     `oracle.review`, and `INPUT_INVALID` with `field_path == "/document_path"`
     on missing file, traversal `"../escape.md"`, or non-string `123`.
   - Console UI (`controller/console_static/app.js` in Node): renders
     `oracle_document_path` as plain text under strict CSP with zero HTML
     element injection even on `<img src=x onerror=alert(1)>`.
   - Skills doc alignment: `skills/SKILL.md` consistently uses `"local"` group
     and `"codex_exec"` harness; `skills/common.md` documents that missing
     `COCO_TOKEN` allows MCP stdio `initialize` and fails closed on MCP tool
     calls (`AUTH_REQUIRED`).
"""

from copy import deepcopy
import json
from pathlib import Path
import re

import pytest

from controller.errors import DeliveryError
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import commit_files, git
from test_m8_r26_r27_contracts_observability_hygiene_delivery_contract import (
    CONSOLE_STATIC,
    _assert_static_console_strict_csp,
    _run_delivery_app_js_in_node,
)
from test_m9_r30_r31_mcp_baseline_diagnostics_isolation_contract import (
    M9Delivery,
    R1_IMPL,
    R1_TEST_SUITE,
    R2_IMPL,
    R2_TEST_SUITE,
    _parse_cli_action_command,
)


REPO_ROOT = Path(__file__).resolve().parent.parent

R1_IMPL_BUGGY = (
    "def valid_port(port: int) -> bool:\n"
    "    return isinstance(port, int) and 0 <= port <= 65535\n"
)

V1_ORACLE_MD = (
    "# V1 acceptance oracle\n\n"
    "- Accept integer ports strictly within 1..65535.\n"
    "- Reject 0, negatives, booleans, and values above 65535.\n"
)

V2_ORACLE_MD = (
    "# V2 acceptance oracle\n\n"
    "- Identify privileged ports strictly within 1..1023.\n"
    "- Reject 0, negatives, booleans, and ports >= 1024.\n"
)


# --- Local minimal helpers built on M9Delivery / ControllerFixture ---


def _find_action(brief, code):
    actions = brief.get("next_actions") or []
    matched = [entry for entry in actions if isinstance(entry, dict) and entry.get("code") == code]
    assert matched, f"Expected next_action {code!r} in project.brief, got: {actions!r}"
    action = matched[0]
    cmd_name, payload = _parse_cli_action_command(action["command"])
    return action, cmd_name, payload


def _read_deterministic_action(delivery, code):
    brief_1 = delivery.read("project.brief")
    brief_2 = delivery.read("project.brief")
    _, cmd_1, payload_1 = _find_action(brief_1, code)
    _, cmd_2, payload_2 = _find_action(brief_2, code)
    assert cmd_1 == cmd_2
    assert payload_1 == payload_2, (
        f"Repeated project.brief() in unchanged state must emit identical payload/request_id for {code}: "
        f"{payload_1!r} != {payload_2!r}"
    )
    req_id = payload_1.get("request_id")
    assert isinstance(req_id, str) and req_id.strip(), f"Missing request_id for {code}: {payload_1!r}"
    return cmd_1, payload_1


def _assert_real_git_commit_receipt(delivery, output_entry, *, expected_paths=()):
    assert output_entry.get("source_kind") == "git_commit", output_entry
    receipt_ref = output_entry["ref"]
    receipt = json.loads(delivery.read("object.get", object_ref=receipt_ref)["content"])
    assert isinstance(receipt, dict) and receipt.get("kind") == "git_commit", receipt
    patch_refs = [
        item["ref"]
        for item in (receipt.get("objects") or [])
        if isinstance(item, dict) and item.get("kind") == "patch" and isinstance(item.get("ref"), str)
    ]
    assert patch_refs, f"Expected real patch object in git_commit receipt: {receipt!r}"
    patch_text = delivery.read("object.get", object_ref=patch_refs[0])["content"]
    for rel_path in expected_paths:
        assert f"diff --git a/{rel_path} b/{rel_path}" in patch_text, (
            f"Expected {rel_path!r} in real unified diff patch:\n{patch_text}"
        )
    return receipt_ref, patch_refs[0], patch_text


def _complete_dispatched_git(delivery, task_id, attempt, files, *, expected_paths=()):
    begun = delivery.write(
        "subagent.begin",
        attempt_id=attempt["attempt_id"],
        expected_revision=attempt["revision"],
        ticket=attempt["ticket"],
        plan_digest=attempt["plan_digest"],
    )
    running = delivery.write(
        "subagent.bind",
        attempt_id=begun["attempt_id"],
        expected_revision=begun["revision"],
        handle=f"m10-fixture:{task_id}:{begun['attempt_id']}",
    )
    record = delivery.get(task_id)
    sha = commit_files(Path(record["workspace"]), files)
    delivery.write(
        "task.submit_result",
        attempt_id=running["attempt_id"],
        expected_revision=record["task_revision"],
        execution_ended=True,
        exit_code=0,
        manifest={
            "schema_version": 1,
            "project_id": delivery.scope,
            "task_id": task_id,
            "task_revision": record["task_revision"],
            "task_brief_digest": record["brief_digest"],
            "attempt_id": running["attempt_id"],
            "authority_epoch": delivery.read("project.status")["project"]["epoch"],
            "outcome": "OUTPUT_READY",
            "outputs": [{"kind": "git_commit", "ref": sha}],
        },
    )
    ended = delivery.read("subagent.status", attempt_id=running["attempt_id"])
    assert ended["state"] == "SUCCEEDED" and ended["terminal_confirmed"] is True
    output_entry = delivery.outputs(task_id)[0]
    receipt_ref, patch_ref, _ = _assert_real_git_commit_receipt(
        delivery, output_entry, expected_paths=expected_paths or tuple(files.keys())
    )
    return sha, receipt_ref, patch_ref, ended


def _register_raw_project(harness, repo, *, scope):
    repo.mkdir()
    git(repo, "init", "--initial-branch=main")
    base = commit_files(
        repo,
        {
            "src/__init__.py": "def valid_port(port: int) -> bool:\n    raise NotImplementedError\n",
            "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n',
        },
    )
    harness.controller.execute(
        "project.register",
        {
            "scope_id": scope,
            "request_id": f"reg-{scope}",
            "expected_absent": True,
            "repository_id": f"local-{scope}",
            "name": f"M10 Raw Project {scope}",
            "target_branch": "main",
            "workspace": str(repo),
            "policy": {},
        },
        harness.operator,
    )
    return base


def _oracle_details_by_id(delivery):
    brief = delivery.read("project.brief", include_details=True)
    details = brief.get("details")
    assert isinstance(details, dict) and isinstance(details.get("oracles"), list), brief
    return {row["oracle_id"]: row for row in details["oracles"]}


# =============================================================================
# COCO-BETA-R32: project.brief collision-free deterministic idempotent request_ids
# =============================================================================


def test_r32_two_round_plus_retry_executes_brief_dispatch_and_verify_verbatim_with_zero_conflicts(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v1", owned_paths=["tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m10-r32-flow", tasks=tasks)

        dispatch_request_ids = []
        verify_request_ids = []

        # --- Round 1, Step 1: DISPATCH_TASK for `test-v1` verbatim + idempotent replay ---
        cmd, payload = _read_deterministic_action(p, "DISPATCH_TASK")
        assert cmd == "task.dispatch"
        assert payload["task_id"] == "test-v1"
        assert payload["request_id"] != "dispatch-1", payload
        dispatch_request_ids.append(payload["request_id"])

        first_dispatch_resp = p.call(cmd, deepcopy(payload))
        # Re-submitting the identical DISPATCH_TASK command before any state change must replay idempotently.
        replay_dispatch_resp = p.call(cmd, deepcopy(payload))
        assert replay_dispatch_resp == first_dispatch_resp
        assert replay_dispatch_resp["result"]["attempt_id"] == first_dispatch_resp["result"]["attempt_id"]
        test_v1_attempts = [
            a for a in p.read("project.status")["attempts"] if a["task_id"] == "test-v1"
        ]
        assert len(test_v1_attempts) == 1, f"Idempotent DISPATCH_TASK replay created a duplicate attempt: {test_v1_attempts!r}"

        _complete_dispatched_git(
            p,
            "test-v1",
            first_dispatch_resp["result"]["attempt"],
            {"tests/test_v1.py": R1_TEST_SUITE},
        )
        p.register_oracle_from_task("test-v1", oracle_id="oracle-v1", target_task_ids=["develop"])

        # --- Round 1, Step 2: DISPATCH_TASK for `develop` (attempt 1, buggy) verbatim ---
        cmd, payload = _read_deterministic_action(p, "DISPATCH_TASK")
        assert cmd == "task.dispatch"
        assert payload["task_id"] == "develop"
        assert payload["request_id"] != "dispatch-1", payload
        dispatch_request_ids.append(payload["request_id"])

        dev_attempt_1 = p.call(cmd, deepcopy(payload))["result"]["attempt"]
        _complete_dispatched_git(p, "develop", dev_attempt_1, {"src/__init__.py": R1_IMPL_BUGGY})

        # --- Round 1, Step 3: VERIFY_LOCAL (buggy -> FAILED) verbatim ---
        cmd, payload = _read_deterministic_action(p, "VERIFY_LOCAL")
        assert cmd == "verification.local"
        assert payload["test_task_id"] == "test-v1"
        assert payload["develop_task_id"] == "develop"
        assert payload["request_id"] != "verify-1", payload
        verify_request_ids.append(payload["request_id"])

        verify_r1_fail = p.call(cmd, deepcopy(payload))["result"]
        assert verify_r1_fail["status"] == "FAILED", verify_r1_fail

        # --- Round 1, Step 4: RETRY_FAILED_VERIFICATION (`task.retry`) verbatim ---
        cmd, payload = _read_deterministic_action(p, "RETRY_FAILED_VERIFICATION")
        assert cmd == "task.retry"
        assert payload["task_id"] == "develop"
        retried_dev = p.call(cmd, deepcopy(payload))["result"]
        assert retried_dev["state"] == "READY"

        # --- Round 1, Step 5: DISPATCH_TASK for `develop` (retry attempt 2, fixed) verbatim ---
        cmd, payload = _read_deterministic_action(p, "DISPATCH_TASK")
        assert cmd == "task.dispatch"
        assert payload["task_id"] == "develop"
        assert payload["request_id"] != "dispatch-1", payload
        assert payload["request_id"] != dispatch_request_ids[-1], (
            "Retry DISPATCH_TASK on same task_id/task_revision must get a new request_id "
            f"reflecting incremented attempt count: {payload['request_id']!r}"
        )
        dispatch_request_ids.append(payload["request_id"])

        dev_attempt_2 = p.call(cmd, deepcopy(payload))["result"]["attempt"]
        assert dev_attempt_2["attempt_id"] != dev_attempt_1["attempt_id"]
        d1_sha, _, _, _ = _complete_dispatched_git(p, "develop", dev_attempt_2, {"src/__init__.py": R1_IMPL})

        # --- Round 1, Step 6: VERIFY_LOCAL (fixed -> PASSED) verbatim ---
        cmd, payload = _read_deterministic_action(p, "VERIFY_LOCAL")
        assert cmd == "verification.local"
        assert payload["test_task_id"] == "test-v1"
        assert payload["develop_task_id"] == "develop"
        assert payload["request_id"] != "verify-1", payload
        assert payload["request_id"] != verify_request_ids[-1], (
            "Post-retry VERIFY_LOCAL must get a new request_id rather than reusing the FAILED request_id: "
            f"{payload['request_id']!r}"
        )
        verify_request_ids.append(payload["request_id"])

        verify_r1_pass = p.call(cmd, deepcopy(payload))["result"]
        assert verify_r1_pass["status"] == "PASSED", verify_r1_pass
        assert verify_r1_pass["develop_commit"] == d1_sha
        assert p.read("project.brief")["project_summary"]["local_delivery_complete"] is True

        # --- Round 2: change.propose (add `test-v2`, patch `develop`, retire `test-v1`) -> apply ---
        test_v1_done = p.get("test-v1")
        dev_r1_done = p.get("develop")
        p.apply_change(
            change_id="round-2",
            new_tasks=[
                {
                    "task_id": "test-v2",
                    "role": "test",
                    "kind": "verification",
                    "goal": "Verify Round 2 privileged port helper",
                    "owned_paths": ["tests"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
            edits=[
                {
                    "task_id": "test-v1",
                    "expected_task_revision": test_v1_done["task_revision"],
                    "retire": True,
                },
                {
                    "task_id": "develop",
                    "expected_task_revision": dev_r1_done["task_revision"],
                    "patch": {"goal": "Implement Round 2 privileged port helper"},
                },
            ],
        )
        assert p.get("test-v1")["state"] == "SUPERSEDED"

        # --- Round 2, Step 7: DISPATCH_TASK for `test-v2` verbatim ---
        cmd, payload = _read_deterministic_action(p, "DISPATCH_TASK")
        assert cmd == "task.dispatch"
        assert payload["task_id"] == "test-v2"
        assert payload["request_id"] != "dispatch-1", payload
        assert payload["workspace_prepare"]["base_commit"] == d1_sha
        dispatch_request_ids.append(payload["request_id"])

        test_v2_attempt = p.call(cmd, deepcopy(payload))["result"]["attempt"]
        _complete_dispatched_git(p, "test-v2", test_v2_attempt, {"tests/test_v2.py": R2_TEST_SUITE})
        p.register_oracle_from_task("test-v2", oracle_id="oracle-v2", target_task_ids=["develop"])

        # --- Round 2, Step 8: DISPATCH_TASK for revised `develop` verbatim ---
        cmd, payload = _read_deterministic_action(p, "DISPATCH_TASK")
        assert cmd == "task.dispatch"
        assert payload["task_id"] == "develop"
        assert payload["request_id"] != "dispatch-1", payload
        assert payload["workspace_prepare"]["base_commit"] == d1_sha
        dispatch_request_ids.append(payload["request_id"])

        dev_r2_attempt = p.call(cmd, deepcopy(payload))["result"]["attempt"]
        _complete_dispatched_git(p, "develop", dev_r2_attempt, {"src/__init__.py": R2_IMPL})

        # --- Round 2, Step 9: VERIFY_LOCAL (Round 2 -> PASSED) verbatim ---
        cmd, payload = _read_deterministic_action(p, "VERIFY_LOCAL")
        assert cmd == "verification.local"
        assert payload["test_task_id"] == "test-v2"
        assert payload["develop_task_id"] == "develop"
        assert payload["request_id"] != "verify-1", payload
        verify_request_ids.append(payload["request_id"])

        verify_r2_pass = p.call(cmd, deepcopy(payload))["result"]
        assert verify_r2_pass["status"] == "PASSED", verify_r2_pass
        assert p.read("project.brief")["project_summary"]["local_delivery_complete"] is True

        # Every distinct dispatch and verify step received a globally unique non-static request_id.
        assert len(dispatch_request_ids) == 5
        assert len(set(dispatch_request_ids)) == 5, dispatch_request_ids
        assert len(verify_request_ids) == 3
        assert len(set(verify_request_ids)) == 3, verify_request_ids
        assert set(dispatch_request_ids).isdisjoint(verify_request_ids)
        assert "dispatch-1" not in dispatch_request_ids
        assert "verify-1" not in verify_request_ids
    finally:
        harness.controller.close()


def test_r32_lifecycle_oracle_and_reconcile_next_actions_produce_deterministic_scoped_request_ids(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        harness.observe_native()
        _register_raw_project(harness, tmp_path / "repo-a", scope="alpha")
        _register_raw_project(harness, tmp_path / "repo-b", scope="beta")

        def read_action_pair(scope, code):
            b1 = harness.query("project.brief", scope)
            b2 = harness.query("project.brief", scope)
            _, c1, p1 = _find_action(b1, code)
            _, c2, p2 = _find_action(b2, code)
            assert c1 == c2 and p1 == p2, (scope, code, p1, p2)
            req = p1["request_id"]
            assert isinstance(req, str) and req.strip(), (scope, code, p1)
            return c1, p1

        # 1) CONFIRM_BASELINE: non-static, deterministic, distinct across scopes, executable as operator.
        cmd_a, base_a = read_action_pair("alpha", "CONFIRM_BASELINE")
        cmd_b, base_b = read_action_pair("beta", "CONFIRM_BASELINE")
        assert cmd_a == "baseline.confirm" and cmd_b == "baseline.confirm"
        assert base_a["request_id"] != "baseline-1"
        assert base_b["request_id"] != "baseline-1"
        assert base_a["request_id"] != base_b["request_id"]
        harness.controller.execute(cmd_a, base_a, harness.operator)
        harness.controller.execute(cmd_b, base_b, harness.operator)

        # 2) COMMIT_PLAN: non-static, deterministic, distinct across scopes, executable as operator.
        cmd_a, plan_a = read_action_pair("alpha", "COMMIT_PLAN")
        cmd_b, plan_b = read_action_pair("beta", "COMMIT_PLAN")
        assert cmd_a == "plan.commit" and cmd_b == "plan.commit"
        assert plan_a["request_id"] != "plan-1"
        assert plan_b["request_id"] != "plan-1"
        assert plan_a["request_id"] != plan_b["request_id"]

        alpha_plan = deepcopy(plan_a) | {
            "tasks": [
                task("t-oracle-1", owned_paths=["docs/oracle-r1"])
                | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-test", owned_paths=["tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("t-dev", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ]
        }
        beta_plan = deepcopy(plan_b) | {
            "tasks": [
                task("t-oracle-b", owned_paths=["docs/oracle"])
                | {"role": "test", "kind": "analysis", "deliver_to": "local"},
                task("t-dev-b", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ]
        }
        harness.controller.execute(cmd_a, alpha_plan, harness.operator)
        harness.controller.execute(cmd_b, beta_plan, harness.operator)

        # 3) START_RUN: non-static, deterministic, distinct across scopes, executable verbatim as operator.
        cmd_a, start_a = read_action_pair("alpha", "START_RUN")
        cmd_b, start_b = read_action_pair("beta", "START_RUN")
        assert cmd_a == "run.start" and cmd_b == "run.start"
        assert start_a["request_id"] != "run-start-1"
        assert start_b["request_id"] != "run-start-1"
        assert start_a["request_id"] != start_b["request_id"]
        harness.controller.execute(cmd_a, start_a, harness.operator)
        harness.controller.execute(cmd_b, start_b, harness.operator)

        def produce_object_output(scope, task_id, text):
            rec = harness.query("task.get", scope, task_id=task_id)
            dispatched = harness.write(
                "task.dispatch",
                scope,
                task_id=task_id,
                expected_revision=rec["task_revision"],
                config_groups=["g"],
            )["result"]["attempt"]
            begun = harness.write(
                "subagent.begin",
                scope,
                attempt_id=dispatched["attempt_id"],
                expected_revision=dispatched["revision"],
                ticket=dispatched["ticket"],
                plan_digest=dispatched["plan_digest"],
            )["result"]
            running = harness.write(
                "subagent.bind",
                scope,
                attempt_id=begun["attempt_id"],
                expected_revision=begun["revision"],
                handle=f"m10-obj:{scope}:{task_id}:{begun['attempt_id']}",
            )["result"]
            rec = harness.query("task.get", scope, task_id=task_id)
            obj_ref = harness.write("object.put", scope, content=text)["result"]["object_ref"]
            harness.write(
                "task.submit_result",
                scope,
                attempt_id=running["attempt_id"],
                expected_revision=rec["task_revision"],
                execution_ended=True,
                exit_code=0,
                manifest={
                    "schema_version": 1,
                    "project_id": scope,
                    "task_id": task_id,
                    "task_revision": rec["task_revision"],
                    "task_brief_digest": rec["brief_digest"],
                    "attempt_id": running["attempt_id"],
                    "authority_epoch": harness.query("project.status", scope)["project"]["epoch"],
                    "outcome": "OUTPUT_READY",
                    "outputs": [{"kind": "object", "ref": obj_ref}],
                },
            )
            return obj_ref, harness.query("task.get", scope, task_id=task_id)

        # 4) REGISTER_ORACLE & COMPLETE_ORACLE_TASK (twice in the same project -> distinct, zero conflict).
        produce_object_output("alpha", "t-oracle-1", "# Round 1 Oracle\n")
        cmd_reg_1, reg_1 = read_action_pair("alpha", "REGISTER_ORACLE")
        assert cmd_reg_1 == "oracle.register"
        assert reg_1["request_id"] != "oracle-register-1", reg_1
        review_ref_1 = harness.write("object.put", "alpha", content="Approved oracle 1")["result"]["object_ref"]
        harness.controller.execute(
            cmd_reg_1,
            deepcopy(reg_1) | {"review_ref": review_ref_1},
            harness.leader("alpha"),
        )

        cmd_comp_1, comp_1 = read_action_pair("alpha", "COMPLETE_ORACLE_TASK")
        assert cmd_comp_1 == "task.complete"
        assert comp_1["request_id"] != f"complete-{comp_1['task_id']}-1", comp_1
        harness.controller.execute(cmd_comp_1, comp_1, harness.leader("alpha"))
        assert harness.query("task.get", "alpha", task_id="t-oracle-1")["state"] == "DONE"

        # Add a second oracle task & patch `t-dev` to exercise a second REGISTER_ORACLE + COMPLETE_ORACLE_TASK.
        proj_alpha = harness.query("project.status", "alpha")["project"]
        dev_alpha = harness.query("task.get", "alpha", task_id="t-dev")
        proposal = harness.write(
            "change.propose",
            "alpha",
            change_id="chg-oracle-2",
            expected_plan_revision=proj_alpha["plan_revision"],
            expected_baseline_revision=proj_alpha["baseline_revision"],
            raw_message="Add second oracle task",
            actor_id="owner",
            new_tasks=[
                {
                    "task_id": "t-oracle-2",
                    "role": "test",
                    "kind": "analysis",
                    "goal": "Author Round 2 behavioral oracle",
                    "owned_paths": ["docs/oracle-r2"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
            edits=[
                {
                    "task_id": "t-dev",
                    "expected_task_revision": dev_alpha["task_revision"],
                    "patch": {"goal": "Implement Round 2 behavior"},
                }
            ],
        )["result"]
        affected = sorted(proposal["affected_task_revisions"].keys() | proposal["new_tasks"].keys())
        decision = harness.write(
            "decision.submit",
            "alpha",
            decision_id="dec-chg-oracle-2",
            expected_revision=proj_alpha["baseline_revision"],
            kind="change_plan",
            raw_message="Approve second oracle task",
            actor_id="owner",
            change_id="chg-oracle-2",
            proposal_digest=proposal["proposal_digest"],
            task_ids=affected,
        )["result"]
        harness.write(
            "change.apply",
            "alpha",
            change_id="chg-oracle-2",
            expected_revision=proposal["revision"],
            decision_ref=decision["decision_id"],
        )

        produce_object_output("alpha", "t-oracle-2", "# Round 2 Oracle\n")
        cmd_reg_2, reg_2 = read_action_pair("alpha", "REGISTER_ORACLE")
        assert cmd_reg_2 == "oracle.register"
        assert reg_2["request_id"] != "oracle-register-1", reg_2
        assert reg_2["request_id"] != reg_1["request_id"]
        review_ref_2 = harness.write("object.put", "alpha", content="Approved oracle 2")["result"]["object_ref"]
        harness.controller.execute(
            cmd_reg_2,
            deepcopy(reg_2) | {"review_ref": review_ref_2},
            harness.leader("alpha"),
        )

        cmd_comp_2, comp_2 = read_action_pair("alpha", "COMPLETE_ORACLE_TASK")
        assert cmd_comp_2 == "task.complete"
        assert comp_2["request_id"] != f"complete-{comp_2['task_id']}-1", comp_2
        assert comp_2["request_id"] != comp_1["request_id"]
        harness.controller.execute(cmd_comp_2, comp_2, harness.leader("alpha"))
        assert harness.query("task.get", "alpha", task_id="t-oracle-2")["state"] == "DONE"

        # 5) REVIEW_ORACLE: two sequential draft oracles in `beta` -> distinct non-static request_ids, zero conflict.
        content_ref_b, t_oracle_b = produce_object_output("beta", "t-oracle-b", "# Beta Draft Oracle\n")
        harness.write(
            "oracle.draft",
            "beta",
            task_id="t-oracle-b",
            expected_revision=t_oracle_b["task_revision"],
            author_attempt_id=t_oracle_b["current_attempt_id"],
            content_ref=content_ref_b,
            oracle_id="oracle-draft-1",
            target_task_ids=["t-dev-b"],
        )
        cmd_rev_1, rev_1 = read_action_pair("beta", "REVIEW_ORACLE")
        assert cmd_rev_1 == "oracle.review"
        assert rev_1["oracle_id"] == "oracle-draft-1"
        assert rev_1["request_id"] != "oracle-review-1", rev_1
        rej_ref = harness.write("object.put", "beta", content="Needs stricter edge cases")["result"]["object_ref"]
        harness.controller.execute(
            cmd_rev_1,
            deepcopy(rev_1) | {"review_ref": rej_ref, "outcome": "rejected"},
            harness.leader("beta"),
        )

        harness.write(
            "oracle.draft",
            "beta",
            task_id="t-oracle-b",
            expected_revision=t_oracle_b["task_revision"],
            author_attempt_id=t_oracle_b["current_attempt_id"],
            content_ref=content_ref_b,
            oracle_id="oracle-draft-2",
            target_task_ids=["t-dev-b"],
        )
        cmd_rev_2, rev_2 = read_action_pair("beta", "REVIEW_ORACLE")
        assert cmd_rev_2 == "oracle.review"
        assert rev_2["oracle_id"] == "oracle-draft-2"
        assert rev_2["request_id"] != "oracle-review-1", rev_2
        assert rev_2["request_id"] != rev_1["request_id"]
        acc_ref = harness.write("object.put", "beta", content="Accepted revised draft")["result"]["object_ref"]
        harness.controller.execute(
            cmd_rev_2,
            deepcopy(rev_2) | {"review_ref": acc_ref, "outcome": "accepted"},
            harness.leader("beta"),
        )

        # 6) RECONCILE_SUSPECT: two sequential SUSPECT attempts in `alpha` -> distinct non-static request_ids.
        store = harness.controller.store
        base_alpha = git(tmp_path / "repo-a", "rev-parse", "HEAD")

        def create_suspect_attempt(*, with_workspace):
            t_rec = harness.query("task.get", "alpha", task_id="t-test")
            extra = (
                {"workspace_prepare": {"branch": "coco/t-test", "base_commit": base_alpha}}
                if with_workspace
                else {}
            )
            att = harness.write(
                "task.dispatch",
                "alpha",
                task_id="t-test",
                expected_revision=t_rec["task_revision"],
                config_groups=["g"],
                **extra,
            )["result"]["attempt"]
            begun = harness.write(
                "subagent.begin",
                "alpha",
                attempt_id=att["attempt_id"],
                expected_revision=att["revision"],
                ticket=att["ticket"],
                plan_digest=att["plan_digest"],
            )["result"]
            old = store.get("alpha", "attempt", begun["attempt_id"])
            store.put("alpha", "attempt", begun["attempt_id"], {**old, "state": "SUSPECT", "terminal_confirmed": False}, old["revision"])
            return begun["attempt_id"]

        suspect_1 = create_suspect_attempt(with_workspace=True)
        cmd_rec_1, rec_1 = read_action_pair("alpha", "RECONCILE_SUSPECT")
        assert cmd_rec_1 == "subagent.reconcile_suspect"
        assert rec_1["attempt_id"] == suspect_1
        assert rec_1["request_id"] != "reconcile-1", rec_1
        ev_1 = harness.write("object.put", "alpha", content="Operator confirmed suspect 1 terminated")["result"]["object_ref"]
        harness.controller.execute(
            cmd_rec_1,
            deepcopy(rec_1) | {"isolation_attestation": "Host scope 1 terminated.", "evidence_ref": ev_1},
            harness.operator,
        )

        t_test_blocked = harness.query("task.get", "alpha", task_id="t-test")
        harness.write(
            "task.retry",
            "alpha",
            task_id="t-test",
            expected_revision=t_test_blocked["revision"],
            reason="Retry after suspect 1 reconciliation",
        )
        suspect_2 = create_suspect_attempt(with_workspace=False)
        cmd_rec_2, rec_2 = read_action_pair("alpha", "RECONCILE_SUSPECT")
        assert cmd_rec_2 == "subagent.reconcile_suspect"
        assert rec_2["attempt_id"] == suspect_2
        assert rec_2["request_id"] != "reconcile-1", rec_2
        assert rec_2["request_id"] != rec_1["request_id"]
        ev_2 = harness.write("object.put", "alpha", content="Operator confirmed suspect 2 terminated")["result"]["object_ref"]
        harness.controller.execute(
            cmd_rec_2,
            deepcopy(rec_2) | {"isolation_attestation": "Host scope 2 terminated.", "evidence_ref": ev_2},
            harness.operator,
        )
    finally:
        harness.controller.close()


# =============================================================================
# COCO-BETA-R33: Multi-file git_commit Oracle preview disambiguation & binding
# =============================================================================


def test_r33_round6_multifile_git_commit_oracle_preview_disambiguates_v1_and_v2_without_document_path(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v1", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m10-r33-r6", tasks=tasks)

        # V1: commit `docs/oracle-v1.md` + `tests/test_v1.py`, register `oracle-v1` via real git_commit receipt (no document_path).
        p.produce_git(
            "test-v1",
            {
                "docs/oracle-v1.md": V1_ORACLE_MD,
                "tests/test_v1.py": R1_TEST_SUITE,
            },
        )
        out_v1 = p.outputs("test-v1")[0]
        _, patch_v1, _ = _assert_real_git_commit_receipt(
            p, out_v1, expected_paths=("docs/oracle-v1.md", "tests/test_v1.py")
        )
        p.register_oracle_from_task("test-v1", oracle_id="oracle-v1", target_task_ids=["develop"])

        d1, _ = p.produce_git("develop", {"src/__init__.py": R1_IMPL})
        r1_ver = p.write(
            "verification.local",
            test_task_id="test-v1",
            develop_task_id="develop",
            test_targets=["tests/test_v1.py"],
            wall_seconds=30,
        )
        assert r1_ver["status"] == "PASSED", r1_ver

        # Round 2: retire `test-v1`, patch `develop`, add `test-v2` owning `docs` & `tests`.
        test_v1_rec = p.get("test-v1")
        dev_rec = p.get("develop")
        p.apply_change(
            change_id="round-2-oracles",
            new_tasks=[
                {
                    "task_id": "test-v2",
                    "role": "test",
                    "kind": "verification",
                    "goal": "Author V2 oracle and tests while carrying docs/oracle-v1.md",
                    "owned_paths": ["docs", "tests"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
            edits=[
                {
                    "task_id": "test-v1",
                    "expected_task_revision": test_v1_rec["task_revision"],
                    "retire": True,
                },
                {
                    "task_id": "develop",
                    "expected_task_revision": dev_rec["task_revision"],
                    "patch": {"goal": "Implement Round 2 privileged port helper"},
                },
            ],
        )

        # V2: commit BOTH identical `docs/oracle-v1.md` AND new `docs/oracle-v2.md` + `tests/test_v2.py` on base `d1`.
        p.produce_git(
            "test-v2",
            {
                "docs/oracle-v1.md": V1_ORACLE_MD,
                "docs/oracle-v2.md": V2_ORACLE_MD,
                "tests/test_v2.py": R2_TEST_SUITE,
            },
            workspace_prepare={"branch": "coco/test-v2", "base_commit": d1},
        )
        out_v2 = p.outputs("test-v2")[0]
        _, patch_v2, _ = _assert_real_git_commit_receipt(
            p,
            out_v2,
            expected_paths=("docs/oracle-v1.md", "docs/oracle-v2.md", "tests/test_v2.py"),
        )
        p.register_oracle_from_task("test-v2", oracle_id="oracle-v2", target_task_ids=["develop"])

        by_id = _oracle_details_by_id(p)
        o1 = by_id["oracle-v1"]
        o2 = by_id["oracle-v2"]

        assert o1["oracle_document_ref"] == patch_v1
        assert o1.get("oracle_document_path") == "docs/oracle-v1.md", o1
        assert isinstance(o1.get("oracle_preview"), str)
        assert o1["oracle_preview"].startswith("# V1 acceptance oracle"), o1

        assert o2["oracle_document_ref"] == patch_v2
        assert o2.get("oracle_document_path") == "docs/oracle-v2.md", o2
        assert isinstance(o2.get("oracle_preview"), str)
        assert o2["oracle_preview"].startswith("# V2 acceptance oracle"), o2
        assert "# V1 acceptance oracle" not in o2["oracle_preview"], o2
        candidates_v2 = o2.get("oracle_candidate_paths")
        assert isinstance(candidates_v2, list), o2
        assert {"docs/oracle-v1.md", "docs/oracle-v2.md"} <= set(candidates_v2), o2
    finally:
        harness.controller.close()


def test_r33_priority3_versionless_filename_dedup_selects_new_markdown_over_carried_doc(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-first", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m10-r33-p3", tasks=tasks)

        alpha_md = "# Alpha Spec\n\n- Original requirement without version tokens.\n"
        beta_md = "# Beta Notes\n\n- Second round requirement without version tokens.\n"

        # V1: commits `docs/alpha-spec.md` -> registered as `oracle-one` (no shared tokens with filename).
        p.produce_git(
            "test-first",
            {"docs/alpha-spec.md": alpha_md, "tests/test_first.py": R1_TEST_SUITE},
        )
        _assert_real_git_commit_receipt(p, p.outputs("test-first")[0], expected_paths=("docs/alpha-spec.md",))
        p.register_oracle_from_task("test-first", oracle_id="oracle-one", target_task_ids=["develop"])

        # Round 2 plan change: retire `test-first`, patch `develop`, add `test-second`.
        t1 = p.get("test-first")
        dev = p.get("develop")
        p.apply_change(
            change_id="round-2-versionless",
            new_tasks=[
                {
                    "task_id": "test-second",
                    "role": "test",
                    "kind": "verification",
                    "goal": "Author second round spec without version tokens",
                    "owned_paths": ["docs", "tests"],
                    "dependencies": [],
                    "deliver_to": "local",
                }
            ],
            edits=[
                {"task_id": "test-first", "expected_task_revision": t1["task_revision"], "retire": True},
                {
                    "task_id": "develop",
                    "expected_task_revision": dev["task_revision"],
                    "patch": {"goal": "Implement second round behavior"},
                },
            ],
        )

        # V2: commits identical `docs/alpha-spec.md` AND new `docs/beta-notes.md` -> `oracle-two`.
        p.produce_git(
            "test-second",
            {
                "docs/alpha-spec.md": alpha_md,
                "docs/beta-notes.md": beta_md,
                "tests/test_second.py": R2_TEST_SUITE,
            },
        )
        _assert_real_git_commit_receipt(
            p, p.outputs("test-second")[0], expected_paths=("docs/alpha-spec.md", "docs/beta-notes.md")
        )
        p.register_oracle_from_task("test-second", oracle_id="oracle-two", target_task_ids=["develop"])

        by_id = _oracle_details_by_id(p)
        o1 = by_id["oracle-one"]
        o2 = by_id["oracle-two"]

        assert o1.get("oracle_document_path") == "docs/alpha-spec.md", o1
        assert o1["oracle_preview"].startswith("# Alpha Spec"), o1

        assert o2.get("oracle_document_path") == "docs/beta-notes.md", o2
        assert o2["oracle_preview"].startswith("# Beta Notes"), o2
        assert "# Alpha Spec" not in o2["oracle_preview"], o2
        assert {"docs/alpha-spec.md", "docs/beta-notes.md"} <= set(o2.get("oracle_candidate_paths") or ()), o2
    finally:
        harness.controller.close()


def test_r33_priority4_oracle_named_doc_beats_generic_readme_in_single_commit(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-suite", owned_paths=["README.md", "docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m10-r33-p4", tasks=tasks)

        p.produce_git(
            "test-suite",
            {
                "README.md": "# Project Readme\n\nGeneral setup documentation.\n",
                "docs/oracle.md": "# Acceptance Oracle\n\n- Enforce strict port validation.\n",
                "tests/test_suite.py": R1_TEST_SUITE,
            },
        )
        _assert_real_git_commit_receipt(
            p, p.outputs("test-suite")[0], expected_paths=("README.md", "docs/oracle.md")
        )
        # Neither `oracle_id` nor `task_id` contains the word "oracle", isolating Priority 4.
        p.register_oracle_from_task("test-suite", oracle_id="spec-main", target_task_ids=["develop"])

        o = _oracle_details_by_id(p)["spec-main"]
        assert o.get("oracle_document_path") == "docs/oracle.md", o
        assert o["oracle_preview"].startswith("# Acceptance Oracle"), o
        assert "# Project Readme" not in o["oracle_preview"], o
        assert {"README.md", "docs/oracle.md"} <= set(o.get("oracle_candidate_paths") or ()), o
    finally:
        harness.controller.close()


def test_r33_explicit_document_path_contract_override_and_draft_review_preservation(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v2", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m10-r33-explicit", tasks=tasks)

        # 1) Public contracts for `oracle.register` and `oracle.draft` expose optional string `document_path`.
        for cmd_name in ("oracle.register", "oracle.draft"):
            contract = p.call("command.contract", {"scope_id": "authority", "command": cmd_name})
            assert "document_path" in contract["optional_fields"], (cmd_name, contract)
            assert "document_path" not in contract["required_fields"], (cmd_name, contract)
            assert contract["fields"]["document_path"]["type"] == "string", (cmd_name, contract["fields"])

        custom_md = "# Custom Pinned Notes\n\n- Explicitly selected over docs/oracle-v2.md.\n"
        p.produce_git(
            "test-v2",
            {
                "docs/oracle-v2.md": V2_ORACLE_MD,
                "docs/custom-notes.md": custom_md,
                "tests/test_v2.py": R2_TEST_SUITE,
            },
        )
        out = p.outputs("test-v2")[0]
        _assert_real_git_commit_receipt(
            p, out, expected_paths=("docs/oracle-v2.md", "docs/custom-notes.md")
        )
        author = p.get("test-v2")
        review_ref = p.object("Leader reviewed custom pinned notes.")

        # 2) Explicit `document_path` on `oracle.register` pins `docs/custom-notes.md` even with `docs/oracle-v2.md`.
        reg_oracle = p.write(
            "oracle.register",
            task_id="test-v2",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=out["ref"],
            review_ref=review_ref,
            oracle_id="oracle-v2",
            target_task_ids=["develop"],
            document_path="docs/custom-notes.md",
        )
        assert reg_oracle["state"] == "frozen"
        assert reg_oracle.get("oracle_document_path") == "docs/custom-notes.md", reg_oracle

        by_id = _oracle_details_by_id(p)
        o_reg = by_id["oracle-v2"]
        assert o_reg.get("oracle_document_path") == "docs/custom-notes.md", o_reg
        assert o_reg["oracle_preview"].startswith("# Custom Pinned Notes"), o_reg
        assert "# V2 acceptance oracle" not in o_reg["oracle_preview"], o_reg
        assert {"docs/oracle-v2.md", "docs/custom-notes.md"} <= set(o_reg.get("oracle_candidate_paths") or ()), o_reg

        # 3) `oracle.draft` with `document_path` -> `oracle.review` preserves `oracle_document_path` & preview.
        draft = p.write(
            "oracle.draft",
            task_id="test-v2",
            expected_revision=author["task_revision"],
            author_attempt_id=author["current_attempt_id"],
            content_ref=out["ref"],
            oracle_id="oracle-draft-v2",
            target_task_ids=["develop"],
            document_path="docs/custom-notes.md",
        )
        assert draft["state"] == "draft"
        assert draft.get("oracle_document_path") == "docs/custom-notes.md", draft

        draft_detail = _oracle_details_by_id(p)["oracle-draft-v2"]
        assert draft_detail.get("oracle_document_path") == "docs/custom-notes.md", draft_detail
        assert draft_detail["oracle_preview"].startswith("# Custom Pinned Notes"), draft_detail

        reviewed = p.write(
            "oracle.review",
            oracle_id="oracle-draft-v2",
            expected_revision=draft["revision"],
            review_ref=review_ref,
            outcome="accepted",
        )
        assert reviewed["state"] == "frozen"
        assert reviewed.get("oracle_document_path") == "docs/custom-notes.md", reviewed

        reviewed_detail = _oracle_details_by_id(p)["oracle-draft-v2"]
        assert reviewed_detail.get("oracle_document_path") == "docs/custom-notes.md", reviewed_detail
        assert reviewed_detail["oracle_preview"].startswith("# Custom Pinned Notes"), reviewed_detail
        assert "# V2 acceptance oracle" not in reviewed_detail["oracle_preview"], reviewed_detail
    finally:
        harness.controller.close()


@pytest.mark.parametrize("command", ["oracle.register", "oracle.draft"])
@pytest.mark.parametrize(
    "bad_document_path",
    ["docs/nope.md", "../escape.md", 123],
    ids=["missing", "traversal", "non-string"],
)
def test_r33_invalid_document_path_rejected_with_input_invalid_and_exact_field_path(
    tmp_path, command, bad_document_path
):
    harness = ControllerFixture(tmp_path)
    try:
        tasks = [
            task("test-v1", owned_paths=["docs", "tests"])
            | {"role": "test", "kind": "verification", "deliver_to": "local"},
            task("develop", owned_paths=["src"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ]
        p = M9Delivery(harness, tmp_path / "repo", scope="m10-r33-bad", tasks=tasks)
        p.produce_git(
            "test-v1",
            {"docs/oracle-v1.md": V1_ORACLE_MD, "tests/test_v1.py": R1_TEST_SUITE},
        )
        out = p.outputs("test-v1")[0]
        _assert_real_git_commit_receipt(p, out, expected_paths=("docs/oracle-v1.md",))
        author = p.get("test-v1")

        payload = {
            "scope_id": p.scope,
            "request_id": f"bad-docpath-{command}",
            "task_id": "test-v1",
            "expected_revision": author["task_revision"],
            "author_attempt_id": author["current_attempt_id"],
            "content_ref": out["ref"],
            "oracle_id": "oracle-bad",
            "target_task_ids": ["develop"],
            "document_path": bad_document_path,
        }
        if command == "oracle.register":
            payload["review_ref"] = p.object("Leader review note.")

        with pytest.raises(DeliveryError) as exc_info:
            p.call(command, payload)
        err = exc_info.value
        assert err.code == "INPUT_INVALID", err.as_dict()
        assert err.details.get("field_path") == "/document_path", err.as_dict()
        assert "/document_path" not in (err.details.get("unknown_fields") or []), (
            "document_path must be a recognized optional field rejected by type/path validation, "
            f"not an unknown field: {err.as_dict()!r}"
        )
        if not isinstance(bad_document_path, str):
            type_errors = err.details.get("type_errors") or []
            assert any(item.get("field_path") == "/document_path" for item in type_errors), err.as_dict()
        assert p.read("project.brief")["oracles"] == []
    finally:
        harness.controller.close()


def test_r33_console_app_js_renders_oracle_document_path_as_plain_text_under_strict_csp():
    _assert_static_console_strict_csp()
    app_js = (CONSOLE_STATIC / "app.js").read_text(encoding="utf-8")
    assert not re.search(r"createElement\s*\(\s*['\"](?:img|script)['\"]", app_js, re.IGNORECASE)

    malicious_path = "docs/<img src=x onerror=alert(1)>.md"
    brief = {
        "project_summary": {
            "project_id": "m10-ui",
            "name": "M10 UI Oracle Path Fixture",
            "state": "EXECUTING",
            "control_status": "RUNNING",
            "target_branch": "main",
            "baseline_ref": "base-ref-1",
            "run_id": "run-1",
            "local_delivery_complete": False,
        },
        "oracles": [
            {"oracle_id": "oracle-v2", "state": "frozen", "oracle_content_ref": "receipt-v2"},
            {"oracle_id": "oracle-xss", "state": "frozen", "oracle_content_ref": "receipt-xss"},
        ],
        "task_counts": {"OUTPUT_READY": 1},
        "tasks": [
            {"task_id": "test-v2", "role": "test", "kind": "verification", "state": "OUTPUT_READY", "deliver_to": "local"},
        ],
        "verified_evidence": {"tasks": [], "local_verifications": []},
        "evidence_gaps": [],
        "pending_decisions": [],
        "next_actions": [],
        "resource_summary": {"quota_source": "unknown", "loaded": True, "active_attempts": 0, "queued_attempts": 0, "groups": {}},
        "candidate_evaluations": [],
        "cross_review_summary": None,
        "local_delivery_summary": None,
        "details": {
            "oracles": [
                {
                    "oracle_id": "oracle-v2",
                    "state": "frozen",
                    "oracle_content_ref": "receipt-v2",
                    "oracle_document_ref": "patch-v2",
                    "oracle_document_path": "docs/oracle-v2.md",
                    "oracle_candidate_paths": ["docs/oracle-v1.md", "docs/oracle-v2.md"],
                    "oracle_preview": "# V2 acceptance oracle\n\n- Validate privileged ports.",
                },
                {
                    "oracle_id": "oracle-xss",
                    "state": "frozen",
                    "oracle_content_ref": "receipt-xss",
                    "oracle_document_ref": "patch-xss",
                    "oracle_document_path": malicious_path,
                    "oracle_preview": "# XSS Check\n\n<img src=x onerror=alert(2)>",
                },
            ],
            "local_verifications": [],
        },
        "markdown": "# M10 UI Oracle Path Fixture",
    }

    rendered = _run_delivery_app_js_in_node(brief, project_id="m10-ui")
    assert rendered["dl_body"]["hidden"] is False
    assert rendered["or_list"]["exists"] is True

    oracle_text = rendered["or_list"]["text"]
    assert "docs/oracle-v2.md" in oracle_text, oracle_text
    assert malicious_path in oracle_text, (
        f"Malicious oracle_document_path must be rendered literally as plain text without HTML parsing: {oracle_text!r}"
    )
    assert "# V2 acceptance oracle" in oracle_text, oracle_text


def test_r33_skills_skill_md_uses_local_group_and_codex_exec_harness_consistently():
    skill_md = (REPO_ROOT / "skills" / "SKILL.md").read_text(encoding="utf-8")

    heredoc = re.search(
        r'cat\s*>\s*"\$COCO_HOME/resources\.json"\s*<<\'EOF\'\s*(\{.*?\})\s*EOF',
        skill_md,
        re.DOTALL,
    )
    assert heredoc is not None, "Expected resources.json heredoc example in skills/SKILL.md"
    cfg = json.loads(heredoc.group(1))
    groups = cfg.get("groups") or {}
    assert "local" in groups, f"skills/SKILL.md resources.json must use 'local' group: {groups!r}"
    assert "default" not in groups, f"skills/SKILL.md resources.json must not use legacy 'default' group: {groups!r}"
    pool = groups["local"].get("pool") or {}
    assert pool, f"Expected non-empty role pool in local group: {groups['local']!r}"
    for role, entries in pool.items():
        assert isinstance(entries, list) and entries, (role, entries)
        for entry in entries:
            assert entry.get("harness") == "codex_exec", (
                f"Expected 'codex_exec' harness for role {role!r} in skills/SKILL.md: {entry!r}"
            )

    config_group_matches = re.findall(r'"config_groups"\s*:\s*(\[[^\]]+\])', skill_md)
    assert len(config_group_matches) >= 3, "Expected >= 3 task.dispatch config_groups examples in skills/SKILL.md"
    for raw_groups in config_group_matches:
        parsed_groups = json.loads(raw_groups)
        assert parsed_groups == ["local"], (
            f"All task.dispatch examples in skills/SKILL.md must use ['local'], got {parsed_groups!r}"
        )
    assert not re.search(r'"harness"\s*:\s*"codex"', skill_md), (
        "skills/SKILL.md must use 'codex_exec' consistently rather than bare 'codex'"
    )


def test_r33_skills_common_md_documents_mcp_initialize_and_tool_call_auth_required():
    common_md = (REPO_ROOT / "skills" / "common.md").read_text(encoding="utf-8")

    mcp_match = re.search(r"##\s*本地\s*MCP.*?(?=\n##\s|\Z)", common_md, re.DOTALL)
    assert mcp_match is not None, "Expected local MCP section in skills/common.md"
    mcp_section = mcp_match.group(0)
    assert "COCO_TOKEN" in mcp_section, mcp_section
    assert "AUTH_REQUIRED" in mcp_section, mcp_section
    assert re.search(r"\binitialize\b", mcp_section, re.IGNORECASE), (
        f"skills/common.md must clarify MCP stdio `initialize` handshake behavior when COCO_TOKEN is omitted:\n{mcp_section}"
    )
    assert re.search(r"工具调用|tools/call|tool\s*call", mcp_section, re.IGNORECASE), (
        f"skills/common.md must state missing COCO_TOKEN rejects with AUTH_REQUIRED on MCP tool calls:\n{mcp_section}"
    )


def test_r33_hardening_deleted_file_trailing_slash_empty_receipt_and_readme_demotion(tmp_path):
    from controller.intent import _extract_patch_sections

    # 1) Deleted files (/dev/null) must not appear as valid patch sections even when include_empty=True.
    del_patch = (
        "diff --git a/docs/deleted.md b/docs/deleted.md\n"
        "deleted file mode 100644\n"
        "index 1111111..0000000\n"
        "--- a/docs/deleted.md\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-# Old deleted doc\n"
        "-gone\n"
        "diff --git a/docs/spec.md b/docs/spec.md\n"
        "new file mode 100644\n"
        "index 0000000..2222222\n"
        "--- /dev/null\n"
        "+++ b/docs/spec.md\n"
        "@@ -0,0 +1,2 @@\n"
        "+# Real Spec\n"
        "+Active rules.\n"
    )
    sections = _extract_patch_sections(del_patch, include_empty=True)
    assert [p for p, _ in sections] == ["docs/spec.md"], sections

    # 2) README.md demotion (neither path contains 'oracle'): docs/spec.md must beat README.md.
    harness = ControllerFixture(tmp_path)
    try:
        p = M9Delivery(
            harness,
            tmp_path / "repo-hardening",
            scope="m10-h",
            tasks=[
                task("test-v1", owned_paths=["README.md", "docs", "tests"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("develop", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        p.produce_git(
            "test-v1",
            {
                "README.md": "# Generic Readme\nInstall instructions.\n",
                "docs/spec.md": "# Feature Spec\nExact acceptance contract.\n",
            },
        )
        receipt_ref = p.outputs("test-v1")[0]["ref"]
        t1 = p.get("test-v1")

        # Reject trailing slash, whitespace, and absent path on document_path.
        for bad_path in ("docs/spec.md/", " docs/spec.md ", "docs/deleted.md"):
            with pytest.raises(DeliveryError) as bad_exc:
                p.write(
                    "oracle.register",
                    task_id="test-v1",
                    expected_revision=t1["task_revision"],
                    author_attempt_id=t1["current_attempt_id"],
                    content_ref=receipt_ref,
                    review_ref=p.object("rev"),
                    oracle_id="oracle-bad-path",
                    target_task_ids=["develop"],
                    document_path=bad_path,
                )
            assert bad_exc.value.code == "INPUT_INVALID"
            assert bad_exc.value.details.get("field_path") == "/document_path"

        # Register without document_path: docs/spec.md beats README.md even without 'oracle' keyword.
        p.write(
            "oracle.register",
            task_id="test-v1",
            expected_revision=t1["task_revision"],
            author_attempt_id=t1["current_attempt_id"],
            content_ref=receipt_ref,
            review_ref=p.object("rev"),
            oracle_id="spec-main",
            target_task_ids=["develop"],
        )
        brief = p.read("project.brief", include_details=True)
        entry = brief["details"]["oracles"][0]
        assert entry["oracle_document_path"] == "docs/spec.md", entry
        assert entry["oracle_preview"].startswith("# Feature Spec"), entry
    finally:
        harness.controller.close()


def test_r33_hardening_pinned_earlier_oracle_does_not_poison_unselected_candidate(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = M9Delivery(
            harness,
            tmp_path / "repo-pin",
            scope="m10-pin",
            tasks=[
                task("test-a", owned_paths=["docs_a", "tests_a"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("test-b", owned_paths=["docs_b", "tests_b"])
                | {"role": "test", "kind": "verification", "deliver_to": "local"},
                task("develop", owned_paths=["src"])
                | {"role": "develop", "kind": "change", "deliver_to": "local"},
            ],
        )
        doc_a = "# Doc A\nFirst contract.\n"
        doc_b = "# Doc B\nSecond contract.\n"
        p.produce_git("test-a", {"docs_a/a.md": doc_a, "docs_a/b.md": doc_b})
        ref1 = p.outputs("test-a")[0]["ref"]
        ta = p.get("test-a")
        p.write(
            "oracle.register",
            task_id="test-a",
            expected_revision=ta["task_revision"],
            author_attempt_id=ta["current_attempt_id"],
            content_ref=ref1,
            review_ref=p.object("rev-a"),
            oracle_id="oracle-first",
            target_task_ids=["develop"],
            document_path="docs_a/a.md",
        )
        p.produce_git("test-b", {"docs_b/a.md": doc_a, "docs_b/b.md": doc_b})
        ref2 = p.outputs("test-b")[0]["ref"]
        tb = p.get("test-b")
        p.write(
            "oracle.register",
            task_id="test-b",
            expected_revision=tb["task_revision"],
            author_attempt_id=tb["current_attempt_id"],
            content_ref=ref2,
            review_ref=p.object("rev-b"),
            oracle_id="oracle-second",
            target_task_ids=["develop"],
        )
        brief = p.read("project.brief", include_details=True)
        by_id = {row["oracle_id"]: row for row in brief["details"]["oracles"]}
        assert by_id["oracle-first"]["oracle_document_path"] == "docs_a/a.md"
        assert by_id["oracle-second"]["oracle_document_path"] == "docs_b/b.md", by_id
        assert by_id["oracle-second"]["oracle_preview"].startswith("# Doc B"), by_id

        # Non-git_commit raw Markdown prior oracle must also populate prior_md_hashes,
        # and non-Markdown multi-patch preview must match its returned document_ref.
        from controller.intent import _resolve_oracle_document

        raw_doc = "# Legacy Z Spec\nRaw object body.\n"
        raw_ref = p.object(raw_doc)
        prior_hashes = set()
        _resolve_oracle_document(
            p.h.controller.store,
            p.scope,
            {"oracle_id": "raw-v1", "oracle_content_ref": raw_ref, "oracle_document_path": "docs/z-spec.md"},
            prior_md_hashes=prior_hashes,
        )
        p_patch = (
            "diff --git a/docs/a-spec.md b/docs/a-spec.md\nnew file mode 100644\n--- /dev/null\n+++ b/docs/a-spec.md\n"
            "@@ -0,0 +1,2 @@\n+# New A Spec\n+Fresh body.\n"
            "diff --git a/docs/z-spec.md b/docs/z-spec.md\nnew file mode 100644\n--- /dev/null\n+++ b/docs/z-spec.md\n"
            "@@ -0,0 +1,2 @@\n+# Legacy Z Spec\n+Raw object body.\n"
        )
        p_ref = p.object(p_patch)
        receipt = p.object(json.dumps({"schema_version": 1, "kind": "git_commit", "objects": [{"kind": "patch", "ref": p_ref}]}))
        _, prev_new, sel_path, _ = _resolve_oracle_document(
            p.h.controller.store,
            p.scope,
            {"oracle_id": "raw-v2", "oracle_content_ref": receipt},
            prior_md_hashes=prior_hashes,
        )
        assert sel_path == "docs/a-spec.md" and prev_new.startswith("# New A Spec"), (sel_path, prev_new)

        patch_1_ref = p.object(
            "diff --git a/src/one.py b/src/one.py\nnew file mode 100644\n--- /dev/null\n+++ b/src/one.py\n@@ -0,0 +1 @@\n+ONE = 1\n"
        )
        patch_2_ref = p.object(
            "diff --git a/src/two.py b/src/two.py\nnew file mode 100644\n--- /dev/null\n+++ b/src/two.py\n@@ -0,0 +1 @@\n+TWO = 2\n"
        )
        multi_receipt = p.object(json.dumps({
            "schema_version": 1,
            "kind": "git_commit",
            "objects": [{"kind": "patch", "ref": patch_1_ref}, {"kind": "patch", "ref": patch_2_ref}],
        }))
        doc_ref_non_md, prev_non_md, _, _ = _resolve_oracle_document(
            p.h.controller.store,
            p.scope,
            {"oracle_id": "code-only", "oracle_content_ref": multi_receipt},
        )
        assert doc_ref_non_md == patch_1_ref
        assert "ONE = 1" in prev_non_md and "TWO = 2" not in prev_non_md, prev_non_md
    finally:
        harness.controller.close()


def test_r32_hardening_brief_request_ids_bind_run_id_and_r_revision_prefix(tmp_path):
    harness = ControllerFixture(tmp_path)
    try:
        p = M9Delivery(harness, tmp_path / "repo-stage", scope="m10-st", tasks=[], start_run=False)
        b1 = p.read("project.brief")
        _, _, plan_payload = _find_action(b1, "COMMIT_PLAN")
        assert "initial" in plan_payload["request_id"] and "r0" in plan_payload["request_id"], plan_payload
        proj = p.h.controller.store.get(p.scope, "project", p.scope)
        p.h.controller.store.put(p.scope, "project", p.scope, {**proj, "run_id": "stage-2"}, proj["revision"])
        b2 = p.read("project.brief")
        _, _, plan_payload_2 = _find_action(b2, "COMMIT_PLAN")
        assert "stage-2" in plan_payload_2["request_id"], plan_payload_2
        assert plan_payload_2["request_id"] != plan_payload["request_id"]
    finally:
        harness.controller.close()
