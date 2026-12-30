import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from app.services.display_data_plan import evaluate_display_data_plan, validate_display_data_plan
from app.services.simulated_data import apply_supply_to_component
from tests.test_display_projection import good_component, display_service, _plan_results, report_template


def test_unknown_filter_is_not_an_empty_result():
    plan = good_component()['displayDataPlan']
    plan['outputs'][1]['where']['op'] = 'misspelled'
    assert any(p.endswith('.where.op') for p, _ in validate_display_data_plan(plan))


@pytest.mark.parametrize('angle,cw,filtered', [(30, True, True), (150, True, True),
                                                (30, False, True), (30, True, False)])
def test_worker_pie_facts(tmp_path, display_service, angle, cw, filtered):
    comp = good_component()
    chart = comp['custom']['items'][0]['options']
    chart['animation'] = False
    expected_ids = ['外环', '内环']
    assert [s['id'] for s in chart['series']] == expected_ids
    for series, start, direction in zip(chart['series'], [30, angle], [True, cw], strict=True):
        series.update(startAngle=start, clockwise=direction)
    if not filtered:
        comp['slotReferences'][0]['slotId'] = 'detail'
    rows = [dict(key=k, label=k, amount=v, color='#abcdef') for k, v in zip('xyz', [2, 0, 6])]
    values, issues, _ = evaluate_display_data_plan(comp['displayDataPlan'], {'groups': rows})
    assert not issues and values['total'] == 8
    filled = apply_supply_to_component(comp, _plan_results(values))
    assert [r['label'] for r in filled['custom']['items'][2]['table']['rows']] == list('xyz')
    expected = [2, 6] if filtered else [2, 0, 6]
    materialized = filled['custom']['items'][0]['options']['series']
    assert [s['id'] for s in materialized] == expected_ids
    assert [[d['value'] for d in s['data']] for s in materialized] == [expected, expected]
    template = report_template()
    template['sections'] = [filled]
    base = display_service['base_url']
    job = dict(baseUrl=base, pageUrl=base+'trial-render.html', artifactDir=str(tmp_path),
               targetId=comp['id'], payload=dict(template=template, targetId=comp['id']))
    worker = Path(__file__).resolve().parents[2] / 'frontend/验证/trial-render-worker.cjs'
    result = subprocess.run(['node', str(worker)], input=json.dumps(job), capture_output=True,
                            text=True, timeout=40, check=True)
    evidence = json.loads(result.stdout)
    assert evidence['status'] == 'ok', evidence.get('infraErrors')
    (tmp_path/'worker.json').write_text(result.stdout)
    assert evidence['components'][comp['id']]['tableRows'] == 3
    assert [c['path'] for c in evidence['charts']] == [['item-rings']]
    rings = evidence['charts'][0]['pieLayouts']
    assert len(rings) == 2, f'RING_COUNT: expected 2, got {len(rings)}'
    identities = [(r['seriesIndex'], r['seriesId']) for r in rings]
    assert identities == list(enumerate(expected_ids)), f'RING_IDENTITY: {identities}'
    expected_items = [(r['label'], r['amount'], r['amount'] > 0)
                      for r in rows if not filtered or r['amount'] != 0]
    for ring, start, sweep in zip(rings, [30, angle], [90, 90 if cw else -90], strict=True):
        assert ring['firstStartDeg'] % 360 == pytest.approx((-start) % 360)
        assert ring['firstSweepDeg'] == pytest.approx(sweep)
        assert ring['dataCount'] == len(expected) and ring['zeroCount'] == expected.count(0)
        assert [(d['name'], d['value'], d['visibleSector']) for d in ring['items']] == expected_items


def test_trial_review_receives_browser_measurements(tmp_path, display_service):
    from app.services.preview_renderer import PreviewRenderer
    from app.services.trial_service import TrialService
    from app.storage.sqlite_store import Store
    from tests.test_display_review import make_settings, _candidate_output, RING_TEXT

    comp = good_component()
    template = report_template()
    template['sections'][0] = dict(comp, title='before')
    settings = make_settings(tmp_path, display_service['port'])
    phases = {}
    trial = TrialService(Store(tmp_path/'trial.db'), report_id='probe', session_id='s',
                         request_id='r', target_id=comp['id'], base_version=1, user='tester',
                         baseline_template=template, user_text=RING_TEXT, renderer=PreviewRenderer(settings),
                         stage_callback=lambda stage, **meta: phases.update({stage: meta}))
    candidate = json.loads(_candidate_output(comp))
    out = asyncio.run(trial.execute(comp, candidate['supply'], requirements=candidate['requirements']))
    assert out.code == 'REVIEW_PENDING', (out.code, out.issues)
    facts = trial.review_request_message()['facts']
    assert len(facts['pieLayouts']) == 1
    series = facts['pieLayouts'][0]['series']
    assert series == out.render['charts'][0]['pieLayouts']
    assert [(s['seriesIndex'], s['seriesId'], s['dataCount'], s['zeroCount']) for s in series] == [
        (0, '外环', 4, 0), (1, '内环', 4, 0)]
    assert phases['trial_render_checked']['pieCounts'] == [
        dict(chartIndex=0, seriesIndex=i, dataCount=4, zeroCount=0) for i in (0, 1)]
    (tmp_path/'review-facts.json').write_text(json.dumps(facts, ensure_ascii=False, indent=2))
