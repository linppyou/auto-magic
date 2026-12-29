import { ADS_ORIGIN } from './ads-language.js';

export const ADS_CAMPAIGN_MESSAGE = 'auto-magic:ads-open-new-campaign';
export const ADS_CAMPAIGN_FIRST_PATH = '/aw/campaigns/new/business';
export const ADS_CAMPAIGN_FIRST_HEADING = 'Tell us about your business';

export function campaignWorkspace(url) {
  return url.origin === ADS_ORIGIN && /^\/aw\/(?:campaigns|overview|accountoverview)\/?$/.test(url.pathname);
}

export function campaignFirstPage(url) {
  return url.origin === ADS_ORIGIN && url.pathname === ADS_CAMPAIGN_FIRST_PATH;
}
