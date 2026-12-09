# -*- coding: utf-8 -*-
"""车队经理日常（manager_daily）模块。

**模块边界**：只负责把车队经理模式的每日小任务做够，不领 210 钻宝箱，
也不领每日任务奖励；领取由同队列的 ``daily_claim`` 模块完成。理由：210 钻是
赛季合约的全局每日结算，只认“当天完成的每日任务总数 ≥ 6”，不认任务来自哪个
模式；把领取塞进本模块会让只玩赛车手的那天也必须进车队经理。

**业务卡**：一次运行开一张「车队经理日常」卡（``logger.group`` +
``fields.module_name``），收口时由本模块显式提交终态：

- ``success``：目标场次跑完，并已确认回到经理大厅；
- ``warning``：免费次数用完、单场未完成、回大厅未确认等“没做满”，但已尽力；
- ``incomplete``：用户主动停止——不是故障，但该项没走完；
- ``failure``：窗口丢失、比例不符、导航图加载失败这类硬故障。

队列只看布尔返回：``True`` 覆盖 success/warning，队列继续跑 ``daily_claim``；
``False`` 覆盖 incomplete/failure，队列中止整轮。因此“没做满”绝不能返回 ``False``。

**流水**：每场写一行（``race_no`` / ``ok`` / ``outcome`` / ``elapsed_ms``），收尾
写一行 ``run_summary``，落点随日志会话目录 ``trace/manager_daily.jsonl``；只在
日志记录开启时落盘，写不进去也不影响流程。

**流程**：
1. 赛车大厅 → 经理入口 → 确认切换 → 经理大厅；
2. 经理大厅 → 比赛主选择 → 竞技场（免费 6 次、强制自动技能）→ 选对手 →
   挑战 → 战斗（自动、3 档速度）→ 结算 → 回竞技场；
3. 循环 ``TARGET_RACES`` 场；中途看到付费次数文案即停，不碰付费挑战；
4. 逐层返回经理大厅收尾，不领取任何奖励。

**现状**：第一版，按一份真机录像标定 ROI；其余页面尚待在真机上逐次核对。
ROI 偏紧会把文字截断成读不出的残句（2026-12-09 真机：入口 ROI 左边界切掉
「车」字，整轮 17s 没有任何点击），调整后须用真机帧回放确认。
"""

from __future__ import annotations

import time

from maaracing_master.core.base import ActivityContext, ActivityModule
from maaracing_master.core.logger import logger
from maaracing_master.core.nav_graph import NavGraph
from maaracing_master.core.trace_sink import get_trace_sink

from . import IMAGE_DIR, PIPELINE_DIR
from .manifest import ID as _PLUGIN_ID

# 单场竞技场总时限（秒，兜底墙钟）：进竞技场 + 选对手 + 战斗 + 两段结算。
# 录像 3x 速度单场约 84s；按 1x 留足余量。
RACE_DEADLINE_S = 600.0
# 三场后回经理大厅的时限（逐层返回 + 奖励弹窗）。
RETURN_DEADLINE_S = 120.0
# 每日目标场数：3 场通常已够 6 个每日任务（登录 + 3 场 + 超限 + 策略 + 车手完赛 + 碰撞）。
TARGET_RACES = 3


