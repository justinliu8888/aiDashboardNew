"""Controlled G2 driver. The only product substitution is the model client."""
import copy
import hashlib
import http.client
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit
from contextlib import closing, contextmanager
from pathlib import Path

import uvicorn

from scripts import replay_component_generation as replay
from tests.test_component222_browser_probe import FRONTEND, SOURCE, candidate
from tests.test_display_review import make_settings


TRACE = 'trace-5ac6e51fd864458e'
FIX = 'displayDataPlan.outputs[0].op'


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def cli(work, command, *args):
    proc = subprocess.run([sys.executable, '-B', replay.__file__, command, '--work', str(work), *map(str, args)],
                          capture_output=True, text=True, timeout=180)
    (work / f'{command}.log').write_text(proc.stdout + proc.stderr, encoding='utf-8')
    (work / f'{command}.exit').write_text(f'{proc.returncode}\n')
    assert proc.returncode == 0, proc.stdout + proc.stderr


@contextmanager
def service(work, model, monkeypatch):
    from app import main
    from app.storage.sqlite_store import Store

    build = main.build_agent

    def build_controlled(*args, **kwargs):
        workspace, guard, agent = build(*args, **kwargs)
        agent.swap_model_client(model)
        return workspace, guard, agent

    monkeypatch.setattr(main, 'build_agent', build_controlled)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        settings = make_settings(work, port, session_db_path=work / 'isolated.db', log_dir=work / 'logs',
                                 round_model_budget=8, render_timeout_seconds=45)
        assert settings.agent_impl == 'fake' and not settings.real_model_mode and not settings.llm_api_key
        store = Store(settings.session_db_path)
        try:
            server = uvicorn.Server(uvicorn.Config(main.create_app(settings=settings, store=store),
                                                   log_level='error', access_log=False))
            thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 15
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(.02)
                assert server.started, 'isolated SSE service did not start'
                yield f'http://127.0.0.1:{port}/'
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                assert not thread.is_alive(), 'isolated SSE service did not stop'
        finally:
            store.close()


