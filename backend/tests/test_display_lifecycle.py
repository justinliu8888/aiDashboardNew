"""G5：凭据版本、应用一致性与复核未完成不落草案（20261224 任务书 §九）。

- trialReceipt 携带要求版本/摘要与共享数据计划身份（凭据版本化）；
- 预览读回的凭据与生成时一致（同一修订同凭据）；
- 复核未完成（预算耗尽/停止）不得产生待确认草案，旧草案与版本零写入；
- SKIPPED 渲染凭据的不可应用规则与恢复边界由既有 A 批节点覆盖
  （test_component_capability_gaps::test_skipped_preview_revalidate 等，
  本文件在「必须实际执行」清单中引用）。
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.services import clock, display_requirements
from app.services.component_contract import normalize_component
from app.services.component_workspace import ApplyRejected, WorkspaceService, g5_receipt_binding
from app.services.trial_service import canonical_sha256
from app.storage.sqlite_store import Store
from tests.test_display_review import (
    _candidate_output, _ring_candidate, make_g4_env, make_settings, report_template, _send,
)


def test_receipt_carries_requirements_and_plan_identity(tmp_path, monkeypatch):
    """G5.1：凭据版本字段随草案固化且预览读回一致。"""
    settings = make_settings(tmp_path, 18999)
    settings.round_model_budget = 6
    env = make_g4_env(tmp_path, monkeypatch, settings)
    env["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []})})
    result = _send(env, "左侧两层圆环右侧明细，正常 74 #CCFF75、故障 13 #FF595E、"
                        "危险 3 #FFD58A、未知 5 #D5E5F2、禁止 0 #000000，"
                        "圆心和右侧显示明细合计。", mid="g5-receipt")
    assert result["status"] == "COMPLETED", json.dumps(result.get("failure"), ensure_ascii=False)[:300]
    proposal = result.get("proposal")
    assert proposal is not None, "复核链应产出待确认草案"
    ws = WorkspaceService(env["store"])
    preview = asyncio.run(ws.preview_revision(
        "rpt-display", "tester", proposal["proposalId"], proposal["proposalRevision"]))
    receipt = preview.get("trialReceipt") or {}
    assert receipt.get("requirementsVersion"), \
        f"凭据必须携带要求版本：{sorted(receipt)[:12]}"
    assert receipt.get("requirementsDigest"), "凭据必须携带要求摘要"
    assert receipt.get("displayPlanIdentity"), "凭据必须携带计划身份"
    # 同修订二次预览：凭据逐字段一致（同一修订同凭据）
    preview2 = asyncio.run(ws.preview_revision(
        "rpt-display", "tester", proposal["proposalId"], proposal["proposalRevision"]))
    receipt2 = preview2.get("trialReceipt") or {}
    for key in ("requirementsVersion", "requirementsDigest", "displayPlanIdentity",
                "trialId", "trialRevision"):
        assert receipt2.get(key) == receipt.get(key), f"凭据 {key} 二次读取不一致"


def test_unfinished_review_never_creates_draft(tmp_path, monkeypatch):
    """复核未完成（预算耗尽）→ 无草案、零写入；已有草案与正式版本保住。"""
    settings = make_settings(tmp_path, 18999)
    settings.round_model_budget = 2
    env = make_g4_env(tmp_path, monkeypatch, settings)
    env["fake"].scripted_turns.append({"content": _candidate_output(_ring_candidate())})
    env["fake"].scripted_turns.append({"content": json.dumps({
        "kind": "review", "reviewId": "STALE-OLD", "findings": [], "omissions": []})})
    result = _send(env, "左侧两层圆环右侧明细，正常 74 #CCFF75、故障 13 #FF595E、"
                        "危险 3 #FFD58A、未知 5 #D5E5F2、禁止 0 #000000，"
                        "圆心和右侧显示明细合计。", mid="g5-noreview")
    assert result["status"] != "COMPLETED", "复核未完成不得交付"
    assert result.get("proposal") is None, "复核未完成不得有草案"
    state = env["ws"].read_current("rpt-display", "tester")
    assert state["version"] == 1, "正式版本零写入"


@pytest.fixture
def settled_draft(tmp_path):
    store = Store(tmp_path / "lifecycle.db")
    now = clock.iso(clock.now())
    template = report_template()
    template["sections"] = [{**template["sections"][1], "id": "comp-a"}]
    store.create_report("rpt-display", "展示验收", "tester", template, now)
    sid = store.get_or_create_session("rpt-display", "component", now, user="tester")
    store.create_proposal(dict(proposal_id="prop-g5", report_id="rpt-display", session_id=sid,
                               mode="component", target_id="comp-a", base_version=1,
                               current_revision=1, created_at=now, updated_at=now))
    candidate = normalize_component({**template["sections"][0], "title": "验收后的标题"})
    payload = {**template, "sections": [candidate]}
    supply = dict(supply_id="supply-g5", report_id="rpt-display", target_id="comp-a",
                  window={}, signatures=[], results={}, data_identity="source-original",
                  generator_version="sim-test", created_at=now)
    requirements = [{"id": "req-title", "mandatory": True}]
    receipt = dict(
        trialId="trial-g5", trialRevision=1, displayPlanIdentity=None,
        requirementsVersion=display_requirements.requirement_version(requirements, base_version=1),
        requirementsDigest=display_requirements.requirements_digest(requirements),
        reviewProof={"reviewId": "rvw-current", "status": "ACCEPTED", "requirements": requirements,
                     "findings": [{"requirementId": "req-title", "met": True, "evidence": "title"}]},
        render={"status": "ok", "renderInputHash": "render-input"},
        supplyIdentity={"supplyId": "supply-g5"},
        proof={"componentHash": canonical_sha256(candidate), "previewPayloadHash": canonical_sha256(payload),
               "contextHash": "context-hash", "renderInputHash": "render-input", "supplyHash": canonical_sha256({
                   "window": {}, "signatures": [], "results": {}, "dataIdentity": "source-original",
                   "generatorVersion": "sim-test"})},
    )
    with store.transaction() as conn:
        store.insert_supply(supply, conn=conn)
        store.insert_revision(dict(proposal_id="prop-g5", revision=1, request_id="req-g5",
                                   component_after=candidate, preview_payload=payload, trial_receipt=receipt,
                                   supply_id="supply-g5", status="WAITING_CONFIRMATION", created_at=now), conn=conn)
        store.save_snapshot(sid, "req-g5", {
            "proposalRef": {"proposalId": "prop-g5", "proposalRevision": 1, "targetId": "comp-a", "baseVersion": 1},
            "g5ReceiptBinding": g5_receipt_binding(receipt),
        }, now, conn=conn)
    args = dict(report_id="rpt-display", user="tester", proposal_id="prop-g5", revision=1,
                base_version=1, idempotency_key="g5-exact")
    yield store, WorkspaceService(store), args, sid
    store.close()


def _preview(ws, args, renderer=None):
    return asyncio.run(ws.preview_revision(args["report_id"], args["user"], args["proposal_id"],
                                           args["revision"], renderer=renderer))


@pytest.mark.parametrize("tamper", ["requirements", "source", "payload", "review-id", "downgrade", "legacy"])
def test_receipt_compatibility_and_exact_apply(settled_draft, tamper):
    store, ws, args, sid = settled_draft
    pid, rev = args["proposal_id"], args["revision"]
    original = store.get_revision(pid, rev)
    payload = copy.deepcopy(original["preview_payload"])
    receipt = copy.deepcopy(original["trial_receipt"])
    if tamper == "requirements":
        receipt["reviewProof"]["requirements"][0]["mandatory"] = False
    elif tamper == "source":
        with store.transaction() as conn:
            conn.execute("UPDATE supply_records SET data_identity = ? WHERE supply_id = ?",
                         ("source-replaced", "supply-g5"))
    elif tamper == "payload":
        payload["title"] = "不属于该修订的载荷"
    elif tamper == "review-id":
        receipt["reviewProof"]["reviewId"] = "rvw-obsolete"
    else:
        for key in ("requirementsVersion", "requirementsDigest", "displayPlanIdentity", "reviewProof"):
            receipt.pop(key)
        if tamper == "legacy":
            snap = store.load_snapshot(sid, "req-g5")
            snap.pop("g5ReceiptBinding")
            store.save_snapshot(sid, "req-g5", snap, clock.iso(clock.now()))
    store.update_revision_meta(pid, rev, trial_receipt=receipt, preview_payload=payload)
    if tamper != "legacy":
        before = ws.read_current(args["report_id"], args["user"])
        with pytest.raises(ApplyRejected) as refused:
            _preview(ws, args)
        assert refused.value.code == "PREVIEW_PROOF_MISMATCH"
        with pytest.raises(ApplyRejected) as refused:
            ws.apply_revision(**args)
        assert refused.value.code == "APPLY_PROOF_MISMATCH"
        assert ws.read_current(args["report_id"], args["user"]) == before
        assert store.get_revision(pid, rev)["trial_receipt"] == receipt
        assert store.get_proposal(pid)["status"] == "WAITING_CONFIRMATION"
        assert store.get_receipt(args["idempotency_key"]) is None
        assert store.list_messages(sid) == []
        assert ws.applied_previews(args["report_id"], args["user"]) == {}
        with store.transaction() as conn:
            conn.execute("UPDATE supply_records SET data_identity = ? WHERE supply_id = ?",
                         ("source-original", "supply-g5"))
            store.update_revision_meta(pid, rev, trial_receipt=original["trial_receipt"],
                                       preview_payload=original["preview_payload"], conn=conn)
    preview = _preview(ws, args)
    assert preview["previewPayload"] == original["preview_payload"]
    assert preview["trialReceipt"]["proof"] == original["trial_receipt"]["proof"]
    if tamper == "legacy":
        assert preview["verification"]["verified"] is True
        assert store.get_revision(pid, rev)["trial_receipt"] == receipt
    report_id, user, key = args["report_id"], args["user"], args["idempotency_key"]
    target = original["component_after"]["id"]
    before = ws.read_current(report_id, user)
    baseline = store.get_design_revision(report_id, 1)
    assert before["version"] == 1 and [v["version"] for v in store.list_versions(report_id)] == [1]
    assert store.get_receipt(key) is None
    assert store.list_messages(sid) == []
    applied = ws.apply_revision(**args)
    assert (applied["proposalId"], applied["proposalRevision"], applied["baseVersion"],
            applied["appliedVersion"], applied["targetId"]) == (pid, rev, 1, 2, target)
    assert applied["changed"] is True

    def assert_applied_state():
        expected = copy.deepcopy(before["template"])
        expected["sections"] = [original["component_after"] if section["id"] == target else section
                                for section in expected["sections"]]
        current = ws.read_current(report_id, user)
        assert current["version"] == 2
        assert current["template"] == expected, "APPLY-DEFINITION"
        assert [v["version"] for v in store.list_versions(report_id)] == [1, 2]
        assert store.get_design_revision(report_id, 1) == baseline
        proposal = store.get_proposal(pid)
        assert (proposal["status"], proposal["current_revision"]) == ("APPLIED", rev)
        link = store.get_version_preview(report_id, 2, target)
        assert (link["proposal_id"], link["revision"], link["supply_id"]) == (
            pid, rev, original["supply_id"]), "APPLY-PREVIEW-LINK"
        assert link["proof"] == preview["trialReceipt"]["proof"]
        assert ws.applied_previews(report_id, user)[target]["previewPayload"] == preview["previewPayload"]
        assert store.get_receipt(key)["receipt"] == applied
        assert [message["payload"]["applyReceipt"] for message in store.list_messages(sid)] == [applied]

    assert_applied_state()
    assert ws.apply_revision(**args) == applied
    assert_applied_state()


def test_unverified_review_never_applies(settled_draft):
    store, ws, args, sid = settled_draft
    pid, rev = args["proposal_id"], args["revision"]
    row = store.get_revision(pid, rev)
    receipt = row["trial_receipt"]
    receipt.pop("reviewProof")
    receipt["render"] = {"status": "SKIPPED"}
    store.update_revision_meta(pid, rev, trial_receipt=receipt, preview_payload=row["preview_payload"])
    snapshot = store.load_snapshot(sid, "req-g5")
    snapshot.pop("g5ReceiptBinding")
    store.save_snapshot(sid, "req-g5", snapshot, clock.iso(clock.now()))

    class Renderer:
        async def render(self, *_args, **_kwargs):
            pytest.fail("缺少语义复核时不应补渲染")

    assert _preview(ws, args)["verification"]["verified"] is False
    with pytest.raises(ApplyRejected) as refused:
        _preview(ws, args, Renderer())
    assert refused.value.code == "REVIEW_NOT_VERIFIED"
    with pytest.raises(ApplyRejected) as refused:
        ws.apply_revision(**args)
    assert refused.value.code == "REVIEW_NOT_VERIFIED"
    assert store.get_revision(pid, rev)["trial_receipt"] == receipt
    assert store.get_proposal(pid)["status"] == "WAITING_CONFIRMATION"
    assert store.get_receipt(args["idempotency_key"]) is None
    assert ws.read_current(args["report_id"], args["user"])["version"] == 1


def test_revalidation_keeps_original_review_and_payload(settled_draft):
    store, ws, args, _ = settled_draft
    pid, rev = args["proposal_id"], args["revision"]
    original = store.get_revision(pid, rev)
    receipt = original["trial_receipt"]
    receipt["render"] = {"status": "SKIPPED"}
    store.update_revision_meta(pid, rev, trial_receipt=receipt,
                               preview_payload=original["preview_payload"])

    class Renderer:
        async def render(self, render_input, *, expected_input_hash):
            assert render_input["payload"] == original["preview_payload"]
            return {"status": "ok", "renderInputHash": expected_input_hash}

    with pytest.raises(ApplyRejected) as refused:
        ws.apply_revision(**args)
    assert refused.value.code == "RENDER_NOT_VERIFIED"
    assert _preview(ws, args, Renderer())["verification"]["verified"] is True
    revalidated = store.get_revision(pid, rev)
    assert revalidated["trial_receipt"]["reviewProof"] == receipt["reviewProof"]
    assert revalidated["preview_payload"] == original["preview_payload"]
    assert revalidated["supply_id"] == original["supply_id"]
    assert ws.apply_revision(**args)["appliedVersion"] == 2
