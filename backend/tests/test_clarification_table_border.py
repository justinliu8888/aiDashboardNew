"""Regression tests for unresolved capability claims and table borders."""
import copy
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from app.services import clock
from app.services.clarification_gate import ClarificationGate
from app.services.component_workspace import WorkspaceService
from app.services.component_contract import (
    query_field_capability,
    validate_component_changes_structured,
    validate_full_definition,
)
from app.storage.sqlite_store import Store


SOURCE = '需绘制状态分布，边框颜色参考 #9370DB。'


@pytest.mark.parametrize('field', [None, 'table.bordered', 'custom.items[1].table.bordered'])
def test_unverified_claim_cannot_be_relabelled(field):
    gate = ClarificationGate(SOURCE, {}, {'id': 'a', 'type': 'custom'}, entity_ids={'a', 'b'})
    rejected = gate.check({
        'kind': 'clarification', 'reason': 'capability_limit',
        'question': {'field': 'table.bordered', 'text': '是否接受使用默认边框？'},
        'claims': [{'claimId': 'border', 'target': {'componentType': 'table', 'field': 'bordered'},
                    'source': {'quote': '边框颜色参考 #9370DB'}, 'matchMode': 'reference',
                    'requestedValue': '#9370DB', 'unit': 'color'}],
    })
    assert rejected
    question = {'text': '改用无边框并确认图形尺寸？',
                'options': [{'value': 'a', 'label': '同意'}, {'value': 'b', 'label': '再改'}]}
    if field is not None:
        question['field'] = field
    assert gate.check({'kind': 'clarification', 'reason': 'missing_information', 'question': question})
    assert gate.check({'kind': 'clarification', 'reason': 'target_selection', 'question': question})
    assert gate.check({'kind': 'clarification', 'reason': 'target_selection',
                       'question': {'field': 'choice', 'text': '选择需编辑的组件',
                                    'options': [{'value': 'a', 'label': '甲'}, {'value': 'b', 'label': '乙'}]}}) is None


def test_table_border_roundtrip(tmp_path):
    before = {'id': 'table-a', 'type': 'table', 'title': '回归',
              'layout': {'x': 0, 'y': 0, 'w': 1, 'h': 1},
              'table': {'columns': [{'id': 'name', 'key': 'name', 'title': '名称'}],
                        'rows': [{'name': '晓'}]}}
    candidate = copy.deepcopy(before)
    style = {'color': '#345abc', 'opacity': 0.5, 'width': 2, 'scope': 'inner'}
    candidate['table']['borderStyle'] = style
    template = {'title': '样式测试', 'grid': {'columns': 1, 'rows': 1}, 'sections': [candidate]}
    assert not validate_component_changes_structured(before, candidate)[0]
    assert not [i for i in validate_full_definition(template) if i['severity'] == 'ERROR']
    for field, value in style.items():
        unit = {'color': 'color', 'width': 'px'}.get(field)
        fact = query_field_capability({'componentType': 'table', 'field': f'borderStyle.{field}'}, value, unit)
        assert fact['status'] == 'supported', fact
    for field, bad in [('color', 'url(/x)'), ('opacity', 1.1), ('width', True), ('scope', 'top')]:
        invalid = copy.deepcopy(candidate)
        invalid['table']['borderStyle'][field] = bad
        _, _, issues = validate_component_changes_structured(before, invalid)
        assert any(i.get('path') == f'table.borderStyle.{field}' for i in issues)
    with closing(Store(tmp_path / 'border.db')) as store:
        store.create_report('border', '样式测试', 'tester', {**template, 'sections': [before]}, clock.iso(clock.now()))
        workspace = WorkspaceService(store)
        workspace.save_draft('border', actor='tester', expected_revision=1, expected_row_version=1, definition=template)
        workspace.confirm_draft('border', actor='tester', expected_row_version=workspace.read_current('border')['rowVersion'])
        workspace.reopen_draft('border', actor='tester', expected_row_version=workspace.read_current('border')['rowVersion'])
        actual = workspace.read_current('border')['template']['sections'][0]
        assert actual['table']['borderStyle'] == style


def test_table_border_chrome():
    script = Path(__file__).resolve().parents[2] / 'frontend' / '验证' / 'table-border-check.cjs'
    run = subprocess.run(['node', str(script)], text=True, capture_output=True, timeout=25)
    assert run.returncode == 0, run.stdout + run.stderr
