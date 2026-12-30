"""执行资格：执行编号、令牌与租约（借鉴旧 execution_guard 的迟到保护）。

每次实际执行分配新编号与令牌；写候选、保存结果、释放占用前必须核对
当前令牌，旧执行不能覆盖新执行、也不能释放别人的锁。首版不迁移自动
断点续跑；恢复只区分"已有提交结果"与"标记中断可重试"。
"""
from __future__ import annotations

import uuid
from typing import Any

from app.services import clock
from app.storage.sqlite_store import Store


class ExecutionSuperseded(RuntimeError):
    """本轮已被更新的执行取代（或租约失效）：结果不再写入。"""

    code = 'EXECUTION_SUPERSEDED'


class ExecutionGuard:
    def __init__(self, store: Store, lease_seconds: int = 120) -> None:
        self.store = store
        self.lease_seconds = lease_seconds

    def claim(self, request_id: str, now: str | None = None) -> dict:
        """为请求分配新的执行编号与令牌，续租并返回执行凭据。"""
        from datetime import timedelta

        record = self.store.get_request(request_id)
        if record is None:
            raise ExecutionSuperseded("请求不存在")
        now_dt = clock.now()
        execution_no = int(record.get("execution_no") or 0) + 1
        token = f"tok-{uuid.uuid4().hex[:16]}"
        lease_until = clock.iso(now_dt + timedelta(seconds=self.lease_seconds))
        self.store.update_request(request_id, {
            "execution_no": execution_no,
            "execution_token": token,
            "lease_expires_at": lease_until,
            "updated_at": now or clock.iso(now_dt),
        })
        return {"requestId": request_id, "executionNo": execution_no, "token": token,
                "leaseExpiresAt": lease_until}

    def renew(self, request_id: str, token: str) -> None:
        self.assert_current(request_id, token)
        from datetime import timedelta

        until = clock.iso(clock.now() + timedelta(seconds=self.lease_seconds))
        record = self.store.get_request(request_id) or {}
        if record.get("execution_token") == token:
            self.store.update_request(request_id, {"lease_expires_at": until,
                                                   "updated_at": clock.iso(clock.now())})

    def assert_current(self, request_id: str, token: str, *, execution_no: int | None = None) -> dict:
        """核对令牌：不匹配（被新执行取代或已撤销）即拒绝写入。"""
        record = self.store.get_request(request_id)
        if record is None:
            raise ExecutionSuperseded("请求不存在")
        if token != (record.get("execution_token") or ""):
            raise ExecutionSuperseded(
                f"执行已过期：请求 {request_id} 的当前令牌不是本次执行"
            )
        if execution_no is not None and int(execution_no) != int(record.get("execution_no") or 0):
            raise ExecutionSuperseded("执行编号已推进")
        return record

    def assert_lease_valid(self, request_id: str, token: str, *, at: Any = None) -> dict:
        record = self.assert_current(request_id, token)
        expires = record.get("lease_expires_at")
        if expires:
            expiry = clock.parse_iso(expires)
            current = at if at is not None and hasattr(at, "tzinfo") else clock.now()
            if expiry is not None and current > expiry:
                raise ExecutionSuperseded("执行租约已失效")
        return record

    def release(self, request_id: str, token: str) -> None:
        """释放本轮占用：只允许当前令牌持有者释放自己的锁。"""
        record = self.store.get_request(request_id)
        if record is None:
            return
        if (record.get("execution_token") or "") != token:
            raise ExecutionSuperseded("只能由当前执行释放占用")
        self.store.update_request(request_id, {
            "execution_token": "", "lease_expires_at": None,
            "updated_at": clock.iso(clock.now()),
        })

    def recover_expired(self, *, at: Any = None) -> list[dict]:
        """服务恢复/状态查询前核对在途请求：先读回结果，再撤销旧执行资格。

        - 有已提交结果（result_json）→ 请求按 COMPLETED 收尾，返回该结果；
        - 无最终结果 → 标记 INTERRUPTED 待显式重试，释放属于它的占用。
        租约未失效的请求不动（可能还有别的实例在跑）。
        """
        now_dt = at if (at is not None and hasattr(at, "tzinfo")) else clock.now()
        recovered: list[dict] = []
        for record in self.store.processing_requests():
            expires = clock.parse_iso(record.get("lease_expires_at") or "")
            if expires is None or now_dt <= expires:
                continue
            request_id = record["request_id"]
            result = record.get("result")
            if result:
                self.store.update_request(request_id, {
                    "status": "COMPLETED",
                    "execution_token": "", "lease_expires_at": None,
                    "updated_at": clock.iso(now_dt),
                })
                recovered.append({"requestId": request_id, "outcome": "completed", "result": result})
            else:
                self.store.update_request(request_id, {
                    "status": "INTERRUPTED",
                    "execution_token": "", "lease_expires_at": None,
                    "failure_reason": "执行租约失效且未提交结果，标记中断",
                    "updated_at": clock.iso(now_dt),
                })
                recovered.append({"requestId": request_id, "outcome": "interrupted"})
        return recovered
