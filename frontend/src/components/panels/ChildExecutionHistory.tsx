import { useState } from 'react';
import { workflowApi } from '@/api/client';
import type { NestedNodeSnapshot } from '@/types';

const statusText: Record<string, string> = { running: '执行中', completed: '已完成', failed: '失败或中断', skipped: '已跳过', pending: '待执行' };

export default function ChildExecutionHistory({ workflowId, runId, rootLabels }: {
  workflowId: string; runId: string; rootLabels: Record<string, string>;
}) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<NestedNodeSnapshot[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const load = async (nextPage: number) => {
    setBusy(true); setError('');
    try {
      const result = await workflowApi.getChildSnapshots(workflowId, runId, nextPage);
      setRows(result.snapshots); setTotal(result.total); setPage(result.page);
    } catch (err) { setError(err instanceof Error ? err.message : '子流程记录加载失败'); }
    finally { setBusy(false); }
  };
  const full = async (row: NestedNodeSnapshot) => {
    setBusy(true); setError('');
    try {
      const updated = await workflowApi.getChildSnapshot(workflowId, runId, row.id);
      setRows(previous => previous.map(item => item.id === updated.id ? updated : item));
    } catch (err) { setError(err instanceof Error ? err.message : '完整记录加载失败'); }
    finally { setBusy(false); }
  };
  return <section className="rounded-xl border border-blue-200 dark:border-blue-800 p-3 space-y-2">
    <button type="button" className="text-sm font-semibold text-primary-600" onClick={() => { if (!open) void load(1); setOpen(!open); }}>查看子流程和循环过程{open ? ' · 收起' : ''}</button>
    {open && <>
      <p className="text-xs text-gray-500">共 {total} 个子节点记录；循环序号从 1 显示。已完成结果独立保存，失败后可核查。重新运行会再次执行流程，请先核查 HTTP 等外部操作。</p>
      <div className="flex gap-3 items-center text-xs"><button disabled={busy} className="text-primary-600 disabled:opacity-40" onClick={() => void load(page)}>刷新</button>
        <button disabled={busy || page <= 1} className="text-primary-600 disabled:opacity-40" onClick={() => void load(page - 1)}>上一页</button>
        <span>第 {page} 页</span><button disabled={busy || page * 20 >= total} className="text-primary-600 disabled:opacity-40" onClick={() => void load(page + 1)}>下一页</button></div>
      {busy && <p role="status" className="text-xs text-gray-500">读取中…</p>}
      {error && <p role="alert" className="text-xs text-red-600">{error}</p>}
      {!busy && !rows.length && <p className="text-xs text-gray-500">尚无已保存的子节点；旧运行没有这些记录。</p>}
      {rows.map(row => <details key={row.id} className={`rounded-lg border-l-2 bg-gray-50 dark:bg-gray-800 p-2 text-xs ${row.status === 'failed' ? 'border-red-400' : row.status === 'completed' ? 'border-emerald-400' : 'border-gray-300'}`} style={{ marginLeft: `${Math.max(0, row.depth - 1) * 8}px` }} open={row.status === 'failed'}>
        <summary className="cursor-pointer">{row.execution_order}. {rootLabels[row.root_snapshot_id] || '子流程'} › {row.workflow_name} v{row.workflow_version} › {row.node_label || row.node_type}{row.loop_index !== null ? ` · 循环第 ${row.loop_index + 1} 项` : ''} · {statusText[row.status] ?? row.status}</summary>
        <p className="mt-2 text-gray-500 break-all">嵌套第 {row.depth} 层 · 子节点 {row.node_id} · 根节点记录 {row.root_snapshot_id}{row.parent_snapshot_id ? ` · 上级子节点记录 ${row.parent_snapshot_id}` : ''}</p>
        {row.error_message && <p className="mt-2 text-red-600 whitespace-pre-wrap break-words">{row.error_message}</p>}
        <p className="mt-2 font-medium">输入{row.input_truncated ? '（片段）' : ''}</p><pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words select-text">{row.input_data}</pre>
        <p className="mt-2 font-medium">输出{row.output_truncated ? '（片段）' : ''}</p><pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words select-text">{row.output_data || '未返回输出'}</pre>
        {(row.input_truncated || row.output_truncated) && <button disabled={busy} type="button" className="mt-2 text-primary-600 disabled:opacity-40" onClick={() => void full(row)}>读取这一节点的完整记录</button>}
      </details>)}
    </>}
  </section>;
}
