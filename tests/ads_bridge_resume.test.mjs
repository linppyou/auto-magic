import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../deploy/automa/extension/ads-bridge.js', import.meta.url), 'utf8');
const original = { frameId: 0, documentId: 'doc', url: 'https://ads.google.com/aw/policy/account?hl=en' };

function fixture(frame) {
  const calls = [];
  const context = {
    URL,
    chrome: {
      storage: { session: { async set() {} } },
      runtime: { getURL: path => path, onConnect: { addListener() {} } },
      webNavigation: {
        async getAllFrames({ tabId }) {
          calls.push(['inspect', tabId]);
          if (frame instanceof Error) throw frame;
          return frame ? [frame] : [];
        },
      },
      tabs: {
        async create({ url }) {
          calls.push(['create', url]);
          return { id: 91 };
        },
        async sendMessage(tabId, request, target) {
          calls.push(['send', tabId, target.documentId]);
          return { stage: 'verification' };
        },
      },
    },
  };
  runInNewContext(source, context);
  return { calls, send: context.autoMagicAds };
}

const read = { op: 'page', request: { mode: 'check', action: 'read' } };
const start = { op: 'start', tab: 12, mode: 'resume', requireExisting: true };

for (const [description, frame] of [
  ['closed', new Error('No such tab')],
  ['empty', null],
  ['child frame only', { ...original, frameId: 2 }],
  ['unavailable document', { ...original, documentId: '' }],
  ['invalid URL', { ...original, url: 'invalid' }],
  ['different origin', { ...original, url: 'https://ads.google.com.invalid/aw/overview' }],
  ['unrelated Ads page', { ...original, url: 'https://ads.google.com/aw/billing' }],
  ['lookalike path', { ...original, url: 'https://ads.google.com/aw-other' }],
]) {
  test('Bound resume rejects ' + description + ' without opening a replacement', async () => {
    const { calls, send } = fixture(frame);
    assert.equal((await send(start)).error, 'missing-tab');
    assert.equal((await send(read)).error, 'missing-tab');
    assert.deepEqual(calls, [['inspect', 12]]);
  });
}

test('A missing tab ID cannot fall back to Gmail or a previous binding', async () => {
  const { calls, send } = fixture(original);
  assert.equal((await send(start)).tab, 12);
  for (const tab of [undefined, null, '12', 0, -1]) {
    assert.equal((await send({ ...start, tab, mode: 'create' })).error, 'missing-tab');
    assert.equal((await send(read)).error, 'missing-tab');
  }
  assert.deepEqual(calls, [['inspect', 12]]);
});

test('Bound resume only forwards to the original Ads document', async () => {
  for (const path of ['/aw/policy/account?hl=en', '/aw/signup/aboutyourbusiness', '/aw/overview', '/signup']) {
    const { calls, send } = fixture({ ...original, url: 'https://ads.google.com' + path });
    const result = await send(start);
    assert.equal(result.ok, true);
    assert.equal(result.tab, 12);
    assert.equal((await send(read)).documentId, 'doc');
    assert.deepEqual(calls, [['inspect', 12], ['inspect', 12], ['send', 12, 'doc']]);
  }
});

test('Default start still permits a fresh overview if the old tab closed', async () => {
  const { calls, send } = fixture(null);
  assert.equal((await send({ op: 'start', mode: 'check', tab: 12 })).tab, 91);
  assert.deepEqual(calls, [['inspect', 12], ['create', 'https://ads.google.com/aw/overview?hl=en']]);
});

test('Project Dashboard landing is accepted only for its own project before opening library', async () => {
  const calls = [];
  const target = { email: 'member@example.test', cid: '1234567890', project: 'gmc-ads-abcdef012345' };
  const framesBy = {
    12: [{ frameId: 0, documentId: 'usersdoc', url: 'https://ads.google.com/aw/accountaccess/users?hl=en' }],
    13: [{ frameId: 0, documentId: 'dashdoc',
      url: 'https://console.cloud.google.com/home/dashboard?authuser=0&hl=en&project=' + target.project + '&supportedpurview=project,folder' }],
  };
  const context = {
    URL,
    chrome: {
      storage: { session: { async set() {} } },
      runtime: { getURL: path => path, onConnect: { addListener() {} } },
      webNavigation: { async getAllFrames({ tabId }) { return framesBy[tabId] || []; } },
      tabs: {
        async update(id, options) { calls.push(['update', id, options.url]); return { id }; },
        async create() { throw new Error('must not create a replacement tab'); },
        async sendMessage(tabId, request, options) {
          calls.push(['sendMessage', tabId, request.type, options.documentId]);
          if (request.type === 'auto-magic:api-setup') return { state: 'admin' };
          return { state: 'loading' };
        },
      },
    },
  };
  runInNewContext(source, context);
  const users = await context.autoMagicAds({ op: 'api', action: 'users', target, tab: 12 });
  assert.equal(users.state, 'admin');
  assert.equal(users.adminId, 'usersdoc');
  assert.equal(users.tab, 12);
  const opened = await context.autoMagicAds({
    op: 'api', action: 'open', screen: 'library', target, tab: 12, cloudTab: 13, adminId: 'usersdoc',
  });
  assert.equal(opened.state, 'opened');
  assert.equal(opened.cloudTab, 13);
  const updates = calls.filter(call => call[0] === 'update');
  assert.equal(updates.length, 1);
  const destination = new URL(updates[0][2]);
  assert.equal(destination.pathname, '/apis/library/googleads.googleapis.com');
  assert.equal(destination.searchParams.get('project'), target.project);
  // Any other project's Dashboard is a cross-project mismatch and must not navigate.
  framesBy[13][0].url = framesBy[13][0].url.replace(target.project, 'gmc-ads-other000000');
  const rejected = await context.autoMagicAds({
    op: 'api', action: 'open', screen: 'library', target, tab: 12, cloudTab: 13, adminId: 'usersdoc',
  });
  assert.equal(rejected.state, 'mismatch');
  assert.equal(calls.filter(call => call[0] === 'update').length, 1);
});
