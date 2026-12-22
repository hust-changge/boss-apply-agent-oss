#!/usr/bin/env python3
"""Stage 5 gate — validate greet.json before anything is sent.

  python3 check_greetings.py --run runYYYYMMDD

greet.json: list of {title, company, loc, href, guard, greeting, is_ai?}
Fails (exit 1) on: missing fields, duplicate href/company, href already sent,
guard not a substring of company, over max length, banned phrases.
Warns on length far from target. Prints a numbered approval list on success.
"""
import argparse, json, os, re, sys
from common import *

FIELDS = ('title', 'company', 'loc', 'href', 'guard', 'greeting')

ap = argparse.ArgumentParser()
ap.add_argument('--run')
a = ap.parse_args()
cfg = load_config()
g = cfg['greeting']
d = run_dir(a.run)
items = json.load(open(os.path.join(d, 'greet.json'), encoding='utf-8'))
sent = all_sent_hrefs(cfg)
errs, warns = [], []
hrefs, cos = set(), set()
banned = re.compile('|'.join(map(re.escape, g['banned_phrases']))) if g['banned_phrases'] else None

for i, it in enumerate(items, 1):
    miss = [f for f in FIELDS if not it.get(f)]
    if miss:
        errs.append(f'#{i} missing {miss}'); continue
    it['href'] = norm_href(it['href'])
    if it['href'] in hrefs: errs.append(f'#{i} duplicate href')
    if it['href'] in sent: errs.append(f'#{i} already sent: {it["company"]}')
    if cfg.get('one_job_per_company_per_round') and it['company'] in cos: errs.append(f'#{i} duplicate company {it["company"]}')
    hrefs.add(it['href']); cos.add(it['company'])
    if it['guard'] not in it['company']: errs.append(f'#{i} guard "{it["guard"]}" not in company "{it["company"]}"')
    n = len(it['greeting'])
    if n > g['max_chars']: errs.append(f'#{i} {n} chars > {g["max_chars"]}')
    elif abs(n - g['target_chars']) > 25: warns.append(f'#{i} {n} chars (target ~{g["target_chars"]})')
    if banned and banned.search(it['greeting']): errs.append(f'#{i} banned phrase: {banned.search(it["greeting"]).group(0)}')

# AI-flagged picks (if used as backups) must come after regular ones
flags = [bool(x.get('is_ai')) for x in items]
if flags != sorted(flags): errs.append('is_ai items must be listed after regular items')

for w in warns: print('WARN', w)
if errs:
    for e in errs: print('ERROR', e)
    sys.exit(1)
json.dump(items, open(os.path.join(d, 'greet.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print(f'OK {len(items)} items\n')
for i, it in enumerate(items, 1):
    print(f"{i}. {it['company']} · {it['title']} · {it['loc']}\n   {it['greeting']} ({len(it['greeting'])}字)")
