"""Focused checks at the report agent's model boundary."""
import asyncio
import copy
import json
from pathlib import Path
import subprocess

import pytest

from app.services.component_contract import component_contract_issues
from app.services.design_trace import TraceContext
from app.services.display_requirements import EXPECT_TYPES
from app.tools.component_tools import make_tool_handlers
from tests.test_component_capability_gaps import AlwaysOkRenderer, make_trial
from tests.test_react_workflow import (
    _make_env, _script_final, _script_tool_call, _send, _valid_candidate_component,
)


@pytest.mark.parametrize('draft', ['none', 'valid', 'expired', 'other-target'])
def test_first_turn_uses_current_working_component(tmp_path, monkeypatch, draft):
    env = _make_env(tmp_path, monkeypatch)
    fake = env['fake']
    other_memory = 'OTHER_TARGET_MEMORY_SENTINEL'
    _script_final(env, '{"kind":"reply","reply":"ok"}')
    _send(env, other_memory, target='comp-b', mid='other-memory')
    candidate = _valid_candidate_component()
    candidate['title'] = 'DRAFT_COMPONENT_SENTINEL'
    if draft != 'none':
        if draft == 'other-target':
            candidate.update(id='comp-b', layout={'x': 2, 'y': 0, 'w': 2, 'h': 1})
        _script_final(env, json.dumps({'kind': 'candidate', 'componentAfter': candidate}))
        proposal = _send(env, '切换柱状图', target=candidate['id'], mid='seed')['proposal']
        assert proposal is not None
        if draft == 'expired':
            env['store'].update_proposal(proposal['proposalId'], {'base_version': 0})

    def read_calls(messages):
        return sum(call['function']['name'] == 'read_current_component'
                   for msg in messages for call in msg.get('tool_calls', []))

    # Unscripted fake path: measure separately from the deliberately requested read below.
    start = len(fake.received_turns)
    assert _send(env, '核对当前组件', mid='default')['status'] == 'COMPLETED'
    turns = fake.received_turns[start:]
    first = turns[0]
    text = json.dumps(first, ensure_ascii=False, separators=(',', ':'))
    default_reads = read_calls(turns[-1])
    print(f'G1 {draft}: first_chars={len(text)} default_reads={default_reads}')
    context = json.loads(next(msg['content'] for msg in first if msg['role'] == 'user'))
    assert [msg['role'] for msg in first] == ['system', 'user']
    assert (context['reportId'], context['targetId'], context['baseVersion']) == ('rpt-react', 'comp-a', 1)
    title = candidate['title'] if draft == 'valid' else '文本A'
    assert context['target']['title'] == title
    assert context['targetSource'] == ('pendingProposal' if draft == 'valid' else 'baseline')
    assert 'conditions' in context and 'memoryDigest' in context
    assert other_memory not in text and 'comp-b' not in text
    for key in ('dataSlots', 'slotReferences'):
        assert key in context['target']
        assert json.dumps(context, ensure_ascii=False).count(f'"{key}":') == 1
    assert 'contractExample' not in context
    assert ('targetType=bar' if draft == 'valid' else 'targetType=line') in '\n'.join(context['constraints'])
    styles = next(line for line in context['constraints'] if line.startswith('文本样式合法字段与范围：'))
    width = next(line for line in context['constraints'] if 'table.columns[].width' in line)
    assert all(s in width for s in ('40–600', 'swatch', '16–600', '整数', 'px'))
    size = next(line for line in context['constraints'] if 'swatch.size' in line)
    assert all(s in size for s in ('2–24', '默认 6', 'px', 'colorField', '#RRGGBB'))
    assert 'textDecoration' not in styles
    assert 'textAlign=left|center|right|justify' in styles
    assert default_reads == 0

    _script_tool_call(env, 'explicit-read', 'read_current_component', {'sections': ['references']})
    _script_final(env, '{"kind":"reply","reply":"ok"}')
    assert _send(env, '核对引用', mid='explicit')['status'] == 'COMPLETED'
    observation = fake.received_turns[-1][-1]
    assert (observation['role'], observation['tool_call_id']) == ('tool', 'explicit-read')
    result = json.loads(observation['content'])
    assert result['targetId'] == 'comp-a' and result['baselineVersion'] == 1
    assert result['references'] == context['target']['slotReferences']
    assert result['lastValidRevision'] is None
    assert {'component', 'slots', 'contractExample'}.isdisjoint(result)


