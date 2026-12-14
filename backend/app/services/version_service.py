import json
from fastapi import HTTPException
from sqlalchemy import select, update, delete
from sqlalchemy.exc import IntegrityError
from datetime import datetime
from app.models.workflow import Workflow
from app.models.workflow_version import WorkflowVersion, PublicationPath


async def snapshot(db, workflow):
    existing = await db.get(WorkflowVersion, (workflow.id, workflow.version))
    if existing is None:
        db.add(WorkflowVersion(workflow_id=workflow.id, version=workflow.version,
            name=workflow.name, description=workflow.description or "", nodes=workflow.nodes, edges=workflow.edges))
        await db.flush()


async def commit(db):
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Concurrent change or API path conflict; refresh and retry") from exc


async def revise(db, workflow, values, force=False):
    if not force and all((json.loads(getattr(workflow, key)) == json.loads(value)) if key in ("nodes", "edges")
           else getattr(workflow, key) == value for key, value in values.items()):
        return
    previous = workflow.version
    try:
        await snapshot(db, workflow)
        result = await db.execute(update(Workflow).where(Workflow.id == workflow.id, Workflow.version == previous)
            .values(**values, version=previous + 1, is_published=False, updated_at=datetime.utcnow()))
        if result.rowcount != 1:
            await db.rollback()
            raise HTTPException(409, "Workflow changed; refresh and retry")
        await db.execute(delete(PublicationPath).where(PublicationPath.workflow_id == workflow.id))
        await db.refresh(workflow)
        await snapshot(db, workflow)
        await commit(db)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Workflow changed; refresh and retry") from exc
