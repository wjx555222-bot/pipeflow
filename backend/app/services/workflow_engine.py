from app.core.model_connections import connection_client, resolve_connection
from app.core.safe_expression import evaluate
import asyncio
import io
import json
import re
import string
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import sys
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Callable, Coroutine, Dict, List

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.model_config import validate_model_config, model_error_message, require_complete_response
from app.core.logging import get_logger
from app.core.request_budget import RequestBudget, current_budget, reserve_model_request, ModelRequestBudgetExceeded
from app.core.websocket import connection_manager
from app.models.workflow import Workflow
from app.models.workflow_run import WorkflowRun, NodeRunSnapshot, NestedNodeSnapshot

from dataclasses import dataclass, field
from types import SimpleNamespace


@dataclass
class WorkflowNode:
    id: str
    type: str
    label: str = ""
    position: dict = field(default_factory=lambda: {"x": 0, "y": 0})
    config: dict = field(default_factory=dict)
    input_mapping: dict = field(default_factory=dict)


@dataclass
class NodeEdge:
    source_node_id: str
    target_node_id: str
    source_handle: str | None = None
    target_handle: str | None = None
    condition: str | None = None

logger = get_logger(__name__)

_SIMPLE_FIELD = re.compile(r"(?<!\{)\{([A-Za-z_][A-Za-z_0-9]*)\}(?!\})")
_COMPLEX_FIELD = re.compile(r"\{[A-Za-z_][A-Za-z_0-9]*[.\[!:][^{}]*\}")


