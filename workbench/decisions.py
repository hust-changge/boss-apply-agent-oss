"""Shared greeting drafts and local per-run audit records. No delivery actions here."""
import hashlib
import json
import threading
from collections import OrderedDict
from copy import copy
from datetime import datetime

from . import delivery, greeting_llm, jd_batches, resume_service


class GreetingWriter:
    """Reuse validated drafts in memory only. A resume or settings change clears them."""

    def __init__(self):
        self.cache = OrderedDict()
        self._lock = threading.Lock()

    def write(self, job, context, config, *, force=False):
        # Don't send captured tracking URLs, internal notes, cookies or other row fields.
        public = {k: resume_service.redact(str(job.get(k) or ''))
                  for k in ('company', 'title', 'loc', 'size', 'jd')}
        if not public['jd'].strip():
            return dict(greeting='', problem='缺少岗位 JD')
        if not context.strip():
            raise ValueError('请先保存包含有效经历的简历。')
        digest = hashlib.sha256(json.dumps([public, context], ensure_ascii=False).encode()).digest()
        with self._lock:
            if force:
                self.cache.pop(digest, None)
            if digest in self.cache:
                self.cache.move_to_end(digest)
                return dict(greeting=self.cache[digest], problem='')
        # Model calls may overlap. Only serialize the in-memory LRU changes.
        result = greeting_llm.review_and_write(public, context, config)
        if result.get('problem') or not result.get('greeting'):
            return dict(greeting='', problem=result.get('problem') or '空文案')
        with self._lock:
            self.cache[digest] = result['greeting']
            self.cache.move_to_end(digest)
            if len(self.cache) > 200:
                self.cache.popitem(last=False)
        return dict(greeting=result['greeting'], problem='')


def _read_rows(path, *, for_update=False):
    try:
        content = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except (ValueError, OSError):
        if for_update:
            # A temporarily locked or unreadable ledger is not an empty ledger.
            raise
        return []
    if for_update and not isinstance(content, list):
        raise ValueError('投递历史文件格式异常。')
    return [row for row in content if isinstance(row, dict) and row.get('href')] if isinstance(content, list) else []


def _stamp():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


