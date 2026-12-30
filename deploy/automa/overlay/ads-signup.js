// Shared, side-effect-free DOM queries for the Ads signup content script.
export const BUTTON = 'button,a[href],material-button,[role="button"],[role="link"]';
export const CHECKBOX = 'input[type="checkbox"],[role="checkbox"]';
export const RADIO = 'input[type="radio"],[role="radio"]';
export const FIELD = 'input:not([type=hidden]):not([type=file]),textarea,select,[role="combobox"]';
export const LABEL = 'label,legend,h1,h2,h3,h4,[role="heading"],p,div,span';

export function visible(element) {
  return element?.isConnected && element.getClientRects().length > 0
    && !element.closest('[hidden],[inert],[aria-hidden="true"]')
    && getComputedStyle(element).visibility === 'visible';
}

export const enabled = el => visible(el) && !el.closest('[disabled],[aria-disabled="true"]')
  && !el.matches(':disabled');
export const clean = value => (value || '').normalize('NFKC').replace(/\p{Cf}/gu, '')
  .replace(/\s+/g, ' ').trim();
export const title = el => clean(el?.innerText);
export const all = (root, selector) => Array.from(root.querySelectorAll(selector)).filter(visible);
export const one = items => items.length === 1 ? items[0] : null;

export function controlName(el) {
  const ids = el.getAttribute('aria-labelledby')?.split(/\s+/) ?? [];
  return clean(el.getAttribute('aria-label'))
    || clean(ids.map(id => document.getElementById(id)?.innerText).join(' '))
    || clean(Array.from(el.labels ?? [], title).join(' '))
    || clean(el.getAttribute('placeholder'))
    || title(el);
}

export function matches(root, selector, label) {
  const isMatch = text => typeof label === 'string' ? text === label : label.test(text);
  const candidates = all(root, selector).filter(el => isMatch(controlName(el)) || isMatch(title(el)));
  // Google Material often nests a button in another labelled element.
  return candidates.filter(el => !candidates.some(child => el !== child && el.contains(child)));
}

export const find = (root, selector, name) => one(matches(root, selector, name));
export const button = (root, name) => find(root, BUTTON, name);
export const chosen = el => el.checked === true || el.getAttribute('aria-checked') === 'true'
  || el.getAttribute('aria-pressed') === 'true' || Boolean(el.querySelector('input:checked'));

// Gmail ignores dots in the local part; googlemail.com is an alias for gmail.com.
export function gmailNorm(value) {
  const text = String(value ?? '').toLowerCase();
  const [local, domain, ...rest] = text.split('@');
  return rest.length === 0 && domain && (domain === 'gmail.com' || domain === 'googlemail.com')
    ? local.replaceAll('.', '') + '@gmail.com' : text;
}

export function currentAccount(params, signup) {
  // Don't accept identity proof from form fields, suggested domains or a message in the page body.
  const cids = new Set();
  const emails = new Set();
  const headers = all(document,
    'account-ids,account-ids .account-info,header,[role="banner"],' +
    '[aria-label*="Google Account"],[aria-label*="Google 账号"],[aria-label*="Google 帳戶"]');
  const texts = headers.flatMap(el => [title(el), el.title, el.getAttribute('aria-label')]);
  // The compact Ads navigation hides the text of the active account. Its
  // dedicated account-ids header still carries the same active customer title.
  // Never read a customer list or infer the customer from URL parameters.
  for (const info of document.querySelectorAll('account-ids .account-info[title]')) {
    const active = clean(info.title).match(/^\d{3}-\d{3}-\d{4}(?=\s|$)/);
    if (active) texts.push(active[0]);
  }
  for (const address of document.querySelectorAll('account-ids .email')) texts.push(address.textContent);
  for (const text of texts.map(clean)) {
    for (const match of text.matchAll(/\b\d{3}-\d{3}-\d{4}\b/g)) cids.add(match[0].replaceAll('-', ''));
    for (const match of text.matchAll(/[a-z0-9_.%+-]+@[a-z0-9.-]+\.[a-z]{2,}/gi)) {
      emails.add(gmailNorm(match[0]));
    }
  }
  const titleCid = clean(document.title).match(/^\d{3}-\d{3}-\d{4}\b/);
  if (titleCid) cids.add(titleCid[0].replaceAll('-', ''));
  const identity = {};
  if (emails.size === 1) identity.email = one([...emails]);
  if (cids.size === 1) identity.cid = one([...cids]);
  if (emails.size > 1 || cids.size > 1) return { identity, error: 'identity-ambiguous' };

  const email = gmailNorm(clean(params.email));
  const cid = clean(params.cid).replaceAll('-', '');
  if ((cid && identity.cid && cid !== identity.cid) || (email && identity.email && email !== identity.email)) {
    return { identity, error: 'identity-mismatch' };
  }
  if ((!email && !cid) || (email && !identity.email) || (cid && !identity.cid)
      || (signup && !email) || (!signup && !identity.cid)) {
    return { identity, error: 'identity-missing' };
  }
  return { identity };
}