class ManagerDailyModule(ActivityModule):
    """车队经理每日小任务：进经理大厅、跑竞技场、回大厅收尾。"""

    ID = _PLUGIN_ID
    NAME = "车队经理日常"

    # 启动前校验的能力集；capture 恒可用，声明是文档性的
    REQUIRES: frozenset[str] = frozenset({"capture"})
    REQUIRES_GAMEPAD_EXCLUSIVE = False

    # 插件自带必需资源（相对插件目录）
    REQUIRED_ASSETS: tuple[str, ...] = (
        "resources/pipeline/manager_daily.json",
        "resources/data/manager_daily_tasks.json",
    )

    # 无配置面：v1 不需要用户选项
    DEFAULT_MODULE_CONFIG: dict = {}

    def __init__(self, ctx: ActivityContext | None):
        super().__init__(ctx)
        self._graph: NavGraph | None = None
        self._log_grp = None

    @property
    def current_stage(self) -> str | None:
        """无阶段性流程：运行中也不报阶段名，GUI 回落到模块名。"""
        return None

    # ---------- 结构化日志组归属（与车队经营同一套薄方法） ----------

    def _tlog(self, msg: str, level: str = "INFO", *,
              layer: str = "detail") -> None:
        """阶段日志：开组期间归当前组，无组时落普通日志（测试桩/前提判定）。

        `layer=report` 标记本段收口结果与逐场进度，`detail` 标记过程与中途诊断。
        """
        fields: dict[str, str] = {"layer": layer}
        g = self._log_grp
        if g is not None:
            g.log(msg, level, fields=fields)
        else:
            logger.log(msg, level)

    def _open_grp(self, title: str) -> None:
        """开业务卡（L1）；卡头取 fields.module_name。"""
        if getattr(logger, "group", None) is None:
            logger.log(title)   # 测试桩无 group()：保留 legacy 单行行为
            return
        self._end_grp()
        self._log_grp = logger.group(title, kind="session",
                                     fields={"module_name": self.NAME})
        self._sync_log_group()

    def _end_grp(self, outcome: str | None = None) -> None:
        """收尾业务卡；outcome 由调用方按实况提交。幂等。"""
        g = self._log_grp
        if g is None:
            return
        self._log_grp = None
        g.end(outcome)
        self._sync_log_group()

    def _sync_log_group(self) -> None:
        """把当前组号交给导航图：图动作的日志在派发点取快照，不读隐式当前组。"""
        graph = self._graph
        sync = getattr(graph, "set_log_group", None)
        if sync is not None:
            sync(getattr(self._log_grp, "id", None))

    def start(self, start_from: str | None = None) -> bool:
        """启动模块：窗口校验 → 开业务卡 → 逐场跑竞技场 → 回大厅 → 提交终态。"""
        assert self.ctx is not None, "离线模式（ctx=None）不可调用 start()"
        if not self.ctx.connect():
            logger.log("[车队经理日常] 窗口连接失败，模块终止", "ERROR")
            return False
        if not self.ctx.check_window_aspect():
            logger.log(
                "[车队经理日常] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止",
                "ERROR",
            )
            return False
        if start_from is not None:
            raise ValueError(f"[{type(self).ID}] 无细分阶段，不接受断点起点「{start_from}」")

        races_done = 0
        outcome = "failure"    # 未走到任何已知出口（异常）按失败收尾，不让卡片悬空
        trace = get_trace_sink("manager_daily")
        self._open_grp("[车队经理日常]")
        try:
            graph = NavGraph(self.ctx)
            graph.add_plugin(PIPELINE_DIR, IMAGE_DIR)
            self._graph = graph
            self._sync_log_group()   # 图对象晚于开组创建：补一次组号同步
            trace.set_run_id(f"md-{time.time_ns()}")
            self._tlog(f"开始：目标 {TARGET_RACES} 场", layer="report")

            for i in range(TARGET_RACES):
                stage = f"race-{i + 1}"
                trace.begin_stage(stage)
                t0 = time.monotonic()
                ok = graph.run(
                    "manager_daily.boot",
                    reached="manager_daily.一场完成",
                    deadline_s=RACE_DEADLINE_S,
                    terminals={"manager_daily.付费次数用完": "paid_exhausted"},
                )
                elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
                last = graph.last_outcome
                trace.append({"kind": "race", "race_no": i + 1, "ok": ok,
                              "outcome": last or "", "elapsed_ms": elapsed_ms})
                trace.end_stage(stage)
                if ok:
                    races_done += 1
                    self._tlog(f"第 {i + 1} 场完成", layer="report")
                    continue
                if last == "paid_exhausted":
                    self._tlog("免费次数用完，停止挑战", "WARNING", layer="report")
                    outcome = "warning"
                    break
                if last == "stopped":
                    self._tlog("用户已停止，日常未完成", layer="report")
                    outcome = "incomplete"
                    return False
                if last == "load_failed":
                    self._tlog("导航图加载失败，模块终止", "ERROR", layer="report")
                    outcome = "failure"
                    return False
                self._tlog(f"第 {i + 1} 场未完成（{last}），停止挑战", "WARNING",
                           layer="report")
                outcome = "warning"
                break

            ok_return = graph.run(
                "manager_daily.return_boot",
                reached="manager_daily.经理大厅就绪",
                deadline_s=RETURN_DEADLINE_S,
            )
            if ok_return:
                self._tlog(f"完成 {races_done} 场，已回经理大厅", layer="report")
                outcome = "warning" if outcome == "warning" else "success"
            else:
                last = graph.last_outcome
                if last == "stopped":
                    self._tlog("用户已停止，回大厅未完成", layer="report")
                    outcome = "incomplete"
                    return False
                self._tlog(f"回经理大厅未确认（{last}）", "WARNING", layer="report")
                outcome = "warning"
            return True
        except BaseException:
            outcome = "failure"
            raise
        finally:
            try:
                trace.append({"kind": "run_summary", "races_done": races_done,
                              "target": TARGET_RACES, "outcome": outcome})
            except Exception:  # noqa: BLE001 —— 流水写不进去不得影响业务收尾
                pass
            self._end_grp(outcome)

    def stop(self) -> None:
        """请求停止：置生命周期停止信号，并让在途导航图尽快收摊。"""
        if self.ctx is not None:
            self.ctx.lifecycle.request_stop()
        if self._graph is not None:
            self._graph.request_stop()

    def cleanup(self) -> bool:
        """释放模块自有资源：销毁导航图框架（幂等）。"""
        graph = self._graph
        self._graph = None
        if graph is not None:
            return graph.shutdown()
        return True
