"""Local checkpoints for incremental JD review and explicitly resumed deliveries."""
import hashlib
import json
import os
import re
import tempfile
from copy import deepcopy
from . import delivery


class Paused(Exception):
    """An automatic or manual run stopped at a resumable point."""


def used_slots(run):
    # Failures and uncertain clicks consume their place in the authorized batch too.
    return sum(delivery.attempted(row) for row in run['candidates'])


def capacity(run):
    """Every automatic batch draws from the same run-wide limit."""
    return max(0, run['auto']['settings']['max_send'] - used_slots(run))


def plan(run):
    return run.get('auto') or run.get('manual') or {}


def more_groups(run):
    state = run.get('search') or {}
    return state.get('done', 0) < state.get('total', 0)


def can_checkpoint(run):
    return (run.get('mode') == 'live' and run.get('phase') in ('paused', 'error')
            and plan(run).get('stage') in ('collect', 'select', 'send'))


def controls(run):
    phase = run['phase']
    stage = plan(run).get('stage')
    suspended = phase in ('paused', 'error')
    more = more_groups(run) or run['counts'].get('remaining', 0) > 0
    return {
        'canPause': ((bool(run.get('manual')) and phase == 'collecting') or
                     (bool(run.get('auto')) and phase in ('collecting', 'selecting', 'sending'))),
        'canResume': suspended and bool(plan(run)) and stage in ('collect', 'select', 'send'),
        'canReviewExisting': (can_checkpoint(run) and stage in ('select', 'send')
                              and run['counts'].get('eligible', 0) > 0
                              and (not run.get('auto') or used_slots(run) < plan(run)['settings']['max_send'])),
        'canEnd': suspended and bool(plan(run)),
        'canFetchMore': (bool(run.get('manual')) and phase == 'review' and more and not run.get('local_review')
                         and ('runLimit' not in run or used_slots(run) < run['runLimit'])),
    }


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        temp = f.name
    try:
        with open(temp, 'w', encoding='utf-8') as out:
            json.dump(data, out, ensure_ascii=False)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.remove(temp)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def delivery_checkpoint(directory):
    paths = (directory / 'sent.json', directory / 'sent.log')
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.exists()}


def save_pause(data, run, resume, settings):
    """Exclude browser credentials, resume and any permission token. Never save a send queue."""
    if not can_checkpoint(run):
        return
    snapshot = deepcopy(run)
    # Worker slots have no meaning in another process. Rebuild from durable
    # details, drafts and receipts; never restore a running worker or queue.
    snapshot.pop('pipeline', None)
    # Rebuild an interrupted queue from its receipts when the user resumes the task.
    if snapshot.get('auto', {}).get('stage') == 'send':
        snapshot['auto']['stage'] = 'select'
    for name in ('auto', 'manual'):
        options = snapshot.get(name, {})
        for private in ('resume', 'items', 'digest', 'jd_target'):
            options.pop(private, None)
    atomic_json(data / 'paused-collection.json', {
        'run': snapshot, 'resume_hash': fingerprint(resume), 'settings_hash': fingerprint(settings),
        'delivery_checkpoint': delivery_checkpoint(data / run['id'])
    })


def forget_pause(data):
    (data / 'paused-collection.json').unlink(missing_ok=True)


def _upgrade_options(run):
    """Retire the old trial gate without resetting the delivery count or starting a worker."""
    prefs = run.get('settings', {})
    for key in ('minScore', 'trial', 'trialCount'):
        prefs.pop(key, None)
    auto = run.get('auto') or {}
    for key in ('min_score', 'trial_count'):
        auto.get('settings', {}).pop(key, None)
    auto.pop('trial_done', None)
    if auto.pop('trial_pending', False) and not run.get('blocked') and not run.get('error'):
        auto['reason'] = run['pauseReason'] = '进度已保留。点击「继续自动投递」后，将按本轮剩余名额连续投递。'


def _upgrade_shortlist(run):
    """Rebuild old score-only exclusions from the local JD files on the next shortlist sync."""
    auto = run.get('auto') or {}
    kept = []
    for job in run['candidates']:
        status = str(job.get('status', ''))
        score_only = status.startswith('匹配分低于') or (
            status.startswith('跳过') and job.get('suitable') is False and not job.get('problem'))
        if auto and score_only and not delivery.attempted(job):
            # Only re-admit from shortlist(), never promote a stale rejected row directly.
            continue
        for key in ('score', 'suitable', 'match_score', 'matched_skills'):
            job.pop(key, None)
        kept.append(job)
    run['candidates'] = kept


def load_pause(data, resume, settings, max_send):
    path = data / 'paused-collection.json'
    if not path.exists():
        return None
    snapshot = json.loads(path.read_text(encoding='utf-8'))
    run = snapshot['run']
    if not re.fullmatch(r'run-workbench-\d{8}-\d{6}-[a-f0-9]{6}', run['id']) or not can_checkpoint(run):
        return None
    directory = data / run['id']
    if (not directory.is_dir() or delivery_checkpoint(directory) != snapshot.get('delivery_checkpoint', {}) or
            snapshot['resume_hash'] != fingerprint(resume) or snapshot['settings_hash'] != fingerprint(settings)):
        return None
    if run.get('auto'):
        auto = run['auto']
        if not 1 <= auto['settings']['max_send'] <= max_send or auto['use_ai'] != settings['enabled']:
            return None
        auto['resume'] = resume['text']
    _upgrade_options(run)
    _upgrade_shortlist(run)
    run['phase'] = 'paused'
    return run
