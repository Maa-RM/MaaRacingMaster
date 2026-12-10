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
2. 经理大厅 → 比赛主选择 → 竞技场（免费 6 次、强制自动技能）→ 打开选对手弹窗；
3. 插件读三行「总战力」，点最低那行的「挑战」（不按固定行，末位可能反而是红名强敌）；
4. 比赛段：开场「跳过」→ 倍速只在读到 x1/x2 时点到 x3 → 胜利/结果页继续 →
   段位「下一步」→「退出」；一场完成回到竞技场或选对手页；
5. 竞技场次数条给的是余量「X/N」，今日已挑战 = N - X；本次只补到 ``TARGET_RACES`` 场，
   且不超过剩余次数；已满 4 场直接收工，中途看到付费次数文案同样即停；
6. 逐层返回经理大厅收尾，不领取任何奖励。

**现状**：第一版，按一份真机录像标定 ROI；其余页面尚待在真机上逐次核对。
ROI 偏紧会把文字截断成读不出的残句（2026-12-09 真机：入口 ROI 左边界切掉
「车」字，整轮 17s 没有任何点击），调整后须用真机帧回放确认。
"""

from __future__ import annotations

import re
import time

from maaracing_master.core.base import ActivityContext, ActivityModule
from maaracing_master.core.logger import logger
from maaracing_master.core.nav_graph import NavGraph
from maaracing_master.core.ocr import OcrBlock, get_det_engine
from maaracing_master.core.trace_sink import get_trace_sink

from . import IMAGE_DIR, PIPELINE_DIR
from .manifest import ID as _PLUGIN_ID

# 从当前所在大厅走到选对手弹窗的总时限（秒）：含切模式、两次页面加载。
ENTRY_DEADLINE_S = 180.0
# 单场竞技场总时限（秒，兜底墙钟）：选好对手后含开场、战斗、两段结算。
# 录像 3x 速度单场约 84s；按 1x 留足余量。
RACE_DEADLINE_S = 600.0
# 三场后回经理大厅的时限（逐层返回 + 奖励弹窗）。
RETURN_DEADLINE_S = 120.0
# 单次运行最多跑几场：4 场在 3 场必达的基础上留一场余量（超限/碰撞等随机任务偶发不触发）。
# 竞技场显示的是余量（X/N），今日已挑战 = N - X；本次只补到 4 场为止，且不超过剩余次数。
TARGET_RACES = 4

# 竞技场底部「今日免费挑战次数:X/6」：主页在 y≈0.86，选对手弹窗在 y≈0.75，两处都收。
_FREE_ZONE = (0.70, 0.72, 0.90, 0.92)
_FREE_RE = re.compile(r"今日免费挑战次数[^0-9]*([0-9]+)\s*/\s*([0-9]+)")
# 选对手弹窗右侧面板：三行对手与各自的「挑战」按钮都在这一区。
_OPPONENT_ZONE = (0.44, 0.26, 0.98, 0.78)
_POWER_RE = re.compile(r"总战力[^0-9]*([0-9]+)")
# 点「挑战」后的结果等待上限（秒）。
_CLICK_TIMEOUT_S = 5.0
# 读数不可用时的退路：最下面一行的挑战按钮（上一版固定坐标）。
_FALLBACK_ROW = (0.806, 0.624, (0.77, 0.58, 0.86, 0.68))


def free_attempts_readout(blocks: list[OcrBlock]) -> tuple[int, int] | None:
    """从「今日免费挑战次数:X/N」读出 (剩余 X, 总次数 N)；读不到返回 None。

    界面斜杠前后都是余量口径：X 是今天还剩几次，N 是每天的免费总数，
    因此今天已挑战次数 = N - X。
    """
    for block in blocks:
        m = _FREE_RE.search(block.text.replace(" ", ""))
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


def pick_weakest_opponent(blocks: list[OcrBlock]) -> OcrBlock | None:
    """从对手列表文字块里挑「总战力」最低的一行，返回该行「挑战」按钮块。

    列表固定三行，但末位不保证最弱（实测出现过红色强敌）。按同一行内的
    纵向位置配对「总战力」与「挑战」，不依赖 OCR 返回顺序。
    """
    def mid_y(block: OcrBlock) -> float:
        return (block.rect[1] + block.rect[3]) / 2.0

    powers: list[tuple[int, float]] = []
    for block in blocks:
        m = _POWER_RE.search(block.text.replace(" ", ""))
        if m:
            powers.append((int(m.group(1)), mid_y(block)))
    if not powers:
        return None

    best: tuple[int, OcrBlock] | None = None
    for block in blocks:
        if "挑战" not in block.text:
            continue
        power, power_y = min(powers, key=lambda p: abs(p[1] - mid_y(block)))
        # 行距约 0.11；超过半行就不算同一行，避免把邻行的战力配错。
        if abs(power_y - mid_y(block)) > 0.06:
            continue
        if best is None or power < best[0]:
            best = (power, block)
    return best[1] if best else None


class ManagerDailyModule(ActivityModule):
    """车队经理每日小任务：进经理大厅、跑竞技场、回大厅收尾。"""

    ID = _PLUGIN_ID
    NAME = "车队经理日常"

    # 封面由核心解析成 URL 下发（core/covers.py），声明相对本插件 resources/ 的文件名。
    COVER = "cover.jpg"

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
        target = TARGET_RACES   # 到竞技场读到免费剩余次数后再收敛
        outcome = "failure"    # 未走到任何已知出口（异常）按失败收尾，不让卡片悬空
        trace = get_trace_sink("manager_daily")
        self._open_grp("[车队经理日常]")
        try:
            graph = NavGraph(self.ctx)
            graph.add_plugin(PIPELINE_DIR, IMAGE_DIR)
            self._graph = graph
            self._sync_log_group()   # 图对象晚于开组创建：补一次组号同步
            trace.set_run_id(f"md-{time.time_ns()}")
            self._tlog(f"开始：按免费剩余次数跑，最多 {TARGET_RACES} 场", layer="report")

            attempt = 0
            while attempt < target:
                attempt += 1
                stage = f"race-{attempt}"
                trace.begin_stage(stage)
                t0 = time.monotonic()
                # 第一段只负责走到选对手弹窗；选哪一行由插件按战力决定。
                # 起跑时若压在上一轮的结算页上，先点完结算再重新找选对手页，
                # 不把「清残留」误判成一场失败。
                while True:
                    reached_list = graph.run(
                        "manager_daily.boot",
                        reached="manager_daily.选对手就绪",
                        deadline_s=ENTRY_DEADLINE_S,
                        terminals={
                            "manager_daily.付费次数用完": "paid_exhausted",
                            "manager_daily.一场完成": "leftover_finished",
                        },
                    )
                    last = graph.last_outcome
                    if last == "leftover_finished":
                        self._tlog("清掉上一轮残留的结算页，继续进选对手", layer="detail")
                        continue
                    break
                # 第一次到选对手弹窗时读「今日免费挑战次数:X/N」：
                # 界面给的是余量，今天已挑战 = N - X。每日目标 4 场按已挑战量补足，
                # 不再把「剩余几次」直接当成「本次要跑几场」。
                if attempt == 1 and reached_list:
                    readout = self._read_free_attempts()
                    if readout is not None:
                        remaining, total = readout
                        used = max(0, total - remaining)
                        target = min(TARGET_RACES - used, remaining)
                        if target <= 0:
                            trace.append({"kind": "race", "race_no": attempt, "ok": False,
                                          "outcome": "daily_done",
                                          "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1)})
                            trace.end_stage(stage)
                            self._tlog(
                                f"今日已挑战 {used} 场（免费剩余 {remaining}/{total}），"
                                f"达到 {TARGET_RACES} 场目标，不再挑战",
                                layer="report")
                            outcome = "success"
                            break
                        self._tlog(
                            f"今日已挑战 {used} 场（免费剩余 {remaining}/{total}），"
                            f"本次补 {target} 场", layer="detail")
                ok = False
                if reached_list:
                    if self._choose_opponent(graph):
                        ok = graph.run(
                            "manager_daily.race_boot",
                            reached="manager_daily.一场完成",
                            deadline_s=RACE_DEADLINE_S,
                        )
                        last = graph.last_outcome
                    else:
                        last = "opponent_failed"
                elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
                trace.append({"kind": "race", "race_no": attempt, "ok": ok,
                              "outcome": last or "", "elapsed_ms": elapsed_ms})
                trace.end_stage(stage)
                if ok:
                    races_done += 1
                    self._tlog(f"第 {attempt} 场完成", layer="report")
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
                self._tlog(f"第 {attempt} 场未完成（{last}），停止挑战", "WARNING",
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
                              "target": target, "outcome": outcome})
            except Exception:  # noqa: BLE001 —— 流水写不进去不得影响业务收尾
                pass
            self._end_grp(outcome)

    def _read_free_attempts(self) -> tuple[int, int] | None:
        """读当前页「今日免费挑战次数:X/N」的 (剩余, 总数)；取帧/读数不可用返回 None。"""
        assert self.ctx is not None
        try:
            frame, _fid, _ts, _age = self.ctx.capture.frame_with_age()
        except Exception:  # noqa: BLE001 —— 取帧失败按读数不可用处理
            return None
        if frame is None:
            return None
        blocks = get_det_engine().recognize_blocks_in(frame, _FREE_ZONE, min_score=0.5)
        return free_attempts_readout(blocks or [])

    def _choose_opponent(self, graph: NavGraph) -> bool:
        """在选对手弹窗里挑总战力最低的一行并点它的「挑战」。

        读数不可用（取帧失败/OCR 空）时退回最下面一行；两者都失败返回 False，
        由调用方按「没做满」收尾。
        """
        assert self.ctx is not None
        chosen: OcrBlock | None = None
        try:
            frame, _fid, _ts, _age = self.ctx.capture.frame_with_age()
        except Exception:  # noqa: BLE001 —— 取帧失败按读数不可用处理
            frame = None
        if frame is not None:
            blocks = get_det_engine().recognize_blocks_in(
                frame, _OPPONENT_ZONE, min_score=0.5)
            chosen = pick_weakest_opponent(blocks or [])
        if chosen is not None:
            x1, y1, x2, y2 = chosen.rect
            self._tlog("选对手：点总战力最低的一行", layer="detail")
            return graph.click((x1 + x2) / 2, (y1 + y2) / 2, chosen.rect,
                               _CLICK_TIMEOUT_S)
        self._tlog("对手列表读数不可用，按最下面一行挑战", "WARNING", layer="detail")
        cx, cy, box = _FALLBACK_ROW
        return graph.click(cx, cy, box, _CLICK_TIMEOUT_S)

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
