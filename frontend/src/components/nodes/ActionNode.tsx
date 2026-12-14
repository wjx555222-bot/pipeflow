import { memo } from 'react';
import { Handle, Position, type NodeProps } from 'reactflow';
import { Brain, Code2, Globe2, GitFork, GitMerge, ListFilter, Wrench, ArrowDownRight, Repeat2, Workflow } from 'lucide-react';
import type { PipelineNodeData } from '@/stores/workflowStore';

const TYPES = {
  project_report: {icon:Workflow,eyebrow:'联动 · 核查',title:'项目健康度报告',gradient:'from-teal-600 to-blue-500',border:'border-teal-200 dark:border-teal-800',tint:'text-teal-600 dark:text-teal-300'},
  llm: { icon: Brain, eyebrow: 'AI · 生成', title: 'LLM 模型', gradient: 'from-violet-600 via-purple-500 to-fuchsia-500', border: 'border-violet-200 dark:border-violet-800', tint: 'text-violet-600 dark:text-violet-300' },
  code: { icon: Code2, eyebrow: '逻辑 · Python', title: '代码处理', gradient: 'from-slate-800 via-slate-700 to-blue-800', border: 'border-slate-300 dark:border-slate-600', tint: 'text-slate-600 dark:text-slate-300' },
  http: { icon: Globe2, eyebrow: '网络 · 请求', title: 'HTTP 接口', gradient: 'from-emerald-600 via-teal-500 to-cyan-500', border: 'border-emerald-200 dark:border-emerald-800', tint: 'text-emerald-600 dark:text-emerald-300' },
  branch: { icon: GitFork, eyebrow: '判断 · 分支', title: '条件分支', gradient: 'from-amber-600 via-orange-500 to-rose-500', border: 'border-amber-200 dark:border-amber-800', tint: 'text-amber-600 dark:text-amber-300' },
  merge: { icon: GitMerge, eyebrow: '整理 · 汇合', title: '合并结果', gradient: 'from-indigo-600 via-blue-500 to-sky-500', border: 'border-indigo-200 dark:border-indigo-800', tint: 'text-indigo-600 dark:text-indigo-300' },
  normalize: { icon: ListFilter, eyebrow: '整理 · 字段', title: '规范数据', gradient: 'from-teal-600 via-cyan-500 to-sky-500', border: 'border-teal-200 dark:border-teal-800', tint: 'text-teal-600 dark:text-teal-300' },
  tool: { icon: Wrench, eyebrow: '工具 · 内置', title: '内置工具', gradient: 'from-sky-700 via-blue-600 to-indigo-600', border: 'border-sky-200 dark:border-sky-800', tint: 'text-sky-600 dark:text-sky-300' },
  loop: { icon: Repeat2, eyebrow: '批量 · 迭代', title: '循环处理', gradient: 'from-cyan-700 via-cyan-500 to-blue-500', border: 'border-cyan-200 dark:border-cyan-800', tint: 'text-cyan-600 dark:text-cyan-300' },
  sub_workflow: { icon: Workflow, eyebrow: '复用 · 工作流', title: '子工作流', gradient: 'from-pink-700 via-rose-500 to-violet-500', border: 'border-pink-200 dark:border-pink-800', tint: 'text-pink-600 dark:text-pink-300' },
} as const;

const TOOL_NAMES: Record<string, string> = {
  calculator: '安全计算', json_parser: '解析 JSON', text_formatter: '文本模板', text_stats: '文本统计',
  filter_items: '筛选列表', deduplicate_items: '列表去重', sort_items: '列表排序', group_items: '分组统计', join_items: '关联列表',
  reconcile_entries: '会计 · 对账核对', financial_ratios: '金融 · 财务指标', triage_logs: 'IT · 日志排查', organize_news_sources: '新闻 · 素材时间线',
};