def render_simple_template(template: str, values: dict, *, strict: bool = True) -> str:
    """Substitute only named fields, leaving literal JSON braces untouched."""
    if not isinstance(template, str) or len(template) > 100_000:
        raise ValueError("Template must be text of at most 100 KB")
    if "\ufff0" in template or "\ufff1" in template:
        raise ValueError("Template contains unsupported control characters")
    escaped = template.replace("{{", "\ufff0").replace("}}", "\ufff1")
    if _COMPLEX_FIELD.search(escaped):
        raise ValueError("Only simple {field} placeholders are supported")

    def replace(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            if strict:
                raise ValueError(f"Missing template field: {key}")
            return match.group(0)
        return str(values[key])

    result = _SIMPLE_FIELD.sub(replace, escaped).replace("\ufff0", "{").replace("\ufff1", "}")
    if len(result) > 100_000:
        raise ValueError("Rendered template exceeds 100 KB")
    return result

NodeExecutor = Callable[
    [Dict[str, Any], Dict[str, Any]],
    Coroutine[Any, Any, str],
]

MAX_NODE_DATA_CHARS = 100_000


def bounded_node_output(value: str) -> str:
    if not isinstance(value, str) or len(value) > MAX_NODE_DATA_CHARS:
        raise ValueError("Node output exceeds 100 KB")
    return value


def bounded_node_input(value: dict) -> str:
    encoded = json.dumps(value, ensure_ascii=False)
    if len(encoded) > MAX_NODE_DATA_CHARS:
        raise ValueError("Node input exceeds 100 KB")
    return encoded


def parse_dag(
    nodes: List[WorkflowNode], edges: List[NodeEdge]
) -> Dict[str, Any]:
    adjacency: Dict[str, List[NodeEdge]] = defaultdict(list)
    indegree: Dict[str, int] = {node.id: 0 for node in nodes}
    reverse_adjacency: Dict[str, List[str]] = defaultdict(list)

    for edge in edges:
        adjacency[edge.source_node_id].append(edge)
        indegree[edge.target_node_id] = indegree.get(edge.target_node_id, 0) + 1
        reverse_adjacency[edge.target_node_id].append(edge.source_node_id)

    node_map: Dict[str, WorkflowNode] = {node.id: node for node in nodes}

    return {
        "adjacency": adjacency,
        "indegree": indegree,
        "reverse_adjacency": reverse_adjacency,
        "node_map": node_map,
    }


def topological_sort(
    nodes: List[WorkflowNode], edges: List[NodeEdge]
) -> List[List[str]]:
    dag = parse_dag(nodes, edges)
    indegree = dag["indegree"].copy()
    adjacency = dag["adjacency"]

    queue = deque([nid for nid, deg in indegree.items() if deg == 0])
    groups: List[List[str]] = []
    processed = 0
    total = len(nodes)

    while queue:
        group = list(queue)
        groups.append(group)
        next_queue = deque()
        for node_id in group:
            processed += 1
            for edge in adjacency.get(node_id, []):
                target = edge.target_node_id
                indegree[target] -= 1
                if indegree[target] == 0:
                    next_queue.append(target)
        queue = next_queue

    if processed != total:
        raise ValueError("Workflow contains a cycle")

    return groups


async def execute_llm_node(config: Dict[str, Any], inputs: Dict[str, Any], connection=None) -> str:
    # SDK timeouts bound network inactivity, not the complete node lifetime.
    try:
        async with asyncio.timeout(settings.model_timeout_seconds):
            return await _execute_llm_node(config, inputs, connection)
    except TimeoutError as exc:
        raise RuntimeError(model_error_message(exc)) from exc


async def _execute_llm_node(config: Dict[str, Any], inputs: Dict[str, Any], connection=None) -> str:
    async with connection_client(connection) as client_options:
        cfg = connection or {"api_key": settings.deepseek_api_key, "base_url": settings.deepseek_base_url, "model": config.get("model", settings.deepseek_model)}
        try:
            from langchain_openai import ChatOpenAI
        except ImportError:
            raise RuntimeError("langchain_openai not installed")

        model_name = cfg["model"]
        validate_model_config(cfg["api_key"], cfg["base_url"], model_name)
        system_prompt = config.get("system_prompt", "You are a helpful assistant.")
        user_prompt_template = config.get("user_prompt", "{input}")
        temperature = config.get("temperature", 0.7)
        max_tokens = config.get("max_tokens", 2048)

        user_prompt = render_simple_template(user_prompt_template,
                                             {"input": json.dumps(inputs, ensure_ascii=False), **inputs}, strict=False)

        try:
            if connection and connection.get('protocol', 'openai') != 'openai':
                from app.core.native_models import make_native_model
                llm = make_native_model(connection, client_options, temperature=temperature, max_tokens=max_tokens)
            else:
                llm = ChatOpenAI(
                    **client_options,
                    model=model_name,
                    api_key=cfg["api_key"],
                    timeout=settings.model_timeout_seconds, max_retries=0,
                    base_url=cfg["base_url"],
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
            await reserve_model_request()
            response = await llm.ainvoke([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ])
            require_complete_response(response.response_metadata.get("finish_reason"))
            return response.content
        except ModelRequestBudgetExceeded:
            raise
        except Exception as e:
            raise RuntimeError(model_error_message(e)) from e


async def execute_code_node(config, inputs):
    if config.get("language", "python") != "python":
        raise ValueError("Code 节点目前只支持 Python")
    from app.core.code_runner import run_python

    return await run_python(config.get("code", ""), inputs)



async def execute_http_node(config, inputs):
    from app.core.safe_http import request_public
    headers = config.get("headers", {})
    if isinstance(headers, str):
        headers = json.loads(headers)
    if not isinstance(headers, dict):
        raise ValueError("HTTP headers must be an object")
    url = config.get("url", "")
    query = config.get("query", {}) or {}
    if isinstance(query, str):
        query = json.loads(query)
    if not isinstance(query, dict) or len(query) > 32:
        raise ValueError("HTTP query parameters must be an object with at most 32 keys")
    if query:
        parts = urlsplit(url)
        params = parse_qsl(parts.query, keep_blank_values=True)
        for key, value in query.items():
            if not isinstance(key, str) or not key or isinstance(value, (dict, list)):
                raise ValueError("HTTP query parameters must have simple names and values")
            if isinstance(value, str) and value.startswith("$"):
                field = value[1:]
                if not field.isidentifier() or field not in inputs:
                    raise ValueError(f"Missing input field for query parameter: {field}")
                value = inputs[field]
            params.append((key, str(value)))
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))
    body = config.get("body") or None
    if isinstance(body, str):
        body = render_simple_template(body, {**inputs, "input": json.dumps(inputs, ensure_ascii=False)})
        try:
            body = json.loads(body)
        except json.JSONDecodeError:
            pass
    method = str(config.get("method", "GET")).upper()
    retries = config.get("retries", 0)
    backoff_ms = config.get("backoff_ms", 500)
    if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= 2:
        raise ValueError("HTTP retries must be between 0 and 2")
    if not isinstance(backoff_ms, int) or isinstance(backoff_ms, bool) or not 0 <= backoff_ms <= 2000:
        raise ValueError("HTTP retry delay must be between 0 and 2000 ms")
    if retries and method != "GET":
        raise ValueError("Automatic HTTP retries are available for GET only")
    for attempt in range(retries + 1):
        status_code, text = await request_public(url, method, headers,
                                      json=body if isinstance(body, (dict, list)) else None,
                                      content=body if isinstance(body, str) else None)
        if status_code not in (429, 502, 503, 504) or attempt == retries:
            break
        await asyncio.sleep(backoff_ms / 1000 * (attempt + 1))
    if status_code >= 400:
        raise RuntimeError(f"HTTP request failed ({status_code})")
    return text



