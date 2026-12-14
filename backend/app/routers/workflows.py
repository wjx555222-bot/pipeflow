import json
import asyncio
from sqlalchemy import update, delete
from app.core.auth import decode_token
from app.core.run_limits import acquire, release
from datetime import datetime
from typing import Dict

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from app.core.run_idempotency import IdempotencyKey, fingerprints, replay_run
from app.models.workflow_run import RunRequestKey

from app.core.auth import get_current_user
from app.core.database import async_session, get_db
from app.core.websocket import connection_manager
from app.models.user import User
from app.models.workflow import Workflow
from app.models.workflow_version import WorkflowVersion, PublicationPath
from app.services.version_service import snapshot, revise, commit
from app.models.workflow_run import NodeRunSnapshot, WorkflowRun, NestedNodeSnapshot
from app.schemas.workflow import NestedNodeSnapshotResponse, NestedNodeSnapshotListResponse
from app.schemas.workflow import (
    PublishRequest,
    WorkflowCreate,
    WorkflowListResponse,
    WorkflowResponse,
    WorkflowRunDetailResponse,
    WorkflowRunListResponse,
    WorkflowRunRequest,
    WorkflowRunResponse,
    WorkflowPreflightRequest,
    WorkflowUpdate,
)

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


async def recover_interrupted_runs() -> None:
    """Background tasks cannot survive a server restart; close stale run records."""
    async with async_session() as db:
        stale_ids = (await db.scalars(select(WorkflowRun.id).where(
            WorkflowRun.status.in_(("pending", "running"))))).all()
        if not stale_ids:
            return
        now = datetime.utcnow()
        await db.execute(update(WorkflowRun).where(WorkflowRun.id.in_(stale_ids)).values(
            status="failed", completed_at=now,
            error_message="服务重启，任务中断；请重新运行"))
        await db.execute(update(NodeRunSnapshot).where(
            NodeRunSnapshot.run_id.in_(stale_ids),
            NodeRunSnapshot.status.in_(("pending", "running"))).values(
                status="failed", completed_at=now,
                error_message="服务重启，节点未完成"))
        await db.execute(update(NestedNodeSnapshot).where(
            NestedNodeSnapshot.run_id.in_(stale_ids),
            NestedNodeSnapshot.status.in_(("pending", "running"))).values(
                status="failed", completed_at=now, error_message="服务重启，子节点未完成；已完成结果保留"))
        await db.commit()


