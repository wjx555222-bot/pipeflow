import { type NodeTypes } from 'reactflow';
import ActionNode from './ActionNode';
import InputNode from './InputNode';
import OutputNode from './OutputNode';

export const nodeTypes: NodeTypes = {
  input: InputNode,
  output: OutputNode,
  llm: ActionNode,
  code: ActionNode,
  http: ActionNode,
  project_report: ActionNode,
  branch: ActionNode,
  merge: ActionNode,
  normalize: ActionNode,
  tool: ActionNode,
  loop: ActionNode,
  sub_workflow: ActionNode,
  subworkflow: ActionNode,
};
