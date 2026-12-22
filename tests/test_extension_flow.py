"""Offline MV3 acceptance tests. Use Python Playwright with its bundled Chromium."""
import re
import time
import unittest
from pathlib import Path

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

EXT = Path(__file__).resolve().parents[1] / 'browser-extension'
CHAT = """<!doctype html><meta charset="utf-8"><div class="chat-container">
<div class="chat-header"><span class="company-name">青山科技</span></div>
<div class="chat-record">
<div class="message-item item-myself"><div class="message-content">您好，想了解后端岗位。</div></div>
<div class="message-item item-friend" data-time="1700000600"><div class="message-content">下周面试可以吗？</div></div>
</div><textarea>不应改变</textarea></div>"""


@unittest.skipUnless(sync_playwright, 'Optional Playwright dependency')
class PluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        if not Path(pw.chromium.executable_path).exists():
            raise unittest.SkipTest('Install Playwright Chromium to test the unpacked extension')
        cls.ctx = pw.chromium.launch_persistent_context(
            '', channel='chromium', offline=True, headless=True,
            args=[f'--disable-extensions-except={EXT}', f'--load-extension={EXT}'])
        cls.addClassCleanup(cls.ctx.close)
        worker = (cls.ctx.service_workers or [cls.ctx.wait_for_event('serviceworker', timeout=10000)])[0]
        cls.url = worker.url.rsplit('/', 1)[0] + '/dashboard.html'

    def setUp(self):
        self.page = self.ctx.new_page()
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.set_default_timeout(4000)
        self.page.goto(self.url)
        self.page.evaluate('chrome.storage.local.clear()')
        self.loc = self.page.locator

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_live_monitor_and_analytics_follow_the_same_run(self):
        now = int(time.time() * 1000)
        job = dict(company='示例科技', title='后端', href='/job_detail/example.html')
        sent = dict(job, verified=True, ts=now, loc='成都·高新区', query='Python', reply_source='manual',
                    replied_at='2026-01-01T10:00:00Z')
        other = dict(sent, company='测试公司', href='/job_detail/test.html', loc='武汉', replied_at=None)
        run = dict(id=f'run-{now}', mode='auto', status='running', stage='gap', updatedAt=now, activeAt=now,
                   gapUntil=now+60000, groups=['a','b','c'], groupsDone=['a'], searchMs=6000, searchSamples=1,
                   stats=dict(attempts=3, sent=2, unverified=1, jds=4), maxSend=10, shortlist=[job]*3,
                   results=[dict(job, result='SENT'), dict(job, result='SENT_UNVERIFIED')],
                   order=list(range(6)), cands=list(range(4)), log=[])
        self.page.evaluate('data => chrome.storage.local.set(data)', dict(
            settings=dict(queries=['Python'], cities=['成都']), run=run, ledger=[sent, other]))
        self.page.reload()
        expect(self.loc('#status-title')).to_contain_text('运行中')
        expect(self.loc('#gap-countdown')).to_be_visible()
        expect(self.loc('#search-remain')).to_contain_text('00:12')
        expect(self.loc('#quota-remain')).to_contain_text('7 条')
        self.loc('#monitor-filters [data-kind="uncertain"]').click()
        expect(self.loc('#results-table tbody tr')).to_have_count(1)
        self.loc('.records-link').click()
        expect(self.loc('#chart-funnel .hbar-value').first).to_have_text('6')
        self.loc('#chart-city [data-key="成都"]').click()
        expect(self.loc('#ledger-table tbody tr')).to_have_count(1)
        expect(self.loc('#ledger-table')).to_contain_text('示例科技')
        self.loc('#ledger-search').fill('后端')
        run.update(order=list(range(10)), status='paused', elapsedMs=42000, activeAt=None)
        self.page.evaluate('run => chrome.storage.local.set({run})', run)
        expect(self.loc('#chart-funnel .hbar-value').first).to_have_text('10')
        expect(self.loc('#ledger-search')).to_have_value('后端')
        expect(self.loc('#ledger-table tbody tr')).to_have_count(1)
        self.loc('.step[data-tab=monitor]').click()
        expect(self.loc('#status-title')).to_contain_text('已暂停')
        expect(self.loc('#run-elapsed')).to_have_text('00:42')
        expect(self.loc('#gap-countdown')).not_to_be_visible()
        expect(self.loc('#resume-run')).to_be_enabled()

    def test_automatic_recognition_filtered_export_and_manual_override(self):
        chat = self.ctx.new_page()
        self.addCleanup(chat.close)
        chat.route('**/*', lambda route: route.fulfill(body=CHAT, content_type='text/html'))
        chat.goto('https://www.zhipin.com/web/geek/chat')
        row = dict(href='/job_detail/example.html', ts=1700000000000, run_id='r1', title='后端',
                   greeting='您好，想了解后端岗位。', company='青山科技', loc='武汉', verified=True)
        rows = [row, dict(row, href='/job_detail/b.html', company='绿水科技', loc='杭州'),
                dict(row, href='/job_detail/c.html', company='待核验公司', verified=False)]
        self.page.evaluate('ledger => chrome.storage.local.set({ledger})', rows)
        self.loc('.records-link').click()
        expect(self.loc('#reply-summary')).to_contain_text('自动识别 0 条')
        auto = self.loc('#reply-auto')
        expect(auto).not_to_be_checked()
        auto.check()
        expect(self.loc('#reply-summary')).to_contain_text('自动识别 1 条')
        expect(self.loc('#reply-totals')).to_contain_text('50%')
        expect(self.loc('#chart-day .col')).to_have_accessible_name(re.compile(r'已发送 2 · 已回复 1 · 回复率 50%$'))
        self.assertIsNotNone(self.page.evaluate("chrome.alarms.get('check-replies')"))
        self.loc('#ledger-status').select_option('auto')
        expect(self.loc('#ledger-table tbody tr')).to_have_count(1)
        with self.page.expect_download() as saved:
            self.loc('#export-csv').click()
        csv = saved.value.path().read_text(encoding='utf-8-sig')
        self.assertIn('青山科技', csv)
        self.assertNotIn('绿水科技', csv)
        self.assertNotIn('下周面试', csv)
        self.loc('input.replied').uncheck()
        expect(self.loc('#reply-summary')).to_contain_text('自动识别 0 条')
        self.loc('#reply-check').click()
        expect(self.loc('#reply-check')).to_be_enabled()
        self.loc('#ledger-status').select_option('ignored')
        expect(self.loc('#ledger-table')).to_contain_text('青山科技')
        auto.uncheck()
        expect(auto).to_be_enabled()
        self.assertIsNone(self.page.evaluate("chrome.alarms.get('check-replies')"))
        self.assertNotIn('下周面试', str(self.page.evaluate('chrome.storage.local.get(null)')))
        self.assertEqual(chat.locator('textarea').input_value(), '不应改变')

    def test_new_message_in_open_chat_updates_without_another_manual_check(self):
        row = dict(href='/job_detail/example.html', ts=1700000000000, run_id='r1', title='后端',
                   greeting='您好，想了解后端岗位。', company='青山科技', verified=True)
        self.page.evaluate('ledger => chrome.storage.local.set({ledger})', [row])
        self.loc('.records-link').click()
        auto = self.loc('#reply-auto')
        auto.check()
        expect(auto).to_be_enabled()
        chat = self.ctx.new_page()
        self.addCleanup(chat.close)
        chat.route('**/*', lambda route: route.fulfill(body=CHAT.replace('item-friend', 'unknown'),
                                                       content_type='text/html'))
        chat.goto('https://www.zhipin.com/web/geek/chat')
        expect(self.loc('#reply-progress')).to_contain_text('检查了 1 个聊天页，新增 0 条回复')
        expect(self.loc('#reply-summary')).to_contain_text('自动识别 0 条')
        chat.locator('.chat-record').evaluate("""el => el.insertAdjacentHTML('beforeend',
          '<div class="message-item item-other"><div class="message-content">请问什么时候方便？</div></div>')""")
        expect(self.loc('#reply-summary')).to_contain_text('自动识别 1 条')
        auto.uncheck()
        expect(auto).to_be_enabled()
        self.assertNotIn('什么时候方便', str(self.page.evaluate('chrome.storage.local.get(null)')))

    def test_changed_ai_address_and_active_task_protect_key_and_image(self):
        png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
        image = dict(name='简历.png', mime='image/png', ext='png', width=1, height=1, size=70, data=png,
                     digest='abc', source='upload')
        ai = dict(enabled=True, base_url='https://api.deepseek.com', model='deepseek-chat', api_key='deepseek-key')
        job = dict(href='/job_detail/a.html', company='示例科技', title='后端', status='ready', selected=True,
                   greeting='已确认文案', confirmed='已确认文案')
        run = dict(id='run-1', mode='manual', status='paused', stage='', message='', created='', maxSend=20,
                   groups=[], groupsDone=[], pool={}, order=[], titleChecked={}, cands=[], details={}, processed={},
                   drops=[], shortlist=[job], queue=[job['href']], batchTotal=1, results=[], openCheckpoints={},
                   log=[], tabId=None, stats=dict(cards=0, jds=0, sent=0, unverified=0, attempts=0), imageDigest='abc')
        self.page.evaluate('data => chrome.storage.local.set(data)', dict(
            settings=dict(queries=['Python'], cities=['成都'], ai=ai, send=dict(attach_image=True)), resume='Python 后端开发经历',
            resumeImage=image, run=run))
        self.page.reload()
        self.loc('.step[data-tab=settings]').click()
        self.loc('#ai-section > summary').click()
        expect(self.loc('#ai-key')).to_have_attribute('placeholder', '已保存，留空沿用')
        self.loc('#ai-base').fill('https://open.bigmodel.cn/api/paas/v4')
        expect(self.loc('#ai-key')).to_have_attribute('placeholder', re.compile('已更换地址'))
        self.loc('#settings-form').evaluate('form => form.requestSubmit()')
        expect(self.loc('#save-result')).to_contain_text('API 地址已更换')
        saved = self.page.evaluate("chrome.storage.local.get('settings')")['settings']['ai']
        self.assertEqual(saved['base_url'], 'https://api.deepseek.com')

        expect(self.loc('#image-remove')).to_be_visible()
        self.loc('#image-remove').click()
        expect(self.loc('#image-result')).to_contain_text('投递任务进行中')
        self.assertEqual(self.page.evaluate("chrome.storage.local.get('resumeImage')")['resumeImage']['digest'], 'abc')
