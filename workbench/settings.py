"""Non-secret workbench defaults. Every live run owns a frozen copy of its choices."""
from copy import deepcopy
import json

from . import jd_batches


FILENAME = 'workbench-settings.json'
FILTER_KEYS = ('modes', 'common', 'local')
PIPELINE_DEFAULTS = {'jdConcurrency': 3, 'aiConcurrency': 1, 'queueLimit': 3}


def defaults(config, cities, filters, auto, image):
    """Preserve the old first-visit defaults without changing the CLI config."""
    cap = int(config['send']['max_per_run'])
    city = '武汉' if '武汉' in cities else next(iter(cities), None)
    return {
        'cities': [city] if city else [],
        'queries': list(config.get('queries', [])),
        'modes': list(filters.get('activeModes') or []),
        'common': deepcopy(filters.get('common', {})),
        'local': deepcopy(filters.get('local', {})),
        'maxSend': min(cap, int(auto['max_send'])),
        'gapMin': int(config['send'].get('gap_seconds_min', 0)),
        'gapMax': int(config['send'].get('gap_seconds_max', 0)),
        **PIPELINE_DEFAULTS,
        'mode': 'auto', 'attachImage': bool(image and image.get('source')),
        'excludeCompanies': [],
    }


def _integer(raw, key, title, low, high):
    value = raw.get(key)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{title}请填写 {low}–{high} 的整数。')
    return value


def _boolean(raw, key):
    value = raw.get(key)
    if type(value) is not bool:
        raise ValueError('请检查附图开关。')
    return value


def clean(raw, cities, cap, filters):
    """Explicit allow-list. An authorization, token or secret is never a preference."""
    selected = raw.get('cities')
    if (not isinstance(selected, list) or not selected or
            any(not isinstance(s, str) or s not in cities for s in selected)):
        raise ValueError('请选择至少一个支持的城市。')
    queries = raw.get('queries')
    if (not isinstance(queries, list) or not 1 <= len(queries) <= 20 or
            any(not isinstance(q, str) or not q.strip() or len(q) > 100 or
                any(char in q for char in (',', '\n', '\r', '\x00')) for q in queries)):
        raise ValueError('请填写 1–20 条职位关键词，每条最多 100 个字。')
    companies = raw.get('excludeCompanies')
    if (not isinstance(companies, list) or
            any(not isinstance(c, str) or len(c) > 200 or '\n' in c or '\r' in c for c in companies)):
        raise ValueError('排除公司请按一行一家填写，每条最多 200 个字。')
    if raw.get('mode') not in ('manual', 'auto'):
        raise ValueError('请选择手动审核或自动投递。')
    minimum = _integer(raw, 'gapMin', '最短发送间隔（秒）', 0, 86400)
    maximum = _integer(raw, 'gapMax', '最长发送间隔（秒）', 0, 86400)
    if maximum < minimum:
        raise ValueError('最长发送间隔不能小于最短间隔。')
    # Upgrade earlier profiles without treating explicit nulls or zeros as defaults.
    pipeline = {**PIPELINE_DEFAULTS, **raw}
    return {
        'cities': list(dict.fromkeys(selected)), 'queries': list(dict.fromkeys(q.strip() for q in queries)),
        'excludeCompanies': list(dict.fromkeys(c.strip() for c in companies if c.strip())),
        'gapMin': minimum, 'gapMax': maximum, 'mode': raw['mode'],
        'maxSend': _integer(raw, 'maxSend', '本轮投递上限', 1, cap),
        'jdConcurrency': _integer(pipeline, 'jdConcurrency', 'JD 并发数', 1, 3),
        'aiConcurrency': _integer(pipeline, 'aiConcurrency', 'AI 并发数', 1, 3),
        'queueLimit': _integer(pipeline, 'queueLimit', '待发送队列上限', 1, 10),
        'attachImage': _boolean(raw, 'attachImage'),
        **deepcopy(filters),
    }


def read(directory):
    try:
        raw = json.loads((directory / FILENAME).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    if not isinstance(raw, dict):
        raise ValueError('投递设置格式异常。')
    return raw


def save(directory, preferences):
    jd_batches.atomic_json(directory / FILENAME, preferences)


def filters_for_run(preferences):
    return {key: deepcopy(preferences[key]) for key in FILTER_KEYS}


def immediate_auto(run):
    """Use the active run's explicit interval, even if next-run preferences change."""
    prefs = run.get('settings') or {}
    return (run.get('mode') == 'live' and bool(run.get('auto'))
            and prefs.get('gapMin') == 0 and prefs.get('gapMax') == 0)


def gap_args(run):
    # Old checkpoints predate per-run timing. Leave them on the original CLI defaults.
    prefs = run.get('settings') or {}
    if 'gapMin' not in prefs or 'gapMax' not in prefs:
        return ()
    return '--gap-min', str(prefs['gapMin']), '--gap-max', str(prefs['gapMax'])
