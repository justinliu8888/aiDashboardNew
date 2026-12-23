"""R3：后台 Debug Trace——持久追踪运行与事件（观察记录，非业务权威）。

- ``TraceContext.begin`` 在 HTTP 入口建立，覆盖鉴权、找报表、认领与异常；
- ``observe`` 按 (traceId, seq) 唯一有序写入事件，并写同 traceId 的文件日志；
- ``finish`` 记录 completed / failed / cancelled 终态；
- 观察写入失败只降级记录可用错误信息，绝不影响业务事务（R3.8）；
- 摘要与错误统一走 ``logging_config.redact`` 脱敏。
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from app.logging_config import redact
from app.storage.sqlite_store import Store
from app.services import clock

logger = logging.getLogger("app.trace")

#: 阶段名（与任务书统一）：仅记录实际经过的阶段。
STAGES = {
    "request_received", "report_resolved", "request_claimed", "context_loaded",
    "model_started", "model_finished", "candidate_validated", "simulation_ready",
    "result_persisted", "apply_committed", "completed", "failed", "cancelled",
    "replay_detected",
}


class DesignTraceService:
    def __init__(self, store: Store) -> None:
        self.store = store

    def begin(
        self,
        *,
        user: str,
        operation: str,
        report_id: str | None = None,
        client_message_id: str | None = None,
        source_trace_id: str | None = None,
    ) -> "TraceContext":
        trace_id = f"trace-{uuid.uuid4().hex[:16]}"
        now_iso = clock.iso(clock.now())
        record = {
            "trace_id": trace_id, "user_id": user or "tester", "operation": operation,
            "report_id": report_id, "client_message_id": client_message_id,
            "status": "running", "source_trace_id": source_trace_id,
            "started_at": now_iso,
        }
        try:
            self.store.insert_trace_run(record)
        except Exception as exc:  # noqa: BLE001 — 观察失败降级
            logger.error("trace begin failed op=%s err=%s", operation, type(exc).__name__)
        context = TraceContext(self, trace_id=trace_id, user=user or "tester",
                               operation=operation, report_id=report_id,
                               client_message_id=client_message_id,
                               started_monotonic=time.monotonic())
        context.observe("request_received", summary=f"{operation} 入口收到请求")
        return context

    def get_trace(self, trace_id: str, user: str) -> dict | None:
        """按发起用户及报表访问规则核对权限；跨用户读取拒绝。"""
        run = self.store.get_trace_run(trace_id)
        if run is None:
            return None
        if (run.get("user_id") or "tester") != (user or "tester"):
            return None
        if run.get("report_id"):
            report = self.store.get_report(run["report_id"])
            if report is not None and report.get("owner") != (user or "tester"):
                return None
        events = self.store.list_trace_events(trace_id)
        return {"run": run, "events": events}


class TraceContext:
    """一次 HTTP 操作的追踪上下文。``observe`` 与 ``finish`` 均不抛错。"""

    def __init__(
        self, service: DesignTraceService, *, trace_id: str, user: str, operation: str,
        report_id: str | None, client_message_id: str | None, started_monotonic: float,
    ) -> None:
        self.service = service
        self.trace_id = trace_id
        self.user = user
        self.operation = operation
        self.report_id = report_id
        self.client_message_id = client_message_id
        self.request_id: str | None = None
        self.session_id: str | None = None
        self.target_id: str | None = None
        self._seq = 0
        self._started = started_monotonic
        self._finished = False
        self.status = "running"
        #: SSE 推送钩子：流式路由注入；普通路由为 None。
        self.sse_emit: Any = None

    # ------------------------------------------------------------------

    @property
    def elapsed_ms(self) -> int:
        return round((time.monotonic() - self._started) * 1000)

    def bind(
        self, *, report_id: str | None = None, session_id: str | None = None,
        request_id: str | None = None, target_id: str | None = None,
        client_message_id: str | None = None,
    ) -> None:
        """把业务身份绑定到原 reportId/sessionId/targetId/clientMessageId。"""
        if report_id is not None and not self.report_id:
            self.report_id = report_id
        if session_id is not None:
            self.session_id = session_id
        if request_id is not None:
            self.request_id = request_id
        if target_id is not None:
            self.target_id = target_id
        if client_message_id is not None and not self.client_message_id:
            self.client_message_id = client_message_id
        try:
            self.service.store.update_trace_run(self.trace_id, {
                "report_id": self.report_id, "session_id": self.session_id,
                "request_id": self.request_id, "target_id": self.target_id,
                "client_message_id": self.client_message_id,
            })
        except Exception as exc:  # noqa: BLE001
            logger.error("trace bind failed trace=%s err=%s", self.trace_id, type(exc).__name__)

    #: 白名单元数据：Trace 持久化只保存这些 key（§6.2）。
    META_WHITELIST = {"toolName", "toolCallId", "modelCallIndex", "errorCode", "errorMessage",
                   "renderStatus", "supplyId", "trialRevision", "renderStage", "exceptionType", "reason"}

    def observe(
        self,
        stage: str,
        *,
        status: str = "ok",
        summary: str | None = None,
        duration_ms: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        **extra: Any,
    ) -> int | None:
        """记录一个阶段事件；失败降级为文件日志，不抛错。"""
        self._seq += 1
        seq = self._seq
        safe_summary = redact(summary) if summary else None
        safe_error = redact(error_message) if error_message else None
        now_iso = clock.iso(clock.now())
        # 白名单元数据：只保留 toolName/toolCallId/modelCallIndex
        meta = {k: v for k, v in extra.items() if k in self.META_WHITELIST} or None
        try:
            self.service.store.insert_trace_event({
                "trace_id": self.trace_id, "seq": seq, "stage": stage, "status": status,
                "summary": safe_summary, "duration_ms": duration_ms,
                "error_code": error_code, "error_message": safe_error,
                "created_at": now_iso, "meta": meta,
            })
        except Exception as exc:  # noqa: BLE001 — 观察失败不影响业务
            logger.error(
                "trace event lost trace=%s seq=%s stage=%s err=%s",
                self.trace_id, seq, stage, type(exc).__name__,
            )
        logger.info(
            "trace=%s op=%s stage=%s status=%s report=%s session=%s request=%s target=%s msg=%s%s%s",
            self.trace_id, self.operation, stage, status,
            self.report_id or "-", self.session_id or "-", self.request_id or "-",
            self.target_id or "-", self.client_message_id or "-",
            f" summary={safe_summary}" if safe_summary else "",
            f" error={error_code}:{safe_error}" if error_code else "",
        )
        if self.sse_emit is not None:
            data = {
                "stage": stage, "status": status,
                "summary": safe_summary, "durationMs": duration_ms,
                "errorCode": error_code, "errorMessage": safe_error,
                **{k: v for k, v in extra.items() if v is not None},
            }
            try:
                self.sse_emit("stage", data, seq=seq)
            except Exception:  # noqa: BLE001 — SSE 推送失败不影响业务与追踪落库
                pass
        return seq

    def finish(
        self,
        status: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        summary: str | None = None,
    ) -> None:
        """终态：completed / failed / cancelled。重复 finish 只记第一次。"""
        if self._finished or status not in {"completed", "failed", "cancelled"}:
            if not self._finished:
                self._finished = True
                self.status = status
            return
        self._finished = True
        self.status = status
        elapsed = self.elapsed_ms
        stage = status
        self.observe(stage, status="final", summary=summary, error_code=error_code,
                     error_message=error_message)
        try:
            self.service.store.update_trace_run(self.trace_id, {
                "status": status, "error_code": error_code,
                "error_message": redact(error_message) if error_message else None,
                "summary": redact(summary) if summary else None,
                "finished_at": clock.iso(clock.now()), "elapsed_ms": elapsed,
            })
        except Exception as exc:  # noqa: BLE001
            logger.error("trace finish lost trace=%s err=%s", self.trace_id, type(exc).__name__)
