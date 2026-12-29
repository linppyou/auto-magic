// This document is created by the local executor inside its verified browser.
// No page, content script, URL fragment or storage change can start a formal run here.
(() => {
  const api = chrome.runtime;
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const ads = 'https://ads.google.com';
  const editorUrl = api.getURL('newtab.html');
  let tabId;
  let adminUntil = 0;
  let environment;
  let connection;
  let pending;

  function message(request, frameId = 0) {
    return chrome.tabs.sendMessage(tabId, request, { frameId });
  }

  async function documentInfo() {
    const frames = await chrome.webNavigation.getAllFrames({ tabId });
    const main = frames?.find(frame => frame.frameId === 0);
    return main && { url: new URL(main.url), documentId: main.documentId, frames };
  }

  async function openGmail(email) {
    const gmail = new URL('/mail/u/' + encodeURIComponent(email) + '/', 'https://mail.google.com');
    gmail.searchParams.set('hl', 'en');
    tabId = (await chrome.tabs.create({ url: gmail.href })).id;
    const deadline = Date.now() + 25000;
    let opened = false;
    while (Date.now() < deadline) {
      await wait(400);
      const doc = await documentInfo().catch(() => null);
      if (!doc || doc.url.origin !== gmail.origin) continue;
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

  async function start({ mode, email, tab }) {
    // An ID from another browser session cannot be reused. The executor only
    // supplies it after verifying the same HubStudio process and instance.
    if (Number.isInteger(tab) && tab > 0) {
      tabId = tab;
      const existing = await documentInfo().catch(() => null);
      if (existing?.url.origin === ads && /^\/(?:aw|signup|nav)\b/.test(existing.url.pathname)) {
        return { ok: true, tab: tabId };
      }
    }
    if (mode === 'create') return openGmail(email);
    const target = new URL('/aw/overview', ads);
    target.searchParams.set('hl', 'en');
    if (email) target.searchParams.set('authuser', email);
    tabId = (await chrome.tabs.create({ url: target.href })).id;
    return { ok: true, tab: tabId };
  }

  // Only the editor tab can send a draft to the authenticated local editor session.
  api.onConnect.addListener(port => {
    if (port.name !== 'ads-draft' || port.sender?.id !== api.id
        || port.sender?.url?.split(/[?#]/)[0] !== editorUrl || Date.now() >= adminUntil) return;
    if (connection) {
      port.postMessage({ error: '已有调试任务，请先结束当前任务。' });
      return;
    }
    connection = port;
    port.onDisconnect.addListener(() => {
      if (connection === port) { connection = null; pending = null; }
    });
    port.onMessage.addListener(value => {
      if (connection === port && !pending && Date.now() < adminUntil) pending = value;
    });
    port.postMessage({ ready: true, environment });
  });

  async function editor(command) {
    adminUntil = Date.now() + 45000;
    if (command.op === 'admin') {
      environment = command.environment;
      const template = await (await fetch(api.getURL('ads-onboarding.automa.json'))).json();
      const id = 'auto-magic-ads-signup';
      const { workflows = [] } = await chrome.storage.local.get('workflows');
      if (!Object.values(workflows).some(flow => flow.id === id)) {
        const flow = { ...template, id, createdAt: Date.now(), updatedAt: Date.now() };
        if (Array.isArray(workflows)) workflows.push(flow);
        else workflows[id] = flow;
        await chrome.storage.local.set({ workflows });
      }
      const current = await chrome.tabs.query({ url: editorUrl });
      if (current.length) {
        await chrome.windows.update(current[0].windowId, { focused: true });
        return { editor: current[0].id };
      }
      const dashboard = await chrome.windows.create({
        url: editorUrl + '#/workflows/' + id, type: 'popup', focused: true,
        width: 1060, height: 800,
      });
      return { editor: dashboard.tabs[0].id };
    }
    if (command.op === 'take') {
      try { await chrome.tabs.get(command.editor); } catch { return { closed: true }; }
      const job = pending;
      pending = null;
      return { job };
    }
    if (command.op === 'notify') {
      if (command.value) connection?.postMessage(command.value);
      return { connected: !!connection };
    }
  }

  globalThis.autoMagicAds = async command => {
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
      const next = new URL('/aw/policy/account', ads);
      for (const key of ['authuser', 'euid', 'ocid', '__u', 'uscid']) {
        if (url.searchParams.has(key)) next.searchParams.set(key, url.searchParams.get(key));
      }
      next.searchParams.set('hl','en');
      await chrome.tabs.update(tabId, { url: next.href });
      return { ok: true };
    }
    if (command.op === 'refresh') {
      if (documentId !== command.documentId || url.origin !== ads || url.pathname !== '/aw/policy/account') {
        return { error: 'page-changed' };
      }
      await chrome.tabs.reload(tabId);
      return { ok: true };
    }
    if (command.op !== 'page') throw Error('Unsupported command');
    const request = command.request;
    if (request.action === 'advance' && documentId !== command.documentId) return { error: 'page-changed' };
    try {
      const value = await chrome.tabs.sendMessage(tabId,
        { ...request, type: 'auto-magic:ads-signup' }, { documentId });
      return { ...value, documentId, onPolicy: url.pathname === '/aw/policy/account' };
    } catch {
      return request.action === 'read' ? { stage: 'loading' } : { error: 'page-changed' };
    }
  };
})();
