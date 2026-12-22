// 后台编排：搜索 → 标题初筛 → 读 JD → 规则筛选 → 写招呼语 → 审核或自动发送。
// 进度随时写入 chrome.storage.local，浏览器或插件重启后恢复为「已暂停」，不会自行发送。
import { BASE, fallbackOptions, groupPlan, parseConditions, searchUrl, sendPolicy, withDefaults } from './lib/defaults.js';
import { compileRules, judge, titleRejection } from './lib/filter.js';
import { FEATURES } from './lib/edition.js';
import { aiGreeting, chat, listModels, pickTemplates, renderTemplate, templateGreeting, validate } from './lib/greeting.js';
import { sentOnDay, variantOf } from './lib/stats.js';
import { markManual, replyWatcher } from './lib/replies.js';
import { sendWecom, summaryText, validWebhook } from './lib/notify.js';
import { runSummary, upsertHistory } from './lib/analytics.js';
import { ACTION_STOPS, NO_ATTEMPT, PAGE_RESULTS, RESUMABLE, autoBacklog, queuedSendable, reconcileInterrupted, stopClock } from './lib/monitor.js';
import { imageMatches } from './lib/image.js';
import * as rules from './lib/rules.js';

const FINAL = new Set(['SENT', 'SENT_UNVERIFIED', 'ALREADY_PRESENT']);
const STOP_MESSAGES = {
  CAPTCHA_STOP: 'BOSS 要求安全验证。请在 BOSS 窗口里手动完成验证，再点「继续」。',
  LOGIN_REQUIRED: '需要登录 BOSS 直聘。请在 BOSS 窗口里登录，再点「继续」。',
  PAGE_TIMEOUT: 'BOSS 页面一直在加载，已保留进度，请稍后点「继续」。',
  QUOTA_OUT: '今天的沟通次数已用完，明天再继续。',
  DAILY_LIMIT: '今天已达到设置里的每日发送上限，明天再继续。',
  USER_PAUSE: '已暂停。',
};
export const RESULT_LABELS = {
  SENT: '已发送', SENT_UNVERIFIED: '待核验', ALREADY_PRESENT: '会话中已有全文', SKIP_ALREADY_CONTACTED: '已联系过，跳过',
  SKIP_CLOSED: '职位已关闭', SKIP_NO_BTN: '没有沟通按钮', SKIP_GUARD_JOBPAGE: '岗位页核对失败', SKIP_GUARD_CHAT: '聊天对象核对失败',
  FAIL_NO_INPUT: '聊天框未打开', INPUT_UNVERIFIED: '草稿未确认', ...STOP_MESSAGES,
};

const sleep = ms => new Promise(r => setTimeout(r, ms));
const now = () => new Date().toLocaleString('zh-CN', { hour12: false });
const jitter = (base, spread = 0.5) => base * (1 + Math.random() * spread);
const guardOf = company => String(company || '').replace(/[.…]+$/, '').trim();

class Pause extends Error {
  constructor(code, detail) {
    super(detail || STOP_MESSAGES[code] || code);
    this.code = code;
  }
}

// ---------------- 存储 ----------------
const store = {
  get: async (key, fallback) => (await chrome.storage.local.get(key))[key] ?? fallback,
  set: (key, value) => chrome.storage.local.set({ [key]: value }),
};
const loadSettings = async () => withDefaults(await store.get('settings', {}));

let run = null; // 当前任务，内存中的副本
let lastSave = 0;
async function saveRun(force = false) {
  if (!run) return;
  if (!force && Date.now() - lastSave < 800) return;
  run.updatedAt = lastSave = Date.now();
  await store.set('run', run);
}
async function loadRun() {
  if (!run) run = await store.get('run', null);
  if (!run) throw new Error('当前没有任务。');
  return run;
}
function log(msg) {
  if (!run) return;
  run.log.push({ t: now(), msg });
  if (run.log.length > 400) run.log.splice(0, run.log.length - 400);
  run.message = msg;
}

// 阶段切换立即推送，长时间等待时不依赖下一条日志触发刷新。
function stage(name, message, record = false) {
  run.stage = name;
  if (record) log(message);
  else run.message = message;
  return saveRun(true);
}

// ---------------- 保活 ----------------
// MV3 后台闲置约 30 秒会被回收。运行期间定期调用扩展 API 保持活跃。
let keepAlive = null;
function setKeepAlive(on) {
  if (on && !keepAlive) keepAlive = setInterval(() => chrome.runtime.getPlatformInfo(), 20000);
  if (!on && keepAlive) { clearInterval(keepAlive); keepAlive = null; }
}

// ---------------- 标签页 ----------------
async function workTab(focus = false) {
  let tab = null;
  if (run?.tabId) tab = await chrome.tabs.get(run.tabId).catch(() => null);
  if (!tab) {
    const stored = await store.get('workTabId', null);
    if (stored) tab = await chrome.tabs.get(stored).catch(() => null);
  }
  if (!tab) {
    const win = await chrome.windows.create({ url: BASE + '/web/geek/job', focused: focus, width: 1280, height: 900 });
    tab = win.tabs[0];
    await waitLoaded(tab.id);
  }
  await store.set('workTabId', tab.id);
  if (run) run.tabId = tab.id;
  if (focus) {
    await chrome.windows.update(tab.windowId, { focused: true }).catch(() => {});
    await chrome.tabs.update(tab.id, { active: true }).catch(() => {});
  }
  return tab.id;
}

async function waitLoaded(tabId, timeout = 30000) {
  const end = Date.now() + timeout;
  await sleep(300);
  while (Date.now() < end) {
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab) return false;
    if (tab.status === 'complete') return true;
    await sleep(300);
  }
  return false;
}

async function navigate(tabId, url) {
  await chrome.tabs.update(tabId, { url });
  await waitLoaded(tabId);
  await sleep(1200);
}

