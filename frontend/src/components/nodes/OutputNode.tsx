import { memo } from 'react';
import { Handle, Position, type NodeProps } from 'reactflow';
import { Check, FileOutput } from 'lucide-react';
import type { PipelineNodeData } from '@/stores/workflowStore';

function OutputNode({ data, selected }: NodeProps<PipelineNodeData>) {
  const format = data.config?.format;
  const hasFormat = typeof format === 'string' && format.trim().length > 0;

  return (
    <div className={`react-flow__node-pipeline w-[240px] !border-rose-300 dark:!border-rose-700 bg-white dark:bg-gray-850 ${selected ? 'selected' : ''}`}>
      <Handle type="target" position={Position.Top} id="input" className="!h-3.5 !w-3.5 !bg-rose-500" />
      <div className="relative overflow-hidden bg-gradient-to-br from-rose-600 via-pink-500 to-orange-400 px-4 py-3.5 text-white">
        <div className="absolute -right-5 -top-8 h-24 w-24 rounded-full border border-white/20" />
        <div className="absolute right-2 -bottom-8 h-20 w-20 rounded-full bg-white/10" />
        <div className="relative flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-white/30 bg-white/20 shadow-sm">
            <FileOutput className="h-5 w-5" strokeWidth={2.2} />
          </div>
          <div className="min-w-0 flex-1">
            <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-rose-100">FINISH · OUTPUT</div>
            <div className="truncate text-sm font-bold">{data.label || '输出'}</div>
          </div>
        </div>
      </div>
      <div className="px-4 py-3.5">
        <p className="text-xs font-medium text-gray-700 dark:text-gray-200">汇总并呈现最终结果</p>
        <p className="mt-1 truncate text-[11px] text-gray-500 dark:text-gray-400">
          {hasFormat ? `格式：${format}` : '接收上一步数据，生成运行结果'}
        </p>
        <div className="mt-3 flex items-center justify-between border-t border-gray-100 pt-2.5 text-[10px] font-semibold text-rose-600 dark:border-gray-700 dark:text-rose-400">
          <span>工作流终点</span>
          <span className="flex items-center gap-1"><Check className="h-3 w-3" /> 结果就绪</span>
        </div>
      </div>
    </div>
  );
}

export default memo(OutputNode);
