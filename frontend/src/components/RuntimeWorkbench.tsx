import {useState,useEffect} from 'react';
import {workflowApi,serviceApi} from '@/api/client';
import {useEditorStore} from '@/stores/editorStore';

export function ServiceConnectionSelect({value,onChange}:{value:string;onChange:(value:string)=>void}){
  const [items,setItems]=useState<Array<{id:string;name:string}>>([]);
  const refresh=()=>{void serviceApi.list().then(row=>setItems(row.items)).catch(()=>setItems([]));};
  useEffect(refresh,[]);
  return <select aria-label="AgentFlow服务连接" className="input-field w-full" value={value} onFocus={refresh} onChange={e=>onChange(e.target.value)}><option value="">请选择已保存的项目报告连接</option>{items.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select>;
}

export default function RuntimeWorkbench({workflowId,nodeId}:{workflowId:string;nodeId?:string}) {
  const {currentRunId,runStatus,setRunStatus}=useEditorStore();
  const [inputs,setInputs]=useState('{}');const [result,setResult]=useState<unknown>(null);
  const [busy,setBusy]=useState(false);const [name,setName]=useState('项目报告');const [token,setToken]=useState('');
  const [base,setBase]=useState('1');const [target,setTarget]=useState('2');
  const [connection,setConnection]=useState('');
  async function act(job:()=>Promise<unknown>){setBusy(true);try{setResult(await job());}catch(e){setResult({error:e instanceof Error?e.message:String(e)});}finally{setBusy(false);}}
  return <details className="border-b bg-white dark:bg-gray-900 px-4 py-2 text-xs max-h-72 overflow-y-auto">
    <summary className="cursor-pointer font-medium">运行控制 · 节点调试 · 版本对比 · 服务连接</summary>
    <div className="mt-2 flex flex-wrap gap-2 items-center">
      <span>当前运行：{runStatus}</span>
      {(['pause','cancel','resume'] as const).map(action=><button key={action} className="btn-secondary text-xs" disabled={busy||!currentRunId} onClick={()=>void act(async()=>{
        const response=await workflowApi.control(workflowId,currentRunId!,action);if(action==='resume')setRunStatus('running');return response;
      })}>{action==='pause'?'节点结束后暂停':action==='cancel'?'节点结束后取消':'恢复原运行'}</button>)}
    </div>
    <p className="mt-2 text-gray-500">恢复复用原流程定义和成功节点，保留预算；含可能重复写入外部系统的流程不自动恢复。模型连接仍使用当前有效凭据。</p>
    <div className="mt-2 flex gap-2 items-center"><span>版本</span><input aria-label="对比原版本" className="input-field w-16" type="number" min="1" value={base} onChange={e=>setBase(e.target.value)}/><input aria-label="对比目标版本" className="input-field w-16" type="number" min="1" value={target} onChange={e=>setTarget(e.target.value)}/><button className="btn-secondary text-xs" disabled={busy} onClick={()=>void act(()=>workflowApi.diff(workflowId,Number(base),Number(target)))}>比较定义变化</button></div>
    <div className="mt-2 flex gap-2"><textarea aria-label="单节点调试输入" className="input-field flex-1 font-mono" rows={2} value={inputs} onChange={e=>setInputs(e.target.value)}/><button className="btn-secondary text-xs" disabled={busy||!nodeId} onClick={()=>void act(()=>workflowApi.debugNode(workflowId,nodeId!,JSON.parse(inputs)))}>调试已保存的选中节点</button></div>
    <p className="text-gray-500">调试输入是该节点实际接收的对象；本地节点直接试算，模型、网络、代码和子流程使用完整受控运行。画布有修改时请先保存。</p>
    <div className="mt-2 flex flex-wrap gap-2"><input aria-label="报告连接名称" className="input-field w-32" value={name} onChange={e=>setName(e.target.value)}/><input aria-label="AgentFlow报告专用令牌" className="input-field flex-1" type="password" autoComplete="off" value={token} placeholder="AgentFlow 签发的报告专用令牌" onChange={e=>setToken(e.target.value)}/><button className="btn-secondary text-xs" disabled={busy||!token} onClick={()=>void act(async()=>{const row=await serviceApi.create(name,token);setToken('');return row;})}>保存为新连接</button></div>
    <div className="mt-2 flex gap-2"><ServiceConnectionSelect value={connection} onChange={setConnection}/><button className="btn-secondary text-xs" disabled={busy||!token||!connection} onClick={()=>void act(async()=>{const row=await serviceApi.rotate(connection,name,token);setToken('');return row;})}>更新所选连接授权</button></div>
    {result!==null&&<pre className="mt-2 whitespace-pre-wrap break-all max-h-36 overflow-y-auto rounded bg-gray-50 dark:bg-gray-800 p-2">{JSON.stringify(result,null,2)}</pre>}
  </details>;
}
