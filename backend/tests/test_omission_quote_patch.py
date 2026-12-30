import json

import pytest

from tests.test_component_capability_gaps import AlwaysOkRenderer
from tests.test_display_review import (
    _ReviewSubstClient, _entry_turn, _review_requests, _send, make_env, make_settings,
)
from tests.test_generation_preflight import _preflight_component


TEXT = '🧪\n第三张表必须显示默认边框，保留列顺序，并显示日期。'


@pytest.mark.parametrize('entry', ['direct', 'tool'])
def test_omission_patch_preserves_review_and_cites_original_offsets(tmp_path, monkeypatch, entry):
    class CountingRenderer(AlwaysOkRenderer):
        calls = 0

        async def render(self, *args, **kwargs):
            self.calls += 1
            return await super().render(*args, **kwargs)

    renderer = CountingRenderer()
    baseline = _preflight_component()
    candidate = _preflight_component()
    candidate['custom']['items'][2]['table']['bordered'] = True
    req = {'id': 'border', 'source': {'quote': '第三张表必须显示默认边框'},
           'target': {'path': 'custom.items[2].table.bordered'},
           'expect': {'type': 'style', 'value': True}, 'evidence': 'render'}
    settings = make_settings(tmp_path, 18999, round_model_budget=7)
    env = make_env(tmp_path, monkeypatch, renderer, settings, template={'sections': [baseline]})
    initial_finding = {'requirementId': 'border', 'met': True, 'evidence': '表格 bordered=true'}
    observed = {}

    def turn(payload):
        return {'content': json.dumps(payload, ensure_ascii=False)}

    def patch(review_id, edits, **extra):
        return turn({'kind': 'review', 'reviewId': review_id, 'omissionQuotePatch': edits, **extra})

    class ReviewClient(_ReviewSubstClient):
        async def call_turn(self, messages, **kwargs):
            if self.received_turns:
                observed[len(self.received_turns)] = renderer.calls
            # Final acceptance is scripted only after the revised request contains both omissions.
            if len(self.received_turns) == 5:
                requests = _review_requests(messages)
                if len(requests) == 1 and {r['id'] for r in requests[0]['requirements']} == {
                    'border', 'req-omit-1', 'req-omit-2',
                }:
                    self.scripted_turns.append(turn({'kind': 'review', 'reviewId': requests[0]['reviewId'],
                        'findings': [initial_finding,
                                     {'requirementId': 'req-omit-1', 'met': True, 'evidence': '列定义顺序保留'},
                                     {'requirementId': 'req-omit-2', 'met': True, 'evidence': '日期范围由页面提供'}],
                        'omissions': []}))
            return await super().call_turn(messages, **kwargs)

    client = ReviewClient()
    client.scripted_turns.extend([
        _entry_turn({'kind': 'candidate', 'componentAfter': candidate, 'requirements': [req]}, entry),
        turn({'kind': 'review', 'reviewId': 'PLACEHOLDER', 'findings': [initial_finding],
              'omissions': [{'quote': '维持列序', 'suggest': '保留列顺序'},
                            {'quote': '并显示日期', 'suggest': '显示日期'}]}),
        patch('wrong-review-id', [{'index': 0, 'start': 15, 'end': 20}]),
        patch('PLACEHOLDER', [{'index': 0, 'start': 15, 'end': 20}], findings=[]),
        patch('PLACEHOLDER', [{'index': 0, 'start': 15, 'end': 20}]),
    ])
    env['agent'].swap_model_client(client)

    result = _send(env, TEXT, mid=f'omission-quote-patch-{entry}')
    turns = client.received_turns
    original, = _review_requests(turns[1])
    feedback = json.loads(turns[2][-1]['content'].split('\n', 1)[1])
    assert feedback['omissionQuotePatch']['reviewId'] == original['reviewId']
    assert feedback['omissionQuotePatch']['indices'] == [0]
    assert feedback['omissionQuotePatch']['previousReview'] == {
        'kind': 'review', 'reviewId': original['reviewId'], 'findings': [initial_finding],
        'omissions': [{'quote': '维持列序', 'suggest': '保留列顺序'},
                      {'quote': '并显示日期', 'suggest': '显示日期'}],
    }
    assert 'REVIEW_STALE' in turns[3][-1]['content']
    assert 'REVIEW_FORMAT' in turns[4][-1]['content']
    for i in (3, 4):
        retry = json.loads(turns[i][-1]['content'].split('\n', 1)[1])
        assert retry['omissionQuotePatch'] == feedback['omissionQuotePatch']
    assert all(_review_requests(turns[i]) == [original] for i in (2, 3, 4))
    assert observed[1] == observed[2] == observed[3] == observed[4] == 1
    fresh, = _review_requests(turns[5])
    assert fresh['reviewId'] != original['reviewId']
    assert fresh['requirementVersion'] != original['requirementVersion']
    for key in ('componentHash', 'supplyHash'):
        assert fresh['candidateIdentity'][key] == original['candidateIdentity'][key]
    assert result['status'] == 'COMPLETED', result
    proposal = result['proposal']
    assert proposal['proposalRevision'] == 1
    receipt = env['store'].get_revision(proposal['proposalId'], 1)['trial_receipt']
    proof = receipt['reviewProof']
    assert proof['reviewId'] == fresh['reviewId']
    assert [(r['source']['quote'], r['source']['start'], r['source']['end'], r['expect']['detail'])
            for r in proof['requirements'] if r['id'].startswith('req-omit-')] == [
        ('保留列顺序', 15, 20, '保留列顺序'), ('并显示日期', 21, 26, '显示日期'),
    ]
    assert env['store'].get_revision(proposal['proposalId'], 2) is None
    assert env['ws'].read_current('rpt-display', 'tester')['version'] == 1
