import BrowserAPIService from '@/service/browser-api/BrowserAPIService';
import { MessageListener } from '@/utils/message';
import { sleep } from '@/utils/helper';
import { gmailAccountPath } from '@/workflowEngine/gmail-language';
import { googleAppsFrame, GOOGLE_APPS_MENU_MESSAGE } from '@/workflowEngine/google-ads';

export default async function gmailOpenAds(block) {
  const engine = this.engine;
  const tabId = this.activeTab.id;
  engine.gmailResult = 'gmail-ads-unconfirmed';
  function fail(code) {
    engine.gmailResult = code;
    throw new Error(code);
  }
  if (!tabId || tabId !== engine.previewTabId) fail('gmail-tab');

  let opened = false;
  const deadline = Date.now() + 16000;
  while (Date.now() < deadline && !engine.isDestroyed) {
    let frames;
    try {
      frames = await BrowserAPIService.webNavigation.getAllFrames({ tabId });
    } catch {
      // The Gmail tab may still be navigating after the language change.
    }

    const main = frames?.find(frame => frame.frameId === 0);
    const account = main && gmailAccountPath(new URL(main.url));
    if (account) {
      if (!opened) {
        try {
          const reply = await BrowserAPIService.tabs.sendMessage(
            tabId, { type: GOOGLE_APPS_MENU_MESSAGE, account }, { frameId: 0 }
          );
          opened = reply?.opened === true;
        } catch {
          // Wait for the Gmail toolbar content script.
        }
      }
      const frame = opened && frames.find(item =>
        item.parentFrameId === 0 && googleAppsFrame(new URL(item.url)));
      if (frame && !engine.isDestroyed) {
        const result = await MessageListener.sendMessage(
          'gmail-open-ads', { tabId, frameId: frame.frameId, account }, 'background'
        );
        if (result?.code !== 'gmail-ads-opened') fail(result?.code ?? 'gmail-ads-unconfirmed');
        engine.googleAdsTabId = result.tabId;
        engine.gmailResult = result.code;
        return { data: result.code, nextBlockId: this.getBlockConnections(block.id) };
      }
    }
    await sleep(250);
  }
  fail('gmail-ads-menu');
}
