import assert from 'node:assert/strict';
import { createHash, webcrypto } from 'node:crypto';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const asset = name => readFileSync(new URL('../deploy/automa/extension/' + name, import.meta.url), 'utf8');
const template = asset('ads-onboarding.automa.json');
const admin = { op: 'admin', environment: 'fixture' };

function fixture(workflows) {
  const calls = [];
  const local = {
    async get() { return { workflows: structuredClone(workflows) }; },
    async set(data) { calls.push('store'); workflows = structuredClone(data.workflows); },
  };
  const scope = {
    crypto: webcrypto, TextEncoder,
    fetch: async path => {
      if (path === 'ads-before-ssn.automa.json') return {json:async()=>({isDisabled:true})};
      assert.equal(path, 'ads-onboarding.automa.json');
      return { json: async () => JSON.parse(template) };
    },
    chrome: {
      runtime: { getURL: path => path, onConnect: { addListener() {} } },
      storage: { local, session: { async set() {} } },
      tabs: { async query() { return []; } },
      windows: { async create(options) {
        calls.push(options.url);
        return { tabs: [{ id: 12 }] };
      } },
    },
  };
  runInNewContext(asset('ads-bridge.js'), scope);
  return { send: scope.autoMagicAds, calls, list: () => Object.values(workflows) };
}

for (const shape of ['array', 'map']) {
  test('Preserve legacy and changed Automa drafts in ' + shape + ' storage', async () => {
    const legacy = { id: 'auto-magic-ads-signup', name: 'previous draft' };
    const setup = fixture(shape === 'array' ? [legacy] : { [legacy.id]: legacy });
    const graph = JSON.parse(template).drawflow;
    const nodeIds = Object.fromEntries(graph.nodes.map(n => [n.label, n.id]));
    const nodes = graph.nodes.map(({id,label})=>({data:label==='trigger'?{type:'manual'}:label==='ads-review'?{intervalSeconds:15}:{},id,label}));
    const edges = graph.edges.map(({source,sourceHandle,target,targetHandle})=>({source,sourceHandle,target,targetHandle}));
    const digest = createHash('sha256').update(JSON.stringify({edges,nodes})).digest('hex');
    const command = {...admin,source:{version:'1.0.0', nodeIds,intervalSeconds:15,digest}};
    assert.equal((await setup.send(command)).editor, 12);
    assert.equal(setup.list().length, 3);
    assert.equal(setup.list()[1].isDisabled, true);
    setup.list()[2].drawflow.nodes.at(-1).data.intervalSeconds = 44;
    await setup.send(command);
    await setup.send(command);
    assert.equal(setup.list().length, 4);
    assert.deepEqual(setup.list()[0], legacy);
    assert.equal(setup.list()[2].drawflow.nodes.at(-1).data.intervalSeconds, 44);
    assert.equal(setup.list()[3].drawflow.nodes.at(-1).data.intervalSeconds, 15);
    assert.equal(setup.calls.filter(c => c === 'store').length, 2);
    assert.equal(setup.calls.at(-1), setup.calls.at(-2));
  });
}

test('Invalid catalog never falls back to the packaged flow or writes editor storage', async () => {
  const setup = fixture([]);
  const nodeIds = Object.fromEntries(JSON.parse(template).drawflow.nodes.map(n => [n.label, n.id]));
  const valid = { nodeIds, version: '1.2.3', intervalSeconds: 15, digest: '0'.repeat(64) };
  for (const change of [{}, { intervalSeconds: 1 }, { nodeIds: {} }, { version: 'draft' },
    { nodeIds: { ...nodeIds, 'ads-target': 'trigger' } }]) {
    const response = await setup.send({ ...admin, source: { ...valid, ...change } });
    assert.equal(response.error, 'catalog-mismatch');
  }
  assert.deepEqual(setup.calls, []);
});
