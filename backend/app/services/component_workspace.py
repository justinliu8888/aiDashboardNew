"""权威工作区：报表定义、版本与一致读回。

借鉴旧 ``session_fact_service`` 的"绑定草稿以工作区一次一致读取为准"
与 ``draft_workspace`` 的乐观锁版本比较思路，按新版单组件模型适配。
"""
from __future__ import annotations

import asyncio
import json

from typing import Any

from app.storage.sqlite_store import (
    ReportStateConflict,
    RowVersionConflict,
    Store,
    VersionConflict,
)
from app.services import clock, display_requirements
from app.services.component_contract import (
    apply_binding_cleanup,
    normalize_component,
    plan_binding_cleanup,
    validate_full_definition,
)
from app.services.simulated_data import apply_supply_to_component
from app.services.trial_service import canonical_sha256


def g5_receipt_binding(receipt: dict) -> str:
    """发布时写入请求快照；补渲染可替换渲染结果，但不可改变验收范围。"""
    proof = receipt.get("proof") or {}
    return canonical_sha256({
        **{key: receipt.get(key) for key in (
            "trialId", "trialRevision", "requirementsVersion", "requirementsDigest",
            "displayPlanIdentity", "supplyIdentity", "reviewProof")},
        "proof": {key: proof.get(key) for key in (
            "componentHash", "supplyHash", "contextHash", "previewPayloadHash")}
        | ({"exampleProvenanceHash": proof["exampleProvenanceHash"]}
           if proof.get("exampleProvenanceHash") else {}),
    })


