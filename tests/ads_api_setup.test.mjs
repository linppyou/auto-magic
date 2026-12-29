import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../deploy/automa/extension/ads-api-setup.js', import.meta.url), 'utf8');
const fixtures = JSON.parse(readFileSync(new URL('fixtures/ads-setup.json', import.meta.url)));
const { account } = fixtures;
const sender = { id: 'test', url: 'chrome-extension://test/auto-magic.html' };

function page(setup, options = {}) {
  let listener;
  const clicks = [];
  const events = [];
  const runtime = {
    id: sender.id, getURL: name => 'chrome-extension://test/' + name,
    onMessage: { addListener(handler) { listener = handler; } },
  };
  const element = (text, attrs = {}) => ({
    innerText: text, textContent: text, isConnected: true,
    matches(selector) {
      return (this.disabled && selector.includes(':disabled')) || (this.readOnly && selector.includes('[readonly]'))
        || (this.tagName && selector.split(',').includes(this.tagName.toLowerCase()))
        || (this.role === 'button' && selector.includes('[role=button]'));
    },
    closest(selector) { return this.hidden && selector.includes('[hidden]') ? this : null; },
    getAttribute(key) { return key === 'aria-label' ? this.label : null; },
    getClientRects() { return this.hidden ? [] : [{}]; },
    click() { clicks.push(this.innerText); },
    ...attrs,
  });
  class Field {
    constructor(value) {
      this._value = value;
      Object.assign(this, element(''));
    }
    get value() { return this._value; }
    set value(next) { this._value = next; }
    dispatchEvent(event) { events.push([event.type, event.bubbles, this.value]); }
  }
  const name = new Field(options.value ?? account.project);
  name.readOnly = options.readOnly;
  const button = (text, label) => element(text, {
    tagName: options.tag ?? 'BUTTON', role: options.role, label,
    disabled: options.disabled, hidden: options.hidden,
    opacity: options.opacity, pointerEvents: options.pointerEvents,
  });
  const buttons = (options.buttons ?? ['Create']).map(text => button(text));
  const labels = setup
    ? (options.avatars ?? [account.email]).map(address => element('', { label: 'Google Account: Demo (' + address + ')' }))
    : (options.add ?? ['Add user']).map(label => button('', label));
  const nodes = {
    'account-ids .account-info[title]': Array(options.headers ?? 1).fill(element('', { title: '123-456-7890 Ads' })),
    'account-ids .email': [element(options.login ?? account.email)],
    'tr,[role=row]': (options.rows ?? [account.email + '\tAdmin']).map(row => element(row)),
    '[aria-label]': labels,
    'input[id$="name-input"]': Array(options.names ?? 1).fill(name),
    'input[id$="locked-org-picker"]': [new Field(options.parent ?? 'No organization')],
    '[aria-invalid=true],[role=alert]': options.invalid ? [element('Invalid')] : [],
    'mat-dialog-container,dialog[open],[role=dialog],[aria-modal=true]': options.dialog ? [element('Dialog')] : [],
    button: setup ? buttons : labels,
  };
  const document = {
    body: {
      innerText: [
        options.heading ?? 'New Project',
        (options.projectLabel ?? 'Project ID: ') + (options.displayId ?? account.project),
        options.more ?? '',
      ].join('\n'),
    },
    readyState: options.loading ? 'interactive' : 'complete',
    querySelectorAll(selector) {
      if (selector.includes('[aria-label]')) return labels;
      return nodes[selector] ?? [];
    },
  };
  const browser = {
    URL, location: new URL(options.url ?? (setup ? fixtures.createUrl : fixtures.adminUrl)), document,
    HTMLInputElement: Field, Event, chrome: { runtime },
    getComputedStyle: el => ({
      visibility: 'visible', opacity: el.opacity ?? '1', pointerEvents: el.pointerEvents ?? 'auto',
    }),
  };
  browser.window = browser;
  browser.top = options.frame ? {} : browser;
  vm.runInNewContext(source, browser, { timeout: 1000 });
  const send = (action, overrides = {}, from = sender) => {
    const request = {
      type: 'auto-magic:api-setup', ...account, action,
      email: options.email ?? account.email, cid: options.cid ?? account.cid,
      project: options.project ?? account.project, ...overrides,
    };
    let state;
    listener?.(request, from, value => {
      assert.deepEqual(Object.keys(value), ['state']);
      state = value.state;
    });
    return state;
  };
  return { send, clicks, events, name, document, buttons };
}

for (const example of fixtures.adminCases) {
  test('API administrator / ' + example.name, () => {
    const { send, events, clicks } = page(false, example);
    assert.equal(send(example.action ?? 'read'), example.state);
    assert.deepEqual([events, clicks], [[], []]);
  });
}

for (const example of fixtures.createCases) {
  test('API project / ' + example.name, () => {
    const { send, clicks, events } = page(true, example);
    assert.equal(send('read'), example.state);
    assert.deepEqual([clicks, events], [[], []]);
    if (example.state !== 'ready') {
      assert.notEqual(send('create'), 'clicked');
      if (example.state !== 'blank') assert.notEqual(send('prepare'), 'prepared');
      assert.deepEqual([clicks, events], [[], []]);
    }
  });
}

test('Preparing the default name only emits input and change. Recheck the displayed ID before one click', () => {
  for (const value of ['', '我的项目 1', 'My Project 2']) {
    const { send, clicks, events, name, document, buttons } = page(true, { value, displayId: 'temporary-id' });
    assert.equal(send('prepare'), 'prepared');
    assert.equal(name.value, account.project);
    assert.deepEqual(events, [['input', true, account.project], ['change', true, account.project]]);
    assert.equal(send('create'), 'unknown');
    document.body.innerText = 'New Project\nProject ID: ' + account.project;
    assert.equal(send('prepare'), 'ready');
    assert.equal(events.length, 2);
    buttons[0].disabled = true;
    assert.equal(send('create'), 'unknown');
    buttons[0].disabled = false;
    assert.equal(send('read'), 'ready');
    assert.equal(clicks.length, 0);
    assert.equal(send('create'), 'clicked');
    assert.notEqual(send('create'), 'clicked');
    assert.deepEqual(clicks, ['Create']);
  }
});

test('Only the private top-frame extension bridge is accepted', () => {
  const { send, clicks } = page(true);
  assert.equal(send('create', {}, { ...sender, id: 'wrong' }), undefined);
  assert.equal(send('create', {}, { ...sender, url: sender.url + '#other' }), undefined);
  assert.equal(send('create', { type: 'auto-magic:ads-cloud' }), undefined);
  assert.equal(send('enable'), 'unknown');
  assert.equal(page(true, { frame: true }).send('create'), undefined);
  assert.equal(clicks.length, 0);
});
