import {
  ADS_ORIGIN, ADS_PREFERENCES, ADS_LANGUAGE_MESSAGE, englishDisplayChoice, englishUSChoice, sameAdsAccount,
} from '@/workflowEngine/ads-language';
import { isEnglish } from '@/workflowEngine/gmail-language';
import { currentAccount } from './ads-signup';

const visible = element => element.getClientRects().length > 0;
const label = element => element?.innerText.split('\n')[0].trim() ?? '';
const disabled = element => element.hasAttribute('disabled') || element.getAttribute('aria-disabled') === 'true';

function uniqueVisible(root, selector) {
  const matches = Array.from(root.querySelectorAll(selector)).filter(visible);
  return matches.length === 1 ? matches[0] : null;
}

function preferencesPanel() {
  return uniqueVisible(document, 'preferences-view language-editor material-expansionpanel');
}

function scopedPage(account) {
  const url = new URL(location.href);
  return url.origin === ADS_ORIGIN && url.pathname === ADS_PREFERENCES && sameAdsAccount(url, account);
}

function readControls(panel) {
  const expanded = panel.querySelector('[role="button"][aria-expanded]');
  if (expanded?.getAttribute('aria-expanded') === 'false') expanded.click();

  const language = uniqueVisible(panel, '.display-language-dropdown [role="button"][aria-haspopup="listbox"]');
  const numberFormat = uniqueVisible(panel, '.number-format-dropdown [role="button"][aria-haspopup="listbox"]');
  const locale = document.documentElement.lang;
  return { language, numberFormat, locale };
}

async function waitFor(read, milliseconds) {
  const deadline = Date.now() + milliseconds;
  while (Date.now() < deadline) {
    const value = read();
    if (value) return value;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  return null;
}

async function prepareSave(panel, account, allowAutomaticNumberFormat, stillBound) {
  const { language, numberFormat, locale } = readControls(panel);
  const originalFormat = label(numberFormat);
  if (!language || !originalFormat) return { status: 'unavailable' };
  if (englishDisplayChoice(label(language), locale)) return { status: 'already-english' };

  if (language.getAttribute('aria-expanded') !== 'true') language.click();
  const target = await waitFor(() => {
    if (!scopedPage(account)) return null;
    const options = Array.from(document.querySelectorAll('material-select-dropdown-item[role="option"]'))
      .filter(visible).filter(option => englishUSChoice(label(option), locale));
    return options.length === 1 ? options[0] : null;
  }, 5000);
  if (!target || !scopedPage(account) || !stillBound()) return { status: 'option-unavailable' };
  target.click();

  const updated = await waitFor(() => {
    if (!scopedPage(account)) return null;
    const controls = readControls(panel);
    if (!englishUSChoice(label(controls.language), controls.locale)) return null;
    const save = uniqueVisible(panel, 'material-button.btn-yes[role="button"]');
    const format = label(controls.numberFormat);
    return save && !disabled(save) && format ? { save, format } : null;
  }, 4500);
  if (!updated) return { status: 'unavailable' };
  if (updated.format !== originalFormat && allowAutomaticNumberFormat !== true) {
    uniqueVisible(panel, 'material-button.btn-no[role="button"]')?.click();
    return { status: 'number-format-changed' };
  }
  return { status: 'submitted', save: updated.save };
}

chrome.runtime.onMessage.addListener((request, sender, respond) => {
  const signup = sender.url === chrome.runtime.getURL('auto-magic.html');
  if (request?.type !== ADS_LANGUAGE_MESSAGE || sender.id !== chrome.runtime.id
      || (!signup && sender.url !== chrome.runtime.getURL('background.bundle.js')) || !scopedPage(request.account)) return;
  const stillBound = () => !signup || (request.target?.cid && !currentAccount(request.target, false).error);
  if (!stillBound()) return;

  const panel = preferencesPanel();
  if (!panel) return;
  if (request.action === 'read') {
    const panelClosed = panel.querySelector('[role="button"][aria-expanded]')
      ?.getAttribute('aria-expanded') === 'false';
    const { language, numberFormat, locale } = readControls(panel);
    if (language && label(numberFormat)) {
      const selected = label(language);
      respond({
        english: englishDisplayChoice(selected, locale),
        englishUS: englishUSChoice(selected, locale),
        interfaceEnglish: isEnglish(locale),
        panelClosed,
      });
    }
    return;
  }
  if (request.action !== 'save') return;
  prepareSave(panel, request.account, request.allowAutomaticNumberFormat, stillBound).then(({ status, save }) => {
    respond({ status });
    if (save?.isConnected && !disabled(save) && scopedPage(request.account) && stillBound()) save.click();
  }, () => respond({ status: 'unavailable' }));
  return true;
});
