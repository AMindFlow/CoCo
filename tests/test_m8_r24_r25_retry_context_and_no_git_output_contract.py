"""Independent M8 Track A Oracle: frozen R24.1/R24.2/R25.1/R25.2.

EXPECTED_RED on the pre-M8 implementation. Real Git, local pytest receipts,
Controller storage and daemon/CLI execution; only external paid CLI workers
are scripted. Legacy records are explicitly seeded for migration contracts.
No production behavior is patched. Git commits occur only in disposable
fixture repositories, never in the CoCo checkout.
"""
import json
import os
import re
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from adapters.cli_harnesses import _build_prompt
from controller.context import task_context
from controller.errors import DeliveryError
from controller.storage import Store, canonical
from test_execution_contract import ExecutionProject, checkout
from test_handoff_contract import handoff_job
from test_m2_r4_local_verification_contract import git
from test_m2_r7_harness_adapters_contract import (
    TERMINAL, _executable, _outputs, _run, _stdio,
)
from test_m7_r20_r21_retry_runner_commit_and_change_contract import Delivery, delivery
from test_transport_contract import local_delivery

REASON = 'Fix Sunday 7 normalization'
SECRET = 'sk-live-secret-abcdef123456'
BAD = 'def normalize(day):\n    return day\n'
GOOD = 'def normalize(day):\n    return day % 7\n'
SUITE = '''from textproc import normalize

def test_sunday_7_normalization():
    assert normalize(7) == 0

def test_weekday_unchanged():
    assert normalize(3) == 3
'''
DIAGNOSTIC = 'Blocked by sandbox'


def frozen(p, attempt):
    context = p.read('task.context', task_id=attempt['task_id'], attempt_id=attempt['attempt_id'])
    assert context == json.loads(p.read('object.get', object_ref=attempt['context_ref'])['content'])
    return context


def retry(p, task_id='impl', reason=REASON):
    old = p.get(task_id)
    result = p.write('task.retry', task_id=task_id, expected_revision=old['revision'], reason=reason)
    assert result['state'] == 'READY'
    assert result['task_revision'] == old['task_revision']
    assert result['workspace'] == old['workspace']
    return result


def failed_pair(p, suite=SUITE):
    p.runner('oracle', {'oracle.md': '# Oracle\nSunday 7 normalizes to 0; weekdays remain unchanged.\n'})
    p.freeze()
    p.runner('test', {'tests/test_price.py': suite})
    output, attempt = p.runner('impl', {'textproc/__init__.py': BAD})
    receipt = p.verify_pair()
    assert receipt['status'] == 'FAILED'
    assert receipt['failure_class'] == 'VERIFICATION_TESTS_FAILED'
    assert any('test_sunday_7_normalization' in name for name in receipt['failed_cases'])
    return output, attempt, receipt


def patch_record(p, kind, key, **changes):
    """Seed documented legacy/error records; never substitute an implementation."""
    store = p.h.controller.store
    old = store.get(p.scope, kind, key)
    return store.put(p.scope, kind, key, {**old, **changes}, old['revision'])


def assert_receipt_context(context, receipt, output, prior, head):
    assert 'retry_context' in context, 'R24 requires a frozen retry_context'
    rc = context['retry_context']
    assert rc['retry_reason'] == REASON
    assert rc['prior_attempt_id'] == prior['attempt_id']
    assert output['commit'] in rc['prior_verified_commits']
    assert rc['worktree_head'] == head
    failure = rc['failed_verification']
    for key in ('verification_id', 'evidence_ref', 'status', 'failure_class',
                'test_task_id', 'develop_task_id', 'develop_commit', 'test_commit'):
        assert failure[key] == receipt[key], key
    for category in ('passed', 'failed', 'skipped'):
        assert failure[category + '_count'] == len(receipt[category + '_cases'])
    assert failure['status'] == 'FAILED'
    assert 0 < len(failure['failed_cases']) <= 25
    assert set(failure['failed_cases']) <= set(receipt['failed_cases'])
    assert 'test_sunday_7_normalization' in failure['failure_excerpt']
    assert SECRET not in canonical(context)
    assert len(canonical(context).encode()) <= context['context_budget_bytes']


