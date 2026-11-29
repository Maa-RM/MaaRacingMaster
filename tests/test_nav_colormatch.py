# -*- coding: utf-8 -*-
"""`MaaRM_ColorMatch` 颜色取块桥：取块语义、阈值过滤与降级。

看护三件事：取块内核（连通取最大 / 总数取全域框、多区间并集）不被悄悄改掉；
count 命中下限的过滤在桥内生效（低于阈值 = 未命中而不是报错）；缺 lower/upper
这类「无识别依据」的节点参数按失败降级并留日志。
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import numpy as np
import pytest

try:
    from maaracing_master.core import nav_graph as ng

    _RUNTIME_OK, _RUNTIME_ERR = True, ""
except Exception as exc:  # noqa: BLE001
    _RUNTIME_OK, _RUNTIME_ERR = False, str(exc)

pytestmark = pytest.mark.skipif(
    not _RUNTIME_OK, reason=f"需要完整运行时依赖（maa/cv2）：{_RUNTIME_ERR}"
)

W, H = 1280, 720
WHITE_LO, WHITE_HI = [[0, 0, 185]], [[179, 70, 255]]


def _frame(blocks=()):
    """合成 BGR 帧：blocks = [(x, y, w, h, bgr)]。"""
    img = np.zeros((H, W, 3), dtype=np.uint8)
    for x, y, w, h, bgr in blocks:
        img[y:y + h, x:x + w] = bgr
    return img


# ---------------- color_match_block（取块内核纯函数） ----------------


def test_connected_picks_largest_block():
    img = _frame([(10, 10, 30, 30, (255, 255, 255)), (100, 50, 60, 20, (255, 255, 255))])
    res = ng.color_match_block(img, (0, 0, W, H), WHITE_LO, WHITE_HI, connected=True)
    assert res is not None
    box, count = res
    assert count == 60 * 20
    assert box == (100, 50, 60, 20)


def test_unconnected_counts_total_with_spanning_box():
    img = _frame([(10, 10, 30, 30, (255, 255, 255)), (100, 50, 60, 20, (255, 255, 255))])
    res = ng.color_match_block(img, (0, 0, W, H), WHITE_LO, WHITE_HI, connected=False)
    assert res is not None
    box, count = res
    assert count == 30 * 30 + 60 * 20
    assert box == (10, 10, 150, 60)


def test_multi_ranges_union():
    # 纯红 BGR(0,0,255) → HSV(0,255,255)；纯绿 BGR(0,255,0) → HSV(60,255,255)
    img = _frame([(10, 10, 20, 20, (0, 0, 255)), (100, 50, 20, 20, (0, 255, 0))])
    lo, hi = [[0, 200, 200], [58, 200, 200]], [[3, 255, 255], [62, 255, 255]]
    res = ng.color_match_block(img, (0, 0, W, H), lo, hi, connected=False)
    assert res is not None and res[1] == 800


def test_no_hit_returns_none():
    img = _frame()
    assert ng.color_match_block(img, (0, 0, W, H), WHITE_LO, WHITE_HI) is None


def test_roi_clipped_to_frame():
    img = _frame([(1200, 700, 200, 100, (255, 255, 255))])
    res = ng.color_match_block(img, (1200, 700, 400, 300), WHITE_LO, WHITE_HI,
                               connected=False)
    assert res is not None
    box, count = res
    assert box == (1200, 700, 80, 20)
    assert count == 80 * 20


# ---------------- ColorMatchRecognizer（桥：阈值过滤与降级） ----------------


def _argv(param, image=None):
    a = MagicMock()
    a.image = image                      # None = 注入帧缺席，走 graph.frame() 回退
    a.custom_recognition_param = json.dumps(param)
    a.node_name = "motorcade.点收取.基础"
    return a


def _recognizer():
    g = MagicMock()
    g.frame = MagicMock(return_value=None)
    return g, ng.ColorMatchRecognizer(g)


def test_recognizer_hit_returns_pixel_box():
    img = _frame([(200, 300, 40, 30, (255, 255, 255))])
    g, rec = _recognizer()
    res = rec.analyze(None, _argv({
        "rect": [0.1, 0.3, 0.4, 0.6],
        "lower": WHITE_LO, "upper": WHITE_HI, "count": 100,
    }, image=img))
    assert res.box == (200, 300, 40, 30)
    assert res.detail["count"] == 1200


def test_recognizer_miss_below_threshold():
    img = _frame([(200, 300, 40, 30, (255, 255, 255))])
    g, rec = _recognizer()
    res = rec.analyze(None, _argv({
        "rect": [0.1, 0.3, 0.4, 0.6],
        "lower": WHITE_LO, "upper": WHITE_HI, "count": 5000,
    }, image=img))
    assert res.box is None


def test_recognizer_missing_ranges_is_failure():
    g, rec = _recognizer()
    res = rec.analyze(None, _argv({"rect": [0.1, 0.3, 0.4, 0.6]}, image=_frame()))
    assert res.box is None
    assert res.detail.get("error") == "无识别依据"
    g._log.assert_called()   # 无依据必须留日志，不许静默


def test_recognizer_falls_back_to_graph_frame():
    g, rec = _recognizer()
    g.frame = MagicMock(return_value=_frame([(200, 300, 40, 30, (255, 255, 255))]))
    res = rec.analyze(None, _argv({
        "rect": [0.1, 0.3, 0.4, 0.6],
        "lower": WHITE_LO, "upper": WHITE_HI, "count": 100,
    }, image=None))
    assert res.box == (200, 300, 40, 30)
    g.frame.assert_called_once()
