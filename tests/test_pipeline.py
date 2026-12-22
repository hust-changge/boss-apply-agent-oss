"""Concurrent live path with no browser, external model, or real contact."""
import json
import threading
import time
import unittest
from unittest.mock import patch

from workbench import server, jd_reader
from workbench.pipeline import Pipeline
if __package__:
    from . import test_workbench as fixtures
else:
    import test_workbench as fixtures


def detail(card, **changes):
    return dict(href=card['href'], jd='实习生负责 Python 开发和接口测试', size='100-200人',
                source='detail') | changes


class PipelineTests(unittest.TestCase):
    sender_id = 'fixture-target'

    def setUp(self):
        f = self.fixture = fixtures.WorkbenchTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.app = f.app
        self.enterContext(patch.object(server, 'notify'))
        self.enterContext(patch.object(server, 'keep_awake'))
        self.enterContext(patch.object(self.app, 'forward_script', side_effect=self.script))
        self.model = self.enterContext(patch.object(server.greeting_llm, 'chat', return_value=fixtures.ANSWER))
        self.read_job = lambda index, card, stop: detail(card)
        self.sending = lambda: None
        self.outcomes = None
        self.sent, self.reads = [], []
        self.closed = False
        self.serial = threading.Lock()

    def prepare(self, total=5, saved=0, cap=5, **kwargs):
        self.current, _ = self.fixture.incremental(total=total, saved=saved)
        self.current['settings'] = dict(gapMin=0, gapMax=0, **kwargs)
        self.current['auto']['settings']['max_send'] = cap
        self.directory = self.fixture.data / self.current['id']

    def factory(self, count, directory, config):
        self.assertEqual(directory, self.directory)
        self.width, self.closed = count, False
        return self

    def close(self):
        self.closed = True
        self.assertFalse(self.serial.locked())

    def read(self, index, card, stopped):
        self.assertLess(index, self.width)
        self.assertFalse(self.closed)
        self.reads.append(card['company'])
        return self.read_job(index, card, stopped)

    def script(self, run, name, *args):
        self.assertTrue(self.serial.acquire(blocking=False))
        try:
            if name == 'check_greetings.py':
                return
            self.assertEqual(name, 'send_batch.py')
            self.assertEqual(self.app.sender_target, self.sender_id)
            self.assertIn('--send', args)
            self.assertEqual(args[args.index('--limit') + 1], '1')
            result = self.sending()
            if result:
                return result
            group = self.fixture._simulate_send(run, args, self.outcomes)
            self.assertEqual(len(group), 1)
            self.assertNotIn(group[0]['company'], self.sent)
            self.sent.append(group[0]['company'])
        finally:
            self.serial.release()

    def execute(self):
        self.app.auto_run(self.current, pool_factory=self.factory)
        self.assertTrue(self.closed)
        self.assertIsNone(self.app.sender_target)
        self.assertEqual(self.current['phase'], 'done')
        self.assertNotIn('pipeline', self.current)

    def test_three_slots_send_first_completed_without_waiting_for_slow_pages(self):
        self.prepare(cap=3)
        readers = threading.Barrier(3, timeout=4)
        first = threading.Event()
        def read(index, card, stop):
            if card['company'] in ('示例0', '示例1', '示例2'):
                readers.wait()
                if index != 2:
                    self.assertTrue(first.wait(4))
            return detail(card)
        def sending():
            if not first.is_set():
                view = self.app.state()['run']['pipeline']
                self.assertEqual(view['sender']['company'], '示例2')
                self.assertEqual(sum(bool(r) for r in view['readers']), 2)
                self.assertIsNotNone(view['avgJD'])
                self.assertNotIn('fixture-target', json.dumps(view))
                first.set()
        self.read_job, self.sending = read, sending
        self.execute()
        self.assertEqual(self.width, 3)
        self.assertEqual(self.sent[0], '示例2')
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(len(set(self.reads)), 3)
        self.assertEqual(self.current['counts']['sent'], 3)
        self.assertEqual(self.model.call_count, 3)

    def test_reservations_limit_reads_and_uncertain_results_consume_quota(self):
        self.prepare(cap=1)
        self.outcomes = [False]
        self.execute()
        self.assertEqual(len(self.reads), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.current['counts']['uncertain'], 1)
        self.assertEqual(self.app.remaining_cap(self.current), 0)

    def test_parallel_models_with_bounded_queue_and_single_sender(self):
        self.prepare(total=6, saved=5, aiConcurrency=3, queueLimit=2)
        barrier = threading.Barrier(2, timeout=4)
        started = []
        def model(*args, **kwargs):
            started.append(True)
            if len(started) < 3:
                barrier.wait()
            return fixtures.ANSWER
        def sending():
            if not self.sent:
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    state = self.app.state()['run']['pipeline']
                    if state['waitingSend'] == 2:
                        break
                    time.sleep(.01)
                self.assertEqual(state['waitingSend'], 2)
                self.assertEqual(len(started), 3)
                self.assertEqual(state['reserved'], 3)
                self.assertEqual(self.reads, [])
        self.model.side_effect, self.sending = model, sending
        self.execute()
        self.assertEqual(len(self.sent), 5)
        self.assertEqual(self.reads, [])

    def test_drop_closed_and_missed_release_slots_and_allow_same_company_fallback(self):
        self.prepare(total=6)
        path = self.directory / 'cands.json'
        rows = server.read_json(path, [])
        rows[3]['company'] = rows[0]['company']
        rows[5]['company'] = rows[4]['company']
        server.jd_batches.atomic_json(path, rows)
        def read(index, card, stop):
            if 'test0' in card['href']:
                return detail(card, closed=True)
            if 'test1' in card['href']:
                return None
            if 'test2' in card['href']:
                return detail(card, jd='硬性限制')
            return detail(card)
        self.read_job = read
        self.execute()
        self.assertCountEqual(self.sent, ['示例0', '示例4'])
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.reads.count('示例4'), 1)
        self.assertEqual(self.current['counts']['missed'], 1)
        self.assertEqual(self.current['counts']['remaining'], 0)

    def test_local_greeting_only_and_history_rechecked_at_dispatch(self):
        self.prepare(total=3, saved=3)
        self.current['auto']['use_ai'] = False
        self.current['candidates'] = []
        def send():
            server.common.ledger_companies.return_value.add('示例1')
        self.sending = send
        self.execute()
        self.assertEqual(self.sent, ['示例0', '示例2'])
        self.assertFalse(self.model.called)

    def test_verification_cancels_active_send_then_resume_reuses_confirmed_receipt(self):
        self.prepare(total=4, saved=1)
        sending = threading.Event()
        stop_path = self.app.stop_file(self.current)
        def read(index, card, stop):
            self.assertTrue(sending.wait(4))
            if index == 0:
                raise jd_reader.ReadInterrupted('verification', '触发验证')
            while not stop():
                time.sleep(.01)
            raise jd_reader.ReadInterrupted('stopped', '停止')
        def send():
            sending.set()
            deadline = time.monotonic() + 4
            while not stop_path.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(stop_path.exists())
            # A click already issued is reconciled after the pause.
            self.fixture._simulate_send(self.current, ['--limit', '1'])
            return 'STOP (USER_PAUSE 用户暂停)'
        self.read_job, self.sending = read, send
        with self.assertRaisesRegex(server.Paused, '安全验证') as error:
            self.execute()
        self.assertTrue(self.closed)
        self.assertEqual(self.current['pauseKind'], 'verification')
        self.assertEqual(self.current['counts']['sent'], 1)
        self.assertEqual(server.common.pace_factor(self.directory), 2)
        self.app.mark_paused(self.current, str(error.exception))
        self.app = server.Workbench()
        self.current = self.app.active_run
        self.assertEqual(self.current['phase'], 'paused')
        self.assertNotIn('pipeline', self.current)
        self.assertNotIn('items', self.current['auto'])
        self.assertEqual(self.current['auto']['stage'], 'select')
        self.read_job = lambda index, card, stop: detail(card)
        self.sending = lambda: None
        self.app.clear_pause(self.current)
        with patch.object(self.app, 'forward_script', side_effect=self.script):
            self.execute()
        self.assertCountEqual(self.sent, ['示例1', '示例2', '示例3'])
        self.assertEqual(self.current['counts']['sent'], 4)

    def test_ai_error_stops_all_workers_without_local_fallback(self):
        self.prepare(total=2, saved=2)
        self.model.side_effect = server.greeting_llm.LLMError('请求失败')
        with self.assertRaisesRegex(server.Paused, '未改用模板'):
            self.execute()
        self.assertTrue(self.closed)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.model.call_count, 1)

    def test_pause_on_pool_start_does_not_consume_slot(self):
        self.prepare(total=1)
        with self.assertRaisesRegex(server.Paused, '登录已失效'):
            self.app.auto_run(self.current, pool_factory=unittest.mock.Mock(
                side_effect=jd_reader.ReadInterrupted('login', '失效')))
        self.assertEqual(self.current['pauseKind'], 'login')
        self.assertEqual(self.app.remaining_cap(self.current), 5)
        self.assertEqual(self.sent, [])

    def test_live_background_selects_pipeline_and_stops_on_quota(self):
        self.prepare(total=3, saved=3)
        finished = threading.Event()
        self.sending = lambda: 'STOP (QUOTA_OUT)'
        with patch.object(jd_reader, 'ReaderPool', self.factory), patch.object(server.common, 'BACKEND', 'cdp'), \
                patch.object(self.app, 'record_outcome', side_effect=lambda run: finished.set()):
            self.app.start_auto(self.current)
            self.assertTrue(finished.wait(6))
        self.assertEqual(self.current['phase'], 'paused')
        self.assertIn('次数已用完', self.current['pauseReason'])
        self.assertEqual(self.sent, [])
        self.assertTrue(self.closed)

    def test_invalid_concurrency_cannot_start_workers(self):
        self.prepare(jdConcurrency=4)
        with self.assertRaisesRegex(server.Paused, '并发'):
            Pipeline(self.app, self.current, self.directory, self.factory)
        self.assertEqual(self.reads, [])

    def test_login_pause_in_same_process_rechecks_history_and_pins_sender(self):
        self.prepare(total=3, saved=3)
        self.sending = lambda: 'STOP (LOGIN_REQUIRED)'
        with self.assertRaisesRegex(server.Paused, '登录已失效'):
            self.execute()
        self.assertEqual(self.current['auto']['stage'], 'select')
        self.assertNotIn('items', self.current['auto'])
        server.common.ledger_companies.return_value.add('示例0')
        self.app.clear_pause(self.current)
        self.sending = lambda: None
        self.execute()
        self.assertCountEqual(self.sent, ['示例1', '示例2'])

    def test_halt_before_ai_protocol_retry(self):
        from urllib.error import HTTPError
        self.prepare(total=1, saved=1)
        def rejected(*args):
            self.app.auto_pause({})
            error = HTTPError('test', 400, 'unsupported', {}, None)
            self.addCleanup(error.close)
            raise error
        self.fixture.request.side_effect = rejected
        self.model.side_effect = lambda messages, config, temperature: server.greeting_llm._chat(
            messages, config, temperature)
        with self.assertRaisesRegex(server.Paused, '暂停'):
            self.execute()
        self.assertEqual(self.fixture.request.call_count, 1)
        self.assertEqual(self.sent, [])

    def test_navigation_failure_streak_stops_across_singleton_batches(self):
        self.prepare(total=5, saved=5)
        def fail(run, name, *args):
            if name == 'send_batch.py':
                job = run['auto']['items'][0]
                self.app.record_job_result(run, job['href'], 'NAV_FAIL')
        with patch.object(self.app, 'forward_script', side_effect=fail):
            with self.assertRaisesRegex(server.Paused, '连续 3 次'):
                self.execute()
        self.assertEqual(self.current['counts']['failed'], 3)
        self.assertEqual(self.app.remaining_cap(self.current), 2)
