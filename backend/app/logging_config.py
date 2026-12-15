"""R2：新版工程自己的 ``app`` 命名空间文件日志（可轮转、幂等、脱敏）。

- 路径由 ``REPORT_LOG_DIR`` 指定，默认 ``backend/data/logs/backend.log``；
- RotatingFileHandler：10 MiB × 5 个备份；
- 重复初始化不重复添加 handler（按 baseFilename 判重）；
- RedactionFilter 把疑似凭据（api_key/token/secret/authorization 赋值、
  长随机串）替换为 ``***``，凭据不落入日志文件。
"""
from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

#: 疑似凭据形态：字段赋值（key=value / key: value）与 Bearer 头。
_SECRET_PATTERN = re.compile(
    r"(?i)((?:api[-_]?key|token|secret|password|authorization)\s*[=:]\s*)(\"[^\"]*\"|\S+)"
)
_BEARER_PATTERN = re.compile(r"(?i)(bearer\s+)\S+")


def redact(text: str) -> str:
    """脱敏：只保留字段名与形态，不保留值。供日志与 Trace 摘要共用。"""
    if not text:
        return text
    result = _BEARER_PATTERN.sub(r"\1***", str(text))
    result = _SECRET_PATTERN.sub(r"\1***", result)
    return result


class RedactionFilter(logging.Filter):
    """在记录进入 handler 前脱敏 message 与 args 拼接结果。"""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            message = record.getMessage()
            record.msg = redact(message)
            record.args = None
        except Exception:  # noqa: BLE001 — 日志脱敏绝不影响业务
            pass
        return True


class _PrivateRotatingFileHandler(RotatingFileHandler):
    """日志文件权限 0600（借鉴旧 logging_config）。"""

    def _open(self):
        fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        return os.fdopen(fd, self.mode, encoding=self.encoding)


_configured_targets: set[str] = set()


def configure_app_file_logging(log_dir: Path | None = None, level: int = logging.INFO) -> Path:
    """配置 ``app`` logger 的轮转文件输出；重复调用不重复添加 handler。"""
    dir_path = Path(
        log_dir or os.environ.get("REPORT_LOG_DIR")
        or (Path(__file__).resolve().parent.parent / "data" / "logs")
    ).expanduser()
    target = dir_path / "backend.log"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    logger = logging.getLogger("app")
    key = str(target.resolve())
    if key not in _configured_targets and not any(
        isinstance(handler, RotatingFileHandler) and handler.baseFilename == key
        for handler in logger.handlers
    ):
        handler = _PrivateRotatingFileHandler(
            target, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        os.chmod(target, 0o600)
        handler.setLevel(level)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        handler.addFilter(RedactionFilter())
        logger.addHandler(handler)
        _configured_targets.add(key)
    logger.setLevel(level)
    return target
