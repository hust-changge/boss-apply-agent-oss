#!/usr/bin/env python3
"""Stage 1 — harvest job cards from search pages into data/<run>/pool.jsonl.

Usage:
  python3 collect.py [--run run20261210] [--cities primary|supplement|all|武汉,北京]
                     [--queries "AI应用开发实习,RAG实习"] [--pages 1] [--max-groups 40] [--stop-file PATH]
                     [--modes 实习,校招/秋招] [--filters-json '{"common": {...}}']

BOSS 的筛选（求职类型/经验/学历/薪资/规模/融资/行业）直接拼进搜索链接，见 config.json →
search_filters 与 boss_filters.py。每个启用的模式（如「实习」「校招/秋招」）单独搜一遍。

Each (query, city, page, filters) group is appended to pool.jsonl immediately (crash-safe);
groups already done are recorded in groups_done.json and skipped on re-run.
Stops with exit code 3 on verification, 4 on login expiry, 5 on a persistent loading page.
"""
import argparse, json, os, random, sys, time, tempfile
from pathlib import Path

import boss_filters
import page_guard
from common import (browser_label, bump_pace, js, load_config, nav, norm_href, pace_factor,
                    probe, probe_help, read_jsonl, run_dir, search_filters)

# Only use recruiter status elements. Words like "在线" in a job description,
# company introduction or job title do not indicate recruiter activity.
HR_JS = r"""
  const hrLabel = root => {
    const status = '.boss-active-time, .boss-online, .boss-active, .boss-online-tag, .active-time, ' +
      '.boss-info .online, .job-boss-info .online, .boss-info .active-status, .boss-info .time, ' +
      '.boss-info .boss-last-time, .boss-info .boss-info-attr, .boss-info .last-time, .boss-info .name span, ' +
      '.job-boss-info .name span, .job-boss-info .active-status';
    const label = /^(?:(?:当前)?在线中?|刚刚|刚刚活跃|刚刚在线|刚才活跃|半小时前活跃|(?:今日|今天|昨日|昨天|前天|本周|近日|近几天)(?:活跃|在线)|(?:长期|很久|半年)(?:未活跃|不活跃)|半年前(?:活跃|在线)?|半年以前(?:活跃|在线)?|近?(?:\d{1,4}|[一二三四五六七八九十两]{1,2})(?:分钟|小时|天|日|周|个?月|年)(?:(?:之前|以前|前|内|以上)?(?:活跃|在线|未活跃)|之前|以前|前))$/;
    for (const el of root.querySelectorAll(status)) {
      if (!el.getClientRects().length || getComputedStyle(el).visibility !== 'visible' ||
          el.closest('.job-sec-text, .job-description')) continue;
      for (const text of [el.innerText, el.title, el.getAttribute('aria-label')]) {
        for (const line of (text || '').split('\n')) {
          const value = line.trim().replace(/\s+/g, '');
          if (label.test(value)) return value;
        }
      }
    }
    return '';
  };
"""

# A selected card alone cannot establish panel ownership during an asynchronous switch.
CARD_SCAN_JS = HR_JS + r"""
  const path = a => a && a.protocol === 'https:' && /(^|\.)zhipin\.com$/.test(a.hostname)
    && /^\/job_detail\/[\w.~\-]+\.html$/.test(a.pathname)
    ? a.pathname : '';
  const text = (root, s) => root.querySelector(s)?.innerText.trim() || '';
  const panels = new Map();
  for (const node of document.querySelectorAll('.job-sec-text')) {
    const panel = node.closest('.job-detail-box, .job-detail-container, .job-detail, .job-detail-wrap, .job-detail-content');
    if (!panel || panel.closest('li.job-card-box') || !node.getClientRects().length ||
        getComputedStyle(node).visibility !== 'visible' || node.scrollHeight > node.clientHeight + 2 ||
        /展开全文|展开全部|职位已关闭/.test(panel.innerText)) continue;
    const refs = new Set([...panel.querySelectorAll('a[href*="/job_detail/"]')].map(path).filter(Boolean));
    const jd = node.innerText.trim();
    if (refs.size !== 1 || jd.length < 60 || /…|\.\.\.$/.test(jd.slice(-3))) continue;
    const href = [...refs][0];
    const size = panel.innerText.split('\n').map(s => s.trim()).find(s => /^\d+(?:-\d+人|人以上)$/.test(s)) || '';
    const salary = text(panel,'.job-salary, .salary');
    const badges = [...panel.querySelectorAll('.job-info-primary .tag-list li, .job-banner .tag-list li')]
      .map(e => e.innerText.trim()).filter(Boolean);
    const hr_active = hrLabel(panel);
    panels.set(href, panels.has(href) ? null : {href, jd, size, salary, badges, hr_active, closed: false});
  }
  const cards = [...document.querySelectorAll('li.job-card-box')];
  const rows = cards.map(li => {
    const a = li.querySelector('a.job-name, .job-name a') || li.querySelector('.job-name')?.closest('a[href]');
    const href = path(a);
    return {title: a ? a.innerText.trim() : '', href, hr_active: panels.get(href)?.hr_active || hrLabel(li),
            company: text(li,'.boss-name'), loc: text(li,'.company-location'),
            salary: text(li,'.job-salary, .salary'), detail: panels.get(href),
            tags: [...li.querySelectorAll('.tag-list li')].map(x => x.innerText.trim())};
  });
  const rendered = rows.filter(row => row.detail);
  const hasPanel = rendered.length === 1 && panels.size === 1;
"""
CARDS_JS = '(() => {' + page_guard.GUARD_JS + CARD_SCAN_JS + r"""
  if (hasPanel) for (const row of rows) row.list_panel = true;
  return JSON.stringify(rows);
})()"""


