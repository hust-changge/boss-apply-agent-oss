// 和后台共用同一套结果分类。暂停和未尝试发送的记录不占发送名额。
export const PAGE_RESULTS = { verification: 'CAPTCHA_STOP', login: 'LOGIN_REQUIRED', loading: 'PAGE_TIMEOUT' };
export const ACTION_STOPS = new Set([...Object.values(PAGE_RESULTS), 'USER_PAUSE']);
export const RESUMABLE = new Set([...ACTION_STOPS, 'QUOTA_OUT', 'DAILY_LIMIT']);
export const NO_ATTEMPT = new Set(['SKIP_ALREADY_CONTACTED', 'SKIP_CLOSED', 'SKIP_NO_BTN', 'ALREADY_PRESENT']);

export function resultKind({ result, image }) {
  if (RESUMABLE.has(result)) return 'paused';
  if (NO_ATTEMPT.has(result)) return 'skipped';
  if (result === 'SENT_UNVERIFIED' || image === 'uncertain') return 'uncertain';
  return result === 'SENT' ? 'sent' : 'failed';
}

export function elapsedMs(run, now = Date.now()) {
  const active = Number.isFinite(run.activeAt) ? Math.max(0, now - run.activeAt) : 0;
  return (run.elapsedMs || 0) + active;
}

// 按每段实际运行时间累计。后台意外停止时只能确认到最后一次存盘。
export function stopClock(run, now = Date.now()) {
  if (Number.isFinite(run.activeAt)) run.elapsedMs = elapsedMs(run, now);
  delete run.activeAt;
  delete run.stopping;
}

export function clockText(ms) {
  if (!Number.isFinite(ms)) return '—';
  const sec = Math.max(0, Math.floor(ms / 1000));
  const fields = [Math.floor(sec / 60) % 60, sec % 60];
  if (sec >= 3600) fields.unshift(Math.floor(sec / 3600));
  return fields.map(n => String(n).padStart(2, '0')).join(':');
}

// 搜索与发送穿插进行。仅以已完成组的采集时间推算剩余列表搜索时间。
export function progressOf(run) {
  const done = run.groupsDone.length;
  const remaining = Math.max(0, run.groups.length - done);
  const searchMs = remaining && run.searchSamples && run.status === 'running'
    ? Math.ceil(run.searchMs / run.searchSamples * remaining / 1000) * 1000 : null;
  const auto = run.mode === 'auto';
  const total = auto ? run.maxSend : (run.batchTotal || 0);
  const used = auto ? run.stats.attempts : Math.max(0, total - (run.queue?.length || 0));
  const kinds = { sent: 0, failed: 0, skipped: 0, uncertain: 0, paused: 0 };
  const images = { confirmed: 0, uncertain: 0, skipped: 0 };
  for (const row of run.results || []) {
    kinds[resultKind(row)]++;
    if (Object.hasOwn(images, row.image)) images[row.image]++;
  }
  return { remaining, searchMs, total, used, kinds, images };
}

// 后台可能在点击发送与收齐回执之间退出。以同一轮、同一岗位的账本补齐监控，
// 既不重试，也不把点击前的临时记录当作已确认发送。
export function reconcileInterrupted(run, ledger) {
  // 只有已生成的招呼语才算准备完成。重启中断的草稿留到用户手动继续时重新生成。
  run.shortlist = run.shortlist.filter(job => {
    if (job.status !== 'drafting' || job.greeting || run.processed?.[job.href] !== 'keep') return true;
    delete run.processed[job.href];
    return false;
  });
  const recorded = new Set(run.results.filter(r => ['SENT', 'SENT_UNVERIFIED'].includes(r.result)).map(r => r.href));
  for (const row of ledger) {
    if (row.run_id !== run.id || row.imported || row.existing || !row.sent_at || recorded.has(row.href)) continue;
    const job = run.shortlist.find(j => j.href === row.href);
    if (!job) continue;
    const verified = row.verified === true;
    job.status = verified ? 'SENT' : 'SENT_UNVERIFIED';
    run.stats[verified ? 'sent' : 'unverified']++;
    run.stats.attempts++;
    run.results.push({ href: row.href, company: job.company, title: job.title, t: row.sent_at,
      result: job.status, image: row.image_status || '' });
    recorded.add(row.href);
  }
  if (run.queue?.length) run.queue = run.queue.filter(href => !recorded.has(href));
}

// 手动审核确认后排队的岗位，发送前再核对一次：仍然勾选、文案通过校验且与确认时一致。
// 暂停期间被取消勾选、改写或重新生成的岗位不发送，需要重新确认。
export function queuedSendable(job) {
  if (!job || !job.selected || !job.greeting || job.greeting !== job.confirmed) return false;
  return job.status === 'ready' || RESUMABLE.has(job.status);
}

// 自动投递恢复时，先处理暂停前已通过筛选的岗位：AI 生成失败的重新生成，其余就绪或中途暂停的继续发送。
export function autoBacklog(job) {
  if (job.status === 'error') return 'draft';
  if (job.status === 'ready' || RESUMABLE.has(job.status)) return 'send';
  return '';
}
