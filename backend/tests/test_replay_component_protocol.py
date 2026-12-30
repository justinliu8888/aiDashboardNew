import hashlib
import io
import json
import socket
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from scripts import replay_component_generation as replay


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("network forbidden for replay protocol tests")

    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket.socket, "connect_ex", reject)


IDENTITY = dict(traceId="trace-fixture", requestId="req-fixture", sessionId="sess-fixture",
                clientMessageId="msg-fixture", reportId="report-fixture", targetId="target-fixture")
PROPOSAL = dict(proposalId="proposal-fixture", proposalRevision=1, targetId="target-fixture",
                baseVersion=8)
RESULT = dict(requestId="req-fixture", traceId="trace-fixture", status="COMPLETED",
              proposal=PROPOSAL, reply="PRIVATE_FIXTURE_TEXT")


def frame(event, seq, **data):
    identity = dict(IDENTITY)
    if event == "stage" and data.get("stage") == "report_resolved":
        identity.update(requestId=None, targetId=None)
    payload = json.dumps(dict(identity, seq=seq, data=data))
    return f"event: {event}\nid: trace-fixture:{seq}\ndata: {payload}\n\n".encode()


START = frame("stage", 2, stage="report_resolved", status="ok")
PERSISTED = frame("stage", 3, stage="result_persisted", status="ok", requestId="req-fixture",
                  proposalId="proposal-fixture", proposalRevision=1)
DELTA = frame("model_output_delta", 3, text="PRIVATE_FIXTURE_TEXT")
FINAL = frame("final", 4, result=RESULT)
END = frame("stage", 4, stage="completed", status="final")
VALID = START + PERSISTED + DELTA + FINAL + END


@pytest.mark.parametrize("raw,problem", [
    (VALID, None),
    (START + PERSISTED + FINAL + FINAL + END, "SSE_TERMINAL_COUNT"),
    (START + PERSISTED + END + FINAL, "SSE_END_ORDER"),
    (VALID.replace(b'"requestId": "req-fixture"', b'"requestId": "bad-req"', 1), "SSE_IDENTITY"),
    (START + b"event: stage\ndata: {bad}\n\n" + PERSISTED + FINAL + END, "SSE_BAD_FRAME"),
    (VALID[:-1], "SSE_TRUNCATED"),
    (START + PERSISTED + FINAL, "SSE_END_ORDER"),
    (VALID.replace(b"id: trace-fixture:3", b"id: trace-other:3", 1), "SSE_BAD_FRAME"),
])
def test_sse_wire_contract(raw, problem):
    evidence = replay.read_sse(io.BytesIO(b": keep-alive\r\n\r\n" + raw), 200,
                               "text/event-stream; charset=utf-8", IDENTITY["clientMessageId"],
                               IDENTITY["reportId"], IDENTITY["targetId"], 8)
    if problem:
        assert problem in evidence["problems"]
    else:
        assert evidence["problems"] == []
        assert evidence["events"][-2]["data"]["result"]["proposal"] == PROPOSAL
    assert "PRIVATE_FIXTURE_TEXT" not in json.dumps(evidence)


