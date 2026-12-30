import asyncio
import json

import pytest

from app.storage.sqlite_store import Store
from tests.test_display_review import RING_TEXT, _candidate_output, _ring_candidate, make_g4_env, make_settings
from tests.test_example_evidence_and_outcome import _bad_supply_candidate, _send


def _as_turn(entry, payload):
    if entry == "direct":
        return {"content": json.dumps(payload, ensure_ascii=False)}
    return {"tool_calls": [{"id": "trial-1", "name": "trial_component_change",
                            "arguments": {k: payload[k] for k in ("componentAfter", "supply", "requirements")
                                          if k in payload}}]}


def _assert_revisions(env, expected):
    store = Store(env["settings"].session_db_path)
    try:
        assert store.conn.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0] == expected
    finally:
        store.close()


@pytest.mark.parametrize("first,second", [("tool", "direct"), ("direct", "tool")])
def test_retry_inherits_requirements(tmp_path, monkeypatch, first, second):
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999))
    env["settings"].round_model_budget = 5
    bad = json.loads(_candidate_output(_ring_candidate()))
    bad["componentAfter"]["custom"]["overflow"] = "hidden"
    fixed = json.loads(_candidate_output(_ring_candidate()))
    del fixed["requirements"]
    env["fake"].scripted_turns.extend([
        _as_turn(first, bad),
        _as_turn(second, dict(fixed, requirements=None)),
        _as_turn(second, dict(fixed, requirements=[])),
        _as_turn(second, fixed),
        {"content": json.dumps({
            "kind": "review", "reviewId": "PLACEHOLDER", "omissions": [],
            "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        })},
    ])
    result = _send(env, RING_TEXT)
    assert result["status"] == "COMPLETED", result.get("failure")
    assert result.get("proposal"), result
    review_input = json.dumps(env["fake"].received_turns[-1], ensure_ascii=False)
    assert "review-request" in review_input and "req-total" in review_input
    inputs = json.dumps(env["fake"].received_turns, ensure_ascii=False)
    assert "REQUIREMENTS_UNMET" in inputs
    assert ("REQUIREMENTS_SHAPE" if second == "direct" else "SCOPE_ERROR") in inputs
    _assert_revisions(env, 1)


@pytest.mark.parametrize("entry", ["direct", "tool"])
def test_failed_trial_reply_both_entries(tmp_path, monkeypatch, entry):
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999))
    env["settings"].round_model_budget = 5
    env["fake"].scripted_turns.extend([
        _as_turn(entry, _bad_supply_candidate()),
        {"tool_calls": [{"id": "read-1", "name": "read_current_component",
                         "arguments": {"sections": ["structure"]}}]},
        {"content": json.dumps({"kind": "reply", "reply": "设计已经完成，请提供数据集 ID 和引用。"})},
        {"content": json.dumps({"kind": "reply", "reply": "已经完成了，请核对编号和引用。"})},
    ])
    result = _send(env, RING_TEXT)
    assert result["status"] == "FAILED", result
    assert result["failure"]["code"] == "GENERATION_UNFINISHED"
    assert "generation_feedback" in json.dumps(env["fake"].received_turns[-1], ensure_ascii=False)
    _assert_revisions(env, 0)


def test_retained_requirements_resume_only_on_same_request(tmp_path, monkeypatch):
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path, 18999))
    env["settings"].round_model_budget = 6
    first = json.loads(_candidate_output(_ring_candidate()))
    first["componentAfter"]["custom"]["overflow"] = "hidden"
    env["fake"].scripted_turns.extend([
        _as_turn("tool", first),
        {"content": json.dumps({
            "kind": "clarification", "reason": "target_selection",
            "question": {"field": "choice", "text": "请选择组件", "options": [
                {"value": "comp-a", "label": "状态概览"},
                {"value": "comp-b", "label": "对照组件"},
            ]},
        })},
    ])
    result = _send(env, RING_TEXT)
    assert result["status"] == "WAITING_CLARIFICATION", result
    _assert_revisions(env, 0)

    fixed = json.loads(_candidate_output(_ring_candidate()))
    del fixed["requirements"]
    env["fake"].scripted_turns.extend([
        _as_turn("direct", fixed),
        {"content": json.dumps({
            "kind": "review", "reviewId": "PLACEHOLDER", "omissions": [],
            "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        })},
    ])
    resumed = asyncio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": "状态概览", "clientMessageId": "resume", "targetId": "comp-a",
        "clarification": {"requestId": result["requestId"],
                          "questionId": result["question"]["questionId"],
                          "field": "choice", "value": "comp-a"},
    }))
    assert resumed["requestId"] == result["requestId"]
    assert resumed["status"] == "COMPLETED" and resumed.get("proposal"), resumed
    _assert_revisions(env, 1)
