#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""点击器：统一「前台(鼠标) / 后台(消息)」点击方式与「仅显示意图」开关。

  - 前台(鼠标) real：SetCursorPos（可见移动）+ SendInput 左键。需游戏在前台。
  - 后台(游戏动·鼠标不动) bg_winpos：SendMessage 消息点击，点击瞬间把游戏窗口
    瞬移对齐鼠标后立即复位（run 开始时由 controller.begin_run 把窗口压到 Z 序底部）。
  - 后台(鼠标动·游戏不动) bg_cursor：SendMessage 消息点击，光标瞬移到目标后
    立即归位，游戏窗口全程不动。
  - 手柄点击方式（移动游戏内光标 + 按 A）已下线：本类不再含它的分派、任务槽、
    绑定与自愈层。光标导航引擎仍在 core.gamepad_cursor，作为独立能力保留——
    它当前不接入任何点击方式、也没有主循环消费者，要用时由需要观测光标的一方
    直接实例化（纯视觉光标识别在 core.cursor_detector，与本类无关）。
  - 意图开关（仅显示意图，独立于点击方式）：
      开启时程序只「导航到目标位置」，不执行确认点击——由用户自己按下/操作。
      鼠标 → 只移光标到目标。各方式共用同一意图语义。

用法：模块在"首部"持有 Clicker 并同步当前模式，所有点击统一走 submit_click；
切换只发生在设置页（sidecar set_click_mode → controller.click_mode → ctx.click_mode）。
"""
from __future__ import annotations

import time

from maaracing_master.core.window_utils import (
    bg_click_cursor_pos,
    bg_click_window_pos,
    bg_drag_cursor_pos,
    norm_to_screen,
    send_left_click,
    send_left_drag,
    set_cursor_visible,
    window_client_size,
)

# 合法点击方式（与 GUI 设置页 data-clickmode 保持一致）
CLICK_MODES = ("real", "bg_winpos", "bg_cursor")


class Clicker:
    """统一点击执行器：按 mode 执行点击/光标意图。

    mode：real（前台=鼠标 SendInput）/ bg_winpos / bg_cursor（后台=SendMessage 消息点击，
    实现见 window_utils.bg_click_window_pos / bg_click_cursor_pos）。
    intent：意图开关（仅显示意图）。置位时只导航到目标、不确认点击，由用户自己按。
            各 mode 共用同一 intent 语义。
    所有调用点共用同一个实例（模块持有），模式只在"首部"（构造/设置页）切换。
    """

    def __init__(self, hwnd: int = 0, mode: str = "real", intent: bool = False):
        self.hwnd = hwnd
        self.set_mode(mode)
        self.intent = intent
        self._last_pos: tuple[int, int] | None = None  # 最近一次成功执行的屏幕坐标
        self._result: dict | None = None  # 结果槽（提交后立即可消费）

    # ---------- 异步执行协议（主循环拥有决策权，执行在本帧内完成）----------

    def submit_click(self, cx: float, cy: float, *,
                     box=None, tol_px=None,
                     down_up_gap_ms: int = 30, move_pause_s: float = 0.4,
                     label: str | None = None) -> bool:
        """提交一次点击。True=已执行并入槽；成功与否看 consume_result。

        三种方式都是同步执行后入槽（同一协议：submit 后 consume 可取），
        「提交」与「取结果」分开只为让调用方沿用同一套读取写法。
        label：提交方语义标签（如按钮 key），只进结果与日志，便于定位。
        box / tol_px：保留的调用面参数（框归一化尺寸与容差），当前三种方式都不使用。
        """
        if self.mode in ("bg_winpos", "bg_cursor"):
            ok = self._click_bg(cx, cy, down_up_gap_ms)
        else:
            ok = self._click_real(cx, cy, down_up_gap_ms, move_pause_s)
        self._result = {"type": "click", "ok": ok, "intent": self.intent,
                        "label": label}
        return True

    def submit_move(self, cx: float, cy: float, *,
                    box=None, tol_px=None,
                    down_up_gap_ms: int = 30, move_pause_s: float = 0.4,
                    label: str | None = None) -> bool:
        """提交一次只移动（光标移到位但不点击）。语义同 submit_click，但 intent 恒 True。"""
        prev = self.intent
        self.intent = True
        try:
            ok = self._click_real(cx, cy, down_up_gap_ms, move_pause_s)
        finally:
            self.intent = prev
        self._result = {"type": "move", "ok": ok, "intent": True, "label": label}
        return True

    def submit_drag(self, from_cx: float, from_cy: float,
                    to_cx: float, to_cy: float, *,
                    duration_ms: int = 400, label: str | None = None,
                    should_abort=None) -> bool:
        """提交一次拖拽（列表滚动）。True=已执行并入槽；成功与否看 consume_result。

        前台走真实鼠标按下-移动-抬起；后台只有 bg_cursor 支持（鼠标动、游戏不动）。
        bg_winpos 的窗口瞬移语义无法承载连续拖动，直接拒拖，不偷偷移动光标。
        意图模式下只把光标移到起点。should_abort 为真时中止并抬键。
        """
        if self.mode == "real":
            ok = self._drag_real(from_cx, from_cy, to_cx, to_cy, duration_ms,
                                 should_abort)
        elif self.mode == "bg_cursor":
            ok = self._drag_bg(from_cx, from_cy, to_cx, to_cy, duration_ms,
                               should_abort)
        else:
            ok = False
        self._result = {"type": "drag", "ok": ok, "intent": self.intent, "label": label}
        return True

    def is_busy(self) -> bool:
        """结果槽是否待消费（提交后未取走即为忙）。"""
        return self._result is not None

    def consume_result(self) -> dict | None:
        """取走最近一次结果（无则 None）。取走即清空 → 允许下一次提交。"""
        res = self._result
        self._result = None
        return res

    @property
    def last_pos(self) -> tuple[int, int] | None:
        """最近一次成功执行的屏幕坐标（供调用方日志/事件记录）。"""
        return self._last_pos

    # ---------- 模式 ----------

    def set_mode(self, mode: str) -> None:
        """切换点击方式（闭集见 CLICK_MODES）。非法值直接报错，防止静默错点。"""
        if mode not in CLICK_MODES:
            raise ValueError(f"非法点击方式: {mode!r}，可选 {CLICK_MODES}")
        self.mode = mode

    def set_intent(self, intent: bool) -> None:
        """设置意图开关（仅显示意图）：置位后只导航不确认。"""
        self.intent = bool(intent)

    @property
    def need_foreground(self) -> bool:
        """前台(鼠标)点击需要窗口在前台；后台消息点击（bg_winpos / bg_cursor）不需要。"""
        return self.mode == "real"

    # ---------- 执行 ----------

    def click(self, cx: float, cy: float, *,
              down_up_gap_ms: int = 30, move_pause_s: float = 0.4,
              on_progress=None, should_abort=None, box=None, tol_px=None) -> bool:
        """同步兼容壳：submit + 自旋 consume_result，语义与旧同步 click 一致。

        三种方式都在 submit 内同步完成，循环通常只转一圈；保留循环是为了让
        should_abort 仍能在提交前生效。推荐直接用 submit_click + consume_result。
        """
        if should_abort is not None and should_abort():
            return False
        if not self.submit_click(cx, cy, box=box, tol_px=tol_px,
                                 down_up_gap_ms=down_up_gap_ms,
                                 move_pause_s=move_pause_s):
            return False
        while True:
            res = self.consume_result()
            if res is not None:
                return bool(res.get("ok"))
            time.sleep(0.02)

    def _click_real(self, cx, cy, down_up_gap_ms, move_pause_s) -> bool:
        """前台(鼠标)：SetCursorPos + SendInput；意图模式只移光标。"""
        if not self.hwnd:
            return False
        size = window_client_size(self.hwnd)
        if size is None or size[0] <= 0 or size[1] <= 0:
            return False
        cw, ch = size
        pos = norm_to_screen(self.hwnd, cx, cy, cw, ch)
        if pos is None:
            return False
        sx, sy = pos
        if not set_cursor_visible(sx, sy):
            return False
        self._last_pos = (sx, sy)
        if self.intent:
            return True  # 意图模式：光标已就位，不点击（由用户自己按）
        time.sleep(move_pause_s)
        if not send_left_click(down_up_gap_ms):
            return False
        return True

    def _click_bg(self, cx: float, cy: float, down_up_gap_ms: int) -> bool:
        """后台消息点击：bg_winpos（游戏动、鼠标不动）或 bg_cursor（鼠标动、游戏不动）。

        已知实机局限：后台消息模式的单次点击与拖动在当前真机均无响应，前台模式正常。
        """
        if not self.hwnd:
            return False
        size = window_client_size(self.hwnd)
        if size is None or size[0] <= 0 or size[1] <= 0:
            return False
        cw, ch = size
        px = min(cw - 1, max(0, round(cx * cw)))
        py = min(ch - 1, max(0, round(cy * ch)))
        pos = norm_to_screen(self.hwnd, cx, cy, cw, ch)
        if pos is not None:
            self._last_pos = pos
        if self.intent:
            return True
        if self.mode == "bg_cursor":
            return bg_click_cursor_pos(self.hwnd, px, py, down_up_gap_ms)
        return bg_click_window_pos(self.hwnd, px, py, down_up_gap_ms)

    def _drag_real(self, from_cx, from_cy, to_cx, to_cy, duration_ms,
                   should_abort=None) -> bool:
        """前台(鼠标)：按下 → 平滑移动 → 抬起；意图模式只移光标到起点。"""
        if not self.hwnd:
            return False
        size = window_client_size(self.hwnd)
        if size is None or size[0] <= 0 or size[1] <= 0:
            return False
        cw, ch = size
        p1 = norm_to_screen(self.hwnd, from_cx, from_cy, cw, ch)
        p2 = norm_to_screen(self.hwnd, to_cx, to_cy, cw, ch)
        if p1 is None or p2 is None:
            return False
        self._last_pos = p1
        if self.intent:
            return set_cursor_visible(p1[0], p1[1])
        return send_left_drag(p1[0], p1[1], p2[0], p2[1], duration_ms,
                              should_abort=should_abort)

    def _drag_bg(self, from_cx, from_cy, to_cx, to_cy, duration_ms,
                 should_abort=None) -> bool:
        """后台消息拖动（仅 bg_cursor）：窗口保持静止，光标跟随轨迹后归位。

        已知实机局限：后台消息模式的拖动与单次点击在当前真机均无响应，前台模式正常。
        """
        if not self.hwnd:
            return False
        size = window_client_size(self.hwnd)
        if size is None or size[0] <= 0 or size[1] <= 0:
            return False
        cw, ch = size
        px1 = min(cw - 1, max(0, round(from_cx * cw)))
        py1 = min(ch - 1, max(0, round(from_cy * ch)))
        px2 = min(cw - 1, max(0, round(to_cx * cw)))
        py2 = min(ch - 1, max(0, round(to_cy * ch)))
        pos = norm_to_screen(self.hwnd, from_cx, from_cy, cw, ch)
        if pos is not None:
            self._last_pos = pos
        if self.intent:
            return set_cursor_visible(pos[0], pos[1]) if pos is not None else False
        return bg_drag_cursor_pos(self.hwnd, px1, py1, px2, py2, duration_ms,
                                  should_abort=should_abort)