@pytest.fixture
def snapshot(tmp_path):
    with sqlite3.connect(tmp_path / "snapshot.db") as db:
        db.executescript("""
            CREATE TABLE trace_runs(trace_id, request_id, session_id, report_id, target_id,
                client_message_id, status, operation, finished_at, error_code);
            INSERT INTO trace_runs VALUES ('trace-fixture','req-fixture','sess-fixture',
                'report-fixture','target-fixture','msg-fixture','completed','component_chat_stream','time',NULL);
            CREATE TABLE trace_events(trace_id, seq, stage, status, error_code, meta_json);
            CREATE TABLE design_requests(request_id, session_id, report_id, target_id, base_version,
                original_msg_id, status, result_json, failure_reason, execution_token, lease_expires_at);
            CREATE TABLE proposal_revisions(request_id, proposal_id, revision, status);
            CREATE TABLE proposals(proposal_id, report_id, target_id, base_version, current_revision, status);
            CREATE TABLE reports(report_id, current_version);
            CREATE TABLE report_versions(report_id, version, definition_json);
            INSERT INTO reports VALUES ('report-fixture', 8);
            INSERT INTO report_versions VALUES ('report-fixture', 8, '{}');
            INSERT INTO trace_events VALUES ('trace-fixture',1,'request_received','ok',NULL,NULL),
                ('trace-fixture',2,'report_resolved','ok',NULL,NULL),
                ('trace-fixture',3,'result_persisted','ok',NULL,NULL),
                ('trace-fixture',4,'completed','final',NULL,NULL);
            INSERT INTO proposals VALUES ('proposal-fixture','report-fixture','target-fixture',8,1,'WAITING_CONFIRMATION');
            INSERT INTO proposal_revisions VALUES ('req-fixture','proposal-fixture',1,'WAITING_CONFIRMATION');
        """)
        db.execute("INSERT INTO design_requests VALUES ('req-fixture','sess-fixture','report-fixture',"
                   "'target-fixture',8,'msg-fixture','COMPLETED',?,NULL,'',NULL)", (json.dumps(RESULT),))
    return tmp_path / "snapshot.db"


def capture(raw):
    return replay.read_sse(io.BytesIO(raw), 200, "text/event-stream", "msg-fixture",
                           "report-fixture", "target-fixture", 8)


DIAGNOSTIC_REF = dict(traceId="trace-fixture", seq=3)
REQUIREMENT_STAGE = dict(stage="review_pending", status="ok")
DIAGNOSTIC_TAIL = (frame("stage", 5, stage="result_persisted", status="ok", requestId="req-fixture",
                         proposalId="proposal-fixture", proposalRevision=1)
                   + FINAL + frame("stage", 6, stage="completed", status="final"))


@pytest.fixture
def diagnostic_snapshot(snapshot):
    with sqlite3.connect(snapshot) as db:
        db.execute("UPDATE trace_events SET seq=seq+2 WHERE seq>=3")
        db.executemany("INSERT INTO trace_events VALUES ('trace-fixture', ?, ?, 'ok', NULL, ?)", [
            (3, 'requirement_diagnostic', json.dumps({'requirementDiagnostic': {'text': 'PRIVATE_FIXTURE_TEXT'}})),
            (4, 'review_pending', json.dumps({'diagnosticRef': DIAGNOSTIC_REF})),
        ])
    return snapshot


def test_private_requirement_diagnostic_gap(diagnostic_snapshot):
    evidence = capture(START + frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef=DIAGNOSTIC_REF)
                       + DIAGNOSTIC_TAIL)
    assert evidence["problems"] == []
    assert evidence["events"][1]["data"]["diagnosticRef"] == DIAGNOSTIC_REF
    with closing(sqlite3.connect(diagnostic_snapshot)) as db:
        problems, audit = replay.audit_sse_sqlite(db, evidence, "report-fixture", "target-fixture", 8)
    assert problems == []
    assert "PRIVATE_FIXTURE_TEXT" not in json.dumps([evidence, audit])


