#!/usr/bin/env python3
"""Stages 2 & 4 — rule filters (deterministic; never count in your head).

  python3 filter.py titles --run runYYYYMMDD
      pool.jsonl -> cands.json   (title regex, social-hire tags, already-sent, excluded companies)
      + `priority` per candidate, used by fetch_jd.py to read the likeliest matches first
  python3 filter.py jds --run runYYYYMMDD
      details.jsonl + cands.json -> reviewed.json  (closed, company size, shell words,
      hard requirements, recruit type 实习/校招/秋招/春招, 届别, 出勤天数, 实习时长, 薪资下限,
      one job per company)

Local rules live in config.json → local_filters (see rules.py for the parsing).
reviewed.json is a SHORTLIST for Claude to read JD by JD — not a send list. Each kept row
carries `recruit_types`, `salary`, `days_per_week`, `months`, `grad_years` and `flags`
(things to check by hand, e.g. 规模未知 / 需核对届别). Every drop is written to
drops_<stage>.json with its reason so rules can be audited.
"""
import argparse, json, os, re, sys, tempfile
from collections import Counter
from pathlib import Path
from common import *
import rules


def size_ok(size, floor):
    """Kept for callers of the old API: unknown size fails closed."""
    lo = rules.size_floor(size)
    return lo is not None and lo >= floor


def card_rejection(card, filters):
    """Reject only explicit conflicts visible before fetching the full JD."""
    if filters.get('exclude_inactive_hr') is True and rules.hr_priority(card.get('hr_active')) == 0:
        return 'hr_inactive'
    salary = rules.norm(card.get('salary', '')).strip()
    quoted = re.fullmatch(r'(\d{1,8}(?:\.\d{1,2})?)(?:-(\d{1,8}(?:\.\d{1,2})?))?\s*(K|k|元/天|元/时|元/月|元/周)(?:·\d+薪)?', salary)
    if quoted:
        # At this stage defer ambiguous/overlapping ranges to the actual job page.
        ceiling = rules.parse_salary((quoted[2] or quoted[1]) + quoted[3])
        if ceiling and ceiling['daily'] < (filters.get('min_salary_daily') or 0):
            return 'card_salary_daily'
        if ceiling and ceiling['monthly_k'] < (filters.get('min_salary_monthly_k') or 0):
            return 'card_salary_monthly'
    tags = [rules.norm(tag).strip() for tag in card.get('tags', [])]
    allowed = set(filters.get('recruit_types') or ())
    if allowed:
        head = rules.norm(card['title']) + ' ' + ' '.join(tags)
        exclusive = re.search(r'(?:仅限|只招|仅招)(日常实习|暑期实习|秋招|春招|校招)(?:生)?(?:\s|$)', head)
        if exclusive and exclusive[1] not in allowed and not (rules.recruit_types(card['title'], tags) & allowed):
            return 'card_recruit_type'
    for tag in tags:
        if re.fullmatch(r'[1-7]天/周', tag) and filters.get('max_days_per_week'):
            if int(tag[0]) > filters['max_days_per_week']:
                return 'card_days_per_week'
        if re.fullmatch(r'\d{1,2}个月', tag) and filters.get('available_months'):
            if int(tag[:-2]) > filters['available_months']:
                return 'card_months'
    return None


