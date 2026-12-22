"""Search group progress. Disk checkpoints, not log events, decide what to collect."""
import json
import math
from pathlib import Path


EVENT_PREFIX = 'SEARCH_EVENT '


def plan(config, cities, queries, filters):
    # server.py installs the CLI script directory before constructing the workbench.
    from collect import group_plan
    overrides = {'common': filters.get('common', {}), 'active_modes': filters.get('modes', [])}
    return group_plan(config, cities, queries, overrides)


def _update(search, total, done, group, active=False):
    average = search.get('secondsPerGroup')
    eta = math.ceil(average * (total - done)) if average else None
    search.update(total=total, done=done, city=group.get('city', ''), query=group.get('query', ''),
                  mode=group.get('mode', ''), active=active, etaSeconds=0 if done == total else eta)


def sync(run, directory, groups):
    """Recover absolute counts for this plan only. No stale or duplicate keys count."""
    from collect import completed_keys
    keys = completed_keys(Path(directory) / 'groups_done.json')
    done = [group for group in groups if group['key'] in keys]
    _update(run.setdefault('search', {}), len(groups), len(done), done[-1] if done else {})


def event(run, line):
    """Process search events without counting pauses, model requests or deliveries as search time."""
    if not line.startswith(EVENT_PREFIX):
        return
    try:
        data = json.loads(line[len(EVENT_PREFIX):])
    except (ValueError, RecursionError):
        return
    if not isinstance(data, dict) or data.get('stage') not in ('start', 'done'):
        return
    if any(not isinstance(data.get(k), str) for k in ('city', 'query', 'mode')):
        return
    total, done = data.get('total'), data.get('done')
    if type(total) is not int or type(done) is not int or not 0 <= done <= total or not total:
        return
    active = data['stage'] == 'start'
    if (active and done == total) or (not active and not done):
        return
    search = run.setdefault('search', {})
    if total != search.get('total', total) or done < search.get('done', 0):
        return
    seconds = data.get('seconds')
    if (not active and done > search.get('done', 0)
            and type(seconds) in (int, float) and 0 < seconds < 86400):
        # Smooth over variable page loads. One sample only covers the group's own
        # navigation, parsing, checkpoint write and scheduled cooldown.
        previous = search.get('secondsPerGroup') or seconds
        search['secondsPerGroup'] = round((previous * 2 + seconds) / 3, 3)
    _update(search, total, done, data, active)
