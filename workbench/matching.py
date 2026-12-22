"""Local PDF extraction and résumé-based greeting templates for the workbench."""

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path


DEMO_RESUME = """求职方向：AI 应用与 Java 后端开发实习
项目经历：用 Python、LangGraph、RAG 与向量检索开发知识库问答，搭建离线评估流程。
实习经历：参与 Java 接口开发，使用 Spring Boot、MySQL、Redis 和 Kafka。
可实习时间：每周 4 天，连续 4 个月。"""

DEMO_JOBS = [
    {"href": "/job_detail/demo-agent-01.html", "company": "示例 · 云栈科技", "title": "Agent 应用开发实习生", "loc": "武汉·洪山区", "size": "100-499人", "tags": ["实习", "每周 4 天"], "jd": "参与企业知识库问答开发，使用 Python 和 LangGraph 编排工作流，优化 RAG 检索及离线评估。要求至少实习 3 个月。"},
    {"href": "/job_detail/demo-java-02.html", "company": "示例 · 远图数据", "title": "Java 后端开发实习生", "loc": "武汉·江夏区", "size": "100-499人", "tags": ["实习", "Java"], "jd": "参与业务接口和数据服务开发，使用 Java、Spring Boot、MySQL、Redis 与 Kafka。每周至少 4 天。"},
    {"href": "/job_detail/demo-search-03.html", "company": "示例 · 知远智能", "title": "搜索工程实习生", "loc": "杭州·余杭区", "size": "100-499人", "tags": ["实习", "知识库"], "jd": "为企业知识库开发向量检索模块，使用 Python 维护索引和评估集，分析 RAG 查询效果。"},
    {"href": "/job_detail/demo-python-04.html", "company": "示例 · 青屿网络", "title": "Python 后端开发实习生", "loc": "上海·浦东新区", "size": "500-999人", "tags": ["实习", "Python"], "jd": "开发和维护数据接口，使用 Python、FastAPI、PostgreSQL，参与接口测试与部署。仅限 2028 届。"},
]


TERMS = (
    "LangGraph", "LangChain", "Agent", "RAG", "MCP", "大模型", "向量检索", "知识库", "工具调用",
    "离线评估", "工作流", "Python", "Java", "Spring Boot", "MyBatis", "FastAPI", "Django", "Flask",
    "MySQL", "PostgreSQL", "Redis", "Kafka", "RocketMQ", "Milvus", "Elasticsearch", "SQLAlchemy",
    "JavaScript", "TypeScript", "Vue", "React", "Node.js", "Docker", "Kubernetes", "Linux",
    "测试", "接口开发", "数据分析", "微服务", "机器学习", "深度学习", "PyTorch", "模型微调", "GIS",
)


def _term_pattern(term):
    pieces = [re.escape(word) for word in term.split()]
    pattern = r"\s*".join(pieces)
    if term.isascii():
        pattern = rf"(?<![a-z0-9_]){pattern}(?![a-z0-9_])"
    return re.compile(pattern, re.IGNORECASE)


TERM_PATTERNS = tuple((term, _term_pattern(term)) for term in TERMS)
NON_EVIDENCE = re.compile(
    r"^\s*[-*•#\s]*(?:求职(?:方向|意向)|目标岗位|意向岗位)\s*[:：]"
    r"|(?:不熟悉|未使用|尚未|(?:无|没有|缺乏).{0,18}经验|计划学习|希望学习)"
)
DETAIL_PREFIX = re.compile(r"^(?:[\s•·*‐–—-]+|[一二三四五六七八九十\d]+[.)、．）\s]+)+")
DETAIL_SIGNAL = re.compile(r"开发|维护|设计|优化|构建|搭建|实现|部署|支持|整理|分析|编排|编写|管理|处理|测试")
DETAIL_EXCLUDE = re.compile(r"https?://|[@<>]|任职要求|学历|毕业|薪资|联系|地址|电话|福利|投递|验证码")


def _normalized(text):
    return unicodedata.normalize("NFKC", text or "")


def _resume_evidence(text):
    return "\n".join(
        clause for clause in re.split(r"[\n。；;]", _normalized(text))
        if clause.strip() and not NON_EVIDENCE.search(clause)
    )


