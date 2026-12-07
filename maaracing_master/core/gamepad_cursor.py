#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""手柄光标导航 + 确认点击（后台点击执行单元）。

由 cursor_refactor/ 的探针实现（cursor_monitor 三态识别 + approach_validate 连续 P 趋近 +
train_stick_speed 速度模型）沉淀而来，供 core.clicker 的「后台(手柄)」点击方式复用，
与「前台(鼠标)」SendInput 点击同层。**运行时不再依赖 cursor_refactor 脚本目录。**

职责：
  - 识别：签名剖面法，识别游戏内白色圆盘光标（normal / interactive 两态）。
  - 导航：以「摇杆-光标速度模型 + 闭环趋近」把光标从当前位收敛到目标像素坐标。
  - 确认：导航到位后按 A 键触发点击；（意图模式）只导航不确认，由用户自己按。

底座与手柄均依赖注入：截图帧源（WgcCapture 或回环帧）与虚拟手柄由调用方提供
（复用 controller 的 _gpad / treasures 的 capture），本模块不自建，避免手柄/截图冲突。
"""
from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from maaracing_master.core.cursor_detector import (
    detect_cursor,
    select_cursor,
)
from maaracing_master.core.logger import logger

# core 自带的摇杆-光标速度模型（cursor_refactor 标定产物，k/deadzone/resolution）。
# GamepadClicker(model_path=None) 时默认加载；数值由离线探针 cursor_refactor 标定得到。
_DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "resources" / "stick_speed_model.json"

# 趋近控制参数（从 approach_validate 迁移）
KP = 2.0             # P 增益(1/s)：v_des = KP·dist；dist=375px 时满速
LAG_S = 0.07         # 视觉反馈延迟估计(2帧≈67ms)，停靠提前量
STOP_MARGIN = 6.0    # 停靠额外余量 px
MICRO_MAG = 5000     # 微调基础幅度=最小有效幅度（硬开关死区值）
MICRO_T = 1 / 60.0   # 微调脉冲 1 帧 ≈16.7ms
MICRO_EFFECTIVE_S = 0.034  # 单次微调脉冲的有效时长（脉冲 1/60s + 游戏 ~1 帧采样拖尾）
# 距离-力度挡位：按剩余距离选杆量（每步位移 ≈ mag·k·0.034s），远挡大步减少逼近
# 次数，近挡小步防过冲；配合单步位移上限（≤剩余距离 60%）双向保险。
MICRO_GEAR_TABLE = (
    (15.0, 16000),         # 距离 ≥15px：约 13px/步
    (8.0, 10000),          # 距离 ≥8px：约 8px/步
    (0.0, MICRO_MAG),      # 其余：约 4px/步（最小有效杆量）
)
TOL = 5.0            # 最终误差容差 px（缺省中心精确微调；手柄模式按目标框 70% 放宽）
MAX_P_STEPS = 200
MAX_MICRO_STEPS = 25
MAX_P_MISS = 8       # P 趋近连续识别丢失上限（约1.8s）：超限快速失败，交外层下帧重试
MAX_MICRO_MISS = 6   # 微调连续识别丢失上限（约3s；按A后面板动画期光标可能短暂不可见）

MAX_AXIS = 32767
POS_MED_FRAMES = 3

# ---- 任务槽看门狗（P0-1）判据分层 ----
# 背景：单槽单导航器是既有契约（同一个慢导航期间点击与避让都不发生），本身不坏；
# 坏的是**无痕**——真机 2026-09-16 出现过 840 帧约 85s 零点击零避让零日志的窗口。
# 故判据分两类：异常（必须回收槽）与告警（导航在推进时不该被打断）。
SLOT_PROGRESS_STALL_S = 3.0   # 无进度上限：健康导航每步（≤0.25s）都发布进度，停滞即卡住
SLOT_OCCUPIED_WARN_S = 30.0   # 占用过久告警（只记日志，不打断——导航可能只是慢）
SLOT_MAX_OCCUPIED_S = 60.0    # 占用硬上限：超此取消（thrashing 导航；点击失败不更新指纹，
                              # 下帧自动重试，不丢状态）
SLOT_WARN_REPEAT_S = 10.0     # 同类告警重复间隔（秒）
SLOT_THREAD_RESTART_COOLDOWN_S = 5.0  # 导航线程异常退出后的重启冷却（防重启风暴）

CONFIRM_HOLD_S = 0.15         # 确认键标称按住时长（秒），press_confirm 默认值同源


# ======================================================================
#  手柄导航 + 确认点击执行器
# ======================================================================

class GamepadClicker:
    """手柄光标导航 + 确认点击（**导航线程化**）。

    接入状态：**独立引擎，不接入任何点击方式**。手柄点击方式已从 Clicker 下线
    （分派、任务槽、绑定与自愈层一并移除），当前没有生产消费者——导航点击由
    real / bg_winpos / bg_cursor 三种方式承担。要用本引擎时由需要观测或驱动游戏
    内光标的一方直接实例化，并自行承担看门狗与取消的驱动（原先由 Clicker 代转）。
    纯视觉光标识别在 core.cursor_detector，不依赖本模块。

    注入：
      - capture: 截图能力对象（提供 .screenshot()，即 core.capabilities.
        CaptureCapability）、返回 RGB ndarray 帧的 callable，或 .get_latest() 裸帧源。
      - gpad: 提供 .left_joystick(x,y)/.press_button/.release_button/.update 的手柄对象。
      - model_path: stick_speed_model.json 路径（速度模型 k / deadzone / resolution）。
    意图模式：intent 开关置位时只导航到位、不按 A 确认（由用户手动按下）。

    并发模型（2026-09-03 用户拍板：主循环拥有决策权，导航线程只拥有执行权）：
      - 独立导航线程跑 approach 闭环（33ms/步读光标+推摇杆），**主循环不再被阻塞**。
      - 任务槽/结果槽经 `_nav_lock` 保护；状态机：IDLE → submit → RUNNING →
        worker complete → DONE(结果待消费，仍 busy) → consume_result → IDLE。
      - 契约：
        1. `_result` 未消费前禁止覆盖（worker 写入前检查）。违例时记 ERROR 并丢弃
           新结果、释放任务槽——**不杀线程**：线程死了槽会被永久占用（P0-1 硬化）。
        2. `is_busy()` = 任务在跑 **或** 结果待消费（DONE 也算 busy）。
        3. 共享快照采用发布-订阅（snapshot publication）：生产线程只整体替换
           引用（last_pos/last_cands/_progress），消费线程只读，不原地修改。
        4. 取消用 `threading.Event`（abort_event），不靠跨线程改普通 bool。
        5. 光标丢失 → 结果带 `device_lost: True` → worker 回到等待态后，
           主循环 consume 时才允许重建设备（swap_gpad）。
        6. 槽的时效真源 = 任务的 `submitted_ts` 与 `_progress["ts"]`；看门狗
           （`watchdog`）是唯一消费者，不在别处另记一份占用时长。
      - vgamepad 唯一所有者是导航线程；主循环经 submit/cancel/swap_gpad 控制。
      - 槽看门狗（`watchdog`）由驱动本引擎的一方按帧调用；原先经
        `Clicker.watchdog_tick()` 代转，那条转发已随手柄点击方式下线。

    未来恢复避让层约束（真机 2026-09-14 教训）：
      1. 避让点若距当前位置 ≤ 60px（落入到位容差，如贴屏幕边界被 clamp），
         导航会判已到位而零移动空转，必须跳过；
      2. 避让闸计数（如 miss_streak）不可只依赖避让自己提交的动作清零——一旦
         被闸挡住即无法提交、计数永不清零形成永久 skip 死锁，须保留低频放行探测。
    """

    def __init__(self, capture, gpad, model_path: Path | None = None,
                 resolution: tuple[int, int] | None = None):
        self._capture = capture
        self._gpad = gpad
        self._model = self._load_model(model_path)
        self.res = tuple(self._model.get("resolution", [1282, 759])) if self._model else \
            (resolution or (1280, 720))
        self.k = self._model["k"] if self._model else 0.02
        self.deadzone = self._model["deadzone"] if self._model else 4260.0
        self._confirm_btn = None  # 确认按钮（bind 时经 set_confirm_button 注入，缺省 A）
        # 共享快照（snapshot publication：worker 整体替换，主循环只读）
        self.last_pos: tuple | None = None
        self.miss_streak = 0
        # 最近一次成功识别的时刻（monotonic）：导航空闲/结束后 PEEP 仍要标出
        # 「上次光标在哪、多久前」，没有它只能显示陈旧位却说不出新鲜度。
        self.last_pos_ts: float = 0.0
        # 识别候选快照（PEEP 诊断用，read_pos 每帧刷新）：候选按分数降序截前 8 个
        # [(x, y, score, state)]，含低于置信门槛的拒识候选；sel=选中候选下标或 None。
        self.last_cands: tuple = ()
        self.last_cand_sel: int | None = None
        self.last_cands_ts: float = 0.0  # 快照时间戳（monotonic，消费方做陈旧丢弃）
        # 最近一次确认键**实测**按住时长（ms，P1-9 取证）：导航线程写、同线程读并
        # 随结果发布；None=本次未按确认键（意图导航/未到位）
        self.last_confirm_hold_ms: int | None = None
        # ---- 任务/结果槽 + 进度快照（经 _nav_lock 保护）----
        # label：提交方给的语义标签（如鉴宝的按钮 key），只进看门狗日志——
        # 卡槽告警不说"哪个 key 被卡住"等于没说（真机 2026-09-16 的教训）。
        self._nav_lock = threading.Lock()
        self._task: dict | None = None    # {type, target, intent, tol_px, abort_event, submitted_ts, label}
        self._result: dict | None = None  # 最近完成结果（DONE 态，consume 后清空）
        self._progress = {                # 导航进度快照（PEEP 渲染用）
            "seq": 0, "stage": None, "pos": None, "target": None, "dist": None, "ts": 0.0,
        }
        # 看门狗节流/重启状态（主循环线程独占写）
        self._slot_warn_ts: dict[str, float] = {}
        self._thread_restart_ts: float = 0.0
        self._shutdown = threading.Event()
        self._nav_thread = threading.Thread(target=self._nav_loop,
                                            name="gamepad-nav", daemon=True)
        self._nav_thread.start()

    @staticmethod
    def _load_model(model_path: Path | None):
        if model_path is None:
            model_path = _DEFAULT_MODEL_PATH  # 未指定 → 尝试 core 自带标定模型
        if not model_path.is_file():
            return None
        import json
        try:
            return json.loads(model_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 —— 模型损坏回退线性估计
            return None

    # ---------- 任务/结果槽（主循环↔导航线程协议）----------

    def submit(self, target, *, intent: bool = False, tol_px: float | None = None,
               task_type: str = "click", label: str | None = None,
               budget_s: float | None = None) -> bool:
        """提交导航任务（非阻塞）。返回 True=已入队；False=槽忙/结果未消费。

        准入条件：`_task is None and _result is None`（DONE 态也算 busy）。
        label：提交方语义标签（只用于看门狗/日志），如鉴宝的按钮 key。
        budget_s：本次导航的时间预算（None=不设，由步数上限与看门狗收口）。
          避让（move）用短预算——它只需把光标挪出识别区，不该占着单槽跑到
          步数上限（真机 2026-09-16：一次避让疑似占槽 85s，期间点击与避让全停）。
        """
        with self._nav_lock:
            if self._task is not None or self._result is not None:
                return False
            self._task = {
                "type": task_type,
                "target": tuple(target),
                "intent": intent,
                "tol_px": tol_px,
                "abort_event": threading.Event(),
                # 提交时刻：看门狗据此算占用时长（槽的时效真源，不在消费方各自记）
                "submitted_ts": time.monotonic(),
                "label": label,
                "budget_s": budget_s,
            }
            return True

    def consume_result(self) -> dict | None:
        """取走最近完成结果（无则 None）。取走即清空 → 允许下一任务。"""
        with self._nav_lock:
            res = self._result
            self._result = None
            return res

    def is_busy(self) -> bool:
        """是否有任务在跑 **或** 结果待消费（DONE 态也算 busy，防止覆盖/抢占）。"""
        with self._nav_lock:
            return self._task is not None or self._result is not None

    def nav_progress(self) -> dict:
        """读最近进度快照（PEEP 渲染用）。返回副本，seq 递增=有新进展。"""
        with self._nav_lock:
            return dict(self._progress)

    # ---------- 任务槽看门狗（P0-1）----------

    def slot_diag(self) -> dict:
        """任务槽诊断快照（看门狗与日志用）：占用时长 / 进度新鲜度 / 线程存活。

        时间真源只有两处：任务的 `submitted_ts`（占用起点）与 `_progress["ts"]`
        （最近一次进展）——判据不各自记一份时长。
        """
        now = time.monotonic()
        with self._nav_lock:
            task = self._task
            prog = dict(self._progress)
            has_result = self._result is not None
        ts = task.get("submitted_ts") if task else None
        occupied_s = (now - ts) if ts else 0.0
        progress_ts = prog["ts"]
        progress_age_s = (now - progress_ts) if progress_ts else float("inf")
        # 「无进展持续时长」= now - max(提交时刻, 最近进度时刻)。
        # 不能直接拿 progress_age 当卡住判据：进度快照是**跨任务**共享的，刚提交的
        # 任务还没发布过任何进度，此时 progress_age 是上一个任务的旧时间戳（或 inf）
        # ——直接比阈值会把刚提交的正常任务判成卡住并取消。取两者较大者为基准，
        # 即「任务开始之后确实没有任何进展」的那段时长。
        silence_s = min(occupied_s, progress_age_s)
        return {
            "task": None if task is None else {
                "type": task.get("type"), "target": task.get("target"),
                "intent": bool(task.get("intent")), "label": task.get("label"),
            },
            "occupied_s": occupied_s,
            "progress_age_s": progress_age_s,
            "silence_s": silence_s,
            "progress_stage": prog.get("stage"),
            "progress_seq": prog.get("seq"),
            "has_result": has_result,
            "nav_alive": self._nav_thread.is_alive(),
        }

    def watchdog(self) -> dict | None:
        """任务槽看门狗（主循环每帧调用）：卡槽必须留痕且能恢复。命中时返回诊断 dict。

        判据分层（顺序即优先级）：
          1. 导航线程已退出但任务仍在 → 槽永久占用（无人再写 `_result`）：
             ERROR + 回收槽 + 尽力重启线程。**唯一允许旁路清 `_task` 的场合**——
             保护「结果槽不覆盖」契约的线程已经不在了，不回收即永久卡死。
          2. 无进展持续 ≥ `SLOT_PROGRESS_STALL_S`（基准 = max(提交时刻, 最近进度)）
             → 导航卡住：WARNING + cancel()（cancel 走合法释放路径：worker 退出写
             结果，主链路 consume 消化）。
          3. 占用 ≥ `SLOT_MAX_OCCUPIED_S` → 导航空耗：WARNING + cancel()。
          4. 占用 ≥ `SLOT_OCCUPIED_WARN_S` → 仅 WARNING（导航仍在推进，不打断）。

        未命中返回 None。同类告警按 `SLOT_WARN_REPEAT_S` 节流。
        """
        diag = self.slot_diag()
        task = diag["task"]
        if task is None:
            self._slot_warn_ts.clear()  # 槽空 → 节流状态归零，下次占用从第一条记起
            return None
        now = time.monotonic()
        where = (f"label={task['label']} type={task['type']} target={task['target']} "
                 f"已占 {diag['occupied_s']:.1f}s")
        if not diag["nav_alive"]:
            with self._nav_lock:
                if self._nav_thread.is_alive():
                    return None  # 竞态：线程刚活过来，交给正常路径
                self._task = None  # 线程已死：契约的当事人不在了，不回收即永久占用
            restarted = self._restart_nav_thread(now)
            if self._warn_due("dead", now):
                logger.log(
                    f"[手柄导航] 导航线程已退出但任务仍在（{where}）——槽已回收，"
                    f"线程重启{'成功' if restarted else '受冷却抑制'}；该次点击未获确认，"
                    f"由提交方下帧重试", "ERROR")
            return {**diag, "reason": "nav_thread_dead", "restarted": restarted}
        if diag["silence_s"] >= SLOT_PROGRESS_STALL_S:
            if self._warn_due("stall", now):
                logger.log(
                    f"[手柄导航] 导航进度停滞 {diag['silence_s']:.1f}s（{where}，"
                    f"进度阶段={diag['progress_stage']} seq={diag['progress_seq']}）"
                    f"——判定导航卡住，取消本次任务（提交方下帧重试）", "WARNING")
            self.cancel()
            return {**diag, "reason": "stalled"}
        if diag["occupied_s"] >= SLOT_MAX_OCCUPIED_S:
            if self._warn_due("max", now):
                logger.log(
                    f"[手柄导航] 任务槽占用 {diag['occupied_s']:.1f}s 超过硬上限 "
                    f"{SLOT_MAX_OCCUPIED_S:.0f}s（{where}）——判定导航空耗，取消本次任务"
                    f"（提交方下帧重试）", "WARNING")
            self.cancel()
            return {**diag, "reason": "occupied_too_long"}
        if diag["occupied_s"] >= SLOT_OCCUPIED_WARN_S and self._warn_due("busy", now):
            logger.log(
                f"[手柄导航] 任务槽已占用 {diag['occupied_s']:.1f}s（{where}，"
                f"导航仍在推进：{diag['progress_age_s']:.1f}s 前更新过进度）"
                f"——期间点击与避让都会被跳过", "WARNING")
            return {**diag, "reason": "occupied_warn"}
        return None

    def _warn_due(self, key: str, now: float) -> bool:
        """同类看门狗告警节流：`SLOT_WARN_REPEAT_S` 内只记一条。"""
        if now - self._slot_warn_ts.get(key, 0.0) < SLOT_WARN_REPEAT_S:
            return False
        self._slot_warn_ts[key] = now
        return True

    def _restart_nav_thread(self, now: float) -> bool:
        """重启导航线程（仅在确认其已退出后调用），带冷却防重启风暴。"""
        if self._shutdown.is_set():
            return False
        if now - self._thread_restart_ts < SLOT_THREAD_RESTART_COOLDOWN_S:
            return False
        self._thread_restart_ts = now
        self._nav_thread = threading.Thread(target=self._nav_loop,
                                            name="gamepad-nav", daemon=True)
        self._nav_thread.start()
        return True

    def cancel(self):
        """置中止标记（导航线程每步检查 abort_event）。"""
        with self._nav_lock:
            if self._task is not None:
                self._task["abort_event"].set()

    def swap_gpad(self, new_gpad):
        """替换底层手柄（重建设备后换绑）。**仅允许任务槽空闲时调用**——
        worker 已完全退出设备访问（回到等待态）才可替换，否则抛错。
        """
        with self._nav_lock:
            if self._task is not None:
                raise RuntimeError("swap_gpad: 导航任务运行中，禁止替换设备")
            self._gpad = new_gpad

    def shutdown(self):
        """停止导航线程（模块收尾调用）。置中止 + 唤醒。"""
        self._shutdown.set()
        with self._nav_lock:
            if self._task is not None:
                self._task["abort_event"].set()

    def _publish_progress(self, stage, pos=None, target=None, dist=None, ok=None,
                          done=False):
        with self._nav_lock:
            self._progress = {
                "seq": self._progress["seq"] + 1,
                "stage": stage,
                "pos": pos,
                "target": target,
                "dist": dist,
                "ok": ok,
                "done": done,
                "ts": time.monotonic(),
            }

    def _nav_loop(self):
        """导航线程主循环：等任务 → 跑闭环 → 发布结果 → 回等待态。

        **本线程绝不能死**：任务在飞而线程退出会让槽被永久占用（没有任何角色
        再去写 `_result`，主链路只能永远看到 busy）。故完成写入段不用裸 assert——
        契约1（结果未消费前禁止覆盖）违例时记 ERROR 并丢弃**本次**结果、清 `_task`，
        保留上一个待消费结果给主链路：槽仍可恢复，线程存活。
        """
        while not self._shutdown.is_set():
            with self._nav_lock:
                task = self._task
            if task is None:
                time.sleep(0.005)
                continue
            try:
                res = self._approach_sync(task)
            except Exception as e:  # noqa: BLE001 —— 导航异常不杀线程
                res = {"type": task.get("type"), "ok": False,
                       "reason": f"导航线程异常: {e!r}"}
            with self._nav_lock:
                if self._result is not None:
                    # 契约1 违例（不应发生：submit 的前置条件已排除双在飞任务）。
                    # 丢弃新结果、清任务槽，把上一个未消费结果留给主链路 → 可恢复。
                    self._task = None
                    logger.log(
                        "[手柄导航] 结果槽未消费即被覆盖（协议违例）：丢弃本次导航结果，"
                        "保留待消费结果交主链路（槽已释放）", "ERROR")
                    continue
                self._task = None
                self._result = res

    # ---------- 帧/光标 ----------

    def _frame(self) -> np.ndarray | None:
        """读一帧（三种注入形态都吃：callable / 截图能力对象 / WgcCapture 裸帧源）。

        截图能力对象这条分支（`CaptureCapability.screenshot()`）是 v4 装配的注入形态
        （原经 `Clicker.bind_gamepad(self.ctx.capture, ...)` 转入，该绑定层已下线，
        下面的说明仍按「谁直接实例化本引擎，就传哪种 capture」理解）；漏认它会让闭环
        静默拿到 None，表现为「摇杆从未推出 + PEEP 无光标内容」却被判成
        device_lost（2026-09-10）。
        """
        cap: Any = self._capture  # 注入形态三选一（callable / 截图能力对象 / 裸帧源），无统一协议
        if callable(cap):
            # callable() 守卫会把 Any 收窄为「返回 object 的可调用」，帧类型只能由约定保证
            return cap()  # pyright: ignore[reportReturnType]
        shot: Any = getattr(cap, "screenshot", None)
        if shot is not None:
            return shot()
        getter: Any = getattr(cap, "get_latest", None)
        if getter is not None:
            frame, *_ = getter()
            return frame
        return None

    def read_pos(self, n: int = POS_MED_FRAMES, timeout: float = 1.0) -> tuple | None:
        """读当前光标位置（带跨帧连续性先验）。

        detect_cursor 本身无状态（每帧独立识别）：光标接近按钮时，按钮上的白色
        高亮元素（hover 态图标/圆点）签名分可能反超真光标，无先验时闭环会追着
        假候选跑（"快到目标突然飞走"）。连续性由 select_cursor(last_pos,
        miss_streak) 保护：last_pos 附近(≤JUMP_DIST)候选优先；无附近候选时要求
        ≥JUMP_MIN_SCORE 高分才接受位置跳变——等价 cursor_monitor 时代的
        "假光标跨帧对比"防拉飞机制（迁移时先验断线，此处接回）。
        """
        hist = []
        t0 = time.perf_counter()
        while len(hist) < n and time.perf_counter() - t0 < timeout:
            frame = self._frame()
            if frame is not None:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGRA2RGB) if frame.shape[2] == 4 else frame
                targets, _top = detect_cursor(rgb)
                sel = select_cursor(targets, self.last_pos, self.miss_streak)
                # 候选快照（PEEP 诊断）：分数降序前 8 个（含拒识低分候选）+ 选中下标。
                # tuple 整体替换（snapshot publication：生产线程只整体替换引用）
                self.last_cands = tuple((t.pos[0], t.pos[1], t.score, t.state)
                                        for t in targets[:8])
                self.last_cand_sel = next(
                    (i for i, t in enumerate(targets[:8]) if t is sel), None)
                self.last_cands_ts = time.monotonic()
                if sel is not None:
                    hist.append(sel.pos)
                    continue
            time.sleep(0.02)
        if not hist:
            self.miss_streak += 1  # 连续失踪计数：≥MISS_STREAK_RESET 后先验失效重信任最高分
            return None
        hist.sort()
        pos = hist[len(hist) // 2]
        self.last_pos = pos
        self.last_pos_ts = time.monotonic()
        self.miss_streak = 0
        return pos

    # ---------- 摇杆 ----------

    def _speed(self, mag: int) -> float:
        return self.k * mag if mag >= self.deadzone else 0.0

    def set_stick(self, mag: int, dir_xy: tuple):
        dx, dy = dir_xy
        self._gpad.left_joystick(x_value=int(round(dx * mag)),
                                 y_value=int(round(-dy * mag)))
        gpad_update(self._gpad)

    def stick_zero(self):
        self._gpad.left_joystick(x_value=0, y_value=0)
        gpad_update(self._gpad)

    @property
    def confirm_button(self):
        """当前确认按钮对象；未注入时的默认值。"""
        return self._confirm_btn

    def set_confirm_button(self, button):
        """注入确认按钮对象（如 vg.XUSB_BUTTON.XUSB_GAMEPAD_A）。"""
        self._confirm_btn = button

    def press_confirm(self, button=None, duration: float = CONFIRM_HOLD_S):
        """按确认按钮触发点击（后台点击的「确认」动作）。

        button 为手柄按钮对象（如 vg.XUSB_BUTTON.XUSB_GAMEPAD_A）；为 None 时默认用 A。
        **实测按住时长**记进 `last_confirm_hold_ms`（P1-9）：标称 150ms 与实际按下
        时长会因调度负载而不同，而「游戏没收这次按键」的判据正是它——只记标称值
        等于把待查变量写成了常量（真机 2026-09-16 ③(a) 因此无法定论）。
        """
        try:
            from maaracing_master.core.vgamepad_lazy import vg
            default_btn = vg.XUSB_BUTTON.XUSB_GAMEPAD_A
        except Exception:  # noqa: BLE001 —— 无手柄驱动时确认按钮不可用
            default_btn = None
        btn = button if button is not None else (self._confirm_btn or default_btn)
        if btn is None:
            return False
        self._gpad.press_button(btn)
        gpad_update(self._gpad)
        t_press = time.perf_counter()
        time.sleep(duration)
        self._gpad.release_button(btn)
        gpad_update(self._gpad)
        self.last_confirm_hold_ms = int((time.perf_counter() - t_press) * 1000)
        return True

    def _aborted_evt(self, abort_event: threading.Event | None) -> bool:
        """中止检查（导航各循环每 tick 调用，导航线程内执行）。

        abort_event 置位（cancel/shutdown）时立即摇杆归中，返回 True 表示应中止。
        背景：导航已线程化，但「停止」必须仍即时生效——模块停止走
        shutdown/cancel 置位 Event，worker 每步检查后快速退出，不拖满导航自然结束。
        """
        if abort_event is not None and abort_event.is_set():
            self.stick_zero()
            return True
        return False

    # ---------- 趋近 ----------

    def _phase_p(self, target, abort_event: threading.Event | None = None,
                 tol_px: float | None = None,
                 deadline_mono: float | None = None) -> dict:
        """P 闭环趋近（33ms/步）：读到光标后再推摇杆。

        自举死锁限制：本阶段先 `read_pos` 再 `set_stick`，拿到位置前不发任何
        手柄输入（只有丢失收尾的 `stick_zero`）。若游戏需要收到手柄输入才绘制
        光标或切到手柄 UI，本循环无法自举，后续重试也只是无新输入的纯重复。
        """
        n_frames = 0
        miss = 0
        mag = 0
        last_pos = None
        overshoot_flip = 0
        while n_frames < MAX_P_STEPS:
            if self._aborted_evt(abort_event):
                return {"p_frames": n_frames, "osc_flip": overshoot_flip, "aborted": True}
            if deadline_mono is not None and time.monotonic() >= deadline_mono:
                # 预算耗尽：与中止同路收尾（摇杆必须归零，否则残余杆量让光标漂飞）
                self.stick_zero()
                return {"p_frames": n_frames, "osc_flip": overshoot_flip,
                        "budget_exhausted": True}
            pos = self.read_pos(1, timeout=0.2)
            if pos is None:
                # 连续丢失计入独立上限（不占 n_frames）：超限快速失败返回 lost，
                # 由 approach → 结果槽 → 主循环 consume → 指纹不更新 → 下帧重试。
                # 无上限的 continue 会在光标持续不可见时无限空转（重试机制空洞）。
                miss += 1
                self._publish_progress(stage="p", pos=None, target=target)
                if miss > MAX_P_MISS:
                    # lost 路径不经过循环末尾的 stick_zero：先归零摇杆再快速
                    # 失败，否则残余杆量会让光标持续漂飞（自愈重建雪上加霜）
                    self.stick_zero()
                    return {"p_frames": n_frames, "osc_flip": overshoot_flip, "lost": True}
                time.sleep(0.02)
                continue
            miss = 0
            n_frames += 1
            dx, dy = target[0] - pos[0], target[1] - pos[1]
            dist = math.hypot(dx, dy)
            self._publish_progress(stage="p", pos=pos, target=target, dist=dist)
            cur_speed = self._speed(mag)
            stop_dist = cur_speed * LAG_S + STOP_MARGIN
            if tol_px is not None:
                # 已进入按 A 容差（目标框中心 70% 区）→ 提前停止趋近，交 micro
                # 即刻按 A。意图目标仍是按钮正中心，此处只是"足够近就不再挪"。
                stop_dist = max(stop_dist, tol_px)
            if dist <= stop_dist:
                break
            if last_pos is not None:
                d_before = math.hypot(last_pos[0] - target[0], last_pos[1] - target[1])
                if d_before < dist:
                    overshoot_flip += 1
            last_pos = pos
            v_des = KP * dist
            mag = int(max(self.deadzone, min(MAX_AXIS, v_des / self.k))) \
                if self.k else 0
            if dist < 1e-6:
                break
            self.set_stick(mag, (dx / dist, dy / dist))
            time.sleep(0.033)
        self.stick_zero()
        return {"p_frames": n_frames, "osc_flip": overshoot_flip}

    def _phase_micro(self, target, abort_event: threading.Event | None = None,
                     tol_px: float | None = None,
                     deadline_mono: float | None = None) -> dict:
        # 按 A 容差：调用方提供 tol_px（目标框中心 70% 区域半径）时放宽，
        # 缺省用 TOL（中心 5px 精确微调）
        tol = tol_px if tol_px is not None else TOL
        time.sleep(0.1)
        micro_steps = 0
        miss = 0
        while micro_steps < MAX_MICRO_STEPS:
            if self._aborted_evt(abort_event):
                return {"micro_steps": micro_steps, "err": None, "ok": False, "aborted": True}
            if deadline_mono is not None and time.monotonic() >= deadline_mono:
                self.stick_zero()
                return {"micro_steps": micro_steps, "err": None, "ok": False,
                        "budget_exhausted": True}
            pos = self.read_pos(3, timeout=0.5)
            if pos is None:
                # 连续丢失独立计数（不占 micro_steps）：超限快速失败交外层重试，
                # 防止光标持续不可见（如按 A 后面板动画期）时无限空转
                miss += 1
                self._publish_progress(stage="micro", pos=None, target=target)
                if miss > MAX_MICRO_MISS:
                    return {"micro_steps": micro_steps, "err": None, "ok": False, "lost": True}
                time.sleep(0.02)
                continue
            miss = 0
            dx, dy = target[0] - pos[0], target[1] - pos[1]
            dist = math.hypot(dx, dy)
            self._publish_progress(stage="micro", pos=pos, target=target, dist=dist)
            if dist <= tol:
                return {"micro_steps": micro_steps, "err": dist, "ok": True}
            if abs(dx) < 2.0:
                ux, uy = 0.0, (1.0 if dy > 0 else -1.0)
            elif abs(dy) < 2.0:
                ux, uy = (1.0 if dx > 0 else -1.0), 0.0
            else:
                ux, uy = dx / dist, dy / dist
            # 距离-力度挡位：远挡大步减少逼近次数；单步位移上限 = 剩余距离 60%
            # （mag ≤ 0.6·dist / (k·有效时长)），速度模型偏差下也不会来回振荡；
            # 下限 clamp 到最小有效杆量（低于死区推不动）。
            gear_mag = max(m for th, m in MICRO_GEAR_TABLE if dist >= th)
            cap = int(0.6 * dist / (self.k * MICRO_EFFECTIVE_S)) if self.k else gear_mag
            step_mag = max(MICRO_MAG, min(gear_mag, cap))
            self.set_stick(step_mag, (ux, uy))
            time.sleep(MICRO_T)
            self.stick_zero()
            time.sleep(0.06)
            micro_steps += 1
        pos = self.read_pos(3)
        err = math.hypot(target[0] - pos[0], target[1] - pos[1]) if pos else float("nan")
        return {"micro_steps": micro_steps, "err": err, "ok": False}

    def _approach_sync(self, task: dict) -> dict:
        """导航闭环执行体（**导航线程内运行**）。

        task：submit 时的任务字典 {type, target, intent, tol_px, abort_event,
              submitted_ts, label, budget_s}。
        同步跑完 P 趋近 + 微调 +（非意图）按 A；进度经 _publish_progress 发布，
        中止经 abort_event（cancel/shutdown 置位）即时生效；budget_s 给出时，
        超预算即摇杆归零收尾（reason/`budget_exhausted` 标出，交提交方下次判定）。
        光标丢失（lost）快速失败返回 device_lost=True —— 由主循环 consume 后
        累计并触发设备重建（worker 已回到等待态，重建不冲突）。
        """
        target = tuple(task["target"])
        intent = bool(task.get("intent"))
        tol_px = task.get("tol_px")
        abort_event = task.get("abort_event")
        budget_s = task.get("budget_s")
        # 预算以**提交时刻**为起点（不是本轮执行起点）：槽的占用时长即预算口径，
        # 排队/调度延迟不得变成「额外的导航时间」。
        submitted_ts = task.get("submitted_ts")
        deadline_mono = (submitted_ts + budget_s) if (budget_s and submitted_ts) else None
        if self._aborted_evt(abort_event):
            return {"type": task.get("type"), "target": list(target),
                    "ok": False, "reason": "aborted"}
        if deadline_mono is not None and time.monotonic() >= deadline_mono:
            self.stick_zero()
            return {"type": task.get("type"), "target": list(target), "ok": False,
                    "reason": f"导航预算耗尽（{budget_s:.1f}s）", "budget_exhausted": True}
        t0 = time.perf_counter()
        self._publish_progress(stage="start", pos=self.last_pos, target=target)
        p = self._phase_p(target, abort_event, tol_px=tol_px, deadline_mono=deadline_mono)
        if p.get("aborted"):
            self._publish_progress(stage="abort", pos=None, target=target, done=True)
            return {"type": task.get("type"), "target": list(target), **p,
                    "ok": False, "reason": "aborted"}
        if p.get("budget_exhausted"):
            self._publish_progress(stage="budget", pos=None, target=target, done=True)
            logger.log(
                f"[手柄导航] {task.get('type')} 导航预算耗尽（{budget_s:.1f}s，"
                f"label={task.get('label')}）：P 趋近未到位即收尾，交提交方下次判定",
                "DEBUG")
            return {"type": task.get("type"), "target": list(target), **p,
                    "ok": False, "reason": f"导航预算耗尽（{budget_s:.1f}s）",
                    "budget_exhausted": True}
        if p.get("lost"):
            # 光标持续不可见：快速失败 → 主循环 consume 后累计丢失 + 重建设备
            self._publish_progress(stage="lost", pos=None, target=target, done=True)
            return {"type": task.get("type"), "target": list(target), **p,
                    "ok": False, "reason": "光标丢失", "device_lost": True}
        m = self._phase_micro(target, abort_event, tol_px=tol_px,
                              deadline_mono=deadline_mono)
        if m.get("aborted"):
            self._publish_progress(stage="abort", pos=None, target=target, done=True)
            return {"type": task.get("type"), "target": list(target), **m,
                    "ok": False, "reason": "aborted"}
        if m.get("budget_exhausted"):
            self._publish_progress(stage="budget", pos=None, target=target, done=True)
            logger.log(
                f"[手柄导航] {task.get('type')} 导航预算耗尽（{budget_s:.1f}s，"
                f"label={task.get('label')}）：微调未收敛即收尾，交提交方下次判定",
                "DEBUG")
            return {"type": task.get("type"), "target": list(target), **m,
                    "ok": False, "reason": f"导航预算耗尽（{budget_s:.1f}s）",
                    "budget_exhausted": True}
        dt = time.perf_counter() - t0
        ok = m.get("ok", False)
        self._publish_progress(stage="done", pos=None, target=target, ok=ok)
        self.last_confirm_hold_ms = None
        confirmed = False
        if ok and not intent:
            confirmed = bool(self.press_confirm())
        return {"type": task.get("type"), "target": list(target), **p, **m,
                "total_s": round(dt, 2), "ok": ok,
                # 取证字段（P1-9）：到位误差 `err` 由 _phase_micro 给出（px，None=未测），
                # 下面两项说清「按 A 到底按了多久」——落点没到 vs 游戏不收键靠它们区分
                "confirmed": confirmed,
                "confirm_ms": self.last_confirm_hold_ms}

    def approach(self, target: tuple, intent: bool = False,
                 on_progress: Callable | None = None,
                 should_abort: Callable | None = None,
                 tol_px: float | None = None) -> dict:
        """同步兼容壳（已弃用）：submit + 自旋 consume_result，语义与旧 approach 一致。

        仅供外部同步调用方（本项目已改 submit/consume 异步协议）。
        内部走导航线程执行，on_progress/should_abort 参数已不生效——进度读
        nav_progress()，中止走 cancel()。
        """
        if not self.submit(target, intent=intent, tol_px=tol_px, task_type="click"):
            return {"ok": False, "reason": "busy"}
        if should_abort is not None and should_abort():
            self.cancel()
        while True:
            res = self.consume_result()
            if res is not None:
                return res
            if should_abort is not None and should_abort():
                self.cancel()
            time.sleep(0.02)


def gpad_update(gpad):
    """手柄 update 兼容包装（XInput 物理手柄无 update 方法时静默跳过）。"""
    upd = getattr(gpad, "update", None)
    if upd is not None:
        upd()