def _preflight_component():
    return {'id': 'comp-a', 'title': 'Panel', 'type': 'custom', 'custom': {
        'grid': {'columns': 3, 'rows': 1}, 'overflow': 'scroll', 'items': [
            {'id': f't{i}', 'title': f'Table {i}', 'type': 'table',
             'layout': {'x': i, 'y': 0, 'w': 1, 'h': 1}, 'table': {'columns': []}}
            for i in range(3)]}}


@pytest.mark.parametrize('entry', ['candidate', 'tool'])
@pytest.mark.parametrize('broken', ['all', 'overflow', 'expect', 'border', 'none'])
def test_static_preflight_collects_independent_issues(entry, broken, monkeypatch):
    base = _preflight_component()
    supply_calls, render_calls = [], []
    class Renderer(AlwaysOkRenderer):
        async def render(self, *args, **kwargs):
            render_calls.append(True)
            return await super().render(*args, **kwargs)

    svc = make_trial({'sections': [base]}, renderer=Renderer())
    resolve = svc._resolve_supply
    def supply_spy(*args, **kwargs):
        supply_calls.append(True)
        return resolve(*args, **kwargs)
    monkeypatch.setattr(svc, '_resolve_supply', supply_spy)
    # Seed an accepted temporary working copy in the same request.
    assert asyncio.run(svc.execute(base)).ok
    last = svc.trial.last_valid.revision
    attempts = len(svc.trial.attempts)
    supply_calls.clear()
    render_calls.clear()
    after = copy.deepcopy(base)
    after['custom']['items'][2]['table'].update(bordered=False, cellStyle={'fontSize': 14})
    _MISSING = object()  # 「键不存在」哨兵：显式 null 与省略语义不同（P0-1.3）
    req = _MISSING
    expected = []
    if broken in ('all', 'overflow'):
        after['custom']['overflow'] = 'hidden'
        expected.append(('custom.overflow', 'hidden', {'scroll', 'clip'}))
    if broken in ('all', 'border'):
        after['custom']['items'][2]['table']['cellStyle']['borderColor'] = '#7894AA'
        expected.append(('custom.items[2].table.cellStyle.borderColor', '#7894AA', None))
    if broken in ('all', 'expect'):
        req = [{'id': 'r', 'source': {'quote': 'border'}, 'expect': {'type': 'table'}}]
        expected.append(('requirements[0].expect.type', 'table', EXPECT_TYPES))
    if entry == 'tool':
        handlers = asyncio.run(make_tool_handlers(None, None, {
            'reportId': 'r', 'targetId': 'comp-a', 'baseVersion': 1}, trial=svc))
        args = {'componentAfter': after}
        if req is not _MISSING:
            args['requirements'] = req
        result = asyncio.run(handlers['trial_component_change'](args)).data
    else:
        assert svc.reuse_if_same(after, None, requirements=req) is None \
            if req is not _MISSING else svc.reuse_if_same(after, None) is None
        if req is _MISSING:
            result = asyncio.run(svc.execute(after)).observation
        else:
            result = asyncio.run(svc.execute(after, requirements=req)).observation
    if not expected:
        assert result['ok'] and supply_calls and render_calls
        assert svc.trial.get_current_component()['custom']['items'][2]['table']['bordered'] is False
        return
    assert result['code'] == ('REQUIREMENTS_INVALID' if broken == 'expect' else 'CANDIDATE_INVALID')
    assert [i['path'] for i in result['issues']] == [p for p, _, _ in expected]
    for issue, (path, actual, allowed) in zip(result['issues'], expected):
        details = issue['details']
        assert details['path'] == path and details['code'] and details['actual'] == actual
        if allowed is not None:
            assert set(details['allowed']) == allowed
        else:
            # （20261226 交接）borderStyle 成为合法路径后，负例断言改为：
            # cellStyle.borderColor 仍是非法位置（消息含原字段名），且消息
            # 指引新合法位置 table.borderStyle（区分「写错位置」与「能力不可用」）
            assert 'cellStyle.borderColor' in issue['message']
            assert 'table.borderStyle' in issue['message']
    assert not supply_calls and not render_calls
    assert len(svc.trial.attempts) == attempts + 1
    assert svc.trial.last_valid.revision == result['lastValidRevision'] == last
    assert 'cellStyle' not in svc.trial.get_current_component()['custom']['items'][2]['table']
    if broken == 'all':
        details = [i['details'] for i in result['issues']]
        diagnostic = TraceContext.trial_diagnostics(details + details)
        assert diagnostic['issuesTotal'] == 6 and diagnostic['issuesTruncated']
        assert [i['path'] for i in diagnostic['issues']] == [p for p, _, _ in expected]
        assert all(i['actual'] == {'type': 'str'} for i in diagnostic['issues'])
        assert '#7894AA' not in json.dumps(diagnostic)
        print(f'G2 {entry}: {[(p, v) for p, v, _ in expected]}; {diagnostic}')


