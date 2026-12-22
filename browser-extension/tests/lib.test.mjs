// 离线测试：在 browser-extension 目录运行 npm test
// 规则用例与 tests/test_rules.py 保持一致，保证移植后的判断结果和 Python 版相同。
import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as rules from '../lib/rules.js';
import { compileRules, judge, titleRejection, whyLabel } from '../lib/filter.js';
import { chatEndpoint, keyFor, listModels, modelsEndpoint, presetModels, decodeReply, templateGreeting, validate, aiGreeting, renderTemplate, pickTemplates } from '../lib/greeting.js';
import { replyStats, variantOf, isSentRow, sentOnDay } from '../lib/stats.js';
import { DEFAULT_SETTINGS, SEND_LIMITS, sendPolicy, groupPlan, parseConditions, parseLedgerMarkdown, resolveFilters, searchUrl, withDefaults, fallbackOptions } from '../lib/defaults.js';

const set = s => [...s].sort();

test('硬性学历规则区分「硕士博士」和「仅博士」', () => {
  const pattern = new RegExp(DEFAULT_SETTINGS.jd_hard_reject);
  for (const t of ['计算机相关专业硕士博士学历', '硕士或博士学历', '硕士、博士学历']) assert.equal(pattern.test(t), false, t);
  for (const t of ['要求博士学历', '博士及以上', '硕士博士学历，需3年以上开发经验']) assert.equal(pattern.test(t), true, t);
});

test('招聘类型识别', () => {
  assert.deepEqual(set(rules.recruitTypes('Java后端实习生', ['4天/周'])), ['日常实习']);
  const summer = rules.recruitTypes('AI应用开发暑期实习', []);
  assert.ok(summer.has('暑期实习') && !summer.has('日常实习'));
  const autumn = rules.recruitTypes('后端开发工程师', ['在校/应届'], '2027届秋招，面向应届毕业生');
  assert.ok(autumn.has('秋招') && autumn.has('校招'));
  assert.ok(rules.recruitTypes('Java开发', [], '2026春季校园招聘').has('春招'));
  assert.ok(rules.recruitTypes('大模型工程师', ['经验不限'], '应届⽣及1-3年相关经验均可').has('校招'));
  assert.deepEqual(set(rules.recruitTypes('Java开发工程师', ['3-5年', '本科'], '负责后端')), ['社招']);
});

test('届别', () => {
  assert.deepEqual(rules.gradYears('仅限2026届毕业生'), [[2026, 'eq']]);
  assert.equal(rules.gradYearOk(rules.gradYears('仅限2026届'), 2027), false);
  assert.equal(rules.gradYearOk(rules.gradYears('26届、27届均可'), 2027), true);
  assert.equal(rules.gradYearOk(rules.gradYears('27届及以后'), 2028), true);
  assert.equal(rules.gradYearOk(rules.gradYears('2026年毕业及以前'), 2027), false);
  assert.deepEqual(rules.gradYears('熟悉 Java，3 年以上更佳'), []);
});

test('出勤与时长', () => {
  assert.equal(rules.daysPerWeek('每周至少实习4天'), 4);
  assert.equal(rules.daysPerWeek('5天/周'), 5);
  assert.equal(rules.daysPerWeek('一周出勤五天'), 5);
  assert.equal(rules.daysPerWeek('参与天猫后端开发'), null);
  assert.equal(rules.months('实习期至少6个月'), 6);
  assert.equal(rules.months('能实习三个月以上'), 3);
  assert.equal(rules.months('6个月'), 6);
  assert.equal(rules.months('负责 12 个模块'), null);
});

test('薪资与规模', () => {
  assert.equal(rules.parseSalary('150-200元/天').daily, 150);
  const s = rules.parseSalary('8-12K·13薪');
  assert.equal(s.monthly_k, 8);
  assert.equal(s.daily, Math.round(8000 / 21.75));
  assert.equal(rules.parseSalary('25元/时').daily, 200);
  assert.equal(rules.parseSalary('面议'), null);
  assert.equal(rules.sizeFloor('20-99人'), 20);
  assert.equal(rules.sizeFloor('10000人以上'), 10000);
  assert.equal(rules.sizeFloor(''), null);
});

