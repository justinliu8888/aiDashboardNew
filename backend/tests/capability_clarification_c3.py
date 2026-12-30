"""C3: a supported claim must recover in the same SSE request, without Apply."""
import asyncio
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from tests.test_display_review import display_render_service  # noqa: F401
from app.fake_model import FakeModelClient
from app.model_client import ModelToolCall, ModelTurn
from app.services import clock
from app.storage.sqlite_store import Store
from tests.api_helpers import stream_chat
from tests.test_display_projection import good_component
from tests.test_display_review import report_template


REPORT, TARGET = 'c3-report', 'comp-a'
ROWS = [{'key': 'a', 'label': '甲', 'amount': 7, 'color': '#66AA88'},
        {'key': 'b', 'label': '乙', 'amount': 0, 'color': '#334455'}]
DATA = '模拟样例：甲 7 #66AA88、乙 0 #334455，保留两行。'
WIDTH = '第一列宽度为24px'
SIZE = '色块尺寸为6px × 6px'
TEXT = f'{WIDTH}，{SIZE}。{DATA}'
SEED = f'先预览8px色块。{DATA}'
FIELD = 'columns[].swatch.size'
CLAIM = {'claimId': 'size', 'source': {'quote': SIZE}, 'target': {
    'componentType': 'table', 'columnFormat': 'swatch', 'field': FIELD},
    'requestedValue': 6, 'unit': 'px', 'matchMode': 'exact'}
BAD_QUESTION = {'questionId': 'q-size', 'field': 'swatchSize', 'text': '无法设置色块尺寸，是否放弃？',
                'options': [{'value': 'discard', 'label': '放弃色块尺寸'}]}


def table(component):
    return next(i['table'] for i in component['custom']['items'] if i['type'] == 'table')


def arguments(seed=False):
    comp = good_component()
    # A table-only fixture: keep the production row binding, remove unrelated charts/metrics.
    comp['custom']['items'] = [i for i in comp['custom']['items'] if i['type'] == 'table']
    comp['dataSlots'] = comp['dataSlots'][:1]
    comp['slotReferences'] = [r for r in comp['slotReferences'] if r['slot'] == 'table']
    plan = comp['displayDataPlan']
    plan['datasets'][0]['fields']['color'] = 'string'
    plan['outputs'] = [{**plan['outputs'][0], 'fields': ['key', 'label', 'amount', 'color']}]
    table(comp)['columns'][0]['swatch']['size'] = 8 if seed else 6
    table(comp)['columns'].append({'id': 'qty', 'key': 'amount', 'title': '数量', 'width': 48})
    quotes = [('rows', DATA, 'data')] if seed else [
        ('width', WIDTH, 'geometry'), ('size', SIZE, 'geometry'), ('rows', DATA, 'data')]
    return {'componentAfter': comp, 'supply': {'examples': {'groups': ROWS},
            'exampleRefs': {'groups': {'messageId': 'current', 'quote': DATA}}},
            'requirements': [{'id': key, 'source': {'quote': quote}, 'mandatory': True,
                              'target': {'path': 'custom.items.item-table'},
                              'expect': {'type': typ, 'detail': quote}, 'evidence': 'table'}
                             for key, quote, typ in quotes]}


def answer(**body):
    return ModelTurn(content=json.dumps(body, ensure_ascii=False))


