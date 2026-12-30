"""§5.2: frozen v8 → production SSE → reviewed r1 → Chrome workbench."""

import copy
import http.client
import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tests.component222_stream_evidence import FRONTEND, SOURCE, TRACE, candidate, cli, digest, replay, save, service
from tests.test_display_review import _ReviewSubstClient, _entry_turn, _review_requests


RINGS = 'custom.items.rings'
HEADING = 'custom.items.side.custom.items.heading.text.blocks.total-text.content'
TABLE = 'custom.items.side.custom.items.detail-table'


def _requirements(text):
    def req(ident, quote, path='$', *, metric=None, value=None, selector=None, kind='style'):
        assert text.count(quote) == 1, quote
        expect = {'type': kind, 'value': value}
        if metric:
            expect['metric'] = metric
        return {'id': ident, 'source': {'quote': quote}, 'target': {'path': path, **(selector or {})},
                'expect': expect, 'evidence': 'render', 'mandatory': True}

    return [
        req('split', '左侧约占整体宽度的65%', 'custom.grid.tracks', value=['65%', '35%']),
        req('concentric', '使用两个同心环形饼图', RINGS, metric='concentric', value=True),
        req('center-x', '圆环中心位于整体组件宽度约30%、高度约50%的位置', RINGS,
            metric='centerXPct', value=30, selector={'ring': 'outer'}),
        req('center-y', '高度约50%的位置', RINGS, metric='centerYPct', value=50, selector={'ring': 'inner'}),
        req('outer-radius', '外半径约80px，内半径约70px', RINGS,
            metric='outerRadius', value=80, selector={'ring': 'outer'}),
        req('outer-hole', '内半径约70px', RINGS, metric='innerRadius', value=70, selector={'ring': 'outer'}),
        req('inner-radius', '外半径约66px，内半径约46px', RINGS,
            metric='outerRadius', value=66, selector={'ring': 'inner'}),
        req('inner-hole', '内半径约46px', RINGS, metric='innerRadius', value=46, selector={'ring': 'inner'}),
        req('gap', '保留约4px的深蓝色背景间隙', RINGS, metric='ringGap', value=4),
        req('flat', '不设置扇区间距、圆角、\n   立体效果、扇区分离效果或额外描边', RINGS, value=True),
        req('center-number', '中心总数随实际统计数据动态更新', kind='derived', value=95),
        req('center-font', '18px至20px字号', RINGS, metric='fontSize', value=19, selector={'centerTextIndex': 0}),
        req('center-unit', '第二行展示文字“设备”', RINGS, metric='text', value='设备', selector={'centerTextIndex': 1}),
        req('labels', '文字超出组件边界或遮挡圆环', RINGS,
            metric='labelsComplete', value=True, selector={'ring': 'outer'}),
        req('heading', '顶部显示“设备总数：95”', HEADING, value='设备总数：95'),
        req('row-height', '每行高度约26px', TABLE + '.table.density', value=26),
        req('rows', '表格由5行2列组成', TABLE, metric='rowCount', value=5),
        req('zero', '数量为0的状态不绘制圆环扇区', RINGS,
            metric='paintedZeroCount', value=0, selector={'ring': 'inner'}),
        req('hover', '设备数量及占设备总数的百分比', RINGS + '.options.tooltip.formatter', value='{b}：{c}（{d}%）'),
    ]


def _fixture(sample):
    text = sample['text']
    expected = replay._source_oracle(text, frozen=True)
    component, sources = candidate(expected['rows'], renamed=True)
    definition = json.loads(sample['definition_json'])
    baseline = next(sec for sec in definition['sections'] if sec['id'] == sample['target_id'])
    component.update(id=baseline['id'], title=baseline['title'], layout=baseline['layout'])
    del component['itemPadding']
    for slot, shape in zip(component['dataSlots'], ('pie', 'pie', 'metric'), strict=True):
        slot.update(label=slot['id'], shape=shape, description='', required=True, persisted=True,
                    format='integer' if shape == 'metric' else 'text', precision=0, unit='')
    del component['displayDataPlan']['datasets'][0]['fields']['distractor']
    component['displayDataPlan']['outputs'][0]['fields'].remove('distractor')
    for row in sources['facts']:
        del row['distractor']
    supply = {'examples': sources, 'exampleRefs': {'facts': {'messageId': 'current', 'quote': '正常：74 个'}}}
    return definition, component, supply, expected


