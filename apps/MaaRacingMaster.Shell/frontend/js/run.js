// MaaRM shell 前端 —— 运行控制与任务列表：开始/停止/三秒倒计时、任务卡列表
// （拖拽排序带 FLIP 让位预览、启用勾选、展开面板 = 模块选项 + 细分阶段断点起点、
// 模块管理选卡弹窗）、状态轮询。性能卡渲染在 js/perf-card.js。
// 跨文件调用经 window.MaaRM（见文件末尾导出）。
(function () {
  'use strict';

  // 共享物导入（js/rpc.js、js/settings.js、js/modal.js 已先行加载）
  const {
    maarm, $, state, reportError, showError, waitFor, twoFrames,
    renderModulePages, openModal,
    syncDashboardCenter, refreshDashboardRunState,
  } = window.MaaRM;

  // ---------- 模块展示元数据（仅图标） ----------
  // 卡片头图不在这里登记：封面由模块自己声明、核心解析成 URL 随模块列表下发
  // （见 core/covers.py），前端只消费。摘要文案来自模块声明的 `_summary`（后端下发），
  // 前端不认识任何配置键。图标仍是纯展示信息（插件不声明 emoji），未登记模块回落
  // 名称首字——新增模块不必改前端。
  const MODULE_META = {
    infinite_drive: { icon: '🏎️' },
    motorcade: { icon: '🏪' },
    manager_daily: { icon: '👔' },
    daily_claim: { icon: '🎁' },
  };
  // 内置步骤（启动游戏 / 关闭游戏）与活动模块共用同一套卡片：只登记图标
  MODULE_META.launch_game = { icon: '🚀' };
  MODULE_META.close_game = { icon: '🛑' };
  const modOf = (mid) => state.modules.find((m) => m.id === mid) || null;
  const metaOf = (mid) => MODULE_META[mid] || null;
  // 名字/阶段/配置值出自插件注册表（本仓库可信数据），与 settings.js 模板同一纪律：
  // 拼进 HTML 前统一转义
  const esc = (s) => String(s).replace(/[<>&"]/g, (c) => ({ '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;' }[c]));

  // ---------- 内置步骤（启动游戏 / 关闭游戏） ----------
  // 步骤没有插件那套 schema 配置面板，字段少且固定，面板由这张表生成。
  // 默认值一律来自后端（get_initial_state 的 config_defaults），前端不另存一份。
  const BUILTIN_FIELDS = {
    launch_game: [
      { key: 'path', kind: 'path', label: '程序路径', hint: '（游戏主程序；留空则从启动器配置自动探测）' },
      { key: 'args', kind: 'args', label: '启动参数', hint: '（与启动器实测命令行一致）' },
      { key: 'auto_update', kind: 'switch', title: '发现更新时自动完成更新', desc: '启动前经官方启动器检查版本；发现更新时代点「更新游戏」并等装好再继续。关闭时发现更新会停下并保留启动器页面，等你手动更新', note: '默认关闭' },
      { key: 'timeout_s', kind: 'number', label: '等待游戏窗口', hint: '（超时则中止本轮）', suffix: '秒', min: 10, max: 600, step: 10 },
      { key: 'hall_timeout_s', kind: 'number', label: '等待进入大厅', hint: '（超时则中止本轮；游戏停在对局中时也会超时）', suffix: '秒', min: 30, max: 900, step: 30 },
    ],
    close_game: [
      { key: 'exit_app', kind: 'switch', title: '关闭后退出本程序', desc: '这一步完成后关闭 MaaRM；排在队尾时就是「跑完自动退出」。后面的步骤不再执行', note: '默认关闭' },
    ],
  };

  function isBuiltin(mid) {
    const m = modOf(mid);
    return !!m && m.kind === 'builtin';
  }

  function defaultsOf(mid) {
    const m = modOf(mid);
    return (m && m.config_defaults) || {};
  }

  // 取值：已存配置优先，缺项回落后端默认值
  function cfgValue(mid, key) {
    const cfg = state.cfg[mid] || {};
    if (Object.prototype.hasOwnProperty.call(cfg, key)) return cfg[key];
    return defaultsOf(mid)[key];
  }

  function builtinChips(mid) {
    if (mid === 'launch_game') {
      const out = [chipHtml('等待窗口 ' + (cfgValue(mid, 'timeout_s') || 120) + 's'),
                   chipHtml('进入大厅 ≤' + (cfgValue(mid, 'hall_timeout_s') || 300) + 's')];
      if (cfgValue(mid, 'auto_update')) out.push(chipHtml('自动更新'));
      return out.join('');
    }
    if (mid === 'close_game' && cfgValue(mid, 'exit_app')) return chipHtml('关闭后退出');
    return '';
  }

  // 内置步骤的选项面板：与插件配置面板共用宿主行结构（.cfg-row）。
  function descLine(hint, desc) {
    if (!hint && !desc) return '';
    return '<p class="cfg-row-desc">'
      + (hint ? '<span class="cfg-desc-hint">' + esc(hint) + '</span>' + (desc ? ' · ' : '') : '')
      + (desc ? esc(desc) : '')
      + '</p>';
  }

  function builtinPanelHtml(mid) {
    const fields = BUILTIN_FIELDS[mid] || [];
    const rows = fields.map((f) => {
      if (f.kind === 'switch') {
        const on = !!cfgValue(mid, f.key);
        const labelId = 'builtin-' + mid + '-' + f.key + '-label';
        return '<div class="cfg-row cfg-row--switch">'
          + '<div class="cfg-row-label" id="' + labelId + '">' + esc(f.title) + '</div>'
          + '<div class="cfg-row-control">'
          + '<button class="maarm-toggle' + (on ? ' maarm-toggle--active' : '') + '" role="switch"'
          + ' aria-checked="' + on + '" aria-labelledby="' + labelId + '"'
          + ' data-key="' + f.key + '" data-kind="switch"></button>'
          + '</div>' + descLine(f.note, f.desc) + '</div>';
      }
      if (f.kind === 'number') {
        // 数字字段只留挂载位：胶囊由 renderBuiltinPanel 用 js/number-pill.js 装进去，
        // 与插件配置面板是同一颗控件（输入 + 按住步进 + 滚动动效，写后端等落定）
        return '<div class="cfg-row">'
          + '<div class="cfg-row-label">' + esc(f.label) + '</div>'
          + '<div class="cfg-row-control" data-num="' + f.key + '"></div>'
          + descLine(f.hint, '')
          + '</div>';
      }
      const val = cfgValue(mid, f.key);
      // 启动参数是多个开关项拼成的长串，单行输入必然截断：改多行等宽，一眼能核对完整
      const input = f.kind === 'args'
        ? '<textarea rows="2" spellcheck="false" data-key="' + f.key + '" data-kind="args">' + esc(val == null ? '' : val) + '</textarea>'
        : '<input type="text" data-key="' + f.key + '" data-kind="' + f.kind + '" value="' + esc(val == null ? '' : val) + '">';
      const extra = f.kind === 'path'
        ? '<button class="maarm-btn" type="button" data-act="browse">浏览…</button>'
        : (f.kind === 'args' ? '<button class="maarm-btn" type="button" data-act="reset" hidden>重置</button>' : '');
      return '<div class="cfg-row">'
        + '<div class="cfg-row-label">' + esc(f.label) + '</div>'
        + '<div class="cfg-row-control"><div class="maarm-field-control-row'
        + (f.kind === 'args' ? ' maarm-field-control-row--multi' : '') + '">'
        + '<div class="maarm-field-control">'
        + input + '</div>' + extra + '</div></div>'
        + descLine(f.hint, '')
        + '</div>';
    });
    return '<section class="cfg-group"><div class="cfg-group-body">'
      + rows.join('') + '</div></section>';
  }

  async function saveBuiltinCfg(mid, patch) {
    const cfg = Object.assign({}, state.cfg[mid] || {}, patch);
    try {
      state.cfg[mid] = await maarm.call('set_module_config', { module_id: mid, config: cfg });
      refreshCard(mid);
    } catch (e) {
      showError(e.message);
    }
  }

  // 数字胶囊实例：面板一重建就收掉（旧实例的弹簧循环与落定定时器不该再跑）。
  // 按模块分桶存放——内置步骤可能同时展开多张卡，重画其中一张不能顺手杀掉别家的实例
  // （DOM 还在、实例却已死，会变成「拨得动但永远不落库」）。
  const builtinPills = new Map();
  function dropBuiltinPills(mid) {
    if (mid == null) {
      builtinPills.forEach((list) => list.forEach((pill) => pill.destroy()));
      builtinPills.clear();
      return;
    }
    (builtinPills.get(mid) || []).forEach((pill) => pill.destroy());
    builtinPills.delete(mid);
  }

  // 面板挂载 + 绑定（列表重建后面板随之重建，绑定一并重挂）
  function renderBuiltinPanel(mid) {
    const panel = document.querySelector('#task-list [data-id="' + mid + '"] [data-options]');
    if (!panel) return;
    dropBuiltinPills(mid);
    panel.innerHTML = builtinPanelHtml(mid);
    const pills = [];
    (BUILTIN_FIELDS[mid] || []).filter((f) => f.kind === 'number').forEach((f) => {
      const mount = panel.querySelector('[data-num="' + f.key + '"]');
      if (!mount) return;
      const pill = MaaRM.numberPill.create({
        value: cfgValue(mid, f.key),
        min: f.min || 0,
        max: f.max,
        step: f.step || 1,
        suffix: f.suffix || '',
        label: f.label,
        onCommit: (v) => saveBuiltinCfg(mid, { [f.key]: v }),
      });
      mount.appendChild(pill.el);
      pills.push(pill);
    });
    if (pills.length) builtinPills.set(mid, pills);
    const syncReset = () => {
      const argsEl = panel.querySelector('[data-key="args"]');
      const resetBtn = panel.querySelector('[data-act="reset"]');
      if (argsEl && resetBtn) resetBtn.hidden = argsEl.value === String(defaultsOf(mid).args || '');
    };
    panel.querySelectorAll('[data-kind="switch"]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const on = !btn.classList.contains('maarm-toggle--active');
        btn.classList.toggle('maarm-toggle--active', on);
        btn.setAttribute('aria-checked', String(on));
        saveBuiltinCfg(mid, { [btn.dataset.key]: on });
      });
    });
    panel.querySelectorAll('input[data-key], textarea[data-key]').forEach((el) => {
      el.addEventListener('change', () => {
        saveBuiltinCfg(mid, { [el.dataset.key]: el.value });
        syncReset();
      });
      if (el.dataset.kind === 'args') el.addEventListener('input', syncReset);
    });
    const browse = panel.querySelector('[data-act="browse"]');
    if (browse) {
      browse.addEventListener('click', async () => {
        try {
          const r = await maarm.call('pick_game_exe', {});
          if (!r || !r.path) return;
          const el = panel.querySelector('[data-key="path"]');
          if (el) el.value = r.path;
          saveBuiltinCfg(mid, { path: r.path });
        } catch (e) {
          showError(e.message);
        }
      });
    }
    const reset = panel.querySelector('[data-act="reset"]');
    if (reset) {
      reset.addEventListener('click', () => {
        const def = String(defaultsOf(mid).args || '');
        const el = panel.querySelector('[data-key="args"]');
        if (el) el.value = def;
        saveBuiltinCfg(mid, { args: def });
        syncReset();
      });
    }
    syncReset();
  }

  // ---------- 任务卡渲染 ----------
  const RESULT_LABEL = {
    ok: ['task-result--ok', '完成'],
    fail: ['task-result--fail', '失败'],
    stopped: ['task-result--skip', '已停止'],
    skip: ['task-result--skip', '已中止'],
    skipped: ['task-result--skip', '已跳过'],
  };

  function chipHtml(text, cls) {
    return '<span class="task-chip' + (cls ? ' ' + cls : '') + '">' + esc(text) + '</span>';
  }

  function enabledIds() {
    return state.queue.order.filter((mid) => state.queue.enabled[mid]);
  }

  // 摘要 chips：空闲 = 已存配置投影；运行中 = 队列进度 + 实况阶段；待跑 = 排队中
  function headerChips(mid) {
    const run = state.queueRun;
    if (state.is_running && run && run.current_module === mid) {
      return chipHtml((run.index + 1) + '/' + run.total, 'task-chip--queue')
        + chipHtml(state.currentStage ? '运行中 · ' + state.currentStage : '运行中', 'task-chip--live');
    }
    if (state.is_running && run && enabledIds().indexOf(mid) > run.index) {
      return chipHtml('排队中', 'task-chip--queue') + summaryChips(mid);
    }
    return summaryChips(mid);
  }

  function summaryChips(mid) {
    if (isBuiltin(mid)) return builtinChips(mid);
    const cfg = state.cfg[mid];
    const chips = cfg && Array.isArray(cfg._summary) ? cfg._summary : [];
    return chips.map((s) => chipHtml(s)).join('');
  }

  // 徽章：过期 / 插件资源缺失（数据源 = modules 注册表 + get_status.module_assets）
  function badgeHtml(mid) {
    const m = modOf(mid);
    let html = '';
    if (m && m.expired) html += chipHtml('已过期', 'task-chip--warn');
    if (state.moduleAssets[mid] === false) html += chipHtml('资源缺失', 'task-chip--bad');
    return html;
  }

  function resultHtml(mid) {
    const r = state.roundResult && state.roundResult[mid];
    if (!r || !RESULT_LABEL[r]) return '';
    return '<span class="task-result ' + RESULT_LABEL[r][0] + '">' + RESULT_LABEL[r][1] + '</span>';
  }

  // 细分阶段列表：运行中高亮当前阶段；未运行时点选 = 断点起点（不记忆，重开回第一步）
  // 标题随内容一起产出——没有阶段可列时不该留一个空标题（整块由 refreshCard 整体替换）
  const STAGE_LABEL = '<div class="task-panel-label">细分阶段</div>';

  function stageListHtml(mid) {
    const m = modOf(mid);
    if (isBuiltin(mid)) {
      const tail = mid === 'close_game'
        ? '排在队尾时，只有整轮正常跑完才会走到它；手动停止或报错会跳过。'
        : '任务按列表顺序执行，失败或手动停止会中止整轮，后面的步骤全部跳过。';
      return STAGE_LABEL + '<div class="task-note">这一步没有细分阶段。' + tail + '</div>';
    }
    if (!m || !Array.isArray(m.stages)) return '';
    // 零阶段模块（单 dwell 图，整轮一次跑完、没有可插入的线性起点）：不给假列表
    if (!m.stages.length) {
      return STAGE_LABEL + '<div class="task-note">本模块流程不分阶段：从「开始运行」到回大厅一次跑完。</div>';
    }
    const runningThis = state.is_running && state.queueRun && state.queueRun.current_module === mid;
    const from = state.breakpoints[mid] || m.stages[0];
    let html = '';
    if (!runningThis) {
      html += '<div class="bp-hint-breakpoint">未运行：点选某一步 = 本次从该步开始（不记忆，重新打开回到第一步）</div>';
    }
    html += '<ul class="breakpoint-list task-stage-list">';
    m.stages.forEach((s, i) => {
      const isCur = runningThis && state.currentStage === s;
      const isFrom = !runningThis && s === from;
      html += '<li class="maarm-breakpoint-item' + (isCur ? ' maarm-breakpoint-item--current' : '')
        + '" data-stage="' + esc(s) + '">'
        + '<span class="bp-icon">' + (isCur ? MaaRMIcons.svg('media-play') : '') + '</span>'
        + '<span class="bp-idx">' + (i + 1) + '</span>'
        + '<span class="bp-name">' + esc(s) + '</span>'
        + (isFrom ? '<span class="bp-badge bp-badge--from">从此处开始</span>' : '')
        + '</li>';
    });
    return STAGE_LABEL + html + '</ul>';
  }

  function cardHtml(mid) {
    const m = modOf(mid);
    const meta = metaOf(mid);
    const en = !!state.queue.enabled[mid];
    const open = !!state.expanded[mid];
    const runningThis = state.is_running && state.queueRun && state.queueRun.current_module === mid;
    const icon = meta ? meta.icon : esc((m ? m.name : mid).slice(0, 1));
    return '<li class="task-item'
      + (en ? '' : ' task-item--disabled')
      + (open ? ' task-item--open' : '')
      + (runningThis ? ' task-item--running' : '')
      + (state.roundResult && state.roundResult[mid] === 'fail' ? ' task-item--failed' : '')
      + '" data-id="' + esc(mid) + '">'
      + '<div class="task-row">'
      + '<span class="task-grip" title="拖拽排序"><svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="4" cy="3" r="1.4"/><circle cx="12" cy="3" r="1.4"/><circle cx="4" cy="8" r="1.4"/><circle cx="12" cy="8" r="1.4"/><circle cx="4" cy="13" r="1.4"/><circle cx="12" cy="13" r="1.4"/></svg></span>'
      + '<input type="checkbox" class="task-check" data-act="toggle"' + (en ? ' checked' : '') + ' title="启用 / 停用">'
      + '<span class="task-icon">' + icon + '</span>'
      + '<span class="task-title">' + esc(m ? m.name : mid) + '</span>'
      + '<span class="task-chips">' + headerChips(mid) + badgeHtml(mid) + '</span>'
      + '<span class="task-result-slot">' + resultHtml(mid) + '</span>'
      + '<button type="button" class="task-chev" title="展开 / 收起" aria-expanded="' + open + '"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg></button>'
      + '</div>'
      + '<div class="task-panel">'
      + '<div class="task-options" data-options></div>'
      + '<div data-stages>' + stageListHtml(mid) + '</div>'
      + '</div>'
      + '</li>';
  }

  function renderTaskList() {
    // 列表面板随卡片一起重建：旧表单与其在途请求全部作废（代际校验在 config-panel）
    if (MaaRM.configPanel) MaaRM.configPanel.reset();
    dropBuiltinPills();
    const ul = $('task-list');
    ul.innerHTML = state.queue.order.map(cardHtml).join('');
    if (!state.queue.order.length) {
      // 空态与看板中心同构：插图框 + 标题 + 一句说明（.empty-art 复用看板中心的样式）
      ul.innerHTML = '<li class="task-empty">'
        + '<div class="empty-art" aria-hidden="true">' + MaaRMIcons.svg('list-plus') + '</div>'
        + '<b>还没有要运行的模块</b>'
        + '<p>点右上角的设置按钮把模块加进列表；加入后可拖拽排序、勾选启用，列表顺序就是执行顺序。</p>'
        + '</li>';
    }
    $('btn-manage').disabled = state.is_running;
    // 步骤：已展开的挂面板，未取过配置的拉一次（摘要 chips 要用）
    state.queue.order.filter(isBuiltin).forEach((mid) => {
      if (state.expanded[mid]) renderBuiltinPanel(mid);
      if (!state.cfg[mid]) ensureConfig(mid).then(() => refreshCard(mid));
    });
    // 活动模块：摘要 chips 的数据源（_summary）与展开无关——收起卡片同样要显示，
    // 所以未取过配置就拉一次；已展开的再按最新配置重绘面板（列表 innerHTML 已把它们销毁）
    state.queue.order.filter((mid) => !isBuiltin(mid)).forEach((mid) => {
      if (!state.cfg[mid] || state.expanded[mid]) {
        ensureConfig(mid).then(() => {
          refreshCard(mid);
          if (state.expanded[mid]) renderConfigPanel(mid);
        });
      }
    });
    syncDashboardCenter(); // 队列增删 / 排序后重算看板候选集
  }

  // 轻刷单卡动态区（chips / 结果 / 阶段列表 / 状态类），不重建面板——运行中每 250ms
  // 调用也无所谓，且不打断面板里的选项编辑
  function refreshCard(mid) {
    const item = $('task-list').querySelector('[data-id="' + mid + '"]');
    if (!item) return;
    item.querySelector('.task-chips').innerHTML = headerChips(mid) + badgeHtml(mid);
    item.querySelector('.task-result-slot').innerHTML = resultHtml(mid);
    item.querySelector('[data-stages]').innerHTML = stageListHtml(mid);
    const runningThis = state.is_running && state.queueRun && state.queueRun.current_module === mid;
    item.classList.toggle('task-item--running', runningThis);
    item.classList.toggle('task-item--disabled', !state.queue.enabled[mid]);
    item.classList.toggle('task-item--failed', !!(state.roundResult && state.roundResult[mid] === 'fail'));
  }

  // 配置读取（卡片摘要数据源）：入列/展开/启动后各刷一次
  async function ensureConfig(mid) {
    try {
      state.cfg[mid] = await maarm.call('get_module_config', { module_id: mid });
    } catch (e) {
      console.error(e); // 读不到就按缺省摘要显示，不打扰
    }
  }

  // 活动模块配置面板：按后端下发的 schema 通用渲染（模块自述，前端不认识字段）
  function renderConfigPanel(mid) {
    const cfg = state.cfg[mid];
    if (cfg && MaaRM.configPanel) MaaRM.configPanel.render(mid, cfg);
  }

  // 配置保存后回调：更新摘要数据源并轻刷对应卡
  function noteConfigSaved(mid, cfg) {
    if (cfg) state.cfg[mid] = cfg;
    refreshCard(mid);
  }

  // ---------- 启用勾选 / 模块管理 ----------
  // 过期模块的强制加入确认：确认后按 force 下发，取消一律不加。
  // 复用通用模态（openModal），Promise 化便于调用点顺序处理。
  function formatValidity(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(iso || ''));
    return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}` : String(iso || '');
  }

  function confirmExpiredModule(moduleId) {
    const m = modOf(moduleId);
    const until = (m && m.valid_until) ? formatValidity(m.valid_until) : '';
    return new Promise((resolve) => {
      let settled = false;
      const finish = (ok, modal) => {
        if (settled) return;
        settled = true;
        if (modal) modal.close();
        resolve(ok);
      };
      const modal = openModal({
        title: '模块已过期',
        titleColor: 'var(--maarm-warning,#F59E0B)',
        bodyHtml:
          '<p class="maarm-modal-text">' +
          '此模块已过期，可能无法正常使用！</p>' +
          (until
            ? '<p class="maarm-modal-text--sub">' +
              '声明有效期至 ' + until + '。</p>'
            : ''),
        buttons: [
          { text: '取消', onClick: (mm) => finish(false, mm) },
          { text: '仍然加入', primary: true, onClick: (mm) => finish(true, mm) },
        ],
      });
      // 点空白关闭是 openModal 内置行为：一并视为取消（close 在点击时才取值，可安全包一层）
      const origClose = modal.close;
      modal.close = function () { finish(false, null); origClose(); };
    });
  }

  async function pushQueue(order, enabled, force) {
    const resp = await maarm.call('set_run_queue', { order, enabled, force: !!force });
    state.queue = resp;
    renderTaskList();
    return resp;
  }

  async function onToggleEnable(mid, checked) {
    if (state.is_running) { renderTaskList(); return; } // 运行中锁定（checkbox 亦已禁用，防御）
    let force = false;
    const m = modOf(mid);
    if (checked && m && m.expired) {
      const ok = await confirmExpiredModule(mid);
      if (!ok) { renderTaskList(); return; } // 取消：回滚勾选视觉
      force = true;
    }
    const enabled = Object.assign({}, state.queue.enabled);
    if (checked) enabled[mid] = true; else delete enabled[mid];
    try {
      await pushQueue(state.queue.order, enabled, force);
      ensureConfig(mid).then(() => refreshCard(mid));
    } catch (e) {
      showError(e.message);
      renderTaskList(); // 后端拒绝：按服务器状态回滚
    }
  }

  // 模块管理弹窗：游戏选卡风格（3 列网格、露 2.5 行、底部淡出）；点卡片加入/移出
  // 封面 URL 由核心下发（模块项的 cover / 初始状态的 cover_default）：前端不认识
  // plugins/<id>/resources/ 这类内部路径，换资源加载方式时这里不用动。
  // 三级回退：专属封面 → 通用默认封面 → 纯渐变底（--gal-fallback-art）。
  // 选中角标：圆圈 + 对勾，两者布尔隔开——圆的笔画被对勾用 mask 挖开，对勾末端落在圆外。
  // 两者画在同一个 20×20 网格里，所以挖口宽度与笔画粗细永远一致；mask id 带上模块 id，
  // 六张卡各一份，不会互相引用。
  function galleryCheckHtml(mid) {
    const cut = 'gal-check-cut-' + mid;
    const d = 'M5 10.6 8.6 14.2 16.4 4.4';
    return '<svg class="task-gallery-check" viewBox="0 0 20 20" aria-hidden="true">'
      + '<defs><mask id="' + cut + '" maskUnits="userSpaceOnUse" x="0" y="0" width="20" height="20">'
      + '<rect width="20" height="20" fill="#fff"></rect>'
      + '<path d="' + d + '" fill="none" stroke="#000" stroke-width="5.6"'
      + ' stroke-linecap="round" stroke-linejoin="round"></path>'
      + '</mask></defs>'
      + '<circle cx="10" cy="10" r="7.3" fill="none" stroke="currentColor" stroke-width="1.7"'
      + ' mask="url(#' + cut + ')"></circle>'
      + '<path d="' + d + '" fill="none" stroke="currentColor" stroke-width="1.7"'
      + ' stroke-linecap="round" stroke-linejoin="round"></path>'
      + '</svg>';
  }

  // 标签只有模块名：emoji 图标压成白剪影后形状认不出，只是噪点（图标仍留在任务卡的模块摘要里）。
  function galleryCellHtml(m, inList) {
    const cover = m.cover || state.coverDefault || '';
    return '<button type="button" class="task-gallery-cell' + (inList ? ' task-gallery-cell--selected' : '')
      + (cover ? '' : ' task-gallery-cell--noart')   // 连默认封面都拿不到：直接落到渐变底
      + '" data-manage="' + esc(m.id) + '" title="' + (inList ? '点击移出列表' : '点击加入列表') + '">'
      + (cover ? '<img class="task-gallery-art" alt="" draggable="false" src="' + esc(cover) + '">' : '')
      + '<i class="task-gallery-scan"></i>'
      + (m.expired ? '<span class="task-gallery-flag">已过期</span>' : '')
      + '<span class="task-gallery-banner">'
      + '<span class="task-gallery-name">' + esc(m.name) + '</span>'
      + '</span>'
      + galleryCheckHtml(m.id)
      + '</button>';
  }

  // 极光按选中类差量挂载；网格重画、点选、清空之后都要同步一次
  function syncAurora(el) {
    if (window.MaaRMAurora) window.MaaRMAurora.sync(el);
  }

  function renderGallery(grid, filter, has) {
    const picked = has || ((id) => state.queue.order.includes(id));
    const list = filter === 'in'
      ? state.modules.filter((m) => picked(m.id))
      : filter === 'out'
        ? state.modules.filter((m) => !picked(m.id))
        : state.modules;
    grid.innerHTML = list.map((m) => galleryCellHtml(m, picked(m.id))).join('');
    syncAurora(grid);
  }

  // 封面加载失败：先换通用默认封面，再失败就退到纯渐变底。
  // error 不冒泡，所以挂捕获阶段；装饰件出问题不该留下一个空白块。
  function bindGalleryFallback(grid) {
    grid.addEventListener('error', (ev) => {
      const img = ev.target;
      if (!img || !img.classList || !img.classList.contains('task-gallery-art')) return;
      const fallback = state.coverDefault || '';
      if (fallback && !img.dataset.fellBack) {
        img.dataset.fellBack = '1';
        img.src = fallback;
        return;
      }
      const cell = img.parentNode;
      img.remove();
      if (cell) cell.classList.add('task-gallery-cell--noart');
    }, true);
  }

  // 右栏只有队列本身：数量不重复报（左侧卡头已不再显示，队列长度自己说话），
  // 说明文案也不占位置——卡片的选中态与「完成 / 清空」已经说明了怎么用。
  function queueAsideHtml() {
    return '<div class="card">'
      + '<div class="card-head"><h3>运行任务队列</h3></div>'
      + '<div class="card-body">'
      + '<ol class="manage-queue" id="manage-queue"></ol>'
      + '</div></div>'
      // 点卡片只改草稿：完成才写回队列，返回即丢弃；清空取消全部选择
      + '<div class="maarm-ach-actions">'
      + '<button class="maarm-btn maarm-btn--primary" id="manage-done" type="button">完成</button>'
      + '<button class="maarm-btn" id="manage-clear" type="button">清空</button>'
      + '</div>';
  }

  function renderManagePage(ctx) {
    let filter = 'all';
    let alive = true;
    // 草稿：进页面时复制一份当前队列。点卡片、清空都只改这份，点「完成」才一次写回；
    // 返回 / Esc / 关闭即丢弃，避免「没确认也生效」。
    const draft = {
      order: state.queue.order.slice(),
      enabled: Object.assign({}, state.queue.enabled),
      force: false,
    };
    const has = (mid) => draft.order.indexOf(mid) !== -1;
    ctx.main.innerHTML = '<section class="card maarm-ach-group">'
      + '<div class="card-head"><h3>模块列表</h3></div>'
      + '<div class="card-body"><div class="task-gallery-wrap">'
      + '<div class="task-gallery" id="manage-grid"></div></div></div>'
      + '</section>';
    ctx.aside.innerHTML = queueAsideHtml();
    ctx.seg.innerHTML = '<button class="maarm-ach-filter is-active" type="button" data-module-filter="all">全部</button>'
      + '<button class="maarm-ach-filter" type="button" data-module-filter="in">已入列</button>'
      + '<button class="maarm-ach-filter" type="button" data-module-filter="out">未入列</button>';

    const grid = ctx.main.querySelector('#manage-grid');
    const listEl = ctx.aside.querySelector('#manage-queue');
    const clearBtn = ctx.aside.querySelector('#manage-clear');

    // 两处数量（左卡头「3 / 6 已入列」+ 进度条、右卡头「3 / 6」)已去掉：同一个数在
    // 一屏里说两遍，右边的进度条又窄到只能当滚动条。队列长度由列表自己说明。
    function syncHeads() {
      if (clearBtn) clearBtn.disabled = draft.order.length === 0;
    }

    // ---------- 右栏队列：按日志的方式出现 / 消失 ----------
    // 不整体重排 innerHTML：节点一出生就是终态，动画就没得演了。改为按模块 id 差量——
    // 新增的行先以 0 高挂上（下一帧再加 is-in，让 grid-template-rows 从 0fr 走起来），
    // 移除的行先标 is-out 收拢，收完再从文档里摘掉。
    const pad2 = (n) => String(n).padStart(2, '0');
    const rowHtml = () => '<div class="q-clip"><div class="q-line"><div class="q-in">'
      + '<i></i><span></span></div></div></div>';

    function liveRows() {
      return Array.prototype.filter.call(listEl.children, (li) => (
        li.classList.contains('manage-queue__row') && !li.classList.contains('is-out')));
    }

    function leaveRow(li) {
      if (li.classList.contains('is-out')) return;
      li.classList.remove('is-in');
      li.classList.add('is-out');
      setTimeout(() => { if (li.parentNode) li.parentNode.removeChild(li); }, 340);
    }

    let queueFirstPaint = true;

    function renderQueue() {
      if (!listEl) return;
      const order = draft.order;

      // 1) 退场：草稿里已经没有的行先收拢
      liveRows().forEach((li) => {
        if (order.indexOf(li.dataset.mid) === -1) leaveRow(li);
      });

      // 2) 空态：与队列行同一套进出（它是提示，不是队列项）
      const emptyEl = listEl.querySelector('.manage-queue__empty');
      if (order.length && emptyEl) {
        leaveRow(emptyEl);
      } else if (!order.length && !emptyEl) {
        const li0 = document.createElement('li');
        li0.className = 'manage-queue__empty';
        li0.innerHTML = rowHtml();
        li0.querySelector('span').textContent = '还没有任务，点左侧卡片加入。';
        listEl.appendChild(li0);
        requestAnimationFrame(() => li0.classList.add('is-in'));
      }

      // 3) 逐位对齐 + 新建
      order.forEach((mid, i) => {
        let li = liveRows().find((row) => row.dataset.mid === mid) || null;
        const fresh = !li;
        if (fresh) {
          const m = modOf(mid);
          li = document.createElement('li');
          li.className = 'manage-queue__row';
          li.dataset.mid = mid;
          li.innerHTML = rowHtml();
          li.querySelector('span').textContent = m ? m.name : mid;
        }
        const rows = liveRows();
        if (rows[i] !== li) listEl.insertBefore(li, rows[i] || null);
        li.querySelector('i').textContent = pad2(i + 1);
        if (fresh) {
          // 首屏把六行错开一点，像日志逐行打出来；之后的单条增删立刻落位
          const clip = li.querySelector('.q-clip');
          const delay = queueFirstPaint ? Math.min(i, 5) * 55 : 0;
          clip.style.transitionDelay = delay + 'ms';
          requestAnimationFrame(() => li.classList.add('is-in'));
          setTimeout(() => { clip.style.transitionDelay = ''; }, 700);
        }
      });

      // 4) 最后一行不出分隔线（:last-child 会被退场中的行占住）
      const rows = liveRows();
      rows.forEach((r, i) => r.classList.toggle('is-last', i === rows.length - 1));

      listEl.classList.toggle('is-empty', !order.length);
      queueFirstPaint = false;
    }

    function paint() {
      renderGallery(grid, filter, has);
      syncHeads();
      renderQueue();
    }

    async function toggleCell(cell) {
      if (state.is_running) {
        showError('运行中不能修改模块列表');
        return;
      }
      const mid = cell.dataset.manage;
      if (!has(mid)) {
        const m = modOf(mid);
        if (m && m.expired) {
          const ok = await confirmExpiredModule(mid);
          if (!ok || !alive) return;
          draft.force = true;
        }
        draft.order = draft.order.concat([mid]);
        draft.enabled[mid] = true;
      } else {
        draft.order = draft.order.filter((x) => x !== mid);
        delete draft.enabled[mid];
      }
      if (filter === 'all') {
        // 就地切类（不重建网格）：重建会让节点一出生就是终态，头图推近与极光的过渡就没了
        const inList = has(mid);
        cell.classList.toggle('task-gallery-cell--selected', inList);
        cell.title = inList ? '点击移出列表' : '点击加入列表';
      } else {
        renderGallery(grid, filter, has);
      }
      syncAurora(grid);
      syncHeads();
      renderQueue();
    }

    function clearAll() {
      draft.order = [];
      draft.enabled = {};
      draft.force = false;
      if (filter === 'all') {
        grid.querySelectorAll('.task-gallery-cell--selected').forEach((c) => {
          c.classList.remove('task-gallery-cell--selected');
          c.title = '点击加入列表';
        });
        syncAurora(grid);
      } else {
        renderGallery(grid, filter, has);
      }
      syncHeads();
      renderQueue();
    }

    async function commit() {
      const done = ctx.aside.querySelector('#manage-done');
      if (done) done.disabled = true;
      try {
        state.queue = await maarm.call('set_run_queue', {
          order: draft.order,
          enabled: draft.enabled,
          force: draft.force,
        });
        renderTaskList();
        if (!alive) return;
        ctx.close();
      } catch (err) {
        if (done) done.disabled = false;
        showError(err.message);
      }
    }

    const onSeg = (e) => {
      const b = e.target.closest('[data-module-filter]');
      if (!b) return;
      filter = b.dataset.moduleFilter;
      ctx.seg.querySelectorAll('[data-module-filter]').forEach((x) => {
        x.classList.toggle('is-active', x === b);
      });
      renderGallery(grid, filter, has);
    };
    const onGrid = (e) => {
      const cell = e.target.closest('[data-manage]');
      if (cell) toggleCell(cell);
    };
    ctx.seg.addEventListener('click', onSeg);
    grid.addEventListener('click', onGrid);
    bindGalleryFallback(grid);
    const doneBtn = ctx.aside.querySelector('#manage-done');
    if (doneBtn) doneBtn.addEventListener('click', commit);
    if (clearBtn) clearBtn.addEventListener('click', clearAll);

    paint();

    return () => {
      alive = false;
      ctx.seg.removeEventListener('click', onSeg);
      grid.removeEventListener('click', onGrid);
      if (doneBtn) doneBtn.removeEventListener('click', commit);
      if (clearBtn) clearBtn.removeEventListener('click', clearAll);
      // 页收了就把极光的 WebGL 上下文一并放掉：画布还连着 DOM，不主动释放会一直空转
      if (window.MaaRMAurora) MaaRMAurora.reset();
    };
  }

  // 模块选择整页层：原「管理模块」弹窗的入口与预热都走这里
  function openManageModal() {
    if (state.is_running) return null; // 运行中列表锁定（勾选/拖拽/增删同一把锁）
    return window.MaaRM.toolSheet.open('modules');
  }

  // ---------- 断点起点 ----------
  async function onPickBreakpoint(mid, stage) {
    if (state.is_running) return; // 运行中断点不可改（后端同拒）
    try {
      const resp = await maarm.call('set_start_from', { module_id: mid, stage });
      state.breakpoints = resp.breakpoints || {};
      const item = $('task-list').querySelector('[data-id="' + mid + '"]');
      if (item) item.querySelector('[data-stages]').innerHTML = stageListHtml(mid);
    } catch (e) {
      showError(e.message);
    }
  }

  // ---------- 展开面板 ----------
  function toggleExpand(mid, item) {
    state.expanded[mid] = !state.expanded[mid];
    item.classList.toggle('task-item--open', state.expanded[mid]);
    item.querySelector('.task-chev').setAttribute('aria-expanded', String(state.expanded[mid]));
    if (state.expanded[mid]) {
      if (isBuiltin(mid)) {
        // 步骤：面板由前端生成，且不接管数据/设置页（那两页是活动模块的）
        ensureConfig(mid).then(() => { renderBuiltinPanel(mid); refreshCard(mid); });
        return;
      }
      ensureConfig(mid).then(() => {
        renderConfigPanel(mid);   // 按模块 schema 通用渲染配置面板
        refreshCard(mid);         // 摘要 chips 跟进最新配置
      });
      renderModulePages(mid);    // 设置页与性能卡取当前卡片；看板中心按任务列表
    }
  }

  // ---------- 拖拽排序（指针驱动 + FLIP 让位预览） ----------
  // 不用 HTML5 原生拖拽：WebView2 里拖拽的 dragover 是否触发取决于载荷与宿主设置，
  // 一旦不触发就表现为「拖了没反应」（顺序从头到尾没变）。指针事件是同一套交互的
  // 确定性实现：按下手柄 → 移动时按指针所在卡片算落点 → 松开提交。
  let dragId = null;
  let liveOrder = null;
  let dragCommitted = false;
  const listEl = $('task-list');

  function captureRects() {
    const map = new Map();
    listEl.querySelectorAll('.task-item').forEach((n) => map.set(n.dataset.id, n.getBoundingClientRect()));
    return map;
  }
  // FLIP：先记旧位，DOM 移动后从位移差反向起步、过渡归零——让位动画的内核
  function flip(oldRects) {
    listEl.querySelectorAll('.task-item').forEach((n) => {
      if (n.dataset.id === dragId) return; // 被拖卡自身不参与（它的半透明占位就是落点预览）
      const old = oldRects.get(n.dataset.id);
      if (!old) return;
      const now = n.getBoundingClientRect();
      const dy = old.top - now.top;
      if (!dy) return;
      n.style.transition = 'none';
      n.style.transform = 'translateY(' + dy + 'px)';
      requestAnimationFrame(() => {
        n.style.transition = 'transform .24s cubic-bezier(0.2, 0.9, 0.25, 1)';
        n.style.transform = '';
        setTimeout(() => { n.style.transition = ''; }, 280);
      });
    });
  }
  function moveLive(id, toIndex) {
    const from = liveOrder.indexOf(id);
    if (from < 0 || from === toIndex) return;
    const oldRects = captureRects();
    liveOrder.splice(from, 1);
    liveOrder.splice(toIndex, 0, id);
    // 只移动现有节点（不重建），展开态/运行态样式原样保留
    liveOrder.forEach((x) => listEl.appendChild(listEl.querySelector('[data-id="' + x + '"]')));
    flip(oldRects);
  }

  function endDragVisual() {
    listEl.classList.remove('dragging-mode');
    listEl.querySelectorAll('.task-item--dragging').forEach((n) => n.classList.remove('task-item--dragging'));
  }

  // 一次拖拽只提交一次；顺序没变就不提交（点一下手柄不该产生一次保存）
  async function commitDragOrder() {
    if (dragCommitted) return;
    dragCommitted = true;
    const finalOrder = liveOrder;
    const wasDragging = !!dragId;
    dragId = null;
    liveOrder = null;
    endDragVisual();
    if (!wasDragging || !finalOrder) return;
    if (finalOrder.join() === state.queue.order.join()) return;
    try {
      state.queue = await maarm.call('set_run_queue', { order: finalOrder, enabled: state.queue.enabled });
      renderTaskList();
    } catch (e) {
      showError('保存排序失败: ' + e.message);
      renderTaskList(); // 后端拒绝：按服务器状态回滚
    }
  }

  listEl.addEventListener('pointerdown', (e) => {
    if (state.is_running || e.button !== 0) return;
    const item = e.target.closest('.task-item');
    if (!item || !e.target.closest('.task-grip')) return;
    e.preventDefault();               // 别让按下变成选中文字/触发点击展开
    dragId = item.dataset.id;
    dragCommitted = false;
    liveOrder = state.queue.order.slice();
    listEl.classList.add('dragging-mode');
    item.classList.add('task-item--dragging');
    const grip = item.querySelector('.task-grip');
    if (grip && grip.setPointerCapture) {
      try { grip.setPointerCapture(e.pointerId); } catch (_) { /* 指针已失效：忽略 */ }
    }
  });

  document.addEventListener('pointermove', (e) => {
    if (!dragId) return;
    const hit = document.elementFromPoint(e.clientX, e.clientY);
    const target = hit && hit.closest ? hit.closest('.task-item') : null;
    if (!target || target.dataset.id === dragId) return;
    const without = liveOrder.filter((x) => x !== dragId);
    const r = target.getBoundingClientRect();
    const after = e.clientY > r.top + r.height / 2;
    moveLive(dragId, without.indexOf(target.dataset.id) + (after ? 1 : 0));
  });

  document.addEventListener('pointerup', () => { if (dragId) commitDragOrder(); });
  document.addEventListener('pointercancel', () => { if (dragId) commitDragOrder(); });

  // ---------- 任务卡事件（展开 / 勾选 / 断点） ----------
  // 头栏任意空白处点击 = 展开/折叠（勾选框与拖拽手柄除外；箭头不再单独处理，
  // 点击它同样冒泡到这一层，避免双触发）
  listEl.addEventListener('click', (e) => {
    const item = e.target.closest('.task-item');
    if (!item || !item.dataset.id) return;
    const mid = item.dataset.id;
    const row = e.target.closest('.task-row');
    if (row && !e.target.closest('.task-check') && !e.target.closest('.task-grip')) {
      toggleExpand(mid, item);
      return;
    }
    const stageEl = e.target.closest('[data-stage]');
    if (stageEl && !state.is_running && state.queue.enabled[mid]) {
      onPickBreakpoint(mid, stageEl.dataset.stage);
    }
  });
  listEl.addEventListener('change', (e) => {
    if (!e.target.matches('[data-act="toggle"]')) return;
    const item = e.target.closest('.task-item');
    onToggleEnable(item.dataset.id, e.target.checked);
  });
  $('btn-manage').addEventListener('click', openManageModal);

  // ---------- 状态轮询 ----------
  // 后台进程可能在我们不知情时消失（收尾崩溃 / 被杀）。此时 RPC 全部失败，
  // 但界面若只是静默重试，状态栏会永远停在最后一次拿到的「停止中...」，
  // 按钮照旧可点却毫无反应——观感就是「停不下来」。连续失败到阈值即明说断连。
  const POLL_FAIL_LIMIT = 4;   // 4 次 × 250ms ≈ 1 秒问不到就认定断开
  let _pollFails = 0;
  let _offline = false;

  function markOffline() {
    if (_offline) return;
    _offline = true;
    setStatus('后台已断开（进程已退出），请重启程序', 'error');
    $('btn-start').disabled = true;
    $('btn-stop').disabled = true;
  }

  async function pollStatus() {
    try {
      const d = await maarm.call('get_status');
      _pollFails = 0;
      _offline = false;
      renderStatus(d);
      const runState = !!(d.is_running || d.worker_active);
      if (runState !== state._lastRunState) {
        state._lastRunState = runState;
        if (MaaRM.configPanel) MaaRM.configPanel.setLocked(runState);
        if (runState) {
          // 轮次受理：断点已被后端消费、上一轮结局清零——卡片切到 排队中/运行中 形态
          state.breakpoints = {};
          state.roundResult = null;
          renderTaskList();
        } else {
          renderTaskList(); // 轮次结束：各卡显示结局标记
        }
      }
      // 运行状态每秒刷一次：进度类数字在涨，只在跳变时刷看不出变化。
      // 只刷当前运行模块且其卡片已展开的面板；不存在模块专属分支。
      const runningMid = runState && d.current_module;
      if (runningMid && state.expanded[runningMid] && MaaRM.configPanel
          && MaaRM.configPanel.has(runningMid)
          && Date.now() - state._lastRecRefresh >= 1000) {
        state._lastRecRefresh = Date.now();
        maarm.call('get_module_config', { module_id: runningMid })
          .then((cfg) => {
            if (cfg && MaaRM.configPanel && MaaRM.configPanel.has(runningMid)) {
              MaaRM.configPanel.updateLive(runningMid, cfg);
            }
          })
          .catch((e) => console.error(e));
      }
      // 运行中当前模块/阶段变化 → 轻刷新对应卡（不重建面板，不打断选项编辑）
      if (runState && d.queue_run) {
        // 用队列当前项做高亮身份：内置步骤的 current_module 为空，
        // 拿它当 prev 会漏撤上一张卡的「运行中」，出现两张卡同时运行。
        const liveId = d.queue_run.current_module || '';
        const key = liveId + '|' + d.current_stage + '|' + d.queue_run.index;
        if (key !== state._lastLiveKey) {
          state._lastLiveKey = key;
          const prev = state._lastLiveModule;
          refreshCard(liveId);
          if (prev && prev !== liveId) refreshCard(prev); // 上一张卡从「运行中」换回「排队中」
          state._lastLiveModule = liveId;
        }
      } else if (!runState) {
        state._lastLiveKey = '';
        state._lastLiveModule = '';
      }
    } catch (e) {
      console.error(e);
      if (++_pollFails >= POLL_FAIL_LIMIT) markOffline();
    } finally {
      setTimeout(pollStatus, 250);
    }
  }

  function setStatus(text, mode) {
    const txt = $('status-text');
    txt.textContent = text;
    // 运行期文字带扫描光效，结束（就绪/停止中/出错）恢复常态；样式见 style.css「通用文字扫描光效」
    txt.classList.toggle('maarm-text-scan', mode === 'running');
    // 状态球只认状态名，不认文案：四种取值与 renderStatus 的判定分支一一对应
    if (window.StatusOrb) window.StatusOrb.setState(mode);
  }

  // 点停止后的本地乐观标记：抹平 RPC 在途与下一次轮询的间隙，轮次退出或发送失败时清掉
  let _stopRequested = false;
  let _lastStatus = null;

  function _renderStopButton(stopping, runState) {
    const btn = $('btn-stop');
    btn.disabled = !runState || stopping;
    btn.classList.toggle('is-stopping', stopping);
    const label = $('btn-stop-label');
    if (label) label.textContent = stopping ? '正在停止' : '停止';
  }

  function renderStatus(d) {
    _lastStatus = d;
    const runState = !!(d.is_running || d.worker_active);
    const phase = window.MaaRMStatusLabel.runPhase(d, _stopRequested);
    if (phase === 'idle') _stopRequested = false;
    state.is_running = d.is_running;
    state.queueRun = d.queue_run || null;
    state.currentModule = d.current_module || '';
    state.currentStage = d.current_stage || '';
    if (d.module_assets) state.moduleAssets = d.module_assets;
    if (d.round_result !== undefined) state.roundResult = d.round_result;
    $('btn-start').disabled = runState;
    _renderStopButton(phase === 'stopping', runState);
    // 「当前」只认阶段名与运行项名（内置步骤没有阶段，显示步骤名而不是导航图在试的
    // 节点名）；规则与 PEEP 标题栏同源，见 js/status-label.js。
    const activeLabel = window.MaaRMStatusLabel.activeLabel(d);
    if (phase === 'stopping') {
      setStatus('停止中...', 'stopping');
    } else if (activeLabel) {
      setStatus('运行中 · 当前: ' + activeLabel, 'running');
    } else if (phase === 'running' || d.queue_run || d.is_running || d.worker_active) {
      setStatus('运行中...', 'running');
    } else if (d.model_ok === false) {
      // 资源缺失由轮询字段持续点亮（get_status.model_ok），资源恢复后自然回到就绪
      setStatus('插件资源缺失', 'error');
    } else {
      setStatus('系统就绪', 'ready');
    }
    MaaRM.renderPerfCard(d.perf);
    refreshDashboardRunState(); // 绿点与页码运行态：只改指示位，不重拉看板
  }

  // ---------- 运行控制 ----------
  // 三秒倒计时：按钮双层内容形变（样式见 style.css 的 maarm-start-* 区块），JS 只切类与编排；
  // 数字滚动是纯 CSS 数列，3s 与其 animation 周期配对，改一处必须同步另一处。
  let _startCountdownTimer = null;

  function _cancelStartCountdown() {
    if (_startCountdownTimer) {
      clearTimeout(_startCountdownTimer);
      _startCountdownTimer = null;
    }
    const btn = $('btn-start');
    btn.classList.remove('maarm-start--counting');
    btn.removeAttribute('aria-label');
  }

  // 成就事实上报：前端只报原始事件，时间窗在后端判定（后端不信前端时间）。
  // 静默发射、不 await：写盘延迟不得串进 3 秒倒计时的启动路径。
  function _noteUiEvent(event) {
    try {
      Promise.resolve(maarm.call('note_ui_event', { event })).catch(() => {});
    } catch (e) {
      /* 通道未就绪：成就旁路，不影响运行 */
    }
  }

  async function _doStart() {
    try {
      await maarm.call('start', {});
      // 断点消费即清（与后端同口径）：本次计划的起点已用掉，下次回从头跑
      state.breakpoints = {};
    } catch (e) {
      console.error(e);
      // 缺少 ViGEmBus 驱动：弹出下载引导（而非仅 toast）
      // （showVigemDialog 在 app.js 定义、晚于本文件加载，故经 MaaRM 延迟取用）
      if (e && e.message && e.message.indexOf('VIGEM_BUS_MISSING') !== -1) {
        MaaRM.showVigemDialog(e.message);
        return;
      }
      reportError('toast', '启动失败: ' + e.message);
    }
  }

  $('btn-start').onclick = () => {
    if (state.is_running) return;
    // 倒计时进行中再次点击 = 取消
    if (_startCountdownTimer) {
      _noteUiEvent('start_cancel');
      _cancelStartCountdown();
      return;
    }
    _noteUiEvent('start_click');
    const btn = $('btn-start');
    btn.classList.add('maarm-start--counting');
    btn.setAttribute('aria-label', '即将启动，倒计时 3 秒，再点一次取消');
    _startCountdownTimer = setTimeout(() => {
      _startCountdownTimer = null;
      btn.classList.remove('maarm-start--counting');
      btn.removeAttribute('aria-label');
      _doStart(); // 倒计时结束才真正启动
    }, 3000);
  };

  $('btn-stop').onclick = async () => {
    const btn = $('btn-stop');
    if (btn.disabled || _stopRequested) return;
    // 0 毫秒本地反馈：不等 RPC 回包与 250ms 轮询，立即切「正在停止」与状态球「--」动画
    _stopRequested = true;
    _renderStopButton(true, true);
    setStatus('停止中...', 'stopping');
    try {
      await maarm.call('stop');
    } catch (e) {
      _stopRequested = false;
      console.error(e);
      showError('停止指令发送失败: ' + (e && e.message ? e.message : e));
      if (_lastStatus) renderStatus(_lastStatus);
    }
  };

  if (window.MaaRM.toolSheet) {
    window.MaaRM.toolSheet.register('modules', {
      up: '主控',
      title: '模块选择',
      render: renderManagePage,
    });
  }

  // 本模块拥有的预热面：模块选择子页。入口只按 order 跑，不关心页面内部结构。
  window.MaaRM.registerWarmup({
    label: '模块管理',
    order: 10,
    async run() {
      const modal = openManageModal();
      if (!modal) return null;   // 运行中列表锁定，弹窗打不开（不算失败）
      try {
        const ready = await waitFor(() => modal.card.querySelector('.task-gallery-cell'), 900);
        await twoFrames();
        return ready;
      } finally {
        modal.close();
      }
    },
  });

  // ---------- 导出到 window.MaaRM ----------
  Object.assign(window.MaaRM, {
    renderTaskList, pollStatus, setStatus, noteConfigSaved, openManageModal,
  });
})();
