import {
  ACCOUNT_FIELDS, BUSINESS_FIELDS, normalizeWebsiteUrl,
} from '@/workflowEngine/ads-onboarding';
import controls from '@/utils/ads-actions.json';
import {
  BUTTON, CHECKBOX, FIELD, LABEL, RADIO, activeRoot, all, button, chosen, clean, controlName,
  currentAccount, enabled, find, matches, one, paymentAmount, title, verificationStatus,
} from './ads-signup.js';

const TYPE = 'auto-magic:ads-signup';
const SELECT = 'select,[role="combobox"],[role="button"][aria-haspopup="listbox"]';
const CHIP = 'material-chip,mat-chip,material-chip-item,chip-item,[role="listitem"]';
const SIGNUP_PATH = /^\/(?:aw\/)?signup(?:\/|$)/;
const WORKSPACE_PATH = /^\/aw\/(?:campaigns|overview|accountoverview)\/?$/;
const POLICY_PATH = /^\/aw\/policy\/account\/?$/;
const TARGETS = /^\/(?:aw\/(?:signup(?:\/.*)?|policy\/account|campaigns|overview|accountoverview)|signup|nav\/selectaccount)?\/?$/;
const SUBMIT = /^(?:Submit|Submit answer|提交|提交回答)$/i;
const WEBSITE_FIELD = /^(?:Website URL|Enter (?:a )?(?:web ?page |website )?URL|网站网址)(?:\s*(?:[,(]\s*(?:required|必填|必須|필수|obligatorio|obligatoire)\s*\)?|\*))?$/i;
const TEXT_FIELD = 'input[type=text],input[type=url],input[type=search],input:not([type]),textarea';
const actionsUsed = new Set();

// A read computes a single possible action without touching the page. Only the
// trusted bridge can execute it, after rechecking the expected stage and grant.
const blocked = error => ({ error });
const missing = needs => ({ needs });
const advance = (run, required, actionId) => ({ run, required, actionId });

function click(element, required, actionId) {
  if (!element) return blocked('control-missing');
  if (!enabled(element)) return blocked('control-disabled');
  if (element.matches('a[href]')) {
    const href = new URL(element.href, location.href);
    if (href.origin !== location.origin || !TARGETS.test(href.pathname)) return blocked('unexpected-link');
  }
  return advance(() => element.click(), required, actionId);
}

function setValue(input, value) {
  if (!enabled(input) || input.readOnly) return blocked('field-disabled');
  return advance(() => {
    const prototype = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, 'value').set.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.blur();
  });
}

function selectOption(element, match) {
  if (!element) return blocked('selection-missing');
  if (element.tagName === 'SELECT') {
    if (match(clean(element.selectedOptions[0]?.textContent), element.value)) return null;
    const choice = one([...element.options].filter(opt => !opt.disabled && match(clean(opt.textContent), opt.value)));
    if (!choice || !enabled(element)) return blocked('option-unavailable');
    return advance(() => {
      element.value = choice.value;
      element.dispatchEvent(new Event('input', { bubbles: true }));
      element.dispatchEvent(new Event('change', { bubbles: true }));
    });
  }
  // Material comboboxes expose the label and selected value as separate
  // aria-labelledby nodes; innerText contains both ("Profile type Individual").
  const labelled = (element.getAttribute('aria-labelledby') || '').split(/\s+/)
    .map(id => document.getElementById(id)).filter(Boolean);
  const selected = clean(element.getAttribute('aria-valuetext') || element.value
    || (labelled.length > 1 ? labelled[labelled.length - 1].innerText : element.innerText))
    .replace(/ arrow_drop_down$/, '');
  if (match(selected, element.getAttribute('data-value'))) return null;
  if (element.getAttribute('aria-expanded') !== 'true') return click(element);
  let list = document.getElementById(element.getAttribute('aria-controls'));
  if (!list || !list.querySelector('[role="option"]')) list = one(all(document, '[role="listbox"]'));
  if (!list) return blocked('listbox-missing');
  const option = one(all(list, '[role="option"]').filter(opt => match(title(opt), opt.getAttribute('data-value'))));
  return click(option);
}

function section(root, label, selector, otherLabels) {
  const anchor = find(root, LABEL, label);
  for (let el = anchor?.parentElement; el && el !== root; el = el.parentElement) {
    if (otherLabels.some(other => matches(el, LABEL, other).length)) return null;
    if (all(el, selector).length) return el;
  }
  return null;
}

