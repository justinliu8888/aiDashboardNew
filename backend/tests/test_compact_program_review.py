import asyncio

import pytest

from tests.conftest import AlwaysOkRenderer
from tests.test_review_convergence import make_case


ROWS = "Every row must be 26 px high."
SEMANTIC = "Keep the original meaning of the column labels."


class TableRenderer(AlwaysOkRenderer):
    def __init__(self, heights):
        self.heights = heights

    async def render(self, *args, **kwargs):
        result = await super().render(*args, **kwargs)
        if self.heights is not None:
            result["target"].update(measurementVersion=1, tableCount=1, tables=[{
                "path": ["t2"], "rowCount": len(self.heights),
                "rows": [{"bounds": {"height": height}} for height in self.heights],
            }])
        return result


def stage(heights, *, semantic=False):
    service, candidate, _ = make_case(f"{ROWS} {SEMANTIC}")
    service.renderer = TableRenderer(heights)
    requirements = [{"id": "row-height", "source": {"quote": ROWS},
                     "target": {"path": "custom.items.t2"},
                     "expect": {"type": "geometry", "metric": "rowHeight", "value": 26}}]
    if semantic:
        requirements.append({"id": "meaning", "source": {"quote": SEMANTIC},
                             "expect": {"type": "data"}})
    outcome = asyncio.run(service.execute(candidate, requirements=requirements))
    assert outcome.code == "REVIEW_PENDING", outcome.issues
    return service, outcome


def adjudicate(service, findings, *, omissions=()):
    return service.adjudicate_review({"kind": "review", "reviewId": service.review_request_message()["reviewId"],
                                      "findings": findings, "omissions": list(omissions)})


def test_settled_program_item_is_compact_and_needs_no_model_finding():
    heights = [25.9, 26, 26.1] * 20
    service, staged = stage(heights, semantic=True)
    request = service.review_request_message()
    assert request["requiredFindingIds"] == ["meaning"]
    summary, = request["facts"]["programVerdicts"]
    assert summary["verdict"] == "met"
    assert summary["actualCount"] == 60 and "actual" not in summary
    assert summary["evidenceRef"] == "target.tables[0].rows"

    assert adjudicate(service, [])["code"] == "REVIEW_FORMAT"
    assert service.trial.last_valid is None
    result = adjudicate(service, [{"requirementId": "meaning", "met": True, "evidence": "Labels preserved"}])
    assert result["code"] == "REVIEW_ACCEPTED"
    proof = result["outcome"].observation["reviewProof"]
    verdict, = proof["programVerdicts"]
    assert verdict["actual"] == heights
    assert verdict["expected"] == 26 and verdict["evidenceRef"] == summary["evidenceRef"]
    assert {f["requirementId"]: f for f in proof["findings"]}["row-height"] == {
        "requirementId": "row-height", "met": True, "evidence": "target.tables[0].rows"}
    assert service.trial.last_valid.revision == staged.trial_revision


@pytest.mark.parametrize("submit_claim", [False, True])
@pytest.mark.parametrize(("heights", "code", "key"), [
    ([26, 31, 26], "REQUIREMENTS_UNMET", "unmet"),
    (None, "REVIEW_EVIDENCE_MISSING", "unmeasured"),
])
def test_program_failure_blocks_with_or_without_a_model_pass(heights, code, key, submit_claim):
    service, staged = stage(heights)
    request = service.review_request_message()
    assert request["requiredFindingIds"] == []
    findings = [{"requirementId": "row-height", "met": True, "evidence": "Model says OK"}]
    result = adjudicate(service, findings if submit_claim else [])
    assert result["code"] == code
    assert result[key] == request["facts"]["programVerdicts"]
    assert result[key][0]["actual"] == heights
    assert service.trial.last_valid is None
    assert "reviewProof" not in staged.observation


def test_settled_items_do_not_skip_omission_check_or_accept_model_override():
    service, _ = stage([26])
    result = adjudicate(service, [], omissions=[{"quote": SEMANTIC, "suggest": "Verify labels"}])
    assert result["code"] == "REQUIREMENTS_OMITTED"
    assert service.trial.last_valid is None

    result = adjudicate(service, [{"requirementId": "row-height", "met": False,
                                  "evidence": "Model says failed"}])
    assert result["code"] == "REVIEW_ACCEPTED"
    finding, = result["outcome"].observation["reviewProof"]["findings"]
    assert finding == {"requirementId": "row-height", "met": True, "evidence": "target.tables[0].rows"}
