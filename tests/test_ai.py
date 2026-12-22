"""Offline workbench tests. Never read production credentials or send a network request."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from workbench import ai_config, greeting_llm as llm, notifier
from workbench.decisions import GreetingWriter


def response(payload):
    return io.BytesIO(json.dumps(payload).encode('utf-8'))


def ok_chat():
    return response({'choices': [{'message': {'content': '{"ok":true}'}}]})


def bad_http(status):
    return urllib.error.HTTPError('https://example.test', status, 'not-for-logs', {}, io.BytesIO(b'secret'))


class OfflineAI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = Path(temp.name) / 'settings' / 'ai.json'
        self.secrets = Path(temp.name) / 'secrets.local.json'
        for change in [patch.dict(os.environ, DEEPSEEK_API_KEY=''),
                       patch.object(ai_config, 'SETTINGS', self.settings),
                       patch.object(ai_config, 'SECRETS', self.secrets), patch.object(llm.time, 'sleep')]:
            change.start()
            self.addCleanup(change.stop)
        opener = patch('urllib.request.build_opener')
        self.open = opener.start().return_value.open
        self.addCleanup(opener.stop)
        self.open.side_effect = AssertionError('Unexpected network request')
        self.config = {'greeting': {'max_chars': 130, 'banned_phrases': ['全能']}}
        self.credentials = {'enabled': True, 'api_key': 'test-key', 'base_url': 'https://example.test/v1'}
        self.hook = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=hook-1234'

    def test_default_disabled_and_legacy_url_binding(self):
        self.assertFalse(ai_config.public_config(self.config)['enabled'])
        self.secrets.write_text('{"deepseek_api_key":"legacy", "other":"unchanged"}')
        self.assertTrue(llm.configured(self.config))
        with self.assertRaises(ValueError):
            ai_config.save(self.config, {'base_url': 'https://other.example'})
        ai_config.save(self.config, {'prompt': '口语化', 'api_key': ''})
        self.assertEqual(ai_config.resolve(self.config)['api_key'], 'legacy')
        self.assertEqual(json.loads(self.secrets.read_text())['other'], 'unchanged')
        self.assertNotIn('legacy', self.settings.read_text(encoding='utf-8'))

    def test_new_key_never_leaked_or_reused_on_endpoint_change(self):
        state = ai_config.save(self.config, {**self.credentials, 'webhook_url': self.hook})
        self.assertTrue(state['has_key'] and state['has_webhook'])
        self.assertNotIn('api_key', state)
        self.assertNotIn('webhook_url', state)
        self.assertNotIn('test-key', self.settings.read_text(encoding='utf-8'))
        self.assertNotIn('hook-1234', self.settings.read_text(encoding='utf-8'))
        ai_config.save(self.config, {'model': 'test-b', 'api_key': '', 'webhook_url': ''})
        self.assertEqual(ai_config.resolve(self.config)['api_key'], 'test-key')
        self.settings.write_text('{"base_url":"https://attacker.test","enabled":true}')
        self.assertFalse(ai_config.public_config(self.config)['has_key'])
        with self.assertRaises(llm.LLMError):
            llm.test_connection(self.config)
        self.open.assert_not_called()

    def test_environment_secret_is_not_copied_or_restored_after_clear(self):
        os.environ['DEEPSEEK_API_KEY'] = 'env-secret'
        ai_config.save(self.config, {'enabled': True})
        self.assertNotIn('env-secret', self.secrets.read_text())
        ai_config.save(self.config, {'enabled': False, 'clear_key': True})
        self.assertFalse(ai_config.public_config(self.config)['has_key'])

    def test_reject_invalid_settings(self):
        for item in [{'base_url': 'http://example.test'}, {'base_url': 'https://test:key@example.test'},
                     {'base_url': 'https://example.test?secret=x'}, {'webhook_url': 'https://example.test/'},
                     {'target_chars': 131}, {'enabled': True}, {'enabled': 'false'},
                     {'api_key': 'test\r\nmore'}, {'protocol': 'unknown'}, {'webhook_enabled': True}]:
            with self.subTest(item=item), self.assertRaises(ValueError):
                ai_config.save(self.config, item)
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.secrets.exists())
        ai_config.save(self.config, {'base_url': 'http://127.0.0.1:12345/v1'})

    def test_chat_fallback_without_unsupported_options(self):
        ai_config.save(self.config, self.credentials)
        self.open.side_effect = [bad_http(400), ok_chat()]
        self.assertTrue(llm.test_connection(self.config))
        req = self.open.call_args[0][0]
        self.assertEqual(req.full_url, 'https://example.test/v1/chat/completions')
        body = json.loads(req.data)
        self.assertNotIn('response_format', body)
        self.assertNotIn('temperature', body)
        self.assertNotIn('test-key', str(body))

    def test_responses_and_auto_switch(self):
        ai_config.save(self.config, {**self.credentials, 'model': 'gpt-5-nano', 'base_url': 'https://example.test'})
        reply = response({'output': [{'type': 'reasoning'},
                         {'type': 'message', 'content': [{'type': 'output_text', 'text': '{"ok":true}'}]}]})
        self.open.side_effect = [reply, bad_http(404), ok_chat()]
        self.assertTrue(llm.test_connection(self.config))
        req = self.open.call_args[0][0]
        self.assertEqual(req.full_url, 'https://example.test/v1/responses')
        self.assertIs(json.loads(req.data)['store'], False)
        self.assertTrue(llm.test_connection(self.config))
        self.assertEqual(self.open.call_args[0][0].full_url, 'https://example.test/v1/chat/completions')

    def test_fail_closed_and_mask_errors(self):
        ai_config.save(self.config, self.credentials)
        for item in [bad_http(401), bad_http(429), bad_http(302), response({'choices': []}),
                     response({'choices': [{'message': {'content': '[]'}}]})]:
            with self.subTest(item=item), self.assertRaises(llm.LLMError) as raised:
                self.open.side_effect = [item]
                llm.test_connection(self.config)
            self.assertNotIn('not-for-logs', str(raised.exception))
            self.assertNotIn('secret', str(raised.exception))
        self.assertIsNone(llm.NoRedirect().redirect_request(None))

    def test_temporary_failure_retries_only_once(self):
        ai_config.save(self.config, self.credentials)
        self.open.side_effect = [TimeoutError(), TimeoutError()]
        with self.assertRaises(llm.LLMError):
            llm.test_connection(self.config)
        self.assertEqual(self.open.call_count, 2)

    def test_greeting_only_and_checks_rewrites(self):
        ai_config.save(self.config, self.credentials)
        job = {'title': '后端开发', 'jd': 'Java 后端，要求 7 年经验', 'href': 'do-not-send'}
        resume = '我参加了 Java 项目。希望学习 Python。'
        text = '您好，我参加过 Java 项目，希望详细了解贵司后端业务的主要职责与相关岗位要求，方便进一步沟通吗？'
        answer = {'greeting': '  ' + text + '  '}
        with patch.object(llm, 'chat', side_effect=[dict(answer, greeting='7 年经验，' + text),
                                                   dict(answer, greeting='Python，' + text), answer]) as chat:
            result = llm.review_and_write(job, resume, self.config)
            self.assertEqual(chat.call_count, 3)
            self.assertEqual(result, {'greeting': text, 'problem': ''})
            messages = str(chat.call_args.args[0])
            for field in ('do-not-send', 'suitable', 'match_score', 'matched_skills', '匹配度', '完整判断'):
                self.assertNotIn(field, messages)
        with patch.object(llm, 'chat', return_value=dict(answer, greeting='全能，' + text)) as chat:
            result = llm.review_and_write(job, resume, self.config)
            self.assertEqual(chat.call_count, 3)
            self.assertEqual(result, {'greeting': '', 'problem': '含禁用词「全能」'})

    def test_legacy_judgment_cannot_veto_or_contaminate_cached_copy(self):
        writer = GreetingWriter()
        job = {'title': '后端开发', 'jd': 'Java 后端，要求 7 年经验', 'score': 1}
        text = '您好，我参加过 Java 项目，希望详细了解贵司后端业务的主要职责与相关岗位要求，方便进一步沟通吗？'
        answer = dict(suitable=False, match_score=0, reason='旧版拒绝理由', matched_skills=['Java'])
        with patch.object(llm, 'chat', side_effect=[answer, dict(answer, greeting=text)]) as chat:
            for _ in range(2):
                result = writer.write(job, '我参加了 Java 项目。', self.config)
                self.assertEqual(result, {'greeting': text, 'problem': ''})
            self.assertEqual(chat.call_count, 2)
            self.assertNotIn('旧版拒绝理由', str(chat.call_args.args[0]))
            self.assertEqual(list(writer.cache.values()), [text])

    def test_missing_jd_or_invalid_copy_never_cached(self):
        writer = GreetingWriter()
        with patch.object(llm, 'chat', return_value={'greeting': None}) as chat:
            result = writer.write({}, '简历正文', self.config)
            self.assertEqual(result, {'greeting': '', 'problem': '缺少岗位 JD'})
            chat.assert_not_called()
            result = writer.write({'jd': '岗位详情'}, '简历正文', self.config)
            self.assertEqual(chat.call_count, 3)
            self.assertEqual(result, {'greeting': '', 'problem': '空文案'})
            self.assertFalse(writer.cache)

    def test_notification_is_optional_and_not_sent_to_model(self):
        self.assertFalse(notifier.notify_summary(self.config, '完成 1 条'))
        self.open.assert_not_called()
        ai_config.save(self.config, {**self.credentials, 'webhook_enabled': True, 'webhook_url': self.hook})
        self.open.side_effect = [response({'errcode': 0}), TimeoutError()]
        self.assertTrue(notifier.notify_summary(self.config, '完成 1 条'))
        req = self.open.call_args[0][0]
        self.assertEqual(req.full_url, self.hook)
        self.assertNotIn('Authorization', req.headers)
        self.assertEqual(json.loads(req.data)['text']['content'], '完成 1 条')
        self.assertFalse(notifier.notify_summary(self.config, '完成 1 条'))