def test_first_round_context_includes_task_kind_and_omits_retry_context(delivery):
    p = delivery()
    attempt = p.start('test')
    context = frozen(p, attempt)
    assert context['task_brief'].get('kind') == p.get('test')['kind'] == 'verification'
    assert 'retry_context' not in context


def test_retry_context_captures_failed_verification_scrubs_secrets_and_respects_budget(delivery):
    p = delivery()
    secret_line = f'API_KEY="{SECRET}"'
    suite = SUITE.replace(
        '    assert normalize(7)',
        f'    print({secret_line!r})\n'
        '    print("noise" * 30000)\n    assert normalize(7)',
    )
    suite += '\nimport pytest\n@pytest.mark.parametrize("day", range(31))\ndef test_many_failures(day):\n    assert normalize(7) == 0\n'
    suite += '\n@pytest.mark.skip(reason="fixture")\ndef test_skipped():\n    assert False\n'
    output, prior, receipt = failed_pair(p, suite)
    assert SECRET in receipt['stdout'] + receipt['stderr']
    assert len(receipt['stdout']) > 100000
    assert len(receipt['failed_cases']) > 30
    result = retry(p)
    assert p.get('impl') == result
    assert result['retry_from_attempt_id'] == prior['attempt_id']
    assert result['retry_reason'] == REASON
    assert result['retry_local_verification_id'] == receipt['verification_id']
    head = git(Path(result['workspace']), 'rev-parse', 'HEAD')
    new = p.start('impl')
    context = frozen(p, new)
    assert_receipt_context(context, receipt, output, prior, head)

    # Rebuild identical inputs under a smaller policy budget: a fixed excerpt
    # cap alone must not make a previously valid context overflow this budget.
    project = p.read('project.status')['project']
    wide_excerpt = context['retry_context']['failed_verification']['failure_excerpt']
    tight_budget = min(24576, len(canonical(context).encode()) - len(wide_excerpt.encode()) // 2)
    tight_project = {**project, 'policy': {**project['policy'], 'context_budget_bytes': tight_budget}}
    tight = task_context(p.h.controller.store, tight_project, p.get('impl'), new)
    assert_receipt_context(tight, receipt, output, prior, head)
    tight_excerpt = tight['retry_context']['failed_verification']['failure_excerpt']
    assert 0 < len(tight_excerpt.encode()) < len(wide_excerpt.encode())
    assert len(canonical(tight).encode()) <= tight_budget
    # Subsequent mutable state must not rewrite the attempt's frozen object.
    patch_record(p, 'task', 'impl', retry_reason='later mutable disposition')
    assert frozen(p, new) == context


def test_retry_non_verification_clears_stale_verification_id_and_records_prior_error(delivery):
    p = delivery()
    _, _, receipt = failed_pair(p)
    retry(p)
    attempt = p.start('impl')
    p.write('task.submit_result', attempt_id=attempt['attempt_id'],
            expected_revision=p.get('impl')['task_revision'], execution_ended=True,
            exit_code=0, manifest={'invalid': True})
    assert p.get('impl')['state'] == 'BLOCKED'
    failed = p.read('subagent.status', attempt_id=attempt['attempt_id'])
    assert failed['state'] == 'FAILED'
    assert failed['failure_class'] == 'RESULT_INVALID'
    assert failed['terminal_confirmed'] is True
    patch_record(p, 'attempt', attempt['attempt_id'],
                 result_error={'code': 'RESULT_INVALID', 'message': f'bad result API_KEY="{SECRET}"'})
    # Simulate a persisted stale pointer from a previous verification retry.
    patch_record(p, 'task', 'impl', retry_local_verification_id=receipt['verification_id'])
    retry(p)
    assert not p.get('impl').get('retry_local_verification_id')
    context = frozen(p, p.start('impl'))
    assert 'retry_context' in context, 'R24 requires a frozen retry_context'
    rc = context['retry_context']
    assert rc['prior_attempt_id'] == attempt['attempt_id']
    assert rc['prior_failure_class'] == 'RESULT_INVALID'
    assert 'bad result' in canonical(rc['prior_error'])
    assert SECRET not in canonical(context)
    assert not rc.get('failed_verification')


def test_build_prompt_propagates_retry_context():
    rc = {'retry_reason': REASON, 'prior_attempt_id': 'attempt-old',
          'prior_verified_commits': ['a' * 40], 'worktree_head': 'b' * 40,
          'prior_failure_class': 'RESULT_INVALID', 'prior_error': 'invalid earlier result',
          'failed_verification': {'verification_id': 'verification-exact-27',
              'status': 'FAILED', 'failure_class': 'VERIFICATION_TESTS_FAILED',
              'passed_count': 1, 'failed_count': 1, 'skipped_count': 0,
              'failed_cases': ['test_sunday_7_normalization'],
              'failure_excerpt': 'assert normalize(7) == 0'}}
    prompt = _build_prompt({'goal': 'Normalize weekdays', 'owned_paths': ['textproc'],
                            'retry_context': rc}, 'Sunday 7 is Sunday 0')
    assert 'Retry Context' in prompt
    section = prompt.split('Retry Context', 1)[1]
    for text in (REASON, 'attempt-old', 'a' * 40, 'b' * 40, 'RESULT_INVALID',
                 'invalid earlier result', 'verification-exact-27',
                 'test_sunday_7_normalization', 'assert normalize(7) == 0'):
        assert text in section
    for field in ('passed_count', 'failed_count', 'skipped_count'):
        assert field in section
    assert 'Sunday 7 is Sunday 0' in prompt
    assert 'Retry Context' not in _build_prompt({'goal': 'first round'}, None)


def worker(tmp_path, adapter='codex_exec', *, files=None, prompt_gate=None):
    """External worker: fixes only after observing the specified prompt evidence."""
    log = tmp_path / f'{adapter}-prompts.jsonl'
    body = f'''import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args == ['--version']:
    print({'codex-cli 0.174.0' if adapter == 'codex_exec' else 'dsh 0.2.2-rc.5'!r})
    raise SystemExit(0)
if args in (['--help'], ['exec', '--help']):
    print('exec --json --sandbox -C -m --profile headless')
    raise SystemExit(0)
if '-C' in args:
    os.chdir(args[args.index('-C') + 1])
prompt = args[-1]
with Path({str(log)!r}).open('a') as stream:
    stream.write(json.dumps(prompt) + '\\n')
files = {files!r}
'''
    if prompt_gate:
        gate, good, bad = prompt_gate
        body += f'''gate = json.loads(Path({str(gate)!r}).read_text())
seen = all(value in prompt for value in ['Retry Context', gate['reason'], gate['verification_id'], 'test_sunday_7_normalization'])
files = {{'textproc/__init__.py': ({good!r} if seen and gate['fix'] else {bad!r}) + '# round ' + str(gate['round']) + '\\n'}}
'''
    body += '''if files:
    for name, content in files.items():
        dest = Path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
'''
    events = ([{'type': 'thread.started', 'thread_id': 'm8'},
               {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': DIAGNOSTIC}},
               {'type': 'turn.completed'}] if adapter == 'codex_exec' else [
               {'type': 'session', 'sessionId': 'm8'},
               {'type': 'text', 'sessionId': 'm8', 'text': DIAGNOSTIC},
               {'type': 'final', 'sessionId': 'm8', 'reason': {'kind': 'completed'}}])
    body += f'for event in {events!r}:\n    print(json.dumps(event), flush=True)\n'
    binary = _executable(tmp_path, 'codex' if adapter == 'codex_exec' else 'dsh', body)
    return {'mode': 'cli', 'adapter': adapter, 'binary': str(binary),
            'harness_family': 'codex' if adapter == 'codex_exec' else 'dsh'}, log


class DaemonDelivery(Delivery):
    """Reuse the M7 plan/Oracle conventions with actual IPC and CLI children."""
    def __init__(self, daemon, repo):
        self.daemon = daemon
        super().__init__(None, repo)

    def call(self, command, payload):
        return self.daemon.cli(command, **payload)

    def receipts(self):
        store = Store(self.daemon.home)
        try:
            return store.find(self.scope, 'local_verification')
        finally:
            store.close()

    def launch(self, task_id, invocation):
        record = self.get(task_id)
        preparation = {} if record.get('workspace') else {
            'workspace_prepare': {'branch': f'work/{task_id}', 'base_commit': self.base}}
        result = self.write('task.dispatch', task_id=task_id,
            expected_revision=record['task_revision'], config_groups=['g'], invocation=invocation,
            max_attempts_per_candidate=6, max_total_attempts=6, **preparation)
        assert result['dispatch_state'] == 'STARTED', result
        ended = ExecutionProject.wait_for_attempt(self, result['attempt_id'], TERMINAL)
        assert ended['state'] == 'SUCCEEDED', ended
        assert ended['terminal_confirmed'] is True
        return ended


def native_scenario(local_delivery, tmp_path, failures):
    config = json.loads(local_delivery.resources.read_text())
    config['g']['pool']['develop'] = config['g']['pool']['test']
    local_delivery.resources.write_text(json.dumps(config))
    local_delivery.cli('resources.reload', scope_id='authority', request_id='m8-reload')
    local_delivery.cli('resources.observe', scope_id='authority', request_id='m8-obs-fixture',
                       observation={'signal': 'HOST_EXPOSED', 'source': 'm8-fixture', 'harness': 'fixture'})
    p = DaemonDelivery(local_delivery, tmp_path / 'native-repo')
    invocation, _ = worker(tmp_path, files={'oracle.md': '# Oracle\nSunday 7 normalizes to 0.\n'})
    p.launch('oracle', invocation)
    p.freeze()
    invocation, _ = worker(tmp_path, files={'tests/test_price.py': SUITE})
    p.launch('test', invocation)
    gate = tmp_path / 'worker-expectation.json'
    gate.write_text(json.dumps({'reason': 'not a retry', 'verification_id': 'none', 'fix': False, 'round': 0}))
    invocation, log = worker(tmp_path, prompt_gate=(gate, GOOD, BAD))
    # Log only implementation prompts; author/test logs are outside this assertion.
    before = len(log.read_text().splitlines())
    prior = p.launch('impl', invocation)
    workspace = p.get('impl')['workspace']
    revision = p.get('impl')['task_revision']
    plan_revision = p.read('project.status')['project']['plan_revision']
    receipts, contexts = [], []
    for round_number in range(1, failures + 1):
        receipt = p.verify_pair()
        assert receipt['status'] == 'FAILED', receipt
        receipts.append(receipt)
        previous_output = p.outputs('impl')[0]
        head = git(Path(workspace), 'rev-parse', 'HEAD')
        retry(p)
        gate.write_text(json.dumps({'reason': REASON, 'verification_id': receipt['verification_id'],
                                   'fix': round_number == failures, 'round': round_number}))
        current = p.launch('impl', invocation)
        contexts.append((frozen(p, current), receipt, previous_output, prior, head))
        assert p.get('impl')['workspace'] == workspace
        assert p.get('impl')['task_revision'] == revision
        assert current['attempt_id'] != prior['attempt_id']
        prior = current
    passed = p.verify_pair()
    receipts.append(passed)
    # This is deliberately checked before context details: absent prompt => real failing pytest.
    assert passed['status'] == 'PASSED', passed
    assert p.get('impl')['state'] == p.get('test')['state'] == 'DONE'
    assert p.read('project.status')['project']['plan_revision'] == plan_revision
    prompts = [json.loads(line) for line in log.read_text().splitlines()[before:]]
    assert len(prompts) == failures + 1
    assert 'Retry Context' not in prompts[0]
    for prompt, values in zip(prompts[1:], contexts, strict=True):
        context, receipt, output, old, head = values
        assert_receipt_context(context, receipt, output, old, head)
        for value in ('Retry Context', REASON, receipt['verification_id'], 'test_sunday_7_normalization', head):
            assert value in prompt
    rows = {row['verification_id']: row for row in p.receipts()}
    assert len(rows) == failures + 1
    brief_rows = {row['verification_id']: row for row in p.read('project.brief')['verified_evidence']['local_verifications']}
    assert set(rows) == set(brief_rows) == {r['verification_id'] for r in receipts}
    for receipt in receipts:
        assert rows[receipt['verification_id']] == receipt
        assert brief_rows[receipt['verification_id']]['status'] == receipt['status']
        assert brief_rows[receipt['verification_id']]['evidence_ref'] == receipt['evidence_ref']


@pytest.mark.parametrize('failures', [1, 1, 1, 2],
                         ids=['consecutive-1', 'consecutive-2', 'consecutive-3', 'multi-retry'])
def test_three_consecutive_native_retry_cycles_and_multi_retry_via_codex_exec(local_delivery, tmp_path, failures):
    native_scenario(local_delivery, tmp_path, failures=failures)


def assert_zero_git_output(local_delivery, checkout, tmp_path, adapter, kind):
    repo, base = checkout
    p = ExecutionProject(local_delivery, repo, kind=kind)
    prepared = p.prepare(base)
    invocation, _ = worker(tmp_path, adapter)
    ended = _run(p, invocation)
    workspace = Path(prepared['workspace'])
    assert git(workspace, 'rev-parse', 'HEAD') == base
    assert git(workspace, 'status', '--porcelain') == ''
    assert ended['state'] == 'FAILED', ended
    assert ended['failure_class'] == 'RESULT_INVALID'
    assert ended['terminal_confirmed'] is True
    record = p.read('task.get', task_id='work')
    assert record['state'] == 'BLOCKED'
    assert not record.get('verified_git_commits')
    assert not record.get('output_manifest_ref')
    outcomes = list(local_delivery.home.rglob('adapter-outcome.json'))
    assert len(outcomes) == 1
    outcome = json.loads(outcomes[0].read_text())
    assert outcome['failure_class'] == 'RESULT_INVALID'
    assert 'no_git_output' in canonical(outcome)
    # Allow either structured diagnostic_ref or the documented reason/error carrier.
    def refs(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == 'diagnostic_ref':
                    yield item
                else:
                    yield from refs(item)
        elif isinstance(value, list):
            for item in value:
                yield from refs(item)
        elif isinstance(value, str) and 'diagnostic_ref' in value:
            yield from re.findall(r'\b[0-9a-f]{64}\b', value)
    diagnostic_refs = list(refs({'outcome': outcome, 'attempt': ended}))
    assert diagnostic_refs, outcome
    assert any(DIAGNOSTIC in p.read('object.get', object_ref=ref)['content'] for ref in diagnostic_refs)


@pytest.mark.parametrize('kind', ['change', 'verification'])
def test_codex_exec_zero_git_output_on_change_and_verification_fails_closed(local_delivery, checkout, tmp_path, kind):
    assert_zero_git_output(local_delivery, checkout, tmp_path, 'codex_exec', kind)


def test_dsh_headless_zero_git_output_on_change_fails_closed(local_delivery, checkout, tmp_path):
    assert_zero_git_output(local_delivery, checkout, tmp_path, 'dsh_headless', 'change')


@pytest.mark.parametrize('adapter,kind,in_git', [
    ('codex_exec', 'analysis', True), ('dsh_headless', 'analysis', True),
    ('codex_exec', 'document', True), ('dsh_headless', 'document', True),
    ('stdio_file', 'analysis', False),
])
def test_analysis_document_and_stdio_text_outputs_still_succeed(local_delivery, checkout, tmp_path, adapter, kind, in_git):
    repo, base = checkout
    p = ExecutionProject(local_delivery, repo if in_git else local_delivery.workspace, kind=kind)
    if in_git:
        p.prepare(base)
    invocation = (_stdio([sys.executable, '-c', f'print({DIAGNOSTIC!r})']) if adapter == 'stdio_file'
                  else worker(tmp_path, adapter)[0])
    ended = _run(p, invocation)
    assert ended['state'] == 'SUCCEEDED'
    assert ended['terminal_confirmed'] is True
    assert p.read('task.get', task_id='work')['state'] == 'OUTPUT_READY'
    [output] = _outputs(p)
    assert output['kind'] == 'object'
    assert p.read('object.get', object_ref=output['ref'])['content'].strip() == DIAGNOSTIC


def legacy_success(p, kind='change', *, commits=False, confirmed=True):
    p.ready_oracle()
    task_id = 'impl' if kind == 'change' else 'test'
    output, attempt = p.runner(task_id, {
        'textproc/__init__.py' if kind == 'change' else 'tests/test_price.py': GOOD if kind == 'change' else SUITE})
    if not commits:
        patch_record(p, 'task', task_id, verified_git_commits=[])
        patch_record(p, 'attempt', attempt['attempt_id'], verified_git_commits=[])
    if not confirmed:
        patch_record(p, 'attempt', attempt['attempt_id'], terminal_confirmed=False)
    return task_id, attempt


@pytest.mark.parametrize('kind', ['change', 'verification'])
@pytest.mark.parametrize('commits,confirmed,expected_error', [
    (False, False, 'OPERATION_UNKNOWN'), (True, False, 'OPERATION_UNKNOWN'),
    (False, True, None), (True, True, 'STATE_CONFLICT'),
], ids=['unconfirmed-no-git', 'unconfirmed-with-git', 'missing-git-recovery', 'valid-success'])
def test_task_retry_consistent_errors_and_missing_git_output_recovery(delivery, kind, commits, confirmed, expected_error):
    p = delivery()
    task_id, prior = legacy_success(p, kind, commits=commits, confirmed=confirmed)
    old = p.get(task_id)
    attempt = p.read('subagent.status', attempt_id=prior['attempt_id'])
    assert attempt['state'] == 'SUCCEEDED'
    assert attempt['terminal_confirmed'] is confirmed
    assert old['state'] == 'OUTPUT_READY' and old['worktree_base_commit']
    assert bool(old['verified_git_commits']) is commits
    assert p.receipts() == []
    if expected_error:
        with pytest.raises(DeliveryError) as caught:
            retry(p, task_id)
        assert caught.value.code == expected_error
        assert p.get(task_id) == old
    else:
        assert all(old.get(field) for field in ('output_manifest_ref', 'required_object_refs', 'rules_snapshot_ref'))
        result = retry(p, task_id)
        assert result['retry_from_attempt_id'] == prior['attempt_id']
        for field in ('output_manifest_ref', 'required_object_refs', 'rules_snapshot_ref'):
            assert not result.get(field), field


def action_payload(brief, command, *, code=None):
    actions = brief['next_actions']
    matches = []
    for action in actions:
        argv = shlex.split(action['command'])
        if command in argv and (code is None or action['code'] == code):
            matches.append((action, argv))
    assert len(matches) == 1, actions
    action, argv = matches[0]
    assert argv[:3] == ['deliveryctl', command, '--payload'], argv
    assert len(argv) == 4
    payload = json.loads(argv[3])
    assert payload['request_id'] and payload['scope_id']
    assert '<' not in action['command'] and '...' not in action['command']
    return action, payload


def assert_missing_git_brief(delivery):
    p = delivery()
    task_id, _ = legacy_success(p)
    _, payload = action_payload(p.read('project.brief'), 'task.retry', code='RETRY_BLOCKED_TASK')
    assert payload['task_id'] == task_id
    assert payload['expected_revision'] == p.get(task_id)['revision']
    assert payload['reason'].strip()
    result = p.call('task.retry', payload)['result']
    assert result['state'] == 'READY'


def assert_blocked_brief(local_delivery, checkout, tmp_path):
    repo, base = checkout
    p = ExecutionProject(local_delivery, repo, kind='change')
    prepared = p.prepare(base)
    # Reach RESULT_INVALID independently of the missing-Git-output fix: no terminal event.
    binary = _executable(tmp_path, 'invalid-codex', "print('{}')\n")
    invocation = {'mode': 'cli', 'adapter': 'codex_exec', 'binary': str(binary), 'harness_family': 'codex'}
    current = p.read('task.get', task_id='work')
    dispatched = p.write('task.dispatch', task_id='work', expected_revision=current['task_revision'],
                         config_groups=['g'], invocation=invocation,
                         max_attempts_per_candidate=3, max_total_attempts=3)
    ended = p.wait_for_attempt(dispatched['attempt_id'], TERMINAL)
    assert ended['state'] == 'FAILED' and ended['failure_class'] == 'RESULT_INVALID'
    record = p.read('task.get', task_id='work')
    assert record['state'] == 'BLOCKED'
    action, payload = action_payload(p.read('project.brief'), 'task.retry', code='RETRY_BLOCKED_TASK')
    assert payload['task_id'] == 'work'
    assert payload['expected_revision'] == record['revision']
    assert payload['reason'].strip()
    env = {**os.environ, 'COCO_HOME': str(local_delivery.home),
           'PATH': str(Path(sys.executable).parent) + os.pathsep + os.environ['PATH']}
    env.pop('COCO_TOKEN', None)
    result = subprocess.run(shlex.split(action['command']), env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['result']['state'] == 'READY'
    invocation, _ = worker(tmp_path, files={'artifact.txt': 'Recovered real Git output\n'})
    current = p.read('task.get', task_id='work')
    dispatched = p.write('task.dispatch', task_id='work', expected_revision=current['task_revision'],
                         config_groups=['g'], invocation=invocation)
    recovered = p.wait_for_attempt(dispatched['attempt_id'], TERMINAL)
    assert recovered['state'] == 'SUCCEEDED', recovered
    record = p.read('task.get', task_id='work')
    assert record['state'] == 'OUTPUT_READY'
    assert record['workspace'] == prepared['workspace']
    head = git(Path(record['workspace']), 'rev-parse', 'HEAD')
    assert head != base and record['verified_git_commits'] == [head]
    assert git(Path(record['workspace']), 'show', 'HEAD:artifact.txt') == 'Recovered real Git output'


def assert_resource_fallback(delivery):
    failure_class = 'RESOURCE_TRANSIENT'
    p = delivery()
    attempt = p.start('test')
    # Existing resource failure state; the native fixture chain contains two candidates.
    patch_record(p, 'attempt', attempt['attempt_id'], state='FAILED', terminal_confirmed=True,
                 failure_class=failure_class)
    record = patch_record(p, 'task', 'test', state='BLOCKED')
    chain = p.h.controller.store.get(p.scope, 'chain', record['current_chain_id'])
    assert len(chain['options']) >= 2
    _, payload = action_payload(p.read('project.brief'), 'subagent.next_fallback')
    current = p.read('subagent.status', attempt_id=attempt['attempt_id'])
    assert payload['attempt_id'] == attempt['attempt_id']
    assert payload['expected_revision'] == current['revision']
    assert 'project.status' not in json.dumps(payload)


@pytest.mark.parametrize('scenario', ['blocked-result-invalid', 'legacy-missing-git', 'resource-fallback'])
def test_project_brief_emits_executable_retry_blocked_task_and_next_fallback(request, scenario):
    # Request daemon fixtures only for the actual CLI recovery scenario.
    if scenario == 'blocked-result-invalid':
        assert_blocked_brief(request.getfixturevalue('local_delivery'),
                             request.getfixturevalue('checkout'), request.getfixturevalue('tmp_path'))
    elif scenario == 'legacy-missing-git':
        assert_missing_git_brief(request.getfixturevalue('delivery'))
    else:
        assert_resource_fallback(request.getfixturevalue('delivery'))


def test_m8_hardening_redaction_stream_non_utf8_retry_reason_and_chain_reuse(delivery, tmp_path):
    from adapters.cli_harnesses import _run_streamed
    from controller.context import _retry_text

    # P1-3: unterminated Bearer quote (single + multiline), hyphenated x-api-key, secret & private_key redaction.
    from controller.runner import redact_text

    for sample, leaked in (
        ('Authorization: Bearer "unterminated_secret_12345', 'unterminated_secret_12345'),
        ('Authorization: Bearer "synthetic_secret_98765\nnext line', 'synthetic_secret_98765'),
        ("AssertionError: assert {'x-api-key': 'supersecretvalue12345", 'supersecretvalue12345'),
        ("AssertionError: assert {'secret': 'supersecretvalue12345'}", 'supersecretvalue12345'),
        ("AssertionError: assert {'private_key': 'supersecretvalue12345'}", 'supersecretvalue12345'),
    ):
        assert leaked not in redact_text(sample), (sample, redact_text(sample))
        redacted = _retry_text(sample)
        assert leaked not in redacted, (sample, redacted)

    # P1-4: _run_streamed tolerates invalid UTF-8 bytes without SIGPIPE or UnicodeDecodeError.
    proc = _run_streamed(
        [sys.executable, '-c', 'import sys; sys.stdout.buffer.write(b"ok\\n\\xff\\n"); sys.stdout.buffer.flush()'],
        str(tmp_path),
    )
    assert proc.returncode == 0
    assert 'ok' in proc.stdout

    # P1-4b: _run_streamed raises TimeoutError promptly without blocking on a descendant holding pipes open.
    import time
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        _run_streamed(
            [sys.executable, '-c',
             'import subprocess, sys; subprocess.Popen([sys.executable, "-c", "import time; time.sleep(6)"])'],
            str(tmp_path),
        )
    elapsed = time.monotonic() - t0
    assert elapsed < 3.5, f"Expected bounded TimeoutError before 6s descendant exit, took {elapsed:.2f}s"

    # P2-3: task.retry rejects non-string and whitespace-only reason with INPUT_INVALID /reason.
    p = delivery()
    _, _, _ = failed_pair(p)
    old = p.get('impl')
    for bad_reason in (123, ['x'], '   '):
        with pytest.raises(DeliveryError) as bad:
            p.write('task.retry', task_id='impl', expected_revision=old['revision'], reason=bad_reason)
        assert bad.value.code == 'INPUT_INVALID'
        assert bad.value.details.get('field_path') == '/reason'

    # P1-5: task.dispatch with custom selection_reason still reuses approved retry chain.
    retry(p)
    cur = p.get('impl')
    dispatched = p.write(
        'task.dispatch', task_id='impl', expected_revision=cur['task_revision'],
        config_groups=['g'], selection_reason='custom retry reason',
        invocation={'mode': 'native', 'tool': 'invoke_subagent', 'arguments': {'task_id': 'impl'}},
    )
    assert dispatched['chain_id'] == cur['current_chain_id']
    assert dispatched['attempt']['chain_id'] == cur['current_chain_id']


def test_m8_hardening_no_git_output_propagates_error_and_diagnostic_ref_to_attempt(local_delivery, checkout, tmp_path):
    repo, base = checkout
    p = ExecutionProject(local_delivery, repo, kind='change')
    p.prepare(base)
    invocation, _ = worker(tmp_path, 'codex_exec')
    current = p.read('task.get', task_id='work')
    dispatched = p.write('task.dispatch', task_id='work', expected_revision=current['task_revision'],
                         config_groups=['g'], invocation=invocation,
                         max_attempts_per_candidate=3, max_total_attempts=3)
    ended = p.wait_for_attempt(dispatched['attempt_id'], TERMINAL)
    assert ended['state'] == 'FAILED' and ended['failure_class'] == 'RESULT_INVALID'
    assert 'no_git_output' in str(ended.get('error') or ''), ended
    assert isinstance(ended.get('diagnostic_ref'), str) and len(ended['diagnostic_ref']) == 64, ended
    brief = p.read('project.brief')
    action, payload = action_payload(brief, 'task.retry', code='RETRY_BLOCKED_TASK')
    assert 'no_git_output' in action['summary']
    assert f"r{p.read('task.get', task_id='work')['revision']}" in payload['request_id']

