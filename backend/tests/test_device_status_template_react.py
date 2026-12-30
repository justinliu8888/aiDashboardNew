"""G2: exercise the template tool through the ReAct agent."""
import asyncio
import json

import pytest

from app.services.design_trace import DesignTraceService
from app.services.preview_renderer import PreviewRenderer
from tests.component222_stream_evidence import SOURCE, TRACE, replay
from tests.test_component222_browser_probe import static_server
from tests.test_display_review import (
    RING_REQS, RING_TEXT, _ReviewSubstClient, _SkippedRenderer, _candidate_output,
    _ring_candidate, make_env, make_settings,
)


@pytest.mark.parametrize('mode', ['default', 'explicit-empty', 'unrecognized', 'override', 'geometry-mismatch',
                                  'program', 'duplicate-omission', 'unsupported', 'render-skipped', 'empty-ring'])
def test_original_template_defaults_reach_agent_review(tmp_path, monkeypatch, static_server, mode):
    sample = replay._read_source(str(SOURCE), TRACE)
    text, target = sample['text'], sample['target_id']
    rows = replay._source_oracle(text, frozen=True)['rows']
    definition = json.loads(sample['definition_json'])
    settings = make_settings(tmp_path, 18999, round_model_budget=2, render_base_url=static_server)
    measured = mode in {'default', 'geometry-mismatch', 'program', 'duplicate-omission', 'unsupported'}
    env = make_env(tmp_path, monkeypatch,
                   renderer=PreviewRenderer(settings) if measured else _SkippedRenderer(),
                   settings=settings, template=definition)
    fake = _ReviewSubstClient()
    env['agent'].swap_model_client(fake)
    for version in range(1, sample['base_version']):
        env['store'].commit_version('rpt-display', definition, 'Fixture baseline', 'tester',
                                    '2026-12-29T00:00:00+00:00', version)
    answer = {'kind': 'review', 'reviewId': 'PLACEHOLDER', 'findings': [], 'omissions': [],
              'templateScope': {'met': True, 'evidence': '核对剩余布局、文案和交互'}}
    if mode in {'program', 'empty-ring'}:
        if mode == 'empty-ring':
            rows = [{**r, 'value': 0} for r in rows]
        text = '使用两个同心环形饼图构成双层圆环。\n' + '\n'.join(
            f"{r['label']} {r['value']} {r['color']}" for r in rows)
    if mode == 'duplicate-omission':
        answer['omissions'] = [{'quote': '使用两个同心环形饼图构成双层圆环。', 'suggest': '检查同心'}]
    if mode == 'unsupported':
        text += '\n必须新增一张折线图。'
        answer['templateScope'] = {'met': False, 'evidence': '模板不支持额外折线图'}
    fake.scripted_turns.extend([
        {'tool_calls': [{'id': 'original-template', 'name': 'trial_component_change', 'arguments': {
            'templateId': 'device_status_double_ring', 'templateArgs': {
                'rows': [{'status': r['label'], 'units': r['value'], 'tint': r['color']} for r in rows],
                'exampleRef': {'messageId': 'current', 'quote':
                               f"正常 {rows[0]['value']} {rows[0]['color']}"
                               if mode in {'program', 'empty-ring'} else '正常：74 个'},
            },
            **({'requirements': []} if mode == 'explicit-empty' else {}),
            **({'requirements': [{'id': 'template-concentric'}]} if mode == 'override' else {}),
        }}]},
        {'content': json.dumps(answer)},
    ])
    if mode == 'geometry-mismatch':
        text = text.replace('整体组件宽度约30%', '整体组件宽度约45%')
    elif mode == 'unrecognized':
        text = RING_TEXT.replace('正常 74 #CCFF75', '正常：74 个 #CCFF75')
    result = asyncio.run(env['agent'].handle_message('rpt-display', 'tester', {
        'message': text,
        'targetId': target, 'clientMessageId': 'original-template-message',
    }))
    if mode == 'program':
        assert len(fake.received_turns) == 1
        assert result['status'] == 'COMPLETED', result
        receipt = env['store'].get_revision(result['proposal']['proposalId'], 1)['trial_receipt']
        assert receipt['reviewProof']['source'] == 'template-program'
        assert receipt['reviewProof']['programVerdicts'][0]['verdict'] == 'met'
        assert env['store'].get_definition('rpt-display') == definition
        return
    messages = fake.received_turns[1]
    reviews = [json.loads(m['content']) for m in messages
               if m['role'] == 'user' and m['content'].startswith('{"role": "review-request"')]
    if mode in {'default', 'duplicate-omission', 'unsupported'}:
        assert [m['role'] for m in messages] == ['system', 'user']
        review, = reviews
        assert review['reviewSource'] == 'template-scoped'
        assert review['requirements'] == []
        assert '不显示任何操作工具栏' in review['uncoveredText']
        assert review['facts']['declaredOutputs']['total'] == 95
        required_metrics = {'concentric', 'centerXPct', 'centerYPct', 'outerRadius', 'innerRadius', 'ringGap',
                            'startDeg', 'clockwise',
                            'paintedZeroCount', 'labelsComplete', 'rowCount', 'columnCount', 'hasHeader',
                            'tableWidth', 'tableHeight', 'rowHeight', 'columnWidth', 'swatchWidth', 'swatchHeight',
                            'bordered', 'borderScope'}
        verdicts = review['facts']['programVerdicts']
        assert {v['metric'] for v in verdicts} == required_metrics
        assert all(v['evidenceRef'] for v in verdicts)
        assert all(v['verdict'] == 'met' for v in verdicts)
        assert len(fake.received_turns) == 2
        if mode == 'default':
            assert result['status'] == 'COMPLETED', result
            proposal = result['proposal']
            assert proposal['proposalRevision'] == 1
            assert env['store'].get_proposal(proposal['proposalId'])['status'] == 'WAITING_CONFIRMATION'
            proof = env['store'].get_revision(proposal['proposalId'], 1)['trial_receipt']['reviewProof']
            assert proof['source'] == 'template-scoped'
            assert {v['requirementId'] for v in verdicts} == {r['id'] for r in proof['requirements']}
            assert all(r['mandatory'] and text.count(r['source']['quote']) == 1 for r in proof['requirements'])
        else:
            assert result['status'] == 'FAILED'
            if mode == 'unsupported':
                assert '必须新增一张折线图。' in review['uncoveredText']
    else:
        receipt, = [json.loads(m['content']) for m in messages if m.get('tool_call_id') == 'original-template']
        expected = {'override': 'REQUIREMENTS_INVALID', 'geometry-mismatch': 'TEMPLATE_CHECK_FAILED',
                    'render-skipped': 'TEMPLATE_CHECK_FAILED', 'empty-ring': 'TEMPLATE_EMPTY_RING'}.get(mode, 'PLAN_REQUIRED')
        assert receipt['code'] == expected, receipt
        if mode == 'geometry-mismatch':
            assert {(i['details']['requirementId'], i['details']['expected'], i['details']['verdict'])
                    for i in receipt['issues']} == {
                ('template-centerXPct-outer', 45, 'unmet'), ('template-centerXPct-inner', 45, 'unmet')}
        assert not reviews
    if mode != 'default':
        assert not result.get('proposal')
    assert env['store'].get_report('rpt-display')['current_version'] == 8
    assert env['store'].get_definition('rpt-display') == definition


