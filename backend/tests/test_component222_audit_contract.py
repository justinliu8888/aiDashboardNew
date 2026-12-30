"""20261227 G4/G6：独立原文基准 oracle、快照 check、74→75 对照、归档演练。

Y = tests/test_component222_audit_contract.py。oracle 期望只来自本轮库中的
原文（与被测候选无关）；counterfactual 走真实来源解析→计划求值→物化→Chrome。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from app.services.trial_service import canonical_sha256
from app.storage.sqlite_store import Store
import scripts.replay_component_generation as replay
from scripts.replay_component_generation import (
    _oracle_expected_rows, _oracle_supply_mismatches,
)
from tests.test_layout_clarification_replay import (  # noqa: F401
    _real_png, _review_pass, _send, _split_rows_component,
)
from tests.test_display_review import (  # noqa: F401
    RING_REQS, RING_ROWS, RING_TEXT, _candidate_output, _ring_candidate,
    make_g4_env, make_settings,
)

BASE_TOTAL = 95
NEW_TOTAL = 96


def test_workbench_cli_reads_three_previews_without_changing_draft(tmp_path, monkeypatch):
    from contextlib import closing

    from tests.component222_stream_evidence import FRONTEND, run_end_to_end, service
    from tests.test_display_generation_repair import _RepairSubstClient

    root = (Path(os.environ.get("DISPLAY_TEST_EVIDENCE") or tmp_path / "browser") / "workbench-audit").resolve()
    monkeypatch.setenv("DISPLAY_TEST_EVIDENCE", str(root))
    run_end_to_end(tmp_path, monkeypatch, _RepairSubstClient)
    original = root / "replay"
    work = root / "cli-workbench"
    work.mkdir()
    live = tmp_path / "cli-workbench-live"
    live.mkdir()
    snapshot = original / "snapshot.db"
    (live / "isolated.db").write_bytes(snapshot.read_bytes())
    prepare = json.loads((original / "prepare.json").read_text())
    report, target, version = (prepare[k] for k in ("reportId", "targetId", "baseVersion"))
    uri = (live / "isolated.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        identity, text, comp, payload, _, _ = replay._replay_subject(db, original)
        proposal, revision = identity["proposalId"], identity["proposalRevision"]
        receipt, = db.execute("SELECT trial_receipt_json FROM proposal_revisions WHERE proposal_id=? AND revision=?",
                              (proposal, revision)).fetchone()
        receipt = json.loads(receipt)

    def draft_state():
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return (db.execute("SELECT current_version FROM reports WHERE report_id=?", (report,)).fetchone(),
                    db.execute("SELECT * FROM proposal_revisions WHERE proposal_id=?", (proposal,)).fetchall())

    args = (work, report, target, version, proposal, revision, payload, receipt)
    before = draft_state()
    model = _RepairSubstClient()
    with service(live, model, monkeypatch) as base:
        refreshed = replay._run_workbench_previews(base, work, FRONTEND, *args[1:], comp,
                                                   replay._source_oracle(text, frozen=True),
                                                   replay._display_lineage(comp))
    assert refreshed == json.loads((original / "preview-result.json").read_text())
    assert draft_state() == before and not model.received_turns

    evidence = work / "workbench-previews.json"
    pristine = evidence.read_text()
    previews = json.loads(pristine)
    try:
        evidence.write_text(json.dumps(previews[:2]))
        with pytest.raises(ValueError, match="三次预览"):
            replay._workbench_preview_evidence(*args)
        previews[1]["trialReceipt"]["proof"] = {}
        evidence.write_text(json.dumps(previews))
        with pytest.raises(ValueError, match="reopened:.*固化载荷/凭据不符"):
            replay._workbench_preview_evidence(*args)
    finally:
        evidence.write_text(pristine)


def _expected():
    return {"rows": [{"label": r["label"], "value": r["amount"]} for r in RING_ROWS],
            "total": BASE_TOTAL}


def test_counterfactual_requires_both_rings_to_follow_source():
    rows = [[r['label'], r['amount']] for r in RING_ROWS]
    changed = [[rows[0][0], 75], *rows[1:]]
    assert not replay._both_rings_match([rows, rows], changed)
    assert not replay._both_rings_match([changed, rows], changed)
    assert not replay._both_rings_match([changed], changed)
    assert replay._both_rings_match([changed[:-1], changed[:-1]], changed)
    assert not replay._both_rings_match([changed, changed[:-1]], changed)


def test_counterfactual_blocks_unowned_revision(tmp_path, capsys):
    snapshot = tmp_path / "snapshot.db"
    with sqlite3.connect(snapshot) as db:
        db.execute("CREATE TABLE proposal_revisions (revision, component_after, preview_payload_json, supply_id)")
        db.execute("INSERT INTO proposal_revisions VALUES (1, '{}', NULL, 'historical')")
    before = snapshot.read_bytes()
    assert replay.main(["counterfactual", "--offline", "--work", str(tmp_path),
                        "--snapshot", str(snapshot), "--out", str(tmp_path / "out")]) == 2
    assert "[身份]" in capsys.readouterr().out
    assert snapshot.read_bytes() == before


# ===========================================================================
# G4a：一致错误数据必须被独立原文基准拒绝
# ===========================================================================

def test_consistent_wrong_chart_fails_oracle():
    """图/提示/表格彼此一致但全错（整组换成错误行业数据）→ 逐项检出。"""
    wrong = [{"name": "冷机", "value": 12.2}, {"name": "水泵", "value": 39.3},
             {"name": "风机", "value": 15.0}, {"name": "照明", "value": 33.4},
             {"name": "其他", "value": 0.1}]
    mism = _oracle_supply_mismatches(_expected(), {
        "s_rows": {"rows": wrong, "simulated": True}})
    # 分类集合完全不匹配 → 以更具体定性早退（单条问题已足够拒绝）
    assert len(mism) >= 1 and any("分类名称" in p for p in mism), mism
    # 同分类但数值全错（35 场景形态）→ 逐行检出
    wrong35 = [{"name": r["label"], "value": v} for r, v in
               zip(RING_ROWS, (20, 8, 4, 2, 1))]
    mism2 = _oracle_supply_mismatches(_expected(), {"s_rows": {"rows": wrong35}})
    assert len(mism2) == 6 and any("合计不符" in p and "35" in p for p in mism2), mism2
    # 正确供数 → 零问题（对照）
    good = [{"name": r["label"], "value": r["amount"]} for r in RING_ROWS]
    assert _oracle_supply_mismatches(_expected(), {"s_rows": {"rows": good}}) == []


def test_each_business_mismatch_is_detected():
    """单独破坏：行缺失、值错、零行保留被破坏、额外模拟分类、行数截断。"""
    good = [{"name": r["label"], "value": r["amount"]} for r in RING_ROWS]
    # 1) 行缺失（丢掉禁止 0 行）
    miss = [r for r in good if r["name"] != "禁止"]
    m = _oracle_supply_mismatches(_expected(), {"s_rows": {"rows": miss}})
    assert any("缺失" in p and "禁止" in p for p in m), m
    # 2) 单行值错（故障 13→14）
    v14 = [dict(r) for r in good]
    v14[1]["value"] = 14
    m = _oracle_supply_mismatches(_expected(), {"s_rows": {"rows": v14}})
    assert any("故障" in p and "14" in p for p in m), m
    # 3) 零值行被改非零（禁止 0→2，合计 97）
    nz = [dict(r) for r in good]
    nz[4]["value"] = 2
    m = _oracle_supply_mismatches(_expected(), {"s_rows": {"rows": nz}})
    assert any("禁止" in p and "2" in p for p in m), m
    # 4) 额外模拟分类混入
    extra = good + [{"name": "温度", "value": 7}]
    m = _oracle_supply_mismatches(_expected(), {"s_rows": {"rows": extra}})
    assert any("模拟混入" in p and "温度" in p for p in m), m
    # 5) 截断（只留 3 行）
    cut = good[:3]
    m = _oracle_supply_mismatches(_expected(), {"s_rows": {"rows": cut}})
    assert any("缺失" in p for p in m) and any("合计" in p for p in m), m


def test_replay_tracks_actual_source(tmp_path):
    """Lineage and verified-source checks without manufacturing a generation receipt."""
    from app.services.display_data_plan import evaluate_display_data_plan, plan_data_identity
    from tests.test_component222_browser_probe import SOURCE, candidate

    text = replay._read_source(str(SOURCE), "trace-5ac6e51fd864458e")["text"]
    expected = replay._source_oracle(text, frozen=True)
    component, sources = candidate(expected["rows"], renamed=True, decoy=True)
    lineage = replay._display_lineage(component)
    assert [d["id"] for d in lineage["plan"]["datasets"]] == ["noise", "facts"]
    assert tuple(lineage[k] for k in ("dataset", "label", "amount", "color")) == ("facts", "status", "units", "tint")
    values, issues, _ = evaluate_display_data_plan(lineage["plan"], sources)
    assert not issues and set(values) == {"detail", "ring", "total"} and values["total"] == 95
    supply = dict(window=None, signatures=[dict(source="displayPlan", dataIdentity=plan_data_identity(
        lineage["plan"], sources, window=None, binding_signature=[]))], results={
        key: {"source": "displayPlan", ("rows" if isinstance(value, list) else "value"): value}
        for key, value in values.items()})
    identity = {"proposalId": "test-proposal", "proposalRevision": 1, "supplyId": "test-supply"}
    evidence = [dict(dataset="facts", stable_key="正常", field="units", value=74)]
    read = lambda: replay._verified_source_inputs(tmp_path, identity, evidence, lineage, supply)
    with pytest.raises(ValueError, match="不能从派生供数还原"):
        read()
    path = tmp_path / "verified-sources.json"
    path.write_text(json.dumps(dict(identity=identity, sources=sources)))
    assert read() == sources
    path.write_text(json.dumps(dict(identity={**identity, "supplyId": "other"}, sources=sources)))
    with pytest.raises(ValueError, match="供数凭据不符"):
        read()
    sources["noise"].append({"name": "额外", "count": 8})
    path.write_text(json.dumps(dict(identity=identity, sources=sources)))
    with pytest.raises(ValueError, match="计划输入摘要不符"):
        read()


# ===========================================================================
# G6 演练：WAL 未合并、run 失败、重复锁、摘要错误
# ===========================================================================

def test_archive_survives_failure_and_wal(tmp_path):
    import scripts.replay_component_generation as replay
    from app.storage.sqlite_store import Store
    from app.services import clock
    work = tmp_path / "arch"
    work.mkdir()
    # 1) 无 isolated.db → BLOCKED
    assert replay.main(["archive", "--work", str(work),
                        "--out", str(tmp_path / "s1.db")]) == 2
    # 2) WAL 未合并：主库+未 checkpoint 的 WAL → backup API 仍产出一致快照
    store = Store(work / "isolated.db")
    store.create_report("rpt-arch", "归档演练", "tester",
                        {"title": "t", "grid": {"columns": 1, "rows": 1},
                         "sections": []}, clock.iso(clock.now()))
    store.close()
    snap = tmp_path / "s2.db"
    assert replay.main(["archive", "--work", str(work), "--out", str(snap)]) == 0
    conn = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
    n, = conn.execute("SELECT count(*) FROM reports WHERE report_id='rpt-arch'").fetchone()
    conn.close()
    assert n == 1, "WAL 数据未进入快照"
    # 3) 拒绝覆盖已有快照
    assert replay.main(["archive", "--work", str(work), "--out", str(snap)]) == 2


def test_real_preflight_blocks_bad_settings_and_resend(tmp_path, monkeypatch):
    """锁已存在 → 不再发送（重发防护）；错误模型参数由 Settings 校验拒绝。"""
    import scripts.replay_component_generation as replay
    work = tmp_path / "lockcase"
    work.mkdir()
    (work / "real-run.lock").write_text("{}")
    (work / "prepare.json").write_text(json.dumps({"reportId": replay.REPORT_ID}))
    (work / "isolated.db").write_bytes(b"\x00" * 64)
    rc = replay.main(["run", "--work", str(work), "--one-request"])
    assert rc == 2
    from app.config import InvalidConfigError, get_settings
    monkeypatch.setenv("REPORT_DESIGN_REASONING_EFFORT", "ultra")
    monkeypatch.setattr(get_settings, "__wrapped__", None, raising=False)
    with pytest.raises(InvalidConfigError):
        get_settings.cache_clear()
        get_settings()
    get_settings.cache_clear()
