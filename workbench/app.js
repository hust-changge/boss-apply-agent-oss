'use strict';

const byId = id => document.getElementById(id);
const browserName = () => model?.app?.browser || 'Safari';
const make = (tag, className, value) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
};
let page = 'settings';
let launchMode = 'auto';
let preferencesDirty = false;
let savingAll = false;
let batchListKey = '';
const phaseLabels = {
  idle: ['待开始', 'neutral'], collecting: ['正在采集', 'wait'], review: ['待核对', 'neutral'],
  generating: ['正在生成', 'wait'], selecting: ['正在筛选', 'wait'], paused: ['已暂停', 'wait'],
  sending: ['正在发送', 'wait'], done: ['本轮结束', 'good'], error: ['需要查看', 'error'],
  ended: ['已结束', 'neutral'],
};

let model = null;
let runId = null;
let pendingAction = '';
let preview = null;
let resumeDirty = false;
let realResumeDraft = null;
let aiDirty = false;
let profileDirty = false;
let testMessage = '';
const profileKeys = ['education', 'skills', 'projects', 'experience', 'highlights'];
const isDemo = () => model?.run?.mode === 'demo';
const aiActive = () => !isDemo() && Boolean(model?.ai?.enabled);
// A running service can serve the latest static files before its backend restarts.
const legacyService = () => Boolean(model?.app && !(model.app.version >= 14));
const flowRunning = () => ['collecting', 'selecting', 'generating', 'sending'].includes(model?.run?.phase);
const pipelineRunning = () => !isDemo() && flowRunning() && model.run.auto && model.run.pipeline && !model.run.search?.active;
const manualReady = () => !model?.run?.auto && ['review', 'done'].includes(model?.run?.phase);
const maxChars = () => Number(model?.app?.maxChars) || 130;
const hasProfile = () => Object.values(model?.resume?.profile || {}).some(Boolean);
const draftChanged = () => resumeDirty || profileDirty || aiDirty;
let previewRevision = 0;
let filtersLoaded = false;
let bossFiltersKey = '';
const BOSS_CATEGORIES = ['degree', 'salary', 'scale', 'stage', 'industry'];
const LOCAL_NUMBERS = ['graduation_year', 'max_days_per_week', 'available_months', 'min_salary_daily', 'min_salary_monthly_k', 'min_company_size'];
let deliveryHrefs = new Set();
let selected = new Set();
let greetings = new Map();
let candidatesKey = '';
let greetingsKey = '';
let activityKey = '';
let reloadCount = 0;
let appliedReload = 0;
let initialLoad = true;
let syncErrorShown = false;
let lastSync = 0;
const activity = [];

function showNotice(message, tone = 'good') {
  const notice = byId('notice');
  notice.hidden = !message;
  notice.dataset.tone = tone;
  notice.textContent = message || '';
}

function logAction(message) {
  if (!message) return;
  const stamp = new Intl.DateTimeFormat('zh-CN', {hour: '2-digit', minute: '2-digit', hour12: false}).format(new Date());
  activity.push(`${stamp} ${message}`);
  if (activity.length > 24) activity.shift();
}

function syncResume() {
  byId('resume-name').value = model?.resume?.name || model?.app?.defaultResumeName || '';
  byId('resume-text').value = model?.resume?.text || '';
  resumeDirty = false;
  for (const key of profileKeys) byId('profile-' + key).value = model?.resume?.profile?.[key] || '';
  profileDirty = false;
  resetSample();
}

async function call(path, body) {
  const init = body === undefined ? { cache: 'no-store' } : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Workbench-Token': model?.csrf || '' },
    body: JSON.stringify(body),
    cache: 'no-store',
  };
  const response = await fetch(`/api/${path}`, init);
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload || payload.ok === false) {
    throw new Error(payload?.error || payload?.message || '请求失败，请检查本地工作台是否仍在运行。');
  }
  return payload;
}

function chip(name, value, checked, type = 'checkbox', hint = '') {
  const label = make('label', 'city-chip');
  const box = make('input');
  box.type = type;
  box.name = name;
  box.value = value;
  box.checked = checked;
  label.append(box, make('span', '', value));
  if (hint) label.append(make('span', 'mode-hint', hint));
  return label;
}

function checkedValues(container) {
  return [...container.querySelectorAll('input:checked')].map(box => box.value);
}

function describeMode(spec, labels) {
  return Object.entries(spec || {}).filter(([, names]) => names?.length)
    .map(([cat, names]) => `${labels?.[cat] || cat}：${names.join('/')}`).join('；');
}

function renderBossFilters(filters, keepCurrent) {
  const key = JSON.stringify([filters.options, filters.verified]);
  if (key === bossFiltersKey) return;
  bossFiltersKey = key;
  const current = keepCurrent ? readBossCommon() : filters.common;
  byId('boss-filters').replaceChildren(...BOSS_CATEGORIES.filter(cat => (filters.options?.[cat] || []).length).map(cat => {
    const names = filters.options?.[cat] || [];
    const box = make('details', 'boss-category');
    box.dataset.category = cat;
    const picked = (current?.[cat] || []).filter(name => names.includes(name));
    box.open = cat !== 'industry' || picked.length > 0;
    const summary = make('summary', '', filters.labels?.[cat] || cat);
    summary.append(make('small', '', picked.length ? picked.join('、') : '不限'));
    const list = make('div', 'city-list');
    const single = cat === 'salary';
    if (single && names.length) list.append(chip(`boss-${cat}`, '不限', !picked.length, 'radio'));
    names.forEach(name => list.append(chip(`boss-${cat}`, name, picked.includes(name), single ? 'radio' : 'checkbox')));
    list.addEventListener('change', () => {
      const values = readBossCommon()[cat];
      summary.lastChild.textContent = values.length ? values.join('、') : '不限';
    });
    box.append(summary, list);
    return box;
  }));
}

function readBossCommon() {
  const out = {};
  for (const cat of BOSS_CATEGORIES) {
    const box = byId('boss-filters').querySelector(`[data-category="${cat}"]`);
    out[cat] = box ? checkedValues(box).filter(value => value !== '不限') : [];
  }
  return out;
}

function readFilters() {
  const local = {recruit_types: checkedValues(byId('recruit-types')),
    exclude_inactive_hr: byId('local-exclude_inactive_hr').checked,
    unknown_company_size: byId('local-unknown_company_size').value};
  for (const key of LOCAL_NUMBERS) {
    const raw = byId(`local-${key}`).value.trim();
    local[key] = raw === '' ? null : Number(raw);
  }
  return {modes: checkedValues(byId('modes')), common: readBossCommon(), local};
}

function renderFilterSource() {
  const filters = model?.app?.filters;
  if (!filters) return;
  if (filtersLoaded) renderBossFilters(filters, true);
  const badge = byId('filters-source');
  const loading = filters.status === 'loading';
  const failed = /^(error|blocked)/.test(filters.status || '');
  badge.textContent = loading ? '正在同步…' : failed ? '同步失败' : filters.verified ? `已校准 ${String(filters.fetchedAt || '').slice(5, 16)}` : '内置选项';
  badge.dataset.tone = loading ? 'wait' : failed ? 'error' : 'good';
  badge.title = failed ? filters.status : filters.verified ? '选项和编码已用 BOSS 网页校准' : `直接勾选即可；想用 BOSS 最新选项，可在 ${browserName()} 登录 BOSS 后点「可选：从 BOSS 校准」`;
}

function initFilters() {
  if (filtersLoaded || !model?.app) return;
  const cities = model.app.cities || [];
  if (cities.length) {
    const defaults = model.app.settings?.cities || [cities.includes('武汉') ? '武汉' : cities[0]];
    byId('cities').replaceChildren(...cities.map(city => chip('city', city, defaults.includes(city))));
  }
  const queries = Array.isArray(model.app.queries) ? model.app.queries : [];
  byId('keywords').value = queries.join('，');
  const auto = model.app.auto || {};
  const cap = Number(model.app.sendCap) || 120;
  byId('max-send').max = String(cap);
  byId('max-send-help').textContent = `每轮投递上限可填 1–${cap} 个岗位。进入发送流程后，跳过、待核验、已有消息和发送失败均计入上限。`;
  if (auto.max_send) byId('max-send').value = Math.min(auto.max_send, cap);
  const filters = model.app.filters || {};
  byId('modes').replaceChildren(...Object.entries(filters.modes || {}).map(([name, spec]) =>
    chip('mode', name, (filters.activeModes || []).includes(name), 'checkbox', describeMode(spec, filters.labels))));
  const allowed = filters.local?.recruit_types || filters.recruitTypes || [];
  byId('recruit-types').replaceChildren(...(filters.recruitTypes || []).map(type => chip('recruit', type, allowed.includes(type))));
  for (const key of LOCAL_NUMBERS) {
    const value = filters.local?.[key];
    byId(`local-${key}`).value = value === null || value === undefined || value === 0 ? '' : String(value);
  }
  byId('local-unknown_company_size').value = filters.local?.unknown_company_size || 'review';
  byId('local-exclude_inactive_hr').checked = filters.local?.exclude_inactive_hr === true;
  renderBossFilters(filters, false);
  Dashboard.loadPreferences(model.app.settings);
  filtersLoaded = true;
}

