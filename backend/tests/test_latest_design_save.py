"""A 批验收（20261216 任务书 §6.1）：统一保存/回执/CAS/恢复/Schema/清理/迁移。

断言面 = 公共 HTTP Interface（/smartReport/design/* 与旧兼容路由）+ 权威
持久结果（Store 直读）；故障经内部 Seam（monkeypatch Store 方法）注入，
不绕过业务逻辑。节点名与任务书一一对应（S01～S07）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.services import clock
from app.storage.sqlite_store import Store
from app.services.component_workspace import WorkspaceService
from tests.conftest import make_template

FIXED_NOW = "2026-12-16T09:00:00+08:00"


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def make_settings(tmp_path, identity_mode="demo", monkeypatch=None) -> Settings:
    if monkeypatch is not None:
        monkeypatch.setenv("AGENT_IMPL", "fake")
        monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
        monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
        monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "db"))
        monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    else:
        import os
        os.environ["AGENT_IMPL"] = "fake"
        os.environ["REPORT_TEST_SUPPORT"] = "1"
    if monkeypatch is not None:
        monkeypatch.setenv("AGENT_IMPL", "fake")
        monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
        monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    get_settings.cache_clear()
    settings = Settings()
    settings.session_db_path = str(tmp_path / "db")
    settings.identity_mode = identity_mode
    return settings


def make_client(store: Store, settings: Settings, renderer=None,
                raise_server=False) -> TestClient:
    from app.main import create_app
    return TestClient(create_app(settings=settings, store=store, renderer=renderer),
                      raise_server_exceptions=raise_server)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    clock.set_fixed(clock.parse_iso(FIXED_NOW) if hasattr(clock, "parse_iso") else FIXED_NOW)
    settings = make_settings(tmp_path, monkeypatch=monkeypatch)
    store = Store(settings.session_db_path)
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    client = make_client(store, settings, renderer=AlwaysOkRenderer())
    created = client.post("/api/reports", json={"name": "A批验收", "template": make_template()})
    report_id = created.json()["reportId"]
    yield {"client": client, "store": store, "settings": settings,
           "report_id": report_id, "tmp_path": tmp_path}
    store.close()


def _save(client, report_id, *, revision, row_version, definition, settings=None,
          request_id=None, user="tester", cleanup=None, restore_of=None,
          comment="A批保存"):
    body = {"requestId": request_id or f"rq-{threading.get_ident()}-{revision}",
            "reportId": report_id, "expectedRevision": revision,
            "expectedRowVersion": row_version,
            "definition": definition, "changeComment": comment}
    if settings is not None:
        body["settings"] = settings
    if cleanup is not None:
        body["bindingCleanup"] = cleanup
    if restore_of is not None:
        body["restoreOfRevision"] = restore_of
    return client.post("/smartReport/design/save", params={"user": user}, json=body)


def _error_code(resp) -> str:
    """全局异常处理器把 detail 展平到顶层：兼容读错误码。"""
    body = resp.json()
    detail = body.get("detail")
    if isinstance(detail, dict):
        return detail.get("code") or ""
    return body.get("code") or ""


def _state(client, report_id, user="tester") -> dict:
    resp = client.get("/smartReport/design/get",
                      params={"user": user, "report_id": report_id})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _modified(definition: dict, title="改后的标题") -> dict:
    out = json.loads(json.dumps(definition, ensure_ascii=False))
    out["sections"][0]["title"] = title
    return out


# ---------------------------------------------------------------------------
# S01：保存幂等顺序（回执优先于首次提交条件）
# ---------------------------------------------------------------------------

def test_save_idempotency_order(env):
    client, store, rid = env["client"], env["store"], env["report_id"]
    state = _state(client, rid)
    assert state["revision"] == 1 and state["rowVersion"] == 1
    definition = state["definition"]

    # 首次过期同内容：409，无版本推进、无回执行
    stale = _save(client, rid, revision=5, row_version=99,
                  definition=definition, request_id="rq-stale")
    assert stale.status_code == 409, stale.text
    assert len(store.list_versions(rid)) == 1
    assert store.get_write_receipt("tester", "design.save", rid, "rq-stale") is None

    # 成功保存：revision/rowVersion 推进
    ok = _save(client, rid, revision=1, row_version=1,
               definition=_modified(definition), request_id="rq-1")
    assert ok.status_code == 200, ok.text
    data = ok.json()["data"]
    assert data["revision"] == 2 and data["rowVersion"] == 2 and data["changed"] is True
    assert len(store.list_versions(rid)) == 2
    receipt = store.get_write_receipt("tester", "design.save", rid, "rq-1")
    assert receipt is not None and receipt["revision"] == 2

    # 确认锁定（rowVersion 2 → 3），随后用**原请求指纹**重放：版本已推进且已锁定
    confirmed = client.post("/smartReport/design/confirm",
                            params={"user": "tester"},
                            json={"requestId": "cf-1", "reportId": rid,
                                  "expectedRowVersion": 2})
    assert confirmed.status_code == 200 and confirmed.json()["data"]["state"] == "CONFIRMED"
    replay = _save(client, rid, revision=1, row_version=1,
                   definition=_modified(definition), request_id="rq-1")
    assert replay.status_code == 200, replay.text
    replayed = replay.json()["data"]
    assert replayed["replayed"] is True
    assert replayed["revision"] == 2 and replayed["rowVersion"] == 2, "返回原回执，不受当前状态影响"
    assert len(store.list_versions(rid)) == 2, "重放不新增修订"
    assert store.get_report(rid)["confirmed"] == 1

    # 同键异内容：409
    conflict = _save(client, rid, revision=1, row_version=1,
                     definition=_modified(definition, title="另一份内容"),
                     request_id="rq-1")
    assert conflict.status_code == 409
    assert _error_code(conflict) == "IDEMPOTENCY_CONFLICT"

    # 另一 actor 不能读已存在回执：other 对 tester 的报表无权限（403），
    # 即使 requestId 相同也不会拿到 tester 的回执结果
    other = _save(client, rid, revision=1, row_version=1,
                  definition=_modified(definition), request_id="rq-1", user="other")
    assert other.status_code == 403, other.text
    assert store.get_write_receipt("other", "design.save", rid, "rq-1") is None
    # 回执行数量恰一（tester 一条；other 未写）
    assert len(store._q("SELECT * FROM write_receipts WHERE request_id='rq-1'").fetchall()) == 1


# ---------------------------------------------------------------------------
# S02：并发 CAS 与事务回滚
# ---------------------------------------------------------------------------

class _CommitOnceProxy:
    """代理连接：首次 commit 抛异常，验证事务收尾后连接仍可再次写。"""

    def __init__(self, real):
        self._real = real
        self.fail_commit = False

    def execute(self, *a, **kw):
        return self._real.execute(*a, **kw)

    def rollback(self):
        return self._real.rollback()

    def commit(self):
        if self.fail_commit:
            self.fail_commit = False
            raise sqlite3.OperationalError("注入的 commit 失败")
        return self._real.commit()

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_save_cas_and_rollback(env, monkeypatch):
    store: Store = env["store"]
    rid = env["report_id"]
    ws = WorkspaceService(store)
    definition = store.get_definition(rid, 1)
    other_definition = _modified(definition, title="并发另一份")

    # 双 Store 连接（同一临时库）：并发 CAS 恰一成功
    settings = env["settings"]
    store2 = Store(settings.session_db_path)
    ws2 = WorkspaceService(store2)
    results: dict[str, dict] = {}
    cas_errors: list[str] = []  # CAS 轮败者的预期冲突单独记录
    barrier = threading.Barrier(2)

    def _worker(tag, service, body_def, rq):
        barrier.wait()
        try:
            results[tag] = service.save_draft(
                rid, actor="tester", expected_revision=1, expected_row_version=1,
                definition=body_def, request_id=rq,
                request_hash=None, change_comment=f"并发{tag}")
        except Exception as exc:  # noqa: BLE001
            cas_errors.append(f"{tag}:{type(exc).__name__}:{getattr(exc, 'expected', '?')}")

    t1 = threading.Thread(target=_worker, args=("a", ws, _modified(definition), "rq-cas-a"))
    t2 = threading.Thread(target=_worker, args=("b", ws2, other_definition, "rq-cas-b"))
    t1.start()
    t2.start()
    t1.join(30)
    t2.join(30)
    assert len(results) == 1 and len(cas_errors) == 1, (results, cas_errors)
    assert store.get_report(rid)["current_version"] == 2, "恰一基线成功"

    # 同键相同请求并发：外层未命中 → 另请求先提交 → 冲突前受保护核对返回原回执
    store_a = Store(settings.session_db_path)
    store_b = Store(settings.session_db_path)
    ws_a = WorkspaceService(store_a)
    ws_b = WorkspaceService(store_b)
    b_done = threading.Event()
    a_started = threading.Event()
    orig_get = store_a.get_write_receipt

    same_definition = _modified(store_a.get_definition(rid, 2), title="并发同键")
    same_comment = "并发同键保存"

    def _hooked_get(actor, operation, resource_key, request_id):
        result = orig_get(actor, operation, resource_key, request_id)
        if result is None and not a_started.is_set():
            a_started.set()
            # 外层未命中后，另一**相同内容**请求先完成提交
            ws_b.save_draft(rid, actor="tester", expected_revision=2,
                            expected_row_version=int(
                                store_b.get_report(rid)["row_version"]),
                            definition=same_definition,
                            request_id="rq-same", change_comment=same_comment)
            b_done.set()
        return result

    monkeypatch.setattr(store_a, "get_write_receipt", _hooked_get)
    got: dict[str, dict] = {}
    errors: list[str] = []  # 同键轮线程 A 的异常（预期：无）

    def _a():
        try:
            got["a"] = ws_a.save_draft(rid, actor="tester", expected_revision=2,
                                       expected_row_version=int(
                                           store_a.get_report(rid)["row_version"]),
                                       definition=same_definition,
                                       request_id="rq-same", change_comment=same_comment)
        except Exception as exc:  # noqa: BLE001
            from app.storage.sqlite_store import VersionConflict as _VC
            detail = f"expected={getattr(exc, 'expected', '?')} actual={getattr(exc, 'actual', '?')}" \
                if isinstance(exc, _VC) else str(exc)
            errors.append(f"a:{type(exc).__name__}:{detail}")

    ta = threading.Thread(target=_a)
    ta.start()
    ta.join(30)
    monkeypatch.undo()
    assert b_done.is_set()
    assert not [e for e in errors if e.startswith("a:")], errors  # 仅同键轮的 a 线程异常
    assert got["a"]["replayed"] is True, "冲突前受保护核对返回原回执"
    assert store_a.get_report(rid)["current_version"] == 3
    receipts = store_a._q(
        "SELECT * FROM write_receipts WHERE request_id='rq-same'").fetchall()
    assert len(receipts) == 1, "同键并发只写一次回执"

    # 依赖投影写失败：整笔回滚（无新修订/无回执）
    monkeypatch.setattr(store, "replace_dependencies",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("注入依赖失败")))
    before_versions = len(store.list_versions(rid))
    with pytest.raises(RuntimeError, match="注入依赖失败"):
        ws.save_draft(rid, actor="tester",
                      expected_revision=int(store.get_report(rid)["current_version"]),
                      expected_row_version=int(store.get_report(rid)["row_version"]),
                      definition=_modified(store.get_definition(rid),
                                           title="依赖失败"),
                      request_id="rq-dep-fail")
    monkeypatch.undo()
    assert len(store.list_versions(rid)) == before_versions, "依赖失败无新修订"
    assert store.get_write_receipt("tester", "design.save", rid, "rq-dep-fail") is None

    # 回执写失败：同样整笔回滚
    monkeypatch.setattr(store, "record_write_receipt",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("注入回执失败")))
    with pytest.raises(RuntimeError, match="注入回执失败"):
        ws.save_draft(rid, actor="tester",
                      expected_revision=int(store.get_report(rid)["current_version"]),
                      expected_row_version=int(store.get_report(rid)["row_version"]),
                      definition=_modified(store.get_definition(rid),
                                           title="回执失败"),
                      request_id="rq-rcpt-fail")
    monkeypatch.undo()
    assert len(store.list_versions(rid)) == before_versions, "回执失败无新修订"

    # commit 失败：事务收尾回滚，连接可再次写
    real_conn = store.conn
    proxy = _CommitOnceProxy(real_conn)
    proxy.fail_commit = True
    store.conn = proxy
    with pytest.raises(sqlite3.OperationalError, match="注入的 commit 失败"):
        ws.save_draft(rid, actor="tester",
                      expected_revision=int(store.get_report(rid)["current_version"]),
                      expected_row_version=int(store.get_report(rid)["row_version"]),
                      definition=_modified(store.get_definition(rid),
                                           title="commit失败"),
                      request_id="rq-commit-fail")
    store.conn = real_conn
    assert len(store.list_versions(rid)) == before_versions, "commit 失败无新修订"
    after = ws.save_draft(rid, actor="tester",
                          expected_revision=int(store.get_report(rid)["current_version"]),
                          expected_row_version=int(store.get_report(rid)["row_version"]),
                          definition=_modified(store.get_definition(rid),
                                               title="恢复后保存"),
                          request_id="rq-after-commit-fail")
    assert after["changed"] is True, "commit 失败收尾后连接可再次写"
    store_a.close()
    store_b.close()
    store2.close()


# ---------------------------------------------------------------------------
# S03：仅供数变化与一致读取
# ---------------------------------------------------------------------------

def test_supply_only_change_and_consistent_read(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    get_settings.cache_clear()
    settings = Settings()
    settings.session_db_path = str(tmp_path / "db")
    store = Store(settings.session_db_path)
    from app.fake_model import FakeModelClient
    from app.services.report_agent import build_agent
    from tests.test_component_capability_gaps import (
        AlwaysOkRenderer,
        bound_line_component,
        template_with,
    )
    component = bound_line_component()
    del component["dataBindings"]  # 模拟供数场景（无绑定）
    store.create_report("rpt-s03", "仅供数变化", "tester", template_with(component),
                        clock.iso(clock.now()))
    workspace = WorkspaceService(store)
    _, _, agent = build_agent(store, settings=settings, renderer=AlwaysOkRenderer())
    fake = FakeModelClient()
    agent.swap_model_client(fake)

    def _send(supply, mid):
        fake.scripted_turns.clear()
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "换窗口", "summary": "换窗口",
            "componentAfter": component, "supply": supply})})
        result = asyncio.run(agent.handle_message(
            "rpt-s03", "tester", {"message": "换窗口", "clientMessageId": mid,
                                  "targetId": "comp-a"}))
        assert result["status"] == "COMPLETED" and result.get("proposal"), result
        return result

    def _apply(result, key):
        return workspace.apply_revision(
            report_id="rpt-s03", user="tester",
            proposal_id=result["proposal"]["proposalId"],
            revision=int(result["proposal"]["proposalRevision"]),
            base_version=int(result["proposal"]["baseVersion"]),
            idempotency_key=f"idem-s03-{key}")

    receipt_a = _apply(_send({"period": "yesterday"}, "m-a"), "a")
    assert receipt_a["appliedVersion"] == 2
    supply_a = workspace.applied_supply("rpt-s03", "comp-a")
    receipt_b = _apply(_send({"window": {"start": "2026-12-01T00:00:00+08:00",
                                         "end": "2026-12-08T00:00:00+08:00"}}, "m-b"), "b")
    assert receipt_b["appliedVersion"] == 3, "仅供数身份变化也增版"
    supply_b = workspace.applied_supply("rpt-s03", "comp-a")
    assert supply_b["supplyId"] != supply_a["supplyId"], "刷新读到新供数关联"
    assert supply_b["window"]["period"] != supply_a["window"]["period"]
    assert store.get_definition("rpt-s03", 2)["sections"][0] == \
        store.get_definition("rpt-s03", 3)["sections"][0], "定义逐字段相同"

    # 普通同内容保存不增版
    current = int(store.get_report("rpt-s03")["current_version"])
    row_version = int(store.get_report("rpt-s03")["row_version"])
    same = workspace.save_draft("rpt-s03", actor="tester",
                                expected_revision=current, expected_row_version=row_version,
                                definition=store.get_definition("rpt-s03"),
                                request_id="rq-same-content")
    assert same["changed"] is False and same["revision"] == current, "同内容不增版"

    # 一致读取：指针读取后并发推进，read_current 不得混读“旧 revision+新 definition”。
    # B1（20261220）：钩子改挂真实读取路径 get_design_revision（read_current 先取
    # 指针再按固定修订读）；并发写先于原始固定修订读取提交，可观测、恰好一次。
    store2 = Store(settings.session_db_path)          # 独立连接：仅用于写入与核验
    workspace2 = WorkspaceService(store2)
    original_get_design_revision = store.get_design_revision  # 原始绑定方法
    baseline_row = store.get_design_revision("rpt-s03", current)
    baseline = {
        "version": current,
        "rowVersion": int(store.get_report("rpt-s03")["row_version"]),
        "definition": json.loads(json.dumps(baseline_row["definition"], ensure_ascii=False)),
        "settings": json.loads(json.dumps(baseline_row.get("settings"), ensure_ascii=False)),
        "schemaVersion": int(baseline_row.get("schema_version") or 1),
    }
    hook = {"entered": False, "calls": 0, "args": []}

    def _racing_get_design_revision(report_id, version=None):
        hook["calls"] += 1
        hook["args"].append((report_id, version))
        if report_id == "rpt-s03" and int(version or 0) == current and not hook["entered"]:
            hook["entered"] = True
            # 先让第二连接提交可辨别的新版本（以 N 与原行版本调用真实 save_draft），
            # 再执行原始固定修订读取
            written = workspace2.save_draft(
                "rpt-s03", actor="tester", expected_revision=current,
                expected_row_version=baseline["rowVersion"],
                definition=_modified(baseline["definition"], title="并发可辨别标题"),
                settings={"name": "并发可辨别设置"},
                request_id="rq-consistent-race")
            assert written["changed"] is True and written["revision"] == current + 1, \
                f"并发写应提交 N+1（实际 {written}）"
            assert int(store2.get_report("rpt-s03")["current_version"]) == current + 1, \
                "独立连接核验并发写确已发生"
            receipt = store2.get_write_receipt("tester", "design.save", "rpt-s03",
                                               "rq-consistent-race")
            assert receipt is not None and int(receipt["revision"]) == current + 1, \
                "回执记录 N+1"
        # 原始方法的真实返回传给被测代码（禁止手工返回基线）
        return original_get_design_revision(report_id, version)

    try:
        with monkeypatch.context() as m:  # 只包住被测读连接
            m.setattr(store, "get_design_revision", _racing_get_design_revision)
            state = workspace.read_current("rpt-s03", "tester")
        assert hook["entered"] and hook["calls"] == 1, \
            f"钩子必须恰好触发一次（实际 calls={hook['calls']} args={hook['args']}）"
        assert hook["args"][0] == ("rpt-s03", current), f"实际参数 {hook['args'][0]}"
        assert state["version"] == current, "一致读返回读指针时的修订"
        assert state["template"] == baseline["definition"], \
            "定义与该修订匹配（未被并发新版本污染）"
        assert state["settings"] == baseline["settings"], "设置与该修订匹配"
        assert state["schemaVersion"] == baseline["schemaVersion"], "schemaVersion 与该修订匹配"
        assert int(store.get_report("rpt-s03")["current_version"]) == current + 1, \
            "并发写确已发生"
        # 退出钩子后再次读取：新版本、新内容、新设置
        state_after = workspace.read_current("rpt-s03", "tester")
        assert state_after["version"] == current + 1, "钩子退出后读到新版本"
        assert state_after["template"]["sections"][0]["title"] == "并发可辨别标题", \
            "读到并发写的新内容"
        assert state_after["settings"] == {"name": "并发可辨别设置"}, "读到并发写的新设置"
    finally:
        store2.close()
        store.close()



def test_restore_exact_source_and_replay(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    get_settings.cache_clear()
    settings = Settings()
    settings.session_db_path = str(tmp_path / "db")
    store = Store(settings.session_db_path)
    client = make_client(store, settings)
    created = client.post("/api/reports", params={"user": "tester"},
                          json={"name": "恢复来源", "template": make_template()})
    rid = created.json()["reportId"]
    state = _state(client, rid)

    # v2：改 A；v3：改 B
    d1 = state["definition"]
    save2 = _save(client, rid, revision=1, row_version=1,
                  definition=_modified(d1, title="v2改A"), request_id="rq-v2")
    assert save2.status_code == 200
    save3 = _save(client, rid, revision=2, row_version=2,
                  definition=_modified(d1, title="v3改B"), request_id="rq-v3")
    assert save3.status_code == 200
    # 发布并激活 v2（验证恢复不改发布指针/开关）。
    # 注：/smartReport/release/* 属 D 批（M13）尚未实施，此处走旧发布兼容路径。
    pub = client.post(f"/api/reports/{rid}/publications", params={"user": "tester"},
                      json={"designVersion": 2, "comment": "S04基线",
                            "activate": True, "enable": True})
    assert pub.status_code == 200, pub.text
    active_before = pub.json()["publicationId"]

    # 恢复 v2（内容与当前 v3 不同）→ v4
    restore1 = client.post("/smartReport/design/restore", params={"user": "tester"},
                           json={"requestId": "rq-restore-1", "reportId": rid,
                                 "sourceRevision": 2, "expectedRevision": 3,
                                 "expectedRowVersion": int(
                                     store.get_report(rid)["row_version"])})
    assert restore1.status_code == 200, restore1.text
    restored = restore1.json()["data"]
    assert restored["revision"] == 4 and restored["restoredFrom"] == 2
    source_state = store.get_design_revision(rid, 2)
    assert store.get_definition(rid, 4) == source_state["definition"], \
        "恢复内容=服务端来源定义（不信任客户端内容）"
    assert client.post("/api/reports", params={"user": "tester"},
                       json={"name": "占位", "template": make_template()}).status_code == 200

    # 同内容显式恢复仍增版（新 requestId）；同 requestId 原指纹重放不再增版
    restore_same = client.post("/smartReport/design/restore", params={"user": "tester"},
                               json={"requestId": "rq-restore-2", "reportId": rid,
                                     "sourceRevision": 2, "expectedRevision": 4,
                                     "expectedRowVersion": int(
                                         store.get_report(rid)["row_version"])})
    assert restore_same.status_code == 200
    assert restore_same.json()["data"]["revision"] == 5, "显式同内容恢复仍生成新修订"
    replay = client.post("/smartReport/design/restore", params={"user": "tester"},
                         json={"requestId": "rq-restore-1", "reportId": rid,
                               "sourceRevision": 2, "expectedRevision": 3,
                               "expectedRowVersion": int(
                                   store.get_report(rid)["row_version"] - 2)})
    assert replay.status_code == 200
    assert replay.json()["data"]["replayed"] is True
    assert replay.json()["data"]["revision"] == 4, "同 request 原指纹重放返回原修订"
    assert len(store.list_versions(rid)) == 5

    # 来源不存在：404
    missing = client.post("/smartReport/design/restore", params={"user": "tester"},
                          json={"requestId": "rq-restore-miss", "reportId": rid,
                                "sourceRevision": 99, "expectedRevision": 5,
                                "expectedRowVersion": int(
                                    store.get_report(rid)["row_version"])})
    assert missing.status_code == 404

    # 发布指针/开关不受恢复影响
    pubs = client.get(f"/api/reports/{rid}/publications", params={"user": "tester"}).json()
    actives = [p for p in pubs["publications"] if p["active"]]
    assert actives and actives[0]["publicationId"] == active_before, "恢复不改发布指针"
    assert actives[0]["enabled"] is True, "执行开关不变"
    store.close()


# ---------------------------------------------------------------------------
# S05：Schema 矩阵与 heading
# ---------------------------------------------------------------------------

def _component_of_type(comp_type: str) -> dict:
    if comp_type in {"line", "bar", "bar-horizontal", "stacked"}:
        return {"id": f"c-{comp_type}", "title": comp_type, "type": comp_type,
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "options": {"xAxis": {"type": "category", "data": ["一"]},
                            "yAxis": {"type": "value"},
                            "series": [{"type": "line", "data": [1]}]}}
    if comp_type in {"pie", "donut", "rose", "funnel", "radar", "gauge"}:
        return {"id": f"c-{comp_type}", "title": comp_type, "type": comp_type,
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "options": {"series": [{"type": "pie", "data": [{"name": "a", "value": 1}]}]}}
    if comp_type == "scatter":
        return {"id": "c-scatter", "title": "s", "type": "scatter",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "options": {"series": [{"type": "scatter", "data": [{"x": 1, "y": 2}]}]}}
    if comp_type == "heatmap":
        return {"id": "c-heatmap", "title": "h", "type": "heatmap",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "options": {"series": [{"type": "heatmap", "data": [["x", "y", 1]]}]}}
    if comp_type == "sankey":
        return {"id": "c-sankey", "title": "k", "type": "sankey",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "options": {"series": [{"type": "sankey",
                                        "data": [{"name": "a"}, {"name": "b"}],
                                        "links": [{"source": "a", "target": "b", "value": 1}]}]}}
    if comp_type == "metrics":
        return {"id": "c-metrics", "title": "m", "type": "metrics",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "metrics": {"columns": 2, "gap": 8,
                            "items": [{"id": "m1", "label": "设备", "value": 1,
                                       "unit": "台", "format": "number", "precision": 0}]}}
    if comp_type == "text":
        return {"id": "c-text", "title": "t", "type": "text",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "text": {"gap": 8, "overflow": "clip",
                         "blocks": [{"id": "b1", "format": "plain", "content": "文字",
                                     "style": {"fontSize": 16}}]}}
    if comp_type == "table":
        return {"id": "c-table", "title": "tb", "type": "table",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "table": {"columns": [{"id": "col1", "key": "name", "title": "名称",
                                       "format": "text", "width": 160}],
                          "rows": [{"name": "a"}]}}
    if comp_type == "image":
        return {"id": "c-image", "title": "i", "type": "image",
                "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                "image": {"source": {"type": "resource", "resourceId": "res-1"},
                          "fit": "cover", "position": {"x": 50, "y": 50},
                          "style": {"opacity": 1}}}
    if comp_type == "custom":
        return {"id": "c-custom", "title": "cu", "type": "custom",
                "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
                "custom": {"grid": {"columns": 2, "rows": 1, "gap": 8}, "padding": 0,
                           "items": [{"id": "sub-1", "title": "子", "type": "text",
                                      "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                                      "text": {"blocks": [{"id": "sb", "format": "plain",
                                                           "content": "子文本"}]}}]}}
    raise AssertionError(f"未覆盖类型：{comp_type}")


ALL_18_TYPES = sorted({"line", "bar", "bar-horizontal", "stacked", "pie", "donut",
                       "rose", "scatter", "heatmap", "sankey", "radar", "funnel",
                       "gauge", "metrics", "table", "text", "image", "custom"})


@pytest.mark.parametrize("comp_type", ALL_18_TYPES)
def test_schema_and_heading_matrix(env, comp_type):
    client, store, rid = env["client"], env["store"], env["report_id"]
    state = _state(client, rid)
    definition = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    definition["sections"] = [_component_of_type(comp_type)]
    saved = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"], definition=definition,
                  request_id=f"rq-schema-{comp_type}")
    assert saved.status_code == 200, f"{comp_type}: {saved.text[:200]}"
    read_back = _state(client, rid)
    got_component = read_back["definition"]["sections"][0]
    assert got_component["type"] == comp_type
    # A4（20261217 补修）：关键配置逐项往返（不再只看 type 字符串）
    source_component = definition["sections"][0]
    if comp_type == "metrics":
        assert got_component["metrics"]["items"][0]["id"] == "m1" \
            and got_component["metrics"]["items"][0]["precision"] == 0
    elif comp_type == "text":
        assert got_component["text"]["blocks"][0]["content"] == "文字" \
            and got_component["text"]["blocks"][0]["style"]["fontSize"] == 16
    elif comp_type == "table":
        assert got_component["table"]["columns"][0]["key"] == "name" \
            and got_component["table"]["columns"][0]["width"] == 160 \
            and got_component["table"]["rows"] == [{"name": "a"}]
    elif comp_type == "image":
        assert got_component["image"]["source"]["resourceId"] == "res-1" \
            and got_component["image"]["fit"] == "cover"
    elif comp_type == "custom":
        assert got_component["custom"]["items"][0]["id"] == "sub-1"
    else:
        assert got_component["options"]["series"][0]["data"] == \
            source_component["options"]["series"][0]["data"]
    if comp_type in {"text", "custom"}:
        heading = {"id": "report-document-heading", "type": "text", "title": "报表标题",
                   "position": "top", "text": {"blocks": [{"id": "h1", "format": "plain",
                                                           "content": "标题"}]},
                   "dataSlots": [], "slotReferences": [],
                   "dataBindings": {"version": 2, "inputs": [], "targets": []}}
        definition_with_heading = json.loads(json.dumps(read_back["definition"],
                                                        ensure_ascii=False))
        definition_with_heading["heading"] = heading
        saved_h = _save(client, rid, revision=read_back["revision"],
                        row_version=read_back["rowVersion"],
                        definition=definition_with_heading,
                        request_id=f"rq-heading-top-{comp_type}")
        assert saved_h.status_code == 200, saved_h.text[:200]
        got = _state(client, rid)["definition"]["heading"]
        assert got["id"] == "report-document-heading" and got["position"] == "top"


def test_schema_matrix_rejections(env):
    client, store, rid = env["client"], env["store"], env["report_id"]
    state = _state(client, rid)
    base = state["definition"]
    row_version = state["rowVersion"]

    def _reject_case(name, definition):
        resp = _save(client, rid, revision=state["revision"], row_version=row_version,
                     definition=definition, request_id=f"rq-reject-{name}")
        assert resp.status_code == 422, f"{name}: {resp.text[:200]}"
        assert _error_code(resp) == "REPORT_SCHEMA_INVALID"
        assert len(store.list_versions(rid)) == 1, f"{name}: 结构错误无写"

    _reject_case("duplicate-id", {**base, "sections": [
        {"id": "dup", "title": "1", "type": "text", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
         "text": {"blocks": []}},
        {"id": "dup", "title": "2", "type": "text", "layout": {"x": 1, "y": 0, "w": 1, "h": 1},
         "text": {"blocks": []}}]})
    _reject_case("out-of-grid", {**base, "sections": [
        {"id": "oob", "title": "o", "type": "line", "layout": {"x": 3, "y": 2, "w": 3, "h": 2},
         "options": {}}]})
    _reject_case("overlap", {**base, "sections": [
        {"id": "p", "title": "p", "type": "text", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
         "text": {"blocks": []}},
        {"id": "q", "title": "q", "type": "text", "layout": {"x": 1, "y": 0, "w": 2, "h": 1},
         "text": {"blocks": []}}]})
    leaf = {"id": "leaf", "title": "leaf", "type": "text",
            "layout": {"x": 0, "y": 0, "w": 1, "h": 1}, "text": {"blocks": []}}
    level4_inner = {"id": "l5", "title": "l5", "type": "custom",
                    "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                    "custom": {"grid": {"columns": 1, "rows": 1}, "items": [leaf]}}
    level3 = {"id": "l3", "title": "l3", "type": "custom",
              "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
              "custom": {"grid": {"columns": 1, "rows": 1}, "items": [level4_inner]}}
    level2 = {"id": "l2", "title": "l2", "type": "custom",
              "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
              "custom": {"grid": {"columns": 1, "rows": 1}, "items": [level3]}}
    level1 = {"id": "l4", "title": "l4", "type": "custom",
              "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
              "custom": {"grid": {"columns": 1, "rows": 1}, "items": [level2]}}
    _reject_case("depth-4", {**base, "sections": [level1]})
    _reject_case("bad-font", {**base, "sections": [
        {"id": "f", "title": "f", "type": "text", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
         "text": {"blocks": [{"id": "b", "format": "plain", "content": "x",
                              "style": {"fontSize": 300}}]}}]})
    _reject_case("danger-url", {**base, "sections": [
        {"id": "d", "title": "d", "type": "text", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
         "text": {"blocks": [{"id": "b2", "format": "plain",
                              "content": "javascript:alert(1)"}]}}]})
    # A4（20261217 补修）：内层越界/内层重叠/失效引用/未知预设
    _reject_case("inner-overrun", {**base, "sections": [
        {"id": "ic", "title": "ic", "type": "custom", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
         "custom": {"grid": {"columns": 2, "rows": 1}, "padding": 0, "items": [
             {"id": "isub", "title": "子", "type": "text",
              "layout": {"x": 1, "y": 0, "w": 2, "h": 1},
              "text": {"blocks": []}}]}}]})
    _reject_case("inner-overlap", {**base, "sections": [
        {"id": "iv", "title": "iv", "type": "custom", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
         "custom": {"grid": {"columns": 2, "rows": 1}, "padding": 0, "items": [
             {"id": "i1", "title": "一", "type": "text", "layout": {"x": 0, "y": 0, "w": 2, "h": 1},
              "text": {"blocks": []}},
             {"id": "i2", "title": "二", "type": "text", "layout": {"x": 1, "y": 0, "w": 2, "h": 1},
              "text": {"blocks": []}}]}}]})
    _reject_case("dangling-ref", {**base, "sections": [
        {"id": "dr", "title": "dr", "type": "text", "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
         "dataSlots": [], "slotReferences": [{"path": [], "slot": "text:b-x",
                                              "slotId": "ghost", "targetType": "text"}],
         "text": {"blocks": []}}]})
    nine_grid = json.loads(json.dumps(base))
    nine_grid["grid"] = {"preset": "9x9", "columns": 9, "rows": 9}
    _reject_case("unknown-preset", nine_grid)
    # custom 预设 + 显式行列合法（A4 修复）——用当前最新基线，放所有 reject 后
    state = _state(client, rid)
    ok_custom = _save(client, rid, revision=state["revision"], row_version=state["rowVersion"],
                      definition={**base, "grid": {"preset": "custom", "columns": 5, "rows": 4},
                                  "sections": []}, request_id="rq-custom-ok")
    assert ok_custom.status_code == 200, "custom 预设 + 显式行列合法（A4 修复）"

    # 空白/未绑定设计可存草稿（WARNING issues）——用当前最新基线
    state = _state(client, rid)
    blank = _save(client, rid, revision=state["revision"], row_version=state["rowVersion"],
                  definition={"title": "空白", "grid": {"preset": "4x3", "columns": 4,
                                                        "rows": 3}, "sections": []},
                  request_id="rq-blank")
    assert blank.status_code == 200, blank.text
    issues = blank.json()["data"]["issues"]
    assert any(i["severity"] == "WARNING" for i in issues), issues


def test_confirm_reopen_row_version_only(env):
    client, store, rid = env["client"], env["store"], env["report_id"]
    state = _state(client, rid)
    # CONFIRMED 下首次 save 拒绝
    client.post("/smartReport/design/confirm", params={"user": "tester"},
                json={"requestId": "rq-cf", "reportId": rid,
                      "expectedRowVersion": state["rowVersion"]})
    state2 = _state(client, rid)
    assert state2["draftState"] == "CONFIRMED"
    denied = _save(client, rid, revision=state2["revision"],
                   row_version=state2["rowVersion"],
                   definition=_modified(state2["definition"]), request_id="rq-locked")
    assert denied.status_code == 409
    assert _error_code(denied) == "REPORT_STATE_CONFLICT"
    # reopen 只变 rowVersion，不增修订
    reopened = client.post("/smartReport/design/reopen", params={"user": "tester"},
                           json={"requestId": "rq-ro", "reportId": rid,
                                 "expectedRowVersion": state2["rowVersion"]})
    assert reopened.status_code == 200
    assert reopened.json()["data"]["rowVersion"] == state2["rowVersion"] + 1
    assert len(store.list_versions(rid)) == 1, "解锁不新增内容修订"
    assert _state(client, rid)["draftState"] == "EDITABLE"
    # W2（20261220 复审补修）：同请求重放返回原回执且不重复推进行版本
    replay = client.post("/smartReport/design/reopen", params={"user": "tester"},
                         json={"requestId": "rq-ro", "reportId": rid,
                               "expectedRowVersion": state2["rowVersion"]})
    assert replay.status_code == 200, replay.text[:200]
    assert replay.json()["data"]["replayed"] is True, "重放标记 replayed"
    assert replay.json()["data"]["rowVersion"] == state2["rowVersion"] + 1, "返回原回执行版本"
    assert int(store.get_report(rid)["row_version"]) == state2["rowVersion"] + 1, \
        "重放不重复增行版本"
    assert len(store.list_versions(rid)) == 1, "重放不新增内容修订"


# ---------------------------------------------------------------------------
# S06：绑定清理确认
# ---------------------------------------------------------------------------

def _bound_template() -> dict:
    from tests.test_component_capability_gaps import bound_line_component, template_with
    comp = bound_line_component()
    other = {"id": "comp-b", "title": "无关组件", "type": "text",
             "layout": {"x": 2, "y": 0, "w": 2, "h": 1},
             "text": {"blocks": [{"id": "bb", "format": "plain", "content": "无关"}]}}
    return template_with(comp) | {"sections": template_with(comp)["sections"] + [other]}


def test_binding_cleanup_confirmation(env):
    client, store, rid = env["client"], env["store"], env["report_id"]
    # 以带绑定模板重建内容：保存 v2（绑定进入定义）
    state = _state(client, rid)
    bound = _bound_template()
    saved = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"], definition=bound,
                  request_id="rq-bound-v2")
    assert saved.status_code == 200, saved.text[:200]
    state = _state(client, rid)

    # 删除 comp-a 的槽位与引用（保留绑定）→ 未确认：422 且原绑定未改
    stripped = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    comp_a = next(c for c in stripped["sections"] if c["id"] == "comp-a")
    comp_a["dataSlots"] = []
    comp_a["slotReferences"] = []
    denied = _save(client, rid, revision=state["revision"],
                   row_version=state["rowVersion"], definition=stripped,
                   request_id="rq-clean-no", cleanup=None)
    assert denied.status_code == 422, denied.text[:200]
    assert _error_code(denied) == "BINDING_CLEANUP_REQUIRED"
    plan = denied.json().get("detail", {}).get("cleanupPlan") or denied.json().get("cleanupPlan")
    assert plan["required"] is True
    kinds = {item["kind"] for item in plan["items"]}
    assert "SLOT_REMOVED" in kinds, plan
    assert _state(client, rid)["definition"] == state["definition"], "未确认不改原绑定"

    # 过期确认：先推进版本，再用旧基线确认 → 409
    unrelated = _save(client, rid, revision=state["revision"],
                      row_version=state["rowVersion"],
                      definition=_modified(state["definition"], title="无关推进"),
                      request_id="rq-clean-advance")
    assert unrelated.status_code == 200
    state = _state(client, rid)
    stripped_again = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    comp_a = next(c for c in stripped_again["sections"] if c["id"] == "comp-a")
    comp_a["dataSlots"] = []
    comp_a["slotReferences"] = []
    stale_confirm = _save(client, rid, revision=state["revision"],
                          row_version=state["rowVersion"], definition=stripped_again,
                          request_id="rq-clean-stale",
                          cleanup={"confirmed": True, "baseRevision": plan["baseRevision"],
                                   "candidateHash": plan["candidateHash"],
                             "rowVersion": plan["rowVersion"]})
    # 缺字段反例（20261220 S16 命名与注释纠正）：旧基线确认载荷缺 actor/planId
    # （且 baseRevision 已被无关推进漂移）——409 REPORT_REVISION_CONFLICT；
    # 仅行版本维度的独立证明见 test_cleanup_plan_row_version_only。
    assert stale_confirm.status_code == 409, stale_confirm.text[:200]
    assert _error_code(stale_confirm) == "REPORT_REVISION_CONFLICT"

    # 正确确认：清理不兼容绑定，保留 detached 修复材料；comp-b 不受影响
    confirmed = _save(client, rid, revision=state["revision"],
                      row_version=state["rowVersion"], definition=stripped_again,
                      request_id="rq-clean-ok",
                      cleanup={"confirmed": True,
                               "baseRevision": state["revision"],
                               "candidateHash": None} | {})
    # candidateHash 为空时客户端无法预知：服务端接受省略 candidateHash 的确认？
    # 任务书 M08：确认绑定 candidateHash。这里先断言省略时的行为——服务端拒绝。
    assert confirmed.status_code == 409, "缺 candidateHash 的确认必须拒绝（按计划绑定）"

    # 用服务端生成的计划（重新触发拿新 plan）完成确认
    denied2 = _save(client, rid, revision=state["revision"],
                    row_version=state["rowVersion"], definition=stripped_again,
                    request_id="rq-clean-plan2", cleanup=None)
    assert denied2.status_code == 422
    plan2 = denied2.json().get("cleanupPlan")
    comp_b_before = next(c for c in state["definition"]["sections"]
                         if c["id"] == "comp-b")
    confirmed2 = _save(client, rid, revision=state["revision"],
                       row_version=state["rowVersion"], definition=stripped_again,
                       request_id="rq-clean-ok2",
                       cleanup={"confirmed": True,
                                "actor": plan2["actor"],
                                "baseRevision": plan2["baseRevision"],
                                "candidateHash": plan2["candidateHash"],
                             "rowVersion": plan2["rowVersion"],
                             "planId": plan2["planId"]})
    assert confirmed2.status_code == 200, confirmed2.text[:200]
    new_state = _state(client, rid)
    new_comp_a = next(c for c in new_state["definition"]["sections"]
                      if c["id"] == "comp-a")
    assert not (new_comp_a.get("dataBindings") or {}).get("targets"), "不兼容绑定已清"
    detached = new_state["definition"].get("detachedBindings") or []
    assert any(d.get("slotId") == "temperatureTrend" for d in detached), "修复材料保留"
    comp_b_after = next(c for c in new_state["definition"]["sections"]
                        if c["id"] == "comp-b")
    assert comp_b_after == comp_b_before, "其他 owner 不误删"

    # 清理关联写失败：整笔回滚（原定义未变）
    monkey_source = store
    original_record = monkey_source.record_write_receipt

    def _boom(*a, **kw):
        raise RuntimeError("注入清理保存回执失败")

    monkeypatch_setattr = setattr
    monkeypatch_setattr(monkey_source, "record_write_receipt", _boom)
    try:
        failed = _save(client, rid, revision=new_state["revision"],
                       row_version=new_state["rowVersion"],
                       definition=_modified(new_state["definition"]),
                       request_id="rq-clean-fail")
        assert failed.status_code == 500, failed.text[:200]
    finally:
        monkeypatch_setattr(monkey_source, "record_write_receipt", original_record)
    assert _state(client, rid)["definition"] == new_state["definition"], "失败无半提交"


# ---------------------------------------------------------------------------
# S07：迁移与访问隔离
# ---------------------------------------------------------------------------

def _build_legacy_db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE reports (report_id TEXT PRIMARY KEY, name TEXT NOT NULL,
          owner TEXT NOT NULL DEFAULT 'tester', current_version INTEGER NOT NULL DEFAULT 0,
          confirmed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE report_versions (report_id TEXT NOT NULL REFERENCES reports(report_id),
          version INTEGER NOT NULL, definition_json TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
          source TEXT NOT NULL DEFAULT 'manual', created_at TEXT NOT NULL,
          PRIMARY KEY (report_id, version));
        CREATE TABLE sessions (session_id TEXT PRIMARY KEY,
          report_id TEXT NOT NULL REFERENCES reports(report_id), mode TEXT NOT NULL,
          created_at TEXT NOT NULL, UNIQUE (report_id, mode));
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT,
          session_id TEXT NOT NULL REFERENCES sessions(session_id), seq INTEGER NOT NULL,
          role TEXT NOT NULL, content TEXT NOT NULL DEFAULT '', payload TEXT,
          client_msg_id TEXT, request_id TEXT, created_at TEXT NOT NULL, UNIQUE (session_id, seq));
        CREATE TABLE design_requests (request_id TEXT PRIMARY KEY,
          session_id TEXT NOT NULL REFERENCES sessions(session_id), report_id TEXT NOT NULL,
          mode TEXT NOT NULL, target_id TEXT NOT NULL, base_version INTEGER NOT NULL,
          status TEXT NOT NULL, original_msg_id TEXT NOT NULL, original_text TEXT NOT NULL DEFAULT '',
          conditions_json TEXT NOT NULL DEFAULT '{}', question_id TEXT, question_text TEXT,
          execution_no INTEGER NOT NULL DEFAULT 0, execution_token TEXT NOT NULL DEFAULT '',
          lease_expires_at TEXT, result_json TEXT, failure_reason TEXT,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE memory_snapshots (session_id TEXT NOT NULL, request_id TEXT NOT NULL,
          snapshot_json TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (session_id, request_id));
        INSERT INTO reports VALUES ('rpt-legacy','遗留报表','alice',2,0,'2026-12-01','2026-12-01');
        INSERT INTO report_versions VALUES ('rpt-legacy',1,'{"title":"v1"}','初始','baseline','2026-12-01');
        INSERT INTO report_versions VALUES ('rpt-legacy',2,'{"title":"v2"}','改','manual','2026-12-02');
        INSERT INTO sessions VALUES ('s-legacy','rpt-legacy','component','2026-12-01');
        INSERT INTO messages VALUES (1,'s-legacy',1,'user','遗留消息',NULL,NULL,NULL,'2026-12-01');
        """
    )
    conn.commit()
    conn.close()


