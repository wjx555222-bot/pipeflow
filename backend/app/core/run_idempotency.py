"""Durable submission deduplication, not exactly-once external side effects."""
import hashlib
import json
from typing import Annotated

from fastapi import Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import lazyload

from app.models.workflow_run import RunRequestKey, WorkflowRun
from app.schemas.workflow import WorkflowRunResponse


IdempotencyKey = Annotated[str | None, Header(alias='Idempotency-Key', min_length=1,
    max_length=128, pattern=r'^[A-Za-z0-9_.:-]+$')]


def fingerprints(key: str, payload) -> tuple[str, str]:
    try:
        serialized = json.dumps(payload.model_dump(), sort_keys=True, ensure_ascii=False,
                                separators=(',', ':'), allow_nan=False)
    except (ValueError, TypeError, RecursionError) as exc:
        raise HTTPException(422, '请求包含无效 JSON 数值或嵌套结构') from exc
    return hashlib.sha256(key.encode()).hexdigest(), hashlib.sha256(serialized.encode()).hexdigest()


async def replay_run(db, user_id: str, workflow_id: str, key_digest: str, request_digest: str):
    saved = await db.get(RunRequestKey, (user_id, workflow_id, key_digest))
    if saved is None:
        return None
    if saved.request_digest != request_digest:
        raise HTTPException(409, '同一请求编号已用于不同输入或执行参数，请检查后使用新的请求编号')
    run = await db.scalar(select(WorkflowRun).options(lazyload(WorkflowRun.snapshots)).where(
        WorkflowRun.id == saved.run_id, WorkflowRun.workflow_id == workflow_id))
    if run is None:
        raise HTTPException(409, '原运行记录不完整，请先核查历史记录，未重新执行')
    return WorkflowRunResponse.model_validate(run).model_copy(update={'idempotency_replayed': True})