def test_g2_template_react_recovers_and_reviews_without_candidate_reemission(tmp_path, monkeypatch, static_server):
    settings = make_settings(tmp_path, 18999, round_model_budget=5, render_base_url=static_server)
    sample = replay._read_source(str(SOURCE), TRACE)
    target = sample['target_id']
    env = make_env(tmp_path, monkeypatch, renderer=PreviewRenderer(settings), settings=settings,
                   template=json.loads(sample['definition_json']))
    fake = _ReviewSubstClient()
    env["agent"].swap_model_client(fake)
    template_id = "device_status_double_ring"
    mid = "g2-original"
    trace = DesignTraceService(env["store"]).begin(
        user="tester", operation="component_design", report_id="rpt-display", client_message_id=mid,
    )

    class Observer:
        stage = staticmethod(trace.observe)

        async def model_delta(self, text, call_index):
            pass

    observer = Observer()
    observer.trace = trace
    rows = [{"status": status, "units": units, "tint": tint} for status, units, tint in (
        ("正常", 74, "#CCFF75"), ("故障", 13, "#FF595E"), ("危险", 3, "#FFD58A"),
        ("未知", 5, "#D5E5F2"), ("禁止", 0, "#000000"),
    )]
    args = {"templateId": template_id, "templateArgs": {
        "rows": rows, "exampleRef": {"messageId": "current", "quote": "正常 74 #CCFF75"},
    }, "requirements": RING_REQS}
    for call_id, payload in (
        ("mixed", {**args, "componentAfter": None}),
        ("bad-source", {**args, "templateArgs": {**args["templateArgs"],
                          "rows": [{**rows[0], "units": 75}, *rows[1:]]}}),
        ("valid", args),
    ):
        fake.scripted_turns.append({"tool_calls": [{
            "id": call_id, "name": "trial_component_change", "arguments": payload,
        }]})
    fake.scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "total=95"}],
        "omissions": [],
        "templateScope": {"met": True, "evidence": "核对左右布局及样例"},
    })})
    result = asyncio.run(env["agent"].handle_message(
        "rpt-display", "tester", {"message": RING_TEXT, "targetId": target, "clientMessageId": mid},
        observer=observer,
    ))
    assert result["status"] == "COMPLETED", result
    for messages, call_id, code in zip(fake.received_turns[1:3], ("mixed", "bad-source"),
                                       ("TEMPLATE_INVALID", "TEMPLATE_PROVENANCE_INVALID"), strict=True):
        error = next(json.loads(m["content"]) for m in messages if m.get("tool_call_id") == call_id)
        assert error["ok"] is False and error["code"] == code
        assert all(issue["details"]["retryable"] for issue in error["issues"])
    messages = fake.received_turns[-1]
    review, = [json.loads(m["content"]) for m in messages
               if m["role"] == "user" and m["content"].startswith('{"role": "review-request"')]
    assert [m['role'] for m in messages] == ['system', 'user']
    assert review['candidateIdentity']['targetId'] == target
    assert review['candidateIdentity']['trialRevision'] == review['candidateIdentity']['baseVersion'] == 1
    assert review["facts"]["declaredOutputs"]["total"] == 95
    assert review['reviewSource'] == 'template-scoped'
    events = env["store"].list_trace_events(trace.trace_id)
    trial = next(e["meta"] for e in events if e["stage"] == "trial_requirement_state"
                 and e["meta"].get("toolCallId") == "valid")
    assert trial["entry"] == "tool-template" and trial["templateId"] == template_id
    assert trial['reviewId'] == review['reviewId']
    assert trial["componentHash"] and trial["supplyHash"]
    attempts = [e["meta"] for e in events if e["stage"] == "trial_requirement_state"]
    assert [event["trialCode"] for event in attempts] == [
        "TEMPLATE_INVALID", "TEMPLATE_PROVENANCE_INVALID", "REVIEW_PENDING",
    ]
    persisted = env["store"].get_revision(result["proposal"]["proposalId"], 1)["trial_receipt"]
    assert persisted["templateId"] == template_id
    assert persisted["proof"]["componentHash"] == trial["componentHash"]
    assert persisted["proof"]["supplyHash"] == trial["supplyHash"]


