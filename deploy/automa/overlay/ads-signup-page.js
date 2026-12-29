import {
  BUSINESS_FIELDS, normalizeWebsiteUrl,
} from '@/workflowEngine/ads-onboarding';
import {
  BUTTON, CHECKBOX, FIELD, LABEL, RADIO, activeRoot, all, button, chosen, clean, controlName,
  currentAccount, enabled, find, matches, one, paymentAmount, title, verificationStatus,
  signupInterruption, verificationTask, verificationVisible,
} from './ads-signup.js';

const TYPE = 'auto-magic:ads-signup';
const SELECT = 'select,[role="combobox"],[role="button"][aria-haspopup="listbox"]';
const CHIP = 'material-chip,mat-chip,material-chip-item,chip-item,[role="listitem"]';
const SIGNUP_PATH = /^\/(?:aw\/)?signup(?:\/|$)/;
const WORKSPACE_PATH = /^\/aw\/(?:campaigns|overview|accountoverview)\/?$/;
const POLICY_PATH = /^\/aw\/policy\/account\/?$/;
const IDENTITY_FRAME_PATH = /^\/gp\/w\/(?:u\/\d+\/)?identityverification\/?$/i;
const TARGETS = /^\/(?:aw\/(?:signup(?:\/.*)?|policy\/account|campaigns|overview|accountoverview)|signup|nav\/selectaccount)?\/?$/;
const SUBMIT = /^(?:Submit|Submit answer|提交|提交回答)$/i;
const actionsUsed = new Set();

// Compact non-reversible fingerprint of the visible business state. It lets the
// executor distinguish real field/step progress from a widget that replies
// "changed" while the page and its values remain identical. Raw field values
// are only hashed here and never returned.
function progressDigest(value) {
  let hash = 2166136261;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(16).padStart(8, '0');
}

function pageProgressKey(stage) {
  try {
    const root = activeRoot() || document.body;
    if (!root) return '';
    const parts = [String(stage || '')];
    for (const el of Array.from(root.querySelectorAll('input,textarea,select,[role="combobox"],[role="checkbox"],[role="radio"]'))) {
      if (!verificationVisible(el)) continue;
      parts.push([
        el.tagName, el.type || '', clean(controlName(el)), clean(el.getAttribute('aria-label')),
        el.checked === true ? '1' : '0', clean(el.value ?? ''), el.getAttribute('aria-expanded') || '',
        el.getAttribute('aria-invalid') || '', el.disabled ? '1' : '0', el.files ? String(el.files.length) : '',
      ].join('~'));
    }
    for (const el of Array.from(root.querySelectorAll('button,a[href],[role="button"]'))) {
      if (!verificationVisible(el)) continue;
      parts.push('B~' + clean(title(el)) + '~' + (el.disabled ? '1' : '0') + '~' + (el.getAttribute('aria-disabled') || ''));
    }
    // Deliberately exclude free-form page text/notification counters from the
    // progress fingerprint; only fields, controls and stage changes count.
    return progressDigest(parts.join('\u0001'));
  } catch {
    return '';
  }
}

