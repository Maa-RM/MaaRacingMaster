// MaaRM shell 前端 —— 选中态极光（模块选择页的卡片）。
//
// 选中卡片里垫一片 WebGL 画布，品牌红为主调的色散折叠光帘贴着底边缓慢流过；
// 鼠标进卡片时加亮一档（进得快、退得慢），离开回落。
//
// 为什么是折痕 + 通道色散，而不是宽平滑噪声：
//   1. 宽平滑噪声在 ~100px 高的小卡上没有亮脊与暗隙，会糊成一团均匀红雾；
//      用 1 - abs(sin) 折叠波捏出 2~3 道倾斜舒展的光脊，一侧锐利、一侧拖尾，才有光帘感。
//   2. 单一红色相线性混合没有折射感；对暖波 / 主波 / 冷波做微小横向错位采样，
//      主脊保持品牌红，两侧自然浮现暖橙金与品红/微青紫的棱镜色散边。
//   3. 纯加性混合遇到亮封面（白底、黄卡）会直接烧成白，所以走预乘 alpha 的同层合成，
//      暗面与光面在着色器里一次算完，不再另叠一层 CSS 红光。
//
// 选中即出现：画布随选中类挂载，不做淡入、不吃饭「生长」——长出来的过程本身就会被看成闪一下。
// 对外只有 sync(root) 与 reset()：按卡片的选中类差量挂载 / 卸载，重复调用无副作用；
// 不支持的引擎（无 WebGL）直接不画，选中仍由角标表达。
(function () {
  'use strict';

  var VERT = [
    'attribute vec2 aPos;',
    'void main() { gl_Position = vec4(aPos, 0.0, 1.0); }'
  ].join('\n');

  var FRAG = [
    '#ifdef GL_FRAGMENT_PRECISION_HIGH',
    'precision highp float;',
    '#else',
    'precision mediump float;',
    '#endif',
    'uniform vec2 uRes;',
    'uniform float uTime;',
    'uniform float uSeed;',
    'uniform float uHover;',
    '',
    'float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123); }',
    '',
    'float vnoise(vec2 p) {',
    '  vec2 i = floor(p);',
    '  vec2 f = fract(p);',
    '  vec2 u = f * f * (3.0 - 2.0 * f);',
    '  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),',
    '             mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);',
    '}',
    '',
    'float fbm2(vec2 p) {',
    '  float v = 0.0;',
    '  float a = 0.5;',
    '  for (int i = 0; i < 2; i++) { v += a * vnoise(p); p = p * 2.07 + 5.3; a *= 0.55; }',
    '  return v / 0.775;',
    '}',
    '',
    '// 光滑宽幅极光场：饱满底座 + 双波柔和起伏，保证左右分布均衡、不偏心半边黑',
    'vec2 auroraField(vec2 uv, float aspect, float t, float seed, float chOffset) {',
    '  float px = (uv.x + chOffset) * aspect;',
    '  float py = uv.y;',
    '  float warp = fbm2(vec2(px * 0.85 - t * 0.25 + seed * 5.0, py * 0.90 + t * 0.18));',
    '  float phase = px * 2.15 - py * 0.50 + warp * 1.65 + t * 0.45 + seed * 6.28318;',
    '',
    '  float w1 = 0.5 + 0.5 * sin(phase);',
    '  float w2 = 0.5 + 0.5 * sin(phase * 0.78 + 2.1 - t * 0.30);',
    '',
    '  float wave = pow(w1, 1.35) * 0.65 + pow(w2, 1.25) * 0.35;',
    '  float band = 0.44 + 0.56 * wave;',
    '  float halo = 0.48 + 0.52 * (w1 * 0.60 + w2 * 0.40);',
    '  return vec2(band, halo);',
    '}',
    '',
    'void main() {',
    '  vec2 uv = gl_FragCoord.xy / uRes;',
    '  float aspect = uRes.x / max(uRes.y, 1.0);',
    '  float t = uTime * 0.22;',
    '',
    '  // 宽幅色散错位：暖橙 ↔ 品牌红 ↔ 品红/微青紫梯度沿整条底边流转',
    '  float disp = 0.065 + 0.020 * uHover;',
    '  vec2 fWarm = auroraField(uv, aspect, t, uSeed,  disp);',
    '  vec2 fCore = auroraField(uv, aspect, t, uSeed,  0.0);',
    '  vec2 fCool = auroraField(uv, aspect, t, uSeed, -disp);',
    '',
    '  // 上沿高度：左右基准均衡，只由色散场与两道慢波决定起伏',
    '  float crest = 0.36',
    '    + 0.06 * sin(uv.x * 3.1 + uSeed * 6.28318 + t * 0.7)',
    '    + 0.14 * fCore.y;',
    '  float rise = pow(1.0 - smoothstep(0.0, crest, uv.y), 1.05);',
    '',
    '  // 底边柔光收口',
    '  float rim = exp(-uv.y * 16.0);',
    '',
    '  float hv = 1.0 + 0.48 * uHover;',
    '',
    '  // 局部暗底：整条底边均衡压暗暖色封面，让红与色散边缘干净透出',
    '  float shade = rise * (0.25 - 0.09 * uHover) * (0.58 + 0.42 * fCore.y);',
    '  vec3 shadeC = vec3(0.05, 0.005, 0.022);',
    '',
    '  // 色散色彩合成：主调锁定品牌红，两侧自然晕开冷暖光谱',
    '  vec3 brandRed = vec3(1.00, 0.12, 0.12);',
    '  vec3 deepRed  = vec3(0.42, 0.02, 0.06);',
    '  vec3 warmEdge = vec3(1.00, 0.46, 0.14);',
    '  vec3 magenta  = vec3(0.90, 0.15, 0.64);',
    '  vec3 cyanTint = vec3(0.24, 0.65, 1.00);',
    '',
    '  float warmDiff = max(fWarm.x - fCore.x, 0.0) + 0.45 * max(fWarm.y - fCore.y, 0.0);',
    '  float coolDiff = max(fCool.x - fCore.x, 0.0) + 0.45 * max(fCool.y - fCore.y, 0.0);',
    '  float coreGlow = fCore.x * 0.88 + fCore.y * 0.28;',
    '',
    '  vec3 lightCol = deepRed * (fCore.y * 0.42)',
    '                + brandRed * coreGlow',
    '                + warmEdge * (warmDiff * 1.85)',
    '                + magenta  * (coolDiff * 1.75)',
    '                + cyanTint * (max(fCool.x - fWarm.x, 0.0) * 0.90);',
    '',
    '  float hotCore = pow(clamp(fCore.x, 0.0, 1.0), 2.2);',
    '  lightCol += vec3(1.00, 0.68, 0.62) * (hotCore * 0.30);',
    '',
    '  vec3 rimCol = mix(brandRed, warmEdge, 0.42 * clamp(fWarm.y, 0.0, 1.0));',
    '  rimCol = mix(rimCol, magenta, 0.36 * clamp(fCool.y, 0.0, 1.0));',
    '',
    '  float glowMask = clamp((coreGlow * 0.78 + (warmDiff + coolDiff) * 0.70) * rise * hv + rim * 0.18 * hv, 0.0, 1.0);',
    '  vec3 lit = lightCol * rise * 0.88 * hv + rimCol * (rim * 0.22 * hv);',
    '',
    '  float a = min(shade + glowMask * 0.85, 0.88);',
    '  // 预乘输出：与 WebGL ONE / ONE_MINUS_SRC_ALPHA 混合配套',
    '  vec3 pre = shadeC * shade + lit * (1.0 - shade * 0.35);',
    '  pre = min(pre, vec3(a));',
    '  gl_FragColor = vec4(pre, a);',
    '}'
  ].join('\n');

  var DPR_CAP = 2;
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var live = [];        // 正在跑的实例
  var rafId = 0;
  var t0 = performance.now();

  function compile(gl, type, src) {
    var s = gl.createShader(type);
    if (!s) return null;
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
      console.error('[aurora] shader 编译失败：' + gl.getShaderInfoLog(s));
      return null;
    }
    return s;
  }

  // 一片画布一套上下文与程序；全屏三角形铺满，顶点数据只有一个常量缓冲。
  function build(canvas) {
    var gl = canvas.getContext('webgl', {
      alpha: true, antialias: false, depth: false, stencil: false,
      premultipliedAlpha: true, preserveDrawingBuffer: false,
    });
    if (!gl) return null;
    var vs = compile(gl, gl.VERTEX_SHADER, VERT);
    var fs = compile(gl, gl.FRAGMENT_SHADER, FRAG);
    if (!vs || !fs) return null;
    var prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      console.error('[aurora] 程序链接失败：' + gl.getProgramInfoLog(prog));
      return null;
    }
    gl.useProgram(prog);
    var buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    var loc = gl.getAttribLocation(prog, 'aPos');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    // 预乘 alpha 的标准合成：片元输出 col*a，与此处 ONE / ONE_MINUS_SRC_ALPHA 配套。
    // 加光感由颜色本身（亮红叠在压暗层上）给出，不靠纯加性混合——
    // 纯加性遇到亮封面（白底、黄卡）会直接烧成一片白。
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    return {
      gl: gl,
      uRes: gl.getUniformLocation(prog, 'uRes'),
      uTime: gl.getUniformLocation(prog, 'uTime'),
      uSeed: gl.getUniformLocation(prog, 'uSeed'),
      uHover: gl.getUniformLocation(prog, 'uHover'),
    };
  }

  function resize(canvas, gl) {
    var w = canvas.clientWidth;
    var h = canvas.clientHeight;
    if (!w || !h) return false;
    var dpr = Math.min(window.devicePixelRatio || 1, DPR_CAP);
    var pw = Math.round(w * dpr);
    var ph = Math.round(h * dpr);
    if (canvas.width === pw && canvas.height === ph) return true;
    canvas.width = pw;
    canvas.height = ph;
    gl.viewport(0, 0, pw, ph);
    return true;
  }

  function draw(it, t) {
    var canvas = it.canvas;
    if (!resize(canvas, it.gl)) return;
    var gl = it.gl;
    gl.uniform2f(it.uRes, canvas.width, canvas.height);
    gl.uniform1f(it.uTime, t);
    gl.uniform1f(it.uSeed, it.seed);
    gl.uniform1f(it.uHover, it.hover);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  function tick(now) {
    var t = (now - t0) / 1000;
    var dt = Math.min(0.05, (now - (tick.last || now)) / 1000);
    tick.last = now;
    for (var i = 0; i < live.length; i++) {
      var it = live[i];
      // 悬停加亮：走 0.12s 的追值，进得快、退得慢，不会一跳一跳
      var k = it.hoverTarget > it.hover ? 10 : 6;
      it.hover += (it.hoverTarget - it.hover) * Math.min(1, dt * k);
      draw(it, t);
    }
    rafId = live.length ? requestAnimationFrame(tick) : 0;
  }

  function mount(cell, index) {
    var canvas = document.createElement('canvas');
    canvas.className = 'task-gallery-aurora';
    canvas.setAttribute('aria-hidden', 'true');
    var it = build(canvas);
    if (!it) return null;        // 没有 WebGL：不画，选中仍由角标表达
    it.canvas = canvas;
    it.cell = cell;
    it.hover = 0;
    it.hoverTarget = 0;
    // 种子只决定帘子的相位：六张卡的极光不该同步呼吸
    it.seed = ((index * 0.37 + 0.11) % 1);
    // 画布不吃指针事件，悬停挂在卡片上
    it.onEnter = function () { it.hoverTarget = 1; };
    it.onLeave = function () { it.hoverTarget = 0; };
    cell.addEventListener('mouseenter', it.onEnter);
    cell.addEventListener('mouseleave', it.onLeave);
    cell.insertBefore(canvas, cell.querySelector('.task-gallery-banner'));
    // 首帧先画一张，避免出场时是一块空画布
    draw(it, 0);
    return it;
  }

  function unmount(it) {
    var gl = it.gl;
    if (it.cell) {
      it.cell.removeEventListener('mouseenter', it.onEnter);
      it.cell.removeEventListener('mouseleave', it.onLeave);
    }
    var lose = gl.getExtension('WEBGL_lose_context');
    if (lose) lose.loseContext();
    if (it.canvas && it.canvas.parentNode) it.canvas.parentNode.removeChild(it.canvas);
  }

  // 差量同步：选中的挂上、取消的摘掉。重复调用不重复挂载。
  function sync(root) {
    if (!root) return;
    var cells = root.querySelectorAll('.task-gallery-cell[data-manage]');
    var want = [];
    Array.prototype.forEach.call(cells, function (cell, i) {
      if (!cell.classList.contains('task-gallery-cell--selected')) return;
      var have = null;
      for (var k = 0; k < live.length; k++) if (live[k].cell === cell) have = live[k];
      if (!have) {
        have = mount(cell, i);
        if (!have) return;
        live.push(have);
      }
      want.push(have);
    });
    live = live.filter(function (it) {
      // 网格被整体重画时，旧实例的画布已经不在文档里：一并释放，别继续给死画布画帧
      if (want.indexOf(it) !== -1 && it.canvas.isConnected) return true;
      unmount(it);
      return false;
    });
    if (reduce) {
      live.forEach(function (it) { draw(it, 0); });
      return;
    }
    if (live.length && !rafId) rafId = requestAnimationFrame(tick);
    if (!live.length && rafId) { cancelAnimationFrame(rafId); rafId = 0; }
  }

  // 整页收走时释放全部实例：页关掉后画布还连着 DOM，不主动放会一直空转
  function reset() {
    live.forEach(unmount);
    live = [];
    if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
  }

  window.MaaRMAurora = { sync: sync, reset: reset };
})();