def run_end_to_end(tmp_path, monkeypatch, client_type):
    evidence = Path(os.environ.get('DISPLAY_TEST_EVIDENCE') or tmp_path / 'browser').resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    work = evidence / 'replay'
    work.mkdir()
    for name, val in {'AGENT_IMPL': 'fake', 'REPORT_TEST_SUPPORT': '1', 'REPORT_IDENTITY_MODE': 'demo',
                      'REPORT_ENV_FILE': str(work / 'no.env'), 'REPORT_SESSION_DB_PATH': str(work / 'isolated.db'),
                      'REPORT_LOG_DIR': str(work / 'logs'), 'REPORT_RENDER_ARTIFACT_DIR': str(work / 'render')}.items():
        monkeypatch.setenv(name, val)
    monkeypatch.delenv('REPORT_LLM_API_KEY', raising=False)
    monkeypatch.delenv('REPORT_RENDER_BASE_URL', raising=False)
    source_sha = digest(SOURCE)
    sample = replay._read_source(str(SOURCE), TRACE)
    text = sample['text']
    expected = replay._source_oracle(text, frozen=True)
    cli(work, 'prepare', '--source', SOURCE, '--trace', TRACE)
    prepare = json.loads((work / 'prepare.json').read_text())
    report, target = prepare['reportId'], prepare['targetId']
    definition = json.loads(sample['definition_json'])
    baseline = next(sec for sec in definition['sections'] if sec['id'] == target)
    component, sources = candidate(expected['rows'], renamed=True)
    component.update(id=target, title=baseline['title'], layout=baseline['layout'])
    component.pop('itemPadding')
    for slot, shape in zip(component['dataSlots'], ('pie', 'pie', 'metric'), strict=True):
        numeric = slot['valueType'] == 'number'
        slot.update(label=slot['id'], shape=shape, description='', required=True, persisted=True,
                    format='integer' if numeric else 'text', precision=0, unit='')
    del component['displayDataPlan']['datasets'][0]['fields']['distractor']
    component['displayDataPlan']['outputs'][0]['fields'].remove('distractor')
    for row in sources['facts']:
        del row['distractor']
    bad = copy.deepcopy(component)
    del bad['displayDataPlan']['outputs'][0]['op']
    quote = '中心总数随实际统计数据动态更新。'
    assert quote in text
    args = {'componentAfter': bad, 'supply': {'examples': sources, 'exampleRefs': {
        'facts': {'messageId': 'current', 'quote': '正常：74 个'}}}, 'requirements': [
        {'id': 'req-total', 'source': {'quote': quote}, 'target': {'path': '$'},
         'expect': {'type': 'derived', 'value': 95}, 'evidence': 'render', 'mandatory': True}]}
    save(work / 'initial-tool-arguments.json', args)

    class Script(client_type):
        async def call_turn(self, messages, **kwargs):
            turn_index = len(self.received_turns)
            if turn_index == 1:
                feedback, = [json.loads(m['content']) for m in messages if m.get('tool_call_id') == 'g2-invalid']
                save(work / 'repair-feedback.json', feedback)
                assert feedback['code'] == 'CANDIDATE_INVALID'
                assert feedback['repairable']['paths'] == [FIX]
            elif turn_index == 2:
                repaired, = [json.loads(m['content']) for m in messages if m.get('tool_call_id') == 'g2-repair']
                save(work / 'repair-result.json', repaired)
                review, = [json.loads(m['content']) for m in messages if m['role'] == 'user' and
                           m['content'].startswith('{"role": "review-request"')]
                save(work / 'review-request.json', review)
                assert review['reviewId']
            else:
                assert turn_index == 0, 'unexpected extra model call'
            return await super().call_turn(messages, **kwargs)

    model = Script()
    model.scripted_turns.extend([
        {'tool_calls': [{'id': 'g2-invalid', 'name': 'trial_component_change', 'arguments': args}]},
        {'tool_calls': [{'id': 'g2-repair', 'name': 'trial_component_change', 'arguments': {
            'attemptId': 'ATT-PLACEHOLDER', 'repairs': [{'path': FIX, 'value': 'project'}]}}]},
        {'content': json.dumps({'kind': 'review', 'reviewId': 'PLACEHOLDER', 'findings': [
            {'requirementId': 'req-total', 'met': True, 'evidence': '95'}],
            'omissions': []})}])

    db_path = work / 'isolated.db'
    mid = f'g2-{uuid.uuid4().hex}'
    with service(work, model, monkeypatch) as base:
        address = urlsplit(base)
        with closing(http.client.HTTPConnection(address.hostname, address.port, timeout=90)) as conn:
            conn.request('POST', f'/api/reports/{report}/component/chat/stream?user=tester',
                         body=json.dumps({'message': text, 'targetId': target, 'clientMessageId': mid}),
                         headers={'Content-Type': 'application/json'})
            with conn.getresponse() as response:
                timeline = replay.read_sse(response, response.status, response.getheader('Content-Type'),
                                           mid, report, target, prepare['baseVersion'])
        save(work / 'sse-timeline.json', timeline)
        assert timeline['problems'] == [], timeline['problems']
        events = timeline['events']
        terminal, = [e for e in events if e['event'] in {'final', 'error'}]
        final = terminal
        assert terminal['event'] == 'final' and final['data']['result']['status'] == 'COMPLETED', final
        stages = [e['data']['stage'] for e in events if e['event'] == 'stage']
        ordered = ('tool_finished', 'trial_render_checked', 'review_pending', 'review_accepted', 'completed')
        positions = [stages.index(stage) for stage in ordered]
        assert positions == sorted(set(positions)), stages
        assert len(model.received_turns) == 3 and not model.scripted_turns
        result = final['data']['result']
        proposal = result['proposal']
        outcome = {'status': result['status'], 'proposal': proposal, 'failure': result.get('failure'),
                   'httpStatus': timeline['httpStatus'], 'events': len(events)}
        save(work / 'run-result.json', outcome)
        with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
            problems, protocol_audit = replay.audit_sse_sqlite(db, timeline, report, target, prepare['baseVersion'])
            assert problems == [], problems
            save(work / 'sse-sqlite-audit.json', protocol_audit)
            identity, stored_text, saved, payload, supply, provenance = replay._replay_subject(db, work)
            assert stored_text == text and all(identity[k] == final[k] for k in ('requestId', 'traceId'))
            assert db.execute('SELECT status FROM design_requests').fetchall() == [('COMPLETED',)]
            assert db.execute('SELECT revision, status FROM proposal_revisions').fetchall() == [(1, 'WAITING_CONFIRMATION')]
            receipt_json, = db.execute('SELECT trial_receipt_json FROM proposal_revisions').fetchone()
        receipt = json.loads(receipt_json)
        review = json.loads((work / 'review-request.json').read_text())
        feedback = json.loads((work / 'repair-feedback.json').read_text())
        assert receipt['reviewProof']['reviewId'] == review['reviewId']
        assert saved['displayDataPlan'] == component['displayDataPlan']
        for key in ('custom', 'slotReferences'):
            assert saved[key] == component[key], key
        lineage = replay._display_lineage(saved)
        # CLI matches the model's submitted source to provenance, input identity and all persisted outputs.
        save(work / 'verified-sources.json', {'identity': identity, 'sources': sources})
        inputs = replay._verified_source_inputs(work, identity, provenance, lineage, supply)
        save(work / 'stored-candidate.json', saved)
        save(work / 'stored-supply.json', supply)
        save(work / 'stored-receipt.json', receipt)
        ui_input = {'baseUrl': base, 'reportId': report, 'targetId': target, 'proposalId': identity['proposalId'],
                    'version': prepare['baseVersion'], 'revision': identity['proposalRevision'],
                    'view': replay._g7_probe_input(base, payload, saved, expected, lineage)['view']}
        save(work / 'workbench-input.json', ui_input)
        proc = subprocess.run(['node', str(FRONTEND / '验证/component222-workbench.cjs'),
                               str(work / 'workbench-input.json'), str(work)],
                              capture_output=True, text=True, timeout=100)
        (work / 'workbench.log').write_text(proc.stdout + proc.stderr or f'exit={proc.returncode}\n')
        assert proc.returncode == 0, proc.stderr
        previews = json.loads((work / 'workbench-previews.json').read_text())
        assert len(previews) == 3 and all(p == previews[0] for p in previews)
        preview = previews[-1]
        assert preview['verification']['status'] == 'rendered' and preview['verification']['verified'] is True
        assert preview['previewPayload'] == payload and preview['trialReceipt']['proof'] == receipt['proof']
        save(work / 'preview-result.json', preview)
        save(work / 'reopen-payload.json', {'targetId': target, 'template': preview['previewPayload']})
        outcome['chromeEvidence'] = replay._g7_chrome_probe(base, preview['previewPayload'], saved, expected,
                                                           lineage, work / 'g7-reopen', FRONTEND)
        save(work / 'run-result.json', outcome)

    snapshot = tmp_path / 'snapshot.db'
    cli(work, 'archive', '--out', snapshot)
    snapshot_sha = digest(snapshot)
    cli(work, 'check', '--offline', '--snapshot', snapshot)
    counter = work / 'counterfactual'
    cli(work, 'counterfactual', '--offline', '--snapshot', snapshot, '--out', counter)
    assert digest(snapshot) == snapshot_sha and digest(SOURCE) == source_sha
    with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro', uri=True)) as db:
        version, final_definition = db.execute('SELECT r.current_version,v.definition_json FROM reports r'
            ' JOIN report_versions v ON v.report_id=r.report_id AND v.version=r.current_version'
            ' WHERE r.report_id=?', (report,)).fetchone()
        assert version == 8 and json.loads(final_definition) == definition
        assert db.execute('SELECT count(*) FROM report_versions WHERE report_id=?', (report,)).fetchone() == (8,)
        assert db.execute('SELECT revision, status FROM proposal_revisions').fetchall() == [(1, 'WAITING_CONFIRMATION')]
    # Publish a byte-identical archive without copying SQLite's reader sidecars.
    evidence_snapshot = work / 'snapshot.db'
    with evidence_snapshot.open('xb') as archive:
        archive.write(snapshot.read_bytes())
    assert digest(evidence_snapshot) == snapshot_sha
    changed = json.loads((counter / 'counterfactual-checks.json').read_text())
    assert changed['ok'] is True and changed['identity'] == identity
    source_rows = inputs[lineage['dataset']]
    amount, label = lineage['amount'], lineage['label']
    assert changed['baseline'] == source_rows
    assert changed['counter'] == [{**r, amount: 75} if r[label] == '正常' else r for r in source_rows]

    def facts(folder, source_rows, name):
        result = json.loads((folder / 'result.json').read_text())
        observed = result['facts']
        assert result['checks'] and all(v is True for v in result['checks'].values())
        shot = f'{name}.png'
        (evidence / shot).write_bytes((folder / 'rest.png').read_bytes())
        return {'sourceValues': [r[amount] for r in source_rows],
                'rings': [[d['value'] for d in s['items']] for s in observed['series']],
                'centerTotal': int(observed['centerText'][0]['text']),
                'sideTotal': int(observed['heading']['text'].split('：')[-1]),
                'hoverCount': len(result['hover']['items']), 'hoverRestored': result['checks']['TOOLTIP_EXIT'],
                'screenshot': shot, 'chrome': result['chrome']}

    save(evidence / 'end-to-end.json', {
        **{k: prepare[k] for k in ('reportId', 'targetId', 'baseVersion', 'textChars', 'textSha256', 'definitionSha256')},
        **identity, 'previewId': preview['trialReceipt']['trialId'], 'attemptId': feedback['repairable']['attemptId'],
        'reviewId': review['reviewId'], 'engine': 'chrome', 'clientMessageId': mid, 'modelCalls': len(model.received_turns),
        'snapshotSha256': snapshot_sha, 'sourceFileSha256': source_sha, 'versionAfter': version,
        'baseline': facts(work / 'g7-reopen', source_rows, 'baseline'),
        'counterfactual': facts(counter / '74-to-75', changed['counter'], 'counterfactual')})
