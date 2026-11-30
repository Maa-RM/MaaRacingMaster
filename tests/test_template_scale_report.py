# -*- coding: utf-8 -*-
"""命中尺度的可见性：非 1:1 命中要说一次，1:1 命中保持安静。

多尺度是给「模板没按 720p 1:1 裁」兜底的止痛药；看不见命中在哪一档，就分不清
「识别不到」是 ROI 错了、模板裁错了还是真需要尺度容忍。这些用例锁住出口本身。
"""
from __future__ import annotations

import cv2
import numpy as np
import pytest

from maaracing_master.core import template_match as tm

TPL = "probe_scale_tpl.png"


def _texture(w: int, h: int) -> np.ndarray:
    """带纹理的小块：纯色块方差为零，NCC 在平坦区域会给出无意义的高分。"""
    tile = np.zeros((h, w, 3), np.uint8)
    for r in range(h // 5):
        for c in range(w // 5):
            tile[r * 5:(r + 1) * 5, c * 5:(c + 1) * 5] = (
                (255, 40, 40) if (r + c) % 2 == 0 else (30, 30, 200))
    return tile


@pytest.fixture()
def tpl_dir(tmp_path, monkeypatch):
    tile = _texture(20, 10)
    cv2.imwrite(str(tmp_path / TPL), cv2.cvtColor(tile, cv2.COLOR_RGB2BGR))
    monkeypatch.setattr(tm, "_cache", {})
    monkeypatch.setattr(tm, "_SCALE_NOTED", set())
    return tmp_path, tile


def _frame_with(tile: np.ndarray, scale: float, at=(400, 300)) -> np.ndarray:
    frame = np.zeros((720, 1280, 3), np.uint8)
    h, w = tile.shape[:2]
    fitted = cv2.resize(tile, (int(w * scale), int(h * scale)))
    y, x = at[1], at[0]
    frame[y:y + fitted.shape[0], x:x + fitted.shape[1]] = fitted
    return frame


def test_reports_scale_one_for_a_one_to_one_template(tpl_dir):
    """1:1 命中：尺度出口报 1.0，不产生告警。"""
    path, tile = tpl_dir
    out: list[float] = []
    tpl = tm.load_template(TPL, [path])
    box, _score = tm.match_template_cs(_frame_with(tile, 1.0), tpl,
                                       colorspace="rgb", threshold=0.9, scale_out=out)
    assert box is not None and out == [1.0]


def test_reports_the_scale_that_actually_won(tpl_dir):
    """模板被缩到 0.9 贴进画面：胜出尺度应是 0.9（不是 1.0）。"""
    path, tile = tpl_dir
    out: list[float] = []
    tpl = tm.load_template(TPL, [path])
    box, _score = tm.match_template_cs(_frame_with(tile, 0.9), tpl,
                                       colorspace="rgb", threshold=0.9, scale_out=out)
    assert box is not None and out and abs(out[-1] - 0.9) < 1e-6


def test_non_unit_scale_warns_once(tpl_dir, monkeypatch):
    """非 1:1 命中要留一条告警，且同一模板同一档只报一次（常驻图每帧都会命中）。"""
    path, tile = tpl_dir
    logs: list[str] = []
    monkeypatch.setattr(tm.logger, "log", lambda msg, level="INFO": logs.append(msg))
    frame = _frame_with(tile, 0.9)

    tm.find_any_cs(frame, [TPL], [path], threshold=0.9)
    tm.find_any_cs(frame, [TPL], [path], threshold=0.9)
    hits = [m for m in logs if "档命中" in m]
    assert len(hits) == 1, hits


def test_unit_scale_stays_quiet(tpl_dir, monkeypatch):
    """1:1 命中是正常状态，不许刷日志（否则这条告警很快被忽略）。"""
    path, tile = tpl_dir
    logs: list[str] = []
    monkeypatch.setattr(tm.logger, "log", lambda msg, level="INFO": logs.append(msg))
    tm.find_any_cs(_frame_with(tile, 1.0), [TPL], [path], threshold=0.9)
    assert [m for m in logs if "档命中" in m] == []
