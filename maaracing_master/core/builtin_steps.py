#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置步骤：不依赖任何插件、由宿主直接执行的任务项。

**为什么不是活动模块**：活动模块的契约是「阶段 / 断点 / 有效期 / 性能行 / 自带资源」，
启动与关闭游戏一样都没有。硬塞进活动模块会得到零阶段的空壳，还会让任务卡上出现
永远空着的阶段进度。步骤只需要两件事：**跑一次**、**可被停止**。

**也不是插件**：进程启停不属于任何玩法，它是平台对"游戏"这个对象的操作。插件反过来
操纵宿主窗口句柄会把分层方向拧反。

步骤与活动模块共用同一条任务列表：前端表现完全一致（同样的卡、同样的拖拽与勾选），
只是步骤没有细分阶段、配置面板由宿主自己渲染。

**启动链**：「启动游戏」的完成判据不是"窗口出现"，而是"游戏被交付到可
用状态"。真源住 `core/resources/startup/`，由本步骤显式加载——不放进
`core/resources/pipeline/`，那个目录会被所有模块的导航图自动并入。资源需求由本步骤
自己声明（`required_resources`），业务结果由本步骤自己判定，两者不互相推导。
进程启停走 `core/game_process.py`，不走 MaaFW `StartApp`/`StopApp`（5.12.3 在
`Win32Controller` 上为空实现、`WgcapController` 仅占位）。

