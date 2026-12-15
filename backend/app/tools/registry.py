"""工具登记与导出（借鉴旧 registry 的 manifest 组织方式）。

A5（202612110944 工单）：目录与 ReAct 使用**同一份**工具声明——
直接从 :func:`app.tools.component_tools.tool_declarations` 派生，
保证 ``GET /api/system/manifest`` 列出且只列出两个真实展示工具。
程序内部的试做步骤、用户确认与数据智能体未来工具不进入可调用清单。
"""
from __future__ import annotations

import json
from typing import Any

TOOL_CONTRACT_VERSION = "2.0"

#: 只读工具清单（与 component_tools 的语义一致：补读只读，试做写副本）。
_READ_ONLY_TOOLS = {"read_current_component"}


def _tool_entry(spec: dict) -> dict:
    function = spec.get("function") or {}
    name = function.get("name") or ""
    return {
        "name": name,
        "description": function.get("description") or "",
        "parameters": function.get("parameters") or {"type": "object", "properties": {}},
        "category": "component_design",
        "readOnly": name in _READ_ONLY_TOOLS,
        # 会话内模型回合可调用；试做写请求级副本，不直接写正式状态。
        "sideEffect": "none" if name in _READ_ONLY_TOOLS else "trial_copy_only",
        "applicableStates": ["PROCESSING"],
    }


def export_manifest() -> dict[str, Any]:
    """导出能力清单：工具目录 = 实际模型声明（同源，R7 修复）。"""
    from app.tools.component_tools import tool_declarations

    return {
        "contractVersion": TOOL_CONTRACT_VERSION,
        "mode": "component",
        "tools": [_tool_entry(spec) for spec in tool_declarations()],
        "programCapabilities": [
            "读取当前组件与版本（固定上下文装配）",
            "绑定对账与依赖影响（服务端拥有的只读绑定保护）",
            "按数据角色的模拟供数（散点/热力/桑基/雷达/表格等）",
            "候选白名单校验与试做（副本）",
            "真实渲染验证与凭据（未配置渲染器时明确 SKIPPED 未验证）",
            "草案管理（发布/放弃/确认应用）",
            "修改历史与版本（页面触发）",
        ],
    }


def export_manifest_json() -> str:
    return json.dumps(export_manifest(), ensure_ascii=False, indent=2)
