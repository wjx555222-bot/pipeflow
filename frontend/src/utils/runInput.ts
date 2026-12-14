import type { WorkflowRun } from '@/types';

export function parseRunInput(text: string): Record<string, unknown> {
  const trimmed = text.trim();
  if (!trimmed) return {};
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  } catch { /* Plain text is a valid workflow input. */ }
  return { input: trimmed };
}

export function formatRunInput(input: Record<string, unknown>): string {
  if (Object.keys(input).length === 1 && typeof input.input === 'string') {
    const text = input.input;
    try {
      const parsed: unknown = JSON.parse(text);
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return text;
    } catch { return text; }
  }
  return JSON.stringify(input, null, 2);
}

export function replayTextFromRun(run: WorkflowRun): string | null {
  const first = [...run.snapshots]
    .filter(snapshot => snapshot.input && typeof snapshot.input === 'object')
    .sort((a, b) => (a.execution_order ?? 0) - (b.execution_order ?? 0))[0];
  return first?.input ? formatRunInput(first.input) : null;
}
