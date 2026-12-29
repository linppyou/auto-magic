import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { BUTTON, FIELD, currentAccount } from '../deploy/automa/overlay/ads-signup.js';

const cases = JSON.parse(readFileSync(new URL('fixtures/ads-wizard.json', import.meta.url), 'utf8'));
const overlay = new URL('../deploy/automa/overlay/', import.meta.url);
const source = readFileSync(new URL('ads-signup-page.js', overlay), 'utf8')
  .replace('@/workflowEngine/ads-onboarding', new URL('ads-onboarding.js', overlay).href)
  .replace('./ads-signup.js', new URL('ads-signup.js', overlay).href);
globalThis.chrome = { runtime: { onMessage: { addListener() {} } } };
globalThis.window = {};
window.top = window;
globalThis.getComputedStyle = () => ({ visibility: 'visible' });
const { handleSignup } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const target = { email: 'buyer@example.test', cid: '1234567890' };
const read = overrides => handleSignup({ mode: 'resume', action: 'read', params: target, ...overrides });
const advance = (stage, overrides) => read({ action: 'advance', expectedStage: stage, ...overrides });

function element(text, extra = {}) {
  return {
    innerText: text, clicks: 0, isConnected: true, labels: [],
    closest: () => null, contains: () => false, getClientRects: () => [{}],
    getAttribute: () => null, querySelectorAll: () => [], matches: () => false,
    click() { this.clicks++; },
    ...extra,
  };
}

function page(heading, buttonNames, { fields = [], settings = [], dialog = false, path = 'aboutyourbusiness' } = {}) {
  globalThis.location = new URL('https://ads.google.com/aw/signup/' + path);
  const buttons = buttonNames.map(text => element(text));
  const selects = settings.map(([label, value]) => element(value, {
    tagName: 'SELECT', selectedOptions: [{ textContent: value }], options: [],
    getAttribute: key => key === 'aria-label' ? label : null,
  }));
  const body = element([heading, ...buttonNames].join('\n'), {
    querySelectorAll(selector) {
      if (selector === BUTTON) return buttons;
      if (selector === BUTTON + ',' + FIELD) return [...buttons, ...fields, ...selects];
      if (selector === 'input') return fields;
      if (selector === FIELD || selector.startsWith(FIELD + ',')) return [...fields, ...selects];
      if (selector.startsWith('select,')) return selects;
      return [];
    },
  });
  globalThis.document = {
    title: '广告系列 - 123-456-7890 - Google Ads', documentElement: { lang: 'en' },
    body: dialog ? element('') : body,
    querySelectorAll(selector) {
      if (selector.startsWith('dialog[')) return dialog ? [body] : [];
      if (selector === 'account-ids .email') return [{ textContent: target.email }];
      return [];
    },
  };
  return buttons;
}

for (const [text, code] of cases.stops) {
  test('Explicit stop overrides signup success and retry controls: ' + text, async () => {
    const [control] = page('Your account was created\n' + text, ['Continue']);
    const state = await read();
    assert.equal(state.stage, 'manual');
    assert.equal(state.error, code);
    assert.equal(JSON.stringify(state).includes(text), false);
    assert.equal((await advance('manual')).error, code);
    assert.equal(control.clicks, 0);
  });
}

for (const [stage, values] of [['link', cases.links], ['tag', cases.tag]]) {
  for (const [heading, label, key] of values) {
    test(heading + ' has one scoped ' + label + ' route', async () => {
      const [control] = page(heading, [label]);
      const state = await read();
      assert.equal(state.stage, stage);
      assert.equal(state.navigationKey, key);
      assert.equal((await advance(stage, { mode: 'check' })).error, 'read-only');
      assert.equal((await advance(stage, { expectedNavigationKey: 'unrelated' })).error, 'stage-changed');
      assert.equal(control.clicks, 0);
      assert.ok((await advance(stage, { expectedNavigationKey: key })).changed);
      assert.equal(control.clicks, 1);
    });
  }
}

