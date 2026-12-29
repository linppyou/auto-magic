import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const fixtures = JSON.parse(readFileSync(new URL('fixtures/ads-cloud.json', import.meta.url), 'utf8'));
const script = readFileSync(new URL('../deploy/automa/extension/ads-cloud.js', import.meta.url), 'utf8');
const contextSource = readFileSync(new URL('../deploy/automa/extension/ads-context.js', import.meta.url), 'utf8');
const { account, project, routes } = fixtures;
const type = 'auto-magic:ads-cloud';
const origin = 'https://console.cloud.google.com';
const sender = { id: 'test', url: 'chrome-extension://test/auto-magic.html' };

function simulate(page) {
  const clicks = [];
  let listen;
  const runtime = {
    id: sender.id, getURL: name => 'chrome-extension://test/' + name,
    onMessage: { addListener(listener) { listen = listener; } },
  };
  const element = ({ text = '', label = '', tag = 'button', hidden, disabled, throws, promo = false }) => ({
    innerText: text, isConnected: true,
    getClientRects: () => hidden ? [] : [{}],
    getRootNode: () => null,
    matches: selector => selector === ':disabled' ? disabled
      : (promo ? (selector.includes('[role=alertdialog]') || selector === '.ft-message-bar') : selector.split(',').includes(tag)),
    closest: selector => disabled && selector.includes('disabled') ? {} : null,
    getAttribute: key => key === 'aria-label' ? label : null,
    click() {
      clicks.push(text);
      if (throws) throw new Error('fixture error ' + account);
    },
  });
  const avatar = element({ label: 'Google Account: Operator (' + account + ')' });
  const active = element({ label: 'Select a project: ' + project, text: project });
  const nodes = (page.buttons || []).map(b => element(typeof b === 'string' ? { text: b } : b));
  if (page.dialog) nodes.push(element({ tag: 'mat-dialog-container' }));
  if (page.promo) nodes.push(element({ tag: 'div', promo: true, text: 'Start your Free Trial with $300 in credit.' }));
  const header = { querySelectorAll: () => [avatar, active] };
  const document = {
    readyState: 'complete',
    body: { innerText: ['Google Ads API', page.body || '', ...nodes.map(b => b.innerText)].join('\n') },
    querySelectorAll: () => [{ ...element({ tag: 'div' }), shadowRoot: header }, ...nodes],
  };
  const location = { href: origin + routes[page.route || 'overview'] + '?project=' + project };
  const browser = { chrome: { runtime }, document, location, URL, getComputedStyle: () => ({ visibility: 'visible' }) };
  browser.window = browser;
  browser.top = browser;
  vm.runInNewContext(contextSource + '\n' + script, browser, { timeout: 1000 });
  function send(action, overrides = {}, from = sender) {
    let result;
    listen({ type, email: account, project, action, ...overrides }, from, reply => {
      assert.deepEqual(Object.keys(reply), ['state']);
      result = reply.state;
    });
    return result;
  }
  return { send, clicks, nodes, document, location, browser, avatar, active, element };
}

for (const example of fixtures.examples) {
  test('Cloud access / ' + example.name, () => {
    const { send, clicks } = simulate(example);
    assert.equal(send('read'), example.state);
    assert.equal(clicks.length, 0);
    for (const action of ['enable', 'apply']) {
      if (example.click === action) {
        assert.equal(send(action), 'clicked');
        assert.equal(send(action), 'unknown');
      } else {
        assert.notEqual(send(action), 'clicked');
      }
    }
    assert.equal(clicks.length, example.click ? 1 : 0);
  });
}

test('Conflicting project controls cannot report approved state or dispatch writes', () => {
  const page = fixtures.examples.find(e => e.state === 'approved' && e.body.includes('Explorer'));
  const m = simulate(page);
  assert.equal(m.send('read'), 'approved');
  m.nodes.push(m.element({ tag: 'button', text: 'other-local', label: 'Current project: other-local' }));
  assert.ok(['mismatch', 'unknown', 'loading'].includes(m.send('read')));
  assert.equal(m.clicks.length, 0);
});

test('Cloud access requires the exact extension bridge, top-level HTTPS route and unique project query', () => {
  const { send, clicks, location, browser } = simulate(fixtures.examples[0]);
  assert.equal(send('enable', {}, { ...sender, id: 'another' }), undefined);
  assert.equal(send('enable', {}, { ...sender, url: sender.url + '?id=1' }), undefined);
  assert.equal(send('enable', { type: 'other' }), undefined);
  assert.equal(send('disable'), 'unknown');
  const url = location.href;
  for (const address of [
    url.replace('https:', 'http:'), url.replace('.com/', '.com.example.test/'),
    url.replace('.com/', '.com:8000/'), url + '&project=' + project,
    url.replace(project, 'other-local'), url.split('?')[0], url.replace('?', '/fake?'),
  ]) {
    location.href = address;
    assert.equal(send('enable'), 'mismatch');
  }
  location.href = url;
  browser.top = {};
  assert.equal(send('enable'), 'mismatch');
  assert.deepEqual(clicks, []);
});

test('Cloud access rechecks account, project, transition state and candidate button on every message', () => {
  const { send, clicks, nodes, document, active, avatar, element } = simulate(fixtures.examples[0]);
  assert.equal(send('read'), 'disabled');
  assert.equal(send('enable', { email: 'other@example.test' }), 'mismatch');
  assert.equal(send('enable', { project: 'other-local' }), 'mismatch');
  nodes.push(element({ label: 'Google Account: Another (other@example.test)' }));
  assert.equal(send('enable'), 'mismatch');
  nodes.pop();
  nodes.push(element({ label: 'Current project: other-local', text: 'other-local' }));
  assert.equal(send('enable'), 'mismatch');
  nodes.pop();
  active.isConnected = false;
  assert.equal(send('enable'), 'mismatch');
  active.isConnected = true;
  avatar.isConnected = false;
  assert.equal(send('enable'), 'mismatch');
  avatar.isConnected = true;
  document.readyState = 'interactive';
  assert.equal(send('enable'), 'loading');
  document.readyState = 'complete';
  document.body.innerText = 'Different service';
  assert.equal(send('enable'), 'unknown');
  document.body.innerText = 'Google Ads API';
  nodes[0] = element({ text: 'Enable', hidden: true });
  assert.equal(send('enable'), 'unknown');
  assert.equal(clicks.length, 0);
  nodes[0] = element({ text: 'Enable', throws: true });
  assert.equal(send('enable'), 'unknown');
  assert.equal(send('enable'), 'unknown');
  assert.deepEqual(clicks, ['Enable']);
});
