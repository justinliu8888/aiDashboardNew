import asyncio
import time

import pytest

from app.services.preview_renderer import PreviewRenderer, render_failure
from tests.test_component222_ring_closure import _business_terminal, g3_stream  # noqa: F401
from tests.test_display_review import _candidate_output, _ring_candidate


@pytest.mark.parametrize('via_tool', [True, False], ids=['tool', 'direct'])
def test_render_timeout_single_terminal(g3_stream, monkeypatch, via_tool):
    send, tool, fake, store, http = g3_stream
    injected = []

    async def timeout(*args, **kwargs):
        injected.append('launch')
        raise render_failure(asyncio.TimeoutError(), time.monotonic(), 'launch')

    monkeypatch.setattr(PreviewRenderer, 'render', timeout)
    fake.scripted_turns.append(tool() if via_tool else {'content': _candidate_output(_ring_candidate())})
    events = send('render-timeout')
    terminal = _business_terminal(events, 'final', closing_stage='failed')
    rid, sid, tid = (terminal[k] for k in ('requestId', 'sessionId', 'traceId'))
    result = terminal['data']['result']
    assert injected == ['launch']
    assert (result['requestId'], result['status'], result['failure']['code']) == (rid, 'FAILED', 'RENDER_TIMEOUT')
    saved = store.find_message_by_client_id(sid, 'render-timeout')['payload']['response']
    assert saved['failure'] == result['failure']
    trace = http.api('GET', f'/api/traces/{tid}?user=tester').raise_for_status().json()
    assert (trace['run']['request_id'], trace['run']['error_code']) == (rid, 'RENDER_TIMEOUT')
    assert [row['stage'] for row in trace['events'] if row['stage'] in {
        'render_failed', 'round_failed', 'failed', 'execution_superseded',
    }] == ['render_failed', 'round_failed', 'failed']
    request = store.get_request(rid)
    assert (request['status'], request['execution_token'], request['lease_expires_at']) == ('FAILED', '', None)
    assert store.conn.execute('SELECT count(*) FROM proposal_revisions WHERE request_id=?', (rid,)).fetchone()[0] == 0