def _review_turn(review, findings):
    return {'content': json.dumps({'kind': 'review', 'reviewId': review['reviewId'], 'findings': findings,
                                   'omissions': []}, ensure_ascii=False)}


def _findings(review, requirements, target, *, heading, geometry_bad):
    assert review['reviewId'].startswith('rvw-')
    identity = review['candidateIdentity']
    assert (identity['targetId'], identity['baseVersion']) == (target, 8)
    assert identity['trialRevision'] > 0 and identity['componentHash'] and identity['supplyHash']
    assert review['requirements'] == [
        {'id': r['id'], 'quote': r['source']['quote'], 'expect': r['expect'], 'mandatory': True}
        for r in requirements]
    facts = review['facts']
    assert facts['renderStatus'] == 'ok'
    assert facts['declaredOutputs'] == {'detail': {'rowsCount': 5}, 'ring': {'rowsCount': 4}, 'total': 95}
    assert review['supply']['simulatedSlotCount'] == 0 and review['exampleSources']
    chart, = facts['pieLayouts']
    assert chart['path'] == ['rings']
    rings = chart['series']
    assert len(rings) == 2
    for ring in rings:
        assert [(x['name'], x['value']) for x in ring['items']] == [('正常', 74), ('故障', 13), ('危险', 3), ('未知', 5)]
    measurement = facts['measurement']
    table, = measurement['tables']
    assert table['path'] == ['side', 'detail-table'] and table['hasHeader'] is False
    assert [row['cells'][1]['text'] for row in table['rows']] == ['正常：74', '故障：13', '危险：3', '未知：5', '禁止：0']
    heights = [row['bounds']['height'] for row in table['rows']]
    block, = measurement['textBlocks']
    assert block['path'] == ['side', 'heading'] and block['text'] == heading and block['visible']
    verdicts = {v['requirementId']: v for v in facts['programVerdicts']}
    assert set(verdicts) == {r['id'] for r in requirements if 'metric' in r['expect']}
    assert {rid for rid, v in verdicts.items() if v['verdict'] != 'met'} == (
        {'center-x', 'labels'} if geometry_bad else set()), verdicts
    assert verdicts['labels']['actual'] is (not geometry_bad)
    assert all(v['evidenceRef'] for v in verdicts.values())
    assert all((abs(h - 26) > 2) is geometry_bad for h in heights), heights
    observations = {
        'split': (True, f"chart/host widths: {chart['bounds']['width']}/{measurement['bounds']['width']}"),
        'flat': (True, 'pieLayouts: painted sectors; checked by the independent Chrome probe'),
        'center-number': (True, 'declaredOutputs.total=95; both texts are checked in Chrome'),
        'heading': (heading == '设备总数：95', f'measurement.textBlocks: {heading}'),
        'row-height': (not geometry_bad, f'measurement.tables.rows heights: {heights}'),
        'hover': (True, 'physical hover is checked after delivery by the Chrome probe'),
    }
    observations.update({rid: (v['verdict'] == 'met', f"{v['evidenceRef']}: {v['actual']}")
                         for rid, v in verdicts.items()})
    return [{'requirementId': r['id'], 'met': observations[r['id']][0], 'evidence': observations[r['id']][1]}
            for r in requirements]


def _stream(base, report, target, text, mid):
    address = urlsplit(base)
    with closing(http.client.HTTPConnection(address.hostname, address.port, timeout=120)) as conn:
        conn.request('POST', f'/api/reports/{report}/component/chat/stream?user=tester',
                     json.dumps({'message': text, 'targetId': target, 'clientMessageId': mid}),
                     {'Content-Type': 'application/json'})
        with conn.getresponse() as response:
            return replay.read_sse(response, response.status, response.getheader('Content-Type'), mid, report, target, 8)


