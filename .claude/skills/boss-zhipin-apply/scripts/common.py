"""Shared helpers for the boss-zhipin-apply skill.

Two browser backends behind one API (js / js_tab / nav / tab_nav / new_tab / activate / probe):
- macOS  -> Safari via osascript + argv-passed script files (never shell string
  embedding: CSS selectors contain quotes that break `osascript -e`).
- others -> Chrome / Edge via the DevTools protocol (browser_cdp.py).
Override with BOSS_BROWSER_BACKEND=safari|cdp.
"""
import json, os, re, subprocess, sys, time

import page_guard
from page_guard import verification_path  # re-exported for legacy CLI imports

SCRIPTS = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(SCRIPTS)
# project root = the folder that contains .claude/
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(SKILL)))
CONFIG_PATH = os.path.join(ROOT, 'config.json')
DATA = os.path.join(ROOT, 'data')
BASE = 'https://www.zhipin.com'

BACKEND = os.environ.get('BOSS_BROWSER_BACKEND') or ('safari' if sys.platform == 'darwin' else 'cdp')


def browser_label():
    if BACKEND == 'safari':
        return 'Safari'
    import browser_cdp
    return browser_cdp.browser_name()


def _cdp():
    import browser_cdp
    return browser_cdp


def _done(stdout='', stderr='', code=0):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)


def load_config():
    with open(CONFIG_PATH, encoding='utf-8') as f:
        return json.load(f)


def ledger_path(cfg=None):
    cfg = cfg or load_config()
    p = cfg.get('ledger_path', '投递台账.md')
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def run_dir(name=None):
    name = name or 'run' + time.strftime('%Y%m%d')
    d = os.path.join(DATA, name)
    os.makedirs(d, exist_ok=True)
    return d


def _osa(args, timeout):
    return subprocess.run(['osascript', *args], capture_output=True, text=True, timeout=timeout)


def js(expr, timeout=25):
    """Run JS in the controlled tab, return its value as a string."""
    if BACKEND != 'safari':
        try:
            return _cdp().main_tab().evaluate(expr, timeout).strip()
        except (OSError, _cdp().CDPError):
            return ''
    r = _osa([os.path.join(SCRIPTS, 'safari_js.applescript'), expr], timeout)
    return (r.stdout or '').strip()


def js_tab(tab, expr, timeout=25):
    if BACKEND != 'safari':
        try:
            return _cdp().scratch_tab(tab).evaluate(expr, timeout).strip()
        except (OSError, _cdp().CDPError):
            return ''
    r = _osa([os.path.join(SCRIPTS, 'safari_js_tab.applescript'), str(tab), expr], timeout)
    return (r.stdout or '').strip()


def nav(url, then_js='null', timeout=45):
    """Navigate the controlled tab. Returns CompletedProcess — ALWAYS check returncode:
    a failed nav leaves the old page open and every later check runs on stale content."""
    if BACKEND != 'safari':
        cdp = _cdp()
        try:
            tab = cdp.main_tab()
            res = tab.navigate(url, timeout=min(timeout, 25))
            if res.get('errorText'):
                return _done(stderr=res['errorText'], code=1)
            time.sleep(4)  # same settle time as the Safari script
            return _done(tab.evaluate(then_js, timeout=20) if then_js != 'null' else '')
        except (OSError, cdp.CDPError) as error:
            return _done(stderr=str(error), code=1)
    return _osa([os.path.join(SCRIPTS, 'safari_nav.applescript'), url, then_js], timeout)


def tab_nav(tab, url):
    if BACKEND != 'safari':
        cdp = _cdp()
        try:
            cdp.scratch_tab(tab).navigate(url, timeout=20)
            return _done()
        except (OSError, cdp.CDPError) as error:
            return _done(stderr=str(error), code=1)
    return _osa([os.path.join(SCRIPTS, 'safari_tab_nav.applescript'), str(tab), url], 20)


def new_tab():
    if BACKEND != 'safari':
        return _cdp().new_tab()
    r = _osa([os.path.join(SCRIPTS, 'safari_new_tab.applescript')], 20)
    return int(r.stdout.strip())


SAFARI_CLOSE_TAB = '''on run argv
  tell application "Safari"
    set i to (item 1 of argv) as integer
    if (count of tabs of front window) >= i then
      if URL of tab i of front window contains "zhipin.com" then close tab i of front window
    end if
  end tell
end run'''


def close_tabs(tabs, keep=()):
    """Close the scratch tabs opened with new_tab(), except `keep`. Safari: highest index first, BOSS pages only."""
    if BACKEND != 'safari':
        try:
            return _cdp().close_scratch(keep)
        except (OSError, _cdp().CDPError):
            return 0
    closed = 0
    for tab in sorted({int(t) for t in tabs} - {int(k) for k in keep}, reverse=True):
        try:
            r = subprocess.run(['osascript', '-e', SAFARI_CLOSE_TAB, str(tab)], capture_output=True, text=True, timeout=20)
            closed += r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    return closed


