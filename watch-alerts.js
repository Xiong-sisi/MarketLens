(() => {
  const labels = {
    seal: '当日首次监测到封板', break: '炸板', rise: '涨幅越线',
    fall: '跌幅越线', announcement: '新增公告',
  };
  const endpoint = '/api/watch-alerts';
  const storageKey = 'watch-alerts-seen';
  const dialog = document.querySelector('#watch-alert-dialog');
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = '自选提醒';
  button.setAttribute('aria-haspopup', 'dialog');
  document.querySelector('#news-tab').after(button);
  const form = dialog.querySelector('form');
  const { code, kind, threshold } = form.elements;
  const submit = form.querySelector('[type=submit]');
  const status = dialog.querySelector('[role=status]');
  const rules = dialog.querySelector('#watch-alert-rules');
  const events = dialog.querySelector('#watch-alert-events');
  const read = dialog.querySelector('#watch-alert-read');
  let responseVersion = 0;
  let snapshot;
  let rendered;

  function refreshThreshold() {
    threshold.parentElement.hidden = !['rise', 'fall'].includes(kind.value);
    threshold.required = !threshold.parentElement.hidden;
    threshold.disabled = threshold.parentElement.hidden;
  }

  function render(data) {
    const seen = Number(localStorage.getItem(storageKey)) || 0;
    button.textContent = data.unread ? `自选提醒 (${data.unread})` : '自选提醒';
    if (!dialog.open) return;
    const signature = JSON.stringify([seen, data]);
    if (signature === rendered) return;
    rendered = signature;
    read.disabled = !data.unread;
    rules.replaceChildren();
    events.replaceChildren();
    for (const rule of data.rules) {
      const item = document.createElement('li');
      const value = rule.threshold === null ? '' : ` · ${rule.threshold}%`;
      item.textContent = `${rule.code} · ${labels[rule.kind]}${value} `;
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.textContent = '移除';
      remove.setAttribute('aria-label', `移除 ${rule.code} ${labels[rule.kind]}提醒`);
      remove.onclick = async () => {
        remove.disabled = true;
        await save({ code: rule.code, kind: rule.kind, remove: true });
        remove.disabled = false;
      };
      item.append(remove);
      rules.append(item);
    }
    for (const event of data.events) {
      const item = document.createElement('li');
      const title = document.createElement('strong');
      title.textContent = `${event.id > seen ? '未读 · ' : ''}${event.code} · ${labels[event.kind]}`;
      const stamp = event.time.slice(0, 19).replace('T', ' ');
      const detail = document.createElement('div');
      detail.textContent = `${stamp} · ${event.detail}`;
      item.append(title, detail);
      if (/^https?:\/\//i.test(event.url || '')) {
        const link = document.createElement('a');
        link.href = event.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = '查看公告原文';
        item.append(link);
      }
      events.append(item);
    }
    dialog.querySelector('#watch-alert-no-rules').hidden = Boolean(data.rules.length);
    dialog.querySelector('#watch-alert-no-events').hidden = Boolean(data.events.length);
  }

  async function request(url, options) {
    const response = await fetch(url, { cache: 'no-store', ...options });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error);
    return payload;
  }

  async function refresh() {
    const version = ++responseVersion;
    try {
      const seen = localStorage.getItem(storageKey) || '0';
      const data = await request(`${endpoint}?seen=${encodeURIComponent(seen)}`);
      if (version !== responseVersion) return;
      snapshot = data;
      render(data);
      if (status.dataset.connection === 'error') {
        status.textContent = '';
        delete status.dataset.connection;
      }
    } catch {
      if (version === responseVersion) {
        status.dataset.connection = 'error';
        status.textContent = '提醒服务暂时无法读取，稍后会自动重试。';
      }
    }
  }

  async function save(rule) {
    status.textContent = '';
    try {
      await request(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(rule),
      });
      delete status.dataset.connection;
      status.textContent = rule.remove ? '规则已移除。' : '规则已保存。';
      await refresh();
    } catch (error) {
      status.textContent = error.message || '规则未保存，请稍后重试。';
    }
  }

  button.onclick = () => {
    const selected = slots.filter(Boolean);
    code.replaceChildren(...selected.map(value =>
      new Option(last.quotes[value]?.name ? `${last.quotes[value].name} ${value}` : value, value)));
    code.disabled = submit.disabled = !selected.length;
    dialog.querySelector('#watch-alert-no-stocks').hidden = Boolean(selected.length);
    dialog.showModal();
    if (snapshot) render(snapshot);
    refresh();
  };
  dialog.querySelector('#watch-alert-close').onclick = () => dialog.close();
  kind.onchange = refreshThreshold;
  refreshThreshold();
  form.onsubmit = async event => {
    event.preventDefault();
    submit.disabled = true;
    await save({ code: code.value, kind: kind.value, threshold: threshold.valueAsNumber });
    submit.disabled = false;
  };
  read.onclick = () => {
    if (!snapshot?.events.length) return;
    const seen = Number(localStorage.getItem(storageKey)) || 0;
    localStorage.setItem(storageKey, String(Math.max(seen, snapshot.events[0].id)));
    refresh();
  };
  refresh();
  setInterval(refresh, 3000);
})();
