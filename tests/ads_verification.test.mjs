import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { BUTTON, verificationStatus } from '../deploy/automa/overlay/ads-signup.js';

const cases = JSON.parse(readFileSync(new URL('fixtures/ads-verification.json', import.meta.url), 'utf8'));
globalThis.getComputedStyle = () => ({ visibility: 'visible' });

function mockPage({ text, button, label, invalid, hidden }) {
  const control = {
    innerText: button || '',
    isConnected: true,
    getClientRects: () => [{}],
    closest: selector => hidden && selector.includes('aria-hidden') ? control : null,
    getAttribute: key => key === 'aria-label' ? label : null,
    contains: () => false,
  };
  return {
    innerText: text,
    querySelectorAll(selector) {
      if (selector === BUTTON && (button || label)) return [control];
      if (selector.includes('aria-invalid') && invalid) return [control];
      return [];
    },
  };
}

for (const fixture of cases) {
  test(`Verification ${fixture.expected} / ${fixture.button || fixture.label || fixture.text.split('\n').at(-1)}`, () => {
    assert.equal(verificationStatus(mockPage(fixture)), fixture.expected);
  });
}

test('The read-only extension reports pending tasks, error pages and outcomes in both languages', async () => {
  // Resolve the extension bundler alias without installing a browser or building the ZIP.
  const overlay = new URL('../deploy/automa/overlay/', import.meta.url);
  const source = readFileSync(new URL('ads-signup-page.js', overlay), 'utf8')
    .replace("import controls from '@/utils/ads-actions.json';", 'const controls = {};')
    .replace('@/workflowEngine/ads-onboarding', new URL('ads-onboarding.js', overlay).href)
    .replace('./ads-signup.js', new URL('ads-signup.js', overlay).href);
  globalThis.chrome = { runtime: { onMessage: { addListener() {} } } };
  globalThis.window = { top: null };
  window.top = window;
  globalThis.location = { href: 'https://ads.google.com/aw/policy/account' };
  globalThis.document = { title: '123-456-7890', documentElement: { lang: 'en' }, querySelectorAll: () => [] };
  const { handleSignup } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
  for (const fixture of cases) {
    document.body = mockPage(fixture);
    const page = await handleSignup({ mode: 'check', action: 'read', params: { cid: '1234567890' } });
    if (!fixture.expected) {
      assert.notEqual(page.verification, 'verified');
      continue;
    }
    assert.equal(page.stage, fixture.expected === 'required' ? 'verification' : fixture.expected);
    assert.equal(page.verification, fixture.expected === 'manual' ? undefined : fixture.expected);
  }
});
