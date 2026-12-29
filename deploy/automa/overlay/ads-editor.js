// Standalone editor dispatch. Task values live in this dialog and the authenticated
// local executor, never in the workflow's globalData, variables or run history.
const labels = ['trigger', 'ads-target', 'ads-business', 'ads-settings', 'ads-billing',
  'ads-verification', 'ads-review'];

function releaseGraph(flow, interval) {
  const { nodes = [], edges = [] } = flow.drawflow || {};
  const ordered = labels.map(label => nodes.find(node => node.label === label));
  if (nodes.length !== labels.length || edges.length !== labels.length - 1
      || ordered.some(node => !node || node.data?.disableBlock)
      || ordered[0].data?.type !== 'manual' || ordered[0].data.parameters?.length
      || new Set(ordered.map(n => n.id)).size !== ordered.length) {
    throw Error('请依次连接手动触发器和六个开户节点。');
  }
  const links = ordered.slice(1).map(({ id: target }, index) => {
    const source = ordered[index].id;
    const link = { source, target, sourceHandle: source + '-output-1', targetHandle: target + '-input-1' };
    if (!edges.some(edge => Object.entries(link).every(([k, v]) => edge[k] === v))) {
      throw Error('请核对节点顺序，首个节点应为「核对目标」。');
    }
    return link;
  });
  const steps = ordered.map(({ id, label }) => {
    let data = {};
    if (label === 'trigger') data = { type: 'manual' };
    if (label === 'ads-review') data = { intervalSeconds: interval };
    return { id, label, data };
  });
  return { nodes: steps, edges: links };
}

const billing = [
  ['name', '付款人姓名'], ['street', '账单街道'], ['city', '城市'], ['state', '州'], ['zip', '邮编'],
  ['card_number', '银行卡号', 'password'], ['expiry', '有效期 MM/YY'], ['cvv', '安全码', 'password'],
  ['advisor_contact', '接受顾问联系', 'choice'], ['email_promotions', '接收推广邮件', 'choice'],
];
const identity = [
  ['full_name', '法定姓名'], ['street', '居住街道'], ['city', '城市'], ['state', '州'], ['zip', '邮编'],
  ['dob', '出生日期', 'date'], ['ssn', 'SSN', 'password'], ['document_type', '证件类型', 'document'],
  ['front', '正面或护照', 'file'], ['back', '背面', 'file'],
  ['manages_others', '代管其他组织账号', 'choice'], ['payer_self', '本人支付广告费', 'choice'],
  ['eu_political', '投放欧盟政治广告', 'choice'],
];
const actions = [
  ['settings', '确认账号设置'], ['save_payment', '保存付款方式'], ['terms', '接受条款'],
  ['submit_billing', '提交账单资料'], ['submit_identity', '提交验证资料'], ['pay', '一次性付款'],
  ['create_project', '创建独立 Cloud 项目'], ['enable_api', '启用 Google Ads API'], ['apply_explorer', '申请 Explorer 权限'],
];

function control(section, [key, label, type = 'text']) {
  let field = '<input type="' + type + '" name="' + section + '.' + key + '" autocomplete="off">';
  if (type === 'file') field = '<input type="file" name="' + section + '.' + key + '" accept="image/jpeg,image/png">';
  if (type === 'choice' || type === 'document') {
    const options = type === 'choice'
      ? '<option value="true">是</option><option value="false">否</option>'
      : '<option value="passport">护照</option><option value="drivers_license">驾照</option>';
    field = '<select name="' + section + '.' + key + '"><option value="">未指定</option>' + options + '</select>';
  }
  return '<label>' + label + field + '</label>';
}

