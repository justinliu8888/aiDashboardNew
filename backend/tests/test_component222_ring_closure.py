"""Component 222 regression gates at the shared service boundaries."""

import copy

import pytest

from app.services.candidate_normalization import normalize_model_input
from app.services.display_data_plan import evaluate_display_data_plan, validate_display_data_plan
from app.services.example_provenance import resolve_example_provenance
from tests.test_display_projection import display_service


@pytest.fixture
def g3_stream(tmp_path, monkeypatch):
    """Serve the real SSE route over localhost; substitute only the model client."""
    import socket
    import threading
    import time
    import uvicorn
    from app import main
    from app.services import clock
    from app.storage.sqlite_store import Store
    from tests.test_chat_streaming import StreamServer, _parse_block
    from tests.test_display_review import (
        RING_TEXT, _ReviewSubstClient, _candidate_output, _ring_candidate,
        make_settings, report_template,
    )

    fake = _ReviewSubstClient()
    build_agent = main.build_agent

    def build(*args, **kwargs):
        workspace, guard, agent = build_agent(*args, **kwargs)
        agent.swap_model_client(fake)
        return workspace, guard, agent

    monkeypatch.setattr(main, 'build_agent', build)
    monkeypatch.setenv('AGENT_IMPL', 'fake')
    monkeypatch.setenv('REPORT_ENV_FILE', str(tmp_path / 'no.env'))
    monkeypatch.delenv('REPORT_LLM_API_KEY', raising=False)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        settings = make_settings(tmp_path, port, session_db_path=tmp_path / 'g3.db',
                                 log_dir=tmp_path / 'logs', round_model_budget=8)
        assert not settings.real_model_mode
        store = Store(settings.session_db_path)
        template = report_template()
        template['sections'][0] = dict(_ring_candidate(), title='baseline')
        now = clock.iso(clock.now())
        store.create_report('g3', 'G3', 'tester', template, now)
        with store.transaction() as conn:
            conn.execute("UPDATE report_versions SET version=8 WHERE report_id='g3'")
            conn.execute("UPDATE reports SET current_version=8 WHERE report_id='g3'")
        app = main.create_app(settings=settings, store=store)
        server = uvicorn.Server(uvicorn.Config(app, log_level='error', access_log=False))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(.02)
            assert server.started, 'isolated SSE server did not start'
            http = StreamServer(base_url=f'http://127.0.0.1:{port}')

            def send(mid):
                with http.stream_lines('POST', '/api/reports/g3/component/chat/stream?user=tester', {
                    'message': RING_TEXT, 'clientMessageId': mid, 'targetId': 'comp-a',
                }) as response:
                    assert response.status_code == 200, response.read()
                    assert response.headers['content-type'].startswith('text/event-stream')
                    # Reading through EOF also detects truncated frames or a hanging stream.
                    body = ''.join(response.iter_text())
                assert body.endswith('\n\n')
                events = [event for block in body.split('\n\n') if (event := _parse_block(block))]
                assert events and {e['json']['clientMessageId'] for e in events} == {mid}
                return events

            def tool(comp=None, call_id='g3-trial'):
                import json
                candidate = json.loads(_candidate_output(comp or _ring_candidate()))
                return {'tool_calls': [{'id': call_id, 'name': 'trial_component_change',
                                        'arguments': {k: candidate[k] for k in
                                                      ('componentAfter', 'supply', 'requirements')}}]}

            yield send, tool, fake, store, http
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            store.close()
            assert not thread.is_alive(), 'isolated SSE server did not stop'


def _review_messages(messages):
    import json
    return [json.loads(m['content']) for m in messages
            if m['role'] == 'user' and m['content'].startswith('{"role": "review-request"')]


def _business_terminal(events, event, *, closing_stage=None):
    terminal, = [e for e in events if e['event'] in {'final', 'error'}]
    assert terminal['event'] == event
    closing, = events[events.index(terminal) + 1:]
    assert closing['event'] == 'stage'
    assert closing['json']['data']['stage'] == (closing_stage or ('completed' if event == 'final' else 'failed'))
    assert all(closing['json'][k] == terminal['json'][k] for k in ('traceId', 'requestId', 'sessionId'))
    return terminal['json']


