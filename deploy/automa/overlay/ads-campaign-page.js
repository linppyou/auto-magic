import { sameAdsAccount } from '@/workflowEngine/ads-language';
import {
  ADS_CAMPAIGN_FIRST_HEADING, ADS_CAMPAIGN_MESSAGE, campaignFirstPage, campaignWorkspace,
} from '@/workflowEngine/ads-campaign';

const visible = element => element.getClientRects().length > 0 && getComputedStyle(element).visibility === 'visible';
const enabled = element => !element.hasAttribute('disabled') && element.getAttribute('aria-disabled') !== 'true';
const createSelector = 'uber-create-fab material-fab[role="button"][aria-label="Create"]';
const campaignSelector = 'material-select-item[role="menuitem"][aria-label="Campaign"]';
let campaignClickIssued = false;

function uniqueControl(selector) {
  const controls = Array.from(document.querySelectorAll(selector)).filter(element =>
    visible(element) && enabled(element));
  return controls.length === 1 ? controls[0] : null;
}

chrome.runtime.onMessage.addListener((request, sender, respond) => {
  if (request?.type !== ADS_CAMPAIGN_MESSAGE || sender.id !== chrome.runtime.id
      || sender.url !== chrome.runtime.getURL('background.bundle.js')) return;

  const url = new URL(location.href);
  if (!sameAdsAccount(url, request.account)) return;

  if (request.action === 'read-first') {
    const firstScreen = campaignFirstPage(url)
      && Array.from(document.querySelectorAll('h1,h2,h3,[role="heading"]')).some(heading =>
        visible(heading) && heading.innerText.trim() === ADS_CAMPAIGN_FIRST_HEADING);
    respond({ firstScreen });
    return;
  }
  if (!campaignWorkspace(url)) return;

  if (request.action === 'open-menu') {
    if (uniqueControl(campaignSelector)) {
      respond({ menuRequested: true });
      return;
    }
    const create = uniqueControl(createSelector);
    if (!create) {
      respond({ menuRequested: false });
      return;
    }
    create.click();
    respond({ menuRequested: true });
    return;
  }
  if (request.action !== 'click-campaign') return;

  if (campaignClickIssued) {
    respond({ clicked: true });
    return;
  }
  const campaign = uniqueControl(campaignSelector);
  if (!campaign) {
    respond({ clicked: false });
    return;
  }
  campaignClickIssued = true;
  respond({ clicked: true });
  campaign.click();
});
