#!/usr/bin/env python
"""组件 222 真实生成复测 CLI（20261225 任务书 §4）。

三个子命令，prepare/check 均不调用模型：
- ``prepare``：只读（URI mode=ro + query_only，仅 SELECT）从来源库取样——
  按 trace 关联 design_requests 取原文，按 report_id+base_version 取
  report_versions.definition_json；校验原文长度/SHA-256、定义规范化
  SHA-256；然后在 WORK 下用独立 Store 重建空白会话与同一 v8 基线
  （历史版本用测试夹具占位并标注）。不注入草案/答案/提示/预制候选。
- ``run``：动态端口起独立实例（不触碰正式库），经生产
  ``POST /api/reports/{id}/component/chat/stream`` 一次发送原文（新
  clientMessageId），接收完整 SSE，不自动重发；随后经正式查询与 preview
  接口读回已保存修订，Chrome 检查重开效果与悬停（不 Apply）。
- ``check``：新只读连接核验身份/证据（不重发请求、不写库）。
"""
from __future__ import annotations

import argparse
import copy
from contextlib import closing
from dataclasses import asdict
import hashlib
import http.client
import re
import json
import os
import socket
import sqlite3
import sys
import threading
import time
import urllib.request
from pathlib import Path

REPORT_ID = "rpt-9f79f58424"
TARGET_ID = "custom-b8cc8f2f-2354-481d-83ff-89ca82f1732d"
BASE_VERSION = 8
TEXT_SHA256 = "234eaead77da0da5011e1e911ac6b85f3d9e15ba0dc18e91345b1edab8209418"
TEXT_CHARS = 1927
DEF_SHA256 = "a73a4bb93a7a0e20680c78c386a8826a75047958a22b7b90a670ddd129d89acf"
SOURCES = [("/tmp/component222-real.BacotPgK/isolated.db", "trace-7e065a852f014885"),
           ("data/report_agent.db", "trace-a7575c25bc9f4095")]


def _norm_def_bytes(definition_json: str) -> bytes:
    loaded = json.loads(definition_json)
    return json.dumps(loaded, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _read_source(source: str, trace: str) -> dict:
    conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=1")
    try:
        rows = conn.execute(
            "SELECT d.original_text, d.report_id, d.target_id, d.base_version "
            "FROM trace_runs t JOIN design_requests d USING(request_id) "
            "WHERE t.trace_id=?", (trace,)).fetchall()
        if len(rows) != 1:
            raise SystemExit(f"{source}: trace {trace} 命中 {len(rows)} 条，必须恰好一条")
        text, report_id, target_id, base_version = rows[0]
        vrows = conn.execute(
            "SELECT definition_json FROM report_versions "
            "WHERE report_id=? AND version=?", (report_id, base_version)).fetchall()
        if len(vrows) != 1:
            raise SystemExit(f"{source}: 基线 v{base_version} 命中 {len(vrows)} 条")
        definition_json = vrows[0][0]
    finally:
        conn.close()
    return {"text": text, "report_id": report_id, "target_id": target_id,
            "base_version": int(base_version), "definition_json": definition_json,
            "source": source, "trace": trace}


def _ensure_backend_on_path() -> None:
    """脚本可从任意 cwd 执行：把 backend 根加入 sys.path 再 import app.*。"""
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))


