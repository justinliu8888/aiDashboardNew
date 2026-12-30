import pytest

from app.services.display_requirements import normalize_requirements
from app.tools.component_tools import tool_declarations


def test_unknown_metric_cannot_enter_the_review_checklist():
    text = '表格有 5 行'
    requirements, issues = normalize_requirements([{
        'id': 'rows', 'source': {'quote': text},
        'expect': {'type': 'geometry', 'metric': 'rowCounts', 'value': 5},
    }], user_text=text, component={'type': 'table'})

    assert not requirements
    assert [(issue.path, issue.details['code']) for issue in issues] == [
        ('requirements[0].expect.metric', 'REQUIREMENT_METRIC_UNKNOWN'),
    ]


@pytest.mark.parametrize('text', ['表格由 5 行 2 列组成', 'The table must have 5 rows and 2 columns'])
def test_table_clause_needs_both_independent_measurements(text):
    row = dict(id='rows', source={'quote': text}, expect={'type': 'geometry', 'metric': 'rowCount', 'value': 5})
    col = dict(id='columns', source={'quote': text}, expect={'type': 'geometry', 'metric': 'columnCount', 'value': 2})
    kwargs = {'user_text': text, 'component': {'type': 'table'}}
    accepted, issues = normalize_requirements([row], **kwargs)
    assert [item['id'] for item in accepted] == ['rows']
    assert [(issue.path, issue.details['metric']) for issue in issues] == [('requirements', 'columnCount')]
    assert normalize_requirements([row, col], **kwargs)[1] == []


@pytest.mark.parametrize('metric,value,extra,target,field', [
    ('rowCount', True, {}, {}, 'expect.value'),
    ('tableWidth', 80, {'unit': '%'}, {}, 'expect.unit'),
    ('tableWidth', 80, {'tolerance': 20}, {}, 'expect.tolerance'),
    ('borderScope', 'diagonal', {}, {}, 'expect.value'),
    ('columnWidth', 24, {}, {}, 'target.columnIndex'),
    ('columnWidth', 24, {}, {'columnIndex': 0}, None),
    ('innerRadius', 24, {}, {}, 'target.path'),
])
def test_bad_explicit_metric_has_a_correctable_field_path(metric, value, extra, target, field):
    text = '调整表格展示'
    req = dict(id='metric', source={'quote': text}, target=target,
               expect=dict(type='geometry', metric=metric, value=value, **extra))
    accepted, issues = normalize_requirements([req], user_text=text, component={'type': 'table'})
    if field:
        assert not accepted
        assert [(issue.path, issue.details['code']) for issue in issues] == [
            (f'requirements[0].{field}', 'REQUIREMENT_METRIC_INVALID'),
        ]
    else:
        assert not issues
        assert accepted[0]['expect']['value'] == 24


def test_tool_advertises_units_and_selectors_from_public_contract():
    # Tool declarations are what the actual model receives, not a private helper.
    trial = next(tool for tool in tool_declarations() if tool['function']['name'] == 'trial_component_change')
    description = trial['function']['parameters']['properties']['requirements']['description']
    row = next(line for line in description.splitlines() if line.startswith('swatchWidth:'))
    assert 'columnIndex' in row and 'unit=px' in row and 'tolerance=1' in row
    assert 'columns[].swatch.size' in row


def test_metric_coverage_does_not_guess_from_conditions_or_ranges():
    text = '如果有明细，表格显示 5 行。每行高度 16px 至 22px。'
    assert normalize_requirements([], user_text=text, component={'type': 'table'}) == ([], [])
