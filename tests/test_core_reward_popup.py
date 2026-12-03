# -*- coding: utf-8 -*-
"""奖励弹窗框架金样测试：三张无损弹窗截图锁住标题检测与卡片几何。

三样覆盖两种标题档位（y≈0.28 与 y≈0.05，中心带搜索的依据）与三种卡片版式
（单行 5 卡 / 单行 4 卡 / 多行网格 10 完整卡）。锁定的是**几何契约**：
标题命中位置、卡数、卡矩形与计数带尺寸——不是「正确的识别」这种软说法。
物品识别（卡里是什么、×N 是多少）不在本框架职责内，无测试亦无实现。
"""
from __future__ import annotations

import pathlib

import numpy as np
import pytest

from maaracing_master.core import reward_popup as rp

REPO = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures"

# {金样: (标题框期望 x1,y1,x2,y2, 卡数, 首卡矩形期望, 行数)}
GOLDEN = {
    "claim_popup_0609.png": ((596, 191, 685, 237), 5, (301, 256, 428, 431), 1),
    "reward_popup_1128_4card.png": ((595, 190, 684, 236), 4, (369, 255, 496, 430), 1),
    "reward_popup_1128_grid.png": ((595, 33, 684, 79), 10, (300, 98, 427, 273), 2),
}
TOL = 6  # 像素容差（模板多尺度取整 + 抗锯齿边）


def _frame(name: str) -> np.ndarray:
    import cv2
    img = cv2.imread(str(FIXTURES / name))
    assert img is not None, f"金样缺失（正式资产应随仓库入库）：{name}"
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


@pytest.mark.parametrize("name", list(GOLDEN))
def test_find_title_hits_center_band(name):
    expected, _, _, _ = GOLDEN[name]
    frame = _frame(name)

    box = rp.find_title(frame)

    assert box is not None, f"{name}: 标题未命中（中心带搜索失效）"
    for got, want in zip(box, expected, strict=True):
        assert abs(got - want) <= TOL, f"{name}: 标题框漂移 {box} vs {expected}"


def test_find_title_degrades_without_template(monkeypatch):
    monkeypatch.setattr(rp, "load_template", lambda name, dirs: None)
    assert rp.find_title(np.zeros((720, 1280, 3), dtype=np.uint8)) is None


@pytest.mark.parametrize("name", list(GOLDEN))
def test_read_cards_counts_and_geometry(name):
    _, count, first_rect, rows = GOLDEN[name]
    frame = _frame(name)
    title = rp.find_title(frame)
    assert title is not None

    cards = rp.read_cards(frame, title)

    assert len(cards) == count, f"{name}: 卡数 {len(cards)} != {count}"
    # 行结构：按行序排列，行数与金样版式一致
    row_tops = sorted({c.rect[1] for c in cards})
    assert len(row_tops) == rows
    # 首卡（行序 + 列序的最左上角）矩形锁定
    first = cards[0].rect
    for got, want in zip(first, first_rect, strict=True):
        assert abs(got - want) <= TOL, f"{name}: 首卡矩形漂移 {first} vs {first_rect}"
    for c in cards:
        _assert_count_band_shape(c)


def _assert_count_band_shape(card: rp.RewardCard) -> None:
    """计数带必须落在卡内、条顶之上：高 ≤ 0.30×图区高（+1 取整余量），宽 = 卡宽。"""
    x1, y1, x2, y2 = card.rect
    strip_top = y2 - rp.CARD_PAD_PX          # 卡底 = 条底 + PAD
    img_h = strip_top - y1
    assert card.count_crop.size > 0, "计数带为空"
    assert card.count_crop.shape[0] <= int(rp.COUNT_BAND_K * img_h) + 1
    assert card.count_crop.shape[1] == x2 - x1
    # 计数带里应有亮部（×N 白字）——带整体漂到无字区会在此变红
    assert int(card.count_crop.max()) > 180, "计数带内无亮部（×N 文本漂出）"


def test_read_cards_sorted_row_then_column():
    frame = _frame("reward_popup_1128_grid.png")
    title = rp.find_title(frame)
    cards = rp.read_cards(frame, title)
    keys = [(c.rect[1], c.rect[0]) for c in cards]
    assert keys == sorted(keys), "卡片必须按行序 + 列序排列"


def test_read_cards_empty_below_title():
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    cards = rp.read_cards(frame, (596, 191, 685, 237))
    assert cards == []
