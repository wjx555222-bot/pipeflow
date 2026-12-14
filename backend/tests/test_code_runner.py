"""Code-node contract checks that do not require a running Docker daemon."""

import asyncio
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.unit_environment import TEMP
from app.core.config import settings
from app.core.code_runner import (
    CodeRunnerFailed, MAX_OUTPUT_BYTES, WORKER_SCRIPT, run_python,
)


class FakeInput:
    def __init__(self):
        self.data = b""

    def write(self, data):
        self.data += data

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass


class FakeProcess:
    def __init__(self, output=b""):
        self.stdin = FakeInput()
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(output)
        self.stdout.feed_eof()
        self.stderr = asyncio.StreamReader()
        self.stderr.feed_eof()
        self.returncode = 0

    async def wait(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


class HangingProcess(FakeProcess):
    def __init__(self):
        super().__init__()
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.stopped = asyncio.Event()
        self.returncode = None

    async def wait(self):
        await self.stopped.wait()
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.stopped.set()
        self.stdout.feed_eof()
        self.stderr.feed_eof()


class CodeRunnerTests(unittest.TestCase):
    def test_data_processing_template_code_steps_use_runner_input(self):
        from app.services.template_service import BUILTIN_TEMPLATES
        template = next(item for item in BUILTIN_TEMPLATES if item["name"] == "Data Processing Pipeline")
        nodes = json.loads(template["nodes"])
        data = {"values": [1, 2, 3]}
        for node in nodes:
            if node["type"] != "code":
                continue
            process = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", WORKER_SCRIPT],
                input=json.dumps({"code": node["config"]["code"], "input": data}),
                text=True, capture_output=True, check=True, timeout=3)
            output = json.loads(process.stdout)
            self.assertTrue(output["ok"], output)
            data = output["result"]
        self.assertEqual(data["total_sum"], 6)
        self.assertEqual(data["mean"], 2)

    def test_worker_receives_input_and_returns_result(self):
        payload = json.dumps({"code": "result = input['value'] * 2", "input": {"value": 3}})
        process = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", WORKER_SCRIPT],
            input=payload, text=True, capture_output=True, check=True, timeout=3,
        )
        self.assertEqual(json.loads(process.stdout), {"ok": True, "result": 6})

    def test_container_command_has_isolation_and_never_contains_user_code(self):
        calls = []
        processes = []

        async def spawn(*args, **kwargs):
            calls.append(args)
            process = FakeProcess(b'{"ok":true,"result":{"double":6}}' if args[1] == "run" else b"")
            processes.append(process)
            return process

        async def check():
            with patch.object(settings, "code_runner_enabled", True), \
                 patch("app.core.code_runner.docker_executable", return_value="docker"), \
                 patch("app.core.code_runner.asyncio.create_subprocess_exec", new=spawn):
                return await run_python("result = input['value'] * 2", {"value": 3})

        self.assertEqual(asyncio.run(check()), '{"double": 6}')
        run = calls[0]
        self.assertEqual(run[1], "run")
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pids-limit=32", "--memory=128m", "--user=65534:65534", "--pull=never"):
            self.assertIn(flag, run)
        self.assertNotIn("result = input['value'] * 2", run)
        self.assertEqual(json.loads(processes[0].stdin.data)["input"], {"value": 3})
        self.assertEqual(calls[-1][1], "rm")

    def test_excessive_container_output_is_rejected_and_cleaned_up(self):
        calls = []

        async def spawn(*args, **kwargs):
            calls.append(args)
            return FakeProcess(b"x" * (MAX_OUTPUT_BYTES + 1) if args[1] == "run" else b"")

        async def check():
            with patch.object(settings, "code_runner_enabled", True), \
                 patch("app.core.code_runner.docker_executable", return_value="docker"), \
                 patch("app.core.code_runner.asyncio.create_subprocess_exec", new=spawn):
                with self.assertRaises(CodeRunnerFailed):
                    await run_python("print('ok')", {})

        asyncio.run(check())
        self.assertEqual(calls[-1][1], "rm")

    def test_timeout_kills_and_removes_container(self):
        calls = []
        containers = []

        async def spawn(*args, **kwargs):
            calls.append(args)
            if args[1] == "run":
                container = HangingProcess()
                containers.append(container)
                return container
            return FakeProcess()

        async def check():
            with patch.object(settings, "code_runner_enabled", True), \
                 patch("app.core.code_runner.docker_executable", return_value="docker"), \
                 patch("app.core.code_runner.asyncio.create_subprocess_exec", new=spawn), \
                 patch("app.core.code_runner.RUN_TIMEOUT_SECONDS", 0.01):
                with self.assertRaisesRegex(CodeRunnerFailed, "超时"):
                    await run_python("while True: pass", {})

        asyncio.run(check())
        self.assertEqual(containers[0].returncode, -9)
        self.assertEqual(calls[-1][1], "rm")


if __name__ == "__main__":
    unittest.main()