def _workbench(base, work, report, target, proposal, payload, receipt, saved, expected):
    lineage = replay._display_lineage(saved)
    view = replay._g7_probe_input(base, payload, saved, expected, lineage)['view']
    save(work / 'workbench-input.json', {'baseUrl': base, 'reportId': report, 'targetId': target,
         'proposalId': proposal['proposalId'], 'version': 8, 'revision': 1, 'view': view})
    proc = subprocess.run(['node', str(FRONTEND / '验证/component222-workbench.cjs'),
                           str(work / 'workbench-input.json'), str(work)],
                          capture_output=True, text=True, timeout=100)
    (work / 'workbench.log').write_text(
        f'command={json.dumps(proc.args, ensure_ascii=False)}\nexit={proc.returncode}\n'
        f'{proc.stdout}{proc.stderr}', encoding='utf-8')
    assert proc.returncode == 0, proc.stderr
    previews = json.loads((work / 'workbench-previews.json').read_text())
    observed = json.loads((work / 'workbench-observations.json').read_text())
    assert [o['name'] for o in observed['observations']] == ['opened', 'reopened', 'refreshed']
    assert observed['chrome'] and observed['errors'] == []
    assert len(previews) == 3
    for preview in previews:
        assert preview['previewPayload'] == payload
        for key in ('trialId', 'trialRevision', 'requirementsVersion', 'requirementsDigest', 'proof', 'supplyIdentity'):
            assert preview['trialReceipt'][key] == receipt[key], key
        assert preview == previews[0]
    result = replay._g7_chrome_probe(base, payload, saved, expected, lineage, work / 'independent-probe', FRONTEND)
    save(work / 'independent-chrome.json', result)
    assert result['probeExit'] == 0, (work / 'independent-probe/stderr.log').read_text()
    assert replay._g7_probe_problems(work / 'independent-probe', result, payload, saved, expected, lineage) == []


def _audit_long_list(db, timeline, report, target):
    problems, audit = replay.audit_sse_sqlite(db, timeline, report, target, 8)
    assert timeline['problems'] == [], timeline['problems']
    assert problems == [], problems
    assert audit['executionReleased'] is True and audit['requestRevisionCount'] == 1
    assert any(e['data'].get('diagnosticRef') for e in timeline['events'] if e['event'] == 'stage')
    return {'audit': audit, 'problems': problems}


