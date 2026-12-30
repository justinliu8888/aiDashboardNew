import copy
import json
import re

from app.storage.sqlite_store import Store
from tests.test_component222_ring_closure import g3_stream
from tests.test_display_review import RING_TEXT


def _eight(turn):
    args = turn['tool_calls'][0]['arguments']
    req = args['requirements'][0]
    phrases = re.split('[。、，]', RING_TEXT)
    quotes = [phrase.strip() for phrase in phrases if phrase.strip()][:8]
    assert len(quotes) == 8
    args['requirements'] = [dict(req, id=f'req-{i}', source={'quote': quote})
                            for i, quote in enumerate(quotes, 1)]
    return args, quotes


def _read_trace(events, http):
    trace_id = events[0]['json']['traceId']
    persisted = http.api('GET', f'/api/traces/{trace_id}?limit=200').raise_for_status().json()
    return trace_id, persisted


def _details(persisted, stage):
    by_seq = {row['seq']: row for row in persisted['events']}
    return [(meta, by_seq[meta['diagnosticRef']['seq']]['meta']['requirementDiagnostic'])
            for row in persisted['events'] if row['stage'] == stage for meta in [row['meta']]]


def test_eighth_requirement_and_retry_modes_roundtrip(g3_stream):
    send, tool, fake, _, http = g3_stream
    turn = tool()
    args, quotes = _eight(turn)
    args['requirements'][-1]['mandatory'] = 'not-a-boolean'
    omitted, empty = copy.deepcopy(args), copy.deepcopy(args)
    omitted.pop('requirements')
    empty['requirements'] = []
    fake.scripted_turns.extend([turn, {'content': json.dumps({'kind': 'candidate', **empty})},
                                {'content': json.dumps({'kind': 'candidate', **omitted})}])

    events = send('trace-eight')
    trace_id, persisted = _read_trace(events, http)
    states = [row['meta'] for row in persisted['events'] if row['stage'] == 'trial_requirement_state'][:3]
    assert [(state['requirementsMode'], state.get('submittedRequirementCount')) for state in states] == [
        ('explicit', 8), ('explicit', 0), ('inherit', None)]
    assert states[0]['retainedRequirementCount'] == 7
    assert states[0]['requirementsTruncated'] is True
    by_seq = {row['seq']: row for row in persisted['events']}
    detail = by_seq[states[0]['diagnosticRef']['seq']]['meta']['requirementDiagnostic']
    assert detail['submittedIds'] == [f'req-{i}' for i in range(1, 9)]
    issue, = [row for row in detail['changes'] if row.get('path') == 'requirements[7].mandatory']
    assert (issue['requirementId'], issue['phase']) == ('req-8', 'normalization')
    assert quotes[-1] not in json.dumps(detail, ensure_ascii=False)
    assert 'replay' not in detail
    stage = next(e['json']['data'] for e in events if e['json']['data'].get('stage') == 'trial_requirement_state')
    assert stage['diagnosticRef'] == states[0]['diagnosticRef']
    assert all('requirementDiagnostic' not in event['json']['data'] for event in events)
    assert http.api('GET', f'/api/traces/{trace_id}?user=someone-else').status_code == 403


def test_review_rejection_preserves_identity_and_eighth_finding(g3_stream):
    send, tool, fake, _, http = g3_stream
    turn = tool()
    args, _ = _eight(turn)
    marker = 'MODEL_EVIDENCE_MUST_NOT_LEAK'
    findings = [{'requirementId': req['id'], 'met': req['id'] != 'req-8', 'evidence': marker}
                for req in args['requirements']]
    reject = {'kind': 'review', 'reviewId': 'PLACEHOLDER', 'findings': findings, 'omissions': []}
    stale = {**reject, 'reviewId': 'FIRST-REVIEW-ID', 'findings': [dict(f, met=True) for f in findings]}
    fake.scripted_turns.extend([turn, {'content': json.dumps(reject)}, {'content': json.dumps(stale)}])
    events = send('trace-review-eight')
    _, persisted = _read_trace(events, http)
    (assembled, payload), *_ = _details(persisted, 'review_request_assembled')
    (rejected, result), (no_pending, stale_payload), *_ = _details(persisted, 'review_adjudicated')
    assert payload['requirementIds'] == [f'req-{i}' for i in range(1, 9)]
    for key in ('requestId', 'reviewId', 'attemptId', 'trialRevision', 'requirementVersion', 'componentHash', 'supplyHash'):
        assert assembled[key] == rejected[key]
    assert rejected['modelCallIndex'] > assembled['modelCallIndex']
    assert rejected['measurementVersion'] == assembled['measurementVersion']
    assert rejected['evidenceRef']
    assert rejected['verdictCode'] == 'REQUIREMENTS_UNMET'
    assert [row['requirementId'] for row in result['unmet']] == ['req-8']
    assert no_pending['verdictCode'] == 'REVIEW_STALE'
    assert 'reviewId' not in no_pending
    assert stale_payload['submittedReviewId'] == rejected['reviewId']
    assert marker not in json.dumps(persisted)
    assert not any(e['json']['data'].get('stage') == 'review_accepted' for e in events)


def test_diagnostic_write_failure_does_not_block_accepted_draft(g3_stream, monkeypatch):
    send, tool, fake, _, http = g3_stream
    insert = Store.insert_trace_event

    def fail_private_diagnostic(self, record):
        if record['stage'] == 'requirement_diagnostic':
            raise OSError('injected diagnostic write failure')
        return insert(self, record)

    monkeypatch.setattr(Store, 'insert_trace_event', fail_private_diagnostic)
    fake.scripted_turns.append(tool())
    events = send('trace-dropped')
    final, = [event['json']['data']['result'] for event in events if event['event'] == 'final']
    assert final['status'] == 'COMPLETED' and final['proposal']['proposalRevision'] == 1
    _, persisted = _read_trace(events, http)
    states = [row['meta'] for row in persisted['events'] if row['stage'] == 'trial_requirement_state']
    assert states and all('diagnosticRef' not in meta for meta in states)
    assert not any(row['stage'] == 'requirement_diagnostic' for row in persisted['events'])
