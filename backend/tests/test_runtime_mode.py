"""R6：运行模式与配置来源测试（不读取、不调用用户真实模型）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config import InvalidConfigError, Settings
from tests.api_helpers import build_api


def test_fake_is_explicit(tmp_path, monkeypatch):
    """fake 模式明示"规则演示"，modelAvailable 表示替身可调用。"""
    env = build_api(tmp_path, monkeypatch, AGENT_IMPL="fake", REPORT_TEST_SUPPORT=1,
                    REPORT_LLM_API_KEY=None)
    info = env.client.get("/api/system/info").json()
    assert info["agentImpl"] == "fake"
    assert info["implLabel"] == "规则演示"
    assert info["modelAvailable"] is True  # 替身可调用
    assert info["simulatedOnly"] is True
    assert info["modelEffective"] == "fake-script"
    assert info["missingConfig"] == []
    assert info["testSupport"] is True


def test_default_is_real_without_key(tmp_path, monkeypatch):
    """普通启动默认走 real。缺密钥时保留模拟供数并明示模型不可用。"""
    env = build_api(tmp_path, monkeypatch, AGENT_IMPL=None, REPORT_TEST_SUPPORT=None,
                    REPORT_LLM_API_KEY=None)
    info = env.client.get("/api/system/info").json()
    assert info["agentImpl"] == "real"
    assert info["implLabel"] == "真实模型"
    assert info["modelAvailable"] is False
    assert info["configured"] is False
    assert info["simulatedOnly"] is True
    assert info["testSupport"] is False
    assert "REPORT_LLM_API_KEY" in info["missingConfig"]


def test_fake_is_rejected_outside_test_support(tmp_path, monkeypatch):
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no-such.env"))
    monkeypatch.setenv("AGENT_IMPL", "fake")
    monkeypatch.delenv("REPORT_TEST_SUPPORT", raising=False)
    with pytest.raises(InvalidConfigError, match="REPORT_TEST_SUPPORT"):
        Settings()


def test_invalid_impl_is_rejected(tmp_path, monkeypatch):
    """AGENT_IMPL 非法值：配置初始化显式报错，不静默降级。"""
    monkeypatch.setenv("REPORT_ENV_FILE", str(tmp_path / "no-such.env"))
    monkeypatch.setenv("AGENT_IMPL", "bogus")
    with pytest.raises(InvalidConfigError):
        Settings()


def test_env_overrides_dotenv(tmp_path, monkeypatch):
    """环境变量优先于 .env（override=False 接线）。"""
    env_file = tmp_path / "custom.env"
    env_file.write_text("REPORT_LEASE_SECONDS=7\nREPORT_SIM_GENERATOR_VERSION=from-dotenv\n",
                        encoding="utf-8")
    monkeypatch.setenv("REPORT_ENV_FILE", str(env_file))
    monkeypatch.setattr("app.config.real_model_forbidden", lambda: False)
    monkeypatch.delenv("REPORT_LEASE_SECONDS", raising=False)
    monkeypatch.delenv("REPORT_SIM_GENERATOR_VERSION", raising=False)
    from_dotenv = Settings()
    assert from_dotenv.lease_seconds == 7
    assert from_dotenv.simulated_generator_version == "from-dotenv"
    assert Path(from_dotenv.env_file_used).resolve() == env_file.resolve()

    # 环境变量存在时覆盖 .env
    monkeypatch.setenv("REPORT_LEASE_SECONDS", "9")
    env_wins = Settings()
    assert env_wins.lease_seconds == 9
    # .env 里未被环境覆盖的键仍然生效
    assert env_wins.simulated_generator_version == "from-dotenv"
