"""G3 comparator regressions, independent of supply and browser fixtures."""

from copy import deepcopy

import pytest

from app.services.display_projection import verify_materialized
from app.services.simulated_data import apply_supply_to_component


def test_consumers_must_read_fields_in_projected_rows():
    rows = [{"category": "A", "amount": 4}, {"category": "B", "amount": 0}]
    component = {"type": "custom", "custom": {"items": [
        {"id": "ring", "type": "pie", "options": {"series": [{"type": "pie"}]}},
        {"id": "grid", "type": "table", "table": {"columns": [{"key": "caption"}]}},
    ]}, "dataSlots": [{"id": "rows", "shape": "table", "valueType": "rows"}],
        "slotReferences": [{"path": ["ring"], "slot": "chart", "slotId": "rows"},
                           {"path": ["grid"], "slot": "table", "slotId": "rows"}]}

    def materialize():
        filled = apply_supply_to_component(component, {"rows": {"source": "displayPlan", "rows": rows}})
        return filled, verify_materialized(component, filled, declared_outputs={"rows": rows})

    _, issues = materialize()
    assert {i['path'] for i in issues if i['code'] == 'ROW_FIELD_UNBOUND' and
            i['details']['actual'] in ('name', 'value')} == {
        'slotReferences[0].nameField', 'slotReferences[0].valueField'}
    assert {i['details']['actual'] for i in issues if i['code'] == 'ROW_FIELD_UNBOUND'} == {
        'name', 'value', 'caption'}
    component['slotReferences'][0].update(nameField='category', valueField='amount')
    component['custom']['items'][1]['table']['columns'][0]['key'] = 'amount'
    filled, issues = materialize()
    assert not issues
    ring, grid = filled['custom']['items']
    assert ring['options']['series'][0]['data'] == [dict(name='A', value=4), dict(name='B', value=0)]
    assert [r['amount'] for r in grid['table']['rows']] == [4, 0]


@pytest.mark.parametrize(("field", "is_array", "bad", "code"), [
    ("text", False, "1995", "SCALAR_MISMATCH"),
    ("text", False, "{{slots.total}}", "UNRESOLVED_MARKER"),
    ("subtext", True, "1995", "SCALAR_MISMATCH"),
    ("subtext", True, None, "SCALAR_MISMATCH"),
])
def test_chart_title_checks_dynamic_slot(field, is_array, bad, code):
    title = {field: "{{slots.total}}", "left": "center"}
    before = {"type": "custom", "custom": {"items": [{"id": "ring", "type": "donut",
              "options": {"title": [{"text": r"\{{slots.literal}} {b}"}, title]
                          if is_array else title}}]}}
    filled = deepcopy(before)
    output_title = filled["custom"]["items"][0]["options"]["title"]
    target = output_title[1] if is_array else output_title
    outputs = {"total": 95}
    target[field] = "95"
    assert verify_materialized(before, filled, declared_outputs=outputs) == []

    target[field] = bad
    path = f"custom.items[0].options.title{'[1]' if is_array else ''}.{field}"
    issues = verify_materialized(before, filled, declared_outputs=outputs)
    assert [(issue["code"], issue["path"]) for issue in issues] == [(code, path)]


@pytest.mark.parametrize("content", [
    "Total 1,950 / Other 95 / Again 950 (ref 950; {b})",
    "Total 95 / Other 95 / Again 950 (ref 950; {b})",
    "Total 950 / Other 95 / Again 95 (ref 950; {b})",
])
def test_totals_match_their_own_placeholder_positions(content):
    def component(text):
        return {"type": "text", "text": {"blocks": [{"id": "summary", "content": text}]}}

    before = component("Total {{slots.total}} / Other {{slots.other}} / "
                       "Again {{slots.total}} (ref 950; {b})")
    outputs = {"total": 950, "other": 95}
    good = component("Total 950 / Other 95 / Again 950 (ref 950; {b})")
    assert verify_materialized(before, good, declared_outputs=outputs) == []

    issues = verify_materialized(before, component(content), declared_outputs=outputs)
    assert [(issue["code"], issue["path"]) for issue in issues] == [
        ("SCALAR_MISMATCH", "$.text.blocks.summary")]
    assert issues[0]["details"]["implementationFault"] is True


@pytest.mark.parametrize("damage", ["remove", "replace", "drop-data"])
def test_static_series_is_preserved_beside_dynamic_series(damage):
    before = {
        "type": "custom",
        "slotReferences": [{"path": ["group", "rings"], "slot": "chart", "slotId": "detail",
                            "series": [{"seriesId": "live"}]}],
        "custom": {"items": [{"id": "group", "type": "custom", "custom": {"items": [
            {"id": "rings", "type": "pie", "options": {"series": [
                {"id": "live", "type": "pie", "data": []},
                {"id": "baseline", "type": "pie", "data": [{"name": "Base", "value": 6}]},
            ]}},
        ]}}]},
    }
    filled = deepcopy(before)
    series = filled["custom"]["items"][0]["custom"]["items"][0]["options"]["series"]
    series[0]["data"] = [{"name": "Current", "value": 9}]
    outputs = {"detail": [{"name": "Current", "value": 9}]}
    assert verify_materialized(before, filled, declared_outputs=outputs) == []

    if damage == "remove":
        series.pop()
    elif damage == "replace":
        series[1]["data"][0]["value"] = 99
    else:
        del series[1]["data"]
    issues = verify_materialized(before, filled, declared_outputs=outputs)
    assert len(issues) == 1
    assert issues[0]["code"] == "SERIES_DATA_LOST"
    assert issues[0]["path"].startswith("custom.items.group.rings.options.series[1]")
    assert issues[0]["details"]["implementationFault"] is True


@pytest.mark.parametrize(("bad_row", "field"), [
    ({"label": "B", "color": "#222", "note": None}, "amount"),
    ({"label": "B", "amount": 0, "color": "#111", "note": None}, "color"),
    ({"label": "B", "amount": 0, "color": "#222"}, "note"),
])
def test_table_checks_every_declared_field_of_each_row(bad_row, field):
    before = {
        "type": "table",
        "slotReferences": [{"path": [], "slot": "table", "slotId": "detail"}],
        "table": {"columns": [{"key": "label"}, {"key": "color"}]},
    }
    rows = [{"label": "A", "amount": 5, "color": "#111"},
            {"label": "B", "amount": 0, "color": "#222", "note": None}]
    filled = deepcopy(before)
    filled["table"]["rows"] = deepcopy(rows)
    assert verify_materialized(before, filled, declared_outputs={"detail": rows}) == []

    filled["table"]["rows"][1] = bad_row
    issues = verify_materialized(before, filled, declared_outputs={"detail": rows})
    assert [(issue["code"], issue["path"]) for issue in issues] == [
        ("TABLE_ROWS_CHANGED", f"$.table.rows[1].{field}")]
    assert issues[0]["details"]["implementationFault"] is True