def test_freeform_candidate_keeps_open_review(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, renderer=_SkippedRenderer(),
                   settings=make_settings(tmp_path, 18999, round_model_budget=2))
    fake = _ReviewSubstClient()
    env['agent'].swap_model_client(fake)
    fake.scripted_turns.append({'content': _candidate_output(_ring_candidate())})
    result = asyncio.run(env['agent'].handle_message('rpt-display', 'tester', {
        'message': RING_TEXT, 'targetId': 'comp-a', 'clientMessageId': 'ordinary-review',
    }))
    assert result['status'] == 'COMPLETED', result
    request = json.loads(fake.received_turns[1][-1]['content'])
    assert request['role'] == 'review-request' and 'reviewSource' not in request
    assert '反查全部清单漏项' in request['instruction']


@pytest.mark.parametrize(("args", "code", "path"), [
    ({"templateId": "unregistered", "templateArgs": {}}, "TEMPLATE_UNKNOWN", "templateId"),
    ({"templateId": "device_status_double_ring", "templateArgs": []}, "TEMPLATE_INVALID", "templateArgs"),
    ({"templateId": "device_status_double_ring", "templateArgs": {}, "supply": None}, "TEMPLATE_INVALID", "$"),
    ({"templateId": "device_status_double_ring", "templateArgs": {}, "attemptId": "old", "repairs": []},
     "TEMPLATE_INVALID", "$"),
])
def test_g2_invalid_template_input_keeps_report_unchanged(tmp_path, monkeypatch, args, code, path):
    env = make_env(tmp_path, monkeypatch, renderer=_SkippedRenderer(),
                   settings=make_settings(tmp_path, 18999, round_model_budget=2))
    before = env["store"].get_definition("rpt-display")
    fake = env["fake"]
    fake.scripted_turns.extend([
        {"tool_calls": [{"id": "invalid", "name": "trial_component_change", "arguments": args}]},
        {"content": json.dumps({"kind": "reply", "reply": "Done"})},
    ])
    result = asyncio.run(env["agent"].handle_message(
        "rpt-display", "tester", {"message": RING_TEXT, "targetId": "comp-a", "clientMessageId": "g2-invalid"},
    ))
    assert result["status"] == "FAILED" and not result.get("proposal")
    message, = [m for m in fake.received_turns[1] if m.get("tool_call_id") == "invalid"]
    error = json.loads(message["content"])
    assert error["ok"] is False and error["code"] == code
    issue, = error["issues"]
    assert issue["path"] == path and issue["details"]["retryable"] is True
    assert env["store"].get_report("rpt-display")["current_version"] == 1
    assert env["store"].get_definition("rpt-display") == before