class RecoveryModel:
    def __init__(self, entry):
        self.entry = entry
        self.steps = []
        self.fact = None
        self.review_id = None

    async def call_turn(self, messages, **kwargs):
        last = messages[-1]
        assert last['role'] == 'user' and 'tool_call_id' not in last, last['role']
        msg = json.loads(last['content'])
        if msg.get('kind') == 'component_design' and not self.steps:
            if msg['userText'] == SEED:
                self.steps.append('seed')
                return answer(kind='candidate', **arguments(seed=True))
            assert (msg['userText'], msg['targetSource'], msg['targetId'], msg['baseVersion']) == (
                TEXT, 'pendingProposal', TARGET, 1)
            self.steps.append('claim')
            return answer(kind='clarification', reason='capability_limit', claims=[CLAIM], question=BAD_QUESTION)
        if self.steps == ['claim']:
            facts = msg.get('facts') or []
            required = {'claimId': 'size', 'field': FIELD, 'min': 2, 'max': 24,
                        'status': 'supported', 'unit': 'px'}
            if (msg.get('kind') != 'clarification_feedback' or len(facts) != 1 or
                    not all(facts[0].get(k) == v for k, v in required.items())):
                self.steps.append('refused')
                return answer(kind='reply', reply='未收到该主张的正确字段事实，不提交候选。')
            self.fact = {k: facts[0][k] for k in required}
            self.steps.append(self.entry)
            if self.entry == 'tool':
                return ModelTurn(content='', finish_reason='tool_calls', tool_calls=[ModelToolCall(
                    id='trial-c3', name='trial_component_change', arguments=json.dumps(arguments()))])
            return answer(kind='candidate', **arguments())
        assert msg.get('role') == 'review-request' and msg['status'] == 'pending', msg
        assert msg['facts']['renderStatus'] == 'ok' and not msg['facts']['projectionIssues']
        assert msg['facts']['declaredOutputs']['detail'] == {'rowsCount': len(ROWS)}
        if self.steps == ['claim', 'tool']:
            obs = messages[-2]
            assert obs['role'] == 'tool' and obs['tool_call_id'] == 'trial-c3'
            assert json.loads(obs['content'])['ok']
        self.review_id = msg['reviewId']
        self.steps.append('review')
        return answer(kind='review', reviewId=self.review_id, omissions=[], findings=[
            {'requirementId': r['id'], 'met': True,
             'evidence': '候选配置及对应两行投影已通过试渲染；未测最终像素。'} for r in msg['requirements']])


def check_negative_controls(entry):
    fact = dict(claimId='size', field=FIELD, status='supported', min=2, max=24, unit='px')
    for feedback in ({}, {'facts': [{**fact, 'max': 25}]}, {'facts': [{**fact, 'field': 'columns[].width'}]}):
        model = RecoveryModel(entry)
        model.steps = ['claim']
        msg = {'kind': 'clarification_feedback', **feedback} if feedback else {}
        turn = asyncio.run(model.call_turn([{'role': 'user', 'content': json.dumps(msg)}]))
        assert not turn.tool_calls and json.loads(turn.content)['kind'] == 'reply'


def chat(client, text, mid):
    http, events = stream_chat(client, REPORT, text, TARGET, mid)
    assert http == 200
    final, = [e for e in events if 'result' in e['data']]
    return final['data']['result'], final['traceId'], events


def preview(client, pid, revision):
    r = client.post(f'/api/reports/{REPORT}/component/proposals/{pid}/preview',
                    json={'proposalRevision': revision})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize('entry', ['tool', 'candidate'])
