import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import checkPreview, { checkEditorWorkflow } from '../deploy/automa/overlay/preview-policy.js';
import { googleAppsFrame, isGoogleAds } from '../deploy/automa/overlay/google-ads.js';
import { adsAccount, adsPreferences, adsWorkspace, englishDisplayChoice, englishUSChoice, sameAdsAccount } from '../deploy/automa/overlay/ads-language.js';
import { campaignFirstPage, campaignWorkspace } from '../deploy/automa/overlay/ads-campaign.js';
import { normalizeWebsiteUrl, onboardingPage } from '../deploy/automa/overlay/ads-onboarding.js';

const fixture = new URL('../deploy/automa/extension/preview.automa.json', import.meta.url);
const graph = () => JSON.parse(readFileSync(fixture, 'utf8'));
globalThis.chrome = { runtime: { getURL: path => 'chrome-extension://test/' + path } };

test('Only a manual preview can run without retries or reuse of previous data', () => {
  const workflow = graph();
  workflow.settings.restartTimes = 4;
  workflow.settings.reuseLastState = true;
  workflow.drawflow.nodes[3].data.value = '演示映射';
  checkPreview(workflow);
  assert.equal(workflow.settings.restartTimes, 0);
  assert.equal(workflow.settings.reuseLastState, false);
  assert.equal(workflow.settings.saveLog, false);
});

const changes = {
  script: w => w.drawflow.nodes[2].label = 'javascript-code',
  submit: w => w.drawflow.nodes.push({ id: 'submit', label: 'click-element' }),
  extraEdge: w => w.drawflow.edges.push(w.drawflow.edges[0]),
  cycle: w => w.drawflow.edges[2].target = 'preview',
  external: w => w.drawflow.nodes[1].data.url = 'https://outside.example.test/',
  otherTab: w => w.drawflow.nodes[1].data.updatePrevTab = true,
  trigger: w => w.drawflow.nodes[0].data.type = 'interval',
  selector: w => w.drawflow.nodes[2].data.selector = 'input',
  expression: w => w.drawflow.nodes[3].data.value = '!!true',
  debugger: w => w.settings.debugMode = true,
  events: w => w.settings.events = [{ events: ['finish:success'] }],
};
for (const [name, change] of Object.entries(changes)) {
  test('Reject ' + name, () => {
    const workflow = graph();
    change(workflow);
    assert.throws(() => checkPreview(workflow));
  });
}

const navigation = (url = 'about:blank') => ({
  drawflow: {
    nodes: [
      { id: 'user-trigger', label: 'trigger', data: { type: 'manual' } },
      { id: 'user-tab', label: 'new-tab', data: { url, active: true, waitTabLoaded: false } },
    ],
    edges: [
      {
        source: 'user-trigger', target: 'user-tab',
        sourceHandle: 'user-trigger-output-1', targetHandle: 'user-tab-input-1',
      },
    ],
  },
  settings: { reuseLastState: true },
});

test('Editor accepts a new manual navigation and desktop remains restricted to forms', () => {
  for (const url of ['about:blank', 'https://example.com/', 'http://example.test/']) {
    const workflow = navigation(url);
    assert.throws(() => checkPreview(workflow), { code: 'unsupported' });
    checkEditorWorkflow(workflow);
    assert.equal(workflow.drawflow.nodes[1].data.url, url);
    assert.equal(workflow.settings.reuseLastState, false);
  }
});

test('Editor reports disconnected blocks and rejects invalid navigation targets', () => {
  const disconnected = navigation();
  disconnected.drawflow.edges = [];
  assert.throws(() => checkEditorWorkflow(disconnected), { code: 'connection' });
  for (const url of ['', 'example.com', 'https://', 'javascript:void(0)', 'file:///tmp/test']) {
    assert.throws(() => checkEditorWorkflow(navigation(url)), { code: 'url' });
  }
  const redirected = navigation();
  redirected.drawflow.nodes[1].data.updatePrevTab = true;
  assert.throws(() => checkEditorWorkflow(redirected), { code: 'tab-options' });
});

test('Gmail language action only runs after opening a dedicated Gmail tab', () => {
  const workflow = navigation('https://gmail.com/');
  workflow.drawflow.nodes.push({
    id: 'gmail', label: 'gmail-language', data: { language: 'fr', extra: true },
  });
  workflow.drawflow.edges.push({
    source: 'user-tab', target: 'gmail',
    sourceHandle: 'user-tab-output-1', targetHandle: 'gmail-input-1',
  });
  assert.throws(() => checkPreview(workflow), { code: 'unsupported' });
  checkEditorWorkflow(workflow);
  assert.deepEqual(workflow.drawflow.nodes[2].data, {});
  workflow.drawflow.nodes[1].data.url = 'https://example.com/';
  assert.throws(() => checkEditorWorkflow(workflow), { code: 'gmail-url' });
  workflow.drawflow.edges[1].source = 'user-trigger';
  assert.throws(() => checkEditorWorkflow(workflow), { code: 'connection' });
});

