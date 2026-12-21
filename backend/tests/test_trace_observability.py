"""R2/R3：日志与追踪观测（404/422/500、隔离、重启恢复、失败隔离、脱敏幂等）。"""
from __future__ import annotations

import logging
import sqlite3

import pytest

from app.logging_config import RotatingFileHandler, configure_app_file_logging, redact
from app.storage.sqlite_store import SCHEMA, Store
from tests.api_helpers import browser_template, build_api, chat


def test_unknown_report_has_trace(tmp_path, monkeypatch):
    """对真正不存在的报表：404 无 requestId，但仍有 traceId 与失败阶段。"""
    env = build_api(tmp_path, monkeypatch)
    response = chat(env.client, "rpt-not-exist", "把第一段文字改成蓝色", msg_id="m-404")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "REPORT_NOT_FOUND"
    trace_id = body["traceId"]
    assert trace_id
    assert response.headers["X-Trace-Id"] == trace_id

    data = env.client.get(f"/api/traces/{trace_id}?user=tester").json()
    run = data["run"]
    assert run["status"] == "failed"
    assert run["request_id"] in (None, ""), "认领前失败：不应有业务 requestId"
    stages = [e["stage"] for e in data["events"]]
    assert "request_received" in stages
    assert stages[-1] == "failed"
    # 文件日志同 traceId 可定位
    log_text = (tmp_path / "logs" / "backend.log").read_text(encoding="utf-8")
    assert trace_id in log_text
    assert "REPORT_NOT_FOUND" in log_text