def _publish_titles(path, rows):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = tmp.name
    try:
        Path(name).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def stage_titles(d, cfg, *, incremental=False):
    pool = read_jsonl(os.path.join(d, 'pool.jsonl'))
    inc, exc = re.compile(cfg['title_include'], re.I), re.compile(cfg['title_exclude'], re.I)
    campus = re.compile(cfg['campus_signals'])
    social = re.compile(cfg['social_tag_pattern'])
    sent = all_sent_hrefs(cfg)
    excl = excluded_companies(cfg)
    contacted = ledger_companies(cfg)
    filters = local_filters(cfg, d)
    excl.update(filters.get('exclude_companies') or ())
    # A later search slice sees this run's own sends in the ledger. Do not
    # relabel previously accepted jobs as historical contacts or drop their JDs.
    accepted = Path(d, 'cands.json')
    rejected = Path(d, 'drops_titles.json')
    keep = json.loads(accepted.read_text(encoding='utf-8')) if incremental and accepted.exists() else []
    drops = json.loads(rejected.read_text(encoding='utf-8')) if incremental and rejected.exists() else []
    seen = {norm_href(row['href']) for row in keep + drops}
    for r in pool:
        href = norm_href(r['href'])
        if href in seen:
            continue
        seen.add(href)
        t, tags = r['title'], r.get('tags', [])
        why = None
        if norm_href(r['href']) in sent:
            why = 'already_sent'
        elif r['company'] in contacted:
            why = 'already_contacted'
        elif any(c and c in r['company'] for c in excl):
            why = 'excluded_company'
        elif not inc.search(t):
            why = 'title_not_target'
        elif exc.search(t):
            why = 'title_excluded'
        elif any(social.match(x) for x in tags) and not (campus.search(t) or any(campus.search(x) for x in tags)):
            why = 'social_hire_tag'
        else:
            why = card_rejection(r, filters)
        if why:
            drops.append({**r, 'why': why})
        else:
            keep.append({**r, 'priority': rules.priority(r, campus), 'hr_priority': rules.hr_priority(r.get('hr_active'))})
    _publish_titles(accepted, keep)
    _publish_titles(rejected, drops)
    print(f'pool={len(pool)} -> cands={len(keep)}')
    print('drops:', dict(Counter(x['why'] for x in drops)))


def judge(c, x, cfg, lf, res):
    """-> (why_dropped | None, extra fields for the kept row)."""
    jd = rules.norm(x.get('jd'))
    tags, badges = [rules.norm(t) for t in c.get('tags', [])], x.get('badges', [])
    head = ' '.join([*tags, *badges])
    active = activity_label(c, x)
    extra = {'size': x.get('size', ''), 'jd': jd, 'salary': x.get('salary') or c.get('salary', ''), 'badges': badges,
             'hr_active': active, 'hr_priority': rules.hr_priority(active),
             'source': x.get('source', 'detail')}
    flags = []

    if x.get('closed'):
        return 'closed', extra
    if not jd:
        return 'empty_jd', extra
    if lf.get('exclude_inactive_hr') is True and extra['hr_priority'] == 0:
        return 'hr_inactive', extra

    floor = lf.get('min_company_size') or 0
    lo = rules.size_floor(x.get('size', ''))
    if lo is None:
        if lf.get('unknown_company_size') == 'drop':
            return 'size_unknown', extra
        flags.append('规模未知')
    elif lo < floor:
        return f"size<{floor} ({x.get('size')})", extra

    m = res['shell'].search(jd)
    if m:
        return 'shell:' + m.group(0), extra
    m = res['hard'].search(jd)
    if m:
        return 'hard_req:' + m.group(0), extra

    types = rules.recruit_types(c['title'], tags, jd, badges)
    extra['recruit_types'] = sorted(types)
    campus_hit = res['campus'].search(c['title']) or any(res['campus'].search(t) for t in tags) or res['campus'].search(jd)
    if not campus_hit and not (types - {'社招'}):
        return 'no_campus_signal', extra  # HARD RULE: 只投校招/实习
    allowed = set(lf.get('recruit_types') or [])
    campus_types = types - {'社招'}
    if allowed and campus_types and not (campus_types & allowed):
        return 'recruit_type:' + '/'.join(sorted(campus_types)), extra

    reqs = rules.grad_years(c['title'] + '\n' + head + '\n' + jd)
    extra['grad_years'] = [f"{y}{'及以后' if r == 'ge' else '及以前' if r == 'le' else ''}" for y, r in reqs]
    gy = lf.get('graduation_year')
    if reqs and gy and not rules.grad_year_ok(reqs, int(gy)):
        return 'grad_year:' + '、'.join(extra['grad_years']), extra
    if reqs and not gy:
        flags.append('需核对届别')

    days = rules.days_per_week(head + '\n' + jd)
    extra['days_per_week'] = days
    max_days = lf.get('max_days_per_week')
    if days and max_days and days > int(max_days):
        return f'days_per_week:{days}', extra
    if days and not max_days:
        flags.append('需核对出勤')

    mon = rules.months('\n'.join(badges) + '\n' + jd)
    extra['months'] = mon
    avail = lf.get('available_months')
    if mon and avail and mon > int(avail):
        return f'months:{mon}', extra

    sal = rules.parse_salary(extra['salary'])
    extra['salary_parsed'] = sal
    min_d, min_m = lf.get('min_salary_daily') or 0, lf.get('min_salary_monthly_k') or 0
    if sal:
        if min_d and sal['daily'] < min_d:
            return f"salary_daily<{min_d} ({sal['text']})", extra
        if min_m and sal['monthly_k'] < min_m:
            return f"salary_monthly<{min_m}K ({sal['text']})", extra
    elif min_d or min_m:
        flags.append('薪资未知')

    extra['flags'] = flags
    return None, extra