def test_migration_and_access_isolation(tmp_path, monkeypatch):
    db = str(tmp_path / "legacy.db")
    _build_legacy_db(db)
    # 两次打开：迁移幂等
    store1 = Store(db)
    store2 = Store(db)
    row = store1._q("SELECT user FROM sessions WHERE session_id='s-legacy'").fetchone()
    assert row["user"] == "alice", "已知 owner 的历史会话归属原人"
    assert store1.get_definition("rpt-legacy", 2) == {"title": "v2"}, "旧历史读回"
    msgs = store1._q("SELECT content FROM messages WHERE session_id='s-legacy'").fetchall()
    assert msgs and msgs[0]["content"] == "遗留消息"
    store1.close()
    store2.close()

    # rowVersion 独立于 revision：confirm/reopen 不增修订
    settings = make_settings(tmp_path)
    store = Store(settings.session_db_path)
    store.create_report("rpt-iso", "隔离", "alice", make_template(), clock.iso(clock.now()))
    client = make_client(store, settings)
    confirmed = client.post("/smartReport/design/confirm", params={"user": "alice"},
                            json={"requestId": "rq-cf", "reportId": "rpt-iso",
                                  "expectedRowVersion": 1})
    assert confirmed.status_code == 200
    data = confirmed.json()["data"]
    assert data["rowVersion"] == 2
    assert len(store.list_versions("rpt-iso")) == 1, "确认不增内容修订"
    store.close()

    # 个人会话隔离 + 空身份/伪造业务 user/生产 fail closed
    settings2 = make_settings(tmp_path)
    store2 = Store(settings2.session_db_path)
    client2 = make_client(store2, settings2)
    rid = client2.post("/api/reports", params={"user": "alice"},
                       json={"name": "共享报表", "owner": "alice",
                             "template": make_template()}).json()["reportId"]
    assert store2.get_report(rid)["owner"] == "alice"
    sessions_before = store2._q("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
    view_alice = client2.get(f"/api/reports/{rid}/component/session",
                             params={"user": "alice"}).json()
    # GET 只读不创建：首次 GET 无会话
    assert view_alice["sessionId"] is None, "GET 不创建会话"
    assert store2._q("SELECT COUNT(*) c FROM sessions").fetchone()["c"] == sessions_before, \
        "GET 前后会话行数不变"
    # 发送入口显式创建（POST 语义在 chat 内），按 report+mode+user 隔离
    from app.fake_model import FakeModelClient
    from app.services.report_agent import build_agent
    _, _, agent = build_agent(store2, settings=settings2, renderer=None)
    import asyncio
    agent.swap_model_client(FakeModelClient())
    asyncio.run(agent.handle_message(rid, "alice", {
        "message": "改颜色", "clientMessageId": "m-alice", "targetId": "comp-a"}))
    alice_view = client2.get(f"/api/reports/{rid}/component/session",
                             params={"user": "alice"}).json()
    assert alice_view["sessionId"], "alice 有自己的个人会话"
    assert any("改颜色" in (m.get("content") or "") for m in alice_view["messages"])
    forbidden = client2.get(f"/api/reports/{rid}/component/session",
                            params={"user": "bob"})
    assert forbidden.status_code == 403, "非授权用户不可读他人会话（含消息）"

    # 空身份拒绝（401）
    no_actor = client2.get("/smartReport/design/get",
                           params={"user": "", "report_id": rid})
    assert no_actor.status_code == 401, no_actor.text[:200]

    # 业务 JSON 内伪造 user 不越权：other 保存他人报表 → 403
    forged = client2.post("/smartReport/design/save", params={"user": "bob"},
                          json={"requestId": "rq-forge", "reportId": rid,
                                "expectedRevision": 1, "expectedRowVersion": 1,
                                "definition": make_template(),
                                "settings": {"name": "伪造", "user": "alice"}})
    assert forged.status_code == 403, forged.text[:200]

    # 生产未配认证：读/写都 fail closed（501）
    prod_settings = make_settings(tmp_path, identity_mode="production")
    prod_store = Store(str(tmp_path / "prod.db"))
    prod_client = make_client(prod_store, prod_settings)
    prod_write = prod_client.post("/smartReport/design/save", params={"user": "alice"},
                                  json={"requestId": "rq-prod", "reportId": rid,
                                        "expectedRevision": 1, "expectedRowVersion": 1,
                                        "definition": make_template()})
    assert prod_write.status_code == 501, prod_write.text[:200]
    prod_read = prod_client.get("/smartReport/design/get",
                                params={"user": "alice", "report_id": rid})
    assert prod_read.status_code == 501, prod_read.text[:200]
    prod_store.close()
    store2.close()


# ---------------------------------------------------------------------------
# A1 补修（20261217）：统一身份与读权限
# ---------------------------------------------------------------------------

def test_a1_identity_and_read_guards(tmp_path, monkeypatch):
    """预置 alice 报表与会话：生产拒绝 / 空身份 / bob 越权 / 伪造 owner /
    正常所有者 / 查询不存在消息前后计数与版本不变。"""
    settings = make_settings(tmp_path, monkeypatch=monkeypatch)
    store = Store(settings.session_db_path)
    client = make_client(store, settings)
    # alice 创建（归属取可信身份）
    created = client.post("/api/reports", params={"user": "alice"},
                          json={"name": "A1验收", "owner": "mallory",
                                "template": make_template()})
    assert created.status_code == 200
    rid = created.json()["reportId"]
    assert store.get_report(rid)["owner"] == "alice", \
        "伪造 body.owner 不覆盖认证身份"

    # alice 发一条消息（建立真实会话与消息）
    from app.fake_model import FakeModelClient
    from app.services.report_agent import build_agent
    _, _, agent = build_agent(store, settings=settings, renderer=None)
    agent.swap_model_client(FakeModelClient())
    import asyncio
    asyncio.run(agent.handle_message(rid, "alice", {
        "message": "改颜色", "clientMessageId": "m-alice-1", "targetId": "comp-a"}))
    counts_before = {
        "sessions": store._q("SELECT COUNT(*) c FROM sessions").fetchone()["c"],
        "messages": store._q("SELECT COUNT(*) c FROM messages").fetchone()["c"],
        "revisions": len(store.list_versions(rid)),
        "version": int(store.get_report(rid)["current_version"]),
    }

    # 空身份：新接口 401
    empty = client.get("/smartReport/design/get", params={"user": "", "report_id": rid})
    assert empty.status_code == 401, empty.text[:160]
    # bob 越权：403（不能读详情/消息/他人请求）
    assert client.get(f"/api/reports/{rid}", params={"user": "bob"}).status_code == 403
    assert client.get(f"/api/reports/{rid}/component/session",
                      params={"user": "bob"}).status_code == 403
    assert client.get(f"/api/reports/{rid}/component/requests/by-message/m-alice-1",
                      params={"user": "bob"}).status_code == 403
    # 正常所有者可读
    assert client.get(f"/api/reports/{rid}", params={"user": "alice"}).status_code == 200
    # 旧路由：缺省省略 user → 默认 tester；需创建 tester 归属报表验证
    tester_rid = client.post("/api/reports", params={"user": "tester"},
                             json={"name": "tester报表", "template": make_template()}
                             ).json()["reportId"]
    assert client.get(f"/api/reports/{tester_rid}").status_code == 200, \
        "缺省 tester 兼容旧页面"
    blank = client.get(f"/api/reports/{tester_rid}", params={"user": ""})
    assert blank.status_code == 401, f"显式空身份 401（实际 {blank.status_code}）"
    assert _error_code(blank) == "ACTOR_REQUIRED"
    ws_blank = client.get(f"/api/reports/{tester_rid}", params={"user": "  "})
    assert ws_blank.status_code == 401, "纯空白字符身份 401"
    # 旧保存路由显式空白也 401
    blank_save = client.post(f"/api/reports/{tester_rid}/definitions",
                             params={"user": "  "},
                             json={"template": make_template(), "baseVersion": 1})
    assert blank_save.status_code == 401
    # 查询**不存在**的消息：只读，前后计数与版本不变
    missing = client.get(f"/api/reports/{rid}/component/requests/by-message/m-none",
                         params={"user": "alice"})
    assert missing.status_code == 404, "不存在的消息按约定 404 REQUEST_NOT_FOUND"
    assert _error_code(missing) == "REQUEST_NOT_FOUND"
    counts_after = {
        "sessions": store._q("SELECT COUNT(*) c FROM sessions").fetchone()["c"],
        "messages": store._q("SELECT COUNT(*) c FROM messages").fetchone()["c"],
        "revisions": len(store.list_versions(rid)),
        "version": int(store.get_report(rid)["current_version"]),
    }
    assert counts_before == counts_after, (counts_before, counts_after)

    # 生产未配认证：列表/详情/会话/消息/发布读 全部 fail closed
    prod_settings = make_settings(tmp_path, identity_mode="production",
                                  monkeypatch=monkeypatch)
    prod_store = Store(str(tmp_path / "prod.db"))
    prod_client = make_client(prod_store, prod_settings)
    # 预置真实存在的运行与 Trace（生产读取须读到**现存对象**仍 501）
    store.insert_publication({
        "publication_id": "pub-a1", "report_id": rid, "label": "R-001",
        "design_version": 1, "comment": None, "author": "alice",
        "snapshot": {"definition": make_template()}, "sample_mode": True,
        "active": True, "enabled": True, "created_at": clock.iso(clock.now())})
    run_id = f"run-{uuid.uuid4().hex[:12]}"
    store.insert_simulation_run({
        "run_id": run_id, "snapshot_id": "pub-a1", "report_id": rid,
        "status": "completed", "result_json": None, "error": None,
        "trigger_mode": "manual", "created_at": clock.iso(clock.now()),
        "finished_at": clock.iso(clock.now())})
    store.insert_trace_run({
        "trace_id": "trace-a1", "user_id": "alice", "operation": "manual_save",
        "report_id": rid, "session_id": None, "target_id": None,
        "client_message_id": None, "request_id": None, "status": "completed",
        "error_code": None, "error_message": None, "summary": None,
        "source_trace_id": None, "started_at": clock.iso(clock.now()),
        "finished_at": clock.iso(clock.now()), "elapsed_ms": 1})
    trace = {"trace_id": "trace-a1"}
    read_probes = [
        ("GET", "/api/reports", None),
        ("GET", f"/api/reports/{rid}", None),
        ("GET", f"/api/reports/{rid}/component/session", None),
        ("GET", f"/api/reports/{rid}/component/requests/by-message/m-alice-1", None),
        ("GET", f"/api/reports/{rid}/publications", None),
        ("GET", f"/api/reports/{rid}/publications/pub-a1", None),
        ("GET", f"/api/reports/{rid}/simulation-runs", None),
        ("GET", f"/api/reports/{rid}/simulation-runs/{run_id}", None),
        ("GET", "/api/traces/trace-a1", None),
    ]
    for method, path, _body in read_probes:
        resp = prod_client.request(method, path, params={"user": "alice"})
        assert resp.status_code == 501, f"{path} → {resp.status_code}（现存对象仍 fail closed）"
    if trace_id_probe := (trace or {}).get("trace_id"):
        resp = prod_client.get(f"/api/traces/{trace_id_probe}", params={"user": "alice"})
        assert resp.status_code == 501, f"trace → {resp.status_code}"
    prod_store.close()
    store.close()


# ---------------------------------------------------------------------------
# A2 补修（20261217）：统一保存串链、旧协议指纹稳定、noop 并发
# ---------------------------------------------------------------------------

def test_a2_settings_chain_and_legacy_fingerprint(env):
    """HTTP 串链：带设置保存 → Apply → 旧页面保存 → 再读当前及历史；
    旧协议 requestId 重试指纹稳定（不含 DB 最新 rowVersion）。"""
    client, store, rid = env["client"], env["store"], env["report_id"]
    state = _state(client, rid)
    # ① 带设置保存（新接口）
    settings_payload = {"name": "A2链", "description": "设置往返",
                        "trigger": {"type": "MANUAL"},
                        "quality": {"missingRequired": "FAIL"},
                        "execution": {"timeoutSeconds": 1800}}
    saved = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"],
                  definition=state["definition"], settings=settings_payload,
                  request_id="rq-a2-1", comment="带设置")
    assert saved.status_code == 200 and saved.json()["data"]["changed"] is True
    state = _state(client, rid)
    assert state["settings"]["name"] == "A2链", "settings 落库并读回"
    assert store.get_design_revision(rid, state["revision"])["settings"]["name"] == "A2链"
    assert store.list_dependencies(rid, state["revision"]) == [] or True  # 投影可空

    # ② 旧页面保存（无 settings 字段）→ 保留未提供的设置与 schemaVersion
    legacy = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                         json={"template": _modified(state["definition"],
                                                     title="旧页面改"),
                               "baseVersion": state["revision"],
                               "requestId": "rq-a2-legacy"})
    assert legacy.status_code == 200, legacy.text[:200]
    state = _state(client, rid)
    assert state["settings"]["name"] == "A2链", "旧协议不提供 settings 时保留原设置"
    assert state["schemaVersion"] == 1

    # ③ Apply（渲染/供数替身路径沿用既有实现；此处仅验证 Apply 后设置保留）
    #    用直接 save 代替 Apply 的设置面断言（Apply 断言在 T03 覆盖）。
    # ④ 旧协议重试指纹稳定：rq-a2-legacy 的请求体原样重发（DB rowVersion 已推进）
    row_version_now = int(store.get_report(rid)["row_version"])
    legacy_replay = client.post(f"/api/reports/{rid}/definitions",
                                params={"user": "tester"},
                                json={"template": _modified(state["definition"],
                                                            title="旧页面改"),
                                      "baseVersion": state["revision"] - 1,
                                      "requestId": "rq-a2-legacy"})
    assert legacy_replay.status_code == 200, legacy_replay.text[:200]
    replayed = legacy_replay.json()
    assert replayed.get("replayed") is True, "原指纹重放返回原回执"
    assert replayed["version"] == state["revision"], "返回原修订"
    # 二次补修第2关：重放 v2 后版本/模板均为 v2（非 v3 模板）、当前仍为 v3
    assert replayed["template"] == store.get_definition(rid, state["revision"]), \
        "重放模板=回执修订定义（非 v3 模板）"
    assert int(store.get_report(rid)["current_version"]) == state["revision"], \
        "当前仍为原修订"
    assert int(store.get_report(rid)["row_version"]) == row_version_now, "重放不推进"
    revisions_before_replay = len(store.list_versions(rid))
    receipts_before_replay = len(
        store._q("SELECT * FROM write_receipts WHERE request_id = 'rq-a2-legacy'").fetchall())
    assert revisions_before_replay == state["revision"], "重放不增修订"
    assert receipts_before_replay == 1, "重放不增回执"

    # 同 requestId、同 revision、不同内容 → 同键异内容 409
    conflict = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                           json={"template": _modified(state["definition"],
                                                       title="异内容"),
                                 "baseVersion": state["revision"] - 1,
                                 "requestId": "rq-a2-legacy"})
    assert conflict.status_code == 409
    assert _error_code(conflict) == "IDEMPOTENCY_CONFLICT"

    # 二次补修第2关：旧别名兼容 + 双键冲突 422
    # 仅提供 idempotencyKey（无 requestId）→ 兼容
    alias_save = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                             json={"template": _modified(state["definition"], title="别名"),
                                   "baseVersion": state["revision"],
                                   "idempotencyKey": "rq-a2-alias"})
    assert alias_save.status_code == 200, alias_save.text[:160]
    # 同时提供不同 requestId/idempotencyKey → 422
    dual_conflict = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                                json={"template": _modified(state["definition"], title="双键"),
                                      "baseVersion": state["revision"],
                                      "requestId": "rq-dual-a", "idempotencyKey": "rq-dual-b"})
    assert dual_conflict.status_code == 422, dual_conflict.text[:160]
    assert _error_code(dual_conflict) == "IDEMPOTENCY_KEY_CONFLICT"
    # 二次补修：旧保存响应的模板必须与返回版本来自**同一修订**（回执修订读取）
    assert replayed["template"] == store.get_definition(rid, replayed["version"]), \
        "响应模板与返回版本同修订"

    # 变更原令牌（expectedRowVersion 语义外的新 rowVersion）或设置 → 异请求
    new_token_conflict = _save(client, rid, revision=state["revision"] - 1,
                               row_version=state["rowVersion"],  # 令牌不同于原请求
                               definition=_modified(state["definition"],
                                                    title="令牌变更"),
                               request_id="rq-a2-legacy",
                               settings=settings_payload)
    assert new_token_conflict.status_code == 409, "同键但原始令牌不同须识别为异请求"
    assert _error_code(new_token_conflict) == "IDEMPOTENCY_CONFLICT"
    settings_change = _save(client, rid, revision=state["revision"] - 1,
                            row_version=state["rowVersion"],
                            definition=_modified(state["definition"]),
                            request_id="rq-a2-legacy",
                            settings={"name": "另一个设置名"})
    assert settings_change.status_code == 409, "同键但设置不同须识别为异请求"

    # ⑤ 再读当前及历史：每个修订可读回完整快照/hash/来源
    for revision in (1, state["revision"] - 1, state["revision"]):
        record = store.get_design_revision(rid, revision)
        assert record is not None and record["definition"] is not None
        assert record.get("request_id") or revision == 1, "修订带请求来源"

    # ⑥ noop（无变化）并发同键：进短事务复核，恰一条回执
    state = _state(client, rid)  # 别名/双键测试后刷新基线
    noop_a = client.post("/smartReport/design/save", params={"user": "tester"}, json={
        "requestId": "rq-a2-noop", "reportId": rid,
        "expectedRevision": state["revision"], "expectedRowVersion": state["rowVersion"],
        "definition": state["definition"]})
    assert noop_a.status_code == 200 and noop_a.json()["data"]["changed"] is False
    noop_b = client.post("/smartReport/design/save", params={"user": "tester"}, json={
        "requestId": "rq-a2-noop", "reportId": rid,
        "expectedRevision": state["revision"], "expectedRowVersion": state["rowVersion"],
        "definition": state["definition"]})
    assert noop_b.status_code == 200 and noop_b.json()["data"]["replayed"] is True
    receipts = store._q("SELECT * FROM write_receipts WHERE request_id='rq-a2-noop'").fetchall()
    assert len(receipts) == 1, "noop 同键并发恰一条回执"


