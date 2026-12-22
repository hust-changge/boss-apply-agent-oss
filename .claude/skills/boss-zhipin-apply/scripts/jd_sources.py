"""Reuse verified page content and recent, identity-matched JD text. No browser calls."""
import json
import re
import time
from pathlib import Path

from common import HREF_RE, append_jsonl, local_filters, norm_href, read_jsonl
import rules


TTL = 24 * 60 * 60


def _identity(row):
    # Position in a list, a company alone, or a similar-looking title cannot identify a job.
    if not all(isinstance(row.get(k), str) and row[k].strip() for k in ('href', 'company', 'title')):
        return None
    href = norm_href(row['href'])
    if HREF_RE.fullmatch(href):
        return href, row['company'].strip(), row['title'].strip()
    return None


def _historical_rows(directory, now):
    for path in directory.parent.glob('run*/details.jsonl'):
        if path.parent == directory or path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            if path.stat().st_mtime < now - TTL:
                continue
            cards = path.with_name('cands.json')
            candidates = json.loads(cards.read_text(encoding='utf-8'))
            if not isinstance(candidates, list):
                continue
            keys = {}
            for card in candidates:
                key = _identity(card) if isinstance(card, dict) else None
                if key:
                    keys[key[0]] = key
            # Pre-upgrade rows have no fetch time. The original shortlist was created
            # before fetching; a later append to details.jsonl must not reset their age.
            fallback_time = min(cards.stat().st_mtime, path.stat().st_mtime)
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or not isinstance(row.get('href'), str):
                        continue
                    key = keys.get(norm_href(row['href']))
                    if not key or any(row.get(k, v) != v for k, v in zip(('company', 'title'), key[1:])):
                        continue
                    if 'fetched_at' not in row and not row.get('source'):
                        row['fetched_at'] = fallback_time
                    yield key, row
        except (OSError, ValueError):
            # A previous run may be incomplete; it must not break the active batch.
            continue


def usable(row, source, card, filters):
    text = row.get('jd')
    if row.get('closed') or not isinstance(text, str) or not text.strip():
        return False
    if re.search(r'(?:…|\.{3}|展开全文|展开全部|查看更多)\s*$|职位已关闭|请完成安全验证', text):
        return False
    if source == 'list' and len(text.strip()) < 60:
        return False
    if not isinstance(row.get('badges', []), list) or any(not isinstance(b, str) for b in row.get('badges', [])):
        return False
    if any(not isinstance(row.get(k, ''), str) for k in ('salary', 'size')):
        return False
    if filters['unknown_company_size'] == 'drop' and rules.size_floor(row.get('size')) is None:
        return False
    if source == 'cache' and card.get('salary') and row.get('salary') != card['salary']:
        return False  # A visible change in terms invalidates even a recent capture.
    return True


def reuse(directory, cfg):
    """Append missing, reusable details only; shortlist() still applies all current rules."""
    directory = Path(directory).resolve()
    added = {'list': 0, 'cache': 0}
    cards = directory / 'cands.json'
    if not cards.exists():
        return added
    output = directory / 'details.jsonl'
    have = {norm_href(row['href']) for row in read_jsonl(output)}
    missing = {}
    for card in json.loads(cards.read_text(encoding='utf-8')):
        key = _identity(card)
        if key and key[0] not in have:
            missing[key] = card
    if not missing:
        return added

    now = time.time()
    filters = local_filters(cfg, directory)
    chosen = {}

    def consider(key, row, source):
        ts = row.get('fetched_at')
        if key not in missing or type(ts) not in (float, int) or not now - TTL < ts <= now:
            return
        # Select the newest observation first, then validate: a new closure should
        # never resurrect an older open job. Prefer the current search panel on ties.
        if key not in chosen or ts > chosen[key][0]:
            chosen[key] = ts, row, source

    for row in read_jsonl(directory / 'list_details.jsonl'):
        consider(_identity(row), row, 'list')
    for key, row in _historical_rows(directory, now):
        consider(key, row, 'cache')

    fresh = []
    for key, card in missing.items():
        if key not in chosen or key[0] in have:
            continue
        ts, row, source = chosen[key]
        if not usable(row, source, card, filters):
            continue
        fresh.append(dict(href=card['href'], source=source, fetched_at=ts,
                          jd=row['jd'].strip(), salary=row.get('salary') or card.get('salary', ''),
                          hr_active=(row.get('hr_active') if source == 'list' else '') or card.get('hr_active', ''),
                          size=row.get('size', ''), badges=row.get('badges', []), closed=False))
        have.add(key[0])
        added[source] += 1
    if fresh:
        append_jsonl(output, fresh)
    return added