async def execute_branch_node(config, inputs):
    from app.core.safe_expression import evaluate
    result = evaluate(config.get("condition", "True"), {**inputs, "input": inputs})
    return "true" if bool(result) else "false"



def _append_loop_result(results: list, result: Any, encoded_bytes: int) -> int:
    proposed = encoded_bytes + len(json.dumps(result, ensure_ascii=False).encode("utf-8")) + (2 if results else 0)
    if proposed > 100_000:
        raise ValueError("Loop output exceeds 100 KB; remaining iterations were not executed")
    results.append(result)
    return proposed


async def execute_loop_node(config: Dict[str, Any], inputs: Dict[str, Any]) -> str:
    field_name = str(config.get("items_field", "items"))
    if not field_name.isidentifier():
        raise ValueError("Loop items field must be a simple field name")
    items = inputs.get(field_name)
    if not isinstance(items, list):
        raise ValueError(f"Loop requires a list in input field: {field_name}")
    limit = int(config.get("max_items", 100))
    if limit < 1 or limit > 100 or len(items) > limit:
        raise ValueError("Loop item count exceeds the configured limit (maximum 100)")
    operation = config.get("operation", "map_expression")
    if operation == "sub_workflow":
        raise ValueError("Loop sub-workflow mode requires a workflow execution context")
    expression = str(config.get("expression", "item"))
    template = str(config.get("template", "{item}"))
    results = []
    encoded_bytes = len(json.dumps({"items_processed": len(items), "results": []}).encode("utf-8"))
    for index, item in enumerate(items):
        if operation == "map_expression":
            result = evaluate(expression, {"item": item, "index": index, "input": inputs})
        elif operation == "text_template":
            for _, name, spec, conversion in string.Formatter().parse(template):
                if name is not None and (name not in {"item", "index"} or spec or conversion):
                    raise ValueError("Loop template supports only {item} and {index}")
            result = template.format_map({"item": item, "index": index})
        else:
            raise ValueError("Unknown Loop operation")
        encoded_bytes = _append_loop_result(results, result, encoded_bytes)
    encoded = json.dumps({"items_processed": len(items), "results": results}, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > 100_000:
        raise ValueError("Loop output exceeds 100 KB")
    return encoded


async def execute_subworkflow_node(config: Dict[str, Any], inputs: Dict[str, Any]) -> str:
    raise ValueError("Sub-Workflow requires a workflow execution context")


async def execute_tool_node(config: Dict[str, Any], inputs: Dict[str, Any]) -> str:
    tool_name = config.get("tool")
    tool_config = config.get("tool_config") or {}
    if not isinstance(tool_config, dict):
        raise ValueError("Tool configuration must be an object")
    try:
        if tool_name == "calculator":
            expression = str(tool_config.get("expression", "1 + 1"))
            return str(evaluate(expression, {"input": inputs, **inputs}))
        if tool_name == "json_parser":
            value = tool_config.get("text", inputs.get("text", inputs.get("value", inputs)))
            from app.services.pipeline_tools import parse_json_value
            return parse_json_value(value)
        if tool_name == "text_formatter":
            template = str(tool_config.get("template", "{input}"))
            values = {"input": json.dumps(inputs, ensure_ascii=False), **inputs}
            for _, field, spec, conversion in string.Formatter().parse(template):
                if field is not None and (not field.isidentifier() or spec or conversion):
                    raise ValueError("Only simple {field} placeholders are supported")
            result = template.format_map(values)
            if len(result) > 100_000:
                raise ValueError("Formatted text is too long")
            return result
        if tool_name == "text_stats":
            value = tool_config.get("text", inputs.get("text", inputs.get("value", inputs.get("input", ""))))
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            return json.dumps({"characters": len(text), "lines": len(text.splitlines()), "words": len(text.split())}, ensure_ascii=False)
        if tool_name in {"filter_items", "deduplicate_items", "sort_items", "group_items", "join_items"}:
            from app.services.pipeline_tools import filter_items, deduplicate_items, sort_items, group_items, join_items
            return {
                "filter_items": filter_items,
                "deduplicate_items": deduplicate_items,
                "sort_items": sort_items,
                "group_items": group_items,
                "join_items": join_items,
            }[tool_name](tool_config, inputs)
        if tool_name in {"reconcile_entries", "financial_ratios", "triage_logs", "organize_news_sources"}:
            from app.services.industry_tools import reconcile_entries, financial_ratios, triage_logs, organize_news_sources
            if tool_name == "reconcile_entries":
                if "ledger" not in inputs or "bank" not in inputs:
                    raise ValueError("Expected ledger and bank lists")
                return reconcile_entries(json.dumps(inputs["ledger"], ensure_ascii=False), json.dumps(inputs["bank"], ensure_ascii=False))
            if tool_name == "financial_ratios":
                return financial_ratios(*(inputs[key] for key in ("revenue", "net_income", "assets", "liabilities")))
            if tool_name == "triage_logs":
                if "logs" not in inputs and "text" not in inputs:
                    raise ValueError("Expected logs or text input")
                return triage_logs(str(inputs.get("logs", inputs.get("text"))))
            if "items" not in inputs:
                raise ValueError("Expected items list")
            return organize_news_sources(json.dumps(inputs["items"], ensure_ascii=False))
        raise ValueError(f"Unsupported tool: {tool_name}")
    except Exception as e:
        raise ValueError(f"Tool execution failed: {str(e)}") from e


async def execute_merge_node(config: Dict[str, Any], inputs: Dict[str, Any]) -> str:
    merge_strategy = config.get("strategy", "combine")
    if merge_strategy == "first":
        first_key = next(iter(inputs), None)
        return json.dumps(inputs.get(first_key, {}) if first_key else inputs, ensure_ascii=False)
    elif merge_strategy == "concat":
        results = []
        for key, value in inputs.items():
            results.append(str(value))
        return "\n".join(results)
    else:
        return json.dumps(inputs, ensure_ascii=False)


async def execute_input_node(config: Dict[str, Any], inputs: Dict[str, Any]) -> str:
    default_value = config.get("default_value", "")
    if inputs:
        return json.dumps(inputs, ensure_ascii=False)
    return str(default_value)


async def execute_output_node(config: Dict[str, Any], inputs: Dict[str, Any]) -> str:
    format_template = config.get("format", "{data}")
    return render_simple_template(format_template, {"data": json.dumps(inputs, ensure_ascii=False), **inputs})


async def execute_normalize_node(config: Dict[str, Any], inputs: Dict[str, Any]) -> str:
    schema = config.get("schema", {})
    if not schema:
        return json.dumps(inputs, ensure_ascii=False)
    normalized = {}
    for key, default in schema.items():
        normalized[key] = inputs.get(key, default)
    return json.dumps(normalized, ensure_ascii=False)


async def execute_report_placeholder(config, inputs):
    raise ValueError("项目报告节点需要受控工作流的账号上下文")


NODE_EXECUTORS: Dict[str, NodeExecutor] = {
    "project_report": execute_report_placeholder,
    "llm": execute_llm_node,
    "code": execute_code_node,
    "http": execute_http_node,
    "branch": execute_branch_node,
    "loop": execute_loop_node,
    "subworkflow": execute_subworkflow_node,
    "sub_workflow": execute_subworkflow_node,
    "tool": execute_tool_node,
    "merge": execute_merge_node,
    "normalize": execute_normalize_node,
    "input": execute_input_node,
    "output": execute_output_node,
}


async def execute_node(
    node_type: str, config: Dict[str, Any], inputs: Dict[str, Any]
) -> str:
    executor = NODE_EXECUTORS.get(node_type)
    if executor is None:
        raise ValueError(f"Unknown node type: {node_type}")
    return await executor(config, inputs)


def validate_graph(nodes, edges):
    parsed_nodes = [WorkflowNode(**n) for n in nodes]
    parsed_edges = [NodeEdge(**e) for e in edges]
    ids = {n.id for n in parsed_nodes}
    if len(ids) != len(parsed_nodes):
        raise ValueError("Duplicate node IDs")
    for n in parsed_nodes:
        if n.type not in NODE_EXECUTORS:
            raise ValueError(f"Unsupported node type: {n.type}")
    for edge in parsed_edges:
        if edge.source_node_id not in ids or edge.target_node_id not in ids:
            raise ValueError("Edge references a missing node")
    topological_sort(parsed_nodes, parsed_edges)
    parents = defaultdict(set)
    for edge in parsed_edges:
        parents[edge.target_node_id].add(edge.source_node_id)
    for node in parsed_nodes:
        if not isinstance(node.input_mapping, dict):
            raise ValueError("Input mappings must be an object")
        ancestors = set()
        pending = list(parents[node.id])
        while pending:
            parent = pending.pop()
            if parent not in ancestors:
                ancestors.add(parent)
                pending.extend(parents[parent])
        for target, reference in node.input_mapping.items():
            if not isinstance(target, str) or not target.isidentifier() or not isinstance(reference, str):
                raise ValueError("Invalid input mapping")
            source, *fields = reference.split(".")
            if not source or any(not field.isidentifier() for field in fields):
                raise ValueError("Invalid input mapping path")
            if source != "input" and source not in ancestors:
                raise ValueError(f"Input mapping source must be upstream: {source}")
    return parsed_nodes, parsed_edges


def decode_output(value):
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return value


def node_inputs(node, edges, snapshots, input_data):
    incoming = [e for e in edges if e.target_node_id == node.id]
    active = []
    for edge in incoming:
        pred = snapshots.get(edge.source_node_id)
        if not pred or pred.status != "completed":
            continue
        if pred.node_type == "branch" and (edge.source_handle or edge.condition) not in (None, pred.output_data):
            continue
        active.append((edge, decode_output(pred.output_data)))
    if incoming and not active:
        return None
    if not incoming:
        inputs = dict(input_data)
    elif len(active) == 1 and active[0][0].target_handle in (None, "input"):
        value = active[0][1]
        inputs = dict(value) if isinstance(value, dict) else {"value": value}
    else:
        inputs = {}
        for edge, value in active:
            name = edge.target_handle or edge.source_node_id
            if name in inputs:
                raise ValueError(f"Multiple active edges target the same input: {name}")
            inputs[name] = value
    for key, reference in node.input_mapping.items():
        if not isinstance(reference, str):
            raise ValueError("Input mappings must use node_id.field paths")
        parts = reference.split(".")
        if parts[0] == "input":
            value = input_data
        else:
            predecessor = snapshots.get(parts[0])
            if predecessor is None or predecessor.status != "completed":
                raise ValueError(f"Unavailable input mapping: {reference}")
            value = decode_output(predecessor.output_data)
        for part in parts[1:]:
            value = value[part]
        inputs[key] = value
    return inputs


def snapshot_event(snapshot):
    return {"type": "snapshot", "snapshot": {
        "id": snapshot.id,
        "node_id": snapshot.node_id, "node_label": snapshot.node_label,
        "node_type": snapshot.node_type, "status": snapshot.status,
        "input": decode_output(snapshot.input_data), "output": decode_output(snapshot.output_data),
        "error": snapshot.error_message,
        "started_at": snapshot.started_at.isoformat() if snapshot.started_at else None,
        "completed_at": snapshot.completed_at.isoformat() if snapshot.completed_at else None,
    }}


async def execute_subworkflow(db, owner_id, config, inputs, stack, budget, checkpoint_parent=None, loop_index=None):
    workflow_id = str(config.get("workflow_id") or "").strip()
    if not workflow_id:
        raise ValueError("Select a sub-workflow")
    if workflow_id in stack:
        raise ValueError("Recursive sub-workflow reference")
    if len(stack) >= 4:
        raise ValueError("Sub-workflow nesting is limited to 3 levels")
    definitions = budget.setdefault('definitions', {})
    definition_key = (owner_id, workflow_id)
    definition = definitions.get(definition_key)
    if definition is None:
        child = await db.scalar(select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == owner_id))
        if child is None:
            raise ValueError("Sub-workflow not found or access denied")
        # Freeze strings and primitive metadata, never a mutable ORM instance or
        # credentials. Each invocation parses fresh configs from this same version.
        definition = {'name': child.name, 'version': child.version, 'nodes': child.nodes, 'edges': child.edges}
        definitions[definition_key] = definition
    nodes, edges = validate_graph(json.loads(definition['nodes']), json.loads(definition['edges']))
    order = [node_id for group in topological_sort(nodes, edges) for node_id in group]
    node_map = {node.id: node for node in nodes}
    snapshots = {}
    outputs = []
    for node_id in order:
        budget["remaining"] -= 1
        if budget["remaining"] < 0:
            raise ValueError("Sub-workflow execution exceeds 200 nodes")
        node = node_map[node_id]
        checkpoint = None
        if checkpoint_parent is not None:
            nested_parent = isinstance(checkpoint_parent, NestedNodeSnapshot)
            checkpoint = NestedNodeSnapshot(
                run_id=checkpoint_parent.run_id,
                root_snapshot_id=checkpoint_parent.root_snapshot_id if nested_parent else checkpoint_parent.id,
                parent_snapshot_id=checkpoint_parent.id if nested_parent else None,
                workflow_id=workflow_id, workflow_name=definition['name'], workflow_version=definition['version'],
                depth=len(stack), loop_index=loop_index, node_id=node.id, node_type=node.type,
                node_label=node.label, execution_order=200 - budget['remaining'], status='running',
                input_data='{}', output_data='', started_at=datetime.utcnow())
            db.add(checkpoint)
            await db.commit()  # Save identity before executing a potentially external operation.
        try:
            node_input = node_inputs(node, edges, snapshots, inputs)
            if node_input is None:
                snapshots[node.id] = SimpleNamespace(status="skipped", node_type=node.type, output_data="")
                if checkpoint is not None:
                    checkpoint.status = 'skipped'
                continue
            encoded_input = bounded_node_input(node_input)
            if checkpoint is not None:
                checkpoint.input_data = encoded_input
                await db.commit()
            if node.type == "llm":
                connection = await resolve_connection(db, owner_id, explicit_id=node.config.get("model_connection_id"))
                await db.commit()
                value = await execute_llm_node(node.config, node_input, connection=connection)
            elif node.type == "project_report":
                from app.core.service_connections import execute_project_report
                value = await execute_project_report(db, owner_id, node.config, node_input)
            elif node.type in {"subworkflow", "sub_workflow"}:
                value = await execute_subworkflow(db, owner_id, node.config, node_input, (*stack, workflow_id), budget,
                                                  checkpoint_parent=checkpoint)
            elif node.type == "loop" and node.config.get("operation") == "sub_workflow":
                value = await execute_loop_subworkflow(db, owner_id, node.config, node_input, (*stack, workflow_id), budget,
                                                       checkpoint_parent=checkpoint)
            else:
                value = await execute_node(node.type, node.config, node_input)
            value = bounded_node_output(value)
            snapshots[node.id] = SimpleNamespace(status="completed", node_type=node.type, output_data=value)
            if checkpoint is not None:
                checkpoint.output_data, checkpoint.status = value, 'completed'
            if node.type == "output":
                outputs.append(decode_output(value))
        except asyncio.CancelledError:
            if checkpoint is not None:
                checkpoint.status, checkpoint.error_message = 'failed', '子节点执行中断；已完成的其他结果保留'
            raise
        except Exception as exc:
            if checkpoint is not None:
                checkpoint.status, checkpoint.error_message = 'failed', str(exc)
            raise
        finally:
            if checkpoint is not None:
                checkpoint.completed_at = datetime.utcnow()
                # Cancellation/timeout closure also marks any still-running records.
                await db.commit()
    if not outputs:
        raise ValueError("Sub-workflow needs an Output node")
    result = outputs[0] if len(outputs) == 1 else outputs
    return bounded_node_output(json.dumps(result, ensure_ascii=False) if not isinstance(result, str) else result)


