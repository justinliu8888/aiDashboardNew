from copy import deepcopy
import hashlib
import json

import pytest

from app.services.component_template_registry import COMPONENT_TEMPLATES, TemplateInputError
from app.services.component_contract import component_at_path
from app.services.display_data_plan import evaluate_display_data_plan
from app.services.example_provenance import resolve_example_provenance
from app.services.simulated_data import apply_supply_to_component
from tests.component222_stream_evidence import SOURCE, TRACE, replay


@pytest.fixture
def frozen_source():
    sample = replay._read_source(str(SOURCE), TRACE)
    assert (sample["report_id"], sample["target_id"], sample["base_version"]) == (
        replay.REPORT_ID, replay.TARGET_ID, 8)
    assert hashlib.sha256(replay._norm_def_bytes(sample["definition_json"])).hexdigest() == replay.DEF_SHA256
    expected = replay._source_oracle(sample["text"], frozen=True)
    definition = json.loads(sample["definition_json"])
    baseline, = [node for node in definition["sections"] if node["id"] == sample["target_id"]]
    rows = [{"status": row["label"], "units": row["value"], "tint": row["color"]} for row in expected["rows"]]
    inputs = {"user_text": sample["text"], "rows": rows, "client_message_id": "g1-original",
              "example_ref": {"messageId": "g1-original", "quote": "\u6b63\u5e38\uff1a74 \u4e2a"}}
    return baseline, inputs


def _build(baseline, inputs):
    return COMPONENT_TEMPLATES["device_status_double_ring"](baseline, **inputs)


def _materialize(component, source):
    values, errors, _ = evaluate_display_data_plan(component["displayDataPlan"], source)
    assert not errors, errors
    results = {key: {"source": "displayPlan", ("rows" if isinstance(value, list) else "value"): value}
               for key, value in values.items()}
    return values, apply_supply_to_component(component, results)


def test_g1_original_provenance_and_reactive_display(frozen_source):
    baseline, inputs = frozen_source
    source_before = SOURCE.read_bytes()
    before = deepcopy((baseline, inputs))
    trial = _build(baseline, inputs)
    component, supply = trial["componentAfter"], trial["supply"]
    for key in ("id", "layout", "title", "backgroundImage"):
        assert component[key] == baseline[key]
    assert (baseline, inputs) == before
    assert component["custom"]["grid"]["tracks"] == ["65%", "35%"]
    chart = component_at_path(component, ["rings"])["options"]
    assert chart["title"]["text"] == "{{slots.total}}"
    assert chart["tooltip"]["formatter"] == "{b}\uff1a{c}\uff08{d}%\uff09"
    assert [(s["id"], s["radius"], s["data"], s["label"]["show"]) for s in chart["series"]] == [
        ("outer", [70, 80], [], True), ("inner", [46, 66], [], False)]
    assert chart["series"][0]["center"] == chart["series"][1]["center"] == ["46%", "52%"]
    assert chart["color"] == [row["tint"] for row in inputs["rows"][:-1]]

    provenance = resolve_example_provenance(
        inputs["user_text"], component["displayDataPlan"], supply["examples"], supply["exampleRefs"],
        client_message_id=inputs["client_message_id"])
    assert not provenance.problems
    assert provenance.rows == {"facts": inputs["rows"]}
    seen = {(item.row_key, item.field, item.value) for item in provenance.evidence}
    assert seen >= {(row["status"], key, row[key]) for row in inputs["rows"] for key in ("units", "tint")}
    for item in provenance.evidence:
        assert item.message_id == inputs["client_message_id"]
        start, stop = item.span
        assert str(item.value) in inputs["user_text"][start:stop]

    mutated = deepcopy(supply["examples"])
    mutated["facts"][0]["units"] = 75  # Source-only counterfactual, not a new verified quotation.
    for source, expected_rows, total in (
        (supply["examples"], inputs["rows"], 95), (mutated, mutated["facts"], 96),
    ):
        values, filled = _materialize(component, source)
        assert values == {"detail": expected_rows, "ring": expected_rows[:-1], "total": total}
        series_data = [{"name": row["status"], "value": row["units"]} for row in expected_rows[:-1]]
        options = component_at_path(filled, ["rings"])["options"]
        assert [series["data"] for series in options["series"]] == [series_data, series_data]
        assert options["title"]["text"] == str(total)
        heading, = component_at_path(filled, ["side", "heading"])["text"]["blocks"]
        assert heading["content"] == f"\u8bbe\u5907\u603b\u6570\uff1a{total}"
        assert component_at_path(filled, ["side", "detail-table"])["table"]["rows"] == expected_rows
    assert chart["title"]["text"] == "{{slots.total}}"
    assert SOURCE.read_bytes() == source_before