def test_validation_and_unhandled_error_have_trace(tmp_path, monkeypatch):
    """422 与 500：都有终态与脱敏错误信息。"""
    env = build_api(tmp_path, monkeypatch, REPORT_TEST_SUPPORT=1)
    report = env.client.post("/api/reports", json={
        "name": "422", "template": browser_template()}).json()
    response = env.client.post(
        f"/api/reports/{report['reportId']}/component/chat",
        json={"message": "改文字", "targetId": "comp-a"},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR" and body["traceId"]
    data = env.client.get(f"/api/traces/{body['traceId']}?user=tester").json()
    assert data["run"]["status"] == "failed"

    boom = env.client.get("/api/system/test-support/boom?user=tester")
    assert boom.status_code == 500
    boom_body = boom.json()
    assert boom_body["code"] == "UNHANDLED_ERROR" and boom_body["traceId"]
    # 脱敏：注入串里的假凭据不进响应、不进 trace、不进日志文件
    assert "sk-secret-value" not in boom.text
    data = env.client.get(f"/api/traces/{boom_body['traceId']}?user=tester").json()
    serialized = repr(data)
    assert "sk-secret-value" not in serialized
    log_text = (tmp_path / "logs" / "backend.log").read_text(encoding="utf-8")
    assert "sk-secret-value" not in log_text


def test_trace_isolation_and_access(tmp_path, monkeypatch):
    """两请求不串；跨用户读取拒绝。"""
    env = build_api(tmp_path, monkeypatch)
    mine = env.client.post("/api/reports", json={
        "name": "我的", "template": browser_template()}).json()
    # A1 修复后 body.owner 不再覆盖认证身份：他人报表用他人可信身份创建
    other = env.client.post("/api/reports", params={"user": "someone-else"}, json={
        "name": "他人的", "template": browser_template()}).json()

    r1 = chat(env.client, mine["reportId"], "把第一段文字改成蓝色", msg_id="m-iso-1")
    r2 = chat(env.client, other["reportId"], "显示昨日温度趋势，使用模拟数据",
              target_id="comp-b", msg_id="m-iso-2")
    assert r1.status_code == 200 and r2.status_code == 403  # tester 无权他人报表
    trace1 = r1.json()["traceId"]

    data = env.client.get(f"/api/traces/{trace1}?user=tester").json()
    serialized = repr(data)
    assert "显示昨日温度趋势" not in serialized, "他人的消息内容不得出现在我的追踪里"

    # 他人（someone-else）在自己报表上的 trace：tester 不可读。
    r_other = env.client.post(
        f"/api/reports/{other['reportId']}/component/chat?user=someone-else",
        json={"message": "他人的请求", "clientMessageId": "m-other",
              "targetId": "comp-a"})
    assert r_other.status_code == 200
    other_trace = r_other.json()["traceId"]
    denied = env.client.get(f"/api/traces/{other_trace}?user=tester")
    assert denied.status_code == 403
    assert denied.json()["code"] == "TRACE_FORBIDDEN"


def test_trace_restores_after_restart(tmp_path, monkeypatch):
    """关闭并重建 Store 后，追踪与事件仍可读。"""
    env = build_api(tmp_path, monkeypatch)
    report = env.client.post("/api/reports", json={
        "name": "重启", "template": browser_template()}).json()
    result = chat(env.client, report["reportId"], "把第一段文字改成蓝色",
                  msg_id="m-restart").json()
    trace_id = result["traceId"]
    assert trace_id
    env.store.close()

    fresh_store = Store(env.settings.session_db_path)
    from app.services.design_trace import DesignTraceService

    data = DesignTraceService(fresh_store).get_trace(trace_id, "tester")
    assert data is not None
    assert data["run"]["status"] == "completed"
    stages = [e["stage"] for e in data["events"]]
    assert "request_claimed" in stages and stages[-1] == "completed"
    fresh_store.close()


def test_legacy_database_keeps_history_and_accepts_trace_metadata(tmp_path, monkeypatch):
    db_path = tmp_path / "report.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA.replace("    meta_json     TEXT,\n", ""))
        assert "meta_json" not in {row[1] for row in conn.execute("PRAGMA table_info(trace_events)")}
        conn.execute(
            "INSERT INTO trace_runs (trace_id, user_id, operation, status, started_at) "
            "VALUES ('trace-before', 'tester', 'component_chat', 'completed', '2026-12-09')"
        )
        conn.execute(
            "INSERT INTO trace_events (trace_id, seq, stage, status, created_at) "
            "VALUES ('trace-before', 1, 'completed', 'final', '2026-12-09')"
        )

    env = build_api(tmp_path, monkeypatch)
    report_id = env.client.post("/api/reports", json={
        "name": "旧数据库版本", "template": browser_template(),
    }).json()["reportId"]
    result = chat(env.client, report_id, "把第一段文字改成蓝色",
                  target_id="comp-b", msg_id="m-migrated").json()
    current_trace = env.client.get(f"/api/traces/{result['traceId']}").json()
    assert any(event["stage"] == "model_started" and event["meta"]["modelCallIndex"] == 1
               for event in current_trace["events"])
    assert current_trace["events"][-1]["stage"] == "completed"
    assert env.client.get("/api/traces/trace-before").json()["events"][0]["stage"] == "completed"
    reopened = Store(db_path)
    try:
        assert reopened.get_report(report_id)["current_version"] == 1
    finally:
        reopened.close()


def test_trace_failure_preserves_business_commit(tmp_path, monkeypatch, caplog):
    """观察写入失败：业务提交不受影响（应用仍成功、版本推进）。"""
    env = build_api(tmp_path, monkeypatch)
    report = env.client.post("/api/reports", json={
        "name": "观察隔离", "template": browser_template()}).json()
    chat_result = chat(env.client, report["reportId"], "显示昨日温度趋势，使用模拟数据",
                       target_id="comp-a", msg_id="m-obs").json()
    proposal = chat_result["proposal"]

    # 让观察事件写入持续失败（降级路径）。
    original = env.store.insert_trace_event

    def broken(*args, **kwargs):
        raise RuntimeError("注入的追踪写入失败")

    monkeypatch.setattr(env.store, "insert_trace_event", broken)

    receipt = env.client.post(
        f"/api/reports/{report['reportId']}/component/proposals/{proposal['proposalId']}/apply",
        json={"proposalRevision": proposal["proposalRevision"],
              "baseVersion": proposal["baseVersion"], "idempotencyKey": "idem-obs"})
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["changed"] is True
    assert env.store.get_report(report["reportId"])["current_version"] == 2, \
        "业务提交不受观察失败影响"
    monkeypatch.setattr(env.store, "insert_trace_event", original)


def test_file_logging_is_idempotent_and_redacted(tmp_path, monkeypatch):
    """重复配置不重复挂 handler；凭据不落入日志文件。"""
    log_dir = tmp_path / "logs"
    configure_app_file_logging(log_dir)
    configure_app_file_logging(log_dir)
    configure_app_file_logging(log_dir)
    logger = logging.getLogger("app")
    target_key = str((log_dir / "backend.log").resolve())
    file_handlers = [h for h in logger.handlers
                     if isinstance(h, RotatingFileHandler) and h.baseFilename == target_key]
    assert len(file_handlers) == 1, f"重复配置应幂等，实际 {len(file_handlers)} 个 handler"

    logger.warning("调用使用 REPORT_LLM_API_KEY=abc.def123 与 Authorization: Bearer tok12345")
    logger.warning("api_key: zzz-999")
    content = (log_dir / "backend.log").read_text(encoding="utf-8")
    assert "abc.def123" not in content
    assert "tok12345" not in content
    assert "zzz-999" not in content
    assert "***" in content

    # 清理：摘除本次挂载的 handler，避免影响其他用例。
    for handler in file_handlers:
        logger.removeHandler(handler)
        handler.close()
    from app.logging_config import _configured_targets

    _configured_targets.discard(target_key)


def test_redact_masks_secrets():
    assert "secret" not in redact("api_key=super-secret-value")
    assert redact("api_key=super-secret-value").startswith("api_key=")
    masked = redact("Authorization: Bearer tok123")
    assert "tok123" not in masked
    assert "Authorization:" in masked and "***" in masked