def test_tool_exception_sse_persists_failure(g3_stream, monkeypatch, recwarn, caplog):
    from app.services.trial_service import TrialService
    from tests.test_display_generation_repair import _review_pass_local
    from tests.test_display_review import RING_TEXT

    send, tool, fake, store, http = g3_stream
    accepted = {'content': _review_pass_local()}
    fake.scripted_turns.extend([tool(), accepted])
    seed = _business_terminal(send('g3-seed'), 'final')
    assert seed['data']['result']['status'] == 'COMPLETED'

    def frozen_state():
        return tuple(store.conn.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                     for table in ('reports', 'report_versions', 'proposals', 'proposal_revisions'))

    original = frozen_state()
    assert len(original[-1]) == 1
    raise_after_render = False
    injections = []
    record = TrialService._record_phase

    def inject(self, phase, *args, **kwargs):
        nonlocal raise_after_render
        record(self, phase, *args, **kwargs)
        if raise_after_render and phase == 'trial_render_checked':
            assert kwargs['renderStatus'] == 'ok'
            raise_after_render = False
            injections.append(self.request_id)
            raise RuntimeError('g3 injected after real render')

    monkeypatch.setattr(TrialService, '_record_phase', inject)
    raise_after_render = True
    fake.scripted_turns.append(tool(call_id='g3-exception'))
    events = send('g3-fault')
    terminal = _business_terminal(events, 'final', closing_stage='failed')
    rid, sid, tid = (terminal[k] for k in ('requestId', 'sessionId', 'traceId'))
    assert injections == [rid] and rid != seed['requestId'] and sid == seed['sessionId']
    assert (terminal['reportId'], terminal['targetId']) == ('g3', 'comp-a')
    result = terminal['data']['result']
    assert (result['status'], result['requestId'], result['retryable']) == ('FAILED', rid, True)
    assert result['failure'] == {'code': 'INTERNAL_ERROR', 'reason': '内部错误（RuntimeError）'}
    assert 'g3 injected after real render' not in repr(events)
    assert any(rid in record.getMessage() and record.exc_info
               and str(record.exc_info[1]) == 'g3 injected after real render' for record in caplog.records)
    status = http.api('GET', '/api/reports/g3/component/requests/by-message/g3-fault?user=tester')
    status.raise_for_status()
    state = status.json()
    assert (state['requestId'], state['status'], state['traceId']) == (rid, 'FAILED', tid)
    request = store.get_request(rid)
    assert request['status'] == 'FAILED' and request['execution_token'] == ''
    assert request['lease_expires_at'] is None and request['base_version'] == 8
    assert (request['report_id'], request['session_id'], request['target_id'], request['original_msg_id'],
            request['original_text']) == ('g3', sid, 'comp-a', 'g3-fault', RING_TEXT)
    assert store.find_message_by_client_id(sid, 'g3-fault')['payload']['response']['failure']['code'] == 'INTERNAL_ERROR'
    assert store.conn.execute("SELECT count(*) FROM design_requests WHERE status='PROCESSING'").fetchone()[0] == 0
    trace = http.api('GET', f'/api/traces/{tid}?user=tester').raise_for_status().json()
    assert (trace['run']['request_id'], trace['run']['status'], trace['run']['error_code']) == (
        rid, 'failed', 'INTERNAL_ERROR')
    phases = [e['stage'] for e in trace['events']]
    assert phases.count('round_failed') == 1 and 'review_pending' not in phases
    assert phases.index('tool_started') < phases.index('trial_render_checked') < phases.index('round_failed')
    assert frozen_state() == original
    assert not [w for w in recwarn if 'never awaited' in str(w.message)]

    fake.scripted_turns.extend([tool(), accepted])
    retried = _business_terminal(send('g3-retry'), 'final')
    assert retried['sessionId'] == sid and retried['requestId'] not in {rid, seed['requestId']}
    assert retried['data']['result']['status'] == 'COMPLETED'
    assert len(frozen_state()[-1]) == 2 and frozen_state()[:2] == original[:2]


def test_review_identity_and_last_valid(g3_stream, monkeypatch):
    import asyncio
    import json
    from app.services.trial_service import TrialService
    from tests.test_display_generation_repair import _bad_precision_candidate, _review_pass_local, _ring_supply
    from tests.test_display_review import _ring_candidate

    send, tool, fake, store, _ = g3_stream
    issued = []
    failures = []
    workspaces = []
    original_execute = TrialService.execute

    async def track(self, *args, **kwargs):
        last_valid = self.trial.last_valid
        snapshot = copy.deepcopy(last_valid)
        before = copy.deepcopy(self.trial.baseline_template)
        working = copy.deepcopy(self.trial.get_current_component())
        result = await original_execute(self, *args, **kwargs)
        if result.code == 'REVIEW_PENDING':
            workspaces.append(self)
            issued.append(result.observation['review']['reviewId'])
        if not result.ok:
            failures.append((result.code, tuple(i.path for i in result.issues), last_valid is not None))
            assert self.trial.last_valid is last_valid and self.trial.last_valid == snapshot
            assert self.trial.baseline_template == before and self.trial.get_current_component() == working
            assert self.review_request_message() is None
        return result

    monkeypatch.setattr(TrialService, 'execute', track)
    first, second = _ring_candidate(), _ring_candidate()
    second['title'] = 'second candidate'
    good_review = _review_pass_local()
    fake.scripted_turns.extend([
        tool(first, 'g3-first'), tool(_bad_precision_candidate(), 'g3-bad'), tool(second, 'g3-second'),
        {'content': good_review.replace('PLACEHOLDER', 'FIRST-REVIEW-ID')},
        {'content': good_review},
    ])
    terminal = _business_terminal(send('g3-identity'), 'final')
    result = terminal['data']['result']
    assert result['status'] == 'COMPLETED' and result['proposal']['proposalRevision'] == 1
    assert failures == [('CANDIDATE_INVALID', ('dataSlots[2].precision',), False)]
    r1, r2 = issued
    assert r1 != r2
    history = [_review_messages(turn) for turn in fake.received_turns]
    assert [[m['reviewId'] for m in turn] for turn in history] == [[], [r1], [], [r2], [r2]]
    a, b = history[1][0], history[3][0]
    assert b == history[4][0]
    assert a['candidateIdentity']['componentHash'] != b['candidateIdentity']['componentHash']
    assert all(m['candidateIdentity']['baseVersion'] == 8 for m in (a, b))
    assert 'REVIEW_STALE' in json.dumps(fake.received_turns[-1], ensure_ascii=False)
    assert store.conn.execute('SELECT count(*) FROM proposal_revisions').fetchone()[0] == 1
    assert store.get_report('g3')['current_version'] == 8
    a_trial, b_trial = workspaces
    assert a_trial is b_trial
    last_valid = b_trial.trial.last_valid
    assert last_valid.revision == b['candidateIdentity']['trialRevision']
    assert b_trial.trial.get_current_component()['title'] == second['title']
    rejected = asyncio.run(b_trial.execute(_bad_precision_candidate(), _ring_supply()))
    assert not rejected.ok and rejected.observation['lastValidRevision'] == last_valid.revision
    assert failures[-1] == ('CANDIDATE_INVALID', ('dataSlots[2].precision',), True)
    assert store.conn.execute('SELECT count(*) FROM proposal_revisions').fetchone()[0] == 1


