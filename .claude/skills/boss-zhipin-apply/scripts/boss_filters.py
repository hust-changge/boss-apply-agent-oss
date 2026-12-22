#!/usr/bin/env python3
"""BOSS 直聘搜索筛选项（求职类型 / 经验 / 学历 / 薪资 / 规模 / 融资 / 行业）。

  python3 boss_filters.py fetch     # 从已登录的浏览器（Safari / Chrome）读取 BOSS 当前的筛选项和编码 -> data/boss_filters.json
  python3 boss_filters.py show      # 打印当前可用的筛选项（已读取的优先，否则用内置兜底表）
  python3 boss_filters.py url --query AI应用开发实习 --city 武汉   # 打印按 config.json 拼出的搜索链接

config.json 的 search_filters 用「名称」写（如 "experience": ["在校生", "应届生"]），
这里负责换成 BOSS 的编码拼进搜索链接，所以筛选项与 BOSS 网页保持一致：
BOSS 改版后重新 fetch 一次即可，不用改代码。

内置兜底表来自历史经验、未经本机核实（verified=false）。错误编码会被 BOSS 静默忽略或
返回别的结果，所以第一次使用前请先跑一次 fetch。求职类型（实习）没有可靠的兜底编码，
只有 fetch 成功后才会拼进链接；没拼进去时，本地规则仍会按标签/标题/JD 识别实习。
"""
import argparse, json, os, sys, time, urllib.parse
import page_guard
from common import *

FILTERS_PATH = os.path.join(DATA, 'boss_filters.json')
CATEGORIES = ('jobType', 'experience', 'degree', 'salary', 'scale', 'stage', 'industry')
LABELS = {'jobType': '求职类型', 'experience': '工作经验', 'degree': '学历要求', 'salary': '薪资待遇',
          'scale': '公司规模', 'stage': '融资阶段', 'industry': '公司行业'}
SINGLE = {'salary'}  # BOSS 网页里薪资是单选

FALLBACK = {
    'experience': [('108', '在校生'), ('102', '应届生'), ('101', '经验不限'), ('103', '1年以内'),
                   ('104', '1-3年'), ('105', '3-5年'), ('106', '5-10年'), ('107', '10年以上')],
    'degree': [('209', '初中及以下'), ('208', '中专/中技'), ('206', '高中'), ('202', '大专'),
               ('203', '本科'), ('204', '硕士'), ('205', '博士')],
    'salary': [('402', '3K以下'), ('403', '3-5K'), ('404', '5-10K'), ('405', '10-20K'),
               ('406', '20-50K'), ('407', '50K以上')],
    'scale': [('301', '0-20人'), ('302', '20-99人'), ('303', '100-499人'), ('304', '500-999人'),
              ('305', '1000-9999人'), ('306', '10000人以上')],
    'stage': [('801', '未融资'), ('802', '天使轮'), ('803', 'A轮'), ('804', 'B轮'), ('805', 'C轮'),
              ('806', 'D轮及以上'), ('807', '已上市'), ('808', '不需要融资')],
    'jobType': [],
    'industry': [],
}

# BOSS 接口字段名 -> 本项目的类别名
API_KEYS = {
    'jobTypeList': 'jobType', 'experienceList': 'experience', 'degreeList': 'degree',
    'salaryList': 'salary', 'scaleList': 'scale', 'stageList': 'stage', 'industryList': 'industry',
}
CONDITIONS_URL = '/wapi/zpgeek/pc/all/filter/conditions.json'
FETCH_JS = r"""(() => {""" + page_guard.GUARD_JS + r"""
  if (!window.__bossFilters) {
    window.__bossFilters = {state: 'pending'};
    fetch('""" + CONDITIONS_URL + r"""', {credentials: 'include'})
      .then(r => r.text())
      .then(t => { window.__bossFilters = {state: 'done', body: t}; })
      .catch(e => { window.__bossFilters = {state: 'error', body: String(e)}; });
  }
  return JSON.stringify(window.__bossFilters);
})()"""


def _fallback():
    return {'source': 'fallback', 'verified': False, 'fetched_at': None,
            'options': {k: [{'code': c, 'name': n} for c, n in v] for k, v in FALLBACK.items()}}


def load_options():
    """{'source', 'verified', 'fetched_at', 'options': {category: [{code, name}]}}"""
    try:
        with open(FILTERS_PATH, encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data.get('options'), dict):
            merged = _fallback()
            for k, v in data['options'].items():
                if v:
                    merged['options'][k] = v
            merged.update(source=data.get('source', 'boss'), verified=True, fetched_at=data.get('fetched_at'))
            return merged
    except (OSError, ValueError):
        pass
    return _fallback()


def _flatten(items):
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        code, name = str(it.get('code', '')).strip(), str(it.get('name', '')).strip()
        if code and code != '0' and name and name != '不限':
            out.append({'code': code, 'name': name})
        out.extend(_flatten(it.get('subLevelModelList')))
    seen, uniq = set(), []
    for o in out:
        if o['code'] not in seen:
            seen.add(o['code'])
            uniq.append(o)
    return uniq


