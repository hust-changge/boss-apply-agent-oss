// 纯解析规则，移植自 scripts/rules.py。不访问页面和存储，便于离线测试。

const CN_NUM = { 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9, 十: 10, 十一: 11, 十二: 12 };
export const SOCIAL_TAG = /^(?:\d+-\d+年|\d+年以上|1年以内)$/;

function num(s) {
  s = String(s).trim();
  return /^\d+$/.test(s) ? parseInt(s, 10) : CN_NUM[s];
}

/** BOSS 的 JD 常用部首形近字（⽣ ⼯ ⾼），统一折叠成常规汉字。 */
export function norm(text) {
  return String(text || '').normalize('NFKC');
}

/** 招聘者活跃度排序：5 在线 … 0 长期未活跃，未知为 1。 */
export function hrPriority(label) {
  if (typeof label !== 'string') return 1;
  label = norm(label).replace(/\s+/g, '');
  if (['在线', '当前在线', '在线中', '当前在线中'].includes(label)) return 5;
  if (['刚刚', '刚刚活跃', '刚刚在线', '刚才活跃', '半小时前活跃'].includes(label)) return 4;
  if (['今天', '今日', '今天活跃', '今日活跃', '今日在线', '今天在线'].includes(label)) return 3;
  if (/^(?:昨日|昨天|前天|本周|近日|近几天)(?:活跃|在线)$/.test(label)) return 2;
  if (/^(?:(?:长期|很久|半年)(?:未活跃|不活跃)|半年(?:以)?前(?:活跃|在线)?)$/.test(label)) return 0;
  const m = label.match(/^(近)?(\d{1,4}|[一二三四五六七八九十两]{1,2})(分钟|小时|天|日|周|个?月|年)(之前|以前|前|内|以上)?(活跃|在线|未活跃)?$/);
  if (!m) return 1;
  const [, recent, n0, unit, when, state] = m;
  const n = num(n0);
  if (!n || (!when && !state)) return 1;
  const minutes = n * { 分钟: 1, 小时: 60, 天: 1440, 日: 1440, 周: 10080, 月: 43200, 个月: 43200, 年: 525600 }[unit];
  if (minutes >= 30 * 1440) {
    return !recent && (['之前', '以前', '前'].includes(when) || state === '未活跃') ? 0 : 1;
  }
  if (state === '未活跃' || when === '以上') return 1;
  return minutes < 60 ? 4 : minutes < 1440 ? 3 : minutes <= 7 * 1440 ? 2 : 1;
}

export function recruitTypes(title, tags = [], jd = '', badges = []) {
  title = norm(title);
  jd = norm(jd);
  tags = (tags || []).map(t => norm(String(t)));
  badges = (badges || []).map(b => norm(String(b)));
  const head = [title || '', ...tags, ...badges].join(' ');
  const text = head + '\n' + (jd || '');
  const found = new Set();
  if (/暑期实习|暑假实习|暑期留用/.test(text)) found.add('暑期实习');
  if (/日常实习/.test(text) || (/实习/.test(head) && !found.has('暑期实习'))) found.add('日常实习');
  if (/秋招|秋季招聘|秋季校招|秋季校园招聘/.test(text)) found.add('秋招');
  if (/春招|春季招聘|春季校招|春季校园招聘/.test(text)) found.add('春招');
  if (/校招|校园招聘|应届|在校\/应届|毕业生|(?:20)?\d{2}\s*届/.test(head) ||
      /校招|校园招聘|应届生|应届毕业生|(?:20)?\d{2}\s*届(?:毕业生|应届|校招)?/.test(jd || '')) found.add('校招');
  if (!found.size && /实习|在校/.test(text)) found.add('日常实习');
  if (!found.size && [...tags, ...badges].some(t => SOCIAL_TAG.test(String(t).trim()))) found.add('社招');
  return found;
}

const GRAD_RE = /(?<!\d)(?:20)?(2[3-9]|3[0-2])\s*(?:届|年毕业|年应届)(?:毕业生?)?\s*(及以后|及之后|以后|及以前|及之前|以前)?/g;