def _failed_repair_trial(request_id, *, missing_op=False):
    import asyncio
    from app.services.trial_service import TrialService
    from tests.test_display_generation_repair import _bad_precision_candidate, _ring_supply
    from tests.test_display_review import _ring_candidate

    baseline = _ring_candidate()
    trial = TrialService(None, report_id="r", session_id="s", request_id=request_id,
                         target_id=baseline["id"], base_version=8, user="owner",
                         baseline_template={"sections": [baseline]})
    bad = _ring_candidate() if missing_op else _bad_precision_candidate()
    if missing_op:
        del bad["displayDataPlan"]["outputs"][0]["op"]
    supply = _ring_supply()
    outcome = asyncio.run(trial.execute(bad, supply))
    assert not outcome.ok and outcome.code == "CANDIDATE_INVALID"
    return trial, bad, supply, trial.pending_repair_info()


@pytest.mark.parametrize("case", ["cross-request", "cross-generation", "new-attempt", "new-baseline", "discarded",
    "trailing", "negative", "overflow", "alias", "parent-first", "child-first", "container",
    "out-of-bounds", "missing-value", "null-value", "unoffered", "atomic", "missing-op"])
def test_repair_path_and_attempt_isolation(case):
    import asyncio

    precision = "dataSlots[2].precision"
    good = {"path": precision, "value": 0}
    trial, original, source, info = _failed_repair_trial("request-1", missing_op=case == "missing-op")
    att = info["attemptId"]
    if case == "missing-op":
        fix = info["example"]["repairs"][0]
        assert fix == {"path": "displayDataPlan.outputs[0].op", "value": "project"}
        expected = copy.deepcopy(original)
        expected["displayDataPlan"]["outputs"][0]["op"] = "project"
        assert trial.build_repaired_candidate(att, [fix])[:2] == (expected, source)
        return
    if case.startswith("cross-"):
        other, _, _, other_info = _failed_repair_trial("request-2" if case == "cross-request" else "request-1")
        rejected = other.build_repaired_candidate(att, [good])
        assert rejected[0] is None and rejected[3][0].details["code"] == "REPAIR_STALE_ATTEMPT"
        assert other_info["attemptId"] != att
        return
    if case == "new-attempt":
        assert not asyncio.run(trial.execute(original, source)).ok
        rejected = trial.build_repaired_candidate(att, [good])
        assert rejected[0] is None and rejected[3][0].details["code"] == "REPAIR_STALE_ATTEMPT"
        return
    if case == "new-baseline":
        trial.base_version += 1
        rejected = trial.build_repaired_candidate(att, [good])
        assert rejected[0] is None and rejected[3][0].details["code"] == "REPAIR_STALE_ATTEMPT"
        assert trial.pending_repair_info() is None
        return
    if case == "discarded":
        trial.discard_repair()
        assert trial.pending_repair_info() is None
        rejected = trial.build_repaired_candidate(att, [good])
        assert rejected[0] is None and rejected[3][0].details["code"] == "REPAIR_NO_TARGET"
        return
    parent = {"path": "dataSlots[2]", "value": {**original["dataSlots"][2], "id": "replacement"}}
    cases = {
        "trailing": ([{**good, "path": precision + "!"}], 0, "REPAIR_PATH_INVALID"),
        "negative": ([{**good, "path": "dataSlots[-2].precision"}], 0, "REPAIR_PATH_INVALID"),
        "overflow": ([{**good, "path": "dataSlots[" + "9" * 5000 + "].precision"}], 0, "REPAIR_PATH_INVALID"),
        "alias": ([good, {**good, "path": "dataSlots[02].precision"}], 1, "REPAIR_PATH_CONFLICT"),
        "parent-first": ([parent, good], 1, "REPAIR_PATH_CONFLICT"),
        "child-first": ([good, parent], 1, "REPAIR_PATH_CONFLICT"),
        "container": ([parent], 0, "REPAIR_FIELD_FORBIDDEN"),
        "out-of-bounds": ([{**good, "path": "dataSlots[99].precision"}], 0, "REPAIR_PATH_OUT_OF_BOUNDS"),
        "missing-value": ([{"path": precision}], 0, "REPAIR_INVALID_ITEM"),
        "unoffered": ([{**good, "path": "dataSlots[0].precision"}], 0, "REPAIR_PATH_NOT_OFFERED"),
        "atomic": ([{**good, "value": 6}, {"path": "layout.x", "value": 1}], 1, "REPAIR_FIELD_FORBIDDEN"),
    }
    if case == "null-value":
        repaired = trial.build_repaired_candidate(att, [{**good, "value": None}])
        assert repaired[3] == [] and repaired[0]["dataSlots"][2]["precision"] is None
        assert not asyncio.run(trial.execute(*repaired[:2], requirements=repaired[2])).ok
        return
    repairs, index, code = cases[case]
    comp, supply, _, issues, _ = trial.build_repaired_candidate(att, repairs)
    assert comp is supply is None and issues
    assert (issues[-1].path, issues[-1].details["code"]) == (
        f"repairs[{index}].{'value' if case == 'missing-value' else 'path'}", code)
    assert trial.pending_repair_info() == info and trial.trial.last_valid is None
    expected = copy.deepcopy(original)
    expected["dataSlots"][2]["precision"] = 0
    assert trial.build_repaired_candidate(att, [good])[:2] == (expected, source)