def _plain_label(value, fallback):
    value = " ".join(str(value or "").split())
    if not value or len(value) > 28 or re.search(r"[<>@。；!！?？]", value):
        return fallback
    return value


def _job_detail(title, jd, jd_terms):
    for clause in re.split(r"[\n。；;，,]", jd):
        clause = DETAIL_PREFIX.sub("", clause.strip()).strip()
        if 6 <= len(clause) <= 27 and DETAIL_SIGNAL.search(clause) and not DETAIL_EXCLUDE.search(clause):
            return clause
    if jd_terms:
        return "、".join(jd_terms[:2]) + "相关工作"
    return _plain_label(title, "这个岗位") + "的工作内容"


def _draft(row, detail, matches, settings):
    limit = int(settings.get("max_chars", 130))
    banned = tuple(phrase for phrase in settings.get("banned_phrases", []) if isinstance(phrase, str) and phrase)
    role = _plain_label(row.get("title"), "这个岗位")
    company = _plain_label(row.get("company"), "贵司")
    if company.startswith("示例"):
        company = "贵司"
    role_label = role if role.endswith(("岗", "岗位")) else f"{role}岗位"
    intro = f"您好，我想申请{company}的{role_label}。"
    interest = f"岗位介绍中提到{detail}，希望有机会进一步沟通。"
    choices = []
    if matches:
        for count in range(min(3, len(matches)), 0, -1):
            evidence = "、".join(matches[:count])
            choices.append(intro + f"我的简历中有{evidence}相关内容。" + interest)
    choices.extend((intro + interest, f"您好，我对{role}感兴趣，期待进一步沟通。", "您好，期待进一步沟通。"))
    for choice in choices:
        if len(choice) <= limit and not any(phrase in choice for phrase in banned):
            return choice
    if limit <= 0:
        return ""
    short = "期待沟通"[:limit]
    return short if not any(phrase in short for phrase in banned) else ""


def prepare_candidates(rows: list, resume_text: str, config: dict, *, use_ai=False) -> list:
    """Within each recruiter activity group only the local draft uses shared résumé terms."""
    resume_terms = set()
    if not use_ai:
        resume = _resume_evidence(resume_text)
        resume_terms = {term for term, pattern in TERM_PATTERNS if pattern.search(resume)}
    candidates = []
    stale = {"ai", "is_ai", "score", "suitable", "match_score", "matched_skills", "problem", "reason"}
    for row in rows:
        job = {k: v for k, v in row.items() if k not in stale and not k.startswith("ai_")}
        job["greeting"] = ""
        if not use_ai:
            title, jd = _normalized(row.get("title")), _normalized(row.get("jd"))
            jd_terms = [term for term, pattern in TERM_PATTERNS if pattern.search(jd)]
            matches = [term for term, pattern in TERM_PATTERNS
                       if term in resume_terms and (term in jd_terms or pattern.search(title))]
            detail = _job_detail(title, jd, jd_terms)
            job["greeting"] = _draft(row, detail, matches, config.get("greeting", {}))
        candidates.append(job)
    return sorted(candidates, key=lambda job: job.get('hr_priority', 1), reverse=True)


PDF_EXTRACTOR = """
import Foundation
import PDFKit

let url = URL(fileURLWithPath: CommandLine.arguments.last!)
guard let document = PDFDocument(url: url), document.pageCount > 0 else { exit(2) }
for index in 0..<min(document.pageCount, 40) {
    if let page = document.page(at: index), let contents = page.string {
        print(contents)
    }
}
"""


def _extract_pdf_pypdf(blob: bytes, icons=None) -> str:
    """Windows / Linux: read selectable PDF text with pypdf (pip install pypdf)."""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError("读取 PDF 需要 pypdf：请运行 pip install pypdf，或粘贴简历正文。") from exc
    import io
    def remember_icons(value, _cm, _tm, font, _size):
        if icons is not None and font and 'FontAwesome' in str(font.get('/BaseFont', '')):
            icons.update(c for c in value if ord(c) > 127)

    try:
        reader = PdfReader(io.BytesIO(blob))
        text = "\n".join((page.extract_text(visitor_text=remember_icons) or "") for page in reader.pages[:40]).strip()
    except Exception as exc:  # pypdf raises many error types for damaged files
        raise ValueError("无法读取这个 PDF，请重新选择文件或粘贴简历正文。") from exc
    if not text:
        raise ValueError("这个 PDF 没有可提取的文本（可能是扫描件），请粘贴简历正文。")
    return text[:60000]


