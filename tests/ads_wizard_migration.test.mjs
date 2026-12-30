import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { BUTTON, CHECKBOX, FIELD, currentAccount } from '../deploy/automa/overlay/ads-signup.js';

const cases = JSON.parse(readFileSync(new URL('fixtures/ads-wizard.json', import.meta.url), 'utf8'));
const overlay = new URL('../deploy/automa/overlay/', import.meta.url);
const source = readFileSync(new URL('ads-signup-page.js', overlay), 'utf8')
  .replace("import controls from '@/utils/ads-actions.json';", 'const controls = {};')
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

function page(heading, buttonNames, {
  fields = [], settings = [], radioGroups = [], frames = [], options = [], dialog = false, path = 'aboutyourbusiness',
} = {}) {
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
      if (selector === '[role="radiogroup"],fieldset') return radioGroups;
      if (selector === 'iframe[src]' || selector === 'iframe') return frames;
      if (selector === '[role="option"]') return options;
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

for (const [label, next] of [...cases.sites, ['网站网址, 必填', '下一步']]) {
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

test('Billing defaults to no advisor contact and preserves unspecified promotions', async () => {
  const advice = 'Want personalized guidance';
  const promotions = 'Get tips, promo offers';
  const radio = text => element(text, { querySelector: () => null });
  const adviceNo = radio('No');
  const adviceYes = radio('Yes');
  const promotionsYes = radio('Yes');
  const [submit] = page(advice + '\n' + promotions, ['Submit'], {
    path: 'billing',
    radioGroups: [
      element(advice, { querySelectorAll: () => [adviceYes, adviceNo] }),
      element(promotions, { querySelectorAll: () => [promotionsYes, radio('No')] }),
    ],
  });
  const params = { ...target, billing: {} };
  assert.ok((await advance('billing', { params })).changed);
  assert.deepEqual([adviceNo.clicks, promotionsYes.clicks, submit.clicks], [1, 0, 0]);
  adviceNo.checked = true;
  assert.equal((await advance('billing', { params })).error, 'authorization-required');
  assert.ok((await advance('billing', { params: { ...params, billing: { email_promotions: true } } })).changed);
  assert.deepEqual([adviceNo.clicks, promotionsYes.clicks, submit.clicks], [1, 1, 0]);
  assert.ok((await advance('billing', { params, permit: 'submit_billing', actionId: 'billing.submit' })).changed);
  assert.deepEqual([adviceNo.clicks, promotionsYes.clicks, submit.clicks], [1, 1, 1]);
  assert.ok((await advance('billing', { params: { ...params, billing: { advisor_contact: true } } })).changed);
  assert.equal(adviceYes.clicks, 1);
});

test('The visible payment modal takes priority and the outer Submit needs the bridge fallback', async () => {
  const frame = path => element('', {
    src: 'https://payments.google.com/gp/w/' + path,
    getBoundingClientRect: () => ({ width: 300, height: 200 }),
  });
  const frames = [frame('buyflow2'), frame('modaliframe')];
  page('Confirm your account and payment settings', ['Submit'], { frames, path: 'billing' });
  assert.equal((await read({ frameProbe: true })).frameUrl, frames[1].src);
  const params = { ...target, billing: {} };
  assert.equal((await read({ params })).error, 'payment-frame');
  assert.equal((await read({ params, allowOuterBilling: true })).actionId, 'billing.submit');
  page('Confirm your account and payment settings', ['Submit', 'Submit'], { frames, path: 'billing' });
  assert.equal((await read({ params, allowOuterBilling: true })).error, 'payment-frame');
});

test('Only an inert payment confirmation lets the bridge look for outer billing controls', async () => {
  const child = options => {
    window.top = {};
    globalThis.location = { origin: 'https://payments.google.com', ancestorOrigins: ['https://ads.google.com'] };
    return read({ type: 'auto-magic:ads-signup-frame', params: {}, ...options });
  };
  try {
    page('Confirm your account and payment settings', []);
    assert.deepEqual(await child({ probeOnly: true }), { stage: 'billing', error: 'control-missing', outerBilling: true });
    page('Confirm your account and payment settings', ['Create a payments profile']);
    assert.equal((await child({ probeOnly: true })).outerBilling, undefined);
    page('Create a payments profile', []);
    assert.equal((await child({ probeOnly: true })).outerBilling, undefined);
    const addCard = element('Add credit or debit card');
    page('Add payment method', [], { options: [addCard] });
    const params = { billing: {} };
    assert.equal((await child({ params })).profileCreated, true);
    assert.ok((await child({ params, action: 'advance', expectedStage: 'billing' })).changed);
    assert.equal(addCard.clicks, 1);
  } finally {
    window.top = window;
  }
});

test('Payment profile reads the Material selected label and uses the populated listbox', async () => {
  const name = element('Legal name', { value: 'Example Buyer', validity: { valid: true },
    matches: selector => selector === 'input,textarea' });
  const zip = element('Zip', { value: '12345', validity: { valid: true },
    matches: selector => selector === 'input,textarea' });
  const selected = element('Organization');
  const attrs = { 'aria-labelledby': 'type selected', 'aria-expanded': 'true', 'aria-controls': 'placeholder' };
  const combobox = element('Profile type Organization', { getAttribute: key => attrs[key] ?? null });
  const individual = element('Individual', {
    click() { this.clicks++; selected.innerText = 'Individual'; },
  });
  page('Create a payments profile', ['Create'], { fields: [name, zip], path: 'billing' });
  const rootQuery = document.body.querySelectorAll;
  document.body.querySelectorAll = selector => selector.startsWith('select,') ? [combobox] : rootQuery(selector);
  const ids = { type: element('Profile type'), selected, placeholder: element('') };
  document.getElementById = id => ids[id] ?? null;
  const list = element('', { querySelectorAll: () => [individual] });
  const documentQuery = document.querySelectorAll;
  document.querySelectorAll = selector => selector === '[role="listbox"]' ? [list] : documentQuery(selector);
  const params = { ...target, billing: { name: name.value, zip: zip.value } };
  assert.ok((await advance('billing', { params })).changed);
  assert.equal(individual.clicks, 1);
  const profile = await read({ params });
  assert.equal(profile.actionId, 'billing.profile');
  assert.equal(profile.required, 'submit_billing');
});

test('Save card and the masked card readback are recognized', async () => {
  const input = (label, value) => element(label, {
    value, validity: { valid: true }, matches: selector => selector === 'input,textarea',
  });
  const billing = { card_number: '4111111111111111', expiry: '12/30', cvv: '123' };
  page('Add credit or debit card', ['Save card'], {
    fields: [input('Card number', billing.card_number), input('Expiration date', billing.expiry), input('Security code', billing.cvv)],
  });
  assert.equal((await read({ params: { ...target, billing } })).actionId, 'payment.card');
  page('Visa •••• 1234 Change', ['Submit'], { path: 'billing' });
  assert.equal((await read()).billing, 'saved');
});

test('The uniquely labelled review product can use its immediate parent', async () => {
  const parent = element('', { querySelectorAll: selector => selector.startsWith('input[type=text]') ? [product] : [] });
  const section = element('', { querySelectorAll: () => [product, element('Another input')] });
  const product = element('Enter product or service', {
    value: '', parentElement: parent,
    closest: selector => selector.startsWith('section,') ? section : null,
  });
  const description = element('Business description', { value: '' });
  const choice = element('Select web pages to get relevant image suggestions for your ads', { querySelector: () => null });
  const [next] = page('Review your business', ['Next'], { fields: [product] });
  const rootQuery = document.body.querySelectorAll;
  document.body.querySelectorAll = selector => {
    if (selector === 'textarea') return [description];
    if (selector === CHECKBOX + ',[aria-pressed]') return [choice];
    return rootQuery(selector);
  };
  assert.ok((await advance('review')).changed);
  assert.equal(next.clicks, 1);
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

test('Gmail dots and Googlemail aliases are equivalent in Ads account evidence', () => {
  page('About your business', []);
  let labels = ['buyer@gmail.com', 'BU.YER@googlemail.com'];
  document.querySelectorAll = selector => selector === 'account-ids .email'
    ? labels.map(textContent => ({ textContent })) : [];
  const requested = { ...target, email: 'b.u.y.e.r@gmail.com' };
  assert.deepEqual(currentAccount(requested, true), { identity: requested });
  const alias = { ...target, email: 'b.u.y.e.r@googlemail.com' };
  assert.deepEqual(currentAccount(alias, true), { identity: alias });
  assert.equal(currentAccount({ ...requested, cid: '9876543210' }, true).error, 'identity-mismatch');
  labels.push('other@gmail.com');
  assert.equal(currentAccount(requested, true).error, 'identity-ambiguous');

  labels = ['buyer+shop@googlemail.com'];
  const tagged = { ...target, email: 'bu.yer+shop@gmail.com' };
  assert.deepEqual(currentAccount(tagged, true), { identity: tagged });
  for (const [observed, email] of [
    ['buyer@example.test', 'bu.yer@example.test'],
    ['buyer+shop@gmail.com', 'bu.yer+other@gmail.com'],
    ['buyer+shop@gmail.com', 'bu.yer@gmail.com'],
  ]) {
    labels = [observed];
    assert.equal(currentAccount({ ...target, email }, true).error, 'identity-mismatch');
  }
});
