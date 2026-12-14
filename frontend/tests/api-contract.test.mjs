import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
const source = await readFile(new URL('../src/api/client.ts', import.meta.url), 'utf8');
const javascript = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } }).outputText;
const api = await import('data:text/javascript;base64,' + Buffer.from(javascript).toString('base64'));
const storage = new Map();
globalThis.localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) };
const session = new Map();
globalThis.sessionStorage = { getItem: key => session.get(key) ?? null, setItem: (key, value) => session.set(key, value), removeItem: key => session.delete(key) };
globalThis.window = { location: { href: '/login', protocol: 'http:', host: 'localhost' } };
function responses(queue) {
  globalThis.fetch = async (url, options = {}) => {
    const entry = queue.shift();
    assert.ok(entry, `Unexpected request: ${url}`);
    assert.equal(url, entry.url);
    if (entry.check) entry.check(options);
    return new Response(entry.status === 204 ? null : JSON.stringify(entry.body), { status: entry.status ?? 200 });
  };
  return () => assert.equal(queue.length, 0);
}
test('login maps access_token and failed login preserves error without redirect', async () => {
  const done = responses([
    { url: '/api/auth/login', body: { access_token: 'valid-token', user: { id: 'u' } }, check: o => assert.deepEqual(JSON.parse(o.body), { username: 'name', password: 'pw' }) },
    { url: '/api/auth/login', status: 401, body: { detail: 'Incorrect credentials' } },
  ]);
  const result = await api.authApi.login({ username: 'name', password: 'pw' });
  assert.equal(result.data.token, 'valid-token');
  window.location.href = '/login?next=editor';
  await assert.rejects(api.authApi.login({ username: 'name', password: 'wrong' }), /Incorrect credentials/);
  assert.equal(window.location.href, '/login?next=editor');
  done();
});
test('workflow list loads all pages and maps publication status', async () => {
  const done = responses([
    { url: '/api/workflows?page=1&page_size=100', body: { workflows: [{ id: 'a', is_published: true }], total: 2 } },
    { url: '/api/workflows?page=2&page_size=100', body: { workflows: [{ id: 'b', is_published: false }], total: 2 } },
  ]);
  const { data } = await api.workflowApi.list();
  assert.deepEqual(data.map(w => w.status), ['published', 'draft']);
  done();
});
test('delete accepts empty response and includes authorization', async () => {
  storage.set('token', 'session');
  const done = responses([{ url: '/api/workflows/a', status: 204, check: o => { assert.equal(o.method, 'DELETE'); assert.equal(o.headers.Authorization, 'Bearer session'); } }]);
  assert.equal((await api.workflowApi.delete('a')).data, null);
  done();
});
test('templates decode stored JSON and imported workflow is fetched', async () => {
  const done = responses([
    { url: '/api/templates', body: { templates: [{ id: 't', tags: '["tag"]', nodes: '[]', edges: '[]', is_featured: true }] } },
    { url: '/api/templates/t/import', body: { id: 'w' } },
    { url: '/api/workflows/w', body: { id: 'w', nodes: [{ id: 'node' }], is_published: false } },
  ]);
  assert.deepEqual((await api.templateApi.list()).data[0].tags, ['tag']);
  assert.equal((await api.templateApi.importTemplate('t')).data.nodes[0].id, 'node');
  done();
});

test('execution sends input and normalizes durable final snapshots', async () => {
  const done = responses([
    { url: '/api/workflows/w/execute', body: { id: 'r' }, check: o => assert.deepEqual(JSON.parse(o.body), { input_data: { score: 2 }, max_model_requests: 7 }) },
    { url: '/api/workflows/w/runs/r', body: { id: 'r', status: 'completed', total_nodes: 1, completed_nodes: 1, snapshots: [{ node_id: 'n', input_data: '{"score":2}', output_data: 'true', error_message: null }] } },
  ]);
  assert.equal((await api.workflowApi.execute('w', { score: 2 }, 7)).data.run_id, 'r');
  const { data } = await api.workflowApi.getRun('w', 'r');
  assert.equal(data.metrics.completed_nodes, 1);
  assert.equal(data.snapshots[0].input.score, 2);
  assert.equal(data.snapshots[0].output.value, true);
  done();
});

test('lost execution response reuses request key and a later deliberate run gets a new key', async () => {
  const keys = [];
  globalThis.fetch = async (_url, options) => {
    keys.push(options.headers['Idempotency-Key']);
    if (keys.length === 1) throw new TypeError('Connection lost after server commit');
    return new Response(JSON.stringify({ id: 'durable-run' }));
  };
  assert.equal((await api.workflowApi.execute('lost', { text: 'private input' })).data.run_id, 'durable-run');
  assert.equal(keys[0], keys[1]);
  assert.equal(session.size, 0);
  await api.workflowApi.execute('lost', { text: 'private input' });
  assert.notEqual(keys[1], keys[2]);
});

