import { gmailAccountPath, isEnglish, LANGUAGE_MESSAGE, SETTINGS_HASH } from '@/workflowEngine/gmail-language';
import { googleAppsFrame, GOOGLE_APPS_MENU_MESSAGE } from '@/workflowEngine/google-ads';

function gmailNorm(value) {
  const text = String(value ?? '').toLowerCase();
  const [local, domain, ...rest] = text.split('@');
  return rest.length === 0 && domain && (domain === 'gmail.com' || domain === 'googlemail.com')
    ? local.replaceAll('.', '') + '@gmail.com' : text;
}

function languageSelect() {
  const matches = Array.from(document.querySelectorAll('select')).filter(select =>
    select.getClientRects().length > 0
    && Array.from(select.options).some(option => option.value === 'en')
    && Array.from(select.options).some(option => option.value === 'en-GB'));
  return matches.length === 1 ? matches[0] : null;
}

function saveButton() {
  const matches = Array.from(document.querySelectorAll(
    'button[guidedhelpid="save_changes_button"], input[type="submit"][guidedhelpid="save_changes_button"]'
  )).filter(button => button.getClientRects().length > 0);
  return matches.length === 1 ? matches[0] : null;
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  const signup = sender.url === chrome.runtime.getURL('auto-magic.html');
  if (![LANGUAGE_MESSAGE, GOOGLE_APPS_MENU_MESSAGE].includes(message?.type)
      || sender.id !== chrome.runtime.id || (!signup && sender.url !== chrome.runtime.getURL('background.bundle.js'))) return;

  const address = new URL(location.href);
  const account = gmailAccountPath(address);
  if (!account || account !== message.account) return;
  if (signup) {
    const emails = new Set();
    const profiles = document.querySelectorAll('a[href*="accounts.google.com/SignOutOptions"],[aria-label*="Google Account"],[aria-label*="Google 账号"]');
    for (const profile of profiles) {
      if (!profile.getClientRects().length) continue;
      const label = profile.getAttribute('aria-label') || profile.title || '';
      for (const match of label.toLowerCase().matchAll(/[a-z0-9_.%+-]+@[a-z0-9.-]+\.[a-z]{2,}/g)) emails.add(gmailNorm(match[0]));
    }
    if (!emails.size) return;
    if (emails.size !== 1 || !emails.has(gmailNorm(message.email))) {
      respond({ mismatch: true });
      return;
    }
  }
  if (message.type === GOOGLE_APPS_MENU_MESSAGE) {
    const buttons = Array.from(document.querySelectorAll(
      'a[aria-label="Google apps"], button[aria-label="Google apps"], a[aria-label="Google 应用"]'
    )).filter(button => button.getClientRects().length > 0);
    if (buttons.length !== 1) {
      respond({ opened: false });
      return;
    }
    const visibleMenu = Array.from(document.querySelectorAll('iframe[src]')).some(frame =>
      googleAppsFrame(new URL(frame.src)) && frame.getClientRects().length > 0
      && getComputedStyle(frame).visibility === 'visible');
    if (!visibleMenu && buttons[0].getAttribute('aria-expanded') !== 'true') buttons[0].click();
    respond({ opened: true });
    return;
  }
  const settings = address.hash === SETTINGS_HASH;
  const selection = settings ? languageSelect() : null;

  if (message.action === 'read') {
    respond({ settings, language: document.documentElement.lang, selected: selection?.value ?? null });
    return;
  }
  if (message.action !== 'save' || !settings || !selection || selection.disabled) return;
  if (isEnglish(selection.value)) {
    respond({ status: 'already-english' });
    return;
  }

  const save = saveButton();
  if (!save) {
    respond({ status: 'unavailable' });
    return;
  }
  const previous = selection.value;
  selection.value = 'en';
  selection.dispatchEvent(new Event('input', { bubbles: true }));
  selection.dispatchEvent(new Event('change', { bubbles: true }));
  if (selection.value !== 'en' || save.disabled) {
    selection.value = previous;
    selection.dispatchEvent(new Event('change', { bubbles: true }));
    respond({ status: 'unavailable' });
    return;
  }

  respond({ status: 'submitted' });
  save.click();
});
