#!/usr/bin/env python3
"""Loopback-only web workbench for the BOSS workflow (Safari on macOS, Chrome/Edge elsewhere)."""

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection, HTTPException
from copy import deepcopy
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import ai_config, delivery, greeting_llm, notifier, resume_render, resume_service, jd_batches
from .decisions import DecisionLog, GreetingWriter
from .jd_batches import Paused
from . import settings as preferences
from . import monitor, pool_restore, reply_scan, search_progress
from .matching import DEMO_JOBS, DEMO_RESUME, extract_pdf_with_method, garbled, prepare_candidates


ASSETS = Path(__file__).resolve().parent
ROOT = ASSETS.parent
DATA = ROOT / 'data'
SKILL = ROOT / '.claude' / 'skills' / 'boss-zhipin-apply'
SCRIPTS = SKILL / 'scripts'
CONFIG = ROOT / 'config.json'
sys.path.insert(0, str(SCRIPTS))
import common  # noqa: E402  (browser backend shared with the CLI scripts)
import page_guard  # noqa: E402
import filter as jd_filter  # noqa: E402
import fetch_jd  # noqa: E402
import jd_sources  # noqa: E402
import image_resume  # noqa: E402
import boss_filters  # noqa: E402  (BOSS 筛选项与编码，shared with collect.py)
BROWSER = common.browser_label()
WORKBENCH_VERSION = 15
BUSY = {'collecting', 'selecting', 'sending', 'generating'}
AUTO_DEFAULTS = {'max_send': 20}
BOSS_CATEGORIES = ('degree', 'salary', 'scale', 'stage', 'industry')  # 求职类型/经验由「搜索模式」决定
RECRUIT_TYPES = ('日常实习', '暑期实习', '校招', '秋招', '春招')
LOCAL_NUMBERS = {'graduation_year': (2020, 2035), 'max_days_per_week': (1, 7), 'available_months': (1, 24),
                 'min_salary_daily': (0, 5000), 'min_salary_monthly_k': (0, 200), 'min_company_size': (0, 100000)}
RESUME_FILE_LIMIT = 10 * 1024 * 1024
BODY_LIMIT = 14 * 1024 * 1024
LOGIN_JS = r"""(() => {
  const onBoss = /(^|\.)zhipin\.com$/.test(location.hostname);
  const resume = [...document.links].some(a => a.textContent.trim().startsWith('简历') && a.pathname.includes('/resume'));
  const chat = [...document.links].some(a => a.textContent.trim().startsWith('消息') && a.pathname.includes('/chat'));
  const guard = """ + page_guard.STATUS_JS + r""";
  return JSON.stringify({onBoss, active: onBoss && !guard && resume && chat,
    challenge: guard === 'verification', login: guard === 'login', loading: guard === 'loading'});
})()"""