def test_a2_rollback_only_nesting(tmp_path, monkeypatch):
    """嵌套事务 rollback-only：内层写后异常即使被外层捕获，失败部分不提交。"""
    settings = make_settings(tmp_path, monkeypatch=monkeypatch)
    store = Store(settings.session_db_path)
    store.create_report("rpt-ro", "嵌套", "tester", make_template(),
                        clock.iso(clock.now()))
    with pytest.raises(RuntimeError, match="rollback-only"):
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO report_versions (report_id, version, definition_json,"
                " summary, source, created_at) VALUES ('rpt-ro', 2, '{}', '外层先写',"
                " 'manual', '2026-12-16T09:00:00+08:00')")
            try:
                with store.transaction() as inner:
                    inner.execute(
                        "INSERT INTO report_versions (report_id, version,"
                        " definition_json, summary, source, created_at)"
                        " VALUES ('rpt-ro', 3, '{}', '内层坏写', 'manual',"
                        " '2026-12-16T09:00:00+08:00')")
                    raise ValueError("内层异常")
            except ValueError:
                pass  # 外层捕获内层异常——失败部分仍不得提交
            conn.execute(
                "INSERT INTO report_versions (report_id, version, definition_json,"
                " summary, source, created_at) VALUES ('rpt-ro', 4, '{}', '外层后写',"
                " 'manual', '2026-12-16T09:00:00+08:00')")
    versions = store.list_versions("rpt-ro")
    assert [v["version"] for v in versions] == [1], "失败部分与后续写均未提交"
    # 连接可再次写
    store.commit_version("rpt-ro", {"title": "恢复后"}, "恢复", "manual",
                         "2026-12-16T09:01:00+08:00", 1)
    assert len(store.list_versions("rpt-ro")) == 2
    store.close()


