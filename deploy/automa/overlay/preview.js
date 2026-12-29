// Keep only Automa's Forms handler. Website events and the fetch bridge are unused.
import browser from 'webextension-polyfill';
import forms from './blocksHandler/handlerForms';

async function fill(block) {
  if (!block.isBlock || block.label !== 'forms' || block.data.type !== 'text-field') {
    throw new Error('Only Forms is enabled in this preview.');
  }
  if (!['#am-preview #business_key', '#am-preview #display_name'].includes(block.data.selector)) {
    throw new Error('Unexpected preview selector.');
  }
  await forms(block);
  return { ok: true };
}

if (location.href === browser.runtime.getURL('form.html')) {
  browser.tabs.getCurrent().then(({ id }) => {
    browser.runtime.onMessage.addListener((message, sender) => {
      if (sender.id !== browser.runtime.id || message.data?.activeTabId !== id) return undefined;
      if (message.name === 'auto-magic--forms') return fill(message.data);
      if (message.name !== 'auto-magic--read') return undefined;
      const fields = {};
      for (const key of ['business_key', 'display_name']) {
        const input = document.getElementById(key);
        if (input?.dataset.input !== 'true' || input.dataset.change !== 'true') return undefined;
        fields[key] = input.value;
      }
      return Promise.resolve(fields);
    });
  });
} else {
  browser.runtime.onMessage.addListener((block, sender) => {
    if (sender.id !== browser.runtime.id) return undefined;
    return fill(block);
  });
}
