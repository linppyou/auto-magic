import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const extension = name => readFileSync(new URL('../deploy/automa/extension/' + name, import.meta.url), 'utf8');
const origin = 'https://accounts.google.com';
const email = 'member@example.test';
const runtimeId = 'test';
const getURL = path => 'chrome-extension://test/' + path;
const sender = { id: runtimeId, url: getURL('auto-magic.html') };
const paths = {
  chooser: 'accountchooser', identifier: 'identifier', password: 'challenge/pwd',
  authenticator: 'challenge/selection', totp: 'challenge/totp',
};
const next = { identifier: 'identifierNext', password: 'passwordNext', totp: 'totpNext' };
const values = { identifier: email, password: 'synthetic-password', totp: '001234' };
const signIn = step => origin + '/v3/signin/' + paths[step];

function loginPage(step, options = {}) {
  let receive;
  let clicks = 0;
  const chosen = [];
  const element = data => ({
    textContent: '', getClientRects: () => [{}], closest: () => null,
    matches: () => false, getAttribute: () => null, contains: () => false, ...data,
  });
  class Input {
    constructor() { Object.assign(this, element({ contents: '' })); }
    get value() { return this.contents; }
    set value(value) { this.contents = value; }
    dispatchEvent() {}
  }
  const input = new Input();
  const button = element({ click() { clicks++; } });
  const proof = options.noProfile ? [] : [element({ textContent: options.account ?? email })];
  if (options.conflict) proof.push(element({ getAttribute: () => 'other@example.test' }));
  const chips = (options.chips || []).map(({ text = email, label = text, hidden = false }) => {
    const link = element({
      innerText: text,
      getAttribute: key => key === 'aria-label' ? 'Switch account, ' + label : null,
    });
    return element({
      innerText: text, parentElement: link,
      closest: selector => selector === '[role=link]' ? link : null,
      getClientRects: () => hidden ? [] : [{}],
    });
  });
  const choices = (options.choices ?? []).map(({ account, label, type, alternate }) => {
    const choice = element({
      textContent: label || account || '',
      getAttribute: key => key === 'data-identifier' ? account : null,
      closest(selector) {
        return selector.includes('[role=button]') || (selector === '[data-challengetype]' && type) ? this : null;
      },
      click() { clicks++; chosen.push(account || label); },
    });
    if (alternate) choice.textContent = alternate;
    return choice;
  });
  const document = {
    readyState: 'complete',
    querySelectorAll(selector) {
      if (selector.startsWith('input')) return options.duplicate ? [input, new Input()] : [input];
      if (selector.startsWith('#' + next[step])) return [button];
      if (selector.startsWith('#profileIdentifier')) return proof;
      if (selector === 'main [role=link][aria-label] [jsname="bQIQze"]') return chips;
      if (selector === '[data-identifier],[data-email]' || selector.endsWith(',[data-challengetype]')) return choices;
      if (options.blocked && selector.startsWith('h1')) return [element({ textContent: "Couldn't sign you in" })];
      return [];
    },
  };
  const context = {
    location: new URL(options.url ?? signIn(step)), document, HTMLInputElement: Input, Event,
    getComputedStyle: () => ({ visibility: 'visible' }),
    chrome: { runtime: { id: runtimeId, getURL, onMessage: { addListener(handler) { receive = handler; } } } },
  };
  context.window = context;
  context.top = options.child ? {} : context;
  runInNewContext(extension('google-login.js'), context);
  function inspectReply(action, override = {}, from = sender) {
    let response;
    receive?.({ type: 'auto-magic:google-login', step, action, email, value: values[step], ...override },
      from, reply => { response = reply; });
    return response;
  }
  const send = (...args) => inspectReply(...args)?.state;
  return { send, inspectReply, input, clicks: () => clicks, chosen, chips };
}

for (const step of Object.keys(values)) {
  test(`Google ${step} is submitted once when the exact visible control is bound`, () => {
    const page = loginPage(step);
    assert.equal(page.send('read'), step);
    assert.equal(page.input.value, '');
    assert.equal(page.send('submit'), 'submitted');
    assert.equal(page.input.value, values[step]);
    assert.equal(page.send('submit'), 'manual');
    assert.equal(page.clicks(), 1);
  });
}

test('Other Google challenges, mismatched accounts and ambiguous forms remain manual', () => {
  for (const options of [
    { account: 'wrong@example.test' }, { conflict: true }, { duplicate: true }, { blocked: true },
    { url: origin + '/v3/signin/challenge/selection' },
  ]) {
    const page = loginPage('totp', options);
    assert.equal(page.send('read'), 'manual');
    assert.equal(page.send('submit'), 'manual');
    assert.equal(page.input.value, '');
    assert.equal(page.clicks(), 0);
  }
});

