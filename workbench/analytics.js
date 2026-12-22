'use strict';

// Keep the report query local to this page. The server filters the complete ledger,
// independent of the recent-history window in /api/state.
(() => {
  const $ = id => document.getElementById('an-' + id);
  const root = () => document.getElementById('analytics-page');
  const node = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = 'an-' + cls;
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const button = (cls, text, onClick) => {
    const b = node('button', cls, text);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
  };
  const fields = {city: '城市', status: '处理结果', image: '图片状态', reason: '未投原因',
    direction: '岗位方向', salary: '薪资区间', reply: '回复状态', replySource: '回复来源', variant: '招呼语类型'};
  const labels = {...fields, funnel: '转化阶段', day: '记录日期'};
  const chartNames = {status: '岗位处理结果', reason: '未发送或未确认的原因', image: '简历图片结果',
    funnel: '投递转化漏斗', city: '城市分布', direction: '岗位方向分布', salary: '薪资分布', reply: '招聘方回复状态'};
  const panes = {overview: ['status', 'reason'], flow: ['funnel', 'image'],
    jobs: ['city', 'direction', 'salary'], trend: ['day'],
    replies: ['reply', 'rate_variant', 'rate_direction', 'rate_city']};
  const defaults = () => ({run: 'all', period: 'all', page: 1, pageSize: 20});
  const dateStr = (offset = 0) => {
    const d = new Date();
    d.setDate(d.getDate() + offset);
    return [d.getFullYear(), ...[d.getMonth()+1, d.getDate()].map(n => String(n).padStart(2, '0'))].join('-');
  };
  const number = n => Number(n || 0).toLocaleString('zh-CN');
  const rate = (n, d) => d ? (n / d).toLocaleString('zh-CN', {style: 'percent', maximumFractionDigits: 1}) : '—';
  const runName = id => String(id || '').replace(/^run-(?:workbench-)?(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)-/, '$1/$2/$3 $4:$5:$6 · ');
  let query = defaults(), pane = 'overview', data = null, demo = false;
  let context, signature, timer, stamp = 0, version = 0, loaded = -1;
  let pending = false, queued = false, exporting = false;
  let lastRows, lastCharts;
  let scanning = false, scanTimer = null;
  const valid = () => query.period !== 'custom' || (query.start && query.end && query.start <= query.end);
  const visible = () => !root().hidden && !document.hidden;

  function init() {
    // This template is static. Always insert user and job content via textContent.
    root().innerHTML = `
      <div class="an-panel an-filters">
        <div class="an-row">
          <div class="an-segments" id="an-periods" role="group" aria-label="统计周期">
            <button type="button" data-period="all">全部时间</button>
            <button type="button" data-period="today">今天</button>
            <button type="button" data-period="7d">近 7 天</button>
            <button type="button" data-period="30d">近 30 天</button>
            <button type="button" data-period="custom">自定义</button>
          </div>
          <div class="an-actions">
            <span id="an-sync" class="an-note" role="status"></span>
            <button type="button" id="an-refresh" class="button button-secondary">刷新</button>
            <button type="button" id="an-export" class="button button-primary" disabled>导出筛选结果 ↓</button>
          </div>
        </div>
        <div class="an-actions" id="an-range" hidden>
          <input type="date" id="an-start" aria-label="开始日期"><span>至</span><input type="date" id="an-end" aria-label="结束日期">
        </div>
        <div class="an-controls">
          <select id="an-run" aria-label="任务轮次"></select>
          <input id="an-q" type="search" maxlength="100" placeholder="搜索公司或岗位" aria-label="搜索公司或岗位">
          <select id="an-city" aria-label="城市"></select>
          <select id="an-status" aria-label="处理结果"></select>
          <select id="an-image" aria-label="图片状态"></select>
          <button type="button" id="an-more" class="an-link" aria-controls="an-extra" aria-expanded="false">更多筛选</button>
          <button type="button" id="an-reset" class="an-link">重置</button>
        </div>
        <div class="an-controls" id="an-extra" hidden>
          <select id="an-reason" aria-label="未投原因"></select>
          <select id="an-direction" aria-label="岗位方向"></select>
          <select id="an-salary" aria-label="薪资区间"></select>
          <select id="an-reply" aria-label="回复状态"></select>
          <select id="an-replySource" aria-label="回复来源"></select>
          <select id="an-variant" aria-label="招呼语类型"></select>
        </div>
        <div id="an-chips" class="an-actions" hidden></div>
        <div class="an-row" id="an-scanner" hidden>
          <div>
            <strong>HR 回复识别</strong>
            <span id="an-scan-result" class="an-note" role="status"></span>
            <p class="an-note">只检查 BOSS 消息页当前会话中已加载的消息，不切换联系人，不保存聊天正文。开启后约每 15 秒检查一次，离开结果分析即停止。</p>
          </div>
          <div class="an-actions">
            <button type="button" id="an-scan" class="button button-secondary">检查当前会话</button>
            <button type="button" id="an-watch" class="button button-secondary" aria-pressed="false">开启自动识别</button>
          </div>
        </div>
        <p id="an-feedback" role="alert" hidden></p>
      </div>
      <div id="an-summary" class="an-panel" aria-label="统计概览"></div>
      <div id="an-content" hidden>
        <div class="an-row">
          <div class="an-segments" id="an-panes" role="group" aria-label="选择图表">
            <button type="button" data-pane="overview">投递结果</button>
            <button type="button" data-pane="flow">转化与图片</button>
            <button type="button" data-pane="jobs">岗位分布</button>
            <button type="button" data-pane="trend">每日趋势</button>
            <button type="button" data-pane="replies">回复分析</button>
          </div>
          <span class="an-note">点击图表，查看对应岗位</span>
        </div>
        <div id="an-charts"></div>
        <div class="an-panel">
          <div class="an-row"><h2 id="an-title" tabindex="-1">岗位明细</h2>
            <span id="an-selected" class="an-note"></span></div>
          <div id="an-table" tabindex="0" role="region" aria-label="岗位明细，可左右滚动">
            <table><thead><tr>
              <th>公司 / 岗位</th><th>城市 / 薪资</th><th>招呼语</th><th>处理结果</th>
              <th>图片</th><th>原因</th><th>回复</th><th>时间</th><th>操作</th>
            </tr></thead><tbody id="an-records"></tbody></table>
          </div>
          <div class="an-row an-pagination">
            <select id="an-size" aria-label="每页条数"><option value="20">每页 20 条</option><option value="50">每页 50 条</option><option value="100">每页 100 条</option></select>
            <div class="an-actions">
              <button type="button" id="an-prev" class="button button-secondary">上一页</button>
              <span id="an-pages"></span>
              <button type="button" id="an-next" class="button button-secondary">下一页</button>
            </div>
          </div>
        </div>
      </div>
      <dialog id="an-detail" aria-labelledby="an-detail-title"></dialog>`;
    $('periods').addEventListener('click', e => {
      if (!e.target.dataset.period) return;
      query.period = e.target.dataset.period;
      if (query.period === 'custom') {
        query.start = $('start').value || dateStr(-6);
        query.end = $('end').value || dateStr();
      } else {
        delete query.start;
        delete query.end;
      }
      delete query.day;
      change();
    });
    $('panes').addEventListener('click', e => {
      if (!e.target.dataset.pane || !data) return;
      pane = e.target.dataset.pane;
      drawCharts();
    });
    for (const key of ['run', 'start', 'end', ...Object.keys(fields)]) {
      $(key).onchange = () => { query[key] = $(key).value; change(); };
    }
    $('q').oninput = e => {
      query.q = $('q').value.trim();
      if (!e.isComposing) change(260);
    };
    $('q').oncompositionend = () => { query.q = $('q').value.trim(); change(260); };
    $('more').onclick = () => {
      $('extra').hidden = !$('extra').hidden;
      $('more').setAttribute('aria-expanded', String(!$('extra').hidden));
      $('more').textContent = $('extra').hidden ? '更多筛选' : '收起筛选';
    };
    $('reset').onclick = () => {
      query = defaults();
      $('q').value = '';
      change();
    };
    $('size').onchange = () => { query.pageSize = Number($('size').value); change(); };
    for (const [name, delta] of [['prev', -1], ['next', 1]]) {
      $(name).onclick = () => {
        query.page += delta;
        change(0, true);
        $('title').scrollIntoView({block: 'start'});
      };
    }
    $('refresh').onclick = () => change(0, true);
    $('export').onclick = download;
    $('scan').onclick = scan;
    $('watch').onclick = () => {
      if (scanTimer !== null) return stopWatch();
      scanTimer = setInterval(scan, 15000);
      $('watch').setAttribute('aria-pressed', 'true');
      $('watch').textContent = '停止自动识别';
      scan();
    };
    window.addEventListener('pagehide', stopWatch);
    $('detail').addEventListener('close', () => $('detail').replaceChildren());
  }

  function stopWatch() {
    if (scanTimer === null) return;
    clearInterval(scanTimer);
    scanTimer = null;
    $('watch').setAttribute('aria-pressed', 'false');
    $('watch').textContent = '开启自动识别';
    $('scan-result').textContent = '已停止自动识别';
  }
  window.stopReplyWatch = stopWatch;
  window.showRunIssue = filter => {
    go('analytics');
    query = {...defaults(), run: 'current', ...filter};
    $('q').value = '';
    pane = filter.image ? 'flow' : 'overview';
    change();
  };

  function scanControls() {
    $('scanner').hidden = demo;
    const reason = model.app.version < 15 ? '请重启工作台服务以启用识别。'
      : !model.session?.connected ? '请先在统一设置中检查登录。'
      : flowRunning() || model.app.filters?.status === 'loading' ? '正在使用浏览器，已暂停识别。'
      : !model.stats.sent ? '暂无已确认发送记录。' : '';
    $('scan').disabled = scanning || !!reason;
    $('watch').disabled = scanTimer === null && $('scan').disabled;
    if (reason || $('scan-result').dataset.blocked === 'yes') $('scan-result').textContent = reason;
    $('scan-result').dataset.blocked = reason ? 'yes' : '';
  }

  async function scan() {
    if (demo || root().hidden || pendingAction || scanning || $('scan').disabled) return;
    const before = context;
    const watching = scanTimer;
    scanning = true;
    scanControls();
    $('scan-result').textContent = '正在核对会话…';
    try {
      const {status} = await call('reply-scan', {});
      if (before !== context || root().hidden) return;
      if (status === 'matched') change(0, true);
      if (watching !== scanTimer) return;
      const message = {
        matched:'已记录一条新回复', already:'此岗位已记录回复', dismissed:'已手动撤销，保留原判断',
        no_match:'未找到可确认的回复，请核对公司并加载原招呼语', no_chat:'请在 BOSS 消息页打开一个会话',
        ambiguous:'存在多个可能的会话或岗位，请人工核对', blocked:'请先登录或完成平台验证',
        busy:'正在使用浏览器，已暂停识别', disconnected:'请先检查登录', empty:'暂无已确认发送记录',
      }[status] || '无法读取消息页，请检查浏览器连接或权限';
      $('scan-result').textContent = new Date().toTimeString().slice(0, 8) + ' · ' + message;
    } catch (error) {
      if (before === context && watching === scanTimer) $('scan-result').textContent = error.message;
    } finally {
      scanning = false;
      scanControls();
    }
  }

  function selectOptions(select, pairs, value) {
    const key = JSON.stringify(pairs);
    if (select.dataset.key !== key) {
      select.replaceChildren(...pairs.map(([v, text]) => new Option(text, v)));
      select.dataset.key = key;
    }
    select.value = value;
  }

  function controls() {
    const runs = [['all', demo ? '演示任务' : '全部轮次']];
    if (data?.currentRun) runs.push(['current', '本轮任务']);
    for (const id of data?.runs || []) runs.push([id, runName(id)]);
    selectOptions($('run'), runs, query.run);
    for (const key of Object.keys(fields)) {
      const values = new Set(data?.options[key] || []);
      if (query[key]) values.add(query[key]);
      selectOptions($(key), [['', '全部' + fields[key]], ...[...values].map(v => [v,v])], query[key] || '');
    }
    for (const b of $('periods').children) b.setAttribute('aria-pressed', String(b.dataset.period === query.period));
    $('range').hidden = query.period !== 'custom';
    if (!$('range').hidden) {
      $('start').value = query.start;
      $('end').value = query.end;
    }
    $('size').value = query.pageSize;
    const chips = Object.entries(labels).filter(([k]) => query[k]).map(([k,label]) =>
      button('chip', label + ' · ' + query[k] + ' ×', () => { delete query[k]; change(); }));
    $('chips').replaceChildren(...chips);
    $('chips').hidden = !chips.length;
  }

  function feedback(message) {
    $('feedback').hidden = !message;
    $('feedback').textContent = message;
  }

  function change(delay = 0, keepPage = false) {
    if (!keepPage) query.page = 1;
    version++;
    clearTimeout(timer);
    controls();
    feedback(valid() ? '' : '请选好起止日期，结束日期应不早于开始日期。');
    $('sync').textContent = valid() ? '正在更新…' : '保留上次结果';
    lockActions();
    if (valid()) timer = setTimeout(load, delay);
  }

  function lockActions() {
    const stale = !data || loaded !== version;
    $('export').disabled = stale || exporting || !data.total;
    $('prev').disabled = stale || query.page <= 1;
    $('next').disabled = stale || data.page * data.pageSize >= data.total;
    $('refresh').disabled = pending;
  }

  async function load() {
    if (!visible() || !valid()) return;
    if (pending) { queued = true; return; }
    const revision = version;
    pending = true;
    lockActions();
    try {
      const response = await call('analytics', {...query});
      if (revision !== version || response.demo !== demo) return;
      data = response;
      query.page = data.page;
      loaded = revision;
      controls();
      showSummary();
      drawCharts();
      showTable();
      feedback('');
      $('sync').textContent = (demo ? '演示数据 · ' : '') + '已更新 ' + new Date().toTimeString().slice(0, 8);
    } catch (error) {
      if (revision === version) {
        $('sync').textContent = data ? '保留上次结果' : '';
        feedback(error.message || '统计加载失败，请刷新。');
      }
    } finally {
      pending = false;
      stamp = Date.now();
      lockActions();
      if (queued) { queued = false; clearTimeout(timer); timer = setTimeout(load, 0); }
    }
  }

  function showSummary() {
    const s = data.summary;
    const metric = (title, value, sub, color) => {
      const box = node('div', 'metric');
      const n = node('strong', null, value);
      if (color) n.className = 'an-' + color;
      box.append(node('span', null, title), n, node('small','note',sub));
      return box;
    };
    const m = node('div','metrics');
    m.append(
      metric('采集岗位', number(s.pool), '已获 JD ' + number(s.details)),
      metric('通过筛选', number(s.candidates), 'AI 已撰写 ' + (s.aiWritten == null ? '—' : number(s.aiWritten))),
      metric('文字已确认', number(s.sent), '失败 ' + number(s.failed) + ' · 待核验 ' + number(s.uncertain), 'accent'),
      metric('文字成功率', rate(s.sent, s.attempts), '尝试 ' + number(s.attempts) + ' 个岗位'),
      metric('图片已确认', number(s.imageConfirmed), '跳过 ' + number(s.imageSkipped) + ' · 待核验 ' + number(s.imageUncertain), 'good'),
      metric('回复率', rate(s.replied, s.sent), '已回复 ' + number(s.replied) + ' · 自动识别 ' + number(s.autoReplied)));
    const help = node('details','help');
    help.open = Boolean($('summary').querySelector('[open]'));
    help.append(node('summary', null, '查看统计口径'),
      node('p', null, '同一轮按岗位链接去重。文字成功率按全文回显确认数除以文字尝试数计算，尝试数包括已确认、失败和待核验。跳过及会话中已有全文单独记录。图片单独核验，文字成功不代表已读。'),
      node('p', null, '通过筛选按进入候选列表的岗位数统计。AI 已撰写包括尚未发送的文案。回复率为已识别或手动标记的回复数除以文字确认数，分母为零时显示横线。仅统计当前筛选范围，未加载的会话可能漏记。日期按发送或处理时间，缺失时采用轮次日期。超时提醒仅针对发送时间明确的岗位。'));
    $('summary').replaceChildren(m, help);
    if (s.timedReplies) {
      const minutes = s.medianReplyMinutes;
      const duration = minutes < 1 ? '不足 1 分钟' : minutes < 60
        ? Math.round(minutes) + ' 分钟' : (minutes / 60).toFixed(1) + ' 小时';
      $('summary').append(node('p','help', '回复用时中位数 ' + duration + ' · 仅统计有明确时间的 ' +
        number(s.timedReplies) + ' 条回复'));
    }
    if (s.awaiting) {
      $('summary').append(button('link', '超过 24 小时未回复 · ' + number(s.awaiting) + ' 条 →',
        () => narrow('reply', '超过 24 小时未回复')));
    }
    $('content').hidden = data.total === 0;
    if (!data.total) $('summary').append(node('p','empty', (data.runs?.length || data.currentRun)
      ? '没有符合条件的岗位，请调整筛选条件。' : '暂无投递记录。开始任务后即可查看本轮结果。'));
  }
  function narrow(key, value) {
    query[key] = query[key] === value ? '' : value;
    change();
  }

  function bars(key, items) {
    const card = node('div', 'panel');
    const heading = node('div','row');
    const field = key.startsWith('rate_') ? key.slice(5) : '';
    heading.append(node('h2', null, field ? fields[field] + '回复率' : chartNames[key]));
    const hint = field ? '已回复 / 已确认，样本少时仅供参考' : {direction:'按首次命中关键词', salary:'按报价下限', city:'按采集城市',
      funnel:'同一轮内按岗位去重', reason:'仅统计有原因的岗位'}[key];
    if (hint) heading.append(node('span','note',hint));
    const list = node('div', 'bars');
    list.dataset.chart = key;
    const high = field ? 1 : items.reduce((n, i) => Math.max(n, i.value), 1);
    for (const item of items) {
      const b = button('bar', '', () => {
        if (field) query.status = '已发送';
        narrow(field || key, item.label);
      });
      b.setAttribute('aria-pressed', String(query[field || key] === item.label));
      b.disabled = !field && !item.value;
      const track = node('span','track');
      const fill = node('span','fill');
      fill.style.width = (field ? item.replied / item.sent : item.value / high) * 100 + '%';
      fill.dataset.tone = tone(item.label);
      track.append(fill);
      const value = field ? item.replied + ' / ' + item.sent + ' · ' + rate(item.replied,item.sent) : number(item.value);
      b.title = item.label + ' · ' + value;
      b.append(node('span','label',item.label), track, node('strong', null, value));
      list.append(b);
    }
    card.append(heading, list);
    if (!items.length) list.append(node('p', 'empty', '当前范围暂无相关记录'));
    return card;
  }

  function trend(items) {
    const card = node('div', 'panel');
    card.append(node('h2', null, '每日确认发送趋势'), node('p','note','按有记录的日期展示。选择日期可查看当日全部岗位。'));
    const points = items.filter(i => /^\d{4}-\d{2}-\d{2}$/.test(i.label));
    if (!points.length) {
      card.append(node('p', 'empty', '当前范围没有可用日期'));
      return card;
    }
    const scroller = node('div', 'timeline');
    const path = node('div', 'plot');
    path.style.minWidth = Math.max(1, points.length) * 70 + 'px';
    const high = points.reduce((n,i) => Math.max(n, i.value), 1);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 ' + points.length * 2 + ' 100');
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.setAttribute('aria-hidden', 'true');
    const line = document.createElementNS(svg.namespaceURI, 'polyline');
    line.setAttribute('vector-effect','non-scaling-stroke');
    line.setAttribute('points',points.map((p,i) => [i*2+1, (1 - p.value/high)*100].join(',')).join(' '));
    svg.append(line);
    path.append(svg);
    for (const p of points) {
      const b = button('point', '', () => narrow('day',p.label));
      b.setAttribute('aria-pressed', String(query.day === p.label));
      b.title = p.label + ' · 确认发送 ' + number(p.value);
      const dot = node('strong', null, number(p.value));
      dot.style.bottom = (p.value/high*114) + 38 + 'px';
      b.append(dot, node('span', null, p.label.slice(5)));
      path.append(b);
    }
    scroller.append(path);
    card.append(scroller);
    requestAnimationFrame(() => { scroller.scrollLeft = scroller.scrollWidth; });
    return card;
  }

  function drawCharts() {
    if (!data) return;
    for (const b of $('panes').children) b.setAttribute('aria-pressed',String(b.dataset.pane === pane));
    const view = JSON.stringify([pane, query, data.charts]);
    if (view === lastCharts) return;
    lastCharts = view;
    $('charts').replaceChildren(...panes[pane].map(k => k === 'day'
      ? trend(data.charts.day || []) : bars(k, data.charts[k] || [])));
  }

  function tone(text) {
    if (['已发送','图片已确认','已回复','演示完成','文字已确认'].includes(text)) return 'good';
    if (/失败/.test(text)) return 'bad';
    if (/待核验/.test(text)) return 'warn';
    return 'neutral';
  }

  function badge(text) {
    const label = node('span','badge',text || '未知');
    label.dataset.tone = tone(text);
    return label;
  }

  function showTable() {
    const {page, pageSize, total, rows} = data;
    $('title').textContent = '岗位明细 · ' + number(total) + ' 条';
    $('pages').textContent = '第 ' + page + ' / ' + Math.max(1,Math.ceil(total/pageSize)) + ' 页';
    $('selected').textContent = [query.funnel,query.day,query.status,query.reason,query.reply,query.replySource,query.variant].filter(Boolean).join(' · ');
    const key = JSON.stringify(rows);
    if (lastRows === key) return;
    lastRows = key;
    $('records').replaceChildren(...rows.map(r => {
      const tr = node('tr');
      const cell = (...args) => {
        const td = node('td');
        td.append(...args);
        tr.append(td);
        return td;
      };
      cell(node('b',null,r.company || '未知公司'), node('small','note',r.title || '未知岗位'));
      cell(r.city || '未知', node('small','note',r.salary || '未知'));
      cell(r.is_ai ? 'AI 文案' : r.greeting ? '普通文案' : '—');
      cell(badge(r.status));
      cell(badge(r.image));
      const why = r.reason || '—';
      cell(why).title = why;
      cell(badge(r.reply || (r.replied ? '已回复' : '—')), node('small','note',r.replySource || ''));
      const [day, time] = String(r.time || '未知').split(' ');
      cell(day, node('small', 'note', time || ''));
      cell(button('link', '详情', () => showDetail(r)));
      return tr;
    }));
    if ($('table').dataset.page !== String(page)) {
      $('table').dataset.page = String(page);
      $('table').scrollTop = 0;
    }
  }

  function showDetail(r) {
    const dialog = $('detail');
    const title = node('h2', null, [r.company, r.title].filter(Boolean).join(' · ') || '岗位详情');
    title.id = 'an-detail-title';
    const head = node('div','row');
    const close = button('link','关闭', () => dialog.close());
    close.autofocus = true;
    head.append(title, close);
    const body = node('div', 'body');
    const list = node('dl','facts');
    const details = [['任务轮次',runName(r.run)],['记录时间',r.time],['采集城市',r.city],['命中关键词',r.direction],
      ['薪资',r.salary],['HR 活跃度',r.hr_active],
      ['处理结果',r.status],['图片结果',r.image],['回复状态',r.reply || '—'],['回复来源',r.replySource || '—']];
    if (r.replyTime) details.push(['回复时间',r.replyTime]);
    for (const [label,value] of details) {
      list.append(node('dt',null,label), node('dd',null,value === 0 ? 0 : value || '未知'));
    }
    body.append(list);
    for (const [heading,text] of [['未投原因',r.reason],['处理说明',r.detail !== r.status && r.detail !== r.reason && r.detail],
      ['招呼语',r.greeting],['岗位描述',r.jd]]) {
      if (text) body.append(node('h3',null,heading), node('p',null,text));
    }
    const actions = node('div','actions');
    if (r.replied) body.append(node('p','note','取消标记后，自动识别不会再覆盖此岗位的手动判断。'));
    const url = !demo && r.href && jobLink(r.href);
    if (url) {
      const a = node('a','link','查看 BOSS 原帖 ↗');
      a.href = url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      actions.append(a);
    }
    if (!demo && r.run && r.href && r.delivery_status === 'sent') {
      const mark = button('mark', r.replied ? '取消回复标记' : '标记招聘方已回复', async () => {
        if (demo || mark.disabled) return;
        mark.disabled = true;
        const done = await perform('reply-status', {run:r.run, href:r.href, replied:!r.replied},
          '正在更新本机台账…', r.replied ? '已取消回复标记。' : '回复已标记。');
        if (done) { dialog.close(); change(0, true); }
        else {
          mark.disabled = false;
          mark.textContent = '更新未成功，点此重试';
        }
      });
      mark.classList.add('button','button-primary');
      actions.append(mark);
    }
    dialog.replaceChildren(head,body,actions);
    dialog.showModal();
  }

  async function download() {
    if (exporting || loaded !== version || !data?.total) return;
    const revision = version;
    exporting = true;
    lockActions();
    $('export').textContent = '正在导出…';
    try {
      const result = await call('analytics', {...query, export:true});
      if (revision !== version || demo !== result.demo || !visible()) return;
      if (typeof result.csv !== 'string') throw new Error('没有可导出的岗位。');
      const file = new Blob(['\ufeff',result.csv], {type:'text/csv;charset=utf-8;'});
      const a = node('a');
      a.href = URL.createObjectURL(file);
      a.download = (demo?'演示':'') + '投递分析-' + dateStr() + '.csv';
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 2000);
      $('sync').textContent = '已导出 ' + number(result.total) + ' 条';
    } catch (error) {
      if (revision === version) feedback('导出失败。' + error.message);
    } finally {
      exporting = false;
      $('export').textContent = '导出筛选结果 ↓';
      lockActions();
    }
  }

  window.renderAnalytics = (state, force = false) => {
    if (!state || !root()) return;
    if (!$('sync')) init();
    const nextDemo = state.run?.mode === 'demo';
    const id = JSON.stringify([state.csrf, nextDemo, state.run?.id]);
    if (context !== id) {
      // Different accounts, runs and demos never share rendered rows or late responses.
      stopWatch();
      $('scan-result').textContent = '';
      context = id;
      demo = nextDemo;
      data = null;
      lastCharts = lastRows = null;
      if ($('detail').open) $('detail').close();
      $('summary').replaceChildren(node('p','empty','正在汇总本地投递记录…'));
      $('content').hidden = true;
      $('records').replaceChildren();
      $('charts').replaceChildren();
      $('q').value = '';
      query = defaults();
      pane = 'overview';
      force = true;
    }
    scanControls();
    const next = JSON.stringify([state.run?.phase,state.run?.counts,state.stats,state.run?.logs?.at(-1),dateStr()]);
    if (force) {
      change(0, true);
    } else if (valid() && !pending && visible() && (next !== signature || Date.now()-stamp > 30000 ||
               (loaded !== version && Date.now()-stamp > 5000))) {
      clearTimeout(timer);
      timer = setTimeout(load, Math.max(0,1200 - (Date.now() - stamp)));
    }
    if (!pending || force) signature = next;
  };
})();
