"""Independent Oracle A for R20/P0-01/P1-01 and R21/P1-02; EXPECTED_RED.

Real Git, Controller commands, SQLite job/outbox records and isolated pytest
execution. No production substitutions; the Jobs scheduler alone is deferred
so perform() can be driven synchronously without a socket server.
"""
import asyncio
from itertools import count
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

from controller.errors import DeliveryError
from controller.jobs import Jobs
from controller.outputs import commit_worktree_output
from controller.workspaces import prepare_workspace
from test_controller_contract import ControllerFixture, task
from test_m2_r4_local_verification_contract import INVOCATION, commit_files, git
from test_m6_r16_r18_oracle_verification_contracts_contract import GitDelivery

GOOD = 'def price(quantity):\n    return quantity * 7\n'
BAD = 'def price(quantity):\n    return quantity * 8\n'
SUITE = 'from textproc import price\n\ndef test_price_contract():\n    assert price(3) == 21\n'


class Delivery(GitDelivery):
    def __init__(self, harness, repo, passing_base=False):
        self.h, self.repo, self.ids, self.scope = harness, repo, count(1), 'm7-oracle-a'
        repo.mkdir()
        git(repo, 'init', '--initial-branch=main')
        self.base = commit_files(repo, {
            'textproc/__init__.py': GOOD if passing_base else '# implementation pending\n',
            'pyproject.toml': '[tool.pytest.ini_options]\npythonpath = ["."]\n',
        })
        self.write('project.register', expected_absent=True, repository_id='local-m7',
                   name='M7 independent contract', target_branch='main', workspace=str(repo), policy={})
        self.write('baseline.confirm', expected_revision=0, baseline={'requirements': ['R20', 'R21']},
                   raw_message='Approve fixture pricing contract.', actor_id='human-fixture')
        self.write('plan.commit', expected_revision=0,
                   baseline_ref=self.read('project.status')['project']['baseline_ref'], tasks=[
                       task('oracle', owned_paths=['oracle.md']) | {'deliver_to': 'local'},
                       task('test', owned_paths=['tests']) | {'kind': 'verification', 'deliver_to': 'local'},
                       task('impl', owned_paths=['textproc']) | {
                           'role': 'develop', 'kind': 'change', 'deliver_to': 'local'},
                   ])
        self.write('run.start', expected_revision=0)
        self.write('resources.observe', scope_id='authority', observation={
            'signal': 'HOST_EXPOSED', 'source': 'independent-test-fixture', 'harness': 'native'})

    def start(self, task_id):
        reserved = self.dispatch(task_id)
        begun = self.write('subagent.begin', attempt_id=reserved['attempt_id'],
                           expected_revision=reserved['revision'], ticket=reserved['ticket'],
                           plan_digest=reserved['plan_digest'])
        return self.write('subagent.bind', attempt_id=begun['attempt_id'],
                          expected_revision=begun['revision'], handle=f"oracle:{begun['attempt_id']}")

    def submit(self, task_id, attempt):
        record = self.get(task_id)
        return self.write('task.submit_result', attempt_id=attempt['attempt_id'],
                          expected_revision=record['task_revision'], execution_ended=True, exit_code=0,
                          manifest={'schema_version': 1, 'project_id': self.scope, 'task_id': task_id,
                                    'task_revision': record['task_revision'],
                                    'task_brief_digest': record['brief_digest'],
                                    'attempt_id': attempt['attempt_id'],
                                    'authority_epoch': self.read('project.status')['project']['epoch'],
                                    'outcome': 'OUTPUT_READY', 'outputs': [{'kind': 'worktree_changes', 'ref': 'worktree'}]})

    def runner(self, task_id, files):
        attempt = self.start(task_id)
        root = Path(self.get(task_id)['workspace'])
        for name, content in files.items():
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content)
        self.submit(task_id, attempt)
        output = self.outputs(task_id)[0]
        receipt = json.loads(self.read('object.get', object_ref=output['ref'])['content'])
        assert receipt['commit_mode'] == 'runner_commit'
        assert receipt['producer_attempt_id'] == attempt['attempt_id']
        return output, attempt

    def ready_oracle(self):
        self.runner('oracle', {'oracle.md': '# Oracle\nprice(3) must equal 21.\n'})
        return self.freeze()

    def verify_pair(self, test_id='test', impl_id='impl', target='tests/test_price.py'):
        return self.write('verification.local', test_task_id=test_id, develop_task_id=impl_id,
                          python_executable=sys.executable, test_targets=[target], wall_seconds=30)

    def retry(self):
        old = self.get('impl')
        result = self.write('task.retry', task_id='impl', expected_revision=old['revision'],
                            reason='Repair the independent price contract failure')
        assert result['state'] == 'READY'
        assert result['workspace'] == old['workspace']
        assert result['task_revision'] == old['task_revision']


