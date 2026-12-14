"""Run one Python Code node in a tightly constrained, disposable Docker container.

The Docker daemon is accessed only by the trusted backend process. User code is
sent on stdin; it is never interpolated into a shell command or mounted from the
host. This runner is for the local Docker Desktop deployment, not a substitute
for a dedicated sandbox service in a hostile multi-tenant deployment.
"""

import asyncio
import json
import re
import secrets
import shutil

from app.core.config import settings


MAX_CODE_BYTES = 20_000
MAX_INPUT_BYTES = 100_000
MAX_OUTPUT_BYTES = 65_536
RUN_TIMEOUT_SECONDS = 12
IMAGE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,199}$")
RUN_SLOTS = asyncio.Semaphore(2)

WORKER_SCRIPT = r'''
import contextlib
import io
import json
import sys

class LimitedWriter(io.StringIO):
    def write(self, text):
        if self.tell() + len(text) > 32768:
            raise ValueError("OutputTooLarge")
        return super().write(text)

try:
    payload = json.load(sys.stdin)
    scope = {"input": payload["input"], "result": None}
    captured = LimitedWriter()
    with contextlib.redirect_stdout(captured):
        exec(compile(payload["code"], "<workflow-code>", "exec"), scope, scope)
    result = scope["result"] if scope["result"] is not None else captured.getvalue()
    print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, allow_nan=False))
except BaseException as exc:
    print(json.dumps({"ok": False, "error": type(exc).__name__}))
'''


class CodeRunnerUnavailable(ValueError):
    pass


class CodeRunnerFailed(ValueError):
    pass


def docker_executable() -> str | None:
    return shutil.which("docker")


def runner_image() -> str:
    image = settings.code_runner_image.strip()
    if not IMAGE_PATTERN.fullmatch(image):
        raise CodeRunnerUnavailable("Code 运行镜像配置无效")
    return image


async def runtime_ready() -> bool:
    """A fast, read-only check used before accepting a run with Code nodes."""
    if not settings.code_runner_enabled:
        return False
    docker = docker_executable()
    if not docker:
        return False
    try:
        image = runner_image()
        process = await asyncio.create_subprocess_exec(
            docker, "image", "inspect", "--format", "{{.Id}}", image,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return await asyncio.wait_for(process.wait(), timeout=3) == 0
        except TimeoutError:
            process.kill()
            await process.wait()
            return False
    except (OSError, CodeRunnerUnavailable):
        return False


async def _read_bounded(stream: asyncio.StreamReader) -> bytes:
    data = bytearray()
    while chunk := await stream.read(4096):
        data.extend(chunk)
        if len(data) > MAX_OUTPUT_BYTES:
            raise CodeRunnerFailed("Code 输出超过 64 KiB 限制")
    return bytes(data)


async def _feed(process: asyncio.subprocess.Process, data: bytes) -> None:
    assert process.stdin is not None
    process.stdin.write(data)
    await process.stdin.drain()
    process.stdin.close()
    await process.stdin.wait_closed()


async def _remove_container(docker: str, name: str) -> None:
    try:
        process = await asyncio.create_subprocess_exec(
            docker, "rm", "-f", name,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except TimeoutError:
            process.kill()
            await process.wait()
    except OSError:
        pass


async def run_python(code: str, inputs: dict) -> str:
    async with RUN_SLOTS:
        return await _run_python_in_container(code, inputs)


async def _run_python_in_container(code: str, inputs: dict) -> str:
    if not settings.code_runner_enabled or not docker_executable():
        raise CodeRunnerUnavailable("Code 运行器未启用；请管理员配置 Docker 隔离运行器")
    if not isinstance(code, str) or not code.strip():
        raise CodeRunnerFailed("请填写 Python 代码")
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise CodeRunnerFailed("Code 代码超过 20 KB 限制")
    try:
        payload = json.dumps({"code": code, "input": inputs}, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        raise CodeRunnerFailed("Code 输入必须是 JSON 数据") from None
    if len(payload) > MAX_INPUT_BYTES:
        raise CodeRunnerFailed("Code 输入超过 100 KB 限制")

    docker = docker_executable()
    assert docker is not None
    image = runner_image()
    name = "pipeflow-code-" + secrets.token_hex(12)
    args = [
        docker, "run", "--rm", "-i", "--pull=never", "--name", name,
        "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true", "--pids-limit=32",
        "--memory=128m", "--memory-swap=128m", "--cpus=0.5",
        "--user=65534:65534", "--workdir=/tmp",
        "--tmpfs=/tmp:rw,noexec,nosuid,size=16m,mode=1777",
        "--ulimit=nofile=64:64", "--env=HOME=/tmp", "--env=PYTHONDONTWRITEBYTECODE=1",
        image, "python", "-I", "-S", "-B", "-c", WORKER_SCRIPT,
    ]
    try:
        process = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError:
        raise CodeRunnerUnavailable("无法启动 Docker Code 运行器") from None

    tasks = [
        asyncio.create_task(_feed(process, payload)),
        asyncio.create_task(_read_bounded(process.stdout)),
        asyncio.create_task(_read_bounded(process.stderr)),
        asyncio.create_task(process.wait()),
    ]
    try:
        try:
            _, stdout, _, status = await asyncio.wait_for(asyncio.gather(*tasks), timeout=RUN_TIMEOUT_SECONDS)
        except TimeoutError:
            raise CodeRunnerFailed("Code 运行超时（12 秒）") from None
        except (BrokenPipeError, ConnectionResetError):
            raise CodeRunnerUnavailable("Docker Code 运行器未就绪") from None
        if status != 0:
            raise CodeRunnerFailed("Code 隔离容器运行失败，请检查 Docker 镜像和资源限制")
        try:
            response = json.loads(stdout)
        except (ValueError, UnicodeDecodeError):
            raise CodeRunnerFailed("Code 运行器没有返回有效结果") from None
        if not isinstance(response, dict) or not response.get("ok"):
            kind = response.get("error", "Error") if isinstance(response, dict) else "Error"
            if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}", kind):
                kind = "Error"
            raise CodeRunnerFailed(f"Code 执行失败：{kind}")
        result = response.get("result")
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, allow_nan=False)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await _remove_container(docker, name)