test('unconfirmed submission survives retry and refuses changed input', async () => {
  const keys = [];
  globalThis.fetch = async (_url, options) => {
    keys.push(options.headers['Idempotency-Key']);
    throw new TypeError('offline');
  };
  await assert.rejects(api.workflowApi.execute('offline', { text: 'sensitive' }), /尚未确认/);
  assert.equal(keys.length, 2);
  assert.equal(keys[0], keys[1]);
  assert.ok([...session.values()].every(value => !value.includes('sensitive')));
  await assert.rejects(api.workflowApi.execute('offline', { text: 'changed' }), /上次提交/);
  assert.equal(keys.length, 2);
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.headers['Idempotency-Key'], keys[0]);
    return new Response(JSON.stringify({ id: 'original' }));
  };
  assert.equal((await api.workflowApi.execute('offline', { text: 'sensitive' })).data.run_id, 'original');
  assert.equal(session.size, 0);
});

test('rate limit after ambiguous first attempt cannot discard its durable request key', async () => {
  const keys = [];
  globalThis.fetch = async (_url, options) => {
    keys.push(options.headers['Idempotency-Key']);
    if (keys.length === 1) throw new TypeError('response lost');
    return new Response(JSON.stringify({ detail: 'rate limited' }), { status: 429 });
  };
  await assert.rejects(api.workflowApi.execute('limited', { x: 1 }), /rate limited/);
  assert.equal(session.size, 1);
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.headers['Idempotency-Key'], keys[0]);
    return new Response(JSON.stringify({ id: 'first-run' }));
  };
  await api.workflowApi.execute('limited', { x: 1 });
  assert.equal(session.size, 0);
});

test('simultaneous identical submissions share one request, changed intent cannot join it', async () => {
  let resolve;
  let requests = 0;
  const response = new Promise(done => { resolve = done; });
  globalThis.fetch = async () => { requests++; return response; };
  const first = api.workflowApi.execute('concurrent', { x: 1 });
  while (!requests) await new Promise(done => setTimeout(done, 1));
  const duplicate = api.workflowApi.execute('concurrent', { x: 1 });
  await assert.rejects(api.workflowApi.execute('concurrent', { x: 2 }), /尚未确认/);
  resolve(new Response(JSON.stringify({ id: 'one' })));
  assert.deepEqual(await Promise.all([first, duplicate]), [{ data: { run_id: 'one' } }, { data: { run_id: 'one' } }]);
  assert.equal(requests, 1);
});

test('pending request survives object key reordering and refreshed login token for the same account', async () => {
  storage.set('user', JSON.stringify({ id: 'same-user' }));
  let key;
  globalThis.fetch = async (_url, options) => {
    key = options.headers['Idempotency-Key'];
    throw new TypeError('lost');
  };
  await assert.rejects(api.workflowApi.execute('refresh', { b: 2, a: { y: 2, x: 1 } }), /尚未确认/);
  storage.set('token', 'renewed-session');
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.headers['Idempotency-Key'], key);
    return new Response(JSON.stringify({ id: 'original-run' }));
  };
  await api.workflowApi.execute('refresh', { a: { x: 1, y: 2 }, b: 2 });
  assert.equal(session.size, 0);
  storage.delete('user');
});

test('publish and restore use server paths and snapshot response', async () => {
  const done = responses([
    { url: '/api/workflows/w/publish', body: { api_path: 'my-flow' }, check: o => assert.deepEqual(JSON.parse(o.body), { api_path: 'my-flow' }) },
    { url: '/api/workflows/w/versions', body: { versions: [{ version: 1, nodes: [{ id: 'saved' }] }] } },
    { url: '/api/workflows/w/rollback/1', body: { id: 'w', version: 3, is_published: false, nodes: [{ id: 'saved' }] } },
  ]);
  assert.equal((await api.workflowApi.publish('w', { api_path: 'my-flow' })).data.api_path, 'my-flow');
  assert.equal((await api.workflowApi.getVersions('w')).data[0].nodes[0].id, 'saved');
  const { data } = await api.workflowApi.rollback('w', 1);
  assert.equal(data.version, 3);
  assert.equal(data.status, 'draft');
  done();
});

test('resume uses the saved run and report credentials never enter browser storage', async()=>{
  const sent=[];const original=globalThis.fetch;
  try{
    globalThis.fetch=async(url,options={})=>{sent.push({url,options});return Response.json({id:'connection',has_token:true});};
    await api.workflowApi.control('w','r','resume');
    assert.equal(sent[0].url,'/api/workflows/w/runs/r/control/resume');
    assert.equal(sent[0].options.body,undefined);
    const secret='agreport_fixture_secret';
    await api.serviceApi.create('report',secret);
    assert.equal(JSON.parse(sent[1].options.body).token,secret);
    assert.ok(![...storage.values(),...session.values()].includes(secret));
  }finally{globalThis.fetch=original;}
});