@pytest.fixture
def delivery(tmp_path):
    instances = []

    def create(passing_base=False):
        root = tmp_path / str(len(instances))
        root.mkdir()
        harness = ControllerFixture(root)
        instances.append(harness)
        return Delivery(harness, root / 'repo', passing_base)

    yield create
    for harness in instances:
        harness.controller.close()


def failed_first(p):
    p.ready_oracle()
    p.runner('test', {'tests/test_price.py': SUITE})
    output, attempt = p.runner('impl', {'textproc/__init__.py': BAD})
    failed = p.verify_pair()
    assert failed['status'] == 'FAILED'
    assert failed['failure_class'] == 'VERIFICATION_TESTS_FAILED'
    assert [name.rsplit('::', 1)[-1] for name in failed['failed_cases']] == ['test_price_contract']
    assert failed['closed_task_ids'] == []
    assert p.get('impl')['state'] == 'OUTPUT_READY'
    return output, attempt, failed


def assert_closed(p, ids):
    for task_id in ids:
        record = p.get(task_id)
        assert record['state'] == 'DONE'
        assert record['delivery_outcome'] == 'completed_local'


@pytest.mark.parametrize('passing_base', [False, True], ids=['forward-fix', 'exact-revert-to-base'])
def test_retry_runner_commit_preserves_history_and_verifies(delivery, passing_base):
    p = delivery(passing_base)
    first, attempt1, failed = failed_first(p)
    root = Path(p.get('impl')['workspace'])
    p.retry()
    assert git(root, 'rev-parse', 'HEAD') == first['commit'] != p.base
    attempt2 = p.start('impl')
    assert p.get('impl')['workspace'] == str(root)
    assert attempt2['attempt_id'] != attempt1['attempt_id']
    (root / 'textproc/__init__.py').write_text(GOOD)
    if passing_base:
        assert git(root, 'diff', p.base, '--') == ''
        assert git(root, 'diff', first['commit'], '--')
    p.submit('impl', attempt2)  # Must not reject known prior-attempt HEAD or a revert to base.
    second = p.outputs('impl')[0]
    assert second['commit'] != first['commit']
    assert git(root, 'rev-parse', 'HEAD^') == first['commit']
    body = git(root, 'show', '-s', '--format=%B', 'HEAD').splitlines()
    assert {f'CoCo-Project-Id: {p.scope}', 'CoCo-Task-Id: impl',
            f"CoCo-Task-Revision: {p.get('impl')['task_revision']}",
            f"CoCo-Attempt-Id: {attempt2['attempt_id']}", 'CoCo-Commit-Mode: runner_commit'} <= set(body)
    if passing_base:
        assert git(root, 'rev-parse', 'HEAD^{tree}') == git(root, 'rev-parse', p.base + '^{tree}')
    assert git(root, 'status', '--porcelain') == ''
    store = p.h.controller.store
    replay = commit_worktree_output(store, p.read('project.status')['project'], p.get('impl'),
                                   p.read('subagent.status', attempt_id=attempt2['attempt_id']))
    assert replay == second
    assert git(root, 'rev-parse', 'HEAD') == second['commit']
    passed = p.verify_pair()
    assert passed['status'] == 'PASSED' and passed['delivery_outcome'] == 'completed_local'
    assert_closed(p, ['test', 'impl'])
    assert failed['verification_id'] != passed['verification_id']
    receipts = {r['verification_id']: r for r in p.receipts()}
    assert set(receipts) == {failed['verification_id'], passed['verification_id']}
    for result, output, status in [(failed, first, 'FAILED'), (passed, second, 'PASSED')]:
        stored = receipts[result['verification_id']]
        assert stored['status'] == status and stored['develop_commit'] == output['commit']
        assert stored['evidence_ref'] == result['evidence_ref']