function controlLabel(selectors, key) {
  return typeof selectors?.[key] === 'string' ? clean(selectors[key]) : '';
}

function namedButton(root, pattern, selectors, key) {
  const label = controlLabel(selectors, key);
  // An authored label can select among the recognized controls for this
  // operation. It cannot redefine a submit or navigation into a different action.
  return label ? one(matches(root, BUTTON, pattern).filter(el => (
    controlName(el) === label || title(el) === label
  ))) : button(root, pattern);
}

function websiteInput(root, selectors, radio) {
  const label = controlLabel(selectors, 'business.website');
  if (label) return find(root, TEXT_FIELD, label);
  return find(root, 'input', WEBSITE_FIELD)
    || one(all(radio?.parentElement || root, 'input[type=url],input[type=text]'));
}

function website(root, params, selectors, operation) {
  const desired = normalizeWebsiteUrl(params.website_url);
  if (!desired) return missing('website_url');
  const radio = find(root, RADIO, /^(?:A website|Your website|我的网站)(?:$|\s)/i);
  if (radio && !chosen(radio)) return operation ? blocked('website-missing') : click(radio);
  const input = websiteInput(root, selectors, radio);
  if (!input || input.type === 'password') return blocked('website-missing');
  if (normalizeWebsiteUrl(input.value) !== desired) {
    return operation === 'business.next' ? blocked('website-invalid') : setValue(input, desired);
  }
  if (input.getAttribute('aria-invalid') === 'true' || !input.validity.valid) return blocked('website-invalid');
  if (operation === 'business.website') return { operationDone: true };
  return click(namedButton(root, /^(?:Next|Continue|下一步|继续)$/i, selectors, 'business.next'));
}

function reviewFields(root, selectors) {
  const fields = [
    /^(?:Describe what makes your business unique|Business description)$/i,
    /^(?:(?:What specific products or services are you advertising in this campaign|What products or services is your business advertising)\?|Enter product or service)$/i,
    /^Select web pages to get relevant image suggestions for your ads$/i,
  ];
  const area = (index, selector) => section(root, fields[index], selector, fields.filter((_, i) => i !== index));
  // Some signup pages place description and products beneath one shared parent.
  const insights = one(all(root, 'business-insights-view'));
  const combined = insights && fields.every(label => find(insights, LABEL, label)) ? insights : null;
  const description = area(0, 'textarea') || combined;
  const productInput = find(root, 'input', fields[1]);
  const products = area(1, 'input,' + CHIP) || combined || productInput?.parentElement || null;
  const pages = area(2, CHECKBOX + ',[aria-pressed]');
  const descriptionLabel = controlLabel(selectors, 'review.description');
  const productLabel = controlLabel(selectors, 'review.product');
  const textarea = descriptionLabel ? find(root, 'textarea', descriptionLabel)
    : description && one(all(description, 'textarea'));
  const product = productLabel ? find(root, 'input[type=text],input:not([type]),input[type=search]', productLabel)
    : products && one(all(products, 'input[type=text],input:not([type]),input[type=search]'));
  return { textarea, product, products, pages };
}

function review(root, selectors) {
  const { textarea, product, products, pages } = reviewFields(root, selectors);
  if (!textarea || !product || !pages) return blocked('review-incomplete');
  if (textarea.value) return setValue(textarea, '');
  if (product.value) return setValue(product, '');
  const chips = all(products, CHIP);
  if (chips.length) {
    return click(find(chips[0], BUTTON + ',material-icon,[title]', /^(?:Remove|Delete|移除|删除)(?:\s.*)?$|^(?:close|×|✕)$/i));
  }
  const remove = matches(products, BUTTON, /^(?:Remove|Delete)\s+.+$/i);
  if (remove.length) return click(remove[0]);
  const checked = all(pages, CHECKBOX + ',[aria-pressed]').find(chosen);
  if (checked) return click(checked);
  return click(namedButton(root, /^(?:Next|下一步)$/i, selectors, 'review.next'));
}

function settings(root, params, selectors) {
  if ((params.country && params.country !== 'US') || (params.currency && params.currency !== 'USD')
      || (params.timezone && params.timezone !== 'America/Los_Angeles')) return blocked('region-mismatch');
  for (const field of ACCOUNT_FIELDS) {
    const group = section(root, field.name, SELECT, ACCOUNT_FIELDS.filter(f => f !== field).map(f => f.name));
    const control = find(root, SELECT, field.name) || (group && one(all(group, SELECT)));
    const change = selectOption(control, field.matches);
    if (change) return change;
  }
  return click(namedButton(root, /^(?:Continue|继续)$/i, selectors, 'settings.continue'), 'settings', 'settings');
}

