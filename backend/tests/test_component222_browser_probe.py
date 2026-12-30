"""§7.1 browser checks on an isolated, offline fixture, not a generation receipt."""
import functools
import hashlib
import json
import os
import re
import subprocess
import threading
from copy import deepcopy
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.services.display_data_plan import evaluate_display_data_plan
from app.services.simulated_data import apply_supply_to_component
from scripts.replay_component_generation import _read_source


ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / 'frontend'
SOURCE = ROOT / '验收证据/绑定纠错low-stQyQxlH/snapshot.db'
PROBE = FRONTEND / '验证/component222-browser-probe.cjs'
TARGET = 'status-overview'
SERIES = ('outer', 'inner')


@pytest.fixture(scope='module')
def original_rows():
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    source = _read_source(str(SOURCE), 'trace-5ac6e51fd864458e')
    text = source['text']
    assert len(text) == 1927 and source['base_version'] == 8
    assert hashlib.sha256(text.encode()).hexdigest() == '234eaead77da0da5011e1e911ac6b85f3d9e15ba0dc18e91345b1edab8209418'
    colors = dict(re.findall(r'^\s*-\s*(\w+)：[^\n]*?(#[\dA-F]{6})$', text, re.M))
    rows = [{'label': label, 'value': int(value), 'color': colors[label]}
            for label, value in re.findall(r'^\s*-\s*[^|\n]+\|\s*(\w+)：(\d+)$', text, re.M)]
    assert [(r['label'], r['value'], r['color']) for r in rows] == [
        ('正常', 74, '#CCFF75'), ('故障', 13, '#FF595E'), ('危险', 3, '#FFD58A'),
        ('未知', 5, '#D5E5F2'), ('禁止', 0, '#000000')]
    yield rows
    assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == digest


@pytest.fixture(scope='module')
def static_server():
    class Handler(SimpleHTTPRequestHandler):
        # Reuse localhost connections across the trial page's parallel resource loads.
        protocol_version = 'HTTP/1.1'

        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, *_args):
            pass

    class Server(ThreadingHTTPServer):
        request_queue_size = 64  # Chrome fetches the trial scripts/styles concurrently.

    with Server(('127.0.0.1', 0), functools.partial(Handler, directory=FRONTEND)) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/'
        finally:
            server.shutdown()
            thread.join(timeout=5)


