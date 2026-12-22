#!/usr/bin/env python3
"""Stage 6 — send greetings on zhipin.com, one job at a time.

  python3 send_batch.py --run runYYYYMMDD            # DRY RUN: prints what would be sent
  python3 send_batch.py --run runYYYYMMDD --send     # really sends (only after the user approved the list)
      [--limit 30] [--gap-min 0] [--gap-max 0]

Set both gap bounds to zero to process the next job immediately after verification.

Reads the approved greet.json, checkpoints each send before clicking, logs
progress to sent.log, and appends confirmed messages to the ledger at the end.

Proven behavior kept from the original skill:
- the browser (Safari / Chrome / Edge) is brought to front first: the chat input never renders while it is backgrounded
- skips closed postings, stops on verification, expired login or exhausted daily quota
  (regex 还剩\\s*0\\s*次 — never the bare substring '0次沟通', which matches '30次沟通')
- dismisses the quota reminder dialog via its .btn-sure span
- guards the target identity on the job page AND in the opened chat before typing
- retries a missing chat input only if the job now shows 继续沟通
Strictly sequential — parallel tabs share one chat session and cross-post.
"""
import argparse, json, os, random, re, subprocess, sys, tempfile, time
import page_guard
from common import *

PAGE_RESULTS = {'verification': 'CAPTCHA_STOP', 'login': 'LOGIN_REQUIRED', 'loading': 'PAGE_TIMEOUT'}
PAGE_STOPS = tuple(PAGE_RESULTS.values())
ACTION_STOPS = (*PAGE_STOPS, 'USER_PAUSE')
RESUMABLE = (*ACTION_STOPS, 'QUOTA_OUT', 'SAFARI_TIMEOUT')


def guarded_js(evaluate, body, stopped=None):
    """Classify the same document that will be read or mutated, before touching it."""
    expression = r"""(() => {
      if (location.protocol !== 'https:' || !/(^|\.)zhipin\.com$/i.test(location.hostname)) return 'WRONG_CHAT';
      const pageStatus = """ + page_guard.STATUS_JS + r""";
      if (pageStatus) return pageStatus;
    """ + body + '})()'
    for attempt in range(7):
        if stopped and stopped():
            return 'USER_PAUSE'
        result = evaluate(expression)
        # Only this explicit pre-action return proves that the body never executed.
        # Never replay a click after an empty response, exception or lost connection.
        if result != 'loading' or attempt == 6:
            return PAGE_RESULTS.get(result, result)
        time.sleep(0.5)


def state_stop(state):
    if state.get('blocked'):
        return 'CAPTCHA_STOP'
    return state.get('pageStop') or PAGE_RESULTS.get(page_guard.status(state.get('title', ''), state.get('path', '')))


