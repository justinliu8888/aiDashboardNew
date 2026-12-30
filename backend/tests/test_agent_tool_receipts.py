import asyncio
import json

from app.services.design_trace import DesignTraceService
from tests.test_display_review import (
    RING_TEXT, _candidate_output, _ring_candidate, make_g4_env, make_settings,
)


def test_agent_sends_paired_receipts_and_only_current_review_facts(tmp_path, monkeypatch):
    settings = make_settings(tmp_path, 18999, round_model_budget=4)
    env = make_g4_env(tmp_path, monkeypatch, settings)
    trace = DesignTraceService(env["store"]).begin(
        user="tester", operation="component_design", report_id="rpt-display",
        client_message_id="compact-receipts",
    )

    class Observer:
        stage = staticmethod(trace.observe)

        async def model_delta(self, text, call_index):
            pass

    observer = Observer()
    observer.trace = trace

    for n in (1, 2):
        candidate = _ring_candidate()
        candidate["title"] = f"Overview {n}"
        args = json.loads(_candidate_output(candidate))
        env["fake"].scripted_turns.append({"tool_calls": [
            {"id": f"trial-{n}", "name": "trial_component_change",
             "arguments": {key: args[key] for key in ("componentAfter", "supply", "requirements")}},
            {"id": f"read-{n}", "name": "read_current_component",
             "arguments": {"sections": ["slots"]}},
        ]})
    env["fake"].scripted_turns.append({"content": "{"})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "total=95"}],
        "omissions": [],
    })})
    result = asyncio.run(env["agent"].handle_message(
        "rpt-display", "tester", {"message": RING_TEXT, "targetId": "comp-a",
                                  "clientMessageId": "compact-receipts"}, observer=observer,
    ))
    assert result["status"] == "COMPLETED", result
    first, *follow_ups, retry = env["fake"].received_turns
    assert len(follow_ups) == 2
    review_ids = []
    for n, messages in enumerate(follow_ups, 1):
        system, context, assistant, trial, read, review = messages
        assert [system, context] == first
        assert assistant["role"] == "assistant"
        ids = [f"trial-{n}", f"read-{n}"]
        assert [call["id"] for call in assistant["tool_calls"]] == ids
        assert [(m["role"], m["tool_call_id"]) for m in (trial, read)] == [
            ("tool", call_id) for call_id in ids
        ]
        assert json.loads(read["content"])["slots"]
        request = json.loads(review["content"])
        assert review["role"] == "user" and request["role"] == "review-request"
        assert request["facts"]["declaredOutputs"]["total"] == 95
        assert request["requirements"][0]["id"] == "req-total"
        assert request["candidateIdentity"]["trialRevision"] == n
        review_ids.append(request["reviewId"])
        receipt = json.loads(trial["content"])
        assert receipt["ok"] and receipt["code"] == "REVIEW_PENDING"
        assert receipt["trialRevision"] == n
        assert receipt["review"] == {"status": "pending", "reviewId": request["reviewId"]}
        assert not {"diff", "proof", "supply", "supplyPlan", "requirements", "exampleSources"} & receipt.keys()
    assert len(set(review_ids)) == 2
    assert retry[:-1] == follow_ups[-1]
    assert retry[-1]["role"] == "user"
    assert result["proposal"]["targetLabel"] == "Overview 2"
    events = [e["meta"] for e in env["store"].list_trace_events(trace.trace_id)
              if e["stage"] == "model_started"]
    assert [event["modelCallIndex"] for event in events] == [1, 2, 3, 4]

    def chars(*messages):
        return sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)

    for event, messages in zip(events, (first, *follow_ups, retry), strict=True):
        assert event["inputChars"] == len(json.dumps(messages, ensure_ascii=False))
        assert event["inputSegmentChars"] == {
            "system": chars(messages[0]), "initialContext": chars(messages[1]),
            "toolCalls": chars(*messages[2:3]), "toolResults": chars(*messages[3:5]),
            "reviewRequest": chars(*messages[5:6]), "feedback": chars(*messages[6:]),
        }
        assert event["toolDeclarationChars"] > 0
