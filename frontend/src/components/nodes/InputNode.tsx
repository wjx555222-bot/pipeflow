import { memo } from 'react';
import { Handle, Position, type NodeProps } from 'reactflow';
import { FileInput, MoveRight } from 'lucide-react';
import type { PipelineNodeData } from '@/stores/workflowStore';

function InputNode({ data, selected }: NodeProps<PipelineNodeData>) {
  const defaultValue = data.config?.default_value;
  const hasDefault = typeof defaultValue === 'string' && defaultValue.trim().length > 0;

  return (
    <div className={`react-flow__node-pipeline w-[240px] !border-blue-300 dark:!border-blue-700 bg-white dark:bg-gray-850 ${selected ? 'selected' : ''}`}>
      <div className="relative overflow-hidden bg-gradient-to-br from-blue-600 via-blue-500 to-cyan-500 px-4 py-3.5 text-white">
        <div className="absolute -right-5 -top-8 h-24 w-24 rounded-full border border-white/20" />
        <div className="absolute right-2 -bottom-8 h-20 w-20 rounded-full bg-white/10" />
        <div className="relative flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-white/30 bg-white/20 shadow-sm">
            <FileInput className="h-5 w-5" strokeWidth={2.2} />
          </div>
          <div className="min-w-0 flex-1">
            <div className="text-[10px] font-bold uppercase tracking-[0.16em] text-blue-100">01 · INPUT</div>
            <div className="truncate text-sm font-bold">{data.label || '输入'}</div>
          </div>
        </div>
      </div>
      <div className="px-4 py-3.5">
        <p className="text-xs font-medium text-gray-700 dark:text-gray-200">接收本次运行的内容</p>
        <p className="mt-1 truncate text-[11px] text-gray-500 dark:text-gray-400">
          {hasDefault ? `默认值：${defaultValue}` : '运行时输入文字或 JSON 数据'}
        </p>
        <div className="mt-3 flex items-center justify-between border-t border-gray-100 pt-2.5 text-[10px] font-semibold text-blue-600 dark:border-gray-700 dark:text-blue-400">
          <span>工作流起点</span>
          <span className="flex items-center gap-1">传递数据 <MoveRight className="h-3 w-3" /></span>
        </div>
      </div>
      <Handle type="source" position={Position.Bottom} id="output" className="!h-3.5 !w-3.5 !bg-blue-500" />
    </div>
  );
}

export default memo(InputNode);
