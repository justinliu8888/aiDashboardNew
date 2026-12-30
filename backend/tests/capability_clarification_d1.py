"""D1: compare the public stream, actual model invocations and committed SQLite state."""
from contextlib import closing
import json
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.fake_model import FakeModelClient
from app.model_client import DesignModelTimeoutError, ModelToolCall, ModelTurn
from app.services import clock
from app.services.execution_guard import ExecutionGuard
from app.services.preview_renderer import render_failure
from app.storage.sqlite_store import Store
from tests.api_helpers import stream_chat
from tests.capability_clarification_c2 import claim, question
from tests.test_display_review import (RING_TEXT, _SkippedRenderer, _candidate_output,
                                       _ring_candidate, report_template)


@pytest.mark.parametrize('case,expected,calls', [
    ('legacy', 'WAITING_CLARIFICATION', 1), ('target', 'WAITING_CLARIFICATION', 1),
    ('limit', 'WAITING_CLARIFICATION', 2), ('repeated', 'BUDGET_EXHAUSTED', 3),
    ('budget', 'BUDGET_EXHAUSTED', 1), ('expired', 'DEADLINE_TIMEOUT', 0),
    ('short', 'WAITING_CLARIFICATION', 2), ('review_deadline', 'DEADLINE_TIMEOUT', 1),
    ('model_timeout', 'MODEL_TIMEOUT', 1), ('render_timeout', 'RENDER_TIMEOUT', 1),
    ('stopped', 'STOPPED_BY_USER', 1), ('superseded', 'EXECUTION_SUPERSEDED', 1),
    ('tool', 'WAITING_CLARIFICATION', 2),
])
def test_clarification_scope_and_deadline(tmp_path, monkeypatch, case, expected, calls):
    db = tmp_path / 'd1.db'
    for key, value in {'REPORT_SESSION_DB_PATH': db, 'REPORT_LOG_DIR': tmp_path / 'logs',
                       'REPORT_RENDER_ARTIFACT_DIR': tmp_path / 'render', 'AGENT_IMPL': 'fake',
                       'REPORT_TEST_SUPPORT': '1', 'REPORT_ENV_FILE': tmp_path / 'no.env'}.items():
        monkeypatch.setenv(key, str(value))
    from app.main import create_app

    settings = Settings()
    ticks = [100.0]
    monkeypatch.setattr(clock, 'monotonic', lambda: ticks[0], raising=False)
    seed = True
    seen = []
    next_owner = []
    original_call = FakeModelClient.call_turn
    width = '列宽约 24px'
    color = '边框必须精确为 #7894AA'
    text = {'limit': color, 'review_deadline': RING_TEXT, 'render_timeout': RING_TEXT,
            'target': '选择要调整的目标', 'legacy': '请调整展示'}.get(case, width)
    probe = claim('columns[].width', 24, 'px', width, 'approximate', 'width')
    if case == 'limit':
        probe = claim('borderStyle.color', '#7894AA', 'color', color, 'exact', 'border')
        probe['source']['strengthQuote'] = '必须精确'
    # （20261226 交接）目标选择须用真实组件 ID 选项 + reason=target_selection
    # （_proven_target_selection 核验），placeholder 值不再放行。
    ordinary = {'kind': 'clarification', 'reason': 'target_selection',
                'question': {'questionId': 'q-d1', 'field': 'choice',
                             'text': '调整哪项？',
                             'options': [{'value': 'comp-a', 'label': '状态概览'},
                                         {'value': 'comp-b', 'label': '对照B'}]}}
    if case == 'target':
        ordinary.update(reason='target_selection')
        ordinary['question']['field'] = 'target'

    class Renderer(_SkippedRenderer):
        async def render(self, *args, **kwargs):
            if not seed and case == 'review_deadline':
                ticks[0] = 110.0
            if not seed and case == 'render_timeout':
                raise render_failure(TimeoutError(), time.monotonic(), 'worker')
            return await super().render(*args, **kwargs)

    async def model(self, messages, **kwargs):
        if seed:
            if len(messages) == 2:
                return ModelTurn(content=_candidate_output(_ring_candidate()))
            return await original_call(self, messages, **kwargs)
        latest = json.loads(messages[-1]['content'])
        seen.append((latest, kwargs['timeout']))
        import json as _dj
        print('DBG-TURN', len(seen), 'lastKind=', _dj.dumps(latest, ensure_ascii=False)[:150])
        ticks[0] += 0.125 if len(seen) == 1 else 0
        if case in ('review_deadline', 'render_timeout'):
            return ModelTurn(content=_candidate_output({**_ring_candidate(), 'title': '调整后'}))
        if case == 'model_timeout':
            raise DesignModelTimeoutError('模型生成超时')
        if case in ('stopped', 'superseded') and len(seen) == 1:
            rid = store.processing_requests()[0]['request_id']
            if case == 'stopped':
                store.set_request_stop_requested(rid, clock.iso(clock.now()))
            else:
                next_owner.append(ExecutionGuard(store).claim(rid))
        if case == 'tool' and len(seen) == 1:
            return ModelTurn(content='', tool_calls=[ModelToolCall(id='call-d1', name='trial_component_change', arguments='{')])
        if case == 'short' and len(seen) == 1:
            ticks[0] = 109.99975
            out = {'kind': 'clarification', 'question': {'text': '待补充依据'}}
        elif case in ('repeated', 'budget', 'limit'):
            out = question('是否调整这一项？', [probe])
        else:
            out = ordinary
        return ModelTurn(content=json.dumps(out, ensure_ascii=False))

    def protected(reader):
        return [reader.execute('SELECT * FROM ' + table).fetchall() for table in (
            'report_versions', 'proposals', 'proposal_revisions', 'supply_records')] + [reader.execute(
                'SELECT * FROM memory_snapshots WHERE request_id=?', (seed_id,)).fetchall()]

    monkeypatch.setattr(FakeModelClient, 'call_turn', model)
    with closing(Store(db)) as store, closing(sqlite3.connect(db)) as reader:
        template = report_template()
        template['sections'][0] = {**_ring_candidate(), 'title': '修改前'}
        store.create_report('d1', 'D1', 'tester', template, clock.iso(clock.now()))
        with TestClient(create_app(settings=settings, store=store, renderer=Renderer())) as client:
            _, seed_events = stream_chat(client, 'd1', RING_TEXT, 'comp-a', 'seed')
            seeded, = [e['data']['result'] for e in seed_events if 'result' in e['data']]
            old, seed_id = seeded['proposal'], seeded['requestId']
            assert old['proposalRevision'] == 1
            before = protected(reader)
            assert all(before)
            seed = False
            settings.round_deadline_seconds = 0 if case == 'expired' else 10
            settings.round_model_budget = 1 if case == 'budget' else 3
            http, events = stream_chat(client, 'd1', text, 'comp-a', case)
        assert http == 200 and before == protected(reader)
        assert store.get_report('d1')['current_version'] == 1 and store.get_definition('d1') == template
        rid, tid = reader.execute('SELECT request_id,trace_id FROM trace_runs WHERE client_message_id=?', (case,)).fetchone()
        traces = store.list_trace_events(tid)
        result = next((e['data']['result'] for e in events if 'result' in e['data']), {})
        terminal = (result.get('failure') or {}).get('code') or result.get('status') or next(
            (e['data'].get('code') for e in events if e['data'].get('code')), None)
        assert (terminal, len(seen)) == (expected, calls)
        row = store.get_request(rid)
        if case == 'superseded':
            assert row['execution_token'] == next_owner[0]['token'] and row['status'] == 'PROCESSING'
        else:
            assert not row['execution_token'] and row['status'] == result['status']
        if expected == 'WAITING_CLARIFICATION':
            assert row['question_text'] == result['question']['text']
            assert sum(1 for e in events if (e['data'].get('result') or {}).get('question')) == 1
        if case in ('limit', 'repeated'):
            # （20261226 交接）limit 场景主张已迁到 borderStyle.color（supported）：
            assert all(m['facts'][0]['status'] == 'supported' for m, _ in seen[1:])
        if case == 'short':
            assert 0 < seen[1][1] < 0.001
        stages = [e['stage'] for e in traces]
        if case == 'review_deadline':
            assert 'review_pending' in stages and 'review_accepted' not in stages
        finishes = [e for e in traces if e['stage'] == 'model_finished' and (e['meta'] or {}).get('modelCallIndex')]
        assert len(finishes) == calls
        if calls:
            assert finishes[0]['duration_ms'] == (10000 if case == 'short' else 125)
            assert all(e['meta']['remainingMs'] >= 0 and e['meta']['modelCallsRemaining'] >= 0 for e in finishes)
        checks = [e['meta'] for e in traces if e['stage'] == 'clarification_checked']
        if case in ('limit', 'repeated', 'budget'):
            # （20261226 交接）：limit 主张迁到 borderStyle.color → supported
            assert checks[0]['claimResults'] == ['supported']
            assert checks[0]['decision'] == 'correct' and checks[0]['ruleVersion']
            assert sum(e['stage'] == 'clarification_feedback_sent' and e['meta']['returnedToModel']
                       for e in traces) == len(seen) - 1
        if case == 'tool':
            assert seen[-1][0]['error'] == 'INVALID_ARGUMENTS'
            assert any(e['stage'] == 'tool_finished' and e['meta']['errorCode'] == 'INVALID_ARGUMENTS'
                       and e['meta']['toolCallId'] == 'call-d1' for e in traces)
        assert ('waiting_clarification' if expected == 'WAITING_CLARIFICATION' else
                'execution_superseded' if case == 'superseded' else 'stopped' if case == 'stopped' else
                'round_failed') in stages
        if expected == 'DEADLINE_TIMEOUT':
            assert any(e['stage'] == 'round_failed' and e['meta']['remainingMs'] == 0 for e in traces)
        seed_trace = store.list_trace_events(seeded['traceId'])
        assert any(e['stage'] == 'result_persisted' and e['meta']['proposalRevision'] == 1 for e in seed_trace)
        assert {'review_pending', 'review_accepted'} <= {e['stage'] for e in seed_trace}
        artifact = dict(case=case, requestId=rid, traceId=tid, input=text, status=terminal, oldDraft=old,
                        calls=calls, feedback=[m.get('kind', m.get('error')) for m, _ in seen[1:]],
                        remainingAtCall=[t for _, t in seen], version=[1, 1], revisions=[1, 1],
                        seedTraceId=seeded['traceId'], events=traces)
        (tmp_path / 'evidence.json').write_text(json.dumps(artifact, ensure_ascii=False, indent=2))
        print(f'D1 {case} {terminal} calls={calls} trace={tid} draft={old["proposalId"]}/1 v1->1')
