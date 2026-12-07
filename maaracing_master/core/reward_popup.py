#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""奖励弹窗读取框架（平台件）：弹窗在位判据 + 卡片几何脚手架，零业务语义。

**为什么住 core**：游戏所有值得记录的物品都按同一个「奖励」弹窗模板发放（用户定案，
2026-11-29）——这是全游戏级 UI 模式而非某个模块私有，弹窗的识别与几何解析只有这一份。
**本模块只给几何，不认物品**：`find_title` 回答「奖励弹窗在不在、标题在哪」，
`read_cards` 回答「画面里有几张卡、每张卡的计数带在哪」。卡片里是什么物品、数量
语义（×N 解析）、值不值得记——全是领域知识，留在未来各消费者自己的层里。
**现状：生产未接线**。弹窗清场实际走节点与业务回执，没有调用本模块；唯一的消费者是
`tests/test_core_reward_popup.py` 的三张真机金样，它们锁住标题阈值与卡片几何——版式
漂移时只有这三条会红。物品识别未来在 `RewardCard` 载荷上搭建。

**识别依据**（2026-11-29 三张无损弹窗截图标定，`tests/fixtures/` 金样锁定）：
  - 标题：`common_popup_reward_title.png`（紧字形「奖励」），搜索区取**中心带**
    （竖向 0~0.58H、全宽）——标题纵向位置随弹窗版式漂移（实测 y≈0.05 与 y≈0.28
    两档），收窄到某次的框会漏检。
  - 卡片：卡底**白色标签条**（纯白实心条，123×34 级）是每张完整卡唯一稳定的
    亮部特征——卡描边是灰描边（~140 灰度，亮度法不可分），物品图随物品千变万化。
    卡矩形从标签条几何推导（条宽=卡宽，条顶上方 4.1×条高=卡顶），计数带 =
    条顶以上 30% 图区高（×N 文本实测恒在此带内）。**截断行卡片（无标签条，
    如多行分页的末行）不识别**——脚手架边界，出现需要的消费者时再补。

用法：
    title = reward_popup.find_title(frame_rgb)
    if title is not None:
        cards = reward_popup.read_cards(frame_rgb, title)
        logger.log(f"奖励弹窗出现 {len(cards)} 张卡")
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from maaracing_master.core.template_match import load_template, match_template_cs

__all__ = [
    "RewardCard",
    "find_title",
    "read_cards",
    "TITLE_TEMPLATE",
    "TITLE_SEARCH_BAND",
    "TITLE_THRESHOLD",
]

# 标题识别：模板与搜索区（中心带）。模板住 core/resources/image/（全局模板），
# 与启动链规格节点 startup.spec.reward_title 同一份真源——模块侧控制环走不了图引用，
# 只能直接按文件名取同一张图，改模板名时两处一起改。
TITLE_TEMPLATE = "common_popup_reward_title.png"
TITLE_SEARCH_BAND = (0.0, 0.0, 1.0, 0.58)  # [x0,y0,x1,y1] 归一化中心带（竖向上半）
TITLE_THRESHOLD = 0.85

# 卡片几何：白色标签条锚定。标定依据见模块 docstring，金样测试锁行为
# （tests/test_core_reward_popup.py），调参须同步回填三张金样。
STRIP_WHITE_MIN = 240         # 标签条纯白阈值（实心 255，留抗锯齿余量）
STRIP_AREA_NORM = (0.0015, 0.012)   # 条面积占帧比（×N 文本/底部提示字都在下限之下）
STRIP_ASPECT = (2.0, 5.5)     # 条宽高比（实测 3.6）
STRIP_FILL_MIN = 0.7          # 轮廓面积/外接框（实心度，防形状乱撞）
CARD_TOP_K = 4.1              # 卡顶 = 条顶 - 4.1×条高（实测 4.1~4.2）
CARD_PAD_PX = 2               # 卡左右/下外扩（描边 + 抗锯齿）
COUNT_BAND_K = 0.30           # 计数带 = 条顶以上 0.30×图区高

