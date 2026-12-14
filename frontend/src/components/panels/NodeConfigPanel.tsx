import {ServiceConnectionSelect} from '../RuntimeWorkbench';
import { ConnectionSelect } from '../ModelConnections';
import { useState, useEffect } from 'react';
import { X, Save, Settings, Copy, Info, FileInput, FileOutput, Wrench, Plus, Trash2 } from 'lucide-react';
import { useWorkflowStore } from '@/stores/workflowStore';
import { useEditorStore } from '@/stores/editorStore';
import { useToastStore } from '@/components/Toast';
import { workflowApi } from '@/api/client';
import type { Workflow } from '@/types';



const LANGUAGE_OPTIONS = ['python'];

const HTTP_METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'];

export default function NodeConfigPanel() {
  const { nodes, edges, selectedNode, workflowId, updateNodeData, addNode, setSelectedNode } = useWorkflowStore();
  const { setActivePanel } = useEditorStore();
  const addToast = useToastStore(s => s.addToast);

  const node = nodes.find((n) => n.id === selectedNode);
  const upstream = new Set<string>();
  if (node) {
    const pending = edges.filter(edge => edge.target === node.id).map(edge => edge.source);
    while (pending.length) {
      const source = pending.pop()!;
      if (upstream.has(source)) continue;
      upstream.add(source);
      pending.push(...edges.filter(edge => edge.target === source).map(edge => edge.source));
    }
  }
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [label, setLabel] = useState('');
  const [mappingRows, setMappingRows] = useState<{ target: string; source: string }[]>([]);
  const [error, setError] = useState('');
  const [workflows, setWorkflows] = useState<Workflow[]>([]);

  useEffect(() => {
    if (node) {
      setConfig({ ...node.data.config });
      setLabel(node.data.label || '');
      setMappingRows(Object.entries(node.data.inputMapping || {}).map(([target, source]) => ({ target, source })));
      setError('');
    }
  }, [node]);

  useEffect(() => {
    if (node?.data.nodeType !== 'sub_workflow' && node?.data.nodeType !== 'loop') return;
    let active = true;
    workflowApi.list().then(result => { if (active) setWorkflows(result.data.filter(item => item.id !== workflowId)); })
      .catch(() => { if (active) setWorkflows([]); });
    return () => { active = false; };
  }, [node?.data.nodeType, workflowId]);

  if (!node) {
    return (
      <div className="flex flex-col items-center justify-center h-full text-gray-400 dark:text-gray-500 p-6">
        <Settings className="w-12 h-12 mb-3 opacity-30" />
        <p className="text-sm">选择一个节点进行配置</p>
      </div>
    );
  }

  const handleSave = () => {
    const next = { ...config };
    try {
      if (!label.trim()) throw new Error('请输入节点名称');
      const inputMapping: Record<string, string> = {};
      for (const row of mappingRows) {
        const target = row.target.trim();
        const source = row.source.trim();
        if (!target && !source) continue;
        if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(target)) throw new Error('目标字段只能使用字母、数字和下划线');
        if (target in inputMapping) throw new Error(`目标字段 ${target} 重复`);
        const parts = source.split('.');
        if (!parts[0] || !parts.slice(1).every(part => /^[A-Za-z_][A-Za-z0-9_]*$/.test(part))) throw new Error('来源路径格式无效');
        if (parts[0] !== 'input' && !upstream.has(parts[0])) throw new Error(`来源节点 ${parts[0]} 未连接到当前节点上游`);
        inputMapping[target] = source;
      }
      if (node.data.nodeType === 'http') {
        const url = String(next.url || '');
        if (!/^https?:\/\/[^\s]+$/i.test(url)) throw new Error('请填写有效的 HTTP(S) 地址');
        const headers = typeof next.headers === 'string' ? JSON.parse(next.headers || '{}') : next.headers || {};
        if (!headers || Array.isArray(headers) || typeof headers !== 'object') throw new Error('请求头必须是 JSON 对象');
        const query = typeof next.query === 'string' ? JSON.parse(next.query || '{}') : next.query || {};
        if (!query || Array.isArray(query) || typeof query !== 'object') throw new Error('查询参数必须是 JSON 对象');
        const retries = Number(next.retries ?? 0);
        const backoffMs = Number(next.backoff_ms ?? 500);
        if (!Number.isInteger(retries) || retries < 0 || retries > 2) throw new Error('GET 重试次数只能是 0～2');
        if (!Number.isInteger(backoffMs) || backoffMs < 0 || backoffMs > 2000) throw new Error('重试间隔只能是 0～2000 毫秒');
        if (retries && String(next.method || 'GET').toUpperCase() !== 'GET') throw new Error('只有 GET 请求支持自动重试');
        next.retries = retries;
        next.backoff_ms = backoffMs;
      }
      if (node.data.nodeType === 'normalize') {
        next.schema = typeof next.schema === 'string' ? JSON.parse(next.schema || '{}') : next.schema || {};
        if (!next.schema || Array.isArray(next.schema) || typeof next.schema !== 'object') throw new Error('字段规则必须是 JSON 对象');
      }
      if (node.data.nodeType === 'branch' && !String(next.condition || '').trim()) throw new Error('请填写分支条件');
      if (node.data.nodeType === 'code' && !String(next.code || '').trim()) throw new Error('请填写 Python 代码');
      if (node.data.nodeType === 'tool') {
        if (!['calculator', 'json_parser', 'text_formatter', 'text_stats', 'filter_items', 'deduplicate_items', 'sort_items', 'group_items', 'join_items', 'reconcile_entries', 'financial_ratios', 'triage_logs', 'organize_news_sources'].includes(String(next.tool || ''))) throw new Error('请选择一个内置工具');
        if (next.tool === 'calculator' && !String((next.tool_config as Record<string, unknown>)?.expression || '').trim()) throw new Error('请填写计算表达式');
        const toolConfig = (next.tool_config as Record<string, unknown>) || {};
        if (['filter_items', 'deduplicate_items', 'sort_items', 'group_items'].includes(String(next.tool)) && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(String(toolConfig.items_field || 'items'))) throw new Error('列表字段名无效');
        if (next.tool === 'filter_items' && !String(toolConfig.expression || '').trim()) throw new Error('请填写筛选条件');
        for (const key of next.tool === 'deduplicate_items' ? ['key_field'] : next.tool === 'sort_items' ? ['sort_field'] : next.tool === 'group_items' ? ['group_field', 'value_field'] : next.tool === 'join_items' ? ['left_field', 'right_field', 'key_field'] : []) {
          if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(String(toolConfig[key] || ''))) throw new Error('字段名只能使用字母、数字和下划线');
        }
        if (next.tool === 'sort_items' && !['ascending', 'descending'].includes(String(toolConfig.order || 'ascending'))) throw new Error('请选择排序方向');
      }
      if (node.data.nodeType === 'loop') {
        if (!String(next.items_field || 'items').match(/^[A-Za-z_][A-Za-z0-9_]*$/)) throw new Error('列表字段名只能使用字母、数字和下划线');
        const maxItems = Number(next.max_items ?? 100);
        const upperLimit = next.operation === 'sub_workflow' ? 20 : 100;
        if (!Number.isInteger(maxItems) || maxItems < 1 || maxItems > upperLimit) throw new Error(`单次最多处理 1～${upperLimit} 项`);
        next.max_items = maxItems;
        if (next.operation === 'sub_workflow') {
          if (!String(next.workflow_id || '').trim()) throw new Error('请选择逐项调用的工作流');
        } else if (next.operation === 'text_template' ? !String(next.template || '').trim() : !String(next.expression || '').trim()) throw new Error('请填写处理规则');
      }
      if (node.data.nodeType === 'sub_workflow' && !String(next.workflow_id || '').trim()) throw new Error('请选择一个子工作流');
      updateNodeData(node.id, { config: next, label: label.trim(), inputMapping });
      setError('');
      addToast('success', '节点配置已更新；记得保存工作流');
    } catch (err) { setError(err instanceof Error ? err.message : '配置有误'); }
  };

  const handleConfigChange = (key: string, value: unknown) => {
    setConfig((prev) => ({ ...prev, [key]: value }));
  };

  const handleToolConfigChange = (key: string, value: string) => {
    setConfig(prev => ({ ...prev, tool_config: { ...(prev.tool_config as Record<string, unknown> || {}), [key]: value } }));
  };

  const duplicateNode = () => {
    const id = `${node.data.nodeType}_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    addNode({ ...node, id, selected: false, position: { x: node.position.x + 48, y: node.position.y + 48 }, data: { ...node.data, config: { ...node.data.config }, label: `${node.data.label} 副本` } });
    setSelectedNode(id);
    addToast('info', '已复制节点，请保存工作流');
  };

  const renderConfigFields = () => {
    switch (node.data.nodeType) {
      case 'llm':
        return (
          <>
            <ConnectionSelect value={(config.model_connection_id as string) || ''} onChange={value => handleConfigChange('model_connection_id', value)} />
            <p className="text-xs text-gray-500">选中连接后使用连接中保存的模型。保存节点后还需保存工作流。</p>
            <label className="block text-xs">系统配置使用的模型
              <input className="input-field" value={(config.model as string) || ''} onChange={e => handleConfigChange('model', e.target.value)} placeholder="填写模型 ID" />
            </label>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                创造性（Temperature）：{config.temperature as number ?? 0.7}
              </label>
              <input
                type="range"
                min="0"
                max="2"
                step="0.1"
                value={(config.temperature as number) ?? 0.7}
                onChange={(e) => handleConfigChange('temperature', parseFloat(e.target.value))}
                className="w-full accent-primary-500"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                系统指令
              </label>
              <textarea
                value={(config.system_prompt as string) || ''}
                onChange={(e) => handleConfigChange('system_prompt', e.target.value)}
                className="input-field min-h-[80px] resize-y"
                placeholder="You are a helpful assistant..."
                rows={4}
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">发送给模型的内容</label>
              <textarea value={(config.user_prompt as string) ?? '{input}'} onChange={e => handleConfigChange('user_prompt', e.target.value)} className="input-field min-h-[90px] resize-y" rows={4} placeholder="请处理：{input}" />
              <p className="mt-1 text-[11px] text-gray-500">使用 {'{input}'} 引用全部上游数据，也可用 {'{字段名}'} 引用单个字段。</p>
            </div>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                最大输出长度（Tokens）
              </label>
              <input
                type="number"
                value={(config.max_tokens as number) ?? 2048}
                onChange={(e) => handleConfigChange('max_tokens', parseInt(e.target.value) || 2048)}
                className="input-field"
                min={1}
                max={128000}
              />
            </div>
          </>
        );

      case 'code':
        return (
          <>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                运行语言
              </label>
              <select
                value={(config.language as string) || 'python'}
                onChange={(e) => handleConfigChange('language', e.target.value)}
                className="input-field"
              >
                {LANGUAGE_OPTIONS.map((l) => (
                  <option key={l} value={l}>{l}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                Python 代码
              </label>
              <textarea
                value={(config.code as string) || ''}
                onChange={(e) => handleConfigChange('code', e.target.value)}
                className="input-field min-h-[150px] resize-y font-mono text-xs"
                placeholder="result = input.get('value', 0) * 2"
                rows={8}
                spellCheck={false}
              />
              <p className="text-xs text-gray-500 mt-1">上游数据在变量 input 中；将要传给下游的值赋给 result。也可用 print 输出文本。仅支持 Python，最长运行 12 秒。</p>
            </div>
          </>
        );

      case 'project_report':
        return <div><label className="block text-xs mb-2">选择报告服务连接</label><ServiceConnectionSelect value={String(config.connection_id||'')} onChange={value=>handleConfigChange('connection_id',value)}/><p className="text-xs text-gray-500 mt-2">在运行控制面板保存 AgentFlow 报告专用令牌后在这里选择连接；通过输入映射的 report 字段传入完整项目资料。令牌不写进节点配置。</p></div>;
      case 'http':
        return (
          <>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                请求方式
              </label>
              <select
                value={(config.method as string) || 'GET'}
                onChange={(e) => handleConfigChange('method', e.target.value)}
                className="input-field"
              >
                {HTTP_METHODS.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                API 地址
              </label>
              <input
                type="text"
                value={(config.url as string) || ''}
                onChange={(e) => handleConfigChange('url', e.target.value)}
                className="input-field font-mono text-xs"
                placeholder="https://api.example.com/endpoint"
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">查询参数（JSON，可选）</label>
              <textarea value={typeof config.query === 'string' ? config.query : JSON.stringify(config.query || {}, null, 2)} onChange={e => handleConfigChange('query', e.target.value)} className="input-field min-h-[65px] resize-y font-mono text-xs" rows={3} spellCheck={false} placeholder='{"city":"$city","limit":10}' />
              <p className="mt-1 text-[11px] text-gray-500">用 $字段名 引用上游数据；参数会自动编码。仅允许公开网站地址。</p>
            </div>
            <div className="grid grid-cols-2 gap-2"><label className="text-xs font-semibold text-gray-700 dark:text-gray-300">GET 失败重试次数<input type="number" min={0} max={2} className="input-field mt-1" value={(config.retries as number) ?? 0} onChange={e => handleConfigChange('retries', Number(e.target.value))} /></label><label className="text-xs font-semibold text-gray-700 dark:text-gray-300">重试间隔（毫秒）<input type="number" min={0} max={2000} className="input-field mt-1" value={(config.backoff_ms as number) ?? 500} onChange={e => handleConfigChange('backoff_ms', Number(e.target.value))} /></label></div>
            <p className="text-[11px] text-gray-500">只在 GET 返回 429、502、503 或 504 时重试，最多两次；POST 等写入请求不会自动重复。</p>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                请求头（JSON）
              </label>
              <textarea
                value={typeof config.headers === 'string' ? config.headers : JSON.stringify(config.headers || {}, null, 2)}
                onChange={(e) => handleConfigChange('headers', e.target.value)}
                className="input-field min-h-[60px] resize-y font-mono text-xs"
                rows={3}
                spellCheck={false}
                placeholder='{"Content-Type": "application/json"}'
              />
            </div>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                请求内容（Body）
              </label>
              <textarea
                value={(config.body as string) || ''}
                onChange={(e) => handleConfigChange('body', e.target.value)}
                className="input-field min-h-[60px] resize-y font-mono text-xs"
                rows={3}
                spellCheck={false}
              />
            </div>
          </>
        );

      case 'branch':
        return (
          <>
            <div>
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                判断条件
              </label>
              <input
                type="text"
                value={(config.condition as string) || ''}
                onChange={(e) => handleConfigChange('condition', e.target.value)}
                className="input-field font-mono text-xs"
                placeholder="input['score'] > 0.5"
              />
              <p className="text-xs text-gray-400 dark:text-gray-500 mt-1.5">
                使用 input['字段名'] 读取上游数据；不支持点号写法或函数调用
              </p>
            </div>
          </>
        );

      case 'input':
        return <div>
          <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">默认输入（可选）</label>
          <textarea className="input-field min-h-[100px] resize-y" rows={4} value={(config.default_value as string) || ''} onChange={e => handleConfigChange('default_value', e.target.value)} placeholder="运行时留空时使用这里的内容" />
          <p className="mt-1 text-[11px] text-gray-500">运行时输入会优先于默认值。可以写普通文字或 JSON 文本。</p>
        </div>;

      case 'output':
        return <div>
          <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">输出格式</label>
          <textarea className="input-field min-h-[100px] resize-y" rows={4} value={(config.format as string) ?? '{data}'} onChange={e => handleConfigChange('format', e.target.value)} placeholder="处理结果：{data}" />
          <p className="mt-1 text-[11px] text-gray-500">{'{data}'} 代表全部上游数据；若上游提供字段，也可写 {'{字段名}'}。</p>
        </div>;

      case 'merge':
        return <div>
          <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">合并方式</label>
          <select className="input-field" value={(config.strategy as string) || 'combine'} onChange={e => handleConfigChange('strategy', e.target.value)}>
            <option value="combine">按来源组合（保留所有分支）</option>
            <option value="first">仅取第一条输入</option>
            <option value="concat">拼接为一段文本</option>
          </select>
          <p className="mt-1 text-[11px] text-gray-500">把多条连线接入此节点。按来源组合会保留每条连线的数据，适合继续处理。</p>
        </div>;

      case 'normalize':
        return <div>
          <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">输出字段与默认值（JSON）</label>
          <textarea className="input-field min-h-[150px] resize-y font-mono text-xs" rows={7} spellCheck={false} value={typeof config.schema === 'string' ? config.schema : JSON.stringify(config.schema || {}, null, 2)} onChange={e => handleConfigChange('schema', e.target.value)} placeholder={'{\n  "name": "未填写",\n  "score": 0\n}'} />
          <p className="mt-1 text-[11px] text-gray-500">仅保留列出的字段；如果输入缺少该字段，则使用这里的默认值。留空对象则保留全部输入。</p>
        </div>;

      case 'tool': {
        const tool = (config.tool as string) || '';
        const toolConfig = (config.tool_config as Record<string, unknown>) || {};
        return <>
          <div>
            <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">内置工具</label>
            <select className="input-field" value={tool} onChange={e => setConfig(prev => ({ ...prev, tool: e.target.value, tool_config: ({ calculator: { expression: '1 + 1' }, filter_items: { items_field: 'items', expression: "item['status'] == 'ready'" }, deduplicate_items: { items_field: 'items', key_field: 'id' }, sort_items: { items_field: 'items', sort_field: 'amount', order: 'ascending' }, group_items: { items_field: 'items', group_field: 'category', value_field: 'amount' }, join_items: { left_field: 'left', right_field: 'right', key_field: 'id' } } as Record<string, Record<string, string>>)[e.target.value] || {} }))}>
              <option value="">请选择内置工具</option>
              <option value="calculator">安全计算</option>
              <option value="json_parser">解析 JSON</option>
              <option value="text_formatter">文本模板</option>
              <option value="text_stats">文本统计</option>
              <option value="filter_items">筛选列表</option>
              <option value="deduplicate_items">列表去重</option>
              <option value="sort_items">列表排序</option>
              <option value="group_items">分组统计</option>
              <option value="join_items">关联列表</option>
              {['reconcile_entries', 'financial_ratios', 'triage_logs', 'organize_news_sources'].includes(tool) && <option value={tool}>旧工作流工具（兼容）</option>}
            </select>
          </div>
          {tool === 'calculator' && <div><label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">计算表达式</label><input className="input-field font-mono text-xs" value={String(toolConfig.expression ?? '1 + 1')} onChange={e => handleToolConfigChange('expression', e.target.value)} placeholder="input['price'] * input['count']" /><p className="mt-1 text-[11px] text-gray-500">支持四则运算和 input['字段名']，不执行 Python 函数。</p></div>}
          {tool === 'text_formatter' && <div><label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">文本模板</label><textarea className="input-field min-h-[110px] resize-y" rows={5} value={String(toolConfig.template ?? '{input}')} onChange={e => handleToolConfigChange('template', e.target.value)} placeholder="结果：{input}" /><p className="mt-1 text-[11px] text-gray-500">使用 {'{input}'} 或简单字段名占位符；不支持属性访问。</p></div>}
          {tool === 'json_parser' && <p className="rounded-xl bg-sky-50 p-3 text-xs leading-relaxed text-sky-800 dark:bg-sky-900/20 dark:text-sky-200">读取上游的 text 或 value 字段，把 JSON 字符串解析并格式化。无需填写额外参数。</p>}
          {tool === 'text_stats' && <p className="rounded-xl bg-sky-50 p-3 text-xs leading-relaxed text-sky-800 dark:bg-sky-900/20 dark:text-sky-200">统计上游 text、value 或 input 字段的字符数、行数和词数。无需填写额外参数。</p>}
          {['filter_items', 'deduplicate_items', 'sort_items', 'group_items'].includes(tool) && <div><label className="block text-xs font-semibold mb-1.5">输入列表字段名</label><input className="input-field" value={String(toolConfig.items_field ?? 'items')} onChange={e => handleToolConfigChange('items_field', e.target.value)} /><p className="mt-1 text-[11px] text-gray-500">上游需传入例如 {'{"items":[{"id":1}]}'}。</p></div>}
          {tool === 'filter_items' && <div><label className="block text-xs font-semibold mb-1.5">筛选条件</label><input className="input-field font-mono text-xs" value={String(toolConfig.expression ?? '')} onChange={e => handleToolConfigChange('expression', e.target.value)} placeholder="item['status'] == 'ready'" /><p className="mt-1 text-[11px] text-gray-500">保留条件为真的项目。可用 item、index 和 input；不能调用函数。</p></div>}
          {tool === 'deduplicate_items' && <div><label className="block text-xs font-semibold mb-1.5">去重依据字段</label><input className="input-field" value={String(toolConfig.key_field ?? 'id')} onChange={e => handleToolConfigChange('key_field', e.target.value)} /><p className="mt-1 text-[11px] text-gray-500">按此字段保留首次出现的项目，并返回移除数量。</p></div>}
          {tool === 'sort_items' && <><div><label className="block text-xs font-semibold mb-1.5">排序字段</label><input className="input-field" value={String(toolConfig.sort_field ?? 'amount')} onChange={e => handleToolConfigChange('sort_field', e.target.value)} /></div><div><label className="block text-xs font-semibold mb-1.5">排序方向</label><select className="input-field" value={String(toolConfig.order ?? 'ascending')} onChange={e => handleToolConfigChange('order', e.target.value)}><option value="ascending">从小到大 / A 到 Z</option><option value="descending">从大到小 / Z 到 A</option></select></div><div><label className="block text-xs font-semibold mb-1.5">只取前 N 条（可选）</label><input type="number" min={1} max={200} step={1} className="input-field" value={String(toolConfig.limit ?? '')} onChange={e => handleToolConfigChange('limit', e.target.value)} placeholder="留空保留全部记录" /><p className="mt-1 text-[11px] text-gray-500">数字按数值、文本按文字排序；空值放最后。填写 N 后只输出前 N 条，并保留原始总数。</p></div></>}
          {tool === 'group_items' && <><div><label className="block text-xs font-semibold mb-1.5">分组字段</label><input className="input-field" value={String(toolConfig.group_field ?? 'category')} onChange={e => handleToolConfigChange('group_field', e.target.value)} /></div><div><label className="block text-xs font-semibold mb-1.5">数值字段</label><input className="input-field" value={String(toolConfig.value_field ?? 'amount')} onChange={e => handleToolConfigChange('value_field', e.target.value)} /><p className="mt-1 text-[11px] text-gray-500">按组输出数量、合计和平均值。</p></div></>}
          {tool === 'join_items' && <><div><label className="block text-xs font-semibold mb-1.5">左侧列表字段</label><input className="input-field" value={String(toolConfig.left_field ?? 'left')} onChange={e => handleToolConfigChange('left_field', e.target.value)} /></div><div><label className="block text-xs font-semibold mb-1.5">右侧列表字段</label><input className="input-field" value={String(toolConfig.right_field ?? 'right')} onChange={e => handleToolConfigChange('right_field', e.target.value)} /></div><div><label className="block text-xs font-semibold mb-1.5">两侧共同的关联字段</label><input className="input-field" value={String(toolConfig.key_field ?? 'id')} onChange={e => handleToolConfigChange('key_field', e.target.value)} /><p className="mt-1 text-[11px] text-gray-500">上游输入 left 和 right 两个列表，只返回匹配的记录。</p></div></>}
          {['reconcile_entries', 'financial_ratios', 'triage_logs', 'organize_news_sources'].includes(tool) && <p className="rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-900/20 dark:text-amber-200">这个工具仅为已有工作流保留兼容。新的行业工具请在 AgentFlow 中使用。</p>}
        </>;
      }

      case 'loop': return <>
        <div><label className="block text-xs font-semibold mb-1.5">列表字段名</label><input className="input-field" value={String(config.items_field ?? 'items')} onChange={e => handleConfigChange('items_field', e.target.value)} /><p className="mt-1 text-[11px] text-gray-500">上游需传入一个列表，例如 {'{"items":[1,2,3]}'}。</p></div>
        <div><label className="block text-xs font-semibold mb-1.5">每项处理方式</label><select className="input-field" value={String(config.operation ?? 'map_expression')} onChange={e => { handleConfigChange('operation', e.target.value); if (e.target.value === 'sub_workflow') handleConfigChange('max_items', 20); }}><option value="map_expression">安全表达式</option><option value="text_template">文本模板</option><option value="sub_workflow">逐项调用子工作流</option></select></div>
        {config.operation === 'text_template' ? <div><label className="block text-xs font-semibold mb-1.5">文本模板</label><textarea className="input-field min-h-[100px]" value={String(config.template ?? '{item}')} onChange={e => handleConfigChange('template', e.target.value)} /><p className="mt-1 text-[11px] text-gray-500">使用 {'{item}'} 引用当前项目，{'{index}'} 引用序号。</p></div> : config.operation === 'sub_workflow' ? <div><label className="block text-xs font-semibold mb-1.5">逐项调用的工作流</label><select className="input-field" value={String(config.workflow_id ?? '')} onChange={e => handleConfigChange('workflow_id', e.target.value)}><option value="">请选择已保存的工作流</option>{workflows.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select><p className="mt-1 text-[11px] text-gray-500">每项会传入 item 和 index；对象项目的字段也会传入。最多处理 20 项。</p></div> : <div><label className="block text-xs font-semibold mb-1.5">安全表达式</label><input className="input-field font-mono text-xs" value={String(config.expression ?? 'item')} onChange={e => handleConfigChange('expression', e.target.value)} placeholder="item['price'] * item['count']" /><p className="mt-1 text-[11px] text-gray-500">可用 item、index 和 input；不执行函数或任意代码。</p></div>}
        <div><label className="block text-xs font-semibold mb-1.5">单次最多处理</label><input type="number" min={1} max={config.operation === 'sub_workflow' ? 20 : 100} className="input-field" value={Number(config.max_items ?? 100)} onChange={e => handleConfigChange('max_items', Number(e.target.value))} /></div>
      </>;

      case 'sub_workflow': return <>
        <div><label className="block text-xs font-semibold mb-1.5">调用哪个工作流</label><select className="input-field" value={String(config.workflow_id ?? '')} onChange={e => handleConfigChange('workflow_id', e.target.value)}><option value="">请选择已保存的工作流</option>{workflows.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select><p className="mt-1 text-[11px] text-gray-500">把当前节点收到的数据传给所选工作流，并使用它的输出结果。所选工作流必须包含输出节点；最多嵌套 3 层。</p></div>
        {!workflows.length && <p className="rounded-xl bg-amber-50 p-3 text-xs text-amber-800 dark:bg-amber-900/20 dark:text-amber-200">请先另建一个工作流并保存，再回来选择它。</p>}
      </>;

      default:
        return (
          <>
            {Object.entries(config).map(([key, value]) => (
              <div key={key}>
                <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5 capitalize">
                  {key.replace(/_/g, ' ')}
                </label>
                <input
                  type="text"
                  value={String(value ?? '')}
                  onChange={(e) => handleConfigChange(key, e.target.value)}
                  className="input-field"
                />
              </div>
            ))}
            <div className="border-t border-gray-200 dark:border-gray-700 pt-3">
              <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
                Add Config Key
              </label>
              <div className="flex gap-2">
                <input
                  type="text"
                  placeholder="key"
                  className="input-field flex-1"
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      const input = e.currentTarget;
                      const key = input.value.trim();
                      if (key && !(key in config)) {
                        handleConfigChange(key, '');
                        input.value = '';
                      }
                    }
                  }}
                />
              </div>
            </div>
          </>
        );
    }
  };

  return (
    <div className="flex flex-col h-full">
      <div className="border-b border-gray-200 bg-gradient-to-br from-slate-900 to-blue-950 p-4 text-white dark:border-gray-700">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2"><Settings className="h-4 w-4 text-blue-300" /><h3 className="text-sm font-bold">配置节点</h3></div>
          <button onClick={() => { setSelectedNode(null); setActivePanel(null); }} className="rounded-lg p-1 hover:bg-white/10" title="关闭配置"><X className="h-4 w-4" /></button>
        </div>
        <p className="mt-2 truncate text-base font-semibold">{node.data.label || node.data.nodeType}</p>
        <p className="mt-1 text-[11px] text-blue-200">按步骤填写，保存后节点会更新到画布</p>
      </div>

      <div className="flex-1 overflow-y-auto scrollbar-thin p-4 space-y-4">
        <div className="flex items-start gap-2 rounded-xl border border-blue-100 bg-blue-50 p-3 text-[11px] leading-relaxed text-blue-700 dark:border-blue-900 dark:bg-blue-950/40 dark:text-blue-200"><Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />节点之间通过连线传递数据。运行结果可以在“执行日志”中逐步查看。</div>
        <div>
          <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
            节点名称
          </label>
          <input
            type="text"
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            className="input-field"
            placeholder="给节点起一个容易识别的名称"
          />
        </div>

        <div>
          <label className="block text-xs font-semibold text-gray-700 dark:text-gray-300 mb-1.5">
            节点类型
          </label>
          <p className="input-field bg-gray-50 dark:bg-gray-800/50 text-gray-500 cursor-default flex items-center gap-2">
            {node.data.nodeType === 'input' ? <FileInput className="h-4 w-4" /> : node.data.nodeType === 'output' ? <FileOutput className="h-4 w-4" /> : <Wrench className="h-4 w-4" />}{node.data.nodeType}
          </p>
        </div>

        {renderConfigFields()}
        {node.data.nodeType !== 'input' && <section className="rounded-xl border border-gray-200 p-3 space-y-3 dark:border-gray-700">
          <div className="flex items-center justify-between gap-2"><div><h4 className="text-xs font-semibold text-gray-800 dark:text-gray-100">输入字段映射</h4><p className="mt-1 text-[11px] text-gray-500">从开始输入或已连接的上游节点取值，传入当前节点。</p></div><button type="button" className="text-primary-600" title="添加映射" onClick={() => setMappingRows(previous => [...previous, { target: '', source: '' }])}><Plus className="h-4 w-4" /></button></div>
          {mappingRows.map((row, index) => {
            const [sourceNode, ...path] = row.source.split('.');
            return <div key={index} className="rounded-lg border border-gray-100 p-2 space-y-1.5 dark:border-gray-700">
              <div className="flex gap-2 items-center"><input aria-label="目标字段" className="input-field min-w-0 flex-1 text-xs" placeholder="目标字段，如 task" value={row.target} onChange={event => setMappingRows(previous => previous.map((item, i) => i === index ? { ...item, target: event.target.value } : item))} /><button type="button" title="删除映射" className="text-gray-400 hover:text-red-500" onClick={() => setMappingRows(previous => previous.filter((_, i) => i !== index))}><Trash2 className="h-4 w-4" /></button></div>
              <select aria-label="来源节点" className="input-field text-xs" value={sourceNode} onChange={event => setMappingRows(previous => previous.map((item, i) => i === index ? { ...item, source: event.target.value + (path.length ? `.${path.join('.')}` : '') } : item))}><option value="">选择来源</option><option value="input">运行输入</option>{nodes.filter(item => upstream.has(item.id)).map(item => <option key={item.id} value={item.id}>{item.data.label}</option>)}</select>
              <input aria-label="来源字段路径" className="input-field text-xs" placeholder="字段路径，如 task；留空取全部" value={path.join('.')} onChange={event => setMappingRows(previous => previous.map((item, i) => i === index ? { ...item, source: sourceNode + (event.target.value ? `.${event.target.value}` : '') } : item))} />
            </div>;
          })}
          <p className="text-[11px] text-gray-500">例如目标字段 task，来源选“运行输入”，字段填 task。映射值会覆盖同名的默认输入。</p>
        </section>}
      </div>

      <div className="p-4 border-t border-gray-200 dark:border-gray-700 space-y-2">
        {error && <p role="alert" className="rounded-lg bg-red-50 p-2 text-xs text-red-700 dark:bg-red-900/20 dark:text-red-300">{error}</p>}
        <button onClick={handleSave} className="btn-primary w-full">
          <Save className="w-4 h-4" />
          保存配置
        </button>
        <button onClick={duplicateNode} className="btn-ghost w-full text-xs"><Copy className="h-3.5 w-3.5" />复制节点</button>
        <p className="text-center text-[10px] text-gray-400">配置节点后，还要在顶部保存整个工作流。</p>
      </div>
    </div>
  );
}
