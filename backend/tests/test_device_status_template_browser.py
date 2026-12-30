"""G3: real loopback service and Chrome, with only the model scripted."""
import json
import os
from pathlib import Path
import subprocess

import httpx

from app.fake_model import FakeModelClient
from app.services import clock
from app.services.component_template_registry import COMPONENT_TEMPLATES
from app.storage.sqlite_store import Store
from tests.component222_stream_evidence import FRONTEND, SOURCE, TRACE, digest, replay, save, service


def test_g3_device_status_template_browser(tmp_path, monkeypatch):
    evidence = Path(os.environ.get('DISPLAY_TEST_EVIDENCE', tmp_path / 'browser')).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / 'isolated.db'
    for key, value in {'AGENT_IMPL': 'fake', 'REPORT_TEST_SUPPORT': '1', 'REPORT_IDENTITY_MODE': 'demo',
                       'REPORT_ENV_FILE': tmp_path / 'no.env', 'REPORT_SESSION_DB_PATH': db_path,
                       'REPORT_LOG_DIR': tmp_path / 'logs', 'REPORT_RENDER_ARTIFACT_DIR': evidence / 'render'}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv('REPORT_LLM_API_KEY', raising=False)
    def reject_real_model(*args, **kwargs):
        raise AssertionError('G3 must not construct a real model client')

    monkeypatch.setattr('openai.AsyncOpenAI', reject_real_model)
    source_hash = digest(SOURCE)
    sample = replay._read_source(str(SOURCE), TRACE)
    definition = json.loads(sample['definition_json'])
    target = sample['target_id']
    version = sample['base_version']
    baseline, = [section for section in definition['sections'] if section['id'] == target]
    original = replay._source_oracle(sample['text'], frozen=True)['rows']
    model = FakeModelClient()
    build = COMPONENT_TEMPLATES['device_status_double_ring']
    same_definition = None
    with service(tmp_path, model, monkeypatch) as base, httpx.Client(base_url=base, timeout=90) as client:
        store = Store(db_path)
        try:
            for name, count in [('original', 74), ('changed', 75)]:
                out = evidence / name
                out.mkdir(exist_ok=True)
                report = f'g3-template-{name}'
                now = clock.iso(clock.now())
                store.create_report(report, f'222 G3 {name}', 'tester', definition, now)
                for previous in range(1, version):
                    store.commit_version(report, definition, 'Fixture baseline', 'tester', now, previous)
                mid = f'g3-{name}'
                # This separate input is independently verified against its own quotation.
                rows = [{**row, 'value': count if i == 0 else row['value']} for i, row in enumerate(original)]
                total = sum(row['value'] for row in rows)
                text = sample['text'].replace('正常：74', f'正常：{count}').replace('95”', f'{total}”')
                args = build(baseline, user_text=text, client_message_id=mid,
                             rows=[{'status': r['label'], 'units': r['value'], 'tint': r['color']} for r in rows],
                             example_ref={'messageId': mid, 'quote': f'正常：{count} 个'})
                if same_definition is None:
                    same_definition = args['componentAfter']
                assert args['componentAfter'] == same_definition
                quote = '中心总数随实际统计数据动态更新。'
                args['requirements'] = [{'id': 'req-total', 'source': {'quote': quote}, 'target': {'path': '$'},
                                         'expect': {'type': 'derived', 'value': total}, 'evidence': 'render',
                                         'mandatory': True}]
                model.scripted_turns.append({'tool_calls': [{'id': mid, 'name': 'trial_component_change', 'arguments': args}]})
                with client.stream('POST', f'api/reports/{report}/component/chat/stream',
                                   json={'message': text, 'targetId': target, 'clientMessageId': mid}) as response:
                    # read_sse expects a binary line iterator (HTTPResponse's interface).
                    timeline = replay.read_sse((line.encode() + b'\n' for line in response.iter_lines()),
                                               response.status_code, response.headers['content-type'], mid, report, target, version)
                save(out / 'stream.json', timeline)
                assert not timeline['problems'], timeline['problems']
                terminal, = [e for e in timeline['events'] if e['event'] in {'final', 'error'}]
                assert terminal['event'] == 'final', terminal
                result = terminal['data']['result']
                assert result['status'] == 'COMPLETED', result
                proposal = result['proposal']
                proposal_id, revision_number = proposal['proposalId'], proposal['proposalRevision']
                assert store.get_proposal(proposal_id)['status'] == 'WAITING_CONFIRMATION'
                rejected = client.post(f'api/reports/{report}/component/proposals/{proposal_id}/apply',
                                       json={'proposalRevision': revision_number, 'baseVersion': version - 1,
                                             'idempotencyKey': f'g3-wrong-base-{name}'})
                assert rejected.status_code == 409, rejected.text
                assert store.get_report(report)['current_version'] == version
                assert store.get_definition(report) == definition
                turns = len(model.received_turns)
                save(out / 'input.json', {'baseUrl': base, 'reportId': report, 'targetId': target,
                                          'proposalId': proposal_id, 'version': version, 'revision': revision_number,
                                          'view': {'rows': rows, 'chartPath': ['rings']}, 'checkApply': True})
                run = subprocess.run(['node', str(FRONTEND / '验证/component222-workbench.cjs'),
                                      str(out / 'input.json'), str(out)], capture_output=True, text=True, timeout=150)
                (out / 'chrome.log').write_text(
                    f'command={run.args!r}\nexit={run.returncode}\n{run.stdout}{run.stderr}', encoding='utf-8')
                assert run.returncode == 0, run.stdout + run.stderr
                assert len(model.received_turns) == turns and not model.scripted_turns
                revision = store.get_revision(proposal_id, revision_number)
                assert store.get_proposal(proposal_id)['status'] == 'APPLIED'
                assert store.get_report(report)['current_version'] == version + 1
                committed = store.get_definition(report)
                assert committed == {**definition, 'sections': [revision['component_after'] if s['id'] == target else s
                                                                 for s in definition['sections']]}
                assert committed['sections'] != definition['sections']
        finally:
            store.close()
    assert digest(SOURCE) == source_hash
