"""Read-only delivery analysis, keyed by (run, canonical job path).

Only displayed detail rows include JD and greeting. CSV, charts and aggregates
share the same filters and never read the resume, model configuration or secrets.
"""
from collections import Counter
from copy import deepcopy
import csv
from datetime import date, datetime, timedelta
from functools import lru_cache
import io
import json
import re
import unicodedata

from . import delivery, reply_scan

UNKNOWN = '未知'
STATES = {'sent': '已发送', 'uncertain': '待核验', 'failed': '发送失败', 'skipped': '已跳过',
          'existing': '会话中已有全文'}
IMAGES = {'confirmed': '图片已确认', 'uncertain': '图片待核验', 'skipped': '图片跳过'}
FUNNEL = {'采集岗位': 'pool', '已获取 JD': 'details', '通过规则': 'candidates',
          '进入投递': 'picked', '文字已确认': 'sent'}
FILTERS = ('city', 'direction', 'status', 'image', 'reason', 'salary', 'reply', 'replySource', 'variant')
OVERDUE = '超过 24 小时未回复'
DROP_REASONS = {
    'already_sent': '历史已投递', 'already_contacted': '历史已联系', 'excluded_company': '排除公司',
    'title_not_target': '岗位方向不符', 'title_excluded': '岗位名称排除', 'social_hire_tag': '社招岗位',
    'hr_inactive': '招聘方活跃度低', 'closed': '岗位已关闭', 'empty_jd': '职位描述为空',
    'size_unknown': '公司规模未知', 'size': '公司规模不符', 'shell': '岗位描述异常',
    'hard_req': '硬性条件不符', 'no_campus_signal': '缺少校招或实习信号',
    'recruit_type': '招聘类型不符', 'grad_year': '毕业年份不符', 'days_per_week': '出勤要求不符',
    'months': '实习时长不符', 'salary_daily': '日薪低于要求', 'salary_monthly': '月薪低于要求',
    'dup_company_this_round': '同公司去重',
}
SOURCES = ('pool.jsonl', 'cands.json', 'drops_titles.json', 'jd_misses.jsonl', 'drops_jds.json',
           'details.jsonl', 'reviewed.json', 'decisions.json', 'sent.json', 'sent.log')


def _read(path):
    """A collector may be appending one line while a query is in progress."""
    try:
        if path.suffix == '.jsonl':
            with path.open('rb') as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
        else:
            content = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(content, list):
                yield from (row for row in content if isinstance(row, dict))
    except (OSError, ValueError):
        return


def _key(row):
    href = row.get('href')
    if isinstance(href, str):
        # Same path used by the sender, with no BOSS tracking or session parameters.
        match = re.search(r'/job_detail/[A-Za-z0-9_~.-]+\.html$', re.split('[?#]', href)[0])
        if match:
            return match[0]
    return ''


def _signature(folder):
    result = []
    for name in SOURCES:
        try:
            stat = (folder / name).stat()
            result.append((stat.st_mtime_ns, stat.st_size))
        except OSError:
            result.append(None)
    return tuple(result)


@lru_cache(maxsize=16)
def _archive(folder, signature):
    """Bounded cache for immutable historical batches, invalidated by file changes."""
    return _join(folder, signature, None)