# The confirmation button is meaningful only inside a greeting notification.
# Never select the first "继续沟通" in the document (it can belong to another job).
CHAT_ELEMENTS = r"""
  const visible = el => Boolean(el?.getClientRects().length && getComputedStyle(el).visibility === 'visible');
  const visibleNodes = (root, sel) => [...(root?.querySelectorAll(sel) || [])].filter(visible);
  const unique = (root, sel) => {
    const nodes = visibleNodes(root, sel);
    return nodes.length === 1 ? nodes[0] : null;
  };
  const messageText = s => (s || '').replace(/\s+/gu, '');
  const buttonText = el => messageText(el?.innerText);
  const jobSelector = '.btn-startchat, a.op-btn-chat';
  const jobButton = unique(document, jobSelector);
  const enabled = el => el && !el.matches(':disabled, .disabled, [aria-disabled=true]');
  const inputs = visibleNodes(document,
    ".chat-input[contenteditable=true], #chat-input[contenteditable=true], textarea.input-area, textarea#chat-input, textarea.chat-input"
  );
  const input = inputs.length === 1 ? inputs[0] : null;
  const editable = enabled(input) && !input.readOnly &&
    (input.tagName === 'TEXTAREA' || input.isContentEditable);
  const inputText = () => input.tagName === 'TEXTAREA' ? input.value : input.innerText;
  const chat = input?.closest('.chat-container, .chat-window, .chat-conversation, .chat-panel')
    || input?.closest('.chat-wrap, .chat-box, .chat-main');
  // A message list can be nested inside .chat-record. Separate lists are ambiguous.
  let records = visibleNodes(chat, '.chat-record, .message-list, .chat-message-list, .chat-message .im-list');
  if (!records.length) records = visibleNodes(chat, '.chat-content');
  const record = records.every(el => el.contains(records[records.length - 1])) ? records[0] : null;
  const inChat = Boolean(editable && record && !record.contains(input));
  const matchesGuard = company => {
    if (!inChat || !company) return false;
    // Do not match the company in old messages, the typed draft or the contacts sidebar.
    const sidebar = '.user-list, .chat-sidebar, .contacts-list';
    const titles = visibleNodes(chat, '.chat-header, .chat-title, .chat-head, .chat-user-info, .chat-top')
      .filter(t => !record.contains(t) && !input.contains(t) && !t.contains(record) &&
        !t.contains(input) && !t.closest(sidebar) && !t.querySelector(sidebar));
    if (titles.length) return titles.every(t => titles[0].contains(t)) && titles[0].innerText.includes(company);
    const walker = document.createTreeWalker(chat, NodeFilter.SHOW_TEXT);
    let text = '';
    for (let n; text.length < 500 && (n = walker.nextNode());) {
      if (record.contains(n) || input.contains(n) || n.parentElement.closest(sidebar)
          || !visible(n.parentElement)) continue;
      text += n.textContent;
    }
    return text.slice(0, 500).includes(company);
  };
  // A full chat may itself be presented as a dialog. Other overlays still block writes.
  const dialogs = [...document.querySelectorAll('.greet-boss-dialog, [role=dialog], .dialog-wrap, .dialog-container')]
    .filter(d => visible(d) && (d.matches('.greet-boss-dialog, .greet-pop') ||
        !inChat || !d.contains(input) || !d.contains(record)));
  const continuation = new Set();
  const actions = (root, label) => {
    const nodes = [...root.querySelectorAll('a, button, [role=button], .btn-sure, .sure-btn, .btn, span')]
      .filter(b => !b.closest(jobSelector) && visible(b) && buttonText(b) === label);
    return nodes.filter(b => !nodes.some(other => other !== b && other.contains(b)));
  };
  for (const d of dialogs) {
    if (d.matches('.greet-boss-dialog')) {
      for (const b of actions(d, '继续沟通')) continuation.add(b);
    }
  }
  // Some notifications lack the usual class. Only accept a local pair of actions,
  // never a matching detail-page button or text in a conversation.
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
  const isolated = b => enabled(b) && dialogs.every(d => d.contains(b)) ? b : null;
  const reminder = unique(document, '.dialog-wrap.greet-pop .btn-sure');
  if (buttonText(reminder) === '继续沟通') continuation.add(reminder);
  const confirmButton = continuation.size === 1 ? isolated([...continuation][0]) : null;
  const quotaButton = continuation.size === 0 ? isolated(reminder) : null;
  const outOfQuota = /机会已用完|次数已用完|还剩\s*0\s*次/.test(document.body?.innerText || '');
"""


def save_sent(path, sent):
    # Windows does not allow moving or removing the open file. Close before both.
    tmp = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=os.path.dirname(path),
                                      prefix='.sent-', delete=False)
    try:
        with tmp:
            json.dump(sent, tmp, ensure_ascii=False, indent=1)
            tmp.flush()
            os.fsync(tmp.fileno())
        # Windows indexers can briefly hold the source or destination without
        # FILE_SHARE_DELETE. Only retry the atomic rename, never the click.
        for attempt in range(6):
            try:
                os.replace(tmp.name, path)
                break
            except PermissionError as exc:
                if getattr(exc, 'winerror', None) not in (5, 32) or attempt == 5:
                    raise
                time.sleep(0.025 * 2**attempt)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


