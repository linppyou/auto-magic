import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { BUTTON, FIELD } from '../deploy/automa/overlay/ads-signup.js';

const fixtures = JSON.parse(readFileSync(new URL('fixtures/ads-manual-verification.json', import.meta.url)));
const overlay = new URL('../deploy/automa/overlay/', import.meta.url);
const source = readFileSync(new URL('ads-signup-page.js', overlay), 'utf8')
  .replace("import controls from '@/utils/ads-actions.json';", 'const controls = {};')
  .replace('@/workflowEngine/ads-onboarding', new URL('ads-onboarding.js', overlay).href)
  .replace('./ads-signup.js', new URL('ads-signup.js', overlay).href);
globalThis.chrome = { runtime: { onMessage: { addListener() {} } } };
globalThis.window = {};
window.top = window;
globalThis.getComputedStyle = el => ({ visibility: 'visible', opacity: el.opacity ?? '1' });
const { handleSignup } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));

const eu = 'Start task for EU political ads';
const cid = '1234567890';
const request = overrides => handleSignup({
  mode: 'resume', action: 'read', params: { cid }, ...overrides,
});
const advance = () => request({ action: 'advance', expectedStage: 'verification' });

function element(name, attrs = {}) {
  return {
    innerText: name, isConnected: true, clicks: 0,
    getClientRects: () => [{}],
    getBoundingClientRect: () => ({ width: 60, height: 20 }),
    getAttribute(key) { return key === 'aria-label' ? this.label : null; },
    closest(selector) {
      if (selector.includes('aria-hidden') && this.hidden) return this;
      if (selector.includes('aria-disabled') && this.disabled) return this;
      return null;
    },
    contains(child) { return child.parentElement === this; },
    matches() { return false; },
    click() { this.clicks++; },
    ...attrs,
  };
}

function frame(src, attrs) {
  const el = element('', { src, ...attrs });
  Object.defineProperty(el, 'contentDocument', { get: () => assert.fail('cross-frame access') });
  return el;
}

function page({ text = 'Advertiser verification', buttons = [], frames = [], field, file } = {}) {
  globalThis.location = new URL('https://ads.google.com/aw/policy/account');
  globalThis.document = {
    title: '123-456-7890', documentElement: { lang: 'en' },
    querySelectorAll: selector => selector === 'iframe[src]' ? frames : [],
    body: {
      innerText: text,
      querySelectorAll(selector) {
        if (selector === BUTTON) return buttons;
        if (selector === FIELD && field) return [element('', { label: field })];
        if (selector === 'input[type="file"]' && file) return [element('')];
        if (selector === 'iframe[src]') return frames;
        return [];
      },
    },
  };
}

test('A labelled Material wrapper and its visible native button count as one action', async () => {
  const wrapper = element('Start task', { label: eu });
  const native = element('Start task', { parentElement: wrapper });
  page({ buttons: [wrapper, native, element(eu, { opacity: '0' }), element(eu, { hidden: true })] });
  assert.equal((await request()).stage, 'verification');
  assert.equal((await advance()).changed, true);
  assert.equal(native.clicks, 1);
  assert.equal(wrapper.clicks, 0);
});

test('Re-evaluate before clicking and stop if a second task appeared', async () => {
  const controls = [element(eu)];
  page({ buttons: controls });
  assert.equal((await request()).error, undefined);
  controls.push(element('Start task: organization'));
  assert.equal((await advance()).error, 'verification-ambiguous');
  assert.deepEqual(controls.map(el => el.clicks), [0, 0]);
});

test('Unknown or disabled tasks cannot be advanced', async () => {
  for (const [control, error] of [
    [element('Start task: unknown category'), 'verification-unknown'],
    [element(eu, { disabled: true }), 'control-disabled'],
  ]) {
    page({ buttons: [control] });
    assert.equal((await advance()).error, error);
    assert.equal(control.clicks, 0);
  }
});

for (const item of fixtures.manual) {
  test('Hand off without requesting personal data: ' + (item.button || item.field || item.text), async () => {
    const button = element(item.button || 'Submit');
    page({ ...item, buttons: [button] });
    for (const mode of ['check', 'resume']) {
      const status = await request({ mode });
      assert.equal(status.stage, 'verification');
      assert.equal(status.verification, 'required');
      assert.equal(status.manualVerification, true);
      assert.equal(status.needs, undefined);
      assert.equal(status.error, undefined);
    }
    assert.equal((await advance()).error, 'verification-manual');
    assert.equal(button.clicks, 0);
  });
}

test('Identity frames preempt the underlying page without passing URLs or accepting actions', async () => {
  for (const src of fixtures.frames) {
    page({ text: 'Identity verified', frames: [frame(src)] });
    for (const path of ['/aw/policy/account', '/aw/signup/aboutyourbusiness']) {
      location.pathname = path;
      const state = await request({ mode: 'check', manualFrameProbe: true });
      assert.equal(state.manualVerification, true);
      assert.equal(state.manualFrame, true);
      assert.equal(state.stage, 'verification');
      assert.equal(state.identity.cid, cid);
      assert.equal(JSON.stringify(state).includes('https:'), false);
      assert.equal((await request({ params: { cid: '9999999999' } })).error, 'identity-mismatch');
    }
    location.pathname = '/aw/policy/account';
    assert.equal((await advance()).error, 'verification-manual');
  }
});

test('Multiple visible identity frames block, hidden or off-origin frames do not count', async () => {
  const frames = fixtures.frames.map(src => frame(src));
  page({ frames, text: 'Identity verified' });
  assert.equal((await request()).error, 'verification-ambiguous');
  frames[0].hidden = true;
  assert.equal((await request({ manualFrameProbe: true })).manualFrame, true);
  frames[1].opacity = '0';
  assert.equal((await request()).hiddenVerificationFrame, undefined);
  const state = await request({ manualFrameProbe: true });
  assert.equal(state.hiddenVerificationFrame, true);
  assert.equal(state.stage, 'verified');
  page({ frames: fixtures.invalidFrames.map(src => frame(src)), text: 'Identity verified' });
  const normal = await request({ manualFrameProbe: true });
  assert.equal(normal.hiddenVerificationFrame, undefined);
  assert.equal(normal.stage, 'verified');
});