def test_invalid_scope_short_circuits():
    base = _preflight_component()
    svc = make_trial({'sections': [base]}, renderer=AlwaysOkRenderer())
    accepted = asyncio.run(svc.execute(base))
    assert accepted.ok
    plan = accepted.observation['supplyPlan']
    assert svc.reuse_if_same(base, plan) is accepted
    assert svc.reuse_if_same(base, plan, requirements=False) is None
    wrong = {**base, 'id': 'wrong'}
    assert svc.reuse_if_same(wrong, plan) is None
    after = {'id': 'wrong', 'custom': {'overflow': {'bad': 'shape'}}}
    result = asyncio.run(svc.execute(after, requirements=[{'expect': {'type': 'table'}}]))
    assert result.code == 'CANDIDATE_INVALID'
    assert [(i.stage, i.path) for i in result.issues] == [('scope', 'id')]
    assert len(svc.trial.attempts) == 1


def test_table_style_preflight_matches_renderer():
    styles = [
        ({'fontSize': 8, 'color': '#7894AA', 'fontWeight': 700, 'textAlign': 'justify'}, True),
        ({'backgroundColor': 'transparent', 'lineHeight': 3, 'padding': 48}, True),
        ({'fontSize': 7}, False), ({'fontSize': True}, False),
        ({'fontWeight': '700'}, False), ({'color': '#abc\n'}, False),
        ({'borderColor': '#7894AA'}, False), ({'inventedField': 'x'}, False), (None, False),
    ]
    tables = [{'columns': [], 'bordered': False, field: style}
              for field in ('headerStyle', 'cellStyle') for style, _ in styles]
    frontend = Path(__file__).resolve().parents[2] / 'frontend'
    script = '\n'.join((frontend / name).read_text(encoding='utf-8')
                       for name in ('text-components.js', 'data-components.js'))
    script += '\nconsole.log(JSON.stringify(' + json.dumps(tables) + '.map(t => !validateTableConfig(t))));'
    rendered = json.loads(subprocess.check_output(['node', '-e', script], text=True))
    assert rendered == [ok for _, ok in styles] * 2
    assert rendered == [not component_contract_issues({'type': 'table', 'table': t}) for t in tables]


@pytest.mark.parametrize('fmt,minimum', [('number', 40), ('swatch', 16)])
def test_table_column_width_preflight_matches_renderer(fmt, minimum):
    column = {'id': 'v', 'key': 'v', 'title': 'Value', 'format': fmt}
    if fmt == 'swatch':
        column['swatch'] = {'colorField': 'color'}
    cases = [({}, True), ({'width': minimum - 1}, False), ({'width': minimum}, True),
             ({'width': 40.0}, True), ({'width': 40.5}, False), ({'width': 600}, True),
             ({'width': 601}, False), ({'width': None}, False), ({'width': True}, False),
             ({'width': '120'}, False)]
    tables = [{'columns': [dict(column, **fields)]} for fields, _ in cases]
    frontend = Path(__file__).resolve().parents[2] / 'frontend'
    script = '\n'.join((frontend / n).read_text(encoding='utf-8')
                       for n in ('text-components.js', 'data-components.js'))
    script += '\nconsole.log(JSON.stringify(' + json.dumps(tables) + '.map(t => !validateTableConfig(t))));'
    accepted = json.loads(subprocess.check_output(['node', '-e', script], text=True))
    assert accepted == [ok for _, ok in cases]
    for table, ok in zip(tables, accepted):
        candidate = _preflight_component()
        candidate['custom']['items'][2]['table'] = table
        issues = component_contract_issues(candidate)
        assert [i['path'] for i in issues] == ([] if ok else ['custom.items[2].table.columns[0].width'])
        if not ok:
            assert issues[0]['actual'] == table['columns'][0]['width']
            assert f'{minimum}–600' in issues[0]['expected']