def parse_conditions(body):
    """BOSS conditions 接口的原始 JSON -> {category: [{code, name}]}"""
    data = json.loads(body)
    zp = data.get('zpData') if isinstance(data, dict) else None
    if not isinstance(zp, dict):
        raise ValueError(f"接口没有返回 zpData（code={data.get('code') if isinstance(data, dict) else '?'}）")
    options = {}
    for key, cat in API_KEYS.items():
        if key in zp:
            options[cat] = _flatten(zp[key])
    if not any(options.values()):
        raise ValueError('接口返回里没有可识别的筛选项：' + ','.join(sorted(zp))[:200])
    return options


def resolve(selected, options=None):
    """{'experience': ['在校生', '应届生'], ...} -> ({'experience': '108,102'}, [warnings])

    Names not offered by BOSS are reported, never guessed."""
    options = options or load_options()
    params, warnings = {}, []
    for cat in CATEGORIES:
        names = [n for n in (selected or {}).get(cat) or [] if n]
        if not names:
            continue
        table = {o['name']: str(o['code']) for o in options['options'].get(cat, [])
                 if isinstance(o, dict) and o.get('name') and o.get('code')}
        codes = []
        for n in names:
            if n in table:
                codes.append(table[n])
            else:
                warnings.append(f'{LABELS[cat]}「{n}」没有对应的 BOSS 编码，未拼进搜索链接'
                                + ('（请先运行 boss_filters.py fetch）' if not options['verified'] else ''))
        if cat in SINGLE and len(codes) > 1:
            warnings.append(f'{LABELS[cat]}在 BOSS 只能单选，只用第一项「{names[0]}」')
            codes = codes[:1]
        if codes:
            params[cat] = ','.join(codes)
    return params, warnings


def signature(params):
    """Stable short text for a set of URL filters (part of the collect group key)."""
    return '&'.join(f'{k}={params[k]}' for k in sorted(params)) or '-'


def search_url(query, city_code, params=None, page=1):
    q = {'query': query, 'city': city_code, **(params or {})}
    if page > 1:
        q['page'] = page
    return f'{BASE}/web/geek/job?' + urllib.parse.urlencode(q, safe=',')


def fetch():
    ok, msg = probe()
    if not ok:
        print('PROBE_FAIL', msg)
        print(probe_help())
        sys.exit(2)
    tab = new_tab()
    r = tab_nav(tab, BASE + '/web/geek/job?query=%E5%AE%9E%E4%B9%A0&city=101200100')
    if r.returncode != 0:
        print('NAV_FAIL', r.stderr[:200])
        sys.exit(1)
    time.sleep(6)
    state = {}
    for _ in range(20):
        raw = js_tab(tab, FETCH_JS)
        try:
            state = json.loads(raw)
        except ValueError:
            state = {}
        guard = page_guard.row_status(state)
        if guard == 'verification':
            show_tab(tab)
            print(f'BLOCKED — 请在 {browser_label()} 里完成验证，然后重新校准。')
            sys.exit(3)
        if guard == 'login':
            show_tab(tab)
            print(f'LOGIN_REQUIRED — 请在 {browser_label()} 重新登录 BOSS 直聘后校准。')
            sys.exit(4)
        if not guard and state.get('state') in ('done', 'error'):
            break
        time.sleep(1)
    if guard == 'loading':
        print('LOAD_TIMEOUT — BOSS 直聘页面仍在加载，请稍后重新校准。')
        sys.exit(5)
    if state.get('state') != 'done':
        print('FETCH_FAIL', str(state)[:300])
        sys.exit(1)
    try:
        options = parse_conditions(state['body'])
    except ValueError as e:
        print('PARSE_FAIL', e)
        sys.exit(1)
    os.makedirs(DATA, exist_ok=True)
    out = {'source': 'boss', 'fetched_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'options': options}
    with open(FILTERS_PATH, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print('OK ->', FILTERS_PATH)
    for cat in CATEGORIES:
        names = [o['name'] for o in options.get(cat, [])]
        print(f'  {LABELS[cat]}: {len(names)} 项  ' + '、'.join(names[:12]) + (' …' if len(names) > 12 else ''))
    close_tabs([tab])


def show():
    opts = load_options()
    print(f"来源：{opts['source']}  已核实：{opts['verified']}  读取时间：{opts['fetched_at'] or '-'}")
    for cat in CATEGORIES:
        names = [f"{o['name']}({o['code']})" for o in opts['options'].get(cat, [])]
        print(f'{LABELS[cat]}: ' + ('、'.join(names) if names else '（无，需要 fetch）'))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['fetch', 'show', 'url'])
    ap.add_argument('--query', default='AI应用开发实习')
    ap.add_argument('--city', default='武汉')
    a = ap.parse_args()
    if a.cmd == 'fetch':
        fetch()
    elif a.cmd == 'show':
        show()
    else:
        cfg = load_config()
        cities = {**cfg['cities_primary'], **cfg['cities_supplement']}
        sf = search_filters(cfg)
        for mode in sf['active_modes'] or ['']:
            params, warns = resolve({**sf['common'], **(sf['modes'].get(mode) or {})})
            for w in warns:
                print('WARN', w)
            print(f'[{mode or "默认"}]', search_url(a.query, cities[a.city], params))
