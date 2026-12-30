"""新版后台配置：全部从本工程环境变量读取，不引用旧工程配置或密钥。

R6：环境变量优先于本工程 `backend/.env`（python-dotenv，override=False）；
AGENT_IMPL 默认 real。fake 只在显式开启测试支撑时可用。
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

_BACKEND_DIR = Path(__file__).resolve().parent.parent

#: 首版统一模型（06 模型与指令）：glm-5.3-flash。
DEFAULT_MODEL = "glm-5.3-flash"
DEFAULT_BASE_URL = "https://open.bigmodel.cn/api/paas/v4/"

VALID_AGENT_IMPLS = {"fake", "real"}


class InvalidConfigError(RuntimeError):
    """配置非法：启动即失败，不静默降级（R6.3）。"""


def _env(key: str, default: str = "") -> str:
    value = os.getenv(key, "").strip()
    return value or default


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def real_model_forbidden() -> bool:
    return os.getenv("REPORT_FORBID_REAL_MODEL", "").strip() == "1"


def _load_dotenv_file() -> Path | None:
    """读取新版工程自己的 backend/.env（override=False：环境变量优先）。

    测试可用 REPORT_ENV_FILE 指向临时文件；默认读 backend/.env，不存在即跳过。
    """
    if real_model_forbidden():
        return None
    env_file = Path(_env("REPORT_ENV_FILE", str(_BACKEND_DIR / ".env"))).expanduser()
    if not env_file.is_file():
        return None
    try:
        from dotenv import load_dotenv

        load_dotenv(env_file, override=False)
    except ImportError:
        # python-dotenv 未安装时不阻断启动；.env 不生效会体现在配置来源里。
        return None
    return env_file


class Settings:
    """新版后台运行配置。

    - ``session_db_path``：新版自己的 SQLite 文件，测试经 ``REPORT_SESSION_DB_PATH``
      指向临时目录；与旧 ``AI_SESSION_DB_PATH`` 无关。
    - ``agent_impl``：默认 ``real``（真实 GLM），测试可显式启用 ``fake``。
    - 密钥只从环境/新版 .env 读取，不打印、不写进任何测试产物。
    """

    def __init__(self) -> None:
        self.env_file_used: str | None = _load_dotenv_file()
        self.session_db_path = Path(
            _env("REPORT_SESSION_DB_PATH", str(_BACKEND_DIR / "data" / "report_agent.db"))
        )
        # 同一个开关控制模型替身和测试夹具端点。
        self.test_support = _env("REPORT_TEST_SUPPORT", "").lower() in {"1", "true", "yes"}
        impl = _env("AGENT_IMPL", "real").lower()
        if impl not in VALID_AGENT_IMPLS:
            raise InvalidConfigError(
                f"AGENT_IMPL={impl!r} 非法，只支持 {'/'.join(sorted(VALID_AGENT_IMPLS))}"
            )
        if impl == "fake" and not self.test_support:
            raise InvalidConfigError("AGENT_IMPL=fake 仅用于隔离测试，需显式设置 REPORT_TEST_SUPPORT=1")
        self.agent_impl = impl
        self.design_model = _env("REPORT_DESIGN_MODEL", DEFAULT_MODEL)
        self.llm_base_url = _env("REPORT_LLM_BASE_URL", DEFAULT_BASE_URL)
        self.llm_api_key = "" if real_model_forbidden() else _env("REPORT_LLM_API_KEY")
        #: API Key 的来源（env/dotenv/none），供模式展示；永不输出值本身。
        raw_env_key = os.getenv("REPORT_LLM_API_KEY", "").strip()
        if self.llm_api_key:
            self.api_key_source = "env" if raw_env_key else "dotenv"
        else:
            self.api_key_source = "none"
        self.llm_temperature = _env_float("REPORT_LLM_TEMPERATURE", 0.2)
        # A（20261225）：展示链路推理档位——空=缺省（完全省略参数）；
        # glm-5.3 系支持 low/high/max；未知型号不传；显式非法值可读报错。
        raw_effort = _env("REPORT_DESIGN_REASONING_EFFORT", "").strip().lower()
        if raw_effort and raw_effort not in ("low", "high", "max"):
            raise InvalidConfigError(
                f"REPORT_DESIGN_REASONING_EFFORT 非法值 {raw_effort!r}"
                "（支持 low/high/max；留空=使用供应商缺省）")
        self.design_reasoning_effort = raw_effort or None
        self.llm_design_timeout = _env_int("REPORT_LLM_DESIGN_TIMEOUT", 600)
        # 05：执行资格租约与全轮截止时间由服务配置集中维护。
        self.lease_seconds = _env_int("REPORT_LEASE_SECONDS", 120)
        self.round_deadline_seconds = _env_int("REPORT_ROUND_DEADLINE_SECONDS", 600)
        self.round_model_budget = _env_int("REPORT_ROUND_MODEL_BUDGET", 12)
        # 供数固定生成器版本：变化会换种子，首版冻结。
        self.simulated_generator_version = _env("REPORT_SIM_GENERATOR_VERSION", "sim-v1")
        # §3.4 真实渲染：同源静态服务地址 + Node worker。未配置时试做渲染
        # 阶段记 SKIPPED（单测/快速服务层用注入替身，真实链路见 G2）。
        self.render_base_url = _env("REPORT_RENDER_BASE_URL", "").rstrip("/")
        # 普通 HTTP 服务按实际监听地址补齐同源渲染地址；隔离测试不自动启用。
        self.render_auto = _env("REPORT_RENDER_AUTO", "1").lower() in {"1", "true", "yes"}
        self.node_binary = _env("REPORT_NODE_BINARY", "node")
        self.render_artifact_dir = Path(_env(
            "REPORT_RENDER_ARTIFACT_DIR", str(_BACKEND_DIR / "data" / "render")))
        self.render_timeout_seconds = _env_int("REPORT_RENDER_TIMEOUT_SECONDS", 20)
        self.render_max_concurrency = _env_int("REPORT_RENDER_MAX_CONCURRENCY", 2)
        # 关卡 A/复审第六轮：身份模式开关。demo=演示身份（查询参数，仅限
        # 本地演示/隔离测试）；production=必须接入平台认证，未接线时写入口
        # 返回可识别的未配置状态（501）。
        self.identity_mode = _env("REPORT_IDENTITY_MODE", "demo")
        # R2：日志目录（RotatingFileHandler 10MiB×5）。
        self.log_dir = Path(_env("REPORT_LOG_DIR", str(_BACKEND_DIR / "data" / "logs")))

    @property
    def real_model_mode(self) -> bool:
        return self.agent_impl == "real"

    @property
    def model_available(self) -> bool:
        """fake：替身恒可调用；real：必须存在凭据。"""
        if self.real_model_mode:
            return bool(self.llm_api_key)
        return True

    @property
    def missing_config(self) -> list[str]:
        if self.real_model_mode and not self.llm_api_key:
            return ["REPORT_LLM_API_KEY"]
        return []

    @property
    def impl_label(self) -> str:
        """页面模式标识（R6）：fake=规则演示，real=真实模型。"""
        return "规则演示" if self.agent_impl == "fake" else "真实模型"


@lru_cache
def get_settings() -> Settings:
    return Settings()
