"""No Chrome, network, profiles, run directories, or real waits."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Barrier, get_ident
import unittest
from urllib.parse import urlsplit
from unittest.mock import Mock, patch

from workbench import jd_reader as reader

cdp = reader.cdp
CARD = {'href': '/job_detail/example.html?lid=1'}


class FakeTab:
    def __init__(self, browser, target):
        self.browser, self.id = browser, target
        self.thread = get_ident()
        self.closed = False

    def record(self, method):
        if self.thread != get_ident() or self.closed:
            raise AssertionError('socket was shared or reused after closing')
        self.browser.calls.append((self.id, method))

    def call(self, method, params=None, timeout=None, *, retry=True):
        self.record(method)
        b = self.browser
        if retry:
            raise AssertionError('do not repeat writes or navigation')
        if method == 'Target.createTarget':
            if self.id != 'sender' or params != {'url': 'about:blank', 'background': True}:
                raise AssertionError('must use the designated sender and open in background')
            target = next(b.targets)
            if isinstance(target, Exception):
                raise target
            b.urls.setdefault(target, 'about:blank')
            return {'targetId': target}
        if self.id in ('sender', 'user'):
            raise AssertionError('reader cannot navigate or close an existing page')
        if method == 'Page.navigate':
            b.urls[self.id] = params['url']
            return b.navigation
        if method == 'Page.close':
            b.closed.append(self.id)
            return {}
        raise AssertionError(method)

    def evaluate(self, script, timeout=None, *, retry=True):
        self.record('read')
        b = self.browser
        url = b.urls[self.id]
        if script == reader._STATE_JS:
            return json.dumps(dict(url=url, guard=b.guard.get(self.id, '')))
        if script != reader._DETAIL_JS or self.id in ('sender', 'user'):
            raise AssertionError('unexpected eval')
        if b.barrier:
            b.barrier.wait(timeout=3)
        if b.rows is not None:
            row = next(b.rows)
            if isinstance(row, Exception):
                raise row
        else:
            row = dict(title='安全验证工程师', jd='  开发 Python 应用。 ', path=urlsplit(url).path,
                       salary='200元/天', size='100-499人', hr_active='在线', badges=['实习'])
        return json.dumps(row)

    def close(self):
        self.record('disconnect')
        self.closed = True


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('BOSS_WORKBENCH_TARGET', None)
        for name in ('_http', 'launch', '_remembered_id', '_state_file', '_WS'):
            self.enterContext(patch.object(cdp, name, side_effect=AssertionError(name)))
        self.origin = Mock(id='sender')
        self.enterContext(patch.object(cdp, '_main', self.origin))
        self.enterContext(patch.object(cdp, '_pinned', None))
        self.enterContext(patch.object(cdp, '_reader_ids', set()))
        self.urls = {'sender': cdp.START_URL, 'user': cdp.START_URL}
        self.targets = iter(['reader-0', 'reader-1', 'reader-2'])
        self.sockets, self.calls, self.closed = [], [], []
        self.guard, self.navigation = {}, {}
        self.rows = self.barrier = None
        self.enterContext(patch.object(cdp, 'pages', side_effect=lambda: [
            dict(id=k, url=v) for k, v in self.urls.items()]))
        self.enterContext(patch.object(cdp, 'Tab', side_effect=self.connect))
        self.enterContext(patch.object(reader.common, 'pace_factor', return_value=2))
        self.enterContext(patch.object(reader.random, 'uniform', return_value=1))
        self.wait = self.enterContext(patch.object(reader.fetch_jd, 'wait_for', return_value=True))

    def connect(self, target):
        socket = FakeTab(self, target)
        self.sockets.append(socket)
        return socket

    def pool(self, count=1):
        pool = reader.ReaderPool(count, 'fake', {'pace': {'tab_wait_seconds': 3, 'extra_wait_seconds': 2}})
        self.addCleanup(pool.close)
        return pool

    def interrupted(self, kind, operation, *args):
        with self.assertRaises(reader.ReadInterrupted) as result:
            operation(*args)
        self.assertEqual(result.exception.kind, kind)
        self.assertTrue(str(result.exception))

    def test_parallel_reads_are_independent_and_only_own_tabs_close(self):
        pool = self.pool(2)
        self.assertEqual(pool.sender_id, 'sender')
        self.barrier = Barrier(2)
        with ThreadPoolExecutor(2) as workers:
            futures = [workers.submit(pool.read, i, dict(href=f'/job_detail/job{i}.html?lid=1'), lambda: False)
                       for i in range(2)]
            rows = [f.result(timeout=5) for f in futures]
        self.assertEqual([row['href'] for row in rows], ['/job_detail/job0.html', '/job_detail/job1.html'])
        self.assertTrue(all(row['source'] == 'detail' and row['fetched_at'] > 0 for row in rows))
        self.assertEqual(rows[0]['jd'], '开发 Python 应用。')
        self.assertEqual(rows[0]['hr_active'], '在线')
        self.assertEqual([call.args[0] for call in self.wait.call_args_list], [8, 8])
        self.barrier = None
        self.assertEqual(pool.read(0, CARD, lambda: False)['href'], '/job_detail/example.html')
        pool.close()
        pool.close()
        self.assertCountEqual(self.closed, ['reader-0', 'reader-1'])
        self.assertTrue(all(s.closed for s in self.sockets))
        self.assertFalse(cdp._reader_ids)
        self.origin.close.assert_not_called()

    def test_invalid_links_never_navigate_and_wrong_path_never_returns_data(self):
        pool = self.pool()
        for href in ['https://example.org/job_detail/blog.html', '//example.org/job_detail/blog.html',
                     '/web/geek/chat', '/job_detail/../abc.html']:
            self.assertIsNone(pool.read(0, {'href': href}, lambda: False))
        self.assertFalse(any(method == 'Page.navigate' for _, method in self.calls))
        self.rows = iter([dict(path='/job_detail/other.html', jd='别的岗位')] * 3)
        self.interrupted('connection', pool.read, 0, CARD, lambda: False)
        self.assertEqual([call.args[0] for call in self.wait.call_args_list], [8, 1.5, 1.5])

    def test_only_a_confirmed_empty_page_counts_as_a_miss(self):
        pool = self.pool(2)
        self.rows = iter([dict(path='/job_detail/example.html', jd='')] * 3)
        self.assertIsNone(pool.read(0, CARD, lambda: False))
        self.rows = iter([ValueError('malformed response')] * 3)
        self.interrupted('connection', pool.read, 1, CARD, lambda: False)

    def test_loading_resolves_and_closed_job_is_a_result(self):
        pool = self.pool()
        self.rows = iter([{'guard': 'loading'}, dict(path='/job_detail/example.html', closed=True)])
        row = pool.read(0, CARD, lambda: False)
        self.assertTrue(row['closed'])
        self.assertEqual(row['jd'], '')

    def test_challenge_login_loading_are_kept_and_never_reused(self):
        pool = self.pool(3)
        for i, kind in enumerate(('verification', 'login', 'loading')):
            self.rows = iter([{'guard': kind}] * (3 if kind == 'loading' else 1))
            self.interrupted(kind, pool.read, i, CARD, lambda: False)
            self.interrupted(kind, pool.read, i, CARD, lambda: False)
        pool.close()
        self.assertEqual(self.closed, [])
        self.assertTrue(all(s.closed for s in self.sockets))

    def test_late_guards_and_changed_urls_prevent_cleanup_or_reuse(self):
        pool = self.pool(3)
        for i in range(3):
            pool.read(i, CARD, lambda: False)
        self.guard['reader-0'] = self.guard['reader-1'] = 'verification'
        self.urls['reader-2'] = 'https://example.org/user'
        self.interrupted('verification', pool.read, 0, CARD, lambda: False)
        pool.close()
        self.assertEqual(self.closed, [])

    def test_stop_prevents_navigation_and_interrupts_page_wait(self):
        pool = self.pool()
        self.interrupted('stopped', pool.read, 0, CARD, lambda: True)
        self.assertFalse(any(method == 'Page.navigate' for _, method in self.calls))
        self.wait.return_value = False
        self.interrupted('stopped', pool.read, 0, CARD, lambda: False)
        self.guard['reader-0'] = 'verification'
        pool.close()
        self.assertEqual(self.closed, [])

    def test_stop_arriving_during_detail_read_discards_result(self):
        pool = self.pool()
        def stopped():
            return self.calls.count(('reader-0', 'read')) >= 2
        self.interrupted('stopped', pool.read, 0, CARD, stopped)

    def test_retained_reader_can_block_login_but_cannot_become_sender(self):
        pool = self.pool()
        self.rows = iter([{'guard': 'verification'}])
        self.interrupted('verification', pool.read, 0, CARD, lambda: False)
        pool.close()
        self.urls.pop('sender')
        self.urls.pop('user')
        self.enterContext(patch.object(cdp, '_remembered_id', return_value=''))
        self.enterContext(patch.object(cdp, 'endpoint_alive', return_value=True))
        self.assertEqual(cdp._boss_pages(), [])
        self.urls['reader-0'] = 'https://www.zhipin.com/security-check'
        self.assertTrue(cdp.inspect_login('fixture')['challenge'])
        self.urls['reader-0'] = cdp.START_URL
        with patch.object(FakeTab, 'evaluate', return_value='{"onBoss":true,"active":true}'):
            self.assertFalse(cdp.inspect_login('fixture').get('active'))
        self.assertIsNone(cdp._main)
        self.urls.clear()
        self.assertEqual(cdp._boss_pages(), [])
        self.assertFalse(cdp._reader_ids)

    def test_navigation_or_socket_failure_keeps_unknown_page(self):
        pool = self.pool(2)
        self.navigation = {'errorText': 'failed'}
        self.interrupted('connection', pool.read, 0, CARD, lambda: False)
        self.navigation = {}
        self.rows = iter([cdp.CDPError('disconnected')])
        self.interrupted('connection', pool.read, 1, CARD, lambda: False)
        pool.close()
        self.assertEqual(self.closed, [])

    def test_partial_creation_only_closes_owned_targets(self):
        for bad in ('user', 'sender', cdp.CDPError('creation failed')):
            self.targets = iter(['owned', bad])
            self.interrupted('connection', self.pool, 2)
            self.assertEqual(self.closed, ['owned'])
            self.assertFalse(cdp._reader_ids)
            self.urls.pop('owned')
            self.closed.clear()

    def test_creation_requires_connected_main(self):
        with patch.object(cdp, '_main', None):
            self.interrupted('connection', self.pool)
        self.guard['sender'] = 'verification'
        self.interrupted('verification', self.pool)
        self.urls.pop('sender')
        self.interrupted('connection', self.pool)
        self.assertFalse(any(method == 'Target.createTarget' for _, method in self.calls))

    def test_sender_pin_never_falls_back_or_updates_remembered_selection(self):
        os.environ['BOSS_WORKBENCH_TARGET'] = 'user'
        self.assertEqual(cdp.main_tab().id, 'user')
        self.assertEqual(cdp.main_tab(refresh=True).id, 'user')
        self.urls['user'] = 'https://example.org/'
        with self.assertRaises(cdp.CDPError):
            cdp.main_tab()
        self.urls.pop('user')
        with self.assertRaises(cdp.CDPError):
            cdp.main_tab()
        self.assertIs(cdp._main, self.origin)
        os.environ.pop('BOSS_WORKBENCH_TARGET')
        self.assertIs(cdp.main_tab(), self.origin)
