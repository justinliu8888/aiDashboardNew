import json
import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.fake_model import FakeModelClient
from app.services import clock
from app.storage.sqlite_store import Store
from tests.api_helpers import stream_chat
from tests.capability_clarification_helpers import IncidentModel, incident
from tests.capability_clarification_c2 import test_mixed_capability_claims
from tests.capability_clarification_c3 import test_supported_claim_recovers_to_draft
from tests.capability_clarification_d1 import test_clarification_scope_and_deadline
from tests.test_display_review import display_render_service
from tests.capability_contract_parity import test_capability_contract_parity


def test_incident_first_turn(tmp_path, monkeypatch):
    text, question, template, target, version = incident()
    model = IncidentModel(text, question)
    db = tmp_path / 'incident.db'
    for key, value in {'REPORT_SESSION_DB_PATH': db, 'REPORT_LOG_DIR': tmp_path / 'logs',
                       'REPORT_RENDER_ARTIFACT_DIR': tmp_path / 'render', 'AGENT_IMPL': 'fake',
                       'REPORT_TEST_SUPPORT': '1', 'REPORT_ENV_FILE': tmp_path / 'no.env'}.items():
        monkeypatch.setenv(key, str(value))
    get_settings.cache_clear()
    try:
        from app.main import create_app
        monkeypatch.setattr(FakeModelClient, 'call_turn', model.call_turn)
        report = 'incident-replay'
        now = clock.iso(clock.now())
        with closing(Store(db)) as store:
            store.create_report(report, 'Replay', 'tester', template, now)
            for previous in range(1, version):
                store.commit_version(report, template, 'fixture', 'fixture', now, previous)
            with TestClient(create_app(settings=Settings(), store=store)) as client:
                http, events = stream_chat(client, report, text, target, 'incident-first-turn')
            assert http == 200
            assert store.get_report(report)['current_version'] == version
            assert store.get_definition(report) == template
    finally:
        get_settings.cache_clear()

    assert model.context['userText'] == text
    assert (model.context['targetId'], model.context['baseVersion']) == (target, version)
    finals = [e['data']['result'] for e in events if 'result' in e['data']]
    with closing(sqlite3.connect(db)) as reader:
        (request_id, status, saved), = reader.execute(
            'SELECT request_id, status, question_text FROM design_requests').fetchall()
        payloads = [json.loads(p) for p, in reader.execute(
            "SELECT payload FROM messages WHERE role='agent' AND request_id=?", (request_id,))]
        revisions, = reader.execute('SELECT count(*) FROM proposal_revisions').fetchone()

    sse_old = any(r.get('question') == question for r in finals)
    db_old = saved == question['text'] or any(p.get('question') == question for p in payloads)
    assert not (sse_old or db_old), (
        f'旧格式错误问题直接转发：SSE={sse_old}, SQLite={db_old}, status={status}, '
        f'model_calls={model.calls}, revisions={revisions}, base=v{version}')
    assert model.steps == ['legacy', 'claims', 'corrected']
    # （20261226 交接）borderStyle.color 支持后：参考色要求直接实现，
    # 终态 COMPLETED、零修订、旧错误问题不落库。
    assert status == 'COMPLETED' and revisions == 0
    assert not saved and not [p for p in payloads if p.get('question')],         '澄清问题不得落库'
    assert finals and finals[0].get('reply')
    assert finals[0]['requestId'] == request_id