function radioChoice(group, label) {
  const radio = find(group, RADIO, label);
  if (!radio) return blocked('choice-ambiguous');
  return chosen(radio) ? null : click(radio);
}

function booleanChoice(group, answer) {
  if (typeof answer !== 'boolean') return blocked('answer-required');
  return radioChoice(group, answer ? /^(?:Yes|是)(?:$|[ ,，])/i : /^(?:No|否)(?:$|[ ,，])/i);
}

const personalFields = [
  ['full_name', /^(?:Full name|Legal name|Name on ID|法定姓名|全名)$/i],
  ['street', /^(?:Street address|Address line 1|街道地址)$/i],
  ['city', /^(?:City|城市)$/i],
  ['state', /^(?:State|State\/Province|州|州\/省)$/i],
  ['zip', /^(?:Zip(?: code)?|Postal code|邮政编码|邮编)$/i],
  ['dob', /^(?:Date of birth|Birth date|出生日期)$/i],
  ['ssn', /^(?:(?:Last (?:4|four) digits of (?:your )?)?(?:Social Security number|SSN)(?: \(SSN\))?|社会保障号)$/i],
];
const paymentFields = [
  ['card_number', /^(?:Card number|卡号|信用卡号码)$/i],
  ['expiry', /^(?:MM\s*\/\s*YY|Expiration date(?:, 2 digit month, 2 digit year)?|有效期)$/i],
  ['cvv', /^(?:Security code|CVC|CVV|安全码)$/i],
  ['name', /^(?:Cardholder name|Name on card|持卡人姓名)$/i],
];
const billingFields = [
  ['name', /^(?:Legal name|Full name|法定姓名|全名)$/i],
  ...personalFields.slice(1, 5),
];

function fieldValue(field, key, raw) {
  if (key === 'dob' && field.type !== 'date' && /^\d{4}-\d{2}-\d{2}$/.test(raw)) {
    const [year, month, day] = raw.split('-');
    return month + '/' + day + '/' + year;
  }
  if (key === 'ssn' && /^Last (?:4|four) digits/i.test(controlName(field))) return raw.slice(-4);
  return raw;
}

function fill(root, fields, data, required, scope, selectors) {
  const found = new Set();
  for (const [key, label] of fields) {
    const known = matches(root, FIELD, label);
    const name = controlLabel(selectors, scope + '.' + key);
    const candidates = name ? known.filter(el => controlName(el) === name || title(el) === name) : known;
    if (name && known.length && !candidates.length) return blocked('field-missing');
    if (candidates.length > 1) return blocked('field-ambiguous');
    const input = one(candidates);
    if (!input) continue;
    found.add(key);
    if (!data[key]) return blocked('field-required');
    const value = fieldValue(input, key, data[key]);
    if (input.matches(SELECT)) {
      const option = selectOption(input, (name, id) => name === value || id === value);
      if (option) return option;
      continue;
    }
    if (!input.matches('input,textarea') || input.matches('[type=radio],[type=checkbox],[type=submit]')) {
      return blocked('field-type');
    }
    const compare = ['card_number', 'ssn', 'expiry'].includes(key)
      ? text => clean(text).replace(/[\s-]/g, '') : clean;
    if (compare(input.value) !== compare(value)) return setValue(input, value);
    if (input.getAttribute('aria-invalid') === 'true' || !input.validity.valid) return blocked('field-invalid');
  }
  if (!required.every(key => found.has(key))) return blocked('field-missing');
  return null;
}

