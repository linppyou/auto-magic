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

  async function documentInfo(target = tabId) {
    const frames = await chrome.webNavigation.getAllFrames({ tabId: target });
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

  // Match the signup content script's supported paths. A pending action must
  // be checked on its original tab, never on a fresh account overview.
  const resumePath = /^\/(?:aw\/(?:signup(?:\/.*)?|policy\/account|campaigns|overview|accountoverview)|signup|nav\/selectaccount)\/?$/;

  async function start({ mode, email, tab, allowSettings, requireExisting }) {
    if (!editorTab) {
      await chrome.storage.session.set({ adsManaged: true, adsEditor: false });
    }
    // An ID from another browser session cannot be reused. The executor only
    // supplies it after verifying the same HubStudio process and instance.
    tabId = undefined;
    if (Number.isInteger(tab) && tab > 0) {
      const existing = await documentInfo(tab).catch(() => null);
      if (existing?.url.origin === ads && (requireExisting === true
        ? existing.documentId && !existing.url.username && !existing.url.password && resumePath.test(existing.url.pathname)
        : /^\/(?:aw|signup|nav)\b/.test(existing.url.pathname))) {
        tabId = tab;
        return { ok: true, tab: tabId };
      }
    }
    if (requireExisting === true) return { error: 'missing-tab' };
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

  // The identity provider is a manual boundary. Inspect navigation metadata
  // and the Ads header only. Never message the verification document.
  function identityFrame(frame) {
    try {
      const url = new URL(frame.url);
      return ['https://payments.google.com', 'https://pay.google.com'].includes(url.origin)
        && !url.username && !url.password
        && /^\/gp\/w\/(?:u\/\d+\/)?identityverification\/?$/i.test(url.pathname);
    } catch {
      return false;
    }
  }

  async function verificationBoundary(doc, command) {
    const frames = doc.frames.filter(identityFrame);
    if (!frames.length) return null;
    if (frames.length !== 1 || frames[0].parentFrameId !== 0
        || frames[0].parentDocumentId !== doc.documentId || !frames[0].documentId) {
      return { stage: 'verification', error: 'verification-ambiguous' };
    }
    const { email, cid } = command.request?.params || command.target || {};
    const parent = await chrome.tabs.sendMessage(tabId, {
      type: 'auto-magic:ads-signup', action: 'read', mode: 'check',
      params: { email, cid }, manualFrameProbe: true,
    }, { documentId: doc.documentId }).catch(() => null);
    if (!parent) return { stage: 'loading', reason: 'parent-not-ready' };
    if (parent.error) return { stage: 'verification', error: parent.error };
    if (parent.hiddenVerificationFrame && !parent.manualFrame) return null;
    return {
      stage: 'verification', verification: 'required', identity: parent.identity,
      manualVerification: true, manualFrame: true, documentId: doc.documentId,
      onPolicy: /^\/aw\/policy\/account\/?$/.test(doc.url.pathname),
    };
  }

  // Local dev override: route the SSN identity drawer through the same payments
  // iframe content script used for signup payment fields. Only a frame whose
  // document is a direct child of this Ads tab and whose origin/path match is used.
  function addressModalFrame(frame) {
    try {
      const url = new URL(frame.url);
      return url.origin === 'https://payments.google.com' && !url.username && !url.password
        && /^\/gp\/w\/(?:u\/\d+\/)?modaliframe\/?$/.test(url.pathname);
    } catch {
      return false;
    }
  }

  async function identityModalStep(doc, command) {
    const frames = doc.frames.filter(f => f.parentFrameId === 0
      && f.parentDocumentId === doc.documentId && f.documentId && addressModalFrame(f));
    if (!frames.length) return null;
    const request = command.request;
    for (const frame of frames) {
      if (request.action !== 'read' && command.paymentDocument !== frame.documentId) continue;
      const state = await chrome.tabs.sendMessage(tabId, {
        ...request, type: 'auto-magic:ads-signup-frame', params: request.params || {},
      }, { documentId: frame.documentId }).catch(() => null);
      if (!state || state.error === 'unsupported-frame') continue;
      const { email, cid } = request.params || {};
      const probe = await chrome.tabs.sendMessage(tabId, {
        type: 'auto-magic:ads-signup', action: 'read', mode: 'check',
        params: { email, cid }, manualFrameProbe: true,
      }, { documentId: doc.documentId }).catch(() => null);
      return { ...state, identity: probe?.identity, account: 'existing', documentId: doc.documentId,
        onPolicy: /^\/aw\/policy\/account\/?$/.test(doc.url.pathname), paymentDocument: frame.documentId };
    }
    return null;
  }

  async function identityFrameStep(doc, command) {
    const frames = doc.frames.filter(identityFrame);
    if (frames.length !== 1 || frames[0].parentFrameId !== 0
        || frames[0].parentDocumentId !== doc.documentId || !frames[0].documentId) {
      return { stage: 'verification', error: 'verification-ambiguous' };
    }
    const frameDocument = frames[0].documentId;
    const request = command.request;
    if (request.action !== 'read' && command.paymentDocument !== frameDocument) {
      return command.paymentDocument ? { error: 'page-changed' } : null;
    }
    const { email, cid } = request.params || {};
    const probe = await chrome.tabs.sendMessage(tabId, {
      type: 'auto-magic:ads-signup', action: 'read', mode: 'check',
      params: { email, cid }, manualFrameProbe: true,
    }, { documentId: doc.documentId }).catch(() => null);
    if (!probe || !probe.identity) return { stage: 'loading', reason: 'parent-not-ready' };
    const state = await chrome.tabs.sendMessage(tabId, {
      ...request, type: 'auto-magic:ads-signup-frame', params: request.params || {},
    }, { documentId: frameDocument }).catch(() => null);
    if (!state) return { error: 'page-unavailable' };
    if (state.error === 'unsupported-frame') return null;
    return { ...state, identity: probe.identity, account: 'existing', documentId: doc.documentId,
      onPolicy: /^\/aw\/policy\/account\/?$/.test(doc.url.pathname), paymentDocument: frameDocument };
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
    if (request.action !== 'read' && command.paymentDocument !== paymentDocument) {
      return command.paymentDocument ? { error: 'page-changed' } : null;
    }
    const state = await chrome.tabs.sendMessage(tabId, {
      ...request, type: 'auto-magic:ads-signup-frame', params: { billing: request.params.billing },
    }, { documentId: paymentDocument }).catch(() => null);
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

  // The packaged template owns all UI, settings and block types. Only approved
  // node IDs and the review interval cross the boundary from the catalog.
  async function editorTemplate(source) {
    const template = await (await fetch(api.getURL('ads-onboarding.automa.json'))).json();
    if (!source) return { template, key: 'template', digest: null };
    const { version, nodeIds, intervalSeconds } = source;
    const { nodes, edges } = template.drawflow;
    const ids = nodes.map(node => nodeIds?.[node.label]);
    if (typeof version !== 'string' || !/^\d{1,9}\.\d{1,9}\.\d{1,9}$/.test(version)
        || !Number.isInteger(intervalSeconds) || intervalSeconds < 10 || intervalSeconds > 60
        || ids.some(id => typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,80}$/.test(id))
        || new Set(ids).size !== ids.length) return null;

    // Mirror the sorted, executable projection in contracts/ads_catalog.py.
    const steps = nodes.map((node, index) => {
      const { label } = node;
      const data = label === 'trigger' ? { type: 'manual' }
        : label === 'ads-review' ? { intervalSeconds } : {};
      node.id = ids[index];
      Object.assign(node.data, data);
      return { data, id: node.id, label };
    });
    const links = edges.map((edge, i) => {
      const [source, target] = [ids[i], ids[i + 1]];
      const link = { source, sourceHandle: source + '-output-1', target, targetHandle: target + '-input-1' };
      Object.assign(edge, link);
      return link;
    });
    const bytes = new TextEncoder().encode(JSON.stringify({ edges: links, nodes: steps }));
    const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
    const digest = Array.from(hash, part => part.toString(16).padStart(2, '0')).join('');
    if (source.digest !== digest) return null;
    template.name += ' · ' + version;
    return { template, key: version + '-' + digest.slice(0, 16), digest };
  }

  // Chrome can reorder object keys on storage round trips.
  function comparable(value) {
    return JSON.stringify(value, (_, item) =>
      item && typeof item === 'object' && !Array.isArray(item)
        ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
        : item);
  }

  async function editor(command) {
    adminUntil = Date.now() + 45000;
    if (command.op === 'admin') {
      // An open Pinia store can overwrite our changes on its next save.
      const current = await chrome.tabs.query({ url: editorUrl + '*' });
      if (current.length) return { error: 'editor-open' };
      const prepared = await editorTemplate(command.source);
      if (!prepared) return { error: 'catalog-mismatch' };
      const { template, key, digest } = prepared;
      const base = 'auto-magic-ads-signup-' + key;
      const { workflows = [] } = await chrome.storage.local.get('workflows');
      const saved = new Map(Object.values(workflows).map(flow => [flow.id, flow]));
      let id = base;
      // Never overwrite a user's edited copy or reuse a stale graph.
      for (let i = 1; saved.has(id); i++) {
        const existing = saved.get(id);
        if (existing.name === template.name && existing.globalData === template.globalData &&
            comparable(existing.drawflow) === comparable(template.drawflow)) break;
        id = base + '-' + i;
      }
      if (!saved.has(id)) {
        const flow = { ...template, id, createdAt: Date.now(), updatedAt: Date.now() };
        if (Array.isArray(workflows)) workflows.push(flow);
        else workflows[id] = flow;
        await chrome.storage.local.set({ workflows });
      }
      environment = command.environment;
      await chrome.storage.session.set({ adsManaged: true, adsEditor: true });
      const dashboard = await chrome.windows.create({
        url: editorUrl + '#/workflows/' + id, type: 'popup', focused: true,
        width: 1320, height: 800,
      });
      editorTab = dashboard.tabs[0].id;
      return { editor: editorTab, digest };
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

  const cloud = 'https://console.cloud.google.com';
  const users = '/aw/accountaccess/users';
  const routes = Object.freeze({
    create: '/projectcreate',
    library: '/apis/library/googleads.googleapis.com',
    metrics: '/apis/api/googleads.googleapis.com/metrics',
    overview: '/google/ads-apis/overview',
  });
  const apiState = state => ({ state });
  const cloudPath = (url, project) => {
    if (url.origin !== cloud || url.username || url.password) return false;
    const ids = url.searchParams.getAll('project');
    // After Create, Cloud lands on the new project's dashboard before the
    // runner opens the library route; accept that landing page for this project.
    return url.pathname === routes.create ? ids.length === 0
      : (Object.values(routes).includes(url.pathname) || url.pathname === '/home/dashboard')
        && ids.length === 1 && ids[0] === project;
  };

  async function apiStep({ action, target, tab, cloudTab, screen, documentId, adminId }) {
    const { email, cid, project } = target || {};
    if (!email || !/^\d{10}$/.test(cid) || !/^[a-z][a-z0-9-]{4,28}[a-z0-9]$/.test(project)) {
      return apiState('mismatch');
    }
    if (!tab && action === 'users') {
      if (cloudTab) return apiState('mismatch');
      const dest = new URL(users, ads);
      dest.searchParams.set('hl', 'en');
      dest.searchParams.set('authuser', email);
      const opened = await chrome.tabs.create({ url: dest.href });
      return { state: 'opened', tab: opened.id };
    }
    if (!Number.isInteger(tab) || tab <= 0) return apiState('missing');
    const owner = await documentInfo(tab).catch(() => null);
    if (!owner) return apiState('missing');
    if (owner.url.origin === 'https://accounts.google.com') return apiState('manual');
    if (!owner.documentId || owner.url.href === 'about:blank') return apiState('loading');
    if (owner.url.origin !== ads || owner.url.username || owner.url.password) return apiState('mismatch');
    if (owner.url.pathname !== users) {
      // A continuation may leave a verified policy page only on its original account.
      if (action !== 'users' || cloudTab || !/^\/aw\/(?:signup\/.*|policy\/account\/?)$/.test(owner.url.pathname)) {
        return apiState('mismatch');
      }
      const proof = await chrome.tabs.sendMessage(tab, {
        type: 'auto-magic:ads-signup', mode: 'check', action: 'read', params: { email, cid },
      }, { documentId: owner.documentId }).catch(() => null);
      if (!proof) return apiState('loading');
      if (proof.stage !== 'verified' || proof.verification !== 'verified' || proof.error
          || proof.identity?.cid !== cid || proof.identity?.email !== email || proof.manualVerification) {
        return apiState('mismatch');
      }
      const dest = routedUrl(owner.url, users);
      dest.searchParams.set('hl', 'en');
      await chrome.tabs.update(tab, { url: dest.href });
      return { state: 'opened', tab };
    }
    const role = await chrome.tabs.sendMessage(tab, {
      type: 'auto-magic:api-setup', action: 'read', cid, email,
    }, { documentId: owner.documentId }).catch(() => null);
    if (!role) return apiState('loading');
    if (role.state !== 'admin') return apiState(role.state);
    if (action === 'users') return { state: 'admin', adminId: owner.documentId, tab };
    if (adminId !== owner.documentId || !Object.hasOwn(routes, screen)) return apiState('mismatch');
    if (cloudTab != null && (!Number.isInteger(cloudTab) || cloudTab <= 0 || tab === cloudTab)) {
      return apiState('mismatch');
    }
    const current = cloudTab ? await documentInfo(cloudTab).catch(() => null) : null;
    if (cloudTab && !current) return apiState('missing');
    if (current && current.url.origin === 'https://accounts.google.com') return apiState('manual');
    if (current && current.url.href === 'about:blank') return apiState('loading');
    if (current && !cloudPath(current.url, project)) return apiState('mismatch');
    if (action === 'open') {
      const dest = new URL(routes[screen], cloud);
      dest.searchParams.set('hl', 'en');
      dest.searchParams.set('authuser', email);
      if (screen !== 'create') dest.searchParams.set('project', project);
      if (!cloudTab) {
        const opened = await chrome.tabs.create({ url: dest.href });
        return { state: 'opened', cloudTab: opened.id };
      }
      await chrome.tabs.update(cloudTab, { url: dest.href });
      return { state: 'opened', cloudTab };
    }
    if (!current?.documentId || current.url.pathname !== routes[screen]) return apiState('loading');
    const actions = { prepare: 'create', create: 'create', enable: 'library', apply: 'overview' };
    if (action !== 'read' && (current.documentId !== documentId || actions[action] !== screen)) {
      return apiState('mismatch');
    }
    const data = await chrome.tabs.sendMessage(cloudTab, {
      type: screen === 'create' ? 'auto-magic:api-setup' : 'auto-magic:ads-cloud',
      action, email, project,
    }, { documentId: current.documentId }).catch(() => null);
    return { state: data?.state || 'loading', documentId: current.documentId };
  }

  globalThis.autoMagicAds = async command => {
    if (command.op === 'api') return apiStep(command);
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
    if (![ads, 'https://business.google.com'].includes(url.origin)) return { stage: 'loading', reason: 'unrecognized-origin' };
    if (url.origin === ads && /^\/aw\/(?:signup(?:\/.*)?|policy\/account\/?)$/.test(url.pathname)) {
      const boundary = await verificationBoundary(doc, command);
      if (boundary) {
        if (command.op === 'page' && command.request
            && ['read', 'advance'].includes(command.request.action)) {
          const modal = await identityModalStep(doc, command);
          if (modal) return modal;
          const step = await identityFrameStep(doc, command);
          if (step) return step;
        }
        if (command.op === 'page' && command.request.action === 'read') return boundary;
        return { error: boundary.error || 'verification-manual' };
      }
    }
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
      if (!state || state.error || state.manualVerification) return { error: 'page-changed' };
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
    if (request.mode !== 'check' && request.action === 'read' && url.origin === ads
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
    if (request.action !== 'read' && documentId !== command.documentId) return { error: 'page-changed' };
    try {
      if (request.mode !== 'check' && url.origin === ads && /^\/aw\/signup\//.test(url.pathname)
          && doc.frames.some(frame => frame.parentFrameId === 0
            && /^https:\/\/(?:pay|payments)\.google\.com\//.test(frame.url))) {
        const state = await framedStep(doc, command);
        if (state) return state;
      }
      if (command.paymentDocument) return { error: 'page-changed' };
      const value = await chrome.tabs.sendMessage(tabId,
        { ...request, type: 'auto-magic:ads-signup' }, { documentId });
      return { ...value, documentId, onPolicy: /^\/aw\/policy\/account\/?$/.test(url.pathname) };
    } catch {
      return request.action === 'read' ? { stage: 'loading', reason: 'parent-not-ready' } : { error: 'page-changed' };
    }
  };
})();
