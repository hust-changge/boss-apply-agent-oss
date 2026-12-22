"""Optional integration tests. Only the temporary loopback workbench is accessible."""
import json
import re
import threading
import time
import unittest
from unittest.mock import Mock, patch

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

if __package__:
    from . import test_workbench as fixtures
else:
    import test_workbench as fixtures
from workbench import server


@unittest.skipUnless(sync_playwright, 'Optional Playwright dependency')
class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(channel='chrome', headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.fixture = fixtures.WorkbenchTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        app = self.app = self.fixture.app
        app.session['connected'] = True
        self.enterContext(patch.object(server.common, 'BACKEND', 'chrome'))
        for name in ('ensure_login', 'check_login', 'forward_script', 'open_boss'):
            setattr(app, name, Mock(side_effect=AssertionError('no external operations')))
        http = self.enterContext(server.WorkbenchServer(('127.0.0.1', 0), server.WebHandler))
        http.app = app
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.shutdown)
        self.url = 'http://127.0.0.1:%d/' % http.server_port
        page = self.page = self.browser.new_page()
        self.addCleanup(page.close)
        self.errors = []
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        page.on('dialog', self.unexpected_dialog)
        page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(self.url)
                   else route.abort())
        page.set_default_timeout(5000)
        self.loc = page.locator

    def tab(self, section):
        # Settings show one section at a time; the checklist on the left switches it.
        self.loc('#setup-list .setup-item[data-target="%s"]' % section).click()

    def unexpected_dialog(self, dialog):
        self.errors.append('Unexpected dialog: ' + dialog.message)
        dialog.dismiss()

    def test_monitor_drilldown_and_automatic_reply_controls(self):
        run = self.app.new_run('live', 'done')
        run['candidates'] = [dict(fixtures.JOB, href='/job_detail/%s.html' % i) for i in range(2)]
        run['elapsed'] = 120
        folder = self.fixture.data / run['id']
        server.jd_batches.atomic_json(folder / 'sent.json', [
            dict(r, verified=i == 0, sent_at='2020-02-03 12:00:00', greeting='问候')
            for i, r in enumerate(run['candidates'])])
        self.app.history = server.DecisionLog(self.fixture.data, norm_href=server.common.norm_href)
        target = run['id'], run['candidates'][0]['href']
        with patch.object(server.reply_scan, 'scan', return_value=('matched', target, None)) as scan:
            self.page.goto(self.url + '#run')
            loc = self.loc
            expect(loc('#run-sync')).to_contain_text('同步于')
            expect(loc('#run-efficiency')).to_contain_text('50.0%')
            loc('#issue-text').click()
            expect(loc('#an-status')).to_have_value('待核验')
            expect(loc('#an-records tr')).to_have_count(1)
            loc('#an-reset').click()
            expect(loc('#an-records tr')).to_have_count(2)
            scan.assert_not_called()
            loc('#an-watch').click()
            expect(loc('#an-scan-result')).to_contain_text('已记录一条新回复')
            expect(loc('#an-summary')).to_contain_text('自动识别 1')
            loc('[data-pane=replies]').click()
            expect(loc('[data-chart=rate_city]')).to_contain_text('1 / 1')
            loc('[data-chart=reply] button').first.click()
            expect(loc('#an-records tr')).to_have_count(1)
            loc('.primary-nav [data-page=run]').click()
            expect(loc('#an-watch')).to_have_attribute('aria-pressed', 'false')
            scan.assert_called_once()

    def test_shared_scanner_in_local_scope_only(self):
        chat = self.browser.new_page(offline=True)
        self.addCleanup(chat.close)
        html = '''<div class="chat-container"><div class="chat-header"><span class="company">示例公司</span></div>
          <ul class="chat-record">
            <li class="message-item item-myself"><span class="message-content">问候</span></li>
            <li class="message-item item-friend"><span class="message-content">回复</span></li></ul></div>'''
        chat.route('**/*', lambda route: route.fulfill(body=html, content_type='text/html; charset=utf-8'))
        chat.goto('https://www.zhipin.com/web/geek/chat')
        folder = self.fixture.data / 'run-test'
        server.jd_batches.atomic_json(folder / 'sent.json', [
            dict(fixtures.JOB, verified=True, sent_at='2020-02-03 12:00:00', greeting='问候')])
        self.app.history = server.DecisionLog(self.fixture.data, norm_href=server.common.norm_href)
        with patch.object(server.reply_scan, '_read', side_effect=lambda expr, safari: json.loads(chat.evaluate(expr))):
            self.assertEqual(self.app.scan_reply({}), {'status':'matched'})
            self.assertEqual(chat.evaluate('typeof globalThis.__bossReplyScan'), 'undefined')

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.fixture.request.assert_not_called()
        self.app.forward_script.assert_not_called()

    def test_model_presets_saved_ids_and_custom_input(self):
        self.page.goto(self.url + '#settings')
        self.tab('stage-ai')
        loc = self.loc
        model = loc('select#ai-model')
        custom = loc('#ai-model-custom')
        expect(model).to_have_value('demo-model')
        expect(custom).to_be_hidden()
        model.select_option('deepseek-flash')
        expect(loc('#ai-save')).to_be_enabled()
        expect(loc('#ai-test')).to_be_disabled()
        loc('#discard-ai').click()
        expect(model).to_have_value('demo-model')
        model.select_option('deepseek-v4-pro')
        loc('#ai-save').click()
        expect(loc('#summary-model')).to_have_text('deepseek-v4-pro')
        self.assertTrue(self.app.state()['ai']['has_key'])
        self.page.reload()
        expect(model).to_have_value('deepseek-v4-pro')
        self.tab('stage-ai')
        model.select_option('')
        expect(custom).to_be_visible()
        self.assertFalse(custom.evaluate('e => e.checkValidity()'))
        custom.fill('not valid')
        self.assertFalse(custom.evaluate('e => e.checkValidity()'))
        custom.fill('vendor/other-model:1')
        loc('#save-all').click()
        expect(loc('#notice')).to_have_text('已保存下一轮设置。')
        self.page.reload()
        expect(model).to_have_value('vendor/other-model:1')
        expect(custom).to_be_hidden()
        expect(loc('#summary-model')).to_have_text('vendor/other-model:1')
        self.assertIsNone(self.app.active_run)

    def test_model_options_follow_host_without_changing_existing_credentials(self):
        self.app.save_ai(dict(base_url='https://api.deepseek.com', api_key='fixture-only', model='deepseek-chat'))
        self.page.goto(self.url + '#settings')
        self.tab('stage-ai')
        loc = self.loc
        model = loc('#ai-model')
        expect(model).to_have_value('deepseek-chat')
        expect(model.locator('optgroup')).to_have_count(1)
        expect(model.locator('option[value="deepseek-flash"]')).to_have_count(1)
        model.select_option('deepseek-v4-pro')
        expect(loc('#ai-key')).to_have_value('')
        expect(loc('#ai-key')).not_to_have_attribute('required', '')
        loc('#ai-url').fill('https://api.openai.com/v1')
        expect(model.locator('option[value="gpt-5.4-mini"]')).to_have_count(1)
        expect(model.locator('option[value="deepseek-flash"]')).to_have_count(0)
        expect(loc('#ai-key')).to_have_attribute('required', '')
        loc('#discard-ai').click()
        expect(model).to_have_value('deepseek-chat')
        self.assertEqual(self.app.state()['ai']['base_url'], 'https://api.deepseek.com')

    def test_setup_switch_and_launch_snapshot(self):
        self.app.start_auto = Mock()
        self.page.goto(self.url)
        loc = self.loc
        expect(loc('#keywords')).to_have_value('后端')
        expect(loc('#min-score')).to_have_count(0)
        expect(loc('#trial, #trial-size')).to_have_count(0)
        expect(loc('#legacy-service')).to_be_hidden()
        self.tab('strategy')
        for field, default, maximum in (('#jd-concurrency', '3', '3'), ('#ai-concurrency', '1', '3'),
                                        ('#queue-limit', '3', '10')):
            expect(loc(field)).to_have_value(default)
            for invalid in ('', '0', '1.5', str(int(maximum) + 1)):
                loc(field).fill(invalid)
                self.assertFalse(loc(field).evaluate('el => el.checkValidity()'))
            loc(field).fill(maximum)
        loc('#jd-concurrency').fill('2')
        loc('#gap-min').fill('35')
        loc('#gap-max').fill('55')
        loc('#max-send').fill('5')
        loc('#default-mode').select_option('manual')
        self.tab('stage-screen')
        loc('#keywords').fill('后端，Python 实习')
        loc('details:has(#exclude-companies) > summary').click()
        loc('#exclude-companies').fill('样例甲')
        loc('#save-and-run').click()
        expect(loc('#run-facts')).to_contain_text('手动审核')
        expect(loc('#run-facts')).not_to_contain_text('并发数')
        self.assertIsNone(self.app.active_run)
        self.page.reload()
        expect(loc('#collect-button')).to_be_enabled()
        loc('[data-mode=auto]').click()
        expect(loc('#run-facts')).to_contain_text('自动投递')
        expect(loc('#run-facts')).to_contain_text('JD 2 · AI 3')
        expect(loc('#queue-limit')).to_have_value('10')
        expect(loc('#run-facts')).not_to_contain_text('最低规则分')
        expect(loc('#launch-facts')).not_to_contain_text('试发')
        expect(loc('#authorize-copy')).to_contain_text('文字招呼语')
        expect(loc('#authorize-copy')).to_contain_text('最多处理 5 个岗位')
        expect(loc('#auto-button')).to_be_disabled()
        loc('#authorize').check()

        # Simulate another tab changing defaults as the original request reaches the server.
        start = self.app.auto_start

        def change_other_tab(payload):
            self.app.save_settings(dict(gapMin=45, maxSend=4, excludeCompanies=[], jdConcurrency=1, queueLimit=1))
            return start(payload)

        self.app.auto_start = change_other_tab
        with self.page.expect_request(self.url + 'api/auto-start') as submitted:
            loc('#auto-button').click()
        expect(loc('#auto-stage')).to_have_text('正在采集')
        body = submitted.value.post_data_json
        self.assertTrue(body['authorized'])
        self.assertFalse({'minScore', 'trial', 'trialCount', 'confirmTrial'} & body.keys())
        self.app.start_auto.assert_called_once()
        settings = self.app.active_run['settings']
        for values in (body, settings):
            self.assertEqual((values['jdConcurrency'], values['aiConcurrency'], values['queueLimit']), (2, 3, 10))
        self.assertEqual(settings['queries'], ['后端', 'Python 实习'])
        self.assertEqual(settings['excludeCompanies'], ['样例甲'])
        self.assertEqual((settings['gapMin'], settings['maxSend']), (35, 5))
        self.assertEqual(self.app.preferences['maxSend'], 4)

    def test_zero_gap_and_mixed_gap_are_displayed_and_sent_as_numbers(self):
        self.app.start_auto = Mock()
        self.page.goto(self.url + '#settings')
        loc = self.loc
        expect(loc('#gap-help')).to_contain_text('无间隔')
        self.tab('strategy')
        for field in ('#gap-min', '#gap-max'):
            for invalid in ('', '-1'):
                loc(field).fill(invalid)
                self.assertFalse(loc(field).evaluate('input => input.checkValidity()'))
            loc(field).fill('0')
            self.assertTrue(loc(field).evaluate('input => input.checkValidity()'))
        loc('#gap-max').fill('15')
        loc('#save-and-run').click()
        for panel in ('#launch-facts', '#run-facts'):
            expect(loc(panel)).to_contain_text('0–15 秒')
        loc('.primary-nav [data-page=settings]').click()
        loc('#gap-max').fill('0')
        loc('#save-and-run').click()
        for panel in ('#launch-facts', '#run-facts'):
            expect(loc(panel)).to_contain_text('无间隔')
        self.page.reload()
        expect(loc('#gap-min')).to_have_value('0')
        expect(loc('#gap-max')).to_have_value('0')
        loc('#authorize').check()
        with self.page.expect_request(self.url + 'api/auto-start') as submitted:
            loc('#auto-button').click()
        expect(loc('#auto-stage')).to_have_text('正在采集')
        expect(loc('#run-facts')).to_contain_text('无间隔')
        body = submitted.value.post_data_json
        self.assertEqual((body['gapMin'], body['gapMax']), (0, 0))
        self.app.start_auto.assert_called_once()

    def test_pipeline_channels_time_queue_and_reserved_slots(self):
        run, _ = self.fixture.incremental()
        run['auto']['settings']['max_send'] = 5
        run['settings'] = self.app.run_settings(dict(maxSend=5, aiConcurrency=2), 'auto')

        def job(title):
            return dict(title=title, company='模拟单位', startedAt=time.time() - 60)

        run['pipeline'] = dict(readers=[job('研发 <A>'), None, None], writers=[None, job('软件开发')],
                               filtering=job('测试开发'), sender=job('架构开发'), waitingJD=12, waitingAI=0,
                               waitingSend=1, reserved=5, avgJD=0, avgSend=None, queueLimit=3)
        server.monitor.mark(run, 'echo', run['pipeline']['sender'])
        self.page.goto(self.url + '#run')
        loc = self.loc
        panel = loc('#pipeline-panel')
        expect(panel).to_be_visible()
        expect(loc('#auto-stage')).to_have_text('自动投递中')
        expect(loc('#progress-steps')).to_be_hidden()
        expect(loc('#focus-job')).to_contain_text('等待文字回显')
        expect(panel.locator('.pipeline-lane')).to_have_count(7)
        expect(panel.locator('.pipeline-lane.active')).to_have_count(4)
        expect(panel.locator('.lane-time').first).to_have_text(re.compile(r'00:01:\d{2}'))
        for detail in ('研发 <A>', '空闲', '实时筛选', '测试开发', '软件开发', '单通道发送', '架构开发',
                       '待读取 12', '待生成 0', '待发送 1 / 3', '平均耗时 0.0 秒', '平均耗时 —'):
            expect(panel).to_contain_text(detail)
        expect(loc('#limit-used')).to_contain_text('0 / 5')
        expect(loc('#limit-note')).to_contain_text('剩余名额 5 个，其中已预留 5 个')
        run['pipeline'].update(filtering=None, lastFilter=dict(company='本地示例', result='通过筛选'))
        self.page.reload()
        expect(panel).to_contain_text('上次通过筛选')
        expect(panel).to_contain_text('本地示例')
        self.page.set_viewport_size({'width': 375, 'height': 760})
        self.assertTrue(panel.evaluate('el => el.scrollWidth <= el.clientWidth'))
        run.pop('pipeline')
        self.page.reload()
        expect(loc('#progress-steps')).to_be_visible()
        expect(panel).to_be_hidden()

    def test_old_service_cannot_start_or_resume_new_automatic_policy(self):
        with patch.object(server, 'WORKBENCH_VERSION', 13):
            self.page.goto(self.url + '#run')
            expect(self.loc('#legacy-service')).to_be_visible()
            expect(self.loc('#authorize')).to_be_disabled()
            expect(self.loc('#auto-button')).to_be_disabled()
            run, _ = self.fixture.incremental()
            self.app.mark_paused(run, '模拟暂停')
            self.page.reload()
            expect(self.loc('#auto-resume')).to_be_visible()
            expect(self.loc('#auto-resume')).to_be_disabled()
            self.assertEqual(run['phase'], 'paused')

    def test_sample_only_previews_the_greeting_and_validation_problems(self):
        text = '您好，我做过 Python 接口开发，想了解贵司的后端岗位。'
        self.app.writer.write = Mock(side_effect=[dict(greeting=text, problem=''),
                                                  dict(greeting='', problem='文案过长')])
        self.page.goto(self.url + '#settings')
        loc = self.loc
        self.tab('stage-ai')
        loc('#sample-fold > summary').click()
        loc('#sample-jd').fill('开发 Python 服务。')
        loc('#sample-generate').click()
        expect(loc('#sample-greeting')).to_have_text(text)
        expect(loc('#sample-copy')).to_be_visible()
        expect(loc('#sample-score')).to_have_count(0)
        expect(loc('#sample-panel')).not_to_contain_text('建议沟通')
        loc('#sample-generate').click()
        expect(loc('#sample-problem')).to_have_text('文案过长')
        expect(loc('#sample-greeting')).to_be_empty()
        expect(loc('#sample-copy')).to_be_hidden()
        self.assertIsNone(self.app.active_run)

    def test_manual_review_and_report_use_copy_instead_of_scores(self):
        self.fixture.manual()
        text = '您好，我做过 Python 接口开发，想了解贵司的后端岗位。'
        self.app.writer.write = Mock(return_value=dict(greeting=text, problem=''))
        self.page.goto(self.url + '#run')
        loc = self.loc
        expect(loc('#candidate-list')).to_contain_text('示例公司')
        expect(loc('#pipeline-panel')).to_be_hidden()
        expect(loc('#candidate-list')).not_to_contain_text('规则分')
        loc('#candidate-list input').check()
        loc('#batch-generate').click()
        expect(loc('#greeting-list textarea')).to_have_value(text)
        expect(loc('#preview-button')).to_be_enabled()
        self.assertIsNone(self.app.approval)
        loc('.primary-nav [data-page=analytics]').click()
        expect(loc('#an-summary')).to_contain_text('AI 已撰写 1')
        expect(loc('#an-score')).to_have_count(0)
        expect(loc('#an-table')).to_contain_text('AI 文案')
        loc('#an-records button').first.click()
        expect(loc('#an-detail')).to_contain_text(text)
        expect(loc('#an-detail')).not_to_contain_text('匹配分')

    def test_ended_search_reuse_is_optional_and_shown_before_authorization(self):
        app = self.app
        app.start_auto = Mock()
        app.save_settings({'queries': ['后端', '开发']})
        app.auto_start({'authorized': True})
        run = app.active_run
        directory = self.fixture.data / run['id']
        directory.mkdir()
        server.jd_batches.atomic_json(directory / 'groups_done.json', ['后端|x|1'])
        server.common.append_jsonl(directory / 'pool.jsonl', [
            dict(fixtures.JOB, city='成都', query='后端', mode='')])
        app.sync_search(run)
        app.mark_paused(run, '暂停')
        app.end_run({})
        self.page.goto(self.url + '#run')
        loc = self.loc
        expect(loc('#search-count')).to_contain_text('1 / 2')
        expect(loc('#search-progress')).to_have_attribute('value', '1')
        expect(loc('#progress-steps')).to_be_hidden()
        loc('#ended-launch').click()
        expect(loc('#reuse-run')).not_to_be_checked()
        loc('#authorize').check()
        loc('#reuse-run').check()
        expect(loc('#authorize')).not_to_be_checked()
        expect(loc('#auto-button')).to_be_disabled()
        loc('#authorize').check()
        loc('#auto-button').click()
        expect(loc('#auto-stage')).to_have_text('正在采集')
        expect(loc('#jd-pool')).to_have_text('1')
        self.assertNotEqual(app.active_run['id'], run['id'])
        self.assertEqual(app.active_run['search']['done'], 1)
        app.active_run['search'].update(active=True, query='开发', city='成都', etaSeconds=12)
        self.page.reload()
        expect(loc('#search-topic')).to_contain_text('开发')
        expect(loc('#search-eta')).to_contain_text('00:00:12')

    def test_paused_image_opt_in_and_next_run_preferences(self):
        run, _ = self.fixture.incremental()
        self.app.mark_paused(run, '模拟暂停')
        self.app.image = dict(digest='fixture', size=1024, name='test.png', source='text')
        self.page.goto(self.url)
        loc = self.loc
        expect(loc('#resume-image')).to_be_enabled()
        expect(loc('#resume-image')).not_to_be_checked()
        loc('#resume-image').check()
        expect(loc('#run-facts')).to_contain_text('继续后附图')
        expect(loc('#resume-policy')).to_contain_text('test.png')
        loc('.primary-nav [data-page=settings]').click()
        expect(loc('#resume-file')).to_be_disabled()
        expect(loc('#ai-model')).to_be_disabled()
        expect(loc('#ai-model-custom')).to_be_disabled()
        self.tab('strategy')
        loc('#max-send').fill('4')
        loc('#save-and-run').click()
        expect(loc('#run-page')).to_be_visible()
        expect(loc('#run-facts')).to_contain_text('3 个岗位')
        self.assertEqual(self.app.preferences['maxSend'], 4)
        self.page.reload()
        expect(loc('#resume-image')).not_to_be_checked()
        expect(loc('#resume-policy')).to_contain_text('仅发送文字招呼语')
        loc('.primary-nav [data-page=analytics]').click()
        expect(loc('#an-summary')).to_contain_text('文字已确认')
        self.assertEqual(self.app.active_run['phase'], 'paused')
        self.assertIsNone(self.app.active_run['auto'].get('imageDigest'))
        self.assertEqual(self.app.active_run['id'], run['id'])
        loc('.primary-nav [data-page=run]').click()
        loc('#resume-image').check()
        expect(loc('#resume-policy')).to_contain_text('本轮累计上限 3 个岗位')
        self.app.start_auto = Mock()
        self.app.ensure_login = Mock()
        with patch.object(server.image_resume, 'info', return_value=self.app.image):
            with self.page.expect_request(self.url + 'api/auto-resume') as submitted:
                loc('#auto-resume').click()
            expect(loc('#auto-stage')).to_have_text('正在筛选')
        self.assertEqual(submitted.value.post_data_json, dict(runId=run['id'], authorized=True,
                                                             imageDigest='fixture', attachRemaining=True))
        self.assertEqual(run['auto']['imageDigest'], 'fixture')
        self.app.start_auto.assert_called_once()

    def test_recheck_old_verification_pause_does_not_resume_or_send(self):
        import browser_cdp
        run, _ = self.fixture.incremental()
        run['blocked'] = True
        self.app.mark_paused(run, '原验证提示')
        self.app.start_auto = Mock()
        del self.app.check_login
        self.page.goto(self.url + '#run')
        expect(self.loc('#auto-detail')).to_contain_text('疑似验证')
        with patch.object(browser_cdp, 'inspect_login', side_effect=[
                {'onBoss': True, 'challenge': True}, {'onBoss': True, 'active': True}]):
            self.loc('#recheck-page').click()
            expect(self.loc('#auto-detail')).to_contain_text('请先在')
            self.loc('#recheck-page').click()
            expect(self.loc('#auto-detail')).to_contain_text('未检测到安全验证')
        expect(self.loc('#recheck-page')).to_be_hidden()
        expect(self.loc('#auto-resume')).to_be_enabled()
        self.assertEqual(run['phase'], 'paused')
        self.assertFalse(run['blocked'])
        self.app.start_auto.assert_not_called()

    def test_resume_text_only_without_another_confirmation(self):
        run, _ = self.fixture.incremental()
        self.app.mark_paused(run, '模拟暂停')
        self.app.start_auto = Mock()
        self.app.ensure_login = Mock()
        self.page.goto(self.url + '#run')
        expect(self.loc('#auto-resume')).to_have_text('继续自动投递')
        expect(self.loc('#resume-policy')).to_contain_text('仅发送文字招呼语')
        with self.page.expect_request(self.url + 'api/auto-resume') as submitted:
            self.loc('#auto-resume').click()
        expect(self.loc('#auto-stage')).to_have_text('正在筛选')
        self.assertEqual(submitted.value.post_data_json, dict(runId=run['id'], authorized=True))
        self.app.start_auto.assert_called_once()
