# -*- coding: utf-8 -*-
"""隔离服务生命周期：每批次独立 uvicorn 子进程 + 临时SQLite + 独立端口/日志/渲染目录。

fake 轨：AGENT_IMPL=fake REPORT_TEST_SUPPORT=1 REPORT_IDENTITY_MODE=demo，
REPORT_ENV_FILE 指向不存在的 no.env，禁用外部模型Key。
real 轨：AGENT_IMPL=real REPORT_TEST_SUPPORT=0，REPORT_ENV_FILE 指向审计目录中
的独立 real.env（Key 从工作区已有安全配置复制，绝不写入报告/仓库）。
两轨均启用同源 REPORT_RENDER_BASE_URL 与独立 REPORT_RENDER_ARTIFACT_DIR。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]           # 新版后台/
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
PY = BACKEND_DIR / ".venv" / "bin" / "python"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_fake_env(audit_dir: Path) -> Path:
    p = audit_dir / "no.env"
    p.write_text("# 隔离fake轨：无任何模型Key\n", encoding="utf-8")
    return p


def resolve_real_key() -> str:
    """从工作区已有安全配置取真实模型Key（不打印、不落仓库）。"""
    candidates = [
        Path("/Users/peiliu/Desktop/海悟/task - 智能报表 旧/ai功能/backend/.env"),
        BACKEND_DIR / ".env",
    ]
    for p in candidates:
        if not p.is_file():
            continue
        vals = {}
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
        for key in ("REPORT_LLM_API_KEY", "ZHIPU_API_KEY"):
            if vals.get(key):
                return vals[key]
    raise FileNotFoundError("未找到可用的模型Key配置（REPORT_LLM_API_KEY/ZHIPU_API_KEY）")


def write_real_env(audit_dir: Path) -> Path:
    p = audit_dir / "real.env"
    p.write_text(
        f"REPORT_LLM_API_KEY={resolve_real_key()}\n"
        "REPORT_LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4/\n"
        "REPORT_DESIGN_MODEL=glm-5.3-flash\n",
        encoding="utf-8")
    os.chmod(p, 0o600)
    return p


class ServerHandle:
    """一次批次/用例的后端进程。"""

    def __init__(self, mode: str, work_dir: Path, port: int | None = None,
                 extra_env: dict | None = None):
        assert mode in {"fake", "real"}
        self.extra_env = dict(extra_env or {})
        self.mode = mode
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.work_dir / ("fake.sqlite3" if mode == "fake" else "real.sqlite3")
        self.log_dir = self.work_dir / "logs"
        self.render_dir = self.work_dir / "render-artifacts"
        self.render_dir.mkdir(parents=True, exist_ok=True)
        (self.work_dir / "db").mkdir(parents=True, exist_ok=True)
        self.db_path = self.work_dir / "db" / ("fake.sqlite3" if mode == "fake" else "real.sqlite3")
        self.port = port or free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None
        self.env_file = write_fake_env(self.work_dir) if mode == "fake" else write_real_env(self.work_dir)

    def start(self, wait_seconds: float = 60.0) -> "ServerHandle":
        env = dict(os.environ)
        env.update({
            "AGENT_IMPL": "fake" if self.mode == "fake" else "real",
            "REPORT_TEST_SUPPORT": "1" if self.mode == "fake" else "0",
            "REPORT_IDENTITY_MODE": "demo",
            "REPORT_ENV_FILE": str(self.env_file),
            "REPORT_SESSION_DB_PATH": str(self.db_path),
            "REPORT_LOG_DIR": str(self.log_dir),
            "REPORT_RENDER_BASE_URL": self.base_url,
            "REPORT_RENDER_ARTIFACT_DIR": str(self.render_dir),
            "REPORT_RENDER_TIMEOUT_SECONDS": "40",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        if self.mode == "fake":
            env.pop("REPORT_LLM_API_KEY", None)
        env.update(self.extra_env)
        cmd = [str(PY), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
               "--port", str(self.port), "--log-level", "warning"]
        out_log = open(self.work_dir / f"uvicorn-{self.mode}.out", "ab")
        self.proc = subprocess.Popen(cmd, cwd=str(BACKEND_DIR), env=env,
                                     stdout=out_log, stderr=subprocess.STDOUT)
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"uvicorn 提前退出 code={self.proc.returncode}，"
                                   f"日志={self.work_dir / f'uvicorn-{self.mode}.out'}")
            try:
                with urllib.request.urlopen(self.base_url + "/api/system/info", timeout=2) as r:
                    info = json.loads(r.read())
                expected = "fake" if self.mode == "fake" else "real"
                if info.get("agentImpl") != expected:
                    raise RuntimeError(f"system/info agentImpl={info.get('agentImpl')} 期望 {expected}")
                return self
            except Exception:
                time.sleep(0.4)
        raise TimeoutError(f"服务启动超时：{self.base_url}")

    def api(self, method: str, path: str, body: dict | None = None) -> dict:
        url = self.base_url + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            payload = e.read().decode("utf-8", "replace")
            try:
                detail = json.loads(payload)
            except Exception:
                detail = {"raw": payload[:400]}
            raise RuntimeError(f"API {method} {path} -> HTTP {e.code}: {detail}") from None

    def verify_mode(self) -> dict:
        info = self.api("GET", "/api/system/info")
        actor = self.api("GET", "/api/system/actor-info")
        manifest = self.api("GET", "/api/system/manifest")
        return {"info": info, "actor": actor, "manifestContractVersion": manifest.get("contractVersion")}

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.proc = None

    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None
