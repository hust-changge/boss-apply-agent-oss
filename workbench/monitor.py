"""Presentation-only progress. Delivery decisions always come from durable records."""
import json
import math
import time

from . import jd_batches

LABELS = {
    'collect': '采集岗位列表', 'titles': '筛选岗位标题', 'details': '读取岗位详情',
    'rules': '核对筛选条件与联系记录', 'writing': '生成招呼语', 'check': '检查待发文案',
    'open': '打开聊天窗口', 'continue': '核对同一岗位并重进会话', 'draft': '核对收件人与消息',
    'echo': '等待文字回显', 'image': '上传图片并等待回显', 'gap': '等待下一次投递',
    'result': '本条处理完毕', 'demo': '模拟发送',
}
SCRIPTS = {'collect.py': 'collect', 'filter.py': 'titles', 'fetch_jd.py': 'details',
           'check_greetings.py': 'check', 'send_batch.py': 'open'}
EVENT_PREFIX = 'RUN_EVENT '


def start(run):
    now = time.time()
    run.setdefault('startedAt', now)
    run['_activeSince'] = now
    run.pop('finishedAt', None)
    run.pop('action', None)


def stop(run):
    now = time.time()
    since = run.pop('_activeSince', None)
    if since is not None:
        run['elapsed'] = run.get('elapsed', 0) + max(0, now - since)
    if run.get('phase') in ('done', 'ended'):
        run['finishedAt'] = now


def mark(run, stage, job=None, seconds=0):
    data = {'stage': stage, 'label': LABELS[stage]}
    if job:
        for key in ('href', 'title', 'company', 'loc', 'salary'):
            if isinstance(job.get(key), str):
                data[key] = job[key].split('?')[0][:200] if key == 'href' else job[key][:120]
    if stage == 'gap' and isinstance(seconds, (float, int)) and math.isfinite(seconds):
        data['until'] = time.time() + max(0, min(86400, seconds))
    run['action'] = data


def slot(job):
    """A dashboard slot has no browser id, HR details, JD or authorization."""
    return dict(title=str(job.get('title', ''))[:120], company=str(job.get('company', ''))[:120],
                startedAt=time.time())


def pipeline_state(readers, writers, limit):
    return dict(readers=[None] * readers, writers=[None] * writers, sender=None, filtering=None,
                waitingJD=0, waitingAI=0, waitingSend=0, reserved=0, queueLimit=limit,
                avgJD=None, avgSend=None)


def event(run, line):
    try:
        data = json.loads(line[len(EVENT_PREFIX):])
    except ValueError:
        return
    if isinstance(data, dict) and isinstance(data.get('stage'), str) and data['stage'] in LABELS:
        mark(run, data['stage'], data, data.get('seconds'))


def present(run):
    """Only mutate the response copy, never a checkpoint used for authorization."""
    now = time.time()
    since = run.pop('_activeSince', None)
    if since is not None:
        run['elapsed'] = int(run.get('elapsed', 0) + max(0, now - since))
    if run.get('phase') in ('done', 'ended', 'review'):
        run.pop('action', None)
    action = run.get('action') or {}
    until = action.pop('until', None)
    if until and run['phase'] == 'sending':
        action['remaining'] = max(0, math.ceil(until - now))
    rows = run['candidates']
    run['counts'].update(
        processed=jd_batches.used_slots(run),
        queued=sum(job.get('status') == '待发送' for job in rows),
        simulated=sum(job.get('status') == '演示完成' for job in rows),
        images=sum(job.get('image_status') == 'confirmed' for job in rows),
        imageUncertain=sum(job.get('image_status') == 'uncertain' for job in rows),
        imageSkipped=sum(job.get('image_status') == 'skipped' for job in rows))
