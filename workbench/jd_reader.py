"""Read-only, background JD targets. Only the scheduler owns persistence."""
from dataclasses import dataclass
import json
from pathlib import Path
import random
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

SCRIPTS = str(Path(__file__).resolve().parents[1] / '.claude/skills/boss-zhipin-apply/scripts')
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import browser_cdp as cdp  # noqa: E402
import common  # noqa: E402
import fetch_jd  # noqa: E402
import page_guard  # noqa: E402


class ReadInterrupted(RuntimeError):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


_MESSAGES = {
    'verification': 'BOSS 直聘要求验证，已保留页面，请在浏览器完成验证后继续。',
    'login': 'BOSS 直聘登录已失效，请重新登录后继续。',
    'loading': '岗位详情页面仍在加载，请稍后继续。',
    'connection': '岗位详情标签页连接中断，请检查浏览器后继续。',
    'stopped': '已停止读取岗位详情。',
}
_CONNECTION_ERRORS = (OSError, cdp.CDPError, subprocess.TimeoutExpired, ValueError)
_STATE_JS = 'JSON.stringify({url:location.href, guard:' + page_guard.STATUS_JS + '})'
# A redirect to another origin cannot supply a JD, even with the same pathname.
_DETAIL_JS = '(location.origin === ' + json.dumps(common.BASE) + ' ? ' + fetch_jd.DETAIL_JS + ' : ' + _STATE_JS + ')'


def _interrupt(kind):
    raise ReadInterrupted(kind, _MESSAGES[kind])


def _job_path(href):
    if not isinstance(href, str):
        return ''
    try:
        url = urlsplit(href)
    except ValueError:
        return ''
    if (url.scheme or url.netloc) and f'{url.scheme}://{url.netloc}' != common.BASE:
        return ''
    return url.path if re.fullmatch(r'/job_detail/[A-Za-z0-9_.~-]+\.html', url.path) else ''


@dataclass
class _Slot:
    target: str
    url: str = 'about:blank'
    interrupted: str = ''


def _state(tab, stopped=None):
    """During cleanup keep a loading page immediately. Else allow it to settle."""
    for attempt in range(3):
        state = json.loads(tab.evaluate(_STATE_JS, timeout=5, retry=False))
        if not isinstance(state, dict) or not isinstance(state.get('url'), str):
            _interrupt('connection')
        guard = page_guard.row_status(state)
        if not guard:
            return state
        if guard != 'loading' or stopped is None or attempt == 2:
            _interrupt(guard)
        if not fetch_jd.wait_for(1.5, stopped):
            _interrupt('stopped')


def _check_owned(tab, slot, stopped=None):
    """Recheck for a late overlay or a user navigating the tab before reuse/close."""
    state = _state(tab, stopped)
    if state['url'].split('?', 1)[0].split('#', 1)[0] != slot.url:
        _interrupt('connection')


def _detail(tab, href, stopped):
    """Use the same three bounded DOM reads and settle intervals as fetch_jd."""
    guard = ''
    for attempt in range(3):
        if stopped():
            _interrupt('stopped')
        try:
            raw = tab.evaluate(_DETAIL_JS, timeout=5, retry=False)
            row = json.loads(raw)
        except (ValueError, TypeError, subprocess.TimeoutExpired):
            row = None
        if isinstance(row, dict):
            guard = page_guard.row_status(row)
            if guard in ('verification', 'login'):
                _interrupt(guard)
            if stopped():
                _interrupt('stopped')
            jd = (row.get('jd') or '').strip()
            if not guard and row.get('path') == href and (jd or row.get('closed')):
                return dict(href=href, jd=jd, size=row.get('size', ''), salary=row.get('salary', ''),
                            hr_active=row.get('hr_active', ''), badges=row.get('badges', []),
                            closed=bool(row.get('closed')), source='detail', fetched_at=time.time())
        if attempt < 2 and not fetch_jd.wait_for(1.5, stopped):
            _interrupt('stopped')
    if guard == 'loading':
        _interrupt('loading')
    if stopped():
        _interrupt('stopped')
    if not isinstance(row, dict) or row.get('path') != href:
        # A lost navigation or a different page is not evidence that this
        # job has no JD. Leave it pending and keep the tab for inspection.
        _interrupt('connection')
    return None


class ReaderPool:
    """One target per slot. Connections are local to each call, even on worker reassignment."""

    def __init__(self, count, directory, config):
        if count < 1:
            raise ValueError('至少需要一个岗位详情标签页。')
        pace = config.get('pace', {})
        self._wait = max(0, pace.get('tab_wait_seconds', 7))
        self._extra = max(0, pace.get('extra_wait_seconds', 3))
        self._factor = common.pace_factor(directory)
        self._slots = []
        try:
            self._create(count)
        except Exception as error:
            self.close()
            if isinstance(error, _CONNECTION_ERRORS):
                raise ReadInterrupted('connection', _MESSAGES['connection']) from error
            raise

    def _create(self, count):
        self.sender_id = cdp.main_tab(connected_only=True).id
        pages = {page['id']: page for page in cdp.pages()}
        if not cdp._is_boss(pages.get(self.sender_id, {})):
            _interrupt('connection')
        # Never borrow the workbench's socket or replay a create after a lost response.
        control = cdp.Tab(self.sender_id)
        try:
            if not cdp._is_boss(_state(control, lambda: False)):
                _interrupt('connection')
            for _ in range(count):
                result = control.call('Target.createTarget', {'url': 'about:blank', 'background': True},
                                      timeout=10, retry=False)
                target = result.get('targetId')
                if not isinstance(target, str) or not target or target in pages or target in cdp._reader_ids:
                    _interrupt('connection')
                self._slots.append(_Slot(target))
                cdp._reader_ids.add(target)
        finally:
            control.close()

    def read(self, index, card, stopped):
        if not 0 <= index < len(self._slots):
            raise IndexError('岗位详情读取槽位无效。')
        slot = self._slots[index]
        if slot.interrupted:
            _interrupt(slot.interrupted)
        if stopped():
            _interrupt('stopped')
        href = _job_path(card.get('href'))
        if not href:
            return None
        tab = cdp.Tab(slot.target)
        try:
            _check_owned(tab, slot, stopped)
            if stopped():
                _interrupt('stopped')
            slot.url = common.BASE + href
            result = tab.call('Page.navigate', {'url': slot.url}, timeout=20, retry=False)
            if result.get('errorText'):
                _interrupt('connection')
            delay = (self._wait + random.uniform(0, self._extra)) * self._factor
            if not fetch_jd.wait_for(delay, stopped):
                _interrupt('stopped')
            return _detail(tab, href, stopped)
        except ReadInterrupted as error:
            if error.kind != 'stopped':
                slot.interrupted = error.kind
            raise
        except _CONNECTION_ERRORS as error:
            slot.interrupted = 'connection'
            raise ReadInterrupted('connection', _MESSAGES['connection']) from error
        finally:
            tab.close()

    def close(self):
        """Called only after all workers return. Keep interrupted or uncertain pages open."""
        slots, self._slots = self._slots, []
        for slot in slots:
            if slot.interrupted:
                continue
            tab = cdp.Tab(slot.target)
            try:
                _check_owned(tab, slot)
                tab.call('Page.close', timeout=3, retry=False)
                cdp._reader_ids.discard(slot.target)
            except (ReadInterrupted, *_CONNECTION_ERRORS):
                pass
            finally:
                tab.close()
