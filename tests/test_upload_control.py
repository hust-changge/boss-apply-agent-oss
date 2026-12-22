"""Exercise chat-scoped image controls in an offline, disposable browser context."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.claude/skills/boss-zhipin-apply/scripts'))
import image_resume
import send_batch

PIXEL = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
PHOTO = '<div aria-label="发送图片"><input hidden type="file"></div>'
TYPED = '<input type="file" accept="image/png,image/jpeg">'


@unittest.skipUnless(sync_playwright, 'Optional Playwright dependency')
class UploadControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(channel='chrome', headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = data / 'run-fixture'
        self.folder.mkdir()
        saved = image_resume.store(data, 'sample.png', PIXEL)
        self.job = dict(href='/job_detail/fixture.html', guard='测试公司', greeting='模拟问候',
                        image_sha256=saved['digest'])
        self.page = self.browser.new_page(offline=True)
        self.addCleanup(self.page.close)
        self.page.route('**/*', lambda route: route.fulfill(body='<!doctype html>', content_type='text/html'))
        self.page.goto('https://offline-fixture.zhipin.com/web/geek/chat')
        self.chat = send_batch.ChatNavigator(self.job)
        self.chat.evaluate = self.page.evaluate
        self.enterContext(patch.object(image_resume, 'time'))

    def upload(self, controls, *, company='测试公司', text='模拟问候', outside=''):
        self.page.set_content(f'''<div class="chat-container">
            <div class="chat-header">{company}</div>
            <div class="chat-record">{text}</div>
            <textarea class="input-area"></textarea>{controls}</div>{outside}
            <script>
              window.uploads = [];
              document.onchange = e => {{
                const file = e.target.files[0];
                uploads.push([file.type, file.size]);
                document.querySelector('.chat-record').insertAdjacentHTML('beforeend',
                  '<div class="message-item item-myself"><div class="message-content"><img></div></div>');
              }};
            </script>''')
        result = image_resume.send_after_text(self.folder, self.job, self.chat.guard, self.chat.chat_js)
        return result, self.page.evaluate('window.uploads')

    def test_accept_or_explicit_photo_control_in_same_conversation(self):
        for control in (TYPED, PHOTO, '<input type="file" aria-label="发送图片" accept="">'):
            with self.subTest(control=control):
                self.assertEqual(self.upload(control, outside=PHOTO), ('confirmed', [['image/png', 68]]))

    def test_skip_ambiguous_generic_disabled_and_incompatible_inputs(self):
        for control in (PHOTO * 2, PHOTO + TYPED, '<input type="file">',
                        PHOTO.replace('发送图片', '发送文件'), PHOTO.replace('hidden', 'disabled'),
                        PHOTO.replace('<div ', '<div aria-disabled="true" '),
                        PHOTO.replace('hidden', 'accept="image/jpeg"'),
                        PHOTO.replace('hidden', 'accept=".pdf"')):
            with self.subTest(control=control):
                self.assertEqual(self.upload(control), ('skipped', []))

    def test_skip_other_recipient_missing_echo_or_unrelated_control(self):
        self.assertEqual(self.upload(PHOTO, company='另一家公司'), ('skipped', []))
        self.assertEqual(self.upload(PHOTO, text='无相应文字'), ('skipped', []))
        self.assertEqual(self.upload('', outside=PHOTO), ('skipped', []))