/** 在页面里执行 content.js 的一个函数。出错返回 {error}，调用方决定是否重试（点击类动作从不重试）。 */
async function exec(tabId, name, arg = null) {
  const call = () => chrome.scripting.executeScript({
    target: { tabId },
    func: (n, a) => (globalThis.__bossAgent ? globalThis.__bossAgent[n](a) : { missing: true }),
    args: [name, arg],
  });
  try {
    let [res] = await call();
    if (res?.result?.missing) {
      await chrome.scripting.executeScript({ target: { tabId }, files: ['content.js'] });
      [res] = await call();
    }
    return res?.result ?? { error: 'empty' };
  } catch (e) {
    return { error: String(e?.message || e) };
  }
}

function stopFor(guard) {
  return PAGE_RESULTS[guard] || null;
}

// ---------------- 暂停控制 ----------------
let pauseRequested = false;
let endRequested = false;
let running = false;
const checkPause = () => { if (pauseRequested) throw new Pause('USER_PAUSE'); };
async function wait(seconds) {
  let left = seconds * 1000;
  while (left > 0) {
    checkPause();
    const step = Math.min(500, left);
    await sleep(step);
    left -= step;
  }
}

// ---------------- 账本（跨轮去重、回复统计） ----------------
async function ledger() {
  return store.get('ledger', []);
}
// 账本的读改写串行执行，避免发送记录和「标记回复」同时写入时互相覆盖。
let ledgerChain = Promise.resolve();
function updateLedger(fn) {
  const next = ledgerChain.then(async () => {
    const rows = await ledger();
    const out = await fn(rows);
    await store.set('ledger', rows);
    return out;
  });
  ledgerChain = next.catch(() => {});
  return next;
}
function saveLedgerEntry(entry) {
  return updateLedger(rows => {
    const i = rows.findIndex(r => r.href === entry.href && r.run_id === entry.run_id);
    // 附图回执等后续更新必须保留已识别的回复及用户的撤销决定。
    if (i >= 0) rows[i] = { ...rows[i], ...entry };
    else rows.push(entry);
  });
}
async function dedupContext(settings) {
  const rows = await ledger();
  return {
    sentHrefs: new Set(rows.map(r => r.href)),
    contactedCompanies: new Set(rows.map(r => r.company).filter(Boolean)),
    excluded: settings.exclude_companies || [],
  };
}

// ---------------- 采集 ----------------
async function collectGroups(settings, tabId) {
  const pending = run.groups.filter(g => !run.groupsDone.includes(g.key));
  const limit = settings.pace.max_groups || 12;
  let done = 0;
  for (const group of pending) {
    if (done >= limit) break;
    checkPause();
    const started = Date.now();
    await stage('collect', `搜索 ${group.mode || '默认'} · ${group.query} · ${group.city}（${run.groupsDone.length + 1}/${run.groups.length}）`, true);
    await navigate(tabId, searchUrl(group.query, group.code, group.params));
    let rows = [];
    let guard = '';
    for (let i = 0; i < 6; i++) {
      checkPause();
      const res = await exec(tabId, 'scanCards');
      guard = res.guard || '';
      if (guard && guard !== 'loading') break;
      rows = res.rows || [];
      if (rows.length || res.empty) break;
      await sleep(1500);
    }
    const stop = stopFor(guard);
    if (stop) throw new Pause(stop);
    let added = 0;
    for (const row of rows) {
      if (!row.href || !(row.loc || '').includes(group.city === '全国' ? '' : group.city)) continue; // 错误城市码会静默返回别的城市
      if (run.pool[row.href]) continue;
      run.pool[row.href] = { ...row, city: group.city, query: group.query, mode: group.mode };
      run.order.push(row.href);
      added++;
    }
    run.groupsDone.push(group.key);
    run.stats.cards += rows.length;
    const delay = jitter(settings.pace.nav_seconds || 8);
    run.searchSamples = (run.searchSamples || 0) + 1;
    run.searchMs = (run.searchMs || 0) + Math.max(0, Date.now() - started) + delay * 1000;
    log(`  卡片 ${rows.length} 个，新增 ${added} 个，累计 ${run.order.length} 个`);
    await saveRun(true);
    done++;
    await wait(delay);
  }
}

function filterTitles(settings, res, ctx) {
  for (const href of run.order) {
    if (run.titleChecked[href]) continue;
    const card = run.pool[href];
    const why = titleRejection(card, settings, res, ctx);
    run.titleChecked[href] = why || 'ok';
    if (why) run.drops.push({ href, company: card.company, title: card.title, why, stage: 'title' });
    else run.cands.push(href);
  }
  const campus = res.campus;
  // 实习/校招信号强、招聘者活跃的先读。
  run.cands.sort((a, b) => {
    const A = run.pool[a]; const B = run.pool[b];
    return (rules.hrPriority(B.hr_active) - rules.hrPriority(A.hr_active)) ||
      (rules.priority(B, campus) - rules.priority(A, campus));
  });
}

// ---------------- 读 JD ----------------
async function readDetail(tabId, href, settings) {
  await navigate(tabId, BASE + href);
  let res = {};
  for (let i = 0; i < 4; i++) {
    res = await exec(tabId, 'readDetail');
    const stop = stopFor(res.guard);
    if (stop && res.guard !== 'loading') throw new Pause(stop);
    if (!res.guard && res.path === href && (res.jd || res.closed)) break;
    await sleep(1500);
  }
  if (res.guard === 'loading') throw new Pause('PAGE_TIMEOUT');
  await wait(jitter(settings.pace.detail_seconds || 6));
  return res.path === href ? res : null;
}

