"""新版后台 SQLite 存储。

借鉴旧 ``sqlite_store.py`` 的连接、WAL、单连接加锁与共享事务模式
（复制要点后适配），表结构按新版请求/草案/供数/回执模型全新设计，
不复制旧库、旧表全集和历史业务快照。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    report_id       TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    owner           TEXT NOT NULL DEFAULT 'tester',
    current_version INTEGER NOT NULL DEFAULT 0,
    confirmed       INTEGER NOT NULL DEFAULT 0,
    row_version     INTEGER NOT NULL DEFAULT 1,
    settings_json   TEXT,
    schema_version  INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_versions (
    report_id       TEXT NOT NULL REFERENCES reports(report_id),
    version         INTEGER NOT NULL,
    definition_json TEXT NOT NULL,
    settings_json   TEXT,
    schema_version  INTEGER NOT NULL DEFAULT 1,
    content_hash    TEXT,
    row_version     INTEGER,
    restored_from   INTEGER,
    source_proposal TEXT,
    request_id      TEXT,
    summary         TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT 'manual',
    created_at      TEXT NOT NULL,
    PRIMARY KEY (report_id, version)
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    report_id  TEXT NOT NULL REFERENCES reports(report_id),
    mode       TEXT NOT NULL,
    user       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (report_id, mode, user)
);

CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL REFERENCES sessions(session_id),
    seq             INTEGER NOT NULL,
    role            TEXT NOT NULL,
    content         TEXT NOT NULL DEFAULT '',
    payload         TEXT,
    client_msg_id   TEXT,
    request_id      TEXT,
    target_id       TEXT,
    created_at      TEXT NOT NULL,
    UNIQUE (session_id, seq),
    UNIQUE (session_id, client_msg_id)
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);

-- 请求现场（05 §1）：身份、归属、条件、问题、执行资格与租约。
CREATE TABLE IF NOT EXISTS design_requests (
    request_id       TEXT PRIMARY KEY,
    session_id       TEXT NOT NULL REFERENCES sessions(session_id),
    report_id        TEXT NOT NULL,
    mode             TEXT NOT NULL,
    target_id        TEXT NOT NULL,
    base_version     INTEGER NOT NULL,
    status           TEXT NOT NULL,
    original_msg_id  TEXT NOT NULL,
    original_text    TEXT NOT NULL DEFAULT '',
    conditions_json  TEXT NOT NULL DEFAULT '{}',
    question_id      TEXT,
    question_text    TEXT,
    execution_no     INTEGER NOT NULL DEFAULT 0,
    execution_token  TEXT NOT NULL DEFAULT '',
    lease_expires_at TEXT,
    result_json      TEXT,
    failure_reason   TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_requests_session ON design_requests(session_id, status);

-- 草案（02–04 §3）：proposalId + proposalRevision 精确标识候选。
-- 同一目标的旧草案终态（APPLIED/DISCARDED）后，新草案用全新身份。
CREATE TABLE IF NOT EXISTS proposals (
    proposal_id      TEXT PRIMARY KEY,
    session_id       TEXT NOT NULL,
    report_id        TEXT NOT NULL,
    mode             TEXT NOT NULL,
    target_id        TEXT NOT NULL,
    base_version     INTEGER NOT NULL,
    current_revision INTEGER NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'WAITING_CONFIRMATION',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proposal_revisions (
    proposal_id      TEXT NOT NULL REFERENCES proposals(proposal_id),
    revision         INTEGER NOT NULL,
    reply            TEXT NOT NULL DEFAULT '',
    summary          TEXT NOT NULL DEFAULT '',
    component_after  TEXT NOT NULL,
    diff_json        TEXT NOT NULL DEFAULT '[]',
    warnings_json    TEXT NOT NULL DEFAULT '[]',
    supply_id        TEXT,
    request_id       TEXT,
    status           TEXT NOT NULL DEFAULT 'WAITING_CONFIRMATION',
    created_at       TEXT NOT NULL,
    PRIMARY KEY (proposal_id, revision)
);

-- 应用回执（02–04 一次确认的提交顺序）：幂等键唯一，同键异内容拒绝。
CREATE TABLE IF NOT EXISTS apply_receipts (
    idempotency_key TEXT PRIMARY KEY,
    report_id       TEXT NOT NULL,
    proposal_id     TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    base_version    INTEGER NOT NULL,
    content_hash    TEXT NOT NULL,
    result_version  INTEGER NOT NULL,
    changed         INTEGER NOT NULL,
    receipt_json    TEXT NOT NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_receipts_proposal ON apply_receipts(proposal_id, revision);

-- 关卡 E（首版架构闭环）：不可变发布快照与模拟运行记录。
-- 快照冻结设计定义/槽位/引用/绑定/演示标志；查询与行值归运行记录。
CREATE TABLE IF NOT EXISTS publication_snapshots (
    publication_id  TEXT PRIMARY KEY,
    report_id       TEXT NOT NULL,
    label           TEXT NOT NULL,
    design_version  INTEGER NOT NULL,
    comment         TEXT,
    author          TEXT,
    snapshot_json   TEXT NOT NULL,
    sample_mode     INTEGER NOT NULL DEFAULT 0,
    active          INTEGER NOT NULL DEFAULT 0,
    enabled         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pub_report ON publication_snapshots(report_id, created_at);

CREATE TABLE IF NOT EXISTS simulation_runs (
    run_id          TEXT PRIMARY KEY,
    snapshot_id     TEXT NOT NULL,
    report_id       TEXT NOT NULL,
    status          TEXT NOT NULL,
    result_json     TEXT,
    error           TEXT,
    trigger_mode    TEXT NOT NULL DEFAULT 'manual',
    created_at      TEXT NOT NULL,
    finished_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_report ON simulation_runs(report_id, created_at);

-- §3.6：正式版本的 (reportId, version, targetId) 不可变渲染凭据关联，
-- 指向草案修订、供数与试做 proof；同键重复应用忽略（继承既有凭据）。
CREATE TABLE IF NOT EXISTS version_component_previews (
    report_id            TEXT NOT NULL,
    version              INTEGER NOT NULL,
    target_id            TEXT NOT NULL,
    proposal_id          TEXT NOT NULL,
    revision             INTEGER NOT NULL,
    supply_id            TEXT,
    component_hash       TEXT,
    context_hash         TEXT,
    preview_payload_json TEXT,
    proof_json           TEXT,
    created_at           TEXT NOT NULL,
    PRIMARY KEY (report_id, version, target_id)
);

-- 模拟供数记录（02–04 §2.3）：固定时间窗、参数、生成器版本与结果快照。
CREATE TABLE IF NOT EXISTS supply_records (
    supply_id        TEXT PRIMARY KEY,
    report_id        TEXT NOT NULL,
    target_id        TEXT NOT NULL,
    proposal_id      TEXT,
    revision         INTEGER,
    result_version   INTEGER,
    window_json      TEXT NOT NULL,
    signatures_json  TEXT NOT NULL,
    results_json     TEXT NOT NULL,
    data_identity    TEXT NOT NULL,
    generator_version TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_supply_target ON supply_records(report_id, target_id);

-- 工作记忆快照（05 §1）：按会话 + 请求一行的显式业务快照。
CREATE TABLE IF NOT EXISTS memory_snapshots (
    session_id    TEXT NOT NULL,
    request_id    TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (session_id, request_id)
);

-- R1：本地报表导入映射。来源 UUID + 本地报表 ID → 服务端报表；
-- 首次导入定义的规范化哈希用于同 key 异定义冲突判定。
CREATE TABLE IF NOT EXISTS report_imports (
    user_id         TEXT NOT NULL,
    import_key      TEXT NOT NULL,
    report_id       TEXT NOT NULL REFERENCES reports(report_id),
    definition_hash TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (user_id, import_key)
);

-- R3：追踪运行与事件（观察记录，非业务权威状态）。
CREATE TABLE IF NOT EXISTS trace_runs (
    trace_id          TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL,
    operation         TEXT NOT NULL,
    report_id         TEXT,
    session_id        TEXT,
    target_id         TEXT,
    client_message_id TEXT,
    request_id        TEXT,
    status            TEXT NOT NULL DEFAULT 'running',
    error_code        TEXT,
    error_message     TEXT,
    summary           TEXT,
    source_trace_id   TEXT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    elapsed_ms        INTEGER
);
CREATE INDEX IF NOT EXISTS idx_trace_runs_request ON trace_runs(request_id);
CREATE INDEX IF NOT EXISTS idx_failed_traces_by_report ON trace_runs(
    report_id, user_id, finished_at DESC, trace_id DESC
) WHERE status = 'failed';

CREATE TABLE IF NOT EXISTS trace_events (
    trace_id      TEXT NOT NULL REFERENCES trace_runs(trace_id),
    seq           INTEGER NOT NULL,
    stage         TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'ok',
    summary       TEXT,
    duration_ms   INTEGER,
    error_code    TEXT,
    error_message TEXT,
    created_at    TEXT NOT NULL,
    meta_json     TEXT,
    PRIMARY KEY (trace_id, seq)
);

-- M01（20261216 任务书 §3.3）：通用写操作幂等回执。
-- 唯一 (actor, operation, resource, requestId)；同键同内容返回原结果，
-- 同键异内容 409；成功回执优先于首次提交的版本/锁定/提案状态检查。
CREATE TABLE IF NOT EXISTS write_receipts (
    actor_id     TEXT NOT NULL,
    operation    TEXT NOT NULL,
    resource_key TEXT NOT NULL,
    request_id   TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'SUCCESS',
    result_json  TEXT NOT NULL,
    revision     INTEGER,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (actor_id, operation, resource_key, request_id)
);

-- M02（详设 §2.3）：可重建的依赖投影（目录/文件资源引用），用于反查影响；
-- 不是第二份配置事实源。
CREATE TABLE IF NOT EXISTS report_dependencies (
    report_id         TEXT NOT NULL,
    revision          INTEGER NOT NULL,
    owner_id          TEXT NOT NULL DEFAULT '',
    dependency_type   TEXT NOT NULL,
    dependency_key    TEXT NOT NULL,
    dependency_version TEXT,
    content_hash      TEXT,
    created_at        TEXT NOT NULL,
    PRIMARY KEY (report_id, revision, owner_id, dependency_type, dependency_key)
);
"""


