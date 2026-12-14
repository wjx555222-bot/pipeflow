import asyncio
import json
from unittest.mock import patch


def node(key, kind, config=None):
    return {'id': key, 'type': kind, 'label': key, 'position': {'x': 0, 'y': 0}, 'config': config or {}}


class NestedCheckpointCases:
    def test_loop_freezes_child_definition_until_next_root_run(self):
        from app.core.database import async_session
        from app.models.workflow import Workflow
        from app.services import workflow_engine
        from sqlalchemy import update
        _, headers = self.account()
        child = self._nested_workflow(headers, '固定版本')
        old_nodes = [node('input', 'input'), node('output', 'output', {'format': 'v1-{index}'})]
        self.assertEqual(self.client.put('/api/workflows/' + child, headers=headers, json={'nodes': old_nodes}).status_code, 200)
        # A normal edit increments version; remember the actual version used.
        version = self.client.get('/api/workflows/' + child, headers=headers).json()['version']
        parent = self._nested_workflow(headers, '批次版本一致', child, loop=True)
        original = workflow_engine.execute_node
        changed = []
        async def edit_after_first_output(kind, config, inputs):
            result = await original(kind, config, inputs)
            if kind == 'output' and not changed:
                async with async_session() as writer:
                    new_nodes = [node('input', 'input'), node('output', 'output', {'format': 'v2-{index}'})]
                    await writer.execute(update(Workflow).where(Workflow.id == child).values(
                        nodes=json.dumps(new_nodes), version=version + 1))
                    await writer.commit()
                changed.append(True)
            return result
        with patch.object(workflow_engine, 'execute_node', side_effect=edit_after_first_output):
            path, detail = self._nested_execute(headers, parent, {'items': [1, 2]})
        self.assertEqual(detail['status'], 'completed', detail)
        loop = next(row for row in detail['snapshots'] if row['node_id'] == 'child')
        self.assertEqual(json.loads(loop['output_data'])['results'], ['v1-0', 'v1-1'])
        rows = self.client.get(path + '/children', headers=headers).json()['snapshots']
        self.assertEqual({row['workflow_version'] for row in rows}, {version})
        fresh_path, fresh = self._nested_execute(headers, parent, {'items': [1, 2]})
        fresh_loop = next(row for row in fresh['snapshots'] if row['node_id'] == 'child')
        self.assertEqual(json.loads(fresh_loop['output_data'])['results'], ['v2-0', 'v2-1'])
        self.assertEqual({row['workflow_version'] for row in self.client.get(fresh_path + '/children', headers=headers).json()['snapshots']}, {version + 1})

    def _nested_workflow(self, headers, name, child_id=None, loop=False):
        middle = [] if child_id is None else [node('child', 'loop' if loop else 'sub_workflow',
            {'workflow_id': child_id, **({'operation': 'sub_workflow', 'items_field': 'items'} if loop else {})})]
        nodes = [node('input', 'input'), *middle, node('output', 'output')]
        response = self.client.post('/api/workflows', headers=headers, json={'name': name, 'nodes': nodes,
            'edges': [{'source_node_id': a['id'], 'target_node_id': b['id']} for a, b in zip(nodes, nodes[1:])]})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['id']

    def _nested_execute(self, headers, workflow_id, data):
        path = '/api/workflows/' + workflow_id
        response = self.client.post(path + '/execute', headers=headers, json={'input_data': data})
        self.assertEqual(response.status_code, 200, response.text)
        run_path = path + '/runs/' + response.json()['id']
        return run_path, self.client.get(run_path, headers=headers).json()

    def test_nested_loop_preserves_completed_items_after_later_failure(self):
        from app.services import workflow_engine
        _, headers = self.account()
        child = self._nested_workflow(headers, '逐项处理')
        parent = self._nested_workflow(headers, '批次', child, loop=True)
        original = workflow_engine.execute_node
        outputs = []
        async def fail_second(kind, config, inputs):
            if kind == 'output':
                outputs.append(inputs)
                if len(outputs) == 2:
                    raise ValueError('second item rejected')
            return await original(kind, config, inputs)
        with patch.object(workflow_engine, 'execute_node', side_effect=fail_second):
            path, detail = self._nested_execute(headers, parent, {'items': [{'amount': 10}, {'amount': 20}, {'amount': 30}]})
        self.assertEqual(detail['status'], 'failed', detail)
        records = self.client.get(path + '/children?page_size=2', headers=headers)
        self.assertEqual(records.status_code, 200, records.text)
        first = records.json()
        self.assertEqual(first['total'], 4)
        self.assertTrue(all(row['status'] == 'completed' and row['loop_index'] == 0 for row in first['snapshots']))
        self.assertEqual(json.loads(first['snapshots'][1]['output_data'])['amount'], 10)
        second = self.client.get(path + '/children?page=2&page_size=2', headers=headers).json()['snapshots']
        self.assertEqual([row['status'] for row in second], ['completed', 'failed'])
        self.assertTrue(all(row['loop_index'] == 1 for row in second))
        self.assertIn('second item', second[-1]['error_message'])
        self.assertEqual(len(detail['snapshots']), 3)
        self.assertEqual(detail['total_nodes'], 3)
        self.assertEqual(len(outputs), 2)
        self.assertEqual(detail['request_budget']['used'], 0)

    def test_nested_history_is_scoped_paginated_and_full_records_remain_available(self):
        _, headers = self.account()
        _, other = self.account()
        child = self._nested_workflow(headers, '长资料')
        parent = self._nested_workflow(headers, '父流程', child)
        path, detail = self._nested_execute(headers, parent, {'text': 'z' * 7000})
        self.assertEqual(detail['status'], 'completed')
        preview = self.client.get(path + '/children?page_size=1', headers=headers).json()
        row = preview['snapshots'][0]
        self.assertEqual(preview['total'], 2)
        self.assertEqual(len(row['output_data']), 6000)
        self.assertTrue(row['input_truncated'])
        self.assertTrue(row['output_truncated'])
        full = self.client.get(path + '/children/' + row['id'], headers=headers).json()
        self.assertFalse(full['output_truncated'])
        self.assertEqual(json.loads(full['output_data'])['text'], 'z' * 7000)
        self.assertEqual(self.client.get(path + '/children', headers=other).status_code, 404)
        self.assertEqual(self.client.get(path + '/children/' + row['id'], headers=other).status_code, 404)
        self.assertEqual(self.client.get(path + '/children/foreign', headers=headers).status_code, 404)
        self.assertEqual(self.client.get(path + '/children?page_size=51', headers=headers).status_code, 422)
        self.assertEqual(self.client.get(path + '/children?page=0', headers=headers).status_code, 422)

    def test_nested_history_tracks_parent_identity_and_survives_child_workflow_deletion(self):
        from app.core.database import async_session
        from app.models.workflow_run import NestedNodeSnapshot
        from sqlalchemy import select, func
        _, headers = self.account()
        leaf = self._nested_workflow(headers, '末级')
        child = self._nested_workflow(headers, '中级', leaf)
        parent = self._nested_workflow(headers, '根流程', child)
        path, detail = self._nested_execute(headers, parent, {'value': 42})
        rows = self.client.get(path + '/children', headers=headers).json()['snapshots']
        self.assertEqual(len(rows), 5)
        middle = next(row for row in rows if row['node_type'] == 'sub_workflow')
        leaves = [row for row in rows if row['workflow_id'] == leaf]
        self.assertEqual(len(leaves), 2)
        self.assertTrue(all(row['depth'] == 2 and row['parent_snapshot_id'] == middle['id'] for row in leaves))
        root_snapshot = next(row for row in detail['snapshots'] if row['node_id'] == 'child')
        self.assertTrue(all(row['root_snapshot_id'] == root_snapshot['id'] for row in rows))
        self.assertEqual(self.client.delete('/api/workflows/' + leaf, headers=headers).status_code, 204)
        saved = self.client.get(path + '/children/' + leaves[0]['id'], headers=headers).json()
        self.assertEqual(saved['workflow_name'], '末级')
        self.assertEqual(saved['workflow_version'], 1)
        self.assertEqual(self.client.delete('/api/workflows/' + parent, headers=headers).status_code, 204)
        async def count():
            async with async_session() as db:
                return await db.scalar(select(func.count()).select_from(NestedNodeSnapshot).where(NestedNodeSnapshot.run_id == detail['id']))
        self.assertEqual(asyncio.run(count()), 0)

    def test_restart_closes_only_unfinished_nested_records_without_reexecuting(self):
        from app.core.database import async_session
        from app.models.workflow_run import WorkflowRun, NestedNodeSnapshot
        from app.routers.workflows import recover_interrupted_runs
        from sqlalchemy import update
        _, headers = self.account()
        child = self._nested_workflow(headers, '子流程')
        parent = self._nested_workflow(headers, '根流程', child)
        path, detail = self._nested_execute(headers, parent, {'value': 42})
        original = self.client.get(path + '/children', headers=headers).json()['snapshots']
        async def interrupt():
            async with async_session() as db:
                await db.execute(update(WorkflowRun).where(WorkflowRun.id == detail['id']).values(status='running'))
                await db.execute(update(NestedNodeSnapshot).where(NestedNodeSnapshot.id == original[1]['id']).values(status='running', completed_at=None, output_data=''))
                await db.commit()
            await recover_interrupted_runs()
        asyncio.run(interrupt())
        rows = self.client.get(path + '/children', headers=headers).json()['snapshots']
        self.assertEqual(rows[0], original[0])
        self.assertEqual(rows[1]['status'], 'failed')
        self.assertIsNotNone(rows[1]['completed_at'])
        self.assertIn('重启', rows[1]['error_message'])