function billing(root, params, selectors) {
  const data = params.billing;
  if (!data) return missing('billing');
  const cardOption = one(all(root, '[role="option"]').filter(opt =>
    /^(?:Add credit or debit card|添加信用卡或借记卡)(?:$|\s)/i.test(title(opt))));
  if (cardOption) return click(cardOption);
  const profile = button(root, /^(?:Create a payments profile|Create new payments profile|创建付款资料)$/i);
  const method = button(root, /^(?:Add payment method|Add credit or debit card|添加付款方式|添加信用卡)$/i);
  if (profile && !matches(root, FIELD, billingFields[0][1]).length) return click(profile);
  if (method && enabled(method)) return click(method);

  const create = button(root, /^(?:Create|创建)$/i);
  if (create && /payments profile|付款资料/i.test(title(root))) {
    const type = find(root, SELECT, /^(?:(?:Profile type|Account type|资料类型|账号类型))(?:\s+(?:Organization|Individual|Nonprofit|Government|个人|组织|非营利组织|政府))?$/i);
    if (type) {
      const choice = selectOption(type, name => /^(?:Individual|个人)(?:\s|$)/i.test(name));
      if (choice) return choice;
    }
    const field = fill(root, billingFields, data, ['name', 'zip'], 'billing', selectors);
    return field || click(create, 'submit_billing', 'billing.profile');
  }
  const submit = namedButton(root, SUBMIT, selectors, 'billing.submit');
  if (!submit && all(root, 'iframe').some(frame => /payments\.google|pay\.google|payments\.googleusercontent/.test(frame.src))) {
    return blocked('payment-frame');
  }
  for (const [pattern, answer] of [
    [/Want personalized guidance|个性化指导/i, typeof data.advisor_contact === 'boolean' ? data.advisor_contact : false],
    [/Get tips, promo offers|new feature invitations by email|通过电子邮件.*优惠/i, data.email_promotions],
  ]) {
    const groups = matches(root, '[role="radiogroup"],fieldset', pattern);
    if (!groups.length && !pattern.test(title(root))) continue;
    if (groups.length !== 1) return blocked('choice-ambiguous');
    const selection = booleanChoice(groups[0], answer);
    if (selection) return selection;
  }
  const plan = click(submit, 'submit_billing', 'billing.submit');
  return { ...plan, acceptsTerms: matches(root, CHECKBOX, TERMS).length > 0 };
}

function payment(root, params, selectors) {
  if (!params.billing) return missing('billing');
  const field = fill(root, paymentFields, params.billing, ['card_number', 'expiry', 'cvv'], 'payment', selectors);
  return field || click(namedButton(root, /^(?:Save(?: card)?|保存(?:卡|卡片)?)$/i, selectors, 'payment.save'), 'save_payment', 'payment.card');
}

function paymentFrame(root) {
  const frames = all(root, 'iframe[src]').filter(el => {
    const url = new URL(el.src);
    return ['https://pay.google.com', 'https://payments.google.com'].includes(url.origin)
      && !url.username && !url.password;
  });
  const modal = frames.filter(el => {
    const rect = el.getBoundingClientRect();
    const path = new URL(el.src).pathname;
    return rect.width > 0 && rect.height > 0
      && (/\/modaliframe\/?$/.test(path) || el.id === 'paymentsModalIframe');
  });
  return (modal.length ? one(modal) : one(frames))?.src;
}

// A framed payment form has no authority to select a customer. The bridge
// binds it to the visible frame of a separately verified Ads signup document.
function observePaymentFrame(request) {
  if (window === window.top || location.ancestorOrigins?.length !== 1
      || location.ancestorOrigins[0] !== 'https://ads.google.com'
      || !['https://pay.google.com', 'https://payments.google.com'].includes(location.origin)
      || request.mode === 'check') return blocked('unsupported-frame');
  const root = activeRoot();
  if (!root) return blocked('ambiguous-dialog');
  if (/verify your payment|verification code|one.time (?:code|password)|3d secure|验证码/i.test(title(root))) {
    return {stage: 'manual', error: 'manual'};
  }
  if (matches(root, 'input', paymentFields[0][1]).length === 1) {
    if (request.probeOnly) return { stage: 'payment' };
    if (request.operation) return { stage: 'payment', error: 'operation-wrong-stage' };
    return {stage: 'payment', ...payment(root, request.params, request.selectors)};
  }
  if (/Create a payments profile|创建付款资料/i.test(title(root))
      && button(root, /^(?:Create|创建)$/i) && matches(root, FIELD, billingFields[0][1]).length === 1) {
    if (request.probeOnly) return { stage: 'billing' };
    if (request.operation) return { stage: 'billing', error: 'operation-wrong-stage' };
    return {stage: 'billing', ...billing(root, request.params, request.selectors)};
  }
  // The newer payments buyflow uses modaliframe for the profile/method
  // dialogs and keeps the final terms + Submit controls on the outer Ads page.
  if (/Create (?:a |new )?payments profile|Add payment method|Add credit or debit card|By continuing, you agree to the Google Ads Terms|Confirm your account and payment settings|Want personalized guidance|创建付款资料|添加付款方式/i.test(title(root))) {
    if (request.operation) return { stage: 'billing', error: 'operation-wrong-stage' };
    return { stage: 'billing', ...billing(root, request.params, request.selectors) };
  }
  return blocked('unsupported-frame');
}