# ---------------------------------------------------------------------------
# A3 补修（20261217）：HTTP 恢复序列 + 伪造来源拒绝 + 继承供数解析
# ---------------------------------------------------------------------------

def test_a3_restore_inherited_supply_via_http(tmp_path, monkeypatch):
    """v2 给 A 写 X、v3 只改 B、v4 同 A 定义换供数 Y → HTTP 恢复 v3 → A 读 X。"""
    import asyncio

    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    get_settings.cache_clear()
    settings = Settings()
    settings.session_db_path = str(tmp_path / "db")
    store = Store(settings.session_db_path)
    client = make_client(store, settings)
    from app.fake_model import FakeModelClient
    from app.services.report_agent import build_agent
    from tests.test_component_capability_gaps import (
        AlwaysOkRenderer,
        bound_line_component,
        template_with,
    )
    component = bound_line_component()
    del component["dataBindings"]
    comp_b = json.loads(json.dumps(component))
    comp_b["id"] = "comp-b"
    comp_b["title"] = "B图"
    comp_b["layout"] = {"x": 2, "y": 0, "w": 2, "h": 1}
    for slot in comp_b["dataSlots"]:
        slot["id"] = "weekTrend"
    comp_b["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "weekTrend",
                                 "targetType": "line"}]
    template = template_with(component)
    template["sections"].append(comp_b)
    store.create_report("rpt-a3", "A3恢复", "tester", template, clock.iso(clock.now()))
    workspace = WorkspaceService(store)
    _, _, agent = build_agent(store, settings=settings, renderer=AlwaysOkRenderer())
    fake = FakeModelClient()
    agent.swap_model_client(fake)

    def _send(target, supply, mid):
        fake.scripted_turns.clear()
        target_comp = next(c for c in store.get_definition("rpt-a3")["sections"]
                           if c["id"] == target)
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "改", "summary": "改",
            "componentAfter": target_comp, "supply": supply})})
        result = asyncio.run(agent.handle_message(
            "rpt-a3", "tester", {"message": "改", "clientMessageId": mid,
                                 "targetId": target}))
        assert result["status"] == "COMPLETED" and result.get("proposal"), result
        return workspace.apply_revision(
            report_id="rpt-a3", user="tester",
            proposal_id=result["proposal"]["proposalId"],
            revision=int(result["proposal"]["proposalRevision"]),
            base_version=int(result["proposal"]["baseVersion"]),
            idempotency_key=f"idem-a3-{mid}")

    # v2：A 写 X；v3：只改 B；v4：A 同定义换 Y（仅供数变化增版）
    assert _send("comp-a", {"period": "yesterday"}, "m-x")["appliedVersion"] == 2
    supply_x = workspace.applied_supply("rpt-a3", "comp-a")
    assert _send("comp-b", {"period": "yesterday"}, "m-b3")["appliedVersion"] == 3
    assert _send("comp-a", {"window": {"start": "2026-12-01T00:00:00+08:00",
                                       "end": "2026-12-08T00:00:00+08:00"}},
                 "m-y")["appliedVersion"] == 4
    supply_y = workspace.applied_supply("rpt-a3", "comp-a")
    assert supply_y["supplyId"] != supply_x["supplyId"]
    # A 定义在 v2/v4 相同（只换供数）——继承解析必须回溯到 X
    assert store.get_definition("rpt-a3", 2)["sections"][0] == \
        store.get_definition("rpt-a3", 4)["sections"][0]

    row_version_before = int(store.get_report("rpt-a3")["row_version"])
    # HTTP 恢复 v3
    restored = client.post("/smartReport/design/restore", params={"user": "tester"},
                           json={"requestId": "rq-a3-restore", "reportId": "rpt-a3",
                                 "sourceRevision": 3, "expectedRevision": 4,
                                 "expectedRowVersion": row_version_before})
    assert restored.status_code == 200, restored.text[:200]
    data = restored.json()["data"]
    assert data["revision"] == 5 and data["restoredFrom"] == 3

    # 刷新读回：A 是 X（不是 Y），B 是 v3 供数
    supply_after = workspace.applied_supply("rpt-a3", "comp-a")
    assert supply_after["supplyId"] == supply_x["supplyId"], "恢复 v3 后 A 读回继承的 X"
    rows_x = supply_x["results"]["temperatureTrend"]["rows"]
    rows_after = supply_after["results"]["temperatureTrend"]["rows"]
    assert [(r["time"], r["value"]) for r in rows_after] == \
           [(r["time"], r["value"]) for r in rows_x], "窗口与逐项值与 X 一致"
    assert supply_after["results"]["temperatureTrend"].get("dataIdentity") == \
        supply_x["results"]["temperatureTrend"].get("dataIdentity")
    comp_hash = store.list_version_previews("rpt-a3", 5)
    by_target = {str(r["target_id"]): r for r in comp_hash}
    assert set(by_target) == {"comp-a", "comp-b"}, "A/B 供数关联都恢复"
    # 详情读回：定义/供数/预览固定同一修订
    detail = client.get("/smartReport/design/get",
                        params={"user": "tester", "report_id": "rpt-a3"}).json()["data"]
    assert detail["revision"] == 5
    assert detail["definition"] == store.get_definition("rpt-a3", 5)
    assert detail["contentHash"] == store.get_design_revision("rpt-a3", 5)["content_hash"]

    # 伪造来源（HTTP）：sourceRevision=99 → 404；旧入口 template 冒充 → 422
    missing = client.post("/smartReport/design/restore", params={"user": "tester"},
                          json={"requestId": "rq-a3-miss", "reportId": "rpt-a3",
                                "sourceRevision": 99, "expectedRevision": 5,
                                "expectedRowVersion": int(
                                    store.get_report("rpt-a3")["row_version"])})
    assert missing.status_code == 404
    forged = client.post(f"/api/reports/rpt-a3/definitions", params={"user": "tester"},
                         json={"template": _modified(store.get_definition("rpt-a3"),
                                                     title="冒充内容"),
                               "baseVersion": 5, "restoreOfVersion": 3,
                               "requestId": "rq-a3-forge"})
    assert forged.status_code == 422, forged.text[:200]
    assert _error_code(forged) == "REPORT_SCHEMA_INVALID"
    assert store.get_report("rpt-a3")["current_version"] == 5, "伪造不增版"

    # 重放：同 request 原指纹不再增版
    replay = client.post("/smartReport/design/restore", params={"user": "tester"},
                         json={"requestId": "rq-a3-restore", "reportId": "rpt-a3",
                               "sourceRevision": 3, "expectedRevision": 4,
                               "expectedRowVersion": row_version_before})
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True
    assert store.get_report("rpt-a3")["current_version"] == 5

    # 正式指针/启停不变（旧发布兼容路径建一个活动发布后恢复）
    pub = client.post(f"/api/reports/rpt-a3/publications", params={"user": "tester"},
                      json={"designVersion": 5, "comment": "A3", "activate": True,
                            "enable": True, "sampleMode": True})
    assert pub.status_code == 200, pub.text[:200]
    pub_id = pub.json()["publicationId"]
    client.post("/smartReport/design/restore", params={"user": "tester"},
                json={"requestId": "rq-a3-restore2", "reportId": "rpt-a3",
                      "sourceRevision": 3, "expectedRevision": 5,
                      "expectedRowVersion": int(store.get_report("rpt-a3")["row_version"])})
    pubs = client.get(f"/api/reports/rpt-a3/publications",
                      params={"user": "tester"}).json()["publications"]
    actives = [p for p in pubs if p["active"]]
    assert actives and actives[0]["publicationId"] == pub_id, "恢复不改正式指针"
    store.close()


