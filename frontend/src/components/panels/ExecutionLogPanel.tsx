import { useEffect, useRef, useState } from 'react';
import {
  X,
  Loader2,
  CheckCircle2,
  XCircle,
  Clock,
  Play,
  Trash2,
  Activity,
} from 'lucide-react';
import { useEditorStore, type LogEntry } from '@/stores/editorStore';
import { useWorkflowStore } from '@/stores/workflowStore';
import { workflowApi } from '@/api/client';
import type { NodeRunSnapshot, WorkflowRun } from '@/types';
import { replayTextFromRun } from '@/utils/runInput';
import ChildExecutionHistory from './ChildExecutionHistory';

const STATUS_CONFIG: Record<
  string,
  { icon: React.ElementType; color: string; bg: string; label: string }
> = {
  pending: {
    icon: Clock,
    color: 'text-gray-400',
    bg: 'bg-gray-100 dark:bg-gray-800',
    label: '等待中',
  },
  running: {
    icon: Loader2,
    color: 'text-amber-500',
    bg: 'bg-amber-50 dark:bg-amber-900/20',
    label: '执行中',
  },
  completed: {
    icon: CheckCircle2,
    color: 'text-emerald-500',
    bg: 'bg-emerald-50 dark:bg-emerald-900/20',
    label: '已完成',
  },
  failed: {
    icon: XCircle,
    color: 'text-red-500',
    bg: 'bg-red-50 dark:bg-red-900/20',
    label: '失败',
  },
  skipped: {
    icon: Clock,
    color: 'text-gray-400',
    bg: 'bg-gray-50 dark:bg-gray-800',
    label: '已跳过',
  },
};

const LOG_LEVEL_STYLES: Record<LogEntry['level'], string> = {
  info: 'border-l-blue-500 bg-blue-50/50 dark:bg-blue-900/10',
  success: 'border-l-emerald-500 bg-emerald-50/50 dark:bg-emerald-900/10',
  warning: 'border-l-amber-500 bg-amber-50/50 dark:bg-amber-900/10',
  error: 'border-l-red-500 bg-red-50/50 dark:bg-red-900/10',
};

function resultText(output: unknown): string {
  let value = output;
  for (let i = 0; i < 3; i++) {
    if (typeof value === 'string') {
      const text = value;
      try { value = JSON.parse(text); }
      catch { return text; }
    }
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      const entries = Object.entries(value);
      if (entries.length === 1 && ['value', 'output', 'data'].includes(entries[0][0])) {
        value = entries[0][1];
        continue;
      }
    }
    break;
  }
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

