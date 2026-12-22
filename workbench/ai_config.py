"""Local AI preferences. Credentials stay in the ignored secrets file and are bound to the API base."""
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / 'data' / 'settings' / 'ai.json'
SECRETS = ROOT / 'secrets.local.json'
DEFAULT_URL = 'https://api.deepseek.com'
_LOCK = threading.RLock()


def _read(path):
    try:
        obj = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        raise ValueError(f'无法读取 {path.name}，请检查文件权限及 JSON 格式。') from None
    if not isinstance(obj, dict):
        raise ValueError(f'{path.name} 应为 JSON 对象。')
    return obj


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(mode='w', dir=path.parent, encoding='utf-8', delete=False)
    temp = Path(stream.name)
    try:
        with stream as f:
            json.dump(value, f, indent=2, ensure_ascii=False)
            f.write('\n')
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _text(value, name, max_size):
    if not isinstance(value, str) or len(value) > max_size:
        raise ValueError(f'{name} 应为不超过 {max_size} 字的文本。')
    return value.strip()


def _base_url(value):
    value = _text(value, 'API 地址', 1024).rstrip('/')
    try:
        url = urlsplit(value)
        valid = (url.hostname and url.port != 0 and url.username is None and
                 not re.search(r'[\s\\?#\x00-\x1f\x7f]', value) and value.isascii() and
                 (url.scheme == 'https' or
                  (url.scheme == 'http' and url.hostname in {'localhost', '127.0.0.1', '::1'})))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('请输入有效的 HTTPS API 地址，勿附加账号、密钥或查询参数。本机服务可用 HTTP。')
    return value


def _secret(value, webhook=False):
    if not value:
        return ''
    if webhook:
        if not re.fullmatch(r'https://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=[A-Za-z0-9_-]+', value):
            raise ValueError('请输入完整的企业微信群机器人 Webhook 地址。')
    elif not re.fullmatch(r'[!-~]+', value):
        raise ValueError('API Key 不可包含空格、中文或换行。')
    return value


def _options(config, saved):
    legacy = config.get('llm') or {}
    limits = config.get('greeting') or {}
    maximum = int(limits.get('max_chars', 130))
    base_url = _base_url(saved.get('base_url', legacy.get('base_url') or DEFAULT_URL))
    protocol = saved.get('protocol', 'auto')
    if protocol not in ('auto', 'chat', 'responses'):
        raise ValueError('请选择自动、Chat Completions 或 Responses 协议。')
    model = _text(saved.get('model', legacy.get('model') or 'deepseek-chat'), '模型名称', 200)
    if not model or re.search(r'\s', model):
        raise ValueError('请输入正确的模型名称。')
    target = saved.get('target_chars', min(int(limits.get('target_chars', 90)), maximum))
    if type(target) is not int or not 40 <= target <= maximum:
        raise ValueError(f'目标字数应为 40–{maximum} 的整数。')
    for name in ('enabled', 'webhook_enabled', 'clear_key', 'clear_webhook'):
        if name in saved and type(saved[name]) is not bool:
            raise ValueError('请检查开关设置。')
    return {'model': model, 'base_url': base_url, 'protocol': protocol, 'target_chars': target,
            'prompt': _text(saved.get('prompt', ''), '附加提示词', 3000),
            'enabled': saved.get('enabled', False), 'webhook_enabled': saved.get('webhook_enabled', False)}


def _resolve(config, preferences, private):
    options = _options(config, preferences)
    binding = private.get('workbench_ai', {})
    if not isinstance(binding, dict):
        raise ValueError('请检查 secrets.local.json 的 workbench_ai 配置。')
    # Legacy keys may only be used on the legacy endpoint. Never copy an environment key to disk.
    old_url = ((config.get('llm') or {}).get('base_url') or DEFAULT_URL).strip().rstrip('/')
    key = ''
    if binding.get('base_url', old_url) == options['base_url']:
        if binding.get('use_legacy', not binding) and options['base_url'] == old_url:
            key = os.environ.get('DEEPSEEK_API_KEY', '').strip() or private.get('deepseek_api_key', '')
        else:
            key = binding.get('api_key', '')
    key = _secret(_text(key, 'API Key', 4096))
    hook = _secret(_text(binding.get('webhook_url', ''), 'Webhook', 1024), True)
    options.update(api_key=key, webhook_url=hook, has_key=bool(key), has_webhook=bool(hook))
    options['enabled'] = preferences.get('enabled', bool(key))
    return options


def resolve(config):
    """Backend only. A caller must never serialize this dict to clients or logs."""
    with _LOCK:
        return _resolve(config, _read(SETTINGS), _read(SECRETS))


def public_config(config):
    resolved = resolve(config)
    return {k: v for k, v in resolved.items() if k not in ('api_key', 'webhook_url')}


def save(config, payload):
    if not isinstance(payload, dict):
        raise ValueError('AI 配置应为 JSON 对象。')
    with _LOCK:
        private = _read(SECRETS)
        current = _resolve(config, _read(SETTINGS), private)
        options = _options(config, {**current, **payload})
        key = _secret(_text(payload.get('api_key', ''), 'API Key', 4096))
        hook = _secret(_text(payload.get('webhook_url', ''), 'Webhook', 1024), True)
        if (key and payload.get('clear_key')) or (hook and payload.get('clear_webhook')):
            raise ValueError('请勿同时更新和删除同一密钥。')
        changed = current['base_url'] != options['base_url']
        if changed and current['has_key'] and not (key or payload.get('clear_key')):
            raise ValueError('API 地址已变更，请重新填写 API Key，或明确清除旧密钥。')
        binding = dict(private.get('workbench_ai', {}))
        if not binding and not changed:
            binding['use_legacy'] = True
        if key or payload.get('clear_key') or changed:
            binding.update(api_key=key, use_legacy=False)
        if payload.get('clear_key'):
            private.pop('deepseek_api_key', None)
        if hook or payload.get('clear_webhook'):
            binding['webhook_url'] = hook
        binding['base_url'] = options['base_url']
        private['workbench_ai'] = binding
        state = _resolve(config, options, private)
        if options['enabled'] and not state['has_key']:
            raise ValueError('请填写 API Key 后再启用 AI。')
        if options['webhook_enabled'] and not state['has_webhook']:
            raise ValueError('请填写企业微信 Webhook 地址后再启用通知。')
        _write(SECRETS, private)
        _write(SETTINGS, options)
        return public_config(config)
