import { BASE, CITIES, SEND_LIMITS, fallbackOptions, parseLedgerMarkdown, sendPolicy, withDefaults } from './lib/defaults.js';
import { EDITION_LABEL, FEATURES } from './lib/edition.js';
import { keyFor, presetModels, renderTemplate } from './lib/greeting.js';
import { dayKey, hasReply, isAwaiting, isSentRow, nextRecordsRefresh, pct, replyLabel, replyStats, replyTime, sentTime, variantOf } from './lib/stats.js';
import { WEBHOOK_ORIGIN, validWebhook } from './lib/notify.js';
import { analyze, filterRecords, localTime, recordsCsv, runSummary, stateOf, upsertHistory } from './lib/analytics.js';
import { sha256, toBase64, validateImage } from './lib/image.js';
import { clockText, elapsedMs, progressOf, resultKind } from './lib/monitor.js';

const $ = sel => document.querySelector(sel);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const lines = v => v.split('\n').map(s => s.trim()).filter(Boolean);
const numOrNull = v => (v === '' || v == null ? null : Number(v));

const RESULT_LABELS = {
  SENT: '已发送', SENT_UNVERIFIED: '待核验', ALREADY_PRESENT: '会话中已有全文', SKIP_ALREADY_CONTACTED: '已联系过，跳过',
  SKIP_CLOSED: '职位已关闭', SKIP_NO_BTN: '没有沟通按钮', SKIP_GUARD_JOBPAGE: '岗位页核对失败', SKIP_GUARD_CHAT: '聊天对象核对失败',
  FAIL_NO_INPUT: '聊天框未打开', INPUT_UNVERIFIED: '草稿未确认', CAPTCHA_STOP: '需要安全验证', LOGIN_REQUIRED: '需要登录',
  PAGE_TIMEOUT: '页面加载超时', QUOTA_OUT: '沟通次数用完', DAILY_LIMIT: '达到每日上限', USER_PAUSE: '已暂停',
  NOT_SENT_WRONG_CHAT: '聊天对象不符，未发送', NOT_SENT_DRAFT_CHANGED: '草稿被改动，未发送', NOT_SENT_SEND_DISABLED: '发送按钮不可用，未发送',
  ready: '待发送', invalid: '文案未通过', drafting: '生成中', error: '生成失败',
};
const IMAGE_LABELS = { confirmed: '图片已发送', uncertain: '图片待核验', skipped: '图片未发送' };
const STAGES = { setup: '准备任务', collect: '搜索岗位', read: '读取 JD', draft: '写招呼语', send: '打开聊天',
  fill: '核对收件人与文案', echo: '等待文字回显', image: '核对图片回显', result: '本条处理完毕', gap: '发送间隔' };
const STATUS = { running: '运行中', paused: '已暂停', review: '待审核', done: '已结束' };

async function call(type, payload = {}) {
  const res = await chrome.runtime.sendMessage({ type, ...payload });
  if (!res) throw new Error('插件后台没有响应，请刷新本页。');
  if (!res.ok) throw new Error(res.error);
  return res.data;
}

// ---------------- 流程：设置 → 投递 → 监控 ----------------
// 设置保存过一次（且有关键词和城市）之前，投递和监控两步不可进入。
let settingsSaved = false;
let page = 'settings';
const settingsReady = () => settingsSaved && settings?.queries.length > 0 && settings?.cities.length > 0;

function go(tab) {
  if ((tab === 'run' || tab === 'monitor') && !settingsReady()) tab = 'settings';
  page = tab;
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.id === 'tab-' + tab));
  markSteps();
  if (tab === 'records') renderLedger();
  if (tab === 'run') renderSummary();
  if (tab === 'monitor') refreshClock();
  window.scrollTo(0, 0);
}

function markSteps() {
  const ready = settingsReady();
  const order = ['settings', 'run', 'monitor'];
  for (const btn of document.querySelectorAll('.steps .step')) {
    const tab = btn.dataset.tab;
    const locked = tab !== 'settings' && !ready;
    btn.disabled = locked;
    btn.title = locked ? '先完成设置并保存' : '';
    btn.classList.toggle('active', tab === page);
    btn.classList.toggle('done', !locked && order.indexOf(tab) < order.indexOf(page) && order.includes(page));
    if (tab === page) btn.setAttribute('aria-current', 'step'); else btn.removeAttribute('aria-current');
  }
  document.querySelector('.records-link').classList.toggle('active', page === 'records');
}

document.addEventListener('click', ev => {
  const btn = ev.target.closest('[data-tab]');
  if (btn && !btn.disabled) go(btn.dataset.tab);
});

$('#open-boss').addEventListener('click', () => call('openBoss').catch(e => alert(e.message)));
$('#check-login').addEventListener('click', async () => {
  try {
    const r = await call('checkLogin');
    alert(r.loggedIn ? '已登录 BOSS 直聘。' : (r.reason || '看起来还没有登录。请在 BOSS 窗口里登录后再检查。'));
  } catch (e) { alert(e.message); }
});

$('#edition').textContent = EDITION_LABEL;
if (!FEATURES.ai) $('#ai-section').remove();

// ---------------- 设置 ----------------
let settings = null;
let filterOptions = null;

function chips(container, names, selected, name) {
  container.innerHTML = names.map(n =>
    `<label><input type="checkbox" name="${esc(name)}" value="${esc(n)}" ${selected.includes(n) ? 'checked' : ''}>${esc(n)}</label>`).join('');
}
const checked = name => [...document.querySelectorAll(`input[name="${name}"]:checked`)].map(i => i.value);

// ---------------- 必填项 ----------------
// 只有这三项必须由用户填写；其余设置都有默认值。空着时高亮提示，填好后变成低调的「✓ 必填」。
const REQUIRED = {
  resume: { ok: () => Boolean($('#resume').value.trim()), hint: '请上传或粘贴简历正文，招呼语只引用这里出现过的经历和技能。', focus: '#resume' },
  queries: { ok: () => lines($('#queries').value).length > 0, hint: '请至少填一个岗位关键词。', focus: '#queries' },
  cities: { ok: () => checked('city').length > 0, hint: '请至少选一个城市。', focus: '#cities input' },
};
for (const el of document.querySelectorAll('[data-required]')) {
  const p = document.createElement('p');
  p.className = 'req-hint';
  p.textContent = REQUIRED[el.dataset.required].hint;
  const anchor = el.querySelector('textarea, .chips');
  if (anchor) anchor.after(p); else el.append(p);
}
function markRequired() {
  const missing = [];
  for (const el of document.querySelectorAll('[data-required]')) {
    const bad = !REQUIRED[el.dataset.required].ok();
    el.classList.toggle('missing', bad);
    if (bad) missing.push(el);
  }
  return missing;
}
$('#settings-form').addEventListener('input', () => { markRequired(); renderSums(); });
$('#settings-form').addEventListener('change', () => { markRequired(); renderSums(); });
// 校验失败的输入框在收起的分组里时，先展开分组，浏览器才能定位过去。
$('#settings-form').addEventListener('invalid', ev => { const d = ev.target.closest('details'); if (d) d.open = true; }, true);

