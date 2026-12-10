// 工具子页：模块选择 / 环境中心 / 调试数据占用共用成就管理那套整页层。
// 只负责外壳与生命周期（开合、面包屑、返回、焦点环、进入动画），页面内容由各模块
// 经 register() 挂进来；页面自己管数据、动作与清理，控制器不认任何业务字段。
(function () {
  'use strict';

  const { $ } = window.MaaRM;

  // 进入动画沿用顶栏切页的节奏：420ms、对角错峰 200ms、位移 28px。
  // 不写 filter: blur——卡片在滚动容器里会被单独提层，模糊缓存层在滚动时会与内容
  // 错位（渲染遮罩错位的来源）；文字也只该走位移 + 透明度。
  const ENTER_DURATION_MS = 420;
  const ENTER_SPREAD_MS = 200;
  const ENTER_SHIFT_PX = 28;
  const ENTER_EASE = (function () {
    const x1 = 0.22, y1 = 1, x2 = 0.36, y2 = 1;
    const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
    const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
    const sx = (t) => ((ax * t + bx) * t + cx) * t;
    const sy = (t) => ((ay * t + by) * t + cy) * t;
    const dx = (t) => (3 * ax * t + 2 * bx) * t + cx;
    return (x) => {
      if (x <= 0) return 0;
      if (x >= 1) return 1;
      let t = x;
      for (let i = 0; i < 5; i += 1) {
        const d = dx(t);
        if (Math.abs(d) < 1e-6) break;
        t -= (sx(t) - x) / d;
      }
      return sy(Math.min(1, Math.max(0, t)));
    };
  })();

  const FOCUSABLE = 'button:not(:disabled), a[href], input:not(:disabled),'
    + ' select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])';

  const PAGES = Object.create(null);
  let current = null;
  let returnFocus = null;
  let enterRaf = 0;
  let enterPrev = [];
  let hideTimer = 0;

  function cleanupEnter() {
    if (enterRaf) cancelAnimationFrame(enterRaf);
    enterRaf = 0;
    for (const item of enterPrev) item.el.style.cssText = item.saved;
    enterPrev = [];
  }

  function animateEnter(main, aside) {
    cleanupEnter();
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const all = Array.from(main.querySelectorAll('.card')).concat(Array.from(aside.querySelectorAll('.card')));
    const blocks = all.filter((el) => !all.some((other) => other !== el && other.contains(el)));
    const targets = blocks.length ? blocks : [main, aside];
    const rects = targets.map((el) => el.getBoundingClientRect());
    const minTop = Math.min(...rects.map((r) => r.top));
    const minLeft = Math.min(...rects.map((r) => r.left));
    const spanTop = Math.max(1, Math.max(...rects.map((r) => r.top)) - minTop);
    const spanLeft = Math.max(1, Math.max(...rects.map((r) => r.left)) - minLeft);
    // 子页没有顶栏的左右切换语义：固定左上优先，从左侧滑入
    const diags = targets.map((el, i) => (
      (rects[i].left - minLeft) / spanLeft + 0.5 * ((rects[i].top - minTop) / spanTop)
    ));
    const order = targets.map((el, i) => i).sort((a, b) => (
      diags[a] - diags[b] || rects[a].top - rects[b].top || rects[a].left - rects[b].left
    ));
    const step = order.length > 1 ? ENTER_SPREAD_MS / (order.length - 1) : 0;
    const items = order.map((idx, rank) => ({
      el: targets[idx],
      saved: targets[idx].style.cssText,
      delay: Math.round(rank * step),
    }));
    enterPrev = items;
    const start = performance.now();
    const apply = (item, local) => {
      const p = local <= 0 ? 0 : local >= 1 ? 1 : ENTER_EASE(local);
      item.el.style.transform = 'translateX(' + (-ENTER_SHIFT_PX * (1 - p)).toFixed(2) + 'px)';
      item.el.style.opacity = p.toFixed(3);
    };
    for (const item of items) apply(item, 0);
    const frame = (now) => {
      const t = now - start;
      let done = true;
      for (const item of items) {
        const local = (t - item.delay) / ENTER_DURATION_MS;
        apply(item, local);
        if (local < 1) done = false;
      }
      if (!done) {
        enterRaf = requestAnimationFrame(frame);
        return;
      }
      enterRaf = 0;
      for (const item of items) item.el.style.cssText = item.saved;
      enterPrev = [];
    };
    enterRaf = requestAnimationFrame(frame);
  }

  function trapTab(e) {
    if (e.key !== 'Tab') return;
    const sheet = $('tool-sheet');
    if (!sheet || sheet.hidden) return;
    if (document.querySelector('.maarm-modal-overlay')) return; // 弹窗自己管焦点
    const items = Array.prototype.filter.call(
      sheet.querySelectorAll(FOCUSABLE), (el) => el.offsetParent !== null);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    const inside = sheet.contains(document.activeElement);
    if (e.shiftKey) {
      if (!inside || document.activeElement === first) { e.preventDefault(); last.focus(); }
    } else if (!inside || document.activeElement === last) {
      e.preventDefault(); first.focus();
    }
  }

  function onEsc(e) {
    if (e.key !== 'Escape') return;
    if (document.querySelector('.maarm-modal-overlay')) return;
    close();
  }

  function close() {
    const sheet = $('tool-sheet');
    if (!sheet || !current) return;
    const done = current.cleanup;
    current = null;
    if (done) { try { done(); } catch (err) { console.error(err); } }
    document.removeEventListener('keydown', trapTab);
    document.removeEventListener('keydown', onEsc);
    cleanupEnter();
    // 关闭前把焦点移出：否则 aria-hidden 会盖住仍在页内的焦点元素
    if (sheet.contains(document.activeElement)) document.activeElement.blur();
    sheet.classList.remove('is-open');
    sheet.setAttribute('aria-hidden', 'true');
    const back = returnFocus;
    returnFocus = null;
    if (back && typeof back.focus === 'function') back.focus();
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      hideTimer = 0;
      if (!sheet.classList.contains('is-open')) sheet.hidden = true;
    }, 240);
  }

  function open(id, trigger) {
    const def = PAGES[id];
    const sheet = $('tool-sheet');
    if (!def || !sheet) return null;
    if (current && current.id === id) return current.handle;
    if (current) close();
    // 上一页的关闭延时可能正好落在这一页的 rAF 之前：先撤掉，避免把新页一起藏掉
    clearTimeout(hideTimer);
    hideTimer = 0;
    const achSheet = $('ach-sheet');
    if (window.MaaRM.achievements && achSheet && !achSheet.hidden) window.MaaRM.achievements.close();

    returnFocus = trigger || document.activeElement;
    const main = $('tool-main');
    const aside = $('tool-aside');
    const seg = $('tool-seg');
    const crumbUp = $('tool-crumb-up');
    const crumbCur = $('tool-crumb-cur');
    sheet.dataset.page = id;
    crumbUp.textContent = def.up || '设置';
    crumbCur.textContent = def.title || '';
    seg.innerHTML = '';
    main.innerHTML = '';
    aside.innerHTML = '';
    main.scrollTop = 0;
    aside.scrollTop = 0;

    const handle = { id, card: sheet, main, aside, close };
    current = { id, cleanup: null, handle };
    const ctx = {
      sheet, main, aside, seg, close,
      setTitle(up, title) {
        if (up) crumbUp.textContent = up;
        if (title) crumbCur.textContent = title;
      },
    };
    try {
      const cleanup = def.render(ctx);
      current.cleanup = typeof cleanup === 'function' ? cleanup : null;
    } catch (err) {
      console.error(err);
      main.innerHTML = '<section class="card"><div class="card-body">'
        + '<p class="maarm-modal-error">页面加载失败：' + String(err && err.message ? err.message : err)
        + '</p></div></section>';
    }

    sheet.hidden = false;
    sheet.setAttribute('aria-hidden', 'false');
    const token = current;
    requestAnimationFrame(() => {
      if (current !== token) return;
      sheet.classList.add('is-open');
      animateEnter(main, aside);
    });
    const back = $('tool-back');
    if (back) back.focus();
    document.addEventListener('keydown', trapTab);
    document.addEventListener('keydown', onEsc);
    return handle;
  }

  function register(id, def) {
    if (id && def && typeof def.render === 'function') PAGES[id] = def;
  }

  $('tool-back').addEventListener('click', close);

  // 整页层共用的进场动效：成就管理也走同一套（两列卡片位移 + 淡入、左上优先）
  window.MaaRM.sheetMotion = { enter: animateEnter, cancel: cleanupEnter };

  window.MaaRM.toolSheet = {
    register,
    open,
    close,
    isOpen: () => !!current,
  };
})();
