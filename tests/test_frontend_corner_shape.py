# -*- coding: utf-8 -*-
"""圆角形状（corner-shape）的边界锁：只作用于「面」类，且半径必须一起补。

2026-10-31 的裁定：``corner-shape`` 批准**试点**，全站替换等视觉验收；
同日第二轮裁定：试点通过，``squircle`` 定为全局默认曲率，选卡卡片并入。

第一版试点踩了两个坑，这个文件把两条都锁上：

1. **必须包在 ``@supports`` 里**：corner-shape 仍是实验特性，不支持的引擎要自动
   退回 ``border-radius`` 圆弧，不能出现「属性被解析但画不出」的半吊子状态。
2. **半径必须跟着补**：超椭圆的切角比圆弧浅（0.292×R vs 0.414×R），只换形状不换半径
   会让圆角看起来几乎成了方角——第一版就是这个毛病。
3. **作用域只到「面」类**：卡片 / 关于页头卡 / 任务卡 / 日志卡 / 弹窗 / 选卡卡片。
   它们同屏出现，只改一处必然「各有各的样子」；但也不许扩到按钮、输入框或全站选择器。
4. **选卡卡片的选中态不再自算路径**：描边（从底边中点爬到顶边中点）连同它的几何模块
   一起退役，选中改由「角标 + 极光画布」表达。轮廓、照片裁切、边框仍必须来自 CSS
   的 border-radius + corner-shape，JS 不许自己裁轮廓。

局限：源码文本断言只能证明「写法没越界」，不证明观感。观感由
``apps/MaaRacingMaster.Shell/tools/measure_corner_shape.py`` 量（面积比、轮廓偏差），再由人开一次真机确认。
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STYLE = REPO / "apps" / "MaaRacingMaster.Shell" / "frontend" / "style.css"
FRONTEND = REPO / "apps" / "MaaRacingMaster.Shell" / "frontend"

PILOT_HEADER = "圆角形状试点"


def _pilot_block(css: str) -> str:
    """取出试点 @supports 块（含首尾大括号）。抽取规则失效时直接失败，不静默通过。

    按 `@supports (corner-shape: …) {` 精确匹配，不按注释里的字样定位——说明文字
    里也会出现 `@supports`，按文本搜索会抽到注释。
    """
    m = re.search(r"@supports \(corner-shape:[^{]*\{", css)
    assert m, "找不到 corner-shape 的 @supports 守卫块（试点被拆掉了？）"
    brace = css.index("{", m.start())
    depth = 0
    for i in range(brace, len(css)):
        if css[i] == "{":
            depth += 1
        elif css[i] == "}":
            depth -= 1
            if depth == 0:
                return css[m.start():i + 1]
    raise AssertionError("试点 @supports 块未闭合，抽取规则已失效")


def test_pilot_is_guarded_by_supports():
    """试点必须整块包在 @supports 里——降级靠它自动生效，不另写覆盖规则。"""
    css = STYLE.read_text(encoding="utf-8")
    block = _pilot_block(css)
    assert block.startswith("@supports (corner-shape:"), block[:80]
    assert "corner-shape: var(--maarm-corner-shape)" in block


def test_corner_shape_appears_only_inside_the_pilot_block():
    """除试点块外，全文件不得出现生效的 corner-shape 声明（token 定义除外）。"""
    css = STYLE.read_text(encoding="utf-8")
    block = _pilot_block(css)
    outside = css.replace(block, "")
    # 允许：变量定义 --maarm-corner-shape（它不是属性声明）
    offenders = re.findall(r"(?<!-)\bcorner-shape\s*:", outside)
    assert not offenders, f"试点块外出现 corner-shape 声明: {offenders}"


def test_pilot_scope_is_surface_classes_only():
    """作用域只到「面」类，不含全站选择器与控件。"""
    block = _pilot_block(STYLE.read_text(encoding="utf-8"))
    body = block[block.index("{") + 1:-1]   # 守卫块内部（可能有多条规则）
    body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)   # 注释不是选择器，先剥掉
    for want in (".card", ".about-hero", ".task-item", ".log-section",
                 ".maarm-modal-card", ".task-gallery-cell"):
        assert want in body, f"面类 {want} 未纳入，同屏会不统一"
    for forbidden in ("*", "body", ".maarm-btn", "input", "textarea", "a "):
        assert forbidden not in body, f"作用域越界: {forbidden}"


def test_radius_is_compensated_inside_the_guard():
    """半径必须按「等效圆」补：非圆弧的拐角会贴边收，肉眼圆润度远小于 border-radius。

    实测（同一半径，按拐角缺口面积折算等效圆半径）：round 1.00 / squircle 0.69 /
    superellipse(2.5) 0.54 / superellipse(3) 0.43。
    前两版就是漏了这条：superellipse(3) + 12px 只相当于 5.2px 圆弧，比原 8px 还小。
    """
    block = _pilot_block(STYLE.read_text(encoding="utf-8"))
    assert "corner-shape: squircle" in block, "应用 squircle（非圆弧里最圆的一档）"
    assert "border-radius: 16px" in block, "卡片面没把半径补到 16（等效约 11px）"
    assert "border-radius: 20px" in block, "弹窗没把半径补到 20（等效约 14px）"


def test_gallery_radius_is_one_notch_under_the_card_gap():
    """选卡半径 12px 由版式定：它必须小于卡片间距，否则相邻两卡的圆角把缝挤成梭形。

    间距 20px + 半径 20px 时，缝的中段只剩 20px、两端被两个圆角撑到 20+80=100px 的
    深口袋，网格看着像一窝药丸；半径压到 12 后缝的中段是完整直边。改这个数就等于
    改版式观感，需与 style.css 里模块选择页的间距旋钮一起复核。
    """
    css = STYLE.read_text(encoding="utf-8")
    assert "--gal-radius: 12px" in css, "选卡半径被改动，需与卡片间距一起复核"
    assert "#tool-sheet .task-gallery {" in css and "gap: 20px" in css, \
        "卡片间距与半径是配套关系，间距被改动时半径要一起复核"


def test_selected_state_has_no_self_drawn_stroke():
    """选中态不再有描边与它的生长动画；红的唯一出处是卡片里的极光画布。"""
    css = STYLE.read_text(encoding="utf-8")
    assert "stroke-dashoffset" not in css, "描边的 dashoffset 生长动画应已退役"
    assert ".task-gallery-stroke" not in css, "描边样式应已退役"
    assert ".task-gallery-cell::before" not in css, "铺在卡片上的第二层红光应已退役"
    assert ".task-gallery-check" in css, "选中角标（圆圈 + 对勾）未接线"
    assert ".task-gallery-aurora" in css, "极光画布未接线"
    js = (FRONTEND / "js" / "aurora.js").read_text(encoding="utf-8")
    # 轮廓仍不归 JS：设了 clip-path 会把阴影/边框一起裁掉
    assert "clipPath" not in js and "clip-path" not in js, \
        "aurora.js 又自己裁轮廓了——轮廓应交给 border-radius + corner-shape"


def test_gallery_geometry_module_is_gone():
    """几何模块随描边一起退役：文件、加载标签、全局名都不得残留。"""
    assert not (FRONTEND / "js" / "gallery-shape.js").exists(), "描边几何模块应已删除"
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert "gallery-shape.js" not in html, "index.html 仍在加载已删除的几何模块"
    for rel in ("js/run.js", "app.js"):
        src = (FRONTEND / rel).read_text(encoding="utf-8")
        assert "MaaRMGalleryShape" not in src, f"{rel} 仍在调用已删除的几何模块"