export function activeRoot() {
  const dialogs = all(document, 'dialog[open],[role="dialog"],[role="alertdialog"],[aria-modal="true"]')
    .filter(el => title(el) && (el.getAttribute('aria-modal') === 'true' || all(el, BUTTON + ',' + FIELD).length));
  const foreground = dialogs.filter(el => !dialogs.some(child => child !== el && el.contains(child)));
  return foreground.length ? one(foreground) : document.body;
}

export function verificationStatus(root) {
  const text = title(root);
  if (/\b(?:verification failed|verification was unsuccessful|verification denied|documents? (?:were|was) rejected)\b|验证未通过|验证失败/i.test(text)) {
    return 'rejected';
  }
  if (/More information (?:is )?required|Provide additional (?:information|documents)|需要补充资料/i.test(text)) {
    return 'supplement';
  }
  if (/\b(?:Verification in progress|Your documents are being reviewed|We're reviewing your documents)\b|验证审核中/i.test(text)
      || (/Under review|审核中/i.test(text) && /Advertiser verification|identity verification|广告客户验证/i.test(text))) {
    return 'reviewing';
  }
  if (matches(root, BUTTON, /^(?:Start task|Continue task|Resume task|Submit|Pay now|开始任务)\b/i).length) {
    return 'required';
  }
  if (/\b(?:Advertiser verification completed|Identity verified|Your verification was successful|Verification successful)\b|广告客户验证已完成|身份验证已通过/i.test(text)) {
    return 'verified';
  }
  if (/Advertiser verification/i.test(text) && /Completed tasks/i.test(text)
      && button(root, /^Reset verification$/i) && !/tasks to get verified/i.test(text)
      && [/questions about your organi[sz]ation/i, /European Union political ads/i,
        /who pays for your ads/i, /confirmed your SSN number/i].every(pattern => pattern.test(text))) {
    return 'verified';
  }
  return null;
}

// Google can also show a campaign budget, balance and receipts in the same view.
// Only accept an unambiguous, explicitly denominated USD amount for this one-off payment.
export function paymentAmount(root) {
  const amounts = [];
  const lines = root.innerText.split('\n').map(clean).filter(Boolean);
  for (const [index, line] of lines.entries()) {
    const match = /^(?:one-off payment amount|amount to pay|payment amount|total due|amount|一次性付款金额)\s*:?\s*(.*)$/i.exec(line);
    if (!match) continue;
    const value = match[1] || lines[index + 1] || '';
    const money = /^(?:(?:USD\s*\$?|US\$)\s*(\d+)(?:\.(\d{2}))?|\$?\s*(\d+)(?:\.(\d{2}))?\s*USD)$/i.exec(value);
    if (!money) return null;
    amounts.push((money[1] ?? money[3]) + '.' + (money[2] ?? money[4] ?? '00'));
  }
  const amount = one(amounts);
  return amount && /[1-9]/.test(amount) ? { amount, currency: 'USD' } : null;
}
