"""Optional, explicitly chosen image attachment for an already verified text greeting."""
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import time

MAX_BYTES = 4 * 1024 * 1024


class VerificationRequired(Exception):
    pass


def _file(data):
    return Path(data) / 'resume' / 'greeting-image.json'


def _format(blob):
    if blob.startswith(b'\x89PNG\r\n\x1a\n'):
        pos, seen = 8, set()
        while pos + 12 <= len(blob):
            size, kind = struct.unpack_from('>I4s', blob, pos)
            end = pos + 8 + size
            if end + 4 > len(blob) or binascii.crc32(blob[pos + 4:end]) != int.from_bytes(blob[end:end + 4], 'big'):
                break
            if not seen:
                if kind != b'IHDR' or size != 13:
                    break
                width, height = struct.unpack_from('>II', blob, pos + 8)
            elif kind == b'IEND' and not size and end + 4 == len(blob) and b'IDAT' in seen:
                return 'image/png', width, height
            seen.add(kind)
            pos = end + 4
    elif blob.startswith(b'\xff\xd8') and blob.endswith(b'\xff\xd9'):
        pos = 2
        dims = None
        while pos + 4 < len(blob) and blob[pos] == 255:
            marker = blob[pos + 1]
            if marker == 255:
                pos += 1
                continue
            length = int.from_bytes(blob[pos + 2:pos + 4], 'big')
            if length < 2 or pos + 2 + length >= len(blob):
                break
            if marker in (192, 193, 194) and length >= 8:
                height, width = struct.unpack_from('>HH', blob, pos + 5)
                dims = width, height
            if marker == 218 and dims:
                return 'image/jpeg', *dims
            pos += 2 + length
    raise ValueError('请上传有效的 PNG 或 JPEG 图片。')


def _validate(name, encoded):
    if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError('请选择不超过 4 MB 的图片简历。')
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise ValueError('图片文件名无效。')
    try:
        blob = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('图片数据无法读取。') from None
    if not 0 < len(blob) <= MAX_BYTES:
        raise ValueError('请选择不超过 4 MB 的图片简历。')
    mime, width, height = _format(blob)
    ext = Path(name).suffix.lower()
    if ext not in (('.png',) if mime == 'image/png' else ('.jpg', '.jpeg')):
        raise ValueError('文件名与图片格式不一致。')
    if not width or not height or width * height > 40_000_000:
        raise ValueError('图片尺寸无效或过大，请压缩后重试。')
    return dict(name=Path(name.replace('\\', '/')).name, digest=hashlib.sha256(blob).hexdigest(),
                size=len(blob)), mime


def store(data, name, encoded, *, source=None):
    meta, _ = _validate(name, encoded)
    item = dict(name=meta['name'], base64=encoded)
    if source in ('pdf', 'text'):
        item['source'] = meta['source'] = source
    path = _file(data)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as temp:
        filename = Path(temp.name)
    try:
        filename.write_text(json.dumps(item), encoding='utf-8')
        os.replace(filename, path)
    finally:
        filename.unlink(missing_ok=True)
    return meta


def _read(data):
    item = json.loads(_file(data).read_text(encoding='utf-8'))
    meta, mime = _validate(item['name'], item['base64'])
    if item.get('source') in ('pdf', 'text'):
        meta['source'] = item['source']
    return meta, mime, item['base64']


def preview(data, expected):
    meta, mime, encoded = _read(data)
    if not expected or meta != expected:
        raise ValueError('图片已更换，请刷新后重新预览。')
    return dict(mime=mime, base64=encoded, digest=meta['digest'])


def info(data):
    try:
        return _read(data)[0]
    except (OSError, ValueError, TypeError, KeyError):
        return None


def remove(data):
    _file(data).unlink(missing_ok=True)


