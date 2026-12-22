// 默认设置（取自项目根 config.json）、城市码和 BOSS 筛选编码。

export const BASE = 'https://www.zhipin.com';

export const CITIES = {
  全国: '100010000', 北京: '101010100', 上海: '101020100', 广州: '101280100', 深圳: '101280600',
  杭州: '101210100', 武汉: '101200100', 成都: '101270100', 重庆: '101060100', 长沙: '101180100',
  南京: '101190100', 西安: '101110100', 厦门: '101230200', 福州: '101230100', 南昌: '101240100',
  南宁: '101300100', 海口: '101310100', 昆明: '101290100', 贵阳: '101260100',
};

export const FILTER_LABELS = {
  jobType: '求职类型', experience: '工作经验', degree: '学历要求', salary: '薪资待遇',
  scale: '公司规模', stage: '融资阶段', industry: '公司行业',
};
export const SINGLE_FILTERS = new Set(['salary']);

// 未经本机核实的兜底编码；在工作台点「从 BOSS 同步筛选项」后会被覆盖。
export const FALLBACK_FILTERS = {
  experience: [['108', '在校生'], ['102', '应届生'], ['101', '经验不限'], ['103', '1年以内'],
    ['104', '1-3年'], ['105', '3-5年'], ['106', '5-10年'], ['107', '10年以上']],
  degree: [['209', '初中及以下'], ['208', '中专/中技'], ['206', '高中'], ['202', '大专'],
    ['203', '本科'], ['204', '硕士'], ['205', '博士']],
  salary: [['402', '3K以下'], ['403', '3-5K'], ['404', '5-10K'], ['405', '10-20K'], ['406', '20-50K'], ['407', '50K以上']],
  scale: [['301', '0-20人'], ['302', '20-99人'], ['303', '100-499人'], ['304', '500-999人'],
    ['305', '1000-9999人'], ['306', '10000人以上']],
  stage: [['801', '未融资'], ['802', '天使轮'], ['803', 'A轮'], ['804', 'B轮'], ['805', 'C轮'],
    ['806', 'D轮及以上'], ['807', '已上市'], ['808', '不需要融资']],
  jobType: [],
  industry: [],
};

export function fallbackOptions() {
  const options = {};
  for (const [k, v] of Object.entries(FALLBACK_FILTERS)) options[k] = v.map(([code, name]) => ({ code, name }));
  return { verified: false, fetched_at: null, options };
}

/** 把 BOSS conditions.json 的 zpData 展平成 {类别: [{code, name}]}。 */
export function parseConditions(body) {
  const data = typeof body === 'string' ? JSON.parse(body) : body;
  const zp = data && data.zpData;
  if (!zp || typeof zp !== 'object') throw new Error(`接口没有返回 zpData（code=${data && data.code}）`);
  const keys = { jobTypeList: 'jobType', experienceList: 'experience', degreeList: 'degree', salaryList: 'salary',
    scaleList: 'scale', stageList: 'stage', industryList: 'industry' };
  const flatten = items => {
    const out = [];
    for (const it of items || []) {
      if (!it || typeof it !== 'object') continue;
      const code = String(it.code ?? '').trim();
      const name = String(it.name ?? '').trim();
      if (code && code !== '0' && name && name !== '不限') out.push({ code, name });
      out.push(...flatten(it.subLevelModelList));
    }
    const seen = new Set();
    return out.filter(o => !seen.has(o.code) && seen.add(o.code));
  };
  const options = {};
  for (const [k, cat] of Object.entries(keys)) if (k in zp) options[cat] = flatten(zp[k]);
  if (!Object.values(options).some(v => v.length)) throw new Error('接口返回里没有可识别的筛选项');
  return options;
}

