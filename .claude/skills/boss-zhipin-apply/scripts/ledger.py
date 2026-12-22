#!/usr/bin/env python3
"""投递台账 — the human-readable record of every greeting sent.

  python3 ledger.py append --run runYYYYMMDD   # add sent.json items not yet in the ledger
  python3 ledger.py stats                      # counts per day + total

Format (one header per ACTUAL send day, from the system clock):
  ## 2026-12-10 · 12 条
  - 公司 | 岗位 | 城市 | https://www.zhipin.com/job_detail/xxx.html
    > 发送的打招呼语
"""
import argparse, json, os, re, sys, time
from common import *


def append(run):
    cfg = load_config()
    p = ledger_path(cfg)
    d = run_dir(run)
    sp = os.path.join(d, 'sent.json')
    if not os.path.exists(sp):
        print('no sent.json in', d); return
    have = ledger_hrefs(cfg)
    today = time.strftime('%Y-%m-%d')
    by_day = {}
    for item in json.load(open(sp, encoding='utf-8')):
        href = norm_href(item['href'])
        if item.get('verified') is False or item.get('existing') or href in have:
            continue
        stamp = item.get('sent_at') or ''
        day = stamp[:10] if re.match(r'^\d{4}-\d{2}-\d{2}', stamp) else today
        by_day.setdefault(day, []).append(item)
        have.add(href)
    if not by_day:
        print('ledger already up to date'); return
    text = open(p, encoding='utf-8').read() if os.path.exists(p) else '# 投递台账\n'
    for day, items in sorted(by_day.items()):
        text = add_entries(text, day, items)
    open(p, 'w', encoding='utf-8').write(text)
    print(f'appended {sum(map(len, by_day.values()))} -> {p}')


def add_entries(text, day, rows):
    entries = ''.join(
        f"- {s['company']} | {s['title']} | {s['loc']} | {BASE}{norm_href(s['href'])}\n  > {s['greeting']}\n"
        for s in rows)
    hdr = re.compile(rf'^## {day} · (\d+) 条$', re.M)
    m = hdr.search(text)
    if m:
        # insert at end of today's section and bump its count
        nxt = re.compile(r'^## ', re.M).search(text, m.end())
        cut = nxt.start() if nxt else len(text)
        body = text[:cut].rstrip('\n') + '\n' + entries + ('\n' + text[cut:] if nxt else '')
        return hdr.sub(f'## {day} · {int(m.group(1)) + len(rows)} 条', body, count=1)
    return text.rstrip('\n') + f'\n\n## {day} · {len(rows)} 条\n' + entries


def stats():
    p = ledger_path()
    if not os.path.exists(p):
        print('no ledger yet'); return
    days = re.findall(r'^## (\S+) · (\d+) 条$', open(p, encoding='utf-8').read(), re.M)
    for d, n in days: print(d, n)
    print('total hrefs:', len(ledger_hrefs()))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['append', 'stats'])
    ap.add_argument('--run')
    a = ap.parse_args()
    append(a.run) if a.cmd == 'append' else stats()
