"""R5：端到端流式（真实 loopback TCP、去重、失败保留、断开收尾、续租与截止）。"""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.config import Settings
from app.fake_model import FakeModelClient
from app.storage.sqlite_store import Store
from app.services.report_agent import build_agent
from app.services import clock
from tests.api_helpers import browser_template, build_api

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class StreamServer(SimpleNamespace):
    base_url: str
    proc: subprocess.Popen
    tmp: str

    def api(self, method, path, json_body=None, timeout=15.0):
        response = httpx.request(method, self.base_url + path, json=json_body, timeout=timeout)
        return response

    def stream_lines(self, method, path, json_body):
        """逐行读取 SSE 的真实 TCP 流（context manager 由调用方管理断开）。"""
        return httpx.stream(method, self.base_url + path, json=json_body, timeout=30.0)


@pytest.fixture(scope="module")
def server(request):
    tmp = os.path.join("/tmp", f"stream-test-{int(time.time()*1000)}")
    os.makedirs(tmp, exist_ok=True)
    port = _free_port()
    env = os.environ.copy()
    env.update({
        "REPORT_SESSION_DB_PATH": os.path.join(tmp, "report.db"),
        "REPORT_LOG_DIR": os.path.join(tmp, "logs"),
        "REPORT_ENV_FILE": os.path.join(tmp, "no.env"),
        "REPORT_TEST_SUPPORT": "1",
        "AGENT_IMPL": "fake",
        "REPORT_LEASE_SECONDS": "120",
    })
    if getattr(request, 'param', None) == 'renderer_faults':
        worker = Path(tmp) / 'worker'
        script = Path(tmp) / 'worker.py'
        script.write_text('''import json, sys, time
from pathlib import Path
job = json.load(sys.stdin)
mode = Path(__file__).with_name('mode').read_text()
if mode != 'ok':
    print('render-stage:navigate', file=sys.stderr, flush=True)
    print('secret-render-url', file=sys.stderr, flush=True)
    if mode == 'timeout': time.sleep(20)
    print('render-error:TypeError', file=sys.stderr, flush=True)
    sys.exit(1)
print(json.dumps({'jobId': job['jobId'], 'status': 'ok', 'renderInputHash': job['expectedInputHash']}))
''')
        # A shebang cannot reliably reference a virtualenv path containing spaces.
        worker.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))}\n')
        worker.chmod(0o700)
        env.update(REPORT_NODE_BINARY=str(worker), REPORT_RENDER_TIMEOUT_SECONDS='1',
                   REPORT_RENDER_BASE_URL='http://127.0.0.1', REPORT_RENDER_ARTIFACT_DIR=tmp)
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=_BACKEND_DIR, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    ready = False
    while time.monotonic() < deadline:
        try:
            info = httpx.get(base_url + "/api/system/info", timeout=2.0)
            if info.status_code == 200 and info.json().get("agentImpl") == "fake" \
                    and info.json().get("testSupport") is True:
                ready = True
                break
        except Exception:  # noqa: BLE001 — 服务未就绪
            time.sleep(0.3)
    if not ready:
        proc.terminate()
        raise RuntimeError("流式测试服务未在时限内就绪")
    yield StreamServer(base_url=base_url, proc=proc, tmp=tmp)
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(autouse=True)
def _clear_server_fixtures(server):
    """每个用例结束后清空受控夹具，避免分片计划污染后续用例。"""
    yield
    try:
        server.api("POST", "/api/system/test-support/clear-chunked-generation")
    except Exception:  # noqa: BLE001 — 服务已退出时忽略
        pass


def _make_report(srv: StreamServer, name="流式验收") -> str:
    response = srv.api("POST", "/api/reports", {"name": name, "template": browser_template()})
    return response.json()["reportId"]


def _read_sse(srv: StreamServer, report_id: str, payload: dict, *, stop_after=None):
    """打开流式请求并逐事件返回；stop_after(event) 返回 True 时主动断开。"""
    events: list[dict] = []
    context = srv.stream_lines("POST", f"/api/reports/{report_id}/component/chat/stream", payload)
    with context as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        buffer = ""
        for chunk in response.iter_text():
            buffer += chunk
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                event = _parse_block(block)
                if event is not None:
                    events.append(event)
                    if stop_after is not None and stop_after(event):
                        return events, True  # 主动断开（离开 with → 连接关闭）
    return events, False