test('招聘者活跃度', () => {
  assert.equal(rules.hrPriority('在线'), 5);
  assert.equal(rules.hrPriority('刚刚活跃'), 4);
  assert.equal(rules.hrPriority('3日内活跃'), 2);
  assert.equal(rules.hrPriority('近一个月活跃'), 1);
  assert.equal(rules.hrPriority('2个月前活跃'), 0);
  assert.equal(rules.hrPriority('半年前活跃'), 0);
  assert.equal(rules.hrPriority(undefined), 1);
});

test('筛选编码与搜索链接', () => {
  const options = { verified: true, options: {
    jobType: [{ code: '1903', name: '实习' }],
    experience: [{ code: '108', name: '在校生' }, { code: '102', name: '应届生' }],
    salary: [{ code: '403', name: '3-5K' }, { code: '404', name: '5-10K' }],
  } };
  let r = resolveFilters({ experience: ['在校生', '应届生'], jobType: ['实习'] }, options);
  assert.deepEqual(r.params, { jobType: '1903', experience: '108,102' });
  assert.deepEqual(r.warnings, []);
  r = resolveFilters({ experience: ['火星人'] }, options);
  assert.deepEqual(r.params, {});
  assert.equal(r.warnings.length, 1);
  r = resolveFilters({ salary: ['3-5K', '5-10K'] }, options);
  assert.deepEqual(r.params, { salary: '403' });
  assert.ok(r.warnings.length);
  const url = searchUrl('AI实习', '101200100', { experience: '108,102' }, 2);
  assert.ok(url.includes('experience=108,102') && url.includes('page=2') && url.includes('city=101200100'));
  const opts = parseConditions(JSON.stringify({ code: 0, zpData: {
    experienceList: [{ code: 0, name: '不限' }, { code: 108, name: '在校生' }],
    industryList: [{ code: 100000, name: '互联网/AI', subLevelModelList: [{ code: 100020, name: '互联网' }] }],
  } }));
  assert.deepEqual(opts.experience, [{ code: '108', name: '在校生' }]);
  assert.deepEqual(opts.industry.map(o => o.name), ['互联网/AI', '互联网']);
});

test('搜索组：城市 × 关键词 × 模式，去重', () => {
  const s = withDefaults({ queries: ['A', 'B', 'A'], cities: ['武汉', '北京', '火星'] });
  const { groups, warnings } = groupPlan(s, fallbackOptions());
  assert.equal(groups.length, 4);
  assert.ok(groups.every(g => g.params.degree === '203,204'));
  assert.ok(warnings.some(w => w.includes('实习')), '未同步时「实习」类型没有编码，应提示');
});

test('搜索组：忽略未定义的搜索模式', () => {
  const s = withDefaults({ queries: ['A'], cities: ['武汉'] });
  s.search_filters.active_modes = ['manual', '实习'];
  const { groups, warnings } = groupPlan(s, fallbackOptions());
  assert.deepEqual(groups.map(g => g.mode), ['实习']);
  assert.ok(warnings.some(w => w.includes('manual')));
});

const cfg = withDefaults({});
const res = compileRules(cfg);
const ctx = { sentHrefs: new Set(['/job_detail/old.html']), contactedCompanies: new Set(['老公司']), excluded: ['外包'] };
const card = (over = {}) => ({ href: '/job_detail/a.html', title: 'Agent开发实习生', company: '云栈科技', tags: ['4天/周', '本科'], salary: '200-300元/天', ...over });