def cmd_prepare(args) -> int:
    _ensure_backend_on_path()
    sample = None
    used = None
    for source, trace in [(args.source, args.trace)] if args.source else SOURCES:
        if not Path(source).exists():
            continue
        sample = _read_source(source, trace)
        used = (source, trace)
        break
    if sample is None:
        print("BLOCKED: 没有可用的只读来源库")
        return 2
    text = sample["text"]
    if not isinstance(text, str) or len(text) != TEXT_CHARS:
        print(f"BLOCKED: 原文长度 {len(text) if isinstance(text, str) else type(text).__name__}"
              f" ≠ {TEXT_CHARS} 字符")
        return 2
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if digest != TEXT_SHA256:
        print(f"BLOCKED: 原文 SHA-256 {digest} ≠ {TEXT_SHA256}")
        return 2
    def_bytes = _norm_def_bytes(sample["definition_json"])
    def_digest = hashlib.sha256(def_bytes).hexdigest()
    if def_digest != DEF_SHA256:
        print(f"BLOCKED: 基线定义 SHA-256 {def_digest} ≠ {DEF_SHA256}")
        return 2
    if sample["report_id"] != REPORT_ID or sample["target_id"] != TARGET_ID \
            or sample["base_version"] != BASE_VERSION:
        print("BLOCKED: 报表/组件/基线身份不符")
        return 2
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    db_path = work / "isolated.db"
    if db_path.exists():
        print(f"BLOCKED: {db_path} 已存在（禁止覆盖既有付费执行）")
        return 2
    # 隔离路径先配置再 import app.*
    os.environ.setdefault("REPORT_ENV_FILE", str(work / "no.env"))
    os.environ["REPORT_SESSION_DB_PATH"] = str(db_path)
    os.environ["REPORT_LOG_DIR"] = str(work / "logs")
    os.environ["REPORT_RENDER_ARTIFACT_DIR"] = str(work / "render")
    (work / "logs").mkdir(exist_ok=True)
    (work / "render").mkdir(exist_ok=True)
    from app.config import get_settings
    get_settings.cache_clear()
    from app.storage.sqlite_store import Store
    from app.services import clock

    settings = get_settings()
    store = Store(str(settings.session_db_path))
    try:
        template = json.loads(sample["definition_json"])
        now = clock.iso(clock.now())
        store.create_report(REPORT_ID, "222", "tester", template, now)
        # 历史占位：v2–v7 以同一基线模板占位并标注（真实历史不迁移）。
        for previous in range(2, BASE_VERSION + 1):
            store.commit_version(REPORT_ID, template, f"复测占位 v{previous}",
                                 "fixture-placeholder", now, previous - 1)
        current = store.get_definition(REPORT_ID)
        got_bytes = json.dumps(json.loads(json.dumps(current, ensure_ascii=False)),
                               ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
        got_digest = hashlib.sha256(got_bytes).hexdigest()
        if got_digest != DEF_SHA256:
            print(f"BLOCKED: 重建后 v{BASE_VERSION} 定义哈希 {got_digest} ≠ {DEF_SHA256}")
            return 2
        version_count = len(store.list_versions(REPORT_ID))
    finally:
        store.close()
    meta = {"reportId": REPORT_ID, "targetId": TARGET_ID, "baseVersion": BASE_VERSION,
            "textChars": len(text), "textSha256": digest,
            "definitionSha256": def_digest, "versions": version_count,
            "source": used[0], "trace": used[1],
            "db": str(db_path), "title": "222"}
    (work / "prepare.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    print("PREPARE OK")
    print(json.dumps(meta, ensure_ascii=False, indent=1))
    return 0


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


_SSE_IDENTITY = ("traceId", "requestId", "sessionId", "clientMessageId", "reportId", "targetId")
_END_STAGES = {"completed", "failed", "cancelled"}
_PRIVATE_DIAGNOSTIC_STAGE = "requirement_diagnostic"


def _token(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_:-]{1,128}", value) else None


def _proposal_ref(value):
    if not isinstance(value, dict):
        return None
    return {key: (_token(value.get(key)) if key not in {"proposalRevision", "baseVersion"}
                  else value[key] if type(value.get(key)) is int else None)
            for key in ("proposalId", "proposalRevision", "targetId", "baseVersion")}


def _diagnostic_ref(value):
    if (not isinstance(value, dict) or value.keys() != {"traceId", "seq"}
            or not _token(value["traceId"]) or type(value["seq"]) is not int or value["seq"] < 2):
        raise ValueError
    return value


def _sse_frame(fields):
    name = fields.get("event")
    if name not in {"stage", "model_output_delta", "final", "error"}:
        raise ValueError

    def unique_object(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError
        return value

    payload = json.loads(fields.get("data", ""), object_pairs_hook=unique_object)
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise ValueError
    data = payload["data"]
    seq = payload.get("seq")
    ids = {key: _token(payload.get(key)) for key in _SSE_IDENTITY}
    if (type(seq) is not int or seq < 1 or not ids["traceId"]
            or fields.get("id") != f"{ids['traceId']}:{seq}"
            or any(key not in payload or (payload[key] is not None and ids[key] is None)
                   for key in _SSE_IDENTITY)):
        raise ValueError
    if name != "final" and "result" in data:
        raise ValueError
    if name == "stage":
        safe = {k: _token(data.get(k)) for k in ("stage", "status", "errorCode")}
        if not safe["stage"] or not safe["status"] or safe["stage"] == _PRIVATE_DIAGNOSTIC_STAGE:
            raise ValueError
        if "diagnosticRef" in data:
            safe["diagnosticRef"] = _diagnostic_ref(data["diagnosticRef"])
        if safe["stage"] == "result_persisted":
            safe.update(requestId=_token(data.get("requestId")), proposalId=_token(data.get("proposalId")),
                        proposalRevision=data["proposalRevision"] if type(data.get("proposalRevision")) is int else None)
    elif name == "final":
        result = data.get("result")
        if not isinstance(result, dict) or not _token(result.get("status")):
            raise ValueError
        failure = result.get("failure")
        safe = {"result": dict(status=_token(result["status"]), requestId=_token(result.get("requestId")),
                               traceId=_token(result.get("traceId")), proposal=_proposal_ref(result.get("proposal")),
                               failure={"code": _token(failure.get("code"))} if isinstance(failure, dict) else None)}
    elif name == "error":
        safe = {k: _token(data.get(k)) for k in ("code", "requestId")}
        if not safe["code"]:
            raise ValueError
    else:
        if not isinstance(data.get("text"), str):
            raise ValueError
        safe = {}
    return {"event": name, "seq": seq, **ids, "data": safe}


def _sse_stage_sequence(stages):
    if not stages or stages[0]["data"]["stage"] != "report_resolved":
        return False
    expected = 2  # request_received (seq=1) is recorded before SSE is attached.
    for stage in stages:
        ref = stage["data"].get("diagnosticRef")
        if ref is not None:
            # Only the immediately preceding slot can be private; SQLite must corroborate it.
            if expected == 2 or ref != {"traceId": stage["traceId"], "seq": expected}:
                return False
            expected += 1
        if stage["seq"] != expected:
            return False
        expected += 1
    return True


def _sse_contract(events, client_id, report_id, target_id, base_version):
    problems = []
    terminals = [e for e in events if e["event"] in {"final", "error"}]
    stages = [e for e in events if e["event"] == "stage"]
    ending = [e for e in stages if e["data"]["stage"] in _END_STAGES or e["data"]["status"] == "final"]
    if not _sse_stage_sequence(stages):
        problems.append("SSE_STAGE_SEQUENCE")
    if len(terminals) != 1:
        return problems + ["SSE_TERMINAL_COUNT"]
    terminal = terminals[0]
    result = terminal["data"].get("result") or {}
    failed = terminal["event"] == "error" or result.get("status") == "FAILED"
    error_code = terminal["data"].get("code") if terminal["event"] == "error" else (result.get("failure") or {}).get("code")
    expected_end = "failed" if failed else "completed"
    if (len(ending) != 1 or events[-2:] != [terminal, ending[0]]
            or ending[0]["data"]["stage"] != expected_end or ending[0]["data"]["status"] != "final"
            or ending[0]["data"]["errorCode"] != error_code or (failed and not error_code)):
        problems.append("SSE_END_ORDER")
    # Stage IDs are Trace sequences; other frames count emitted SSE events.
    if any(e["seq"] != i for i, e in enumerate(events, 1) if e["event"] != "stage"):
        problems.append("SSE_EVENT_SEQUENCE")
    established = {}
    bad_id = False
    for e in events:
        for key in _SSE_IDENTITY:
            value = e[key]
            if value is None and key in {"requestId", "targetId"} and key not in established:
                continue  # before request claim / target binding
            if not value or established.setdefault(key, value) != value:
                bad_id = True
    if (bad_id or (terminal["clientMessageId"], terminal["reportId"]) != (client_id, report_id)
            or terminal["targetId"] not in {None, target_id}
            or (terminal["event"] == "final" and (result.get("requestId"), result.get("traceId"))
                != (terminal["requestId"], terminal["traceId"]))
            or (terminal["event"] == "error" and terminal["data"]["requestId"] != terminal["requestId"])):
        problems.append("SSE_IDENTITY")
    if result.get("status") == "COMPLETED":
        proposal = result.get("proposal") or {}
        persisted = [e for e in stages if e["data"]["stage"] == "result_persisted"]
        if (not terminal["requestId"] or terminal["targetId"] != target_id
                or not proposal.get("proposalId") or not (proposal.get("proposalRevision") or 0) > 0
                or (proposal.get("targetId"), proposal.get("baseVersion")) != (target_id, base_version)):
            problems.append("SSE_PROPOSAL_IDENTITY")
        if (len(persisted) != 1 or stages[-2:-1] != persisted or events.index(persisted[0]) >= events.index(terminal)
                or persisted[0]["data"].get("requestId") != terminal["requestId"]
                or any(persisted[0]["data"].get(k) != proposal.get(k) for k in ("proposalId", "proposalRevision"))):
            problems.append("SSE_PERSIST_ORDER")
    return problems


def read_sse(stream, status, content_type, client_id, report_id, target_id, base_version):
    """Read production frames; retain only the fields needed for offline verification."""
    events, problems = [], []
    evidence = {"protocolVersion": 1, "httpStatus": status, "clientMessageId": client_id,
                "eventStream": (content_type or "").split(";", 1)[0].strip().lower() == "text/event-stream",
                "events": events, "problems": problems}
    fields = {}
    invalid = False
    if status != 200 or not evidence["eventStream"]:
        problems.append("SSE_HTTP")
        return evidence
    try:
        for raw in stream:
            if not raw.endswith(b"\n"):
                problems.append("SSE_TRUNCATED")
                break
            try:
                line = raw.decode("utf-8").rstrip("\r\n")
                if line.startswith(":"):
                    continue
                if line == "":
                    if fields and not invalid:
                        events.append(_sse_frame(fields))
                    fields = {}
                    invalid = False
                    continue
                key, sep, value = line.partition(":")
                if not sep or key not in {"event", "id", "data"} or (key in fields and key != "data"):
                    raise ValueError
                value = value.removeprefix(" ")
                fields[key] = fields[key] + "\n" + value if key in fields else value
            except (ValueError, TypeError, RecursionError):
                problems.append("SSE_BAD_FRAME")
                invalid = bool(raw.strip())
                fields = {}
        if fields or invalid or getattr(stream, "length", None) not in (None, 0):
            problems.append("SSE_TRUNCATED")
    except (OSError, http.client.HTTPException):
        problems.append("SSE_TRANSPORT")
    problems.extend(_sse_contract(events, client_id, report_id, target_id, base_version))
    evidence["problems"] = list(dict.fromkeys(problems))
    return evidence


def _json_object(raw):
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except (ValueError, TypeError, RecursionError):
        return None


def _failure_code(value):
    failure = (value or {}).get("failure")
    return _token(failure.get("code")) if isinstance(failure, dict) else None


def _failure_readback_view(value):
    if not isinstance(value, dict):
        return None
    view = {k: _token(value.get(k)) for k in ("requestId", "status", "targetId", "originalMsgId", "traceId")}
    view["baseVersion"] = value["baseVersion"] if type(value.get("baseVersion")) is int else None
    if "result" in value:
        result = value["result"]
        view["result"] = {"failure": {"code": _failure_code(result)}} if isinstance(result, dict) else None
    return view


def _audit_failure_rows(db, *, client_id, rid, sid, tid, target, base, stored, trace_events,
                        events, expected_code, evidence, problems, audit):
    codes = {"sse": expected_code, "trace": audit.get("traceErrorCode")}
    audit["failureCodes"] = codes

    def check_code(source, code):
        codes[source] = code
        if not code:
            problems.append(f"{source.upper()}_FAILURE_CODE_UNAVAILABLE")
        elif expected_code != code:
            problems.append(f"{source.upper()}_FAILURE_CODE_MISMATCH")

    def rows(source, table, columns, where, params):
        available = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if not set(columns) <= available:
            problems.append(f"{source}_SCHEMA_UNAVAILABLE")
            return None
        return db.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE {where}", params).fetchall()

    wire_rounds = [e["data"] for e in events if e["event"] == "stage" and e["data"]["stage"] == "round_failed"]
    trace_rounds = [row for row in trace_events if row[1] == "round_failed"]
    audit.update(sseRoundFailedCount=len(wire_rounds), traceRoundFailedCount=len(trace_rounds),
                 sseRoundFailedCodes=[e["errorCode"] for e in wire_rounds],
                 traceRoundFailedCodes=[_token(row[3]) for row in trace_rounds])
    if max(len(wire_rounds), len(trace_rounds)) > 1:
        problems.append("ROUND_FAILURE_DUPLICATE")
    if any(e["status"] != "failed" or e["errorCode"] != expected_code for e in wire_rounds) or any(
            row[2] != "failed" or row[3] != expected_code for row in trace_rounds):
        problems.append("ROUND_FAILURE_CODE_MISMATCH")

    # The by-message API resolves the request from the user message, not original_msg_id.
    message_columns = ("session_id", "client_msg_id", "request_id", "target_id", "role", "payload")
    user_rows = rows("BY_MESSAGE", "messages", message_columns,
                     "session_id=? AND client_msg_id=?", (sid, client_id))
    if user_rows is not None:
        if len(user_rows) != 1:
            problems.append("BY_MESSAGE_COUNT")
        else:
            _, _, linked_request, message_target, role, raw = user_rows[0]
            payload = _json_object(raw) or {}
            response = payload.get("response")
            if (linked_request or payload.get("requestId")) != rid or role != "user":
                problems.append("BY_MESSAGE_IDENTITY")
            if (not isinstance(response, dict) or
                    (response.get("requestId"), response.get("traceId"), response.get("status")) != (rid, tid, "FAILED")
                    or message_target != target or payload.get("requestId") != rid):
                problems.append("USER_MESSAGE_FAILURE_STATE")
            check_code("user_message", _failure_code(response if isinstance(response, dict) else None))

    # A failed round writes the assistant code in payload.response, not in a column.
    agent_rows = rows("AGENT_MESSAGE", "messages", message_columns,
                      "request_id=? AND role='agent'", (rid,))
    if agent_rows is not None:
        failures = []
        for message_sid, _, _, _, _, raw in agent_rows:
            payload = _json_object(raw)
            if payload is None:
                problems.append("AGENT_MESSAGE_PAYLOAD_INVALID")
                continue
            response = payload.get("response")
            if isinstance(response, dict) and "failure" in response:
                failures.append(_failure_code(response))
                if (message_sid, payload.get("requestId")) != (sid, rid):
                    problems.append("AGENT_MESSAGE_IDENTITY")
        audit["agentFailureCount"] = len(failures)
        if len(failures) != 1:
            problems.append("AGENT_MESSAGE_FAILURE_COUNT")
        if any(code != expected_code for code in failures):
            problems.append("AGENT_MESSAGE_FAILURE_CODE_MISMATCH")
        if len(failures) == 1:
            codes["agent_message"] = failures[0]

    snapshots = rows("REQUEST_SNAPSHOT", "memory_snapshots", ("session_id", "request_id", "snapshot_json"),
                     "request_id=?", (rid,))
    if snapshots is not None:
        if len(snapshots) != 1:
            problems.append("REQUEST_SNAPSHOT_COUNT")
        else:
            snapshot_sid, _, raw = snapshots[0]
            snapshot = _json_object(raw) or {}
            if (snapshot_sid, snapshot.get("requestId"), snapshot.get("status")) != (sid, rid, "FAILED"):
                problems.append("REQUEST_SNAPSHOT_FAILURE_STATE")
            check_code("request_snapshot", _failure_code(snapshot))

    # result_json is normally NULL on failure; failure_reason is prose, never a code.
    expected_view = dict(requestId=rid, status="FAILED", targetId=target, baseVersion=base,
                         originalMsgId=client_id, traceId=tid)
    if stored is not None:
        result = _json_object(stored)
        check_code("request_result", _failure_code(result))
        expected_view["result"] = result
    audit["byMessageHttpCaptured"] = "failureReadback" in evidence
    if "failureReadback" in evidence:
        readback = evidence["failureReadback"]
        if readback is None:
            problems.append("BY_MESSAGE_READBACK_UNAVAILABLE")
        elif readback != _failure_readback_view(expected_view):
            problems.append("BY_MESSAGE_READBACK_MISMATCH")


def audit_sse_sqlite(db, evidence, report_id, target_id, base_version):
    """Read-only reconciliation; partial evidence can diagnose, but never pass."""
    problems, audit = [], {}
    client_id = _token(evidence.get("clientMessageId"))
    try:
        events = evidence["events"]
        if not client_id or evidence.get("protocolVersion") != 1 or not isinstance(events, list):
            raise ValueError
        for event in events:
            name = event["event"]
            envelope = {**event, "data": {"text": ""}} if name == "model_output_delta" else event
            if _sse_frame({"event": name, "id": f"{event['traceId']}:{event['seq']}",
                           "data": json.dumps(envelope)}) != event:
                raise ValueError
        if evidence.get("httpStatus") != 200 or evidence.get("eventStream") is not True:
            problems.append("SSE_HTTP")
        if evidence.get("problems") != []:
            problems.append("SSE_CAPTURE_FAILED")
        problems.extend(_sse_contract(events, client_id, report_id, target_id, base_version))
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, RecursionError):
        problems.append("SSE_EVIDENCE_INVALID")
        events = []
    if not client_id:
        return problems, audit
    terminals = [e for e in events if e["event"] in {"final", "error"}]
    terminal = terminals[0] if len(terminals) == 1 else None
    result = terminal["data"].get("result") if terminal else None
    expected_status = (result or {}).get("status") if terminal else None
    if terminal and terminal["event"] == "error":
        expected_status = "FAILED"
    expected_code = ((result.get("failure") or {}).get("code") if result else
                     terminal["data"].get("code") if terminal else None)
    trace_events = []
    trace = db.execute("SELECT trace_id, request_id, session_id, report_id, target_id, status,"
                       " operation, finished_at, error_code FROM trace_runs WHERE client_message_id=?",
                       (client_id,)).fetchall()
    requests = db.execute("SELECT request_id, session_id, report_id, target_id, base_version, status,"
                          " result_json, failure_reason, execution_token, lease_expires_at"
                          " FROM design_requests WHERE original_msg_id=?", (client_id,)).fetchall()
    audit.update(traceCount=len(trace), requestCount=len(requests), sseStatus=expected_status)
    if len(trace) != 1:
        problems.append("TRACE_COUNT")
    else:
        tid, rid, sid, report, target, status, operation, finished, code = trace[0]
        audit.update(traceId=_token(tid), traceStatus=_token(status), traceErrorCode=_token(code))
        if (report, target) != (report_id, target_id) or operation != "component_chat_stream" or (
                terminal and (tid, rid, sid, report, target) != tuple(terminal[k] for k in _SSE_IDENTITY
                                                                      if k != "clientMessageId")):
            problems.append("TRACE_IDENTITY")
        if not finished or (terminal and (status, code) != (
                "failed" if expected_status == "FAILED" else "completed", expected_code)):
            problems.append("TRACE_TERMINAL")
        trace_rows = db.execute("SELECT seq, stage, status, error_code, meta_json FROM trace_events"
                                  " WHERE trace_id=? ORDER BY seq", (tid,)).fetchall()
        private_sequences = set()
        trace_refs = {}
        for seq, stage, event_status, event_code, meta_json in trace_rows:
            try:
                meta = json.loads(meta_json) if meta_json is not None else {}
                if not isinstance(meta, dict):
                    raise ValueError
                if stage == _PRIVATE_DIAGNOSTIC_STAGE:
                    if (not isinstance(meta.get("requirementDiagnostic"), dict) or "diagnosticRef" in meta
                            or event_status != "ok" or event_code is not None or "errorCode" in meta):
                        raise ValueError
                    private_sequences.add(seq)
                    continue
                if "diagnosticRef" in meta:
                    trace_refs[seq] = _diagnostic_ref(meta["diagnosticRef"])
                if "errorCode" in meta:
                    # Trace.observe stores observer diagnostics in meta, while SSE flattens them.
                    meta_code = _token(meta["errorCode"])
                    if (meta_code is None or event_code not in (None, meta_code)
                            or stage in _END_STAGES or event_status == "final"):
                        raise ValueError
                    event_code = meta_code
            except (TypeError, ValueError, RecursionError):
                problems.append("TRACE_STAGE_METADATA_INVALID")
            trace_events.append((seq, stage, event_status, event_code))
        wire_stages = [(e["seq"], e["data"]["stage"], e["data"]["status"], e["data"]["errorCode"])
                       for e in events if e["event"] == "stage"]
        wire_refs = {e["seq"]: e["data"]["diagnosticRef"] for e in events
                     if e["event"] == "stage" and "diagnosticRef" in e["data"]}
        if (trace_refs != wire_refs or private_sequences != {ref["seq"] for ref in wire_refs.values()}):
            problems.append("TRACE_DIAGNOSTIC_REF_MISMATCH")
        if (any(type(row[0]) is not int or row[0] != seq for seq, row in enumerate(trace_rows, 1))
                or not trace_events or trace_events[0][:2] != (1, "request_received")
                or trace_events[1:] != wire_stages):
            problems.append("TRACE_STAGE_MISMATCH")
    if len(requests) != 1:
        problems.append("REQUEST_COUNT")
        return problems, audit
    rid, sid, report, target, base, status, stored, reason, token, lease = requests[0]
    audit.update(requestId=_token(rid), requestStatus=_token(status), executionReleased=(token == "" and lease is None))
    if ((report, target, base) != (report_id, target_id, base_version)
            or (terminal and (rid, sid) != (terminal["requestId"], terminal["sessionId"]))
            or (len(trace) == 1 and (rid, sid) != trace[0][1:3])):
        problems.append("REQUEST_IDENTITY")
    if expected_status is not None and status != expected_status:
        problems.append("REQUEST_TERMINAL")
    if not audit["executionReleased"]:
        problems.append("REQUEST_EXECUTION_ACTIVE")
    revisions = db.execute("SELECT pr.proposal_id, pr.revision, pr.status, p.report_id, p.target_id,"
                           " p.base_version, p.current_revision, p.status FROM proposal_revisions pr"
                           " LEFT JOIN proposals p USING(proposal_id) WHERE pr.request_id=?", (rid,)).fetchall()
    audit["requestRevisionCount"] = len(revisions)
    if status == "FAILED" and (not isinstance(reason, str) or not reason.strip() or revisions):
        problems.append("REQUEST_FAILURE_STATE")
    if expected_status == "FAILED" or status == "FAILED":
        _audit_failure_rows(db, client_id=client_id, rid=rid, sid=sid, tid=audit.get("traceId"),
                            target=target, base=base, stored=stored, trace_events=trace_events,
                            events=events, expected_code=expected_code, evidence=evidence,
                            problems=problems, audit=audit)
    if expected_status == "COMPLETED":
        proposal = result.get("proposal") or {}
        pid, revision = proposal.get("proposalId"), proposal.get("proposalRevision")
        try:
            stored_ref = _proposal_ref(json.loads(stored or "{}").get("proposal"))
        except (ValueError, TypeError, AttributeError, RecursionError):
            stored_ref = None
        if stored_ref != proposal or reason:
            problems.append("REQUEST_RESULT_MISMATCH")
        if revisions != [(pid, revision, "WAITING_CONFIRMATION", report_id, target_id,
                          base_version, revision, "WAITING_CONFIRMATION")]:
            problems.append("REQUEST_REVISION_MISMATCH")
    return problems, audit


def _wire_result(timeline):
    terminals = [e for e in timeline["events"] if e["event"] in {"final", "error"}]
    if len(terminals) != 1:
        return {}
    terminal = terminals[0]
    if terminal["event"] == "error":
        return {"status": "FAILED", "failure": {"code": terminal["data"]["code"]}}
    return terminal["data"]["result"]


def _oracle_expected_rows(original_text: str) -> dict | None:
    """G4（20261227）：独立原文基准——从原文解析「名称：数值」样例行。

    期望只来自原文结构（名称词元+独立数值共现行，≥3 行），合计独立求和。
    返回 {"rows": [...], "total"} 或 None（无行级样例结构时不做数值核对）。
    """
    if not isinstance(original_text, str) or not original_text.strip():
        return None
    rows: list[dict] = []
    seen: dict[str, int] = {}
    for seg in re.split(r"[\n。；;]", original_text):
        seg = seg.strip().lstrip("-•· ").strip()
        if not seg:
            continue
        # 值+单位后允许尾注（如「正常：74 个，位于圆环右下方」）；
        # 「X（状态）数量为 N」（零值行说明句）同为样例行；行首允许编号前缀。
        seg = re.sub(r"^\d+\.\s*", "", seg)
        m = re.match(
            r"^([\u4e00-\u9fa5A-Za-z]{2,12})\s*[：:，,\s]\s*(\d+(?:\.\d+)?)\s*(?:个|台|件|次)?[，,。；;\s]",
            seg) or re.match(
            r"^([\u4e00-\u9fa5A-Za-z]{2,12})\s*[：:，,\s]\s*(\d+(?:\.\d+)?)\s*(?:个|台|件|次)?$",
            seg) or re.match(
            r"^([\u4e00-\u9fa5A-Za-z]{2,6}?)(?:状态)?数量为\s*(\d+(?:\.\d+)?)",
            seg)
        if not m:
            continue
        label, value = m.group(1), int(float(m.group(2)))
        if label in seen:
            continue
        seen[label] = value
        rows.append({"label": label, "value": value})
    if len(rows) < 3:
        # D（20261227 §5）：行内并列样例回退扫描——「正常 74 #CCFF75、故障 13
        # #FF595E、…」等顿号/逗号并列的行级样例（短原文受控回放常用形）。
        # 仅当主行扫描不足 3 行时启用；标签后须紧跟数值，数值后为色号或
        # 列表分隔，避免普通叙述被误收。
        rows = []
        seen = {}
        for m in re.finditer(
                r"(?<![0-9A-Fa-f#])([\u4e00-\u9fa5A-Za-z]{2,12})\s*[：:，,]?\s*"
                r"(\d+(?:\.\d+)?)\s*"
                r"(?:个|台|件|次)?(?:\s*(#[0-9A-Fa-f]{6}))?(?=[、，,\s]|$)",
                original_text):
            label, value = m.group(1), int(float(m.group(2)))
            if label in seen:
                continue
            seen[label] = value
            row = {"label": label, "value": value}
            if m.group(3):
                row["color"] = m.group(3).upper()
            rows.append(row)
        if len(rows) < 3:
            return None
    # D（20261227 §5）：颜色序列（「颜色依次为 #A、#B…」）按行序对齐——
    # 颜色串行（行取值对、颜色互换）由此独立检出。
    color_m = re.search(
        r"颜色(?:依次)?为\s*((?:#[0-9A-Fa-f]{6}\s*[、，,]\s*)+#[0-9A-Fa-f]{6})",
        original_text)
    if color_m:
        colors = re.findall(r"#[0-9A-Fa-f]{6}", color_m.group(1))
        for row, color in zip(rows, colors):
            row["color"] = color.upper()
    for row in rows:
        hits = set(c.upper() for c in re.findall(
            rf"(?m)^\s*[-•]?\s*{re.escape(row['label'])}\s*[:：][^\n#]*?(#[0-9A-Fa-f]{{6}})\b",
            original_text))
        if len(hits) == 1:
            row["color"] = hits.pop()
    return {"rows": rows, "total": sum(r["value"] for r in rows)}


def _oracle_supply_mismatches(expected: dict, supply_results: dict) -> list[str]:
    """独立基准 vs 实际供数：逐行数值、分类集合、合计。"""
    problems: list[str] = []
    actual_rows: list[dict] = []
    for slot_id, payload in (supply_results or {}).items():
        if isinstance(payload, dict) and isinstance(payload.get("rows"), list) \
                and payload.get("rows"):
            actual_rows = payload["rows"]
            break
    if not actual_rows:
        problems.append("供数中无任何行数据（expected 来源为原文样例行）")
        return problems
    expected_labels = {e["label"] for e in expected["rows"]}
    label_key = None
    for k in (actual_rows[0] or {}):
        if any(str(r.get(k)) in expected_labels for r in actual_rows):
            label_key = k
            break
    if label_key is None:
        problems.append("供数行不含原文样例的分类名称（分类集合不匹配）")
        return problems
    value_key = next((k for k, v in (actual_rows[0] or {}).items()
                      if isinstance(v, (int, float)) and not isinstance(v, bool)), None)
    if value_key is None:
        problems.append("供数行无数值字段")
        return problems
    actual_by_label = {str(r.get(label_key)): r for r in actual_rows}
    for e in expected["rows"]:
        row = actual_by_label.get(e["label"])
        if row is None:
            problems.append(f"原文样例行「{e['label']}:{e['value']}」在供数中缺失")
            continue
        got = row.get(value_key)
        if got != e["value"]:
            problems.append(f"行「{e['label']}」数值不符：原文 {e['value']}，供数 {got}")
    extra = [k for k in actual_by_label if k not in {e["label"] for e in expected["rows"]}]
    if extra:
        problems.append(f"供数含原文之外的分类（模拟混入）：{sorted(extra)[:4]}")
    actual_total = sum(int(r.get(value_key) or 0) for r in actual_rows)
    if actual_total != expected["total"]:
        problems.append(f"合计不符：原文基准 {expected['total']}，供数 {actual_total}")
    return problems


def _payload_contract_problems(payload: dict, declared: dict | None,
                               expected: dict) -> list[str]:
    """D（20261227 §5）：渲染载荷逐位置契约核对（基准只来自原文）。

    破坏一项必须在对应检查点失败——每个问题带位置与依据：
    - 两环都跟随源数据：行序、标签（含零行标签可见）、逐点颜色一致；
    - 表格行集与原文一致（含零行、行序）；
    - 声明的总数位置（引用总数槽的图表标题/文本块）填出同一总数；
      总数写死 = 声明层是字面数字而非槽位引用；
    - 未声明的图例/工具栏不出现；
    - 声明为色块的表格列不得退化为纯文本。
    """
    problems: list[str] = []
    if not isinstance(payload, dict) or not isinstance(expected, dict):
        return problems
    exp_rows = expected.get("rows") or []
    exp_labels = [r["label"] for r in exp_rows]
    exp_values = {r["label"]: r["value"] for r in exp_rows}
    exp_colors = {r["label"]: r["color"] for r in exp_rows if r.get("color")}
    # 原文要求隐藏零值扇区与标签：两环只应含非零行（原文行序）；
    # 零行完整性由表格核对（五行两列，含零行）。
    ring_rows = [r for r in exp_rows if r["value"] != 0]
    ring_labels = [r["label"] for r in ring_rows]
    target_id = payload.get("targetId")
    template = payload.get("template") if isinstance(payload.get("template"), dict) else payload
    section = None
    for sec in (template or {}).get("sections") or []:
        if isinstance(sec, dict) and (sec.get("id") == target_id or not target_id):
            section = sec
            break
    if not isinstance(section, dict):
        return problems

    def walk(node):
        yield node
        for child in ((node or {}).get("custom") or {}).get("items") or []:
            if isinstance(child, dict):
                yield from walk(child)

    chart = table_node = None
    text_blocks = []
    total_slot_ids = set()
    decl_chart = None
    decl_point_colors: dict[str, str] = {}
    for node in walk(section):
        ntype = node.get("type")
        if ntype == "table" and table_node is None:
            table_node = node
        if ntype in {"pie", "donut", "rose"} and chart is None:
            chart = node
        if ntype == "text":
            for blk in (node.get("text") or {}).get("blocks") or []:
                if isinstance(blk, dict):
                    text_blocks.append((node.get("id"), blk))
    if isinstance(declared, dict):
        for s in declared.get("dataSlots") or []:
            if isinstance(s, dict) and s.get("valueType") == "number":
                total_slot_ids.add(s.get("id"))
        for node in walk(declared):
            if node.get("type") in {"pie", "donut", "rose"} and decl_chart is None:
                decl_chart = node
                # 声明层逐点颜色（候选自己声明的分类配色）：填数必须保留。
                for s in (node.get("options") or {}).get("series") or []:
                    if not isinstance(s, dict) or s.get("type") != "pie":
                        continue
                    for d in s.get("data") or []:
                        if isinstance(d, dict) and d.get("name"):
                            color = (d.get("itemStyle") or {}).get("color") or d.get("color")
                            if color:
                                decl_point_colors[str(d["name"])] = str(color)

    # ---- 1) 两环跟随源数据 ----
    series = ((chart or {}).get("options") or {}).get("series") or []
    pie_series = [s for s in series if isinstance(s, dict) and s.get("type") == "pie"]
    if len(pie_series) < 2:
        problems.append("载荷契约[两环]: 渲染载荷缺少两条饼系列（内环/外环）")
    for si, s in enumerate(pie_series[:2]):
        data = s.get("data") or []
        got_labels = [str(d.get("name") or d.get("label") or "") for d in data
                      if isinstance(d, dict)]
        if got_labels != ring_labels:
            problems.append(
                "载荷契约[两环]: 系列[%d] 行序/标签与原文不一致（期望 %s，实际 %s）；"
                "切掉标注、行序交换、零值扇区残留均在此检出" % (si, ring_labels, got_labels))
            continue
        for d in data:
            label = str(d.get("name") or d.get("label") or "")
            got = d.get("value")
            if got != exp_values.get(label):
                problems.append("载荷契约[两环]: 系列[%d] 行「%s」数值不符"
                                "（原文 %s，载荷 %s）" % (si, label, exp_values.get(label), got))
            if got == 0:
                problems.append("载荷契约[两环]: 系列[%d] 含零值扇区「%s」"
                                "（原文要求隐藏零值扇区与标签）" % (si, label))
            pt_color = (d.get("itemStyle") or {}).get("color") or d.get("color")
            # 颜色核对锚定声明层：候选逐点声明了颜色 → 填数后必须保留且
            # 与原文一致（颜色串行/丢失在此检出）；候选未声明逐点颜色时
            # 不要求（着色由渲染端主题负责）。
            if label in decl_point_colors:
                if not pt_color:
                    problems.append(
                        "载荷契约[颜色]: 系列[%d] 行「%s」声明的逐点颜色在填数后丢失"
                        % (si, label))
                elif str(pt_color).upper() != str(decl_point_colors[label]).upper():
                    problems.append(
                        "载荷契约[颜色]: 系列[%d] 行「%s」颜色与声明不符"
                        "（声明 %s，载荷 %s）——颜色串行"
                        % (si, label, decl_point_colors[label], pt_color))
                elif label in exp_colors and \
                        str(pt_color).upper() != str(exp_colors[label]).upper():
                    problems.append(
                        "载荷契约[颜色]: 系列[%d] 行「%s」颜色与原文不符"
                        "（原文 %s，载荷 %s）——颜色串行"
                        % (si, label, exp_colors[label], pt_color))

    # ---- 2) 表格行集与色块列 ----
    if isinstance(table_node, dict):
        cfg = table_node.get("table") or {}
        cols = [c for c in cfg.get("columns") or [] if isinstance(c, dict)]
        rows = [r for r in cfg.get("rows") or [] if isinstance(r, dict)]
        label_col = next((c.get("key") for c in cols
                          if c.get("key") in {"label", "name", "status"}), None)
        if label_col:
            got_labels = [str(r.get(label_col)) for r in rows]
            if got_labels != exp_labels:
                problems.append(
                    "载荷契约[表格]: 行序/标签与原文不一致"
                    "（期望 %s，实际 %s）；表格缺零行在此检出" % (exp_labels, got_labels))
        for c in cols:
            parts = c.get("cellParts")
            if isinstance(parts, list) and parts:
                kinds = {p.get("type") for p in parts if isinstance(p, dict)}
                if kinds and "swatch" not in kinds:
                    problems.append(
                        "载荷契约[色块]: 表格列 %s 声明含色块部件"
                        "但 swatch 已退化（色块变字符串在此检出）" % c.get("key"))
                    break

    # ---- 3) 声明的总数位置 ----
    total_value = expected["total"]
    if total_slot_ids:
        slot_refs = tuple("{{slots.%s}}" % sid for sid in total_slot_ids if sid)

        def refs_total(text):
            return any(ref in str(text or "") for ref in slot_refs)

        decl_title_ref = False
        dt = (decl_chart or {}).get("options") or {}
        titles_decl = dt.get("title")
        for e in (titles_decl if isinstance(titles_decl, list) else [titles_decl]):
            if isinstance(e, dict) and refs_total(e.get("text")):
                decl_title_ref = True
        if decl_title_ref:
            titles = ((chart or {}).get("options") or {}).get("title")
            entries = titles if isinstance(titles, list) else [titles]
            if not any(str(e.get("text") or "").strip() == str(total_value)
                       for e in entries if isinstance(e, dict)):
                problems.append(
                    "载荷契约[总数]: 圆心标题声明引用总数槽位，填数后应为 %s"
                    "（总数一处写死或漏更新在此检出）" % total_value)
        decl_total_blocks = []
        if isinstance(declared, dict):
            for node in walk(declared):
                if node.get("type") == "text":
                    for blk in (node.get("text") or {}).get("blocks") or []:
                        if isinstance(blk, dict) and refs_total(blk.get("content")):
                            decl_total_blocks.append(blk.get("id"))
        for blk_id in decl_total_blocks:
            filled = next((str(b.get("content") or "") for _, b in text_blocks
                           if b.get("id") == blk_id), "")
            if str(total_value) not in filled:
                problems.append(
                    "载荷契约[总数]: 文本块 %s 声明引用总数槽位，"
                    "填数后应含 %s（总数写死或漏更新在此检出）" % (blk_id, total_value))

    # ---- 4) 未声明的图例/工具栏不出现 ----
    opts = (chart or {}).get("options") or {}
    decl_opts = (decl_chart or {}).get("options") or {}
    if (opts.get("legend") or {}).get("show") and not (decl_opts.get("legend") or {}).get("show"):
        problems.append("载荷契约[图例]: 载荷出现声明之外的图例（多余图例在此检出）")
    if opts.get("toolbox"):
        problems.append("载荷契约[工具栏]: 载荷携带工具栏（默认不出现）")
    return problems

def _png_decode_error(data: bytes) -> str | None:
    """Verify the PNG stream, then decode its actual visible pixels."""
    from io import BytesIO
    from PIL import Image, ImageChops

    try:
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            if image.width * image.height > 20_000_000:
                return "截图超过尺寸上限"
            image.verify()
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            pixels = image.convert("RGBA")
            visible = Image.alpha_composite(Image.new("RGBA", pixels.size, "white"), pixels).convert("RGB")
            first = Image.new("RGB", visible.size, visible.getpixel((0, 0)))
            if not ImageChops.difference(visible, first).getbbox():
                return "图像内容空白或纯色"
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        return f"解码失败：{exc}"
    return None


def _hover_errors(hover: dict, dom: dict) -> list[str]:
    """Read expected quantities from the target's recorded series."""
    from decimal import Decimal, InvalidOperation

    series = next((s for s in dom.get("series", []) if s.get("type") == "pie"), {})
    try:
        points = [(p["name"], Decimal(str(p["value"]))) for p in series.get("data", ())]
        positive = [(name, value) for name, value in points if value.is_finite() and value > 0]
        name, value = positive[0]
        expected_pct = value / sum(v for _, v in positive) * 100
    except (KeyError, IndexError, TypeError, InvalidOperation, ZeroDivisionError):
        return ["DOM 证据缺少有效目标扇区序列"]
    tip = hover.get("tipText") or ""
    errors = []
    if hover.get("tipVisible") is not True or not tip:
        errors.append("真实鼠标悬停未见目标提示")
    if not name or name not in tip:
        errors.append("提示名称与目标扇区不符")
    numeric = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
    percent_hits = list(re.finditer(rf"({numeric})\s*[%％]", tip))
    if len(percent_hits) != 1 or abs(Decimal(percent_hits[0][1]) - expected_pct) > 1:
        errors.append("提示百分比缺失或与目标扇区不符")
    # Only a separate number after the series/item name can count as the quantity.
    after_name = tip.split(name, 1)[1] if name and name in tip else ""
    plain = re.sub(rf"{numeric}\s*[%％]", "", after_name)
    plain = re.sub(r"(?<=\d)[,，](?=\d{3}(?:\D|$))", "", plain)
    amounts = re.findall(numeric, plain)
    if len(amounts) != 1 or Decimal(amounts[0]) != value:
        errors.append("提示数量缺失或与目标扇区不符")
    if hover.get("movedOut") is not True:
        errors.append("移出后目标提示未恢复")
    return errors


def chrome_reopen_evidence(base_url: str, payload: dict, target_id: str,
                           reopen_png: Path, hover_png: Path,
                           frontend_root: Path, timeout: int = 120,
                           *, inject_decoy: bool = False) -> dict:
    """C（20261226）：真实 Chrome 重开 + 真实鼠标悬停取证（run 与测试共用）。

    - 目标按 data-component-id 定位，不取全页首图；测试夹具可注入反例图
      （inject_decoy=True，另一图在前）——真实复测**原样重开**，不插干扰图；
    - 显式等待字体、实例与数据稳定，不靠固定 sleep；
    - 真实鼠标移入**首个非零扇区中心角**的环中径点 → 读可见提示 →
      移出 → 提示消失恢复；dispatchAction 合成 showTip 不作通过判据；
    - 提示按实例归属核实（内容须含目标序列的状态名），百分比按
      value/total 独立计算核对（±1pp）；
    - 证据：全页截图×2 + 目标 clip 截图 + DOM/实例数据 JSON（含 SHA-256）。
    """
    import subprocess
    render_payload = payload
    if inject_decoy:
        decoy_section = {"id": "decoy-first-chart", "title": "反例图（非目标）",
                         "type": "line", "layout": {"x": 0, "y": 0, "w": 1, "h": 1}}
        render_payload = {**payload,
                          "sections": [decoy_section, *(payload.get("sections") or [])]}
    payload_path = reopen_png.parent / "reopen-payload.json"
    payload_path.write_text(json.dumps(
        {"template": render_payload, "targetId": target_id},
        ensure_ascii=False), encoding="utf-8")
    reopen_js = (
        "const { chromium } = require('playwright');\n"
        "const fs = require('fs');\n"
        "(async () => {\n"
        "  const b = await chromium.launch({channel: 'chrome', headless: true});\n"
        "  try {\n"
        "    const page = await b.newPage({viewport: {width: 900, height: 760}});\n"
        "    await page.goto(process.argv[2] + 'trial-render.html', {waitUntil: 'networkidle'});\n"
        "    const payload = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));\n"
        "    const result = await page.evaluate(\n"
        "      p => window.TrialRenderPage.render(p), payload);\n"
        "    await page.evaluate(() => window.TrialRenderPage.settle());\n"
        "    const targetId = process.argv[5];\n"
        "    await page.waitForFunction((tid) => {\n"
        "      const host = document.querySelector(`.paper-component[data-component-id='${tid}']`);\n"
        "      if (!host) return false;\n"
        "      const node = host.querySelector('.chart-example[data-chart-type=pie]');\n"
        "      if (!node) return false;\n"
        "      const chart = window.echarts && window.echarts.getInstanceByDom(node);\n"
        "      if (!chart) return false;\n"
        "      const opt = chart.getOption();\n"
        "      const series = Array.isArray(opt.series) ? opt.series : [opt.series];\n"
        "      return series.filter(Boolean).some(s => (s.data || []).filter(d => d && (d.value === undefined || Number(d.value) > 0)).length > 0);\n"
        "    }, targetId, {timeout: 8000});\n"
        "    await page.locator('.paper-component[data-component-id]').filter({has: page.locator('.chart-example[data-chart-type=pie]')})\n"
        "      .and(page.locator('[data-component-id=' + targetId + ']')).scrollIntoViewIfNeeded();\n"
        "    const geo = await page.evaluate((tid) => {\n"
        "      const first = document.querySelector('.paper-component');\n"
        "      const host = document.querySelector(`.paper-component[data-component-id='${tid}']`);\n"
        "      const node = host && host.querySelector('.chart-example[data-chart-type=pie]');\n"
        "      const chart = node && window.echarts && window.echarts.getInstanceByDom(node);\n"
        "      const rect = host ? host.getBoundingClientRect() : null;\n"
        "      let seriesOut = null;\n"
        "      if (chart) {\n"
        "        const opt = chart.getOption();\n"
        "        const series = Array.isArray(opt.series) ? opt.series : [opt.series];\n"
        "        seriesOut = series.filter(Boolean).map(s => ({type: s.type,\n"
        "          data: (s.data || []).map(d => d && d.name !== undefined ? {name: d.name, value: d.value} : d)}));\n"
        "      }\n"
        "      return {decoyFirst: !!(first && first.dataset.componentId !== tid),\n"
        "        targetFound: !!host, hasChart: !!chart,\n"
        "        rect: rect ? {x: rect.x, y: rect.y, width: rect.width, height: rect.height} : null,\n"
        "        series: seriesOut};\n"
        "    }, targetId);\n"
        "    await page.locator('.paper-component[data-component-id=' + targetId + ']').screenshot({path: process.argv[7]});\n"
        "    await page.screenshot({path: process.argv[4], fullPage: true});\n"
        "    // 悬停点：首个非零扇区的中心角 + 环中径（按实例几何计算，不取任意点）\n"
        "    const hoverInfo = await page.evaluate((tid) => {\n"
        "      const host = document.querySelector(`.paper-component[data-component-id='${tid}']`);\n"
        "      const node = host.querySelector('.chart-example[data-chart-type=pie]');\n"
        "      const chart = window.echarts.getInstanceByDom(node);\n"
        "      const opt = chart.getOption();\n"
        "      const series = Array.isArray(opt.series) ? opt.series[0] : opt.series;\n"
        "      const rect = node.getBoundingClientRect();\n"
        "      const pct = (v, total) => typeof v === 'string' && v.endsWith('%')\n"
        "        ? parseFloat(v) / 100 * total : Number(v);\n"
        "      const centerArg = series.center || ['50%', '50%'];\n"
        "      const cx = rect.x + pct(centerArg[0], rect.width);\n"
        "      const cy = rect.y + pct(centerArg[1], rect.height);\n"
        "      const radiusArg = series.radius;\n"
        "      // ECharts pie 的 radius 百分比相对 min(w,h)/2（不是 min(w,h)）。\n"
        "      const rBase = Math.min(rect.width, rect.height) / 2;\n"
        "      let rIn = 0, rOut = 0;\n"
        "      if (Array.isArray(radiusArg)) { rIn = pct(radiusArg[0], rBase); rOut = pct(radiusArg[1], rBase); }\n"
        "      else { rOut = pct(radiusArg || '70%', rBase); rIn = 0; }\n"
        "      const rMid = (Math.max(rIn, 0) + rOut) / 2 || Math.min(rect.width, rect.height) * 0.3;\n"
        "      // 首个非零扇区中心角：startAngle（默认 90°，12 点）顺时针累加\n"
        "      const data = (series.data || []).map(d => ({name: d.name,\n"
        "        value: typeof d.value === 'object' && d.value ? Number(d.value.value ?? d.value) : Number(d.value)}));\n"
        "      const startAngle = typeof series.startAngle === 'number' ? series.startAngle : 90;\n"
        "      const total = data.reduce((s, d) => s + (d.value > 0 ? d.value : 0), 0);\n"
        "      let acc = 0, first = null;\n"
        "      for (const d of data) {\n"
        "        if (!(d.value > 0)) continue;\n"
        "        const span = d.value / total * 360;\n"
        "        const midDeg = startAngle - (acc + span / 2);\n"
        "        acc += span;\n"
        "        if (first === null) {\n"
        "          const rad = midDeg * Math.PI / 180;\n"
        "          first = {name: d.name, value: d.value, share: d.value / total,\n"
        "            x: Math.round(cx + rMid * Math.cos(rad)),\n"
        "            y: Math.round(cy - rMid * Math.sin(rad)), rMid: Math.round(rMid)};\n"
        "        }\n"
        "      }\n"
        "      return {hover: first, total, viewport: {w: window.innerWidth, h: window.innerHeight}};\n"
        "    }, targetId);\n"
        "    const hoverPos = hoverInfo.hover || {x: 5, y: 5};\n"
        "    await page.mouse.move(hoverPos.x, hoverPos.y);\n"
        "    const tipState = ({tid, hidden}) => {\n"
        "      const host = document.querySelector('.paper-component[data-component-id=' + CSS.escape(tid) + ']');\n"
        "      const node = host.querySelector('.chart-example[data-chart-type=pie]');\n"
        "      const chart = window.echarts.getInstanceByDom(node);\n"
        "      const model = chart.getModel().getComponent('tooltip');\n"
        "      const view = model && chart.getViewOfComponentModel(model);\n"
        "      const el = view && view._tooltipContent && view._tooltipContent.el;\n"
        "      const text = el && el.isConnected && el.checkVisibility({opacityProperty:true, visibilityProperty:true})\n"
        "        ? el.innerText.trim() : '';\n"
        "      return hidden ? !text : text;\n"
        "    };\n"
        "    let tipVisible = false, tipText = null;\n"
        "    try {\n"
        "      const shown = await page.waitForFunction(tipState, {tid: targetId, hidden: false}, {timeout: 5000});\n"
        "      tipText = await shown.jsonValue();\n"
        "      tipVisible = true;\n"
        "    } catch (e) { tipVisible = false; }\n"
        "    await page.screenshot({path: process.argv[6], fullPage: true});\n"
        "    await page.mouse.move(5, 5);\n"
        "    let movedOut = false;\n"
        "    try {\n"
        "      await page.waitForFunction(tipState, {tid: targetId, hidden: true}, {timeout: 5000});\n"
        "      movedOut = true;\n"
        "    } catch (e) { movedOut = false; }\n"
        "    // 目标 DOM/实例数据（命名证据，落盘由调用方完成）\n"
        "    const domData = await page.evaluate((tid) => {\n"
        "      const host = document.querySelector(`.paper-component[data-component-id='${tid}']`);\n"
        "      const node = host && host.querySelector('.chart-example[data-chart-type=pie]');\n"
        "      const chart = node && window.echarts && window.echarts.getInstanceByDom(node);\n"
        "      const opt = chart ? chart.getOption() : null;\n"
        "      const series = opt ? (Array.isArray(opt.series) ? opt.series : [opt.series]) : [];\n"
        "      const box = el => { const r = el.getBoundingClientRect();\n"
        "        return {x:r.x,y:r.y,width:r.width,height:r.height}; };\n"
        "      const table = host.querySelector('.data-table');\n"
        "      const rows = table ? [...table.querySelectorAll('tbody tr')] : [];\n"
        "      const style = el => { const c = getComputedStyle(el);\n"
        "        return {borderColor:c.borderTopColor,borderWidth:c.borderTopWidth, color:c.color,\n"
        "          backgroundColor:c.backgroundColor, fontSize:c.fontSize}; };\n"
        "      const cells = rows.map(tr => [...tr.cells].map(cell => ({text:cell.innerText,\n"
        "        box:box(cell), style:style(cell), swatch:(() => {\n"
        "          const swatch = cell.querySelector('.table-swatch');\n"
        "          return swatch ? {box:box(swatch), style:style(swatch), visible:swatch.checkVisibility({opacityProperty:true,visibilityProperty:true})} : null; })()})));\n"
        "      return {targetId: tid, visible: !!host && host.getBoundingClientRect().width > 0,\n"
        "        rect: host ? (() => { const r = host.getBoundingClientRect();\n"
        "          return {x: r.x, y: r.y, width: r.width, height: r.height}; })() : null,\n"
        "        series: series.filter(Boolean).map(s => ({type: s.type, name: s.name,\n"
        "          center: s.center, radius: s.radius, startAngle: s.startAngle, clockwise:s.clockwise,\n"
        "          label:s.label, labelLine:s.labelLine,\n"
        "          data: (s.data || []).map(d => ({name: d.name, value: typeof d.value === 'object' && d.value ? d.value.value : d.value, color:d.itemStyle && d.itemStyle.color}))})),\n"
        "        targetChart: node && box(node), chartTitle: opt && opt.title,\n"
        "        text: [...host.querySelectorAll('[data-text-block]')].map(t => ({id:t.dataset.textBlock,text:t.innerText,box:box(t),visible:t.checkVisibility({opacityProperty:true,visibilityProperty:true})})),\n"
        "        tableRows: rows.length, cells, table: table && {box:box(table),style:style(table),hasHead:!!table.tHead}};\n"
        "    }, targetId);\n"
        "    console.log(JSON.stringify({render: result, geo, hoverPos, domData,\n"
        "      hover: {tipVisible, tipText, movedOut, expectName: hoverInfo.hover && hoverInfo.hover.name,\n"
        "        expectShare: hoverInfo.hover && hoverInfo.hover.share, total: hoverInfo.total}}));\n"
        "  } finally { await b.close(); }\n"
        "})();"
    )
    target_png = reopen_png.parent / "reopen-target.png"
    dom_json = reopen_png.parent / "reopen-dom.json"
    proc = subprocess.run(
        ["node", "-e", reopen_js, "reopen", base_url, str(payload_path),
         str(reopen_png), str(target_id), str(hover_png), str(target_png)],
        capture_output=True, text=True, timeout=timeout,
        cwd=str(frontend_root))
    result = None
    for line in proc.stdout.splitlines()[::-1]:
        line = line.strip()
        if line.startswith("{"):
            result = json.loads(line)
            break
    if proc.returncode != 0 or not result:
        raise RuntimeError(
            f"Chrome 重开失败 rc={proc.returncode} {(proc.stderr or '')[:200]}")
    dom_data = result.pop("domData", None)
    if dom_data is not None:
        blob = json.dumps(dom_data, ensure_ascii=False, indent=1)
        dom_json.write_text(blob, encoding="utf-8")
        result["domEvidence"] = {"path": dom_json.name,
                                 "sha256": hashlib.sha256(blob.encode("utf-8")).hexdigest()}
    for shot in (reopen_png, hover_png, target_png):
        if shot.exists():
            result.setdefault("shotDigests", {})[shot.name] = hashlib.sha256(
                shot.read_bytes()).hexdigest()
    # 提示归属与百分比独立核对（Python 侧，依据目标序列真实值）
    hover = result.get("hover") or {}
    tip = str(hover.get("tipText") or "")
    expect_name = hover.get("expectName")
    if tip and expect_name:
        hover["nameMatch"] = expect_name in tip
    # 百分比：tip 中「xx.x%」与 expectShare 对比（±1pp）
    if tip and hover.get("expectShare") is not None:
        m = re.search(r"(\d+(?:\.\d+)?)\s*%", tip)
        if m:
            tip_pct = float(m.group(1))
            want = float(hover["expectShare"]) * 100
            hover["percentOk"] = abs(tip_pct - want) <= 1.0
            hover["tipPercent"] = tip_pct
            hover["expectPercent"] = round(want, 1)
    return result


def _g7_probe_input(base_url, payload, comp, expected, lineage):
    from app.services.component_contract import component_at_path

    chart_path = list(lineage["rings"][0][0])
    series = component_at_path(comp, chart_path)["options"]["series"]
    # These select the bound series, not their inner/outer roles. Chrome measures those.
    series_ids = []
    for index in sorted(r[1] for r in lineage["rings"]):
        explicit_id = series[index].get("id")
        series_ids.append(str(explicit_id) if explicit_id is not None and explicit_id != "" else index)
    return {"baseUrl": base_url, "payload": {"targetId": comp["id"], "template": payload},
            "view": {"chartPath": chart_path, "tablePath": list(lineage["table"][0]),
                     "totalPath": list(lineage["summary"][0]), "totalBlock": lineage["summary"][1],
                     "seriesIds": series_ids, "rows": expected["rows"]}}


def _g7_chrome_probe(base_url, payload, comp, expected, lineage, out, frontend_root):
    import subprocess

    out.mkdir(parents=True)
    input_path = out / "input.json"
    input_path.write_text(json.dumps(_g7_probe_input(base_url, payload, comp, expected, lineage),
                                     ensure_ascii=False, indent=1), encoding="utf-8")
    probe = frontend_root / "验证/component222-browser-probe.cjs"
    try:
        proc = subprocess.run(["node", str(probe), str(input_path.resolve()), str(out.resolve())],
                              cwd=frontend_root, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired as exc:
        (out / "stderr.log").write_bytes(exc.stderr or b"")
        (out / "exit").write_text("124\n")
        return {"done": False, "probeExit": 124, "error": "G7 Chrome 探针超时"}
    except OSError as exc:
        (out / "stderr.log").write_text(str(exc))
        return {"done": False, "error": "无法启动 G7 Chrome 探针"}
    (out / "exit").write_text(f"{proc.returncode}\n")
    (out / "stderr.log").write_text(proc.stderr)
    artifacts = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in out.iterdir() if p.is_file()}
    return {"done": proc.returncode in (0, 1), "probeExit": proc.returncode, "artifacts": artifacts}


def _g7_probe_problems(out, evidence, payload, comp, expected, lineage):
    required_checks = set("""RENDER CHART_IDENTITY OUTER_ROWS OUTER_COLOR OUTER_GEOMETRY INNER_ROWS
        INNER_COLOR INNER_GEOMETRY RING_GAP LABEL_CONTENT LABEL_VISIBILITY LABEL_STYLE CENTER_TOTAL
        RIGHT_TOTAL TABLE_ROWS TABLE_SWATCH TABLE_STYLE LAYOUT CHROME_SETTINGS NO_DECORATIONS
        TOOLTIP_DEFAULT TOOLTIP_CONTENT TOOLTIP_EXIT""".split())
    try:
        if not evidence.get("done"):
            return [f"[Chrome] 探针未完成：{evidence.get('error') or evidence.get('probeExit')}"]
        digests = evidence["artifacts"]
        for name in {"input.json", "result.json", "exit", "rest.png"} | set(digests):
            if Path(name).name != name or hashlib.sha256((out / name).read_bytes()).hexdigest() != digests.get(name):
                return [f"[Chrome] 证据摘要不符：{name}"]
        recorded = json.loads((out / "input.json").read_text())
        if recorded != _g7_probe_input(recorded["baseUrl"], payload, comp, expected, lineage):
            return ["[Chrome] 探针输入与本轮载荷或原文基准不符"]
        result = json.loads((out / "result.json").read_text())
        rc = int((out / "exit").read_text())
        checks = result["checks"]
        problems = [f"[Chrome:{key}] 未通过" for key, passed in checks.items() if passed is not True]
        if rc != evidence.get("probeExit") or rc not in (0, 1) or (rc == 0) != (not problems):
            problems.append("[Chrome] 退出码与检查结果不一致")
        if rc == 0:
            if (not required_checks <= checks.keys() or result.get("expected") !=
                    {**recorded["view"], "targetId": comp["id"]} or result.get("errors") != []):
                problems.append("[Chrome] 缺完整判据或目标证据不符")
            for name in ["rest.png", "mouse-out.png", *(f"hover-{i}.png" for i in range(8))]:
                if name not in digests or _png_decode_error((out / name).read_bytes()):
                    problems.append(f"[Chrome] 缺有效截图：{name}")
        return problems
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return [f"[Chrome] 证据无法读取：{exc}"]


def _workbench_preview_evidence(work, report, target, base, proposal, revision, payload, receipt):
    names = ("opened", "reopened", "refreshed")
    previews = json.loads((work / "workbench-previews.json").read_text())
    observed = json.loads((work / "workbench-observations.json").read_text())
    if (observed.get("errors") != [] or not observed.get("chrome") or len(previews) != 3
            or [obs.get("name") for obs in observed["observations"]] != list(names)):
        raise ValueError("工作台未完成首开、重开、刷新后三次预览")
    endpoint = f"/api/reports/{report}/component/proposals/{proposal}/preview"
    for name, prev, obs in zip(names, previews, observed["observations"], strict=True):
        if obs.get("request") != dict(method="POST", path=endpoint, proposalRevision=revision, status=200):
            raise ValueError(f"{name}: 工作台预览请求身份不符")
        identity = tuple(prev.get(k) for k in ("proposalId", "proposalRevision", "targetId", "baseVersion", "status"))
        if identity != (proposal, revision, target, base, "WAITING_CONFIRMATION"):
            raise ValueError(f"{name}: 工作台预览响应身份不符")
        verification = prev.get("verification") or {}
        if (verification.get("status") != "rendered" or verification.get("verified") is not True
                or prev.get("previewPayload") != payload or not isinstance(payload, dict)
                or not receipt.get("proof") or (prev.get("trialReceipt") or {}).get("proof") != receipt["proof"]):
            raise ValueError(f"{name}: 工作台预览未验证或与固化载荷/凭据不符")
        for suffix in (".png", "-target.png"):
            if _png_decode_error((work / f"{name}{suffix}").read_bytes()):
                raise ValueError(f"{name}: 工作台截图无效 ({suffix})")
    return previews[-1]


def _run_workbench_previews(base_url, work, frontend_root, report, target, version, proposal,
                            revision, payload, receipt, comp, expected, lineage):
    import subprocess

    input_path = work / "workbench-input.json"
    driver_input = dict(baseUrl=base_url, reportId=report, targetId=target, proposalId=proposal,
                        version=version, revision=revision,
                        view=_g7_probe_input(base_url, payload, comp, expected, lineage)["view"])
    input_path.write_text(json.dumps(driver_input, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        proc = subprocess.run(["node", str(frontend_root / "验证/component222-workbench.cjs"),
                               str(input_path.resolve()), str(work.resolve())], cwd=frontend_root,
                              capture_output=True, text=True, timeout=100)
    except subprocess.TimeoutExpired as exc:
        (work / "workbench.log").write_bytes((exc.stdout or b"") + (exc.stderr or b"") + b"\nexit=124\n")
        raise RuntimeError("工作台预览超时；保留现场，不重发") from exc
    (work / "workbench.log").write_text(proc.stdout + proc.stderr + f"\nexit={proc.returncode}\n", encoding="utf-8")
    if proc.returncode:
        raise RuntimeError(f"工作台预览失败（退出码 {proc.returncode}，见 workbench.log）")
    return _workbench_preview_evidence(work, report, target, version, proposal, revision, payload, receipt)


def cmd_run(args) -> int:
    _ensure_backend_on_path()
    # C（20261226）：--one-request 必须显式携带——缺失在网络调用前拒绝。
    if not getattr(args, "one_request", False):
        print("BLOCKED: 缺少 --one-request——真实请求必须显式声明一次性")
        return 2
    work = Path(args.work)
    flag = work / "real-run.lock"
    # 独占创建锁：O_CREAT|O_EXCL——两个并发入口只有一个能创建成功。
    flag.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(flag), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps({"startedAt": time.time(),
                                 "pid": os.getpid()}, indent=1))
    except FileExistsError:
        print(f"BLOCKED: {flag} 已存在——本目录已执行过付费请求，禁止重复")
        return 2
    prepare = json.loads((work / "prepare.json").read_text(encoding="utf-8"))
    report_id = prepare["reportId"]
    db_path = work / "isolated.db"
    if not db_path.exists():
        print("BLOCKED: 先执行 prepare")
        return 2
    # C：prepare/run 必须绑定同一来源（规范化路径 + Trace）；源库不得充当工作库。
    source = args.source or prepare.get("source")
    trace = args.trace or prepare.get("trace")
    if (not source or not prepare.get("source") or not trace
            or os.path.realpath(source) != os.path.realpath(prepare["source"])
            or trace != prepare.get("trace")):
        print("BLOCKED: run 的来源和 Trace 必须与 prepare 一致")
        return 2
    if not Path(source).is_file():
        print("BLOCKED: 来源隔离库不可读")
        return 2
    if os.path.samefile(source, db_path):
        print("BLOCKED: 源库与工作库为同一文件")
        return 2
    sample = _read_source(source, trace)
    original_text = sample["text"]
    if (len(original_text) != TEXT_CHARS
            or hashlib.sha256(original_text.encode("utf-8")).hexdigest() != TEXT_SHA256
            or hashlib.sha256(_norm_def_bytes(sample["definition_json"])).hexdigest() != DEF_SHA256
            or (sample["report_id"], sample["target_id"], sample["base_version"])
            != (REPORT_ID, TARGET_ID, BASE_VERSION)
            or (report_id, prepare.get("targetId"), prepare.get("baseVersion"))
            != (REPORT_ID, TARGET_ID, BASE_VERSION)
            or prepare.get("definitionSha256") != DEF_SHA256
            or prepare.get("textSha256") != TEXT_SHA256):
        print("BLOCKED: 来源或基线身份与本轮冻结输入不一致")
        return 2
    from contextlib import closing
    with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT r.current_version, v.definition_json FROM reports r JOIN report_versions v"
            " ON v.report_id=r.report_id AND v.version=r.current_version WHERE r.report_id=?",
            (report_id,)).fetchone()
        if (not row or row[0] != BASE_VERSION
                or hashlib.sha256(_norm_def_bytes(row[1])).hexdigest() != DEF_SHA256):
            print("BLOCKED: 隔离库基线与 prepare 不一致")
            return 2
    os.environ["REPORT_SESSION_DB_PATH"] = str(db_path)
    os.environ["REPORT_LOG_DIR"] = str(work / "logs")
    os.environ["REPORT_RENDER_ARTIFACT_DIR"] = str(work / "render")
    env_file = os.environ.get("REPORT_ENV_FILE") or str(work / "no.env")
    os.environ["REPORT_ENV_FILE"] = env_file
    from app.config import get_settings
    get_settings.cache_clear()
    settings = get_settings()
    print(f"配置核对: agentImpl={settings.agent_impl} model={settings.design_model} "
          f"roundDeadline={settings.round_deadline_seconds}s "
          f"roundBudget={os.environ.get('REPORT_ROUND_MODEL_BUDGET')} "
          f"db={settings.session_db_path}")
    if settings.agent_impl != "real":
        print("BLOCKED: AGENT_IMPL 不是 real——禁止以 fake 冒充真实生成")
        return 2

    from app.config import Settings
    port = _free_port()
    import uvicorn
    from app.main import create_app
    from app.storage.sqlite_store import Store
    service_settings = Settings()
    service_settings.session_db_path = str(db_path)
    service_settings.log_dir = str(work / "logs")
    service_settings.env_file_used = env_file if Path(env_file).exists() else None
    service_settings.render_artifact_dir = str(work / "render")
    service_settings.render_base_url = f"http://127.0.0.1:{port}/"
    store = Store(str(db_path))
    app = create_app(settings=service_settings, store=store)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/system/info",
                                        timeout=2):
                break
        except Exception:
            time.sleep(0.2)
    else:
        print("BLOCKED: 隔离服务未能启动")
        server.should_exit = True
        return 2

    # ---- 预检（不调模型、不污染基线）：system/info + 真实 Chrome 渲染探针 ----
    try:
        info = json.loads(urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/system/info", timeout=5).read().decode())
        print(f"预检 system/info: impl={info.get('agentImpl')} model={info.get('model')} "
              f"reasoningEffort={os.environ.get('REPORT_DESIGN_REASONING_EFFORT') or '(缺省)'}")
    except Exception as exc:
        print(f"预检失败：{exc}")
        server.should_exit = True
        return 2
    # 省略 options：走管线自带 exampleChartOption('line')，保证可渲染；
    # 自拼的精简 options 会因缺坐标轴触发 ECharts setOption 内部错误。
    probe_tpl = {"title": "预检", "accent": "#4272ff",
                 "grid": {"preset": "4x3", "columns": 1, "rows": 1},
                 "targetId": "probe",
                 "sections": [{"id": "probe", "title": "预检", "type": "line",
                               "layout": {"x": 0, "y": 0, "w": 1, "h": 1}}]}
    frontend_root = Path(__file__).resolve().parents[2] / "frontend"
    probe_tpl_json = json.dumps(probe_tpl, ensure_ascii=False)
    # 注意：Node 版 Playwright 的 page.evaluate 只接受「函数对象 + 参数」；
    # 字符串表达式 + 参数会静默返回 undefined（实测），必须用函数形式。
    probe_js = (
        "const { chromium } = require('playwright');\n"
        "const tpl = " + json.dumps(probe_tpl_json) + ";\n"
        "(async () => {\n"
        "  const b = await chromium.launch({channel: 'chrome', headless: true});\n"
        "  try {\n"
        "    const page = await b.newPage({viewport: {width: 480, height: 300}});\n"
        "    await page.goto(process.argv[2] + 'trial-render.html', {waitUntil: 'networkidle'});\n"
        "    const out = await page.evaluate(\n"
        "      payload => window.TrialRenderPage.render(payload), JSON.parse(tpl));\n"
        "    console.log(JSON.stringify(out));\n"
        "  } finally { await b.close(); }\n"
        "})();"
    )
    try:
        import subprocess
        proc = subprocess.run(
            ["node", "-e", probe_js, "probe", f"http://127.0.0.1:{port}/"],
            capture_output=True, text=True, timeout=120,
            cwd=str(frontend_root))
        probe_result = None
        for line in proc.stdout.splitlines()[::-1]:
            line = line.strip()
            if line.startswith("{"):
                probe_result = json.loads(line)
                break
        if proc.returncode != 0 or not probe_result or probe_result.get("ok") is False:
            print(f"BLOCKED: 预检 Chrome 渲染失败 rc={proc.returncode} "
                  f"{(proc.stderr or '')[:160]} {json.dumps(probe_result, ensure_ascii=False)[:160]}")
            server.should_exit = True
            return 2
        print("预检 Chrome 渲染 OK（无模型、未写基线）")
    except subprocess.TimeoutExpired:
        print("BLOCKED: 预检 Chrome 渲染超时")
        server.should_exit = True
        return 2

    # ---- 一次真实生成请求（SSE 完整接收，禁止自动重发）----
    client_msg_id = f"replay-222-{int(time.time())}"
    body = json.dumps({"message": original_text, "clientMessageId": client_msg_id,
                       "targetId": TARGET_ID}, ensure_ascii=False)
    outer_timeout = float(os.environ.get("REPORT_ROUND_DEADLINE_SECONDS", "600")) + 90
    from app.services.trial_service import TrialService, canonical_sha256
    source_captures = {}
    resolve_examples = TrialService._resolve_examples

    def capture_examples(trial, supply_plan, after):
        resolved = resolve_examples(trial, supply_plan, after)
        if (resolved.ok and resolved.rows and trial.original_message_id == client_msg_id
                and trial.store is store and trial.report_id == report_id and trial.target_id == TARGET_ID):
            key = (trial.request_id, canonical_sha256([asdict(e) for e in resolved.evidence]))
            rows = copy.deepcopy(resolved.rows)
            previous = source_captures.setdefault(key, rows)
            if previous != rows:
                source_captures[key] = None  # one proof must not identify two different sources
        return resolved

    TrialService._resolve_examples = capture_examples
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=outer_timeout)) as conn:
            conn.request("POST", f"/api/reports/{report_id}/component/chat/stream",
                         body=body.encode("utf-8"), headers={"Content-Type": "application/json"})
            with conn.getresponse() as resp:
                timeline = read_sse(resp, resp.status, resp.getheader("Content-Type"),
                                    client_msg_id, report_id, TARGET_ID, BASE_VERSION)
    except (OSError, http.client.HTTPException):
        timeline = {"protocolVersion": 1, "httpStatus": None, "eventStream": False,
                    "clientMessageId": client_msg_id, "events": [], "problems": ["SSE_TRANSPORT"]}
    finally:
        TrialService._resolve_examples = resolve_examples
    events = timeline["events"]
    http_status = timeline["httpStatus"]
    print(f"SSE HTTP {http_status} outer_timeout={outer_timeout}s protocol={timeline['problems']}")
    result = _wire_result(timeline)
    proposal = result.get("proposal") or {}
    status = result.get("status")
    if status == "FAILED" or (status is None and timeline["problems"]):
        timeline["failureReadback"] = None
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
                conn.request("GET", f"/api/reports/{report_id}/component/requests/by-message/{client_msg_id}")
                with conn.getresponse() as resp:
                    if resp.status == 200:
                        timeline["failureReadback"] = _failure_readback_view(_json_object(resp.read()))
        except (OSError, http.client.HTTPException):
            pass  # The offline audit reports unavailable readback without resubmitting.
    print(f"轮次终态: status={status} proposal={proposal.get('proposalId')} "
          f"revision={proposal.get('proposalRevision')} "
          f"failure={(result.get('failure') or {}).get('code')}")
    chrome_evidence: dict = {"done": False}
    try:
        with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=3)) as db:
            gate_problems, _ = audit_sse_sqlite(db, timeline, report_id, TARGET_ID, BASE_VERSION)
    except sqlite3.Error:
        gate_problems = ["SQLITE_READ_FAILED"]
    if status == "COMPLETED" and not gate_problems:
        try:
            pid, revision = proposal["proposalId"], proposal["proposalRevision"]
            base_url = f"http://127.0.0.1:{port}/"
            with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as db:
                comp, payload, receipt = map(json.loads, db.execute(
                    "SELECT component_after, preview_payload_json, trial_receipt_json FROM proposal_revisions"
                    " WHERE proposal_id=? AND revision=?", (pid, revision)).fetchone())
            expected, lineage = _source_oracle(original_text, frozen=True), _display_lineage(comp)
            if (receipt.get("render") or {}).get("status") != "ok":
                raise RuntimeError("固化渲染凭据不是 ok")
            prev = _run_workbench_previews(base_url, work, frontend_root, report_id, TARGET_ID, BASE_VERSION,
                                           pid, revision, payload, receipt, comp, expected, lineage)
            payload = prev["previewPayload"]
            (work / "preview-result.json").write_text(
                json.dumps(prev, ensure_ascii=False, indent=1), encoding="utf-8")
            (work / "reopen-payload.json").write_text(json.dumps(
                {"targetId": TARGET_ID, "template": payload}, ensure_ascii=False), encoding="utf-8")
            chrome_evidence = _g7_chrome_probe(base_url, payload, comp, expected, lineage,
                                               work / "g7-reopen", frontend_root)
            print(f"G7 Chrome 重开探针退出码：{chrome_evidence.get('probeExit')}")
        except Exception as exc:
            chrome_evidence["error"] = f"{type(exc).__name__}: {exc}"[:300]
            print(f"Chrome/preview 验收异常：{chrome_evidence['error']}")
    server.should_exit = True
    thread.join(timeout=10)
    store.close()
    (work / "sse-timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=1), encoding="utf-8")
    (work / "run-result.json").write_text(json.dumps(
        {"status": status, "proposal": proposal, "failure": result.get("failure"),
         "httpStatus": http_status, "events": len(events),
         "protocolPassed": not gate_problems,
         "chromeEvidence": chrome_evidence},
        ensure_ascii=False, indent=1), encoding="utf-8")
    if status == "COMPLETED" and not gate_problems:
        try:
            with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as archive:
                identity, *_ = _replay_subject(archive, work)
            sources = source_captures.get((identity["requestId"], identity["exampleProvenanceHash"]))
            if not sources:
                raise ValueError("未取得与最终凭据对应的已验证源")
            fd = os.open(work / "verified-sources.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as source_file:
                json.dump({"identity": identity, "sources": sources}, source_file, ensure_ascii=False)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            print(f"BLOCKED[来源]: {exc}")
    return cmd_check(argparse.Namespace(work=work, expect_failure=False))


def cmd_check(args) -> int:
    _ensure_backend_on_path()
    work = Path(args.work)
    prepare = json.loads((work / "prepare.json").read_text(encoding="utf-8"))
    run_result_path = work / "run-result.json"
    if not run_result_path.exists():
        print("BLOCKED: 没有 run 结果（先执行 run）")
        return 2
    run_result = json.loads(run_result_path.read_text(encoding="utf-8"))
    # Audit facts are always derived from this check, never carried in from a summary.
    run_result["audit"] = {}
    problems: list[str] = []
    proposal = run_result.get("proposal") or {}
    proposal_id = proposal.get("proposalId")
    revision = proposal.get("proposalRevision")
    # Revalidate the saved projection rather than trusting the run summary.
    timeline_path = work / "sse-timeline.json"
    try:
        timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
        if not isinstance(timeline, dict):
            timeline = {}
    except (OSError, ValueError):
        timeline = {}
    # ---- 新只读连接核验 ----
    db_path = work / "isolated.db"
    if getattr(args, "snapshot", None):
        snap = Path(args.snapshot)
        if not snap.exists():
            print(f"BLOCKED: 快照不存在 {snap}")
            return 2
        db_path = snap
        run_result.setdefault("audit", {})["snapshot"] = str(snap)
    # G4（20261227）：受控回放环境身份从 prepare.json 参数化（非 222 时跳过
    # 222 专属的基线摘要/版本历史核对）；真实 222 批次仍用内置常量严格核对。
    exp_report = prepare.get("reportId") or REPORT_ID
    exp_target = prepare.get("targetId") or TARGET_ID
    exp_base = int(prepare.get("baseVersion") or BASE_VERSION)
    is_222_batch = (exp_report == REPORT_ID and exp_base == BASE_VERSION)
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=3)
        return _check_snapshot(args, conn, work, prepare, run_result, timeline, problems,
                               exp_report, exp_target, exp_base, is_222_batch, proposal_id, revision)
    except (sqlite3.Error, ValueError, TypeError, AttributeError, KeyError, IndexError) as exc:
        return _save_check(work, run_result, [*problems, f"CHECK_READ_FAILED:{type(exc).__name__}"])


def _check_snapshot(args, conn, work, prepare, run_result, timeline, problems,
                    exp_report, exp_target, exp_base, is_222_batch, proposal_id, revision):
    try:
        conn.execute("PRAGMA query_only=1")
        conn.execute("BEGIN")
        report = conn.execute(
            "SELECT current_version FROM reports WHERE report_id=?", (exp_report,)).fetchone()
        current_version = report[0] if report else None
        versions = conn.execute(
            "SELECT version, definition_json FROM report_versions WHERE report_id=? ORDER BY version",
            (exp_report,)).fetchall()
        baseline_digest = prepare.get("definitionSha256")
        if current_version != exp_base:
            problems.append(f"当前版本 {current_version} ≠ 基线 {exp_base}")
        if is_222_batch and ([v for v, _ in versions] != list(range(1, BASE_VERSION + 1))
                             or len(versions) != prepare.get("versions")):
            problems.append("版本历史数量或序号与预检不符")
        if not is_222_batch:
            baseline_digest = None
        if not baseline_digest:
            # 受控回放：无预检摘要可比——仅校验库中定义可解析
            for _, definition in versions:
                _norm_def_bytes(definition)
        elif any(hashlib.sha256(_norm_def_bytes(definition)).hexdigest() != baseline_digest
                 for _, definition in versions):
            problems.append("版本定义与预检摘要不符")
        audit = run_result.setdefault("audit", {})
        audit.update(versionCount=len(versions), currentVersion=current_version)

        protocol_problems, identities = audit_sse_sqlite(conn, timeline, exp_report, exp_target, exp_base)
        problems.extend(protocol_problems)
        audit.update(identities)
        if protocol_problems:
            return _save_check(work, run_result, problems)
        wire = _wire_result(timeline)
        status = wire.get("status")
        summary_proposal = run_result.get("proposal")
        summary_ref = _proposal_ref(summary_proposal) if summary_proposal is not None and summary_proposal != {} else {}
        if (status != run_result.get("status") or (wire.get("proposal") or {}) != summary_ref
                or wire.get("failure") != run_result.get("failure")
                or timeline.get("httpStatus") != run_result.get("httpStatus")
                or len(timeline["events"]) != run_result.get("events")):
            return _save_check(work, run_result, [*problems, "RUN_SUMMARY_MISMATCH：轮次终态或草案身份不符"])
        if args.expect_failure or status != "COMPLETED":
            if status == "FAILED" and args.expect_failure and not problems:
                return _save_check(work, run_result, [], failure_verified=True)
            return _save_check(work, run_result, [*problems, "EXPECTED_FAILURE_REQUIRED" if args.expect_failure
                                                 else "BUSINESS_NOT_COMPLETED"])
        request_id = identities["requestId"]
        row = conn.execute(
            "SELECT pr.trial_receipt_json, pr.preview_payload_json, pr.supply_id FROM proposal_revisions pr"
            " JOIN proposals p USING(proposal_id) WHERE p.report_id=? AND p.target_id=?"
            " AND p.base_version=? AND p.proposal_id=? AND pr.request_id=? AND pr.revision=?"
            " AND p.current_revision=pr.revision AND p.status='WAITING_CONFIRMATION'"
            " AND pr.status='WAITING_CONFIRMATION'",
            (exp_report, exp_target, exp_base, proposal_id, request_id, revision)).fetchone()
        payload = None  # D：载荷契约核对在 row 缺失时安全跳过
        if not row:
            problems.append("读不到本轮同身份的待确认草案修订")
        else:
            receipt = json.loads(row[0] or "{}")
            payload = json.loads(row[1] or "null")
            render_status = (receipt.get("render") or {}).get("status")
            audit.update(renderStatus=render_status, hasPreviewPayload=payload is not None,
                         requirementVersion=receipt.get("requirementsVersion"))
            if render_status != "ok" or not isinstance(payload, dict):
                problems.append("修订缺已验证的渲染凭据或预览数据")
            if (receipt.get("reviewProof") or {}).get("status") != "ACCEPTED":
                problems.append("本轮修订缺少通过的复核凭据")
            preview_path = work / "preview-result.json"
            preview = json.loads(preview_path.read_text()) if preview_path.is_file() else {}
            if (preview.get("proposalId"), preview.get("proposalRevision"), preview.get("targetId"),
                preview.get("baseVersion")) != (proposal_id, revision, exp_target, exp_base):
                problems.append("POST 预览身份不符")
            if ((preview.get("verification") or {}).get("verified") is not True
                    or preview.get("previewPayload") != payload):
                problems.append("POST 预览缺已验证的渲染或与库中预览不一致")
            input_path = work / "reopen-payload.json"
            captured = json.loads(input_path.read_text()) if input_path.is_file() else {}
            if captured != {"targetId": exp_target, "template": payload}:
                diff_key = next((k for k in set(captured) | {"targetId", "template"}
                                 if captured.get(k) != {"targetId": exp_target,
                                                        "template": payload}.get(k)), "?")
                problems.append(f"Chrome 重开输入与已核实预览不一致（键 {diff_key}）")

        # G4（20261227）：独立原文基准——期望只来自本轮库中的原文，
        # 与被测候选无关；识别「图/提示/表格彼此一致但全错」。
        expected_rows = None
        lineage = None
        tracked = is_222_batch or (work / "verified-sources.json").is_file()
        try:
            if tracked:
                subject, original_text, declared, _, supply, evidence = _replay_subject(conn, work)
                audit.update(subject)
                expected_rows = _source_oracle(original_text, frozen=is_222_batch)
                lineage = _display_lineage(declared)
                _verified_source_inputs(work, subject, evidence, lineage, supply)
            drow = conn.execute(
                "SELECT d.original_text FROM design_requests d WHERE d.request_id=?",
                (request_id,)).fetchone() if request_id else None
            original_text = drow[0] if drow else None
            srow = conn.execute(
                "SELECT results_json FROM supply_records WHERE supply_id="
                " ? AND proposal_id=? AND revision=? AND report_id=? AND target_id=?",
                (row[2], proposal_id, revision, exp_report, exp_target)).fetchone() if row and not tracked else None
            if not tracked:
                supply_results = json.loads(srow[0]) if srow and srow[0] else {}
                expected_rows = _oracle_expected_rows(original_text or "")
            if not tracked and expected_rows and supply_results:
                _mism = _oracle_supply_mismatches(expected_rows, supply_results)
                audit["oracleRows"] = len(expected_rows["rows"])
                audit["oracleTotal"] = expected_rows["total"]
                problems.extend(f"原文基准不符：{m}" for m in _mism[:6])
        except Exception as exc:  # noqa: BLE001 —— oracle 失败如实入 problems
            problems.append(f"[来源身份] 原文/供数核对异常：{type(exc).__name__}: {exc}"[:200])

        # D（20261227 §5）：渲染载荷逐位置契约核对——两环/表格/总数位/图例
        # 全对但与原文不符的「假成功」在此检出（基准只来自原文）。
        try:
            drow2 = conn.execute(
                "SELECT component_after FROM proposal_revisions"
                " WHERE proposal_id=? AND revision=?",
                (proposal_id, revision)).fetchone()
            declared = json.loads(drow2[0]) if drow2 and drow2[0] else None
            if expected_rows and isinstance(payload, dict):
                # 库中的 preview_payload 是模板本身；按验收目标包装后核对。
                if tracked and lineage:
                    problems.extend(_tracked_payload_problems(payload, declared, expected_rows, lineage))
                elif not tracked:
                    problems.extend(_payload_contract_problems(
                        {"targetId": exp_target, "template": payload}, declared, expected_rows))
                audit["payloadContract"] = "checked"
        except Exception as exc:  # noqa: BLE001
            problems.append(f"载荷契约核对异常：{type(exc).__name__}: {exc}"[:200])

        chrome = run_result.get("chromeEvidence") or {}
        audit.update(chromeDone=chrome.get("done"), renderOk=(chrome.get("render") or {}).get("ok"))
        if tracked:
            audit["chromeProbeExit"] = chrome.get("probeExit")
            if row:
                try:
                    last = _workbench_preview_evidence(work, exp_report, exp_target, exp_base, proposal_id,
                                                       revision, payload, receipt)
                    if last != preview:
                        raise ValueError("最终预览结果不是工作台刷新后的响应")
                    audit["workbenchPreviews"] = 3
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    problems.append(f"[工作台] {exc}")
            if lineage and isinstance(payload, dict):
                problems.extend(_g7_probe_problems(work / "g7-reopen", chrome, payload, declared,
                                                   expected_rows, lineage))
        elif not chrome.get("done") or chrome.get("error"):
            problems.append(f"Chrome 重开/悬停未完成：{chrome.get('error') or '无证据'}")
        else:
            if (chrome.get("render") or {}).get("ok") is not True:
                problems.append("Chrome 重开渲染失败")
            dom_path = work / "reopen-dom.json"
            metadata = chrome.get("domEvidence") or {}
            if (metadata.get("path") != dom_path.name or not dom_path.is_file()
                    or hashlib.sha256(dom_path.read_bytes()).hexdigest() != metadata.get("sha256")):
                problems.append("DOM 证据摘要或文件不符")
            else:
                dom = json.loads(dom_path.read_text())
                if dom.get("targetId") != exp_target or dom.get("visible") is not True:
                    problems.append("DOM 目标身份或可见状态不符")
                problems.extend(_hover_errors(chrome.get("hover") or {}, dom))
            digests = chrome.get("shotDigests") or {}
            for shot in ("reopen.png", "hover.png", "reopen-target.png"):
                shot_path = work / shot
                if not shot_path.is_file():
                    problems.append(f"缺截图 {shot}")
                    continue
                data = shot_path.read_bytes()
                if hashlib.sha256(data).hexdigest() != digests.get(shot):
                    problems.append(f"截图 {shot} 摘要不符")
                if error := _png_decode_error(data):
                    problems.append(f"截图 {shot} 无法验收：{error}")
    finally:
        conn.close()
    return _save_check(work, run_result, problems)


def _save_check(work, run_result, problems, *, failure_verified=False):
    (work / "check.json").write_text(json.dumps(
        {"ok": not problems and not failure_verified, "failureEvidenceVerified": failure_verified, "problems": problems,
         "audit": run_result.get("audit")}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    if failure_verified:
        print("FAILURE EVIDENCE VERIFIED（不是业务成功）")
        return 0
    if problems:
        print("CHECK FAILED:")
        for p in problems:
            print(" -", p)
        return 1
    print("CHECK OK")
    print(json.dumps(run_result.get("audit"), ensure_ascii=False, indent=1))
    return 0


def cmd_archive(args) -> int:
    """G6（20261227）：一致性快照——SQLite backup API、integrity_check、
    关键行核对、原子落名、写摘要；拒绝覆盖已有快照。"""
    import sqlite3 as _sq
    work = Path(args.work)
    db = work / "isolated.db"
    if not db.exists():
        print(f"BLOCKED: {db} 不存在（先执行 run）")
        return 2
    out = Path(args.out)
    if out.exists():
        print(f"BLOCKED: {out} 已存在（拒绝覆盖已有快照）")
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / (out.name + ".tmp-archive")
    src = _sq.connect(f"file:{db}?mode=ro", uri=True)
    try:
        dst = _sq.connect(str(tmp))
        src.backup(dst)
        dst.commit()
        dst.close()
        check = _sq.connect(str(tmp))
        integrity, = check.execute("PRAGMA integrity_check").fetchone()
        counts = {}
        for table in ("reports", "report_versions", "proposals",
                      "proposal_revisions", "trace_runs", "trace_events"):
            exists = check.execute(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone()[0]
            counts[table] = (check.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                             if exists else -1)
        cols = {c[1] for c in check.execute("PRAGMA table_info(reports)").fetchall()}
        ver_col = "current_version" if "current_version" in cols else "version"
        rows = check.execute(
            f"SELECT report_id, {ver_col} FROM reports ORDER BY report_id").fetchall()
        check.close()
        if integrity != "ok":
            tmp.unlink(missing_ok=True)
            print(f"BLOCKED: integrity_check={integrity}")
            return 2
        # 演练库允许零修订（archive 自身只保证一致性）；真实批次由 check 判修订数。
        if not rows:
            tmp.unlink(missing_ok=True)
            print(f"BLOCKED: 关键行异常 reports={rows}")
            return 2
        current = {rid: ver for rid, ver in rows}
        tmp.replace(out)  # 原子落名
        digest = hashlib.sha256(out.read_bytes()).hexdigest()
        meta = {"source": str(db), "out": str(out), "integrity": integrity,
                "counts": counts, "currentVersion": current,
                "sha256": digest, "bytes": out.stat().st_size}
        (out.parent / (out.name + ".archive-meta.json")).write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        print("ARCHIVE OK")
        print(json.dumps(meta, ensure_ascii=False, indent=1))
        return 0
    finally:
        src.close()


def _both_rings_match(series: list, rows: list) -> bool:
    visible = [pair for pair in rows if pair[1] > 0]
    return len(visible) == 4 and series == [visible, visible]


def _replay_subject(conn, work):
    """Resolve exactly the revision named by this run, never a global r1."""
    from app.services.trial_service import canonical_sha256
    prepare, timeline, run = (json.loads((work / name).read_text()) for name in
                              ("prepare.json", "sse-timeline.json", "run-result.json"))
    report, target, base = (prepare[k] for k in ("reportId", "targetId", "baseVersion"))
    mid = timeline["clientMessageId"]
    proposal = run["proposal"]
    pid, rev = proposal["proposalId"], proposal["proposalRevision"]
    if not all((report, target, base, mid, pid)) or type(rev) is not int or rev != 1:
        raise ValueError("本轮回放身份不完整或不是 r1")
    rows = conn.execute(
        "SELECT t.trace_id, d.request_id, d.original_text, d.result_json, pr.component_after,"
        " pr.preview_payload_json, pr.trial_receipt_json, pr.supply_id, s.window_json,"
        " s.signatures_json, s.results_json, s.data_identity, s.generator_version"
        " FROM trace_runs t JOIN design_requests d ON d.request_id=t.request_id"
        " AND d.session_id=t.session_id AND d.report_id=t.report_id AND d.target_id=t.target_id"
        " JOIN proposal_revisions pr ON pr.request_id=d.request_id"
        " JOIN proposals p ON p.proposal_id=pr.proposal_id AND p.session_id=d.session_id"
        " AND p.report_id=d.report_id AND p.target_id=d.target_id AND p.base_version=d.base_version"
        " JOIN supply_records s ON s.supply_id=pr.supply_id AND s.report_id=p.report_id"
        " AND s.target_id=p.target_id AND ((s.proposal_id=p.proposal_id AND s.revision=pr.revision)"
        " OR (s.proposal_id IS NULL AND s.revision IS NULL))"
        " WHERE t.client_message_id=? AND d.original_msg_id=? AND t.report_id=? AND t.target_id=?"
        " AND d.base_version=? AND d.status='COMPLETED' AND t.status='completed'"
        " AND p.proposal_id=? AND pr.revision=? AND p.current_revision=pr.revision"
        " AND p.status='WAITING_CONFIRMATION' AND pr.status='WAITING_CONFIRMATION'",
        (mid, mid, report, target, base, pid, rev)).fetchall()
    if len(rows) != 1:
        raise ValueError("Trace → request → proposal/revision → supply 不能唯一关联")
    trace, req, text, result, comp, payload, receipt, sid, window, sig, results, data_id, gen = rows[0]
    if conn.execute("SELECT count(*) FROM proposal_revisions WHERE request_id=?", (req,)).fetchone()[0] != 1:
        raise ValueError("本轮请求不是唯一修订")
    ref = json.loads(result).get("proposal") or {}
    if (ref.get("proposalId"), ref.get("proposalRevision")) != (pid, rev):
        raise ValueError("请求结果与 SSE 草案身份不符")
    comp, payload, receipt = map(json.loads, (comp, payload, receipt))
    supply = dict(window=json.loads(window), signatures=json.loads(sig), results=json.loads(results),
                  dataIdentity=data_id, generatorVersion=gen)
    proof = receipt.get("proof") or {}
    for key, value in (("componentHash", comp), ("previewPayloadHash", payload), ("supplyHash", supply),
                       ("exampleProvenanceHash", receipt.get("exampleProvenance"))):
        if value is None or proof.get(key) != canonical_sha256(value):
            raise ValueError(f"固化凭据 {key} 不符")
    if ((receipt.get("supplyIdentity") or {}).get("supplyId") != sid or comp.get("id") != target
            or (receipt.get("reviewProof") or {}).get("status") != "ACCEPTED"
            or (receipt.get("render") or {}).get("status") != "ok"):
        raise ValueError("供数、组件或复核/渲染凭据不符")
    identity = dict(traceId=trace, requestId=req, proposalId=pid, proposalRevision=rev, supplyId=sid,
                    exampleProvenanceHash=proof["exampleProvenanceHash"], supplyHash=proof["supplyHash"])
    return identity, text, comp, payload, supply, receipt["exampleProvenance"]


def _source_oracle(text, *, frozen):
    expected = _oracle_expected_rows(text)
    benchmark = [("正常", 74, "#CCFF75"), ("故障", 13, "#FF595E"), ("危险", 3, "#FFD58A"),
                 ("未知", 5, "#D5E5F2"), ("禁止", 0, "#000000")]
    if (not expected or expected["total"] != 95 or
            [(r["label"], r["value"], r.get("color")) for r in expected["rows"]] != benchmark
            or (frozen and (len(text) != TEXT_CHARS or hashlib.sha256(text.encode()).hexdigest() != TEXT_SHA256))):
        raise ValueError("独立原文不符合五行、配色和合计 95 基准")
    return expected


def _one(items, role):
    if len(items) != 1:
        raise ValueError(f"[{role}] 预期唯一，实际 {len(items)}")
    return items[0]


def _display_lineage(comp):
    from app.services.component_contract import component_at_path, slot_references, table_text_fields
    from app.services.display_data_plan import validate_display_data_plan
    plan = comp.get("displayDataPlan")
    if not isinstance(plan, dict) or validate_display_data_plan(plan):
        raise ValueError("无合法展示数据计划")
    datasets = {ds["id"]: ds for ds in plan["datasets"]}
    outputs = {out["slotId"]: out for out in plan["outputs"]}
    refs = [(ref, component_at_path(comp, ref.get("path") or [])) for ref in slot_references(comp)]
    refs = [(ref, node) for ref, node in refs if isinstance(node, dict)]
    rings = []
    for ref, node in refs:
        if ref["slot"] != "chart" or node.get("type") not in {"pie", "donut", "rose"}:
            continue
        series = (node.get("options") or {}).get("series") or []
        for mapping in ref.get("series") or []:
            sid, idx = mapping.get("seriesId"), mapping.get("index")
            hits = [i for i, s in enumerate(series) if s.get("type") == "pie" and
                    (sid in (s.get("id"), s.get("name")) if sid else type(idx) is int and i == idx)]
            rings.append((tuple(ref.get("path") or []), _one(hits, "系列身份"), ref["slotId"],
                          mapping.get("nameField") or ref.get("nameField") or "name",
                          mapping.get("valueField") or ref.get("valueField") or "value"))
    if len(rings) != 2 or len({r[0] for r in rings}) != 1 or {r[1] for r in rings} != {0, 1}:
        raise ValueError("[两环] 必须分别绑定同一图表的两条系列")
    rings.sort()
    chart_path = rings[0][0]
    label, amount = rings[0][3:]
    if rings[1][3:] != (label, amount):
        raise ValueError("[两环] 名称及数量字段未共享")
    tref, table = _one([(r, n) for r, n in refs if r["slot"] in {"table", "chart"}
                        and n.get("type") == "table"], "表格")
    cols = table["table"]["columns"]
    if len(cols) != 2 or {f for _, f in table_text_fields(cols[1])} != {label, amount}:
        raise ValueError("[表格] 第二列未消费状态和数量")
    if cols[0].get("format") != "swatch":
        raise ValueError("[色块] 首列不是色块")
    color = (cols[0].get("swatch") or {}).get("colorField") or "color"
    totals = {}
    for ref, node in refs:
        slot, sid = ref["slot"], ref["slotId"]
        token = "{{slots.%s}}" % sid
        path = tuple(ref.get("path") or [])
        if slot == "title" and path == chart_path:
            title = (node.get("options") or {}).get("title") or {}
            if isinstance(title, dict) and str(title.get("text", "")).strip() == token:
                totals.setdefault("center", []).append((path, None, sid))
        elif slot.startswith("text:"):
            block_id = slot[5:]
            for b in (node.get("text") or {}).get("blocks") or []:
                if b.get("id") == block_id and re.fullmatch(r"设备总数\s*[:：]\s*" + re.escape(token),
                                                           b.get("content", "").strip()):
                    totals.setdefault("summary", []).append((path, block_id, sid))
    center, summary = (_one(totals.get(k, []), k) for k in ("center", "summary"))

    def root(sid):
        visited = set()
        while sid not in datasets:
            if sid in visited or sid not in outputs:
                raise ValueError(f"槽 {sid} 无可追溯数据集")
            visited.add(sid)
            sid = outputs[sid]["from"]
        return sid

    for _, _, sid in (center, summary):
        if outputs.get(sid, {}).get("op") != "sum" or outputs[sid].get("field") != amount:
            raise ValueError("[总数] 必须对共享数量字段求和")
    slots = {rings[0][2], rings[1][2], tref["slotId"], center[2], summary[2]}
    dataset = _one(sorted({root(sid) for sid in slots}), "共享源")
    if datasets[dataset].get("source") != "userExample" or not {label, amount, color} <= datasets[dataset]["fields"].keys():
        raise ValueError("[共享源] 缺已声明的原文状态、数量或颜色字段")
    return dict(plan=plan, dataset=dataset, label=label, amount=amount, color=color, rings=rings,
                table=(tuple(tref.get("path") or []), tref["slotId"]), center=center, summary=summary)


def _verified_source_inputs(work, identity, evidence, lineage, supply):
    from app.services.display_data_plan import evaluate_display_data_plan, normalize_example_rows, plan_data_identity
    capture_path = work / "verified-sources.json"
    if not capture_path.is_file():
        raise ValueError("缺本轮已验证原始源；不能从派生供数还原")
    capture = json.loads(capture_path.read_text())
    if capture.get("identity") != identity or not isinstance(capture.get("sources"), dict):
        raise ValueError("源记录与本轮修订/供数凭据不符")
    sources = {}
    results = supply["results"]
    for ds in lineage["plan"]["datasets"]:
        dsid = ds["id"]
        if ds["source"] == "userExample":
            if dsid not in capture["sources"]:
                raise ValueError(f"缺原始源 {dsid}")
            rows, problems = normalize_example_rows(capture["sources"][dsid], ds, path=dsid)
            if problems:
                raise ValueError(f"原始源 {dsid} 字段无效")
            sources[dsid] = rows
            by_key = {str(r[ds["rowKey"]]): r for r in rows}
            for field in (e for e in evidence if e["dataset"] == dsid):
                if by_key.get(str(field["stable_key"]), {}).get(field["field"]) != field["value"]:
                    raise ValueError(f"原始源 {dsid} 与字段凭据不符")
        elif ds["source"] == "binding":
            bound = results.get(ds.get("bindingSlotId"), {})
            if bound.get("source") == "displayPlan" or not isinstance(bound.get("rows"), list):
                raise ValueError(f"无法追溯绑定源 {dsid}")
            sources[dsid] = bound["rows"]
    signatures = supply["signatures"]
    plan_ids = {s.get("dataIdentity") for s in signatures if s.get("source") == "displayPlan"}
    bound_ids = sorted(s["slotId"] for s in signatures if s.get("source") == "bound")
    # The plan hashes the input window; the persisted supply stores the resolved window.
    possible_ids = {plan_data_identity(lineage["plan"], sources, window=window, binding_signature=bound_ids)
                    for window in (None, supply["window"])}
    if len(plan_ids) != 1 or not plan_ids <= possible_ids:
        raise ValueError("原始源与固化计划输入摘要不符")
    values, problems, _ = evaluate_display_data_plan(lineage["plan"], sources)
    if problems:
        raise ValueError("原始源无法重算固化供数")
    for sid, result in results.items():
        if result.get("source") == "displayPlan":
            key = "rows" if isinstance(values.get(sid), list) else "value"
            if sid not in values or key not in result or result[key] != values[sid]:
                raise ValueError(f"源重算与本轮供数槽 {sid} 不符")
    return sources


def _tracked_payload_problems(payload, component, expected, lineage):
    from app.services.component_contract import component_at_path
    try:
        section = _one([s for s in payload["sections"] if s.get("id") == component["id"]], "目标")
    except ValueError as exc:
        return [str(exc)]
    problems = []
    expected_pairs = [[r["label"], r["value"]] for r in expected["rows"]]
    chart = component_at_path(section, list(lineage["rings"][0][0])) or {}
    series = (chart.get("options") or {}).get("series") or []
    if not _both_rings_match([[[d.get("name"), d.get("value")] for d in s.get("data", [])]
                              for s in series if s.get("type") == "pie"], expected_pairs):
        problems.append("[两环] 两条系列必须各为原文顺序的四个正值扇区")
    table = component_at_path(section, list(lineage["table"][0])) or {}
    rows = (table.get("table") or {}).get("rows") or []
    fields = [lineage[k] for k in ("label", "amount", "color")]
    if [[r.get(f) for f in fields] for r in rows] != [
            [r["label"], r["value"], r["color"]] for r in expected["rows"]]:
        problems.append("[表格] 五行名称、数量、配色或顺序不符")
    title = (chart.get("options") or {}).get("title") or {}
    if not isinstance(title, dict) or str(title.get("text", "")).strip() != str(expected["total"]):
        problems.append("[center] 圆心总数不符")
    path, block_id, _ = lineage["summary"]
    summary = component_at_path(section, list(path)) or {}
    texts = [b.get("content", "").strip() for b in (summary.get("text") or {}).get("blocks", [])
             if b.get("id") == block_id]
    if len(texts) != 1 or not re.fullmatch(r"设备总数\s*[:：]\s*" + str(expected["total"]), texts[0]):
        problems.append("[summary] 右上总数不符")
    return problems


def cmd_counterfactual(args) -> int:
    """G4（20261227）：独立 74→75 对照——不调模型、不改原批次。

    从快照读取本轮实际候选/供数/载荷，源层仅变更一行（首行数量 74→75），
    经真实来源解析、计划求值、物化与 Chrome 渲染产生对照页面；断言两处
    总数 95→96、其余行不变、比例按新分母更新。输出写入 --out。"""
    _ensure_backend_on_path()
    import sqlite3 as _sq
    work = Path(args.work)
    snap = Path(args.snapshot)
    out_dir = Path(args.out)
    if not snap.exists():
        print(f"BLOCKED: 快照不存在 {snap}")
        return 2
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = _sq.connect(f"{snap.resolve().as_uri()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=1")
    try:
        identity, text, comp, payload, supply, evidence = _replay_subject(conn, work)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
        print(f"BLOCKED[身份]: {exc}")
        return 2
    finally:
        conn.close()
    from app.services.display_data_plan import evaluate_display_data_plan
    from app.services.simulated_data import apply_supply_to_component
    from subprocess import TimeoutExpired
    import http.server

    try:
        expected = _source_oracle(text, frozen=comp["id"] == TARGET_ID)
        lineage = _display_lineage(comp)
        inputs = _verified_source_inputs(work, identity, evidence, lineage, supply)
        dataset, label, amount, color = (lineage[k] for k in ("dataset", "label", "amount", "color"))
        baseline_rows = inputs[dataset]
        actual = [[row[k] for k in (label, amount, color)] for row in baseline_rows]
        wanted = [[row[k] for k in ("label", "value", "color")] for row in expected["rows"]]
        if sorted(actual) != sorted(wanted):
            raise ValueError("共享源五行与独立原文不一致")
        changed_inputs = copy.deepcopy(inputs)
        changed = _one([r for r in changed_inputs[dataset] if r[label] == "正常" and r[amount] == 74], "变异源行")
        changed[amount] = 75
        counter_text = re.sub(r"(正常\s*[:：]?\s*)74(?=\s|$)", r"\g<1>75", text)
        counter_expected = _oracle_expected_rows(counter_text)
        if not counter_expected or counter_expected["total"] != 96:
            raise ValueError("无法从原文独立推导对照期望")
        values, issues, _ = evaluate_display_data_plan(lineage["plan"], changed_inputs)
        if issues:
            raise ValueError("变异源的真实计划求值失败")
        counter_results = copy.deepcopy(supply["results"])
        for sid, result in counter_results.items():
            if result.get("source") == "displayPlan":
                value = values[sid]
                result["rows" if isinstance(value, list) else "value"] = value
        filled = apply_supply_to_component(comp, counter_results)
        cf_payload = copy.deepcopy(payload)
        sections = cf_payload["sections"]
        idx = _one([i for i, sec in enumerate(sections) if sec.get("id") == comp["id"]], "目标")
        sections[idx] = filled
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(f"BLOCKED[来源]: {exc}")
        return 2

    stages = (("baseline", payload, expected), ("74-to-75", cf_payload, counter_expected))
    probe_evidence = {}
    findings = {key: _tracked_payload_problems(template, comp, oracle, lineage)
                for key, template, oracle in stages}
    frontend_root = Path(__file__).resolve().parents[2] / "frontend"
    if not any(findings.values()):
        from functools import partial
        handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(frontend_root))
        class ProbeServer(http.server.ThreadingHTTPServer):
            request_queue_size = 64

        with ProbeServer(("127.0.0.1", 0), handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                for key, template, oracle in stages:
                    stage_dir = out_dir / key
                    chrome = _g7_chrome_probe(f"http://127.0.0.1:{server.server_port}/", template, comp,
                                              oracle, lineage, stage_dir, frontend_root)
                    probe_evidence[key] = chrome
                    findings[key].extend(_g7_probe_problems(stage_dir, chrome, template, comp, oracle, lineage))
            except (OSError, RuntimeError, ValueError, TimeoutExpired) as exc:
                findings[key].append(f"[Chrome] {exc}")
            finally:
                server.shutdown()
                worker.join(timeout=5)
    ok = not any(findings.values())
    (out_dir / "counterfactual-checks.json").write_text(json.dumps(
        {"ok": ok, "identity": identity, "problems": findings, "probeEvidence": probe_evidence, "dataset": dataset,
         "labelField": label, "valueField": amount, "baseline": baseline_rows,
         "counter": changed_inputs[dataset], "baselineTotal": 95, "counterTotal": 96},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print("COUNTERFACTUAL " + ("OK" if ok else "FAILED"))
    for stage, issues in findings.items():
        for issue in issues:
            print(f"{stage}: {issue}")
    return 0 if ok else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="组件222 真实生成复测")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("prepare")
    p1.add_argument("--work", required=True)
    p1.add_argument("--source", default=None)
    p1.add_argument("--trace", default=None)
    p1.add_argument("--fallback-source", default=None)
    p1.add_argument("--fallback-trace", default=None)
    p2 = sub.add_parser("run")
    p2.add_argument("--work", required=True)
    p2.add_argument("--one-request", action="store_true")
    p2.add_argument("--source", default=None)
    p2.add_argument("--trace", default=None)
    p3 = sub.add_parser("check")
    p3.add_argument("--work", required=True)
    p3.add_argument("--offline", action="store_true")
    p3.add_argument("--snapshot", default=None,
                    help="用一致性副本只读查询（其余证据仍取自 work 目录）")
    p3.add_argument("--expect-failure", action="store_true",
                    help="失败存证模式：核验失败证据完整性（不代表生成通过）")
    p4 = sub.add_parser("archive")
    p4.add_argument("--work", required=True)
    p4.add_argument("--out", required=True)
    p5 = sub.add_parser("counterfactual")
    p5.add_argument("--work", required=True)
    p5.add_argument("--snapshot", required=True)
    p5.add_argument("--out", required=True)
    p5.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "prepare":
        return cmd_prepare(args)
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "archive":
        return cmd_archive(args)
    if args.cmd == "counterfactual":
        return cmd_counterfactual(args)
    return cmd_check(args)


if __name__ == "__main__":
    sys.exit(main())