class WorkspaceService:
    """报表定义的权威读写。所有组件事实以此处为准。"""

    def __init__(self, store: Store) -> None:
        self.store = store

    # ---------- 读 ----------

    def get_report(self, report_id: str, user: str | None = None) -> dict:
        record = self.store.get_report(report_id)
        if record is None:
            raise ReportNotFound(report_id)
        if user and record["owner"] != user:
            raise ReportForbidden(report_id)
        return record

    def read_current(self, report_id: str, user: str | None = None) -> dict:
        """一致读取当前版本与定义（M02：先读指针，再按**同一版本**取定义，
        禁止“旧 revision + 新 definition”混读）。"""
        record = self.get_report(report_id, user)
        current = int(record["current_version"])
        revision_row = self.store.get_design_revision(report_id, current) or {}
        definition = revision_row.get("definition")
        return {
            "reportId": record["report_id"],
            "name": record["name"],
            "owner": record["owner"],
            "version": current,
            "rowVersion": int(record.get("row_version") or 1),
            "confirmed": bool(record["confirmed"]),
            "settings": revision_row.get("settings"),
            "schemaVersion": int(revision_row.get("schema_version") or 1),
            "template": definition or {},
        }

    def read_target(self, report_id: str, target_id: str, user: str | None = None) -> dict:
        """读取目标组件当前权威定义（不存在即明确失败，不默认放行）。"""
        state = self.read_current(report_id, user)
        template = state["template"] or {}
        sections = template.get("sections") or []
        component = next((c for c in sections if c.get("id") == target_id), None)
        if component is None:
            raise TargetNotFound(report_id, target_id)
        state["target"] = normalize_component(component)
        return state

    # ---------- M01/M02：统一保存（人工/恢复/应用共用同一写入实现） ----------

    def save_draft(
        self,
        report_id: str,
        *,
        actor: str,
        expected_revision: int,
        expected_row_version: int,
        definition: dict | None,
        settings: dict | None = None,
        request_id: str | None = None,
        request_hash: str | None = None,
        change_comment: str = "",
        source: str = "manual",
        schema_version: int | None = None,
        restore_of_revision: int | None = None,
        source_proposal_id: str | None = None,
        binding_cleanup: dict | None = None,
        settings_provided: bool | None = None,
        legacy_request: bool = False,
    ) -> dict:
        """统一保存（20261216 任务书 §3.3 顺序，不可交换）。

        1. 身份与当前权限；2. 回执优先（同键同内容原回执/异内容冲突）；
        3. 首次请求的 revision/rowVersion/state 检查；4. 完整结构校验；
        5. 规范化判等（同内容无供数变化不增版；显式恢复同内容也增版）；
        6. 短事务：再查回执/权威状态 → 升版+依赖投影+回执同事务提交。
        """
        if not actor or not str(actor).strip():
            raise ActorRequired()
        record = self.get_report(report_id, actor)  # 当前权限
        operation = "design.restore" if restore_of_revision is not None else "design.save"
        resource_key = f"{report_id}:{restore_of_revision}" if restore_of_revision is not None \
            else report_id
        provided = settings is not None if settings_provided is None else settings_provided
        # Only the legacy adapter's synthesized CAS token is excluded.
        fingerprint = {
            "expectedRevision": int(expected_revision),
            "settingsProvided": provided,
            "settings": settings,
            "definition": definition,
            "restoreOfRevision": restore_of_revision,
            "changeComment": change_comment,
            "bindingCleanup": binding_cleanup,
        }
        if not legacy_request:
            fingerprint["expectedRowVersion"] = int(expected_row_version)
        request_hash = request_hash or canonical_sha256(fingerprint)

        # ---- 2. 回执优先于首次提交条件 ----
        if request_id:
            receipt = self.store.get_write_receipt(actor, operation, resource_key, request_id)
            if receipt is not None:
                if receipt["request_hash"] != request_hash:
                    raise IdempotencyConflict(
                        "同一 requestId 已绑定其他请求内容，拒绝重复使用")
                result = dict(receipt["result"] or {})
                result["replayed"] = True
                return result

        # ---- 3. 首次请求的版本/令牌/状态检查 ----
        # 并发特例（任务书 §3.3）：外层回执未命中后另一相同请求可能已提交——
        # 返回冲突前先做受保护的回执核对，命中同键同内容则返回原回执。
        current = int(record["current_version"])
        row_version = int(record.get("row_version") or 1)
        stale = (expected_revision != current or expected_row_version != row_version
                 or bool(record["confirmed"]))
        if stale and request_id:
            racing = self.store.get_write_receipt(actor, operation, resource_key, request_id)
            if racing is not None and racing["request_hash"] == request_hash:
                result = dict(racing["result"] or {})
                result["replayed"] = True
                return result
        if expected_revision != current:
            raise VersionConflict(expected=int(expected_revision), actual=current)
        if expected_row_version != row_version:
            raise RowVersionConflict(expected=int(expected_row_version),
                                     actual=row_version)
        if bool(record["confirmed"]):
            raise ReportStateConflict("当前模板已确认锁定，首次保存被拒绝；请先解锁")

        # ---- 恢复来源校验（先于结构校验：来源不存在拒绝，不信任客户端内容）----
        carried_previews: list[dict] = []
        if restore_of_revision is not None:
            source_revision = self.store.get_design_revision(report_id, int(restore_of_revision))
            if source_revision is None:
                raise SourceRevisionNotFound(report_id, int(restore_of_revision))
            if (definition is not None and definition != source_revision.get("definition")) \
                    or (provided and settings != source_revision.get("settings")):
                issue = {"severity": "ERROR", "path": "definition", "code": "REPORT_SCHEMA_INVALID",
                         "message": "恢复内容与服务端来源修订不一致"}
                raise SchemaInvalid([issue], [issue])
            definition = source_revision.get("definition") or {}
            settings = source_revision.get("settings")
            schema_version = int(source_revision.get("schema_version") or 1)
            # A3（20261217 补修）：统一保存的恢复分支同样按来源版本解析**当时
            # 有效**（直接写入+继承）的供数关联，并与升版同一事务落库。
            carried_previews = self._resolve_source_previews(
                report_id, int(restore_of_revision))

        # 一致读取当前权威定义（M02/A3）：供 previous 对照与判等复用，
        # 同一修订内不混读指针与定义。
        current_definition = self.store.get_definition(report_id, current) or {}
        current_revision_row = self.store.get_design_revision(report_id, current)
        current_settings = (current_revision_row or {}).get("settings")
        if schema_version is None:
            schema_version = int((current_revision_row or {}).get("schema_version") or 1)
        effective_settings = settings if provided or restore_of_revision is not None else current_settings

        # ---- 4. 完整结构校验（ERROR 拒绝；WARNING 允许草稿）----
        issues = validate_full_definition(definition, settings=effective_settings,
                                          previous_definition=current_definition)
        errors = [i for i in issues if i.get("severity") == "ERROR"]
        if errors:
            raise SchemaInvalid(errors, issues)

        # ---- 5. 规范化判等：同内容无供数变化不增版（显式恢复例外）----
        # A2：旧协议不提供 settings 时保留当前设置（缺省≠显式修改）。
        content_hash = canonical_sha256({"settings": effective_settings or {},
                                         "definition": definition})
        same_content = (
            restore_of_revision is None
            and canonical_sha256({"settings": current_settings or {},
                                  "definition": current_definition}) == content_hash
        )
        now_iso = clock.iso(clock.now())
        if same_content:
            # A2（20261217 补修）：无变化路径同样进入短事务——复核权限/回执/
            # 版本/锁定后再写回执，不绕过并发与状态保护。
            result = {
                "reportId": report_id, "revision": current, "rowVersion": row_version,
                "changed": False, "contentHash": content_hash,
                "issues": [i for i in issues if i.get("severity") == "WARNING"],
            }
            with self.store.transaction() as conn:
                if request_id:
                    tx_receipt = self.store.get_write_receipt(
                        actor, operation, resource_key, request_id)
                    if tx_receipt is not None:
                        if tx_receipt["request_hash"] != request_hash:
                            raise IdempotencyConflict(
                                "同一 requestId 已绑定其他请求内容，拒绝重复使用")
                        replayed = dict(tx_receipt["result"] or {})
                        replayed["replayed"] = True
                        return replayed
                state_row = conn.execute(
                    "SELECT current_version, row_version, confirmed FROM reports"
                    " WHERE report_id = ?", (report_id,)).fetchone()
                if state_row is None \
                        or int(state_row["current_version"]) != int(expected_revision) \
                        or int(state_row["row_version"] or 1) != int(expected_row_version) \
                        or bool(state_row["confirmed"]):
                    raise VersionConflict(expected=int(expected_revision),
                                          actual=int(state_row["current_version"])
                                          if state_row else -1)
                if request_id:
                    self.store.record_write_receipt(
                        actor, operation, resource_key, request_id, request_hash,
                        result, current, now_iso, conn=conn)
            return result

        # ---- 绑定清理计划（M08）：未确认必拒；确认绑定本轮基线与内容 ----
        cleanup_plan = plan_binding_cleanup(
            {"sections": current_definition.get("sections") or []},
            {"sections": definition.get("sections") or []},
            base_revision=int(expected_revision), row_version=int(expected_row_version),
            candidate_hash=content_hash,
        )
        # A5（20261217 补修）：计划绑定 actor/report/基线/令牌/候选哈希，
        # 任一变化须重新确认。
        cleanup_plan["actor"] = actor
        cleanup_plan["reportId"] = report_id
        cleanup_plan["rowVersion"] = int(expected_row_version)
        cleanup_plan["owners"] = sorted({item.get("ownerId")
                                         for item in cleanup_plan["items"]})
        # 二次补修第3关：服务端重算稳定 planId（绑定 actor/report/基线/令牌/候选/影响）
        from app.services.trial_service import canonical_sha256 as _cs
        cleanup_plan["planId"] = _cs({
            "actor": actor, "reportId": report_id,
            "baseRevision": cleanup_plan["baseRevision"],
            "rowVersion": cleanup_plan["rowVersion"],
            "candidateHash": cleanup_plan["candidateHash"],
            "items": sorted(cleanup_plan["items"], key=lambda i: (
                str(i.get("ownerId")), str(i.get("slotId") or ""), str(i.get("kind"))))})
        if cleanup_plan["required"]:
            # 第1关（20261217 四项复审）：只有 JSON 布尔 true 才是确认。
            # 字符串 "false"/"true"、数字 1 不得解析为授权；布尔 false 未确认。
            if not binding_cleanup or binding_cleanup.get("confirmed") is not True:
                raise CleanupRequired(cleanup_plan)
            # 二次补修第4关：只推进 rowVersion（confirm/reopen）也使旧计划失效——
            # 原 rowVersion 进入计划绑定；用最新 CAS 令牌提交旧计划必须 409。
            if binding_cleanup.get("planId") != cleanup_plan.get("planId"):
                raise CleanupStale(
                    "清理确认的 planId 已过时，请按最新影响清单重新确认")
            if (binding_cleanup.get("actor") != actor
                    or binding_cleanup.get("baseRevision") != int(expected_revision)
                    or binding_cleanup.get("rowVersion") != int(expected_row_version)
                    or binding_cleanup.get("candidateHash") != content_hash):
                raise CleanupStale(
                    "清理确认与当前基线/令牌/候选内容不匹配，请按最新影响清单重新确认")
            definition, detached = apply_binding_cleanup(definition, cleanup_plan)
            # detached 已由 apply_binding_cleanup 单点写入 definition（A5）；
            # 此处仅因清理改变内容而重算哈希。
            if detached:
                definition = dict(definition)
                content_hash = canonical_sha256({"settings": effective_settings or {},
                                                 "definition": definition})
        # Pending-cleanup exceptions are valid only before confirmation.
        issues = validate_full_definition(definition, settings=effective_settings,
                                          legacy_table_baseline=current_definition)
        errors = [i for i in issues if i.get("severity") == "ERROR"]
        if errors:
            raise SchemaInvalid(errors, issues)

        # ---- 6. 短写事务：回执/权威状态再查 → 升版+依赖+回执 ----
        with self.store.transaction() as conn:
            if request_id:
                tx_receipt = self.store.get_write_receipt(
                    actor, operation, resource_key, request_id)
                if tx_receipt is not None:
                    if tx_receipt["request_hash"] != request_hash:
                        raise IdempotencyConflict(
                            "同一 requestId 已绑定其他请求内容，拒绝重复使用")
                    result = dict(tx_receipt["result"] or {})
                    result["replayed"] = True
                    return result
            state_row = conn.execute(
                "SELECT current_version, row_version, confirmed FROM reports"
                " WHERE report_id = ?", (report_id,)).fetchone()
            if state_row is None or int(state_row["current_version"]) != int(expected_revision) \
                    or int(state_row["row_version"] or 1) != int(expected_row_version) \
                    or bool(state_row["confirmed"]):
                raise VersionConflict(expected=int(expected_revision),
                                      actual=int(state_row["current_version"]) if state_row else -1)
            revision = self.store.commit_version(
                report_id, definition, change_comment, source, now_iso,
                expected_version=int(expected_revision), conn=conn,
                settings=effective_settings, schema_version=int(schema_version),
                content_hash=content_hash, restored_from=restore_of_revision,
                source_proposal=source_proposal_id, request_id=request_id,
                expected_row_version=int(expected_row_version),
            )
            new_row_version = revision and int(
                conn.execute("SELECT row_version FROM reports WHERE report_id = ?",
                             (report_id,)).fetchone()["row_version"])
            self.store.replace_dependencies(
                report_id, revision, self._dependency_rows(definition), now_iso, conn=conn)
            if restore_of_revision is not None:
                for row in carried_previews:
                    self._record_carried_preview(report_id, revision, row, now_iso, conn=conn)
            result = {
                "reportId": report_id, "revision": revision,
                "rowVersion": new_row_version, "changed": True,
                "contentHash": content_hash, "restoredFrom": restore_of_revision,
                "issues": [i for i in issues if i.get("severity") == "WARNING"],
            }
            if request_id:
                self.store.record_write_receipt(
                    actor, operation, resource_key, request_id, request_hash,
                    result, revision, now_iso, conn=conn)
            return result

    def _dependency_rows(self, definition: dict) -> list[dict]:
        """依赖投影（可重建）：目录引用来自 dataBindings.inputs。"""
        rows: list[dict] = []
        for section in definition.get("sections") or []:
            if not isinstance(section, dict):
                continue
            owner_id = str(section.get("id") or "")
            bindings = section.get("dataBindings") or {}
            for input_row in bindings.get("inputs") or []:
                if isinstance(input_row, dict) and input_row.get("catalogId"):
                    rows.append({"ownerId": owner_id, "type": "CATALOG",
                                 "key": str(input_row["catalogId"]),
                                 "version": input_row.get("catalogVersion"),
                                 "hash": input_row.get("contractHash")})
        heading = definition.get("heading")
        if isinstance(heading, dict):
            for input_row in ((heading.get("dataBindings") or {}).get("inputs")) or []:
                if isinstance(input_row, dict) and input_row.get("catalogId"):
                    rows.append({"ownerId": str(heading.get("id") or HEADING_OWNER_ID),
                                 "type": "CATALOG", "key": str(input_row["catalogId"]),
                                 "version": input_row.get("catalogVersion"),
                                 "hash": input_row.get("contractHash")})
        return rows

    def confirm_draft(self, report_id: str, *, actor: str, expected_row_version: int,
                      request_id: str | None = None, request_hash: str | None = None) -> dict:
        return self._set_draft_state_with_receipt(
            report_id, actor=actor, confirmed=True,
            expected_row_version=expected_row_version,
            request_id=request_id, request_hash=request_hash)

    def reopen_draft(self, report_id: str, *, actor: str, expected_row_version: int,
                     request_id: str | None = None, request_hash: str | None = None) -> dict:
        return self._set_draft_state_with_receipt(
            report_id, actor=actor, confirmed=False,
            expected_row_version=expected_row_version,
            request_id=request_id, request_hash=request_hash)

    def _set_draft_state_with_receipt(
        self, report_id: str, *, actor: str, confirmed: bool,
        expected_row_version: int, request_id: str | None,
        request_hash: str | None,
    ) -> dict:
        """确认/解锁：只推进 rowVersion，不新增内容修订（M02）；同 request 重放
        返回原结果。"""
        if not actor or not str(actor).strip():
            raise ActorRequired()
        self.get_report(report_id, actor)
        operation = "design.confirm" if confirmed else "design.reopen"
        request_hash = request_hash or canonical_sha256(
            {"expectedRowVersion": int(expected_row_version), "confirmed": confirmed})
        if request_id:
            receipt = self.store.get_write_receipt(actor, operation, report_id, request_id)
            if receipt is not None:
                if receipt["request_hash"] != request_hash:
                    raise IdempotencyConflict("同一 requestId 已绑定其他请求内容")
                result = dict(receipt["result"] or {})
                result["replayed"] = True
                return result
        now_iso = clock.iso(clock.now())
        with self.store.transaction() as conn:
            if request_id:
                tx_receipt = self.store.get_write_receipt(actor, operation, report_id, request_id)
                if tx_receipt is not None:
                    if tx_receipt["request_hash"] != request_hash:
                        raise IdempotencyConflict("同一 requestId 已绑定其他请求内容")
                    result = dict(tx_receipt["result"] or {})
                    result["replayed"] = True
                    return result
            record = self.store.set_draft_state(
                report_id, confirmed, now_iso, expected_row_version=int(expected_row_version),
                conn=conn)
            result = {
                "reportId": report_id,
                "state": "CONFIRMED" if confirmed else "EDITABLE",
                "rowVersion": int(record.get("row_version") or 1),
            }
            if request_id:
                self.store.record_write_receipt(
                    actor, operation, report_id, request_id, request_hash,
                    result, None, now_iso, conn=conn)
            return result

    # ---------- 写 ----------

    def commit_manual(
        self,
        report_id: str,
        template: dict,
        base_version: int,
        summary: str,
        *,
        user: str | None = None,
        source: str = "manual",
        conn: Any = None,
        now: str | None = None,
        restore_of_version: int | None = None,
    ) -> int:
        """页面人工保存：乐观锁提交整份定义（页面拥有的外层编辑能力）。

        空保存（提交定义与当前定义完全一致）不增版，返回当前版本号。
        ``restore_of_version``：历史恢复语义——即使内容与当前一致也生成新版本，
        并把来源版本**当时有效**的逐目标供数关联复制到新版本（复审第十轮：
        来源版本直接写入与继承的供数都要；升版与供数关联同一事务提交）。
        """
        self.get_report(report_id, user)
        if restore_of_version is None and conn is None \
                and self.store.get_definition(report_id) == template:
            record = self.store.get_report(report_id)
            return int(record["current_version"])
        carried = self._resolve_source_previews(report_id, int(restore_of_version)) \
            if restore_of_version is not None else []
        now_iso = now or clock.iso(clock.now())
        if conn is not None:
            version = self.store.commit_version(
                report_id, template, summary, source, now_iso,
                expected_version=base_version, conn=conn,
            )
            for row in carried:
                self._record_carried_preview(report_id, version, row, now_iso, conn=conn)
            return version
        # 复审第十一轮：升版与供数关联**同一事务**——关联写入失败整体回滚，
        # 不留「已升版、供数未恢复」的中间态。
        with self.store.transaction() as tx:
            version = self.store.commit_version(
                report_id, template, summary, source, now_iso,
                expected_version=base_version, conn=tx,
            )
            for row in carried:
                self._record_carried_preview(report_id, version, row, now_iso, conn=tx)
        return version

    def _resolve_source_previews(self, report_id: str, from_version: int) -> list[dict]:
        """解析来源版本**当时有效**的逐目标供数关联（复审第十一轮）。

        对来源版本定义里的每个组件取 ≤来源版本 的最近关联——直接写入与沿旧
        版本继承的都算（如 v2 写 A、v3 只改 B，则 A 在 v3 的有效供数来自 v2）。
        A3（20261217 补修）：最近关联的组件哈希必须与来源版本中该组件的内容
        哈希一致（双方都有哈希时）；不一致继续向更早版本回溯，避免把内容
        不同的关联错当"当时有效"。
        """
        from app.services.component_contract import normalize_component
        from app.services.trial_service import canonical_sha256 as _csha
        definition = self.store.get_definition(report_id, int(from_version)) or {}
        resolved: list[dict] = []
        seen: set[str] = set()
        for section in definition.get("sections") or []:
            if not isinstance(section, dict) or not section.get("id"):
                continue
            target = str(section["id"])
            if target in seen:
                continue
            seen.add(target)
            source_hash = _csha(normalize_component(section))
            link = self._preview_for_version(report_id, target, int(from_version), source_hash)
            if link is not None and link.get("supply_id"):
                resolved.append(link)
        return resolved

    def _record_carried_preview(self, report_id: str, to_version: int, row: dict,
                                now_iso: str, conn: Any) -> None:
        """把解析出的来源凭据落到新版本（INSERT OR IGNORE 幂等）。"""
        self.store.record_version_preview({
            "report_id": report_id, "version": to_version,
            "target_id": str(row["target_id"]),
            "proposal_id": row.get("proposal_id"), "revision": int(row.get("revision") or 0),
            "supply_id": row.get("supply_id"),
            "component_hash": row.get("component_hash"),
            "context_hash": row.get("context_hash"),
            "preview_payload": row.get("preview_payload"),
            "proof": row.get("proof"),
            "created_at": now_iso,
        }, conn=conn)

    # ---------- 应用（确认草案）：事务内完成全部检查与合入 ----------

    def _check_revision_proof(self, proposal: dict, revision_row: dict, component: dict,
                              supply: dict | None, *, applying: bool = False,
                              require_review: bool = True) -> None:
        code = "APPLY_PROOF_MISMATCH" if applying else "PREVIEW_PROOF_MISMATCH"

        def mismatch() -> None:
            raise ApplyRejected("草案凭据与原验证结果不一致，请重新生成草案", code=code)

        receipt = revision_row.get("trial_receipt") or {}
        proof = receipt.get("proof") or {}
        for key, value in (("componentHash", component),
                           ("previewPayloadHash", revision_row.get("preview_payload")),
                           ("exampleProvenanceHash", receipt.get("exampleProvenance"))):
            if proof.get(key) and (value is None or proof[key] != canonical_sha256(value)):
                mismatch()
        if supply is not None and proof.get("supplyHash"):
            if proof["supplyHash"] != canonical_sha256({
                "window": supply.get("window"), "signatures": supply.get("signatures"),
                "results": supply.get("results"), "dataIdentity": supply.get("data_identity"),
                "generatorVersion": supply.get("generator_version"),
            }):
                mismatch()

        request_id = revision_row.get("request_id")
        snapshot = self.store.load_snapshot(proposal["session_id"], request_id) if request_id else None
        binding = (snapshot or {}).get("g5ReceiptBinding")
        review = receipt.get("reviewProof")
        plan_scoped = bool(component.get("displayDataPlan"))
        base_version = proposal["base_version"]
        if binding is not None:
            ref = (snapshot or {}).get("proposalRef") or {}
            if (ref.get("proposalId") != proposal["proposal_id"]
                    or ref.get("proposalRevision") != revision_row["revision"]
                    or ref.get("targetId") != proposal["target_id"]
                    or not isinstance(ref.get("baseVersion"), int)
                    or (applying and ref["baseVersion"] != base_version)):
                mismatch()
            base_version = ref["baseVersion"]
            if (not all(proof.get(key) for key in (
                    "componentHash", "supplyHash", "contextHash", "previewPayloadHash"))
                    or not revision_row.get("supply_id")
                    or binding != g5_receipt_binding(receipt)
                    or (receipt.get("supplyIdentity") or {}).get("supplyId") != revision_row.get("supply_id")):
                mismatch()
            render = receipt.get("render") or {}
            if render.get("status") == "ok" and (
                    not proof.get("renderInputHash")
                    or proof["renderInputHash"] != render.get("renderInputHash")):
                mismatch()
        elif review is not None:
            mismatch()

        if supply is not None and (binding is not None or plan_scoped):
            identities = {s.get("dataIdentity") for s in supply["signatures"]
                          if s.get("source") == "displayPlan"}
            plan_identity = receipt.get("displayPlanIdentity")
            if ((plan_scoped or identities or plan_identity)
                    and (not plan_identity or identities != {plan_identity})):
                mismatch()
            if supply.get("report_id") != proposal["report_id"] or supply.get("target_id") != proposal["target_id"]:
                mismatch()

        # 没有历史验收记录时不能把补渲染当作语义复核。
        req_digest = receipt.get("requirementsDigest")
        needs_review = plan_scoped or (
            binding is None and req_digest not in (None, "", display_requirements.requirements_digest([])))
        if review is None and (not needs_review or (not require_review and binding is None)):
            return
        if not isinstance(review, dict) or review.get("status") != "ACCEPTED" or not review.get("reviewId"):
            raise ApplyRejected("该草案缺少已通过的语义复核，请重新生成草案",
                                code="REVIEW_NOT_VERIFIED")
        requirements = review.get("requirements")
        findings = review.get("findings")
        if (not isinstance(requirements, list) or not isinstance(findings, list)
                or any(not isinstance(r, dict) or not isinstance(r.get("id"), str) for r in requirements)
                or any(not isinstance(f, dict) or not isinstance(f.get("requirementId"), str)
                       for f in findings)):
            mismatch()
        if (display_requirements.requirements_digest(requirements) != req_digest
                or display_requirements.requirement_version(requirements, base_version=base_version)
                != receipt.get("requirementsVersion")):
            mismatch()
        known = {r["id"] for r in requirements}
        mandatory = {r["id"] for r in requirements if r.get("mandatory", True)}
        met = {f["requirementId"] for f in findings if f.get("met") is True}
        if not mandatory <= met or any(f["requirementId"] not in known or f.get("met") is not True
                                       for f in findings):
            raise ApplyRejected("该草案仍有未通过复核的要求，请重新生成草案",
                                code="REVIEW_NOT_VERIFIED")

    def apply_revision(
        self,
        *,
        report_id: str,
        user: str,
        proposal_id: str,
        revision: int,
        base_version: int,
        idempotency_key: str,
    ) -> dict:
        """确认应用：一次确认的提交顺序（02–04 §3）。

        1. 事务内先查幂等回执：同键同内容返回原结果，同键异内容拒绝；
        2. 首次应用时重读权威状态：权限、可编辑状态、候选仍是当前待确认
           修订、目标仍存在、基线等于当前版本；
        3. 合入白名单变更；有实质变化才新增版本；
        4. 原子写入版本、供数关联、草案状态、回执。
        """
        import hashlib
        import uuid

        with self.store.transaction() as conn:
            record = self.get_report(report_id, user)
            proposal = self.store.get_proposal(proposal_id)
            if proposal is None:
                raise ApplyRejected("草案不存在或已失效", code="PROPOSAL_NOT_FOUND")
            if proposal["report_id"] != report_id:
                raise ApplyRejected("草案不属于该报表", code="PROPOSAL_MISMATCH")
            revision_row = self.store.get_revision(proposal_id, revision)
            if revision_row is None:
                raise ApplyRejected("草案修订不存在", code="REVISION_NOT_FOUND")

            content_hash = hashlib.sha256(_canonical(revision_row["component_after"]).encode("utf-8")).hexdigest()

            now_iso = clock.iso(clock.now())
            existing = self.store.get_receipt(idempotency_key)
            if existing is not None:
                # D3：同键必须绑定同一（修订、基线、内容）——跨修订/基线/内容均冲突。
                if (existing["content_hash"] != content_hash
                        or existing["proposal_id"] != proposal_id
                        or int(existing.get("revision") or 0) != int(revision)
                        or int(existing.get("base_version") or 0) != int(base_version)):
                    raise ApplyRejected(
                        "同一幂等键已绑定其他修订、基线或内容，拒绝重复使用",
                        code="IDEMPOTENCY_CONFLICT")
                return existing["receipt"]

            if record["confirmed"]:
                raise ApplyRejected("当前模板已确认锁定，不可再应用修改", code="LOCKED")
            if (int(record["current_version"]) != int(base_version)
                    or int(proposal["base_version"]) != int(base_version)):
                raise ApplyRejected(
                    f"基线不一致：草案基于 v{base_version}，当前报表已是 v{record['current_version']}，"
                    "请基于最新版本重新生成。",
                    code="BASELINE_CONFLICT",
                )
            if proposal["status"] != "WAITING_CONFIRMATION" or int(proposal["current_revision"]) != int(revision):
                raise ApplyRejected(
                    "该修订已不是当前待确认草案（可能已被新修订替换、放弃或应用）",
                    code="STALE_REVISION",
                )
            target_id = proposal["target_id"]
            current_definition = self.store.get_definition(report_id) or {}
            sections = current_definition.get("sections") or []
            target = next((c for c in sections if c.get("id") == target_id), None)
            if target is None:
                raise ApplyRejected("目标组件已删除，无法应用", code="TARGET_GONE")

            from app.services.component_contract import (
                inherit_bindings,
                normalize_component,
                validate_component_changes,
            )
            from app.services.trial_service import canonical_sha256

            before = normalize_component(target)
            # A1.2：正式保存与试做共用同一条范围规则——候选省略存量 dataBindings
            # 时按身份继承，避免「试做通过、Apply 被同一既有绑定拒绝」。
            after = inherit_bindings(before, revision_row["component_after"])
            errors, _diff = validate_component_changes(before, after)
            if errors:
                raise ApplyRejected("候选未通过白名单校验：" + "；".join(errors), code="CANDIDATE_REJECTED")

            # §3.6：核对试做凭据与候选/供数的对应关系。存量无凭据草案必须先经
            # Preview 补凭据验证；直接 Apply 返回 PREVIEW_REQUIRED。
            trial_receipt = revision_row.get("trial_receipt") or {}
            proof = trial_receipt.get("proof") or {}
            supply = self.store.get_supply(revision_row["supply_id"]) if revision_row.get("supply_id") else None
            normalized_after = normalize_component(after)
            self._check_revision_proof(proposal, revision_row, normalized_after, supply, applying=True)
            if revision_row.get("supply_id") and supply is None:
                # 关卡 D：凭据指向的供数记录缺失——拒绝，不能写空关联。
                raise ApplyRejected(
                    "草案凭据指向的供数记录不存在，拒绝应用；请重新预览以补建供数",
                    code="MISSING_SUPPLY_RECORD",
                )
            if not proof:
                raise ApplyRejected(
                    "该草案修订缺少试做凭据，请先预览以验证候选（Preview 将补齐验证）",
                    code="PREVIEW_REQUIRED",
                )
            component_hash = canonical_sha256(normalized_after)
            # A4.1：渲染未验证（SKIPPED/FAILED/缺失）的草案不可应用——用户服务只
            # 应用经真实渲染验证的结果；未配置渲染器的环境明确拒绝而非放宽。
            render_status = (trial_receipt.get("render") or {}).get("status")
            if render_status != "ok":
                raise ApplyRejected(
                    "该草案未通过真实渲染验证（当前状态："
                    f"{render_status or '缺失'}），不能应用；请配置渲染器后重新预览验证",
                    code="RENDER_NOT_VERIFIED",
                )

            new_template = _replace_section(current_definition, target_id, after)
            definition_changed = _canonical(before) != _canonical(normalized_after)
            # P1-2（复审）：供数变化也构成实质变化——组件定义相同、仅供数窗口/
            # 数据身份不同时必须增版并关联新凭据，否则草案 APPLIED 而刷新仍读旧数据。
            current_link = self.store.latest_version_preview_at_or_before(
                report_id, target_id, int(base_version),
                component_hash=canonical_sha256(before))
            current_supply = self.store.get_supply(current_link["supply_id"]) \
                if current_link is not None and current_link.get("supply_id") else None
            supply_effective = bool(supply and supply.get("results"))
            current_effective = bool(current_supply and current_supply.get("results"))
            supply_changed = supply_effective and (
                not current_effective
                or (current_supply.get("data_identity") != supply.get("data_identity")))
            changed = definition_changed or supply_changed

            cursor = conn.execute(
                "UPDATE proposals SET status = 'APPLIED', updated_at = ?"
                " WHERE proposal_id = ? AND status = 'WAITING_CONFIRMATION' AND current_revision = ?",
                (now_iso, proposal_id, revision),
            )
            if cursor.rowcount != 1:
                raise ApplyRejected("草案状态已变化，应用被拒绝", code="STALE_REVISION")

            receipt_id = f"rcpt-{uuid.uuid4().hex[:12]}"
            result_version = int(base_version)
            if changed:
                # 二次补修第2关：Apply 从基线**完整快照**出发——settings 与
                # schemaVersion 从基线修订继承（候选不携带），依赖按最终定义重算。
                base_revision_row = self.store.get_design_revision(report_id, int(base_version))
                base_settings = (base_revision_row or {}).get("settings")
                base_schema_version = int((base_revision_row or {}).get("schema_version") or 1)
                applied_content_hash = canonical_sha256({
                    "settings": base_settings or {}, "definition": new_template})
                result_version = self.store.commit_version(
                    report_id, new_template,
                    f"应用展示草案 {proposal_id} r{revision}：{revision_row.get('summary') or ''}",
                    "proposal_apply", now_iso, expected_version=base_version, conn=conn,
                    settings=base_settings, schema_version=base_schema_version,
                    content_hash=applied_content_hash, source_proposal=proposal_id,
                    request_id=None,
                )
                self.store.replace_dependencies(
                    report_id, result_version, self._dependency_rows(new_template),
                    now_iso, conn=conn)
                if supply is not None:
                    # 供数记录原地关联结果版本：同一数据身份只保留一条记录。
                    self.store.link_supply_to_version(supply["supply_id"], result_version, conn=conn)
                # §3.6：写入 (reportId, version, targetId) 不可变渲染凭据关联。
                self.store.record_version_preview({
                    "report_id": report_id, "version": result_version, "target_id": target_id,
                    "proposal_id": proposal_id, "revision": revision,
                    "supply_id": revision_row.get("supply_id"),
                    "component_hash": proof.get("componentHash") or component_hash,
                    "context_hash": proof.get("contextHash"),
                    "preview_payload": revision_row.get("preview_payload"),
                    "proof": proof,
                    "created_at": now_iso,
                }, conn=conn)
            receipt = {
                "receiptId": receipt_id,
                "proposalId": proposal_id,
                "proposalRevision": revision,
                "baseVersion": base_version,
                "appliedVersion": result_version,
                "changed": changed,
                "targetId": target_id,
                "appliedAt": now_iso,
            }
            # 应用回执写入展示会话（02–04 §2.4）：刷新重开后会话内可读。
            apply_note = (
                f"展示草案 {proposal_id} 修订 r{revision} 已应用，生成 v{result_version}。"
                if changed else
                f"展示草案 {proposal_id} 修订 r{revision} 与当前版本一致，未生成新版本。"
            )
            # G4-T1：应用回执例外——request_id=NULL，目标从已核对的 proposal 传入。
            self.store.insert_message(
                proposal["session_id"], "agent", apply_note,
                {"applyReceipt": receipt}, None, None, now_iso, conn=conn,
                target_id=proposal["target_id"],
            )
            self.store.insert_receipt({
                "idempotency_key": idempotency_key,
                "report_id": report_id,
                "proposal_id": proposal_id,
                "revision": revision,
                "base_version": base_version,
                "content_hash": content_hash,
                "result_version": result_version,
                "changed": changed,
                "receipt": receipt,
                "created_at": now_iso,
            }, conn=conn)
            # 工作记忆随确认回执一起提交（05 §2 装配步骤第五步）。
            session_id = proposal["session_id"]
            request_id = revision_row.get("request_id") or ""
            if request_id:
                snapshot = self.store.load_snapshot(session_id, request_id) or {}
                snapshot["lastApplied"] = {
                    "targetId": target_id, "appliedVersion": result_version,
                    "proposalId": proposal_id, "revision": revision, "changed": changed,
                }
                snapshot["supersededBy"] = "applied"
                self.store.save_snapshot(session_id, request_id, snapshot, now_iso, conn=conn)
        return receipt

    # ---------- 预览 ----------

    def _rebuild_lost_supply(self, report_id: str, revision_row: dict,
                             trial_receipt: dict) -> dict | None:
        """D（复审第九轮）：凭据指向的供数记录丢失时按原窗口确定性重放。

        ``supply_id`` 是随机 id 不可重现——核对依据是**内容哈希**：按凭据窗口
        重新解析统一供数，仅当重放内容的 ``supplyHash`` 与凭据一致（证明恢复的
        就是原数据）才返回记录（沿用修订原 supply_id 落库）；否则返回 None
        （调用方明确要求重新生成）。
        """
        from app.services.trial_service import canonical_sha256, resolve_component_supply
        proof = trial_receipt.get("proof") or {}
        if not proof.get("supplyHash"):
            return None
        window = (trial_receipt.get("supplyIdentity") or {}).get("window") or {}
        period = str(window.get("period") or "")
        # 展示格式窗口（无 T 的 start/end）不可作显式窗口重放：按 period 解析
        # （固定参照窗，与原试做同口径）；ISO 绝对窗则原样显式传入。
        explicit_window = None
        start, end = window.get("start"), window.get("end")
        if isinstance(start, str) and isinstance(end, str) and "T" in start and "T" in end:
            explicit_window = {"start": start, "end": end}
        try:
            supply = resolve_component_supply(revision_row["component_after"], period=period,
                                              window=explicit_window, report_id=report_id)
        except Exception:  # noqa: BLE001 — 窗口/参数不可重放（缺参、非法值等）
            return None
        if not supply or not supply.get("results"):
            return None
        actual = canonical_sha256({
            "window": supply.get("window"), "signatures": supply.get("signatures"),
            "results": supply.get("results"), "dataIdentity": supply.get("data_identity"),
            "generatorVersion": supply.get("generator_version"),
        })
        if actual != proof["supplyHash"]:
            return None
        return {**supply, "supply_id": revision_row.get("supply_id")}

    async def preview_revision(self, report_id: str, user: str, proposal_id: str, revision: int,
                               renderer: Any = None) -> dict:
        """读取草案修订的确切预览（§3.6）。

        - 已固化预览载荷的修订：直接消费载荷与凭据，不调用模型、不重新造数；
          核对 componentHash / previewPayloadHash 后返回 proof。
        - 存量无凭据修订：用共享试做服务对原候选实际试做一次，核对修订仍
          有效后补齐凭据与载荷（持久化）；验证失败返回具体问题并保留草案历史。
        """
        self.get_report(report_id, user)
        proposal = self.store.get_proposal(proposal_id)
        if proposal is None or proposal["report_id"] != report_id:
            raise ApplyRejected("草案不存在", code="PROPOSAL_NOT_FOUND")
        revision_row = self.store.get_revision(proposal_id, revision)
        if revision_row is None:
            raise ApplyRejected("草案修订不存在", code="REVISION_NOT_FOUND")
        from app.services.trial_service import TrialService, canonical_sha256

        trial_receipt = revision_row.get("trial_receipt") or {}
        payload = revision_row.get("preview_payload")
        render_status = (trial_receipt.get("render") or {}).get("status")
        supply_id = revision_row.get("supply_id")
        supply = self.store.get_supply(supply_id) if supply_id else None
        component = normalize_component(revision_row["component_after"])
        self._check_revision_proof(proposal, revision_row, component, supply,
                                   require_review=renderer is not None or render_status == "ok")
        # P1-3（复审）：凭据未通过真实渲染验证（SKIPPED/FAILED）且当前已配置
        # 渲染器时，对同一候选重新试渲染并更新凭据——否则草案按提示重新
        # 预览后仍停留在 SKIPPED，永远无法应用（死锁）。已验证凭据直接消费。
        if trial_receipt.get("proof") and payload and (
                render_status == "ok" or renderer is None):
            if supply_id and supply is None:
                # 复审第九轮（D）：有凭据但供数记录丢失——先按凭据窗口确定性重放，
                # 能核对（supply_id 与 supplyHash 均一致）则补录后按已验证返回；
                # 无法恢复时明确要求重新生成，绝不返回"已验证"让 Apply 继续失败。
                restored = self._rebuild_lost_supply(report_id, revision_row, trial_receipt)
                if restored is None:
                    raise ApplyRejected(
                        "草案凭据指向的供数记录已丢失，且无法按原窗口核对恢复；"
                        "请重新生成草案",
                        code="SUPPLY_LOST_REGENERATE_REQUIRED")
                self._check_revision_proof(proposal, revision_row, component, restored,
                                           require_review=False)
                with self.store.transaction() as conn:
                    self.store.insert_supply({
                        **restored, "proposal_id": proposal_id, "revision": revision,
                        "created_at": clock.iso(clock.now())}, conn=conn)
                supply = restored
            return self._preview_payload_response(
                proposal, revision_row, payload, trial_receipt, supply)
        if trial_receipt.get("proof") and payload and renderer is not None:
            # 未验证凭据 + 已配置渲染器：核对修订有效后对原候选重新试渲染。
            outcome_re = await self._revalidate_revision(
                report_id, user, proposal, revision, revision_row, renderer)
            return outcome_re

        # ---- 存量补凭据：经同一试做服务实际执行原候选 ----
        baseline_template = self.store.get_definition(report_id, int(proposal["base_version"])) \
            or self.store.get_definition(report_id) or {}
        target_id = str(proposal["target_id"])
        supply = self.store.get_supply(revision_row["supply_id"]) if revision_row.get("supply_id") else None
        proposal_period = str(((supply or {}).get("window") or {}).get("period") or "")
        proposal_params: dict = {}
        for sig in (supply or {}).get("signatures") or []:
            if sig.get("slotId") and sig.get("params"):
                proposal_params[sig["slotId"]] = sig["params"]
        service = TrialService(
            self.store, report_id=report_id, session_id=str(proposal["session_id"]),
            request_id=f"preview-backfill-{proposal_id}-r{revision}",
            target_id=target_id, base_version=int(proposal["base_version"]),
            user=user, baseline_template=baseline_template,
            proposal_component=revision_row["component_after"],
            proposal_supply=supply, proposal_period=proposal_period,
            proposal_params=proposal_params, renderer=renderer,
        )
        outcome = await service.execute(revision_row["component_after"])
        if outcome.code == "REVIEW_PENDING":
            raise ApplyRejected("该草案缺少已通过的语义复核，请重新生成草案",
                                code="REVIEW_NOT_VERIFIED")
        if not outcome.ok:
            raise ApplyRejected(
                "存量草案试做验证未通过：" + "；".join(i.message for i in outcome.issues),
                code="PREVIEW_TRIAL_FAILED",
            )
        # 核对修订仍有效后才补齐元数据（验证失败保留草案历史）。
        current_proposal = self.store.get_proposal(proposal_id) or {}
        if current_proposal.get("status") != "WAITING_CONFIRMATION" \
                or int(current_proposal.get("current_revision") or 0) != int(revision):
            raise ApplyRejected("修订已失效，补凭据取消", code="STALE_REVISION")
        # G5（20261224）：存量凭据的版本字段结转——同一候选同一验证范围，
        # backfill 不追认新结论也不丢失原要求/计划身份（02A §4.2）。
        prior_receipt = revision_row.get("trial_receipt") or {}
        trial_receipt = {
            "trialId": outcome.proof.get("trialId"),
            "trialRevision": outcome.trial_revision,
            "requirementsVersion": prior_receipt.get("requirementsVersion") or "",
            "requirementsDigest": prior_receipt.get("requirementsDigest") or "",
            "displayPlanIdentity": prior_receipt.get("displayPlanIdentity"),
            "proof": outcome.proof,
            "render": {k: v for k, v in (outcome.render or {}).items()
                       if k in {"status", "rendererVersion", "viewport", "componentCount",
                                "chartCount", "seriesTypes", "errors", "screenshotRef",
                                "renderInputHash"}},
            "dependencyImpacts": outcome.dependency_impacts,
            "supplyIdentity": {
                "supplyId": (outcome.supply or {}).get("supply_id"),
                "dataIdentity": (outcome.supply or {}).get("data_identity"),
                "generatorVersion": (outcome.supply or {}).get("generator_version"),
                "window": (outcome.supply or {}).get("window"),
            },
            "backfilled": True,
            "acceptedAt": clock.iso(clock.now()),
        }
        # D2（复审第八轮）：backfill 在同一事务更新凭据+载荷+supply_id 引用。
        with self.store.transaction() as conn:
            self.store.update_revision_meta(
                proposal_id, revision,
                trial_receipt=trial_receipt, preview_payload=outcome.preview_payload,
                supply_id=(outcome.supply or {}).get("supply_id") or revision_row.get("supply_id"),
                conn=conn,
            )
            if outcome.supply is not None and not outcome.supply_reused:
                self.store.insert_supply({
                    **(outcome.supply or {}), "proposal_id": proposal_id, "revision": revision,
                    "created_at": clock.iso(clock.now())}, conn=conn)
        if outcome.supply is not None:
            # 复用/已有记录不再重复 insert（UNIQUE supply_id）；仅对齐响应引用。
            supply = outcome.supply
        return self._preview_payload_response(
            proposal, revision_row, outcome.preview_payload, trial_receipt,
            supply if supply is not None else outcome.supply,
        )

    async def _revalidate_revision(self, report_id: str, user: str, proposal: dict,
                                   revision: int, revision_row: dict, renderer: Any) -> dict:
        """对已固化但渲染未验证的修订**补做渲染验证**（P1-3 第三轮复审）。

        已有固化载荷与供数的草案直接用**原载荷+原供数**补一次真实渲染并
        更新凭据的 render 段——不重跑完整试做，避免当前生成器重算签名导致
        旧草案（如 sim-v1）被换数、Apply 因 supplyHash 不符被拒。
        """
        from app.services.preview_renderer import PreviewRenderer, RenderInfraError
        from app.services.trial_service import canonical_sha256

        payload = revision_row.get("preview_payload") or {}
        # P1（第四轮复审补充）：重验证分支与普通预览共用固化凭据检查——
        # 载荷/候选与原凭据不一致时明确拒绝，避免第一次预览 rendered、
        # 第二次 Apply 才拒绝的错位。
        old_receipt_check = revision_row.get("trial_receipt") or {}
        supply = self.store.get_supply(revision_row["supply_id"]) if revision_row.get("supply_id") else None
        if revision_row.get("supply_id") and supply is None:
            # 复审第十轮（D）：SKIPPED 且供数记录丢失——与已验证分支同一纪律：
            # 能按原窗口重放并核对内容哈希则补录后再补渲染；否则明确要求重新
            # 生成，绝不带着缺供数补渲染出"已验证"让 Apply 继续失败。
            restored = self._rebuild_lost_supply(report_id, revision_row, old_receipt_check)
            if restored is None:
                raise ApplyRejected(
                    "草案凭据指向的供数记录已丢失，且无法按原窗口核对恢复；请重新生成草案",
                    code="SUPPLY_LOST_REGENERATE_REQUIRED")
            supply = restored
        else:
            restored = None
        self._check_revision_proof(proposal, revision_row,
                                   normalize_component(revision_row["component_after"]), supply)
        target_id = str(proposal["target_id"])
        previous_render = old_receipt_check.get("render") or {}
        render_input = {
            "payload": payload, "targetId": target_id,
            "rendererVersion": previous_render.get("rendererVersion") or "trial-render-v1",
            "viewport": previous_render.get("viewport") or {"width": 480, "height": 270},
            "supplyDigest": {
                "dataIdentity": (supply or {}).get("data_identity"),
                "generatorVersion": (supply or {}).get("generator_version"),
                "window": (supply or {}).get("window"),
            },
        }
        expected_input_hash = canonical_sha256(render_input)
        try:
            render = await renderer.render(render_input, expected_input_hash=expected_input_hash)
        except RenderInfraError as exc:
            raise ApplyRejected(f"重新渲染失败：{exc}", code="PREVIEW_TRIAL_FAILED")
        except asyncio.TimeoutError as exc:
            # P2（第四轮复审）：真实渲染超时是 TimeoutError，必须转成结构化
            # 错误（原 500→409），保留原凭据与草案状态。
            raise ApplyRejected("重新渲染超时，原草案与凭据保留，可稍后重试",
                                code="PREVIEW_TRIAL_TIMEOUT") from exc
        except asyncio.CancelledError:
            raise ApplyRejected("重新渲染被取消，原草案与凭据保留",
                                code="PREVIEW_TRIAL_CANCELLED")
        except Exception as exc:
            raise ApplyRejected("重新渲染失败，原草案与凭据保留", code="PREVIEW_TRIAL_FAILED") from exc
        if not isinstance(render, dict) or render.get("status") != "ok":
            raise ApplyRejected(
                "重新渲染未通过，原草案与凭据保留",
                code="PREVIEW_TRIAL_FAILED")
        if render.get("renderInputHash") not in (None, expected_input_hash):
            raise ApplyRejected("渲染结果不属于该预览载荷", code="PREVIEW_PROOF_MISMATCH")
        if isinstance(renderer, PreviewRenderer):
            from app.services.display_projection import verify_rendered_pies

            target = next((section for section in payload.get('sections', [])
                           if section.get('id') == target_id), {})
            if verify_rendered_pies(revision_row['component_after'], target, render):
                raise ApplyRejected('重开预览的圆环与固化数据不一致；原草案与凭据保留',
                                    code='PREVIEW_TRIAL_FAILED')
        # 核对修订仍有效后更新凭据：render 段换新，component/supply/载荷哈希原样保留。
        current_proposal = self.store.get_proposal(proposal["proposal_id"]) or {}
        if current_proposal.get("status") != "WAITING_CONFIRMATION" \
                or int(current_proposal.get("current_revision") or 0) != int(revision):
            raise ApplyRejected("修订已失效，重新验证取消", code="STALE_REVISION")
        old_receipt = revision_row.get("trial_receipt") or {}
        old_proof = old_receipt.get("proof") or {}
        proof = dict(old_proof)
        proof["renderInputHash"] = expected_input_hash
        render_view = {k: v for k, v in render.items()
                       if k in {"status", "rendererVersion", "viewport", "componentCount",
                                "chartCount", "seriesTypes", "errors", "screenshotRef",
                                "renderInputHash"}}
        render_view["renderInputHash"] = expected_input_hash
        # G5（20261224）：重验证只换 render 段——要求/计划身份等版本字段
        # 原样结转（同一载荷补证不改变验证范围，02A §4.2）。
        trial_receipt = {
            **old_receipt,
            "proof": proof,
            "render": render_view,
            "dependencyImpacts": old_receipt.get("dependencyImpacts"),
            "supplyIdentity": old_receipt.get("supplyIdentity"),
            "revalidated": True,
            "acceptedAt": clock.iso(clock.now()),
        }
        # D2：重验证在同一事务更新凭据+载荷+supply_id（指向原供数记录）。
        with self.store.transaction() as conn:
            pid = proposal["proposal_id"]
            current = self.store.get_proposal(pid) or {}
            if (current.get("status") != "WAITING_CONFIRMATION"
                    or current.get("current_revision") != revision
                    or self.store.get_revision(pid, revision) != revision_row):
                raise ApplyRejected("修订已变化，重新验证取消，请刷新草案", code="STALE_REVISION")
            live_supply = self.store.get_supply(revision_row["supply_id"]) if revision_row.get("supply_id") else None
            if restored is not None and live_supply is None:
                self.store.insert_supply({
                    **restored, "proposal_id": pid, "revision": revision,
                    "created_at": clock.iso(clock.now())}, conn=conn)
                live_supply = restored
            if supply is not None and live_supply is None:
                raise ApplyRejected("供数状态已变化，请重新预览", code="MISSING_SUPPLY_RECORD")
            self._check_revision_proof(current, revision_row,
                                       normalize_component(revision_row["component_after"]), live_supply)
            self.store.update_revision_meta(
                proposal["proposal_id"], revision,
                trial_receipt=trial_receipt, preview_payload=payload,
                supply_id=revision_row.get("supply_id"),
                conn=conn,
            )
        return self._preview_payload_response(
            proposal, revision_row, payload, trial_receipt, supply)

    def _preview_payload_response(self, proposal: dict, revision_row: dict,
                                  payload: dict, trial_receipt: dict, supply: dict | None) -> dict:
        preview_component = None
        target_id = str(proposal["target_id"])
        for sec in (payload or {}).get("sections") or []:
            if sec.get("id") == target_id:
                preview_component = sec
                break
        if preview_component is None:
            preview_component = revision_row["component_after"]
        return {
            "proposalId": proposal["proposal_id"],
            "proposalRevision": int(revision_row["revision"]),
            "targetId": target_id,
            "baseVersion": proposal["base_version"],
            "summary": revision_row.get("summary") or "",
            "reply": revision_row.get("reply") or "",
            "diff": revision_row.get("diff") or [],
            "warnings": revision_row.get("warnings") or [],
            "status": revision_row.get("status"),
            "componentAfter": preview_component,
            "verification": _verification_of(trial_receipt.get("render")),
            "trialReceipt": {
                "trialId": trial_receipt.get("trialId"),
                "trialRevision": trial_receipt.get("trialRevision"),
                # G5（20261224）：凭据版本字段随预览投影返回（要求/计划身份）
                "requirementsVersion": trial_receipt.get("requirementsVersion") or "",
                "requirementsDigest": trial_receipt.get("requirementsDigest") or "",
                "displayPlanIdentity": trial_receipt.get("displayPlanIdentity"),
                "proof": trial_receipt.get("proof"),
                "render": trial_receipt.get("render"),
                "dependencyImpacts": trial_receipt.get("dependencyImpacts"),
                "supplyIdentity": trial_receipt.get("supplyIdentity"),
                "backfilled": bool(trial_receipt.get("backfilled")),
                "revalidated": bool(trial_receipt.get("revalidated")),
            },
            "dependencyImpacts": trial_receipt.get("dependencyImpacts") or [],
            "previewPayload": payload,
            "supply": _public_supply(supply),
        }

    def _current_target_hashes(self, report_id: str, definition: dict | None = None) -> dict[str, str]:
        """当前定义中各目标组件的规范化内容哈希（哈希感知供数选择用）。"""
        from app.services.trial_service import canonical_sha256
        if definition is None:
            definition = self.store.get_definition(report_id) or {}
        hashes: dict[str, str] = {}
        for section in definition.get("sections") or []:
            if isinstance(section, dict) and section.get("id"):
                hashes[str(section["id"])] = canonical_sha256(normalize_component(section))
        return hashes

    def _preview_for_version(self, report_id: str, target_id: str,
                             version: int, component_hash: str | None) -> dict | None:
        # A restore cuts off the discarded branch even when component hashes match.
        while version >= 1:
            link = self.store.latest_version_preview_at_or_before(
                report_id, target_id, version, component_hash=component_hash)
            boundary = self.store.latest_restore_at_or_before(report_id, version)
            if boundary is None or (link and int(link["version"]) >= int(boundary["version"])):
                return link
            source = int(boundary["restored_from"])
            if source >= int(boundary["version"]):
                return None
            version = source
        return None

    def _pick_previews_for_current(self, report_id: str, version: int,
                                   definition: dict | None = None) -> list[dict]:
        """哈希感知的逐目标凭据选择（复审第九轮 C）。

        每个目标优先取 ≤version 中**内容哈希与当前定义一致**的最新关联；
        没有哈希匹配时回退到无哈希的旧数据关联；哈希不同（如恢复旧设计后
        目标内容回到旧版）绝不继承较新版本的凭据。
        """
        hashes = self._current_target_hashes(report_id, definition)
        picked = []
        for target, component_hash in hashes.items():
            row = self._preview_for_version(report_id, target, version, component_hash)
            if row is not None:
                picked.append(row)
        return picked

    def applied_previews(self, report_id: str, user: str | None = None,
                         *, snapshot: dict | None = None) -> dict:
        """§3.6/A4.3：当前版本按 targetId 的已应用预览凭据（公开 proof + 物化载荷）。

        其他组件未变时凭据沿旧版本继承；恢复旧设计后按**恢复来源版本**的
        内容哈希核对，不继承较新版本的凭据（复审第九轮 C）。
        """
        state = snapshot if snapshot is not None else self.read_current(report_id, user)
        version = int(state["version"])
        rows = self._pick_previews_for_current(report_id, version, state["template"])
        result: dict[str, dict] = {}
        for row in rows:
            result[str(row["target_id"])] = {
                "version": int(row["version"]),
                "proposalId": row["proposal_id"],
                "proposalRevision": int(row["revision"]),
                "componentHash": row.get("component_hash"),
                "contextHash": row.get("context_hash"),
                "previewPayload": row.get("preview_payload"),
                "proof": row.get("proof"),
            }
        return result

    def applied_supply(self, report_id: str, target_id: str,
                       *, snapshot: dict | None = None) -> dict | None:
        """当前版本下目标组件的供数记录（刷新恢复用，公共字段形状）。

        A4.3：优先走 (reportId, version≤current, targetId) 不可变凭据关联，
        且按当前定义的组件哈希核对来源（复审第九轮 C：恢复旧设计读回旧供数，
        不按「当前版本之前最近一条」回填）；仅在没有关联的旧数据上回退到
        可变的 ``supply_records.result_version``。
        """
        state = snapshot if snapshot is not None else self.read_current(report_id)
        version = int(state["version"])
        hashes = self._current_target_hashes(report_id, state["template"])
        if str(target_id) not in hashes:
            return None
        link = self._preview_for_version(report_id, target_id, version, hashes[str(target_id)])
        if link is not None and link.get("supply_id"):
            supply = self.store.get_supply(link["supply_id"])
            if supply is not None:
                return _public_supply(supply)
        if self.store.latest_restore_at_or_before(report_id, version) is not None:
            return None
        supply = self.store.supply_for_target_version(report_id, target_id, version)
        return _public_supply(supply)

    # ---------- 放弃 ----------

    def discard_proposal(self, report_id: str, user: str, proposal_id: str, expected_revision: int | None) -> dict:
        self.get_report(report_id, user)
        proposal = self.store.get_proposal(proposal_id)
        if proposal is None or proposal["report_id"] != report_id:
            raise ApplyRejected("草案不存在", code="PROPOSAL_NOT_FOUND")
        now_iso = clock.iso(clock.now())
        if expected_revision is not None and int(proposal["current_revision"]) != int(expected_revision):
            raise ApplyRejected(
                f"放弃的修订已过期：当前修订是 r{proposal['current_revision']}",
                code="STALE_REVISION",
            )
        with self.store.transaction() as conn:
            cursor = conn.execute(
                "UPDATE proposals SET status = 'DISCARDED', updated_at = ?"
                " WHERE proposal_id = ? AND status = 'WAITING_CONFIRMATION'"
                + (" AND current_revision = ?" if expected_revision is not None else ""),
                (now_iso, proposal_id, expected_revision) if expected_revision is not None else (now_iso, proposal_id),
            )
            if cursor.rowcount != 1:
                current = self.store.get_proposal(proposal_id) or {}
                raise ApplyRejected(
                    f"草案已不处于待确认状态（当前：{current.get('status')}），放弃失败",
                    code="STALE_REVISION",
                )
        return {"proposalId": proposal_id, "status": "DISCARDED", "discardedRevision": expected_revision}


