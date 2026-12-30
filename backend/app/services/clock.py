"""可注入时钟：业务时间一律从这里取，测试用固定时钟推进租约与时间窗。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from time import monotonic

#: 报表业务时区：东八区。
TZ = timezone(timedelta(hours=8))

_factory = lambda: datetime.now(TZ)  # noqa: E731


def now() -> datetime:
    """当前业务时间（东八区）。测试可 ``set_fixed`` 覆盖。"""
    return _factory()


def set_fixed(fixed: datetime | None) -> None:
    """测试注入固定时钟；传 ``None`` 恢复真实时间。"""
    global _factory  # noqa: PLW0603
    if fixed is None:
        _factory = lambda: datetime.now(TZ)  # noqa: E731
    else:
        frozen = fixed.astimezone(TZ)
        _factory = lambda: frozen  # noqa: E731


def advance(seconds: float) -> None:
    """固定时钟向前推进（仅固定时钟下有意义）。"""
    current = now()
    set_fixed(current + timedelta(seconds=seconds))


def iso(dt: datetime) -> str:
    return dt.astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def parse_iso(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S+08:00").replace(tzinfo=TZ)
    except (ValueError, TypeError):
        return None