async function refresh() {
  const request = ++reloadCount;
  try {
    const next = await call('state');
    if (request < appliedReload) return;
    appliedReload = request;
    if (!next.ai || !next.app?.settings) {
      model = null;
      updateControls();
      showNotice('当前端口仍在运行旧版，请双击打开工作台.bat 启动新版。', 'error');
      return;
    }
    if (syncErrorShown && !pendingAction) showNotice('');
    syncErrorShown = false;
    const wasDemo = model?.run?.mode === 'demo';
    const isDemo = next.run?.mode === 'demo';
    const switchedToReview = next.run?.local_review && !model?.run?.local_review;
    const newPhase = next.run?.phase !== model?.run?.phase;
    const imageChanged = model?.image?.digest !== next.image?.digest;
    const changed = model && (model.app?.revision !== next.app?.revision || model.csrf !== next.csrf);
    if (!wasDemo && isDemo && resumeDirty) {
      realResumeDraft = {name: byId('resume-name').value, text: byId('resume-text').value};
    }
    const settingsChanged = model && JSON.stringify(model.app?.settings) !== JSON.stringify(next.app?.settings);
    model = next;
    lastSync = Date.now();
    if (settingsChanged && !preferencesDirty && !initialLoad) {
      filtersLoaded = false;
      bossFiltersKey = '';
      initFilters();
      byId('auto-image').checked = Boolean(model.image && model.app.settings.attachImage);
      byId('authorize').checked = false;
    }
    if (initialLoad || imageChanged || changed || runId !== (next.run?.id || null) || wasDemo !== isDemo || switchedToReview) {
      resetImageChoices();
    }
    if (changed) {
      if (!preferencesDirty && !initialLoad && !settingsChanged) {
        filtersLoaded = false;
        bossFiltersKey = '';
        initFilters();
      }
      invalidateDrafts();
      if (!aiDirty) syncAi();
      if (!resumeDirty && !profileDirty) syncResume();
    }
    if (wasDemo !== isDemo) {
      syncResume();
      if (!isDemo && realResumeDraft) {
        byId('resume-name').value = realResumeDraft.name;
        byId('resume-text').value = realResumeDraft.text;
        resumeDirty = true;
        realResumeDraft = null;
      }
    }
    const id = model.run?.id || null;
    if (runId !== id || wasDemo !== isDemo || switchedToReview || (newPhase && model.run?.phase === 'ended')) {
      runId = id;
      byId('authorize').checked = false;
      selected = new Set();
      greetings = new Map();
      deliveryHrefs = new Set();
      candidatesKey = '';
      greetingsKey = '';
      clearPreview();
    }
    if (newPhase && !manualReady()) clearPreview();
    if (initialLoad) {
      initFilters();
      syncAi();
      if (!resumeDirty && wasDemo === isDemo) syncResume();
      const target = location.hash.slice(1);
      page = Dashboard.validPage(target) ? target : model.run || (resumeAvailable() && model.app.settings?.saved) ? 'run' : 'settings';
      initialLoad = false;
    }
    render();
  } catch (error) {
    if (request < appliedReload || syncErrorShown || pendingAction) return;
    syncErrorShown = true;
    showNotice(error instanceof TypeError ? '暂时无法连接本地工作台。请检查终端中的工作台服务。' : error.message, 'error');
  }
}

async function perform(path, body, waiting, success, afterward) {
  if (!model?.csrf || pendingAction) return;
  pendingAction = path;
  showNotice(waiting, 'wait');
  updateControls();
  try {
    const response = await call(path, body);
    await refresh();
    if (afterward) afterward(response);
    if (success) logAction(success);
    showNotice(success || '');
    return response;
  } catch (error) {
    showNotice(error.message, 'error');
    if (path === 'ai/test') testMessage = error.message;
    byId('notice').scrollIntoView({block: 'nearest'});
  } finally {
    pendingAction = '';
    render();
  }
}

function go(target, focus = true) {
  if (!Dashboard.validPage(target)) return;
  if (page !== target && location.hash !== '#' + target) history.pushState(null, '', '#' + target);
  page = target;
  render(true);
  if (focus) {
    byId('stage-title').focus({preventScroll: true});
    window.scrollTo(0, 0);
  }
}

function resumeAvailable() {
  return Boolean(model?.resume?.text?.trim());
}

function allCandidates() {
  return Array.isArray(model?.run?.candidates) ? model.run.candidates : [];
}

function selectedCandidates() {
  return allCandidates().filter(candidate => selected.has(candidate.href));
}

function formatDetails(...entries) {
  return entries.flat().filter(value => typeof value === 'string' && value.trim()).join('  ·  ');
}

function recruiterActivity(job) {
  return job.hr_active ? '招聘者 ' + job.hr_active : '';
}

function appendImageStatus(node, job) {
  const text = {confirmed: '图片简历已确认发送', uncertain: '图片简历待核验，请先查看聊天记录', skipped: '图片简历未发送'};
  if (!Object.hasOwn(text, job.image_status)) return;
  const remark = make('p', 'image-remark', text[job.image_status]);
  remark.dataset.tone = job.image_status === 'confirmed' ? 'good' : 'wait';
  node.append(remark);
}

function statusTone(status) {
  const value = String(status || '').trim();
  if (/^(已发送|会话中已有全文|演示完成|SENT$|ALREADY_PRESENT$)/.test(value)) return 'good';
  if (/待核验|未确认|UNVERIFIED/i.test(value)) return 'wait';
  if (/失败|未发送|FAIL|STOP|超时/i.test(value)) return 'error';
  return 'neutral';
}

function normalizedStatus(candidate) {
  return String(candidate.status || '待选择');
}

function selectable(candidate) {
  return !['sent', 'uncertain', 'failed', 'existing', 'skipped'].includes(candidate.delivery_status) &&
    !['good', 'wait'].includes(statusTone(normalizedStatus(candidate)));
}

function deliveryStatus(candidate) {
  // Older local history can lack a machine-readable result.
  return candidate.delivery_status || ({
    '已发送': 'sent', '会话中已有全文': 'existing', '结果待核验': 'uncertain',
  })[candidate.status];
}

function resultTone(candidate) {
  const tones = {sent: 'good', existing: 'good', uncertain: 'wait', failed: 'error', skipped: 'neutral'};
  return tones[deliveryStatus(candidate)] || statusTone(normalizedStatus(candidate));
}

function jobLink(href) {
  try {
    const url = new URL(href, 'https://www.zhipin.com');
    return url.protocol === 'https:' && /(?:^|\.)zhipin\.com$/.test(url.hostname) && url.pathname.startsWith('/job_detail/') ? url.href : null;
  } catch {
    return null;
  }
}

function renderCandidates() {
  const list = byId('candidate-list');
  const candidates = allCandidates();
  const working = model?.run?.phase === 'collecting';
  const sending = !manualReady() || Boolean(pendingAction);
  const key = JSON.stringify([candidates, working, sending, model?.run?.mode]);
  if (key === candidatesKey) return;
  candidatesKey = key;
  if (!candidates.length) {
    const message = working ? '正在采集岗位和职位详情。可以在活动记录中查看进度。' : '还没有候选岗位。';
    list.replaceChildren(make('p', 'empty', message));
    return;
  }
  const open = new Set([...list.querySelectorAll('details[open]')].map(node => node.dataset.href));
  const demo = model.run.mode === 'demo';
  list.replaceChildren(...candidates.map(candidate => {
    const row = make('article', 'candidate');
    row.dataset.href = candidate.href;
    row.classList.toggle('is-picked', selected.has(candidate.href));
    const checkbox = make('input');
    checkbox.type = 'checkbox';
    checkbox.checked = selected.has(candidate.href);
    checkbox.disabled = sending || !selectable(candidate);
    checkbox.setAttribute('aria-label', `选择 ${candidate.company} ${candidate.title}`);
    checkbox.addEventListener('change', () => {
      if (checkbox.checked) selected.add(candidate.href);
      else selected.delete(candidate.href);
      row.classList.toggle('is-picked', checkbox.checked);
      clearPreview();
      updateControls();
      renderGreetings();
    });
    const content = make('div');
    content.append(make('h3', '', candidate.title),
      make('p', 'candidate-meta', formatDetails(candidate.company, candidate.loc, candidate.salary, candidate.size, recruiterActivity(candidate))));
    if (candidate.flags?.length) content.append(make('p', 'candidate-reason', formatDetails(candidate.flags)));
    const jd = make('details');
    jd.dataset.href = candidate.href;
    jd.open = open.has(candidate.href);
    jd.append(make('summary', '', '查看岗位详情'), make('div', 'candidate-jd', candidate.jd || '此岗位暂无 JD 正文。'));
    const href = !demo && jobLink(candidate.href);
    if (href) {
      const link = make('a', '', '查看 BOSS 直聘原帖');
      link.href = href;
      link.target = '_blank';
      link.rel = 'noreferrer';
      jd.append(link);
    }
    if (!selectable(candidate)) {
      const status = make('span', 'role-status', normalizedStatus(candidate));
      status.dataset.tone = resultTone(candidate);
      content.append(status);
      appendImageStatus(content, candidate);
    }
    if (candidate.ai_error) content.append(make('p', 'error-note', candidate.ai_error));
    else if (candidate.is_ai && candidate.greeting) content.append(make('p', 'candidate-meta', '已生成招呼语，可勾选后核对。'));
    content.append(jd);
    row.append(checkbox, content);
    return row;
  }));
}