// ---------------- 分组摘要：收起时也能看到当前取值 ----------------
function renderSums() {
  const set = (id, text) => { const el = $(id); if (el) el.textContent = text; };
  const join = (list, empty = '不限') => (list.length ? list.join('、') : empty);
  const parts = [join(checked('searchmode'), '默认'), `学历${join(checked('degree'))}`];
  const size = Number($('#min-size').value) || 0;
  if (size) parts.push(`${size} 人以上公司`);
  const daily = Number($('#min-daily').value) || 0;
  if (daily) parts.push(`日薪不低于 ${daily} 元`);
  const excluded = lines($('#exclude-companies').value).length;
  if (excluded) parts.push(`排除 ${excluded} 家公司`);
  set('#sum-filters', parts.join('；'));
  const words = id => $(id).value.split('|').filter(w => w.trim()).length;
  set('#sum-rules', `标题含 ${words('#title-include')} 个词之一，排除 ${words('#title-exclude')} 个词`);
  const custom = document.querySelector('input[name="greet-source"]:checked')?.value === 'custom';
  set('#sum-greeting', `${custom ? '自定义模板轮换' : '智能模板'}，约 ${Number($('#target-chars').value) || 100} 字`);
  if (FEATURES.ai) set('#sum-ai', $('#ai-enabled').checked ? `已开启，${$('#ai-model').value || '未填模型'}` : '未开启');
  const p = sendPolicy({ gap_seconds_min: $('#gap-min').value, gap_seconds_max: $('#gap-max').value, daily_max: $('#daily-max').value });
  set('#sum-pace', `每条间隔 ${p.gapMin}–${p.gapMax} 秒，每天最多 ${p.daily} 条`);
  set('#sum-notify', $('#notify-enabled').checked && validWebhook($('#notify-url').value) ? '已开启' : '未开启');
}

async function loadSettings() {
  const data = await chrome.storage.local.get(['settings', 'resume', 'filterOptions', 'resumeFile']);
  settingsSaved = Boolean(data.settings);
  settings = withDefaults(data.settings);
  filterOptions = data.filterOptions || fallbackOptions();
  $('#resume').value = data.resume || '';
  showResumeFile(data.resume ? data.resumeFile : null);
  $('#queries').value = settings.queries.join('\n');
  chips($('#cities'), Object.keys(CITIES), settings.cities, 'city');
  const sf = settings.search_filters;
  chips($('#modes'), Object.keys(sf.modes), sf.active_modes, 'searchmode');
  const names = cat => (filterOptions.options[cat] || []).map(o => o.name);
  chips($('#f-degree'), names('degree'), sf.common.degree || [], 'degree');
  chips($('#f-scale'), names('scale'), sf.common.scale || [], 'scale');
  $('#filter-source').textContent = filterOptions.verified
    ? `筛选编码已于 ${filterOptions.fetched_at} 从 BOSS 同步。`
    : '当前使用内置的筛选编码，未经核实。「实习」类型需要同步后才会拼进搜索链接（本地规则仍会识别实习）。';
  const lf = settings.local_filters;
  chips($('#recruit-types'), ['日常实习', '暑期实习', '校招', '秋招', '春招'], lf.recruit_types || [], 'recruit');
  $('#min-daily').value = lf.min_salary_daily ?? '';
  $('#min-monthly').value = lf.min_salary_monthly_k ?? '';
  $('#min-size').value = lf.min_company_size ?? '';
  $('#unknown-size').value = lf.unknown_company_size || 'review';
  $('#grad-year').value = lf.graduation_year ?? '';
  $('#max-days').value = lf.max_days_per_week ?? '';
  $('#max-months').value = lf.available_months ?? '';
  $('#exclude-inactive').checked = lf.exclude_inactive_hr === true;
  $('#one-per-company').checked = settings.one_job_per_company_per_round;
  $('#exclude-companies').value = (settings.exclude_companies || []).join('\n');
  $('#title-include').value = settings.title_include;
  $('#title-exclude').value = settings.title_exclude;
  $('#campus-signals').value = settings.campus_signals;
  $('#shell-words').value = settings.jd_shell_words;
  $('#hard-reject').value = settings.jd_hard_reject;
  const policy = sendPolicy(settings.send);
  $('#gap-min').value = policy.gapMin;
  $('#gap-max').value = policy.gapMax;
  $('#daily-max').value = policy.daily;
  $('#nav-seconds').value = settings.pace.nav_seconds;
  $('#detail-seconds').value = settings.pace.detail_seconds;
  $('#max-groups').value = settings.pace.max_groups;
  $('#jd-per-batch').value = settings.pace.jd_per_batch;
  $('#max-send').value = settings.send.max_per_run;
  const g = settings.greeting;
  $('#target-chars').value = g.target_chars;
  $('#max-chars').value = g.max_chars;
  $('#banned').value = (g.banned_phrases || []).join('、');
  $('#tone').value = g.required_tone || '';
  for (const r of document.querySelectorAll('input[name="greet-source"]')) r.checked = r.value === (g.source || 'smart');
  renderTemplates(g.templates || []);
  markRequired();
  $('#attach-image').checked = settings.send.attach_image === true;
  $('#notify-enabled').checked = settings.notify.enabled === true;
  $('#notify-url').value = settings.notify.webhook_url || '';
  await renderImage();
  if (!FEATURES.ai) { renderSums(); return; }
  const ai = settings.ai;
  $('#ai-enabled').checked = ai.enabled;
  $('#ai-base').value = ai.base_url;
  $('#ai-model').value = ai.model;
  renderModelPick();
  autoLoadModels();
  $('#ai-key').value = '';
  renderKeyHint();
  $('#ai-prompt').value = ai.prompt || '';
  renderSums();
}

function collectSettings() {
  const s = structuredClone(settings);
  s.queries = lines($('#queries').value);
  s.cities = checked('city');
  s.search_filters.active_modes = checked('searchmode');
  s.search_filters.common.degree = checked('degree');
  s.search_filters.common.scale = checked('scale');
  const lf = s.local_filters;
  lf.recruit_types = checked('recruit');
  lf.min_salary_daily = Number($('#min-daily').value) || 0;
  lf.min_salary_monthly_k = Number($('#min-monthly').value) || 0;
  lf.min_company_size = Number($('#min-size').value) || 0;
  lf.unknown_company_size = $('#unknown-size').value;
  lf.graduation_year = numOrNull($('#grad-year').value);
  lf.max_days_per_week = numOrNull($('#max-days').value);
  lf.available_months = numOrNull($('#max-months').value);
  lf.exclude_inactive_hr = $('#exclude-inactive').checked;
  s.one_job_per_company_per_round = $('#one-per-company').checked;
  s.exclude_companies = lines($('#exclude-companies').value);
  s.title_include = $('#title-include').value.trim();
  s.title_exclude = $('#title-exclude').value.trim();
  s.campus_signals = $('#campus-signals').value.trim();
  s.jd_shell_words = $('#shell-words').value.trim();
  s.jd_hard_reject = $('#hard-reject').value.trim();
  s.send.gap_seconds_min = Math.max(SEND_LIMITS.min_gap_seconds, Number($('#gap-min').value) || 0);
  s.send.gap_seconds_max = Math.max(s.send.gap_seconds_min, Number($('#gap-max').value) || 0);
  s.send.daily_max = sendPolicy({ daily_max: $('#daily-max').value }).daily;
  s.send.attach_image = $('#attach-image').checked;
  s.notify = { enabled: $('#notify-enabled').checked, webhook_url: $('#notify-url').value.trim() };
  if (s.notify.enabled && !validWebhook(s.notify.webhook_url)) {
    throw new Error('企业微信 Webhook 地址应为 https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…');
  }
  if (!s.queries.length) throw new Error('请至少填写一个岗位关键词。');
  if (!s.cities.length) throw new Error('请至少选择一个城市。');
  s.pace.nav_seconds = Math.max(3, Number($('#nav-seconds').value) || 8);
  s.pace.detail_seconds = Math.max(2, Number($('#detail-seconds').value) || 6);
  s.pace.max_groups = Math.max(1, Number($('#max-groups').value) || 12);
  s.pace.jd_per_batch = Math.max(1, Number($('#jd-per-batch').value) || 30);
  s.greeting.target_chars = Number($('#target-chars').value) || 100;
  s.greeting.max_chars = Number($('#max-chars').value) || 130;
  s.greeting.banned_phrases = $('#banned').value.split(/[、,，\s]+/).filter(Boolean);
  s.greeting.required_tone = $('#tone').value.trim();
  s.greeting.source = document.querySelector('input[name="greet-source"]:checked')?.value || 'smart';
  s.greeting.templates = collectTemplates();
  if (s.greeting.source === 'custom' && !s.greeting.templates.some(t => t.enabled && t.text)) {
    throw new Error('选择了自定义模板，但没有启用任何模板。');
  }
  if (FEATURES.ai) {
    s.ai.enabled = $('#ai-enabled').checked;
    s.ai.base_url = $('#ai-base').value.trim();
    s.ai.model = $('#ai-model').value.trim();
    s.ai.prompt = $('#ai-prompt').value.trim();
    const key = keyFor(settings.ai, s.ai.base_url, $('#ai-key').value);
    if (s.ai.enabled && settings.ai.api_key && !key.api_key) {
      throw new Error('API 地址已更换，请重新填写这个地址对应的 API Key。旧 Key 不会发给新地址。');
    }
    Object.assign(s.ai, key);
  } else {
    s.ai.enabled = false;
  }
  for (const [field, label] of [['title_include', '标题必须包含'], ['title_exclude', '标题排除'], ['campus_signals', '实习/校招信号'],
    ['jd_shell_words', 'JD 排除词'], ['jd_hard_reject', 'JD 硬性要求排除']]) {
    try { new RegExp(s[field]); } catch { throw new Error(`「${label}」不是有效的正则表达式。`); }
  }
  return s;
}