@pytest.mark.parametrize('entry', ['direct', 'submit'])
def test_external_commit_after_known_attempt_remains_rejected(delivery, entry):
    p = delivery()
    first, _, _ = failed_first(p)
    p.retry()
    attempt = p.start('impl')
    root = Path(p.get('impl')['workspace'])
    external = commit_files(root, {'textproc/__init__.py': '# unrelated manual commit\n'})
    assert git(root, 'rev-parse', external + '^') == first['commit']
    (root / 'textproc/__init__.py').write_text(GOOD)
    if entry == 'direct':
        with pytest.raises(DeliveryError) as caught:
            commit_worktree_output(p.h.controller.store, p.read('project.status')['project'],
                                   p.get('impl'), attempt)
        assert caught.value.code == 'WORKSPACE_HEAD_CHANGED'
    else:
        p.submit('impl', attempt)
        ended = p.read('subagent.status', attempt_id=attempt['attempt_id'])
        assert ended['state'] == 'FAILED'
        assert ended['failure_class'] == 'RESULT_INVALID'
        assert ended['result_error']['code'] == 'WORKSPACE_HEAD_CHANGED'
        assert p.get('impl')['state'] == 'BLOCKED'
    assert git(root, 'rev-parse', 'HEAD') == external
    assert len(p.receipts()) == 1


@pytest.mark.parametrize('case', ['already-bound', 'stale-revision', 'existing-branch'])
def test_workspace_preintent_rejection_is_failed_not_unknown(delivery, monkeypatch, case):
    p = delivery()
    store = p.h.controller.store
    record = p.get('oracle')
    branch = 'work/rejected'
    if case == 'already-bound':
        record = prepare_workspace(store, p.scope, 'oracle', expected_revision=record['task_revision'],
                                   branch='work/original', base_commit=p.base)
    elif case == 'existing-branch':
        git(p.repo, 'branch', branch, p.base)
    revision = record['task_revision'] + (1 if case == 'stale-revision' else 0)
    payload = dict(scope_id=p.scope, request_id='prepare-rejected', task_id='oracle',
                   expected_revision=revision, branch=branch, base_commit=p.base)
    jobs = Jobs(p.h.controller)

    def defer(coroutine):
        coroutine.close()
        return Mock()

    # Only defer scheduling. The actual work, exception and persistence execute in perform().
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, 'create_task', defer)
        accepted = jobs.submit('workspace.prepare', payload, p.h.leader(p.scope), lambda: None)
    from controller.storage import Store

    def work():
        thread_store = Store(store.root)
        try:
            return prepare_workspace(thread_store, p.scope, 'oracle', expected_revision=revision,
                                     branch=branch, base_commit=p.base)
        finally:
            thread_store.close()
    asyncio.run(jobs.perform(p.scope, accepted['job_id'], work))
    job = store.get(p.scope, 'job', accepted['job_id'])
    outbox = store.db.execute('SELECT status FROM outbox WHERE id=?', (accepted['job_id'],)).fetchone()
    brief = json.dumps(p.read('project.brief'))
    assert (job['status'], outbox['status']) == ('FAILED', 'REJECTED'), job
    assert job['error']['code'] == ('WORKSPACE_BRANCH_CONFLICT' if case == 'existing-branch' else 'STATE_CONFLICT')
    assert 'OUTBOX_OPERATION_UNKNOWN' not in brief
    assert 'UNKNOWN_REMOTE_RECONCILIATION_REQUIRED' not in brief


