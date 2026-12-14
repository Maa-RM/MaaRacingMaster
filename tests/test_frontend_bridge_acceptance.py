# -*- coding: utf-8 -*-
"""前端页面装载验收：用桥桩驱动真实的 index.html + 全部脚本，在无头浏览器里跑多种场景。

为什么要有这一层：其余前端测试大多是源码文本锁，只能证明「接线还在」，证明不了
「页面真的能走完」。这里用一份临时副本 + `window.chrome.webview` 桥桩，在真实
渲染路径上验证：

1. normal      —— 正常回包时预热走完、遮罩收起、通知宿主落完成标记；关于页渲染出
                  版本/更新/公告，并真的点一次「检查更新」发出宿主动作；
2. noreply     —— 后端完全不回包时，总时限兜底放出界面，且不写完成标记；
3. latepopup   —— 弹窗回包晚于总时限时，迟到的回包不再开窗（遮罩撤下后不得冒弹窗）；
4. slowdash    —— 看板查询慢于轮询周期时，同一看板复用同一个在途请求，内容最终落地；
5. dashfail    —— 看板回错时不得写完成标记（预热失败就是失败）；
6. envfail     —— 环境中心三个分组回错时不得写完成标记（错误文案不当内容已就绪）；
7. rebuilddash —— 慢看板在途时数据页被重建，回包不得写进已移除的节点，新页要重新取数；
8. slowinit    —— 初始化晚于总时限才回包：只能收尾一次（不得二次体检、不得再关用户弹窗）；
9. initfail    —— 初始化直接报错：不得写完成标记；
10. announcefail —— 启动公告拉取失败、网络恢复后切进关于页要能补拉出公告；
11. remindfocus —— 勾选「本次更新不再提示」后焦点仍留在同一个复选框上；
12. firstrun    —— 首次启动：声明门在预热遮罩撤下后接管界面，不得直接进聚光灯；
13. tourscale   —— 小屏整体缩放后，引导高亮孔要跟着目标走（目标中心点得动、不被挡板盖住）；
14. launchscale —— 过渡页的状态球要正好落在占位块上（缩放前后都成立）；
15. logscale    —— 主控页日志栏要吃掉「可见高度 − 顶栏/底栏/留白」，缩放后不留半屏空白，
                  非法倍率（最小化时的 0）要被忽略；
16. popoverscale —— 更新设置弹层在倍率单独变化后仍贴住入口按钮。

浏览器用本机已有的 Edge/Chrome（Windows）或 CI runner 自带的 Chrome/Chromium；
都没有时本地跳过、CI 直接失败（不再静默跳过）。不引入任何第三方依赖。
"""
from __future__ import annotations

import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FRONTEND = REPO / "apps" / "MaaRacingMaster.Shell" / "frontend"
IS_CI = os.environ.get("CI") == "true"

# 场景脚本：驱动桥桩与真实页面；结果写到 <pre id="probe-out">。
_STUB = r"""
<script>
(function () {
  // 无头 + 虚拟时间下不保证产生合成帧，rAF 可能不回调；预热的分帧等待改用定时器
  // 等价驱动（16ms/帧），否则页面会在第一步永远等不到下一帧。
  window.requestAnimationFrame = function (cb) {
    return setTimeout(function () { cb(performance.now()); }, 16);
  };
  window.cancelAnimationFrame = function (id) { clearTimeout(id); };
  window.__logs = [];
  ['error', 'warn'].forEach(function (level) {
    var orig = console[level];
    console[level] = function () {
      try {
        window.__logs.push(level + ': ' + Array.prototype.map.call(arguments, String).join(' '));
      } catch (e) {}
      return orig.apply(console, arguments);
    };
  });
  var scen = window.__SCEN || 'normal';
  window.__sent = [];
  window.__dashCalls = 0;
  window.__regCalls = 0;
  window.__announceCalls = 0;
  window.__native = null;
  function reply(msg, data, delay) {
    setTimeout(function () {
      if (window.__native) {
        window.__native({ data: { type: 'response', callId: msg.callId, ok: true, data: data } });
      }
    }, delay || 0);
  }
  function replyErr(msg, message, delay) {
    setTimeout(function () {
      if (window.__native) {
        window.__native({ data: { type: 'response', callId: msg.callId, ok: false, error: message } });
      }
    }, delay || 0);
  }
  var payloads = {
    get_initial_state: {
      version: '9.9.9',
      modules: [{ id: 'demo', name: '演示模块', kind: 'module', has_dashboard: true }],
      queue: { order: ['demo'], enabled: { demo: true } },
      breakpoints: {},
      module_assets: {},
      cover_default: '',
      is_running: false,
      model_ok: true
    },
    get_status: { is_running: false, model_ok: true },
    // 往返用户：声明已同意、引导已完成，启动验收只关心主界面
    get_onboarding: {
      terms_version: '2026-11-A',
      terms_accepted: true,
      terms_accepted_at: '2026-01-01T00:00:00+08:00',
      launch_seen: true,
      steps_done: ['manage', 'add_start_game', 'add_close_game', 'confirm', 'open_settings', 'open_env'],
      finished_at: '2026-01-01T00:10:00+08:00',
      existing_user: false,
      steps: ['manage', 'add_start_game', 'add_close_game', 'confirm', 'open_settings', 'open_env']
    },
    fetch_logs: { lines: [] },
    get_registry_optimizations: { items: [] },
    get_optional_dependencies: { items: [] },
    webview2_status: { installed: '157.0.0.0', running: '157.0.0.0' },
    get_debug_state: {},
    get_achievements: {
      state: 'ready',
      frozen_reason: null,
      achievements: [{
        global_id: 'demo.first', mod_id: 'demo', title: '演示成就',
        desc: '用于页面装载验收', tier: 'normal', unlocked: true
      }]
    },
    update_status: { revision: 1, phase: 'idle', source: 'cnb', channel: 'stable', auto_check: true },
    update_check: { revision: 2, phase: 'idle', source: 'cnb', channel: 'stable', auto_check: true },
    fetch_announcement: { level: 'none' }
  };
  // 发现更新相位：用于验证「本次更新不再提示」勾选后的焦点保持
  var availableStatus = {
    revision: 1, phase: 'available', source: 'cnb', channel: 'stable', auto_check: true,
    target_version: '9.9.10', dismissed_version: null
  };
  var availableDismissed = {
    revision: 2, phase: 'available', source: 'cnb', channel: 'stable', auto_check: true,
    target_version: '9.9.10', dismissed_version: '9.9.10'
  };
  window.chrome = {
    webview: {
      addEventListener: function (type, fn) { if (type === 'message') window.__native = fn; },
      postMessage: function (msg) {
        window.__sent.push(msg);
        if (!msg || msg.type !== 'call') return;
        if (scen === 'noreply') return;
        var method = msg.method;
        if (method === 'get_onboarding' && scen === 'firstrun') {
          reply(msg, {
            terms_version: '2026-11-A', terms_accepted: false, terms_accepted_at: null,
            launch_seen: false, steps_done: [], finished_at: null, existing_user: false,
            steps: ['manage', 'add_start_game', 'add_close_game', 'confirm', 'open_settings', 'open_env']
          }, 0);
          return;
        }
        // 已签声明、看过过渡页、一步未做：声明后直接落在聚光灯第一步
        if (method === 'get_onboarding' && scen === 'tourscale') {
          reply(msg, {
            terms_version: '2026-11-A', terms_accepted: true, terms_accepted_at: '2026-01-01T00:00:00+08:00',
            launch_seen: true, steps_done: [], finished_at: null, existing_user: false,
            steps: ['manage', 'add_start_game', 'add_close_game', 'confirm', 'open_settings', 'open_env']
          }, 0);
          return;
        }
        // 已签声明、还没看过过渡页：启动后停在「第一次使用？」这一屏
        if (method === 'get_onboarding' && scen === 'launchscale') {
          reply(msg, {
            terms_version: '2026-11-A', terms_accepted: true, terms_accepted_at: '2026-01-01T00:00:00+08:00',
            launch_seen: false, steps_done: [], finished_at: null, existing_user: false,
            steps: ['manage', 'add_start_game', 'add_close_game', 'confirm', 'open_settings', 'open_env']
          }, 0);
          return;
        }
        if (method === 'get_initial_state') {
          if (scen === 'initfail') { replyErr(msg, 'stub init failure', 0); return; }
          if (scen === 'slowinit') { reply(msg, payloads.get_initial_state, 13000); return; }
        }
        if (method === 'get_registry_optimizations') window.__regCalls += 1;
        if (scen === 'remindfocus' && method === 'update_status') {
          reply(msg, availableStatus, 0);
          return;
        }
        if (scen === 'remindfocus' && method === 'update_set_dismissed') {
          reply(msg, availableDismissed, 0);
          return;
        }
        if (method === 'fetch_announcement') {
          window.__announceCalls += 1;
          // 启动那次拉取失败，之后（网络恢复）返回真实公告：验证切页补拉的出口
          if (scen === 'announcefail' && window.__announceCalls === 1) {
            replyErr(msg, 'stub announcement offline', 0);
            return;
          }
          if (scen === 'announcefail') {
            reply(msg, {
              level: 'info', title: '网络恢复后的公告', body: '', date: '2026-11-25'
            }, 0);
            return;
          }
        }
        if (method === 'get_module_dashboard') {
          window.__dashCalls += 1;
          if (scen === 'dashfail') { replyErr(msg, 'stub dashboard failure', 0); return; }
          reply(msg, { subtitle: '演示看板', blocks: [{ type: 'text', text: '看板已就绪' }] },
                scen === 'slowdash' ? 5000 : (scen === 'rebuilddash' ? 2500 : 0));
          return;
        }
        if (method === 'get_data_usage') {
          reply(msg, { root: 'stub-root', total: 10, dirs: [{ key: 'logs', label: '日志', bytes: 10 }] },
                scen === 'latepopup' ? 13000 : 0);
          return;
        }
        if (scen === 'envfail' && (method === 'get_registry_optimizations'
            || method === 'get_optional_dependencies' || method === 'webview2_status')) {
          replyErr(msg, 'stub env failure', 0);
          return;
        }
        reply(msg, payloads[method] || {}, 0);
      }
    }
  };
})();
</script>
"""