test('标题初筛', () => {
  assert.equal(titleRejection(card(), cfg, res, ctx), null);
  assert.equal(titleRejection(card({ href: '/job_detail/old.html' }), cfg, res, ctx), 'already_sent');
  assert.equal(titleRejection(card({ company: '老公司' }), cfg, res, ctx), 'already_contacted');
  assert.equal(titleRejection(card({ company: '某某外包' }), cfg, res, ctx), 'excluded_company');
  assert.equal(titleRejection(card({ title: '销售代表' }), cfg, res, ctx), 'title_not_target');
  assert.equal(titleRejection(card({ title: 'AI 销售实习' }), cfg, res, ctx), 'title_excluded');
  assert.equal(titleRejection(card({ title: 'Java开发工程师', tags: ['3-5年'] }), cfg, res, ctx), 'social_hire_tag');
  assert.equal(titleRejection(card({ salary: '100-150元/天' }), cfg, res, ctx), 'card_salary_daily');
  assert.equal(titleRejection(card({ title: '前端全栈开发实习' }), cfg, res, ctx), null);
});

const detail = (over = {}) => ({ jd: '参与 Agent 应用开发，使用 Python 和 LangGraph。日常实习，每周 4 天。', size: '1000-9999人', salary: '200-300元/天', badges: ['4天/周'], ...over });

test('JD 规则筛选', () => {
  let r = judge(card(), detail(), cfg, res);
  assert.equal(r.why, null);
  assert.deepEqual(r.extra.recruit_types, ['日常实习']);
  assert.ok(r.extra.flags.includes('需核对出勤'));
  assert.equal(judge(card(), detail({ closed: true }), cfg, res).why, 'closed');
  assert.equal(judge(card(), detail({ jd: '' }), cfg, res).why, 'empty_jd');
  assert.match(judge(card(), detail({ size: '100-499人' }), cfg, res).why, /^size<500/);
  assert.ok(judge(card(), detail({ size: '' }), cfg, res).extra.flags.includes('规模未知'));
  assert.match(judge(card(), detail({ jd: '日常实习，无责底薪加提成' }), cfg, res).why, /^shell:/);
  assert.match(judge(card(), detail({ jd: '日常实习，要求5年以上开发经验' }), cfg, res).why, /^hard_req:/);
  assert.equal(judge(card({ title: 'Java开发', tags: [] }), detail({ jd: '负责后端接口开发与维护，熟悉 Spring', badges: [] }), cfg, res).why, 'no_campus_signal');
  const cfg2 = withDefaults({ local_filters: { ...cfg.local_filters, graduation_year: 2027 } });
  assert.match(judge(card(), detail({ jd: '日常实习，仅限2026届毕业生' }), cfg2, res).why, /^grad_year/);
  assert.match(judge(card(), detail({ salary: '150-200元/天' }), cfg, res).why, /^salary_daily/);
  assert.equal(whyLabel('size<500 (100-499人)'), '公司规模过小（500 (100-499人)）');
});

const RESUME = `求职方向：AI 应用与 Java 后端开发实习
项目经历：用 Python、LangGraph、RAG 与向量检索开发知识库问答，搭建离线评估流程。
实习经历：参与 Java 接口开发，使用 Spring Boot、MySQL、Redis 和 Kafka。`;

test('本地模板只引用简历和 JD 同时出现的技能', () => {
  const g = templateGreeting({ title: 'Agent 应用开发实习生', company: '云栈科技', jd: '参与企业知识库问答开发，使用 Python 和 LangGraph 编排工作流。' }, RESUME, cfg.greeting);
  assert.ok(g.startsWith('您好，我想申请云栈科技的Agent 应用开发实习生岗位。'));
  assert.ok(g.includes('LangGraph') && g.includes('Python'));
  assert.ok(!g.includes('Kafka'));
  assert.ok(g.length <= 130);
  // 模板里的岗位名不是简历依据：校验会拦下简历里没有的「Agent」，这与 Python 版一致。
  assert.match(validate(g, RESUME, cfg.greeting), /Agent/);
});