// ---------------- 写招呼语 ----------------
/** 各自定义模板已使用的次数（历史发送 + 本轮已生成），用于轮换。 */
async function templateUsage() {
  const usage = {};
  const add = key => { if (key?.startsWith('tpl:')) usage[key.slice(4)] = (usage[key.slice(4)] || 0) + 1; };
  for (const r of await ledger()) if (!r.imported && !r.existing) add(variantOf(r).key);
  for (const j of run?.shortlist || []) add(j.variant);
  return usage;
}

async function draft(job, settings, resume) {
  if (FEATURES.ai && settings.ai.enabled) {
    const out = await aiGreeting(job, resume, settings);
    return { greeting: out.greeting, problem: out.problem, is_ai: true, variant: 'ai', variant_name: 'AI 招呼语' };
  }
  let note = '';
  if (settings.greeting.source === 'custom') {
    const tried = [];
    for (const t of pickTemplates(settings.greeting.templates, await templateUsage())) {
      const name = t.name || '自定义模板';
      const text = renderTemplate(t.text, job, resume);
      if (!text) { tried.push(`${name}：没有可引用的匹配技能`); continue; }
      const problem = validate(text, resume, settings.greeting, { minChars: 10 });
      if (!problem) return { greeting: text, problem: '', is_ai: false, variant: 'tpl:' + t.id, variant_name: name };
      tried.push(`${name}：${problem}`);
    }
    note = tried.length ? `自定义模板都不可用（${tried.join('；')}），已改用智能模板。` : '没有启用的自定义模板，已改用智能模板。';
  }
  const greeting = templateGreeting(job, resume, settings.greeting);
  return { greeting, problem: greeting ? '' : '模板文案为空或过长', is_ai: false, variant: 'smart', variant_name: '智能模板', note };
}

// ---------------- 发送（严格串行） ----------------
function trackPopups(openerId) {
  const tabs = [];
  const listener = tab => { if (tab.openerTabId === openerId) tabs.push(tab.id); };
  chrome.tabs.onCreated.addListener(listener);
  return { tabs, stop: () => chrome.tabs.onCreated.removeListener(listener) };
}

class ChatNavigator {
  constructor(item, tabId) {
    this.item = item;
    this.href = item.href;
    this.guard = guardOf(item.company);
    this.greeting = item.greeting;
    this.workTab = tabId;
    this.tab = tabId;
    this.popups = null;
    this.confirmed = false;
  }

  args(extra = {}) {
    return { href: this.href, guard: this.guard, greeting: this.greeting, confirmed: this.confirmed, ...extra };
  }

