"""HTTP 入口：FastAPI 应用工厂（新版后台唯一入口，静态挂载新版前端）。

- ``create_app(settings=None, store=None)``：测试可注入临时 Store/Settings；
  模块级 ``app = create_app()`` 供 uvicorn 使用。
- R2/R3：``app`` logger 写轮转文件；HTTP 入口建立 TraceContext，404/422/409/500
  也带 traceId；``GET /api/traces/{id}`` 回看。
- R1：``POST /api/reports/import`` 按 (user, importKey) 幂等导入本地报表。
- R5：``POST /api/reports/{id}/component/chat/stream`` SSE 流式入口，与 JSON
  入口共用 ``ComponentDesignAgent.handle_message``。
"""
import asyncio
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.logging_config import configure_app_file_logging, redact
from app.storage import sqlite_store
from app.storage.sqlite_store import Store, VersionConflict
from app.services import clock
from app.services import component_workspace
from app.services.component_contract import validate_full_definition
from app.services.trial_service import canonical_sha256
from app.services.component_workspace import (
    ApplyRejected,
    ReportForbidden,
    ReportNotFound,
    WorkspaceService,
)
from app.services.design_trace import DesignTraceService
from app.services.execution_guard import ExecutionSuperseded
from app.services.preview_renderer import build_renderer, local_render_origin
from app.services.report_agent import PREVIEW_READY_REPLY, ComponentDesignAgent, DesignAgentError, build_agent
from app.tools.registry import export_manifest

_FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"

_SSE_KEEPALIVE_SECONDS = 15.0
_SSE_DELTA_THROTTLE_SECONDS = 0.08
#: 断连后继续在后台执行的业务任务集合（强引用防 GC；关卡 B §13.2）。
_background_tasks: set[asyncio.Task] = set()