def test_supported_claim_recovers_to_draft(entry, tmp_path, monkeypatch, request):
    check_negative_controls(entry)
    db = tmp_path / 'c3.db'
    for k, v in {'REPORT_SESSION_DB_PATH': db, 'REPORT_LOG_DIR': tmp_path / 'logs',
                 'REPORT_RENDER_ARTIFACT_DIR': tmp_path / 'render', 'REPORT_ENV_FILE': tmp_path / 'no.env',
                 'AGENT_IMPL': 'fake', 'REPORT_TEST_SUPPORT': '1'}.items():
        monkeypatch.setenv(k, str(v))
    get_settings.cache_clear()
    request.addfinalizer(get_settings.cache_clear)
    # Start the existing real HTTP renderer fixture only after isolating module-level app config.
    service = request.getfixturevalue('display_render_service')
    from app.main import create_app
    settings = Settings()
    settings.render_base_url = service['base_url']
    baseline = report_template()
    with closing(Store(db)) as store, TestClient(create_app(settings, store)) as client:
        store.create_report(REPORT, 'C3', 'tester', baseline, clock.iso(clock.now()))
        seed = RecoveryModel('candidate')
        monkeypatch.setattr(FakeModelClient, 'call_turn', seed.call_turn)
        old, _, _ = chat(client, SEED, 'seed')
        assert old['status'] == 'COMPLETED' and old['proposal'], old
        pid = old['proposal']['proposalId']
        old_preview = preview(client, pid, 1)
        old_row = store.get_revision(pid, 1)
        old_supply = store.get_supply(old_row['supply_id'])
        assert table(old_preview['componentAfter'])['columns'][0]['swatch']['size'] == 8
        model = RecoveryModel(entry)
        monkeypatch.setattr(FakeModelClient, 'call_turn', model.call_turn)
        result, trace, events = chat(client, TEXT, 'recover')
        rid = result['requestId']
        stages = [r['stage'] for r in store.list_trace_events(trace)]
        req = store.get_request(rid)
        history = [m for m in store.list_messages(req['session_id']) if m['request_id'] == rid]
        with closing(sqlite3.connect(db)) as reader:
            assert reader.execute('SELECT count(*) FROM design_requests').fetchone() == (2,)
            revisions = reader.execute('SELECT proposal_id, revision FROM proposal_revisions WHERE request_id=?',
                                       (rid,)).fetchall()
        current = store.get_proposal(pid)
        assert store.get_revision(pid, 1) == old_row and store.get_supply(old_row['supply_id']) == old_supply
        assert store.get_report(REPORT)['current_version'] == 1 and store.get_definition(REPORT) == baseline
        assert len([m for m in history if m['role'] == 'user']) == 1
        info = {'entry': entry, 'requestId': rid, 'traceId': trace, 'status': result['status'],
                'steps': model.steps, 'receivedFact': model.fact, 'reviewId': model.review_id,
                'stages': stages, 'newRevisions': revisions, 'proposalId': pid, 'head': current['current_revision'],
                'oldRevisionUnchanged': True, 'officialVersion': 1, 'question': req['question_text'],
                'negativeControls': ['missing', 'wrongRange', 'wrongField']}
        (tmp_path / 'C3-evidence.json').write_text(json.dumps(info, ensure_ascii=False, indent=2))
        if not revisions:
            assert current['current_revision'] == 1 and current['status'] == 'WAITING_CONFIRMATION'
            assert preview(client, pid, 1) == old_preview
        assert result['status'] == req['status'] == 'COMPLETED', info
        assert model.steps == ['claim', entry, 'review']
        assert not req['question_text'] and BAD_QUESTION['text'] not in json.dumps([events, history], ensure_ascii=False)
        assert not any(m.get('payload', {}).get('question') for m in history if m['role'] == 'agent')
        assert revisions == [(pid, 2)] and current['current_revision'] == 2 and current['status'] == 'WAITING_CONFIRMATION'
        proposal = result['proposal']
        readback = preview(client, pid, 2)
        for doc in (proposal, readback):
            assert (doc['proposalId'], doc['proposalRevision'], doc['baseVersion'], doc['targetId']) == (pid, 2, 1, TARGET)
        row = store.get_revision(pid, 2)
        receipt = row['trial_receipt']
        assert readback['verification']['verified'] and readback['trialReceipt']['proof'] == receipt['proof']
        assert receipt['render']['status'] == 'ok' and receipt['reviewProof']['reviewId'] == model.review_id
        assert stages.count('review_pending') == stages.count('review_accepted') == 1
        assert stages.count('tool_finished') == (1 if entry == 'tool' else 0)
        assert {r['source']['quote'] for r in receipt['reviewProof']['requirements']} == {WIDTH, SIZE, DATA}
        assert row['preview_payload'] == readback['previewPayload']
        filled = next(c for c in row['preview_payload']['sections'] if c['id'] == TARGET)
        for component in (row['component_after'], filled):
            first = table(component)['columns'][0]
            assert (first['format'], first['width'], first['swatch']['size'], first['swatch']['colorField']) == ('swatch', 24, 6, 'color')
        supply = store.get_supply(row['supply_id'])
        assert supply['results']['detail']['rows'] == ROWS
        assert [{k: r[k] for k in ROWS[0]} for r in table(filled)['rows']] == ROWS