def _parse_block(block: str) -> dict | None:
    fields: dict = {}
    for line in block.replace("\r\n", "\n").split("\n"):
        if line.startswith(":"):
            return None  # 保活注释
        if ":" in line:
            key, _, value = line.partition(":")
            value = value.lstrip(" ")
            if key == "event":
                fields["event"] = value
            elif key == "data":
                fields.setdefault("data_lines", []).append(value)
    if "event" not in fields:
        return None
    raw = "\n".join(fields.get("data_lines", []))
    fields["json"] = json.loads(raw) if raw else None
    return fields


def test_real_http_delta_arrives_before_final(server):
    """G3：受控模型发首段后暂停，此时客户端已收到首段且未收到 final。"""
    report_id = _make_report(server)
    server.api("POST", "/api/system/test-support/arm-chunked-generation", {
        "chunks": ["已生成", "温度趋势", "候选"], "delayMs": 20, "holdMs": 900,
    })
    seen = {"deltas": 0, "final_before_release": None}

    def stop_after(event):
        if event["event"] == "model_output_delta":
            seen["deltas"] += 1
            # 首段已到达而 hold 未释放：此刻不该有 final。
            seen["final_before_release"] = any(e["event"] == "final" for e in events_so_far[0])
            return seen["deltas"] >= 1
        return False

    # 事件收集容器（闭包读）
    events_so_far = [[]]

    def wrapped_stop(event):
        events_so_far[0].append(event)
        return stop_after(event)

    events, disconnected = _read_sse(
        server, report_id,
        {"message": "显示昨日温度趋势，使用模拟数据", "clientMessageId": "m-g3",
         "targetId": "comp-a"},
        stop_after=wrapped_stop,
    )
    assert disconnected is True
    assert seen["deltas"] >= 1
    assert seen["final_before_release"] is False, "首段到达时业务尚未结束（不应有 final）"

    # hold 释放后，重新核对：结果已保存并可通过读回端点取得。
    time.sleep(1.2)
    status = server.api(
        "GET", f"/api/reports/{report_id}/component/requests/by-message/m-g3?user=tester")
    assert status.status_code == 200
    assert status.json()["status"] in {"COMPLETED", "INTERRUPTED", "PROCESSING"}


def test_json_and_stream_share_results(server):
    """两个入口调用同一业务函数：业务语义一致。"""
    report_id = _make_report(server)
    stream_events, _ = _read_sse(server, report_id, {
        "message": "显示昨日温度趋势，使用模拟数据", "clientMessageId": "m-share-1",
        "targetId": "comp-a"})
    final = [e for e in stream_events if e["event"] == "final"]
    assert len(final) == 1
    stream_result = final[0]["json"]["data"]["result"]
    assert stream_result["status"] == "COMPLETED" and stream_result["proposal"]

    json_response = server.api("POST", f"/api/reports/{report_id}/component/chat", {
        "message": "改成柱状图，其他不变", "clientMessageId": "m-share-2", "targetId": "comp-a"})
    assert json_response.status_code == 200
    json_result = json_response.json()
    # 同一草案身份延续：流式创建的提案被 JSON 入口的续修复用（r2）。
    assert json_result["proposal"]["proposalId"] == stream_result["proposal"]["proposalId"]
    assert json_result["proposal"]["proposalRevision"] == stream_result["proposal"]["proposalRevision"] + 1


def test_duplicate_message_runs_model_once(server):
    """同 clientMessageId：串行重复返回原结果；并发重复最多执行一次模型。"""
    report_id = _make_report(server)
    payload = {"message": "把第一段文字改成蓝色", "clientMessageId": "m-dup",
               "targetId": "comp-b"}
    first_events, _ = _read_sse(server, report_id, payload)
    first_final = [e for e in first_events if e["event"] == "final"][0]["json"]["data"]["result"]
    trace_id = first_final["traceId"]

    second = server.api("POST", f"/api/reports/{report_id}/component/chat", payload)
    assert second.status_code == 200
    second_result = second.json()
    assert second_result.get("deduped") is True
    assert second_result["requestId"] == first_final["requestId"]

    # 并发重复：同 id 同内容 → 一个执行 + 一个复用；不同内容 → MESSAGE_ID_CONFLICT。
    import concurrent.futures

    def fire(message):
        return server.api("POST", f"/api/reports/{report_id}/component/chat",
                          {"message": message, "clientMessageId": "m-dup2",
                           "targetId": "comp-b"})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        future_a = executor.submit(fire, "把第一段文字改成蓝色")
        future_b = executor.submit(fire, "把第一段文字改成蓝色")
        results = [future_a.result(), future_b.result()]
        conflict = executor.submit(fire, "把文字改成红色，另一句").result()
    bodies = [r.json() for r in results]
    assert bodies[0]["requestId"] == bodies[1]["requestId"], "并发重复归属同一请求"
    with_proposal = sum(1 for b in bodies if b.get("proposal") or b.get("deduped"))
    assert with_proposal >= 1, "并发重复必须有恰好一份可复用结果"
    first_body, second_body = bodies
    replayed = first_body if first_body.get("deduped") or first_body.get("inFlight") else second_body
    executed = second_body if replayed is first_body else first_body
    assert executed.get("proposal") is not None or executed.get("status") in {"PROCESSING", "COMPLETED"}
    assert replayed.get("requestId") == executed.get("requestId")
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "MESSAGE_ID_CONFLICT"

    # 模型只跑一次：trace 中 model_started 只有一条。
    trace = server.api("GET", f"/api/traces/{trace_id}?user=tester").json()
    model_starts = [e for e in trace["events"] if e["stage"] == "model_started"]
    assert len(model_starts) == 1