def show_tab(tab):
    """Bring a scratch tab to the front so the user can solve a captcha there."""
    if BACKEND != 'safari':
        try:
            _cdp().front_scratch(tab)
        except (OSError, _cdp().CDPError, subprocess.TimeoutExpired):
            pass
        return
    try:
        subprocess.run(['osascript', '-e', f'tell application "Safari" to set current tab of front window to tab {int(tab)} of front window',
                        '-e', 'tell application "Safari" to activate'], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        pass


def activate():
    if BACKEND != 'safari':
        try:
            _cdp().bring_to_front()
        except (OSError, _cdp().CDPError, subprocess.TimeoutExpired):
            pass
        return
    subprocess.run(['osascript', '-e', 'tell application "Safari" to activate'],
                   capture_output=True, text=True, timeout=20)


def probe():
    if BACKEND != 'safari':
        cdp = _cdp()
        try:
            out = cdp.main_tab().evaluate('1+1', timeout=15)
        except (OSError, cdp.CDPError, subprocess.TimeoutExpired) as error:
            return False, str(error)
        return out == '2', out
    r = subprocess.run(['osascript', '-e',
                        'tell application "Safari" to do JavaScript "1+1" in current tab of front window'],
                       capture_output=True, text=True, timeout=20)
    return r.returncode == 0 and r.stdout.strip().startswith('2'), (r.stdout + r.stderr).strip()


def probe_help():
    if BACKEND == 'safari':
        return '请在 Safari：设置→高级→显示开发菜单；开发→勾选「允许 Apple 事件中的 JavaScript」，并确保 Safari 有一个打开的窗口。'
    return '请先运行「打开BOSS浏览器.bat」（或 python browser_cdp.py launch），在弹出的浏览器窗口里登录 BOSS 直聘。'


def lock_exclusive(fileobj):
    """Non-blocking exclusive lock on an open file; False if another process holds it."""
    try:
        if os.name == 'nt':
            import msvcrt
            fileobj.seek(0)
            msvcrt.locking(fileobj.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fileobj, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def is_blocked(title):
    return page_guard.status(title) == 'verification'


def norm_href(h):
    """'/job_detail/abc.html?lid=..' or full URL -> '/job_detail/abc.html'"""
    if not h:
        return ''
    h = h.split('?')[0].split('#')[0]
    m = re.search(r'/job_detail/[^/]+\.html', h)
    return m.group(0) if m else h


HREF_RE = re.compile(r'/job_detail/[A-Za-z0-9_\-~.]+?\.html')


def ledger_hrefs(cfg=None):
    p = ledger_path(cfg)
    if not os.path.exists(p):
        return set()
    with open(p, encoding='utf-8') as f:
        return set(HREF_RE.findall(f.read()))


def ledger_companies(cfg=None):
    """Companies in the ledger; entry lines look like `- 公司 | 岗位 | 城市 | 链接`."""
    p = ledger_path(cfg)
    out = set()
    if not os.path.exists(p):
        return out
    with open(p, encoding='utf-8') as f:
        for line in f:
            m = re.match(r'^-\s*(?:\d+\.\s*)?([^|]+?)\s*\|', line)
            if m:
                out.add(m.group(1).strip())
    return out


def all_sent_hrefs(cfg=None):
    """Ledger ∪ every data/run*/sent.json — the authoritative 'already contacted' set."""
    hs = set(ledger_hrefs(cfg))
    if os.path.isdir(DATA):
        for d in os.listdir(DATA):
            p = os.path.join(DATA, d, 'sent.json')
            if os.path.exists(p):
                with open(p, encoding='utf-8') as f:
                    hs |= {norm_href(s['href']) for s in json.load(f)}
    return hs


def excluded_companies(cfg=None):
    cfg = cfg or load_config()
    return set(cfg.get('exclude_companies', []))


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding='utf-8') as f:
        return [json.loads(l) for l in f if l.strip()]


def append_jsonl(path, rows):
    with open(path, 'a', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')


# ---- per-run pacing: every captcha doubles the delays for the rest of the run ----

def pace_factor(d):
    try:
        with open(os.path.join(d, 'pace.json'), encoding='utf-8') as f:
            return max(1.0, float(json.load(f).get('factor', 1)))
    except (OSError, ValueError, AttributeError):
        return 1.0


def bump_pace(d, cap=4.0):
    f = min(cap, pace_factor(d) * 2)
    with open(os.path.join(d, 'pace.json'), 'w', encoding='utf-8') as fh:
        json.dump({'factor': f, 'updated': time.strftime('%Y-%m-%d %H:%M:%S')}, fh)
    return f


def search_filters(cfg, override=None):
    """Merged search filter settings: {'modes': {...}, 'active_modes': [...], 'common': {...}}"""
    sf = dict(cfg.get('search_filters') or {})
    if override:
        sf.update({k: v for k, v in override.items() if v is not None})
    sf.setdefault('modes', {})
    sf.setdefault('common', {})
    sf.setdefault('active_modes', list(sf['modes']))
    return sf


def local_filters(cfg, d=None):
    """config.json → local_filters, overridden per run by data/<run>/local_filters.json (workbench)."""
    lf = dict(cfg.get('local_filters') or {})
    if d:
        try:
            with open(os.path.join(d, 'local_filters.json'), encoding='utf-8') as f:
                lf.update(json.load(f))
        except (OSError, ValueError):
            pass
    lf.setdefault('min_company_size', cfg.get('min_company_size', 20))
    lf.setdefault('unknown_company_size', 'review')
    lf.setdefault('exclude_inactive_hr', False)
    lf.setdefault('recruit_types', ['日常实习', '暑期实习', '校招', '秋招', '春招'])
    return lf
