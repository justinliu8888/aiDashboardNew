"""B1: field facts at the candidate, definition and renderer boundaries."""
from copy import deepcopy
import asyncio
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from app.services.component_contract import query_field_capability, validate_component_changes_structured, validate_full_definition
from app.tools.component_tools import make_tool_handlers
from tests import test_react_workflow as react
from tests.test_component_capability_gaps import AlwaysOkRenderer, make_trial


def component(table, depth):
    layout = {'x': 0, 'y': 0, 'w': 1, 'h': 1}
    node = {'type': 'table', 'table': table, 'layout': layout, 'title': 'Table', 'id': 'leaf'}
    for i in range(depth):
        node = {'type': 'custom', 'id': f'panel{i}', 'layout': layout, 'title': 'Panel',
                'custom': {'grid': {'columns': 1, 'rows': 1}, 'items': [node]}}
    node['id'] = 'comp-a'
    return node


def template(node):
    return {'title': 'Sample', 'grid': {'columns': 1, 'rows': 1}, 'sections': [node]}


def frontend(tables):
    root = Path(__file__).resolve().parents[2] / 'frontend'
    script = '\n'.join((root / f).read_text() for f in ('text-components.js', 'data-components.js'))
    script += '''\nfunction esc(v){return String(v)}
    const tables=JSON.parse(require('fs').readFileSync(0,'utf8'));
    console.log(JSON.stringify(tables.map(table=>[validateTableConfig(table),renderTableComponent({type:'table',table})])));'''
    return json.loads(subprocess.run(['node', '-e', script], input=json.dumps(tables), text=True,
                                     check=True, capture_output=True, timeout=10).stdout)


def cases():
    col = {'id': 's', 'key': 's', 'title': 'Status', 'format': 'swatch', 'width': 24, 'swatch': {}}
    for width in (15, 16, 24, 28, 600, 601):
        yield dict(col, width=width), 'width' if width in (15, 601) else None
    for width in (39, 40):
        yield {**{k: v for k, v in col.items() if k != 'swatch'}, 'format': 'text', 'width': width}, 'width' if width == 39 else None
    for size in (2, 6, 8, 24, 25, True, None, '6'):
        yield dict(col, swatch={'size': size}), None if type(size) is int and size != 25 else 'swatch.size'
    yield {k: v for k, v in col.items() if k != 'swatch'}, 'swatch'
    yield dict(col, swatch=[]), 'swatch'
    yield dict(col, swatch={'colorField': ' '}), 'swatch.colorField'
    yield dict(col, swatch={'labelField': False}), 'swatch.labelField'
    yield dict(col, swatch={'other': True}), 'swatch.other'
    yield {'id': 's', 'key': 's', 'title': 'Status', 'format': []}, 'format'


@pytest.mark.parametrize('depth', [2, 1, 0])
def test_capability_contract_parity(depth, tmp_path, monkeypatch):
    table = {'columns': [{'id': 's', 'key': 's', 'title': 'Status', 'format': 'swatch',
                          'width': 24, 'swatch': {'size': 6}}], 'rows': [{'color': '#123456'}]}
    base = component(deepcopy(table), depth)
    table['columns'][0]['swatch']['size'] = 25
    after = component(table, depth)
    leaf = 'custom.items[0].' * depth + 'table.columns[0].swatch.size'
    _, _, issues = validate_component_changes_structured(base, after)
    assert [(i['path'], i['actual']) for i in issues] == [(leaf, 25)]
    issues = validate_full_definition({'grid': {'columns': 1, 'rows': 1}, 'sections': [after]})
    assert [(i['path'], i['actual']) for i in issues if i['severity'] == 'ERROR'] == [
        ('definition.sections[0].' + leaf, 25)]

    _check_matrix(depth, base)
    _check_history_and_messages(depth, tmp_path, monkeypatch)
    _check_queries()


def _check_matrix(depth, base):
    matrix = list(cases())
    tables = [{'columns': [c], 'rows': [{'color': '#123456'}]} for c, _ in matrix]
    ctx = {'reportId': 'rpt-gap', 'targetId': 'comp-a', 'baseVersion': 1}
    for (col, error), table, (js_error, html) in zip(matrix, tables, frontend(tables), strict=True):
        assert bool(js_error) == bool(error), (col, js_error)
        if not error and col['format'] == 'swatch':
            size = col['swatch'].get('size', 6)
            assert f'width:{size}px;height:{size}px;background:#123456' in html
        candidate = component(table, depth)
        paths = ['custom.items[0].' * depth + 'table.columns[0].' + error] if error else []
        full = validate_full_definition(template(candidate), previous_definition=template(base))
        assert [i['path'] for i in full if i['severity'] == 'ERROR'] == ['definition.sections[0].' + p for p in paths]
        for via_tool in (True, False):
            renderer = AlwaysOkRenderer()
            trial = make_trial(template(base), renderer=renderer)
            assert asyncio.run(trial.execute(base)).ok
            prior = trial.trial.get_current_component()
            if error:
                trial._resolve_supply = Mock(side_effect=AssertionError('invalid candidate reached supply'))
                renderer.render = Mock(side_effect=AssertionError('invalid candidate reached render'))
            if via_tool:
                tools = asyncio.run(make_tool_handlers(None, None, ctx, trial=trial))
                result = asyncio.run(tools['trial_component_change']({'componentAfter': candidate})).data
            else:
                result = asyncio.run(trial.execute(candidate)).observation
            assert bool(result['ok']) == (not error), (col, result)
            if error:
                assert [i['path'] for i in result['issues']] == paths
                assert prior == trial.trial.get_current_component()
                trial._resolve_supply.assert_not_called()
                renderer.render.assert_not_called()