@pytest.mark.parametrize('entry', ['candidate', 'tool'])
def test_preflight_keeps_saved_draft(tmp_path, monkeypatch, entry):
    env = _make_env(tmp_path, monkeypatch)
    store = env['store']
    _script_final(env, json.dumps({'kind': 'candidate', 'componentAfter': _valid_candidate_component()}))
    proposal = _send(env, '切换柱状图', mid='seed-g2')['proposal']
    pid = proposal['proposalId']
    saved = store.get_proposal(pid)
    version = store.get_report('rpt-react')['current_version']
    revisions = store.conn.execute('SELECT COUNT(*) FROM proposal_revisions').fetchone()[0]
    after = _preflight_component()
    after.update(layout={'x': 0, 'y': 0, 'w': 2, 'h': 1})
    after['custom']['overflow'] = 'hidden'
    after['custom']['items'][2]['table']['cellStyle'] = {'borderColor': '#7894AA'}
    args = {'componentAfter': after, 'requirements': [
        {'id': 'r', 'source': {'quote': 'border'}, 'expect': {'type': 'table'}},
    ]}
    if entry == 'tool':
        _script_tool_call(env, 'g2-invalid', 'trial_component_change', args)
    else:
        _script_final(env, json.dumps({'kind': 'candidate', **args}))
    _script_final(env, '{"kind":"reply","reply":"指定边框色未满足"}')
    result = _send(env, 'border', mid='bad-g2')
    assert result.get('proposal') is None
    feedback = env['fake'].received_turns[-1][-1]['content']
    for path in ('custom.overflow', 'custom.items[2].table.cellStyle.borderColor', 'requirements[0].expect.type'):
        assert path in feedback
    assert store.get_report('rpt-react')['current_version'] == version
    assert store.get_proposal(pid) == saved
    assert store.conn.execute('SELECT COUNT(*) FROM proposal_revisions').fetchone()[0] == revisions


@pytest.mark.parametrize('entry', ['candidate', 'tool'])
@pytest.mark.parametrize('hard_color', [False, True], ids=['default-border', 'hard-color'])
def test_both_entries_repair_from_observation(tmp_path, monkeypatch, entry, hard_color):
    _check_preflight_repair(tmp_path, monkeypatch, entry, hard_color)


@pytest.mark.parametrize('entry', ['candidate', 'tool'])
def test_preflight_failure_cannot_drop_hard_requirement(tmp_path, monkeypatch, entry):
    _check_preflight_repair(tmp_path, monkeypatch, entry, True, drop_before_review=True)


@pytest.mark.parametrize('case', ['downgrade', 'rewrite', 'rename', 'retain', 'invalid',
                                  'fake-quote', 'duplicate', 'optional', 'new-request'])
def test_preflight_requirement_retention_boundaries(case):
    quote = '第三张表必须显示默认边框'
    req = {'id': 'border', 'source': {'quote': quote}, 'mandatory': True,
           'target': {'path': 'custom.items[2].table.bordered'},
           'expect': {'type': 'style', 'value': True}}
    base = _preflight_component()

    def new_request():
        return make_trial({'sections': [base]}, renderer=AlwaysOkRenderer(), user_text=quote)

    trial = new_request()
    bad = copy.deepcopy(base)
    bad['custom']['overflow'] = 'hidden'
    first = [copy.deepcopy(req)]
    followup = [copy.deepcopy(req)]
    if case == 'downgrade':
        followup[0]['mandatory'] = False
    elif case == 'rewrite':
        followup[0]['expect']['value'] = False
    elif case == 'rename':
        followup[0]['id'] = 'replacement'
    elif case == 'invalid':
        first[0]['passed'] = True
    elif case == 'fake-quote':
        first[0]['source']['quote'] = '用户没说过的话'
    elif case == 'duplicate':
        first.append(dict(req, id=' border '))
    elif case == 'optional':
        first[0]['mandatory'] = False

    assert asyncio.run(trial.execute(bad, requirements=first)).code == 'CANDIDATE_INVALID'
    fixed = copy.deepcopy(base)
    fixed['custom']['items'][2]['table']['bordered'] = True
    if case == 'new-request':
        assert asyncio.run(trial.execute(fixed, requirements=[])).code == 'REQUIREMENTS_UNMET'
        trial = new_request()
    if case in {'downgrade', 'rewrite', 'rename'}:
        rejected = asyncio.run(trial.execute(fixed, requirements=followup))
        assert rejected.code == 'REQUIREMENTS_UNMET'
        assert [i.details['requirementId'] for i in rejected.issues] == ['border']
        followup = [req]
    if case in {'invalid', 'fake-quote', 'duplicate', 'optional', 'new-request'}:
        assert asyncio.run(trial.execute(fixed, requirements=[])).ok
        return

    asyncio.run(trial.execute(fixed, requirements=followup))
    review = trial.review_request_message()
    assert review and [r['id'] for r in review['requirements']] == ['border']
    verdict = trial.adjudicate_review({'reviewId': review['reviewId'], 'omissions': [], 'findings': [
        {'requirementId': 'border', 'met': True, 'evidence': '默认边框已开启'}]})
    assert verdict['ok']
    accepted = verdict['outcome']
    plan = accepted.observation['supplyPlan']
    assert trial.reuse_if_same(accepted.component_after, plan, requirements=[]) is None
    assert trial.reuse_if_same(accepted.component_after, plan, requirements=followup) is accepted