/** {experience: ['在校生']} -> {params: {experience: '108'}, warnings} */
export function resolveFilters(selected, filterOptions) {
  const params = {};
  const warnings = [];
  for (const cat of Object.keys(FILTER_LABELS)) {
    const names = ((selected || {})[cat] || []).filter(Boolean);
    if (!names.length) continue;
    const table = new Map((filterOptions.options[cat] || []).map(o => [o.name, String(o.code)]));
    let codes = [];
    for (const n of names) {
      if (table.has(n)) codes.push(table.get(n));
      else warnings.push(`${FILTER_LABELS[cat]}「${n}」没有对应的 BOSS 编码，未拼进搜索链接`);
    }
    if (SINGLE_FILTERS.has(cat) && codes.length > 1) {
      warnings.push(`${FILTER_LABELS[cat]}在 BOSS 只能单选，只用第一项「${names[0]}」`);
      codes = codes.slice(0, 1);
    }
    if (codes.length) params[cat] = codes.join(',');
  }
  return { params, warnings };
}

export function searchUrl(query, cityCode, params = {}, page = 1) {
  const q = new URLSearchParams({ query, city: cityCode, ...params });
  if (page > 1) q.set('page', String(page));
  return `${BASE}/web/geek/job?` + q.toString().replace(/%2C/g, ',');
}

/** 和原工作台一样：城市 × 关键词 × 模式，去重后的搜索组。 */
export function groupPlan(settings, filterOptions) {
  const sf = settings.search_filters;
  const groups = [];
  const warnings = [];
  const seen = new Set();
  const known = (sf.active_modes || []).filter(m => sf.modes[m]);
  for (const m of sf.active_modes || []) if (!sf.modes[m]) warnings.push(`未知的搜索模式「${m}」，已忽略`);
  const modes = known.length ? known : [''];
  for (const mode of modes) {
    const selected = mode ? { ...sf.common, ...(sf.modes[mode] || {}) } : { ...sf.common };
    const { params, warnings: w } = resolveFilters(selected, filterOptions);
    warnings.push(...w.map(x => `[${mode || '默认'}] ${x}`));
    const sig = Object.keys(params).sort().map(k => `${k}=${params[k]}`).join('&');
    for (const query of settings.queries) {
      for (const city of settings.cities) {
        const code = CITIES[city];
        if (!code) continue;
        const key = `${query}|${code}|1` + (sig ? `|${sig}` : '');
        if (seen.has(key)) continue;
        seen.add(key);
        groups.push({ key, query, city, code, mode, params });
      }
    }
  }
  return { groups, warnings };
}