def panel_script(card, click):
    """Read, or select once, the requested job in an already open supported search list."""
    target = {k: card[k] for k in ('href', 'title', 'company')}
    return r"""((target, click) => {""" + page_guard.GUARD_JS + r"""
      const reply = (state, detail) => JSON.stringify({state, detail, path: location.pathname, title: document.title});
      if (location.origin !== 'https://www.zhipin.com' || !/^\/web\/geek\/jobs?\/?$/.test(location.pathname))
        return reply('unavailable');
    """ + CARD_SCAN_JS + r"""
      const index = rows.findIndex(row => row.href === target.href);
      if (index < 0 || rows.filter(row => row.href === target.href).length !== 1) return reply('unavailable');
      const row = rows[index], card = cards[index];
      if (!row.company || !row.title || row.company !== target.company || row.title !== target.title)
        return reply('unavailable');
      if (row.detail) return reply('ready', row.detail);
      if (!click || !hasPanel || !card.getClientRects().length || getComputedStyle(card).visibility !== 'visible' ||
          card.matches('.active, .selected, [aria-selected=true], [aria-disabled=true]') ||
          card.closest('a, button, [role=button]')) return reply('unavailable');
      card.click();
      return reply('clicked', rendered[0].detail);
    })(""" + json.dumps(target) + ', ' + json.dumps(bool(click)) + ')'


def group_plan(cfg, cities, queries, overrides=None, *, mode_names=None, pages=1, verbose=False):
    """Build the same ordered, distinct group keys used by the workbench and old checkpoints."""
    sf = search_filters(cfg, overrides)
    options = boss_filters.load_options()
    groups, seen = [], set()
    for mode in mode_names or sf['active_modes'] or ['']:
        if mode and mode not in sf['modes']:
            raise ValueError(f'UNKNOWN_MODE {mode}（可选：{"、".join(sf["modes"])}）')
        selected = {**sf['common'], **(sf['modes'].get(mode) or {})} if mode else dict(sf['common'])
        params, warns = boss_filters.resolve(selected, options)
        sig = boss_filters.signature(params)
        if verbose:
            for warning in warns:
                print('WARN', f'[{mode or "默认"}]', warning)
            print(f'MODE {mode or "默认"}: {sig}')
        for query in queries:
            for city, code in cities.items():
                for page in range(1, pages + 1):
                    key = f'{query}|{code}|{page}' + (f'|{sig}' if params else '')
                    if key not in seen:
                        groups.append(dict(key=key, query=query, city=city, code=code, page=page,
                                           mode=mode, params=params))
                        seen.add(key)
    if verbose and not options['verified']:
        print('WARN 筛选编码来自内置兜底表，未经核实；建议在工作台点「从 BOSS 校准」或运行 boss_filters.py fetch。')
    return groups


def completed_keys(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return set()
    if not isinstance(data, list) or not all(isinstance(key, str) for key in data):
        raise ValueError('搜索进度文件格式错误，已停止采集。')
    return set(data)


def _publish(path, content):
    """Never truncate an existing file if the collector is interrupted mid-write."""
    stream = tempfile.NamedTemporaryFile('wb', dir=path.parent, delete=False)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)


def _append_rows(path, rows):
    if not rows and path.exists():
        return
    previous = path.read_bytes() if path.exists() else b''
    if previous and not previous.endswith(b'\n'):
        previous += b'\n'
    new = ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows)
    _publish(path, previous + new.encode('utf-8'))


def _event(group, stage, done, total, seconds=None):
    data = {k: group[k] for k in ('city', 'query', 'mode')}
    data.update(stage=stage, done=done, total=total, seconds=seconds)
    print('SEARCH_EVENT ' + json.dumps(data, ensure_ascii=False), flush=True)


def _wait(seconds, stopped):
    while seconds > 0 and not stopped():
        step = min(1, seconds)
        time.sleep(step)
        seconds -= step