test('Linking screens cannot accept consent or choose between multiple actions', async () => {
  for (const [text, buttons, options] of [
    ['Connected Google products', ['Next', 'Next']],
    ['Linked accounts', ['Agree and continue']],
    ['Linked accounts', ['Next'], { fields: [element('Approval')] }],
    ['Linked accounts', ['Next'], { path: 'billing' }],
    ['Linked accounts', ['Next'], { dialog: true }],
    ['Linked accounts\nGrant access', ['Next']],
    ['Linked accounts\nConnected Google products', ['Next']],
  ]) {
    const controls = page(text, buttons, options);
    assert.equal((await advance('link')).error, 'signup-link-ambiguous');
    assert.ok(controls.every(item => !item.clicks));
  }
});

for (const [label, next] of cases.sites) {
  test('Website field and next action stay bound: ' + label, async () => {
    const params = { ...target, website_url: 'https://shop.example.test/' };
    const input = element('', {
      type: 'text', value: params.website_url, validity: { valid: true },
      getAttribute: key => key === 'aria-label' ? label : null,
    });
    const [control] = page('Website', [next], { fields: [input] });
    assert.equal((await read({ params })).navigation, true);
    input.value = '';
    assert.equal((await advance('business', { params, expectedNavigation: true })).error, 'stage-changed');
    assert.equal(control.clicks, 0);
    input.value = params.website_url;
    assert.ok((await advance('business', { params, expectedNavigation: true })).changed);
    assert.equal(control.clicks, 1);
  });
}

test('Account setup requires all three authorized settings, even in legacy views', async () => {
  for (const settings of cases.settings) {
    const [button] = page('Confirm your account settings', ['Continue'], { settings });
    assert.equal((await read()).required, 'settings');
    assert.equal((await advance('settings')).error, 'authorization-required');
    assert.equal(button.clicks, 0);
  }
  const [country, zone, currency] = cases.settings[0];
  for (const settings of [
    [country, zone, currency, currency], [country, zone], [['Billing country', 'Spain'], zone, currency],
    [country, ['Timezone', 'America/New_York'], currency], [country, zone, ['Currency', 'EUR']],
  ]) {
    const [button] = page('Confirm your account settings', ['Continue'], { settings });
    assert.ok((await advance('settings', { permit: 'settings', actionId: 'settings' })).error);
    assert.equal(button.clicks, 0);
  }
});

test('The first campaign heading or button does not override review or trigger ad creation', async () => {
  const controls = page('Create your first campaign', ['Create your first campaign', 'Skip', 'Set up an account only'], {
    fields: [element('Enter product or service')],
  });
  assert.equal((await read()).stage, 'review');
  assert.equal((await read()).error, 'signup-review-incomplete');
  assert.ok(controls.every(item => !item.clicks));
  const [create, skip] = page('Create your first campaign', ['Create your first campaign', 'Skip']);
  assert.ok((await advance('goal')).changed);
  assert.equal(create.clicks, 0);
  assert.equal(skip.clicks, 1);
  const [unknown] = page('Create your first campaign', ['Create your first campaign']);
  assert.equal((await read()).stage, 'unknown');
  assert.equal(unknown.clicks, 0);
  page('Create your first campaign in a few simple steps', ['Create your first campaign'], { dialog: true });
  assert.equal((await read()).stage, 'intro');
});

test('Localized tab ID must match the intended account and never comes from the URL or body', () => {
  page('123-456-7890', []);
  assert.deepEqual(currentAccount(target, false).identity, target);
  document.title = 'Campaigns - 987-654-3210 - Google Ads';
  assert.equal(currentAccount(target, false).error, 'identity-mismatch');
  document.title = '987-654-3210 - 123-456-7890 - Google Ads';
  assert.equal(currentAccount(target, false).error, 'identity-ambiguous');
  document.title = 'Campaigns';
  location.search = '?ocid=1234567890';
  assert.equal(currentAccount(target, false).error, 'identity-missing');
});
