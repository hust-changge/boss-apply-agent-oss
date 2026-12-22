"""Offline fixtures for the same chat reader used in both clients."""
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1] / 'browser-extension'
SENT = dict(key='r1', href='/job_detail/test.html', company='样例科技',
            greeting='您好，我想了解后端岗位。', ts=1700000000000)
MINE = '<li class="message-item item-myself"><div class="message-content">您好，我想了解后端岗位。</div><span>已读</span></li>'
OTHER = '<li class="message-item item-friend" data-time="1700000600"><div class="message-content">周五方便吗？</div></li>'
HEADER = '<div class="chat-header"><span class="company-name">样例科技</span><a href="/job_detail/test.html?from=chat">后端</a></div>'


@unittest.skipUnless(sync_playwright, 'Optional Playwright dependency')
class ChatReplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(channel='chrome', headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(offline=True)
        self.addCleanup(self.page.close)
        self.page.route('**/*', lambda route: route.fulfill(body='<body></body>', content_type='text/html'))
        self.page.goto('https://www.zhipin.com/web/geek/chat')
        self.page.add_script_tag(path=ROOT / 'lib/reply-dom.js')

    def show(self, messages, header=HEADER, extra=''):
        self.page.locator('body').evaluate('(b, html) => b.innerHTML = html', f'''
            <div class="chat-container">{header}
              <div class="chat-record"><ul class="im-list">{messages}</ul></div>
              <textarea class="input-area">我的草稿</textarea>
            </div>{extra}''')

    def scan(self, *rows):
        return self.page.evaluate('rows => globalThis.__bossReplyScan(rows)', list(rows) or [SENT])

    def test_only_returns_target_and_first_observed_reply_time(self):
        self.show(MINE + OTHER + OTHER.replace('1700000600', '1700000700'))
        self.assertEqual(self.page.evaluate('globalThis.__bossReplyScan()'),
                         dict(status='snapshot', company='样例科技', href=SENT['href']))
        self.assertEqual(self.scan(), dict(status='matched', key='r1', replyTs=1700000600000))
        self.assertEqual(self.page.locator('textarea').input_value(), '我的草稿')

    def test_receipts_notices_drafts_and_unrelated_messages_never_count(self):
        for body in (OTHER + MINE, MINE + MINE, OTHER, MINE.replace('您好', '你好') + OTHER,
                     MINE + OTHER.replace('item-friend', 'item-system'),
                     MINE + OTHER.replace('item-friend', 'item-friend system-message'),
                     MINE + OTHER.replace('周五方便吗？', '已读'),
                     MINE + OTHER.replace('周五方便吗？', '[自动回复] 稍后联系'),
                     MINE + OTHER.replace('周五方便吗？', '<span class="message-text">请发简历</span><span class="tag">自动回复</span>'),
                     MINE + OTHER.replace('周五方便吗？', '对方撤回了一条消息'),
                     MINE + OTHER.replace('周五方便吗？', '<span class="system-tip">请发送简历</span>'),
                     MINE + OTHER.replace('周五方便吗？', SENT['greeting']),
                     MINE + OTHER.replace('item-friend', 'unknown-author'),
                     MINE + '<div hidden>' + OTHER + '</div>'):
            with self.subTest(body=body):
                self.show(body, extra='<div class="chat-sidebar">' + OTHER + '</div>')
                self.assertEqual(self.scan()['status'], 'no_match')

    def test_inconsistent_dates_do_not_count_and_missing_time_is_not_guessed(self):
        self.show(MINE.replace('<li ', '<li data-time="1700000006" ') + OTHER.replace('1700000600', '1700000002'))
        self.assertEqual(self.scan()['status'], 'no_match')
        for value in ('1699999000', '2200000000'):
            self.show(MINE + OTHER.replace('1700000600', value))
            self.assertEqual(self.scan()['status'], 'no_match')
        self.show(MINE + OTHER.replace('1700000600', '昨天 13:00') + OTHER)
        self.assertEqual(self.scan(), dict(status='matched', key='r1', replyTs=None))

    def test_never_guess_between_companies_panels_or_multiple_deliveries(self):
        for header in (HEADER.replace('样例科技', '样例科技集团'), HEADER.replace('test.html', 'test2.html'),
                       HEADER * 2, '<aside class="user-list">' + HEADER + '</aside>'):
            self.show(MINE + OTHER, header)
            self.assertNotEqual(self.scan()['status'], 'matched')
        self.show(MINE + OTHER)
        self.assertEqual(self.scan(SENT, dict(SENT, key='r2'))['status'], 'ambiguous')
        self.show(MINE + OTHER, extra='<div class="chat-record">' + MINE + '</div>')
        self.assertEqual(self.scan()['status'], 'ambiguous')
        self.show(HEADER + MINE + OTHER, header='')
        self.assertNotEqual(self.scan()['status'], 'matched')

    def test_company_only_needs_full_name_and_actual_outbound_greeting(self):
        self.show(MINE + OTHER, '<div class="chat-title">样例科技</div>')
        self.assertEqual(self.scan()['status'], 'matched')
        self.show(MINE + OTHER, '<div class="chat-title"><span class="company">样例…</span></div>')
        self.assertNotEqual(self.scan(dict(SENT, company='样例…'))['status'], 'matched')

    def test_verification_login_and_non_chat_pages_are_not_scanned(self):
        for cls in ('captcha-dialog', 'login-dialog', 'geetest_panel_box'):
            self.show(MINE + OTHER, extra=f'<div class="{cls}">请完成验证</div>')
            self.assertEqual(self.scan()['status'], 'blocked')
        self.show(MINE + OTHER)
        self.page.evaluate("history.pushState({}, '', '/web/geek/job?next=/web/geek/chat')")
        self.assertEqual(self.scan()['status'], 'blocked')
