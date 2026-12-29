import { GMAIL_URL, MAIL_ORIGIN } from './gmail-language.js';

export class PreviewError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

function previewSettings() {
  return {
    saveLog: false, debugMode: false, onError: 'stop-workflow', restartTimes: 0,
    reuseLastState: false, tabLoadTimeout: 12000,
  };
}

// The desktop adapter always uses the bundled form workflow.
export default function checkPreview(workflow) {
  const { nodes, edges } = workflow.drawflow;
  const labels = ['trigger', 'new-tab', 'forms', 'forms'];
  const ids = ['start', 'preview', 'key', 'name'];
  const allowedTargets = [
    chrome.runtime.getURL('form.html'),
    'https://forms.example.test/auto-magic/preview',
    'http://127.0.0.1:18763/auto-magic/preview',
  ];
  function requirePreview(valid) {
    if (!valid) throw new PreviewError('unsupported');
  }
  requirePreview(nodes.length === 4 && edges.length === 3 && !workflow.connectedTable);
  requirePreview(!workflow.settings?.events?.length && !workflow.settings?.debugMode);
  ids.forEach((id, index) => {
    const node = nodes.find(item => item.id === id);
    requirePreview(node?.label === labels[index] && !node.data.disableBlock);
    if (index > 0) {
      requirePreview(edges.some(edge =>
        edge.sourceHandle === ids[index - 1] + '-output-1' && edge.target === id));
    }
    if (index === 0) {
      requirePreview(node.data.type === 'manual' && !node.data.parameters?.length);
    } else if (index === 1) {
      requirePreview(allowedTargets.includes(node.data.url)
        && !node.data.updatePrevTab && !node.data.customUserAgent);
    } else {
      requirePreview(node.data.type === 'text-field' && !node.data.getValue
        && !node.data.settings?.debugMode && !node.data.value.startsWith('!!')
        && ['#am-preview #business_key', '#am-preview #display_name'].includes(node.data.selector));
    }
  });
  workflow.settings = previewSettings();
}

// The editor accepts manual navigation and the Gmail-specific language action.
export function checkEditorWorkflow(workflow) {
  const { nodes, edges } = workflow.drawflow;
  const trigger = nodes.find(node => node.label === 'trigger');
  const tab = nodes.find(node => node.label === 'new-tab');
  const gmail = nodes.find(node => node.label === 'gmail-language');
  const ads = nodes.find(node => node.label === 'gmail-open-ads');
  const adsLanguage = nodes.find(node => node.label === 'ads-language');
  const campaign = nodes.find(node => node.label === 'ads-open-campaign');
  const onboarding = nodes.find(node => node.label === 'ads-business-onboarding');
  const ordered = [trigger, tab, gmail, ads, adsLanguage, campaign, onboarding].filter(Boolean);
  if (nodes.length !== ordered.length || !trigger || !tab || (ads && !gmail)
      || (adsLanguage && !ads) || (campaign && !adsLanguage) || (onboarding && !campaign)) {
    checkPreview(workflow);
    return;
  }
  if (trigger.data.type !== 'manual' || trigger.data.parameters?.length
      || nodes.some(node => node.data.disableBlock) || workflow.connectedTable
      || workflow.settings?.events?.length || workflow.settings?.debugMode) {
    throw new PreviewError('unsupported');
  }
  const validLinks = ordered.slice(1).every((target, index) => {
    const source = ordered[index];
    return edges.some(edge => edge.source === source.id && edge.target === target.id
      && edge.sourceHandle === `${source.id}-output-1` && edge.targetHandle === `${target.id}-input-1`);
  });
  if (edges.length !== ordered.length - 1 || new Set(nodes.map(node => node.id)).size !== ordered.length
      || !validLinks) {
    throw new PreviewError('connection');
  }
  if (tab.data.updatePrevTab || tab.data.customUserAgent) {
    throw new PreviewError('tab-options');
  }
  const url = typeof tab.data.url === 'string' ? tab.data.url.trim() : '';
  if (url !== 'about:blank' && !/^https?:\/\//i.test(url)) {
    throw new PreviewError('url');
  }
  try {
    new URL(url);
  } catch {
    throw new PreviewError('url');
  }
  if (gmail && url !== GMAIL_URL && url !== MAIL_ORIGIN + '/mail/') {
    throw new PreviewError('gmail-url');
  }
  // Copy only the fields used by this workflow, discarding unrelated imported settings.
  workflow.drawflow = {
    nodes: [
      { id: trigger.id, label: 'trigger', data: { type: 'manual' } },
      { id: tab.id, label: 'new-tab', data: {
        url, active: tab.data.active !== false, waitTabLoaded: !gmail && tab.data.waitTabLoaded === true,
      } },
      ...(gmail ? [{ id: gmail.id, label: 'gmail-language', data: {} }] : []),
      ...(ads ? [{ id: ads.id, label: 'gmail-open-ads', data: {} }] : []),
      ...(adsLanguage ? [{
        id: adsLanguage.id,
        label: 'ads-language',
        data: adsLanguage.data.allowAutomaticNumberFormat === true ? { allowAutomaticNumberFormat: true } : {},
      }] : []),
      ...(campaign ? [{ id: campaign.id, label: 'ads-open-campaign', data: {} }] : []),
      ...(onboarding ? [{
        id: onboarding.id,
        label: 'ads-business-onboarding',
        data: onboarding.data.allowSalesObjective === true ? { allowSalesObjective: true } : {},
      }] : []),
    ],
    edges,
  };
  workflow.settings = previewSettings();
}
