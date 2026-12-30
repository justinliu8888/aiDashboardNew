import asyncio
import json
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from app.services.trial_service import TrialService
from tests.test_display_review import RING_TEXT, _candidate_output, _ring_candidate, report_template
from tests.test_review_render_evidence import renderer


@pytest.fixture
def chrome(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_ACCESS_TOKEN", raising=False)
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=frontend)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield renderer(tmp_path, binary="node", timeout=20, base_url=f"http://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _case(chrome):
    service = TrialService(None, report_id="local", session_id="local", request_id="local",
                           target_id="comp-a", base_version=8, user="test", baseline_template=report_template(),
                           user_text=RING_TEXT + "Outer radius 80 px. Gap 4 px. Five table rows. Full labels.",
                           renderer=chrome, viewport={"width": 480, "height": 650})
    raw = json.loads(_candidate_output(_ring_candidate()))
    comp = raw["componentAfter"]
    comp["custom"]["grid"].update(tracks=["68%", "32%"], rowTracks=["auto", "1fr"])
    for column in comp["custom"]["items"][2]["table"]["columns"]:
        column["width"] = 40
    options = comp["custom"]["items"][0]["options"]
    options.update(animation=False, title={"text": "95", "left": "center", "top": "middle"})
    outer, inner = options["series"]
    options["series"] = [inner, outer]  # Ring selection is independent of series order.
    outer.update(id=outer["name"], radius=[70, 80], minShowLabelAngle=0,
                 labelLayout={"hideOverlap": False},
                 label={"show": True, "position": "inside", "formatter": "{b}", "fontSize": 10, "color": "white"})
    inner.update(id=inner["name"], radius=[46, 66], label={"show": False})
    chart = {"path": "custom.items.item-rings"}

    def req(metric, quote, value, target, unit=None):
        expect = dict(type="geometry", metric=metric, value=value)
        if unit:
            expect["unit"] = unit
        return dict(id=metric, source={"quote": quote}, expect=expect, target=target)

    requirements = [
        req("outerRadius", "Outer radius 80 px.", 80, dict(chart, ring="outer"), "px"),
        req("ringGap", "Gap 4 px.", 4, chart, "px"),
        req("rowCount", "Five table rows.", 5, {"path": "custom.items.item-table"}),
        req("labelsComplete", "Full labels.", True, dict(chart, ring="outer")),
    ]
    return service, comp, raw["supply"], requirements, outer


def _review(service, *, met=True):
    message = service.review_request_message()
    return dict(reviewId=message["reviewId"], omissions=[], findings=[
        dict(requirementId=r["id"], met=met, evidence="review claim") for r in message["requirements"]])


@pytest.mark.parametrize("mutation", [None, "radius", "truncate"])
def test_real_chrome_verdict_controls_promotion(chrome, mutation):
    service, comp, supply, requirements, outer = _case(chrome)
    if mutation == "radius":
        outer["radius"][1] = 96
    if mutation == "truncate":
        outer["label"].update(width=10, overflow="truncate", formatter="{b}: {c} units")
    outcome = asyncio.run(service.execute(comp, supply, requirements=requirements))
    assert outcome.code == "REVIEW_PENDING", outcome.observation
    assert outcome.proof["renderInputHash"] == outcome.render["renderInputHash"]
    assert outcome.proof["measurementVersion"] == 1 and outcome.proof["measurementHash"]
    facts = service.review_request_message()["facts"]
    measured = facts["measurement"]
    assert measured["viewport"] == {"width": 480, "height": 650}
    assert measured["bounds"]["width"] != measured["viewport"]["width"]
    assert measured["textBlocks"][0]["text"] == "合计 95 台"
    table = measured["tables"][0]
    assert [row["cells"][1]["text"] for row in table["rows"]] == ["74", "13", "3", "5", "0"]
    pie = facts["pieLayouts"][0]
    assert pie["canvasDpr"] == 2 and pie["bounds"]["width"] < measured["bounds"]["width"]
    assert pie["centerText"][0]["drawnText"] == "95"
    outer_series = next(s for s in pie["series"] if s["seriesId"] == "外环")
    sectors = [item["sector"] for item in outer_series["items"]]
    assert len(sectors) == 4
    assert abs(sectors[0]["endDeg"] - sectors[0]["startDeg"]) == pytest.approx(360 * 74 / 95, abs=.002)
    verdicts = {v["metric"]: v for v in facts["programVerdicts"]}
    assert verdicts["ringGap"]["actual"] == pytest.approx(4, abs=.1)
    assert verdicts["outerRadius"]["actual"] == pytest.approx(96 if mutation == "radius" else 80, abs=.3)
    if mutation == "truncate":
        assert any(item["label"]["drawnText"] != item["label"]["fullText"] for item in outer_series["items"])
    else:
        labels = [(d["name"], d["label"]) for d in outer_series["items"]]
        assert all(label and label["visible"] and label["unclipped"] and label["drawnText"] == name
                   for name, label in labels), json.dumps(labels, ensure_ascii=False)
    submitted = _review(service, met=mutation is not None)
    result = service.adjudicate_review(submitted)
    if mutation:
        assert result["code"] == "REQUIREMENTS_UNMET"
        assert [v["metric"] for v in result["unmet"]] == ["outerRadius" if mutation == "radius" else "labelsComplete"]
        assert service.trial.last_valid is None
    else:
        assert result["code"] == "REVIEW_ACCEPTED", (result, outer_series)
        assert result["outcome"].observation["reviewProof"]["programVerdicts"] == list(verdicts.values())
        assert service.trial.last_valid is not None
    assert service.adjudicate_review(submitted)["code"] == "REVIEW_STALE"


def test_old_browser_evidence_cannot_pass_and_can_be_remeasured(chrome, monkeypatch):
    service, comp, supply, requirements, _ = _case(chrome)
    render = chrome.render

    async def without_measurement(*args, **kwargs):
        result = await render(*args, **kwargs)
        result["target"].pop("measurementVersion")
        return result

    monkeypatch.setattr(chrome, "render", without_measurement)
    first = asyncio.run(service.execute(comp, supply, requirements=requirements))
    assert first.code == "REVIEW_PENDING", first.observation
    stale = _review(service)
    blocked = service.adjudicate_review(stale)
    assert blocked["code"] == "REVIEW_EVIDENCE_MISSING" and len(blocked["unmeasured"]) == 4
    assert service.trial.last_valid is None

    monkeypatch.setattr(chrome, "render", render)
    second = asyncio.run(service.retry_pending_review(service.pending_requirements()))
    assert second.code == "REVIEW_PENDING", second.observation
    assert first.preview_payload == second.preview_payload and first.proof["supplyHash"] == second.proof["supplyHash"]
    assert service.adjudicate_review(stale)["code"] == "REVIEW_STALE"
    result = service.adjudicate_review(_review(service))
    assert result["code"] == "REVIEW_ACCEPTED", result


def test_measured_radius_repair_is_atomic_and_reuses_original_supply(chrome):
    from app.tools.component_tools import make_tool_handlers

    async def run():
        service, comp, supply, requirements, outer = _case(chrome)
        outer["radius"][1] = 96
        first = await service.execute(comp, supply, requirements=requirements)
        old_review = _review(service)
        rejected = service.adjudicate_review(old_review)
        offer = rejected["repairable"]
        path = "custom.items[0].options.series[1].radius[1]"
        assert offer["paths"] == [path]
        assert offer["example"]["repairs"] == [{"path": path, "value": 80}]
        handlers = await make_tool_handlers(None, None, {
            "reportId": "local", "targetId": "comp-a", "baseVersion": 8}, trial=service)
        repair = handlers["trial_component_change"]
        for bad in ({"path": "layout.w", "value": 20}, {"path": path, "value": -1}):
            patches = ([{"path": path, "value": 80}, bad] if bad["path"] != path else [bad])
            invalid = await repair({"attemptId": offer["attemptId"], "repairs": patches})
            assert invalid.error_code == "REPAIR_INVALID"
            assert invalid.data["repairable"] == offer
            assert service.trial.last_valid is None
        second = (await repair(offer["example"])).trial_outcome
        assert second.code == "REVIEW_PENDING", second.observation
        assert second.proof["supplyHash"] == first.proof["supplyHash"]
        assert second.example_provenance == first.example_provenance
        assert service.adjudicate_review(old_review)["code"] == "REVIEW_STALE"
        assert (await repair(offer["example"])).error_code == "REPAIR_INVALID"
        assert service.adjudicate_review(_review(service, met=False))["code"] == "REVIEW_ACCEPTED"
        assert service.trial.last_valid.revision == second.trial_revision

    asyncio.run(run())
