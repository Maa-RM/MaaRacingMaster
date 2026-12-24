import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

// 直接加载正式 run.js + status-label.js（非复制逻辑），用最小 DOM 桩驱动真实
// btn-stop.onclick 与 MaaRM.pollStatus，锁「点停止立即有反馈、收尾中不回跳运行中、收尾完还原」。
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const FRONTEND = path.join(ROOT, 'apps', 'MaaRacingMaster.Shell', 'frontend');

function makeElement(id) {
  const classes = new Set();
  return {
    id, textContent: '', innerHTML: '', disabled: false, className: '', dataset: {},
    onclick: null,
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    },
    _classes: classes,
    addEventListener() {}, removeAttribute() {}, setAttribute() {},
    closest() { return null; }, querySelector() { return null; },
    querySelectorAll() { return []; },
  };
}

function loadHarness({ callImpl, onError }) {
  const els = new Map();
  const $ = (id) => {
    if (!els.has(id)) els.set(id, makeElement(id));
    return els.get(id);
  };
  const sharedState = {
    is_running: false, modules: [], queue: { order: [], enabled: {} }, breakpoints: {},
    expanded: {}, moduleAssets: {},
  };
  const orbStates = [];
  const errors = [];
  const MaaRM = {
    maarm: { call: callImpl },
    $, state: sharedState,
    reportError: onError || ((lvl, msg) => errors.push(msg)),
    showError: (msg) => errors.push(msg),
    waitFor: async () => null, twoFrames: async () => {},
    renderModulePages() {}, openModal() {},
    syncDashboardCenter() {}, refreshDashboardRunState() {},
    registerWarmup() {}, renderPerfCard() {},
  };
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout: () => 1, clearTimeout() {}, // 阻止 pollStatus finally 自排定时器循环
    document: { addEventListener() {}, getElementById: $, querySelector: () => null, querySelectorAll: () => [] },
    StatusOrb: { setState: (s) => orbStates.push(s) },
  };
  sandbox.window = sandbox;
  sandbox.window.MaaRM = MaaRM;
  sandbox.window.StatusOrb = sandbox.StatusOrb;
  vm.createContext(sandbox);
  for (const rel of ['js/status-label.js', 'js/run.js']) {
    vm.runInContext(fs.readFileSync(path.join(FRONTEND, rel), 'utf8'), sandbox, { filename: rel });
  }
  return { els, $, MaaRM, orbStates, errors };
}

function runningPayload(extra = {}) {
  return {
    is_running: true, worker_active: true, stopping: false,
    current_stage: '驾驶中', model_ok: true, perf: {},
    queue_run: { index: 0, total: 1, current_module: 'infinite_drive', current_name: '极速狂飙' },
    ...extra,
  };
}

test('点停止按钮：RPC 未回包前就已切「正在停止」+ 置灰 + 状态球 stopping；旧轮询回来不回跳', async () => {
  let stopResolve;
  const stopPromise = new Promise((res) => { stopResolve = res; });
  let currentStatus = runningPayload();
  const h = loadHarness({
    callImpl: async (method) => {
      if (method === 'get_status') return currentStatus;
      if (method === 'stop') return stopPromise;
      return {};
    },
  });
  const stopBtn = h.$('btn-stop');
  const stopLabel = h.$('btn-stop-label');
  const statusText = h.$('status-text');

  await h.MaaRM.pollStatus();
  assert.equal(statusText.textContent, '运行中 · 当前: 驾驶中');
  assert.equal(stopBtn.disabled, false);
  assert.equal(stopLabel.textContent, '停止');

  const clickDone = stopBtn.onclick(); // 不立即 await：此刻 stop RPC 还悬着
  // 点击后的同一帧（同步）就必须有完整视觉变化
  assert.equal(stopBtn.disabled, true, '点击瞬间停止按钮必须立即禁用防连点');
  assert.equal(stopLabel.textContent, '正在停止');
  assert.equal(stopBtn.classList.contains('is-stopping'), true);
  assert.equal(statusText.textContent, '停止中...');
  assert.equal(h.orbStates.at(-1), 'stopping');

  // 在 stop RPC 返回前插入一轮「尚未看到停止标记」的旧轮询响应：乐观标记须顶住不闪回运行中
  await h.MaaRM.pollStatus();
  assert.equal(statusText.textContent, '停止中...', '在途旧轮询不得把停止中刷回运行中');

  stopResolve({});
  await clickDone;

  // 后端确认停止中：即便阶段名与 queue_run.current_name 仍非空，也必须维持「停止中...」
  currentStatus = runningPayload({ stopping: true });
  await h.MaaRM.pollStatus();
  assert.equal(statusText.textContent, '停止中...');
  assert.equal(stopLabel.textContent, '正在停止');
  assert.equal(stopBtn.disabled, true);

  // 收尾彻底完成：按钮与状态球还原，开始按钮重新可用
  currentStatus = {
    is_running: false, worker_active: false, stopping: false, current_stage: '',
    queue_run: null, model_ok: true, perf: {},
  };
  await h.MaaRM.pollStatus();
  assert.equal(statusText.textContent, '系统就绪');
  assert.equal(stopLabel.textContent, '停止');
  assert.equal(stopBtn.disabled, true);
  assert.equal(stopBtn.classList.contains('is-stopping'), false);
  assert.equal(h.$('btn-start').disabled, false);
  assert.equal(h.orbStates.at(-1), 'ready');
});

test('停止 RPC 发送失败：解除乐观停止态、还原最近状态并如实报失败（不谎报后台断开）', async () => {
  let shouldFail = false;
  const h = loadHarness({
    callImpl: async (method) => {
      if (method === 'get_status') return runningPayload();
      if (method === 'stop' && shouldFail) throw new Error('rpc timeout');
      return {};
    },
  });
  const stopBtn = h.$('btn-stop');
  await h.MaaRM.pollStatus();
  shouldFail = true;
  await stopBtn.onclick();
  assert.equal(h.$('btn-stop-label').textContent, '停止');
  assert.equal(stopBtn.disabled, false, '仍在运行且停止未送达时按钮应恢复可点');
  assert.equal(h.$('status-text').textContent, '运行中 · 当前: 驾驶中');
  assert.ok(h.errors.some((m) => m.includes('停止指令发送失败') && !m.includes('后台已断开')),
    `报错文案应如实说明停止指令失败: ${JSON.stringify(h.errors)}`);
});