function verification(root) {
  const start = matches(root, BUTTON,
    /^Start task(?:\s*[:：]|\s+for\s+).*(?:EU political|organization|pays for|SSN|Social Security|identity|payment method)/i);
  const available = start.find(enabled);
  if (!available) return blocked('verification-manual');
  return click(available);
}

function upload(input, file, side) {
  if (!file || !['image/jpeg', 'image/png'].includes(file.mimeType) || typeof file.data !== 'string'
      || !file.data.length || file.data.length > 16 * 1024 * 1024) return blocked('document-invalid');
  if (!input.isConnected || input.matches(':disabled') || input.multiple) return blocked('document-control');
  const bytes = Uint8Array.from(atob(file.data), char => char.charCodeAt(0));
  const ext = file.mimeType === 'image/png' ? '.png' : '.jpg';
  const filename = 'document-' + side + ext;
  if (input.files.length) {
    const existing = input.files[0];
    if (existing.name !== filename || existing.type !== file.mimeType || existing.size !== bytes.length) {
      return blocked('document-unconfirmed');
    }
    return null;
  }
  return advance(() => {
    const transfer = new DataTransfer();
    transfer.items.add(new File([bytes], filename, { type: file.mimeType }));
    input.files = transfer.files;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }, 'submit_identity', 'identity.' + side);
}