@pytest.mark.parametrize("scope", ["unscoped", "full", "split"])
@pytest.mark.parametrize("status_first", [True, False], ids=["status-first", "status-last"])
@pytest.mark.parametrize("reference", [
    "omitted", "correct", "wrong-row", "wrong-label", "wrong-quote", "other-message",
])
def test_anchor_explicit_evidence(scope, status_first, reference):
    text = "正常：亮黄绿色，#CCFF75\n故障：亮红色，#FF595E\n正常：74 个\n故障：13 个"
    fields = {"status": "string", "color": "string", "amount": "integer"}
    plan = {
        "version": 1,
        "datasets": [{"id": "s", "rowKey": "status", "source": "userExample", "fields": fields}],
        "outputs": [{"slotId": "ring", "op": "project", "from": "s", "fields": list(fields)}],
    }
    rows = [{"status": "正常", "color": "#CCFF75", "amount": 74},
            {"status": "故障", "color": "#FF595E", "amount": 13}]
    if not status_first:
        rows = [dict(reversed(row.items())) for row in rows]

    hint = {"subjectField": "status"}
    example_ref = {"messageId": "current", "quote": "正常：74 个", "rowRefs": {"正常": hint}}
    if scope == "full":
        example_ref["scopes"] = [{"quote": text}]
    elif scope == "split":
        example_ref["scopes"] = [{"quote": line} for line in text.splitlines() if line != "正常：74 个"]

    ref = {"label": "正常", "quote": "正常：74 个"}
    if reference == "wrong-row":
        ref = {"label": "故障", "quote": "故障：13 个"}
    elif reference == "wrong-label":
        ref["label"] = "故障"
    elif reference == "wrong-quote":
        ref["quote"] = "正常：99 个"
    elif reference == "other-message":
        ref["messageId"] = "answer-1"
    if reference != "omitted":
        hint["fields"] = {"status": ref}

    def resolve():
        return resolve_example_provenance(
            text, plan, {"s": rows}, {"s": example_ref}, client_message_id="cm",
            related_messages={"answer-1": "正常：74 个"}, displayed_keys={"s": set(fields)},
        )

    result = resolve()
    if reference in {"omitted", "correct"}:
        assert result.ok, result.problems
        assert result.rows == {"s": rows}
        if reference == "correct":
            evidence, = [e for e in result.evidence if (e.dataset, e.stable_key, e.field) == ("s", "正常", "status")]
            start = text.index("正常：74 个")
            assert (evidence.message_id, evidence.field_label, evidence.value) == ("cm", "正常", "正常")
            assert evidence.span == evidence.subject_span == (start, start + len("正常"))
        return

    assert not result.ok, "显式错误身份引用被忽略"
    problem, = result.problems
    if reference == "wrong-quote":
        assert (problem["path"], problem["code"]) == (
            "supply.exampleRefs.s.rowRefs.正常.fields.status.quote", "EXAMPLE_REF_NOT_IN_TEXT")
    else:
        assert (problem["path"], problem["code"]) == (
            "supply.examples.s[0].status", "EXAMPLE_FIELD_NO_EVIDENCE")
    assert result.rows == {"s": [{"color": "#CCFF75", "amount": 74}, rows[1]]}

    # Correct and retry through the same public boundary, keeping the source rows intact.
    hint["fields"]["status"] = {"label": "正常", "quote": "正常：74 个"}
    recovered = resolve()
    assert recovered.ok, recovered.problems
    assert recovered.rows == {"s": rows}


