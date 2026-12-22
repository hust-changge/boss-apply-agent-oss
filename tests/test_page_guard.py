"""Regression cases for the shared tab checks. All pages are local fixtures."""
import json
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from workbench import server
import collect
import page_guard

JOB = '/job_detail/test.html'
CASES = [
    ('「AI应用验证实习生招聘」_示例招聘-BOSS直聘', JOB, ''),
    ('安全验证工程师', JOB, ''),
    ('验证工程师 - BOSS直聘', JOB, ''),
    ('请稍候科技招聘', JOB, ''),
    ('消息', '/web/geek/chat?next=/web/passport/zp/verify.html', ''),
    ('', '/web/geek/job#x=/security-check', ''),
    ('', '/web/passport/zp/verify.html', 'verification'),
    ('', '/web/user/safe/verify-slider', 'verification'),
    ('', '/web/passport/zp/security', 'verification'),
    ('', '/security-check', 'verification'),
    ('BOSS直聘 - 安全验证', JOB, 'verification'),
    ('请完成安全验证', JOB, 'verification'),
    ('访问验证 - BOSS直聘', JOB, 'verification'),
    ('请稍候…', JOB, 'loading'),
    ('登录 - BOSS直聘', JOB, 'login'),
    ('', '/web/user/login?from=geek', 'login'),
    ('请稍候', '/web/passport/zp/verify.html', 'verification'),
]


class PageGuardTests(unittest.TestCase):
    def test_title_and_path(self):
        for title, url, expected in CASES:
            with self.subTest(title=title, path=url):
                self.assertEqual(page_guard.status(title, urlsplit(url).path), expected)
                self.assertEqual(server.common.is_blocked(title), page_guard.status(title) == 'verification')
                self.assertEqual(server.fetch_jd.needs_verification({'title': title, 'path': url}),
                                 expected == 'verification')


@unittest.skipUnless(sync_playwright, 'Optional Playwright dependency')
class PageGuardBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(channel='chrome', headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        page = self.page = self.browser.new_page(offline=True)
        self.addCleanup(page.close)
        page.route('**/*', lambda route: route.fulfill(body='<body></body>', content_type='text/html'))
        page.goto('https://www.zhipin.com' + JOB)
        page.set_content('<a href="/resume">简历</a><a href="/chat">消息</a>'
                         '<div class="job-sec-text">负责安全验证组件，请完成安全验证测试。</div>')

    def test_same_rules_in_tab_metadata_and_page(self):
        for title, url, expected in CASES:
            with self.subTest(title=title, path=url):
                self.page.evaluate('([t,u]) => {document.title=t; history.replaceState(null, "", u)}', [title, url])
                self.assertEqual(self.page.evaluate(page_guard.STATUS_JS), expected)
                login = json.loads(self.page.evaluate(server.LOGIN_JS))
                self.assertEqual(login['challenge'], expected == 'verification')
                self.assertEqual(login['active'], not expected)
                result = json.loads(self.page.evaluate(server.fetch_jd.DETAIL_JS))
                self.assertEqual(result.get('guard', ''), expected)
                if not expected:
                    self.assertIn('安全验证组件', result['jd'])

    def test_visible_challenge_wins_over_login_and_underlying_jd(self):
        self.page.evaluate("""() => {
          document.title = '「安全验证工程师招聘」_测试公司招聘-BOSS直聘';
          document.body.insertAdjacentHTML('beforeend',
            '<div style="display:none"><div class="geetest_panel_box">滑块</div></div>' +
            '<div role="dialog"><h2>安全验证工程师</h2></div>');
        }""")
        self.assertEqual(self.page.evaluate(page_guard.STATUS_JS), '')
        self.page.evaluate("""() => {
          document.body.insertAdjacentHTML('beforeend', '<div class="login-dialog">账号登录</div>');
        }""")
        self.assertEqual(self.page.evaluate(page_guard.STATUS_JS), 'login')
        self.page.locator('.geetest_panel_box').evaluate("el => el.parentElement.style.display='block'")
        card = dict(href=JOB, title='安全验证工程师', company='测试公司')
        for script in (server.fetch_jd.DETAIL_JS, collect.CARDS_JS, collect.panel_script(card, True),
                       server.boss_filters.FETCH_JS):
            self.assertEqual(json.loads(self.page.evaluate(script)), {'guard': 'verification'})
        self.assertTrue(json.loads(self.page.evaluate(server.LOGIN_JS))['challenge'])
        self.page.locator('.geetest_panel_box, .login-dialog').evaluate_all('els => els.forEach(el => el.remove())')
        self.page.locator('h2').evaluate("el => el.textContent = '安全验证'")
        self.assertEqual(self.page.evaluate(page_guard.STATUS_JS), 'verification')