def _join(folder, signature, current):
    jobs = {}
    for name, exists in zip(SOURCES, signature):
        if not exists:
            continue
        if name == 'sent.log':
            try:
                with (folder / name).open(encoding='utf-8', errors='replace') as log:
                    results, _ = delivery.log_results(log)
            except OSError:
                continue
            for url, result in results.items():
                key = _key({'href': url})
                if not key or result in delivery.RETRYABLE:
                    continue
                row = jobs.setdefault(key, {})
                if row.get('delivery_status') not in delivery.TERMINAL:
                    outcome = {'status': '待发送'}
                    delivery.apply_failure(outcome, result)
                    if outcome.get('delivery_status'):
                        row.update(outcome)
            continue
        for item in _read(folder / name):
            key = _key(item)
            if not key:
                continue
            job = jobs.setdefault(key, {})
            if name == 'sent.json':
                # A provisional verified=False is resolved by read_progress() below.
                job['_receipt'] = item
                continue
            if name == 'pool.jsonl':
                job['_pool'] = True
            elif name == 'cands.json':
                job['_shortlist'] = True
            elif name == 'jd_misses.jsonl':
                job['_miss'] = True
                continue
            elif name.startswith('drops_'):
                job['_drop'] = str(item.get('why') or UNKNOWN)
            elif name in ('reviewed.json', 'decisions.json'):
                # Both files are produced after the selected filters have passed.
                job['_candidate'] = True
            elif name == 'details.jsonl':
                job['_details'] = bool(item.get('jd') or item.get('closed'))
            for k in ('company', 'title', 'city', 'loc', 'query', 'salary', 'hr_active', 'jd',
                      'suitable', 'problem',
                      'status', 'delivery_status', 'image_status', 'time', 'sent_at', 'is_ai', 'greeting'):
                value = item.get(k)
                if value is None or value == '' or (k in ('city', 'query') and job.get(k)):
                    continue
                job[k] = value

    if current:
        selected = {row.get('company') for row in current['candidates']
                    if current.get('onePerCompany') and row.get('company')}
        for item in current['candidates']:
            key = _key(item)
            if not key:
                continue
            job = jobs.setdefault(key, {})
            # A current shortlist may have re-admitted a job rejected by an older model.
            job.pop('suitable', None)
            job.pop('problem', None)
            job.update(item, _candidate=True)
            if (current['phase'] == 'sending' and item.get('status') == '待发送'
                    and job.get('_receipt', {}).get('verified') is False):
                job.pop('_receipt')
        # The fetcher defers other cards at an already selected company. Derive
        # this only for the current run; historic policy may have been different.
        for job in jobs.values():
            if job.get('_shortlist') and job.get('company') in selected:
                job['_companySelected'] = True
    for href, job in jobs.items():
        job['href'] = href
        receipt = job.pop('_receipt', None)
        if receipt:
            for k in ('company', 'title', 'loc', 'salary'):
                if receipt.get(k):
                    job[k] = receipt[k]
            if isinstance(receipt.get('is_ai'), bool):
                job['is_ai'] = receipt['is_ai']
            if 'verified' not in receipt and not receipt.get('image_status') and not job.get('image_status'):
                job['_legacy_image'] = True
            delivery.apply_record(job, receipt)
    return jobs.values()


def _status(job, outcome):
    """One primary disposition per job. Never turn missing detail into a rejection."""
    state = str(job.get('status') or '')
    if outcome:
        reason = {'uncertain': '文字结果待核验', 'existing': '会话中已有全文', 'sent': ''}.get(outcome)
        return STATES[outcome], reason if reason is not None else state or STATES[outcome]
    if state == '演示完成':
        return state, ''
    if job.get('_drop') and not job.get('_candidate'):
        code = re.split('[:< ]', job['_drop'].removeprefix('card_'))[0]
        return '筛选未通过', DROP_REASONS.get(code, '其他筛选条件')
    # Older runs can still explain why a job was not contacted.
    if state.startswith('匹配分低于'):
        return '筛选未通过', '匹配分低于门槛'
    if state in ('以前联系过', '同公司已选其他岗位'):
        return '筛选未通过', '历史已联系' if state == '以前联系过' else '同公司去重'
    if job.get('problem'):
        return '未处理', '文案校验未通过'
    if job.get('suitable') is False:
        return '筛选未通过', 'AI 判断不匹配'
    if state.startswith('跳过'):
        return '筛选未通过', '审核未通过'
    if state in ('生成中断', '模板文案为空或过长', '已结束，未发送', '本次已选满，未审核', '尚未处理'):
        return '未处理', state
    if state == '待发送':
        return state, '等待发送'
    if job.get('_candidate') or state in ('待筛选', '待选择', '待生成'):
        return '待审核', state or '等待审核'
    if job.get('_details'):
        return '待审核', '等待规则筛选'
    if job.get('_miss'):
        return '未处理', '暂未读到详情'
    if job.get('_companySelected'):
        return '未处理', '同公司去重'
    if job.get('_shortlist'):
        return '待补采', '等待补采详情'
    if job.get('_pool'):
        return '未处理', '等待标题筛选'
    return UNKNOWN, '缺少处理记录'