# The input must belong to this conversation. Never click a second "start chat" to find an upload control.
_STATE = r"""
const own = Array.from(record.querySelectorAll('.message-item.item-myself, .message-item.is-me'));
const photos = own.filter(m => m.querySelector('.message-content img, .message-image, .image-content, .message-img'));
const last = photos[photos.length - 1];
const state = last ? [last.innerText, last.className, ...Array.from(last.querySelectorAll('[class]'), n=>n.className)].join(' ') : '';
"""
_UPLOAD = r"""
if (dialogs.length || outOfQuota || !messageText(record.innerText).includes(messageText(GREETING))) return 'SKIP';
const controls = [...chat.querySelectorAll('input[type=file]:not(:disabled)')].filter(f => {
  if (f.closest('[aria-disabled=true], :disabled')) return false;
  if (!f.accept.trim()) {
    // Some BOSS photo buttons omit accept. A generic attachment input is never enough.
    const label = f.closest('[aria-label]');
    return label && label !== chat && chat.contains(label) && label.getAttribute('aria-label') === '发送图片';
  }
  const accepted = f.accept.toLowerCase().split(',').map(x => x.trim());
  return accepted.includes('image/*') || accepted.includes(MIME) || accepted.includes(EXT) ||
    (EXT === '.jpg' && accepted.includes('.jpeg'));
});
if (controls.length !== 1) return 'SKIP';
const bytes = Uint8Array.from(atob(ENCODED), c => c.charCodeAt(0));
const transfer = new DataTransfer();
transfer.items.add(new File([bytes], 'resume' + EXT, {type:MIME}));
controls[0].files = transfer.files;
controls[0].dispatchEvent(new Event('change',{bubbles:true}));
return 'UPLOADED:' + photos.length;
"""
_POLL = r"""
if (photos.length <= BASELINE) return 'WAIT';
if (/upload-fail|upload-error|send-fail|send-error|message-fail|上传失败|发送失败|重新发送|点击重试/i.test(state)) return 'FAILED';
if (/uploading|sending|upload-progress|send-progress|上传中|发送中/i.test(state)) return 'WAIT';
return 'VISIBLE';
"""


def send_after_text(directory, item, guard, chat_js):
    """One upload attempt only. Lack of an unambiguous image echo leaves it unconfirmed."""
    if not item.get('image_sha256') or not item.get('greeting'):
        return 'skipped'
    try:
        meta, mime, encoded = _read(Path(directory).parent)
    except (OSError, ValueError, TypeError, KeyError):
        return 'skipped'
    if meta['digest'] != item['image_sha256'] or guard != json.dumps(item['guard']):
        return 'skipped'
    guard_js = 'if(!inChat || !record || !matchesGuard(' + guard + ')) return "SKIP";\n' + _STATE
    fields = {'GREETING': item['greeting'], 'MIME': mime, 'EXT': '.png' if mime == 'image/png' else '.jpg',
              'ENCODED': encoded}
    code = ''.join('const ' + key + '=' + json.dumps(value) + ';\n' for key, value in fields.items())
    result = chat_js(guard_js + code + _UPLOAD, mutate=True)
    if result == 'CAPTCHA_STOP':
        raise VerificationRequired()
    if result in ('LOGIN_REQUIRED', 'PAGE_TIMEOUT'):
        return result
    if result in ('SKIP', 'WRONG_CHAT', 'USER_PAUSE'):
        return 'skipped'
    if not result or not result.startswith('UPLOADED:'):
        return 'uncertain'
    baseline = int(result.split(':', 1)[1])
    ready = 0
    for _ in range(18):
        time.sleep(1)
        result = chat_js(guard_js + 'const BASELINE=' + str(baseline) + ';\n' + _POLL)
        if result == 'CAPTCHA_STOP':
            raise VerificationRequired()
        if result in ('LOGIN_REQUIRED', 'PAGE_TIMEOUT'):
            return result
        if result in ('FAILED', 'SKIP', 'WRONG_CHAT'):
            break
        ready = ready + 1 if result == 'VISIBLE' else 0
        if ready >= 3:
            return 'confirmed'
    return 'uncertain'