def _verification_of(receipt_render: dict | None) -> dict:
    """A4.1：渲染验证状态——真实渲染成功才 verified；SKIPPED 明确未验证。"""
    status = (receipt_render or {}).get("status")
    if status == "ok":
        return {"status": "rendered", "verified": True,
                "chartCount": receipt_render.get("chartCount"),
                "screenshotRef": receipt_render.get("screenshotRef")}
    if status == "SKIPPED":
        return {"status": "skipped", "verified": False,
                "reason": (receipt_render or {}).get("reason") or "RENDERER_NOT_CONFIGURED"}
    if status == "FAILED":
        return {"status": "failed", "verified": False,
                "reason": (receipt_render or {}).get("reason") or "RENDER_FAILED"}
    return {"status": "unknown", "verified": False}


def _canonical(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _replace_section(template: dict, target_id: str, component_after: dict) -> dict:
    import copy

    new_template = copy.deepcopy(template)
    sections = new_template.get("sections") or []
    new_template["sections"] = [
        component_after if c.get("id") == target_id else c for c in sections
    ]
    return new_template


def request_id_of(snapshot: dict) -> str | None:
    return snapshot.get("requestId")


def _public_supply(supply: dict | None) -> dict | None:
    if not supply:
        return None
    return {
        "supplyId": supply.get("supply_id"),
        "window": supply.get("window"),
        "signatures": supply.get("signatures"),
        "results": supply.get("results"),
        "dataIdentity": supply.get("data_identity") or supply.get("dataIdentity"),
        "generatorVersion": supply.get("generator_version") or supply.get("generatorVersion"),
        "simulated": True,
    }


class ActorRequired(ValueError):
    """M03：空身份拒绝（AccessContext.actor 缺失）。"""


class IdempotencyConflict(RuntimeError):
    """M01：同键异内容拒绝。"""

    code = "IDEMPOTENCY_CONFLICT"


class SchemaInvalid(RuntimeError):
    """M09：结构错误（422，无写）。携带完整 issues。"""

    code = "REPORT_SCHEMA_INVALID"

    def __init__(self, errors: list[dict], issues: list[dict]) -> None:
        super().__init__("；".join(e.get("message") or "" for e in errors[:5]))
        self.errors = errors
        self.issues = issues


class CleanupRequired(RuntimeError):
    """M08：存在需清理的绑定影响且未确认。携带清理计划。"""

    code = "BINDING_CLEANUP_REQUIRED"

    def __init__(self, plan: dict) -> None:
        super().__init__("存在需清理的绑定影响，请确认清理计划后重新保存")
        self.plan = plan


class CleanupStale(RuntimeError):
    """M08：清理确认与当前基线/候选不匹配（409）。"""

    code = "BINDING_CLEANUP_STALE"


class SourceRevisionNotFound(KeyError):
    """M02：恢复来源修订不存在（404）。"""

    code = "REPORT_NOT_FOUND"

    def __init__(self, report_id: str, revision: int) -> None:
        super().__init__(f"恢复来源修订不存在：{report_id} v{revision}")


HEADING_OWNER_ID = "report-document-heading"


class ReportNotFound(KeyError):
    def __init__(self, report_id: str) -> None:
        super().__init__(f"报表不存在：{report_id}")
        self.report_id = report_id


class ReportForbidden(PermissionError):
    def __init__(self, report_id: str) -> None:
        super().__init__(f"无权访问报表：{report_id}")
        self.report_id = report_id


class TargetNotFound(KeyError):
    def __init__(self, report_id: str, target_id: str) -> None:
        super().__init__(f"目标组件不存在：{target_id}")
        self.report_id = report_id
        self.target_id = target_id


class ApplyRejected(RuntimeError):
    def __init__(self, message: str, code: str = "APPLY_REJECTED") -> None:
        super().__init__(message)
        self.code = code
