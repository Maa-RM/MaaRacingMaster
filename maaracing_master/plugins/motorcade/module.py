# -*- coding: utf-8 -*-
"""车队经营（motorcade）收菜模块：单 dwell 收敛图的装配与运行宿主。

流程全在 resources/pipeline/motorcade.json：boot 驻留轮询（清场 → 收取 → 派遣 →
人才 → 出口，页面门把动作按屏分组），boot 重判即失败恢复，大厅锚点为唯一终点。
本文件只做装配图真源、run(deadline)、stop/cleanup，以及「收菜 → 商店」两段编排。

商店段默认关闭：关着时全链路与现状逐字一致；打开时在收菜回到大厅之后再进经营商店，
购买逻辑在 `shop_flow.py`（识别判定在 `shop.py`，屏幕事实在 calibration 数据文件）。
"""

from __future__ import annotations

from maaracing_master.core.base import ActivityContext, ActivityModule
from maaracing_master.core.builtin_steps import (
    STARTUP_HALL_NORMALIZE,
    STARTUP_HALL_NORMALIZE_S,
    STARTUP_IMAGE_DIR,
    STARTUP_PIPELINE,
)
from maaracing_master.core.hall_return import return_to_hall
from maaracing_master.core.logger import logger
from maaracing_master.core.nav_graph import NavGraph

from . import RES_DIR, shop_flow
from .manifest import ID as _PLUGIN_ID
from .shop import load_scan_params

# 单轮收菜总时限（秒，兜底墙钟）：全流程 = 清场 + 三槽收取 + 一键派遣 + ≤12 位
# 造访候选的逐个判换，典型 2~3 分钟；取十分钟量级给弹窗插队留余量。
RUN_DEADLINE_S = 900.0

# 收菜出口：地图主界面标题在位即判任务走完，停在地图交给商店段（不再先退大厅再进图）。
# 关着自动购买时，退回大厅由本模块调用 core 的退路完成，图本身不再点返回。
_MAP_EXIT = "motorcade.__exit.经营地图"

# 商店购买范围 → 任务卡摘要文案（值域与 resources/calibration/shop_scan.json 的 scope 段一致）
_SCOPE_LABELS = {"epic": "只史诗", "epic_high": "史诗+高级", "all": "全品质"}

# 商店段收口事实 → 玩家可读的未完成原因（值域见 shop_flow.ShopBuyer.last_outcome）
_SHOP_WARNING_REASONS = {
    "enter_failed": "未能进入商店",
    "shelf_unreadable": "未读到货架",
    "shelf_blank": "货架没读到可判读的信息",
    "purchase_unknown": "有商品购买结果未确认",
    "purchase_unconfirmed": "买完后界面未确认恢复",
    "range_unconfirmed": "有商品没认全，未买全",
    "purchase_limit": "购买笔数到上限，未买全",
    "deadline": "商店超时，未买全",
}


