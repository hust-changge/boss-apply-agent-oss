// 图片简历：校验用户上传的 PNG/JPEG，或由 PDF 渲染得到的图片。移植自 scripts/image_resume.py。
export const MAX_IMAGE_BYTES = 4 * 1024 * 1024;
const MAX_PIXELS = 40_000_000;

/** 读出图片格式和尺寸；不是完整的 PNG/JPEG 时抛错。 */
export function imageFormat(bytes) {
  const b = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const u32 = i => ((b[i] << 24) | (b[i + 1] << 16) | (b[i + 2] << 8) | b[i + 3]) >>> 0;
  const png = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
  if (png.every((v, i) => b[i] === v)) {
    // IHDR 必须紧跟签名，结尾必须是空的 IEND 块，中间至少有一个 IDAT。
    const ihdr = String.fromCharCode(...b.slice(12, 16));
    const tail = String.fromCharCode(...b.slice(b.length - 8, b.length - 4));
    const hasData = (() => {
      for (let pos = 8; pos + 8 <= b.length;) {
        const size = u32(pos);
        const kind = String.fromCharCode(...b.slice(pos + 4, pos + 8));
        if (kind === 'IDAT') return true;
        pos += 12 + size;
      }
      return false;
    })();
    if (ihdr === 'IHDR' && u32(8) === 13 && tail === 'IEND' && u32(b.length - 12) === 0 && hasData) {
      return { mime: 'image/png', width: u32(16), height: u32(20) };
    }
  } else if (b[0] === 0xff && b[1] === 0xd8 && b[b.length - 2] === 0xff && b[b.length - 1] === 0xd9) {
    let pos = 2;
    let dims = null;
    while (pos + 4 < b.length && b[pos] === 0xff) {
      const marker = b[pos + 1];
      if (marker === 0xff) { pos++; continue; }
      const length = (b[pos + 2] << 8) | b[pos + 3];
      if (length < 2 || pos + 2 + length >= b.length) break;
      if ([0xc0, 0xc1, 0xc2].includes(marker) && length >= 8) {
        dims = { height: (b[pos + 5] << 8) | b[pos + 6], width: (b[pos + 7] << 8) | b[pos + 8] };
      }
      if (marker === 0xda && dims) return { mime: 'image/jpeg', ...dims };
      pos += 2 + length;
    }
  }
  throw new Error('请上传有效的 PNG 或 JPEG 图片。');
}

/** 校验文件名、大小、格式和尺寸，返回 {mime, width, height, size, ext}。 */
export function validateImage(name, bytes) {
  const size = bytes?.byteLength ?? bytes?.length ?? 0;
  if (!size || size > MAX_IMAGE_BYTES) throw new Error('请选择不超过 4 MB 的图片简历。');
  const info = imageFormat(bytes);
  const ext = (String(name || '').toLowerCase().match(/\.[a-z]+$/) || [''])[0];
  const allowed = info.mime === 'image/png' ? ['.png'] : ['.jpg', '.jpeg'];
  if (!allowed.includes(ext)) throw new Error('文件名与图片格式不一致。');
  if (!info.width || !info.height || info.width * info.height > MAX_PIXELS) throw new Error('图片尺寸无效或过大，请压缩后重试。');
  return { ...info, size, ext: info.mime === 'image/png' ? '.png' : '.jpg' };
}

export function toBase64(bytes) {
  let out = '';
  const b = new Uint8Array(bytes);
  for (let i = 0; i < b.length; i += 0x8000) out += String.fromCharCode(...b.subarray(i, i + 0x8000));
  return btoa(out);
}

export function fromBase64(text) {
  return Uint8Array.from(atob(text), c => c.charCodeAt(0));
}

export async function sha256(bytes) {
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return [...new Uint8Array(digest)].map(x => x.toString(16).padStart(2, '0')).join('');
}

/** 发送时的图片须与本批开始时一致。旧任务没有记录时不做比较。 */
export function imageMatches(snapshot, img) {
  return snapshot === undefined || (img?.digest || '') === snapshot;
}
