import assert from 'node:assert/strict';
import { test } from 'node:test';
import { autoBacklog, clockText, elapsedMs, progressOf, queuedSendable, reconcileInterrupted, stopClock } from '../lib/monitor.js';

test('运行时钟只累计活动时间，暂停、重启和回拨不增加时长', () => {
  const run = { activeAt: 5000, stopping: 'pause' };
  assert.equal(elapsedMs(run, 4000), 0);
  stopClock(run, 17000);
  assert.equal(run.stopping, undefined);
  assert.equal(elapsedMs(run, 99999), 12000);
  run.activeAt = 110000;
  assert.equal(clockText(elapsedMs(run, 114000)), '00:16');
  stopClock(run, 114000);
  assert.equal(clockText(elapsedMs(run, 99999999)), '00:16');
  assert.equal(clockText(3601000), '01:00:01');
  assert.equal(clockText(null), '—');
});

test('仅用完成的列表搜索样本估时，自动名额与手动队列独立', () => {
  const run = { groups: [1, 2, 3, 4, 5], groupsDone: [1, 2], stats: { attempts: 3 }, maxSend: 20,
    status: 'running', mode: 'auto' };
  assert.equal(progressOf(run).searchMs, null);
  Object.assign(run, { searchMs: 22000, searchSamples: 2, elapsedMs: 720000 });
  const auto = progressOf(run);
  assert.equal(auto.searchMs, 33000);
  assert.equal(auto.remaining, 3);
  assert.equal(auto.used, 3);
  assert.equal(auto.total, 20);
  Object.assign(run, { mode: 'manual', status: 'paused', queue: ['a', 'b'], batchTotal: 4 });
  assert.equal(progressOf(run).searchMs, null);
  assert.equal(progressOf(run).used, 2);
  assert.equal(progressOf(run).total, 4);
});

test('发送结果区分文字、图片待核验、暂停、明确跳过和核对失败', () => {
  const run = { groups: [], groupsDone: [], results: [
    { result: 'SENT', image: 'confirmed' }, { result: 'SENT_UNVERIFIED' },
    { result: 'SENT', image: 'uncertain' }, { result: 'SENT', image: 'skipped' },
    { result: 'SKIP_GUARD_CHAT' }, { result: 'FAIL_NO_INPUT' },
    { result: 'SKIP_NO_BTN' }, { result: 'ALREADY_PRESENT' },
    { result: 'QUOTA_OUT' }, { result: 'LOGIN_REQUIRED' },
  ] };
  const { kinds, images } = progressOf(run);
  assert.deepEqual(kinds, { sent: 2, uncertain: 2, failed: 2, skipped: 2, paused: 2 });
  assert.deepEqual(images, { confirmed: 1, uncertain: 1, skipped: 1 });
});

test('重启补齐同一任务的发送回执，点击前临时记录保留为待核验，不重复计数', () => {
  const run = { id: 'run-2', stats: { attempts: 1, sent: 1, unverified: 0 },
    shortlist: ['a', 'b', 'c', 'd'].map(href => ({ href, status: href === 'a' ? 'SENT' : 'ready' })),
    results: [{ href: 'a', result: 'SENT' }], queue: ['a', 'b', 'c', 'd'] };
  const entry = { run_id: 'run-2', sent_at: '2026/12/12 10:00:00', verified: true };
  const ledger = [{ ...entry, href: 'a' }, { ...entry, href: 'b', verified: false },
    { ...entry, href: 'c', image_status: 'uncertain' }, { ...entry, href: 'd', run_id: 'run-1' },
    { ...entry, href: 'd', imported: true }, { ...entry, href: 'd', existing: true }, { ...entry, href: 'other' }];
  reconcileInterrupted(run, ledger);
  reconcileInterrupted(run, ledger);
  assert.deepEqual(run.stats, { attempts: 3, sent: 2, unverified: 1 });
  assert.deepEqual(run.results.map(r => r.result), ['SENT', 'SENT_UNVERIFIED', 'SENT']);
  assert.equal(run.results[2].image, 'uncertain');
  assert.equal(run.shortlist[1].status, 'SENT_UNVERIFIED');
  assert.deepEqual(run.queue, ['d']);
});

test('后台重启只重置中断的草稿，不改变已就绪的候选和发送队列', () => {
  const run = { id: 'run-3', processed: { a: 'keep', b: 'keep' }, results: [], queue: [],
    shortlist: [{ href: 'a', status: 'drafting' }, { href: 'b', status: 'ready', greeting: '已确认文案' }] };
  reconcileInterrupted(run, []);
  assert.deepEqual(run.processed, { b: 'keep' });
  assert.deepEqual(run.shortlist.map(job => job.href), ['b']);
  assert.deepEqual(run.queue, []);
});

test('手动队列：暂停后取消勾选、改写或校验失败的岗位不再发送', () => {
  const job = { href: 'a', selected: true, status: 'ready', greeting: '已确认文案', confirmed: '已确认文案' };
  assert.equal(queuedSendable(job), true);
  assert.equal(queuedSendable({ ...job, status: 'USER_PAUSE' }), true); // 发送中途暂停的继续发
  assert.equal(queuedSendable({ ...job, selected: false }), false);
  assert.equal(queuedSendable({ ...job, status: 'invalid' }), false);
  assert.equal(queuedSendable({ ...job, greeting: '暂停时改过的文案' }), false);
  assert.equal(queuedSendable({ ...job, confirmed: undefined }), false); // 没有确认记录的不发
  assert.equal(queuedSendable({ ...job, status: 'SEND_FAILED' }), false);
  assert.equal(queuedSendable(undefined), false);
});

test('自动投递恢复：AI 失败的岗位重新生成，就绪和中途暂停的继续发送', () => {
  assert.equal(autoBacklog({ status: 'error' }), 'draft');
  assert.equal(autoBacklog({ status: 'ready' }), 'send');
  assert.equal(autoBacklog({ status: 'CAPTCHA_STOP' }), 'send');
  for (const status of ['invalid', 'SENT', 'SENT_UNVERIFIED', 'SKIP_CLOSED', 'drafting']) assert.equal(autoBacklog({ status }), '');
});