@router.get("", response_model=Dict)
async def list_workflows(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = select(Workflow).where(Workflow.user_id == current_user.id)
    if search:
        query = query.where(Workflow.name.contains(search))

    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar()

    query = query.order_by(desc(Workflow.updated_at)).offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    workflows = result.scalars().all()

    return {
        "workflows": [WorkflowListResponse.model_validate(w) for w in workflows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    data: WorkflowCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    workflow = Workflow(
        user_id=current_user.id,
        name=data.name,
        description=data.description,
        nodes=json.dumps([n.model_dump() for n in data.nodes]),
        edges=json.dumps([e.model_dump() for e in data.edges]),
    )
    db.add(workflow)
    await db.flush()
    await snapshot(db, workflow)
    await commit(db)
    await db.refresh(workflow)

    return WorkflowResponse(
        id=workflow.id,
        user_id=workflow.user_id,
        name=workflow.name,
        description=workflow.description,
        nodes=workflow.get_nodes(),
        edges=workflow.get_edges(),
        version=workflow.version,
        is_published=workflow.is_published,
        published_api_path=workflow.published_api_path,
        created_at=workflow.created_at,
        updated_at=workflow.updated_at,
    )


@router.get("/runtime/code")
async def code_runtime_status(current_user: User = Depends(get_current_user)):
    from app.core.code_runner import runtime_ready

    return {"enabled": await runtime_ready(), "language": "python"}


@router.get("/{workflow_id}", response_model=WorkflowResponse)
async def get_workflow(
    workflow_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    return WorkflowResponse(
        id=workflow.id,
        user_id=workflow.user_id,
        name=workflow.name,
        description=workflow.description,
        nodes=workflow.get_nodes(),
        edges=workflow.get_edges(),
        version=workflow.version,
        is_published=workflow.is_published,
        published_api_path=workflow.published_api_path,
        created_at=workflow.created_at,
        updated_at=workflow.updated_at,
    )


@router.put("/{workflow_id}", response_model=WorkflowResponse)
async def update_workflow(
    workflow_id: str,
    data: WorkflowUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    values = {}
    for field in ("name", "description"):
        value = getattr(data, field)
        if value is not None:
            values[field] = value
    for field in ("nodes", "edges"):
        value = getattr(data, field)
        if value is not None:
            values[field] = json.dumps([item.model_dump() for item in value])
    if values:
        await revise(db, workflow, values)
    await db.refresh(workflow)

    return WorkflowResponse(
        id=workflow.id,
        user_id=workflow.user_id,
        name=workflow.name,
        description=workflow.description,
        nodes=workflow.get_nodes(),
        edges=workflow.get_edges(),
        version=workflow.version,
        is_published=workflow.is_published,
        published_api_path=workflow.published_api_path,
        created_at=workflow.created_at,
        updated_at=workflow.updated_at,
    )


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(
    workflow_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    await db.execute(delete(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow_id))
    await db.execute(delete(PublicationPath).where(PublicationPath.workflow_id == workflow_id))
    await db.delete(workflow)
    await db.commit()


@router.post("/{workflow_id}/preflight")
async def preflight_workflow(workflow_id: str, data: WorkflowPreflightRequest,
                             db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    workflow = await db.scalar(select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id))
    if workflow is None:
        raise HTTPException(404, "Workflow not found")
    from app.services.workflow_preflight import check_workflow, check_nested_workflows
    draft_nodes = [node.model_dump() for node in data.nodes]
    report = await check_workflow(draft_nodes, [edge.model_dump() for edge in data.edges], data.input_data)
    return await check_nested_workflows(report, draft_nodes, db, current_user.id, workflow_id)


@router.post("/{workflow_id}/execute", response_model=WorkflowRunResponse)
async def execute_workflow(
    workflow_id: str,
    data: WorkflowRunRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    idempotency_key: IdempotencyKey = None,
):
    owner_id = current_user.id
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == owner_id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    key_digest = request_digest = None
    if idempotency_key is not None:
        key_digest, request_digest = fingerprints(idempotency_key, data)
        existing = await replay_run(db, owner_id, workflow_id, key_digest, request_digest)
        if existing is not None:
            return existing

    nodes = workflow.get_nodes()
    if len(nodes) > 100 or len(workflow.get_edges()) > 400:
        raise HTTPException(400, "Workflow exceeds the node/edge limit")
    if any(node.get("type") == "code" for node in nodes):
        from app.core.code_runner import runtime_ready

        if any(node.get("config", {}).get("language", "python") != "python" for node in nodes if node.get("type") == "code"):
            raise HTTPException(400, "Code 节点目前只支持 Python")
        if not await runtime_ready():
            raise HTTPException(503, "Code 运行器尚未就绪；请管理员启动 Docker 并准备 Python 镜像")
    from app.services.workflow_engine import validate_graph
    try:
        validate_graph(nodes, workflow.get_edges())
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if len(json.dumps(data.input_data)) > 100_000:
        raise HTTPException(413, "Workflow input exceeds 100 KB")

    run = WorkflowRun(
        workflow_id=workflow.id,
        version=workflow.version,
        status="pending",
        trigger_type=data.trigger_type,
        max_model_requests=data.max_model_requests,
        model_requests_used=0,
    )
    await db.commit()  # Release request readers before claiming or running background work.
    acquire(owner_id)
    try:
        db.add(run)
        if key_digest is not None:
            await db.flush()
            db.add(RunRequestKey(user_id=owner_id, workflow_id=workflow_id,
                key_digest=key_digest, request_digest=request_digest, run_id=run.id))
        await db.commit()
        await db.refresh(run)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        release(owner_id)
        if key_digest is not None:
            existing = await replay_run(db, owner_id, workflow_id, key_digest, request_digest)
            if existing is not None:
                return existing
        raise
    except BaseException:
        release(owner_id)
        raise

    run_id = run.id

    async def run_in_session():
        try:
            async with asyncio.timeout(300):
                async with async_session() as session:
                    from app.services.workflow_engine import run_workflow_dag
                    await run_workflow_dag(session, workflow, run_id, data.input_data)
        except Exception:
            async with async_session() as session:
                await session.execute(update(WorkflowRun).where(WorkflowRun.id == run_id).values(
                    status="failed", completed_at=datetime.utcnow(), error_message="Execution failed or timed out"))
                await session.execute(update(NodeRunSnapshot).where(
                    NodeRunSnapshot.run_id == run_id, NodeRunSnapshot.status.in_(["pending", "running"])
                ).values(status="failed", completed_at=datetime.utcnow(), error_message="Execution interrupted or timed out"))
                await session.execute(update(NestedNodeSnapshot).where(
                    NestedNodeSnapshot.run_id == run_id,
                    NestedNodeSnapshot.status.in_(("pending", "running"))).values(
                        status="failed", completed_at=datetime.utcnow(), error_message="Execution interrupted or timed out"))
                await session.commit()
            await connection_manager.send_progress(run_id, {"status": "failed"})
        finally:
            release(owner_id)

    background_tasks.add_task(run_in_session)

    return WorkflowRunResponse.model_validate(run)


@router.get("/{workflow_id}/runs", response_model=WorkflowRunListResponse)
async def list_workflow_runs(
    workflow_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    count_query = select(func.count()).select_from(
        select(WorkflowRun).where(WorkflowRun.workflow_id == workflow_id).subquery()
    )
    total_result = await db.execute(count_query)
    total = total_result.scalar()

    runs_query = (
        select(WorkflowRun)
        .where(WorkflowRun.workflow_id == workflow_id)
        .order_by(desc(WorkflowRun.completed_at), desc(WorkflowRun.started_at))
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    runs_result = await db.execute(runs_query)
    runs = runs_result.scalars().all()

    return WorkflowRunListResponse(
        runs=[WorkflowRunResponse.model_validate(r) for r in runs],
        total=total,
    )


@router.get("/{workflow_id}/runs/{run_id}", response_model=WorkflowRunDetailResponse)
async def get_workflow_run(
    workflow_id: str,
    run_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    run_result = await db.execute(
        select(WorkflowRun).where(WorkflowRun.id == run_id, WorkflowRun.workflow_id == workflow_id)
    )
    run = run_result.scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    from app.schemas.workflow import NodeRunSnapshotResponse

    snapshots = []
    if run.snapshots:
        snapshots = [NodeRunSnapshotResponse.model_validate(s) for s in run.snapshots]

    return WorkflowRunDetailResponse(
        id=run.id,
        workflow_id=run.workflow_id,
        version=run.version,
        status=run.status,
        started_at=run.started_at,
        completed_at=run.completed_at,
        trigger_type=run.trigger_type,
        total_nodes=run.total_nodes,
        completed_nodes=run.completed_nodes,
        error_message=run.error_message,
        request_budget=run.request_budget,
        snapshots=snapshots,
    )


async def _require_owned_run(db, workflow_id: str, run_id: str, user_id: str):
    owned = await db.scalar(select(WorkflowRun.id).join(Workflow).where(
        WorkflowRun.id == run_id, WorkflowRun.workflow_id == workflow_id, Workflow.user_id == user_id))
    if owned is None:
        raise HTTPException(404, 'Run not found')


@router.get('/{workflow_id}/runs/{run_id}/children', response_model=NestedNodeSnapshotListResponse)
async def list_nested_snapshots(workflow_id: str, run_id: str, page: int = Query(1, ge=1),
                                page_size: int = Query(20, ge=1, le=50),
                                db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await _require_owned_run(db, workflow_id, run_id, current_user.id)
    table = NestedNodeSnapshot.__table__
    # Never pull every full result into memory just to display the first page.
    columns = [column for column in table.c if column.name not in ('input_data', 'output_data')]
    query = select(*columns, func.substr(table.c.input_data, 1, 6000).label('input_data'),
                   func.substr(table.c.output_data, 1, 6000).label('output_data'),
                   (func.length(table.c.input_data) > 6000).label('input_truncated'),
                   (func.length(table.c.output_data) > 6000).label('output_truncated')).where(table.c.run_id == run_id)
    total = await db.scalar(select(func.count()).select_from(table).where(table.c.run_id == run_id))
    rows = (await db.execute(query.order_by(table.c.execution_order, table.c.id)
                            .offset((page - 1) * page_size).limit(page_size))).mappings().all()
    return {'snapshots': [dict(row) for row in rows], 'total': total, 'page': page, 'page_size': page_size}


@router.get('/{workflow_id}/runs/{run_id}/children/{snapshot_id}', response_model=NestedNodeSnapshotResponse)
async def get_nested_snapshot(workflow_id: str, run_id: str, snapshot_id: str,
                              db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    await _require_owned_run(db, workflow_id, run_id, current_user.id)
    row = await db.scalar(select(NestedNodeSnapshot).where(
        NestedNodeSnapshot.run_id == run_id, NestedNodeSnapshot.id == snapshot_id))
    if row is None:
        raise HTTPException(404, 'Child snapshot not found')
    return NestedNodeSnapshotResponse.model_validate(row)


@router.websocket("/ws/{run_id}")
async def websocket_endpoint(websocket: WebSocket, run_id: str):
    # Authenticate in the first frame so credentials never appear in URL logs.
    await websocket.accept()
    try:
        message = await asyncio.wait_for(websocket.receive_json(), timeout=5)
        token = message.get("token", "") if isinstance(message, dict) else ""
        payload = decode_token(token) if isinstance(token, str) else None
        if not payload:
            await websocket.close(code=4401)
            return
        async with async_session() as session:
            user = await session.scalar(select(User).where(User.id == payload.get("sub"), User.is_active.is_(True)))
            run = await session.scalar(select(WorkflowRun).join(Workflow).where(
                WorkflowRun.id == run_id, Workflow.user_id == payload.get("sub")))
            if user is None or run is None:
                await websocket.close(code=4404)
                return
        await connection_manager.connect(websocket, run_id, accepted=True)
        await websocket.send_json({"type": "authenticated"})
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=30)
            except asyncio.TimeoutError:
                pass
            async with async_session() as session:
                user = await session.scalar(select(User).where(User.id == payload.get("sub"), User.is_active.is_(True)))
                owned_run = await session.scalar(select(WorkflowRun.id).join(Workflow).where(
                    WorkflowRun.id == run_id, Workflow.user_id == payload.get("sub")))
            if not decode_token(token) or user is None or owned_run is None:
                await websocket.close(code=4401)
                break
    except (WebSocketDisconnect, asyncio.TimeoutError, ValueError, TypeError):
        try:
            await websocket.close(code=4401)
        except RuntimeError:
            pass
    finally:
        connection_manager.disconnect(websocket, run_id)


@router.post("/{workflow_id}/publish")
async def publish_workflow(
    workflow_id: str,
    data: PublishRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    existing = await db.execute(
        select(Workflow).where(
            Workflow.published_api_path == data.api_path,
            Workflow.is_published == True,
            Workflow.id != workflow_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="API path already in use",
        )

    from app.services.workflow_engine import validate_graph
    try:
        validate_graph(workflow.get_nodes(), workflow.get_edges())
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if any(node.get("type") == "code" for node in workflow.get_nodes()):
        from app.core.code_runner import runtime_ready

        if any(node.get("config", {}).get("language", "python") != "python" for node in workflow.get_nodes() if node.get("type") == "code"):
            raise HTTPException(400, "Code 节点目前只支持 Python")
        if not await runtime_ready():
            raise HTTPException(503, "Code 运行器尚未就绪；请管理员启动 Docker 并准备 Python 镜像")
    await snapshot(db, workflow)
    await db.execute(delete(PublicationPath).where(PublicationPath.workflow_id == workflow.id))
    db.add(PublicationPath(path=data.api_path, workflow_id=workflow.id))
    workflow.is_published = True
    workflow.published_api_path = data.api_path
    await commit(db)

    return {"message": "Workflow published", "api_path": data.api_path}


@router.post("/{workflow_id}/rollback/{version}")
async def rollback_workflow(
    workflow_id: str,
    version: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    saved = await db.get(WorkflowVersion, (workflow_id, version))
    if saved is None:
        raise HTTPException(404, "Version snapshot unavailable; legacy history cannot be reconstructed")
    if version == workflow.version:
        raise HTTPException(400, "This is already the current version")
    await revise(db, workflow, {"name": saved.name, "description": saved.description,
                                "nodes": saved.nodes, "edges": saved.edges}, force=True)
    return await get_workflow(workflow_id, db, current_user)



@router.get("/{workflow_id}/versions")
async def list_versions(
    workflow_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Workflow).where(Workflow.id == workflow_id, Workflow.user_id == current_user.id)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")

    await snapshot(db, workflow)
    await commit(db)
    versions = (await db.scalars(select(WorkflowVersion).where(
        WorkflowVersion.workflow_id == workflow_id).order_by(WorkflowVersion.version.desc()))).all()
    return {"workflow_id": workflow_id, "current_version": workflow.version, "versions": [
        {"workflow_id": v.workflow_id, "version": v.version, "name": v.name,
         "description": v.description, "nodes": json.loads(v.nodes), "edges": json.loads(v.edges),
         "created_at": v.created_at} for v in versions
    ]}