test('Ads runs after Gmail language check and only accepts the official menu and destinations', () => {
  const workflow = navigation('https://gmail.com/');
  workflow.drawflow.nodes.push(
    { id: 'gmail', label: 'gmail-language', data: {} },
    { id: 'ads', label: 'gmail-open-ads', data: { url: 'https://example.test/' } },
  );
  workflow.drawflow.edges.push(
    { source: 'user-tab', target: 'gmail', sourceHandle: 'user-tab-output-1', targetHandle: 'gmail-input-1' },
    { source: 'gmail', target: 'ads', sourceHandle: 'gmail-output-1', targetHandle: 'ads-input-1' },
  );
  checkEditorWorkflow(workflow);
  assert.deepEqual(workflow.drawflow.nodes[3].data, {});
  workflow.drawflow.edges[2].source = 'user-tab';
  assert.throws(() => checkEditorWorkflow(workflow), { code: 'connection' });
  assert(googleAppsFrame(new URL('https://ogs.google.com/u/0/widget/app?x=1')));
  assert(!googleAppsFrame(new URL('https://ogs.google.com/u/0/widget/account')));
  assert(isGoogleAds(new URL('https://ads.google.com/home/')));
  assert(!isGoogleAds(new URL('https://adsettings.google.com/')));
  assert(!isGoogleAds(new URL('https://ads.google.com.example.test/')));
});

test('Ads display language follows the opened Ads tab in the editor workflow', () => {
  const workflow = navigation('https://gmail.com/');
  workflow.drawflow.nodes.push(
    { id: 'gmail', label: 'gmail-language', data: {} },
    { id: 'ads', label: 'gmail-open-ads', data: {} },
    { id: 'language', label: 'ads-language', data: { locale: 'fr' } },
  );
  for (const [source, target] of [['user-tab', 'gmail'], ['gmail', 'ads'], ['ads', 'language']]) {
    workflow.drawflow.edges.push({
      source, target, sourceHandle: source + '-output-1', targetHandle: target + '-input-1',
    });
  }
  for (const allow of [undefined, false, 'true', 1, true]) {
    const candidate = structuredClone(workflow);
    candidate.drawflow.nodes[4].data.allowAutomaticNumberFormat = allow;
    checkEditorWorkflow(candidate);
    assert.deepEqual(candidate.drawflow.nodes[4].data, allow === true ? { allowAutomaticNumberFormat: true } : {});
  }
  workflow.drawflow.edges[3].source = 'user-tab';
  assert.throws(() => checkEditorWorkflow(workflow), { code: 'connection' });
});

test('Ads preferences preserve account routing and recognize localized English choices', () => {
  const url = new URL('https://ads.google.com/aw/campaigns?ocid=100&authuser=0&hl=ar&unrelated=yes');
  const preferences = adsPreferences(url);
  assert.equal(preferences.href, 'https://ads.google.com/aw/preferences?ocid=100&authuser=0');
  assert(sameAdsAccount(preferences, adsAccount(url)));
  preferences.searchParams.set('ocid', '101');
  assert(!sameAdsAccount(preferences, adsAccount(url)));
  assert(adsWorkspace(url));
  assert(!adsWorkspace(new URL('https://ads.google.com/aw/signup')));
  assert(!englishDisplayChoice('العربية', 'ar'));
  assert(englishDisplayChoice('الإنجليزية (المملكة المتحدة)', 'ar'));
  assert(!englishUSChoice('الإنجليزية (المملكة المتحدة)', 'ar'));
  assert(englishUSChoice('الإنجليزية (الولايات المتحدة)', 'ar'));
  assert(englishUSChoice('English (United States)', 'en-US'));
});

test('Campaign creation is a terminal step after Ads language and stops at the business screen', () => {
  const workflow = navigation('https://gmail.com/');
  const sequence = [
    ['gmail', 'gmail-language'], ['ads', 'gmail-open-ads'],
    ['language', 'ads-language'], ['campaign', 'ads-open-campaign'],
    ['onboarding', 'ads-business-onboarding'],
  ];
  let source = 'user-tab';
  for (const [target, label] of sequence) {
    workflow.drawflow.nodes.push({ id: target, label, data: { autoContinue: true } });
    workflow.drawflow.edges.push({
      source, target, sourceHandle: source + '-output-1', targetHandle: target + '-input-1',
    });
    source = target;
  }
  checkEditorWorkflow(workflow);
  assert.deepEqual(workflow.drawflow.nodes[5].data, {});
  assert.deepEqual(workflow.drawflow.nodes[6].data, {});
  workflow.drawflow.nodes[6].data = { allowSalesObjective: true, campaignType: 'Search' };
  checkEditorWorkflow(workflow);
  assert.deepEqual(workflow.drawflow.nodes[6].data, { allowSalesObjective: true });
  workflow.drawflow.edges[4].source = 'ads';
  assert.throws(() => checkEditorWorkflow(workflow), { code: 'connection' });
  assert(campaignWorkspace(new URL('https://ads.google.com/aw/campaigns?ocid=100')));
  assert(!campaignWorkspace(new URL('https://ads.google.com/aw/campaigns/new/business')));
  assert(campaignFirstPage(new URL('https://ads.google.com/aw/campaigns/new/business?ocid=100')));
  assert(!campaignFirstPage(new URL('https://ads.google.com/aw/campaigns/new/goal')));
});

test('The onboarding website is an HTTP(S) task parameter and the node stays in the Ads wizard', () => {
  assert.equal(normalizeWebsiteUrl('test.com'), 'https://test.com/');
  assert.equal(normalizeWebsiteUrl('https://example.com/sale?q=one'), 'https://example.com/sale?q=one');
  for (const input of ['', 'nothing', 'javascript:alert(1)', 'https://u:p@example.com/', 'https://example.com with space']) {
    assert.equal(normalizeWebsiteUrl(input), null);
  }
  assert(onboardingPage(new URL('https://ads.google.com/aw/campaigns/new/business')));
  assert(!onboardingPage(new URL('https://ads.google.com/aw/billing')));
  assert(!onboardingPage(new URL('https://ads.google.com.example.test/aw/campaigns/new')));
});
