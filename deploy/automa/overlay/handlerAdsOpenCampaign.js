import BrowserAPIService from '@/service/browser-api/BrowserAPIService';
import { sleep } from '@/utils/helper';
import { sameAdsAccount } from '@/workflowEngine/ads-language';
import { ADS_CAMPAIGN_MESSAGE, campaignFirstPage, campaignWorkspace } from '@/workflowEngine/ads-campaign';

export default async function adsOpenCampaign(block) {
  const engine = this.engine;
  const tabId = engine.googleAdsTabId;
  const account = engine.googleAdsAccount;
  engine.gmailResult = 'ads-campaign-unconfirmed';

  function fail(code) {
    engine.gmailResult = code;
    throw new Error(code);
  }
  if (!Number.isInteger(tabId) || tabId <= 0 || !account) fail('ads-tab-missing');

  async function topUrl() {
    try {
      const frames = await BrowserAPIService.webNavigation.getAllFrames({ tabId });
      const top = frames?.find(frame => frame.frameId === 0);
      return top ? new URL(top.url) : null;
    } catch {
      return null;
    }
  }

  async function message(action, acceptsPage) {
    const url = await topUrl();
    if (!url || !acceptsPage(url)) return null;
    if (!sameAdsAccount(url, account)) fail('ads-account-changed');
    try {
      return await BrowserAPIService.tabs.sendMessage(
        tabId, { type: ADS_CAMPAIGN_MESSAGE, action, account }, { frameId: 0 }
      );
    } catch {
      return null;
    }
  }

  async function waitFor(read, milliseconds) {
    const deadline = Date.now() + milliseconds;
    while (Date.now() < deadline && !engine.isDestroyed) {
      const result = await read();
      if (result) return result;
      await sleep(250);
    }
    if (engine.isDestroyed) fail('gmail-stopped');
    return null;
  }

  const menu = await waitFor(async () => (await message('open-menu', campaignWorkspace))?.menuRequested, 15000);
  if (!menu) fail('ads-campaign-create-menu');
  const clicked = await waitFor(async () => {
    const url = await topUrl();
    if (url && campaignFirstPage(url)) return true;
    return (await message('click-campaign', campaignWorkspace))?.clicked;
  }, 8000);
  if (!clicked) fail('ads-campaign-menu-item');
  const ready = await waitFor(async () =>
    (await message('read-first', campaignFirstPage))?.firstScreen, 16000);
  if (!ready) fail('ads-campaign-unconfirmed');

  engine.gmailResult = 'ads-campaign-first-screen';
  return { data: engine.gmailResult, nextBlockId: this.getBlockConnections(block.id) };
}
