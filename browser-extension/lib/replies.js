// 自动识别只查看用户已打开的 BOSS 聊天页。没有打开、切换或点击页面的能力。
import { isSentRow, sentTime } from './stats.js';

const ALARM = 'check-replies';
const CHAT = 'https://www.zhipin.com/web/geek/chat';
const clean = s => String(s || '').replace(/[\s\u200b\uFEFF]/gu, '');

export function markManual(row, replied) {
  if (!isSentRow(row) || typeof replied !== 'boolean') throw new Error('只能标记已确认发出的招呼语。');
  row.replied_at = replied ? new Date().toISOString() : null;
  row.reply_source = replied ? 'manual' : null;
  row.reply_ts = null;
  row.reply_ignored = !replied;
  return row;
}

// 先读标题再传入同一岗位的最少字段。二次检查时页面可能已换人，DOM 识别器会再次核对。
function candidatesFor(rows, anchor) {
  return rows.filter(row => isSentRow(row) && row.verified === true && clean(row.greeting) &&
    (!anchor.href || row.href === anchor.href) && (!anchor.company || clean(row.company) === clean(anchor.company)));
}

async function readTab(tabId, rows, cancelled) {
  const target = { tabId };
  // 已打开的页面可能早于插件加载或开关开启，补装同一个幂等的变化监听器。
  await chrome.scripting.executeScript({ target, files: ['lib/reply-dom.js', 'lib/reply-events.js'] });
  const inspect = async candidates => {
    if (cancelled()) return { status: 'cancelled' };
    const [response] = await chrome.scripting.executeScript({
      target, func: input => globalThis.__bossReplyScan?.(input), args: [candidates],
    });
    return response?.result || { status: 'unavailable' };
  };
  const anchor = await inspect(null);
  if (anchor.status !== 'snapshot') return { status: anchor.status };
  const candidates = candidatesFor(rows, anchor);
  if (candidates.length > 1) return { status: 'ambiguous' };
  const row = candidates[0];
  if (!row || row.replied_at || row.reply_ignored) return { status: 'no_match' };
  const { href, company, greeting } = row;
  const result = await inspect([{ key: '0', href, company, greeting, ts: sentTime(row) }]);
  if (result.status !== 'matched' || result.key !== '0') return { status: result.status };
  return { status: 'matched', anchor, row, replyTs: result.replyTs };
}

async function readOpenChats(ledger, updateLedger, cancelled) {
  const tabs = (await chrome.tabs.query({ url: CHAT + '*' })).filter(tab =>
    !tab.discarded && /^https:\/\/www\.zhipin\.com\/web\/geek\/chat(?:[/?#]|$)/.test(tab.url));
  const rows = tabs.length ? await ledger() : [];
  if (cancelled()) return;
  const results = await Promise.all(tabs.map(tab =>
    readTab(tab.id, rows, cancelled).catch(() => ({ status: 'unavailable' }))));
  const matches = results.filter(r => r.row);
  const report = { at: Date.now(), checked: tabs.length, added: 0 };
  for (const { status } of results) report[status] = (report[status] || 0) + 1;
  if (matches.length && !cancelled()) await updateLedger(current => {
    if (cancelled()) return;
    for (const { anchor, row, replyTs } of matches) {
      // 不复用读取前的账本。另一个窗口可能已撤销标记，或同一公司出现多条候选。
      const found = candidatesFor(current, anchor);
      const live = found[0];
      if (found.length !== 1 || live.replied_at || live.reply_ignored || live.run_id !== row.run_id ||
          live.href !== row.href || live.greeting !== row.greeting || sentTime(live) !== sentTime(row)) continue;
      if (replyTs != null && (!Number.isFinite(replyTs) || replyTs < sentTime(live) || replyTs > report.at)) continue;
      live.replied_at = new Date(report.at).toISOString();
      live.reply_source = 'auto';
      live.reply_ts = replyTs ?? null;
      report.added++;
    }
  });
  if (!cancelled()) await chrome.storage.local.set({ replyReport: report });
  return report;
}

export function replyWatcher(ledger, updateLedger) {
  let pending;
  let generation = 0;
  async function check() {
    if (pending) return pending;
    const token = generation;
    pending = readOpenChats(ledger, updateLedger, () => token !== generation)
      .finally(() => { if (token === generation) pending = null; });
    return pending;
  }
  async function schedule(enabled) {
    if (!enabled) return chrome.alarms.clear(ALARM);
    if (!(await chrome.alarms.get(ALARM))) await chrome.alarms.create(ALARM, { periodInMinutes: 1 });
  }
  // 浏览器重启可能清空定时器。每次后台唤醒都按上次的选择恢复，绝不恢复发送。
  let configured = chrome.storage.local.get('autoReplies').then(async data => {
    const enabled = data.autoReplies === true;
    await schedule(enabled);
    return enabled;
  });
  function checkIfEnabled() {
    const token = generation;
    return configured.then(on => on && token === generation && check());
  }
  chrome.alarms.onAlarm.addListener(alarm => {
    if (alarm.name === ALARM) checkIfEnabled().catch(() => {});
  });
  return {
    checkReplies: check,
    conversationChanged: checkIfEnabled,
    async setAutoReplies({ enabled }) {
      if (typeof enabled !== 'boolean') throw new Error('请选择是否开启自动识别。');
      const token = ++generation;
      pending = null;
      // 多个面板的切换顺序和闹钟通知共用同一条队列，关闭期间的旧通知不能再发起读取。
      configured = configured.catch(() => false).then(async () => {
        await schedule(enabled);
        await chrome.storage.local.set({ autoReplies: enabled });
        return enabled;
      });
      await configured;
      if (enabled && token === generation) await check();
      return enabled;
    },
  };
}