def test_anchor_explicit_evidence_excluded_by_scope():
    text = "仓库：北区，库存 12 件\n仓库：北区，补充说明"
    plan = {
        "version": 1,
        "datasets": [{"id": "stock", "rowKey": "id", "source": "userExample",
                      "fields": {"id": "string", "warehouse": "string", "quantity": "integer"},
                      "fieldLabels": {"warehouse": "仓库"}}],
        "outputs": [{"slotId": "stock", "op": "project", "from": "stock",
                     "fields": ["warehouse", "quantity"]}],
    }
    rows = {"stock": [{"id": "w-1", "warehouse": "北区", "quantity": 12}]}
    identity_ref = {"label": "仓库", "quote": "仓库：北区，补充说明"}
    ref = {"messageId": "current", "quote": "仓库：北区，库存 12 件",
           "scopes": [{"quote": "库存 12 件"}],
           "rowRefs": {"w-1": {"subjectField": "warehouse", "fields": {"warehouse": identity_ref}}}}

    def resolve():
        return resolve_example_provenance(text, plan, rows, {"stock": ref},
                                          displayed_keys={"stock": {"warehouse", "quantity"}})

    rejected = resolve()
    assert not rejected.ok
    problem, = rejected.problems
    assert (problem["path"], problem["code"]) == (
        "supply.examples.stock[0].warehouse", "EXAMPLE_FIELD_NO_EVIDENCE")
    identity_ref["quote"] = "仓库：北区，库存 12 件"
    verified = resolve()
    assert verified.ok, verified.problems
    assert verified.rows == rows


def _inventory_plan():
    return {
        "dataSlots": [{"id": "visible", "shape": "pie"}, {"id": "total", "shape": "metric"}],
        "slotReferences": [{"slot": "chart", "slotId": "visible",
                            "nameField": "sku", "valueField": "units"}],
        "displayDataPlan": {
            "version": 1,
            "datasets": [{"id": "inventory", "source": "binding", "rowKey": "sku",
                          "fields": {"sku": "string", "units": "integer"}}],
            "outputs": [
                {"slotId": "total", "op": "sum", "field": "units"},
                {"slotId": "positive", "op": "filter", "from": "inventory",
                 "where": {"field": "units", "op": "gt", "value": 0}},
                {"op": "project", "from": "positive", "fields": ["sku", "units"]},
            ],
        },
    }


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("case", ["scope-ambiguity", "unique", "competing", "cycle",
                                  "reference-fields", "bad-source", "scalar-source"])
def test_plan_resolution_by_dependency(reverse, case):
    from app.services.trial_service import canonical_sha256

    comp = _inventory_plan()
    plan = comp["displayDataPlan"]
    total, positive, visible = plan["outputs"]
    if case != "scope-ambiguity":
        total.update({"from": "inventory"})
    if case == "unique":
        total.pop("slotId")  # Sum comes first but cannot take the only free rows slot.
    elif case == "competing":
        plan["outputs"].append({"op": "project", "from": "inventory", "fields": ["sku", "units"]})
    elif case == "cycle":
        positive["from"] = "visible"
        visible["slotId"] = "visible"
    elif case == "reference-fields":
        comp["dataSlots"].append({"id": "bins", "shape": "pie"})
        comp["slotReferences"].append({"slot": "chart", "path": ["bin-chart"], "slotId": "bins",
                                       "nameField": "bin", "valueField": "units"})
        plan["datasets"].append({"id": "warehouse", "source": "binding", "rowKey": "bin",
                                 "fields": {"bin": "string", "units": "integer"}})
        plan["outputs"].append({"op": "project", "fields": ["bin", "units"]})
    elif case == "bad-source":
        total["from"] = "other-component.total"
    elif case == "scalar-source":
        visible["from"] = "total"
    if reverse:
        plan["outputs"].reverse()
    before = copy.deepcopy(comp)
    normalized, issues = normalize_model_input(None, comp)
    assert comp == before
    if case in {"unique", "reference-fields"}:
        assert issues == []
        explicit = copy.deepcopy(comp)
        for out in explicit["displayDataPlan"]["outputs"]:
            if out["op"] == "sum":
                out["slotId"] = "total"
            if out["op"] == "project":
                if "bin" in out["fields"]:
                    out.update(slotId="bins", **{"from": "warehouse"})
                else:
                    out["slotId"] = "visible"
        explicit_result, explicit_issues = normalize_model_input(None, explicit)
        assert explicit_issues == []
        assert normalized == explicit_result
        assert canonical_sha256(normalized) == canonical_sha256(explicit_result)
        resolved = normalized["displayDataPlan"]
        assert validate_display_data_plan(resolved) == []
        source = [{"sku": "A", "units": 12}, {"sku": "B", "units": -2}]
        values, eval_issues, _ = evaluate_display_data_plan(resolved, {
            "inventory": source, "warehouse": [{"bin": "N", "units": 4}],
        })
        assert not eval_issues
        expected = {"total": 10, "positive": [source[0]], "visible": [source[0]]}
        if case == "reference-fields":
            expected["bins"] = [{"bin": "N", "units": 4}]
        assert values == expected
    elif case == "scope-ambiguity":
        issue, = issues
        index = plan["outputs"].index(total)
        assert (issue["code"], issue["path"]) == ("PLAN_SOURCE_AMBIGUOUS", f"displayDataPlan.outputs[{index}].from")
        assert {p["id"] for p in issue["candidates"]} == {"inventory", "positive", "visible"}
        assert "filter" in issue["message"] and "统计口径" in issue["message"]
        assert "from" not in normalized["displayDataPlan"]["outputs"][index]
    elif case == "competing":
        indices = [i for i, o in enumerate(plan["outputs"]) if o["op"] == "project"]
        assert {(p["code"], p["path"]) for p in issues} == {
            ("PLAN_SLOT_AMBIGUOUS", f"displayDataPlan.outputs[{i}].slotId") for i in indices}
        assert all("slotId" not in normalized["displayDataPlan"]["outputs"][i] for i in indices)
    else:
        target = total if case == "bad-source" else visible
        path = "displayDataPlan.outputs" if case == "cycle" else f"displayDataPlan.outputs[{plan['outputs'].index(target)}].from"
        assert any(p["code"] == "PLAN_INVALID" and p["path"] == path for p in issues), issues
        index = plan["outputs"].index(target)
        assert normalized["displayDataPlan"]["outputs"][index]["from"] == target["from"]