def _salary_band(salary):
    # Do not compare a daily or hourly quote against a monthly threshold.
    match = re.search(r'(\d+(?:\.\d+)?)(?:\s*[-~至]\s*\d+(?:\.\d+)?)?\s*(K|元/[月天周时])',
                      unicodedata.normalize('NFKC', salary[:120]), re.I)
    if not match:
        return '面议' if '面议' in salary else UNKNOWN
    low, unit = float(match[1]), match[2].upper()
    if unit == '元/天':
        return '日薪低于 150 元' if low < 150 else '日薪 150–249 元' if low < 250 else '日薪 250 元以上'
    if unit in ('元/时', '元/周'):
        return '时薪' if unit == '元/时' else '周薪'
    if unit == '元/月':
        low /= 1000
    return ('月薪低于 5K' if low < 5 else '月薪 5–9K' if low < 10 else '月薪 10–14K' if low < 15
            else '月薪 15–19K' if low < 20 else '月薪 20–29K' if low < 30 else '月薪 30K 以上')


def _date(text):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _run_date(run):
    match = re.search(r'(\d{4})(\d{2})(\d{2})', run)
    return _date('-'.join(match.groups())) if match else None


def _stamp(job, fallback):
    for stamp in (job.get('sent_at'), job.get('time')):
        if isinstance(stamp, str) and _date(stamp[:10]):
            return stamp[:19]
    return fallback.isoformat() if fallback else ''


def _row(job, run, fallback, replies, demo, now):
    href = job['href']
    outcome = job.get('delivery_status')
    if demo or not isinstance(outcome, str) or outcome not in delivery.TERMINAL:
        outcome = ''
    status, why = _status(job, outcome)
    image_status = 'unknown' if job.get('_legacy_image') else str(job.get('image_status') or '')
    image = IMAGES.get(image_status, '未附图' if not image_status else UNKNOWN) if outcome == 'sent' else '—'
    stamp = _stamp(job, fallback)
    salary = str(job.get('salary') or UNKNOWN)
    greeting = str(job.get('greeting') or '')
    ai_written = (not demo and job.get('is_ai') is True
                  and (bool(greeting.strip()) or outcome in ('sent', 'uncertain', 'existing')))
    picked = bool(outcome or status in ('待发送', '演示完成') or job.get('status') == '尚未处理')
    # Missing historical fields stay unknown. A sent-only legacy record cannot prove
    # that a JD was fetched or reviewed in the current workflow.
    flags = {'pool': demo or bool(job.get('_pool')), 'details': bool(job.get('_details') or job.get('jd')),
             'candidates': bool(job.get('_candidate')), 'aiWritten': ai_written,
             'picked': picked, 'sent': outcome == 'sent'}
    city = job.get('city')
    if not city or city == '全国':
        city = re.split(r'[·\s]', str(job.get('loc') or '').strip())[0] or UNKNOWN
    reply_delay = None
    reply = source = reply_time = variant = ''
    if outcome == 'sent':
        mark = replies.get((run, href), {})
        variant = 'AI 文案' if ai_written else '普通文案' if job.get('is_ai') is False else UNKNOWN
        sent_at = reply_scan.timestamp(job.get('sent_at'))
        if mark.get('replied'):
            reply = '已回复'
            source = '自动识别' if mark.get('source') == 'auto' else '手动标记'
            ts = mark.get('replyTs')
            if ts and sent_at and sent_at <= ts <= now:
                reply_time = datetime.fromtimestamp(ts / 1000).strftime('%Y-%m-%d %H:%M:%S')
                reply_delay = (ts - sent_at) / 60000
        else:
            if mark:
                source = '手动撤销'
            reply = '等待回复' if sent_at else '未回复（时间未知）'
            if sent_at and now - sent_at >= 86400000:
                reply = OVERDUE
    return dict(run=run, href=href, time=stamp, company=str(job.get('company') or UNKNOWN),
                title=str(job.get('title') or UNKNOWN), city=str(city), direction=str(job.get('query') or UNKNOWN),
                salary=salary, is_ai=ai_written, hr_active=str(job.get('hr_active') or UNKNOWN),
                status=status, detail=str(job.get('status') or why or status), delivery_status=outcome,
                image=image, image_status=image_status, replied=reply == '已回复', reply=reply,
                replySource=source, replyTime=reply_time, variant=variant,
                reason=why, jd=str(job.get('jd') or ''), greeting=greeting,
                _salary=_salary_band(salary), _flags=flags, _day=stamp[:10], _replyDelay=reply_delay)


