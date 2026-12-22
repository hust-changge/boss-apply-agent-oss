"""Offline integration tests. No real configuration files, model, browser or BOSS account."""
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from workbench import ai_config, greeting_llm, resume_service, server
from workbench.decisions import DecisionLog

JOB = dict(href='/job_detail/fixture.html', title='后端开发', company='示例公司', loc='成都',
           jd='维护 Python 接口和测试，联系邮箱 hr@example.org')
RESUME = '姓名：李四\n电话：13000000000\n负责 Python 接口开发及自动化测试'
ANSWER = dict(greeting='您好，我在项目中负责 Python 接口开发和自动化测试，和贵司后端岗位的需求吻合，希望进一步交流。')


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.data = self.root / 'data'
        self.config = self.root / 'config.json'
        self.config.write_text(json.dumps({
            'cities_primary': {'成都': 'x'}, 'cities_supplement': {}, 'queries': ['后端'],
            'send': {'max_per_run': 5}, 'greeting': {'max_chars': 130, 'banned_phrases': [], 'target_chars': 90},
        }), encoding='utf-8')
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY=''))
        self.enterContext(patch.multiple(server, CONFIG=self.config, DATA=self.data))
        self.enterContext(patch.multiple(ai_config, SECRETS=self.root / 'secret.json',
                                         SETTINGS=self.data / 'settings.json'))
        self.enterContext(patch.object(resume_service, 'RESUME', self.data / 'resume.json'))
        self.enterContext(patch.object(server.common, 'all_sent_hrefs', return_value=set()))
        self.enterContext(patch.object(server.common, 'ledger_companies', return_value=set()))
        self.enterContext(patch.object(server.boss_filters, 'load_options',
                                       return_value={'verified': False, 'fetched_at': '', 'options': {}}))
        self.request = self.enterContext(patch.object(greeting_llm, '_request',
                                                     side_effect=AssertionError('no real API calls')))
        self.app = server.Workbench()
        self.app.save_ai(dict(enabled=True, api_key='key-fixture', base_url='https://example.org/v1',
                              model='demo-model', protocol='chat'))
        self.app.save_resume({'text': RESUME})

    def manual(self):
        run = self.app.new_run('live', 'review')
        (self.data / run['id']).mkdir()
        run['candidates'] = self.app.prepare_review([JOB])
        return run

    def auto(self):
        run = self.app.new_run('live', 'selecting')
        run['auto'] = dict(use_ai=True, resume=RESUME, settings={'max_send': 3})
        self.app.merge_reviewed(run, [JOB])
        return run

    def test_preview_request_isolated_redacted_and_not_sent(self):
        with patch.object(greeting_llm, 'chat', return_value=ANSWER) as chat:
            self.assertEqual(self.app.try_greeting(JOB), dict(ANSWER, problem=''))
            messages = str(chat.call_args.args[0])
            for field in ('13000000000', '李四', 'hr@example.org', '/job_detail/', 'key-fixture'):
                self.assertNotIn(field, messages)
        self.assertIsNone(self.app.approval)
        self.assertIsNone(self.app.active_run)
        self.assertEqual(self.app.history.recent(), [])

    def test_rewrite_cache_and_replacement_invalidate_preview(self):
        run = self.manual()
        job = run['candidates'][0]
        self.assertFalse(job['greeting'])
        payload = {'items': [dict(href=JOB['href'], greeting='手写绕过')]}
        with self.assertRaises(server.RequestError):
            self.app.preview(payload)
        with patch.object(greeting_llm, 'chat', return_value=ANSWER) as chat:
            for force in (False, False, True):
                self.app.generate_run(run, [job], force)
            self.assertEqual(chat.call_count, 2)
        payload['items'][0]['greeting'] = job['greeting']
        with patch.object(self.app, 'validate_preview'):
            approval = self.app.preview(payload)
        self.assertEqual(approval['count'], 1)
        self.app.save_resume({'text': '更新后的简历，仅作测试。'})
        with self.assertRaises(server.RequestError):
            self.app.send({'token': approval['token']})
        self.assertFalse(run['candidates'][0]['greeting'])
        self.assertNotIn('match_score', run['candidates'][0])
        self.assertFalse(self.app.writer.cache)

    def test_manual_failure_clears_draft_and_cannot_preview(self):
        run = self.manual()
        with patch.object(greeting_llm, 'chat', side_effect=greeting_llm.LLMError('额度不足')):
            self.app.generate_run(run, run['candidates'], True)
        job = run['candidates'][0]
        self.assertEqual(job['greeting'], '')
        self.assertEqual(job['ai_error'], '额度不足')
        with self.assertRaises(server.RequestError):
            self.app.preview(dict(items=[dict(href=job['href'], greeting='模板')]))

    def test_actual_cli_preflight_is_dry_and_digest_protected(self):
        # Run the real two preflight scripts under a disposable root (no send flag).
        scripts = self.root / '.claude' / 'skills' / 'boss-zhipin-apply' / 'scripts'
        scripts.mkdir(parents=True)
        for filename in ('check_greetings.py', 'send_batch.py', 'common.py', 'page_guard.py'):
            shutil.copyfile(server.SCRIPTS / filename, scripts / filename)
        config = json.loads(self.config.read_text(encoding='utf-8'))
        config['send'].update(gap_seconds_min=5, gap_seconds_max=8)
        self.config.write_text(json.dumps(config), encoding='utf-8')
        run = self.manual()
        with patch.object(greeting_llm, 'chat', return_value=ANSWER):
            self.app.generate_run(run, run['candidates'], False)
        with patch.multiple(server, SCRIPTS=scripts, ROOT=self.root):
            preview = self.app.preview({'items': [dict(href=JOB['href'], greeting=ANSWER['greeting'])]})
            self.assertEqual(preview['items'][0]['greeting'], ANSWER['greeting'])
            folder = self.data / run['id']
            self.assertFalse((folder / 'sent.json').exists())
            (folder / 'greet.json').write_text('[]', encoding='utf-8')
            with patch.object(self.app, 'check_login', side_effect=AssertionError('browser not allowed')):
                with self.assertRaises(server.RequestError):
                    self.app.send({'token': preview['token']})

    def test_auto_failure_pauses_no_template(self):
        run = self.auto()
        with patch.object(greeting_llm, 'chat', side_effect=greeting_llm.LLMError('过期')):
            with self.assertRaises(server.Paused):
                self.app.auto_pick(run)
        self.assertEqual(run['candidates'][0]['greeting'], '')
        self.assertNotIn('items', run['auto'])
        run['phase'] = 'paused'
        self.app.save_ai({'api_key': 'updated'})
        self.assertIs(self.app.active_run, run)
        self.app.save_ai({'enabled': False})
        self.assertIsNone(self.app.active_run)
        with self.assertRaises(server.RequestError):
            self.app.auto_resume({})

    def test_old_score_threshold_and_model_verdict_cannot_reject_a_valid_draft(self):
        run = self.auto()
        run['auto']['settings']['min_score'] = 99
        run['candidates'][0].update(score=0, suitable=False, match_score=0)
        self.assertEqual(self.app.eligible_jobs(run), run['candidates'])
        legacy = dict(ANSWER, suitable=False, match_score=0, reason='方向不符')
        with patch.object(greeting_llm, 'chat', return_value=legacy):
            self.assertEqual(self.app.auto_pick(run), run['candidates'])
        self.app.record_outcome(run)
        saved = DecisionLog(self.data).recent()[0]
        self.assertEqual(saved['greeting'], ANSWER['greeting'])
        self.assertEqual(saved['status'], '待发送')
        self.assertFalse({'score','suitable','match_score','matched_skills'} & saved.keys())
        self.assertNotIn('13000000000', str(saved))

    def test_no_overlap_in_template_mode_still_sends_without_ai(self):
        run = self.auto()
        run['auto'].update(use_ai=False, resume='新的经历')
        run['candidates'] = []
        self.app.merge_reviewed(run, [JOB])
        picked = self.app.auto_pick(run)
        self.assertEqual(len(picked), 1)
        self.assertTrue(picked[0]['greeting'])
        self.assertNotIn('score', picked[0])
        self.request.assert_not_called()

    def test_duplicate_has_no_model_call(self):
        run = self.auto()
        server.common.all_sent_hrefs.return_value = {JOB['href']}
        self.assertFalse(self.app.auto_pick(run))
        self.request.assert_not_called()

    def test_auto_uses_approved_copy_and_rejects_file_change(self):
        run = self.auto()
        (self.data / run['id']).mkdir()
        with patch.object(greeting_llm, 'chat', return_value=ANSWER):
            picked = self.app.auto_pick(run)
        with patch.object(self.app, 'forward_script') as forward:
            self.app.finish_pick(run, picked)
            path = self.data / run['id'] / 'greet.json'
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))[0]['greeting'], ANSWER['greeting'])
            path.write_text('[]', encoding='utf-8')
            with self.assertRaises(server.RequestError):
                self.app.auto_send(run)
            forward.assert_called_once_with(run, 'check_greetings.py')

    def test_demo_no_api_no_resume_changes_no_ledger(self):
        self.app.demo({})
        self.app.save_resume({'text': '演示档案'})
        with self.assertRaises(server.RequestError):
            self.app.try_greeting(JOB)
        with self.assertRaises(server.RequestError):
            self.app.collect({})
        self.app.record_outcome(self.app.active_run)
        self.app.leave_demo()
        self.assertEqual(resume_service.load()['text'], RESUME)
        self.assertEqual(self.app.history.recent(), [])
        self.request.assert_not_called()

    def test_existing_records_use_verified_state(self):
        folder = self.data / 'run-old'
        folder.mkdir()
        (folder / 'sent.json').write_text(json.dumps([{**JOB, 'verified': False, 'sent_at': '2025-01-01 00:00:00'}]))
        history = DecisionLog(self.data).recent()
        self.assertEqual(history[0]['status'], '结果待核验')

    def incremental(self, total=4, saved=1):
        """Local JD fixture, with a valid internship keyword and no real job or identity."""
        self.app.config.update(campus_signals='实习', jd_shell_words='禁止内容', jd_hard_reject='硬性限制',
                               local_filters={'min_company_size': 0}, one_job_per_company_per_round=True)
        self.config.write_text(json.dumps(self.app.config), encoding='utf-8')
        run = self.app.new_run('live', 'selecting')
        run['auto'] = dict(use_ai=True, resume=RESUME, stage='select', settings={'max_send': 3})
        folder = self.data / run['id']
        folder.mkdir()
        rows = [dict(href=f'/job_detail/test{i}.html', company=f'示例{i}', title='Python开发实习',
                     loc='成都', tags=['日常实习']) for i in range(total)]
        (folder / 'cands.json').write_text(json.dumps(rows), encoding='utf-8')
        def append(index):
            server.common.append_jsonl(folder / 'details.jsonl', [
                dict(href=rows[index]['href'], jd='实习生负责 Python 开发和接口测试', size='100-200人')])
        for i in range(saved):
            append(i)
        self.app.sync_candidates(run)
        return run, append

    def _simulate_send(self, run, options, outcomes=None):
        folder = self.data / run['id']
        records = server.read_json(folder / 'sent.json', [])
        pending = json.loads((folder / 'greet.json').read_text(encoding='utf-8'))
        cap = int(options[options.index('--limit') + 1])
        sent = {r['href'] for r in records}
        group = [row for row in pending if row['href'] not in sent][:cap]
        if outcomes is None:
            outcomes = [True] * len(group)
        for job, verified in zip(group, outcomes):
            records.append(dict(job, verified=verified))
        server.jd_batches.atomic_json(folder / 'sent.json', records)
        return group

    def test_auto_sends_saved_jobs_before_fetching_only_the_gap(self):
        run, append = self.incremental()
        events = []
        def script(current, script_name, *args):
            if script_name == 'check_greetings.py':
                return
            if script_name == 'send_batch.py':
                group = self._simulate_send(run, args)
                events.append(f'send{len(group)}')
                return
            self.assertEqual(script_name, 'fetch_jd.py')
            self.assertEqual(args[:2], ('--limit', '2'))
            self.assertNotIn('--target', args)
            events.append('fetch')
            append(1)
            append(2)
        def answer(*args, **kwargs):
            events.append('review')
            return ANSWER
        with patch.object(self.app, 'forward_script', side_effect=script), \
                patch.object(greeting_llm, 'chat', side_effect=answer), patch.object(server, 'notify'):
            self.app.auto_run(run)
        self.assertEqual(events, ['review', 'send1', 'fetch', 'review', 'review', 'send2'])
        self.assertEqual(run['counts']['sent'], 3)
        self.assertEqual(run['counts']['remaining'], 1)
        self.assertEqual(run['auto']['batch'], 2)
        self.assertEqual(run['phase'], 'done')

    def test_zero_gap_cached_jobs_send_before_next_model_request(self):
        run, _ = self.incremental(total=4, saved=4)
        run['settings'] = dict(gapMin=0, gapMax=0, maxSend=3)
        events = []
        def script(current, name, *args):
            if name == 'check_greetings.py':
                return
            self.assertEqual(name, 'send_batch.py')
            self.assertEqual(args[-4:], ('--gap-min', '0', '--gap-max', '0'))
            self.assertEqual(len(self._simulate_send(run, args)), 1)
            events.append('send')
        def answer(*args, **kwargs):
            events.append('write')
            return ANSWER
        with patch.object(self.app, 'forward_script', side_effect=script), \
                patch.object(greeting_llm, 'chat', side_effect=answer), patch.object(server, 'notify'):
            self.app.auto_run(run)
        self.assertEqual(events, ['write', 'send'] * 3)
        self.assertEqual(run['counts']['sent'], 3)
        self.assertEqual(self.app.remaining_cap(run), 0)

    def test_restart_rechecks_score_skips_and_keeps_terminal_outcomes(self):
        run, _ = self.incremental(total=5, saved=5)
        run['settings'] = {'minScore': 50}
        run['auto']['settings'].update(min_score=50, max_send=4)
        a, b, c, d, e = run['candidates']
        a.update(status='匹配分低于 50', score=49)
        b.update(status='跳过：方向不符', suitable=False, ai_error='方向不符', match_score=35)
        c.update(status='结果待核验', delivery_status='uncertain', score=70)
        d.update(status='已发送', delivery_status='sent', score=88)
        e.update(status='跳过：空文案', problem='空文案')
        self.app.mark_paused(run, '手动暂停')
        restored = server.Workbench()
        current = restored.active_run
        self.assertEqual(current['phase'], 'paused')
        self.assertNotIn('min_score', current['auto']['settings'])
        self.assertNotIn('minScore', current['settings'])
        self.assertEqual({j['href']: j['status'] for j in current['candidates']}, {
            a['href']: '待筛选', b['href']: '待筛选', c['href']: '结果待核验',
            d['href']: '已发送', e['href']: '跳过：空文案'})
        self.assertEqual(restored.remaining_cap(current), 2)
        self.request.assert_not_called()
        with patch.object(greeting_llm, 'chat', return_value=ANSWER) as model:
            picked = restored.auto_pick(current)
        self.assertEqual([r['href'] for r in picked], [a['href'], b['href']])
        self.assertEqual(model.call_count, 2)

    def test_legacy_trial_pause_resumes_to_total_cap_without_repeating_sent_jobs(self):
        image = self.image_fixture()
        run, _ = self.incremental(total=6, saved=6)
        run['auto'].update(imageDigest=image['digest'], settings={'max_send': 5})
        run['settings'] = {'maxSend': 5, 'attachImage': True}
        before = run['candidates'][:3]
        for job in before:
            job.update(status='待发送', greeting=ANSWER['greeting'], image_status='confirmed')
        self._simulate_previously_sent(run, before)
        self.app.mark_paused(run, '暂停')
        # Recreate the old on-disk format independently of the new checkpoint writer.
        path = self.data / 'paused-collection.json'
        snapshot = json.loads(path.read_text(encoding='utf-8'))
        old = snapshot['run']
        old['pauseReason'] = '试发阶段已处理 3 个岗位，请核对结果。确认继续后才会处理后续批次。'
        old['settings'].update(trial=True, trialCount=3)
        old['auto'].update(trial_done=False, trial_pending=True, reason=old['pauseReason'])
        old['auto']['settings']['trial_count'] = 3
        server.jd_batches.atomic_json(path, snapshot)
        calls = []
        def execute(current, name, *args):
            if name == 'check_greetings.py':
                return
            self.assertEqual(name, 'send_batch.py')
            group = self._simulate_send(current, args)
            self.assertTrue(all(r['image_sha256'] == image['digest'] for r in group))
            calls.extend(r['href'] for r in group)
        with patch.object(server.Workbench, 'forward_script', side_effect=execute), \
                patch.object(greeting_llm, 'chat', return_value=ANSWER) as model, \
                patch.object(server, 'notify'), patch.object(server.Workbench, 'ensure_login'):
            restored = server.Workbench()
            state = restored.state()['run']
            self.assertEqual(state['phase'], 'paused')
            self.assertTrue(state['canResume'])
            self.assertNotIn('试发', state['pauseReason'])
            self.assertEqual(state['auto']['reason'], state['pauseReason'])
            self.assertFalse({'trial_pending', 'trial_done'} & state['auto'].keys())
            self.assertFalse({'trial', 'trialCount'} & state['settings'].keys())
            self.assertEqual(state['auto']['settings'], {'max_send': 5})
            self.assertEqual(state['auto']['imageDigest'], image['digest'])
            self.assertEqual((state['counts']['sent'], state['remainingCap']), (3, 2))
            self.assertFalse(calls)
            model.assert_not_called()
            with patch.object(restored, 'start_auto', side_effect=restored.auto_run) as start:
                for request in ({'imageDigest': image['digest']}, {'authorized': True}):
                    with self.assertRaises(server.RequestError):
                        restored.auto_resume(request)
                start.assert_not_called()
                restored.auto_resume({'authorized': True, 'imageDigest': image['digest']})
            self.assertEqual(model.call_count, 2)
            self.assertEqual(restored.active_run['phase'], 'done')
            self.assertEqual(restored.active_run['counts']['sent'], 5)
            self.assertEqual(restored.remaining_cap(restored.active_run), 0)
            self.assertEqual(calls, [r['href'] for r in run['candidates'][3:5]])

    def test_legacy_trial_does_not_clear_a_platform_challenge_or_require_another_confirmation(self):
        run, _ = self.incremental(total=2, saved=2)
        run['blocked'] = True
        self.app.mark_paused(run, '平台要求验证')
        path = self.data / 'paused-collection.json'
        snapshot = json.loads(path.read_text(encoding='utf-8'))
        snapshot['run']['auto']['trial_pending'] = True
        server.jd_batches.atomic_json(path, snapshot)
        restored = server.Workbench()
        state = restored.state()['run']
        self.assertTrue(state['blocked'])
        self.assertEqual(state['pauseReason'], '平台要求验证')
        self.assertNotIn('trial_pending', state['auto'])

        def execute(current, name, *args):
            if name == 'check_greetings.py':
                return
            self.assertEqual(name, 'send_batch.py')
            self._simulate_send(current, args)

        with patch.object(restored, 'forward_script', side_effect=execute), \
                patch.object(restored, 'ensure_login', side_effect=[server.RequestError('验证'), None]), \
                patch.object(restored, 'start_auto', side_effect=restored.auto_run) as start, \
                patch.object(greeting_llm, 'chat', return_value=ANSWER), patch.object(server, 'notify'):
            with self.assertRaises(server.RequestError):
                restored.auto_resume({'authorized': True})
            start.assert_not_called()
            restored.auto_resume({'authorized': True})
        self.assertEqual(restored.active_run['phase'], 'done')
        self.assertEqual(restored.active_run['counts']['sent'], 2)
        self.assertEqual(restored.remaining_cap(restored.active_run), 1)

    def test_collection_distinguishes_verification_expired_login_and_timeout(self):
        run, _ = self.incremental()
        for code, phrase, kind in ((3, '安全验证', 'verification'), (4, '登录已失效', 'login'),
                                   (5, '岗位详情加载超时', 'loading')):
            self.app.session['connected'] = True
            with self.subTest(code=code), patch.object(server.subprocess, 'Popen') as popen:
                worker = popen.return_value.__enter__.return_value
                worker.stdout = []
                worker.wait.return_value = code
                with self.assertRaisesRegex(server.Paused, phrase):
                    self.app.forward_script(run, 'fetch_jd.py')
                self.assertEqual(run['pauseKind'], kind)
                self.assertEqual(run['blocked'], code == 3)
                self.assertEqual(self.app.session['connected'], code == 5)

    def test_pre_click_page_interruptions_do_not_consume_quota(self):
        run, _ = self.incremental()
        job = run['candidates'][0]
        job['status'] = '待发送'
        for result, message in [('LOGIN_REQUIRED', '登录已失效'), ('PAGE_TIMEOUT', '聊天页面加载超时'),
                                ('QUOTA_OUT', '沟通次数已用完'), ('CAPTCHA_STOP', '安全验证')]:
            with self.subTest(result=result):
                self.app.record_job_result(run, job['href'], result)
                self.assertEqual(job['status'], '待发送')
                self.assertEqual(self.app.remaining_cap(run), 3)
                self.assertIn(message, self.app.send_stop_reason(run, f'STOP ({result})'))

    def test_interrupted_partial_batch_does_not_retry_uncertain_or_exceed_cap(self):
        run, _ = self.incremental(total=5, saved=5)
        attempts = []
        def execute(current, name, *args):
            if name == 'check_greetings.py':
                return
            self.assertEqual(name, 'send_batch.py')
            if not attempts:
                group = self._simulate_send(current, args, [False])
                attempts.append(group[0]['href'])
                return 'STOP (CAPTCHA_STOP)'
            attempts.extend(r['href'] for r in self._simulate_send(current, args))
        with patch.object(self.app, 'forward_script', side_effect=execute), \
                patch.object(greeting_llm, 'chat', return_value=ANSWER), patch.object(server, 'notify'):
            with self.assertRaises(server.Paused):
                self.app.auto_run(run)
            self.assertTrue(run['blocked'])
            self.assertEqual(run['counts']['uncertain'], 1)
            self.app.auto_run(run)
        self.assertEqual(len(set(attempts)), 3)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(run['counts']['sent'], 2)
        self.assertEqual(self.app.history.stats(), dict(sent=2, uncertain=1, failed=0, replied=0))

    def test_definite_failures_are_accounted_once_and_do_not_requeue(self):
        run, _ = self.incremental(total=4, saved=4)
        folder = self.data / run['id']
        def execute(current, name, *args):
            if name == 'check_greetings.py':
                return
            group = self._simulate_send(run, args, [True, False])
            (folder / 'sent.log').write_text('[12:00:01] JOB_RESULT ' + group[2]['href'] +
                                             ' SKIP_GUARD_CHAT\n', encoding='utf-8')
        with patch.object(self.app, 'forward_script', side_effect=execute) as script, \
                patch.object(greeting_llm, 'chat', return_value=ANSWER), patch.object(server, 'notify'):
            self.app.auto_run(run)
        self.assertEqual(script.call_count, 2)
        self.assertEqual(run['phase'], 'done')
        self.assertEqual(self.app.history.stats(), dict(sent=1, uncertain=1, failed=1, replied=0))
        payload = dict(run=run['id'], href=run['candidates'][0]['href'], replied=True)
        self.app.mark_reply(payload)
        self.app.mark_reply(payload)
        after = server.Workbench()
        self.assertEqual(after.history.stats(), dict(sent=1, uncertain=1, failed=1, replied=1))
        self.assertTrue(any(row['replied'] for row in after.history.recent()))
        with self.assertRaises(ValueError):
            after.mark_reply(dict(payload, href=run['candidates'][1]['href']))
        after.mark_reply(dict(payload, replied=False))
        self.assertEqual(after.history.stats()['replied'], 0)

    def test_challenge_keeps_partial_batch_and_restarts_paused(self):
        run, append = self.incremental()
        def interrupted(current, name, *args):
            append(1)
            current['blocked'] = True
            raise server.Paused('人工验证')
        with patch.object(self.app, 'forward_script', side_effect=interrupted):
            with self.assertRaises(server.Paused):
                self.app.fetch_group(run, 2)
        self.app.mark_paused(run, '人工验证')
        state = self.app.state()['run']
        self.assertEqual(state['counts']['candidates'], 2)
        self.assertTrue(state['canResume'] and state['canReviewExisting'] and state['blocked'])
        snapshot = json.loads((self.data / 'paused-collection.json').read_text(encoding='utf-8'))
        self.assertNotIn('resume', snapshot['run']['auto'])
        restored = server.Workbench()
        after = restored.state()['run']
        self.assertEqual(after['id'], run['id'])
        self.assertEqual(after['phase'], 'paused')
        self.assertEqual(after['counts']['eligible'], 2)
        self.assertTrue(after['canReviewExisting'])
        self.request.assert_not_called()
        restored.end_run({})
        self.assertEqual(restored.state()['run']['phase'], 'ended')
        self.assertFalse(restored.state()['run']['canResume'])
        self.assertIsNone(server.Workbench().active_run)
        self.assertTrue((self.data / run['id'] / 'details.jsonl').exists())

    def test_existing_only_revokes_auto_and_never_opens_browser(self):
        run, _ = self.incremental(total=4, saved=3)
        run['blocked'] = True
        self.app.mark_paused(run, '人工验证')
        def inline(current, task, *args):
            self.assertIsNone(current.get('auto'))
            self.assertEqual(task, self.app.generate_run)
            task(current, *args)
        with patch.object(self.app, 'forward_script', side_effect=AssertionError('browser operation')), \
                patch.object(self.app, 'check_login', side_effect=AssertionError('no login required')), \
                patch.object(self.app, 'background', side_effect=inline), \
                patch.object(greeting_llm, 'chat', return_value=ANSWER) as model:
            self.app.review_existing({})
        self.assertEqual(model.call_count, 3)
        self.assertEqual(run['phase'], 'review')
        self.assertTrue(run['local_review'] and run['blocked'])
        self.assertFalse(self.app.state()['run']['canFetchMore'])
        self.assertTrue(all(j['status'] == '待选择' for j in run['candidates']))
        self.assertIsNone(self.app.approval)
        self.assertFalse((self.data / run['id'] / 'greet.json').exists())
        with self.assertRaises(server.RequestError):
            self.app.auto_resume({})
        with self.assertRaises(server.RequestError):
            self.app.send({})

    def test_manual_page_preserves_prior_draft(self):
        run, append = self.incremental(total=3, saved=1)
        run.pop('auto')
        run['manual'] = dict(stage='select')
        run['candidates'][0].update(greeting='已审核文案', status='待选择', is_ai=True)
        with patch.object(self.app, 'forward_script', side_effect=lambda *args: append(1)) as call:
            self.app.collect_run(run)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(run['phase'], 'review')
        self.assertTrue(self.app.state()['run']['canFetchMore'])
        self.assertEqual(run['candidates'][0]['greeting'], '已审核文案')
        self.assertEqual(len(run['candidates']), 2)

    def test_no_progress_cannot_fall_through_to_sending(self):
        run, _ = self.incremental(total=2, saved=0)
        with patch.object(self.app, 'forward_script') as script, patch.object(self.app, 'finish_pick') as finish:
            with self.assertRaises(server.Paused):
                self.app.auto_fill(run)
        self.assertEqual(script.call_count, 1)
        finish.assert_not_called()

    def test_cap_stays_intact_when_new_candidate_ranks_higher(self):
        run, _ = self.incremental(total=2, saved=2)
        run['auto']['settings']['max_send'] = 1
        run['candidates'][1].update(status='待发送', is_ai=True, greeting=ANSWER['greeting'])
        self.assertEqual(self.app.auto_pick(run), [run['candidates'][1]])
        self.request.assert_not_called()

    def test_manual_send_cannot_be_resumed_as_collection(self):
        run = self.manual()
        run['manual'] = {'stage': 'select'}
        with patch.object(greeting_llm, 'chat', return_value=ANSWER), \
                patch.object(self.app, 'check_login'), patch.object(self.app, 'validate_preview'), \
                patch.object(self.app, 'background') as start:
            self.app.session = {'connected': True}
            self.app.generate_run(run, run['candidates'], False)
            preview = self.app.preview({'items': [dict(href=JOB['href'], greeting=ANSWER['greeting'])]})
            self.app.send({'token': preview['token']})
            self.assertEqual(start.call_args.args[1], self.app.send_run)
            self.assertFalse(self.app.state()['run']['canPause'])
            run['phase'] = 'error'
            state = self.app.state()['run']
            self.assertFalse(state['canResume'] or state['canReviewExisting'] or state['canFetchMore'])

    def test_paused_collection_not_restored_after_send_or_resume_change(self):
        run, _ = self.incremental()
        self.app.mark_paused(run, '已暂停')
        path = self.data / run['id'] / 'sent.json'
        path.write_text('[]', encoding='utf-8')
        self.assertIsNone(server.Workbench().active_run)
        path.unlink()
        self.app.save_resume({'text': '改过的简历内容，负责其他岗位'})
        self.assertIsNone(self.app.active_run)
        self.assertIsNone(server.Workbench().active_run)
        self.request.assert_not_called()

    def image_fixture(self):
        self.enterContext(patch.object(server.common, 'BACKEND', 'cdp'))
        return self.app.save_image({'name': 'sample.png', 'base64': 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='})

    def test_image_not_exposed_or_attached_by_default_and_binds_both_confirmations(self):
        meta = self.image_fixture()
        self.assertSetEqual(set(self.app.state()['image']), {'name', 'digest', 'size'})
        self.assertEqual(server.Workbench().image, meta)
        run = self.manual()
        with patch.object(greeting_llm, 'chat', return_value=ANSWER), \
                patch.object(self.app, 'validate_preview'), patch.object(self.app, 'check_login'), \
                patch.object(self.app, 'background') as start:
            self.app.session['connected'] = True
            self.app.generate_run(run, run['candidates'], False)
            items = [dict(href=JOB['href'], greeting=ANSWER['greeting'])]
            text = self.app.preview(dict(items=items))
            self.assertNotIn('image_sha256', text['items'][0])
            with self.assertRaises(server.RequestError):
                self.app.send(dict(token=text['token'], imageDigest=meta['digest']))
            both = self.app.preview(dict(items=items, imageDigest=meta['digest']))
            self.assertEqual(both['items'][0]['image_sha256'], meta['digest'])
            with self.assertRaises(server.RequestError):
                self.app.send(dict(token=both['token']))
            start.assert_not_called()
            self.app.send(dict(token=both['token'], imageDigest=meta['digest']))
            start.assert_called_once()
            self.assertEqual(start.call_args.args[2]['imageDigest'], meta['digest'])

    def test_image_is_independent_and_locked_for_approved_run(self):
        meta = self.image_fixture()
        with self.assertRaises(ValueError):
            self.app.save_image({'name': 'sample.png', 'base64': 'bm90LWEtcGhvdG8='})
        run, _ = self.incremental()
        run['auto']['imageDigest'] = meta['digest']
        with patch.object(self.app, 'forward_script'), patch.object(greeting_llm, 'chat', return_value=ANSWER):
            self.app.finish_pick(run, self.app.auto_pick(run))
        self.assertEqual(run['auto']['items'][0]['image_sha256'], meta['digest'])
        self.app.mark_paused(run, '发送前暂停')
        for action in (self.app.delete_image, self.app.delete_resume, self.app.save_image):
            with self.assertRaises(server.RequestError):
                action({})
        with patch.object(self.app, 'ensure_login'), patch.object(self.app, 'start_auto') as start:
            with self.assertRaises(server.RequestError):
                self.app.auto_resume({'authorized': True})
            start.assert_not_called()
        self.app.end_run({})
        self.app.delete_image({})
        self.assertIsNone(server.Workbench().image)
        self.assertEqual(server.Workbench().resume['text'], RESUME)

    def test_render_saved_pdf_without_changing_resume_or_paused_progress(self):
        import base64
        self.enterContext(patch.object(server.common, 'BACKEND', 'cdp'))
        pdf = b'%PDF-1.5 mock file'
        image = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
        self.app.resume = resume_service.save('sample.pdf', RESUME, pdf)
        run, _ = self.incremental()
        self.app.mark_paused(run, '验证')
        self.app.approval = {'token': 'old'}
        with patch.object(server.resume_render, 'render', return_value=('简历.png', image)) as render:
            meta = self.app.generate_image(dict(revision=self.app.revision))
            render.assert_called_once_with(pdf, RESUME)
        self.assertEqual(meta['source'], 'pdf')
        self.assertNotIn('base64', self.app.state()['image'])
        self.assertIsNone(self.app.approval)
        self.assertEqual(self.app.active_run['phase'], 'paused')
        self.assertFalse(run['auto'].get('imageDigest'))
        restored = server.Workbench()
        self.assertEqual(restored.active_run['id'], run['id'])
        preview = restored.preview_image({'imageDigest': meta['digest']})
        self.assertEqual(base64.b64decode(preview['base64']), image)
        self.assertEqual(preview['mime'], 'image/png')
        self.assertEqual(resume_service.image_input(restored.resume)[0], pdf)
        with self.assertRaises(server.RequestError):
            self.app.preview_image({'imageDigest': 'wrong'})
        with self.assertRaises(server.RequestError):
            self.app.generate_image(dict(revision=self.app.revision))
        self.request.assert_not_called()

    def test_auto_picture_tracks_new_resume_and_preserves_manual_upload(self):
        self.enterContext(patch.object(server.common, 'BACKEND', 'cdp'))
        self.app.save_resume(dict(text=RESUME, makeImage=True))
        self.assertEqual(self.app.image['source'], 'text')
        old = self.app.image['digest']
        self.app.save_resume(dict(text=RESUME + '，新增项目', makeImage=True))
        self.assertNotEqual(old, self.app.image['digest'])
        with patch.object(server.resume_render, 'render', side_effect=ValueError('文档无法生成图片')):
            result = self.app.save_resume(dict(text=RESUME, makeImage=True))
        self.assertIn('imageError', result)
        self.assertEqual(self.app.resume['text'], RESUME)
        self.assertIsNone(server.Workbench().image)
        manual = self.image_fixture()
        self.app.save_resume(dict(text=RESUME + '，更新内容', makeImage=True))
        self.assertEqual(self.app.image, manual)
        self.assertNotIn('source', self.app.image)

    def test_add_picture_to_remaining_jobs_only_after_explicit_resume(self):
        meta = self.image_fixture()
        run, _ = self.incremental(total=4, saved=4)
        done = run['candidates'][0]
        done.update(delivery_status='sent', status='已发送')
        self.app.mark_paused(run, '暂停')
        payload = dict(authorized=True, imageDigest=meta['digest'], runId=run['id'], attachRemaining=True)
        with patch.object(self.app, 'ensure_login'), patch.object(self.app, 'start_auto') as start:
            for overrides in (dict(authorized=False), dict(imageDigest='wrong'), dict(runId='wrong'),
                              dict(attachRemaining=False)):
                with self.assertRaises(server.RequestError):
                    self.app.auto_resume({**payload, **overrides})
                self.assertFalse(run['auto'].get('imageDigest'))
            run['auto']['stage'] = 'send'
            with self.assertRaises(server.RequestError):
                self.app.auto_resume(payload)
            run['auto']['stage'] = 'select'
            start.assert_not_called()
            self.app.auto_resume(payload)
            start.assert_called_once()
        with patch.object(self.app, 'forward_script'), patch.object(greeting_llm, 'chat', return_value=ANSWER):
            self.app.finish_pick(run, self.app.auto_pick(run))
        items = run['auto']['items']
        self.assertTrue(items)
        self.assertTrue(all(j['image_sha256'] == meta['digest'] and j['href'] != done['href'] for j in items))
        self.app.mark_paused(run, '再次暂停')
        self.assertEqual(server.Workbench().active_run['auto']['imageDigest'], meta['digest'])
        with self.assertRaises(server.RequestError):
            self.app.generate_image(dict(revision=self.app.revision, previousDigest=meta['digest']))


    def test_image_one_upload_only_guarded_by_digest_and_stable_echo(self):
        meta = self.image_fixture()
        image = server.image_resume
        item = dict(JOB, greeting=ANSWER['greeting'], guard=JOB['company'], image_sha256=meta['digest'])
        folder = self.data / 'run-fixture'
        guard = json.dumps(item['guard'])
        with patch.object(image.time, 'sleep'):
            for replies, expected in [(['UPLOADED:2', 'WAIT', 'VISIBLE', 'VISIBLE', 'VISIBLE'], 'confirmed'),
                                      (['UPLOADED:2', 'FAILED'], 'uncertain'),
                                      (['WRONG_CHAT'], 'skipped')]:
                with patch.object(server.common, 'js', side_effect=replies) as chat:
                    self.assertEqual(image.send_after_text(folder, item, guard, chat), expected)
                    self.assertEqual(sum('dispatchEvent' in c.args[0] for c in chat.call_args_list), 1)
            with patch.object(server.common, 'js', return_value='CAPTCHA_STOP') as chat:
                self.assertEqual(image.send_after_text(folder, dict(item, image_sha256='wrong'), guard, chat), 'skipped')
                chat.assert_not_called()
                with self.assertRaises(image.VerificationRequired):
                    image.send_after_text(folder, item, guard, chat)
                chat.assert_called_once()

    def test_filter_prioritizes_active_hr_and_still_keeps_unknown(self):
        self.assertFalse(self.app.validate_filters({})['local']['exclude_inactive_hr'])
        self.assertTrue(self.app.validate_filters({'local': {'exclude_inactive_hr': True}})['local']['exclude_inactive_hr'])
        rows = [dict(JOB, hr_priority=0), dict(JOB, company='未知'), dict(JOB, company='近期', hr_priority=3)]
        self.assertEqual([j['company'] for j in self.app.prepare_review(rows)], ['近期', '未知', JOB['company']])

    def test_paused_send_can_switch_to_review_without_reusing_authorization(self):
        run, _ = self.incremental(total=5, saved=5)
        approved = run['candidates'][:3]
        for job in approved:
            job.update(status='待发送', is_ai=True, greeting=ANSWER['greeting'])
        run['auto'].update(stage='send', items=approved, digest='old')
        self._simulate_previously_sent(run, [approved[0]])
        self.app.mark_paused(run, '模拟异常', error=True)
        self.assertTrue(self.app.state()['run']['canReviewExisting'])
        restored = server.Workbench()
        self.assertEqual(restored.active_run['phase'], 'paused')
        self.assertNotIn('items', restored.active_run['auto'])
        self.assertEqual(restored.state()['run']['counts']['sent'], 1)
        with patch.object(self.app, 'forward_script') as browser, patch.object(self.app, 'background') as execute:
            self.app.review_existing({})
            browser.assert_not_called()
            execute.assert_not_called()
        self.assertNotIn('auto', run)
        self.assertEqual(self.app.state()['run']['remainingCap'], 2)
        self.assertEqual(len([j for j in run['candidates'] if j.get('status')=='已发送']), 1)
        with self.assertRaisesRegex(server.RequestError, '还可确认 2'):
            self.app.preview(dict(items=[dict(href=j['href'], greeting=ANSWER['greeting']) for j in run['candidates'][:3]]))

    def _simulate_previously_sent(self, run, rows):
        server.jd_batches.atomic_json(self.data / run['id'] / 'sent.json',
                                      [dict(j, verified=True) for j in rows])

    def test_skipped_existing_chat_is_terminal_but_not_a_send_failure(self):
        run, _ = self.incremental(total=2, saved=2)
        for row in run['candidates']:
            row.update(status='待发送')
        folder = self.data / run['id']
        (folder / 'sent.log').write_text(
            '[10:00:00] JOB_RESULT /job_detail/test0.html SKIP_ALREADY_CONTACTED\n'
            '[10:00:01] JOB_RESULT /job_detail/test1.html SKIP_CLOSED\n', encoding='utf-8')
        self.app.record_outcome(run)
        self.assertEqual(self.app.history.stats(), dict(sent=0, failed=0, uncertain=0, replied=0))
        self.assertEqual(run['counts']['skipped'], 2)
        self.assertEqual(server.jd_batches.used_slots(run), 2)
        self.assertEqual(self.app.eligible_jobs(run), [])

    def test_local_http_routes_and_csrf(self):
        with server.WorkbenchServer(('127.0.0.1', 0), server.WebHandler) as http:
            http.app = self.app
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            connection = HTTPConnection(*http.server_address, timeout=5)
            try:
                for route in ('/api/state', '/api/ai/config'):
                    connection.request('GET', route)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertNotIn(b'key-fixture', response.read())
                run, _ = self.incremental()
                self.app.mark_paused(run, '人工验证')
                for body in ('{}', '{"runId":"old"}'):
                    connection.request('POST', '/api/auto-resume', body,
                                       {'Content-Type': 'application/json', 'X-Workbench-Token': self.app.csrf})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 409)
                    response.read()
                    self.assertEqual(run['phase'], 'paused')
                # A valid token cannot invalidate the resume of a suspended run.
                for token, status in [('', 403), (self.app.csrf, 409)]:
                    connection.request('POST', '/api/resume/delete', '{}',
                                       {'Content-Type': 'application/json', 'X-Workbench-Token': token})
                    response = connection.getresponse()
                    self.assertEqual(response.status, status)
                    response.read()
                self.assertTrue(resume_service.RESUME.exists())
                self.assertEqual(self.app.active_run['phase'], 'paused')
                for path, body in [('/api/end-run', {'runId': run['id']}), ('/api/resume/delete', {})]:
                    connection.request('POST', path, json.dumps(body),
                                       {'Content-Type': 'application/json', 'X-Workbench-Token': self.app.csrf})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    response.read()
                self.assertEqual(self.app.resume['text'], '')
                self.assertFalse(resume_service.RESUME.exists())
            finally:
                connection.close()
                http.shutdown()
                thread.join(2)