function panel() {
  const dialog = document.createElement('dialog');
  dialog.id = 'am-ads-editor';
  // All substitutions are static field definitions, not user or document values.
  dialog.innerHTML = '<style>' +
    '#am-ads-editor{background:white;color:#183450;border:0;border-radius:15px;width:min(730px,94vw);' +
    'padding:24px;margin:auto;max-height:90vh;overflow:auto;box-shadow:0 8px 40px #0b233b33;font-size:14px}' +
    '#am-ads-editor::backdrop{background:#10203480}#am-ads-editor h2{font-weight:700;font-size:19px}' +
    '#am-ads-editor .row{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}' +
    '#am-ads-editor .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:14px 0}' +
    '#am-ads-editor [hidden]{display:none}#am-ads-editor summary{cursor:pointer;font-weight:600;padding:10px 0}' +
    '#am-ads-editor label{display:block;font-weight:500;min-width:0}#am-ads-editor input:not([type=checkbox]),' +
    '#am-ads-editor select,#am-ads-editor textarea{display:block;width:100%;background:white;color:#152d42;' +
    'padding:7px;border:1px solid #b7c6d5;border-radius:6px;margin-top:4px;font:inherit}' +
    '#am-ads-editor input[type=checkbox]{margin-right:7px}#am-ads-editor textarea{min-height:154px}' +
    '#am-ads-editor button{border:1px solid #cad8df;padding:8px 14px;cursor:pointer;border-radius:7px}' +
    '#am-ads-editor button[type=submit]{background:#006c62;color:white}#am-ads-editor button:disabled{opacity:.54}' +
    '#am-ads-editor [role=status]{padding:13px 0;color:#126251;white-space:pre-line}' +
    '</style><form autocomplete="off"><div class="row"><h2>Google Ads · 调试工作流</h2>' +
    '<button type="button" id="am-close">关闭</button></div>' +
    '<div class="grid"><label>参数来源<select name="source"><option value="form">填写表单</option>' +
    '<option value="json">JSON</option><option value="excel">Excel 单行</option></select></label>' +
    '<label>审核查询间隔（秒）<input name="interval" type="number" min="10" max="60" required value="15"></label></div>' +
    '<section id="am-input"><div class="grid"><label>任务编号<input name="task_id"></label>' +
    '<label>任务模式<select name="mode"><option value="check">仅检查状态</option><option value="resume">接续开户</option>' +
    '<option value="create">首次开户</option><option value="api">Ads API 接入</option></select></label><label>Google 邮箱<input name="email" type="email"></label>' +
    '<label>Ads CID<input name="cid"></label></div><section id="am-extra" hidden>' +
    '<label>网站地址<input name="website_url"></label>' +
    '<label>Cloud 项目 ID（留空跳过 API，new 需单独授权创建）<input name="api_project"></label>' +
    '<details><summary>付款资料</summary><div class="grid">' + billing.map(f => control('billing', f)).join('') +
    '</div></details><details><summary>验证资料</summary><div class="grid">' + identity.map(f => control('identity', f)).join('') +
    '</div></details><details><summary>本次任务预授权</summary><div class="grid">' +
    actions.map(([key, label]) => '<label><input name="actions" type="checkbox" value="' + key + '">' + label + '</label>').join('') +
    '<label>一次性付款金额（USD）<input name="amount" inputmode="decimal"></label></div></details></section></section>' +
    '<section id="am-json" hidden><label>任务 JSON<textarea name="json" spellcheck="false"></textarea></label></section>' +
    '<section id="am-excel" class="grid" hidden><label>工作簿<input name="excel" type="file" accept=".xlsx"></label>' +
    '<label>任务序号（从 1 开始）<input name="row" type="number" min="1" max="1000" value="1"></label>' +
    control('excel', ['front', '正面或护照（表格有附件时）', 'file']) +
    control('excel', ['back', '背面（表格有附件时）', 'file']) + '</section>' +
    '<div role="status">正在检查本机管理员权限…</div><div class="row">' +
    '<button type="button" id="am-export" disabled>导出发布文件</button><button type="submit" disabled>在当前环境运行</button>' +
    '</div></form>';
  document.body.append(dialog);
  return dialog;
}

async function encodeFile(file, maxBytes) {
  if (!file?.size || file.size > maxBytes) throw Error('文件为空或超过限制。');
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(Error('文件读取失败。'));
    reader.onload = () => resolve(reader.result.split(',')[1]);
    reader.readAsDataURL(file);
  });
}

