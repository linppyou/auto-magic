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

test('Outer billing stays bound to the Ads document and only probes a passive payment frame', async () => {
  const main = { ...original, url: 'https://ads.google.com/aw/signup/billing?hl=en' };
  const iframe = {
    frameId: 1, parentFrameId: 0, parentDocumentId: main.documentId,
    documentId: 'payment-frame', url: 'https://payments.google.com/payments/modaliframe',
  };
  const target = { email: 'member@example.test', cid: '1234567890' };
  const passive = { stage: 'billing', error: 'control-missing', outerBilling: true };
  let frameState = passive;
  const calls = [];
  const context = {
    URL,
    chrome: {
      storage: { session: { async set() {} } },
      runtime: { getURL: path => path, onConnect: { addListener() {} } },
      webNavigation: { async getAllFrames() { return [main, iframe]; } },
      tabs: {
        async sendMessage(tab, request, { documentId }) {
          if (request.frameProbe) return { frameUrl: iframe.url, identity: target };
          calls.push({ documentId, ...request });
          if (documentId === iframe.documentId) return frameState;
          return { stage: 'billing', changed: request.action === 'advance' };
        },
      },
    },
  };
  runInNewContext(source, context);
  const send = context.autoMagicAds;
  assert.equal((await send(start)).ok, true);
  const initial = await send({ op: 'page', request: { mode: 'resume', action: 'read', params: target } });
  assert.equal(initial.documentId, main.documentId);
  assert.equal(initial.paymentDocument, undefined);
  assert.equal(calls.at(-1).allowOuterBilling, true);

  const bound = { op: 'page', documentId: main.documentId };
  const params = { ...target, billing: { zip: '12345' } };
  for (const action of ['read', 'advance']) {
    calls.length = 0;
    await send({ ...bound, request: { mode: 'resume', action, params } });
    assert.equal(calls.length, 2);
    assert.equal(calls[0].documentId, iframe.documentId);
    assert.equal(calls[0].action, 'read');
    assert.equal(calls[0].probeOnly, true);
    assert.deepEqual(Object.keys(calls[0].params), []);
    assert.equal(calls[1].documentId, main.documentId);
    assert.equal(calls[1].action, action);
    assert.equal(calls[1].allowOuterBilling, true);
  }

  calls.length = 0;
  frameState = { stage: 'payment' };
  const advance = { mode: 'resume', action: 'advance', params };
  assert.equal((await send({ ...bound, request: advance })).error, 'page-changed');
  assert.deepEqual(calls.map(call => call.documentId), [iframe.documentId]);

  calls.length = 0;
  frameState = passive;
  const framed = { ...bound, paymentDocument: iframe.documentId };
  assert.equal((await send({ ...framed, request: { ...advance, action: 'read' } })).error, 'page-changed');
  assert.deepEqual(calls.map(call => call.documentId), [iframe.documentId]);
});

const recoveryTarget = { email: 'mem.ber@gmail.com', cid: '1234567890' };
const recover = { op: 'recover-intro', target: recoveryTarget };
const business = {
  frameId: 0, documentId: 'business-doc', url: 'https://ads.google.com/aw/signup/aboutyourbusiness?hl=en',
};
const businessProof = { stage: 'business', account: 'signup', identity: recoveryTarget };

function recoveryFixture({ tabs = [{ id: 12 }], frames = { 12: business }, probe = () => businessProof, create } = {}) {
  const sent = [];
  const context = {
    URL,
    chrome: {
      runtime: { getURL: path => path, onConnect: { addListener() {} } },
      webNavigation: { async getAllFrames({ tabId }) { return frames[tabId] ? [frames[tabId]] : []; } },
      tabs: {
        create,
        async query(options) {
          assert.deepEqual(Object.keys(options), []);
          return tabs;
        },
        async sendMessage(tab, request, target) {
          sent.push([tab, JSON.parse(JSON.stringify(request)), target.documentId]);
          assert.equal(request.action, 'read');
          return probe();
        },
      },
    },
  };
  runInNewContext(source, context);
  return { sent, send: context.autoMagicAds };
}

