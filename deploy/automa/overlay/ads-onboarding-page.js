import { sameAdsAccount } from '@/workflowEngine/ads-language';
import {
  ACCOUNT_FIELDS, ADS_ONBOARDING_MESSAGE, BUSINESS_FIELDS, normalizeWebsiteUrl, onboardingPage,
} from '@/workflowEngine/ads-onboarding';

const titleOf = element => (element?.innerText ?? '').trim().replace(/\s+/g, ' ');
const visible = element => element.getClientRects().length > 0 && getComputedStyle(element).visibility === 'visible';
const enabled = element => !element.hasAttribute('disabled') && element.getAttribute('aria-disabled') !== 'true';
const controls = 'button, a[href], [role="button"], [role="menuitem"]';
const labels = 'h1,h2,h3,h4,label,[role="heading"],div,span';
const checkboxSelector = 'material-checkbox[role="checkbox"],input[type="checkbox"],[role="checkbox"]';
const chipsSelector = 'material-chip,mat-chip,material-chip-item,chip-item,[role="listitem"]';
const clicked = new Set();

function exact(root, selector, label) {
  const matches = Array.from(root.querySelectorAll(selector)).filter(element =>
    visible(element) && [titleOf(element), element.getAttribute('aria-label')].includes(label));
  const leaves = matches.filter(element => !matches.some(child => child !== element && element.contains(child)));
  return leaves.length === 1 ? leaves[0] : null;
}

function unique(root, selector) {
  const matches = Array.from(root.querySelectorAll(selector)).filter(visible);
  return matches.length === 1 ? matches[0] : null;
}

function setInput(input, value) {
  input.focus();
  const prototype = input.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(prototype, 'value').set.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
  input.blur();
}

function stage() {
  if (exact(document, labels, 'Confirm your account settings')) return 'confirm';
  if (exact(document, controls, 'Set up an account only')) return 'goal';
  if (exact(document, labels, 'Link more accounts')) return 'link';
  if (exact(document, labels, BUSINESS_FIELDS.description)) return 'review';
  if (exact(document, labels, 'Tell us about your business')) return 'business';
  const wizard = unique(document, 'campaign-construction-selection');
  if (wizard && exact(document, labels, 'Select a campaign type')) return 'campaign-type';
  if (exact(document, labels, 'Choose your objective')) return wizard ? 'objective' : 'other';
  return 'waiting';
}

function advanceSalesObjective() {
  const wizard = unique(document, 'campaign-construction-selection');
  if (!wizard) return false;

  const headings = Array.from(wizard.querySelectorAll(
    'marketing-objective-card-v2 selection-card span[role="heading"]'
  )).filter(heading => visible(heading) && titleOf(heading) === 'Sales');
  const cards = new Set(headings.map(heading => heading.closest('selection-card')));
  if (cards.size !== 1) return false;

  const card = headings[0].closest('selection-card');
  if (!enabled(card) || card.closest('[inert],[aria-disabled="true"]')) return false;
  if (!headings.some(heading => heading.parentElement.classList.contains('selected'))) {
    clickOnce(headings[0], 'sales-objective');
    return false;
  }

  const next = exact(wizard, 'button', 'Continue');
  if (!next || next.matches(':disabled') || next.closest('[inert]')) return false;
  return clickOnce(next, 'sales-continue');
}

function clickOnce(element, action) {
  if (clicked.has(action)) return true;
  if (!element || !enabled(element)) return false;
  clicked.add(action);
  element.click();
  return true;
}

function websiteInput() {
  const radios = Array.from(document.querySelectorAll('material-radio[role="radio"]'))
    .filter(visible).filter(radio => radio.innerText.split('\n').some(part => part.trim() === 'A website'));
  const radio = radios.length === 1 ? radios[0] : null;
  if (!radio || !enabled(radio)) return null;
  if (radio.getAttribute('aria-checked') !== 'true') {
    clickOnce(radio, 'website-choice');
    return null;
  }
  return unique(radio.parentElement, 'input[type="text"],input[type="url"]');
}

function sectionFor(label, selector, otherLabels) {
  const anchor = exact(document, labels, label);
  for (let section = anchor?.parentElement; section && section !== document.body; section = section.parentElement) {
    if (otherLabels.some(other => exact(section, labels, other))) return null;
    if (Array.from(section.querySelectorAll(selector)).some(visible)) return section;
  }
  return null;
}