async def execute_loop_subworkflow(db, owner_id, config, inputs, stack, budget, checkpoint_parent=None):
    field_name = str(config.get("items_field", "items"))
    if not field_name.isidentifier():
        raise ValueError("Loop items field must be a simple field name")
    items = inputs.get(field_name)
    if not isinstance(items, list):
        raise ValueError(f"Loop requires a list in input field: {field_name}")
    limit = int(config.get("max_items", 20))
    if limit < 1 or limit > 20 or len(items) > limit:
        raise ValueError("Sub-workflow Loop is limited to 20 items")
    results = []
    encoded_bytes = len(json.dumps({"items_processed": len(items), "results": []}).encode("utf-8"))
    for index, item in enumerate(items):
        item_input = dict(item) if isinstance(item, dict) else {}
        item_input.update({"item": item, "index": index})
        result = await execute_subworkflow(db, owner_id, config, item_input, stack, budget,
                                          checkpoint_parent=checkpoint_parent, loop_index=index)
        encoded_bytes = _append_loop_result(results, decode_output(result), encoded_bytes)
    encoded = json.dumps({"items_processed": len(items), "results": results}, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > 100_000:
        raise ValueError("Loop output exceeds 100 KB")
    return encoded


async def run_workflow_dag(db, workflow, run_id, input_data):
    from app.core.database import async_session
    run = await db.get(WorkflowRun, run_id)
    if run is None:
        return

    async def persist_reservation(used):
        async with async_session() as session:
            result = await session.execute(update(WorkflowRun).where(
                WorkflowRun.id == run_id, WorkflowRun.status == "running",
                WorkflowRun.model_requests_used == used - 1,
                WorkflowRun.model_requests_used < WorkflowRun.max_model_requests,
            ).values(model_requests_used=used))
            if result.rowcount != 1:
                raise RuntimeError("运行已停止或模型预算发生变化，未发送新的请求。")
            await session.commit()

    # Old runs are never silently restarted with an invented new allowance.
    if run.max_model_requests is None or run.model_requests_used is None:
        raise ValueError("旧运行没有模型请求预算，请新建运行。")
    budget = RequestBudget(run.max_model_requests, run.model_requests_used, persist_reservation)
    token = current_budget.set(budget)
    try:
        await _run_workflow_dag(db, workflow, run_id, input_data)
    finally:
        current_budget.reset(token)


async def _run_workflow_dag(db, workflow, run_id, input_data):
    from app.models.workflow_run import RunCheckpoint
    from types import SimpleNamespace
    checkpoint=await db.get(RunCheckpoint,run_id)
    if checkpoint is None:
        checkpoint=RunCheckpoint(run_id=run_id,definition=json.dumps({'name':workflow.name,
            'nodes':workflow.get_nodes(),'edges':workflow.get_edges()}),input_json=bounded_node_input(input_data),control='running')
        db.add(checkpoint)
        await db.commit()
    else:
        definition=json.loads(checkpoint.definition)
        input_data=json.loads(checkpoint.input_json)
        workflow=SimpleNamespace(id=workflow.id,user_id=workflow.user_id,name=definition['name'],
            get_nodes=lambda:definition['nodes'],get_edges=lambda:definition['edges'])
    nodes, edges = validate_graph(workflow.get_nodes(), workflow.get_edges())
    groups = topological_sort(nodes, edges)
    node_map = {n.id: n for n in nodes}
    run = await db.scalar(select(WorkflowRun).where(WorkflowRun.id == run_id))
    if run is None:
        return
    run.status = "running"
    if run.started_at is None:
        run.started_at = datetime.utcnow()
    run.total_nodes = len(nodes)
    await db.commit()
    await connection_manager.send_progress(run_id, {"status": "running", "total_nodes": len(nodes), "completed_nodes": 0})
    previous=(await db.scalars(select(NodeRunSnapshot).where(NodeRunSnapshot.run_id==run_id)
        .order_by(NodeRunSnapshot.execution_order))).all()
    snapshots = {s.node_id:s for s in previous if s.status=='completed'}
    order=max((s.execution_order for s in previous),default=-1)
    def next_order():
        nonlocal order
        order+=1
        return order
    async def stopped():
        control=await db.scalar(select(RunCheckpoint.control).where(RunCheckpoint.run_id==run_id))
        if control not in ('pause_requested','cancel_requested'):
            return False
        run.status='paused' if control=='pause_requested' else 'cancelled'
        if run.status=='cancelled': run.completed_at=datetime.utcnow()
        await db.commit()
        await connection_manager.send_progress(run_id,{'status':run.status,'completed_nodes':run.completed_nodes})
        return True
    nested_budget = {"remaining": 200}
    failed = False
    async def remember_model(node,connection):
        from app.services.run_guards import model_fingerprint
        definition=json.loads(checkpoint.definition)
        guards=definition.setdefault('model_guards',{})
        current=model_fingerprint(node.config,connection)
        if node.id in guards and guards[node.id]!=current:
            raise ValueError('原模型、服务地址或协议已变化，请新建运行，不能混用旧结果')
        guards[node.id]=current
        checkpoint.definition=json.dumps(definition)
        await db.commit()
    async def finish_snapshot(snapshot):
        snapshot.completed_at = datetime.utcnow()
        run.completed_nodes = len([item for item in snapshots.values() if item.status in ("completed", "skipped", "failed")])
        await db.commit()
        await connection_manager.broadcast_to_run(run_id, snapshot_event(snapshot))
        await connection_manager.send_progress(run_id, {"completed_nodes": run.completed_nodes, "total_nodes": run.total_nodes})

    execution_groups = []
    for group in groups:
        # Nodes in one topological layer are independent. Finish non-model nodes
        # first, then retain the concurrent fast path for sibling model nodes.
        non_model = [node_id for node_id in group if node_map[node_id].type != "llm"]
        model = [node_id for node_id in group if node_map[node_id].type == "llm"]
        if non_model:
            execution_groups.append(non_model)
        if model:
            execution_groups.append(model)

    for group in execution_groups:
        if await stopped(): return
        group=[id for id in group if id not in snapshots]
        if not group: continue
        # Sibling LLM nodes have no dependency on each other. Resolve their settings
        # with the shared DB session, then make at most three model calls concurrently.
        if not failed and len(group) > 1 and all(node_map[node_id].type == "llm" for node_id in group):
            prepared = []
            for node_id in group:
                node = node_map[node_id]
                snapshot = NodeRunSnapshot(run_id=run_id, node_id=node.id, node_type=node.type,
                    node_label=node.label, status="running", execution_order=next_order(),
                    started_at=datetime.utcnow(), input_data="{}", output_data="")
                snapshots[node.id] = snapshot
                db.add(snapshot)
                await db.commit()
                if failed:
                    snapshot.status = "skipped"
                    await finish_snapshot(snapshot)
                    continue
                try:
                    inputs = node_inputs(node, edges, snapshots, input_data)
                    if inputs is None:
                        snapshot.status = "skipped"
                        await finish_snapshot(snapshot)
                        continue
                    snapshot.input_data = bounded_node_input(inputs)
                    connection = await resolve_connection(db, workflow.user_id,
                                                          explicit_id=node.config.get("model_connection_id"))
                    await remember_model(node,connection)
                    await db.commit()
                    await connection_manager.broadcast_to_run(run_id, snapshot_event(snapshot))
                    await connection_manager.send_log(run_id, node.id, f"Node {node.label} starting")
                    prepared.append((node, snapshot, inputs, connection))
                except Exception as exc:
                    failed = True
                    snapshot.status = "failed"
                    snapshot.error_message = str(exc)
                    run.error_message = f"Node {node.label} failed: {exc}"
                    await connection_manager.send_error(run_id, run.error_message)
                    await finish_snapshot(snapshot)

            if failed:
                for _, snapshot, _, _ in prepared:
                    snapshot.status = "skipped"
                    await finish_snapshot(snapshot)
                continue

            semaphore = asyncio.Semaphore(3)

            async def call_llm(index, node, inputs, connection):
                async with semaphore:
                    try:
                        return index, bounded_node_output(await execute_llm_node(node.config, inputs, connection=connection)), None
                    except Exception as exc:
                        return index, "", exc

            tasks = [asyncio.create_task(call_llm(index, node, inputs, connection))
                     for index, (node, _, inputs, connection) in enumerate(prepared)]
            try:
                # Persist each result as soon as it finishes. Waiting for the slowest
                # sibling loses completed work on a restart and delays live progress.
                # Only this coroutine touches the shared database session.
                for completed in asyncio.as_completed(tasks):
                    index, output, error = await completed
                    node, snapshot, _, _ = prepared[index]
                    if error is None:
                        snapshot.output_data = output
                        snapshot.status = "completed"
                    else:
                        failed = True
                        snapshot.status = "failed"
                        snapshot.error_message = str(error)
                        run.error_message = f"Node {node.label} failed: {error}"
                        await connection_manager.send_error(run_id, run.error_message)
                    await finish_snapshot(snapshot)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            continue

        for node_id in group:
            if await stopped(): return
            node = node_map[node_id]
            snapshot = NodeRunSnapshot(run_id=run_id, node_id=node.id, node_type=node.type,
                node_label=node.label, status="running", execution_order=next_order(),
                started_at=datetime.utcnow(), input_data="{}", output_data="")
            snapshots[node.id] = snapshot
            db.add(snapshot)
            await db.commit()
            try:
                inputs = None if failed else node_inputs(node, edges, snapshots, input_data)
                if inputs is None:
                    snapshot.status = "skipped"
                else:
                    snapshot.input_data = bounded_node_input(inputs)
                    await db.commit()
                    await connection_manager.broadcast_to_run(run_id, snapshot_event(snapshot))
                    await connection_manager.send_log(run_id, node.id, f"Node {node.label} starting")
                    if node.type == 'llm':
                        connection = await resolve_connection(db, workflow.user_id, explicit_id=node.config.get('model_connection_id'))
                        await remember_model(node,connection)
                        await db.commit()
                        output = await execute_llm_node(node.config, inputs, connection=connection)
                    elif node.type == "project_report":
                        from app.core.service_connections import execute_project_report
                        output = await execute_project_report(db, workflow.user_id, node.config, inputs)
                    elif node.type in {"subworkflow", "sub_workflow"}:
                        output = await execute_subworkflow(db, workflow.user_id, node.config, inputs, (workflow.id,), nested_budget,
                                                           checkpoint_parent=snapshot)
                    elif node.type == "loop" and node.config.get("operation") == "sub_workflow":
                        output = await execute_loop_subworkflow(db, workflow.user_id, node.config, inputs, (workflow.id,), nested_budget,
                                                                checkpoint_parent=snapshot)
                    else:
                        output = await execute_node(node.type, node.config, inputs)
                    snapshot.output_data = bounded_node_output(output)
                    snapshot.status = "completed"
            except Exception as exc:
                failed = True
                snapshot.status = "failed"
                snapshot.error_message = str(exc)
                run.error_message = f"Node {node.label} failed: {exc}"
                await connection_manager.send_error(run_id, run.error_message)
            await finish_snapshot(snapshot)
    if await stopped(): return
    run.status = "failed" if failed else "completed"
    run.completed_at = datetime.utcnow()
    await db.commit()
    await db.refresh(run, ["model_requests_used"])
    await connection_manager.send_progress(run_id, {"status": run.status, "completed_nodes": run.completed_nodes, "total_nodes": run.total_nodes, "request_budget": run.request_budget})
