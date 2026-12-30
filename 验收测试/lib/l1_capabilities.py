# -*- coding: utf-8 -*-
"""第一层能力映射（任务书 §4）：CAP ID → 分支 → 实际测试节点。

- 能力 ID 来源复用 catalog.build_catalog()（270 项全量）。
- 本文件保存“测试对应关系”；预期值在实际测试中独立定义。
- 节点 ID 约定：
  * pytest：相对 backend/ 的 `tests/<file>.py::<name>[<param>]`
  * Node：`frontend/验证/<file>.test.cjs::<测试名>`
  * 一次参数化实例即一个分支节点；不允许整文件充当映射。
- layer2Only：只有完整用户链路（真实控件/hover/焦点/拖拽几何）才能证明的剩余检查点。
- blocker：真实产品缺口 / 定义不足 / 环境阻塞，与测试结果分开记录。

数据结构：CAPABILITIES = {capId: Capability(source, branches, layer2Only, blocker)}
Branch = (branchId, nodeId, requirement)
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 常用复用节点（既有回归，已核对断言）
REUSE = {
    "import-preserves": "tests/test_report_import.py::test_import_preserves_definition",
    "import-idempotent": "tests/test_report_import.py::test_import_is_idempotent",
    "import-conflict": "tests/test_report_import.py::test_import_conflict_preserves_existing_report",
    "target-isolation": "tests/test_component_design_acceptance.py::test_target_isolation",
    "missing-target": "tests/test_component_design_acceptance.py::test_missing_target_rejected",
    "expired-exec": "tests/test_component_design_acceptance.py::test_expired_execution_cannot_write",
    "duplicate-msg": "tests/test_chat_streaming.py::test_duplicate_message_runs_model_once",
    "msg-id-conflict": "tests/test_chat_streaming.py::test_message_id_conflict_via_stream",
    "http-delta": "tests/test_chat_streaming.py::test_real_http_delta_arrives_before_final",
    "disconnect-terminal": "tests/test_chat_streaming.py::test_disconnect_has_terminal_state",
    "status-read": "tests/test_chat_streaming.py::test_status_read_does_not_generate",
    "stream-fail": "tests/test_chat_streaming.py::test_stream_failure_preserves_candidate",
    "request-recovery": "tests/test_report_architecture_closure.py::test_request_recovery",
    "manual-workspace": "tests/test_report_architecture_closure.py::test_manual_workspace",
    "display-react-ctx": "tests/test_report_architecture_closure.py::test_display_react_context",
    "design-history": "tests/test_report_architecture_closure.py::test_design_history",
    "apply-exact-revision": "tests/test_report_architecture_closure.py::test_apply_exact_revision",
    "apply-idem-race": "tests/test_report_architecture_closure.py::test_apply_exact_revision_idempotent_race_and_cross_user",
    "binding-contract": "tests/test_report_architecture_closure.py::test_binding_contract",
    "bound-render-parity": "tests/test_report_architecture_closure.py::test_bound_render_parity",
    "bound-parity-restore": "tests/test_report_architecture_closure.py::test_bound_render_parity_restore_source_supply",
    "mock-supply-parity": "tests/test_report_architecture_closure.py::test_mock_supply_parity_sum_count_text_reducers",
    "sim-publish-run": "tests/test_report_architecture_closure.py::test_simulation_publish_run",
    "sim-publish-detail": "tests/test_report_architecture_closure.py::test_simulation_publish_run_detail_snapshot",
    "stop-before-write": "tests/test_report_architecture_closure.py::test_request_recovery_stop_before_candidate_write",
    "actor-stop-perm": "tests/test_report_architecture_closure.py::test_actor_scope_production_writes_and_stop_permission",
    "legacy-proof-recovery": "tests/test_report_architecture_closure.py::test_legacy_proof_recovery_supply_lost",
    "restart-migrated": "tests/test_component_capability_gaps.py::test_restart_reopens_migrated_db_safely",
    "applied-restores": "tests/test_component_design_acceptance.py::test_applied_data_restores_after_restart",
    "zero-vs-missing": "tests/test_component_capability_gaps.py::test_materialization_zero_vs_missing",
    "table-cols-format": "tests/test_component_capability_gaps.py::test_materialization_table_columns_and_format",
    "scatter-real-config": "tests/test_component_capability_gaps.py::test_materialization_scatter_real_config",
    "axis-legend-multicolor": "tests/test_component_capability_gaps.py::test_materialization_keeps_axis_titles_legend_multicolor",
    "two-slots-one-block": "tests/test_component_capability_gaps.py::test_materialization_two_slots_in_one_block",
    "slot-tokens-repeat": "tests/test_component_capability_gaps.py::test_slot_tokens_repeat_and_static",
    "nested-child-slot": "tests/test_component_capability_gaps.py::test_materialization_nested_child_slot",
    "shared-ref-delete": "tests/test_component_capability_gaps.py::test_binding_shared_reference_delete_keeps_others",
    "last-ref-delete": "tests/test_component_capability_gaps.py::test_binding_last_reference_delete_retained",
    "dangling-slot": "tests/test_component_capability_gaps.py::test_binding_dangling_slot_rejected",
    "semantic-diff": "tests/test_component_capability_gaps.py::test_binding_semantic_difference_not_silently_reused",
    "binding-null-semantic": "tests/test_component_capability_gaps.py::test_binding_null_and_semantic_change",
    "single-slot-isolation": "tests/test_component_capability_gaps.py::test_supply_single_slot_change_isolation",
    "explicit-window": "tests/test_component_capability_gaps.py::test_supply_explicit_absolute_window",
    "cross-midnight": "tests/test_component_capability_gaps.py::test_applied_cross_midnight_keeps_window",
    "summary-traceable": "tests/test_component_capability_gaps.py::test_supply_summary_traceable_to_same_data",
    "supply-table-line": "tests/test_component_capability_gaps.py::test_supply_table_matches_line_series",
    "supply-scatter": "tests/test_component_capability_gaps.py::test_supply_scatter_role_xy",
    "supply-heatmap": "tests/test_component_capability_gaps.py::test_supply_heatmap_role",
    "supply-sankey": "tests/test_component_capability_gaps.py::test_supply_sankey_role",
    "supply-radar": "tests/test_component_capability_gaps.py::test_supply_radar_role",
    "bound-preview-parity": "tests/test_component_capability_gaps.py::test_bound_preview_parity",
    "supply-only-apply": "tests/test_component_capability_gaps.py::test_supply_only_apply",
    "binding-full-chain": "tests/test_component_capability_gaps.py::test_binding_full_chain_apply_consistency",
    "static-noop": "tests/test_component_capability_gaps.py::test_static_noop_apply",
    "preview-same-comp": "tests/test_component_capability_gaps.py::test_preview_same_component",
    "skipped-revalidate": "tests/test_component_capability_gaps.py::test_skipped_preview_revalidate",
    "revalidate-fail": "tests/test_component_capability_gaps.py::test_revalidate_failure_keeps_receipt",
    "stale-revision-race": "tests/test_component_design_acceptance.py::test_stale_revision_and_discard_race",
    "apply-exact-accept": "tests/test_component_design_acceptance.py::test_apply_is_exact_and_idempotent",
    "failure-retry": "tests/test_component_design_acceptance.py::test_failure_preserves_state_and_retry",
    "style-preserve": "tests/test_component_design_acceptance.py::test_preview_and_style_change_preserve_data",
    "clarify-original": "tests/test_component_design_acceptance.py::test_clarification_follows_original_target",
    "new-request-after-apply": "tests/test_component_design_acceptance.py::test_new_request_after_apply_inherits_valid_conditions",
    "multiturn-proposal": "tests/test_trial_workspace.py::test_multiturn_starts_from_valid_proposal",
    "internal-nested": "tests/test_trial_workspace.py::test_internal_content_and_nested_layout",
    "stale-cancel-trial": "tests/test_trial_workspace.py::test_stale_and_cancelled_trial_cannot_publish",
    "trial-preview-exact": "tests/test_trial_react_acceptance.py::test_preview_apply_and_restart_are_exact",
    "clarify-resume": "tests/test_react_workflow.py::test_clarification_resumes_original_task",
    "direct-reply": "tests/test_react_workflow.py::test_direct_reply_preserves_business_state",
    "matrix-directed": "tests/test_eval_contract_matrix.py::test_type_transition_directed",
    "matrix-same": "tests/test_eval_contract_matrix.py::test_type_transition_same_no_change",
    "matrix-incompat": "tests/test_eval_contract_matrix.py::test_transition_rejects_incompatible_slot_shape",
    "matrix-layout": "tests/test_eval_contract_matrix.py::test_transition_rejects_layout_change",
    "render-nonchart-err": "tests/test_eval_review_regressions.py::test_actual_renderer_rejects_non_chart_errors",
    "nested-text-contract": "tests/test_eval_review_regressions.py::test_nested_text_background_contract",
    "p04-authoritative": "tests/test_eval_review_regressions.py::test_current_question_authoritative_view",
    "renderer-normalize": "tests/test_trial_renderer.py::test_renderer_normalizes_worker_status_case",
    "render-parity": "tests/test_trial_renderer.py::test_real_renderer_materialization_parity",
}

# 新增原子节点（本轮交付）
CHART = "tests/test_l1_chart_operations.py::"
CONTENT = "tests/test_l1_content_operations.py::"
SLOT = "tests/test_l1_slot_binding_operations.py::"
RENDER = "tests/test_l1_real_render_operations.py::"
WSJS = "frontend/验证/l1-workspace-operations.test.cjs::"
DSJS = "frontend/验证/l1-design-save.test.cjs::"
PUB = "tests/test_l1_publication_operations.py::"
PUBJS = "frontend/验证/l1-publication-operations.test.cjs::"
RDJS = "frontend/验证/l1-rendering-operations.test.cjs::"
UIJS = "frontend/验证/l1-local-ui-operations.test.cjs::"


@dataclass
class Branch:
    branch_id: str
    node: str              # 完整 nodeId（相对 repo 根）
    requirement: str


@dataclass
class Capability:
    cap_id: str
    group: str
    source: str
    branches: list = field(default_factory=list)      # [Branch]
    layer2_only: list = field(default_factory=list)   # [(branchId, reason)]
    blocker: str = ""

    def node_ids(self) -> list:
        return [b.node for b in self.branches]


def B(branch_id, node, requirement=""):
    return Branch(branch_id, node, requirement)


def _build() -> dict:
    caps: dict[str, Capability] = {}

    def add(cap_id, group, source, branches, layer2=None, blocker=""):
        caps[cap_id] = Capability(cap_id, group, source, branches, layer2 or [], blocker)

    # ---------------- W 工作台（21） ----------------
    W_SRC = "frontend/app.js beginNew/commit/prepareReportForAssistant；canvas-layout.js；canvas-drag.js"
    add("CAP.W01", "W", "app.js beginNew + backend test_report_import",
        [B("create-meta", REUSE["import-preserves"], "新建元信息/定义保留"),
         B("idempotent", REUSE["import-idempotent"], "幂等导入")],
        layer2=[("ui-refresh", "页面刷新不丢=第二层")])
    add("CAP.W02", "W", "frontend app.js 表单编辑/编码重复校验",
        [B("meta-edit", WSJS + "CAP.W02/meta-edit", "改名只改预期字段（前端语义）"),
         B("duplicate-required", REUSE["manual-workspace"], "服务端保存冲突/必填保护"),
         B("access-isolation", "tests/test_latest_design_save.py::test_a1_identity_and_read_guards", "不同用户访问同一报表核对权限：bob 读详情/会话/按消息查请求均 403，消息计数与版本不变")],
        layer2=[("ui-form-errors", "编码重复/必填的控件反馈=第二层")])
    add("CAP.W03", "W", "app.js loadDemo/importReport",
        [B("import-mapping", REUSE["import-preserves"], "来源ID映射，不用POL-001当serverId"),
         B("identity-guards", "tests/test_latest_design_save.py::test_a1_identity_and_read_guards", "报表使用真实 serverId：伪造 body.owner 不覆盖认证身份、空身份 401 ACTOR_REQUIRED、生产未配认证读写 501 fail-closed"),
         B("legacy-migration", "tests/test_latest_design_save.py::test_migration_and_access_isolation", "旧库迁移幂等保留历史修订与会话归属（alice）；个人会话按 report+mode+user 隔离、GET 不创建会话")],
        layer2=[("ui-open", "列表/详情打开行为=第二层")])
    add("CAP.W04", "W", "app.js navigate/loadDemo",
        [B("ownership", REUSE["target-isolation"], "选择、保存事实与报表归属"),
         B("cross-report", REUSE["display-react-ctx"], "跨报表回包归属")],
        layer2=[("ui-nav", "返回/再开的控件行为=第二层")])
    add("CAP.W05", "W", "app.js 切换 + report-assistant 归属",
        [B("isolation", REUSE["target-isolation"], "请求目标固定、切目标隔离"),
         B("ctx", REUSE["display-react-ctx"], "上下文归属")],
        layer2=[("ui-switch", "切换控件行为=第二层")])
    add("CAP.W06", "W", "canvas-layout.js selectReportComponent",
        [B("select-toggle", WSJS + "CAP.W06/select-toggle", "同名不同ID定位准确/aria同步")])
    add("CAP.W07", "W", "report-heading.js / canvas-layout REPORT_HEADING_ID + Schema 矩阵",
        [B("heading-identity", REUSE["design-history"], "标题固定身份（服务端保存/恢复）"),
         B("schema-18", "tests/test_latest_design_save.py::test_schema_and_heading_matrix", "18 类组件逐型保存往返：类型/关键配置逐项读回+标题身份（逐实例冻结核对）"),
         B("schema-reject", "tests/test_latest_design_save.py::test_schema_matrix_rejections", "重复ID/越界/重叠/嵌套深度/字号300/javascript URL/内层越界/内层重叠/失效引用/未知预设 → 422 零写入"),
         B("schema-ref", "tests/test_latest_design_save.py::test_schema_placeholder_and_final_references", "合法空图片占位与 custom 网格往返；畸形 grid/残留展示引用/非法内层布局 422 带路径且零增版")],
        layer2=[("ui-heading-edit", "标题人工编辑控件=第二层")])
    add("CAP.W08", "W", "canvas-layout.js createCellComponent",
        [B("create-cell", WSJS + "CAP.W08/create-cell", "1x1落sections并持久化"),
         B("occupied-rejected", WSJS + "CAP.W08/occupied-rejected", "占位格拒绝"),
         B("types-persist", REUSE["internal-nested"], "类型/默认配置持久化（试做入口）")],
        layer2=[("ui-dialog", "新增弹窗/18类型下拉=第二层")])
    add("CAP.W09", "W", "app.js delete-component（commit sections filter）",
        [B("delete-target", WSJS + "CAP.W09/delete", "只删目标，其余保留")],
        layer2=[("ui-confirm", "确认弹窗/取消零变更=第二层")])
    add("CAP.W10", "W", "canvas-layout.js reportGrid 预设",
        [B("grid-presets", WSJS + "CAP.W10-W11/grid", "预设行列")]
        , layer2=[("ui-fit", "原卡容纳/不可容纳的画布表现=第二层")])
    add("CAP.W11", "W", "canvas-layout.js reportGrid custom 边界",
        [B("custom-grid", WSJS + "CAP.W10-W11/grid", "自定义行列边界（24上限）")],
        layer2=[("ui-reject", "非法值控件拒绝=第二层")])
    add("CAP.W12", "W", "canvas-drag.js orderedMoveLayout（拖动落位语义）",
        [B("move-recompute", WSJS + "CAP.W13/auto-reflow", "拖到新位坐标重算")],
        layer2=[("ui-drag", "拖拽手势/刷新一致=第二层")])
    add("CAP.W13", "W", "canvas-drag.js orderedMoveLayout 自动重排",
        [B("auto-reflow", WSJS + "CAP.W13/auto-reflow", "受影响卡确定结果，无丢失/重叠"),
         B("no-fit-null", WSJS + "CAP.W13/no-fit-null", "放不下返回null不丢卡")])
    add("CAP.W14", "W", "canvas-layout.js boundedResize 八方向",
        [B("resize-8dir", WSJS + "CAP.W14/bounded-resize", "八方向几何正确"),
         B("min-size", WSJS + "CAP.W14/min-size", "最小尺寸/边界夹紧"),
         B("collision", WSJS + "CAP.W14/collision", "重叠检测")],
        layer2=[("ui-handles", "拖拽手柄交互=第二层")])
    add("CAP.W15", "W", "canvas-layout.js keydown 方向键（boundedResize ±1）",
        [B("arrow-nudge", WSJS + "CAP.W15/arrow-nudge", "生产keydown处理器±1步进并commit"),
         B("collision-nudge", WSJS + "CAP.W14/collision", "边界/重叠拒绝")],
        layer2=[("ui-focus", "焦点/组合键=第二层")])
    add("CAP.W16", "W", "canvas-layout.js cancelComponentResize",
        [B("cancel-restore", WSJS + "CAP.W16/cancel-restore", "取消恢复起始几何且不落版本")],
        layer2=[("ui-esc-blur", "失焦触发路径=第二层")])
    add("CAP.W17", "W", "app.js setCanvasFullscreen",
        [B("fullscreen-toggle", WSJS + "CAP.W17/fullscreen", "进入/退出全屏且定义版本不变")],
        layer2=[("chart-resize", "图表resize后完整不遮挡=真实布局=第二层")])
    add("CAP.W18", "W", "app.js enqueueReportSave 保存队列 + 旧兼容路由 definitions",
        [B("save-persist", REUSE["manual-workspace"], "成功持久化"),
         B("save-conflict", "tests/test_latest_design_save.py::test_save_idempotency_order", "真实保存 CAS：首次过期同内容 409 且无成功回执/同键异内容 409/已锁重放返回原回执（原导入冲突回归保留在 W01/K23）"),
         B("queue-serial", DSJS + "CAP.W18/serial-server-version", "同报表串行第二次保存用队列观察到的服务端版本（断言 POST baseVersion=5 而非入参1/回包9）"),
         B("queue-isolation", DSJS + "CAP.W18/report-isolation", "不同报表保存队列相互隔离（A 挂起时 B 独立完成）"),
         B("conflict-block", DSJS + "CAP.W18/conflict-block-queue", "冲突后同报表队列阻断（SAVE_BLOCKED）且零额外写请求"),
         B("receipt-recovery", DSJS + "CAP.W18/receipt-recovery-5xx", "提交后丢响应（5xx）按原 requestId 查回执且只写一次（断言 GET by-request URL 与 POST 计数）"),
         B("receipt-source", DSJS + "CAP.W18/receipt-source-restore", "恢复丢响应回执查询携带正确来源（断言 restore_of_version=3）且本地应用服务端模板"),
         B("legacy-fingerprint", "tests/test_latest_design_save.py::test_a2_settings_chain_and_legacy_fingerprint", "旧协议保存缺省继承设置、原指纹重放返回原回执（含模板同修订）、双键/异令牌/异设置 409、noop 并发恰一条回执"),
         B("cas-rollback", "tests/test_latest_design_save.py::test_save_cas_and_rollback", "双连接竞争恰一成功；同键并发冲突前核对返回原回执；依赖/回执/commit 失败整笔回滚且连接可复用"),
         B("rollback-nesting", "tests/test_latest_design_save.py::test_a2_rollback_only_nesting", "嵌套事务 rollback-only：内层失败被外层捕获后失败部分与后续写均不提交，连接可再次写")],
        layer2=[("ui-cancel", "取消按钮=第二层")])
    add("CAP.W19", "W", "app.js download/export",
        [B("export-roundtrip", WSJS + "CAP.W19/export-roundtrip", "生产download载荷=设计内容、无凭据、可再导入")],
        layer2=[("ui-download", "下载文件行为=第二层")])
    add("CAP.W20", "W", "app.js 捕获阶段 lock/reopen + POST /smartReport/design/confirm,reopen",
        [B("page-lock", WSJS + "CAP.W20/local-report-no-network", "纯本地报表保留原 lock/reopen 语义且零网络请求"),
         B("server-confirm", WSJS + "CAP.W20/server-confirm-post", "服务端报表确认锁定走真实 POST confirm（旧页面不发请求=红例已证）；令牌=权威 rowVersion、user 查询参数、唯一 requestId；已锁态重复确认零 POST"),
         B("server-reopen", WSJS + "CAP.W20/server-reopen-post", "另开草稿走真实 POST reopen 并恢复编辑（createCellComponent 真实可用）"),
         B("confirmed-persist", "tests/test_latest_design_save.py::test_confirm_reopen_row_version_only", "服务端 confirm/reopen 只推行版本不增修订（断言 list_versions 不变），CONFIRMED 下首次保存 409 REPORT_STATE_CONFLICT；同请求重放 replayed=true 不重复增行版本"),
         B("server-authoritative", WSJS + "CAP.W20/server-authoritative", "服务端确认态权威读回：实际消费 fetched（rowVersion/身份断言）+applyServerReportState 映射本地锁态并关闭编辑入口"),
         B("queue-serial", WSJS + "CAP.W20/queue-settle-then-lock", "与保存队列串行：保存未完成时零提前确认请求；完成后令牌=保存后权威行版本"),
         B("save-conflict-stop", WSJS + "CAP.W20/save-fail-stops-lock", "保存失败/冲突时确认锁定停止且零确认请求"),
         B("stale-token", WSJS + "CAP.W20/stale-token-409", "409 REPORT_STATE_CONFLICT 不假成功不盲重发"),
         B("uncertain-readback", WSJS + "CAP.W20/uncertain-network-readback", "提交后网络异常→权威读回核对按真实状态收尾，只发一次 POST"),
         B("uncertain-retry", WSJS + "CAP.W20/uncertain-retry-same-id", "读回未提交后恰一次自动重试且复用原 requestId 与载荷"),
         B("state-fail-guards", WSJS + "CAP.W20/business-fail-no-fake-success", "HTTP 200 业务失败不假成功不重发；失败保留编辑现场"),
         B("wrong-response", WSJS + "CAP.W20/wrong-report-response", "错报表回包拒绝且现场保留"),
         B("late-guard", WSJS + "CAP.W20/late-response-guard", "等待确认期间切换现场：迟到成功不覆盖新现场（服务端读回为准）"),
         B("double-click", WSJS + "CAP.W20/double-click-once", "在途双击只发一次（在途守卫+按钮禁用）"),
         B("dialog-content-advanced", WSJS + "CAP.W20/dialog-v2-external-v3", "弹窗已看 v2，外端提交改变组件的 v3，零确认 POST、保留现场"),
         B("dialog-background-advanced", WSJS + "CAP.W20/dialog-drift-background", "仅报表背景变化也拒绝确认，零 POST"),
         B("dialog-heading-advanced", WSJS + "CAP.W20/dialog-drift-heading", "仅报表标题配置变化也拒绝确认，零 POST"),
         B("dialog-accent-advanced", WSJS + "CAP.W20/dialog-drift-accent", "仅报表主题色变化也拒绝确认，零 POST"),
         B("dialog-equivalent-content", WSJS + "CAP.W20/dialog-same-content", "默认值和对象键顺序差异归一化后仍可锁定，并使用权威行版本"),
         B("external-locked", WSJS + "CAP.W20/external-locked-sync", "外端已锁定时权威读回并同步，零确认 POST"),
         B("uncertain-disconnect", WSJS + "CAP.W20/uncertain-disconnect", "断网但后台已经提交时，读回同步且只发一次 POST"),
         B("uncertain-timeout", WSJS + "CAP.W20/uncertain-timeout", "超时但后台已经提交时，读回同步且只发一次 POST"),
         B("uncertain-parse", WSJS + "CAP.W20/uncertain-parse", "回包解析失败但后台已经提交时，读回同步且只发一次 POST"),
         B("same-baseline-retry", WSJS + "CAP.W20/uncommitted-retry-once", "读回证明未提交且基线相同才复用请求 ID 重试一次"),
         B("retry-uncertain-stop", WSJS + "CAP.W20/second-uncertain-verify-only", "重试结果仍不确定时提示待核对，零第三次提交"),
         B("readback-unavailable", WSJS + "CAP.W20/readback-fail-verify-pending", "无法读回时不盲目重发，提示待核对"),
         B("dialog-cancel", WSJS + "CAP.W20/dialog-cancel-zero", "取消确认弹窗后无状态修改请求"),
         B("invalid-receipt-token", WSJS + "CAP.W20/null-rowversion-response", "回执行版本 null 不作为成功"),
         B("browser-e2e", "tests/test_l1_w20_browser.py::test_server_lock_reopen_persists", "真实浏览器：可见按钮 confirm/reopen；两次重开状态来自后台；POST 恰各一次；截图与 Store 持久核验")],
        layer2=[("ui-lock", "确认弹窗控件=第二层")])
    add("CAP.W21", "W", "app.js undo/restore 捕获阶段处理器 + backend restore",
        [B("local-undo", WSJS + "CAP.W21/undo-restore", "本地撤销取倒数第二版本语义"),
         B("undo-handler", DSJS + "CAP.W21/undo-handler-server", "生产undo处理器实跑：历史 GET /versions/1 + 恢复保存载荷（baseVersion=动作基线2、restoreOfVersion=1）+ afterSuccess 生效"),
         B("undo-fixed-baseline", DSJS + "CAP.W21/undo-fixed-baseline", "等待历史 GET 期间版本推进到 9，保存载荷仍用动作基线 2（恢复及清理重提保留真实动作基线）"),
         B("ownership-guard", DSJS + "CAP.W21/undo-ownership-guard", "等待历史 GET 期间切换代次：失效保护零保存（断言零 POST、现场不变）"),
         B("undo-queue-race", DSJS + "CAP.W21/undo-queue-race", "持有历史 GET 期间普通保存推进队列版本到 3（释放顺序可证）；恢复 POST 用动作基线 2+restoreOfVersion 1；服务端按 v3 拒绝后恰一次请求、现场未被覆盖、无隐式重试"),
         B("server-restore", REUSE["bound-parity-restore"], "服务端恢复继承供数")])

    # ---------------- G（8） ----------------
    G_SRC = "report-components.js / component_contract / backend content ops"
    add("CAP.G01", "G", G_SRC + " title",
        [B("rename-title", CONTENT + "test_custom_and_general_operations", "标题改目标title")])
    add("CAP.G02", "G", G_SRC + " showTitle",
        [B("hide-title", CONTENT + "test_custom_and_general_operations", "showTitle=False 契约+渲染")],
        layer2=[("ui-visible", "实际标题可见性=第二层")])
    add("CAP.G03", "G", G_SRC + " showFrame",
        [B("hide-frame", CONTENT + "test_custom_and_general_operations", "showFrame=False")],
        layer2=[("ui-frame", "底框可见性=第二层")])
    add("CAP.G04", "G", "component_contract SUPPORTED_COMPONENT_TYPES",
        [B("directed-306", REUSE["matrix-directed"], "306有向转换"),
         B("same-18", REUSE["matrix-same"], "18同型无变化"),
         B("incompat-slot", REUSE["matrix-incompat"], "不兼容槽位拒绝"),
         B("layout-guard", REUSE["matrix-layout"], "layout保护")])
    add("CAP.G05", "G", "component-background.js / image-components",
        [B("bg-reject", REUSE["render-nonchart-err"], "背景资源错误真实渲染拒绝")],
        layer2=[("bg-positive", "合法背景图后台渲染正例=PRODUCT_GAP（同源页面正例已由I01真实Chrome覆盖；worker新context不可读IndexedDB=既有缺口）")],
        blocker="后台渲染 worker 新 context 不可读 IndexedDB 图片资源（既有登记缺口）")
    add("CAP.G06", "G", "report-agent 只读答复",
        [B("readonly-reply", REUSE["direct-reply"], "零草案/零版本")],
        layer2=[("fact-accuracy", "咨询事实正确性=第二层")])
    add("CAP.G07", "G", "report-agent 只读答复",
        [B("explain-reply", REUSE["direct-reply"], "不暗改图型")],
        layer2=[("fact-accuracy", "解释事实正确性=第二层")])
    add("CAP.G08", "G", "report-agent 问候分支",
        [B("greeting-reply", REUSE["direct-reply"], "不凭问候生成候选"),
         B("no-target", REUSE["missing-target"], "未选目标拒绝")])

    # ---------------- C（51） ----------------
    C_SRC = "frontend report-components.js + simulated_data._chart_options_for"
    chart = {
        "CAP.C01": [("gauge-range", CHART + "test_chart_atomic[CAP.C39/gauge-range]"),
                    ("pointer", CHART + "test_chart_atomic[CAP.C40/gauge-pointer]"),
                    ("progress", CHART + "test_chart_atomic[CAP.C41/gauge-progress]"),
                    ("axis-label", CHART + "test_chart_atomic[CAP.C42/gauge-axis-label]"),
                    ("render", RENDER + "test_render_c01_gauge", "仪表盘真实实例：量程/当前值/指针/进度")],
        "CAP.C02": [("area-toggle", CHART + "test_chart_c02_area_toggle"),
                    ("render-128", RENDER + "test_render_tail128_full_data")],
        "CAP.C03": [("bar-basics", CHART + "test_chart_atomic[CAP.C28/bar-width]"),
                    ("stack", CHART + "test_chart_atomic[CAP.C30/stack]"),
                    ("render-stack", RENDER + "test_render_c30_stack_and_multi_series")],
        "CAP.C04": [("bar-h", CHART + "test_chart_c04_horizontal_bar_axis_pairing", "横向条形轴与数据按位配对"),
                    ("render", RENDER + "test_render_c04_horizontal_bar", "真实实例纵类目/横数值配对")],
        "CAP.C05": [("pie-zero", CHART + "test_chart_atomic[CAP.C35/pie-center]"),
                    ("label", CHART + "test_chart_atomic[CAP.C36/pie-label]")],
        "CAP.C06": [("radius", CHART + "test_chart_atomic[CAP.C34/donut-radius]")],
        "CAP.C07": [("symbol-size", CHART + "test_chart_atomic[CAP.C38/scatter-symbol-size]"),
                    ("supply", REUSE["supply-scatter"]),
                    ("materialize", REUSE["scatter-real-config"])],
        "CAP.C08": [("stack", CHART + "test_chart_atomic[CAP.C30/stack]")],
        "CAP.C09": [("visual-map", CHART + "test_chart_atomic[CAP.C44/visual-map-colors]"),
                    ("supply", REUSE["supply-heatmap"])],
        "CAP.C10": [("add-link", CHART + "test_chart_atomic[CAP.C45/sankey-add-link]"),
                    ("node-gap", CHART + "test_chart_atomic[CAP.C46/sankey-node-gap]"),
                    ("label", CHART + "test_chart_atomic[CAP.C47/sankey-label]"),
                    ("supply", REUSE["supply-sankey"])],
        "CAP.C11": [("rose-type", CHART + "test_chart_atomic[CAP.C37/rose-type]")],
        "CAP.C12": [("indicator-max", CHART + "test_chart_atomic[CAP.C43/radar-indicator-max]"),
                    ("supply", REUSE["supply-radar"])],
        "CAP.C13": [("sort", CHART + "test_chart_atomic[CAP.C48/funnel-sort]"),
                    ("orient", CHART + "test_chart_atomic[CAP.C49/funnel-orient]"),
                    ("gap", CHART + "test_chart_atomic[CAP.C50/funnel-gap]")],
    }
    for cap_id, branches in chart.items():
        add(cap_id, "C", C_SRC,
            [B(b[0], b[1], f"{cap_id} 图型特有分支") for b in branches])

    add("CAP.C14", "C", "options.series[*].lineStyle/itemStyle color",
        [B("series-color", CHART + "test_chart_atomic[CAP.C14/series-color]", "第一条红"),
         B("second-unchanged", CHART + "test_chart_atomic[CAP.C14/series-color-second-unchanged]", "第二条别动"),
         B("render-color", RENDER + "test_render_c14_color_and_second_series", "真实渲染两系列"),
         B("binding-keep", REUSE["bound-render-parity"], "带绑定改色保留")])
    add("CAP.C15", "C", "options.legend.show",
        [B("legend-show", CHART + "test_chart_atomic[CAP.C15/legend-show]", "显示/隐藏"),
         B("keep", REUSE["axis-legend-multicolor"], "供数物化保留图例")],
        layer2=[("ui-visible", "实际可见/hover=第二层")])
    add("CAP.C16", "C", "options.tooltip",
        [B("tooltip", CHART + "test_chart_atomic[CAP.C16/tooltip]", "tooltip配置"),
         B("keep", REUSE["axis-legend-multicolor"], "物化保留")],
        layer2=[("hover-hit", "真实hover命中=第二层")])
    add("CAP.C17", "C", "options.title",
        [B("inner-title", CHART + "test_chart_atomic[CAP.C17/inner-title]", "图内标题≠卡片标题")])
    add("CAP.C18", "C", "options.xAxis/yAxis.name",
        [B("axis-names", CHART + "test_chart_atomic[CAP.C18/axis-names]", "轴标题"),
         B("keep", REUSE["axis-legend-multicolor"], "物化保留")])
    add("CAP.C19", "C", "options.xAxis.axisLabel.fontSize",
        [B("label-size", CHART + "test_chart_atomic[CAP.C19/axis-label-size]", "只改预期轴标签")])
    add("CAP.C20", "C", "options.xAxis.axisLine",
        [B("axis-line", CHART + "test_chart_atomic[CAP.C20/axis-line-hide]", "轴线隐藏，标签保留")])
    add("CAP.C21", "C", "options.xAxis.axisTick",
        [B("axis-tick", CHART + "test_chart_atomic[CAP.C21/axis-tick]", "刻度显示")])
    add("CAP.C22", "C", "options.yAxis.splitLine",
        [B("split-line", CHART + "test_chart_atomic[CAP.C22/split-line-color]", "网格线颜色")])
    add("CAP.C23", "C", "options.xAxis.axisLabel.rotate",
        [B("rotate", CHART + "test_chart_atomic[CAP.C23/axis-rotate]", "45度倾斜")])
    add("CAP.C24", "C", "options.series[*].smooth",
        [B("smooth", CHART + "test_chart_atomic[CAP.C24/smooth]", "平滑生效，数据保持")])
    add("CAP.C25", "C", "options.series[*].lineStyle.width",
        [B("set-width", CHART + "test_chart_atomic[CAP.C25/line-width-2to3]", "线宽2→3"),
         B("render-width", RENDER + "test_render_c25_line_width", "真实实例线宽3"),
         B("keep-on-supply", REUSE["axis-legend-multicolor"], "填数后原线宽保持")])
    add("CAP.C26", "C", "options.series[*].symbol/symbolSize",
        [B("symbol-size", CHART + "test_chart_atomic[CAP.C26/symbol-size]", "圆点+大小")])
    add("CAP.C27", "C", "options.series[*].areaStyle",
        [B("area", CHART + "test_chart_atomic[CAP.C27/area-style]", "半透明面积")])
    add("CAP.C28", "C", "options.series[*].barWidth",
        [B("bar-width", CHART + "test_chart_atomic[CAP.C28/bar-width]", "柱宽20")])
    add("CAP.C29", "C", "options.series[*].itemStyle.borderRadius",
        [B("bar-radius", CHART + "test_chart_atomic[CAP.C29/bar-radius]", "顶部圆角6")])
    add("CAP.C30", "C", "options.series[*].stack",
        [B("stack", CHART + "test_chart_atomic[CAP.C30/stack]", "堆叠分组"),
         B("render-stack", RENDER + "test_render_c30_stack_and_multi_series", "真实渲染")])
    add("CAP.C31", "C", "options.series 增系列",
        [B("add-series", CHART + "test_chart_c31_add_series_with_data", "新系列+原温度不变")])
    add("CAP.C32", "C", "options.series 删展示系列",
        [B("remove-series", CHART + "test_chart_c32_remove_series_keeps_slot", "槽/绑定不丢")])
    add("CAP.C33", "C", "options.series 排序",
        [B("reorder", CHART + "test_chart_atomic[CAP.C33/series-order]", "颜色/名称/数据对应")])
    add("CAP.C34", "C", "options.series[*].radius",
        [B("radius", CHART + "test_chart_atomic[CAP.C34/donut-radius]", "环半径")])
    add("CAP.C35", "C", "options.series[*].center",
        [B("center", CHART + "test_chart_atomic[CAP.C35/pie-center]", "中心位移")])
    add("CAP.C36", "C", "options.series[*].label",
        [B("label", CHART + "test_chart_atomic[CAP.C36/pie-label]", "名称+百分比标签")])
    add("CAP.C37", "C", "options.series[*].roseType",
        [B("rose", CHART + "test_chart_atomic[CAP.C37/rose-type]", "玫瑰面积模式")])
    add("CAP.C38", "C", "options.series[*].symbolSize 第三维",
        [B("bubble-size", CHART + "test_chart_atomic[CAP.C38/scatter-symbol-size]", "气泡大小")])
    add("CAP.C39", "C", "options.series[*].min/max",
        [B("gauge-range", CHART + "test_chart_atomic[CAP.C39/gauge-range]", "范围0-150")])
    add("CAP.C40", "C", "options.series[*].pointer",
        [B("pointer", CHART + "test_chart_atomic[CAP.C40/gauge-pointer]", "指针隐藏")])
    add("CAP.C41", "C", "options.series[*].progress",
        [B("progress", CHART + "test_chart_atomic[CAP.C41/gauge-progress]", "进度环加粗")])
    add("CAP.C42", "C", "options.series[*].axisLabel",
        [B("axis-label", CHART + "test_chart_atomic[CAP.C42/gauge-axis-label]", "刻度文字")])
    add("CAP.C43", "C", "options.radar.indicator",
        [B("indicator", CHART + "test_chart_atomic[CAP.C43/radar-indicator-max]", "能效上限120")])
    add("CAP.C44", "C", "options.visualMap",
        [B("visual-map", CHART + "test_chart_atomic[CAP.C44/visual-map-colors]", "低蓝高红")])
    add("CAP.C45", "C", "options.series[*].links/data",
        [B("add-link", CHART + "test_chart_atomic[CAP.C45/sankey-add-link]", "新增流+旧流完整")])
    add("CAP.C46", "C", "options.series[*].nodeGap",
        [B("node-gap", CHART + "test_chart_atomic[CAP.C46/sankey-node-gap]", "间距4")])
    add("CAP.C47", "C", "options.series[*].label.position",
        [B("label", CHART + "test_chart_atomic[CAP.C47/sankey-label]", "节点内标签")])
    add("CAP.C48", "C", "options.series[*].sort",
        [B("sort", CHART + "test_chart_atomic[CAP.C48/funnel-sort]", "升序")])
    add("CAP.C49", "C", "options.series[*].orient",
        [B("orient", CHART + "test_chart_atomic[CAP.C49/funnel-orient]", "横向")])
    add("CAP.C50", "C", "options.series[*].gap",
        [B("gap", CHART + "test_chart_atomic[CAP.C50/funnel-gap]", "层间距5")])
    add("CAP.C51", "C", "options.grid.left",
        [B("grid-left", CHART + "test_chart_atomic[CAP.C51/grid-left]", "左留白增10")])

    # ---------------- M（21） ----------------
    M_SRC = "frontend data-components.js + backend content ops"
    add("CAP.M01", "M", M_SRC, [B("add-item", CONTENT + "test_metric_operations_matrix", "新增指标+原项保留"),
                                B("dynamic-with-supply", CONTENT + "test_m01_metric_with_supply", "20261222：动态总功率——仅多一个稳定 ID、原名/kW、合法槽+引用、带数载荷取自该槽模拟结果、供数基准切换跟随（固定值伪装动态被揭穿）、确认前零写入；七个反例经同一比较函数必败"),
                                B("power-visible", RENDER + "test_m01_power_visible", "20261222：真实 Chrome 首次渲染——总功率名称/数值(127.3)/kW 可见；0 渲染为 0 非缺失占位")])
    add("CAP.M02", "M", M_SRC, [B("delete-item", CONTENT + "test_metric_operations_matrix", "只删指定项")])
    add("CAP.M03", "M", M_SRC, [B("reorder", CONTENT + "test_metric_operations_matrix", "移序随项"),
                                B("reorder-identity", CONTENT + "test_m03_reorder_identity_counterexamples", "20261222：对调双方逐字段随项移动；移动只换 ID 的伪装经同一判据必败")])
    add("CAP.M04", "M", M_SRC, [B("rename", CONTENT + "test_metric_operations_matrix", "改名值单位不动")])
    add("CAP.M05", "M", M_SRC, [B("static-12.5", CONTENT + "test_metric_operations_matrix", "静态值12.5"),
                                B("dynamic-guard", CONTENT + "test_metric_zero_null_and_dynamic_protection", "动态值保护（绑定拒改）")])
    add("CAP.M06", "M", M_SRC, [B("unit", CONTENT + "test_metric_operations_matrix", "单位改kWh")])
    add("CAP.M07", "M", M_SRC, [B("format-enum", RDJS + "CAP.M07/format-enum", "数字/文本/百分比")])
    add("CAP.M08", "M", M_SRC, [B("precision-2", RDJS + "CAP.M08/precision-2", "0/负/舍入"),
                                B("precision-contract", CONTENT + "test_metric_operations_matrix", "契约精度2")])
    add("CAP.M09", "M", M_SRC, [B("grouping", RDJS + "CAP.M09/grouping", "千分位")])
    add("CAP.M10", "M", M_SRC, [B("description", CONTENT + "test_metric_operations_matrix", "说明离线样例")])
    add("CAP.M11", "M", M_SRC, [B("value-style", CONTENT + "test_metric_styles_and_scopes", "value字号")])
    add("CAP.M12", "M", M_SRC, [B("value-color", CONTENT + "test_metric_styles_and_scopes", "数值蓝")])
    add("CAP.M13", "M", M_SRC, [B("columns-3", RDJS + "CAP.M13-M14/columns-gap", "3列渲染")])
    add("CAP.M14", "M", M_SRC, [B("gap", RDJS + "CAP.M13-M14/columns-gap", "间距8")])
    add("CAP.M15", "M", M_SRC, [B("card-scope", CONTENT + "test_metric_styles_and_scopes", "card背景")])
    add("CAP.M16", "M", M_SRC, [B("label-scope", CONTENT + "test_metric_styles_and_scopes", "label样式")])
    add("CAP.M17", "M", M_SRC, [B("unit-scope", CONTENT + "test_metric_styles_and_scopes", "unit样式")])
    add("CAP.M18", "M", M_SRC, [B("item-override", RDJS + "CAP.M18/item-override", "单项覆盖全局继承")])
    add("CAP.M19", "M", M_SRC, [B("prefix", RDJS + "CAP.M19-M20/prefix-suffix", "前缀约")])
    add("CAP.M20", "M", M_SRC, [B("suffix", RDJS + "CAP.M19-M20/prefix-suffix", "后缀样例")])
    add("CAP.M21", "M", M_SRC, [B("empty-vs-zero", RDJS + "CAP.M21/T25/empty-text", "暂无/0区分"),
                                B("materialize-zero", REUSE["zero-vs-missing"], "物化0/缺值"),
                                B("render-parity", REUSE["render-parity"], "真实渲染一致性")])

    # ---------------- T（25） ----------------
    T_SRC = "frontend data-components.js renderTableComponent + backend content ops"
    add("CAP.T01", "T", T_SRC, [B("add-column", CONTENT + "test_table_operations_matrix", "加湿度列"),
                                B("add-column-fn", RDJS + "CAP.T01/add-column", "20261222 补强：原列按 key 逐列深保留（替换原「整体字符串不相等」恒真弱断言）、id/key 唯一、逐行不同湿度值按 time 行对齐、渲染表头含湿度"),
                                B("add-column-counters", RDJS + "CAP.T01/add-column-counters", "20261222：删旧列同加湿度列、两行值互换两个反例经同一判据必败")])
    add("CAP.T02", "T", T_SRC, [B("delete-column", CONTENT + "test_table_operations_matrix", "删说明列")])
    add("CAP.T03", "T", T_SRC, [B("move-column", CONTENT + "test_table_operations_matrix", "移第一列"),
                                B("keep", REUSE["table-cols-format"], "物化保留列身份")])
    add("CAP.T04", "T", T_SRC, [B("header-title", CONTENT + "test_table_operations_matrix", "表头改名"),
                                B("keep", REUSE["table-cols-format"], "物化保留")])
    add("CAP.T05", "T", T_SRC, [B("key-map", RDJS + "CAP.T05/column-key-map", "key唯一/重复拒")])
    add("CAP.T06", "T", T_SRC, [B("column-width", CONTENT + "test_table_operations_matrix", "列宽120"),
                                B("colgroup", RDJS + "CAP.T06/column-width", "colgroup渲染")])
    add("CAP.T07", "T", T_SRC, [B("format-contract", CONTENT + "test_table_operations_matrix", "枚举契约"),
                                B("format-render", RENDER + "test_render_table_format", "真实显示")])
    add("CAP.T08", "T", T_SRC, [B("precision-1", RDJS + "CAP.T08/table-precision-1", "0/负/null"),
                                B("precision-render", RENDER + "test_render_table_format", "真实显示")])
    add("CAP.T09", "T", T_SRC, [B("align", CONTENT + "test_table_operations_matrix", "对齐枚举"),
                                B("align-render", RDJS + "CAP.T09/align", "th/td渲染")])
    add("CAP.T10", "T", T_SRC, [B("hide-column", CONTENT + "test_table_operations_matrix", "隐藏列"),
                                B("hide-render", RDJS + "CAP.T10/hide-column", "隐藏/恢复渲染")])
    add("CAP.T11", "T", T_SRC, [B("grouping", RDJS + "CAP.T11/table-grouping", "千分位")])
    add("CAP.T12", "T", T_SRC, [B("add-row", CONTENT + "test_table_operations_matrix", "增行全列映射")])
    add("CAP.T13", "T", T_SRC, [B("delete-row", CONTENT + "test_table_operations_matrix", "删可辨行")])
    add("CAP.T14", "T", T_SRC, [B("cell-zero", CONTENT + "test_table_operations_matrix", "单元格改0")])
    add("CAP.T15", "T", T_SRC, [B("pagination-draft", CONTENT + "test_table_operations_matrix", "分页删行语义（行对象操作）")],
        layer2=[("ui-pagination", "分页控件/跨页返回=第二层")])
    add("CAP.T16", "T", T_SRC, [B("density", CONTENT + "test_table_operations_matrix", "紧凑密度")])
    add("CAP.T17", "T", T_SRC, [B("hide-header", CONTENT + "test_table_operations_matrix", "隐藏表头"),
                                B("hide-header-render", RDJS + "CAP.T17/hide-header", "无thead有tbody")])
    add("CAP.T18", "T", T_SRC, [B("row-number", CONTENT + "test_table_operations_matrix", "行号开关")])
    add("CAP.T19", "T", T_SRC, [B("striped", CONTENT + "test_table_operations_matrix", "斑马纹")])
    add("CAP.T20", "T", T_SRC, [B("bordered", CONTENT + "test_table_operations_matrix", "边框")])
    add("CAP.T21", "T", T_SRC, [B("header-style", CONTENT + "test_table_operations_matrix", "表头加粗")])
    add("CAP.T22", "T", T_SRC, [B("cell-style", CONTENT + "test_table_operations_matrix", "内容字号14")])
    add("CAP.T23", "T", T_SRC, [B("column-override", CONTENT + "test_table_operations_matrix", "列覆盖继承")])
    add("CAP.T24", "T", T_SRC, [B("prefix-suffix", RDJS + "CAP.T24/column-prefix-suffix", "前/后缀")])
    add("CAP.T25", "T", T_SRC, [B("empty-text", CONTENT + "test_table_t25_empty_and_zero", "空表提示"),
                                B("zero-not-missing", REUSE["zero-vs-missing"], "0≠缺值")])

    # ---------------- X（19） ----------------
    X_SRC = "frontend text-components.js + backend content ops"
    add("CAP.X01", "X", X_SRC, [B("add-block", CONTENT + "test_text_operations_matrix", "加块旧段不动"),
                                B("append-identity", CONTENT + "test_x01_x03_block_identity_counterexamples", "20261222：全部旧块逐字段深保留；追加变覆盖/兄弟项丢失反例必败")])
    add("CAP.X02", "X", X_SRC, [B("delete-block", CONTENT + "test_text_operations_matrix", "删指定块")])
    add("CAP.X03", "X", X_SRC, [B("move-block", CONTENT + "test_text_operations_matrix", "移块随样式"),
                                B("move-identity", CONTENT + "test_x01_x03_block_identity_counterexamples", "20261222：身份与内容配对（两块都完整仅顺序变）；移动只换 ID 反例必败")])
    add("CAP.X04", "X", X_SRC, [B("edit-content", CONTENT + "test_text_operations_matrix", "改第一段"),
                                B("edit-fn", RDJS + "CAP.X04/edit-block-content", "前端语义+第二段不动")])
    add("CAP.X05", "X", X_SRC, [B("markdown", CONTENT + "test_text_operations_matrix", "markdown契约"),
                                B("markdown-fn", RDJS + "CAP.X05/markdown", "枚举合法/非法")])
    add("CAP.X06", "X", X_SRC, [B("font-16to18", CONTENT + "test_text_operations_matrix", "16→18"),
                                B("font-render", RENDER + "test_render_x06_font_size", "computed 18px")])
    add("CAP.X07", "X", X_SRC, [B("color", CONTENT + "test_text_operations_matrix", "第一段蓝"),
                                B("data-preserve", REUSE["style-preserve"], "改色供数保持")])
    add("CAP.X08", "X", X_SRC, [B("align-enum", CONTENT + "test_text_operations_matrix", "四枚举"),
                                B("align-fn", RDJS + "CAP.X08/text-align", "合法/非法")])
    add("CAP.X09", "X", X_SRC, [B("bold-normal", CONTENT + "test_text_operations_matrix", "加粗/恢复")])
    add("CAP.X10", "X", X_SRC, [B("gap", CONTENT + "test_text_operations_matrix", "间距"),
                                B("gap-fn", RDJS + "CAP.X10-X14", "边界")])
    add("CAP.X11", "X", X_SRC, [B("overflow", CONTENT + "test_text_operations_matrix", "滚动/裁剪枚举")],
        layer2=[("visual-overflow", "真实长文可观察=第二层")])
    add("CAP.X12", "X", X_SRC, [B("line-height", CONTENT + "test_text_operations_matrix", "行高")])
    add("CAP.X13", "X", X_SRC, [B("padding", CONTENT + "test_text_operations_matrix", "内边距")])
    add("CAP.X14", "X", X_SRC, [B("font-style", CONTENT + "test_text_operations_matrix", "斜体")])
    add("CAP.X15", "X", X_SRC, [B("block-bg", CONTENT + "test_text_operations_matrix", "整体背景合法键"),
                                B("bg-render", RENDER + "test_render_x15_note_background", "computed背景"),
                                B("illegal-key", REUSE["nested-text-contract"], "background键拒绝")])
    add("CAP.X16", "X", X_SRC, [B("inherit-override", CONTENT + "test_text_operations_matrix", "继承与覆盖")])
    add("CAP.X17", "X", X_SRC, [B("two-slots", REUSE["two-slots-one-block"], "两槽插值"),
                                B("repeat-static", REUSE["slot-tokens-repeat"], "重复token")])
    add("CAP.X18", "X", X_SRC, [B("repeat", REUSE["slot-tokens-repeat"], "同块重复")])
    add("CAP.X19", "X", X_SRC, [B("summary", REUSE["summary-traceable"], "总结可追溯")])

    # ---------------- I（15） ----------------
    I_SRC = "frontend image-resources.js/image-components.js"
    add("CAP.I01", "I", I_SRC, [B("upload-positive", RENDER + "test_render_i01_i02_image_resources", "生产资源入口上传/解码/刷新读取正例")],
        layer2=[("ui-select", "资源选择控件=第二层")])
    add("CAP.I02", "I", I_SRC + " upload 校验",
        [B("upload-positive", RENDER + "test_render_i01_i02_image_resources", "PNG/JPEG/WebP/GIF合法上传与真实解码"),
         B("upload-validate", RDJS + "CAP.I02/upload-validate", "类型/大小/损坏拒绝")],
        layer2=[("ui-upload", "上传控件/进度=第二层")])
    add("CAP.I03", "I", I_SRC + " image-components validate",
        [B("resource-contract", RDJS + "CAP.I03-I09/image-config", "resourceId契约（URL/token拒绝）")],
        layer2=[("ui-swap", "编辑器换图控件=第二层（同源上传正例已由I01真实Chrome覆盖）")])
    add("CAP.I04", "I", I_SRC, [B("alt", RDJS + "CAP.I03-I09/image-config", "alt合法")])
    add("CAP.I05", "I", I_SRC, [B("fit", RDJS + "CAP.I03-I09/image-config", "contain/cover/fill枚举")])
    add("CAP.I06", "I", I_SRC, [B("position-x", RDJS + "CAP.I03-I09/image-config", "x 0-100边界")])
    add("CAP.I07", "I", I_SRC, [B("position-y", RDJS + "CAP.I03-I09/image-config", "y 0-100边界")])
    add("CAP.I08", "I", I_SRC, [B("opacity", RDJS + "CAP.I03-I09/image-config", "0-1边界")])
    add("CAP.I09", "I", I_SRC, [B("radius", RDJS + "CAP.I03-I09/image-config", "0-96边界")])
    add("CAP.I10", "I", I_SRC, [B("image-targets", RDJS + "CAP.I10/image-targets", "生产openImageEditor切换custom内图片目标只改选定路径")],
        layer2=[("ui-switch", "编辑器下拉控件=第二层")])
    add("CAP.I11", "I", I_SRC, [B("component-background", RDJS + "CAP.I11/component-background", "生产组件背景入口配置校验保存落模板")],
        layer2=[("ui-bg", "背景入口按钮/取消=第二层")])
    add("CAP.I12", "I", I_SRC, [B("heading-background", RDJS + "CAP.I12/heading-background", "生产标题背景入口配置校验保存")],
        layer2=[("ui-heading-bg", "标题背景入口按钮=第二层")])
    add("CAP.I13", "I", I_SRC, [B("report-background", RDJS + "CAP.I13/report-background", "生产报表背景颜色/类型切换与缺资源拒绝")],
        layer2=[("ui-report-bg", "色板/自定义色控件=第二层")])
    add("CAP.I14", "I", I_SRC + " 缺资源/损坏",
        [B("missing-reject", REUSE["render-nonchart-err"], "缺资源真实渲染拒绝"),
         B("damaged", RDJS + "CAP.I14/damaged", "损坏内容明确错误")],
        blocker="后台worker新context不可读IndexedDB资源（正例单列产品缺口）")
    add("CAP.I15", "I", I_SRC, [B("late-result", RDJS + "CAP.I15/late-close-editor", "20261221 T07 换绑（原借用 I14/damaged）：解码/存储边界可控 Promise——上传完成前关闭编辑器：上传已开始且最终返回（落定取证）；旧回包不重建草稿、零自动保存/零增版；资源已存储但未被引用"),
                               B("late-switch-report", RDJS + "CAP.I15/late-switch-report", "20261221 T07 新增：上传完成前切换报表：旧回包不覆盖新报表现场、不增版本；本次上传资源已存储且未被新现场引用")],
        layer2=[("ui-close-switch", "上传中关闭/切目标=第二层")])

    # ---------------- K（14） ----------------
    K_SRC = "frontend custom-components.js + backend content ops"
    add("CAP.K01", "K", K_SRC, [B("presets", RDJS + "CAP.K01/presets", "四预设合法可渲染")])
    add("CAP.K02", "K", K_SRC, [B("add-child", CONTENT + "test_custom_and_general_operations", "加子项原项不动"),
                                B("add-child-identity", CONTENT + "test_k02_add_child_counterexamples", "20261222：两个原子项逐字段保留、外层 layout 不动；兄弟项静默改写/丢失反例必败"),
                                B("supply", REUSE["nested-child-slot"], "嵌套子图供数"),
                                B("structure", REUSE["internal-nested"], "结构接受")])
    add("CAP.K03", "K", K_SRC, [B("delete-child", CONTENT + "test_custom_and_general_operations", "删无绑定子项"),
                                B("shared-keep", REUSE["shared-ref-delete"], "共享槽保护")])
    add("CAP.K04", "K", K_SRC, [B("child-type", RDJS + "CAP.K04/child-type-change", "子图换类型"),
                                B("nested-render", RENDER + "test_render_k04_child_types", "容器内饼图/折线子块真实渲染成实例")])
    add("CAP.K05", "K", K_SRC, [B("child-title", RDJS + "CAP.K05-K07/child-title-show", "改名兄弟不动")])
    add("CAP.K06", "K", K_SRC, [B("show-title", RDJS + "CAP.K05-K07/child-title-show", "标题显隐")])
    add("CAP.K07", "K", K_SRC, [B("show-frame", RDJS + "CAP.K05-K07/child-title-show", "底框显隐")])
    add("CAP.K08", "K", K_SRC, [B("swap", CONTENT + "test_custom_and_general_operations", "交换位置内容随项")])
    add("CAP.K09", "K", K_SRC, [B("widen", CONTENT + "test_custom_and_general_operations", "宽度增列无重叠"),
                                B("wider-fn", RDJS + "CAP.K09-K10/inner-grid", "合法放宽")])
    add("CAP.K10", "K", K_SRC, [B("grid-2x3", CONTENT + "test_custom_and_general_operations", "2行3列容纳"),
                                B("grid-fn", RDJS + "CAP.K09-K10/inner-grid", "容纳校验")])
    add("CAP.K11", "K", K_SRC, [B("gap", CONTENT + "test_custom_and_general_operations", "间距"),
                                B("gap-fn", RDJS + "CAP.K11-K13/gap-padding-overflow", "边界0-48")])
    add("CAP.K12", "K", K_SRC, [B("padding", CONTENT + "test_custom_and_general_operations", "内边距")])
    add("CAP.K13", "K", K_SRC, [B("overflow", CONTENT + "test_custom_and_general_operations", "滚动/裁剪")])
    add("CAP.K14", "K", K_SRC, [B("nest-3", CONTENT + "test_custom_and_general_operations", "三层嵌套"),
                                B("nest-boundary", RDJS + "CAP.K14/nesting-boundary", "深度/重复ID边界"),
                                B("nest-render", RENDER + "test_render_k14_nested_custom", "嵌套容器内层图实例真实渲染")])

    # ---------------- S（16） ----------------
    S_SRC = "backend slot ops + data-slots.js"
    add("CAP.S01", "S", "component_contract SLOT_SHAPES",
        [B(f"shape-{sh}", SLOT + f"test_s01_slot_shapes[{sh}]", f"{sh}声明合法") for sh in
         ["line", "pie", "metric", "text", "table", "scatter", "heatmap", "sankey", "radar"]] +
        [B(f"err-{i}", SLOT + f"test_s01_slot_errors[{i}]", "错误分支") for i in
         ["bad-id-prefix", "empty-id", "empty-label", "unknown-shape", "role-mismatch", "precision-7", "unknown-format"]])
    add("CAP.S02", "S", "SLOT_ID_RE / label", [B("contract", REUSE["binding-contract"], "槽位契约错误"),
                                               B("incompat", REUSE["matrix-incompat"], "ID/类型错拒")])
    add("CAP.S03", "S", "unit/语义", [B("unit-contract", REUSE["binding-contract"], "单位契约"),
                                      B("semantic", REUSE["semantic-diff"], "语义漂移拒")])
    add("CAP.S04", "S", "slot format 枚举", [B("legal-enum", UIJS + "CAP.S04/format-enum", "生产槽位格式枚举合法全过"),
                                              B("reject", SLOT + "test_s01_slot_errors[unknown-format]", "非法格式拒")])
    add("CAP.S05", "S", "slot precision", [B("precision-2", SLOT + "test_s02_s05_label_precision", "源值不损失")])
    add("CAP.S06", "S", "required", [B("required-true", SLOT + "test_s06_s07_required_and_description", "必填"),
                                     B("publish-license", REUSE["sim-publish-run"], "发布许可分支")])
    add("CAP.S07", "S", "description", [B("description", SLOT + "test_s06_s07_required_and_description", "说明变更供数复用")])
    add("CAP.S08", "S", "slotReferences 稳定path", [B("all-positions", SLOT + "test_s08_references_all_positions", "全位置引用"),
                                                    B("nested", REUSE["nested-child-slot"], "内层引用"),
                                                    B("contract", REUSE["binding-contract"], "错误引用拒"),
                                                    B("ref-issue-actual", "tests/test_l1_trial_thread_atoms.py::test_ref_issue_identifies_actual_position", "20261223：错路径与错位置名分别拒绝，actual 提交值不同且可区分（slotReferences[i]+slotId）"),
                                                    B("ref-suggest-bindable", "tests/test_l1_trial_thread_atoms.py::test_ref_suggestions_match_slot_role", "20261223：推荐集合按数据角色过滤（行集槽排除文本位置）且逐项经生产校验器可绑定；非法候选仍拒绝不自动修写")])
    add("CAP.S09", "S", "移除引用", [B("remove-ref", SLOT + "test_s09_remove_reference", "其他引用保留"),
                                     B("shared", REUSE["shared-ref-delete"], "共享保护"),
                                     B("last", REUSE["last-ref-delete"], "最后引用保留")])
    add("CAP.S10", "S", "同槽图表共用", [B("table-line", REUSE["supply-table-line"], "值一致"),
                                        B("shared", REUSE["shared-ref-delete"], "共享保护")])
    add("CAP.S11", "S", "token", [B("two-slots", REUSE["two-slots-one-block"], "两槽"),
                                  B("repeat", REUSE["slot-tokens-repeat"], "重复"),
                                  B("zero", REUSE["zero-vs-missing"], "0/缺值")])
    add("CAP.S12", "S", "槽参数隔离", [B("isolation", SLOT + "test_s12_slot_params_isolation", "20261222 重写：两实际被引用槽经 TrialService——只改 B 的 base，A 签名/完整结果不变、B 签名/值按预期变化；A 被重算/B 没动/A、B 对调三反例同判据必败"),
                                       B("params-contract", SLOT + "test_supply_container_contract", "20261222：supply 容器契约——省略/空对象/合法对象放行；父层标量与逐槽 0/false/字符串/数组/显式 null 一律 SUPPLY_INVALID+准确路径+修正示例；base0 保留 0、base≠最终读数；未知槽位拒绝；非法输入零写入；服务端继承保持宽松"),
                                       B("window", REUSE["explicit-window"], "绝对窗"),
                                       B("midnight", REUSE["cross-midnight"], "跨午夜")])
    add("CAP.S13", "S", "新语义槽", [B("replace-ref", SLOT + "test_s13_new_slot_replace_reference", "新槽替换引用"),
                                     B("drift", REUSE["semantic-diff"], "旧语义拒"),
                                     B("null", REUSE["binding-null-semantic"], "空/语义")])
    add("CAP.S14", "S", "data-slots.js 列表选择", [B("slot-contracts", UIJS + "CAP.S14/slot-contracts", "生产slotContracts返回已声明槽并过契约")],
        layer2=[("ui-switch", "列表选择/切换控件=第二层")])
    add("CAP.S15", "S", "自动生成槽", [B("auto-generate", UIJS + "CAP.S15/auto-slots", "生产generateSlotsFromTargets生成槽与引用且幂等")],
        layer2=[("ui-generate", "生成按钮控件=第二层")])
    add("CAP.S16", "S", "人工删槽 + 绑定清理确认链",
        [B("ai-dangling", REUSE["dangling-slot"], "AI删绑定槽拒"),
         B("boolean-confirm", "tests/test_a_cleanup_guards.py::test_only_boolean_true_confirms_cleanup", "仅 JSON 布尔 true 确认清理：\"false\"/\"true\"/1/1.0/0/2/False/None 逐个 422 零写入，true 只增一版 detached 恰一份"),
         B("cleanup-plan", "tests/test_latest_design_save.py::test_binding_cleanup_confirmation", "清理计划：未确认 422 返回影响计划零写入；基线推进后旧计划 409；确认后 detached 保留、comp-b 逐字段不变；回执失败整笔回滚"),
         B("cleanup-http", "tests/test_latest_design_save.py::test_a5_binding_cleanup_http", "HTTP 清理链：计划含修复材料快照；confirm/reopen 推行版本使旧计划失效 409；确认成功 targets 清空 detached 恰一份；事务失败无半提交"),
         B("manual-confirm-guard", DSJS + "CAP.S16/late-response-guard", "确认受理后旧响应不覆盖切换现场（sessionEpoch 推进后 200 不改写版本/内容、旧确认入口失效零写请求"),
         B("row-version-only", "tests/test_latest_design_save.py::test_cleanup_plan_row_version_only", "仅行版本推进（confirm/reopen，内容修订恒=baseRevision 精确断言）使旧计划 409 REPORT_REVISION_CONFLICT；新计划新 planId 成功一次；成功重放不多写；内层 rowVersion 篡改触发第二层字段校验")],
        layer2=[("ui-manual", "人工删槽确认/取消/token清理=第二层")])

    # ---------------- B（24） ----------------
    BSRC = "backend offline_binding.py + frontend data-binding.js"
    add("CAP.B01", "B", BSRC, [B("validate-inputs", SLOT + "test_b01_validate_inputs_basic", "输入校验")],
        layer2=[("ui-inputs", "添加/删除输入控件=第二层")])
    add("CAP.B02", "B", BSRC, [B("rename-isolation", SLOT + "test_b15_signature_stable_and_changes", "输入ID隔离签名")],
        layer2=[("ui-rename", "重命名/切换控件=第二层")])
    add("CAP.B03", "B", BSRC, [B("catalog-parity", REUSE["bound-render-parity"], "目录绑定一致性"),
                               B("contract", REUSE["binding-contract"], "契约校验")])
    add("CAP.B04", "B", BSRC, [B("objects", SLOT + "test_b04_b05_objects_points", "单/多对象")])
    add("CAP.B05", "B", BSRC, [B("points", SLOT + "test_b04_b05_objects_points", "测点一致")])
    add("CAP.B06", "B", BSRC, [B("time-windows", SLOT + "test_b06_b07_b08_b13_time_windows", "枚举窗口")])
    add("CAP.B07", "B", BSRC, [B("custom-window", SLOT + "test_b06_b07_b08_b13_time_windows", "自定义/倒置"),
                               B("parity-restore", REUSE["bound-parity-restore"], "恢复场景")])
    add("CAP.B08", "B", BSRC, [B("interval", SLOT + "test_b06_b07_b08_b13_time_windows", "粒度条数")])
    add("CAP.B09", "B", BSRC, [B("aggregations", SLOT + "test_b09_aggregations", "七种聚合/reducer")])
    add("CAP.B10", "B", BSRC, [B("composite", UIJS + "CAP.B10/composite", "composite签名")])
    add("CAP.B11", "B", BSRC, [B("status-filter", UIJS + "CAP.B11/status-filter", "状态筛选")])
    add("CAP.B12", "B", BSRC, [B("group-by", UIJS + "CAP.B12/groupBy", "分组")])
    add("CAP.B13", "B", BSRC, [B("limit", SLOT + "test_b06_b07_b08_b13_time_windows", "limit区别")])
    add("CAP.B14", "B", BSRC, [B("empty-error", SLOT + "test_b14_empty_error", "empty/error"),
                               B("publish-guard", REUSE["sim-publish-run"], "发布拒绝")])
    add("CAP.B15", "B", BSRC, [B("signature", SLOT + "test_b15_signature_stable_and_changes", "签名一致/变化"),
                               B("parity", REUSE["bound-preview-parity"], "绑定读数")])
    add("CAP.B16", "B", BSRC, [B("query-all", UIJS + "CAP.B16/query-all", "逐输入独立")])
    add("CAP.B17", "B", BSRC, [B("bind-clear", SLOT + "test_b17_b18_slot_binding_and_clear", "绑定/清空契约：候选省略绑定按身份逐字段继承（权威候选相等+diff无绑定路径+丢绑定对照 source=bound）"),
                               B("rebind", REUSE["bound-preview-parity"], "同槽改绑"),
                               B("confirm-resubmit", DSJS + "CAP.B17/confirm-resubmit-plan", "生产确认处理器按原计划重提：confirmed=true/actor/planId/candidateHash/rowVersion/baseRevision 逐字段等于服务端计划，基线=原请求实际基线，重提候选=原删槽候选"),
                               B("resubmit-actual-baseline", DSJS + "CAP.B17/resubmit-actual-baseline", "首次请求实际基线=队列观察值 5（非乐观入参 9）；未动组件/共享输入逐字段保留；重提不得静默换基线或改候选；确认入口清空后零追加提交"),
                               B("plan-open-server-advance", DSJS + "CAP.B17/plan-open-then-server-advance", "清理计划打开期间已保存到 v6，重提仍使用计划 v5 并收到 409，保留现场")])
    add("CAP.B18", "B", BSRC, [B("ai-clear-reject", SLOT + "test_b17_b18_slot_binding_and_clear", "AI清空拒（BINDING_WRITE_FORBIDDEN）"),
                               B("confirm-cancel", DSJS + "CAP.B18/cancel-zero-submit", "生产取消清理零提交且现场保留（取消后旧确认入口失效）")],
        layer2=[("ui-manual-clear", "人工清除确认/取消=第二层")])
    add("CAP.B19", "B", BSRC, [B("mappers", SLOT + "test_b19_b20_b21_b22_mappers", "字段映射/reducer"),
                               B("materialize", REUSE["table-cols-format"], "物化例"),
                               B("scatter", REUSE["scatter-real-config"], "散点例")])
    add("CAP.B20", "B", BSRC, [B("reducers", REUSE["mock-supply-parity"], "枚举结果")])
    add("CAP.B21", "B", BSRC, [B("columns", REUSE["table-cols-format"], "列顺序/值对齐")])
    add("CAP.B22", "B", BSRC, [B("template", REUSE["mock-supply-parity"], "文本模板")])
    add("CAP.B23", "B", BSRC, [B("suggest", UIJS + "CAP.B23/suggest-draft", "规则建议草案"),
                               B("suggest-invalid", UIJS + "CAP.B23/suggest-invalid", "无关文本拒")])
    add("CAP.B24", "B", BSRC, [B("stale-signature", SLOT + "test_b24_apply_prerequisites", "无效条件可观测"),
                               B("apply-gate", UIJS + "CAP.B24/stale-signature-blocks-apply", "20261222：生产 applyBindingEditor 闸门——旧签名/失败/空结果不得提交（编辑器保持打开）；新鲜+非空+无错误经生产 queryBindingInputs 放行（commit 真实发生）"),
                               B("full-chain", REUSE["binding-full-chain"], "完整应用链"),
                               B("supply-only", REUSE["supply-only-apply"], "仅供数变化")])

    # ---------------- J（8） ----------------
    JSRC = "frontend component-code.js + backend component_contract"
    add("CAP.J01", "J", JSRC, [B("format", RDJS + "CAP.J01/format", "语义无变化")])
    add("CAP.J02", "J", JSRC, [B("preview-fn", RDJS + "CAP.J02-J05/validate", "编辑校验函数")],
        layer2=[("ui-preview", "即时预览控件=第二层")])
    add("CAP.J03", "J", JSRC, [B("save", REUSE["manual-workspace"], "合法保存持久化"),
         B("code-save", DSJS + "CAP.J03/save-legal-target-only", "生产saveComponentCode合法改动只提交目标组件（非目标逐字段不动、恰好一次写请求）")])
    add("CAP.J04", "J", JSRC, [B("cancel-noop", WSJS + "CAP.J04/cancel-noop", "生产clearComponentCodeEditor取消零变更")],
        layer2=[("ui-cancel", "取消/Esc控件=第二层")])
    add("CAP.J05", "J", JSRC, [B("syntax-locate", RDJS + "CAP.J02-J05/validate", "语法错可见"),
                               B("contract-err", REUSE["nested-text-contract"], "配置错误定位")])
    add("CAP.J06", "J", JSRC, [B("no-change", REUSE["static-noop"], "无变化不增版（Apply 侧）"),
         B("code-noop", DSJS + "CAP.J06/noop-zero-write", "生产saveComponentCode原样保存不 commit 零写请求零增版")])
    add("CAP.J07", "J", JSRC, [B("expired", REUSE["apply-exact-revision"], "过期保存拒绝（Apply/旧草案侧）"),
         B("code-stale", DSJS + "CAP.J07/stale-zero-write", "报表版本/页面/目标组件不存在三种过期路径拒绝且零写入（错误定位到 #component-json-error）")])
    add("CAP.J08", "J", JSRC, [B("layout-fn", RDJS + "CAP.J08/layout", "人工layout合法/越界"),
                               B("layout-guard", REUSE["matrix-layout"], "layout保护（后端同入口）")])

    # ---------------- D（12） ----------------
    DSRC = "frontend data-catalog.js/custom-catalog.js"
    add("CAP.D01", "D", DSRC, [B("catalog-read", UIJS + "CAP.D01-D03/catalog-read", "目录可读+字段完整")])
    add("CAP.D02", "D", DSRC, [B("search-predicate", UIJS + "CAP.D02/search-predicate", "生产filteredReportCatalog名称/描述/字段命中+空结果+清空恢复")],
        layer2=[("ui-search", "搜索控件交互=第二层")])
    add("CAP.D03", "D", DSRC, [B("detail-fields", UIJS + "CAP.D03/detail-fields", "生产catalogDetailMarkup规定字段输出+不串项+空占位")])
    add("CAP.D04", "D", DSRC, [B("custom-save", UIJS + "CAP.D04/custom-save", "生产saveCustomCatalog合法保存可读回")])
    add("CAP.D05", "D", DSRC, [B("custom-edit", UIJS + "CAP.D05/custom-edit", "生产编辑保留ID/改ID与基线漂移拒绝")])
    add("CAP.D06", "D", DSRC, [B("fields-edit", UIJS + "CAP.D06/fields-edit", "生产lines()多行去重去空白保序")])
    add("CAP.D07", "D", DSRC, [B("add-field", UIJS + "CAP.D07/add-field", "生产add/remove-field边界与至少一字段")])
    add("CAP.D08", "D", DSRC, [B("field-types", UIJS + "CAP.D08/field-types", "生产逐字段类型/语义/重名检查")])
    add("CAP.D09", "D", DSRC, [B("duplicate", UIJS + "CAP.D09/duplicate-id", "生产重复ID/重名拒且不覆盖原件")])
    add("CAP.D10", "D", DSRC, [B("unsaved-confirm", UIJS + "CAP.D10/unsaved-confirm", "生产未保存离开确认/取消不暗写")])
    add("CAP.D11", "D", DSRC, [B("stale-storage", UIJS + "CAP.D11/stale-storage", "生产保存整体覆盖无静默合并")],
        layer2=[("two-window", "真两窗口并发=第二层")])
    add("CAP.D12", "D", DSRC, [B("local-boundary", UIJS + "CAP.D12/local-boundary", "本地≠服务器")])

    # ---------------- P（8） ----------------
    PSRC = "frontend workspace-panels.js/app.js"
    add("CAP.P01", "P", PSRC, [B("mode-tabs", UIJS + "CAP.P01/mode-tabs", "生产switchAssistantMode页签状态/会话隔离/选择")],
        layer2=[("ui-mode", "页签控件交互=第二层")])
    add("CAP.P02", "P", PSRC, [B("collapse", UIJS + "CAP.P02/collapse", "生产setInspectorCollapsed折叠/展开持久化")])
    add("CAP.P03", "P", PSRC, [B("sizes-key", UIJS + "CAP.P03/panel-sizes", "生产setWorkspacePanelSize/save持久化")],
        layer2=[("ui-drag", "拖动边界=第二层")])
    add("CAP.P04", "P", PSRC, [B("panel-keys", UIJS + "CAP.P04/panel-keys", "生产keydown 16px步进/Enter/dblclick复位")],
        layer2=[("ui-focus", "焦点位置=第二层")])
    add("CAP.P05", "P", PSRC, [B("enter-send", UIJS + "CAP.P05/enter-send", "生产keydown：Enter恰好一次且换行完整")])
    add("CAP.P06", "P", PSRC, [B("composing", UIJS + "CAP.P06/composing", "生产keydown：isComposing不误发送")])
    add("CAP.P07", "P", PSRC, [B("modal-esc", UIJS + "CAP.P07/modal-esc", "生产modal/close/Escape开关可重开")],
        layer2=[("focus-trap-overlay", "焦点圈与遮罩点击=真实焦点行为=第二层")])
    add("CAP.P08", "P", PSRC, [B("resize", UIJS + "CAP.P08/resize", "生产window resize取消缩放且发送可达")],
        layer2=[("visual", "窄/宽视口图表完整不遮挡=真实布局=第二层")])

    # ---------------- R（28） ----------------
    RSRC = "backend report_agent/workspace/chat_streaming + frontend report-assistant"
    add("CAP.R01", "R", RSRC, [B("clarify-target", REUSE["clarify-original"], "澄清归属"),
                               B("authoritative", REUSE["p04-authoritative"], "权威恢复"),
                               B("resume", REUSE["clarify-resume"], "原任务续接"),
                               B("thread-get-selected-only", "tests/test_l1_trial_thread_atoms.py::test_thread_get_returns_only_selected_history", "20261223 G4：同报表同名不同 ID 组件 A/B 均有消息；按目标线程读回只含本目标完整消息（有序、不含对方），读取前后消息行数与正式版本不变"),
                               B("thread-memory-filter-before-window", "tests/test_l1_trial_thread_atoms.py::test_thread_memory_filters_before_recent_limit", "20261223 G4：A 有独特条件/消息/快照，B 随后产生超过六条消息与更新快照；切回 A 时 fake 模型实际接收的 Memory 中 A 标记存在、B 标记不存在（先按组件过滤再截取最近六条），不只断言请求目标")],
        layer2=[("ui-question", "页面问题恢复=第二层（P04 fake 分支已覆盖三分支）")])
    add("CAP.R02", "R", RSRC, [B("multiturn", REUSE["multiturn-proposal"], "r2继承"),
                               B("preserve", REUSE["style-preserve"], "时间/供数继承")])
    add("CAP.R03", "R", RSRC, [B("consult", REUSE["direct-reply"], "咨询零写入")])
    add("CAP.R04", "R", RSRC, [B("after-apply", REUSE["new-request-after-apply"], "新基线"),
                               B("midnight", REUSE["cross-midnight"], "跨午夜")])
    add("CAP.R05", "R", RSRC, [B("new-task", REUSE["clarify-resume"], "新任务续接语义")],
        layer2=[("ui-switch-task", "问题期间换任务的对话=第二层")])
    add("CAP.R06", "R", RSRC, [B("no-target", REUSE["missing-target"], "未选目标拒"),
                               B("expired", REUSE["expired-exec"], "失效执行拒")])
    add("CAP.R07", "R", RSRC, [B("dedup", REUSE["duplicate-msg"], "模型一次"),
                               B("conflict", REUSE["msg-id-conflict"], "同ID异内容"),
                               B("isolation", REUSE["target-isolation"], "忙碌/隔离")])
    add("CAP.R08", "R", RSRC, [B("delta-final", REUSE["http-delta"], "SSE增量"),
                               B("terminal", REUSE["disconnect-terminal"], "断连终态"),
                               B("trace", REUSE["display-react-ctx"], "Trace关联"),
                               B("supply-repair-sse", "tests/test_react_workflow.py::test_supply_repair_sse", "20261222：两路真实 ReAct（工具试做/直接候选）第一轮非法供数参数→模型下一轮真实收到 SUPPLY_INVALID+准确路径→同轮 {\"base\":120} 修正→恰一份草案、正式版本不变（SSE 阶段事件留证）；已有有效草案持续非法耗尽预算→SUPPLY_INVALID 失败终态、旧草案与版本零额外写入")])
    add("CAP.R09", "R", RSRC, [B("recovery", REUSE["request-recovery"], "找回无二次生成"),
                               B("status-read", REUSE["status-read"], "状态读不生成")])
    add("CAP.R10", "R", RSRC, [B("exact-preview", REUSE["trial-preview-exact"], "确切预览"),
                               B("same-comp", REUSE["preview-same-comp"], "重复预览稳定")])
    add("CAP.R11", "R", RSRC, [B("three-phase", REUSE["preview-same-comp"], "三时点不变")])
    add("CAP.R12", "R", RSRC, [B("exact-apply", REUSE["trial-preview-exact"], "精确应用"),
                               B("parity", REUSE["bound-preview-parity"], "全量一致"),
                               B("apply-snapshot", "tests/test_latest_design_save.py::test_apply_and_first_revision_preserve_snapshot", "HTTP Apply 从基线快照继承 settings、依赖随最终定义重算、提案终态 APPLIED、首版非法定义 422 无报表写入")])
    add("CAP.R13", "R", RSRC, [B("idem-race", REUSE["apply-idem-race"], "并发同键/权限"),
                               B("exact", REUSE["apply-exact-accept"], "幂等")])
    add("CAP.R14", "R", RSRC, [B("stale", REUSE["apply-exact-revision"], "旧修订/基线"),
                               B("race", REUSE["stale-revision-race"], "竞争拒绝")])
    add("CAP.R15", "R", RSRC, [B("stale-cancel", REUSE["stale-cancel-trial"], "放弃/取消"),
                               B("discard-race", REUSE["stale-revision-race"], "迟到守卫")])
    add("CAP.R16", "R", RSRC, [B("retry", REUSE["failure-retry"], "重试分别报告"),
                               B("stream-fail", REUSE["stream-fail"], "失败保留")])
    add("CAP.R17", "R", RSRC, [B("stop-write", REUSE["stop-before-write"], "写前停止"),
                               B("stop-perm", REUSE["actor-stop-perm"], "权限"),
                               B("stop-repeat-terminal", "tests/test_report_architecture_closure.py::test_stop_repeat_and_after_terminal_preserved", "重复停止不重复提交零新增保持 STOPPED；终态后停止返回既有终态不改判成功（候选/版本保留）")],
        blocker="页面停止入口 PRODUCT_GAP（既有登记）")
    add("CAP.R18", "R", RSRC, [B("skipped", REUSE["skipped-revalidate"], "SKIPPED补验"),
                               B("legacy", REUSE["legacy-proof-recovery"], "丢供数重放"),
                               B("keep-receipt", REUSE["revalidate-fail"], "失败保留")])
    add("CAP.R19", "R", RSRC, [B("noop", REUSE["static-noop"], "无变化"),
                               B("supply-only", REUSE["supply-only-apply"], "仅供数"),
                               B("manual", REUSE["manual-workspace"], "人工空保存"),
                               B("supply-consistent-read", "tests/test_latest_design_save.py::test_supply_only_change_and_consistent_read", "仅供数变化也增版（appliedVersion=3）+ 读回新供数（supplyId 变）+ 同内容保存不增版 + 并发屏障下一致读（钩子恰一次、首次读返回 N 原定义、独立连接核验 N+1）"),
                               B("consistent-detail", "tests/test_latest_design_save.py::test_report_detail_pins_definition_supply_and_preview", "同一 HTTP 组合响应 GET /api/reports/{id} 的 template/supplies/appliedPreviews 固定 v2/X（请求内钩子让第二 Store 真实提交 v3/Y，恰一次）；解除后=v3/Y；预览版本精确=2/3；错配反例证明任一关联混用被发现")])
    add("CAP.R20", "R", RSRC, [B("restore-supply", REUSE["bound-parity-restore"], "继承供数恢复"),
                               B("history", REUSE["design-history"], "历史/回滚"),
                               B("restore-exact-replay", "tests/test_latest_design_save.py::test_restore_exact_source_and_replay", "显式恢复按服务端来源生成新修订（同内容也增版）、同 request 重放原回执、来源不存在 404、发布指针/开关不变"),
                               B("restore-inherited-http", "tests/test_latest_design_save.py::test_a3_restore_inherited_supply_via_http", "HTTP 恢复继承供数：恢复 v3 后 A 读回 X（定义在 v2/v4 相同）、伪造来源 422 零增版、发布指针不变"),
                               B("restore-settings-semantics", "tests/test_latest_design_save.py::test_restore_source_snapshot_and_cleanup_confirmation", "恢复采用源 settings（源空即空）、旧入口 template 冒充 422、原回执重放、发布状态不变")])
    add("CAP.R21", "R", RSRC, [B("publish", REUSE["sim-publish-run"], "发布校验"),
                               B("detail", REUSE["sim-publish-detail"], "快照详情"),
                               B("guards-backend", PUB + "test_r21_publication_invalid_and_license", "未绑定必填槽无许可 422 PUBLICATION_INVALID 零写入；有许可可发；绑定空数据即使有许可也拒绝；版本不存在 404 DESIGN_VERSION_NOT_FOUND"),
                               B("guards-frontend", PUBJS + "CAP.R21/legal-submit-payload", "合法发布提交一次，载荷说明去空格、指定设计版本与 sampleMode"),
                               B("frontend-matrix", PUBJS + "CAP.R21/blank-comment", "发布说明空白时拒绝且零 POST"),
                               B("stale-draft", PUBJS + "CAP.R21/stale-draft", "打开弹窗后草稿版本变化，拒绝且零 POST"),
                               B("stale-catalog", PUBJS + "CAP.R21/stale-catalog-same-version", "设计版本未变但引用目录条目变化，拒绝且零 POST"),
                               B("invalid-binding", PUBJS + "CAP.R21/invalid-binding", "绑定校验错误，拒绝且零 POST"),
                               B("sample-consent", PUBJS + "CAP.R21/warning-needs-samples", "示例数据有警告且未确认时零 POST，确认后才放行"),
                               B("double-submit-holds-first", PUBJS + "CAP.R21/double-submit-holds-first", "20261221 P1：连续两次真实提交仅第一笔 POST（在途标记+禁用提交）；首笔响应不改写后续弹窗；失败后可重试"),
                               B("strict-sync-publish-refresh", PUBJS + "CAP.R21/strict-sync-publish-refresh", "20261221 P1：发布写入回执成功后注入列表 GET 失败→持续可见「已提交，状态待刷新」+只读刷新入口；刷新过程写请求数 0，刷新后状态更新"),
                               B("strict-sync-rollback-refresh", PUBJS + "CAP.R21/strict-sync-rollback-refresh", "20261221 P1：切换历史版本写入成功但读回失败→待刷新提示+只读刷新，零写请求"),
                               B("strict-sync-toggle-refresh", PUBJS + "CAP.R21/strict-sync-toggle-refresh", "20261221 P1：启停写入成功但读回失败→待刷新提示+只读刷新，零写请求"),
                               B("strict-sync-run-refresh", PUBJS + "CAP.R21/strict-sync-run-refresh", "20261221 P1：运行登记成功但读回失败→待刷新提示含返回的运行 ID+只读刷新，零写请求")])
    add("CAP.R22", "R", RSRC, [B("freeze", REUSE["sim-publish-run"], "冻结"),
                               B("detail", REUSE["sim-publish-detail"], "不污染"),
                               B("freeze-v1", PUB + "test_r22_publish_v1_snapshot_frozen", "明确发布 v1：snapshot.definition/bindings 与预存 v1 完全相等；后续改草稿（标题/绑定/窗口）发布 v3 后新旧快照逐字段互不污染"),
                               B("publish-atomic", PUB + "test_r23_publish_atomic", "三次复审：编号+插入+可选激活同一短写事务；激活失败注入→回滚（新连接复读 B 不存在/A 唯一活动/旧归档原样）；activate=False 仅插入非活动记录")])
    add("CAP.R23", "R", RSRC, [B("activate", REUSE["sim-publish-run"], "激活/切换"),
                               B("switch-unique", PUB + "test_r23_activate_switch_unique_active", "A 活动→B 不激活→激活 B→切回 A：每次唯一活动项/启用状态/设计不回退；错 ID 与跨报表 404"),
                               B("concurrent-labels", PUB + "test_r23_concurrent_publish", "20261221 T06：两客户端各持同库独立 SQLite 连接并发发布，生产写事务前可验证屏障；fresh Store：编号 R-001/R-002 可区分、两个唯一快照、恰一个活动发布（原子回滚由 publish_atomic 保留）"),
                               B("switch-disabled-history-ui", PUBJS + "CAP.R23/rollback-switch-target", "当前 B 启用时，页面按 B 的预期状态发一笔切换去停用的历史 A，设计草稿不回退"),
                               B("switch-disabled-history-http", PUB + "test_r23_switch_disabled_historical", "B 启用状态漂移先 409；状态匹配后成功激活停用的 A，持久化唯一活动项，草稿不增版")])
    add("CAP.R24", "R", RSRC, [B("enable", REUSE["sim-publish-detail"], "启停/旧归档"),
                               B("disable-runs", PUB + "test_r24_disable_blocks_new_runs_keeps_archive", "enable=false 后显式/缺省发起运行均 409 PUBLICATION_DISABLED、运行数不增、旧归档可读；重新启用后新增一条；active 与 enabled 区分"),
                               B("expected-active", PUB + "test_r24_expected_active", "启停携带活动身份及目标的启用状态；活动身份漂移或跨报 409；旧调用兼容"),
                               B("toggle-context", PUBJS + "CAP.R23/toggle-identity-fields", "启停弹窗记录活动身份、原启用状态与所选目标值"),
                               B("toggle-exact-target", PUBJS + "CAP.R24/exact-target-submit", "提交用户所选的启停目标值"),
                               B("toggle-already-disabled", PUBJS + "CAP.R24/double-disable-continues", "并发已停用时不反向启用"),
                               B("toggle-active-drift", PUBJS + "CAP.R24/drift-to-B-forbidden", "活动项从 A 切到 B 后不提交启停"),
                               B("toggle-cancel-preflight", PUBJS + "CAP.R24/cancel-preflight", "启停预检未完成时取消，预检回包不能再触发写入"),
                               B("filter-server-truth", PUBJS + "CAP.R24/filter-server-truth", "20261221 P2：隔离样例故意使本地缓存与服务端相反——两种筛选各自只出现符合服务端 enabled 的报表，行状态与筛选同源"),
                               B("toggle-atomic", PUB + "test_publication_state_change_before_write_transaction[toggle]", "独立连接先停用 A，旧启用状态条件返回 409，保留竞争方写入")])
    add("CAP.R25", "R", RSRC, [B("run-ok", REUSE["sim-publish-run"], "completed且failures=[]"),
                               B("exact-archive", PUB + "test_r25_normal_run_exact_archive", "POST/详情/重开 Store 三处 completed 且 failures==[]；组件×槽位×来源集合精确匹配；独立预计算预期全量数值/时间轴逐一相等；materialized 系列=预期序列+轴非空；改中间一点/遗漏一槽/系列未灌入三个负对照同一判据必败"),
                               B("expected-active-run", PUB + "test_r25_expected_active", "确认运行 A 后活动变 B 或请求目标与预期不一致均 409 零归档；兼容旧显式运行"),
                               B("run-ui-drift", PUBJS + "CAP.R25/run-drift-stops", "页面预检发现活动项已切换，零运行提交"),
                               B("run-ui-exact-target", PUBJS + "CAP.R25/run-normal-submits-A", "正常运行只提交 A 并携带预期活动身份"),
                               B("run-ui-double-click", PUBJS + "CAP.R25/double-click-one-post", "双击不会重复发起运行，失败后可恢复"),
                               B("run-cancel-preflight", PUBJS + "CAP.R25/cancel-preflight", "手动运行预检未完成时取消，预检回包不能再发起运行"),
                               B("run-atomic-disabled", PUB + "test_publication_state_change_before_write_transaction[run-disabled]", "独立连接先停用 A，运行 409 PUBLICATION_DISABLED 且零归档"),
                               B("run-atomic-switched", PUB + "test_publication_state_change_before_write_transaction[run-switched]", "独立连接先切换 B，运行 A 返回 409 ACTIVE_PUBLICATION_CHANGED 且零归档"),
                               B("run-registered-before-switch", PUB + "test_r25_registered_run_survives_later_switch", "A 的运行事务先提交，独立连接之后可切 B，唯一归档继续关联 A")])
    add("CAP.R26", "R", RSRC, [B("negatives", REUSE["sim-publish-detail"], "负例归档"),
                               B("failure-archive", PUB + "test_r26_failure_archive_and_runner_crash", "供数边界注入 empty/bound_error/混合（双槽可区分：comp-a 成功+comp-demo 失败恰一个且 ID/kind/消息正确、失败槽不残留成功数据、成功槽物化保持）；运行器抛可识别异常→failed+error+结束时间；恰 N 条唯一记录、重读一致、发布快照未损坏"),
                               B("ab-identity", PUBJS + "CAP.R26/ab-identity", "20261221 T01：分别同步 A、B 后点开 A 的真实监听器——实际请求 A 的 runId、归档身份与渲染值取 A（同一 runId 反混淆对照）"),
                               B("supply-restore", PUBJS + "CAP.R26/supply-restore", "20261221 T01/T04：归档临时供数在渲染正常与异常路径都还原（供数替换后让渲染函数抛错，以引用+内容相等验证 finally）"),
                               B("running-and-failed-visible", PUBJS + "CAP.R26/running-and-failed-visible", "20261221 T01：running 详情不静默、failed 显示错误与失败槽"),
                               B("archive-first-open-visible", PUB + "test_r27_archive_chart_first_open", "20261221 T03：真实 Chrome 从列表点「查看快照」首开即绘——无 pageerror（旧缺陷 null.querySelectorAll）、echarts 实例+真实 canvas（宽>0）、完整 x 轴与每条 series 顺序数值=预设归档；草稿改空绑定使误用当前供数必画空；无手动 draw/resize"),
                               B("draw-after-response", PUBJS + "CAP.R26/archive-draw-after-response", "20261221 P1：绘图只发生在详情回包落到预览节点之后（旧缺陷回包前绘图=首开空白）"),
                               B("detail-late-response", PUBJS + "CAP.R26/detail-late-response", "20261221 P1：两个详情请求逆序完成时保持后一次用户选择，旧回包不夺回界面"),
                               B("list-status-rows", PUBJS + "CAP.R26/list-status-rows", "20261221 P1：生产列表函数逐行核对 running/completed/completed_with_failures/failed 及未知状态的保守占位文字")])
    add("CAP.R27", "R", RSRC, [B("old-run", REUSE["sim-publish-detail"], "旧run等于归档"),
                               B("archives-isolated", PUB + "test_r27_two_runs_archives_isolated", "两个发布两次运行（绑定/窗口/序列可辨）；改当前设计并重开 Store 后按 runId 完整比较：各自归档一致、两条结果有差异且不可互换、各自冻结绑定快照也可区分（A=yesterday/B=custom）"),
                               B("run-list-identity", PUB + "test_r27_run_list_identity", "三次复审：运行列表 label/design_version 按 snapshot_id 关联历史发布（LEFT JOIN）；发布缺失占位 None 且旧记录可查；不拿当前设计版填旧运行"),
                               B("missing-publication-placeholder", PUBJS + "CAP.R27/missing-publication-placeholder", "20261221 T01：旧记录发布缺失占位且记录可查（--（发布记录缺失）），无空对象异常"),
                               B("detail-no-cache-null-pub", PUBJS + "CAP.R27/detail-no-cache-null-pub", "20261221 P2：无本地运行缓存上下文打开缺发布旧记录——显示被请求 runId/状态/结果占位；实际 404 仍单独明确提示")])
    add("CAP.R28", "R", RSRC, [B("restart", REUSE["restart-migrated"], "重建恢复"),
                               B("applied", REUSE["applied-restores"], "版本供数读回"),
                               B("history", REUSE["design-history"], "历史身份")])


    return caps


CAPABILITIES = _build()


def capabilities() -> dict[str, Capability]:
    return CAPABILITIES


def get(cap_id: str) -> Capability | None:
    return CAPABILITIES.get(cap_id)


def all_node_ids() -> dict[str, str]:
    """branchKey -> nodeId 的平面账本（branchKey = CAPID/branchId）。"""
    out = {}
    for cap in CAPABILITIES.values():
        for branch in cap.branches:
            out[f"{cap.cap_id}/{branch.branch_id}"] = branch.node
    return out