function reviewState() {
  const keys = Object.values(BUSINESS_FIELDS);
  const section = (label, selector) => sectionFor(label, selector, keys.filter(other => other !== label));
  const description = section(BUSINESS_FIELDS.description, 'textarea');
  const products = section(BUSINESS_FIELDS.products, 'input,' + chipsSelector);
  const pages = section(BUSINESS_FIELDS.pages, checkboxSelector);
  const textarea = description && unique(description, 'textarea');
  if (!textarea || !products || !pages) return null;

  const chips = Array.from(products.querySelectorAll(chipsSelector)).filter(visible);
  const selected = Array.from(pages.querySelectorAll(checkboxSelector)).filter(visible).filter(checkbox =>
    checkbox.checked === true || checkbox.getAttribute('aria-checked') === 'true'
      || checkbox.querySelector('input[type="checkbox"]')?.checked === true);
  return { textarea, chips, selected };
}

function reviewCleanup() {
  const review = reviewState();
  if (!review) return false;
  if (review.textarea.value) {
    if (!enabled(review.textarea)) return false;
    setInput(review.textarea, '');
    return false;
  }
  if (review.chips.length) {
    const remove = Array.from(review.chips[0].querySelectorAll(
      'button,[role="button"],[aria-label],[title],material-icon'
    )).filter(visible).filter(enabled).filter(element =>
      /^remove(?:\s|$)/i.test(element.getAttribute('aria-label') ?? element.getAttribute('title') ?? '')
        || /^(?:close|×)$/.test(titleOf(element)));
    const leaves = remove.filter(e => !remove.some(child => child !== e && e.contains(child)));
    if (leaves.length === 1) leaves[0].click();
    return false;
  }
  if (review.selected.length) {
    const box = review.selected[0];
    if (enabled(box)) box.click();
    return false;
  }
  return true;
}

function chosenText(field) {
  return field.tagName === 'SELECT'
    ? field.selectedOptions[0]?.textContent.trim() ?? ''
    : (field.innerText.split('\n').find(part => part.trim() && part.trim() !== 'arrow_drop_down') ?? '').trim();
}

const settingsSelector = 'select,[role="combobox"],[role="button"][aria-haspopup="listbox"]';

function accountSettings() {
  const names = ACCOUNT_FIELDS.map(field => field.name);
  for (const field of ACCOUNT_FIELDS) {
    const section = sectionFor(field.name, settingsSelector, names.filter(name => name !== field.name));
    const selector = section && unique(section, settingsSelector);
    if (!selector) return false;
    if (field.matches(chosenText(selector))) continue;
    if (!enabled(selector)) return false;
    if (selector.tagName === 'SELECT') {
      const choices = Array.from(selector.options).filter(option => field.matches(option.textContent.trim()));
      if (choices.length === 1) {
        selector.value = choices[0].value;
        selector.dispatchEvent(new Event('change', { bubbles: true }));
      }
      return false;
    }
    if (selector.getAttribute('aria-expanded') !== 'true') {
      clickOnce(selector, 'open-' + field.name);
      return false;
    }
    const choices = Array.from(document.querySelectorAll('[role="option"]')).filter(visible)
      .filter(option => field.matches(titleOf(option)));
    if (choices.length === 1) clickOnce(choices[0], 'select-' + field.name);
    return false;
  }
  return true;
}

function runAction(request, current) {
  if (request.action === 'read') return { stage: current };
  if (request.expectedStage !== current) return { stage: current, done: false };

  if (current === 'business') {
    const desired = normalizeWebsiteUrl(request.website);
    const input = websiteInput();
    if (!desired || !input || !enabled(input)) return { stage: current, done: false };
    if (normalizeWebsiteUrl(input.value) !== desired) setInput(input, desired);
    const matches = normalizeWebsiteUrl(input.value) === desired && input.getAttribute('aria-invalid') !== 'true';
    const next = exact(document, 'material-button.next-button[role="button"]', 'Next');
    return { stage: current, done: matches && clickOnce(next, 'business-next') };
  }
  if (current === 'review') {
    if (!reviewCleanup()) return { stage: current, done: false };
    const next = exact(document, controls, 'Next');
    return { stage: current, done: clickOnce(next, 'review-next') };
  }
  if (current === 'link') {
    return { stage: current, done: clickOnce(exact(document, controls, 'Skip'), 'link-skip') };
  }
  if (current === 'goal') {
    return { stage: current, done: clickOnce(exact(document, controls, 'Set up an account only'), 'account-only') };
  }
  if (current === 'confirm') {
    return { stage: current, done: accountSettings() };
  }
  if (current === 'objective' && request.action === 'advance') {
    return { stage: current, done: advanceSalesObjective() };
  }
  return { stage: current, done: false };
}

chrome.runtime.onMessage.addListener((request, sender, respond) => {
  if (request?.type !== ADS_ONBOARDING_MESSAGE || sender.id !== chrome.runtime.id
      || sender.url !== chrome.runtime.getURL('background.bundle.js')) return;
  const url = new URL(location.href);
  if (!onboardingPage(url) || !sameAdsAccount(url, request.account)) return;
  respond(runAction(request, stage()));
});
