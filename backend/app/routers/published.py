from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.auth import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.models.workflow import Workflow
from app.schemas.workflow import WorkflowRunRequest
from app.routers.workflows import execute_workflow
from app.core.run_idempotency import IdempotencyKey

router = APIRouter(prefix="/api/published", tags=["published"])

@router.post("/{api_path:path}")
async def execute_published_workflow(
    api_path: str,
    request: WorkflowRunRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
):
    workflow = await db.scalar(select(Workflow).where(
        Workflow.published_api_path == api_path,
        Workflow.is_published.is_(True),
        Workflow.user_id == current_user.id,
    ))
    if workflow is None:
        raise HTTPException(404, "Published workflow not found")
    request.trigger_type = "api"
    return await execute_workflow(workflow.id, request, background_tasks, db, current_user,
                                  idempotency_key=idempotency_key)
