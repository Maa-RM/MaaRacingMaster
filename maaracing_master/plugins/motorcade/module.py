# -*- coding: utf-8 -*-
"""车队经营（motorcade）收菜模块：单 dwell 收敛图的装配与运行宿主。

流程全在 resources/pipeline/motorcade.json：boot 驻留轮询（清场 → 收取 → 派遣 →
人才 → 出口，页面门把动作按屏分组），boot 重判即失败恢复，大厅锚点为唯一终点。
本文件只做三件事——装配图真源、run(deadline)、stop/cleanup——无状态机、无流程
分支；游戏把入口挪了位置 = 改 JSON 节点参数，不动这里。
"""

from __future__ import annotations

from maaracing_master.core.base import ActivityContext, ActivityModule
from maaracing_master.core.logger import logger
from maaracing_master.core.nav_graph import CORE_RES_DIR, NavGraph

from . import RES_DIR

# 单轮收菜总时限（秒，兜底墙钟）：全流程 = 清场 + 三槽收取 + 一键派遣 + ≤12 位
# 造访候选的逐个判换，典型 2~3 分钟；取十分钟量级给弹窗插队留余量。
RUN_DEADLINE_S = 900.0


class MotorcadeModule(ActivityModule):
    """把车队经营日常（进图 → 收取/派遣/签约替换 → 回大厅）实现为独立模块。"""

    ID = "motorcade"
    NAME = "车队经营"

    # 不声明 STAGE_ORDER：整轮是一条单 dwell 收敛图（页面门按屏分流），没有可线性
    # 插入的起点，硬拆阶段只会得到一个假断点。空清单即 GUI 不显示断点列表。
    # 封面由核心解析成 URL 下发（core/covers.py），声明相对本插件 resources/ 的文件名。
    COVER = "cover.jpg"

    # 启动前校验的能力集；capture 恒可用，声明是文档性的（不接管输入、不需要手柄）
    REQUIRES: frozenset[str] = frozenset({"capture"})
    REQUIRES_GAMEPAD_EXCLUSIVE = False

    # 插件自带必需资源（相对插件目录），启动前逐项检查存在性
    REQUIRED_ASSETS: tuple[str, ...] = (
        "resources/pipeline/motorcade.json",
        "resources/image/motorcade_visit_upgrade_arrow.png",
    )

    # 统一调试流的存盘档位：导航段要图（UI 导航，帧率低）
    DEBUG_SAVE = "on"

    # 零配置模块：无用户可调项
    DEFAULT_MODULE_CONFIG: dict = {}

    def __init__(self, ctx: ActivityContext | None):
        super().__init__(ctx)
        self._graph: NavGraph | None = None
        self._log_grp = None

    @property
    def current_stage(self) -> str | None:
        """无阶段性流程：运行中也不报阶段名，GUI 与底栏回落到模块名。"""
        return None

    # ---------- 结构化日志组归属（speedrush 同款线性组链，类内薄方法） ----------

    def _tlog(self, msg: str, level: str = "INFO") -> None:
        """阶段日志：开组期间归当前组，无组时落普通日志（测试桩/前提判定）。"""
        g = self._log_grp
        if g is not None:
            g.log(msg, level)
        else:
            logger.log(msg, level)

    def _open_grp(self, title: str, kind: str) -> None:
        """开业务组；上一组先收尾，并把组号同步给导航图。"""
        if getattr(logger, "group", None) is None:
            logger.log(title)   # 测试桩无 group()：保留 legacy 单行行为
            return
        self._end_grp()
        self._log_grp = logger.group(title, kind=kind)
        self._sync_log_group()

    def _end_grp(self) -> None:
        """收尾当前组（终态按组内 ERROR/WARNING 自动推导）。幂等。"""
        g = self._log_grp
        if g is None:
            return
        self._log_grp = None
        g.end()
        self._sync_log_group()

    def _sync_log_group(self) -> None:
        """把当前组号交给导航图：图动作的日志在派发点取快照，不读隐式当前组。"""
        graph = self._graph
        sync = getattr(graph, "set_log_group", None)
        if sync is not None:
            sync(getattr(self._log_grp, "id", None))

    # ------------------------------------------------------------------
    #  ActivityModule 契约（core/base.py）
    # ------------------------------------------------------------------

    def start(self, start_from: str | None = None) -> bool:
        """启动模块：连接窗口 → 装配导航图 → 单次 run(deadline)。

        返回 True = 收菜完成回大厅；False = 启动校验失败或流程未走完。
        """
        assert self.ctx is not None, "离线模式（ctx=None）不可调用 start()"
        if not self.ctx.connect():
            logger.log("[车队经营] 窗口连接失败，模块终止", "ERROR")
            return False
        if not self.ctx.check_window_aspect():
            logger.log("[车队经营] 游戏窗口不是 16:9（模板与 ROI 按 720p 设计），模块终止", "ERROR")
            return False
        if start_from is not None:
            # 本模块没有阶段，任何起点都不是合法断点（GUI 也不提供选择，直调才可能传进来）
            raise ValueError(f"[{type(self).ID}] 无细分阶段，不接受断点起点「{start_from}」")
        self._open_grp("[车队经营] 收菜启动", "session")
        ok = False
        try:
            # 开组后的所有出口都在 try 内：图加载/跑图失败也不能漏收组
            graph = NavGraph(self.ctx)
            graph.add_plugin(RES_DIR / "pipeline", RES_DIR / "image")
            # 大厅锚点（motorcade.点返回 的 next 终点）按引用取自启动链 bundle，
            # 装配时一并 post（业务层引用通用层，方向合法）
            graph.add_plugin(CORE_RES_DIR / "startup" / "pipeline.json",
                             CORE_RES_DIR / "startup" / "image")
            self._graph = graph
            self._sync_log_group()   # 图对象晚于开组创建：补一次组号同步
            if not graph.load():
                self._tlog("[车队经营] 导航图加载失败，模块终止", "ERROR")
                return False
            ok = graph.run("motorcade.boot", reached="startup.anchor.hall_race",
                           deadline_s=RUN_DEADLINE_S)
            if ok:
                self._tlog("[车队经营] 收菜完成：已回到大厅")
            else:
                self._tlog(f"[车队经营] 收菜未完成（{graph.last_outcome}）", "ERROR")
        finally:
            self._end_grp()
        return ok

    def stop(self) -> None:
        """请求停止：置生命周期停止信号（run 轮询逐帧响应），并让在途任务尽快收摊。"""
        if self.ctx is not None:
            self.ctx.lifecycle.request_stop()
        if self._graph is not None:
            self._graph.request_stop()

    def cleanup(self) -> bool:
        """释放模块自有资源：销毁导航图框架（幂等；未起跑即视为收尾完成）。"""
        graph = self._graph
        self._graph = None
        if graph is not None:
            return graph.shutdown()
        return True
