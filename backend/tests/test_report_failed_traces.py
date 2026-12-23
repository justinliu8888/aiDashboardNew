import sqlite3

from tests.api_helpers import browser_template, build_api


def create_report(client):
    response = client.post('/api/reports', json={'name': 'trace test', 'template': browser_template()})
    response.raise_for_status()
    return response.json()['reportId']


def test_recent_failures_are_scoped_limited_and_minimal(tmp_path, monkeypatch):
    env = build_api(tmp_path, monkeypatch)
    report = create_report(env.client)
    other = create_report(env.client)
    path = f'/api/reports/{report}/traces/failed'
    for trace, owner, rid, status, second in [
        ('old', 'tester', report, 'failed', 1),
        ('new', 'tester', report, 'failed', 4),
        ('middle', 'tester', report, 'failed', 3),
        ('foreign-user', 'else', report, 'failed', 8),
        ('foreign-report', 'tester', other, 'failed', 9),
        ('ok', 'tester', report, 'completed', 7),
        ('unbound', 'tester', None, 'failed', 6),
    ]:
        env.store.insert_trace_run(dict(trace_id=trace, user_id=owner, report_id=rid,
                                        operation='component_chat', status=status,
                                        started_at='2026-12-01T00:00:00Z',
                                        finished_at=f'2026-12-01T00:00:0{second}Z',
                                        summary='private log', error_message='private reason'))
    response = env.client.get(path, params={'limit': 2})
    assert response.status_code == 200
    assert response.json() == {'traces': [
        {'traceId': 'new', 'finishedAt': '2026-12-01T00:00:04Z'},
        {'traceId': 'middle', 'finishedAt': '2026-12-01T00:00:03Z'},
    ]}


def test_reads_and_rejections_do_not_write(tmp_path, monkeypatch):
    env = build_api(tmp_path, monkeypatch)
    report = create_report(env.client)
    path = f'/api/reports/{report}/traces/failed'
    with sqlite3.connect(env.settings.session_db_path) as observer:
        def version():
            return observer.execute('PRAGMA data_version').fetchone()[0]

        before = version()
        for _ in range(2):
            assert env.client.get(path).json() == {'traces': []}
        for url, params, status, code in [
            (path, {'user': 'other'}, 403, 'REPORT_FORBIDDEN'),
            (path, {'user': ' '}, 401, 'ACTOR_REQUIRED'),
            ('/api/reports/requests/traces/failed', {}, 404, 'REPORT_NOT_FOUND'),
            (path, {'limit': 0}, 422, 'VALIDATION_ERROR'),
            (path, {'limit': 51}, 422, 'VALIDATION_ERROR'),
            (path, {'limit': 'all'}, 422, 'VALIDATION_ERROR'),
        ]:
            response = env.client.get(url, params=params)
            assert (response.status_code, response.json()['code']) == (status, code)
        assert version() == before


def test_production_without_identity_adapter_fails_closed(tmp_path, monkeypatch):
    env = build_api(tmp_path, monkeypatch, REPORT_IDENTITY_MODE='production')
    response = env.client.get('/api/reports/missing/traces/failed?user=tester')
    assert response.status_code == 501
    assert response.json()['code'] == 'ACTOR_NOT_CONFIGURED'
