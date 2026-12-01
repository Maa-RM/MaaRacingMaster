# -*- coding: utf-8 -*-
"""`MaaRM_Ocr` OCR 定位桥的判定规则与降级语义。

看护三件事：文案匹配规则（归一化包含、表序优先）不被悄悄改掉；识别框语义
（整帧归一化 → MaaFW rect=(x,y,w,h)）不错位；引擎不可用与文案未命中的降级
都按边沿告警，常驻图重试不会把日志刷爆。
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import numpy as np
import pytest

try:
    from maaracing_master.core import nav_graph as ng
    from maaracing_master.core.ocr import OcrBlock

    _RUNTIME_OK, _RUNTIME_ERR = True, ""
except Exception as exc:  # noqa: BLE001
    _RUNTIME_OK, _RUNTIME_ERR = False, str(exc)

pytestmark = pytest.mark.skipif(
    not _RUNTIME_OK, reason=f"需要完整运行时依赖（maa/…）：{_RUNTIME_ERR}"
)

W, H = 1280, 720


# ---------------- pick_expected_block（选择规则纯函数） ----------------


def _blk(text, rect):
    return OcrBlock(text=text, rect=rect)


def test_pick_hits_expected_by_containment():
    hit = ng.pick_expected_block([_blk("经营", (0.25, 0.89, 0.31, 0.96))], ["经营"])
    assert hit is not None and hit.text == "经营"


def test_pick_normalizes_spaces_and_punctuation():
    # OCR 会在汉字间插空格/带标点，比对前必须归一
    hit = ng.pick_expected_block([_blk("经 营", (0.2, 0.8, 0.4, 0.9))], ["经营"])
    assert hit is not None


def test_pick_expected_order_beats_area():
    small = _blk("经营", (0.25, 0.89, 0.31, 0.96))
    big = _blk("车轮商城铺", (0.1, 0.5, 0.9, 0.6))
    # 首序词只在小块里：表序优先于面积（大块 9 倍面积也只排次序）
    hit = ng.pick_expected_block([big, small], ["经营", "车轮"])
    assert hit is not None and hit.rect == small.rect


def test_pick_same_rank_prefers_bigger_block():
    small = _blk("经营", (0.25, 0.89, 0.31, 0.96))
    big = _blk("车轮经营铺", (0.1, 0.5, 0.9, 0.6))
    hit = ng.pick_expected_block([big, small], ["经营"])
    # 两块同含「经营」（同序）→ 取大块
    assert hit is not None and hit.rect == big.rect


def test_pick_no_match_and_empty_expected():
    assert ng.pick_expected_block([_blk("商城", (0.1, 0.9, 0.2, 0.95))], ["经营"]) is None
    assert ng.pick_expected_block([_blk("经营", (0.1, 0.9, 0.2, 0.95))], []) is None
    assert ng.pick_expected_block([_blk("   ", (0.1, 0.9, 0.2, 0.95))], ["经营"]) is None


def test_pick_abstains_on_conflicting_texts_when_asked():
    """高风险按钮：同序两块不同文案时弃权，而不是按面积押大（月卡事故的形态）。"""
    paid = _blk("领取并续费", (0.5, 0.6, 0.9, 0.8))
    free = _blk("领取奖励", (0.52, 0.65, 0.71, 0.76))
    assert ng.pick_expected_block([paid, free], ["领取"], on_tie="abstain") is None
    # 默认策略保持现状：取大块
    hit = ng.pick_expected_block([paid, free], ["领取"])
    assert hit is not None and hit.rect == paid.rect


def test_pick_abstain_still_hits_single_and_duplicate_blocks():
    """abstain 只否决「不同文案并列」：单块照旧命中，同一元素的重复检测也照旧。"""
    small = _blk("领取奖励", (0.52, 0.65, 0.71, 0.76))
    assert ng.pick_expected_block([small], ["领取"], on_tie="abstain") is small
    big = _blk("领取奖励", (0.5, 0.6, 0.9, 0.8))
    hit = ng.pick_expected_block([small, big], ["领取"], on_tie="abstain")
    assert hit is not None and hit.rect == big.rect


def test_pick_rejects_unknown_on_tie():
    with pytest.raises(ValueError):
        ng.pick_expected_block([_blk("经营", (0.1, 0.9, 0.2, 0.95))], ["经营"],
                               on_tie="bigest")


# ---------------- OcrRecognizer（桥降级语义） ----------------


class _FakeEngine:
    def __init__(self, blocks) -> None:
        self.blocks = blocks
        self.seen = []

    def recognize_blocks_in(self, img, zone, *, min_score=0.5):
        self.seen.append((zone, min_score))
        return self.blocks


def _argv(param, image=None):
    a = MagicMock()
    a.image = np.zeros((H, W, 3), dtype=np.uint8) if image is None else image
    a.custom_recognition_param = json.dumps(param)
    a.node_name = "motorcade.点经营"
    return a


def _recognizer(monkeypatch, blocks):
    fake = _FakeEngine(blocks)
    monkeypatch.setattr(ng, "get_det_engine", lambda: fake)
    g = MagicMock()
    g.frame = MagicMock(return_value=None)
    rec = ng.OcrRecognizer(g)
    return fake, rec


def test_analyze_missing_expected_is_config_error(monkeypatch) -> None:
    _, rec = _recognizer(monkeypatch, [])
    res = rec.analyze(None, _argv({"roi": [0.2, 0.8, 0.4, 1.0]}))
    assert res.box is None and res.detail == {"error": "无识别依据"}
    levels = [c.args[1] for c in rec._graph._log.call_args_list]
    assert "ERROR" in levels


def test_analyze_hit_returns_fw_rect_and_updates_last_frame(monkeypatch) -> None:
    frame = np.zeros((H, W, 3), dtype=np.uint8)
    _, rec = _recognizer(monkeypatch, [OcrBlock("经营", (0.25, 0.89, 0.31, 0.96))])

    res = rec.analyze(None, _argv({"expected": ["经营"],
                                   "roi": [0.245, 0.885, 0.315, 0.965]}, image=frame))

    assert res.box is not None
    bx, by, bw, bh = res.box
    assert abs(bx - 0.25 * W) < 1 and abs(by - 0.89 * H) < 1
    assert abs(bw - 0.06 * W) < 1 and abs(bh - 0.07 * H) < 1
    assert res.detail["text"] == "经营" and res.detail["expected"] == "经营"
    assert rec._graph._last_frame is frame
    rec._graph._publish_nav.assert_called_once()
    kw = rec._graph._publish_nav.call_args.kwargs
    assert kw["phase"] == "hit" and kw["template"] == "ocr:经营"


def test_analyze_passes_clamped_roi_to_engine(monkeypatch) -> None:
    fake, rec = _recognizer(monkeypatch, [])
    rec.analyze(None, _argv({"expected": ["经营"], "roi": [0.9, 0.9, 0.2, 1.0]}))
    assert fake.seen == [((0.2, 0.9, 0.9, 1.0), 0.5)]


def test_analyze_miss_is_edge_logged(monkeypatch) -> None:
    _, rec = _recognizer(monkeypatch, [_blk2 := OcrBlock("商城", (0.1, 0.9, 0.2, 0.95))])
    param = {"expected": ["经营"], "roi": [0.0, 0.8, 1.0, 1.0]}

    first = rec.analyze(None, _argv(param))
    second = rec.analyze(None, _argv(param))

    assert first.box is None and first.detail == {"blocks": 1}
    assert second.box is None
    misses = [c for c in rec._graph._log.call_args_list
              if "OCR 定位未命中" in c.args[0]]
    assert len(misses) == 1, "未命中日志必须按边沿去重"


def test_analyze_engine_unavailable_degrades_with_edge_warning(monkeypatch) -> None:
    _, rec = _recognizer(monkeypatch, None)
    param = {"expected": ["经营"]}

    first = rec.analyze(None, _argv(param))
    second = rec.analyze(None, _argv(param))

    assert first.detail == {"error": "ocr_unavailable"}
    assert second.detail == {"error": "ocr_unavailable"}
    warns = [c for c in rec._graph._log.call_args_list if c.args[1] == "WARNING"]
    assert len(warns) == 1, "引擎不可用告警必须按边沿去重"


def test_analyze_abstain_skips_conflicting_blocks(monkeypatch) -> None:
    """`on_tie: abstain` 进节点就生效：并列的「领取并续费」不再被点。"""
    paid = OcrBlock("领取并续费", (0.5, 0.6, 0.9, 0.8))
    free = OcrBlock("领取奖励", (0.52, 0.65, 0.71, 0.76))
    _, rec = _recognizer(monkeypatch, [paid, free])
    base = {"expected": ["领取"], "roi": [0.5, 0.59, 0.92, 0.82]}

    assert rec.analyze(None, _argv({**base, "on_tie": "abstain"})).box is None
    # 不写 on_tie 时仍按默认取大块——现状不被这次改动改变
    assert rec.analyze(None, _argv(base)).box is not None


def test_analyze_rejects_unknown_on_tie_without_clicking(monkeypatch) -> None:
    """并列策略写错字是配置错误：按弃权处理并按边沿报一次，绝不退化成默认值。"""
    _, rec = _recognizer(monkeypatch, [OcrBlock("经营", (0.25, 0.89, 0.31, 0.96))])
    param = {"expected": ["经营"], "on_tie": "bigest"}

    first = rec.analyze(None, _argv(param))
    second = rec.analyze(None, _argv(param))

    assert first.box is None and first.detail == {"error": "on_tie 非法"}
    assert second.box is None
    errs = [c for c in rec._graph._log.call_args_list if c.args[1] == "ERROR"]
    assert len(errs) == 1, "配置错误日志按边沿去重"
    rec._graph._publish_nav.assert_not_called()
