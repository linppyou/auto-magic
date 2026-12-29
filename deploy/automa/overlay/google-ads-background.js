import { sleep } from '@/utils/helper';
import { gmailAccountPath } from '@/workflowEngine/gmail-language';
import { googleAppsFrame, GOOGLE_ADS_TILE_MESSAGE, isGoogleAds } from '@/workflowEngine/google-ads';

export default async function openGoogleAds({ tabId, frameId, account }, sender) {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('offscreen.html')) return;

  const frames = await chrome.webNavigation.getAllFrames({ tabId });
  const main = frames?.find(frame => frame.frameId === 0);
  const menu = frames?.find(frame => frame.frameId === frameId && frame.parentFrameId === 0);
  if (!main || gmailAccountPath(new URL(main.url)) !== account || !menu || !googleAppsFrame(new URL(menu.url))) {
    return { code: 'gmail-ads-menu' };
  }

  const opened = new Set();
  const rememberOpenedTab = details => {
    if (details.sourceTabId === tabId && details.sourceFrameId === frameId) opened.add(details.tabId);
  };
  chrome.webNavigation.onCreatedNavigationTarget.addListener(rememberOpenedTab);
  try {
    let clicked = false;
    const menuDeadline = Date.now() + 9000;
    while (Date.now() < menuDeadline && !clicked) {
      try {
        const reply = await chrome.tabs.sendMessage(tabId, { type: GOOGLE_ADS_TILE_MESSAGE }, { frameId });
        clicked = reply?.clicked === true;
      } catch {
        // The launcher may still be loading its tiles.
      }
      if (!clicked) await sleep(250);
    }
    if (!clicked) return { code: 'gmail-ads-tile' };

    const tabDeadline = Date.now() + 15000;
    while (Date.now() < tabDeadline) {
      for (const openedId of opened) {
        try {
          const pages = await chrome.webNavigation.getAllFrames({ tabId: openedId });
          const top = pages?.find(frame => frame.frameId === 0);
          if (top && isGoogleAds(new URL(top.url))) return { code: 'gmail-ads-opened', tabId: openedId };
        } catch {
          // A tab may be closing or in the middle of its first navigation.
        }
      }
      await sleep(250);
    }
    return { code: 'gmail-ads-unconfirmed' };
  } finally {
    chrome.webNavigation.onCreatedNavigationTarget.removeListener(rememberOpenedTab);
  }
}
