import type {
  User,
  Workflow,
  WorkflowRun,
  WorkflowTemplate,
  WorkflowVersion,
  DashboardStats,
  ApiResponse,
  NestedNodeSnapshot,
} from '@/types';

const API_BASE = '/api';

class ApiRequestError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

function apiError(data: unknown, fallback: string): string {
  if (!data || typeof data !== 'object') return fallback;
  const body = data as Record<string, unknown>;
  const detail = body.detail ?? body.message;
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    const messages = detail.slice(0, 3).map((item: unknown) => {
      if (!item || typeof item !== 'object') return '';
      const issue = item as Record<string, unknown>;
      const field = Array.isArray(issue.loc) ? issue.loc.filter(part => !['body', 'query'].includes(String(part))).join('.') : '';
      return `${field ? `${field}：` : ''}${typeof issue.msg === 'string' ? issue.msg : '输入无效'}`;
    }).filter(Boolean);
    if (messages.length) return messages.join('；');
  }
  return fallback;
}

function getToken(): string | null {
  return localStorage.getItem('token');
}

async function rawRequest<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const token = getToken();
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string>),
  };

  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
  }

  if (!(options.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
  }

  const response = await fetch(`${API_BASE}${endpoint}`, {
    ...options,
    headers,
  });

  if (response.status === 401 && !endpoint.startsWith('/auth/')) {
    localStorage.removeItem('token');
    localStorage.removeItem('user');
    window.location.href = '/login';
    throw new ApiRequestError('未授权，请重新登录', 401);
  }

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    throw new ApiRequestError(apiError(errorData, `请求失败 (${response.status})`), response.status);
  }

  return response.status === 204 ? null as T : response.json();
}

// Persist only fingerprints and a random request key, never inputs or credentials.
const submissions = new Map<string, { body: string; promise: Promise<ApiResponse<{ run_id: string }>> }>();
async function executeSafely(id: string, inputData: Record<string, unknown>, maxModelRequests: number): Promise<ApiResponse<{ run_id: string }>> {
  const digest = async (value: string) => Array.from(new Uint8Array(
    await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value))))
    .map(byte => byte.toString(16).padStart(2, '0')).join('');
  let account = getToken() ?? '';
  try {
    const user = JSON.parse(localStorage.getItem('user') ?? 'null');
    if (typeof user?.id === 'string' && user.id) account = `user:${user.id}`;
  } catch { /* Legacy sessions may have only a token. */ }
  const scope = `pipeflow:submission:${await digest(`${account}:${id}`)}`;
  const body = JSON.stringify({ input_data: inputData, max_model_requests: maxModelRequests });
  const canonical = (value: unknown): unknown => Array.isArray(value) ? value.map(canonical) :
    value && typeof value === 'object' ? Object.fromEntries(Object.entries(value)
      .sort(([left], [right]) => left < right ? -1 : left > right ? 1 : 0)
      .map(([key, child]) => [key, canonical(child)])) : value;
  const bodyDigest = await digest(JSON.stringify(canonical(JSON.parse(body))));
  const current = submissions.get(scope);
  if (current) {
    if (current.body !== bodyDigest) throw new Error('上一次提交尚未确认，请等待或在运行历史中核对。');
    return current.promise;
  }
  let pending: { digest: string; key: string } | null;
  try {
    pending = JSON.parse(sessionStorage.getItem(scope) ?? 'null');
    if (pending && (typeof pending.digest !== 'string' || typeof pending.key !== 'string')) {
      throw new Error('Invalid pending submission');
    }
  } catch { throw new Error('无法读取上次提交记录，请先在运行历史中核对，避免重复执行。'); }
  if (pending && pending.digest !== bodyDigest) {
    throw new Error('上次提交结果尚未确认。请使用相同输入再次运行以找回记录，或先在运行历史中核对。');
  }
  const key = pending?.key ?? crypto.randomUUID();
  try { sessionStorage.setItem(scope, JSON.stringify({ digest: bodyDigest, key })); }
  catch { throw new Error('浏览器无法保存提交编号，暂未启动运行。请允许会话存储后再试。'); }
  const promise = (async () => {
    let uncertain = pending !== null;
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const result = await rawRequest<{ id: string }>(`/workflows/${id}/execute`, {
          method: 'POST', headers: { 'Idempotency-Key': key }, body,
        });
        if (!result || typeof result.id !== 'string' || !result.id) throw new Error('运行返回内容不完整');
        sessionStorage.removeItem(scope);
        return { data: { run_id: result.id } };
      } catch (error) {
        const clientError = error instanceof ApiRequestError && error.status >= 400 && error.status < 500;
        if (clientError && error.status !== 408) {
          // A rejection on a later attempt says nothing about whether the first
          // request committed. Retain its key until that outcome is recovered.
          if (!uncertain && error.status !== 409) sessionStorage.removeItem(scope);
          throw error;
        }
        uncertain = true;
        if (attempt === 1) throw new Error('提交结果尚未确认，请勿更改输入重复启动。再次使用相同输入运行可找回原记录；也可查看运行历史。');
      }
    }
    throw new Error('提交结果尚未确认');
  })();
  submissions.set(scope, { body: bodyDigest, promise });
  try { return await promise; }
  finally { if (submissions.get(scope)?.promise === promise) submissions.delete(scope); }
}