@pytest.mark.parametrize('server', ['renderer_faults'], indirect=True)
def test_renderer_failure_stream_and_trace(server):
    report = _make_report(server)
    mode = Path(server.tmp) / 'mode'

    def send(msg_id):
        events, _ = _read_sse(server, report, {'message': '显示昨日温度趋势，使用模拟数据',
                              'targetId': 'comp-a', 'clientMessageId': msg_id})
        finals = [e['json']['data']['result'] for e in events if e['event'] == 'final']
        assert len(finals) == 1, [e['event'] for e in events]
        return events, finals[0]

    mode.write_text('ok')
    _, initial = send('initial')
    assert initial['status'] == 'COMPLETED' and initial['proposal']
    url = f'/api/reports/{report}'
    for fault, code, error, reason in [('timeout', 'RENDER_TIMEOUT', 'TimeoutError', 'deadline_exceeded'),
                                        ('error', 'RENDER_INFRA', 'TypeError', 'worker_failed')]:
        before = server.api('GET', url).json()
        mode.write_text(fault)
        events, result = send(fault)
        assert result['status'] == 'FAILED' and result['retryable'] and result['failure']['code'] == code
        detail = server.api('GET', '/api/traces/' + result['traceId']).json()
        assert detail['run']['status'] == 'failed' and detail['run']['error_code'] == code
        stage, = [e['json']['data'] for e in events if e['event'] == 'stage' and e['json']['data']['stage'] == 'render_failed']
        saved, = [e for e in detail['events'] if e['stage'] == 'render_failed']
        assert stage['durationMs'] == saved['duration_ms'] and stage['durationMs'] > 0
        for key, value in [('renderStage', 'navigate'), ('exceptionType', error), ('reason', reason)]:
            assert stage[key] == saved['meta'][key] == value
        assert 'secret-render-url' not in repr((events, detail))
        after = server.api('GET', url).json()
        assert (after['version'], after['pendingProposal']) == (before['version'], before['pendingProposal'])
        record = server.api('GET', url + '/component/requests/by-message/' + fault).json()
        assert record['status'] == 'FAILED' and record['requestId'] == result['requestId']
        mode.write_text('ok')
        _, retry = send('retry-' + fault)
        assert retry['status'] == 'COMPLETED' and retry['proposal']['proposalRevision'] == before['pendingProposal']['proposalRevision'] + 1


def test_stream_failure_preserves_candidate(server):
    """生成失败：final 携带 FAILED 结果；旧候选与版本保持；资格已释放。"""
    report_id = _make_report(server)
    ok_events, _ = _read_sse(server, report_id, {
        "message": "显示昨日温度趋势，使用模拟数据", "clientMessageId": "m-fail-ok",
        "targetId": "comp-a"})
    ok_final = [e for e in ok_events if e["event"] == "final"][0]["json"]["data"]["result"]
    assert ok_final["proposal"] is not None
    version_before = server.api("GET", f"/api/reports/{report_id}?user=tester").json()["version"]

    server.api("POST", "/api/system/test-support/fail-next-generation",
               {"times": 1, "reason": "受控注入的生成失败"})
    fail_events, _ = _read_sse(server, report_id, {
        "message": "改成柱状图", "clientMessageId": "m-fail-bad", "targetId": "comp-a"})
    final = [e for e in fail_events if e["event"] == "final"]
    assert len(final) == 1, "失败也以 final 收尾（结果已持久化）"
    result = final[0]["json"]["data"]["result"]
    assert result["status"] == "FAILED"
    assert result["retryable"] is True

    after = server.api("GET", f"/api/reports/{report_id}?user=tester").json()
    assert after["version"] == version_before, "失败不产生版本"
    assert after["pendingProposal"]["proposalId"] == ok_final["proposal"]["proposalId"], \
        "旧候选保留"
    status = server.api(
        "GET", f"/api/reports/{report_id}/component/requests/by-message/m-fail-bad?user=tester")
    record = status.json()
    assert record["status"] == "FAILED"
    assert record["traceId"]