def candidate(rows, *, renamed=False, decoy=False):
    label, value, color = ('status', 'units', 'tint') if renamed else ('label', 'amount', 'color')
    fields = {label: 'string', 'distractor': 'integer', value: 'integer', color: 'string'}
    sources = {'facts': [{label: r['label'], value: r['value'], color: r['color'], 'distractor': 74}
                         for r in rows]}
    datasets = [{'id': 'facts', 'rowKey': label, 'source': 'userExample', 'fields': fields}]
    if decoy:
        datasets.insert(0, {'id': 'noise', 'rowKey': 'name', 'source': 'userExample',
                            'fields': {'name': 'string', 'count': 'integer'}})
        sources = {'noise': [{'name': '正常', 'count': 74}], **sources}
    plan = {'version': 1, 'datasets': datasets, 'outputs': [
        {'slotId': 'detail', 'op': 'project', 'from': 'facts', 'fields': list(fields)},
        {'slotId': 'ring', 'op': 'filter', 'from': 'detail', 'where': {'op': 'notZero', 'field': value}},
        {'slotId': 'total', 'op': 'sum', 'from': 'detail', 'field': value, 'scope': 'all'}]}

    def item(ident, item_type, x, y, *, w=1, h=1, **extra):
        return {'id': ident, 'type': item_type, 'title': ident, 'showTitle': False, 'showFrame': False,
                'itemPadding': 0, 'layout': {'x': x, 'y': y, 'w': w, 'h': h}, **extra}

    ring = item('rings', 'pie', 0, 0, options={
        'animation': False, 'color': [r['color'] for r in rows],
        'tooltip': {'trigger': 'item', 'formatter': '{b}：{c}（{d}%）', 'hideDelay': 0},
        'title': {'text': '{{slots.total}}', 'subtext': '设备', 'padding': 0, 'itemGap': 0,
                  'left': '46%', 'top': 'middle', 'textAlign': 'center',
                  'textStyle': {'color': '#FFFFFF', 'fontSize': 19, 'fontWeight': 'bold'},
                  'subtextStyle': {'color': '#FFFFFF', 'fontSize': 10}},
        'series': [{'id': ident, 'type': 'pie', 'center': ['46%', '52%'], 'radius': radius,
                    'startAngle': 90, 'clockwise': True, 'data': [], 'label': {
                        'show': idx == 0, 'position': 'outside', 'formatter': '{b}：{c} 个', 'fontSize': 10,
                        'color': 'inherit', 'textBorderWidth': 0, 'bleedMargin': 0},
                    'labelLine': {'show': idx == 0, 'length': 3, 'length2': 3,
                                  'lineStyle': {'width': 1}}, 'emphasis': {'disabled': True}}
                   for idx, (ident, radius) in enumerate(zip(SERIES, ([70, 80], [46, 66]), strict=True))]})
    heading = item('heading', 'text', 0, 1, text={'style': {'padding': 0}, 'blocks': [
        {'id': 'total-text', 'format': 'plain', 'content': '设备总数：{{slots.total}}',
         'style': {'fontSize': 11, 'lineHeight': 1.36, 'color': '#FFFFFF', 'textAlign': 'left'}}]})
    table = item('detail-table', 'table', 0, 3, table={
        'showHeader': False, 'striped': False, 'bordered': True, 'density': 'compact',
        'borderStyle': {'width': 1, 'opacity': .55, 'color': '#7894AA', 'scope': 'all'},
        'cellStyle': {'fontSize': 11, 'lineHeight': 1.18, 'color': '#FFFFFF'},
        'columns': [{'id': 'swatch', 'key': color, 'title': '色标', 'format': 'swatch', 'width': 24,
                     'align': 'center', 'swatch': {'colorField': color, 'labelField': label, 'size': 6}},
                    {'id': 'count', 'key': label, 'title': '数量', 'width': 74,
                     'cellParts': [{'field': label}, {'text': '：'}, {'field': value}]}], 'rows': []})
    side = item('side', 'custom', 1, 0, custom={'padding': 0, 'overflow': 'clip', 'grid': {
        'columns': 2, 'rows': 4, 'gap': 0, 'tracks': ['99px', '1fr'],
        'rowTracks': ['138px', '15px', '6px', '149px']}, 'items': [heading, table]})
    component = item(TARGET, 'custom', 0, 0, w=2, h=2, custom={
        'padding': 0, 'overflow': 'clip', 'grid': {'columns': 2, 'rows': 1, 'gap': 0, 'tracks': ['65%', '35%']},
        'items': [ring, side]}, displayDataPlan=plan,
        dataSlots=[{'id': key, 'valueType': dtype} for key, dtype in
                   [('detail', 'rows'), ('ring', 'rows'), ('total', 'number')]],
        slotReferences=[
            {'path': ['rings'], 'slot': 'chart', 'targetType': 'pie', 'slotId': 'ring',
             'nameField': label, 'valueField': value, 'series': [{'seriesId': i} for i in SERIES]},
            {'path': ['rings'], 'slot': 'title', 'targetType': 'pie', 'slotId': 'total'},
            {'path': ['side', 'heading'], 'slot': 'text:total-text', 'targetType': 'text', 'slotId': 'total'},
            {'path': ['side', 'detail-table'], 'slot': 'table', 'targetType': 'table', 'slotId': 'detail'}])
    return component, sources


def filled_payload(component, sources):
    values, errors, _ = evaluate_display_data_plan(component['displayDataPlan'], sources)
    assert not errors and set(values) == {'detail', 'ring', 'total'}, (errors, values)
    results = {slot: {'source': 'displayPlan', ('rows' if isinstance(v, list) else 'value'): v}
               for slot, v in values.items()}
    filled = apply_supply_to_component(component, results)
    return {'targetId': TARGET, 'template': {'title': '设备状态示意', 'accent': '#4272ff',
            'grid': {'preset': '4x3'}, 'sections': [filled]}}


def run_probe(base, payload, expected, temp, name, browser_fault=None, view=None):
    root = Path(os.environ.get('DISPLAY_TEST_EVIDENCE', temp))
    out = root / name
    out.mkdir(parents=True)
    view = view or {'chartPath': ['rings'], 'tablePath': ['side', 'detail-table'], 'totalPath': ['side', 'heading'],
            'totalBlock': 'total-text', 'seriesIds': SERIES, 'rows': expected}
    input_path = out / 'input.json'
    input_path.write_text(json.dumps({'baseUrl': base, 'payload': payload, 'view': view,
                                      'browserFault': browser_fault}, ensure_ascii=False), encoding='utf-8')
    proc = subprocess.run(['node', str(PROBE), str(input_path), str(out)], capture_output=True, text=True, timeout=55)
    (out / 'exit').write_text(f'{proc.returncode}\n')
    (out / 'stderr.log').write_text(proc.stderr)
    assert proc.returncode in (0, 1), proc.stderr
    result = json.loads((out / 'result.json').read_text())
    return proc.returncode, {k for k, v in result['checks'].items() if not v}, result