@pytest.mark.parametrize("stage_frames,tail,expected", [
    (frame("stage", 4, **REQUIREMENT_STAGE), DIAGNOSTIC_TAIL, "SSE_STAGE_SEQUENCE"),
    (frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef={**DIAGNOSTIC_REF, "traceId": "other"}),
     DIAGNOSTIC_TAIL, "SSE_STAGE_SEQUENCE"),
    (frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef={**DIAGNOSTIC_REF, "seq": 4}),
     DIAGNOSTIC_TAIL, "SSE_STAGE_SEQUENCE"),
    (frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef={**DIAGNOSTIC_REF, "seq": True}),
     DIAGNOSTIC_TAIL, "SSE_BAD_FRAME"),
    (frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef={**DIAGNOSTIC_REF, "detail": "PRIVATE_FIXTURE_TEXT"}),
     DIAGNOSTIC_TAIL, "SSE_BAD_FRAME"),
    (frame("stage", 3, **REQUIREMENT_STAGE, diagnosticRef=DIAGNOSTIC_REF),
     DIAGNOSTIC_TAIL, "SSE_STAGE_SEQUENCE"),
    (frame("stage", 3, stage="requirement_diagnostic", status="ok", requirementDiagnostic="PRIVATE_FIXTURE_TEXT")
     + frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef=DIAGNOSTIC_REF),
     DIAGNOSTIC_TAIL, "SSE_BAD_FRAME"),
    (b"", DIAGNOSTIC_TAIL, "SSE_STAGE_SEQUENCE"),
    (frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef=DIAGNOSTIC_REF),
     DIAGNOSTIC_TAIL.replace(b'id: trace-fixture:6', b'id: trace-fixture:7').replace(b'"seq": 6', b'"seq": 7'),
     "SSE_STAGE_SEQUENCE"),
    (frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef=DIAGNOSTIC_REF),
     DIAGNOSTIC_TAIL.replace(b'id: trace-fixture:4', b'id: trace-fixture:5').replace(b'"seq": 4', b'"seq": 5'),
     "SSE_EVENT_SEQUENCE"),
], ids=["unclaimed-gap", "foreign-trace", "wrong-slot", "boolean-seq", "oversharing-ref", "no-gap",
        "private-frame-on-wire", "missing-public-stage", "extra-gap", "non-stage-counter"])
def test_invalid_diagnostic_wire_gap(stage_frames, tail, expected):
    evidence = capture(START + stage_frames + tail)
    assert expected in evidence["problems"]
    assert "PRIVATE_FIXTURE_TEXT" not in json.dumps(evidence)


@pytest.mark.parametrize("sql,expected", [
    ("DELETE FROM trace_events WHERE seq=3", "TRACE_DIAGNOSTIC_REF_MISMATCH"),
    ("UPDATE trace_events SET trace_id='other' WHERE seq=3", "TRACE_DIAGNOSTIC_REF_MISMATCH"),
    ("UPDATE trace_events SET stage='model_turn' WHERE seq=3", "TRACE_STAGE_MISMATCH"),
    ("UPDATE trace_events SET meta_json='{}' WHERE seq=3", "TRACE_STAGE_METADATA_INVALID"),
    ("UPDATE trace_events SET meta_json=NULL WHERE seq=4", "TRACE_DIAGNOSTIC_REF_MISMATCH"),
    ("UPDATE trace_events SET meta_json=replace(meta_json,'trace-fixture','other') WHERE seq=4",
     "TRACE_DIAGNOSTIC_REF_MISMATCH"),
    ("INSERT INTO trace_events SELECT trace_id,7,stage,status,error_code,meta_json FROM trace_events WHERE seq=3",
     "TRACE_DIAGNOSTIC_REF_MISMATCH"),
    ("INSERT INTO trace_events SELECT * FROM trace_events WHERE seq=3", "TRACE_STAGE_MISMATCH"),
])
def test_diagnostic_ref_requires_matching_sqlite_rows(diagnostic_snapshot, sql, expected):
    evidence = capture(START + frame("stage", 4, **REQUIREMENT_STAGE, diagnosticRef=DIAGNOSTIC_REF)
                       + DIAGNOSTIC_TAIL)
    assert evidence["problems"] == []
    with closing(sqlite3.connect(diagnostic_snapshot)) as db:
        db.execute(sql)
        problems, _ = replay.audit_sse_sqlite(db, evidence, "report-fixture", "target-fixture", 8)
    assert expected in problems


