# -*- coding: utf-8 -*-
"""崩溃层退路（`core.hall_return`）：退出类原语循环的边界与安全性。

它只在大厅锚点判不出来之后才进入，所以测试锁的是三件事：到了大厅立刻收手、
有可点的退出控件才点、点和判都有上限（不能在没有出口的页面上无限点）。
"""
from __future__ import annotations

from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from maaracing_master.core import hall_return as hr
from maaracing_master.core import template_match as tm

W, H = 1280, 720
ANCHOR = "module.hall.anchor"


def _checker() -> np.ndarray:
    """带纹理的小模板；纯色块方差为零，NCC 在平坦区域会给出无意义的高分。"""
    tile = np.zeros((10, 20, 3), np.uint8)
    for r in range(2):
        for c in range(4):
            tile[r * 5:(r + 1) * 5, c * 5:(c + 1) * 5] = (
                (255, 40, 40) if (r + c) % 2 == 0 else (30, 30, 200))
    return tile


@pytest.fixture()
def tpl_dir(tmp_path, monkeypatch):
    """有纹理的返回箭头替代图；缓存按模板名存，跨用例必须清空。"""
    cv2.imwrite(str(tmp_path / "common_back.png"), cv2.cvtColor(_checker(), cv2.COLOR_RGB2BGR))
    monkeypatch.setattr(tm, "_cache", {})
    return tmp_path


def _frame_with_back(tpl_dir) -> np.ndarray:
    """黑帧，左上角贴一块与模板相同的图案（落在返回箭头 ROI 内）。

    `NavGraph.frame()` 直通采集缓存，通道序是 **RGB**（与模板同语义），这里按同一契约造帧。
    """
    frame = np.zeros((H, W, 3), np.uint8)
    frame[10:20, 30:50] = _checker()
    return frame


class _Graph:
    def __init__(self, tpl_dir, frames, outcomes, running=True, spec=None):
        self.image_dirs = [tpl_dir]
        self._frames = list(frames)
        self._outcomes = list(outcomes)
        self._spec = spec
        self.clicks: list[tuple[float, float]] = []
        self.probes = 0
        self.ctx = SimpleNamespace(lifecycle=SimpleNamespace(running=running))

    def node_spec(self, name):
        return self._spec.get(name) if isinstance(self._spec, dict) else None

    def probe(self, node):
        self.probes += 1
        return self._outcomes.pop(0) if self._outcomes else "miss"

    def frame(self):
        return self._frames.pop(0) if len(self._frames) > 1 else self._frames[0]

    def click(self, cx, cy, box, timeout_s):
        self.clicks.append((cx, cy))
        return True


def test_hall_already_here_returns_immediately(tpl_dir) -> None:
    graph = _Graph(tpl_dir, [np.zeros((H, W, 3), np.uint8)], ["hit"])
    assert hr.return_to_hall(graph, ANCHOR) is True
    assert graph.clicks == [] and graph.probes == 1


def test_clicks_back_arrow_then_reports_hall(tpl_dir) -> None:
    graph = _Graph(tpl_dir, [_frame_with_back(tpl_dir)], ["miss", "hit"], spec=_specs())
    assert hr.return_to_hall(graph, ANCHOR) is True
    assert len(graph.clicks) == 1
    cx, cy = graph.clicks[0]
    assert cx == pytest.approx(40 / W, abs=1e-3) and cy == pytest.approx(15 / H, abs=1e-3)


def test_no_exit_control_is_bounded(tpl_dir) -> None:
    """一个退出控件都没有时必须空转有界，不能无限点。"""
    blank = np.zeros((H, W, 3), np.uint8)   # 通道序无关：全黑帧
    graph = _Graph(tpl_dir, [blank], ["miss"] * 10)
    assert hr.return_to_hall(graph, ANCHOR, max_rounds=3, deadline_s=30.0) is False
    assert graph.clicks == []
    assert graph.probes == 4  # 3 轮各判一次 + 末尾复核一次


def test_stop_signal_aborts_without_clicking(tpl_dir) -> None:
    graph = _Graph(tpl_dir, [_frame_with_back(tpl_dir)], ["miss", "hit"], running=False)
    assert hr.return_to_hall(graph, ANCHOR) is False
    assert graph.clicks == []


def test_not_ready_waits_without_clicking(tpl_dir) -> None:
    """NOT_READY 表示这次查不成：不点退出控件，下一拍仍按原行为处理。"""
    graph = _Graph(tpl_dir, [_frame_with_back(tpl_dir)],
                   ["not_ready", "miss", "hit"], spec=_specs())
    assert hr.return_to_hall(graph, ANCHOR, sleep=lambda _s: None) is True
    assert graph.probes == 3
    assert len(graph.clicks) == 1


