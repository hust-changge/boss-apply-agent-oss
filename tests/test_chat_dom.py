"""Optional, fully offline DOM tests. Requires Playwright and local Chrome."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.claude/skills/boss-zhipin-apply/scripts'))
import send_batch as send

JOB = dict(href='/job_detail/fixture.html', guard='测试公司', greeting='模拟问候')
ENTRY = '<p>测试公司</p><button class="btn-startchat">立即沟通</button>'
INPUT = '<textarea class="input-area"></textarea>'
CHAT = '''<div class="chat-container"><div class="chat-header">测试公司</div>
<div class="chat-record"><div class="chat-message"><ul class="im-list"><li>记录</li></ul></div></div>
<textarea class="input-area"></textarea><button class="btn-send">发送</button></div>'''


@unittest.skipUnless(sync_playwright, 'Optional Playwright dependency')
class OfflineChatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(channel='chrome', headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        # Ephemeral browser context with all requests intercepted, no network or saved profile.
        self.page = self.browser.new_page(offline=True)
        self.addCleanup(self.page.close)
        self.page.route('**/*', lambda route: route.fulfill(body='<!doctype html><body></body>', content_type='text/html'))
        self.page.goto('https://offline-fixture.zhipin.com' + JOB['href'])
        self.chat = send.ChatNavigator(JOB)
        self.chat.evaluate = self.page.evaluate

    def test_new_inline_panel_inside_dialog_and_duplicate_echo(self):
        self.page.set_content(ENTRY + '<template>' + CHAT + '</template>')
        self.page.evaluate("""() => { document.querySelector('button').onclick = () => {
          const wrap = document.createElement('div');
          wrap.className = 'dialog-wrap';
          wrap.innerHTML = document.querySelector('template').innerHTML;
          document.body.append(wrap);
          wrap.querySelector('button').onclick = () => {
            wrap.querySelector('li').innerText = wrap.querySelector('textarea').value;
          };
        }; }""")
        self.assertEqual(self.chat.button(False, True), 'OPENED')
        self.assertEqual(self.chat.await_input(False), 'CHAT_READY')
        self.assertEqual(self.chat.write(False), 'FILLED')
        self.assertEqual(self.chat.write(True), 'CLICKED')
        self.assertTrue(self.chat.state()['hasGreeting'])
        self.assertEqual(self.chat.write(False), 'ALREADY_PRESENT')

    def test_verification_roles_are_normal_job_titles_through_echo(self):
        for role in ('AI应用验证实习生', '安全验证工程师', '芯片验证实习生'):
            title = f'<title>「{role}招聘」_测试公司招聘-BOSS直聘</title>'
            self.page.set_content(title + ENTRY)
            self.assertEqual(self.chat.button(False, False), 'OPEN_READY')
            self.page.set_content(title + CHAT)
            self.assertEqual(self.chat.await_input(False), 'CHAT_READY')
            self.assertEqual(self.chat.write(False), 'FILLED')
            self.assertEqual(self.chat.write(True), 'CLICKED')
            self.page.locator('li').evaluate('(el, text) => el.innerText = text', JOB['greeting'])
            self.assertTrue(self.chat.state()['hasGreeting'])

    def test_real_overlay_wins_even_on_a_ready_job_and_chat(self):
        title = '<title>「AI应用验证实习生招聘」_测试公司招聘-BOSS直聘</title>'
        for overlay, stop in [('<div class="captcha-dialog">安全验证</div>', 'CAPTCHA_STOP'),
                              ('<div class="login-dialog">登录</div>', 'LOGIN_REQUIRED')]:
            self.page.set_content(title + ENTRY + overlay)
            self.assertEqual(self.chat.button(False, True), stop)
            self.page.set_content(title + CHAT + overlay)
            self.assertEqual(self.chat.await_input(False), stop)
            self.assertEqual(self.chat.write(False), stop)
            self.assertEqual(self.page.locator('textarea').input_value(), '')
            self.assertEqual(self.chat.chat_js('throw new Error("must not upload")'), stop)

    def test_navigation_guard_distinguishes_challenge_login_and_stalled_loading(self):
        with patch.object(send, 'BACKEND', 'safari'), patch.object(send, 'js', side_effect=self.page.evaluate), \
                patch.object(send, 'nav') as nav, patch.object(send, 'time'):
            nav.return_value.returncode = 0
            for path, title, expected in [
                    ('/web/user/safe/verify-slider', '', 'CAPTCHA_STOP'),
                    ('/web/user/login', '', 'LOGIN_REQUIRED'),
                    (JOB['href'], '请稍候...', 'PAGE_TIMEOUT')]:
                self.page.goto('https://offline-fixture.zhipin.com' + path)
                self.page.set_content(f'<title>{title}</title>' + ENTRY)
                self.assertEqual(self.chat.open(False, self.fail), expected)

    def test_lightweight_panel_or_changed_entry_never_accepts_text(self):
        for body, hint in [(ENTRY + INPUT, 'light'), (ENTRY.replace('立即', '继续'), 'changed'),
                           (ENTRY + INPUT * 2, ''), (ENTRY + INPUT.replace('></', '>我的草稿</'), ''),
                           (ENTRY + INPUT.replace('textarea class', 'textarea readonly class'), '')]:
            self.page.set_content(body)
            self.assertEqual(self.chat.state()['reopen'], hint)
            self.assertEqual(self.chat.write(False), 'WRONG_CHAT')
        self.page.set_content(ENTRY + INPUT)
        self.assertEqual(self.chat.button(False, True), 'SKIP_GUARD_CHAT')

    def test_scoped_confirmation_does_not_click_another_job_or_a_stale_input(self):
        for dialog in [
            '<div class="greet-boss-dialog"><div class="greet-boss-footer"><a class="sure-btn">继续沟通</a></div></div>',
            '<section><span>留在此页</span><button><span>继续沟通</span></button></section>',
            '<div class="dialog-wrap greet-pop"><span class="btn-sure">继续沟通</span></div>',
        ]:
            self.page.set_content(ENTRY.replace('立即', '继续') + CHAT + dialog)
            self.assertTrue(self.chat.state()['confirm'])
            self.assertEqual(self.chat.write(False), 'WRONG_CHAT')
            self.page.evaluate("""() => {
              window.clicks = [];
              document.querySelector('.btn-startchat').onclick = () => clicks.push('job');
              const dialog = document.body.lastElementChild;
              dialog.onclick = () => { clicks.push('dialog'); dialog.remove(); };
            }""")
            with patch.object(send, 'time') as clock:
                clock.monotonic.side_effect = iter(range(40))
                self.assertEqual(self.chat.await_input(False), 'REOPEN_STAYED')
            self.assertEqual(self.page.evaluate('window.clicks'), ['dialog'])
            self.assertEqual(self.page.locator('textarea').input_value(), '')
            self.chat.confirmed = False

    def test_reentry_requires_the_same_job_company_and_continue_button(self):
        self.page.set_content(ENTRY)
        self.assertEqual(self.chat.button(True, True), 'NOT_CONTINUING')
        self.page.set_content(ENTRY.replace('立即', '继续'))
        self.assertEqual(self.chat.button(False, True), 'SKIP_ALREADY_CONTACTED')
        self.assertEqual(self.chat.button(True, False), 'OPEN_READY')
        self.page.set_content(ENTRY.replace('立即', '继续').replace('测试公司', '其他公司'))
        self.assertEqual(self.chat.button(True, True), 'SKIP_GUARD_JOBPAGE')
        self.page.evaluate("history.pushState({}, '', '/job_detail/elsewhere.html')")
        self.page.set_content(ENTRY.replace('立即', '继续'))
        self.assertEqual(self.chat.button(True, True), 'WRONG_CHAT')

    def test_unknown_or_ambiguous_overlays_block_writes(self):
        for overlay in ['<div role="dialog">未识别弹窗</div>',
                        '<div class="greet-boss-dialog"><a>继续沟通</a><a>继续沟通</a></div>']:
            self.page.set_content(CHAT + overlay)
            self.assertFalse(self.chat.state()['confirm'])
            self.assertEqual(self.chat.write(False), 'WRONG_CHAT')
        self.page.set_content(ENTRY.replace('立即', '继续') + '<span>留在此页</span>')
        self.assertFalse(self.chat.state()['confirm'])

    def test_recipient_cannot_come_from_messages_or_sidebar(self):
        title = '<div class="chat-user-info">测试公司</div>'
        no_title = CHAT.replace('<div class="chat-header">测试公司</div>', '')
        for body in [no_title.replace('记录', title),
                     no_title.replace(INPUT, '<aside class="chat-sidebar">' + title + '</aside>' + INPUT),
                     CHAT.replace(INPUT, '<div class="message-list">其他记录</div>' + INPUT)]:
            self.page.set_content(body)
            self.assertFalse(self.chat.state()['matches'])
            self.assertFalse(self.chat.state()['reopen'])
            self.assertEqual(self.chat.write(False), 'WRONG_CHAT')

    def test_chat_navigation_and_guard_change_before_click(self):
        self.page.goto('https://offline-fixture.zhipin.com/web/geek/chat')
        self.page.set_content(CHAT.replace(INPUT, '<div contenteditable="true" id="chat-input"></div>'))
        self.assertEqual(self.chat.await_input(True), 'CHAT_READY')
        self.assertEqual(self.chat.write(False), 'FILLED')
        self.page.evaluate("document.querySelector('.chat-header').innerText = '另外一家公司'")
        self.assertEqual(self.chat.write(True), 'WRONG_CHAT')
        self.page.set_content('<title>安全验证</title>' + CHAT)
        self.assertEqual(self.chat.await_input(False), 'CAPTCHA_STOP')
        self.page.set_content('<p>还剩 0 次</p>' + CHAT)
        self.assertEqual(self.chat.await_input(False), 'QUOTA_OUT')