class ChatNavigator:
    """One job and one verified chat. Client-side checks are repeated before each mutation."""
    def __init__(self, item, stopped=lambda: False):
        self.href = norm_href(item['href'])
        self.guard = json.dumps(item['guard'])
        self.greeting = json.dumps(item['greeting'])
        self.windows = None
        self.confirmed = False
        self.stopped = stopped

    def evaluate(self, expr):
        if not self.windows:
            return js(expr)
        try:
            return self.windows.evaluate(expr)
        except (OSError, self.cdp.CDPError):
            return ''  # e.g. document changed during the click

    def poll(self):
        if not self.windows:
            return 'READY'
        try:
            return self.windows.poll()
        except (OSError, self.cdp.CDPError):
            return 'WAIT'

    def chat_js(self, body, *, mutate=False):
        # All operations, including an optional image, are bound to the selected page.
        # Once clicked, read-only echo checks must finish even if another worker paused.
        return guarded_js(self.evaluate, CHAT_ELEMENTS + r"""
          const atJob = location.pathname === """ + json.dumps(self.href) + r""";
          if (!atJob && !/\/chat(?:\/|$)/.test(location.pathname)) return 'WRONG_CHAT';
        """ + body, self.stopped if mutate else None)

    def state(self):
        raw = self.chat_js(r"""
          const company = """ + self.guard + r""";
          const onTarget = atJob && document.body.innerText.includes(company);
          // A lightweight first-contact panel cannot prove recipient or message history.
          // It is a hint to reopen the job, never permission to type into the panel.
          const lightweight = editable && !records.length && !messageText(inputText()) &&
            dialogs.every(d => d.contains(input) && !d.matches('.greet-boss-dialog, .greet-pop'));
          const changed = !inputs.length && !dialogs.length && enabled(jobButton) &&
            buttonText(jobButton) === '继续沟通';
          const matches = matchesGuard(company);
          // The notification went away but its navigation never happened. Do not
          // type into the underlying job page, even if its old header matches.
          const stayed = """ + json.dumps(self.confirmed) + r""" && !dialogs.length &&
            (!inputs.length || (matches && !messageText(inputText())));
          return JSON.stringify({title: document.title, atJob, ready: inChat,
            matches,
            reopen: onTarget && !confirmButton && !quotaButton &&
              (lightweight ? 'light' : changed ? 'changed' : stayed ? 'stayed' : ''),
            hasInput: Boolean(inputs.length),
            hasGreeting: Boolean(inChat && messageText(record.innerText).includes(
                messageText(""" + self.greeting + r"""))),
            outOfQuota, dialog: Boolean(dialogs.length), confirm: Boolean(confirmButton),
            quota: Boolean(quotaButton)});
        """)
        if raw in PAGE_STOPS:
            return {'pageStop': raw, 'blocked': raw == 'CAPTCHA_STOP'}
        try:
            state = json.loads(raw)
            return state if isinstance(state, dict) else {}
        except (TypeError, ValueError):
            return {}

    def button(self, continuing, click):
        return self.chat_js(r"""
          if (!atJob || !document.body.innerText.includes(""" + self.guard + r""")) return 'SKIP_GUARD_JOBPAGE';
          if (document.body.innerText.includes('职位已关闭')) return 'SKIP_CLOSED';
          if (outOfQuota) return 'QUOTA_OUT';
          const b = jobButton;
          if (!enabled(b)) return 'UNAVAILABLE';
          const label = buttonText(b);
          if (""" + json.dumps(continuing) + r""") {
            if (label !== '继续沟通') return 'NOT_CONTINUING';
          } else {
            if (label === '继续沟通') return 'SKIP_ALREADY_CONTACTED';
            if (label !== '立即沟通') return 'SKIP_NO_BTN';
          }
          if (inputs.length || dialogs.length) return 'SKIP_GUARD_CHAT';
          if (!""" + json.dumps(click) + r""") return 'OPEN_READY';
          b.click();
          return 'OPENED';
        """, mutate=click)

    def open(self, continuing, record_open):
        self.confirmed = False
        if not HREF_RE.fullmatch(self.href):
            return 'SKIP_GUARD_JOBPAGE'
        if self.stopped():
            return 'USER_PAUSE'
        r = nav(BASE + self.href)
        if r.returncode != 0:
            return f'NAV_FAIL {r.stderr[:90]}'
        path = guarded_js(js, 'return location.pathname;', self.stopped)
        if path in ACTION_STOPS:
            return path
        if path != self.href:
            return 'NAV_STALE'
        if BACKEND != 'safari':
            import browser_cdp
            self.cdp = browser_cdp
            try:
                self.windows = browser_cdp.ChatWindows()
            except (OSError, browser_cdp.CDPError):
                return 'NAV_FAIL (无法核对聊天标签页)'
        for _ in range(4):
            if self.stopped():
                return 'USER_PAUSE'
            action = self.button(continuing, False)
            if action != 'UNAVAILABLE':
                break
            time.sleep(2)
        if action == 'OPEN_READY':
            if self.stopped():
                return 'USER_PAUSE'
            cancel_open = None if continuing else record_open(self.href)
            action = 'USER_PAUSE' if self.stopped() else self.button(continuing, True)
            if action in ACTION_STOPS and cancel_open:
                # The page guard returned before the first-contact button could run.
                cancel_open()
            if not action:  # The page may have navigated before returning the result.
                action = 'OPENED'
        if action != 'OPENED':
            if continuing and action in ('UNAVAILABLE', 'NOT_CONTINUING'):
                return 'FAIL_NO_INPUT (继续沟通入口不可用)'
            return {'UNAVAILABLE': 'SKIP_NO_BTN', 'WRONG_CHAT': 'SKIP_GUARD_JOBPAGE'}.get(
                action, action or 'OPEN_UNVERIFIED')
        return self.await_input(continuing)

    def await_input(self, continuing):
        quota_dismissed = False
        mismatch = False
        hint = ''
        stable_since = None
        deadline = time.monotonic() + 30
        for _ in range(60):
            if self.stopped():
                return 'USER_PAUSE'
            target = self.poll()
            if target not in ('READY', 'WAIT'):
                return target
            state = self.state() if target == 'READY' else {}
            stop = state_stop(state)
            if stop:
                return stop
            if state.get('outOfQuota'):
                return 'QUOTA_OUT'
            if self.stopped():
                return 'USER_PAUSE'
            # Give a slow inline chat time to become usable. A popup, transition,
            # or change of hint restarts the grace period. Never reopen a retry.
            observed = state.get('reopen') if not continuing and not mismatch else ''
            if observed != hint:
                hint, stable_since = observed, time.monotonic()
            if state.get('confirm') and not self.confirmed:
                self.confirmed = True
                action = self.chat_js("if (!outOfQuota && confirmButton) confirmButton.click()", mutate=True)
                if action in ACTION_STOPS:
                    return action
            elif state.get('quota') and not quota_dismissed:
                quota_dismissed = True
                action = self.chat_js("if (!outOfQuota && quotaButton && /^(确定|好的|知道了|我知道了)$/.test(buttonText(quotaButton))) quotaButton.click()", mutate=True)
                if action in ACTION_STOPS:
                    return action
            elif state.get('ready') and not state.get('dialog'):
                # A stale input can remain visible beneath the confirmation modal.
                if not (state.get('atJob') and (continuing or self.confirmed)):
                    if state.get('matches'):
                        return 'CHAT_READY'
                    mismatch = True
            if hint and time.monotonic() - stable_since >= 3:
                return 'REOPEN_' + hint.upper()
            if time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        if target == 'WAIT':
            return 'PAGE_TIMEOUT'
        if mismatch or state.get('dialog') or state.get('hasInput'):
            return 'SKIP_GUARD_CHAT'
        return 'FAIL_NO_INPUT'

    def write(self, click):
        return self.chat_js(r"""
          if (outOfQuota) return 'QUOTA_OUT';
          if (dialogs.length || !matchesGuard(""" + self.guard + r""")) return 'WRONG_CHAT';
          const text = """ + self.greeting + r""";
          if (messageText(record.innerText).includes(messageText(text))) return 'ALREADY_PRESENT';
          if (""" + json.dumps(click) + r""") {
            if (messageText(inputText()) !== messageText(text)) return 'DRAFT_CHANGED';
            const b = unique(chat, '.btn-send, .send-message');
            if (!b || b.matches(':disabled, .disabled, [aria-disabled=true]')) return 'SEND_DISABLED';
            b.click();
            return 'CLICKED';
          }
          if (messageText(inputText()) && messageText(inputText()) !== messageText(text)) return 'DRAFT_CHANGED';
          input.focus();
          if (input.tagName === 'TEXTAREA') {
            Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, text);
          } else {
            input.innerText = text;
          }
          input.dispatchEvent(new InputEvent('input', {bubbles:true}));
          return 'FILLED';
        """, mutate=True)

    def close(self, verified=False):
        if self.windows:
            self.windows.close(verified)


