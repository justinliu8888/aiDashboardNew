"""Production provenance checks for scoped data and multiple fields."""
import copy

import pytest

from app.services.example_provenance import resolve_example_provenance


def _resolve(text, refs, examples, fields, **kwargs):
    return resolve_example_provenance(text, {
        "datasets": [{"id": name, "source": "userExample", "rowKey": "object",
                      "fields": fields} for name in examples],
        "outputs": [{"from": name, "slotId": name, "op": "project",
                     "fields": list(fields)} for name in examples],
    }, examples, refs, request_id="req", **kwargs)


def test_distinct_sources_and_fields():
    west = "西仓：甲 高度 12 米，甲 重量 30 吨"
    east = "东仓：甲 高度 15 米，甲 重量 28 吨"
    text = west + "\n" + east
    rows = {"west": [{"object": "甲", "height": 12, "weight": 30}],
            "east": [{"object": "甲", "height": 15, "weight": 28}]}
    refs = {"west": {"messageId": "current", "quote": west, "rowRefs": {
                        "甲": {"fields": {
                            "height": {"quote": "甲 高度 12 米", "label": "高度", "unit": "米"},
                            "weight": {"quote": "甲 重量 30 吨", "label": "重量", "unit": "吨"}}}}},
            "east": {"messageId": "current", "quote": east, "rowRefs": {
                        "甲": {"fields": {
                            "height": {"quote": "甲 高度 15 米", "label": "高度", "unit": "米"},
                            "weight": {"quote": "甲 重量 28 吨", "label": "重量", "unit": "吨"}}}}}}
    fields = {"object": "string", "height": "integer", "weight": "integer"}
    verified = _resolve(text, refs, rows, fields)
    assert verified.ok, verified.problems
    assert {(e.dataset, e.field, text[slice(*e.span)], e.unit) for e in verified.evidence
            if e.field != "object"} == {("west", "height", "12", "米"),
                                       ("west", "weight", "30", "吨"),
                                       ("east", "height", "15", "米"),
                                       ("east", "weight", "28", "吨")}
    swapped = copy.deepcopy(rows)
    swapped["west"], swapped["east"] = swapped["east"], swapped["west"]
    assert not _resolve(text, refs, swapped, fields).ok
    swapped = copy.deepcopy(rows)
    swapped["west"][0].update(height=30, weight=12)
    assert not _resolve(text, refs, swapped, fields).ok
    bad_ref = copy.deepcopy(refs)
    bad_ref["west"]["rowRefs"]["甲"]["fields"]["height"]["quote"] = "甲 高度 15 米"
    assert not _resolve(text, bad_ref, rows, fields).ok


@pytest.mark.parametrize("ref", [
    {"messageId": "", "quote": "甲 12"}, "甲 12", None,
])
def test_malformed_ref_cannot_authorize_examples(ref):
    assert not _resolve("甲 12", {"a": ref}, {"a": [{"object": "甲", "value": 12}]},
                        {"object": "string", "value": "integer"}).ok


def test_split_evidence_keeps_message_boundary():
    text = "甲 12"
    result = _resolve(text, {"a": {"messageId": "current", "quote": text, "scopes": [
        {"messageId": "answer-1", "quote": "甲 色号 #ABCDEF"},
    ]}}, {"a": [{"object": "甲", "value": 12, "color": "#ABCDEF"}]},
        {"object": "string", "value": "integer", "color": "string"},
        related_messages={"answer-1": "甲 色号 #ABCDEF"})
    assert result.ok, result.problems
    by_field = {e.field: e for e in result.evidence}
    assert by_field["value"].message_id == "req"
    assert by_field["color"].message_id == "answer-1"