@pytest.mark.parametrize('use_ids', [True, False], ids=['id', 'index'])
def test_w_reversed_ring_declarations(static_server, original_rows, tmp_path, use_ids):
    from scripts.replay_component_generation import _g7_probe_input

    comp, source = candidate(original_rows)
    chart = comp['custom']['items'][0]
    chart['options']['series'].reverse()
    refs = comp['slotReferences'][0]['series']
    refs.reverse()
    if not use_ids:
        for idx, (series, ref) in enumerate(zip(chart['options']['series'], refs, strict=True)):
            del series['id']
            ref.clear()
            ref['index'] = idx
    payload = filled_payload(comp, source)
    lineage = {'rings': [(('rings',), i) for i in (0, 1)],
               'table': [('side', 'detail-table')], 'summary': [('side', 'heading'), 'total-text']}
    cli_input = _g7_probe_input(static_server, payload['template'], comp, {'rows': original_rows}, lineage)
    rc, failures, result = run_probe(static_server, cli_input['payload'], original_rows, tmp_path,
                                     f'w-ring-{use_ids}', view=cli_input['view'])
    assert (rc, failures) == (0, set())
    assert result['facts']['series'][0]['items'][0]['shape']['r'] == 66
    assert result['facts']['series'][1]['items'][0]['shape']['r'] == 80


@pytest.mark.parametrize('formatter, failures', [
    ('{b}<br>【{c} 个】 · {d} ％', set()),
    ('{b}：{c}（{d}0%）', {'TOOLTIP_CONTENT'}),
    ('{b}：{c}（{d}%） 额外 7', {'TOOLTIP_CONTENT'}),
], ids=['equivalent-layout', 'false-extra-precision', 'ambiguous-numbers'])
def test_w_tooltip_semantics(static_server, original_rows, tmp_path, formatter, failures, request):
    comp, source = candidate(original_rows)
    comp['custom']['items'][0]['options']['tooltip']['formatter'] = formatter
    rc, actual, _ = run_probe(static_server, filled_payload(comp, source), original_rows, tmp_path,
                              f'w-tooltip-{request.node.callspec.id}')
    assert (rc, actual) == (int(bool(failures)), failures)


def test_original_reopen_and_source_only_counterfactual(static_server, original_rows, tmp_path):
    comp, source = candidate(original_rows)
    payload = filled_payload(comp, source)
    for name in ('baseline', 'reopen'):
        rc, fails, _ = run_probe(static_server, payload, original_rows, tmp_path, name)
        assert (rc, fails) == (0, set())
    modified, expected = counterfactual(comp, source, original_rows)
    rc, fails, _ = run_probe(static_server, filled_payload(comp, modified), expected, tmp_path, 'counterfactual')
    assert (rc, fails) == (0, set())
    assert filled_payload(comp, source) == payload


def counterfactual(component, source, original_rows):
    plan = component['displayDataPlan']
    refs = {ref['slot']: ref for ref in component['slotReferences']}
    outputs = {entry['slotId']: entry for entry in plan['outputs']}
    datasets = {entry['id']: entry for entry in plan['datasets']}

    def origin(slot):
        seen = set()
        while slot in outputs:
            assert slot not in seen, 'cyclic plan'
            seen.add(slot)
            slot = outputs[slot]['from']
        assert slot in datasets and slot in source, f'missing original source: {slot}'
        return slot

    chart, table, title, text = (refs[k] for k in ('chart', 'table', 'title', 'text:total-text'))
    shared = {origin(r['slotId']) for r in (chart, table, title, text)}
    assert len(shared) == 1
    dataset, = shared
    label = chart['nameField']
    value = chart['valueField']
    assert datasets[dataset]['rowKey'] == label
    assert all(outputs[r['slotId']]['field'] == value for r in (title, text))
    modified = deepcopy(source)
    matches = [r for r in modified[dataset] if r[label] == '正常']
    assert len(matches) == 1 and matches[0][value] == 74
    matches[0][value] = 75
    differences = [(key, i, field) for key in source for i, row in enumerate(source[key])
                   for field in row if row[field] != modified[key][i][field]]
    assert len(differences) == 1 and differences[0][0::2] == (dataset, value)
    expected = [{**r, 'value': r['value'] + (r['label'] == '正常')} for r in original_rows]
    return modified, expected


@pytest.mark.parametrize('renamed,decoy', [(True, False), (False, True)], ids=['renamed-fields', 'decoy-first'])
def test_source_resolution_controls(static_server, original_rows, tmp_path, renamed, decoy):
    comp, source = candidate(original_rows, renamed=renamed, decoy=decoy)
    changed, expected = counterfactual(comp, source, original_rows)
    rc, fails, _ = run_probe(static_server, filled_payload(comp, changed), expected, tmp_path,
                             'renamed-fields' if renamed else 'decoy-first')
    assert (rc, fails) == (0, set())


