import RuntimeWorkbench from '@/components/RuntimeWorkbench';
import { useState, useCallback, useEffect, useRef, type DragEvent } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import ReactFlow, {
  Background,
  Controls,
  MiniMap,
  addEdge,
  applyNodeChanges,
  applyEdgeChanges,
  useNodesState,
  useEdgesState,
  type Node,
  type Edge,
  type Connection,
  type NodeChange,
  type EdgeChange,
  type ReactFlowInstance,
  BackgroundVariant,
  MarkerType,
  Panel,
} from 'reactflow';
import 'reactflow/dist/style.css';
import {
  Save,
  Play,
  Upload,
  Clock,
  Redo2,
  Settings,
  Activity,
  Home,
  ChevronRight,
  Loader2,
  Sparkles,
  LayoutGrid,
  Menu,
  X,
} from 'lucide-react';
import { useWorkflowStore, type PipelineNodeData } from '@/stores/workflowStore';
import { useEditorStore } from '@/stores/editorStore';
import { useToastStore } from '@/components/Toast';
import { workflowApi, getRunWebSocketUrl } from '@/api/client';
import { nodeTypes } from '@/components/nodes';
import NodePalette, { getDefaultNodeConfig } from '@/components/NodePalette';
import NodeConfigPanel from '@/components/panels/NodeConfigPanel';
import ExecutionLogPanel from '@/components/panels/ExecutionLogPanel';
import TemplatePanel from '@/components/panels/TemplatePanel';
import { useWebSocket } from '@/hooks/useWebSocket';
import type { WorkflowVersion, WebSocketMessage, WorkflowPreflight } from '@/types';
import { parseRunInput } from '@/utils/runInput';

type LocalDraft = {
  savedAt: number;
  nodes: Node<PipelineNodeData>[];
  edges: Edge[];
  workflowName: string;
  workflowDescription: string;
};
const draftKey = (id: string) => `pipeflow:editor-draft:${id}`;

