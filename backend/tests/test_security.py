import asyncio
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

from tests.unit_environment import TEMP

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from app.main import app
from app.core.config import Settings
from app.core.database import async_session, engine
from app.models.user import User

PROTECTED = ['/api/workflows']

from connection_cases import ConnectionCases
from native_cases import NativeCases
from budget_cases import BudgetCases
from nested_checkpoint_cases import NestedCheckpointCases
from idempotency_cases import IdempotencyCases
from runtime_cases import RuntimeCases

class SecurityTests(RuntimeCases, IdempotencyCases, NestedCheckpointCases, BudgetCases, NativeCases, ConnectionCases, unittest.TestCase):
    def test_nested_preflight_shares_one_runtime_probe_per_request_without_stale_cross_request_cache(self):
        from types import SimpleNamespace
        from app.services.workflow_preflight import check_workflow, check_nested_workflows
        child_nodes = [{'id':'code','type':'code','config':{'code':'output = input'}}, {'id':'out','type':'output','config':{}}]
        child = SimpleNamespace(name='child',get_nodes=lambda:child_nodes,get_edges=lambda:[])
        for root_code in (False,True):
            with self.subTest(root_code=root_code), patch('app.core.code_runner.runtime_ready',new=AsyncMock(return_value=True)) as runtime, \
                 patch('app.core.code_runner.run_python',new=AsyncMock()) as execute:
                nodes = [{'id':str(i),'type':'subworkflow','config':{'workflow_id':f'child-{i}'}} for i in range(3)]
                nodes += [{'id':'end','type':'output','config':{}}]
                if root_code:
                    nodes.append(child_nodes[0])
                async def inspect():
                    db = SimpleNamespace(scalar=AsyncMock(return_value=child))
                    report = await check_workflow(nodes,[],{})
                    return await check_nested_workflows(report,nodes,db,'owner','root')
                first = asyncio.run(inspect())
                self.assertTrue(first['ready'],first)
                runtime.assert_awaited_once()
                runtime.return_value = False
                second = asyncio.run(inspect())
                self.assertFalse(second['ready'])
                self.assertEqual(runtime.await_count,2)
                self.assertEqual(sum(p['code']=='code_runtime' for p in second['issues']),4 if root_code else 3)
                execute.assert_not_awaited()

    def test_nested_preflight_bounds_reference_traversal_and_caches_repeated_children(self):
        from types import SimpleNamespace
        from app.services.workflow_preflight import check_nested_workflows
        child = SimpleNamespace(name='shared', get_nodes=lambda:[{'id':'out','type':'output','config':{}}], get_edges=lambda:[])
        db = SimpleNamespace(scalar=AsyncMock(return_value=child))
        references = [{'id':str(index), 'type':'subworkflow', 'config':{'workflow_id':'shared-id'}} for index in range(201)]
        result = asyncio.run(check_nested_workflows({'ready':True,'issues':[],'execution_groups':[]}, references, db, 'owner', 'root'))
        self.assertFalse(result['ready'])
        self.assertIn('subworkflow_check_limit',{p['code'] for p in result['issues']})
        db.scalar.assert_awaited_once()

    def test_nested_preflight_checks_owned_children_without_executing_or_leaking_foreign_details(self):
        _, headers = self.account()
        _, foreign = self.account()
        def node(id, type, config=None, mapping=None):
            return {'id':id,'type':type,'label':id,'position':{'x':0,'y':0},'config':config or {},'input_mapping':mapping or {}}
        root = self.client.post('/api/workflows', headers=headers, json={'name':'root'}).json()
        child_nodes = [node('calc','tool',{'tool':'calculator','tool_config':{'expression':'sum([1])'}}),
            node('post','http',{'url':'https://example.com','method':'POST'}), node('model','llm'),
            node('out','output',mapping={'value':'input.future'})]
        child = self.client.post('/api/workflows', headers=headers, json={'name':'owned-child','nodes':child_nodes}).json()
        hidden = self.client.post('/api/workflows', headers=foreign, json={'name':'PRIVATE-CHILD-NAME','nodes':child_nodes}).json()
        draft = {'nodes':[node('nested','subworkflow',{'workflow_id':child['id']}), node('end','output')], 'edges':[], 'input_data':{}}
        path = '/api/workflows/'+root['id']
        with patch('app.services.workflow_engine.execute_http_node', new=AsyncMock()) as http, \
             patch('app.services.workflow_engine.execute_llm_node', new=AsyncMock()) as model:
            checked = self.client.post(path+'/preflight', headers=headers, json=draft)
        self.assertEqual(checked.status_code,200,checked.text)
        self.assertFalse(checked.json()['ready'])
        issues = checked.json()['issues']
        self.assertTrue({'expression_invalid','http_write','model_runtime'} <= {p['code'] for p in issues})
        self.assertFalse(any(p['code']=='missing_input' for p in issues))
        self.assertTrue(all(p['node_id']=='nested' for p in issues))
        self.assertTrue(any(p.get('subworkflow_path') == ['owned-child'] for p in issues))
        http.assert_not_awaited(); model.assert_not_awaited()
        draft['nodes'][0]['config']['workflow_id'] = hidden['id']
        denied = self.client.post(path+'/preflight', headers=headers, json=draft)
        self.assertFalse(denied.json()['ready'])
        self.assertNotIn('PRIVATE-CHILD-NAME',denied.text)
        self.assertIn('subworkflow_access',{p['code'] for p in denied.json()['issues']})
        self.assertEqual(self.client.get(path,headers=headers).json()['nodes'],[])
        self.assertEqual(self.client.get(path+'/runs',headers=headers).json()['total'],0)

    def test_nested_preflight_detects_reference_cycles_depth_and_missing_output(self):
        _, headers = self.account()
        def node(id,type,config=None):
            return {'id':id,'type':type,'label':id,'position':{'x':0,'y':0},'config':config or {}}
        def create(name,nodes):
            return self.client.post('/api/workflows',headers=headers,json={'name':name,'nodes':nodes}).json()
        root = create('root',[])
        path = '/api/workflows/'+root['id']+'/preflight'
        def check(child_id):
            return self.client.post(path,headers=headers,json={'nodes':[node('sub','sub_workflow',{'workflow_id':child_id}),node('end','output')],'edges':[]}).json()
        cycle = create('cycle',[node('back','subworkflow',{'workflow_id':root['id']}),node('out','output')])
        self.assertIn('subworkflow_cycle',{p['code'] for p in check(cycle['id'])['issues']})
        leaf = create('leaf',[node('out','output')])
        chain = leaf['id']
        for level in range(2):
            chain = create('level'+str(level),[node('sub','subworkflow',{'workflow_id':chain}),node('out','output')])['id']
        self.assertTrue(check(chain)['ready'])  # Three child levels match the runtime limit.
        deep = create('too-deep',[node('sub','subworkflow',{'workflow_id':chain}),node('out','output')])
        self.assertIn('subworkflow_depth',{p['code'] for p in check(deep['id'])['issues']})
        no_output = create('no-output',[node('start','input')])
        missing = check(no_output['id'])
        self.assertFalse(missing['ready'])
        self.assertTrue(any(p['code']=='missing_output' and p['severity']=='error' for p in missing['issues']))

    def test_preflight_checks_draft_without_saving_or_executing(self):
        _, headers = self.account()
        _, foreign = self.account()
        workflow = self.client.post('/api/workflows', headers=headers, json={'name': 'Preflight'}).json()
        path = f"/api/workflows/{workflow['id']}"
        def node(id, type, config=None, mapping=None):
            return {'id': id, 'type': type, 'label': id, 'position': {'x': 0, 'y': 0},
                    'config': config or {}, 'input_mapping': mapping or {}}
        draft = {'nodes': [node('start', 'input'), node('write', 'http', {'url': 'https://example.com', 'method': 'POST'}),
                           node('end', 'output')], 'edges': [
            {'source_node_id': 'start', 'target_node_id': 'write'},
            {'source_node_id': 'write', 'target_node_id': 'end'}], 'input_data': {'value': 'test'}}
        self.assertEqual(self.client.post(path + '/preflight', json=draft).status_code, 401)
        self.assertEqual(self.client.post(path + '/preflight', headers=foreign, json=draft).status_code, 404)
        with patch('app.services.workflow_engine.execute_http_node', new=AsyncMock()) as http, \
             patch('app.services.workflow_engine.execute_llm_node', new=AsyncMock()) as model:
            result = self.client.post(path + '/preflight', headers=headers, json=draft)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()['ready'])
        self.assertEqual(result.json()['execution_groups'], [['start'], ['write'], ['end']])
        self.assertEqual(result.json()['issues'][0]['code'], 'http_write')
        http.assert_not_awaited(); model.assert_not_awaited()
        saved = self.client.get(path, headers=headers).json()
        self.assertEqual(saved['nodes'], [])
        self.assertEqual(saved['version'], workflow['version'])
        self.assertEqual(self.client.get(path + '/runs', headers=headers).json()['total'], 0)
        invalid = {**draft, 'edges': draft['edges'] + [{'source_node_id': 'end', 'target_node_id': 'start'}]}
        failed = self.client.post(path + '/preflight', headers=headers, json=invalid)
        self.assertFalse(failed.json()['ready'])
        self.assertEqual(failed.json()['issues'][0]['code'], 'graph_invalid')
        config = {'nodes': [node('bad', 'code', {'code': 'result = ('}),
                           node('http', 'http', {'url': 'https://user:private-secret@example.com', 'retries': 3}),
                           node('loop', 'loop', {'max_items': True, 'operation': {}}),
                           node('map', 'output', mapping={'value': 'input.missing'})], 'edges': [], 'input_data': {}}
        with patch('app.core.code_runner.runtime_ready', new=AsyncMock(return_value=False)) as runtime:
            checked = self.client.post(path + '/preflight', headers=headers, json=config)
        self.assertEqual(checked.status_code, 200, checked.text)
        self.assertFalse(checked.json()['ready'])
        codes = {item['code'] for item in checked.json()['issues']}
        self.assertTrue({'code_syntax', 'code_runtime', 'http_address', 'http_retry', 'loop_limit', 'loop_operation', 'missing_input'} <= codes)
        self.assertNotIn('private-secret', checked.text)
        runtime.assert_awaited_once()

    def test_preflight_checks_model_http_and_output_templates_using_runtime_rules_without_requests(self):
        from app.services.workflow_preflight import check_workflow
        from app.services.workflow_engine import render_simple_template
        def nodes(template):
            return [{'id':'model','type':'llm','config':{'user_prompt':template}},
                    {'id':'http','type':'http','config':{'url':'https://example.com','body':template}},
                    {'id':'output','type':'output','config':{'format':template}}]
        with patch('app.services.workflow_engine.execute_llm_node') as llm, \
             patch('app.services.workflow_engine.execute_http_node') as http:
            for template in ('{"answer":"{value}"}', '{{literal}} {upstream}', '{input}', '{data}'):
                report = asyncio.run(check_workflow(nodes(template),[],{}))
                self.assertTrue(report['ready'],report)
                render_simple_template(template,{},strict=False)
            for template in ('{value.__class__}','{value[0]}','{value!r}','{value:>10}',None,'x'*100001):
                report = asyncio.run(check_workflow(nodes(template),[],{}))
                self.assertFalse(report['ready'],report)
                self.assertEqual({p['node_id'] for p in report['issues'] if p['code']=='template_invalid'},
                                 {'model','output'} if not isinstance(template,str) else {'model','http','output'})
            llm.assert_not_called()
            http.assert_not_called()

    def test_preflight_checks_expressions_and_loop_templates_without_running_them(self):
        from app.services.workflow_preflight import check_workflow
        from app.core.safe_expression import validate_expression, evaluate
        def node(id, type, config):
            return {"id": id, "type": type, "config": config}
        invalid = [node("branch", "branch", {"condition": "False and __import__('os')"}),
                   node("loop", "loop", {"expression": "item.value", "items_field": "items.value"}),
                   node("sub", "loop", {"operation": "sub_workflow", "max_items": 21, "workflow_id": "child"}),
                   node("template", "loop", {"operation": "text_template", "template": "{item.__class__}"}),
                   node("calc", "tool", {"tool": "calculator", "tool_config": {"expression": "1 + ("}}),
                   node("unknown", "tool", {"tool": {}}),
                   node("http", "http", {"url": "https://example.com:99999", "backoff_ms": True}),
                   node("end", "output", {})]
        report = asyncio.run(check_workflow(invalid, [], {}))
        self.assertFalse(report["ready"])
        codes = {item["code"] for item in report["issues"]}
        self.assertTrue({"expression_invalid", "loop_field", "loop_limit", "template_invalid",
                         "tool_unknown", "http_address", "http_backoff"} <= codes)
        valid = [node("branch", "branch", {"condition": "input['unknown'] > 0"}),
                 node("loop", "loop", {"expression": "item['price'] * 2"}),
                 node("sub", "loop", {"operation": "sub_workflow", "workflow_id": "child"}),
                 node("template", "loop", {"operation": "text_template", "template": "第 {index} 项：{item}"}),
                 node("end", "output", {})]
        report = asyncio.run(check_workflow(valid, [], {}))
        self.assertTrue(report["ready"], report)
        # Static validation cannot require inputs or perform even pure arithmetic.
        validate_expression("1 / 0")
        validate_expression("input['missing']")
        for expression in ("1e999", "[1][0:1]", "True or sum([1])", "{'key': 1}"):
            with self.assertRaises(ValueError):
                validate_expression(expression)
        self.assertEqual(evaluate("item['price'] * 2", {"item": {"price": 4}}), 8)
        self.assertEqual(evaluate("item['price'] * 2", {"item": {"price": 7}}), 14)
        self.assertFalse(evaluate("item['price'] > 5", {"item": {"price": 4}}))
        self.assertTrue(evaluate("item['price'] > 5", {"item": {"price": 7}}))

    def test_startup_marks_interrupted_background_run_failed(self):
        from app.models.workflow_run import WorkflowRun, NodeRunSnapshot
        from app.routers.workflows import recover_interrupted_runs
        _, headers = self.account()
        workflow_id = self.client.post('/api/workflows', headers=headers, json={
            'name': 'Recovery', 'nodes': [{'id': 'start', 'type': 'input', 'label': 'Start', 'position': {'x': 0, 'y': 0}, 'config': {}}], 'edges': []}).json()['id']

        async def check():
            async with async_session() as db:
                run = WorkflowRun(workflow_id=workflow_id, status='running')
                db.add(run)
                await db.flush()
                db.add(NodeRunSnapshot(run_id=run.id, node_id='start', node_type='input', status='running'))
                await db.commit()
                run_id = run.id
            await recover_interrupted_runs()
            async with async_session() as db:
                recovered = await db.get(WorkflowRun, run_id)
                self.assertEqual(recovered.status, 'failed')
                self.assertIn('重启', recovered.error_message)
                snapshot = (await db.scalars(select(NodeRunSnapshot).where(NodeRunSnapshot.run_id == run_id))).one()
                self.assertEqual(snapshot.status, 'failed')
        asyncio.run(check())

    @classmethod
    def setUpClass(cls):
        if Path(engine.url.database).resolve() != (Path(TEMP.name) / 'test.db').resolve():
            raise RuntimeError('Refusing to run API unit tests outside the isolated test database')
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        asyncio.run(engine.dispose())
        TEMP.cleanup()

    def test_practical_templates_import_and_run_with_examples(self):
        _, headers = self.account()
        templates = {template["name"]: template for template in self.client.get('/api/templates').json()['templates']}
        for name, expected in (("文本统计", 'characters'), ("批量计算", 'items_processed'),
                               ("清单筛选与去重", 'removed_count')):
            template = templates[name]
            nodes = json.loads(template['nodes'])
            example = nodes[0]['config']['default_value']
            self.assertTrue(example)
            imported = self.client.post('/api/templates/' + template['id'] + '/import', headers=headers)
            self.assertEqual(imported.status_code, 200, imported.text)
            workflow_id = imported.json()['id']
            try:
                parsed = json.loads(example)
                input_data = parsed if isinstance(parsed, dict) else {'input': example}
            except json.JSONDecodeError:
                input_data = {'input': example}
            started = self.client.post(f'/api/workflows/{workflow_id}/execute', headers=headers,
                                       json={'input_data': input_data})
            self.assertEqual(started.status_code, 200, started.text)
            detail = self.client.get(f'/api/workflows/{workflow_id}/runs/{started.json()["id"]}', headers=headers)
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual(detail.json()['status'], 'completed', detail.text)
            self.assertIn(expected, detail.text)
        from app.services.template_service import seed_templates
        async def reseed():
            async with async_session() as db:
                await seed_templates(db)
        asyncio.run(reseed())
        refreshed = {template["name"]: template for template in self.client.get('/api/templates').json()['templates']}
        self.assertEqual(refreshed["文本统计"]["id"], templates["文本统计"]["id"])
        self.assertEqual(refreshed["文本统计"]["usage_count"], templates["文本统计"]["usage_count"] + 1)

    def test_llm_missing_key_does_not_create_network_client(self):
        from app.core.config import settings
        from app.core.model_config import ModelConfigurationError
        from app.services.workflow_engine import execute_llm_node
        with patch.object(settings, 'deepseek_api_key', ''), patch('langchain_openai.ChatOpenAI') as client:
            with self.assertRaises(ModelConfigurationError):
                asyncio.run(execute_llm_node({}, {}))
            client.assert_not_called()

    def test_builtin_tool_nodes_execute_and_reject_unsupported_tools(self):
        from app.services.workflow_engine import execute_tool_node
        run = lambda config, inputs: asyncio.run(execute_tool_node(config, inputs))
        self.assertEqual(run({"tool": "calculator", "tool_config": {"expression": "input['price'] * input['count']"}},
                             {"price": 12, "count": 3}), "36")
        self.assertIn('"name": "Alice"', run({"tool": "json_parser"}, {"text": '{"name":"Alice"}'}))
        self.assertEqual(run({"tool": "text_formatter", "tool_config": {"template": "Hello {name}"}},
                             {"name": "Alice"}), "Hello Alice")
        self.assertEqual(json.loads(run({"tool": "text_stats"}, {"text": "one two\nthree"})),
                         {"characters": 13, "lines": 2, "words": 3})
        for config in ({"tool": "unknown"}, {"tool": "text_formatter", "tool_config": {"template": "{input.__class__}"}}):
            with self.assertRaises(ValueError):
                run(config, {})

    def test_loop_and_industry_tools_process_real_inputs(self):
        from app.services.workflow_engine import execute_loop_node, execute_tool_node
        loop = json.loads(asyncio.run(execute_loop_node({"items_field": "items", "operation": "map_expression", "expression": "item * 2"}, {"items": [2, 3]})))
        self.assertEqual(loop, {"items_processed": 2, "results": [4, 6]})
        with self.assertRaises(ValueError):
            asyncio.run(execute_loop_node({"max_items": 1}, {"items": [1, 2]}))
        reconcile = json.loads(asyncio.run(execute_tool_node({"tool": "reconcile_entries"}, {
            "ledger": [{"reference": "A", "amount": "10"}], "bank": [{"reference": "A", "amount": "10"}]})))
        self.assertEqual(reconcile["matched_count"], 1)
        self.assertEqual(reconcile["difference"], "0")
        ratios = json.loads(asyncio.run(execute_tool_node({"tool": "financial_ratios"}, {
            "revenue": 100, "net_income": 10, "assets": 200, "liabilities": 50})))
        self.assertEqual(ratios["net_margin_percent"], "10.00")

    def test_json_parser_rejects_ambiguous_fields_and_non_finite_numbers(self):
        from app.services.workflow_engine import execute_tool_node
        def parse(value):
            return asyncio.run(execute_tool_node({'tool': 'json_parser'}, {'text': value}))
        for value in ('{"amount":100,"amount":1}', '{"nested":{"id":"A","id":"B"}}',
                      '{"amount":NaN}', '{"amount":Infinity}', '{"amount":-Infinity}',
                      {'amount': float('nan')}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse(value)
        valid = '[{"id":1,"active":true},{"id":2,"value":null,"text":"NaN"}]'
        self.assertEqual(json.loads(parse(valid)), json.loads(valid))
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            parse(' ' * 100001)

    def test_deduplication_preserves_typed_keys_for_later_joins(self):
        from app.services.workflow_engine import execute_tool_node
        rows = [{'id': 1, 'label': 'integer'}, {'id': True, 'label': 'boolean'},
                {'id': 1.0, 'label': 'float'}, {'id': '1', 'label': 'string'},
                {'id': 1, 'label': 'repeated integer'}]
        result = json.loads(asyncio.run(execute_tool_node(
            {'tool': 'deduplicate_items', 'tool_config': {'key_field': 'id'}}, {'items': rows})))
        self.assertEqual(result['removed_count'], 1)
        self.assertEqual([item['label'] for item in result['items']], ['integer', 'boolean', 'float', 'string'])
        joined = json.loads(asyncio.run(execute_tool_node(
            {'tool': 'join_items', 'tool_config': {'key_field': 'id'}},
            {'left': result['items'], 'right': rows[:4]})))
        self.assertEqual(joined['match_count'], 4)
        self.assertTrue(all(pair['left']['label'] == pair['right']['label'] for pair in joined['matches']))

    def test_pipeline_tools_filter_deduplicate_sort_group_and_join(self):
        from app.services.workflow_engine import execute_tool_node
        run = lambda name, config, inputs: json.loads(asyncio.run(execute_tool_node({"tool": name, "tool_config": config}, inputs)))
        rows = [{"id": 1, "category": "A", "amount": 10, "status": "ready"},
                {"id": 1, "category": "A", "amount": 10, "status": "ready"},
                {"id": 2, "category": "B", "amount": 5, "status": "pending"}]
        selected = run("filter_items", {"expression": "item['status'] == 'ready'"}, {"items": rows})
        self.assertEqual(selected["matched_count"], 2)
        distinct = run("deduplicate_items", {"key_field": "id"}, selected)
        self.assertEqual(distinct["removed_count"], 1)
        sorted_rows = run("sort_items", {"sort_field": "amount", "order": "descending"}, {"items": rows})
        self.assertEqual([item["id"] for item in sorted_rows["items"]], [1, 1, 2])
        top_two = run("sort_items", {"sort_field": "amount", "order": "descending", "limit": "2"},
                      {"items": rows})
        self.assertEqual([item["amount"] for item in top_two["items"]], [10, 10])
        self.assertEqual((top_two["selected_count"], top_two["total_count"]), (2, 3))
        for invalid_limit in (0, 201, 1.5, True, "two"):
            with self.subTest(limit=invalid_limit), self.assertRaisesRegex(ValueError, "Sort limit"):
                run("sort_items", {"limit": invalid_limit}, {"items": rows})
        numeric = run("sort_items", {"sort_field": "amount"},
                      {"items": [{"amount": 10}, {"amount": 2}, {"amount": None}]})
        self.assertEqual([item["amount"] for item in numeric["items"]], [2, 10, None])
        with self.assertRaisesRegex(ValueError, "only numbers or only text"):
            run("sort_items", {"sort_field": "amount"}, {"items": [{"amount": 2}, {"amount": "3"}]})
        grouped = run("group_items", {"group_field": "category", "value_field": "amount"}, {"items": rows})
        self.assertEqual(grouped["groups"][0]["sum"], "20")
        linked = run("join_items", {"key_field": "id"}, {"left": distinct["items"], "right": [{"id": 1, "name": "One"}]})
        self.assertEqual(linked["match_count"], 1)
        self.assertEqual(linked["matches"][0]["right"]["name"], "One")
        with self.assertRaises(ValueError):
            run("filter_items", {"expression": "__import__('os')"}, {"items": rows})
        with self.assertRaises(ValueError):
            run("join_items", {"key_field": "id"}, {"left": [{"id": 1}] * 15, "right": [{"id": 1}] * 15})

    def test_loop_stops_subworkflows_as_soon_as_output_exceeds_byte_limit(self):
        from app.services.workflow_engine import execute_loop_subworkflow
        with patch('app.services.workflow_engine.execute_subworkflow', new_callable=AsyncMock,
                   side_effect=[json.dumps('中' * 20000, ensure_ascii=False)] * 3) as child:
            with self.assertRaisesRegex(ValueError, 'remaining iterations were not executed'):
                asyncio.run(execute_loop_subworkflow(None, 'owner', {'max_items': 3},
                    {'items': [1, 2, 3]}, ('parent',), {'remaining': 200}))
        self.assertEqual(child.await_count, 2)

    def test_loop_byte_limit_includes_json_escaping_and_preserves_small_results(self):
        from app.services.workflow_engine import execute_loop_node
        self.assertEqual(json.loads(asyncio.run(execute_loop_node(
            {'operation': 'text_template', 'template': '{item}'}, {'items': ['中文', '\n']})))['results'], ['中文', '\n'])
        with self.assertRaisesRegex(ValueError, '100 KB'):
            asyncio.run(execute_loop_node({'operation': 'text_template', 'template': '{item}'},
                                          {'items': ['中' * 40000]}))
        with self.assertRaisesRegex(ValueError, '100 KB'):
            asyncio.run(execute_loop_node({'operation': 'text_template', 'template': '{item}'},
                                          {'items': ['\n' * 60000]}))

    def test_subworkflow_runs_saved_child_and_blocks_recursion_or_other_owner(self):
        from app.models.workflow import Workflow
        from app.services.workflow_engine import execute_subworkflow
        owner, _ = self.account()
        other, _ = self.account()
        async def check():
            async with async_session() as db:
                child = Workflow(user_id=owner["id"], name="Child", nodes=json.dumps([
                    {"id": "in", "type": "input", "label": "Input"},
                    {"id": "out", "type": "output", "label": "Output"}], ensure_ascii=False),
                    edges=json.dumps([{"source_node_id": "in", "target_node_id": "out"}]))
                db.add(child)
                await db.commit()
                result = await execute_subworkflow(db, owner["id"], {"workflow_id": child.id}, {"value": 42}, ("parent",), {"remaining": 20})
                self.assertEqual(json.loads(result), {"value": 42})
                with self.assertRaisesRegex(ValueError, "Recursive"):
                    await execute_subworkflow(db, owner["id"], {"workflow_id": child.id}, {}, (child.id,), {"remaining": 20})
                with self.assertRaisesRegex(ValueError, "access denied"):
                    await execute_subworkflow(db, other["id"], {"workflow_id": child.id}, {}, ("parent",), {"remaining": 20})
        asyncio.run(check())

    def test_saved_workflow_executes_loop_and_subworkflow_end_to_end(self):
        _, headers = self.account()
        def node(node_id, kind, config=None):
            return {"id": node_id, "type": kind, "label": node_id, "position": {"x": 0, "y": 0}, "config": config or {}}
        child = self.client.post("/api/workflows", headers=headers, json={"name": "Child loop", "nodes": [
            node("input", "input"), node("loop", "loop", {"items_field": "items", "expression": "item * 2"}), node("output", "output")],
            "edges": [{"source_node_id": "input", "target_node_id": "loop"}, {"source_node_id": "loop", "target_node_id": "output"}]})
        self.assertEqual(child.status_code, 201, child.text)
        parent = self.client.post("/api/workflows", headers=headers, json={"name": "Parent", "nodes": [
            node("input", "input"), node("sub", "sub_workflow", {"workflow_id": child.json()["id"]}), node("output", "output")],
            "edges": [{"source_node_id": "input", "target_node_id": "sub"}, {"source_node_id": "sub", "target_node_id": "output"}]})
        self.assertEqual(parent.status_code, 201, parent.text)
        workflow_id = parent.json()["id"]
        run = self.client.post(f"/api/workflows/{workflow_id}/execute", headers=headers, json={"input_data": {"items": [2, 4]}})
        self.assertEqual(run.status_code, 200, run.text)
        detail = self.client.get(f"/api/workflows/{workflow_id}/runs/{run.json()['id']}", headers=headers).json()
        self.assertEqual(detail["status"], "completed", detail)
        self.assertIn('"results": [4, 8]', detail["snapshots"][1]["output_data"])

        item_child = self.client.post("/api/workflows", headers=headers, json={"name": "Item processor", "nodes": [
            node("input", "input"), node("output", "output")],
            "edges": [{"source_node_id": "input", "target_node_id": "output"}]})
        self.assertEqual(item_child.status_code, 201, item_child.text)
        batch = self.client.post("/api/workflows", headers=headers, json={"name": "Batch processor", "nodes": [
            node("input", "input"), node("loop", "loop", {"items_field": "items", "operation": "sub_workflow",
                "workflow_id": item_child.json()["id"], "max_items": 20}), node("output", "output")],
            "edges": [{"source_node_id": "input", "target_node_id": "loop"}, {"source_node_id": "loop", "target_node_id": "output"}]})
        self.assertEqual(batch.status_code, 201, batch.text)
        run = self.client.post(f"/api/workflows/{batch.json()['id']}/execute", headers=headers,
            json={"input_data": {"items": [{"amount": 10}, {"amount": 20}]}})
        self.assertEqual(run.status_code, 200, run.text)
        detail = self.client.get(f"/api/workflows/{batch.json()['id']}/runs/{run.json()['id']}", headers=headers).json()
        self.assertEqual(detail["status"], "completed", detail)
        processed = json.loads(detail["snapshots"][1]["output_data"])
        self.assertEqual(processed["items_processed"], 2)
        self.assertEqual([item["amount"] for item in processed["results"]], [10, 20])

    def account(self):
        username = "test_" + secrets.token_hex(6)
        password = "test-password-123"
        response = self.client.post("/api/auth/register", json={"username": username, "email": username + "@example.com", "password": password})
        self.assertIn(response.status_code, (200, 201), response.text)
        data = response.json()
        return data["user"], {"Authorization": "Bearer " + data["access_token"]}

    def test_basic_workflow_contract_and_stats(self):
        user, headers = self.account()
        _, other = self.account()
        login = self.client.post('/api/auth/login', json={'username': user['username'], 'password': 'test-password-123'})
        self.assertEqual(login.status_code, 200)
        self.assertTrue(login.json()['access_token'])
        graph = {'nodes': [{'id': 'in', 'type': 'input', 'label': 'Input', 'position': {'x': 10, 'y': 20}, 'config': {'text': 'saved'}}], 'edges': []}
        created = self.client.post('/api/workflows', headers=headers, json={'name': 'Graph', **graph})
        self.assertEqual(created.status_code, 201, created.text)
        workflow = created.json()
        path = '/api/workflows/' + workflow['id']
        self.assertEqual(self.client.get(path, headers=headers).json()['nodes'][0]['config'], {'text': 'saved'})
        updated = self.client.put(path, headers=headers, json={'name': 'Changed', **graph})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()['version'], workflow['version'] + 1)
        self.assertEqual(self.client.get('/api/workflows', headers=headers).json()['total'], 1)
        stats = self.client.get('/api/stats', headers=headers)
        self.assertEqual(stats.status_code, 200, stats.text)
        self.assertEqual(stats.json()['workflows_count'], 1)
        self.assertEqual(self.client.get('/api/stats', headers=other).json()['workflows_count'], 0)
        self.assertEqual(self.client.get('/api/stats').status_code, 401)
        self.assertEqual(self.client.delete(path, headers=other).status_code, 404)
        deleted = self.client.delete(path, headers=headers)
        self.assertEqual(deleted.status_code, 204, deleted.text)
        self.assertEqual(deleted.content, b'')
        self.assertEqual(self.client.get(path, headers=headers).status_code, 404)
        templates = self.client.get('/api/templates').json()['templates']
        self.assertTrue(templates)
        imported = self.client.post('/api/templates/' + templates[0]['id'] + '/import', headers=headers)
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertTrue(self.client.get('/api/workflows/' + imported.json()['id'], headers=headers).json()['nodes'])

    def test_health_and_no_auth(self):
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        for path in PROTECTED:
            self.assertEqual(self.client.get(path).status_code, 401, path)

    def test_missing_and_weak_secrets_rejected(self):
        for value in ("", "change-me", "change-me-to-a-random-secret-key-32chars", "pipeflow-secret-key-change-in-production"):
            with self.assertRaises(ValueError):
                Settings(secret_key=value, _env_file=None)
        with patch.dict(os.environ):
            os.environ.pop("SECRET_KEY", None)
            with self.assertRaises(ValueError):
                Settings(_env_file=None)

    def test_disabled_account_token_rejected(self):
        user, headers = self.account()
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 200)
        async def disable():
            async with async_session() as db:
                await db.execute(update(User).where(User.id == user["id"]).values(is_active=False))
                await db.commit()
        asyncio.run(disable())
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 403)
        response = self.client.post("/api/auth/login", json={"username": user["username"], "password": "test-password-123"})
        self.assertIn(response.status_code, (401, 403))

    def test_forged_token_rejected(self):
        _, headers = self.account()
        headers["Authorization"] += "tampered"
        self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)


    def test_safe_expression_blocks_execution_and_large_values(self):
        from app.core.safe_expression import evaluate
        self.assertEqual(evaluate("(2 + 3) * 4"), 20)
        self.assertTrue(evaluate("input['score'] > 0.5", {"input": {"score": 0.8}}))
        for expression in ("__import__('os')", "().__class__", "2**999999999", "'a' * 999999999", "1e999", "[1]*999999999"):
            with self.assertRaises((ValueError, SyntaxError)):
                evaluate(expression)

    def test_http_rejects_private_mixed_dns_and_unsafe_urls(self):
        from app.core.safe_http import public_target
        async def check():
            loop = asyncio.get_running_loop()
            for ip in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "::ffff:127.0.0.1", "224.0.0.1"):
                with patch.object(loop, "getaddrinfo", AsyncMock(return_value=[(None,None,None,None,(ip,80))])):
                    with self.assertRaises(ValueError):
                        await public_target("http://example.com")
            with patch.object(loop, "getaddrinfo", AsyncMock(return_value=[(None,None,None,None,("8.8.8.8",80)),(None,None,None,None,("127.0.0.1",80))])):
                with self.assertRaises(ValueError):
                    await public_target("http://example.com")
            for url in ("file:///tmp/test", "http://user:pass@example.com", "http://example.com:8080"):
                with self.assertRaises(ValueError):
                    await public_target(url)
            with patch.object(loop, "getaddrinfo", AsyncMock(return_value=[(None,None,None,None,("8.8.8.8",443))])):
                target, host = await public_target("https://example.com/a?q=1")
                self.assertEqual(str(target), "https://8.8.8.8/a?q=1")
                self.assertEqual(host, "example.com")
        asyncio.run(check())

    def test_http_redirect_and_oversize_response_blocked(self):
        import httpx
        from app.core import safe_http
        real_client = httpx.AsyncClient
        async def check():
            for response in (httpx.Response(302, headers={"Location":"http://127.0.0.1/"}), httpx.Response(200, content=b'x' * (safe_http.MAX_RESPONSE_BYTES + 1))):
                seen = []
                def handler(request):
                    seen.append(request)
                    return response
                def client(**kwargs):
                    self.assertFalse(kwargs['trust_env'])
                    self.assertFalse(kwargs['follow_redirects'])
                    return real_client(transport=httpx.MockTransport(handler), **kwargs)
                with patch.object(safe_http, "public_target", AsyncMock(return_value=(httpx.URL("https://8.8.8.8/a"), "example.com"))), patch.object(safe_http.httpx, "AsyncClient", client):
                    with self.assertRaises(ValueError):
                        await safe_http.request_public("https://example.com/a", headers={"Host":"127.0.0.1"})
                self.assertEqual(len(seen), 1)
                self.assertEqual(seen[0].headers['host'], 'example.com')
                self.assertEqual(seen[0].extensions['sni_hostname'], 'example.com')
        asyncio.run(check())

    def test_workflows_published_api_and_runs_require_owner(self):
        _, a=self.account(); _, b=self.account()
        r=self.client.post('/api/workflows',headers=a,json={'name':'private'})
        self.assertEqual(r.status_code,201,r.text)
        wid=r.json()['id']
        path=f'/api/workflows/{wid}'
        for method,suffix,body in [('GET','',None),('PUT','',{'name':'x'}),('DELETE','',None),('POST','/execute',{}),('GET','/runs',None),('GET','/versions',None),('POST','/publish',{'api_path':'test'}),('POST','/rollback/1',{})]:
            result=self.client.request(method,path+suffix,headers=b,json=body)
            self.assertEqual(result.status_code,404,(suffix,result.text))
        api_path='private-'+secrets.token_hex(5)
        self.assertEqual(self.client.post(path+'/publish',headers=a,json={'api_path':api_path}).status_code,200)
        self.assertEqual(self.client.post('/api/published/'+api_path,json={}).status_code,401)
        self.assertEqual(self.client.post('/api/published/'+api_path,headers=b,json={}).status_code,404)
        result=self.client.post('/api/published/'+api_path,headers=a,json={})
        self.assertEqual(result.status_code,200,result.text)
        rid=result.json()['id']
        self.assertEqual(self.client.get(path+'/runs/'+rid,headers=b).status_code,404)
        from starlette.websockets import WebSocketDisconnect
        for token,code in [('',4401),(b['Authorization'][7:],4404)]:
            with self.client.websocket_connect('/api/workflows/ws/'+rid) as ws:
                ws.send_json({'token':token})
                with self.assertRaises(WebSocketDisconnect) as err: ws.receive_json()
                self.assertEqual(err.exception.code,code)
        with self.client.websocket_connect('/api/workflows/ws/'+rid) as ws:
            ws.send_json({'token':a['Authorization'][7:]})
            self.assertEqual(ws.receive_json()['type'],'authenticated')

    def test_code_is_disabled_and_limits_enforced(self):
        _, headers=self.account()
        r=self.client.post('/api/workflows',headers=headers,json={'name':'code','nodes':[{'id':'code','type':'code','label':'code','position':{'x':0,'y':0},'config':{'code':'print(1)'}}]})
        self.assertEqual(r.status_code,201,r.text)
        with patch('app.core.code_runner.runtime_ready', new=AsyncMock(return_value=False)):
            self.assertEqual(self.client.post('/api/workflows/'+r.json()['id']+'/execute',headers=headers,json={}).status_code,503)
        from app.services.workflow_engine import execute_code_node
        from app.core.config import settings
        with patch.object(settings, 'code_runner_enabled', False), self.assertRaises(ValueError):
            asyncio.run(execute_code_node({'code':'print(1)'},{}))
        from app.core import run_limits
        from fastapi import HTTPException
        run_limits.active.clear();run_limits.recent.clear()
        run_limits.acquire('owner');run_limits.acquire('owner')
        with self.assertRaises(HTTPException):run_limits.acquire('owner')
        run_limits.release('owner');run_limits.release('owner')
        for _ in range(8):run_limits.acquire('owner');run_limits.release('owner')
        with self.assertRaises(HTTPException):run_limits.acquire('owner')
        run_limits.active.clear();run_limits.recent.clear()

    def test_code_workflow_runs_only_via_ready_runner(self):
        _, headers = self.account()
        self.assertEqual(self.client.get('/api/workflows/runtime/code').status_code, 401)
        with patch('app.core.code_runner.runtime_ready', new=AsyncMock(return_value=True)):
            status = self.client.get('/api/workflows/runtime/code', headers=headers)
            self.assertEqual(status.status_code, 200, status.text)
            self.assertEqual(status.json(), {'enabled': True, 'language': 'python'})
        workflow = self.client.post('/api/workflows', headers=headers, json={
            'name': 'isolated-code',
            'nodes': [
                {'id': 'in', 'type': 'input', 'label': 'Input', 'position': {'x': 0, 'y': 0}},
                {'id': 'code', 'type': 'code', 'label': 'Code', 'position': {'x': 0, 'y': 0},
                 'config': {'language': 'python', 'code': "result = input['value'] * 2"}},
                {'id': 'out', 'type': 'output', 'label': 'Output', 'position': {'x': 0, 'y': 0}},
            ],
            'edges': [
                {'source_node_id': 'in', 'target_node_id': 'code'},
                {'source_node_id': 'code', 'target_node_id': 'out'},
            ],
        }).json()['id']
        path = f'/api/workflows/{workflow}'
        invalid_language = self.client.put(path, headers=headers, json={'nodes': [
            {'id': 'code', 'type': 'code', 'label': 'Code', 'position': {'x': 0, 'y': 0},
             'config': {'language': 'javascript', 'code': 'result = 1'}},
        ], 'edges': []})
        self.assertEqual(invalid_language.status_code, 200, invalid_language.text)
        self.assertEqual(self.client.post(path + '/execute', headers=headers, json={}).status_code, 400)
        self.client.put(path, headers=headers, json={'nodes': [
            {'id': 'in', 'type': 'input', 'label': 'Input', 'position': {'x': 0, 'y': 0}},
            {'id': 'code', 'type': 'code', 'label': 'Code', 'position': {'x': 0, 'y': 0},
             'config': {'language': 'python', 'code': "result = input['value'] * 2"}},
            {'id': 'out', 'type': 'output', 'label': 'Output', 'position': {'x': 0, 'y': 0}},
        ], 'edges': [
            {'source_node_id': 'in', 'target_node_id': 'code'},
            {'source_node_id': 'code', 'target_node_id': 'out'},
        ]})
        with patch('app.core.code_runner.runtime_ready', new=AsyncMock(return_value=True)), \
             patch('app.core.code_runner.run_python', new=AsyncMock(return_value='4')) as runner:
            launched = self.client.post(path + '/execute', headers=headers, json={'input_data': {'value': 2}})
            self.assertEqual(launched.status_code, 200, launched.text)
            result = self.client.get(path + '/runs/' + launched.json()['id'], headers=headers).json()
            self.assertEqual(result['status'], 'completed', result)
            runner.assert_awaited_once_with("result = input['value'] * 2", {'value': 2})
    def test_http_node_uses_guarded_transport_and_keeps_body_templates(self):
        from app.services.workflow_engine import execute_http_node
        with patch('app.core.safe_http.request_public', new_callable=AsyncMock, return_value=(200,'ok')) as request:
            result=asyncio.run(execute_http_node({'url':'https://example.com/search?mode=full','method':'POST','query':'{"q":"$name"}','headers':'{"X-Test":"yes"}','body':'{{"message":"{name}"}}'},{'name':'hello world'}))
            self.assertEqual(result,'ok')
            self.assertEqual(request.call_args.args[0],'https://example.com/search?mode=full&q=hello+world')
            self.assertEqual(request.call_args.kwargs['json'],{'message':'hello world'})
            self.assertEqual(request.call_args.args[2],{'X-Test':'yes'})
        with patch('app.core.safe_http.request_public', new_callable=AsyncMock) as request:
            with self.assertRaisesRegex(ValueError, 'Missing template field'):
                asyncio.run(execute_http_node({'url': 'https://example.com', 'method': 'POST',
                    'body': '{"message":"{missing}"}'}, {}))
            request.assert_not_awaited()

    def test_workflow_templates_only_resolve_simple_fields(self):
        from app.services.workflow_engine import render_simple_template, execute_output_node
        self.assertEqual(render_simple_template('{"name":"{name}"}', {'name': 'Alice'}), '{"name":"Alice"}')
        self.assertEqual(render_simple_template('{{"name":"{name}"}}', {'name': 'Alice'}), '{"name":"Alice"}')
        self.assertEqual(asyncio.run(execute_output_node({'format': '结果：{value}'}, {'value': 3})), '结果：3')
        with self.assertRaisesRegex(ValueError, 'simple'):
            asyncio.run(execute_output_node({'format': '{value.__class__}'}, {'value': 3}))
        with self.assertRaisesRegex(ValueError, 'Missing template field'):
            asyncio.run(execute_output_node({'format': '{missing}'}, {'value': 3}))

    def test_http_get_retries_transient_responses_but_not_post(self):
        import httpx
        from app.core import safe_http
        from app.services.workflow_engine import execute_http_node
        real_client = httpx.AsyncClient
        statuses = [503, 200]
        def handler(request):
            return httpx.Response(statuses.pop(0), text="busy" if statuses else "ready")
        def client(**kwargs):
            return real_client(transport=httpx.MockTransport(handler), **kwargs)
        with patch.object(safe_http, "public_target", AsyncMock(return_value=(httpx.URL("https://8.8.8.8/data"), "example.com"))), patch.object(safe_http.httpx, "AsyncClient", client):
            self.assertEqual(asyncio.run(execute_http_node({'url': 'https://example.com/data', 'method': 'GET', 'retries': 1, 'backoff_ms': 0}, {})), 'ready')
        self.assertEqual(statuses, [])
        statuses = [503, 503]
        with patch.object(safe_http, "public_target", AsyncMock(return_value=(httpx.URL("https://8.8.8.8/data"), "example.com"))), patch.object(safe_http.httpx, "AsyncClient", client):
            with self.assertRaisesRegex(RuntimeError, "HTTP request failed \\(503\\)"):
                asyncio.run(execute_http_node({'url': 'https://example.com/data', 'method': 'GET', 'retries': 1, 'backoff_ms': 0}, {}))
        self.assertEqual(statuses, [])
        with patch('app.core.safe_http.request_public', new_callable=AsyncMock, side_effect=[(503, 'busy'), (200, 'ready')]) as request:
            result = asyncio.run(execute_http_node({'url': 'https://example.com/data', 'method': 'GET', 'retries': 1, 'backoff_ms': 0}, {}))
            self.assertEqual(result, 'ready')
            self.assertEqual(request.await_count, 2)
        with patch('app.core.safe_http.request_public', new_callable=AsyncMock) as request:
            with self.assertRaisesRegex(ValueError, 'GET only'):
                asyncio.run(execute_http_node({'url': 'https://example.com/write', 'method': 'POST', 'retries': 1}, {}))
            request.assert_not_awaited()

    def test_dag_execution_inputs_branch_merge_and_failure(self):
        import json
        _, headers = self.account()
        def node(id, type, **extra):
            return {"id": id, "type": type, "label": id, "position": {"x": 0, "y": 0}, **extra}
        def edge(source, target, **extra):
            return {"source_node_id": source, "target_node_id": target, **extra}
        graph = {"name": "Execution", "nodes": [node('in','input'), node('branch','branch',config={'condition': "input['score'] > 1"}), node('yes','output'), node('no','output'), node('end','merge')],
                 "edges": [edge('in','branch'), edge('branch','yes',source_handle='true'), edge('branch','no',source_handle='false'), edge('yes','end'), edge('no','end')]}
        workflow = self.client.post('/api/workflows', headers=headers, json=graph).json()['id']
        path = f'/api/workflows/{workflow}'
        run = self.client.post(path + '/execute', headers=headers, json={'input_data': {'score': 2}})
        self.assertEqual(run.status_code, 200, run.text)
        result = self.client.get(path + '/runs/' + run.json()['id'], headers=headers).json()
        self.assertEqual(result['status'], 'completed', result)
        snapshots = {s['node_id']: s for s in result['snapshots']}
        self.assertEqual(json.loads(snapshots['in']['input_data']), {'score': 2})
        self.assertEqual(snapshots['no']['status'], 'skipped')
        self.assertEqual(snapshots['end']['status'], 'completed')
        self.assertEqual(result['completed_nodes'], 5)
        self.client.put(path, headers=headers, json={'nodes': [node('bad','tool',config={'tool':'calculator','tool_config':{'expression':'1/0'}}),node('end','output')], 'edges':[edge('bad','end')]})
        run = self.client.post(path + '/execute', headers=headers, json={}).json()
        result = self.client.get(path + '/runs/' + run['id'], headers=headers).json()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['snapshots'][1]['status'], 'skipped')
        self.client.put(path, headers=headers, json={'nodes': [node('a','input'),node('b','output')], 'edges':[edge('a','b'),edge('b','a')]})
        self.assertEqual(self.client.post(path + '/execute', headers=headers, json={}).status_code, 400)
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 204)
        self.assertEqual(self.client.get(path + '/runs/' + run['id'], headers=headers).status_code, 404)

    def test_independent_llm_nodes_run_concurrently_and_keep_snapshots(self):
        _, headers = self.account()
        workflow = self.client.post('/api/workflows', headers=headers, json={
            'name': 'Parallel model branches',
            'nodes': [
                {'id': key, 'type': 'llm', 'label': key, 'config': {'model': key},
                 'position': {'x': index * 100, 'y': 0}} for index, key in enumerate(('a', 'b'))
            ] + [{'id': 'out', 'type': 'output', 'label': 'out', 'position': {'x': 200, 'y': 100}}],
            'edges': [{'source_node_id': key, 'target_node_id': 'out'} for key in ('a', 'b')],
        }).json()['id']
        active = 0
        peak = 0

        async def model(config, inputs, connection=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return config['model']

        with patch('app.services.workflow_engine.resolve_connection', new=AsyncMock(return_value=None)), \
             patch('app.services.workflow_engine.execute_llm_node', model):
            started = self.client.post(f'/api/workflows/{workflow}/execute', headers=headers, json={})
        self.assertEqual(started.status_code, 200, started.text)
        result = self.client.get(f'/api/workflows/{workflow}/runs/{started.json()["id"]}', headers=headers).json()
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(peak, 2)
        self.assertEqual(result['completed_nodes'], 3)
        self.assertTrue(all(item['status'] == 'completed' for item in result['snapshots']))

        async def partly_failed(config, inputs, connection=None):
            if config['model'] == 'b':
                raise RuntimeError('model unavailable')
            return 'first result'

        with patch('app.services.workflow_engine.resolve_connection', new=AsyncMock(return_value=None)), \
             patch('app.services.workflow_engine.execute_llm_node', partly_failed):
            failed_run = self.client.post(f'/api/workflows/{workflow}/execute', headers=headers, json={})
        failed_result = self.client.get(
            f'/api/workflows/{workflow}/runs/{failed_run.json()["id"]}', headers=headers).json()
        self.assertEqual(failed_result['status'], 'failed', failed_result)
        self.assertEqual({item['node_id']: item['status'] for item in failed_result['snapshots']},
                         {'a': 'completed', 'b': 'failed', 'out': 'skipped'})

        with patch('app.services.workflow_engine.resolve_connection',
                   new=AsyncMock(side_effect=[None, RuntimeError('connection missing')])), \
             patch('app.services.workflow_engine.execute_llm_node', new=AsyncMock(return_value='unused')) as model_call:
            invalid = self.client.post(f'/api/workflows/{workflow}/execute', headers=headers, json={})
        invalid_result = self.client.get(
            f'/api/workflows/{workflow}/runs/{invalid.json()["id"]}', headers=headers).json()
        self.assertEqual(invalid_result['status'], 'failed', invalid_result)
        self.assertEqual({item['node_id']: item['status'] for item in invalid_result['snapshots']},
                         {'a': 'skipped', 'b': 'failed', 'out': 'skipped'})
        model_call.assert_not_awaited()

    def test_oversized_node_result_fails_without_storing_payload(self):
        _, headers = self.account()
        workflow = self.client.post('/api/workflows', headers=headers, json={
            'name': 'Bounded output', 'nodes': [
                {'id': 'tool', 'type': 'tool', 'label': 'tool', 'position': {'x': 0, 'y': 0}, 'config': {'tool': 'text_stats'}},
                {'id': 'end', 'type': 'output', 'label': 'end', 'position': {'x': 100, 'y': 0}}],
            'edges': [{'source_node_id': 'tool', 'target_node_id': 'end'}]}).json()['id']
        with patch('app.services.workflow_engine.execute_node', new=AsyncMock(return_value='x' * 100_001)):
            started = self.client.post(f'/api/workflows/{workflow}/execute', headers=headers,
                                       json={'input_data': {'text': 'small'}})
        self.assertEqual(started.status_code, 200, started.text)
        run = self.client.get(f'/api/workflows/{workflow}/runs/{started.json()["id"]}', headers=headers).json()
        self.assertEqual(run['status'], 'failed')
        self.assertEqual(run['snapshots'][0]['status'], 'failed')
        self.assertEqual(run['snapshots'][0]['output_data'], '')
        self.assertIn('100 KB', run['snapshots'][0]['error_message'])

    def test_independent_local_failure_prevents_paid_model_call(self):
        _, headers = self.account()
        workflow = self.client.post('/api/workflows', headers=headers, json={
            'name': 'Local validation before model',
            'nodes': [
                {'id': 'model', 'type': 'llm', 'label': 'model', 'position': {'x': 0, 'y': 0}},
                {'id': 'local', 'type': 'tool', 'label': 'local', 'position': {'x': 0, 'y': 100},
                 'config': {'tool': 'calculator', 'tool_config': {'expression': '1/0'}}},
                {'id': 'out', 'type': 'output', 'label': 'out', 'position': {'x': 200, 'y': 0}},
            ],
            'edges': [{'source_node_id': key, 'target_node_id': 'out'} for key in ('model', 'local')],
        }).json()['id']
        with patch('app.services.workflow_engine.execute_llm_node', new=AsyncMock(return_value='unused')) as model_call:
            started = self.client.post(f'/api/workflows/{workflow}/execute', headers=headers, json={})
        self.assertEqual(started.status_code, 200, started.text)
        result = self.client.get(f'/api/workflows/{workflow}/runs/{started.json()["id"]}', headers=headers).json()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual({item['node_id']: item['status'] for item in result['snapshots']},
                         {'local': 'failed', 'model': 'skipped', 'out': 'skipped'})
        model_call.assert_not_awaited()

    def test_mixed_layer_runs_model_siblings_concurrently_after_tool(self):
        _, headers = self.account()
        workflow = self.client.post('/api/workflows', headers=headers, json={
            'name': 'Mixed parallel model branches',
            'nodes': [
                {'id': 'a', 'type': 'llm', 'label': 'a', 'position': {'x': 0, 'y': 0}},
                {'id': 'tool', 'type': 'tool', 'label': 'tool', 'position': {'x': 0, 'y': 100},
                 'config': {'tool': 'text_stats'}},
                {'id': 'b', 'type': 'llm', 'label': 'b', 'position': {'x': 0, 'y': 200}},
                {'id': 'out', 'type': 'output', 'label': 'out', 'position': {'x': 200, 'y': 0}},
            ],
            'edges': [{'source_node_id': key, 'target_node_id': 'out'} for key in ('a', 'tool', 'b')],
        }).json()['id']
        active = 0
        peak = 0

        async def model(config, inputs, connection=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return 'model result'

        with patch('app.services.workflow_engine.resolve_connection', new=AsyncMock(return_value=None)), \
             patch('app.services.workflow_engine.execute_llm_node', model):
            started = self.client.post(f'/api/workflows/{workflow}/execute', headers=headers, json={})
        self.assertEqual(started.status_code, 200, started.text)
        result = self.client.get(f'/api/workflows/{workflow}/runs/{started.json()["id"]}', headers=headers).json()
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(peak, 2)
        self.assertEqual([item['status'] for item in result['snapshots']], ['completed'] * 4)

    def test_parallel_model_results_are_committed_before_slow_sibling_finishes(self):
        from app.models.workflow_run import NodeRunSnapshot
        _, headers = self.account()
        workflow = self.client.post('/api/workflows', headers=headers, json={
            'name': '立即保存并行结果', 'nodes': [
                {'id': 'slow', 'type': 'llm', 'label': 'slow', 'position': {'x': 0, 'y': 0}, 'config': {'model': 'slow'}},
                {'id': 'fast', 'type': 'llm', 'label': 'fast', 'position': {'x': 0, 'y': 100}, 'config': {'model': 'fast'}},
                {'id': 'end', 'type': 'merge', 'label': 'end', 'position': {'x': 300, 'y': 0}}],
            'edges': [{'source_node_id': key, 'target_node_id': 'end'} for key in ('slow', 'fast')]
        }).json()['id']
        saved_fast = asyncio.Event()
        async def model(config, inputs, **kwargs):
            if config['model'] == 'slow':
                await asyncio.wait_for(saved_fast.wait(), timeout=2)
            return config['model'] + ' result'
        async def observe(run_id, event):
            snapshot = event.get('snapshot', {})
            if snapshot.get('node_id') == 'fast' and snapshot.get('status') == 'completed':
                async with async_session() as db:
                    saved = await db.scalar(select(NodeRunSnapshot).where(
                        NodeRunSnapshot.run_id == run_id, NodeRunSnapshot.node_id == 'fast'))
                    self.assertEqual(saved.status, 'completed')
                    self.assertEqual(saved.output_data, 'fast result')
                saved_fast.set()
        with patch('app.services.workflow_engine.resolve_connection', new=AsyncMock(return_value=None)), \
             patch('app.services.workflow_engine.execute_llm_node', model), \
             patch('app.services.workflow_engine.connection_manager.broadcast_to_run', observe):
            started = self.client.post(f'/api/workflows/{workflow}/execute', headers=headers, json={})
        self.assertEqual(started.status_code, 200, started.text)
        result = self.client.get(f'/api/workflows/{workflow}/runs/{started.json()["id"]}', headers=headers).json()
        self.assertEqual(result['status'], 'completed', result)
        self.assertTrue(saved_fast.is_set())
        outputs = {item['node_id']: item['output_data'] for item in result['snapshots']}
        self.assertEqual(outputs['slow'], 'slow result')
        self.assertEqual(outputs['fast'], 'fast result')

    def test_parallel_roots_keep_both_outputs_and_mapping(self):
        from app.services.workflow_engine import WorkflowNode, NodeEdge, node_inputs, validate_graph
        from types import SimpleNamespace
        snapshots = {'a': SimpleNamespace(status='completed',node_type='input',output_data='{"x":1}'), 'b': SimpleNamespace(status='completed',node_type='input',output_data='{"x":2}')}
        value = node_inputs(WorkflowNode('end','merge',input_mapping={'chosen':'b.x'}), [NodeEdge('a','end'),NodeEdge('b','end')], snapshots, {})
        self.assertEqual(value, {'a': {'x': 1}, 'b': {'x': 2}, 'chosen': 2})
        with self.assertRaisesRegex(ValueError, 'same input'):
            node_inputs(WorkflowNode('end', 'merge'), [NodeEdge('a', 'end', target_handle='shared'),
                NodeEdge('b', 'end', target_handle='shared')], snapshots, {})
        branch_snapshots = {'branch': SimpleNamespace(status='completed', node_type='branch', output_data='true'),
                            'other': SimpleNamespace(status='completed', node_type='input', output_data='{"x":2}')}
        branch_value = node_inputs(WorkflowNode('end', 'merge'), [
            NodeEdge('branch', 'end', source_handle='true', target_handle='shared'),
            NodeEdge('branch', 'end', source_handle='false', target_handle='shared'),
            NodeEdge('other', 'end', target_handle='other')], branch_snapshots, {})
        self.assertEqual(branch_value, {'shared': True, 'other': {'x': 2}})
        with self.assertRaises(ValueError):
            validate_graph([{'id':'a','type':'input'}], [{'source_node_id':'a','target_node_id':'missing'}])
        with self.assertRaisesRegex(ValueError, 'upstream'):
            validate_graph([{'id':'a','type':'input'}, {'id':'b','type':'output','input_mapping':{'value':'a.x'}}], [])
        validated, _ = validate_graph([{'id':'a','type':'input'}, {'id':'b','type':'output','input_mapping':{'value':'a.x'}}], [{'source_node_id':'a','target_node_id':'b'}])
        self.assertEqual(validated[1].input_mapping, {'value': 'a.x'})

    def test_default_editor_input_handle_passes_fields_to_code(self):
        from app.services.workflow_engine import WorkflowNode, NodeEdge, node_inputs
        from types import SimpleNamespace
        snapshots = {'start': SimpleNamespace(status='completed', node_type='input', output_data='{"a":2,"b":3}')}
        value = node_inputs(WorkflowNode('code', 'code'), [NodeEdge('start', 'code', target_handle='input')], snapshots, {})
        self.assertEqual(value, {'a': 2, 'b': 3})
        named = node_inputs(WorkflowNode('code', 'code'), [NodeEdge('start', 'code', target_handle='payload')], snapshots, {})
        self.assertEqual(named, {'payload': {'a': 2, 'b': 3}})

    def test_stalled_websocket_does_not_hold_up_other_viewers(self):
        from types import SimpleNamespace
        from app.core.websocket import ConnectionManager
        async def check():
            messages = []
            fast_sent = asyncio.Event()
            async def stalled(message):
                await fast_sent.wait()
                await asyncio.Event().wait()
            async def healthy(message):
                messages.append(json.loads(message))
                fast_sent.set()
            slow = SimpleNamespace(send_text=stalled, close=AsyncMock())
            fast = SimpleNamespace(send_text=healthy)
            manager = ConnectionManager()
            await manager.connect(slow, 'run', accepted=True)
            await manager.connect(fast, 'run', accepted=True)
            with patch('app.core.websocket.SEND_TIMEOUT_SECONDS', 0.02):
                await asyncio.wait_for(manager.broadcast_to_run('run', {'type': 'status', 'status': 'running'}), 0.5)
            self.assertEqual(messages, [{'type': 'status', 'status': 'running'}])
            self.assertEqual(manager._connections['run'], [fast])
            slow.close.assert_awaited_once_with(code=1013)
            await manager.broadcast_to_run('run', {'type': 'status', 'status': 'completed'})
            self.assertEqual(messages[-1]['status'], 'completed')
        asyncio.run(check())

    def test_live_events_match_editor_and_http_failure_is_not_success(self):
        from app.core.websocket import ConnectionManager
        from app.services.workflow_engine import execute_http_node
        manager = ConnectionManager()
        async def check():
            with patch.object(manager, 'broadcast_to_run', new=AsyncMock()) as broadcast:
                await manager.send_progress('run', {'status':'completed','total_nodes':2,'completed_nodes':2})
                await manager.send_log('run','node','saved')
                await manager.send_error('run','failed')
                events = [call.args[1] for call in broadcast.call_args_list]
                self.assertEqual([e['type'] for e in events], ['metrics','status','log','error'])
                self.assertIn('timestamp', events[2])
                self.assertEqual(events[3]['error'], 'failed')
            with patch('app.core.safe_http.request_public', new=AsyncMock(return_value=(503,'unavailable'))):
                with self.assertRaises(RuntimeError):
                    await execute_http_node({'url':'https://example.com'}, {})
        asyncio.run(check())

    def test_version_snapshots_restore_graph_and_publication(self):
        _, headers = self.account()
        _, other = self.account()
        graph = {'name':'Original','description':'original description','nodes':[
            {'id':'a','type':'input','label':'A','position':{'x':1,'y':2},'config':{'default_value':'original'},'input_mapping':{}}, {'id':'b','type':'output','label':'B','position':{'x':10,'y':20},'config':{'format':'{data}'},'input_mapping':{'data':'a'}}], 'edges':[{'source_node_id':'a','target_node_id':'b'}]}
        created = self.client.post('/api/workflows',headers=headers,json=graph).json()
        path = '/api/workflows/' + created['id']
        saved_nodes = created['nodes']
        saved_edges = created['edges']
        self.assertEqual(self.client.get(path+'/versions',headers=other).status_code,404)
        self.assertEqual(self.client.post(path+'/rollback/1',headers=other).status_code,404)
        published = self.client.post(path+'/publish',headers=headers,json={'api_path':'restore-'+created['id']})
        self.assertEqual(published.status_code,200,published.text)
        same = self.client.put(path,headers=headers,json=graph).json()
        self.assertEqual(same['version'],1)
        self.assertTrue(same['is_published'])
        changed = self.client.put(path,headers=headers,json={'name':'Changed','nodes':[],'edges':[]}).json()
        self.assertEqual(changed['version'],2)
        self.assertFalse(changed['is_published'])
        self.assertEqual(self.client.post('/api/published/restore-'+created['id'],headers=headers,json={}).status_code,404)
        versions = self.client.get(path+'/versions',headers=headers).json()['versions']
        self.assertEqual([v['version'] for v in versions],[2,1])
        restored = self.client.post(path+'/rollback/1',headers=headers)
        self.assertEqual(restored.status_code,200,restored.text)
        restored = restored.json()
        self.assertEqual(restored['version'],3)
        self.assertEqual(restored['name'],'Original')
        self.assertEqual(restored['nodes'],saved_nodes)
        self.assertEqual(restored['edges'],saved_edges)
        self.assertFalse(restored['is_published'])
        self.assertEqual(len(self.client.get(path+'/versions',headers=headers).json()['versions']),3)
        self.assertEqual(self.client.post(path+'/rollback/999',headers=headers).status_code,404)
        second = self.client.post('/api/workflows',headers=headers,json={'name':'Other'}).json()['id']
        self.assertEqual(self.client.post(path+'/publish',headers=headers,json={'api_path':'restore-'+created['id']}).status_code,200)
        self.assertEqual(self.client.post('/api/workflows/'+second+'/publish',headers=headers,json={'api_path':'restore-'+created['id']}).status_code,400)
        for invalid in ('/leading','trailing/','double//slash','../escape',''):
            self.assertEqual(self.client.post(path+'/publish',headers=headers,json={'api_path':invalid}).status_code,422)
        self.assertEqual(self.client.delete(path,headers=headers).status_code,204)
        self.assertEqual(self.client.post('/api/workflows/'+second+'/publish',headers=headers,json={'api_path':'restore-'+created['id']}).status_code,200)

    def test_legacy_versions_are_not_fabricated(self):
        from app.models.workflow import Workflow
        user, headers = self.account()
        async def legacy():
            async with async_session() as db:
                workflow = Workflow(user_id=user['id'],name='Legacy',version=7,nodes='[]',edges='[]')
                db.add(workflow)
                await db.commit()
                return workflow.id
        workflow_id = asyncio.run(legacy())
        path = '/api/workflows/' + workflow_id
        versions = self.client.get(path+'/versions',headers=headers).json()['versions']
        self.assertEqual([v['version'] for v in versions],[7])
        self.assertEqual(self.client.post(path+'/rollback/1',headers=headers).status_code,404)
        result = self.client.put(path,headers=headers,json={'description':'new description'}).json()
        self.assertEqual(result['version'],8)
        restored = self.client.post(path+'/rollback/7',headers=headers).json()
        self.assertEqual(restored['version'],9)
        self.assertEqual(restored['description'],'')

    def test_version_schema_upgrade_backs_up_existing_sqlite(self):
        import sqlite3
        from contextlib import closing
        from sqlalchemy.ext.asyncio import create_async_engine
        from app.core.database import init_db
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.db'
            with closing(sqlite3.connect(path)) as connection:
                connection.execute('CREATE TABLE preserved (value TEXT)')
                connection.execute("INSERT INTO preserved VALUES ('keep')")
                connection.commit()
            async def upgrade():
                alternate = create_async_engine('sqlite+aiosqlite:///' + path.as_posix())
                try:
                    with patch('app.core.database.engine', alternate):
                        await init_db()
                        await init_db()
                finally:
                    await alternate.dispose()
            asyncio.run(upgrade())
            backups = list(Path(directory).glob('*.bak'))
            self.assertEqual(len(backups), 1)
            for database in (path, backups[0]):
                with closing(sqlite3.connect(database)) as connection:
                    self.assertEqual(connection.execute('SELECT value FROM preserved').fetchone()[0], 'keep')
            with closing(sqlite3.connect(path)) as connection:
                self.assertIsNotNone(connection.execute("SELECT name FROM sqlite_master WHERE name='workflow_versions'").fetchone())
