import { useEffect, useState, type DragEvent } from 'react';
import {
  FileInput,
  Brain,
  Code2,
  Globe,
  GitFork,
  Repeat,
  GitMerge,
  Filter,
  FileOutput,
  Workflow,
  Wrench,
  GripVertical,
  Sparkles,
  Search,
  Plus,
} from 'lucide-react';

interface NodeTypeInfo {
  type: string;
  label: string;
  description: string;
  icon: React.ElementType;
  color: string;
  bgColor: string;
  borderColor: string;
}

const NODE_TYPES: NodeTypeInfo[] = [
  {type:'project_report',label:'项目健康度报告',description:'调用 AgentFlow 核算风险，并检索授权的 RagFlow 资料',icon:Workflow,color:'text-teal-600',bgColor:'bg-teal-50 dark:bg-teal-900/20',borderColor:'border-teal-200 dark:border-teal-800'},
  {
    type: 'input',
    label: '输入',
    description: '接收文本或 JSON 数据',
    icon: FileInput,
    color: 'text-blue-500',
    bgColor: 'bg-blue-50 dark:bg-blue-900/20',
    borderColor: 'border-blue-200 dark:border-blue-800',
  },
  {
    type: 'llm',
    label: 'LLM',
    description: '大语言模型节点',
    icon: Brain,
    color: 'text-purple-500',
    bgColor: 'bg-purple-50 dark:bg-purple-900/20',
    borderColor: 'border-purple-200 dark:border-purple-800',
  },
  {
    type: 'code',
    label: 'Code（Python）',
    description: '在隔离容器中运行 Python',
    icon: Code2,
    color: 'text-gray-700 dark:text-gray-300',
    bgColor: 'bg-gray-100 dark:bg-gray-800',
    borderColor: 'border-gray-300 dark:border-gray-600',
  },
  {
    type: 'http',
    label: 'HTTP',
    description: '发送 HTTP 请求',
    icon: Globe,
    color: 'text-emerald-500',
    bgColor: 'bg-emerald-50 dark:bg-emerald-900/20',
    borderColor: 'border-emerald-200 dark:border-emerald-800',
  },
  {
    type: 'branch',
    label: 'Branch',
    description: '条件分支判断',
    icon: GitFork,
    color: 'text-amber-500',
    bgColor: 'bg-amber-50 dark:bg-amber-900/20',
    borderColor: 'border-amber-200 dark:border-amber-800',
  },
  {
    type: 'loop',
    label: 'Loop',
    description: '批量处理列表，可逐项调用子工作流',
    icon: Repeat,
    color: 'text-cyan-500',
    bgColor: 'bg-cyan-50 dark:bg-cyan-900/20',
    borderColor: 'border-cyan-200 dark:border-cyan-800',
  },
  {
    type: 'merge',
    label: 'Merge',
    description: '合并多条分支',
    icon: GitMerge,
    color: 'text-indigo-500',
    bgColor: 'bg-indigo-50 dark:bg-indigo-900/20',
    borderColor: 'border-indigo-200 dark:border-indigo-800',
  },
  {
    type: 'normalize',
    label: 'Normalize',
    description: '数据规范化处理',
    icon: Filter,
    color: 'text-teal-500',
    bgColor: 'bg-teal-50 dark:bg-teal-900/20',
    borderColor: 'border-teal-200 dark:border-teal-800',
  },
  {
    type: 'output',
    label: '输出',
    description: '展示工作流最终结果',
    icon: FileOutput,
    color: 'text-red-500',
    bgColor: 'bg-red-50 dark:bg-red-900/20',
    borderColor: 'border-red-200 dark:border-red-800',
  },
  {
    type: 'sub_workflow',
    label: 'Sub-Workflow',
    description: '嵌套子工作流',
    icon: Workflow,
    color: 'text-pink-500',
    bgColor: 'bg-pink-50 dark:bg-pink-900/20',
    borderColor: 'border-pink-200 dark:border-pink-800',
  },
  {
    type: 'tool',
    label: '内置工具',
    description: '筛选、去重、分组统计与列表关联',
    icon: Wrench,
    color: 'text-slate-500',
    bgColor: 'bg-slate-50 dark:bg-slate-900/20',
    borderColor: 'border-slate-200 dark:border-slate-800',
  },
];

export const NODE_TYPE_REGISTRY = NODE_TYPES;

export function getDefaultNodeConfig(type: string): Record<string, unknown> {
  switch (type) {
    case 'project_report': return {connection_id:''};
    case 'input': return { default_value: '' };
    case 'output': return { format: '{data}' };
    case 'llm': return { temperature: 0.7, max_tokens: 2048, user_prompt: '{input}' };
    case 'code': return { language: 'python', code: 'result = input' };
    case 'http': return { method: 'GET', url: '', query: '{}', headers: '{}', body: '' };
    case 'branch': return { condition: 'True' };
    case 'merge': return { strategy: 'combine' };
    case 'normalize': return { schema: {} };
    case 'tool': return { tool: 'calculator', tool_config: { expression: '1 + 1' } };
    case 'loop': return { items_field: 'items', operation: 'map_expression', expression: 'item', max_items: 100 };
    case 'sub_workflow': return { workflow_id: '' };
    default: return {};
  }
}

const GROUPS = [
  { title: '开始与结束', helper: '定义数据从哪里来、到哪里去', types: ['input', 'output'] },
  { title: '处理数据', helper: '让 AI、代码和接口完成任务', types: ['project_report', 'llm', 'code', 'http', 'tool'] },
  { title: '控制流程', helper: '决定路径并整理结果', types: ['branch', 'loop', 'merge', 'normalize', 'sub_workflow'] },
];

