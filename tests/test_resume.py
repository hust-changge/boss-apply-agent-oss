"""Resume handling uses only temporary files, invented text and a fake model."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench import matching, resume_service as service


class ResumeStorage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'resume' / 'resume.json'
        redirect = patch.object(service, 'RESUME', path)
        redirect.start()
        self.addCleanup(redirect.stop)

    def test_saved_profile_survives_restart_and_is_invalidated_on_text_change(self):
        self.assertEqual(service.load(), {'name': '', 'text': '', 'profile': {}})
        entry = service.save('../cv.pdf', '熟悉 Python', b'%PDF-1.4')
        self.assertEqual(entry['name'], 'cv.pdf')
        self.assertNotIn('original', entry)
        amended = service.update_profile(entry, {'skills': 'Python'})
        self.assertEqual(service.load(), amended)
        renamed = service.save('新名字', ' 熟悉 Python\n')
        self.assertEqual(renamed['profile']['skills'], 'Python')
        self.assertIn('original', service._read())
        service.save('新简历', '项目经历：编写用户手册')
        self.assertEqual(service.load()['profile'], {})
        self.assertNotIn('original', service._read())
        with self.assertRaises(ValueError):
            service.update_profile(amended, {'skills': '过时内容'})
        service.delete()
        service.delete()
        self.assertFalse(service.RESUME.exists())
        self.assertFalse(service.load()['text'])

    def test_interrupted_replace_leaves_previous_file_without_temp(self):
        entry = service.save('旧简历', '旧正文')
        with patch.object(service.os, 'replace', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                service.save('新简历', '新正文')
        self.assertEqual(service.load(), entry)
        self.assertEqual(list(service.RESUME.parent.iterdir()), [service.RESUME])

    def test_invalid_content_does_not_overwrite(self):
        entry = service.save('简历', '正文')
        for invalid in ('  ', None, 'a' * 100001):
            with self.assertRaises(ValueError):
                service.save('简历', invalid)
        for profile in ({'skills': 'a' * 4001}, {'other': 'value'}, {'experience': []}):
            with self.assertRaises(ValueError):
                service.update_profile(entry, profile)
        self.assertEqual(service.load(), entry)

    def test_redact_before_extraction_and_validate_quotes(self):
        entry = service.save('真实姓名.pdf', '姓名：王小明\n手机：13812340000\n参与 Python 开发\n有 Java 实习经历')
        fake = {'skills': ['Python', 'Python', 'C++'], 'experience': '有 Java 实习经历'}
        with patch.object(service.greeting_llm, 'chat', return_value=fake) as chat:
            new = service.parse(entry, {})
        payload = str(chat.call_args.args[0])
        for contact in ('王小明', '13812340000', '真实姓名.pdf'):
            self.assertNotIn(contact, payload)
        self.assertNotIn('C++', service.context(new))
        self.assertEqual(new['profile']['skills'], 'Python')
        self.assertEqual(new['profile']['experience'], '有 Java 实习经历')
        self.assertEqual(service.load(), new)

    def test_old_profile_survives_extraction_failure(self):
        entry = service.update_profile(service.save('简历', 'Python'), {'skills': 'Python'})
        for fake in (None, {'skills': '无中生有'}, {'skills': [{}]}, {}):
            with patch.object(service.greeting_llm, 'chat', return_value=fake):
                with self.assertRaises(ValueError):
                    service.parse(entry, {})
            self.assertEqual(service.load(), entry)

    def test_discard_late_model_response(self):
        entry = service.save('简历', 'Python')

        def replace_while_parsing(*_args):
            service.save('更新', 'Java')
            return {'skills': 'Python'}

        with patch.object(service.greeting_llm, 'chat', side_effect=replace_while_parsing):
            with self.assertRaises(ValueError):
                service.parse(entry, {})
        self.assertEqual(service.load()['text'], 'Java')
        self.assertFalse(service.load()['profile'])


class ResumeContent(unittest.TestCase):
    def test_contact_strings_are_filtered(self):
        clean = service.redact(
            '王小明  +86 １３８-１２３４-００００ | test.cv+demo@example.org\n'
            '地址：北京市海淀区示例路5号\n身份证：11010119900101000X\n'
            '微信号 abc_2019 | https://github.com/example\n'
            '参与 2025 年 Python 项目开发，构建了 3 个模块。')
        for value in ('王小明', '138', 'test.cv', '北京市', '110101', 'abc_2019', 'github'):
            self.assertNotIn(value, clean)
        for value in ('2025', 'Python', '3 个模块'):
            self.assertIn(value, clean)
        self.assertEqual(service.redact('姓名：张三 手机：13812340000 技能：Java'), '技能:Java')
        self.assertNotIn('王小明', service.redact('个人简历\n王小明\n求职意向：研发工程师'))

    def test_context_length_and_profile_redaction(self):
        entry = {'text': '开头内容' + '示例' * 12000 + '结尾内容',
                 'profile': {'skills': 'Python\n邮箱：example@example.org', 'highlights': '算法' * 1000}}
        text = service.context(entry)
        self.assertLessEqual(len(text), 7500)
        self.assertNotIn('example.org', text)
        for value in ('开头内容', '结尾内容', 'Python'):
            self.assertIn(value, text)
        with self.assertRaises(ValueError):
            service.context({'text': '手机号：13812340000'})

    def test_candidate_preparation_discards_stale_model_fields(self):
        row = {'company': '甲', 'title': 'Python工程师', 'jd': '开发服务接口',
               'suitable': True, 'score': 99, 'match_score': 98, 'matched_skills': ['Python'],
               'greeting': '我熟悉 Python', 'is_ai': True, 'ai_state': 'ready', 'ai': {'old': True}}
        candidate = matching.prepare_candidates([row], '尚未使用 Python', {})[0]
        for key in ('score', 'suitable', 'match_score', 'matched_skills', 'is_ai', 'ai_state', 'ai'):
            self.assertNotIn(key, candidate)
        self.assertNotIn('我的简历中有', candidate['greeting'])
        self.assertEqual(row['score'], 99)

    def test_skill_overlap_never_changes_candidate_order(self):
        rows = [dict(title=title, jd='实习', company='测试') for title in ('研发', 'Python 后端')]
        for use_ai in (True, False):
            prepared = matching.prepare_candidates(rows, 'Python 接口开发', {}, use_ai=use_ai)
            self.assertEqual([row['title'] for row in prepared], ['研发', 'Python 后端'])
            self.assertTrue(all('score' not in r and bool(r['greeting']) != use_ai for r in prepared))

    def test_cid_garbage_is_rejected_before_model(self):
        invalid = 'Python 2025 ' + ''.join(chr(i * 256 + 70) for i in range(3, 19)) * 4
        self.assertTrue(matching.garbled(invalid))
        self.assertTrue(matching.garbled('(cid:432) (cid:248) (cid:66)'))
        self.assertFalse(matching.garbled('Python developer • 2025, école, résumé'))
        self.assertFalse(matching.garbled('教育背景与项目经历 Python，专业技能'))
        with patch.object(service.greeting_llm, 'chat') as chat:
            with self.assertRaisesRegex(ValueError, '乱码'):
                service.parse({'text': invalid}, {})
            chat.assert_not_called()

    def test_fallback_prefers_text_layer_to_ocr(self):
        with (patch.object(matching.sys, 'platform', 'win32'),
              patch.object(matching, '_extract_pdf_pypdf', return_value='x\ufffd' * 100),
              patch.object(matching, '_pdftotext', return_value=' 教育背景   项目经历\r\nPython 开发'),
              patch.object(matching, '_windows_ocr') as ocr):
            text, method = matching.extract_pdf_with_method(b'%PDF-1.4')
            self.assertEqual(method, 'pdftotext')
            self.assertEqual(text, '教育背景 项目经历\nPython 开发')
            ocr.assert_not_called()

    def test_scanned_pdf_uses_local_ocr_or_reports_error(self):
        with (patch.object(matching.sys, 'platform', 'win32'),
              patch.object(matching, '_extract_pdf_pypdf', side_effect=ValueError('扫描件')),
              patch.object(matching, '_pdftotext', return_value=''),
              patch.object(matching, '_windows_ocr', return_value='实习经历') as ocr):
            self.assertEqual(matching.extract_pdf_with_method(b'%PDF-1.4'), ('实习经历', 'ocr'))
            ocr.side_effect = OSError()
            with self.assertRaisesRegex(ValueError, '未被替换'):
                matching.extract_pdf(b'%PDF-1.4')

    def test_invalid_or_scanned_pdf(self):
        from pypdf import PdfWriter
        with self.assertRaises(ValueError):
            matching.extract_pdf(b'not a PDF')
        pdf = PdfWriter()
        pdf.add_blank_page(width=100, height=100)
        buf = io.BytesIO()
        pdf.write(buf)
        with self.assertRaisesRegex(ValueError, '扫描件'):
            matching._extract_pdf_pypdf(buf.getvalue())