async function formTask(data, environment) {
  const mode = data.get('mode');
  const params = { email: data.get('email'), cid: data.get('cid') };
  const task = { task_id: data.get('task_id'), environment, mode, params };
  if (mode === 'check') return task;
  const project = data.get('api_project');
  if (project) params.api_project = project;
  if (mode === 'api') {
    task.authorization = { actions: data.getAll('actions') };
    return task;
  }
  params.website_url = data.get('website_url');
  for (const [name, fields] of Object.entries({ billing, identity })) {
    const group = {};
    for (const [key, , type] of fields) {
      const value = data.get(name + '.' + key);
      if (type === 'file') {
        if (value?.size) group[key] = { mimeType: value.type, data: await encodeFile(value, 8 * 1024 * 1024) };
      } else if (value) {
        group[key] = type === 'choice' ? value === 'true' : value;
      }
    }
    params[name] = group;
  }
  const allowed = data.getAll('actions');
  task.authorization = { actions: allowed };
  if (allowed.includes('pay')) Object.assign(task.authorization, { amount: data.get('amount'), currency: 'USD' });
  return task;
}

export function runAdsDraft(workflow) {
  if (document.querySelector('#am-ads-editor')) return;
  const dialog = panel();
  const form = dialog.querySelector('form');
  const fields = form.elements;
  const status = dialog.querySelector('[role=status]');
  const submit = dialog.querySelector('[type=submit]');
  const save = dialog.querySelector('#am-export');
  let environment;
  let running = false;
  fields.task_id.value = crypto.randomUUID();
  // Resetting the task form must keep the selected workflow's review interval.
  fields.interval.defaultValue = workflow.drawflow.nodes.find(n => n.label === 'ads-review')?.data?.intervalSeconds || 15;
  fields.interval.value = fields.interval.defaultValue;
  fields.source.onchange = () => {
    dialog.querySelector('#am-input').hidden = fields.source.value !== 'form';
    dialog.querySelector('#am-json').hidden = fields.source.value !== 'json';
    dialog.querySelector('#am-excel').hidden = fields.source.value !== 'excel';
  };
  fields.mode.onchange = () => { dialog.querySelector('#am-extra').hidden = fields.mode.value === 'check'; };
  const port = chrome.runtime.connect({ name: 'ads-draft' });
  port.onMessage.addListener(reply => {
    if (reply.ready) {
      environment = reply.environment;
      status.textContent = '调试环境 ' + environment + '。资料和授权仅供本次任务使用。';
      submit.disabled = false;
      save.disabled = false;
    } else {
      status.textContent = reply.error || reply.message || '已完成。';
      if (reply.done || reply.error) {
        running = false;
        submit.disabled = false;
        if (reply.done) {
          form.reset();
          fields.task_id.value = crypto.randomUUID();
          fields.mode.onchange();
          fields.source.onchange();
        }
      }
    }
  });
  port.onDisconnect.addListener(() => {
    void chrome.runtime.lastError;
    status.textContent = '管理员调试会话未连接。请在已登录的客户端选择环境并打开编辑器。';
    submit.disabled = true;
    save.disabled = true;
    running = false;
  });
  const definition = () => {
    if (!fields.interval.reportValidity()) throw Error('请核对查询间隔。');
    return releaseGraph(workflow, Number(fields.interval.value));
  };
  save.onclick = () => {
    try {
      const blob = new Blob([JSON.stringify({ drawflow: definition() }, null, 2)], { type: 'application/json' });
      const link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = 'ads-onboarding.automa.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) { status.textContent = error.message; }
  };
  form.onsubmit = async event => {
    event.preventDefault();
    if (!environment || running) return;
    running = true;
    submit.disabled = true;
    try {
      const data = new FormData(form);
      const job = { graph: definition(), source: fields.source.value };
      if (job.source === 'form') job.task = await formTask(data, environment);
      if (job.source === 'json') job.json = data.get('json');
      if (job.source === 'excel') {
        job.excel = await encodeFile(data.get('excel'), 2 * 1024 * 1024);
        job.row = Number(data.get('row'));
        job.attachments = {};
        for (const side of ['front', 'back']) {
          const file = data.get('excel.' + side);
          if (file?.size) {
            job.attachments[side] = {
              name: file.name, mimeType: file.type, data: await encodeFile(file, 8 * 1024 * 1024),
            };
          }
        }
      }
      port.postMessage(job);
      status.textContent = '正在校验任务…';
    } catch (error) {
      status.textContent = error.message;
      submit.disabled = false;
      running = false;
    }
  };
  dialog.querySelector('#am-close').onclick = () => dialog.close();
  dialog.onclose = () => { port.disconnect(); dialog.remove(); };
  dialog.showModal();
}
