"""Pure parsing rules for JD screening (no Safari, no files) — unit-tested in tests/.

recruit_types  标题/标签/JD -> {'日常实习','暑期实习','校招','秋招','春招','社招'}
grad_years     JD 里的届别要求 -> [(year, 'eq'|'ge'|'le')]
days_per_week  出勤天数要求 -> int | None（取最大值）
months         实习时长要求 -> int | None（取最大值）
parse_salary   '150-200元/天' / '8-12K·13薪' -> {'daily': 下限折算日薪, 'monthly_k': 下限折算月薪K}
size_floor     '100-499人' -> 100
"""
from __future__ import annotations
import re
import unicodedata

CN_NUM = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
          '十一': 11, '十二': 12}
SOCIAL_TAG = re.compile(r'^(?:\d+-\d+年|\d+年以上|1年以内)$')


def _num(s):
    s = s.strip()
    return int(s) if s.isdigit() else CN_NUM.get(s)


def norm(text):
    """BOSS JDs often use CJK radical look-alikes (⽣ ⼯ ⾼ ⽅): fold them to normal characters."""
    return unicodedata.normalize('NFKC', text or '')


def hr_priority(label):
    """Rank a recruiter's explicit activity label, treating missing or vague dates as neutral."""
    if not isinstance(label, str):
        return 1
    label = re.sub(r'\s+', '', norm(label))
    if label in ('在线', '当前在线', '在线中', '当前在线中'):
        return 5
    if label in ('刚刚', '刚刚活跃', '刚刚在线', '刚才活跃', '半小时前活跃'):
        return 4
    if label in ('今天', '今日', '今天活跃', '今日活跃', '今日在线', '今天在线'):
        return 3
    if re.fullmatch(r'(?:昨日|昨天|前天|本周|近日|近几天)(?:活跃|在线)', label):
        return 2
    if re.fullmatch(r'(?:长期|很久|半年)(?:未活跃|不活跃)|半年(?:以)?前(?:活跃|在线)?', label):
        return 0
    # “近一个月活跃” describes a window, not a month of inactivity.
    m = re.fullmatch(r'(近)?(\d{1,4}|[一二三四五六七八九十两]{1,2})(分钟|小时|天|日|周|个?月|年)'
                     r'(之前|以前|前|内|以上)?(活跃|在线|未活跃)?', label)
    if not m:
        return 1
    recent, num, unit, when, state = m.groups()
    n = _num(num)
    if not n or (not when and not state):
        return 1
    minutes = n * {'分钟': 1, '小时': 60, '天': 1440, '日': 1440, '周': 10080,
                   '月': 43200, '个月': 43200, '年': 525600}[unit]
    if minutes >= 30 * 1440:
        return 0 if not recent and (when in ('之前', '以前', '前') or state == '未活跃') else 1
    if state == '未活跃' or when == '以上':
        return 1
    return 4 if minutes < 60 else 3 if minutes < 1440 else 2 if minutes <= 7 * 1440 else 1


def recruit_types(title, tags=(), jd='', badges=()):
    title, jd = norm(title), norm(jd)
    tags, badges = [norm(str(t)) for t in tags or ()], [norm(str(b)) for b in badges or ()]
    head = ' '.join([title or '', *map(str, tags or ()), *map(str, badges or ())])
    text = head + '\n' + (jd or '')
    found = set()
    if re.search(r'暑期实习|暑假实习|暑期留用', text):
        found.add('暑期实习')
    if re.search(r'日常实习', text) or (re.search(r'实习', head) and '暑期实习' not in found):
        found.add('日常实习')
    if re.search(r'秋招|秋季招聘|秋季校招|秋季校园招聘', text):
        found.add('秋招')
    if re.search(r'春招|春季招聘|春季校招|春季校园招聘', text):
        found.add('春招')
    if re.search(r'校招|校园招聘|应届|在校/应届|毕业生|(?:20)?\d{2}\s*届', head) or \
            re.search(r'校招|校园招聘|应届生|应届毕业生|(?:20)?\d{2}\s*届(?:毕业生|应届|校招)?', jd or ''):
        found.add('校招')
    if not found and re.search(r'实习|在校', text):
        found.add('日常实习')
    if not found and any(SOCIAL_TAG.match(str(t).strip()) for t in [*(tags or ()), *(badges or ())]):
        found.add('社招')
    return found


