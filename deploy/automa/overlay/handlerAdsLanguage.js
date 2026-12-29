import BrowserAPIService from '@/service/browser-api/BrowserAPIService';
import { sleep } from '@/utils/helper';
import {
  adsAccount, adsPreferences, adsWorkspace, ADS_LANGUAGE_MESSAGE, ADS_PREFERENCES, sameAdsAccount,
} from '@/workflowEngine/ads-language';

export default async function adsLanguage(block) {
  const engine = this.engine;
  const tabId = engine.googleAdsTabId;
  engine.gmailResult = 'ads-language-unconfirmed';
  function fail(code) {
    engine.gmailResult = code;
    throw new Error(code);
  }
  if (!Number.isInteger(tabId) || tabId <= 0) fail('ads-tab-missing');

  async function topDocument() {
    try {
      const frames = await BrowserAPIService.webNavigation.getAllFrames({ tabId });
      const top = frames?.find(frame => frame.frameId === 0);
      return top ? { url: new URL(top.url), id: top.documentId } : null;
    } catch {
      return null;
    }
  }

  async function waitFor(read, milliseconds, code) {
    const deadline = Date.now() + milliseconds;
    while (Date.now() < deadline && !engine.isDestroyed) {
      const value = await read();
      if (value) return value;
      await sleep(250);
    }
    fail(engine.isDestroyed ? 'gmail-stopped' : code);
  }

  const initial = await waitFor(async () => {
    const url = (await topDocument())?.url;
    return url && adsWorkspace(url) ? url : null;
  }, 18000, 'ads-workspace');
  const account = adsAccount(initial);
  const preferences = adsPreferences(initial);

  async function preferenceMessage(action) {
    const url = (await topDocument())?.url;
    if (!url || url.origin !== preferences.origin || url.pathname !== ADS_PREFERENCES) return null;
    if (!sameAdsAccount(url, account)) fail('ads-account-changed');
    const request = { type: ADS_LANGUAGE_MESSAGE, action, account };
    if (action === 'save' && block.data.allowAutomaticNumberFormat === true) {
      request.allowAutomaticNumberFormat = true;
    }
    try {
      return await BrowserAPIService.tabs.sendMessage(
        tabId, request, { frameId: 0 }
      );
    } catch {
      return null;
    }
  }

  if (engine.isDestroyed) fail('gmail-stopped');
  await BrowserAPIService.tabs.update(tabId, { url: preferences.href });
  const initialLanguage = await waitFor(() => preferenceMessage('read'), 20000, 'ads-language-settings');
  let code = 'ads-already-english';
  if (!initialLanguage.english) {
    if (engine.isDestroyed) fail('gmail-stopped');
    const submittedDocument = await topDocument();
    const response = await preferenceMessage('save');
    if (response?.status === 'number-format-changed') fail('ads-number-format-changed');
    if (response?.status === 'option-unavailable') fail('ads-english-option');
    if (response?.status === 'unavailable') fail('ads-language-settings');
    const confirmed = async () => {
      const preference = await preferenceMessage('read');
      return response?.status === 'already-english' ? preference?.english : preference?.englishUS;
    };
    // The selected dropdown value alone cannot prove that Ads finished saving.
    const saveDeadline = Date.now() + 12000;
    while (Date.now() < saveDeadline && !engine.isDestroyed && response?.status !== 'already-english') {
      const document = await topDocument();
      if (document?.id && document.id !== submittedDocument?.id) break;
      const preference = await preferenceMessage('read');
      if (preference?.englishUS && (preference.interfaceEnglish || preference.panelClosed)) break;
      await sleep(250);
    }
    if (engine.isDestroyed) fail('gmail-stopped');
    // A fresh document confirms the preference rather than the unsaved dropdown state.
    const previousDocument = await topDocument();
    if (!previousDocument?.id) fail('ads-language-unconfirmed');
    await BrowserAPIService.tabs.update(tabId, { url: preferences.href });
    await BrowserAPIService.tabs.reload(tabId);
    await waitFor(async () => {
      const document = await topDocument();
      return document?.id && document.id !== previousDocument.id && await confirmed();
    }, 17000, 'ads-language-unconfirmed');
    if (response?.status !== 'already-english') code = 'ads-language-updated';
  }
  initial.searchParams.delete('hl');
  await BrowserAPIService.tabs.update(tabId, { url: initial.href });
  engine.googleAdsAccount = account;
  engine.gmailResult = code;
  return { data: code, nextBlockId: this.getBlockConnections(block.id) };
}