async function request<T>(endpoint: string, options: RequestInit = {}): Promise<ApiResponse<T>> {
  return { data: await rawRequest<T>(endpoint, options) };
}

async function authenticate(endpoint: string, data: object): Promise<ApiResponse<{ token: string; user: User }>> {
  const result = await rawRequest<{ access_token: string; user: User }>(endpoint, {
    method: 'POST', body: JSON.stringify(data),
  });
  return { data: { token: result.access_token, user: result.user } };
}

export const authApi = {
  register: (data: {
    username: string;
    email: string;
    password: string;
  }): Promise<ApiResponse<{ token: string; user: User }>> =>
    authenticate('/auth/register', data),

  login: (data: {
    username: string;
    password: string;
  }): Promise<ApiResponse<{ token: string; user: User }>> =>
    authenticate('/auth/login', data),
};

type WorkflowDTO = Omit<Workflow, 'status' | 'nodes' | 'edges'> & {
  is_published: boolean;
  nodes?: Workflow['nodes']; edges?: Workflow['edges'];
};
const toWorkflow = (value: WorkflowDTO): Workflow => ({
  ...value, status: value.is_published ? 'published' : 'draft',
  nodes: value.nodes ?? [], edges: value.edges ?? [],
});
async function workflowRequest(endpoint: string, options: RequestInit = {}): Promise<ApiResponse<Workflow>> {
  return { data: toWorkflow(await rawRequest<WorkflowDTO>(endpoint, options)) };
}

type SnapshotDTO = Omit<WorkflowRun['snapshots'][number], 'input' | 'output' | 'error'> & {
  input_data: string; output_data: string; error_message?: string;
};
type RunDTO = Omit<WorkflowRun, 'metrics' | 'snapshots'> & {
  total_nodes: number; completed_nodes: number; snapshots?: SnapshotDTO[];
};
function decodeSnapshot(value: string): Record<string, unknown> {
  try { const parsed = JSON.parse(value); return parsed && typeof parsed === 'object' ? parsed : { value: parsed }; }
  catch { return { value }; }
}
function toRun(r: RunDTO): WorkflowRun {
  return { ...r, metrics: { total_nodes: r.total_nodes, completed_nodes: r.completed_nodes, status: r.status === 'pending' ? 'running' : r.status },
    snapshots: (r.snapshots ?? []).map(s => ({ ...s, input: decodeSnapshot(s.input_data), output: decodeSnapshot(s.output_data), error: s.error_message })) };
}