def test_never_ready_is_bounded(tpl_dir) -> None:
    """一直查不成也有界收束：不点击、不无限等。"""
    graph = _Graph(tpl_dir, [_frame_with_back(tpl_dir)], ["not_ready"] * 10)
    assert hr.return_to_hall(graph, ANCHOR, max_rounds=3, deadline_s=30.0,
                             sleep=lambda _s: None) is False
    assert graph.clicks == []

# ---------------------------------------------------------------------------
# 关闭叉规格的单一真源（2026-11-30：三份手抄常量合一）
# ---------------------------------------------------------------------------

CLOSE_NODE = dict(hr.SPEC_NODES)["关闭叉"]
BACK_NODE = dict(hr.SPEC_NODES)["返回"]
HOME_NODE = dict(hr.SPEC_NODES)["主页"]


def _spec(template="common_back.png", *, rect=(0.70, 0.02, 0.99, 0.42),
          threshold=0.9, param_as_json=False):
    """构造规格节点的回读形态（与框架 get_node_data 的形状一致）。"""
    import json
    param = {"mode": "template", "rect": list(rect),
             "templates": [template], "threshold": threshold}
    inner = json.dumps(param) if param_as_json else param
    return {"recognition": {"type": "Custom", "param": {
        "custom_recognition": "MaaRM_Template", "custom_recognition_param": inner}}}


def _specs() -> dict:
    """三份规格：关闭叉用右上模板，返回与主页各一份（与真源同形）。"""
    return {
        CLOSE_NODE: _spec("common_back.png", rect=(0.70, 0.02, 0.99, 0.42)),
        BACK_NODE: _spec("common_back.png", rect=(0.0, 0.0, 0.14, 0.10), threshold=0.85),
        HOME_NODE: _spec("common_back.png", rect=(0.01, 0.0, 0.15, 0.10), threshold=0.85),
    }


def test_close_x_spec_is_read_from_the_node(tpl_dir) -> None:
    """关闭叉规格来自节点（startup.spec.close_x），本模块不再自己抄一份。

    画面右上角贴一块与模板相同的图案 → 应该点它；同一画面不给节点规格时这一道跳过。
    """
    frame = np.zeros((H, W, 3), np.uint8)
    frame[20:30, 1100:1120] = _checker()

    graph = _Graph(tpl_dir, [frame], ["miss"], spec=_specs())
    assert hr.return_to_hall(graph, ANCHOR, max_rounds=1) is False
    assert graph.clicks, "给了规格就该点中右上角的关闭叉"

    blind = _Graph(tpl_dir, [frame], ["miss"], spec=None)
    assert hr.return_to_hall(blind, ANCHOR, max_rounds=1) is False
    assert blind.clicks == [], "没有规格时不得凭空造一个默认值去点"


def test_exit_specs_are_back_then_home(tpl_dir) -> None:
    """返回排在主页前：能一级一级退就不直接跳大厅（中途跳主页等于放弃当前页面）。"""
    assert [label for label, _ in hr.SPEC_NODES] == ["关闭叉", "返回", "主页"]

    # 只给主页规格时同样能退（主页是终局出口，不是禁用项）
    only_home = {HOME_NODE: _spec("common_back.png", rect=(0.0, 0.0, 0.14, 0.10),
                                  threshold=0.85)}
    graph = _Graph(tpl_dir, [_frame_with_back(tpl_dir)], ["miss", "hit"], spec=only_home)
    assert hr.return_to_hall(graph, ANCHOR) is True
    assert len(graph.clicks) == 1


def test_close_x_spec_accepts_json_string_param(tpl_dir) -> None:
    """框架回读的 custom_recognition_param 可能是 JSON 串，两种形态都要能解析。"""
    spec = hr._node_spec(_Graph(tpl_dir, [None], [], spec={
        CLOSE_NODE: _spec(param_as_json=True)}), CLOSE_NODE)
    assert spec is not None
    assert spec["templates"] == ["common_back.png"]
    assert spec["threshold"] == 0.9
    assert spec["rect"] == (0.70, 0.02, 0.99, 0.42)


def test_close_x_spec_missing_node_degrades(tpl_dir) -> None:
    """节点缺失 / 形态不对时返回 None，调用方跳过这一道。"""
    assert hr._node_spec(_Graph(tpl_dir, [None], [], spec={}), CLOSE_NODE) is None
    assert hr._node_spec(_Graph(tpl_dir, [None], [], spec={
        CLOSE_NODE: {"recognition": {"type": "Or", "param": {}}}}), CLOSE_NODE) is None