def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def create_app(settings: Settings | None = None, store: Store | None = None,
               renderer: Any | None = None) -> FastAPI:
    """构建应用。测试注入临时 Settings/Store；默认读取真实配置。

    ``renderer``：测试注入渲染替身（与产品 PreviewRenderer 同接口）；
    默认 None 时由 build_agent 按配置构造真实渲染器。
    """
    _settings = settings or get_settings()
    _store = store or Store(_settings.session_db_path)
    log_path = configure_app_file_logging(_settings.log_dir)

    def _get_app_logger():
        import logging

        return logging.getLogger("app.main")

    _logger = _get_app_logger()
    workspace, guard, agent = build_agent(_store, settings=_settings, renderer=renderer)
    trace_service = DesignTraceService(_store)

    # R6/测试夹具状态（仅 REPORT_TEST_SUPPORT=1 且 fake 时可操作）。
    fixtures = {
        "save_failures": 0,           # 注入人工保存失败次数
        "mode_override": None,        # 受控模式覆盖（仅影响 system/info 展示）
        "boom": False,                # 注入未处理异常（500/脱敏测试）
    }

    def _fixture_allowed() -> bool:
        return _settings.test_support and not _settings.real_model_mode

    def _operation_for(method: str, path: str) -> str | None:
        parts = path.strip("/").split("/")
        # /api/reports/{id}/component/chat[/stream] | /api/reports/import
        # | /api/reports/{id}/definitions | .../proposals/{pid}/{action}
        # | .../component/requests/{rid}
        if len(parts) >= 4 and parts[0] == "api" and parts[1] == "system" and parts[2] == "test-support":
            return "test_support"
        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "reports":
            if parts[2] == "import":
                return "report_import" if method == "POST" else None
            tail = parts[-1]
            if tail == "stream":
                return "component_chat_stream" if method == "POST" else None
            if tail == "chat":
                return "component_chat" if method == "POST" else None
            if tail == "definitions":
                return "manual_save" if method == "POST" else None
            if tail in {"preview", "apply", "discard"}:
                return f"proposal_{tail}" if method == "POST" else None
            if "requests" in parts[3:]:
                return "request_status_read" if method == "GET" else None
        return None

    app = FastAPI(title="智能报表新版后台（展示设计首版）", version="1.1.0")

    # ------------------------------------------------------------------
    # R3：Trace 中间件——入口建 trace，终态 + X-Trace-Id；未处理异常返回 500 JSON。
    # ------------------------------------------------------------------

    @app.middleware("http")
    async def _trace_middleware(request: Request, call_next):
        # uvicorn 的实际端口在收到请求时才可取得。普通本地服务自动接上
        # 同源试渲染；显式地址/注入 renderer/测试支撑/显式关闭均保持原语义。
        if (agent.renderer is None and not _settings.test_support
                and getattr(_settings, "render_auto", True)
                and not _settings.render_base_url):
            origin = local_render_origin(request.scope.get("server"))
            if origin:
                _settings.render_base_url = origin
                agent.renderer = build_renderer(_settings)
                _logger.info("已启用本地同源试渲染：%s", origin)
        path = request.url.path
        user = request.query_params.get("user", "tester")
        operation = _operation_for(request.method, path)
        is_stream = path.endswith("/chat/stream")
        if operation is None:
            return await call_next(request)
        trace = trace_service.begin(user=user, operation=operation)
        request.state.trace = trace
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 — 未处理异常也有 trace
            import traceback as _tb
            trace.finish("failed", error_code="UNHANDLED_ERROR",
                         error_message=f"{type(exc).__name__}：{redact(str(exc))[:200]}")
            _logger.error("trace=%s unhandled error op=%s type=%s\n%s",
                          trace.trace_id, operation, type(exc).__name__, _tb.format_exc())
            return JSONResponse(
                status_code=500,
                content={"code": "UNHANDLED_ERROR", "message": "服务内部错误，请稍后重试",
                         "traceId": trace.trace_id},
                headers={"X-Trace-Id": trace.trace_id},
            )
        response.headers["X-Trace-Id"] = trace.trace_id
        if not is_stream and trace.status == "running":
            if response.status_code >= 400:
                trace.finish("failed", error_code=f"HTTP_{response.status_code}",
                             summary=f"请求以 HTTP {response.status_code} 结束")
            else:
                trace.finish("completed", summary="请求完成")
        return response

    # ------------------------------------------------------------------
    # 错误映射：保留原 JSON 字段，补 traceId 与 X-Trace-Id。
    # ------------------------------------------------------------------

    def _trace_of(request: Request):
        return getattr(request.state, "trace", None)

    def _require_identity(user: str) -> None:
        """关卡 A（复审第六轮）：写入口身份守卫。demo 模式放行查询参数身份；
        production 模式未接入平台认证时返回可识别的未配置状态（501）。
        二次补修第1关：显式空白身份（含纯空白字符）返回 401 ACTOR_REQUIRED；
        未提供（FastAPI 默认值）保留旧页面兼容的默认身份。"""
        if _settings.identity_mode == "production":
            raise HTTPException(status_code=501, detail={
                "code": "ACTOR_NOT_CONFIGURED",
                "message": "生产身份模式已启用但平台认证未接线；写入口暂不可用"})
        if user is not None and not str(user).strip():
            raise HTTPException(status_code=401, detail={
                "code": "ACTOR_REQUIRED",
                "message": "显式空白身份拒绝（旧页面需提供非空 ?user=）"})

    class AccessContext:
        """M03（详设 §1.3）：显式访问上下文——服务端构建，不信任业务 JSON。

        演示来源只在显式 demo Adapter（query 参数）内；生产未接认证时写与
        敏感读 fail closed（`_require_identity` 已挡写，此处声明读侧状态）。
        """

        __slots__ = ("actor", "app", "source_mode", "trace_id")

        def __init__(self, actor: str, app: str = "smart-report",
                     source_mode: str = "demo", trace_id: str | None = None) -> None:
            self.actor = actor
            self.app = app
            self.source_mode = source_mode
            self.trace_id = trace_id

    def build_access_context(user: str | None, request: Request | None = None) -> "AccessContext":
        """M03：空/缺失 actor 直接拒绝（401）；demo 身份显式声明来源。"""
        if user is None or not str(user).strip():
            raise HTTPException(status_code=401, detail={
                "code": "ACTOR_REQUIRED",
                "message": "缺少可信身份（演示 Adapter 需显式 ?user=，空身份拒绝）"})
        trace = _trace_of(request) if request is not None else None
        return AccessContext(actor=str(user).strip(),
                             trace_id=trace.trace_id if trace else None)

    def _workspace_error_response(exc: Exception) -> JSONResponse:
        """M01/M02/M08/M09 统一异常 → HTTP 契约（详设 §17 错误码字典）。"""
        table = [
            (component_workspace.ActorRequired, 401, "ACTOR_REQUIRED"),
            (component_workspace.SourceRevisionNotFound, 404, "REPORT_NOT_FOUND"),
            (component_workspace.IdempotencyConflict, 409, "IDEMPOTENCY_CONFLICT"),
            (component_workspace.CleanupStale, 409, "REPORT_REVISION_CONFLICT"),
            (sqlite_store.RowVersionConflict, 409, "REPORT_STATE_CONFLICT"),
            (component_workspace.ReportStateConflict, 409, "REPORT_STATE_CONFLICT"),
            (component_workspace.CleanupRequired, 422, "BINDING_CLEANUP_REQUIRED"),
            (component_workspace.SchemaInvalid, 422, "REPORT_SCHEMA_INVALID"),
        ]
        for exc_type, status, code in table:
            if isinstance(exc, exc_type):
                data: dict = {"errorCode": code}
                if isinstance(exc, component_workspace.SchemaInvalid):
                    data["issues"] = exc.issues
                if isinstance(exc, component_workspace.CleanupRequired):
                    data["cleanupPlan"] = exc.plan
                return JSONResponse(status_code=status, content={
                    "code": status, "message": str(exc), "success": False,
                    "data": data})
        return JSONResponse(status_code=500, content={
            "code": 500, "message": "服务内部错误，请稍后重试", "success": False,
            "data": {"errorCode": "UNHANDLED_ERROR"}})

    def _error_response(request: Request, status: int, code: str, message: str) -> JSONResponse:
        trace = _trace_of(request)
        headers = {}
        content: dict = {"code": code, "message": message}
        if trace is not None:
            content["traceId"] = trace.trace_id
            headers["X-Trace-Id"] = trace.trace_id
            trace.finish("failed", error_code=code, error_message=message)
        return JSONResponse(status_code=status, content=content, headers=headers)

    @app.exception_handler(ReportNotFound)
    async def _report_not_found(request: Request, exc: ReportNotFound):
        return _error_response(request, 404, "REPORT_NOT_FOUND", str(exc))

    @app.exception_handler(ReportForbidden)
    async def _report_forbidden(request: Request, exc: ReportForbidden):
        return _error_response(request, 403, "REPORT_FORBIDDEN", str(exc))

    @app.exception_handler(ApplyRejected)
    async def _apply_rejected(request: Request, exc: ApplyRejected):
        return _error_response(request, 409, exc.code, str(exc))

    @app.exception_handler(VersionConflict)
    async def _version_conflict(request: Request, exc: VersionConflict):
        return _error_response(request, 409, "VERSION_CONFLICT", str(exc))

    @app.exception_handler(DesignAgentError)
    async def _design_error(request: Request, exc: DesignAgentError):
        status = 409 if exc.code in {"BUSY", "MESSAGE_ID_CONFLICT", "EXECUTION_SUPERSEDED"} else 400
        return _error_response(request, status, exc.code, str(exc))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        return _error_response(request, 422, "VALIDATION_ERROR", "请求结构校验失败，请检查字段")

    @app.exception_handler(HTTPException)
    async def _http_exception(request: Request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
        code = str(detail.get("code") or f"HTTP_{exc.status_code}")
        message = str(detail.get("message") or code)
        trace = _trace_of(request)
        headers = {}
        content = {k: v for k, v in detail.items() if k not in {"code", "message"}}
        content["code"] = code
        content["message"] = message
        if trace is not None:
            content["traceId"] = trace.trace_id
            headers["X-Trace-Id"] = trace.trace_id
            trace.finish("failed", error_code=code, error_message=message)
        return JSONResponse(status_code=exc.status_code, content=content, headers=headers)

    @app.exception_handler(ExecutionSuperseded)
    async def _execution_superseded(request: Request, exc: ExecutionSuperseded):
        return _error_response(request, 409, "EXECUTION_SUPERSEDED", str(exc))

    # ------------------------------------------------------------------
    # 请求/响应模型
    # ------------------------------------------------------------------

    class CreateReportBody(BaseModel):
        name: str
        template: dict
        owner: str = "tester"

    class ImportReportBody(BaseModel):
        importKey: str
        name: str
        template: dict
        owner: str = "tester"

    class SaveDefinitionBody(BaseModel):
        template: dict
        baseVersion: int
        restoreOfVersion: int | None = None  # 复审第十轮：历史恢复语义（来源版本）
        requestId: str | None = None         # M01：写幂等键（回执优先）
        idempotencyKey: str | None = None    # 二次补修第2关：旧别名兼容
        bindingCleanup: dict | None = None   # M08：确认的清理计划
        summary: str = ""
        idempotencyKey: str | None = None

    class ChatBody(BaseModel):
        message: str
        clientMessageId: str
        targetId: str | None = None
        clarification: dict | None = None

    class RevisionBody(BaseModel):
        proposalRevision: int

    class ApplyBody(BaseModel):
        proposalRevision: int
        baseVersion: int
        idempotencyKey: str

    class DiscardBody(BaseModel):
        expectedRevision: int | None = None

    class FailNextBody(BaseModel):
        times: int = 1
        reason: str | None = None

    class ArmChunksBody(BaseModel):
        chunks: list[str] = []
        delayMs: float = 40
        holdMs: float = 0

    class ScriptTurnsBody(BaseModel):
        turns: list[dict] = []

    class ClearScriptBody(BaseModel):
        clearOutputs: bool = True

    class ModelInputsBody(BaseModel):
        tail: int = 6

    class PublishBody(BaseModel):
        designVersion: int
        comment: str = ""
        activate: bool = True
        enable: bool = True
        sampleMode: bool = False

    class ActivateBody(BaseModel):
        enable: bool = True
        expectedActivePublicationId: str | None = None
        # 启停校验 URL 目标的状态，切换历史发布校验当前活动发布的状态。
        expectedEnabled: bool | None = None
        expectedActiveEnabled: bool | None = None

    class RunBody(BaseModel):
        publicationId: str | None = None
        # 三次复审 R25：用户确认运行某发布时其为目标活动项；漂移返回 409。
        expectedActivePublicationId: str | None = None

    class ModeOverrideBody(BaseModel):
        agentImpl: str
        modelAvailable: bool
        missingConfig: list[str] = []
        model: str | None = None

    # ------------------------------------------------------------------
    # R1：报表导入（importKey 幂等）
    # ------------------------------------------------------------------

    def _definition_hash(template: dict) -> str:
        return hashlib.sha256(_canonical(template).encode("utf-8")).hexdigest()

    def _import_report(body: ImportReportBody, user: str) -> dict:
        import_key = str(body.importKey or "").strip()
        if not import_key or len(import_key) > 200:
            raise HTTPException(status_code=422, detail={"code": "VALIDATION_ERROR",
                                                         "message": "importKey 缺失或过长"})
        if not isinstance(body.template, dict) or not isinstance(body.template.get("sections"), list):
            raise HTTPException(status_code=422, detail={"code": "VALIDATION_ERROR",
                                                         "message": "template 缺少 sections 数组"})
        definition_hash = _definition_hash(body.template)
        now_iso = clock.iso(clock.now())

        existing = _store.get_import(user, import_key)
        if existing is not None:
            report = _store.get_report(existing["report_id"])
            if report is None:
                # 映射在、服务端记录没了：提示不可用，保留本地内容，不静默重建。
                raise HTTPException(status_code=410, detail={
                    "code": "REPORT_RECORD_MISSING",
                    "message": "该来源的服务端报表记录已不可用，请保留本地内容并联系处理",
                    "importKey": import_key,
                })
            if existing["definition_hash"] != definition_hash:
                raise HTTPException(status_code=409, detail={
                    "code": "IMPORT_CONFLICT",
                    "message": "同一 importKey 首次导入的是另一份定义；为避免覆盖已编辑的服务端报表，本次导入被拒绝",
                    "existingReportId": existing["report_id"],
                    "existingVersion": int(report["current_version"]),
                })
            return {
                "reportId": existing["report_id"], "imported": False,
                "version": int(report["current_version"]),
                "definitionHash": existing["definition_hash"],
                "sourceDefinitionHash": definition_hash,
            }

        report_id = f"rpt-{uuid.uuid4().hex[:10]}"
        # 二次补修第2关：导入首版也经统一结构校验（非法布局/绑定不能借导入绕过）
        import_issues = validate_full_definition(body.template,
                                                 settings={"name": body.name})
        import_errors = [i for i in import_issues if i.get("severity") == "ERROR"]
        if import_errors:
            raise HTTPException(status_code=422, detail={
                "code": "REPORT_SCHEMA_INVALID", "message": "；".join(
                    e.get("message") or "" for e in import_errors[:5]),
                "issues": import_issues})
        try:
            with _store.transaction() as conn:
                raced = conn.execute(
                    "SELECT * FROM report_imports WHERE user_id = ? AND import_key = ?",
                    (user, import_key),
                ).fetchone()
                if raced is not None:
                    report = _store.get_report(raced["report_id"])
                    if report is None:
                        raise HTTPException(status_code=410, detail={
                            "code": "REPORT_RECORD_MISSING",
                            "message": "该来源的服务端报表记录已不可用，请保留本地内容并联系处理",
                        })
                    if raced["definition_hash"] != definition_hash:
                        raise HTTPException(status_code=409, detail={
                            "code": "IMPORT_CONFLICT",
                            "message": "同一 importKey 首次导入的是另一份定义；本次导入被拒绝",
                            "existingReportId": raced["report_id"],
                        })
                    return {"reportId": raced["report_id"], "imported": False,
                            "version": int(report["current_version"]),
                            "definitionHash": raced["definition_hash"]}
                _store.create_report(report_id, body.name or "导入报表", user,
                                     body.template, now_iso, conn=conn)
                conn.execute(
                    "UPDATE report_versions SET settings_json = ?, schema_version = 1,"
                    " content_hash = ?, row_version = 1 WHERE report_id = ? AND version = 1",
                    (json.dumps({"name": body.name}, ensure_ascii=False),
                     canonical_sha256({"settings": {"name": body.name},
                                       "definition": body.template}), report_id))
                conn.execute(
                    "UPDATE reports SET settings_json = ?, row_version = 1 WHERE report_id = ?",
                    (json.dumps({"name": body.name}, ensure_ascii=False), report_id))
                _store.replace_dependencies(
                    report_id, 1, workspace._dependency_rows(body.template),
                    now_iso, conn=conn)
                _store.insert_import(user, import_key, report_id, definition_hash,
                                     now_iso, conn=conn)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 — 并发唯一键竞争：重读按幂等处理
            _logger.error("import race report=%s type=%s", report_id, type(exc).__name__,
                          exc_info=True)
            existing = _store.get_import(user, import_key)
            if existing is not None:
                report = _store.get_report(existing["report_id"])
                if report is not None and existing["definition_hash"] == definition_hash:
                    return {"reportId": existing["report_id"], "imported": False,
                            "version": int(report["current_version"]),
                            "definitionHash": existing["definition_hash"]}
            raise HTTPException(status_code=500, detail={
                "code": "IMPORT_FAILED", "message": "导入失败，请重试"}) from exc
        return {"reportId": report_id, "imported": True, "version": 1,
                "definitionHash": definition_hash, "sourceDefinitionHash": definition_hash}

    # ------------------------------------------------------------------
    # 报表与定义
    # ------------------------------------------------------------------

    @app.post("/api/reports")
    async def create_report(body: CreateReportBody, request: Request,
                            user: str = Query("tester")) -> dict:
        # 复审第九轮（A）：所有创建/修改业务记录的写入口统一身份守卫。
        _require_identity(user)
        # A1（20261217 补修）：归属取可信身份——body.owner 的默认值/传入值
        # 不能覆盖当前认证用户。
        report_id = f"rpt-{uuid.uuid4().hex[:10]}"
        # 二次补修第2关：首次写入前经过统一结构校验（ERROR 拒绝；空白/占位 WARNING 允许）
        issues = validate_full_definition(body.template, settings={"name": body.name})
        errors = [i for i in issues if i.get("severity") == "ERROR"]
        if errors:
            raise HTTPException(status_code=422, detail={
                "code": "REPORT_SCHEMA_INVALID", "message": "；".join(
                    e.get("message") or "" for e in errors[:5]), "issues": issues})
        definition = json.loads(json.dumps(body.template))
        settings_payload = {"name": body.name}
        content_hash = canonical_sha256({"settings": settings_payload,
                                         "definition": definition})
        with _store.transaction() as conn:
            _store.create_report(report_id, body.name, user, definition,
                                 clock.iso(clock.now()), conn=conn)
            conn.execute(
                "UPDATE report_versions SET settings_json = ?, schema_version = 1,"
                " content_hash = ?, row_version = 1 WHERE report_id = ? AND version = 1",
                (json.dumps(settings_payload, ensure_ascii=False), content_hash, report_id))
            conn.execute(
                "UPDATE reports SET settings_json = ?, row_version = 1 WHERE report_id = ?",
                (json.dumps(settings_payload, ensure_ascii=False), report_id))
            _store.replace_dependencies(
                report_id, 1, workspace._dependency_rows(definition),
                clock.iso(clock.now()), conn=conn)
        return {"reportId": report_id, "version": 1}

    @app.post("/api/reports/import")
    async def import_report_route(body: ImportReportBody, request: Request,
                                  user: str = Query("tester")) -> dict:
        _require_identity(user)
        trace = _trace_of(request)
        if trace is not None:
            trace.observe("report_resolved", summary="导入请求：按 importKey 建立或复用服务端报表")
        return _import_report(body, user)

    @app.get("/api/reports")
    async def list_reports(user: str = Query("tester")) -> dict:
        _require_identity(user)  # A1：生产读 fail closed

        records = _store.list_reports(None)
        return {"reports": [
            {"reportId": r["report_id"], "name": r["name"], "version": int(r["current_version"]),
             "owner": r["owner"]}
            for r in records if r["owner"] == user
        ]}

    @app.get("/api/reports/{report_id}/versions/{version}")
    async def get_report_version(report_id: str, version: int,
                                 user: str = Query("tester")) -> dict:
        _require_identity(user)

        """复审第九轮（E）：按历史版本读取服务端定义（历史恢复来源）。"""
        workspace.get_report(report_id, user)
        definition = _store.get_definition(report_id, int(version))
        if definition is None:
            raise HTTPException(status_code=404, detail={
                "code": "VERSION_NOT_FOUND", "message": f"设计版本 v{version} 不存在"})
        return {"reportId": report_id, "version": int(version), "template": definition}

    @app.get("/api/reports/{report_id}")
    async def get_report(report_id: str, user: str = Query("tester")) -> dict:
        _require_identity(user)

        state = workspace.read_current(report_id, user)
        supplies = []
        for section in (state["template"] or {}).get("sections") or []:
            supply = workspace.applied_supply(report_id, section.get("id", ""), snapshot=state)
            if supply:
                supplies.append({"targetId": section.get("id"), **supply})
        versions = _store.list_versions(report_id)
        view = _session_view(report_id, user)
        pending = view.get("pendingProposal") if view.get("sessionId") else None
        # §3.6：按 targetId 的已应用预览凭据（关联版本 + 物化载荷 + 公开 proof）。
        applied_previews = workspace.applied_previews(report_id, user, snapshot=state)
        return {**state, "supplies": supplies, "versions": versions,
                "pendingProposal": pending, "appliedPreviews": applied_previews}

    def _saved_definition_response(report_id: str, result: dict) -> dict:
        definition = _store.get_definition(report_id, int(result["revision"])) or {}
        snapshot = {"version": int(result["revision"]), "template": definition}
        supplies = []
        for section in definition.get("sections") or []:
            supply = workspace.applied_supply(report_id, section.get("id", ""), snapshot=snapshot)
            if supply:
                supplies.append({"targetId": section.get("id"), **supply})
        return {"reportId": report_id, "version": result["revision"],
                "rowVersion": result["rowVersion"], "changed": result["changed"],
                "replayed": result.get("replayed", False), "template": definition,
                "supplies": supplies,
                "appliedPreviews": workspace.applied_previews(report_id, snapshot=snapshot)}

    @app.post("/api/reports/{report_id}/definitions")
    async def save_definition(report_id: str, body: SaveDefinitionBody, request: Request,
                              user: str = Query("tester")) -> dict:
        _require_identity(user)
        trace = _trace_of(request)
        if fixtures["save_failures"] > 0:
            fixtures["save_failures"] -= 1
            raise HTTPException(status_code=500, detail={
                "code": "SAVE_INJECTED_FAILURE",
                "message": "受控注入的人工保存失败（测试夹具）"})
        if trace is not None:
            trace.bind(report_id=report_id)
            trace.observe("report_resolved", summary="报表存在且有权访问")
        # M01（20261216）：人工保存收敛到统一保存实现（回执优先/两版本/锁）。
        # 兼容映射：template=definition、baseVersion=expectedRevision；rowVersion
        # 由报表当前值提供（旧协议无 rowVersion 字段），requestId 缺省时保持旧
        # 语义（无幂等回执，仅 CAS）。跨用户/过期仍然 403/409。
        record = _store.get_report(report_id)
        if record is None:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"报表不存在：{report_id}"})
        current_row_version = int(record.get("row_version") or 1)
        # 二次补修第2关：旧保存双键冲突——requestId 与 idempotencyKey 同时
        # 提供且不同返回 422；旧调用省略键时仍走原 CAS。
        if body.requestId and body.idempotencyKey \
                and body.requestId != body.idempotencyKey:
            raise HTTPException(status_code=422, detail={
                "code": "IDEMPOTENCY_KEY_CONFLICT",
                "message": "requestId 与 idempotencyKey 同时提供但不同；请只使用其中一个"})
        # 二次补修第2关：idempotencyKey 是 requestId 的旧别名（同时提供且相同
        # 或仅提供 idempotencyKey 时兼容为 requestId）
        # A3（20261217 补修）：带恢复参数的旧保存同样由服务端按来源版本解析
        # 定义/设置——客户端定义或设置与来源不一致即 422，不信任冒充内容。
        if not body.requestId and body.idempotencyKey:
            body.requestId = body.idempotencyKey  # 旧别名兼容
        cleanup = body.bindingCleanup or None
        try:
            result = workspace.save_draft(
                report_id, actor=user,
                expected_revision=int(body.baseVersion),
                expected_row_version=current_row_version,
                definition=body.template,
                request_id=body.requestId,
                change_comment=body.summary or "页面人工保存",
                restore_of_revision=body.restoreOfVersion,
                binding_cleanup=cleanup,
                legacy_request=True,
            )
        except component_workspace.SourceRevisionNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": "恢复来源修订不存在"})
        except ReportNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"报表不存在：{report_id}"})
        except ReportForbidden:
            raise HTTPException(status_code=403, detail={
                "code": "REPORT_FORBIDDEN", "message": f"无权访问报表：{report_id}"})
        except VersionConflict as exc:
            code = "REPORT_STATE_CONFLICT" if isinstance(exc, sqlite_store.RowVersionConflict) \
                else "VERSION_CONFLICT"
            raise HTTPException(status_code=409, detail={"code": code, "message": str(exc)})
        except component_workspace.ReportStateConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_STATE_CONFLICT", "message": str(exc)})
        except component_workspace.IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "IDEMPOTENCY_CONFLICT", "message": str(exc)})
        except component_workspace.SchemaInvalid as exc:
            raise HTTPException(status_code=422, detail={
                "code": "REPORT_SCHEMA_INVALID", "message": str(exc),
                "issues": exc.issues})
        except component_workspace.CleanupRequired as exc:
            raise HTTPException(status_code=422, detail={
                "code": "BINDING_CLEANUP_REQUIRED", "message": str(exc),
                "cleanupPlan": exc.plan})
        except component_workspace.CleanupStale as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_REVISION_CONFLICT", "message": str(exc)})
        # 二次补修第2关：旧保存响应按回执修订读取模板（模板与版本同源）
        if trace is not None:
            trace.finish("completed", summary=f"人工保存提交，v{result['revision']}")
        return _saved_definition_response(report_id, result)

    @app.get("/api/reports/{report_id}/definitions/by-request/{request_id}")
    async def definition_receipt(report_id: str, request_id: str,
                                 restore_of_version: int | None = None,
                                 user: str = Query("tester")) -> dict:
        _require_identity(user)
        workspace.get_report(report_id, user)
        operation = "design.restore" if restore_of_version is not None else "design.save"
        resource = f"{report_id}:{restore_of_version}" if restore_of_version is not None else report_id
        receipt = _store.get_write_receipt(user, operation, resource, request_id)
        if receipt is None:
            raise HTTPException(status_code=404, detail={
                "code": "RECEIPT_NOT_FOUND", "message": "尚未找到此请求的成功回执"})
        result = {**receipt["result"], "replayed": True}
        return _saved_definition_response(report_id, result)

    # ------------------------------------------------------------------
    # 展示设计会话
    # ------------------------------------------------------------------

    def _session_view(report_id: str, user: str, create: bool = False,
                      target_id: str | None = None) -> dict:
        state = workspace.read_current(report_id, user)
        if create:
            session_id = _store.get_or_create_session(
                report_id, "component", clock.iso(clock.now()), user=user)
        else:
            # M03（修改方案 M03）：GET 只读不创建；会话在显式发送入口创建。
            existing = _store.get_session(report_id, "component", user=user)
            session_id = str(existing["session_id"]) if existing else None
        if session_id is None:
            if target_id is not None:
                # G4-T2：合法目标没聊过也返回 200 空线程（不为其创建会话）。
                return {
                    "sessionId": None, "targetId": target_id,
                    "reportVersion": int(state["version"]),
                    "messages": [], "pendingProposal": None, "activeRequest": None,
                }
            return {
                "sessionId": None,
                "reportVersion": int(state["version"]),
                "messages": [], "pendingProposal": None, "activeRequest": None,
            }
        # G4-T2：带 targetId 时按组件线程读（消息/草案/问题/Trace 同一归属）；
        # 省略保持旧响应语义（报表详情现有调用不受影响）。
        scoped = target_id is not None
        if scoped:
            messages = _store.list_messages_for_target(session_id, target_id)
            proposal = _store.proposal_waiting_for_target(session_id, "component", target_id)
        else:
            messages = _store.list_messages(session_id)
            proposal = _store.current_proposal(session_id, "component")
        pending = None
        if proposal is not None:
            pending = {
                "proposalId": proposal["proposal_id"],
                "proposalRevision": int(proposal["current_revision"]),
                "targetId": proposal["target_id"],
                "baseVersion": int(proposal["base_version"]),
                "status": proposal["status"],
            }
            revision = _store.get_revision(proposal["proposal_id"], int(proposal["current_revision"]))
            if revision is not None:
                pending["summary"] = revision.get("summary") or ""
                pending["reply"] = PREVIEW_READY_REPLY
        # 已存的候选回复可能含「已修改」，展示时按草案身份还原为预览提示。
        for message in messages:
            preview = (message.get("payload") or {}).get("proposal")
            if message["role"] != "agent" or not preview:
                continue
            waiting = (
                pending
                and pending["proposalId"] == preview.get("proposalId")
                and pending["proposalRevision"] == preview.get("proposalRevision")
            )
            message["content"] = PREVIEW_READY_REPLY if waiting else "已生成预览。"
        # 最近一次未终结请求（R5 断流恢复：页面按请求身份读回状态）。
        # P04（20261215复审）：WAITING_CLARIFICATION 时附当前问题权威信息，
        # 供全新context/丢本地缓存/服务端已问final丢失时按权威恢复（不另建问题存储）。
        active = (_store.active_request_for_target(session_id, target_id)
                  if scoped else _store.active_request_for_session(session_id))
        last_request = None
        if active is not None:
            last_request = {"requestId": active["request_id"], "status": active["status"],
                            "targetId": active["target_id"],
                            "baseVersion": active.get("base_version"),
                            "originalMsgId": active["original_msg_id"]}
            if active.get("status") == "WAITING_CLARIFICATION" and active.get("question_id"):
                last_request["question"] = {
                    "questionId": active.get("question_id"),
                    "text": active.get("question_text"),
                    "conditions": active.get("conditions") or {},
                }
        out = {
            "sessionId": session_id,
            "reportVersion": int(state["version"]),
            "messages": [
                {
                    "seq": m["seq"], "role": m["role"], "content": m["content"],
                    "requestId": m.get("request_id"),
                    "payload": m.get("payload"),
                    "createdAt": m.get("created_at"),
                }
                for m in messages
            ],
            "pendingProposal": pending,
            "activeRequest": last_request,
        }
        if scoped:
            out["targetId"] = target_id
        return out

    @app.get("/api/reports/{report_id}/component/session")
    async def get_session(report_id: str, user: str = Query("tester"),
                          targetId: str = Query(None)) -> dict:
        _require_identity(user)

        try:
            workspace.get_report(report_id, user)
        except ReportNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"报表不存在：{report_id}"})
        except ReportForbidden:
            raise HTTPException(status_code=403, detail={
                "code": "REPORT_FORBIDDEN", "message": f"无权访问报表：{report_id}"})
        if targetId is not None:
            # G4-T2：目标必须在当前已保存组件集合中；未知目标明确 404。
            state = workspace.read_current(report_id, user)
            if not any(c.get("id") == targetId
                       for c in ((state.get("template") or {}).get("sections") or [])):
                raise HTTPException(status_code=404, detail={
                    "code": "TARGET_NOT_FOUND", "message": f"目标组件不存在：{targetId}"})
        return _session_view(report_id, user, target_id=targetId)

    class _AgentObserver:
        """把业务阶段同时写入 Trace（含 SSE 推送）并绑定业务身份。"""

        def __init__(self, trace) -> None:
            self.trace = trace
            self.session_id: str | None = None

        def stage(self, stage: str, status: str = "ok", summary: str | None = None,
                  **fields: Any) -> None:
            self.trace.bind(
                request_id=fields.get("requestId"),
                target_id=fields.get("targetId"),
            )
            if self.session_id is not None:
                self.trace.bind(session_id=self.session_id)
            self.trace.observe(stage, status=status, summary=summary, **fields)

        async def model_delta(self, text: str, call_index: int) -> None:
            await self._on_delta(text, call_index)

    @app.post("/api/reports/{report_id}/component/chat")
    async def chat(report_id: str, body: ChatBody, request: Request,
                   user: str = Query("tester")) -> dict:
        _require_identity(user)
        trace = _trace_of(request)
        observer = None
        if trace is not None:
            trace.bind(report_id=report_id, client_message_id=body.clientMessageId)
            view = _session_view(report_id, user, create=True)
            session_id = view["sessionId"]
            trace.bind(session_id=session_id)
            trace.observe("report_resolved", summary="报表存在且有权访问")
            observer = _AgentObserver(trace)
            observer.session_id = session_id
        try:
            result = await agent.handle_message(
                report_id, user, body.model_dump(), observer=observer,
                trace_id=trace.trace_id if trace else None,
            )
        except (ReportNotFound, ReportForbidden, DesignAgentError, ExecutionSuperseded):
            raise
        if trace is not None:
            trace.bind(request_id=result.get("requestId"),
                       target_id=(result.get("proposal") or {}).get("targetId"))
        return result

    # ------------------------------------------------------------------
    # R5：状态读回（断流核对，不调用模型）
    # ------------------------------------------------------------------

    def _request_view(record: dict, user: str) -> dict:
        trace_run = _store.find_trace_run_by_request(record["request_id"])
        trace_id = trace_run["trace_id"] if trace_run else None
        if trace_id is not None and trace_service.get_trace(trace_id, user) is None:
            trace_id = None  # 跨用户不可见
        payload: dict = {
            "requestId": record["request_id"],
            "status": record.get("status"),
            "targetId": record.get("target_id"),
            "baseVersion": record.get("base_version"),
            "originalMsgId": record.get("original_msg_id"),
            "traceId": trace_id,
            "failureReason": record.get("failure_reason"),
        }
        result = record.get("result")
        if isinstance(result, dict):
            payload["result"] = {key: value for key, value in result.items()
                                 if key != "requirementCheckpoint"}
        question_id = record.get("question_id")
        if record.get("status") == "WAITING_CLARIFICATION" and question_id:
            payload["question"] = {"questionId": question_id,
                                   "text": record.get("question_text"),
                                   "conditions": record.get("conditions") or {}}
        return payload

    def _read_request(report_id: str, user: str, record: dict | None) -> dict:
        workspace.get_report(report_id, user)
        if record is None or record.get("report_id") != report_id or record.get("mode") != "component":
            raise HTTPException(status_code=404, detail={
                "code": "REQUEST_NOT_FOUND", "message": "请求不存在或不属于该报表"})
        return _request_view(record, user)

    @app.get("/api/reports/{report_id}/component/requests/{request_id}")
    async def read_request(report_id: str, request_id: str,
                           user: str = Query("tester")) -> dict:
        _require_identity(user)

        return _read_request(report_id, user, _store.get_request(request_id))

    @app.get("/api/reports/{report_id}/component/requests/by-message/{client_message_id}")
    async def read_request_by_message(report_id: str, client_message_id: str,
                                      user: str = Query("tester")) -> dict:
        _require_identity(user)

        workspace.get_report(report_id, user)
        # A1（20261217 补修）：按消息查请求是 GET——只读查询个人会话，
        # 未命中返回约定空结果，不再创建会话行。
        session = _store.get_session(report_id, "component", user=user)
        if session is None:
            return _read_request(report_id, user, None)
        session_id = str(session["session_id"])
        message = _store.find_message_by_client_id(session_id, client_message_id)
        record = None
        if message is not None:
            request_id = message.get("request_id") or (message.get("payload") or {}).get("requestId")
            if request_id:
                record = _store.get_request(request_id)
        return _read_request(report_id, user, record)

    # ------------------------------------------------------------------
    # R5：SSE 流式入口（与 JSON 入口同一业务函数）
    # ------------------------------------------------------------------

    def _sse_format(event: str, payload: dict) -> str:
        seq = payload.get("seq")
        data = json.dumps(payload, ensure_ascii=False)
        lines = [f"event: {event}"]
        if seq is not None:
            lines.append(f"id: {payload.get('traceId')}:{seq}")
        lines.append(f"data: {data}")
        return "\n".join(lines) + "\n\n"

    @app.post("/api/reports/{report_id}/component/chat/stream")
    async def chat_stream(report_id: str, body: ChatBody, request: Request,
                          user: str = Query("tester")) -> StreamingResponse:
        _require_identity(user)
        trace = _trace_of(request)
        started = time.monotonic()
        queue: asyncio.Queue = asyncio.Queue(maxsize=512)
        sse_counter = {"n": 0}

        def emit(event: str, data: dict, seq: int | None = None) -> None:
            sse_counter["n"] += 1
            envelope = {
                "traceId": trace.trace_id,
                "seq": seq if seq is not None else sse_counter["n"],
                "clientMessageId": body.clientMessageId,
                "requestId": trace.request_id,
                "sessionId": trace.session_id,
                "reportId": report_id,
                "targetId": trace.target_id,
                "elapsedMs": round((time.monotonic() - started) * 1000),
                "data": data,
            }
            try:
                queue.put_nowait((event, envelope))
            except asyncio.QueueFull:
                _logger.error("trace=%s sse queue full, event dropped", trace.trace_id)

        if trace is not None:
            trace.sse_emit = emit
        # 预检（SSE 之前）：报表存在性与访问权；失败返回原 HTTP JSON 错误（带 traceId）。
        try:
            workspace.get_report(report_id, user)
        except ReportNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"报表不存在：{report_id}"})
        except ReportForbidden:
            raise HTTPException(status_code=403, detail={
                "code": "REPORT_FORBIDDEN", "message": f"无权访问报表：{report_id}"})
        session_id = _store.get_or_create_session(
            report_id, "component", clock.iso(clock.now()), user=user)
        if trace is not None:
            trace.bind(report_id=report_id, session_id=session_id,
                       client_message_id=body.clientMessageId)
            trace.observe("report_resolved", summary="报表存在且有权访问（流式入口预检通过）")

        delta_buffer = {"text": "", "last": 0.0, "callIndex": 1}
        delta_events = {"count": 0}

        async def flush_deltas() -> None:
            if delta_buffer["text"]:
                piece = delta_buffer["text"]
                delta_buffer["text"] = ""
                delta_buffer["last"] = time.monotonic()
                emit("model_output_delta", {
                    "channel": "content", "text": piece,
                    "modelCallIndex": delta_buffer["callIndex"],
                })

        observer = _AgentObserver(trace)
        observer.session_id = session_id

        async def observer_model_delta(text: str, call_index: int) -> None:
            # 公开正文增量：限量合并 + 节流；结束后由 run_business 统一 flush。
            delta_buffer["text"] += text
            delta_buffer["callIndex"] = call_index
            now = time.monotonic()
            if now - delta_buffer["last"] >= _SSE_DELTA_THROTTLE_SECONDS:
                await flush_deltas()

        observer._on_delta = observer_model_delta  # noqa: SLF001 — 同模块内接线

        async def run_business() -> None:
            try:
                result = await agent.handle_message(
                    report_id, user, body.model_dump(), observer=observer,
                    trace_id=trace.trace_id,
                )
                trace.bind(request_id=result.get("requestId"),
                           target_id=(result.get("proposal") or {}).get("targetId"))
                await flush_deltas()
                emit("final", {"result": result})
                failure = result.get("failure") or {}
                if result.get("status") == "FAILED":
                    trace.finish("failed", error_code=failure.get("code"), error_message=failure.get("reason"))
                else:
                    trace.finish("completed", summary=f"流式完成 status={result.get('status')}")
            except asyncio.CancelledError:
                # R5.8/5.9：取消不回滚已提交内容；撤销未完成执行的资格。
                trace.finish("cancelled", summary="连接断开，本轮已取消")
                if trace.request_id:
                    _store.interrupt_request(trace.request_id, clock.iso(clock.now()))
                raise
            except Exception as exc:  # noqa: BLE001
                try:
                    await flush_deltas()
                except Exception:  # noqa: BLE001
                    pass
                code = getattr(exc, "code", "INTERNAL_ERROR")
                emit("error", {"code": code, "message": redact(str(exc))[:300],
                               "retryable": True, "requestId": trace.request_id})
                trace.finish("failed", error_code=code, error_message=str(exc))
            finally:
                queue.put_nowait(None)

        async def event_stream():
            task = asyncio.create_task(run_business())
            # 后台任务强引用：断连后 event_stream 帧销毁，若无模块级引用任务会被
            # GC 掉，请求就永远停在 PROCESSING（关卡 B：断连不取消、按 ID 读回）。
            _background_tasks.add(task)
            task.add_done_callback(_background_tasks.discard)
            try:
                while True:
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=_SSE_KEEPALIVE_SECONDS)
                    except asyncio.TimeoutError:
                        # 空闲保活：SSE 注释行，不是业务事件（R5.4）。
                        yield ": keep-alive\n\n"
                        continue
                    if item is None:
                        break
                    event, payload = item
                    yield _sse_format(event, payload)
            finally:
                # 复审第七轮（关卡 B）：SSE 断开不再直接 cancel——业务任务继续
                # 在后台完成并按请求 ID 读回恢复（§13.2 前端断连处理）。
                # 只有显式停止端点才真正取消执行。
                pass

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ------------------------------------------------------------------
    # 草案预览/应用/放弃
    # ------------------------------------------------------------------

    @app.post("/api/reports/{report_id}/component/proposals/{proposal_id}/preview")
    async def preview_proposal(report_id: str, proposal_id: str, body: RevisionBody,
                               request: Request, user: str = Query("tester")) -> dict:
        _require_identity(user)
        trace = _trace_of(request)
        try:
            result = await workspace.preview_revision(report_id, user, proposal_id,
                                                      int(body.proposalRevision),
                                                      renderer=agent.renderer)
        except ApplyRejected as exc:
            raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)})
        if trace is not None:
            trace.finish("completed", summary=f"预览 r{body.proposalRevision}")
        return result

    @app.post("/api/reports/{report_id}/component/proposals/{proposal_id}/apply")
    async def apply_proposal(report_id: str, proposal_id: str, body: ApplyBody,
                             request: Request, user: str = Query("tester")) -> dict:
        _require_identity(user)
        trace = _trace_of(request)
        try:
            receipt = workspace.apply_revision(
                report_id=report_id, user=user, proposal_id=proposal_id,
                revision=int(body.proposalRevision), base_version=int(body.baseVersion),
                idempotency_key=body.idempotencyKey,
            )
        except ApplyRejected as exc:
            raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)})
        if trace is not None:
            trace.observe("apply_committed",
                          summary=f"应用已提交 v{receipt.get('appliedVersion')} changed={receipt.get('changed')}",
                          version=receipt.get("appliedVersion"), changed=receipt.get("changed"))
            trace.finish("completed", summary="应用完成")
        return receipt

    @app.post("/api/reports/{report_id}/component/proposals/{proposal_id}/discard")
    async def discard_proposal(report_id: str, proposal_id: str, body: DiscardBody,
                               user: str = Query("tester")) -> dict:
        _require_identity(user)
        try:
            return workspace.discard_proposal(report_id, user, proposal_id, body.expectedRevision)
        except ApplyRejected as exc:
            raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)})

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # M01/M02/M03（20261216 任务书 A 批）：/smartReport/design/* 公共入口。
    # 薄 Adapter：调用统一保存实现，不在路由重写事务；响应 code/message/data/success。
    # ------------------------------------------------------------------

    def _design_get_payload(report_id: str, actor: str) -> dict:
        state = workspace.read_current(report_id, actor)
        revision_row = _store.get_design_revision(report_id, int(state["version"]))
        dependencies = _store.list_dependencies(report_id, int(state["version"]))
        return {
            "reportId": report_id,
            "revision": state["version"],
            "rowVersion": state["rowVersion"],
            "schemaVersion": state["schemaVersion"],
            "draftState": "CONFIRMED" if state["confirmed"] else "EDITABLE",
            "settings": state["settings"] if state["settings"] is not None else {},
            "definition": state["template"],
            "contentHash": (revision_row or {}).get("content_hash"),
            "dependencies": dependencies,
            "issues": [],
        }

    def _design_guard(report_id: str, actor: str) -> None:
        try:
            workspace.get_report(report_id, actor)
        except ReportNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"报表不存在：{report_id}"})
        except ReportForbidden:
            raise HTTPException(status_code=403, detail={
                "code": "REPORT_ACCESS_DENIED", "message": f"无权访问报表：{report_id}"})

    class SmartDesignSaveBody(BaseModel):
        requestId: str = Field(min_length=1, pattern=r"\S")
        reportId: str
        expectedRevision: int
        expectedRowVersion: int
        settings: dict | None = None
        definition: dict
        changeComment: str = ""
        restoreOfRevision: int | None = None
        bindingCleanup: dict | None = None

    class SmartDesignStateBody(BaseModel):
        requestId: str = Field(min_length=1, pattern=r"\S")
        reportId: str
        expectedRowVersion: int

    class SmartDesignRestoreBody(BaseModel):
        requestId: str = Field(min_length=1, pattern=r"\S")
        reportId: str
        sourceRevision: int
        expectedRevision: int
        expectedRowVersion: int
        changeComment: str = "历史恢复"
        bindingCleanup: dict | None = None

    @app.get("/smartReport/design/get")
    async def smart_design_get(report_id: str, user: str = Query("")) -> JSONResponse:
        _require_identity(user)  # M03：生产未配认证时读也 fail closed
        ctx = build_access_context(user)
        _design_guard(report_id, ctx.actor)
        return JSONResponse(content={"code": 200, "message": "操作成功", "success": True,
                                     "data": _design_get_payload(report_id, ctx.actor)})

    @app.post("/smartReport/design/save")
    async def smart_design_save(body: SmartDesignSaveBody, request: Request,
                                user: str = Query("")) -> JSONResponse:
        _require_identity(user)  # M03：生产未配认证 fail closed
        ctx = build_access_context(user)
        _design_guard(body.reportId, ctx.actor)
        try:
            result = workspace.save_draft(
                body.reportId, actor=ctx.actor,
                expected_revision=int(body.expectedRevision),
                expected_row_version=int(body.expectedRowVersion),
                definition=body.definition,
                settings=body.settings,
                settings_provided="settings" in body.model_fields_set,
                request_id=body.requestId,
                change_comment=body.changeComment or "页面人工保存",
                restore_of_revision=body.restoreOfRevision,
                binding_cleanup=body.bindingCleanup,
            )
        except component_workspace.SourceRevisionNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": "恢复来源修订不存在"})
        except ReportNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": "报表不存在"})
        except ReportForbidden:
            raise HTTPException(status_code=403, detail={
                "code": "REPORT_ACCESS_DENIED", "message": "无权访问报表"})
        except sqlite_store.VersionConflict as exc:
            code = "REPORT_STATE_CONFLICT" if isinstance(exc, sqlite_store.RowVersionConflict) \
                else "REPORT_REVISION_CONFLICT"
            raise HTTPException(status_code=409, detail={"code": code, "message": str(exc)})
        except component_workspace.ReportStateConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_STATE_CONFLICT", "message": str(exc)})
        except component_workspace.IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "IDEMPOTENCY_CONFLICT", "message": str(exc)})
        except component_workspace.SchemaInvalid as exc:
            raise HTTPException(status_code=422, detail={
                "code": "REPORT_SCHEMA_INVALID", "message": str(exc), "issues": exc.issues})
        except component_workspace.CleanupRequired as exc:
            raise HTTPException(status_code=422, detail={
                "code": "BINDING_CLEANUP_REQUIRED", "message": str(exc),
                "cleanupPlan": exc.plan})
        except component_workspace.CleanupStale as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_REVISION_CONFLICT", "message": str(exc)})
        return JSONResponse(content={"code": 200, "message": "保存成功", "success": True,
                                     "data": result})

    @app.post("/smartReport/design/confirm")
    async def smart_design_confirm(body: SmartDesignStateBody, user: str = Query("")) -> JSONResponse:
        _require_identity(user)  # M03：生产未配认证 fail closed
        ctx = build_access_context(user)
        _design_guard(body.reportId, ctx.actor)
        try:
            result = workspace.confirm_draft(
                body.reportId, actor=ctx.actor,
                expected_row_version=int(body.expectedRowVersion),
                request_id=body.requestId)
        except sqlite_store.RowVersionConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_STATE_CONFLICT", "message": str(exc)})
        except component_workspace.IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "IDEMPOTENCY_CONFLICT", "message": str(exc)})
        return JSONResponse(content={"code": 200, "message": "已确认", "success": True,
                                     "data": result})

    @app.post("/smartReport/design/reopen")
    async def smart_design_reopen(body: SmartDesignStateBody, user: str = Query("")) -> JSONResponse:
        _require_identity(user)  # M03：生产未配认证 fail closed
        ctx = build_access_context(user)
        _design_guard(body.reportId, ctx.actor)
        try:
            result = workspace.reopen_draft(
                body.reportId, actor=ctx.actor,
                expected_row_version=int(body.expectedRowVersion),
                request_id=body.requestId)
        except sqlite_store.RowVersionConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_STATE_CONFLICT", "message": str(exc)})
        except component_workspace.IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "IDEMPOTENCY_CONFLICT", "message": str(exc)})
        return JSONResponse(content={"code": 200, "message": "已解锁", "success": True,
                                     "data": result})

    @app.post("/smartReport/design/restore")
    async def smart_design_restore(body: SmartDesignRestoreBody, user: str = Query("")) -> JSONResponse:
        _require_identity(user)  # M03：生产未配认证 fail closed
        ctx = build_access_context(user)
        _design_guard(body.reportId, ctx.actor)
        try:
            result = workspace.save_draft(
                body.reportId, actor=ctx.actor,
                expected_revision=int(body.expectedRevision),
                expected_row_version=int(body.expectedRowVersion),
                definition=None,
                request_id=body.requestId,
                change_comment=body.changeComment or f"历史恢复 v{body.sourceRevision}",
                restore_of_revision=int(body.sourceRevision),
                binding_cleanup=body.bindingCleanup,
            )
        except component_workspace.SourceRevisionNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"恢复来源修订不存在：v{body.sourceRevision}"})
        except sqlite_store.VersionConflict as exc:
            code = "REPORT_STATE_CONFLICT" if isinstance(exc, sqlite_store.RowVersionConflict) \
                else "REPORT_REVISION_CONFLICT"
            raise HTTPException(status_code=409, detail={"code": code, "message": str(exc)})
        except component_workspace.ReportStateConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_STATE_CONFLICT", "message": str(exc)})
        except component_workspace.IdempotencyConflict as exc:
            raise HTTPException(status_code=409, detail={
                "code": "IDEMPOTENCY_CONFLICT", "message": str(exc)})
        except component_workspace.CleanupRequired as exc:
            raise HTTPException(status_code=422, detail={
                "code": "BINDING_CLEANUP_REQUIRED", "message": str(exc),
                "cleanupPlan": exc.plan})
        except component_workspace.CleanupStale as exc:
            raise HTTPException(status_code=409, detail={
                "code": "REPORT_REVISION_CONFLICT", "message": str(exc)})
        except component_workspace.SchemaInvalid as exc:
            raise HTTPException(status_code=422, detail={
                "code": "REPORT_SCHEMA_INVALID", "message": str(exc), "issues": exc.issues})
        return JSONResponse(content={"code": 200, "message": "恢复成功", "success": True,
                                     "data": result})

    @app.get("/smartReport/design/revision/get")
    async def smart_design_revision_get(report_id: str, revision: int,
                                        user: str = Query("")) -> JSONResponse:
        _require_identity(user)
        ctx = build_access_context(user)
        _design_guard(report_id, ctx.actor)
        record = _store.get_design_revision(report_id, int(revision))
        if record is None:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"修订不存在：v{revision}"})
        return JSONResponse(content={"code": 200, "message": "操作成功", "success": True, "data": {
            "reportId": report_id, "revision": int(record["version"]),
            "settings": record.get("settings") or {},
            "definition": record.get("definition") or {},
            "contentHash": record.get("content_hash"),
            "changeSource": record.get("source"),
            "restoredFrom": record.get("restored_from"),
            "createdAt": record.get("created_at"),
        }})

    # R3：追踪查询
    # ------------------------------------------------------------------

    @app.get("/api/reports/{report_id}/traces/failed")
    async def list_failed_traces(report_id: str, user: str = Query("tester"),
                                 limit: int = Query(10, ge=1, le=50)) -> dict:
        _require_identity(user)
        workspace.get_report(report_id, user)
        rows = _store.list_failed_traces(report_id, user, limit)
        return {"traces": [{"traceId": row["trace_id"], "finishedAt": row["finished_at"]}
                           for row in rows]}

    @app.get("/api/traces/{trace_id}")
    async def get_trace(trace_id: str, user: str = Query("tester"),
                        afterSeq: int = 0, limit: int = 100) -> dict:
        _require_identity(user)  # 二次补修第1关：生产读 fail closed
        data = trace_service.get_trace(trace_id, user)
        if data is None:
            run = _store.get_trace_run(trace_id)
            if run is not None:
                raise HTTPException(status_code=403, detail={
                    "code": "TRACE_FORBIDDEN", "message": "无权查看该追踪记录"})
            raise HTTPException(status_code=404, detail={
                "code": "TRACE_NOT_FOUND", "message": f"追踪不存在：{trace_id}"})
        events = _store.list_trace_events(trace_id, after_seq=int(afterSeq), limit=int(limit))
        return {"run": data["run"], "events": events}

    # ------------------------------------------------------------------
    # 系统
    # ------------------------------------------------------------------

    @app.get("/api/system/info")
    async def system_info() -> dict:
        if fixtures["mode_override"] is not None:
            return {**_mode_info(), **fixtures["mode_override"]}
        return _mode_info()

    def _mode_info() -> dict:
        return {
            "agentImpl": _settings.agent_impl,
            "implLabel": _settings.impl_label,
            "model": _settings.design_model,
            "modelEffective": "fake-script" if not _settings.real_model_mode else _settings.design_model,
            "mode": "component",
            "simulatedOnly": True,
            "modelAvailable": _settings.model_available,
            "configured": bool(_settings.llm_api_key) if _settings.real_model_mode else True,
            "missingConfig": _settings.missing_config,
            "testSupport": _settings.test_support,
            "renderConfigured": agent.renderer is not None,
            "renderAuto": getattr(_settings, "render_auto", True),
            "renderBaseUrl": _settings.render_base_url,
            "logPath": str(log_path),
        }

    # ------------------------------------------------------------------
    # 关卡 E：发布快照、切换与模拟运行（首版：手动触发，不注册调度）
    # ------------------------------------------------------------------

    def _publication_view(record: dict, include_snapshot: bool = False) -> dict:
        view = {
            "publicationId": record["publication_id"],
            "reportId": record["report_id"],
            "label": record["label"],
            "designVersion": int(record["design_version"]),
            "comment": record.get("comment"),
            "author": record.get("author"),
            "sampleMode": bool(record.get("sample_mode")),
            "active": bool(record.get("active")),
            "enabled": bool(record.get("enabled")),
            "createdAt": record["created_at"],
        }
        if include_snapshot:
            view["snapshot"] = record.get("snapshot") or {}
        return view

    def _check_snapshot_definition(definition: dict, sample_mode: bool = False) -> list[str]:
        """发布前校验（关卡 E2/复审第七轮）：结构 + 必填/空/失败/演示许可。

        - 悬空引用/未知槽位/无效结构：拒绝；
        - 已绑定槽位离线结果空/失败：拒绝（不得用模拟值通过，§15 场景 8）；
        - 未绑定的必填槽位：未声明演示许可（sampleMode）时拒绝；
        - 未绑定的非必填槽位：允许演示，发布快照带演示标识。
        """
        from app.services.component_contract import check_slot_contract
        from app.services.offline_binding import offline_result_for_slot
        errors = []
        for section in definition.get("sections") or []:
            if not isinstance(section, dict) or not section.get("id"):
                errors.append("存在缺少 ID 的组件")
                continue
            error = check_slot_contract(section)
            if error:
                errors.append(f"组件 {section['id']}：{error}")
                continue
            for slot in section.get("dataSlots") or []:
                if not isinstance(slot, dict) or not slot.get("id"):
                    continue
                result = offline_result_for_slot(section, slot)
                if result.get("source") == "bound":
                    if result.get("status") == "error":
                        errors.append(f"组件 {section['id']} 槽位 {slot['id']}："
                                      "绑定查询失败，不得以模拟值通过发布")
                    elif result.get("status") == "empty":
                        errors.append(f"组件 {section['id']} 槽位 {slot['id']}："
                                      "绑定查询无数据，不得以模拟值通过发布")
                elif slot.get("required") and not sample_mode:
                    errors.append(f"组件 {section['id']} 槽位 {slot['id']}："
                                  "必填槽位未绑定且未声明演示许可（sampleMode）")
        return errors

    @app.post("/api/reports/{report_id}/publications")
    async def publish_report(report_id: str, body: PublishBody,
                             user: str = Query("tester")) -> dict:
        _require_identity(user)
        workspace.get_report(report_id, user)
        definition = _store.get_definition(report_id, int(body.designVersion))
        if definition is None:
            raise HTTPException(status_code=404, detail={
                "code": "DESIGN_VERSION_NOT_FOUND",
                "message": f"设计版本 v{body.designVersion} 不存在"})
        errors = _check_snapshot_definition(definition, sample_mode=bool(body.sampleMode))
        if errors:
            raise HTTPException(status_code=422, detail={
                "code": "PUBLICATION_INVALID", "message": "；".join(errors[:5])})
        now = clock.iso(clock.now())
        # 三次复审 R23：发布编号分配、插入快照与可选激活置于**同一短写事务**。
        # 激活失败（rowcount=0）抛错回滚，不残留半条发布；activate=False 仅插入
        # 非活动记录，语义与旧快照不变。两连接并发发布由事务串行化保证编号可区分。
        record = {
            "publication_id": f"pub-{uuid.uuid4().hex[:12]}",
            "report_id": report_id,
            "label": None,
            "design_version": int(body.designVersion),
            "comment": body.comment,
            "author": user,
            "snapshot": {"definition": definition,
                         "bindings": {s.get("id"): s.get("dataBindings")
                                      for s in definition.get("sections") or [] if s.get("id")},
                         "simulatedOnly": True,
                         "publishedAt": now},
            "sample_mode": bool(body.sampleMode),
            "active": bool(body.activate),
            "enabled": bool(body.activate and body.enable),
            "created_at": now,
        }
        with _store.transaction() as conn:
            count = _store.count_publications(report_id, conn=conn)
            record["label"] = f"R-{count + 1:03d}"
            _store.insert_publication(record, conn=conn)
            if record["active"]:
                activated = _store.activate_publication(
                    report_id, record["publication_id"], record["enabled"], now, conn=conn)
                if not activated:
                    raise HTTPException(status_code=409, detail={
                        "code": "PUBLICATION_ACTIVATE_FAILED",
                        "message": "激活失败，本次发布已回滚"})
        view = _publication_view(_store.get_publication(record["publication_id"]))
        return {**view, "snapshot": record.get("snapshot") or {}}

    @app.get("/api/reports/{report_id}/publications")
    async def list_publications(report_id: str, user: str = Query("tester")) -> dict:
        _require_identity(user)  # A1：生产读 fail closed

        workspace.get_report(report_id, user)
        return {"reportId": report_id,
                "publications": [_publication_view(r, include_snapshot=True)
                                 for r in _store.list_publications(report_id)]}

    @app.get("/api/reports/{report_id}/publications/{publication_id}")
    async def get_publication_detail(report_id: str, publication_id: str,
                                     user: str = Query("tester")) -> dict:
        """复审第九轮（E）：发布详情读服务端记录（含冻结快照定义）。"""
        _require_identity(user)  # A1：生产读 fail closed
        workspace.get_report(report_id, user)
        record = _store.get_publication(publication_id)
        if record is None or record["report_id"] != report_id:
            raise HTTPException(status_code=404, detail={
                "code": "PUBLICATION_NOT_FOUND", "message": "发布快照不存在"})
        return _publication_view(record, include_snapshot=True)

    @app.post("/api/reports/{report_id}/publications/{publication_id}/activate")
    async def activate_publication(report_id: str, publication_id: str,
                                   body: ActivateBody, user: str = Query("tester")) -> dict:
        _require_identity(user)
        workspace.get_report(report_id, user)
        now = clock.iso(clock.now())
        with _store.transaction() as conn:
            target = _store.get_publication(publication_id, conn=conn)
            if target is None or target["report_id"] != report_id:
                raise HTTPException(status_code=404, detail={
                    "code": "PUBLICATION_NOT_FOUND", "message": "发布快照不存在"})
            # 切换历史发布时，前端显式传两个 null 表示用户看到的是无活动发布。
            if (body.expectedActivePublicationId is not None
                    or "expectedActiveEnabled" in body.model_fields_set):
                current = _store.active_publication(report_id, conn=conn)
                current_id = current["publication_id"] if current else None
                if current_id != body.expectedActivePublicationId:
                    raise HTTPException(status_code=409, detail={
                        "code": "ACTIVE_PUBLICATION_CHANGED",
                        "message": "当前活动发布已变化，请刷新核对后重新确认"})
                if (body.expectedActiveEnabled is not None
                        and (current is None or bool(current["enabled"]) != body.expectedActiveEnabled)):
                    raise HTTPException(status_code=409, detail={
                        "code": "ENABLE_STATE_CHANGED",
                        "message": "当前发布的启用状态已变化，请刷新核对后重新确认"})
            if body.expectedEnabled is not None and bool(target["enabled"]) != body.expectedEnabled:
                raise HTTPException(status_code=409, detail={
                    "code": "ENABLE_STATE_CHANGED",
                    "message": "该发布的启用状态已变化，请刷新核对后重新确认"})
            ok = _store.activate_publication(report_id, publication_id,
                                             bool(body.enable), now, conn=conn)
            if not ok:
                raise HTTPException(status_code=404, detail={
                    "code": "PUBLICATION_NOT_FOUND", "message": "发布快照不存在"})
            view = _publication_view(_store.get_publication(publication_id, conn=conn))
        return {**view, "switchedAt": now}

    @app.post("/api/reports/{report_id}/simulation-runs")
    async def start_simulation_run(report_id: str, body: RunBody,
                                   user: str = Query("tester")) -> dict:
        _require_identity(user)
        workspace.get_report(report_id, user)
        from app.services.simulation_runner import new_run_id, run_publication_snapshot
        run_id = new_run_id()
        now = clock.iso(clock.now())
        # 领取运行与启停/切换串行。只在事务内登记，计算和归档在提交后执行。
        with _store.transaction() as conn:
            if body.publicationId:
                record = _store.get_publication(body.publicationId, conn=conn)
            else:
                record = _store.active_publication(report_id, conn=conn)
            if record is None or record["report_id"] != report_id:
                raise HTTPException(status_code=404, detail={
                    "code": "PUBLICATION_NOT_FOUND", "message": "发布快照不存在，无法发起运行"})
            if (body.expectedActivePublicationId is not None
                    and (record["publication_id"] != body.expectedActivePublicationId
                         or not record["active"])):
                raise HTTPException(status_code=409, detail={
                    "code": "ACTIVE_PUBLICATION_CHANGED",
                    "message": "当前活动发布已变化，请重新确认后运行"})
            if not record["enabled"]:
                raise HTTPException(status_code=409, detail={
                    "code": "PUBLICATION_DISABLED", "message": "当前发布未启用执行"})
            _store.insert_simulation_run({
                "run_id": run_id, "snapshot_id": record["publication_id"],
                "report_id": report_id, "status": "running",
                "created_at": now, "trigger_mode": "manual"}, conn=conn)
        snapshot_for_run = {**(record.get("snapshot") or {}),
                            "publicationId": record["publication_id"],
                            "designVersion": int(record["design_version"])}
        try:
            result = run_publication_snapshot(snapshot_for_run, report_id=report_id)
            error = None
            status = "completed" if not result.get("failures") else "completed_with_failures"
        except Exception as exc:  # noqa: BLE001 — 运行失败归档，不影响快照
            result = None
            error = f"{type(exc).__name__}: {exc}"
            status = "failed"
        finished = clock.iso(clock.now())
        _store.update_simulation_run(run_id, status=status, result=result,
                                     error=error, finished_at=finished)
        return {"runId": run_id, "publicationId": record["publication_id"],
                "label": record["label"], "designVersion": int(record["design_version"]),
                "status": status, "failures": (result or {}).get("failures") or [],
                "createdAt": now, "finishedAt": finished}

    @app.get("/api/reports/{report_id}/simulation-runs")
    async def list_simulation_runs(report_id: str, user: str = Query("tester")) -> dict:
        _require_identity(user)  # 二次补修第1关：生产读 fail closed
        workspace.get_report(report_id, user)
        return {"reportId": report_id, "runs": _store.list_simulation_runs(report_id)}

    @app.get("/api/reports/{report_id}/simulation-runs/{run_id}")
    async def get_simulation_run(report_id: str, run_id: str, user: str = Query("tester")) -> dict:
        _require_identity(user)  # A1：生产读 fail closed

        workspace.get_report(report_id, user)
        record = _store.get_simulation_run(run_id)
        if record is None or record["report_id"] != report_id:
            raise HTTPException(status_code=404, detail={
                "code": "RUN_NOT_FOUND", "message": "运行记录不存在"})
        pub_record = _store.get_publication(record["snapshot_id"])
        record["publication"] = _publication_view(pub_record, include_snapshot=True) \
            if pub_record else None
        return record

    @app.post("/api/reports/{report_id}/component/requests/{request_id}/stop")
    async def stop_request(report_id: str, request_id: str,
                           user: str = Query("tester")) -> dict:
        """显式停止（关卡 B，复审第六轮）：与断流区分的用户主动停止。

        复审第九轮（A/B）：先核对报表访问权限（跨用户停止被拒），再核对请求
        归属。"""
        _require_identity(user)
        try:
            workspace.get_report(report_id, user)
        except ReportNotFound:
            raise HTTPException(status_code=404, detail={
                "code": "REPORT_NOT_FOUND", "message": f"报表不存在：{report_id}"})
        except ReportForbidden:
            raise HTTPException(status_code=403, detail={
                "code": "REPORT_FORBIDDEN", "message": f"无权访问报表：{report_id}"})
        record = _store.get_request(request_id)
        if record is None or record["report_id"] != report_id:
            raise HTTPException(status_code=404, detail={
                "code": "REQUEST_NOT_FOUND", "message": "请求不存在"})
        _store.set_request_stop_requested(request_id, clock.iso(clock.now()))
        return {"requestId": request_id, "status": record["status"],
                "stopRequested": True}

    @app.get("/api/system/actor-info")
    async def actor_info() -> dict:
        """身份接点状态（关卡 A）：演示模式明确声明，生产身份未接线。"""
        production = _settings.identity_mode == "production"
        return {
            "identityMode": _settings.identity_mode,
            "productionIdentityConfigured": False,
            "actorSource": "platform-auth (not wired)" if production
                           else "query-parameter (demo only)",
            "note": ("生产身份模式已启用但平台认证未接线：写入口返回 ACTOR_NOT_CONFIGURED"
                     if production else
                     "演示身份仅限本地演示/隔离测试；生产部署必须接入平台认证后再启用写入口"),
            "user": "tester",
        }

    @app.get("/api/system/manifest")
    async def system_manifest() -> dict:
        return export_manifest()

    # ------------------------------------------------------------------
    # 受控测试夹具（仅 fake + REPORT_TEST_SUPPORT=1）
    # ------------------------------------------------------------------

    @app.post("/api/system/test-support/fail-next-generation")
    async def fail_next_generation(body: FailNextBody) -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        client = agent._fake
        reason = body.reason or "注入的一次性生成失败"
        for _ in range(max(0, int(body.times))):
            if hasattr(client, "scripted_errors"):
                client.scripted_errors.append(RuntimeError(reason))
        return {"armed": int(body.times)}

    @app.post("/api/system/test-support/arm-chunked-generation")
    async def arm_chunked_generation(body: ArmChunksBody) -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        client = agent._fake
        if not hasattr(client, "chunk_plan"):
            raise HTTPException(status_code=400, detail={
                "code": "UNSUPPORTED", "message": "当前模型实现不支持分片"})
        client.chunk_plan = {
            "chunks": list(body.chunks),
            "delaySeconds": max(0.0, float(body.delayMs) / 1000.0),
            "holdSeconds": max(0.0, float(body.holdMs) / 1000.0),
        }
        return {"armed": True, "chunks": len(body.chunks)}

    @app.post("/api/system/test-support/clear-chunked-generation")
    async def clear_chunked_generation() -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        client = agent._fake
        if hasattr(client, "chunk_plan"):
            client.chunk_plan = None
        return {"cleared": True}

    @app.post("/api/system/test-support/script-turns")
    async def script_turns(body: ScriptTurnsBody) -> dict:
        """受控 ReAct 回合脚本（§5 G4）：turns 按序弹出。

        每个 turn：{"toolCalls":[{"id","name","arguments"(对象)}]} 或
        {"content": "..."}（终答 JSON 文本）。arguments 传对象，替身负责编码。
        """
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        client = agent._fake
        if not hasattr(client, "scripted_turns"):
            raise HTTPException(status_code=400, detail={
                "code": "UNSUPPORTED", "message": "当前模型实现不支持回合脚本"})
        for turn in body.turns:
            if not isinstance(turn, dict):
                raise HTTPException(status_code=422, detail={
                    "code": "VALIDATION_ERROR", "message": "turn 必须是对象"})
            if "toolCalls" in turn:
                client.scripted_turns.append({"tool_calls": [
                    {"id": tc.get("id") or f"call-{i}", "name": tc.get("name"),
                     "arguments": tc.get("arguments") or {}}
                    for i, tc in enumerate(turn["toolCalls"])]})
            elif "content" in turn:
                client.scripted_turns.append({"content": str(turn["content"])})
            elif "repairFromFeedback" in turn:
                # 条件修复脚本（20261223 G2）：透传给替身模型——读到反馈才按建议修正
                client.scripted_turns.append({"repairFromFeedback": turn["repairFromFeedback"]})
            elif "whenInputContains" in turn:
                # 条件脚本（20261222 定向补修）：透传给替身模型——读到指定文本才给 then 回合
                client.scripted_turns.append({
                    "whenInputContains": str(turn["whenInputContains"]),
                    "then": turn.get("then") if isinstance(turn.get("then"), dict) else {},
                    "otherwise": turn.get("otherwise") if isinstance(turn.get("otherwise"), dict) else {},
                })
            else:
                raise HTTPException(status_code=422, detail={
                    "code": "VALIDATION_ERROR", "message": "turn 需要 toolCalls 或 content"})
        return {"armed": len(body.turns)}

    @app.post("/api/system/test-support/model-inputs")
    async def model_inputs(body: ModelInputsBody | None = None) -> dict:
        """读取替身模型实际收到的输入轮次（20261222 定向补修第二关）。

        用于验证"模型下一轮真实读到错误路径"——只看 SSE 阶段事件或页面文案
        不算数。仅测试支撑启用时可用；返回最近 tail 轮。
        """
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        client = agent._fake
        if not hasattr(client, "received_turns"):
            raise HTTPException(status_code=400, detail={
                "code": "UNSUPPORTED", "message": "当前模型实现无输入记录"})
        tail = int(body.tail) if body is not None else 6
        turns = client.received_turns[-max(1, tail):]
        return {"count": len(client.received_turns), "turns": turns}

    @app.post("/api/system/test-support/clear-scripted-turns")
    async def clear_scripted_turns(body: ClearScriptBody | None = None) -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        client = agent._fake
        client.scripted_turns = []
        if (body is None or body.clearOutputs) and hasattr(client, "scripted_outputs"):
            client.scripted_outputs = []
        if hasattr(client, "chunk_plan"):
            client.chunk_plan = None
        if hasattr(client, "scripted_errors"):
            client.scripted_errors = []
        return {"cleared": True}

    @app.post("/api/system/test-support/fail-next-definition-save")
    async def fail_next_definition_save(body: FailNextBody) -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        fixtures["save_failures"] += max(0, int(body.times))
        return {"armed": int(body.times)}

    @app.post("/api/system/test-support/mode-override")
    async def mode_override(body: ModeOverrideBody) -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        fixtures["mode_override"] = {
            "agentImpl": body.agentImpl,
            "implLabel": "真实模型" if body.agentImpl == "real" else "规则演示",
            "modelAvailable": body.modelAvailable,
            "configured": body.modelAvailable,
            "missingConfig": list(body.missingConfig),
            "model": body.model or _settings.design_model,
        }
        return {"override": fixtures["mode_override"]}

    @app.delete("/api/system/test-support/mode-override")
    async def clear_mode_override() -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        fixtures["mode_override"] = None
        return {"cleared": True}

    @app.get("/api/system/test-support/boom")
    async def boom() -> dict:
        if not _fixture_allowed():
            raise HTTPException(status_code=403, detail={
                "code": "TEST_SUPPORT_DISABLED", "message": "测试支撑未启用"})
        raise RuntimeError("注入的未处理异常（含 REPORT_LLM_API_KEY=sk-secret-value 应被脱敏）")

    # ------------------------------------------------------------------
    # 前端静态挂载（新路由注册之后）
    # ------------------------------------------------------------------

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> JSONResponse:
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
               '<rect width="32" height="32" rx="6" fill="#4272ff"/>'
               '<text x="16" y="22" font-size="16" text-anchor="middle" fill="#fff">E</text></svg>')
        return JSONResponse(content=svg, media_type="image/svg+xml")

    if _FRONTEND_DIR.exists():
        app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")

    _logger.info(
        "startup mode=%s model=%s db=%s log=%s",
        _settings.agent_impl, _settings.design_model,
        _settings.session_db_path, log_path,
    )
    return app


app = create_app()


def main() -> None:  # pragma: no cover
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8180, log_level="info")