class MotorcadeModule(ActivityModule):
    """把车队经营日常（进图 → 收取/派遣/签约替换 → 回大厅）实现为独立模块。"""

    ID = _PLUGIN_ID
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
        "resources/calibration/shop_scan.json",
    )

    # 统一调试流的存盘档位：导航段要图（UI 导航，帧率低）
    DEBUG_SAVE = "on"

    # ---------- 配置面（契约见 core/config_ui_contract.py） ----------

    DEFAULT_MODULE_CONFIG: dict = {"auto_buy_parts": False, "buy_scope": "epic_high"}
    CONFIG_UI_CONTRACT = 2
    CONFIG_UI = {
        "groups": [{
            "title": "商店",
            "fields": [
                {
                    "key": "auto_buy_parts",
                    "type": "switch",
                    "label": "自动购买配件",
                    "description": "收菜与派遣完成、回到大厅后，再进经营商店购买有限购的"
                                   "车架配件。越野组与无限购商品永不购买。",
                },
                {
                    "key": "buy_scope",
                    "type": "segmented",
                    "label": "购买范围",
                    "options": [{"value": key, "label": label}
                                for key, label in _SCOPE_LABELS.items()],
                    "visible_if": {"key": "auto_buy_parts", "op": "equals", "value": True},
                },
            ],
        }],
    }

    @classmethod
    def normalize_config(cls, config: dict) -> dict:
        """施加档位不变量：非法范围折回默认，开关强制成布尔。

        只处理**实际提交的键**。GUI 每次只提交改动的那一个字段，缺失键由 core
        按默认值补齐；在这里补默认值会把用户刚改的另一个字段覆盖掉（选购买范围
        会关掉开关，点开关会重置范围）。
        """
        out = dict(config)
        if "auto_buy_parts" in out:
            out["auto_buy_parts"] = bool(out["auto_buy_parts"])
        if "buy_scope" in out:
            scope = out["buy_scope"]
            if not isinstance(scope, str) or scope not in _SCOPE_LABELS:
                scope = cls.DEFAULT_MODULE_CONFIG["buy_scope"]
            out["buy_scope"] = scope
        return out

    @classmethod
    def config_summary(cls, config: dict) -> list[str]:
        """任务卡摘要：只在开关打开时提示购买范围，关着时保持现状（空列表）。"""
        cfg = cls.normalize_config({**cls.DEFAULT_MODULE_CONFIG, **config})
        if not cfg["auto_buy_parts"]:
            return []
        return [f"配件购买：{_SCOPE_LABELS[cfg['buy_scope']]}"]

    def __init__(self, ctx: ActivityContext | None):
        super().__init__(ctx)
        self._graph: NavGraph | None = None
        self._log_grp = None
        self._auto_buy_parts = bool(self.DEFAULT_MODULE_CONFIG["auto_buy_parts"])
        self._buy_scope = str(self.DEFAULT_MODULE_CONFIG["buy_scope"])

    # ---------- 模块配置（GUI 读写；运行实况走 _state） ----------

    def get_module_config(self) -> dict:
        effective = self.normalize_config({
            "auto_buy_parts": self._auto_buy_parts, "buy_scope": self._buy_scope})
        return dict(effective)

    def set_module_config(self, config: dict) -> dict:
        """写配置。控制器在启动时注入实例；非法值静默修正并返回最终值。"""
        if isinstance(config, dict):
            if "auto_buy_parts" in config:
                self._auto_buy_parts = bool(config["auto_buy_parts"])
            if "buy_scope" in config:
                self._buy_scope = self.normalize_config(
                    {"buy_scope": config["buy_scope"]})["buy_scope"]
        return self.get_module_config()

    @property
    def current_stage(self) -> str | None:
        """无阶段性流程：运行中也不报阶段名，GUI 与底栏回落到模块名。"""
        return None

    # ---------- 结构化日志组归属（speedrush 同款线性组链，类内薄方法） ----------

    def _tlog(self, msg: str, level: str = "INFO", *,
              layer: str = "detail") -> None:
        """阶段日志：开组期间归当前组，无组时落普通日志（测试桩/前提判定）。

        `layer=report` 标记本段收口结果（完成 / 降级 / 停止 / 失败的终态事实），
        `detail` 标记过程、导航与中途诊断。默认 detail 防漏标：只有收口句显式提 report。
        """
        fields: dict[str, str] = {"layer": layer}
        g = self._log_grp
        if g is not None:
            g.log(msg, level, fields=fields)
        else:
            logger.log(msg, level)

    def _open_grp(self, title: str, kind: str) -> None:
        """开业务组；上一组先收尾，并把组号同步给导航图。"""
        if getattr(logger, "group", None) is None:
            logger.log(title)   # 测试桩无 group()：保留 legacy 单行行为
            return
        self._end_grp()
        self._log_grp = logger.group(title, kind=kind, fields={"module_name": self.NAME})
        self._sync_log_group()

    def _end_grp(self, outcome: str | None = None) -> None:
        """收尾当前组；outcome 缺省按组内 ERROR/WARNING 自动推导终态。幂等。"""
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

    # ------------------------------------------------------------------
    #  ActivityModule 契约（core/base.py）
    # ------------------------------------------------------------------

    def start(self, start_from: str | None = None) -> bool:
        """启动模块：连接窗口 → 装配导航图 → 收菜 → 可选商店 → 退场。

        整个业务流程只开一张业务卡（`[车队经营]`），收菜、商店与退场同组，
        终态在 `finally` 显式提交。返回 True = 收菜完成（商店段降级不算失败）；
        False = 启动校验失败、收菜核心失败或用户停止。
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
        self._open_grp("[车队经营]", "session")
        if self._auto_buy_parts:
            start_msg = f"收菜，并按「{_SCOPE_LABELS[self._buy_scope]}」范围买配件"
        else:
            start_msg = "仅收菜"
        self._tlog(start_msg, layer="detail")
        ok = False
        # 未走到任何已知出口（跑图异常）时按 failure 收尾，不让业务卡悬空。
        outcome = "failure"
        try:
            # 开组后的所有出口都在 try 内：图加载/跑图失败也不能漏收组
            graph = NavGraph(self.ctx)
            graph.add_plugin(RES_DIR / "pipeline", RES_DIR / "image")
            # 大厅锚点（motorcade.点返回 的 next 终点）与清场/结算的规格节点
            # （startup.spec.*）都取自启动链 bundle；位置定义只有 builtin_steps 一份，
            # 装配时一并 post（业务层引用通用层，方向合法）
            graph.add_plugin(STARTUP_PIPELINE, STARTUP_IMAGE_DIR)
            self._graph = graph
            self._sync_log_group()   # 图对象晚于开组创建：补一次组号同步
            if not graph.load():
                self._tlog("资源加载失败，未开始", "ERROR", layer="report")
                return False
            # 模块自包含：上游可能停在经理大厅，先归一到赛车大厅再收菜。
            if not graph.run(STARTUP_HALL_NORMALIZE, reached="startup.done",
                             deadline_s=STARTUP_HALL_NORMALIZE_S):
                if not self._running() or graph.last_outcome == "stopped":
                    self._tlog("已停止，收菜未完成", "INFO", layer="report")
                    outcome = "incomplete"
                else:
                    self._tlog(f"收菜未完成（大厅归一失败：{graph.last_outcome}）",
                               "ERROR", layer="report")
                    outcome = "failure"
                return False
            ok = graph.run("motorcade.boot", reached=_MAP_EXIT,
                           terminals={"startup.anchor.hall_race": "hall_fallback"},
                           deadline_s=RUN_DEADLINE_S)
            at_map = ok
            if not ok and graph.last_outcome == "hall_fallback":
                # 出口没认到、图按老路经「点返回」退回了大厅：任务走完了，按完成
                # 处理，但如实记降级——这一步没停在预期位置，商店段会走大厅入口。
                self._tlog("未识别地图出口，已按原路退回大厅", "WARNING",
                           layer="detail")
                ok = True
                at_map = False
            if not ok:
                if not self._running() or graph.last_outcome == "stopped":
                    # 玩家主动停止不是故障：业务卡记未完成，停止事实用 INFO。
                    self._tlog("已停止，收菜未完成", "INFO", layer="report")
                    outcome = "incomplete"
                else:
                    self._tlog(f"收菜未完成（{graph.last_outcome}）", "ERROR",
                               layer="report")
                    outcome = "failure"
                return False
            # 收菜完成：默认 success，降级与商店段在下面按实况覆盖。
            outcome = "success"
            if at_map and not self._auto_buy_parts:
                # 收菜停在地图主界面；关着自动购买时，退回大厅是本模块的收尾责任。
                if return_to_hall(graph, shop_flow.HALL_ANCHOR):
                    self._tlog("收菜完成，已回大厅", layer="report")
                elif not self._running():
                    # 退大厅途中被停止：整项仍算未完成，不把玩家操作写成降级。
                    self._tlog("已停止，退回大厅未完成", "INFO", layer="report")
                    outcome = "incomplete"
                    return False
                else:
                    self._tlog("收菜完成，退回大厅未确认", "WARNING",
                               layer="report")
                    outcome = "warning"
            elif at_map:
                self._tlog("收菜完成，进入商店", layer="detail")
            else:
                self._tlog("收菜完成，已回大厅",
                           layer="detail" if self._auto_buy_parts else "report")
            if self._auto_buy_parts:
                ok, outcome = self._run_shop_phase(graph)
            return ok
        except BaseException:
            outcome = "failure"
            raise
        finally:
            self._end_grp(outcome)

    def _running(self) -> bool:
        # 启动前（ctx 尚未建立）问「还在跑吗」按「在跑」处理：没有证据表明已停。
        lifecycle = getattr(self.ctx, "lifecycle", None) if self.ctx is not None else None
        return bool(getattr(lifecycle, "running", True))

    def _run_shop_phase(self, graph: NavGraph) -> tuple[bool, str]:
        """收菜完成后的商店购买段（只写组内日志，不开组、不收组）。

        返回 `(running, outcome)`：`running` 保持原语义（用户停止时 False），
        `outcome` 是本段对业务卡终态的贡献。商店段除主动停止外的故障一律降级：
        收菜已经完成，不能因为买不到配件让整张卡失败。
        """
        ctx = self.ctx
        assert ctx is not None, "离线模式（ctx=None）不可调用商店段"
        self._tlog("开始购买配件", layer="detail")
        try:
            params = load_scan_params()
            buyer = shop_flow.ShopBuyer(
                graph=graph,
                ctx=ctx,
                params=params,
                cfg=shop_flow.ShopFlowConfig(scope=self._buy_scope),
                log=self._tlog,
            )
            buyer.run()
        except Exception as exc:  # noqa: BLE001 —— 商店段故障不拖垮已完成的收菜
            if not ctx.lifecycle.running:
                self._tlog("已停止，购买未完成", "INFO", layer="report")
                return False, "incomplete"
            self._tlog(f"商店异常详情：{type(exc).__name__}: {exc}",
                       "WARNING", layer="detail")
            self._tlog("收菜已完成；商店异常，已跳过", "WARNING", layer="report")
            return True, "warning"
        if not ctx.lifecycle.running:
            self._tlog("已停止，购买未完成", "INFO", layer="report")
            return False, "incomplete"
        return self._shop_outcome(buyer)

    def _shop_outcome(self, buyer) -> tuple[bool, str]:
        """把商店段的收口事实映射成业务卡终态与玩家可读的正文。"""
        purchased = int(getattr(buyer, "purchased", 0) or 0)
        outcome = str(getattr(buyer, "last_outcome", "") or "")
        if getattr(buyer, "last_leave_ok", None) is False:
            bought = f"已买 {purchased} 笔，" if purchased else ""
            self._tlog(f"收菜已完成；{bought}买完退回大厅未确认", "WARNING",
                       layer="report")
            return True, "warning"
        if outcome == "completed" and getattr(buyer, "range_confirmed", False):
            msg = (f"收菜完成，已买 {purchased} 笔配件"
                   if purchased else "收菜完成，商店无可买配件")
            self._tlog(msg, layer="report")
            return True, "success"
        reason = _SHOP_WARNING_REASONS.get(outcome, "有商品没认全，未买全")
        if purchased:
            msg = f"收菜已完成；已买 {purchased} 笔，{reason}"
        else:
            msg = f"收菜已完成；{reason}，本次未购买"
        self._tlog(msg, "WARNING", layer="report")
        return True, "warning"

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