@pytest.mark.parametrize("sql,expected", [
    ("SELECT 1", None),
    ("UPDATE trace_runs SET status='failed'", "TRACE_TERMINAL"),
    ("DELETE FROM trace_runs", "TRACE_COUNT"),
    ("DELETE FROM trace_events WHERE seq=3", "TRACE_STAGE_MISMATCH"),
    ("UPDATE trace_runs SET operation='component_design'", "TRACE_IDENTITY"),
    ("UPDATE trace_events SET meta_json='{" '"errorCode":"FAKE"' "}' WHERE seq=4",
     "TRACE_STAGE_METADATA_INVALID"),
    ("UPDATE trace_runs SET session_id='wrong'", "TRACE_IDENTITY"),
    ("UPDATE design_requests SET status='PROCESSING'", "REQUEST_TERMINAL"),
    ("UPDATE design_requests SET execution_token='held'", "REQUEST_EXECUTION_ACTIVE"),
    ("UPDATE design_requests SET result_json='{}'", "REQUEST_RESULT_MISMATCH"),
    ("UPDATE proposal_revisions SET status='APPLIED'", "REQUEST_REVISION_MISMATCH"),
    ("INSERT INTO proposal_revisions SELECT request_id,proposal_id,2,status FROM proposal_revisions",
     "REQUEST_REVISION_MISMATCH"),
])
def test_snapshot_reconciliation(snapshot, sql, expected):
    with sqlite3.connect(snapshot) as db:
        db.execute(sql)
        problems, audit = replay.audit_sse_sqlite(db, capture(VALID), "report-fixture", "target-fixture", 8)
    assert problems == ([expected, "REQUEST_IDENTITY"] if "SET session_id" in sql else
                        [expected] if expected else [])
    assert audit["requestRevisionCount"] in (1, 2)


def test_disconnect_preserves_committed_state_in_diagnostics(snapshot):
    class BrokenStream:
        def __iter__(self):
            yield from io.BytesIO(START + PERSISTED + DELTA + FINAL)
            raise TimeoutError("PRIVATE_FIXTURE_TEXT")

    evidence = replay.read_sse(BrokenStream(), 200, "text/event-stream", "msg-fixture",
                               "report-fixture", "target-fixture", 8)
    with sqlite3.connect(snapshot) as db:
        problems, audit = replay.audit_sse_sqlite(db, evidence, "report-fixture", "target-fixture", 8)
    assert "SSE_TRANSPORT" in evidence["problems"]
    assert "SSE_CAPTURE_FAILED" in problems and audit["requestStatus"] == "COMPLETED"
    assert "PRIVATE_FIXTURE_TEXT" not in json.dumps(evidence)


@pytest.fixture
def failed_snapshot(snapshot):
    failure = {"code": "RENDER_TIMEOUT", "reason": "PRIVATE_FIXTURE_TEXT"}
    response = {"requestId": "req-fixture", "traceId": "trace-fixture", "status": "FAILED", "failure": failure}
    with sqlite3.connect(snapshot) as db:
        db.executescript("""
            UPDATE trace_runs SET status='failed', error_code='RENDER_TIMEOUT';
            DELETE FROM trace_events WHERE seq>=3;
            INSERT INTO trace_events VALUES
                ('trace-fixture',3,'render_failed','failed',NULL,'{"errorCode":"RENDER_TIMEOUT"}'),
                ('trace-fixture',4,'round_failed','failed',NULL,'{"errorCode":"RENDER_TIMEOUT"}'),
                ('trace-fixture',5,'failed','final','RENDER_TIMEOUT',NULL);
            UPDATE design_requests SET status='FAILED', failure_reason='PRIVATE_FIXTURE_TEXT', result_json=NULL;
            DELETE FROM proposal_revisions;
            CREATE TABLE messages(session_id, client_msg_id, request_id, target_id, role, payload);
            CREATE TABLE memory_snapshots(session_id, request_id, snapshot_json);
        """)
        db.executemany("INSERT INTO messages VALUES ('sess-fixture',?,'req-fixture','target-fixture',?,?)", [
            ("msg-fixture", "user", json.dumps({"requestId": "req-fixture", "response": response})),
            (None, "agent", json.dumps({"requestId": "req-fixture", "response": {"failure": failure}})),
        ])
        db.execute("INSERT INTO memory_snapshots VALUES ('sess-fixture','req-fixture',?)", (json.dumps({
            "formatVersion": 1, "requestId": "req-fixture", "status": "FAILED", "failure": failure}),))
    prefix = (START + frame("stage", 3, stage="render_failed", status="failed", errorCode="RENDER_TIMEOUT")
              + frame("stage", 4, stage="round_failed", status="failed", errorCode="RENDER_TIMEOUT"))
    end = frame("stage", 5, stage="failed", status="final", errorCode="RENDER_TIMEOUT")
    evidence = capture(prefix + frame("error", 4, code="RENDER_TIMEOUT", requestId="req-fixture",
                                      message="PRIVATE_FIXTURE_TEXT") + end)
    evidence["failureReadback"] = dict(requestId="req-fixture", status="FAILED", targetId="target-fixture",
                                       baseVersion=8, originalMsgId="msg-fixture", traceId="trace-fixture")
    assert evidence["problems"] == []
    return snapshot, evidence


