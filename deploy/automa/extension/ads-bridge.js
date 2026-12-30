// This document is created by the local executor inside its verified browser.
// No page, content script, URL fragment or storage change can start a formal run here.
(() => {
  const api = chrome.runtime;
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const ads = 'https://ads.google.com';
  const editorUrl = api.getURL('newtab.html');
  let tabId;
  let adminUntil = 0;
  let editorTab;
  let environment;
  let connection;
  let connectionId;
  let pending;

  function message(request, frameId = 0) {
    return chrome.tabs.sendMessage(tabId, request, { frameId });
  }

  async function documentInfo() {
    const frames = await chrome.webNavigation.getAllFrames({ tabId });
    const main = frames?.find(frame => frame.frameId === 0);
    return main && { url: new URL(main.url), documentId: main.documentId, frames };
  }

  async function ensureMailbox(email, allowSettings) {
    const gmail = new URL('/mail/u/' + encodeURIComponent(email) + '/', 'https://mail.google.com');
    tabId = (await chrome.tabs.create({ url: gmail.href })).id;
    const deadline = Date.now() + 45000;
    let account;
    let openedSettings = false;
    let saved = false;
    while (Date.now() < deadline) {
      await wait(400);
      const doc = await documentInfo().catch(() => null);
      if (doc?.url.origin === 'https://accounts.google.com') return 'sign-in';
      if (!doc || doc.url.origin !== gmail.origin || !/^\/mail\/(?:u\/\d+\/)?$/.test(doc.url.pathname)) continue;
      if (account && account !== doc.url.pathname) return 'identity-mismatch';
      account = doc.url.pathname;
      const probe = { type: 'auto-magic:gmail-display-language', email, account };
      const state = await message({ ...probe, action: 'read' }).catch(() => null);
      if (!state) continue;
      if (state.mismatch) return 'identity-mismatch';
      if (!openedSettings && !saved && /^en(?:[-_]|$)/i.test(state.language)) return null;
      if (!openedSettings) {
        await chrome.tabs.update(tabId, { url: gmail.origin + account + '#settings/general' });
        openedSettings = true;
        continue;
      }
      if (!state.settings || !state.selected) continue;
      if (/^en(?:[-_]|$)/i.test(state.selected)) {
        await chrome.tabs.update(tabId, { url: gmail.origin + account + '#inbox' });
        return null;
      }
      if (!allowSettings) return 'language-authorization';
      if (saved) return 'language-unconfirmed';
      const response = await message({ ...probe, action: 'save' }).catch(() => null);
      if (response?.mismatch || response?.status === 'unavailable') return 'language-unconfirmed';
      saved = true;
      await wait(1000);
      await chrome.tabs.reload(tabId);
      openedSettings = false;
    }
    return 'gmail-entry';
  }

  async function openGmail(email, allowSettings) {
    const failure = await ensureMailbox(email, allowSettings);
    if (failure) return { error: failure };
    const deadline = Date.now() + 25000;
    let opened = false;
    while (Date.now() < deadline) {
      await wait(400);
      const doc = await documentInfo().catch(() => null);
      if (!doc || doc.url.origin !== 'https://mail.google.com') continue;
      const account = doc.url.pathname;
      if (!opened) {
        const reply = await message({ type: 'auto-magic:google-apps-menu', account, email }).catch(() => null);
        if (reply?.mismatch) return { error: 'identity-mismatch' };
        opened = reply?.opened;
      }
      if (!opened) continue;
      const frame = doc.frames.find(item => item.parentFrameId === 0
        && /^https:\/\/ogs\.google\.com\/(?:u\/\d+\/)?widget\/app(?:[/?]|$)/.test(item.url));
      if (!frame) continue;
      const source = tabId;
      const openedTabs = new Set();
      const track = target => {
        if (target.sourceTabId === source && target.sourceFrameId === frame.frameId) openedTabs.add(target.tabId);
      };
      chrome.webNavigation.onCreatedNavigationTarget.addListener(track);
      try {
        let clicked = false;
        while (Date.now() < deadline) {
          if (!clicked) {
            const result = await message({ type: 'auto-magic:google-ads-tile' }, frame.frameId).catch(() => null);
            clicked = result?.clicked;
          }
          if (openedTabs.size > 1) return { error: 'ambiguous-tab' };
          if (clicked && openedTabs.size === 1) {
            tabId = [...openedTabs][0];
            return { ok: true, tab: tabId };
          }
          await wait(300);
        }
      } finally {
        chrome.webNavigation.onCreatedNavigationTarget.removeListener(track);
      }
    }
    return { error: 'gmail-entry' };
  }

  async function start({ mode, email, tab, allowSettings }) {
    if (!editorTab) {
      await chrome.storage.session.set({ adsManaged: true, adsEditor: false });
    }
    // An ID from another browser session cannot be reused. The executor only
    // supplies it after verifying the same HubStudio process and instance.
    if (Number.isInteger(tab) && tab > 0) {
      tabId = tab;
      const existing = await documentInfo().catch(() => null);
      if (existing?.url.origin === ads && /^\/(?:aw|signup|nav)\b/.test(existing.url.pathname)) {
        return { ok: true, tab: tabId };
      }
    }
    if (mode === 'create') return openGmail(email, allowSettings);
    const target = new URL('/aw/overview', ads);
    if (mode === 'check') target.searchParams.set('hl', 'en');
    if (email) target.searchParams.set('authuser', email);
    tabId = (await chrome.tabs.create({ url: target.href })).id;
    return { ok: true, tab: tabId };
  }

  function routedUrl(from, path) {
    const next = new URL(path, ads);
    for (const key of ['authuser', 'euid', 'ocid', '__u', 'uscid']) {
      if (from.searchParams.has(key)) next.searchParams.set(key, from.searchParams.get(key));
    }
    return next;
  }

  async function ensureAdsEnglish(source, target) {
    const url = routedUrl(source, '/aw/preferences');
    const account = Object.fromEntries(['ocid','euid','authuser']
      .filter(key => url.searchParams.has(key)).map(key => [key, url.searchParams.get(key)]));
    const probe = { type: 'auto-magic:ads-display-language', target, account };
    await chrome.tabs.update(tabId, { url: url.href });
    const deadline = Date.now() + 35000;
    let savedDocument;
    while (Date.now() < deadline) {
      await wait(450);
      const doc = await documentInfo().catch(() => null);
      if (!doc || doc.url.origin !== ads || doc.url.pathname !== url.pathname) continue;
      const state = await message({ ...probe, action: 'read' }).catch(() => null);
      if (!state || doc.documentId === savedDocument) continue;
      if (savedDocument ? state.englishUS : state.english) return { ok: true };
      if (savedDocument) break;
      savedDocument = doc.documentId;
      const result = await message({ ...probe, action: 'save', allowAutomaticNumberFormat: true }).catch(() => null);
      if (result && !['already-english', 'submitted'].includes(result.status)) break;
      await wait(1500);
      await chrome.tabs.reload(tabId);
    }
    return { error: 'language-unconfirmed' };
  }

  async function framedStep(doc, command) {
    const request = command.request;
    const { email, cid } = request.params;
    const probe = await chrome.tabs.sendMessage(tabId, {
      type: 'auto-magic:ads-signup', action: 'read', mode: 'check',
      params: { email, cid }, frameProbe: true,
    }, { documentId: doc.documentId });
    const { frameUrl, identity, error } = probe || {};
    if (error) return { stage: 'manual', error };
    if (!frameUrl) return null;
    const candidates = doc.frames.filter(f => f.parentFrameId === 0
      && f.documentId && f.url === frameUrl && f.parentDocumentId === doc.documentId);
    if (candidates.length !== 1) return { stage: 'manual', error: 'payment-frame' };
    const paymentDocument = candidates[0].documentId;
    if ((request.action !== 'read' || command.documentId) && command.paymentDocument !== paymentDocument) {
      return command.paymentDocument ? { error: 'page-changed' } : null;
    }
    const state = await chrome.tabs.sendMessage(tabId, {
      ...request, type: 'auto-magic:ads-signup-frame', params: { billing: request.params.billing },
    }, { documentId: paymentDocument }).catch(() => null);
    if (state && state.stage === 'billing' && state.error === 'control-missing') return false;
    if (!state || state.error === 'unsupported-frame') {
      return command.paymentDocument ? { error: 'payment-frame' } : null;
    }
    return { ...state, identity, account: 'signup', billing: 'required',
      documentId: doc.documentId, paymentDocument };
  }

  // Only the editor tab can send a draft to the authenticated local editor session.
  api.onConnect.addListener(port => {
    if (port.name !== 'ads-draft' || port.sender?.id !== api.id || port.sender?.tab?.id !== editorTab
        || port.sender?.url?.split(/[?#]/)[0] !== editorUrl || Date.now() >= adminUntil) return;
    if (connection) {
      port.postMessage({ error: '已有调试任务，请先结束当前任务。' });
      return;
    }
    connection = port;
    connectionId = crypto.randomUUID();
    port.onDisconnect.addListener(() => {
      if (connection === port) { connection = null; connectionId = null; pending = null; }
    });
    port.onMessage.addListener(value => {
      if (connection === port && !pending && Date.now() < adminUntil) pending = value;
    });
    port.postMessage({ ready: true, environment });
  });

  async function ensureEditorWorkflows() {
    const defaults = [
      ['auto-magic-ads-signup', 'ads-onboarding.automa.json'],
      ['auto-magic-ads-before-ssn', 'ads-before-ssn.automa.json'],
    ];
    const { workflows = [] } = await chrome.storage.local.get('workflows');
    const existing = new Map(Object.values(workflows).map(flow => [flow.id, flow]));
    const oldNodes = existing.get('auto-magic-ads-signup')?.drawflow?.nodes;
    const trigger = Array.isArray(oldNodes) && oldNodes.find(node => node.label === 'trigger');
    const migrated = trigger && trigger.data?.adsSchema === undefined;
    if (migrated) trigger.data = { ...trigger.data, adsSchema: 2 };
    const missing = defaults.filter(([id]) => !existing.has(id));
    if (!migrated && !missing.length) return;
    for (const [id, file] of missing) {
      const template = await (await fetch(api.getURL(file))).json();
      const flow = { ...template, id, createdAt: Date.now(), updatedAt: Date.now() };
      if (Array.isArray(workflows)) workflows.push(flow);
      else workflows[id] = flow;
    }
    await chrome.storage.local.set({ workflows });
  }

  async function editor(command) {
    adminUntil = Date.now() + 45000;
    if (command.op === 'admin') {
      environment = command.environment;
      await chrome.storage.session.set({ adsManaged: true, adsEditor: true });
      await ensureEditorWorkflows();
      const current = await chrome.tabs.query({ url: editorUrl });
      if (current.length) {
        await chrome.windows.update(current[0].windowId, { focused: true });
        editorTab = current[0].id;
        return { editor: editorTab };
      }
      const dashboard = await chrome.windows.create({
        url: editorUrl + '#/workflows/auto-magic-ads-signup', type: 'popup', focused: true,
        width: 1060, height: 800,
      });
      editorTab = dashboard.tabs[0].id;
      return { editor: editorTab };
    }
    if (command.op === 'take') {
      try { await chrome.tabs.get(command.editor); } catch { return { closed: true }; }
      const job = pending;
      pending = null;
      return { job, connectionId };
    }
    if (command.op === 'notify') {
      if (command.connectionId && command.connectionId !== connectionId) return { connected: false };
      if (command.value) connection?.postMessage(command.value);
      return { connected: !!connection };
    }
  }

  globalThis.autoMagicAds = async command => {
    if (command.op === 'end-editor') {
      adminUntil = 0;
      pending = null;
      connection?.disconnect();
      await chrome.storage.session.set({ adsEditor: false });
      return { ok: true };
    }
    if (['admin','take','notify'].includes(command.op)) return editor(command);
    if (command.op === 'start') return start(command);
    if (!tabId) return { error: 'missing-tab' };
    let doc;
    try { doc = await documentInfo(); } catch { return { error: 'missing-tab' }; }
    if (!doc || !doc.documentId) return { stage: 'loading' };
    const { url, documentId } = doc;
    if (url.hostname === 'accounts.google.com') return { stage: 'manual', error: 'sign-in' };
    if (![ads, 'https://business.google.com'].includes(url.origin)) return { stage: 'loading' };
    if (command.op === 'policy') {
      if (url.origin !== ads || documentId !== command.documentId || !/^\/aw\/(?:overview|accountoverview|campaigns)\/?$/.test(url.pathname)) {
        return { error: 'page-changed' };
      }
      if (command.ensureEnglish) {
        const result = await ensureAdsEnglish(url, command.target);
        if (!result.ok) return result;
      }
      const next = routedUrl(url, '/aw/policy/account');
      next.searchParams.set('hl','en');
      await chrome.tabs.update(tabId, { url: next.href });
      return { ok: true };
    }
    if (command.op === 'refresh') {
      if (documentId !== command.documentId || url.origin !== ads) {
        return { error: 'page-changed' };
      }
      const state = await chrome.tabs.sendMessage(tabId,
        { type: 'auto-magic:ads-signup', mode: 'check', action: 'read', params: command.target },
        { documentId }).catch(() => null);
      if (!state || state.error) return { error: 'page-changed' };
      if (/^\/aw\/policy\/account\/?$/.test(url.pathname)) {
        await chrome.tabs.reload(tabId);
        return { ok: true, reload: true };
      }
      if (state.stage === 'reviewing' && state.identity?.cid && /^\/aw\/signup\//.test(url.pathname)) {
        const policy = routedUrl(url, '/aw/policy/account');
        policy.searchParams.set('hl', 'en');
        await chrome.tabs.update(tabId, { url: policy.href });
        return { ok: true };
      }
      return { error: 'page-changed' };
    }
    if (command.op !== 'page') throw Error('Unsupported command');
    const request = command.request;
    if ((request.action !== 'read' || command.documentId) && documentId !== command.documentId) {
      return { error: 'page-changed' };
    }
    if (!request.probeOnly && request.mode !== 'check' && request.action === 'read' && url.origin === ads
        && /^\/aw\/signup\//.test(url.pathname) && url.searchParams.get('hl') !== 'en'
        && !request.params.billing && !request.params.identity) {
      const state = await chrome.tabs.sendMessage(tabId,
        { type: 'auto-magic:ads-signup', action: 'read', mode: 'check', params: request.params },
        { documentId }).catch(() => null);
      if (state?.language && !/^en(?:[-_]|$)/i.test(state.language)
          && !['billing','payment','identity','terms','reviewing','pay'].includes(state.stage)
          && !state.error) {
        url.searchParams.set('hl', 'en');
        await chrome.tabs.update(tabId, { url: url.href });
        return { stage: 'loading' };
      }
    }
    try {
      if (request.mode !== 'check' && url.origin === ads && /^\/aw\/signup\//.test(url.pathname)
          && doc.frames.some(frame => frame.parentFrameId === 0
            && /^https:\/\/(?:pay|payments)\.google\.com\//.test(frame.url))) {
        const state = await framedStep(doc, command);
        if (state === false) {
          const value = await chrome.tabs.sendMessage(tabId,
            { ...request, type: 'auto-magic:ads-signup' }, { documentId });
          return { ...value, documentId, onPolicy: /^\/aw\/policy\/account\/?$/.test(url.pathname) };
        }
        if (state) return state;
      }
      if (command.paymentDocument) return { error: 'page-changed' };
      const value = await chrome.tabs.sendMessage(tabId,
        { ...request, type: 'auto-magic:ads-signup' }, { documentId });
      return { ...value, documentId, onPolicy: /^\/aw\/policy\/account\/?$/.test(url.pathname) };
    } catch {
      return request.action === 'read' ? { stage: 'loading' } : { error: 'page-changed' };
    }
  };
})();