def test_unknown_local_workspace_outbox_never_requests_remote_reconciliation(delivery):
    p = delivery()
    p.h.controller.store.db.execute('INSERT INTO outbox VALUES(?,?,?,?,?)', (
        'synthetic-local-unknown', p.scope, 'workspace.prepare', 'UNKNOWN',
        json.dumps({'scope_id': p.scope, 'task_id': 'oracle', 'request_id': 'synthetic-local-unknown'})))
    assert 'UNKNOWN_REMOTE_RECONCILIATION_REQUIRED' not in json.dumps(p.read('project.brief'))


WRITE = {'scope_id', 'request_id'}
CONTRACTS = [
    ('change.propose', WRITE | {'change_id', 'expected_plan_revision', 'expected_baseline_revision',
                               'raw_message', 'actor_id'}, {'new_tasks', 'edits'}, 'plan_revision'),
    ('change.apply', WRITE | {'change_id', 'expected_revision', 'decision_ref'}, set(), 'revision'),
    ('change.get', {'scope_id', 'change_id'}, set(), None),
    ('decision.submit', WRITE | {'decision_id', 'expected_revision', 'kind', 'raw_message', 'actor_id'},
     {'change_id', 'proposal_digest', 'task_ids'}, 'baseline_revision'),
    ('feedback.record', WRITE | {'feedback_id', 'expected_plan_revision', 'candidate_id', 'candidate_digest',
                                'category', 'raw_message', 'actor_id'},
     {'requirement_ids', 'related_task_ids', 'environment', 'observable_behavior'}, 'plan_revision'),
    ('feedback.get', {'scope_id', 'feedback_id'}, set(), None),
]


@pytest.mark.parametrize('command,required,optional,revision', CONTRACTS, ids=[r[0] for r in CONTRACTS])
def test_change_decision_feedback_contracts_are_executable(delivery, command, required, optional, revision):
    p = delivery()
    c = p.h.controller.execute('command.contract', {'command': command}, p.h.operator)
    assert required <= set(c['required_fields'])
    assert optional <= set(c['optional_fields'])
    assert not set(c['required_fields']) & set(c['optional_fields'])
    assert c['scope_kind'] == 'project' and c['revision_field'] == revision
    declared = set(c['required_fields']) | set(c['optional_fields'])
    example = c['example_payload']
    assert example and set(c['required_fields']) <= example.keys() <= declared
    assert declared == c['fields'].keys()
    types = {'string': str, 'integer': int, 'boolean': bool, 'array': list, 'object': dict, 'number': (int, float)}
    for field, value in example.items():
        kind = c['fields'][field]['type']
        assert isinstance(value, types[kind]), (field, value, kind)
        if kind in {'integer', 'number'}:
            assert not isinstance(value, bool)
        if kind == 'string':
            assert value.strip()
    if command == 'change.propose':
        assert example.get('new_tasks') or example.get('edits')
    if command == 'decision.submit':
        assert example['kind'] == 'change_plan'
        assert all(example.get(key) for key in ('change_id', 'proposal_digest', 'task_ids'))


def proposal(p):
    project = p.read('project.status')['project']
    return dict(change_id='round-2', expected_plan_revision=project['plan_revision'],
                expected_baseline_revision=project['baseline_revision'], actor_id='human-fixture',
                raw_message='Add a second independent pricing feature in this same project.',
                new_tasks=[task('test-2', owned_paths=['tests_round2']) | {
                    'kind': 'verification', 'deliver_to': 'local'},
                    task('impl-2', owned_paths=['round2']) | {
                        'role': 'develop', 'kind': 'change', 'deliver_to': 'local'}])


def test_existing_plan_explains_change_approval_flow(delivery):
    p = delivery()
    project = p.read('project.status')['project']
    with pytest.raises(DeliveryError) as caught:
        p.write('plan.commit', expected_revision=project['plan_revision'],
                baseline_ref=project['baseline_ref'], tasks=[task('another')])
    assert caught.value.code == 'STATE_CONFLICT'
    action = caught.value.details['recoverable_action']
    assert all(command in action for command in ('change.propose', 'decision.submit', 'change.apply'))


