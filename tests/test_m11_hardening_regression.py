"""Targeted regression tests for M11 (Beta 8) cross-review hardening fixes."""

import json
import os
import subprocess
import sys

import pytest

from adapters.cli_harnesses import resolve_cli_invocation
from controller.context import _retry_context
from controller.errors import DeliveryError
from controller.local_verification import _cases, _extract_node_cases, _select_node, _unescape_js_literal
from controller.ui_probe import _inline_local_assets, run_probe
from test_controller_contract import ControllerFixture, task
from test_m11_r34_r38_low_friction_qa_loop_contract import _NodeDelivery


def _node_available() -> bool:
    try:
        proc = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=5)
        if proc.returncode != 0:
            return False
        major = int(proc.stdout.strip().lstrip("v").split(".")[0])
        return major >= 22
    except Exception:
        return False


def test_track_b_cli_harnesses_rejects_null_nested_flag_and_strips_binary():
    with pytest.raises(DeliveryError) as exc_info:
        resolve_cli_invocation(
            {"mode": "cli", "adapter": "codex_exec", "allow_nested_subagents": None},
            requested_model="gpt-6.2-sol",
            requested_effort="high",
        )
    assert exc_info.value.code == "LAUNCH_PLAN_INVALID"

    resolved = resolve_cli_invocation(
        {"mode": "cli", "adapter": "codex_exec", "binary": "  codex  "},
        requested_model="gpt-6.2-sol",
        requested_effort="high",
    )
    idx = resolved["argv"].index("--binary")
    assert resolved["argv"][idx + 1] == "codex"


def test_track_b_ui_probe_inline_assets_preserves_media_and_defer(tmp_path):
    (tmp_path / "print.css").write_text("body { color: rgb(1, 2, 3); }\n", encoding="utf-8")
    (tmp_path / "app.js").write_text(
        "window.__log = window.__log || [];\n"
        "window.__log.push('defer:' + document.readyState + ':' + document.getElementById('slot').textContent);\n",
        encoding="utf-8",
    )
    raw_html = (
        "<!doctype html><html><head>"
        '<link rel="stylesheet" media="screen and (min-width: 100px)" href="print.css">'
        '<script defer src="app.js"></script>'
        "</head><body>"
        '<div id="slot">initial</div>'
        "<script>window.__log = window.__log || []; window.__log.push('body:' + document.readyState); document.getElementById('slot').textContent = 'updated';</script>"
        "</body>"
        "<script>window.__log.push('post-body:' + document.readyState);</script>"
        "</html>"
    )
    inlined = _inline_local_assets(raw_html, tmp_path)
    assert '<style media="screen and (min-width: 100px)">' in inlined
    assert ' defer src="data:text/javascript;charset=utf-8;base64,' in inlined

    if sys.platform == "darwin":
        html_file = tmp_path / "index.html"
        html_file.write_text(raw_html, encoding="utf-8")
        code, payload = run_probe([
            "--html", str(html_file),
            "--inline-assets",
            "--viewport", "800x600",
            "--eval-js", "window.__log",
        ])
        assert code == 0 and payload["ok"] is True
        assert payload["eval_result"] == [
            "body:loading",
            "post-body:loading",
            "defer:interactive:updated",
        ]
        assert payload["page_errors"] == []


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS WebKit probe test")
def test_track_b_ui_probe_untrusted_cache_symlink_falls_back_safely_and_metrics_fail_closed(tmp_path, monkeypatch):
    fake_tmp = tmp_path / "hostile-tmp"
    fake_tmp.mkdir()
    decoy = tmp_path / "decoy-dir"
    decoy.mkdir()
    uid = os.geteuid()
    os.symlink(decoy, fake_tmp / f"coco-ui-probe-cache-{uid}")
    monkeypatch.setenv("TMPDIR", str(fake_tmp))
    monkeypatch.setattr("tempfile.tempdir", None)

    page = tmp_path / "ok.html"
    page.write_text("<!doctype html><html><body><h1>Safe Fallback</h1></body></html>", encoding="utf-8")
    code, payload = run_probe(["--html", str(page), "--viewport", "640x480"])
    assert code == 0 and payload["ok"] is True
    assert payload["dom_metrics"]["root_text_len"] >= len("Safe Fallback")
    # Decoy directory must remain untouched (symlinked cache dir was never trusted).
    assert list(decoy.iterdir()) == []

    broken = tmp_path / "broken.html"
    broken.write_text(
        "<!doctype html><html><body><script>JSON.stringify = function() { throw new Error('boom'); };</script></body></html>",
        encoding="utf-8",
    )
    with pytest.raises(Exception) as exc_info:
        run_probe(["--html", str(broken), "--viewport", "640x480"])
    assert getattr(exc_info.value, "code", None) == "CAPTURE_FAILED"


