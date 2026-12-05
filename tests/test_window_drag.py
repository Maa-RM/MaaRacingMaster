# -*- coding: utf-8 -*-
"""拖拽输入原语的安全边界：副屏坐标编码、停止抬键、后台模式副作用。

这些用例只替换 Win32 调用，不碰真实桌面：记录 SendInput 的事件序列，断言
按下位置、移动轨迹、停止后的抬键，以及 bg_winpos 不会偷偷移动光标。
"""
from __future__ import annotations

import ctypes

import pytest

from maaracing_master.core import clicker as cli
from maaracing_master.core import window_utils as ww


def _patch_mouse(monkeypatch, *, virtual=(-1280, 0, 2560, 720)):
    calls: list[tuple[int, int, int, int]] = []

    def _send_input(n, ptr, size):
        inp = ctypes.cast(ptr, ctypes.POINTER(ww._INPUT)).contents
        calls.append((inp.u.mi.dwFlags, inp.u.mi.dx, inp.u.mi.dy,
                      inp.type))
        return 1

    metrics = {76: virtual[0], 77: virtual[1], 78: virtual[2], 79: virtual[3]}
    monkeypatch.setattr(ww._UD, "SendInput", _send_input)
    monkeypatch.setattr(ww._UD, "GetSystemMetrics", lambda i: metrics[i])
    return calls


def test_drag_encodes_virtual_desktop_and_releases_after_abort(monkeypatch):
    calls = _patch_mouse(monkeypatch)
    ok = ww.send_left_drag(-800, 100, 100, 200, duration_ms=400, steps=2)
    assert ok is True
    moves = [c for c in calls if c[0] == (
        ww.MOUSEEVENTF_MOVE | ww.MOUSEEVENTF_ABSOLUTE | ww.MOUSEEVENTF_VIRTUALDESK)]
    assert len(moves) == 3, "起点 + 两步轨迹"
    # 虚拟桌面 x=-1280..1280：-800 → (480/2560)*65535；100 → (1380/2560)*65535
    assert moves[0][1] == round(480 * 65535 / 2560)
    assert moves[-1][1] == round(1380 * 65535 / 2560)
    assert calls[1][0] == ww.MOUSEEVENTF_LEFTDOWN
    assert calls[-1][0] == ww.MOUSEEVENTF_LEFTUP


def test_drag_aborts_and_releases_without_trajectory(monkeypatch):
    calls = _patch_mouse(monkeypatch)
    ok = ww.send_left_drag(100, 100, 100, 200, duration_ms=400, steps=24,
                           should_abort=lambda: True)
    assert ok is False
    assert calls[0][0] == (
        ww.MOUSEEVENTF_MOVE | ww.MOUSEEVENTF_ABSOLUTE | ww.MOUSEEVENTF_VIRTUALDESK)
    assert calls[1][0] == ww.MOUSEEVENTF_LEFTDOWN
    assert calls[2][0] == ww.MOUSEEVENTF_LEFTUP, "停止后必须抬键"
    assert len(calls) == 3, "中止后不再发轨迹"


def test_drag_runs_full_trajectory_when_not_aborted(monkeypatch):
    """should_abort=False（继续运行）必须完整走轨迹。

    回归锁：调用方曾把 lifecycle.running 直接传成 should_abort，运行中返回 True，
    拖拽在按下后第一拍就抬键，退化成一次点击。
    """
    calls = _patch_mouse(monkeypatch)
    ok = ww.send_left_drag(100, 540, 100, 360, duration_ms=400, steps=2,
                           should_abort=lambda: False)
    assert ok is True
    moves = [c for c in calls if c[0] == (
        ww.MOUSEEVENTF_MOVE | ww.MOUSEEVENTF_ABSOLUTE | ww.MOUSEEVENTF_VIRTUALDESK)]
    assert len(moves) == 3, "起点 + 两步轨迹"
    assert calls[1][0] == ww.MOUSEEVENTF_LEFTDOWN
    assert calls[-1][0] == ww.MOUSEEVENTF_LEFTUP


@pytest.mark.parametrize("mode", ["bg_winpos"])
def test_bg_winpos_rejects_drag_without_touching_cursor(monkeypatch, mode):
    called: list[tuple] = []
    monkeypatch.setattr(cli, "bg_drag_cursor_pos",
                        lambda *a, **k: called.append(("bg", a)) or True)
    monkeypatch.setattr(cli, "send_left_drag",
                        lambda *a, **k: called.append(("real", a)) or True)
    clicker = cli.Clicker(hwnd=1, mode=mode)
    assert clicker.submit_drag(0.1, 0.1, 0.1, 0.2) is True
    assert clicker.consume_result()["ok"] is False
    assert called == [], "bg_winpos 不允许移动光标"
