import asyncio
import copy
import json

import pytest

from app.services.trial_service import TrialService
from tests.test_component_capability_gaps import AlwaysOkRenderer
from tests.test_display_review import _ReviewSubstClient, _entry_turn, _review_requests, _send, make_env, make_settings
from tests.test_generation_preflight import _preflight_component


QUOTE = '第三张表必须显示默认边框'
SHORT = '必须显示默认边框'


def make_case(text=QUOTE, answers=None):
    base = _preflight_component()
    trial = TrialService(None, report_id='report', session_id='session', request_id='request',
                         target_id=base['id'], base_version=1, user='tester',
                         baseline_template={'sections': [base]}, renderer=AlwaysOkRenderer(),
                         user_text=text, original_message_id='original', related_messages=answers)
    base['custom']['items'][2]['table']['bordered'] = True
    req = {'id': 'border', 'source': {'quote': QUOTE},
           'target': {'path': 'custom.items[2].table.bordered'},
           'expect': {'type': 'style', 'value': True}, 'preserve': ['columns'],
           'evidence': 'render'}
    return trial, base, req


@pytest.mark.parametrize(('change', 'path'), [
    ({'source': {'quote': '不存在的原话'}}, 'source.quote'),
    ({'source': {'quote': QUOTE, 'messageId': 'foreign'}}, 'source.messageId'),
    ({'mandatory': 'false'}, 'mandatory'),
    ({'target': 'third'}, 'target'),
    ({'target': {'path': 'custom.items[9].table.bordered'}}, 'target.path'),
    ({'target': {'path': 'custom.items.t2.table.bordred'}}, 'target.path'),
    ({'expect': {'type': 'style', 'actual': True}}, 'expect.actual'),
    ({'evidence': False}, 'evidence'),
])
def test_strict_normalization_rejects_invalid_requirement(change, path):
    trial, candidate, req = make_case()
    result = asyncio.run(trial.execute(candidate, requirements=[dict(req, **change)]))
    assert result.code == 'REQUIREMENTS_INVALID'
    assert [issue.path for issue in result.issues] == [f'requirements[0].{path}']
    assert not trial.retained_requirements()
    assert trial.review_request_message() is None


def test_retention_equivalent_short_quote_freezes_original():
    trial, candidate, req = make_case()
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    original = trial.retained_requirements()
    version = trial.requirements_identity()['version']
    retry = copy.deepcopy(req)
    retry['source'] = {'messageId': 'current', 'quote': SHORT}
    retry['target']['path'] = 'custom.items.t2.table.bordered'
    assert asyncio.run(trial.execute(candidate, requirements=[retry])).code == 'REVIEW_PENDING'
    assert trial.retained_requirements() == original
    assert trial.requirements_identity()['version'] == version
    assert trial.pending_requirements() == original


@pytest.mark.parametrize(('change', 'field'), [
    ({'mandatory': False}, 'mandatory'),
    ({'expect': {'type': 'style', 'value': 1}}, 'expect'),
    ({'target': {'path': 'custom.items.t1.table.bordered'}}, 'target'),
    ({'evidence': 'none'}, 'evidence'),
    ({'preserve': None}, 'preserve'),
])
def test_retention_rejects_conflicting_fields_and_allows_inheritance(change, field):
    trial, candidate, req = make_case()
    original = asyncio.run(trial.execute(candidate, requirements=[req]))
    assert original.code == 'REVIEW_PENDING'
    result = asyncio.run(trial.execute(candidate, requirements=[dict(req, **change)]))
    assert result.code == 'REQUIREMENTS_UNMET'
    assert [issue.details['fields'] for issue in result.issues] == [[field]]
    assert trial.review_request_message() is None
    assert asyncio.run(trial.execute(candidate)).code == 'REVIEW_PENDING'
    assert trial.review_request_message()['requirementVersion'] == trial.requirements_identity()['version']


def test_retention_does_not_rebind_index_to_reordered_child():
    trial, candidate, req = make_case()
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    candidate['custom']['items'].reverse()
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REQUIREMENTS_UNMET'
    assert asyncio.run(trial.execute(candidate)).code == 'REVIEW_PENDING'
    assert trial.pending_requirements()[0]['target']['path'] == 'custom.items.t2.table.bordered'
    candidate['custom']['items'].pop(0)
    assert asyncio.run(trial.execute(candidate)).code == 'REQUIREMENTS_UNMET'


def test_retention_cannot_grow_by_submitting_equivalent_alias():
    trial, candidate, req = make_case()
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    alias = dict(req, id='another-name', source={'quote': SHORT})
    result = asyncio.run(trial.execute(candidate, requirements=[req, alias]))
    assert result.code == 'REQUIREMENTS_UNMET'
    assert result.issues[0].details['reason'] == 'alias'
    assert trial.requirements_identity()['ids'] == ['border']