@pytest.mark.parametrize("section,field,value", [
    ("plan", "datasets", 1), ("plan", "outputs", True), ("plan", "outputs", {}),
    ("dataset", "id", []), ("dataset", "fields", "sku"), ("dataset", "fields", {"sku": []}),
    ("output", "slotId", {}), ("output", "slotId", []), ("output", "slotId", ""),
    ("output", "from", None), ("output", "from", []), ("output", "op", {}),
    ("output", "op", False), ("output", "scope", []), ("output", "scope", None),
    ("filter", "where", []), ("filter", "where", {"field": "units", "op": {}}),
])
def test_malformed_plan_returns_field_error(section, field, value):
    comp = _inventory_plan()
    plan = comp["displayDataPlan"]
    plan["outputs"][0]["from"] = "inventory"
    plan["outputs"][2]["slotId"] = "visible"
    path, item = {
        "plan": ("displayDataPlan", plan), "dataset": ("displayDataPlan.datasets[0]", plan["datasets"][0]),
        "output": ("displayDataPlan.outputs[0]", plan["outputs"][0]),
        "filter": ("displayDataPlan.outputs[1]", plan["outputs"][1]),
    }[section]
    item[field] = value
    path += "." + field
    bad = value
    if (section, field) == ("dataset", "fields") and isinstance(value, dict):
        path += ".sku"
        bad = value["sku"]
    if field == "where" and isinstance(value, dict):
        path += ".op"
        bad = value["op"]
    before = copy.deepcopy(comp)
    normalized, issues = normalize_model_input(None, comp)
    assert normalized["displayDataPlan"] == plan == before["displayDataPlan"]
    issue, = [p for p in issues if p["path"] == path]
    assert issue["code"] == "PLAN_INVALID"
    assert issue["actualType"] == ("null" if bad is None else type(bad).__name__)
    assert set(issue["example"]) == {path}
    assert any(p == path for p, _ in validate_display_data_plan(plan))


def _two_output_plan():
    return {"version": 1, "datasets": [{"id": "s", "rowKey": "status", "source": "userExample",
            "fields": {"status": "string", "amount": "integer"}}], "outputs": [
        {"slotId": "ring", "op": "project", "from": "s", "fields": ["status", "amount"]},
        {"slotId": "total", "op": "sum", "from": "s", "field": "amount"},
    ]}


@pytest.mark.parametrize("case", ["missing", "null", "object", "unknown", "from", "fields",
                                   "field-type", "scalar-dependency", "no-output", "predicate"])
def test_missing_op_cannot_report_full(case):
    good = _two_output_plan()
    rows = [{"status": "正常", "amount": 74}, {"status": "故障", "amount": 13}]
    assert evaluate_display_data_plan(good, {"s": rows}) == (
        {"ring": rows, "total": 87}, [], {"ring": "full", "total": "full"})
    bad = copy.deepcopy(good)
    ring, total = bad["outputs"]
    path = "displayDataPlan.outputs[0].op"
    if case == "missing":
        del ring["op"]
    elif case in {"null", "object", "unknown"}:
        ring["op"] = {"null": None, "object": {}, "unknown": "unknown"}[case]
    elif case in {"from", "scalar-dependency"}:
        ring["from"] = "total" if case == "scalar-dependency" else "unknown"
        path = "displayDataPlan.outputs[0].from"
    elif case == "fields":
        ring["fields"] = ["unknown"]
        path = "displayDataPlan.outputs[0].fields"
    elif case == "field-type":
        total["field"] = "status"
        path = "displayDataPlan.outputs[1].field"
    elif case == "no-output":
        bad["outputs"] = []
        path = "displayDataPlan.outputs"
    else:
        ring.update(op="filter", where={"field": "amount", "op": "gt", "value": "0"})
        path = "displayDataPlan.outputs[0].where.value"
    values, errors, complete = evaluate_display_data_plan(bad, {"s": rows})
    assert [p for p, _ in errors] == [path]
    assert values == complete == {}
    assert [p for p, _ in validate_display_data_plan(bad)] == [path]