@pytest.mark.parametrize("inconsistent", [False, True])
def test_cli_verifies_failure_without_passing_business(failed_snapshot, inconsistent):
    snapshot, evidence = failed_snapshot
    work = snapshot.parent
    with sqlite3.connect(snapshot) as db:
        if inconsistent:
            db.execute("UPDATE design_requests SET status='PROCESSING'")
    for name, value in {
        "prepare.json": dict(reportId="report-fixture", targetId="target-fixture", baseVersion=8),
        "sse-timeline.json": evidence,
        "run-result.json": dict(status="FAILED", proposal={}, httpStatus=200, events=len(evidence["events"]),
                                failure={"code": "RENDER_TIMEOUT"}),
    }.items():
        (work / name).write_text(json.dumps(value))
    command = ["check", "--work", str(work), "--snapshot", str(snapshot)]
    before = snapshot.read_bytes()
    assert replay.main(command) == 1
    assert replay.main([*command, "--expect-failure"]) == int(inconsistent)
    assert snapshot.read_bytes() == before
    output = (work / "check.json").read_text()
    assert "PRIVATE_FIXTURE_TEXT" not in output
    check = json.loads(output)
    assert check["ok"] is False and check["failureEvidenceVerified"] is not inconsistent
    if inconsistent:
        assert "REQUEST_TERMINAL" in check["problems"]


@pytest.mark.parametrize("sql,expected", [
    ("UPDATE messages SET request_id='wrong' WHERE role='user'", "BY_MESSAGE_IDENTITY"),
    ("UPDATE messages SET payload=replace(payload,'RENDER_TIMEOUT','INTERNAL_ERROR') WHERE role='user'",
     "USER_MESSAGE_FAILURE_CODE_MISMATCH"),
    ("UPDATE messages SET payload=replace(payload,'RENDER_TIMEOUT','INTERNAL_ERROR') WHERE role='agent'",
     "AGENT_MESSAGE_FAILURE_CODE_MISMATCH"),
    ("INSERT INTO messages SELECT * FROM messages WHERE role='agent'", "AGENT_MESSAGE_FAILURE_COUNT"),
    ("UPDATE memory_snapshots SET snapshot_json=replace(snapshot_json,'RENDER_TIMEOUT','INTERNAL_ERROR')",
     "REQUEST_SNAPSHOT_FAILURE_CODE_MISMATCH"),
    ("INSERT INTO memory_snapshots SELECT * FROM memory_snapshots", "REQUEST_SNAPSHOT_COUNT"),
    ("ALTER TABLE memory_snapshots DROP COLUMN snapshot_json", "REQUEST_SNAPSHOT_SCHEMA_UNAVAILABLE"),
    ("DROP TABLE messages", "BY_MESSAGE_SCHEMA_UNAVAILABLE"),
    ("UPDATE design_requests SET result_json='{}'", "REQUEST_RESULT_FAILURE_CODE_UNAVAILABLE"),
])
def test_failure_sources_reconciled_independently(failed_snapshot, sql, expected):
    snapshot, evidence = failed_snapshot
    with closing(sqlite3.connect(snapshot)) as db:
        db.execute(sql)
        problems, audit = replay.audit_sse_sqlite(db, evidence, "report-fixture", "target-fixture", 8)
    assert expected in problems
    assert "PRIVATE_FIXTURE_TEXT" not in json.dumps(audit)