@pytest.mark.parametrize(('text', 'full', 'error'), [
    (QUOTE + '，另一张表也' + SHORT, QUOTE, 'REQUIREMENTS_INVALID'),
    ('第三张表不是' + SHORT, '第三张表不是' + SHORT, 'REQUIREMENTS_UNMET'),
    ('第三张表\n' + SHORT, '第三张表\n' + SHORT, 'REQUIREMENTS_UNMET'),
])
def test_retention_rejects_ambiguous_or_truncated_qualification(text, full, error):
    trial, candidate, req = make_case(text)
    req['source']['quote'] = full
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    assert asyncio.run(trial.execute(candidate, requirements=[dict(req, source={'quote': SHORT})])).code == error
    assert trial.retained_requirements()[0]['source']['quote'] == full


def test_normalization_locates_eighth_issue_and_scopes_answer_references():
    answers = {'answer': '使用默认的边框'}
    quotes = [f'文本段落 {i}。' for i in range(7)]
    trial, candidate, req = make_case(''.join(quotes), answers)
    valid = [dict(req, id=f'text-{i}', source={'quote': quote}) for i, quote in enumerate(quotes)]
    eighth = dict(req, source={'messageId': 'answer', 'quote': answers['answer']})
    invalid = dict(eighth, mandatory='true')
    result = asyncio.run(trial.execute(candidate, requirements=[*valid, invalid]))
    assert result.code == 'REQUIREMENTS_INVALID'
    assert [issue.path for issue in result.issues] == ['requirements[7].mandatory']
    assert trial.requirements_identity()['ids'] == [r['id'] for r in valid]
    assert asyncio.run(trial.execute(candidate, requirements=[*valid, eighth])).code == 'REVIEW_PENDING'
    new_request, _, _ = make_case(''.join(quotes))
    assert asyncio.run(new_request.execute(candidate, requirements=[eighth])).code == 'REQUIREMENTS_INVALID'


def review(trial, *, met, review_id=None, omissions=()):
    return trial.adjudicate_review({
        'reviewId': review_id or trial.review_request_message()['reviewId'],
        'findings': [{'requirementId': 'border', 'met': met, 'evidence': 'default border'}],
        'omissions': list(omissions),
    })


def test_adjudication_rejection_consumes_id_and_requires_relevant_change():
    trial, candidate, req = make_case()
    valid = asyncio.run(trial.execute(trial.trial.get_baseline_component()))
    assert valid.code == 'TRIAL_OK'
    candidate['custom']['items'][2]['table']['bordered'] = False
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    first = trial.review_request_message()['reviewId']
    assert review(trial, met=False)['code'] == 'REQUIREMENTS_UNMET'
    assert review(trial, met=True, review_id=first)['code'] == 'REVIEW_STALE'
    assert trial.trial.last_valid.revision == valid.trial_revision
    assert asyncio.run(trial.retry_pending_review([req])).code == 'REVIEW_STALE'
    candidate['title'] = 'unrelated title'
    assert asyncio.run(trial.execute(candidate)).code == 'REQUIREMENTS_UNMET'
    assert trial.review_request_message() is None
    assert trial.trial.get_current_component() == valid.component_after
    candidate['custom']['items'][2]['table']['bordered'] = True
    repaired = asyncio.run(trial.execute(candidate))
    assert repaired.code == 'REVIEW_PENDING'
    new_id = trial.review_request_message()['reviewId']
    assert new_id != first
    assert review(trial, met=True, review_id=first)['code'] == 'REVIEW_STALE'
    assert review(trial, met=True)['code'] == 'REVIEW_ACCEPTED'
    assert review(trial, met=True, review_id=new_id)['code'] == 'REVIEW_STALE'
    assert trial.trial.last_valid.revision == repaired.trial_revision


def test_stale_revoked_candidate_does_not_get_fresh_review():
    trial, candidate, req = make_case()
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    first = trial.review_request_message()['reviewId']
    assert trial.revoke_pending_review('content defect')
    assert review(trial, met=True, review_id=first)['code'] == 'REVIEW_STALE'
    assert trial.reuse_if_same(candidate) is None
    assert asyncio.run(trial.execute(candidate)).code == 'REQUIREMENTS_UNMET'
    assert trial.review_request_message() is None
    assert trial.trial.last_valid is None


def test_adjudication_cannot_override_explicit_style_mismatch():
    trial, candidate, req = make_case()
    candidate['custom']['items'][2]['table']['bordered'] = False
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    result = review(trial, met=True)
    assert result['code'] == 'REQUIREMENTS_UNMET'
    problem, = result['unmet']
    assert problem['path'] == 'custom.items.t2.table.bordered'
    assert problem['actual'] is False and problem['expected'] is True
    assert trial.review_request_message() is None
    assert trial.trial.last_valid is None


