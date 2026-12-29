export const GOOGLE_APPS_MENU_MESSAGE = 'auto-magic:google-apps-menu';
export const GOOGLE_ADS_TILE_MESSAGE = 'auto-magic:google-ads-tile';

export function googleAppsFrame(url) {
  return url.origin === 'https://ogs.google.com'
    && /^\/(?:u\/\d+\/)?widget\/app(?:\/|$)/.test(url.pathname);
}

export function isGoogleAds(url) {
  return url.protocol === 'https:' && !url.port
    && ['ads.google.com', 'adwords.google.com'].includes(url.hostname);
}
