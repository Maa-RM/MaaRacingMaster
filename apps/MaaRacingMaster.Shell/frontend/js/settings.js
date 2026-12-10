// MaaRM shell 前端 —— 设置页控件与模块「数据/设置」页。
// 数据页看板中心在 js/dashboard.js；环境中心与注册表体检在 js/env-center.js；
// 配置面板由插件声明、js/config-panel.js 通用渲染。跨文件调用经 window.MaaRM（见文件末尾导出）。
(function () {
  'use strict';

  // 共享物导入（js/rpc.js、js/modal.js、js/preview.js 已先行加载）
  const {
    maarm, $, state, showError, reportError, postWindowAction, escHtml,
    waitFor, twoFrames,
    setPreviewPlayState, enterPreviewFullscreen, exitPreviewFullscreen,
  } = window.MaaRM;

  // 调试文件夹（设置页入口）：先给用户数据目录的占用总览，再由面板按钮跳资源管理器。
  // 子页先开、回包到达后填明细；统计在 sidecar 侧同步完成（本机 3.6 万文件约 0.08s）。
  const USAGE_KEY_RE = /^[a-z][a-z0-9-]*$/; // 目录键要拼进 class 名，只收安全字符

  // 与资源管理器同口径：1024 进制、沿用 KB/MB/GB 字样；小数字数按量级收敛
  function fmtBytes(n) {
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let v = Number(n) || 0;
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
    const dec = i === 0 ? 0 : (v >= 100 ? 0 : (i >= 3 ? 2 : 1));
    return v.toFixed(dec) + ' ' + units[i];
  }

  function usagePage(ctx) {
    let alive = true;
    ctx.main.innerHTML = '<section class="card maarm-ach-group">'
      + '<div class="card-head"><h3>目录明细</h3>'
      + '<span class="maarm-ach-meta" id="usage-total">正在读取…</span></div>'
      + '<div class="card-body"><ul class="space-list" id="usage-list">'
      + '<li class="space-row"><span class="space-main">'
      + '<span class="maarm-ach-hint" style="margin:0">正在读取…</span></span></li>'
      + '</ul></div></section>';
    ctx.aside.innerHTML = '<div class="card">'
      + '<div class="card-head"><h3>总览</h3>'
      + '<span class="maarm-ach-meta" id="usage-count"></span></div>'
      + '<div class="card-body">'
      + '<div class="space-chart"><div class="space-donut" id="usage-donut"></div>'
      + '<div class="space-donut-center"><b id="usage-donut-total">…</b><span>合计占用</span></div></div>'
      + '<p class="space-root" id="usage-root"></p>'
      + '<p class="maarm-ach-hint">调试数据只留在本机；反馈问题时可以直接打开目录打包。</p>'
      + '</div></div>'
      + '<div class="card"><div class="card-head"><h3>操作</h3></div>'
      + '<div class="card-body maarm-ach-actions">'
      + '<button class="maarm-btn maarm-btn--primary" id="usage-open" type="button">打开文件夹</button>'
      + '</div></div>';

    const listEl = ctx.main.querySelector('#usage-list');
    const totalEl = ctx.main.querySelector('#usage-total');
    const countEl = ctx.aside.querySelector('#usage-count');
    const donutEl = ctx.aside.querySelector('#usage-donut');
    const donutTotal = ctx.aside.querySelector('#usage-donut-total');
    const rootEl = ctx.aside.querySelector('#usage-root');
    const openBtn = ctx.aside.querySelector('#usage-open');

    async function load() {
      let d;
      try {
        d = await maarm.call('get_data_usage');
      } catch (e) {
        if (!alive) return;
        listEl.innerHTML = '<li class="space-row"><span class="space-main">'
          + '<span class="maarm-modal-error">读取目录占用失败: ' + escHtml(e.message) + '</span></span></li>';
        totalEl.textContent = '读取失败';
        openBtn.disabled = true;
        return;
      }
      if (!alive) return;
      const dirs = Array.isArray(d && d.dirs) ? d.dirs : [];
      const total = Number(d && d.total) || 0;
      // 扇区按累计字节切分：每段接上一段的终点，零字节目录自然没有扇区
      let acc = 0;
      const stops = [];
      dirs.forEach((x) => {
        const bytes = Number(x.bytes) || 0;
        if (bytes <= 0 || total <= 0) return;
        const from = (acc / total) * 360;
        acc += bytes;
        stops.push('var(--maarm-usage-' + x.key + ', var(--maarm-foreground-dim)) '
          + from.toFixed(2) + 'deg ' + (acc / total * 360).toFixed(2) + 'deg');
      });
      listEl.innerHTML = dirs.map((x) => {
        const key = USAGE_KEY_RE.test(String(x.key)) ? x.key : 'unknown';
        return '<li class="space-row">'
          + '<span class="space-dot space-dot--' + key + '"></span>'
          + '<div class="space-main">'
          + '<div class="space-name">' + escHtml(x.key) + '</div>'
          + '<div class="space-desc">' + escHtml(x.label) + '</div>'
          + '</div>'
          + '<span class="space-size">' + fmtBytes(x.bytes) + '</span>'
          + '</li>';
      }).join('');
      totalEl.textContent = fmtBytes(total);
      countEl.textContent = dirs.length + ' 个目录';
      donutEl.style.background = stops.length
        ? 'conic-gradient(from -90deg, ' + stops.join(', ') + ')'
        : 'var(--maarm-border)';
      donutTotal.textContent = fmtBytes(total);
      rootEl.textContent = (d && d.root) || '';
    }

    const onOpen = async () => {
      try {
        await maarm.call('open_user_data_folder', {});
        ctx.close();
      } catch (e) {
        showError('打开文件夹失败: ' + e.message);
      }
    };
    openBtn.addEventListener('click', onOpen);
    load();

    return () => {
      alive = false;
      openBtn.removeEventListener('click', onOpen);
    };
  }

  // 预热调用（opts.forWarmup）：遮罩已被总时限放行时不再开页，
  // 免得在用户眼前闪一张自己会关的子页。
  function openDataUsage(opts) {
    if (opts && opts.forWarmup && window.MaaRM.warmupReleased && window.MaaRM.warmupReleased()) return null;
    return window.MaaRM.toolSheet.open('usage');
  }

  if (window.MaaRM.toolSheet) {
    window.MaaRM.toolSheet.register('usage', {
      up: '设置',
      title: '调试数据占用',
      render: usagePage,
    });
  }

  // ---------- 模块「数据/设置」页（两模块共用同一套模板，id 带模块前缀）----------
  // 数据页的模块差异由看板中心的 block 内容承载；页面骨架不按模块分叉。

  // 性能卡（通用）：所有模块共用一套模板。
  // 资源面（CPU / GPU）由 core 采样器供数；模块行由后端按声明下发
  // （perf.rows），前端不认识任何模块——新增模块只声明行，这里零改动。
  //
  // 形态：一块磁贴就是一张图。右上角是器件大字与型号（弱装饰），左上角是器件图标，
  // 左下角是读数，曲线与渐变面积铺满整格。数字带白色晕影，曲线穿过时仍可读。
  function perfKpiTile(mid, kind, label, icon) {
    const grad = (tone, from) => `
                    <linearGradient id="${mid}-perf-${kind}-${tone}-grad" gradientUnits="userSpaceOnUse"
                                    x1="0" y1="0" x2="0" y2="26">
                      <stop offset="0%" stop-color="${from}" stop-opacity="${tone === 'total' ? '0.20' : '0.24'}"></stop>
                      <stop offset="55%" stop-color="${from}" stop-opacity="${tone === 'total' ? '0.06' : '0.07'}"></stop>
                      <stop offset="100%" stop-color="${from}" stop-opacity="0"></stop>
                    </linearGradient>`;
    return `
            <div class="perf-kpi">
              ${MaaRMIcons.svg(icon, {class: 'perf-kpi-icon'})}
              <div class="perf-kpi-mark">
                <span class="perf-kpi-word" aria-hidden="true">${label}</span>
                <span class="perf-kpi-sub" id="${mid}-perf-${kind}-sub"></span>
              </div>
              <svg class="perf-kpi-spark" id="${mid}-perf-${kind}-spark" viewBox="0 0 100 26"
                   preserveAspectRatio="none" aria-hidden="true">
                <defs>${grad('total', '#8B93A7')}${grad('prog', '#E5484D')}
                </defs>
                <path id="${mid}-perf-${kind}-total-area" fill="url(#${mid}-perf-${kind}-total-grad)" d=""></path>
                <path id="${mid}-perf-${kind}-prog-area" fill="url(#${mid}-perf-${kind}-prog-grad)" d=""></path>
                <path class="spark-line spark-line--total" id="${mid}-perf-${kind}-total-line" d=""></path>
                <path class="spark-line spark-line--prog" id="${mid}-perf-${kind}-prog-line" d=""></path>
              </svg>
              <div class="perf-kpi-nums">
                <span class="num num--total"><b id="${mid}-perf-${kind}">--</b><em>%</em></span>
                <span class="num num--prog"><b id="${mid}-perf-${kind}-prog">--</b><em>%</em></span>
              </div>
            </div>`;
  }

  function perfCard(mid) {
    return `
        <div class="card card-flex perf-card">
          <div class="card-head">
            <h3>性能监控</h3>
            <span class="perf-health" id="${mid}-perf-health"></span>
          </div>
          <div class="card-body">
            <div class="perf-kpis">${perfKpiTile(mid, 'cpu', 'CPU', 'cpu')}${perfKpiTile(mid, 'gpu', 'GPU', 'gpu')}
            </div>
            <div class="perf-rows" id="${mid}-perf-rows"></div>
            <button class="perf-threads" id="${mid}-perf-threads" type="button"
                    aria-expanded="true">
              <svg class="perf-caret" viewBox="0 0 10 10" aria-hidden="true">
                <path d="M3.5 1.5 L7 5 L3.5 8.5" fill="none" stroke="currentColor"
                      stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round"/>
              </svg>
              <span>线程明细</span>
              <span class="perf-threads-meta" id="${mid}-perf-threads-meta"></span>
            </button>
            <div class="perf-threads-body" id="${mid}-perf-threads-body">
              <div id="${mid}-perf-thread-rows"></div>
            </div>
          </div>
        </div>`;
  }

  // 数据页模板：左列性能监控；右列看板中心 + 实时预览。
  // 看板中心对所有模块同一套骨架，模块差异只在后端下发的 block 内容里。
  function defaultDataCards(mid) {
    return `
      <div class="page-inner">
      <div class="col-left">
        <!-- 性能监控 -->
        ${perfCard(mid)}
      </div>

      <div class="col-right">
        ${MaaRM.dashboardCenterCard()}

        <!-- 实时预览 -->
        <div class="card card-flex preview-card" id="${mid}-preview-card">
          <!-- 悬浮窗接管期间的占位符（三态互斥，见 previewMode） -->
          <div class="preview-away" id="${mid}-preview-away">
            <span>PEEP 离家出走啦~</span>
          </div>
          <div class="card-head">
            <h3>实时预览</h3>
            <div class="log-head-actions">
              <button class="icon-btn" id="${mid}-btn-preview-float" type="button" title="悬浮窗显示（脱离主界面）">
                ${MaaRMIcons.svg('picture-in-picture-2')}
              </button>
              <button class="icon-btn" id="${mid}-btn-preview-max" type="button" title="全屏">
                <morph-icon reduced-motion="user"></morph-icon>
              </button>
              <button class="icon-btn" id="${mid}-btn-preview-toggle" type="button" title="开始预览">
                ${MaaRMIcons.svg('media-play', {class: 'icon-play'})}
                ${MaaRMIcons.svg('media-pause', {class: 'icon-pause'})}
              </button>
            </div>
          </div>
          <div class="preview-wrap">
            <div class="preview-canvas">
              <img class="preview-img" id="${mid}-preview-img" alt="PEEP 实时预览">
              <div class="preview-empty" id="${mid}-preview-empty">
                ${MaaRMIcons.svg('camera')}
                <span data-peep-empty-text>PEEP 开启后显示实时画面</span>
              </div>
            </div>
          </div>
        </div>
      </div>
      </div>`;
  }

  // 设置页默认模板
  function defaultSettingsCards(mid) {
    return `
      <div class="page-inner">
      <div class="col-left">
        <!-- 调试选项 -->
        <div class="card">
          <div class="card-head"><h3>调试选项</h3></div>
          <div class="card-body card-body--col">
            <div class="option-row">
              <button class="maarm-toggle" id="${mid}-toggle-debug" role="switch" aria-checked="false"></button>
              <div class="option-main">
                <div class="option-title">DEBUG 截图与记录</div>
                <p class="option-desc">保存调试图与运行数据，供排查问题使用</p>
              </div>
              <span class="option-note">约 300MB/分钟，用完记得关</span>
            </div>
            <div class="option-row">
              <button class="maarm-toggle" id="${mid}-toggle-estop" role="switch" aria-checked="false"></button>
              <div class="option-main">
                <div class="option-title">紧急停止快捷键</div>
                <p class="option-desc">程序自动操作时，同时按下任意两个键立即停止</p>
              </div>
              <span class="option-note">仅本次启动有效，重启后需重开</span>
            </div>
            <div class="option-row">
              <button class="maarm-toggle" id="${mid}-toggle-filelog" role="switch" aria-checked="false"></button>
              <div class="option-main">
                <div class="option-title">日志记录</div>
                <p class="option-desc">把运行日志与玩法记录写入本地文件，关闭时只在界面显示</p>
              </div>
              <span class="option-note">默认关闭</span>
            </div>
            <div class="option-row">
              <button class="maarm-toggle" id="${mid}-toggle-intent" role="switch" aria-checked="false"></button>
              <div class="option-main">
                <div class="option-title">仅显示意图</div>
                <p class="option-desc">程序只把光标移到目标位置，由你自己点击</p>
              </div>
              <span class="option-note">关闭时自动点击</span>
            </div>
          </div>
        </div>

        <!-- 运行选项 -->
        <div class="card">
          <div class="card-head"><h3>运行选项</h3></div>
          <div class="card-body card-body--col">
            <div class="option-row">
              <button class="maarm-toggle" id="${mid}-toggle-mutegame" role="switch" aria-checked="false"></button>
              <div class="option-main">
                <div class="option-title">运行时静音游戏</div>
                <p class="option-desc">运行期间静音游戏，方便听其他声音</p>
              </div>
              <span class="option-note">结束后恢复原音量</span>
            </div>
            <div class="option-row">
              <button class="maarm-toggle" id="${mid}-toggle-boostprio" role="switch" aria-checked="false"></button>
              <div class="option-main">
                <div class="option-title">性能优先</div>
                <p class="option-desc">提高本程序的 CPU 优先级，系统繁忙时更跟手</p>
              </div>
              <span class="option-note">立即生效，重启后保持</span>
            </div>
          </div>
        </div>

        <!-- 点击方式 -->
        <div class="card clickmode-card">
          <div class="card-head"><h3>点击方式</h3></div>
          <div class="card-body">
            <div class="radio-grid radio-grid--clickmode">
              <div class="maarm-radio-card maarm-radio-card--selected" data-clickmode="real">
                <div class="radio-inner">
                  <div class="maarm-radio-dot"></div>
                  <div class="option-main">
                    <div class="radio-title"><strong>前台(鼠标)</strong><span class="badge-recommend">稳定</span></div>
                    <p class="radio-desc">把游戏切到前台，移动鼠标点击</p>
                  </div>
                </div>
                <div class="clickmode-popover" role="tooltip">
                  <svg class="mg-svg" viewBox="0 0 280 124" aria-label="前台鼠标原理演示">
                    <rect x="6" y="6" width="268" height="112" rx="8" fill="#f8fafc" stroke="#e2e8f0" />
                    <!-- 其他工作窗口 -->
                    <rect x="18" y="18" width="136" height="72" rx="6" fill="#ffffff" stroke="#cbd5e1" stroke-dasharray="3 2" />
                    <text x="26" y="32" font-size="8.5" fill="#64748b">其他窗口</text>
                    <!-- 切到前台的游戏窗口 -->
                    <g class="mg-real-win">
                      <rect x="96" y="26" width="152" height="80" rx="7" fill="#ffffff" stroke="#e11d48" stroke-width="1.8" />
                      <rect x="96" y="26" width="152" height="16" rx="7" fill="#ffe4e6" />
                      <text x="105" y="37" font-size="8.5" font-weight="700" fill="#be123c">游戏窗口（切至前台）</text>
                      <rect x="174" y="64" width="52" height="22" rx="5" fill="#e11d48" />
                      <text x="200" y="78" text-anchor="middle" font-size="8.5" font-weight="600" fill="#ffffff">目标</text>
                      <circle class="mg-pulse mg-pulse--real" cx="200" cy="75" r="9" fill="none" stroke="#fb7185" stroke-width="2.2" />
                    </g>
                    <!-- 移动的光标 -->
                    <g class="mg-real-cursor">
                      <path d="M0,0 L0,15 L4.2,11.8 L7.5,18 L9.8,16.8 L6.5,10.6 L11.2,10.6 Z" fill="#0f172a" stroke="#ffffff" stroke-width="1.2" />
                    </g>
                  </svg>
                </div>
              </div>

              <div class="maarm-radio-card" data-clickmode="bg_winpos">
                <div class="radio-inner">
                  <div class="maarm-radio-dot"></div>
                  <div class="option-main">
                    <div class="radio-title"><strong>后台(游戏动·鼠标不动)</strong><span class="badge-recommend">推荐单屏</span></div>
                    <p class="radio-desc">鼠标不动，游戏窗口瞬移到鼠标下点击后复位</p>
                  </div>
                </div>
                <div class="clickmode-popover" role="tooltip">
                  <svg class="mg-svg" viewBox="0 0 280 124" aria-label="游戏动鼠标不动原理演示">
                    <rect x="6" y="6" width="268" height="112" rx="8" fill="#f8fafc" stroke="#e2e8f0" />
                    <!-- 底层瞬移的游戏窗口 -->
                    <g class="mg-winpos-win">
                      <rect x="18" y="30" width="124" height="76" rx="7" fill="#eff6ff" stroke="#3b82f6" stroke-width="1.6" />
                      <rect x="18" y="30" width="124" height="15" rx="7" fill="#dbeafe" />
                      <text x="26" y="40.5" font-size="8.5" font-weight="700" fill="#1d4ed8">游戏（底层瞬移）</text>
                      <rect x="86" y="66" width="44" height="20" rx="5" fill="#3b82f6" />
                      <text x="108" y="79" text-anchor="middle" font-size="8.5" font-weight="600" fill="#ffffff">目标</text>
                      <circle class="mg-pulse mg-pulse--winpos" cx="108" cy="76" r="9" fill="none" stroke="#60a5fa" stroke-width="2.2" />
                    </g>
                    <!-- 前台遮挡窗口 -->
                    <rect x="114" y="18" width="148" height="90" rx="7" fill="rgba(255,255,255,0.78)" stroke="#94a3b8" stroke-dasharray="4 3" />
                    <text x="122" y="31" font-size="8.5" fill="#475569">你的工作窗口（保持焦点）</text>
                    <!-- 静止光标 -->
                    <g transform="translate(202, 74)">
                      <path d="M0,0 L0,15 L4.2,11.8 L7.5,18 L9.8,16.8 L6.5,10.6 L11.2,10.6 Z" fill="#0f172a" stroke="#ffffff" stroke-width="1.2" />
                      <text x="14" y="12" font-size="8" font-weight="700" fill="#0f172a">不动</text>
                    </g>
                  </svg>
                </div>
              </div>

              <div class="maarm-radio-card" data-clickmode="bg_cursor">
                <div class="radio-inner">
                  <div class="maarm-radio-dot"></div>
                  <div class="option-main">
                    <div class="radio-title"><strong>后台(鼠标动·游戏不动)</strong><span class="badge-recommend">推荐副屏/多屏</span></div>
                    <p class="radio-desc">游戏窗口全程不动，光标瞬移点击后归位</p>
                  </div>
                </div>
                <div class="clickmode-popover" role="tooltip">
                  <svg class="mg-svg" viewBox="0 0 280 124" aria-label="鼠标动游戏不动原理演示">
                    <rect x="6" y="6" width="268" height="112" rx="8" fill="#f8fafc" stroke="#e2e8f0" />
                    <!-- 静止的游戏窗口 -->
                    <rect x="18" y="24" width="128" height="82" rx="7" fill="#eff6ff" stroke="#3b82f6" stroke-width="1.6" />
                    <rect x="18" y="24" width="128" height="15" rx="7" fill="#dbeafe" />
                    <text x="26" y="34.5" font-size="8.5" font-weight="700" fill="#1d4ed8">游戏（纹丝不动）</text>
                    <rect x="88" y="64" width="44" height="20" rx="5" fill="#3b82f6" />
                    <text x="110" y="77" text-anchor="middle" font-size="8.5" font-weight="600" fill="#ffffff">目标</text>
                    <circle class="mg-pulse mg-pulse--cursor" cx="110" cy="74" r="9" fill="none" stroke="#60a5fa" stroke-width="2.2" />
                    <!-- 轨迹线 -->
                    <line x1="112" y1="74" x2="224" y2="58" stroke="#93c5fd" stroke-width="1.5" stroke-dasharray="4 3" />
                    <text x="172" y="52" text-anchor="middle" font-size="8" font-weight="600" fill="#2563eb">瞬移点击后归位</text>
                    <!-- 瞬移光标 -->
                    <g class="mg-cursor-pointer">
                      <path d="M0,0 L0,15 L4.2,11.8 L7.5,18 L9.8,16.8 L6.5,10.6 L11.2,10.6 Z" fill="#0f172a" stroke="#ffffff" stroke-width="1.2" />
                    </g>
                  </svg>
                </div>
              </div>
            </div>

            <p class="capture-note">切换立即生效；悬停选项可查看原理演示</p>
          </div>
        </div>

      </div>

      <div class="col-right">
        <!-- 快捷工具：目录占用面板、环境中心、成就管理三个入口 -->
        <div class="card">
          <div class="card-head"><h3>快捷工具</h3></div>
          <div class="card-body">
            <div class="tool-grid">
              <button class="maarm-tool-btn" data-tool="folder">
                ${MaaRMIcons.svg('folder-open', {class: 'maarm-tool-btn-icon'})}
                <span class="maarm-tool-btn-label">调试文件夹</span>
              </button>
              <button class="maarm-tool-btn" data-tool="env">
                ${MaaRMIcons.svg('settings', {class: 'maarm-tool-btn-icon'})}
                <span class="maarm-tool-btn-label">运行环境</span>
              </button>
              <button class="maarm-tool-btn" data-tool="achievements">
                ${MaaRMIcons.svg('trophy', {class: 'maarm-tool-btn-icon'})}
                <span class="maarm-tool-btn-label">成就管理</span>
              </button>
            </div>
          </div>
        </div>
      </div>
      </div>`;
  }

  // 任务列表为空时，「数据/设置」页的占位内容
  const EMPTY_MODULE_HTML =
    '<div class="card"><div class="card-head"><h3>没有面板模块</h3></div>' +
    '<div class="card-body"><p class="module-desc">请在主控页「运行任务」卡片上展开任意模块，或点右上角 ⚙ 添加模块。</p></div></div>';

  // 按模块渲染「数据/设置」页并绑定控件事件（面板模块只决定性能卡与设置页前缀；
  // 看板中心的主体来自任务列表）
  function renderModulePages(moduleId) {
    // 无面板模块：两页只放占位内容、不挂模块控件；panelModuleId 置空后，
    // 轮询里所有带模块前缀的取值都会落空并由各自的判空守卫跳过。
    if (!moduleId) {
      MaaRM.panelModuleId = '';
      const dataHost = $('page-data');
      const settingsHost = $('page-settings');
      if (MaaRM.resetPreviewState) MaaRM.resetPreviewState();
      if (dataHost) dataHost.innerHTML = EMPTY_MODULE_HTML;
      if (settingsHost) settingsHost.innerHTML = EMPTY_MODULE_HTML;
      return;
    }
    // 防注入白名单：moduleId 会拼入 HTML 模板（如 id="${mid}-..."），只接受后端注册表
    // 给出的模块 id（get_initial_state 的 modules），非法值退回注册表第一个
    // ——此前是硬编码回退 treasure，那会让合法但未定制的模块显示成鉴宝的页面。
    // （兼断 CodeQL js/xss-through-dom 污点：所有拼进模板的 mid 都出自本表）
    if (!state.modules.some((m) => m && m.id === moduleId)) {
      const first = state.modules.find((m) => m && m.id);
      if (!first) return;
      moduleId = first.id;
    }
    MaaRM.panelModuleId = moduleId;
    const dataPage = $('page-data');
    const settingsPage = $('page-settings');
    // 预览卡会被整体替换：先把放大态收掉，否则 #page-data 上的 preview-fs-active 残留
    if (MaaRM.resetPreviewState) MaaRM.resetPreviewState();
    if (dataPage) dataPage.innerHTML = defaultDataCards(moduleId);
    if (settingsPage) settingsPage.innerHTML = defaultSettingsCards(moduleId);
    bindModulePages(moduleId);
    if (MaaRM.applyPreviewState) MaaRM.applyPreviewState();
    refreshDebugState();
  }

  // ---------- switch aria 通用接线（免维护：约定优于配置） ----------
  // .option-row 结构里的 .maarm-toggle[role=switch] 自动关联同排 .option-title（名称）
  // 与 .option-desc（描述），引用 id 从开关自身 id 派生（<开关id>-label / -desc）。
  // 新开关按既有结构写即自动获得读屏播报，无需逐实例手写 aria 属性；
  // hasAttribute 守卫幂等，可对同一子树重复调用。
  function wireSwitchAria(root) {
    (root || document).querySelectorAll('.option-row').forEach((row) => {
      const sw = row.querySelector('.maarm-toggle[role="switch"]');
      if (!sw || sw.hasAttribute('aria-labelledby') || !sw.id) return; // 无 id 无法建立引用，跳过
      const title = row.querySelector('.option-title');
      if (!title) return;
      // 已显式命名的标题/说明保留原 id：文案会被程序改写（如录制开关随模式换说法），
      // 覆盖 id 会让那些更新函数找不到元素。
      if (!title.id) title.id = sw.id + '-label';
      sw.setAttribute('aria-labelledby', title.id);
      const desc = row.querySelector('.option-desc');
      if (desc) {
        if (!desc.id) desc.id = sw.id + '-desc';
        sw.setAttribute('aria-describedby', desc.id);
      }
    });
  }
  wireSwitchAria(document); // 静态 HTML 里的开关（如录制演示）脚本加载即接线

  // 绑定当前模块卡片上的控件事件（渲染后调用；旧节点随 innerHTML 替换一并销毁，无重复绑定）
  function bindModulePages(moduleId) {
    wireSwitchAria($('page-settings')); // 模板重渲染后新开关补接线（幂等）
    MaaRM.bindDashboardCenter();              // 数据页看板中心：翻页 / 标准动作 / 首次装载

    const p = (suffix) => $(moduleId + '-' + suffix);

    const tDebug = p('toggle-debug');
    const tEstop = p('toggle-estop');
    if (!tDebug || !tEstop) return;

    tDebug.addEventListener('click', async () => {
      const on = !toggleState(tDebug);
      setToggle(tDebug, on); // 先翻转视觉状态
      try {
        await maarm.call('set_debug_mode', { enabled: on });
      } catch (e) {
        console.error(e);
        showError(e.message);
        setToggle(tDebug, !on); // 回滚
      }
    });

    tEstop.addEventListener('click', async () => {
      const on = !toggleState(tEstop);
      setToggle(tEstop, on); // 先翻转视觉状态
      try {
        await maarm.call('set_emergency_stop', { enabled: on });
      } catch (e) {
        console.error(e);
        showError(e.message);
        setToggle(tEstop, !on); // 回滚
      }
    });

    // 日志记录开关：开启后才把日志写盘（sidecar 落 user_data_dir/logs，持久化 profile）
    const tFilelog = p('toggle-filelog');
    if (tFilelog) {
      tFilelog.addEventListener('click', async () => {
        const on = !toggleState(tFilelog);
        setToggle(tFilelog, on); // 先翻转视觉状态
        try {
          await maarm.call('set_file_logging', { enabled: on });
        } catch (e) {
          console.error(e);
          showError(e.message);
          setToggle(tFilelog, !on); // 回滚
        }
      });
    }

    // 仅显示意图开关：开启后只导航到目标、不确认点击（由用户自己按）
    const tIntent = p('toggle-intent');
    if (tIntent) {
      tIntent.addEventListener('click', async () => {
        const on = !toggleState(tIntent);
        setToggle(tIntent, on); // 先翻转视觉状态
        try {
          await maarm.call('set_intent_mode', { enabled: on });
        } catch (e) {
          console.error(e);
          showError(e.message);
          setToggle(tIntent, !on); // 回滚
        }
      });
    }

    // 运行选项：运行时静音游戏
    const tMuteGame = p('toggle-mutegame');
    if (tMuteGame) {
      tMuteGame.addEventListener('click', async () => {
        const on = !toggleState(tMuteGame);
        setToggle(tMuteGame, on); // 先翻转视觉状态
        try {
          await maarm.call('set_mute_game', { enabled: on });
        } catch (e) {
          console.error(e);
          showError(e.message);
          setToggle(tMuteGame, !on); // 回滚
        }
      });
    }

    const tBoostPrio = p('toggle-boostprio');
    if (tBoostPrio) {
      tBoostPrio.addEventListener('click', async () => {
        const on = !toggleState(tBoostPrio);
        setToggle(tBoostPrio, on); // 先翻转视觉状态
        try {
          await maarm.call('set_boost_priority', { enabled: on });
        } catch (e) {
          console.error(e);
          showError(e.message);
          setToggle(tBoostPrio, !on); // 回滚
        }
      });
    }

    // 实时预览卡：三个图标按钮 —— 悬浮窗 / 全屏 / 开关（三态互斥，见 previewMode）
    const previewToggle = p('btn-preview-toggle');
    const previewMax = p('btn-preview-max');
    const previewFloat = p('btn-preview-float');
    const previewCard = p('preview-card');
    if (previewMax) {
      const morphEl = previewMax.querySelector('morph-icon');
      if (morphEl) morphEl.icon = MaaRMIcons.node('scan'); // mount 后首个 icon 直接绘制不动画
    }

    if (previewToggle) {
      previewToggle.addEventListener('click', async () => {
        const on = !state.peepEnabled;
        setPreviewPlayState(on);      // 先翻转视觉状态
        try {
          await PeepConsumer.setPeep(maarm, on);
          state.peepEnabled = on;
        } catch (e) {
          console.error(e);
          showError(e.message);
          setPreviewPlayState(!on);   // 回滚
        }
      });
    }

    if (previewCard && previewMax) {
      previewMax.addEventListener('click', () => {
        if (previewCard.classList.contains('preview-card--fullscreen')) exitPreviewFullscreen(previewCard);
        else enterPreviewFullscreen(previewCard);
      });
    }

    if (previewFloat) {
      previewFloat.addEventListener('click', () => {
        // 三态互斥：全屏态点悬浮窗先退回普通态，不与悬浮窗形态并存
        if (previewCard && previewCard.classList.contains('preview-card--fullscreen')) {
          exitPreviewFullscreen(previewCard);
        }
        postWindowAction('peep-float');
      });
    }

    // 点击方式：三选项直接平铺单选 + 悬浮 1 秒浮现 MG 演示气泡
    const clickmodeCards = Array.from(document.querySelectorAll('.radio-grid--clickmode .maarm-radio-card[data-clickmode]'));
    clickmodeCards.forEach((card) => {
      let hoverTimer = null;
      const closePopover = () => {
        if (hoverTimer) { clearTimeout(hoverTimer); hoverTimer = null; }
        card.classList.remove('is-popover-open');
      };

      card.addEventListener('mouseenter', () => {
        closePopover();
        hoverTimer = setTimeout(() => {
          card.classList.add('is-popover-open');
          hoverTimer = null;
        }, 1000);
      });
      card.addEventListener('mouseleave', closePopover);

      card.addEventListener('click', async () => {
        closePopover();
        const mode = card.dataset.clickmode;
        if (!mode) return;
        syncClickModeUI(moduleId, mode);
        try {
          await maarm.call('set_click_mode', { mode });
        } catch (e) {
          console.error(e);
          showError(e.message);
        }
      });
    });

    // 快捷工具：folder → 目录占用面板（面板内再跳资源管理器）；env → 环境中心；
    // achievements → 成就管理整页覆盖层
    document.querySelectorAll('.maarm-tool-btn[data-tool]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.dataset.tool === 'folder') openDataUsage();
        else if (btn.dataset.tool === 'env') window.MaaRM.openOptimizerCenter();
        else if (btn.dataset.tool === 'achievements') MaaRM.achievements.open();
      });
    });
  }

  // 同步点击方式选中态
  function syncClickModeUI(_mid, mode) {
    const activeMode = mode || 'real';
    document.querySelectorAll('.radio-grid--clickmode .maarm-radio-card[data-clickmode]').forEach((card) => {
      card.classList.toggle('maarm-radio-card--selected', card.dataset.clickmode === activeMode);
    });
    return activeMode;
  }

  // 从后端回填当前模块的调试开关状态（切换模块后丢弃过期回填）
  async function refreshDebugState() {
    const mid = MaaRM.panelModuleId;
    try {
      const d = await maarm.call('get_debug_state');
      if (!d || MaaRM.panelModuleId !== mid) return; // 已切模块：丢弃
      // 判空防护：设置页 DOM 尚未渲染（或模板差异）时跳过对应回填，避免 null.classList 崩溃
      const safeToggle = (suffix, on) => { const el = $(mid + '-' + suffix); if (el) setToggle(el, on); };
      safeToggle('toggle-debug', !!d.debug_mode);
      state.peepEnabled = !!d.peep_enabled;
      setPreviewPlayState(!!d.peep_enabled);
      safeToggle('toggle-estop', !!d.emergency_stop_enabled);
      safeToggle('toggle-filelog', !!d.file_logging);
      safeToggle('toggle-mutegame', !!d.mute_game);
      safeToggle('toggle-boostprio', !!d.boost_priority);
      safeToggle('toggle-intent', !!d.intent_mode);
      syncClickModeUI(mid, d.click_mode);
    } catch (e) {
      console.error(e);
      showError('读取调试状态失败: ' + e.message);
    }
  }

  function toggleState(el) {
    return el.classList.contains('maarm-toggle--active');
  }
  function setToggle(el, on) {
    el.classList.toggle('maarm-toggle--active', on);
    el.setAttribute('aria-checked', String(on));
  }

  // 本模块拥有的预热面：数据占用子页（打开后等回包把目录明细填好）。
  window.MaaRM.registerWarmup({
    label: '数据占用',
    order: 20,
    async run() {
      const modal = await openDataUsage({ forWarmup: true });
      if (!modal) return false;
      try {
        const ready = await waitFor(() => {
          const total = modal.card.querySelector('#usage-total');
          if (!total) return false;
          const t = total.textContent;
          return t.indexOf('正在读取') < 0 && t.indexOf('读取失败') < 0;
        }, 900);
        await twoFrames();
        return ready;
      } finally {
        modal.close();
      }
    },
  });

  // ---------- 导出到 window.MaaRM ----------
  Object.assign(window.MaaRM, {
    renderModulePages,
    refreshDebugState,
    openDataUsage,
  });
})();