OUTER = {'OUTER_ROWS', 'OUTER_COLOR', 'OUTER_GEOMETRY'}
INNER = {'INNER_ROWS', 'INNER_COLOR', 'INNER_GEOMETRY'}
LABEL = {'LABEL_CONTENT', 'LABEL_STYLE', 'LABEL_VISIBILITY'}


@pytest.mark.parametrize('fault, primary, related', [
    ('both-empty', 'OUTER_ROWS', OUTER | INNER | LABEL | {'RING_GAP', 'CENTER_TOTAL', 'LAYOUT', 'TOOLTIP_CONTENT', 'TOOLTIP_EXIT'}),
    ('inner-empty', 'INNER_ROWS', INNER | {'RING_GAP', 'TOOLTIP_CONTENT'}),
    ('hidden-zero', 'OUTER_ROWS', OUTER),
    ('inner-static', 'INNER_ROWS', {'INNER_ROWS', 'INNER_GEOMETRY', 'TOOLTIP_CONTENT'}),
    ('row-order', 'TABLE_ROWS', {'TABLE_ROWS', 'TABLE_SWATCH'}),
    ('swapped-color', 'OUTER_COLOR', {'OUTER_COLOR', 'INNER_COLOR', 'LABEL_STYLE'}),
    ('center-static', 'CENTER_TOTAL', {'CENTER_TOTAL'}),
    ('right-static', 'RIGHT_TOTAL', {'RIGHT_TOTAL'}),
    ('swatch-as-hex', 'TABLE_SWATCH', {'TABLE_SWATCH'}),
    ('sticky-tooltip', 'TOOLTIP_EXIT', {'TOOLTIP_EXIT'}),
    ('label-clip', 'LABEL_VISIBILITY', {'LABEL_VISIBILITY'}),
    ('missing-zero-row', 'TABLE_ROWS', {'TABLE_ROWS', 'TABLE_SWATCH', 'TABLE_STYLE', 'LAYOUT'}),
], ids=lambda item: item if isinstance(item, str) else '')
def test_browser_single_faults_rejected(static_server, original_rows, tmp_path, fault, primary, related):
    component, source = candidate(original_rows)
    baseline = filled_payload(component, source)
    browser_fault = None
    if fault in {'inner-static', 'center-static', 'right-static'}:
        modified, expected = counterfactual(component, source, original_rows)
        if fault == 'inner-static':
            component['slotReferences'][0]['series'].pop()
            component['custom']['items'][0]['options']['series'][1]['data'] = deepcopy(
                baseline['template']['sections'][0]['custom']['items'][0]['options']['series'][1]['data'])
        elif fault == 'center-static':
            component['custom']['items'][0]['options']['title']['text'] = '95'
        else:
            component['custom']['items'][1]['custom']['items'][0]['text']['blocks'][0]['content'] = '设备总数：95'
        # These mutations are not visible until the source changes.
        rc, fails, _ = run_probe(static_server, filled_payload(component, source), original_rows, tmp_path, f'{fault}-before')
        assert (rc, fails) == (0, set())
        payload = filled_payload(component, modified)
    else:
        expected = original_rows
        payload = deepcopy(baseline)
        chart, side = payload['template']['sections'][0]['custom']['items']
        table = side['custom']['items'][1]['table']
        series = chart['options']['series']
        if fault == 'both-empty':
            for ring in series:
                ring['data'].clear()
        elif fault == 'inner-empty':
            series[1]['data'].clear()
        elif fault == 'hidden-zero':
            series[0]['data'].append({'name': '禁止', 'value': 0, 'label': {'show': False}})
        elif fault == 'row-order':
            table['rows'][0], table['rows'][1] = table['rows'][1], table['rows'][0]
        elif fault == 'swapped-color':
            # Both rings inherit this shared palette.
            chart['options']['color'][0] = '#FF595E'
        elif fault == 'swatch-as-hex':
            browser_fault = fault
        elif fault == 'sticky-tooltip':
            chart['options']['tooltip']['alwaysShowContent'] = True
        elif fault == 'label-clip':
            browser_fault = fault
        elif fault == 'missing-zero-row':
            assert table['rows'].pop()['amount'] == 0
        else:
            pytest.fail(f'unknown fault {fault}')
    rc, failures, result = run_probe(static_server, payload, expected, tmp_path, fault, browser_fault)
    assert rc == 1 and primary in failures and failures == related, (fault, failures)
    assert result['checks']['RENDER'] is True
    if fault == 'label-clip':
        label = result['facts']['series'][0]['items'][1]['label']
        assert label['drawnText'] == label['text'] == '故障：13 个' and label['clipCount'] > 0 and not label['unclipped']
    if fault == 'sticky-tooltip':
        assert all(item['text'] and item['after'] == item['text'] for item in result['hover']['items'])
    if fault == 'swatch-as-hex':
        assert result['facts']['rows'][0][0]['text'] == '#CCFF75' and result['facts']['rows'][0][0]['visible']
