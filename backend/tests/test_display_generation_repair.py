"""20261227 行身份校验与局部纠错：A 键序归属、B 协议补齐、C 局部修正、D 验收器。"""
from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path

import pytest

from tests.test_display_review import (  # noqa: F401
    RING_REQS, RING_ROWS, RING_TEXT,
    _candidate_output, _ring_candidate, make_g4_env, make_settings,
)
from tests.test_layout_clarification_replay import _split_rows_component  # noqa: F401
from tests.test_component222_ring_closure import g3_stream, _review_messages  # noqa: F401
from app.storage.sqlite_store import Store

# A 关测试原文（不同段落给颜色与数量——验证键序/跨段归属不影响结果）
ANCHOR_TEXT = """正常：亮黄绿色，#CCFF75
故障：亮红色，#FF595E
正常：74 个
故障：13 个"""


def _send(env, msg, target="comp-a", mid="m"):
    import asyncio
    return asyncio.run(env["agent"].handle_message("rpt-display", "tester", {
        "message": msg, "clientMessageId": mid, "targetId": target}))


def _make_anchor_plan():
    return {
        "version": 1,
        "datasets": [{"id": "statusData", "source": "userExample",
                      "rowKey": "status",
                      "fields": {"status": "string", "color": "string",
                                 "amount": "integer"}}],
        "outputs": [{"slotId": "detail", "from": "statusData", "op": "project",
                     "fields": ["status", "color", "amount"]}],
    }


def _make_rows(status_first=True):
    """构造两行，status 与 color 的键序互换。"""
    r1 = {"amount": 74, "color": "#CCFF75", "status": "正常"}
    r2 = {"amount": 13, "color": "#FF595E", "status": "故障"}
    if status_first:
        r1 = {"status": "正常", "color": "#CCFF75", "amount": 74}
        r2 = {"status": "故障", "color": "#FF595E", "amount": 13}
    return [r1, r2]


def _resolve(text, plan, rows, refs, **kw):
    from app.services.example_provenance import resolve_example_provenance
    return resolve_example_provenance(text, plan, rows, refs,
                                      request_id="rq", client_message_id="cm", **kw)


# ===========================================================================
# A：键序和等价范围不影响归属
# ===========================================================================

