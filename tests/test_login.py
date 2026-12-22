"""Offline checks for Chrome reconnection. No browser or recruitment account is used."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from workbench import server
import browser_cdp as cdp


class LoginProbeTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(directory) / 'main-tab.txt'
        self.state.write_text('closed')
        self.old = Mock(id='closed')
        self.enterContext(patch.object(cdp, '_main', self.old))
        self.enterContext(patch.object(cdp, '_state_file', return_value=self.state))
        self.online = self.enterContext(patch.object(cdp, 'endpoint_alive', return_value=True))
        self.pages = self.enterContext(patch.object(cdp, 'pages', return_value=[]))
        self.read = self.enterContext(patch.object(cdp.Tab, 'evaluate', autospec=True))
        self.enterContext(patch.object(cdp, 'launch', side_effect=AssertionError('Login check should not launch Chrome')))
        self.enterContext(patch.object(server.common, 'BACKEND', 'cdp'))
        self.workbench = object.__new__(server.Workbench)
        self.workbench.active_run = {'mode': 'live', 'phase': 'paused', 'counts': {'details': 106}}

    def test_stale_tab_is_replaced_and_task_stays_paused(self):
        self.pages.return_value = [
            {'id': 'irrelevant', 'url': 'https://example.org/?to=zhipin.com'},
            {'id': 'new', 'url': cdp.START_URL},
        ]
        self.read.return_value = json.dumps(dict(onBoss=True, active=True))
        self.workbench.check_login({})
        self.old.close.assert_called_once()
        self.assertTrue(self.workbench.session['connected'])
        self.assertEqual(self.workbench.active_run['phase'], 'paused')
        self.assertEqual(self.workbench.active_run['counts']['details'], 106)
        self.assertEqual(self.state.read_text(), 'new')
        self.assertEqual(cdp.main_tab().id, 'new')
        self.assertEqual(self.read.call_args.args[0].id, 'new')

    def test_disappearing_tab_does_not_hide_logged_in_tab(self):
        self.pages.return_value = [{'id': name, 'url': cdp.START_URL} for name in ('new', 'closed', 'other')]
        self.read.side_effect = [cdp.CDPError('gone'), '{"onBoss":true,"active":false}', '{"onBoss":true,"active":true}']
        self.workbench.check_login({})
        self.assertTrue(self.workbench.session['connected'])
        self.assertEqual(self.state.read_text(), 'other')

    def test_normal_job_title_and_redirect_query_are_not_challenges(self):
        self.pages.return_value = [
            {'id': 'job', 'url': 'https://www.zhipin.com/job_detail/example.html?from=/security-check',
             'title': '「安全验证工程师招聘」_示例公司招聘-BOSS直聘'},
        ]
        self.read.return_value = json.dumps(dict(onBoss=True, active=True))
        self.workbench.check_login({})
        self.assertTrue(self.workbench.session['connected'])
        self.assertEqual(self.state.read_text(), 'job')

    def test_overlay_on_another_tab_takes_priority_over_active_session(self):
        self.pages.return_value = [{'id': name, 'url': cdp.START_URL} for name in ('active', 'covered')]
        self.read.side_effect = [
            json.dumps(dict(onBoss=True, active=True)),
            json.dumps(dict(onBoss=True, active=True, challenge=True)),
        ]
        self.workbench.check_login({})
        self.assertIn('平台验证', self.workbench.session['detail'])
        self.assertFalse(self.workbench.session['connected'])
        self.assertIsNone(cdp._main)
        self.assertEqual(self.state.read_text(), 'closed')

    def test_loading_and_login_tabs_do_not_mask_active_tab(self):
        self.pages.return_value = [
            {'id': 'loading', 'url': cdp.START_URL, 'title': '请稍候'},
            {'id': 'login', 'url': cdp.START_URL},
            {'id': 'ok', 'url': cdp.START_URL},
        ]
        self.read.side_effect = [json.dumps(dict(onBoss=True, active=True, **flags))
                                 for flags in ({}, {'login': True}, {})]
        self.workbench.check_login({})
        self.assertTrue(self.workbench.session['connected'])
        self.assertEqual(self.state.read_text(), 'ok')

    def test_loading_page_is_not_a_verification_or_usable_session(self):
        self.pages.return_value = [{'id': 'loading', 'url': cdp.START_URL, 'title': '请稍候'}]
        self.read.return_value = json.dumps(dict(onBoss=True, active=True))
        status = cdp.inspect_login(server.LOGIN_JS)
        self.assertTrue(status['loading'])
        self.assertFalse(status.get('challenge'))
        self.assertFalse(status['active'])

    def test_offline_and_no_boss_have_different_messages(self):
        self.online.return_value = False
        self.workbench.check_login({})
        self.assertIn('连不上', self.workbench.session['detail'])
        self.online.return_value = True
        self.pages.return_value = [{'url': 'https://zhipin.com.example.org/', 'id': 'unrelated'}]
        self.workbench.check_login({})
        self.assertIn('没有找到', self.workbench.session['detail'])
        self.read.assert_not_called()

    def test_site_challenge_prevents_continuing(self):
        self.pages.return_value = [{'id': 'ok', 'url': cdp.START_URL},
                                   {'id': 'verification', 'url': cdp.START_URL, 'title': '安全验证'}]
        with self.assertRaisesRegex(server.RequestError, '平台验证'):
            self.workbench.active_run['auto'] = {'stage': 'select'}
            self.workbench.auto_resume({})
        self.assertEqual(self.workbench.active_run['phase'], 'paused')
        self.read.assert_not_called()

    def test_verification_path_blocks_resume_even_when_another_tab_is_logged_in(self):
        self.pages.return_value = [{'id': 'ok', 'url': cdp.START_URL},
                                   {'id': 'wait', 'url': 'https://www.zhipin.com/web/user/safe/verify-slider'}]
        self.workbench.active_run['manual'] = {'stage': 'select'}
        with self.assertRaisesRegex(server.RequestError, '平台验证'):
            self.workbench.auto_resume({})
        self.assertEqual(self.workbench.active_run['phase'], 'paused')
        self.read.assert_not_called()

    def test_browser_online_but_tab_unreadable(self):
        self.pages.return_value = [{'id': 'initializing', 'url': cdp.START_URL}]
        self.read.return_value = ''
        self.workbench.check_login({})
        self.assertIn('无法读取', self.workbench.session['detail'])
        self.assertFalse(self.workbench.session['connected'])


class ChatPageGuardTests(unittest.TestCase):
    def setUp(self):
        self.origin = dict(type='page', targetId='job', url='https://www.zhipin.com/job_detail/test.html',
                           title='「安全验证工程师招聘」_示例公司招聘-BOSS直聘')
        self.child = dict(type='page', targetId='fresh', openerId='job', url=cdp.START_URL)
        self.targets = [self.origin, dict(self.child, targetId='old', title='安全验证')]
        tab = Mock(id='job')
        tab.call.return_value = {'targetInfos': self.targets}
        self.enterContext(patch.object(cdp, 'main_tab', return_value=tab))
        self.new_tab = self.enterContext(patch.object(cdp, 'Tab', return_value=Mock(id='fresh')))
        self.windows = cdp.ChatWindows()

    def test_old_or_unrelated_popup_and_job_title_do_not_interrupt_chat(self):
        self.targets.append(dict(self.child, openerId='unrelated', title='安全验证'))
        self.assertEqual(self.windows.poll(), 'READY')
        self.new_tab.assert_not_called()

    def test_loading_then_login_waits_without_selecting_popup(self):
        self.targets.append(self.child)
        self.child.update(title='请稍候')
        self.assertEqual(self.windows.poll(), 'WAIT')
        self.child.update(title='', url='https://www.zhipin.com/web/user/login?from=chat')
        self.assertEqual(self.windows.poll(), 'LOGIN_REQUIRED')
        self.origin.update(title='安全验证')
        self.assertEqual(self.windows.poll(), 'CAPTCHA_STOP')
        self.new_tab.assert_not_called()

    def test_child_challenge_takes_priority_over_loading_origin(self):
        self.origin.update(title='请稍候')
        self.targets.append(dict(self.child, url='https://www.zhipin.com/web/passport/zp/verify.html'))
        self.assertEqual(self.windows.poll(), 'CAPTCHA_STOP')
        self.new_tab.assert_not_called()