// ---------------- 自定义模板 ----------------
const SAMPLE_JOB = { company: '某科技', title: '后端开发实习生', loc: '武汉·洪山区', jd: '负责后端接口开发，使用 Python、MySQL。' };

function renderTemplates(list) {
  $('#templates').innerHTML = list.map(t => `<div class="tpl" data-id="${esc(t.id)}">
    <div class="tpl-head">
      <input type="text" class="tpl-name" value="${esc(t.name || '')}" placeholder="模板名称">
      <label><input type="checkbox" class="tpl-on" ${t.enabled !== false ? 'checked' : ''}> 启用</label>
      <button type="button" class="ghost danger tpl-del">删除</button>
    </div>
    <textarea class="tpl-text" rows="2">${esc(t.text || '')}</textarea>
    <div class="tpl-preview"></div>
  </div>`).join('') || '<p class="muted">还没有自定义模板。</p>';
  for (const el of document.querySelectorAll('.tpl')) previewTemplate(el);
}

function previewTemplate(el) {
  const text = el.querySelector('.tpl-text').value;
  const out = renderTemplate(text, SAMPLE_JOB, $('#resume').value);
  el.querySelector('.tpl-preview').textContent = !text.trim() ? '' : out == null
    ? '预览：简历里没有和示例岗位匹配的技能，这个模板会被跳过。'
    : `预览（示例岗位）：${out}（${out.length} 字）`;
}

function collectTemplates() {
  return [...document.querySelectorAll('.tpl')].map(el => ({
    id: el.dataset.id,
    name: el.querySelector('.tpl-name').value.trim(),
    enabled: el.querySelector('.tpl-on').checked,
    text: el.querySelector('.tpl-text').value.trim(),
  })).filter(t => t.text || t.name);
}

$('#resume').addEventListener('input', () => document.querySelectorAll('.tpl').forEach(previewTemplate));
$('#templates').addEventListener('input', ev => { const el = ev.target.closest('.tpl'); if (el) previewTemplate(el); });
$('#templates').addEventListener('click', ev => {
  if (ev.target.classList.contains('tpl-del')) renderTemplates(collectTemplates().filter(t => t.id !== ev.target.closest('.tpl').dataset.id));
});
$('#add-template').addEventListener('click', () => {
  const list = collectTemplates();
  list.push({ id: 't' + Date.now().toString(36), name: `模板 ${String.fromCharCode(65 + list.length)}`, enabled: true, text: '' });
  renderTemplates(list);
  document.querySelector('.tpl:last-child .tpl-text')?.focus();
});

/** 访问 AI 接口或企业微信需要对应域名的权限，只能在点击时申请。 */
async function ensureOrigin(origin) {
  if (await chrome.permissions.contains({ origins: [origin] })) return true;
  return chrome.permissions.request({ origins: [origin] });
}
const ensureAIPermission = baseUrl => ensureOrigin(new URL(baseUrl).origin + '/*');

// ---------------- 简历文件、图片简历、通知 ----------------
let lastPdf = null; // 本次导入的 PDF 原件，只留在内存里，用于生成图片简历
let resumeLib = null;
const loadResumeLib = async () => (resumeLib ||= await import('./lib/resume.js'));

