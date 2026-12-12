// MaaRM shell 前端 —— 环境中心与注册表权限体检。
// 从 settings.js 拆出：启动体检、权限优化 / 可选依赖 / 运行环境三个分组及其子页。
// 共享物（maarm / showError / openModal / escHtml）经 window.MaaRM 取用。
(function () {
  'use strict';

  const { maarm, showError, openModal, escHtml, waitFor } = window.MaaRM;

  // ---------- 注册表权限优化（启动体检 + 环境中心「权限优化」tab） ----------
  // 渲染单个优化项（三态行式卡片）：available===false→无需处理；optimized→已优化；否则待优化。
  // 状态 pill 与操作按钮同处底部一行紧邻；值/路径/后果等技术细节收进 <details> 默认折叠。
  // 样式统一走 style.css 的 .opt-* 类（复用设计令牌，不再堆内联样式）。
  function optimizerItemHtml(it) {
    const na = it.available === false;
    const state = na ? 'na' : (it.optimized ? 'done' : 'todo');
    const pillText = na ? '无需处理' : (it.optimized ? '已优化' : '待优化');
    const optsText = it.options
      ? Object.keys(it.options)
        .map((k) => escHtml(k) + ' = ' + escHtml(it.options[k])).join(' · ')
      : '';
    const currentTxt = (it.current === null || it.current === undefined)
      ? '未设置（系统默认）'
      : (it.options && it.options[String(it.current)]
          ? escHtml(it.options[String(it.current)]) + '（值 ' + escHtml(it.current) + '）'
          : escHtml(it.current));
    // protocol_command 的动作落在子键 shell\open\command（+ NoOpenWith 标记），路径行按 kind 拼装
    const pathLines = (it.paths && it.paths.length ? it.paths : [it.path])
      .map((p) => it.kind === 'protocol_command'
        ? escHtml(it.hive) + '\\' + escHtml(p) + '\\shell\\open\\command（默认值 = 空）<br>'
          + escHtml(it.hive) + '\\' + escHtml(p) + '\\' + escHtml(it.value_name) + '（标记值）'
        : escHtml(it.hive) + '\\' + escHtml(p) + '\\' + escHtml(it.value_name))
      .join('<br>');
    let actions = '';
    if (!na) {
      if (!it.optimized) {
        actions += '<button class="opt-btn opt-btn--primary opt-apply" data-id="' + escHtml(it.id) + '">'
          + escHtml(it.apply_label || '优化') + '</button>';
      }
      actions += '<button class="opt-btn opt-btn--ghost opt-restore" data-id="' + escHtml(it.id) + '">'
        + escHtml(it.restore_label || '恢复默认') + '</button>';
    }
    if (it.prompt_ignored) {
      actions += '<button class="opt-btn opt-btn--ghost opt-unignore" data-id="' + escHtml(it.id) + '">恢复启动提醒</button>';
    }
    const note = (na && it.unavailable_note)
      ? '<p class="opt-item-note">' + escHtml(it.unavailable_note) + '</p>' : '';
    return '<div class="opt-item opt-item--' + state + '">'
      + '<div class="opt-item-title">' + escHtml(it.name) + '</div>'
      + '<div class="opt-item-effect">' + escHtml(it.effect) + '</div>'
      + note
      + '<details class="opt-details"><summary>技术细节</summary><div class="opt-details-body">'
      + '<p>值：<b>' + escHtml(it.value_name) + '</b>　可选值：' + optsText + '　当前：' + currentTxt + '</p>'
      + '<p class="opt-path">' + pathLines + '</p>'
      + '<p>后果：' + escHtml(it.detail) + '</p>'
      + '</div></details>'
      + '<div class="opt-item-foot"><span class="opt-pill opt-pill--' + state + '">' + pillText + '</span>'
      + '<span class="opt-actions">' + actions + '</span></div>'
      + '</div>';
  }

  // 写入单个优化项，返回错误信息（null = 成功）
  async function applyOptimization(id, value) {
    try {
      await maarm.call('set_registry_optimization', { id: id, value: value });
      return null;
    } catch (e) {
      return e.message;
    }
  }

  // 设置单个优化项的启动提醒忽略状态（true=忽略，false=恢复），返回错误信息
  async function applyPromptIgnore(id, ignored) {
    try {
      await maarm.call('set_optimization_prompt_ignored', { id: id, ignored: ignored });
      return null;
    } catch (e) {
      return e.message;
    }
  }

  // ---------- 环境中心：可选依赖 tab ----------
  // 收录判据：缺失不阻断核心功能、降级路径一句话说得清、修复动作可引导；硬前置不进。
  // 条目两类来源：字体由前端自检（document.fonts.check 是渲染层真源）；
  // 驱动由侧车检测（get_optional_dependencies，与启动拦截 VIGEM_BUS_MISSING 同源）。
  // 驱动类只引导到官方发布页，不代装；外链走逻辑目标名白名单（open_external_url）。
  function fontDepItemHtml(ready) {
    const actions = ready
      ? '<span class="opt-item-note" style="margin-top:0">当前界面正在使用该字体</span>'
      : '<button type="button" class="opt-btn opt-btn--primary dep-guide" data-target="noto_font">打开下载页</button>';
    return '<div class="opt-item ' + (ready ? 'opt-item--done' : 'opt-item--todo') + '">'
      + '<div class="opt-item-title">界面字体 Noto Sans SC（思源黑体）</div>'
      + '<div class="opt-item-effect">思源字形：小字号更锐利，500/600 为真实字重，界面文字更清爽。'
      + '未安装时界面回落微软雅黑，功能不受影响。</div>'
      + '<details class="opt-details"><summary>技术细节</summary><div class="opt-details-body">'
      + '<p>检测方式：页面内 document.fonts.check（渲染层真源，当前状态即实探结果）。</p>'
      + '<p>降级路径：字体栈回落 Microsoft YaHei UI。</p>'
      + '<p>后果：仅影响观感；安装到系统后重启本程序生效。</p>'
      + '</div></details>'
      + '<div class="opt-item-foot"><span class="opt-pill opt-pill--' + (ready ? 'done' : 'todo') + '">'
      + (ready ? '已就绪' : '未检测到') + '</span>'
      + '<span class="opt-actions">' + actions + '</span></div>'
      + '</div>';
  }

  function depItemHtml(it) {
    const ready = it.state === 'ready';
    const actions = ready
      ? '<span class="opt-item-note" style="margin-top:0">当前可用</span>'
      : '<button type="button" class="opt-btn opt-btn--primary dep-guide" data-target="' + escHtml(it.guide_target) + '">'
        + escHtml(it.guide_label || '打开官方页') + '</button>';
    return '<div class="opt-item ' + (ready ? 'opt-item--done' : 'opt-item--todo') + '">'
      + '<div class="opt-item-title">' + escHtml(it.name) + '</div>'
      + '<div class="opt-item-effect">' + escHtml(it.effect) + '</div>'
      + '<details class="opt-details"><summary>技术细节</summary><div class="opt-details-body">'
      + '<p>降级路径：' + escHtml(it.degrade) + '</p>'
      + '<p class="opt-path">官方页：' + escHtml(it.official) + '</p>'
      + '<p>后果：' + escHtml(it.detail) + '</p>'
      + '</div></details>'
      + '<div class="opt-item-foot"><span class="opt-pill opt-pill--' + (ready ? 'done' : 'todo') + '">'
      + (ready ? '已就绪' : '未检测到') + '</span>'
      + '<span class="opt-actions">' + actions + '</span></div>'
      + '</div>';
  }

  async function renderDepList(depEl, opts) {
    let items;
    try {
      const d = await maarm.call('get_optional_dependencies');
      items = d.items || [];
    } catch (e) {
      depEl.innerHTML = '<p class="maarm-modal-error">读取可选依赖失败: ' + escHtml(e.message) + '</p>';
      return null;
    }
    let fontReady = false;
    try { fontReady = document.fonts.check('12px "Noto Sans SC"'); } catch (e) { fontReady = false; }
    const total = items.length + 1;
    const missing = items.filter((it) => it.state !== 'ready').length + (fontReady ? 0 : 1);
    const summary = missing
      ? '<b class="opt-num--todo">' + missing + '</b> 项缺失（可选项） · <b class="opt-num--done">' + (total - missing) + '</b> 项就绪'
      : '<b class="opt-num--done">' + total + '</b> 项可选依赖全部就绪';
    // 子页把计数放在分组卡头与右栏总览，不再在卡身重复一条汇总
    const head = (opts && opts.page)
      ? ''
      : '<div class="opt-summary"><span class="opt-summary-text">' + summary + '</span></div>';
    depEl.innerHTML = head
      + '<div class="dep-note">这里收录的都是可选项：缺失不影响核心功能，只影响体验与可选玩法；'
      + '安装动作只做引导，由你确认后自行完成。</div>'
      + fontDepItemHtml(fontReady)
      + items.map(depItemHtml).join('');
    return { total: total, missing: missing };
  }

  // ---------- 环境中心：运行环境 tab ----------
  // WebView2 是渲染硬前置（缺失即界面不可用），不放进「可选依赖」；这里只做版本展示
  // 与用户主动触发的更新。下载源与验签都在宿主侧，前端不持有地址。
  function runtimeItemHtml(st, msg) {
    const installed = st && st.installed ? String(st.installed) : '';
    const running = st && st.running ? String(st.running) : '';
    const ready = !!installed;
    const restart = ready && running && running !== installed;
    const state = !ready ? 'na' : (restart ? 'todo' : 'done');
    const pill = !ready ? '读取失败' : (restart ? '待重启' : '已就绪');
    const line = !ready
      ? '无法读取运行时版本。'
      : '已安装 ' + installed
        + (running && running !== installed ? ' · 当前界面仍在用 ' + running : '');
    const lastCheck = st && st.lastCheck ? String(st.lastCheck) : '';
    const ageDays = Number(st && st.checkAgeDays);
    const stale = !!(st && st.channelStale);
    const healthLine = lastCheck
      ? '自动更新上次成功检查：' + lastCheck
        + (Number.isFinite(ageDays) && ageDays >= 0 ? '（' + ageDays + ' 天前）' : '')
      : '自动更新检查时间未知';
    const healthNote = stale
      ? '<p class="opt-item-note" style="color:var(--maarm-warning,#f59e0b)">'
        + '超过 90 天未成功检查，自动更新通道可能已失效；建议在系统设置里修复 Edge。'
        + '</p>'
      : '';
    const note = msg ? '<p class="opt-item-note">' + escHtml(msg) + '</p>' : '';
    const official = '<button type="button" class="opt-btn opt-btn--ghost dep-guide" '
      + 'data-target="webview2">打开官方页</button>';
    // 三种状态给三种动作：待重启只该重启，已就绪只留轻量检查入口，不再常驻红色主按钮
    let actions;
    if (!ready) {
      actions = '<button type="button" class="opt-btn opt-btn--primary" data-wv2="update">'
        + '尝试修复</button>' + official;
    } else if (restart) {
      actions = '<button type="button" class="opt-btn opt-btn--primary" data-wv2="restart">'
        + '重启本程序</button>' + official;
    } else {
      actions = '<span class="opt-item-note" style="margin-top:0">当前界面正在使用该版本</span>'
        + '<button type="button" class="opt-btn opt-btn--ghost" data-wv2="update" '
        + 'title="下载微软官方安装包并安装（约 1.7MB）">更新运行时</button>'
        + official;
    }
    return '<div class="opt-item opt-item--' + state + '">'
      + '<div class="opt-item-title">Edge WebView2 运行时</div>'
      + '<div class="opt-item-effect">本程序界面的渲染引擎。版本过旧会影响新特性与安全修复；'
      + '更新只在你点击后进行，不在后台改动系统。</div>'
      + '<p class="opt-item-note">' + escHtml(line) + '</p>'
      + '<p class="opt-item-note">' + escHtml(healthLine) + '</p>'
      + healthNote
      + note
      + '<details class="opt-details"><summary>技术细节</summary><div class="opt-details-body">'
      + '<p>安装器：微软官方 WebView2 引导程序（约 1.7MB）。下载后先校验微软签名，通过才执行。</p>'
      + '<p>来源：固定为微软官方跳转；最终地址必须落在 microsoft.com 域，否则中止。</p>'
      + '<p>没有单独的轻量版本查询：微软只提供这个安装器，每次都会下载约 1.7MB 并幂等安装；'
      + '已是最新时安装器不会改动系统。</p>'
      + '<p>生效方式：安装完成需重启本程序，当前界面才会换用新版本。</p>'
      + '</div></details>'
      + '<div class="opt-item-foot"><span class="opt-pill opt-pill--' + state + '">' + pill + '</span>'
      + '<span class="opt-actions">' + actions + '</span></div>'
      + '</div>';
  }

  async function renderRuntimeList(el, msg) {
    const head = '<div class="dep-note">这是运行本程序所必需的浏览器内核。'
      + '更新动作只在你点击后执行，不会在后台改动系统。</div>';
    el.innerHTML = head + '<p class="opt-item-note">正在读取…</p>';
    try {
      const st = await maarm.call('webview2_status');
      el.innerHTML = head + runtimeItemHtml(st, msg);
    } catch (e) {
      el.innerHTML = head
        + '<p class="maarm-modal-error">读取 WebView2 状态失败：'
        + escHtml(e && e.message ? e.message : e) + '</p>';
    }
  }

  // 环境中心（设置页入口）：左主栏三个垂直分组——
  // 权限优化（注册表优化，三档汇总 + 一键全部）、可选依赖（ViGEmBus 驱动 / 界面字体，
  // 检测 + 引导）、运行环境（WebView2 硬前置：版本展示 + 用户主动触发的更新）；
  // 右栏是总览 + 编号定位索引 + 快捷操作。
  function jumpButton(idx, key, name, active) {
    return '<button type="button" class="env-jump' + (active ? ' is-active' : '')
      + '" data-env-jump="' + key + '"' + (active ? ' aria-current="true"' : '') + '>'
      + '<i class="env-jump__idx">' + idx + '</i>'
      + '<span class="env-jump__label">' + name + '</span>'
      + '<span class="env-jump__count" id="env-jump-' + key + '">…</span></button>';
  }

  function renderEnvPage(ctx) {
    let alive = true;
    let items = [];
    let depTotal = 0;
    let depReady = 0;
    let runtimeLabel = '…';
    ctx.main.innerHTML =
      '<section class="card maarm-ach-group" id="env-sec-perm" data-env-sec="perm">'
      + '<div class="card-head"><h3>权限优化</h3><div class="maarm-ach-group__meta">'
      + '<span class="maarm-ach-group__count" id="env-perm-count"></span>'
      + '<span class="maarm-ach-group__bar"><i id="env-perm-bar"></i></span>'
      + '</div></div><div class="card-body" id="opt-center-list"></div></section>'
      + '<section class="card maarm-ach-group" id="env-sec-dep" data-env-sec="dep">'
      + '<div class="card-head"><h3>可选依赖</h3><div class="maarm-ach-group__meta">'
      + '<span class="maarm-ach-group__count" id="env-dep-count"></span>'
      + '<span class="maarm-ach-group__bar"><i id="env-dep-bar"></i></span>'
      + '</div></div><div class="card-body" id="dep-center-list"></div></section>'
      + '<section class="card maarm-ach-group" id="env-sec-runtime" data-env-sec="runtime">'
      + '<div class="card-head"><h3>运行环境</h3><div class="maarm-ach-group__meta">'
      + '<span class="maarm-ach-group__count" id="env-runtime-count"></span>'
      + '<span class="maarm-ach-group__bar"><i id="env-runtime-bar"></i></span>'
      + '</div></div><div class="card-body" id="runtime-center-list"></div></section>';
    ctx.aside.innerHTML =
      '<div class="card">'
      + '<div class="card-head"><h3>总览</h3><span class="maarm-ach-meta">环境体检</span></div>'
      + '<div class="card-body">'
      + '<div class="maarm-ach-sum"><div class="maarm-ach-sum__num"><b id="env-sum-done">0</b>'
      + '<span>/ <span id="env-sum-all">0</span> 项已优化设置</span></div>'
      + '<div class="maarm-ach-sum__pct" id="env-sum-pct">0%</div></div>'
      + '<div class="maarm-ach-sum__track"><div class="maarm-ach-sum__fill" id="env-sum-fill" style="width:0%"></div></div>'
      + '<nav class="env-jump-list" aria-label="页面定位">'
      + '<div class="env-jump-list__title">页面定位</div>'
      + jumpButton('01', 'perm', '权限优化', true)
      + jumpButton('02', 'dep', '可选依赖', false)
      + jumpButton('03', 'runtime', '运行环境', false)
      + '</nav>'
      + '<p class="maarm-ach-hint">优化只改本机系统设置，随时可恢复默认；依赖缺失会自动降级，'
      + '不影响核心功能。点定位条目可跳到对应分组。</p>'
      + '</div></div>'
      + '<div class="card"><div class="card-head"><h3>快捷操作</h3></div>'
      + '<div class="card-body maarm-ach-actions">'
      + '<button class="maarm-btn maarm-btn--primary" id="env-apply-all" type="button">一键优化全部</button>'
      + '</div></div>';

    const permEl = ctx.main.querySelector('#opt-center-list');
    const depEl = ctx.main.querySelector('#dep-center-list');
    const runtimeEl = ctx.main.querySelector('#runtime-center-list');
    const permCount = ctx.main.querySelector('#env-perm-count');
    const permBar = ctx.main.querySelector('#env-perm-bar');
    const depCount = ctx.main.querySelector('#env-dep-count');
    const depBar = ctx.main.querySelector('#env-dep-bar');
    const runtimeCount = ctx.main.querySelector('#env-runtime-count');
    const runtimeBar = ctx.main.querySelector('#env-runtime-bar');
    const sumDone = ctx.aside.querySelector('#env-sum-done');
    const sumAll = ctx.aside.querySelector('#env-sum-all');
    const sumPct = ctx.aside.querySelector('#env-sum-pct');
    const sumFill = ctx.aside.querySelector('#env-sum-fill');
    const jumpPerm = ctx.aside.querySelector('#env-jump-perm');
    const jumpDep = ctx.aside.querySelector('#env-jump-dep');
    const jumpRuntime = ctx.aside.querySelector('#env-jump-runtime');
    const applyAll = ctx.aside.querySelector('#env-apply-all');

    function syncSummary() {
      if (!alive) return;
      const todo = items.filter((it) => it.available !== false && !it.optimized);
      const done = items.filter((it) => it.available !== false && it.optimized).length;
      const avail = done + todo.length;
      const pct = avail ? Math.round((done / avail) * 100) : 0;
      if (sumDone) sumDone.textContent = String(done);
      if (sumAll) sumAll.textContent = String(avail);
      if (sumPct) sumPct.textContent = pct + '%';
      if (sumFill) sumFill.style.width = pct + '%';
      if (permCount) permCount.textContent = done + ' / ' + avail + ' 已优化';
      if (permBar) permBar.style.width = pct + '%';
      if (jumpPerm) jumpPerm.textContent = done + ' / ' + avail;
      if (jumpDep) jumpDep.textContent = depTotal ? (depReady + ' / ' + depTotal) : '…';
      if (jumpRuntime) jumpRuntime.textContent = runtimeLabel;
      if (applyAll) {
        applyAll.disabled = !todo.length;
        applyAll.textContent = todo.length ? '一键优化全部（' + todo.length + ' 项）' : '已全部优化';
      }
      // 三个分组的数据是异步到的，高度变过之后要重算当前分组；否则首屏会停在「运行环境」
      if (typeof requestAnimationFrame === 'function') requestAnimationFrame(syncLocator);
    }

    async function renderPerm() {
      try {
        const d = await maarm.call('get_registry_optimizations');
        if (!alive) return;
        items = d.items || [];
        permEl.innerHTML = items.length
          ? items.map(optimizerItemHtml).join('')
          : '<p class="maarm-modal-error">当前系统没有可用的注册表优化项</p>';
        syncSummary();
      } catch (e) {
        if (!alive) return;
        permEl.innerHTML = '<p class="maarm-modal-error">刷新失败: ' + escHtml(e.message) + '</p>';
      }
    }

    async function renderDep() {
      const r = await renderDepList(depEl, { page: true });
      if (!alive) return;
      if (r) { depTotal = r.total; depReady = r.total - r.missing; }
      if (depCount) depCount.textContent = depTotal ? (depReady + ' / ' + depTotal + ' 已就绪') : '读取失败';
      if (depBar) depBar.style.width = (depTotal ? (depReady / depTotal) * 100 : 0) + '%';
      syncSummary();
    }

    async function renderRuntime(msg) {
      await renderRuntimeList(runtimeEl, msg);
      if (!alive) return;
      const pill = runtimeEl.querySelector('.opt-pill');
      runtimeLabel = pill ? pill.textContent.trim() : '读取失败';
      if (runtimeCount) runtimeCount.textContent = runtimeLabel;
      if (runtimeBar) {
        runtimeBar.style.width = runtimeLabel === '已就绪'
          ? '100%' : (runtimeLabel === '待重启' ? '50%' : '0%');
      }
      syncSummary();
    }

    function setActiveLocator(active) {
      ctx.aside.querySelectorAll('[data-env-jump]').forEach((b) => {
        const on = b.dataset.envJump === active;
        b.classList.toggle('is-active', on);
        if (on) b.setAttribute('aria-current', 'true');
        else b.removeAttribute('aria-current');
      });
    }
    function syncLocator() {
      if (!alive) return;
      const secs = ctx.main.querySelectorAll('[data-env-sec]');
      if (!secs.length) return;
      const line = ctx.main.getBoundingClientRect().top + 24;
      let active = secs[0].dataset.envSec;
      secs.forEach((sec) => {
        if (sec.getBoundingClientRect().top <= line) active = sec.dataset.envSec;
      });
      if (ctx.main.scrollTop + ctx.main.clientHeight >= ctx.main.scrollHeight - 4) {
        active = secs[secs.length - 1].dataset.envSec;
      }
      setActiveLocator(active);
    }
    ctx.main.addEventListener('scroll', syncLocator, { passive: true });
    ctx.aside.querySelectorAll('[data-env-jump]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const sec = ctx.main.querySelector('[data-env-sec="' + btn.dataset.envJump + '"]');
        if (sec) sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
    });

    async function onClick(ev) {
      const guideBtn = ev.target.closest('.dep-guide');
      if (guideBtn) {
        try {
          await maarm.call('open_external_url', { target: guideBtn.dataset.target });
        } catch (e) {
          showError('打开链接失败: ' + e.message);
        }
        return;
      }
      const wv2Btn = ev.target.closest('[data-wv2]');
      if (wv2Btn) {
        if (wv2Btn.disabled) return;
        const mode = wv2Btn.dataset.wv2;
        wv2Btn.disabled = true;
        if (mode === 'restart') {
          wv2Btn.textContent = '正在重启…';
          try {
            await maarm.call('app_restart', {});
          } catch (e) {
            showError('重启失败：' + (e && e.message ? e.message : e));
            await renderRuntime('重启未成功，可手动关闭后重新打开本程序。');
          }
          return;
        }
        wv2Btn.textContent = '下载安装中…';
        wv2Btn.title = '正在下载并安装微软官方安装包（约 1.7MB）';
        try {
          const res = await maarm.call('webview2_update', {});
          const after = res && res.after ? String(res.after) : '';
          const msg = res && res.changed
            ? '已更新到 ' + after + '，重启本程序后生效。'
            : '安装程序已完成；版本未变化，说明当前已是最新版本。';
          await renderRuntime(msg);
        } catch (e) {
          showError('更新 WebView2 失败：' + (e && e.message ? e.message : e));
          await renderRuntime('更新未完成，可稍后重试，或打开官方页面手动安装。');
        }
        return;
      }
      const applyAllBtn = ev.target.closest('#env-apply-all, .opt-apply-all');
      if (applyAllBtn) {
        applyAllBtn.disabled = true;
        const its = ((await maarm.call('get_registry_optimizations')).items) || [];
        const todo = its.filter((it) => it.available !== false && !it.optimized);
        const fails = [];
        for (const it of todo) {
          const err = await applyOptimization(it.id, it.optimized_value);
          if (err) fails.push(it.name + '：' + err);
        }
        // 成功不播报：列表刷新后各项状态自己会说话；只有失败才需要打扰
        if (fails.length) showError('部分优化失败：' + fails.join('；'));
        await renderPerm();
        return;
      }
      const applyBtn = ev.target.closest('.opt-apply');
      const restoreBtn = ev.target.closest('.opt-restore');
      const unignoreBtn = ev.target.closest('.opt-unignore');
      const btn = applyBtn || restoreBtn || unignoreBtn;
      if (!btn) return;
      btn.disabled = true;
      let err;
      if (applyBtn) err = await applyOptimization(applyBtn.dataset.id, 0);
      else if (restoreBtn) err = await applyOptimization(restoreBtn.dataset.id, 1);
      else err = await applyPromptIgnore(unignoreBtn.dataset.id, false);
      if (err) showError(err);
      await renderPerm(); // 无论成败都刷新（失败项状态不变，按钮随重渲染恢复可用）
    }
    ctx.sheet.addEventListener('click', onClick);

    renderPerm();
    renderDep();
    renderRuntime();
    syncLocator();

    return () => {
      alive = false;
      ctx.main.removeEventListener('scroll', syncLocator);
      ctx.sheet.removeEventListener('click', onClick);
    };
  }

  function openOptimizerCenter() {
    return window.MaaRM.toolSheet.open('env');
  }

  if (window.MaaRM.toolSheet) {
    window.MaaRM.toolSheet.register('env', {
      up: '设置',
      title: '环境中心',
      render: renderEnvPage,
    });
  }

  // 启动体检：存在未优化且未忽略的项则弹一键优化引导（按项忽略，新增优化项不受影响）
  async function checkRegistryOptimizations() {
    let pending;
    try {
      const d = await maarm.call('get_registry_optimizations');
      // available === false = 目标应用已安装、该项无需处理，不进体检提醒
      pending = (d.items || []).filter((it) => !it.optimized && !it.prompt_ignored && it.available !== false);
    } catch (e) {
      console.error('权限体检失败:', e);
      return;
    }
    if (!pending.length) return;
    openModal({
      title: '检测到 ' + pending.length + ' 项系统权限可优化',
      titleColor: 'var(--maarm-warning,#f59e0b)',
      bodyHtml: pending.map((it) =>
        '<p class="maarm-modal-text">'
        + '<b>' + escHtml(it.name) + '</b>：' + escHtml(it.effect) + '</p>').join('')
        + '<p class="maarm-modal-text--sub">'
        + '详情与手动调整见 设置 → 运行环境。</p>',
      buttons: [
        {
          text: '一键优化（推荐）', primary: true,
          onClick: async (modal) => {
            const fails = [];
            for (const it of pending) {
              const err = await applyOptimization(it.id, it.optimized_value);
              if (err) fails.push(it.name + '：' + err);
            }
            if (fails.length) showError('部分优化失败：' + fails.join('；'));
            modal.close();
          }
        },
        {
          // 按项忽略（持久化 profile）：这些项不再弹启动提醒；以后新增的优化项照常提醒
          text: '下次不再提醒',
          onClick: async (modal) => {
            const fails = [];
            for (const it of pending) {
              const err = await applyPromptIgnore(it.id, true);
              if (err) fails.push(it.name + '：' + err);
            }
            // 关闭弹窗即反馈；恢复入口在 设置 → 运行环境 各项的「恢复启动提醒」按钮上
            if (fails.length) showError('部分忽略失败：' + fails.join('；'));
            modal.close();
          }
        },
        { text: '暂不', onClick: (modal) => modal.close() },
      ],
    });
  }

  // 本模块拥有的预热面：环境中心三个分组（现在同屏渲染，不再翻页签）。
  // 占位文案「正在读取…」不算就绪；回包失败的「…失败：」文案也不算。
  window.MaaRM.registerWarmup({
    label: '环境中心',
    order: 30,
    async run() {
      // 遮罩已被总时限放行：不再开窗。开完再检查会留下一张「用户眼前自己关掉」的窗
      if (window.MaaRM.warmupReleased && window.MaaRM.warmupReleased()) return null;
      const modal = openOptimizerCenter();
      if (!modal) return false;
      try {
        return await waitFor(() => {
          const main = modal.card.querySelector('#tool-main');
          if (!main) return false;
          const ready = (sel) => {
            const el = main.querySelector(sel);
            if (!el) return false;
            const t = el.textContent.trim();
            if (t.indexOf('失败') >= 0) return false;
            return !!(el.querySelector('.opt-item') || el.querySelector('.maarm-modal-error'));
          };
          return ready('#opt-center-list') && ready('#dep-center-list') && ready('#runtime-center-list');
        }, 2400);
      } finally {
        modal.close();
      }
    },
  });

  Object.assign(window.MaaRM, { checkRegistryOptimizations, openOptimizerCenter });

  // 测试缝：node --test 下 require 本文件即可直调渲染函数（浏览器里 module 不存在）。
  // 只导出纯构造函数与读取入口，不新增对外接口。
  const testApi = {
    optimizerItemHtml,
    depItemHtml,
    fontDepItemHtml,
    renderDepList,
    checkRegistryOptimizations,
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = testApi;
})();
