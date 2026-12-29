// Only the managed extension's private bridge can ask for these operations.
(() => {
  'use strict';
  if (window !== window.top) return;
  const shown = el => {
    if (!el.getClientRects().length || el.closest('[aria-hidden=true],[hidden],[inert]')
        || getComputedStyle(el).visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    for (let node = el; node; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (style.opacity === '0' || style.display === 'none') return false;
    }
    return true;
  };
  // New Cloud Console renders the account chooser inside an open shadow root;
  // walk open shadow roots as well so the signed-in account can be verified.
  const deepAll = (selector, root = document, out = []) => {
    out.push(...Array.from(root.querySelectorAll(selector)));
    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) deepAll(selector, el.shadowRoot, out);
    return out;
  };
  const visible = selector => deepAll(selector).filter(shown);
  const enabled = el => !el.matches(':disabled,[aria-disabled=true],[readonly]')
    && !el.closest('[aria-disabled=true],[disabled]') && getComputedStyle(el).pointerEvents !== 'none'
    && getComputedStyle(el).opacity !== '0';
  const clean = value => String(value || '').trim().toLowerCase();
  const canonical = value => clean(value).replace(/^([^@]+)@(?:gmail|googlemail)\.com$/, (_, name) =>
    name.replaceAll('.', '') + '@gmail.com');
  function admin({ email, cid }) {
    if (!/^\d{10}$/.test(cid) || !email) return 'mismatch';
    const ids = document.querySelectorAll('account-ids .account-info[title]');
    const logins = document.querySelectorAll('account-ids .email');
    if (ids.length !== 1 || logins.length !== 1) return 'unknown';
    const actual = ids[0].title.trim().match(/^(\d{3}-\d{3}-\d{4})(?:\s|$)/)?.[1]?.replaceAll('-', '');
    if (actual !== cid || canonical(logins[0].textContent) !== canonical(email)) return 'mismatch';
    const rows = visible('tr,[role=row]');
    const addresses = row => (row.innerText.match(/[\w.+-]+@[\w.-]+\.[a-z]{2,}/gi) || []).map(canonical);
    if (rows.some(row => addresses(row).some(address => address.endsWith('.iam.gserviceaccount.com')))) {
      return 'existing';
    }
    const account = rows.filter(row => addresses(row).includes(canonical(email)));
    if (!account.length) return 'loading';
    if (account.length !== 1 || addresses(account[0]).length !== 1) return 'unknown';
    const roles = account[0].innerText.split(/[\t\n]+/).map(clean);
    const add = visible('[aria-label]').filter(el => el.matches('button,[role=button],material-button') && enabled(el)
      && /^(添加用户|新增使用者|add user|사용자 추가|ユーザーを追加)$/.test(clean(el.getAttribute('aria-label'))));
    return add.length === 1 && roles.some(role => /^(管理员|管理員|admin|administrator|관리자|管理者)$/.test(role))
      ? 'admin' : 'permissions';
  }

  let submitted = false;
  function projectForm({ email, project, action }) {
    if (!/^gmc-ads-[0-9a-f]{12}$/.test(project) || !email || new URL(location.href).searchParams.has('project')) return 'mismatch';
    const accounts = new Set();
    for (const item of visible('[aria-label]')) {
      const match = item.getAttribute('aria-label').trim().match(/^(?:Google\s*)?(?:[账帐]号|account)\s*[:：][^@]*[（(]([^\s()（）@]+@[^\s()（）@]+)[）)]$/i);
      if (match) accounts.add(canonical(match[1]));
    }
    if (!accounts.size) return 'loading';
    if (accounts.size !== 1 || !accounts.has(canonical(email))) return 'mismatch';
    const names = visible('input[id$="name-input"]');
    const parents = visible('input[id$="locked-org-picker"]');
    const text = document.body.innerText;
    if (submitted || !/(?:新建项目|New Project)/i.test(text) || names.length !== 1 || parents.length !== 1
        || !/^(?:无组织|没有组织|No organization|无组织机构)$/i.test(parents[0].value.trim())
        || !enabled(names[0]) || visible('[aria-invalid=true],[role=alert]').length) return 'unknown';
    if (names[0].value !== project) {
      if (names[0].value && !/^(?:My Project|我的项目)\s*\d*$/i.test(names[0].value.trim())) return 'mismatch';
      if (action !== 'prepare') return 'blank';
      const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
      set.call(names[0], project);
      names[0].dispatchEvent(new Event('input', { bubbles: true }));
      names[0].dispatchEvent(new Event('change', { bubbles: true }));
      return 'prepared';
    }
    const ids = Array.from(text.matchAll(/(?:项目\s*ID|Project ID)\s*[:：]\s*([a-z0-9-]+)(?=[\s。.]|$)/gi));
    const buttons = visible('button').filter(el => /^(创建|Create)$/i.test(el.innerText.trim()));
    if (ids.length !== 1 || ids[0][1] !== project || buttons.length !== 1 || !enabled(buttons[0])) return 'unknown';
    if (action !== 'create') return 'ready';
    submitted = true;
    buttons[0].click();
    return 'clicked';
  }

  // First visit to Cloud project creation shows the Google Cloud Platform
  // Terms of Service welcome dialog (country + "I agree..." checkbox +
  // "Agree and continue"). The task carries the project-creation authorization;
  // tick the checkbox and continue once Angular enables the button.
  let termsUntil = 0;
  function acceptCloudTerms() {
    if (location.origin !== 'https://console.cloud.google.com' || location.pathname !== '/projectcreate') return false;
    const buttons = () => visible('button,[role=button]').filter(el => /^Agree and continue$/i.test(el.innerText.trim()));
    if (!buttons().length) return false;
    if (!/Google Cloud Platform Terms of Service|Google Cloud 平台服务条款/i.test(document.body.innerText)) return false;
    const unchecked = visible('input[type=checkbox],[role=checkbox]')
      .filter(el => el.checked !== true && el.getAttribute('aria-checked') !== 'true');
    if (!unchecked.length) {
      const ready = buttons().find(el => enabled(el));
      if (ready) ready.click();
      return true;
    }
    if (Date.now() < termsUntil) return true;
    termsUntil = Date.now() + 5000;
    unchecked[0].click();
    for (const delay of [150, 350, 700, 1200]) setTimeout(() => {
      const ready = buttons().find(el => enabled(el));
      if (ready) { ready.click(); termsUntil = 0; }
    }, delay);
    return true;
  }

  chrome.runtime.onMessage.addListener((cmd, sender, reply) => {
    if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('auto-magic.html')
        || cmd?.type !== 'auto-magic:api-setup') return false;
    let state = 'unknown';
    if (document.readyState !== 'complete') state = 'loading';
    else if (location.origin === 'https://console.cloud.google.com' && location.pathname === '/projectcreate'
        && ['read', 'prepare', 'create'].includes(cmd.action) && acceptCloudTerms()) state = 'loading';
    else if (visible('mat-dialog-container,dialog[open],[role=dialog],[aria-modal=true]')
        .some(el => !el.classList.contains('mat-drawer-collapsed'))) state = 'manual';
    else if (location.origin === 'https://ads.google.com' && location.pathname === '/aw/accountaccess/users'
        && cmd.action === 'read') state = admin(cmd);
    else if (location.origin === 'https://console.cloud.google.com' && location.pathname === '/projectcreate'
        && ['read', 'prepare', 'create'].includes(cmd.action)) state = projectForm(cmd);
    reply({ state });
    return false;
  });
})();
