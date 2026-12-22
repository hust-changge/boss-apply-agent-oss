"""Classify durable text-message results by job URL, independently of the AI review."""
import re

TERMINAL = {'sent', 'uncertain', 'existing', 'failed', 'skipped'}
RETRYABLE = {'CAPTCHA_STOP', 'QUOTA_OUT', 'SAFARI_TIMEOUT', 'LOGIN_REQUIRED', 'PAGE_TIMEOUT'}
JOB_RESULT = re.compile(r'^\[[^]]+\] JOB_RESULT (\S+) (\S+)')
LABELS = {
    'FAIL_NO_INPUT': '聊天框未打开或加载超时', 'SKIP_GUARD_CHAT': '会话核验失败',
    'SKIP_CLOSED': '岗位已关闭', 'SKIP_NO_BTN': '未找到沟通入口',
    'SKIP_GUARD_JOBPAGE': '岗位核验失败', 'SKIP_ALREADY_CONTACTED': '已沟通，跳过',
    'SKIP_CONTINUING': '已沟通，跳过', 'SKIP_REPEAT': '已沟通，跳过',
    'NAV_FAIL': '打开岗位失败', 'NAV_STALE': '岗位页未更新',
    'OPEN_UNVERIFIED': '未确认打开会话', 'INPUT_UNVERIFIED': '未确认文案输入',
}


def apply_record(row, record):
    """A missing confirmation is neither a verified success nor a reason to retry."""
    row['greeting'] = record.get('greeting', row.get('greeting', ''))
    row['sent_at'] = record.get('sent_at')
    if record.get('image_status'):
        row['image_status'] = record['image_status']
    if record.get('verified') is False:
        row.update(status='结果待核验', delivery_status='uncertain')
    elif record.get('existing'):
        row.update(status='会话中已有全文', delivery_status='existing')
    else:
        row.update(status='已发送', delivery_status='sent')


def log_results(lines):
    by_href, legacy = {}, {}
    for line in lines:
        match = JOB_RESULT.match(line)
        if match:
            by_href[match[1]] = match[2]
        else:
            match = re.match(r'^\[[^]]+\] \d+\. (.*?) - (\S+)', line)
            if match:
                legacy[match[1]] = match[2]
    # New logs have exact URL keys. Never attribute a result to another job at the same company.
    return by_href, {} if by_href else legacy


def apply_failure(row, result):
    if not result or result in RETRYABLE or result in ('SENT', 'ALREADY_PRESENT', 'SENT_UNVERIFIED'):
        return
    if row.get('status') in ('待发送', '尚未处理'):
        skipped = result in ('SKIP_ALREADY_CONTACTED', 'SKIP_CLOSED', 'SKIP_CONTINUING', 'SKIP_REPEAT')
        row.update(status=LABELS.get(result, '本次未发送（' + result + '）'),
                   delivery_status='skipped' if skipped else 'failed')


def counts(rows):
    values = [r.get('delivery_status') for r in rows]
    return {name: values.count(name) for name in TERMINAL}


def attempted(row):
    return row.get('delivery_status') in TERMINAL or row.get('status') in (
        '已发送', '会话中已有全文', '结果待核验', '演示完成')
