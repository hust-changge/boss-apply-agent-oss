"""Offline tests for incremental group collection. All files are temporary."""
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from workbench import search_progress as progress

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '.claude/skills/boss-zhipin-apply/scripts'))
import collect  # noqa: E402


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'groups_done.json'
        self.stop = self.root / '.pause'
        self.cfg = {'cities_primary': {'上海': 'sh', '北京': 'bj'}, 'cities_supplement': {},
                    'queries': ['后端', '算法'], 'pace': {'nav_seconds': 5},
                    'search_filters': {'modes': {'实习': {'jobType': ['实习']}, '不限': {}}}}
        self.filters = {'modes': ['实习', '不限'], 'common': {'degree': ['本科']}}
        self.enterContext(patch.object(collect.boss_filters, 'load_options', collect.boss_filters._fallback))
        self.groups = progress.plan(self.cfg, self.cfg['cities_primary'], self.cfg['queries'], self.filters)
        self.nav = self.enterContext(patch.object(collect, 'nav', return_value=SimpleNamespace(returncode=0)))
        self.js = self.enterContext(patch.object(collect, 'js', side_effect=self.read_page))
        self.sleep = self.enterContext(patch.object(collect.time, 'sleep'))
        self.out = self.enterContext(redirect_stdout(StringIO()))

    def read_page(self, script):
        if script != collect.CARDS_JS:
            return ''
        city = '上海' if 'city=sh' in self.nav.call_args.args[0] else '北京'
        card = dict(company='示例', title='职位', loc=city, href='/job_detail/' + city + '.html?lid=123')
        return json.dumps([card, card, dict(card, loc='外地', href='/job_detail/skip.html')])

    def collect(self, limit=1):
        collect.collect_groups(self.root, self.groups, limit, 5, self.stop.exists)

    def test_resolved_signatures_deduplicate_and_match_legacy_keys(self):
        # The fallback table cannot resolve 实习. The two modes resolve to one distinct search.
        self.assertEqual([g['key'] for g in self.groups],
                         [q + '|' + city + '|1|degree=203' for q in ('后端', '算法') for city in ('sh', 'bj')])
        self.assertEqual(self.groups[0]['mode'], '实习')
        self.assertEqual(collect.group_plan(self.cfg, {'上海': 'sh'}, ['算法'],
                                            {'active_modes': []}, pages=2)[-1]['key'], '算法|sh|2')
        self.path.write_text(json.dumps(['obsolete', self.groups[1]['key'], self.groups[1]['key']]))
        run = {'search': {'batchSize': 3}}
        progress.sync(run, self.root, self.groups)
        search = run['search']
        self.assertEqual((search['done'], search['total'], search['batchSize']), (1, 4, 3))
        self.assertIsNone(search['etaSeconds'])
        self.collect()
        progress.sync(run, self.root, self.groups)
        self.assertEqual(search['done'], 2)
        self.assertEqual(self.nav.call_count, 1)

    def test_group_events_report_absolute_progress_and_search_only_eta(self):
        run = {}
        progress.sync(run, self.root, self.groups)
        with patch.object(collect.random, 'uniform', return_value=1.2), \
                patch.object(collect.time, 'monotonic', side_effect=[1, 5, 501, 505]):
            self.collect()
            self.collect()
        actual = []
        for line in self.out.getvalue().splitlines():
            if line.startswith(progress.EVENT_PREFIX):
                progress.event(run, line)
                actual.append(tuple(run['search'][k] for k in ('city', 'query', 'active', 'done', 'etaSeconds')))
        self.assertEqual(actual, [('上海', '后端', True, 0, None), ('上海', '后端', False, 1, 30),
                                  ('北京', '后端', True, 1, 30), ('北京', '后端', False, 2, 20)])
        self.collect(5)
        progress.sync(run, self.root, self.groups)
        self.assertEqual((run['search']['done'], run['search']['etaSeconds']), (4, 0))
        self.assertEqual(len(collect.read_jsonl(self.root / 'pool.jsonl')), 2)
        self.assertEqual(self.nav.call_count, 4)
        self.collect()
        self.assertEqual(self.nav.call_count, 4)

    def test_invalid_events_cannot_set_progress(self):
        run = {}
        progress.sync(run, self.root, self.groups)
        saved = run['search'].copy()
        for line in ['bad', '[]', '{}', '{"stage":[]}', '{"stage":"done","city":"x","query":"y",'
                     '"mode":"m","done":5,"total":4}']:
            progress.event(run, progress.EVENT_PREFIX + line)
        self.assertEqual(run['search'], saved)

    def test_stop_file_during_cooldown_keeps_completed_group(self):
        self.sleep.side_effect = lambda _: self.stop.touch()
        self.collect(4)
        self.assertEqual(collect.completed_keys(self.path), {self.groups[0]['key']})
        self.assertEqual(self.nav.call_count, 1)
        self.stop.unlink()
        self.sleep.side_effect = None
        self.collect()
        self.assertEqual(collect.completed_keys(self.path), {g['key'] for g in self.groups[:2]})

    def test_stop_while_waiting_for_page_leaves_group_unfinished(self):
        self.js.side_effect = lambda script: '[]' if script == collect.CARDS_JS else ''
        self.sleep.side_effect = lambda _: self.stop.touch()
        self.collect(4)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.nav.call_count, 1)

    def test_atomic_publish_failure_preserves_checkpoint_and_replay_deduplicates(self):
        self.collect()
        previous = self.path.read_bytes()
        replace = os.replace

        def fail_checkpoint(src, dst):
            if dst == self.path:
                raise OSError('simulated disk error')
            replace(src, dst)

        with patch.object(collect.os, 'replace', side_effect=fail_checkpoint), self.assertRaises(OSError):
            self.collect()
        self.assertEqual(self.path.read_bytes(), previous)
        self.collect()
        self.assertEqual(len(collect.completed_keys(self.path)), 2)
        self.assertEqual(len(collect.read_jsonl(self.root / 'pool.jsonl')), 2)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['groups_done.json', 'pool.jsonl'])

    def test_verification_keeps_existing_checkpoint_and_stops(self):
        self.collect()
        previous = self.path.read_bytes()
        self.js.side_effect = [json.dumps({'guard': 'verification'})]
        with patch.object(collect, 'browser_label', return_value='Chrome'), self.assertRaises(SystemExit) as stop:
            self.collect(3)
        self.assertEqual(stop.exception.code, 3)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(self.nav.call_count, 2)

    def test_login_and_loading_do_not_mark_group_done_or_slow_next_visit(self):
        self.collect()
        previous = self.path.read_bytes()
        for signal, code, attempts in [('login', 4, 1), ('loading', 5, 6)]:
            with self.subTest(signal=signal):
                self.js.reset_mock()
                self.js.side_effect = [json.dumps({'guard': signal})] * attempts
                with patch.object(collect, 'browser_label', return_value='Chrome'), self.assertRaises(SystemExit) as stop:
                    self.collect(3)
                self.assertEqual(stop.exception.code, code)
                self.assertEqual(self.js.call_count, attempts)
                self.assertEqual(self.path.read_bytes(), previous)
                self.assertEqual(collect.pace_factor(self.root), 1)

    def test_loading_can_resolve_to_real_search_results(self):
        card = dict(company='示例', title='安全验证工程师', loc='上海', href='/job_detail/example.html')
        self.js.side_effect = [json.dumps({'guard': 'loading'}), json.dumps([card])]
        self.collect()
        self.nav.assert_called_once()
        self.assertEqual(collect.completed_keys(self.path), {self.groups[0]['key']})
        self.assertEqual(collect.read_jsonl(self.root / 'pool.jsonl')[0]['title'], card['title'])

    def test_filter_calibration_respects_guard_before_using_response(self):
        filters = collect.boss_filters
        self.enterContext(patch.object(filters, 'probe', return_value=(True, '')))
        self.enterContext(patch.object(filters, 'new_tab', return_value=5))
        self.enterContext(patch.object(filters, 'tab_nav', return_value=SimpleNamespace(returncode=0)))
        self.enterContext(patch.object(filters, 'browser_label', return_value='Mock'))
        self.enterContext(patch.object(filters, 'show_tab'))
        self.enterContext(patch.object(filters, 'close_tabs'))
        self.enterContext(patch.object(filters, 'DATA', self.root))
        cache = self.root / 'filters.json'
        self.enterContext(patch.object(filters, 'FILTERS_PATH', cache))
        for signal, code, attempts in [('verification', 3, 1), ('login', 4, 1), ('loading', 5, 20)]:
            with self.subTest(signal=signal):
                with patch.object(filters, 'js_tab', return_value=json.dumps({'guard': signal})) as js, \
                        self.assertRaises(SystemExit) as stop:
                    filters.fetch()
                self.assertEqual(stop.exception.code, code)
                self.assertEqual(js.call_count, attempts)
                self.assertFalse(cache.exists())
        body = json.dumps({'zpData': {'degreeList': [{'code': '203', 'name': '本科'}]}})
        responses = [json.dumps({'guard': 'loading'}), json.dumps({'state': 'done', 'body': body})]
        with patch.object(filters, 'js_tab', side_effect=responses):
            filters.fetch()
        self.assertEqual(json.loads(cache.read_text(encoding='utf-8'))['options']['degree'][0]['name'], '本科')

    def test_cli_limit_and_stop_before_probe(self):
        args = ['collect.py', '--stop-file', str(self.stop), '--max-groups', '1',
                '--filters-json', json.dumps({'active_modes': ['实习'], 'common': self.filters['common']})]
        with patch.object(sys, 'argv', args), patch.object(collect, 'probe', return_value=(True, '')) as probe, \
                patch.object(collect, 'run_dir', return_value=str(self.root)), \
                patch.object(collect, 'load_config', return_value=self.cfg):
            self.stop.touch()
            collect.main()
            probe.assert_not_called()
            self.stop.unlink()
            collect.main()
        self.assertEqual(collect.completed_keys(self.path), {self.groups[0]['key']})
        self.assertEqual(self.nav.call_count, 1)