def test_failed_attempt_retains_new_verified_requirement(monkeypatch):
    base = _preflight_component()
    border = {'id': 'border', 'source': {'quote': '显示边框'}, 'mandatory': True,
              'target': {'path': 'custom.items[2].table.bordered'},
              'expect': {'type': 'style', 'value': True}}
    font = {'id': 'font', 'source': {'quote': '字号16'}, 'mandatory': True,
            'target': {'path': 'custom.items[2].table.cellStyle.fontSize'},
            'expect': {'type': 'style', 'value': 16}}
    supplies, renders = [], []

    class Renderer(AlwaysOkRenderer):
        async def render(self, *args, **kwargs):
            renders.append(True)
            return await super().render(*args, **kwargs)

    trial = make_trial({'sections': [base]}, renderer=Renderer(), user_text='显示边框，字号16')
    resolve = trial._resolve_supply

    def supply_spy(*args, **kwargs):
        supplies.append(True)
        return resolve(*args, **kwargs)

    monkeypatch.setattr(trial, '_resolve_supply', supply_spy)
    broken = copy.deepcopy(base)
    broken['custom']['overflow'] = 'hidden'
    first = asyncio.run(trial.execute(broken, requirements=[border]))
    assert first.code == 'CANDIDATE_INVALID'
    assert any(issue.path == 'custom.overflow' for issue in first.issues)

    fixed = copy.deepcopy(base)
    fixed['custom']['items'][2]['table'].update(bordered=True, cellStyle={'fontSize': 16})
    second = asyncio.run(trial.execute(fixed, requirements=[font]))
    assert second.code == 'REQUIREMENTS_UNMET'
    assert [issue.details['requirementId'] for issue in second.issues] == ['border']
    assert not supplies and not renders

    third = asyncio.run(trial.execute(fixed, requirements=[border]))
    assert third.code == 'REQUIREMENTS_UNMET'
    assert [issue.details['requirementId'] for issue in third.issues] == ['font']
    assert trial.review_request_message() is None
    assert not supplies and not renders

    fourth = asyncio.run(trial.execute(fixed, requirements=[border, font]))
    assert fourth.code == 'REVIEW_PENDING'
    review = trial.review_request_message()
    assert review is not None
    assert [req['id'] for req in review['requirements']] == ['border', 'font']
    assert len(supplies) == len(renders) == 1


@pytest.mark.parametrize('prior_attempt', [False, True], ids=['same-batch', 'old-id-present'])
def test_retains_distinct_requirement_ids_submitted_together(prior_attempt):
    base = _preflight_component()
    border_render = {
        'id': 'border-render', 'source': {'quote': '显示边框'}, 'mandatory': True,
        'target': {'path': 'custom.items[2].table.bordered'},
        'expect': {'type': 'style', 'value': True}, 'evidence': 'render',
    }
    border_table = dict(border_render, id='border-table', evidence='table')
    trial = make_trial({'sections': [base]}, renderer=AlwaysOkRenderer(), user_text='显示边框')
    broken = copy.deepcopy(base)
    broken['custom']['overflow'] = 'hidden'
    if prior_attempt:
        assert asyncio.run(trial.execute(broken, requirements=[border_render])).code == 'CANDIDATE_INVALID'
    both = [border_render, border_table]
    assert asyncio.run(trial.execute(broken, requirements=both)).code == 'CANDIDATE_INVALID'

    fixed = copy.deepcopy(base)
    fixed['custom']['items'][2]['table']['bordered'] = True
    omitted = asyncio.run(trial.execute(fixed, requirements=[border_render]))
    assert omitted.code == 'REQUIREMENTS_UNMET'
    assert [issue.details['requirementId'] for issue in omitted.issues] == ['border-table']
    assert trial.review_request_message() is None

    assert asyncio.run(trial.execute(fixed, requirements=both)).code == 'REVIEW_PENDING'
    assert [req['id'] for req in trial.review_request_message()['requirements']] == [
        'border-render', 'border-table',
    ]


