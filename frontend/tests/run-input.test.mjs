import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';

const source = await readFile(new URL('../src/utils/runInput.ts', import.meta.url), 'utf8');
const javascript = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
}).outputText;
const { parseRunInput, formatRunInput, replayTextFromRun } = await import(
  'data:text/javascript;base64,' + Buffer.from(javascript).toString('base64')
);

test('historical inputs round-trip without changing JSON-looking plain text', () => {
  const examples = [
    { input: '普通文字' },
    { input: '{"a":2}' },
    { items: [1, 2], enabled: true },
    {},
  ];
  for (const value of examples) {
    assert.deepEqual(parseRunInput(formatRunInput(value)), value);
  }
});

test('replay uses the earliest stored node input, regardless of snapshot order', () => {
  const text = replayTextFromRun({ snapshots: [
    { node_id: 'output', execution_order: 2, input: { result: 6 } },
    { node_id: 'input', execution_order: 0, input: { items: [2, 3] } },
  ] });
  assert.deepEqual(parseRunInput(text), { items: [2, 3] });
  assert.equal(replayTextFromRun({ snapshots: [] }), null);
});
