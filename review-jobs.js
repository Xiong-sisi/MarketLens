(() => {
  const endpoint = '/api/reviews';
  const dialog = document.querySelector('#review-dialog');
  const form = dialog.querySelector('form');
  const submit = form.querySelector('[type=submit]');
  const message = dialog.querySelector('[role=status]');
  const history = dialog.querySelector('#review-history');
  const result = dialog.querySelector('#review-result');
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = '批量复盘';
  button.setAttribute('aria-haspopup', 'dialog');
  document.querySelector('#news-tab').after(button);
  const statuses = {
    queued: '排队中', started: '执行中', finished: '已完成',
    failed: '执行失败', stopped: '已停止', canceled: '已取消', scheduled: '等待重试',
  };
  let selected;
  let busy = false;
  let version = 0;
  let renderedHistory = '';
  let renderedJob = '';

  const formatter = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' });
  form.elements.until.value = formatter.format(new Date());
  form.elements.since.value = formatter.format(new Date(Date.now() - 6 * 86400000));

  async function request(url, options) {
    const response = await fetch(url, { cache: 'no-store', ...options });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    return data;
  }

  function renderHistory(jobs) {
    const signature = JSON.stringify(jobs);
    if (signature === renderedHistory) return;
    renderedHistory = signature;
    history.replaceChildren();
    if (!jobs.length) {
      const empty = document.createElement('li');
      empty.textContent = '还没有复盘任务。';
      history.append(empty);
    }
    for (const job of jobs) {
      const row = document.createElement('li');
      const action = document.createElement('button');
      action.type = 'button';
      action.textContent = `${job.topic} · ${job.since} 至 ${job.until}`;
      action.onclick = () => {
        selected = job.id;
        result.textContent = '正在读取任务…';
        renderedJob = '';
        refresh();
      };
      row.append(action, ` ${statuses[job.status] || job.status} · ${job.completed}/${job.total}`);
      history.append(row);
    }
  }

  function renderJob(job) {
    const signature = JSON.stringify(job);
    if (signature === renderedJob) return;
    renderedJob = signature;
    result.replaceChildren();
    const title = document.createElement('h3');
    title.textContent = `${job.topic} · ${statuses[job.status] || job.status} · ${job.completed}/${job.total}`;
    result.append(title);
    if (job.status === 'failed') {
      result.append('复盘失败。可检查本地资料库和任务进程日志后重新提交。');
    }
    for (const day of job.days || []) {
      const date = document.createElement('h4');
      date.textContent = day.date;
      result.append(date);
      if (!day.documents.length) {
        result.append('本地未检索到匹配证据。');
        continue;
      }
      const list = document.createElement('ul');
      for (const doc of day.documents) {
        const row = document.createElement('li');
        if (/^https?:\/\//i.test(doc.pdf_url || doc.url || '')) {
          const link = document.createElement('a');
          link.href = doc.pdf_url || doc.url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = doc.title;
          row.append(link);
        } else {
          row.textContent = doc.title;
        }
        row.append(` · ${doc.source}`);
        list.append(row);
      }
      result.append(list);
    }
  }

  async function refresh() {
    const current = ++version;
    try {
      const data = await request(endpoint);
      if (current !== version || !dialog.open) return;
      renderHistory(data.jobs);
      if (selected) {
        const job = await request(`${endpoint}/${selected}`);
        if (current !== version || !dialog.open) return;
        renderJob(job);
      }
      if (message.dataset.connectionError) {
        message.textContent = '';
        delete message.dataset.connectionError;
      }
    } catch (error) {
      if (current !== version || !dialog.open) return;
      message.dataset.connectionError = 'true';
      message.textContent = error.message || '暂时无法读取任务。';
    }
  }

  button.onclick = () => {
    dialog.showModal();
    refresh();
  };
  dialog.querySelector('#review-close').onclick = () => dialog.close();
  form.onsubmit = async event => {
    event.preventDefault();
    if (busy) return;
    busy = submit.disabled = true;
    try {
      const data = await request(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(Object.fromEntries(new FormData(form))),
      });
      selected = data.id;
      message.textContent = '任务已提交。';
      delete message.dataset.connectionError;
      await refresh();
    } catch (error) {
      message.textContent = error.message || '任务未提交。';
    } finally {
      busy = submit.disabled = false;
    }
  };
  setInterval(() => { if (dialog.open && !busy) refresh(); }, 2000);
})();