test('Intro recovery uses only a unique existing official business tab and binds its document', async () => {
  const frames = {
    12: { ...business },
    13: { ...original },
    14: { ...business, url: 'https://ads.google.com.invalid/aw/signup/aboutyourbusiness' },
    15: { ...business, url: 'https://wrong@ads.google.com/aw/signup/business' },
    16: { ...business, url: 'https://ads.google.com/aw/signup/business/other' },
  };
  const { send, sent } = recoveryFixture({ tabs: Object.keys(frames).map(id => ({ id: Number(id) })), frames });
  assert.deepEqual({ ...await send(recover) }, { ok: true, tab: 12, documentId: 'business-doc' });
  assert.deepEqual(sent, [[12, {
    type: 'auto-magic:ads-signup', mode: 'check', action: 'read', probeOnly: true, params: recoveryTarget,
  }, 'business-doc']]);
  const readback = await send({ ...read, documentId: 'business-doc' });
  assert.equal(readback.documentId, 'business-doc');
  assert.equal(readback.stage, 'business');
  assert.equal((await send(recover)).error, 'recovery-context');
  frames[12] = { ...business, url: 'https://accounts.google.com/v3/signin/identifier' };
  const login = await send(read);
  assert.equal(login.error, 'sign-in');
  assert.equal(login.loginTab, undefined);
});

test('Intro recovery leaves the bridge unbound when the existing business tab is absent or ambiguous', async () => {
  for (const [options, expected] of [
    [{ tabs: [] }, 'recovery-page-missing'],
    [{ frames: { 12: { ...business, frameId: 4 } } }, 'recovery-page-missing'],
    [{ tabs: [{ id: 12, discarded: true }] }, 'page-unavailable'],
    [{ tabs: [{ id: 12 }, { id: 17, discarded: true }], frames: { 12: business, 17: business } }, 'ambiguous-tab'],
  ]) {
    const { send, sent } = recoveryFixture(options);
    assert.equal((await send(recover)).error, expected);
    assert.equal((await send(read)).error, 'missing-tab');
    assert.deepEqual(sent, []);
  }
});

test('Intro recovery requires explicit positive business and identity proof', async () => {
  for (const [proof, expected] of [
    [null, 'page-unavailable'],
    [{ stage: 'loading' }, 'page-unavailable'],
    [{ ...businessProof, error: 'identity-ambiguous' }, 'identity-ambiguous'],
    [{ ...businessProof, error: 'identity-missing' }, 'identity-missing'],
    [{ ...businessProof, identity: { ...recoveryTarget, cid: '9876543210' } }, 'identity-mismatch'],
    [{ ...businessProof, identity: { ...recoveryTarget, email: 'different@gmail.com' } }, 'identity-mismatch'],
    [{ ...businessProof, stage: 'intro' }, 'stage-changed'],
    [{ ...businessProof, account: 'existing' }, 'stage-changed'],
    [{ ...businessProof, manualVerification: true }, 'stage-changed'],
    [{ ...businessProof, billing: 'saved' }, 'stage-changed'],
  ]) {
    const { send, sent } = recoveryFixture({ probe: () => proof });
    assert.equal((await send(recover)).error, expected);
    assert.equal((await send(read)).error, 'missing-tab');
    assert.equal(sent.length, 1);
  }
});

test('Intro recovery rechecks the same tab, document, URL and unique candidate after the read', async () => {
  for (const [change, expected] of [
    [frames => { frames[12] = { ...business, documentId: 'replaced' }; }, 'page-changed'],
    [frames => { frames[12] = { ...business, url: business.url.replace('hl=en', 'hl=fr') }; }, 'page-changed'],
    [frames => { delete frames[12]; frames[17] = business; }, 'page-changed'],
    [frames => { frames[17] = business; }, 'ambiguous-tab'],
  ]) {
    const frames = { 12: business };
    const { send } = recoveryFixture({ tabs: [{ id: 12 }, { id: 17 }], frames, probe: () => {
      change(frames);
      return businessProof;
    } });
    assert.equal((await send(recover)).error, expected);
    assert.equal((await send(read)).error, 'missing-tab');
  }
});

test('Intro recovery does not inspect tabs without a known email and a saved customer ID', async () => {
  const { send, sent } = recoveryFixture();
  for (const target of [undefined, { ...recoveryTarget, email: '' }, { ...recoveryTarget, cid: '' },
    { ...recoveryTarget, cid: 1234567890 }]) {
    assert.equal((await send({ ...recover, target })).error, 'recovery-context');
  }
  assert.deepEqual(sent, []);
});

function returnedLogin(dst = '/aw/signup/aboutyourbusiness?ocid=123&authuser=0') {
  const login = new URL('https://accounts.google.com/v3/signin/identifier?service=adwords');
  const next = new URL('https://ads.google.com/nav/login');
  next.searchParams.set('dst', dst);
  login.searchParams.set('continue', next.href);
  return { ...business, url: login.href, documentId: 'recovery-login' };
}