export default function WorkflowEditorPage() {
  const { id: workflowId } = useParams<{ id?: string }>();
  const navigate = useNavigate();

  const {
    nodes,
    edges,
    setNodes,
    setEdges,
    addNode,
    removeNode,
    selectedNode,
    setSelectedNode,
    workflowName,
    setWorkflowName,
    workflowDescription,
    isDirty,
    loadWorkflow,
    saveWorkflow,
  } = useWorkflowStore();

  const {
    activePanel,
    runStatus,
    currentRunId,
    setActivePanel,
    togglePanel,
    addLog,
    setRunStatus,
    setCurrentRunId,
    updateSnapshot,
    setProgress,
    clearLogs,
    resetRun,
  } = useEditorStore();

  const addToast = useToastStore((s) => s.addToast);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [versions, setVersions] = useState<WorkflowVersion[]>([]);
  const [historyBusy, setHistoryBusy] = useState(false);
  const [editingName, setEditingName] = useState(false);
  const [runDialogOpen, setRunDialogOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [runInput, setRunInput] = useState('');
  const [maxModelRequests, setMaxModelRequests] = useState('12');
  const [checking, setChecking] = useState(false);
  const [preflight, setPreflight] = useState<WorkflowPreflight | null>(null);
  const [inspectedEdgeId, setInspectedEdgeId] = useState<string | null>(null);
  const snapshots = useEditorStore(state => state.snapshots);
  const inspectedEdge = edges.find(edge => edge.id === inspectedEdgeId);
  const sourceSnapshot = snapshots.find(snapshot => snapshot.node_id === inspectedEdge?.source);
  const targetSnapshot = snapshots.find(snapshot => snapshot.node_id === inspectedEdge?.target);
  useEffect(() => { setInspectedEdgeId(null); }, [workflowId]);
  useEffect(() => { setPreflight(null); }, [nodes, edges, runInput, workflowId]);
  const [replayVersion, setReplayVersion] = useState<number | null>(null);
  const inputExample = nodes.find(node => node.data.nodeType === 'input')?.data.config.default_value;
  const exampleText = typeof inputExample === 'string' ? inputExample : '';
  useEffect(() => { setRunInput(''); }, [workflowId]);
  const [recoveryDraft, setRecoveryDraft] = useState<LocalDraft | null>(null);
  const reactFlowWrapper = useRef<HTMLDivElement>(null);
  const reactFlowInstance = useRef<ReactFlowInstance | null>(null);
  const wsRef = useRef<ReturnType<typeof useWebSocket> | null>(null);

  useEffect(() => {
    const wrapper = reactFlowWrapper.current;
    if (!wrapper || !workflowId || nodes.length === 0) return;
    let timer: ReturnType<typeof setTimeout>;
    const observer = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        reactFlowInstance.current?.fitView({ padding: 0.15, maxZoom: 1, duration: 150 });
      }, 150);
    });
    observer.observe(wrapper);
    return () => { observer.disconnect(); clearTimeout(timer); };
  }, [workflowId, nodes.length]);

  const { connect, disconnect, send } = useWebSocket({
    onMessage: (data: WebSocketMessage) => {
      switch (data.type) {
        case 'log':
          if (data.message && data.timestamp) {
            addLog({
              nodeId: data.node_id || '',
              message: data.message,
              timestamp: data.timestamp,
              level: 'info',
            });
          }
          break;
        case 'snapshot':
          if (data.snapshot) {
            updateSnapshot(data.snapshot);
          }
          break;
        case 'metrics':
          if (data.metrics) {
            setProgress(data.metrics.total_nodes, data.metrics.completed_nodes);
          }
          break;
        case 'status':
          if (data.status === 'completed') {
            // The polling request loads final persisted snapshots before finishing.
            addLog({
              nodeId: '',
              message: '工作流执行完成',
              timestamp: new Date().toISOString(),
              level: 'success',
            });
            disconnect();
          } else if (data.status === 'failed') {
            // The polling request loads final persisted snapshots before finishing.
            addLog({
              nodeId: '',
              message: data.error || '工作流执行失败',
              timestamp: new Date().toISOString(),
              level: 'error',
            });
            disconnect();
          }
          break;
        case 'error':
          addLog({
            nodeId: data.node_id || '',
            message: data.error || 'Unknown error',
            timestamp: new Date().toISOString(),
            level: 'error',
          });
          break;
        case 'done':
          disconnect();
          break;
      }
    },
  });

  useEffect(() => {
    wsRef.current = { connect, disconnect, send };
  }, [connect, disconnect, send]);

  useEffect(() => {
    if (!workflowId) return;
    return useWorkflowStore.subscribe(state => {
      if (state.workflowId !== workflowId || !state.isDirty) return;
      const draft: LocalDraft = {
        savedAt: Date.now(), nodes: state.nodes, edges: state.edges,
        workflowName: state.workflowName, workflowDescription: state.workflowDescription,
      };
      try { sessionStorage.setItem(draftKey(workflowId), JSON.stringify(draft)); } catch { /* Storage unavailable. */ }
    });
  }, [workflowId]);

  useEffect(() => {
    resetRun();
    disconnect();
    setRunDialogOpen(false);
    setRunInput('');
    setReplayVersion(null);
    setRecoveryDraft(null);
    if (!workflowId) {
      useWorkflowStore.setState({ nodes: [], edges: [], workflowId: null, workflowName: 'Untitled Workflow', workflowDescription: '', selectedNode: null, isDirty: false });
      resetRun();
    } else {
      setLoading(true);
      workflowApi
        .get(workflowId)
        .then((res) => {
          loadWorkflow(res.data);
          try {
            const raw = sessionStorage.getItem(draftKey(workflowId));
            if (raw) {
              const draft = JSON.parse(raw) as LocalDraft;
              if (Array.isArray(draft.nodes) && Array.isArray(draft.edges) && draft.savedAt > Date.parse(res.data.updated_at)) setRecoveryDraft(draft);
            }
          } catch { /* An invalid or unavailable local draft must not block the saved workflow. */ }
        })
        .catch((err) => {
          addToast('error', err instanceof Error ? err.message : '加载工作流失败');
          navigate('/workflows');
        })
        .finally(() => setLoading(false));
    }
  }, [workflowId]);

  useEffect(() => {
    if (!workflowId || !currentRunId || runStatus !== 'running') return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    const poll = async () => {
      try {
        const { data } = await workflowApi.getRun(workflowId, currentRunId);
        if (cancelled) return;
        failures = 0;
        data.snapshots.forEach(updateSnapshot);
        setProgress(data.metrics.total_nodes, data.metrics.completed_nodes);
        if (data.status === 'completed' || data.status === 'failed' || data.status === 'paused' || data.status === 'cancelled') {
          setRunStatus(data.status);
          wsRef.current?.disconnect();
          return;
        }
      } catch (err) {
        if (cancelled) return;
        if (++failures >= 10) {
          setRunStatus('idle');
          wsRef.current?.disconnect();
          addToast('error', '无法读取运行状态，请检查连接；后台任务可能仍在运行');
          return;
        }
      }
      if (!cancelled) timer = setTimeout(poll, 1000);
    };
    poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [workflowId, currentRunId, runStatus]);

  const onConnect = useCallback(
    (connection: Connection) => {
      setEdges(
        addEdge(
          {
            ...connection,
            animated: true,
            style: { stroke: '#6b7280', strokeWidth: 2 },
            markerEnd: { type: MarkerType.ArrowClosed, color: '#6b7280' },
          },
          edges
        )
      );
    },
    [setEdges, edges]
  );

  const onDragOver = useCallback((event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
  }, []);

  const onDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault();

      if (!reactFlowInstance.current) return;

      const type = event.dataTransfer.getData('application/reactflow-type');
      const label = event.dataTransfer.getData('application/reactflow-label');

      if (!type) return;

      const point = reactFlowInstance.current.screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });
      const position = { x: point.x - 100, y: point.y - 30 };

      const newNode: Node<PipelineNodeData> = {
        id: `${type}_${Date.now()}`,
        type,
        selected: true,
        position,
        data: {
          label: label || type,
          nodeType: type,
          config: getDefaultNodeConfig(type),
        },
      };

      addNode(newNode);
      setSelectedNode(newNode.id);
      setActivePanel('node-config');
      window.setTimeout(() => setSelectedNode(newNode.id), 50);
      addToast('info', `已添加节点: ${label || type}`);
    },
    [addNode, addToast, setSelectedNode, setActivePanel]
  );

  const quickAddNode = useCallback((type: string, label: string) => {
    const instance = reactFlowInstance.current;
    const bounds = reactFlowWrapper.current?.getBoundingClientRect();
    if (!instance || !bounds) return;
    const point = instance.screenToFlowPosition({ x: bounds.left + bounds.width / 2, y: bounds.top + bounds.height / 2 });
    const existing = useWorkflowStore.getState().nodes;
    const origin = { x: point.x - 120, y: point.y - 90 };
    let position = origin;
    for (let ring = 0; ring < 8; ring++) {
      const candidates = ring === 0 ? [origin] : [
        { x: origin.x + ring * 290, y: origin.y },
        { x: origin.x - ring * 290, y: origin.y },
        { x: origin.x, y: origin.y + ring * 230 },
        { x: origin.x, y: origin.y - ring * 230 },
      ];
      const free = candidates.find(candidate => existing.every(node => Math.abs(candidate.x - node.position.x) >= 265 || Math.abs(candidate.y - node.position.y) >= 205));
      if (free) { position = free; break; }
    }
    const node: Node<PipelineNodeData> = {
      id: `${type}_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      type,
      selected: true,
      position,
      data: { label, nodeType: type, config: getDefaultNodeConfig(type) },
    };
    addNode(node);
    setPaletteOpen(false);
    setSelectedNode(node.id);
    setActivePanel('node-config');
    window.setTimeout(() => setSelectedNode(node.id), 50);
    addToast('info', `已添加 ${label}，请在右侧完善配置`);
  }, [addNode, setSelectedNode, setActivePanel, addToast]);

  const arrangeNodes = () => {
    const currentNodes = useWorkflowStore.getState().nodes;
    const currentEdges = useWorkflowStore.getState().edges;
    if (!currentNodes.length) return;
    const incoming = new Map(currentNodes.map(node => [node.id, 0]));
    const children = new Map(currentNodes.map(node => [node.id, [] as string[]]));
    const levels = new Map(currentNodes.map(node => [node.id, 0]));
    currentEdges.forEach(edge => {
      if (!incoming.has(edge.source) || !incoming.has(edge.target)) return;
      incoming.set(edge.target, (incoming.get(edge.target) || 0) + 1);
      children.get(edge.source)?.push(edge.target);
    });
    const queue = currentNodes.filter(node => incoming.get(node.id) === 0).map(node => node.id);
    for (let index = 0; index < queue.length; index++) {
      const id = queue[index];
      for (const child of children.get(id) || []) {
        levels.set(child, Math.max(levels.get(child) || 0, (levels.get(id) || 0) + 1));
        incoming.set(child, (incoming.get(child) || 0) - 1);
        if (incoming.get(child) === 0) queue.push(child);
      }
    }
    const groups = new Map<number, Node<PipelineNodeData>[]>();
    currentNodes.forEach(node => {
      const level = levels.get(node.id) || 0;
      groups.set(level, [...(groups.get(level) || []), node]);
    });
    const positions = new Map<string, { x: number; y: number }>();
    groups.forEach((group, level) => {
      group.sort((a, b) => a.position.x - b.position.x);
      group.forEach((node, index) => positions.set(node.id, { x: (index - (group.length - 1) / 2) * 300, y: level * 260 }));
    });
    setNodes(currentNodes.map(node => ({ ...node, position: positions.get(node.id) || node.position })));
    window.setTimeout(() => reactFlowInstance.current?.fitView({ padding: 0.2, maxZoom: 1, duration: 350 }), 50);
    addToast('success', '已整理布局，保存工作流后会保留新位置');
  };

  const onSelectionChange = useCallback(
    ({ nodes: selected }: { nodes: Node[] }) => {
      if (selected.length === 1) {
        setSelectedNode(selected[0].id);
        if (activePanel === 'logs') {
          setActivePanel('node-config');
        }
      } else {
        setSelectedNode(null);
      }
    },
    [setSelectedNode, setActivePanel, activePanel]
  );

  const onNodesDelete = useCallback(
    (deleted: Node[]) => {
    },
    []
  );

  const onKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if ((event.target as HTMLElement).closest('input, textarea, [contenteditable="true"]')) return;
      if (event.key === 'Delete' || event.key === 'Backspace') {
        if (selectedNode) {
          removeNode(selectedNode);
          addToast('info', '节点已删除');
        }
      }
    },
    [selectedNode, removeNode, addToast]
  );

  const handleSave = async () => {
    setSaving(true);
    try {
      if (!workflowId) {
        const result = await workflowApi.create({
          name: workflowName, description: workflowDescription,
          ...useWorkflowStore.getState().getApiFormat(),
        });
        loadWorkflow(result.data);
        navigate(`/editor/${result.data.id}`, { replace: true });
      } else {
        await saveWorkflow();
        sessionStorage.removeItem(draftKey(workflowId));
      }
      addToast('success', '工作流已保存');
    } catch (err) {
      addToast('error', err instanceof Error ? err.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const checkDraft = async (inputText: string): Promise<boolean> => {
    if (!workflowId || checking) return false;
    setChecking(true); setPreflight(null);
    try {
      const draft = useWorkflowStore.getState().getApiFormat();
      const result = await workflowApi.preflight(workflowId, { ...draft, input_data: parseRunInput(inputText) });
      setPreflight(result);
      return result.ready;
    } catch (err) {
      addToast('error', err instanceof Error ? err.message : '检查失败');
      return false;
    } finally { setChecking(false); }
  };

  const handleRun = async (inputText: string) => {
    const requestLimit = Number(maxModelRequests);
    if (!Number.isInteger(requestLimit) || requestLimit < 1 || requestLimit > 100) {
      addToast('error', '模型请求上限须为1至100的整数'); return;
    }
    if (!workflowId) {
      addToast('error', '请先保存工作流');
      return;
    }

    if (!await checkDraft(inputText)) return;
    setRunDialogOpen(false);
    try {
      setCurrentRunId(null);
      clearLogs();
      setRunStatus('running');
      if (useWorkflowStore.getState().isDirty) {
        await saveWorkflow();
        sessionStorage.removeItem(draftKey(workflowId));
      }
      setActivePanel('logs');

      addLog({
        nodeId: '',
        message: '正在启动工作流...',
        timestamp: new Date().toISOString(),
        level: 'info',
      });

      const inputData = parseRunInput(inputText);
      const res = await workflowApi.execute(workflowId, inputData, requestLimit);
      const runId = res.data.run_id;
      setCurrentRunId(runId);

      const wsUrl = getRunWebSocketUrl(runId);
      connect(wsUrl);
    } catch (err) {
      setRunStatus('failed');
      addLog({
        nodeId: '',
        message: `启动失败: ${err instanceof Error ? err.message : '未知错误'}`,
        timestamp: new Date().toISOString(),
        level: 'error',
      });
      addToast('error', err instanceof Error ? err.message : '执行失败');
    }
  };

  const handlePublish = async () => {
    if (!workflowId) {
      addToast('error', '请先保存工作流');
      return;
    }
    const apiPath = prompt('请输入发布路径，例如 my-workflow（修改内容后需要重新发布）');
    if (apiPath === null) return;
    try {
      await saveWorkflow();
      sessionStorage.removeItem(draftKey(workflowId));
      const { data } = await workflowApi.publish(workflowId, { api_path: apiPath.trim() });
      addToast('success', `已发布：/api/published/${data.api_path}（调用时需要登录令牌）`);
    } catch (err) {
      addToast('error', err instanceof Error ? err.message : '发布失败');
    }
  };

  const showHistory = async () => {
    if (!workflowId) { addToast('info', '请先保存工作流'); return; }
    setHistoryBusy(true);
    setActivePanel('history');
    try { setVersions((await workflowApi.getVersions(workflowId)).data); }
    catch (err) { addToast('error', err instanceof Error ? err.message : '读取历史失败'); }
    finally { setHistoryBusy(false); }
  };

  const restoreVersion = async (version: number) => {
    if (!workflowId || !confirm('恢复后会生成新版本并取消发布，当前未保存的修改将被替换。继续吗？')) return;
    setHistoryBusy(true);
    try {
      const { data } = await workflowApi.rollback(workflowId, version);
      loadWorkflow(data);
      setVersions((await workflowApi.getVersions(workflowId)).data);
      addToast('success', `已恢复为新版本 v${data.version}，如需接口调用请重新发布`);
    } catch (err) { addToast('error', err instanceof Error ? err.message : '恢复失败'); }
    finally { setHistoryBusy(false); }
  };

  return (
    <div className="flex h-dvh min-w-0 flex-col overflow-hidden relative" onKeyDown={onKeyDown} tabIndex={-1}>
      <div className="z-10 flex min-w-0 flex-col gap-2 border-b border-gray-200 bg-white px-3 py-2 dark:border-gray-800 dark:bg-gray-900 lg:flex-row lg:items-center lg:justify-between lg:px-4">
        <div className="flex min-w-0 items-center gap-2 lg:flex-1">
          <button
            onClick={() => navigate('/')}
            className="p-1.5 rounded-xl hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
            title="返回首页"
          >
            <Home className="w-4 h-4 text-gray-400" />
          </button>
          <ChevronRight className="w-4 h-4 text-gray-300 dark:text-gray-600" />

          {editingName ? (
            <input
              type="text"
              className="input-field py-1 px-2 text-sm w-48"
              value={workflowName}
              onChange={(e) => setWorkflowName(e.target.value)}
              onBlur={() => setEditingName(false)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') setEditingName(false);
              }}
              autoFocus
            />
          ) : (
            <h2
              className="min-w-0 truncate text-sm font-semibold text-gray-900 dark:text-white cursor-pointer hover:text-primary-500 transition-colors"
              onClick={() => setEditingName(true)}
            >
              {workflowName}
              {isDirty && (
                <span className="ml-2 text-[10px] text-amber-500 font-normal">● 未保存</span>
              )}
            </h2>
          )}
        </div>

        <div className="flex w-full min-w-0 items-center gap-1.5 overflow-x-auto whitespace-nowrap lg:w-auto lg:shrink-0">
          <button type="button" onClick={() => setPaletteOpen(value => !value)} className="btn-ghost shrink-0 px-2 text-xs lg:hidden" aria-label={paletteOpen ? '关闭节点库' : '打开节点库'} title={paletteOpen ? '关闭节点库' : '打开节点库'}>
            {paletteOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />} 节点
          </button>
          <button
            onClick={() => togglePanel('templates')}
            className={`btn-ghost shrink-0 text-xs py-1.5 ${activePanel === 'templates' ? 'bg-gray-100 dark:bg-gray-800' : ''}`}
            title="模板"
          >
            <Sparkles className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">模板</span>
          </button>

          <button onClick={arrangeNodes} className="btn-ghost shrink-0 text-xs py-1.5" title="整理节点布局，避免互相遮挡"><LayoutGrid className="w-3.5 h-3.5" /><span className="hidden sm:inline">整理布局</span></button>

          <div className="w-px h-5 bg-gray-200 dark:bg-gray-700 mx-1" />

          <button onClick={handleSave} disabled={saving} className="btn-ghost text-xs py-1.5" title="保存">
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
            保存
          </button>

          <button
            onClick={() => {
              if (!workflowId) { addToast('error', '请先保存工作流'); return; }
              if (!runInput.trim() && exampleText.trim()) setRunInput(exampleText);
              setReplayVersion(null);
              setRunDialogOpen(true);
            }}
            disabled={runStatus === 'running'}
            className="btn-primary text-xs py-1.5"
          >
            {runStatus === 'running' ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Play className="w-3.5 h-3.5" />
            )}
            运行
          </button>

          <button onClick={handlePublish} disabled={saving || runStatus === 'running'} className="btn-secondary text-xs py-1.5" title="发布">
            <Upload className="w-3.5 h-3.5" />
            发布
          </button>

          <div className="w-px h-5 bg-gray-200 dark:bg-gray-700 mx-1" />

          <button onClick={showHistory} disabled={historyBusy} className="btn-ghost text-xs py-1.5" title="版本历史">
            <Clock className="w-3.5 h-3.5" /> 版本历史
          </button>

          <div className="w-px h-5 bg-gray-200 dark:bg-gray-700 mx-1" />

          <button
            onClick={() => togglePanel('node-config')}
            className={`btn-ghost text-xs py-1.5 ${activePanel === 'node-config' ? 'bg-gray-100 dark:bg-gray-800' : ''}`}
            title="节点配置"
          >
            <Settings className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={() => togglePanel('logs')}
            className={`btn-ghost text-xs py-1.5 ${activePanel === 'logs' ? 'bg-gray-100 dark:bg-gray-800' : ''}`}
            title="执行日志"
          >
            <Activity className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {recoveryDraft && <div role="alert" className="flex items-center justify-between gap-3 border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100">
        <span>发现这个标签页上次未保存的画布草稿。要恢复吗？</span>
        <div className="flex shrink-0 gap-2">
          <button className="rounded-lg bg-amber-600 px-2.5 py-1 font-semibold text-white" onClick={() => {
            useWorkflowStore.setState({ nodes: recoveryDraft.nodes, edges: recoveryDraft.edges, workflowName: recoveryDraft.workflowName, workflowDescription: recoveryDraft.workflowDescription, selectedNode: null, isDirty: true });
            setRecoveryDraft(null);
          }}>恢复草稿</button>
          <button className="rounded-lg border border-amber-300 px-2.5 py-1" onClick={() => { sessionStorage.removeItem(draftKey(workflowId!)); setRecoveryDraft(null); }}>忽略</button>
        </div>
      </div>}

      {workflowId && <RuntimeWorkbench workflowId={workflowId} nodeId={selectedNode ?? undefined} />}
      <div className="relative flex min-h-0 min-w-0 flex-1 overflow-hidden">
        {paletteOpen && <button type="button" className="absolute inset-0 z-10 bg-slate-900/20 lg:hidden" onClick={() => setPaletteOpen(false)} aria-label="关闭节点库" />}
        <div className={`${paletteOpen ? 'absolute inset-y-0 left-0 z-20 shadow-xl' : 'hidden'} w-[240px] flex-shrink-0 overflow-hidden border-r border-gray-200 bg-gray-50 dark:border-gray-800 dark:bg-gray-950 lg:static lg:block lg:shadow-none`}>
          <NodePalette onAdd={quickAddNode} />
        </div>

        <div
          ref={reactFlowWrapper}
          className="relative min-w-0 flex-1"
          onDragOver={onDragOver}
          onDrop={onDrop}
        >
          {loading ? (
            <div className="flex items-center justify-center h-full">
              <div className="text-center">
                <Loader2 className="w-10 h-10 text-primary-500 animate-spin mx-auto mb-3" />
                <p className="text-sm text-gray-500 dark:text-gray-400">加载工作流...</p>
              </div>
            </div>
          ) : (
            <ReactFlow
              onInit={(instance) => { reactFlowInstance.current = instance; }}
              nodes={nodes}
              edges={edges}
              onNodesChange={(changes: NodeChange[]) => setNodes(
                applyNodeChanges(changes, nodes),
                changes.some(change => change.type !== 'dimensions' && change.type !== 'select')
              )}
              onEdgesChange={(changes: EdgeChange[]) => setEdges(
                applyEdgeChanges(changes, edges),
                changes.some(change => change.type !== 'select')
              )}
              onConnect={onConnect}
              onEdgeDoubleClick={(_, edge) => setInspectedEdgeId(edge.id)}
              onSelectionChange={onSelectionChange}
              onNodesDelete={onNodesDelete}
              nodeTypes={nodeTypes}
              fitView={Boolean(workflowId && nodes.length > 0)}
              fitViewOptions={{ maxZoom: 1, padding: 0.15 }}
              minZoom={0.1}
              defaultViewport={{ x: 0, y: 0, zoom: 1 }}
              deleteKeyCode={['Delete', 'Backspace']}
              multiSelectionKeyCode="Shift"
              snapToGrid
              snapGrid={[16, 16]}
              defaultEdgeOptions={{
                animated: true,
                style: { stroke: '#6b7280', strokeWidth: 2 },
                markerEnd: { type: MarkerType.ArrowClosed, color: '#6b7280' },
              }}
            >
              <Background
                variant={BackgroundVariant.Dots}
                gap={20}
                size={1}
                color="#cbd5e1"
                className="dark:opacity-30"
              />
              <Controls
                className="!rounded-2xl !overflow-hidden !shadow-lg"
                showInteractive={false}
              />
              <MiniMap
                className="!hidden lg:!block !rounded-2xl !overflow-hidden"
                nodeStrokeColor="#6b7280"
                maskColor="rgba(0,0,0,0.1)"
                pannable
                zoomable
              />
              <Panel position="bottom-center" className="mb-4">
                <div className="flex items-center gap-2 px-3 py-1.5 rounded-2xl bg-white/90 dark:bg-gray-850/90 backdrop-blur-sm border border-gray-200 dark:border-gray-700 shadow-sm text-xs text-gray-500 dark:text-gray-400">
                  <span>{nodes.length} 节点</span>
                  <span>·</span>
                  <span>{edges.length} 连线</span>
                  <span>·</span>
                  <span className="hidden sm:inline">双击连线查看运行数据</span>
                </div>
              </Panel>
            </ReactFlow>
          )}
        </div>

        <div className={`${activePanel ? 'absolute inset-y-0 right-0 z-30 w-[min(340px,100vw)] shadow-2xl lg:static lg:z-auto lg:w-[340px] lg:shadow-none' : 'hidden'} flex-shrink-0 overflow-hidden border-l border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900`}>
          {activePanel === 'history' && <div className="p-4 h-full overflow-y-auto">
            <h3 className="font-semibold mb-2">版本历史</h3>
            <p className="text-xs text-gray-500 mb-4">仅显示已保存快照；修复前缺失的历史无法恢复。恢复会取消发布。</p>
            {historyBusy && <p role="status">处理中...</p>}
            {versions.map((v, index) => <div key={v.version} className="border rounded-xl p-3 mb-3">
              <div className="font-medium">v{v.version} · {v.name}{index === 0 ? '（当前）' : ''}</div>
              <div className="text-xs text-gray-500">{v.nodes.length} 节点 · {v.edges.length} 连线</div>
              <button disabled={historyBusy || runStatus === 'running' || index === 0} onClick={() => restoreVersion(v.version)} className="btn-secondary mt-2 text-xs">恢复此版本</button>
            </div>)}
          </div>}
          {activePanel === 'node-config'  && <NodeConfigPanel />}
          {activePanel === 'logs' && <ExecutionLogPanel canReplay={runStatus !== 'running'} onReplay={(inputText, run) => {
            setRunInput(inputText);
            setReplayVersion(run.version);
            setRunDialogOpen(true);
          }} />}
          {activePanel === 'templates' && <TemplatePanel onImport={(id) => navigate(`/editor/${id}`)} />}
        </div>
      </div>
      {inspectedEdge && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" onKeyDown={event => { event.stopPropagation(); if (event.key === 'Escape') setInspectedEdgeId(null); }}>
        <section role="dialog" aria-modal="true" aria-label="查看连线数据" className="w-full max-w-3xl max-h-[85dvh] overflow-auto rounded-xl bg-white dark:bg-gray-900 p-5 shadow-xl space-y-3">
          <div className="flex items-center justify-between gap-3"><h3 className="font-semibold">连线数据：{nodes.find(node => node.id === inspectedEdge.source)?.data.label} → {nodes.find(node => node.id === inspectedEdge.target)?.data.label}</h3><button type="button" autoFocus className="btn-ghost" onClick={() => setInspectedEdgeId(null)} aria-label="关闭连线数据"><X className="w-4 h-4" /></button></div>
          <p className="text-xs text-gray-500">来自已载入的运行记录{currentRunId ? `（${currentRunId}）` : ''}。画布修改不会重新计算这些数据；下游可能合并多条输入并应用字段映射，请以实际输入为准。</p>
          {(inspectedEdge.sourceHandle || inspectedEdge.label) && <p className="text-xs text-gray-500">连线条件：{inspectedEdge.sourceHandle || inspectedEdge.label}。此处查看节点记录，不代表该分支一定经过此连线。</p>}
          <div className="grid md:grid-cols-2 gap-3">{([
            { name: '上游节点输出', snapshot: sourceSnapshot, value: sourceSnapshot?.output },
            { name: '下游节点实际输入', snapshot: targetSnapshot, value: targetSnapshot?.input },
          ]).map(item => <div key={item.name} className="rounded-lg border border-gray-200 dark:border-gray-700 p-3 min-w-0 space-y-2"><h4 className="text-sm font-medium">{item.name}</h4>
            <p className="text-xs text-gray-500">{item.snapshot ? `节点状态：${({ pending: '等待执行', running: '执行中', completed: '已完成', failed: '失败', skipped: '已跳过' })[item.snapshot.status]}` : '没有运行记录，请先运行或从执行日志载入历史记录。'}</p>
            {item.snapshot?.error && <p className="text-xs text-red-600 break-words">{item.snapshot.error}</p>}
            {item.value !== undefined && <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-gray-50 dark:bg-gray-950 p-2 text-xs">{JSON.stringify(item.value, null, 2)}</pre>}
          </div>)}</div>
        </section>
      </div>}
      {runDialogOpen && (
        <div role="presentation" className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4" onKeyDown={e => e.stopPropagation()}>
          <form role="dialog" aria-modal="true" aria-label="运行工作流" className="w-full max-w-lg rounded-xl bg-white dark:bg-gray-900 p-5 shadow-xl space-y-4" onSubmit={e => { e.preventDefault(); void handleRun(runInput); }}>
            <h3 className="text-lg font-semibold">运行工作流</h3>
            {replayVersion !== null && <p className="text-xs text-amber-700 dark:text-amber-300">已载入 v{replayVersion} 的历史输入。请检查后运行；本次使用当前画布内容，未保存的修改会先保存。</p>}
            <label className="block text-sm">输入内容
              <textarea autoFocus className="input-field mt-2 min-h-32 resize-y" disabled={checking} value={runInput} maxLength={10000} onChange={e => setRunInput(e.target.value)} placeholder="例如：请帮我总结这段内容……" />
            </label>
            <p className="text-xs text-gray-500">可输入普通文本，或 JSON 对象（例如 {`{"a":2,"b":3}`}）供节点读取；固定任务也可以留空。</p>
            <label className="flex items-center gap-3 text-sm">本次模型请求上限<input aria-label="本次模型请求上限" className="input-field w-24" type="number" min={1} max={100} step={1} disabled={checking} value={maxModelRequests} onChange={event => setMaxModelRequests(event.target.value)} /></label>
            <p className="text-xs text-gray-500">主流程、子流程和循环共用上限。请求发送前保留一次额度，失败也保留计数；达到上限后停止后续请求。此计数不等于服务商账单。</p>
            {exampleText.trim() && <button type="button" disabled={checking} className="text-xs text-primary-600 hover:underline" onClick={() => setRunInput(exampleText)}>恢复示例输入</button>}
            {preflight && <div className="max-h-52 overflow-auto rounded-lg border border-gray-200 dark:border-gray-700 p-3 text-xs space-y-2" role="status">
              <p className={preflight.ready ? 'text-emerald-600' : 'text-red-600'}>{preflight.ready ? '基础检查通过' : '请先修复以下问题'}</p>
              <p className="text-gray-500">检查当前画布及可访问的子流程，不保存、不执行节点。动态输入、模型额度和实际执行数量仍需运行验证。</p>
              {preflight.issues.map((issue, index) => <div key={`${issue.code}-${index}`} className={issue.severity === 'error' ? 'text-red-600' : 'text-amber-700 dark:text-amber-300'}>
                {issue.node_id && <button type="button" className="underline mr-1" onClick={() => { setRunDialogOpen(false); setSelectedNode(issue.node_id!); setActivePanel('node-config'); }}>{nodes.find(node => node.id === issue.node_id)?.data.label || issue.node_id}：</button>}{issue.message}
                {!!issue.subworkflow_path?.length && <p className="mt-1 text-gray-500">子流程路径：{issue.subworkflow_path.join(' → ')}</p>}
              </div>)}
              {preflight.execution_groups.length > 0 && <p className="text-gray-500">执行顺序：{preflight.execution_groups.map(group => group.map(id => nodes.find(node => node.id === id)?.data.label || id).join(' + ')).join(' → ')}。同组节点的实际并行由执行器决定。</p>}
            </div>}
            <div className="flex justify-end gap-2">
              <button type="button" className="btn-ghost" disabled={checking} onClick={() => setRunDialogOpen(false)}>取消</button>
              <button type="button" className="btn-secondary" disabled={checking} onClick={() => void checkDraft(runInput)}>只检查</button>
              <button type="submit" className="btn-primary" disabled={checking}>{checking ? '检查中…' : '检查并运行'}</button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
