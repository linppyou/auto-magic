import { MAIL_ORIGIN } from '@/workflowEngine/gmail-language';
import { googleAppsFrame, GOOGLE_ADS_TILE_MESSAGE, isGoogleAds } from '@/workflowEngine/google-ads';

let clickIssued = false;

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (message?.type !== GOOGLE_ADS_TILE_MESSAGE
      || sender.id !== chrome.runtime.id
      || !['background.bundle.js', 'auto-magic.html'].some(file => sender.url === chrome.runtime.getURL(file))
      || !googleAppsFrame(new URL(location.href)) || location.ancestorOrigins[0] !== MAIL_ORIGIN) return;

  if (clickIssued) {
    respond({ clicked: true });
    return;
  }
  const tiles = Array.from(document.querySelectorAll('a[href]')).filter(link =>
    isGoogleAds(new URL(link.href)) && link.getClientRects().length > 0);
  if (tiles.length !== 1) {
    respond({ clicked: false });
    return;
  }

  const tile = tiles[0];
  tile.scrollIntoView({ block: 'nearest' });
  clickIssued = true;
  respond({ clicked: true });
  tile.click();
});