def test_adjudication_checks_omission_format_before_consuming_and_reports_both():
    trial, candidate, req = make_case(QUOTE + '，保留列顺序')
    assert asyncio.run(trial.execute(candidate, requirements=[req])).code == 'REVIEW_PENDING'
    pending = trial.review_request_message()
    first = pending['reviewId']
    invalid = review(trial, met=False, omissions=[{'quote': 'not a quote'}])
    assert invalid['code'] == 'REVIEW_FORMAT'
    assert invalid['formatIssue'] == {'code': 'OMISSION_QUOTE_NOT_VERBATIM', 'path': 'omissions[0].quote'}
    assert trial.review_request_message() == pending
    omission = {'quote': '保留列顺序', 'suggest': 'preserve column order'}
    result = review(trial, met=False, omissions=[omission])
    assert result['code'] == 'REQUIREMENTS_UNMET'
    assert [item['requirementId'] for item in result['unmet']] == ['border']
    assert result['omissions'] == [omission]
    assert trial.requirements_identity()['ids'] == ['border', 'req-omit-1']
    assert review(trial, met=True, review_id=first)['code'] == 'REVIEW_STALE'


@pytest.mark.parametrize('entry', ['direct', 'tool'])
def test_adjudication_agent_rejects_flip_and_cosmetic_replay(tmp_path, monkeypatch, entry):
    _, fixed, req = make_case()
    bad = copy.deepcopy(fixed)
    bad['custom']['items'][2]['table']['bordered'] = False
    cosmetic = copy.deepcopy(bad)
    cosmetic['title'] = 'Changed title only'
    cosmetic['custom']['items'][0]['table']['borderStyle'] = {'color': '#334455'}
    env = make_env(tmp_path, monkeypatch, AlwaysOkRenderer(), make_settings(tmp_path, 18999, round_model_budget=7),
                   template={'sections': [_preflight_component()]})
    fake = _ReviewSubstClient()
    env['agent'].swap_model_client(fake)

    def submit(component, **extra):
        return _entry_turn({'kind': 'candidate', 'componentAfter': component, **extra}, entry)

    def finding(met, rid='PLACEHOLDER'):
        return {'content': json.dumps({'kind': 'review', 'reviewId': rid,
                                       'findings': [{'requirementId': 'border', 'met': met,
                                                     'evidence': f'bordered={met}'}], 'omissions': []})}

    fake.scripted_turns.extend([
        submit(bad, requirements=[req]), finding(False), finding(True, 'FIRST-REVIEW-ID'),
        submit(cosmetic), submit(fixed), finding(True),
    ])
    result = _send(env, QUOTE, mid=f'pending-bypass-{entry}')
    turns = fake.received_turns
    assert len(turns) == 6, result
    first, = _review_requests(turns[1])
    assert '不要重交复核结论' in turns[2][-1]['content']
    assert 'REVIEW_STALE' in turns[3][-1]['content']
    assert _review_requests(turns[4]) == []
    assert any('候选未修正上次复核指出的内容问题' in (msg.get('content') or '') for msg in turns[4])
    fresh, = _review_requests(turns[5])
    assert fresh['reviewId'] != first['reviewId']
    assert fresh['candidateIdentity']['supplyHash'] == first['candidateIdentity']['supplyHash']
    assert fresh['requirementVersion'] == first['requirementVersion']
    assert result['status'] == 'COMPLETED', result
    proposal = result['proposal']
    assert proposal['proposalRevision'] == 1
    store = env['store']
    saved = store.get_revision(proposal['proposalId'], 1)
    assert saved['trial_receipt']['reviewProof']['reviewId'] == fresh['reviewId']
    assert store.conn.execute('SELECT count(*) FROM proposal_revisions').fetchone()[0] == 1
    assert env['ws'].read_current('rpt-display', 'tester')['version'] == 1


@pytest.mark.parametrize('entry', ['direct', 'tool'])
def test_progress_cycle_exits_before_budget_and_preserves_baseline(tmp_path, monkeypatch, entry):
    _, a, req = make_case()
    b = copy.deepcopy(a)
    a['id'] = 'foreign-a'
    b['id'] = 'foreign-b'
    initial = _preflight_component()
    env = make_env(tmp_path, monkeypatch, AlwaysOkRenderer(), make_settings(tmp_path, 18999, round_model_budget=10),
                   template={'sections': [initial]})
    fake = env['fake']
    fake.scripted_turns.extend(_entry_turn({'kind': 'candidate', 'componentAfter': comp, 'requirements': [req]}, entry)
                               for comp in (a, b, a, b, a, b))
    result = _send(env, QUOTE, mid=f'cycle-{entry}')
    assert result['status'] == 'FAILED', result
    assert result['failure']['code'] == 'GENERATION_NO_PROGRESS'
    turns = fake.received_turns
    assert len(turns) == 5
    assert 'REPEATED_ATTEMPT' in turns[3][-1]['content']
    for messages in turns:
        calls = [c['id'] for m in messages for c in m.get('tool_calls', [])]
        assert calls == [m['tool_call_id'] for m in messages if m['role'] == 'tool']
        assert len(calls) <= 1
    assert env['ws'].read_current('rpt-display', 'tester')['version'] == 1
    assert env['store'].conn.execute('SELECT count(*) FROM proposal_revisions').fetchone()[0] == 0
