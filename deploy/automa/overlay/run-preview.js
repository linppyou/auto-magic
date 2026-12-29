import WorkflowManager from '@/workflowEngine/WorkflowManager';

// The immutable graph is loaded by the extension itself. The caller supplies values only.
export default async function runPreview(request, sender) {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('background.bundle.js')) {
    throw new Error('Invalid preview sender');
  }
  const { run_id: id, workflow_id: flow, inputs } = request;
  const file = flow === 'grouped' ? 'grouped.automa.json' : 'preview.automa.json';
  const workflow = await (await fetch(chrome.runtime.getURL(file))).json();
  workflow.drawflow.nodes.find(node => node.label === 'new-tab').data.url = chrome.runtime.getURL('form.html');
  workflow.id = 'desktop-' + id;
  workflow.isTesting = true;
  const engine = WorkflowManager.instance.execute(workflow, { data: { globalData: inputs } });
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      resolve({ run_id: id, status: 'unknown' });
      engine.stop();
    }, 25000);
    engine.on('destroyed', async ({ status }) => {
      clearTimeout(timer);
      if (status !== 'success' || !engine.previewTabId) {
        resolve({ run_id: id, status: 'failed' });
        return;
      }
      try {
        const fields = await chrome.runtime.sendMessage({
          name: 'auto-magic--read',
          data: { activeTabId: engine.previewTabId },
        });
        resolve({ run_id: id, status: fields ? 'previewed' : 'unknown', fields });
      } catch {
        resolve({ run_id: id, status: 'unknown' });
      }
    });
  });
}