test('招呼语校验', () => {
  const ok = '您好，我是控制工程硕士在读，做过知识库问答，用 LangGraph 编排流程并搭建离线评估，希望参与贵司的 AI 应用开发。期待进一步沟通，盼复。';
  assert.equal(validate(ok, RESUME, cfg.greeting), '');
  assert.equal(validate('您好', RESUME, cfg.greeting), '过短');
  assert.match(validate(ok + '我精通各种框架', RESUME, cfg.greeting), /禁用词/);
  assert.match(validate(ok.replace('LangGraph', 'Kubernetes'), RESUME, cfg.greeting), /简历里没有的「Kubernetes」/);
  assert.equal(validate(ok.replace('做过', '做过 3 年'), RESUME, cfg.greeting), '数字缺少简历依据');
  assert.match(validate(ok.replace('期待', '可随时到岗，期待'), RESUME, cfg.greeting), /承诺/);
  assert.match(validate(ok + '作品见 www.example.com', RESUME, { ...cfg.greeting, max_chars: 200 }), /联系方式/);
  // 「求职方向」里的词不算已有经历
  assert.match(validate('您好，我有 AI 应用和 Java 后端经验，也熟悉 Docker 部署，希望参与贵司的后端开发工作，期待进一步沟通，盼复。', RESUME, cfg.greeting), /Docker/);
});

test('AI 接口地址与返回解析', () => {
  assert.equal(chatEndpoint('https://api.deepseek.com'), 'https://api.deepseek.com/chat/completions');
  assert.equal(chatEndpoint('https://api.openai.com'), 'https://api.openai.com/v1/chat/completions');
  assert.equal(chatEndpoint('https://x.com/v1/'), 'https://x.com/v1/chat/completions');
  assert.throws(() => chatEndpoint('http://x.com'));
  assert.deepEqual(decodeReply({ choices: [{ message: { content: '```json\n{"greeting":"hi"}\n```' } }] }), { greeting: 'hi' });
  assert.throws(() => decodeReply({ choices: [{ message: { content: 'not json' } }] }));
});

test('AI 生成：不合格时带原因重写', async () => {
  const replies = [
    '您好，我精通 Kubernetes。',
    '您好，我是控制工程硕士在读，做过知识库问答，用 LangGraph 编排流程并搭建离线评估，希望参与贵司的 AI 应用开发。期待进一步沟通，盼复。',
  ];
  const sent = [];
  const fetchImpl = async (_url, init) => {
    sent.push(JSON.parse(init.body));
    return { ok: true, json: async () => ({ choices: [{ message: { content: JSON.stringify({ greeting: replies.shift() }) } }] }) };
  };
  const settings = withDefaults({ ai: { enabled: true, base_url: 'https://api.deepseek.com', model: 'deepseek-chat', api_key: 'test' } });
  const out = await aiGreeting({ title: 'Agent', company: '云栈', jd: '知识库问答开发' }, RESUME, settings, { fetchImpl });
  assert.equal(out.problem, '');
  assert.ok(out.greeting.includes('LangGraph'));
  assert.equal(sent.length, 2);
  assert.match(sent[1].messages.at(-1).content, /不合格，原因是过短/);
});

test('导入投递台账', () => {
  const md = `# 投递台账\n\n## 2026-12-11 · 2 条\n- 示例甲公司 | java后端实习生 | 武汉·江夏区 | https://www.zhipin.com/job_detail/exampleA.html\n  > 您好……\n- 示例乙公司 | Java开发实习生 | 武汉 | https://www.zhipin.com/job_detail/exampleB.html`;
  const rows = parseLedgerMarkdown(md);
  assert.equal(rows.length, 2);
  assert.deepEqual(rows[0], { company: '示例甲公司', title: 'java后端实习生', loc: '武汉·江夏区', href: '/job_detail/exampleA.html', imported: true });
});

test('自定义模板：填充变量，缺少匹配技能时跳过', () => {
  const job = { title: '后端开发实习生', company: '云栈科技', loc: '武汉·洪山区', jd: '使用 Python 和 MySQL 开发接口' };
  assert.equal(renderTemplate('您好，{公司}的{岗位}在{城市}吗？我有{匹配技能}经验。', job, RESUME),
    '您好，云栈科技的后端开发实习生在武汉吗？我有Python、MySQL经验。');
  assert.equal(renderTemplate('我有{匹配技能}经验', { ...job, jd: '负责销售' , title: '销售' }, RESUME), null);
  // 未知变量保留，交给校验拦下
  const odd = renderTemplate('您好，{公司}，{薪资}可以谈吗，期待进一步沟通。', job, RESUME);
  assert.ok(odd.includes('{薪资}'));
  assert.match(validate(odd, RESUME, cfg.greeting, { minChars: 10 }), /特殊字符/);
  // 默认模板能通过校验
  for (const t of DEFAULT_SETTINGS.greeting.templates) {
    const text = renderTemplate(t.text, job, RESUME);
    assert.equal(validate(text, RESUME, cfg.greeting, { minChars: 10 }), '', t.name);
  }
});