function clearPreview() {
  previewRevision++;
  preview = null;
  byId('send-confirmation').checked = false;
  byId('preview-panel').hidden = true;
}

function greetingFor(candidate) {
  return greetings.get(candidate.href) ?? candidate.greeting ?? '';
}

function aiReady(candidate) {
  return !aiActive() || (candidate.is_ai && !candidate.ai_error && Boolean(candidate.greeting?.trim()));
}

async function generateBatch(candidates, force = false) {
  if (!aiActive() || pendingAction || !manualReady() || draftChanged() || !candidates.length) return;
  const hrefs = candidates.map(c => c.href);
  if (hrefs.some(href => greetings.has(href)) && !confirm('重新生成会覆盖手动修改的文案。确定继续吗？')) return;
  clearPreview();
  await perform('ai/generate-batch', {runId: model.run.id, hrefs, force}, '正在提交文案生成任务…', '已提交生成任务，只生成文案。', () => {
    hrefs.forEach(href => greetings.delete(href));
    greetingsKey = '';
  });
}

function renderGreetings() {
  const picked = selectedCandidates();
  const sending = !manualReady() || Boolean(pendingAction) || draftChanged();
  const key = JSON.stringify([picked, sending, aiActive()]);
  if (key === greetingsKey) return;
  greetingsKey = key;
  const list = byId('greeting-list');
  if (!picked.length) {
    list.replaceChildren(make('p', 'empty', '请先在岗位筛选中选中候选岗位。'));
    return;
  }
  list.replaceChildren(...picked.map(candidate => {
    const item = make('section', 'greeting-row');
    const name = make('h3', '', candidate.company);
    const meta = make('p', 'greeting-meta', formatDetails(candidate.title, candidate.loc, recruiterActivity(candidate)));
    const head = make('div', 'row-heading');
    const summary = make('div');
    summary.append(name, meta);
    head.append(summary);
    if (aiActive() && selectable(candidate)) {
      const rewrite = make('button', 'text-button', candidate.is_ai || candidate.ai_error ? '重新生成' : 'AI 生成');
      rewrite.type = 'button';
      rewrite.disabled = sending || !resumeAvailable();
      rewrite.addEventListener('click', () => generateBatch([candidate], true));
      head.append(rewrite);
    }
    item.append(head);
    if (aiActive() && candidate.ai_error) item.append(make('p', 'error-note', candidate.ai_error));
    const label = make('label', 'field');
    const caption = make('span', '', '招呼语');
    const input = make('textarea', 'greeting-text');
    input.rows = 3;
    input.value = greetingFor(candidate);
    input.disabled = sending || !selectable(candidate) || !aiReady(candidate);
    input.placeholder = candidate.ai_error ? '无法发送。请重新生成，或返回岗位筛选取消勾选。' : '生成后可修改文案';
    input.setAttribute('aria-label', `发给 ${candidate.company} 的招呼语`);
    const counter = make('span', 'length-count');
    const renderCounter = () => {
      const length = [...input.value.trim()].length;
      counter.textContent = `${length} / ${maxChars()} 字`;
      counter.dataset.tone = length > maxChars() ? 'error' : 'neutral';
    };
    renderCounter();
    input.addEventListener('input', () => {
      greetings.set(candidate.href, input.value);
      clearPreview();
      renderCounter();
      updateControls();
    });
    label.append(caption, input, counter);
    item.append(label);
    return item;
  }));
}

function renderPreview(response, imageDigest) {
  const items = Array.isArray(response.items) ? response.items : [];
  if ((response.imageDigest || '') !== (imageDigest || '') || (imageDigest && model?.image?.digest !== imageDigest)) {
    clearPreview();
    throw new Error('图片简历与预览不一致，请核对文件后重新预览。');
  }
  preview = { token: response.token, items, count: response.count ?? items.length, imageDigest };
  byId('send-confirmation').checked = false;
  byId('send-confirmation-text').textContent = imageDigest
    ? '我已核对收件公司、招呼语及图片简历，同意向这些招聘者发送图片。' : '我已核对本批收件公司和招呼语。';
  byId('preview-info').textContent = model.run.mode === 'demo'
    ? `本批有 ${preview.count} 条演示招呼语，仅更新本地演示状态。`
    : `本批有 ${preview.count} 条招呼语。` + (imageDigest ? `每条文字确认后将发送图片「${model.image.name}」。` : '仅发送文字。') +
      '开启新会话时，BOSS 直聘可能先发送账号的默认招呼语。';
  byId('preview-list').replaceChildren(...items.map((candidate, index) => {
    const row = make('li');
    row.append(make('h3', '', `${index + 1}. ${candidate.company}`),
      make('p', '', formatDetails(candidate.title, candidate.loc)),
      make('p', '', candidate.greeting));
    return row;
  }));
  byId('preview-panel').hidden = false;
  byId('preview-panel').scrollIntoView({ block: 'nearest' });
}

function renderDelivery() {
  const run = model?.run;
  const hasDelivery = deliveryHrefs.size || ['sending', 'done'].includes(run?.phase)
    || (run?.phase === 'error' && allCandidates().some(candidate => !/^(待选择|待发送)$/.test(normalizedStatus(candidate))));
  const panel = byId('delivery-panel');
  panel.hidden = !hasDelivery;
  if (!hasDelivery) return;
  const delivered = allCandidates().filter(candidate => deliveryHrefs.size
    ? deliveryHrefs.has(candidate.href) : !/^(待选择|待发送)$/.test(normalizedStatus(candidate)));
  byId('delivery-detail').textContent = run.phase === 'sending'
    ? '正在发送，下面的状态会自动更新。'
    : run.error || (run.mode === 'demo' ? '本轮演示状态已更新。' : '本批发送已结束，请核对结果。');
  byId('delivery-list').replaceChildren(...delivered.map(candidate => {
    const row = make('li');
    const status = make('span', 'role-status', normalizedStatus(candidate));
    status.dataset.tone = resultTone(candidate);
    const detail = make('div');
    detail.append(make('strong', '', candidate.company));
    appendImageStatus(detail, candidate);
    row.append(detail, status);
    return row;
  }));
}

function taskDescription(run) {
  if (run.phase === 'ended') return '任务已结束，采集和发送均已停止。';
  if (run.phase === 'error') return run.error || '处理遇到问题，请查看活动记录。';
  if (run.phase === 'paused') {
    if (run.blocked && !run.pauseKind) return '上次检测到疑似验证页面。可以先重新检查页面，检查不会启动投递。';
    return run.pauseReason || run.auto?.reason || run.manual?.reason || '任务已暂停，已获取的 JD 会保留。';
  }
  if (pipelineRunning()) {
    return `每读完一份 JD 就筛选一次。系统会为符合条件的岗位生成招呼语并依次发送。请保持 ${browserName()} 窗口打开。`;
  }
  if (run.phase === 'collecting') {
    if (run.action?.stage === 'titles') return '正在按职位名称和列表信息初筛本批岗位。';
    if (run.search?.active || run.action?.stage === 'collect') {
      if (!run.search) return '正在搜索岗位列表。列表采集完成后再读取岗位详情。';
      return run.auto
        ? '正在搜索本批岗位。读取 JD 后，会先投递符合条件的岗位，再按需补采。'
        : '正在搜索本批岗位。读取 JD 后可手动挑选岗位，或继续补采。';
    }
    return run.auto ? '正在读取本批 JD。符合条件的岗位会按本轮授权发送招呼语。'
      : '正在读取本批 JD。结束后可勾选岗位或继续补采。';
  }
  if (run.phase === 'selecting') return '正在按本轮条件筛选岗位，并为符合条件的岗位生成招呼语。';
  if (run.phase === 'generating') return '正在用已有 JD 生成招呼语，不会自动发送。';
  if (run.phase === 'sending') return isDemo() ? '正在模拟发送。' : `正在发送本批消息，请保持 ${browserName()} 窗口打开。`;
  if (run.phase === 'done') return run.canFetchMore ? '本批发送已结束，可核对结果或继续补采。'
    : '本轮处理已完成，请核对逐条结果。';
  if (run.error) return run.error;
  if (run.local_review) return '采集已停止。已切换为手动审核，不会自动发送。';
  if (run.canFetchMore && !allCandidates().some(selectable)) return '本批没有待审核的岗位，可以继续补采。';
  return allCandidates().length ? '本批筛选已完成。请挑选岗位，核对文案后再确认发送。' : '本批没有通过筛选的岗位。';
}

function taskHelp(run) {
  if (isDemo()) return '仅使用演示数据，不访问招聘网站。';
  if (run.phase === 'ended') {
    const pool = model.app.reusablePool;
    return pool && pool.id === run.id
      ? `点击「新建任务」可选择复用这 ${pool.pool} 个岗位和搜索进度。新任务需单独授权。`
      : '已保留本轮记录。要按下一轮设置采集岗位，请点击「新建任务」。';
  }
  const notes = [];
  if (draftChanged() && (run.canResume || run.canFetchMore)) notes.push('配置或简历有未保存的修改，请先保存或放弃更改。');
  if (run.canReviewExisting) notes.push(aiActive()
    ? '审核已有岗位会调用模型生成文案，可能产生费用，不会自动发送。'
    : '审核已有岗位会使用本地模板生成文案，不会自动发送。');
  if (run.canResume && run.search) notes.push('继续时保留已完成的搜索组、岗位详情和处理记录。');
  if (run.canFetchMore) notes.push(run.search?.done < run.search?.total
    ? '点击「再采一批」可继续读取 JD 或搜索下一批岗位。已选岗位和编辑内容会保留。'
    : '补采会保留已勾选的岗位和编辑过的文案。');
  if (run.local_review && run.blocked) notes.push('联系招聘方前，请先在 BOSS 直聘完成验证。');
  if (run.auto && !run.canResume && run.phase !== 'done') {
    notes.push(attachmentNote(run));
  }
  return notes.join('\n');
}

