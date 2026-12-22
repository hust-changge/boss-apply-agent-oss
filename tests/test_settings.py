"""Workbench preferences and per-run boundaries. All storage and actions are local test doubles."""
from contextlib import redirect_stdout
from http.client import HTTPConnection
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from workbench import server, settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.root / 'data'
        self.config = self.root / 'config.json'
        self.config.write_text(json.dumps({
            'cities_primary': {'上海': 's'}, 'cities_supplement': {'武汉': 'w'}, 'queries': ['Java'],
            'send': {'max_per_run': 40, 'gap_seconds_min': 23, 'gap_seconds_max': 61},
            'greeting': {'max_chars': 120}, 'exclude_companies': ['固定名单'],
            'auto': {'max_send': 12, 'min_score': 64, 'trial_count': 2},
            'search_filters': {'modes': {'实习': {}, '应届': {}}, 'active_modes': ['实习']},
            'local_filters': {'min_company_size': 20, 'recruit_types': ['日常实习']},
            'title_include': '开发', 'title_exclude': '无关', 'social_tag_pattern': '社招',
            'campus_signals': '实习',
        }), encoding='utf-8')
        self.enterContext(patch.multiple(server, DATA=self.data, CONFIG=self.config))
        self.enterContext(patch.object(server.resume_service, 'load', return_value={
            'name': 'test.pdf', 'text': '模拟简历', 'profile': {}}))
        self.enterContext(patch.object(server.ai_config, 'public_config', return_value={
            'enabled': False, 'webhook_enabled': False}))
        self.enterContext(patch.object(server.boss_filters, 'load_options', return_value={
            'verified': False, 'fetched_at': '', 'options': {'degree': [{'name': '本科', 'code': '203'}]}}))
        for mod in (server.common, server.jd_filter):
            self.enterContext(patch.object(mod, 'all_sent_hrefs', return_value=set()))
            self.enterContext(patch.object(mod, 'ledger_companies', return_value=set()))
        for method in ('forward_script', 'check_login', 'ensure_login'):
            self.enterContext(patch.object(server.Workbench, method, side_effect=AssertionError('no live operations')))
        self.app = server.Workbench()
        self.app.session['connected'] = True
        self.payload = dict(cities=['上海', '上海'], queries=[' 后端 ', '后端', 'AI'], modes=[],
                            common={'degree': ['本科']}, local={'min_company_size': 66},
                            maxSend=9, minScore=75, mode='manual',
                            gapMin=41, gapMax=72, attachImage=True, excludeCompanies=[' 追加名单 ', '追加名单'])

    def test_first_visit_and_separate_ignored_storage(self):
        original = self.config.read_bytes()
        state = self.app.state()['app']['settings']
        self.assertFalse(state['saved'])
        self.assertEqual((state['cities'], state['queries'], state['modes']), (['武汉'], ['Java'], ['实习']))
        self.assertEqual((state['gapMin'], state['gapMax'], state['maxSend']), (23, 61, 12))
        result = self.app.save_settings({**self.payload, 'authorized': True, 'api_key': 'secret',
                                         'imageDigest': 'image-secret', 'local': {'password': 'private'}})
        self.assertTrue(result['settings']['saved'])
        self.assertEqual(self.config.read_bytes(), original)
        self.assertIsNone(self.app.active_run)
        saved = (self.data / settings.FILENAME).read_text(encoding='utf-8')
        for secret in ('authorized', 'secret', 'private', '模拟简历'):
            self.assertNotIn(secret, saved)
        app = server.Workbench().state()['app']
        self.assertEqual(app['settings'], result['settings'])
        self.assertEqual(app['cities'], ['上海', '武汉'])
        self.assertEqual(app['queries'], ['后端', 'AI'])
        self.assertEqual(app['filters']['activeModes'], [])
        self.assertEqual(app['filters']['common']['degree'], ['本科'])
        self.assertEqual(app['settings']['excludeCompanies'], ['追加名单'])
        self.assertNotIn('trial_count', app['auto'])
        self.assertNotIn('trial', app['settings'])
        self.assertNotIn('trialCount', app['settings'])
        self.assertNotIn('min_score', app['auto'])
        self.assertNotIn('minScore', app['settings'])
        self.assertNotIn('minScore', saved)
        self.assertEqual(app['settings']['cities'], ['上海'])

    def test_legacy_trial_settings_are_ignored_on_load_save_and_launch(self):
        self.app.save_settings(self.payload)
        path = self.data / settings.FILENAME
        legacy = json.loads(path.read_text(encoding='utf-8'))
        legacy.update(trial='corrupt', trialCount=-1)
        path.write_text(json.dumps(legacy), encoding='utf-8')
        app = server.Workbench()
        defaults = app.state()['app']['settings']
        self.assertEqual(defaults['error'], '')
        self.assertEqual(defaults['maxSend'], 9)
        self.assertFalse({'trial', 'trialCount'} & defaults.keys())
        app.save_settings(legacy)
        updated = json.loads(path.read_text(encoding='utf-8'))
        self.assertFalse({'trial', 'trialCount'} & updated.keys())
        app.session['connected'] = True
        with patch.object(app, 'start_auto'):
            app.auto_start(dict(authorized=True, trial=True, trialCount=1))
        run = app.active_run
        self.assertFalse({'trial', 'trialCount'} & run['settings'].keys())
        self.assertFalse({'trial_done', 'trial_pending'} & run['auto'].keys())
        self.assertEqual(run['auto']['settings'], {'max_send': 9})

    def test_pipeline_defaults_upgrade_and_per_run_snapshot(self):
        defaults = dict(jdConcurrency=3, aiConcurrency=1, queueLimit=3)
        first = self.app.state()['app']['settings']
        self.assertEqual({k: first[k] for k in defaults}, defaults)
        self.app.save_settings(self.payload)
        path = self.data / settings.FILENAME
        legacy = json.loads(path.read_text(encoding='utf-8'))
        for key in defaults:
            legacy.pop(key)
        path.write_text(json.dumps(legacy), encoding='utf-8')
        app = server.Workbench()
        loaded = app.state()['app']['settings']
        self.assertEqual(loaded['error'], '')
        self.assertEqual({k: loaded[k] for k in defaults}, defaults)
        self.assertEqual(loaded['gapMin'], 41)
        custom = dict(jdConcurrency=1, aiConcurrency=3, queueLimit=10)
        app.save_settings(custom)
        restarted = server.Workbench()
        restarted.session['connected'] = True
        with patch.object(restarted, 'start_auto'):
            restarted.auto_start({'authorized': True})
        restarted.save_settings(dict(jdConcurrency=2, aiConcurrency=2, queueLimit=1))
        snapshot = restarted.active_run['settings']
        self.assertEqual({k: snapshot[k] for k in custom}, custom)
        self.assertEqual(restarted.preferences['queueLimit'], 1)

    def test_zero_gap_survives_save_restart_and_worker_arguments(self):
        saved = self.app.save_settings({**self.payload, 'gapMin': 0, 'gapMax': 0})
        self.assertEqual((saved['settings']['gapMin'], saved['settings']['gapMax']), (0, 0))
        app = server.Workbench()
        app.session['connected'] = True
        with patch.object(app, 'start_auto'):
            app.auto_start({'authorized': True})
        self.assertEqual(settings.gap_args(app.active_run), ('--gap-min', '0', '--gap-max', '0'))
        app.save_settings({'gapMin': 0, 'gapMax': 7})
        self.assertEqual(settings.gap_args(app.active_run), ('--gap-min', '0', '--gap-max', '0'))
        self.assertEqual(app.state()['app']['settings']['gapMax'], 7)

    def test_invalid_updates_never_replace_a_saved_profile(self):
        self.app.save_settings(self.payload)
        path = self.data / settings.FILENAME
        before = path.read_bytes()
        for values in (dict(cities=['不支持']), dict(queries=['a,b']), dict(gapMin=74, gapMax=45),
                       dict(gapMin=False), dict(gapMax=100000), dict(gapMin=-1),
                       dict(gapMin=0, gapMax=-1), dict(gapMin=0, gapMax=False), dict(gapMin=1, gapMax=0),
                       dict(maxSend=41), dict(attachImage='yes'), dict(mode='unsupported'),
                       dict(jdConcurrency=0), dict(jdConcurrency=4), dict(jdConcurrency=False),
                       dict(aiConcurrency=0), dict(aiConcurrency=4), dict(aiConcurrency=1.5),
                       dict(queueLimit=0), dict(queueLimit=11), dict(queueLimit='3'), dict(queueLimit=None),
                       dict(excludeCompanies='x'), dict(modes=[{}]), dict(common={'degree': ['未知']})):
            with self.subTest(values=values), self.assertRaises(server.RequestError):
                self.app.save_settings(values)
        with patch.object(server.jd_batches, 'atomic_json', side_effect=OSError()), self.assertRaises(OSError):
            self.app.save_settings(dict(gapMin=50))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.app.state()['app']['settings']['gapMin'], 41)

    def test_paused_and_running_settings_stay_frozen_across_restart(self):
        self.app.save_settings(self.payload)
        with self.assertRaises(server.RequestError):
            self.app.auto_start({})
        with patch.object(self.app, 'start_auto'):
            self.app.auto_start({'authorized': True})
        run = self.app.active_run
        self.assertEqual(run['settings']['mode'], 'auto')
        self.assertIsNone(run['auto']['imageDigest'])  # Preference alone cannot authorize an attachment.
        self.assertEqual(run['auto']['settings'], dict(max_send=9))
        self.assertNotIn('minScore', run['settings'])
        (self.data / run['id']).mkdir()
        self.app.save_settings(dict(gapMin=20, maxSend=20, cities=['武汉']))
        self.app.mark_paused(run, '验证暂停')
        checkpoint = self.data / 'paused-collection.json'
        before = checkpoint.read_bytes()
        self.app.save_settings(dict(gapMin=18, minScore=68, excludeCompanies=['下一轮']))
        self.assertEqual(before, checkpoint.read_bytes())
        restored = server.Workbench()
        current = restored.active_run
        self.assertEqual(current['settings'], run['settings'])
        self.assertEqual(settings.gap_args(current), ('--gap-min', '41', '--gap-max', '72'))
        self.assertEqual(settings.gap_args({'id': 'old'}), ())
        self.assertEqual(current['settings']['excludeCompanies'], ['追加名单'])
        self.assertEqual(current['auto']['cities'], ['上海'])
        self.assertEqual(current['auto']['settings'], {'max_send': 9})
        defaults = restored.state()['app']['settings']
        self.assertEqual((defaults['maxSend'], defaults['gapMin']), (20, 18))

    def test_manual_defaults_company_filter_and_timing(self):
        self.app.save_settings(self.payload)
        with patch.object(self.app, 'background'):
            self.app.collect({})
        run = self.app.active_run
        self.assertEqual(self.app.remaining_cap(run), 9)
        self.app.save_settings(dict(excludeCompanies=[], gapMin=19, minScore=3))
        plan = run['manual']
        self.app.collect_args(run, plan['cities'], plan['queries'], plan['filters'])
        directory = self.data / run['id']
        self.assertEqual(server.common.local_filters(self.app.config, directory)['min_company_size'], 66)
        server.common.append_jsonl(directory / 'pool.jsonl', [
            dict(title='后端开发', company=company, href=f'/job_detail/example{idx}.html')
            for idx, company in enumerate(('固定名单公司', '追加名单公司', '正常公司'))])
        with redirect_stdout(StringIO()):
            server.jd_filter.stage_titles(directory, self.app.config)
        self.assertEqual([row['company'] for row in server.read_json(directory / 'cands.json', [])], ['正常公司'])
        with patch.object(self.app, 'forward_script', return_value='') as worker:
            self.app.send_run(run, {'items': [{}]})
        self.assertEqual(worker.call_args.args[-4:], ('--gap-min', '41', '--gap-max', '72'))

    def test_auto_send_uses_start_interval_and_authorized_cap(self):
        self.app.save_settings({**self.payload, 'maxSend': 2})
        with patch.object(self.app, 'start_auto'):
            self.app.auto_start({'authorized': True})
        run = self.app.active_run
        folder = self.data / run['id']
        folder.mkdir()
        self.assertEqual(self.app.remaining_cap(run), 2)
        item = dict(title='开发', href='/job_detail/demo.html', company='测试', loc='武汉',
                    score=82, greeting='试验', status='待发送')
        run['candidates'] = [item]
        self.app.save_settings({'gapMin': 25, 'gapMax': 85})

        def fake_worker(current, script, *args):
            if script == 'send_batch.py':
                server.jd_batches.atomic_json(folder / 'sent.json', [dict(item, verified=True)])

        with patch.object(self.app, 'forward_script', side_effect=fake_worker) as worker:
            self.app.finish_pick(run, [item])
            self.app.auto_send(run)
        self.assertEqual(worker.call_args.args[-4:], ('--gap-min', '41', '--gap-max', '72'))
        self.assertEqual(run['counts']['sent'], 1)
        self.assertEqual(self.app.remaining_cap(run), 1)

    def test_malformed_preference_file_can_be_repaired_without_changing_cli_config(self):
        self.data.mkdir(exist_ok=True)
        (self.data / settings.FILENAME).write_text('broken', encoding='utf-8')
        app = server.Workbench()
        self.assertTrue(app.state()['app']['settings']['error'])
        with self.assertRaises(server.RequestError):
            app.run_settings({}, 'auto')
        app.save_settings(self.payload)
        self.assertEqual(app.state()['app']['settings']['error'], '')

    def test_http_csrf_and_paused_source_protection(self):
        with patch.object(self.app, 'background'):
            self.app.collect(dict(cities=['武汉'], queries=['开发']))
        current = self.app.active_run
        (self.data / current['id']).mkdir(parents=True, exist_ok=True)
        self.app.mark_paused(current, '已暂停')
        with server.WorkbenchServer(('127.0.0.1', 0), server.WebHandler) as http:
            http.app = self.app
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                def send(path, token, status):
                    conn = HTTPConnection(*http.server_address, timeout=5)
                    try:
                        conn.request('POST', path, json.dumps(self.payload), {
                            'Content-Type': 'application/json', 'X-Workbench-Token': token})
                        response = conn.getresponse()
                        result = json.loads(response.read())
                        self.assertEqual(response.status, status)
                        return result
                    finally:
                        conn.close()
                send('/api/settings', '', 403)
                self.assertTrue(send('/api/settings', self.app.csrf, 200)['settings']['saved'])
                for route in ('resume', 'resume/delete', 'resume/parse', 'resume/profile', 'ai/config', 'demo', 'auto-start', 'collect'):
                    send('/api/' + route, self.app.csrf, 409)
                self.assertEqual(server.Workbench().active_run['id'], current['id'])
            finally:
                http.shutdown()
                worker.join(2)
