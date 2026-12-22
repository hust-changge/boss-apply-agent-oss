"""No network. Exercise list slices, real title/JD filters and simulated job outcomes."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from workbench import server, analytics
if __package__:
    from . import test_workbench as fixtures
else:
    import test_workbench as fixtures


class IncrementalSearchTests(unittest.TestCase):
    def setUp(self):
        f = self.fixture = fixtures.WorkbenchTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.app = f.app
        self.app.session['connected'] = True
        self.app.config.update(
            queries=['实习' + str(i) for i in range(7)], title_include='开发', title_exclude='销售',
            social_tag_pattern='社招', campus_signals='实习', jd_shell_words='壳公司', jd_hard_reject='拒绝',
            local_filters={'min_company_size': 0}, one_job_per_company_per_round=True,
            pace={'jd_batch_size': 2})
        f.config.write_text(json.dumps(self.app.config), encoding='utf-8')
        self.groups = self.app.search_groups(self.app.state()['app']['settings'])
        self.events = []
        self.sent = set()
        self.interrupt = self.reject = False
        for module in (server.common, server.jd_filter):
            self.enterContext(patch.object(module, 'all_sent_hrefs', return_value=self.sent))
            self.enterContext(patch.object(module, 'ledger_companies', return_value=set()))
        self.enterContext(patch.object(server.Workbench, 'forward_script', side_effect=self.worker))
        self.enterContext(patch.object(server, 'notify'))
        self.enterContext(patch.object(server.Workbench, 'ensure_login'))
        self.enterContext(patch.object(server.greeting_llm, 'chat', return_value=fixtures.ANSWER))

    def start(self, **kwargs):
        with patch.object(self.app, 'start_auto'):
            self.app.auto_start({'authorized': True, 'maxSend': 5, **kwargs})
        return self.app.active_run

    def write_groups(self, directory, count):
        done = server.read_json(directory / 'groups_done.json', [])
        for i in range(len(done), min(len(self.groups), len(done) + count)):
            group = self.groups[i]
            done.append(group['key'])
            card = dict(href=f'/job_detail/fixture{i}.html', title='Python 开发实习',
                        city='成都', loc='成都', query=group['query'], mode=group['mode'],
                        company=f'测试公司{i}', tags=['实习'])
            server.common.append_jsonl(directory / 'pool.jsonl', [card])
        server.jd_batches.atomic_json(directory / 'groups_done.json', done)

    def worker(self, run, name, *args):
        directory = self.fixture.data / run['id']
        if name == 'collect.py':
            size = int(args[args.index('--max-groups') + 1])
            self.assertIn('--stop-file', args)
            self.events.append(('search', size))
            self.write_groups(directory, 1 if self.interrupt else size)
            if self.interrupt:
                self.interrupt = False
                raise server.Paused('模拟暂停')
        elif name == 'filter.py':
            self.assertIn('--incremental', args)
            with redirect_stdout(StringIO()):
                server.jd_filter.stage_titles(directory, self.app.config, incremental=True)
        elif name == 'fetch_jd.py':
            pending = server.fetch_jd.pending_jobs(directory, self.app.config, run['candidates'])
            selected = pending[:int(args[args.index('--limit') + 1])]
            if '--stop-on-match' in args and not self.reject:
                selected = selected[:1]
            self.events.append(('jd', len(selected)))
            server.common.append_jsonl(directory / 'details.jsonl', [
                dict(href=href, jd='实习生负责 Python 开发和接口测试', size='100-200人', closed=self.reject)
                for href, _ in selected])
        elif name == 'send_batch.py':
            self.assertIn('--send', args)
            group = self.fixture._simulate_send(run, args)
            self.events.append(('sent', len(group)))
            for item in group:
                self.assertNotIn(item['href'], self.sent)
                self.sent.add(item['href'])
        else:
            self.assertEqual(name, 'check_greetings.py')

    def test_pipeline_alternates_search_slices_without_replaying_jobs(self):
        run = self.start(maxSend=5, gapMin=0, gapMax=0)
        class Pool:
            sender_id = 'fixture'
            def read(self, index, card, stop):
                return dict(href=card['href'], jd='实习生负责 Python 开发和接口测试', size='100-200人')
            def close(self):
                pass
        self.app.auto_run(run, pool_factory=lambda *args: Pool())
        self.assertEqual(run['phase'], 'done')
        self.assertEqual(len(self.sent), 5)
        self.assertEqual(self.events, [('search', 3), ('sent', 1), ('sent', 1),
                                       ('search', 3), ('sent', 1), ('sent', 1),
                                       ('search', 1), ('sent', 1)])
        self.assertEqual(run['counts']['remaining'], 2)

    def test_early_delivery_then_next_slice_without_reclassifying_sent_cards(self):
        run = self.start(gapMin=30, gapMax=90)
        self.app.auto_run(run)
        self.assertEqual(self.events, [('search', 3), ('jd', 2), ('sent', 2),
                                       ('search', 3), ('jd', 2), ('sent', 2),
                                       ('search', 1), ('jd', 1), ('sent', 1)])
        self.assertEqual(run['phase'], 'done')
        self.assertEqual(run['search']['done'], 7)
        self.assertEqual((run['counts']['pool'], run['counts']['sent']), (7, 5))
        directory = self.fixture.data / run['id']
        self.assertEqual(len(server.read_json(directory / 'cands.json', [])), 7)
        self.assertEqual(server.read_json(directory / 'drops_titles.json', None), [])
        stats = analytics.query(self.app, {'run': 'current'})['summary']
        self.assertEqual((stats['pool'], stats['sent'], stats['details']), (7, 5, 5))

    def test_legacy_trial_cannot_interrupt_or_shrink_batches_before_the_total_cap(self):
        run = self.start(trial=True, trialCount=3, maxSend=4, gapMin=0, gapMax=5)
        self.app.auto_run(run)
        self.assertEqual(self.events, [('search', 3), ('jd', 2), ('sent', 2),
                                       ('search', 3), ('jd', 2), ('sent', 2)])
        self.assertEqual(len(self.sent), 4)
        self.assertEqual(run['search']['done'], 6)
        self.assertEqual(self.app.remaining_cap(run), 0)
        self.assertEqual(run['phase'], 'done')
        self.assertFalse((self.fixture.data / 'paused-collection.json').exists())

    def test_immediate_run_sends_first_match_while_more_jobs_are_available(self):
        run = self.start(gapMin=0, gapMax=0, maxSend=3)
        self.app.save_settings(dict(gapMin=30, gapMax=90))
        self.app.auto_run(run)
        self.assertEqual(self.events, [('search', 3), ('jd', 1), ('sent', 1),
                                       ('search', 3), ('jd', 1), ('sent', 1),
                                       ('search', 1), ('jd', 1), ('sent', 1)])
        self.assertEqual(self.app.remaining_cap(run), 0)
        self.assertEqual(len(self.sent), 3)

    def test_failed_rules_advance_search_then_drain_existing_cards(self):
        self.reject = True
        run = self.start()
        self.app.auto_run(run)
        self.assertEqual([e for e in self.events if e[0] == 'search'],
                         [('search', 3), ('search', 3), ('search', 1)])
        self.assertEqual(run['counts']['details'], 7)
        self.assertEqual(run['counts']['remaining'], 0)
        self.assertFalse(self.sent)

    def test_interrupted_list_screens_the_saved_partial_slice_first_after_restart(self):
        self.interrupt = True
        run = self.start(maxSend=1)
        with self.assertRaisesRegex(server.Paused, '模拟暂停'):
            self.app.auto_run(run)
        self.app.mark_paused(run, '模拟暂停')
        self.assertEqual(run['search']['done'], 1)
        self.app = server.Workbench()
        self.assertEqual(self.app.state()['run']['phase'], 'paused')
        self.assertIsNone(self.app.state()['app']['reusablePool'])
        with patch.object(self.app, 'start_auto', side_effect=self.app.auto_run):
            self.app.auto_resume(dict(authorized=True))
        self.assertEqual(self.events, [('search', 3), ('jd', 1), ('sent', 1)])

    def test_ended_pool_is_opt_in_and_fresh_approval_required(self):
        self.interrupt = True
        old = self.start()
        with self.assertRaises(server.Paused):
            self.app.auto_run(old)
        self.app.mark_paused(old, '模拟暂停')
        self.app.end_run({})
        source = self.app.state()['app']['reusablePool']
        self.assertEqual((source['pool'], source['done'], source['total']), (1, 1, 7))
        with self.assertRaises(server.RequestError):
            self.app.auto_start(dict(reuseRun=old['id']))
        with self.assertRaises(server.RequestError):
            self.start(reuseRun=old['id'], queries=['不同搜索'])
        self.assertIs(self.app.active_run, old)
        run = self.start(reuseRun=source['id'], maxSend=1)
        self.assertNotEqual(old['id'], run['id'])
        self.assertFalse((self.fixture.data / run['id'] / '.pause').exists())
        self.app.auto_run(run)
        self.assertEqual(self.events, [('search', 3), ('jd', 1), ('sent', 1)])
        self.assertFalse((self.fixture.data / old['id'] / 'sent.json').exists())

    def test_manual_review_requires_click_for_each_search_and_keeps_drafts(self):
        with patch.object(self.app, 'background', side_effect=lambda current, task: task(current)):
            self.app.collect({})
            run = self.app.active_run
            self.assertEqual(self.events, [('search', 3), ('jd', 2)])
            self.assertTrue(self.app.state()['run']['canFetchMore'])
            run['candidates'][0]['greeting'] = '保留文案'
            self.app.fetch_more({})
            self.assertEqual(self.events[-2:], [('search', 3), ('jd', 2)])
            self.assertIn('保留文案', [j['greeting'] for j in run['candidates']])
        self.assertFalse(self.sent)

    def test_manual_send_stays_counted_when_a_more_active_same_company_card_arrives(self):
        with patch.object(self.app, 'background', side_effect=lambda run, task, *args: task(run, *args)), \
                patch.object(self.app, 'check_login'), patch.object(self.app, 'validate_preview'):
            self.app.collect({'maxSend': 2})
            run = self.app.active_run
            job = run['candidates'][0]
            job.update(is_ai=True, greeting=fixtures.ANSWER['greeting'])
            preview = self.app.preview({'items': [job]})
            self.app.send({'token': preview['token']})
            self.assertEqual(self.app.remaining_cap(run), 1)
            self.assertTrue(self.app.state()['run']['canFetchMore'])
            directory = self.fixture.data / run['id']
            original = server.read_json(directory / 'cands.json', [])
            duplicate = dict(original[0], company=job['company'], href='/job_detail/hot.html', hr_active='在线')
            server.jd_batches.atomic_json(directory / 'cands.json', original + [duplicate])
            server.common.append_jsonl(directory / 'details.jsonl', [
                dict(href=duplicate['href'], jd='实习生 Python 开发', size='100-200人')])
            self.app.fetch_more({})
            self.assertEqual(self.app.remaining_cap(run), 1)
            self.assertEqual([j['href'] for j in run['candidates'] if j['company'] == job['company']], [job['href']])
            self.assertIsNone(self.app.approval)

    def test_stalled_collector_pauses_instead_of_looping(self):
        run = self.start()
        with patch.object(self.app, 'forward_script') as script:
            with self.assertRaisesRegex(server.Paused, '搜索进度'):
                self.app.auto_run(run)
        self.assertEqual(script.call_count, 1)
        self.assertFalse(self.sent)