def test_disconnect_has_terminal_state(server):
    """断开不取消（复审第八轮关卡 B/概要 §13.2）：任务后台继续并收敛到终态。

    旧实现断连即 cancel（断开瞬间 INTERRUPTED）；新语义断连只断传输，
    业务任务继续在后台执行、按请求 ID 读回恢复。断言两点：
    1) 断开瞬间请求仍为执行中（未被取消）；
    2) 请求最终收敛到任一终态（无悬挂执行）。
    夹具 chunks 拼接即模型输出（"abc" 非合法候选），12 轮预算耗尽后的
    FAILED 是该夹具下的合法终态——断言的是「收敛」而非「业务成功」。
    holdMs=300 保证断开发生在生成中途，且预算能较快跑完。
    """
    report_id = _make_report(server)
    server.api("POST", "/api/system/test-support/arm-chunked-generation", {
        "chunks": ["a", "b", "c"], "delayMs": 10, "holdMs": 300,
    })
    events, disconnected = _read_sse(server, report_id, {
        "message": "显示昨日温度趋势，使用模拟数据", "clientMessageId": "m-disc",
        "targetId": "comp-a"}, stop_after=lambda e: e["event"] == "model_output_delta")
    assert disconnected and len(events) >= 1

    early = server.api(
        "GET", f"/api/reports/{report_id}/component/requests/by-message/m-disc?user=tester")
    if early.status_code == 200:
        assert early.json()["status"] in {"PROCESSING", "PENDING"}, \
            "断开不应立即取消后台任务（应在后台继续执行）"

    deadline = time.monotonic() + 40
    status = None
    while time.monotonic() < deadline:
        record = server.api(
            "GET", f"/api/reports/{report_id}/component/requests/by-message/m-disc?user=tester")
        if record.status_code == 200:
            status = record.json()
            if status["status"] not in {"PROCESSING", "PENDING"}:
                break
        time.sleep(0.3)
    assert status is not None and status["status"] in {
        "COMPLETED", "FAILED", "INTERRUPTED", "CANCELLED", "STOPPED"}, \
        "断开后必须收敛到终态（无悬挂执行）"
    version = server.api("GET", f"/api/reports/{report_id}?user=tester").json()["version"]
    assert version == 1, "无用户确认时不产生版本"


def test_commit_before_disconnect_is_preserved(server):
    """已提交结果在断开后仍可读回（含草案与 traceId）。"""
    report_id = _make_report(server)
    events, _ = _read_sse(server, report_id, {
        "message": "显示昨日温度趋势，使用模拟数据", "clientMessageId": "m-commit",
        "targetId": "comp-a"})
    final = [e for e in events if e["event"] == "final"]
    assert len(final) == 1
    # 读流到 final 后立刻断开（离开 with），再按消息身份读回。
    record = server.api(
        "GET", f"/api/reports/{report_id}/component/requests/by-message/m-commit?user=tester")
    assert record.status_code == 200
    body = record.json()
    assert body["status"] == "COMPLETED"
    assert body["result"]["proposal"]["proposalId"] is not None
    assert body["traceId"]


def test_status_read_does_not_generate(server):
    """状态查询不重跑：读回后模型调用次数不变。"""
    report_id = _make_report(server)
    events, _ = _read_sse(server, report_id, {
        "message": "把第一段文字改成蓝色", "clientMessageId": "m-readonly",
        "targetId": "comp-b"})
    final = [e for e in events if e["event"] == "final"][0]["json"]["data"]["result"]
    trace_id = final["traceId"]

    def model_starts():
        trace = server.api("GET", f"/api/traces/{trace_id}?user=tester").json()
        return len([e for e in trace["events"] if e["stage"] == "model_started"])

    before = model_starts()
    for _ in range(3):
        record = server.api(
            "GET", f"/api/reports/{report_id}/component/requests/by-message/m-readonly?user=tester")
        assert record.status_code == 200
        body = record.json()
        # 权威状态与首轮结果一致（保留原类别，不被读回改写）。
        assert body["status"] == final["status"]
        if body["status"] == "WAITING_CLARIFICATION":
            assert body["question"]["questionId"]
    assert model_starts() == before, "状态查询不得触发新的模型调用"