function attachmentNote(run) {
  const digest = remainingImageDigest(run);
  if (!digest) return '仅发送文字招呼语。';
  return digest === model.image?.digest ? `文字发送成功后另发图片简历「${model.image.name}」。` : '原图片已变化，无法继续投递。';
}

function renderProgress() {
  const run = model?.run;
  const auto = run?.auto;
  byId('results-panel').hidden = !run || Boolean(auto) || (!manualReady() && run.phase !== 'generating');
  byId('manual-send').hidden = !run || Boolean(auto) || (!selected.size && !deliveryHrefs.size && run?.phase !== 'sending');
  byId('batch-panel').hidden = !auto || !allCandidates().length;
  byId('auto-panel').hidden = !run;
  byId('results-actions').hidden = !run;
  byId('results-more').hidden = !run?.canFetchMore;
  Dashboard.progress(run);
  if (!run) return;
  byId('run-heading').textContent = run.phase === 'ended' ? '本轮结果' : auto
    ? (isDemo() ? '演示任务' : '自动投递') : run.local_review ? '已有岗位审核' : '手动投递';
  const [label, tone] = phaseLabels[run.phase] || phaseLabels.idle;
  byId('auto-stage').textContent = pipelineRunning() ? '自动投递中' : label;
  byId('auto-stage').dataset.tone = tone;
  byId('run-note').dataset.tone = run.phase === 'paused' ? 'wait' : run.error ? 'error' : 'neutral';
  byId('auto-detail').textContent = taskDescription(run);
  byId('run-help').textContent = taskHelp(run);
  const counts = run.counts || {};
  byId('delivery-totals').hidden = isDemo();
  byId('existing-count').hidden = !counts.existing;
  byId('skipped-count').hidden = !counts.skipped;
  for (const key of ['failed', 'existing', 'skipped']) byId(key + '-total').textContent = String(counts[key] ?? 0);
  const sources = [`来自列表 ${counts.list ?? 0} 条`, `复用缓存 ${counts.cache ?? 0} 条`];
  if (counts.missed) sources.push(`未读到详情 ${counts.missed} 条`);
  if (Number.isFinite(counts.remaining) && !run.local_review && run.phase !== 'ended') sources.push(`可补采 JD ${counts.remaining} 条`);
  byId('jd-sources').textContent = isDemo() || (!counts.details && !counts.remaining && !counts.missed) ? '' : sources.join('  ·  ');
  byId('auto-pause').hidden = !run.canPause;
  byId('recheck-page').hidden = isDemo() || !run.canResume || !(run.blocked || run.pauseKind === 'login');
  byId('auto-resume').hidden = !run.canResume;
  byId('auto-resume').textContent = isDemo() ? '继续演示' : auto ? '继续自动投递' : '继续采集';
  const policy = byId('resume-policy');
  policy.hidden = !auto || !run.canResume || isDemo() || legacyService();
  policy.textContent = policy.hidden ? '' :
    `点击「继续自动投递」将直接联系符合条件的招聘方，本轮累计上限 ${auto.settings.max_send} 个岗位。${attachmentNote(run)}`;
  byId('review-existing').hidden = !run.canReviewExisting;
  byId('end-run').hidden = !run.canEnd;
  byId('fetch-more').hidden = !run.canFetchMore;
  byId('choose-jobs').hidden = !manualReady() || !allCandidates().some(selectable);
  byId('choose-jobs').textContent = selected.size ? '调整已选岗位' : '去挑选岗位';
  byId('auto-list').hidden = !auto;
  if (!auto) return;
  const listKey = JSON.stringify(allCandidates());
  if (batchListKey === listKey) return;
  batchListKey = listKey;
  byId('batch-count').textContent = allCandidates().length + ' 条';
  const candidates = allCandidates();
  const rank = c => (/待发送|已发送|演示完成|会话中|待核验/.test(normalizedStatus(c)) ? 0 : /待筛选/.test(normalizedStatus(c)) ? 1 : 2);
  const rows = [...candidates].sort((a, b) => rank(a) - rank(b));
  byId('auto-list').replaceChildren(...rows.map(candidate => {
    const row = make('li');
    const head = make('div', 'auto-row-head');
    const status = make('span', 'role-status', normalizedStatus(candidate));
    status.dataset.tone = resultTone(candidate);
    head.append(make('strong', '', `${candidate.company} · ${candidate.title}`), status);
    row.append(head, make('p', 'auto-meta', formatDetails(candidate.loc, candidate.salary, candidate.size, recruiterActivity(candidate))));
    appendImageStatus(row, candidate);
    if (candidate.ai_error) row.append(make('p', 'error-note', candidate.ai_error));
    if (rank(candidate) === 0 && candidate.greeting) row.append(make('p', 'auto-greeting', candidate.greeting));
    return row;
  }));
}

function renderActivity() {
  const logs = Array.isArray(model?.run?.logs) ? model.run.logs : [];
  const events = logs.filter(line => !/\b(?:JOB_RESULT|OPEN_CHECKPOINT|OPEN_CANCELLED|JD_SAVED|DONE sent_now)\b|^(?:appended \d+ ->|MAX_GROUPS reached|DONE pool=)/.test(line));
  const recent = events.slice(-10).reverse().map(line => line.replace(/^JD_MISS \[\d+\/\d+\] /, '').replace(
    /^\[(\d+)\] (.*?) · p\d+: cards=\d+ new=(\d+) pool=(\d+)$/, '第 $1 组 · $2，新增 $3 个，累计 $4 个岗位。'));
  const items = [...recent, ...activity.slice(-4).reverse()];
  if (!items.length) items.push(model?.session?.connected ? '账号已连接，等待启动任务。' : '工作台已打开，等待连接账号。');
  const key = JSON.stringify(items);
  if (key === activityKey) return;
  activityKey = key;
  byId('activity').replaceChildren(...items.map(item => {
    const row = make('li');
    row.append(make('span', 'timeline-dot'), make('p', '', String(item)));
    return row;
  }));
}

function readQueries() {
  return [...new Set(byId('keywords').value.split(/[\n,，;；]+/).map(part => part.trim()).filter(Boolean))];
}

function readCities() {
  return [...byId('cities').querySelectorAll('input:checked')].map(box => box.value);
}

// Presets are local suggestions, never a reason to replace a saved model or change credentials.
const modelPresets = [
  {host: 'api.deepseek.com', name: 'DeepSeek', ids: ['deepseek-flash', 'deepseek-v4-pro']},
  {host: 'api.openai.com', name: 'OpenAI', ids: ['gpt-5.4-mini', 'gpt-5.4', 'gpt-5.5']},
];

function populateModels(selected) {
  const select = byId('ai-model');
  let host = '';
  try { host = new URL(byId('ai-url').value.trim()).hostname; } catch { /* URL may still be incomplete. */ }
  const provider = modelPresets.find(p => p.host === host);
  const groups = provider ? [provider] : modelPresets;
  const known = new Set(groups.flatMap(p => p.ids));
  const options = [];
  for (const id of [model.ai.model, selected]) {
    if (id && !known.has(id)) {
      options.push(new Option(id + (id === model.ai.model ? '（已保存）' : '（当前选择）'), id));
      known.add(id);
    }
  }
  for (const group of groups) {
    const box = document.createElement('optgroup');
    box.label = group.name;
    for (const id of group.ids) box.append(new Option(id, id));
    options.push(box);
  }
  select.replaceChildren(...options, new Option('自定义模型…', ''));
  select.value = selected;
}

function syncAi() {
  const cfg = model.ai;
  byId('ai-enabled').checked = cfg.enabled;
  byId('ai-url').value = cfg.base_url || '';
  populateModels(cfg.model || '');
  byId('ai-model-custom').value = '';
  byId('ai-protocol').value = cfg.protocol || 'auto';
  byId('ai-key').value = '';
  byId('ai-key').type = 'password';
  byId('ai-key').placeholder = cfg.has_key ? '已保存，留空保持不变' : '输入密钥';
  byId('reveal-key').textContent = '显示';
  byId('reveal-key').setAttribute('aria-pressed', 'false');
  byId('clear-key').checked = false;
  byId('clear-key-label').hidden = !cfg.has_key;
  byId('ai-target').max = String(maxChars());
  byId('ai-target').previousElementSibling.textContent = '目标字数（40–' + maxChars() + '）';
  byId('ai-target').value = cfg.target_chars || Math.min(100, maxChars());
  byId('ai-prompt').value = cfg.prompt || '';
  byId('webhook-enabled').checked = cfg.webhook_enabled;
  byId('webhook-url').value = '';
  byId('webhook-url').placeholder = cfg.has_webhook ? '已保存，留空保持不变' : '填写企业微信群机器人地址';
  byId('clear-webhook').checked = false;
  byId('clear-webhook-label').hidden = !cfg.has_webhook;
  aiDirty = false;
  testMessage = '';
}