_PROBE = r"""
<script>
(function () {
  var start = performance.now();
  var scen = window.__SCEN || 'normal';
  var hiddenAt = 0;
  var modalsAfterHidden = false;
  var rebuildAt = 0;
  var rebuildDoneAt = 0;
  var loadedAt = 0;
  var bootFocus = null;
  var remindFocus = null;
  // 遮罩期间键盘隔离：焦点不得落到被遮住的「开始」上（inert 生效时 focus 会被拒绝）
  setTimeout(function () {
    var start = document.getElementById('btn-start');
    var main = document.querySelector('main');
    var header = document.getElementById('titlebar');
    var overlay = document.getElementById('boot-overlay');
    if (start) start.focus();
    bootFocus = {
      overlayUp: !!(overlay && !overlay.hidden),
      inertMain: !!(main && main.inert),
      inertHeader: !!(header && header.inert),
      activeId: document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : ''
    };
  }, 300);
  // 勾选「本次更新不再提示」后，焦点必须还留在同一个复选框节点上
  if (scen === 'remindfocus') {
    setTimeout(function () {
      var about = document.querySelector('.maarm-tab[data-tab="about"]');
      if (about) about.click(); // 关于页在后台是 display:none，先切过去才能聚焦
      setTimeout(function () {
        var cb = document.querySelector('#upd-detail input[type="checkbox"]');
        remindFocus = { found: !!cb, focusKept: null, hint: '' };
        if (!cb) return;
        cb.focus();
        cb.click();
        setTimeout(function () {
          var live = document.querySelector('#upd-detail input[type="checkbox"]');
          remindFocus.focusKept = document.activeElement === cb && live === cb;
          remindFocus.hint = (document.querySelector('.upd-remind-hint') || {}).textContent || '';
        }, 400);
      }, 200);
    }, 9000);
  }
  // 启动公告拉取失败后网络恢复：切进关于页应补拉出来
  if (scen === 'announcefail') {
    setTimeout(function () {
      var about = document.querySelector('.maarm-tab[data-tab="about"]');
      if (about) about.click();
      setTimeout(function () {
        var control = document.querySelector('.maarm-tab[data-tab="control"]');
        if (control) control.click();
      }, 300);
    }, 8000);
  }
  var watch = setInterval(function () {
    var o = document.getElementById('boot-overlay');
    var hidden = !o || o.hidden === true || getComputedStyle(o).display === 'none';
    if (hidden && !hiddenAt) hiddenAt = Math.round(performance.now() - start);
    // 遮罩撤下后用户已经看到界面：这时再冒出预热弹窗就是行为问题
    if (hiddenAt && document.querySelector('.maarm-modal-overlay')) modalsAfterHidden = true;
    if (hiddenAt && scen === 'rebuilddash' && !rebuildAt) {
      rebuildAt = Math.round(performance.now() - start);
      var ctrl = document.getElementById('page-control');
      var data = document.getElementById('page-data');
      if (ctrl) ctrl.classList.add('hidden');
      if (data) data.classList.remove('hidden');
      // 先发一轮慢看板请求，趁它还在途时重建数据页：旧回包只能写进已移除的节点
      if (window.MaaRM && window.MaaRM.pollDashboard) window.MaaRM.pollDashboard();
      setTimeout(function () {
        if (window.MaaRM && window.MaaRM.renderModulePages) window.MaaRM.renderModulePages('demo');
        rebuildDoneAt = Math.round(performance.now() - start);
      }, 500);
    }
    if (rebuildDoneAt && !loadedAt) {
      var live = document.getElementById('dash-body');
      if (live && live.dataset.loadedFor === 'demo') {
        loadedAt = Math.round(performance.now() - start);
      }
    }
  }, 100);
  if (scen === 'normal') {
    setTimeout(function () {
      // 顺手点一次「检查更新」：验证关于页更新卡真的接上了宿主动作（不只是渲染静态文本）
      var action = document.getElementById('btn-update-action');
      if (action) action.click();
    }, 13500);
  }
  var announceBeforeSwitch = 0;
  setTimeout(function () {
    // 切页链路：公告刷新绑在更新检查上，来回切关于页不得再打 fetch_announcement
    announceBeforeSwitch = countCalls('fetch_announcement');
    var about = document.querySelector('.maarm-tab[data-tab="about"]');
    var control = document.querySelector('.maarm-tab[data-tab="control"]');
    if (about) about.click();
    setTimeout(function () { if (control) control.click(); }, 120);
    setTimeout(function () { if (about) about.click(); }, 240);
  }, 14000);
  function countCalls(method) {
    return (window.__sent || []).filter(function (m) {
      return m.type === 'call' && m.method === method;
    }).length;
  }
  var tabOk = null;
  // 首次启动：拒签后点「重新打开」，倒计时必须从头开始（同意按钮最终可点）
  var reopen = null;
  if (scen === 'firstrun') {
    setTimeout(function () {
      var decline = document.getElementById('onb-decline');
      if (decline) decline.click();
    }, 4000);
    setTimeout(function () {
      var restart = document.getElementById('onb-restart');
      if (restart) restart.click();
    }, 4600);
    setTimeout(function () {
      var b = document.getElementById('onb-accept');
      reopen = {
        gateBack: !!document.getElementById('onb-gate'),
        acceptDisabled: b ? b.disabled : null
      };
    }, 11000);
  }
  // 整体缩放：小屏上壳层会推一个小于 1 的倍率，引导遮罩的挡板与高亮环必须按新坐标系重算。
  // 反了就会孔洞错位、目标被挡板盖住——用户点哪儿都没反应，卡死在第一步。
  var tourScale = null;
  function describeHit(el) {
    if (!el) return '';
    var cls = el.getAttribute('class');
    return el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (cls ? '.' + cls.split(' ').join('.') : '');
  }
  function measureHole(target) {
    var t = target.getBoundingClientRect();
    var ring = document.getElementById('onb-ring');
    var rb = ring ? ring.getBoundingClientRect() : null;
    var bubble = document.getElementById('onb-bubble');
    var bb = bubble ? bubble.getBoundingClientRect() : null;
    // 目标中心（视口坐标）上真正能接到点击的元素：挡板有 pointer-events，环与层没有
    var hit = document.elementFromPoint(t.left + t.width / 2, t.top + t.height / 2);
    var blocks = Array.prototype.map.call(document.querySelectorAll('.tour-block'), function (b) {
      var r = b.getBoundingClientRect();
      return { block: b.getAttribute('data-block'), left: r.left, top: r.top, right: r.right, bottom: r.bottom };
    });
    return {
      target: { left: t.left, top: t.top, right: t.right, bottom: t.bottom },
      ring: rb ? { left: rb.left, top: rb.top, right: rb.right, bottom: rb.bottom } : null,
      blocks: blocks,
      bubble: bb ? { left: bb.left, top: bb.top, right: bb.right, bottom: bb.bottom } : null,
      hitId: describeHit(hit),
      hitInTarget: !!(hit && (hit === target || target.contains(hit))),
      vw: window.innerWidth,
      vh: window.innerHeight
    };
  }
  if (scen === 'tourscale') {
    tourScale = { tourAt: 0, pushedAt: 0, before: null, after: null, scale: 0, zoom: '' };
    // 虚拟时间下 CSS 过渡/动画不推进，会量到过渡起点（环停在旧位置、气泡带着 6px 位移）。
    // 这一项验的是落定后的几何，不是动画，直接关掉。
    var style = document.createElement('style');
    style.textContent = '*, *::before, *::after { transition: none !important; animation: none !important; }';
    document.head.appendChild(style);
    var pollTour = setInterval(function () {
      var layer = document.getElementById('onb-layer');
      var target = document.getElementById('btn-manage');
      if (!layer || layer.hidden || !target) return;
      clearInterval(pollTour);
      tourScale.tourAt = Math.round(performance.now() - start);
      setTimeout(function () {
        tourScale.before = measureHole(target);
        // 走真实消息通道推倍率，而不是直接改全局变量：验证的是壳层→页面的那条线
        window.__native({ data: { type: 'ui-scale', value: 0.54 } });
        tourScale.pushedAt = Math.round(performance.now() - start);
        setTimeout(function () {
          tourScale.scale = window.__maarmUiScale || 0;
          tourScale.zoom = document.documentElement.style.zoom || '';
          tourScale.after = measureHole(document.getElementById('btn-manage'));
        }, 300);
      }, 500);
    }, 100);
  }
  // 过渡页（第一次使用？）：状态球必须正好盖在占位块上，文案块整体居中。
  // 缩放后若把「量到的坐标」直接写进布局坐标，球会偏到左下并一起缩小。
  var launchScale = null;
  function measureLaunch() {
    var sp = document.getElementById('onb-launch-spacer');
    var orb = document.getElementById('onb-orb');
    var h1 = document.querySelector('.onb-launch-copy h1');
    if (!sp || !orb) return null;
    var a = sp.getBoundingClientRect();
    var b = orb.getBoundingClientRect();
    var c = h1 ? h1.getBoundingClientRect() : null;
    return {
      spacer: { left: a.left, top: a.top, right: a.right, bottom: a.bottom },
      orb: { left: b.left, top: b.top, right: b.right, bottom: b.bottom },
      copyCenter: c ? (c.left + c.right) / 2 : null,
      vw: window.innerWidth
    };
  }
  if (scen === 'launchscale') {
    launchScale = { at: 0, pushedAt: 0, before: null, after: null, scale: 0, zoom: '' };
    var style2 = document.createElement('style');
    style2.textContent = '*, *::before, *::after { transition: none !important; animation: none !important; }';
    document.head.appendChild(style2);
    var pollLaunch = setInterval(function () {
      if (!measureLaunch()) return;
      clearInterval(pollLaunch);
      launchScale.at = Math.round(performance.now() - start);
      setTimeout(function () {
        launchScale.before = measureLaunch();
        // 过渡页开着时壳层重推倍率（拖窗口 / 换屏）：球要跟着占位块重新贴
        window.__native({ data: { type: 'ui-scale', value: 0.54 } });
        launchScale.pushedAt = Math.round(performance.now() - start);
        setTimeout(function () {
          launchScale.scale = window.__maarmUiScale || 0;
          launchScale.zoom = document.documentElement.style.zoom || '';
          launchScale.after = measureLaunch();
        }, 300);
      }, 500);
    }, 100);
  }
  // 主控页的日志栏：高度按「可见高度 − 顶栏/底栏/padding」算，vh 在缩放后只有一半，
  // 不除回系数就会在日志栏下方留出半屏空白。
  var logScale = null;
  function measureLogRail() {
    var col = document.querySelector('#page-control .col-right');
    if (!col) return null;
    var r = col.getBoundingClientRect();
    return { height: r.height, top: r.top, ih: window.innerHeight };
  }
  if (scen === 'logscale') {
    logScale = { before: null, after: null, scale: 0, zoom: '' };
    var style3 = document.createElement('style');
    style3.textContent = '*, *::before, *::after { transition: none !important; animation: none !important; }';
    document.head.appendChild(style3);
    setTimeout(function () {
      logScale.before = measureLogRail();
      window.__native({ data: { type: 'ui-scale', value: 0.54 } });
      setTimeout(function () {
        logScale.scale = window.__maarmUiScale || 0;
        logScale.zoom = document.documentElement.style.zoom || '';
        logScale.after = measureLogRail();
        // 非法倍率（最小化时壳层会量到 0×0 客户区）：必须忽略，不能当成 1
        window.__native({ data: { type: 'ui-scale', value: 0 } });
        setTimeout(function () {
          logScale.afterZero = {
            scale: window.__maarmUiScale,
            zoom: document.documentElement.style.zoom || ''
          };
        }, 150);
      }, 300);
    }, 6000);
  }
  // 更新设置弹层：倍率单独变化（窗口尺寸不变）时，已打开的弹层要重新贴住入口按钮
  var popScale = null;
  function measurePop() {
    var pop = document.getElementById('update-settings-popover');
    var trigger = document.getElementById('btn-update-settings');
    if (!pop || !trigger || pop.hidden) return null;
    var a = pop.getBoundingClientRect();
    var b = trigger.getBoundingClientRect();
    return { pop: [a.left, a.top, a.right, a.bottom], trigger: [b.left, b.right, b.bottom], vw: window.innerWidth };
  }
  if (scen === 'popoverscale') {
    popScale = { at: 0, before: null, after: null, scale: 0, zoom: '' };
    var style4 = document.createElement('style');
    style4.textContent = '*, *::before, *::after { transition: none !important; animation: none !important; }';
    document.head.appendChild(style4);
    var t0 = performance.now();
    var pollPop = setInterval(function () {
      if (performance.now() - t0 < 2500) return;
      var about = document.querySelector('.maarm-tab[data-tab="about"]');
      if (about && !about.classList.contains('maarm-tab--active')) { about.click(); return; }
      var trig = document.getElementById('btn-update-settings');
      if (!trig) return;
      clearInterval(pollPop);
      popScale.at = Math.round(performance.now() - start);
      trig.click();
      setTimeout(function () {
        popScale.before = measurePop();
        window.__native({ data: { type: 'ui-scale', value: 0.6 } });
        setTimeout(function () {
          popScale.scale = window.__maarmUiScale || 0;
          popScale.zoom = document.documentElement.style.zoom || '';
          popScale.after = measurePop();
        }, 300);
      }, 200);
    }, 200);
  }
  setTimeout(function () {
    // 遮罩撤下后 tab 必须可点：热启动没有遮罩，若「已放行」标志没初始化，切页会被一直挡住
    var tab = document.querySelector('.maarm-tab[data-tab="about"]');
    if (tab) tab.click();
    var about = document.getElementById('page-about');
    tabOk = !!(about && !about.classList.contains('hidden'));
  }, 15000);
  setTimeout(function () {
    clearInterval(watch);
    var o = document.getElementById('boot-overlay');
    var body = document.getElementById('dash-body');
    var step = document.querySelector('.boot-step');
    var out = {
      hiddenAt: hiddenAt,
      hidden: !o || o.hidden === true,
      display: o ? getComputedStyle(o).display : 'none',
      step: step ? step.textContent : '',
      modals: document.querySelectorAll('.maarm-modal-overlay').length,
      modalsAfterHidden: modalsAfterHidden,
      warmupDone: (window.__sent || []).some(function (m) { return m.type === 'warmup-done'; }),
      updateCheckCalls: (window.__sent || []).filter(function (m) {
        return m.type === 'call' && m.method === 'update_check';
      }).length,
      dashCalls: window.__dashCalls || 0,
      dashLoaded: body ? (body.dataset.loadedFor || '') : '',
      dashText: body ? body.textContent.trim() : '',
      rebuildAt: rebuildAt,
      rebuildDoneAt: rebuildDoneAt,
      loadedAt: loadedAt,
      version: (document.getElementById('app-version') || {}).textContent || '',
      updTitle: (document.getElementById('upd-title') || {}).textContent || '',
      updateLabel: (document.getElementById('btn-update-action-label') || {}).textContent || '',
      announce: (document.getElementById('about-announce-body') || {}).textContent || '',
      tabOk: tabOk,
      bootFocus: bootFocus,
      // 首次启动：声明门必须在遮罩撤下后接管界面，且此时还没有任何聚光灯
      firstRun: {
        gate: !!document.querySelector('.onb-gate'),
        inert: !!(document.querySelector('main') && document.querySelector('main').inert),
        tour: !!document.querySelector('#onb-layer')
      },
      reopen: reopen,
      finalInert: !!(document.querySelector('main') && document.querySelector('main').inert),
      regCalls: window.__regCalls || 0,
      remindFocus: remindFocus,
      tourScale: tourScale,
      launchScale: launchScale,
      logScale: logScale,
      popScale: popScale,
      announceCalls: countCalls('fetch_announcement'),
      announceBeforeSwitch: announceBeforeSwitch,
      logs: (window.__logs || []).slice(-12)
    };
    var pre = document.createElement('pre');
    pre.id = 'probe-out';
    pre.textContent = JSON.stringify(out);
    document.body.appendChild(pre);
  }, 15000);
})();
</script>
"""


