"""Offline tests of bounded JD collection, checkpoints and manual verification."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / '.claude' / 'skills' / 'boss-zhipin-apply' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import fetch_jd as fetch  # noqa: E402


def posting(number, company):
    return dict(href=f'/job_detail/test-{number}.html', company=company, title='后端开发实习生',
                loc='武汉', tags=['实习'], priority=10 - number)


class BatchFetch(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cands = [posting(1, '示例甲'), posting(2, '示例甲'), posting(3, '示例乙')]
        (self.directory / 'cands.json').write_text(json.dumps(self.cands), encoding='utf-8')
        self.cfg = dict(pace=dict(tab_wait_seconds=1, extra_wait_seconds=0,
                                  rest_every=2, rest_seconds=5, detail_tabs=2),
                        jd_shell_words='(?!)', jd_hard_reject='(?!)',
                        campus_signals='实习', one_job_per_company_per_round=True)
        self.enterContext(patch.object(fetch, 'run_dir', return_value=self.directory))
        self.enterContext(patch.object(fetch, 'load_config', return_value=self.cfg))
        self.sent = self.enterContext(patch.object(fetch.common, 'all_sent_hrefs', return_value=set()))
        self.ledger = self.enterContext(patch.object(fetch.common, 'ledger_companies', return_value=set()))
        self.list_js = self.enterContext(patch.object(fetch.common, 'js', side_effect=AssertionError('no browser')))
        self.activate = self.enterContext(patch.object(fetch.common, 'activate'))
        self.probe = self.enterContext(patch.object(fetch, 'probe', return_value=(True, '2')))
        self.new = self.enterContext(patch.object(fetch, 'new_tab', return_value=4))
        self.nav = self.enterContext(patch.object(fetch, 'tab_nav', return_value=SimpleNamespace(returncode=0)))
        self.close = self.enterContext(patch.object(fetch, 'close_tabs', return_value=1))
        self.show = self.enterContext(patch.object(fetch, 'show_tab'))
        self.enterContext(patch.object(fetch, 'browser_label', return_value='Mock'))
        self.js = self.enterContext(patch.object(fetch, 'js_tab', side_effect=self.page))
        self.sleep = self.enterContext(patch.object(fetch.time, 'sleep'))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))

    def page(self, *_args, **_kwargs):
        return json.dumps(dict(title='实习', jd='开发 Python 应用。', size='100-499人',
                               path=self.nav.call_args.args[1].removeprefix(fetch.BASE)))

    def call(self, *args):
        with patch.object(sys, 'argv', ['fetch_jd.py', '--run', 'isolated', *args]):
            fetch.main()

    def details(self):
        return fetch.read_jsonl(self.directory / 'details.jsonl')

    def remaining(self):
        return fetch.remaining(self.directory, self.cfg)

    def test_serial_limit_company_and_resume(self):
        self.assertEqual(self.remaining(), 3)
        self.call('--tabs', '3', '--limit', '2')
        self.new.assert_called_once()
        self.assertEqual([c.args[0] for c in self.nav.call_args_list], [4, 4])
        self.assertEqual([r['href'] for r in self.details()], [self.cands[i]['href'] for i in (0, 2)])
        self.assertTrue(all(r['source'] == 'detail' and r['fetched_at'] > 0 for r in self.details()))
        self.assertEqual(self.output.getvalue().count('JD_SAVED'), 2)
        self.assertEqual(self.remaining(), 0)
        self.call('--limit', '1')
        self.probe.assert_called_once()
        self.new.assert_called_once()

    def test_no_scheduled_break_across_30_visits_by_default(self):
        self.cfg['pace'] = dict(tab_wait_seconds=1, extra_wait_seconds=0)
        cards = [posting(i, f'示例{i}') for i in range(31)]
        (self.directory / 'cands.json').write_text(json.dumps(cards), encoding='utf-8')
        self.call('--limit', '30')
        self.call('--limit', '1')
        self.assertEqual(len(self.details()), 31)
        self.assertEqual(sum(c.args[0] for c in self.sleep.call_args_list), 31)
        self.assertNotIn('休息', self.output.getvalue())
        self.assertFalse((self.directory / 'jd_visits.txt').exists())

    def test_zero_rest_ignores_previous_run_counter(self):
        self.cfg['pace'].update(rest_every=0, rest_seconds=0)
        counter = self.directory / 'jd_visits.txt'
        counter.write_text('30', encoding='ascii')
        self.call('--stop-on-match')
        self.assertEqual(len(self.details()), 1)
        self.sleep.assert_called_once_with(1)
        self.assertNotIn('休息', self.output.getvalue())
        self.assertEqual(counter.read_text(encoding='ascii'), '30')

    def test_deferred_company_can_still_pass_if_first_closed(self):
        self.js.side_effect = [
            json.dumps(dict(title='不可用', closed=True, path=self.cands[0]['href'])),
            json.dumps(dict(title='实习', jd='任务乙', path=self.cands[2]['href'])),
            json.dumps(dict(title='实习', jd='任务甲', path=self.cands[1]['href'])),
        ]
        self.call('--limit', '3')
        self.assertEqual([r['href'] for r in self.details()], [self.cands[i]['href'] for i in (0, 2, 1)])
        self.assertEqual(self.remaining(), 0)

    def test_target_cli_compatibility(self):
        self.call('--target', '1')
        self.assertEqual(len(self.details()), 1)
        self.call('--target', '1')
        self.nav.assert_called_once()
        self.assertEqual(self.remaining(), 1)

    def test_stop_on_match_ignores_old_matches_and_continues_past_closed_jobs(self):
        self.cfg['one_job_per_company_per_round'] = False
        self.cands.append(posting(4, '示例丙'))
        (self.directory / 'cands.json').write_text(json.dumps(self.cands), encoding='utf-8')
        self.call('--stop-on-match')
        self.assertEqual(len(self.details()), 1)
        self.js.side_effect = [
            json.dumps(dict(title='已关闭', closed=True, path=self.cands[1]['href'])),
            json.dumps(dict(title='实习', jd='开发 Python 应用。', path=self.cands[2]['href'])),
        ]
        self.call('--stop-on-match')
        self.assertEqual([r['href'] for r in self.details()], [c['href'] for c in self.cands[:3]])
        self.assertEqual(self.remaining(), 1)
        self.assertEqual(sum(c.args[0] for c in self.sleep.call_args_list), 8)  # 3 page waits + 1 rest
        self.close.assert_called_with([4], [])

    def test_stop_on_match_normalizes_shortlist_links(self):
        match = {**self.cands[0], 'href': fetch.BASE + self.cands[0]['href'] + '?lid=test'}
        with patch.object(fetch.rule_filter, 'shortlist', side_effect=[([],), ([match],)]):
            self.call('--stop-on-match', '--target', '3')
        self.nav.assert_called_once()
        self.assertEqual(self.remaining(), 1)

    def test_miss_does_not_occupy_the_next_limit_or_count_as_completed(self):
        self.js.side_effect = None
        self.js.return_value = json.dumps(dict(title='实习', path=self.cands[0]['href'], jd='  '))
        self.call('--limit', '1')
        self.nav.assert_called_once()
        self.assertEqual(self.details(), [])
        self.assertEqual(self.remaining(), 2)
        self.assertIn('JD_MISS', self.output.getvalue())
        self.assertIn('岗位详情加载超时', self.output.getvalue())
        self.js.side_effect = self.page
        self.call('--limit', '1')
        self.assertNotEqual(self.details()[0]['href'], self.cands[0]['href'])

    def test_old_empty_row_retry_and_wrong_tab_not_cached(self):
        fetch.append_jsonl(self.directory / 'details.jsonl', [dict(href=self.cands[0]['href'], jd='')])
        self.assertEqual(self.remaining(), 3)
        self.js.side_effect = None
        self.js.return_value = json.dumps(dict(title='实习', path='/other', jd='错误岗位'))
        self.call('--limit', '1')
        self.assertEqual(self.details()[0]['jd'], '')
        self.assertEqual(len(self.details()), 1)
        self.assertEqual(self.remaining(), 2)

    def test_challenge_keeps_tab_and_saves_only_previous_jd(self):
        self.js.side_effect = [
            json.dumps(dict(title='实习', jd='合格', path=self.cands[0]['href'])),
            json.dumps(dict(title='安全验证')),
        ]
        with self.assertRaises(SystemExit) as stopped:
            self.call('--limit', '3')
        self.assertEqual(stopped.exception.code, 3)
        self.assertEqual(len(self.details()), 1)
        self.assertEqual(self.remaining(), 1)
        self.show.assert_called_once_with(4)
        self.close.assert_called_once_with([4], [4])
        self.assertEqual(fetch.pace_factor(self.directory), 2)
        self.assertEqual(self.nav.call_count, 2)
        self.assertFalse((self.directory / 'jd_misses.jsonl').exists())
        self.sleep.reset_mock()
        self.js.side_effect = self.page
        self.call('--limit', '1')  # Simulate a later user-requested restart.
        self.assertEqual(sum(c.args[0] for c in self.sleep.call_args_list), 12)  # rest 5×2 + wait 1×2
        self.assertEqual(len(self.details()), 2)

    def test_pause_before_browser_and_during_wait(self):
        stop = self.directory / '.pause'
        stop.touch()
        self.call('--stop-file', str(stop))
        self.probe.assert_not_called()
        stop.unlink()
        self.sleep.side_effect = lambda *_: stop.touch()
        self.js.side_effect = None
        self.js.return_value = ''
        self.call('--stop-file', str(stop))
        self.assertEqual(self.nav.call_count, 1)
        self.assertEqual(self.remaining(), 3)
        self.assertEqual(self.details(), [])
        self.close.assert_called_once_with([4], [])

    def test_verification_path_with_empty_title_never_counts_as_miss(self):
        for path in ('/web/user/safe/verify-slider', '/web/passport/zp/verify.html',
                     '/web/passport/zp/security', '/security-check'):
            self.assertTrue(fetch.needs_verification({'path': path, 'title': ''}))
        self.js.side_effect = None
        self.js.return_value = json.dumps({'path': '/web/passport/zp/verify.html', 'title': ''})
        with self.assertRaises(SystemExit) as stopped:
            self.call('--limit', '3')
        self.assertEqual(stopped.exception.code, 3)
        self.nav.assert_called_once()
        self.js.assert_called_once()
        self.close.assert_called_once_with([4], [4])
        self.assertEqual(self.remaining(), 3)
        self.assertFalse(self.details())
        self.assertFalse((self.directory / 'jd_misses.jsonl').exists())

    def test_job_titles_containing_verification_are_not_challenges(self):
        titles = ['AI应用验证实习生', '安全验证工程师 - BOSS直聘']
        self.js.side_effect = [
            json.dumps(dict(title=title, path=self.cands[i]['href'], jd='开发 Python 应用。'))
            for title, i in zip(titles, [0, 2])
        ]
        self.call('--limit', '2')
        self.assertEqual(len(self.details()), 2)
        self.assertFalse(any(fetch.needs_verification({'title': title}) for title in titles))
        self.assertEqual(fetch.pace_factor(self.directory), 1)

    def test_login_and_loading_keep_job_pending_without_changing_pace(self):
        for signal, code, attempts in [({'path': '/web/user/login'}, 4, 1), ({'guard': 'loading'}, 5, 3)]:
            with self.subTest(signal=signal):
                self.js.reset_mock()
                self.js.side_effect = [json.dumps(signal)] * attempts
                with self.assertRaises(SystemExit) as stop:
                    self.call('--limit', '2')
                self.assertEqual(stop.exception.code, code)
                self.assertEqual(self.js.call_count, attempts)
                self.assertEqual(self.remaining(), 3)
                self.assertEqual(fetch.pace_factor(self.directory), 1)
                self.assertFalse((self.directory / 'jd_misses.jsonl').exists())
                self.close.assert_called_with([4], [4])

    def test_loading_page_can_resolve_without_navigating_again(self):
        self.js.side_effect = [
            json.dumps(dict(title='请稍候…', path=self.cands[0]['href'], jd='加载中')),
            json.dumps(dict(title='正常岗位', path=self.cands[0]['href'], jd='开发 Python 应用。')),
        ]
        self.call('--limit', '1')
        self.nav.assert_called_once()
        self.assertEqual(self.details()[0]['jd'], '开发 Python 应用。')

    def test_failed_navigation_never_reads_stale_dom(self):
        self.nav.return_value = SimpleNamespace(returncode=1)
        with self.assertRaises(SystemExit) as stopped:
            self.call('--limit', '1')
        self.assertEqual(stopped.exception.code, 2)
        self.js.assert_not_called()
        self.assertEqual(self.remaining(), 3)

    def listing(self):
        self.cands[0]['list_panel'] = True
        (self.directory / 'cands.json').write_text(json.dumps(self.cands), encoding='utf-8')
        return dict(href=self.cands[0]['href'], jd='负责 Python 接口开发和测试，配合产品完成交付。' * 4,
                    size='100-499人', hr_active='刚刚活跃')

    def test_list_card_selected_once_without_extra_navigation(self):
        row = self.listing()
        self.list_js.side_effect = [
            json.dumps(dict(state='clicked', detail={'jd': '上一个岗位'})),
            json.dumps(dict(state='ready', detail={**row, 'jd': '上一个岗位'})),
            json.dumps(dict(state='ready', detail=row)),
        ]
        self.call('--limit', '1')
        self.new.assert_not_called()
        self.nav.assert_not_called()
        self.assertEqual([call.args[0].endswith(', true)') for call in self.list_js.call_args_list], [True, False, False])
        [detail] = self.details()
        self.assertEqual((detail['source'], detail['jd'], detail['hr_active']), ('list', row['jd'], '刚刚活跃'))
        self.assertEqual(self.remaining(), 1)

    def test_visible_list_reused_without_click_or_new_tab(self):
        self.list_js.side_effect = [json.dumps(dict(state='ready', detail=self.listing()))]
        self.call('--limit', '1')
        self.assertEqual(self.details()[0]['source'], 'list')
        self.new.assert_not_called()
        self.list_js.assert_called_once()

    def test_incomplete_after_click_never_opens_second_page(self):
        row = self.listing()
        self.list_js.side_effect = [json.dumps(dict(state='clicked'))] + [
            json.dumps(dict(state='ready', detail={**row, 'href': self.cands[1]['href']}))] * 3
        self.call('--limit', '1')
        self.nav.assert_not_called()
        self.assertFalse(self.details())
        self.assertEqual(self.remaining(), 2)

    def test_list_no_longer_present_uses_one_detail_page(self):
        self.listing()
        self.list_js.side_effect = [json.dumps(dict(state='unavailable'))]
        self.call('--limit', '1')
        self.nav.assert_called_once()
        self.assertEqual(self.details()[0]['source'], 'detail')

    def test_list_verification_before_or_after_click_pauses_without_retry(self):
        self.listing()
        for prefix in ([], [json.dumps(dict(state='clicked'))]):
            self.list_js.side_effect = prefix + [json.dumps(dict(state='unavailable', path='/web/passport/zp/verify'))]
            with self.assertRaises(SystemExit) as stop:
                self.call('--limit', '1')
            self.assertEqual(stop.exception.code, 3)
            self.assertEqual(self.remaining(), 3)
            self.assertFalse(self.details())
        self.new.assert_not_called()
        self.assertEqual(self.activate.call_count, 2)

    def test_guarded_panel_never_falls_back_to_a_detail_visit(self):
        self.listing()
        for signal, code, attempts in [('verification', 3, 1), ('login', 4, 1), ('loading', 5, 3)]:
            with self.subTest(signal=signal):
                self.list_js.reset_mock()
                self.list_js.side_effect = [json.dumps({'guard': signal})] * attempts
                with self.assertRaises(SystemExit) as stop:
                    self.call('--limit', '1')
                self.assertEqual(stop.exception.code, code)
                self.assertEqual(self.list_js.call_count, attempts)
                self.assertEqual(self.remaining(), 3)
                self.new.assert_not_called()

    def test_loading_after_panel_click_does_not_repeat_click(self):
        row = self.listing()
        self.list_js.side_effect = [
            json.dumps(dict(state='clicked', title='请稍候')),
            json.dumps(dict(guard='loading')),
            json.dumps(dict(state='ready', detail=row)),
        ]
        self.call('--limit', '1')
        self.assertEqual([call.args[0].endswith(', true)') for call in self.list_js.call_args_list], [True, False, False])
        self.assertEqual(self.details()[0]['jd'], row['jd'])
        self.new.assert_not_called()

    def test_refresh_ledger_between_groups_before_visits(self):
        self.ledger.return_value = {self.cands[0]['company']}
        self.assertEqual(self.remaining(), 1)
        self.sent.return_value = {self.cands[2]['href']}
        self.call('--limit', '1')
        self.assertEqual(self.remaining(), 0)
        self.new.assert_not_called()
        self.probe.assert_not_called()

    def test_online_first_then_unknown_and_filter_inactive(self):
        self.cands[0]['hr_active'] = '半年前活跃'
        self.cands[2]['hr_active'] = '在线'
        (self.directory / 'cands.json').write_text(json.dumps(self.cands), encoding='utf-8')
        self.assertEqual(self.remaining(), 3)
        (self.directory / 'local_filters.json').write_text('{"exclude_inactive_hr":true}', encoding='utf-8')
        self.assertEqual(self.remaining(), 2)
        self.call('--limit', '2')
        self.assertEqual([r['href'] for r in self.details()], [self.cands[i]['href'] for i in (2, 1)])