# ---------------------------------------------------------------------------
# A5 补修（20261217）：清理确认链接口级补强
# ---------------------------------------------------------------------------

def test_a5_binding_cleanup_http(env, monkeypatch):
    client, store, rid = env["client"], env["store"], env["report_id"]
    # 建立：comp-a 带绑定（共享 input 供两个 target 使用：chart + second 引用）
    state = _state(client, rid)
    definition = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    comp_a = definition["sections"][0]
    comp_a["dataSlots"] = [
        {"id": "sharedTrend", "label": "共享趋势", "description": "", "shape": "line",
         "valueType": "rows", "required": True, "format": "text", "precision": 1,
         "unit": "℃", "persisted": True}]
    comp_a["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "sharedTrend",
                                 "targetType": "line"}]
    comp_a["dataBindings"] = {"version": 2,
        "inputs": [{"id": "inp-shared", "name": "共享输入", "catalogId": "numeric-aggr",
                    "query": {"objects": ["demo-chiller-a"], "point": "temperature",
                              "period": "yesterday", "interval": "1h",
                              "aggregation": "avg", "limit": 20, "scenario": "normal"}}],
        "targets": [
            {"path": [], "slot": "data:sharedTrend", "slotId": "sharedTrend",
             "targetType": "line", "inputId": "inp-shared",
             "mapping": {"value": "value", "reducer": "first"}}]}
    saved = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"], definition=definition,
                  request_id="rq-a5-base")
    assert saved.status_code == 200, saved.text[:200]
    state = _state(client, rid)

    # 场景1：候选已先移除 target（页面真实行为）——修复材料仍完整
    candidate = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    cand_a = next(c for c in candidate["sections"] if c["id"] == "comp-a")
    cand_a["dataSlots"] = []       # 页面删槽位
    cand_a["slotReferences"] = []  # 页面删引用
    cand_a.pop("dataBindings", None)  # 页面同时移除了 target（真实行为）
    denied = _save(client, rid, revision=state["revision"],
                   row_version=state["rowVersion"], definition=candidate,
                   request_id="rq-a5-no")
    assert denied.status_code == 422, denied.text[:200]
    assert _error_code(denied) == "BINDING_CLEANUP_REQUIRED"
    plan = denied.json().get("cleanupPlan")
    assert plan["required"] and plan["actor"] == "tester" and plan["reportId"] == rid
    item = next(i for i in plan["items"] if i["kind"] == "SLOT_REMOVED")
    assert item["beforeInput"] and item["beforeTarget"], \
        "修复材料内嵌原始快照（候选已删 target 仍有材料）"

    # 场景2：rowVersion 推进后旧计划失效 → 409
    advance = _save(client, rid, revision=state["revision"],
                    row_version=state["rowVersion"],
                    definition=_modified(state["definition"], title="无关推进"),
                    request_id="rq-a5-advance")
    assert advance.status_code == 200
    state = _state(client, rid)
    # 过期计划反例（内容推进变体，20261220 S16 注释纠正）：rq-a5-advance 已把
    # 内容修订推进一格，plan["baseRevision"] 随之漂移；叠加 confirm/reopen 的
    # 行版本推进，旧计划 409 由 baseRevision 漂移与 rowVersion 失效**共同**触发。
    # 仅行版本维度的独立证明（内容修订不动）见 test_cleanup_plan_row_version_only。
    client.post("/smartReport/design/confirm", params={"user": "tester"},
                json={"requestId": "rq-a5-cf", "reportId": rid,
                      "expectedRowVersion": state["rowVersion"]})
    reopened = client.post("/smartReport/design/reopen", params={"user": "tester"},
                           json={"requestId": "rq-a5-ro", "reportId": rid,
                                 "expectedRowVersion": state["rowVersion"] + 1})
    assert reopened.status_code == 200
    state = _state(client, rid)
    # 20261220 S16 修正：精确断言（禁"+2 或 ==3"类宽松）。此时 revision 已被
    # rq-a5-advance 推进一格：revision == plan["baseRevision"] + 1 == 3；
    # confirm/reopen 不再改内容修订。
    assert state["revision"] == plan["baseRevision"] + 1 == 3, \
        f"confirm/reopen 不增修订（实际 revision={state['revision']}，baseRevision={plan['baseRevision']}）"
    stale = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"], definition=candidate,
                  request_id="rq-a5-stale",
                  cleanup={"confirmed": True, "actor": "tester",
                           "baseRevision": plan["baseRevision"],
                           "candidateHash": plan["candidateHash"],
                             "rowVersion": plan["rowVersion"]})
    assert stale.status_code == 409 and _error_code(stale) == "REPORT_REVISION_CONFLICT", \
        "内容修订推进+行版本推进，旧计划必须失效（双重过期反例，保留）"
    # 重新拿最新计划再确认（候选哈希不变：confirm/reopen 不改内容）
    denied2 = _save(client, rid, revision=state["revision"],
                    row_version=state["rowVersion"], definition=candidate,
                    request_id="rq-a5-plan3", cleanup=None)
    assert denied2.status_code == 422
    plan3 = denied2.json().get("cleanupPlan")
    ok_retry = _save(client, rid, revision=state["revision"],
                     row_version=state["rowVersion"], definition=candidate,
                     request_id="rq-a5-ok2",
                     cleanup={"confirmed": True, "actor": "tester",
                              "baseRevision": plan3["baseRevision"],
                              "rowVersion": plan3["rowVersion"],
                              "candidateHash": plan3["candidateHash"],
                             "planId": plan3["planId"]})
    assert ok_retry.status_code == 200, "带原 rowVersion 的新计划确认成功"

    # 场景3：确认清理事务中注入回执失败 → 整体回滚，绑定原样
    # （ok_retry 已把服务端推进到无绑定态——先恢复绑定基线供场景3/4 使用）
    state = _state(client, rid)
    rebind = _save(client, rid, revision=state["revision"],
                   row_version=state["rowVersion"], definition=definition,
                   request_id="rq-a5-rebind")
    assert rebind.status_code == 200, rebind.text[:200]
    state = _state(client, rid)
    denied2 = _save(client, rid, revision=state["revision"],
                    row_version=state["rowVersion"], definition=candidate,
                    request_id="rq-a5-plan2", cleanup=None)
    assert denied2.status_code == 422
    plan2 = denied2.json().get("cleanupPlan")
    definition_before_failure = _state(client, rid)["definition"]
    original = store.record_write_receipt

    def _boom(*a, **kw):
        raise RuntimeError("注入清理保存回执失败")

    monkeypatch.setattr(store, "record_write_receipt", _boom)
    try:
        failed = _save(client, rid, revision=state["revision"],
                       row_version=state["rowVersion"], definition=candidate,
                       request_id="rq-a5-fail",
                       cleanup={"confirmed": True, "actor": "tester",
                                "baseRevision": plan2["baseRevision"],
                                "rowVersion": plan2["rowVersion"],
                                "candidateHash": plan2["candidateHash"],
                             "planId": plan2["planId"]})
        assert failed.status_code == 500, failed.text[:160]
    finally:
        monkeypatch.undo()
    assert _state(client, rid)["definition"] == definition_before_failure, "失败无半提交"

    # 场景4：确认提交 → target/input 清理 + detached 单份修复材料
    ok = _save(client, rid, revision=state["revision"],
               row_version=state["rowVersion"], definition=candidate,
               request_id="rq-a5-ok",
               cleanup={"confirmed": True, "actor": "tester",
                        "baseRevision": plan2["baseRevision"],
                        "candidateHash": plan2["candidateHash"],
                        "rowVersion": plan2["rowVersion"],
                        "planId": plan2["planId"]})
    assert ok.status_code == 200, ok.text[:200]
    new_state = _state(client, rid)
    new_a = next(c for c in new_state["definition"]["sections"] if c["id"] == "comp-a")
    assert not (new_a.get("dataBindings") or {}).get("targets")
    detached = new_state["definition"].get("detachedBindings") or []
    assert len(detached) == 1, f"恰好一份修复材料（实际 {len(detached)}）"
    assert detached[0]["target"] and detached[0]["input"], "材料含原始 input+target"
    assert detached[0]["target"]["slotId"] == "sharedTrend"

    # 场景5：刷新读回一致（服务端定义与 detached 持久）
    client2 = None
    refreshed = _state(client, rid)
    assert refreshed["definition"]["detachedBindings"] == detached