def main():
    cfg = load_config()
    sc = cfg['send']
    ap = argparse.ArgumentParser()
    ap.add_argument('--run')
    ap.add_argument('--send', action='store_true')
    ap.add_argument('--status', action='store_true', help='show the local status of each approved greeting')
    ap.add_argument('--limit', type=int, default=sc['max_per_run'])
    ap.add_argument('--gap-min', type=float, default=sc['gap_seconds_min'])
    ap.add_argument('--gap-max', type=float, default=sc['gap_seconds_max'])
    ap.add_argument('--stop-file', help='stop new actions, but reconcile clicks already issued')
    a = ap.parse_args()
    if a.status and a.send:
        ap.error('--status cannot be combined with --send')
    if not 0 <= a.gap_min <= a.gap_max < float('inf'):
        ap.error('发送间隔需满足 0 ≤ 最短间隔 ≤ 最长间隔，单位为秒。')

    d = run_dir(a.run)
    if not a.send:
        return run_batch(a, cfg, d)
    with open(os.path.join(os.path.dirname(d), '.send-session.lock'), 'a', encoding='utf-8') as lock:
        if not lock_exclusive(lock):
            sys.exit(f'另一个批次正在使用 {browser_label()} 发送，请等待结束。')
        return run_batch(a, cfg, d)