def activity_label(card, detail):
    """Relative activity from a different run goes stale even when the JD is unchanged."""
    active = detail.get('hr_active') if detail.get('source') != 'cache' else None
    return active or card.get('hr_active') or ''


def shortlist(d, cfg, *, retained=()):
    """-> (keep, drops, not_fetched, n_cands, n_details) without writing anything."""
    cands = {c['href']: c for c in json.loads(Path(d, 'cands.json').read_text(encoding='utf-8'))}
    details = {x['href']: x for x in read_jsonl(os.path.join(d, 'details.jsonl'))}
    lf = local_filters(cfg, d)
    res = {'campus': re.compile(cfg['campus_signals']), 'shell': re.compile(cfg['jd_shell_words']),
           'hard': re.compile(cfg['jd_hard_reject'])}
    keep, drops, seen_co = [], [], set()
    not_fetched = 0
    # A later slice can contain a different, more active recruiter at the
    # same company. Keep the previously reviewed job and its send outcome.
    for h, c in sorted(cands.items(), key=lambda pair: (pair[0] not in retained, -rules.hr_priority(
            activity_label(pair[1], details.get(pair[0], {}))))):
        x = details.get(h)
        if not x:
            not_fetched += 1  # not read yet (limit / captcha): not a drop, stays for the next fetch
            continue
        why, extra = judge(c, x, cfg, lf, res)
        if not why and cfg.get('one_job_per_company_per_round') and c['company'] in seen_co:
            why = 'dup_company_this_round'
        if why:
            drops.append({**c, 'why': why})
            continue
        seen_co.add(c['company'])
        keep.append({**c, **extra})
    return keep, drops, not_fetched, len(cands), len(details)


def stage_jds(d, cfg):
    keep, drops, not_fetched, n_cands, n_details = shortlist(d, cfg)
    Path(d, 'reviewed.json').write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding='utf-8')
    Path(d, 'drops_jds.json').write_text(json.dumps(drops, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'cands={n_cands} details={n_details} not_fetched={not_fetched} -> shortlist={len(keep)}')
    print('drops:', dict(Counter(re.split(r'[:< ]', x['why'])[0] for x in drops)))
    print('recruit_types:', dict(Counter(t for r in keep for t in r.get('recruit_types', []))))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('stage', choices=['titles', 'jds'])
    ap.add_argument('--run')
    ap.add_argument('--incremental', action='store_true', help='keep earlier title decisions in this run')
    a = ap.parse_args()
    cfg = load_config()
    d = run_dir(a.run)
    if a.stage == 'titles':
        stage_titles(d, cfg, incremental=a.incremental)
    else:
        stage_jds(d, cfg)
