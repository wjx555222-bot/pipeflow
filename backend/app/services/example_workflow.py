"""A runnable, model-free incident workflow for the template gallery."""

import json


SAMPLE_INCIDENT = {
    "severity": "P1",
    "logs": "2026-10-09 09:03 ERROR payment-api upstream timeout request_id=req-101\n2026-10-09 09:04 ERROR payment-api upstream timeout request_id=req-102\n2026-10-09 09:06 WARN retry queue depth=380",
    "items": [
        {"id": "T-101", "team": "平台", "priority": 9, "impact": 120, "summary": "核对网关超时与上游健康检查"},
        {"id": "T-102", "team": "客服", "priority": 7, "impact": 80, "summary": "整理客户影响范围与通知草稿"},
        {"id": "T-103", "team": "平台", "priority": 8, "impact": 50, "summary": "验证重试队列恢复与幂等性"},
    ],
}


def incident_template() -> dict:
    def node(id: str, kind: str, label: str, x: int, y: int, config=None, mapping=None):
        return {"id": id, "type": kind, "label": label,
                "position": {"x": x, "y": y}, "config": config or {},
                "input_mapping": mapping or {}}

    nodes = [
        node("input", "input", "事故输入", 80, 280,
             {"default_value": json.dumps(SAMPLE_INCIDENT, ensure_ascii=False)}),
        node("normalize", "normalize", "字段校验与补全", 340, 280,
             {"schema": {"severity": "P2", "logs": "", "items": []}}),
        node("triage", "tool", "日志线索", 620, 40,
             {"tool": "triage_logs", "tool_config": {}}),
        node("sort", "tool", "任务优先级", 620, 180,
             {"tool": "sort_items", "tool_config": {"sort_field": "priority", "order": "descending"}}),
        node("group", "tool", "团队影响汇总", 620, 320,
             {"tool": "group_items", "tool_config": {"group_field": "team", "value_field": "impact"}}),
        node("branch", "branch", "P1 升级判断", 620, 490,
             {"condition": "severity == 'P1'"}),
        node("critical", "tool", "P1 响应提示", 900, 440,
             {"tool": "text_formatter", "tool_config": {"template": "{severity}：立即启动事故指挥，核实客户影响并记录证据。"}},
             {"severity": "normalize.severity"}),
        node("routine", "tool", "常规响应提示", 900, 600,
             {"tool": "text_formatter", "tool_config": {"template": "{severity}：按常规优先级处理，持续观察指标。"}},
             {"severity": "normalize.severity"}),
        node("merge", "merge", "汇总证据与行动", 1190, 280),
        node("output", "output", "响应资料包", 1470, 280, {"format": "{data}"}),
    ]

    def edge(source: str, target: str, *, source_handle=None, target_handle=None):
        value = {"source_node_id": source, "target_node_id": target}
        if source_handle:
            value["source_handle"] = source_handle
        if target_handle:
            value["target_handle"] = target_handle
        return value

    edges = [
        edge("input", "normalize"),
        *(edge("normalize", target) for target in ("triage", "sort", "group", "branch")),
        edge("branch", "critical", source_handle="true"),
        edge("branch", "routine", source_handle="false"),
        edge("triage", "merge", target_handle="log_findings"),
        edge("sort", "merge", target_handle="prioritized_tasks"),
        edge("group", "merge", target_handle="team_impact"),
        edge("critical", "merge", target_handle="response_level"),
        edge("routine", "merge", target_handle="response_level"),
        edge("merge", "output"),
    ]
    return {
        "name": "示例｜重大服务事故响应资料包",
        "description": "10 个节点并行分析日志、任务优先级和团队影响；按 P1/P2 分支汇总为响应资料包。默认输入为虚构数据，无需模型密钥。",
        "category": "operations", "icon": "workflow",
        "tags": "incident,branch,merge,parallel,tools,no-model",
        "is_featured": True,
        "nodes": json.dumps(nodes, ensure_ascii=False),
        "edges": json.dumps(edges, ensure_ascii=False),
    }