def gap_remaining(sent, minimum):
    """Keep the configured lower bound even across consecutive CLI invocations."""
    for row in reversed(sent):
        if row.get('existing') or not row.get('sent_at'):
            continue
        try:
            last = time.mktime(time.strptime(row['sent_at'], '%Y-%m-%d %H:%M:%S'))
        except (OSError, TypeError, ValueError, OverflowError):
            continue
        # Stored wall times have second resolution. Round up for a partial second.
        return max(0, minimum - max(0, time.time() - last - 1))
    return 0


def run_batch(a, cfg, d):
    with open(os.path.join(d, 'greet.json'), encoding='utf-8') as f:
        jobs = json.load(f)
    sent_p = os.path.join(d, 'sent.json')
    log_p = os.path.join(d, 'sent.log')
    sent, previous_log = [], ''
    if os.path.exists(sent_p):
        with open(sent_p, encoding='utf-8') as f:
            sent = json.load(f)
    if os.path.exists(log_p):
        with open(log_p, encoding='utf-8') as f:
            previous_log = f.read()
    recorded_hrefs = {norm_href(s['href']) for s in sent}
    done = all_sent_hrefs(cfg) | recorded_hrefs
    results_by_href = dict(re.findall(r'^\[[^\n]+?\] JOB_RESULT (\S+) (.+)$', previous_log, re.M))
    # A queue can become stale after approval. Report newly discovered cross-run
    # contacts to the workbench, but never replace this run's existing receipts.
    seen = (recorded_hrefs if a.send else done) | {
        h for h, result in results_by_href.items() if result.split()[0] not in RESUMABLE}
    limit = max(0, min(a.limit, cfg['send']['max_per_run'] - sum(not s.get('existing') for s in sent)))
    todo = []
    for job in jobs:
        href = norm_href(job['href'])
        if href in seen or len(todo) >= limit:
            continue
        seen.add(href)
        todo.append(job)

    if a.status:
        recorded = {norm_href(s['href']): s for s in sent}
        last_status = dict(re.findall(r'^\[[^\n]+?\] \d+\. (.*?) - ([^\n]+)', previous_log, re.M))
        for i, job in enumerate(jobs, 1):
            href = norm_href(job['href'])
            entry = recorded.get(href)
            if entry is None:
                status = '已有跨批记录' if href in done else results_by_href.get(href, last_status.get(job['company'], '未发送'))
            elif entry.get('verified') is False:
                status = '发送结果待核验'
            else:
                status = '会话中已有全文' if entry.get('existing') else '已记录发送成功'
            print(f"{i}. {job['company']} · {status}")
        return

    def log(msg, durable=False):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        if a.send:
            with open(log_p, 'a', encoding='utf-8') as file:
                file.write(line + '\n')
                if durable:
                    file.flush()
                    os.fsync(file.fileno())

    if not a.send:
        print(f'DRY RUN — {len(todo)} to send (limit {a.limit}), gap {a.gap_min}-{a.gap_max}s. Nothing was sent.\n')
        for i, j in enumerate(todo, 1):
            print(f"{i}. {j['company']} · {j['title']} · {j['loc']}\n   {j['greeting']}")
        return

    paused = False

    def stop_requested():
        nonlocal paused
        if not paused and a.stop_file:
            paused = os.path.exists(a.stop_file)
        return paused

    def contacted(item):
        # Recheck the current ledger after queueing. OPEN_CHECKPOINT alone is
        # not proof of delivery. The in-flight sent.json row must not be
        # considered here, so do this before creating the pre-click receipt.
        href, company = norm_href(item['href']), item['company']
        return (href in done or href in all_sent_hrefs(cfg) or company in ledger_companies(cfg)
                or company in cfg.get('exclude_companies', ())
                or (cfg.get('one_job_per_company_per_round')
                    and any(row.get('company') == company for row in sent)))

    def progress(stage, href='', seconds=0):
        # Console only. This is never consumed as a send result or retry signal.
        print('RUN_EVENT ' + json.dumps(dict(stage=stage, href=href, seconds=seconds)), flush=True)

    def wait_gap(delay):
        if delay > 0:
            progress('gap', seconds=delay)
            log(f'等待 {delay:.0f} 秒后处理下一条')
        while delay > 0 and not stop_requested():
            part = min(1.0, delay)
            time.sleep(part)
            delay -= part

    if not todo:
        log('DONE sent_now=0 本批无需发送。')
        return
    if a.gap_min > 0:
        wait_gap(gap_remaining(sent, a.gap_min))
    if stop_requested():
        log('STOP (USER_PAUSE 用户暂停)')
        return
    open_checkpoints = set()
    for event, href in re.findall(r'^\[[^\n]+?\] (OPEN_CHECKPOINT|OPEN_CANCELLED) (\S+)$', previous_log, re.M):
        if event == 'OPEN_CHECKPOINT':
            open_checkpoints.add(href)
        else:
            open_checkpoints.discard(href)

    def record_open(href):
        log(f'OPEN_CHECKPOINT {href}', durable=True)
        open_checkpoints.add(href)

        def cancel():
            log(f'OPEN_CANCELLED {href}', durable=True)
            open_checkpoints.discard(href)
        return cancel

    def send_image(chat, item, entry):
        """Optional, separately approved image. A failed upload never repeats the text."""
        if stop_requested():
            entry['image_status'] = 'skipped'
            save_sent(sent_p, sent)
            return 'SENT', False
        entry['image_status'] = 'uncertain'
        save_sent(sent_p, sent)
        try:
            import image_resume
            try:
                result = image_resume.send_after_text(d, item, chat.guard, chat.chat_js)
            except image_resume.VerificationRequired:
                return 'CAPTCHA_STOP', True
            if result in PAGE_STOPS:
                return result, True
            if result in ('confirmed', 'uncertain', 'skipped'):
                entry['image_status'] = result
        except Exception:
            # Image support is optional. Do not log private file paths or image data.
            log('图片简历未能确认，请在聊天中核对。')
        save_sent(sent_p, sent)
        log(f"图片简历状态 {entry['image_status']}")
        return 'SENT', False

    def deliver(chat, item, entry):
        if stop_requested():
            return 'USER_PAUSE', True
        continuing = chat.href in open_checkpoints
        progress('continue' if continuing else 'open', chat.href)
        status = chat.open(continuing, record_open)
        reopen_reasons = {
            'REOPEN_LIGHT': '识别到简化聊天框，未写入消息',
            'REOPEN_CHANGED': '沟通入口已切换，尚未打开聊天框',
            'REOPEN_STAYED': '确认后仍停留在岗位页，未使用原输入框',
            'FAIL_NO_INPUT': '等待聊天框超时',
        }
        if status in reopen_reasons and not continuing and chat.href in open_checkpoints:
            if stop_requested():
                return 'USER_PAUSE', True
            log(f"{item['company']} · {reopen_reasons[status]}，仅从本岗位的继续沟通入口重试一次")
            chat.close()
            progress('continue', chat.href)
            status = chat.open(True, record_open)
        if status != 'CHAT_READY':
            return status, status in RESUMABLE

        progress('draft', chat.href)
        if stop_requested():
            return 'USER_PAUSE', True
        filled = chat.write(False)
        if filled == 'ALREADY_PRESENT':
            sent.append({**entry, 'verified': True, 'existing': True})
            save_sent(sent_p, sent)
            return 'ALREADY_PRESENT', False
        if filled in RESUMABLE:
            return filled, True
        if filled != 'FILLED':
            return 'SKIP_GUARD_CHAT' if filled == 'WRONG_CHAT' else 'INPUT_UNVERIFIED', False

        if stop_requested():
            return 'USER_PAUSE', True
        if contacted(item):
            return 'SKIP_ALREADY_CONTACTED', False
        if stop_requested():
            return 'USER_PAUSE', True
        # Preserve uncertainty if the process stops during or immediately after the click.
        entry.update(sent_at=time.strftime('%Y-%m-%d %H:%M:%S'), verified=False)
        sent.append(entry)
        save_sent(sent_p, sent)
        for _ in range(5):
            try:
                action = 'USER_PAUSE' if stop_requested() else chat.write(True)
            except subprocess.TimeoutExpired:
                return 'SENT_UNVERIFIED (点击超时)', True
            if action != 'SEND_DISABLED':
                break
            time.sleep(1)
        if action == 'ALREADY_PRESENT':
            entry.pop('sent_at', None)
            entry.update(verified=True, existing=True)
            save_sent(sent_p, sent)
            return action, False
        if action in ('WRONG_CHAT', 'DRAFT_CHANGED', 'SEND_DISABLED', *RESUMABLE):
            sent.pop()
            save_sent(sent_p, sent)
            return (action, True) if action in RESUMABLE else ('NOT_SENT_' + action, False)
        if action != 'CLICKED':
            return 'SENT_UNVERIFIED (点击结果未知)', True

        progress('echo', chat.href)
        for _ in range(4):
            time.sleep(2)
            state = chat.state()
            stop = state_stop(state)
            if stop:
                reason = '发送后出现验证' if stop == 'CAPTCHA_STOP' else stop
                return f'SENT_UNVERIFIED ({reason})', True
            if state.get('matches') and state.get('hasGreeting'):
                entry['verified'] = True
                save_sent(sent_p, sent)
                if item.get('image_sha256'):
                    progress('image', chat.href)
                    return send_image(chat, item, entry)
                return 'SENT', False
        return 'SENT_UNVERIFIED (未读到全文回显)', False

    def send_item(item):
        entry = {k: item.get(k) for k in ('title', 'company', 'loc', 'href', 'greeting', 'is_ai')}
        chat = ChatNavigator(item, stop_requested)
        try:
            return deliver(chat, item, entry)
        finally:
            chat.close(entry.get('verified') is True and not entry.get('existing') and
                       entry.get('image_status') != 'uncertain' and not stop_requested())

    ready = False
    log(f'START todo={len(todo)} already_sent_this_run={len(sent)}')
    results = []

    for i, item in enumerate(todo, 1):
        if stop_requested():
            log('STOP (USER_PAUSE 用户暂停)')
            break
        log(f"[{i}/{len(todo)}] 正在处理 {item['company']}")
        try:
            if contacted(item):
                status, stop = 'SKIP_ALREADY_CONTACTED', False
            else:
                if not ready:
                    ok, msg = probe()
                    if not ok:
                        log('PROBE_FAIL ' + ' '.join(msg.splitlines()))
                        print(probe_help())
                        sys.exit(2)
                    if stop_requested():
                        log('STOP (USER_PAUSE 用户暂停)')
                        break
                    activate()
                    time.sleep(2)
                    ready = True
                status, stop = send_item(item)
        except subprocess.TimeoutExpired:
            status, stop = 'SAFARI_TIMEOUT (查看本地发送状态)', True
        if status == 'USER_PAUSE':
            # No terminal job result until a click has actually been issued.
            log('STOP (USER_PAUSE 用户暂停)')
            break
        log(f"JOB_RESULT {norm_href(item['href'])} {status}", durable=True)
        log(f"{i}. {item['company']} - {status}")
        results.append(status)
        if stop:
            log(f'STOP ({status})')
            break
        if stop_requested():
            log('STOP (USER_PAUSE 用户暂停)')
            break
        # a NAV_FAIL on several items in a row means the shared step is broken: stop, don't loop
        if len(results) >= 3 and all(r.startswith(('NAV_', 'SKIP_GUARD')) for r in results[-3:]):
            log('STOP (3 consecutive nav/guard failures — check the browser window/tab, then re-run)')
            break
        if i < len(todo) and a.gap_max > 0:
            wait_gap(random.uniform(a.gap_min, a.gap_max))
    n_sent = sum(r == 'SENT' for r in results)
    n_confirmed = sum(s.get('verified') is not False and not s.get('existing') for s in sent)
    n_uncertain = sum(s.get('verified') is False for s in sent)
    ledger = subprocess.run([sys.executable, os.path.join(SCRIPTS, 'ledger.py'), 'append', '--run', os.path.basename(d)])
    log(f'DONE sent_now={n_sent} sent_total_this_run={n_confirmed} unverified={n_uncertain}')
    if ledger.returncode:
        log('LEDGER_FAILED (发送记录已保留)')
        sys.exit(ledger.returncode)


if __name__ == '__main__':
    main()
