import assert from 'node:assert/strict';
import { test } from 'node:test';
import { analyze, filterRecords, localTime, periodStart, recordsCsv, runSummary, stateOf, upsertHistory } from '../lib/analytics.js';
import { dayKey, hasReply, isSentRow, nextRecordsRefresh, replyLabel, replyStats, replyTime, sentOnDay } from '../lib/stats.js';

const hour = 3600000;
const now = new Date(2026, 11, 19, 18, 0).getTime();
const ts = now - hour * 48;
const iso = t => new Date(t).toISOString();
const sent = { href: '/job_detail/a.html', ts, verified: true, company: '甲公司', title: 'AI 应用开发', city: '全国',
  loc: '武汉·洪山区', salary: '200-300元/天', query: 'Agent', variant: 'tpl:t1', variant_name: '模板 A' };
const replied = { ...sent, reply_source: 'auto', replied_at: iso(now), reply_ts: ts + hour };
const rows = [
  replied,
  { ...sent, href: '/b', company: '乙公司', loc: '北京·海淀区', reply_source: 'manual', replied_at: iso(now) },
  { ...sent, href: '/c', ts: now - 24 * hour },
  { ...sent, href: '/d', ts: now - 24 * hour + 1 },
  { ...replied, href: '/e', reply_ignored: true },
  { ...sent, href: '/f', verified: false, ts: now - 100, replied_at: iso(now) },
  { ...sent, href: '/g', imported: true, ts: undefined },
  { ...sent, href: '/h', existing: true },
];

test('待核验只占每日额度，历史记录和会话已有记录只参与去重', () => {
  const ledger = [true, false, null, undefined].map((verified, n) => ({ ...sent, href: '/' + n, ts: now, verified }));
  ledger.push({ ...sent, ts: now, imported: true }, { ...sent, ts: now, existing: true });
  assert.equal(sentOnDay(ledger, now), 4);
  assert.deepEqual(ledger.filter(isSentRow).map(r => r.href), ['/0', '/3']);
  assert.deepEqual(ledger.map(stateOf), ['已发送', '待核验', '待核验', '已发送', '历史导入', '会话中已有']);
  assert.equal(replyStats(ledger, { now }).unverified, 2);
  assert.equal(analyze({ ledger, now }).funnel.at(-2).value, 2);
});

test('仅有识别、标记时间的回复不计时，按有效时间计算偶数和奇数中位数', () => {
  const undated = { ...replied, reply_ts: null };
  const manual = { ...sent, replied_at: iso(now) };
  assert.equal(replyStats([manual, undated], { now }).total.medianHours, null);
  for (const reply_ts of [null, NaN, now + 1, ts - 1, '']) {
    assert.equal(replyTime({ ...replied, reply_ts }, now), null);
  }
  const timed = [11, 3, 7, 1].map((n, i) => ({ ...replied, href: '/' + i, reply_ts: ts + n * hour }));
  assert.equal(replyStats(timed.slice(0, 3), { now }).total.medianHours, 7);
  const stats = replyStats([...timed, manual, undated], { now });
  assert.equal(stats.total.replied, 6);
  assert.equal(stats.total.timed, 4);
  assert.equal(stats.total.medianHours, 5);
  assert.equal(stats.byCity[0].medianHours, 5);
});

test('已撤销回复和未确认发送不计回复。满 24 小时才进入待跟进', () => {
  const stats = replyStats(rows, { now });
  assert.equal(stats.total.sent, 5);
  assert.equal(stats.total.replied, 2);
  assert.equal(stats.total.rate, 0.4);
  assert.equal(stats.automatic, 1);
  assert.equal(stats.awaiting, 2);
  assert.equal(stats.unverified, 1);
  assert.equal(stats.total.timed, 1);
  assert.deepEqual(rows.map(replyLabel), ['自动识别', '手动标记', '未回复', '未回复', '已撤销', '', '', '']);
  assert.equal(hasReply(rows[4]), false);
  assert.deepEqual(analyze({ ledger: rows, now }).funnel.slice(-2).map(r => r.value), [5, 2]);
  const count = status => filterRecords(rows, { now, status }).length;
  assert.deepEqual(['sent', 'replied', 'auto', 'manual', 'unreplied', 'awaiting', 'ignored', 'history', 'unverified'].map(count),
    [5, 2, 1, 1, 3, 2, 1, 2, 1]);
});

test('分析、分组和明细共用本地日期边界。按发送日期归档，兼容仅有 sent_at 的旧数据', () => {
  const start = periodStart('7d', now);
  const ledger = [
    { ...replied, ts: start - 1 },
    { ...replied, ts: start, reply_ts: start + 1 },
    { ...sent, href: '/b', ts: undefined, sent_at: iso(now - 60000) },
    { ...sent, href: '/c', ts: now + 100 },
    { ...sent, href: '/d', ts: undefined, imported: true },
  ];
  for (const [period, expected] of [['today', 1], ['7d', 2], ['30d', 3], ['all', 3]]) {
    const st = replyStats(ledger, { now, period });
    const a = analyze({ ledger, now, period });
    assert.equal(st.total.sent, expected);
    assert.equal(st.total.replied, expected - 1);
    assert.equal(a.funnel.at(-2).value, expected);
    assert.equal(a.funnel.at(-1).value, expected - 1);
    assert.equal(filterRecords(ledger, { now, period, status: 'sent' }).length, expected);
    assert.equal(st.byDay.length, a.day.length);
  }
  assert.equal(sentOnDay([ledger[2]], now), 1);
  assert.equal(filterRecords(ledger, { period: '7d', now, status: 'history' }).length, 0);
});