def test_retains_distinct_evidence_across_failed_attempts():
    base = _preflight_component()
    trial = make_trial({'sections': [base]}, renderer=AlwaysOkRenderer(), user_text='显示边框')
    render = {'id': 'border-render', 'source': {'quote': '显示边框'}, 'mandatory': True,
              'target': {'path': 'custom.items[2].table.bordered'},
              'expect': {'type': 'style', 'value': True}, 'evidence': 'render'}
    table = dict(render, id='border-table', evidence='table')
    broken = copy.deepcopy(base)
    broken['custom']['overflow'] = 'hidden'
    assert asyncio.run(trial.execute(broken, requirements=[render])).code == 'CANDIDATE_INVALID'

    fixed = copy.deepcopy(base)
    fixed['custom']['items'][2]['table']['bordered'] = True
    for submitted, missing in [(table, 'border-render'), (render, 'border-table')]:
        result = asyncio.run(trial.execute(fixed, requirements=[submitted]))
        assert result.code == 'REQUIREMENTS_UNMET'
        assert [issue.details['requirementId'] for issue in result.issues] == [missing]
        assert trial.review_request_message() is None

    assert asyncio.run(trial.execute(fixed, requirements=[render, table])).code == 'REVIEW_PENDING'
    assert [req['id'] for req in trial.review_request_message()['requirements']] == ['border-render', 'border-table']


