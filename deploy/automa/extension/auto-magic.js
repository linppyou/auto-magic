// Only extension pages can start this bundled example. There is no page-to-host command channel.
const form = document.querySelector('form');
const run = form.querySelector('button');
const statusText = document.querySelector('#status');
const target = new URLSearchParams(location.search).get('target');
if (target === 'web' || target === 'local') {
  document.querySelector('#mode').textContent = '将打开测试程序提供的网页。填写后停在预览。';
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (run.disabled || !form.reportValidity()) return;
  run.disabled = true;
  try {
    const workflow = await (await fetch('preview.automa.json')).json();
    const tab = workflow.drawflow.nodes.find(node => node.label === 'new-tab');
    if (target === 'web') tab.data.url = 'https://forms.example.test/auto-magic/preview';
    else if (target !== 'local') tab.data.url = chrome.runtime.getURL('form.html');
    const globalData = {
      business_key: document.querySelector('#key').value,
      display_name: document.querySelector('#name').value,
    };
    // Automa 1.29.12 internal interface. Never accept a graph or a URL from the page.
    const response = await chrome.runtime.sendMessage({
      name: 'background--workflow:execute',
      data: {
        ...workflow, id: 'auto-magic-local-preview', isTesting: true,
        options: { data: { globalData } },
      },
    });
    if (response?.ok !== true) throw new Error('Workflow did not start');
    statusText.textContent = '已发起试跑，请在新标签页核对两个字段。';
  } catch {
    statusText.textContent = '未能启动工作流，请检查扩展版本和加载状态。';
  } finally {
    run.disabled = false;
  }
});

const editor = document.querySelector('#editor');
async function editorAccess() {
  const state = await chrome.storage.session.get(['adsManaged', 'adsEditor']);
  editor.hidden = state.adsManaged && !state.adsEditor;
  return !editor.hidden;
}
editorAccess();
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'session' && (changes.adsManaged || changes.adsEditor)) editorAccess();
});
editor.addEventListener('click', async (event) => {
  event.preventDefault();
  if (!await editorAccess()) return;
  try {
    await chrome.runtime.sendMessage({ name: 'background--open:dashboard', data: '/workflows' });
  } catch {
    statusText.textContent = '打开编辑器失败，请检查扩展加载状态。';
  }
});
