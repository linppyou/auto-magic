import BrowserAPIService from '@/service/browser-api/BrowserAPIService';
import { sleep } from '@/utils/helper';
import { sameAdsAccount } from '@/workflowEngine/ads-language';
import { ADS_ONBOARDING_MESSAGE, normalizeWebsiteUrl, onboardingPage } from '@/workflowEngine/ads-onboarding';

const steps = ['business', 'review', 'link', 'goal', 'confirm'];

export default async function adsBusinessOnboarding(block) {
  const engine = this.engine;
  const tabId = engine.googleAdsTabId;
  const account = engine.googleAdsAccount;
  const website = normalizeWebsiteUrl(engine.referenceData.variables.website_url);
  engine.gmailResult = 'ads-onboarding-unconfirmed';

  function fail(code) {
    engine.gmailResult = code;
    throw new Error(code);
  }
  if (!website) fail('ads-website-required');
  if (!Number.isInteger(tabId) || tabId <= 0 || !account) fail('ads-tab-missing');

  async function message(action, expectedStage) {
    let top;
    try {
      const frames = await BrowserAPIService.webNavigation.getAllFrames({ tabId });
      top = frames?.find(frame => frame.frameId === 0);
    } catch {
      return null;
    }
    if (!top) return null;
    const url = new URL(top.url);
    if (!onboardingPage(url)) return null;
    if (!sameAdsAccount(url, account)) fail('ads-account-changed');

    const request = { type: ADS_ONBOARDING_MESSAGE, account, action, expectedStage };
    if (action === 'advance' && expectedStage === 'business') request.website = website;
    try {
      return await BrowserAPIService.tabs.sendMessage(tabId, request, { frameId: 0 });
    } catch {
      return null;
    }
  }

  function verifyTransition(result, current) {
    if (['other', 'objective', 'campaign-type'].includes(result?.stage)) fail('ads-onboarding-other-wizard');
    if (steps.indexOf(result?.stage) > steps.indexOf(current) + 1) fail('ads-onboarding-unconfirmed');
  }

  const finish = (code) => {
    engine.gmailResult = code;
    return { data: code, nextBlockId: this.getBlockConnections(block.id) };
  };

  async function advanceSales() {
    const deadline = Date.now() + 20000;
    let requested = false;
    while (Date.now() < deadline && !engine.isDestroyed) {
      const state = await message('read');
      if (requested && state?.stage === 'campaign-type') return true;
      if (requested && state?.stage === 'review') return false;
      if (state?.stage === 'objective') {
        requested = true;
        await message('advance', 'objective');
      }
      await sleep(350);
    }
    if (engine.isDestroyed) fail('gmail-stopped');
    fail('ads-onboarding-sales');
  }

  for (const current of steps) {
    const deadline = Date.now() + (current === 'review' ? 26000 : 20000);
    let completed = false;
    let attempted = false;
    while (Date.now() < deadline && !engine.isDestroyed && !completed) {
      const state = await message('read');
      if (state?.stage === 'objective' && block.data.allowSalesObjective === true
          && (current === 'review' || (current === 'business' && attempted))) {
        if (await advanceSales()) return finish('ads-onboarding-campaign-type');
        completed = current === 'business';
        continue;
      }
      verifyTransition(state, current);
      if (state?.stage === current) {
        attempted = true;
        const result = await message('advance', current);
        verifyTransition(result, current);
        completed = result?.done === true;
      } else if (steps.indexOf(state?.stage) === steps.indexOf(current) + 1) {
        // Navigation can unload the previous document before its click reply reaches us.
        if (!attempted) fail('ads-onboarding-unconfirmed');
        completed = true;
      }
      if (!completed) await sleep(350);
    }
    if (engine.isDestroyed) fail('gmail-stopped');
    if (!completed) fail('ads-onboarding-' + current);
  }

  return finish('ads-onboarding-ready');
}
