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
  const context = globalThis.AutoMagicContext;
  const clean = value => context.clean(value).toLowerCase();
  const canonical = context.canonicalEmail;
  function admin({ email, cid }) {
    if ((cid !== '' && !/^\d{10}$/.test(cid)) || !email) return { state: 'mismatch' };
    const ids = document.querySelectorAll('account-ids .account-info[title]');
    const logins = document.querySelectorAll('account-ids .email');
    if (ids.length !== 1 || logins.length !== 1) return { state: 'unknown' };
    // Cross-check visible CID, structured attributes (title/data/aria-label)
    // and the task target; one source alone or any conflict fails closed.
    const actual = context.accountCid(ids[0]);
    if (actual === null || (cid && actual !== cid) || canonical(logins[0].textContent) !== canonical(email)) {
      return { state: 'mismatch' };
    }
    const rows = visible('tr,[role=row]');
    const addresses = row => (row.innerText.match(/[\w.+-]+@[\w.-]+\.[a-z]{2,}/gi) || []).map(canonical);
    if (rows.some(row => addresses(row).some(address => address.endsWith('.iam.gserviceaccount.com')))) {
      return { state: 'existing' };
    }
    const account = rows.filter(row => addresses(row).includes(canonical(email)));
    if (!account.length) return { state: 'loading' };
    if (account.length !== 1 || addresses(account[0]).length !== 1) return { state: 'unknown' };
    const role = context.resolveAccessRole(account[0]);
    const add = visible('[aria-label]').filter(el => el.matches('button,[role=button],material-button') && enabled(el)
      && /^(添加用户|新增使用者|add user|사용자 추가|ユーザーを追加)$/.test(clean(el.getAttribute('aria-label'))));
    if (add.length !== 1 || role === null || !context.isAdminRole(role)) return { state: 'permissions' };
    return cid ? { state: 'admin' } : { state: 'admin', cid: actual };
  }

  let submitted = false;
  function projectForm({ email, project, action }) {
    if (!/^gmc-ads-[0-9a-f]{12}$/.test(project) || !email || new URL(location.href).searchParams.has('project')) return 'mismatch';
    const accounts = new Set();
    for (const item of visible('[aria-label]')) {
      // Share the same trusted-account semantics as the Cloud API observer:
      // only an interactive account control proves the signed-in identity.
      if (!item.matches('button,[role=button]')) continue;
      const label = item.getAttribute('aria-label');
      if (!context.isAccountLabel(label)) continue;
      const parsed = context.parseAccountLabel(label);
      if (!parsed) return 'mismatch';
      accounts.add(parsed);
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

  chrome.runtime.onMessage.addListener((cmd, sender, reply) => {
    if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('auto-magic.html')
        || cmd?.type !== 'auto-magic:api-setup') return false;
    let result = { state: 'unknown' };
    if (document.readyState !== 'complete') result = { state: 'loading' };
    else if (visible('mat-dialog-container,dialog[open],[role=dialog],[aria-modal=true]')
        .some(el => !el.classList.contains('mat-drawer-collapsed'))) result = { state: 'manual' };
    else if (location.origin === 'https://ads.google.com' && location.pathname === '/aw/accountaccess/users'
        && cmd.action === 'read') result = admin(cmd);
    else if (location.origin === 'https://console.cloud.google.com' && location.pathname === '/projectcreate'
        && ['read', 'prepare', 'create'].includes(cmd.action)) result = { state: projectForm(cmd) };
    reply(result);
    return false;
  });
})();
