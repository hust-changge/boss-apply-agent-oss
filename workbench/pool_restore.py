"""Seed a fresh run from recent search cards, never from old delivery decisions."""
import json
import os
import re
import stat
import tempfile
import time
from datetime import datetime
from pathlib import Path


TTL = 24 * 60 * 60
_RUN = re.compile(r'run-workbench-([0-9]{8}-[0-9]{6})-[0-9a-f]{6}')
_JOB = re.compile(r'/job_detail/[a-zA-Z0-9_.~-]+\.html')
_INVALID = '采集记录不完整或与当前搜索条件不匹配，请重新采集。'


def _run_time(name):
    match = _RUN.fullmatch(name) if isinstance(name, str) else None
    if not match:
        raise ValueError(_INVALID)
    return datetime.strptime(match[1], '%Y%m%d-%H%M%S').timestamp()


def _read(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit or path.resolve() != path:
        raise ValueError(_INVALID)
    return path.read_text(encoding='utf-8')


def _card(row, combinations):
    # Explicit allow-list. Never copy a greeting, review, image, permission or old panel reference.
    fields = ('href', 'title', 'company', 'city', 'query', 'mode', 'loc')
    if not isinstance(row, dict) or not all(isinstance(row.get(f), str) for f in fields):
        raise ValueError(_INVALID)
    card = {f: row[f] for f in fields}
    if (not _JOB.fullmatch(card['href']) or not card['title'].strip() or not card['company'].strip()
            or card['city'] not in card['loc']
            or (card['city'], card['query'], card['mode']) not in combinations):
        raise ValueError(_INVALID)
    salary = row.get('salary', '')
    tags = row.get('tags', [])
    active = row.get('hr_active', '')
    if (not isinstance(salary, str) or not isinstance(active, str)
            or not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags)):
        raise ValueError(_INVALID)
    return dict(card, salary=salary, tags=tags, hr_active=active)


def _snapshot(root, name, groups, now):
    started = _run_time(name)
    if not now - TTL < started <= now:
        raise ValueError('只能复用最近 24 小时内的采集记录。')
    directory = root / name
    if not directory.is_dir() or directory.resolve() != directory:
        raise ValueError(_INVALID)
    # Reusing an already seeded pool cannot renew its original freshness.
    origin = directory / 'pool-origin.json'
    if os.path.lexists(origin):
        timestamp = json.loads(_read(origin, 512))
        if type(timestamp) is not int or not now - TTL < timestamp <= started:
            raise ValueError(_INVALID)
        started = timestamp

    plan = {group['key']: group for group in groups}
    done = json.loads(_read(directory / 'groups_done.json', 4 * 1024 * 1024))
    # Group keys contain the exact resolved BOSS filters, city code, query and page.
    if (not isinstance(done, list) or not done or
            not all(isinstance(key, str) and key in plan for key in done) or len(set(done)) != len(done)):
        raise ValueError(_INVALID)
    combinations = {(plan[k]['city'], plan[k]['query'], plan[k]['mode']) for k in done}
    cards = {}
    for line in _read(directory / 'pool.jsonl', 32 * 1024 * 1024).splitlines():
        if not line.strip():
            continue
        card = _card(json.loads(line), combinations)
        previous = cards.setdefault(card['href'], card)
        if previous['title'] != card['title'] or previous['company'] != card['company']:
            raise ValueError(_INVALID)
    if not cards:
        raise ValueError(_INVALID)
    meta = dict(id=name, pool=len(cards), done=len(done), total=len(plan),
                createdAt=datetime.fromtimestamp(started).strftime('%Y-%m-%d %H:%M'))
    return meta, cards.values(), done, int(started)


def find(data_root, groups, exclude=None):
    """Newest compatible pool. The caller excludes its active run, irrespective of mode."""
    if not groups:
        return None
    root = Path(data_root).resolve()
    try:
        names = sorted((p.name for p in root.glob('run-workbench-*') if p.name != exclude), reverse=True)
    except OSError:
        return None
    now = time.time()
    for name in names:
        try:
            return _snapshot(root, name, groups, now)[0]
        except (OSError, ValueError, OverflowError, RecursionError):
            continue  # A malformed or unrelated history entry must not break the settings page.
    return None


def seed(data_root, source_id, new_dir, groups):
    """Revalidate on explicit request and atomically publish a new, unapproved run directory."""
    try:
        root = Path(data_root).resolve(strict=True)
        target = Path(new_dir)
        _run_time(target.name)
        if target.parent.resolve(strict=True) != root or os.path.lexists(target):
            raise ValueError(_INVALID)
        meta, cards, done, started = _snapshot(root, source_id, groups, time.time())
        # The staging name cannot be mistaken for a run by the analytics or recovery scans.
        with tempfile.TemporaryDirectory(dir=root, prefix='.seed-') as tmp:
            folder = Path(tmp) / 'data'
            folder.mkdir()
            with (folder / 'pool.jsonl').open('x', encoding='utf-8') as out:
                for card in cards:
                    out.write(json.dumps(card, ensure_ascii=False) + '\n')
            (folder / 'groups_done.json').write_text(json.dumps(done, ensure_ascii=False), encoding='utf-8')
            (folder / 'pool-origin.json').write_text(json.dumps(started), encoding='utf-8')
            # On Windows a scanner can briefly hold a handle on a just-written
            # child file, which prevents an atomic directory rename.
            for delay in (0, 0.04, 0.1, 0.25, 0.5):
                if delay:
                    time.sleep(delay)
                if os.path.lexists(target):
                    raise ValueError(_INVALID)
                try:
                    folder.rename(target)
                    break
                except PermissionError as error:
                    if getattr(error, 'winerror', None) not in (5, 32):
                        raise
            else:
                raise ValueError('新任务文件暂时不可写。')
        return meta
    except (OSError, ValueError, OverflowError, RecursionError) as error:
        raise ValueError('无法复用此批次。请核对搜索条件和采集时间，或取消复用后重新采集。') from error