// Keep ordinary navigation translations scoped to the account-only wizard.
// Never interpret "accept", "agree", "confirm" or "submit" as a localized Next.
const NEXT = /^(?:Next|下一步|다음|次へ|Siguiente|Suivant|Weiter|Avanti|Próximo|Volgende|Dalej|İleri|Berikutnya|Tiếp theo|ถัดไป|Далее|التالي|आगे)$/i;
const SKIP = /^(?:Skip|跳过|略過|건너\s?뛰기|スキップ|Omitir|Saltar|Überspringen|Passer|Pular|Salta|Overslaan|تخطي)$/i;
const SITE_RADIO = /^(?:A website|Your website|我的网站|我的網站|내 웹사이트|Mi sitio web|Sitio web|ウェブサイト|Mon site Web)(?:$|\s)/i;
const SITE_URL = /^(?:Website URL|Enter (?:a )?(?:web ?page |website )?URL|网站网址|网站 URL|웹페이지 URL 입력|URL del sitio web|Introduce la URL de (?:tu|su) sitio web|URL du site Web|ウェブサイトの URL)(?:\s*\((?:required|必填|필수|obligatorio|obligatoire|必須)\))?$/i;
const SITE_PATH = /^\/aw\/signup\/(?:aboutyourbusiness|business)\/?$/;
const LINK_SCREENS = [
  ['products', /^(?:Connect other Google products|Connected Google products|다른 Google 제품 연결|연결된 Google 제품|连接其他 Google 产品|关联其他 Google 产品|Conectar otros productos de Google|Productos de Google conectados|他の Google サービスをリンク|Associer d['’]autres produits Google|Weitere Google-Produkte verknüpfen|Conectar outros produtos do Google)$/i],
  ['linked', /^(?:Linked accounts|연결된 계정|关联账号|关联的账号|已連結的帳戶|Cuentas vinculadas|リンク アカウント|Comptes associés|Verknüpfte Konten|Contas vinculadas|Account collegati)$/i],
  ['more', /^Link more accounts$/i],
];
const REVIEW_DESCRIPTION = /^(?:Describe what makes your business unique|Business description)$/i;
const REVIEW_PRODUCTS = /^(?:What specific products or services are you advertising in this campaign|What products or services is your business advertising)\??$|^Enter product or service$/i;
const REVIEW_PAGES = /^Select web pages to get relevant image suggestions for your ads$/i;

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
  const selected = clean(element.getAttribute('aria-valuetext') || element.value || element.innerText)
    .replace(/ arrow_drop_down$/, '');
  if (match(selected, element.getAttribute('data-value'))) return null;
  if (element.getAttribute('aria-expanded') !== 'true') return click(element);
  const list = document.getElementById(element.getAttribute('aria-controls')) || one(all(document, '[role="listbox"]'));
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

function website(root, params) {
  const desired = normalizeWebsiteUrl(params.website_url);
  if (!desired) return missing('website_url');
  const radios = matches(root, RADIO, SITE_RADIO);
  if (radios.length > 1) return blocked('signup-choice-ambiguous');
  const radio = one(radios);
  if (radio && !chosen(radio)) return click(radio);
  const candidates = matches(root, 'input', SITE_URL);
  if (candidates.length > 1) return blocked('signup-choice-ambiguous');
  const input = one(candidates) || one(all(radio?.parentElement || root, 'input[type=url]'));
  if (!input || !['url','text'].includes(input.type)) return blocked('website-missing');
  if (normalizeWebsiteUrl(input.value) !== desired) return setValue(input, desired);
  if (input.getAttribute('aria-invalid') === 'true' || !input.validity.valid) return blocked('website-invalid');
  const next = matches(root, BUTTON, NEXT);
  return { ...click(next.length ? one(next) : button(root, /^(?:Continue|继续|繼續|계속|Continuar)$/i)), navigation: true };
}

function review(root) {
  const fields = [REVIEW_DESCRIPTION, REVIEW_PRODUCTS, REVIEW_PAGES];
  const area = (index, selector) => section(root, fields[index], selector, fields.filter((_, i) => i !== index));
  const description = area(0, 'textarea');
  const labelled = matches(root, 'input', REVIEW_PRODUCTS);
  const products = area(1, 'input,' + CHIP) || one(labelled)?.closest('section,fieldset,[role="group"]');
  const pages = area(2, CHECKBOX + ',[aria-pressed]');
  const textarea = description ? one(all(description, 'textarea')) : find(root, 'textarea', REVIEW_DESCRIPTION);
  const product = products && one(all(products, 'input[type=text],input:not([type]),input[type=search]'));
  const choices = pages ? all(pages, CHECKBOX + ',[aria-pressed]')
    : matches(root, CHECKBOX + ',[aria-pressed]', REVIEW_PAGES);
  if (!textarea || !product || !choices.length || labelled.length > 1
      || (labelled.length && product !== labelled[0])) return blocked('signup-review-incomplete');
  if (textarea.value) return setValue(textarea, '');
  if (product.value) return setValue(product, '');
  const chips = all(products, CHIP);
  if (chips.length) {
    return click(find(chips[0], BUTTON + ',material-icon,[title]', /^(?:Remove|Delete|移除|删除)(?:\s.*)?$|^(?:close|×|✕)$/i));
  }
  const remove = matches(products, BUTTON, /^(?:Remove|Delete)\s+.+$/i);
  if (remove.length) return click(remove[0]);
  const checked = choices.find(chosen);
  if (checked) return click(checked);
  return { ...click(button(root, NEXT)), navigation: true };
}

// The signup flow currently authorizes only this region. Old Google views
// sometimes use the selected value, not the field label, as the button name.
const SETTING_FIELDS = [
  {
    name: /^(?:Billing country(?: or territory)?|Country(?:\/Region)?|Select a country(?: or territory)?|国家\/地区|选择国家(?:\/地区)?|账单国家(?:\/地区)?|帐单邮寄地址所在国家\/地区)$/i,
    selected: /^(?:United States(?: of America)?|US|USA|美国|美國)$/i,
  },
  {
    name: /^(?:Time\s?zone|Select a time\s?zone|时区|选择时区)$/i,
    selected: /^(?:\((?:GMT|UTC)[−-]0?[78]:00\)\s*)?(?:America\/Los_Angeles|Los Angeles(?: Time)?|Pacific(?: (?:Standard|Daylight))?(?: Time)?|洛杉矶(?:时间)?|太平洋时间)$/i,
  },
  {
    name: /^(?:Currency|Select a currency|货币|币种|选择货币)$/i,
    selected: /^(?:USD|(?:US Dollar|美元)(?:\s*\(USD(?: (?:US)?\$)?\))?)$/i,
  },
];

function settings(root, params) {
  if ((params.country && params.country !== 'US') || (params.currency && params.currency !== 'USD')
      || (params.timezone && params.timezone !== 'America/Los_Angeles')) return blocked('region-mismatch');
  const controls = new Set();
  const selector = SELECT + ',button,material-button,[role="button"]';
  for (const field of SETTING_FIELDS) {
    const labelled = matches(root, selector, field.name);
    const group = section(root, field.name, SELECT, SETTING_FIELDS.filter(f => f !== field).map(f => f.name));
    const candidates = labelled.length ? labelled
      : group ? all(group, SELECT) : matches(root, selector, field.selected);
    const control = one(candidates);
    if (candidates.length > 1 || controls.has(control)) return blocked('signup-choice-ambiguous');
    controls.add(control);
    const change = selectOption(control, (text, value) => field.selected.test(text || clean(value)));
    if (change) return change;
  }
  return click(button(root, /^(?:Continue|继续)$/i), 'settings', 'settings');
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

function fill(root, fields, data, required) {
  const found = new Set();
  for (const [key, label] of fields) {
    const candidates = matches(root, FIELD, label);
    if (candidates.length > 1) return blocked('field-ambiguous');
    const input = one(candidates);
    if (!input) continue;
    found.add(key);
    if (!data[key]) return blocked('field-required');
    const value = data[key];
    if (input.matches(SELECT)) {
      const option = selectOption(input, (name, id) => name === value || id === value);
      if (option) return option;
      continue;
    }
    if (!input.matches('input,textarea') || input.matches('[type=radio],[type=checkbox],[type=submit]')) {
      return blocked('field-type');
    }
    const compare = ['card_number', 'expiry'].includes(key)
      ? text => clean(text).replace(/[\s-]/g, '') : clean;
    if (compare(input.value) !== compare(value)) return setValue(input, value);
    if (input.getAttribute('aria-invalid') === 'true' || !input.validity.valid) return blocked('field-invalid');
  }
  if (!required.every(key => found.has(key))) return blocked('field-missing');
  return null;
}

function billing(root, params) {
  const data = params.billing;
  if (!data) return missing('billing');
  const profile = button(root, /^(?:Create a payments profile|Create new payments profile|创建付款资料)$/i);
  const method = button(root, /^(?:Add payment method|Add credit or debit card|添加付款方式|添加信用卡)$/i);
  if (profile && !matches(root, FIELD, billingFields[0][1]).length) return click(profile);
  if (method && enabled(method)) return click(method);

  const create = button(root, /^(?:Create|创建)$/i);
  if (create && /payments profile|付款资料/i.test(title(root))) {
    const type = find(root, SELECT, /^(?:Profile type|Account type|资料类型|账号类型)$/i);
    if (type) {
      const choice = selectOption(type, name => /^(?:Individual|个人)$/i.test(name));
      if (choice) return choice;
    }
    const field = fill(root, billingFields, data, ['name', 'zip']);
    return field || click(create, 'submit_billing', 'billing.profile');
  }
  if (all(root, 'iframe').some(frame => /payments\.google|pay\.google|payments\.googleusercontent/.test(frame.src))) {
    return blocked('payment-frame');
  }
  for (const [pattern, answer] of [
    [/Want personalized guidance|个性化指导/i, data.advisor_contact],
    [/Get tips, promo offers|new feature invitations by email|通过电子邮件.*优惠/i, data.email_promotions],
  ]) {
    const groups = matches(root, '[role="radiogroup"],fieldset', pattern);
    if (!groups.length && !pattern.test(title(root))) continue;
    if (groups.length !== 1) return blocked('choice-ambiguous');
    const selection = booleanChoice(groups[0], answer);
    if (selection) return selection;
  }
  const terms = matches(root, CHECKBOX, TERMS);
  const plan = click(button(root, SUBMIT), 'submit_billing', 'billing.submit');
  // Only an unchecked terms box would mean this action accepts terms on the
  // user's behalf. If the account owner has already ticked every terms box,
  // submitting the remaining billing form does not consent for them.
  return { ...plan, acceptsTerms: terms.some(el => !chosen(el)) };
}

function payment(root, params) {
  if (!params.billing) return missing('billing');
  const field = fill(root, paymentFields, params.billing, ['card_number', 'expiry', 'cvv']);
  return field || click(button(root, /^(?:Save|保存)$/i), 'save_payment', 'payment.card');
}

function paymentFrame(root) {
  const frames = all(root, 'iframe[src]').filter(el => {
    const url = new URL(el.src);
    return ['https://pay.google.com', 'https://payments.google.com'].includes(url.origin)
      && !url.username && !url.password && !IDENTITY_FRAME_PATH.test(url.pathname);
  });
  return one(frames)?.src;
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
  const interruption = signupInterruption(root);
  if (interruption) return { stage: 'manual', error: interruption };
  if (/verify your payment|verification code|one.time (?:code|password)|3d secure|验证码/i.test(title(root))) {
    return {stage: 'manual', error: 'manual'};
  }
  if (matches(root, 'input', paymentFields[0][1]).length === 1) {
    return {stage: 'payment', ...payment(root, request.params)};
  }
  if (/Create a payments profile|创建付款资料/i.test(title(root))
      && button(root, /^(?:Create|创建)$/i) && matches(root, FIELD, billingFields[0][1]).length === 1) {
    return {stage: 'billing', ...billing(root, request.params)};
  }
  return blocked('unsupported-frame');
}

// Personal verification happens only in the browser, with no task payload.
function personalVerification(root, policy) {
  if (all(root, 'input[type="file"]').length) return true;
  if (personalFields.some(([key, label]) =>
    (policy || key === 'ssn' || key === 'dob') && matches(root, FIELD, label).length)) return true;
  return /\b(?:(?:verify|prove) (?:your )?identity|identity documents?|(?:enter|provide|confirm) (?:your )?(?:SSN|social security number)|upload (?:an? |your )?(?:ID|passport))\b|验证您的身份|请验证身份|上传证件|输入社会保障号/i.test(title(root));
}

function identityForm(root, params) {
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
  return blocked('verification-unknown');
}

const TERMS = /^(?:I agree to the Google Ads Terms|I accept the Google Ads Terms|我同意.*Google Ads.*条款)/i;
const ACCOUNT_ONLY = /^(?:Set up an account only|Create an account without a campaign|创建不包含广告系列的账号)$/i;
const TAG_LATER = /^(?:I['’]?ll do this later|Set ?up later|Do this later|Set up (?:your )?Google Tag later|Skip for now|稍后再做|稍后再设置|稍后设置|以后再做|以后再说|暂不设置|稍後設定|나중에 설정|나중에 하기|後で設定|Configurar más tarde|Más tarde|Später einrichten|Configurer plus tard|Configurar mais tarde|الإعداد لاحقًا)$/i;
const CREATE_FIRST = /^Create your first campaign$/i;
const CONTINUE_ACCOUNT = /^(?:Continue|Continue to your account|继续|继续前往您的账号|계정으로 계속|アカウントに進む|Continuar a tu cuenta)$/i;

function linkKey(root) {
  const lines = (root.innerText || '').split(/\r?\n/).map(clean);
  const candidates = LINK_SCREENS.filter(([, pattern]) => lines.some(text => pattern.test(text))
    || matches(root, 'h1,h2,h3,[role="heading"]', pattern).length);
  if (!candidates.length) return '';
  return one(candidates)?.[0] || 'ambiguous';
}

function linkAccounts(root) {
  const key = linkKey(root);
  if (!key || key === 'ambiguous') return blocked('signup-link-ambiguous');
  // Keep the existing explicit Skip route. A localized Next is only for the
  // separate, read-only list screens, never for an account permission prompt.
  const skip = matches(root, BUTTON, SKIP);
  if (skip.length) return { ...click(one(skip)), navigationKey: key };
  if (key === 'more' || root !== document.body || !SITE_PATH.test(location.pathname)
      || all(root, FIELD + ',' + CHECKBOX + ',' + RADIO + ',[role="switch"]').length
      || /grant access|allow access|share data|授权访问|同意并继续/i.test(title(root))) {
    return blocked('signup-link-ambiguous');
  }
  const next = matches(root, BUTTON, NEXT);
  if (next.length !== 1) return blocked('signup-link-ambiguous');
  return { ...click(next[0]), navigationKey: key };
}

function tagKey(text) {
  if (/Want to set up your Google Tag later|以后再设置.*Google.*代码/i.test(text)) return 'confirm';
  if (/To enable conversion measurement|要启用转化衡量/i.test(text)) return 'warning';
  return 'later';
}

function classify(root, signup, policy) {
  const text = title(root);
  if (!text || /Analyzing your business website/i.test(text)) return 'loading';
  if (/Enter the verification code|Verify you are human|2-Step Verification|Verify your payment information|We couldn.t complete this action|OR_CCREU_|输入验证码/i.test(text)) {
    return 'manual';
  }
  if (signup) {
    if (button(root, /^Leave campaign creation$/i) && button(root, /^Cancel$/i)) return 'leave';
    // The same first-campaign wording and even the account-only shortcut
    // may appear on the business review. Never skip over the review form.
    if (text.includes(BUSINESS_FIELDS.description) || text.includes(BUSINESS_FIELDS.products)
        || text.includes(BUSINESS_FIELDS.pages) || /What products or services is your business advertising/i.test(text)
        || matches(root, 'input', REVIEW_PRODUCTS).length || matches(root, 'textarea', REVIEW_DESCRIPTION).length) {
      return 'review';
    }
    if (/Confirm your account settings|确认您的账号设置|确认您的账户设置/i.test(text)) return 'settings';
    if (/Tell us about your business/i.test(text) || (SITE_PATH.test(location.pathname)
        && matches(root, 'input', SITE_URL).length)) return 'business';
    if (linkKey(root)) return 'link';
    if (matches(root, BUTTON, ACCOUNT_ONLY).length) return 'goal';
    if (/Choose an advertising goal|Choose a campaign type|Choose a goal|Create your first campaign|选择广告目标|选择广告系列类型/i.test(text)
        && matches(root, BUTTON, SKIP).length) return 'goal';
    if (root !== document.body && /Create your first campaign in a few simple steps/i.test(text)
        && button(root, CREATE_FIRST)) return 'intro';
    if (/Your account was created|Your Google Ads account has been created|您的账号已创建/i.test(text)) return 'created';
    if (/Google Tag|Google.*代码|conversion measurement|conversion tracking|增强型转化|要启用转化衡量/i.test(text)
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
    if (policy && /Who pays for|What legal name should appear|Do you plan to.*political ads|manage.*Google Ads accounts.*other|谁负责.*支付广告费用|是否为其他组织管理|是否.*欧盟政治广告/i.test(text)) return 'identity';
    if (policy && (status === 'required' || /Advertiser verification|广告客户验证/i.test(text))) return 'verification';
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

function nextAction(stage, root, params) {
  switch (stage) {
    case 'landing': return startSignup(root);
    case 'intro': return click(button(root, CREATE_FIRST));
    case 'business': return website(root, params);
    case 'review': return review(root);
    case 'link': return linkAccounts(root);
    case 'goal': {
      const items = matches(root, BUTTON, ACCOUNT_ONLY);
      if (items.length > 1) return blocked('signup-choice-ambiguous');
      return click(one(items) || button(root, SKIP));
    }
    case 'leave': return click(button(root, /^Leave campaign creation$/i));
    case 'settings': return settings(root, params);
    case 'billing': return billing(root, params);
    case 'payment': return payment(root, params);
    // Ads terms are an explicit human confirmation. Never tick the checkbox or
    // click the terms action on the user's behalf, even when an older task
    // still carries a historical `terms` grant. This is a read-state flag (not
    // an error) so Flow can first acknowledge the previous step's receipt.
    case 'terms': return { manualTerms: true };
    case 'pay': {
      const money = paymentAmount(root);
      if (!money) return blocked('amount-unconfirmed');
      // Payments are always owner-operated. Keep amount evidence for the
      // read-only UI, but never build a click plan for Pay now.
      return { ...money, manualPayment: true };
    }
    case 'receipt': return click(button(root, /^(?:OK|Done|确定)$/i));
    case 'created': return click(button(root, CONTINUE_ACCOUNT));
    case 'tag': return { ...click(button(root, TAG_LATER)), navigationKey: tagKey(title(root)) };
    case 'identity': return identityForm(root, params);
    default: return {};
  }
}

// Only examine the top document's iframe element. Never pass a URL, data or
// an action to the identity verification frame.
function verificationFrames() {
  return Array.from(document.querySelectorAll('iframe[src]')).filter(el => {
    try {
      const url = new URL(el.src);
      return ['https://pay.google.com', 'https://payments.google.com'].includes(url.origin)
        && !url.username && !url.password
        && IDENTITY_FRAME_PATH.test(url.pathname);
    } catch {
      return false;
    }
  });
}

function observedPage(request) {
  const url = new URL(location.href);
  const landing = (url.origin === 'https://business.google.com' && /^\/[a-z]{2}(?:-[a-z]{2})?\/google-ads\/?$/i.test(url.pathname))
    || (url.origin === 'https://ads.google.com' && url.pathname === '/');
  if (window !== window.top || (!landing && (url.origin !== 'https://ads.google.com' || !TARGETS.test(url.pathname)))) {
    return { stage: 'unknown', error: 'unsupported-page', identity: {} };
  }
  const signup = SIGNUP_PATH.test(url.pathname);
  const policy = POLICY_PATH.test(url.pathname);
  const frames = signup || policy ? verificationFrames() : [];
  const displayed = frames.filter(verificationVisible);
  if (displayed.length) {
    const account = currentAccount(request.params ?? {}, signup);
    if (displayed.length > 1) return { stage: 'verification', ...account, error: 'verification-ambiguous' };
    return { stage: 'verification', verification: 'required', manualVerification: true, manualFrame: true, ...account };
  }
  const state = observeDocument(request, url, landing, signup, policy);
  if (request.manualFrameProbe === true && frames.length) state.hiddenVerificationFrame = true;
  return state;
}

function observeDocument(request, url, landing, signup, policy) {
  const root = activeRoot();
  if (!root) return { stage: 'manual', error: 'ambiguous-dialog', identity: {} };
  const params = request.params ?? {};
  if (url.pathname === '/nav/selectaccount') {
    return accountDestination(params)
      ? { stage: 'accounts' }
      : { stage: 'accounts', error: 'identity-ambiguous' };
  }
  const account = currentAccount(params, signup);
  const interruption = signupInterruption(root);
  if (interruption) return { stage: 'manual', ...account, error: account.error || interruption };
  if (landing) {
    if (account.error && account.error !== 'identity-missing') return { stage: 'landing', ...account };
    const state = { stage: 'landing', identity: account.identity };
    if (request.mode !== 'create' || !params.email) return state;
    return { ...state, ...startSignup(root) };
  }
  const task = signup || policy ? verificationTask(root) : null;
  if (task?.manualVerification || ((signup || policy) && !task?.target && personalVerification(root, policy))) {
    return { stage: 'verification', verification: 'required', manualVerification: true, ...account };
  }
  if (task?.error) {
    return { stage: 'verification', verification: 'required', error: task.error, ...account };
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
  if (/ending in\s*\d{4}\s*Change|Payment method saved/i.test(title(root))) state.billing = 'saved';
  else if (['billing', 'payment', 'terms'].includes(stage)) state.billing = 'required';
  if (['reviewing', 'verified', 'rejected', 'supplement'].includes(stage)) state.verification = stage;
  else if (['verification', 'identity'].includes(stage)) state.verification = 'required';
  const consentBoxes = matches(root, CHECKBOX, TERMS);
  if (consentBoxes.length && consentBoxes.every(chosen)) state.termsAccepted = true;
  if (request.mode === 'check') return state;
  if (request.mode === 'create' && !params.email) return { ...state, error: 'identity-missing' };
  if (stage === 'verification') {
    return { ...state, ...(task ? click(task.target) : blocked('verification-unknown')) };
  }
  return { ...state, ...nextAction(stage, root, params) };
}

function blockedAction(request, plan) {
  if (request.mode === 'check') return 'read-only';
  if (plan.manualVerification) return plan.error || 'verification-manual';
  if (plan.manualTerms) return 'terms-manual';
  if (plan.manualPayment) return 'payment-manual';
  if (request.expectedStage !== plan.stage) return 'stage-changed';
  if ((request.expectedNavigationKey !== undefined && request.expectedNavigationKey !== plan.navigationKey)
      || (request.expectedNavigation !== undefined && request.expectedNavigation !== plan.navigation)) return 'stage-changed';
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
    if (plan.stage && !['unknown', 'loading'].includes(plan.stage)) {
      const progressKey = pageProgressKey(plan.stage);
      if (progressKey) publicState.progressKey = progressKey;
    }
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