def notify(title, message):
    """Best-effort desktop notification; never raises."""
    try:
        if sys.platform == 'darwin':
            subprocess.Popen(['osascript', '-e', f'display notification {json.dumps(message)} with title {json.dumps(title)}'])
        elif os.name == 'nt':
            script = ('Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing;'
                      '$n=New-Object System.Windows.Forms.NotifyIcon; $n.Icon=[System.Drawing.SystemIcons]::Information;'
                      '$n.Visible=$true; $n.ShowBalloonTip(10000, $env:N_TITLE, $env:N_MSG, 0); Start-Sleep 11; $n.Dispose()')
            subprocess.Popen(['powershell', '-NoProfile', '-WindowStyle', 'Hidden', '-Command', script],
                             env={**os.environ, 'N_TITLE': title, 'N_MSG': message},
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError:
        pass


def keep_awake(on):
    """Stop Windows from sleeping while an automatic run is active (per-thread flag)."""
    if os.name != 'nt':
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
    except (OSError, AttributeError):
        pass


class RequestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def read_json(path, fallback):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return fallback


def read_lines(path):
    try:
        return path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []


def run_id(prefix):
    return f'{prefix}{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}'


def script_command(script, *args):
    return [sys.executable, '-B', '-X', 'utf8', str(SCRIPTS / script), *args]


class Workbench:
    def __init__(self):
        self.config = json.loads(CONFIG.read_text(encoding='utf-8'))
        self.cities = {**self.config['cities_primary'], **self.config['cities_supplement']}
        self.csrf = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.commands = threading.Lock()
        self.session = {'connected': False, 'detail': f'请在 {BROWSER} 登录 BOSS 直聘，再检查登录。'}
        try:
            self.resume = resume_service.load()
        except ValueError as error:
            self.resume = {'name': '简历读取失败，请删除后重新上传', 'text': '', 'profile': {}, 'error': str(error)}
        self.writer = GreetingWriter()
        self.history = DecisionLog(DATA, norm_href=common.norm_href)
        self.image = image_resume.info(DATA)
        self.revision = 0
        self.active_run = None
        self.demo_resume = {'name': '演示简历', 'text': DEMO_RESUME, 'profile': {}}
        self.approval = None
        self.proc = self.proc_script = None
        self.sender_target = None
        self.pause_requested = False
        self.filters_status = 'idle'
        self.auto_settings = {k: self.config.get('auto', {}).get(k, v) for k, v in AUTO_DEFAULTS.items()}
        self.preferences = None
        self.preferences_error = ''
        self._pool_cache = None
        try:
            saved = preferences.read(DATA)
            if saved is not None:
                self.preferences = self.validate_settings(saved)
        except (OSError, ValueError, RequestError):
            # Keep the old checkpoint usable. Do not start a new task with silent fallback settings.
            self.preferences_error = '上次保存的投递设置无法读取或已失效，请重新核对并保存。'
        self.restore_paused()

    def restore_paused(self):
        """Restore only local work. No browser navigation, AI calls or automatic restart."""
        if not (DATA / 'paused-collection.json').exists():
            return
        try:
            run = jd_batches.load_pause(DATA, self.resume, ai_config.public_config(self.config),
                                        self.config['send']['max_per_run'])
            if run:
                if run.get('search'):
                    self.sync_search(run)
                if jd_batches.plan(run)['stage'] == 'select':
                    self.sync_candidates(run)
                    self.read_progress(run)
                    run['counts']['eligible'] = len(self.eligible_jobs(run))
                self.active_run = run
                self.add_log(run, '已恢复本机暂停进度，未启动采集或投递。')
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.session['detail'] = '上次暂停记录无法恢复，原采集文件仍保留在本机。'

    def require_idle(self):
        if self.active_run and self.active_run['phase'] in BUSY:
            raise RequestError('当前批次仍在运行，请等待结束。', 409)

    def state(self):
        with self.lock:
            current = deepcopy(self.active_run)
            resume = self.resume.copy()
            if current and current['mode'] == 'live':
                self.read_progress(current)
            history = self.history.with_live(current)
            if current:
                current.update(jd_batches.controls(current))
                monitor.present(current)
                current['remainingCap'] = self.remaining_cap(current)
                current['counts']['picked'] = sum(
                    j.get('status') == '待发送' or self.processed(j)
                    or (not current.get('auto') and bool(j.get('greeting')))
                    for j in current['candidates'])
            if current and current.get('auto'):
                current['auto'].pop('resume', None)
                current['auto'].pop('items', None)
            if current and current['mode'] == 'demo':
                resume = self.demo_resume.copy()
            ai = ai_config.public_config(self.config)
            filters = self.filter_settings()
            defaults = self.public_settings(filters)
            auto = dict(max_send=defaults['maxSend'])
            return {
                'csrf': self.csrf,
                'ai': ai, 'history': history.recent(), 'stats': history.stats(),
                'image': self.image if not self.in_demo() else None,
                'app': {'version': WORKBENCH_VERSION, 'browser': BROWSER, 'llm': ai['enabled'],
                        'auto': auto, 'settings': defaults,
                        'reusablePool': self.reusable_pool(defaults),
                        'imageSupported': common.BACKEND != 'safari',
                        'maxChars': self.config['greeting']['max_chars'], 'revision': self.revision,
                        'sendCap': int(self.config['send']['max_per_run']), 'cities': list(self.cities), 'queries': defaults['queries'],
                        'defaultResumeName': self.resume['name'], 'filters': filters},
                'session': self.session.copy(),
                'resume': resume,
                'run': current,
            }

    # ------------------------------------------------------------------ BOSS filters

    def filter_settings(self):
        options = boss_filters.load_options()
        sf = self.config.get('search_filters') or {}
        local = {key: value for key, value in (self.config.get('local_filters') or {}).items() if not key.startswith('_')}
        local.setdefault('min_company_size', self.config.get('min_company_size', 20))
        local.setdefault('exclude_inactive_hr', False)
        if self.preferences is not None:
            sf = {**sf, 'active_modes': self.preferences['modes'], 'common': self.preferences['common']}
            local.update(self.preferences['local'])
        return {
            'verified': options['verified'], 'fetchedAt': options['fetched_at'], 'status': self.filters_status,
            'labels': boss_filters.LABELS,
            'options': {cat: [o['name'] for o in options['options'].get(cat, [])] for cat in boss_filters.CATEGORIES},
            'modes': {name: dict(spec or {}) for name, spec in (sf.get('modes') or {}).items()},
            'activeModes': sf.get('active_modes', list(sf.get('modes') or {})),
            'common': {cat: (sf.get('common') or {}).get(cat) or [] for cat in BOSS_CATEGORIES},
            'recruitTypes': list(RECRUIT_TYPES), 'local': local,
        }

    def refresh_filters(self, _payload):
        self.require_live()
        if self.filters_status == 'loading':
            raise RequestError('正在读取 BOSS 筛选项，请稍候。', 409)
        if not self.session['connected']:
            raise RequestError(f'请先在 {BROWSER} 登录 BOSS 直聘并检查登录，再同步筛选项。', 409)
        self.filters_status = 'loading'

        def worker():
            try:
                result = subprocess.run(script_command('boss_filters.py', 'fetch'), cwd=ROOT,
                                        capture_output=True, text=True, encoding='utf-8', errors='replace',
                                        timeout=120)
                out = (result.stdout + result.stderr).strip().splitlines()
                status = 'ok' if result.returncode == 0 else ('blocked' if result.returncode == 3 else 'error')
                detail = out[-1] if out else ''
            except (OSError, subprocess.SubprocessError) as error:
                status, detail = 'error', str(error)
            with self.lock:
                self.filters_status = status if status == 'ok' else f'{status}: {detail[:200]}'

        threading.Thread(target=worker, daemon=True).start()

    def validate_filters(self, payload, settings=None):
        if settings is None:
            settings = self.filter_settings()
        modes = payload.get('modes', settings['activeModes'])
        if not isinstance(modes, list) or any(not isinstance(m, str) or m not in settings['modes'] for m in modes):
            raise RequestError('搜索模式无效，请刷新页面。')
        common_filters = payload.get('common', settings['common'])
        if not isinstance(common_filters, dict):
            raise RequestError('BOSS 筛选项格式无效。')
        clean_common = {}
        for cat in BOSS_CATEGORIES:
            names = common_filters.get(cat) or []
            if not isinstance(names, list) or any(n not in settings['options'][cat] for n in names):
                raise RequestError(f"{boss_filters.LABELS[cat]}里有 BOSS 不提供的选项，请重新同步筛选项。")
            if cat in boss_filters.SINGLE and len(names) > 1:
                raise RequestError(f'{boss_filters.LABELS[cat]}只能选一项。')
            clean_common[cat] = list(dict.fromkeys(names))
        local = payload.get('local', settings['local'])
        if not isinstance(local, dict):
            raise RequestError('本地筛选格式无效。')
        clean_local = {}
        types = local.get('recruit_types', list(RECRUIT_TYPES))
        if not isinstance(types, list) or not types or any(t not in RECRUIT_TYPES for t in types):
            raise RequestError('请至少选择一种招聘类型。')
        clean_local['recruit_types'] = types
        for key, (low, high) in LOCAL_NUMBERS.items():
            value = local.get(key)
            if value in (None, ''):
                clean_local[key] = None if key not in ('min_salary_daily', 'min_salary_monthly_k', 'min_company_size') else 0
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise RequestError(f'筛选数值超出范围：{key}')
            clean_local[key] = value
        unknown = local.get('unknown_company_size', 'review')
        if unknown not in ('review', 'drop'):
            raise RequestError('规模未知的处理方式无效。')
        clean_local['unknown_company_size'] = unknown
        if not isinstance(local.get('exclude_inactive_hr', False), bool):
            raise RequestError('HR 活跃度筛选值无效。')
        clean_local['exclude_inactive_hr'] = local.get('exclude_inactive_hr', False)
        return {'modes': list(dict.fromkeys(modes)), 'common': clean_common, 'local': clean_local}

    def public_settings(self, filters):
        saved = self.preferences is not None
        defaults = deepcopy(self.preferences) if saved else preferences.defaults(
            self.config, self.cities, filters, self.auto_settings, self.image)
        return {**defaults, 'saved': saved, 'error': self.preferences_error}

    def validate_settings(self, payload):
        if not isinstance(payload, dict):
            raise RequestError('投递设置格式无效。')
        available = self.filter_settings()
        raw = {**self.public_settings(available), **payload}
        try:
            return preferences.clean(raw, self.cities, int(self.config['send']['max_per_run']),
                                     self.validate_filters(raw, available))
        except ValueError as exc:
            raise RequestError(str(exc)) from exc

    def save_settings(self, payload):
        """Only next-run defaults change. Keep approvals, active settings and the resume checkpoint intact."""
        if self.in_demo():
            raise RequestError('演示模式不修改真实投递设置，请先退出演示。', 409)
        clean = self.validate_settings(payload)
        preferences.save(DATA, clean)
        self.preferences = clean
        self.preferences_error = ''
        return {'ok': True, 'settings': {**deepcopy(clean), 'saved': True, 'error': ''}}

    def run_settings(self, payload, mode):
        if self.preferences_error:
            raise RequestError(self.preferences_error, 409)
        return self.validate_settings({**payload, 'mode': mode})

    def search_groups(self, choices):
        cities = {name: self.cities[name] for name in choices['cities']}
        return search_progress.plan(self.config, cities, choices['queries'], choices.get('filters', choices))

    def reusable_pool(self, choices, *, refresh=False):
        current = self.active_run or {}
        if (self.in_demo() or current.get('phase') in BUSY or jd_batches.can_checkpoint(current)
                or self.preferences_error):
            return None
        exclude = None if current.get('phase') in ('done', 'ended') else current.get('id')
        now = time.monotonic()
        key = (current.get('id'), current.get('phase'), self.filters_status,
               jd_batches.fingerprint([choices[k] for k in ('cities', 'queries', 'modes', 'common')]))
        if not refresh and self._pool_cache:
            old, expires, result = self._pool_cache
            if old == key and now < expires:
                return result
        try:
            result = pool_restore.find(DATA, self.search_groups(choices), exclude=exclude)
        except (OSError, KeyError, ValueError):
            result = None
        self._pool_cache = (key, now + 30, result)
        return result

    def begin_collection(self, choices, payload):
        """Reuse is opt-in. Start with new quotas, local rules and no old approvals."""
        groups = self.search_groups(choices)
        if not groups:
            raise RequestError('没有有效的搜索组合，请检查城市和岗位关键词。')
        identifier = run_id('run-workbench-')
        source = payload.get('reuseRun')
        if source is not None:
            offered = self.reusable_pool(choices, refresh=True)
            if not offered or source != offered['id']:
                raise RequestError('可复用的岗位已变化，请刷新后核对，或取消复用。', 409)
            pool_restore.seed(DATA, source, DATA / identifier, groups)
        current = self.new_run('live', 'collecting', identifier)
        current['settings'] = choices
        current['search'] = {'batchSize': self.search_size(), 'screened': 0}
        search_progress.sync(current, DATA / identifier, groups)
        current['search']['planHash'] = jd_batches.fingerprint([g['key'] for g in groups])
        if source is not None:
            current['counts']['pool'] = offered['pool']
            self.add_log(current, f"已复用 {offered['pool']} 个岗位，完成 {offered['done']}/{len(groups)} 组搜索。先筛选已有岗位。")
        return current

    def search_size(self):
        return max(1, min(20, int(self.config.get('pace', {}).get('search_batch_size', 3))))

    def sync_search(self, current):
        plan = jd_batches.plan(current)
        groups = self.search_groups(plan)
        search = current.setdefault('search', {'batchSize': self.search_size(), 'screened': 0})
        signature = jd_batches.fingerprint([group['key'] for group in groups])
        if search.setdefault('planHash', signature) != signature:
            raise ValueError('搜索条件或平台筛选编码已变更，请检查后再继续。')
        search_progress.sync(current, DATA / current['id'], groups)
        if search['done'] < search['screened']:
            raise ValueError('已完成的搜索组记录不完整，请核对本地采集文件。')
        return groups

    def collect_args(self, current, cities, queries, filters):
        """Write the run's local rules and build collect.py arguments (BOSS filters go into the search URL)."""
        directory = DATA / current['id']
        directory.mkdir(parents=True, exist_ok=True)
        local = dict(filters['local'])
        if 'excludeCompanies' in current.get('settings', {}):
            local['exclude_companies'] = current['settings']['excludeCompanies']
        jd_batches.atomic_json(directory / 'local_filters.json', local)
        search = {'active_modes': filters['modes'], 'common': filters['common']}
        search_state = current.get('search', {})
        groups = min(search_state.get('batchSize', self.search_size()),
                     max(1, search_state.get('total', self.search_size()) - search_state.get('done', 0)))
        return ('--cities', ','.join(cities), '--queries', ','.join(queries), '--max-groups', str(groups),
                '--stop-file', str(self.stop_file(current)),
                '--filters-json', json.dumps(search, ensure_ascii=False),
                *(('--modes', ','.join(filters['modes'])) if filters['modes'] else ()))

    def read_progress(self, current):
        directory = DATA / current['id']
        current['counts']['pool'] = len(read_lines(directory / 'pool.jsonl'))
        current['counts']['details'] = len(read_lines(directory / 'details.jsonl'))
        records = {common.norm_href(row['href']): row for row in read_json(directory / 'sent.json', [])}
        results, legacy = delivery.log_results(read_lines(directory / 'sent.log'))
        sending = (current['phase'] == 'sending' and self.proc is not None and
                   self.proc_script == 'send_batch.py')
        for row in current['candidates']:
            href = common.norm_href(row['href'])
            if href in records:
                # The worker checkpoints verified=False *before* clicking. During the echo
                # wait it can still withdraw that entry. An exited worker leaves a real risk
                # of a send, so reconcile it as uncertain even if no JOB_RESULT arrived.
                if (sending and records[href].get('verified') is False and row.get('status') == '待发送'
                        and results.get(href) != 'SENT_UNVERIFIED'
                        and href not in self.history.outcomes.get(current['id'], {})):
                    continue
                delivery.apply_record(row, records[href])
            else:
                delivery.apply_failure(row, results.get(href) or legacy.get(row['company']))
        current['counts'].update(delivery.counts(current['candidates']))

    def record_job_result(self, current, href, result):
        """A worker emits JOB_RESULT before appending sent.log. Only commit that finished job."""
        with self.lock:
            job = next((row for row in current['candidates'] if common.norm_href(row['href']) == href), None)
            if not job:
                return
            monitor.mark(current, 'result', job)
            if current.get('pipeline'):
                job['sendResult'] = result
            sent = read_json(DATA / current['id'] / 'sent.json', [])
            record = next((row for row in reversed(sent) if common.norm_href(row['href']) == href), None)
            if record:
                delivery.apply_record(job, record)
            else:
                # A log line alone is not evidence of a confirmed send.
                delivery.apply_failure(job, result)
            if job.get('delivery_status') not in delivery.TERMINAL:
                return
            current['counts'].update(delivery.counts(current['candidates']))
            job['eventTime'] = time.strftime('%Y-%m-%d %H:%M:%S')
            try:
                self.history.record(current, terminal_only=True)
            except (OSError, ValueError):
                self.add_log(current, '保存本条投递历史失败，批次结束时将重新统计，请勿重复投递。')

    def open_boss(self, _payload):
        self.require_idle()
        if common.BACKEND == 'safari':
            result = subprocess.run(['/usr/bin/open', '-a', 'Safari', 'https://www.zhipin.com/web/geek/jobs'],
                                    capture_output=True, text=True, timeout=15)
            if result.returncode:
                raise RequestError('Safari 启动失败。请在 Safari 打开 BOSS 直聘官网。', 503)
        else:
            import browser_cdp
            try:
                fresh = not browser_cdp.endpoint_alive()
                browser_cdp.launch()
                if not fresh:
                    browser_cdp.main_tab(refresh=True).call('Page.bringToFront', timeout=10)
            except (OSError, browser_cdp.CDPError, subprocess.TimeoutExpired) as error:
                raise RequestError(f'{BROWSER} 启动失败：{error}', 503)
        self.session = {'connected': False, 'detail': '已打开官网。登录完成后，请回到这里检查登录。'}
        self.leave_demo()

    def check_login(self, _payload):
        self.require_idle()
        try:
            if common.BACKEND == 'safari':
                result = subprocess.run(
                    ['/usr/bin/osascript', str(SCRIPTS / 'safari_js.applescript'), LOGIN_JS],
                    capture_output=True, text=True, timeout=15,
                )
                status = json.loads(result.stdout) if result.returncode == 0 else {}
            else:
                import browser_cdp
                status = browser_cdp.inspect_login(LOGIN_JS)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            status = {}
        connected = False
        if not isinstance(status, dict) or not status:
            detail = ('读取 Safari 失败。请用本机终端启动工作台，并在 Safari 开发菜单中允许 Apple 事件中的 JavaScript。'
                      if common.BACKEND == 'safari' else f'连不上 {BROWSER}。请先点「打开 BOSS」启动专用浏览器窗口。')
        elif not status.get('onBoss'):
            detail = f'已连接 {BROWSER}，但没有找到 BOSS 直聘页面。请在工作台点「打开 BOSS」。'
        elif status.get('challenge'):
            detail = f'请先在 {BROWSER} 完成平台验证，再检查登录。'
        elif status.get('login'):
            detail = f'BOSS 直聘需要登录。请在 {BROWSER} 完成登录后重新检查。'
        elif status.get('loading'):
            detail = 'BOSS 直聘页面仍在加载，稍后再检查登录。'
        elif status.get('unreadable'):
            detail = f'已连接 {BROWSER}，但无法读取 BOSS 页面。请等待页面加载完成后再检查。'
        elif not status.get('active'):
            detail = f'请在 {BROWSER} 登录 BOSS 直聘，看到「消息」和「简历」后再检查。'
        else:
            paused = self.active_run and self.active_run['phase'] == 'paused'
            detail = (f'{BROWSER} 已登录。任务仍暂停，请在「投递工作台」查看暂停原因。'
                      if paused else f'{BROWSER} 已登录，可以开始采集岗位。')
            connected = True
        self.session = {'connected': connected, 'detail': detail}
        current = self.active_run
        if current and current.get('phase') == 'paused' and (
                current.get('blocked') or current.get('pauseKind') == 'login'):
            # A saved pause describes an earlier page. Only a fresh browser check
            # can update that diagnosis. This must never start a worker.
            if connected:
                self.set_page_pause(current, 'checked', '已重新检查，BOSS 直聘已登录，当前未检测到安全验证。任务仍暂停。')
            elif isinstance(status, dict) and (status.get('challenge') or status.get('login')):
                self.set_page_pause(current, 'verification' if status.get('challenge') else 'login', detail)
        if connected:
            self.leave_demo()

    def leave_demo(self, _payload=None):
        self.require_idle()
        if self.active_run and self.active_run['mode'] == 'demo':
            self.active_run = None
            self.approval = None
            self.pause_requested = False

    # ----------------------------------------------------- AI & resume management

    def in_demo(self):
        return bool(self.active_run and self.active_run['mode'] == 'demo')

    def require_live(self):
        self.require_idle()
        if self.in_demo():
            raise RequestError('演示模式不调用外部服务，请先退出演示。', 409)

    def require_ai(self):
        self.require_live()
        if not ai_config.public_config(self.config)['enabled']:
            raise RequestError('请先在 AI 配置中启用并保存模型。')
        if not self.resume.get('text'):
            raise RequestError('请先保存简历。')

    def prepare_review(self, rows):
        enabled = ai_config.public_config(self.config)['enabled']
        candidates = prepare_candidates(rows, self.resume['text'], self.config, use_ai=enabled)
        for job in candidates:
            job.update(status='待选择', is_ai=False, ai_error='')
            if not self.resume['text']:
                job['greeting'] = ''
        return candidates

    def changed_inputs(self, *, keep_auto=False):
        """An old preview must never survive a change of model or candidate."""
        self.writer.cache.clear()
        self.approval = None
        self.revision += 1
        current = self.active_run
        if not current:
            return
        if jd_batches.can_checkpoint(current):
            if not keep_auto:
                jd_batches.forget_pause(DATA)
            else:
                jd_batches.save_pause(DATA, current, self.resume, ai_config.public_config(self.config))
        if jd_batches.plan(current) and current['phase'] in ('paused', 'error') and not keep_auto:
            self.active_run = None
            self.pause_requested = False
        elif current['phase'] in ('review', 'done') and not current.get('auto'):
            if current['mode'] == 'demo':
                current['candidates'] = prepare_candidates(current['candidates'], self.demo_resume['text'], self.config)
            else:
                finished = [row for row in current['candidates'] if self.processed(row)]
                pending = [row for row in current['candidates'] if not self.processed(row)]
                current['candidates'] = self.prepare_review(pending) + finished

    def save_ai(self, payload):
        self.require_live()
        old = ai_config.public_config(self.config)
        new = ai_config.save(self.config, payload)
        same_model = all(new[k] == old[k] for k in ('enabled', 'base_url', 'protocol', 'model', 'target_chars', 'prompt'))
        self.changed_inputs(keep_auto=same_model)
        return new

    def test_ai(self, _payload):
        self.require_live()
        greeting_llm.test_connection(self.config)
        return {'ok': True}

    def parse_resume(self, _payload):
        self.require_ai()
        entry = resume_service.parse(self.resume, self.config)
        with self.lock:
            self.resume = entry
            self.changed_inputs()

    def edit_profile(self, payload):
        self.require_live()
        self.resume = resume_service.update_profile(self.resume, payload.get('profile'))
        self.changed_inputs()

    def delete_resume(self, _payload):
        self.require_image_edit()
        resume_service.delete()
        image_resume.remove(DATA)
        self.image = None
        self.resume = resume_service.load()
        self.changed_inputs()

    def mark_reply(self, payload):
        with self.lock:
            current = self.active_run
            if current and current['mode'] == 'live' and current['id'] == payload.get('run'):
                current = deepcopy(current)
                self.read_progress(current)
            else:
                current = None
            self.history.mark_reply(payload.get('run'), payload.get('href'), payload.get('replied'), current)

    def scan_reply(self, _payload):
        # /api/reply-scan holds commands, like login checks. Don't block /state
        # during the browser read, and never accept a caller-supplied match.
        with self.lock:
            self.require_live()
            if self.filters_status == 'loading':
                return {'status': 'busy'}
            if not self.session['connected']:
                return {'status': 'disconnected'}
            if not self.history.stats()['sent']:
                return {'status': 'empty'}
        try:
            status, identity, stamp = reply_scan.scan(self.history, common.BACKEND == 'safari',
                                                      page_guard.STATUS_JS)
        except (OSError, ValueError, subprocess.SubprocessError):
            return {'status': 'unavailable'}
        if identity is None:
            return {'status': status}
        with self.lock:
            self.require_live()
            if self.history.mark_reply(*identity, True, automatic=True, reply_ts=stamp):
                return {'status': 'matched'}
            return {'status': 'already' if self.history.reply_marks[identity]['replied'] else 'dismissed'}

    def image_choice(self, payload):
        digest = payload.get('imageDigest')
        if digest in ('', None):
            return None
        if self.in_demo() or common.BACKEND == 'safari':
            raise RequestError('图片简历只支持真实任务的 Chrome 或 Edge。')
        if not self.image or digest != self.image['digest'] or self.image != image_resume.info(DATA):
            raise RequestError('图片简历不存在或已更换，请重新上传并确认。', 409)
        return digest

    def require_image_edit(self):
        self.require_live()
        current = self.active_run or {}
        if current.get('auto', {}).get('imageDigest') and current['phase'] not in ('done', 'ended'):
            raise RequestError('当前自动任务已选择图片简历，请先结束任务再更改。', 409)

    def save_image(self, payload):
        self.require_image_edit()
        self.image = image_resume.store(DATA, payload.get('name'), payload.get('base64'))
        self.approval = None
        return self.image

    def generate_image(self, payload):
        self.require_image_edit()
        if common.BACKEND == 'safari':
            raise RequestError('发送图片简历需要 Chrome 或 Edge。')
        if (payload.get('revision') != self.revision or
                payload.get('previousDigest') != (self.image or {}).get('digest') or
                self.image != image_resume.info(DATA)):
            raise RequestError('简历或图片已更新，请刷新后再生成。', 409)
        pdf, text = resume_service.image_input(self.resume)
        name, blob = resume_render.render(pdf, text)
        self.image = image_resume.store(DATA, name, base64.b64encode(blob).decode('ascii'),
                                        source='pdf' if pdf is not None else 'text')
        self.approval = None
        return self.image

    def preview_image(self, payload):
        # Keep private image bytes out of polling responses and browser history.
        if self.in_demo() or not self.image or payload.get('imageDigest') != self.image['digest']:
            raise RequestError('图片简历已变化，请刷新后重新查看。', 409)
        return image_resume.preview(DATA, self.image)

    def delete_image(self, _payload):
        self.require_image_edit()
        image_resume.remove(DATA)
        self.image = None
        self.approval = None

    def try_greeting(self, payload):
        """One isolated preview, with no run, browser, files or approval token involved."""
        self.require_ai()
        job = {}
        for key in ('company', 'title', 'jd'):
            value = payload.get(key, '')
            if not isinstance(value, str) or len(value) > (30000 if key == 'jd' else 200):
                raise RequestError('请检查公司、职位名称或岗位描述的长度。')
            job[key] = value.strip()
        if not job['jd']:
            raise RequestError('请先填写岗位 JD。')
        return self.writer.write(job, resume_service.context(self.resume), self.config, force=True)

    @staticmethod
    def processed(job):
        return delivery.attempted(job)

    def remaining_cap(self, current):
        maximum = self.config['send']['max_per_run']
        authorized = current.get('runLimit', current.get('auto', {}).get('settings', {}).get('max_send', maximum))
        return max(0, min(maximum, authorized) - jd_batches.used_slots(current))

    def generate_batch(self, payload):
        self.require_ai()
        current = self.active_run
        if not current or current.get('auto') or current['phase'] not in ('review', 'done'):
            raise RequestError('请先采集要审核的岗位。', 409)
        hrefs = payload.get('hrefs')
        if (not isinstance(hrefs, list) or not 1 <= len(hrefs) <= self.config['send']['max_per_run']
                or not all(isinstance(h, str) for h in hrefs) or len(set(hrefs)) != len(hrefs)):
            raise RequestError('请在本次投递上限内选择岗位，不可重复。')
        jobs = {job['href']: job for job in current['candidates'] if not self.processed(job)}
        if any(h not in jobs for h in hrefs):
            raise RequestError('仅能为本批次采集到的岗位生成招呼语。')
        self.approval = None
        current.update(phase='generating', error='')
        self.background(current, self.generate_run, [jobs[h] for h in hrefs], payload.get('force') is True)

    def write_job(self, job, context, force=False):
        """The model prepares text only. Never transfer a model's eligibility verdict to a job."""
        result = self.writer.write(job, context, self.config, force=force)
        problem = result.get('problem') or ('' if result.get('greeting') else '无有效文案')
        text = '' if problem else result['greeting']
        with self.lock:
            job.update(greeting=text, is_ai=bool(text), ai_error=problem, problem=problem,
                       reason=problem or '已生成招呼语', status='待选择' if text else '跳过：' + problem)
        return bool(text)

    def generate_run(self, current, jobs, force):
        context = resume_service.context(self.resume)
        n = 0
        for index, job in enumerate(jobs):
            with self.lock:
                monitor.mark(current, 'writing', job)
            self.add_log(current, f"正在生成 {index + 1}/{len(jobs)} · {job['company']} · {job['title']}")
            try:
                n += self.write_job(job, context, force)
            except (greeting_llm.LLMError, OSError, ValueError) as error:
                # Authentication, quota and protocol failures usually affect every subsequent item.
                with self.lock:
                    for pending in jobs[index:]:
                        pending.update(is_ai=False, greeting='', ai_error=str(error), status='生成中断',
                                       problem=str(error), reason=str(error))
                    current['error'] = str(error)
                    self.add_log(current, str(error))
                break
        with self.lock:
            current['phase'] = 'review'
            self.add_log(current, f'本次生成 {n}/{len(jobs)} 条可用招呼语，尚未发送。')


    def save_resume(self, payload):
        self.require_idle()
        raw_name = payload.get('name')
        name = Path(raw_name).name.strip() if isinstance(raw_name, str) else ''
        if not name:
            name = '我的简历'
        encoded = payload.get('base64')
        blob = None
        method = 'text'
        if encoded is not None:
            if not isinstance(encoded, str):
                raise RequestError('简历文件格式无效。')
            try:
                blob = base64.b64decode(encoded, validate=True)
                if len(blob) > RESUME_FILE_LIMIT:
                    raise RequestError('简历文件超过 10 MB。', 413)
                if name.lower().endswith('.pdf'):
                    text, method = extract_pdf_with_method(blob)
                elif name.lower().endswith(('.txt', '.md', '.markdown')):
                    text = blob.decode('utf-8-sig')
                else:
                    raise RequestError('请选择 PDF、TXT 或 Markdown 简历。')
            except (binascii.Error, UnicodeError) as error:
                raise RequestError('文件无法读取，请重新上传或直接粘贴简历。') from error
        else:
            text = payload.get('text')
        if not isinstance(text, str) or not text.strip():
            raise RequestError('请上传简历，或粘贴用于撰写招呼语的经历。')
        if len(text) > 100_000:
            raise RequestError('简历文字过长，请保留最近的经历和技能。')
        if garbled(text):
            raise RequestError('简历文字存在乱码，请检查文字后重新保存。原简历未被替换。')
        if self.in_demo():
            self.demo_resume = {'name': name[:160], 'text': text.strip(), 'profile': {}}
        else:
            # A generated picture belongs to one saved document. Never keep it
            # available for sending if a replacement render fails.
            if self.image and self.image.get('source'):
                self.require_image_edit()
                image_resume.remove(DATA)
                self.image = None
                self.approval = None
            self.resume = resume_service.save(name, text, blob)
        self.changed_inputs()
        if (payload.get('makeImage') is True and not self.in_demo() and
                not self.image and common.BACKEND != 'safari'):
            try:
                self.generate_image({'revision': self.revision})
            except (ValueError, OSError, RequestError) as error:
                return {'ok': True, 'method': method, 'imageError': str(error)[:250]}
        return {'ok': True, 'method': method}

    def new_run(self, mode, phase, identifier=None):
        if self.active_run and jd_batches.can_checkpoint(self.active_run):
            jd_batches.forget_pause(DATA)
        self.pause_requested = False
        self.active_run = {'id': identifier or run_id('demo-' if mode == 'demo' else 'run-workbench-'),
                           'mode': mode, 'phase': phase, 'logs': [], 'error': '',
                           'counts': {'pool': 0, 'details': 0, 'candidates': 0}, 'candidates': []}
        self.approval = None
        return self.active_run

    def add_log(self, current, message):
        with self.lock:
            line = message.strip()
            if line:
                current['logs'].append(line[:500])
                del current['logs'][:-150]

    def demo(self, _payload):
        self.require_idle()
        current = self.new_run('demo', 'review')
        self.demo_resume = {'name': '演示简历', 'text': DEMO_RESUME, 'profile': {}}
        current['candidates'] = prepare_candidates(DEMO_JOBS, self.demo_resume['text'], self.config)
        for job in current['candidates']:
            job['status'] = '待选择'
        total = len(current['candidates'])
        current['counts'] = {'pool': total, 'details': total, 'candidates': total}
        self.add_log(current, f'已加载 {total} 条虚拟岗位，可筛选并预览模拟发送。')

    def collect(self, payload):
        self.require_live()
        if not self.session['connected']:
            raise RequestError(f'请先检查 {BROWSER} 登录状态。', 409)
        if not self.resume['text'].strip():
            raise RequestError('请先提供简历。')
        choices = self.run_settings(payload, 'manual')
        cities, queries = choices['cities'], choices['queries']
        filters = preferences.filters_for_run(choices)
        current = self.begin_collection(choices, payload)
        current['runLimit'] = choices['maxSend']
        self.add_log(current, f"开始采集 {len(cities)} 个城市、{len(queries)} 组关键词，搜索模式：{'、'.join(filters['modes']) or '不限'}。")
        current['manual'] = dict(stage='collect', cities=cities, queries=queries, filters=filters)
        self.background(current, self.collect_run)

    def background(self, current, task, *args):
        monitor.start(current)

        def worker():
            try:
                task(current, *args)
            except Paused as pause:
                self.mark_paused(current, str(pause))
            except (OSError, ValueError, RequestError, subprocess.SubprocessError, greeting_llm.LLMError) as error:
                self.mark_paused(current, str(error), error=True)
            finally:
                with self.lock:
                    monitor.stop(current)
                self.record_outcome(current)

        threading.Thread(target=worker, name=current['id'], daemon=False).start()

    def set_page_pause(self, current, kind, message):
        current.update(blocked=kind == 'verification', pauseKind=kind, pauseReason=message)
        jd_batches.plan(current)['reason'] = message
        if kind in ('verification', 'login'):
            self.session = {'connected': False, 'detail': message}
        return message

    def page_pause_reason(self, current, kind, stage):
        messages = {
            'verification': f'{stage}时检测到 BOSS 安全验证。请在 {BROWSER} 手动完成验证后继续。',
            'login': f'{stage}时 BOSS 登录已失效。请在 {BROWSER} 重新登录后继续。',
            'loading': f'{stage}加载超时。请检查 {BROWSER} 中的页面，加载完成后再继续。',
        }
        with self.lock:
            return self.set_page_pause(current, kind, messages[kind])

    def send_stop_reason(self, current, stop_line):
        if 'CAPTCHA_STOP' in stop_line or '发送后出现验证' in stop_line:
            return self.page_pause_reason(current, 'verification', '发送消息')
        if 'LOGIN_REQUIRED' in stop_line:
            return self.page_pause_reason(current, 'login', '发送消息')
        if 'PAGE_TIMEOUT' in stop_line:
            return self.page_pause_reason(current, 'loading', '聊天页面')
        if 'QUOTA_OUT' in stop_line:
            return '今天的沟通次数已用完，已保留已处理记录。'
        return ''

    def forward_script(self, current, script, *args):
        if script in monitor.SCRIPTS:
            with self.lock:
                monitor.mark(current, monitor.SCRIPTS[script])
        tail = []
        stop_line = ''
        # List collection and sending never overlap. Only the sender uses a
        # subprocess while in-process JD readers own their background tabs.
        target = self.sender_target if script == 'collect.py' or (script == 'send_batch.py' and '--send' in args) else None
        env = {**os.environ, 'BOSS_WORKBENCH_TARGET': target} if target else None
        with subprocess.Popen(script_command(script, '--run', current['id'], *args), cwd=ROOT,
                              env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              encoding='utf-8', errors='replace', bufsize=1) as process:
            self.proc, self.proc_script = process, script
            try:
                for line in process.stdout:
                    if line.strip():
                        if script == 'collect.py' and line.startswith(search_progress.EVENT_PREFIX):
                            with self.lock:
                                search_progress.event(current, line)
                            continue
                        if line.startswith(monitor.EVENT_PREFIX):
                            with self.lock:
                                monitor.event(current, line)
                            continue
                        if script == 'send_batch.py' and '--send' in args and current['mode'] == 'live':
                            result = delivery.JOB_RESULT.match(line)
                            if result:
                                self.record_job_result(current, *result.groups())
                        if script == 'fetch_jd.py' and line.startswith(('JD_SAVED ', 'JD_MISS ')):
                            try:
                                self.sync_candidates(current)
                            except (ValueError, OSError):
                                # A checkpoint can be between writes; always sync again on process exit.
                                pass
                        if ' STOP (' in line:
                            stop_line = line.strip()
                            if self.sender_target and script == 'send_batch.py':
                                self.stop_file(current).touch(exist_ok=True)
                        tail.append(line.strip())
                        del tail[:-5]
                        self.add_log(current, line)
                code = process.wait()
            finally:
                self.proc = None
        if script in ('collect.py', 'fetch_jd.py') and code in (3, 4, 5):
            kind = {3: 'verification', 4: 'login', 5: 'loading'}[code]
            stage = '岗位列表' if script == 'collect.py' else '岗位详情'
            raise Paused(self.page_pause_reason(current, kind, stage if code == 5 else '读取' + stage))
        if self.pause_requested and not stop_line:
            raise Paused('已暂停。')
        if code == 2 and any('PROBE_FAIL' in line for line in tail):
            with self.lock:
                self.session = {'connected': False, 'detail': f'{BROWSER} 连接中断，请重新检查登录。'}
        if code:
            detail = ' '.join(tail)[-380:] or f'{script} 退出，代码 {code}'
            raise RequestError(detail)
        return stop_line

    # ------------------------------------------------------ Incremental JD batches
    def collect_run(self, current):
        """Manual collection stops after one group and never calls a model on its own."""
        plan = current['manual']
        if plan['stage'] == 'collect' or (jd_batches.more_groups(current) and current['search'].get('advance')):
            self.collect_titles(current)
        before = len(current['candidates'])
        self.reuse_details(current)
        self.sync_candidates(current, persist=True)
        if len(current['candidates']) == before and current['counts']['remaining']:
            self.fetch_group(current, self.group_size())
        self.checkpoint()
        with self.lock:
            if current.get('search'):
                current['search']['advance'] = True
            current['phase'] = 'review'
            self.add_log(current, f"{len(current['candidates'])} 条岗位通过筛选，可自行选择或继续补采。")

    def group_size(self):
        return max(1, min(20, int(self.config.get('pace', {}).get('jd_batch_size', 10))))

    def collect_titles(self, current):
        """Screen a partial checkpoint before requesting any additional list pages."""
        self.checkpoint()
        plan = jd_batches.plan(current)
        directory = DATA / current['id']
        with self.lock:
            current['phase'] = 'collecting'
            plan['stage'] = 'collect'
            groups = self.sync_search(current)
            search = current['search']
            before = search['done']
        args = self.collect_args(current, plan['cities'], plan['queries'], plan['filters'])
        # A pause partway through a slice, or an explicitly imported list, is
        # already useful. Don't make the user wait for more search results.
        if before == search['screened'] and before < len(groups):
            self.add_log(current, f"已采集 {before}/{len(groups)} 组，本批最多搜索 {min(len(groups)-before, search['batchSize'])} 组。")
            try:
                self.forward_script(current, 'collect.py', *args)
            finally:
                with self.lock:
                    search_progress.sync(current, directory, groups)
                    current['counts']['pool'] = len(read_lines(directory / 'pool.jsonl'))
            if search['done'] <= before:
                raise Paused('本批没有新的搜索进度，已暂停。请检查浏览器和搜索条件。')
        self.checkpoint()
        self.forward_script(current, 'filter.py', 'titles', '--incremental')
        with self.lock:
            search.update(screened=search['done'], advance=False)
            current['reused'] = False
            plan['stage'] = 'select'
            self.add_log(current, f"已完成 {search['done']}/{len(groups)} 组搜索，开始处理本批岗位。")
        self.checkpoint()

    def reuse_details(self, current):
        if current.get('reused'):
            return
        self.checkpoint()
        added = jd_sources.reuse(DATA / current['id'], self.config)
        current['reused'] = True
        if added['list'] or added['cache']:
            self.add_log(current, f"复用列表详情 {added['list']} 条，近期缓存 {added['cache']} 条。")

    def eligible_jobs(self, current):
        """Candidates already passed the filters. Only contact exclusions and attempts remain."""
        sent = common.all_sent_hrefs(self.config)
        contacted = common.ledger_companies(self.config) | set(self.config.get('exclude_companies', []))
        return [job for job in current['candidates'] if not self.processed(job)
                and common.norm_href(job['href']) not in sent and job['company'] not in contacted]

    def sync_candidates(self, current, persist=False):
        """Read the durable JD checkpoint, even if the browser stopped before the group finished."""
        directory = DATA / current['id']
        if not (directory / 'cands.json').is_file():
            return
        retained = {row['href'] for row in current['candidates']}
        reviewed, drops, _, _, _ = jd_filter.shortlist(directory, self.config, retained=retained)
        details = common.read_jsonl(directory / 'details.jsonl')
        counts = dict(cache=sum(r.get('source') == 'cache' for r in details),
                      list=sum(r.get('source') == 'list' for r in details),
                      missed=len(read_lines(directory / 'jd_misses.jsonl')),
                      remaining=fetch_jd.remaining(directory, self.config, reviewed), details=len(details))
        if persist:
            jd_batches.atomic_json(directory / 'reviewed.json', reviewed)
            jd_batches.atomic_json(directory / 'drops_jds.json', drops)
        with self.lock:
            if current.get('auto'):
                self.merge_reviewed(current, reviewed)
            else:
                old = {row['href']: row for row in current['candidates']}
                current['candidates'] = [old.get(row['href'], row) for row in self.prepare_review(reviewed)]
            current['counts'].update(counts, candidates=len(current['candidates']),
                                     eligible=len(self.eligible_jobs(current)))

    def fetch_group(self, current, limit):
        self.checkpoint()
        with self.lock:
            current['phase'] = 'collecting'
        immediate = preferences.immediate_auto(current)
        extra = ('--stop-on-match',) if immediate else ()
        note = '读到符合条件的岗位就转入投递。' if immediate else '已有详情不会重复打开。'
        self.add_log(current, f'本批最多新增读取 {limit} 份 JD，{note}')
        try:
            self.forward_script(current, 'fetch_jd.py', '--limit', str(limit),
                                '--stop-file', str(self.stop_file(current)), *extra)
        finally:
            self.sync_candidates(current, persist=True)
        self.checkpoint()

    def mark_paused(self, current, message, *, error=False):
        with self.lock:
            current['phase'] = 'error' if error else 'paused'
            monitor.stop(current)
            if error:
                current['error'] = message
            jd_batches.plan(current)['reason'] = message
            current['pauseReason'] = message
            self.add_log(current, message)
            if jd_batches.can_checkpoint(current):
                try:
                    self.read_progress(current)
                    current['counts']['eligible'] = len(self.eligible_jobs(current))
                    jd_batches.save_pause(DATA, current, self.resume, ai_config.public_config(self.config))
                except (OSError, ValueError):
                    self.add_log(current, '暂停状态暂未写入磁盘，请保持工作台运行。')

    def fetch_more(self, _payload):
        self.require_live()
        current = self.active_run
        if not current or not jd_batches.controls(current)['canFetchMore']:
            raise RequestError('当前没有可以补采的手动批次。', 409)
        self.ensure_login()
        self.approval = None
        self.clear_pause(current)
        current.update(phase='collecting', error='')
        self.background(current, self.collect_run)

    def ensure_login(self):
        self.check_login({})
        if not self.session['connected']:
            raise RequestError(self.session['detail'], 409)

    def review_existing(self, _payload):
        """Irreversibly leave automatic delivery for this batch. No BOSS access or send queue."""
        self.require_live()
        current = self.active_run
        if not current or not jd_batches.controls(current)['canReviewExisting']:
            raise RequestError('请在采集暂停且有可审核岗位时使用。', 409)
        self.sync_candidates(current, persist=True)
        self.read_progress(current)
        jobs = self.eligible_jobs(current)
        if not jobs:
            raise RequestError('已有详情中没有通过初筛及去重的岗位。')
        if not self.resume['text'].strip():
            raise RequestError('请先保存简历。')
        use_ai = ai_config.public_config(self.config)['enabled']
        if use_ai:
            resume_service.context(self.resume)
        current['runLimit'] = jd_batches.plan(current).get('settings', {}).get(
            'max_send', current.get('runLimit', self.config['send']['max_per_run']))
        limit = self.remaining_cap(current)
        if not limit:
            raise RequestError('本轮投递上限已达到。', 409)
        self.approval = None
        # Keep the site challenge visible. Offline drafting never clears a verification gate.
        jd_batches.forget_pause(DATA)
        self.pause_requested = False
        current.pop('manual', None)
        current.pop('auto', None)
        finished = [job for job in current['candidates'] if self.processed(job)]
        current.update(local_review=True, phase='review', error='', candidates=jobs + finished, pauseReason='')
        current['counts']['eligible'] = len(jobs)
        pending = []
        for job in jobs:
            if job.get('status') == '待发送':
                job['status'] = '待选择'
            if not job.get('is_ai'):
                job['status'] = '待选择'
                if use_ai:
                    job['greeting'] = ''
                    pending.append(job)
        self.add_log(current, f'已结束采集并取消自动发送，仅审核本地 {len(jobs)} 个岗位。')
        if pending:
            count = max(0, limit - sum(bool(j.get('is_ai')) for j in jobs))
            if count:
                current['phase'] = 'generating'
                self.background(current, self.generate_run, pending[:count], False)

    def end_run(self, _payload):
        self.require_idle()
        current = self.active_run
        if not current or not jd_batches.controls(current)['canEnd']:
            raise RequestError('仅可结束已暂停的批次。', 409)
        self.approval = None
        self.pause_requested = False
        jd_batches.forget_pause(DATA)
        current.update(phase='ended', error='')
        monitor.stop(current)
        for job in current['candidates']:
            if job.get('status') in ('待筛选', '待发送'):
                job['status'] = '已结束，未发送'
        self.add_log(current, '本次任务已结束，保留已采集的数据和历史记录。')
        self.record_outcome(current)

    def preview(self, payload):
        self.require_idle()
        self.approval = None
        current = self.active_run
        incoming = payload.get('items')
        if not current or not isinstance(incoming, list) or not incoming:
            raise RequestError('请勾选至少一个岗位。')
        if current.get('auto') or current['phase'] not in ('review', 'done'):
            raise RequestError('请在手动审核批次中预览。', 409)
        live = current['mode'] == 'live'
        image_digest = self.image_choice(payload)
        if live and not self.resume.get('text'):
            raise RequestError('请先保存简历。')
        require_ai = live and ai_config.public_config(self.config)['enabled']
        if len(incoming) > self.remaining_cap(current):
            raise RequestError(f"本轮还可确认 {self.remaining_cap(current)} 个岗位。")
        candidates = {row['href']: row for row in current['candidates']}
        items = []
        seen = set()
        limits = self.config['greeting']
        for row in incoming:
            href = row.get('href') if isinstance(row, dict) else None
            if not isinstance(href, str) or href not in candidates or href in seen:
                raise RequestError('岗位不在当前批次内，或已重复选择。')
            job = candidates[href]
            if self.processed(job):
                raise RequestError('该岗位已处理或结果待核验，请取消勾选。')
            if require_ai and (not job.get('is_ai') or job.get('ai_error') or not job.get('greeting')):
                raise RequestError('请先为所选岗位生成有效的 AI 招呼语，或取消勾选。')
            greeting = row.get('greeting')
            if not isinstance(greeting, str) or not greeting.strip() or len(greeting.strip()) > limits['max_chars']:
                raise RequestError(f"{job['company']} 的招呼语需为 1–{limits['max_chars']} 字。")
            if any(word in greeting for word in limits['banned_phrases']):
                raise RequestError(f"{job['company']} 的招呼语包含候选人档案要求避免的表述。")
            item = {key: job[key] for key in ('href', 'company', 'title', 'loc')}
            item.update(guard=job['company'].rstrip('.…').strip(), greeting=greeting.strip(),
                        is_ai=bool(job.get('is_ai')))
            if image_digest:
                item['image_sha256'] = image_digest
            items.append(item)
            seen.add(href)

        digest = None
        if current['mode'] == 'live':
            path = DATA / current['id'] / 'greet.json'
            pending = path.with_suffix('.tmp')
            pending.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(pending, path)
            try:
                self.validate_preview(current, len(items))
            except (RequestError, subprocess.SubprocessError):
                path.unlink(missing_ok=True)
                raise
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            items = json.loads(path.read_text(encoding='utf-8'))
        token = secrets.token_urlsafe(32)
        self.approval = {'token': token, 'run': current['id'], 'digest': digest, 'items': items,
                         'imageDigest': image_digest}
        return {'token': token, 'items': items, 'count': len(items), 'imageDigest': image_digest}

    def validate_preview(self, current, count):
        for script, args in (('check_greetings.py', ()), ('send_batch.py', ('--limit', str(count)))):
            result = subprocess.run(script_command(script, '--run', current['id'], *args), cwd=ROOT,
                                    text=True, encoding='utf-8', errors='replace', capture_output=True, timeout=15)
            if result.returncode:
                errors = [line for line in result.stdout.splitlines() if line.startswith('ERROR ')]
                raise RequestError(' '.join(errors) or '文案预检失败，请查看岗位和文案。')
            if script == 'send_batch.py' and f'DRY RUN — {count} to send' not in result.stdout:
                raise RequestError('预览数量有变化，请重新选择岗位。', 409)

    def send(self, payload):
        self.require_idle()
        current = self.active_run
        approval = self.approval
        token = payload.get('token')
        if (not isinstance(token, str) or not current or not approval or current['id'] != approval['run'] or
                not secrets.compare_digest(token, approval['token'])):
            raise RequestError('请先预览当前岗位和文案，再确认发送。', 409)
        if self.image_choice(payload) != approval.get('imageDigest'):
            raise RequestError('图片选择与预览不一致，请重新预览。', 409)
        if current['mode'] == 'live':
            path = DATA / current['id'] / 'greet.json'
            if hashlib.sha256(path.read_bytes()).hexdigest() != approval['digest']:
                self.approval = None
                raise RequestError('文案已改动，请重新预览确认。', 409)
            self.check_login({})
            if not self.session['connected']:
                raise RequestError(self.session['detail'], 409)
        self.approval = None
        # A failed manual send must never be resumable as a collection command.
        # Restore the search plan only after reconciling the whole approved batch.
        manual = current.pop('manual', None)
        if manual and current.get('search'):
            approval['manual'] = manual
        current['phase'] = 'sending'
        current['error'] = ''
        selected = {common.norm_href(row['href']): row for row in approval['items']}
        for job in current['candidates']:
            item = selected.get(common.norm_href(job['href']))
            if item:
                job.update(status='待发送', greeting=item['greeting'])
        self.add_log(current, f'已确认 {len(selected)} 条' + ('模拟招呼语。' if current['mode'] == 'demo' else '招呼语。'))
        self.background(current, self.send_run, approval)

    def send_run(self, current, approval):
        if current['mode'] == 'live':
            stop_reason = self.forward_script(current, 'send_batch.py', '--limit', str(len(approval['items'])),
                                              '--send', *preferences.gap_args(current))
            with self.lock:
                self.read_progress(current)
                if stop_reason:
                    for row in current['candidates']:
                        if row['status'] == '待发送':
                            row['status'] = '尚未处理'
                    reason = self.send_stop_reason(current, stop_reason)
                    raise RequestError(reason or '发送提前停止。请查看逐条结果和运行记录。')
        else:
            selected = {row['href'] for row in approval['items']}
            for row in current['candidates']:
                if row['href'] in selected:
                    with self.lock:
                        monitor.mark(current, 'demo', row)
                    time.sleep(0.45)
                    with self.lock:
                        row['status'] = '演示完成'
                        self.add_log(current, f"{row['company']} · 模拟发送完成")
        with self.lock:
            more = jd_batches.more_groups(current) or current['counts'].get('remaining', 0) > 0
            if approval.get('manual') and more and self.remaining_cap(current):
                current.update(phase='review', manual=approval['manual'])
            else:
                current['phase'] = 'done'
            self.add_log(current, '模拟批次已结束。' if current['mode'] == 'demo' else '发送批次已结束，请查看逐条结果。')

    def record_outcome(self, current):
        if current['mode'] != 'live':
            return
        with self.lock:
            try:
                self.read_progress(current)
                self.history.record(current)
            except (OSError, ValueError):
                self.add_log(current, '记录投递详情失败，请检查本地目录。请勿重复发送。')
            if current['phase'] != 'done':
                return
            statuses = [job.get('status') for job in current['candidates']]
            summary = (f"投递批次已结束。确认发送 {statuses.count('已发送')} 条，"
                       f"待核验 {statuses.count('结果待核验')} 条，已有消息 {statuses.count('会话中已有全文')} 条。")
        try:
            if ai_config.public_config(self.config)['webhook_enabled']:
                if not notifier.notify_summary(self.config, summary):
                    self.add_log(current, '企业微信通知失败，投递结果不受影响。')
        except (ValueError, OSError):
            self.add_log(current, '企业微信通知失败，请检查配置。')


    # ------------------------------------------------------------------ automatic run

    def auto_start(self, payload):
        self.require_idle()
        if payload.get('authorized') is not True:
            raise RequestError('请先勾选授权自动发送。')
        demo = payload.get('demo') is True
        if not demo and not self.session['connected']:
            raise RequestError(f'请先检查 {BROWSER} 登录状态。', 409)
        if demo != self.in_demo():
            raise RequestError('演示与真实模式已切换，请刷新工作台后重试。', 409)
        image_digest = self.image_choice(payload)
        resume = (self.demo_resume if demo else self.resume)['text']
        if not resume.strip():
            raise RequestError('请先提供简历。')
        choices = self.run_settings(payload, 'auto')
        filters = preferences.filters_for_run(choices)
        settings = {'max_send': choices['maxSend']}
        use_ai = not demo and ai_config.public_config(self.config)['enabled']
        if use_ai:
            resume_service.context(self.resume)
        if demo and payload.get('reuseRun') is not None:
            raise RequestError('演示模式不读取真实采集记录。')
        current = self.new_run('demo', 'collecting') if demo else self.begin_collection(choices, payload)
        current['settings'] = choices
        current['auto'] = {'settings': settings, 'stage': 'collect', 'reason': '',
                           'imageDigest': image_digest, 'batch': 0,
                           'cities': choices['cities'], 'queries': choices['queries'],
                           'resume': resume, 'use_ai': use_ai, 'filters': filters}
        self.add_log(current, f"自动投递开始，将按筛选条件连续处理，最多 {settings['max_send']} 个岗位。")
        self.start_auto(current)

    def start_auto(self, current):
        self.clear_pause(current)
        monitor.start(current)

        def worker():
            keep_awake(True)
            try:
                pool_factory = None
                if current['mode'] == 'live' and common.BACKEND == 'cdp':
                    from .jd_reader import ReaderPool
                    pool_factory = ReaderPool
                self.auto_run(current, pool_factory=pool_factory)
            except Paused as pause:
                self.mark_paused(current, str(pause))
                notify('投递工作台已暂停', str(pause))
            except (OSError, ValueError, RequestError, subprocess.SubprocessError, greeting_llm.LLMError) as error:
                self.mark_paused(current, str(error), error=True)
                notify('投递工作台出错', str(error)[:120])
            except Exception as error:
                # Do not leave a failed scheduler marked as running. Never log an
                # exception payload that could contain a URL, resume or API key.
                self.mark_paused(current, f'任务异常停止（{type(error).__name__}），已保留进度。', error=True)
            finally:
                with self.lock:
                    monitor.stop(current)
                keep_awake(False)
                self.record_outcome(current)

        threading.Thread(target=worker, name=current['id'], daemon=False).start()

    def clear_pause(self, current):
        jd_batches.forget_pause(DATA)
        self.pause_requested = False
        current['pauseReason'] = ''
        current['blocked'] = False
        current.pop('pauseKind', None)
        stop = self.stop_file(current)
        if stop and stop.exists():
            stop.unlink()

    def stop_file(self, current):
        return None if current['mode'] == 'demo' else DATA / current['id'] / '.pause'

    def auto_pause(self, _payload):
        current = self.active_run
        if not current or not jd_batches.controls(current)['canPause']:
            raise RequestError('当前没有可暂停的任务。', 409)
        self.pause_requested = True
        stop = self.stop_file(current)
        if stop:
            stop.parent.mkdir(parents=True, exist_ok=True)
            stop.write_text('pause', encoding='utf-8')
        # Collection and JD workers honor the stop file. Finish a local filter write
        # before pausing so that previously accepted titles remain recoverable.
        self.add_log(current, '已请求暂停，当前这一条处理完就停。' if current['phase'] == 'sending' else '正在暂停…')

    def auto_resume(self, payload):
        current = self.active_run
        if not current or not jd_batches.controls(current)['canResume']:
            raise RequestError('当前没有可以继续的任务。', 409)
        if current['mode'] == 'live':
            self.ensure_login()
        if current.get('manual'):
            self.clear_pause(current)
            current.update(phase='collecting', error='')
            current['manual']['reason'] = ''
            self.background(current, self.collect_run)
            return
        auto = current['auto']
        if current['mode'] == 'live':
            if payload.get('authorized') is not True:
                raise RequestError('未收到本轮继续投递的请求，请刷新工作台后重试。', 409)
            digest = self.image_choice(payload)
            if digest != auto.get('imageDigest'):
                # Only newly prepared groups can add an explicitly confirmed attachment.
                # Never change an approved image or rewrite a sealed send queue.
                if (not digest or auto.get('imageDigest') or payload.get('attachRemaining') is not True
                        or payload.get('runId') != current['id'] or auto['stage'] not in ('collect', 'select')
                        or auto.get('items') or auto.get('digest')):
                    raise RequestError('图片与本轮授权不一致，请核对后继续。', 409)
                auto['imageDigest'] = digest
                self.add_log(current, '后续新投递将在文字确认后附上图片简历，已处理岗位不补发。')
        current['phase'] = 'collecting' if current['auto']['stage'] == 'collect' else (
            'selecting' if current['auto']['stage'] == 'select' else 'sending')
        current['error'] = ''
        current['auto']['reason'] = ''
        self.add_log(current, '继续自动投递。')
        self.start_auto(current)

    def checkpoint(self):
        if self.pause_requested:
            raise Paused('已暂停。点「继续」从断点接着跑。')

    def auto_run(self, current, *, pool_factory=None):
        """Alternate review and delivery. Every group consumes the same run-wide authorization."""
        auto = current['auto']
        concurrent = pool_factory is not None and current['mode'] == 'live'
        if not concurrent and auto['stage'] == 'collect':
            if current['mode'] == 'live':
                self.collect_titles(current)
            with self.lock:
                current['phase'] = 'selecting'
                auto['stage'] = 'select'
        if concurrent:
            from .pipeline import Pipeline
            if auto['stage'] in ('collect', 'select', 'send'):
                Pipeline(self, current, DATA / current['id'], pool_factory).run()
        else:
            while auto['stage'] in ('select', 'send'):
                self.checkpoint()
                if auto['stage'] == 'send':
                    self.auto_send(current)
                    continue
                if not self.auto_fill(current):
                    break
                with self.lock:
                    auto['stage'] = 'send'
                    current['phase'] = 'sending'
        self.checkpoint()
        with self.lock:
            for job in current['candidates']:
                if job.get('status') == '待筛选':
                    job['status'] = '本次已选满，未审核'
            current['phase'] = auto['stage'] = 'done'
            self.add_log(current, '自动投递结束，请查看各岗位的发送结果。' if current['mode'] == 'live'
                         else '演示自动投递完成。')
        if current['mode'] == 'live':
            notify('自动投递完成', '本轮已结束，打开工作台查看逐条结果。')

    def merge_reviewed(self, current, reviewed):
        """Keep shortlist order and previously prepared or processed rows."""
        old = {job['href']: job for job in current['candidates']}
        auto = current['auto']
        fresh = prepare_candidates([row for row in reviewed if row['href'] not in old],
                                   auto['resume'], self.config, use_ai=auto['use_ai'])
        for job in fresh:
            job['status'] = '待筛选'
            old[job['href']] = job
        merged = [old.pop(row['href']) for row in reviewed if row['href'] in old]
        # Account for historical attempts, but never queue a job removed by shortlist().
        merged.extend(job for job in old.values() if self.processed(job))
        with self.lock:
            current['candidates'] = merged
            current['counts']['candidates'] = len(merged)

    def auto_fill(self, current):
        """Prepare the next send group. Never fetch more when reviewed jobs are ready."""
        if not jd_batches.capacity(current):
            return False
        if current['mode'] != 'live':
            reviewed = deepcopy(DEMO_JOBS)
            current['counts'].update(pool=len(reviewed), details=len(reviewed), remaining=0)
            self.merge_reviewed(current, reviewed)
        else:
            self.reuse_details(current)
            self.sync_candidates(current, persist=True)
        while True:
            self.checkpoint()
            with self.lock:
                current['phase'] = 'selecting'
                monitor.mark(current, 'rules')
            capacity = jd_batches.capacity(current)
            if not capacity:
                return False
            remaining = current['counts'].get('remaining', 0)
            more = jd_batches.more_groups(current)
            picked = self.auto_pick(current)
            self.checkpoint()
            if picked:
                self.finish_pick(current, picked)
                if more:
                    current['search']['advance'] = True
                return True
            # Interleave list slices with JD batches. A ready candidate always
            # takes priority; once all searches finish, drain the remaining JDs.
            if more and (not remaining or current['search'].get('advance')):
                self.collect_titles(current)
                self.reuse_details(current)
                self.sync_candidates(current, persist=True)
                continue
            if not remaining:
                if not jd_batches.used_slots(current):
                    self.add_log(current, '本轮没有符合条件的岗位，未发送消息。')
                return False
            self.fetch_group(current, min(self.group_size(), capacity, remaining))
            if more:
                current['search']['advance'] = True
            if current['counts']['remaining'] >= remaining:
                raise Paused('本批没有可确认的采集进展，已停止补采。请检查页面或使用已有岗位审核。')

    def auto_pick(self, current):
        """Draft one batch of filtered jobs within the remaining run limit."""
        auto = current['auto']
        live = current['mode'] == 'live'
        sent = common.all_sent_hrefs(self.config) if live else set()
        contacted = (common.ledger_companies(self.config) if live else set()) | set(self.config.get('exclude_companies', []))
        # Send the first ready greeting before calling the model for another job.
        size = 1 if preferences.immediate_auto(current) else self.group_size()
        budget = min(size, jd_batches.capacity(current))
        picked = [job for job in current['candidates'] if job.get('status') == '待发送'][:budget]
        if not budget:
            return []
        companies = {job['company'] for job in picked}
        companies.update(job['company'] for job in current['candidates'] if self.processed(job))
        use_llm = live and auto['use_ai']
        context = resume_service.context(self.resume) if use_llm else ''
        if not use_llm and not auto.get('warned_no_llm'):
            auto['warned_no_llm'] = True
            self.add_log(current, '演示仅使用本地模板。' if not live else 'AI 已关闭，使用本地模板写招呼语。')
        for job in current['candidates']:
            company = job['company']
            if job['status'] != '待筛选':
                continue
            if len(picked) >= budget:
                break
            self.checkpoint()
            if common.norm_href(job['href']) in sent or company in contacted:
                job['status'] = '以前联系过'
                continue
            if company in companies and self.config.get('one_job_per_company_per_round', True):
                job['status'] = '同公司已选其他岗位'
                continue
            if use_llm:
                with self.lock:
                    monitor.mark(current, 'writing', job)
                try:
                    if not self.write_job(job, context):
                        self.add_log(current, f"跳过 {company}：{job['ai_error']}")
                        continue
                except (greeting_llm.LLMError, ValueError, OSError) as error:
                    with self.lock:
                        job.update(greeting='', is_ai=False, ai_error=str(error))
                    raise Paused(f'AI 招呼语生成已暂停，没有改发模板。{error} 检查配置后可继续。') from error
            elif not job.get('greeting') or len(job['greeting']) > self.config['greeting']['max_chars']:
                job['status'] = '模板文案为空或过长'
                continue
            with self.lock:
                job['status'] = '待发送'
                picked.append(job)
                companies.add(company)
                self.add_log(current, f"已选 {company} · {job['title']}")
        return picked

    def finish_pick(self, current, picked):
        self.checkpoint()
        auto = current['auto']
        live = current['mode'] == 'live'
        if len(picked) > jd_batches.capacity(current):
            raise RequestError('本批岗位数超过剩余授权上限。')
        if not picked:
            raise RequestError('没有可发送的岗位。请核对筛选条件、已联系记录和文案。')
        items = [{key: job[key] for key in ('title', 'company', 'loc', 'href')} |
                 {'guard': job['company'].rstrip('.…').strip(), 'greeting': job['greeting'],
                  'is_ai': bool(job.get('is_ai'))} for job in picked]
        if auto.get('imageDigest'):
            digest = self.image_choice(auto)
            for item in items:
                item['image_sha256'] = digest
        auto['items'] = items
        if live:
            path = DATA / current['id'] / 'greet.json'
            jd_batches.atomic_json(path, items)
            self.forward_script(current, 'check_greetings.py')
            auto['digest'] = hashlib.sha256(path.read_bytes()).hexdigest()
        auto['batch'] = auto.get('batch', 0) + 1
        self.add_log(current, f"第 {auto['batch']} 批已选 {len(items)} 个岗位，按本轮授权发送。")

    def auto_send(self, current):
        """Send one sealed group, then return to review with the cumulative outcomes intact."""
        auto = current['auto']
        live = current['mode'] == 'live'
        if live:
            path = DATA / current['id'] / 'greet.json'
            if hashlib.sha256(path.read_bytes()).hexdigest() != auto['digest']:
                raise RequestError('待发文案已变更，请重新发起投递。', 409)
            if auto.get('imageDigest'):
                self.image_choice(auto)
            with self.lock:
                self.read_progress(current)
        urls = {row['href'] for row in auto['items']}
        jobs = [j for j in current['candidates'] if j['href'] in urls and not self.processed(j)]
        if len(jobs) > jd_batches.capacity(current):
            raise RequestError('本批任务超过剩余授权，已停止。')
        stop_line = ''
        if live and jobs:
            self.checkpoint()
            try:
                stop_line = self.forward_script(current, 'send_batch.py', '--limit', str(len(jobs)),
                                                '--send', '--stop-file', str(self.stop_file(current)),
                                                *preferences.gap_args(current)) or ''
            finally:
                # Include a partially committed group even when the worker reports a pause or error.
                with self.lock:
                    self.read_progress(current)
                    try:
                        current['counts']['eligible'] = len(self.eligible_jobs(current))
                        self.history.record(current)
                    except (OSError, ValueError):
                        self.add_log(current, '统计暂未更新，请按本地发送记录核对，勿重复投递。')
        elif not live:
            for job in jobs:
                self.checkpoint()
                with self.lock:
                    monitor.mark(current, 'demo', job)
                time.sleep(0.6)
                with self.lock:
                    job['status'] = '演示完成'
                    self.add_log(current, f"{job['company']} · 模拟发送完成")
        reason = self.send_stop_reason(current, stop_line)
        if reason:
            raise Paused(reason)
        if 'USER_PAUSE' in stop_line or self.pause_requested:
            raise Paused('已暂停，已处理岗位不会重复发送。')
        if stop_line:
            raise Paused('发送中途停止，请核对本批结果再继续。' + stop_line[:160])
        if any(not self.processed(j) for j in jobs):
            raise Paused('部分岗位未取得处理记录，请核对会话和台账，已停止后续批次。')
        with self.lock:
            auto['stage'] = 'select'
            auto.pop('items', None)
            auto.pop('digest', None)
            current['phase'] = 'selecting'
            self.add_log(current, f"第 {auto.get('batch', 1)} 批完成，累计处理 {jd_batches.used_slots(current)} 个岗位。")


class WebHandler(BaseHTTPRequestHandler):
    def send_content(self, status, mime, body):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            # A tab can close during a state poll or an analysis export.
            return

    def send_json(self, value, status=200):
        self.send_content(status, 'application/json; charset=utf-8', json.dumps(value, ensure_ascii=False).encode('utf-8'))

    def valid_host(self):
        if self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}':
            return True
        self.send_json({'error': '请从工作台的本地地址访问。'}, 421)
        return False

    def do_GET(self):
        if not self.valid_host():
            return
        if self.path in ('/api/state', '/api/ai/config'):
            try:
                if self.path == '/api/state':
                    return self.send_json(self.server.app.state())
                return self.send_json(ai_config.public_config(self.server.app.config))
            except ValueError as error:
                return self.send_json({'error': str(error)[:300]}, 400)
        if self.path == '/api/health':
            return self.send_json({'workbench': True, 'version': WORKBENCH_VERSION})
        urls = {'/': ('index.html', 'text/html'), '/app.css': ('app.css', 'text/css'),
                '/app.js': ('app.js', 'text/javascript'),
                '/dashboard.js': ('dashboard.js', 'text/javascript'),
                '/analytics.js': ('analytics.js', 'text/javascript'),
                '/analytics.css': ('analytics.css', 'text/css')}
        if self.path not in urls:
            return self.send_json({'error': '页面不存在。'}, 404)
        filename, mime = urls[self.path]
        self.send_content(200, mime + '; charset=utf-8', (ASSETS / filename).read_bytes())

    def do_POST(self):
        if not self.valid_host():
            return
        app = self.server.app
        if not secrets.compare_digest(self.headers.get('X-Workbench-Token', ''), app.csrf):
            return self.send_json({'error': '工作台页面已失效，请刷新后再试。'}, 403)
        if self.headers.get_content_type() != 'application/json':
            return self.send_json({'error': '请求格式无效。'}, 415)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= BODY_LIMIT:
                raise RequestError('请求为空或文件过大。', 413)
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise RequestError('请求格式无效。')
            if self.path == '/api/analytics':
                from . import analytics
                return self.send_json(analytics.query(app, payload))
            actions = {'/api/open-boss': app.open_boss, '/api/check-login': app.check_login,
                       '/api/settings': app.save_settings,
                       '/api/leave-demo': app.leave_demo, '/api/ai/config': app.save_ai,
                       '/api/ai/test': app.test_ai, '/api/ai/generate': app.try_greeting,
                       '/api/ai/generate-batch': app.generate_batch, '/api/resume/parse': app.parse_resume,
                       '/api/resume/profile': app.edit_profile, '/api/resume/delete': app.delete_resume,
                       '/api/resume/image': app.save_image, '/api/resume/image/delete': app.delete_image,
                       '/api/resume/image/generate': app.generate_image, '/api/resume/image/preview': app.preview_image,
                       '/api/reply-status': app.mark_reply, '/api/reply-scan': app.scan_reply,
                       '/api/resume': app.save_resume, '/api/collect': app.collect, '/api/demo': app.demo,
                       '/api/review-existing': app.review_existing, '/api/end-run': app.end_run,
                       '/api/fetch-more': app.fetch_more,
                       '/api/preview': app.preview, '/api/send': app.send,
                       '/api/auto-start': app.auto_start, '/api/auto-pause': app.auto_pause,
                       '/api/auto-resume': app.auto_resume, '/api/refresh-filters': app.refresh_filters}
            if self.path not in actions:
                raise RequestError('操作不存在。', 404)
            # Serialize commands, but keep polling /state responsive during network calls.
            with app.commands:
                if self.path in ('/api/ai/config', '/api/resume', '/api/resume/parse', '/api/resume/profile', '/api/resume/delete',
                                 '/api/demo', '/api/collect', '/api/auto-start'):
                    with app.lock:
                        app.require_idle()
                        if app.active_run and jd_batches.can_checkpoint(app.active_run):
                            raise RequestError('请先继续或结束暂停中的任务，再更换简历、模型或启动新任务。', 409)
                bound = self.path in ('/api/review-existing', '/api/end-run', '/api/fetch-more',
                                      '/api/auto-pause', '/api/auto-resume')
                if (bound or 'runId' in payload) and (not payload.get('runId') or
                        payload['runId'] != (app.active_run or {}).get('id')):
                    raise RequestError('批次已切换，请刷新工作台。', 409)
                if self.path in ('/api/resume/parse', '/api/ai/test', '/api/ai/generate', '/api/reply-scan'):
                    result = actions[self.path](payload)
                else:
                    with app.lock:
                        result = actions[self.path](payload)
            self.send_json(result or {'ok': True})
        except RequestError as error:
            self.send_json({'error': str(error)}, error.status)
        except (ValueError, OSError, subprocess.SubprocessError, greeting_llm.LLMError) as error:
            self.send_json({'error': str(error)[:500] or '操作未完成，请重试。'}, 400)

    def log_message(self, *args):
        pass


