"""Exercise local resume export with synthetic content only."""
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageFont
from pypdf import PdfWriter

from workbench import resume_render as renderer


def sample_pdf():
    stream = BytesIO()
    front = Image.new('RGB', (210, 297), 'red')
    back = Image.new('RGB', (210, 297), 'blue')
    front.save(stream, format='PDF', save_all=True, append_images=[back])
    return stream.getvalue()


class ResumeRenderTests(unittest.TestCase):
    def test_all_pdf_pages_in_order_and_original_preferred(self):
        with patch.object(renderer, '_text_image', side_effect=AssertionError('unexpected text rendering')):
            name, data = renderer.render(sample_pdf(), '替代内容')
        self.assertEqual(name, '简历.png')
        self.assertLessEqual(len(data), 4 * 1024 * 1024)
        with Image.open(BytesIO(data)) as image:
            self.assertLessEqual(image.width * image.height, 40_000_000)
            self.assertGreaterEqual(image.width, 1400)
            self.assertAlmostEqual(image.height / image.width, 2 * 297 / 210, delta=.02)
            self.assertGreater(image.getpixel((0, 0))[0], 240)
            self.assertGreater(image.getpixel((image.width - 1, image.height - 1))[2], 240)

    def test_broken_or_encrypted_pdf_does_not_fall_back_to_extracted_text(self):
        stream = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(600, 800)
        writer.encrypt('fixture')
        writer.write(stream)
        for source in (b'', b'%PDF-not-a-document', stream.getvalue()):
            with self.subTest(size=len(source)), self.assertRaisesRegex(ValueError, 'PDF'):
                renderer.render(source, '普通正文')

    def test_oversized_page_refused_before_allocating_pixel_buffer(self):
        stream = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(10, 5000)
        writer.write(stream)
        with patch('pypdfium2.PdfPage.render', side_effect=AssertionError('oversized raster')):
            with self.assertRaisesRegex(ValueError, '过长'):
                renderer.render(stream.getvalue(), '')

    def test_no_content_or_no_chinese_font_has_clear_error(self):
        for text in (' ', '长' * 100_001):
            with self.assertRaises(ValueError):
                renderer.render(None, text)
        with patch.object(Path, 'is_file', return_value=False):
            with self.assertRaisesRegex(ValueError, '中文字体'):
                renderer.render(None, '项目经验')

    def test_typesetting_preserves_wrapped_content_and_line_breaks(self):
        try:
            path = renderer._font_path()
        except ValueError:
            self.skipTest('No local CJK typeface')
        font = ImageFont.truetype(str(path), 33)
        long_line = '负责数据库优化和 Python 自动化测试。' * 3 + 'A' * 100
        rows = list(renderer._wrap(long_line, font, 640))
        self.assertEqual(''.join(rows), long_line)
        self.assertTrue(all(font.getlength(row) <= 640 for row in rows))
        name, data = renderer.render(None, '示例姓名\n项目经历\n' + long_line + '\n\n教育背景\n示例大学')
        self.assertEqual(name, '简历.png')
        with Image.open(BytesIO(data)) as image:
            self.assertGreater(image.height, 640)
            self.assertLess(image.getextrema()[0][0], 128)

    def test_photo_heavy_image_uses_jpeg_and_enforces_encoded_size(self):
        scan = Image.effect_noise((300, 300), 100).convert('RGB')
        with patch.object(renderer, '_MAX_BYTES', 120_000):
            name, data = renderer._encode(scan)
            self.assertEqual(name, '简历.jpg')
            self.assertLessEqual(len(data), 120_000)
            with Image.open(BytesIO(data)) as image:
                self.assertEqual(image.format, 'JPEG')
        with patch.object(renderer, '_MAX_BYTES', 5):
            with self.assertRaisesRegex(ValueError, '4 MB'):
                renderer._encode(scan)
