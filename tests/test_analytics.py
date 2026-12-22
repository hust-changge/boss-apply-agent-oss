"""Offline fixtures for the report API. No browser, model or actual user data."""
import csv
from datetime import date, timedelta
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from workbench import analytics, reply_scan, server
from workbench.decisions import DecisionLog


def job(number, **fields):
    return {'href': f'/job_detail/{number}.html', **fields}


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server, 'DATA', self.root))
        self.app = server.Workbench.__new__(server.Workbench)
        self.app.lock = threading.RLock()
        self.app.history = DecisionLog(self.root, norm_href=server.common.norm_href)
        self.app.active_run = self.app.proc = self.app.proc_script = None
        self.folder = self.root / 'run-workbench-20260430-105000-af369a'
        self.folder.mkdir()
        self.addCleanup(analytics._archive.cache_clear)

    def write(self, name, *rows):
        path = self.folder / name
        text = '\n'.join(json.dumps(r) for r in rows) if name.endswith('.jsonl') else json.dumps(rows)
        path.write_text(text, encoding='utf-8')

    def report(self, **kwargs):
        return analytics.query(self.app, kwargs)

    def prepare_replies(self):
        self.app.session = {'connected': True}
        self.app.filters_status = 'idle'
        self.write('sent.json',
                   job(0, verified=True, company='样例', greeting='sample', sent_at='2020-01-01 07:10:00',
                       is_ai=True, loc='杭州'),
                   job(1, verified=True, company='其他', greeting='private-other', sent_at='2020-01-01 07:20:00',
                       is_ai=False, loc='杭州'),
                   job(2, verified=False, company='样例', greeting='pending', sent_at='2020-01-01 07:40:00'),
                   job(3, verified=True, existing=True, company='样例', greeting='existing', sent_at='2020-01-01 08:00:00'))
        self.app.history = DecisionLog(self.root, norm_href=server.common.norm_href)

    def test_identification_is_idempotent_and_manual_correction_survives_restart(self):
        self.prepare_replies()
        anchor = dict(status='snapshot', company='样 例', href='')
        result = dict(status='matched', key='current', replyTs=reply_scan.timestamp('2020-01-01 09:30:00'))
        with patch.object(reply_scan, '_read', side_effect=[anchor, result, anchor, anchor]) as read:
            self.assertEqual(self.app.scan_reply({}), {'status':'matched'})
            expression = read.call_args.args[0]
            self.assertIn('sample', expression)
            for private in ('private-other', '"pending"', '"existing"'):
                self.assertNotIn(private, expression)
            self.assertEqual(self.app.scan_reply({}), {'status':'already'})
            response = self.report(export=True)
            self.assertEqual(response['summary']['autoReplied'], 1)
            self.assertEqual(response['summary']['medianReplyMinutes'], 140)
            self.assertEqual(self.report(replySource='自动识别')['total'], 1)
            self.assertEqual(response['summary']['awaiting'], 1)
            self.assertEqual(response['charts']['rate_city'], [dict(label='杭州', sent=2, replied=1)])
            self.assertEqual(self.report(reply='已回复')['rows'][0]['replyTime'], '2020-01-01 09:30:00')
            self.assertEqual(self.report(reply=analytics.OVERDUE, variant='普通文案')['total'], 1)
            self.assertIn('自动识别', response['csv'])
            self.assertNotIn('sample', self.app.history.reply_file.read_text())
            self.app.mark_reply(dict(run=self.folder.name, href=job(0)['href'], replied=False))
            self.app.history = DecisionLog(self.root, norm_href=server.common.norm_href)
            self.assertEqual(self.app.scan_reply({}), {'status':'dismissed'})
            self.assertEqual(self.report()['summary']['replied'], 0)
            self.assertIsNone(self.report()['summary']['medianReplyMinutes'])
            self.assertEqual(self.report()['summary']['awaiting'], 2)

    def test_ambiguous_unknown_future_or_ineligible_reply_never_writes(self):
        self.prepare_replies()
        anchor = dict(status='snapshot', href=job(0)['href'], company='样例')
        for result in [dict(status='matched', key='other'), dict(status='matched', key='current', replyTs=1),
                       dict(status='matched', key='current', replyTs=10**16), dict(status='blocked')]:
            with patch.object(reply_scan, '_read', side_effect=[anchor, result]):
                self.assertNotEqual(self.app.scan_reply({})['status'], 'matched')
        original = self.folder
        self.folder = self.root / 'run-another'
        self.folder.mkdir()
        self.prepare_replies()
        with patch.object(reply_scan, '_read', return_value=anchor) as read:
            self.assertEqual(self.app.scan_reply({}), {'status':'ambiguous'})
            read.assert_called_once()
        (self.root / 'reply-marks.json').write_text(json.dumps([dict(run=original.name, href=job(0)['href'])]))
        self.app.history = DecisionLog(self.root, norm_href=server.common.norm_href)
        self.assertEqual(self.report()['summary']['replied'], 1)
        with patch.object(reply_scan, '_read') as read:
            self.app.session['connected'] = False
            self.assertEqual(self.app.scan_reply({}), {'status':'disconnected'})
            self.app.session['connected'] = True
            for mode, phase in [('live','sending'), ('demo','review')]:
                self.app.active_run = dict(mode=mode, phase=phase)
                with self.assertRaises(server.RequestError):
                    self.app.scan_reply({})
            read.assert_not_called()

    def test_funnel_uses_durable_stage_membership_and_one_primary_reason(self):
        self.write('pool.jsonl', *(job(n, company='同一家公司', city='杭州', query='Java') for n in range(9)),
                   job(2, query='不同关键词'))
        self.write('drops_titles.json', job(0, why='title_excluded'))
        self.write('cands.json', *(job(n) for n in range(1, 9)))
        self.write('jd_misses.jsonl', job(1))
        self.write('details.jsonl', *(job(n, jd='后端开发') for n in range(2, 8)))
        self.write('drops_jds.json', job(2, why='size<50 (0-20人)'))
        self.write('reviewed.json', *(job(n, salary='8-12K·13薪', hr_active='今日活跃') for n in range(3, 8)))
        self.write('decisions.json', job(3, score=42, status='匹配分低于 50'),
                   job(4, suitable=False, match_score=40, status='跳过：AI 不匹配'),
                   job(5, suitable=True, match_score=85, status='待发送', is_ai=True),
                   job(6, status='同公司已选其他岗位'))
        self.write('sent.json', job(5, href='https://www.zhipin.com/job_detail/5.html?lid=secret',
                                    verified=True, image_status='confirmed'))
        response = self.report()
        self.assertEqual(response['total'], 9)
        self.assertNotIn('secret', json.dumps(response))
        self.assertEqual([entry['value'] for entry in response['charts']['funnel']], [9, 6, 5, 1, 1])
        for key, value in dict(aiWritten=1, attempts=1, sent=1, imageConfirmed=1).items():
            self.assertEqual(response['summary'][key], value)
        self.assertEqual(response['options']['direction'], ['Java'])
        self.assertEqual(self.report(status='待补采')['total'], 1)
        self.assertEqual(self.report(reason='暂未读到详情')['total'], 1)
        self.assertEqual(self.report(reason='公司规模不符')['rows'][0]['href'], job(2)['href'])
        self.assertEqual(self.report(reason='同公司去重')['rows'][0]['href'], job(6)['href'])
        self.assertEqual(self.report(reason='AI 判断不匹配')['total'], 1)
        self.assertEqual(self.report(city='杭州', reason='匹配分低于门槛')['total'], 1)
        self.assertEqual(self.report(salary='月薪 5–9K')['total'], 5)
        self.assertEqual(self.report(q='同一家', status='已发送')['total'], 1)
        self.assertEqual(self.report(funnel='通过规则')['total'], 5)
        self.assertEqual(sum(item['value'] for item in response['charts']['reason']), 8)
        for chart in ('city', 'salary', 'reason', 'status', 'funnel', 'image', 'direction'):
            for item in response['charts'][chart]:
                self.assertEqual(self.report(**{chart: item['key']})['total'], item['value'])

    def test_unscored_candidates_and_ai_drafts_are_counted_without_a_review_record(self):
        self.write('decisions.json',
                   job(0, status='待发送', is_ai=True, greeting='已写好的文案'),
                   job(1, status='待发送', is_ai=True, greeting='发送并获得确认'),
                   job(2, status='生成中断', is_ai=True, greeting=' '),
                   job(3, status='待发送', is_ai=False, greeting='本地模板'),
                   job(4, status='跳过：文案校验未通过', problem='校验错误', is_ai=False),
                   job(5, status='待发送', is_ai=True, greeting='已被替换的初稿'))
        self.write('sent.json', job(1, verified=True, is_ai=True),
                   job(5, verified=True, is_ai=False, greeting='普通文案'),
                   job(6, verified=True, is_ai=True))
        result = self.report(export=True)
        self.assertEqual(result['summary']['candidates'], 6)
        self.assertEqual(result['summary']['aiWritten'], 3)
        self.assertEqual(result['summary']['sent'], 3)
        self.assertEqual(self.report(status='待发送')['summary']['aiWritten'], 1)
        self.assertEqual(self.report(reason='文案校验未通过')['rows'][0]['status'], '未处理')
        self.assertEqual({r['href'] for r in result['rows'] if r['is_ai']}, {job(n)['href'] for n in (0, 1, 6)})
        self.assertFalse({'aiReviewed', 'aiPassed'} & result['summary'].keys())
        self.assertNotIn('score', result['charts'])
        self.assertNotIn('score', result['options'])
        for r in result['rows']:
            self.assertFalse({'score', 'match_score', 'suitable'} & r.keys())
        csv_rows = list(csv.DictReader(io.StringIO(result['csv'])))
        self.assertEqual(sum(row['AI 已撰写'] == '是' for row in csv_rows), 3)
        self.assertFalse({'规则分', 'AI 匹配分'} & csv_rows[0].keys())
        self.assertNotIn('已写好的文案', result['csv'])

    def test_many_rows_shared_filters_pagination_reply_marks_and_csv_formula_safety(self):
        self.write('sent.json', *(job(n, verified=True, company=' \t=3+5', title='+cmd',
                                       loc='上海·浦东', greeting='私密消息') for n in range(123)))
        self.write('decisions.json', job(0, jd='私密内容', token='private-key', status='待发送'))
        self.app.history = DecisionLog(self.root, norm_href=server.common.norm_href)
        self.app.mark_reply(dict(run=self.folder.name, href=job(0)['href'], replied=True))
        response = self.report(page=7, pageSize=20, export=True)
        self.assertEqual(len(response['rows']), 3)
        self.assertEqual(response['summary']['sent'], 123)
        self.assertEqual(response['summary']['replied'], 1)
        self.assertNotIn('private-key', json.dumps(self.report(page=1)))
        self.assertNotIn('私密', response['csv'])
        csv_rows = list(csv.DictReader(io.StringIO(response['csv'])))
        self.assertEqual(len(csv_rows), 123)
        self.assertTrue(csv_rows[0]['公司'].startswith("'"))
        self.assertTrue(csv_rows[0]['岗位'].startswith("'"))
        self.assertEqual(self.report(page=20, pageSize=10)['page'], 13)
        self.assertEqual(self.report(city='上海')['total'], 123)
        self.assertEqual(self.report(city='杭州', export=True)['csv'].count('\n'), 1)

    def test_current_worker_provisional_click_and_definitive_result(self):
        self.app.active_run = dict(id=self.folder.name, mode='live', phase='sending', counts={},
                                   candidates=[job(0, status='待发送', company='测试', is_ai=True, greeting='问候')])
        self.app.proc_script = 'send_batch.py'
        self.app.proc = object()
        self.write('sent.json', job(0, verified=False))
        pending = self.report(run='current')
        self.assertEqual(pending['summary']['uncertain'], 0)
        self.assertEqual(pending['summary']['aiWritten'], 1)
        self.assertEqual(pending['rows'][0]['status'], '待发送')
        self.write('sent.json', job(0, verified=True, image_status='uncertain'))
        confirmed = self.report(run='current')
        self.assertEqual(confirmed['summary']['sent'], 1)
        self.assertEqual(confirmed['summary']['aiWritten'], 1)
        self.assertEqual(confirmed['summary']['imageUncertain'], 1)
        self.assertEqual(self.app.active_run['candidates'][0]['status'], '待发送')
        self.write('sent.json', job(0, verified=False))
        self.app.proc = None
        self.assertEqual(self.report()['summary']['uncertain'], 1)
        self.assertFalse((self.folder / 'decisions.json').exists())

    def test_pending_and_same_company_cards_are_not_rejections_or_attempts(self):
        self.app.config = dict(one_job_per_company_per_round=True)
        self.app.active_run = dict(id=self.folder.name, mode='live', phase='paused', counts={},
                                   candidates=[job(0, status='待筛选', company='示例')])
        self.write('cands.json', job(0, company='示例'), job(1, company='示例'), job(2, company='其他'))
        result = self.report()
        self.assertEqual(result['summary']['attempts'], 0)
        self.assertEqual(result['total'], 3)
        self.assertEqual(self.report(status='筛选未通过')['total'], 0)
        self.assertEqual(self.report(status='待补采')['total'], 1)
        self.assertEqual(self.report(reason='同公司去重')['rows'][0]['href'], job(1)['href'])
        self.app.config['one_job_per_company_per_round'] = False
        self.assertEqual(self.report(status='待补采')['total'], 2)

    def test_dates_and_separate_batches_and_cache_invalidated(self):
        today = date.today()
        week = (today - timedelta(days=7)).isoformat()
        self.write('sent.json', job(0, sent_at=week + ' 15:00:00', verified=True))
        earlier = self.folder.name
        self.folder = self.root / 'run-another'
        self.folder.mkdir()
        self.write('sent.json', job(0, sent_at=today.isoformat() + ' 02:30:00', verified=True))
        self.assertEqual(self.report(period='today')['total'], 1)
        self.assertEqual(self.report(period='7d')['total'], 1)
        self.assertEqual(self.report(period='30d')['total'], 2)
        self.assertEqual(self.report(day=week)['rows'][0]['run'], earlier)
        self.assertEqual(self.report(period='custom', start=week, end=week)['total'], 1)
        self.assertEqual(self.report(run=earlier)['total'], 1)
        self.assertEqual(self.report(run='current')['total'], 0)
        self.assertEqual(self.report(run='../elsewhere')['total'], 0)
        self.write('sent.json', job(0, verified=True), job(1, verified=False))
        self.assertEqual(self.report()['total'], 3)
        self.assertEqual(self.report()['summary']['uncertain'], 1)
        self.assertEqual(self.report(period='today')['total'], 0)

    def test_demo_excludes_all_live_data_and_never_counts_real_sends(self):
        self.write('sent.json', job(1, verified=True))
        self.app.active_run = dict(id='demo-20260824-001000-ab1234', mode='demo', phase='done', counts={},
                                   candidates=[job(2, status='演示完成', title='演示', is_ai=True, greeting='模拟')])
        report = self.report()
        self.assertTrue(report['demo'])
        self.assertEqual(report['runs'], [self.app.active_run['id']])
        self.assertEqual(report['total'], 1)
        self.assertEqual(report['summary']['sent'], 0)
        self.assertEqual(report['summary']['aiWritten'], 0)
        self.assertEqual(report['rows'][0]['status'], '演示完成')
        self.assertEqual(self.report(run=self.folder.name)['total'], 0)

    def test_log_errors_and_image_results_do_not_double_count_attempts(self):
        self.write('sent.json', job(1, existing=True), job(2, verified=False),
                   job(3, verified=True, image_status='skipped'), job(4, verified=True, image_status='confirmed'))
        (self.folder / 'sent.log').write_text(''.join(
            f"[11:40:30] JOB_RESULT {job(i)['href']} {outcome}\n"
            for i, outcome in [(5, 'SKIP_CLOSED'), (6, 'FAIL_NO_INPUT'), (7, 'CAPTCHA_STOP')]), encoding='utf-8')
        report = self.report()
        self.assertEqual(report['total'], 6)
        self.assertEqual(report['summary']['attempts'], 4)
        self.assertEqual(report['summary']['failed'], 1)
        self.assertEqual(report['summary']['uncertain'], 1)
        self.assertEqual(report['summary']['existing'], 1)
        self.assertEqual(report['summary']['skipped'], 1)
        self.assertEqual(report['summary']['imageSkipped'], 1)
        self.assertEqual(self.report(image='图片已确认')['total'], 1)

    def test_malformed_inputs_and_partial_file(self):
        (self.folder / 'pool.jsonl').write_text('{"href":"/job_detail/good.html"}\n{"href":"/job', encoding='utf-8')
        self.assertEqual(self.report()['total'], 1)
        for kwargs in (dict(period='custom'), dict(period='custom', start='2025-01-01', end='2024-01-01'),
                       dict(q=[]), dict(funnel='not-a-stage'), dict(pageSize=0), dict(page=False)):
            with self.assertRaises(ValueError):
                self.report(**kwargs)

    def test_http_report_requires_token_and_excludes_raw_candidate_fields(self):
        self.app.csrf = 'test-token'
        self.write('sent.json', job('a', secrets='not-public', greeting='模拟文案'))
        with server.WorkbenchServer(('127.0.0.1', 0), server.WebHandler) as http:
            http.app = self.app
            thread = threading.Thread(target=http.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
            thread.start()
            try:
                for token, data, status in [('', {}, 403), (self.app.csrf, {'page': -1}, 400),
                                            (self.app.csrf, {'export': True}, 200)]:
                    connection = HTTPConnection(*http.server_address, timeout=3)
                    self.addCleanup(connection.close)
                    connection.request('POST', '/api/analytics', json.dumps(data),
                                       {'Content-Type': 'application/json', 'X-Workbench-Token': token})
                    response = connection.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, status)
                    self.assertNotIn(b'not-public', body)
                report = json.loads(body)
                self.assertEqual(report['summary']['imageUnknown'], 1)
                self.assertEqual(report['rows'][0]['greeting'], '模拟文案')
                self.assertNotIn('模拟文案', report['csv'])
            finally:
                http.shutdown()
                thread.join(1)
