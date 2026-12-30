"""C2: the model must see all three facts before it can ask about a tradeoff."""
from copy import deepcopy
from contextlib import closing
import json
import sqlite3

import pytest


def claim(field, value, unit, quote, mode, cid):
    return {'claimId': cid, 'source': {'quote': quote},
            'target': {'componentType': 'table', 'columnFormat': 'swatch', 'field': field},
            'requestedValue': value, 'unit': unit, 'matchMode': mode}


def question(text, claims):
    return {'kind': 'clarification', 'reason': 'capability_limit', 'claims': claims,
            'question': {'text': text, 'field': 'tableStyle', 'questionId': 'q-style', 'options': [
                {'value': 'continue', 'label': '预览后决定'}, {'value': 'modify', 'label': '修改要求'}]}}


@pytest.mark.parametrize('width,size', [(24, 6), (28, 8)])
@pytest.mark.parametrize('mode,color', [('reference', '边框色参考 #7894AA'),
                                       ('exact', '边框必须精确为 #7894AA'),
                                       ('reference', '边框色参考 #7894AA，但已接受默认边框')])
def test_mixed_capability_claims(width, size, mode, color, tmp_path, monkeypatch):
    from app.services.clarification_gate import ClarificationGate

    w, s = f'色块列宽约 {width}px', f'色块尺寸约 {size}px'
    gate = ClarificationGate('。'.join([w, s, color]), {}, {})
    # （20261226 交接）边框色主张改用合法位置 borderStyle.color：能力
    # supported（不再 limited）——mixed 第 1 轮仍被退回（supported 非 exact
    # 的「都不支持」是错误能力结论），corrected 以 exact+strengthQuote 作
    # 精确确认后放行。
    claims = [claim('columns[].width', width, 'px', w, 'approximate', 'width'),
              claim('columns[].swatch.size', size, 'px', s, 'approximate', 'size'),
              claim('borderStyle.color', '#7894AA', 'color', color, mode, 'border')]
    mixed = question('列宽、色块尺寸及边框色都不支持，是否放弃？', claims)
    mixed['question']['options'][0]['label'] = f'接受固定 {size}px 色块'
    facts = gate.check(mixed)['facts']
    assert [(x['claimId'], x['status']) for x in facts] == [
        ('width', 'supported'), ('size', 'supported'), ('border', 'supported')]
    assert (facts[0]['min'], facts[0]['max'], facts[1]['min'], facts[1]['max']) == (16, 600, 2, 24)
    corrected = question('仅讨论边框色，是否预览主题边框？', claims[-1:])
    smuggled = deepcopy(corrected)
    smuggled['question']['options'][0] = mixed['question']['options'][0]
    assert gate.check(smuggled) is not None
    assert gate.check({'kind': 'clarification', 'question': smuggled['question']}) is not None
    for quote in ('用户并未这样说', '#7894AA'):
        wrong = deepcopy(corrected)
        wrong['claims'][0]['source']['quote'] = quote
        assert gate.check(wrong) is not None
    if mode == 'reference':
        wrong = deepcopy(corrected)
        wrong['claims'][0]['matchMode'] = 'exact'
        wrong['claims'][0]['source']['strengthQuote'] = color
        assert gate.check(wrong) is not None and gate.check(wrong) is not None

    # Positive and negative controls at the same public field-query/decision seam.
    for strength in ('approximate', 'exact'):
        source = ('希望接近 25px' if strength == 'approximate' else '必须精确为 25px')
        oversized = claim('columns[].swatch.size', 25, 'px', source, strength, 'oversize')
        if strength == 'exact':
            oversized['source']['strengthQuote'] = '必须精确'
        probe = ClarificationGate(source, {}, {})
        msg = question('是否调整这项要求？', [oversized])
        fact, = probe.check(msg)['facts']
        assert (fact['status'], fact['max'], fact['matchMode']) == ('limited', 24, strength)
        assert probe.check(msg) is None and oversized['requestedValue'] == 25
    other = claim('custom.overflow', 'clip', '', '溢出时使用 clip', 'reference', 'overflow')
    other['target'] = {'componentType': 'custom', 'field': 'custom.overflow'}
    probe = ClarificationGate('溢出时使用 clip', {}, {})
    msg = question('这项无法实现？', [other])
    assert probe.check(msg)['facts'][0]['status'] == 'supported' and probe.check(msg) is not None

    from fastapi.testclient import TestClient
    from app.config import Settings, get_settings
    from app.fake_model import FakeModelClient
    from app.model_client import ModelTurn
    from app.services import clock
    from app.storage.sqlite_store import Store
    from tests.api_helpers import stream_chat
    from tests.test_react_workflow import react_template

    text = '。'.join([w, s, color])
    db = tmp_path / 'replay.db'
    for key, value in {'AGENT_IMPL': 'fake', 'REPORT_TEST_SUPPORT': '1', 'REPORT_SESSION_DB_PATH': db,
                       'REPORT_LOG_DIR': tmp_path / 'logs', 'REPORT_RENDER_ARTIFACT_DIR': tmp_path / 'render',
                       'REPORT_ENV_FILE': tmp_path / 'no.env'}.items():
        monkeypatch.setenv(key, str(value))
    mixed['conditionsPatch'] = {'userApproved': True}
    corrected['question']['options'] = [{'value': 'preview', 'label': '只预览主题边框'},
                                        {'value': 'revise', 'label': '调整边框色要求'}]
    claims[-1]['matchMode'] = 'exact'
    claims[-1]['source']['strengthQuote'] = '必须精确'
    accepted = '已接受默认边框' in color
    turns = []

    async def model(self, messages, **kwargs):
        msg = json.loads(messages[-1]['content'])
        turns.append(msg['kind'])
        if turns == ['component_design']:
            assert msg['userText'] == text
            out = mixed
            await kwargs['on_delta']('content', mixed['question']['text'])
        else:
            assert turns == ['component_design', 'clarification_feedback']
            assert messages[-1]['role'] == 'user' and 'tool_call_id' not in messages[-1]
            wf, sf, bf = msg['facts']
            assert (wf['claimId'], wf['status'], wf['min'], wf['max']) == ('width', 'supported', 16, 600)
            assert (sf['claimId'], sf['status'], sf['min'], sf['max']) == ('size', 'supported', 2, 24)
            assert (bf['claimId'], bf['status'], bf['sourceContext']) == ('border', 'supported', color)
            # 用户已选定表示（accepted）或要求为参考语气（supported 能力下
            # 可直接实现）→ 直接 reply 完成；exact 确认型澄清才问用户。
            out = ({'kind': 'reply', 'reply': '保留宽度和色块尺寸，沿用已确认的边框。'}
                   if accepted or mode == 'reference' else corrected)
        return ModelTurn(content=json.dumps(out, ensure_ascii=False))

    monkeypatch.setattr(FakeModelClient, 'call_turn', model)
    get_settings.cache_clear()
    try:
        from app.main import create_app
        template = react_template()
        with closing(Store(db)) as store:
            store.create_report('c2', 'C2', 'tester', template, clock.iso(clock.now()))
            with TestClient(create_app(settings=Settings(), store=store)) as client:
                http, events = stream_chat(client, 'c2', text, 'comp-a', 'mixed')
            assert http == 200 and store.get_report('c2')['current_version'] == 1
            assert store.get_definition('c2') == template
    finally:
        get_settings.cache_clear()
    assert turns == ['component_design', 'clarification_feedback']
    result, = [e['data']['result'] for e in events if 'result' in e['data']]
    assert mixed['question']['text'] not in json.dumps(events, ensure_ascii=False)
    # exact=确认型澄清（WAITING）；reference=能力可满足直接完成（COMPLETED）
    final_q = None if (accepted or mode == 'reference') else corrected['question']
    assert result.get('question') == final_q
    with closing(sqlite3.connect(db)) as reader:
        row, = reader.execute('select request_id,status,question_text,conditions_json from design_requests')
        assert row[:3] == (result['requestId'],
                           'WAITING_CLARIFICATION' if final_q else 'COMPLETED',
                           final_q and final_q['text'])
        assert 'userApproved' not in json.loads(row[3])
        assert reader.execute('select count(*) from proposal_revisions').fetchone() == (0,)
        assert all(mixed['question']['text'] not in p for p, in reader.execute('select payload from messages'))
    print(f'C2 request={row[0]} width={width} size={size} {mode=} {accepted=} '
          f'feedback=width:supported,size:supported,border:limited turns={len(turns)} '
          f'status={row[1]} trial=0 review=0 revisions=0 version=1->1')