test('自定义模板轮换：先用次数最少的，跳过停用和空模板', () => {
  const list = [{ id: 'a', text: 'A' }, { id: 'b', text: 'B' }, { id: 'c', text: 'C', enabled: false }, { id: 'd', text: ' ' }];
  assert.deepEqual(pickTemplates(list, {}).map(t => t.id), ['a', 'b']);
  assert.deepEqual(pickTemplates(list, { a: 2, b: 1 }).map(t => t.id), ['b', 'a']);
});

test('回复率统计', () => {
  const t0 = Date.parse('2026-12-10T10:00:00+08:00');
  const h = 3600000;
  const rows = [
    { href: '/a', ts: t0, variant: 'ai', variant_name: 'AI 招呼语', query: 'Agent', reply_ts: t0 + 2 * h, replied_at: new Date(t0 + 2 * h).toISOString() },
    { href: '/b', ts: t0, variant: 'ai', query: 'Agent' },
    { href: '/c', ts: t0 + h, variant: 'tpl:t1', variant_name: '模板 A', query: 'Java', reply_ts: t0 + 7 * h, replied_at: new Date(t0 + 7 * h).toISOString() },
    { href: '/d', ts: t0, is_ai: false, sent_at: 'x', query: 'Java' }, // 旧记录，没有 variant
    { href: '/e', imported: true },
    { href: '/f', ts: t0, existing: true },
  ];
  assert.equal(rows.filter(isSentRow).length, 4);
  assert.equal(variantOf(rows[3]).key, 'smart');
  const st = replyStats(rows, { now: t0 + 30 * h });
  assert.equal(st.total.sent, 4);
  assert.equal(st.total.replied, 2);
  assert.equal(st.total.rate, 0.5);
  assert.equal(st.total.medianHours, 4);
  const ai = st.byVariant.find(b => b.key === 'ai');
  assert.deepEqual([ai.sent, ai.replied, ai.label, ai.small], [2, 1, 'AI 招呼语', true]);
  assert.equal(st.byVariant.find(b => b.key === 'tpl:t1').medianHours, 6);
  assert.deepEqual(st.byQuery.map(b => [b.key, b.sent, b.replied]), [['Agent', 2, 1], ['Java', 2, 1]]);
  assert.equal(st.byDay.length, 1);
  assert.equal(st.awaiting, 2);
  assert.equal(replyStats([]).total.sent, 0);
});

test('发送节奏：间隔有下限，每日上限有默认值和封顶', () => {
  assert.deepEqual(sendPolicy({ gap_seconds_min: 0, gap_seconds_max: 0 }),
    { gapMin: SEND_LIMITS.min_gap_seconds, gapMax: SEND_LIMITS.min_gap_seconds, daily: DEFAULT_SETTINGS.send.daily_max });
  assert.deepEqual(sendPolicy({ gap_seconds_min: 40, gap_seconds_max: 20, daily_max: 999 }),
    { gapMin: 40, gapMax: 40, daily: SEND_LIMITS.daily_max_ceiling });
  assert.equal(sendPolicy(withDefaults({ send: { gap_seconds_min: 5 } }).send).gapMin, SEND_LIMITS.min_gap_seconds);
  assert.equal(sendPolicy({ daily_max: '30' }).daily, 30);
});