export default function NodePalette({ onAdd }: { onAdd?: (type: string, label: string) => void }) {
  const [codeReady, setCodeReady] = useState<boolean | null>(null);
  const [query, setQuery] = useState('');
  useEffect(() => {
    let active = true;
    const check = () => {
      const token = localStorage.getItem('token');
      fetch('/api/workflows/runtime/code', { headers: token ? { Authorization: `Bearer ${token}` } : {} })
        .then(response => response.ok ? response.json() : { enabled: false })
        .then(data => { if (active) setCodeReady(data.enabled === true); })
        .catch(() => { if (active) setCodeReady(false); });
    };
    check();
    const interval = window.setInterval(check, 15_000);
    return () => { active = false; window.clearInterval(interval); };
  }, []);
  const onDragStart = (
    event: DragEvent<HTMLButtonElement>,
    nodeType: NodeTypeInfo
  ) => {
    if (nodeType.type === 'code' && !codeReady) {
      event.preventDefault();
      return;
    }
    event.dataTransfer.setData('application/reactflow-type', nodeType.type);
    event.dataTransfer.setData('application/reactflow-label', nodeType.label);
    event.dataTransfer.effectAllowed = 'move';
  };

  return (
    <div className="h-full overflow-y-auto bg-slate-50/80 px-3 pb-5 pt-4 dark:bg-gray-950 scrollbar-thin">
      <div className="mb-5 rounded-2xl bg-gradient-to-br from-slate-900 to-blue-950 px-4 py-4 text-white shadow-sm dark:from-slate-800 dark:to-blue-950">
        <div className="mb-1.5 flex items-center gap-2 text-xs font-bold tracking-wide text-blue-200">
          <Sparkles className="h-3.5 w-3.5" /> 可视化构建
        </div>
        <p className="text-sm font-semibold">搭建你的工作流</p>
        <p className="mt-1 text-[11px] leading-relaxed text-slate-300">拖入画布，或点击卡片快速添加。</p>
      </div>
      <label className="mb-5 flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-slate-400 shadow-sm dark:border-gray-700 dark:bg-gray-850">
        <Search className="h-4 w-4 shrink-0" />
        <input className="w-full bg-transparent text-xs text-slate-800 outline-none placeholder:text-slate-400 dark:text-white" value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索节点或用途" aria-label="搜索节点" />
      </label>
      {GROUPS.map(group => {
        const items = NODE_TYPES.filter(nodeType => group.types.includes(nodeType.type) && `${nodeType.label} ${nodeType.type} ${nodeType.description}`.toLowerCase().includes(query.trim().toLowerCase()));
        return items.length ? <section key={group.title} className="mb-5" aria-label={group.title}>
        <div className="mb-2 px-1">
          <h3 className="text-xs font-bold tracking-wide text-slate-800 dark:text-slate-100">{group.title}</h3>
          <p className="mt-0.5 text-[10px] text-slate-500 dark:text-slate-400">{group.helper}</p>
        </div>
        <div className="space-y-2">
        {items.map((nodeType) => {
        const codeUnavailable = nodeType.type === 'code' && codeReady !== true;
        const disabled = codeUnavailable;
        return (
        <button
          type="button"
          key={nodeType.type}
          draggable={!disabled}
          disabled={disabled}
          aria-label={`${nodeType.label}：${nodeType.description}${disabled ? '，暂不可用' : ''}`}
          onDragStart={(e) => onDragStart(e, nodeType)}
          onClick={() => onAdd?.(nodeType.type, nodeType.label)}
          className={`group flex w-full items-center gap-2.5 rounded-xl border border-slate-200 bg-white px-2.5 py-2.5 text-left shadow-sm transition-all duration-150 dark:border-gray-750 dark:bg-gray-850 ${nodeType.type === 'input' ? 'border-l-[3px] border-l-blue-500' : nodeType.type === 'output' ? 'border-l-[3px] border-l-rose-500' : ''} ${disabled ? 'cursor-not-allowed opacity-55' : 'cursor-grab hover:-translate-y-0.5 hover:shadow-md hover:border-blue-300 active:cursor-grabbing'}`}
        >
          <div
            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-xl ${nodeType.bgColor}`}
          >
            <nodeType.icon className={`h-5 w-5 ${nodeType.color}`} strokeWidth={2.1} />
          </div>
          <div className="min-w-0 flex-1">
            <p className="truncate text-xs font-bold text-slate-900 dark:text-white">
              {nodeType.label}
            </p>
            <p className="mt-0.5 truncate text-[10px] text-slate-500 dark:text-slate-400">
              {codeUnavailable ? codeReady === null ? '正在检查 Docker…' : '请启动 Docker 运行器' : nodeType.description}
            </p>
          </div>
          {disabled ? <span className="shrink-0 rounded-md bg-slate-100 px-1.5 py-0.5 text-[9px] font-semibold text-slate-500 dark:bg-gray-700 dark:text-gray-300">未就绪</span> : <span className="shrink-0 text-slate-300 group-hover:text-blue-500"><GripVertical className="h-3.5 w-3.5 group-hover:hidden" /><Plus className="hidden h-3.5 w-3.5 group-hover:block" /></span>}
        </button>
      ); })}
      </div>
      </section> : null; })}
      {query && !NODE_TYPES.some(nodeType => `${nodeType.label} ${nodeType.type} ${nodeType.description}`.toLowerCase().includes(query.trim().toLowerCase())) && <p className="px-2 text-xs text-slate-500">没有找到相关节点</p>}
    </div>
  );
}