export function gradYears(text) {
  const out = [];
  for (const m of norm(text).matchAll(GRAD_RE)) {
    const suffix = m[2] || '';
    const rel = ['及以后', '及之后', '以后'].includes(suffix) ? 'ge' : ['及以前', '及之前', '以前'].includes(suffix) ? 'le' : 'eq';
    out.push([2000 + parseInt(m[1], 10), rel]);
  }
  return out;
}

export function gradYearOk(reqs, year) {
  if (!reqs.length || !year) return true;
  return reqs.some(([y, rel]) => (rel === 'eq' && year === y) || (rel === 'ge' && year >= y) || (rel === 'le' && year <= y));
}

const DAYS_RES = [
  /(?:每周|一周|周)[^，,。；;\n]{0,8}?([1-7一二三四五六七])\s*(?:个)?(?:工作)?天/g,
  /([1-7一二三四五六七])\s*天\s*\/\s*周/g,
  /([1-7一二三四五六七])\s*天\s*(?:及)?以上\s*\/?\s*(?:每)?周/g,
];

function maxMatch(res, text, lo, hi) {
  const vals = [];
  for (const re of res) for (const m of norm(text).matchAll(re)) {
    const v = num(m[1]);
    if (v && v >= lo && v <= hi) vals.push(v);
  }
  return vals.length ? Math.max(...vals) : null;
}

export const daysPerWeek = text => maxMatch(DAYS_RES, text, 1, 7);

const MONTHS_RES = [
  /(?:至少|最少|不少于|不低于|连续|保证|实习期|实习时间|实习周期|实习时长)[^，,。；;\n]{0,6}?(\d{1,2}|[一二三四五六七八九十两]{1,2})\s*个?月/g,
  /(\d{1,2}|[一二三四五六七八九十两]{1,2})\s*个月\s*(?:及)?以上/g,
  /^(\d{1,2})个月$/gm,
];

export const months = text => maxMatch(MONTHS_RES, text, 1, 24);

const SALARY_RE = /(\d+(?:\.\d+)?)(?:-(\d+(?:\.\d+)?))?\s*(K|k|元\/天|元\/时|元\/月|元\/周)/;
const WORKDAYS_PER_MONTH = 21.75;

/** 薪资区间下限，折算成日薪和月薪（K）。 */
export function parseSalary(text) {
  const m = SALARY_RE.exec(text || '');
  if (!m) return null;
  const low = parseFloat(m[1]);
  const unit = m[3];
  let daily, monthlyK;
  if (unit === 'K' || unit === 'k') { monthlyK = low; daily = low * 1000 / WORKDAYS_PER_MONTH; }
  else if (unit === '元/月') { monthlyK = low / 1000; daily = low / WORKDAYS_PER_MONTH; }
  else if (unit === '元/周') { daily = low / 5; monthlyK = daily * WORKDAYS_PER_MONTH / 1000; }
  else if (unit === '元/时') { daily = low * 8; monthlyK = daily * WORKDAYS_PER_MONTH / 1000; }
  else { daily = low; monthlyK = low * WORKDAYS_PER_MONTH / 1000; }
  return { text: m[0], daily: Math.round(daily), monthly_k: Number(monthlyK.toFixed(1)) }; // 与 Python round(x, 1) 一致
}

export function sizeFloor(size) {
  let m = /^(\d+)-(\d+)人$/.exec(size || '');
  if (m) return parseInt(m[1], 10);
  m = /^(\d+)人以上$/.exec(size || '');
  return m ? parseInt(m[1], 10) : null;
}

const PRIORITY_TERMS = ['AI', '大模型', 'LLM', 'Agent', '智能体', 'RAG', 'Java', 'Python', '后端', '全栈'];

/** 读 JD 的先后顺序：有实习/校招信号、命中核心词的先读。 */
export function priority(row, campusRe) {
  const title = row.title || '';
  const tags = row.tags || [];
  let score = 0;
  if (tags.some(t => campusRe.test(t))) score += 3;
  if (campusRe.test(title)) score += 2;
  score += PRIORITY_TERMS.filter(t => title.toLowerCase().includes(t.toLowerCase())).length;
  return score;
}