@pytest.mark.parametrize("case", ["missing", "null", "object", "bad-row", "missing-field",
                                   "empty", "zero", "filtered-empty"])
def test_missing_null_empty_zero_distinct(case):
    plan = _two_output_plan()
    plan["outputs"][1]["from"] = "ring"
    rows = [{"status": "off", "amount": 0}]
    source = {"s": rows}
    expected_error = None
    if case in {"missing", "null", "object", "bad-row"}:
        source = {} if case == "missing" else {"s": {"null": None, "object": {}, "bad-row": [None]}[case]}
        expected_error = "sources.s"
    elif case == "missing-field":
        source = {"s": [{"status": "off"}]}
        expected_error = "outputs.ring"
    elif case == "empty":
        source = {"s": []}
    elif case == "filtered-empty":
        plan["outputs"][0].update(op="filter", where={"field": "amount", "op": "notZero"})
    values, issues, complete = evaluate_display_data_plan(plan, source)
    if expected_error:
        assert [p for p, _ in issues] == [expected_error, "displayDataPlan.outputs[1].from"]
        assert values == complete == {}
    elif case == "zero":
        assert (values, issues, complete) == ({"ring": rows, "total": 0}, [], {"ring": "full", "total": "full"})
    else:
        assert (values, issues, complete) == ({"ring": [], "total": 0}, [], {"ring": "empty", "total": "empty"})


@pytest.mark.parametrize('case,code', [
    ('plan', None), ('source', None), ('absent', 'SERIES_ROWSET_REQUIRED'),
    ('null', 'SERIES_ROWSET_REQUIRED'), ('lost', 'SERIES_DATA_LOST'),
    ('swapped', 'CATEGORY_MAPPING_CHANGED'), ('bad-ref', 'SERIES_MAPPING_MISSING'),
    ('duplicate-ref', 'SERIES_MAPPING_AMBIGUOUS'),
])
def test_ring_pipeline_first_divergence(case, code):
    from app.services.display_projection import verify_materialized
    from app.services.simulated_data import apply_supply_to_component
    from app.services.trial_service import resolve_component_supply
    from tests.test_display_projection import good_component, G0_ROWS

    component = good_component()
    component['displayDataPlan']['datasets'][0]['fields']['color'] = 'string'
    component['displayDataPlan']['outputs'][0]['fields'].append('color')
    rows = {'groups': G0_ROWS}
    supply = resolve_component_supply(component, period='yesterday', examples=rows)
    results = supply['results']
    assert supply['plan']['problems'] == []
    assert results['detailVisible']['rows'] == G0_ROWS[:4]
    assert results['detail']['rows'] == G0_ROWS
    assert results['total']['value'] == 95
    outputs = {'detailVisible': G0_ROWS[:4], 'detail': G0_ROWS, 'total': 95}
    good = apply_supply_to_component(component, results)
    assert verify_materialized(component, good, declared_outputs=outputs) == []
    rings = good['custom']['items'][0]['options']['series']
    expected = list(zip(['正常', '故障', '危险', '未知'], [74, 13, 3, 5]))
    assert [[(d['name'], d['value']) for d in s['data']] for s in rings] == [expected, expected]
    if case in {'plan', 'source'}:
        if case == 'plan':
            del component['displayDataPlan']['outputs'][1]['op']
        rejected = resolve_component_supply(component, period='yesterday',
                                            examples={} if case == 'source' else rows)
        path = 'displayDataPlan.outputs[1].op' if case == 'plan' else 'sources.groups'
        assert rejected['plan']['problems'][0][0] == path
        assert rejected['plan']['identity'] is None
        assert not set(outputs).intersection(rejected['results'])
        return
    if case == 'absent':
        del outputs['detailVisible']
    elif case == 'null':
        outputs['detailVisible'] = None
    elif case == 'lost':
        rings[1]['data'] = []
    elif case == 'swapped':
        rings[1]['data'].reverse()
    elif case == 'bad-ref':
        component['slotReferences'][0]['series'][1] = {'seriesId': 'absent', 'index': 1}
    else:
        component['slotReferences'][0]['series'][1] = {'index': 0}
    issue, = verify_materialized(component, good, declared_outputs=outputs)
    assert issue['code'] == code
    assert issue['details']['slotId'] == 'detailVisible'
    assert issue['path'].startswith(('custom.items.item-rings', 'slotReferences[0]'))