**配置面只放用户可决项**（准入规则：新增配置项前先答「这是用户能决定的事吗」，
答不出就不进面板）：怎么起进程、起不来时怎么办、窗口怎么认，这些是步骤
自己的实现，不进面板；面板上留路径、参数、自动更新开关与两个时限。
"""

from __future__ import annotations

import inspect
import os
import shlex
import time
from pathlib import Path

from maaracing_master.core import game_process

_CORE_RES_DIR = Path(__file__).resolve().parent / "resources"
STARTUP_PIPELINE = _CORE_RES_DIR / "startup" / "pipeline.json"
STARTUP_IMAGE_DIR = _CORE_RES_DIR / "startup" / "image"
STARTUP_ENTRY = "startup.boot"
STARTUP_DONE = "startup.done"
# 可复用的「任意大厅 → 赛车大厅」归一入口：业务模块启动时先跑它，再进自己的图。
STARTUP_HALL_NORMALIZE = "startup.hall.normalize"
STARTUP_HALL_NORMALIZE_S = 60.0
# 补丁日首启的「计划内重启」终点：认出提示并点「确认」的节点自己就是图的终点，
# 由步骤接续重拉，不是「到大厅」的终点（图上标 _end，含义是「本图就这么正常结束」）。
STARTUP_RESTART = "startup.restart.confirm"
# 游戏内资源检查/合并等待节点：命中后放宽硬上限到启动器补丁等待参数（_PATCH_TIMEOUT_S）。
STARTUP_UPDATING = "startup.loading.updating"


class BuiltinStep:
    """内置步骤契约：一个 id、一份配置面、一次执行。"""

    ID = ""
    NAME = ""
    # 配置面（键 → 默认值）。与活动模块的 DEFAULT_MODULE_CONFIG 同语义：
    # 既是 GUI 回填初值的来源，也是持久化白名单。
    DEFAULT_CONFIG: dict = {}
    # 封面的文件名（相对 core/resources/，如 "cover_launch_game.jpg"）。
    # 与 ActivityModule.COVER 同语义：只声明，不声明磁盘位置（解析在 core/covers.py）。
    # 步骤属于核心，所以图放核心资源目录，而不是某个插件的 resources/。
    COVER: str = ""

    def __init__(self, app, grp=None):
        self.app = app  # MaaRacingMasterController（宿主）
        self.grp = grp  # 本步骤的日志组（connect / 采集等宿主行挂到这里）
        # 业务结果：completed / skipped / stopped / failed。
        # 与导航结局（reached/stopped/deadline/...）分层——`skipped` 这类业务判定
        # 不能由导航层产生，因为 intent 模式下根本不会建图。
        self.last_outcome: str = "failed"

    @classmethod
    def required_capabilities(cls, config: dict | None = None) -> frozenset[str]:
        """步骤不依赖任何可选能力（不需要截图/手柄），恒为空集。"""
        return frozenset()

    def required_resources(self, config: dict) -> frozenset[str]:
        """本次执行需要宿主准备哪些资源（game_link / wgc_capture / gamepad）。

        空集 = 不建立任何游戏链路。**只回答"要不要准备资源"**，不决定业务结果：
        仅显示意图既不建链路，也不算完成。
        """
        return frozenset()

    def run(self, config: dict, stop_event, log, session) -> bool:
        """执行一次。返回 True = 正常完成；False = 未完成（会被判为失败并中止整轮）。

        session：`StepSession`，会话独占导航图、宿主资源归控制器。不需要重资源的
        步骤可以完全不碰它。
        """
        raise NotImplementedError


class LaunchGameStep(BuiltinStep):
    """启动游戏：拉起游戏主程序，再一路导航到可交付的大厅状态。"""

    ID = "launch_game"
    NAME = "启动游戏"
    COVER = "cover_launch_game.jpg"
    DEFAULT_CONFIG = {
        "path": "",                                   # 空 = 从启动器配置自动探测
        "args": " ".join(game_process.DEFAULT_ARGS),  # 与官方启动器实测命令行一致
        "timeout_s": 120,                             # 等游戏窗口的上限
        "hall_timeout_s": 300,                        # 进入大厅的总时限
        # 发现更新时自动通过官方启动器完成补丁（代点「更新游戏」并等装好）；
        # 关闭时发现更新则留下启动器页面、本轮干净收停（结局 needs_update）。
        "auto_update": False,
    }

    def _resolve_exe(self, cfg: dict, log) -> Path | None:
        raw = str(cfg.get("path") or "").strip()
        if raw:
            exe = Path(raw.strip('"'))
            if exe.is_file():
                return exe
            log(f"指定的程序不存在: {exe}，改从启动器配置探测", "WARNING")
        exe = game_process.detect_game_exe()
        return exe

    _patch_day = False  # 本轮闸门是否真的装过补丁（run() 每轮重置；直接调 _enter_hall 时按平常日）

    def _hall_enabled(self) -> bool:
        """本次是否要执行大厅链路。资源声明与结果判定共用这一个判据，防两处漂移。"""
        return not self.app.intent_mode

    def required_resources(self, cfg: dict) -> frozenset[str]:
        if not self._hall_enabled():
            return frozenset()
        return frozenset({"game_link", "wgc_capture"})

    def run(self, config: dict, stop_event, log, session) -> bool:
        cfg = {**self.DEFAULT_CONFIG, **(config or {})}
        exe = self._resolve_exe(cfg, log)
        timeout_s = float(cfg.get("timeout_s") or 120)
        self._patch_day = False  # 本轮闸门是否真的装过补丁（决定大厅预算，见 _enter_hall）

        if not self._ensure_window(cfg, exe, timeout_s, stop_event, log):
            # 结局已被具体路径写明（needs_update / launcher_update / stopped）时不再兜底改写
            if self.last_outcome not in ("needs_update", "launcher_update", "stopped"):
                self.last_outcome = "failed"
            return False

        if not self._hall_enabled():
            _report_log(log, "仅显示意图，跳过进入大厅", "WARNING")
            self.last_outcome = "skipped"
            return True

        return self._enter_hall(session, float(cfg.get("hall_timeout_s") or 300),
                                stop_event, log, cfg=cfg, exe=exe)

    def _ensure_window(self, cfg: dict, exe: Path | None, timeout_s: float,
                       stop_event, log) -> bool:
        """把游戏窗口准备好并交给连接层。返回 False = 窗口没拿到。

        定位顺序：**已在运行的游戏窗口 → 已运行的游戏进程 → 启动器闸门/直启**。
        第一条不依赖安装路径：玩家手动起的游戏、启动器配置读不到时，进程名仍认得
        出窗口，不能因为「找不到路径」就直接失败——那会把「已在运行就接管」这条
        链顶掉（启动器闸门并入后出现过这个回归）。
        """
        t0 = time.monotonic()
        running = game_process.find_window_by_process()
        if running:
            log("游戏已在运行，跳过启动")
            hwnd = running
        elif exe is not None and game_process.game_running(exe.name):
            # 检查无从谈起：在跑的这版就是玩家此刻的版本，动它反而添乱
            log("游戏已在运行，跳过启动")
            hwnd = game_process.find_window_by_exe(exe.name)
            if not hwnd:
                # 进程在但窗口还没出（刚双击完、还在加载）：等一轮再交给连接层，
                # 否则下一步只报「链路建立失败」，看不出真因是没有窗口。
                hwnd = game_process.wait_for_window(exe.name, timeout_s, stop_event)
        elif exe is None:
            _report_log(
                log,
                "未能定位游戏主程序：请填写程序路径，或先用官方启动器安装一次游戏",
                "ERROR",
            )
            return False
        else:
            verdict = self._launcher_gate(cfg, exe, stop_event, log)
            # 闸门真装过补丁 = 客户端合并完会弹「本次更新需要重启」，那一轮要多跑
            # 一整段启动（首启装载 + 重启 + 二次启动），大厅预算按补丁日放大。
            self._patch_day = verdict in ("updated", "updated_game")
            if verdict == "needs_update":
                self.last_outcome = "needs_update"
                return False
            if verdict == "launcher_self_update":
                # 启动器自身要更新：同样留页面交人工，但文案与动作不同（重试没用）
                self.last_outcome = "launcher_update"
                return False
            if verdict == "check_failed":
                # 检查没得出结论不是「按设计收停」：按失败收，壳侧才会发通知
                self.last_outcome = "failed"
                return False
            if verdict == "stopped":
                self.last_outcome = "stopped"
                return False
            if verdict == "updated_game":
                # 启动器已经把游戏拉起来了：不直启第二份，等窗口出现直接接管
                hwnd = game_process.wait_for_window(exe.name, timeout_s, stop_event)
            else:
                hwnd = self._launch_and_wait(cfg, exe, timeout_s, stop_event, log)

        if stop_event is not None and stop_event.is_set():
            _report_log(log, "已停止，放弃等待游戏窗口", "WARNING")
            return False
        if not hwnd:
            diag = _diagnose(exe) if exe is not None else "可执行文件路径未知"
            _report_log(log, f"{timeout_s:.0f}s 内未等到游戏窗口；{diag}", "ERROR")
            return False

        self.app.adopt_window(hwnd)
        log(f"已找到游戏窗口 (hWnd={hwnd})，用时 {time.monotonic() - t0:.0f}s")
        return True

    # ------------------------------------------------------------------
    # 启动器版本检查闸门（事实与判据来自 2026-11-22 实测；探针随实验退役、
    # 未进 master，条件与读数见下；本程序不碰更新服务器，联网的只有启动器自己）
    # ------------------------------------------------------------------

    _CHECK_WAIT_S = 20.0             # 比对结论落地时限（实测 5-6.4s，留余量）
    _LAUNCHER_WINDOW_WAIT_S = 25.0   # 代点前等启动器主窗口（实测 ~9s 出窗）
    _PATCH_TIMEOUT_S = 1800.0        # 补丁下载+安装的总时限
    # 无进展窗口（启动链专用）：画面不更新且认不出任何已知页面超过这个时长就判死。
    # 依据 2026-12-02 补丁日实测：正常装载/合并期间画面一直在动（最长静止 2.5s），
    # 冻住是少数情形；30s 留了一个数量级余量，慢装载不会被误杀。
    _STALL_WINDOW_S = 30.0
    # 补丁日硬上限：实测首段（等窗→装载→重启提示）已用 265s，300s 只剩 33s；
    # 补丁日还要再跑「重启 + 二次启动」，所以按三段合并给预算，平常日不变。
    _PATCH_DAY_BUDGET_S = 900.0
    # 点掉重启提示后等旧进程退出：实测 RequestExit 后 ~2s 采集就断开，
    # 60s 是给「退出慢/残留进程」的余量，不是正常耗时。
    _RESTART_EXIT_WAIT_S = 60.0

    def _launcher_gate(self, cfg: dict, exe: Path, stop_event, log) -> str:
        """启动前置：拉官方启动器做版本检查，按结论分流。

        壳以管理员运行（app.manifest requireAdministrator），拉起同样要求管理员的
        启动器零 UAC，检查每次启动都做、不做缓存。返回 fresh=可直启 /
        updated=补丁刚装好 / updated_game=启动器已代拉游戏 /
        needs_update=发现更新但未开自动更新，留启动器页面待人工（本轮干净收停）/
        launcher_self_update=启动器自身版本过旧，它不会产出补丁清单（留启动器页面
        待人工点「启动器更新」，本轮按需人工处理收）/
        check_failed=检查没得出结论或代点更新失败，留启动器页面待人工（按失败收）/
        unavailable=检查不可用（跳过，不影响直启）/ stopped=被停止。
        """
        if os.environ.get("MAARM_APP_LAUNCHER_CHECK", "").strip().lower() in (
                "0", "off", "false"):
            return "unavailable"
        launcher = game_process.detect_launcher_exe()
        if launcher is None:
            log("未找到官方启动器，跳过版本检查，沿用直启", "WARNING")
            return "unavailable"
        if game_process.game_running(launcher.name):
            # 玩家先手动开了启动器：再拉的那份不写本轮日志（真机 2026-11-25 复现：
            # 启动器已在运行时版本检查必然超时），日志增量里等不到结论。
            # 先关掉再重拉一份，新会话的日志才能被本轮读到。
            log("官方启动器已在运行，先关闭再重拉，刷新日志后做版本检查…", "WARNING")
            if game_process.close_launcher() == "left_running":
                log("启动器无法由本程序关闭（权限不足），跳过版本检查沿用直启",
                    "WARNING")
                return "unavailable"
            if stop_event is not None and stop_event.is_set():
                return "stopped"
        log("拉起官方启动器做版本检查（无更新时会在它出窗前静默关闭）…")
        # 游标必须在拉起之前取：启动器可能在拉起函数返回前就写完版本行与自更新
        # 状态行（实测自更新路径 <1.5s 出结论），晚取就被当成旧日志，白等满窗口。
        cursor = game_process.launcher_log_cursor()
        if not game_process.spawn_launcher(launcher):
            log("启动器拉起失败（管理员授权被拒？），跳过检查沿用直启", "WARNING")
            return "unavailable"
        result = game_process.wait_launcher_check(
            stop_event, timeout_s=self._CHECK_WAIT_S, cursor=cursor)
        if stop_event is not None and stop_event.is_set():
            game_process.close_launcher()
            return "stopped"
        if result is None:
            # 结论没按期落地：窗口可能已经在路上，不硬关，留给人处理。
            # 检查本身没完成不是「按设计收停」，按失败收（壳侧会发通知）
            _report_log(log, "版本检查未按期出结果，保留启动器页面交人工处理", "ERROR")
            return "check_failed"
        kind = result.get("kind") or "patch_list"
        if kind == "launcher_self_update":
            remote = result.get("remote") or "?"
            local = result.get("local") or "?"
            # 这不是我们等得不够久：启动器进了自更新状态就不会产出补丁清单。
            # 只在启动器里点它自己的更新按钮才算往前走，所以留页面并说清楚动作。
            _report_log(
                log,
                f"启动器自身需要更新（{local} → {remote}）："
                "请在启动器右下角点「启动器更新」后再运行",
                "WARNING",
            )
            return "launcher_self_update"
        if kind == "patch_list_failed":
            _report_log(
                log,
                "补丁清单取不到（网络或服务端拒绝连接）：启动器页面已保留，请稍后重试",
                "ERROR",
            )
            return "check_failed"
        if not result["update_needed"]:
            if game_process.close_launcher() == "left_running":
                _report_log(log, "启动器无法由本程序关闭（权限不足），请手动关闭", "WARNING")
            log(f"版本比对一致（{result['files']} 个文件），无需更新，继续直启")
            return "fresh"
        size_mb = result["size"] / 1e6
        if not bool(cfg.get("auto_update")):
            _report_log(
                log,
                f"游戏需要更新（约 {size_mb:.0f} MB）：请在启动器内点「更新游戏」，完成后重跑",
                "WARNING",
            )
            return "needs_update"
        log(f"游戏需要更新（约 {size_mb:.0f} MB），已开启自动更新：等启动器出窗后"
            "代点「更新游戏」…")
        hwnd = game_process.wait_for_window(game_process.LAUNCHER_EXE_NAME,
                                            self._LAUNCHER_WINDOW_WAIT_S, stop_event)
        if stop_event is not None and stop_event.is_set():
            return "stopped"
        if not hwnd:
            _report_log(log, "启动器主窗口未出现，无法代点更新，请手动操作", "ERROR")
            return "check_failed"
        if not game_process.click_launcher_update_button(hwnd):
            _report_log(log, "更新按钮点击投递失败，请手动点击「更新游戏」", "ERROR")
            return "check_failed"
        log("已投递「更新游戏」点击；若启动器迟迟未开始下载，请手动补点一次")
        outcome = game_process.wait_launcher_ready(stop_event, self._PATCH_TIMEOUT_S, log)
        if stop_event is not None and stop_event.is_set():
            _report_log(log, "已停止，补丁流程交给启动器自行收尾", "WARNING")
            return "stopped"
        if outcome == "ready":
            if game_process.close_launcher() == "left_running":
                _report_log(log, "补丁已装好，启动器无法由本程序关闭（权限不足），请手动关闭",
                            "WARNING")
            else:
                log("补丁安装完成，已关闭启动器")
            return "updated"
        if outcome == "game_started":
            log("启动器自行拉起了游戏，改走接管现有窗口")
            return "updated_game"
        _report_log(log, f"{self._PATCH_TIMEOUT_S:.0f}s 内补丁未完成，请手动处理启动器",
                    "ERROR")
        return "check_failed"

    def _launch_and_wait(self, cfg: dict, exe: Path, timeout_s: float,
                         stop_event, log, deadline_at: float | None = None) -> int:
        """直启主程序并等窗口；超时改走官方启动器再等一轮。返回 hwnd（0 = 没拿到）。

        启动器已在运行时不再拉第二份（单实例，新进程不写日志也不出主窗口）：
        提示玩家在其中点「启动游戏」，本步骤继续等窗口。

        `deadline_at`：本段可用的绝对截止时间（补丁日第二程传整轮预算）。直启与
        启动器回退**共用这一份**，每次动作前先看停止信号与剩余预算——否则两段各
        等满 timeout_s，补丁日的硬上限会被这一段悄悄翻倍突破。
        """
        if deadline_at is None:
            deadline_at = time.monotonic() + max(1.0, float(timeout_s))

        def _remaining() -> float:
            return max(0.0, deadline_at - time.monotonic())

        if stop_event is not None and stop_event.is_set():
            _report_log(log, "已停止，不再拉起游戏", "WARNING")
            return 0
        if _remaining() <= 0:
            _report_log(log, "预算已用尽，不再拉起游戏", "ERROR")
            return 0
        args = _split_args(str(cfg.get("args") or ""))
        try:
            proc = game_process.spawn(exe, args)
        except OSError as exc:
            _report_log(log, f"启动失败: {exc}", "ERROR")
            return 0
        wait_s = min(float(timeout_s), _remaining())
        log(f"已拉起 {exe.name} (pid={proc.pid})，等待游戏窗口（最长 {wait_s:.0f}s）…")

        hwnd = game_process.wait_for_window(exe.name, wait_s, stop_event)
        if hwnd:
            return hwnd
        if stop_event is not None and stop_event.is_set():
            _report_log(log, "已停止，不再回退到启动器", "WARNING")
            return 0
        if _remaining() <= 0:
            _report_log(log, "等窗口预算用尽，不再回退到启动器", "ERROR")
            return 0
        # 直启失败重试一跳：启动器要求管理员权限，裸 Popen 会 740（实测），
        # 走 spawn_launcher 的提权路径；闸门已经查过更新时这里多半只是兜底
        launcher = game_process.detect_launcher_exe()
        if launcher is None:
            log("未找到官方启动器，无法回退", "WARNING")
        else:
            if game_process.game_running(launcher.name):
                _report_log(log, "官方启动器已在运行，请在其中点「启动游戏」", "WARNING")
            else:
                log(f"等窗口超时，改走官方启动器（会先做版本校验与更新）: {launcher}")
                if not game_process.spawn_launcher(launcher):
                    _report_log(log, "启动器拉起失败（管理员授权被拒？）", "ERROR")
            wait_s = min(float(timeout_s), _remaining())
            hwnd = game_process.wait_for_window(exe.name, wait_s, stop_event)
        return hwnd

    def _enter_hall(self, session, timeout_s: float, stop_event, log, *,
                    cfg: dict, exe: Path | None = None,
                    deadline_at: float | None = None,
                    allow_restart: bool = True,
                    origin_at: float | None = None) -> bool:
        """跑启动链到终点；补丁日的「计划内重启」在这里衔接第二次启动。

        导航结局（reached/stopped/stalled/deadline/task_failed）与步骤业务结果
        分层判定，不互相覆盖。重启不是失败：客户端合并完补丁包后会弹
        「本次更新需要重启游戏」，点掉它进程就退出——所以重启提示必须由专用终点
        收尾（点完立刻结束图），晚一步采集就断、会被判成基础设施故障（实测
        2026-12-02：点击后 1s 断采集、2s 判故障）。

        硬上限：平常日仍用面板上的 `hall_timeout_s`；补丁日（闸门真装过补丁）用
        `_PATCH_DAY_BUDGET_S` 覆盖首启装载 + 重启 + 二次启动三段；命中
        `STARTUP_UPDATING`（游戏内资源检查/合并）时复用 `_PATCH_TIMEOUT_S` 放宽
        同一份总预算。无进展判据另行按 `_STALL_WINDOW_S` 判「画面冻住且认不出」，
        与「慢」区分开。
        """
        if stop_event is not None and stop_event.is_set():
            _report_log(log, "已停止，不再进入大厅", "WARNING")
            self.last_outcome = "stopped"
            return False
        t0 = time.monotonic()
        budget = self._PATCH_DAY_BUDGET_S if self._patch_day else timeout_s
        if deadline_at is None:
            origin_at = t0
            deadline_at = t0 + budget
            remaining = budget
            extra = "（补丁日，含重启衔接）" if self._patch_day else ""
            log(f"开始进入游戏大厅（最多 {budget:.0f}s{extra}）")
        else:
            if origin_at is None:
                origin_at = t0
            remaining = max(1.0, deadline_at - t0)
            log(f"重启后继续进入游戏大厅（剩余 {remaining:.0f}s）")
        if not session.start():
            # 具体原因（窗口连接失败 / 采集没起来）已由会话逐条记过，这里补一条
            # 能一眼看出"本步骤为什么没往下走"的总括行。
            _report_log(log, "游戏链路建立失败，无法进入大厅", "ERROR")
            self.last_outcome = "failed"
            return False
        graph = session.graph(STARTUP_PIPELINE, STARTUP_IMAGE_DIR)
        elapsed = max(0.0, t0 - origin_at)
        updating_budget = max(budget, self._PATCH_TIMEOUT_S) - elapsed
        extend_deadlines = (
            {STARTUP_UPDATING: updating_budget}
            if updating_budget > remaining
            else None
        )
        ok = graph.run(STARTUP_ENTRY, reached=STARTUP_DONE,
                       deadline_s=remaining,
                       terminals={STARTUP_RESTART: "restart_pending"},
                       stall_s=self._STALL_WINDOW_S,
                       extend_deadlines=extend_deadlines)
        ext_s = getattr(graph, "last_extended_deadline_s", None)
        if ext_s is not None:
            deadline_at = max(deadline_at, t0 + float(ext_s))
        effective_budget = max(budget, deadline_at - origin_at)
        outcome = graph.last_outcome or "task_failed"

        if ok and outcome == "reached":
            _report_log(log, "已进入游戏大厅")
            self.last_outcome = "completed"
            return True
        if outcome == "restart_pending":
            if not allow_restart:
                _report_log(log, "客户端再次要求重启，请手动启动一次游戏后再运行", "ERROR")
                self.last_outcome = "failed"
                return False
            return self._restart_and_reenter(session, timeout_s, stop_event, log,
                                             cfg=cfg, exe=exe, deadline_at=deadline_at,
                                             origin_at=origin_at)
        if outcome == "stopped":
            _report_log(log, "已停止，未完成进入大厅", "WARNING")
            self.last_outcome = "stopped"
            return False
        if outcome == "stalled":
            _report_log(
                log,
                f"画面已 {self._STALL_WINDOW_S:.0f}s 无变化、也未识别到已知页面："
                "请先移出弹窗或手动点进大厅；改版过不去时可临时把本步骤移出任务列表",
                "ERROR",
            )
            self.last_outcome = "stalled"
            return False
        if outcome == "task_failed" and exe is not None \
                and not game_process.game_running(exe.name):
            # 进程消失但没走重启终点：意外关闭（崩溃/被杀/玩家手动关），
            # 与「更新后的计划内重启」分开报，诊断时才不会互相误导。
            _report_log(log, "游戏进程中途退出（不是更新后的计划内重启）", "ERROR")
            self.last_outcome = "window_closed"
            return False
        if outcome == "deadline":
            _report_log(
                log,
                f"{effective_budget:.0f}s 内未进入游戏大厅：可手动点进大厅，或临时把本步骤移出任务列表",
                "ERROR",
            )
        elif outcome == "load_failed":
            _report_log(log, "启动资源加载失败：检查 core/resources/startup", "ERROR")
        else:
            _report_log(log, f"进入大厅失败：{outcome}", "ERROR")
        self.last_outcome = "failed"
        return False

    def _restart_and_reenter(self, session, timeout_s: float, stop_event, log, *,
                             cfg: dict, exe: Path | None, deadline_at: float,
                             origin_at: float | None = None) -> bool:
        """计划内重启的衔接：等旧进程退出 → 重拉 → 重接链路 → 再跑一遍启动图。"""
        log("客户端要求重启（本次更新已合并进客户端）：按计划内重启衔接，"
            "这一步不算失败")
        if exe is None:
            _report_log(log, "未能定位游戏主程序，重启后请手动启动游戏再重跑", "ERROR")
            self.last_outcome = "failed"
            return False
        if stop_event is not None and stop_event.is_set():
            _report_log(log, "已停止，不再衔接重启", "WARNING")
            self.last_outcome = "stopped"
            return False
        if time.monotonic() >= deadline_at:
            _report_log(log, "本轮预算已用尽，重启后请手动启动游戏再重跑", "ERROR")
            self.last_outcome = "failed"
            return False
        # 等旧进程退出也吃同一份预算：它不能把整轮截止时间往后推。
        exit_deadline = min(time.monotonic() + self._RESTART_EXIT_WAIT_S, deadline_at)
        while game_process.game_running(exe.name):
            if stop_event is not None and stop_event.is_set():
                _report_log(log, "已停止，放弃重启衔接", "WARNING")
                self.last_outcome = "stopped"
                return False
            if time.monotonic() >= exit_deadline:
                _report_log(
                    log,
                    f"等旧进程退出超过 {self._RESTART_EXIT_WAIT_S:.0f}s，请手动启动游戏再重跑",
                    "ERROR",
                )
                self.last_outcome = "failed"
                return False
            time.sleep(0.5)
        log("旧进程已退出，重新拉起游戏…")
        # 旧句柄随进程一起失效：不清掉，连接层会拿它做「句柄仍有效」的短路判断。
        self.app.forget_window()
        # 重拉与启动器回退共用同一份预算（见 _launch_and_wait）。
        hwnd = self._launch_and_wait(cfg, exe, timeout_s, stop_event, log,
                                     deadline_at=deadline_at)
        if stop_event is not None and stop_event.is_set():
            _report_log(log, "已停止，放弃等待重启后的游戏窗口", "WARNING")
            self.last_outcome = "stopped"
            return False
        if not hwnd:
            _report_log(log, f"未等到重启后的游戏窗口；{_diagnose(exe)}", "ERROR")
            self.last_outcome = "failed"
            return False
        self.app.adopt_window(hwnd)
        log(f"重启后已找到游戏窗口 (hWnd={hwnd})")
        if not session.relink():
            _report_log(log, "重启后重接游戏链路失败，无法进入大厅", "ERROR")
            self.last_outcome = "failed"
            return False
        return self._enter_hall(session, timeout_s, stop_event, log, cfg=cfg, exe=exe,
                                deadline_at=deadline_at, allow_restart=False,
                                origin_at=origin_at)


class CloseGameStep(BuiltinStep):
    """关闭游戏：结束游戏进程，可选随后退出本程序。"""

    ID = "close_game"
    NAME = "关闭游戏"
    COVER = "cover_close_game.jpg"
    DEFAULT_CONFIG = {
        "exit_app": False,  # 这一步完成后退出本程序（后面的步骤不再执行）
    }

    def run(self, config: dict, stop_event, log, session) -> bool:
        cfg = {**self.DEFAULT_CONFIG, **(config or {})}
        exe = game_process.detect_game_exe()
        exe_name = exe.name if exe else ""
        hwnd = self.app.hwnd or (game_process.find_window_by_exe(exe_name) if exe_name else 0)
        if hwnd:
            log(f"正在关闭游戏进程 (hwnd={hwnd})…")
        result = game_process.close_game(hwnd, exe_name)
        level = ("INFO" if result.outcome in ("closed", "not_running", "no_window")
                 else "WARNING")
        _report_log(log, result.message, level)
        # 关掉后窗口句柄即失效：清掉连接态，下一次运行会重新查找窗口
        self.app.forget_window()
        if result.confirmed:
            self.last_outcome = "completed"
        elif result.outcome == "no_window":
            # 没有可关的目标（没开游戏 / 没装游戏）：跳过，不算失败。
            self.last_outcome = "skipped"
        else:
            self.last_outcome = "failed"
        ok = result.confirmed or result.outcome == "no_window"
        if bool(cfg.get("exit_app")):
            if result.confirmed:
                _report_log(log, "本轮结束后退出程序")
                self.app.request_exit()
            else:
                _report_log(log, "游戏未确认关闭，已取消退出程序", "WARNING")
        return ok


# 注册表：id → 类。core 侧只认这两条边，不认识任何插件。
BUILTIN_STEPS: dict[str, type[BuiltinStep]] = {
    LaunchGameStep.ID: LaunchGameStep,
    CloseGameStep.ID: CloseGameStep,
}


def _accepts_fields(log_fn) -> bool:
    """兼容仅接受 `(msg, level)` 的测试桩与接受 `fields=` 的 `GroupHandle.log`。"""
    try:
        params = inspect.signature(log_fn).parameters
    except (TypeError, ValueError):
        return False
    return "fields" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _report_log(log_fn, msg: str, level: str = "INFO") -> None:
    if _accepts_fields(log_fn):
        log_fn(msg, level, fields={"layer": "report"})
    else:
        log_fn(msg, level)


def _split_args(text: str) -> list[str]:
    """把界面上的参数字符串拆成 argv（Windows 口径：保留引号内的空格）。"""
    text = (text or "").strip()
    if not text:
        return []
    try:
        return [a.strip('"') for a in shlex.split(text, posix=False)]
    except ValueError:
        return text.split()


def _diagnose(exe: Path) -> str:
    """超时诊断：把"当时到底有没有进程、有没有窗口"记下来，比事后猜省事。"""
    alive = game_process.game_running(exe.name)
    hwnd = game_process.find_window_by_exe(exe.name) if alive else 0
    if not alive:
        return f"{exe.name} 进程不存在（可能启动即退出，检查是否被反外挂或权限拦下）"
    if not hwnd:
        return f"{exe.name} 进程在运行但还没有可见窗口"
    return f"{exe.name} 进程与窗口都在 (hWnd={hwnd})"