function documentForm(root, data) {
  const type = find(root, SELECT, /^(?:ID type|Document type|证件类型)$/i);
  if (!['passport', 'drivers_license'].includes(data.document_type)) return blocked('document-type');
  const passport = data.document_type === 'passport';
  if (type) {
    const pattern = passport ? /^(?:Passport|护照)$/i : /^(?:Driver['’]s license|驾照)$/i;
    const choice = selectOption(type, name => pattern.test(name));
    if (choice) return choice;
  }
  const inputs = all(root, 'input[type="file"]');
  for (const side of passport ? ['front'] : ['front', 'back']) {
    const pattern = side === 'front' ? /^(?:Front of ID|Passport|证件正面|护照)$/i : /^(?:Back of ID|证件背面)$/i;
    const input = one(inputs.filter(el => pattern.test(controlName(el))));
    if (!input) return blocked('document-control');
    const action = upload(input, data[side], side);
    if (action) return action;
  }
  return click(button(root, /^(?:Next|Submit|下一步|提交)$/i), 'submit_identity', 'identity.document');
}

function identityForm(root, params, selectors) {
  const data = params.identity;
  if (!data) return missing('identity');
  const text = title(root);
  const submit = id => click(button(root, SUBMIT), 'submit_identity', 'identity.' + id);
  if (/Do you plan to.*(?:EU|European Union) political ads|是否.*欧盟政治广告/i.test(text)) {
    return booleanChoice(root, data.eu_political) || submit('eu');
  }
  if (/manage.*Google Ads accounts.*other|是否为其他组织管理|What legal name should appear in the ad disclosure/i.test(text)) {
    const nameOption = data.full_name && find(root, RADIO, data.full_name);
    if (nameOption && !chosen(nameOption)) return click(nameOption);
    if (!nameOption && /What legal name should appear/i.test(text)) return blocked('identity-name');
    return booleanChoice(root, data.manages_others) || submit('organization');
  }
  if (/Who pays for|谁负责.*支付广告费用/i.test(text)) {
    if (data.payer_self !== true || !data.full_name) return blocked('payer-manual');
    const own = one(all(root, RADIO).filter(el =>
      controlName(el).toLowerCase().startsWith(data.full_name.toLowerCase() + ' pays for ')));
    return own && chosen(own) ? submit('payer') : click(own);
  }
  const start = button(root, /^(?:Start verification|开始验证)$/i);
  if (start) return click(start);
  const hasDocuments = all(root, 'input[type="file"]').length > 0;
  const hasSsn = matches(root, FIELD, personalFields[6][1]).length > 0;
  const required = hasDocuments ? [] : hasSsn ? ['ssn'] : ['street', 'city', 'zip'];
  const field = fill(root, personalFields, data, required, 'identity', selectors);
  if (field) return field;
  if (hasDocuments) return documentForm(root, data);
  return submit(hasSsn ? 'ssn' : 'address');
}

const TERMS = /^(?:I agree to the Google Ads Terms|I accept the Google Ads Terms|我同意.*Google Ads.*条款)/i;
const ACCOUNT_ONLY = /^(?:Set up an account only|Create an account without a campaign|创建不包含广告系列的账号)$/i;
const TAG_LATER = /^(?:I'll do this later|Set up later|Do this later|稍后再做|以后再做)$/i;

function introButton(root, selectors) {
  const label = controlLabel(selectors, 'intro.start');
  return one(matches(root, BUTTON, /^Create your first campaign$/i).filter(element =>
    (!label || controlName(element) === label || title(element) === label)
    && element.closest('dialog[open],[aria-modal="true"],[role="dialog"],[role="alertdialog"]')
    && !element.closest('awsm-breadcrumbs,nav,[role="navigation"],header,[role="banner"]')));
}

function classify(root, signup, policy) {
  const text = title(root);
  if (!text || /Analyzing your business website/i.test(text)) return 'loading';
  if (/Enter the verification code|Verify you are human|2-Step Verification|Verify your payment information|We couldn.t complete this action|OR_CCREU_|输入验证码/i.test(text)) {
    return 'manual';
  }
  if (signup) {
    if (button(root, /^Leave campaign creation$/i) && button(root, /^Cancel$/i)) return 'leave';
    if (introButton(root)) return 'intro';
    if (text.includes(BUSINESS_FIELDS.description) || text.includes(BUSINESS_FIELDS.products)
        || text.includes(BUSINESS_FIELDS.pages) || /What products or services is your business advertising/i.test(text)) {
      return 'review';
    }
    if (/Confirm your account settings/i.test(text)) return 'settings';
    if (/Link more accounts|Connect other Google products|Connected Google products/i.test(text)) return 'link';
    if (button(root, ACCOUNT_ONLY)) return 'goal';
    if (/Choose an advertising goal|Choose a campaign type|Choose a goal/i.test(text)
        && button(root, /^(?:Skip|跳过)$/i)) return 'goal';
    if (/Tell us about your business/i.test(text) || find(root, 'input', WEBSITE_FIELD)) return 'business';
    if (/Your account was created|Your Google Ads account has been created|您的账号已创建/i.test(text)) return 'created';
    if (/Google Tag|conversion measurement|conversion tracking|增强型转化/i.test(text)
        && button(root, TAG_LATER)) return 'tag';
    if (matches(root, 'input', paymentFields[0][1]).length) return 'payment';
    const terms = matches(root, CHECKBOX, TERMS);
    if (terms.some(el => !chosen(el))) return 'terms';
    if (terms.length || /Create (?:new |a )?payments profile|Add payment method|Add credit or debit card|Want personalized guidance|创建付款资料|添加付款方式/i.test(text)) {
      return 'billing';
    }
  }
  if (policy || signup) {
    if (/one-off payment|一次性付款/i.test(text) && button(root, /^(?:Pay now|立即付款)$/i)) return 'pay';
    if (/Payment successful/i.test(text) && /Amount paid/i.test(text)) return 'receipt';
    const status = verificationStatus(root);
    if (status && status !== 'required') return status;
    if (policy && (/Who pays for|What legal name should appear|Do you plan to.*political ads|manage.*Google Ads accounts.*other|谁负责.*支付广告费用|是否为其他组织管理|是否.*欧盟政治广告/i.test(text)
        || all(root, 'input[type="file"]').length
        || personalFields.some(([, name]) => matches(root, FIELD, name).length)
        || button(root, /^(?:Start verification|开始验证)$/i))) return 'identity';
    if (policy && /Advertiser verification|广告客户验证/i.test(text)) return 'verification';
  }
  return 'unknown';
}

function startSignup(root) {
  const links = matches(root, 'a[href]', /^(?:Start now|立即开始|Empezar ahora)$/i);
  const destinations = links.map(el => new URL(el.href, location.href));
  if (!links.length || destinations.some(url => url.origin !== 'https://ads.google.com'
      || url.pathname !== '/signup' || url.username || url.password)
      || new Set(destinations.map(url => url.href)).size !== 1) return blocked('signup-link');
  const target = destinations[0].href;
  return advance(() => location.assign(target));
}

// The chooser can list several unrelated customers. Only follow an exact
// customer navigation link. Recheck the active account after navigation.
function accountDestination(params) {
  const cid = clean(params?.cid).replaceAll('-', '');
  if (!/^\d{10}$/.test(cid)) return null;
  const links = all(document, 'a[href]').filter(link => {
    const ids = clean(title(link) + ' ' + link.getAttribute('aria-label')).match(/\b\d{3}-\d{3}-\d{4}\b/g);
    if (!ids?.length || !ids.every(value => value.replaceAll('-', '') === cid)) return false;
    const url = new URL(link.href);
    return url.origin === 'https://ads.google.com' && WORKSPACE_PATH.test(url.pathname)
      && !url.username && !url.password && !url.hash
      && [...url.searchParams.keys()].every(key => ['ocid', 'euid', 'authuser', 'uscid', '__u', 'hl'].includes(key));
  });
  return one(links)?.href;
}

const BUTTON_TARGETS = {
  'review.next': /^(?:Next|下一步)$/i,
  'link.skip': /^(?:Skip|跳过)$/i,
  'leave.confirm': /^Leave campaign creation$/i,
  'tag.later': TAG_LATER,
  'receipt.dismiss': /^(?:OK|Done|确定)$/i,
};

function managedClick(root, control, selectors) {
  if (control === 'intro.start') return click(introButton(root, selectors));
  if (control === 'goal.account') {
    const account = namedButton(root, ACCOUNT_ONLY, selectors, control);
    return click(account || namedButton(root, /^(?:Skip|跳过)$/i, selectors, control));
  }
  const pattern = BUTTON_TARGETS[control];
  return pattern ? click(namedButton(root, pattern, selectors, control)) : blocked('unknown-operation');
}

function standaloneAction(stage, root, params, operation, relatedSelectors) {
  const { control, label } = operation;
  const spec = Object.hasOwn(controls, control) && controls[control];
  if (!spec?.standalone || spec.stage !== stage) return blocked('operation-wrong-stage');
  const selectors = { [control]: label };
  if (control === 'business.next') {
    selectors['business.website'] = controlLabel(relatedSelectors, 'business.website');
  }
  if (control === 'business.website' || control === 'business.next') {
    return website(root, params, selectors, control);
  }
  if (control === 'review.description' || control === 'review.product') {
    const { textarea, product } = reviewFields(root, selectors);
    const input = control === 'review.description' ? textarea : product;
    if (!input) return blocked('field-missing');
    return input.value ? setValue(input, '') : { operationDone: true };
  }
  return managedClick(root, control, selectors);
}

function nextAction(stage, root, params, selectors) {
  switch (stage) {
    case 'landing': return startSignup(root);
    case 'intro': return managedClick(root, 'intro.start', selectors);
    case 'business': return website(root, params, selectors);
    case 'review': return review(root, selectors);
    case 'link': return managedClick(root, 'link.skip', selectors);
    case 'goal': return managedClick(root, 'goal.account', selectors);
    case 'leave': return managedClick(root, 'leave.confirm', selectors);
    case 'settings': return settings(root, params, selectors);
    case 'billing': return billing(root, params, selectors);
    case 'payment': return payment(root, params, selectors);
    case 'terms': return click(find(root, CHECKBOX, TERMS), 'terms', 'terms');
    case 'pay': {
      const money = paymentAmount(root);
      if (!money) return blocked('amount-unconfirmed');
      return { ...click(button(root, /^(?:Pay now|立即付款)$/i), 'pay', 'pay'), ...money };
    }
    case 'receipt': return managedClick(root, 'receipt.dismiss', selectors);
    case 'created': return click(button(root, /^(?:Continue|Continue to your account|继续)$/i));
    case 'tag': return managedClick(root, 'tag.later', selectors);
    case 'verification': return verification(root);
    case 'identity': return identityForm(root, params, selectors);
    default: return {};
  }
}

function observedPage(request) {
  const url = new URL(location.href);
  const landing = (url.origin === 'https://business.google.com' && /^\/[a-z]{2}(?:-[a-z]{2})?\/google-ads\/?$/i.test(url.pathname))
    || (url.origin === 'https://ads.google.com' && url.pathname === '/');
  if (window !== window.top || (!landing && (url.origin !== 'https://ads.google.com' || !TARGETS.test(url.pathname)))) {
    return { stage: 'unknown', error: 'unsupported-page', identity: {} };
  }
  const root = activeRoot();
  if (!root) return { stage: 'manual', error: 'ambiguous-dialog', identity: {} };
  const signup = SIGNUP_PATH.test(url.pathname);
  const policy = POLICY_PATH.test(url.pathname);
  const params = request.params ?? {};
  if (url.pathname === '/nav/selectaccount') {
    return accountDestination(params)
      ? { stage: 'accounts' }
      : { stage: 'accounts', error: 'identity-ambiguous' };
  }
  const account = currentAccount(params, signup);
  if (landing) {
    if (account.error && account.error !== 'identity-missing') return { stage: 'landing', ...account };
    const state = { stage: 'landing', identity: account.identity };
    if (request.mode !== 'create' || !params.email || request.probeOnly) return state;
    if (request.operation) return { ...state, error: 'operation-wrong-stage' };
    return { ...state, ...startSignup(root) };
  }
  const stage = WORKSPACE_PATH.test(url.pathname) ? 'workspace' : classify(root, signup, policy);
  const state = { stage, language: document.documentElement.lang, ...account };
  if (account.error) return state;
  if (signup && request.frameProbe) {
    state.frameUrl = paymentFrame(root);
    return state;
  }
  if (policy || stage === 'workspace') state.account = 'existing';
  else if (stage === 'created') state.account = 'created';
  else if (signup) state.account = 'signup';
  if (/ending in\s*\d{4}\s*Change|Payment method saved|(?:Visa|Mastercard|American Express|Discover)\s*[•*·]{2,}\d{4}\s*Change/i.test(title(root))) state.billing = 'saved';
  else if (['billing', 'payment', 'terms'].includes(stage)) state.billing = 'required';
  if (['reviewing', 'verified', 'rejected', 'supplement'].includes(stage)) state.verification = stage;
  else if (['verification', 'identity'].includes(stage)) state.verification = 'required';
  if (request.mode === 'check' || request.probeOnly) return state;
  if (request.mode === 'create' && !params.email) return { ...state, error: 'identity-missing' };
  const plan = request.operation ? standaloneAction(stage, root, params, request.operation, request.selectors)
    : nextAction(stage, root, params, request.selectors);
  return { ...state, ...plan };
}

function blockedAction(request, plan) {
  if (request.mode === 'check') return 'read-only';
  if (request.expectedStage !== plan.stage) return 'stage-changed';
  if (plan.error) return plan.error;
  if (!plan.run) return 'step-unavailable';
  if (plan.required !== (request.permit || undefined)) return 'authorization-required';
  if (plan.required && plan.actionId !== request.actionId) return 'action-changed';
  if (plan.required === 'pay' && (plan.amount !== request.amount || plan.currency !== request.currency)) {
    return 'amount-changed';
  }
  if (plan.required && actionsUsed.has(plan.actionId)) return 'already-submitted';
  return null;
}

export async function handleSignup(request) {
  if (request?.action === 'select-account' && window.top === window
      && location.origin === 'https://ads.google.com' && location.pathname === '/nav/selectaccount') {
    const destination = accountDestination(request.params);
    if (!destination) return { error: 'identity-ambiguous' };
    location.assign(destination);
    return { changed: true };
  }
  if (!['create', 'resume', 'check'].includes(request?.mode) || !['read', 'advance'].includes(request.action)) {
    return { stage: 'unknown', identity: {}, error: 'invalid-request' };
  }
  let plan = request.type === TYPE + '-frame' ? observePaymentFrame(request) : observedPage(request);
  if (request.action === 'read') {
    const { run, ...publicState } = plan;
    return publicState;
  }
  const error = blockedAction(request, plan);
  if (error) return { stage: plan.stage, error };
  if (plan.required === 'settings') {
    // Selecting a country may reset both dependent selectors after an async render.
    for (let pass = 0; pass < 3; pass += 1) {
      await new Promise(resolve => setTimeout(resolve, 350));
      plan = observedPage(request);
      const guard = blockedAction(request, plan);
      if (guard) return { stage: plan.stage, error: guard };
    }
  }
  if (plan.acceptsTerms && request.termsAllowed !== true) return {stage:plan.stage, error:'authorization-required'};
  if (plan.required) actionsUsed.add(plan.actionId);
  plan.run();
  return { stage: plan.stage, changed: true };
}

chrome.runtime.onMessage.addListener((request, sender, respond) => {
  if (![TYPE, TYPE + '-frame'].includes(request?.type) || sender.id !== chrome.runtime.id
      || sender.url !== chrome.runtime.getURL('auto-magic.html')) return;
  handleSignup(request).then(respond, () => respond({ stage: 'unknown', error: 'page-unavailable', identity: {} }));
  return true;
});