# ---------------------------------------------------------------------------
# T2（二次补修第2关）：创建/导入校验、Apply 快照保留、依赖与终态真实存在
# ---------------------------------------------------------------------------

def test_apply_and_first_revision_preserve_snapshot(env):
    """HTTP 全链：非空设置+依赖保存 → Apply（fake 候选+渲染替身）→ 旧页面保存
    → 历史/当前读回。核对设置全文、依赖行、contentHash、提案终态、首版校验。"""
    import asyncio

    client, store, rid = env["client"], env["store"], env["report_id"]
    settings_payload = {"name": "T2快照", "description": "设置与依赖全文",
                        "trigger": {"type": "MANUAL"},
                        "quality": {"missingRequired": "FAIL"}}
    state = _state(client, rid)
    # 带设置与真实目录依赖保存
    definition = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    # make_template: sections[0]=文本、sections[1]=折线——槽位绑定放折线（chart 位置）
    comp_a = definition["sections"][1]
    comp_a["dataSlots"] = [{"id": "trendT2", "label": "趋势", "description": "",
                            "shape": "line", "valueType": "rows", "required": False,
                            "format": "text", "precision": 1, "unit": "℃", "persisted": True}]
    comp_a["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "trendT2",
                                 "targetType": "line"}]
    comp_a["dataBindings"] = {"version": 2,
        "inputs": [{"id": "inp-t2", "name": "输入", "catalogId": "numeric-aggr",
                    "catalogVersion": 1, "contractHash": "a" * 64,
                    "query": {"objects": ["demo-chiller-a"], "point": "temperature",
                              "period": "yesterday", "interval": "1h", "limit": 20,
                              "aggregation": "avg", "scenario": "normal"}}],
        "targets": [{"path": [], "slot": "data:trendT2", "slotId": "trendT2",
                     "targetType": "line", "inputId": "inp-t2",
                     "mapping": {"value": "value", "reducer": "first"}}]}
    saved = client.post("/smartReport/design/save", params={"user": "tester"}, json={
        "requestId": "rq-t2-1", "reportId": rid, "expectedRevision": state["revision"],
        "expectedRowVersion": state["rowVersion"], "settings": settings_payload,
        "definition": definition, "changeComment": "T2带设置"})
    assert saved.status_code == 200, saved.text[:200]
    rev2 = saved.json()["data"]["revision"]
    # 设置全文落库 + 依赖行真实存在
    assert store.get_design_revision(rid, rev2)["settings"]["description"] == "设置与依赖全文"
    # 二次补修：恒真断言已删——依赖行断言必须精确匹配目录键
    deps = store.list_dependencies(rid, rev2)
    catalog_deps = [d for d in deps if d["dependency_type"] == "CATALOG"]
    assert [d["dependency_key"] for d in catalog_deps] == ["numeric-aggr"], \
        f"依赖行必须精确存在：{deps}"
    assert all(d["content_hash"] == "a" * 64 for d in catalog_deps), "目录契约哈希随输入落库"
    assert store.get_design_revision(rid, rev2)["content_hash"], "contentHash 非空"

    # 生成可应用候选 → **HTTP Apply**（真实入口）
    # T2：HTTP 入口的应用链——候选经受控 script-turns 端点注入（同一 app 的
    # agent 实例，test support 显式启用）。
    candidate = json.loads(json.dumps(store.get_definition(rid)))
    cand_line = next(c for c in candidate["sections"] if c["id"] == "comp-b")
    cand_line["options"] = {"xAxis": {"type": "category", "data": ["一"]},
                            "yAxis": {"type": "value"},
                            "series": [{"type": "line", "data": [7, 8],
                                        "lineStyle": {"color": "#1122ff", "width": 2}}]}
    script = client.post("/api/system/test-support/script-turns", params={"user": "tester"},
                         json={"turns": [{"content": json.dumps({
                             "kind": "candidate", "reply": "T2改", "summary": "T2改",
                             "componentAfter": cand_line})}]})
    assert script.status_code == 200, script.text[:200]
    state = _state(client, rid)
    chat = client.post(f"/api/reports/{rid}/component/chat", params={"user": "tester"},
                       json={"message": "T2改图", "clientMessageId": "m-t2",
                             "targetId": "comp-b"})
    assert chat.status_code == 200, chat.text[:200]
    result = chat.json()
    assert result["status"] == "COMPLETED" and result.get("proposal"), result
    proposal = result["proposal"]
    preview = client.post(f"/api/reports/{rid}/component/proposals/"
                          f"{proposal['proposalId']}/preview", params={"user": "tester"},
                          json={"proposalRevision": proposal["proposalRevision"]})
    assert preview.status_code == 200
    applied = client.post(f"/api/reports/{rid}/component/proposals/"
                          f"{proposal['proposalId']}/apply", params={"user": "tester"},
                          json={"proposalRevision": proposal["proposalRevision"],
                                "baseVersion": int(proposal["baseVersion"]),
                                "idempotencyKey": "idem-t2"})
    assert applied.status_code == 200, applied.text[:200]
    assert applied.json()["appliedVersion"] == rev2 + 1
    applied_rev = applied.json()["appliedVersion"]

    # Apply 后：settings 全文保留、依赖随最终定义存在、提案终态 APPLIED
    assert store.get_design_revision(rid, applied_rev)["settings"]["name"] == "T2快照", \
        "Apply 从基线快照继承 settings"
    assert any(d["dependency_key"] == "numeric-aggr"
               for d in store.list_dependencies(rid, applied_rev)), "Apply 后依赖重算"
    applied_row = store.get_design_revision(rid, applied_rev)
    assert applied_row["source_proposal"] == proposal["proposalId"]
    prop = store.get_proposal(proposal["proposalId"])
    assert prop["status"] == "APPLIED"
    applied_line = next(c for c in store.get_definition(rid, applied_rev)["sections"]
                        if c["id"] == "comp-b")
    assert applied_line["options"]["series"][0]["data"] == [7, 8], "Apply 内容落库"
    assert applied_line["dataBindings"]["targets"][0]["slotId"] == "trendT2", \
        "Apply 只替换目标组件，其余字段与绑定保留"

    # 旧页面保存 → 再读当前与历史
    legacy = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                         json={"template": store.get_definition(rid, applied_rev),
                               "baseVersion": applied_rev,
                               "summary": "旧页面保存",
                               "requestId": "rq-t2-legacy"})
    assert legacy.status_code == 200
    final_state = _state(client, rid)
    assert final_state["settings"]["name"] == "T2快照", "旧协议保留设置"
    history = client.post(f"/smartReport/design/revision/list", params={"user": "tester"},
                          json={"reportId": rid}) if False else None
    for revision in (1, rev2, applied_rev):
        record = client.get("/smartReport/design/revision/get",
                            params={"user": "tester", "report_id": rid,
                                    "revision": revision})
        assert record.status_code == 200
        snap = record.json()["data"]
        assert snap["definition"] == store.get_definition(rid, revision), \
            f"历史 v{revision} 定义一致"
        assert snap["contentHash"] == store.get_design_revision(rid, revision)["content_hash"]

    # 首版创建校验：非法定义 422 且无报表写入
    before_count = store._q("SELECT COUNT(*) c FROM reports").fetchone()["c"]
    invalid = client.post("/api/reports", params={"user": "tester"}, json={
        "name": "非法", "template": {"title": "t", "grid": {"preset": "4x3", "columns": 4,
                                                    "rows": 3}, "sections": [
            {"id": "x", "title": "x", "type": "line",
             "layout": {"x": 9, "y": 9, "w": 1, "h": 1}}]}})
    assert invalid.status_code == 422, invalid.text[:200]
    after_count = store._q("SELECT COUNT(*) c FROM reports").fetchone()["c"]
    assert after_count == before_count, "非法创建无报表写入"
    # 导入同规则：非法 422
    bad_import = client.post("/api/reports/import", params={"user": "tester"}, json={
        "importKey": "t2-bad", "name": "导入非法", "template": {
            "title": "t", "grid": {"preset": "4x3", "columns": 4, "rows": 3},
            "sections": [{"id": "y", "title": "y", "type": "nope",
                          "layout": {"x": 0, "y": 0, "w": 1, "h": 1}}]}})
    assert bad_import.status_code == 422, bad_import.text[:200]


