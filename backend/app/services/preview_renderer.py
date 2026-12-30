"""真实渲染适配器（§3.4）：异步启动 Node worker，用本地 Chrome 渲染试做页。

- ``build_renderer(settings)``：``REPORT_RENDER_BASE_URL`` 已配置时返回
  :class:`PreviewRenderer`，否则返回 ``None``（试做渲染阶段记 SKIPPED）。
- 每次 ``render()`` 独立子进程 + 独立 browser context（worker 内负责），
  ``finally`` 清理；后端用有上限的 semaphore 控制并发；超时/取消杀掉
  本 job 的子进程，其他 job 不受影响（A9）。
- 模型输入只能提供组件设计与供数要求；页面地址、进程命令、产物路径
  全部由服务端生成（§3.4-3）。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import signal
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from app.services import clock

logger = logging.getLogger(__name__)

WORKER_PATH = Path(__file__).resolve().parents[3] / "frontend" / "验证" / "trial-render-worker.cjs"
RENDERER_VERSION = "trial-render-v1"
_STAGES = {"queue", "spawn", "input", "launch", "context", "navigate", "render", "settle", "collect",
           "screenshot", "cleanup"}
_WORKER_ERRORS = {"Error", "TypeError", "RangeError", "SyntaxError", "TimeoutError"}
_CLEANUP_GRACE_SECONDS = 0.5


def _worker_diagnostic(stream, fallback="spawn"):
    # 只认 worker 的固定标记。第三方库也可能向 stderr 写入 URL 或路径。
    stream.seek(max(0, stream.seek(0, 2) - 4096))
    raw_tail = stream.read(4096).decode("ascii", "replace")
    stage, failed_stage, error, timings = fallback, None, None, {}
    for line in raw_tail.splitlines():
        key, _, value = line.partition(":")
        if key == "render-stage" and value in _STAGES:
            stage = value
        elif key == "render-failure-stage" and value in _STAGES:
            failed_stage = value
        elif key == "render-error" and value in _WORKER_ERRORS:
            error = value
        elif key == "render-timing":
            name, _, ms = value.partition(":")
            if name in _STAGES and ms.isdecimal() and len(ms) <= 10:
                timings[name] = int(ms)
    return failed_stage or stage, error, timings


class RenderTimeoutError(asyncio.TimeoutError):
    code = "RENDER_TIMEOUT"


class RenderInfraError(RuntimeError):
    """渲染基础设施故障（缺 worker、Node 不可用、页面加载失败等）。"""
    code = "RENDER_INFRA"


def render_failure(exc, started, stage="worker", worker_error=None):
    """仅从受控标记构造可公开异常，不把第三方异常文本带出渲染边界。"""
    timeout = isinstance(exc, asyncio.TimeoutError)
    kind = RenderTimeoutError if timeout else RenderInfraError
    stage = stage if stage in _STAGES else "worker"
    label = "超时" if timeout else "失败"
    failure = kind(f"试做渲染{label}（阶段：{stage}），请稍后重试。")
    name = worker_error or ("TimeoutError" if timeout else type(exc).__name__)
    safe_types = _WORKER_ERRORS | {"RenderInfraError", "FileNotFoundError", "PermissionError", "OSError",
                                  "JSONDecodeError", "RuntimeError", "ValueError", "UnicodeDecodeError"}
    failure.diagnostic = {"renderStage": stage, "duration_ms": int((time.monotonic() - started) * 1000),
                          "exceptionType": name if name in safe_types else "Exception",
                          "reason": "deadline_exceeded" if timeout else "worker_failed"}
    return failure


class PreviewRenderer:
    """Node/Playwright 本地渲染适配器。"""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.base_url = settings.render_base_url
        self.node_binary = settings.node_binary
        self.artifact_dir = Path(settings.render_artifact_dir)
        self.timeout_seconds = float(settings.render_timeout_seconds)
        self._semaphore = asyncio.Semaphore(max(1, int(settings.render_max_concurrency)))

    async def render(self, render_input: dict, *, expected_input_hash: str = "",
                     suppress_echarts: bool = False) -> dict:
        """执行一次真实渲染，返回结构化结果（§3.5 render 契约）。

        ``render_input``：{payload, targetId, rendererVersion, viewport, supplyDigest}。
        基础设施故障抛 :class:`RenderInfraError`；候选问题在返回值里
        以 ``status="failed", stage="config"`` 表达（§3.5 分开报告）。
        ``suppress_echarts``：仅测试注入——拦截 echarts 脚本请求，
        验证「缺 ECharts → 公共初始化失败按基础设施错误报告」。
        """
        return await self._run(render_input, expected_input_hash, suppress_echarts, probe=False)

    async def preflight(self) -> dict:
        """用同一 worker 验证 Chrome、独立 context 和试做页，不提交候选。"""
        return await self._run({}, "", False, probe=True)

    async def _run(self, render_input, expected_input_hash, suppress_echarts, *, probe):
        loop = asyncio.get_running_loop()
        started = time.monotonic()
        deadline = loop.time() + self.timeout_seconds
        mode = "probe" if probe else "render"
        stage, worker_error, attempts = "queue", None, []
        reason, error = "ok", None
        queue_ms = None
        try:
            async with asyncio.timeout_at(deadline), self._semaphore:
                queue_ms = int((time.monotonic() - started) * 1000)
                # 两次尝试复用同一份序列化输入，仅替换 worker 身份、目录和时限。
                frozen = json.dumps({
                    "baseUrl": self.base_url,
                    "pageUrl": f"{self.base_url.rstrip('/')}/trial-render.html",
                    "expectedInputHash": expected_input_hash,
                    "viewport": render_input.get("viewport") or {"width": 480, "height": 270},
                    "targetId": render_input.get("targetId"),
                    "payload": render_input.get("payload"),
                    "supplyDigest": render_input.get("supplyDigest") or {},
                    "rendererVersion": RENDERER_VERSION,
                    "suppressEcharts": bool(suppress_echarts),
                    "probe": probe,
                }, ensure_ascii=False)
                for attempt in (1, 2):
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    with tempfile.TemporaryFile() as diagnostic:
                        timing = {}
                        retry = False
                        try:
                            result = await self._render_once(
                                json.loads(frozen), diagnostic, remaining, attempt, timing,
                            )
                        except asyncio.TimeoutError:
                            stage, worker_error, _ = _worker_diagnostic(diagnostic)
                            retry = (attempt == 1 and stage == "launch" and worker_error == "TimeoutError"
                                     and loop.time() < deadline)
                            if not retry:
                                raise
                        finally:
                            stage, worker_error, worker_timings = _worker_diagnostic(diagnostic)
                            attempts.append({"attempt": attempt, "stage": stage,
                                             "exceptionType": worker_error, "retry": retry,
                                             "timingsMs": {**worker_timings, **timing}})
                    if retry:
                        logger.info("preview_render launch_retry mode=%s remaining_ms=%d",
                                    mode, (deadline - loop.time()) * 1000)
                        continue
                    if result.get("status") == "FAILED":
                        reason = "config_failed" if result.get("stage") == "config" else "render_failed"
                    result["renderTiming"] = {"queueMs": queue_ms, "attempts": attempts}
                    return result
        except asyncio.CancelledError:
            reason, error = "cancelled", "CancelledError"
            raise
        except Exception as exc:
            failure = render_failure(exc, started, stage, worker_error)
            reason, error = failure.diagnostic["reason"], failure.diagnostic["exceptionType"]
            failure.diagnostic["renderTiming"] = {"queueMs": queue_ms, "attempts": attempts}
            raise failure from exc
        finally:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            logger.log(logging.INFO if reason in {"ok", "cancelled"} else logging.WARNING,
                       "preview_render stage=%s elapsed_ms=%d exception_type=%s reason=%s "
                       "mode=%s queue_ms=%d attempts=%s",
                       stage, elapsed_ms, worker_error or error or "none", reason,
                       mode, elapsed_ms if queue_ms is None else queue_ms, attempts)

    async def _render_once(self, worker_input, diagnostic, remaining, attempt, timing) -> dict:
        if not WORKER_PATH.exists():
            raise RenderInfraError(f"渲染 worker 不存在：{WORKER_PATH}")
        job_id = f"render-{uuid.uuid4().hex[:10]}"
        artifact_dir = self.artifact_dir / job_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        worker_input.update(jobId=job_id, artifactDir=str(artifact_dir))
        started = time.monotonic()
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            self.node_binary, str(WORKER_PATH),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=diagnostic, start_new_session=(os.name == "posix"),
        ))
        proc = None
        try:
            proc = await asyncio.shield(spawn)
            spent = time.monotonic() - started
            timing["spawn"] = int(spent * 1000)
            budget_ms = int((remaining - spent) * 1000)
            if budget_ms <= 0:
                raise asyncio.TimeoutError
            worker_input.update(budgetMs=budget_ms, launchBudgetMs=max(1, budget_ms // (2 if attempt == 1 else 1)))
            stdout, _ = await proc.communicate(json.dumps(worker_input, ensure_ascii=False).encode("utf-8"))
        except BaseException:
            # 即便取消恰好发生在 spawn，仍取得本次子进程的句柄后回收。
            try:
                if proc is None:
                    proc = await asyncio.shield(spawn)
                if proc.returncode is None:
                    timing["reap"] = await _reap_worker(proc)
            except OSError:
                if proc is not None:
                    logger.warning("preview_render worker_reap_failed")
            raise
        if proc.returncode == 3:
            raise asyncio.TimeoutError
        if proc.returncode != 0:
            raise RenderInfraError(f"渲染 worker 执行失败（退出码 {proc.returncode}）")
        try:
            result = json.loads(stdout.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RenderInfraError(f"渲染 worker 输出不是 JSON：{exc}") from exc
        if str(result.get("jobId") or "") != job_id:
            raise RenderInfraError("渲染 worker 返回了不匹配的 jobId")
        # 边界契约归一：worker 以小写 `failed`/`ok` 表达状态，服务内部统一大写
        # （ok/SKIPPED/FAILED）。此前小写 failed 落入 trial_service 的「未知状态」
        # 分支，RENDER_INFRA/RENDER_FAILED 分类从未按设计生效（两层验收实测发现）。
        status = str(result.get("status") or "")
        if status == "failed":
            result["status"] = "FAILED"
        elif status == "skipped":
            result["status"] = "SKIPPED"
        result.setdefault("artifactDir", str(artifact_dir))
        result.setdefault("finishedAt", clock.iso(clock.now()))
        return result


async def _reap_worker(proc):
    started = time.monotonic()
    # Node handles TERM so Playwright can close its detached Chrome group.
    # Hard fallback is scoped to this job's session; never search by browser name.
    try:
        proc.terminate()
    except ProcessLookupError:
        pass
    drain = asyncio.create_task(proc.communicate())
    try:
        await asyncio.wait({drain}, timeout=_CLEANUP_GRACE_SECONDS)
    finally:
        if not drain.done():
            try:
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except ProcessLookupError:
                pass
        await asyncio.shield(drain)
    return int((time.monotonic() - started) * 1000)


def local_render_origin(server: Any) -> str:
    """从 ASGI 实际监听地址生成本地回环 URL，不读取可伪造的 Host 请求头。"""
    if not isinstance(server, (tuple, list)) or len(server) != 2:
        return ""
    host, port = server
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return ""
    try:
        address = ipaddress.ip_address(host)
    except (ValueError, TypeError):
        return ""
    if address.is_unspecified:
        address = ipaddress.ip_address("127.0.0.1" if address.version == 4 else "::1")
    # 不通过来访域名/外部网卡推测服务地址；这类部署使用显式配置。
    if not address.is_loopback:
        return ""
    hostname = f"[{address}]" if address.version == 6 else str(address)
    return f"http://{hostname}:{port}"


def build_renderer(settings: Any):
    """按配置选择渲染器：未配置 REPORT_RENDER_BASE_URL 时返回 None。"""
    if not getattr(settings, "render_base_url", ""):
        return None
    return PreviewRenderer(settings)


def test_render_deadline(tmp_path, monkeypatch, caplog):
    """显式指定本文件运行：真实阻塞子进程，不依赖 Chrome 或网络。"""
    import os
    import sys
    from types import SimpleNamespace

    import pytest

    worker = tmp_path / "slow.py"
    worker.write_text("import os, sys, time\nfrom pathlib import Path\n"
                      "Path(__file__).with_suffix('.pid').write_text(str(os.getpid()))\n"
                      "print('render-stage:navigate', file=sys.stderr, flush=True)\n"
                      "print('sensitive-url', file=sys.stderr, flush=True)\ntime.sleep(30)\n")
    monkeypatch.setitem(globals(), "WORKER_PATH", worker)
    renderer = PreviewRenderer(SimpleNamespace(render_base_url="", node_binary=sys.executable,
                               render_artifact_dir=tmp_path, render_timeout_seconds=1, render_max_concurrency=1))
    with pytest.raises(asyncio.TimeoutError, match="试做渲染超时（阶段：navigate）") as caught:
        asyncio.run(renderer.render({}))
    assert caught.value.code == "RENDER_TIMEOUT"
    assert "stage=navigate elapsed_ms=" in caplog.text
    assert "exception_type=TimeoutError reason=deadline_exceeded" in caplog.text
    assert "sensitive-url" not in caplog.text
    assert not renderer._semaphore.locked()
    with pytest.raises(ProcessLookupError):
        os.kill(int(worker.with_suffix(".pid").read_text()), 0)
