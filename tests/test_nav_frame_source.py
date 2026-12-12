# -*- coding: utf-8 -*-
"""取景边界：双源帧的色标统一与空帧判据（P1-4）。

识别器有两条取景路径：
  - 框架注入的 `argv.image` —— 契约就是 **BGR**（见 `NavGraph.probe_frame`）；
  - 缺帧时回退 `graph.frame()` → `ctx.capture.screenshot()` —— WGC 中心缓存，**RGB**。

旧写法在回退之后仍无条件 `BGR→RGB`，等于把 RGB 帧当 BGR 转，红蓝互换（概率阈值
锚点只是恰好不受影响，不能依赖）。空帧判据写成 `is None` 也漏掉了上游实际返回的
`(0,0,3)` 空数组——那种帧会一路走到 `shape[:2] == (0,0)`。

本文件锁三件事：边界只做一次色标统一、空帧按尺寸判、三个识别器都走同一个边界。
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
    not _RUNTIME_OK, reason=f"需要完整运行时依赖（maa/…）：{_RUNTIME_ERR}"
)

H, W = 720, 1280


class _Graph:
    """取景图桩：`frame()` 返回 WGC 口径的 RGB 帧（或缺帧），不影响识别器以外的东西。"""

    def __init__(self, frame):
        self._frame = frame
        self.image_dirs: list = []
        self.logged: list[tuple[str, str]] = []

    def frame(self):
        return self._frame

    def _log(self, msg, level="INFO"):
        self.logged.append((level, msg))

    def _publish_nav(self, *args, **kwargs):
        pass


def _argv(param, image):
    a = MagicMock()
    a.image = image
    a.custom_recognition_param = json.dumps(param)
    a.node_name = "probe.取景"
    return a


# ---------- 边界本身 ----------

def test_injected_frame_passes_through_unchanged():
    """注入帧已是 BGR：原样使用，不再转换（否则红蓝互换）。"""
    injected = np.zeros((H, W, 3), dtype=np.uint8)
    injected[:, :] = (30, 20, 10)              # BGR 口径下的一个颜色
    out = ng._frame_bgr(_Graph(None), _argv({}, injected))
    assert out is injected, "注入帧应原样返回，不做拷贝/转换"


def test_fallback_frame_is_converted_from_rgb_once():
    """回退帧是 RGB：必须转成 BGR。未转换时 (255,0,0) 会被读成蓝。"""
    rgb = np.zeros((H, W, 3), dtype=np.uint8)
    rgb[:, :] = (255, 0, 0)                    # RGB 红
    out = ng._frame_bgr(_Graph(rgb), _argv({}, None))
    assert out is not None and out.shape == rgb.shape
    assert tuple(int(v) for v in out[0, 0]) == (0, 0, 255), "回退帧没有从 RGB 转成 BGR"


def test_empty_frame_array_triggers_fallback():
    """上游无帧时给的是 (0,0,3) 空数组，不是 None：空帧必须按尺寸判。"""
    rgb = np.zeros((H, W, 3), dtype=np.uint8)
    rgb[:, :] = (0, 255, 0)                    # RGB 绿
    empty = np.zeros((0, 0, 3), dtype=np.uint8)
    out = ng._frame_bgr(_Graph(rgb), _argv({}, empty))
    assert out is not None, "(0,0,3) 被当成有效帧，没回退"
    assert tuple(int(v) for v in out[0, 0]) == (0, 255, 0), "回退帧色标不对"


@pytest.mark.parametrize("fallback", [None, np.zeros((0, 0, 3), dtype=np.uint8)])
def test_no_usable_frame_returns_none(fallback):
    """注入帧与回退帧都不可用时返回 None，由调用方按「截图失败」处理。"""
    assert ng._frame_bgr(_Graph(fallback), _argv({}, None)) is None
    assert ng._frame_bgr(_Graph(fallback), _argv({}, np.zeros((0, 0, 3), dtype=np.uint8))) is None


# ---------- 三个识别器都从同一个边界取帧 ----------

def test_all_recognizers_take_frames_from_one_boundary(monkeypatch):
    """模板 / OCR / 色块匹配都必须走 `_frame_bgr`：色标只在一个地方决定。"""
    calls: list[object] = []

    def seam(graph, argv):
        calls.append(graph)
        return None

    monkeypatch.setattr(ng, "_frame_bgr", seam)
    graph = _Graph(None)
    cases = [
        (ng.TemplateRecognizer(graph), {"templates": ["btn.png"]}, "MaaRM_Template"),
        (ng.OcrRecognizer(graph), {"expected": ["经营"], "roi": [0.0, 0.8, 1.0, 1.0]}, "MaaRM_Ocr"),
        (ng.ColorMatchRecognizer(graph),
         {"lower": [[0, 0, 0]], "upper": [[255, 255, 255]]}, "MaaRM_ColorMatch"),
    ]
    for rec, param, label in cases:
        res = rec.analyze(None, _argv(param, None))
        assert res.box is None and res.detail == {"error": "截图失败"}, f"{label} 未按缺帧收尾"
    assert len(calls) == 3, f"有一个识别器没走取景边界：{len(calls)}/3"


def test_template_recognizer_reads_rgb_fallback_as_the_same_color(monkeypatch):
    """回退帧的红，识别器里仍应是红（不是蓝）——旧写法在这里把 R/B 换了。"""
    rgb = np.zeros((H, W, 3), dtype=np.uint8)
    rgb[:, :] = (200, 40, 40)                  # RGB 红
    graph = _Graph(rgb)
    seen: dict[str, tuple[int, ...]] = {}

    def fake_find_any_cs(frame_rgb, names, dirs, **kwargs):
        seen["pixel"] = tuple(int(v) for v in frame_rgb[0, 0])
        return None, 0.0, ""

    monkeypatch.setattr(ng, "find_any_cs", fake_find_any_cs)
    rec = ng.TemplateRecognizer(graph)
    rec.analyze(None, _argv({"templates": ["btn.png"]}, None))
    assert seen.get("pixel") == (200, 40, 40), f"识别器收到的帧色标不对：{seen}"