Box = tuple[int, int, int, int]  # (x1, y1, x2, y2) 像素


@dataclass(frozen=True)
class RewardCard:
    """一张奖励卡的几何载荷：卡矩形 + 计数带裁切。

    rect 是含描边的整卡像素框；count_crop 是「×N 文本所在带」的图像裁切
    （RGB ndarray）——数量识别未来在此裁切上做，本框架不解析其内容。
    """

    rect: Box
    count_crop: np.ndarray


def find_title(frame_rgb: np.ndarray, *,
               threshold: float = TITLE_THRESHOLD) -> Box | None:
    """奖励弹窗在位判据：中心带内找「奖励」标题。返回标题框像素矩形，未命中 None。

    阈值与启动链 `startup.spec.reward_title` 规格同口径（0.85）；三张金样实测
    1.000 / 0.970 / 0.966，漂移报警由金样测试承担。
    """
    H, W = frame_rgb.shape[:2]
    if H <= 0 or W <= 0:
        return None
    tpl = load_template(TITLE_TEMPLATE, [_core_image_dir()])
    if tpl is None:
        return None
    x1, y1, x2, y2 = TITLE_SEARCH_BAND
    roi = (int(x1 * W), int(y1 * H), int((x2 - x1) * W), int((y2 - y1) * H))
    box, _score = match_template_cs(frame_rgb, tpl, threshold=threshold, roi=roi)
    return box


def read_cards(frame_rgb: np.ndarray, title_box: Box) -> list[RewardCard]:
    """标题以下找全部完整卡片（按行、列排序）。零命中返回空表。

    判据链：白色标签条轮廓（面积/长宽比/实心度过滤）→ 从条几何推导卡矩形 →
    计数带裁切。搜索区从标题下沿开始——标题框排除了背景里偶发的白色亮块
    （弹窗上半部分的页面内容），是这层过滤的第一道闸。
    """
    H, W = frame_rgb.shape[:2]
    if H <= 0 or W <= 0:
        return []
    y_start = max(0, min(int(title_box[3]), H - 1))
    gray = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2GRAY)
    mask = np.zeros_like(gray)
    mask[y_start:, :] = gray[y_start:, :]
    _, binimg = cv2.threshold(mask, STRIP_WHITE_MIN, 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(binimg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    cards: list[tuple[Box, RewardCard]] = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if y < y_start:  # 外接框与搜索区相交但不从它开始（标题带残留），跳过
            continue
        area_norm = w * h / (W * H)
        if not (STRIP_AREA_NORM[0] <= area_norm <= STRIP_AREA_NORM[1]):
            continue
        if not (STRIP_ASPECT[0] <= w / h <= STRIP_ASPECT[1]):
            continue
        if cv2.contourArea(c) / (w * h) < STRIP_FILL_MIN:
            continue
        cards.append(_card_from_strip(frame_rgb, x, y, w, h))

    cards.sort(key=lambda item: (item[0][1], item[0][0]))
    return [card for _rect, card in cards]


def _card_from_strip(frame_rgb: np.ndarray, sx: int, sy: int,
                     sw: int, sh: int) -> tuple[Box, RewardCard]:
    """从标签条 (sx,sy,sw,sh) 推导卡矩形与计数带（标定比例见常量注释）。"""
    H, W = frame_rgb.shape[:2]
    cx1 = max(0, sx - CARD_PAD_PX)
    cy1 = max(0, sy - int(CARD_TOP_K * sh))
    cx2 = min(W, sx + sw + CARD_PAD_PX)
    cy2 = min(H, sy + sh + CARD_PAD_PX)
    img_h = sy - cy1
    band_y1 = max(cy1, sy - int(COUNT_BAND_K * img_h))
    rect: Box = (cx1, cy1, cx2, cy2)
    card = RewardCard(rect=rect, count_crop=frame_rgb[band_y1:sy, cx1:cx2])
    return rect, card


def _core_image_dir():
    """全局模板目录（template_match 按目录顺序解析，core 真源唯一）。"""
    from pathlib import Path
    return Path(__file__).resolve().parent / "resources" / "image"
