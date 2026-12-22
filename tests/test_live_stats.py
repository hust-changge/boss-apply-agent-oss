"""Exercise live delivery events and polling with a fake worker and disposable local records."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench import server
from workbench.decisions import DecisionLog


class LiveStatsTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = self.data / 'config.json'
        config.write_text(json.dumps(dict(cities_primary={}, cities_supplement={}, queries=[],
                                          send={'max_per_run': 10}, greeting={'max_chars': 100})))
        self.enterContext(patch.multiple(server, DATA=self.data, CONFIG=config))
        self.enterContext(patch.object(server.resume_service, 'load', return_value={'name': ''}))
        self.enterContext(patch.object(server.ai_config, 'public_config',
                                       return_value={'enabled': False, 'webhook_enabled': False}))
        self.enterContext(patch.object(server.Workbench, 'filter_settings', return_value={}))
        self.worker = self.enterContext(patch.object(server.subprocess, 'Popen')).return_value.__enter__.return_value
        self.worker.wait.return_value = 0
        self.app = server.Workbench()
        self.batch = self.app.new_run('live', 'sending')
        self.folder = self.data / self.batch['id']
        self.folder.mkdir()
        self.jobs = self.batch['candidates'] = [
            dict(href=f'/job_detail/{i}.html', status='待发送', company='同一公司', title=f'岗位{i}')
            for i in range(6)]
        self.sent = self.folder / 'sent.json'
        self.log = self.folder / 'sent.log'
        self.audit = self.folder / 'decisions.json'

    def result(self, i, status):
        return f"[12:00:0{i}] JOB_RESULT {self.jobs[i]['href']} {status}\n"

    def save(self, *rows):
        server.jd_batches.atomic_json(self.sent, [dict(href=self.jobs[i]['href'], **row) for i, row in rows])

    def test_events_publish_and_persist_before_next_job_or_worker_exit(self):
        def output():
            self.save((0, dict(verified=True, image_status='confirmed')))
            yield self.result(0, 'SENT')
            self.assertEqual(self.app.history.stats()['sent'], 1)
            self.assertEqual(self.batch['counts']['sent'], 1)
            self.assertEqual(json.loads(self.audit.read_text(encoding='utf-8'))[0]['image_status'], 'confirmed')
            # stdout precedes sent.log; the worker may be waiting between jobs here.
            yield self.result(1, 'FAIL_NO_INPUT')
            self.assertEqual(self.app.state()['stats']['failed'], 1)
            yield self.result(2, 'SKIP_CLOSED')
            yield self.result(3, 'CAPTCHA_STOP')
            self.assertEqual(self.app.state()['run']['counts']['skipped'], 1)
            self.assertEqual(self.app.state()['run']['remainingCap'], 7)
            self.assertEqual(len(self.app.history.recent()), 3)
            self.assertEqual(DecisionLog(self.data).stats(), dict(sent=1, failed=1, uncertain=0, replied=0))
            yield self.result(0, 'SENT')
            yield self.result(4, 'SENT')  # No sent.json record for job 4.

        self.worker.stdout = output()
        with patch.object(server.jd_batches, 'atomic_json', wraps=server.jd_batches.atomic_json) as write:
            self.app.forward_script(self.batch, 'send_batch.py', '--send')
            self.assertEqual(sum(call.args[0] == self.audit for call in write.call_args_list), 3)
        self.assertEqual(len(self.app.history.recent()), 3)
        self.assertEqual(self.app.history.stats()['sent'], 1)
        self.assertEqual(self.jobs[3]['status'], '待发送')

    def test_poll_only_tracks_provisional_click_rollback_image_and_reply_without_writes(self):
        self.save((0, dict(verified=False)))
        payload = dict(run=self.batch['id'], href=self.jobs[0]['href'], replied=True)
        self.assertEqual(self.app.state()['stats']['uncertain'], 1)
        with self.assertRaises(ValueError):
            self.app.mark_reply(payload)
        self.save()  # Click was refused, the worker withdrew its provisional checkpoint.
        self.assertEqual(self.app.state()['history'], [])
        self.assertEqual(self.jobs[0]['status'], '待发送')
        self.save((0, dict(verified=True, image_status='uncertain')), (1, dict(verified=False)),
                  (2, dict(verified=True, existing=True)))
        self.log.write_text(self.result(3, 'SKIP_ALREADY_CONTACTED') + self.result(4, 'FAIL_NO_INPUT'))
        self.assertEqual(self.app.state()['history'][0]['image_status'], 'uncertain')
        self.app.mark_reply(payload)
        self.save((0, dict(verified=True, image_status='confirmed')), (1, dict(verified=False)),
                  (2, dict(verified=True, existing=True)))
        self.batch['phase'] = 'selecting'
        with patch.object(server.jd_batches, 'atomic_json', side_effect=AssertionError('poll wrote to disk')):
            for _ in range(3):
                view = self.app.state()
                self.assertEqual(view['stats'], dict(sent=1, failed=1, uncertain=1, replied=1))
                self.assertEqual(view['run']['counts']['existing'], 1)
                self.assertEqual(view['run']['counts']['skipped'], 1)
                first = next(row for row in view['history'] if row['href'] == payload['href'])
                self.assertTrue(first['replied'])
                self.assertEqual(first['image_status'], 'confirmed')
                self.assertEqual(len(view['history']), 5)
        self.assertFalse(self.audit.exists())
        self.assertEqual(self.app.history.recent(), [])
        self.app.record_outcome(self.batch)
        self.assertEqual(DecisionLog(self.data).stats(), view['stats'])

    def test_echo_wait_is_not_an_uncertain_result_and_does_not_hide_earlier_results(self):
        def output():
            first = (0, dict(verified=False))
            second = (1, dict(verified=False))
            self.save(first)
            self.assertEqual(self.app.state()['stats']['uncertain'], 0)
            self.assertEqual(self.app.state()['history'], [])
            self.assertEqual(self.app.state()['run']['counts']['uncertain'], 0)
            self.save()  # A rejected click rolls back, without touching the ledger.
            self.assertEqual(self.app.state()['history'], [])
            self.save(first)
            yield self.result(0, 'SENT_UNVERIFIED (未读到全文回显)')
            self.save(first, second)
            self.assertEqual(self.app.state()['stats']['uncertain'], 1)
            self.assertEqual(self.app.state()['history'][0]['href'], self.jobs[0]['href'])
            self.save(first, (1, dict(verified=True)))
            self.assertEqual(self.app.state()['stats']['sent'], 1)
            yield self.result(1, 'SENT')
            self.assertEqual(self.app.history.stats(), dict(sent=1, failed=0, uncertain=1, replied=0))

        self.worker.stdout = output()
        self.app.forward_script(self.batch, 'send_batch.py', '--send')

    def test_worker_disappearing_after_click_is_uncertain_even_without_result(self):
        def output():
            self.save((0, dict(verified=False)))
            self.assertEqual(self.app.state()['stats']['uncertain'], 0)
            yield '[12:01:02] worker exiting\n'
            raise OSError('worker interrupted')

        self.worker.stdout = output()
        with self.assertRaises(OSError):
            self.app.forward_script(self.batch, 'send_batch.py', '--send')
        self.assertEqual(self.app.state()['stats']['uncertain'], 1)
        self.app.record_outcome(self.batch)
        self.assertEqual(self.app.history.stats()['uncertain'], 1)
        self.assertTrue(self.app.processed(self.jobs[0]))

    def test_full_denominator_and_current_run_replacement_beyond_history_limit(self):
        old = self.data / 'run-old'
        old.mkdir()
        server.jd_batches.atomic_json(old / 'sent.json', [
            dict(href=f'/job_detail/{i}.html', verified=True, sent_at='2020-01-01 00:00:00')
            for i in range(115)])
        self.app.history = DecisionLog(self.data)
        self.app.mark_reply(dict(run=old.name, href=self.jobs[0]['href'], replied=True))
        self.save((0, dict(verified=False)))
        self.app.record_outcome(self.batch)
        self.save((0, dict(verified=True, image_status='uncertain')), (1, dict(verified=True)))
        for _ in range(2):
            view = self.app.state()
            self.assertEqual(view['stats'], dict(sent=117, failed=0, uncertain=0, replied=1))
            self.assertEqual(len(view['history']), 100)
            self.assertEqual(len({(r['run'], r['href']) for r in view['history']}), 100)
        self.app.record_outcome(self.batch)
        self.assertEqual(DecisionLog(self.data).stats(), view['stats'])

    def test_url_variants_and_legacy_same_run_entries_survive_partial_review(self):
        href = self.jobs[0]['href']
        self.jobs[0]['href'] = href + '?lid=review'
        records = [dict(href='https://www.zhipin.com' + href + '?lid=source', verified=True),
                   dict(href='/job_detail/earlier.html', verified=True)]
        server.jd_batches.atomic_json(self.sent, records)
        self.app = server.Workbench()
        self.app.active_run = self.batch
        self.app.mark_reply(dict(run=self.batch['id'], href=self.jobs[0]['href'], replied=True))
        for _ in range(2):
            self.app.record_outcome(self.batch)
            for state in (self.app.state(), server.Workbench().state()):
                self.assertEqual(state['stats'], dict(sent=2, failed=0, uncertain=0, replied=1))
                self.assertEqual(sum(row.get('delivery_status') == 'sent' for row in state['history']), 2)
                self.assertEqual(sum(row['replied'] for row in state['history']), 1)
        self.assertEqual(json.loads(self.sent.read_text(encoding='utf-8')), records)

    def test_temporary_audit_error_does_not_abort_worker(self):
        self.worker.stdout = [self.result(0, 'FAIL_NO_INPUT'), self.result(1, 'SKIP_CLOSED')]
        with patch.object(server.jd_batches, 'atomic_json', side_effect=PermissionError):
            self.app.forward_script(self.batch, 'send_batch.py', '--send')
        self.worker.wait.assert_called_once()
        self.assertEqual(self.app.state()['stats']['failed'], 1)
        self.app.record_outcome(self.batch)
        self.assertEqual(DecisionLog(self.data).stats()['failed'], 1)

    def test_cannot_overwrite_unreadable_ledger_on_result(self):
        self.audit.write_text('[{"href":"unfinished', encoding='utf-8')
        self.worker.stdout = [self.result(0, 'FAIL_NO_INPUT')]
        self.app.forward_script(self.batch, 'send_batch.py', '--send')
        self.assertEqual(self.app.state()['stats']['failed'], 1)
        self.assertEqual(self.audit.read_text(encoding='utf-8'), '[{"href":"unfinished')