class DecisionLog:
    """Keep drafts and outcomes separate from sent.json, which remains authoritative for deduplication."""

    FIELDS = ('company', 'title', 'href', 'status', 'reason', 'greeting', 'jd',
              'city', 'query', 'loc', 'salary', 'problem', 'is_ai', 'ai_error', 'hr_active',
              'delivery_status', 'image_status')
    LIMIT = 100

    def __init__(self, directory, *, norm_href=lambda href: href):
        self.directory = directory
        # Use the worker's URL key for joins. Keep the captured URL in each original row.
        self.norm_href = norm_href
        self.rows = []
        self.outcomes = {}
        self.reply_file = directory / 'reply-marks.json'
        # Legacy entries only had run/href. Keep manual corrections, including
        # negative ones, so the next scan cannot undo a user's decision.
        self.reply_marks = {}
        for row in _read_rows(self.reply_file):
            if isinstance(row.get('run'), str) and isinstance(row['href'], str):
                self.reply_marks[(row['run'], norm_href(row['href']))] = dict(
                    replied=row.get('replied', True) is True,
                    source='auto' if row.get('source') == 'auto' else 'manual',
                    replyTs=row.get('replyTs') if type(row.get('replyTs')) is int else None)
        # Existing runs may predate decisions.json, or have stopped after a send checkpoint.
        for folder in sorted(directory.glob('run*'), key=lambda p: p.stat().st_mtime, reverse=True):
            records = _read_rows(folder / 'decisions.json')
            sent = _read_rows(folder / 'sent.json')
            if not records and not sent:
                continue
            jobs = {norm_href(row['href']): row for row in records}
            if sent:
                details = {norm_href(row['href']): row for row in _read_rows(folder / 'reviewed.json')}
                fallback = datetime.fromtimestamp((folder / 'sent.json').stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
                for row in sent:
                    href = norm_href(row['href'])
                    entry = jobs.setdefault(href, {k: details.get(href, {}).get(k) for k in self.FIELDS})
                    entry.update({k: row[k] for k in self.FIELDS if k in row})
                    entry['time'] = row.get('sent_at') or entry.get('time') or fallback
                    delivery.apply_record(entry, row)
            self._index(folder.name, jobs.values())
            self.rows.extend(dict(row, run=folder.name) for row in jobs.values())
            self._trim()

    def _index(self, run, rows):
        # Keep only lightweight outcomes beyond the visible history window.
        index = self.outcomes.setdefault(run, {})
        index.update((self.norm_href(row['href']), row['delivery_status']) for row in rows
                     if row.get('delivery_status') in delivery.TERMINAL)

    def stats(self):
        totals = dict(sent=0, failed=0, uncertain=0, replied=0)
        for run, results in self.outcomes.items():
            for href, result in results.items():
                if result in ('sent', 'uncertain', 'failed'):
                    totals[result] += 1
                if result == 'sent' and self.reply_marks.get((run, href), {}).get('replied'):
                    totals['replied'] += 1
        return totals

    def mark_reply(self, run, href, replied, current=None, *, automatic=False, reply_ts=None):
        if (not isinstance(run, str) or not isinstance(href, str) or not isinstance(replied, bool)
                or self.with_live(current).outcomes.get(run, {}).get(self.norm_href(href)) != 'sent'):
            raise ValueError('仅可标记本地已确认发送的岗位。')
        key = (run, self.norm_href(href))
        old = self.reply_marks.get(key)
        if old and (automatic or old['replied'] == replied):
            return False
        updated = self.reply_marks.copy()
        updated[key] = dict(replied=replied, source='auto' if automatic else 'manual', replyTs=reply_ts)
        jd_batches.atomic_json(self.reply_file,
                               [dict(run=r, href=h, **mark) for (r, h), mark in sorted(updated.items())])
        self.reply_marks = updated
        return True

    def _trim(self):
        self.rows.sort(key=lambda row: row.get('time') or '', reverse=True)
        del self.rows[self.LIMIT:]

    def recent(self):
        return [dict(row, replied=self.reply_marks.get(
            (row['run'], self.norm_href(row['href'])), {}).get('replied', False)) for row in self.rows]

    def _row(self, job, old):
        row = {k: job.get(k, old.get(k)) for k in self.FIELDS}
        unchanged = old and all(row[k] == old.get(k) for k in self.FIELDS)
        row['time'] = job.get('sent_at') or (old.get('time') if unchanged else _stamp())
        return row

    def with_live(self, current):
        """Overlay the latest checkpoints without committing a provisional click to history."""
        if not current or current['mode'] != 'live':
            return self
        run = current['id']
        indexed = self.outcomes.get(run, {})
        visible = {self.norm_href(row['href']): row for row in self.rows if row['run'] == run}
        changed = {}
        for job in current['candidates']:
            status = job.get('delivery_status')
            if status not in delivery.TERMINAL:
                continue
            href = self.norm_href(job['href'])
            old = visible.get(href, {})
            if indexed.get(href) == status:
                # Don't bring an old row outside the last 100 back to the top on every poll.
                if not old or (old.get('status') == job.get('status') and
                               old.get('image_status') == job.get('image_status')):
                    continue
            changed[href] = dict(self._row(job, old), run=run)
        if not changed:
            return self
        view = copy(self)
        view.outcomes = self.outcomes.copy()
        view.outcomes[run] = {**indexed, **{h: row['delivery_status'] for h, row in changed.items()}}
        view.rows = list(changed.values()) + [row for row in self.rows
                                             if row['run'] != run or self.norm_href(row['href']) not in changed]
        view._trim()
        return view

    def record(self, current, *, terminal_only=False):
        if current['mode'] != 'live' or not current['candidates']:
            return
        folder = self.directory / current['id']
        file = folder / 'decisions.json'
        saved = _read_rows(file, for_update=True)
        previous = {self.norm_href(r['href']): r for r in saved}
        updated = {}
        for job in current['candidates']:
            if terminal_only and job.get('delivery_status') not in delivery.TERMINAL:
                continue
            if job.get('status') in ('待选择', '待筛选', '本次已选满，未审核', '待生成'):
                continue
            href = self.norm_href(job['href'])
            old = previous.get(href, {})
            if delivery.attempted(old) and not delivery.attempted(job):
                continue
            updated[href] = self._row(job, old)
        # Switching to manual review can remove already completed rows from the working set.
        records = list(updated.values())
        records.extend(row for href, row in previous.items()
                       if href not in updated and (terminal_only or delivery.attempted(row)))
        if not records:
            return
        # Prioritize confirmed and uncertain deliveries when a large batch finishes in one second.
        records.sort(key=lambda r: r.get('status') not in ('已发送', '会话中已有全文', '结果待核验'))
        if records != saved:
            jd_batches.atomic_json(file, records)
        self._index(current['id'], records)
        keys = {self.norm_href(row['href']) for row in records}
        self.rows = ([dict(row, run=current['id']) for row in records] +
                     [row for row in self.rows if row['run'] != current['id'] or
                      (delivery.attempted(row) and self.norm_href(row['href']) not in keys)])
        self._trim()
