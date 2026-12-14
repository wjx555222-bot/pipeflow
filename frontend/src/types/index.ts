export interface User {
  id: string;
  username: string;
  email: string;
  created_at: string;
}

export interface Workflow {
  id: string;
  name: string;
  description: string;
  version: number;
  status: 'draft' | 'published' | 'archived';
  nodes: NodeDefinition[];
  edges: EdgeDefinition[];
  last_run_status?: 'success' | 'failed' | 'running' | null;
  created_at: string;
  updated_at: string;
}

export interface NodeDefinition {
  id: string;
  type: string;
  label: string;
  position: { x: number; y: number };
  config: Record<string, unknown>;
  input_mapping?: Record<string, string>;
}

export interface EdgeDefinition {
  source_node_id: string;
  target_node_id: string;
  source_handle?: string;
  target_handle?: string;
  condition?: string;
}

export interface WorkflowRun {
  id: string;
  workflow_id: string;
  version: number;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'paused' | 'cancelled';
  started_at?: string | null;
  completed_at?: string;
  metrics: RunMetrics;
  snapshots: NodeRunSnapshot[];
  request_budget?: { limit: number; used: number; remaining: number; exhausted: boolean; basis: string } | null;
}

export interface WorkflowPreflight {
  ready: boolean;
  issues: { node_id: string | null; code: string; message: string; severity: 'error' | 'warning'; subworkflow_path?: string[] }[];
  execution_groups: string[][];
}

export interface NodeRunSnapshot {
  id?: string;
  node_id: string;
  execution_order?: number;
  node_label: string;
  node_type: string;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'skipped';
  started_at?: string;
  completed_at?: string;
  input?: Record<string, unknown>;
  output?: Record<string, unknown>;
  error?: string;
}

export interface RunMetrics {
  total_nodes: number;
  completed_nodes: number;
  status: 'running' | 'completed' | 'failed' | 'paused' | 'cancelled';
  duration_ms?: number;
}

export interface NestedNodeSnapshot {
  id: string; root_snapshot_id: string; parent_snapshot_id: string | null;
  workflow_id: string; workflow_name: string; workflow_version: number; depth: number;
  loop_index: number | null; node_id: string; node_type: string; node_label: string;
  execution_order: number; status: string; started_at: string | null; completed_at: string | null;
  input_data: string; output_data: string; error_message: string | null;
  input_truncated: boolean; output_truncated: boolean;
}

export interface WorkflowTemplate {
  id: string;
  name: string;
  description: string;
  category: string;
  icon: string;
  tags: string[];
  usage_count: number;
  featured: boolean;
  nodes: NodeDefinition[];
  edges: EdgeDefinition[];
  created_at: string;
}

export interface WorkflowVersion {
  version: number;
  workflow_id: string;
  name: string;
  description: string;
  nodes: NodeDefinition[];
  edges: EdgeDefinition[];
  created_at: string;
}

export interface DashboardStats {
  workflows_count: number;
  runs_today: number;
  success_rate: number;
  templates_count: number;
}

export interface ApiResponse<T> {
  data: T;
  message?: string;
}

export interface PaginatedResponse<T> {
  data: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface WebSocketMessage {
  type: 'log' | 'snapshot' | 'metrics' | 'status' | 'error' | 'done';
  node_id?: string;
  message?: string;
  timestamp?: string;
  snapshot?: NodeRunSnapshot;
  metrics?: RunMetrics;
  status?: string;
  error?: string;
}