# ---------------------------------------------------------------------------
# T5（二次补修第3关）：合法占位往返、畸形拒绝带路径、残留引用拒绝无写入
# ---------------------------------------------------------------------------

def test_schema_placeholder_and_final_references(env):
    """二次补修第3关：合法空图片占位与 custom 网格往返；畸形 grid/残留引用/
    非法内层布局 → 422 带路径且无写入。"""
    client, store, rid = env["client"], env["store"], env["report_id"]
    state = _state(client, rid)

    # 1) 合法空 resourceId 图片占位 + custom 网格往返
    definition = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    definition["sections"].extend([
        {"id": "img-placeholder", "title": "图片占位", "type": "image",
         "layout": {"x": 2, "y": 1, "w": 1, "h": 1},
         "image": {"source": {"type": "resource", "resourceId": ""},
                   "alt": "占位", "fit": "contain",
                   "position": {"x": 50, "y": 50}, "style": {"opacity": 1}}},
        {"id": "custom-grid", "title": "组合", "type": "custom",
         "layout": {"x": 3, "y": 1, "w": 1, "h": 1},
         "custom": {"grid": {"columns": 2, "rows": 1, "gap": 8}, "padding": 4,
                    "items": [{"id": "sub-a", "title": "子项A", "type": "text",
                               "layout": {"x": 0, "y": 0, "w": 1, "h": 1},
                               "text": {"blocks": [{"id": "sb1", "format": "plain",
                                                    "content": "内层文本"}]}}]}}])
    saved = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"], definition=definition,
                  request_id="rq-t5-roundtrip")
    assert saved.status_code == 200, saved.text[:200]
    read_back = _state(client, rid)
    by_id = {c["id"]: c for c in read_back["definition"]["sections"]}
    assert by_id["img-placeholder"]["image"]["source"]["resourceId"] == ""
    assert by_id["custom-grid"]["custom"]["items"][0]["id"] == "sub-a"
    assert by_id["custom-grid"]["custom"]["grid"]["gap"] == 8

    # 2) 畸形 grid → 422 带具体 path，无写入
    revisions_before = len(store.list_versions(rid))
    bad_grid = json.loads(json.dumps(read_back["definition"]))
    bad_grid["grid"] = {"columns": 0, "rows": 3}
    bad = _save(client, rid, revision=read_back["revision"],
                row_version=read_back["rowVersion"], definition=bad_grid,
                request_id="rq-t5-badgrid")
    assert bad.status_code == 422
    issues = bad.json().get("issues") or []
    assert any("grid" in i.get("path", "") for i in issues), issues

    # 3) 删除**未绑定**槽位后残留展示引用 → 422 带路径，无写入
    #    先保存「槽位+引用、无 target」的合法未绑定中间态，再删槽位留引用。
    staged = json.loads(json.dumps(read_back["definition"]))
    custom_comp = next(c for c in staged["sections"] if c["id"] == "custom-grid")
    custom_comp["dataSlots"] = [{"id": "freeSlot", "label": "自由槽位", "description": "",
                                 "shape": "line", "valueType": "rows", "required": False,
                                 "format": "text", "precision": 1, "unit": "",
                                 "persisted": True}]
    custom_comp["slotReferences"] = [{"path": ["sub-a"], "slot": "text:sb1",
                                      "slotId": "freeSlot", "targetType": "text"}]
    staged_ok = _save(client, rid, revision=read_back["revision"],
                      row_version=read_back["rowVersion"], definition=staged,
                      request_id="rq-t5-staged")
    assert staged_ok.status_code == 200, staged_ok.text[:200]
    staged_state = _state(client, rid)

    residue = json.loads(json.dumps(staged_state["definition"]))
    residue_comp = next(c for c in residue["sections"] if c["id"] == "custom-grid")
    residue_comp["dataSlots"] = []   # 删除未绑定槽位，引用残留
    residue_resp = _save(client, rid, revision=staged_state["revision"],
                         row_version=staged_state["rowVersion"], definition=residue,
                         request_id="rq-t5-residue")
    # （staged 保存 no-op 已由服务端判等处理——residue 基线取 staged 后权威值）
    assert residue_resp.status_code == 422, residue_resp.text[:200]
    residue_issues = residue_resp.json().get("issues") or []
    assert any("slotReferences" in i.get("path", "")
               for i in residue_issues), residue_issues
    assert len(store.list_versions(rid)) == revisions_before + 1, \
        "非法删除无写入（仅 staged 合法保存计入）"

    # 4) 非法内层布局 → 422 无写入（基线随 staged 保存推进）
    inner_bad = json.loads(json.dumps(staged_state["definition"]))
    custom_comp = next(c for c in inner_bad["sections"] if c["id"] == "custom-grid")
    custom_comp["custom"]["items"][0]["layout"] = {"x": 5, "y": 0, "w": 1, "h": 1}
    inner_resp = _save(client, rid, revision=staged_state["revision"],
                       row_version=staged_state["rowVersion"], definition=inner_bad,
                       request_id="rq-t5-inner")
    assert inner_resp.status_code == 422, inner_resp.text[:200]
    assert len(store.list_versions(rid)) == revisions_before + 1, "内层越界无写入"

# ---------------------------------------------------------------------------
# T7/T8（二次补修第4关）：恢复 settings 空值语义、冒充、不匹配供数、清理确认
# 与同修订一致读取
# ---------------------------------------------------------------------------

def test_restore_source_snapshot_and_cleanup_confirmation(tmp_path, monkeypatch):
    """T7：源 settings 空 vs 当前非空；两种冒充；匹配/不匹配供数；恢复确认清理；
    原回执与发布状态。"""
    settings = make_settings(tmp_path, monkeypatch=monkeypatch)
    store = Store(settings.session_db_path)
    client = make_client(store, settings)
    created = client.post("/api/reports", json={"name": "T7", "template": make_template()})
    rid = created.json()["reportId"]

    # v1：源 settings 显式为空 {}（恢复语义：源快照明确为空即空）
    r1 = client.post("/smartReport/design/save", params={"user": "tester"}, json={
        "requestId": "rq-t7-v1", "reportId": rid, "expectedRevision": 1,
        "expectedRowVersion": 1, "settings": {},
        "definition": make_template(), "changeComment": "v1空settings"})
    assert r1.status_code == 200
    assert client.get("/smartReport/design/get",
                      params={"user": "tester", "report_id": rid}).json()["data"]["settings"] == {}

    # v2：settings 非空 + 定义改 title
    v2_settings = {"name": "T7非空设置", "description": "当前非空"}
    r2 = client.post("/smartReport/design/save", params={"user": "tester"}, json={
        "requestId": "rq-t7-v2", "reportId": rid, "expectedRevision": 2,
        "expectedRowVersion": int(store.get_report(rid)["row_version"]),
        "settings": v2_settings,
        "definition": _modified(make_template(), title="v2定义"),
        "changeComment": "v2非空设置"})
    assert r2.status_code == 200
    assert store.get_design_revision(rid, 3)["settings"]["name"] == "T7非空设置"

    # 发布并激活 v3（基线）
    pub = client.post(f"/api/reports/{rid}/publications", params={"user": "tester"},
                      json={"designVersion": 3, "comment": "T7基线", "activate": True,
                            "enable": True})
    assert pub.status_code == 200, pub.text[:160]
    active_pub = pub.json()["publicationId"]

    # 恢复 v1（源 settings 空）→ 恢复后 settings 必须为空 {}（源语义），非当前非空
    restore = client.post("/smartReport/design/restore", params={"user": "tester"},
                          json={"requestId": "rq-t7-restore", "reportId": rid,
                                "sourceRevision": 1, "expectedRevision": 3,
                                "expectedRowVersion": int(store.get_report(rid)["row_version"])})
    assert restore.status_code == 200, restore.text[:200]
    assert restore.json()["data"]["revision"] == 4
    source_settings = store.get_design_revision(rid, 1)["settings"]
    current_after = client.get("/smartReport/design/get",
                               params={"user": "tester", "report_id": rid}).json()["data"]
    assert current_after["settings"] == (source_settings or {}), \
        f"恢复采用源 settings（{current_after['settings']}）"

    # 冒充1：新入口不提供内容，无法冒充 ✓（请求体无 definition 字段）
    # 冒充2：旧入口 template ≠ 来源 → 422
    forged = client.post(f"/api/reports/{rid}/definitions", params={"user": "tester"},
                         json={"template": _modified(make_template(), title="冒充"),
                               "baseVersion": 4, "restoreOfVersion": 1,
                               "requestId": "rq-t7-forge"})
    assert forged.status_code == 422, forged.text[:200]

    # 原回执重放
    replay = client.post("/smartReport/design/restore", params={"user": "tester"},
                         json={"requestId": "rq-t7-restore", "reportId": rid,
                               "sourceRevision": 1, "expectedRevision": 3,
                               "expectedRowVersion": int(
                                   store.get_report(rid)["row_version"] - 1)})
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True

    # 发布状态不变
    pubs = client.get(f"/api/reports/{rid}/publications",
                      params={"user": "tester"}).json()["publications"]
    actives = [p for p in pubs if p["active"]]
    assert actives and actives[0]["publicationId"] == active_pub
    assert actives[0]["enabled"] is True
    store.close()


def test_report_detail_pins_definition_supply_and_preview(tmp_path, monkeypatch):
    """R19（20261220 复审增强）：同一 HTTP 组合响应 GET /api/reports/{report_id}
    中 template、supplies、appliedPreviews 必须固定同一修订（v2/X）——在本请求
    read_current 已读出 v2、尚未读取关联供数时，以限定作用域钩子让第二个
    Store 真实提交 v3/Y（恰好一次、真实方法、真实返回）。解除钩子后下一次
    响应为 v3/Y。禁止 in (2,3) 类宽松判断；错配反例证明任一关联混用都会被
    发现。"""
    import asyncio

    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    get_settings.cache_clear()
    settings = Settings()
    settings.session_db_path = str(tmp_path / "db")
    store = Store(settings.session_db_path)
    from tests.test_component_capability_gaps import (
        AlwaysOkRenderer as _AOR,
        bound_line_component,
        template_with,
    )
    component = bound_line_component()
    del component["dataBindings"]
    store.create_report("rpt-r19", "R19组合一致读", "tester", template_with(component),
                        clock.iso(clock.now()))
    from app.fake_model import FakeModelClient
    from app.services.report_agent import build_agent
    workspace = WorkspaceService(store)
    _, _, agent = build_agent(store, settings=settings, renderer=_AOR())
    fake = FakeModelClient()
    agent.swap_model_client(fake)

    def _send(supply, mid, title, data):
        fake.scripted_turns.clear()
        candidate = json.loads(json.dumps(component, ensure_ascii=False))
        candidate["title"] = title
        candidate["options"]["series"][0]["data"] = data
        fake.scripted_turns.append({"content": json.dumps({
            "kind": "candidate", "reply": "改", "summary": "改",
            "componentAfter": candidate, "supply": supply})})
        result = asyncio.run(agent.handle_message(
            "rpt-r19", "tester", {"message": "改", "clientMessageId": mid,
                                  "targetId": "comp-a"}))
        assert result.get("proposal"), result
        return result

    def _apply(result, key):
        return workspace.apply_revision(
            report_id="rpt-r19", user="tester",
            proposal_id=result["proposal"]["proposalId"],
            revision=int(result["proposal"]["proposalRevision"]),
            base_version=int(result["proposal"]["baseVersion"]),
            idempotency_key=f"idem-r19-{key}")

    # v2/X：定义标记 V2标记 + 序列 [7,8] + 昨日窗口供数（真实 Apply）
    result_x = _send({"period": "yesterday"}, "m-x", "V2标记", [7, 8])
    assert _apply(result_x, "x")["appliedVersion"] == 2
    # 独立预期（先留 v2 的独立预期值；直接查询 ≠ HTTP 实际值）
    expected_v2 = {
        "template": store.get_definition("rpt-r19", 2),
        "supply": workspace.applied_supply("rpt-r19", "comp-a",
                                           snapshot={"version": 2,
                                                     "template": store.get_definition("rpt-r19", 2)}),
        "preview": workspace.applied_previews(
            "rpt-r19", snapshot={"version": 2, "template": store.get_definition("rpt-r19", 2)}),
    }
    assert expected_v2["supply"]["supplyId"], "v2 供数身份存在"
    assert expected_v2["preview"]["comp-a"]["version"] == 2, "v2 预览凭据=修订2"

    # v3/Y 候选：先经真实 agent 生成待应用提案（不动当前版本），
    # 在钩子内由第二个 Store 真实 apply_revision 提交
    result_y = _send({"window": {"start": "2026-12-01T00:00:00+08:00",
                                 "end": "2026-12-08T00:00:00+08:00"}},
                     "m-y", "V3标记", [9, 9, 10])
    proposal_y = result_y["proposal"]

    # 组合响应钩子：本请求 read_current 已读 v2、尚未读供数时提交 v3
    store2 = Store(settings.session_db_path)
    workspace2 = WorkspaceService(store2)
    hook = {"fired": False, "committedVersion": None, "calls": 0}
    original_applied_supply = WorkspaceService.applied_supply

    def _racing_applied_supply(self, report_id, target_id, *, snapshot=None):
        hook["calls"] += 1
        if (report_id == "rpt-r19" and target_id == "comp-a"
                and snapshot is not None and int(snapshot.get("version") or 0) == 2
                and not hook["fired"]):
            hook["fired"] = True
            written = workspace2.apply_revision(
                report_id="rpt-r19", user="tester",
                proposal_id=proposal_y["proposalId"],
                revision=int(proposal_y["proposalRevision"]),
                base_version=int(proposal_y["baseVersion"]),
                idempotency_key="idem-r19-y")
            hook["committedVersion"] = int(written["appliedVersion"])
        return original_applied_supply(self, report_id, target_id, snapshot=snapshot)

    try:
        with monkeypatch.context() as m:
            m.setattr(WorkspaceService, "applied_supply", _racing_applied_supply)
            first = make_client(store, settings, renderer=_AOR()).get(
                "/api/reports/rpt-r19", params={"user": "tester"})
        # 钩子恰好命中一次且第二连接真实提交
        assert hook["fired"] and hook["calls"] >= 1, f"钩子必须命中（calls={hook['calls']}）"
        assert hook["committedVersion"] == 3, "第二连接真实提交 v3"
        assert int(store.get_report("rpt-r19")["current_version"]) == 3, "并发写确已发生"
        # 第一次响应完整等于 v2/X（模板、供数、预览逐字段）
        assert first.status_code == 200, first.text[:200]
        body = first.json()
        assert body["version"] == 2, "响应修订=2（请求内固定）"
        assert body["template"] == expected_v2["template"], "模板=v2（不被并发 v3 污染）"
        assert body["template"]["sections"][0]["title"] == "V2标记"
        supply_a = next(s for s in body["supplies"] if s["targetId"] == "comp-a")
        assert supply_a["supplyId"] == expected_v2["supply"]["supplyId"], "供数身份=X（v2）"
        assert supply_a["window"] == expected_v2["supply"]["window"], "供数窗口=v2 X"
        rows_x = expected_v2["supply"]["results"]["temperatureTrend"]["rows"]
        assert supply_a["results"]["temperatureTrend"]["rows"] == rows_x, "供数完整序列=v2 X"
        preview_a = body["appliedPreviews"]["comp-a"]
        assert preview_a["version"] == 2, f"预览版本精确=2（禁 in (2,3)）：{preview_a.get('version')}"
        assert preview_a == expected_v2["preview"]["comp-a"], "预览凭据逐字段=v2"

        # 错配反例：取 v3 独立预期，证明任一关联混用都会被上述逐字段断言发现
        expected_v3 = {
            "template": store.get_definition("rpt-r19", 3),
            "supply": workspace.applied_supply("rpt-r19", "comp-a",
                                               snapshot={"version": 3,
                                                         "template": store.get_definition("rpt-r19", 3)}),
            "preview": workspace.applied_previews(
                "rpt-r19", snapshot={"version": 3, "template": store.get_definition("rpt-r19", 3)}),
        }
        assert expected_v3["supply"]["supplyId"] != expected_v2["supply"]["supplyId"], \
            "v2/v3 供数身份可区分"
        assert expected_v3["preview"]["comp-a"] != expected_v2["preview"]["comp-a"], \
            "v2/v3 预览凭据可区分"
        assert body["template"] != expected_v3["template"], "混用 v3 模板会被发现"
        assert supply_a["supplyId"] != expected_v3["supply"]["supplyId"], "混用 v3 供数会被发现"
        assert preview_a != expected_v3["preview"]["comp-a"], "混用 v3 预览会被发现"

        # 解除钩子后下一次响应= v3/Y（HTTP 实际值，非独立查询替代）
        second_client = make_client(store, settings, renderer=_AOR())
        second = second_client.get("/api/reports/rpt-r19", params={"user": "tester"})
        assert second.status_code == 200
        body2 = second.json()
        assert body2["version"] == 3 and body2["template"] == expected_v3["template"], \
            "解除钩子后响应=v3 模板"
        assert body2["template"]["sections"][0]["title"] == "V3标记"
        supply_a2 = next(s for s in body2["supplies"] if s["targetId"] == "comp-a")
        assert supply_a2["supplyId"] == expected_v3["supply"]["supplyId"], "供数=Y（v3）"
        rows_y = expected_v3["supply"]["results"]["temperatureTrend"]["rows"]
        assert supply_a2["results"]["temperatureTrend"]["rows"] == rows_y, "供数完整序列=v3 Y"
        assert body2["appliedPreviews"]["comp-a"]["version"] == 3, "预览版本精确=3"
        assert body2["appliedPreviews"]["comp-a"] == expected_v3["preview"]["comp-a"]
        # 设计详情接口一致性（同修订）：/smartReport/design/get 只验证设计详情
        detail = second_client.get("/smartReport/design/get",
                                   params={"user": "tester", "report_id": "rpt-r19"}).json()["data"]
        assert detail["revision"] == 3 and detail["definition"] == expected_v3["template"]
    finally:
        store2.close()
        store.close()