def test_track_a_project_wait_non_daemon_include_brief_authority_and_empty_event_types(tmp_path):
    h = ControllerFixture(tmp_path)
    delivery = _NodeDelivery(h, tmp_path / "repo")
    res = delivery.read(
        "project.wait",
        after_cursor=0,
        wait_for="task_terminal",
        event_types=[],
        include_brief=True,
    )
    assert "brief" in res and isinstance(res["brief"]["project_summary"]["latest_cursor"], int)
    assert res["idle"] is True

    with pytest.raises(DeliveryError) as exc_info:
        h.controller.execute(
            "project.wait",
            {"scope_id": "authority", "after_cursor": 0, "include_brief": True},
            h.operator,
        )
    assert exc_info.value.code == "INPUT_INVALID"


def test_track_a_oracle_bind_and_brief_hardening(tmp_path):
    h = ControllerFixture(tmp_path)
    delivery = _NodeDelivery(h, tmp_path / "repo")
    delivery.produce_git(
        "test-node",
        {"tests/smoke.test.mjs": "import test from 'node:test';\ntest('ok', () => {});\n"},
    )
    oracle = delivery.register_oracle("orc-1")

    # Reject unknown keys inside intent_decisions.
    t_test = delivery.get("test-node")
    content_ref = delivery.outputs("test-node")[0]["ref"]
    review_ref = delivery.object("ok")
    with pytest.raises(DeliveryError) as bad_keys:
        delivery.write(
            "oracle.register",
            task_id="test-node",
            expected_revision=t_test["task_revision"],
            author_attempt_id=t_test["current_attempt_id"],
            oracle_id="orc-bad",
            content_ref=content_ref,
            review_ref=review_ref,
            intent_decisions=[{"topic": "X", "decision": "Y", "source": "user_explicit", "extra": 1}],
        )
    assert bad_keys.value.code == "INPUT_INVALID"

    # Add a new unpinned hotfix task under same specs while test-node is STILL OUTPUT_READY:
    # brief must emit BIND_EXISTING_ORACLE (not duplicate REGISTER_ORACLE).
    status = delivery.read("project.status")["project"]
    proposal = delivery.write(
        "change.propose",
        change_id="chg-1",
        expected_plan_revision=status["plan_revision"],
        expected_baseline_revision=status["baseline_revision"],
        raw_message="Add hotfix develop task",
        actor_id="owner",
        new_tasks=[
            task("dev-hotfix", owned_paths=["lib"])
            | {"role": "develop", "kind": "change", "deliver_to": "local"},
        ],
    )
    decision = delivery.write(
        "decision.submit",
        decision_id="dec-chg-1",
        expected_revision=status["baseline_revision"],
        kind="change_plan",
        raw_message="Approve hotfix",
        actor_id="owner",
        change_id="chg-1",
        proposal_digest=proposal["proposal_digest"],
        task_ids=["dev-hotfix"],
    )
    delivery.write(
        "change.apply",
        change_id="chg-1",
        expected_revision=proposal["revision"],
        decision_ref=decision["decision_id"],
    )

    brief = delivery.read("project.brief")
    action_codes = [a["code"] for a in brief["next_actions"]]
    assert "BIND_EXISTING_ORACLE" in action_codes, brief["next_actions"]
    assert "REGISTER_ORACLE" not in action_codes, brief["next_actions"]

    # Reject whitespace-padded task_id in oracle.bind.
    with pytest.raises(DeliveryError) as ws_err:
        delivery.write(
            "oracle.bind",
            oracle_id="orc-1",
            expected_revision=oracle["revision"],
            target_task_ids=[" dev-hotfix "],
        )
    assert ws_err.value.code == "INPUT_INVALID"

    # Complete dev-node to OUTPUT_READY -> binding Oracle to OUTPUT_READY task fails STATE_CONFLICT.
    delivery.produce_git("dev-node", {"src/math.mjs": "export const add = (a, b) => a + b;\n"})
    with pytest.raises(DeliveryError) as active_err:
        delivery.write(
            "oracle.bind",
            oracle_id="orc-1",
            expected_revision=oracle["revision"],
            target_task_ids=["dev-node"],
        )
    assert active_err.value.code == "STATE_CONFLICT"


