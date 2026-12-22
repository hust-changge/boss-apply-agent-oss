// 注入 zhipin.com 页面，只负责读页面和执行单步动作，流程由后台 background.js 编排。
// 选择器与核验逻辑移植自 scripts/page_guard.py、collect.py、fetch_jd.py、send_batch.py。
(() => {
  if (globalThis.__bossAgent) return;

  // ---------- 页面状态：验证 / 登录 / 加载中（不扫描正文，JD 和聊天里可能出现“验证”字样） ----------
  const title = label => {
    const brand = '(?:BOSS直聘|BOSS招聘)';
    const divider = '[-–—_·|:：]*';
    return `^(?:${brand}${divider})?(?:${label})(?:${divider}${brand})?$`;
  };
  const VERIFY_PATH = /(?:^\/web\/(?:user\/safe\/verify-slider|passport\/zp\/(?:verify|security))|\/security-check)(?:[./_-]|$)/i;
  const LOGIN_PATH = /^\/(?:web\/(?:user\/|passport\/(?:zp\/)?)?)?login(?:[./_-]|$)/i;
  const VERIFY_TITLE = new RegExp(title('(?:请完成|请进行)?(?:安全验证|安全校验|访问验证|人机验证|滑块验证|身份验证|行为验证|验证)'), 'i');
  const LOGIN_TITLE = new RegExp(title('(?:请先|账号|用户|扫码|密码)?登录'), 'i');
  const LOADING_TITLE = new RegExp(title('(?:请)?稍候[.。…]*|(?:页面)?加载中[.。…]*'), 'i');

  const visibleStrict = el => {
    if (!el.getClientRects().length || el.closest('[hidden], [aria-hidden="true"]')) return false;
    if (el.checkVisibility) return el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
    for (let n = el; n; n = n.parentElement) {
      const style = getComputedStyle(n);
      if (style.visibility !== 'visible' || style.opacity === '0') return false;
    }
    return true;
  };

  function pageStatus() {
    const t = document.title.replace(/\s+/g, '');
    const path = location.pathname;
    const shown = sel => [...document.querySelectorAll(sel)].some(visibleStrict);
    if (VERIFY_PATH.test(path) || VERIFY_TITLE.test(t) ||
        shown('.geetest_panel_box, .geetest_slide, .geetest_slider, .geetest_popup_box, .geetest_box, .geetest_panel, ' +
          '.captcha-dialog, .verify-slider, .security-check-dialog, iframe[src*="captcha" i], iframe[src*="geetest" i], ' +
          'iframe[title="安全验证"], [role="dialog"][aria-label="安全验证"]')) return 'verification';
    for (const el of document.querySelectorAll('[role="dialog"], .dialog-wrap, .verify-wrap, .captcha-box')) {
      if (!visibleStrict(el)) continue;
      const heading = el.querySelector('h1, h2, h3, [role="heading"], .dialog-title, .title');
      if (heading && visibleStrict(heading) && VERIFY_TITLE.test(heading.innerText.replace(/\s+/g, ''))) return 'verification';
    }
    if (LOGIN_PATH.test(path) || LOGIN_TITLE.test(t) ||
        shown('.login-dialog, .login-register-dialog, .login-form input[type="password"], [role="dialog"][aria-label="登录"]')) return 'login';
    return LOADING_TITLE.test(t) ? 'loading' : '';
  }

  const onBoss = () => location.protocol === 'https:' && /(^|\.)zhipin\.com$/i.test(location.hostname);

  /** 所有读写前先判断页面状态：不在 BOSS、需要验证、需要登录时不执行动作。 */
  function guarded(fn) {
    if (!onBoss()) return { guard: 'wrong_site' };
    const guard = pageStatus();
    if (guard) return { guard, title: document.title, path: location.pathname };
    return fn();
  }

  // ---------- 招聘者活跃度：只认状态元素，不看 JD 里的“在线”字样 ----------
  const HR_LABEL = /^(?:(?:当前)?在线中?|刚刚|刚刚活跃|刚刚在线|刚才活跃|半小时前活跃|(?:今日|今天|昨日|昨天|前天|本周|近日|近几天)(?:活跃|在线)|(?:长期|很久|半年)(?:未活跃|不活跃)|半年前(?:活跃|在线)?|半年以前(?:活跃|在线)?|近?(?:\d{1,4}|[一二三四五六七八九十两]{1,2})(?:分钟|小时|天|日|周|个?月|年)(?:(?:之前|以前|前|内|以上)?(?:活跃|在线|未活跃)|之前|以前|前))$/;
  function hrLabel(root) {
    const status = '.boss-active-time, .boss-online, .boss-active, .boss-online-tag, .active-time, ' +
      '.boss-info .online, .job-boss-info .online, .boss-info .active-status, .boss-info .time, ' +
      '.boss-info .boss-last-time, .boss-info .boss-info-attr, .boss-info .last-time, .boss-info .name span, ' +
      '.job-boss-info .name span, .job-boss-info .active-status';
    for (const el of root.querySelectorAll(status)) {
      if (!el.getClientRects().length || getComputedStyle(el).visibility !== 'visible' ||
          el.closest('.job-sec-text, .job-description')) continue;
      for (const text of [el.innerText, el.title, el.getAttribute('aria-label')]) {
        for (const line of (text || '').split('\n')) {
          const value = line.trim().replace(/\s+/g, '');
          if (HR_LABEL.test(value)) return value;
        }
      }
    }
    return '';
  }

  const jobPath = a => a && a.protocol === 'https:' && /(^|\.)zhipin\.com$/.test(a.hostname) &&
    /^\/job_detail\/[\w.~-]+\.html$/.test(a.pathname) ? a.pathname : '';
  const textOf = (root, sel) => root.querySelector(sel)?.innerText.trim() || '';

  // ---------- 搜索列表 ----------
  function scanCards() {
    return guarded(() => {
      const cards = [...document.querySelectorAll('li.job-card-box')];
      const rows = cards.map(li => {
        const a = li.querySelector('a.job-name, .job-name a') || li.querySelector('.job-name')?.closest('a[href]');
        return {
          title: a ? a.innerText.trim() : '', href: jobPath(a), hr_active: hrLabel(li),
          company: textOf(li, '.boss-name'), loc: textOf(li, '.company-location'),
          salary: textOf(li, '.job-salary, .salary'),
          tags: [...li.querySelectorAll('.tag-list li')].map(x => x.innerText.trim()),
        };
      });
      return { rows, path: location.pathname, empty: !cards.length && /没有找到|暂无|换个/.test(document.body?.innerText || '') };
    });
  }

  // ---------- 岗位详情 ----------
  function readDetail() {
    return guarded(() => {
      const q = s => document.querySelector(s);
      const jdEl = q('.job-sec-text') || q('.job-sec-box') || q('[class*=job-sec]');
      const body = document.body ? document.body.innerText : '';
      const lines = body.split('\n').map(s => s.trim()).filter(Boolean);
      const size = lines.find(l => /^(\d+-\d+人|\d+人以上)$/.test(l)) || '';
      const salaryRe = /^\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?(?:K|k|元\/天|元\/时|元\/月|元\/周)(?:·\d+薪)?$/;
      const salaryEl = q('.job-banner .salary') || q('.info-primary .salary') || q('.salary');
      let salary = salaryEl ? salaryEl.innerText.trim() : '';
      if (!salaryRe.test(salary)) salary = lines.slice(0, 80).find(l => salaryRe.test(l)) || '';
      const badgeRe = /^(?:\d+天\/周|\d+个月|在校\/应届|应届生?|在校生?|经验不限|\d+-\d+年|\d+年以[内上]|本科|硕士|博士|大专|学历不限|\d{2,4}届.*|实习|全职|兼职)$/;
      const banner = q('.job-banner') || q('.info-primary');
      const scope = (banner ? banner.innerText : lines.slice(0, 80).join('\n')).split('\n').map(s => s.trim());
      const badges = [...new Set(scope.filter(l => l.length <= 14 && badgeRe.test(l)))];
      const recruiter = q('.job-detail .job-boss-info, .job-detail .boss-info, .job-boss-info, .job-detail .boss-card');
      return {
        path: location.pathname, hr_active: recruiter ? hrLabel(recruiter) : '',
        jd: jdEl ? jdEl.innerText.trim() : '', size, salary, badges, closed: body.includes('职位已关闭'),
      };
    });
  }

  // ---------- 筛选项编码（同源请求，沿用登录态） ----------
  async function fetchConditions() {
    const g = guarded(() => null);
    if (g) return g;
    const resp = await fetch('/wapi/zpgeek/pc/all/filter/conditions.json', { credentials: 'include' });
    return { body: await resp.text() };
  }

  // ---------- 聊天 ----------
  // 每次调用都重新定位元素：页面可能在两次调用之间跳转或重绘。
  function chatElements() {
    const visible = el => Boolean(el?.getClientRects().length && getComputedStyle(el).visibility === 'visible');
    const visibleNodes = (root, sel) => [...(root?.querySelectorAll(sel) || [])].filter(visible);
    const unique = (root, sel) => { const n = visibleNodes(root, sel); return n.length === 1 ? n[0] : null; };
    const messageText = s => (s || '').replace(/\s+/gu, '');
    const buttonText = el => messageText(el?.innerText);
    const jobSelector = '.btn-startchat, a.op-btn-chat';
    const jobButton = unique(document, jobSelector);
    const enabled = el => el && !el.matches(':disabled, .disabled, [aria-disabled=true]');
    const inputs = visibleNodes(document,
      '.chat-input[contenteditable=true], #chat-input[contenteditable=true], textarea.input-area, textarea#chat-input, textarea.chat-input');
    const input = inputs.length === 1 ? inputs[0] : null;
    const editable = Boolean(enabled(input) && !input.readOnly && (input.tagName === 'TEXTAREA' || input.isContentEditable));
    const inputText = () => (input ? (input.tagName === 'TEXTAREA' ? input.value : input.innerText) : '');
    const chat = input?.closest('.chat-container, .chat-window, .chat-conversation, .chat-panel') ||
      input?.closest('.chat-wrap, .chat-box, .chat-main');
    let records = visibleNodes(chat, '.chat-record, .message-list, .chat-message-list, .chat-message .im-list');
    if (!records.length) records = visibleNodes(chat, '.chat-content');
    const record = records.length && records.every(el => el.contains(records[records.length - 1])) ? records[0] : null;
    const inChat = Boolean(editable && record && !record.contains(input));
    const matchesGuard = company => {
      if (!inChat || !company) return false;
      // 只看聊天标题，不看历史消息、草稿和左侧会话列表。
      const sidebar = '.user-list, .chat-sidebar, .contacts-list';
      const titles = visibleNodes(chat, '.chat-header, .chat-title, .chat-head, .chat-user-info, .chat-top')
        .filter(t => !record.contains(t) && !input.contains(t) && !t.contains(record) &&
          !t.contains(input) && !t.closest(sidebar) && !t.querySelector(sidebar));
      if (titles.length) return titles.every(t => titles[0].contains(t)) && titles[0].innerText.includes(company);
      const walker = document.createTreeWalker(chat, NodeFilter.SHOW_TEXT);
      let text = '';
      for (let n; text.length < 500 && (n = walker.nextNode());) {
        if (record.contains(n) || input.contains(n) || n.parentElement.closest(sidebar) || !visible(n.parentElement)) continue;
        text += n.textContent;
      }
      return text.slice(0, 500).includes(company);
    };
    const dialogs = [...document.querySelectorAll('.greet-boss-dialog, [role=dialog], .dialog-wrap, .dialog-container')]
      .filter(d => visible(d) && (d.matches('.greet-boss-dialog, .greet-pop') || !inChat || !d.contains(input) || !d.contains(record)));
    const continuation = new Set();
    const actions = (root, label) => {
      const nodes = [...root.querySelectorAll('a, button, [role=button], .btn-sure, .sure-btn, .btn, span')]
        .filter(b => !b.closest(jobSelector) && visible(b) && buttonText(b) === label);
      return nodes.filter(b => !nodes.some(other => other !== b && other.contains(b)));
    };
    for (const d of dialogs) if (d.matches('.greet-boss-dialog')) for (const b of actions(d, '继续沟通')) continuation.add(b);
    if (document.body?.innerText.includes('留在此页')) {
      for (const stay of actions(document, '留在此页')) {
        if (chat?.contains(stay)) continue;
        for (let box = stay.parentElement; box && box !== document.body; box = box.parentElement) {
          if (box.querySelector(jobSelector) || (chat && box.contains(chat))) break;
          const next = actions(box, '继续沟通');
          if (!next.length) continue;
          if (!dialogs.some(d => d.contains(box))) dialogs.push(box);
          for (const b of next) continuation.add(b);
          break;
        }
      }
    }
    const isolated = b => (enabled(b) && dialogs.every(d => d.contains(b)) ? b : null);
    const reminder = unique(document, '.dialog-wrap.greet-pop .btn-sure');
    if (buttonText(reminder) === '继续沟通') continuation.add(reminder);
    const confirmButton = continuation.size === 1 ? isolated([...continuation][0]) : null;
    const quotaButton = continuation.size === 0 ? isolated(reminder) : null;
    const outOfQuota = /机会已用完|次数已用完|还剩\s*0\s*次/.test(document.body?.innerText || '');
    return { unique, messageText, buttonText, jobButton, enabled, inputs, input, editable, inputText, chat, records,
      record, inChat, matchesGuard, dialogs, confirmButton, quotaButton, outOfQuota };
  }

  function chatScope(href, fn) {
    return guarded(() => {
      const atJob = location.pathname === href;
      if (!atJob && !/\/chat(?:\/|$)/.test(location.pathname)) return { result: 'WRONG_CHAT' };
      return fn(chatElements(), atJob);
    });
  }

  function chatState({ href, guard, greeting, confirmed }) {
    return chatScope(href, (e, atJob) => {
      const onTarget = atJob && document.body.innerText.includes(guard);
      const lightweight = e.editable && !e.records.length && !e.messageText(e.inputText()) &&
        e.dialogs.every(d => d.contains(e.input) && !d.matches('.greet-boss-dialog, .greet-pop'));
      const changed = !e.inputs.length && !e.dialogs.length && e.enabled(e.jobButton) && e.buttonText(e.jobButton) === '继续沟通';
      const matches = e.matchesGuard(guard);
      const stayed = confirmed && !e.dialogs.length && (!e.inputs.length || (matches && !e.messageText(e.inputText())));
      return {
        atJob, ready: e.inChat, matches,
        reopen: onTarget && !e.confirmButton && !e.quotaButton ? (lightweight ? 'light' : changed ? 'changed' : stayed ? 'stayed' : '') : '',
        hasInput: Boolean(e.inputs.length),
        hasGreeting: Boolean(e.inChat && e.messageText(e.record.innerText).includes(e.messageText(greeting))),
        outOfQuota: e.outOfQuota, dialog: Boolean(e.dialogs.length), confirm: Boolean(e.confirmButton), quota: Boolean(e.quotaButton),
      };
    });
  }

  /** 岗位页的「立即沟通 / 继续沟通」按钮。click=false 只检查。 */
  function jobButton({ href, guard, continuing, click }) {
    return chatScope(href, (e, atJob) => {
      const r = result => ({ result });
      if (!atJob || !document.body.innerText.includes(guard)) return r('SKIP_GUARD_JOBPAGE');
      if (document.body.innerText.includes('职位已关闭')) return r('SKIP_CLOSED');
      if (e.outOfQuota) return r('QUOTA_OUT');
      const b = e.jobButton;
      if (!e.enabled(b)) return r('UNAVAILABLE');
      const label = e.buttonText(b);
      if (continuing) {
        if (label !== '继续沟通') return r('NOT_CONTINUING');
      } else {
        if (label === '继续沟通') return r('SKIP_ALREADY_CONTACTED');
        if (label !== '立即沟通') return r('SKIP_NO_BTN');
      }
      if (e.inputs.length || e.dialogs.length) return r('SKIP_GUARD_CHAT');
      if (!click) return r('OPEN_READY');
      b.click();
      return r('OPENED');
    });
  }

  function clickConfirm({ href }) {
    return chatScope(href, e => {
      if (!e.outOfQuota && e.confirmButton) { e.confirmButton.click(); return { result: 'CLICKED' }; }
      return { result: 'NONE' };
    });
  }

  function dismissQuota({ href }) {
    return chatScope(href, e => {
      if (!e.outOfQuota && e.quotaButton && /^(确定|好的|知道了|我知道了)$/.test(e.buttonText(e.quotaButton))) {
        e.quotaButton.click();
        return { result: 'CLICKED' };
      }
      return { result: 'NONE' };
    });
  }

  /** click=false 填入草稿；click=true 核对草稿未被改动后点击发送。 */
  function write({ href, guard, greeting, click }) {
    return chatScope(href, e => {
      const r = result => ({ result });
      if (e.outOfQuota) return r('QUOTA_OUT');
      if (e.dialogs.length || !e.matchesGuard(guard)) return r('WRONG_CHAT');
      if (e.messageText(e.record.innerText).includes(e.messageText(greeting))) return r('ALREADY_PRESENT');
      if (click) {
        if (e.messageText(e.inputText()) !== e.messageText(greeting)) return r('DRAFT_CHANGED');
        const b = e.unique(e.chat, '.btn-send, .send-message');
        if (!b || b.matches(':disabled, .disabled, [aria-disabled=true]')) return r('SEND_DISABLED');
        b.click();
        return r('CLICKED');
      }
      if (e.messageText(e.inputText()) && e.messageText(e.inputText()) !== e.messageText(greeting)) return r('DRAFT_CHANGED');
      const input = e.input;
      input.focus();
      if (input.tagName === 'TEXTAREA') {
        Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, greeting);
      } else {
        input.innerText = greeting;
      }
      input.dispatchEvent(new InputEvent('input', { bubbles: true }));
      return r('FILLED');
    });
  }

  // ---------- 图片简历：文字招呼确认发出后，在同一个会话里附一张图（移植自 image_resume.py） ----------
  function ownPhotos(record) {
    const own = [...record.querySelectorAll('.message-item.item-myself, .message-item.is-me')];
    const photos = own.filter(m => m.querySelector('.message-content img, .message-image, .image-content, .message-img'));
    const last = photos[photos.length - 1];
    const state = last ? [last.innerText, last.className, ...[...last.querySelectorAll('[class]')].map(n => n.className)].join(' ') : '';
    return { count: photos.length, state };
  }

  /** 只用本会话里唯一的图片上传控件；找不到或不唯一就跳过，绝不去点别的按钮找控件。 */
  function attachImage({ href, guard, greeting, mime, ext, data }) {
    return chatScope(href, e => {
      if (!e.inChat || !e.record || !e.matchesGuard(guard)) return { result: 'SKIP' };
      if (e.dialogs.length || e.outOfQuota || !e.messageText(e.record.innerText).includes(e.messageText(greeting))) return { result: 'SKIP' };
      const controls = [...e.chat.querySelectorAll('input[type=file]:not(:disabled)')].filter(f => {
        if (f.closest('[aria-disabled=true], :disabled')) return false;
        if (!f.accept.trim()) {
          // 有的图片按钮没写 accept；通用附件控件不算。
          const label = f.closest('[aria-label]');
          return label && label !== e.chat && e.chat.contains(label) && label.getAttribute('aria-label') === '发送图片';
        }
        const accepted = f.accept.toLowerCase().split(',').map(x => x.trim());
        return accepted.includes('image/*') || accepted.includes(mime) || accepted.includes(ext) ||
          (ext === '.jpg' && accepted.includes('.jpeg'));
      });
      if (controls.length !== 1) return { result: 'SKIP' };
      const baseline = ownPhotos(e.record).count;
      const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
      const transfer = new DataTransfer();
      transfer.items.add(new File([bytes], 'resume' + ext, { type: mime }));
      controls[0].files = transfer.files;
      controls[0].dispatchEvent(new Event('change', { bubbles: true }));
      return { result: 'UPLOADED', baseline };
    });
  }

  function imageState({ href, guard, baseline }) {
    return chatScope(href, e => {
      if (!e.inChat || !e.record || !e.matchesGuard(guard)) return { result: 'SKIP' };
      const { count, state } = ownPhotos(e.record);
      if (count <= baseline) return { result: 'WAIT' };
      if (/upload-fail|upload-error|send-fail|send-error|message-fail|上传失败|发送失败|重新发送|点击重试/i.test(state)) return { result: 'FAILED' };
      if (/uploading|sending|upload-progress|send-progress|上传中|发送中/i.test(state)) return { result: 'WAIT' };
      return { result: 'VISIBLE' };
    });
  }

  function loggedIn() {
    return guarded(() => {
      const nav = document.querySelector('.nav-figure, .user-nav, .header-login-btn, .btns .btn-sign-switch');
      const text = (document.querySelector('header, .header, #header')?.innerText || '').replace(/\s+/g, ' ');
      const signedOut = /登录\s*\/?\s*注册|我要登录/.test(text) && !/消息/.test(text);
      return { loggedIn: !signedOut && (/消息/.test(text) || Boolean(nav && nav.matches('.nav-figure, .user-nav'))), path: location.pathname };
    });
  }

  globalThis.__bossAgent = { pageStatus: () => ({ guard: onBoss() ? pageStatus() : 'wrong_site' }), scanCards, readDetail,
    fetchConditions, chatState, jobButton, clickConfirm, dismissQuota, write, attachImage, imageState, loggedIn };
})();