test('分组和图表可查看同一批记录，支持状态与检索条件叠加', () => {
  const st = replyStats(rows, { now });
  for (const [type, groups] of Object.entries({ city: st.byCity, query: st.byQuery, day: st.byDay, variant: st.byVariant })) {
    for (const { key, sent, replied } of groups) {
      const group = { type, key };
      assert.equal(filterRecords(rows, { now, group }).length, sent);
      assert.equal(filterRecords(rows, { now, group, status: 'replied' }).length, replied);
    }
  }
  assert.equal(st.byCity[0].label, '武汉');
  assert.equal(st.byDay[0].key, dayKey(now - 24 * hour));
  const a = analyze({ ledger: rows, now });
  for (const type of ['city', 'day', 'salary']) {
    for (const { label: key, value } of a[type]) assert.equal(filterRecords(rows, { now, group: { type, key } }).length, value);
  }
  const group = { type: 'city', key: '武汉' };
  assert.deepEqual(filterRecords(rows, { now, group, status: 'replied', search: '  agent  ' }), [replied]);
  assert.deepEqual(filterRecords(rows, { now, group, search: '乙公司' }), []);
});

test('CSV 保留筛选范围、回复来源和两个独立时间，转义引号、换行及表格公式', () => {
  const results = filterRecords(rows, { now, status: 'auto' });
  const csv = recordsCsv(results, now);
  assert.ok(csv.startsWith('\ufeff'));
  assert.ok(csv.includes('自动识别'));
  assert.ok(!csv.includes('乙公司'));
  assert.ok(csv.includes(localTime(replied.reply_ts)));
  assert.ok(csv.includes(localTime(now)));
  assert.equal(csv.split('\r\n').length, 2);
  const manual = recordsCsv([{ ...rows[1], company: '  =1+1', greeting: '您好，"开发"\n实习' }], now);
  assert.ok(manual.includes("'  =1+1"));
  assert.ok(manual.includes('"手动标记","","' + localTime(now) + '"'));
  assert.ok(manual.includes('"您好，""开发""\n实习"'));
});

test('任务跨午夜，前四项跟随开始日期，发送、回复和每日额度按实际投递日期归档', () => {
  const midnight = periodStart('today', now);
  const run = { id: 'run-' + (midnight - 1), order: ['a', 'b', 'c'], cands: ['a', 'b'], stats: { jds: 1 },
    shortlist: ['a'], drops: [{ why: 'title_excluded' }] };
  const history = [runSummary(run)];
  const updated = runSummary({ ...run, stats: { jds: 2 }, drops: [...run.drops, { why: 'size<500' }] });
  const resumed = upsertHistory(history, updated);
  assert.equal(resumed.length, 1);
  assert.equal(history[0].jds, 1);
  const ledger = [
    { ...replied, ts: midnight - 1, reply_ts: midnight + hour },
    { ...sent, href: '/b', ts: midnight },
    { ...sent, href: '/c', ts: midnight, verified: false },
  ];
  const whole = analyze({ history: resumed, ledger, now, period: '7d' });
  assert.equal(whole.runs, 1);
  assert.deepEqual(whole.funnel.map(f => f.value), [3, 2, 2, 1, 2, 1]);
  assert.equal(whole.drops.length, 2);
  const today = analyze({ history: resumed, ledger, now, period: 'today' });
  assert.equal(today.runs, 0);
  assert.deepEqual(today.funnel.map(f => f.value), [0, 0, 0, 0, 1, 0]);
  assert.equal(today.drops.length, 0);
  assert.equal(sentOnDay(ledger, midnight - 1), 1);
  assert.equal(sentOnDay(ledger, midnight), 2);
  const st = replyStats(ledger, { now, period: 'today' });
  assert.equal(st.unverified, 1);
  assert.equal(st.total.replied, 0);
});

test('按本地日历计算最近七天，不固定减去 144 小时', () => {
  const spring = new Date(2026, 2, 11, 12).getTime();
  const fall = new Date(2026, 10, 4, 12).getTime();
  assert.equal(periodStart('7d', spring), new Date(2026, 2, 5).getTime());
  assert.equal(periodStart('7d', fall), new Date(2026, 9, 29).getTime());
});

test('明细页只在跨日或下一条未回复记录满 24 小时时刷新', () => {
  const midnight = new Date(2026, 11, 20).getTime();
  assert.equal(nextRecordsRefresh([], now), midnight);
  assert.equal(nextRecordsRefresh(rows, now), now + 1);
  assert.equal(nextRecordsRefresh(rows, now + 1), midnight);
  assert.equal(nextRecordsRefresh([{ ...replied, ts: now - 23 * hour }], now), midnight);
});

test('缺日期的旧数据只在全部记录中可见，不推测回复时间或归入待核验', () => {
  const old = [
    null, {},
    { href: '/a', imported: true },
    { href: '/b', sent_at: '缺失', replied_at: iso(now) },
    { href: '/c', sent_at: localTime(now - hour), is_ai: true, replied_at: iso(now) },
  ];
  const st = replyStats(old, { now });
  assert.equal(st.total.sent, 1);
  assert.equal(st.total.replied, 1);
  assert.equal(st.total.timed, 0);
  assert.equal(st.unverified, 0);
  assert.equal(st.byVariant[0].key, 'ai');
  assert.equal(sentOnDay(old, now), 1);
  assert.equal(filterRecords(old, { now }).length, 3);
  assert.equal(filterRecords(old, { now, status: 'unverified' }).length, 0);
  assert.equal(filterRecords(old, { now, period: 'today' }).length, 1);
});