@pytest.mark.parametrize("fault", ["wrong_value", "wrong_row", "wrong_color", "wrong_message", "invented_quote"])
def test_g1_rejects_bad_provenance_without_editing_baseline(frozen_source, fault):
    baseline, inputs = frozen_source
    before = deepcopy(baseline)
    if fault == "wrong_value":
        inputs["rows"][0]["units"] = 75
    elif fault == "wrong_row":
        inputs["rows"][0]["units"], inputs["rows"][1]["units"] = 13, 74
    elif fault == "wrong_color":
        inputs["rows"][0]["tint"] = inputs["rows"][1]["tint"]
    elif fault == "wrong_message":
        inputs["example_ref"]["messageId"] = "a-different-user-message"
    else:
        inputs["example_ref"]["quote"] = "not in the message"
    with pytest.raises(TemplateInputError, match="provenance") as exc:
        _build(baseline, inputs)
    expected_codes = {
        "wrong_value": ("EXAMPLE_FIELD_NO_EVIDENCE", "supply.examples.facts[0].units"),
        "wrong_row": ("EXAMPLE_FIELD_NO_EVIDENCE", "supply.examples.facts[0].units"),
        "wrong_color": ("EXAMPLE_FIELD_NO_EVIDENCE", "supply.examples.facts[0].tint"),
        "wrong_message": ("EXAMPLE_REF_NOT_IN_TEXT", "supply.exampleRefs.facts.messageId"),
        "invented_quote": ("EXAMPLE_REF_NOT_IN_TEXT", "supply.exampleRefs.facts.quote"),
    }
    assert expected_codes[fault] in {(p["code"], p["path"]) for p in exc.value.problems}
    assert baseline == before


def test_g1_existing_binding_and_slot_identity_survive_collision(frozen_source):
    baseline, inputs = frozen_source
    existing_slot = {"id": "total", "label": "Existing", "shape": "metric", "valueType": "number",
                     "format": "integer", "precision": 0, "unit": "kWh", "semanticKey": "energy",
                     "required": True}
    baseline["dataSlots"] = [existing_slot]
    baseline["dataBindings"] = {"inputs": [{"id": "energy-source"}],
                                "targets": [{"slotId": "total", "inputId": "energy-source"}]}
    before = deepcopy(baseline)
    component = _build(baseline, inputs)["componentAfter"]
    assert baseline == before
    assert component["dataBindings"] == before["dataBindings"]
    assert component["dataSlots"][0] == existing_slot
    assert [slot["id"] for slot in component["dataSlots"]] == ["total", "detail", "ring", "total_1"]
    assert [ref["slotId"] for ref in component["slotReferences"] if ref["slot"] in ("title", "text:total-text")] == [
        "total_1", "total_1"]
    component["dataBindings"]["targets"][0]["inputId"] = "candidate-only"
    component["layout"]["w"] = 1
    assert baseline == before
    assert _build(baseline, inputs)["componentAfter"]["dataBindings"] == before["dataBindings"]


def test_g1_bound_child_is_not_silently_removed(frozen_source):
    baseline, inputs = frozen_source
    baseline["custom"]["items"][0]["dataBindings"] = {"inputs": [{"id": "keep-me"}]}
    before = deepcopy(baseline)
    with pytest.raises(TemplateInputError, match="baseline") as exc:
        _build(baseline, inputs)
    assert any("WRITE_FORBIDDEN" in problem for problem in exc.value.problems)
    assert baseline == before
