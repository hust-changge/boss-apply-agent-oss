#!/usr/bin/env python3
"""Read a bounded number of JDs with one reusable detail tab.

  python3 fetch_jd.py --run runYYYYMMDD [--limit 0] [--target 0] [--stop-on-match]

--limit bounds visits (including misses), --target optionally caps the number
passing the JD rules. --stop-on-match returns on the first new passing JD
in this invocation. Results are appended immediately, and unreadable jobs
are tracked separately so they do not monopolize repeated calls. A site
challenge leaves the tab open and exits with code 3 for manual verification.
Login expiry and persistent loading return 4 and 5 without recording a miss.
"""
import argparse
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time

import common
import jd_sources
import page_guard
import rules
from collect import HR_JS, panel_script, pause_on_page
from common import (BASE, append_jsonl, browser_label, close_tabs, js_tab, load_config, new_tab,
                    norm_href, pace_factor, probe, probe_help, read_jsonl, run_dir, show_tab, tab_nav)
import filter as rule_filter

DETAIL_JS = '(() => {' + page_guard.GUARD_JS + HR_JS + r"""
  const q = s => document.querySelector(s);
  const jdEl = q('.job-sec-text') || q('.job-sec-box') || q('[class*=job-sec]');
  const body = document.body ? document.body.innerText : '';
  const lines = body.split('\n').map(s => s.trim()).filter(Boolean);
  const size = lines.find(l => /^(\d+-\d+人|\d+人以上)$/.test(l)) || '';
  const salaryRe = /^\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?(?:K|k|元\/天|元\/时|元\/月|元\/周)(?:·\d+薪)?$/;
  const salaryEl = q('.job-banner .salary') || q('.info-primary .salary') || q('.salary');
  let salary = salaryEl ? salaryEl.innerText.trim() : '';
  if (!salaryRe.test(salary)) salary = lines.slice(0, 80).find(l => salaryRe.test(l)) || '';
  const badgeRe = /^(?:\d+天\/周|\d+个月|在校\/应届|应届生?|在校生?|经验不限|\d+-\d+年|\d+年以[内上]|本科|硕士|博士|大专|学历不限|\d{2,4}届.*|实习|全职|兼职)$/;
  const banner = q('.job-banner') || q('.info-primary');
  const scope = (banner ? banner.innerText : lines.slice(0, 80).join('\n')).split('\n').map(s => s.trim());
  const badges = [...new Set(scope.filter(l => l.length <= 14 && badgeRe.test(l)))];
  const recruiter = q('.job-detail .job-boss-info, .job-detail .boss-info, .job-boss-info, .job-detail .boss-card');
  return JSON.stringify({title: document.title, path: location.pathname, hr_active: recruiter ? hrLabel(recruiter) : '',
    jd: jdEl ? jdEl.innerText.trim() : '', size, salary, badges, closed: body.includes('职位已关闭')});
})()"""


def wait_for(seconds, stopped):
    """Interruptible delay, including in long breaks between batches."""
    while seconds > 0:
        if stopped():
            return False
        chunk = min(seconds, 1.0)
        time.sleep(chunk)
        seconds -= chunk
    return not stopped()


def needs_verification(row):
    """A BOSS verification page can load with a blank document title."""
    return page_guard.row_status(row) == 'verification'


def read_one(t, h, stopped=lambda: False):
    """Read the currently loaded page. Never navigate to retry a missing job."""
    guard = ''
    for attempt in range(3):
        try:
            row = json.loads(js_tab(t, DETAIL_JS, timeout=5))
        except (ValueError, TypeError, subprocess.TimeoutExpired):
            row = None
        if isinstance(row, dict):
            guard = page_guard.row_status(row)
            if guard in ('verification', 'login'):
                return guard
            jd = (row.get('jd') or '').strip()
            if not guard and row.get('path') == h and (jd or row.get('closed')):
                return {'href': h, 'jd': jd, 'size': row.get('size', ''), 'salary': row.get('salary', ''),
                        'hr_active': row.get('hr_active', ''),
                        'badges': row.get('badges', []), 'closed': bool(row.get('closed'))}
        if attempt < 2 and not wait_for(1.5, stopped):
            return None
    return guard or None


def list_action(card, click):
    try:
        status = json.loads(common.js(panel_script(card, click), timeout=5))
    except (ValueError, TypeError, subprocess.TimeoutExpired):
        return {}  # Uncertain whether a click occurred. Never try a second click.
    return status if isinstance(status, dict) else {}