test('每日计数：只算当天插件发出的，含待核验，不含导入和会话中已有', () => {
  const now = new Date(2026, 11, 15, 18, 0).getTime();
  const today = new Date(2026, 11, 15, 9, 30).getTime();
  const yesterday = new Date(2026, 11, 14, 23, 50).getTime();
  const ledger = [
    { href: '/job_detail/a.html', ts: today, verified: true },
    { href: '/job_detail/b.html', ts: today, verified: false },
    { href: '/job_detail/c.html', ts: yesterday, verified: true },
    { href: '/job_detail/d.html', ts: today, existing: true },
    { href: '/job_detail/e.html', imported: true },
  ];
  assert.equal(sentOnDay(ledger, now), 2);
  assert.equal(sentOnDay([], now), 0);
});

test('智能模板不再兜底成只有一句客套话', () => {
  const g = templateGreeting({ title: '实习生', company: '某公司', jd: '' }, '', { max_chars: 130 });
  assert.notEqual(g, '您好，期待进一步沟通。');
  assert.ok(g.length >= 20, g);
  assert.equal(templateGreeting({ title: '实习生', company: '某公司', jd: '' }, '', { max_chars: 10 }), '');
});

// ---------------- 新移植的功能 ----------------
import { sendWecom, summaryText, validWebhook } from '../lib/notify.js';
import { imageFormat, imageMatches, validateImage, toBase64, fromBase64 } from '../lib/image.js';
import { pageText, tidy, looksScanned } from '../lib/resume.js';
import { analyze, periodStart, runSummary, salaryBand, upsertHistory } from '../lib/analytics.js';

const HOOK = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc-123_X';

test('企业微信：只接受群机器人地址，只推汇总数字', async () => {
  assert.ok(validWebhook(HOOK));
  for (const bad of ['http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=a', 'https://evil.com/?key=a',
    HOOK + '&x=1', 'https://qyapi.weixin.qq.com.evil.com/cgi-bin/webhook/send?key=a']) assert.equal(validWebhook(bad), false, bad);
  const run = { mode: 'auto', status: 'done', stats: { sent: 5, unverified: 1 }, shortlist: [{ company: '保密公司', status: 'SENT' }] };
  const text = summaryText(run);
  assert.match(text, /确认发送 5 条，待核验 1 条/);
  assert.ok(!text.includes('保密公司'));
  assert.equal(summaryText({ ...run, status: 'paused', pausedReason: 'USER_PAUSE' }), '');
  assert.match(summaryText({ ...run, status: 'paused', pausedReason: 'CAPTCHA_STOP' }), /安全验证/);
  assert.equal(summaryText({ ...run, mode: 'manual', status: 'review', shortlist: [] }), '');

  let sentBody = null;
  const ok = await sendWecom(HOOK, 'x'.repeat(600), async (url, init) => {
    sentBody = JSON.parse(init.body);
    assert.equal(init.redirect, 'error');
    return { ok: true, json: async () => ({ errcode: 0 }) };
  });
  assert.equal(ok, true);
  assert.equal(sentBody.text.content.length, 500);
  assert.equal(await sendWecom(HOOK, 'x', async () => ({ ok: true, json: async () => ({ errcode: 93000 }) })), false);
  assert.equal(await sendWecom(HOOK, 'x', async () => { throw new Error('offline'); }), false);
  assert.equal(await sendWecom('https://evil.com', 'x', async () => { throw new Error('不该请求'); }), false);
});

function fakePng(width, height) {
  const chunk = (kind, data) => {
    const out = new Uint8Array(12 + data.length);
    new DataView(out.buffer).setUint32(0, data.length);
    out.set([...kind].map(c => c.charCodeAt(0)), 4);
    out.set(data, 8);
    return out;
  };
  const ihdr = new Uint8Array(13);
  new DataView(ihdr.buffer).setUint32(0, width);
  new DataView(ihdr.buffer).setUint32(4, height);
  const parts = [new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk('IHDR', ihdr), chunk('IDAT', new Uint8Array([1, 2, 3])), chunk('IEND', new Uint8Array())];
  const all = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) { all.set(p, o); o += p.length; }
  return all;
}