test('The password switcher must agree with its label and all visible account markers', () => {
  const good = loginPage('password', {
    noProfile: true, chips: [{ text: email.toUpperCase() }, { text: 'other@example.test', hidden: true }],
  });
  assert.equal(good.send('read'), 'password');
  good.chips[0].innerText = 'other@example.test';
  assert.equal(good.send('submit'), 'manual');
  assert.equal(good.input.value, '');
  assert.equal(good.clicks(), 0);
  const wrong = 'wrong@example.test';
  for (const [options, reason] of [
    [{ noProfile: true }, 'account-missing'],
    [{ noProfile: true, chips: [{ hidden: true }] }, 'account-missing'],
    [{ noProfile: true, chips: [{ label: 'Switch' }] }, 'account-missing'],
    [{ noProfile: true, chips: [{ label: 'other.' + email }] }, 'account-mismatch'],
    [{ noProfile: true, chips: [{ text: wrong }] }, 'account-mismatch'],
    [{ noProfile: true, chips: [{ label: email + ' ' + wrong }] }, 'account-ambiguous'],
    [{ noProfile: true, chips: [{}, { text: wrong }] }, 'account-ambiguous'],
    [{ account: wrong, chips: [{}] }, 'account-ambiguous'],
  ]) {
    const page = loginPage('password', options);
    const result = page.inspectReply('read');
    assert.deepEqual({ ...result }, { state: 'manual', reason });
    assert.equal(page.send('submit'), 'manual');
    assert.equal(page.input.value, '');
    assert.equal(page.clicks(), 0);
  }
});

test('Chooser clicks only one visible matching account and receives no credential', () => {
  const choices = [{ account: email }, { account: 'wrong@example.test' }, { label: 'Use another account' }];
  const page = loginPage('chooser', { choices });
  assert.equal(page.send('read'), 'chooser');
  assert.equal(page.send('submit', { value: 'unwanted-secret' }), 'manual');
  assert.equal(page.send('submit'), 'submitted');
  assert.deepEqual(page.chosen, [email]);
  for (const rejected of [
    choices.slice(1), [...choices, { account: email }], [{ account: email, alternate: 'wrong@example.test' }],
  ]) {
    const ambiguous = loginPage('chooser', { choices: rejected });
    assert.equal(ambiguous.send('read'), 'manual');
    assert.equal(ambiguous.send('submit'), 'manual');
    assert.equal(ambiguous.clicks(), 0);
  }
});

test('Selection clicks only the explicit Authenticator option for the proved account', () => {
  const choices = [
    { label: 'Tap Yes on your phone', type: true },
    { label: 'Get a verification code from the Google Authenticator app', type: true },
  ];
  const page = loginPage('authenticator', { choices });
  assert.equal(page.send('read'), 'authenticator');
  assert.equal(page.send('submit', { value: '' }), 'submitted');
  assert.deepEqual(page.chosen, [choices[1].label]);
  for (const options of [
    { choices: choices.slice(0, 1) }, { choices: [...choices, { label: 'Authenticator app', type: true }] },
    { choices, account: 'wrong@example.test' }, { choices, blocked: true },
    { choices, url: origin + '/v3/signin/challenge/dp' },
  ]) {
    const rejected = loginPage('authenticator', options);
    assert.equal(rejected.send('read'), 'manual');
    assert.equal(rejected.send('submit'), 'manual');
    assert.equal(rejected.clicks(), 0);
  }
});

test('The content script accepts only a current OTP from the private extension page', () => {
  const page = loginPage('totp');
  assert.equal(page.send('submit', {}, { ...sender, url: getURL('other.html') }), undefined);
  assert.equal(page.send('submit', { value: 'BASE32SEED' }), 'manual');
  assert.equal(loginPage('totp', { child: true }).send('read'), undefined);
  assert.equal(loginPage('totp', { url: 'https://accounts.google.com.invalid/v3/signin/challenge/totp' }).send('read'), undefined);
  assert.equal(page.clicks(), 0);
});