function updateSettings(disabled) {
  const cfg = model?.ai;
  const enabled = byId('ai-enabled').checked;
  const urlChanged = cfg?.base_url && byId('ai-url').value.trim().replace(/\/+$/, '') !== cfg.base_url.replace(/\/+$/, '');
  const sameKey = cfg?.has_key && !byId('clear-key').checked && !urlChanged;
  const webhook = byId('webhook-enabled').checked;
  const demo = isDemo();
  for (const input of byId('ai-form').elements) input.disabled = disabled;
  byId('ai-key').disabled = disabled || byId('clear-key').checked;
  byId('reveal-key').disabled = byId('ai-key').disabled || !byId('ai-key').value;
  byId('ai-url').required = true;
  const custom = !byId('ai-model').value;
  const customName = byId('ai-model-custom');
  customName.hidden = !custom;
  customName.disabled = disabled || !custom;
  customName.required = custom;
  byId('ai-model-help').textContent = demo ? '演示模式不修改模型。'
    : flowRunning() || model?.run?.canEnd ? '本轮任务结束后可切换模型。'
    : custom ? '请填写完整的模型 ID，不能包含空格。'
    : '预设按接口地址显示，实际可用模型以服务商为准。';
  byId('ai-key').required = enabled && !sameKey;
  byId('key-help').textContent = urlChanged && cfg.has_key
    ? '地址已变化，请输入新密钥或清除旧密钥并关闭 AI。' : '密钥保存在本机，不回显旧密钥。请勿分享配置文件。';
  byId('webhook-settings').hidden = !webhook && !cfg?.has_webhook;
  byId('webhook-url').disabled = disabled || byId('clear-webhook').checked;
  byId('webhook-url').required = webhook && !cfg?.has_webhook;
  byId('ai-test').disabled = disabled || aiDirty || !cfg?.has_key || demo;
  byId('ai-save').disabled = disabled || !aiDirty;
  byId('discard-ai').hidden = !aiDirty;
  byId('discard-resume').hidden = !resumeDirty;
  byId('discard-resume').disabled = disabled;
  byId('discard-profile').hidden = !profileDirty;
  byId('discard-profile').disabled = disabled;
  byId('ai-status').textContent = pendingAction === 'ai/test' ? '正在测试模型连接…'
    : aiDirty ? '先保存配置，再测试连接。' : testMessage || (demo ? '演示模式不调用模型。'
      : cfg?.has_key ? '密钥已配置。测试连接会调用模型。' : '尚未配置密钥');
  byId('ai-badge').textContent = demo ? '演示' : aiActive() ? 'AI 开启' : '本地模板';
  byId('ai-badge').dataset.tone = aiActive() ? 'good' : 'neutral';
  byId('summary-model').textContent = cfg?.model || '未配置';
  byId('summary-resume').textContent = model?.resume?.name || '未保存';
  byId('summary-profile').textContent = hasProfile() ? '已提取' : '未提取';
  byId('extract-label').hidden = !aiActive();
  byId('auto-extract').disabled = disabled;
  const lockedSource = imageLocked() && Boolean(model?.image?.source);
  byId('resume-help').textContent = demo ? '演示仅使用临时资料，退出后恢复真实简历。'
    : lockedSource ? '本轮已确认使用此简历生成的图片，结束任务后可更换简历。'
    : '选择 PDF 后将自动保存到本机。纯文字也可以直接粘贴。上传不会向招聘方发送附件。';
  byId('resume-name').disabled = disabled || lockedSource;
  byId('resume-text').disabled = disabled || lockedSource;
  byId('delete-resume').hidden = (!resumeAvailable() && !model?.resume?.error) || demo;
  byId('delete-resume').disabled = disabled || imageLocked();
  const preparing = pendingAction === 'resume/parse';
  const blocker = demo ? '演示模式不调用模型。' : aiDirty ? '请先保存 AI 配置。' : !aiActive() ? '请先启用 AI 并保存配置。'
    : resumeDirty || !resumeAvailable() ? '请先保存简历。' : '';
  byId('profile-fields').hidden = !hasProfile();
  byId('profile-status').textContent = preparing ? '正在提取个人档案…' : blocker || (hasProfile()
    ? '请核对档案内容。仅保留简历中真实存在的经历。' : '可让 AI 从简历原文提取技能和经历。');
  byId('profile-dirty').textContent = profileDirty ? '更改尚未保存' : '已保存在本机';
  byId('parse-resume').textContent = hasProfile() ? '重新提取' : 'AI 提取档案';
  byId('parse-resume').disabled = disabled || Boolean(blocker);
  for (const key of profileKeys) byId('profile-' + key).disabled = disabled || resumeDirty;
  byId('save-profile').disabled = disabled || !profileDirty || resumeDirty;
  for (const input of byId('sample-form').elements) input.disabled = pendingAction === 'ai/generate';
  byId('sample-status').textContent = pendingAction === 'ai/generate' ? '正在分析 JD 并撰写招呼语…'
    : blocker || (profileDirty ? '请先保存个人档案。' : '生成文案会调用模型。');
  byId('sample-generate').disabled = disabled || profileDirty || Boolean(blocker);
}

function resetImageChoices() {
  const preferences = model.app.settings;
  byId('auto-image').checked = Boolean(model.image && preferences.attachImage);
  byId('manual-image').checked = Boolean(model.image && (model.run?.settings?.attachImage ?? preferences.attachImage));
  // An existing text-only run never inherits the next run's attachment preference.
  byId('resume-image').checked = Boolean(model.run?.auto?.imageDigest);
  if (byId('image-viewer').open) byId('image-viewer').close();
  byId('authorize').checked = false;
  clearPreview();
}

function canAddImage(run) {
  return Boolean(run?.canResume && run.mode === 'live' && run.auto && !run.auto.imageDigest &&
    ['collect', 'select'].includes(run.auto.stage));
}

function remainingImageDigest(run) {
  return run?.auto?.imageDigest || (canAddImage(run) ? imageChoice('resume').imageDigest : null);
}

function imageChoice(mode) {
  if (isDemo() || !model?.app?.imageSupported || !byId(mode + '-image').checked) return {};
  return model?.image?.digest ? {imageDigest: model.image.digest} : {};
}

function imageLocked() {
  const run = model?.run;
  return Boolean(run?.auto?.imageDigest) && !['done', 'ended'].includes(run.phase);
}

function updateImageSettings(busy, suspended) {
  const supported = Boolean(model?.app?.imageSupported && !isDemo());
  const image = model?.image;
  const active = Boolean(supported && image?.digest);
  const locked = imageLocked();
  byId('image-panel').hidden = !supported;
  byId('generate-image').disabled = busy || locked || !supported || !resumeAvailable() || resumeDirty;
  byId('generate-image').textContent = pendingAction === 'resume/image/generate' ? '正在生成…'
    : image?.source ? '重新生成图片' : '从简历生成图片';
  for (const button of document.querySelectorAll('[data-preview-image]')) {
    button.hidden = !active;
    button.disabled = !active || Boolean(pendingAction);
  }
  byId('image-file').disabled = busy || locked || !supported;
  byId('delete-image').disabled = busy || locked || !active;
  byId('delete-image').hidden = !active;
  byId('image-badge').textContent = !active ? '暂无图片' : image.source === 'pdf' ? 'PDF 原版'
    : image.source === 'text' ? '正文排版' : '手动上传';
  byId('image-badge').dataset.tone = active ? 'good' : 'neutral';
  byId('image-prompt').textContent = active ? '更换图片简历' : '选择图片简历';
  const info = active ? `${image.name} · ${Math.ceil(image.size / 1024)} KB` : '';
  byId('image-status').textContent = locked ? info + '　当前自动投递已选此图片，结束任务后才能更改。'
    : resumeDirty ? '请先保存简历正文，再生成图片。'
    : active ? info + '　图片会包含所有可见的个人信息，请在发送前核对。'
    : '支持 PDF、TXT、Markdown 和粘贴的简历正文。也可以手动上传图片。';
  const run = model?.run;
  byId('resume-image-choice').hidden = !supported || !run?.canResume || !(locked || canAddImage(run));
  const remaining = byId('resume-image');
  remaining.disabled = busy || !active || !canAddImage(run);
  if (locked) remaining.checked = true;
  byId('resume-image-name').textContent = active ? `「${image.name}」` : '';
  byId('resume-image-setup').hidden = active || locked;
  byId('resume-image-tip').textContent = locked ? '本轮已确认使用此图片，不能中途更换。'
    : !active ? '可先在「统一设置」生成图片，再回来继续。'
    : remaining.checked ? '已处理岗位不补发。请在继续前预览图片，确认其中的联系方式可以公开。'
    : '继续后仅发送文字。';
  for (const mode of ['manual', 'auto']) {
    const manual = mode === 'manual';
    const enabled = active && (manual ? manualReady() : !suspended);
    const box = byId(mode + '-image');
    byId(mode + '-image-choice').hidden = !supported || (manual && !manualReady());
    box.disabled = busy || !enabled;
    byId(mode + '-image-name').textContent = active ? `「${image.name}」` : '';
    byId(mode + '-image-tip').textContent = !active ? '如需发送，请先在「统一设置」生成或上传图片。'
      : box.checked ? '图片会原样发给招聘方，包含图片中的所有个人信息。' : '本次仅发送文字，上传的 PDF 不会发送。';
  }
}

