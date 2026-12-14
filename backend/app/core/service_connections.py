"""Encrypted, owner-scoped credentials for a fixed read-only AgentFlow peer."""
import json,uuid
from urllib.parse import urlsplit
import httpx
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field,SecretStr
from sqlalchemy import String,Text,ForeignKey,select,func
from sqlalchemy.orm import Mapped,mapped_column
from app.core.database import Base,get_db
from app.core.auth import get_current_user
from app.core.model_connections import cipher
from app.core.config import settings
from app.core.tracing import current_trace_id


class ServiceConnection(Base):
    __tablename__='service_connections'
    id:Mapped[str]=mapped_column(String(36),primary_key=True,default=lambda:str(uuid.uuid4()))
    user_id:Mapped[str]=mapped_column(String(36),ForeignKey('users.id',ondelete='CASCADE'),index=True)
    name:Mapped[str]=mapped_column(String(100))
    encrypted_token:Mapped[str]=mapped_column(Text)
    origin:Mapped[str]=mapped_column(String(500))


class ConnectionRequest(BaseModel):
    name:str=Field(min_length=1,max_length=100,pattern=r'\S')
    token:SecretStr


router=APIRouter(prefix='/api/service-connections',tags=['service_connections'])


@router.get('')
async def list_connections(db=Depends(get_db),user=Depends(get_current_user)):
    rows=(await db.scalars(select(ServiceConnection).where(ServiceConnection.user_id==user.id))).all()
    return {'items':[{'id':r.id,'name':r.name,'service':'agentflow_project_report','has_token':True} for r in rows]}


@router.post('',status_code=201)
async def create_connection(data:ConnectionRequest,db=Depends(get_db),user=Depends(get_current_user)):
    raw=data.token.get_secret_value()
    if not raw.startswith('agreport_') or not 40<=len(raw)<=200: raise HTTPException(422,'请输入 AgentFlow 签发的项目报告专用令牌')
    if await db.scalar(select(func.count(ServiceConnection.id)).where(ServiceConnection.user_id==user.id))>=20:
        raise HTTPException(409,'连接最多20个')
    row=ServiceConnection(user_id=user.id,name=data.name.strip(),encrypted_token=cipher().encrypt(raw.encode()).decode(),origin=peer_endpoint())
    db.add(row);await db.commit()
    return {'id':row.id,'name':row.name,'has_token':True}


@router.put('/{id}')
async def rotate_connection(id:str,data:ConnectionRequest,db=Depends(get_db),user=Depends(get_current_user)):
    row=await db.scalar(select(ServiceConnection).where(ServiceConnection.id==id,ServiceConnection.user_id==user.id))
    if row is None: raise HTTPException(404,'连接不存在')
    raw=data.token.get_secret_value()
    if not raw.startswith('agreport_') or not 40<=len(raw)<=200: raise HTTPException(422,'请输入项目报告专用令牌')
    row.encrypted_token=cipher().encrypt(raw.encode()).decode();row.name=data.name.strip();row.origin=peer_endpoint()
    await db.commit()
    return {'id':row.id,'name':row.name,'has_token':True}


@router.delete('/{id}',status_code=204)
async def delete_connection(id:str,db=Depends(get_db),user=Depends(get_current_user)):
    row=await db.scalar(select(ServiceConnection).where(ServiceConnection.id==id,ServiceConnection.user_id==user.id))
    if row is None: raise HTTPException(404,'连接不存在')
    await db.delete(row);await db.commit()


def peer_endpoint():
    address=settings.agentflow_base_url
    url=urlsplit(address)
    if (url.scheme not in ('http','https') or not url.hostname or url.username or url.password
        or url.path not in ('','/') or url.query or url.fragment): raise ValueError('AGENTFLOW_BASE_URL 必须为管理员指定的服务源地址')
    _=url.port
    return address.rstrip('/')+'/api/project-reports'


async def execute_project_report(db,owner_id,config,inputs):
    row=await db.scalar(select(ServiceConnection).where(ServiceConnection.id==config.get('connection_id'),ServiceConnection.user_id==owner_id))
    if row is None: raise ValueError('项目报告连接不存在或无权使用')
    try: token=cipher().decrypt(row.encrypted_token.encode()).decode()
    except Exception: raise ValueError('报告连接令牌无法解密，请重新连接') from None
    endpoint=peer_endpoint()
    if row.origin!=endpoint: raise ValueError('管理员指定的服务地址已变化，请更新此连接授权后重试')
    # Inputs are explicit; no credentials in graph config, snapshots or outputs.
    payload=inputs.get('report',inputs)
    if not isinstance(payload,dict): raise ValueError('项目报告输入须为对象，可通过 report 字段映射')
    if len(json.dumps(payload,ensure_ascii=False))>100000: raise ValueError('项目资料超过100 KB')
    await db.commit()
    try:
        async with httpx.AsyncClient(timeout=45,trust_env=False,follow_redirects=False) as client:
            trace=current_trace_id()
            response=await client.post(endpoint,json=payload,headers={'Authorization':'Bearer '+token,'X-Trace-ID':trace})
        if response.status_code!=200: raise ValueError(f'AgentFlow 报告接口未成功（HTTP {response.status_code}），请检查令牌、资料和服务状态')
        result=response.json()
        if (not isinstance(result,dict) or type(result.get('schema_version')) is not int or result['schema_version']!=1
            or result.get('project_id')!=payload.get('project_id') or result.get('trace_id')!=trace
            or type(result.get('model_calls')) is not int or result['model_calls']!=0):
            raise ValueError('AgentFlow 返回的报告格式无效')
        return json.dumps({k:v for k,v in result.items() if k in {'schema_version','project_id','as_of','assessment','risk_flags',
            'deadlines','blocked_tasks','confirmed_costs','budget','excluded_draft_expenses','expense_source_ids',
            'missing_evidence','root_cause_confirmed','scope','trace_id','knowledge','model_calls',
            'knowledge_is_policy_not_automatic_fact_override'}},ensure_ascii=False)
    except (httpx.RequestError,json.JSONDecodeError):
        raise ValueError('AgentFlow 报告服务无法连接或响应无效') from None
