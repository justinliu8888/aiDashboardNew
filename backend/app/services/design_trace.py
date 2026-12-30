"""R3：后台 Debug Trace——持久追踪运行与事件（观察记录，非业务权威）。

- ``TraceContext.begin`` 在 HTTP 入口建立，覆盖鉴权、找报表、认领与异常；
- ``observe`` 按 (traceId, seq) 唯一有序写入事件，并写同 traceId 的文件日志；
- ``finish`` 记录 completed / failed / cancelled 终态；
- 观察写入失败只降级记录可用错误信息，绝不影响业务事务（R3.8）；
- 摘要与错误统一走 ``logging_config.redact`` 脱敏。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import uuid
from typing import Any

from app.logging_config import redact
from app.storage.sqlite_store import Store
from app.services import clock

logger = logging.getLogger("app.trace")


def trace_label(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    if (re.fullmatch(r"[A-Za-z0-9_$][A-Za-z0-9_$.:\[\]-]{0,191}", value)
            and not re.search(r"(?i)(?:^|[.:-])(?:sk-|api[_-]?key|secret|token-)", value)
            and redact(value) == value):
        return value
    return "redacted-" + hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def trace_value(value: Any) -> dict:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return {"type": type(value).__name__, "sha256": hashlib.sha256(encoded.encode()).hexdigest()}


def requirement_changes(before: list, after: list, submitted: list | None, issues: list,
                        *, mode: str, effective_ids: list) -> dict:
    """Project actual service outcomes; never run validation a second time."""
    old = {r['id']: r for r in before}
    new = {r['id']: r for r in after}
    items = submitted or []
    submitted_ids = [r.get('id') if isinstance(r, dict) else None for r in items]
    positions = {rid: i for i, rid in enumerate(submitted_ids) if isinstance(rid, str)}
    changes = []
    blocked = set()
    for issue in issues:
        details = issue.details or {}
        path = issue.path
        match = re.match(r'^requirements\[(\d+)\]', path)
        is_requirement = path.startswith('requirements') or details.get('requirementId') is not None
        if not is_requirement:
            continue
        index = int(match[1]) if match else None
        rid = details.get('requirementId')
        if not isinstance(rid, str):
            rid = submitted_ids[index] if index is not None and index < len(items) else None
        rid = rid if isinstance(rid, str) else None
        if rid is not None:
            blocked.add(rid)
        code = details.get('code') or 'unknown'
        reason = details.get('reason') or code
        fields = details.get('fields') or []
        conflict = reason in {'missing', 'alias', 'fieldConflict', 'targetUnavailable'}
        category = {'missing': 'lost', 'alias': 'renamed', 'fieldConflict': 'field-conflict',
                    'targetUnavailable': 'field-conflict'}.get(reason, 'invalid')
        if isinstance(code, str) and code.startswith('REQUIREMENT_SOURCE_'):
            category = 'source-invalid'
        submitted_id = details.get('submittedId')
        if isinstance(submitted_id, str):
            blocked.add(submitted_id)
        if index is None:
            index = positions.get(submitted_id if isinstance(submitted_id, str) else rid)
        paths = [f'requirements[{index}].{field}' if index is not None else f'requirements.{field}'
                 for field in fields] or [path]
        changes.append({'requirementId': trace_label(rid), 'submittedId': trace_label(submitted_id),
                        'category': category, 'phase': 'retention' if conflict else 'normalization',
                        'path': trace_label(paths[0]), 'paths': [trace_label(p) for p in paths],
                        'reason': trace_label(reason),
                        'before': trace_value(old[rid]) if rid in old else None,
                        'after': trace_value(items[index]) if index is not None and index < len(items) else None,
                        'repair': 'restore-retained-requirement' if conflict else 'correct-submitted-field'})
    for rid in dict.fromkeys([*new, *effective_ids]):
        if rid in blocked:
            continue
        prior = old.get(rid)
        current = new.get(rid)
        index = positions.get(rid)
        raw = items[index] if index is not None else None
        source = raw.get('source') if isinstance(raw, dict) else None
        prior_source = (prior or {}).get('source') or {}
        quote = source.get('quote', source.get('messageQuote')) if isinstance(source, dict) else None
        if prior is None:
            category = 'added'
        elif mode == 'inherit' and rid in effective_ids:
            category = 'inherited'
        elif (mode == 'explicit' and rid in effective_ids and isinstance(quote, str)
              and quote.strip() != prior_source.get('quote')):
            category = 'equivalent-restatement'
        else:
            category = 'retained'
        changes.append({'requirementId': trace_label(rid), 'category': category, 'phase': 'retention',
                        'path': f'requirements[{index}]' if index is not None else 'requirements',
                        'before': trace_value(prior) if prior is not None else None,
                        'after': trace_value(raw if raw is not None else current)})
    return {'submittedIds': [trace_label(rid) for rid in submitted_ids],
            'retainedIds': [trace_label(rid) for rid in new],
            'effectiveIds': [trace_label(rid) for rid in effective_ids], 'changes': changes}


def review_trace_rows(items: list, *, phase: str) -> list[dict]:
    return [{
        'requirementId': trace_label(item.get('requirementId')),
        'path': trace_label(item.get('path')),
        'evidenceRef': trace_label(item.get('evidenceRef')),
        'verdict': item.get('verdict') if item.get('verdict') in ('met', 'unmet', 'unmeasured') else None,
        'phase': phase,
        **{key: trace_value(item[key]) for key in ('actual', 'expected', 'evidence') if key in item},
    } for item in items if isinstance(item, dict)]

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
                   "renderStatus", "pieCounts", "supplyId", "trialRevision", "templateId", "renderStage", "exceptionType", "reason",
                   "diagnostics", "remainingMs", "modelCallsRemaining", "ruleVersion",
                   "claimResults", "claimCount", "decision", "returnedToModel", "proposalRevision", "proposalId",
                   # A（20261225 补修）：每回合决策证据——可定位超时/终答路径。
                   "decisionKind", "decisionAction", "decisionReason", "nextStep",
                   "reviewId", "requirementId", "issuePath", "trialCode",
                   "finishReason", "completionTokens", "contentLength", "toolArgsLength",
                   "callPhase", "durationMs", "inputChars", "omissionCount", "unmetIds",
                   "inputSegmentChars", "toolDeclarationChars",
                   # A（20261226 补修）：每轮模型调用的用量与流指标——usage 为摘要字符串，
                   # usageDetail 为 {promptTokens, completionTokens, reasoningTokens, cachedTokens}。
                   "usage", "usageDetail", "firstContentMs", "firstToolMs",
                   # B（20261226）：澄清门决策元数据——原始 reason 枚举、问题字段、
                   # 原始主张数/核验结果数、问题关联与放行/退回原因。
                   "rawReason", "questionField", "claimCountRaw", "verifiedCount",
                   "gateAssoc", "gateDecision", "sourceCount", "evidenceCount",
                   "requestId", "entry", "attemptId", "parentAttemptId", "requirementVersion",
                   "requirementsMode", "submittedRequirementCount", "retainedRequirementCount",
                   "retainedRequirementsVersion", "retainedRequirementIds", "requirementsTruncated",
                   "requirementCount", "diagnosticCount", "diagnosticTruncated", "diagnosticRef",
                   "requirementDiagnostic", "componentHash", "supplyHash", "measurementVersion",
                   "evidenceRef", "phase", "verdictCode", "unmetCount", "unmetTruncated"}

    STRUCTURED_PREVIEW_LIMIT = 6

    def requirement_event(self, stage: str, *, summary: str, fields: dict, detail: dict,
                          replay: dict | None = None) -> None:
        """Persist detail behind the existing owner-checked Trace API, never on SSE."""
        if (replay is not None and os.environ.get("REPORT_REQUIREMENT_TRACE_REPLAY") == "1"
                and os.environ.get("REPORT_TEST_SUPPORT") == "1"
                and os.environ.get("AGENT_IMPL") == "fake"):
            detail = {**detail, "replay": replay}
        seq = self.observe("requirement_diagnostic", _private=True,
                           **fields, requirementDiagnostic=detail)
        self.observe(stage, summary=summary, **fields,
                     diagnosticRef={"traceId": self.trace_id, "seq": seq} if seq is not None else None)

    #: G3（20261223）：结构化诊断的上限——最多 3 个问题、每个最多 8 个推荐、
    #: 单个标识最多 80 字符，超出记数（不改变既有失败返回结构）。
    DIAG_ISSUE_LIMIT = 3
    DIAG_SUGGESTION_LIMIT = 8
    DIAG_ID_CAP = 80
    _DIAG_SAFE_RE = None

    @classmethod
    def _diag_safe_token(cls, value) -> bool:
        """位置 ID/键仅在安全格式（字母开头、字母数字_-:、≤80）内保留原文。"""
        import re as _re
        if cls._DIAG_SAFE_RE is None:
            cls._DIAG_SAFE_RE = _re.compile(r"^[A-Za-z][A-Za-z0-9_\-:]{0,79}$")
        return isinstance(value, str) and bool(cls._DIAG_SAFE_RE.match(value))

    @classmethod
    def trial_diagnostics(cls, issues: list[dict] | None) -> dict | None:
        """G3：试做结构化问题 → 白名单、脱敏、限长的诊断投影。

        与模型 observation 同源（slot_contract_issues 的投影），但这里只保留：
        path/code/slotId + actual 的安全字段（位置 ID/键须过安全格式，畸形或
        疑似敏感内容仅保留类型标记）+ 前若干条建议与总数/截断标志。文本/样式
        错误不回显自由文本；候选正文、提示词、数据行一律不进诊断。
        """
        if not issues:
            return None
        out_issues = []
        for issue in issues[: cls.DIAG_ISSUE_LIMIT]:
            entry = {"path": (issue.get("path") or "$")[: cls.DIAG_ID_CAP],
                     "code": str(issue.get("code") or "")[: 32]}
            if issue.get("slotId") is not None:
                entry["slotId"] = (str(issue["slotId"])[: cls.DIAG_ID_CAP]
                                   if cls._diag_safe_token(issue["slotId"])
                                   else {"type": type(issue["slotId"]).__name__})
            actual = issue.get("actual")
            if "actual" in issue and (entry["code"] in {
                "STRUCTURE_INVALID", "TABLE_STYLE_INVALID", "REQUIREMENT_EXPECT_TYPE",
            } or not isinstance(actual, dict)):
                entry["actual"] = {"type": type(actual).__name__}
            elif isinstance(actual, dict):
                safe_actual: dict = {}
                for key, value in actual.items():
                    if key in {"pathMissing", "positionType", "type"}:
                        safe_actual[key] = value
                    elif isinstance(value, list):
                        safe_actual[key] = [str(x)[: cls.DIAG_ID_CAP] for x in value
                                            if cls._diag_safe_token(x)][:6]
                    elif cls._diag_safe_token(value):
                        safe_actual[key] = value[: cls.DIAG_ID_CAP]
                    else:
                        safe_actual[key] = {"type": type(value).__name__}
                entry["actual"] = safe_actual
            if issue.get("suggestions") is not None:
                sug = issue.get("suggestions") or []
                entry["suggestions"] = [
                    {"path": [str(x)[: cls.DIAG_ID_CAP] for x in s.get("path") or []],
                     "slot": str(s.get("slot"))[: cls.DIAG_ID_CAP],
                     "targetType": s.get("targetType")}
                    for s in sug[: cls.DIAG_SUGGESTION_LIMIT]]
                entry["suggestionsTotal"] = issue.get("suggestionsTotal")
                entry["suggestionsTruncated"] = bool(issue.get("suggestionsTruncated"))
                if issue.get("suggestionsReason"):
                    entry["suggestionsReason"] = str(issue["suggestionsReason"])[: cls.DIAG_ID_CAP]
            out_issues.append(entry)
        return {"issues": out_issues,
                "issuesTotal": len(issues),
                "issuesTruncated": len(issues) > cls.DIAG_ISSUE_LIMIT}

    def observe(
        self,
        stage: str,
        *,
        status: str = "ok",
        summary: str | None = None,
        duration_ms: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        _private: bool = False,
        **extra: Any,
    ) -> int | None:
        """记录一个阶段事件；失败降级为文件日志，不抛错。"""
        self._seq += 1
        seq = self._seq
        safe_summary = redact(summary) if summary else None
        safe_error = redact(error_message) if error_message else None
        now_iso = clock.iso(clock.now())
        # 白名单元数据：只保留 toolName/toolCallId/modelCallIndex
        meta = {k: v for k, v in extra.items() if k in self.META_WHITELIST and v is not None} or None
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
            if _private:
                return None
        if _private:
            return seq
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
