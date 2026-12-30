import asyncio

import pytest

from app.services.display_requirements import discover_display_requirements, normalize_requirements
from app.services.trial_service import TrialService
from tests.test_display_review import report_template
from tests.test_trial_browser_measurements import chrome


def _composite(*children):
    return {"id": "panel", "title": "Panel", "type": "custom", "layout": {"x": 0, "y": 0, "w": 4, "h": 3},
            "custom": {"grid": {"columns": 1, "rows": len(children)}, "items": list(children)}}


def _pie():
    return {"id": "distribution", "title": "Distribution", "type": "pie", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
            "options": {"animation": False, "series": [{"type": "pie", "radius": [75, 130],
                "data": [{"name": f"Category-{index:02}", "value": 1} for index in range(1, 32)],
                "labelLayout": {"hideOverlap": False},
                "label": {"show": True, "position": "outside", "formatter": "{b}"}}]}}


def test_nested_unique_metrics_require_matching_stable_targets():
    pie = _pie()
    table = {"id": "details", "type": "table"}
    component = _composite(pie, {**_composite(table), "id": "sidebar"})
    text = "外半径 130px。表格由 31 行 2 列组成。"
    _, issues = normalize_requirements([], user_text=text, component=component)
    assert [(i.details["metric"], i.details["value"], i.details["target"]["path"]) for i in issues] == [
        ("outerRadius", 130, "custom.items.distribution"),
        ("rowCount", 31, "custom.items.sidebar.custom.items.details"),
        ("columnCount", 2, "custom.items.sidebar.custom.items.details"),
    ]
    requirements = [
        dict(id="radius", source={"quote": "外半径 130px"}, target={"logicalName": "distribution"},
             expect={"type": "geometry", "metric": "outerRadius", "value": 130}),
        *[dict(id=metric, source={"quote": "表格由 31 行 2 列组成"},
               target={"path": "custom.items[1].custom.items[0]"},
               expect={"type": "geometry", "metric": metric, "value": value})
          for metric, value in [("rowCount", 31), ("columnCount", 2)]],
    ]
    assert not normalize_requirements(requirements, user_text=text, component=component)[1]
    for other in ({**pie, "id": "another-pie"}, {"id": "distribution", "type": "text"}):
        ambiguous = _composite(pie, other, table)
        assert [item["metric"] for item in discover_display_requirements(text, ambiguous)] == [
            "rowCount", "columnCount"]


def test_natural_label_measurement_does_not_duplicate_or_guess():
    text = "Pie labels must not be truncated."
    pie = _pie()
    component = _composite(pie)
    raw = [dict(id="labels", source={"quote": text}, target={"logicalName": "distribution"},
                expect={"type": "geometry", "metric": "labelsComplete", "value": True})]
    explicit, issues = normalize_requirements(raw, user_text=text, component=component)
    assert not issues and [req["id"] for req in explicit] == ["labels"]
    first, issues = normalize_requirements([], user_text=text, component=component)
    assert not issues and len(first) == 1
    assert normalize_requirements(first, user_text=text, component=component) == (first, [])
    pie["options"]["series"].append({"type": "pie"})
    assert normalize_requirements([], user_text=text, component=component) == ([], [])


@pytest.mark.parametrize("truncate", [False, True], ids=["complete-31", "truncated-31"])
def test_natural_labels_are_measured_by_real_chrome(chrome, truncate):
    pie = _pie()
    component = _composite(pie)
    if truncate:
        # Corrupt only the final label: a short evidence prefix must not pass.
        pie["options"]["series"][0]["data"][-1]["label"] = {"width": 25, "overflow": "truncate"}
    service = TrialService(None, report_id="local", session_id="local", request_id="local",
                           target_id="panel", base_version=1, user="test",
                           baseline_template={**report_template(), "sections": [component]},
                           user_text="所有饼图标签必须完整显示。",
                           renderer=chrome, viewport={"width": 720, "height": 650})
    outcome = asyncio.run(service.execute(component, requirements=[]))
    assert outcome.code == "REVIEW_PENDING", outcome.observation
    request = service.review_request_message()
    verdict, = request["facts"]["programVerdicts"]
    assert verdict["metric"] == "labelsComplete" and verdict["actual"] is not truncate
    assert verdict["evidenceRef"]
    chart, = request["facts"]["pieLayouts"]
    assert chart["path"] == ["distribution"]
    series, = chart["series"]
    assert len(series["items"]) == 31
    mismatches = [index for index, item in enumerate(series["items"], 1)
                  if item["label"]["drawnText"] != f"Category-{index:02}"]
    assert mismatches == ([31] if truncate else [])
    result = service.adjudicate_review(dict(reviewId=request["reviewId"], omissions=[], findings=[
        dict(requirementId=verdict["requirementId"], met=truncate, evidence="contrary review claim")]))
    assert result["code"] == ("REQUIREMENTS_UNMET" if truncate else "REVIEW_ACCEPTED"), result
    assert (service.trial.last_valid is None) == truncate