function summary(data: PipelineNodeData): string {
  const config = data.config || {};
  switch (data.nodeType) {
    case 'llm': return config.model_connection_id ? '已选模型连接' : '使用个人默认模型连接';
    case 'code': return config.code ? 'Python 脚本已配置' : '点击节点编写 Python 脚本';
    case 'http': return config.url ? `${config.method || 'GET'} · ${config.url}` : '点击节点填写公开 API 地址';
    case 'branch': return String(config.condition || '点击节点设置判断条件');
    case 'merge': return ({ combine: '按来源组合', first: '取第一条', concat: '拼接为文本' } as Record<string, string>)[String(config.strategy || 'combine')] || '按来源组合';
    case 'normalize': return config.schema && Object.keys(config.schema as object).length ? `${Object.keys(config.schema as object).length} 个输出字段` : '保留输入中的所有字段';
    case 'tool': return TOOL_NAMES[String(config.tool || '')] || '点击节点选择内置工具';
    case 'loop': return `遍历 ${config.items_field || 'items'} · 最多 ${config.max_items || 100} 项`;
    case 'sub_workflow': return config.workflow_id ? '已选子工作流' : '点击节点选择工作流';
    default: return '';
  }
}

function ActionNode({ data, selected }: NodeProps<PipelineNodeData>) {
  const kind = TYPES[data.nodeType as keyof typeof TYPES] || TYPES.tool;
  const Icon = kind.icon;
  const branch = data.nodeType === 'branch';
  return <div className={`react-flow__node-pipeline w-[240px] !border ${kind.border} bg-white dark:bg-gray-850 ${selected ? 'selected' : ''}`}>
    <Handle type="target" position={Position.Top} id="input" className="!h-3.5 !w-3.5 !bg-slate-500" />
    <div className={`relative overflow-hidden bg-gradient-to-br ${kind.gradient} px-4 py-3.5 text-white`}>
      <div className="absolute -right-5 -top-8 h-24 w-24 rounded-full border border-white/20" />
      <div className="absolute right-1 -bottom-8 h-20 w-20 rounded-full bg-white/10" />
      <div className="relative flex items-center gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-white/30 bg-white/20 shadow-sm"><Icon className="h-5 w-5" strokeWidth={2.2} /></div>
        <div className="min-w-0 flex-1"><div className="text-[10px] font-bold uppercase tracking-[0.15em] text-white/80">{kind.eyebrow}</div><div className="truncate text-sm font-bold">{data.label || kind.title}</div></div>
      </div>
    </div>
    <div className="px-4 py-3.5">
      <p className={`text-xs font-semibold ${kind.tint}`}>{kind.title}</p>
      <p className="mt-1 truncate text-[11px] text-slate-500 dark:text-slate-400" title={summary(data)}>{summary(data)}</p>
      {branch ? <div className="mt-3 flex items-center justify-between border-t border-slate-100 pt-2.5 text-[10px] font-bold dark:border-gray-700">
        <div className="relative flex items-center gap-1 text-emerald-600">● 是<Handle type="source" position={Position.Bottom} id="true" className="!relative !bottom-auto !left-auto !right-auto !transform-none !bg-emerald-500" style={{ position: 'relative', transform: 'none' }} /></div>
        <div className="relative flex items-center gap-1 text-rose-600">否 ●<Handle type="source" position={Position.Bottom} id="false" className="!relative !bottom-auto !left-auto !right-auto !transform-none !bg-rose-500" style={{ position: 'relative', transform: 'none' }} /></div>
      </div> : <div className={`mt-3 flex items-center justify-between border-t border-slate-100 pt-2.5 text-[10px] font-semibold dark:border-gray-700 ${kind.tint}`}><span>处理上游数据</span><span className="flex items-center gap-1">输出结果 <ArrowDownRight className="h-3 w-3" /></span></div>}
    </div>
    {!branch && <Handle type="source" position={Position.Bottom} id="output" className="!h-3.5 !w-3.5 !bg-slate-500" />}
  </div>;
}

export default memo(ActionNode);
