"""Read one already open conversation. Never navigate, focus, click or send."""
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import time

from .decisions import _read_rows

SCANNER = Path(__file__).resolve().parents[1] / 'browser-extension' / 'lib' / 'reply-dom.js'
CHAT_URL = re.compile(r'^https://www\.zhipin\.com/web/geek/chat(?:[/?#]|$)')
SAFARI_READ = '''
on run argv
  if application "Safari" is not running then return ""
  tell application "Safari"
    if (count of windows) is 0 then return ""
    set targetTab to current tab of front window
    if URL of targetTab does not start with "https://www.zhipin.com/web/geek/chat" then return ""
    return do JavaScript (item 1 of argv) in targetTab
  end tell
end run'''


def timestamp(value):
    if isinstance(value, str) and len(value) >= 16:
        try:
            return int(datetime.fromisoformat(value).timestamp() * 1000)
        except (ValueError, OSError, OverflowError):
            pass
    return None


def _read(expression, safari):
    if safari:
        proc = subprocess.run(['/usr/bin/osascript', '-e', SAFARI_READ, expression],
                              capture_output=True, text=True, timeout=5)
        if proc.returncode:
            return {'status': 'unavailable'}
        raw = proc.stdout.strip()
    else:
        # main_tab() can launch or retarget a browser. Only inspect existing pages.
        import browser_cdp
        chats = [p for p in browser_cdp.pages() if CHAT_URL.match(p.get('url', ''))]
        if len(chats) != 1:
            return {'status': 'ambiguous' if chats else 'no_chat'}
        tab = browser_cdp.Tab(chats[0]['id'])
        try:
            raw = tab.evaluate(expression, timeout=4, retry=False)
        except browser_cdp.CDPError:
            return {'status': 'unavailable'}
        finally:
            tab.close()
    data = json.loads(raw) if raw else {'status': 'no_chat'}
    return data if isinstance(data, dict) else {'status': 'unavailable'}


def _clean(value):
    return re.sub(r'[\s\u200b\ufeff]+', '', value) if isinstance(value, str) else ''


def _candidates(history, anchor):
    # Include previously marked rows in ambiguity checks, even outside the
    # last 100 displayed records. No other company's text goes to the browser.
    company = _clean(anchor.get('company'))
    href = anchor.get('href') or ''
    if not href and (not company or re.search(r'…|\.{3}', company)):
        return
    for run, results in history.outcomes.items():
        folder = history.directory / run
        if (href and results.get(href) != 'sent') or 'sent' not in results.values() or folder.is_symlink():
            continue
        for row in _read_rows(folder / 'sent.json'):
            if not isinstance(row['href'], str):
                continue
            path = history.norm_href(row['href'])
            if (results.get(path) != 'sent' or row.get('verified') is not True or row.get('existing')
                    or not re.fullmatch(r'/job_detail/[\w.~\-]+\.html', path) or href and path != href
                    or company and _clean(row.get('company')) != company):
                continue
            ts = timestamp(row.get('sent_at'))
            if ts and isinstance(row.get('greeting'), str) and row['greeting'].strip():
                yield (run, path), dict(href=path, company=row.get('company') or '', ts=ts,
                                        greeting=row['greeting'])


def scan(history, safari, guard_js):
    """Return only an opaque local row identity and optional page-supplied time."""
    source = SCANNER.read_text(encoding='utf-8')
    prefix = r"""(function(globalThis) {
        if (location.origin !== 'https://www.zhipin.com' || !/^\/web\/geek\/chat(?:\/|$)/.test(location.pathname))
            return '{"status":"no_chat"}';
        if (""" + guard_js + """) return '{"status":"blocked"}';
    """ + source + '\n'

    def inspect(expected, args=''):
        expression = prefix + 'return JSON.stringify(globalThis.__bossReplyScan(' + args + '));})({})'
        result = _read(expression, safari)
        if result.get('status') not in (expected, 'no_chat', 'no_match', 'blocked', 'ambiguous'):
            return {'status': 'unavailable'}
        return result

    anchor = inspect('snapshot')
    if anchor['status'] != 'snapshot':
        return anchor['status'], None, None
    if any(not isinstance(anchor.get(k, ''), str) for k in ('href', 'company')):
        return 'no_match', None, None
    records = list(_candidates(history, anchor))
    if not records:
        return 'no_match', None, None
    if len(records) > 1:
        return 'ambiguous', None, None
    identity, row = records[0]
    previous = history.reply_marks.get(identity)
    if previous:
        return ('already' if previous['replied'] else 'dismissed'), None, None
    args = json.dumps([dict(row, key='current')])
    if len(args) > 90000:
        return 'unavailable', None, None
    result = inspect('matched', args)
    if result['status'] != 'matched':
        return result['status'], None, None
    stamp = result.get('replyTs')
    if result.get('key') != 'current' or (
            stamp is not None and (type(stamp) is not int or not row['ts'] <= stamp <= time.time() * 1000)):
        return 'no_match', None, None
    return 'matched', identity, stamp