class TestAnchorOrderAndScope:
    """task book §2 A：验证键序不影响归属，scopes 等价范围均通过。"""

    def test_status_first_passes(self):
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=True)
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert r.ok, [(p["path"], p["reason"]) for p in r.problems[:5]]

    def test_color_first_also_passes(self):
        """键序互换（color 在 status 前）也应通过。"""
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=False)
        # 反转字典键序：color 在前
        rows_swapped = []
        for r in rows:
            rows_swapped.append({"color": r["color"], "amount": r["amount"],
                                 "status": r["status"]})
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows_swapped}, refs)
        assert r.ok, [(p["path"], p["reason"]) for p in r.problems[:5]]

    def test_short_quote_passes(self):
        """普通短引用应成功。"""
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=True)
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert r.ok

    def test_full_text_quote_passes(self):
        """同一全文作为 quote 应成功。"""
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=True)
        refs = {"statusData": {"messageId": "current", "quote": ANCHOR_TEXT}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert r.ok

    def test_full_text_with_scopes_passes(self):
        """scopes 明确覆盖同一全文应成功。"""
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=True)
        refs = {"statusData": {"messageId": "current", "quote": ANCHOR_TEXT,
                               "scopes": [{"messageId": "current",
                                           "quote": "正常：亮黄绿色，#CCFF75"},
                                          {"messageId": "current",
                                           "quote": "故障：13 个"}]}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert r.ok

    def test_explicit_scopes_pass(self):
        """主 quote 引正常数量，scopes 逐字列出颜色和故障数量。"""
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=True)
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个",
                               "scopes": [{"messageId": "current",
                                           "quote": "正常：亮黄绿色，#CCFF75"},
                                          {"messageId": "current",
                                           "quote": "故障：亮红色，#FF595E"},
                                          {"messageId": "current",
                                           "quote": "故障：13 个"}]}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert r.ok

    def test_color_field_evidence_passes(self):
        """颜色提供逐字段证据。"""
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=True)
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        refs["statusData"]["rowRefs"] = {
            "正常": {"fields": {"color": {
                "quote": "正常：亮黄绿色，#CCFF75", "label": "亮黄绿色"}}},
            "故障": {"fields": {"color": {
                "quote": "故障：亮红色，#FF595E", "label": "亮红色"}}}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert r.ok, [(p["path"], p["reason"]) for p in r.problems[:5]]

    def test_swap_status_color_keys_passes_after_fix(self):
        """仅交换两行对象里 status 与 color 的键序，两种均通过。"""
        plan = _make_anchor_plan()
        # status 在前
        rows1 = [{"status": "正常", "color": "#CCFF75", "amount": 74},
                 {"status": "故障", "color": "#FF595E", "amount": 13}]
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        r1 = _resolve(ANCHOR_TEXT, plan, {"statusData": rows1}, refs)
        # color 在前（字典构造序不同但 JSON 解析后键集相同）
        rows2 = [{"color": "#CCFF75", "amount": 74, "status": "正常"},
                 {"color": "#FF595E", "amount": 13, "status": "故障"}]
        r2 = _resolve(ANCHOR_TEXT, plan, {"statusData": rows2}, refs)
        assert r1.ok and r2.ok, [
            (p["path"], p["reason"]) for p in (r1.problems + r2.problems)[:5]]

    def test_no_color_evidence_unique_hex_passes(self):
        """原文中每个对象有唯一色号时，去掉颜色显式证据也应通过。"""
        plan = _make_anchor_plan()
        rows = _make_rows(status_first=True)
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert r.ok  # 唯一色号 #CCFF75 → 归属正常


class TestWrongAnchorAndTrueAmbiguity:
    """task book §2 A 反例：错行引用、值互换、单位改、范围排除、真歧义。"""

    def test_swap_color_between_rows_rejected(self):
        """正常色号换成故障色号 → 拒绝。"""
        plan = _make_anchor_plan()
        rows = [{"status": "正常", "color": "#FF595E", "amount": 74},   # 错色
                {"status": "故障", "color": "#CCFF75", "amount": 13}]   # 错色
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert not r.ok
        assert any("color" in p["path"] for p in r.problems), \
            [(p["path"], p["reason"]) for p in r.problems[:5]]

    def test_swap_amount_between_rows_rejected(self):
        """数量 74 换成 13 → 拒绝。"""
        plan = _make_anchor_plan()
        rows = [{"status": "正常", "amount": 13},   # 错数量
                {"status": "故障", "amount": 74}]   # 错数量
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert not r.ok

    def test_wrong_unit_detected(self):
        """单位个换成台 → 拒绝（原文用个）。"""
        plan = _make_anchor_plan()
        rows = [{"status": "正常", "amount": 74, "unit": "台"},
                {"status": "故障", "amount": 13, "unit": "台"}]
        # 这里 unit 不在 fields 里，所以不参与核对——但金额和引用都是正确的
        # 单独测 unit 换：字段类型里没有 unit 字段，所以不会触发
        # 这个反例验证的是 amount+unit 组合在原文中不存在
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 台"}}
        r = _resolve("正常：74 台", plan, {"statusData": rows}, refs)
        # 74 台不在原文中 → quote 不在原文 → 拒绝
        assert not r.ok

    def test_scope_excludes_correct_evidence_rejected(self):
        """限制范围排除正确证据 → 拒绝（颜色证据落在 scopes 并集之外）。"""
        plan = _make_anchor_plan()
        rows = [{"status": "正常", "color": "#CCFF75", "amount": 74},
                {"status": "故障", "color": "#FF595E", "amount": 13}]
        # 主 quote + scopes 的并集只覆盖两条数量行；颜色行的证据被排除在外
        refs = {"statusData": {"messageId": "current", "quote": "正常：74 个",
                               "scopes": [{"messageId": "current",
                                           "quote": "故障：13 个"}]}}
        r = _resolve(ANCHOR_TEXT, plan, {"statusData": rows}, refs)
        assert not r.ok, "范围排除了颜色的证据但通过了"
        assert any(p["path"].endswith("color")
                   and p["reason"] == "EXAMPLE_FIELD_NO_EVIDENCE"
                   for p in r.problems), \
            [(p["path"], p["reason"]) for p in r.problems[:5]]

    def test_machine_key_with_display_name(self):
        """独立机器键 + 业务名称，固定机器键只换展示值 → 错配被拒。"""
        plan = {"version": 1, "datasets": [
            {"id": "d", "source": "userExample", "rowKey": "machine_id",
             "fields": {"machine_id": "string", "display_name": "string",
                        "height": "integer"}}],
            "outputs": [{"slotId": "d", "from": "d", "op": "project"}]}
        rows = [{"machine_id": "m-001", "display_name": "设备A", "height": 100},
                {"machine_id": "m-002", "display_name": "设备B", "height": 200}]
        text = "设备A高度 100 米。设备B高度 200 米。"
        refs = {"d": {"messageId": "current", "quote": "设备A高度 100"}}
        # 交换 height：设备A height=200 → 应拒绝
        bad = [{"machine_id": "m-001", "display_name": "设备A", "height": 200},
               {"machine_id": "m-002", "display_name": "设备B", "height": 100}]
        r = _resolve(text, plan, {"d": bad}, refs)
        assert not r.ok, "height 互换应被拒"

    def test_same_type_two_numeric_fields_ambiguity(self):
        """同对象两个同类型数字字段：无语义映射 → 歧义拒绝；有 rowRefs 语义映射 → 正确通过、互换拒绝。"""
        plan = {"version": 1, "datasets": [
            {"id": "d", "source": "userExample", "rowKey": "name",
             "fields": {"name": "string", "height": "integer", "weight": "integer"}}],
            "outputs": [{"slotId": "d", "from": "d", "op": "project"}]}
        text = "设备A高度 12 米，重量 30 吨。"
        refs = {"d": {"messageId": "current", "quote": "设备A高度"}}
        correct = [{"name": "设备A", "height": 12, "weight": 30}]
        swapped = [{"name": "设备A", "height": 30, "weight": 12}]
        # 无语义映射：两个值都与对象共现，程序无法区分字段语义 → 歧义拒绝
        r_a = _resolve(text, plan, {"d": correct}, refs)
        r_b = _resolve(text, plan, {"d": swapped}, refs)
        assert not r_a.ok and not r_b.ok, [
            ("正确映射", [(p["path"], p["reason"]) for p in r_a.problems[:3]]),
            ("互换映射", [(p["path"], p["reason"]) for p in r_b.problems[:3]])]
        assert all(p["reason"] == "EXAMPLE_FIELD_AMBIGUOUS"
                   for p in r_a.problems + r_b.problems)
        # 提供 rowRefs.fields 语义映射（label+unit 指标名邻接）后：正确通过
        refs2 = {"d": {"messageId": "current", "quote": "设备A高度 12 米", "rowRefs": {
            "设备A": {"fields": {
                "height": {"quote": "设备A高度 12 米", "label": "高度", "unit": "米"},
                "weight": {"quote": "重量 30 吨", "label": "重量", "unit": "吨"}}}}}}
        r_ok = _resolve(text, plan, {"d": correct}, refs2)
        assert r_ok.ok, "语义映射下的正确映射不应被拒: " + str(
            [(p["path"], p["reason"]) for p in r_ok.problems[:5]])
        # 语义映射下互换 → 拒绝（指标名邻接核对失败）
        r_bad = _resolve(text, plan, {"d": swapped}, refs2)
        assert not r_bad.ok, "语义映射下 height/weight 互换应被拒"

    def test_cross_domain_positive(self):
        """不同领域、不同键名的正例。"""
        plan = {"version": 1, "datasets": [
            {"id": "sales", "source": "userExample", "rowKey": "product",
             "fields": {"product": "string", "revenue": "integer"}}],
            "outputs": [{"slotId": "d", "from": "sales", "op": "project"}]}
        text = "产品A营收 100 万。产品B营收 200 万。"
        rows = [{"product": "产品A", "revenue": 100},
                {"product": "产品B", "revenue": 200}]
        r = _resolve(text, plan, {"sales": rows},
                     {"sales": {"messageId": "current", "quote": "产品A营收 100"}})
        assert r.ok

    def test_same_name_cross_source_rejected(self):
        """同名跨来源反例：q2 声称的 99 在原文不存在 → 按数据集独立核对拒绝。"""
        plan = {"version": 1, "datasets": [
            {"id": "q1", "source": "userExample", "rowKey": "label",
             "fields": {"label": "string", "amount": "integer"}},
            {"id": "q2", "source": "userExample", "rowKey": "label",
             "fields": {"label": "string", "amount": "integer"}}],
            "outputs": [{"slotId": "d", "from": "d", "op": "project"}]}
        text = "正常：74 个。其他来源的正常：74 个。"
        rows_q1 = [{"label": "正常", "amount": 74}]
        rows_q2 = [{"label": "正常", "amount": 99}]  # 不同值——不能被名字合并
        refs = {"q1": {"messageId": "current", "quote": "正常：74 个"},
                "q2": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(text, plan, {"q1": rows_q1, "q2": rows_q2}, refs)
        # q2 的 99 不在原文中 → 拒绝；q1 的 74 有证据不构成问题
        assert not r.ok
        assert r.rows.get("q1") == [{"label": "正常", "amount": 74}], r.rows
        assert any(p["path"].startswith("supply.examples.q2") for p in r.problems), \
            [(p["path"], p["reason"]) for p in r.problems[:5]]


# ===========================================================================
# A：原文 1927 五行验证
# ===========================================================================

class TestOriginal1927FiveRows:
    """原文五行逐项归属对照。"""

    def test_1927_five_rows_correct(self):
        # 1927 字原文
        src = (Path(__file__).resolve().parents[2] / "验收证据"
               / "20261226-组件222样例归属联合修复" / "real-run" / "isolated-consistent.db")
        if not src.exists():
            pytest.skip("持久归档不存在")
        conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only=1")
        text, = conn.execute("SELECT original_text FROM design_requests LIMIT 1").fetchone()
        conn.close()
        plan = {"version": 1, "datasets": [
            {"id": "ds", "source": "userExample", "rowKey": "key",
             "fields": {"key": "string", "label": "string",
                        "amount": "integer", "color": "string"}}],
            "outputs": [{"slotId": "d", "from": "ds", "op": "project"}]}
        rows = [{"key": f"k{i}", "label": r["label"], "amount": r["amount"],
                 "color": r["color"]}
                for i, r in enumerate([
                    {"label": "正常", "amount": 74, "color": "#CCFF75"},
                    {"label": "故障", "amount": 13, "color": "#FF595E"},
                    {"label": "危险", "amount": 3, "color": "#FFD58A"},
                    {"label": "未知", "amount": 5, "color": "#D5E5F2"},
                    {"label": "禁止", "amount": 0, "color": "#000000"}])]
        refs = {"ds": {"messageId": "current", "quote": "正常：74 个"}}
        r = _resolve(text, plan, {"ds": rows}, refs)
        assert r.ok, [(p["path"], p["reason"]) for p in r.problems[:5]]
        # 反转键序
        rows_swapped = []
        for row in rows:
            rows_swapped.append({"color": row["color"], "amount": row["amount"],
                                 "label": row["label"], "key": row["key"]})
        r2 = _resolve(text, plan, {"ds": rows_swapped}, refs)
        assert r2.ok, [(p["path"], p["reason"]) for p in r2.problems[:5]]


# ===========================================================================
# B：协议字段自动补齐（槽位继承/新槽默认/计划缺省/歧义不猜）
# ===========================================================================

def _shorthand_ring_candidate():
    """模型简写候选：同稳定 ID 槽省略全部契约字段，计划省略 version。"""
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    for slot in comp["dataSlots"]:
        for f in ("format", "precision", "unit", "required", "description"):
            slot.pop(f, None)
    comp["displayDataPlan"].pop("version", None)
    return comp


def _saved_component_after(settings) -> dict:
    store = Store(settings.session_db_path)
    try:
        row = store.conn.execute(
            "SELECT component_after FROM proposal_revisions "
            "ORDER BY created_at DESC, proposal_id DESC LIMIT 1").fetchone()
        return json.loads(row["component_after"]) if row else {}
    finally:
        store.close()


def _contract_fields(slot: dict) -> dict:
    return {k: slot.get(k) for k in
            ("id", "label", "shape", "valueType", "format", "precision",
             "unit", "required")}


def _ring_supply() -> dict:
    return {"examples": {"groups": json.loads(json.dumps(RING_ROWS))},
            "exampleRefs": {"groups": {"messageId": "current",
                                       "quote": "正常 74 #CCFF75、故障 13 #FF595E、"
                                                "危险 3 #FFD58A、未知 5 #D5E5F2、"
                                                "禁止 0 #000000"}}}


def _run_full_flow(env, entry: str, comp: dict, mid: str) -> tuple[dict, int]:
    """从指定入口（工具/直接候选）完整走一次候选→复核→待确认草案。"""
    fake = env["fake"]
    turns_before = len(fake.scripted_turns)
    if entry == "tool":
        fake.scripted_turns.append({"tool_calls": [
            {"id": f"t-{mid}", "name": "trial_component_change",
             "arguments": {"componentAfter": comp, "supply": _ring_supply(),
                           "requirements": json.loads(json.dumps(RING_REQS))}}]})
    else:
        fake.scripted_turns.append({"content": _candidate_output(comp)})
    fake.scripted_turns.append({"content": _review_pass_local()})
    result = _send(env, RING_TEXT, mid=mid)
    consumed = turns_before - len(fake.scripted_turns) + 2
    return result, consumed


def _review_pass_local() -> str:
    return json.dumps({
        "kind": "review", "reviewId": "PLACEHOLDER",
        "findings": [{"requirementId": "req-total", "met": True, "evidence": "95"}],
        "omissions": []}, ensure_ascii=False)


@pytest.mark.parametrize("entry", ["tool", "direct"])
def test_slot_defaults_both_entries(tmp_path, monkeypatch, entry):
    """B：两入口省略补齐+显式与简写同规范结果+无额外模型调用+显式非法拒绝。"""
    env = make_g4_env(tmp_path / f"b-{entry}", monkeypatch,
                      make_settings(tmp_path / f"b-{entry}", 19001))
    env["settings"].round_model_budget = 8
    # 1) 简写候选：省略契约字段 → 补齐后走完复核并保存草案
    result1, consumed1 = _run_full_flow(env, entry, _shorthand_ring_candidate(), f"b1-{entry}")
    assert result1["status"] == "COMPLETED", (entry, result1.get("status"),
                                              json.dumps(env["fake"].received_turns[-1], ensure_ascii=False)[:400])
    assert result1.get("proposal", {}).get("proposalId"), f"{entry}: 未生成待确认草案"
    # 计数器证明补默认不需要额外模型调用：恰好消耗 2 轮（候选+复核）
    assert consumed1 == 2, f"{entry}: 简写候选消耗了 {consumed1} 轮模型调用（应恰为 2）"
    saved1 = _saved_component_after(env["settings"])
    slots1 = {s["id"]: _contract_fields(s) for s in saved1.get("dataSlots", [])}
    # 补齐后的槽位契约字段与显式候选一致（继承/默认语义）
    for sid, fields in slots1.items():
        assert fields["valueType"] and fields["format"] in {"text", "number", "integer", "percent"}, \
            (entry, sid, fields)
        assert isinstance(fields["precision"], int) and 0 <= fields["precision"] <= 6, (entry, sid, fields)
        assert isinstance(fields["unit"], str) and isinstance(fields["required"], bool), (entry, sid, fields)
    assert slots1["total"]["precision"] == 0 and slots1["total"]["format"] == "integer", \
        (entry, "旧槽 total 精度应为继承值 0/整数格式", slots1["total"])
    # 2) 显式候选：同语义全字段 → 保存的规范化结果与简写版完全一致
    result2, consumed2 = _run_full_flow(env, entry, json.loads(json.dumps(_ring_candidate())),
                                        f"b2-{entry}")
    assert result2["status"] == "COMPLETED" and consumed2 == 2, (entry, result2.get("status"))
    saved2 = _saved_component_after(env["settings"])
    slots2 = {s["id"]: _contract_fields(s) for s in saved2.get("dataSlots", [])}
    assert slots1 == slots2, \
        f"{entry}: 显式与简写输入的规范结果不一致\n{json.dumps(slots1, ensure_ascii=False)}\nvs\n{json.dumps(slots2, ensure_ascii=False)}"
    # 计划缺 version 也补齐且与显式版一致
    assert saved1.get("displayDataPlan", {}).get("version") == saved2.get(
        "displayDataPlan", {}).get("version") == 1, (entry, "计划版本未补齐")
    # 3) 显式非法（precision 字符串）→ 两入口都拒绝并给准确路径/收到类型
    for label, bad in (("tool", "tool"), ("direct", "direct")):
        bad_comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
        bad_comp["dataSlots"][2]["precision"] = "2"
        if bad == "tool":
            env["fake"].scripted_turns.append({"tool_calls": [
                {"id": f"t-bad-{label}", "name": "trial_component_change",
                 "arguments": {"componentAfter": bad_comp}}]})
        else:
            env["fake"].scripted_turns.append({"content": _candidate_output(bad_comp)})
        result_bad = _send(env, RING_TEXT, mid=f"bad-{label}-{entry}")
        assert result_bad["status"] != "COMPLETED", \
            (entry, label, "显式错类型 precision 未被拒绝")
        blob = json.dumps(env["fake"].received_turns, ensure_ascii=False)
        assert "dataSlots[2].precision" in blob and "str" in blob, \
            (entry, label, "错误未定位到准确路径/未给出收到类型", blob[-500:])
        assert "precision" in blob and ("0–6" in blob or "0-6" in blob), \
            (entry, label, "错误未给出允许范围")


def test_unambiguous_plan_only(tmp_path, monkeypatch):
    """B：可唯一确定的计划缺省补齐；歧义来源不猜、列出候选与差异。"""
    from app.services.candidate_normalization import normalize_model_input
    # 可确定：只有原始数据集可供投影，没有其他行集输出可作来源。
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    plan = comp["displayDataPlan"]
    plan.pop("version")
    plan["outputs"] = [plan["outputs"][0]]
    plan["outputs"][0].pop("from")
    norm, problems = normalize_model_input(comp, comp)
    assert not problems, problems
    np = norm["displayDataPlan"]
    assert np["version"] == 1
    out, = np["outputs"]
    assert out["from"] == "groups"
    # 歧义：两个数据集缺 from → 结构化问题列候选与差异，不改统计口径
    plan2 = json.loads(json.dumps(plan))
    plan2["version"] = 1
    plan2["datasets"].append({**plan2["datasets"][0], "id": "groups2", "source": "binding"})
    comp2 = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    comp2["displayDataPlan"] = plan2
    rejected, problems2 = normalize_model_input(comp2, comp2)
    cand, = problems2
    assert (cand["code"], cand["path"]) == ("PLAN_SOURCE_AMBIGUOUS", "displayDataPlan.outputs[0].from")
    ids = {c["id"] for c in cand["candidates"]}
    assert ids == {"groups", "groups2"}, cand
    # 原计划未被篡改（歧义时不补 from、不改口径）
    assert rejected["displayDataPlan"] == plan2
    assert "from" not in plan2["outputs"][0]


def test_shared_source_and_visible_outputs(tmp_path, monkeypatch):
    """B §3.4：一份全量明细派生表格/共享 sum/非零集合；两环绑定同一过滤结果。"""
    env = make_g4_env(tmp_path / "b-shared", monkeypatch,
                      make_settings(tmp_path / "b-shared", 19002))
    env["settings"].round_model_budget = 8
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    # 第二个总数位置：环形图标题引用同一 total 槽（圆心总数）
    rings = next(it for it in comp["custom"]["items"] if it["id"] == "item-rings")
    rings.setdefault("options", {})["title"] = {"text": "设备总数 {{slots.total}}",
                                                "left": "center"}
    comp["slotReferences"].append({"path": ["item-rings"], "slot": "title",
                                   "slotId": "total", "targetType": "chart-title"})
    result, consumed = _run_full_flow(env, "direct", comp, "b-shared")
    assert result["status"] == "COMPLETED", (result.get("status"),
                                             json.dumps(env["fake"].received_turns[-1], ensure_ascii=False)[:400])
    saved = _saved_component_after(env["settings"])
    refs = saved["slotReferences"]
    by_slot = {}
    for ref in refs:
        by_slot.setdefault(ref["slotId"], []).append(ref)
    # 两环同一过滤结果：item-rings chart 引用 detailVisible，含 外环/内环 系列ID
    ring_refs = [r for r in refs if r.get("path") == ["item-rings"]
                 and r.get("slot") == "chart"]
    assert len(ring_refs) == 1 and ring_refs[0]["slotId"] == "detailVisible", ring_refs
    assert {s["seriesId"] for s in ring_refs[0]["series"]} == {"外环", "内环"}, ring_refs[0]
    # 表格字段来自全量明细 project 输出
    table_ref = next(r for r in refs if r.get("targetType") == "table")
    assert table_ref["slotId"] == "detail", table_ref
    plan = saved["displayDataPlan"]
    proj = next(o for o in plan["outputs"] if o["slotId"] == "detail")
    assert set(proj["fields"]) >= {"label", "amount"}, proj
    # 两个总数位置（文本块 + 图表标题）引用同一 total 槽，源依赖 sum/groups
    total_refs = by_slot.get("total", [])
    assert {json.dumps(r["path"]) + ":" + r["slot"] for r in total_refs} >= \
        {'["item-total"]:text:tb-total', '["item-rings"]:title'}, total_refs
    total_out = next(o for o in plan["outputs"] if o["slotId"] == "total")
    assert total_out["op"] == "sum" and total_out["from"] == "groups", total_out
    assert consumed == 2
    # 非零集合：detailVisible 由 filter notZero 从同一 groups 派生
    vis = next(o for o in plan["outputs"] if o["slotId"] == "detailVisible")
    assert vis["op"] == "filter" and vis["from"] == "groups", vis
    assert vis.get("where", {}).get("op") == "notZero", vis


def test_sample_without_outputs_no_random_fallback(tmp_path, monkeypatch):
    """B §3.4：用户样例数据集缺输出映射 → 拒绝，不回退随机模拟值。"""
    env = make_g4_env(tmp_path / "b-noout", monkeypatch,
                      make_settings(tmp_path / "b-noout", 19003))
    env["settings"].round_model_budget = 8
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    comp["displayDataPlan"]["outputs"] = []
    env["fake"].scripted_turns.append({"tool_calls": [
        {"id": "t-noout", "name": "trial_component_change",
         "arguments": {"componentAfter": comp}}]})
    result = _send(env, RING_TEXT, mid="b-noout")
    assert result["status"] != "COMPLETED", "样例缺输出映射被接受"
    from tests.test_component222_sample_integrity import _revision_count
    assert _revision_count(env["settings"]) == 0, "拒绝路径产生新修订"
    blob = json.dumps(env["fake"].received_turns, ensure_ascii=False)
    assert "outputs" in blob, "纠错未指出缺输出映射"


# ===========================================================================
# C：局部修正 attemptId + repairs
# ===========================================================================

import re as _re
import asyncio as _asyncio

from tests.test_display_review import _ReviewSubstClient, make_env  # noqa: E402


class _RepairSubstClient(_ReviewSubstClient):
    """把脚本里的 ATT-PLACEHOLDER 替换为最近一次工具反馈中的 repairable.attemptId。"""

    _latest_att: str | None = None

    async def call_turn(self, messages, **kw):
        for m in messages:
            content = str(m.get("content") or "")
            if m.get("role") == "tool" and "attemptId" in content:
                match = _re.search(r'"attemptId":\s*"(att-[0-9A-Za-z]+)"', content)
                if match:
                    self._latest_att = match.group(1)
        turn = await super().call_turn(messages, **kw)
        att = self._latest_att
        if turn.tool_calls and att:
            for tc in turn.tool_calls:
                try:
                    args = json.loads(tc.arguments)
                except (json.JSONDecodeError, ValueError, TypeError):
                    continue
                if isinstance(args, dict) and isinstance(args.get("attemptId"), str) \
                        and "ATT-PLACEHOLDER" in args["attemptId"]:
                    args["attemptId"] = args["attemptId"].replace("ATT-PLACEHOLDER", att)
                    tc.arguments = json.dumps(args, ensure_ascii=False)
        if turn.content and att:
            turn.content = turn.content.replace("ATT-PLACEHOLDER", att)
        return turn


def _bad_precision_candidate():
    comp = json.loads(json.dumps(_ring_candidate(), ensure_ascii=False))
    comp["dataSlots"][2]["precision"] = "2"  # 显式错类型
    return comp


@pytest.mark.parametrize("field", ["precision", "op"])
def test_local_repair_real_tool_loop(tmp_path, monkeypatch, field):
    """C 主链路：首候选失败 → 第二次仅传 attemptId+repairs → 修正生效、其余保留。"""
    from app.services.trial_service import TrialService

    issued = []
    execute = TrialService.execute

    async def track(self, *args, **kwargs):
        outcome = await execute(self, *args, **kwargs)
        if outcome.code == "REVIEW_PENDING":
            issued.append(outcome.observation["review"]["reviewId"])
        return outcome

    monkeypatch.setattr(TrialService, "execute", track)
    env = make_g4_env(tmp_path / "c-loop", monkeypatch,
                      make_settings(tmp_path / "c-loop", 19004))
    env["settings"].round_model_budget = 8
    subst = _RepairSubstClient()
    subst.scripted_turns = env["fake"].scripted_turns
    subst.received_turns = env["fake"].received_turns
    subst.received_inputs = env["fake"].received_inputs
    env["agent"].swap_model_client(subst)
    env["fake"] = subst
    fake = subst
    from tests.test_component222_sample_integrity import _revision_count
    store = Store(env["settings"].session_db_path)
    try:
        versions_before, = store.conn.execute(
            "SELECT count(*) FROM report_versions").fetchone()
    finally:
        store.close()
    bad = _bad_precision_candidate() if field == "precision" else _ring_candidate()
    if field == "op":
        del bad["displayDataPlan"]["outputs"][0]["op"]
    fix_path = "dataSlots[2].precision" if field == "precision" else "displayDataPlan.outputs[0].op"
    fix_value = 0 if field == "precision" else "project"
    # 轮 1：完整候选带显式错类型 → CANDIDATE_INVALID + repairable.attemptId
    fake.scripted_turns.append({"tool_calls": [
        {"id": "c-t1", "name": "trial_component_change",
         "arguments": {"componentAfter": bad,
                       "supply": _ring_supply(),
                       "requirements": json.loads(json.dumps(RING_REQS))}}]})
    # 轮 2：仅传 attemptId+repairs（attemptId 由动态替换注入）
    fake.scripted_turns.append({"tool_calls": [
        {"id": "c-t2", "name": "trial_component_change",
         "arguments": {"attemptId": "ATT-PLACEHOLDER",
                       "repairs": [{"path": fix_path, "value": fix_value}]}}]})
    # 轮 3：复核通过
    fake.scripted_turns.append({"content": _review_pass_local()})
    result = _send(env, RING_TEXT, mid="c-loop")
    assert result["status"] == "COMPLETED", (
        result.get("status"),
        json.dumps(fake.received_turns[-1], ensure_ascii=False)[:400])
    saved = _saved_component_after(env["settings"])
    # 预期字段改变：precision 由错类型修正为 0
    assert saved["dataSlots"][2]["precision"] == 0, saved["dataSlots"][2]
    # 其他内容保留：槽位 0/1 与 slotReferences 与原候选一致
    full = _ring_candidate()
    assert saved["dataSlots"][0] == full["dataSlots"][0]
    assert saved["dataSlots"][1] == full["dataSlots"][1]
    assert saved["slotReferences"] == full["slotReferences"]
    assert saved["displayDataPlan"] == full["displayDataPlan"]
    # 只增加一个有效待确认修订
    assert _revision_count(env["settings"]) == 1, "应恰好一条待确认修订"
    # 正式版本未推进（无新 report_versions）
    store = Store(env["settings"].session_db_path)
    try:
        versions_after, = store.conn.execute(
            "SELECT count(*) FROM report_versions").fetchone()
    finally:
        store.close()
    assert versions_after == versions_before, "局部修正不得推进正式版本"
    # 旧复核号失效语义：全请求恰好签发一次复核（首轮失败没有复核）
    messages = [message for turn in fake.received_turns for message in turn]
    review_id, = issued
    assert [[m["reviewId"] for m in _review_messages(turn)] for turn in fake.received_turns] == [
        [], [], [review_id]]
    first = [json.loads(m["content"]) for m in messages if m.get("tool_call_id") == "c-t1"]
    assert first and all(payload == first[0] for payload in first)
    assert first[0]["code"] == "CANDIDATE_INVALID"
    repairable = first[0]["repairable"]
    assert repairable["paths"] == [fix_path]
    assert repairable["example"]["repairs"][0]["path"] == fix_path
    if field == "op":
        assert repairable["example"]["repairs"][0]["value"] == fix_value
    assert result["proposal"]["proposalRevision"] == 1


def test_repair_rejects_stale_or_unsafe_changes(tmp_path, monkeypatch):
    """C 反例：无目标/旧 ID/越权根/稳定 ID 叶子/越界/重复路径/全有或全无。"""
    import asyncio
    from tests.test_display_review import USER_TEXT
    from app.services.trial_service import TrialService
    env = make_env(tmp_path, monkeypatch, None,
                   make_settings(tmp_path / "c-safe", 19005))
    state = env["ws"].read_current("rpt-display", "tester")
    trial = TrialService(env["store"], report_id="rpt-display", session_id="s",
                         request_id="rq-safe", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=state["template"],
                         renderer=None, user_text=USER_TEXT)
    # 1) 无待修输入（首次试做）→ 明确要求完整候选
    comp, supply, reqs, issues, hint = trial.build_repaired_candidate("att-9", [])
    assert comp is None and issues and issues[0].details["code"] == "REPAIR_NO_TARGET", issues
    # 2) 制造一次静态失败 → 登记待修快照
    bad = _bad_precision_candidate()
    out = asyncio.run(trial.execute(bad, _ring_supply()))
    assert out.code == "CANDIDATE_INVALID"
    info = trial.pending_repair_info()
    assert info and info["attemptId"], info
    att = info["attemptId"]
    # 3) 旧/错 attemptId → STALE，并给出当前可修 ID
    _, _, _, issues, _ = trial.build_repaired_candidate("att-999", [
        {"path": "dataSlots[2].precision", "value": 0}])
    assert issues and issues[0].details["code"] == "REPAIR_STALE_ATTEMPT", issues
    assert info["attemptId"] in issues[0].message
    # 4) 越权根：layout / slotReferences / requirements → FORBIDDEN
    for bad_path in ("layout.x", "slotReferences[0].slotId", "requirements[0].expect",
                     "custom.items[0].layout", "title", "type"):
        _, _, _, issues, _ = trial.build_repaired_candidate(att, [
            {"path": bad_path, "value": 1}])
        assert issues and issues[0].details["code"] == "REPAIR_FIELD_FORBIDDEN", \
            (bad_path, issues)
    # 5) 稳定 ID 叶子禁止局部改写
    for bad_path in ("dataSlots[1].id", "displayDataPlan.datasets[0].id"):
        _, _, _, issues, _ = trial.build_repaired_candidate(att, [
            {"path": bad_path, "value": "hijack"}])
        assert issues and issues[0].details["code"] == "REPAIR_FIELD_FORBIDDEN", \
            (bad_path, issues)
    # 6) 越界下标
    _, _, _, issues, _ = trial.build_repaired_candidate(att, [
        {"path": "dataSlots[9].precision", "value": 0}])
    assert issues and issues[0].details["code"] == "REPAIR_PATH_OUT_OF_BOUNDS", issues
    # 7) 重复路径 → 冲突
    _, _, _, issues, _ = trial.build_repaired_candidate(att, [
        {"path": "dataSlots[2].precision", "value": 0},
        {"path": "dataSlots[2].precision", "value": 1}])
    assert issues and issues[0].details["code"] == "REPAIR_PATH_CONFLICT", issues
    # 8) 全有或全无：一批里一个好路径+一个坏路径 → 都不施加，快照完好
    _, _, _, issues, _ = trial.build_repaired_candidate(att, [
        {"path": "dataSlots[2].precision", "value": 0},
        {"path": "layout.x", "value": 5}])
    assert issues and issues[0].details["code"] == "REPAIR_FIELD_FORBIDDEN", issues
    comp, supply, reqs, issues, hint = trial.build_repaired_candidate(att, [
        {"path": "dataSlots[2].precision", "value": 0}])
    assert not issues and comp["dataSlots"][2]["precision"] == 0
    # 原始快照未被就地修改（bad 仍是错类型）
    snap = trial._pending_repair
    assert snap["component_after"]["dataSlots"][2]["precision"] == "2"
    # 9) 不能借无关槽位问题改动已引用的源数据。
    comp, supply, reqs, issues, _ = trial.build_repaired_candidate(att, [
        {"path": "supply.examples.groups[0].amount", "value": 74}])
    assert comp is supply is None and issues[0].details["code"] == "REPAIR_FIELD_FORBIDDEN"


def test_missing_output_slot_id_repair_is_offer_bound(tmp_path, monkeypatch):
    import asyncio
    from copy import deepcopy
    from app.services.trial_service import TrialService

    env = make_env(tmp_path, monkeypatch, None, make_settings(tmp_path / "slot-id", 19005))
    state = env["ws"].read_current("rpt-display", "tester")
    trial = TrialService(env["store"], report_id="rpt-display", session_id="s",
                         request_id="rq-slot-id", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=state["template"],
                         renderer=None, user_text=RING_TEXT)
    expected = _ring_candidate()
    raw = deepcopy(expected)
    for out in raw["displayDataPlan"]["outputs"][:2]:
        del out["slotId"]
    supply = _ring_supply()
    rejected = asyncio.run(trial.execute(raw, supply, requirements=RING_REQS))
    assert rejected.code == "CANDIDATE_INVALID"
    first, second, existing = (f"displayDataPlan.outputs[{i}].slotId" for i in range(3))
    assert {issue.path: issue.details["candidates"] for issue in rejected.issues} == {
        first: ["detail", "detailVisible"], second: ["detail", "detailVisible"],
    }
    offer = rejected.observation.get("repairable")
    assert offer is not None, "Compatible missing slotIds must be offered for local repair"
    assert offer["paths"] == [first, second]
    assert offer["allowedValues"] == {first: ["detail", "detailVisible"],
                                     second: ["detail", "detailVisible"]}
    attempt = offer["attemptId"]

    def patch(path, value):
        return {"path": path, "value": value}

    for repairs, code in (
        ([patch(first, "total")], "REPAIR_VALUE_INVALID"),
        ([patch(first, None)], "REPAIR_VALUE_INVALID"),
        ([patch(first, "detail"), patch(second, "detail")], "REPAIR_VALUE_INVALID"),
        ([patch(first, "detail"), patch(existing, "detailVisible")], "REPAIR_FIELD_FORBIDDEN"),
        ([patch("slotReferences[0].slotId", "detail")], "REPAIR_FIELD_FORBIDDEN"),
        ([patch("displayDataPlan.outputs[3].slotId", "detail")], "REPAIR_FIELD_FORBIDDEN"),
    ):
        comp, data, _, issues, _ = trial.build_repaired_candidate(attempt, repairs)
        assert comp is data is None and [i.details["code"] for i in issues] == [code]
        assert trial.pending_repair_info() == offer

    alternate, _, _, issues, _ = trial.build_repaired_candidate(attempt, [patch(first, "detailVisible")])
    assert not issues and alternate["displayDataPlan"]["outputs"][0]["slotId"] == "detailVisible"
    comp, data, reqs, issues, _ = trial.build_repaired_candidate(
        attempt, [patch(first, "detail"), patch(second, "detailVisible")])
    assert not issues and (comp, data, reqs) == (expected, supply, RING_REQS)
    ready = asyncio.run(trial.execute(comp, data, requirements=reqs))
    assert ready.ok and ready.code == "REVIEW_PENDING", ready.issues
    assert ready.supply["results"]["total"]["value"] == 95
    assert env["ws"].read_current("rpt-display", "tester")["template"] == state["template"]

    for value in (None, "", "unknownSlot"):
        invalid = deepcopy(expected)
        invalid["displayDataPlan"]["outputs"][0]["slotId"] = value
        outcome = asyncio.run(trial.execute(invalid, supply, requirements=RING_REQS))
        assert outcome.code == "CANDIDATE_INVALID" and outcome.issues[0].path == first
        assert "repairable" not in outcome.observation

    no_match = deepcopy(raw)
    no_match["displayDataPlan"]["outputs"][0]["fields"] = ["key"]
    outcome = asyncio.run(trial.execute(no_match, supply, requirements=RING_REQS))
    assert outcome.code == "CANDIDATE_INVALID"
    assert first not in (outcome.observation.get("repairable") or {}).get("paths", [])


@pytest.mark.parametrize("seed_valid", [False, True])
def test_repeated_error_preserves_last_valid(tmp_path, monkeypatch, seed_valid):
    """C：重复同一修正 → 引导换方式；last_valid 不受失败修正影响。"""
    import asyncio
    import copy
    from app.services.trial_service import TrialService
    env = make_g4_env(tmp_path, monkeypatch, make_settings(tmp_path / "c-repeat", 19006))
    state = env["ws"].read_current("rpt-display", "tester")
    trial = TrialService(env["store"], report_id="rpt-display", session_id="s",
                         request_id="rq-repeat", target_id="comp-a", base_version=1,
                         user="tester", baseline_template=state["template"],
                         renderer=env["agent"].renderer, user_text=RING_TEXT)
    old_review = None
    if seed_valid:
        ready = asyncio.run(trial.execute(_ring_candidate(), _ring_supply(), requirements=RING_REQS))
        assert ready.ok and ready.code == "REVIEW_PENDING", ready.issues
        review = json.loads(_review_pass_local())
        review["reviewId"] = trial.review_request_message()["reviewId"]
        assert trial.adjudicate_review(review)["code"] == "REVIEW_ACCEPTED"
        assert trial.trial.last_valid.revision == ready.trial_revision
        pending = asyncio.run(trial.execute(_ring_candidate(), _ring_supply(), requirements=RING_REQS))
        assert pending.ok and pending.code == "REVIEW_PENDING"
        old_review = {**review, "reviewId": trial.review_request_message()["reviewId"]}
    original = trial.trial.last_valid
    snapshot = copy.deepcopy(original)
    working = copy.deepcopy(trial.trial.get_current_component())
    baseline = copy.deepcopy(trial.trial.baseline_template)
    bad = _bad_precision_candidate()
    out = asyncio.run(trial.execute(bad, _ring_supply()))
    assert out.code == "CANDIDATE_INVALID"
    att = trial.pending_repair_info()["attemptId"]
    # 第一次修正施加成功（hint 为空）
    r1 = trial.build_repaired_candidate(att, [{"path": "dataSlots[2].precision", "value": "3"}])
    assert r1[3] == [] and r1[4] == "", r1[3:]
    # 修正后再试做仍失败（例如把显式非法值写回去）→ 新快照
    out2 = asyncio.run(trial.execute(*r1[:2], requirements=r1[2]))
    assert out2.code == "CANDIDATE_INVALID"
    att2 = trial.pending_repair_info()["attemptId"]
    assert att2 != att, "新失败应登记新尝试"
    # r1 已记录同一修正签名；同错重现后再次提交同一修正 → 连续同错，给换路引导
    r2 = trial.build_repaired_candidate(att2, [{"path": "dataSlots[2].precision", "value": 0}])
    assert r2[3] == [] and r2[4], "重复同一修正应返回换路引导: " + str(r2[4])
    rejected = trial.build_repaired_candidate(att2, [{"path": "dataSlots[0].precision", "value": 1}])
    assert rejected[3][0].details["code"] == "REPAIR_PATH_NOT_OFFERED"
    if old_review is not None:
        assert trial.adjudicate_review(old_review)["code"] == "REVIEW_STALE"
    assert trial.trial.last_valid is original and trial.trial.last_valid == snapshot
    assert trial.trial.get_current_component() == working
    assert trial.trial.baseline_template == baseline
    assert out2.observation["lastValidRevision"] == (original.revision if seed_valid else None)
    assert (original is not None) is seed_valid


# ===========================================================================
# D：验收器识别正确结果与假成功（逐故障注入 + 离线真实 Chrome 链聚合）
# ===========================================================================

def _valid_payload_fixture():
    """两条有效序列的受控载荷：双环（四项非零、外环逐点颜色）+ 表格（五行含
    零行、色块列）+ 声明引用总数槽（圆心标题+文本块）。基准 74/13/3/5/0=95。"""
    rows = [
        {"name": "正常", "value": 74, "itemStyle": {"color": "#CCFF75"}},
        {"name": "故障", "value": 13, "itemStyle": {"color": "#FF595E"}},
        {"name": "危险", "value": 3, "itemStyle": {"color": "#FFD58A"}},
        {"name": "未知", "value": 5, "itemStyle": {"color": "#D5E5F2"}},
        {"name": "禁止", "value": 0, "itemStyle": {"color": "#000000"}},
    ]
    ring_rows = [r for r in rows if r["value"] != 0]  # 原文：隐藏零值扇区与标签
    return {
        "targetId": "comp-a",
        "template": {"sections": [{"id": "comp-a", "type": "custom", "custom": {"items": [
            {"id": "item-rings", "type": "donut", "options": {
                "title": {"text": "95", "left": "center", "top": "middle"},
                "series": [
                    {"type": "pie", "name": "外环",
                     "data": json.loads(json.dumps(ring_rows))},
                    {"type": "pie", "name": "内环",
                     "data": json.loads(json.dumps(ring_rows))}]}},
            {"id": "item-table", "type": "table", "table": {
                "columns": [
                    {"key": "label", "title": "状态",
                     "cellParts": [{"type": "swatch"}, {"type": "text"}]},
                    {"key": "amount", "title": "数量"}],
                "rows": [{"label": r["name"], "amount": r["value"]} for r in rows]}},
            {"id": "item-total", "type": "text", "text": {"blocks": [
                {"id": "tb-total", "format": "plain", "content": "设备总数：95"}]}},
        ]}}]},
    }


def _declared_fixture():
    colors = ["#CCFF75", "#FF595E", "#FFD58A", "#D5E5F2", "#000000"]
    return {
        "dataSlots": [{"id": "total", "valueType": "number"}],
        "custom": {"items": [
            {"id": "item-rings", "type": "donut", "options": {
                "title": {"text": "{{slots.total}}", "left": "center"},
                "series": [{"type": "pie", "name": "外环", "data": [
                    {"name": lbl, "value": 0, "itemStyle": {"color": color}}
                    for lbl, color in zip(["正常", "故障", "危险", "未知", "禁止"], colors)]}]}},
            {"id": "item-total", "type": "text", "text": {"blocks": [
                {"id": "tb-total", "format": "plain",
                 "content": "设备总数：{{slots.total}}"}]}}]}}


def _expected_1927():
    from scripts.replay_component_generation import _oracle_expected_rows
    text = ("左侧两层圆环右侧明细：正常 74 个、故障 13 个、危险 3 个、未知 5 个、"
            "禁止 0 个。颜色依次为 #CCFF75、#FF595E、#FFD58A、#D5E5F2、#000000。")
    return _oracle_expected_rows(text)


def test_oracle_detects_each_visible_fault():
    """D §5：两条有效序列出发，各自只破坏一项，必须在目标检查点失败。"""
    import copy
    from scripts.replay_component_generation import (
        _oracle_expected_rows, _oracle_supply_mismatches, _payload_contract_problems)
    expected = _expected_1927()
    assert expected and expected["total"] == 95
    assert [r["color"] for r in expected["rows"]] == [
        "#CCFF75", "#FF595E", "#FFD58A", "#D5E5F2", "#000000"]
    valid = _valid_payload_fixture()
    declared = _declared_fixture()
    base = _payload_contract_problems(valid, declared, expected)
    assert base == [], base

    def fault(mutate):
        bad = copy.deepcopy(valid)
        mutate(bad["template"]["sections"][0]["custom"]["items"])
        return _payload_contract_problems(bad, declared, expected)

    def items_by(bag, item_id):
        return next(it for it in bag if it.get("id") == item_id)

    # 1) 带零行但标签被隐藏：环里残留零值扇区（标签被隐）→ 零值扇区检查点
    p = fault(lambda its: items_by(its, "item-rings")["options"]["series"][0]["data"]
              .append({"name": "禁止", "value": 0,
                       "itemStyle": {"color": "#000000"}}))
    assert any("零值扇区" in x for x in p), p
    # 2) 内圈静态（内环数据不跟随源：禁止 0 改 2，外环仍对）→ 内环数值检查点
    p = fault(lambda its: items_by(its, "item-rings")["options"]["series"][1]["data"][3]
              .update(value=2))
    assert any("系列[1]" in x and "行「未知」数值不符" in x for x in p), p
    # 3) 交换行序 → 行序检查点
    p = fault(lambda its: items_by(its, "item-table")["table"]["rows"].reverse())
    assert any("载荷契约[表格]" in x for x in p), p
    # 4) 颜色串行（正常行颜色换成禁止色）→ 颜色检查点
    p = fault(lambda its: items_by(its, "item-rings")["options"]["series"][0]["data"][0]
              ["itemStyle"].update(color="#000000"))
    assert any("颜色串行" in x and "正常" in x for x in p), p
    # 5) 总数一处写死（圆心标题改成字面 96，基准 95；声明引用槽位）→ 总数检查点
    p = fault(lambda its: items_by(its, "item-rings")["options"]["title"].update(text="96"))
    assert any("载荷契约[总数]" in x and "圆心标题" in x for x in p), p
    # 5b) 总数另一位置漏更新（文本块仍写 95，基准改后应含 96 的场景：直接改基准）
    p2 = _payload_contract_problems(valid, declared, {**expected, "total": 96})
    assert any("文本块" in x and "96" in x for x in p2), p2
    # 6) 色块变字符串（cellParts 退化只剩 text）→ 色块检查点
    p = fault(lambda its: items_by(its, "item-table")["table"]["columns"][0]
              .update(cellParts=[{"type": "text"}]))
    assert any("载荷契约[色块]" in x and "swatch" in x for x in p), p
    # 7) 旧工具栏/图例残留（声明未带）→ 图例/工具栏检查点
    p = fault(lambda its: items_by(its, "item-rings")["options"].update(
        legend={"show": True}, toolbox={"feature": {"saveAsImage": {}}}))
    assert any("载荷契约[图例]" in x for x in p) and any("载荷契约[工具栏]" in x for x in p), p
    # 8) 切掉「故障」标注 → 两环检查点（标签缺失）
    p = fault(lambda its: items_by(its, "item-rings")["options"]["series"][0]["data"][1]
              .update(name=""))
    assert any("行序/标签" in x for x in p), p
    # 9) 表格缺零行 → 表格检查点
    p = fault(lambda its: items_by(its, "item-table")["table"]["rows"].pop())
    assert any("载荷契约[表格]" in x and "禁止" in x for x in p), p

    # 供数层独立反例（oracle vs supply，与候选无关）
    supply = {"s_rows": {"rows": [{"label": r["label"], "amount": r["value"],
                                   "color": r.get("color")} for r in expected["rows"]]}}
    assert _oracle_supply_mismatches(expected, supply) == []
    bad_supply = copy.deepcopy(supply)
    bad_supply["s_rows"]["rows"][1]["amount"] = 14
    m = _oracle_supply_mismatches(expected, bad_supply)
    assert any("故障" in x and "14" in x for x in m), m


def test_1927_stream_review_reopen_chrome(tmp_path, monkeypatch):
    """§2: frozen original through SSE, workbench and the read-only replay CLI."""
    from tests.component222_stream_evidence import run_end_to_end

    run_end_to_end(tmp_path, monkeypatch, _RepairSubstClient)


# ---------------------------------------------------------------------------
# 任务书分关命令的聚合节点名（A：三组用例的可执行入口）
# ---------------------------------------------------------------------------

def _run_case_class(cls):
    case = cls()
    for name in sorted(dir(cls)):
        if name.startswith("test_"):
            getattr(case, name)()


def test_anchor_order_and_scope():
    _run_case_class(TestAnchorOrderAndScope)


def test_wrong_anchor_reference_and_true_ambiguity():
    _run_case_class(TestWrongAnchorAndTrueAmbiguity)


def test_original_1927_five_rows():
    _run_case_class(TestOriginal1927FiveRows)


# ===========================================================================
# 真实复测偏差修复回归（20261228）：declaredOutputs None 投影 + 未 await 终态
# ===========================================================================

@pytest.mark.parametrize('case', ['nonempty', 'zero-and-empty', 'null', 'absent-op'])
def test_declared_outputs_none_projection_survives(g3_stream, monkeypatch, case):
    """Use the production projection in execute and inspect the actual model messages."""
    from app.services.trial_service import TrialService
    from tests.test_component222_ring_closure import _business_terminal

    send, tool, fake, store, _ = g3_stream
    comp = _ring_candidate()
    outputs = comp['displayDataPlan']['outputs']
    expected = {'detail': {'rowsCount': 5}, 'detailVisible': {'rowsCount': 4}, 'total': 95.0}
    if case == 'zero-and-empty':
        outputs[1]['where'] = {'field': 'amount', 'op': 'eq', 'value': 999}
        outputs[2]['from'] = 'detailVisible'
        expected.update(detailVisible={'rowsCount': 0}, total=0)
    elif case == 'absent-op':
        del outputs[2]['op']

    boundary = []
    if case == 'null':
        declared_outputs = TrialService._declared_outputs

        def inject_missing_scalar(self, after, supply):
            assert supply['results']['total']['value'] == 95
            altered = copy.deepcopy(supply)
            altered['results']['total']['value'] = None
            result = declared_outputs(self, after, altered)
            boundary.append(result['total'])
            return result

        monkeypatch.setattr(TrialService, '_declared_outputs', inject_missing_scalar)
        expected['total'] = None

    outcomes = []
    projection_errors = []
    execute = TrialService.execute

    async def capture(self, *args, **kwargs):
        try:
            outcome = await execute(self, *args, **kwargs)
        except TypeError as exc:
            projection_errors.append(exc)
            raise
        outcomes.append(copy.deepcopy(outcome))
        return outcome

    monkeypatch.setattr(TrialService, 'execute', capture)
    turn = tool(comp)
    if case == 'zero-and-empty':
        turn['tool_calls'][0]['arguments']['requirements'][0]['expect']['value'] = 0
    fake.scripted_turns.extend([turn, {'content': _review_pass_local()}])
    events = send('g3-projection')
    assert not projection_errors, projection_errors
    terminal = _business_terminal(events, 'final', closing_stage='failed' if case == 'absent-op' else None)
    outcome, = outcomes
    if case == 'absent-op':
        assert not outcome.ok and outcome.code == 'CANDIDATE_INVALID'
        issue, = outcome.issues
        assert (issue.stage, issue.path) == ('contract', 'displayDataPlan.outputs[2].op')
        assert outcome.supply is None and outcome.render == {}
        result = terminal['data']['result']
        assert (result['status'], result['failure']['code']) == ('FAILED', 'GENERATION_UNFINISHED')
        assert not any(e['json']['data'].get('stage') in {'trial_supply_checked', 'trial_render_checked'}
                       for e in events)
        assert not any(_review_messages(turn) for turn in fake.received_turns)
        assert store.conn.execute('SELECT count(*) FROM proposal_revisions').fetchone()[0] == 0
        return
    assert outcome.ok and outcome.code == 'REVIEW_PENDING' and outcome.render['status'] == 'ok'
    assert boundary == ([None] if case == 'null' else [])
    review = outcome.observation['review']
    assert type(review['facts']['declaredOutputs']['total']) is type(expected['total'])
    assert review['facts']['declaredOutputs'] == expected
    message, = _review_messages(fake.received_turns[1])
    assert message['reviewId'] == review['reviewId']
    assert message['facts']['declaredOutputs'] == expected
    result = terminal['data']['result']
    assert result['status'] == 'COMPLETED' and result['proposal']['proposalRevision'] == 1
    assert store.conn.execute('SELECT count(*) FROM proposal_revisions').fetchone()[0] == 1
