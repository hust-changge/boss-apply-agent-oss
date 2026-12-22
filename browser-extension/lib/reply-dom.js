// 由插件在隔离环境执行，工作台在局部作用域复用。仅返回定位信息或匹配结果，不返回聊天正文。
(() => {
  const clean = s => String(s || '').replace(/[\s\u200b\uFEFF]/gu, '');
  const visible = el => el.getClientRects().length && !el.closest('[hidden], [aria-hidden="true"]') &&
    getComputedStyle(el).visibility === 'visible' && (!el.checkVisibility ||
      el.checkVisibility({ opacityProperty: true, visibilityProperty: true }));
  const all = (root, selector) => [...root.querySelectorAll(selector)].filter(visible);
  const pathOf = el => el.origin === location.origin && /^\/job_detail\/[\w.~-]+\.html$/.test(el.pathname)
    ? el.pathname : '';
  const myself = '.item-myself, .is-me, .item-me, [data-direction="outgoing"]';
  const other = '.item-friend, .item-other, .item-boss, .is-other, [data-direction="incoming"]';
  const outside = '.chat-sidebar, .user-list, .contacts-list, .chat-input, [contenteditable="true"]';
  const ignore = '.system-message, .item-system, .message-system, .system-tip, .message-toast, .message-notice, ' +
    '.message-revoke, .message-recall, .auto-reply, .message-card, .message-quote, .quote-content, ' +
    '[data-type="system"], [data-type="notice"], [data-auto-reply="true"]';
  const notice = /^(?:已读|未读|已送达|已发送|.*撤回了?一条消息|对方已读.*|(?:\[|【)?(?:系统消息|自动回复|系统提示|消息已撤回).*)$/u;

  function blocked() {
    const title = clean(document.title).replace(/BOSS直聘|BOSS招聘|[-–—_·|:：]/ig, '');
    return /^(?:请完成|请进行|请先)?(?:安全验证|安全校验|人机验证|身份验证|滑块验证|验证|登录|扫码登录|请稍候.*|加载中.*)$/.test(title)
      || all(document, '.captcha-dialog, .login-dialog, .login-register-dialog, .geetest_panel_box, .geetest_slide, ' +
         '.geetest_popup_box, .verify-slider, .security-check-dialog, .verify-wrap, iframe[src*="captcha" i], ' +
         'iframe[src*="geetest" i], [role="dialog"][aria-label="安全验证"]').length > 0;
  }

  // 只认会话标题里的身份信息。左侧预览、消息卡片和编辑框都可能包含别家公司的文字。
  function anchorOf(chat, record) {
    const titles = all(chat, '.chat-header, .chat-title, .chat-head, .chat-user-info, .chat-top')
      .filter(el => !el.closest(outside) && !record.contains(el) && !el.contains(record));
    const header = titles[0];
    if (!header) return { status: 'no_chat' };
    if (!titles.every(el => header.contains(el))) return { status: 'ambiguous' };
    const links = new Set(all(header, 'a[href]').map(pathOf).filter(Boolean));
    const names = new Set(all(header, '.company-name, .company, .boss-company, [data-company-name]')
      .map(el => (el.dataset.companyName || el.innerText).trim()).filter(Boolean));
    if (names.size > 1 || links.size > 1) return { status: 'ambiguous' };
    const href = [...links][0] || '';
    let company = [...names][0] || (!href ? header.innerText.trim() : '');
    if (company.length > 160 || /…|\.{3}/.test(company)) company = '';
    if (!company && !href) return { status: 'no_match' };
    return { status: 'snapshot', company, href };
  }

  function timestamp(item) {
    const raw = item.dataset.timestamp || item.dataset.time || item.querySelector('time[datetime]')?.dateTime || '';
    if (/^\d{13}$/.test(raw)) return Number(raw);
    if (/^\d{10}$/.test(raw)) return Number(raw) * 1000;
    if (/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d/.test(raw)) return Date.parse(raw) || null;
    return null; // “昨天”或“下午 3:15”无法确定日期，不推算用时。
  }

  globalThis.__bossReplyScan = candidates => {
    if (location.origin !== 'https://www.zhipin.com' || !/^\/web\/geek\/chat(?:\/|$)/.test(location.pathname) || blocked())
      return { status: 'blocked' };
    const lists = selector => all(document, selector).filter(el => !el.closest(outside));
    let records = lists('.chat-record, .message-list, .chat-message-list, .chat-message .im-list');
    if (!records.length) records = lists('.chat-content');
    const record = records[0];
    if (records.some(el => !el.contains(records[records.length - 1]))) return { status: 'ambiguous' };
    const chat = record?.closest('.chat-container, .chat-window, .chat-conversation, .chat-panel, .chat-wrap, .chat-box, .chat-main');
    if (!chat) return { status: 'no_chat' };
    const anchor = anchorOf(chat, record);
    if (!candidates || anchor.status !== 'snapshot') return anchor;
    const { href, company } = anchor;

    const rows = candidates.filter(row => (!href || row.href === href) &&
      (!company || clean(company) === clean(row.company)) && clean(row.greeting));
    if (rows.length > 1) return { status: 'ambiguous' };
    const row = rows[0];
    if (!row || !Number.isFinite(row.ts) || row.ts <= 0 || row.ts > Date.now()) return { status: 'no_match' };
    const greeting = clean(row.greeting);
    let sentAt = null;
    for (const item of all(record, '.message-item')) {
      if (item.closest(outside + ', ' + ignore) || item.querySelector(ignore) ||
          item.parentElement.closest('.message-item') || item.querySelector('.message-item')) continue;
      if (item.matches(myself) === item.matches(other)) continue;
      if (all(item, '.tag, .badge, .message-tag, .message-label').some(el =>
        /^(?:\[|【)?(?:自动回复|系统消息|系统提示|智能回复)(?:\]|】)?$/.test(clean(el.innerText)))) continue;
      const body = all(item, '.message-text, .text-content')[0] || all(item, '.message-content')[0];
      const text = clean(body?.innerText);
      if (!text || notice.test(text)) continue;
      const at = timestamp(item);
      if (item.matches(myself)) {
        // 账本先于实际点击写入，能取得自己消息的时间时还要核对消息先后。
        if (text === greeting) sentAt = at === null || (at >= row.ts - 60000 && at <= Date.now())
          ? Math.max(row.ts, at ?? row.ts) : null;
      } else if (sentAt !== null && text !== greeting) {
        if (at !== null && (at < sentAt || at > Date.now())) continue;
        return { status: 'matched', key: row.key, replyTs: at };
      }
    }
    return { status: 'no_match' };
  };
})();
