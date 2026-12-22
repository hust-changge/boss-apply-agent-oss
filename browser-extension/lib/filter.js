// 标题初筛和 JD 规则筛选，移植自 scripts/filter.py。返回剔除原因，便于在工作台核对。
import * as rules from './rules.js';

export function compileRules(cfg) {
  return {
    include: new RegExp(cfg.title_include, 'i'),
    exclude: new RegExp(cfg.title_exclude, 'i'),
    campus: new RegExp(cfg.campus_signals),
    social: new RegExp(cfg.social_tag_pattern),
    shell: new RegExp(cfg.jd_shell_words),
    hard: new RegExp(cfg.jd_hard_reject),
  };
}

/** 只剔除卡片上已经明确冲突的岗位，其余留到读完整 JD 再判断。 */
export function cardRejection(card, lf) {
  if (lf.exclude_inactive_hr === true && rules.hrPriority(card.hr_active) === 0) return 'hr_inactive';
  const salary = rules.norm(card.salary || '').trim();
  const quoted = /^(\d{1,8}(?:\.\d{1,2})?)(?:-(\d{1,8}(?:\.\d{1,2})?))?\s*(K|k|元\/天|元\/时|元\/月|元\/周)(?:·\d+薪)?$/.exec(salary);
  if (quoted) {
    const ceiling = rules.parseSalary((quoted[2] || quoted[1]) + quoted[3]);
    if (ceiling && ceiling.daily < (lf.min_salary_daily || 0)) return 'card_salary_daily';
    if (ceiling && ceiling.monthly_k < (lf.min_salary_monthly_k || 0)) return 'card_salary_monthly';
  }
  const tags = (card.tags || []).map(t => rules.norm(t).trim());
  const allowed = new Set(lf.recruit_types || []);
  if (allowed.size) {
    const head = rules.norm(card.title) + ' ' + tags.join(' ');
    const exclusive = /(?:仅限|只招|仅招)(日常实习|暑期实习|秋招|春招|校招)(?:生)?(?:\s|$)/.exec(head);
    if (exclusive && !allowed.has(exclusive[1]) &&
        ![...rules.recruitTypes(card.title, tags)].some(t => allowed.has(t))) return 'card_recruit_type';
  }
  for (const tag of tags) {
    if (/^[1-7]天\/周$/.test(tag) && lf.max_days_per_week && parseInt(tag[0], 10) > lf.max_days_per_week) {
      return 'card_days_per_week';
    }
    if (/^\d{1,2}个月$/.test(tag) && lf.available_months && parseInt(tag, 10) > lf.available_months) {
      return 'card_months';
    }
  }
  return null;
}

/**
 * 标题初筛。ctx: {sentHrefs:Set, contactedCompanies:Set, excluded:string[]}
 * 返回 null 表示保留，否则返回原因。
 */
export function titleRejection(card, cfg, res, ctx) {
  const t = card.title || '';
  const tags = card.tags || [];
  if (ctx.sentHrefs.has(card.href)) return 'already_sent';
  if (ctx.contactedCompanies.has(card.company)) return 'already_contacted';
  if ((ctx.excluded || []).some(c => c && (card.company || '').includes(c))) return 'excluded_company';
  if (!res.include.test(t)) return 'title_not_target';
  if (res.exclude.test(t)) return 'title_excluded';
  if (tags.some(x => res.social.test(x)) && !(res.campus.test(t) || tags.some(x => res.campus.test(x)))) {
    return 'social_hire_tag';
  }
  return cardRejection(card, cfg.local_filters || {});
}

