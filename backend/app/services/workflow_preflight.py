"""Read-only checks of a draft graph. Never execute nodes or send model/HTTP requests."""
import ast
import json
import string
from app.core.safe_expression import validate_expression
from urllib.parse import urlsplit

from app.services.workflow_engine import validate_graph, topological_sort, bounded_node_input, render_simple_template


async def check_workflow(nodes: list[dict], edges: list[dict], input_data: dict, *, code_runtime_ready: bool | None = None) -> dict:
    issues = []
    def issue(node_id, code, message, severity="error"):
        issues.append({"node_id": node_id, "code": code, "message": message, "severity": severity})

    try:
        bounded_node_input(input_data)
        parsed, connections = validate_graph(nodes, edges)
    except (ValueError, TypeError, KeyError) as exc:
        issue(None, "graph_invalid", str(exc))
        return {"ready": False, "issues": issues, "execution_groups": []}
    if not parsed:
        issue(None, "empty_graph", "画布中还没有节点")
    if not any(node.type == "output" for node in parsed):
        issue(None, "missing_output", "未设置 Output 节点，结果只能从各节点的运行记录查看", "warning")
    def expression_check(node_id, expression):
        try:
            validate_expression(expression)
        except (SyntaxError, ValueError, TypeError, RecursionError):
            issue(node_id, "expression_invalid", "表达式语法无效或使用了不支持的操作；不能调用函数或访问属性")

    def template_check(node_id, template, loop=False):
        try:
            if not isinstance(template, str) or len(template) > 100_000:
                raise ValueError()
            for _, name, spec, conversion in string.Formatter().parse(template):
                if name is not None and (not name.isidentifier() or spec or conversion
                                         or (loop and name not in {"item", "index"})):
                    raise ValueError()
        except (ValueError, TypeError):
            issue(node_id, "template_invalid", "文本模板格式无效；请使用简单字段名占位符" + ("，Loop 仅支持 {item} 和 {index}" if loop else ""))

    def simple_template_check(node_id, template, label):
        try:
            # Runtime supports literal JSON braces; use its exact syntax rules.
            # Upstream values are unknown here, so do not guess missing fields.
            render_simple_template(template, {}, strict=False)
        except (ValueError, TypeError):
            issue(node_id, 'template_invalid', f'{label}模板无效：最多 100 KB，仅支持简单 {{字段名}} 占位符；不能访问属性或设置转换格式。')

    code_nodes = []
    for node in parsed:
        cfg = node.config
        for reference in node.input_mapping.values():
            parts = reference.split(".")
            if parts[0] == "input":
                value = input_data
                try:
                    for part in parts[1:]:
                        value = value[part]
                except (KeyError, TypeError):
                    issue(node.id, "missing_input", "输入资料缺少映射所需字段，请检查此节点的输入映射")
        if node.type == "branch":
            expression_check(node.id, cfg.get("condition", "True"))
        if node.type == "tool":
            tool_cfg = cfg.get("tool_config") or {}
            tool = cfg.get("tool")
            if not isinstance(tool, str) or tool not in {"calculator", "json_parser", "text_formatter", "text_stats",
                                                        "filter_items", "deduplicate_items", "sort_items", "group_items", "join_items"}:
                issue(node.id, "tool_unknown", "请选择有效工具")
            if not isinstance(tool_cfg, dict):
                issue(node.id, "tool_config", "工具配置必须是对象")
            elif isinstance(tool, str) and tool in {"calculator", "filter_items"}:
                expression_check(node.id, tool_cfg.get("expression", "1 + 1" if cfg.get("tool") == "calculator" else "True"))
            elif cfg.get("tool") == "text_formatter":
                template_check(node.id, tool_cfg.get("template", "{input}"))
        if node.type == "code":
            code_nodes.append(node)
            if cfg.get("language", "python") != "python":
                issue(node.id, "code_language", "Code 节点目前只支持 Python")
            code = cfg.get("code", "")
            if not isinstance(code, str) or not code.strip():
                issue(node.id, "code_empty", "请填写 Python 代码")
            elif len(code.encode("utf-8")) > 20_000:
                issue(node.id, "code_size", "Python 代码超过 20 KB")
            else:
                try:
                    ast.parse(code)
                except (SyntaxError, ValueError, RecursionError):
                    issue(node.id, "code_syntax", "Python 语法无效，请检查代码")
        if node.type == "http":
            if isinstance(cfg.get('body'), str):
                simple_template_check(node.id, cfg['body'], 'HTTP 请求体')
            try:
                url = urlsplit(cfg.get("url", ""))
                if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
                    raise ValueError()
                _ = url.port
                method = str(cfg.get("method", "GET")).upper()
                if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}:
                    raise ValueError()
            except (ValueError, TypeError, AttributeError):
                issue(node.id, "http_address", "请填写有效 HTTP/HTTPS 地址及请求方法，地址中不能包含账号密码")
                method = ""
            for field, limit in (("headers", None), ("query", 32)):
                try:
                    value = cfg.get(field, {}) or {}
                    value = json.loads(value) if isinstance(value, str) else value
                    if not isinstance(value, dict) or (limit and len(value) > limit):
                        raise ValueError()
                except (ValueError, TypeError, RecursionError):
                    issue(node.id, f"http_{field}", f"HTTP {field} 必须是 JSON 对象" + ("，最多 32 项" if limit else ""))
            backoff = cfg.get("backoff_ms", 500)
            if type(backoff) is not int or not 0 <= backoff <= 2000:
                issue(node.id, "http_backoff", "HTTP 重试等待时间必须为 0 至 2000 毫秒的整数")
            retries = cfg.get("retries", 0)
            if type(retries) is not int or not 0 <= retries <= 2 or (retries and method != "GET"):
                issue(node.id, "http_retry", "HTTP 重试只支持 GET，次数为 0 至 2")
            if method in {"POST", "PUT", "PATCH", "DELETE"}:
                issue(node.id, "http_write", "此节点可能修改外部数据；重新运行会再次发送请求，请核对是否允许重复操作", "warning")
        if node.type == "loop":
            operation = cfg.get("operation", "map_expression")
            maximum = 20 if operation == "sub_workflow" else 100
            limit = cfg.get("max_items", maximum)
            if type(limit) is not int or not 1 <= limit <= maximum:
                issue(node.id, "loop_limit", f"Loop 最大条数必须为 1 至 {maximum} 的整数")
            if not isinstance(operation, str) or operation not in {"map_expression", "text_template", "sub_workflow"}:
                issue(node.id, "loop_operation", "请选择有效的 Loop 操作")
            elif operation == "map_expression":
                expression_check(node.id, cfg.get("expression", "item"))
            elif operation == "text_template":
                template_check(node.id, cfg.get("template", "{item}"), loop=True)
            field = cfg.get("items_field", "items")
            if not isinstance(field, str) or not field.isidentifier():
                issue(node.id, "loop_field", "Loop 列表字段必须是简单字段名")
        if node.type in {"subworkflow", "sub_workflow"} or (node.type == "loop" and cfg.get("operation") == "sub_workflow"):
            if not cfg.get("workflow_id"):
                issue(node.id, "subworkflow_missing", "请选择子工作流")
            else:
                issue(node.id, "subworkflow_runtime", "子工作流的权限、嵌套深度和内部节点将在运行时检查", "warning")
        if node.type == "llm":
            simple_template_check(node.id, cfg.get('user_prompt', '{input}'), '模型输入')
            issue(node.id, "model_runtime", "模型连接与服务商额度将在运行时检查；本次检查不调用模型", "warning")
        if node.type == 'project_report':
            from uuid import UUID
            try: UUID(cfg.get('connection_id',''))
            except (ValueError,TypeError,AttributeError): issue(node.id,'report_connection','请先保存加密的 AgentFlow 报告连接，并填入连接编号')
            issue(node.id,'report_runtime','运行时只调用管理员指定的 AgentFlow 报告接口；知识库访问须由专用令牌明确授权','warning')
        if node.type == 'output':
            simple_template_check(node.id, cfg.get('format', '{data}'), '输出')
    if code_nodes:
        from app.core.code_runner import runtime_ready
        ready = await runtime_ready() if code_runtime_ready is None else code_runtime_ready
        if not ready:
            for node in code_nodes:
                issue(node.id, "code_runtime", "Code 运行器未就绪，请启动 Docker 并准备 Python 镜像")
    return {"ready": not any(item["severity"] == "error" for item in issues),
            "issues": issues, "execution_groups": topological_sort(parsed, connections)}


