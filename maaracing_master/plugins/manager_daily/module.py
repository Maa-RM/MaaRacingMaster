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
3. 插件读三行「总战力」，优先打**绿色**（战力低于我方）里最低的那行；三行全红时
   先用「免费刷新」重刷（限当日免费次数），刷不出绿再退回最低战力那行——着色只能
   说明纸面强弱，实测输赢与它不严格对应（见「现状」）；
4. 比赛段：开场「跳过」→ 倍速只在读到 x1/x2 时点到 x3 → 胜负横幅点继续 →
   赛中「暂避锋芒」选「结算比赛」→ 段位「下一步」→「退出」；
   一场完成回到竞技场或选对手页；
5. 竞技场次数条给的是余量「X/N」，今日已挑战 = N - X；本次只补到 ``TARGET_RACES`` 场，
   且不超过剩余次数；已满 4 场直接收工，中途看到付费次数文案同样即停；
6. 逐层返回经理大厅收尾，不领取任何奖励。

**现状**：第一版，按一份真机录像标定 ROI；其余页面尚待在真机上逐次核对。
ROI 偏紧会把文字截断成读不出的残句（2026-12-09 真机：入口 ROI 左边界切掉
「车」字，整轮 17s 没有任何点击），调整后须用真机帧回放确认。

**2026-12-11 真机（4 场，3 胜 1 负）**：
- 总战力数字的着色严格等于「与我方比」——我方 42574，`29700`/`29717` 为绿、其余全红，
  红绿像素计数在 1590~1720 之间、无中间态，判色比读我方战力再比数稳。
- 但着色不等于胜负：赢过 53323（高出 25%），也输给 51139（高出 20%）。故选对手只把
  绿当**优先序**，不当能否开打的判据；全红到底仍要打。
- 失败局会弹「暂避锋芒」（己方积分无法反超、赛果已锁定），界面自 001164 起逐像素静止，
  直到人工点「结算比赛」才继续（实测 21s）。没人点就会一直冻到 ``RACE_DEADLINE_S``
  超时、这一天余下场次全废——所以 pipeline 里必须有这个节点。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import cv2
import numpy as np

from maaracing_master.core.base import ActivityContext, ActivityModule
from maaracing_master.core.image_io import to_bgr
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
# 「免费刷新:X/N」按钮（弹窗右上）。免费次数用完后文案会转成付费口径，本正则只认
# 「免费刷新」四个字——读不到就当作刷新不可用，宁可不刷也不能点成付费。
_REFRESH_RE = re.compile(r"免费刷新[^0-9]*([0-9]+)\s*/\s*([0-9]+)")
# 点完刷新等列表重绘的上限与轮询间隔（秒）。判据是「免费余量变小」，不靠盲等。
_REFRESH_TIMEOUT_S = 3.0
_REFRESH_POLL_S = 0.3
# 单次选对手最多刷新几次：正常受当日免费次数约束，这里只是防打转的硬上限。
REFRESH_MAX = 6
# 弱于我方（界面显示为绿色）的判据：战力数字里的饱和绿像素数。界面着色由客户端按
# 「总战力 > 我方竞技场总战力 → 红，否则绿」决定（同战力算绿）。2026-12-11 四份真机
# 列表实测：绿行 1653~1720 个饱和绿像素、红行 0 个（红行是 1592~1636 个红像素），
# 无中间态，取 300 作下限足够宽。
_GREEN_HUE = (35, 95)
_GREEN_SAT_MIN = 60
_GREEN_VAL_MIN = 90
_GREEN_MIN_PIXELS = 300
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


@dataclass(frozen=True)
class OpponentRow:
    """选对手弹窗里的一行：总战力读数、读数所在框、同行「挑战」按钮。"""

    power: int
    power_rect: tuple[float, float, float, float]
    challenge: OcrBlock


def _mid_y(rect) -> float:
    return (rect[1] + rect[3]) / 2.0


def opponent_rows(blocks: list[OcrBlock]) -> list[OpponentRow]:
    """把「总战力」与同行的「挑战」按纵向位置配对，返回候选行。

    列表固定三行，但末位不保证最弱（实测出现过红色强敌），所以行号不可信。
    行距约 0.11，超过半行就不配对，避免把邻行的战力配错；不依赖 OCR 返回顺序。
    """
    powers: list[tuple[int, tuple[float, float, float, float]]] = []
    for block in blocks:
        m = _POWER_RE.search(block.text.replace(" ", ""))
        if m:
            powers.append((int(m.group(1)), block.rect))
    if not powers:
        return []
    rows: list[OpponentRow] = []
    for block in blocks:
        if "挑战" not in block.text:
            continue
        power, rect = min(powers, key=lambda p: abs(_mid_y(p[1]) - _mid_y(block.rect)))
        if abs(_mid_y(rect) - _mid_y(block.rect)) > 0.06:
            continue
        rows.append(OpponentRow(power, rect, block))
    return rows


