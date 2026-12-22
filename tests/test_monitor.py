"""Dashboard progress events must not determine delivery outcomes."""
import threading
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from workbench import monitor, server


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.run_state = dict(id='demo', mode='demo', phase='sending', candidates=[], counts={'sent': 0})

    def snapshot(self):
        copy = deepcopy(self.run_state)
        monitor.present(copy)
        return copy

    @patch('workbench.monitor.time.time')
    def test_elapsed_excludes_pause_and_repeated_stop(self, now):
        run = self.run_state
        now.return_value = 100
        monitor.start(run)
        now.return_value = 108
        self.assertEqual(self.snapshot()['elapsed'], 8)
        run['phase'] = 'paused'
        monitor.stop(run)
        now.return_value = 500
        monitor.stop(run)
        self.assertEqual(self.snapshot()['elapsed'], 8)
        run['phase'] = 'sending'
        monitor.start(run)
        now.return_value = 504
        monitor.mark(run, 'echo')
        run['phase'] = 'done'
        monitor.stop(run)
        self.assertEqual((run['startedAt'], run['elapsed'], run['finishedAt']), (100, 12, 504))
        self.assertNotIn('action', self.snapshot())

    @patch('workbench.monitor.time.time')
    def test_gap_countdown_is_presentation_only(self, now):
        now.return_value = 10
        monitor.event(self.run_state, 'RUN_EVENT {"stage":"gap","seconds":30}')
        now.return_value = 20.5
        self.assertEqual(self.snapshot()['action']['remaining'], 20)
        self.assertEqual(self.run_state['action']['until'], 40)
        self.run_state['phase'] = 'paused'
        self.assertNotIn('remaining', self.snapshot()['action'])
        self.run_state['phase'] = 'sending'
        now.return_value = 45
        self.assertEqual(self.snapshot()['action']['remaining'], 0)
        self.assertEqual(self.snapshot()['counts']['sent'], 0)

    def test_ignore_invalid_events_and_remove_link_parameters(self):
        monitor.event(self.run_state,
                      'RUN_EVENT {"stage":"image","href":"/job/1?test=1","title":"开发","greeting":"hello"}')
        for invalid in ['oops', 'null', '{"stage":[]}', '{"stage":"sent"}']:
            monitor.event(self.run_state, monitor.EVENT_PREFIX + invalid)
        self.assertEqual(self.snapshot()['action'], dict(stage='image', label=monitor.LABELS['image'],
                                                         href='/job/1', title='开发'))
        self.assertEqual(self.snapshot()['counts']['images'], 0)

    def test_count_simulation_images_and_attempts_separately(self):
        self.run_state['candidates'] = [
            dict(status='待发送'), dict(status='演示完成'), dict(delivery_status='failed'),
            dict(delivery_status='sent', image_status='confirmed'),
            dict(delivery_status='sent', image_status='uncertain'),
            dict(delivery_status='sent', image_status='skipped'),
        ]
        self.run_state['counts']['sent'] = 3
        self.assertEqual(self.snapshot()['counts'], dict(sent=3, processed=5, queued=1, simulated=1,
                                                         images=1, imageUncertain=1, imageSkipped=1))

    @patch('workbench.server.subprocess.Popen')
    def test_subprocess_actions_do_not_create_send_results_or_log_raw_events(self, popen):
        app = Mock(lock=threading.RLock(), pause_requested=False)
        process = popen.return_value.__enter__.return_value
        process.stdout = ['RUN_EVENT {"stage":"details","company":"测试公司"}\n', 'JD_SAVED 1\n']
        process.wait.return_value = 0
        server.Workbench.forward_script(app, self.run_state, 'fetch_jd.py')
        app.sync_candidates.assert_called_once_with(self.run_state)
        app.add_log.assert_called_once_with(self.run_state, 'JD_SAVED 1\n')
        app.record_job_result.assert_not_called()
        self.assertEqual(self.run_state['action']['company'], '测试公司')