GRAD_RE = re.compile(r'(?<!\d)(?:20)?(2[3-9]|3[0-2])\s*(?:届|年毕业|年应届)(?:毕业生?)?\s*(及以后|及之后|以后|及以前|及之前|以前)?')


def grad_years(text):
    out = []
    for m in GRAD_RE.finditer(norm(text)):
        year = 2000 + int(m.group(1))
        suffix = m.group(2) or ''
        rel = 'ge' if suffix in ('及以后', '及之后', '以后') else 'le' if suffix in ('及以前', '及之前', '以前') else 'eq'
        out.append((year, rel))
    return out


def grad_year_ok(reqs, year):
    """True if the candidate's graduation year satisfies at least one requirement (or there are none)."""
    if not reqs or not year:
        return True
    for y, rel in reqs:
        if (rel == 'eq' and year == y) or (rel == 'ge' and year >= y) or (rel == 'le' and year <= y):
            return True
    return False


DAYS_RES = (
    re.compile(r'(?:每周|一周|周)[^，,。；;\n]{0,8}?([1-7一二三四五六七])\s*(?:个)?(?:工作)?天'),
    re.compile(r'([1-7一二三四五六七])\s*天\s*/\s*周'),
    re.compile(r'([1-7一二三四五六七])\s*天\s*(?:及)?以上\s*/?\s*(?:每)?周'),
)


def days_per_week(text):
    vals = [_num(m.group(1)) for r in DAYS_RES for m in r.finditer(norm(text))]
    vals = [v for v in vals if v and 1 <= v <= 7]
    return max(vals) if vals else None


MONTHS_RES = (
    re.compile(r'(?:至少|最少|不少于|不低于|连续|保证|实习期|实习时间|实习周期|实习时长)[^，,。；;\n]{0,6}?(\d{1,2}|[一二三四五六七八九十两]{1,2})\s*个?月'),
    re.compile(r'(\d{1,2}|[一二三四五六七八九十两]{1,2})\s*个月\s*(?:及)?以上'),
    re.compile(r'^(\d{1,2})个月$', re.M),
)


def months(text):
    vals = [_num(m.group(1)) for r in MONTHS_RES for m in r.finditer(norm(text))]
    vals = [v for v in vals if v and 1 <= v <= 24]
    return max(vals) if vals else None


SALARY_RE = re.compile(r'(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?\s*(K|k|元/天|元/时|元/月|元/周)')
WORKDAYS_PER_MONTH = 21.75


def parse_salary(text):
    """Lower bound of the salary range, converted to both a daily and a monthly (K) figure."""
    m = SALARY_RE.search(text or '')
    if not m:
        return None
    low, unit = float(m.group(1)), m.group(3)
    if unit in ('K', 'k'):
        monthly_k = low
        daily = low * 1000 / WORKDAYS_PER_MONTH
    elif unit == '元/月':
        monthly_k = low / 1000
        daily = low / WORKDAYS_PER_MONTH
    elif unit == '元/周':
        daily = low / 5
        monthly_k = daily * WORKDAYS_PER_MONTH / 1000
    elif unit == '元/时':
        daily = low * 8
        monthly_k = daily * WORKDAYS_PER_MONTH / 1000
    else:
        daily = low
        monthly_k = low * WORKDAYS_PER_MONTH / 1000
    return {'text': m.group(0), 'daily': round(daily), 'monthly_k': round(monthly_k, 1)}


def size_floor(size):
    m = re.match(r'^(\d+)-(\d+)人$', size or '')
    if m:
        return int(m.group(1))
    m = re.match(r'^(\d+)人以上$', size or '')
    return int(m.group(1)) if m else None


PRIORITY_TERMS = ('AI', '大模型', 'LLM', 'Agent', '智能体', 'RAG', 'Java', 'Python', '后端', '全栈')


def priority(row, campus_re):
    """Order for reading JDs: campus/intern signals and core terms first."""
    title, tags = row.get('title', ''), row.get('tags') or []
    score = 0.0
    if any(campus_re.search(t) for t in tags):
        score += 3
    if campus_re.search(title):
        score += 2
    score += sum(1 for t in PRIORITY_TERMS if t.lower() in title.lower())
    return score