test('图片简历：识别 PNG/JPEG 尺寸，拒绝不一致的扩展名和坏文件', () => {
  const png = fakePng(800, 1200);
  assert.deepEqual(imageFormat(png), { mime: 'image/png', width: 800, height: 1200 });
  assert.equal(validateImage('简历.PNG', png).ext, '.png');
  assert.throws(() => validateImage('简历.jpg', png), /不一致/);
  assert.throws(() => validateImage('a.png', png.slice(0, png.length - 12)), /PNG 或 JPEG/);
  assert.throws(() => validateImage('a.png', fakePng(10000, 10000)), /过大/);
  const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xc0, 0x00, 0x11, 0x08, 0x02, 0x58, 0x03, 0x20, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0xff, 0xda, 0x00, 0x02, 0x00, 0xff, 0xd9]);
  assert.deepEqual(imageFormat(jpeg), { mime: 'image/jpeg', width: 800, height: 600 });
  assert.deepEqual(fromBase64(toBase64(png)), png);
});

test('简历文字：按行拼接 PDF 文字块，识别扫描件', () => {
  const items = [
    { str: '张三', transform: [1, 0, 0, 1, 50, 800] }, { str: ' · Python', transform: [1, 0, 0, 1, 90, 800], hasEOL: true },
    { str: '教育经历', transform: [1, 0, 0, 1, 50, 760] }, { str: '华中某大学', transform: [1, 0, 0, 1, 50, 740] },
  ];
  assert.equal(pageText(items), '张三 · Python\n教育经历\n华中某大学');
  assert.equal(tidy('  a \t b \r\n\n\n\nc  '), 'a b\n\nc');
  assert.equal(tidy('AI 应⽤开发，某某⼤学（本科）'), 'AI 应用开发，某某大学（本科）');
  assert.ok(looksScanned(' \n 张三 \n'));
  assert.equal(looksScanned('熟悉 Python、Java，参与过知识库问答系统开发。'.repeat(3)), false);
});

test('结果分析：漏斗、剔除原因、城市、薪资段、按日', () => {
  const run = { id: 'run-1765700000000', mode: 'auto', order: Array(50), cands: Array(20), stats: { jds: 12 }, shortlist: Array(5),
    drops: [{ why: 'size:120' }, { why: 'size:300' }, { why: 'shell' }] };
  const summary = runSummary(run);
  assert.equal(summary.ts, 1765700000000);
  assert.deepEqual(Object.values(summary.drops).sort(), [1, 2]);
  const history = upsertHistory(upsertHistory([], summary), { ...summary, cards: 60 });
  assert.equal(history.length, 1);
  assert.equal(history[0].cards, 60);

  assert.equal(salaryBand('200-300元/天'), '日薪 150–249 元');
  assert.equal(salaryBand('8-12K·13薪'), '月薪 5–9K');
  assert.equal(salaryBand('面议'), '面议');
  assert.equal(salaryBand(''), '未知');

  const now = new Date(2026, 11, 15, 20).getTime();
  const t = new Date(2026, 11, 15, 10).getTime();
  const old = new Date(2026, 10, 1, 10).getTime();
  const ledger = [
    { href: '/a', ts: t, city: '武汉', salary: '200-300元/天', replied_at: '2026-12-15T12:00:00Z' },
    { href: '/b', ts: t, loc: '北京·海淀区', salary: '10-15K' },
    { href: '/c', ts: old, city: '武汉', salary: '150元/天' },
    { href: '/d', imported: true, city: '上海' },
  ];
  const all = analyze({ history: [{ ...summary, ts: t }], ledger, now });
  assert.deepEqual(all.funnel.map(f => f.value), [50, 20, 12, 5, 3, 1]);
  assert.deepEqual(all.city, [{ label: '武汉', value: 2 }, { label: '北京', value: 1 }]);
  assert.equal(all.day.length, 2);
  const today = analyze({ history: [{ ...summary, ts: old }], ledger, period: 'today', now });
  assert.equal(today.runs, 0);
  assert.equal(today.funnel.at(-2).value, 2);
  assert.equal(periodStart('all', now), 0);
});

