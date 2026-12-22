// 发送、回复和明细都按投递所在的本地日期统计。标记回复的时间不能代替招聘方的发言时间。
export const MIN_SAMPLE = 20;
const HOUR = 3600000;
const FOLLOW_HOURS = 24;

export function variantOf(row) {
  if (row.variant) return { key: row.variant, label: row.variant_name || variantLabel(row.variant) };
  return row.is_ai ? { key: 'ai', label: 'AI 招呼语' } : { key: 'smart', label: '智能模板' };
}

function variantLabel(key) {
  if (key === 'ai') return 'AI 招呼语';
  if (key === 'smart') return '智能模板';
  if (key === 'manual') return '手动改写';
  return key.startsWith('tpl:') ? '自定义模板' : key;
}

export const dayKey = ts => {
  const d = new Date(ts);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
};

export function periodStart(period, now = Date.now()) {
  const days = { today: 1, '7d': 7, '30d': 30 }[period];
  if (!days) return 0;
  const d = new Date(now);
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() - (days - 1));
  return d.getTime();
}

export function sentTime(row) {
  const ts = Number(row.ts);
  if (ts > 0 && Number.isFinite(ts)) return ts;
  return Date.parse(row.sent_at) || 0;
}

export function rowsInPeriod(ledger, period, now = Date.now()) {
  const start = periodStart(period, now);
  return (ledger || []).filter(r => {
    if (!r?.href) return false;
    const ts = sentTime(r);
    return ts >= start && ts <= now;
  });
}

// 旧记录没有 verified 字段。显式待核验的记录仍然占用每日限额，但不计入回复率。
const isAttempt = r => Boolean(r?.href && !r.imported && !r.existing && sentTime(r) > 0);
export const isSentRow = r => isAttempt(r) && (r.verified === true || r.verified === undefined);
export const hasReply = r => Boolean(isSentRow(r) && r.replied_at && !r.reply_ignored);
export const isAwaiting = (r, now = Date.now(), hours = FOLLOW_HOURS) => isSentRow(r) && !hasReply(r) && now - sentTime(r) >= hours * HOUR;

// 明细页打开时，仅在跨日或下一条记录进入待跟进时刷新，不轮询页面和后台。
export function nextRecordsRefresh(ledger, now = Date.now()) {
  let next = new Date(now).setHours(24, 0, 0, 0);
  for (const r of ledger) {
    if (!isSentRow(r) || hasReply(r)) continue;
    const due = sentTime(r) + FOLLOW_HOURS * HOUR;
    if (due > now && due < next) next = due;
  }
  return next;
}

export function replyTime(row, now = Date.now()) {
  const ts = row.reply_ts;
  return hasReply(row) && Number.isFinite(ts) && ts >= sentTime(row) && ts <= now ? ts : null;
}

export function replyLabel(row) {
  if (!isSentRow(row)) return '';
  if (row.reply_ignored) return '已撤销';
  if (hasReply(row)) return row.reply_source === 'auto' ? '自动识别' : '手动标记';
  return '未回复';
}

export function sentOnDay(ledger, now = Date.now()) {
  const today = dayKey(now);
  return (ledger || []).filter(r => isAttempt(r) && dayKey(sentTime(r)) === today).length;
}

// 全国是搜索范围，不能当作城市名。部分旧记录仅有地区字段。
export const cityOf = row => (row.city !== '全国' && row.city) || String(row.loc || '').trim().split(/[·\s]/)[0] || '未知';
export const queryOf = row => row.query || '（未记录）';

function bucket(map, key, label, replied, hours) {
  const b = map.get(key) || { key, label, sent: 0, replied: 0, hours: [] };
  b.sent++;
  if (replied) b.replied++;
  if (hours != null) b.hours.push(hours);
  map.set(key, b);
}

function finish(b) {
  const hours = b.hours.sort((x, y) => x - y);
  const mid = Math.floor(hours.length / 2);
  const median = hours.length ? (hours[mid] + hours[Math.floor((hours.length - 1) / 2)]) / 2 : null;
  return {
    key: b.key, label: b.label, sent: b.sent, replied: b.replied,
    rate: b.sent ? b.replied / b.sent : 0,
    medianHours: median, timed: hours.length, small: b.sent < MIN_SAMPLE,
  };
}

export function replyStats(ledger, { period = 'all', now = Date.now(), followHours = FOLLOW_HOURS } = {}) {
  const total = new Map();
  const byVariant = new Map();
  const byQuery = new Map();
  const byCity = new Map();
  const byDay = new Map();
  let awaiting = 0;
  let unverified = 0;
  let automatic = 0;
  for (const r of rowsInPeriod(ledger, period, now)) {
    if (!isSentRow(r)) {
      if (isAttempt(r)) unverified++;
      continue;
    }
    const replied = hasReply(r);
    const reply = replyTime(r, now);
    const hours = reply == null ? null : (reply - sentTime(r)) / HOUR;
    const v = variantOf(r);
    const q = queryOf(r);
    const city = cityOf(r);
    const day = dayKey(sentTime(r));
    bucket(total, 'all', '全部', replied, hours);
    bucket(byVariant, v.key, v.label, replied, hours);
    bucket(byQuery, q, q, replied, hours);
    bucket(byCity, city, city, replied, hours);
    bucket(byDay, day, day, replied, hours);
    if (isAwaiting(r, now, followHours)) awaiting++;
    if (replied && r.reply_source === 'auto') automatic++;
  }
  const sorted = map => [...map.values()].map(finish).sort((a, b) => b.sent - a.sent || a.label.localeCompare(b.label));
  return {
    total: finish(total.get('all') || { key: 'all', label: '全部', sent: 0, replied: 0, hours: [] }),
    byVariant: sorted(byVariant), byQuery: sorted(byQuery), byCity: sorted(byCity),
    byDay: [...byDay.values()].map(finish).sort((a, b) => b.key.localeCompare(a.key)),
    awaiting, unverified, automatic,
  };
}

export const pct = r => `${(r * 100).toFixed(r && r < 0.1 ? 1 : 0)}%`;
