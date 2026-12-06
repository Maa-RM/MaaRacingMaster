// MaaRM shell 前端 —— 运行日志：fetch_logs 轮询 + 事件驱动渲染。
// 三层：L1 卡片（卡头 = 模块名 / 轮次 / 终态 / 用时）、L2 汇报行、L3 细则。
// 层级与归属全部由生产侧字段决定：只有 fields.layer == 'report' 的行是汇报，
// 其余组内正文都是细则，按 seq 挂到同组第一条不早于它的汇报；收组时仍悬空的
// 细则落组级折叠。前端不按级别、文本或行序推导（ADR-0007 / ADR-0033）。
// 时间线只追加：已落 DOM 的行与卡头身份不改写，终态与用时在收组时一次追加。
// 日志按钮：清空/复制/回顶。跨文件调用经 window.MaaRM（见文件末尾导出）。
// 一切动态文本经 textContent 落 DOM，无 innerHTML 注入面。
(function () {
  'use strict';

  // 共享物导入（js/rpc.js 已先行加载）
  const { maarm, $, showError } = window.MaaRM;

  let _sessionId = null;

  async function pollLogs() {
    try {
      const d = await maarm.call('fetch_logs');
      if (d && d.schema_version && Array.isArray(d.events)) {
        // 结构化通道在场即唯一事实源（legacy lines 是同数据的派生投影，不再双吃）
        if (d.events.length || d.truncated) renderEvents(d.events, d);
      } else if (d && d.lines && d.lines.length > 0) {
        appendLogs(d.lines); // 旧 sidecar：散行直显
      }
    } catch (e) {
      console.error(e);
    } finally {
      setTimeout(pollLogs, 400);
    }
  }

  const levelClassMap = { INFO: 'INFO', OK: 'OK', WARNING: 'WARNING', ERROR: 'ERROR', DEBUG: 'DEBUG' };

  // ---------- 卡状态槽：徽章词与色由生产侧给的终态决定，前端不推导 ----------
  // running 不上卡头也不上行内：运行中只显示已有身份信息，占位会变成后来被改写的状态。
  const OUTCOME_STATUS = {
    success: ['log-status--ok', '成功'], warning: ['log-status--warn', '警告'],
    failure: ['log-status--err', '失败'], incomplete: ['log-status--part', '未完成'],
  };
  const ROW_STATUS = {
    success: ['log-status--ok', '成功'], warning: ['log-status--warn', '警告'],
    error: ['log-status--err', '失败'], incomplete: ['log-status--part', '未完成'],
  };
  const _openGroups = new Map(); // group_id → 组卡状态

  // ---------- 复制/导出事实源（契约 §8 第 10 步）：渲染过的记录原样留存 ----------
  // 显示文本由记录拼装（含 seq/ts/group_id，fields 逐行 `key: value`），与文件日志
  // 的 ::group:: 标记和环形序号可对照；封顶与后端环形缓冲同阶，只丢最旧。
  const _records = [];
  const RECORDS_MAX = 2000;
  function _remember(rec) {
    _records.push(rec);
    if (_records.length > RECORDS_MAX) _records.splice(0, _records.length - RECORDS_MAX);
  }
  function _copyText() {
    const lines = [];
    _records.forEach((rec) => {
      const head = '#' + rec.seq + ' ' + rec.ts + ' ';
      if (rec.event_type === 'group_start') {
        lines.push(head + 'GROUP-START g=' + rec.group_id + ' ' + (rec.kind || '') + ' ' + (rec.title || ''));
      } else if (rec.event_type === 'group_end') {
        lines.push(head + 'GROUP-END g=' + rec.group_id + ' outcome=' + (rec.outcome || '') +
                   ' duration_ms=' + (rec.duration_ms == null ? '' : rec.duration_ms));
      } else {
        lines.push(head + (rec.level || 'INFO') + (rec.group_id ? ' g=' + rec.group_id : '') + ' ' + (rec.message || ''));
        if (rec.fields) Object.keys(rec.fields).forEach((k) => {
          lines.push('#' + rec.seq + '   ' + k + ': ' + rec.fields[k]);
        });
      }
    });
    return lines.join('\n');
  }

  function _makeSection(kind, ts, titleText, rawText, pillKey) {
    const sec = document.createElement('div');
    sec.className = 'log-section log-section--' + kind;
    const head = document.createElement('div');
    head.className = 'log-line log-section-head';
    head.dataset.raw = rawText; // 复制/导出保留原始完整行（含时间/级别）
    head.title = rawText;       // 标题展卷的安全出口之一
    if (pillKey) {
      const pill = document.createElement('span');
      pill.className = 'log-status ' + OUTCOME_STATUS[pillKey][0];
      pill.textContent = OUTCOME_STATUS[pillKey][1];
      head.appendChild(pill);
    }
    const msg = document.createElement('span');
    msg.className = 'log-msg';
    msg.textContent = titleText;
    head.appendChild(msg);
    const meta = document.createElement('span');
    meta.className = 'log-section-meta';
    const time = document.createElement('span');
    time.className = 'log-time';
    time.textContent = ts;
    meta.appendChild(time);
    head.appendChild(meta);
    // 卡头第二行：生产侧随日志带来的进度句（fields.progress），折叠态也可见。
    const progress = document.createElement('div');
    progress.className = 'log-section-progress';
    const body = document.createElement('div');
    body.className = 'log-section-body';
    sec.appendChild(head);
    sec.appendChild(progress);
    sec.appendChild(body);
    $('log-area').appendChild(sec);
    bindSectionToggle(sec);
    return sec;
  }

  // 正文行统一入口：落进卡体的那一刻卡才获得可展开性（计数胶囊 + 指针光标 + 悬停底色）
  function addRow(sec, rowEl) {
    sec.querySelector('.log-section-body').appendChild(rowEl);
    sec.classList.add('log-section--expandable');
    const meta = sec.querySelector('.log-section-meta');
    let chip = sec.querySelector('.log-count');
    if (!chip) {
      chip = document.createElement('span');
      chip.className = 'log-count';
      meta.insertBefore(chip, meta.firstChild);
    }
    chip.textContent = String(Number(chip.textContent || 0) + 1);
  }

  function _makeRow(lvl, msgText, rawText) {
    const row = document.createElement('div');
    row.className = 'log-line log-line--' + lvl;
    row.dataset.raw = rawText;
    const msg = document.createElement('span');
    msg.className = 'log-msg';
    msg.textContent = msgText;
    row.appendChild(msg);
    return row;
  }

  function bindSectionToggle(sec) {
    const head = sec.querySelector('.log-section-head');
    if (!head || head.dataset.bound) return;
    head.dataset.bound = '1';
    head.addEventListener('click', (ev) => {
      ev.preventDefault();
      // 空卡不展开：可点承诺只在首条正文落卡体时给出（--expandable 同源判据，
      // README「可点性与内容一致」）——无正文的卡头点击不得产生任何视觉变化。
      if (!sec.classList.contains('log-section--expandable')) return;
      sec.classList.toggle('log-section--open');
      _syncTopBtn(); // 展开改变内容高度，回顶按钮的可见性要跟上
    });
  }

  // ---------- 标题溢出：一次性接线——超宽的卡头标题包内层卷动体并量出位移 ----------
  // dataset.fit 去重：每张卡只测一次（标题建卡后不再变化）。
  function fitTitles() {
    document.querySelectorAll('.log-section-head .log-msg').forEach((el) => {
      if (el.dataset.fit) return;
      el.dataset.fit = '1';
      if (el.scrollWidth <= el.clientWidth + 1) return;
      el.classList.add('log-msg--more');
      const inner = document.createElement('span');
      inner.className = 'log-msg-inner';
      while (el.firstChild) inner.appendChild(el.firstChild);
      el.appendChild(inner);
      el.style.setProperty('--scroll-x',
        -(inner.scrollWidth - el.clientWidth + 8) + 'px');
    });
  }

  // 「只在已贴底时才自动跟随」：判定必须在追加之前取——追加会抬高 scrollHeight，
  // 追加后再比就永远算不出「用户已经翻上去了」。阈值覆盖 .log-area 的 12px 底部内边距。
  const FOLLOW_BOTTOM_PX = 24;
  function isNearBottom(el) {
    return el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_BOTTOM_PX;
  }

  // ---------- 无组散行 → 「其他日志」容器卡（旧 sidecar 兼容路径同走此路） ----------
  // 容器不承载生命周期：不给徽章、不按内容推导状态（组卡徽章仍只吃 outcome，ADR-0017）。
  // 叙事视图（ADR-0024/0025）：纯 INFO 容器不落 DOM——家务行只进复制与文件；卡体
  // 收到首条 WARNING+ 时整卡连同此前缓冲行按原时序插入，ERROR（或截断提示）才展开。
  // 相邻即合并：开出任何组卡（含无头组匿名卡）即作废当前容器，散行不跨组卡串联。
  const BARE_TITLE = '其他日志';
  let _bareSec = null;     // 当前容器（可能已渲染，也可能还在缓冲）
  let _bareAnchor = null;  // 缓冲时的插入锚：开缓冲那一刻 log-area 的末元素
  function _bareSection(ts, force) {
    if (!_bareSec) {
      const area = $('log-area');
      _bareAnchor = area.lastElementChild; // 锚先取：_makeSection 建卡即落 DOM
      _bareSec = _makeSection('session', ts, BARE_TITLE, '', null);
      _bareSec.remove(); // 缓冲卡摘离 DOM，过渲染门槛（首条 WARNING+）再按锚挂回
    }
    if (force) _bareRender();
    return _bareSec;
  }
  function _bareRender() {
    if (!_bareSec || _bareSec.isConnected) return;
    const area = $('log-area');
    area.insertBefore(_bareSec, _bareAnchor ? _bareAnchor.nextSibling : null);
    _bareAnchor = null;
  }
  // 「其他日志」内的旧帧告警合并：同一会话、同一 run_id 下连续可见的同类行由首条承载
  // 后续细则；其他可见行、卡片边界或截断结束本段。原始事件仍在 _records 里可复制导出。
  let _staleRun = null;
  function _isStale(rec) {
    return !!(rec && rec.fields && rec.fields.diagnostic === 'capture_stale');
  }
  function _makeStaleHost(rowEl) {
    rowEl.classList.add('log-report');
    const meta = document.createElement('span');
    meta.className = 'log-report-meta';
    rowEl.appendChild(meta);
    const detail = document.createElement('div');
    detail.className = 'log-report-detail';
    const host = { line: rowEl, detail, meta, count: 0 };
    rowEl.addEventListener('click', () => {
      if (!host.count) return;
      rowEl.classList.toggle('log-report--open');
      _syncTopBtn();
    });
    const wrap = document.createElement('div');
    wrap.className = 'log-stale-wrap';
    wrap.appendChild(rowEl);
    wrap.appendChild(detail);
    host.wrap = wrap;
    return host;
  }
  function _bareAdd(ts, lvl, rowEl, force, rec) {
    const sec = _bareSection(ts, force);
    if (_isStale(rec) && _staleRun && _staleRun.sec === sec
        && _staleRun.sessionId === rec.session_id && _staleRun.runId === rec.run_id) {
      _addDetail(_staleRun.host, rowEl);
      _bareRender();
      return;
    }
    if (_isStale(rec)) {
      const host = _makeStaleHost(rowEl);
      addRow(sec, host.wrap);
      _staleRun = { sec, sessionId: rec.session_id, runId: rec.run_id, host };
    } else {
      addRow(sec, rowEl);
      _staleRun = null;
    }
    if (force || lvl === 'WARNING' || lvl === 'ERROR') {
      _bareRender(); // 渲染门槛（ADR-0024）：WARNING+ 才落 DOM
      if (force || lvl === 'ERROR') {
        sec.classList.add('log-section--open'); // 真异常才展开（ADR-0025）
        _syncTopBtn();
      }
    }
  }
  function _bareDrop() {
    _bareSec = null;
    _bareAnchor = null;
    _staleRun = null;
  }

  function appendLogs(lines) {
    const area = $('log-area');
    const followBottom = isNearBottom(area); // 整批共用一次判定
    lines.forEach((raw) => {
      const m = raw.match(/^\[(\d{2}:\d{2}:\d{2})\] \[(\w+)\] /);
      const lvl = m && levelClassMap[m[2]] ? m[2] : 'INFO';
      _bareAdd(m ? m[1] : '', lvl,
               _makeRow(lvl, m ? raw.slice(m[0].length) : raw, raw));
    });
    if (followBottom) area.scrollTop = area.scrollHeight;
    _syncTopBtn();
  }

  // ---------- 结构化管线：L1 卡片 / L2 汇报行 / L3 细则 ----------
  // 显示字段只参与渲染，不重复拼进正文。
  const HIDDEN_FIELDS = new Set(['layer', 'report_status', 'progress', 'diagnostic']);
  function _fieldsSuffix(fields) {
    if (!fields) return '';
    return Object.keys(fields).filter((k) => !HIDDEN_FIELDS.has(k))
      .map((k) => ' · ' + k + ': ' + fields[k]).join('');
  }

  function _fmtDuration(ms) {
    const total = Math.round(ms / 1000);
    if (total < 60) return total + ' 秒';
    return Math.floor(total / 60) + ' 分 ' + (total % 60) + ' 秒';
  }

  // L1：卡片容器。卡头只放身份信息（模块名 / 轮次），终态与用时等收组时一次追加。
  function _makeGroupCard(rec, headless) {
    const sec = document.createElement('div');
    sec.className = 'log-section log-section--group';
    const head = document.createElement('div');
    head.className = 'log-card-head';
    const fields = rec.fields || {};
    const name = document.createElement('span');
    name.className = 'log-card-name';
    name.textContent = fields.module_name || rec.title || '';
    if (!name.textContent) head.classList.add('log-card-head--empty');
    head.appendChild(name);
    if (Number.isInteger(fields.round_no)) {
      const round = document.createElement('span');
      round.className = 'log-card-round';
      round.textContent = '第 ' + fields.round_no + ' 轮';
      head.appendChild(round);
    }
    const right = document.createElement('span');
    right.className = 'log-card-right';
    head.appendChild(right);
    const body = document.createElement('div');
    body.className = 'log-card-body';
    sec.appendChild(head);
    sec.appendChild(body);
    head.addEventListener('click', () => {
      sec.classList.toggle('log-card--closed');
      _syncTopBtn();
    });
    $('log-area').appendChild(sec);
    return { sec, right, body, reports: [], pending: [], zone: null, headless: !!headless };
  }

  // L2：汇报行 + 它自己的细则容器。文本与状态一旦落 DOM 不再改写。
  function _makeReport(g, rec) {
    const line = document.createElement('div');
    line.className = 'log-line log-report';
    const status = rec.fields && ROW_STATUS[rec.fields.report_status];
    if (status) {
      const pill = document.createElement('span');
      pill.className = 'log-status ' + status[0];
      pill.textContent = status[1];
      line.appendChild(pill);
    }
    const msg = document.createElement('span');
    msg.className = 'log-msg log-report-msg';
    msg.textContent = rec.message || '';
    line.appendChild(msg);
    const meta = document.createElement('span');
    meta.className = 'log-report-meta';
    const time = document.createElement('span');
    time.className = 'log-time';
    time.textContent = rec.ts || '';
    meta.appendChild(time);
    line.appendChild(meta);

    const detail = document.createElement('div');
    detail.className = 'log-report-detail';
    const report = { line, detail, meta, count: 0, seq: rec.seq };
    line.addEventListener('click', () => {
      if (!report.count) return;
      line.classList.toggle('log-report--open');
      _syncTopBtn();
    });
    g.body.appendChild(line);
    g.body.appendChild(detail);
    g.reports.push(report);
    return report;
  }

  // 计数胶囊只在有细则时创建：空计数是纯噪音。
  function _addDetail(host, rowEl) {
    host.detail.appendChild(rowEl);
    host.count += 1;
    host.line.classList.add('log-report--expandable');
    let chip = host.meta.querySelector('.log-count');
    if (!chip) {
      chip = document.createElement('span');
      chip.className = 'log-count';
      host.meta.insertBefore(chip, host.meta.firstChild);
    }
    chip.textContent = String(host.count);
  }

  // 组级折叠：收组时仍悬空的细则，或整组没有汇报时的全部细则。
  function _groupZone(g) {
    if (g.zone) return g.zone;
    const line = document.createElement('div');
    line.className = 'log-line log-report';
    const msg = document.createElement('span');
    msg.className = 'log-msg log-report-msg';
    msg.textContent = '细则';
    const meta = document.createElement('span');
    meta.className = 'log-report-meta';
    const chip = document.createElement('span');
    chip.className = 'log-count';
    meta.appendChild(chip);
    line.appendChild(msg);
    line.appendChild(meta);
    const detail = document.createElement('div');
    detail.className = 'log-report-detail';
    const zone = { line, detail, meta, count: 0 };
    line.addEventListener('click', () => {
      line.classList.toggle('log-report--open');
      _syncTopBtn();
    });
    g.body.appendChild(line);
    g.body.appendChild(detail);
    g.zone = zone;
    return zone;
  }

  // 细则归属：同组第一条 seq 不早于它的汇报；还没到就等，丢了配对状态就落组级折叠。
  // 无头组没有开组事件、也就等不到收组事件：细则直接落组级折叠，不留在待归属里。
  function _placeDetail(g, rec, rowEl) {
    const owner = g.reports.find((r) => r.seq >= rec.seq);
    if (owner) { _addDetail(owner, rowEl); return; }
    if (g.headless) { _addDetail(_groupZone(g), rowEl); return; }
    g.pending.push({ seq: rec.seq, rowEl });
  }
  function _settlePending(g) {
    if (!g.pending.length) return;
    const rest = [];
    g.pending.forEach((d) => {
      const owner = g.reports.find((r) => r.seq >= d.seq);
      if (owner) _addDetail(owner, d.rowEl); else rest.push(d);
    });
    g.pending = rest;
  }
  function _flushPending(g) {
    g.pending.forEach((d) => _addDetail(_groupZone(g), d.rowEl));
    g.pending = [];
  }

  // 收组：悬空细则落组级折叠，终态与用时一次追加（运行中不占位）。
  function _closeGroup(g, rec) {
    _flushPending(g);
    const outcome = OUTCOME_STATUS[rec.outcome];
    if (outcome) {
      const pill = document.createElement('span');
      pill.className = 'log-status ' + outcome[0];
      pill.textContent = outcome[1];
      g.right.appendChild(pill);
    }
    if (Number.isFinite(rec.duration_ms)) {
      const dur = document.createElement('span');
      dur.className = 'log-card-dur';
      dur.textContent = _fmtDuration(rec.duration_ms);
      g.right.appendChild(dur);
    }
  }
  // gap 或日志流切换：已收到的细则保留，只清理待配对状态（归属可能已经配不准）。
  function _settleAll() {
    _openGroups.forEach((g) => { if (g.sec) _flushPending(g); });
    _staleRun = null;
  }

  function renderEvents(events, meta) {
    const area = $('log-area');
    const followBottom = isNearBottom(area);
    const sessionId = meta && meta.session_id;
    if ((meta && meta.gap) || (sessionId && _sessionId && sessionId !== _sessionId)) {
      _settleAll();
    }
    if (sessionId) _sessionId = sessionId;
    if (meta && meta.truncated) {
      const hint = '[!!] 日志界面因落后过多已自动截断，以下为最新日志';
      _bareAdd(events.length ? events[0].ts : '', 'INFO',
               _makeRow('INFO', hint, hint), true); // 系统级提示：无条件可见
      _staleRun = null; // 截断结束本段合并
    }
    events.forEach((rec) => {
      _remember(rec);
      if (rec.event_type === 'group_start') {
        if (rec.kind === 'lifecycle') {
          // 宿主生命周期组是家务，不是任务叙事（MAA 生态：成功静默、失败必显）：
          // 不建卡、不打断散行序列，组内行按「其他日志」的渲染门槛处理。
          _openGroups.set(rec.group_id, { sec: null });
          return;
        }
        _openGroups.set(rec.group_id, _makeGroupCard(rec));
        _bareDrop(); // L1 卡片在场即断开散行序列，后续散行另起容器
        _staleRun = null;
        return;
      }
      if (rec.event_type === 'group_end') {
        const g = _openGroups.get(rec.group_id);
        if (g && g.sec) _closeGroup(g, rec);
        _openGroups.delete(rec.group_id);
        return;
      }
      // log 事件
      let g = rec.group_id ? _openGroups.get(rec.group_id) : null;
      if (rec.group_id && !g) {
        // 无头组：组开事件已被环形缓冲冲出——建占位卡收正文，不丢行
        g = _makeGroupCard({ title: '', fields: null }, true);
        _openGroups.set(rec.group_id, g);
        _bareDrop();
        _staleRun = null;
      }
      const lvl = levelClassMap[rec.level] ? rec.level : 'INFO';
      const suffix = _fieldsSuffix(rec.fields);
      const rawText = '[' + rec.ts + '] [' + rec.level + '] ' + (rec.message || '') + suffix;
      const rowEl = _makeRow(lvl, (rec.message || '') + suffix, rawText);
      if (!g || !g.sec) {
        // 无组散行与 lifecycle 组内行同走容器：纯 INFO 静默，WARNING+ 才落 DOM。
        _bareAdd(rec.ts, lvl, rowEl, false, rec);
        return;
      }
      if (rec.fields && rec.fields.layer === 'report') {
        _makeReport(g, rec);
        _settlePending(g); // 早于这条汇报的细则现在有主了
        return;
      }
      _placeDetail(g, rec, rowEl);
    });
    fitTitles();
    if (followBottom) area.scrollTop = area.scrollHeight;
    _syncTopBtn();
  }

  // ---------- 回顶按钮：随滚动位置换向 ----------
  // 贴底 → 去最旧（顶部）；翻上去 → 回最新（底部）；内容不溢出时隐藏。
  function _scrollLogs(target) {
    const area = $('log-area');
    const top = target === 'top' ? 0 : area.scrollHeight;
    const smooth = !(window.matchMedia &&
                     window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    if (!smooth) { area.scrollTop = top; return; }
    // WebView2 遮挡时合成器会挂起 smooth 动画（探针实测：可见标签页内 smooth 位移为 0，
    // auto 正常）——发出 smooth 后 600ms 检查，未动则强制瞬移，按钮不得表现为失灵。
    const before = area.scrollTop;
    area.scrollTo({ top, behavior: 'smooth' });
    setTimeout(() => { if (area.scrollTop === before && top !== before) area.scrollTop = top; }, 600);
  }
  function _syncTopBtn() {
    const area = $('log-area');
    const btn = $('btn-log-top');
    if (!btn) return;
    btn.hidden = area.scrollHeight - area.clientHeight <= FOLLOW_BOTTOM_PX;
    const atBottom = isNearBottom(area);
    btn.classList.toggle('log-top-btn--down', !atBottom);
    if (btn.hidden) btn.classList.remove('log-top-btn--show');
    const label = atBottom ? '回到顶部（最旧日志）' : '回到底部（最新日志）';
    btn.title = label;
    btn.setAttribute('aria-label', label);
  }
  $('log-area').addEventListener('scroll', _syncTopBtn);
  $('btn-log-top').addEventListener('click', () => {
    _scrollLogs(isNearBottom($('log-area')) ? 'top' : 'bottom');
  });
  // 浮现判定：鼠标进入按钮中心一小圈才亮（mousemove 只读不拦——悬浮层不挡日志点击）；
  // 离开日志卡即收。键盘经 focus-visible 浮现（CSS），不依赖本判定。
  const TOP_BTN_NEAR_PX = 64;
  const _logCard = document.querySelector('.log-card');
  if (_logCard) {
    _logCard.addEventListener('mousemove', (e) => {
      const btn = $('btn-log-top');
      if (!btn || btn.hidden) return;
      const r = btn.getBoundingClientRect();
      const near = Math.hypot(e.clientX - (r.left + r.width / 2),
                              e.clientY - (r.top + r.height / 2)) <= TOP_BTN_NEAR_PX;
      btn.classList.toggle('log-top-btn--show', near);
    });
    _logCard.addEventListener('mouseleave', () => {
      const btn = $('btn-log-top');
      if (btn) btn.classList.remove('log-top-btn--show');
    });
  }

  // ---------- 日志按钮 ----------
  $('btn-log-clear').addEventListener('click', () => {
    $('log-area').innerHTML = '';
    _openGroups.clear(); // 开组表随 DOM 一起作废
    _bareDrop();         // 散行容器卡（含缓冲态与插入锚）同样作废，否则会挂进已删除节点
    _records.length = 0; // 复制事实源同步作废（清空即「不留可导出的历史」）
    _syncTopBtn();
  });
  // 复制反馈：图标弹簧形变（morph-icon 换图标即形变，与预览卡放大按钮同款手法）——
  // 成功 copy→check、失败 copy→x，停 1.2s 滚回；失败文案与空日志提示走 toast
  // （错误协议：日志卡无行内落点，保持 toast）。
  const COPY_ICON = MaaRMIcons.node('copy');
  const copyMorphEl = document.querySelector('#btn-log-copy morph-icon');
  let _copyRevertTimer = null;
  function _flashCopyIcon(nodes) {
    if (!copyMorphEl) return;
    clearTimeout(_copyRevertTimer);
    copyMorphEl.icon = nodes;
    _copyRevertTimer = setTimeout(() => { copyMorphEl.icon = COPY_ICON; }, 1200);
  }
  if (copyMorphEl) copyMorphEl.icon = COPY_ICON;
  $('btn-log-copy').addEventListener('click', async () => {
    // 结构化通道在场：复制文本由记录拼装（含 seq/ts/group_id，fields 逐行）；
    // 旧 sidecar（无 events）回退 DOM 原始行。
    const text = _records.length
      ? _copyText()
      : Array.from($('log-area').querySelectorAll('.log-section-body .log-line'))
          .map((d) => d.dataset.raw || d.textContent).join('\n');
    if (!text) {
      showError('暂无日志可复制');
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      _flashCopyIcon(MaaRMIcons.node('check'));
    } catch (e) {
      console.error(e);
      _flashCopyIcon(MaaRMIcons.node('x'));
      showError('复制失败: ' + (e.message || e));
    }
  });

  // ---------- 导出到 window.MaaRM ----------
  Object.assign(window.MaaRM, { pollLogs });
})();