@pytest.mark.parametrize('case', ['semantic', 'geometry'])
def test_long_list_generation_replay_matrix(tmp_path, monkeypatch, case):
    work = Path(os.environ.get('DISPLAY_TEST_EVIDENCE') or tmp_path).resolve() / f'matrix-{case}'
    work.mkdir(parents=True)
    live = tmp_path / 'live'
    live.mkdir()
    snapshot = work / 'isolated-consistent.db'
    for key, val in {'AGENT_IMPL': 'fake', 'REPORT_FORBID_REAL_MODEL': '1', 'REPORT_TEST_SUPPORT': '1',
                     'REPORT_IDENTITY_MODE': 'demo', 'REPORT_ENV_FILE': str(work / 'no.env'),
                     'REPORT_SESSION_DB_PATH': str(live / 'isolated.db'), 'REPORT_LOG_DIR': str(live / 'logs'),
                     'REPORT_RENDER_ARTIFACT_DIR': str(work / 'render')}.items():
        monkeypatch.setenv(key, val)
    for key in ('REPORT_LLM_API_KEY', 'REPORT_RENDER_BASE_URL', 'OPENAI_API_KEY', 'ZHIPU_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    source_sha = digest(SOURCE)
    sample = replay._read_source(str(SOURCE), TRACE)
    text = sample['text']
    cli(live, 'prepare', '--source', SOURCE, '--trace', TRACE)
    for name in ('prepare.json', 'prepare.log', 'prepare.exit'):
        shutil.copyfile(live / name, work / name)
    prepare = json.loads((work / 'prepare.json').read_text())
    report, target = prepare['reportId'], prepare['targetId']
    assert (len(text), prepare['baseVersion'], prepare['textSha256']) == (
        1927, 8, '234eaead77da0da5011e1e911ac6b85f3d9e15ba0dc18e91345b1edab8209418')
    definition, fixed, supply, expected = _fixture(sample)
    requirements = _requirements(text)
    bad = copy.deepcopy(fixed)
    ring, side = bad['custom']['items']
    heading, table = side['custom']['items']
    geometry = case == 'geometry'
    if geometry:
        for series in ring['options']['series']:
            series['center'][0] = '36%'
        ring['options']['series'][0]['label'].update(width=25, overflow='truncate')
        table['table']['density'] = 'comfortable'
    else:
        heading['text']['blocks'][0]['content'] = '检修总数：{{slots.total}}'

    def submit(component, reqs=None, entry='direct', **extra):
        payload = {'kind': 'candidate', 'componentAfter': component, 'supply': supply, **extra}
        if reqs is not None:
            payload['requirements'] = reqs
        return _entry_turn(payload, entry)

    def step(messages):
        reviews = _review_requests(messages)
        feedback = messages[-1]['content']
        if not model.received_turns:
            initial, = [json.loads(m['content']) for m in messages if m['role'] == 'user']
            assert not reviews and initial['userText'] == text
            return submit(bad, requirements, entry='tool' if geometry else 'direct')
        if len(model.received_turns) == 1:
            first, = reviews
            assert messages[-1]['role'] == 'user'
            return _review_turn(first, _findings(first, requirements, target,
                                heading='设备总数：95' if geometry else '检修总数：95', geometry_bad=geometry))
        first, = _review_requests(model.received_turns[1])
        if len(model.received_turns) == 2:
            assert reviews == []
            rejected = json.loads(feedback)
            assert (rejected['kind'], rejected['code']) == ('generation_feedback', 'REQUIREMENTS_UNMET')
            ids = [u['requirementId'] for u in rejected['unmet']]
            assert sorted(ids) == (['center-x', 'labels', 'row-height'] if geometry else ['heading'])
            assert rejected['omissions'] == rejected['unmeasured'] == []
            assert rejected['retainedRequirements'] == {
                'version': first['requirementVersion'], 'ids': [r['id'] for r in requirements]}
            if geometry:
                offer = rejected['repairable']
                assert offer['attemptId'].startswith('att-') and offer['failCode'] == 'REQUIREMENTS_UNMET'
                assert rejected['instruction'] == offer['instruction']
                assert '不要回传复核结论' in offer['instruction']
                assert {'custom.items[0].options.series[0].center[0]',
                        'custom.items[0].options.series[0].label.width'} <= set(offer['paths'])
                downgraded = copy.deepcopy(requirements)
                downgraded[7]['mandatory'] = False
                return submit(fixed, downgraded)
            assert '不要重交复核结论' in rejected['instruction']
            return _review_turn(first, [{'requirementId': r['id'], 'met': True, 'evidence': 'stale flip'}
                                        for r in requirements])
        if len(model.received_turns) == 3:
            assert reviews == []
            if geometry:
                assert feedback.startswith('试做未通过（REQUIREMENTS_UNMET）')
                problem = json.loads(feedback.split('\n', 1)[1])['issues']
                issue, = problem
                assert issue['details']['fields'] == ['mandatory'] and issue['details']['requirementId'] == 'inner-hole'
                equivalent = copy.deepcopy(requirements)
                equivalent[7]['source'] = {'messageId': 'current', 'quote': '约46px'}
                return submit(fixed, equivalent)
            assert feedback.startswith('复核裁决（REVIEW_STALE）')
            return submit(bad, reply='Only the model summary changed')
        if len(model.received_turns) == 4 and not geometry:
            assert reviews == [] and '候选未修正上次复核指出的内容问题' in feedback
            return submit(fixed)
        assert len(model.received_turns) == (4 if geometry else 5)
        old = first
        fresh, = reviews
        assert fresh['reviewId'] != old['reviewId']
        assert fresh['requirementVersion'] == old['requirementVersion']
        assert fresh['requirementDetails'] == old['requirementDetails']
        assert fresh['exampleSources'] == old['exampleSources']
        assert fresh['candidateIdentity']['componentHash'] != old['candidateIdentity']['componentHash']
        assert fresh['candidateIdentity']['supplyHash'] == old['candidateIdentity']['supplyHash']
        assert fresh['candidateIdentity']['trialRevision'] > old['candidateIdentity']['trialRevision']
        return _review_turn(fresh, _findings(fresh, requirements, target, heading='设备总数：95', geometry_bad=False))

    class Model(_ReviewSubstClient):
        failure = None

        async def call_turn(self, messages, **kwargs):
            try:
                self.scripted_turns.append(step(messages))
            except Exception as exc:
                save(work / 'failed-model-input.json', messages)
                self.failure = exc
                raise
            return await super().call_turn(messages, **kwargs)

    model = Model()
    with service(live, model, monkeypatch) as base:
        timeline = _stream(base, report, target, text, f'replay-matrix-{case}')
        save(work / 'sse-timeline.json', timeline)
        save(work / 'model-inputs.json', model.received_turns)
        if model.failure:
            raise model.failure
        terminal, = [e for e in timeline['events'] if e['event'] in {'final', 'error'}]
        assert terminal['event'] == 'final', terminal
        result = terminal['data']['result']
        assert result['status'] == 'COMPLETED', result
        proposal = result['proposal']
        assert (proposal['targetId'], proposal['baseVersion'], proposal['proposalRevision']) == (target, 8, 1)
        stages = [e['data']['stage'] for e in timeline['events'] if e['event'] == 'stage']
        assert [s for s in stages if s in {'review_pending', 'review_accepted', 'completed'}] == [
            'review_pending', 'review_pending', 'review_accepted', 'completed']
        assert len(model.received_turns) == (5 if geometry else 6) and not model.scripted_turns
        save(work / 'run-result.json', {'status': 'COMPLETED', 'proposal': proposal,
                                        'httpStatus': timeline['httpStatus'], 'events': len(timeline['events'])})
        cli(live, 'archive', '--out', snapshot)
        for name in ('archive.log', 'archive.exit'):
            shutil.copyfile(live / name, work / name)
        with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
            save(work / 'sse-sqlite-audit.json', _audit_long_list(db, timeline, report, target))
            identity, stored_text, saved, payload, stored_supply, provenance = replay._replay_subject(db, work)
            assert stored_text == text and identity['proposalId'] == proposal['proposalId']
            receipt_json, = db.execute('SELECT trial_receipt_json FROM proposal_revisions').fetchone()
        receipt = json.loads(receipt_json)
        proof = receipt['reviewProof']
        assert proof['status'] == 'ACCEPTED'
        assert proof['reviewId'] == _review_requests(model.received_turns[-1])[-1]['reviewId']
        assert [(f['requirementId'], f['met']) for f in proof['findings']] == [(r['id'], True) for r in requirements]
        for key in ('custom', 'dataSlots', 'displayDataPlan', 'slotReferences', 'layout'):
            assert saved[key] == fixed[key], key
        save(work / 'verified-sources.json', {'identity': identity, 'sources': supply['examples']})
        lineage = replay._display_lineage(saved)
        assert replay._verified_source_inputs(work, identity, provenance, lineage, stored_supply) == supply['examples']
        _workbench(base, work, report, target, proposal, payload, receipt, saved, expected)

    with closing(sqlite3.connect(snapshot.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        assert db.execute('SELECT status FROM design_requests').fetchall() == [('COMPLETED',)]
        assert db.execute('SELECT proposal_id, revision, status FROM proposal_revisions').fetchall() == [
            (proposal['proposalId'], 1, 'WAITING_CONFIRMATION')]
        assert db.execute('SELECT current_version FROM reports WHERE report_id=?', (report,)).fetchone() == (8,)
        versions = db.execute('SELECT version, definition_json FROM report_versions WHERE report_id=? ORDER BY version',
                              (report,)).fetchall()
        assert [v for v, _ in versions] == list(range(1, 9))
        assert json.loads(versions[-1][1]) == definition
    assert digest(SOURCE) == source_sha
