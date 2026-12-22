// 结果分析：跨任务汇总漏斗、剔除原因、城市、薪资段和每日发送。移植自 workbench/analytics.py。
// 任务只在本机存一份精简汇总（runHistory），发送和回复以投递记录（ledger）为准。
import { whyLabel } from './filter.js';
import { BASE } from './defaults.js';
import { cityOf, dayKey, hasReply, isAwaiting, isSentRow, periodStart, queryOf, replyLabel, replyTime,
  rowsInPeriod, sentTime, variantOf } from './stats.js';
import { norm } from './rules.js';

export { periodStart };
export const HISTORY_LIMIT = 200;
const UNKNOWN = '未知';

const reasonKey = why => whyLabel(String(why || '').split(/[:< ]/)[0]) || '其他';

/** 把一个任务压成只含计数的汇总，用于跨任务统计。 */
export function runSummary(run) {
  const drops = {};
  for (const d of run.drops || []) {
    const key = reasonKey(d.why);
    drops[key] = (drops[key] || 0) + 1;
  }
  return {
    id: run.id, ts: Number(String(run.id).replace(/\D/g, '')) || Date.now(), mode: run.mode,
    cards: (run.order || []).length, titleOk: (run.cands || []).length, jds: run.stats?.jds || 0,
    shortlist: (run.shortlist || []).length, drops,
  };
}

/** 按 id 更新或追加，只保留最近的若干个任务。 */
export function upsertHistory(history, summary) {
  const out = (history || []).filter(h => h.id !== summary.id);
  out.push(summary);
  out.sort((a, b) => a.ts - b.ts);
  return out.slice(-HISTORY_LIMIT);
}

/** 薪资段：日薪和月薪分开，不拿日薪和月薪门槛比较。 */
export function salaryBand(salary) {
  const text = norm(String(salary || '')).slice(0, 120);
  const m = /(\d+(?:\.\d+)?)(?:\s*[-~至]\s*\d+(?:\.\d+)?)?\s*(K|k|元\/[月天周时])/.exec(text);
  if (!m) return text.includes('面议') ? '面议' : UNKNOWN;
  let low = Number(m[1]);
  const unit = m[2].toUpperCase();
  if (unit === '元/天') return low < 150 ? '日薪低于 150 元' : low < 250 ? '日薪 150–249 元' : '日薪 250 元以上';
  if (unit === '元/时') return '时薪';
  if (unit === '元/周') return '周薪';
  if (unit === '元/月') low /= 1000;
  return low < 5 ? '月薪低于 5K' : low < 10 ? '月薪 5–9K' : low < 15 ? '月薪 10–14K'
    : low < 20 ? '月薪 15–19K' : low < 30 ? '月薪 20–29K' : '月薪 30K 以上';
}

const bars = counts => Object.entries(counts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  .map(([label, value]) => ({ label, value }));

export function analyze({ history = [], ledger = [], period = 'all', now = Date.now() } = {}) {
  const start = periodStart(period, now);
  const runs = history.filter(h => h.ts >= start && h.ts <= now);
  const sent = rowsInPeriod(ledger, period, now).filter(isSentRow);
  const sum = key => runs.reduce((n, h) => n + (h[key] || 0), 0);
  const drops = {};
  for (const h of runs) for (const [k, v] of Object.entries(h.drops || {})) drops[k] = (drops[k] || 0) + v;
  const city = {};
  const salary = {};
  const day = {};
  for (const r of sent) {
    const c = cityOf(r);
    city[c] = (city[c] || 0) + 1;
    const band = salaryBand(r.salary);
    salary[band] = (salary[band] || 0) + 1;
    const date = dayKey(sentTime(r));
    day[date] = (day[date] || 0) + 1;
  }
  return {
    runs: runs.length,
    funnel: [
      { label: '采集岗位', value: sum('cards') }, { label: '标题通过', value: sum('titleOk') },
      { label: '已读 JD', value: sum('jds') }, { label: '通过筛选', value: sum('shortlist') },
      { label: '已发送', value: sent.length }, { label: '已回复', value: sent.filter(hasReply).length },
    ],
    drops: bars(drops),
    city: bars(city),
    salary: bars(salary),
    day: Object.keys(day).sort().map(label => ({ label, value: day[label] })),
  };
}

export function stateOf(r) {
  if (r.imported) return '历史导入';
  if (r.existing) return '会话中已有';
  if (!sentTime(r)) return '缺少投递时间';
  return isSentRow(r) ? '已发送' : '待核验';
}

const groupKeys = {
  variant: r => variantOf(r).key, query: queryOf, city: cityOf,
  salary: r => salaryBand(r.salary), day: r => dayKey(sentTime(r)),
};

export function filterRecords(ledger, { period = 'all', now = Date.now(), status = 'all', group, search = '' } = {}) {
  const term = search.trim().toLowerCase();
  return rowsInPeriod(ledger, period, now).filter(r => {
    if (group && (!isSentRow(r) || groupKeys[group.type](r) !== group.key)) return false;
    if (term && ![r.company, r.title, r.query, r.loc, r.city, r.greeting].some(v => String(v || '').toLowerCase().includes(term))) return false;
    switch (status) {
      case 'sent': return isSentRow(r);
      case 'unverified': return stateOf(r) === '待核验';
      case 'replied': return hasReply(r);
      case 'auto': return hasReply(r) && r.reply_source === 'auto';
      case 'manual': return hasReply(r) && r.reply_source !== 'auto';
      case 'ignored': return isSentRow(r) && r.reply_ignored;
      case 'awaiting': return isAwaiting(r, now);
      case 'unreplied': return isSentRow(r) && !hasReply(r);
      case 'history': return r.existing || r.imported;
      default: return true;
    }
  }).sort((a, b) => sentTime(b) - sentTime(a));
}

export function localTime(ts) {
  return ts ? new Date(ts).toLocaleString('zh-CN', { hour12: false }) : '';
}

// 对来自网页或用户的文本做 CSV 引号转义，并阻止表格软件把文本当公式计算。
function csvCell(value) {
  const text = String(value ?? '');
  const safe = /^\s*[=+@-]/.test(text) ? "'" + text : text;
  return `"${safe.replace(/"/g, '""')}"`;
}

export function recordsCsv(rows, now = Date.now()) {
  const head = ['投递时间', '公司', '岗位', '城市', '薪资', '搜索关键词', '链接', '状态', '招呼语来源',
    '已回复', '回复来源', '招聘方回复时间', '标记时间', '待跟进', '招呼语'];
  const body = rows.map(r => {
    const sent = isSentRow(r);
    return [localTime(sentTime(r)), r.company, r.title, cityOf(r), r.salary, r.query, BASE + r.href,
      stateOf(r), r.imported || r.existing ? '' : variantOf(r).label, sent ? (hasReply(r) ? '是' : '否') : '',
      replyLabel(r), localTime(replyTime(r, now)), hasReply(r) ? localTime(Date.parse(r.replied_at)) : '',
      sent ? (isAwaiting(r, now) ? '是' : '否') : '', r.greeting];
  });
  return '\ufeff' + [head, ...body].map(row => row.map(csvCell).join(',')).join('\r\n');
}
