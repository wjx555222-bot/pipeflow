import json

SAMPLE_REPORT={'project_id':'DEMO-P1','as_of':'2026-10-27','tasks':[
    {'id':'T1','owner':'示例负责人','status':'in_progress','due_date':'2026-10-25'},
    {'id':'T2','owner':'示例负责人','status':'blocked','due_date':'2026-11-01'}],
    'expenses':[{'id':'E1','amount':'1200','currency':'CNY','status':'posted'},
                {'id':'E2','amount':'900','currency':'CNY','status':'draft'}],
    'budget_amount':'1000','currency':'CNY','tasks_complete':True,'expenses_complete':True}


def health_template():
    def node(id,kind,label,x,y,config=None,mapping=None):
        return {'id':id,'type':kind,'label':label,'position':{'x':x,'y':y},'config':config or {},'input_mapping':mapping or {}}
    nodes=[node('input','input','项目原始记录',80,200,{'default_value':json.dumps(SAMPLE_REPORT,ensure_ascii=False)}),
        node('health','project_report','AgentFlow 核算与授权知识检索',350,200,{'connection_id':''}),
        node('decision','branch','是否观察到风险',620,200,{'condition':"assessment == 'attention'"}),
        node('attention','output','风险与依据报告',900,80,{'format':'{data}'},{'report':'health'}),
        node('other','output','无已知警报或资料不足',900,320,{'format':'{data}'},{'report':'health'})]
    edges=[{'source_node_id':'input','target_node_id':'health'},
        {'source_node_id':'health','target_node_id':'decision'},
        {'source_node_id':'decision','target_node_id':'attention','source_handle':'true'},
        {'source_node_id':'decision','target_node_id':'other','source_handle':'false'}]
    return {'name':'三服务 · 项目健康度报告','description':'先保存 AgentFlow 报告专用连接并填入节点；可绑定 RagFlow 知识库。原始数据核算、风险分支与来源报告均可追踪，示例不调用模型。',
        'category':'data','icon':'workflow','tags':'project,agentflow,ragflow,read-only','is_featured':True,
        'nodes':json.dumps(nodes,ensure_ascii=False),'edges':json.dumps(edges)}