function updateControls() {
  const run = model?.run;
  const demo = run?.mode === 'demo';
  const flowBusy = flowRunning();
  const suspended = Boolean(run?.canEnd || run?.phase === 'paused');
  const busy = !model?.csrf || Boolean(pendingAction);
  updateSettings(busy || flowBusy || suspended);
  updateImageSettings(busy || flowBusy, suspended);
  document.querySelectorAll('.reply-toggle button').forEach(button => { button.disabled = busy || demo; });
  if (demo) for (const element of byId('ai-form').elements) element.disabled = true;
  const picked = selectedCandidates();
  const draftable = picked.filter(selectable);
  const remainingCap = run?.remainingCap ?? model?.app?.sendCap ?? 120;
  const overLimit = draftable.length > remainingCap;
  const canPreview = manualReady() && !overLimit && resumeAvailable() && draftable.length > 0 && draftable.every(c => {
    const size = [...greetingFor(c).trim()].length;
    return aiReady(c) && size > 0 && size <= maxChars();
  });
  byId('open-boss').disabled = busy || flowBusy;
  byId('check-login').disabled = busy || flowBusy;
  byId('demo-button').disabled = busy || flowBusy || (!demo && suspended) || aiDirty || profileDirty;
  const fixedResume = suspended || (imageLocked() && Boolean(model?.image?.source));
  if (suspended) byId('delete-resume').disabled = true;
  byId('resume-file').disabled = busy || flowBusy || aiDirty || fixedResume;
  byId('save-resume').disabled = busy || flowBusy || aiDirty || fixedResume || !resumeDirty || !byId('resume-text').value.trim();
  byId('collect-button').disabled = busy || demo || flowBusy || suspended || draftChanged() || !model?.session?.connected || !resumeAvailable() || !readCities().length || !readQueries().length;
  byId('authorize').disabled = busy || flowBusy || suspended || legacyService();
  const content = imageChoice('auto').imageDigest ? '招呼语及图片简历' : '文字招呼语';
  byId('authorize-copy').textContent = demo ? '我确认仅使用虚拟岗位演示，不联系招聘方。'
    : `我授权向符合筛选条件的岗位直接发送${content}。本轮最多处理 ${byId('max-send').value} 个岗位，启动后连续投递，无需再次确认。`;
  byId('auto-button').disabled = busy || legacyService() || flowBusy || suspended || draftChanged() || !byId('authorize').checked
    || (!demo && (!model?.session?.connected || !resumeAvailable() || !readCities().length || !readQueries().length));
  byId('auto-button').textContent = demo ? '用演示岗位体验自动投递' : '开始自动投递';
  byId('auto-pause').disabled = busy || !run?.canPause;
  byId('recheck-page').disabled = busy || !run?.canResume;
  byId('refresh-filters').disabled = busy || demo || flowBusy || !model?.session?.connected || model?.app?.filters?.status === 'loading';
  byId('auto-resume').disabled = busy || draftChanged() || !run?.canResume || Boolean(run?.auto && legacyService()) ||
    Boolean(run?.auto?.imageDigest && run.auto.imageDigest !== model?.image?.digest);
  byId('review-existing').disabled = busy || draftChanged() || !run?.canReviewExisting;
  byId('end-run').disabled = busy || !run?.canEnd;
  for (const id of ['fetch-more', 'results-more']) byId(id).disabled = busy || draftChanged() || !run?.canFetchMore;
  byId('llm-status').textContent = demo ? '演示仅用本地模板和虚拟岗位，不联系招聘方。'
    : aiActive() ? '使用 ' + model.ai.model + ' 根据简历和 JD 撰写招呼语。文案生成失败时不会自动发送。'
    : 'AI 已关闭，使用本地模板写招呼语。';
  byId('manual-send').hidden = !run || Boolean(run.auto) || (!selected.size && !deliveryHrefs.size && run.phase !== 'sending');
  byId('screen-next').disabled = busy || !draftable.length || !manualReady();
  byId('results-review').hidden = !draftable.length || !manualReady();
  byId('results-review').disabled = byId('screen-next').disabled;
  const remaining = draftable.filter(c => !aiReady(c)).length;
  const generating = run?.phase === 'generating';
  byId('batch-generate').hidden = !aiActive() || !draftable.length;
  byId('batch-generate').disabled = busy || !manualReady() || draftChanged() || overLimit || !remaining || !resumeAvailable();
  byId('batch-generate').textContent = generating ? '生成中…' : remaining ? '批量生成 ' + remaining + ' 条' : '已全部生成';
  byId('batch-detail').textContent = overLimit ? '本轮还可确认 ' + remainingCap + ' 个岗位，请调整选择。'
    : !resumeAvailable() ? '请先保存一份简历。' : draftChanged() ? '配置或简历有修改，请先保存。'
    : remaining ? '请为选中岗位生成招呼语。生成失败时可重新生成，或取消勾选后再预览。'
    : '逐条检查公司和内容。确认后才会发送这批招呼语。';
  byId('preview-button').disabled = busy || !canPreview || draftChanged();
  byId('send-button').disabled = busy || !canPreview || draftChanged() || !preview?.token || !preview.count ||
    preview.imageDigest !== imageChoice('manual').imageDigest || !byId('send-confirmation').checked;
  byId('send-button').textContent = preview?.count
    ? `${demo ? '模拟发送' : '确认发送'} ${preview.count} 条${preview.imageDigest ? '并附图片' : ''}` : '确认发送';
  byId('collect-help').textContent = suspended ? '本次任务已暂停，请在本轮进度中处理。'
    : demo ? '演示岗位已载入，请直接在下方勾选。' : run?.phase === 'collecting' ? '正在采集岗位和 JD。'
    : run?.phase === 'sending' ? '请等待当前发送结束。'
    : draftChanged() ? '请先保存配置或简历更改。'
    : !model?.session?.connected ? `先在 ${browserName()} 登录并检查连接。`
    : !resumeAvailable() ? '先保存一份简历。' : launchMode === 'auto' ? 'BOSS 可能先发送默认招呼语。'
    : `岗位采集会在 ${browserName()} 中运行。`;
  byId('resume-status').textContent = model?.resume?.error || (aiDirty ? '请先保存 AI 配置。' : pendingAction === 'resume' ? '正在读取简历…' : resumeDirty ? '有待保存的变更' : resumeAvailable() ? '简历已保存' : '等待保存');
  byId('selected-count').textContent = `已选 ${draftable.length}`;
  Dashboard.controls(busy, flowBusy, suspended);
}

function render(forceAnalytics = false) {
  document.querySelectorAll('.browser-name').forEach(node => { node.textContent = browserName(); });
  const run = model?.run;
  const demo = run?.mode === 'demo';
  const connected = Boolean(model?.session?.connected);
  Dashboard.navigation();
  byId('legacy-service').hidden = !legacyService();
  byId('mode-badge').hidden = !demo;
  byId('demo-button').firstChild.textContent = demo ? '退出演示 ' : '体验演示 ';
  byId('connection-status').dataset.tone = connected ? 'good' : 'neutral';
  byId('connection-label').textContent = connected ? `${browserName()} 已登录` : demo ? '正在体验演示' : '等待连接';
  byId('connection-detail').textContent = demo ? `演示使用虚拟岗位。要开始真实投递，请打开 ${browserName()} 登录 BOSS。`
    : model?.session?.detail || `登录后，工作台会读取 ${browserName()} 的会话状态。`;
  byId('result-detail').textContent = run && !manualReady() ? '当前结果仅供查看，请在上方管理任务。'
    : allCandidates().length ? '展开 JD 核对要求，勾选要发送招呼的岗位。' : '采集后可以查看岗位详情和完整 JD。';
  if (page === 'run') {
    if (!run?.auto) {
      renderCandidates();
      renderGreetings();
      renderDelivery();
    }
    renderProgress();
    renderActivity();
  }
  if (page === 'analytics' && model) window.renderAnalytics(model, forceAnalytics);
  else window.stopReplyWatch?.();
  renderFilterSource();
  updateControls();
}

document.querySelectorAll('[data-page]').forEach(node => node.addEventListener('click', () => go(node.dataset.page)));
window.addEventListener('popstate', () => go(Dashboard.validPage(location.hash.slice(1)) ? location.hash.slice(1) : 'run'));
for (const id of ['screen-next', 'results-review']) byId(id).addEventListener('click', () => {
  byId('manual-send').scrollIntoView({block: 'start'});
});
for (const id of ['choose-jobs', 'back-results']) byId(id).addEventListener('click', () => {
  byId('results-panel').focus({preventScroll: true});
  byId('results-panel').scrollIntoView({block: 'start'});
});
byId('open-boss').addEventListener('click', () => perform('open-boss', {}, `正在打开 ${browserName()}…`, `已请求在 ${browserName()} 打开 BOSS 直聘。`));
byId('check-login').addEventListener('click', () => perform('check-login', {}, `正在检查 ${browserName()}…`, '', () => {
  logAction(model.session?.connected ? `${browserName()} 登录已通过检查。` : `已检查 ${browserName()} 登录状态。`);
}));
byId('recheck-page').addEventListener('click', async () => {
  if (!model?.run?.id) return;
  if (await perform('check-login', {runId: model.run.id}, '正在检查登录和验证页面…', '')) {
    logAction(model.session.detail);
    if (!model.session.connected) showNotice(model.session.detail, 'wait');
  }
});
byId('demo-button').addEventListener('click', () => {
  if (isDemo()) perform('leave-demo', {}, '正在退出演示…', '已恢复本机简历。', () => go('settings'));
  else if (confirmChange()) perform('demo', {}, '正在载入演示岗位…', '已载入演示岗位。', () => go('run'));
});
byId('batch-generate').addEventListener('click', () =>
  generateBatch(selectedCandidates().filter(c => selectable(c) && !aiReady(c))));