test('Recovery permits the routed Ads sign-in and re-proves the resulting business document', async () => {
  const frames = { 12: returnedLogin() };
  const { send, sent } = recoveryFixture({ frames });
  assert.deepEqual({ ...await send(recover) }, { error: 'sign-in', loginTab: 12 });
  assert.deepEqual(sent, []);
  assert.equal((await send(read)).error, 'missing-tab');
  const login = { op: 'login', action: 'read', tab: 12, email: recoveryTarget.email };
  frames[12] = returnedLogin('/aw/signup/business?ocid=444');
  assert.equal((await send(login)).reason, 'login-context');
  frames[12] = business;
  assert.equal((await send(login)).state, 'done');
  assert.deepEqual({ ...await send(recover) }, { ok: true, tab: 12, documentId: 'business-doc' });
  assert.equal(sent[0][1].mode, 'check');
});

test('An unrelated login, duplicate destination or competing Ads tab cannot request a recovery login', async () => {
  const unrelated = new URL(returnedLogin().url);
  unrelated.searchParams.set('service', 'mail');
  const multiple = new URL(returnedLogin().url);
  multiple.searchParams.append('continue', 'https://ads.google.com/nav/login');
  for (const frame of [
    returnedLogin('https://ads.google.com.untrusted.test/aw/signup/business?ocid=2'),
    returnedLogin('/aw/signup/aboutyourbusiness'), returnedLogin('/aw/signup/billing?ocid=1'),
    returnedLogin('/aw/signup/business?ocid=1&ocid=2'), { ...business, url: unrelated.href },
    { ...business, url: multiple.href },
  ]) {
    const { send } = recoveryFixture({ frames: {12: frame} });
    assert.equal((await send(recover)).error, 'recovery-page-missing');
  }
  const conflicting = recoveryFixture({tabs:[{id:12},{id:13}], frames:{12:returnedLogin(),13:business}});
  assert.equal((await conflicting.send(recover)).error, 'ambiguous-tab');
});

test('A stored numeric business route can reopen once on a blank launch, never a different site', async () => {
  const frames = { 12: { ...business, url: 'chrome://newtab/' } };
  const opened = [];
  const { send } = recoveryFixture({ frames, create: async ({url}) => { opened.push(url); return {id: 14}; } });
  const restore = { path:'/aw/signup/aboutyourbusiness', ocid:'987', authuser:'0', subid:'omit' };
  assert.equal((await send({...recover, restore:{...restore,path:'//untrusted.test'}})).error, 'recovery-context');
  assert.equal((await send({...recover, restore})).error, 'page-unavailable');
  assert.equal((await send({...recover, restore})).error, 'recovery-page-missing');
  assert.deepEqual(opened, ['https://ads.google.com/aw/signup/aboutyourbusiness?ocid=987&authuser=0']);
  frames[12] = business;
  assert.equal((await send(recover)).error, 'page-changed');
});

test('API without a supplied CID binds the workspace picked on the original Ads tab', async () => {
  const email = 'member@example.test';
  const cid = '1234567890';
  const target = { email, cid: '', project: 'test-project' };
  const calls = [];
  const frame = { frameId: 0, documentId: 'accountdoc', url: 'https://ads.google.com/nav/selectaccount' };
  const context = {
    URL,
    chrome: {
      runtime: { getURL: path => path, onConnect: { addListener() {} } },
      webNavigation: { async getAllFrames() { return [frame]; } },
      tabs: {
        async update(tab, options) { calls.push(['update', tab, options.url]); },
        async sendMessage(tab, request, options) {
          calls.push(['read', tab, request.type, options.documentId]);
          return { stage: 'workspace', identity: { email, cid } };
        },
      },
    },
  };
  runInNewContext(source, context);
  const command = { op: 'api', action: 'users', resolveAccount: true, target, tab: 12 };
  assert.equal((await context.autoMagicAds(command)).state, 'select-account');
  assert.deepEqual(calls, []);

  frame.url = 'https://ads.google.com/aw/overview?ocid=34567&authuser=0';
  frame.documentId = 'workspacedoc';
  assert.equal((await context.autoMagicAds({ ...command, resolveAccount: false, target: { ...target, cid } })).state, 'mismatch');
  assert.deepEqual(calls, []);

  const opened = await context.autoMagicAds(command);
  assert.equal(opened.state, 'opened');
  assert.equal(opened.tab, 12);
  assert.equal(opened.cid, cid);
  assert.deepEqual(calls, [
    ['read', 12, 'auto-magic:ads-signup', 'workspacedoc'],
    ['update', 12, 'https://ads.google.com/aw/accountaccess/users?authuser=0&ocid=34567&hl=en'],
  ]);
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
