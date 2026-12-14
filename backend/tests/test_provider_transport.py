import asyncio
import os
import secrets
import unittest
from unittest.mock import patch
from tests.unit_environment import TEMP
from tests.provider_fixture import provider
os.environ.setdefault('SECRET_KEY', secrets.token_urlsafe(48))


class ProviderTransportTests(unittest.TestCase):
    def test_node_total_deadline_cancels_work_without_blocking_event_loop(self):
        from app.core.config import settings
        from app.services import workflow_engine
        cancelled = []
        async def trickling_work(*args):
            try:
                while True:
                    await asyncio.sleep(0.005)
            finally:
                cancelled.append(True)
        async def run():
            heartbeat = asyncio.create_task(asyncio.sleep(0.01))
            with self.assertRaisesRegex(RuntimeError, '超时'):
                await workflow_engine.execute_llm_node({}, {})
            self.assertTrue(heartbeat.done())
        with patch.object(settings, 'model_timeout_seconds', 0.03), \
             patch.object(workflow_engine, '_execute_llm_node', side_effect=trickling_work):
            asyncio.run(run())
        self.assertEqual(cancelled, [True])

    def exercise(self, mode):
        from app.core.config import settings
        from app.core.model_config import model_error_message
        with provider(mode) as (url, requests), patch.object(settings, 'model_timeout_seconds', 0.1 if mode == 'timeout' else 30):
            with patch.object(settings, 'deepseek_api_key', 'fixture-key'), patch.object(settings, 'deepseek_base_url', url):
                try:
                    result = asyncio.run(self.call())
                    return result, None, requests
                except Exception as exc:
                    return None, str(exc), requests

    def test_actual_http_client_receives_answer(self):
        result, error, requests = self.exercise('ok')
        self.assertIsNone(error)
        self.assertIn('中文验收回答', str(result))
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['path'], '/v1/chat/completions')

    def test_provider_failures_are_not_retried_or_exposed(self):
        for status in ('401', '429', '404', '500'):
            with self.subTest(status=status):
                _, error, requests = self.exercise(status)
                self.assertIsNotNone(error)
                self.assertNotIn('private-key', error)
                self.assertEqual(len(requests), 1)

    def test_actual_http_timeout_is_bounded(self):
        _, error, requests = self.exercise('timeout')
        self.assertIsNotNone(error)
        self.assertIn('超时', error)
        self.assertEqual(len(requests), 1)

    def test_incomplete_answer_is_not_success(self):
        for mode in ('length',):
            with self.subTest(mode=mode):
                _, error, _ = self.exercise(mode)
                self.assertIsNotNone(error, 'Incomplete provider answer was incorrectly successful')

    async def call(self):
        from app.services.workflow_engine import execute_llm_node
        return await execute_llm_node({'model':'fixture-model'}, {'input':'test'})

