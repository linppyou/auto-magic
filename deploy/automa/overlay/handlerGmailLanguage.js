import BrowserAPIService from '@/service/browser-api/BrowserAPIService';
import { sleep } from '@/utils/helper';
import {
  gmailAccountPath, isEnglish, LANGUAGE_MESSAGE, MAIL_ORIGIN, SETTINGS_HASH,
} from '@/workflowEngine/gmail-language';

export default async function gmailLanguage(block) {
  const engine = this.engine;
  const tabId = this.activeTab.id;
  function fail(code) {
    engine.gmailResult = code;
    throw new Error(code);
  }
  if (!tabId || tabId !== engine.previewTabId) fail('gmail-tab');

  let account;
  async function probe(action = 'read') {
    let frame;
    try {
      const frames = await BrowserAPIService.webNavigation.getAllFrames({ tabId });
      frame = frames?.find(item => item.frameId === 0);
    } catch {
      return null;
    }
    if (!frame) return null;

    const url = new URL(frame.url);
    if (url.origin === 'https://accounts.google.com') fail('gmail-sign-in');
    const currentAccount = gmailAccountPath(url);
    if (!currentAccount) return null;
    if (account && currentAccount !== account) fail('gmail-account-changed');
    account = currentAccount;

    try {
      return await BrowserAPIService.tabs.sendMessage(
        tabId, { type: LANGUAGE_MESSAGE, action, account }, { frameId: 0 }
      );
    } catch {
      // During a navigation the content script may not be listening yet.
      return null;
    }
  }

  async function waitFor(predicate, milliseconds, failure) {
    const deadline = Date.now() + milliseconds;
    while (Date.now() < deadline && !engine.isDestroyed) {
      const state = await probe();
      if (state && predicate(state)) return state;
      await sleep(250);
    }
    fail(engine.isDestroyed ? 'gmail-stopped' : failure);
  }

  const finish = code => {
    engine.gmailResult = code;
    return { data: code, nextBlockId: this.getBlockConnections(block.id) };
  };

  await waitFor(() => true, 18000, 'gmail-unavailable');

  const mailbox = MAIL_ORIGIN + account;
  const settingsUrl = mailbox + SETTINGS_HASH;
  await BrowserAPIService.tabs.update(tabId, { url: settingsUrl });
  const settings = await waitFor(state => state.settings && state.selected, 14000, 'gmail-settings');
  if (isEnglish(settings.selected)) {
    await BrowserAPIService.tabs.update(tabId, { url: mailbox + '#inbox' });
    return finish('gmail-already-english');
  }

  if (engine.isDestroyed) fail('gmail-stopped');
  const submitted = await probe('save');
  if (submitted?.status === 'unavailable') fail('gmail-settings');
  // A save may unload the page before its reply. Verify the rendered language without resubmitting.
  await waitFor(state => isEnglish(state.language), 15000, 'gmail-save-unconfirmed');
  await BrowserAPIService.tabs.update(tabId, { url: settingsUrl });
  await BrowserAPIService.tabs.reload(tabId);
  await waitFor(state => state.settings && isEnglish(state.selected), 16000, 'gmail-save-unconfirmed');
  await BrowserAPIService.tabs.update(tabId, { url: mailbox + '#inbox' });
  return finish(submitted?.status === 'already-english' ? 'gmail-already-english' : 'gmail-updated');
}
