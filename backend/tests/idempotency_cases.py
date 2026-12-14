import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch


class IdempotencyCases:
    def _idempotent_fixture(self):
        user, headers = self.account()
        created = self.client.post('/api/workflows', headers=headers, json={'name': '请求去重',
            'nodes': [{'id': 'in', 'type': 'input', 'label': '输入', 'position': {'x': 0, 'y': 0}},
                      {'id': 'out', 'type': 'output', 'label': '输出', 'position': {'x': 200, 'y': 0}}],
            'edges': [{'source_node_id': 'in', 'target_node_id': 'out'}]})
        self.assertEqual(created.status_code, 201, created.text)
        return user, headers, '/api/workflows/' + created.json()['id']

    def test_idempotency_retries_reuse_run_and_key_order_does_not_create_new_execution(self):
        from app.services import workflow_engine
        _, headers, path = self._idempotent_fixture()
        headers = {**headers, 'Idempotency-Key': 'batch-001'}
        original, calls = workflow_engine.execute_node, []
        async def count(*args):
            calls.append(args[0])
            return await original(*args)
        with patch.object(workflow_engine, 'execute_node', side_effect=count):
            first = self.client.post(path + '/execute', headers=headers, json={'input_data': {'a': 1, 'b': 2}})
            second = self.client.post(path + '/execute', headers=headers, json={'input_data': {'b': 2, 'a': 1}})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()['id'], second.json()['id'])
        self.assertFalse(first.json()['idempotency_replayed'])
        self.assertTrue(second.json()['idempotency_replayed'])
        self.assertEqual(second.json()['status'], 'completed')
        self.assertEqual(calls, ['input', 'output'])
        edited = self.client.put(path, headers=headers, json={'name': '运行后改名'})
        self.assertEqual(edited.status_code, 200, edited.text)
        same = self.client.post(path + '/execute', headers=headers, json={'input_data': {'a': 1, 'b': 2}})
        self.assertEqual(same.json()['id'], first.json()['id'])
        self.assertEqual(same.json()['version'], first.json()['version'])
        for payload in ({'input_data': {'a': 9}}, {'input_data': {'a': 1, 'b': 2}, 'max_model_requests': 3}):
            self.assertEqual(self.client.post(path + '/execute', headers=headers, json=payload).status_code, 409)
        self.assertEqual(self.client.get(path + '/runs', headers=headers).json()['total'], 1)

    def test_inflight_duplicate_returns_existing_run_without_waiting_or_double_execution(self):
        from app.services import workflow_engine
        _, headers, path = self._idempotent_fixture()
        headers = {**headers, 'Idempotency-Key': 'inflight'}
        entered, release = threading.Event(), threading.Event()
        original, starts = workflow_engine.execute_node, []
        async def hold(kind, config, inputs):
            if kind == 'input':
                starts.append(kind); entered.set()
                while not release.is_set():
                    await asyncio.sleep(.01)
            return await original(kind, config, inputs)
        with patch.object(workflow_engine, 'execute_node', side_effect=hold), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.client.post, path + '/execute', headers=headers, json={})
            try:
                self.assertTrue(entered.wait(3))
                duplicate = self.client.post(path + '/execute', headers=headers, json={})
                self.assertEqual(duplicate.status_code, 200, duplicate.text)
                self.assertTrue(duplicate.json()['idempotency_replayed'])
                self.assertEqual(duplicate.json()['status'], 'running')
            finally:
                release.set()
            first = pending.result(timeout=5)
        self.assertEqual(first.json()['id'], duplicate.json()['id'])
        self.assertEqual(len(starts), 1)

    def test_simultaneous_new_key_claim_rolls_back_losing_run_and_schedules_one_task(self):
        from fastapi import BackgroundTasks
        from app.routers import workflows as router
        from app.models.user import User
        from app.core.database import async_session
        from app.schemas.workflow import WorkflowRunRequest
        user, headers, path = self._idempotent_fixture()
        workflow_id = path.rsplit('/', 1)[1]
        original = router.replay_run
        async def race():
            both = asyncio.Event()
            arrivals = 0
            async def synchronized(db, *args):
                nonlocal arrivals
                saved = await original(db, *args)
                if saved is None:
                    arrivals += 1
                    if arrivals == 2:
                        both.set()
                    await both.wait()
                return saved
            backgrounds = [BackgroundTasks(), BackgroundTasks()]
            async with async_session() as first, async_session() as second:
                users = [await first.get(User, user['id']), await second.get(User, user['id'])]
                with patch.object(router, 'replay_run', side_effect=synchronized):
                    responses = await asyncio.wait_for(asyncio.gather(*[
                        router.execute_workflow(workflow_id, WorkflowRunRequest(), bg, db, owner,
                            idempotency_key='simultaneous')
                        for bg, db, owner in zip(backgrounds, (first, second), users)]), timeout=8)
            count = sum(len(bg.tasks) for bg in backgrounds)
            for bg in backgrounds:
                await bg()
            return responses, count
        responses, count = asyncio.run(race())
        self.assertEqual(responses[0].id, responses[1].id)
        self.assertEqual(sum(response.idempotency_replayed for response in responses), 1)
        self.assertEqual(count, 1)
        self.assertEqual(self.client.get(path + '/runs', headers=headers).json()['total'], 1)

    def test_request_key_survives_recovery_and_does_not_restart_failed_run(self):
        from app.core.database import async_session
        from app.models.workflow_run import WorkflowRun
        from app.routers.workflows import recover_interrupted_runs
        from sqlalchemy import update
        _, headers, path = self._idempotent_fixture()
        headers = {**headers, 'Idempotency-Key': 'persisted'}
        first = self.client.post(path + '/execute', headers=headers, json={}).json()
        async def interrupt():
            async with async_session() as db:
                await db.execute(update(WorkflowRun).where(WorkflowRun.id == first['id']).values(status='running'))
                await db.commit()
            await recover_interrupted_runs()
        asyncio.run(interrupt())
        with patch('app.services.workflow_engine.run_workflow_dag') as run:
            repeated = self.client.post(path + '/execute', headers=headers, json={})
            run.assert_not_called()
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json()['id'], first['id'])
        self.assertEqual(repeated.json()['status'], 'failed')

    def test_published_request_keys_are_owner_workflow_scoped_and_deleted_with_history(self):
        from app.core.database import async_session
        from app.models.workflow_run import RunRequestKey
        from sqlalchemy import select, func
        _, headers, path = self._idempotent_fixture()
        _, other = self.account()
        api_path = 'idem-' + path.rsplit('/', 1)[1]
        self.assertEqual(self.client.post(path + '/publish', headers=headers, json={'api_path': api_path}).status_code, 200)
        keyed = {**headers, 'Idempotency-Key': 'same-key'}
        published = '/api/published/' + api_path
        first = self.client.post(published, headers=keyed, json={})
        second = self.client.post(published, headers=keyed, json={})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()['id'], second.json()['id'])
        self.assertTrue(second.json()['idempotency_replayed'])
        self.assertEqual(self.client.post(published, headers={**other, 'Idempotency-Key': 'same-key'}, json={}).status_code, 404)
        original = self.client.get(path, headers=headers).json()
        other_workflow = self.client.post('/api/workflows', headers=headers,
            json={'name': '同一用户另一流程', 'nodes': original['nodes'], 'edges': original['edges']}).json()['id']
        independent = self.client.post(f'/api/workflows/{other_workflow}/execute', headers=keyed, json={'trigger_type': 'api'})
        self.assertEqual(independent.status_code, 200, independent.text)
        self.assertNotEqual(first.json()['id'], independent.json()['id'])
        # An ordinary fresh invocation still creates a new run.
        fresh = self.client.post(published, headers=headers, json={})
        self.assertNotEqual(first.json()['id'], fresh.json()['id'])
        for key in ('', 'has space', 'x' * 129):
            self.assertEqual(self.client.post(published, headers={**headers, 'Idempotency-Key': key}, json={}).status_code, 422)
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 204)
        async def count():
            async with async_session() as db:
                return await db.scalar(select(func.count()).select_from(RunRequestKey).where(RunRequestKey.workflow_id == path.rsplit('/', 1)[1]))
        self.assertEqual(asyncio.run(count()), 0)