def _dump(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


def _load(value: str | None) -> Any:
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


class Store:
    """单连接 + 线程锁 + WAL 的新版存储；``transaction`` 支持嵌套共享事务。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._rollback_only = False
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self.conn.executescript(SCHEMA)
        # CREATE TABLE IF NOT EXISTS does not add columns to existing preview databases.
        with self.transaction() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(trace_events)")}
            if "meta_json" not in columns:
                conn.execute("ALTER TABLE trace_events ADD COLUMN meta_json TEXT")
            # §3.6：草案修订增量携带试做凭据与物化预览载荷（旧库兼容迁移）。
            rev_columns = {row["name"] for row in conn.execute("PRAGMA table_info(proposal_revisions)")}
            if "trial_receipt_json" not in rev_columns:
                conn.execute("ALTER TABLE proposal_revisions ADD COLUMN trial_receipt_json TEXT")
            if "preview_payload_json" not in rev_columns:
                conn.execute("ALTER TABLE proposal_revisions ADD COLUMN preview_payload_json TEXT")
            req_columns = {row["name"] for row in conn.execute("PRAGMA table_info(design_requests)")}
            if "stop_requested" not in req_columns:
                conn.execute("ALTER TABLE design_requests ADD COLUMN stop_requested INTEGER NOT NULL DEFAULT 0")
            self._migrate_latest_design(conn)
            # G4-T1（20261223）：messages 增可空 target_id——先加列再建索引
            # （SCHEMA 的 executescript 先于本迁移执行，旧库上先建索引会失败）。
            msg_columns = {row["name"] for row in conn.execute("PRAGMA table_info(messages)")}
            if "target_id" not in msg_columns:
                conn.execute("ALTER TABLE messages ADD COLUMN target_id TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_target ON messages(session_id, target_id, seq)")
            self._backfill_message_targets(conn)
        # sessions 重建必须在外层事务之外：PRAGMA foreign_keys 在事务内是 no-op。
        self._migrate_sessions_user_scope()

    def _backfill_message_targets(self, conn: sqlite3.Connection) -> None:
        """G4-T1：历史消息按持久化事实回填归属（幂等，只动 target_id IS NULL 行）。

        来源（同父 session 内，且须指向同一目标才采纳）：
        1) request_id → design_requests.target_id；
        2) payload.applyReceipt.proposalId → proposals.target_id（应用回执例外，
           消息行 request_id 为 NULL）。
        多个有效来源给出不同目标、或归属无法证实 → 保留 NULL。不复制/删除记录。
        """
        rows = conn.execute(
            "SELECT id, session_id, request_id, payload FROM messages WHERE target_id IS NULL"
        ).fetchall()
        if not rows:
            return
        import json as _json

        for row in rows:
            candidates: set[str] = set()
            if row["request_id"]:
                hit = conn.execute(
                    "SELECT target_id FROM design_requests"
                    " WHERE request_id = ? AND session_id = ?",
                    (row["request_id"], row["session_id"]),
                ).fetchone()
                if hit and hit["target_id"]:
                    candidates.add(str(hit["target_id"]))
            payload = row["payload"]
            if payload:
                try:
                    loaded = _json.loads(payload)
                except (ValueError, TypeError):
                    loaded = None
                if isinstance(loaded, dict):
                    receipt = loaded.get("applyReceipt") or {}
                    pid = receipt.get("proposalId")
                    if pid:
                        phit = conn.execute(
                            "SELECT target_id FROM proposals"
                            " WHERE proposal_id = ? AND session_id = ?",
                            (str(pid), row["session_id"]),
                        ).fetchone()
                        if phit and phit["target_id"]:
                            candidates.add(str(phit["target_id"]))
            if len(candidates) == 1:
                conn.execute("UPDATE messages SET target_id = ? WHERE id = ?",
                             (candidates.pop(), row["id"]))

    def _migrate_latest_design(self, conn: sqlite3.Connection) -> None:
        """M01/M02/M03 增量迁移（20261216 任务书 A 批）：幂等、可重复。

        - reports 补 row_version/settings_json/schema_version；
        - report_versions 补 settings/schema/hash/rowVersion/来源列。
        """
        report_cols = {row["name"] for row in conn.execute("PRAGMA table_info(reports)")}
        if "row_version" not in report_cols:
            conn.execute("ALTER TABLE reports ADD COLUMN row_version INTEGER NOT NULL DEFAULT 1")
        if "settings_json" not in report_cols:
            conn.execute("ALTER TABLE reports ADD COLUMN settings_json TEXT")
        if "schema_version" not in report_cols:
            conn.execute("ALTER TABLE reports ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1")
        version_cols = {row["name"] for row in conn.execute("PRAGMA table_info(report_versions)")}
        for column, ddl in (
            ("settings_json", "ALTER TABLE report_versions ADD COLUMN settings_json TEXT"),
            ("schema_version", "ALTER TABLE report_versions ADD COLUMN schema_version INTEGER NOT NULL DEFAULT 1"),
            ("content_hash", "ALTER TABLE report_versions ADD COLUMN content_hash TEXT"),
            ("row_version", "ALTER TABLE report_versions ADD COLUMN row_version INTEGER"),
            ("restored_from", "ALTER TABLE report_versions ADD COLUMN restored_from INTEGER"),
            ("source_proposal", "ALTER TABLE report_versions ADD COLUMN source_proposal TEXT"),
            ("request_id", "ALTER TABLE report_versions ADD COLUMN request_id TEXT"),
        ):
            if column not in version_cols:
                conn.execute(ddl)

    def _migrate_sessions_user_scope(self) -> None:
        """M03：sessions 受控重建为 (report_id, mode, user) 唯一。

        已知 owner 的历史行归属原人；归属不明置空隔离，不复制给所有用户。
        幂等：已带 user 列的库直接跳过（第二次打开无重复重建）。
        """
        with self._lock:
            conn = self.conn
            session_cols = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)")}
            if "user" in session_cols:
                return
            fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            conn.execute("PRAGMA foreign_keys=OFF")
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""
                    CREATE TABLE sessions_migrated (
                        session_id TEXT PRIMARY KEY,
                        report_id  TEXT NOT NULL REFERENCES reports(report_id),
                        mode       TEXT NOT NULL,
                        user       TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        UNIQUE (report_id, mode, user)
                    )
                """)
                conn.execute("""
                    INSERT INTO sessions_migrated (session_id, report_id, mode, user, created_at)
                    SELECT s.session_id, s.report_id, s.mode,
                           COALESCE((SELECT r.owner FROM reports r
                                     WHERE r.report_id = s.report_id), ''),
                           s.created_at
                    FROM sessions s
                """)
                conn.execute("DROP TABLE sessions")
                conn.execute("ALTER TABLE sessions_migrated RENAME TO sessions")
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.execute(f"PRAGMA foreign_keys={'ON' if fk_on else 'OFF'}")

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    class _Rows(list):
        """加锁批量读取的结果：兼容 .fetchone() / .fetchall() 调用形态。"""

        def fetchone(self):
            return self[0] if self else None

        def fetchall(self):
            return list(self)

    def _q(self, sql: str, params: tuple = ()) -> "_Rows":
        """事务外的读取一律走这里：与事务共用同一把写锁，避免共享连接交错。"""
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return Store._Rows(rows)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """共享事务：同一条连接同一笔事务，最外层统一提交/回滚。

        借鉴旧 ``Store.transaction`` 的嵌套复用语义；块内不得调用会自行
        commit 的方法。
        """
        with self._lock:
            conn = self.conn
            outermost = self._tx_depth == 0
            if outermost:
                conn.execute("BEGIN IMMEDIATE")
                # A2（20261217 补修）：rollback-only 语义——嵌套内层写后异常即使
                # 被外层捕获，最外层提交前检查该标志并整体回滚，失败部分不得提交。
                self._rollback_only = False
            self._tx_depth += 1
            try:
                yield conn
            except BaseException:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    conn.rollback()
                else:
                    self._rollback_only = True
                raise
            else:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    if self._rollback_only:
                        conn.rollback()
                        self._rollback_only = False
                        raise RuntimeError(
                            "嵌套事务曾发生异常（rollback-only），已整体回滚")
                    # 复审第十一轮（M01）：commit 失败也必须收尾——回滚并保持
                    # 连接处于可再次使用的非事务状态，异常向上传播给调用方。
                    try:
                        conn.commit()
                    except BaseException:
                        try:
                            conn.rollback()
                        except sqlite3.Error:
                            pass
                        raise

    # ---------- 报表与版本 ----------

    def create_report(
        self, report_id: str, name: str, owner: str, definition: dict, now: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.create_report(report_id, name, owner, definition, now, conn=owned)
                return
        conn.execute(
            "INSERT INTO reports (report_id, name, owner, current_version, created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, ?)",
            (report_id, name, owner, now, now),
        )
        conn.execute(
            "INSERT INTO report_versions (report_id, version, definition_json, summary, source, created_at)"
            " VALUES (?, 1, ?, '初始版本', 'baseline', ?)",
            (report_id, _dump(definition), now),
        )

    def get_report(self, report_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM reports WHERE report_id = ?", (report_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_reports(self, owner: str | None = None) -> list[dict]:
        if owner:
            rows = self._q(
                "SELECT * FROM reports WHERE owner = ? ORDER BY created_at ASC", (owner,)
            ).fetchall()
        else:
            rows = self._q("SELECT * FROM reports ORDER BY created_at ASC").fetchall()
        return [dict(row) for row in rows]

    def get_definition(self, report_id: str, version: int | None = None) -> dict | None:
        if version is None:
            row = self._q(
                "SELECT current_version FROM reports WHERE report_id = ?", (report_id,)
            ).fetchone()
            if row is None:
                return None
            version = int(row["current_version"])
        row = self._q(
            "SELECT definition_json FROM report_versions WHERE report_id = ? AND version = ?",
            (report_id, version),
        ).fetchone()
        return _load(row["definition_json"]) if row else None

    def commit_version(
        self,
        report_id: str,
        definition: dict,
        summary: str,
        source: str,
        now: str,
        expected_version: int | None,
        conn: sqlite3.Connection | None = None,
        *,
        settings: dict | None = None,
        schema_version: int = 1,
        content_hash: str | None = None,
        restored_from: int | None = None,
        source_proposal: str | None = None,
        request_id: str | None = None,
        expected_row_version: int | None = None,
    ) -> int:
        """乐观锁提交新版本；``expected_version`` 不一致抛 ``VersionConflict``。

        M02：内容变化同时推进 rowVersion；可选携带完整 settings、schemaVersion、
        contentHash 与恢复/请求来源（不可变快照的一部分）。
        在调用方事务内执行时可传入外部连接（共享同一笔事务）。
        """
        if conn is None:
            with self.transaction() as owned:
                return self.commit_version(
                    report_id, definition, summary, source, now, expected_version, conn=owned,
                    settings=settings, schema_version=schema_version,
                    content_hash=content_hash, restored_from=restored_from,
                    source_proposal=source_proposal, request_id=request_id,
                    expected_row_version=expected_row_version,
                )
        row = conn.execute(
            "SELECT current_version, row_version FROM reports WHERE report_id = ?", (report_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"报表不存在：{report_id}")
        current = int(row["current_version"])
        row_version = int(row["row_version"] or 1)
        if expected_version is not None and int(expected_version) != current:
            raise VersionConflict(expected=expected_version, actual=current)
        if expected_row_version is not None and int(expected_row_version) != row_version:
            raise RowVersionConflict(expected=int(expected_row_version), actual=row_version)
        revision = current + 1
        new_row_version = row_version + 1
        conn.execute(
            "INSERT INTO report_versions (report_id, version, definition_json, settings_json,"
            " schema_version, content_hash, row_version, restored_from, source_proposal,"
            " request_id, summary, source, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (report_id, revision, _dump(definition), _dump(settings), int(schema_version),
             content_hash, new_row_version, restored_from, source_proposal, request_id,
             summary, source, now),
        )
        conn.execute(
            "UPDATE reports SET current_version = ?, row_version = ?, settings_json = ?,"
            " schema_version = ?, updated_at = ? WHERE report_id = ?",
            (revision, new_row_version, _dump(settings), int(schema_version), now, report_id),
        )
        # 共享版本已推进：等待确认中的旧基线草案原子转为 STALE（02–04 §3），
        # 已应用/已放弃/已过期的终态不受影响。
        conn.execute(
            "UPDATE proposals SET status = 'STALE', updated_at = ?"
            " WHERE report_id = ? AND status = 'WAITING_CONFIRMATION' AND base_version != ?",
            (now, report_id, revision),
        )
        return revision

    def load_json(self, raw: str | None) -> Any:
        return _load(raw)

    def get_design_revision(self, report_id: str, version: int) -> dict | None:
        """M02：完整不可变设计修订快照（定义+settings+来源+hash）。

        与草案修订的 ``get_revision(proposal_id, revision)`` 不同名区分。"""
        row = self._q(
            "SELECT * FROM report_versions WHERE report_id = ? AND version = ?",
            (report_id, version),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["definition"] = _load(record.get("definition_json"))
        record["settings"] = _load(record.get("settings_json"))
        return record

    def latest_restore_at_or_before(self, report_id: str, version: int) -> dict | None:
        row = self._q(
            "SELECT version, restored_from FROM report_versions"
            " WHERE report_id = ? AND version <= ? AND restored_from IS NOT NULL"
            " ORDER BY version DESC LIMIT 1", (report_id, int(version)),
        ).fetchone()
        return dict(row) if row else None

    # ---------- M02：确认/解锁（只变 rowVersion，不增内容修订） ----------

    def set_draft_state(
        self, report_id: str, confirmed: bool, now: str,
        expected_row_version: int | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        """CONFIRMED/EDITABLE 切换：CAS rowVersion，不新增内容修订。"""
        if conn is None:
            with self.transaction() as owned:
                return self.set_draft_state(
                    report_id, confirmed, now, expected_row_version, conn=owned)
        row = conn.execute(
            "SELECT row_version, confirmed FROM reports WHERE report_id = ?", (report_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"报表不存在：{report_id}")
        row_version = int(row["row_version"] or 1)
        if expected_row_version is not None and int(expected_row_version) != row_version:
            raise RowVersionConflict(expected=int(expected_row_version), actual=row_version)
        new_row_version = row_version + 1
        conn.execute(
            "UPDATE reports SET confirmed = ?, row_version = ?, updated_at = ?"
            " WHERE report_id = ? AND row_version = ?",
            (1 if confirmed else 0, new_row_version, now, report_id, row_version),
        )
        record = conn.execute(
            "SELECT * FROM reports WHERE report_id = ?", (report_id,)).fetchone()
        return dict(record) if record else {}

    # ---------- M01：通用写操作幂等回执 ----------

    def get_write_receipt(self, actor_id: str, operation: str, resource_key: str,
                          request_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM write_receipts WHERE actor_id = ? AND operation = ?"
            " AND resource_key = ? AND request_id = ?",
            (actor_id, operation, resource_key, request_id),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["result"] = _load(record.get("result_json"))
        return record

    def record_write_receipt(
        self, actor_id: str, operation: str, resource_key: str, request_id: str,
        request_hash: str, result: dict, revision: int | None, now: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.record_write_receipt(
                    actor_id, operation, resource_key, request_id, request_hash,
                    result, revision, now, conn=owned)
                return
        conn.execute(
            "INSERT INTO write_receipts (actor_id, operation, resource_key, request_id,"
            " request_hash, status, result_json, revision, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'SUCCESS', ?, ?, ?, ?)",
            (actor_id, operation, resource_key, request_id, request_hash,
             _dump(result), revision, now, now),
        )

    # ---------- M02：依赖投影（可重建，非配置事实源） ----------

    def replace_dependencies(self, report_id: str, revision: int, rows: list[dict],
                             now: str, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.replace_dependencies(report_id, revision, rows, now, conn=owned)
                return
        conn.execute(
            "DELETE FROM report_dependencies WHERE report_id = ? AND revision = ?",
            (report_id, revision),
        )
        for row in rows:
            conn.execute(
                "INSERT OR IGNORE INTO report_dependencies (report_id, revision, owner_id,"
                " dependency_type, dependency_key, dependency_version, content_hash, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (report_id, revision, str(row.get("ownerId") or ""),
                 str(row.get("type")), str(row.get("key")),
                 row.get("version"), row.get("hash"), now),
            )

    def list_dependencies(self, report_id: str, revision: int) -> list[dict]:
        rows = self._q(
            "SELECT * FROM report_dependencies WHERE report_id = ? AND revision = ?"
            " ORDER BY owner_id, dependency_type, dependency_key",
            (report_id, revision),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_versions(self, report_id: str) -> list[dict]:
        rows = self._q(
            "SELECT version, summary, source, created_at FROM report_versions"
            " WHERE report_id = ? ORDER BY version ASC",
            (report_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    # ---------- 会话与消息 ----------

    def get_session(self, report_id: str, mode: str, user: str = "") -> dict | None:
        """M03：GET 只读——按 (report, mode, user) 取个人会话，不存在返回 None。"""
        row = self._q(
            "SELECT * FROM sessions WHERE report_id = ? AND mode = ? AND user = ?",
            (report_id, mode, user),
        ).fetchone()
        return dict(row) if row else None

    def get_or_create_session(
        self, report_id: str, mode: str, now: str, user: str = "",
    ) -> str:
        row = self._q(
            "SELECT session_id FROM sessions WHERE report_id = ? AND mode = ? AND user = ?",
            (report_id, mode, user),
        ).fetchone()
        if row:
            return str(row["session_id"])
        import uuid

        session_id = f"s-{uuid.uuid4().hex[:12]}"
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT session_id FROM sessions WHERE report_id = ? AND mode = ? AND user = ?",
                (report_id, mode, user),
            ).fetchone()
            if existing:
                return str(existing["session_id"])
            conn.execute(
                "INSERT INTO sessions (session_id, report_id, mode, user, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (session_id, report_id, mode, user, now),
            )
        return session_id

    def next_seq(self, session_id: str, conn: sqlite3.Connection | None = None) -> int:
        owned = conn is None
        if owned:
            with self.transaction() as tx:
                return self.next_seq(session_id, conn=tx)
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM messages WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return int(row["max_seq"]) + 1

    def insert_message(
        self,
        session_id: str,
        role: str,
        content: str,
        payload: dict | None,
        client_msg_id: str | None,
        request_id: str | None,
        now: str,
        conn: sqlite3.Connection | None = None,
        target_id: str | None = None,
    ) -> int:
        """写一条消息。G4-T1：``target_id`` 显式传入优先；缺省时普通消息按
        request_id → design_requests.target_id 自动归属（同 session）；应用回执
        （request_id=NULL）由调用方从已核对的 proposal 传入目标；无目标留 NULL。
        """
        if conn is None:
            with self.transaction() as owned:
                return self.insert_message(
                    session_id, role, content, payload, client_msg_id, request_id, now,
                    conn=owned, target_id=target_id,
                )
        if target_id is None and request_id:
            hit = conn.execute(
                "SELECT target_id FROM design_requests WHERE request_id = ? AND session_id = ?",
                (request_id, session_id),
            ).fetchone()
            if hit and hit["target_id"]:
                target_id = str(hit["target_id"])
        seq = self.next_seq(session_id, conn=conn)
        cursor = conn.execute(
            "INSERT INTO messages (session_id, seq, role, content, payload, client_msg_id,"
            " request_id, target_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, seq, role, content, _dump(payload), client_msg_id, request_id,
             target_id, now),
        )
        return int(cursor.lastrowid) if cursor.lastrowid is not None else seq

    def find_message_by_client_id(self, session_id: str, client_msg_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM messages WHERE session_id = ? AND client_msg_id = ?",
            (session_id, client_msg_id),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["payload"] = _load(record.get("payload"))
        return record

    def update_message_payload(
        self, session_id: str, client_msg_id: str, payload: dict,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        """按 clientMessageId 更新用户消息 payload（去重回放用）。"""
        if conn is None:
            with self.transaction() as owned:
                return self.update_message_payload(session_id, client_msg_id, payload, conn=owned)
        cursor = conn.execute(
            "UPDATE messages SET payload = ? WHERE session_id = ? AND client_msg_id = ?",
            (_dump(payload), session_id, client_msg_id),
        )
        return cursor.rowcount == 1

    def list_messages(self, session_id: str) -> list[dict]:
        rows = self._q(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY seq ASC", (session_id,)
        ).fetchall()
        result = []
        for row in rows:
            record = dict(row)
            record["payload"] = _load(record.get("payload"))
            result.append(record)
        return result

    def list_messages_for_target(self, session_id: str, target_id: str,
                                 limit: int | None = None) -> list[dict]:
        """G4-T1：按目标读消息（原 seq 升序；取最近 N 条先过滤后倒序限 N 再恢复）。"""
        base = ("SELECT * FROM messages WHERE session_id = ? AND target_id = ?")
        if limit is not None and limit > 0:
            rows = self._q(
                base + " ORDER BY seq DESC LIMIT ?", (session_id, target_id, int(limit))
            ).fetchall()
            rows = list(reversed(rows))
        else:
            rows = self._q(base + " ORDER BY seq ASC", (session_id, target_id)).fetchall()
        result = []
        for row in rows:
            record = dict(row)
            record["payload"] = _load(record.get("payload"))
            result.append(record)
        return result

    def latest_snapshot_for_target(self, session_id: str, target_id: str) -> dict | None:
        """G4-T1：目标最近快照——快照经同 session 请求确认目标（不信任 JSON 内字段）。"""
        row = self._q(
            "SELECT m.request_id AS rid, m.snapshot_json, m.created_at"
            " FROM memory_snapshots m"
            " JOIN design_requests d ON d.request_id = m.request_id AND d.session_id = m.session_id"
            " WHERE m.session_id = ? AND d.target_id = ?"
            " ORDER BY m.created_at DESC LIMIT 1",
            (session_id, target_id),
        ).fetchone()
        if not row:
            return None
        snapshot = _load(row["snapshot_json"]) or {}
        snapshot["requestId"] = row["rid"]
        return snapshot

    def find_processing_request(self, session_id: str) -> dict | None:
        """G4-T2：父 session 下任一 PROCESSING 请求（租约有效性由调用方判定）。"""
        row = self._q(
            "SELECT * FROM design_requests WHERE session_id = ? AND status = 'PROCESSING'"
            " ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["conditions"] = _load(record.pop("conditions_json")) or {}
        record["result"] = _load(record.pop("result_json"))
        return record

    def active_request_for_target(self, session_id: str, target_id: str) -> dict | None:
        """G4-T1：该目标当前未终结请求（PROCESSING / WAITING_CLARIFICATION）。"""
        row = self._q(
            "SELECT * FROM design_requests WHERE session_id = ? AND target_id = ?"
            " AND status IN ('PROCESSING', 'WAITING_CLARIFICATION')"
            " ORDER BY created_at DESC LIMIT 1",
            (session_id, target_id),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["conditions"] = _load(record.pop("conditions_json")) or {}
        record["result"] = _load(record.pop("result_json"))
        return record

    # ---------- 请求现场 ----------

    def insert_request(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_request(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO design_requests (request_id, session_id, report_id, mode, target_id,"
            " base_version, status, original_msg_id, original_text, conditions_json, question_id,"
            " question_text, execution_no, execution_token, lease_expires_at, result_json,"
            " failure_reason, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["request_id"], record["session_id"], record["report_id"], record["mode"],
                record["target_id"], record["base_version"], record["status"], record["original_msg_id"],
                record["original_text"], _dump(record.get("conditions")) or "{}",
                record.get("question_id"), record.get("question_text"),
                record.get("execution_no", 0), record.get("execution_token", ""),
                record.get("lease_expires_at"), _dump(record.get("result")),
                record.get("failure_reason"), record["created_at"], record["updated_at"],
            ),
        )

    def get_request(self, request_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM design_requests WHERE request_id = ?", (request_id,)
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["conditions"] = _load(record.pop("conditions_json")) or {}
        record["result"] = _load(record.pop("result_json"))
        return record

    def active_request_for_session(self, session_id: str) -> dict | None:
        """会话中最新一个未终结的请求（PROCESSING / WAITING_CLARIFICATION）。"""
        row = self._q(
            "SELECT * FROM design_requests WHERE session_id = ?"
            " AND status IN ('PROCESSING', 'WAITING_CLARIFICATION')"
            " ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["conditions"] = _load(record.pop("conditions_json")) or {}
        record["result"] = _load(record.pop("result_json"))
        return record

    def update_request(self, request_id: str, fields: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.update_request(request_id, fields, conn=owned)
                return
        assignments, values = [], []
        mapping = {
            "status": "status", "conditions": "conditions_json", "question_id": "question_id",
            "question_text": "question_text", "execution_no": "execution_no",
            "execution_token": "execution_token", "lease_expires_at": "lease_expires_at",
            "result": "result_json", "failure_reason": "failure_reason", "updated_at": "updated_at",
        }
        for key, column in mapping.items():
            if key not in fields:
                continue
            value = fields[key]
            if key in {"conditions", "result"}:
                value = _dump(value)
            assignments.append(f"{column} = ?")
            values.append(value)
        if not assignments:
            return
        values.append(request_id)
        conn.execute(
            f"UPDATE design_requests SET {', '.join(assignments)} WHERE request_id = ?", values
        )

    def processing_requests(self) -> list[dict]:
        rows = self._q(
            "SELECT * FROM design_requests WHERE status = 'PROCESSING'"
        ).fetchall()
        result = []
        for row in rows:
            record = dict(row)
            record["conditions"] = _load(record.pop("conditions_json")) or {}
            record["result"] = _load(record.pop("result_json"))
            result.append(record)
        return result

    # ---------- 草案 ----------

    def get_proposal(self, proposal_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM proposals WHERE proposal_id = ?", (proposal_id,)
        ).fetchone()
        return dict(row) if row else None

    def current_proposal(self, session_id: str, mode: str) -> dict | None:
        row = self._q(
            "SELECT * FROM proposals WHERE session_id = ? AND mode = ?"
            " AND status = 'WAITING_CONFIRMATION' ORDER BY updated_at DESC LIMIT 1",
            (session_id, mode),
        ).fetchone()
        return dict(row) if row else None

    def proposal_waiting_for_target(self, session_id: str, mode: str, target_id: str) -> dict | None:
        """当前仍可续修的草案（等待确认）；终态草案不参与续修。"""
        row = self._q(
            "SELECT * FROM proposals WHERE session_id = ? AND mode = ? AND target_id = ?"
            " AND status = 'WAITING_CONFIRMATION' ORDER BY updated_at DESC LIMIT 1",
            (session_id, mode, target_id),
        ).fetchone()
        return dict(row) if row else None

    def create_proposal(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.create_proposal(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO proposals (proposal_id, session_id, report_id, mode, target_id,"
            " base_version, current_revision, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["proposal_id"], record["session_id"], record["report_id"], record["mode"],
                record["target_id"], record["base_version"], record.get("current_revision", 0),
                record.get("status", "WAITING_CONFIRMATION"), record["created_at"], record["updated_at"],
            ),
        )

    def publish_revision(
        self,
        proposal_id: str,
        expected_revision: int,
        expected_status: str,
        new_revision: int,
        updated_at: str,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        """原子发布新修订：核对预期修订号与状态后才推进（条件更新）。"""
        if conn is None:
            with self.transaction() as owned:
                return self.publish_revision(
                    proposal_id, expected_revision, expected_status, new_revision, updated_at, conn=owned
                )
        cursor = conn.execute(
            "UPDATE proposals SET current_revision = ?, status = 'WAITING_CONFIRMATION', updated_at = ?"
            " WHERE proposal_id = ? AND current_revision = ? AND status = ?",
            (new_revision, updated_at, proposal_id, expected_revision, expected_status),
        )
        return cursor.rowcount == 1

    def update_proposal(
        self, proposal_id: str, fields: dict, conn: sqlite3.Connection | None = None
    ) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.update_proposal(proposal_id, fields, conn=owned)
                return
        assignments, values = [], []
        for key, column in {
            "status": "status", "current_revision": "current_revision", "updated_at": "updated_at",
            "base_version": "base_version",
        }.items():
            if key in fields:
                assignments.append(f"{column} = ?")
                values.append(fields[key])
        if not assignments:
            return
        values.append(proposal_id)
        conn.execute(
            f"UPDATE proposals SET {', '.join(assignments)} WHERE proposal_id = ?", values
        )

    def insert_revision(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_revision(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO proposal_revisions (proposal_id, revision, reply, summary, component_after,"
            " diff_json, warnings_json, supply_id, request_id, status, created_at,"
            " trial_receipt_json, preview_payload_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["proposal_id"], record["revision"], record.get("reply", ""),
                record.get("summary", ""), _dump(record["component_after"]),
                _dump(record.get("diff")) or "[]", _dump(record.get("warnings")) or "[]",
                record.get("supply_id"), record.get("request_id"),
                record.get("status", "WAITING_CONFIRMATION"),
                record["created_at"],
                _dump(record.get("trial_receipt")),
                _dump(record.get("preview_payload")),
            ),
        )

    def get_revision(self, proposal_id: str, revision: int) -> dict | None:
        row = self._q(
            "SELECT * FROM proposal_revisions WHERE proposal_id = ? AND revision = ?",
            (proposal_id, revision),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["component_after"] = _load(record.get("component_after"))
        record["diff"] = _load(record.get("diff_json")) or []
        record["warnings"] = _load(record.get("warnings_json")) or []
        record["trial_receipt"] = _load(record.get("trial_receipt_json"))
        record["preview_payload"] = _load(record.get("preview_payload_json"))
        record.pop("diff_json"), record.pop("warnings_json")
        record.pop("trial_receipt_json", None), record.pop("preview_payload_json", None)
        return record

    def update_revision_meta(
        self, proposal_id: str, revision: int, *, trial_receipt: dict | None,
        preview_payload: dict | None, supply_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """§3.6/D2 存量草案补凭据：同一事务更新凭据+载荷+supply_id 引用。"""
        if conn is None:
            with self.transaction() as owned:
                self.update_revision_meta(proposal_id, revision, trial_receipt=trial_receipt,
                                          preview_payload=preview_payload,
                                          supply_id=supply_id, conn=owned)
                return
        sets, vals = [], []
        if trial_receipt is not None:
            sets.append("trial_receipt_json = ?"); vals.append(_dump(trial_receipt))
        if preview_payload is not None:
            sets.append("preview_payload_json = ?"); vals.append(_dump(preview_payload))
        if supply_id is not None:
            sets.append("supply_id = ?"); vals.append(supply_id)
        if not sets:
            return
        vals.extend([proposal_id, revision])
        conn.execute(
            f"UPDATE proposal_revisions SET {', '.join(sets)}"
            f" WHERE proposal_id = ? AND revision = ?", vals,
        )

    # ---------- §3.6 版本-组件-预览凭据关联（不可变） ----------

    def record_version_preview(self, record: dict, conn: sqlite3.Connection | None = None) -> bool:
        """写入 (reportId, version, targetId) 关联；同键已存在时忽略（不可变）。"""
        if conn is None:
            with self.transaction() as owned:
                return self.record_version_preview(record, conn=owned)
        cursor = conn.execute(
            "INSERT OR IGNORE INTO version_component_previews"
            " (report_id, version, target_id, proposal_id, revision, supply_id,"
            "  component_hash, context_hash, preview_payload_json, proof_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["report_id"], int(record["version"]), record["target_id"],
                record["proposal_id"], int(record["revision"]), record.get("supply_id"),
                record.get("component_hash"), record.get("context_hash"),
                _dump(record.get("preview_payload")), _dump(record.get("proof")),
                record["created_at"],
            ),
        )
        return cursor.rowcount == 1

    def get_version_preview(self, report_id: str, version: int, target_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM version_component_previews"
            " WHERE report_id = ? AND version = ? AND target_id = ?",
            (report_id, int(version), target_id),
        ).fetchone()
        if not row:
            return None
        return self._version_preview_row(row)

    def latest_version_preview_at_or_before(self, report_id: str, target_id: str,
                                            version: int,
                                            component_hash: str | None = None) -> dict | None:
        """A4.3：目标在 ≤version 的最近凭据关联（其他组件未变时继承）。

        复审第九轮（C）：给出 ``component_hash`` 时优先返回**内容相同**的最新
        关联（恢复旧设计后按恢复来源版本核对供数）；仅当最新关联没有哈希
        （旧数据）才回退，哈希不同一律不继承，避免恢复旧图读到较新数据。
        """
        if component_hash:
            row = self._q(
                "SELECT * FROM version_component_previews"
                " WHERE report_id = ? AND target_id = ? AND version <= ?"
                " AND component_hash = ?"
                " ORDER BY version DESC LIMIT 1",
                (report_id, target_id, int(version), component_hash),
            ).fetchone()
            if row:
                return self._version_preview_row(row)
        row = self._q(
            "SELECT * FROM version_component_previews"
            " WHERE report_id = ? AND target_id = ? AND version <= ?"
            " ORDER BY version DESC LIMIT 1",
            (report_id, target_id, int(version)),
        ).fetchone()
        if not row:
            return None
        record = self._version_preview_row(row)
        if component_hash and record.get("component_hash"):
            # 有哈希但与当前内容不一致：不继承（恢复场景必须按来源版本）。
            return None
        return record

    def list_version_previews_at_or_before(self, report_id: str,
                                           version: int) -> list[dict]:
        """目标全部 ≤version 的关联（按版本倒序；哈希感知选择在服务层做）。"""
        rows = self._q(
            "SELECT * FROM version_component_previews"
            " WHERE report_id = ? AND version <= ? ORDER BY version DESC, target_id ASC",
            (report_id, int(version)),
        ).fetchall()
        return [self._version_preview_row(row) for row in rows]

    def latest_version_previews_per_target(self, report_id: str, version: int) -> list[dict]:
        """每个目标 ≤version 的最近关联（appliedPreviews 继承语义）。"""
        rows = self._q(
            "SELECT vcp.* FROM version_component_previews vcp"
            " JOIN (SELECT target_id, MAX(version) AS mv FROM version_component_previews"
            "       WHERE report_id = ? AND version <= ? GROUP BY target_id) latest"
            " ON vcp.report_id = ? AND vcp.target_id = latest.target_id AND vcp.version = latest.mv"
            " ORDER BY vcp.target_id ASC",
            (report_id, int(version), report_id),
        ).fetchall()
        return [self._version_preview_row(row) for row in rows]

    def list_version_previews(self, report_id: str, version: int) -> list[dict]:
        rows = self._q(
            "SELECT * FROM version_component_previews WHERE report_id = ? AND version = ?"
            " ORDER BY target_id ASC",
            (report_id, int(version)),
        ).fetchall()
        return [self._version_preview_row(row) for row in rows]

    # ---------- 关卡 E：发布快照与模拟运行 ----------

    def count_publications(self, report_id: str,
                           conn: sqlite3.Connection | None = None) -> int:
        """三次复审 R23：发布编号在**同一写事务内**读取，保证两连接并发发布编号可区分。"""
        if conn is None:
            with self.transaction() as owned:
                return self.count_publications(report_id, conn=owned)
        row = conn.execute("SELECT COUNT(*) AS c FROM publication_snapshots WHERE report_id = ?",
                           (report_id,)).fetchone()
        return int(row["c"] if row else 0)

    def insert_publication(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_publication(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO publication_snapshots (publication_id, report_id, label, design_version,"
            " comment, author, snapshot_json, sample_mode, active, enabled, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (record["publication_id"], record["report_id"], record["label"],
             int(record["design_version"]), record.get("comment"), record.get("author"),
             _dump(record["snapshot"]), 1 if record.get("sample_mode") else 0,
             1 if record.get("active") else 0, 1 if record.get("enabled") else 0,
             record["created_at"]))

    def list_publications(self, report_id: str) -> list[dict]:
        rows = self._q(
            "SELECT * FROM publication_snapshots WHERE report_id = ? ORDER BY created_at ASC",
            (report_id,),
        ).fetchall()
        out = []
        for row in rows:
            record = dict(row)
            record["snapshot"] = _load(record.get("snapshot_json"))
            record.pop("snapshot_json", None)
            out.append(record)
        return out

    def get_publication(self, publication_id: str, *,
                        conn: sqlite3.Connection | None = None) -> dict | None:
        query = conn.execute if conn is not None else self._q
        row = query("SELECT * FROM publication_snapshots WHERE publication_id = ?",
                    (publication_id,)).fetchone()
        if not row:
            return None
        record = dict(row)
        record["snapshot"] = _load(record.get("snapshot_json"))
        record.pop("snapshot_json", None)
        return record

    def activate_publication(self, report_id: str, publication_id: str,
                             enabled: bool, now: str,
                             conn: sqlite3.Connection | None = None) -> bool:
        if conn is None:
            with self.transaction() as owned:
                return self.activate_publication(report_id, publication_id, enabled, now, conn=owned)
        conn.execute("UPDATE publication_snapshots SET active = 0 WHERE report_id = ?", (report_id,))
        cursor = conn.execute(
            "UPDATE publication_snapshots SET active = 1, enabled = ?"
            " WHERE publication_id = ? AND report_id = ?",
            (1 if enabled else 0, publication_id, report_id))
        return cursor.rowcount == 1

    def set_publication_enabled(self, publication_id: str, enabled: bool, now: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE publication_snapshots SET enabled = ? WHERE publication_id = ?",
                         (1 if enabled else 0, publication_id))

    def active_publication(self, report_id: str, *,
                           conn: sqlite3.Connection | None = None) -> dict | None:
        query = conn.execute if conn is not None else self._q
        row = query(
            "SELECT * FROM publication_snapshots WHERE report_id = ? AND active = 1"
            " ORDER BY created_at DESC LIMIT 1", (report_id,)).fetchone()
        if not row:
            return None
        record = dict(row)
        record["snapshot"] = _load(record.get("snapshot_json"))
        record.pop("snapshot_json", None)
        return record

    def insert_simulation_run(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_simulation_run(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO simulation_runs (run_id, snapshot_id, report_id, status,"
            " result_json, error, trigger_mode, created_at, finished_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (record["run_id"], record["snapshot_id"], record["report_id"],
             record["status"], _dump(record.get("result")), record.get("error"),
             record.get("trigger_mode", "manual"), record["created_at"],
             record.get("finished_at")))

    def update_simulation_run(self, run_id: str, *, status: str,
                              result: dict | None = None, error: str | None = None,
                              finished_at: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE simulation_runs SET status = ?, result_json = ?, error = ?, finished_at = ?"
                " WHERE run_id = ?",
                (status, _dump(result), error, finished_at, run_id))

    def get_simulation_run(self, run_id: str) -> dict | None:
        row = self._q("SELECT * FROM simulation_runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        record = dict(row)
        record["result"] = _load(record.get("result_json"))
        record.pop("result_json", None)
        return record

    def list_simulation_runs(self, report_id: str) -> list[dict]:
        # 三次复审 R27：发布号/设计版按 run.snapshot_id 关联的**历史发布**补齐
        # （LEFT JOIN，缺失留 None 占位），禁止拿当前设计版填旧运行。
        rows = self._q(
            "SELECT sr.run_id, sr.snapshot_id, sr.report_id, sr.status, sr.error,"
            " sr.trigger_mode, sr.created_at, sr.finished_at,"
            " p.label AS label, p.design_version AS design_version"
            " FROM simulation_runs sr"
            " LEFT JOIN publication_snapshots p ON p.publication_id = sr.snapshot_id"
            " WHERE sr.report_id = ? ORDER BY sr.created_at DESC", (report_id,)).fetchall()
        return [dict(row) for row in rows]

    def list_requests_for_report(self, report_id: str) -> list[dict]:
        rows = self._q(
            "SELECT * FROM design_requests WHERE report_id = ? ORDER BY created_at DESC",
            (report_id,)).fetchall()
        return [dict(row) for row in rows]

    def set_request_stop_requested(self, request_id: str, now: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE design_requests SET stop_requested = 1, updated_at = ?"
                         " WHERE request_id = ?", (now, request_id))

    def get_request_stop_requested(self, request_id: str) -> bool:
        row = self._q("SELECT stop_requested FROM design_requests WHERE request_id = ?",
                      (request_id,)).fetchone()
        return bool(row and row["stop_requested"])

    def _version_preview_row(self, row: sqlite3.Row) -> dict:
        record = dict(row)
        record["preview_payload"] = _load(record.get("preview_payload_json"))
        record["proof"] = _load(record.get("proof_json"))
        record.pop("preview_payload_json", None)
        record.pop("proof_json", None)
        return record

    # ---------- 应用回执 ----------

    def get_receipt(self, idempotency_key: str) -> dict | None:
        row = self._q(
            "SELECT * FROM apply_receipts WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["receipt"] = _load(record.get("receipt_json"))
        return record

    def insert_receipt(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_receipt(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO apply_receipts (idempotency_key, report_id, proposal_id, revision,"
            " base_version, content_hash, result_version, changed, receipt_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["idempotency_key"], record["report_id"], record["proposal_id"],
                record["revision"], record["base_version"], record["content_hash"],
                record["result_version"], 1 if record["changed"] else 0,
                _dump(record["receipt"]), record["created_at"],
            ),
        )

    def receipt_for_proposal(self, proposal_id: str, revision: int) -> dict | None:
        row = self._q(
            "SELECT * FROM apply_receipts WHERE proposal_id = ? AND revision = ?"
            " ORDER BY created_at ASC LIMIT 1",
            (proposal_id, revision),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["receipt"] = _load(record.get("receipt_json"))
        return record

    def latest_apply_receipt_for_target(self, session_id: str, target_id: str) -> dict | None:
        """该会话内某目标最近一次成功应用的回执（含产出修订的请求 id）。"""
        row = self._q(
            "SELECT ar.result_version, pr.request_id, ar.created_at"
            " FROM apply_receipts ar"
            " JOIN proposals p ON p.proposal_id = ar.proposal_id"
            " LEFT JOIN proposal_revisions pr"
            "   ON pr.proposal_id = ar.proposal_id AND pr.revision = ar.revision"
            " WHERE p.session_id = ? AND p.target_id = ? AND ar.changed = 1"
            " ORDER BY ar.rowid DESC LIMIT 1",
            (session_id, target_id),
        ).fetchone()
        return dict(row) if row else None

    # ---------- 模拟供数 ----------

    def insert_supply(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_supply(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO supply_records (supply_id, report_id, target_id, proposal_id, revision,"
            " result_version, window_json, signatures_json, results_json, data_identity,"
            " generator_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["supply_id"], record["report_id"], record["target_id"],
                record.get("proposal_id"), record.get("revision"), record.get("result_version"),
                _dump(record["window"]), _dump(record["signatures"]), _dump(record["results"]),
                record["data_identity"], record["generator_version"], record["created_at"],
            ),
        )

    def get_supply(self, supply_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM supply_records WHERE supply_id = ?", (supply_id,)
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["window"] = _load(record.get("window_json")) or {}
        record["signatures"] = _load(record.get("signatures_json")) or []
        record["results"] = _load(record.get("results_json")) or {}
        record.pop("window_json"), record.pop("signatures_json"), record.pop("results_json")
        return record

    def link_supply_to_version(
        self, supply_id: str, result_version: int, conn: sqlite3.Connection | None = None
    ) -> None:
        """应用时把既有供数记录关联到结果设计版本（同一数据身份原地关联）。"""
        if conn is None:
            with self.transaction() as owned:
                self.link_supply_to_version(supply_id, result_version, conn=owned)
                return
        conn.execute(
            "UPDATE supply_records SET result_version = ? WHERE supply_id = ?",
            (result_version, supply_id),
        )

    def supply_for_target_version(self, report_id: str, target_id: str, result_version: int) -> dict | None:
        row = self._q(
            "SELECT * FROM supply_records WHERE report_id = ? AND target_id = ? AND result_version = ?"
            " ORDER BY rowid DESC LIMIT 1",
            (report_id, target_id, result_version),
        ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["window"] = _load(record.get("window_json")) or {}
        record["signatures"] = _load(record.get("signatures_json")) or []
        record["results"] = _load(record.get("results_json")) or {}
        record.pop("window_json"), record.pop("signatures_json"), record.pop("results_json")
        return record

    def supply_by_identity(self, target_id: str, signatures: list[dict],
                           report_id: str | None = None) -> dict | None:
        """按槽位签名（不含定义版本）找可复用的供数记录。

        作用域限定在本报表内：不同报表即使槽位签名相同，也各自持有供数
        记录，避免应用时原地关联 result_version 相互覆盖。
        """
        import hashlib

        wanted = _dump(signatures)
        digest = hashlib.sha256(wanted.encode("utf-8")).hexdigest() if wanted else ""
        sql = "SELECT * FROM supply_records WHERE target_id = ?"
        params: list = [target_id]
        if report_id is not None:
            sql += " AND report_id = ?"
            params.append(report_id)
        sql += " ORDER BY rowid DESC LIMIT 200"
        rows = self._q(sql, tuple(params))
        for row in rows:
            sigs = _load(row["signatures_json"]) or []
            candidate = _dump(sigs)
            if candidate and hashlib.sha256(candidate.encode("utf-8")).hexdigest() == digest:
                record = dict(row)
                record["window"] = _load(record.get("window_json")) or {}
                record["signatures"] = sigs
                record["results"] = _load(record.get("results_json")) or {}
                record.pop("window_json"), record.pop("signatures_json"), record.pop("results_json")
                return record
        return None

    # ---------- 工作记忆快照 ----------

    def save_snapshot(
        self, session_id: str, request_id: str, snapshot: dict, now: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.save_snapshot(session_id, request_id, snapshot, now, conn=owned)
                return
        conn.execute(
            "INSERT INTO memory_snapshots (session_id, request_id, snapshot_json, created_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT (session_id, request_id) DO UPDATE SET"
            " snapshot_json = excluded.snapshot_json, created_at = excluded.created_at",
            (session_id, request_id, _dump(snapshot), now),
        )

    def load_snapshot(self, session_id: str, request_id: str) -> dict | None:
        row = self._q(
            "SELECT snapshot_json FROM memory_snapshots WHERE session_id = ? AND request_id = ?",
            (session_id, request_id),
        ).fetchone()
        return _load(row["snapshot_json"]) if row else None

    def latest_snapshot_for_session(self, session_id: str) -> dict | None:
        row = self._q(
            "SELECT request_id, snapshot_json, created_at FROM memory_snapshots"
            " WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if not row:
            return None
        snapshot = _load(row["snapshot_json"]) or {}
        snapshot["requestId"] = row["request_id"]
        return snapshot

    # ---------- R1：本地报表导入映射 ----------

    def get_import(self, user_id: str, import_key: str) -> dict | None:
        row = self._q(
            "SELECT * FROM report_imports WHERE user_id = ? AND import_key = ?",
            (user_id, import_key),
        ).fetchone()
        return dict(row) if row else None

    def insert_import(
        self, user_id: str, import_key: str, report_id: str, definition_hash: str, now: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_import(user_id, import_key, report_id, definition_hash, now, conn=owned)
                return
        conn.execute(
            "INSERT INTO report_imports (user_id, import_key, report_id, definition_hash, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (user_id, import_key, report_id, definition_hash, now),
        )

    def list_imports(self, user_id: str) -> list[dict]:
        rows = self._q(
            "SELECT * FROM report_imports WHERE user_id = ?", (user_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    # ---------- R3：追踪运行与事件 ----------

    def insert_trace_run(self, record: dict, conn: sqlite3.Connection | None = None) -> None:
        if conn is None:
            with self.transaction() as owned:
                self.insert_trace_run(record, conn=owned)
                return
        conn.execute(
            "INSERT INTO trace_runs (trace_id, user_id, operation, report_id, session_id,"
            " target_id, client_message_id, request_id, status, error_code, error_message,"
            " summary, source_trace_id, started_at, finished_at, elapsed_ms)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["trace_id"], record["user_id"], record["operation"],
                record.get("report_id"), record.get("session_id"), record.get("target_id"),
                record.get("client_message_id"), record.get("request_id"),
                record.get("status", "running"), record.get("error_code"),
                record.get("error_message"), record.get("summary"),
                record.get("source_trace_id"), record["started_at"],
                record.get("finished_at"), record.get("elapsed_ms"),
            ),
        )

    def update_trace_run(self, trace_id: str, fields: dict) -> None:
        assignments, values = [], []
        for key, column in {
            "status": "status", "error_code": "error_code", "error_message": "error_message",
            "summary": "summary", "finished_at": "finished_at", "elapsed_ms": "elapsed_ms",
            "request_id": "request_id", "session_id": "session_id", "report_id": "report_id",
            "target_id": "target_id", "client_message_id": "client_message_id",
        }.items():
            if key in fields:
                assignments.append(f"{column} = ?")
                values.append(fields[key])
        if not assignments:
            return
        values.append(trace_id)
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE trace_runs SET {', '.join(assignments)} WHERE trace_id = ?", values
            )

    def get_trace_run(self, trace_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM trace_runs WHERE trace_id = ?", (trace_id,)
        ).fetchone()
        return dict(row) if row else None

    def list_trace_runs(self, limit: int = 50) -> list[dict]:
        """A（20261225）：按时间列出 trace run（决策证据读回用，只读）。"""
        rows = self._q(
            "SELECT * FROM trace_runs ORDER BY started_at DESC, trace_id LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    def list_failed_traces(self, report_id: str, user: str, limit: int) -> list[dict]:
        rows = self._q(
            "SELECT trace_id, finished_at FROM trace_runs"
            " WHERE report_id = ? AND user_id = ? AND status = 'failed'"
            " ORDER BY finished_at DESC, trace_id DESC LIMIT ?",
            (report_id, user, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def find_trace_run_by_request(self, request_id: str) -> dict | None:
        row = self._q(
            "SELECT * FROM trace_runs WHERE request_id = ? ORDER BY started_at DESC LIMIT 1",
            (request_id,),
        ).fetchone()
        return dict(row) if row else None

    def insert_trace_event(self, record: dict) -> None:
        """事件按 (traceId, seq) 唯一；观察写入失败由调用方降级处理。"""
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO trace_events (trace_id, seq, stage, status, summary, duration_ms,"
                " error_code, error_message, created_at, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record["trace_id"], record["seq"], record["stage"],
                    record.get("status", "ok"), record.get("summary"),
                    record.get("duration_ms"), record.get("error_code"),
                    record.get("error_message"), record["created_at"],
                    _dump(record.get("meta")),
                ),
            )

    def list_trace_events(self, trace_id: str, after_seq: int = 0, limit: int = 100) -> list[dict]:
        rows = self._q(
            "SELECT * FROM trace_events WHERE trace_id = ? AND seq > ?"
            " ORDER BY seq ASC LIMIT ?",
            (trace_id, after_seq, max(1, min(int(limit), 200))),
        ).fetchall()
        result = []
        for row in rows:
            record = dict(row)
            record["meta"] = _load(record.get("meta_json"))
            record.pop("meta_json", None)
            result.append(record)
        return result

    # ---------- R5：请求中断（断流收尾） ----------

    def interrupt_request(self, request_id: str, now: str, execution_token: str = "") -> bool:
        """条件更新：仅当请求仍在 PROCESSING（且令牌匹配）时标记 INTERRUPTED。"""
        with self.transaction() as conn:
            sql = ("UPDATE design_requests SET status = 'INTERRUPTED', execution_token = '',"
                   " lease_expires_at = NULL, failure_reason = ?, updated_at = ?"
                   " WHERE request_id = ? AND status = 'PROCESSING'")
            params: list = ["流式连接断开，执行已取消（可重新生成）", now, request_id]
            if execution_token:
                sql += " AND execution_token = ?"
                params.append(execution_token)
            cursor = conn.execute(sql, params)
            return cursor.rowcount == 1


class VersionConflict(RuntimeError):
    """乐观锁冲突：期望版本与当前版本不一致。"""

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(f"版本不一致：期望 v{expected}，当前 v{actual}")
        self.expected = expected
        self.actual = actual


class RowVersionConflict(VersionConflict):
    """M02：rowVersion（指针/锁定并发令牌）不一致。"""

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(expected, actual)
        self.field = "rowVersion"


class ReportStateConflict(RuntimeError):
    """M01：草稿状态冲突（如 CONFIRMED 下首次保存）。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = "REPORT_STATE_CONFLICT"
