"""One coordinator assigns JD slots, publishes drafts and feeds one contact lane.

The reader and model workers only return values. The existing send process is
the sole owner of the sealed greeting file's consumption and durable receipts.
Only a quiescent pool can advance to another search slice or publish a pause.
"""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
import json
import random
import threading
import time

from . import greeting_llm, jd_batches, monitor, resume_service, settings
from .jd_batches import Paused
from .jd_reader import ReadInterrupted
import common
import fetch_jd


@dataclass
class Task:
    lane: str
    index: int
    job: dict
    started: float


def _key(row):
    return common.norm_href(row['href'])


class Pipeline:
    def __init__(self, app, current, directory, pool_factory):
        self.app, self.current, self.directory = app, current, directory
        self.auto = current['auto']
        self.pool_factory = pool_factory
        self.settings = current.setdefault('settings', {})
        # Pre-pipeline checkpoints have no concurrency choices. Don't import
        # next-run search filters, AI preferences or limits into a resumed run.
        for name, high in (('jdConcurrency', 3), ('aiConcurrency', 3), ('queueLimit', 10)):
            value = self.settings.setdefault(name, settings.PIPELINE_DEFAULTS[name])
            if type(value) is not int or not 1 <= value <= high:
                raise Paused('并发设置无效，请检查本轮设置。')
        self.limit = self.settings['queueLimit']
        self.view = monitor.pipeline_state(self.settings['jdConcurrency'], self.settings['aiConcurrency'], self.limit)
        self.pool = None
        self.tasks = {}
        self.ready = deque()
        self.pending = []
        self.cancel = threading.Event()
        self.stop_path = app.stop_file(current)
        self.context = resume_service.context(app.resume) if self.auto['use_ai'] else ''
        self.next_send = 0
        self.visits = 0
        self.navigation_failures = 0
        self.errors = []
        self.totals = {'readers': [0, 0], 'sender': [0, 0]}
        pace = app.config.get('pace', {})
        self.interval = max(0, int(pace.get('rest_every', 0)))
        self.rest = max(0, pace.get('rest_seconds', 0)) * common.pace_factor(directory)
        self.since_rest = (fetch_jd._visits_since_rest(directory, self.interval)
                           if self.interval and self.rest else None)
        self.rest_until = None

    def stopped(self):
        return self.cancel.is_set() or self.app.pause_requested or self.stop_path.exists()

    def halt(self):
        self.cancel.set()
        # The sender is a subprocess. It checks this same stop file before
        # mutations and reconciles an already issued click without replaying it.
        self.stop_path.touch(exist_ok=True)

    def _checkpoint(self):
        if self.stopped():
            raise Paused('已暂停。')

    def _execute(self, task):
        try:
            self._checkpoint()
            if task.lane == 'readers':
                return self.pool.read(task.index, dict(task.job), self.stopped)
            if task.lane == 'writers':
                draft = dict(task.job)
                token = greeting_llm.request_checkpoint.set(self._checkpoint)
                try:
                    self.app.write_job(draft, self.context)
                finally:
                    greeting_llm.request_checkpoint.reset(token)
                return draft
            self._send(task.job)
        except Exception:
            # Signal siblings immediately, even while the coordinator is filtering.
            self.halt()
            raise

    def _send(self, job):
        # No other lane may seal a batch, write greet.json or access the chat tab.
        if not self._allowed(job):
            return
        self._checkpoint()
        self.app.finish_pick(self.current, [job])
        self._checkpoint()
        with self.app.lock:
            self.auto['stage'] = 'send'
            self.current['phase'] = 'sending'
        self.app.auto_send(self.current)

    def _allowed(self, job):
        """Check current receipts and ledger again at the hand-off to the sender."""
        contacted = common.ledger_companies(self.app.config)
        sent = common.all_sent_hrefs(self.app.config)
        exclusions = self.settings.get('excludeCompanies', []) + self.app.config.get('exclude_companies', [])
        with self.app.lock:
            if self.app.processed(job):
                return False
            if not any(j is job for j in self.current['candidates']):
                raise Paused('候选岗位已变化，已暂停以核对投递记录。')
            if _key(job) in sent or job['company'] in contacted or any(
                    name and name in job['company'] for name in exclusions):
                job['status'] = '以前联系过或已排除'
                return False
            if any(self.app.processed(j) and (_key(j) == _key(job) or self._same_company(j, job))
                   for j in self.current['candidates']):
                job['status'] = '本轮已处理'
                return False
            if self.auto['use_ai'] and (not job.get('is_ai') or job.get('ai_error')):
                raise Paused('待发送岗位缺少有效的 AI 招呼语，已停止发送。')
            if not self.app.remaining_cap(self.current):
                raise Paused('已达到本轮上限。')
        return True

    def _same_company(self, first, second):
        return self.app.config.get('one_job_per_company_per_round', True) and first['company'] == second['company']

    def _reserve(self):
        return [task.job for task in self.tasks.values() if not self.app.processed(task.job)] + list(self.ready)

    def _slots_left(self):
        with self.app.lock:
            return max(0, self.app.remaining_cap(self.current) - len(self._reserve()))

    def _has(self, lane):
        return any(t.lane == lane for t in self.tasks.values())

    def _publish(self):
        with self.app.lock:
            self.view.update(waitingSend=len(self.ready), reserved=len(self._reserve()),
                             waitingJD=max(0, len(self.pending) - sum(s is not None for s in self.view['readers'])),
                             waitingAI=len(self._unassigned()))
            if self._has('sender'):
                self.current['phase'] = 'sending'
                return
            self.current['phase'] = 'collecting' if self._has('readers') else 'selecting'
            if self.ready and time.monotonic() < self.next_send:
                self.current['phase'] = 'sending'
                monitor.mark(self.current, 'gap', self.ready[0], self.next_send - time.monotonic())
            elif self.tasks:
                task = next(iter(self.tasks.values()))
                monitor.mark(self.current, 'details' if task.lane == 'readers' else 'writing', task.job)

    def _submit(self, lane, index, job):
        if self.stopped():
            return
        task = Task(lane, index, job, time.monotonic())
        with self.app.lock:
            if lane == 'sender':
                self.view[lane] = monitor.slot(job)
                self.current['phase'] = 'sending'
            else:
                self.view[lane][index] = monitor.slot(job)
            self.tasks[self.executor.submit(self._execute, task)] = task

    def _sync(self, *, reload_cards=False):
        # The coordinator is the only writer to details.jsonl and the shortlist.
        if reload_cards:
            self.app.reuse_details(self.current)
            path = self.directory / 'cands.json'
            cards = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
            self.cards = {_key(card): card for card in cards}
        self.app.sync_candidates(self.current, persist=True)
        self.pending = [self.cards[href] for href, _ in fetch_jd.pending_jobs(
            self.directory, self.app.config, self.current['candidates'], list(self.cards.values()))]

    def _accept(self, task, row):
        if row is None:
            common.append_jsonl(self.directory / 'jd_misses.jsonl', [dict(href=_key(task.job), at=time.time())])
        else:
            if row.get('href') != _key(task.job) or not (row.get('closed') or (row.get('jd') or '').strip()):
                raise Paused('岗位详情与任务不符或内容不完整，已暂停。')
            common.append_jsonl(self.directory / 'details.jsonl', [row])
        with self.app.lock:
            self.view['filtering'] = monitor.slot(task.job)
        try:
            self._sync()
            passed = any(_key(job) == _key(task.job) for job in self.current['candidates'])
            outcome = '未读到详情' if row is None else ('通过筛选' if passed else '未通过筛选')
            with self.app.lock:
                self.view['lastFilter'] = dict(company=task.job['company'], result=outcome)
                self.app.add_log(self.current, f"{task.job['company']} · {task.job['title']} · {outcome}")
        finally:
            with self.app.lock:
                self.view['filtering'] = None

    def _unassigned(self):
        occupied = {_key(job) for job in self._reserve()}
        return [j for j in self.current['candidates'] if j['status'] in ('待筛选', '待发送')
                and _key(j) not in occupied and not self.app.processed(j)]

    def _enqueue(self, job):
        with self.app.lock:
            if not job.get('greeting') or len(job['greeting']) > self.app.config['greeting']['max_chars']:
                job['status'] = '文案为空或过长，已跳过'
                return
            job['status'] = '待发送'
            self.ready.append(job)

    def _draft(self):
        if self._queue_full() or not self._slots_left():
            return
        free = [i for i, slot in enumerate(self.view['writers']) if slot is None]
        jobs = self._unassigned()
        if not jobs or (self.auto['use_ai'] and not free and not jobs[0].get('is_ai')):
            return
        allowed = {_key(j) for j in self.app.eligible_jobs(self.current)}
        for job in jobs:
            if self.stopped() or not self._slots_left() or self._queue_full():
                break
            if _key(job) not in allowed or any(self._same_company(j, job) for j in self._reserve()):
                with self.app.lock:
                    job['status'] = '以前联系过或同公司已选其他岗位'
                continue
            if not self.auto['use_ai'] or (job.get('is_ai') and job.get('greeting') and not job.get('ai_error')):
                self._enqueue(job)
            elif free:
                self._submit('writers', free.pop(0), job)
            else:
                break

    def _queue_full(self):
        # A model call owns a queue position until it returns, even out of order.
        return len(self.ready) + sum(t.lane == 'writers' for t in self.tasks.values()) >= self.limit

    def _resting(self):
        if self.since_rest is None or self.since_rest < self.interval:
            return False
        if self._has('readers'):
            return True
        if self.rest_until is None:
            self.rest_until = time.monotonic() + self.rest
            self.app.add_log(self.current, f'按设置暂停分配 JD {self.rest:g} 秒。')
        if time.monotonic() < self.rest_until:
            return True
        self.since_rest, self.rest_until = 0, None
        return False

    def _read(self):
        if not self.pending or self._queue_full() or self._unassigned():
            return
        reserved = self._reserve()
        urls = {_key(j) for j in reserved}
        companies = {j['company'] for j in reserved}
        for i, slot in enumerate(self.view['readers']):
            if slot is not None:
                continue
            if self.stopped() or not self._slots_left() or self._resting():
                break
            if jd_batches.more_groups(self.current) and self.visits >= self.app.group_size():
                break
            job = next((j for j in self.pending if _key(j) not in urls and
                        (not j.get('company') or j['company'] not in companies)), None)
            if not job:
                break
            urls.add(_key(job))
            companies.add(job['company'])
            if self.since_rest is not None:
                self.since_rest += 1
                (self.directory / 'jd_visits.txt').write_text(str(self.since_rest), encoding='ascii')
            self.visits += 1
            self._submit('readers', i, job)

    def _complete(self, future):
        task = self.tasks.pop(future)
        try:
            value = future.result()
            job = task.job
            if task.lane == 'readers':
                self._accept(task, value)
            elif task.lane == 'writers':
                with self.app.lock:
                    for key in ('greeting', 'is_ai', 'problem', 'ai_error', 'reason', 'status'):
                        job[key] = value[key]
                    if job['is_ai']:
                        self._enqueue(job)
                    else:
                        self.app.add_log(self.current, f"{job['company']} · {job['status']}")
            elif self.app.processed(job):
                failed = job.get('sendResult', '').startswith(('NAV_', 'SKIP_GUARD'))
                self.navigation_failures = self.navigation_failures + 1 if failed else 0
                if self.navigation_failures >= 3:
                    raise Paused('连续 3 次打开岗位或核对会话失败，请检查浏览器后继续。')
                minimum = self.settings.get('gapMin', 0)
                maximum = self.settings.get('gapMax', minimum)
                self.next_send = time.monotonic() + random.uniform(minimum, maximum)
            if task.lane in self.totals:
                stats = self.totals[task.lane]
                stats[0] += time.monotonic() - task.started
                stats[1] += 1
                with self.app.lock:
                    self.view['avgJD' if task.lane == 'readers' else 'avgSend'] = round(stats[0] / stats[1], 1)
        except Exception as error:
            self.errors.append(error)
            self.halt()
        finally:
            with self.app.lock:
                if task.lane == 'sender':
                    self.view['sender'] = None
                else:
                    self.view[task.lane][task.index] = None

    def _dispatch(self):
        if self.ready and not self._has('sender') and time.monotonic() >= self.next_send:
            self._submit('sender', 0, self.ready.popleft())

    def _drive(self):
        self.app.checkpoint()
        self._reconcile()
        if self.stopped() or not self.app.remaining_cap(self.current):
            return
        self.pool = self.pool_factory(len(self.view['readers']), self.directory, self.app.config)
        self.app.sender_target = self.pool.sender_id
        if self.auto['stage'] == 'collect':
            self.app.collect_titles(self.current)
        self._sync(reload_cards=True)
        with self.app.lock:
            self.current['pipeline'] = self.view
        self.app.add_log(self.current, f"自动投递已启动，{len(self.view['readers'])} 路读取 JD，"
                         f"{len(self.view['writers'])} 路文案，单通道发送，队列上限 {self.limit}。")
        while not self.stopped():
            self._dispatch()
            self._draft()
            self._dispatch()  # Existing drafts and local templates need no model call.
            self._read()
            self._publish()
            if self.stopped():
                break
            if self.tasks:
                done, _ = wait(self.tasks, timeout=.1, return_when=FIRST_COMPLETED)
                for future in done:
                    self._complete(future)
            elif self.ready:
                self.cancel.wait(.1)  # Optional user-configured gap.
            elif not self.app.remaining_cap(self.current):
                return
            elif jd_batches.more_groups(self.current) and (not self.pending or self.visits >= self.app.group_size()):
                # No active readers or senders while collect.py owns the main tab.
                self.app.collect_titles(self.current)
                self.visits = 0
                self._sync(reload_cards=True)
            elif self.pending and self.rest_until is not None:
                self.cancel.wait(.1)
            elif self.pending or self._unassigned():
                raise Paused('队列没有取得进展，请检查本轮候选岗位后继续。')
            else:
                if not jd_batches.used_slots(self.current):
                    self.app.add_log(self.current, '本轮没有符合条件的岗位，未发送消息。')
                return

    def _check_errors(self):
        # A peer cancelling work must not obscure the actual cause of a pause.
        for kind in ('verification', 'login', 'loading', 'connection'):
            if self.current.get('pauseKind') == kind and self.errors:
                raise Paused(self.current['pauseReason'])
            error = next((e for e in self.errors if isinstance(e, ReadInterrupted) and e.kind == kind), None)
            if error is None:
                continue
            if kind == 'connection':
                raise Paused(str(error)) from error
            if kind == 'verification':
                common.bump_pace(self.directory)
            stage = '岗位详情' if kind == 'loading' else '读取岗位详情'
            raise Paused(self.app.page_pause_reason(self.current, kind, stage)) from error
        for error in self.errors:
            if isinstance(error, greeting_llm.LLMError):
                raise Paused(f'AI 招呼语生成已暂停，未改用模板。{error}') from error
            if not isinstance(error, (ReadInterrupted, Paused)):
                raise error
        for error in self.errors:
            if isinstance(error, Paused) and not str(error).startswith('已暂停'):
                raise error
        if self.errors or self.stopped():
            raise Paused('已暂停，已处理岗位不会重复发送。')

    def _reconcile(self):
        # Apply the same rule to in-process and on-disk resumes. A sealed
        # batch cannot bypass the history/target checks on a later click.
        with self.app.lock:
            if self.auto['stage'] == 'send':
                self.app.read_progress(self.current)
                self.auto['stage'] = 'select'
            if self.auto['stage'] == 'select':
                self.auto.pop('items', None)
                self.auto.pop('digest', None)

    def run(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        workers = len(self.view['readers']) + len(self.view['writers']) + 1
        try:
            with ThreadPoolExecutor(workers, thread_name_prefix='boss') as self.executor:
                try:
                    self._drive()
                except Exception as error:
                    self.errors.append(error)
                    self.halt()
                finally:
                    if self.stopped():
                        self.halt()
                    # A result may have arrived between the last wait and a
                    # stop signal. Persist it but never dispatch another job.
                    for future in list(self.tasks):
                        self._complete(future)
        finally:
            self.app.sender_target = None
            with self.app.lock:
                self.current.pop('pipeline', None)
            if self.pool is not None:
                self.pool.close()
            self._reconcile()
        self._check_errors()
