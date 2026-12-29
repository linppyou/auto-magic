const fields = [...document.querySelectorAll('input')];
const message = document.querySelector('output');
for (const field of fields) {
  for (const kind of ['input', 'change']) {
    field.addEventListener(kind, () => {
      field.dataset[kind] = 'true';
      const ready = fields.every(input => input.value.trim() !== '');
      message.dataset.ready = String(ready);
      message.textContent = ready ? '已填写 · 未提交' : '等待填写';
    });
  }
}