def _check_history_and_messages(depth, tmp_path, monkeypatch):
    table = {'columns': [{'id': 's', 'key': 's', 'title': 'S', 'renderHint': 'swatch'}],
             'borderColor': '#FF1234', 'rows': [{'s': 'OK'}]}
    base = component(table, depth)
    monkeypatch.setattr(react, 'react_template', lambda: template(base))
    env = react._make_env(tmp_path, monkeypatch)
    try:
        react._script_tool_call(env, 'read', 'read_current_component', {'sections': ['constraints']})
        react._script_final(env, '{"kind":"reply","reply":"ok"}')
        assert react._send(env, '读取约束')['status'] == 'COMPLETED'
        first, second = env['fake'].received_turns
        lines = json.loads(first[-1]['content'])['constraints']
        assert lines == json.loads(second[-1]['content'])['constraints']
        example = json.loads(next(l for l in lines if l.startswith('table 最小色块示例：')).split('：', 1)[1])
        (_, html), = frontend([example])
        assert 'width:6px;height:6px;background:#7894AA' in html and '<col style="width:24px"' in html
        assert any('2–24' in l and '默认 6' in l for l in lines)
        assert any('简单编辑可省略' in l and '直接 candidate' in l for l in lines)

        # No historical hint is proof of a rendered feature. The fields survive a real save/reopen.
        ws = env['ws']; rid = 'rpt-react'
        draft = template(deepcopy(base)); draft['sections'][0]['title'] = 'Changed'
        ws.save_draft(rid, actor='tester', expected_revision=1, expected_row_version=1, definition=draft)
        for transition in (ws.confirm_draft, ws.reopen_draft):
            transition(rid, actor='tester', expected_row_version=ws.read_current(rid)['rowVersion'])
        readback = ws.read_current(rid)
        assert readback['template'] == draft and not readback['confirmed']
        node = readback['template']['sections'][0]
        for _ in range(depth):
            node = node['custom']['items'][0]
        (error, html), = frontend([node['table']])
        assert not error and '#FF1234' not in html and 'data-swatch="1"' not in html

        broken = deepcopy(table); broken.update(borderColor='#1234FF', bordered=1, cellStyle={'borderColor': '#abcdef'})
        broken['columns'][0]['renderHint'] = True
        after = component(broken, depth)
        if depth:
            after['custom']['overflow'] = 'hidden'
        fields = {'table.borderColor', 'table.bordered', 'table.cellStyle.borderColor', 'table.columns[0].renderHint'}
        paths = {'custom.items[0].' * depth + f for f in fields} | ({'custom.overflow'} if depth else set())
        _, _, issues = validate_component_changes_structured(base, after)
        assert sorted(i['path'] for i in issues) == sorted(paths)
        full = validate_full_definition(template(after), previous_definition=template(base))
        assert sorted(i['path'] for i in full if i['severity'] == 'ERROR') == sorted('definition.sections[0].' + p for p in paths)
        assert len([i for i in validate_full_definition(template(base)) if i['severity'] == 'ERROR']) == 2

        # Observe both production model submission adapters, not just their common TrialService.
        for via_tool in (True, False):
            args = {'componentAfter': after}
            if via_tool:
                react._script_tool_call(env, 'invalid', 'trial_component_change', args)
            else:
                react._script_final(env, json.dumps({'kind': 'candidate', **args}))
            react._script_final(env, '{"kind":"reply","reply":"ok"}')
            react._send(env, '检查表格', mid=f'invalid-{via_tool}')
            # Pick the scope's trial observation. The later reply now triggers its own
            # generation feedback, so the last turn alone is not the first trial result.
            turns = env['fake'].received_turns
            msg = next(message for turn in reversed(turns) for message in reversed(turn)
                       if message.get('tool_call_id') == 'invalid'
                       or '试做未通过（CANDIDATE_INVALID）' in message.get('content', ''))
            obs = json.loads(msg['content'].rsplit('\n', 1)[-1])
            assert sorted(i['path'] for i in obs['issues']) == sorted(paths)
            assert ws.read_current(rid)['template'] == draft
    finally:
        env['store'].close()


def _check_queries():
    q = query_field_capability
    size = {'componentType': 'table', 'field': 'columns[].swatch.size', 'columnFormat': 'swatch'}
    for value, unit, status in [(8, 'px', 'supported'), (25, 'px', 'limited'), (6, 'em', 'unknown')]:
        fact = q(size, value, unit)
        assert (fact['status'], fact['min'], fact['max'], fact['unit']) == (status, 2, 24, 'px')
        assert fact['field'] == size['field'] and fact['example'] and fact['reason']
    width = {**size, 'field': 'columns[].width', 'columnFormat': 'text'}
    limited = q(width, 24, 'px')
    assert limited['status'] == 'limited' and limited['alternative']['columns'][0]['format'] == 'swatch'
    assert q({**width, 'columnFormat': 'swatch'}, 28, 'px')['status'] == 'supported'
    legacy_border = q({**size, 'field': 'borderColor'}, '#7894AA', 'color')
    assert legacy_border['status'] == 'limited'
    assert legacy_border['alternative'] == {'borderStyle': {'color': '#7894AA'}}
    assert q({**size, 'field': 'borderStyle.color'}, '#7894AA', 'color')['status'] == 'supported'
    assert q({'componentType': 'custom', 'field': 'custom.overflow'}, 'scroll', None)['status'] == 'supported'
    assert q({**size, 'field': 'invented'}, 6, 'px')['status'] == 'unknown'
