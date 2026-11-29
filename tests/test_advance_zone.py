# -*- coding: utf-8 -*-
"""`MaaRM_Advance` 的 zone 接缝回归锁。

裁剪与框映射已收进引擎件 `RapidOcrEngine.recognize_blocks_in`（语义锁见
`test_core_ocr.py`）；本文件锁的是 advance 对该引擎件的**接缝**——zone 参数
归一后原样下传、引擎不可用的告警降级、块仍按 zone 边界筛选后才点击。
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import numpy as np

from maaracing_master.core import advance
from maaracing_master.core.ocr import OcrBlock

W, H = 1280, 720


class _FakeEngine:
    def __init__(self, blocks) -> None:
        self.blocks = blocks
        self.seen = []

    def recognize_blocks_in(self, img, zone, *, min_score=0.5):
        self.seen.append((zone, min_score))
        return self.blocks


def _argv(param: dict | None = None):
    a = MagicMock()
    a.image = np.zeros((H, W, 3), dtype=np.uint8)   # 注入帧为 BGR
    a.custom_recognition_param = json.dumps(param or {})
    a.node_name = "advance"
    return a


def _graph():
    g = MagicMock()
    g.frame = MagicMock(return_value=None)
    g._log = MagicMock()
    g._publish_nav = MagicMock()
    return g


def _recognizer(monkeypatch, blocks):
    fake = _FakeEngine(blocks)
    monkeypatch.setattr(advance, "get_det_engine", lambda: fake)
    return fake, advance.AdvanceRecognizer(_graph())


def test_zone_param_is_normalized_and_passed_to_engine(monkeypatch) -> None:
    """zone 写反时归一后下传引擎；命中框按整帧口径交给框架（offset 已由引擎算入）。"""
    fake, rec = _recognizer(monkeypatch, [OcrBlock("继续", (0.2, 0.6, 0.4, 0.7))])

    res = rec.analyze(None, _argv({"zone": [1.0, 1.0, 0.0, 0.0]}))

    assert fake.seen == [((0.0, 0.0, 1.0, 1.0), 0.5)]
    assert res.box is not None
    bx, by, bw, bh = res.box
    assert abs(bx - 0.2 * W) < 1
    assert abs(by - 0.6 * H) < 1
    assert abs(bw - 0.2 * W) < 1
    assert abs(bh - 0.1 * H) < 1
    assert res.detail["word"] == "继续"


def test_default_zone_is_lower_half(monkeypatch) -> None:
    """缺省 zone = 下半屏（顶部 HUD 不进检测区）。"""
    fake, rec = _recognizer(monkeypatch, [])
    rec.analyze(None, _argv())
    assert fake.seen == [((0.0, 0.45, 1.0, 1.0), 0.5)]


def test_block_outside_zone_is_not_clicked(monkeypatch) -> None:
    """块在 zone 边界外（如顶部 HUD 的「领取」）不得成为候选。"""
    _, rec = _recognizer(monkeypatch, [OcrBlock("领取", (0.75, 0.10, 0.80, 0.14))])

    res = rec.analyze(None, _argv())

    assert res.box is None
    assert res.detail["blocks"] == 1


def test_engine_unavailable_degrades_with_edge_warning(monkeypatch) -> None:
    """引擎不可用按 ocr_unavailable 降级，且告警按边沿只记一次。"""
    fake, rec = _recognizer(monkeypatch, None)
    g = rec._graph

    first = rec.analyze(None, _argv())
    second = rec.analyze(None, _argv())

    assert fake.seen == [((0.0, 0.45, 1.0, 1.0), 0.5)] * 2
    assert first.box is None and first.detail == {"error": "ocr_unavailable"}
    assert second.box is None
    warns = [c for c in g._log.call_args_list if c.args[1] == "WARNING"]
    assert len(warns) == 1, "引擎不可用告警必须按边沿去重"
