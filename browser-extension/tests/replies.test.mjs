import assert from 'node:assert/strict';
import { test } from 'node:test';
import { markManual, replyWatcher } from '../lib/replies.js';

// 只模拟 Chrome 的存储、定时和脚本注入边界。实际 DOM 和 MV3 在 tests/test_extension_flow.py 中验证。
const sent = { href: '/job_detail/a.html', ts: 1700000000000, verified: true, company: '青山科技',
  run_id: 'run-1', greeting: '您好，想了解后端岗位。' };
function fixture(t, rows) {
  const local = { autoReplies: true };
  let alarm;
  let reads = 0;
  globalThis.chrome = {
    alarms: { onAlarm: { addListener(fn) { alarm = fn; } }, get: async () => ({}), clear: async () => true },
    storage: { local: { get: async () => ({ ...local }), set: async data => Object.assign(local, data) } },
    tabs: { query: async () => {
      reads++;
      return [{ id: 1, url: 'https://www.zhipin.com/web/geek/chat' }];
    } },
    scripting: { executeScript: async ({ args }) => [{ result: args?.[0]
      ? { status: 'matched', key: '0', replyTs: null }
      : { status: 'snapshot', company: sent.company, href: '' } }] },
  };
  t.after(() => { delete globalThis.chrome; });
  const commands = replyWatcher(async () => structuredClone(rows), fn => fn(rows));
  return { ...commands, reads: () => reads, tick: () => alarm({ name: 'check-replies' }) };
}

test('关闭识别时已派发的闹钟不得再次读取会话', async t => {
  const rows = [{ ...sent }];
  const watcher = fixture(t, rows);
  chrome.alarms.clear = async () => {
    watcher.tick();
    await new Promise(resolve => setImmediate(resolve));
  };
  await watcher.setAutoReplies({ enabled: false });
  assert.equal(watcher.reads(), 0);
  assert.equal(rows[0].replied_at, undefined);
});

test('对同一会话重复检查只标记一次，撤销后不会自动恢复，手动补记保留正确来源', async t => {
  const rows = [{ ...sent }];
  const watcher = fixture(t, rows);
  assert.equal((await watcher.checkReplies()).added, 1);
  assert.equal(rows[0].reply_source, 'auto');
  assert.equal(rows[0].reply_ts, null);
  assert.equal((await watcher.checkReplies()).added, 0);
  markManual(rows[0], false);
  assert.equal((await watcher.checkReplies()).added, 0);
  assert.equal(rows[0].replied_at, null);
  markManual(rows[0], true);
  assert.equal(rows[0].reply_source, 'manual');
  assert.equal(rows[0].reply_ts, null);
  assert.equal(rows[0].reply_ignored, false);
});

test('不对同名多岗、已有记录、未核验及导入记录自动标记', async t => {
  const rows = [{ ...sent }, { ...sent, href: '/job_detail/b.html', replied_at: '2025-01-01' }];
  const watcher = fixture(t, rows);
  assert.equal((await watcher.checkReplies()).ambiguous, 1);
  assert.equal(rows[0].replied_at, undefined);
  rows.splice(0, rows.length, { ...sent, verified: false }, { ...sent, existing: true }, { ...sent, imported: true });
  assert.equal((await watcher.checkReplies()).added, 0);
  for (const row of rows) assert.throws(() => markManual(row, true));
});