  /** 聊天可能在本页弹出，也可能新开一个由岗位页打开的标签页。只跟随这一个新标签。 */
  async target() {
    if (!this.popups || !this.popups.tabs.length) return 'READY';
    if (this.popups.tabs.length > 1) return 'SKIP_GUARD_CHAT';
    const tab = await chrome.tabs.get(this.popups.tabs[0]).catch(() => null);
    if (!tab) return 'SKIP_GUARD_CHAT';
    if (!tab.url || tab.url === 'about:blank' || tab.status !== 'complete') return 'WAIT';
    if (!/^https:\/\/([\w-]+\.)?zhipin\.com\//.test(tab.url)) return 'SKIP_GUARD_CHAT';
    if (this.tab !== tab.id) {
      this.tab = tab.id;
      await chrome.tabs.update(tab.id, { active: true }).catch(() => {});
    }
    return 'READY';
  }

  async state() {
    const res = await exec(this.tab, 'chatState', this.args());
    if (res.guard) return { pageStop: stopFor(res.guard), loading: res.guard === 'loading' };
    if (res.error || res.result) return {};
    return res;
  }

  async button(continuing, click) {
    const res = await exec(this.workTab, 'jobButton', this.args({ continuing, click }));
    if (res.guard) return stopFor(res.guard) || 'SKIP_GUARD_JOBPAGE';
    if (res.error) return click ? '' : 'UNAVAILABLE'; // 点击后页面跳转会丢失返回值
    return res.result === 'WRONG_CHAT' ? 'SKIP_GUARD_JOBPAGE' : res.result;
  }

  async open(continuing, recordOpen) {
    this.confirmed = false;
    this.tab = this.workTab;
    if (!/^\/job_detail\/[\w.~-]+\.html$/.test(this.href)) return 'SKIP_GUARD_JOBPAGE';
    if (pauseRequested) return 'USER_PAUSE';
    await navigate(this.workTab, BASE + this.href);
    let action = 'UNAVAILABLE';
    for (let i = 0; i < 4; i++) {
      if (pauseRequested) return 'USER_PAUSE';
      action = await this.button(continuing, false);
      if (action !== 'UNAVAILABLE') break;
      await sleep(2000);
    }
    if (action === 'OPEN_READY') {
      if (pauseRequested) return 'USER_PAUSE';
      const cancel = continuing ? null : await recordOpen(this.href);
      this.popups?.stop();
      this.popups = trackPopups(this.workTab);
      action = await this.button(continuing, true);
      if (ACTION_STOPS.has(action) && cancel) await cancel();
      if (!action) action = 'OPENED';
    }
    if (action !== 'OPENED') {
      if (continuing && (action === 'UNAVAILABLE' || action === 'NOT_CONTINUING')) return 'FAIL_NO_INPUT';
      return { UNAVAILABLE: 'SKIP_NO_BTN' }[action] || action || 'OPEN_UNVERIFIED';
    }
    return this.awaitInput(continuing);
  }

  async awaitInput(continuing) {
    let quotaDismissed = false;
    let mismatch = false;
    let hint = '';
    let stableSince = Date.now();
    let state = {};
    let target = 'READY';
    const deadline = Date.now() + 30000;
    for (let i = 0; i < 60; i++) {
      if (pauseRequested) return 'USER_PAUSE';
      target = await this.target();
      if (target !== 'READY' && target !== 'WAIT') return target;
      state = target === 'READY' ? await this.state() : {};
      if (state.pageStop && !state.loading) return state.pageStop;
      if (state.outOfQuota) return 'QUOTA_OUT';
      const observed = !continuing && !mismatch ? state.reopen || '' : '';
      if (observed !== hint) { hint = observed; stableSince = Date.now(); }
      if (state.confirm && !this.confirmed) {
        this.confirmed = true;
        const r = await exec(this.tab, 'clickConfirm', this.args());
        if (r.guard && stopFor(r.guard) && r.guard !== 'loading') return stopFor(r.guard);
      } else if (state.quota && !quotaDismissed) {
        quotaDismissed = true;
        const r = await exec(this.tab, 'dismissQuota', this.args());
        if (r.guard && stopFor(r.guard) && r.guard !== 'loading') return stopFor(r.guard);
      } else if (state.ready && !state.dialog) {
        // 确认弹窗下面可能还留着上一家公司的输入框。
        if (!(state.atJob && (continuing || this.confirmed))) {
          if (state.matches) return 'CHAT_READY';
          mismatch = true;
        }
      }
      if (hint && Date.now() - stableSince >= 3000) return 'REOPEN_' + hint.toUpperCase();
      if (Date.now() >= deadline) break;
      await sleep(500);
    }
    if (target === 'WAIT' || state.loading) return 'PAGE_TIMEOUT';
    if (mismatch || state.dialog || state.hasInput) return 'SKIP_GUARD_CHAT';
    return 'FAIL_NO_INPUT';
  }

  async write(click) {
    const res = await exec(this.tab, 'write', this.args({ click }));
    if (res.guard) return stopFor(res.guard) || 'WRONG_CHAT';
    if (res.error) return click ? '' : 'INPUT_UNVERIFIED';
    return res.result;
  }

  async close(closeTab) {
    this.popups?.stop();
    if (closeTab && this.tab !== this.workTab) {
      const tab = await chrome.tabs.get(this.tab).catch(() => null);
      if (tab && /\/chat(\/|$|\?)/.test(new URL(tab.url).pathname)) await chrome.tabs.remove(this.tab).catch(() => {});
    }
  }
}

/** 打开聊天前先查账本：已投过的岗位或已联系过的公司，不点「立即沟通」。 */
async function alreadyContacted(item, settings) {
  const ctx = await dedupContext(settings);
  return ctx.sentHrefs.has(item.href) || ctx.contactedCompanies.has(item.company) ||
    ctx.excluded.some(c => c && String(item.company || '').includes(c));
}

async function deliver(item, tabId, settings) {
  const chatNav = new ChatNavigator(item, tabId);
  let result = '';
  try {
    result = await attempt(item, chatNav, settings);
    return result;
  } finally {
    // 需要人处理的停止（验证、登录、次数用完）保留页面；其余结果都关掉弹出的聊天标签页。
    await chatNav.close(!pauseRequested && !RESUMABLE.has(result));
  }
}

async function attempt(item, chatNav, settings) {
  if (await alreadyContacted(item, settings)) return 'SKIP_ALREADY_CONTACTED';
  const entry = {
    run_id: run.id, href: item.href, company: item.company, title: item.title, loc: item.loc,
    greeting: item.greeting, is_ai: item.is_ai, variant: item.variant, variant_name: item.variant_name,
    query: item.query, mode: item.mode, city: item.city, salary: item.salary, verified: null,
  };
  const recordOpen = async href => {
    run.openCheckpoints[href] = true;
    await saveRun(true);
    return async () => { delete run.openCheckpoints[href]; await saveRun(true); };
  };
  let continuing = Boolean(run.openCheckpoints[item.href]);
  let status = await chatNav.open(continuing, recordOpen);
  const reopen = { REOPEN_LIGHT: '识别到简化聊天框', REOPEN_CHANGED: '沟通入口已切换但聊天框未打开',
    REOPEN_STAYED: '确认后仍停在岗位页', FAIL_NO_INPUT: '等待聊天框超时' };
  if (reopen[status] && !continuing && run.openCheckpoints[item.href]) {
    if (pauseRequested) return 'USER_PAUSE';
    log(`${item.company} · ${reopen[status]}，从本岗位的「继续沟通」入口重试一次`);
    await saveRun(true);
    await chatNav.close(false);
    continuing = true;
    await sleep(3000);
    status = await chatNav.open(true, recordOpen);
  }
  if (status !== 'CHAT_READY') return status;

  await stage('fill', `${item.company} · ${item.title}`);
  if (pauseRequested) return 'USER_PAUSE';
  const filled = await chatNav.write(false);
  if (filled === 'ALREADY_PRESENT') {
    await saveLedgerEntry({ ...entry, verified: true, existing: true });
    return 'ALREADY_PRESENT';
  }
  if (RESUMABLE.has(filled)) return filled;
  if (filled !== 'FILLED') return filled === 'WRONG_CHAT' ? 'SKIP_GUARD_CHAT' : 'INPUT_UNVERIFIED';

  if (pauseRequested) return 'USER_PAUSE';
  // 点击发送前再查一次：打开聊天的这几秒里，别处（另一个窗口、Python 工作台导入）可能已经联系过。
  if (await alreadyContacted(item, settings)) return 'SKIP_ALREADY_CONTACTED';
  // 先记一条「待核验」再点击：即使插件中途被关闭，也不会重复发送。
  entry.sent_at = now();
  entry.ts = Date.now();
  entry.verified = false;
  await saveLedgerEntry(entry);
  await sleep(1500); // 发送按钮由 Vue 异步启用
  let action = '';
  for (let i = 0; i < 5; i++) {
    action = pauseRequested ? 'USER_PAUSE' : await chatNav.write(true);
    if (action !== 'SEND_DISABLED') break;
    await sleep(1000);
  }
  if (action === 'ALREADY_PRESENT') {
    await saveLedgerEntry({ ...entry, verified: true, existing: true, sent_at: undefined });
    return action;
  }
  if (['WRONG_CHAT', 'DRAFT_CHANGED', 'SEND_DISABLED'].includes(action) || RESUMABLE.has(action)) {
    await removeLedgerEntry(entry);
    return RESUMABLE.has(action) ? action : 'NOT_SENT_' + action;
  }
  if (action !== 'CLICKED') return 'SENT_UNVERIFIED';

  await stage('echo', `${item.company} · ${item.title}`);
  for (let i = 0; i < 4; i++) {
    await sleep(2000);
    const state = await chatNav.state();
    if (state.pageStop && !state.loading) return 'SENT_UNVERIFIED';
    if (state.matches && state.hasGreeting) {
      entry.verified = true;
      await saveLedgerEntry(entry);
      // 文字确认发出后才附图；图片失败不影响「已发送」。
      const image = await sendImage(item, chatNav, settings);
      if (image) {
        entry.image_status = image;
        item.image_status = image;
        await saveLedgerEntry(entry);
      }
      return 'SENT';
    }
  }
  return 'SENT_UNVERIFIED';
}

/** 在同一会话里上传一次图片简历，读到回显才算确认。返回 confirmed / uncertain / skipped，未开启时返回空串。 */
async function sendImage(item, chatNav, settings) {
  if (!settings.send.attach_image) return '';
  await stage('image', `${item.company} · ${item.title} · 文字已确认`);
  const img = await store.get('resumeImage', null);
  if (!img?.data || pauseRequested) return 'skipped';
  if (!imageMatches(run.imageDigest, img)) {
    log(`${item.company} · 图片简历在本批开始后被更换或删除，本条不附发图片。`);
    return 'skipped';
  }
  const up = await exec(chatNav.tab, 'attachImage', chatNav.args({ mime: img.mime, ext: img.ext, data: img.data }));
  if (up.guard) {
    const stop = stopFor(up.guard);
    if (stop && up.guard !== 'loading') item.pauseAfter = stop;
    return 'skipped';
  }
  if (up.result !== 'UPLOADED') return up.error ? 'uncertain' : 'skipped';
  let ready = 0;
  for (let i = 0; i < 18; i++) {
    await sleep(1000);
    const st = await exec(chatNav.tab, 'imageState', chatNav.args({ baseline: up.baseline }));
    if (st.guard) {
      const stop = stopFor(st.guard);
      if (stop && st.guard !== 'loading') { item.pauseAfter = stop; return 'uncertain'; }
      continue;
    }
    if (st.result === 'FAILED' || st.result === 'SKIP') break;
    ready = st.result === 'VISIBLE' ? ready + 1 : 0;
    if (ready >= 3) return 'confirmed';
  }
  return 'uncertain';
}

const IMAGE_LABELS = { confirmed: '图片已发送', uncertain: '图片待核验', skipped: '图片未发送' };

function removeLedgerEntry(entry) {
  return updateLedger(rows => {
    const i = rows.findIndex(r => r.href === entry.href && r.run_id === entry.run_id);
    if (i >= 0) rows.splice(i, 1);
  });
}

async function dailyLeft(settings) {
  return sendPolicy(settings.send).daily - sentOnDay(await ledger());
}

async function sendOne(item, settings) {
  if (await dailyLeft(settings) <= 0) throw new Pause('DAILY_LIMIT');
  const tabId = await workTab(true); // 聊天框在后台标签页里可能不渲染
  await stage('send', `正在联系 ${item.company} · ${item.title}`, true);
  const result = await deliver(item, tabId, settings);
  const short = result.split(' ')[0];
  item.status = short;
  if (short !== 'USER_PAUSE') {
    run.results.push({ href: item.href, company: item.company, title: item.title, result: short, image: item.image_status || '', t: now() });
  }
  if (short === 'SENT') run.stats.sent++;
  if (short === 'SENT_UNVERIFIED') run.stats.unverified++;
  // 进入发送流程后，失败或待核验也占用本轮名额；未动作的跳过和暂停不占。
  if (!RESUMABLE.has(short) && !NO_ATTEMPT.has(short)) run.stats.attempts++;
  // 结果和手动发送队列在同一次存盘中更新。已完成的岗位即使触发后续暂停也不会再次进入队首。
  if (!RESUMABLE.has(short) && run.queue?.[0] === item.href) run.queue.shift();
  run.stage = 'result';
  log(`${item.company} · ${RESULT_LABELS[short] || short}${short === 'SENT' && IMAGE_LABELS[item.image_status] ? ' · ' + IMAGE_LABELS[item.image_status] : ''}`);
  await saveRun(true);
  if (item.pauseAfter) {
    const code = item.pauseAfter;
    delete item.pauseAfter;
    throw new Pause(code);
  }
  if (RESUMABLE.has(short)) throw new Pause(short);
  const recent = run.results.slice(-3).map(r => r.result);
  if (recent.length === 3 && recent.every(r => r.startsWith('SKIP_GUARD') || r === 'FAIL_NO_INPUT')) {
    throw new Pause('USER_PAUSE', '连续 3 条无法打开或核对聊天，已暂停。请检查 BOSS 窗口是否被遮挡或页面改版。');
  }
  return short;
}

// ---------------- 主流程 ----------------
/** 生成招呼语。自动投递时 AI 失败就暂停（不改发模板），岗位标为 error，恢复后重新生成。 */
async function draftJob(job, settings, resume, auto) {
  try {
    Object.assign(job, await draft(job, settings, resume));
    job.drafted = job.greeting;
    if (job.note) log(job.note);
  } catch (e) {
    if (auto) { job.status = 'error'; job.problem = e.message; await saveRun(true); throw new Pause('USER_PAUSE', 'AI 招呼语生成失败，已暂停（不会改发模板）：' + e.message); }
    job.problem = e.message;
  }
  job.status = job.greeting && !job.problem ? 'ready' : 'invalid';
  job.selected = job.status === 'ready';
  await saveRun(true);
}

async function processCandidates(settings, resume, res, tabId) {
  const auto = run.mode === 'auto';
  const reviewTarget = settings.pace.jd_per_batch || 30;
  if (auto) {
    // 暂停前已通过筛选、还没发出的岗位先处理（打开过聊天的会走「继续沟通」入口，AI 失败的重新生成）。
    for (const job of run.shortlist) {
      if (run.stats.attempts >= run.maxSend) return 'quota';
      const next = autoBacklog(job);
      if (!next) continue;
      checkPause();
      if (next === 'draft') {
        await stage('draft', `重新生成招呼语：${job.company} · ${job.title}`, true);
        await draftJob(job, settings, resume, true);
        if (job.status !== 'ready') continue;
      }
      await sendOne(job, settings);
      if (run.stats.attempts < run.maxSend) await sendGap(settings);
    }
  }
  for (const href of run.cands) {
    checkPause();
    if (auto && run.stats.attempts >= run.maxSend) return 'quota';
    if (!auto && run.shortlist.filter(j => !FINAL.has(j.status) && !NO_ATTEMPT.has(j.status)).length >= reviewTarget) return 'quota';
    if (run.processed[href]) continue;
    const card = run.pool[href];
    if (!run.details[href]) {
      await stage('read', `读取 JD：${card.company} · ${card.title}`, true);
      const detail = await readDetail(tabId, href, settings);
      if (!detail) { run.processed[href] = 'unreadable'; continue; }
      run.details[href] = { jd: detail.jd, size: detail.size, salary: detail.salary, badges: detail.badges,
        hr_active: detail.hr_active, closed: detail.closed };
      run.stats.jds++;
    }
    let { why, extra } = judge(card, run.details[href], settings, res);
    if (!why && settings.one_job_per_company_per_round && run.shortlist.some(j => j.company === card.company)) {
      why = 'dup_company_this_round';
    }
    if (why) {
      run.processed[href] = 'drop';
      run.drops.push({ href, company: card.company, title: card.title, why, stage: 'jd' });
      await saveRun();
      continue;
    }
    const job = { ...card, ...extra, href, status: 'drafting' };
    run.shortlist.push(job);
    run.processed[href] = 'keep';
    await stage('draft', `通过筛选，生成招呼语：${card.company} · ${card.title}`, true);
    await draftJob(job, settings, resume, auto);
    if (auto && job.status === 'ready') {
      await sendOne(job, settings);
      if (run.stats.attempts < run.maxSend) await sendGap(settings);
    }
  }
  return 'exhausted';
}

async function sendGap(settings) {
  if (!run.gapUntil) {
    const { gapMin, gapMax } = sendPolicy(settings.send);
    run.gapUntil = Date.now() + Math.ceil((gapMin + Math.random() * (gapMax - gapMin)) * 1000);
  }
  if (run.gapUntil > Date.now()) {
    await stage('gap', '间隔结束后继续处理剩余岗位。');
    await wait((run.gapUntil - Date.now()) / 1000);
  }
  delete run.gapUntil;
}

async function mainLoop() {
  if (running) return;
  running = true;
  pauseRequested = false;
  endRequested = false;
  setKeepAlive(true);
  try {
    if (run.status === 'review' && !run.queue?.length) delete run.batchTotal;
    run.activeAt = Date.now();
    run.status = 'running';
    run.pausedReason = '';
    await stage('setup', '正在准备本轮任务。');
    const settings = await loadSettings();
    const resume = await store.get('resume', '');
    const res = compileRules(settings);
    const tabId = await workTab(false);
    if (run.gapUntil) await sendGap(settings);
    checkPause();

    if (run.queue?.length || run.batchTotal) {
      // 手动审核后确认发送的队列
      while (run.queue.length) {
        checkPause();
        const href = run.queue[0];
        const job = run.shortlist.find(j => j.href === href);
        if (job && !FINAL.has(job.status) && !queuedSendable(job)) {
          run.queue.shift();
          log(`${job.company} · 确认后被取消勾选或文案有改动，本条未发送，需要重新确认。`);
          await saveRun(true);
        } else if (job && !FINAL.has(job.status)) {
          await sendOne(job, settings);
          if (run.queue.length) await sendGap(settings);
        } else {
          run.queue.shift();
        }
      }
      finish('review', '本批已处理完毕。可以继续勾选其他岗位，或新建任务。');
      return;
    }

    for (;;) {
      checkPause();
      filterTitles(settings, res, await dedupContext(settings));
      await saveRun(true);
      const outcome = await processCandidates(settings, resume, res, tabId);
      if (outcome === 'quota') break;
      const pending = run.groups.filter(g => !run.groupsDone.includes(g.key)).length;
      if (!pending) break;
      await collectGroups(settings, tabId);
    }
    if (run.mode === 'auto') {
      finish('done', `自动投递结束：确认发送 ${run.stats.sent} 条，待核验 ${run.stats.unverified} 条。`);
    } else {
      finish('review', run.shortlist.length ? `已准备 ${run.shortlist.length} 个岗位，请核对招呼语后勾选发送。` : '没有找到符合条件的岗位，可以放宽筛选条件后新建任务。');
    }
  } catch (e) {
    if (e instanceof Pause) {
      run.status = 'paused';
      run.pausedReason = e.code;
      log(e.message);
      if (e.code === 'CAPTCHA_STOP' || e.code === 'LOGIN_REQUIRED') workTab(true).catch(() => {});
    } else {
      run.status = 'paused';
      run.pausedReason = 'ERROR';
      log('出错已暂停：' + (e?.message || e));
      console.error(e);
    }
  } finally {
    if (endRequested) finish('done', '任务已结束。已发出的消息不会撤回。');
    stopClock(run);
    const finished = run;
    running = false;
    setKeepAlive(false);
    await saveRun(true);
    await archiveRun(finished).catch(() => {});
    await notifyIfNeeded(finished).catch(() => {});
  }
}

/** 把任务的计数存进历史，供「结果分析」跨任务统计。 */
async function archiveRun(r) {
  if (!r?.id) return;
  await store.set('runHistory', upsertHistory(await store.get('runHistory', []), runSummary(r)));
}

/** 任务结束、待审核或需要人处理时推送一次企业微信通知。同一状态只推一次。 */
async function notifyIfNeeded(finished) {
  const settings = await loadSettings();
  if (run !== finished || running) return;
  if (!settings.notify?.enabled || !validWebhook(settings.notify.webhook_url)) return;
  const text = summaryText(run);
  const sig = `${run.status}:${run.pausedReason || ''}:${run.stats?.sent || 0}:${run.stats?.unverified || 0}`;
  if (!text || run.notified === sig) return;
  run.notified = sig;
  await saveRun(true);
  if (!(await sendWecom(settings.notify.webhook_url, text)) && run === finished && !running) {
    const message = run.message;
    log('企业微信通知失败，投递结果不受影响。');
    run.message = message;
    await saveRun(true);
  }
}

function finish(status, msg) {
  run.status = status;
  run.stage = '';
  log(msg);
}

async function newRun({ mode, maxSend, authorized }) {
  const settings = await loadSettings();
  const resume = await store.get('resume', '');
  if (mode === 'auto' && !authorized) throw new Error('自动投递需要先勾选发送授权。');
  if (FEATURES.ai && settings.ai.enabled && !String(resume).trim()) throw new Error('开启 AI 前请先在设置里粘贴简历正文。');
  if (!settings.queries.length || !settings.cities.length) throw new Error('请至少设置一个关键词和一个城市。');
  if (mode === 'auto' && await dailyLeft(settings) <= 0) throw new Error(STOP_MESSAGES.DAILY_LIMIT);
  const filterOptions = await store.get('filterOptions', fallbackOptions());
  const { groups, warnings } = groupPlan(settings, filterOptions);
  if (run?.id) await archiveRun(run).catch(() => {});
  run = {
    id: 'run-' + Date.now(), mode, status: 'running', stage: '', message: '', created: now(),
    maxSend: Math.max(1, Math.min(Number(maxSend) || settings.send.max_per_run, 150)),
    groups, groupsDone: [], pool: {}, order: [], titleChecked: {}, cands: [], details: {}, processed: {},
    drops: [], shortlist: [], queue: [], results: [], openCheckpoints: {}, log: [], tabId: null,
    stats: { cards: 0, jds: 0, sent: 0, unverified: 0, attempts: 0 },
    imageDigest: (await store.get('resumeImage', null))?.digest || '',
  };
  for (const w of warnings) log('提示：' + w);
  log(`新任务：${mode === 'auto' ? '自动投递' : '手动审核'}，${groups.length} 个搜索组${mode === 'auto' ? `，本轮上限 ${run.maxSend} 条` : ''}。`);
  // 由 mainLoop 的准备阶段首次存盘，避免界面已可点暂停但后台还没进入运行状态。
  mainLoop();
}

// ---------------- 消息接口 ----------------
let starting = false;
const handlers = {
  async start(msg) {
    if (running || starting) throw new Error('已有任务在运行。');
    starting = true;
    try { await newRun(msg); return true; }
    finally { starting = false; }
  },
  async pause() {
    if (running && !endRequested) {
      pauseRequested = true;
      run.stopping = 'pause';
      await saveRun(true);
    }
    return true;
  },
  async resume() {
    await loadRun();
    if (running || starting) return true;
    if (run.status === 'done') throw new Error('任务已结束，请新建任务。');
    mainLoop();
    return true;
  },
  async end() {
    pauseRequested = true;
    endRequested = true;
    await loadRun();
    run.queue = [];
    delete run.batchTotal;
    if (running) run.stopping = 'end';
    else finish('done', '任务已结束。已发出的消息不会撤回。');
    await saveRun(true);
    return true;
  },
  async updateJob({ href, greeting, selected }) {
    if (running) throw new Error('任务正在运行，请先暂停再修改。');
    await loadRun();
    const job = run?.shortlist.find(j => j.href === href);
    if (!job) throw new Error('岗位不存在。');
    if (typeof greeting === 'string') {
      job.greeting = greeting.trim();
      const resume = await store.get('resume', '');
      const settings = await loadSettings();
      if (job.greeting !== job.drafted) {
        job.variant = 'manual';
        job.variant_name = '手动改写';
      }
      job.problem = resume.trim() ? validate(job.greeting, resume, settings.greeting, { minChars: 10 }) : '';
      job.status = job.greeting && !job.problem ? 'ready' : 'invalid';
    }
    if (typeof selected === 'boolean') job.selected = selected;
    await saveRun(true);
    return job;
  },
  async regenerate({ href }) {
    if (running) throw new Error('任务正在运行，请先暂停再修改。');
    await loadRun();
    const job = run?.shortlist.find(j => j.href === href);
    if (!job) throw new Error('岗位不存在。');
    const settings = await loadSettings();
    Object.assign(job, await draft(job, settings, await store.get('resume', '')));
    job.drafted = job.greeting;
    job.status = job.greeting && !job.problem ? 'ready' : 'invalid';
    await saveRun(true);
    return job;
  },
  async sendSelected({ hrefs, confirmed }) {
    const current = await loadRun();
    if (!confirmed) throw new Error('请先勾选确认。');
    const left = await dailyLeft(await loadSettings());
    if (current !== run || current.status === 'done') throw new Error('任务已更换或结束，请重新核对。');
    if (running || starting) throw new Error('任务正在运行，请等待或先暂停。');
    const ok = run.shortlist.filter(j => hrefs.includes(j.href) && j.status === 'ready');
    if (!ok.length) throw new Error('没有可发送的岗位（文案未通过校验的不会发送）。');
    if (left <= 0) throw new Error(STOP_MESSAGES.DAILY_LIMIT);
    if (ok.length > left) throw new Error(`今天还能发 ${left} 条，已选 ${ok.length} 条。请少选一些，或在设置里调高每日上限。`);
    for (const j of ok) j.confirmed = j.greeting;
    run.queue = ok.map(j => j.href);
    run.batchTotal = run.queue.length;
    run.imageDigest = (await store.get('resumeImage', null))?.digest || '';
    log(`确认发送 ${ok.length} 条。`);
    mainLoop();
    return ok.length;
  },
  async testAI({ ai }) {
    if (!FEATURES.ai) throw new Error('免费版不包含 AI 功能。');
    const answer = await chat([{ role: 'user', content: '仅返回 JSON 对象 {"ok":true}' }], ai, { temperature: 0 });
    if (answer.ok !== true) throw new Error('已连接，但模型未按要求返回测试结果。');
    return true;
  },
  async listModels({ ai }) {
    if (!FEATURES.ai) throw new Error('免费版不包含 AI 功能。');
    return listModels(ai);
  },
  async testNotify({ url }) {
    if (!validWebhook(url)) throw new Error('请填写企业微信群机器人的 Webhook 地址（https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…）。');
    if (!(await sendWecom(url, 'BOSS 投递助手：测试通知。任务结束或需要你处理时会在这里提醒。'))) {
      throw new Error('发送失败，请检查 Webhook 地址，或确认已允许插件访问 qyapi.weixin.qq.com。');
    }
    return true;
  },
  async tryGreeting({ job }) {
    const settings = await loadSettings();
    return draft(job, settings, await store.get('resume', ''));
  },
  async syncFilters() {
    const tabId = await workTab(false);
    await navigate(tabId, BASE + '/web/geek/job?query=%E5%AE%9E%E4%B9%A0&city=101200100');
    let res = {};
    for (let i = 0; i < 10; i++) {
      res = await exec(tabId, 'fetchConditions');
      if (res.body || (res.guard && res.guard !== 'loading')) break;
      await sleep(1000);
    }
    if (res.guard) { await workTab(true); throw new Error(STOP_MESSAGES[stopFor(res.guard)] || '请在 BOSS 窗口里检查页面。'); }
    if (!res.body) throw new Error('读取筛选项失败：' + (res.error || '无响应'));
    const options = parseConditions(res.body);
    const merged = fallbackOptions();
    for (const [k, v] of Object.entries(options)) if (v.length) merged.options[k] = v;
    merged.verified = true;
    merged.fetched_at = now();
    await store.set('filterOptions', merged);
    return merged;
  },
  async checkLogin() {
    const tabId = await workTab(true);
    const tab = await chrome.tabs.get(tabId);
    if (!/zhipin\.com/.test(tab.url || '')) await navigate(tabId, BASE + '/web/geek/job');
    const res = await exec(tabId, 'loggedIn');
    if (res.guard) return { loggedIn: false, reason: STOP_MESSAGES[stopFor(res.guard)] || res.guard };
    return { loggedIn: Boolean(res.loggedIn) };
  },
  async openBoss() { await workTab(true); return true; },
  async dailyUsage() {
    const settings = await loadSettings();
    const sent = sentOnDay(await ledger());
    return { sent, limit: sendPolicy(settings.send).daily };
  },
  ...replyWatcher(ledger, updateLedger),
  async markReply({ href, run_id, replied }) {
    return updateLedger(rows => {
      const row = rows.find(r => r.href === href && (r.run_id ?? null) === (run_id ?? null));
      if (!row) throw new Error('记录不存在。');
      return markManual(row, replied);
    });
  },
  async importLedger({ rows }) {
    return updateLedger(ledgerRows => {
      const known = new Set(ledgerRows.map(r => r.href));
      const fresh = (rows || []).filter(r => r?.href && !known.has(r.href) && known.add(r.href));
      ledgerRows.push(...fresh);
      return fresh.length;
    });
  },
};

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  const fn = handlers[msg?.type];
  if (!fn) return false;
  ready.then(() => fn(msg)).then(data => reply({ ok: true, data }), e => reply({ ok: false, error: e?.message || String(e) }));
  return true;
});

chrome.action.onClicked.addListener(async () => {
  const url = chrome.runtime.getURL('dashboard.html');
  const [existing] = await chrome.tabs.query({ url });
  if (existing) {
    await chrome.tabs.update(existing.id, { active: true });
    await chrome.windows.update(existing.windowId, { focused: true });
  } else {
    await chrome.tabs.create({ url });
  }
});

// 后台被回收或浏览器重启后，进行中的任务一律转为暂停，等用户点「继续」。
const ready = (async () => {
  const saved = await store.get('run', null);
  if (saved && saved.status === 'running') {
    stopClock(saved, saved.updatedAt || saved.activeAt);
    reconcileInterrupted(saved, await ledger());
    saved.status = 'paused';
    saved.pausedReason = 'RESTART';
    saved.message = '插件后台或浏览器重启过，任务已暂停。核对待核验记录后可点「继续」。';
    saved.log.push({ t: now(), msg: saved.message });
    await store.set('run', saved);
  }
  if (!run) run = saved;
})();
