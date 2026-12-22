"""Windows / Linux browser backend: drives Chrome or Edge through the DevTools protocol.

The browser runs with its own profile folder (log in to BOSS直聘 there once; the login
is kept) and a debugging port bound to 127.0.0.1. Standard library only.

  python browser_cdp.py launch     # start the browser (or reuse it) on the BOSS 直聘 page
  python browser_cdp.py status     # print the endpoint and the controlled tab
"""
import base64, json, os, shutil, socket, struct, subprocess, sys, time, urllib.parse, urllib.request

import page_guard

HOST = '127.0.0.1'
PORT = int(os.environ.get('BOSS_CDP_PORT', '9222'))
START_URL = 'https://www.zhipin.com/web/geek/jobs'


def _profile_dir():
    base = os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), '.local', 'share')
    return os.environ.get('BOSS_BROWSER_PROFILE') or os.path.join(base, 'boss-apply-agent', 'browser-profile')


def _state_file():
    return os.path.join(os.path.dirname(_profile_dir()), 'main-tab.txt')


def find_browser():
    """Chrome first, then Edge. BOSS_BROWSER_PATH overrides."""
    override = os.environ.get('BOSS_BROWSER_PATH')
    if override:
        return override if os.path.exists(override) else None
    candidates = []
    for env in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
        root = os.environ.get(env)
        if root:
            candidates.append(os.path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe'))
    for env in ('PROGRAMFILES(X86)', 'PROGRAMFILES'):
        root = os.environ.get(env)
        if root:
            candidates.append(os.path.join(root, 'Microsoft', 'Edge', 'Application', 'msedge.exe'))
    for path in candidates:
        if os.path.exists(path):
            return path
    for name in ('google-chrome', 'chromium', 'chromium-browser', 'microsoft-edge'):
        found = shutil.which(name)
        if found:
            return found
    return None


def browser_name():
    path = (find_browser() or '').lower()
    return 'Edge' if 'edge' in path else 'Chrome'


class CDPError(RuntimeError):
    pass


def _http(path, method='GET', timeout=5):
    req = urllib.request.Request(f'http://{HOST}:{PORT}{path}', method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def endpoint_alive():
    try:
        _http('/json/version', timeout=2)
        return True
    except OSError:
        return False


def launch(url=START_URL, wait=20):
    """Start the browser with the dedicated profile; no-op if it is already listening."""
    if endpoint_alive():
        return True
    exe = find_browser()
    if not exe:
        raise CDPError('没找到 Chrome 或 Edge。请安装其一，或设置环境变量 BOSS_BROWSER_PATH。')
    os.makedirs(_profile_dir(), exist_ok=True)
    args = [exe, f'--remote-debugging-port={PORT}', f'--user-data-dir={_profile_dir()}',
            '--no-first-run', '--no-default-browser-check', url]
    flags = 0
    if os.name == 'nt':
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if endpoint_alive():
            return True
        time.sleep(0.5)
    raise CDPError(f'浏览器已启动，但调试端口 {PORT} 没有响应。请关闭这个专用浏览器窗口后重试。')


def pages():
    return [t for t in _http('/json/list') if t.get('type') == 'page']


# ---------------------------------------------------------------- websocket

class _WS:
    """Minimal RFC 6455 client: text frames, client masking, ping/close handling."""

    def __init__(self, url, timeout):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + ('?' + u.query if u.query else '')
        self.sock.sendall((f'GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\n'
                           'Upgrade: websocket\r\nConnection: Upgrade\r\n'
                           f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
        head = b''
        while b'\r\n\r\n' not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError('DevTools 连接被拒绝')
            head += chunk
        status = head.split(b'\r\n', 1)[0]
        if b' 101 ' not in status + b' ':
            raise CDPError('DevTools 握手失败：' + status.decode(errors='replace'))
        self.buf = head.split(b'\r\n\r\n', 1)[1]

    def settimeout(self, t):
        self.sock.settimeout(t)

    def _recv_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CDPError('DevTools 连接已断开')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send_frame(self, opcode, payload):
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack('>H', n)
        else:
            header += bytes([0x80 | 127]) + struct.pack('>Q', n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send(self, text):
        self._send_frame(0x1, text.encode('utf-8'))

    def recv(self):
        message = b''
        while True:
            b1, b2 = self._recv_exact(2)
            fin, opcode, n = b1 & 0x80, b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack('>H', self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b2 & 0x80 else None
            data = self._recv_exact(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x9:
                self._send_frame(0xA, data)
                continue
            if opcode == 0x8:
                raise CDPError('DevTools 连接已关闭')
            if opcode in (0x0, 0x1, 0x2):
                message += data
                if fin:
                    return message.decode('utf-8')

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Tab:
    def __init__(self, target_id):
        self.id = target_id
        self.ws = None
        self.seq = 0

    def _connect(self, timeout):
        url = f'ws://{HOST}:{PORT}/devtools/page/{self.id}'
        self.ws = _WS(url, timeout)

    def call(self, method, params=None, timeout=25, *, retry=True):
        for attempt in (0, 1):
            try:
                if self.ws is None:
                    self._connect(timeout)
                self.ws.settimeout(timeout)
                self.seq += 1
                my_id = self.seq
                self.ws.send(json.dumps({'id': my_id, 'method': method, 'params': params or {}}))
                deadline = time.monotonic() + timeout
                while True:
                    if time.monotonic() > deadline:
                        raise socket.timeout()
                    msg = json.loads(self.ws.recv())
                    if msg.get('id') == my_id:
                        if 'error' in msg:
                            raise CDPError(msg['error'].get('message', 'CDP error'))
                        return msg.get('result', {})
            except socket.timeout:
                self.close()
                raise subprocess.TimeoutExpired(method, timeout)
            except (OSError, CDPError):
                self.close()
                if attempt or not retry:
                    raise
        return {}

    def evaluate(self, expr, timeout=25, *, retry=True):
        res = self.call('Runtime.evaluate', {'expression': expr, 'returnByValue': True,
                                             'userGesture': True}, timeout, retry=retry)
        if res.get('exceptionDetails'):
            return ''
        value = res.get('result', {}).get('value')
        return _as_text(value)

    def navigate(self, url, timeout=25):
        return self.call('Page.navigate', {'url': url}, timeout)

    def close(self):
        if self.ws:
            self.ws.close()
        self.ws = None


def _as_text(value):
    """Mimic what Safari's `do JavaScript` prints, so callers parse the same strings."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float, str)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


# ------------------------------------------------------------- tab registry

_main = None
_pinned = None
_scratch = {}
_reader_ids = set()


def _remembered_id():
    try:
        with open(_state_file(), encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return ''


def _is_boss(page):
    try:
        url = urllib.parse.urlsplit(page.get('url', ''))
        host = url.hostname or ''
        return url.scheme in ('https', 'http') and (host == 'zhipin.com' or host.endswith('.zhipin.com'))
    except ValueError:
        return False


def _select_main(target_id):
    global _main
    if _main is not None:
        _main.close()
    _main = Tab(target_id) if target_id else None
    if target_id and target_id != _remembered_id():
        try:
            with open(_state_file(), 'w', encoding='utf-8') as f:
                f.write(target_id)
        except OSError:
            pass
    return _main


def _boss_pages(*, include_readers=False):
    # Refresh targets at session boundaries. A window may have been closed or relaunched.
    preferred = _remembered_id()
    targets = pages()
    _reader_ids.intersection_update(p['id'] for p in targets)
    return sorted((p for p in targets if _is_boss(p) and (include_readers or p['id'] not in _reader_ids)),
                  key=lambda p: p['id'] != preferred)


def _page_status(page):
    return page_guard.status(page.get('title') or '', urllib.parse.urlsplit(page['url']).path)


def inspect_login(expression):
    """Read current BOSS tabs without launching a browser or navigating a user's tab."""
    _select_main(None)
    if not endpoint_alive():
        return {}
    # A retained reader may still require verification. Inspect it, never select it.
    targets = [(page, _page_status(page)) for page in _boss_pages(include_readers=True)]
    if not targets:
        return {'onBoss': False}
    # A site challenge is separate from account login. Leave verification to the user.
    if any(status == 'verification' for _, status in targets):
        return {'onBoss': True, 'challenge': True}
    active = None
    fallback = None
    for page, status in targets:
        tab = Tab(page['id'])
        try:
            info = json.loads(tab.evaluate(expression, timeout=4) or '{}')
        except (CDPError, OSError, ValueError, subprocess.TimeoutExpired):
            continue  # The tab may have disappeared between enumeration and reading.
        finally:
            tab.close()
        if not isinstance(info, dict) or not info.get('onBoss'):
            continue
        # A visible challenge can cover an otherwise logged-in tab without changing
        # its URL. Inspect all BOSS tabs before remembering an active one.
        if info.get('challenge'):
            return {'onBoss': True, 'challenge': True}
        if status in ('login', 'loading'):
            info[status] = True
        if info.get('login') or info.get('loading'):
            info['active'] = False
        if info.get('active'):
            if active is None and page['id'] not in _reader_ids:
                active = (page['id'], info)
        elif fallback is None or info.get('login') or (info.get('loading') and not fallback.get('login')):
            fallback = info
    if active is not None:
        _select_main(active[0])
        return active[1]
    return fallback or {'onBoss': True, 'unreadable': True}


def main_tab(refresh=False, *, connected_only=False):
    """Reuse the selected tab inside an operation and reselect at the next session boundary."""
    global _pinned
    # A workbench sender must never choose a background reader if its tab disappears.
    # Keep this cache separate so pinning cannot overwrite the user's remembered selection.
    if 'BOSS_WORKBENCH_TARGET' in os.environ:
        target = os.environ['BOSS_WORKBENCH_TARGET'].strip()
        if not target or target in _reader_ids or not any(
                p.get('id') == target and _is_boss(p) for p in pages()):
            raise CDPError('指定的 BOSS 投递标签页已关闭或离开站点，请重新连接。')
        if refresh or _pinned is None or _pinned.id != target:
            if _pinned is not None:
                _pinned.close()
            _pinned = Tab(target)
        return _pinned
    if connected_only:
        if _main is None or _main.id in _reader_ids:
            raise CDPError('请先在工作台连接 BOSS 直聘。')
        return _main
    if _main is not None and not refresh:
        return _main
    launch()
    boss = _boss_pages()
    if boss:
        return _select_main(boss[0]['id'])
    target = _http('/json/new?' + urllib.parse.quote(START_URL, safe=':/?=&'), method='PUT')
    return _select_main(target['id'])


class ChatWindows:
    """Follow only a new BOSS popup opened by this job. Never retarget an existing chat."""
    def __init__(self):
        self.origin = self.current = main_tab()
        self.before = {p['targetId'] for p in self._pages()}
        self.popup = None

    def _pages(self):
        targets = self.origin.call('Target.getTargets', timeout=4)['targetInfos']
        return [p for p in targets if p['type'] == 'page']

    def poll(self):
        children = []
        states = set()
        for page in self._pages():
            new_child = page['targetId'] not in self.before and page.get('openerId') == self.origin.id
            if page['targetId'] != self.origin.id and not new_child:
                continue
            if _is_boss(page):
                states.add(_page_status(page))
            if new_child:
                children.append(page)
        if 'verification' in states:
            return 'CAPTCHA_STOP'
        if 'login' in states:
            return 'LOGIN_REQUIRED'
        if 'loading' in states:
            return 'WAIT'
        if not children:
            return 'WAIT' if self.popup else 'READY'
        if len(children) != 1:
            return 'SKIP_GUARD_CHAT'
        page = children[0]
        if page['url'] in ('about:blank', ''):
            return 'WAIT'
        if not _is_boss(page) or (self.popup and page['targetId'] != self.popup.id):
            return 'SKIP_GUARD_CHAT'
        if not self.popup:
            self.popup = self.current = Tab(page['targetId'])
            self.current.call('Page.bringToFront', timeout=5)
        return 'READY'

    def evaluate(self, expr):
        # A lost response could follow a successful click. Never replay a write.
        return self.current.evaluate(expr, retry=False).strip()

    def close(self, verified=False):
        if self.popup:
            try:
                # Keep uncertain results and verification pages visible for manual review.
                if verified and self.poll() == 'READY':
                    path = urllib.parse.urlsplit(self.popup.evaluate('location.href', timeout=3))
                    if path.path.rstrip('/').endswith('/chat') and _is_boss({'url': path.geturl()}):
                        self.popup.call('Page.close', timeout=3, retry=False)
                        self.origin.call('Page.bringToFront', timeout=3)
            except (OSError, CDPError, subprocess.TimeoutExpired, ValueError):
                pass
            finally:
                self.popup.close()


def new_tab():
    launch()
    target = _http('/json/new?about:blank', method='PUT')
    index = len(_scratch) + 2
    _scratch[index] = Tab(target['id'])
    return index


def close_scratch(keep=()):
    """Close the scratch tabs this process opened (never the main tab or the user's own tabs)."""
    closed = 0
    keep = {int(k) for k in keep}
    for index, tab in list(_scratch.items()):
        if index in keep:
            continue
        tab.close()
        try:
            urllib.request.urlopen(f'http://{HOST}:{PORT}/json/close/{tab.id}', timeout=5).read()
            closed += 1
        except OSError:
            pass
        del _scratch[index]
    return closed


def front_scratch(index):
    """Show one scratch tab (e.g. the captcha page) to the user."""
    tab = scratch_tab(index)
    tab.call('Page.bringToFront', timeout=10)


def scratch_tab(index):
    tab = _scratch.get(int(index))
    if tab is None:
        raise CDPError(f'没有编号为 {index} 的临时标签页')
    return tab


def bring_to_front():
    tab = main_tab()
    tab.call('Page.bringToFront', timeout=10)


def cli():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'launch'
    if cmd == 'launch':
        launch()
        print(f'{browser_name()} 已就绪（调试端口 {PORT}，专用资料夹 {_profile_dir()}）。'
              '首次使用请在这个窗口登录 BOSS 直聘。')
    elif cmd == 'status':
        if not endpoint_alive():
            print('浏览器未运行。'); sys.exit(1)
        tab = main_tab()
        print('controlled tab:', tab.id, tab.evaluate('location.href'))
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    cli()