function runTime(value?: string | null): string {
  if (!value) return '尚未开始';
  // Existing run timestamps are UTC but do not include a timezone suffix.
  const utc = /(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : `${value}Z`;
  return new Date(utc).toLocaleString();
}

function SnapshotCard({ snapshot }: { snapshot: NodeRunSnapshot }) {
  const cfg = STATUS_CONFIG[snapshot.status] || STATUS_CONFIG.pending;
  const Icon = cfg.icon;

  return (
    <div className={`flex items-start gap-3 p-3 rounded-xl ${cfg.bg}`}>
      <Icon
        className={`w-4 h-4 mt-0.5 flex-shrink-0 ${cfg.color} ${
          snapshot.status === 'running' ? 'animate-spin' : ''
        }`}
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="text-sm font-semibold text-gray-900 dark:text-white truncate">
            {snapshot.node_label}
          </span>
          <span className={`text-[10px] font-medium px-1.5 py-0.5 rounded-full ${cfg.bg} ${cfg.color}`}>
            {cfg.label}
          </span>
        </div>
        {snapshot.error && (
          <p className="text-xs text-red-500 dark:text-red-400 mt-1 truncate">
            {snapshot.error}
          </p>
        )}
        {snapshot.output && (
          <p className="text-xs text-gray-500 dark:text-gray-400 mt-0.5 truncate">
            输出：{JSON.stringify(snapshot.output).substring(0, 60)}
          </p>
        )}
        <details className="mt-2 text-xs">
          <summary className="cursor-pointer text-primary-600 dark:text-primary-400">查看完整输入、输出和错误</summary>
          <div className="mt-2 space-y-2">
            <div><strong className="text-gray-600 dark:text-gray-300">输入</strong><pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white/70 dark:bg-gray-900/60 p-2 select-text">{JSON.stringify(snapshot.input ?? {}, null, 2)}</pre></div>
            <div><strong className="text-gray-600 dark:text-gray-300">输出</strong><pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white/70 dark:bg-gray-900/60 p-2 select-text">{resultText(snapshot.output ?? '')}</pre></div>
            {snapshot.error && <p className="whitespace-pre-wrap break-words text-red-600 dark:text-red-400">{snapshot.error}</p>}
          </div>
        </details>
      </div>
    </div>
  );
}

export default function ExecutionLogPanel({ onReplay, canReplay = true }: {
  onReplay?: (inputText: string, run: WorkflowRun) => void;
  canReplay?: boolean;
}) {
  const {
    logs,
    snapshots,
    runStatus,
    currentRunId,
    totalNodes,
    completedNodes,
    setActivePanel,
    clearLogs,
  } = useEditorStore();
  const workflowId = useWorkflowStore((state) => state.workflowId);
  const [recentRuns, setRecentRuns] = useState<WorkflowRun[]>([]);
  const [selectedHistory, setSelectedHistory] = useState<WorkflowRun | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState('');
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!workflowId) return;
    let active = true;
    workflowApi.getRuns(workflowId)
      .then(({ data }) => { if (active) { setRecentRuns(data); setHistoryError(''); } })
      .catch((error: unknown) => { if (active) setHistoryError(error instanceof Error ? error.message : '读取运行记录失败'); });
    return () => { active = false; };
  }, [workflowId, runStatus]);

  useEffect(() => { setSelectedHistory(null); }, [currentRunId]);

  const openHistoricalRun = async (runId: string) => {
    if (!workflowId) return;
    setHistoryLoading(true);
    setSelectedHistory(null);
    setHistoryError('');
    try {
      const { data } = await workflowApi.getRun(workflowId, runId);
      setSelectedHistory(data);
    } catch (error) {
      setHistoryError(error instanceof Error ? error.message : '读取运行记录失败');
    } finally {
      setHistoryLoading(false);
    }
  };

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [logs, snapshots]);

  const progress = totalNodes > 0 ? Math.round((completedNodes / totalNodes) * 100) : 0;
  const shownSnapshots = historyLoading ? [] : selectedHistory?.snapshots ?? snapshots;
  const shownStatus = historyLoading ? 'loading' : selectedHistory?.status ?? runStatus;
  const shownBudget = (selectedHistory ?? recentRuns.find(run => run.id === currentRunId))?.request_budget;
  const result = [...shownSnapshots].reverse().find(s => s.status === 'completed' && s.node_type === 'output' && s.output !== undefined)
    ?? [...shownSnapshots].reverse().find(s => s.status === 'completed' && s.node_type === 'llm' && s.output !== undefined);
  const replayText = selectedHistory ? replayTextFromRun(selectedHistory) : null;

  return (
    <div className="flex flex-col h-full">
      <div className="flex items-center justify-between p-4 border-b border-gray-200 dark:border-gray-700">
        <h3 className="text-sm font-semibold text-gray-900 dark:text-white flex items-center gap-2">
          <Activity className="w-4 h-4 text-primary-500" />
          执行日志
        </h3>
        <div className="flex items-center gap-1">
          <button
            onClick={clearLogs}
            className="p-1.5 rounded-xl hover:bg-gray-100 dark:hover:bg-gray-700 transition-colors"
            title="Clear logs"
          >
            <Trash2 className="w-3.5 h-3.5 text-gray-400" />
          </button>
          <button
            onClick={() => setActivePanel(null)}
            className="p-1 rounded-xl hover:bg-gray-100 dark:hover:bg-gray-700 transition-colors"
          >
            <X className="w-4 h-4 text-gray-400" />
          </button>
        </div>
      </div>

      {workflowId && (
        <div className="border-b border-gray-200 dark:border-gray-700 px-4 py-3 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-gray-500">最近运行（最多 20 次）</span>
            {selectedHistory && <button className="text-xs text-primary-600" onClick={() => setSelectedHistory(null)}>返回当前运行</button>}
          </div>
          {historyError && <p role="alert" className="text-xs text-red-500">{historyError}</p>}
          {recentRuns.length === 0 && !historyError && <p className="text-xs text-gray-400">暂无运行记录</p>}
          <div className="max-h-36 overflow-y-auto space-y-1.5">{recentRuns.map((run) => (
            <button key={run.id} type="button" disabled={historyLoading}
              onClick={() => void openHistoricalRun(run.id)}
              className={`w-full flex items-center justify-between rounded-lg border px-2 py-1.5 text-xs text-left ${selectedHistory?.id === run.id ? 'border-primary-500' : 'border-gray-200 dark:border-gray-700'}`}>
              <span>{runTime(run.started_at)} · v{run.version}</span>
              <span>{run.status === 'completed' ? '成功' : run.status === 'failed' ? '失败' : '运行中'}</span>
            </button>
          ))}</div>
          {selectedHistory && <div className="rounded-lg bg-gray-50 dark:bg-gray-800 p-2 text-xs text-gray-500 space-y-2">
            <p>这次运行使用 v{selectedHistory.version}；重新运行会使用当前画布版本。</p>
            {replayText !== null ? <button type="button" className="btn-secondary text-xs w-full justify-center"
              disabled={!canReplay || !onReplay} onClick={() => onReplay?.(replayText, selectedHistory)}>
              <Play className="w-3.5 h-3.5" /> 用这次输入重新运行
            </button> : <p>这次运行没有可恢复的输入。</p>}
          </div>}
        </div>
      )}

      {runStatus === 'running' && totalNodes > 0 && (
        <div className="px-4 py-3 border-b border-gray-200 dark:border-gray-700">
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-xs text-gray-500 dark:text-gray-400">执行进度</span>
            <span className="text-xs font-semibold text-primary-600 dark:text-primary-400">
              {completedNodes}/{totalNodes} ({progress}%)
            </span>
          </div>
          <div className="w-full h-1.5 bg-gray-200 dark:bg-gray-700 rounded-full overflow-hidden">
            <div
              className="h-full bg-gradient-to-r from-primary-500 to-purple-500 rounded-full transition-all duration-500 ease-out"
              style={{ width: `${progress}%` }}
            />
          </div>
        </div>
      )}

      <div ref={scrollRef} className="flex-1 overflow-y-auto scrollbar-thin p-4 space-y-3">
        {historyLoading && <div role="status" className="text-xs text-gray-500">正在读取运行记录...</div>}
        {shownBudget && <p className="text-xs text-gray-500">模型请求已保留 {shownBudget.used}/{shownBudget.limit} 次；剩余 {shownBudget.remaining} 次。含子流程和循环，不等同于服务商计费。</p>}
        {result && <section className="rounded-xl border border-primary-200 dark:border-primary-800 bg-primary-50/50 dark:bg-primary-900/10 p-3">
          <h4 className="text-sm font-semibold mb-2">运行结果</h4>
          <div className="text-sm whitespace-pre-wrap break-words max-h-96 overflow-y-auto select-text">{resultText(result.output)}</div>
        </section>}
        {shownStatus === 'idle' && logs.length === 0 && !selectedHistory && (
          <div className="flex flex-col items-center justify-center h-full text-gray-400 dark:text-gray-500 py-12">
            <Play className="w-10 h-10 mb-3 opacity-30" />
            <p className="text-sm">运行工作流以查看日志</p>
          </div>
        )}

        {shownSnapshots.length > 0 && (
          <div className="space-y-2">
            <p className="text-xs font-semibold text-gray-500 dark:text-gray-400 uppercase">
              节点状态
            </p>
            {shownSnapshots.map((s) => (
              <SnapshotCard key={s.node_id} snapshot={s} />
            ))}
          </div>
        )}

        {!historyLoading && workflowId && (selectedHistory?.id ?? currentRunId) && shownSnapshots.some(snapshot => ['sub_workflow', 'subworkflow', 'loop'].includes(snapshot.node_type)) &&
          <ChildExecutionHistory key={selectedHistory?.id ?? currentRunId} workflowId={workflowId} runId={(selectedHistory?.id ?? currentRunId)!}
            rootLabels={Object.fromEntries(shownSnapshots.filter(snapshot => snapshot.id).map(snapshot => [snapshot.id!, snapshot.node_label]))} />}

        {!historyLoading && !selectedHistory && logs.length > 0 && (
          <div className="space-y-1.5">
            <p className="text-xs font-semibold text-gray-500 dark:text-gray-400 uppercase">
              日志
            </p>
            {logs.map((log, i) => (
              <div
                key={i}
                className={`px-3 py-2 rounded-r-xl border-l-2 text-xs ${LOG_LEVEL_STYLES[log.level]} text-gray-700 dark:text-gray-300`}
              >
                <span className="text-gray-400 dark:text-gray-500 mr-2 font-mono text-[10px]">
                  {new Date(log.timestamp).toLocaleTimeString()}
                </span>
                <span>{log.message}</span>
              </div>
            ))}
          </div>
        )}

        {shownStatus === 'running' && (
          <div className="flex items-center gap-2 py-4 justify-center">
            <Loader2 className="w-4 h-4 text-primary-500 animate-spin" />
            <span className="text-xs text-gray-500 dark:text-gray-400">运行中...</span>
          </div>
        )}

        {shownStatus === 'completed' && (
          <div className="flex items-center gap-2 py-4 justify-center">
            <CheckCircle2 className="w-4 h-4 text-emerald-500" />
            <span className="text-xs text-emerald-600 dark:text-emerald-400 font-medium">
              执行完成
            </span>
          </div>
        )}

        {shownStatus === 'failed' && (
          <div className="flex items-center gap-2 py-4 justify-center">
            <XCircle className="w-4 h-4 text-red-500" />
            <span className="text-xs text-red-600 dark:text-red-400 font-medium">
              执行失败
            </span>
          </div>
        )}
      </div>
    </div>
  );
}
