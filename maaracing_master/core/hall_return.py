#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""崩溃层退路：退出类原语循环，直到大厅锚点命中（有界）。

三层失败设计里的第三层：

* 正常层——按流程逐步推进，每步等落地确认，失败了重发；
* 异常层——清掉挡住按钮的偶发弹窗（推进型文字兜底 advance），再按页面探针路由；
* 崩溃层——页面已经认不出来，只能往回退，也就是本模块。

**只点退出类控件**（关闭叉 / 返回箭头 / 主页按钮），不跑 advance：它的白名单是
「继续 / 进入 / 领取」，语义是往前推进，在流程中段点它可能点进更深的页面。
退出类控件点完是往回走，方向一致。

大厅判据由调用方传入节点名：大厅锚点是各模块自己的知识，core 不点名业务层
（红线：core 不得引用 `<module>.` 节点）。本模块只提供机制——循环、有界、退出原语。
"""
from __future__ import annotations

import json
import time

from maaracing_master.core.logger import logger
from maaracing_master.core.template_match import find_any_cs

# 退出类控件的识别规格**不在本文件**：它们是启动链里的纯锚点节点（一份规格、只判不点），
# 业务图在 `Or` 子项里按名引用。本模块不参与路由，改成按节点名向框架取回同一份参数
# （`NavGraph.node_spec`），避免手抄常量随图漂移——此前关闭叉就是三份各写一遍，
# 图里 0.9、这里 0.85，同一个叉两处判成不同结果。
#
# 顺序即优先级：关闭叉 → 返回（退一级） → 主页（终局出口）。
# 返回排在主页前是有意的：能一级一级退就不直接跳大厅，中间的弹窗/面板才有机会被
# 正常走掉；主页只在「退不动了」时才用。
SPEC_NODES: tuple[tuple[str, str], ...] = (
    ("关闭叉", "startup.spec.close_x"),
    ("返回", "startup.spec.back"),
    ("主页", "startup.spec.home"),
)
PRIMITIVE_THRESHOLD = 0.85   # 规格节点自己没写阈值时的兜底值
CLICK_TIMEOUT_S = 5.0   # 崩溃层要快：导航超时就换下一个原语，不在此地长等
SETTLE_S = 0.8          # 点完等页面切换
IDLE_POLL_S = 0.6       # 本轮没有可点的原语时，等一拍再重判


def _node_spec(graph, node_name: str) -> dict | None:
    """按节点名取识别规格；取不到返回 None（调用方跳过这一道，不编默认值）。"""
    getter = getattr(graph, "node_spec", None)
    if getter is None:
        return None
    data = getter(node_name)
    if not isinstance(data, dict):
        return None
    param = (data.get("recognition") or {}).get("param") or {}
    raw = param.get("custom_recognition_param")
    if isinstance(raw, str):      # 框架回读可能是 JSON 串，两种形态都吃
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    templates = [t for t in (raw.get("templates") or []) if isinstance(t, str)]
    rect = raw.get("rect")
    if not templates or not (isinstance(rect, list) and len(rect) == 4):
        return None
    return {
        "templates": templates,
        "rect": tuple(float(v) for v in rect),
        "threshold": float(raw.get("threshold", PRIMITIVE_THRESHOLD)),
        "colorspace": raw.get("colorspace", "rgb"),
    }


def _targets(graph) -> list[tuple[str, list[str], tuple[float, float, float, float],
                                 float, str]]:
    """本轮要依次尝试的退出原语（名称、模板、ROI、阈值、色彩域），顺序即优先级。"""
    out = []
    for label, node_name in SPEC_NODES:
        spec = _node_spec(graph, node_name)
        if spec is None:
            continue
        out.append((label, spec["templates"], spec["rect"], spec["threshold"],
                    spec["colorspace"]))
    return out


def return_to_hall(graph, hall_anchor: str, *, max_rounds: int = 8,
                   deadline_s: float = 20.0, sleep=time.sleep) -> bool:
    """按序点退出原语，直到大厅锚点命中；返回是否回到了大厅。

    每轮先判大厅（probe 不点击），再找第一个命中的退出控件点它，然后回到轮首
    重新判大厅——页面可能一直在变，不能点完就假定到位。轮数与总时长双上限，
    防止在无法退出的页面上无限点。
    """
    deadline = time.monotonic() + deadline_s
    targets = _targets(graph)
    if not targets:
        # 规格取不到等于「这一层没有手」，屏幕上有返回箭头也退不出去：必须留痕。
        logger.log("[退大厅] 取不到退出控件规格（导航图没装启动链 bundle？），"
                   "本轮不点任何控件", "WARNING")
    for _ in range(max_rounds):
        if time.monotonic() >= deadline:
            break
        lifecycle = getattr(graph.ctx, "lifecycle", None)
        if lifecycle is not None and not lifecycle.running:
            return False
        at_hall = _at_hall(graph, hall_anchor)
        if at_hall is True:
            return True
        if at_hall is None:
            # 框架收摊中（查不成 ≠ 页面不在）：不动作，等一拍重判，不能在此时点击。
            sleep(IDLE_POLL_S)
            continue
        clicked = _click_one_primitive(graph, targets)
        sleep(SETTLE_S if clicked else IDLE_POLL_S)
    return _at_hall(graph, hall_anchor) is True


def _at_hall(graph, hall_anchor: str) -> bool | None:
    """判大厅：True/False；框架收摊中（查不成）返回 None，调用方按「还没到」处理。"""
    outcome = graph.probe(hall_anchor)
    if outcome == "hit":       # ProbeOutcome 是 str Enum，与字面量比较即可
        return True
    return None if outcome == "not_ready" else False


def _click_one_primitive(graph, targets) -> bool:
    """在当前帧里找第一个命中的退出控件并点它；一个都没找到返回 False。"""
    # `NavGraph.frame()` 直通采集器缓存，**已是 RGB**（与模板同语义）。这里曾经再转
    # 一次 BGR→RGB，等于把 R 与 B 通道对调后去匹配——彩色模板分数被压低、灰度模板
    # 亮度也偏。通道契约的真源在采集层，别在消费者身上再猜一次。
    rgb = graph.frame()
    if rgb is None:
        return False
    h, w = rgb.shape[:2]
    for label, names, (x1, y1, x2, y2), threshold, colorspace in targets:
        roi = (int(x1 * w), int(y1 * h), int((x2 - x1) * w), int((y2 - y1) * h))
        box, score, hit = find_any_cs(rgb, list(names), graph.image_dirs,
                                      colorspace=colorspace,
                                      threshold=threshold, roi=roi)
        if box is None:
            continue
        cx = (box[0] + box[2]) / 2.0 / w
        cy = (box[1] + box[3]) / 2.0 / h
        logger.log(f"[退大厅] 点{label}（{hit} {score:.3f}）", "DEBUG")
        graph.click(cx, cy, None, timeout_s=CLICK_TIMEOUT_S)
        return True
    return False