def _extract_pdf_pdfkit(blob):
    try:
        with tempfile.TemporaryDirectory(prefix="boss-workbench-pdf-") as directory:
            workspace = Path(directory)
            source = workspace / "resume.pdf"
            source.write_bytes(blob)
            result = subprocess.run(
                ["/usr/bin/swift", "-module-cache-path", str(workspace / "module-cache"), "-e", PDF_EXTRACTOR, str(source)],
                capture_output=True, text=True, timeout=45, check=True,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("无法在本机提取这个 PDF，请粘贴简历正文。") from exc
    text = result.stdout.strip()
    if not text:
        raise ValueError("这个 PDF 没有可提取的文本，请粘贴简历正文。")
    return text[:60000]


def garbled(text):
    """Missing ToUnicode maps can turn Chinese CIDs into unrelated Unicode scripts."""
    if not text.strip() or len(re.findall(r'\(cid:\d+\)', text)) >= 3:
        return True
    chars = [c for c in text if not c.isspace()]
    broken = sum(c == '\ufffd' or unicodedata.category(c) in ('Co', 'Cn', 'Cs', 'Cc') for c in chars)
    if broken >= max(3, len(chars) * .03):
        return True
    # CIDs decoded as individual code points scatter across many low Unicode blocks.
    # A genuine non-Chinese resume (including ordinary multilingual text) is valid.
    scattered = [ord(c) >> 8 for c in chars if 0x250 <= ord(c) < 0x1400]
    return len(scattered) >= max(12, len(chars) * .12) and len(set(scattered)) >= 6


def _clean_pdf_text(text, icons):
    for c in icons:
        text = re.sub(r'(?<!\S)' + re.escape(c) + r'(?!\S)', ' ', text)
    text = re.sub(r'[\ufb00-\ufb06]', lambda m: unicodedata.normalize('NFKC', m[0]), text)
    lines = [re.sub(r'[ \t]{2,}', ' ', line.strip()) for line in text.splitlines()]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()[:60000]


def _pdftotext(blob):
    # Poppler/Xpdf can resolve standard Adobe-GB1 CIDs without an embedded ToUnicode map.
    tool = shutil.which('pdftotext')
    if not tool:
        return ''
    result = subprocess.run([tool, '-layout', '-enc', 'UTF-8', '-l', '40', '-', '-'],
                            input=blob, capture_output=True, timeout=30, check=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return result.stdout.decode('utf-8-sig')


def _windows_ocr(blob):
    script = Path(__file__).with_name('windows_pdf_ocr.ps1')
    with tempfile.TemporaryDirectory(prefix='workbench-ocr-') as directory:
        source = Path(directory) / 'resume.pdf'
        source.write_bytes(blob)
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                                 'Bypass', '-File', str(script), '-PdfPath', str(source)],
                                capture_output=True, timeout=120, check=True, encoding='utf-8',
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    pages = json.loads(result.stdout)
    return '\n\n'.join(pages) if isinstance(pages, list) and all(isinstance(p, str) for p in pages) else ''


def extract_pdf_with_method(blob):
    """Try the text layer first. A rejected extraction never replaces a saved resume."""
    if b'%PDF-' not in blob[:1024]:
        raise ValueError('无法读取这个 PDF，请重新选择文件或粘贴简历正文。')
    icons = set()
    readers = [('pypdf', lambda data: _extract_pdf_pypdf(data, icons)), ('pdftotext', _pdftotext)]
    if sys.platform == 'darwin':
        readers.insert(0, ('pdfkit', _extract_pdf_pdfkit))
    if sys.platform == 'win32':
        readers.append(('ocr', _windows_ocr))
    for method, read in readers:
        try:
            text = _clean_pdf_text(read(blob), icons)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
        if not garbled(text):
            return text, method
    raise ValueError('PDF 文字为空或存在乱码，本机未能正确识别。请粘贴简历正文，原简历未被替换。')


def extract_pdf(blob: bytes) -> str:
    return extract_pdf_with_method(blob)[0]
