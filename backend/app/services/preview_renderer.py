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
import uuid
from pathlib import Path
from typing import Any

from app.services import clock

logger = logging.getLogger(__name__)

WORKER_PATH = Path(__file__).resolve().parents[3] / "frontend" / "验证" / "trial-render-worker.cjs"
RENDERER_VERSION = "trial-render-v1"


class RenderInfraError(RuntimeError):
    """渲染基础设施故障（缺 worker、Node 不可用、页面加载失败等）。"""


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
        async with self._semaphore:
            return await asyncio.wait_for(
                self._render_once(render_input, expected_input_hash, suppress_echarts),
                timeout=self.timeout_seconds,
            )

    async def _render_once(self, render_input: dict, expected_input_hash: str,
                           suppress_echarts: bool = False) -> dict:
        if not WORKER_PATH.exists():
            raise RenderInfraError(f"渲染 worker 不存在：{WORKER_PATH}")
        job_id = f"render-{uuid.uuid4().hex[:10]}"
        artifact_dir = self.artifact_dir / job_id
        artifact_dir.mkdir(parents=True, exist_ok=True)
        worker_input = {
            "jobId": job_id,
            "baseUrl": self.base_url,
            "pageUrl": f"{self.base_url}/trial-render.html",
            "artifactDir": str(artifact_dir),
            "expectedInputHash": expected_input_hash,
            "viewport": render_input.get("viewport") or {"width": 480, "height": 270},
            "targetId": render_input.get("targetId"),
            "payload": render_input.get("payload"),
            "supplyDigest": render_input.get("supplyDigest") or {},
            "rendererVersion": RENDERER_VERSION,
            "suppressEcharts": bool(suppress_echarts),
        }
        proc = await asyncio.create_subprocess_exec(
            self.node_binary, str(WORKER_PATH),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(json.dumps(worker_input, ensure_ascii=False).encode("utf-8")),
                timeout=self.timeout_seconds,
            )
        except (asyncio.TimeoutError, asyncio.CancelledError):
            # 超时/取消：清理本 job 子进程，不影响其他 job（A9）。
            proc.kill()
            try:
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
            raise
        if proc.returncode != 0:
            detail = (stderr or b"").decode("utf-8", "replace").strip()[:500]
            raise RenderInfraError(f"渲染 worker 退出码 {proc.returncode}：{detail}")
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