def read_panel(card, filters, delay, stopped):
    """One slot = one card or one detail navigation, never both after a click."""
    if stopped() or not card.get('list_panel') or not card.get('company') or not card.get('title'):
        return 'UNAVAILABLE'
    # Only a guarded loading response guarantees that the action did not click.
    for attempt in range(3):
        status = list_action(card, True)
        guard = page_guard.row_status(status)
        if guard in ('verification', 'login'):
            return guard
        if not guard or status.get('state') == 'clicked':
            break
        if attempt == 2:
            return guard
        if not wait_for(1.5, stopped):
            return None
    if status.get('state') == 'unavailable':
        return 'UNAVAILABLE'
    clicked = status.get('state') == 'clicked'
    previous = (status.get('detail') or {}).get('jd') if clicked else ''
    if clicked:
        wait_for(delay, stopped)
    for attempt in range(3):
        if clicked:
            status = list_action(card, False)
            guard = page_guard.row_status(status)
            if guard in ('verification', 'login'):
                return guard
        row = status.get('detail')
        if (not guard and status.get('state') == 'ready' and isinstance(row, dict) and row.get('href') == card['href']
                and row.get('jd') != previous and jd_sources.usable(row, 'list', card, filters)):
            return row
        if not clicked:
            return 'UNAVAILABLE' if status.get('state') == 'ready' else None
        if attempt < 2 and not wait_for(1.5, stopped):
            return None
    return guard or None


def pending_jobs(directory, cfg, accepted, cards=None):
    """Prefer one job per company before reading a second JD from the same company."""
    d = Path(directory)
    cands = cards if cards is not None else json.loads((d / 'cands.json').read_text(encoding='utf-8'))
    seen = {norm_href(x['href']) for x in read_jsonl(d / 'details.jsonl')
            if (x.get('jd') or '').strip() or x.get('closed')}
    seen.update(norm_href(x['href']) for x in read_jsonl(d / 'jd_misses.jsonl'))
    # A previous mini-batch may have contacted more companies since cands.json was made.
    seen.update(common.all_sent_hrefs(cfg))
    selected = {job['company'] for job in accepted if job.get('company')
                and cfg.get('one_job_per_company_per_round')}
    selected.update(common.ledger_companies(cfg))
    exclude_inactive = common.local_filters(cfg, d).get('exclude_inactive_hr') is True
    primary, deferred, companies = [], [], set()
    for job in sorted(cands, key=lambda row: (-rules.hr_priority(row.get('hr_active')), -(row.get('priority') or 0))):
        href = norm_href(job.get('href'))
        company = job.get('company')
        if (not href or href in seen or company in selected
                or (exclude_inactive and rules.hr_priority(job.get('hr_active')) == 0)):
            continue
        seen.add(href)
        (deferred if company and company in companies else primary).append((href, company))
        companies.add(company)
    return primary + deferred


def remaining(directory, cfg, accepted=None):
    """How many candidates can still be visited, excluding saved and deferred misses."""
    if not (Path(directory) / 'cands.json').exists():
        return 0
    if accepted is None:
        accepted = rule_filter.shortlist(directory, cfg)[0] if cfg.get('one_job_per_company_per_round') else []
    return len(pending_jobs(directory, cfg, accepted))


