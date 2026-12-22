// 简历文件导入：文字版 PDF / TXT / MD 在本机提取文字，PDF 还可以渲染成一张图片简历。
// 移植自 workbench/resume_service.py、workbench/resume_render.py。全部在浏览器里完成，不上传。
import { MAX_IMAGE_BYTES, validateImage } from './image.js';

export const MAX_PDF_BYTES = 10 * 1024 * 1024;
const MIN_TEXT_CHARS = 50;
const RENDER_WIDTH = 1654; // A4 约 200 dpi
const RENDER_MAX_HEIGHT = 22000;
const RENDER_MAX_PAGES = 12;
const PAGE_GAP = 16;

/** 把 pdf.js 一页的文字块拼成文本：换行标记或纵坐标变化时换行。 */
export function pageText(items) {
  let out = '';
  let lastY = null;
  for (const it of items || []) {
    if (typeof it?.str !== 'string') continue;
    const y = Array.isArray(it.transform) ? Math.round(it.transform[5]) : null;
    if (lastY !== null && y !== null && Math.abs(y - lastY) > 2 && !out.endsWith('\n')) out += '\n';
    out += it.str;
    if (it.hasEOL) out += '\n';
    if (y !== null) lastY = y;
  }
  return out;
}

/** 合并空白、去掉多余空行。部分 PDF 把「用」「大」等字存成康熙部首（⽤⼤），换回常用字，否则技能和数字匹配不上。 */
export function tidy(text) {
  return String(text || '')
    .replace(/[\u2e80-\u2eff\u2f00-\u2fdf]/g, c => c.normalize('NFKC'))
    .replace(/\r\n?/g, '\n')
    .split('\n').map(l => l.replace(/[ \t　]+/g, ' ').trim())
    .join('\n').replace(/\n{3,}/g, '\n\n').trim();
}

/** 读出的文字太少，多半是扫描件或图片 PDF。 */
export function looksScanned(text) {
  return String(text || '').replace(/\s/g, '').length < MIN_TEXT_CHARS;
}

let pdfjs = null;
async function loadPdfjs() {
  if (!pdfjs) {
    pdfjs = await import('../vendor/pdfjs/pdf.min.mjs');
    pdfjs.GlobalWorkerOptions.workerSrc = new URL('../vendor/pdfjs/pdf.worker.min.mjs', import.meta.url).href;
  }
  return pdfjs;
}

async function openPdf(bytes) {
  if (!bytes?.byteLength || bytes.byteLength > MAX_PDF_BYTES) throw new Error('简历 PDF 不得超过 10 MB。');
  const head = new TextDecoder('latin1').decode(new Uint8Array(bytes).subarray(0, 1024));
  if (!head.includes('%PDF-')) throw new Error('这不是有效的 PDF 文件。');
  const lib = await loadPdfjs();
  return lib.getDocument({
    data: new Uint8Array(bytes).slice(), isEvalSupported: false,
    cMapUrl: new URL('../vendor/pdfjs/cmaps/', import.meta.url).href, cMapPacked: true,
  }).promise;
}

// 新版 pdf.js 在加载任务上释放文档，旧版在文档对象上。
async function closePdf(doc) {
  if (typeof doc.destroy === 'function') await doc.destroy();
  else await doc.loadingTask?.destroy?.();
}

/** 提取 PDF 文字。扫描件抛错，提示用户粘贴。 */
export async function pdfToText(bytes) {
  const doc = await openPdf(bytes);
  try {
    const pages = [];
    for (let i = 1; i <= doc.numPages; i++) {
      const page = await doc.getPage(i);
      pages.push(pageText((await page.getTextContent()).items));
      page.cleanup();
    }
    const text = tidy(pages.join('\n\n'));
    if (looksScanned(text)) throw new Error('这份 PDF 读不出文字，可能是扫描件或图片。请直接粘贴简历文字。');
    return text;
  } finally {
    await closePdf(doc);
  }
}

/** 读取用户选择的简历文件，返回 {text, pdf}；pdf 为原始字节（仅 PDF），用于生成图片简历。 */
export async function readResumeFile(file) {
  const name = String(file?.name || '').toLowerCase();
  if (/\.(txt|md|markdown)$/.test(name) || file?.type === 'text/plain' || file?.type === 'text/markdown') {
    if (file.size > 1024 * 1024) throw new Error('文本简历不得超过 1 MB。');
    const text = tidy(await file.text());
    if (!text) throw new Error('文件是空的。');
    return { text, pdf: null };
  }
  if (name.endsWith('.pdf') || file?.type === 'application/pdf') {
    const bytes = await file.arrayBuffer();
    return { text: await pdfToText(bytes), pdf: bytes };
  }
  if (/\.(docx?|pages|wps)$/.test(name)) throw new Error('暂不支持 Word 文档，请另存为 PDF 后上传，或直接粘贴文字。');
  throw new Error('请上传 PDF、TXT 或 MD 格式的简历。');
}

/** 把 PDF 所有页按宽度 1654 像素竖向拼成一张图，返回 {bytes, name, info}。 */
export async function pdfToImage(bytes) {
  const doc = await openPdf(bytes);
  try {
    if (!doc.numPages) throw new Error('PDF 没有可显示的页面。');
    const tooLong = '简历过长，无法清晰地合成一张图片。请精简简历或直接上传图片。';
    if (doc.numPages > RENDER_MAX_PAGES) throw new Error(tooLong);
    const pages = [];
    let height = PAGE_GAP * (doc.numPages - 1);
    for (let i = 1; i <= doc.numPages; i++) {
      const page = await doc.getPage(i);
      const base = page.getViewport({ scale: 1 });
      const viewport = page.getViewport({ scale: RENDER_WIDTH / base.width });
      height += Math.ceil(viewport.height);
      if (height > RENDER_MAX_HEIGHT) throw new Error(tooLong);
      pages.push({ page, viewport });
    }
    const canvas = document.createElement('canvas');
    canvas.width = RENDER_WIDTH;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#e3e7ec';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    let top = 0;
    for (const { page, viewport } of pages) {
      const tile = document.createElement('canvas');
      tile.width = RENDER_WIDTH;
      tile.height = Math.ceil(viewport.height);
      const tctx = tile.getContext('2d');
      tctx.fillStyle = '#ffffff';
      tctx.fillRect(0, 0, tile.width, tile.height);
      await page.render({ canvasContext: tctx, viewport }).promise;
      ctx.drawImage(tile, 0, top);
      top += tile.height + PAGE_GAP;
      page.cleanup();
    }
    const blob = async (type, quality) => new Uint8Array(await (await new Promise(r => canvas.toBlob(r, type, quality))).arrayBuffer());
    let out = await blob('image/png');
    let name = 'resume.png';
    for (const q of [0.9, 0.8, 0.7]) {
      if (out.byteLength <= MAX_IMAGE_BYTES) break;
      out = await blob('image/jpeg', q);
      name = 'resume.jpg';
    }
    return { bytes: out, name, info: validateImage(name, out) };
  } finally {
    await closePdf(doc);
  }
}
