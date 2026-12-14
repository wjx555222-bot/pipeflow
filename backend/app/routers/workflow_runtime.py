"""Owner-scoped debugging, cooperative controls and frozen-graph recovery."""
import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.core.auth import get_current_user
from app.core.database import get_db, async_session
from app.core.run_limits import acquire, release
from app.models.workflow import Workflow
from app.models.workflow_run import WorkflowRun, RunCheckpoint, NodeRunSnapshot
from app.models.workflow_version import WorkflowVersion
from app.services.workflow_engine import execute_node,bounded_node_input,bounded_node_output

router=APIRouter(prefix='/api/workflows',tags=['workflow_runtime'])
DEBUG_TYPES={'input','output','tool','normalize','branch','merge','loop'}


class DebugRequest(BaseModel):
    node_id: str
    inputs: dict = Field(default_factory=dict)


async def owned(db,user,id):
    row=await db.scalar(select(Workflow).where(Workflow.id==id,Workflow.user_id==user.id))
    if row is None: raise HTTPException(404,'Workflow not found')
    return row


def resume_safe(nodes):
    return all(node['type'] in DEBUG_TYPES|{'llm','project_report'} and
        not(node['type']=='loop' and node.get('config',{}).get('operation')=='sub_workflow') for node in nodes)


@router.post('/{workflow_id}/debug-node')
async def debug_node(workflow_id:str,data:DebugRequest,db=Depends(get_db),user=Depends(get_current_user)):
    workflow=await owned(db,user,workflow_id)
    node=next((item for item in workflow.get_nodes() if item['id']==data.node_id),None)
    if node is None: raise HTTPException(404,'节点不存在')
    if node['type'] not in DEBUG_TYPES or (node['type']=='loop' and node.get('config',{}).get('operation')=='sub_workflow'):
        raise HTTPException(422,'单节点调试仅支持本地无外部副作用节点；模型、HTTP、Code 和子流程请使用完整受控运行。')
    try:
        bounded_node_input(data.inputs)
        async with asyncio.timeout(5):
            output=bounded_node_output(await execute_node(node['type'],node.get('config',{}),data.inputs))
    except (ValueError,TypeError,KeyError,TimeoutError) as exc: raise HTTPException(422,str(exc)) from exc
    return {'node_id':node['id'],'workflow_version':workflow.version,'inputs':data.inputs,
            'output':output,'persisted_run':False,'external_calls':0}


@router.get('/{workflow_id}/versions/{base}/diff/{target}')
async def version_diff(workflow_id:str,base:int,target:int,db=Depends(get_db),user=Depends(get_current_user)):
    await owned(db,user,workflow_id)
    versions=[await db.get(WorkflowVersion,(workflow_id,v)) for v in (base,target)]
    if any(v is None for v in versions): raise HTTPException(404,'版本不存在')
    left,right=versions
    def compare(field,key):
        a={key(item):item for item in json.loads(getattr(left,field))}
        b={key(item):item for item in json.loads(getattr(right,field))}
        return {'added':[b[k] for k in b.keys()-a.keys()], 'removed':[a[k] for k in a.keys()-b.keys()],
                'changed':[{'before':a[k],'after':b[k]} for k in a.keys()&b.keys() if a[k]!=b[k]]}
    return {'base':base,'target':target,'nodes':compare('nodes',lambda n:n['id']),
            'edges':compare('edges',lambda e:json.dumps(e,sort_keys=True)),'name_changed':left.name!=right.name}


@router.post('/{workflow_id}/runs/{run_id}/control/{action}')
async def control_run(workflow_id:str,run_id:str,action:str,background_tasks:BackgroundTasks,
                      db=Depends(get_db),user=Depends(get_current_user)):
    workflow=await owned(db,user,workflow_id)
    run=await db.scalar(select(WorkflowRun).where(WorkflowRun.id==run_id,WorkflowRun.workflow_id==workflow_id))
    checkpoint=await db.get(RunCheckpoint,run_id)
    if run is None: raise HTTPException(404,'运行不存在')
    if checkpoint is None: raise HTTPException(409,'此运行没有可恢复检查点，请新建运行')
    if action in ('pause','cancel'):
        if run.status not in ('pending','running'): raise HTTPException(409,'运行已停止')
        requested=action+'_requested'
        result=await db.execute(update(RunCheckpoint).where(RunCheckpoint.run_id==run_id,
            RunCheckpoint.control.in_(('running',requested))).values(control=requested))
        if result.rowcount != 1: raise HTTPException(409,'已有其他控制操作，请刷新')
        await db.commit()
        return {'run_id':run_id,'control':requested,'status':run.status,'boundary':'after_inflight_nodes'}
    if action!='resume': raise HTTPException(422,'未知运行操作')
    if run.status not in ('paused','failed','cancelled'): raise HTTPException(409,'只有停止或失败的运行可以恢复')
    definition=json.loads(checkpoint.definition)
    if not resume_safe(definition['nodes']):
        raise HTTPException(409,'原流程含外部请求、Code 或子流程，无法保证重复执行安全；请核对副作用后新建运行。')
    if checkpoint.resume_count>=10: raise HTTPException(409,'已达到本运行的恢复次数上限')
    from app.core.model_connections import resolve_connection
    from app.services.run_guards import model_fingerprint
    node_map={node['id']:node for node in definition['nodes']}
    for node_id,expected in definition.get('model_guards',{}).items():
        config=node_map[node_id].get('config',{})
        connection=await resolve_connection(db,user.id,explicit_id=config.get('model_connection_id'))
        if model_fingerprint(config,connection)!=expected:
            raise HTTPException(409,'原模型、服务地址或协议已变化，请新建运行；更新凭据不会重置原预算。')
    if run.request_budget is None or run.request_budget['exhausted']:
        raise HTTPException(409,'原请求预算已耗尽，不能通过恢复重置预算')
    acquire(user.id)
    try:
        claimed=await db.execute(update(WorkflowRun).where(WorkflowRun.id==run_id,
            WorkflowRun.status==run.status).values(status='pending',completed_at=None,error_message=None))
        if claimed.rowcount!=1: raise HTTPException(409,'此运行正在恢复')
        checkpoint.control='running';checkpoint.resume_count+=1
        await db.commit()
    except BaseException:
        await db.rollback();release(user.id);raise
    frozen=SimpleNamespace(id=workflow_id,user_id=user.id,name=definition['name'],version=run.version,
        get_nodes=lambda:definition['nodes'],get_edges=lambda:definition['edges'])
    inputs=json.loads(checkpoint.input_json)
    owner_id=user.id
    async def execute():
        try:
            from app.services.workflow_engine import run_workflow_dag
            async with asyncio.timeout(300),async_session() as session:
                await run_workflow_dag(session,frozen,run_id,inputs)
        except Exception:
            async with async_session() as session:
                await session.execute(update(WorkflowRun).where(WorkflowRun.id==run_id).values(
                    status='failed',completed_at=datetime.utcnow(),error_message='恢复中断；已完成检查点保留'))
                await session.execute(update(NodeRunSnapshot).where(NodeRunSnapshot.run_id==run_id,
                    NodeRunSnapshot.status=='running').values(status='failed',completed_at=datetime.utcnow(),error_message='恢复中断'))
                await session.commit()
        finally: release(owner_id)
    background_tasks.add_task(execute)
    return {'run_id':run_id,'status':'pending','resume_count':checkpoint.resume_count,'request_budget':run.request_budget}