export const DEFAULT_SETTINGS = {
  queries: ['AI应用开发实习', '大模型应用开发实习', 'Agent开发实习', 'AI全栈实习', 'LLM应用开发实习', 'RAG实习',
    'Java后端实习', 'Python后端开发实习', '后端开发实习'],
  cities: ['武汉', '北京', '上海', '深圳', '杭州', '广州'],
  search_filters: {
    modes: { 实习: { jobType: ['实习'] }, '校招/秋招': { experience: ['在校生', '应届生'] } },
    active_modes: ['实习'],
    common: { degree: ['本科', '硕士'], salary: [], scale: ['500-999人', '1000-9999人', '10000人以上'], stage: [], industry: [] },
  },
  title_include: 'AI|人工智能|大模型|LLM|Agent|智能体|RAG|算法应用|后端|服务端|全栈|Java|Python|Golang|Go开发|研发|开发工程师|软件开发',
  title_exclude: '销售|客服|管培|运营|实施|售前|售后|讲师|老师|教师|主播|电话|兼职|日结|测试|运维|标注|数据录入|前端(?!.*全栈)|iOS|安卓|Android|嵌入式|硬件|PLC|电气|产品经理|产品助理|设计师|漫剧|编剧|编导|训练师|玩法设计|抽卡|试玩广告|技术支持|招聘(?!.*开发)',
  campus_signals: '实习|在校|应届|校招|27届|28届|2027届|2028届|研一|研二|研三|在读|应届生可投|实习生|日常实习|暑期实习',
  social_tag_pattern: '^(1-3年|3-5年|5-10年|10年以上|\\d+年以上)$',
  jd_shell_words: '无责底薪|提成|带薪培训|轮岗|包住|免费住宿|日结|完工结|底薪\\+|电话邀约|招生|课程顾问',
  jd_hard_reject: '(?<!实习)(?:[3-9]|十)年以上(?:相关|工作|开发)?经验|(?<!硕士)(?<!硕士[、/或及和])博士(?:学历|及以上)',
  local_filters: {
    recruit_types: ['日常实习', '暑期实习'],
    graduation_year: null,
    max_days_per_week: null,
    available_months: null,
    min_salary_daily: 200,
    min_salary_monthly_k: 0,
    min_company_size: 500,
    unknown_company_size: 'review',
    exclude_inactive_hr: false,
  },
  one_job_per_company_per_round: true,
  exclude_companies: [],
  greeting: {
    target_chars: 100, max_chars: 130, banned_phrases: ['主导', '精通'],
    required_tone: '正式书面语，结尾如「期待进一步沟通，盼复。」',
    // 不用 AI 时的文案来源：smart = 内置智能模板；custom = 轮流使用下面启用的自定义模板。
    source: 'smart',
    templates: [
      { id: 't1', name: '模板 A：技能匹配', enabled: true,
        text: '您好，我对{公司}的{岗位}很感兴趣，简历中有{匹配技能}相关经历，希望有机会进一步沟通。' },
      { id: 't2', name: '模板 B：简短询问', enabled: true,
        text: '您好，看到{公司}在招{岗位}，我对这个方向很感兴趣，想进一步了解岗位情况，期待您的回复。' },
    ],
  },
  // attach_image：文字招呼确认发出后，再在同一会话附一张图片简历（需先在设置里准备图片）。
  send: { max_per_run: 20, gap_seconds_min: 30, gap_seconds_max: 90, daily_max: 60, attach_image: false },
  // 企业微信群机器人：任务结束或需要人处理时推送汇总数字。
  notify: { enabled: false, webhook_url: '' },
  pace: { nav_seconds: 8, detail_seconds: 6, max_groups: 12, jd_per_batch: 30 },
  ai: { enabled: false, base_url: 'https://api.deepseek.com', model: 'deepseek-chat', api_key: '', key_base: '', prompt: '', timeout_seconds: 60 },
};

// 发送节奏的硬下限：界面和后台都按这里收紧，旧设置里的 0 秒间隔也会被抬到下限。
export const SEND_LIMITS = { min_gap_seconds: 15, daily_max_ceiling: 150 };

/** 实际生效的发送间隔和每日上限。 */
export function sendPolicy(send = {}) {
  const lo = Math.max(SEND_LIMITS.min_gap_seconds, Number(send.gap_seconds_min) || 0);
  const hi = Math.max(lo, Number(send.gap_seconds_max) || 0);
  const daily = Math.min(SEND_LIMITS.daily_max_ceiling, Math.max(1, Math.floor(Number(send.daily_max) || DEFAULT_SETTINGS.send.daily_max)));
  return { gapMin: lo, gapMax: hi, daily };
}

/** 读出的设置缺字段时用默认值补齐（两层合并）。 */
export function withDefaults(saved) {
  const out = structuredClone(DEFAULT_SETTINGS);
  for (const [k, v] of Object.entries(saved || {})) {
    if (v && typeof v === 'object' && !Array.isArray(v) && out[k] && typeof out[k] === 'object' && !Array.isArray(out[k])) {
      out[k] = { ...out[k], ...v };
    } else if (v !== undefined) {
      out[k] = v;
    }
  }
  return out;
}

/** 从《投递台账.md》提取已投递的链接和公司，用于跨轮去重。 */
export function parseLedgerMarkdown(text) {
  const rows = [];
  for (const line of String(text || '').split('\n')) {
    const m = /^-\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.*?)\s*\|\s*(https:\/\/www\.zhipin\.com)?(\/job_detail\/[\w.~-]+\.html)/.exec(line);
    if (m) rows.push({ company: m[1].trim(), title: m[2].trim(), loc: m[3].trim(), href: m[5], imported: true });
  }
  return rows;
}