const EXT_LABEL = { pdf: 'PDF', txt: 'TXT', md: 'MD' };
function showResumeFile(meta) {
  $('#resume-file-card').hidden = !meta;
  if (!meta) return;
  $('#resume-file-ext').textContent = EXT_LABEL[meta.ext] || '文件';
  $('#resume-file-name').textContent = meta.name;
  const when = new Date(meta.at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  $('#resume-file-info').textContent = `读出 ${meta.chars} 字 · ${when} 上传`;
}
function fileStatus(text, isError = false) {
  const el = $('#resume-file-result');
  el.hidden = !text;
  el.textContent = text || '';
  el.classList.toggle('error', isError);
}

$('#resume-upload').addEventListener('click', () => $('#resume-file').click());
$('#resume-file').addEventListener('change', async ev => {
  const file = ev.target.files[0];
  ev.target.value = '';
  if (!file) return;
  fileStatus(`正在读取 ${file.name}……`);
  try {
    const { text, pdf } = await (await loadResumeLib()).readResumeFile(file);
    if ($('#resume').value.trim() && $('#resume').value.trim() !== text.trim()
        && !confirm('用文件内容替换当前的简历文字？')) { fileStatus(''); return; }
    $('#resume').value = text;
    $('#resume').dispatchEvent(new Event('input', { bubbles: true }));
    const meta = { name: file.name, ext: file.name.split('.').pop().toLowerCase(), chars: text.length, at: Date.now() };
    await chrome.storage.local.set({ resumeFile: meta });
    showResumeFile(meta);
    lastPdf = pdf;
    fileStatus('');
    // 新的 PDF 简历：没有图片、或原图片也是由 PDF 生成的，就顺手生成新的图片版
    const { resumeImage: img } = await chrome.storage.local.get('resumeImage');
    if (pdf && (!img || img.source === 'pdf')) await makeImageFromPdf();
    else await renderImage();
  } catch (e) {
    fileStatus(e.message, true);
  }
});

async function renderImage() {
  const { resumeImage: img } = await chrome.storage.local.get('resumeImage');
  const on = $('#attach-image').checked;
  $('#image-box').hidden = !on;
  $('#image-preview').hidden = !img;
  $('#image-remove').hidden = !img;
  $('#image-from-pdf').hidden = !lastPdf;
  $('#image-from-pdf').textContent = img ? '用上传的 PDF 重新生成' : '用上传的 PDF 生成';
  if (!img) {
    $('#image-preview').removeAttribute('src');
    $('#image-info').textContent = on
      ? (lastPdf ? '还没有图片，可以用上传的 PDF 生成。' : '还没有图片：上传 PDF 简历会自动生成，也可以直接上传图片。')
      : '文字招呼确认发出后，在同一会话再发一张简历图片。';
    return;
  }
  $('#image-preview').src = `data:${img.mime};base64,${img.data}`;
  $('#image-info').textContent = `${img.source === 'pdf' ? '由 PDF 生成' : img.name} · ${img.width}×${img.height} · ${(img.size / 1024).toFixed(0)} KB${on ? '' : '，勾选后附发'}`;
}
$('#attach-image').addEventListener('change', async () => {
  const { resumeImage: img } = await chrome.storage.local.get('resumeImage');
  if ($('#attach-image').checked && !img && lastPdf) await makeImageFromPdf();
  else await renderImage();
});

// 任务运行或暂停期间不能更换图片：后台也会核对，与本批开始时不一致就不附发。
const IMAGE_LOCKED = '投递任务进行中，请先结束任务或等本批发完，再更换图片简历。';
const imageLocked = () => ['running', 'paused'].includes(currentRun?.status);

async function saveImage(name, bytes, source) {
  if (imageLocked()) throw new Error(IMAGE_LOCKED);
  const info = validateImage(name, bytes);
  await chrome.storage.local.set({ resumeImage: {
    name, mime: info.mime, ext: info.ext, width: info.width, height: info.height, size: info.size,
    data: toBase64(bytes), digest: await sha256(bytes), source,
  } });
  await renderImage();
}

$('#image-upload').addEventListener('click', () => $('#image-file').click());
$('#image-file').addEventListener('change', async ev => {
  const file = ev.target.files[0];
  ev.target.value = '';
  if (!file) return;
  try {
    await saveImage(file.name, new Uint8Array(await file.arrayBuffer()), 'upload');
    $('#image-result').textContent = '图片已保存。';
  } catch (e) { $('#image-result').textContent = e.message; }
});
async function makeImageFromPdf() {
  if (!lastPdf) return;
  const btn = $('#image-from-pdf');
  btn.disabled = true;
  $('#image-result').textContent = '正在生成图片版简历……';
  try {
    const { bytes, name } = await (await loadResumeLib()).pdfToImage(lastPdf);
    await saveImage(name, bytes, 'pdf');
    $('#image-result').textContent = '';
  } catch (e) { $('#image-result').textContent = `图片生成失败：${e.message}`; } finally { btn.disabled = false; }
}
$('#image-from-pdf').addEventListener('click', makeImageFromPdf);
$('#image-remove').addEventListener('click', async () => {
  if (imageLocked()) { $('#image-result').textContent = IMAGE_LOCKED; return; }
  if (!confirm('删除图片简历？之后不会再附发图片。')) return;
  await chrome.storage.local.remove('resumeImage');
  if (settings.send.attach_image) {
    settings.send.attach_image = false;
    await chrome.storage.local.set({ settings });
  }
  $('#attach-image').checked = false;
  await renderImage();
  $('#image-result').textContent = '已删除。';
});

$('#test-notify').addEventListener('click', async () => {
  const out = $('#notify-result');
  const url = $('#notify-url').value.trim();
  out.textContent = '发送中……';
  try {
    if (!validWebhook(url)) throw new Error('请填写企业微信群机器人的 Webhook 地址。');
    if (!(await ensureOrigin(WEBHOOK_ORIGIN))) throw new Error('没有获得访问企业微信的权限。');
    await call('testNotify', { url });
    out.textContent = '已发送，请到企业微信群里查看。';
  } catch (e) { out.textContent = e.message; }
});

$('#settings-form').addEventListener('submit', async ev => {
  ev.preventDefault();
  const out = $('#save-result');
  try {
    const missing = markRequired();
    if (missing.length) {
      missing[0].scrollIntoView({ block: 'center' });
      document.querySelector(REQUIRED[missing[0].dataset.required].focus)?.focus({ preventScroll: true });
      throw new Error(`还有 ${missing.length} 项必填没有填：${missing.map(el => ({ resume: '简历正文', queries: '岗位关键词', cities: '城市' }[el.dataset.required])).join('、')}。`);
    }
    const s = collectSettings();
    if (s.send.attach_image && !(await chrome.storage.local.get('resumeImage')).resumeImage) {
      $('#attach-image').scrollIntoView({ block: 'center' });
      throw new Error('勾选了「同时发送图片版简历」，但还没有图片：请用上传的 PDF 生成，或上传一张图片。');
    }
    if (s.notify.enabled && !(await ensureOrigin(WEBHOOK_ORIGIN))) throw new Error('没有获得访问企业微信的权限，通知未开启。');
    if (FEATURES.ai && s.ai.enabled) {
      if (!/^https:\/\//.test(s.ai.base_url)) throw new Error('API 地址需以 https:// 开头。');
      if (!(await ensureAIPermission(s.ai.base_url))) throw new Error('没有获得访问 AI 接口的权限，AI 设置未生效。');
    }
    await chrome.storage.local.set({ settings: s, resume: $('#resume').value });
    settings = s;
    if (FEATURES.ai) {
      $('#ai-key').value = '';
      renderKeyHint();
    }
    settingsSaved = true;
    out.textContent = '已保存。';
    go('run');
  } catch (e) {
    out.textContent = e.message;
  }
});

$('#sync-filters').addEventListener('click', async ev => {
  ev.target.disabled = true;
  $('#filter-source').textContent = '正在从 BOSS 读取筛选项……';
  try {
    await call('syncFilters');
    // 先保存当前勾选再重绘，避免丢失未保存的修改。
    settings = collectSettings();
    await chrome.storage.local.set({ settings });
    await loadSettings();
  } catch (e) {
    $('#filter-source').textContent = '同步失败：' + e.message;
  } finally {
    ev.target.disabled = false;
  }
});

// ---------------- 模型选择：按 API 地址给出候选，能读到接口列表时用接口的 ----------------
const CUSTOM = '__custom';
const remoteModels = new Map(); // API 地址 → 接口返回的模型列表
const baseKey = () => $('#ai-base').value.trim().replace(/\/+$/, '');
function renderModelPick() {
  const pick = $('#ai-model-pick');
  const current = $('#ai-model').value.trim();
  const remote = remoteModels.get(baseKey());
  const list = remote?.length ? remote : presetModels(baseKey());
  const names = current && !list.includes(current) ? [current, ...list] : list;
  pick.replaceChildren(
    ...names.map(n => new Option(n, n)),
    new Option(names.length ? '其他模型（手动填写）' : '手动填写模型名称', CUSTOM),
  );
  pick.value = current && names.includes(current) ? current : CUSTOM;
  $('#ai-model').hidden = pick.value !== CUSTOM;
}
function aiDraft() {
  const base_url = baseKey();
  return { ...settings.ai, base_url, model: $('#ai-model').value.trim(), ...keyFor(settings.ai, base_url, $('#ai-key').value) };
}
function renderKeyHint() {
  const kept = keyFor(settings.ai, baseKey()).api_key;
  $('#ai-key').placeholder = kept ? '已保存，留空沿用' : settings.ai.api_key ? '已更换地址，请输入这个地址的 API Key' : '输入 API Key';
}
async function loadModels({ quiet = false } = {}) {
  const out = $('#ai-result');
  const ai = aiDraft();
  if (!ai.api_key) { if (!quiet) out.textContent = '先填写 API Key，才能读取模型列表。'; return; }
  let origin;
  try { origin = new URL(ai.base_url).origin + '/*'; } catch { if (!quiet) out.textContent = 'API 地址格式不对。'; return; }
  const allowed = quiet ? await chrome.permissions.contains({ origins: [origin] }) : await ensureAIPermission(ai.base_url);
  if (!allowed) { if (!quiet) out.textContent = '没有获得访问该地址的权限。'; return; }
  if (!quiet) out.textContent = '正在读取模型列表……';
  try {
    const list = await call('listModels', { ai });
    if (!Array.isArray(list) || !list.length) throw new Error('接口没有返回可用的对话模型，可以手动填写。');
    remoteModels.set(ai.base_url, list);
    renderModelPick();
    if (!quiet) out.textContent = `读到 ${list.length} 个模型。`;
  } catch (e) { if (!quiet) out.textContent = e.message; }
}
const autoLoadModels = () => loadModels({ quiet: true });
let baseTimer = null;
if (FEATURES.ai) {
  $('#ai-model-pick').addEventListener('change', () => {
    const v = $('#ai-model-pick').value;
    $('#ai-model').hidden = v !== CUSTOM;
    if (v === CUSTOM) { $('#ai-model').value = ''; $('#ai-model').focus(); }
    else $('#ai-model').value = v;
    renderSums();
  });
  $('#ai-base').addEventListener('input', () => {
    clearTimeout(baseTimer);
    baseTimer = setTimeout(() => {
      // 换了服务商：当前模型不在新地址的候选里，就换成新地址的第一个
      const list = remoteModels.get(baseKey()) || presetModels(baseKey());
      if (list.length && !list.includes($('#ai-model').value.trim())) $('#ai-model').value = list[0];
      renderModelPick();
      renderKeyHint();
      renderSums();
      autoLoadModels();
    }, 500);
  });
  $('#ai-models-refresh').addEventListener('click', () => loadModels());
}

if (FEATURES.ai) $('#test-ai').addEventListener('click', async () => {
  const out = $('#ai-result');
  out.textContent = '测试中……';
  try {
    const ai = aiDraft();
    if (!ai.model) throw new Error('请先选择或填写模型。');
    if (!(await ensureAIPermission(ai.base_url))) throw new Error('没有获得访问该地址的权限。');
    await call('testAI', { ai });
    out.textContent = '连接成功。';
  } catch (e) { out.textContent = e.message; }
});

$('#try-btn').addEventListener('click', async () => {
  const out = $('#try-out');
  out.textContent = '生成中……（使用已保存的设置和简历）';
  try {
    const r = await call('tryGreeting', { job: { title: $('#try-title').value, company: $('#try-company').value, jd: $('#try-jd').value } });
    out.textContent = r.greeting
      ? `${r.greeting}\n\n（${r.greeting.length} 字，${r.variant_name || (r.is_ai ? 'AI' : '本地模板')}）${r.note ? '\n' + r.note : ''}`
      : '未生成：' + r.problem;
  } catch (e) { out.textContent = e.message; }
});

// ---------------- 工作台 ----------------
for (const r of document.querySelectorAll('input[name=mode]')) {
  r.addEventListener('change', () => { $('#auto-options').hidden = r.value !== 'auto' || !r.checked; });
}

$('#start').addEventListener('click', async () => {
  $('#start-error').textContent = '';
  const mode = document.querySelector('input[name=mode]:checked').value;
  try {
    await call('start', { mode, maxSend: Number($('#max-send').value), authorized: $('#authorize').checked });
    $('#authorize').checked = false;
    showStart = false;
    go('monitor');
  } catch (e) { $('#start-error').textContent = e.message; }
});
$('#pause').addEventListener('click', () => call('pause').catch(e => alert(e.message)));
$('#resume-run').addEventListener('click', () => call('resume').catch(e => alert(e.message)));
$('#end').addEventListener('click', () => {
  if (confirm('结束本次任务？已发出的消息不会撤回。')) call('end').catch(e => alert(e.message));
});
const newRun = () => { showStart = true; render(currentRun); go('run'); };
$('#new-run').addEventListener('click', newRun);
$('#review-new-run').addEventListener('click', newRun);
$('#find-more').addEventListener('click', () => call('resume').then(() => go('monitor')).catch(e => alert(e.message)));

let currentRun = null;
let showStart = false;

const ACTIVE = new Set(['running', 'paused']);

function render(run) {
  const prev = currentRun;
  if (run?.id !== prev?.id) resultFilter = 'all';
  currentRun = run;
  renderRunPage(run);
  renderMonitor(run);
  // 手动审核的候选岗位准备好后，从监控自动回到投递页审核。
  if (run && prev && prev.id === run.id && prev.status === 'running' && run.status === 'review' && page === 'monitor' &&
      run.shortlist?.some(j => j.status === 'ready')) go('run');
}

function renderRunPage(run) {
  const busy = Boolean(run && ACTIVE.has(run.status) && !showStart);
  $('#busy-card').hidden = !busy;
  if (busy) {
    $('#busy-text').textContent = `${run.mode === 'auto' ? '自动投递' : '手动审核'}任务${STATUS[run.status]}${run.message ? '：' + run.message : '。'}`;
  }
  const reviewing = Boolean(run && run.mode === 'manual' && run.shortlist?.length && !showStart);
  $('#start-card').hidden = busy || (reviewing && run.status === 'review');
  $('#summary-card').hidden = busy && !reviewing;
  $('#review-card').hidden = !reviewing;
  $('#find-more').hidden = !(reviewing && run.status === 'review' && run.groupsDone.length < run.groups.length);
  $('#review-new-run').hidden = !(reviewing && run.status === 'review');
  if (reviewing) renderReview(run);
}

async function renderSummary() {
  if (!settings) return;
  const p = sendPolicy(settings.send);
  let usage = null;
  try { usage = await call('dailyUsage'); } catch { /* 后台未就绪时只显示设置 */ }
  const sf = settings.search_filters;
  const few = (list, n = 4) => list.length > n ? list.slice(0, n).join('、') + ` 等 ${list.length} 个` : list.join('、');
  const greet = FEATURES.ai && settings.ai.enabled ? 'AI 写招呼语' : settings.greeting.source === 'custom' ? '自定义模板轮换' : '智能模板';
  const item = (k, v) => `<div><dt>${esc(k)}</dt><dd>${esc(v || '—')}</dd></div>`;
  $('#summary').innerHTML = [
    item('关键词', few(settings.queries)),
    item('城市', few(settings.cities, 6)),
    item('搜索模式', (sf.active_modes || []).join('、') || '默认'),
    item('发送间隔', `${p.gapMin}–${p.gapMax} 秒`),
    item('每日上限', usage ? `${p.daily} 条（今天已发 ${usage.sent} 条）` : `${p.daily} 条`),
    item('招呼语', greet),
  ].join('');
}

// 运行时间本地计时，不轮询后台，也不重复渲染结果表和日志。
function refreshClock() {
  const r = currentRun;
  if (!r) return;
  const now = Date.now();
  $('#run-elapsed').textContent = r.activeAt == null && r.elapsedMs == null ? '—' : clockText(elapsedMs(r, now));
  const gap = $('#gap-countdown');
  gap.hidden = !(r.status === 'running' && !r.stopping && r.stage === 'gap' && r.gapUntil > now);
  if (!gap.hidden) gap.textContent = `间隔剩余 ${Math.ceil((r.gapUntil - now) / 1000)} 秒`;
  const updated = $('#run-updated');
  const stale = r.status === 'running' && now - Math.max(r.updatedAt, r.gapUntil || 0) > 90000;
  updated.classList.toggle('warn', stale);
  updated.textContent = stale ? '超过 90 秒没有新进展，请检查 BOSS 窗口'
    : r.updatedAt ? `最后更新 ${new Date(r.updatedAt).toLocaleTimeString('zh-CN', { hour12: false })}` : '';
}
setInterval(() => {
  if (page === 'monitor' && !document.hidden && currentRun?.status === 'running') refreshClock();
}, 1000);
document.addEventListener('visibilitychange', () => {
  if (page === 'monitor' && !document.hidden) refreshClock();
});

let resultFilter = 'all';
$('#monitor-filters').addEventListener('click', event => {
  const kind = event.target.closest('button')?.dataset.kind;
  if (kind && currentRun) {
    resultFilter = kind;
    renderResults(currentRun);
  }
});

function renderMonitor(run) {
  const has = Boolean(run);
  $('#monitor-empty').hidden = has;
  for (const id of ['#status-card', '#log-card']) $(id).hidden = !has;
  $('#results-card').hidden = !(has && run.results?.length);
  if (!has) return;
  const status = { pause: '正在暂停', end: '正在结束' }[run.stopping] || STATUS[run.status] || run.status;
  $('#status-title').textContent = `${run.mode === 'auto' ? '自动投递' : '手动审核'} · ${status}${run.status === 'running' && STAGES[run.stage] ? ' · ' + STAGES[run.stage] : ''}`;
  const msg = $('#status-message');
  msg.textContent = run.stopping ? '正在等待当前操作完成，已发出的消息仍会核对结果。' : run.message || '';
  msg.classList.toggle('warn', run.status === 'paused' && run.pausedReason && run.pausedReason !== 'USER_PAUSE');
  $('#pause').hidden = run.status !== 'running';
  $('#pause').disabled = Boolean(run.stopping);
  $('#end').disabled = run.stopping === 'end';
  $('#resume-run').hidden = run.status !== 'paused';
  $('#go-review').hidden = !(run.mode === 'manual' && run.status === 'review' && run.shortlist?.length);
  $('#end').hidden = run.status === 'done';
  $('#new-run').hidden = ACTIVE.has(run.status);
  const s = run.stats || {};
  const auto = run.mode === 'auto';
  const { remaining, searchMs, total, used, kinds, images } = progressOf(run);
  refreshClock();
  const width = (n, max) => `${max ? Math.min(100, n / max * 100) : 0}%`;
  $('#search-count').textContent = `列表搜索 ${run.groupsDone.length} / ${run.groups.length} 组`;
  $('#search-remain').textContent = searchMs && !run.batchTotal
    ? `搜完剩余 ${remaining} 组约需 ${clockText(searchMs)}` : `未搜索 ${remaining} 组`;
  $('#search-bar').style.width = width(run.groupsDone.length, run.groups.length);
  $('#send-meter').hidden = !total;
  $('#quota-count').textContent = `${auto ? '已用名额' : '本批已处理'} ${used} / ${total}`;
  $('#quota-remain').textContent = `${auto ? '剩余名额' : '待处理'} ${Math.max(0, total - used)} 条`;
  $('#progress-bar').style.width = width(used, total);
  const stat = (k, v, tone = '') => `<div class="${v ? tone : ''}"><dt>${k}</dt><dd>${esc(v)}</dd></div>`;
  $('#stats').innerHTML = [
    stat('采集岗位', run.order.length),
    stat('标题通过', run.cands.length),
    stat('已读 JD', s.jds || 0),
    stat('通过筛选', run.shortlist.length),
    stat('确认发送', s.sent || 0, 'ok'),
    stat('文字待核验', s.unverified || 0, 'warn'),
    stat('发送失败', kinds.failed, 'warn'),
    stat('已跳过', kinds.skipped),
  ].join('');
  const notes = [auto ? '文字待核验和发送失败也占用名额。'
    : `已准备 ${run.shortlist.filter(j => j.status === 'ready').length} 条可发送的招呼语。`];
  const unreadable = Object.values(run.processed || {}).filter(status => status === 'unreadable').length;
  const invalid = run.shortlist.filter(j => j.status === 'invalid' || j.status === 'error').length;
  if (unreadable) notes.push(`${unreadable} 份 JD 读取失败。`);
  if (invalid) notes.push(`${invalid} 条招呼语生成失败或未通过校验。`);
  if (images.confirmed || images.uncertain || images.skipped) {
    notes.push(`图片已确认 ${images.confirmed} 条，待核验 ${images.uncertain} 条，未发送 ${images.skipped} 条。`);
  }
  $('#monitor-note').textContent = notes.join(' ');
  const warning = $('#monitor-warning');
  warning.hidden = !kinds.uncertain;
  warning.textContent = `有 ${kinds.uncertain} 条文字或图片待核验，请在 BOSS 聊天记录中核对后再跟进。`;
  renderResults(run);
  $('#log').innerHTML = run.log.slice().reverse().map(l => `<li>${esc(l.t)} ${esc(l.msg)}</li>`).join('');
}

function renderResults(run) {
  const all = run.results || [];
  const results = all.filter(r => resultFilter === 'all' || resultKind(r) === resultFilter).reverse();
  for (const button of document.querySelectorAll('#monitor-filters button')) {
    const active = button.dataset.kind === resultFilter;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', String(active));
  }
  $('#results-empty').hidden = results.length > 0;
  $('#results-count').textContent = resultFilter === 'all' ? `${all.length} 条` : `${results.length} / ${all.length} 条`;
  $('#results-table tbody').innerHTML = results.map(r => `<tr class="${({ sent: 'ok', uncertain: 'warn', failed: 'warn' })[resultKind(r)] || ''}">
    <td>${esc(r.t)}</td><td>${esc(r.company)}</td>
    <td><a href="${BASE}${esc(r.href)}" target="_blank" rel="noopener">${esc(r.title)}</a></td>
    <td>${esc(RESULT_LABELS[r.result] || r.result)}${IMAGE_LABELS[r.image] ? ` <span class="muted">· ${IMAGE_LABELS[r.image]}</span>` : ''}</td></tr>`).join('');
}

const FINAL = new Set(['SENT', 'SENT_UNVERIFIED', 'ALREADY_PRESENT', 'SKIP_ALREADY_CONTACTED', 'SKIP_CLOSED']);

function renderReview(run) {
  const list = $('#review-list');
  if (list.contains(document.activeElement) && document.activeElement.tagName === 'TEXTAREA') return; // 不打断正在编辑的文案
  const jobs = run.shortlist;
  const sendable = jobs.filter(j => j.status === 'ready');
  $('#review-count').textContent = `${jobs.length} 个，可发送 ${sendable.length} 个`;
  const lock = run.status === 'running' || run.status === 'done' || run.mode === 'auto';
  list.innerHTML = jobs.map(j => {
    const done = FINAL.has(j.status);
    const ok = j.status === 'ready';
    const flags = (j.flags || []).map(f => `<span class="badge">${esc(f)}</span>`).join('');
    return `<div class="job ${j.status === 'invalid' ? 'invalid' : ''} ${done ? 'done' : ''}" data-href="${esc(j.href)}">
      <div class="job-head">
        <input type="checkbox" class="pick" ${j.selected && ok ? 'checked' : ''} ${!ok || lock ? 'disabled' : ''}>
        <div>
          <div class="job-title"><a href="${BASE}${esc(j.href)}" target="_blank" rel="noopener">${esc(j.title)}</a> · ${esc(j.company)}
            <span class="badge ${done && j.status !== 'SENT_UNVERIFIED' ? 'ok' : j.status === 'invalid' || j.status === 'SENT_UNVERIFIED' ? 'bad' : ''}">${esc(RESULT_LABELS[j.status] || j.status)}</span>${flags}</div>
          <div class="job-meta">${esc([j.loc, j.salary, j.size, (j.recruit_types || []).join('/'), j.hr_active].filter(Boolean).join(' · '))}</div>
        </div>
      </div>
      <textarea class="greet" rows="3" ${done || lock ? 'readonly' : ''}>${esc(j.greeting || '')}</textarea>
      <div class="row">
        <span class="muted">${(j.greeting || '').length} 字${j.greeting ? ' · ' + esc(j.variant_name || (j.is_ai ? 'AI' : '模板')) : ''}</span>
        ${j.problem ? `<span class="error">${esc(j.problem)}</span>` : ''}
        ${!done && !lock ? '<button class="ghost save-greet">保存修改</button><button class="ghost regen">重新生成</button>' : ''}
      </div>
      <details><summary>查看 JD</summary><p>${esc(j.jd || '')}</p></details>
    </div>`;
  }).join('');
  $('#send-selected').disabled = lock;
}

$('#review-list').addEventListener('click', async ev => {
  const card = ev.target.closest('.job');
  if (!card) return;
  const href = card.dataset.href;
  try {
    if (ev.target.classList.contains('pick')) {
      await call('updateJob', { href, selected: ev.target.checked });
    } else if (ev.target.classList.contains('save-greet')) {
      await call('updateJob', { href, greeting: card.querySelector('.greet').value });
    } else if (ev.target.classList.contains('regen')) {
      ev.target.disabled = true;
      ev.target.textContent = '生成中……';
      await call('regenerate', { href });
    }
  } catch (e) { alert(e.message); }
});

$('#select-all').addEventListener('change', async ev => {
  for (const j of currentRun?.shortlist || []) {
    if (j.status === 'ready' && j.selected !== ev.target.checked) await call('updateJob', { href: j.href, selected: ev.target.checked });
  }
});

$('#send-selected').addEventListener('click', async () => {
  $('#send-error').textContent = '';
  const hrefs = (currentRun?.shortlist || []).filter(j => j.selected && j.status === 'ready').map(j => j.href);
  if (!hrefs.length) { $('#send-error').textContent = '请先勾选岗位。'; return; }
  if (!$('#confirm-send').checked) { $('#send-error').textContent = '请先勾选确认。'; return; }
  if (!confirm(`将给 ${hrefs.length} 位招聘方发送招呼语。发送时插件会把 BOSS 窗口切到前台，请不要操作该窗口。继续？`)) return;
  try {
    await call('sendSelected', { hrefs, confirmed: true });
    $('#confirm-send').checked = false;
    go('monitor');
  } catch (e) { $('#send-error').textContent = e.message; }
});

// ---------------- 记录 ----------------
let period = 'all';
let replyGroup = 'variant';
let detailGroup = null;
let ledgerPage = 0;
let ledgerRows = [];
let archivedRuns = [];
let detailRows = [];
let recordTime = Date.now();
let recordTimer;
let breakdown;
const PAGE_SIZE = 50;
const CHARTS = { funnel: '投递漏斗', drops: '剔除原因', city: '城市', salary: '薪资段', day: '每日发送' };
const GROUPS = {
  variant: ['招呼语来源', 'byVariant'], query: ['搜索关键词', 'byQuery'],
  city: ['城市', 'byCity'], day: ['投递日期', 'byDay'], salary: ['薪资段'],
};
const hoursText = h => (h == null ? '—' : h < 1 ? `${Math.round(h * 60)} 分钟` : h < 48 ? `${h.toFixed(1)} 小时` : `${(h / 24).toFixed(1)} 天`);
const periodLabel = () => $('[data-period].active').textContent;

function renderStats() {
  breakdown = replyStats(ledgerRows, { period, now: recordTime });
  const { total: t, automatic, awaiting, unverified } = breakdown;
  const stat = (name, value, status) => `<div><dt>${name}</dt><dd>${status && value
    ? `<button type="button" data-record-status="${status}" aria-label="查看${name} ${value} 条">${value}</button>`
    : value}</dd></div>`;
  $('#reply-totals').innerHTML = [
    stat('已发送', t.sent, 'sent'), stat('已回复', t.replied, 'replied'), stat('回复率', t.sent ? pct(t.rate) : '—'),
    stat('待跟进 · 满 24 小时', awaiting, 'awaiting'), stat('待核验', unverified, 'unverified'),
    stat('回复用时中位数', hoursText(t.medianHours)),
  ].join('');
  $('#reply-summary').textContent = t.sent
    ? `自动识别 ${automatic} 条回复，手动标记 ${t.replied - automatic} 条。${t.timed} 条有招聘方回复时间，可计算用时。`
    : '所选时段还没有确认发出的招呼语。待核验、历史导入和会话中已有的记录不计入回复率。';
  $('#ledger-pending').hidden = !unverified;
  renderGroups();
}

function renderGroups() {
  const [label, key] = GROUPS[replyGroup];
  $('#reply-period').textContent = periodLabel();
  $('#reply-dimension').textContent = label;
  $('#reply-groups tbody').innerHTML = breakdown[key].map(b => `<tr>
    <td><button type="button" data-record-group="${replyGroup}" data-key="${esc(b.key)}" data-label="${esc(b.label)}">${esc(b.label)}${b.small ? ' *' : ''}</button></td>
    <td class="num">${b.sent}</td><td class="num">${b.replied}</td>
    <td class="num">${pct(b.rate)}</td><td class="num" title="${b.timed} 条有回复时间">${hoursText(b.medianHours)}</td>
    </tr>`).join('') || '<tr><td colspan="5" class="muted">这个时段还没有可对比的投递。</td></tr>';
}

// ---------------- 结果分析 ----------------
function hbars(el, rows, group) {
  const max = Math.max(1, ...rows.map(r => r.value));
  el.innerHTML = rows.length ? rows.map(r => {
    const tag = group ? 'button' : 'div';
    const action = group ? `type="button" data-record-group="${group}" data-key="${esc(r.label)}"` : 'tabindex="0"';
    return `<${tag} class="hbar" ${action} data-tip="${esc(r.label)} · ${r.value}" aria-label="${esc(r.label)} ${r.value}">
      <span class="hbar-label">${esc(r.label)}</span>
      <span class="hbar-track"><span class="hbar-fill" style="width:${(r.value / max) * 100}%"></span><span class="hbar-value">${r.value}</span></span>
    </${tag}>`;
  }).join('') : '<p class="muted">暂无数据。</p>';
}

function columns(el, rows) {
  const max = Math.max(1, ...rows.map(r => r.sent));
  el.innerHTML = rows.length ? rows.map((r, i) => {
    const label = `${r.label} · 已发送 ${r.sent} · 已回复 ${r.replied} · 回复率 ${pct(r.rate)}`;
    const tick = i % Math.ceil(rows.length / 10) === 0 && (i === 0 || rows.length - i > 2);
    return `<button type="button" class="col ${tick ? 'tick' : ''}" data-record-group="day" data-key="${esc(r.label)}" data-tip="${esc(label)}" aria-label="${esc(label)}">
      <span class="col-fill" style="height:${Math.max(2, r.sent / max * 100)}%">
        <span class="col-replies" style="height:${r.rate * 100}%"></span>
        <span class="col-value">${r.sent}</span>
      </span>
      <span class="col-label">${esc(r.label.slice(5))}</span>
    </button>`;
  }).join('') : '<p class="muted">暂无数据。</p>';
}

function renderAnalysis(run, progressOnly = false) {
  const history = run?.id ? upsertHistory(archivedRuns, runSummary(run)) : archivedRuns;
  const a = analyze({ history, ledger: ledgerRows, period, now: progressOnly ? Date.now() : recordTime });
  $('#analysis-runs').textContent = `${a.runs} 个任务`;
  hbars($('#chart-funnel'), a.funnel);
  hbars($('#chart-drops'), a.drops.slice(0, 8));
  if (!progressOnly) {
    hbars($('#chart-city'), a.city.slice(0, 8), 'city');
    hbars($('#chart-salary'), a.salary, 'salary');
    columns($('#chart-day'), breakdown.byDay.slice(0, 30).reverse());
  }
  $('#analysis-table tbody').innerHTML = Object.entries(CHARTS)
    .flatMap(([key, name]) => a[key].map(r => `<tr><td>${name}</td><td>${esc(r.label)}</td><td class="num">${r.value}</td></tr>`)).join('');
}

for (const btn of document.querySelectorAll('[data-period], [data-reply-group]')) {
  btn.addEventListener('click', () => {
    for (const x of btn.parentElement.querySelectorAll('button')) {
      x.classList.toggle('active', x === btn);
      x.setAttribute('aria-pressed', String(x === btn));
    }
    if (btn.dataset.period) {
      period = btn.dataset.period;
      ledgerPage = 0;
      renderLedger();
    } else {
      replyGroup = btn.dataset.replyGroup;
      if (breakdown) renderGroups();
    }
  });
}

function showTip(ev) {
  const mark = ev.target.closest?.('[data-tip]');
  const tip = $('#chart-tip');
  if (!mark) { tip.hidden = true; return; }
  tip.textContent = mark.dataset.tip;
  tip.hidden = false;
  const r = mark.getBoundingClientRect();
  const host = $('#analysis-card').getBoundingClientRect();
  const padding = tip.offsetWidth / 2 + 6;
  tip.style.left = `${Math.max(padding, Math.min(r.left - host.left + r.width / 2, host.width - padding))}px`;
  tip.style.top = `${r.top - host.top - 30}px`;
}
$('#analysis-card').addEventListener('mouseover', showTip);
$('#analysis-card').addEventListener('focusin', showTip);
$('#analysis-card').addEventListener('focusout', () => { $('#chart-tip').hidden = true; });
$('#analysis-card').addEventListener('mouseleave', () => { $('#chart-tip').hidden = true; });

async function renderLedger() {
  const { ledger = [], runHistory = [], run } = await chrome.storage.local.get(['ledger', 'runHistory', 'run']);
  ledgerRows = ledger;
  archivedRuns = runHistory;
  recordTime = Date.now();
  renderStats();
  renderAnalysis(run);
  renderDetails();
  clearTimeout(recordTimer);
  recordTimer = setTimeout(() => {
    if (page === 'records') renderLedger();
  }, Math.max(1, nextRecordsRefresh(ledger, recordTime) - Date.now()));
}

function replyCell(r) {
  if (!isSentRow(r)) return '—';
  const checked = hasReply(r);
  const actual = replyTime(r, recordTime);
  const note = actual ? `招聘方回复于 ${localTime(actual)}`
    : checked ? `标记于 ${localTime(Date.parse(r.replied_at))}` : isAwaiting(r, recordTime) ? '待跟进' : '';
  return `<label class="check"><input type="checkbox" class="replied" ${checked ? 'checked' : ''}
    aria-label="${esc(r.company)} ${esc(r.title)} 已回复">${replyLabel(r)}</label>
    <span class="muted">${esc(note)}</span>`;
}

function renderDetails() {
  const status = $('#ledger-status').value;
  const search = $('#ledger-search').value;
  detailRows = filterRecords(ledgerRows, { period, now: recordTime, status, group: detailGroup, search });
  $('#ledger-group').hidden = !detailGroup;
  if (detailGroup) $('#ledger-group').textContent = `已发送 · ${GROUPS[detailGroup.type][0]} · ${detailGroup.label} ×`;
  $('#ledger-reset').disabled = !detailGroup && status === 'all' && !search;
  $('#ledger-count').textContent = `${periodLabel()} · ${detailRows.length} 条`;
  $('#export-csv').disabled = detailRows.length === 0;
  const pages = Math.ceil(detailRows.length / PAGE_SIZE);
  ledgerPage = Math.max(0, Math.min(ledgerPage, pages - 1));
  $('#ledger-pages').hidden = pages <= 1;
  $('#ledger-prev').disabled = ledgerPage === 0;
  $('#ledger-next').disabled = ledgerPage + 1 >= pages;
  $('#ledger-page').textContent = `第 ${ledgerPage + 1} / ${pages} 页`;
  const rows = detailRows.slice(ledgerPage * PAGE_SIZE, (ledgerPage + 1) * PAGE_SIZE);
  $('#ledger-table tbody').innerHTML = rows.map(r => {
    const jobMeta = [r.loc || r.city, r.salary, r.query].filter(Boolean).map(esc).join(' · ');
    const greeting = r.greeting ? `<details><summary>${esc(variantOf(r).label)}</summary><p>${esc(r.greeting)}</p></details>` : '—';
    return `<tr class="${hasReply(r) ? 'replied' : ''}" data-href="${esc(r.href)}" data-run="${esc(r.run_id ?? '')}">
      <td>${esc(localTime(sentTime(r)) || '—')}</td>
      <td>${esc(r.company)}<br><a href="${BASE}${esc(r.href)}" target="_blank" rel="noopener">${esc(r.title || r.href)}</a><span class="muted">${jobMeta}</span></td>
      <td>${stateOf(r)}<span class="muted">${IMAGE_LABELS[r.image_status] || ''}</span></td>
      <td>${replyCell(r)}</td><td class="greet">${greeting}</td></tr>`;
  }).join('') || '<tr><td colspan="5" class="muted">没有符合当前条件的记录。</td></tr>';
}

function filterDetails() {
  ledgerPage = 0;
  renderDetails();
}

function resetDetails(status = 'all', group = null) {
  detailGroup = group;
  $('#ledger-search').value = '';
  $('#ledger-status').value = status;
  filterDetails();
}

$('#tab-records').addEventListener('click', ev => {
  const b = ev.target.closest('[data-record-group], [data-record-status]');
  if (!b) return;
  const { recordGroup: type, key, label = key, recordStatus } = b.dataset;
  resetDetails(recordStatus, type ? { type, key, label } : null);
  $('#ledger-card').focus({ preventScroll: true });
  $('#ledger-card').scrollIntoView({ block: 'start' });
});
$('#ledger-status').addEventListener('change', filterDetails);
$('#ledger-search').addEventListener('input', filterDetails);
$('#ledger-reset').addEventListener('click', () => resetDetails());
$('#ledger-group').addEventListener('click', () => { detailGroup = null; filterDetails(); });
for (const [id, delta] of [['#ledger-prev', -1], ['#ledger-next', 1]]) {
  $(id).addEventListener('click', () => {
    ledgerPage += delta;
    renderDetails();
    $('#ledger-card').scrollIntoView({ block: 'start' });
  });
}

$('#ledger-table').addEventListener('change', async ev => {
  if (!ev.target.classList.contains('replied')) return;
  const tr = ev.target.closest('tr');
  ev.target.disabled = true;
  try {
    await call('markReply', { href: tr.dataset.href, run_id: tr.dataset.run || null, replied: ev.target.checked });
  } catch (e) { alert(e.message); ev.target.checked = !ev.target.checked; }
  finally { ev.target.disabled = false; }
});

$('#import-ledger').addEventListener('click', async () => {
  const rows = parseLedgerMarkdown($('#ledger-import').value);
  try {
    const added = await call('importLedger', { rows });
    $('#import-result').textContent = `识别 ${rows.length} 条，新增 ${added} 条。`;
  } catch (e) { $('#import-result').textContent = e.message; }
  renderLedger();
});

$('#export-csv').addEventListener('click', () => {
  const blob = new Blob([recordsCsv(detailRows, recordTime)], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `投递记录-${periodLabel()}-${dayKey(recordTime)}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
});

// ---------------- 只读检查 HR 回复 ----------------
const autoReplies = $('#reply-auto');
const checkReplies = $('#reply-check');
const replyProgress = $('#reply-progress');

function showReplyReport(report) {
  if (!report) return;
  const time = new Date(report.at).toLocaleString('zh-CN', { hour12: false });
  const summary = !report.checked ? '请先在 BOSS 直聘打开聊天页'
    : report.no_chat === report.checked ? '请在聊天页点开具体会话'
    : `检查了 ${report.checked} 个聊天页，新增 ${report.added} 条回复`;
  const notes = [report.blocked && '请先登录或完成验证', report.ambiguous && '部分会话无法唯一匹配',
    report.unavailable && '部分页面无法读取，请刷新聊天页'].filter(Boolean);
  replyProgress.textContent = [time, summary, ...notes].join(' · ');
}

async function refreshReplyOptions() {
  const data = await chrome.storage.local.get(['autoReplies', 'replyReport']);
  autoReplies.checked = data.autoReplies === true;
  showReplyReport(data.replyReport);
  autoReplies.disabled = checkReplies.disabled = false;
}

async function runReplyCheck(toggle) {
  autoReplies.disabled = checkReplies.disabled = true;
  replyProgress.textContent = toggle && !autoReplies.checked ? '正在关闭自动识别…' : '正在核对已打开的聊天页…';
  try {
    if (toggle) await call('setAutoReplies', { enabled: autoReplies.checked });
    else await call('checkReplies');
    await refreshReplyOptions();
    if (toggle && !autoReplies.checked) replyProgress.textContent = '自动识别已关闭';
  } catch (error) {
    await refreshReplyOptions();
    replyProgress.textContent = error.message;
  }
}
autoReplies.addEventListener('change', () => runReplyCheck(true));
checkReplies.addEventListener('click', () => runReplyCheck(false));
refreshReplyOptions();

// ---------------- 同步状态 ----------------
chrome.storage.onChanged.addListener(changes => {
  if (changes.autoReplies) autoReplies.checked = changes.autoReplies.newValue === true;
  if (changes.replyReport) showReplyReport(changes.replyReport.newValue);
  if (changes.run) {
    if (changes.run.newValue && changes.run.oldValue?.id !== changes.run.newValue.id) showStart = false;
    render(changes.run.newValue);
  }
  if (page === 'records') {
    if (changes.ledger || changes.runHistory) renderLedger();
    else if (changes.run) renderAnalysis(changes.run.newValue, true);
  }
  if (changes.ledger && page === 'run') renderSummary();
});

(async () => {
  await loadSettings();
  const { run } = await chrome.storage.local.get('run');
  showStart = !run || run.status === 'done';
  render(run);
  // 首次使用先设置；有进行中的任务直接看监控；待审核的回到投递页。
  if (!settingsReady()) go('settings');
  else if (run && ACTIVE.has(run.status)) go('monitor');
  else go('run');
})();
