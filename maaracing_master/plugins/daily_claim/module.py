# -*- coding: utf-8 -*-
"""每日奖励领取（daily_claim）模块。

**模块边界**：不切游戏模式、不判断每日任务是谁做的，只做赛季合约每日任务页的
领取：任务奖励（批量领取当天同一类任务）+ 210 钻宝箱。210 是全局每日结算，
只认“当天完成的每日任务总数 ≥ 6”；小任务才带模式标签。

**两条入口**：赛车大厅从赛季合约入口进；车队经理大厅从任务入口进；两个大厅
落到同一个每日任务面板。因此本模块不需要模式判定，只需要识别“当前在哪个大厅、
入口在哪”。其他界面先回当前模式大厅。

**幂等**：宝箱已领、没有已完成任务，都算成功快速退出；重复跑不会产生副作用。

**业务卡**：一次运行开一张「每日奖励领取」卡（``logger.group`` + ``fields.module_name``），
收口时由本模块显式提交终态：

- ``success``：已领取，或本来就没有可领项；
- ``warning``：页面认不出/领取按钮状态不明，按降级收尾，未做破坏性操作；
- ``incomplete``：用户主动停止——不是故障，但该项没走完；
- ``failure``：窗口丢失、比例不符、导航图加载失败这类硬故障。

队列只看布尔返回：``True`` 覆盖 success/warning，``False`` 覆盖
incomplete/failure。「没领到但不算故障」必须走 ``True``，否则整轮被中止。
"""

from __future__ import annotations

from maaracing_master.core.base import ActivityContext, ActivityModule
from maaracing_master.core.logger import logger
from maaracing_master.core.nav_graph import NavGraph

from . import IMAGE_DIR, PIPELINE_DIR
from .manifest import ID as _PLUGIN_ID

# 单轮领取总时限（秒，兜底墙钟）：两个大厅入口分支 + 每日任务页 + 弹窗。
RUN_DEADLINE_S = 300.0


class DailyClaimModule(ActivityModule):
    """赛季合约每日任务领取：任务奖励 + 210 钻宝箱；不切模式。"""

    ID = _PLUGIN_ID
    NAME = "每日奖励领取"

    # 封面由核心解析成 URL 下发（core/covers.py），声明相对本插件 resources/ 的文件名。
    COVER = "cover.jpg"

    REQUIRES: frozenset[str] = frozenset({"capture"})
    REQUIRES_GAMEPAD_EXCLUSIVE = False

    REQUIRED_ASSETS: tuple[str, ...] = (
        "resources/pipeline/daily_claim.json",
    )

    # 无配置面：v1 不做每日/周/赛季范围开关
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

        `layer=report` 标记本段收口结果与阶段进度，`detail` 标记过程与中途诊断。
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
        """启动模块：窗口校验 → 开业务卡 → 跑领取图 → 提交终态。"""
        assert self.ctx is not None, "离线模式（ctx=None）不可调用 start()"
        if not self.ctx.connect():
            logger.log("[每日奖励领取] 窗口连接失败，模块终止", "ERROR")
            return False
        if not self.ctx.check_window_aspect():
            logger.log(
                "[每日奖励领取] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止",
                "ERROR",
            )
            return False
        if start_from is not None:
            raise ValueError(f"[{type(self).ID}] 无细分阶段，不接受断点起点「{start_from}」")

        self._open_grp("[每日奖励领取]")
        # 未走到任何已知出口（跑图异常）时按 failure 收尾，不让业务卡悬空。
        outcome = "failure"
        try:
            graph = NavGraph(self.ctx)
            graph.add_plugin(PIPELINE_DIR, IMAGE_DIR)
            self._graph = graph
            self._sync_log_group()   # 图对象晚于开组创建：补一次组号同步
            ok = graph.run("daily_claim.boot", reached="daily_claim.done",
                           deadline_s=RUN_DEADLINE_S)
            if ok:
                self._tlog("已完成（没有可领项也算完成）", layer="report")
                outcome = "success"
                return True
            last = graph.last_outcome
            if last == "stopped":
                self._tlog("用户已停止，领取未完成", layer="report")
                outcome = "incomplete"
                return False
            if last == "load_failed":
                self._tlog("导航图加载失败，模块终止", "ERROR", layer="report")
                outcome = "failure"
                return False
            self._tlog(f"未确认完成（{last}），按降级收尾", "WARNING", layer="report")
            outcome = "warning"
            return True
        except BaseException:
            outcome = "failure"
            raise
        finally:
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
