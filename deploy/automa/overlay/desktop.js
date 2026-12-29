// Only the desktop adapter calls this function in this extension's service worker.
// No website messaging listener, script, URL or graph is accepted here.
import BackgroundOffscreen from './BackgroundOffscreen';

let running = false;
const seen = new Set();

globalThis.autoMagicRun = async (request) => {
  const { run_id: id, workflow_id: flow, version, inputs } = request;
  const reply = { run_id: id, workflow_id: flow, version };
  const grouped = flow === 'grouped';
  const invalid = typeof id !== 'string' || !/^[a-f0-9]{32}$/.test(id)
    || version !== '1.0.0' || !['registration', 'grouped'].includes(flow)
    || !inputs || Object.keys(inputs).length !== (grouped ? 3 : 2)
    || typeof inputs.business_key !== 'string' || !/^AM-[0-9]{4,8}$/.test(inputs.business_key)
    || typeof inputs.display_name !== 'string'
    || !/^[\p{L}\p{N} ._·-]{1,36}$/u.test(inputs.display_name)
    || !inputs.display_name.trim() || (grouped && !['体验组', '对照组'].includes(inputs.group));
  if (invalid || running || seen.has(id)) return { ...reply, status: 'rejected' };
  running = true;
  seen.add(id);
  try {
    const result = await BackgroundOffscreen.instance.sendMessage('auto-magic-run', request);
    if (result?.run_id !== id) return { ...reply, status: 'unknown' };
    return { ...reply, status: result.status, fields: result.fields };
  } catch {
    return { ...reply, status: 'unknown' };
  } finally {
    running = false;
  }
};
