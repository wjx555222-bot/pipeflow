import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models.workflow_template import WorkflowTemplate

logger = get_logger(__name__)

BUILTIN_TEMPLATES = [
    {
        "name": "Simple Q&A Pipeline",
        "description": "输入问题，由已配置的模型生成回答。示例输入会在运行时自动带出。",
        "category": "llm",
        "icon": "chat",
        "tags": "qa,llm,simple",
        "is_featured": True,
        "nodes": json.dumps([
            {
                "id": "input-1",
                "type": "input",
                "label": "Question Input",
                "position": {"x": 100, "y": 200},
                "config": {"default_value": "请用三句话解释什么是工作流？"},
                "input_mapping": {},
            },
            {
                "id": "llm-1",
                "type": "llm",
                "label": "AI Answer",
                "position": {"x": 400, "y": 200},
                "config": {
                    "model": "deepseek-flash",
                    "system_prompt": "You are a helpful AI assistant. Answer the user's question accurately and concisely.",
                    "user_prompt": "{input}",
                    "temperature": 0.7,
                    "max_tokens": 2048,
                },
                "input_mapping": {},
            },
            {
                "id": "output-1",
                "type": "output",
                "label": "Response Output",
                "position": {"x": 700, "y": 200},
                "config": {"format": "{data}"},
                "input_mapping": {},
            },
        ]),
        "edges": json.dumps([
            {"source_node_id": "input-1", "target_node_id": "llm-1"},
            {"source_node_id": "llm-1", "target_node_id": "output-1"},
        ]),
    },
    {
        "name": "Code Review Pipeline",
        "description": "输入代码，先审查问题，再结合原始代码生成修复建议。",
        "category": "code",
        "icon": "code",
        "tags": "code,review,llm",
        "is_featured": True,
        "nodes": json.dumps([
            {
                "id": "input-1",
                "type": "input",
                "label": "Code Input",
                "position": {"x": 100, "y": 200},
                "config": {"default_value": "def add(a, b):\n    return a + b"},
                "input_mapping": {},
            },
            {
                "id": "llm-review",
                "type": "llm",
                "label": "AI Code Review",
                "position": {"x": 400, "y": 100},
                "config": {
                    "model": "deepseek-flash",
                    "system_prompt": "You are an expert code reviewer. Analyze the code for bugs, performance issues, security vulnerabilities, and style improvements.",
                    "user_prompt": "Please review the following code:\n\n{input}",
                    "temperature": 0.3,
                    "max_tokens": 2048,
                },
                "input_mapping": {},
            },
            {
                "id": "llm-fix",
                "type": "llm",
                "label": "AI Fix Generator",
                "position": {"x": 700, "y": 100},
                "config": {
                    "model": "deepseek-flash",
                    "system_prompt": "You are a code fixer. Based on the review, generate the corrected code.",
                    "user_prompt": "Original code:\n{original_code}\n\nReview:\n{value}\n\nProvide corrected code and explain the changes.",
                    "temperature": 0.2,
                    "max_tokens": 4096,
                },
                "input_mapping": {"original_code": "input.input"},
            },
            {
                "id": "output-1",
                "type": "output",
                "label": "Review & Fixes",
                "position": {"x": 1000, "y": 200},
                "config": {"format": "{data}"},
                "input_mapping": {},
            },
        ]),
        "edges": json.dumps([
            {"source_node_id": "input-1", "target_node_id": "llm-review"},
            {"source_node_id": "llm-review", "target_node_id": "llm-fix"},
            {"source_node_id": "llm-fix", "target_node_id": "output-1"},
        ]),
    },
    {
        "name": "Web Research Pipeline",
        "description": "HTTP 与模型节点编排演示。使用前请把 HTTP 节点 URL 改为目标公开接口；默认地址只返回演示数据，不会搜索网页。",
        "category": "research",
        "icon": "globe",
        "tags": "web,research,llm,http",
        "is_featured": False,
        "nodes": json.dumps([
            {
                "id": "input-1",
                "type": "input",
                "label": "Research Topic",
                "position": {"x": 100, "y": 200},
                "config": {"default_value": ""},
                "input_mapping": {},
            },
            {
                "id": "llm-query",
                "type": "llm",
                "label": "Query Generator",
                "position": {"x": 350, "y": 200},
                "config": {
                    "model": "deepseek-flash",
                    "system_prompt": "Generate a URL for researching the given topic.",
                    "user_prompt": "Generate a search URL for: {input}",
                    "temperature": 0.5,
                    "max_tokens": 512,
                },
                "input_mapping": {},
            },
            {
                "id": "http-1",
                "type": "http",
                "label": "Fetch Web Content",
                "position": {"x": 600, "y": 200},
                "config": {
                    "method": "GET",
                    "url": "https://httpbin.org/get",
                    "headers": {},
                },
                "input_mapping": {},
            },
            {
                "id": "normalize-1",
                "type": "normalize",
                "label": "Normalize Data",
                "position": {"x": 850, "y": 200},
                "config": {
                    "schema": {
                        "content": "",
                        "source": "",
                        "timestamp": "",
                    }
                },
                "input_mapping": {},
            },
            {
                "id": "llm-summary",
                "type": "llm",
                "label": "AI Summarizer",
                "position": {"x": 1100, "y": 200},
                "config": {
                    "model": "deepseek-flash",
                    "system_prompt": "Summarize the research findings concisely.",
                    "user_prompt": "Summarize this content:\n\n{input}",
                    "temperature": 0.5,
                    "max_tokens": 1024,
                },
                "input_mapping": {},
            },
            {
                "id": "output-1",
                "type": "output",
                "label": "Research Report",
                "position": {"x": 1350, "y": 200},
                "config": {"format": "# Research Report\n\n{data}"},
                "input_mapping": {},
            },
        ]),
        "edges": json.dumps([
            {"source_node_id": "input-1", "target_node_id": "llm-query"},
            {"source_node_id": "llm-query", "target_node_id": "http-1"},
            {"source_node_id": "http-1", "target_node_id": "normalize-1"},
            {"source_node_id": "normalize-1", "target_node_id": "llm-summary"},
            {"source_node_id": "llm-summary", "target_node_id": "output-1"},
        ]),
    },
    {
        "name": "Multi-Branch Pipeline",
        "description": "输入 JSON 的 mode 字段选择 A 或 B 路径，再用模型分别处理任务。",
        "category": "advanced",
        "icon": "git-branch",
        "tags": "branch,parallel,llm",
        "is_featured": True,
        "nodes": json.dumps([
            {
                "id": "input-1",
                "type": "input",
                "label": "Task Input",
                "position": {"x": 100, "y": 200},
                "config": {"default_value": "{\"mode\":\"A\",\"task\":\"解释一下这个产品的优点\"}"},
                "input_mapping": {},
            },
            {
                "id": "branch-1",
                "type": "branch",
                "label": "Route Decision",
                "position": {"x": 350, "y": 200},
                "config": {"condition": "input['mode'] == 'A'"},
                "input_mapping": {},
            },
            {
                "id": "llm-a",
                "type": "llm",
                "label": "LLM Path A",
                "position": {"x": 600, "y": 80},
                "config": {
                    "model": "deepseek-flash",
                    "system_prompt": "You are analyzing from perspective A.",
                    "user_prompt": "Analyze from perspective A: {task}",
                    "temperature": 0.7,
                    "max_tokens": 1024,
                },
                "input_mapping": {"task": "input.task"},
            },
            {
                "id": "llm-b",
                "type": "llm",
                "label": "LLM Path B",
                "position": {"x": 600, "y": 320},
                "config": {
                    "model": "deepseek-flash",
                    "system_prompt": "You are analyzing from perspective B.",
                    "user_prompt": "Analyze from perspective B: {task}",
                    "temperature": 0.7,
                    "max_tokens": 1024,
                },
                "input_mapping": {"task": "input.task"},
            },
            {
                "id": "merge-1",
                "type": "merge",
                "label": "Merge Results",
                "position": {"x": 850, "y": 200},
                "config": {"strategy": "combine"},
                "input_mapping": {},
            },
            {
                "id": "output-1",
                "type": "output",
                "label": "Combined Output",
                "position": {"x": 1100, "y": 200},
                "config": {"format": "{data}"},
                "input_mapping": {},
            },
        ]),
        "edges": json.dumps([
            {"source_node_id": "input-1", "target_node_id": "branch-1"},
            {"source_node_id": "branch-1", "target_node_id": "llm-a", "source_handle": "true"},
            {"source_node_id": "branch-1", "target_node_id": "llm-b", "source_handle": "false"},
            {"source_node_id": "llm-a", "target_node_id": "merge-1"},
            {"source_node_id": "llm-b", "target_node_id": "merge-1"},
            {"source_node_id": "merge-1", "target_node_id": "output-1"},
        ]),
    },
    {
        "name": "Data Processing Pipeline",
        "description": "输入包含 values 数组的 JSON，运行三个 Python 步骤计算总和、平均值与平方值；需先启用 Code 运行环境。",
        "category": "data",
        "icon": "database",
        "tags": "data,code,transform",
        "is_featured": False,
        "nodes": json.dumps([
            {
                "id": "input-1",
                "type": "input",
                "label": "Raw Data",
                "position": {"x": 100, "y": 200},
                "config": {"default_value": '{"values": [1,2,3,4,5,6,7,8,9,10]}'},
                "input_mapping": {},
            },
            {
                "id": "code-extract",
                "type": "code",
                "label": "Extract Data",
                "position": {"x": 350, "y": 200},
                "config": {
                    "code": "values = input.get('values', [])\nif not isinstance(values, list) or not all(type(v) in (int, float) for v in values):\n    raise ValueError('values must be a list of numbers')\nresult = {'extracted': values, 'count': len(values)}"
                },
                "input_mapping": {},
            },
            {
                "id": "code-transform",
                "type": "code",
                "label": "Transform Data",
                "position": {"x": 600, "y": 200},
                "config": {
                    "code": "values = input.get('extracted', [])\nresult = {'doubled': [v * 2 for v in values], 'squared': [v ** 2 for v in values], 'total': sum(values)}"
                },
                "input_mapping": {},
            },
            {
                "id": "code-analyze",
                "type": "code",
                "label": "Analyze Results",
                "position": {"x": 850, "y": 200},
                "config": {
                    "code": "doubled = input.get('doubled', [])\nsquared = input.get('squared', [])\ntotal = input.get('total', 0)\nresult = {'summary': f'Processed {len(doubled)} items', 'total_sum': total, 'mean': total / len(doubled) if doubled else 0, 'max_squared': max(squared) if squared else 0, 'min_squared': min(squared) if squared else 0}"
                },
                "input_mapping": {},
            },
            {
                "id": "output-1",
                "type": "output",
                "label": "Analysis Report",
                "position": {"x": 1100, "y": 200},
                "config": {"format": "## Data Analysis Report\n\n{data}"},
                "input_mapping": {},
            },
        ]),
        "edges": json.dumps([
            {"source_node_id": "input-1", "target_node_id": "code-extract"},
            {"source_node_id": "code-extract", "target_node_id": "code-transform"},
            {"source_node_id": "code-transform", "target_node_id": "code-analyze"},
            {"source_node_id": "code-analyze", "target_node_id": "output-1"},
        ]),
    },
]


