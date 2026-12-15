"""权威工作区：报表定义、版本与一致读回。

借鉴旧 ``session_fact_service`` 的"绑定草稿以工作区一次一致读取为准"
与 ``draft_workspace`` 的乐观锁版本比较思路，按新版单组件模型适配。
"""
from __future__ import annotations

import asyncio
import json

from typing import Any

from app.storage.sqlite_store import Store, VersionConflict
from app.services import clock
from app.services.component_contract import normalize_component
from app.services.simulated_data import apply_supply_to_component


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
        """一致读取当前版本与定义。"""
        record = self.get_report(report_id, user)
        definition = self.store.get_definition(report_id)
        return {
            "reportId": record["report_id"],
            "name": record["name"],
            "owner": record["owner"],
            "version": int(record["current_version"]),
            "confirmed": bool(record["confirmed"]),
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
        """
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
            link = self.store.latest_version_preview_at_or_before(
                report_id, target, int(from_version))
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
        # 复审第九轮（D）：**先核对报表访问权限，再查回执**——跨用户用同键重放
        # 必须被权限拒绝，而不是读回他人回执。
        record = self.get_report(report_id, user)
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
        if int(record["current_version"]) != int(base_version):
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
        component_hash = canonical_sha256(normalize_component(after))
        if proof.get("componentHash") and proof["componentHash"] != component_hash:
            raise ApplyRejected("试做凭据与候选内容不对应（componentHash 不一致）",
                                code="APPLY_PROOF_MISMATCH")
        if supply is not None and proof.get("supplyHash"):
            expected_supply_hash = canonical_sha256({
                "window": supply.get("window"), "signatures": supply.get("signatures"),
                "results": supply.get("results"), "dataIdentity": supply.get("data_identity"),
                "generatorVersion": supply.get("generator_version"),
            })
            if proof["supplyHash"] != expected_supply_hash:
                raise ApplyRejected("试做凭据与供数记录不对应（supplyHash 不一致）",
                                    code="APPLY_PROOF_MISMATCH")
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
        definition_changed = _canonical(before) != _canonical(normalize_component(after))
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

        with self.store.transaction() as conn:
            # 复审第九轮（D）：事务内确认幂等——两个同时到达的同键确认在 SQLite
            # 写事务串行化后，后者在此读到前者已提交的回执并原样返回（只写一次、
            # 回执相同）；同键但绑定不同修订/基线/内容仍按冲突拒绝。
            tx_existing = conn.execute(
                "SELECT * FROM apply_receipts WHERE idempotency_key = ?",
                (idempotency_key,)).fetchone()
            if tx_existing is not None:
                if (tx_existing["content_hash"] != content_hash
                        or tx_existing["proposal_id"] != proposal_id
                        or int(tx_existing["revision"] or 0) != int(revision)
                        or int(tx_existing["base_version"] or 0) != int(base_version)):
                    raise ApplyRejected(
                        "同一幂等键已绑定其他修订、基线或内容，拒绝重复使用",
                        code="IDEMPOTENCY_CONFLICT")
                receipt_payload = json.loads(tx_existing["receipt_json"] or "null")
                if receipt_payload is not None:
                    return receipt_payload
                raise ApplyRejected("同键回执已在提交中，请稍后重读", code="IDEMPOTENCY_CONFLICT")
            # 双重检查：事务内再核对一次当前版本与修订状态（原子状态约束）。
            row = conn.execute(
                "SELECT current_version, confirmed FROM reports WHERE report_id = ?", (report_id,)
            ).fetchone()
            if row is None or int(row["current_version"]) != int(base_version) or row["confirmed"]:
                raise ApplyRejected("状态已变化，应用被拒绝，请刷新后重试", code="BASELINE_CONFLICT")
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
                result_version = self.store.commit_version(
                    report_id, new_template,
                    f"应用展示草案 {proposal_id} r{revision}：{revision_row.get('summary') or ''}",
                    "proposal_apply", now_iso, expected_version=base_version, conn=conn,
                )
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
            self.store.insert_message(
                proposal["session_id"], "agent", apply_note,
                {"applyReceipt": receipt}, None, None, now_iso, conn=conn,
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
        # P1-3（复审）：凭据未通过真实渲染验证（SKIPPED/FAILED）且当前已配置
        # 渲染器时，对同一候选重新试渲染并更新凭据——否则草案按提示重新
        # 预览后仍停留在 SKIPPED，永远无法应用（死锁）。已验证凭据直接消费。
        if trial_receipt.get("proof") and payload and (
                render_status == "ok" or renderer is None):
            proof = trial_receipt["proof"]
            component_hash = canonical_sha256(normalize_component(revision_row["component_after"]))
            if proof.get("componentHash") and proof["componentHash"] != component_hash:
                raise ApplyRejected("固化凭据与候选内容不一致", code="PREVIEW_PROOF_MISMATCH")
            payload_hash = canonical_sha256(payload)
            if proof.get("previewPayloadHash") and proof["previewPayloadHash"] != payload_hash:
                raise ApplyRejected("固化预览载荷与凭据不一致", code="PREVIEW_PROOF_MISMATCH")
            supply_id = revision_row.get("supply_id")
            supply = self.store.get_supply(supply_id) if supply_id else None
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
        trial_receipt = {
            "trialId": outcome.proof.get("trialId"),
            "trialRevision": outcome.trial_revision,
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
        from app.services.preview_renderer import RenderInfraError
        from app.services.trial_service import canonical_sha256

        payload = revision_row.get("preview_payload") or {}
        # P1（第四轮复审补充）：重验证分支与普通预览共用固化凭据检查——
        # 载荷/候选与原凭据不一致时明确拒绝，避免第一次预览 rendered、
        # 第二次 Apply 才拒绝的错位。
        old_receipt_check = revision_row.get("trial_receipt") or {}
        old_proof_check = old_receipt_check.get("proof") or {}
        component_hash_check = canonical_sha256(normalize_component(revision_row["component_after"]))
        if old_proof_check.get("componentHash") and old_proof_check["componentHash"] != component_hash_check:
            raise ApplyRejected("固化凭据与候选内容不一致", code="PREVIEW_PROOF_MISMATCH")
        if old_proof_check.get("previewPayloadHash"):
            payload_hash_check = canonical_sha256(payload)
            if old_proof_check["previewPayloadHash"] != payload_hash_check:
                raise ApplyRejected("固化预览载荷与凭据不一致", code="PREVIEW_PROOF_MISMATCH")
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
            with self.store.transaction() as conn:
                self.store.insert_supply({
                    **restored, "proposal_id": proposal["proposal_id"], "revision": revision,
                    "created_at": clock.iso(clock.now())}, conn=conn)
            supply = restored
        target_id = str(proposal["target_id"])
        viewport = {"width": 480, "height": 270}
        render_input = {
            "payload": payload, "targetId": target_id,
            "rendererVersion": "trial-render-v1", "viewport": viewport,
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
        if not isinstance(render, dict) or render.get("status") != "ok":
            raise ApplyRejected(
                f"重新渲染未通过（状态：{(render or {}).get('status') or '未知'}）",
                code="PREVIEW_TRIAL_FAILED")
        # 核对修订仍有效后更新凭据：render 段换新，component/supply/载荷哈希原样保留。
        current_proposal = self.store.get_proposal(proposal["proposal_id"]) or {}
        if current_proposal.get("status") != "WAITING_CONFIRMATION" \
                or int(current_proposal.get("current_revision") or 0) != int(revision):
            raise ApplyRejected("修订已失效，重新验证取消", code="STALE_REVISION")
        old_receipt = revision_row.get("trial_receipt") or {}
        old_proof = old_receipt.get("proof") or {}
        proof = dict(old_proof)
        proof["renderInputHash"] = render.get("renderInputHash") or expected_input_hash
        render_view = {k: v for k, v in render.items()
                       if k in {"status", "rendererVersion", "viewport", "componentCount",
                                "chartCount", "seriesTypes", "errors", "screenshotRef",
                                "renderInputHash"}}
        trial_receipt = {
            "trialId": old_receipt.get("trialId"),
            "trialRevision": old_receipt.get("trialRevision"),
            "proof": proof,
            "render": render_view,
            "dependencyImpacts": old_receipt.get("dependencyImpacts"),
            "supplyIdentity": old_receipt.get("supplyIdentity"),
            "revalidated": True,
            "acceptedAt": clock.iso(clock.now()),
        }
        # D2：重验证在同一事务更新凭据+载荷+supply_id（指向原供数记录）。
        with self.store.transaction() as conn:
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

    def _current_target_hashes(self, report_id: str) -> dict[str, str]:
        """当前定义中各目标组件的规范化内容哈希（哈希感知供数选择用）。"""
        from app.services.trial_service import canonical_sha256
        definition = self.store.get_definition(report_id) or {}
        hashes: dict[str, str] = {}
        for section in definition.get("sections") or []:
            if isinstance(section, dict) and section.get("id"):
                hashes[str(section["id"])] = canonical_sha256(normalize_component(section))
        return hashes

    def _pick_previews_for_current(self, report_id: str, version: int) -> list[dict]:
        """哈希感知的逐目标凭据选择（复审第九轮 C）。

        每个目标优先取 ≤version 中**内容哈希与当前定义一致**的最新关联；
        没有哈希匹配时回退到无哈希的旧数据关联；哈希不同（如恢复旧设计后
        目标内容回到旧版）绝不继承较新版本的凭据。
        """
        hashes = self._current_target_hashes(report_id)
        rows = self.store.list_version_previews_at_or_before(report_id, version)
        picked: dict[str, dict] = {}
        for row in rows:  # 已按 version DESC
            target = str(row["target_id"])
            if target in picked:
                continue
            row_hash = row.get("component_hash")
            if row_hash and row_hash == hashes.get(target):
                picked[target] = row
            elif not row_hash and target not in picked:
                picked[target] = row  # 旧数据无哈希：保留原继承语义
        return list(picked.values())

    def applied_previews(self, report_id: str, user: str | None = None) -> dict:
        """§3.6/A4.3：当前版本按 targetId 的已应用预览凭据（公开 proof + 物化载荷）。

        其他组件未变时凭据沿旧版本继承；恢复旧设计后按**恢复来源版本**的
        内容哈希核对，不继承较新版本的凭据（复审第九轮 C）。
        """
        record = self.get_report(report_id, user)
        version = int(record["current_version"])
        rows = self._pick_previews_for_current(report_id, version)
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

    def applied_supply(self, report_id: str, target_id: str) -> dict | None:
        """当前版本下目标组件的供数记录（刷新恢复用，公共字段形状）。

        A4.3：优先走 (reportId, version≤current, targetId) 不可变凭据关联，
        且按当前定义的组件哈希核对来源（复审第九轮 C：恢复旧设计读回旧供数，
        不按「当前版本之前最近一条」回填）；仅在没有关联的旧数据上回退到
        可变的 ``supply_records.result_version``。
        """
        record = self.get_report(report_id)
        version = int(record["current_version"])
        link = self.store.latest_version_preview_at_or_before(
            report_id, target_id, version,
            component_hash=self._current_target_hashes(report_id).get(str(target_id)))
        if link is not None and link.get("supply_id"):
            supply = self.store.get_supply(link["supply_id"])
            if supply is not None:
                return _public_supply(supply)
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