@pytest.mark.parametrize("readback,expected", [
    (None, "BY_MESSAGE_READBACK_UNAVAILABLE"),
    ({"status": "FAILED", "result": {"failure": {"code": "INTERNAL_ERROR"}}}, "BY_MESSAGE_READBACK_MISMATCH"),
])
def test_failed_http_readback_cannot_be_ignored(failed_snapshot, readback, expected):
    snapshot, evidence = failed_snapshot
    evidence["failureReadback"] = readback
    with closing(sqlite3.connect(snapshot)) as db:
        problems, _ = replay.audit_sse_sqlite(db, evidence, "report-fixture", "target-fixture", 8)
    assert problems == [expected]


def test_archived_timeout_is_byte_intact_but_business_failure_conflicts(tmp_path):
    archive = (Path(__file__).resolve().parents[2] / "验收证据" / "组件222总审诊断-QS4vRySa" / "real-run")
    snapshot = archive / "isolated-consistent.db"
    metadata = json.loads((archive / "isolated-consistent.db.archive-meta.json").read_bytes())
    content = snapshot.read_bytes()
    assert len(content) == metadata["bytes"]
    assert hashlib.sha256(content).hexdigest() == metadata["sha256"]
    for name in ("prepare.json", "sse-timeline.json", "run-result.json"):
        (tmp_path / name).write_bytes((archive / name).read_bytes())
    # Keep CLI output and any SQLite sidecars away from the archived evidence.
    copy = tmp_path / snapshot.name
    copy.write_bytes(content)
    assert replay.main(["check", "--work", str(tmp_path), "--snapshot", str(copy), "--expect-failure"]) == 1
    check = json.loads((tmp_path / "check.json").read_bytes())
    assert check["ok"] is check["failureEvidenceVerified"] is False
    assert {"ROUND_FAILURE_DUPLICATE", "ROUND_FAILURE_CODE_MISMATCH", "USER_MESSAGE_FAILURE_CODE_MISMATCH",
            "AGENT_MESSAGE_FAILURE_CODE_MISMATCH", "REQUEST_SNAPSHOT_FAILURE_CODE_MISMATCH"} <= set(check["problems"])
    audit = check["audit"]
    assert audit["sseRoundFailedCount"] == audit["traceRoundFailedCount"] == 2
    assert audit["failureCodes"] == {"sse": "EXECUTION_SUPERSEDED", "trace": "EXECUTION_SUPERSEDED",
                                    "user_message": "INTERNAL_ERROR", "agent_message": "INTERNAL_ERROR",
                                    "request_snapshot": "INTERNAL_ERROR"}
    assert audit["byMessageHttpCaptured"] is False
    assert snapshot.read_bytes() == copy.read_bytes() == content


def test_production_route_and_sqlite_agree(tmp_path, monkeypatch):
    from tests.api_helpers import browser_template, build_api

    api = build_api(tmp_path, monkeypatch, REPORT_IDENTITY_MODE="demo")
    with closing(api.store), closing(api.client):
        info = api.client.get("/api/system/info").json()
        assert info["agentImpl"] == "fake"
        created = api.client.post("/api/reports", json={"name": "Protocol fixture", "template": browser_template()})
        assert created.status_code == 200
        report = created.json()["reportId"]
        response = api.client.post(f"/api/reports/{report}/component/chat/stream", json={
            "message": "显示昨日温度趋势，使用模拟数据", "clientMessageId": "protocol-route", "targetId": "comp-a",
        })
        evidence = replay.read_sse(io.BytesIO(response.content), response.status_code, response.headers.get("content-type"),
                                   "protocol-route", report, "comp-a", 1)
        assert evidence["problems"] == []
        with closing(sqlite3.connect((tmp_path / "report.db").as_uri() + "?mode=ro", uri=True)) as db:
            problems, audit = replay.audit_sse_sqlite(db, evidence, report, "comp-a", 1)
        assert problems == []
        assert (audit["sseStatus"], audit["traceStatus"], audit["requestStatus"]) == (
            "COMPLETED", "completed", "COMPLETED")
        assert audit["executionReleased"] is True and audit["requestRevisionCount"] == 1
