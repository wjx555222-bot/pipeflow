import asyncio,json,uuid
from unittest.mock import patch,AsyncMock


class RuntimeCases:
    def runtime_fixture(self,node_type='tool',config=None):
        _,headers=self.account()
        nodes=[{'id':'start','type':'input','label':'start','position':{'x':0,'y':0},'config':{}},
               {'id':'work','type':node_type,'label':'work','position':{'x':200,'y':0},'config':config or {'tool':'calculator','tool_config':{'expression':'2+3'}}},
               {'id':'end','type':'output','label':'end','position':{'x':400,'y':0},'config':{'format':'{data}'}}]
        edges=[{'source_node_id':'start','target_node_id':'work'},{'source_node_id':'work','target_node_id':'end'}]
        response=self.client.post('/api/workflows',headers=headers,json={'name':'runtime','nodes':nodes,'edges':edges})
        self.assertEqual(response.status_code,201,response.text)
        return headers,'/api/workflows/'+response.json()['id'],nodes

    def test_runtime_debug_and_version_diff_are_owned_and_side_effect_free(self):
        headers,path,nodes=self.runtime_fixture()
        from app.services import workflow_engine as w
        with patch.object(w,'execute_llm_node') as model:
            result=self.client.post(path+'/debug-node',headers=headers,json={'node_id':'work','inputs':{}})
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()['output'],'5')
            self.assertEqual(result.json()['external_calls'],0)
            model.assert_not_called()
        nodes[1]['config']['tool_config']['expression']='3+4'
        self.assertEqual(self.client.put(path,headers=headers,json={'nodes':nodes}).status_code,200)
        difference=self.client.get(path+'/versions/1/diff/2',headers=headers)
        self.assertEqual(difference.status_code,200,difference.text)
        self.assertEqual(difference.json()['nodes']['changed'][0]['after']['id'],'work')
        _,foreign=self.account()
        self.assertEqual(self.client.post(path+'/debug-node',headers=foreign,json={'node_id':'work'}).status_code,404)

    def test_runtime_pause_resume_freezes_graph_and_reuses_success(self):
        from app.services import workflow_engine as w
        from app.models.workflow_run import RunCheckpoint
        from app.core.database import async_session
        from sqlalchemy import select
        headers,path,nodes=self.runtime_fixture()
        original=w.execute_node;calls=[]
        async def execute(kind,config,inputs):
            calls.append(kind)
            output=await original(kind,config,inputs)
            if kind=='input':
                async with async_session() as db:
                    from app.models.workflow_run import WorkflowRun
                    row=await db.scalar(select(RunCheckpoint).join(WorkflowRun).where(WorkflowRun.workflow_id==path.rsplit('/',1)[-1]))
                    row.control='pause_requested';await db.commit()
            return output
        with patch.object(w,'execute_node',side_effect=execute):
            launched=self.client.post(path+'/execute',headers=headers,json={})
            self.assertEqual(launched.status_code,200,launched.text)
            endpoint=path+'/runs/'+launched.json()['id']
            paused=self.client.get(endpoint,headers=headers).json()
            self.assertEqual(paused['status'],'paused',paused)
            nodes[1]['config']['tool_config']['expression']='999'
            self.client.put(path,headers=headers,json={'nodes':nodes})
            resumed=self.client.post(endpoint+'/control/resume',headers=headers)
            self.assertEqual(resumed.status_code,200,resumed.text)
            finished=self.client.get(endpoint,headers=headers).json()
        self.assertEqual(finished['status'],'completed',finished)
        self.assertEqual(calls.count('input'),1)
        self.assertEqual(next(s for s in finished['snapshots'] if s['node_id']=='work')['output_data'],'5')
        self.assertEqual(finished['version'],1)

    def test_runtime_failure_recovery_retains_attempts_and_budget(self):
        from app.services import workflow_engine as w
        from app.core.database import async_session
        from app.models.workflow_run import WorkflowRun
        headers,path,_=self.runtime_fixture()
        original=w.execute_node;failed=[];calls=[]
        async def execute(kind,config,inputs):
            calls.append(kind)
            if kind=='tool' and not failed: failed.append(True);raise ValueError('fixture failure')
            return await original(kind,config,inputs)
        with patch.object(w,'execute_node',side_effect=execute):
            run=self.client.post(path+'/execute',headers=headers,json={}).json()
            endpoint=path+'/runs/'+run['id']
            async def mark_usage():
                async with async_session() as db:
                    row=await db.get(WorkflowRun,run['id']);row.model_requests_used=3;await db.commit()
            asyncio.run(mark_usage())
            self.assertEqual(self.client.post(endpoint+'/control/resume',headers=headers).status_code,200)
            result=self.client.get(endpoint,headers=headers).json()
        self.assertEqual(result['status'],'completed',result)
        self.assertEqual(result['request_budget']['used'],3)
        self.assertEqual(calls.count('input'),1)
        self.assertEqual(len([s for s in result['snapshots'] if s['node_id']=='work']),2)
        self.assertEqual(result['completed_nodes'],3)

    def test_runtime_resume_does_not_repeat_external_writes(self):
        from app.services import workflow_engine as w
        headers,path,_=self.runtime_fixture('http',{'url':'https://example.com','method':'POST'})
        original=w.execute_node
        async def execute(kind,config,inputs):
            if kind=='http': raise ValueError('uncertain remote outcome')
            return await original(kind,config,inputs)
        with patch.object(w,'execute_node',side_effect=execute):
            run=self.client.post(path+'/execute',headers=headers,json={}).json()
            self.assertEqual(self.client.post(path+'/runs/'+run['id']+'/control/resume',headers=headers).status_code,409)
        self.assertEqual(self.client.post(path+'/debug-node',headers=headers,json={'node_id':'work'}).status_code,422)

    def test_report_connector_is_encrypted_owned_and_never_returns_token(self):
        _,headers=self.account();_,other=self.account()
        token='agreport_'+'x'*43
        created=self.client.post('/api/service-connections',headers=headers,json={'name':'peer','token':token})
        self.assertEqual(created.status_code,201,created.text)
        self.assertNotIn(token,created.text)
        self.assertNotIn('encrypted',self.client.get('/api/service-connections',headers=headers).text)
        self.assertEqual(self.client.get('/api/service-connections',headers=other).json()['items'],[])
        self.assertEqual(self.client.delete('/api/service-connections/'+created.json()['id'],headers=other).status_code,404)
        from app.core.database import async_session
        from app.core.service_connections import ServiceConnection
        async def check():
            async with async_session() as db:
                row=await db.get(ServiceConnection,created.json()['id'])
                self.assertNotIn(token,row.encrypted_token)
        asyncio.run(check())
        rotated=self.client.put('/api/service-connections/'+created.json()['id'],headers=headers,
            json={'name':'renewed','token':'agreport_'+'y'*43})
        self.assertEqual(rotated.status_code,200,rotated.text)
        self.assertEqual(rotated.json()['id'],created.json()['id'])
        self.assertEqual(self.client.put('/api/service-connections/'+created.json()['id'],headers=other,
            json={'name':'foreign','token':'agreport_'+'z'*43}).status_code,404)

    def test_report_connector_never_sends_old_token_to_changed_origin(self):
        from app.core.database import async_session
        from app.core.service_connections import execute_project_report
        from app.core.config import settings
        user,headers=self.account()
        connection=self.client.post('/api/service-connections',headers=headers,json={'name':'peer','token':'agreport_'+'q'*43}).json()['id']
        async def execute():
            async with async_session() as db:
                return await execute_project_report(db,user['id'],{'connection_id':connection},{'project_id':'P'})
        with patch.object(settings,'agentflow_base_url','https://different.example'),patch('app.core.service_connections.httpx.AsyncClient') as client:
            with self.assertRaisesRegex(ValueError,'服务地址已变化'): asyncio.run(execute())
            client.assert_not_called()

    def test_platform_trace_contract(self):
        trace=str(uuid.uuid4())
        response=self.client.get('/api/workflows',headers={'X-Trace-ID':trace})
        self.assertEqual(response.headers['X-Trace-ID'],trace)
        invalid=self.client.get('/api/workflows',headers={'X-Trace-ID':'invalid'})
        self.assertNotEqual(invalid.headers['X-Trace-ID'],'invalid')
        uuid.UUID(invalid.headers['X-Trace-ID'])

    def test_runtime_resume_rejects_changed_model_semantics(self):
        from app.services import workflow_engine as w
        from app.core.config import settings
        headers,path,nodes=self.runtime_fixture('llm',{'user_prompt':'test'})
        nodes[-1]['config']={'format':'{data.__class__}'}
        self.client.put(path,headers=headers,json={'nodes':nodes})
        with patch.object(w,'execute_llm_node',new=AsyncMock(return_value='fixture')):
            run=self.client.post(path+'/execute',headers=headers,json={}).json()
        endpoint=path+'/runs/'+run['id']
        self.assertEqual(self.client.get(endpoint,headers=headers).json()['status'],'failed')
        with patch.object(settings,'deepseek_base_url','https://different.example/v1'):
            response=self.client.post(endpoint+'/control/resume',headers=headers)
        self.assertEqual(response.status_code,409,response.text)