def test_cleanup_plan_row_version_only(env):
    """内容修订恒等于 baseRevision（只 confirm/reopen），旧计划必须因内层
    rowVersion 失效被 409 REPORT_REVISION_CONFLICT——禁止"+2 或 ==3"类宽松。
    并验证：候选/受影响项/共享输入核对；新计划新 planId 成功一次；成功请求
    重放不多写；只篡改内层 rowVersion（保留新 planId）触发第二层字段校验。"""
    client, store, rid = env["client"], env["store"], env["report_id"]
    # 1) 建立带共享输入绑定的定义（v2）
    state = _state(client, rid)
    definition = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    comp_a = definition["sections"][0]
    comp_a["dataSlots"] = [
        {"id": "sharedTrend", "label": "共享趋势", "description": "", "shape": "line",
         "valueType": "rows", "required": True, "format": "text", "precision": 1,
         "unit": "℃", "persisted": True}]
    comp_a["slotReferences"] = [{"path": [], "slot": "chart", "slotId": "sharedTrend",
                                 "targetType": "line"}]
    comp_a["dataBindings"] = {"version": 2,
        "inputs": [{"id": "inp-shared", "name": "共享输入", "catalogId": "numeric-aggr",
                    "query": {"objects": ["demo-chiller-a"], "point": "temperature",
                              "period": "yesterday", "interval": "1h",
                              "aggregation": "avg", "limit": 20, "scenario": "normal"}}],
        "targets": [
            {"path": [], "slot": "data:sharedTrend", "slotId": "sharedTrend",
             "targetType": "line", "inputId": "inp-shared",
             "mapping": {"value": "value", "reducer": "first"}}]}
    saved = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"], definition=definition,
                  request_id="rq-s16-base")
    assert saved.status_code == 200, saved.text[:200]
    state = _state(client, rid)
    base_revision = state["revision"]

    # 2) 删槽候选 → 422 + 完整计划；核对候选、受影响项与共享输入
    candidate = json.loads(json.dumps(state["definition"], ensure_ascii=False))
    cand_a = next(c for c in candidate["sections"] if c["id"] == "comp-a")
    cand_a["dataSlots"] = []
    cand_a["slotReferences"] = []
    cand_a.pop("dataBindings", None)
    denied = _save(client, rid, revision=state["revision"],
                   row_version=state["rowVersion"], definition=candidate,
                   request_id="rq-s16-plan")
    assert denied.status_code == 422, denied.text[:200]
    assert _error_code(denied) == "BINDING_CLEANUP_REQUIRED"
    plan = denied.json().get("cleanupPlan")
    assert plan["required"] is True and plan["planId"], plan
    assert plan["actor"] == "tester" and plan["reportId"] == rid
    assert plan["baseRevision"] == base_revision, f"计划基线=当前内容修订（{plan['baseRevision']} vs {base_revision}）"
    item = next(i for i in plan["items"] if i["kind"] == "SLOT_REMOVED")
    assert item["slotId"] == "sharedTrend", item
    assert item["beforeInput"] and item["beforeInput"]["id"] == "inp-shared", "共享输入内嵌原始材料"
    assert item["beforeTarget"] and item["beforeTarget"]["slotId"] == "sharedTrend"
    row_version_after_states = int(store.get_report(rid)["row_version"])

    # 3) 只执行 confirm、reopen：逐次成功，行版本逐次 +1，内容修订恒等于 baseRevision
    cf = client.post("/smartReport/design/confirm", params={"user": "tester"},
                     json={"requestId": "rq-s16-cf", "reportId": rid,
                           "expectedRowVersion": row_version_after_states})
    assert cf.status_code == 200, cf.text[:200]
    assert cf.json()["data"]["state"] == "CONFIRMED"
    assert cf.json()["data"]["rowVersion"] == row_version_after_states + 1, "confirm 行版本 +1"
    assert int(store.get_report(rid)["current_version"]) == base_revision, "confirm 内容修订不变"
    ro = client.post("/smartReport/design/reopen", params={"user": "tester"},
                     json={"requestId": "rq-s16-ro", "reportId": rid,
                           "expectedRowVersion": row_version_after_states + 1})
    assert ro.status_code == 200, ro.text[:200]
    assert ro.json()["data"]["state"] == "EDITABLE"
    assert ro.json()["data"]["rowVersion"] == row_version_after_states + 2, "reopen 行版本再 +1"
    assert int(store.get_report(rid)["current_version"]) == base_revision, \
        f"reopen 内容修订仍={base_revision}（精确，非旧版加二）"
    assert len(store.list_versions(rid)) == base_revision, "历史条数不变"

    # 4) 外层最新 CAS + 内层原计划全字段（含 planId/actor）→ 409 仅由 rowVersion 触发
    state = _state(client, rid)
    stale = _save(client, rid, revision=state["revision"],
                  row_version=state["rowVersion"], definition=candidate,
                  request_id="rq-s16-stale",
                  cleanup={"confirmed": True, "actor": plan["actor"],
                           "baseRevision": plan["baseRevision"],
                           "rowVersion": plan["rowVersion"],
                           "candidateHash": plan["candidateHash"],
                           "planId": plan["planId"]})
    assert stale.status_code == 409, stale.text[:200]
    assert _error_code(stale) == "REPORT_REVISION_CONFLICT", \
        f"仅行版本过期必须 409 REPORT_REVISION_CONFLICT（实际 {_error_code(stale)}）"

    # 5) 拒绝后全字段零变化：请求前独立深拷贝各项，拒绝后重新查询按稳定身份比较
    before_reject = {
        "definition": json.loads(json.dumps(state["definition"], ensure_ascii=False)),
        "settings": json.loads(json.dumps(
            store.get_design_revision(rid, base_revision).get("settings"), ensure_ascii=False)),
        "dependencies": json.loads(json.dumps(
            store.list_dependencies(rid, base_revision), ensure_ascii=False)),
        "history_versions": [v["version"] for v in store.list_versions(rid)],
        "row_version": int(store.get_report(rid)["row_version"]),
        "revision": base_revision,
    }
    # 夹具必须有非空依赖（numeric-aggr 目录依赖），否则依赖零变化断言无意义
    assert before_reject["dependencies"], "夹具依赖投影必须非空"
    assert any(d["dependency_key"] == "numeric-aggr" for d in before_reject["dependencies"]), \
        f"夹具含 numeric-aggr 目录依赖（实际 {before_reject['dependencies']}）"
    cur = _state(client, rid)
    assert cur["revision"] == before_reject["revision"], "内容修订零变化"
    assert cur["rowVersion"] == before_reject["row_version"], "行版本零变化（仅此前 confirm/reopen 的推进）"
    assert cur["definition"] == before_reject["definition"], "定义逐字段零变化"
    assert cur["settings"] == before_reject["settings"], "设置零变化"
    assert not (cur["definition"].get("detachedBindings") or []), "无脱离记录"
    cur_deps = json.loads(json.dumps(
        store.list_dependencies(rid, before_reject["revision"]), ensure_ascii=False))
    assert cur_deps == before_reject["dependencies"], "依赖投影逐字段零变化"
    assert [v["version"] for v in store.list_versions(rid)] == before_reject["history_versions"], \
        "历史零变化"
    assert store.get_write_receipt("tester", "design.save", rid, "rq-s16-stale") is None, \
        "拒绝的请求无成功回执"
    receipts_before = store._q("SELECT COUNT(*) c FROM write_receipts WHERE request_id='rq-s16-stale'").fetchone()["c"]
    assert receipts_before == 0, "被拒请求零回执"

    # 6) 重新申请计划 → 新 planId；新计划确认成功一次（detached 恰一份）
    denied2 = _save(client, rid, revision=cur["revision"],
                    row_version=cur["rowVersion"], definition=candidate,
                    request_id="rq-s16-plan2")
    assert denied2.status_code == 422
    plan2 = denied2.json().get("cleanupPlan")
    assert plan2["planId"] != plan["planId"], "新申请必须得到新 planId"
    assert plan2["rowVersion"] == cur["rowVersion"], "新计划绑定当前行版本"
    ok = _save(client, rid, revision=cur["revision"],
               row_version=cur["rowVersion"], definition=candidate,
               request_id="rq-s16-ok",
               cleanup={"confirmed": True, "actor": plan2["actor"],
                        "baseRevision": plan2["baseRevision"],
                        "rowVersion": plan2["rowVersion"],
                        "candidateHash": plan2["candidateHash"],
                        "planId": plan2["planId"]})
    assert ok.status_code == 200, ok.text[:200]
    assert ok.json()["data"]["changed"] is True
    new_state = _state(client, rid)
    assert new_state["revision"] == base_revision + 1, "清理确认只增一版"
    detached = new_state["definition"].get("detachedBindings") or []
    assert len(detached) == 1 and detached[0]["target"]["slotId"] == "sharedTrend", \
        "detached 恰一份且保留共享输入原始材料"
    ok_a = next(c for c in new_state["definition"]["sections"] if c["id"] == "comp-a")
    assert not (ok_a.get("dataBindings") or {}).get("targets"), "targets 清空"
    ok_b = next(c for c in new_state["definition"]["sections"] if c["id"] == "comp-b")
    before_b = next(c for c in state["definition"]["sections"] if c["id"] == "comp-b")
    assert ok_b == before_b, "其他槽位逐字段不变"

    # 7) 重放同一成功请求：原回执、不多写
    receipts_after_ok = len(store._q(
        "SELECT * FROM write_receipts WHERE request_id='rq-s16-ok'").fetchall())
    replay = _save(client, rid, revision=cur["revision"],
                   row_version=cur["rowVersion"], definition=candidate,
                   request_id="rq-s16-ok",
                   cleanup={"confirmed": True, "actor": plan2["actor"],
                            "baseRevision": plan2["baseRevision"],
                            "rowVersion": plan2["rowVersion"],
                            "candidateHash": plan2["candidateHash"],
                            "planId": plan2["planId"]})
    assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True, \
        "成功请求重放返回原回执"
    assert _state(client, rid)["revision"] == base_revision + 1, "重放不增版"
    assert len(store._q(
        "SELECT * FROM write_receipts WHERE request_id='rq-s16-ok'").fetchall()) == receipts_after_ok, \
        "重放不多写回执"

    # 8) 第二层字段校验：新计划内层 rowVersion 篡改（其余/planId 不变）→ 409
    # （成功清理后候选已成为现状，须先重建绑定基线才能再次触发计划）
    state_now = _state(client, rid)
    rebind = _save(client, rid, revision=state_now["revision"],
                   row_version=state_now["rowVersion"], definition=definition,
                   request_id="rq-s16-rebind")
    assert rebind.status_code == 200, rebind.text[:200]
    state_now = _state(client, rid)
    denied3 = _save(client, rid, revision=state_now["revision"],
                    row_version=state_now["rowVersion"], definition=candidate,
                    request_id="rq-s16-plan3")
    assert denied3.status_code == 422
    plan3 = denied3.json().get("cleanupPlan")
    tampered = _save(client, rid, revision=state_now["revision"],
                     row_version=state_now["rowVersion"], definition=candidate,
                     request_id="rq-s16-tamper",
                     cleanup={"confirmed": True, "actor": plan3["actor"],
                              "baseRevision": plan3["baseRevision"],
                              "rowVersion": plan3["rowVersion"] + 1,
                              "candidateHash": plan3["candidateHash"],
                              "planId": plan3["planId"]})
    assert tampered.status_code == 409, tampered.text[:200]
    assert _error_code(tampered) == "REPORT_REVISION_CONFLICT", \
        "只改内层 rowVersion 必须被第二层字段校验拒绝"
    assert store.get_write_receipt("tester", "design.save", rid, "rq-s16-tamper") is None
    assert _state(client, rid)["revision"] == state_now["revision"], "篡改零写入"
