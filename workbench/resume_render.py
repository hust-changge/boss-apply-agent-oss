"""Rasterize a saved resume in memory. No model, network calls or temporary files."""
from __future__ import annotations
from contextlib import closing
from io import BytesIO
import math
import os
from pathlib import Path
import re
import threading


_WIDTH = 1654  # 200 dpi on A4
_MAX_HEIGHT = 22_000  # stays below the upload limit of 40 megapixels
_MAX_BYTES = 4 * 1024 * 1024
_RENDER_LOCK = threading.Lock()  # PDFium is not thread-safe. Bound peak memory across requests.
_TOO_LONG = '简历过长，无法清晰地合为一张图片。请精简简历或手动上传图片。'
_SECTIONS = re.compile(
    r'(?:个人信息|基本信息|个人简介|求职意向|教育(?:背景|经历)|专业技能|技术栈|核心技能|'
    r'工作(?:经历|经验)|实习经历|项目(?:经历|经验)|校园经历|荣誉奖项|自我评价|个人优势)[：:]?$'
)


def _pdf_image(source, Image, pdfium):
    if not isinstance(source, bytes) or b'%PDF-' not in source[:1024]:
        raise ValueError('简历原件不是有效的 PDF，请重新上传。')
    if len(source) > 10 * 1024 * 1024:
        raise ValueError('简历 PDF 不得超过 10 MB。')
    gap = 16
    with closing(pdfium.PdfDocument(source)) as doc:
        doc.init_forms()
        if not len(doc):
            raise ValueError('PDF 没有可显示的页面。')
        if len(doc) > 12:
            raise ValueError(_TOO_LONG)
        pages = []
        height = gap * (len(doc) - 1)
        for index in range(len(doc)):
            w, h = doc.get_page_size(index)
            if not (math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0):
                raise ValueError('PDF 页面尺寸无效，请重新导出 PDF。')
            scale = (_WIDTH - 0.01) / w  # PDFium rounds up to whole pixels.
            rows = math.ceil(scale * h)
            height += rows
            if rows < 1 or height > _MAX_HEIGHT:
                raise ValueError(_TOO_LONG)
            pages.append((scale, rows))

        # Render and release one page at a time. Never silently crop an unexpected page.
        image = Image.new('RGB', (_WIDTH, height), '#e3e7ec')
        top = 0
        has_ink = False
        for index, (scale, rows) in enumerate(pages):
            with closing(doc[index]) as page:
                if (math.ceil(page.get_width() * scale), math.ceil(page.get_height() * scale)) != (_WIDTH, rows):
                    raise ValueError('PDF 页面尺寸异常，请重新导出 PDF。')
                with closing(page.render(scale=scale, draw_annots=True)) as bitmap, bitmap.to_pil() as tile:
                    has_ink = has_ink or any(low < 255 for low, _ in tile.getextrema())
                    image.paste(tile, (0, top))
            top += rows + gap
        if not has_ink:
            raise ValueError('PDF 渲染结果为空白，请重新上传或手动选择图片。')
        return image


def _font_path():
    for file in (
        Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts/msyh.ttc',
        Path('/System/Library/Fonts/PingFang.ttc'),
        # 较新的 macOS 把苹方移出了系统字体目录，改用系统自带的冬青黑体或华文黑体。
        Path('/System/Library/Fonts/Hiragino Sans GB.ttc'),
        Path('/System/Library/Fonts/STHeiti Medium.ttc'),
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'),
        Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc'),
    ):
        if file.is_file():
            return file
    raise ValueError('未找到中文字体，请安装微软雅黑或 Noto Sans CJK，或改用 PDF 原件。')


def _wrap(line, font, width):
    """Use measured widths so Chinese, Latin text and long links fit without clipping."""
    while line:
        low, high = 0, min(len(line), 160)
        while low < high:
            mid = (low + high + 1) // 2
            if font.getlength(line[:mid]) <= width:
                low = mid
            else:
                high = mid - 1
        cut = max(1, low)
        if cut < len(line):
            word = re.search(r'[A-Za-z0-9_]+$', line[:cut])
            if word and word.start() and line[cut].isascii() and line[cut].isalnum():
                cut = word.start()
        yield line[:cut]
        line = line[cut:]


def _text_image(text, Image, ImageDraw, ImageFont):
    if not isinstance(text, str) or not text.strip():
        raise ValueError('请先保存简历正文或上传 PDF。')
    if len(text) > 100_000:
        raise ValueError(_TOO_LONG)
    face = _font_path()
    title, heading, body = (ImageFont.truetype(str(face), size) for size in (60, 39, 33))
    lines = text.strip().expandtabs(4).splitlines()
    label = lines.pop(0) if len(lines[0]) <= 18 and not _SECTIONS.fullmatch(lines[0]) else '个人简历'
    margin = 104
    baseline = 218
    rows = []
    for line in lines:
        section = bool(_SECTIONS.fullmatch(line.strip()))
        if section:
            baseline += 22
        for part in _wrap(line, heading if section else body, _WIDTH - 2 * margin):
            rows.append((baseline, part, section))
            baseline += 66 if section else 54
        baseline += 6 if line else 25
        if baseline + margin > _MAX_HEIGHT:
            raise ValueError(_TOO_LONG)

    image = Image.new('RGB', (_WIDTH, baseline + margin), 'white')
    draw = ImageDraw.Draw(image)
    draw.text((margin, 78), label, font=title, fill='#14283d', stroke_width=1)
    draw.line((margin, 181, _WIDTH - margin, 181), fill='#0c7872', width=4)
    for y, line, section in rows:
        if section:
            draw.rectangle((margin, y + 10, margin + 7, y + 47), fill='#0c7872')
            draw.text((margin + 26, y), line, font=heading, fill='#075f5a', stroke_width=1)
        else:
            draw.text((margin, y), line, font=body, fill='#20354b')
    return image


def _encode(image):
    # Prefer lossless text. A photo-heavy scan may need JPEG to fit the chat attachment limit.
    for fmt, opts in [('PNG', {}), ('JPEG', {'quality': 94, 'subsampling': 0}),
                      ('JPEG', {'quality': 88}), ('JPEG', {'quality': 80})]:
        with BytesIO() as output:
            image.save(output, fmt, **opts)
            if output.tell() <= _MAX_BYTES:
                return ('简历.png' if fmt == 'PNG' else '简历.jpg'), output.getvalue()
    raise ValueError('生成的图片超过 4 MB，请压缩 PDF 或手动上传图片。')


def render(pdf: bytes | None, text: str) -> tuple[str, bytes]:
    """Preserve the original PDF when available. Only typeset text if there is no PDF."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        if pdf is not None:
            import pypdfium2 as pdfium
    except (ImportError, OSError) as exc:
        raise ValueError('缺少图片生成组件，请在项目目录执行 python -m pip install -r requirements.txt。') from exc
    with _RENDER_LOCK:
        if pdf is not None:
            try:
                image = _pdf_image(pdf, Image, pdfium)
            except (pdfium.PdfiumError, OSError, OverflowError) as exc:
                raise ValueError('PDF 损坏、加密或无法渲染，请重新上传未加密的 PDF。') from exc
        else:
            try:
                image = _text_image(text, Image, ImageDraw, ImageFont)
            except OSError as exc:
                raise ValueError('中文字体无法加载，请安装可用字体或改用 PDF 原件。') from exc
        with image:
            return _encode(image)
