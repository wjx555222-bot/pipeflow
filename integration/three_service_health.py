"""Isolated HTTP/DB integration test. Deterministic test embeddings, no model APIs.

Creates temporary databases/accounts, runs three hidden local servers and shuts
them down. Never opens the user's production databases or saved model secrets.
This checks wiring and authorization, not semantic embedding/search quality.
"""
import argparse,json,os,secrets,socket,subprocess,sys,tempfile,time,uuid
from pathlib import Path
import httpx


BOOTSTRAP='''
import sys
sys.path.insert(0,sys.argv[1])
if sys.argv[3]=='ragflow' and sys.argv[4]=='fixture':
    from app.services import document_service,rag_service
    async def fixture_embeddings(texts): return [[1.0,0.0,0.0] for text in texts]
    document_service.create_embeddings=fixture_embeddings
    rag_service.create_embeddings=fixture_embeddings
import uvicorn
uvicorn.run('app.main:app',host='127.0.0.1',port=int(sys.argv[2]),log_level='warning')
'''


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));return sock.getsockname()[1]


def run(output,real_embeddings=False,include_ocr=False):
    root=Path(__file__).resolve().parents[2]
    if output.exists(): raise FileExistsError('Choose a new report filename')
    report={'kind':'three_service_contract_test','embedding':'real_offline_BAAI_bge_small_zh_v1_5' if real_embeddings else 'deterministic_fixture_not_quality_evaluation',
            'model_api_calls':0,'checks':{},'success':False}
    children=[];logs={};credentials=[]
    temporary=tempfile.TemporaryDirectory(prefix='three-flow-contract-')
    try:
        with httpx.Client(timeout=30,trust_env=False) as client:
            folder=Path(temporary.name);ports={}
            for name in ('ragflow','agentflow','pipeflow'):
                number=port()
                while number in ports.values(): number=port()
                ports[name]=number
            urls={name:f'http://127.0.0.1:{number}' for name,number in ports.items()}
            for name in ports:
                env=os.environ.copy();home=folder/name;home.mkdir()
                env.update(DATABASE_URL='sqlite+aiosqlite:///'+(home/'test.db').as_posix(),
                    SECRET_KEY=secrets.token_urlsafe(48),MODEL_CONNECTION_ENCRYPTION_KEY=secrets.token_urlsafe(48),
                    OPENAI_API_KEY='fixture-unused',DEEPSEEK_API_KEY='fixture-unused',CODE_RUNNER_ENABLED='false',
                    UPLOAD_DIR=str(home/'uploads'),CHROMA_PERSIST_DIR=str(home/'chroma'),
                    RAGFLOW_BASE_URL=urls['ragflow'],AGENTFLOW_BASE_URL=urls['agentflow'],HF_HUB_OFFLINE='1')
                stream=(home/'server.log').open('w',encoding='utf8');logs[name]=(home/'server.log',stream)
                process=subprocess.Popen([sys.executable,'-c',BOOTSTRAP,str(root/name/'backend'),str(ports[name]),name,'real' if real_embeddings else 'fixture'],
                    cwd=root/name/'backend',env=env,stdout=stream,stderr=stream,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
                children.append(process)
            for name in ports:
                deadline=time.monotonic()+90
                while True:
                    try:
                        if client.get(urls[name]+'/openapi.json').status_code==200: break
                    except httpx.RequestError: pass
                    if time.monotonic()>deadline: raise RuntimeError(name+' startup timed out')
                    time.sleep(.2)
            def call(name,method,path,headers=None,status=(200,201),**kwargs):
                response=client.request(method,urls[name]+path,headers=headers,**kwargs)
                if response.status_code not in status: raise RuntimeError(f'{name} {method} {path}: HTTP {response.status_code}')
                return response.json() if response.content else None
            auth={}
            for name in ports:
                user='contract_'+secrets.token_hex(4)
                data=call(name,'POST','/api/auth/register',json={'username':user,'email':user+'@example.com','password':secrets.token_urlsafe(24)})
                auth[name]={'Authorization':'Bearer '+data['access_token']}
                credentials.append(data['access_token'])
            kb=call('ragflow','POST','/api/knowledge_bases',headers=auth['ragflow'],json={'name':'项目证据'})['id']
            def upload(text,target_kb=kb,raw=None):
                doc=call('ragflow','POST',f'/api/knowledge_bases/{target_kb}/documents',headers=auth['ragflow'],
                    files={'file':('scan.pdf',raw,'application/pdf') if raw is not None else ('project.txt',text.encode(),'text/plain')})
                deadline=time.monotonic()+90
                while time.monotonic()<deadline:
                    doc=call('ragflow','GET',f'/api/knowledge_bases/{target_kb}/documents/{doc["id"]}',headers=auth['ragflow'])
                    if doc['status']!='processing': break
                    time.sleep(.1)
                if doc['status']!='ready': raise RuntimeError('Fixture document indexing failed')
                return doc['id']
            old=upload('DEMO-P1 项目 预算 里程碑。基准预算为1000元人民币。仅已入账费用计入实际支出。')
            rag_token=call('ragflow','POST',f'/api/knowledge_bases/{kb}/access-tokens',headers=auth['ragflow'],json={'name':'agent'})
            credentials.append(rag_token['token'])
            tool=call('agentflow','POST','/api/tools/knowledge',headers=auth['agentflow'],json={
                'name':'health_evidence','display_name':'项目资料','description':'查询项目预算和里程碑证据',
                'knowledge_base_id':kb,'token':rag_token['token']})['id']
            agent_token=call('agentflow','POST','/api/project-reports/access-tokens',headers=auth['agentflow'],
                json={'name':'pipe','knowledge_tool_id':tool})
            credentials.append(agent_token['token'])
            connection=call('pipeflow','POST','/api/service-connections',headers=auth['pipeflow'],
                json={'name':'agent','token':agent_token['token']})['id']
            # Load only the pure sample definition; do not import a parent's app/config.
            import runpy
            sample=runpy.run_path(str(root/'pipeflow/backend/app/services/health_template.py'))
            template=sample['health_template']();nodes=json.loads(template['nodes'])
            next(n for n in nodes if n['id']=='health')['config']['connection_id']=connection
            workflow=call('pipeflow','POST','/api/workflows',headers=auth['pipeflow'],json={
                'name':'contract report','nodes':nodes,'edges':json.loads(template['edges'])})['id']
            # The saved scoped token selects its bound knowledge connection.
            inputs={**sample['SAMPLE_REPORT']}
            def execute():
                trace=str(uuid.uuid4())
                run=call('pipeflow','POST',f'/api/workflows/{workflow}/execute',headers={**auth['pipeflow'],'X-Trace-ID':trace},json={'input_data':inputs})
                for _ in range(200):
                    result=call('pipeflow','GET',f'/api/workflows/{workflow}/runs/{run["id"]}',headers=auth['pipeflow'])
                    if result['status'] not in ('pending','running'): break
                    time.sleep(.1)
                return result,trace
            first,trace=execute()
            if first['status']!='completed': raise RuntimeError('Project report workflow failed')
            health=json.loads(next(s for s in first['snapshots'] if s['node_id']=='health')['output_data'])
            assert health['budget']['exceeded'] is True
            assert health['trace_id']==trace
            assert health['knowledge']['sources'][0]['document_id']==old
            assert first['request_budget']['used']==0
            assert next(s for s in first['snapshots'] if s['node_id']=='attention')['status']=='completed'
            assert next(s for s in first['snapshots'] if s['node_id']=='other')['status']=='skipped'
            for path,_ in logs.values():
                assert 'trace='+trace in path.read_text(encoding='utf8',errors='replace'),'Trace missing from a service log'
            report['checks'].update(http_chain=True,owned_knowledge=True,deterministic_metrics=True,branch_delivery=True,shared_trace=True,no_model_calls=True)
            new=upload('DEMO-P1 项目 预算 里程碑。最新资料确认仍只统计已入账费用；草稿不得记为已确认支出。')
            call('ragflow','POST',f'/api/knowledge_bases/{kb}/document-replacement',headers=auth['ragflow'],
                json={'previous_document_id':old,'current_document_id':new})
            updated,_=execute()
            health=json.loads(next(s for s in updated['snapshots'] if s['node_id']=='health')['output_data'])
            assert {s['document_id'] for s in health['knowledge']['sources']}=={new}
            report['checks']['document_cutover']=True
            if include_ocr:
                import io
                from PIL import Image,ImageDraw,ImageFont
                image=Image.new('RGB',(1600,600),'white');draw=ImageDraw.Draw(image)
                font_path=Path('C:/Windows/Fonts/arial.ttf')
                font=ImageFont.truetype(str(font_path),48) if font_path.is_file() else ImageFont.truetype('DejaVuSans.ttf',48)
                for n,text in enumerate(['Project DEMO-P1','Budget CNY 1000','Posted expense CNY 1200']):
                    draw.text((70,60+n*115),text,font=font,fill='black')
                buffer=io.BytesIO();image.save(buffer,'PDF',resolution=150);image.close()
                ocr_kb=call('ragflow','POST','/api/knowledge_bases',headers=auth['ragflow'],json={'name':'扫描证据'})['id']
                ocr_id=upload('',ocr_kb,buffer.getvalue())
                ocr_doc=call('ragflow','GET',f'/api/knowledge_bases/{ocr_kb}/documents/{ocr_id}',headers=auth['ragflow'])
                assert ocr_doc['extraction_state']=='partial' and 'OCR' in ''.join(ocr_doc['extraction_warnings'])
                preview=call('ragflow','POST',f'/api/knowledge_bases/{ocr_kb}/search-preview',headers=auth['ragflow'],
                    json={'query':'Project DEMO-P1 Budget CNY 1000 Posted expense CNY 1200','top_k':5})
                assert preview['sources'] and preview['sources'][0]['page_number']==1
                assert preview['sources'][0]['extraction_state']=='partial'
                report['checks']['real_local_ocr_index_and_source_warnings']=True
            call('ragflow','DELETE',f'/api/knowledge_bases/{kb}/access-tokens/{rag_token["id"]}',headers=auth['ragflow'],status=(204,))
            degraded=call('agentflow','POST','/api/project-reports',headers={'Authorization':'Bearer '+agent_token['token']},json=inputs)
            assert degraded['knowledge']['sources']==[] and 'knowledge_sources' in degraded['missing_evidence']
            report['checks']['rag_revocation_retains_uncertainty']=True
            call('agentflow','DELETE','/api/project-reports/access-tokens/'+agent_token['id'],headers=auth['agentflow'],status=(204,))
            revoked,_=execute()
            assert revoked['status']=='failed'
            assert agent_token['token'] not in json.dumps(revoked)
            report['checks']['agent_revocation_stops_pipeline']=True
            report['success']=True
    except Exception as exc:
        report['failure_type']=type(exc).__name__
        # No response bodies, headers, plaintext credentials or local settings.
        report['failure_stage']=str(exc)[:250] if isinstance(exc,RuntimeError) else 'contract assertion failed'
        raise
    finally:
        for child in children:
            if child.poll() is None:
                if os.name=='nt':
                    subprocess.run(['taskkill','/PID',str(child.pid),'/T','/F'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
                else: child.terminate()
        for child in children:
            try: child.wait(timeout=10)
            except subprocess.TimeoutExpired: child.kill();child.wait()
        for path,stream in logs.values(): stream.close()
        if not report['success']:
            for name,(path,_) in logs.items():
                tail=path.read_text(encoding='utf8',errors='replace')[-500000:]
                for secret in credentials: tail=tail.replace(secret,'[REDACTED]')
                output.with_suffix('.'+name+'.log').write_text(tail,encoding='utf8')
        target=Path(temporary.name).resolve()
        if not target.is_relative_to(Path(tempfile.gettempdir()).resolve()) or not target.name.startswith('three-flow-contract-'):
            raise RuntimeError('Unexpected temporary directory; refusing recursive cleanup')
        temporary.cleanup()
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--real-embeddings',action='store_true',help='Use the real locally cached embedding model, offline')
    parser.add_argument('--include-ocr',action='store_true',help='Also index a real synthetic scanned PDF with local OCR')
    args=parser.parse_args();print(json.dumps(run(args.output,args.real_embeddings,args.include_ocr),ensure_ascii=False))