@pytest.mark.skipif(not _node_available(), reason="Requires Node.js 22+")
def test_track_a_node_subtests_escapes_and_idempotent_runner_hardening(tmp_path):
    h = ControllerFixture(tmp_path)
    delivery = _NodeDelivery(h, tmp_path / "repo")
    test_source = (
        "import { test, describe, it } from 'node:test';\n"
        "import assert from 'node:assert/strict';\n"
        "import { add } from '../src/math.mjs';\n"
        "const rx1 = /don't/;\n"
        "const rx2 = /`/;\n"
        "test('parent subtest suite', async (t) => {\n"
        "  await t.test('adds numbers', () => { assert.equal(add(2, 3), 5); });\n"
        "  await t.test('regex check', () => { assert.ok(rx1.test(\"don't\") && rx2.test('`')); });\n"
        "});\n"
        "test(`template $5 case`, () => { assert.equal(add(1, 4), 5); });\n"
        "test('escaped \\'quote\\' \\u0041', () => { assert.equal(add(0, 1), 1); });\n"
        "describe('group', () => { it('leaf', () => { assert.ok(true); }); });\n"
    )
    delivery.produce_git("test-node", {"tests/math.test.mjs": test_source})
    delivery.register_oracle("orc-node")
    delivery.produce_git("dev-node", {"src/math.mjs": "export const add = (a, b) => a + b;\n"})

    rec = delivery.write("verification.local", test_task_id="test-node", develop_task_id="dev-node")
    assert rec["status"] == "PASSED", rec
    assert rec["test_runner"] == "node_test"
    assert "parent subtest suite" in rec["required_cases"]
    assert "template $5 case" in rec["required_cases"]
    assert "escaped 'quote' A" in rec["required_cases"]
    assert rec["missing_required_cases"] == []

    # Re-calling with explicit test_runner="node_test" hits the SAME verification_id idempotently after DONE.
    rec2 = delivery.write(
        "verification.local",
        test_task_id="test-node",
        develop_task_id="dev-node",
        test_runner="node_test",
    )
    assert rec2["verification_id"] == rec["verification_id"]


@pytest.mark.skipif(not _node_available(), reason="Requires Node.js 22+")
def test_track_a_node_skipped_subtest_fails_required_cases_and_populates_retry_context(tmp_path):
    h = ControllerFixture(tmp_path)
    delivery = _NodeDelivery(h, tmp_path / "repo")
    test_source = (
        "import test from 'node:test';\n"
        "test('parent with skipped child', async (t) => {\n"
        "  await t.test('ok child', () => {});\n"
        "  await t.test('skipped child', { skip: true }, () => {});\n"
        "});\n"
    )
    delivery.produce_git("test-node", {"tests/skip.test.mjs": test_source})
    delivery.register_oracle("orc-skip")
    delivery.produce_git("dev-node", {"src/math.mjs": "export const add = (a, b) => a + b;\n"})

    rec = delivery.write(
        "verification.local",
        test_task_id="test-node",
        develop_task_id="dev-node",
        test_runner="node_test",
    )
    assert rec["status"] == "FAILED"
    assert rec["failure_class"] == "VERIFICATION_REQUIRED_CASES_MISSING"
    assert "parent with skipped child" in rec["missing_required_cases"]

    fake_rec = {
        **rec,
        "stdout": "✖ broken case\nTypeError: Cannot read properties of undefined\nℹ tests 1\nℹ skipped 1\nℹ duration_ms 5\n",
        "stderr": "Error [ERR_MODULE_NOT_FOUND]: Cannot find module './missing.mjs'\n",
    }
    h.controller.store.put(delivery.scope, "local_verification", "ver-retry-check", fake_rec, None)
    retry = _retry_context(
        h.controller.store,
        delivery.scope,
        {"task_id": "dev-node", "retry_reason": "fix", "retry_local_verification_id": "ver-retry-check"},
    )
    fv = retry["failed_verification"]
    assert "parent with skipped child" in fv["missing_required_cases"]
    assert "ERR_MODULE_NOT_FOUND" in fv["failure_excerpt"]
    assert "TypeError:" in fv["failure_excerpt"]