@pytest.mark.parametrize('field', ['expected_plan_revision', 'expected_baseline_revision'])
@pytest.mark.parametrize('invalid', ['missing', 'string', 'boolean'])
def test_change_revision_input_reports_named_field(delivery, field, invalid):
    p = delivery()
    payload = proposal(p)
    if invalid == 'missing':
        payload.pop(field)
    else:
        payload[field] = '1' if invalid == 'string' else True
    with pytest.raises(DeliveryError) as caught:
        p.write('change.propose', **payload)
    assert caught.value.code == 'INPUT_INVALID'
    assert caught.value.details['field_path'] == '/' + field
    if invalid == 'missing':
        assert field in caught.value.details['missing_fields']


def test_stale_change_revision_exposes_actual_and_expected(delivery):
    p = delivery()
    payload = proposal(p)
    actual = payload['expected_plan_revision']
    payload['expected_plan_revision'] = actual - 1
    with pytest.raises(DeliveryError) as caught:
        p.write('change.propose', **payload)
    assert caught.value.code == 'STATE_CONFLICT'
    details = caught.value.details
    assert details['expected_plan_revision'] == actual - 1
    assert details['actual_plan_revision'] == actual
    assert details['expected_baseline_revision'] == payload['expected_baseline_revision']
    assert details['actual_baseline_revision'] == payload['expected_baseline_revision']
    assert details['recoverable_action'].strip()


def test_same_project_second_iteration_preserves_both_verification_receipts(delivery):
    p = delivery()
    oracle = p.ready_oracle()
    p.write('task.complete', task_id='oracle', expected_revision=p.get('oracle')['revision'],
            review_ref=oracle['review']['evidence_ref'])
    p.runner('test', {'tests/test_price.py': SUITE})
    p.runner('impl', {'textproc/__init__.py': GOOD})
    first = p.verify_pair()
    assert first['status'] == 'PASSED' and first['delivery_outcome'] == 'completed_local'
    assert_closed(p, ['oracle', 'test', 'impl'])
    snapshots = {key: p.get(key) for key in ['oracle', 'test', 'impl']}
    change = p.write('change.propose', **proposal(p))
    decision = p.write('decision.submit', decision_id='approve-round-2', kind='change_plan',
                       expected_revision=p.read('project.status')['project']['baseline_revision'],
                       change_id=change['change_id'], proposal_digest=change['proposal_digest'],
                       task_ids=['impl-2', 'test-2'], raw_message='Approve this exact second iteration.',
                       actor_id='human-fixture')
    applied = p.write('change.apply', change_id=change['change_id'], expected_revision=change['revision'],
                      decision_ref=decision['decision_id'])
    assert applied['state'] == 'APPLIED'
    assert p.read('change.get', change_id=change['change_id'])['state'] == 'APPLIED'
    # Reuse the independently authored, frozen pricing Oracle for the new target.
    p.write('oracle.register', oracle_id='round-2-oracle', task_id='oracle',
            expected_revision=p.get('oracle')['task_revision'],
            author_attempt_id=p.get('oracle')['current_attempt_id'],
            content_ref=p.outputs('oracle')[0]['ref'],
            review_ref=oracle['review']['evidence_ref'], target_task_ids=['impl-2'])
    p.runner('test-2', {'tests_round2/test_price.py': SUITE.replace('textproc', 'round2')})
    p.runner('impl-2', {'round2/__init__.py': GOOD})
    second = p.verify_pair('test-2', 'impl-2', 'tests_round2/test_price.py')
    assert second['status'] == 'PASSED' and second['delivery_outcome'] == 'completed_local'
    assert_closed(p, ['oracle', 'test', 'impl', 'test-2', 'impl-2'])
    assert all(p.get(key) == snapshots[key] for key in ('test', 'impl'))
    assert p.get('oracle')['state'] == 'DONE'
    assert p.get('oracle')['verified_output_ref'] == snapshots['oracle']['verified_output_ref']
    assert first['verification_id'] != second['verification_id']
    rows = {r['verification_id']: r for r in p.receipts()}
    assert set(rows) == {first['verification_id'], second['verification_id']}
    for receipt in (first, second):
        assert rows[receipt['verification_id']] == receipt