def pause_on_page(guard, directory, browser):
    """Exit before completing the current group or recording a JD miss."""
    if guard == 'verification':
        factor = bump_pace(directory)
        print(f'BLOCKED — 请在 {browser} 完成验证后继续。本轮等待系数已调至 {factor:g}。', flush=True)
        sys.exit(3)
    if guard == 'login':
        print(f'LOGIN_REQUIRED — 请在 {browser} 重新登录 BOSS 直聘后继续。', flush=True)
        sys.exit(4)
    if guard == 'loading':
        print('LOAD_TIMEOUT — BOSS 直聘页面仍在加载，已保留进度，请稍后继续。', flush=True)
        sys.exit(5)


def collect_groups(directory, groups, limit, pace, stopped):
    pool_p = directory / 'pool.jsonl'
    groups_p = directory / 'groups_done.json'
    done = completed_keys(groups_p)
    seen = {norm_href(r['href']) for r in read_jsonl(pool_p)}
    pending = [g for g in groups if g['key'] not in done]
    completed = len(groups) - len(pending)
    for number, group in enumerate(pending):
        if stopped():
            return
        if number >= limit:
            print(f'MAX_GROUPS reached ({limit}); re-run to continue.')
            return
        q, city, mode, page = (group[k] for k in ('query', 'city', 'mode', 'page'))
        _event(group, 'start', completed, len(groups))
        started = time.monotonic()
        r = nav(boss_filters.search_url(q, group['code'], group['params'], page))
        if r.returncode != 0:
            print('NAV_FAIL', group['key'], r.stderr[:120])
            sys.exit(1)
        rows = []
        for _ in range(6):
            if stopped():
                return
            raw = js(CARDS_JS)
            result = json.loads(raw) if raw.startswith(('[', '{')) else []
            guard = page_guard.row_status(result) if isinstance(result, dict) else ''
            if guard and guard != 'loading':
                pause_on_page(guard, directory, browser_label())
            rows = result if isinstance(result, list) else []
            if rows:
                break
            _wait(1.5, stopped)
        if not rows and stopped():
            return
        if guard == 'loading':
            pause_on_page(guard, directory, browser_label())
        new, visible = [], []
        for row in rows:
            row['href'] = norm_href(row['href'])
            detail = row.pop('detail', None)
            row.update(city=city, query=q, mode=mode)
            # Query params can silently return another region. Check the actual card.
            if not row['href'] or city not in row['loc']:
                continue
            # A later search can supply a full JD for a known card.
            if detail and detail.get('href') == row['href']:
                visible.append({**detail, 'company': row['company'], 'title': row['title'],
                                'fetched_at': time.time()})
            if row['href'] not in seen:
                seen.add(row['href'])
                new.append(row)
        # Publish the completion marker last. If interrupted, replay skips already stored URLs.
        _append_rows(pool_p, new)
        if visible:
            _append_rows(directory / 'list_details.jsonl', visible)
        done.add(group['key'])
        _publish(groups_p, json.dumps(sorted(done), ensure_ascii=False).encode('utf-8'))
        completed += 1
        delay = pace * random.uniform(1.0, 1.5)
        _event(group, 'done', completed, len(groups), time.monotonic() - started + delay)
        print(f'[{completed}] {mode or "默认"} · {q} · {city} · p{page}: '
              f'cards={len(rows)} new={len(new)} pool={len(seen)}', flush=True)
        _wait(delay, stopped)
    print(f'DONE pool={len(seen)} -> {pool_p}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--run')
    ap.add_argument('--cities', default='primary')
    ap.add_argument('--queries')
    ap.add_argument('--pages', type=int, default=1)
    ap.add_argument('--max-groups', type=int, default=40)
    ap.add_argument('--stop-file', type=Path)
    ap.add_argument('--modes', help='comma-separated search_filters.modes names (default: active_modes)')
    ap.add_argument('--filters-json', help='JSON override for config search_filters (used by the workbench)')
    a = ap.parse_args()

    cfg = load_config()
    if a.cities in ('primary', 'supplement'):
        cities = cfg['cities_' + a.cities]
    elif a.cities == 'all':
        cities = {**cfg['cities_primary'], **cfg['cities_supplement']}
    else:
        allc = {**cfg['cities_primary'], **cfg['cities_supplement']}
        cities = {c: allc[c] for c in a.cities.split(',')}
    queries = a.queries.split(',') if a.queries else cfg['queries']
    pace = cfg['pace']['nav_seconds']
    try:
        groups = group_plan(cfg, cities, queries, json.loads(a.filters_json) if a.filters_json else None,
                            mode_names=a.modes.split(',') if a.modes else None, pages=a.pages, verbose=True)
    except ValueError as error:
        print(error)
        sys.exit(1)

    def stopped():
        return a.stop_file is not None and a.stop_file.exists()

    if stopped():
        return
    ok, msg = probe()
    if not ok:
        print('PROBE_FAIL', msg)
        print(probe_help())
        sys.exit(2)

    directory = Path(run_dir(a.run))
    collect_groups(directory, groups, a.max_groups, pace * pace_factor(directory), stopped)


if __name__ == '__main__':
    main()
