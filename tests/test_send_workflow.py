"""Offline send-path checks. Never touches the browser profile or a real account."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'boss-zhipin-apply' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import browser_cdp as cdp
import image_resume
import send_batch as send

JOB = dict(href='/job_detail/a.html', company='测试公司', title='示例', loc='模拟', guard='测试公司', greeting='模拟文案')


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sent = self.root / 'sent.json'
        self.log = self.root / 'sent.log'
        self.stop = self.root / '.pause'
        self.enterContext(redirect_stdout(io.StringIO()))
        self.history = self.enterContext(patch.object(send, 'all_sent_hrefs', return_value=set()))
        self.companies = self.enterContext(patch.object(send, 'ledger_companies', return_value=set()))
        self.probe = self.enterContext(patch.object(send, 'probe', return_value=(True, 'ok')))
        self.enterContext(patch.object(send, 'activate'))
        # Use real sleeps for short filesystem retries, skip simulated browser delays.
        self.clock = self.enterContext(patch.object(send, 'time', wraps=time))
        self.clock.sleep.side_effect = lambda delay: time.sleep(delay) if delay < 0.5 else None
        self.enterContext(patch.object(send.subprocess, 'run', return_value=SimpleNamespace(returncode=0)))
        self.enterContext(patch.object(send, 'nav', side_effect=AssertionError('no browser access')))
        self.open = self.enterContext(patch.object(send.ChatNavigator, 'open', return_value='CHAT_READY'))
        self.state = self.enterContext(patch.object(send.ChatNavigator, 'state',
                                                    return_value={'matches': True, 'hasGreeting': True}))
        self.write = self.enterContext(patch.object(send.ChatNavigator, 'write', side_effect=self.draft_and_click))

    def draft_and_click(self, click):
        if not click:
            return 'FILLED'
        self.assertFalse(self.entries()[-1]['verified'])
        return 'CLICKED'

    def entries(self):
        return json.loads(self.sent.read_text(encoding='utf-8'))

    def batch(self, *jobs, cap=3, one_company=False):
        (self.root / 'greet.json').write_text(json.dumps(jobs or [JOB]), encoding='utf-8')
        args = SimpleNamespace(status=False, send=True, stop_file=self.stop, gap_min=0, gap_max=0, limit=5)
        send.run_batch(args, {'send': {'max_per_run': cap}, 'one_job_per_company_per_round': one_company}, self.root)
        return self.log.read_text(encoding='utf-8')

    def test_checkpoint_create_replace_and_cleanup_on_windows(self):
        send.save_sent(self.sent, [JOB])
        send.save_sent(self.sent, [dict(JOB, verified=True)])
        self.assertTrue(self.entries()[0]['verified'])
        with patch.object(send.os, 'replace', side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                send.save_sent(self.sent, [])
        self.assertTrue(self.entries()[0]['verified'])
        self.assertEqual(list(self.root.glob('.sent-*')), [])

    def test_transient_windows_file_lock_retries_only_the_rename(self):
        replace = os.replace
        def flaky(src, dest):
            if rename.call_count in (1, 3):
                err = PermissionError()
                err.winerror = 5 if rename.call_count == 1 else 32
                raise err
            return replace(src, dest)
        with patch.object(send.os, 'replace', side_effect=flaky) as rename:
            self.batch()
        self.assertTrue(self.entries()[0]['verified'])
        self.assertEqual(self.write.call_count, 2)
        self.assertEqual(self.open.call_count, 1)

    def test_permanent_windows_lock_blocks_click(self):
        err = PermissionError()
        err.winerror = 5
        self.clock.sleep.side_effect = None
        with patch.object(send.os, 'replace', side_effect=err) as rename, self.assertRaises(PermissionError):
            self.batch()
        self.assertEqual(rename.call_count, 6)
        self.write.assert_called_once_with(False)
        self.assertEqual(list(self.root.glob('.sent-*')), [])

    def test_verify_and_dedupe_across_pages_with_total_cap(self):
        self.batch(JOB, JOB)
        second = dict(JOB, href='/job_detail/b.html')
        self.batch(JOB, second, cap=2)
        self.batch(dict(JOB, href='/job_detail/c.html'), cap=2)
        self.assertEqual([e['href'] for e in self.entries()], [JOB['href'], second['href']])
        self.assertTrue(all(e['verified'] for e in self.entries()))
        self.assertEqual(self.open.call_count, 2)
        self.assertEqual(self.probe.call_count, 2)

    def test_zero_gap_skips_waits_within_and_across_batches_but_still_verifies(self):
        second = dict(JOB, href='/job_detail/b.html')
        third = dict(JOB, href='/job_detail/c.html')
        with patch.object(send.random, 'uniform') as delay, patch.object(send, 'gap_remaining') as previous, \
                redirect_stdout(io.StringIO()) as output:
            self.batch(JOB, second)
            log = self.batch(second, third)
        delay.assert_not_called()
        previous.assert_not_called()
        self.assertNotIn('"stage": "gap"', output.getvalue())
        self.assertNotIn('秒后处理下一条', log)
        self.assertEqual(self.state.call_count, 3)
        self.assertTrue(all(r['verified'] for r in self.entries()))
        self.assertEqual([r['href'] for r in self.entries()], [j['href'] for j in (JOB, second, third)])

    def test_zero_gap_honours_pause_before_next_item(self):
        stop = self.root / '.pause'
        jobs = [JOB, dict(JOB, href='/job_detail/b.html')]
        (self.root / 'greet.json').write_text(json.dumps(jobs), encoding='utf-8')
        args = SimpleNamespace(status=False, send=True, stop_file=stop, gap_min=0, gap_max=0, limit=2)
        def echo_and_pause():
            stop.touch()
            return {'matches': True, 'hasGreeting': True}
        self.state.side_effect = echo_and_pause
        send.run_batch(args, {'send': {'max_per_run': 2}}, self.root)
        self.open.assert_called_once()
        self.assertEqual(len(self.entries()), 1)
        self.assertIn('STOP (USER_PAUSE', self.log.read_text(encoding='utf-8'))

    def test_custom_gap_still_waits_between_jobs(self):
        jobs = [JOB, dict(JOB, href='/job_detail/b.html')]
        (self.root / 'greet.json').write_text(json.dumps(jobs), encoding='utf-8')
        args = SimpleNamespace(status=False, send=True, stop_file=None, gap_min=0, gap_max=5, limit=2)
        with patch.object(send.random, 'uniform', return_value=3) as delay, redirect_stdout(io.StringIO()) as output:
            send.run_batch(args, {'send': {'max_per_run': 2}}, self.root)
        delay.assert_called_once_with(0, 5)
        self.assertEqual(output.getvalue().count('"stage": "gap"'), 1)
        self.assertEqual(sum(c.args == (1.0,) for c in self.clock.sleep.call_args_list), 3)

    def test_pause_after_open_never_drafts_and_preserves_continue_checkpoint(self):
        def opened(continuing, record_open):
            self.assertFalse(continuing)
            record_open(JOB['href'])
            self.stop.touch()
            return 'CHAT_READY'
        self.open.side_effect = opened
        self.assertIn('STOP (USER_PAUSE', self.batch())
        self.assertNotIn('JOB_RESULT', self.log.read_text(encoding='utf-8'))
        self.write.assert_not_called()
        self.stop.unlink()
        self.open.side_effect = None
        self.batch()
        self.assertTrue(self.open.call_args.args[0])
        self.assertTrue(self.entries()[0]['verified'])

    def test_pause_after_draft_never_clicks_and_does_not_record_a_failure(self):
        def draft(click):
            self.assertFalse(click)
            self.stop.touch()
            return 'FILLED'
        self.write.side_effect = draft
        log = self.batch()
        self.assertIn('STOP (USER_PAUSE', log)
        self.assertNotIn('JOB_RESULT', log)
        self.assertFalse(self.sent.exists())
        self.write.assert_called_once_with(False)

    def test_pause_during_pre_click_save_retracts_only_provisional_receipt(self):
        save = send.save_sent
        def interrupt(path, rows):
            save(path, rows)
            self.stop.touch()
        with patch.object(send, 'save_sent', side_effect=interrupt):
            self.assertIn('STOP (USER_PAUSE', self.batch())
        self.assertEqual(self.entries(), [])
        self.write.assert_called_once_with(False)
        self.stop.unlink()
        self.batch()
        self.assertTrue(self.entries()[0]['verified'])

    def test_pause_after_send_confirms_text_skips_image_and_never_resends(self):
        def send_and_pause(click):
            if click:
                self.stop.touch()
            return self.draft_and_click(click)
        self.write.side_effect = send_and_pause
        job = dict(JOB, image_sha256='fixture')
        with patch.object(image_resume, 'send_after_text') as image:
            log = self.batch(job)
            self.assertLess(log.index('JOB_RESULT /job_detail/a.html SENT'), log.index('STOP (USER_PAUSE'))
            self.assertTrue(self.entries()[0]['verified'])
            self.assertEqual(self.entries()[0]['image_status'], 'skipped')
            self.stop.unlink()
            self.batch(job)
            image.assert_not_called()
        self.state.assert_called_once()
        self.assertEqual(self.write.call_count, 2)

    def test_pause_during_image_read_prevents_upload(self):
        def read_image(data):
            self.stop.touch()
            return {'digest': 'fixture'}, 'image/png', 'AA=='
        with patch.object(image_resume, '_read', side_effect=read_image), \
                patch.object(send.ChatNavigator, 'evaluate') as evaluate:
            self.assertIn('STOP (USER_PAUSE', self.batch(dict(JOB, image_sha256='fixture')))
        evaluate.assert_not_called()
        self.assertEqual(self.entries()[0]['image_status'], 'skipped')

    def test_pause_after_image_dispatch_only_polls_its_echo(self):
        def evaluate(script):
            if 'dispatchEvent' in script:
                self.stop.touch()
                return 'UPLOADED:0'
            return 'VISIBLE'
        with patch.object(image_resume, '_read', return_value=({'digest': 'fixture'}, 'image/png', 'AA==')), \
                patch.object(image_resume, 'time'), \
                patch.object(send.ChatNavigator, 'evaluate', side_effect=evaluate) as requests:
            self.assertIn('STOP (USER_PAUSE', self.batch(dict(JOB, image_sha256='fixture')))
        self.assertEqual(self.entries()[0]['image_status'], 'confirmed')
        self.assertEqual(requests.call_count, 4)
        self.assertEqual(sum('dispatchEvent' in c.args[0] for c in requests.call_args_list), 1)

    def test_cross_run_history_wins_before_contact_and_before_click(self):
        self.history.return_value.add(JOB['href'])
        self.companies.return_value.add('历史公司')
        other = dict(JOB, company='历史公司', href='/job_detail/b.html')
        self.assertEqual(self.batch(dict(JOB, href=JOB['href'] + '?lid=test'), other).count('JOB_RESULT'), 2)
        self.open.assert_not_called()
        self.probe.assert_not_called()
        def draft(click):
            self.assertFalse(click)
            self.companies.return_value.add(JOB['company'])
            return 'FILLED'
        self.write.side_effect = draft
        log = self.batch(dict(JOB, href='/job_detail/c.html'))
        self.assertIn('JOB_RESULT /job_detail/c.html SKIP_ALREADY_CONTACTED', log)
        self.assertFalse(self.sent.exists())

    def test_new_history_and_same_company_in_batch_never_get_a_second_click(self):
        def draft(click):
            if not click:
                self.history.return_value.add(JOB['href'])
            return 'FILLED'
        self.write.side_effect = draft
        self.assertIn('SKIP_ALREADY_CONTACTED', self.batch())
        self.write.assert_called_once_with(False)
        self.write.side_effect = self.draft_and_click
        self.batch(dict(JOB, href='/job_detail/b.html'), dict(JOB, href='/job_detail/c.html'), one_company=True)
        self.assertEqual([row['href'] for row in self.entries()], ['/job_detail/b.html'])
        self.assertEqual(self.open.call_count, 2)

    def test_previous_batch_minimum_gap_can_be_interrupted_before_opening_browser(self):
        rows = [dict(JOB, verified=False, sent_at='2026-01-01 00:00:00'), dict(JOB, href='/job_detail/c.html', existing=True)]
        send.save_sent(self.sent, rows)
        stop = self.root / '.pause'
        (self.root / 'greet.json').write_text(json.dumps([dict(JOB, href='/job_detail/b.html')]), encoding='utf-8')
        args = SimpleNamespace(status=False, send=True, stop_file=stop, gap_min=10, gap_max=15, limit=2)
        with patch.object(send.time, 'time', return_value=100), patch.object(send.time, 'mktime', return_value=95):
            self.assertEqual(send.gap_remaining(rows, 10), 6)
            send.time.sleep.side_effect = lambda _: stop.touch()
            send.run_batch(args, {'send': {'max_per_run': 3}}, self.root)
        self.assertIn('STOP (USER_PAUSE', self.log.read_text(encoding='utf-8'))
        self.probe.assert_not_called()
        self.open.assert_not_called()

    def test_unverified_click_never_repeated_or_followed_by_image(self):
        image = SimpleNamespace(send_after_text=Mock())
        with patch.dict(sys.modules, image_resume=image):
            self.state.return_value = {'matches': True, 'hasGreeting': False}
            job = dict(JOB, image_sha256='fixture')
            self.assertIn('SENT_UNVERIFIED', self.batch(job))
            self.batch(job)
        self.assertEqual(self.write.call_count, 2)
        image.send_after_text.assert_not_called()
        self.assertFalse(self.entries()[0]['verified'])

    def test_skip_preexisting_message_and_draft_changed(self):
        self.write.side_effect = ['ALREADY_PRESENT', 'FILLED', 'DRAFT_CHANGED']
        jobs = [JOB, dict(JOB, href='/job_detail/draft.html')]
        log = self.batch(*jobs)
        self.assertIn('JOB_RESULT /job_detail/draft.html NOT_SENT_DRAFT_CHANGED', log)
        self.assertTrue(self.entries()[0]['existing'])
        self.assertEqual(len(self.entries()), 1)
        self.batch(*jobs)
        self.assertEqual(self.open.call_count, 2)

    def test_skip_previous_chat_except_job_specific_checkpoint(self):
        self.log.write_text('[00:00:00] OPEN_CHECKPOINT /job_detail/a.html\n', encoding='utf-8')
        self.open.side_effect = ['CAPTCHA_STOP', 'CHAT_READY', 'SKIP_ALREADY_CONTACTED']
        self.assertIn('STOP (CAPTCHA_STOP)', self.batch())
        self.batch(JOB, dict(JOB, href='/job_detail/b.html'))
        self.assertEqual([c.args[0] for c in self.open.call_args_list], [True, True, False])
        self.assertEqual(len(self.entries()), 1)

    def test_lightweight_or_changed_entry_reopens_once_only_with_checkpoint(self):
        attempts = []

        def simulate(navigator, continuing, record_open):
            attempts.append(continuing)
            if continuing:
                return 'CHAT_READY'
            if navigator.href != '/job_detail/no-checkpoint.html':
                record_open(navigator.href)
            return 'REOPEN_LIGHT' if navigator.href == JOB['href'] else 'REOPEN_CHANGED'

        with patch.object(send.ChatNavigator, 'open', simulate):
            other = dict(JOB, href='/job_detail/b.html')
            log = self.batch(JOB, other, dict(JOB, href='/job_detail/no-checkpoint.html'))
            self.assertEqual(attempts, [False, True, False, True, False])
        self.assertIn('简化聊天框', log)
        self.assertIn('沟通入口已切换', log)
        self.assertEqual([e['href'] for e in self.entries()], [JOB['href'], other['href']])
        self.assertEqual(self.write.call_count, 4)

    def test_quota_and_verification_stop_immediately(self):
        self.write.side_effect = ['QUOTA_OUT', 'FILLED', 'CLICKED']
        self.assertIn('STOP (QUOTA_OUT)', self.batch())
        self.state.return_value = {'blocked': True}
        log = self.batch(JOB, dict(JOB, href='/job_detail/b.html'))
        self.assertIn('STOP (SENT_UNVERIFIED (发送后出现验证))', log)
        self.assertFalse(self.entries()[0]['verified'])
        self.assertEqual(self.open.call_count, 2)

    def test_interrupted_before_first_contact_cancels_only_unused_checkpoint(self):
        def blocked_before_click(continuing, record_open):
            self.assertFalse(continuing)
            record_open(JOB['href'])()
            return 'LOGIN_REQUIRED'
        self.open.side_effect = blocked_before_click
        self.assertIn('STOP (LOGIN_REQUIRED)', self.batch())
        self.write.assert_not_called()
        self.open.side_effect = None
        self.batch()
        self.assertFalse(self.open.call_args.args[0])
        self.assertTrue(self.entries()[0]['verified'])

    def test_interruption_before_send_click_is_resumable(self):
        self.write.side_effect = ['FILLED', 'LOGIN_REQUIRED', 'PAGE_TIMEOUT', 'FILLED', 'CLICKED']
        self.assertIn('STOP (LOGIN_REQUIRED)', self.batch())
        self.assertEqual(self.entries(), [])
        self.assertIn('STOP (PAGE_TIMEOUT)', self.batch())
        self.batch()
        self.assertEqual(self.open.call_count, 3)
        self.assertTrue(self.entries()[0]['verified'])

    def test_interruption_after_send_click_is_never_retried(self):
        for i, stop in enumerate(('LOGIN_REQUIRED', 'PAGE_TIMEOUT')):
            job = dict(JOB, href=f'/job_detail/echo{i}.html', image_sha256='fixture')
            self.state.return_value = dict(pageStop=stop, matches=True, hasGreeting=True)
            with patch.object(image_resume, 'send_after_text') as image:
                self.assertIn(f'STOP (SENT_UNVERIFIED ({stop}))', self.batch(job, JOB))
                self.batch(job)
                image.assert_not_called()
            self.assertFalse(self.entries()[-1]['verified'])
        self.assertEqual(self.open.call_count, 2)
        self.assertEqual(self.write.call_count, 4)

    def test_image_guard_stops_before_upload_or_during_echo_without_replay(self):
        for i, replies in enumerate([['PAGE_TIMEOUT'], ['UPLOADED:0', 'LOGIN_REQUIRED']]):
            job = dict(JOB, href=f'/job_detail/img{i}.html', image_sha256='fixture')
            with patch.object(image_resume, '_read', return_value=({'digest':'fixture'}, 'image/png', 'AA==')), \
                    patch.object(image_resume, 'time'), \
                    patch.object(send.ChatNavigator, 'chat_js', side_effect=replies) as chat:
                self.assertIn(f'STOP ({replies[-1]})', self.batch(job, JOB))
                self.batch(job)
                self.assertEqual(chat.call_count, len(replies))
                self.assertEqual(sum('dispatchEvent' in c.args[0] for c in chat.call_args_list), 1)
            self.assertTrue(self.entries()[-1]['verified'])
            self.assertEqual(self.entries()[-1]['image_status'], 'uncertain')
        self.assertEqual(self.open.call_count, 2)

    def test_image_only_after_verified_text(self):
        class VerificationRequired(Exception):
            pass
        def callback(directory, item, guard, chat_js):
            self.assertTrue(self.entries()[-1]['verified'])
            self.assertEqual(directory, self.root)
            self.assertEqual(json.loads(guard), item['guard'])
            self.assertTrue(callable(chat_js))
            return 'confirmed'
        image = SimpleNamespace(VerificationRequired=VerificationRequired, send_after_text=Mock(side_effect=callback))
        with patch.dict(sys.modules, image_resume=image):
            self.batch(dict(JOB, image_sha256='fixture'))
            self.assertEqual(self.entries()[0]['image_status'], 'confirmed')
            image.send_after_text.side_effect = VerificationRequired()
            another = dict(JOB, image_sha256='fixture', href='/job_detail/b.html')
            self.assertIn('STOP (CAPTCHA_STOP)', self.batch(another))
            self.assertEqual(self.entries()[-1]['image_status'], 'uncertain')
            self.assertTrue(self.entries()[-1]['verified'])
            self.batch(another)
            self.assertEqual(image.send_after_text.call_count, 2)


class ChatWaitTests(unittest.TestCase):
    def setUp(self):
        self.chat = send.ChatNavigator(JOB)
        self.clock = self.enterContext(patch.object(send, 'time'))
        self.elapsed = 0
        self.clock.monotonic.side_effect = lambda: self.elapsed
        self.clock.sleep.side_effect = self.advance
        self.chat.chat_js = Mock()
        self.chat.state = Mock()

    def advance(self, seconds):
        self.elapsed += seconds

    def test_guard_only_rechecks_explicit_loading_before_an_action(self):
        evaluate = Mock(side_effect=['loading', 'loading', 'CLICKED'])
        self.assertEqual(send.guarded_js(evaluate, 'return "CLICKED";'), 'CLICKED')
        self.assertEqual(self.elapsed, 1)
        lost = Mock(return_value='')
        self.assertEqual(send.guarded_js(lost, 'return "CLICKED";'), '')
        lost.assert_called_once()

    def test_pause_during_loading_blocks_replayed_mutation(self):
        evaluate = Mock(side_effect=['loading', 'CLICKED'])
        self.assertEqual(send.guarded_js(evaluate, 'return "CLICKED";', lambda: self.elapsed > 0), 'USER_PAUSE')
        evaluate.assert_called_once()

    def test_pause_at_first_contact_prevents_click_and_cancels_checkpoint(self):
        cancel = Mock()
        def checkpoint(href):
            self.chat.stopped = lambda: True
            return cancel
        self.chat.chat_js.return_value = 'OPEN_READY'
        with patch.object(send, 'BACKEND', 'safari'), patch.object(send, 'js', return_value=JOB['href']), \
                patch.object(send, 'nav', return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(self.chat.open(False, checkpoint), 'USER_PAUSE')
        self.chat.chat_js.assert_called_once()
        cancel.assert_called_once()

    def test_pause_before_confirmation_leaves_dialog_untouched(self):
        def observe():
            self.chat.stopped = lambda: True
            return dict(confirm=True, dialog=True)
        self.chat.state.side_effect = observe
        self.assertEqual(self.chat.await_input(False), 'USER_PAUSE')
        self.chat.chat_js.assert_not_called()

    def test_login_or_stalled_popup_stops_before_drafting(self):
        self.chat.poll = Mock(return_value='LOGIN_REQUIRED')
        self.assertEqual(self.chat.await_input(False), 'LOGIN_REQUIRED')
        self.chat.poll.return_value = 'WAIT'
        self.assertEqual(self.chat.await_input(False), 'PAGE_TIMEOUT')
        self.assertEqual(self.elapsed, 30)
        self.chat.state.assert_not_called()

    def test_guard_intercepts_between_button_probe_and_first_contact(self):
        cancel = Mock()
        self.chat.chat_js.side_effect = ['OPEN_READY', 'LOGIN_REQUIRED']
        with patch.object(send, 'BACKEND', 'safari'), patch.object(send, 'js', return_value=JOB['href']), \
                patch.object(send, 'nav', return_value=SimpleNamespace(returncode=0)):
            self.assertEqual(self.chat.open(False, Mock(return_value=cancel)), 'LOGIN_REQUIRED')
        cancel.assert_called_once()
        self.chat.state.assert_not_called()

    def test_reopen_after_stable_signal_instead_of_full_timeout(self):
        for signal in ('changed', 'light'):
            self.elapsed = 0
            self.chat.state.return_value = dict(atJob=True, reopen=signal)
            self.assertEqual(self.chat.await_input(False), 'REOPEN_' + signal.upper())
            self.assertEqual(self.elapsed, 3)

    def test_loading_resets_signal_and_uses_fresh_inline_chat(self):
        changing = dict(atJob=True, reopen='changed')
        self.chat.state.side_effect = [changing] * 5 + [{}] + [changing] * 4 + [
            dict(atJob=True, ready=True, matches=True)]
        self.assertEqual(self.chat.await_input(False), 'CHAT_READY')
        self.assertEqual(self.elapsed, 5)

    def test_no_shortcut_on_retry_or_for_unknown_page(self):
        self.chat.state.return_value = dict(atJob=True, reopen='changed')
        self.assertEqual(self.chat.await_input(True), 'FAIL_NO_INPUT')
        self.assertEqual(self.elapsed, 30)
        self.chat.state.return_value = dict(atJob=True, dialog=True)
        self.assertEqual(self.chat.await_input(False), 'SKIP_GUARD_CHAT')
        self.chat.chat_js.assert_not_called()

    def test_never_use_stale_chat_beneath_confirmation(self):
        dialog = dict(atJob=True, dialog=True, confirm=True)
        ready = dict(atJob=True, ready=True, matches=True, hasInput=True)
        self.chat.state.side_effect = [dialog, dialog, ready, dict(ready, atJob=False)]
        self.assertEqual(self.chat.await_input(False), 'CHAT_READY')
        self.chat.chat_js.assert_called_once()
        self.assertEqual(self.chat.state.call_count, 4)

    def test_verification_quota_and_wrong_recipient_have_priority(self):
        for stop, expected in [('blocked', 'CAPTCHA_STOP'), ('outOfQuota', 'QUOTA_OUT')]:
            self.chat.state.side_effect = [dict(reopen='light')] * 6 + [{stop: True, 'reopen': 'light'}]
            self.assertEqual(self.chat.await_input(False), expected)
        self.chat.state.side_effect = [dict(ready=True, matches=False)] + [dict(reopen='changed')] * 59
        self.assertEqual(self.chat.await_input(False), 'SKIP_GUARD_CHAT')
        self.chat.chat_js.assert_not_called()



class TargetTests(unittest.TestCase):
    def setUp(self):
        self.origin = Mock(id='job')
        self.popup = Mock(id='fresh')
        self.enterContext(patch.object(cdp, 'main_tab', return_value=self.origin))
        self.new_tab = self.enterContext(patch.object(cdp, 'Tab', return_value=self.popup))
        self.old = dict(targetId='old', openerId='job', url='https://www.zhipin.com/web/geek/chat', type='page')
        self.targets = [self.old]
        self.origin.call.return_value = {'targetInfos': self.targets}
        self.windows = cdp.ChatWindows()

    def test_follows_only_the_new_child_and_never_replays_click(self):
        self.targets.append(dict(self.old, targetId='other', openerId='someone-else'))
        self.assertEqual(self.windows.poll(), 'READY')
        self.new_tab.assert_not_called()
        self.targets.append(dict(self.old, targetId='fresh'))
        self.assertEqual(self.windows.poll(), 'READY')
        self.new_tab.assert_called_once_with('fresh')
        self.windows.evaluate('test')
        self.popup.evaluate.assert_called_once_with('test', retry=False)
        self.windows.close(verified=False)
        self.assertNotIn('Page.close', [c.args[0] for c in self.popup.call.call_args_list])

    def test_block_ambiguous_foreign_or_verification_targets(self):
        self.targets.append(dict(self.old, targetId='foreign', url='https://zhipin.com.example.com/chat'))
        self.assertEqual(self.windows.poll(), 'SKIP_GUARD_CHAT')
        self.targets[-1] = dict(self.old, targetId='fresh')
        self.targets.append(dict(self.old, targetId='another'))
        self.assertEqual(self.windows.poll(), 'SKIP_GUARD_CHAT')
        self.targets[-1]['url'] = 'https://www.zhipin.com/web/user/safe/verify-slider'
        self.assertEqual(self.windows.poll(), 'CAPTCHA_STOP')
        self.new_tab.assert_not_called()


class NoReplayTests(unittest.TestCase):
    def test_broken_socket_cannot_replay_click(self):
        tab = cdp.Tab('fake')
        socket = Mock()
        tab.ws = socket
        socket.recv.side_effect = OSError('lost reply')
        with patch.object(tab, '_connect', side_effect=AssertionError('must not reconnect')):
            with self.assertRaises(OSError):
                tab.evaluate('test', retry=False)
        socket.send.assert_called_once()