function invalidateDrafts() {
  greetings.clear();
  greetingsKey = '';
  clearPreview();
  resetSample();
  byId('authorize').checked = false;
}

function confirmChange() {
  const msgs = [];
  if (greetings.size) msgs.push('更改后需要重新生成文案，手动编辑的招呼语将丢失。');
  return !msgs.length || confirm(msgs.join('\n') + '\n是否继续？');
}

byId('discard-ai').addEventListener('click', () => { syncAi(); render(); });
byId('discard-resume').addEventListener('click', () => {
  byId('resume-name').value = model.resume.name || '';
  byId('resume-text').value = model.resume.text || '';
  resumeDirty = false;
  render();
});
byId('discard-profile').addEventListener('click', () => {
  for (const key of profileKeys) byId('profile-' + key).value = model.resume.profile?.[key] || '';
  profileDirty = false;
  render();
});
byId('reveal-key').addEventListener('click', event => {
  const key = byId('ai-key');
  const reveal = key.type === 'password';
  key.type = reveal ? 'text' : 'password';
  event.currentTarget.textContent = reveal ? '隐藏' : '显示';
  event.currentTarget.setAttribute('aria-pressed', String(reveal));
});
byId('ai-form').addEventListener('input', event => {
  aiDirty = true;
  if (event.target.id === 'ai-url') populateModels(byId('ai-model').value);
  if (event.target.id === 'clear-key' && event.target.checked) {
    if (byId('ai-key').type === 'text') byId('reveal-key').click();
    byId('ai-key').value = '';
    byId('ai-enabled').checked = false;
  }
  if (event.target.id === 'clear-webhook' && event.target.checked) {
    byId('webhook-url').value = '';
    byId('webhook-enabled').checked = false;
  }
  if (event.target.id === 'ai-enabled' && event.target.checked) byId('clear-key').checked = false;
  if (event.target.id === 'webhook-enabled' && event.target.checked) byId('clear-webhook').checked = false;
  clearPreview();
  updateControls();
});
byId('ai-target').addEventListener('invalid', () => { byId('ai-target').closest('details').open = true; });
function aiPayload() {
  return {
    enabled: byId('ai-enabled').checked, base_url: byId('ai-url').value.trim(),
    model: byId('ai-model').value || byId('ai-model-custom').value.trim(), protocol: byId('ai-protocol').value,
    target_chars: Number(byId('ai-target').value), prompt: byId('ai-prompt').value.trim(),
    api_key: byId('ai-key').value.trim(), clear_key: byId('clear-key').checked,
    webhook_enabled: byId('webhook-enabled').checked, webhook_url: byId('webhook-url').value.trim(),
    clear_webhook: byId('clear-webhook').checked,
  };
}
byId('ai-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (byId('ai-save').disabled || !confirmChange()) return;
  await perform('ai/config', aiPayload(), '正在保存配置…', '模型配置已保存。', () => {
    syncAi();
    invalidateDrafts();
  });
});
byId('ai-test').addEventListener('click', () => perform('ai/test', {}, '正在测试连接…', '模型连接正常。', () => {
  testMessage = '连接正常 · ' + model.ai.model;
}));

function resumeUpdated() {
  syncResume();
  invalidateDrafts();
}

async function extractProfile() {
  return perform('resume/parse', {}, 'AI 正在提取个人档案…', '档案已提取，请对照简历核实。', resumeUpdated);
}

async function saveResume(payload) {
  if (!confirmChange()) return;
  if (profileDirty && !confirm('保存简历将覆盖未保存的档案编辑。是否继续？')) return;
  const autoExtract = aiActive() && byId('auto-extract').checked;
  const makeImage = Boolean(!isDemo() && model?.app?.imageSupported && (!model.image || model.image.source));
  const saved = await perform('resume', {...payload, makeImage}, makeImage
    ? '正在保存简历并在本机生成图片…' : '正在解析并保存简历…', '简历已保存。', resumeUpdated);
  if (saved?.method === 'ocr') {
    showNotice('已通过本机 OCR 识别并保存。请核对姓名、技能、数字等内容，再点「AI 提取档案」。本次未调用 AI。', 'wait');
  } else if (saved && autoExtract) {
    if (!await extractProfile()) saved.parseError = true;
  }
  if (saved?.imageError) showNotice('简历已保存，图片生成失败。' + saved.imageError, 'wait');
  return saved;
}

byId('parse-resume').addEventListener('click', async () => {
  if (!confirmChange()) return;
  if (hasProfile() && !confirm('重新提取会覆盖当前个人档案。是否继续？')) return;
  await extractProfile();
});
byId('delete-resume').addEventListener('click', () => {
  if (!confirmChange() || !confirm('确认删除本地简历、个人档案及已上传的图片简历？已产生的投递记录将保留。')) return;
  perform('resume/delete', {}, '正在删除简历…', '简历、个人档案及图片简历已删除。', resumeUpdated);
});
for (const id of ['resume-name', 'resume-text']) byId(id).addEventListener('input', () => {
  resumeDirty = true;
  clearPreview();
  resetSample();
  updateControls();
});
byId('resume-form').addEventListener('submit', event => {
  event.preventDefault();
  const text = byId('resume-text').value.trim();
  if (!text || byId('save-resume').disabled) return;
  const name = byId('resume-name').value.trim() || '我的简历';
  saveResume({name, text});
});
byId('profile-form').addEventListener('input', () => {
  profileDirty = true;
  clearPreview();
  resetSample();
  updateControls();
});
byId('profile-form').addEventListener('submit', event => {
  event.preventDefault();
  if (byId('save-profile').disabled || !confirmChange()) return;
  const profile = Object.fromEntries(profileKeys.map(key => [key, byId('profile-' + key).value.trim()]));
  perform('resume/profile', {profile}, '正在保存档案…', '档案已更新。', resumeUpdated);
});

function resetSample() {
  byId('sample-panel').hidden = true;
  byId('sample-greeting').textContent = '';
  byId('sample-generate').textContent = '生成招呼语';
  byId('sample-copy').textContent = '复制文案';
}
byId('sample-link').addEventListener('click', () => {
  Dashboard.jump('sample-fold');
  byId('sample-title').focus();
  byId('sample-form').scrollIntoView({block: 'center'});
});
byId('sample-form').addEventListener('input', resetSample);
byId('sample-form').addEventListener('submit', event => {
  event.preventDefault();
  if (byId('sample-generate').disabled) return;
  const data = {company: byId('sample-company').value.trim(), title: byId('sample-title').value.trim(),
    jd: byId('sample-jd').value.trim()};
  resetSample();
  perform('ai/generate', data, '正在试写招呼语…', '预览已生成，没有发送消息。', result => {
    byId('sample-panel').hidden = false;
    const problem = result.problem || (result.greeting?.trim() ? '' : '未生成有效招呼语，请重新生成。');
    byId('sample-heading').textContent = problem ? '文案未通过检查' : '招呼语预览';
    byId('sample-problem').textContent = problem;
    byId('sample-greeting').textContent = problem ? '' : result.greeting;
    byId('sample-copy').hidden = Boolean(problem);
    byId('sample-generate').textContent = '重新生成';
    byId('sample-panel').scrollIntoView({block: 'nearest'});
  });
});
byId('sample-copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(byId('sample-greeting').textContent);
    byId('sample-copy').textContent = '已复制';
  } catch {
    const range = document.createRange();
    range.selectNodeContents(byId('sample-greeting'));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    byId('sample-copy').textContent = '已选中，请手动复制';
  }
});

byId('resume-file').addEventListener('change', async event => {
  const input = event.currentTarget;
  const file = input.files?.[0];
  if (!file) return;
  input.value = '';
  if (file.size > 10 * 1024 * 1024) {
    showNotice('文件超过 10 MB。可以上传较小的文件或粘贴简历文字。', 'error');
    return;
  }
  if (/\.pdf$/i.test(file.name) || file.type === 'application/pdf') {
    if ((resumeDirty || resumeAvailable()) && !confirm('选择新的 PDF 将替换现有简历和个人档案。是否继续？')) return;
    const reader = new FileReader();
    reader.addEventListener('load', () => {
      const base64 = String(reader.result).split(',').at(-1);
      saveResume({name: file.name, base64});
    });
    reader.addEventListener('error', () => showNotice('无法读取文件，请重新选择。', 'error'));
    reader.readAsDataURL(file);
    return;
  }
  if (!/\.(?:txt|md|markdown)$/i.test(file.name) && !file.type.startsWith('text/')) {
    showNotice('请选择 PDF、TXT 或 Markdown 文件。', 'error');
    return;
  }
  try {
    clearPreview();
    resetSample();
    byId('resume-text').value = await file.text();
    byId('resume-name').value = file.name;
    byId('text-fold').open = true;
    resumeDirty = true;
    updateControls();
    showNotice('已载入简历文字，请检查后保存。');
  } catch {
    showNotice('无法读取文件，请重新选择。', 'error');
  }
});