export const serviceApi = {
  rotate:(id:string,name:string,token:string)=>rawRequest(`/service-connections/${id}`,{method:'PUT',body:JSON.stringify({name,token})}),
  list:()=>rawRequest<{items:Array<{id:string;name:string}>}>('/service-connections'),
  create:(name:string,token:string)=>rawRequest('/service-connections',{method:'POST',body:JSON.stringify({name,token})}),
};
export const workflowApi = {
  control:(id:string,run:string,action:string)=>rawRequest(`/workflows/${id}/runs/${run}/control/${action}`,{method:'POST'}),
  debugNode:(id:string,node_id:string,inputs:Record<string,unknown>)=>rawRequest(`/workflows/${id}/debug-node`,{method:'POST',body:JSON.stringify({node_id,inputs})}),
  diff:(id:string,base:number,target:number)=>rawRequest(`/workflows/${id}/versions/${base}/diff/${target}`),
  getChildSnapshots: (id: string, runId: string, page = 1) =>
    rawRequest<{ snapshots: NestedNodeSnapshot[]; total: number; page: number; page_size: number }>(`/workflows/${id}/runs/${runId}/children?page=${page}`),
  getChildSnapshot: (id: string, runId: string, snapshotId: string) =>
    rawRequest<NestedNodeSnapshot>(`/workflows/${id}/runs/${runId}/children/${snapshotId}`),
  list: async (): Promise<ApiResponse<Workflow[]>> => {
    const workflows: Workflow[] = [];
    for (let page = 1; ; page++) {
      const result = await rawRequest<{ workflows: WorkflowDTO[]; total: number }>(`/workflows?page=${page}&page_size=100`);
      workflows.push(...result.workflows.map(toWorkflow));
      if (workflows.length >= result.total || !result.workflows.length) break;
    }
    return { data: workflows };
  },

  create: (data: {
    name: string;
    description?: string;
    nodes?: import('@/types').NodeDefinition[];
    edges?: import('@/types').EdgeDefinition[];
  }): Promise<ApiResponse<Workflow>> =>
    workflowRequest('/workflows', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  get: (id: string): Promise<ApiResponse<Workflow>> =>
    workflowRequest(`/workflows/${id}`),

  update: (
    id: string,
    data: Partial<Workflow>
  ): Promise<ApiResponse<Workflow>> =>
    workflowRequest(`/workflows/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  delete: (id: string): Promise<ApiResponse<null>> =>
    request(`/workflows/${id}`, {
      method: 'DELETE',
    }),

  execute: (id: string, inputData: Record<string, unknown> = {}, maxModelRequests = 12): Promise<ApiResponse<{ run_id: string }>> =>
    executeSafely(id, inputData, maxModelRequests),

  preflight: (id: string, draft: { nodes: import('@/types').NodeDefinition[]; edges: import('@/types').EdgeDefinition[]; input_data: Record<string, unknown> }) =>
    rawRequest<import('@/types').WorkflowPreflight>(`/workflows/${id}/preflight`, { method: 'POST', body: JSON.stringify(draft) }),

  getRuns: (id: string): Promise<ApiResponse<WorkflowRun[]>> =>
    rawRequest<{ runs: RunDTO[] }>(`/workflows/${id}/runs`).then(r => ({ data: r.runs.map(toRun) })),

  getRun: (id: string, runId: string): Promise<ApiResponse<WorkflowRun>> =>
    rawRequest<RunDTO>(`/workflows/${id}/runs/${runId}`).then(r => ({ data: toRun(r) })),

  publish: (
    id: string,
    data: { api_path: string }
  ): Promise<ApiResponse<{ api_path: string; message: string }>> =>
    request(`/workflows/${id}/publish`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  rollback: (id: string, version: number): Promise<ApiResponse<Workflow>> =>
    workflowRequest(`/workflows/${id}/rollback/${version}`, { method: 'POST' }),

  getVersions: (id: string): Promise<ApiResponse<WorkflowVersion[]>> =>
    rawRequest<{ versions: WorkflowVersion[] }>(`/workflows/${id}/versions`).then(r => ({ data: r.versions })),
};

export const templateApi = {
  list: (): Promise<ApiResponse<WorkflowTemplate[]>> =>
    rawRequest<{ templates: (Omit<WorkflowTemplate, 'tags' | 'nodes' | 'edges' | 'featured'> & {
      tags: string; nodes: string; edges: string; is_featured: boolean;
    })[] }>('/templates').then(({ templates }) => ({ data: templates.map(t => ({
      ...t, tags: JSON.parse(t.tags), nodes: JSON.parse(t.nodes), edges: JSON.parse(t.edges), featured: t.is_featured,
    })) })),

  importTemplate: (id: string): Promise<ApiResponse<Workflow>> =>
    rawRequest<{ id: string }>(`/templates/${id}/import`, { method: 'POST' }).then(result => workflowApi.get(result.id)),
};

export const healthApi = {
  getHealth: (): Promise<{ status: string; service: string }> =>
    rawRequest('/health'),
};

export function getRunWebSocketUrl(runId: string): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${window.location.host}/api/workflows/ws/${runId}`;
}

export const statsApi = {
  getStats: (): Promise<ApiResponse<DashboardStats>> =>
    request('/stats'),
};
