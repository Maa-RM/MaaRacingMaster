// 环境中心渲染的转义锁：后端字段是外部输入（注册表项名/驱动名/侧车报错文本），
// 拼进 innerHTML 前必须一律过 escHtml。这里直接调构造函数断言输出，不跑浏览器。
//
// 判据：payload 里的标签与属性分隔符只能以实体形式出现，raw 形式出现即注入。
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

// 与 rpc.js 的 escHtml 同语义（五个字符），这里给出便于断言的独立实现。
function escHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

// 模块在加载时解构 window.MaaRM，因此桩对象要在 require 前就位；
// 需要换行为时改桩对象的 call 属性（不能整体替换对象）。
const maarmStub = { call: async () => ({}) };
// openModal / showError 同样在加载时被解构，桩要在 require 前就位并记录最后一次调用
const seen = { modal: null };

globalThis.window = {
  MaaRM: {
    maarm: maarmStub,
    showError: () => {},
    openModal: (opts) => { seen.modal = opts; },
    escHtml,
    waitFor: async () => false,
    registerWarmup: () => {},
    // 故意不给 toolSheet：模块加载时的 register 走不到，构造与渲染不受影响
  },
};

const mod = require('../../apps/MaaRacingMaster.Shell/frontend/js/env-center.js');

const OPEN = '<img src=x onerror="alert(1)">';
const BREAK = '"><script>alert(1)</script>';

function assertNoRawMarkup(html, where) {
  assert.ok(!html.includes('<img'), `${where}: payload 的标签未被转义`);
  assert.ok(!html.includes('<script'), `${where}: payload 的 script 标签未被转义`);
  assert.ok(!/onerror="/.test(html), `${where}: payload 的事件属性未被转义`);
  assert.ok(html.includes('&lt;img'), `${where}: 未见转义痕迹，判据可能失效`);
}

function assertAttrsQuoted(html, where) {
  // 属性值里出现裸引号即提前闭合属性；转义后只应有实体
  for (const m of html.matchAll(/data-(?:id|target)="([^"]*)"/g)) {
    assert.ok(!/[<>"']/.test(m[1]), `${where}: 属性值含裸分隔符 ${m[1]}`);
  }
}

function poisonedOptimizerItem() {
  return {
    id: BREAK,
    name: OPEN,
    effect: OPEN,
    detail: OPEN,
    value_name: OPEN,
    hive: BREAK,
    kind: 'protocol_command',
    paths: [OPEN],
    options: { [BREAK]: OPEN },
    current: BREAK,
    available: false,
    unavailable_note: OPEN,
    prompt_ignored: true,
    apply_label: BREAK,
    restore_label: BREAK,
  };
}

test('权限优化项：所有后端字段都被转义后进 HTML', () => {
  const html = mod.optimizerItemHtml(poisonedOptimizerItem());
  assertNoRawMarkup(html, 'optimizerItemHtml');
  assertAttrsQuoted(html, 'optimizerItemHtml');
});

test('权限优化项：可优化分支（按钮标签/ID）同样转义', () => {
  const it = poisonedOptimizerItem();
  it.available = true;
  it.optimized = false;
  const html = mod.optimizerItemHtml(it);
  assertNoRawMarkup(html, 'optimizerItemHtml(可优化)');
  assertAttrsQuoted(html, 'optimizerItemHtml(可优化)');
  assert.ok(html.includes('data-id="'), '操作按钮应仍带 data-id');
});

test('可选依赖项：guide_target 属性与全部文案都被转义', () => {
  const html = mod.depItemHtml({
    state: 'missing',
    name: OPEN,
    effect: OPEN,
    degrade: OPEN,
    official: OPEN,
    detail: OPEN,
    guide_target: BREAK,
    guide_label: BREAK,
  });
  assertNoRawMarkup(html, 'depItemHtml');
  assertAttrsQuoted(html, 'depItemHtml');
});

test('渲染失败与启动体检弹窗：错误文本与项文案都被转义', async () => {
  // renderDepList 的失败分支直接写 innerHTML，错误信息是侧车原样文本
  const el = { innerHTML: '' };
  const realCall = maarmStub.call;
  maarmStub.call = async () => { throw new Error(OPEN); };
  try {
    await mod.renderDepList(el, {});
  } finally {
    maarmStub.call = realCall;
  }
  assertNoRawMarkup(el.innerHTML, 'renderDepList 失败分支');
});

test('启动体检弹窗 body 的项名与后果字段被转义', async () => {
  const realCall = maarmStub.call;
  maarmStub.call = async () => ({ items: [{ id: 'x', name: OPEN, effect: OPEN, optimized: false }] });
  seen.modal = null;
  try {
    await mod.checkRegistryOptimizations();
  } finally {
    maarmStub.call = realCall;
  }
  assert.ok(seen.modal && seen.modal.bodyHtml, '未捕获到体检弹窗');
  assertNoRawMarkup(seen.modal.bodyHtml, 'checkRegistryOptimizations');
});
