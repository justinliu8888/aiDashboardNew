import asyncio

import pytest

from app.tools.component_tools import make_tool_handlers
from tests.test_trial_browser_measurements import _case, _review, chrome


@pytest.mark.parametrize("outer_only", [False, True])
def test_chrome_table_border_repair_preserves_supply(chrome, outer_only):
    async def run():
        service, component, supply, requirements, _ = _case(chrome)
        quote = "The table must have inner and outer borders."
        service.source_text += " " + quote
        metric, actual, expected = ("borderScope", "outer", "all") if outer_only else ("bordered", False, True)
        requirements.append({"id": "table-border", "source": {"quote": quote},
                             "expect": {"type": "geometry", "metric": metric, "value": expected},
                             "target": {"path": "custom.items.item-table"}})
        table = component["custom"]["items"][2]["table"]
        if outer_only:
            table["borderStyle"] = {"scope": "outer", "opacity": .5}
        else:
            table["bordered"] = False
        first = await service.execute(component, supply, requirements=requirements)
        assert first.code == "REVIEW_PENDING", first.observation
        review = _review(service)
        rejected = service.adjudicate_review(review)
        assert rejected["code"] == "REQUIREMENTS_UNMET", rejected
        assert [(v["metric"], v["actual"]) for v in rejected["unmet"]] == [(metric, actual)]
        offer = rejected["repairable"]
        field = "borderStyle.scope" if outer_only else "bordered"
        patch = {"path": f"custom.items[2].table.{field}", "value": expected}
        assert offer["example"]["repairs"] == [patch]
        handlers = await make_tool_handlers(None, None, {
            "reportId": "local", "targetId": "comp-a", "baseVersion": 8}, trial=service)
        repair = handlers["trial_component_change"]
        invalid = await repair({"attemptId": offer["attemptId"], "repairs": [patch, {
            "path": "custom.items[2].table.rows[0].value", "value": 999}]})
        assert invalid.error_code == "REPAIR_INVALID"
        assert service.trial.last_valid is None
        second = (await repair(offer["example"])).trial_outcome
        assert second.code == "REVIEW_PENDING", second.observation
        assert second.proof["supplyHash"] == first.proof["supplyHash"]
        assert second.example_provenance == first.example_provenance
        assert service.adjudicate_review(review)["code"] == "REVIEW_STALE"
        assert service.adjudicate_review(_review(service, met=False))["code"] == "REVIEW_ACCEPTED"

    asyncio.run(run())


@pytest.mark.parametrize("width", [480, 920])
def test_chrome_nested_pie_center_repair_preserves_supply(chrome, width):
    async def run():
        service, component, supply, requirements, outer = _case(chrome)
        service.viewport["width"] = width
        quote = "The outer ring center is 30% of the component width."
        service.source_text += " " + quote
        outer["center"] = ["62%", "50%"]
        requirements = [{"id": "center", "source": {"quote": quote},
                         "expect": {"type": "geometry", "metric": "centerXPct", "value": 30, "unit": "%"},
                         "target": {"path": "custom.items.item-rings", "ring": "outer"}}]
        first = await service.execute(component, supply, requirements=requirements)
        assert first.code == "REVIEW_PENDING", first.observation
        rejected = service.adjudicate_review(_review(service))
        assert rejected["code"] == "REQUIREMENTS_UNMET", rejected
        assert abs(rejected["unmet"][0]["actual"] - 30) > 2
        offer = rejected["repairable"]
        assert offer["example"]["repairs"][0]["path"] == "custom.items[0].options.series[1].center[0]"
        handlers = await make_tool_handlers(None, None, {
            "reportId": "local", "targetId": "comp-a", "baseVersion": 8}, trial=service)
        second = (await handlers["trial_component_change"](offer["example"])).trial_outcome
        assert second.code == "REVIEW_PENDING", second.observation
        assert second.proof["supplyHash"] == first.proof["supplyHash"]
        verdict, = service.review_request_message()["facts"]["programVerdicts"]
        assert verdict["actual"] == pytest.approx(30, abs=.25)
        assert service.adjudicate_review(_review(service, met=False))["code"] == "REVIEW_ACCEPTED"

    asyncio.run(run())
