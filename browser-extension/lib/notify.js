// 企业微信群机器人通知：任务结束或需要人处理时，只发汇总数字，不发公司、岗位或招呼语。
// 移植自 workbench/notifier.py。通知失败不影响投递状态。

export const WEBHOOK_RE = /^https:\/\/qyapi\.weixin\.qq\.com\/cgi-bin\/webhook\/send\?key=[A-Za-z0-9_-]+$/;
export const WEBHOOK_ORIGIN = 'https://qyapi.weixin.qq.com/*';

// 这些暂停需要人到电脑前处理，值得推送；用户自己点的暂停不推送。
const NEED_HUMAN = {
  CAPTCHA_STOP: '需要安全验证，请到 BOSS 窗口手动完成后点「继续」',
  LOGIN_REQUIRED: '需要重新登录 BOSS',
  PAGE_TIMEOUT: 'BOSS 页面一直在加载',
  QUOTA_OUT: 'BOSS 今天的沟通次数已用完',
  DAILY_LIMIT: '已达到每日发送上限',
  ERROR: '插件出错已暂停',
};

export function validWebhook(url) {
  return WEBHOOK_RE.test(String(url || '').trim());
}

/** 需要推送时返回通知正文，否则返回空串。只含计数。 */
export function summaryText(run) {
  if (!run) return '';
  const s = run.stats || {};
  const mode = run.mode === 'auto' ? '自动投递' : '手动审核';
  const counts = `确认发送 ${s.sent || 0} 条，待核验 ${s.unverified || 0} 条。`;
  if (run.status === 'done') return `BOSS 投递助手：${mode}任务已结束。${counts}`;
  if (run.status === 'review') {
    const ready = (run.shortlist || []).filter(j => j.status === 'ready').length;
    return ready ? `BOSS 投递助手：已准备 ${ready} 个候选岗位，等你审核后发送。` : '';
  }
  if (run.status === 'paused' && NEED_HUMAN[run.pausedReason]) {
    return `BOSS 投递助手：${mode}任务已暂停，${NEED_HUMAN[run.pausedReason]}。${counts}`;
  }
  return '';
}

/** 发送文本消息。成功返回 true；任何失败返回 false，不抛错。 */
export async function sendWecom(url, text, fetchImpl = fetch) {
  if (!validWebhook(url) || !text) return false;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 5000);
  try {
    const resp = await fetchImpl(url.trim(), {
      method: 'POST', redirect: 'error', signal: ctrl.signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ msgtype: 'text', text: { content: text.slice(0, 500) } }),
    });
    if (!resp.ok) return false;
    const reply = await resp.json();
    return reply?.errcode === 0;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}