def _check_preflight_repair(tmp_path, monkeypatch, entry, hard_color, *, drop_before_review=False):
    monkeypatch.setenv('AGENT_IMPL', 'fake')
    monkeypatch.setenv('REPORT_TEST_SUPPORT', '1')
    monkeypatch.setenv('REPORT_ENV_FILE', str(tmp_path / 'no.env'))
    monkeypatch.setenv('REPORT_SESSION_DB_PATH', str(tmp_path / 'import.db'))
    monkeypatch.setenv('REPORT_LOG_DIR', str(tmp_path / 'logs'))
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.fake_model import FakeModelClient, ModelToolCall, ModelTurn
    from app.main import create_app
    from app.services import clock
    from app.services.trial_service import TrialService
    from app.storage.sqlite_store import Store
    from tests.test_chat_streaming import _parse_block
    from tests.test_react_workflow import react_template

    settings = Settings()
    settings.session_db_path = tmp_path / 'g3.db'
    settings.log_dir = tmp_path / 'logs'
    # （20261226 交接）borderStyle.color 成为合法可行路径后，「精确色」不再
    # 是真实受限；hard_color 场景改用**确实受限**的 swatch.size=48px（范围
    # 2–24、无替代），保留「复核拒绝→REQUIREMENTS_UNMET→降级取舍问用户」
    # 全链；#7894AA 边框经 borderStyle.color 直接可行（invalid 负例仍保留
    # cellStyle.borderColor 非法位置）。
    quote = ('第三张表的颜色方块尺寸必须 48px' if hard_color
             else '第三张表允许使用默认边框')
    text = f'展示三张表；{quote}。'
    color_path = 'custom.items[2].table.cellStyle.borderColor'
    expected = [('custom.overflow', 'hidden'), (color_path, '#7894AA'),
                ('requirements[0].expect.type', 'table')]
    fixed = _preflight_component()
    fixed.update(layout={'x': 0, 'y': 0, 'w': 2, 'h': 1})
    fixed['custom']['items'][2]['table']['bordered'] = True
    invalid = copy.deepcopy(fixed)
    invalid['custom']['overflow'] = 'hidden'
    invalid['custom']['items'][2]['table']['cellStyle'] = {'borderColor': '#7894AA'}
    initial_req = {'id': 'border', 'source': {'quote': '第三张表'}, 'expect': {'type': 'table'}}
    requirement = {'id': 'border', 'source': {'quote': quote}, 'mandatory': True,
                   'target': ({'componentType': 'table', 'columnFormat': 'swatch',
                               'field': 'columns[].swatch.size'} if hard_color
                              else {'path': 'custom.items[2].table.bordered'}),
                   'expect': {'type': 'style', 'value': 48 if hard_color else True}}
    unmet = '色块尺寸 48px 超出支持范围 2–24px，且无等效表示。'
    turns, checkpoint, renders, supplies = [], {}, [], []

    def final(**fields):
        return ModelTurn(content=json.dumps(fields, ensure_ascii=False))

    def submit(component, requirements, call_id):
        args = {'componentAfter': component, 'requirements': requirements}
        if entry == 'tool':
            return ModelTurn(content='', tool_calls=[ModelToolCall(id=call_id, name='trial_component_change',
                                                       arguments=json.dumps(args, ensure_ascii=False))])
        return final(kind='candidate', **args)

    def feedback(message, call_id):
        if entry == 'tool':
            assert (message['role'], message['tool_call_id']) == ('tool', call_id)
            return json.loads(message['content'])
        assert message['role'] == 'user' and message['content'].startswith('试做未通过')
        return json.loads(message['content'].rsplit('\n', 1)[-1])

    async def call_turn(self, messages, **kwargs):
        turns.append(copy.deepcopy(messages))
        step = len(turns)
        message = messages[-1]
        if hard_color and step > (3 if drop_before_review else 5):
            notice = json.loads(message['content'])
            if notice['kind'] == 'clarification_feedback':
                assert not notice['issues'], notice
                assert [(f['claimId'], f['status'], f['field']) for f in notice['facts']] == [
                    ('border', 'limited', 'columns[].swatch.size')]
            else:
                assert notice['kind'] == 'clarification_evidence_request', notice
            return final(kind='clarification', reason='capability_limit', claims=[{
                'claimId': 'border', 'source': {'quote': quote, 'strengthQuote': '必须'},
                'target': {'componentType': 'table', 'columnFormat': 'swatch',
                           'field': 'columns[].swatch.size'},
                'requestedValue': 48, 'unit': 'px', 'matchMode': 'exact',
            }], question={'text': unmet + '可以改用默认尺寸吗？', 'options': [
                {'value': 'preview', 'label': '先预览'}, {'value': 'revise', 'label': '调整这项要求'},
            ]})
        if step == 1:
            if drop_before_review:
                return submit(invalid, [dict(initial_req, id='bad-type'), requirement], 'invalid')
            return submit(invalid, [initial_req], 'invalid')
        if step == 2:
            details = feedback(message, 'invalid')['issues']
            checkpoint['initial'] = [(i['details']['path'], i['details']['actual']) for i in details]
            checkpoint['before_repair'] = (len(supplies), len(renders))
            if (checkpoint['initial'] != expected
                    or set(details[0]['details']['allowed']) != {'scroll', 'clip'}
                    or set(details[2]['details']['allowed']) != EXPECT_TYPES
                    or 'cellStyle.borderColor' not in details[1]['message']
                    or 'table.borderStyle' not in details[1]['message']):
                return final(kind='reply', reply='反馈不完整，不能修正')
            return submit(fixed, [] if drop_before_review else [requirement], 'repaired')
        if step == 3:
            if drop_before_review:
                rejected = feedback(message, 'repaired')
                if entry == 'tool' and rejected.get('ok'):
                    return final(kind='candidate', componentAfter=fixed, requirements=[])
                checkpoint['drop'] = rejected['issues']
                return final(kind='clarification', question={'text': unmet + '可以改用默认边框吗？'})
            review = json.loads(message['content'])
            assert review['role'] == 'review-request' and review['facts']['renderStatus'] == 'ok'
            assert review['requirements'] == [{'id': 'border', 'quote': quote,
                                               'mandatory': True, 'expect': requirement['expect']}]
            return final(kind='review', reviewId=review['reviewId'], omissions=[], findings=[
                {'requirementId': 'border', 'met': not hard_color,
                 'evidence': unmet if hard_color else '试做定义已开启默认边框'}])
        if step == 4 and hard_color:
            assert 'REQUIREMENTS_UNMET' in message['content'] and unmet in message['content']
            # Resubmit the drawable default without the rejected mandatory item.
            # The real pipeline, not this script, must prevent a degraded draft.
            return submit(fixed, [], 'dropped')
        if step == 5 and hard_color:
            if entry == 'tool' and json.loads(message['content']).get('ok'):
                return final(kind='candidate', componentAfter=fixed)
            checkpoint['drop'] = feedback(message, 'dropped')['issues']
            return final(kind='clarification', question={'text': unmet + '可以改用默认边框吗？'})
        return final(kind='reply', reply='意外的模型轮次')

    class Renderer(AlwaysOkRenderer):
        async def render(self, *args, **kwargs):
            renders.append(True)
            return await super().render(*args, **kwargs)

    resolve_supply = TrialService._resolve_supply

    def supply_spy(self, *args, **kwargs):
        supplies.append(True)
        return resolve_supply(self, *args, **kwargs)

    monkeypatch.setattr(FakeModelClient, 'call_turn', call_turn)
    monkeypatch.setattr(TrialService, '_resolve_supply', supply_spy)
    store = Store(settings.session_db_path)
    try:
        store.create_report('rpt-g3', 'G3', 'tester', react_template(), clock.iso(clock.now()))
        with TestClient(create_app(settings=settings, store=store, renderer=Renderer())) as client:
            root = '/api/reports/rpt-g3'

            def read(path):
                response = client.get(path)
                assert response.status_code == 200, response.text
                return response.json()

            before = read(root)
            with client.stream('POST', root + '/component/chat/stream', json={
                'message': text, 'clientMessageId': 'g3', 'targetId': 'comp-a',
            }) as response:
                assert response.status_code == 200, response.read()
                assert response.headers['content-type'].startswith('text/event-stream')
                events = [e for block in response.read().decode().split('\n\n')
                          if (e := _parse_block(block)) is not None]
            terminal = [e for e in events if e['event'] in ('final', 'error')]
            assert [e['event'] for e in terminal] == ['final']
            result = terminal[0]['json']['data']['result']
            stages = [e['json']['data'] for e in events if e['event'] == 'stage']
            stages_by_name = [d['stage'] for d in stages]
            tool_count = sum(d['stage'] == 'tool_started' for d in stages)
            print(f'G3 {entry} hard={hard_color}: feedback={checkpoint}, model={len(turns)}, '
                  f'tool={tool_count}, supply={len(supplies)}, render={len(renders)}, final={result["status"]}')
            assert checkpoint['initial'] == expected and checkpoint['before_repair'] == (0, 0)
            rejected = next(d for d in stages if d['status'] == 'failed' and
                            d['stage'] == ('tool_finished' if entry == 'tool' else 'trial_rejected'))
            assert [i['path'] for i in rejected['diagnostics']['issues']] == [p for p, _ in expected]
            session = read(root + '/component/session?targetId=comp-a')
            status = read(root + '/component/requests/by-message/g3')
            after = read(root)
            assert after['version'] == before['version'] == 1 and after['template'] == before['template']
            assert status['status'] == result['status']
            if drop_before_review:
                pending = session['pendingProposal']
                print(f'{entry}: final={result["status"]}, pending={bool(pending)}, version={after["version"]}')
                assert (result['status'], bool(result.get('proposal')), bool(pending)) == (
                    'WAITING_CLARIFICATION', False, False)
                assert status['question']['questionId'] == result['question']['questionId']
                assert unmet in result['question']['text']
                assert [(i['details']['code'], i['details']['requirementId'])
                        for i in checkpoint['drop']] == [('REQUIREMENTS_UNMET', 'border')]
                assert not renders and not supplies
                assert 'review_pending' not in stages_by_name
                return
            assert stages.index(rejected) < stages_by_name.index('review_pending')
            if hard_color:
                assert result['status'] == 'WAITING_CLARIFICATION', result
                assert unmet in result['question']['text']
                assert status['question']['questionId'] == result['question']['questionId']
                assert result.get('proposal') is None and session['pendingProposal'] is None
                assert checkpoint['drop'][0]['details']['code'] == 'REQUIREMENTS_UNMET'
                assert 'review_accepted' not in stages_by_name and 'candidate_validated' not in stages_by_name
            else:
                assert result['status'] == 'COMPLETED', result
                assert stages_by_name.index('review_pending') < stages_by_name.index('review_accepted')
                proposal, pending = result['proposal'], session['pendingProposal']
                assert pending['proposalId'] == proposal['proposalId']
                assert pending['proposalRevision'] == proposal['proposalRevision']
                assert pending['status'] == 'WAITING_CONFIRMATION'
                revision = client.post(root + f'/component/proposals/{pending["proposalId"]}/preview',
                                       json={'proposalRevision': pending['proposalRevision']})
                assert revision.status_code == 200, revision.text
                saved = revision.json()
                assert saved['proposalRevision'] == pending['proposalRevision']
                custom = saved['componentAfter']['custom']
                assert custom['overflow'] == 'scroll'
                table = custom['items'][2]['table']
                assert table['bordered'] is True and 'borderColor' not in (table.get('cellStyle') or {})
                print(f'G3 readback: proposal={pending["proposalId"]} r{pending["proposalRevision"]}, version=1')
            assert len(renders) == len(supplies) == 1
            assert tool_count == ((3 if hard_color else 2) if entry == 'tool' else 0)
    finally:
        store.close()