const imageViewer = byId('image-viewer');
function openImageViewer() {
  const image = model?.image;
  if (!image || pendingAction || imageViewer.open) return;
  perform('resume/image/preview', {imageDigest: image.digest}, '正在读取本机图片…', '', result => {
    if (result.digest !== model?.image?.digest || !['image/jpeg', 'image/png'].includes(result.mime)) {
      throw new Error('图片已更新，请重新预览。');
    }
    const url = 'data:' + result.mime + ';base64,' + result.base64;
    byId('image-preview').src = url;
    byId('image-download').href = url;
    byId('image-download').download = image.name;
    byId('image-zoom').textContent = '原始尺寸';
    byId('image-preview').classList.remove('original-size');
    imageViewer.showModal();
    imageViewer.querySelector('.viewer-page').scrollTo(0, 0);
  });
}
for (const button of document.querySelectorAll('[data-preview-image]')) {
  button.addEventListener('click', openImageViewer);
}
byId('image-close').addEventListener('click', () => imageViewer.close());
imageViewer.addEventListener('close', () => {
  byId('image-preview').removeAttribute('src');
  byId('image-download').removeAttribute('href');
});
byId('image-zoom').addEventListener('click', () => {
  const zoomed = byId('image-preview').classList.toggle('original-size');
  byId('image-zoom').textContent = zoomed ? '适应宽度' : '原始尺寸';
});
byId('generate-image').addEventListener('click', async () => {
  if (byId('generate-image').disabled) return;
  if (model.image && !confirm('将用已保存的简历重新生成图片，替换当前图片并使发送预览失效。确认生成吗？')) return;
  const result = await perform('resume/image/generate', {
    revision: model.app.revision, previousDigest: model.image?.digest,
  }, '正在本机生成图片简历…', '图片简历已生成。');
  if (result?.digest && result.digest === model.image?.digest) {
    resetImageChoices();
    render();
    openImageViewer();
  }
});
byId('resume-image').addEventListener('change', () => {
  renderProgress();
  updateControls();
});

byId('image-file').addEventListener('change', event => {
  const input = event.currentTarget;
  const file = input.files?.[0];
  input.value = '';
  if (!file || input.disabled) return;
  if (!/\.(?:jpe?g|png)$/i.test(file.name) || !file.size || file.size > 4 * 1024 * 1024) {
    showNotice('请选择 4 MB 以内的 JPG 或 PNG 图片。', 'error');
    return;
  }
  if (model.image && !confirm('替换本机已有的图片简历？原发送预览将失效。')) return;
  const digest = model.image?.digest;
  const csrf = model.csrf;
  const reader = new FileReader();
  reader.addEventListener('load', () => {
    if (input.disabled || model.image?.digest !== digest || model.csrf !== csrf) {
      showNotice('工作台状态已变化，请重新选择图片。', 'error');
      return;
    }
    resetImageChoices();
    perform('resume/image', {name: file.name, base64: String(reader.result).split(',').at(-1)},
      '正在保存图片简历…', '图片已保存在本机。投递前可单独勾选是否发送。');
  });
  reader.addEventListener('error', () => showNotice('图片读取失败，请重新选择文件。', 'error'));
  reader.readAsDataURL(file);
});
byId('delete-image').addEventListener('click', () => {
  if (byId('delete-image').disabled || !confirm('确定删除这张图片简历？已发送的图片不会撤回。')) return;
  resetImageChoices();
  perform('resume/image/delete', {}, '正在删除图片…', '本机图片简历已删除。');
});
byId('manual-image').addEventListener('change', () => {
  clearPreview();
  updateControls();
});
byId('filter-form').addEventListener('input', () => {
  preferencesDirty = true;
  byId('authorize').checked = false;
  updateControls();
});
byId('filter-form').addEventListener('submit', event => {
  event.preventDefault();
  Dashboard.saveAll(false);
});
byId('collect-button').addEventListener('click', () => {
  if (byId('collect-button').disabled) return;
  perform('collect', Dashboard.launchPayload(), '正在启动岗位采集…', '已启动手动采集，不会自动发送。', () => go('run'));
});

byId('refresh-filters').addEventListener('click', () => perform('refresh-filters', {}, `正在从 ${browserName()} 读取 BOSS 筛选项…`,
  '已开始同步 BOSS 筛选项，完成后会自动更新。'));
byId('authorize').addEventListener('change', updateControls);
byId('auto-button').addEventListener('click', () => {
  if (byId('auto-button').disabled) return;
  const demo = model?.run?.mode === 'demo';
  const cap = Number(model?.app?.sendCap) || 120;
  const maxSend = Number(byId('max-send').value);
  if (!Number.isInteger(maxSend) || maxSend < 1 || maxSend > cap) {
    showNotice(`本次投递上限请填 1–${cap} 之间的整数。`, 'error');
    return;
  }
  // Submit the displayed choices together so another tab cannot change this run's defaults.
  const body = {...Dashboard.launchPayload(), authorized: true, demo, ...imageChoice('auto')};
  perform('auto-start', body, '正在启动自动投递…', '自动投递已开始，请保持浏览器打开。', () => {
    byId('authorize').checked = false;
    go('run');
  });
});
function runAction(path, waiting, success, options = {}) {
  if (byId(path).disabled || !model?.run?.id) return;
  clearPreview();
  perform(path, {runId: model.run.id, ...options}, waiting, success, () => go('run'));
}

byId('auto-pause').addEventListener('click', () => runAction('auto-pause', '正在暂停…', '已请求暂停，请等待当前操作完成。'));
byId('auto-resume').addEventListener('click', () => {
  if (byId('auto-resume').disabled) return;
  const auto = model.run.auto;
  const realAuto = auto && !isDemo();
  const options = {};
  if (realAuto) {
    const digest = remainingImageDigest(model.run);
    options.authorized = true;
    if (digest) options.imageDigest = digest;
    if (digest && !auto.imageDigest) options.attachRemaining = true;
  }
  runAction('auto-resume', '正在继续…', isDemo() ? '已继续演示。' : realAuto ? '已继续自动投递。' : '已继续采集。', options);
});
byId('review-existing').addEventListener('click', () => {
  const method = aiActive() ? '将调用模型生成招呼语，可能产生费用。' : '将使用本地模板生成招呼语。';
  if (!confirm('停止本轮采集，改为手动审核已有岗位？切换后不能恢复原任务。\n' + method + '\n不会自动发送。需勾选岗位、查看预览并确认后才发送。')) return;
  runAction('review-existing', '正在切换为手动审核…', '已停止采集，仅生成招呼语，不会自动发送。');
});
byId('end-run').addEventListener('click', () => {
  if (!confirm('确定结束本次任务？结束后无法直接继续，已采集的数据会保留，已发出的消息不会撤回。仅想稍后继续时，请保持暂停。')) return;
  runAction('end-run', '正在结束任务…', '本次任务已结束。');
});
for (const id of ['fetch-more', 'results-more']) byId(id).addEventListener('click', () => {
  runAction('fetch-more', '正在补采下一批…', '已开始补采。保留勾选和手动编辑的文案，发送前需要重新预览。');
});

byId('preview-button').addEventListener('click', () => {
  if (byId('preview-button').disabled) return;
  const items = selectedCandidates().filter(selectable).map(candidate => ({href: candidate.href, greeting: greetingFor(candidate).trim()}));
  clearPreview();
  const revision = previewRevision;
  const choice = imageChoice('manual');
  perform('preview', {runId: model.run.id, items, ...choice}, '正在核对这批招呼语…', '', response => {
    if (revision === previewRevision) renderPreview(response, choice.imageDigest);
  });
});

byId('send-confirmation').addEventListener('change', updateControls);
byId('send-button').addEventListener('click', () => {
  if (byId('send-button').disabled || !preview) return;
  const {token, items, count, imageDigest} = preview;
  const demo = model.run.mode === 'demo';
  perform('send', {runId: model.run.id, token, imageDigest}, demo ? '正在模拟发送…' : '正在启动发送…',
    demo ? `已开始模拟发送 ${count} 条。` : `已提交 ${count} 条招呼语，请查看发送进度。`, () => {
      deliveryHrefs = new Set(items.map(item => item.href));
      byId('manual-image').checked = false;
      clearPreview();
    });
});

// Older local servers can read the new HTML from disk but cannot serve its new assets.
if (typeof Dashboard === 'undefined' || typeof window.renderAnalytics !== 'function') {
  document.querySelector('.topline').hidden = true;
  byId('stage-title').textContent = '当前工作台版本不一致';
  byId('stage-description').textContent = '请双击「打开工作台.bat」进入新版。请勿同时操作两个工作台。';
  showNotice('此页面没有启动任务。若旧版仍在运行，请先确认旧任务已暂停。', 'wait');
} else {
  Dashboard.bind();
  render();
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 1600);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
}