def _column(row, name):
    return row['_salary'] if name == 'salary' else row[name]


def _bounds(payload):
    period = payload.get('period') or 'all'
    if period == 'all':
        return '', ''
    if period == 'custom':
        start, end = _date(payload.get('start')), _date(payload.get('end'))
        if not start or not end or start > end:
            raise ValueError('请选择有效的起止日期。')
    else:
        days = {'today': 1, '7d': 7, '30d': 30}.get(period)
        if not days:
            raise ValueError('统计时间范围无效。')
        end = date.today()
        start = end - timedelta(days=days-1)
    return start.isoformat(), end.isoformat()


def _bar(label, value):
    return dict(key=label, label=label, value=value)


def _counts(rows):
    totals = Counter()
    for row in rows:
        totals.update(row['_flags'])
        totals['replied'] += row['replied']
        totals['autoReplied'] += row['replySource'] == '自动识别'
        totals['awaiting'] += row['reply'] == OVERDUE
        if row['delivery_status'] in ('existing', 'failed', 'uncertain', 'skipped'):
            totals[row['delivery_status']] += 1
        if row['delivery_status'] == 'sent':
            totals[{'confirmed': 'imageConfirmed', 'uncertain': 'imageUncertain',
                    'skipped': 'imageSkipped', '': 'imageNone'}.get(row['image_status'], 'imageUnknown')] += 1
    totals['attempts'] = totals['sent'] + totals['failed'] + totals['uncertain']
    return {key: int(totals[key]) for key in (
        'pool', 'details', 'candidates', 'aiWritten', 'picked', 'attempts', 'sent',
        'failed', 'uncertain', 'skipped', 'existing', 'replied', 'imageConfirmed', 'imageUncertain',
        'imageSkipped', 'imageNone', 'imageUnknown', 'autoReplied', 'awaiting')}


def _charts(rows, totals):
    charts = {'funnel': [_bar(label, totals[key]) for label, key in FUNNEL.items()]}
    for name in FILTERS:
        counts = Counter(_column(row, name) for row in rows if name != 'image' or row['delivery_status'] == 'sent')
        charts[name] = [_bar(label, n) for label, n in counts.most_common() if label]
    daily = Counter()
    for row in rows:
        if row['_day']:
            daily[row['_day']] += row['delivery_status'] == 'sent'
    charts['day'] = [_bar(day, daily[day]) for day in sorted(daily)]
    sent = [r for r in rows if r['delivery_status'] == 'sent']
    for field in ('direction', 'city', 'variant'):
        groups = Counter(r[field] for r in sent)
        replies = Counter(r[field] for r in sent if r['replied'])
        charts['rate_' + field] = [dict(label=k, sent=n, replied=replies[k]) for k, n in groups.most_common()]
    return charts


def _safe(value):
    text = str(value) if value is not None else ''
    # Quoting alone doesn't stop a spreadsheet from evaluating formula cells.
    if re.match(r'^[\s\x00-\x1f\ufeff\u200b]*[=+@\-＝＋＠－]', text) or text.startswith(('\t', '\r', '\n')):
        return "'" + text
    return text


def _export(rows):
    fields = {'run': '轮次', 'time': '记录时间', 'company': '公司', 'title': '岗位', 'city': '城市',
              'direction': '来源关键词', 'salary': '薪资', 'is_ai': 'AI 已撰写',
              'hr_active': 'HR 活跃度', 'status': '结果', 'reason': '未投或未确认原因', 'image': '图片',
              'replied': '已标记回复', 'reply': '回复状态', 'replySource': '回复来源',
              'replyTime': '回复时间', 'variant': '招呼语类型', 'href': '岗位路径'}
    result = io.StringIO(newline='')
    writer = csv.writer(result)
    writer.writerow(fields.values())
    for row in rows:
        public = {**row, 'is_ai': '是' if row['is_ai'] else '否', 'replied': '是' if row['replied'] else '否'}
        writer.writerow(_safe(public[key]) for key in fields)
    return result.getvalue()