def test_message_id_conflict_via_stream(server):
    """同 clientMessageId 携带不同消息：流式入口同样拒绝复用。"""
    report_id = _make_report(server)
    _read_sse(server, report_id, {"message": "把第一段文字改成蓝色",
                                  "clientMessageId": "m-conflict", "targetId": "comp-b"})
    response = server.api("POST", f"/api/reports/{report_id}/component/chat", {
        "message": "完全不同的需求", "clientMessageId": "m-conflict", "targetId": "comp-b"})
    assert response.status_code == 409
    assert response.json()["code"] == "MESSAGE_ID_CONFLICT"


# --------------------------------------------------------------------------
# 续租与截止：进程内（可注入固定时钟与小租约），无需真实网络。
# --------------------------------------------------------------------------


def test_lease_renewal_and_deadline(tmp_path, monkeypatch):
    """无增量期间持续续租；全轮截止时间对长调用生效。"""
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.setenv("REPORT_TEST_SUPPORT", "1")
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no.env"))
    monkeypatch.setenv("REPORT_SESSION_DB_PATH", str(tmp_path / "lease.db"))
    monkeypatch.setenv("REPORT_LOG_DIR", str(tmp_path / "logs"))
    clock.set_fixed(None)
    settings = Settings()
    settings.lease_seconds = 2
    settings.round_deadline_seconds = 10  # 场景一：长调用不撞截止，只验证续租
    store = Store(settings.session_db_path)
    from tests.test_component_capability_gaps import AlwaysOkRenderer
    workspace, guard, agent = build_agent(store, settings=settings, renderer=AlwaysOkRenderer())
    fake = FakeModelClient()
    agent.swap_model_client(fake)
    template = browser_template()
    store.create_report("rpt-lease", "续租", "tester", template, clock.iso(clock.now()))

    # 场景一：长调用期间租约被续期。
    # 不显式给 chunks：替身按规则输出自动切分，最终文本仍是合法模型输出。
    fake.chunk_plan = {"delaySeconds": 0, "holdSeconds": 1.2}
    result = asyncio.run(agent.handle_message("rpt-lease", "tester", {
        "message": "显示昨日温度趋势，使用模拟数据", "clientMessageId": "m-lease",
        "targetId": "comp-a"}))
    assert result["status"] == "COMPLETED"
    record = store.get_request(result["requestId"])
    # 执行已正常释放（token 清空），说明续租循环在调用期间没有让租约过期。
    assert record["execution_token"] == ""
    proposal = result["proposal"]
    pid, revision = proposal["proposalId"], proposal["proposalRevision"]
    saved_draft = store.get_proposal(pid)
    saved_revision = store.get_revision(pid, revision)
    official = workspace.read_current("rpt-lease", "tester")

    # 场景二：超过全轮截止时间的调用被收敛为失败（等待上限=剩余时间）。
    settings.round_deadline_seconds = 1
    fake.chunk_plan = {"delaySeconds": 0, "holdSeconds": 30}
    started = time.monotonic()
    result2 = asyncio.run(agent.handle_message("rpt-lease", "tester", {
        "message": "改成柱状图，其他不变", "clientMessageId": "m-deadline",
        "targetId": "comp-a"}))
    elapsed = time.monotonic() - started
    assert result2["status"] == "FAILED"
    assert elapsed < 5, f"1 秒截止应提前收敛，实际 {elapsed:.1f}s"
    # 20261227 断言修正：整轮截止（round_deadline_seconds=1）在模型调用前
    # 被显式判 DEADLINE_TIMEOUT（600s 预算特性），不再折损为模型调用失败。
    assert result2["failure"]["code"] == "DEADLINE_TIMEOUT"
    assert result2.get("proposal") is None
    failed = store.get_request(result2["requestId"])
    assert failed["execution_token"] == ""
    assert workspace.read_current("rpt-lease", "tester") == official
    assert (store.get_proposal(pid), store.get_revision(pid, revision)) == (saved_draft, saved_revision)

    fake.chunk_plan = None
    fake.scripted_turns.append({"content": '{"kind":"reply","reply":"已重新处理。"}'})
    retried = asyncio.run(agent.handle_message("rpt-lease", "tester", {
        "message": "改成柱状图，其他不变", "clientMessageId": "m-deadline-retry",
        "targetId": "comp-a"}))
    assert retried["status"] == "COMPLETED" and retried["requestId"] != result2["requestId"]
    assert retried["reply"] == "已重新处理。"
    print(f"G3 deadline: elapsed={elapsed:.2f}s, official=v{official['version']}, "
          f"draft={pid} r{revision}, released=True, retry={retried['status']}")
