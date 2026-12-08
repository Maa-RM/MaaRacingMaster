# -*- coding: utf-8 -*-
"""车队经营 · 经营商店购买流程（状态机）。

分层约定：
- **识别与判定**在 `shop.py`（纯函数，吃一帧 + 文字块）；
- **动作与页面**全在本文件，且一律通过图节点执行——进退商店、点卡、最大、购买、
  关弹窗都是 `motorcade._shop.*` 的 `_module_driven` 单发节点，读写位置由 pipeline
  真源持有；
- **稳定等待归图**：页面切换点的 `pre_wait_freezes` 由节点承担，本文件只校验帧龄。

买卖一次的开支判断只看购买弹窗里的「消耗」；货架价格会读错十倍，不参与决策。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from maaracing_master.core.hall_return import return_to_hall
from maaracing_master.core.nav_graph import PROBE_BUDGET_S, ProbeOutcome
from maaracing_master.core.ocr import OcrBlock, RapidOcrEngine, get_det_engine

from . import shop

HALL_ANCHOR = "startup.anchor.hall_race"

# 单发节点（识别 + 动作一次，无路由）
NODE_OPEN_HALL = "motorcade._shop.点经营"
NODE_CONFIRM_MAP = "motorcade.__confirm.经营主页"
NODE_MARKET = "motorcade._shop.点交易中心"
NODE_MARKET_DETAIL = "motorcade._shop.__确认详情"
NODE_ENTER_SHOP = "motorcade._shop.点前往兑换"
NODE_SHOP_READY = "motorcade._shop.__确认商店"
NODE_BUY_DIALOG = "motorcade._shop.购买弹窗"
NODE_MAX = "motorcade._shop.点最大"
NODE_BUY = "motorcade._shop.点购买"
NODE_CLOSE = "motorcade._shop.点关闭叉"
NODE_BACK = "motorcade._shop.点返回"
NODE_NO_MONEY = "motorcade._shop.资金不足"
NODE_REWARD = "motorcade._shop.奖励"

# 时限（秒）与轮次：这些是节奏旋钮，不是屏幕事实
ENTRY_HALL_S = 25.0
MAP_PROBE_S = 1.0
ENTRY_SHOP_S = 40.0
SHOP_DEADLINE_S = 300.0
CLICK_S = 5.0
NODE_SHORT_S = 4.0
DIALOG_WAIT_S = 8.0
OUTCOME_WAIT_S = 8.0
RECONCILE_WAIT_S = 0.8
FRAME_AGE_MAX_MS = 400.0
MAX_PURCHASES = 12
MAX_RESCAN = 1
RESCAN_GAP_S = 0.6
POLL_S = 0.25

_RESULT_BOUGHT = "bought"
_RESULT_BOUGHT_UNCONFIRMED = "bought_unconfirmed"
_RESULT_SOLD_OUT = "sold_out"
_RESULT_NO_MONEY = "unaffordable"
_RESULT_UNKNOWN = "unknown"
_RESULT_STOPPED = "stopped"

_DIGITS_RE = re.compile(r"\d+")


def _probe_budget(deadline: float) -> float:
    """单次探针预算不超过业务等待的剩余量；耗尽返回 0，调用方不得再开新查询。"""
    return max(0.0, min(PROBE_BUDGET_S, deadline - time.monotonic()))


def _card_key(item: shop.ShopItem) -> tuple[str, int | None]:
    """卡的身份 = 品名 + 货架价。买掉一张后整排会前移，卡位（行列）不能当身份。"""
    return item.name, item.price


class LogFn(Protocol):
    """日志回调：等级缺省 INFO，与模块的 `_tlog` 签名一致。"""

    def __call__(self, msg: str, level: str = "INFO", *,
                 layer: str = "detail") -> None: ...


@dataclass(frozen=True)
class ShopFlowConfig:
    """本次商店段的用户配置（由模块配置面折算而来）。"""

    scope: str = "epic_high"
    max_purchases: int = MAX_PURCHASES


class ShopBuyer:
    """进店 → 扫卡 → 买 → 对账 → 退店的完整流程。

    构造注入依赖，便于离线单测：`graph` 只需实现 run/probe/click，`ctx` 只需
    lifecycle.running，`log(msg, level)` 记日志。
    """

    def __init__(self, *, graph, ctx, params: dict, cfg: ShopFlowConfig,
                 log: LogFn, ocr: RapidOcrEngine | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._graph = graph
        self._ctx = ctx
        self._params = params
        self._cfg = cfg
        # 商店内部保留过程证据，模块在购买和退场都结束后汇报结果。
        def _shop_log(msg: str, level: str = "INFO") -> None:
            log(msg, level, layer="detail")

        self._log = _shop_log
        self.raw_log = log
        self._ocr = ocr if ocr is not None else RapidOcrEngine()
        self._sleep = sleep
        self.purchased = 0
        # 结构化收口：模块据此提交业务卡终态，不再从布尔值与日志文本反推。
        # last_outcome 取 entered / completed / stopped / enter_failed /
        # shelf_unreadable / shelf_blank / purchase_unknown / purchase_unconfirmed /
        # range_unconfirmed / purchase_limit / deadline。
        # 其中只有 completed（+ range_confirmed）是「确实没有可买」：shelf_blank 是
        # 「一格品名都没读到」，range_unconfirmed 是「有可买但读不全」，二者才配 warning。
        self.last_outcome = "not_started"
        # 是否已确认「范围内没有待处理项」（仅正常扫到无候选且未确认数为 0 时为 True）。
        self.range_confirmed = False
        # 退场是否确认：None = 未尝试（停止或未进店），True/False = 退大厅的结果。
        self.last_leave_ok: bool | None = None
        # 弹窗确认已售罄的卡（品名 + 货架价）：货架残读会把它继续当候选，本轮不再点它。
        self._sold_cards: set[tuple[str, int | None]] = set()

    # ------------------------------------------------------------------ 主流程

    def run(self) -> bool:
        """跑完一整段商店购买。返回 False = 被用户停止或进店失败。"""
        self.last_outcome = "running"
        self.range_confirmed = False
        self.last_leave_ok = None
        if not self._enter():
            return False
        try:
            self._buy_loop()
        finally:
            self._leave()
        return self._running()

    def _running(self) -> bool:
        return bool(getattr(self._ctx.lifecycle, "running", True))

    def _enter(self) -> bool:
        """经营地图 → 交易中心 → 经营商店。任一步不到即放弃本段。

        收菜段现在停在地图主界面交棒，所以先探测「交易中心」铭牌：命中就直接往
        交易中心走，不再从大厅重新进图；探不到才回退到原来的大厅入口。

        全部走 `_module_driven` 单发节点：图里带 next 的节点会把流程带进收菜轮询表，
        所以这里一步一点一确认，超时由本文件兜。

        `NOT_READY` 是「这次没查成」，不能当作「页面不在」去回退大厅或重试进店：
        未知页面上的入口动作可能点错东西，也可能重复开一笔流程。直接放弃本段。
        """
        market = self._wait_probe(NODE_MARKET, MAP_PROBE_S)
        if market is ProbeOutcome.NOT_READY:
            self._log("交易中心查询未取得结果，本次不进入商店", "WARNING")
            return self._give_up("enter_failed")
        if market is not ProbeOutcome.HIT:
            if not self._graph.run(NODE_OPEN_HALL, deadline_s=ENTRY_HALL_S):
                self._log("未能进入经营地图，跳过商店", "WARNING")
                return self._give_up("enter_failed")
            if self._wait_probe(NODE_CONFIRM_MAP, ENTRY_HALL_S) is not ProbeOutcome.HIT:
                self._log("未能确认经营地图，跳过商店", "WARNING")
                return self._give_up("enter_failed")
        for attempt in range(2):
            if not self._running():
                return self._give_up("enter_failed")
            if not self._graph.run(NODE_MARKET, deadline_s=NODE_SHORT_S):
                self._log(f"进店第 {attempt + 1} 次未到位，重试", "WARNING")
                self._sleep(RESCAN_GAP_S)
                continue
            detail = self._wait_probe(NODE_MARKET_DETAIL, DIALOG_WAIT_S)
            if detail is ProbeOutcome.NOT_READY:
                self._log("交易中心详情查询未取得结果，本次不进入商店", "WARNING")
                return self._give_up("enter_failed")
            if detail is not ProbeOutcome.HIT:
                self._log(f"进店第 {attempt + 1} 次未到位，重试", "WARNING")
                self._sleep(RESCAN_GAP_S)
                continue
            if not self._graph.run(NODE_ENTER_SHOP, deadline_s=NODE_SHORT_S):
                self._log(f"进店第 {attempt + 1} 次未到位，重试", "WARNING")
                self._sleep(RESCAN_GAP_S)
                continue
            ready = self._wait_probe(NODE_SHOP_READY, DIALOG_WAIT_S)
            if ready is ProbeOutcome.NOT_READY:
                self._log("商店就绪查询未取得结果，本次不进入商店", "WARNING")
                return self._give_up("enter_failed")
            if ready is ProbeOutcome.HIT:
                self._log("已进入经营商店")
                self.last_outcome = "entered"
                return True
            self._log(f"进店第 {attempt + 1} 次未到位，重试", "WARNING")
            self._sleep(RESCAN_GAP_S)
        self._log("交易中心入口未打通，跳过商店", "WARNING")
        return self._give_up("enter_failed")

    def _give_up(self, outcome: str) -> bool:
        """进店失败收口：用户停止优先于入口失败，两者都写结构化原因。"""
        self.last_outcome = "stopped" if not self._running() else outcome
        return False

    def _wait_probe(self, node: str, timeout_s: float) -> ProbeOutcome:
        """反复只读探测某节点，直到命中或超时。

        超时时只认**最后一拍**的证据：期间见过有效未命中、之后一直没查成，不能
        拿早期 MISS 驱动入口退路——最近一次观测已经是未知，页面状态就不再确定。
        """
        deadline = time.monotonic() + timeout_s
        last: ProbeOutcome = ProbeOutcome.NOT_READY
        while True:
            if not self._running():
                return ProbeOutcome.NOT_READY
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last
            budget = _probe_budget(deadline)
            if budget <= 0:
                return last
            outcome = self._graph.probe(node, budget_s=budget)
            if outcome is ProbeOutcome.HIT:
                return ProbeOutcome.HIT
            last = outcome
            self._sleep(POLL_S)

    def _leave(self) -> None:
        if not self._running():
            return
        self.last_leave_ok = bool(return_to_hall(self._graph, HALL_ANCHOR))
        if not self.last_leave_ok and self._running():
            self._log("退回大厅未确认，交由后续模块自行落位", "WARNING")

    # ------------------------------------------------------------------ 购买循环

    def _buy_loop(self) -> None:
        deadline = time.monotonic() + SHOP_DEADLINE_S
        rescanned = False
        while time.monotonic() < deadline and self.purchased < self._cfg.max_purchases:
            if not self._running():
                self.last_outcome = "stopped"
                return
            before = self._scan()
            if before is None:
                self.last_outcome = "shelf_unreadable"
                self._log("本帧没取到货架，结束购买", "WARNING")
                return
            self._log(self._summary(before))
            if not before.candidates:
                verdict = before.verdict
                if verdict == "blank":
                    self.last_outcome = "shelf_blank"
                    self._log("货架没读到可判读的品名，退出商店", "WARNING")
                    return
                if verdict == "partial":
                    if not rescanned:
                        rescanned = True
                        self._log("有卡没读明白，重扫一次", "WARNING")
                        self._sleep(RESCAN_GAP_S)
                        continue
                    self.last_outcome = "range_unconfirmed"
                    self._log("未确认扫全，退出商店", "WARNING")
                    return
                self.last_outcome = "completed"
                self.range_confirmed = True
                self._log("无可买项")
                return
            pending = [it for it in before.candidates
                       if _card_key(it) not in self._sold_cards]
            if not pending:
                # 剩下的候选都已在弹窗确认售罄，只是货架残读仍把它们当可买：
                # 再点只会重复撞弹窗，按「无可买」收口。
                if before.uncertain:
                    if not rescanned:
                        rescanned = True
                        self._log("有卡没读明白，重扫一次", "WARNING")
                        self._sleep(RESCAN_GAP_S)
                        continue
                    self.last_outcome = "range_unconfirmed"
                    self._log("未确认扫全，退出商店", "WARNING")
                    return
                self.last_outcome = "completed"
                self.range_confirmed = True
                self._log("剩余候选均已在弹窗确认售罄")
                return
            rescanned = False
            item = pending[0]
            result = self._buy_one(item)
            if result in (_RESULT_BOUGHT, _RESULT_BOUGHT_UNCONFIRMED):
                self.purchased += 1
                if result == _RESULT_BOUGHT_UNCONFIRMED:
                    # 本笔已买到，但界面没有确认恢复到可继续购买：不能再派下一笔。
                    if not self._running():
                        self.last_outcome = "stopped"
                    else:
                        self.last_outcome = "purchase_unconfirmed"
                        self._log("奖励弹窗未确认关闭，停止本轮后续购买", "WARNING")
                    return
                if not self._running():
                    # 单笔已确认后又收到停止：保留笔数，停止优先。
                    self.last_outcome = "stopped"
                    return
                self._reconcile(before)
                continue
            if not self._running():
                # 单笔动作期间被停止：停止优先于这笔的结果未确认。
                self.last_outcome = "stopped"
                return
            if result == _RESULT_STOPPED:
                self.last_outcome = "stopped"
                return
            if result == _RESULT_NO_MONEY:
                self._log(f"{item.name} 余额不足，继续看后面的卡", "WARNING")
                continue
            if result == _RESULT_SOLD_OUT:
                self._sold_cards.add(_card_key(item))
                continue
            self.last_outcome = "purchase_unknown"
            self._log("购买结果不明确，结束购买", "WARNING")
            return
        # 笔数上限或总时限先到：补一次只读收尾扫描。到限本身不是未完成，只有收尾
        # 仍见候选或未确认项才算未买全；范围确认无待处理项时按正常完成收口。
        final = self._scan()
        if final is not None:
            self._log(self._summary(final))
        if final is not None and final.verdict == "blank":
            self.last_outcome = "shelf_blank"
            self._log("货架没读到可判读的品名，退出商店", "WARNING")
            return
        if final is not None and final.verdict == "clear":
            self.last_outcome = "completed"
            self.range_confirmed = True
            self._log("无可买项")
            return
        if final is not None and final.verdict == "partial":
            self.last_outcome = "range_unconfirmed"
            self._log("未确认扫全，退出商店", "WARNING")
            return
        self.last_outcome = (
            "purchase_limit" if self.purchased >= self._cfg.max_purchases else "deadline")
        self._log(f"本轮购买结束（{self.purchased} 笔）")

    def _scan(self) -> shop.Selection | None:
        frame, _fid, _ts, age_ms = self._ctx.capture.frame_with_age()
        if frame is None:
            return None
        if age_ms > FRAME_AGE_MAX_MS:
            self._log(f"取到旧帧（{age_ms:.0f}ms），先丢掉这次扫描", "WARNING")
        blocks: list[OcrBlock] | None = get_det_engine().recognize_blocks_in(
            frame, self._params["shelf_zone"],
            min_score=float(self._params["text"]["block_min_score"]))
        if blocks is None:
            self._log("文字检测引擎不可用，跳过商店", "WARNING")
            return None
        return shop.scan(frame, blocks, self._params, scope=self._cfg.scope)

    @staticmethod
    def _summary(selection: shop.Selection) -> str:
        """扫卡摘要。`未读全` 数的是「被视口裁切且没读到限购行」的格——裁切行读到限购行
        时照样按读数判，不进这个数。字段名与顺序沿用既有格式，外部按词匹配。"""
        skipped = "、".join(f"{k}{v}" for k, v in sorted(selection.skipped.items())) or "无"
        return (f"扫卡：{selection.cells} 格 / 限购行 {selection.limit_rows}"
                f" / 可买 {len(selection.candidates)} / 未确认 {selection.uncertain}"
                f" / 未读全 {selection.truncated}；跳过 {skipped}")

    def _buy_one(self, item: shop.ShopItem) -> str:
        """买一张卡。返回 bought / bought_unconfirmed / sold_out / unaffordable /
        unknown / stopped。"""
        cx, cy = item.cell.center
        if not self._graph.click(cx, cy, item.cell.rect, CLICK_S):
            return _RESULT_STOPPED if not self._running() else _RESULT_UNKNOWN
        outcome_state = self._wait_dialog()
        if outcome_state is not ProbeOutcome.HIT:
            if outcome_state is ProbeOutcome.MISS:
                self._log(f"点卡后购买弹窗没出现：{item.name}", "WARNING")
            else:
                self._log(f"点卡后购买弹窗查询未取得结果：{item.name}", "WARNING")
            self._close_dialog()
            return _RESULT_UNKNOWN

        dialog = self._read_dialog()
        if dialog["name"] and not self._dialog_matches(item, dialog):
            self._log(f"弹窗与目标卡不符：期望 {item.name}，实读 {dialog['name']}", "WARNING")
            self._close_dialog()
            return _RESULT_UNKNOWN

        # 弹窗是卡片真实余量的权威读数：货架把已售罄的卡残读成还有货时，点「最大」
        # 会买不了并拖垮整轮。读到已买满就关窗跳过这张卡，不再点购买。
        # 实测（2026-12-07 周一，7 笔完整购买）：限购行分别读到 0/7、0/70、0/220；
        # 已售罄弹窗本身没有真机样本，该分支由桩测试覆盖。
        limit = dialog.get("limit")
        if limit is not None and limit[0] >= limit[1]:
            self._log(f"弹窗显示已售罄：{item.name}（{limit[0]}/{limit[1]}），跳过这张卡",
                      "WARNING")
            self._close_dialog()
            return _RESULT_SOLD_OUT

        if (item.remaining or 0) > 1:
            if not self._graph.run(NODE_MAX, deadline_s=NODE_SHORT_S):
                self._log("「最大」没点到，按当前数量继续", "WARNING")
        if not self._graph.run(NODE_BUY, deadline_s=NODE_SHORT_S):
            self._log("「购买」没点到", "WARNING")
            self._close_dialog()
            return _RESULT_UNKNOWN

        outcome = self._wait_outcome()
        if outcome == "reward":
            closed = self._claim_reward()
            self._log(f"已购买 {item.name}，消耗 {dialog['consume']}", "INFO")
            return _RESULT_BOUGHT if closed else _RESULT_BOUGHT_UNCONFIRMED
        if outcome == "no_money":
            self._close_dialog()
            return _RESULT_NO_MONEY
        if outcome == "stopped":
            return _RESULT_STOPPED
        if outcome == "unknown":
            self._log("购买结果未取得（奖励/不足查询未完成），按未核实处理", "WARNING")
            self._close_dialog()
            return _RESULT_UNKNOWN
        self._log("点购买后既没奖励也没不足提示", "WARNING")
        self._close_dialog()
        return _RESULT_UNKNOWN

    def _wait_dialog(self) -> ProbeOutcome:
        """等购买弹窗出现；超时只认最后一拍的证据。"""
        deadline = time.monotonic() + DIALOG_WAIT_S
        last: ProbeOutcome = ProbeOutcome.NOT_READY
        while True:
            if not self._running():
                return ProbeOutcome.NOT_READY
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return last
            budget = _probe_budget(deadline)
            if budget <= 0:
                return last
            outcome = self._graph.probe(NODE_BUY_DIALOG, budget_s=budget)
            if outcome is ProbeOutcome.HIT:
                return ProbeOutcome.HIT
            last = outcome
            self._sleep(POLL_S)

    def _read_dialog(self) -> dict:
        """读弹窗里的品名 / 限购 / 消耗。读不到给 None，不猜。"""
        frame, _fid, _ts, _age = self._ctx.capture.frame_with_age()
        out: dict = {"name": "", "consume": None, "limit": None}
        if frame is None:
            return out
        dialog = self._params["dialog"]
        name_text = self._ocr.recognize(frame, dialog["name_roi"])
        if name_text is not None:
            out["name"] = name_text.text
        consume_text = self._ocr.recognize(frame, dialog["consume_roi"])
        if consume_text is not None:
            digits = _DIGITS_RE.findall(consume_text.text)
            if digits:
                out["consume"] = int(digits[0])
        limit_text = self._ocr.recognize(frame, dialog["limit_roi"])
        if limit_text is not None:
            out["limit"] = shop.parse_limit(limit_text.text, self._params)
        return out

    def _dialog_matches(self, item: shop.ShopItem, dialog: dict) -> bool:
        """弹窗里读到的品名是否与目标卡一致。读不到名字不算不符（交给限购行兜底）。"""
        name = str(dialog.get("name") or "")
        if not name:
            return True
        if any(str(word) in name for word in self._params["text"]["skip_words"]):
            return False
        if item.quality is None:
            return True
        return shop.quality_of(name, self._params) == item.quality

    def _wait_outcome(self) -> str:
        """购买后的三选一：奖励弹窗 / 资金不足 / 超时或未取得结果。

        只有最后一拍两个查询都给出有效未命中，超时才表示「既没奖励也没不足提示」；
        最后一拍有任何一次没查成，就按「未取得结果」收口，不拿未知当否定——
        错误地宣布购买失败会诱使上层重试扣款。
        """
        deadline = time.monotonic() + OUTCOME_WAIT_S
        last_all_miss = False
        while True:
            if not self._running():
                return "stopped"
            if time.monotonic() >= deadline:
                break
            budget = _probe_budget(deadline)
            if budget <= 0:
                break
            reward = self._graph.probe(NODE_REWARD, budget_s=budget)
            if reward is ProbeOutcome.HIT:
                return "reward"
            budget = _probe_budget(deadline)
            if budget <= 0:
                break
            no_money = self._graph.probe(NODE_NO_MONEY, budget_s=budget)
            if no_money is ProbeOutcome.HIT:
                return "no_money"
            last_all_miss = (reward is ProbeOutcome.MISS
                             and no_money is ProbeOutcome.MISS)
            self._sleep(POLL_S)
        return "timeout" if last_all_miss else "unknown"

    def _claim_reward(self) -> bool:
        """点掉奖励弹窗（可能多页）。返回 True 仅当有效确认它已不在。

        购买事实已由奖励命中确认，弹窗关没关妥不改变这笔购买；但「这笔买到了」
        不等于「界面已恢复到可继续购买」——`NOT_READY` 只表示这次没查成，不能
        当作已关闭，否则下一张卡可能点在残留弹窗上。等待有界，未确认就如实返回
        False，由购买循环收手。
        """
        for _ in range(3):
            if not self._running():
                return False
            self._graph.run(NODE_REWARD, deadline_s=NODE_SHORT_S)
            deadline = time.monotonic() + NODE_SHORT_S
            while True:
                if not self._running():
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._log("奖励弹窗关闭未确认（查询未取得结果）", "WARNING")
                    return False
                budget = _probe_budget(deadline)
                if budget <= 0:
                    self._log("奖励弹窗关闭未确认（查询未取得结果）", "WARNING")
                    return False
                outcome = self._graph.probe(NODE_REWARD,
                                            budget_s=budget)
                if outcome is ProbeOutcome.MISS:
                    return True
                if outcome is ProbeOutcome.HIT:
                    break  # 还有一页，回到外层再点
                self._sleep(POLL_S)
        # 页数上限用完仍能命中：没有确认关闭。
        self._log("奖励弹窗多页未点完，界面未确认恢复", "WARNING")
        return False

    def _close_dialog(self) -> None:
        """关掉当前弹窗：先按关闭叉，认不出再退回一层。"""
        if self._graph.run(NODE_CLOSE, deadline_s=NODE_SHORT_S):
            return
        self._graph.run(NODE_BACK, deadline_s=NODE_SHORT_S)

    def _reconcile(self, before: shop.Selection) -> None:
        """买后对账：先确认两帧读数覆盖可比，再比全表剩余总量。

        可比性只看格子数：买掉一张后它那条限购行会消失（实测 8→7→6），
        把限购行数也当可比性依据会让每次对账都判「不可比」，白等一轮。
        """
        self._sleep(RECONCILE_WAIT_S)
        after = self._scan()
        if after is None or before.cells != after.cells:
            self._log("购买结果未核实（两次扫卡的读数覆盖不可比），继续", "WARNING")
            return
        if before.remaining_total is None or after.remaining_total is None:
            self._log("购买结果未核实（剩余量读不全），继续", "WARNING")
            return
        if after.remaining_total >= before.remaining_total:
            self._log(f"购买后剩余量没有下降"
                      f"（{before.remaining_total}→{after.remaining_total}）", "WARNING")