test('The Ads bridge only sends secrets to the current proved login document of its own tab', async () => {
  const calls = [];
  const frame = { frameId: 0, documentId: 'login-1', url: signIn('totp') };
  const context = {
    URL,
    chrome: {
      storage: { session: { async set() {} } },
      runtime: { getURL, onConnect: { addListener() {} } },
      webNavigation: { async getAllFrames() { return [frame]; } },
      tabs: {
        async create() { return { id: 12 }; },
        async sendMessage(tab, message, options) {
          calls.push([tab, options.documentId, message.action]);
          return { state: message.action === 'read' ? 'totp' : 'submitted' };
        },
      },
    },
  };
  runInNewContext(extension('ads-bridge.js'), context);
  const send = context.autoMagicAds;
  const read = { op: 'login', action: 'read', tab: 12, email };
  const submit = { ...read, action: 'submit', step: 'totp', value: values.totp };
  assert.equal((await send(read)).state, 'manual');
  assert.equal((await send({ op: 'start', mode: 'check', email })).tab, 12);
  assert.equal((await send(read)).state, 'manual');
  assert.equal((await send({ op: 'page', request: { action: 'read' } })).loginTab, 12);
  assert.equal((await send({ ...read, tab: 99 })).state, 'manual');
  assert.equal((await send({ ...read, email: 'wrong@example.test' })).state, 'manual');
  assert.equal((await send(read)).documentId, 'login-1');
  frame.documentId = 'login-2';
  assert.equal((await send({ ...submit, documentId: 'login-1' })).state, 'manual');
  assert.equal((await send(read)).documentId, 'login-2');
  assert.equal((await send({ ...submit, documentId: 'login-2' })).state, 'submitted');
  assert.equal((await send({ ...submit, documentId: 'login-2' })).state, 'manual');
  frame.url = 'https://ads.google.com/aw/overview';
  assert.equal((await send(read)).state, 'done');
  assert.deepEqual(calls, [[12, 'login-1', 'read'], [12, 'login-2', 'read'], [12, 'login-2', 'submit']]);
});

test('Bridge click-only steps reject credentials and omit empty values on the wire', async () => {
  const forwarded = [];
  const frame = { frameId: 0, documentId: 'choice', url: signIn('chooser') };
  const context = {
    URL,
    chrome: {
      storage: { session: { async set() {} } },
      runtime: { getURL, onConnect: { addListener() {} } },
      webNavigation: { async getAllFrames() { return [frame]; } },
      tabs: {
        async create() { return { id: 1 }; },
        async sendMessage(tab, message) {
          if (message.action === 'read') return { state: frame.documentId };
          forwarded.push([message.step, Object.hasOwn(message, 'value')]);
          return { state: 'submitted' };
        },
      },
    },
  };
  runInNewContext(extension('ads-bridge.js'), context);
  const send = context.autoMagicAds;
  await send({ op: 'start', mode: 'check', email });
  await send({ op: 'page', request: { action: 'read' } });
  const read = { op: 'login', action: 'read', tab: 1, email };
  for (const step of ['chooser', 'authenticator']) {
    frame.documentId = step;
    frame.url = signIn(step);
    assert.equal((await send(read)).state, step);
    const command = { ...read, action: 'submit', step, documentId: step };
    assert.equal((await send({ ...command, value: 'unwanted-secret' })).state, 'manual');
    assert.equal((await send({ ...command, value: '' })).state, 'submitted');
  }
  assert.deepEqual(forwarded, [['chooser', false], ['authenticator', false]]);
});

test('A login pause carries only the verified step and a recognized reason', async () => {
  let reason = 'account-missing';
  const context = {
    URL,
    chrome: {
      storage: { session: { async set() {} } },
      runtime: { getURL, onConnect: { addListener() {} } },
      webNavigation: {
        async getAllFrames() { return [{ frameId: 0, documentId: 'fixture', url: signIn('password') }]; },
      },
      tabs: {
        async create() { return { id: 1 }; },
        async sendMessage() { return { state: 'manual', reason, email, message: 'private' }; },
      },
    },
  };
  runInNewContext(extension('ads-bridge.js'), context);
  const send = context.autoMagicAds;
  await send({ op: 'start', mode: 'check', email });
  await send({ op: 'page', request: { action: 'read' } });
  const read = { op: 'login', action: 'read', tab: 1, email };
  assert.deepEqual({ ...await send(read) }, { state: 'manual', step: 'password', reason });
  reason = email;
  assert.deepEqual({ ...await send(read) }, { state: 'manual', step: 'password', reason: 'login-unconfirmed' });
});