def open_dashboard(url):
    if sys.platform != 'darwin':
        import webbrowser
        if not webbrowser.open(url):
            print(f'请用浏览器打开 {url}', flush=True)
        return
    for browser in ('Google Chrome', 'Microsoft Edge', 'Firefox'):
        try:
            result = subprocess.run(['/usr/bin/open', '-a', browser, url], capture_output=True, timeout=12)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return
    print(f'请用 Chrome、Edge 或 Firefox 打开 {url}，Safari 用于 BOSS 直聘。', flush=True)


class WorkbenchServer(ThreadingHTTPServer):
    # Windows 的 SO_REUSEADDR 允许两个进程绑同一端口，旧工作台会继续抢答请求，所以在 Windows 上关掉。
    allow_reuse_address = os.name != 'nt'


def running_version(port):
    """Distinguish an existing dashboard from an unrelated listener before offering to open it."""
    connection = HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        connection.request('GET', '/api/health')
        health = json.loads(connection.getresponse().read(1024))
        if isinstance(health, dict) and health.get('workbench') is True:
            return health.get('version', 1)
    except (OSError, ValueError, HTTPException):
        pass
    finally:
        connection.close()
    return None


def main():
    parser = argparse.ArgumentParser(description='启动本地 BOSS 投递工作台')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args()
    ports = (8765, 8766, 8767) if args.open and args.port == 8765 else (args.port,)
    if args.open:
        for port in ports:
            if running_version(port) == WORKBENCH_VERSION:
                open_dashboard(f'http://127.0.0.1:{port}/')
                return
    for port in ports:
        try:
            server = WorkbenchServer(('127.0.0.1', port), WebHandler)
            break
        except OSError as error:
            if port == ports[-1]:
                parser.exit(2, f'无法启动本地端口 {port}（{error}）。可用 --port 换一个。\n')
            print(f'端口 {port} 仍有旧工作台或其他服务，尝试使用备用端口。请勿同时运行两个投递任务。', flush=True)
    with server:
        server.app = Workbench()
        url = f'http://127.0.0.1:{server.server_port}/'
        print(f'投递工作台，{url}。请保持此终端打开。', flush=True)
        if args.open:
            threading.Timer(0.4, open_dashboard, args=(url,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print('\n工作台正在关闭。')


if __name__ == '__main__':
    main()
