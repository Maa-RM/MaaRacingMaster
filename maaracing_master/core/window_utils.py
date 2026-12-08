#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
窗口查找与物理手柄检测工具 + Win32 交互原语（DPI / 坐标换算 / 真实点击 / 按键计数 / 窗口调整）。
"""

from __future__ import annotations

import ctypes
import subprocess
import time
from ctypes import wintypes
from typing import Any

from maa.toolkit import Toolkit

from maaracing_master.core.logger import logger
from maaracing_master.core.paths import framework_dir

# ---- Win32 常量 ----
# 应用只在 Windows 运行；Linux CI 只做收集/单测，需要模块可导入而不能触达 Win32。
# 非 Windows 平台给同名占位对象：argtypes/restype 赋值照常吞下，真调用才报错。
if hasattr(ctypes, "windll"):
    _UD = ctypes.windll.user32
    _SHcore = ctypes.windll.shcore
    _K32 = ctypes.windll.kernel32
else:
    class _UnavailableWinFunc:
        argtypes: Any = None
        restype: Any = None

        def __call__(self, *args, **kwargs):
            raise OSError("Windows API is unavailable on this platform")

    class _UnavailableWinDll:
        def __getattr__(self, name):
            return _UnavailableWinFunc()

    _UD = _SHcore = _K32 = _UnavailableWinDll()

# Linux CI 只做收集/单测：WINFUNCTYPE 是 Windows 专有，跨平台回退到 CFUNCTYPE。
_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

_GWL_STYLE = -16
_GWL_EXSTYLE = -20
# GWL_STYLE 返回值是 32 位 LONG（64 位进程下 GetWindowLongW 语义不变）
_UD.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_UD.GetWindowLongW.restype = ctypes.c_long
_UD.AdjustWindowRectEx.argtypes = [
    ctypes.POINTER(wintypes.RECT), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_UD.AdjustWindowRectEx.restype = wintypes.BOOL
_UD.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT]
_UD.SetWindowPos.restype = wintypes.BOOL
_UD.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_UD.SetCursorPos.restype = wintypes.BOOL
_UD.GetForegroundWindow.restype = wintypes.HWND
_UD.IsWindow.argtypes = [wintypes.HWND]
_UD.IsWindow.restype = wintypes.BOOL
_UD.GetAsyncKeyState.argtypes = [ctypes.c_int]
_UD.GetAsyncKeyState.restype = ctypes.c_short

# SendInput（INPUT/MOUSEINPUT + KEYBDINPUT 结构，dwExtraInfo 为 ULONG_PTR=指针宽）
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000
KEYEVENTF_KEYUP = 0x0002
# F13：标准键盘不存在该键，无任何系统/应用组合键副作用，用于解除前台锁定的安全注入键
VK_F13 = 0x7C
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
_HWND_BOTTOM = wintypes.HWND(1)
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_MK_LBUTTON = 0x0001
_MONITOR_DEFAULTTONEAREST = 0x0002
# GetAsyncKeyState 的「当前按下」高位
_ASYNC_DOWN = 0x8000


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),  # ULONG_PTR（64 位下 8 字节）
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),  # ULONG_PTR（64 位下 8 字节）
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


_UD.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_UD.SendInput.restype = wintypes.UINT

# 前台激活 / 显示器枚举（窗口切前台 + 屏幕内校验）
_UD.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_UD.GetWindowRect.restype = wintypes.BOOL
_UD.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_UD.GetWindowThreadProcessId.restype = wintypes.DWORD
_K32.GetCurrentThreadId.restype = wintypes.DWORD
_UD.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_UD.AttachThreadInput.restype = wintypes.BOOL
_UD.SetForegroundWindow.argtypes = [wintypes.HWND]
_UD.SetForegroundWindow.restype = wintypes.BOOL
_UD.BringWindowToTop.argtypes = [wintypes.HWND]
_UD.BringWindowToTop.restype = wintypes.BOOL
_UD.SetFocus.argtypes = [wintypes.HWND]
_UD.SetFocus.restype = wintypes.HWND
_UD.IsIconic.argtypes = [wintypes.HWND]
_UD.IsIconic.restype = wintypes.BOOL
_UD.IsZoomed.argtypes = [wintypes.HWND]
_UD.IsZoomed.restype = wintypes.BOOL
_UD.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_UD.ShowWindow.restype = wintypes.BOOL
_UD.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_UD.GetCursorPos.restype = wintypes.BOOL
_UD.GetSystemMetrics.argtypes = [ctypes.c_int]
_UD.GetSystemMetrics.restype = ctypes.c_int
_UD.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_UD.ClientToScreen.restype = wintypes.BOOL
_UD.SendMessageW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_UD.SendMessageW.restype = ctypes.c_ssize_t
_UD.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_UD.MonitorFromWindow.restype = wintypes.HMONITOR
_UD.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
_UD.MonitorFromPoint.restype = wintypes.HMONITOR
_UD.EnumDisplayMonitors.argtypes = [
    wintypes.HDC, ctypes.POINTER(wintypes.RECT),
    _WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                       ctypes.POINTER(wintypes.RECT), wintypes.LPARAM),
    wintypes.LPARAM,
]
_UD.EnumDisplayMonitors.restype = wintypes.BOOL


# =====================================================================
#  DPI awareness（进程级，须尽早调用；子进程不继承父进程配置）
# =====================================================================

def ensure_dpi_aware() -> bool:
    """显式建立 DPI awareness：首选 Per-Monitor(2)，失败回退 System DPI。返回是否成功。

    注意：DPI awareness 是进程级语义，Python sidecar 不会自动继承 C# shell 的配置，
    必须在创建任何窗口 / 初始化 Win32 坐标 API 之前调用（幂等，重复调用失败会忽略）。
    """
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        if _SHcore.SetProcessDpiAwareness(2) == 0:
            return True
    except Exception:
        pass
    try:
        return bool(_UD.SetProcessDPIAware())
    except Exception:
        return False


# =====================================================================
#  客户区尺寸 / 屏幕原点（坐标换算的基础）
# =====================================================================

def window_client_origin(hwnd: int) -> tuple[int, int] | None:
    """客户区左上角在全屏坐标系中的位置（物理像素）。失败返回 None。"""
    pt = wintypes.POINT(0, 0)
    if not hwnd or not _UD.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return pt.x, pt.y


def window_client_size(hwnd: int) -> tuple[int, int] | None:
    """客户区物理尺寸 (w, h)。失败返回 None。"""
    rect = wintypes.RECT()
    if not hwnd or not _UD.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    return rect.right - rect.left, rect.bottom - rect.top


def norm_to_screen(hwnd: int, cx: float, cy: float, client_w: int, client_h: int) -> tuple[int, int] | None:
    """归一化意图坐标 (cx, cy) → 全屏物理坐标。

    以客户区物理尺寸为锚（与截图帧对齐），并按像素索引 clamp 防 (1,1) 落出客户区。
    """
    origin = window_client_origin(hwnd)
    if origin is None:
        return None
    ox, oy = origin
    x = min(client_w - 1, max(0, round(cx * client_w)))
    y = min(client_h - 1, max(0, round(cy * client_h)))
    return ox + x, oy + y


def verify_frame_client(hwnd: int, frame_w: int, frame_h: int) -> None:
    """校验「截图帧尺寸 vs 客户区物理尺寸」：显著不等则映射可能偏移，WARNING 提示。

    WGC 中心采集固定输出 1280x720 标准帧；客户区经 AdjustWindowRectEx 取整后可能
    为 1281x721（±1px，映射偏移 <0.1% 可忽略）——仅在差异 ≥2px 时告警，避免每帧
    误报刷屏（2026-09-04 WGC 中心化后适配）。
    """
    size = window_client_size(hwnd)
    if size is None:
        return
    cw, ch = size
    if abs(cw - frame_w) >= 2 or abs(ch - frame_h) >= 2:
        logger.log(
            f"[坐标] 截图帧尺寸({frame_w}x{frame_h}) ≠ 客户区物理尺寸({cw}x{ch})，"
            "归一化→屏幕映射可能偏移（本链路应 1:1）", "WARNING",
        )


# =====================================================================
#  真实点击（可见移动 → 停顿 → SendInput 左键）
# =====================================================================

def set_cursor_visible(sx: int, sy: int) -> bool:
    """把可见鼠标指针移到全屏坐标 (sx, sy)。"""
    if not sx or not sy:
        return False
    return bool(_UD.SetCursorPos(sx, sy))


def send_left_click(down_up_gap_ms: int = 30) -> bool:
    """SendInput 注入鼠标左键 按下→抬起（间隔 down_up_gap_ms）。返回是否成功。

    dx=dy=0 且无 MOUSEEVENTF_ABSOLUTE → 使用当前光标位置。
    """
    def _event(flags: int) -> bool:
        inp = _INPUT()
        inp.type = INPUT_MOUSE
        inp.u.mi.dwFlags = flags
        inp.u.mi.dx = 0
        inp.u.mi.dy = 0
        return _UD.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1

    if not _event(MOUSEEVENTF_LEFTDOWN):
        return False
    time.sleep(max(0.02, down_up_gap_ms / 1000.0))
    return _event(MOUSEEVENTF_LEFTUP)


def send_left_drag(sx1: int, sy1: int, sx2: int, sy2: int,
                   duration_ms: int = 400, steps: int = 24,
                   should_abort=None) -> bool:
    """前台(鼠标)：按住左键从 (sx1, sy1) 平滑拖到 (sx2, sy2)，最后抬起。

    v4 控制器没有可用 Swipe（内置动作全占位），列表滚动只能走这条真实输入通道。
    移动必须走 SendInput 绝对坐标——只调 SetCursorPos 不产生游戏可读的原始鼠标
    移动事件，表现是光标动了、列表没动。坐标按**虚拟桌面**编码，副屏负坐标也
    落在正确位置。should_abort 为真时立即抬键退出，停止不会拖着按键不放。
    """
    def _aborted() -> bool:
        return bool(should_abort and should_abort())

    # SM_XVIRTUALSCREEN/SM_YVIRTUALSCREEN/SM_CXVIRTUALSCREEN/SM_CYVIRTUALSCREEN
    vx = int(_UD.GetSystemMetrics(76))
    vy = int(_UD.GetSystemMetrics(77))
    vw = max(1, int(_UD.GetSystemMetrics(78)))
    vh = max(1, int(_UD.GetSystemMetrics(79)))

    def _mouse(flags: int, x: int | None = None, y: int | None = None) -> bool:
        inp = _INPUT()
        inp.type = INPUT_MOUSE
        inp.u.mi.dwFlags = flags
        if x is not None and y is not None:
            inp.u.mi.dx = int(round((x - vx) * 65535 / vw))
            inp.u.mi.dy = int(round((y - vy) * 65535 / vh))
        else:
            inp.u.mi.dx = 0
            inp.u.mi.dy = 0
        return _UD.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1

    move_flags = (MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE
                  | MOUSEEVENTF_VIRTUALDESK)
    if not _mouse(move_flags, sx1, sy1):
        return False
    if not _mouse(MOUSEEVENTF_LEFTDOWN):
        return False
    time.sleep(0.03)
    n = max(1, int(steps))
    gap = max(0.005, (max(1, duration_ms) / 1000.0) / n)
    for i in range(1, n + 1):
        if _aborted():
            _mouse(MOUSEEVENTF_LEFTUP)
            return False
        t = i / n
        x = int(round(sx1 + (sx2 - sx1) * t))
        y = int(round(sy1 + (sy2 - sy1) * t))
        if not _mouse(move_flags, x, y):
            _mouse(MOUSEEVENTF_LEFTUP)
            return False
        time.sleep(gap)
    return _mouse(MOUSEEVENTF_LEFTUP)


# =====================================================================
#  后台消息点击（不抢前台焦点：移窗口对齐 / 瞬移光标 + SendMessage）
# =====================================================================

def send_window_to_bottom(hwnd: int) -> bool:
    """将窗口置于 Z 序最底层（不移动、不改尺寸、不抢焦点）。"""
    if not hwnd or not _UD.IsWindow(hwnd) or _UD.IsIconic(hwnd):
        return False
    return bool(_UD.SetWindowPos(
        hwnd, _HWND_BOTTOM, 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    ))


def _send_bg_mouse_click(hwnd: int, client_x: int, client_y: int,
                         down_up_gap_ms: int) -> None:
    """向目标窗口客户区坐标发送同步鼠标消息（Move → Down → Up）。"""
    lparam = ((int(client_y) & 0xFFFF) << 16) | (int(client_x) & 0xFFFF)
    _UD.SendMessageW(hwnd, _WM_MOUSEMOVE, 0, lparam)
    _UD.SendMessageW(hwnd, _WM_LBUTTONDOWN, _MK_LBUTTON, lparam)
    if down_up_gap_ms > 0:
        time.sleep(max(0.01, down_up_gap_ms / 1000.0))
    _UD.SendMessageW(hwnd, _WM_LBUTTONUP, 0, lparam)


def bg_click_window_pos(hwnd: int, client_x: int, client_y: int,
                        down_up_gap_ms: int = 30) -> bool:
    """游戏动、鼠标不动：不抢焦点瞬移窗口对齐当前鼠标 → SendMessage → 立即复位。

    包含两项防呆护栏：
    1. 窗口最小化或最大化时拒绝移动（防止破坏最大化几何或无效移动）。
    2. 鼠标位于副屏或偏移后窗口中心跨屏时拒绝拉扯窗口（防跨屏闪现与异构 DPI 重绘）。
    """
    if not hwnd or not _UD.IsWindow(hwnd):
        return False
    if _UD.IsIconic(hwnd):
        logger.log("[后台点击] 游戏窗口已最小化，跳过移窗口点击", "WARNING")
        return False
    if _UD.IsZoomed(hwnd):
        logger.log("[后台点击] 游戏窗口处于最大化状态，跳过移窗口点击", "WARNING")
        return False

    cur = wintypes.POINT()
    if not _UD.GetCursorPos(ctypes.byref(cur)):
        return False
    # 若用户正在快速甩动鼠标，短暂等待一拍减少 ~120ms 点击窗口期内的偏移
    cur_check = wintypes.POINT()
    time.sleep(0.025)
    if _UD.GetCursorPos(ctypes.byref(cur_check)):
        if abs(cur_check.x - cur.x) > 15 or abs(cur_check.y - cur.y) > 15:
            cur = cur_check
            time.sleep(0.03)
            if _UD.GetCursorPos(ctypes.byref(cur_check)):
                cur = cur_check

    rect = wintypes.RECT()
    if not _UD.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    target_pt = wintypes.POINT(int(client_x), int(client_y))
    if not _UD.ClientToScreen(hwnd, ctypes.byref(target_pt)):
        return False

    new_left = rect.left + (cur.x - target_pt.x)
    new_top = rect.top + (cur.y - target_pt.y)
    win_w = rect.right - rect.left
    win_h = rect.bottom - rect.top

    hmon_win = _UD.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
    hmon_cur = _UD.MonitorFromPoint(cur, _MONITOR_DEFAULTTONEAREST)
    dest_center = wintypes.POINT(new_left + win_w // 2, new_top + win_h // 2)
    hmon_dest = _UD.MonitorFromPoint(dest_center, _MONITOR_DEFAULTTONEAREST)
    if hmon_win and ((hmon_cur and hmon_cur != hmon_win)
                     or (hmon_dest and hmon_dest != hmon_win)):
        logger.log(
            "[后台点击] 鼠标位于副屏或跨屏交界处，已拦截移窗口点击（多屏用户建议改用「鼠标动、游戏不动」）",
            "WARNING",
        )
        return False

    flags = SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
    if not _UD.SetWindowPos(hwnd, 0, new_left, new_top, 0, 0, flags):
        return False
    try:
        _send_bg_mouse_click(hwnd, client_x, client_y, down_up_gap_ms)
    finally:
        _UD.SetWindowPos(hwnd, 0, rect.left, rect.top, 0, 0, flags)
    return True


def bg_click_cursor_pos(hwnd: int, client_x: int, client_y: int,
                        down_up_gap_ms: int = 30) -> bool:
    """鼠标动、游戏不动：游戏窗口保持静止，光标瞬移点击后立即归位（适合多屏用户）。"""
    if not hwnd or not _UD.IsWindow(hwnd) or _UD.IsIconic(hwnd):
        return False
    orig_cur = wintypes.POINT()
    if not _UD.GetCursorPos(ctypes.byref(orig_cur)):
        return False
    target_pt = wintypes.POINT(int(client_x), int(client_y))
    if not _UD.ClientToScreen(hwnd, ctypes.byref(target_pt)):
        return False
    if not _UD.SetCursorPos(target_pt.x, target_pt.y):
        return False
    try:
        _send_bg_mouse_click(hwnd, client_x, client_y, down_up_gap_ms)
    finally:
        _UD.SetCursorPos(orig_cur.x, orig_cur.y)
    return True


def bg_drag_cursor_pos(hwnd: int, client_x1: int, client_y1: int,
                       client_x2: int, client_y2: int,
                       duration_ms: int = 400, steps: int = 24,
                       should_abort=None) -> bool:
    """鼠标动、游戏不动：向窗口发按下/移动/抬起消息，光标跟随轨迹后归位。

    后台移窗口（bg_winpos）的「鼠标不动」语义无法用于拖动，调用方应直接拒绝；
    本函数只服务 bg_cursor。should_abort 为真时抬键并恢复光标，不在停止后继续拖。
    """
    if not hwnd or not _UD.IsWindow(hwnd) or _UD.IsIconic(hwnd):
        return False
    orig_cur = wintypes.POINT()
    if not _UD.GetCursorPos(ctypes.byref(orig_cur)):
        return False
    p1 = wintypes.POINT(int(client_x1), int(client_y1))
    p2 = wintypes.POINT(int(client_x2), int(client_y2))
    if not _UD.ClientToScreen(hwnd, ctypes.byref(p1)):
        return False
    if not _UD.ClientToScreen(hwnd, ctypes.byref(p2)):
        return False
    lp1 = ((int(client_y1) & 0xFFFF) << 16) | (int(client_x1) & 0xFFFF)
    if not _UD.SetCursorPos(p1.x, p1.y):
        return False
    _UD.SendMessageW(hwnd, _WM_MOUSEMOVE, 0, lp1)
    _UD.SendMessageW(hwnd, _WM_LBUTTONDOWN, _MK_LBUTTON, lp1)
    try:
        time.sleep(0.03)
        n = max(1, int(steps))
        gap = max(0.005, (max(1, duration_ms) / 1000.0) / n)
        for i in range(1, n + 1):
            if should_abort and should_abort():
                return False
            t = i / n
            cx = int(round(client_x1 + (client_x2 - client_x1) * t))
            cy = int(round(client_y1 + (client_y2 - client_y1) * t))
            sx = int(round(p1.x + (p2.x - p1.x) * t))
            sy = int(round(p1.y + (p2.y - p1.y) * t))
            _UD.SetCursorPos(sx, sy)
            lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            _UD.SendMessageW(hwnd, _WM_MOUSEMOVE, _MK_LBUTTON, lp)
            time.sleep(gap)
    finally:
        lp2 = ((int(client_y2) & 0xFFFF) << 16) | (int(client_x2) & 0xFFFF)
        _UD.SendMessageW(hwnd, _WM_LBUTTONUP, 0, lp2)
        _UD.SetCursorPos(orig_cur.x, orig_cur.y)
    return True


def is_foreground(hwnd: int) -> bool:
    """目标窗口是否为当前前台窗口（点击安全校验用，不主动抢前台）。"""
    if not hwnd:
        return True  # 无句柄时不拦截（正常运行时句柄必有效）
    return _UD.GetForegroundWindow() == hwnd


def _send_key(vk: int, keyup: bool = False) -> bool:
    """注入一次键盘按键（SendInput）。用于让 Windows 把当前进程标记为「最近收到输入」，解除前台锁定。"""
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = 0
    inp.u.ki.dwFlags = KEYEVENTF_KEYUP if keyup else 0
    inp.u.ki.time = 0
    inp.u.ki.dwExtraInfo = 0
    return _UD.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) == 1


def activate_window(hwnd: int) -> bool:
    """把窗口切到前台（开始按钮后的用户明确操作；运行中点击不调用此函数）。

    组合：还原最小化 → 注入一次 F13（让系统认为本进程最近收到输入，解除前台锁定）
    → SetForegroundWindow → BringWindowToTop → SetFocus。
    F13 是标准键盘不存在的键，不触发任何系统/应用组合键，安全无副作用。
    返回是否已成为前台（仍可能被前台锁定拒绝，仅告警不阻断）。
    """
    if not hwnd:
        return False
    try:
        if _UD.IsIconic(hwnd):
            _UD.ShowWindow(hwnd, 9)  # SW_RESTORE
        # 注入一次 F13 按键：让 Windows 把本进程标记为「最近收到输入」，从而解除前台锁定
        _send_key(VK_F13)
        _send_key(VK_F13, keyup=True)
        fg = _UD.GetForegroundWindow()
        fg_tid = _UD.GetWindowThreadProcessId(fg, None)
        cur_tid = _K32.GetCurrentThreadId()
        attached = False
        if fg and fg != hwnd and fg_tid != cur_tid:
            attached = bool(_UD.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            _UD.SetForegroundWindow(hwnd)
            _UD.BringWindowToTop(hwnd)
            _UD.SetFocus(hwnd)
        finally:
            if attached:
                _UD.AttachThreadInput(cur_tid, fg_tid, False)
        # 前台切换是异步的：轮询等待确认（最多 ~300ms），避免切换未完成就误判失败
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            if _UD.GetForegroundWindow() == hwnd:
                return True
            time.sleep(0.02)
        return False
    except Exception:
        return False


def is_window_valid(hwnd: int) -> bool:
    """句柄是否仍指向一个存在的窗口。

    用户手动关掉游戏后 ``_hwnd`` 会变成失效句柄；connect() 的幂等短路若只看
    ``controller is not None``，下一轮会假成功，随后整轮无帧。
    """
    try:
        return bool(hwnd and _UD.IsWindow(hwnd))
    except Exception:  # noqa: BLE001 —— 平台不可用时按失效处理
        return False


def is_window_on_screen(hwnd: int) -> bool:
    """窗口是否完整落在显示器可视范围内（任一角超出屏幕 → False）。

    启动校验用：窗口部分拖出屏幕时，点击目标坐标（归一化→全屏）可能落在屏外导致点击落空、流程卡死，
    故要求窗口四个角都位于某块显示器内（跨屏分屏窗口同样通过；只有真的伸出屏幕才拦截）。
    """
    rect = wintypes.RECT()
    if not hwnd or not _UD.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    if rect.right <= rect.left or rect.bottom <= rect.top:
        return False

    monitors: list[tuple[int, int, int, int]] = []

    @_WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    def _cb(_hmon, _hdc, lprc, _lparam):
        m = lprc.contents
        monitors.append((m.left, m.top, m.right, m.bottom))
        return True

    try:
        _UD.EnumDisplayMonitors(None, None, _cb, 0)
    except Exception:
        return True  # 无法枚举显示器时不误杀，放行
    if not monitors:
        return True

    def _inside(x: int, y: int) -> bool:
        return any(mleft <= x < mright and mtop <= y < mbottom for mleft, mtop, mright, mbottom in monitors)

    return all(
        _inside(cx, cy)
        for cx, cy in (
            (rect.left, rect.top), (rect.right - 1, rect.top),
            (rect.left, rect.bottom - 1), (rect.right - 1, rect.bottom - 1),
        )
    )


def count_pressed_keys() -> int:
    """统计当前同时按下的键盘按键数（GetAsyncKeyState，系统级）。

    只统计键盘键（跳过 0x01~0x06 鼠标键与保留码 0x0A）；命中 2 个即提前返回。
    """
    n = 0
    for vk in range(0x08, 0xFF):
        if vk == 0x0A:  # 保留
            continue
        if _UD.GetAsyncKeyState(vk) & _ASYNC_DOWN:
            n += 1
            if n >= 2:
                return n
    return n


def is_key_down(vk: int) -> bool:
    """查询单个虚拟键当前是否按下（GetAsyncKeyState，系统级只读）。

    供 ``core.key_state`` 的具名键读取使用；插件不直接 import 本模块。
    """
    return bool(_UD.GetAsyncKeyState(int(vk)) & _ASYNC_DOWN)


# =====================================================================
#  窗口比例校验（只读：不调整窗口/分辨率，仅检查客户区宽高比 ≈ 16:9）
# =====================================================================

def check_game_window_aspect(hwnd: int, tol: float = 0.05) -> bool:
    """校验游戏窗口客户区宽高比是否大致 16:9（只读，不改窗口尺寸/分辨率）。

    模板与 ROI 均按 720p(16:9) 归一化，客户区非 16:9（16:10 / 21:9 / 4:3 全屏等）
    会识别错位，故启动时校验：不符返回 False，由调用方报错终止。
    容差 tol=±5%（≈1.69~1.87），覆盖边框/DPI 缩放等微小偏差。
    获取客户区失败（窗口无效）同样返回 False。
    """
    size = window_client_size(hwnd)
    if size is None or size[0] <= 0 or size[1] <= 0:
        logger.log("[坐标] 获取游戏窗口客户区尺寸失败，无法校验 16:9 比例", "DEBUG")
        return False
    cw, ch = size
    target = 16 / 9
    aspect = cw / ch
    ok = abs(aspect - target) <= target * tol
    if not ok:
        logger.log(
            f"[坐标] 游戏窗口客户区 {cw}x{ch}（比例 {aspect:.3f}）不是 16:9（目标 {target:.3f}）",
            "DEBUG",
        )
    return ok


# =====================================================================
#  窗口尺寸调整（写：把游戏窗口客户区统一调整为 720p）
# =====================================================================

# SWP 组合标志：保留位置与 Z 序、不激活；FRAMECHANGED 让系统重算边框
_SWP_FRAMECHANGED = 0x0020
_SW_RESTORE = 9


def ensure_window_restored(hwnd: int) -> bool:
    """窗口若处于最小化则还原（幂等）。用于 WGC 采集启动前——最小化窗口无
    渲染内容可捕获（GraphicsCaptureItem 无帧）。"""
    if not hwnd:
        return False
    try:
        if _UD.IsIconic(hwnd):
            return bool(_UD.ShowWindow(hwnd, _SW_RESTORE))
        return True
    except Exception:
        return False


def resize_game_window_720p(hwnd: int, client_w: int = 1280, client_h: int = 720,
                            *, group_id: str | None = None) -> bool:
    """把游戏窗口客户区调整为 1280×720（720p），保持左上角位置不变。等幂：已是目标尺寸则跳过。

    各模块启动（connect）前统一调用，保证截图帧 / 模板 / ROI 均落在 720p 客户区，
    避免多尺寸适配前的识别错位。返回是否成功；窗口无效或已是最佳尺寸同样视为成功返回 True。
    group_id 非空时过程日志归入该组（调用方显式捕获的组号）。
    """
    def _lg(msg: str, level: str = "INFO") -> None:
        if group_id is not None:
            logger.log(msg, level, group_id=group_id)
        else:
            logger.log(msg, level)

    size = window_client_size(hwnd)
    if size is not None and size[0] == client_w and size[1] == client_h:
        return True
    if not hwnd:
        return False
    try:
        if _UD.IsIconic(hwnd):
            _UD.ShowWindow(hwnd, _SW_RESTORE)  # 最小化先还原，再调整尺寸
        style = _UD.GetWindowLongW(hwnd, _GWL_STYLE)
        exstyle = _UD.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        rect = wintypes.RECT(0, 0, client_w, client_h)
        # 由目标客户区反推包含边框的窗口总尺寸（菜单条按无系统菜单处理）
        if not _UD.AdjustWindowRectEx(ctypes.byref(rect), style, 0, exstyle):
            return False
        win_w = rect.right - rect.left
        win_h = rect.bottom - rect.top
        ok = bool(_UD.SetWindowPos(
            hwnd, 0, 0, 0, win_w, win_h,
            SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | _SWP_FRAMECHANGED,
        ))
        if ok:
            _lg(f"[坐标] 已将游戏窗口客户区调整为 {client_w}x{client_h}（720p）")
        return ok
    except Exception:
        _lg("[坐标] 调整窗口尺寸失败", "WARNING")
        return False


def hwnd_from_pid(pid: int) -> int:
    user32 = ctypes.windll.user32
    _cache = {}

    @_WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        found_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(found_pid))
        if found_pid.value == pid:
            _cache["hwnd"] = hwnd
            return False
        return True

    user32.EnumWindows(callback, 0)
    return _cache.get("hwnd", 0)


def terminate_process_by_hwnd(hwnd: int) -> int:
    """根据窗口句柄终结其所属进程（含子进程树），返回 taskkill 退出码。

    经由 GetWindowThreadProcessId 取 PID → taskkill /T 连子树一并杀。
    退出码交给调用方判读：0 = 已结束，5 = 拒绝访问，其余 = 未确认。
    """
    if not hwnd:
        raise ValueError("hwnd 为空")
    pid = wintypes.DWORD()
    _UD.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        raise RuntimeError("无法由 hwnd 获取 PID")
    # capture_output 抑制 taskkill 中文输出刷到控制台；check=False 由退出码判定结果
    proc = subprocess.run(
        ["taskkill", "/PID", str(pid.value), "/F", "/T"],
        timeout=15, check=False, capture_output=True,
    )
    return int(proc.returncode or 0)


def has_physical_controller() -> bool:
    """检测是否有物理 Xbox 手柄已连接（在创建虚拟手柄前调用）"""
    try:
        for dll_name in ["xinput1_4.dll", "xinput9_1_0.dll", "xinput1_3.dll"]:
            try:
                dll = ctypes.windll[dll_name]
                break
            except Exception:
                continue
        else:
            return False

        buf = ctypes.create_string_buffer(16)
        for i in range(4):
            if dll.XInputGetState(i, buf) == 0:
                return True
        return False
    except Exception:
        return False


def find_game_hwnd(group_id: str | None = None, *, verbose: bool = True) -> int:
    """按**窗口标题关键词**查找游戏窗口句柄——这是定位的最后一级回退，不是首选。

    启动器窗口与游戏窗口标题相同，按标题取第一个匹配存在认错窗口的风险；正常运行
    用 `controller.locate_game_hwnd()`，它会先试已接管的句柄与进程名。本函数只在
    两者都认不出时才被走到（画面由模拟器进程承载的环境里，窗口不属于游戏主程序进程，
    标题是那里唯一的线索）。

    group_id 非空时过程日志归入该组（契约方案 A：显式捕获，
    调用方决定归属；默认无组散行，行为与旧一致）。

    verbose=False 供**轮询重试**使用：游戏尚未启动时每次都会失败，逐次打印完整
    窗口列表会淹没日志；重试方只在最终放弃时自己记一条。
    """
    def _lg(msg: str, level: str = "INFO") -> None:
        if not verbose:
            return
        if group_id is not None:
            logger.log(msg, level, group_id=group_id)
        else:
            logger.log(msg, level)

    # MAA user_path 指向 framework/ 子目录：maafw 产物（maafw.log/cache）与应用数据隔离，
    # 开发/发行一致且不受安装目录权限影响；路径解析失败时退回包根
    try:
        fw = framework_dir()
        fw.mkdir(parents=True, exist_ok=True)
        Toolkit.init_option(str(fw))
    except Exception:
        pass

    windows = Toolkit.find_desktop_windows()

    # 按窗口标题关键词匹配（跨设备稳定；不按类名 UnrealWindow——多 UE 窗口场景会歧义连错）
    keywords = ["巅峰极速", "g112", "Racing Master"]
    for win in windows:
        for kw in keywords:
            if kw in win.window_name:
                hwnd = int(win.hwnd)
                _lg(f"找到窗口(标题): hWnd={hwnd}, title={win.window_name}")
                return hwnd

    GAME_PID = 0
    if GAME_PID:
        hwnd = hwnd_from_pid(GAME_PID)
        if hwnd:
            _lg(f"找到窗口(PID): hWnd={hwnd}")
            return hwnd

    _lg("未找到游戏窗口，可用窗口前10个:", "ERROR")
    for win in windows[:10]:
        _lg(f"  hWnd={win.hwnd}, class={win.class_name}, title={win.window_name}", "ERROR")

    return 0