def pick_weakest_opponent(blocks: list[OcrBlock]) -> OcrBlock | None:
    """从候选行里挑总战力最低的一行，返回该行「挑战」按钮块；无候选返回 None。"""
    rows = opponent_rows(blocks)
    if not rows:
        return None
    return min(rows, key=lambda r: r.power).challenge


def refresh_block(blocks: list[OcrBlock]) -> OcrBlock | None:
    """选对手弹窗右上「免费刷新:X/N」按钮块。

    免费次数用完后文案会转成付费口径，那时本函数返回 None——调用方据此停止刷新，
    绝不按固定坐标去点（点空是小事，点成付费刷新是花钱）。
    """
    for block in blocks:
        if _REFRESH_RE.search(block.text.replace(" ", "")):
            return block
    return None


def refresh_readout(blocks: list[OcrBlock]) -> tuple[int, int] | None:
    """从「免费刷新:X/N」读出 (剩余 X, 总数 N)；读不到返回 None。"""
    block = refresh_block(blocks)
    if block is None:
        return None
    m = _REFRESH_RE.search(block.text.replace(" ", ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def row_is_weaker(frame_rgb: np.ndarray | None, rect) -> bool:
    """该行总战力数字是否为绿色（界面口径 = 战力**不高于**我方）。

    只判颜色、不读我方战力：数字着色本身就是游戏给出的强弱对比，比「先读我方
    总战力再比数」少一次读数、少一个 ROI，也不会被数字截断坑到。客户端判据是
    ``combatPower > myTotalCombatPower and "red" or "green"``（对手行组件），所以
    同战力也算绿。阈值见 `_GREEN_*` 常量（2026-12-11 四份真机列表标定：
    绿行 1653~1720 个饱和绿像素，红行为 0）。
    """
    if frame_rgb is None:
        return False
    h, w = frame_rgb.shape[:2]
    x1, y1 = int(rect[0] * w), int(rect[1] * h)
    x2, y2 = int(rect[2] * w), int(rect[3] * h)
    if x2 - x1 < 2 or y2 - y1 < 2:
        return False
    # 入口帧是 RGB；OpenCV 的 HSV 按 BGR 序算色相，翻一次再算（见 core/image_io）。
    patch = to_bgr(frame_rgb[y1:y2, x1:x2])
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    mask = (
        (sat >= _GREEN_SAT_MIN)
        & (val >= _GREEN_VAL_MIN)
        & (hue >= _GREEN_HUE[0])
        & (hue <= _GREEN_HUE[1])
    )
    return int(np.count_nonzero(mask)) >= _GREEN_MIN_PIXELS


def weaker_rows(frame_rgb: np.ndarray | None,
                rows: list[OpponentRow]) -> list[OpponentRow]:
    """从候选行里挑出「比我方弱」的那些（绿色）；取不到帧返回空表。"""
    if frame_rgb is None:
        return []
    return [row for row in rows if row_is_weaker(frame_rgb, row.power_rect)]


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

    def _opponent_snapshot(self) -> tuple[np.ndarray | None, list[OcrBlock]]:
        """取当前帧 + 选对手弹窗右侧面板的文字块；取帧或识别不可用返回 (None, [])。"""
        assert self.ctx is not None
        try:
            frame, _fid, _ts, _age = self.ctx.capture.frame_with_age()
        except Exception:  # noqa: BLE001 —— 取帧失败按读数不可用处理
            return None, []
        if frame is None:
            return None, []
        try:
            blocks = get_det_engine().recognize_blocks_in(
                frame, _OPPONENT_ZONE, min_score=0.5)
        except Exception:  # noqa: BLE001 —— 识别异常同样按读数不可用处理
            return frame, []
        return frame, list(blocks or [])

    def _refresh_list(self, graph: NavGraph, blocks: list[OcrBlock]) -> bool:
        """点一次「免费刷新」并等列表重绘；不可刷、点不到或判据不可核都返回 False。

        生效判据是「免费刷新**余量变小**」（`got[0] < before[0]`），不是「读数变了」：
        读数读不到时是 `None`，`None != before` 为真，会把「没点上 / OCR 读空」也算成
        刷新成功（与 P0-2 同一类错判）。OCR 把数字读飘（3/6 读成 4/6）同样不算成功。

        最后一次免费刷新点完按钮转付费文案、读数变 None，这一下判据不可核——返回
        False，但列表**确实可能已经换了一批**，调用方必须重采快照后再选对手。
        """
        button = refresh_block(blocks)
        before = refresh_readout(blocks)
        if button is None or before is None or before[0] <= 0:
            return False
        x1, y1, x2, y2 = button.rect
        if not graph.click((x1 + x2) / 2, (y1 + y2) / 2, button.rect, _CLICK_TIMEOUT_S):
            return False
        deadline = time.monotonic() + _REFRESH_TIMEOUT_S
        while True:
            time.sleep(_REFRESH_POLL_S)
            got = refresh_readout(self._opponent_snapshot()[1])
            # 只认「读到、且余量比点之前更少」：读不到数（None）是「不知道」，
            # 不是「变了」；OCR 读飘（3/6 读成 4/6）同样不算成功。
            if got is not None and got[0] < before[0]:
                return True
            if time.monotonic() >= deadline:
                self._tlog(
                    f"免费刷新后 {_REFRESH_TIMEOUT_S:.1f}s 内没能确认次数变化"
                    "（读不到数也按未生效），本次不计入刷新次数",
                    "WARNING", layer="detail")
                return False

    def _choose_opponent(self, graph: NavGraph) -> bool:
        """挑一行挑战：绿色（弱于我方）优先，三行全红先用免费刷新，刷不到仍打最低战力。

        着色只说明纸面强弱，实测输赢与它不严格对应（赢过高出 25% 的红名、也输过
        只高 20% 的红名），所以「全红」不是放弃的理由，绿只当优先序用。免费刷新每天
        6 次、当前从未用过，单次约 1.5s，白不用。

        读数完全不可用（取帧失败 / OCR 空）时退回最下面一行的固定坐标；两者都失败
        返回 False，由调用方按「没做满」收尾。
        """
        frame, blocks = self._opponent_snapshot()
        rows = opponent_rows(blocks)
        weaker = weaker_rows(frame, rows)

        refreshed = 0
        clicks = 0
        while not weaker and refreshed < REFRESH_MAX and rows:
            ok = self._refresh_list(graph, blocks)
            clicks += 1
            # 点过之后列表一定重绘：判据核得上要重采，核不上（末次免费刷新转付费
            # 文案、OCR 读飘）同样要重采——拿点击前的 rows 去点屏幕上已经换掉的
            # 新对手，会点错行、日志里的战力也对不上。
            frame, blocks = self._opponent_snapshot()
            rows = opponent_rows(blocks)
            weaker = weaker_rows(frame, rows)
            if not ok:
                break
            refreshed += 1
        if clicks:
            readout = refresh_readout(blocks)
            left = f"{readout[0]}/{readout[1]}" if readout else "?"
            unverified = "，末一次判据不可核（已按重采后的列表选对手）" if clicks > refreshed else ""
            self._tlog(
                f"三行都比我方强，免费刷新 {refreshed} 次后三行总战力 "
                f"{[row.power for row in rows]}（绿 {[row.power for row in weaker]}），"
                f"免费刷新余 {left}{unverified}", layer="detail")

        if weaker:
            best = min(weaker, key=lambda row: row.power)
            self._tlog(f"选对手：打绿色里最低的一行（总战力 {best.power}）", layer="detail")
            return self._click_row(graph, best)
        if rows:
            best = min(rows, key=lambda row: row.power)
            self._tlog(
                f"没有绿色候选（刷新 {refreshed} 次），仍按最低战力 {best.power} 挑战",
                "WARNING", layer="detail")
            return self._click_row(graph, best)
        self._tlog("对手列表读数不可用，按最下面一行挑战", "WARNING", layer="detail")
        cx, cy, box = _FALLBACK_ROW
        return graph.click(cx, cy, box, _CLICK_TIMEOUT_S)

    @staticmethod
    def _click_row(graph: NavGraph, row: OpponentRow) -> bool:
        """点该行的「挑战」按钮（坐标取识别框中心，不写死百分比）。"""
        x1, y1, x2, y2 = row.challenge.rect
        return graph.click((x1 + x2) / 2, (y1 + y2) / 2, row.challenge.rect,
                           _CLICK_TIMEOUT_S)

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