def _visits_since_rest(d, interval):
    """Persist the rest boundary across small invocations and handle pre-upgrade batches."""
    try:
        return int((d / 'jd_visits.txt').read_text(encoding='ascii'))
    except (OSError, ValueError):
        # Before the counter was introduced all saved JDs came from actual detail pages.
        old = sum(1 for row in read_jsonl(d / 'details.jsonl') if not row.get('source'))
        return (old - 1) % interval + 1 if old and interval else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--run')
    ap.add_argument('--tabs', type=int, help='legacy option; always reuses one tab')
    ap.add_argument('--limit', type=int, default=0, help='maximum new visits, zero for no limit')
    ap.add_argument('--target', type=int, default=0, help='stop once this many jobs pass the JD rules')
    ap.add_argument('--stop-on-match', action='store_true', help='stop at the first newly read JD that passes')
    ap.add_argument('--stop-file', help='stop cleanly when this file appears')
    a = ap.parse_args()
    if a.limit < 0 or a.target < 0:
        ap.error('limit and target must be non-negative')
    cfg = load_config()
    d = Path(run_dir(a.run))
    accepted = rule_filter.shortlist(d, cfg)[0]
    cards = json.loads((d / 'cands.json').read_text(encoding='utf-8'))
    todo = pending_jobs(d, cfg, accepted, cards)
    by_href = {norm_href(c['href']): c for c in cards}
    filters = common.local_filters(cfg, d)
    if not todo or (a.target and len(accepted) >= a.target):
        print('DONE (nothing to fetch)')
        return
    pace = cfg.get('pace', {})
    factor = pace_factor(d)
    wait = max(0, pace.get('tab_wait_seconds', 7))
    extra = max(0, pace.get('extra_wait_seconds', 3))
    interval = max(0, int(pace.get('rest_every', 0)))
    rest = max(0, pace.get('rest_seconds', 0))
    # A resumed run may still have a counter from before breaks were disabled.
    since_rest = _visits_since_rest(d, interval) if interval and rest else None
    budget = min(a.limit or len(todo), len(todo))
    print(f'本批最多读取 {budget} 个岗位，优先读取列表，等待系数 {factor:g}。', flush=True)

    def stopped():
        return bool(a.stop_file and os.path.exists(a.stop_file))

    if stopped():
        print('STOP (USER_PAUSE 用户暂停)')
        return
    ok, msg = probe()
    if not ok:
        print('PROBE_FAIL', msg)
        print(probe_help())
        sys.exit(2)

    tab = None
    keep = []
    visited = 0
    selected = set()
    try:
        for h, company in todo:
            if visited >= budget or stopped():
                break
            if company and company in selected:
                continue
            if since_rest is not None and since_rest >= interval:
                print(f'已累计读取 {since_rest} 个岗位，休息 {rest * factor:g} 秒。', flush=True)
                if not wait_for(rest * factor, stopped):
                    break
                since_rest = 0
            if stopped():
                break
            visited += 1
            job = by_href[h]
            print('RUN_EVENT ' + json.dumps(dict(stage='details', href=h, company=company,
                                                 title=job.get('title'), loc=job.get('loc'),
                                                 salary=job.get('salary'))), flush=True)
            if since_rest is not None:
                since_rest += 1
                (d / 'jd_visits.txt').write_text(str(since_rest), encoding='ascii')
            delay = (wait + random.uniform(0, extra)) * factor
            source = 'list'
            row = read_panel(by_href[h], filters, delay, stopped)
            if row == 'UNAVAILABLE':
                if stopped():
                    break
                source = 'detail'
                if tab is None:
                    tab = new_tab()
                try:
                    result = tab_nav(tab, BASE + h)
                except subprocess.TimeoutExpired:
                    result = None
                if not result or result.returncode:
                    print('PROBE_FAIL 详情页连接中断，请检查浏览器。', flush=True)
                    sys.exit(2)
                wait_for(delay, stopped)
                row = read_one(tab, h, stopped)
            if row in ('verification', 'login', 'loading'):
                if source == 'detail':
                    keep = [tab]
                    show_tab(tab)
                else:
                    common.activate()
                pause_on_page(row, d, browser_label())
            if row is None:
                if stopped():
                    break
                append_jsonl(d / 'jd_misses.jsonl', [{'href': h, 'at': time.time()}])
                print(f'JD_MISS [{visited}/{budget}] 岗位详情加载超时或未读到内容，已单独记录，本轮跳过。', flush=True)
                continue
            append_jsonl(d / 'details.jsonl', [{**row, 'fetched_at': time.time(), 'source': source}])
            print(f'JD_SAVED [{visited}/{budget}] ok=1 source={source}', flush=True)
            if cfg.get('one_job_per_company_per_round') or a.target or a.stop_on_match:
                accepted = rule_filter.shortlist(d, cfg)[0]
                if cfg.get('one_job_per_company_per_round'):
                    selected = {job['company'] for job in accepted if job.get('company')}
            if a.target:
                print(f'passed={len(accepted)}/{a.target}', flush=True)
                if len(accepted) >= a.target:
                    break
            if a.stop_on_match and any(norm_href(job['href']) == h for job in accepted):
                break
        print('STOP (USER_PAUSE 用户暂停)' if stopped() else f'本批结束，处理 {visited} 个岗位。')
    finally:
        if tab is not None:
            close_tabs([tab], keep)


if __name__ == '__main__':
    main()