def _snapshot(app):
    with app.lock:
        history = app.history
        run = app.active_run
        current = None
        if run:
            # Never copy the model credentials, resume text or send authorization.
            current = deepcopy({k: run[k] for k in ('id', 'mode', 'phase', 'candidates', 'counts')})
            if current['mode'] == 'live':
                current['onePerCompany'] = getattr(app, 'config', {}).get('one_job_per_company_per_round', False)
                app.read_progress(current)
        return history.directory, history.reply_marks.copy(), current


def query(app, payload):
    """Return a filtered report; pagination applies only to detail rows."""
    if not isinstance(payload, dict):
        raise ValueError('分析请求格式无效。')
    for name in (*FILTERS, 'q', 'day', 'funnel', 'run', 'period', 'start', 'end'):
        if name in payload and not isinstance(payload[name], str):
            raise ValueError('筛选条件必须是文本。')
    size, page = payload.get('pageSize', 20), payload.get('page', 1)
    if type(size) is not int or type(page) is not int or not 1 <= size <= 100 or page < 1:
        raise ValueError('请检查页码和每页记录数。')
    start, end = _bounds(payload)
    base, replies, current = _snapshot(app)
    current_id = current['id'] if current else None
    demo = bool(current and current['mode'] == 'demo')
    folders = {} if demo else {p.name: p for p in base.glob('run*') if p.is_dir() and not p.is_symlink()}
    if current_id:
        folders[current_id] = base / current_id
    runs = sorted(folders, reverse=True)
    scope = payload.get('run') or 'all'
    if scope == 'current':
        scope = current_id
    options = {k: set() for k in FILTERS}
    q = payload.get('q', '').strip().casefold()
    filters = {k: payload[k] for k in FILTERS if payload.get(k)}
    funnel = payload.get('funnel')
    if funnel and funnel not in FUNNEL:
        raise ValueError('未知的漏斗阶段。')
    result = []
    now = datetime.now().timestamp() * 1000
    for run in runs:
        if scope not in ('all', run):
            continue
        folder = folders[run]
        live = run == current_id
        signature = () if demo else _signature(folder)
        jobs = _join(folder, signature, current) if live else _archive(folder, signature)
        fallback = _run_date(run)
        for job in jobs:
            row = _row(job, run, fallback, replies, demo, now)
            if start and not start <= row['_day'] <= end:
                continue
            for key in FILTERS:
                label = _column(row, key)
                if label and (key != 'image' or row['delivery_status'] == 'sent'):
                    options[key].add(label)
            if (q and q not in ' '.join(row[k] for k in ('company', 'title', 'direction')).casefold()
                    or payload.get('day') and payload['day'] != row['_day']
                    or funnel and not row['_flags'][FUNNEL[funnel]]
                    or 'image' in filters and row['delivery_status'] != 'sent'
                    or any(_column(row, k) != v for k, v in filters.items())):
                continue
            result.append(row)
    result.sort(key=lambda row: (row['time'], row['run']), reverse=True)
    total = len(result)
    page = min(page, max(1, (total + size - 1) // size))
    summary = _counts(result)
    # Only a timestamp from the conversation can prove elapsed time.
    delays = sorted(r['_replyDelay'] for r in result if r['_replyDelay'] is not None)
    mid = len(delays) // 2
    summary['timedReplies'] = len(delays)
    summary['medianReplyMinutes'] = (delays[mid] + delays[(len(delays)-1)//2]) / 2 if delays else None
    rows = [{k: v for k, v in row.items() if not k.startswith('_')}
            for row in result[(page - 1) * size:page * size]]
    body = dict(runs=runs, currentRun=current_id, demo=demo, total=total, page=page, pageSize=size,
                options={k: sorted(v) for k, v in options.items()}, summary=summary,
                charts=_charts(result, summary), rows=rows)
    if payload.get('export') is True:
        body['csv'] = _export(result)
    return body
