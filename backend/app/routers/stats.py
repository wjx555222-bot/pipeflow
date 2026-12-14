from datetime import datetime, timedelta
from fastapi import APIRouter, Depends
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.auth import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.models.workflow import Workflow
from app.models.workflow_run import WorkflowRun
from app.models.workflow_template import WorkflowTemplate

router = APIRouter(prefix="/api/stats", tags=["stats"])


@router.get("")
async def get_stats(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    owned = select(Workflow.id).where(Workflow.user_id == user.id)
    workflows = await db.scalar(select(func.count()).select_from(Workflow).where(Workflow.user_id == user.id))
    start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today = await db.scalar(select(func.count()).select_from(WorkflowRun).where(
        WorkflowRun.workflow_id.in_(owned), WorkflowRun.started_at >= start,
        WorkflowRun.started_at < start + timedelta(days=1)))
    terminal = await db.execute(select(WorkflowRun.status, func.count()).where(
        WorkflowRun.workflow_id.in_(owned), WorkflowRun.status.in_(["completed", "failed"])
    ).group_by(WorkflowRun.status))
    counts = dict(terminal.all())
    total = sum(counts.values())
    templates = await db.scalar(select(func.count()).select_from(WorkflowTemplate))
    return {"workflows_count": workflows, "runs_today": today,
            "success_rate": round(100 * counts.get("completed", 0) / total, 1) if total else 0,
            "templates_count": templates}
