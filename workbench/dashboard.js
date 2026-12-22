'use strict';

// Page navigation, settings and the live readout. All mutations use app.js's
// serialized command path, with an explicit, separate authorization to send.
const Dashboard = (() => {
  const pages = {
    settings: ['统一设置', '逐项完成设置，保存后去投递工作台开始。'],
    run: ['投递工作台', '检查本轮设置，选择投递方式。'],
    analytics: ['结果分析', '按时间、批次或岗位条件查看投递结果，点击图表查看对应明细。'],
  };
  const validPage = name => Object.hasOwn(pages, name);
  let newTask = false;
  let lastId;
  let reuseKey = '';
  let focusKey = '';
  let pipelineKey = '';
  let listKey = '';
  let checkKey = '';
  let ticker = null;

  function navigation() {
    for (const key of Object.keys(pages)) byId(key + '-page').hidden = page !== key;
    for (const item of document.querySelectorAll('.primary-nav button')) {
      if (item.dataset.page === page) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    }
    byId('run-actions').hidden = page !== 'run';
    byId('stage-title').textContent = pages[page][0];
    byId('stage-description').textContent = pages[page][1];
    document.title = pages[page][0] + ' · 投递助手';
    const connected = model?.session?.connected;
    byId('session-pill').textContent = isDemo() ? '示例账号' : connected ? 'BOSS 已连接' : '检查连接';
    byId('session-pill').dataset.tone = connected && !isDemo() ? 'good' : 'neutral';
  }

  function loadPreferences(prefs) {
    if (!prefs) return;
    byId('reuse-run').checked = false;
    byId('authorize').checked = false;
    launchMode = prefs.mode;
    byId('default-mode').value = prefs.mode;
    byId('gap-min').value = prefs.gapMin;
    byId('gap-max').value = prefs.gapMax;
    byId('jd-concurrency').value = prefs.jdConcurrency ?? 3;
    byId('ai-concurrency').value = prefs.aiConcurrency ?? 1;
    byId('queue-limit').value = prefs.queueLimit ?? 3;
    byId('exclude-companies').value = prefs.excludeCompanies.join('\n');
    byId('prefer-image').checked = prefs.attachImage;
    if (prefs.error) showNotice(prefs.error, 'error');
  }

  function settingsPayload() {
    return {
      cities: readCities(), queries: readQueries(), ...readFilters(),
      maxSend: Number(byId('max-send').value),
      gapMin: byId('gap-min').valueAsNumber, gapMax: byId('gap-max').valueAsNumber,
      jdConcurrency: byId('jd-concurrency').valueAsNumber,
      aiConcurrency: byId('ai-concurrency').valueAsNumber,
      queueLimit: byId('queue-limit').valueAsNumber,
      mode: byId('default-mode').value, attachImage: byId('prefer-image').checked,
      excludeCompanies: byId('exclude-companies').value.split('\n').map(c => c.trim()).filter(Boolean),
    };
  }

  function launchPayload() {
    const payload = settingsPayload();
    const pool = model.app.reusablePool;
    if (!isDemo() && pool && byId('reuse-run').checked && !byId('reuse-run').disabled) {
      payload.reuseRun = pool.id;
    }
    return payload;
  }

  function setLaunch(open) {
    newTask = open;
    byId('reuse-run').checked = false;
    byId('authorize').checked = false;
    render();
    if (open) jump('launch-panel');
  }

  // Settings show one section at a time; the checklist on the left is the menu.
  const settingsTabs = ['stage-account', 'stage-resume', 'stage-screen', 'strategy', 'stage-ai'];
  let settingsTab = settingsTabs[0];
  function tabOf(node) {
    return settingsTabs.find(id => byId(id).contains(node));
  }
  function showTab(id) {
    settingsTab = id;
    for (const tab of settingsTabs) byId(tab).hidden = tab !== id;
    markTab();
  }
  function markTab() {
    for (const item of byId('setup-list').querySelectorAll('.setup-item')) {
      if (tabOf(byId(item.dataset.target)) === settingsTab) item.setAttribute('aria-current', 'step');
      else item.removeAttribute('aria-current');
    }
  }
  function jump(id) {
    const target = byId(id);
    const tab = tabOf(target);
    if (tab) {
      if (page !== 'settings') go('settings', false);
      showTab(tab);
    }
    if (target.tagName === 'DETAILS') target.open = true;
    if (tab && settingsTabs.includes(id)) window.scrollTo(0, 0);
    else target.scrollIntoView({block: 'start'});
  }
  function invalid(message, id) {
    showNotice(message, 'error');
    byId('settings-help').textContent = message;
    jump(id);
  }

  async function saveAll(openRun) {
    if (savingAll || pendingAction || isDemo() || !model?.csrf) return;
    const prefs = settingsPayload();
    if (!byId('filter-form').reportValidity()) return;
    if (!prefs.cities.length || !prefs.queries.length || prefs.queries.length > 20)
      return invalid('请选择城市并填写 1–20 个岗位关键词。', 'stage-screen');
    if (prefs.gapMax < prefs.gapMin) return invalid('最长间隔不能短于最短间隔。', 'strategy');
    if (aiDirty && !byId('ai-form').reportValidity()) return;
    if (resumeDirty && !byId('resume-text').value.trim()) return invalid('请填写简历正文或撤销修改。', 'text-fold');
    if (profileDirty && resumeDirty) return invalid('简历与档案都已修改，请先保存或撤销档案编辑，再保存简历。', 'profile-fold');
    if ((aiDirty || profileDirty || resumeDirty) && !confirmChange()) return;
    savingAll = true;
    let warning = '';
    try {
      if (aiDirty && !await perform('ai/config', aiPayload(), '正在保存模型与通知…', '', () => {
        syncAi();
        invalidateDrafts();
      })) return;
      if (resumeDirty) {
        const result = await saveResume({name: byId('resume-name').value.trim() || '我的简历', text: byId('resume-text').value.trim()});
        if (!result) return;
        if (result.imageError) warning = '图片生成失败。' + result.imageError;
        if (result.parseError) warning += '个人档案提取失败，请检查模型设置。';
      } else if (profileDirty) {
        const profile = Object.fromEntries(profileKeys.map(k => [k, byId('profile-' + k).value.trim()]));
        if (!await perform('resume/profile', {profile}, '正在保存档案…', '', resumeUpdated)) return;
      }
      const result = await perform('settings', prefs, '正在保存投递设置…', '已保存下一轮设置。', () => {
        preferencesDirty = false;
        filtersLoaded = false;
        bossFiltersKey = '';
        initFilters();
        // Do not touch an existing paused task's attachment choice or a manual preview.
        byId('auto-image').checked = Boolean(model.image && model.app.settings.attachImage);
        byId('authorize').checked = false;
      });
      if (!result) return;
      if (warning) showNotice('设置已保存。' + warning, 'wait');
      else if (openRun) {
        go('run');
        if (model.run?.phase === 'ended') setLaunch(true);
      }
      else byId('notice').scrollIntoView({block: 'nearest'});
    } finally {
      savingAll = false;
      updateControls();
    }
  }

  function checkList() {
    const cfg = model?.ai;
    const min = byId('gap-min'), max = byId('gap-max');
    const validRange = !byId('strategy').querySelector(':invalid') && min.valueAsNumber <= max.valueAsNumber;
    const ready = [
      ['stage-account', 'BOSS 账号', model?.session?.connected ? '已连接' : '检查连接', Boolean(model?.session?.connected)],
      ['stage-resume', '简历', resumeDirty ? '待保存' : resumeAvailable() ? '已保存' : '去上传', resumeAvailable() && !resumeDirty],
      ['image-panel', '简历图片', !byId('prefer-image').checked ? '默认不附图' : model?.image ? '已就绪' : '待生成', !byId('prefer-image').checked || Boolean(model?.image)],
      ['stage-screen', '求职偏好', readCities().length + ' 城市 / ' + readQueries().length + ' 词', Boolean(readCities().length && readQueries().length)],
      ['strategy', '投递策略', byId('default-mode').value === 'auto' ? '自动投递' : '手动审核', validRange],
      ['stage-ai', 'AI 与通知', aiDirty ? '待保存' : !cfg?.enabled ? '本地模板' : cfg.has_key ? '已配置' : '缺少密钥', !aiDirty && (!cfg?.enabled || cfg.has_key)],
    ].filter(([id]) => id !== 'image-panel' || !byId(id).hidden);
    const key = JSON.stringify(ready);
    if (key === checkKey) return;
    checkKey = key;
    byId('setup-list').replaceChildren(...ready.map(([id, name, detail, ok]) => {
      const b = make('button', 'setup-item');
      b.type = 'button';
      b.dataset.ready = String(ok);
      b.dataset.target = id;
      b.append(make('span', '', name), make('small', '', detail));
      b.addEventListener('click', () => jump(id));
      return b;
    }));
    markTab();
  }

  function controls(busy, flowBusy, suspended) {
    const demo = isDemo();
    const dirty = draftChanged() || preferencesDirty;
    byId('settings-lock').hidden = demo || !(suspended || flowBusy);
    byId('profile-label').textContent = profileDirty ? '待保存' : hasProfile() ? '已提取' : '可选';
    byId('prefer-image-wrap').hidden = demo || !model?.app?.imageSupported;
    byId('prefs-badge').textContent = demo ? '演示' : dirty ? '待保存' : model?.app?.settings?.saved ? '已保存' : '本机';
    byId('prefs-badge').dataset.tone = dirty ? 'wait' : 'good';
    for (const id of ['save-all','save-and-run']) byId(id).disabled = busy || demo || savingAll;
    for (const element of byId('filter-form').elements) {
      if (element.id !== 'refresh-filters') element.disabled = demo || busy || savingAll;
    }
    byId('settings-help').textContent = demo ? '演示模式不修改真实设置。' :
      model?.app?.settings?.error || (dirty ? '有更改尚未保存。保存设置不会启动投递。' : '设置仅在本机保存。请在投递工作台启动任务。');
    if (page === 'settings') checkList();
    if (!model) return;
    const pool = !demo && !flowBusy && !suspended ? model.app.reusablePool : null;
    const key = JSON.stringify(pool);
    const reuse = byId('reuse-run');
    if (key !== reuseKey) {
      reuseKey = key;
      if (reuse.checked) {
        byId('authorize').checked = false;
        byId('auto-button').disabled = true;
      }
      reuse.checked = false;
      byId('reuse-choice').hidden = !pool;
      if (pool) {
        byId('reuse-title').textContent = `复用已采集的 ${pool.pool} 个岗位（已搜 ${pool.done}/${pool.total} 组）`;
        byId('reuse-note').textContent = `${pool.createdAt} · 24 小时内的相同搜索。勾选后先按本轮条件筛选已有岗位，再按需搜索剩余组合。未勾选时从头采集。`;
      }
    }
    reuse.disabled = !pool || busy || dirty || savingAll;
    const auto = launchMode === 'auto';
    for (const btn of document.querySelectorAll('[data-mode]')) {
      btn.setAttribute('aria-pressed', String(btn.dataset.mode === launchMode));
      btn.disabled = busy;
    }
    byId('collect-button').hidden = auto || demo;
    byId('auto-button').hidden = !auto;
    byId('authorize').closest('label').hidden = !auto;
    if (!auto) byId('auto-image-choice').hidden = true;
    byId('quick-check').hidden = demo || model.session.connected;
    byId('quick-check').disabled = busy || flowBusy;
    if (!demo && (dirty || savingAll || model.app.settings.error)) {
      byId('auto-button').disabled = byId('collect-button').disabled = true;
      byId('collect-help').textContent = '请在统一设置中保存修改后再开始。';
    }
    if (!auto && demo) byId('collect-help').textContent = '直接在下方选择示例岗位，核对文案后模拟发送。';
  }

  function facts(id, pairs) {
    byId(id).replaceChildren(...pairs.filter(([,v]) => v !== undefined && v !== '').map(([label, value]) => {
      const item = make('div');
      item.append(make('dt', '', label), make('dd', '', String(value)));
      return item;
    }));
  }
  function formatGap({gapMin, gapMax}) {
    if (!Number.isFinite(gapMin) || !Number.isFinite(gapMax)) return undefined;
    return gapMin === 0 && gapMax === 0 ? '无间隔' : gapMin + '–' + gapMax + ' 秒';
  }
  function formatTime(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60].map(v => String(v).padStart(2, '0')).join(':');
  }

  function searchProgress(run) {
    const search = run.search;
    const panel = byId('search-panel');
    panel.hidden = !search?.total || isDemo();
    if (panel.hidden) return;
    const {total, done, city, query, mode, etaSeconds, batchSize} = search;
    const active = search.active && run.phase === 'collecting';
    const finished = run.phase === 'ended' || run.local_review || (run.phase === 'done' && !run.canFetchMore);
    const meter = byId('search-progress');
    meter.max = total;
    meter.value = done;
    byId('search-count').textContent = `列表搜索　${done} / ${total} 组 · ${Math.floor(100 * done / total)}%`;
    byId('search-eta').textContent = done >= total ? '已完成全部搜索'
      : finished ? `已停止，剩余 ${total - done} 组未搜索`
      : Number.isFinite(etaSeconds) && etaSeconds > 0 ? '仅列表搜索预计还需 ' + formatTime(Math.ceil(etaSeconds))
      : active ? '正在估算剩余列表搜索时间' : '暂时无法估算剩余搜索时间';
    const topic = [mode, query, city].filter(Boolean).join(' · ');
    byId('search-topic').textContent = topic ? (active ? '正在搜索　' : '最近搜索　') + topic : '按城市、关键词及搜索模式分组';
    byId('search-batch').textContent = !finished && done < total && batchSize ? `每批最多搜索 ${batchSize} 组` : '';
  }

  function pipelineStage(name, queue, jobs, running, average) {
    const group = make('div', 'pipeline-stage');
    const info = make('div', 'pipeline-info');
    info.append(make('strong', '', name));
    if (queue) info.append(make('span', 'subtle', queue));
    if (average !== undefined) info.append(make('span', 'subtle',
      '平均耗时 ' + (Number.isFinite(average) ? average.toFixed(1) + ' 秒' : '—')));
    const lanes = make('div', 'pipeline-lanes');
    jobs.forEach((job, i) => {
      const row = make('div', 'pipeline-lane');
      const active = running && job;
      if (active) row.classList.add('active');
      const detail = job && formatDetails(job.company, job.title);
      row.append(make('span', 'lane-label', '通道 ' + (i + 1)),
        make('span', '', detail || (active ? '处理中' : '空闲')));
      if (active && Number.isFinite(job.startedAt)) {
        const clock = make('span', 'lane-time');
        clock.dataset.started = job.startedAt;
        row.append(clock);
      }
      lanes.append(row);
    });
    group.append(info, lanes);
    return group;
  }

  function pipelineProgress(pipeline, running) {
    const panel = byId('pipeline-panel');
    panel.hidden = !pipeline;
    if (!pipeline) return;
    const key = JSON.stringify([pipeline, running]);
    if (key === pipelineKey) return;
    pipelineKey = key;
    const {readers, writers, sender, filtering, waitingJD, waitingAI, waitingSend, queueLimit, avgJD, avgSend} = pipeline;
    panel.replaceChildren(
      pipelineStage('读取 JD', '待读取 ' + waitingJD, readers, running, avgJD),
      pipelineStage('实时筛选', pipeline.lastFilter
        ? formatDetails('上次' + pipeline.lastFilter.result, pipeline.lastFilter.company) : '', [filtering], running),
      pipelineStage('生成招呼语', '待生成 ' + waitingAI, writers, running),
      pipelineStage('单通道发送', `待发送 ${waitingSend} / ${queueLimit}`, [sender], running, avgSend),
    );
    updateLaneTimes();
  }

  function updateLaneTimes() {
    const now = Date.now() / 1000;
    for (const clock of byId('pipeline-panel').querySelectorAll('.lane-time')) {
      const elapsed = formatTime(now - Number(clock.dataset.started));
      if (clock.textContent !== elapsed) clock.textContent = elapsed;
    }
  }

  function progress(run) {
    if (!model) return;
    if (lastId !== run?.id) {
      lastId = run?.id;
      newTask = false;
      byId('reuse-run').checked = false;
      listKey = focusKey = pipelineKey = '';
    }
    const prefs = model.app.settings;
    const auto = run?.auto;
    const running = flowRunning();
    const complete = ['done','ended'].includes(run?.phase);
    const showNew = Boolean(run && (complete || manualReady() || (run.phase === 'error' && !run.canResume)));
    if (!showNew || isDemo()) newTask = false;
    byId('run-page').dataset.launch = newTask ? 'new' : 'current';
    byId('open-launch').hidden = !showNew || isDemo();
    byId('open-launch').textContent = newTask ? '返回本轮' : '新建任务';
    byId('ended-launch').hidden = run?.phase !== 'ended' || newTask || isDemo();
    byId('launch-panel').hidden = Boolean(run && !(showNew && newTask) && !(isDemo() && !running));
    const counts = run?.counts || {};
    const label = pipelineRunning() ? '自动投递中' : phaseLabels[run?.phase]?.[0] || '准备就绪';
    const config = run?.settings || auto || run?.manual || prefs;
    const cfg = auto?.settings;
    const words = config.queries || [];
    const preview = words.slice(0,3).join('、') + (words.length > 3 ? '等 ' + words.length + ' 个关键词' : '');
    const stages = [label, auto?.batch ? '已组建 ' + auto.batch + ' 批' : '', (config.cities || []).join('、'),
      preview].filter(Boolean);
    const launching = newTask || !run;
    byId('stage-description').textContent = launching ? pages.run[1] : stages.join('　·　');
    for (const key of ['pool','details','candidates','eligible','queued']) byId('jd-' + key).textContent = counts[key] || 0;
    byId('sent-total').textContent = (isDemo() ? counts.simulated : counts.sent) || 0;
    byId('sent-label').textContent = isDemo() ? '模拟完成' : '文字已确认';
    byId('uncertain-total').textContent = counts.uncertain || 0;
    byId('remaining-label').textContent = Number.isFinite(counts.remaining) && (!complete || run.canFetchMore)
      ? counts.remaining + ' 个可补采' : '已读取详情';
    byId('pic-total').textContent = counts.images || 0;
    byId('pic-detail').textContent = '待核验 ' + (counts.imageUncertain || 0) + ' · 跳过 ' + (counts.imageSkipped || 0);
    const limit = cfg?.max_send ?? run?.runLimit ?? (run ? model.app.sendCap : prefs.maxSend);
    const currentImg = Boolean(remainingImageDigest(run));
    const proposed = currentImg && !auto?.imageDigest;
    const imageNote = launching ? (launchMode === 'manual' ? '以逐批确认为准' : imageChoice('auto').imageDigest ? '文字 + 图片' : '仅文字')
      : isDemo() ? '不发送附件' : !auto ? '以逐批确认为准' : proposed ? '继续后附图' : currentImg ? '文字 + 图片' : '仅文字';
    byId('run-config-title').textContent = launching ? '投递设置' : '本轮设置';
    const settings = launching ? prefs : config;
    const automatic = launching ? launchMode === 'auto' : Boolean(auto);
    const pipeline = auto && !isDemo() && run.pipeline;
    const showConcurrency = automatic && !isDemo() && (launching || pipeline);
    facts('run-facts', [
      ['投递方式', automatic ? '自动投递' : '手动审核'],
      ['模型', isDemo() ? '本地演示' : aiActive() ? model.ai.model : '本地模板'],
      ['简历', model.resume?.name || '待上传'],
      ['投递上限', (launching ? prefs.maxSend : limit) + ' 个岗位'],
      ['间隔', formatGap(settings)],
      ['并发数', showConcurrency && settings.jdConcurrency
        ? `JD ${settings.jdConcurrency} · AI ${settings.aiConcurrency}` : undefined],
      ['待发送队列上限', showConcurrency ? settings.queueLimit : undefined],
      ['发送内容', imageNote],
    ]);
    facts('launch-facts', [
      ['工作城市', prefs.cities.join('、') || '请先选择'], ['岗位关键词', prefs.queries.join('、') || '请先填写'],
      ['本轮上限', prefs.maxSend + ' 个岗位'], ['间隔', formatGap(prefs)],
    ]);
    const recent = allCandidates().filter(c => c.delivery_status || c.status === '演示完成')
      .sort((a,b) => (b.eventTime || b.sent_at || '').localeCompare(a.eventTime || a.sent_at || '')).slice(0,6);
    byId('recent-panel').hidden = !recent.length;
    const key = JSON.stringify(recent);
    if (key !== listKey) {
      listKey = key;
      byId('recent-rows').replaceChildren(...recent.map(c => {
        const row = make('div', 'recent-item');
        const info = make('div');
        info.append(make('strong','',c.company), make('p', 'subtle', formatDetails(c.title, c.loc)));
        const badge = make('span', 'role-status', normalizedStatus(c));
        badge.dataset.tone = resultTone(c);
        const state = make('div');
        state.append(badge);
        appendImageStatus(state, c);
        row.append(info, state);
        return row;
      }));
    }
    pipelineProgress(pipeline, running);
    if (!run) return;
    searchProgress(run);
    const used = counts.processed ?? 0;
    byId('limit-used').textContent = '投递名额　' + used + ' / ' + limit + ' 个岗位';
    byId('limit-progress').max = limit || 1;
    byId('limit-progress').value = used;
    const remaining = run.remainingCap ?? Math.max(0, limit - used);
    const reserved = pipeline ? `，其中已预留 ${pipeline.reserved} 个。读取 JD 时预留，筛选未通过即释放` : '';
    byId('limit-note').textContent = isDemo() ? '演示数据不计入真实投递统计。'
      : complete && !run.canFetchMore ? '本轮已处理 ' + used + ' 个岗位，文字确认发送 ' + (counts.sent || 0) + ' 条。'
      : `剩余名额 ${remaining} 个${reserved}。已进入发送流程的失败、跳过和待核验也占用名额。`;
    byId('run-duration').textContent = Number.isFinite(run.elapsed) ? '运行 ' + formatTime(run.elapsed) : '';
    freshness();
    const attempts = (counts.sent || 0) + (counts.failed || 0) + (counts.uncertain || 0);
    const efficiency = [];
    if (attempts && !isDemo()) {
      efficiency.push('文字确认率 ' + ((counts.sent || 0) / attempts * 100).toFixed(1) + '%');
      if (run.elapsed >= 60) efficiency.push('平均每小时确认 ' + (3600 * (counts.sent || 0) / run.elapsed).toFixed(1) + ' 条');
    }
    byId('run-efficiency').textContent = efficiency.join(' · ');
    byId('run-issues').hidden = isDemo() || !(counts.uncertain || counts.imageUncertain || counts.failed);
    for (const [id, n, label] of [['text',counts.uncertain,'文字待核验'], ['image',counts.imageUncertain,'图片待核验'],
                                 ['failed',counts.failed,'发送失败']]) {
      const button = byId('issue-' + id);
      button.hidden = !n;
      button.textContent = label + ' ' + (n || 0) + ' →';
    }
    const a = run.action || {};
    const labels = ['采集岗位', '读取 JD', '条件筛选', '生成文案', '发送文字'];
    if (currentImg || a.stage === 'image') labels.push('发送图片');
    const step = ({collect:0,titles:0,details:1,rules:2,writing:3,check:3,open:4,continue:4,draft:4,echo:4,
      image:5,gap:4,result:4,demo:4})[a.stage] ?? ({collecting:0,selecting:2,review:2,generating:3,sending:4})[run.phase];
    const priorStage = run.blocked && (auto || run.manual)?.stage === 'select' ? 1 :
      ({collect:0,select:2,send:4})[(auto || run.manual)?.stage];
    const index = run.phase === 'ended' ? -1 : run.phase === 'done' ? labels.length : step ?? priorStage;
    byId('progress-steps').hidden = Boolean(pipeline) || run.phase === 'ended';
    byId('progress-steps').replaceChildren(...labels.map((label,i) => {
      const node = make('li', i < index ? 'passed' : i === index ? 'current' : '');
      node.append(make('b','', i < index ? '✓' : i + 1),make('span','',label));
      return node;
    }));
    const container = byId('focus-job');
    container.hidden = !running || !a.label || (run.search && a.stage === 'collect');
    ticker = Number.isFinite(a.remaining) ? Date.now() + a.remaining * 1000 : null;
    if (container.hidden) { focusKey = ''; return; }
    const item = a.href && allCandidates().find(c => (c.href || '').split('?')[0] === a.href);
    const job = item || a;
    const id = JSON.stringify([a.stage,job]);
    if (focusKey !== id) {
      focusKey = id;
      const heading = make('div','row-heading');
      heading.append(make('strong','',a.label),make('span','countdown'));
      container.replaceChildren(heading);
      if (job.title || job.company) container.append(make('h3','',formatDetails(job.company,job.title)));
      const meta = formatDetails(job.loc,job.salary,recruiterActivity(job));
      if (meta) container.append(make('p','subtle',meta));
      if (job.greeting) container.append(make('p','focus-copy',job.greeting));
      if (job.jd) {
        const details = make('details');
        details.append(make('summary','','展开岗位 JD'), make('p','candidate-jd',job.jd));
        container.append(details);
      }
    }
    countdown();
  }

  function freshness() {
    const stale = syncErrorShown || Date.now() - lastSync > 8000;
    const label = byId('run-sync');
    label.textContent = (stale ? '数据可能已过期 · 上次同步 ' : '同步于 ') +
      new Date(lastSync).toTimeString().slice(0,8);
    label.dataset.stale = String(stale);
    byId('run-retry-sync').hidden = !stale;
    return !stale;
  }

  function countdown() {
    if (page !== 'run' || !model?.run || !freshness()) return;
    if (!byId('pipeline-panel').hidden) updateLaneTimes();
    const target = byId('focus-job').querySelector('.countdown');
    if (!target) return;
    const seconds = Math.ceil((ticker - Date.now()) / 1000);
    target.textContent = ticker && seconds > 0 ? seconds + ' 秒' : '';
  }

  function bind() {
    byId('run-retry-sync').addEventListener('click', refresh);
    byId('issue-text').addEventListener('click', () => window.showRunIssue({status:'待核验'}));
    byId('issue-image').addEventListener('click', () => window.showRunIssue({image:'图片待核验'}));
    byId('issue-failed').addEventListener('click', () => window.showRunIssue({status:'发送失败'}));
    for (const el of document.querySelectorAll('[data-anchor]')) el.addEventListener('click', () => {
      go('settings',false);
      jump(el.dataset.anchor);
    });
    for (const btn of document.querySelectorAll('[data-mode]')) btn.addEventListener('click', () => {
      launchMode = btn.dataset.mode;
      byId('authorize').checked = false;
      render();
    });
    byId('quick-check').addEventListener('click', () => byId('check-login').click());
    byId('save-all').addEventListener('click', () => saveAll(false));
    byId('save-and-run').addEventListener('click', () => saveAll(true));
    byId('auto-image').addEventListener('change', () => {
      byId('authorize').checked = false;
      progress(model.run);
      updateControls();
    });
    byId('open-launch').addEventListener('click', () => setLaunch(!newTask));
    byId('ended-launch').addEventListener('click', () => setLaunch(true));
    byId('reuse-run').addEventListener('change', () => {
      byId('authorize').checked = false;
      updateControls();
    });
    document.addEventListener('invalid', event => {
      const tab = tabOf(event.target);
      if (tab && tab !== settingsTab && !byId(settingsTab).querySelector(':invalid')) showTab(tab);
      for (let node = event.target.parentElement; node; node = node.parentElement) {
        if (node.tagName === 'DETAILS') node.open = true;
      }
    },true);
    showTab(settingsTab);
    setInterval(countdown, 500);
  }
  return {bind, jump, validPage, loadPreferences, navigation, progress, controls, saveAll, launchPayload};
})();