def _chrome_trial(tmp_path, display_service, component, *, renderer_type=None):
    from app.services.preview_renderer import PreviewRenderer
    from app.services.trial_service import TrialService
    from app.storage.sqlite_store import Store
    from tests.test_display_review import RING_TEXT, make_settings, report_template

    settings = make_settings(tmp_path, display_service['port'])
    template = report_template()
    template['sections'][0] = dict(component, title='before')
    return TrialService(Store(tmp_path/'trial.db'), report_id='probe', session_id='s',
                        request_id='r', target_id=component['id'], base_version=8, user='tester',
                        baseline_template=template, user_text=RING_TEXT,
                        renderer=(renderer_type or PreviewRenderer)(settings))


def _save_browser_facts(case, facts):
    import json
    import os
    from pathlib import Path

    if root := os.getenv('DISPLAY_TEST_EVIDENCE'):
        (Path(root) / f'{case}.json').write_text(json.dumps(facts, ensure_ascii=False, indent=2))


@pytest.mark.parametrize('fault', ['one-ring-empty', 'both-rings-empty', 'no-sweep', 'wrong-value'])
def test_browser_empty_ring_rejected_then_repaired(tmp_path, display_service, fault):
    import asyncio
    import json
    from app.services.preview_renderer import PreviewRenderer
    from app.services.trial_service import canonical_sha256
    from tests.test_display_projection import good_component
    from tests.test_display_review import _candidate_output

    class MutateBrowserInputOnce(PreviewRenderer):
        count = 0

        async def render(self, render_input, **kwargs):
            self.count += 1
            if self.count == 1:
                render_input = copy.deepcopy(render_input)
                series = render_input['payload']['sections'][0]['custom']['items'][0]['options']['series']
                assert [len(s['data']) for s in series] == [4, 4]
                if fault in {'one-ring-empty', 'both-rings-empty'}:
                    series[1]['data'] = []
                    if fault == 'both-rings-empty':
                        series[0]['data'] = []
                elif fault == 'no-sweep':
                    series[1]['radius'] = [0, 0]
                else:
                    series[1]['data'][0]['value'] = 75
                # Simulate drift downstream of input verification, with real Chrome facts.
                mutated_hash = canonical_sha256(render_input)
                result = await super().render(render_input, expected_input_hash=mutated_hash)
                assert result['renderInputHash'] == mutated_hash
                return {**result, 'renderInputHash': kwargs['expected_input_hash']}
            return await super().render(render_input, **kwargs)

    comp = good_component()
    comp['custom']['items'][0]['options']['animation'] = False
    trial = _chrome_trial(tmp_path, display_service, comp, renderer_type=MutateBrowserInputOnce)
    candidate = json.loads(_candidate_output(comp))

    async def execute():
        bad = await trial.execute(comp, candidate['supply'], requirements=candidate['requirements'])
        _save_browser_facts(fault + '-bad', bad.render)
        assert bad.render['status'] == 'ok'  # technical render is not semantic success
        assert bad.code == 'RENDER_PROJECTION_FAULT', (bad.code, bad.issues)
        assert [item.details['seriesIndex'] for item in bad.issues] == ([0, 1] if fault == 'both-rings-empty' else [1])
        assert all(item.stage == 'render' and item.details['slotId'] == 'detailVisible' for item in bad.issues)
        assert trial.review_request_message() is None and trial.trial.last_valid is None
        assert trial.reuse_if_same(comp, candidate['supply'], requirements=candidate['requirements']) is None
        good = await trial.execute(comp, candidate['supply'], requirements=candidate['requirements'])
        _save_browser_facts(fault + '-good', good.render)
        assert good.code == 'REVIEW_PENDING', (good.code, good.issues)
        assert trial.review_request_message()['reviewId']
        rings = good.render['charts'][0]['pieLayouts']
        assert len(rings) == 2
        assert [[(d['name'], d['value']) for d in s['items']] for s in rings] == [
            [('正常', 74), ('故障', 13), ('危险', 3), ('未知', 5)]] * 2

    asyncio.run(execute())


@pytest.mark.parametrize('empty', [True, False])
def test_valid_empty_and_non_device_series(tmp_path, display_service, empty):
    import asyncio
    import json
    from tests.test_display_projection import good_component
    from tests.test_display_review import _candidate_output

    comp = good_component()
    comp['slotReferences'][0]['series'].pop()
    options = comp['custom']['items'][0]['options']
    options['animation'] = False
    options['series'][1]['data'] = [{'name': '备用件', 'value': 9}]
    options['series'][1]['id'] = 'warehouse-reference'
    if empty:
        comp['displayDataPlan']['outputs'][1]['where'].update(op='gt', value=100)
    trial = _chrome_trial(tmp_path, display_service, comp)
    candidate = json.loads(_candidate_output(comp))
    good = asyncio.run(trial.execute(comp, candidate['supply'], requirements=candidate['requirements']))
    assert good.code == 'REVIEW_PENDING', (good.code, good.issues)
    rings = good.render['charts'][0]['pieLayouts']
    _save_browser_facts(f'empty-{empty}', good.render)
    assert [(s['seriesIndex'], s['dataCount']) for s in rings] == [(0, 0 if empty else 4), (1, 1)]