def _find_browser() -> Path | None:
    candidates = []
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            candidates.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
            candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for name in ("msedge", "chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    for path in candidates:
        if path.is_file():
            return path
    return None


def _kill_by_profile(profile: Path) -> None:
    """Windows：干掉命令行里带本次唯一 profile 路径的浏览器进程。

    无头浏览器在 Windows 上可能把启动交给常驻子进程（启动器进程立即退出），
    探测结束后按唯一 profile 路径精确清理，不碰用户自己的浏览器窗口。"""
    if sys.platform != "win32":
        return
    script = (
        "Get-CimInstance Win32_Process "
        "-Filter \"Name='msedge.exe' or Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('{profile}') }} | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _headless_can_dump(browser: Path) -> tuple[bool, str]:
    """探测前提：无头浏览器是否真的把 DOM 写到 stdout，并给出**具体原因**。

    2026-11-29 本机实测 Edge 157（Windows）的 --dump-dom 无任何输出，
    --screenshot / --print-to-pdf 也都不落文件，而浏览器子进程会常驻；
    此时页面装载验收拿不到取证，按「环境不具备该能力」跳过，不当成代码缺陷。
    CI（Linux）的 --dump-dom 正常，IS_CI 仍兜住不得静默跳过。

    返回 (能否取证, 原因)。原因会进跳过清单与 -ra 输出——「跳过」必须能一眼看出
    是缺浏览器、还是浏览器在但 dump-dom 不出东西，否则等于静默降级。
    """
    with tempfile.TemporaryDirectory(prefix="mm-headless-probe-") as tmp:
        profile = Path(tmp) / "profile"
        try:
            proc = subprocess.run(
                [str(browser), "--headless=new", "--disable-gpu", "--no-sandbox",
                 "--no-first-run", "--user-data-dir=" + str(profile),
                 "--dump-dom", "about:blank"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=30)
            ok = "<html" in (proc.stdout or "").lower()
            if ok:
                return True, ""
            detail = (
                f"退出 {proc.returncode}、stdout {len(proc.stdout or '')} 字节"
                if proc.returncode == 0
                else f"退出 {proc.returncode}：{(proc.stderr or '').strip()[:80]}"
            )
            return False, f"找到 {browser} 但 --dump-dom 没吐出 DOM（{detail}）"
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"跑 {browser} --dump-dom 失败（{type(exc).__name__}）"
        finally:
            _kill_by_profile(profile)


BROWSER = _find_browser()
# 浏览器存在 ≠ 能无头取证：dump-dom 在本机 Edge 157 上无输出，先验能力再用。
if BROWSER is None:
    HEADLESS_OK, HEADLESS_REASON = False, (
        "未找到可用的无头浏览器（Edge/Chrome 均不在已知安装路径，PATH 里也没有）")
else:
    HEADLESS_OK, _dump_reason = _headless_can_dump(BROWSER)
    HEADLESS_REASON = "" if HEADLESS_OK else _dump_reason

if not HEADLESS_OK and IS_CI:
    # CI 上缺能力必须红：静默跳过等于这一层验收不存在
    pytest.fail(f"CI 环境无法做无头页面取证：{HEADLESS_REASON}", pytrace=False)

# 本机缺能力：整模块显式跳过，理由由探测给出（缺浏览器 / 浏览器在但 dump-dom 无输出），
# 随 pytest -ra 打印到测试日志。一条模块级声明取代 17 处重复装饰器。
pytestmark = pytest.mark.skipif(
    not HEADLESS_OK, reason=HEADLESS_REASON or "无头浏览器能力探测未通过")

# 取证重试：只对「子进程超时 / 退出没 DOM」这类环境抖动重试一次（理由见 `_run`）。
# 首次 180s（真机页面最慢的那几个场景要跑到 16s 虚拟时间预算的尾巴），重试 120s
# ——重试时页面是热的，正常 13s 内就能出结果，给 120s 只是防冷启动。
_RUN_TIMEOUT_S = 180
_RETRY_TIMEOUT_S = 120
_RUN_ATTEMPTS = 2
_RETRY_GAP_S = 1.0
# 每次重试的（场景, 第几次, 原因）：测试用它断言「重试确实发生过且被打印」。
RETRY_LOG: list[str] = []


def _prepare(tmp_path: Path, scenario: str) -> Path:
    root = tmp_path / scenario
    shutil.copytree(FRONTEND, root, ignore=shutil.ignore_patterns(".mimosa"))
    index = root / "index.html"
    text = index.read_text(encoding="utf-8")
    head = "<script>window.__SCEN=" + json.dumps(scenario) + ";</script>\n" + _STUB
    text = text.replace("<head>", "<head>\n" + head, 1)
    text = text.replace("</body>", _PROBE + "\n</body>", 1)
    index.write_text(text, encoding="utf-8")
    return index


def _run(tmp_path: Path, scenario: str, warmup: bool = True, window_size: str | None = None) -> dict:
    """跑一次真浏览器；**只对取证失败重试一次**，断言失败不重试。

    为什么重试：Windows 本机 Edge 无头的 `--dump-dom` 偶发不吐 DOM（子进程挂到 180s
    超时），同一份页面单独重跑 13s 就过——这是环境抖动，不是页面缺陷。整层因此
    时红时绿，等于把「页面能不能走完」的结论交给运气。
    边界：重试只覆盖两类**取证失败**（子进程超时 / 退出但没有 DOM）。拿到 DOM 却
    没有验收结果（`<pre id="probe-out">` 缺失）说明页面真的跑挂了，直接判红不重试；
    至于页面写出了结果但数值不对，那是调用方的断言，更不在重试范围。
    重试不静默：每次重试都 `warnings.warn` 落到 pytest 的 warnings summary（通过时
    也打印），并记进 `RETRY_LOG`；两次都失败则抛 AssertionError 带上失败原因。
    """
    index = _prepare(tmp_path, scenario)
    url = index.as_uri() + ("?warmup=1" if warmup else "")
    base_args = [
        str(BROWSER), "--headless=new", "--disable-gpu", "--no-first-run",
        "--no-default-browser-check", "--disable-extensions", "--disable-background-networking",
        "--no-sandbox", "--disable-dev-shm-usage",
        "--virtual-time-budget=16000",
    ]
    if window_size:
        base_args.append("--window-size=" + window_size)

    failure = ""
    for attempt in range(1, _RUN_ATTEMPTS + 1):
        profile = tmp_path / f"profile-{scenario}-{attempt}"
        args = [*base_args, "--user-data-dir=" + str(profile), "--dump-dom", url]
        timeout = _RUN_TIMEOUT_S if attempt == 1 else _RETRY_TIMEOUT_S
        try:
            proc = subprocess.run(
                args,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            _kill_by_profile(profile)     # 挂住的子进程会一直占着 profile 与 CPU
            failure = f"子进程 {timeout}s 内没退出（没吐出 DOM）"
        else:
            stdout = proc.stdout or ""
            if "<html" not in stdout.lower():
                failure = f"浏览器退出但没输出 DOM（退出 {proc.returncode}，stdout {len(stdout)} 字节）"
            else:
                match = re.search(r'<pre id="probe-out">(.*?)</pre>', stdout, re.S)
                assert match, (
                    "页面写出了 DOM 但没有验收结果（环境性重试不覆盖这类："
                    "说明页面自己跑挂了）：\n" + stdout[-2000:] + "\n" + proc.stderr[-1000:]
                )
                return json.loads(html_lib.unescape(match.group(1)))

        if attempt < _RUN_ATTEMPTS:
            note = (f"[acceptance] 场景 {scenario} 第 {attempt} 次取证失败（{failure}），"
                    f"按环境性失败重试一次（{_RETRY_TIMEOUT_S}s）")
            RETRY_LOG.append(note)
            warnings.warn(note, RuntimeWarning, stacklevel=2)
            time.sleep(_RETRY_GAP_S)

    raise AssertionError(
        f"[acceptance] 场景 {scenario} 连续 {_RUN_ATTEMPTS} 次都拿不到取证：{failure}"
        f"（若每次都一样，就不是环境抖动，先查页面或浏览器版本）"
    )



def test_normal_startup_completes_and_marks_done(tmp_path):
    out = _run(tmp_path, "normal")
    assert out["hidden"] is True, "正常回包时遮罩必须收起"
    assert out["step"] == "完成", f"正常回包应走完预热，实际步骤文案：{out['step']}；日志：{out.get('logs')}"
    assert out["warmupDone"] is True, "预热完成必须通知宿主落标记"
    assert out["modals"] == 0, "预热收尾后不应留下自己打开的弹窗"
    assert out["hiddenAt"] < 10000, f"正常启动不应拖到接近总时限：{out['hiddenAt']}ms"
    # 关于页的更新与公告已拆到独立模块：这几个字段证明它完成加载、订阅并渲染了快照
    assert out["version"] == "v9.9.9", f"关于页版本未落地：{out['version']!r}"
    assert out["updateLabel"] == "检查更新", f"更新卡主按钮未按快照渲染：{out['updateLabel']!r}"
    assert out["announce"] == "暂无公告", f"公告卡未渲染：{out['announce']!r}"
    assert out["announceCalls"] == 2, (
        f"公告该在启动与手动检查收尾各拉一次，实际 {out['announceCalls']} 次")
    assert out["announceBeforeSwitch"] == out["announceCalls"], (
        "来回切关于页又重拉公告了：刷新应跟随更新检查")
    assert out["updateCheckCalls"] == 1, "点击「检查更新」必须真的发出宿主动作"
    assert out["updateLabel"] == "检查更新", "检查回包后主按钮应回到可再次点击的态"
    assert out["modalsAfterHidden"] is False, "遮罩撤下后不得再冒出预热弹窗"
    assert out["tabOk"] is True, "遮罩撤下后点击关于 tab 未切页（放行标志没生效）"
    assert out["finalInert"] is False, "遮罩放行后没有恢复顶栏/正文/底栏的焦点序列"


def test_first_run_gate_takes_over_after_boot(tmp_path):
    """首次启动：预热遮罩撤下后由声明门接管，界面隔离，不得直接进聚光灯。"""
    out = _run(tmp_path, "firstrun")
    assert out["hidden"] is True, "遮罩撤下后才轮到声明门接管"
    first = out.get("firstRun") or {}
    assert first.get("gate") is True, "未同意声明时没有出现声明门"
    assert first.get("inert") is True, "声明门期间正文没有从焦点序列隔离"
    assert first.get("tour") is False, "同意声明前不应进入聚光灯步骤"
    reopen = out.get("reopen") or {}
    assert reopen.get("gateBack") is True, "拒签后点「重新打开」没有回到声明门"
    assert reopen.get("acceptDisabled") is False, (
        "重新打开后同意按钮一直禁用：倒计时状态没有重置")


def test_late_init_finalizes_once_and_blocks_keyboard(tmp_path):
    """初始化晚于总时限才回包：兜底已经收过尾，晚到的初始化不得再收一遍
    （二次体检、关掉用户弹窗），也不得借遮罩期间的键盘焦点启动任务。"""
    out = _run(tmp_path, "slowinit")
    assert out["hidden"] is True, "兜底后遮罩必须收起"
    assert out["warmupDone"] is False, "初始化未及时到位，不得写完成标记"
    assert out["step"] == "启动较慢，先进入界面", f"兜底文案被二次收尾改写：{out['step']!r}"
    assert out["regCalls"] == 1, (
        f"启动体检应只跑一次（晚到初始化又收了一遍尾）：{out['regCalls']} 次")
    assert out["modalsAfterHidden"] is False, "二次收尾不得在放行后再开弹窗"
    bf = out["bootFocus"] or {}
    assert bf.get("overlayUp") is True, "300ms 时遮罩应仍在"
    assert bf.get("inertMain") is True and bf.get("inertHeader") is True, (
        "遮罩期间正文/顶栏未从焦点序列隔离")
    assert bf.get("activeId") != "btn-start", "焦点落到了被遮住的「开始」按钮"
    assert out["finalInert"] is False, "收尾后未恢复焦点序列"


def test_init_failure_releases_without_marking_done(tmp_path):
    """初始化直接报错：预热没有意义，放出界面但不得写完成标记（否则下次不再预热）。"""
    out = _run(tmp_path, "initfail")
    assert out["hidden"] is True, "初始化失败也必须放出界面"
    assert out["warmupDone"] is False, "初始化失败时不得写完成标记"
    assert out["hiddenAt"] < 5000, f"初始化失败应立即放行：{out['hiddenAt']}ms"


def test_announcement_retries_on_about_tab_after_network_recovery(tmp_path):
    """普通 ZIP 没有后台检查：启动公告拉取失败后，切进关于页要能补拉出公告。"""
    out = _run(tmp_path, "announcefail")
    assert "网络恢复后的公告" in out["announce"], (
        f"切进关于页没有补拉公告：{out['announce']!r}")
    assert out["announceCalls"] == 2, (
        f"公告应只在启动失败后补拉一次，实际 {out['announceCalls']} 次")


def test_dismiss_checkbox_keeps_focus_after_rerender(tmp_path):
    """勾选「本次更新不再提示」会回一张新快照：原地更新，焦点不得从复选框掉到 body。"""
    out = _run(tmp_path, "remindfocus")
    rf = out["remindFocus"] or {}
    assert rf.get("found") is True, "发现更新相位未渲染提醒复选框"
    assert rf.get("focusKept") is True, "勾选后复选框被重建，键盘焦点丢失"
    assert "下个版本会重新提示" in (rf.get("hint") or ""), (
        f"勾选后的说明没有就地更新：{rf.get('hint')!r}")


def test_hot_start_keeps_tabs_clickable(tmp_path):
    """热启动没有遮罩（首帧 boot-skip），切页不能被「已放行」标志挡住——
    否则第二次启动起四个 tab 全部点不动。"""
    out = _run(tmp_path, "normal", warmup=False)
    assert out["display"] == "none", f"热启动不该显示预热遮罩：display={out['display']}"
    assert out["tabOk"] is True, "热启动后点击关于 tab 未切页"


def test_no_reply_releases_ui_without_marking_done(tmp_path):
    out = _run(tmp_path, "noreply")
    assert out["hidden"] is True, "后端不回包时也必须按总时限放出界面"
    assert out["step"] == "启动较慢，先进入界面", f"兜底文案不对：{out['step']}"
    assert out["warmupDone"] is False, "没画完的预热不得写完成标记"
    assert out["hiddenAt"] >= 10000, f"兜底应接近 12 秒时限才放行，实际 {out['hiddenAt']}ms"


def test_late_dialog_closes_itself_after_deadline(tmp_path):
    out = _run(tmp_path, "latepopup")
    assert out["hidden"] is True
    assert out["warmupDone"] is False, "有步骤被总时限截断，不应写完成标记"
    assert out["modals"] == 0, "晚于总时限才弹出的面板必须自行关闭，不能留在界面上"
    assert out["modalsAfterHidden"] is False, (
        "遮罩撤下后回包才到：不得再开预热弹窗抢焦点")


def test_dashboard_error_does_not_mark_warmup_done(tmp_path):
    """看板回错 = 该预热面没画出来，不能写完成标记。"""
    out = _run(tmp_path, "dashfail")
    assert out["hidden"] is True, "失败也要按时放出界面"
    assert out["warmupDone"] is False, "看板回错时不得写完成标记"
    assert out["step"].startswith("未完成"), f"步骤文案应标记未完成：{out['step']!r}"


def test_env_center_error_does_not_mark_warmup_done(tmp_path):
    """环境中心回错写的是错误文案，不能被当成「内容已就绪」。"""
    out = _run(tmp_path, "envfail")
    assert out["hidden"] is True, "失败也要按时放出界面"
    assert out["warmupDone"] is False, "环境中心回错时不得写完成标记"
    assert out["step"].startswith("未完成"), f"步骤文案应标记未完成：{out['step']!r}"


def test_dashboard_rebuild_fetches_into_live_node(tmp_path):
    """慢看板在途时重建数据页：旧回包不得写进已移除的节点，新页要立刻重取。"""
    out = _run(tmp_path, "rebuilddash")
    assert out["rebuildDoneAt"] > 0, "场景没有触发数据页重建"
    assert out["loadedAt"] > 0, "重建后看板内容没有落地"
    elapsed = out["loadedAt"] - out["rebuildDoneAt"]
    assert elapsed <= 4000, (
        f"重建后应立刻重取看板，不能等旧请求作废再白等一轮：{elapsed}ms（"
        f"rebuildDoneAt={out['rebuildDoneAt']}, loadedAt={out['loadedAt']}）")
    assert "看板已就绪" in out["dashText"], f"新节点没有收到看板内容：{out['dashText']!r}"


def test_log_rail_fills_window_after_ui_scale(tmp_path):
    """日志栏高度按「可见高度 − 顶栏/底栏/留白」算。

    vh 解析的是缩放前的视口：整页缩放后 100vh 只有布局视口的一半左右，
    不除回系数就会在日志栏下方留出半屏空白。"""
    out = _run(tmp_path, "logscale", window_size="765,510")
    ls = out.get("logScale") or {}
    before, after = ls.get("before"), ls.get("after")
    assert before and after, "没有量到主控页日志栏"
    assert ls.get("scale") == pytest.approx(0.54, abs=1e-6), (
        f"壳层推的倍率没有落到页面：__maarmUiScale={ls.get('scale')}")
    # 缩放前后都应铺满：高度 = 可见高度 − 120（顶栏 52 + 底栏 44 + 留白 24）× 倍率
    for phase, m in (("before", before), ("after", after)):
        zoom = 1.0 if phase == "before" else 0.54
        expected = m["ih"] - 120 * zoom
        assert abs(m["height"] - expected) <= 8, (
            f"{phase} 阶段日志栏没有铺满窗口：高 {m['height']:.1f}，可见高 {m['ih']}，"
            f"应为 {expected:.1f}（差异超过留白容差就是 vh 没除回缩放系数）")

    # 最小化时壳层会量到 0 倍率：页面必须忽略，不能当成 1（还原后控件会被裁掉）
    zero = ls.get("afterZero") or {}
    assert zero.get("scale") == pytest.approx(0.54, abs=1e-6) and zero.get("zoom") == "0.54", (
        f"0 倍率被当成有效值应用了：{zero}（应保持 0.54）")


def test_update_popover_follows_ui_scale(tmp_path):
    """窗口尺寸不变、只有倍率变化时，已打开的更新设置弹层要重新贴住入口按钮。"""
    out = _run(tmp_path, "popoverscale", window_size="765,510")
    ps = out.get("popScale") or {}
    assert ps.get("at"), "弹层没有被打开，场景不成立"
    assert ps.get("scale") == pytest.approx(0.6, abs=1e-6), (
        f"壳层推的倍率没有落到页面：__maarmUiScale={ps.get('scale')}")
    for phase in ("before", "after"):
        m = ps.get(phase) or {}
        assert m, f"{phase} 阶段没有量到弹层"
        pop, trig = m["pop"], m["trigger"]
        # 容差 10px：入口按钮离卡片右沿本来就有几像素残留偏移，这里要抓的是
        # 「倍率变了但弹层没重算」那种上百像素的漂移
        assert abs(pop[2] - trig[1]) <= 10, (
            f"{phase} 阶段弹层右沿没有对齐入口按钮：弹层 {pop}，按钮 {trig}")
        assert pop[0] >= -1 and pop[2] <= m["vw"] + 1, f"{phase} 阶段弹层跑出窗口：{pop}"


def test_launch_orb_sits_on_spacer_after_ui_scale(tmp_path):
    """过渡页的状态球要正好盖在占位块上。

    球是按「量到的占位块矩形」用 style.left/top/width 摆的：缩放会改变量出来的坐标系，
    漏换算时球会偏到左下角并一起缩小，窗口里看着就是「球没和文案对齐」。"""
    out = _run(tmp_path, "launchscale", window_size="765,510")
    ls = out.get("launchScale") or {}
    assert ls.get("at"), "过渡页没有出现，无法验证状态球位置"
    assert ls.get("scale") == pytest.approx(0.54, abs=1e-6), (
        f"壳层推的倍率没有落到页面：__maarmUiScale={ls.get('scale')}")
    assert ls.get("zoom") == "0.54", f"页面没有按倍率缩放：zoom={ls.get('zoom')!r}"

    for phase in ("before", "after"):
        m = ls.get(phase) or {}
        assert m, f"{phase} 阶段没有量到过渡页"
        sp, orb = m["spacer"], m["orb"]
        for edge in ("left", "top", "right", "bottom"):
            assert abs(orb[edge] - sp[edge]) <= 1.5, (
                f"{phase} 阶段状态球与占位块在 {edge} 上错位：球={orb} 占位块={sp}")
        assert m["copyCenter"] is not None, "没有量到文案标题"
        assert abs(m["copyCenter"] - m["vw"] / 2) <= 2, (
            f"{phase} 阶段文案没有横向居中：标题中心 {m['copyCenter']}，视口宽 {m['vw']}")


def test_tour_hole_follows_ui_scale(tmp_path):
    """小屏把界面整体缩放后，引导的高亮孔必须跟着目标走。

    缩放会改变 getBoundingClientRect 的坐标系，挡板按布局坐标定位：一旦漏换算，
    孔洞会整体偏移、目标被挡板盖住，用户点哪儿都没反应，卡死在第一步。"""
    out = _run(tmp_path, "tourscale", window_size="765,510")
    ts = out.get("tourScale") or {}
    assert ts.get("tourAt"), "场景没有进入聚光灯，无法验证高亮孔"
    assert ts.get("scale") == pytest.approx(0.54, abs=1e-6), (
        f"壳层推的倍率没有落到页面：__maarmUiScale={ts.get('scale')}")
    assert ts.get("zoom") == "0.54", f"页面没有按倍率缩放：zoom={ts.get('zoom')!r}"

    before = ts.get("before") or {}
    assert before.get("hitInTarget") is True, (
        "未缩放时目标中心就不是可点元素，场景本身不成立：" + str(before.get("hitId")))

    after = ts.get("after") or {}
    t, ring = after.get("target") or {}, after.get("ring") or {}
    assert ring, "高亮环不存在"
    assert after.get("hitInTarget") is True, (
        f"缩放后目标中心被挡板盖住（命中 {after.get('hitId')!r}），用户点不动这一步")
    assert ring["left"] <= t["left"] + 1.5 and ring["top"] <= t["top"] + 1.5, (
        f"高亮环没有罩住目标左上角：环={ring} 目标={t}")
    assert ring["right"] >= t["right"] - 1.5 and ring["bottom"] >= t["bottom"] - 1.5, (
        f"高亮环没有罩住目标右下角：环={ring} 目标={t}")

    # 四块挡板 + 孔洞必须正好铺满视口：漏换算时不只是孔洞错位，遮罩本身也盖不满屏幕
    blocks = {b["block"]: b for b in (after.get("blocks") or [])}
    assert set(blocks) == {"top", "left", "right", "bottom"}, f"挡板缺失：{blocks.keys()}"
    vw, vh = after["vw"], after["vh"]
    for name, b in blocks.items():
        assert b["left"] >= -1 and b["top"] >= -1, f"{name} 挡板跑出视口左上：{b}"
        assert b["right"] <= vw + 1 and b["bottom"] <= vh + 1, f"{name} 挡板跑出视口右下：{b}"
    assert abs(blocks["top"]["bottom"] - ring["top"]) <= 1.5, (
        f"上方挡板没有落在孔洞上沿：挡板={blocks['top']} 环={ring}")
    assert abs(blocks["bottom"]["top"] - ring["bottom"]) <= 1.5, (
        f"下方挡板没有落在孔洞下沿：挡板={blocks['bottom']} 环={ring}")
    assert abs(blocks["left"]["right"] - ring["left"]) <= 1.5, (
        f"左侧挡板没有落在孔洞左沿：挡板={blocks['left']} 环={ring}")
    assert abs(blocks["right"]["left"] - ring["right"]) <= 1.5, (
        f"右侧挡板没有落在孔洞右沿：挡板={blocks['right']} 环={ring}")

    bubble = after.get("bubble") or {}
    assert bubble, "说明气泡不存在"
    assert bubble["left"] >= -1 and bubble["right"] <= vw + 1, (
        f"说明气泡横向跑出窗口：{bubble} 视口宽 {vw}")
    assert bubble["top"] >= -1 and bubble["bottom"] <= vh + 1, (
        f"说明气泡纵向跑出窗口：{bubble} 视口高 {vh}")


def test_slow_dashboard_reuses_inflight_request(tmp_path):
    out = _run(tmp_path, "slowdash")
    assert out["dashLoaded"] == "demo", "慢回包也必须把看板内容画出来"
    assert out["dashCalls"] <= 3, f"同一看板的轮询不应反复发新请求：{out['dashCalls']} 次"
    assert out["modals"] == 0
    assert out["warmupDone"] is True, "看板慢但仍在时限内画完，应正常写标记"


# ---------------------------------------------------------------------------
#  取证重试的契约：只重试环境性失败，重试必须可见，两次都挂才算失败
# ---------------------------------------------------------------------------

class _FakeProc:
    """subprocess.run 的替身：只带 `_run` 会读的三样东西。"""

    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "") -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def _dom(payload: dict | None = None) -> str:
    body = json.dumps(payload if payload is not None else {"hidden": True})
    return '<html><body><pre id="probe-out">' + html_lib.escape(body) + "</pre></body></html>"


@pytest.fixture(autouse=True)
def _clean_retry_log():
    RETRY_LOG.clear()
    yield
    RETRY_LOG.clear()


@pytest.fixture
def retry_env(monkeypatch, tmp_path):
    """把「杀进程」换成空操作，并给出记录调用次数的 subprocess.run 替身工厂。"""
    monkeypatch.setattr(sys.modules[__name__], "_kill_by_profile", lambda profile: None)
    calls = []

    def make(behaviours):
        queue = list(behaviours)

        def fake_run(args, **kwargs):
            calls.append({"args": list(args), "timeout": kwargs.get("timeout")})
            item = queue.pop(0) if queue else _FakeProc(_dom())
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setattr(subprocess, "run", fake_run)
        return calls, queue

    return make


def test_retry_recovers_from_timeout_and_reports_it(tmp_path, retry_env):
    calls, _ = retry_env([subprocess.TimeoutExpired("edge", 180), _FakeProc(_dom({"hidden": True}))])
    with pytest.warns(RuntimeWarning, match="第 1 次取证失败"):
        out = _run(tmp_path, "normal")
    assert out["hidden"] is True
    assert len(calls) == 2, "超时这类环境性失败必须重试一次"
    assert calls[0]["timeout"] == _RUN_TIMEOUT_S and calls[1]["timeout"] == _RETRY_TIMEOUT_S
    assert "profile-normal-1" in " ".join(calls[0]["args"]), "每次尝试用独立 profile，避免被上一次锁住"
    assert "profile-normal-2" in " ".join(calls[1]["args"])
    assert len(RETRY_LOG) == 1 and "重试一次" in RETRY_LOG[0], "重试必须留痕，不能静默"


def test_retry_recovers_from_browser_without_dom(tmp_path, retry_env):
    calls, _ = retry_env([_FakeProc("", returncode=1), _FakeProc(_dom({"hidden": False}))])
    with pytest.warns(RuntimeWarning, match="没输出 DOM"):
        out = _run(tmp_path, "envfail")
    assert out["hidden"] is False
    assert len(calls) == 2


def test_two_environment_failures_still_fail(tmp_path, retry_env):
    retry_env([subprocess.TimeoutExpired("edge", 180), subprocess.TimeoutExpired("edge", 120)])
    with pytest.warns(RuntimeWarning), pytest.raises(AssertionError, match="连续 2 次"):
        _run(tmp_path, "latepopup")
    assert len(RETRY_LOG) == 1, "只重试一次：第二次失败就判红，不再循环"


def test_page_that_ran_but_wrote_no_result_is_not_retried(tmp_path, retry_env):
    """拿到 DOM 却没有验收结果 = 页面自己跑挂了，属真失败，不重试。"""
    calls, _ = retry_env([_FakeProc("<html><body>跑挂了</body></html>", returncode=0)])
    with pytest.raises(AssertionError, match="没有验收结果"):
        _run(tmp_path, "dashfail")
    assert len(calls) == 1, "真失败不得靠重试掩盖"
    assert RETRY_LOG == []


def test_probe_payload_mismatch_is_assertion_level(tmp_path, retry_env):
    """取证拿到但数值不对，由调用方断言——`_run` 只负责取回 JSON。"""
    retry_env([_FakeProc(_dom({"hidden": False, "step": "预热"}))])
    out = _run(tmp_path, "normal")
    assert out == {"hidden": False, "step": "预热"}
    assert RETRY_LOG == []