test('模型列表：按地址给候选，接口列表去掉非对话模型', async () => {
  assert.equal(modelsEndpoint('https://api.deepseek.com/'), 'https://api.deepseek.com/models');
  assert.equal(modelsEndpoint('https://api.openai.com'), 'https://api.openai.com/v1/models');
  assert.equal(modelsEndpoint('https://x.com/v1/chat/completions'), 'https://x.com/v1/models');
  assert.equal(chatEndpoint('https://x.com/v1/chat/completions'), 'https://x.com/v1/chat/completions');
  assert.deepEqual(presetModels('https://api.deepseek.com'), ['deepseek-chat', 'deepseek-reasoner']);
  assert.deepEqual(presetModels('不是地址'), []);
  let seen;
  const fetchImpl = async (url, opt) => { seen = { url, auth: opt.headers.Authorization };
    return { ok: true, json: async () => ({ data: [{ id: 'gpt-4o' }, { id: 'text-embedding-3-small' }, { id: 'whisper-1' }, { id: 'gpt-4o' }] }) }; };
  const list = await listModels({ base_url: 'https://api.openai.com', api_key: 'k' }, { fetchImpl });
  assert.deepEqual(list, ['gpt-4o']);
  assert.equal(seen.url, 'https://api.openai.com/v1/models');
  assert.equal(seen.auth, 'Bearer k');
  await assert.rejects(listModels({ base_url: 'https://api.openai.com', api_key: '' }), /API Key/);
  await assert.rejects(listModels({ base_url: 'https://a.com', api_key: 'k' }, { fetchImpl: async () => ({ ok: false, status: 401 }) }), /401/);
});

test('API Key 只用于填写时的地址：换地址不沿用旧 Key，也不会发出请求', async () => {
  const saved = { base_url: 'https://api.deepseek.com', api_key: 'deepseek-key' };
  // 旧设置没有 key_base：按保存时的地址处理；尾部斜杠和 /chat/completions 视为同一地址
  assert.deepEqual(keyFor(saved, 'https://api.deepseek.com/'), { api_key: 'deepseek-key', key_base: 'https://api.deepseek.com' });
  assert.deepEqual(keyFor(saved, 'https://api.deepseek.com/chat/completions').api_key, 'deepseek-key');
  assert.deepEqual(keyFor(saved, 'https://open.bigmodel.cn/api/paas/v4'), { api_key: '', key_base: '' });
  assert.deepEqual(keyFor(saved, 'https://open.bigmodel.cn/api/paas/v4', ' new-key '),
    { api_key: 'new-key', key_base: 'https://open.bigmodel.cn/api/paas/v4' });
  assert.deepEqual(keyFor({ ...saved, key_base: 'https://api.deepseek.com' }, 'http://bad'), { api_key: '', key_base: '' });
  assert.deepEqual(keyFor({}, 'https://api.deepseek.com'), { api_key: '', key_base: '' });

  // 即使 Key 和地址对不上的设置被传到后台，请求前也会拦下
  let calls = 0;
  const fetchImpl = async () => { calls++; return { ok: true, json: async () => ({ data: [] }) }; };
  const mismatched = { base_url: 'https://open.bigmodel.cn/api/paas/v4', api_key: 'deepseek-key', key_base: 'https://api.deepseek.com', model: 'glm-4-flash' };
  await assert.rejects(listModels(mismatched, { fetchImpl }), /API 地址已更换/);
  const settings = withDefaults({ ai: { enabled: true, ...mismatched } });
  await assert.rejects(aiGreeting({ title: 'Agent', company: '云栈', jd: '知识库问答开发' }, RESUME, settings, { fetchImpl }), /API 地址已更换/);
  assert.equal(calls, 0);
});

test('图片简历：发送时与本批开始时的图片核对', () => {
  assert.equal(imageMatches(undefined, null), true); // 旧任务没有记录
  assert.equal(imageMatches('abc', { digest: 'abc' }), true);
  assert.equal(imageMatches('abc', { digest: 'xyz' }), false);
  assert.equal(imageMatches('abc', null), false);
  assert.equal(imageMatches('', { digest: 'abc' }), false); // 开始时没有图片，中途新加的也不发
});