def test_track_a_malformed_junit_and_node_prerelease_version(tmp_path):
    bad_xml = tmp_path / "bad.xml"
    bad_xml.write_text("<testsuites><testcase classname='x'/></testsuites>", encoding="utf-8")
    with pytest.raises(ValueError):
        _cases(bad_xml, include_suites=True)

    fake_node = tmp_path / "fake-node"
    fake_node.write_text("#!/bin/sh\necho v22.12.0-rc.1\n", encoding="utf-8")
    fake_node.chmod(0o755)
    exe, ver = _select_node(tmp_path, str(fake_node), os.environ.copy())
    assert exe == str(fake_node) and ver == "v22.12.0-rc.1"

    assert _unescape_js_literal(r"'a\'b\n\u0041\x42\u{1F600}'") == "a'b\nAB😀"
    assert _extract_node_cases("const r = /'/; test(`ok $1`, () => {});") == ["ok $1"]
    # Control-flow paren followed by regex literal containing a quote must not swallow subsequent skipped test.
    ctrl_src = "if (true) /'/.test('x'); test.skip('required', () => {}); test('control', () => {});"
    assert _extract_node_cases(ctrl_src) == ["required", "control"]
    # Division after expression paren must not be mistaken for regex literal.
    div_src = "const v = (10 + 2) / 3 / 2; test('after division', () => {});"
    assert _extract_node_cases(div_src) == ["after division"]
    # Template interpolation with nested braces must not leak or corrupt subsequent tests.
    tmpl_src = "const s = `prefix ${(() => { return 'a'; })()} suffix`; test('after tmpl', () => {});"
    assert _extract_node_cases(tmpl_src) == ["after tmpl"]
    # Object literal division and method-call `.if(...)` division must not swallow skipped tests.
    obj_div = "const v = { valueOf() { return 12; } } / 3; test.skip('required', () => {}); const r = /x/; test('control', () => {});"
    assert _extract_node_cases(obj_div) == ["required", "control"]
    method_if = "const w = obj.if(true) / 3; test.skip('required2', () => {}); const r2 = /x/; test('control2', () => {});"
    assert _extract_node_cases(method_if) == ["required2", "control2"]
    # Labeled statement block vs ternary/object-value expression colons.
    labeled = "label: {} /test('phantom')/.test('x'); test('control3', () => {});"
    assert _extract_node_cases(labeled) == ["control3"]
    ternary_obj = "const y = ok ? 1 : { valueOf() { return 6; } } / 2; test.skip('req3', () => {}); const r3 = /x/; test('ctrl3', () => {});"
    assert _extract_node_cases(ternary_obj) == ["req3", "ctrl3"]
    nested_ternary = "const y = cond ? {a: {b: 1}} : {} / 2; test('required4', () => {}); const r4 = /x/; test('control4', () => {});"
    assert _extract_node_cases(nested_ternary) == ["required4", "control4"]
    opt_chain = "obj?.test('phantom', () => {}); const q = obj?.if(true) / 2; test('control5', () => {}); const r5 = /x/; test('control6', () => {});"
    assert _extract_node_cases(opt_chain) == ["control5", "control6"]