async def check_nested_workflows(report: dict, nodes: list[dict], db, owner_id: str, root_id: str) -> dict:
    """Inspect owned children without executing them or guessing their future input."""
    from sqlalchemy import select
    from app.models.workflow import Workflow
    cache = {}
    visits = 0
    runtime_state = (not any(problem['code'] == 'code_runtime' for problem in report['issues'])) if any(
        node.get('type') == 'code' for node in nodes) else None
    def issue(root_node, code, message, path, severity='error'):
        report['issues'].append({'node_id':root_node, 'code':code, 'message':message,
                                 'severity':severity, 'subworkflow_path':path})
    async def inspect(draft, stack, names, root_node=None):
        nonlocal visits, runtime_state
        for node in draft:
            cfg = node.get('config') or {}
            if node.get('type') not in {'subworkflow','sub_workflow'} and not (
                    node.get('type') == 'loop' and cfg.get('operation') == 'sub_workflow'):
                continue
            root_node_id = root_node or node['id']
            child_id = str(cfg.get('workflow_id') or '').strip()
            if not child_id:
                continue  # Already reported by the regular draft check.
            if child_id in stack:
                issue(root_node_id, 'subworkflow_cycle', '子流程存在循环引用，请调整引用关系。', names)
                continue
            if len(stack) >= 4:
                issue(root_node_id, 'subworkflow_depth', '子流程嵌套超过 3 层。', names)
                continue
            visits += 1
            if visits > 200:
                issue(root_node_id, 'subworkflow_check_limit', '子流程引用过多，预检查达到 200 次引用上限；请简化或分别检查。', names)
                return
            if child_id not in cache:
                child = await db.scalar(select(Workflow).where(Workflow.id == child_id, Workflow.user_id == owner_id))
                if child is None:
                    cache[child_id] = None
                else:
                    try:
                        child_nodes, child_edges = child.get_nodes(), child.get_edges()
                        if runtime_state is None and any(isinstance(node, dict) and node.get('type') == 'code' for node in child_nodes):
                            from app.core.code_runner import runtime_ready
                            runtime_state = await runtime_ready()
                        child_report = await check_workflow(child_nodes, child_edges, {}, code_runtime_ready=runtime_state)
                    except (ValueError, TypeError, KeyError, RecursionError):
                        child_nodes = []
                        child_report = {'issues':[{'code':'graph_invalid', 'message':'子流程图格式无效。', 'severity':'error'}]}
                    cache[child_id] = (child.name, child_nodes, child_report)
            child_data = cache[child_id]
            if child_data is None:
                issue(root_node_id, 'subworkflow_access', '子流程不存在或没有访问权限。', names)
                continue
            name, child_nodes, child_report = child_data
            path = [*names, name]
            for problem in child_report['issues']:
                if problem['code'] in {'missing_input', 'subworkflow_runtime'}:
                    continue
                severity = 'error' if problem['code'] == 'missing_output' else problem['severity']
                issue(root_node_id, problem['code'], f"子流程 {name}：{problem['message']}", path, severity)
            # An invalid graph cannot be traversed safely, but all its errors remain visible.
            if any(p['code'] == 'graph_invalid' for p in child_report['issues']):
                continue
            await inspect(child_nodes, (*stack, child_id), path, root_node_id)
            if visits > 200:
                return
    if not any(item['code'] == 'graph_invalid' for item in report['issues']):
        await inspect(nodes, (root_id,), [])
    for item in report['issues']:
        if item['code'] == 'subworkflow_runtime':
            item['message'] = '已预检查子流程；动态输入、运行时权限及实际执行数量仍在运行时核对。'
    report['ready'] = not any(item['severity'] == 'error' for item in report['issues'])
    return report