/** 读完 JD 后的规则判断。返回 {why, extra}，why 为 null 表示通过。 */
export function judge(c, x, cfg, res) {
  const lf = cfg.local_filters || {};
  const jd = rules.norm(x.jd);
  const tags = (c.tags || []).map(t => rules.norm(t));
  const badges = x.badges || [];
  const head = [...tags, ...badges].join(' ');
  const active = x.hr_active || c.hr_active || '';
  const extra = {
    size: x.size || '', jd, salary: x.salary || c.salary || '', badges,
    hr_active: active, hr_priority: rules.hrPriority(active),
  };
  const flags = [];
  const done = why => ({ why, extra });

  if (x.closed) return done('closed');
  if (!jd) return done('empty_jd');
  if (lf.exclude_inactive_hr === true && extra.hr_priority === 0) return done('hr_inactive');

  const floor = lf.min_company_size || 0;
  const lo = rules.sizeFloor(x.size || '');
  if (lo === null) {
    if (lf.unknown_company_size === 'drop') return done('size_unknown');
    flags.push('规模未知');
  } else if (lo < floor) {
    return done(`size<${floor} (${x.size})`);
  }

  let m = res.shell.exec(jd);
  if (m) return done('shell:' + m[0]);
  m = res.hard.exec(jd);
  if (m) return done('hard_req:' + m[0]);

  const types = rules.recruitTypes(c.title, tags, jd, badges);
  extra.recruit_types = [...types].sort();
  const campusHit = res.campus.test(c.title) || tags.some(t => res.campus.test(t)) || res.campus.test(jd);
  const campusTypes = new Set([...types].filter(t => t !== '社招'));
  if (!campusHit && !campusTypes.size) return done('no_campus_signal'); // 硬规则：只投校招 / 实习
  const allowed = new Set(lf.recruit_types || []);
  if (allowed.size && campusTypes.size && ![...campusTypes].some(t => allowed.has(t))) {
    return done('recruit_type:' + [...campusTypes].sort().join('/'));
  }

  const reqs = rules.gradYears(c.title + '\n' + head + '\n' + jd);
  extra.grad_years = reqs.map(([y, r]) => `${y}${r === 'ge' ? '及以后' : r === 'le' ? '及以前' : ''}`);
  const gy = lf.graduation_year;
  if (reqs.length && gy && !rules.gradYearOk(reqs, parseInt(gy, 10))) return done('grad_year:' + extra.grad_years.join('、'));
  if (reqs.length && !gy) flags.push('需核对届别');

  const days = rules.daysPerWeek(head + '\n' + jd);
  extra.days_per_week = days;
  if (days && lf.max_days_per_week && days > parseInt(lf.max_days_per_week, 10)) return done(`days_per_week:${days}`);
  if (days && !lf.max_days_per_week) flags.push('需核对出勤');

  const mon = rules.months(badges.join('\n') + '\n' + jd);
  extra.months = mon;
  if (mon && lf.available_months && mon > parseInt(lf.available_months, 10)) return done(`months:${mon}`);

  const sal = rules.parseSalary(extra.salary);
  extra.salary_parsed = sal;
  const minD = lf.min_salary_daily || 0;
  const minM = lf.min_salary_monthly_k || 0;
  if (sal) {
    if (minD && sal.daily < minD) return done(`salary_daily<${minD} (${sal.text})`);
    if (minM && sal.monthly_k < minM) return done(`salary_monthly<${minM}K (${sal.text})`);
  } else if (minD || minM) {
    flags.push('薪资未知');
  }
  extra.flags = flags;
  return done(null);
}

export const WHY_LABELS = {
  already_sent: '已投递过', already_contacted: '已联系过该公司', excluded_company: '排除的公司',
  title_not_target: '标题不是目标方向', title_excluded: '标题含排除词', social_hire_tag: '社招标签',
  hr_inactive: '招聘者长期未活跃', card_salary_daily: '日薪低于下限', card_salary_monthly: '月薪低于下限',
  card_recruit_type: '招聘类型不符', card_days_per_week: '出勤天数过多', card_months: '实习时长过长',
  closed: '职位已关闭', empty_jd: '没有读到 JD', size_unknown: '公司规模未知', no_campus_signal: '没有实习/校招信号',
  dup_company_this_round: '本轮已有该公司岗位', wrong_city: '城市不符',
};

export function whyLabel(why) {
  if (!why) return '';
  const key = why.split(/[:< ]/)[0];
  const base = WHY_LABELS[key];
  if (base) return why.includes(':') ? `${base}（${why.slice(why.indexOf(':') + 1)}）` : base;
  const map = { size: '公司规模过小', shell: 'JD 含销售/培训类词', hard_req: '硬性要求不符', recruit_type: '招聘类型不符',
    grad_year: '届别不符', days_per_week: '出勤天数过多', months: '实习时长过长', salary_daily: '日薪低于下限',
    salary_monthly: '月薪低于下限' };
  return (map[key] || key) + (why.length > key.length ? `（${why.slice(key.length + 1)}）` : '');
}