test('New signup opens the Google sign-in entry and reuses its tab for Gmail', async () => {
  let opened = 0;
  let now = 0;
  const navigations = [];
  const frame = { frameId: 0, documentId: 'login', url: 'about:blank' };
  function navigate(url = 'about:blank') {
    frame.url = url;
    if (url === 'about:blank') return;
    const destination = new URL(url);
    navigations.push(destination);
    if (destination.origin === origin && destination.pathname === '/ServiceLogin') {
      frame.url = signIn('identifier');
    }
  }
  const context = {
    URL,
    URLSearchParams,
    Date: { now: () => now },
    setTimeout(callback, ms) { now += ms; callback(); },
    chrome: {
      storage: { session: { async set() {} } },
      runtime: { getURL, onConnect: { addListener() {} } },
      webNavigation: {
        async getAllFrames({ tabId }) {
          assert.equal(tabId, 1);
          return [frame];
        },
      },
      tabs: {
        async create({ url } = {}) {
          navigate(url);
          return { id: ++opened };
        },
        async update(tab, { url }) {
          assert.equal(tab, 1);
          navigate(url);
        },
        async sendMessage(tab, request) {
          assert.equal(tab, 1);
          assert.equal(request.type, 'auto-magic:gmail-display-language');
          assert.equal(request.email, email);
          return { mismatch: true };
        },
      },
    },
  };
  runInNewContext(extension('ads-bridge.js'), context);
  const send = context.autoMagicAds;
  const start = { op: 'start', mode: 'create', email };
  const waiting = await send(start);
  assert.equal(waiting.error, 'sign-in');
  assert.equal(waiting.loginTab, 1);
  assert.equal(navigations.length, 1);
  const [entry] = navigations;
  assert.equal(entry.origin + entry.pathname, origin + '/ServiceLogin');
  assert.equal(entry.searchParams.get('service'), 'mail');
  assert.equal(entry.searchParams.get('continue'), 'https://mail.google.com/mail/');
  assert.equal((await send(start)).loginTab, 1);
  frame.url = 'https://mail.google.com/mail/u/1/';
  assert.equal((await send({ op: 'login', action: 'read', tab: 1, email })).state, 'done');
  assert.equal((await send(start)).error, 'identity-mismatch');
  assert.equal(opened, 1);
  assert.equal(navigations.length, 1);
});

test('A recreated Ads bridge verifies the Gmail account in the saved sign-in tab', async () => {
  const loginTab = 17;
  const adsTab = 18;
  const frames = [
    { frameId: 0, documentId: 'mail', url: 'https://mail.google.com/mail/u/1/' },
    { frameId: 3, parentFrameId: 0, url: 'https://ogs.google.com/u/1/widget/app' },
  ];
  for (const matches of [true, false]) {
    let now = 0;
    let track;
    const messages = [];
    const context = {
      URL,
      URLSearchParams,
      Date: { now: () => now },
      setTimeout(callback, ms) { now += ms; callback(); },
      chrome: {
        storage: { session: { async set() {} } },
        runtime: { getURL, onConnect: { addListener() {} } },
        webNavigation: {
          async getAllFrames({ tabId }) {
            assert.equal(tabId, loginTab);
            return frames;
          },
          onCreatedNavigationTarget: {
            addListener(listener) { track = listener; },
            removeListener(listener) { assert.equal(listener, track); },
          },
        },
        tabs: {
          async create() { assert.fail('The saved tab is already open'); },
          async update() { assert.fail('The saved mailbox is ready to be checked'); },
          async sendMessage(tab, request, { frameId }) {
            assert.equal(tab, loginTab);
            messages.push(request.type);
            if (request.type === 'auto-magic:google-ads-tile') {
              assert.equal(frameId, 3);
              track({ sourceTabId: loginTab, sourceFrameId: 3, tabId: adsTab });
              return { clicked: true };
            }
            assert.equal(request.email, email);
            assert.equal(request.account, '/mail/u/1/');
            if (request.type === 'auto-magic:gmail-display-language') {
              return matches ? { language: 'en-US' } : { mismatch: true };
            }
            assert.equal(request.type, 'auto-magic:google-apps-menu');
            return { opened: true };
          },
        },
      },
    };
    runInNewContext(extension('ads-bridge.js'), context);
    const result = await context.autoMagicAds({ op: 'start', mode: 'create', email, loginTab });
    if (matches) {
      assert.equal(result.ok, true);
      assert.equal(result.tab, adsTab);
      assert.deepEqual(Array.from(result.mailSteps, item => item.name), [
        'gmail.entry', 'gmail.language', 'gmail.menu', 'gmail.ads', 'gmail.tab',
      ]);
      assert.deepEqual(messages, [
        'auto-magic:gmail-display-language', 'auto-magic:google-apps-menu', 'auto-magic:google-ads-tile',
      ]);
    } else {
      assert.equal(result.error, 'identity-mismatch');
      assert.deepEqual(messages, ['auto-magic:gmail-display-language']);
    }
  }
});