def _linear_template(name, description, category, icon, tags, example, steps):
    nodes = [{"id": "input", "type": "input", "label": "输入", "position": {"x": 80, "y": 180},
              "config": {"default_value": example}, "input_mapping": {}}]
    for index, (label, config) in enumerate(steps, 1):
        nodes.append({"id": f"step-{index}", "type": "tool" if "tool" in config else "loop",
                      "label": label, "position": {"x": 80 + 260 * index, "y": 180},
                      "config": config, "input_mapping": {}})
    nodes.append({"id": "output", "type": "output", "label": "结果",
                  "position": {"x": 80 + 260 * (len(steps) + 1), "y": 180},
                  "config": {"format": "{data}"}, "input_mapping": {}})
    edges = [{"source_node_id": left["id"], "target_node_id": right["id"]}
             for left, right in zip(nodes, nodes[1:])]
    return {"name": name, "description": description, "category": category,
            "icon": icon, "tags": tags, "is_featured": True,
            "nodes": json.dumps(nodes, ensure_ascii=False), "edges": json.dumps(edges, ensure_ascii=False)}


BUILTIN_TEMPLATES.extend([
    _linear_template("文本统计", "输入一段文字，立即得到字符数、行数和词数；无需模型密钥。",
        "tools", "text", "text,statistics,no-model", "第一行文字\n第二行文字", [
            ("统计文本", {"tool": "text_stats", "tool_config": {}}),
        ]),
    _linear_template("批量计算", "输入包含 items 数组的 JSON，逐项乘以 2；无需模型密钥。",
        "control", "repeat", "loop,batch,no-model", '{"items":[2,3,5]}', [
            ("逐项计算", {"items_field": "items", "operation": "map_expression", "expression": "item * 2", "max_items": 100}),
        ]),
    _linear_template("清单筛选与去重", "输入包含 items 数组的 JSON，筛出 ready 项，再按 id 去重；无需模型密钥。",
        "data", "filter", "filter,deduplicate,data,no-model",
        '{"items":[{"id":1,"status":"ready"},{"id":1,"status":"ready"},{"id":2,"status":"pending"}]}', [
            ("筛选待处理项", {"tool": "filter_items", "tool_config": {"expression": "item['status'] == 'ready'"}}),
            ("按 ID 去重", {"tool": "deduplicate_items", "tool_config": {"key_field": "id"}}),
        ]),
])

from app.services.example_workflow import incident_template

BUILTIN_TEMPLATES.append(incident_template())
from app.services.health_template import health_template
BUILTIN_TEMPLATES.append(health_template())


async def seed_templates(db: AsyncSession):
    updated = 0
    for template_data in BUILTIN_TEMPLATES:
        template = await db.scalar(select(WorkflowTemplate).where(WorkflowTemplate.name == template_data["name"]))
        if template is None:
            db.add(WorkflowTemplate(**template_data))
            updated += 1
        else:
            for key, value in template_data.items():
                if getattr(template, key) != value:
                    setattr(template, key, value)
                    updated += 1
    await db.commit()
    logger.info("Synchronized %d built-in templates (%d changes)", len(BUILTIN_TEMPLATES), updated)
